"""串行化选片与转写的逐项投递，保留下游回执，拒绝跨租户和载荷冲突。"""

import time
from collections.abc import Callable

import httpx
from fastapi import HTTPException
from sqlalchemy import and_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .clip_store import Delivery, Job, fingerprint, uid
from .core import Account, Actor, SessionLocal, audit, peer
from .clip_sources import ASR_MODES, auto_feedback, demo_text, production


def transcript_parts(rows: list[dict]) -> list[str]:
    """将 rows:list[dict] 的已脱敏转写按整句分组，返回待审文本列表，缺字段抛 KeyError。"""
    parts = []
    current = ""
    for row in rows:
        text = row["text"].strip()
        if not text:
            continue
        if current and len(current) + len(text) + 1 > 1800:
            parts.append(current)
            current = ""
        current = (current + "\n" + text).strip()
    if current:
        parts.append(current)
    return parts


def deliver(session: Session, me: Actor, job_id: str, key: str, digest: str,
            send: Callable[[], httpx.Response], product: str) -> dict:
    """为 session:Session 和 me:Actor 锁定 job_id:str、key:str、digest:str，调用 send:Callable，按 product:str 核对回执并返回字典，失败抛 HTTPException。"""
    identity = (me.shop_id, job_id, key)
    token, now = uid(), time.time()
    receipt = session.get(Delivery, identity, with_for_update=True)
    if receipt:
        if receipt.fingerprint != digest:
            raise HTTPException(409, "相同来源的成片内容已变化，请核对原投递")
        if receipt.remote_id:
            return {"id": receipt.remote_id, "duplicate": True}
        # 外部连接不可占用数据库行锁。先以短租约抢占，超时重发沿用同一来源键。
        claimed = session.execute(update(Delivery).where(Delivery.shop_id == me.shop_id, Delivery.job_id == job_id,
                                  Delivery.key == key, Delivery.expires <= now, Delivery.remote_id.is_(None))
                                  .values(token=token, expires=now + 120, error=None))
        if not claimed.rowcount:
            raise HTTPException(409, "投递正在进行，请稍后重新查看")
    else:
        session.add(Delivery(shop_id=me.shop_id, job_id=job_id, key=key, token=token,
                             fingerprint=digest, expires=now + 120))
    audit(session, me, "clips.delivery.start", job_id, {"key": key})
    try:
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        raise HTTPException(409, "同一来源正在投递，请稍后刷新") from exc
    error = None
    remote_id = None
    duplicate = False
    try:
        response = send()
        if not response.is_success:
            raise HTTPException(502, f"下游拒绝投递（HTTP {response.status_code}），请检查接收权限与内容")
        result = response.json()
        if not isinstance(result, dict) or not isinstance(result.get("id"), str) or not 0 < len(result["id"].strip()) <= 200:
            raise ValueError
        # 旧契约只承诺回执编号，若接收端额外返回店铺、商品或来源，必须逐项一致才能记成功。
        if result.get("shop_id", me.shop_id) != me.shop_id or result.get("product_id", product) != product:
            raise ValueError
        if key.startswith("transcript-"):
            if result.get("source", "P09") != "P09" or result.get("external_id", f"{job_id}:{key}") != f"{job_id}:{key}":
                raise ValueError
        elif (result.get("kind", "video") != "video" or result.get("source", "P09") != "P09"
              or result.get("external_id", f"{job_id}:{key}:v1") != f"{job_id}:{key}:v1"):
            raise ValueError
        remote_id = result["id"]
        duplicate = result.get("duplicate") is True
    except HTTPException as exc:
        error = exc
    except (httpx.HTTPError, ValueError, TypeError):
        error = HTTPException(502, "未收到有效下游回执，请核对后按相同来源重试")
    changed = session.execute(update(Delivery).where(Delivery.shop_id == me.shop_id, Delivery.job_id == job_id,
                              Delivery.key == key, Delivery.token == token, Delivery.expires > time.time(),
                              Delivery.remote_id.is_(None))
                              .values(remote_id=remote_id, expires=0.0, error=str(error.detail)[:200] if error else None))
    if not changed.rowcount:
        session.rollback()
        raise HTTPException(409, "投递租约已被接管，请刷新确认回执")
    audit(session, me, "clips.delivery.failed" if error else "clips.delivery.done", job_id, {"key": key})
    session.commit()
    if error:
        raise error
    return {"id": remote_id, "duplicate": duplicate}


def ensure_delivery(job: Job) -> None:
    """检查 job:Job 的发布资格，无返回，非终态、正式环境样例或无法追溯的旧记录抛 HTTPException。"""
    if job.status != "completed":
        raise HTTPException(409, "请等待分析完成")
    # 有些旧任务由样例下载后重新提交，单靠 sample 标记不足以核实正式数据的来源。
    if production() and (job.sample or not job.product_id or not job.provenance or job.provenance.get("demo")
                         or job.asr_mode not in ASR_MODES | {"subtitles"} or demo_text(job.transcript)):
        raise HTTPException(409, "演示、缺少商品或来源未核实的任务不能正式投递，请用已授权素材重新分析")


def operator(session: Session, shop: str, user: str, trace: str = "") -> Actor:
    """用 session:Session 复核 shop:str 下 user:str 仍有运营写权限，透传 trace:str 追踪号，返回 Actor，撤权或禁用抛 HTTPException。"""
    account = session.scalar(select(Account).where(Account.id == user, Account.shop_id == shop,
                             Account.enabled.is_(True), Account.role.in_(("admin", "operator")))
                             .execution_options(populate_existing=True))
    if not account:
        raise HTTPException(403, "任务操作者已停用、离店或失去写权限")
    return Actor(account.id, account.role, account.shop_id, account.name, trace)


def due_feedback(now: float):
    """依据 now:float 秒构造自动任务到期谓词，返回 SQLAlchemy 表达式，无常规异常。"""
    return or_(Job.feedback_status == "pending",
               and_(Job.feedback_status.in_(("failed", "sending")), Job.feedback_after > 0, Job.feedback_after <= now))


def submit_feedback(session: Session, job: Job, sender: Callable[..., httpx.Response],
                    me: Actor | None = None) -> dict:
    """用 session:Session、job:Job 和 sender:Callable 投递待审文本，me:Actor|None 为空时走自动队列，返回回执字典，故障抛 HTTPException。"""
    shop, job_id = job.shop_id, job.id
    actor_id = me.user_id if me else job.creator
    if me and me.shop_id != shop:
        raise HTTPException(404, "任务不存在或无权访问")
    if not job.transcript or job.status != "completed":
        raise HTTPException(409, "没有可回流的语义转写，请先完成带字幕或语音识别的任务")
    if me:
        ensure_delivery(job)
    if job.feedback_id:
        # 成功凭证已覆盖所有分组，直接回读即可；不必再次进入发送状态或访问网络。
        receipts = dict(session.execute(select(Delivery.key, Delivery.remote_id).where(
            Delivery.shop_id == shop, Delivery.job_id == job_id, Delivery.key.like("transcript-v1-%"),
            Delivery.remote_id.is_not(None))).all())
        ids = [receipts[f"transcript-v1-{i}"] for i in range(1, len(receipts) + 1)] if receipts else [job.feedback_id]
        return {"id": job.feedback_id, "ids": ids, "duplicate": True}
    now, token = time.time(), uid()
    permitted = or_(Job.feedback_status.in_(("manual", "pending", "failed")),
                    and_(Job.feedback_status == "sending", Job.feedback_after <= now)) if me else due_feedback(now)
    claimed = session.execute(update(Job).where(Job.shop_id == shop, Job.id == job_id,
                              Job.status == "completed", Job.feedback_id.is_(None), permitted)
                              .values(feedback_status="sending", feedback_token=token, feedback_after=now + 120,
                                      feedback_error=None, feedback_attempts=Job.feedback_attempts + 1)
                              .returning(Job.feedback_attempts)).scalar_one_or_none()
    if claimed is None:
        raise HTTPException(409, "转写已由其他操作领取，请稍后刷新")
    session.commit()
    ownership = and_(Job.id == job_id, Job.shop_id == shop, Job.status == "completed", Job.feedback_token == token,
                     Job.feedback_status == "sending", Job.feedback_id.is_(None))
    results = []
    try:
        ensure_delivery(job)
        if not me and (not auto_feedback() or job.asr_mode not in ASR_MODES or not job.provenance.get("auto_feedback")
                       or job.provenance.get("demo") or job.sample):
            raise HTTPException(409, "该来源不允许自动回流，请由运营核实")
        for index, text in enumerate(transcript_parts(job.transcript), start=1):
            # 长稿可能跨越一次租期。每批先复核所有权及操作者权限，再提交短事务，网络不持锁。
            if not session.execute(update(Job).where(ownership, Job.feedback_after > time.time())
                                   .values(feedback_after=time.time() + 120)).rowcount:
                raise HTTPException(409, "回流已被接管，请核对最新凭证")
            verified = operator(session, shop, actor_id, me.trace_id if me else token)
            session.commit()
            key = f"transcript-v1-{index}"
            body = {"source": "P09", "external_id": f"{job_id}:{key}", "product_id": job.product_id, "text": text}

            def send(payload: dict = body) -> httpx.Response:
                """将 payload:dict 用当前店铺服务身份提交 P02，返回 Response，未配置或网络异常抛 HTTPException。"""
                return sender("atlas-conversations", verified, "POST", "/api/ingest", json=payload)

            results.append(deliver(session, verified, job_id, key, fingerprint(body), send, job.product_id))
        if not results:
            raise HTTPException(409, "转写内容为空")
        changed = session.execute(update(Job).where(ownership, Job.feedback_after > time.time())
                                  .values(feedback_status="sent", feedback_token=None, feedback_after=0.0,
                                          feedback_id=results[0]["id"], feedback_error=None))
        if not changed.rowcount:
            raise HTTPException(409, "回流租约已变动，请刷新核对")
        session.commit()
    except HTTPException as exc:
        session.rollback()
        # 只有明确启用自动回流的真实识别结果，才可对暂时故障做有限次退避重试。
        retry = not me and exc.status_code >= 500 and claimed < 4
        session.execute(update(Job).where(ownership, Job.feedback_after > time.time()).values(feedback_status="failed", feedback_token=None,
                        feedback_after=time.time() + (10, 60, 300)[claimed - 1] if retry else 0.0,
                        feedback_error=str(exc.detail)[:240]))
        session.commit()
        raise
    return {"id": results[0]["id"], "ids": [row["id"] for row in results],
            "duplicate": all(row["duplicate"] for row in results)}


def run_feedback() -> bool:
    """无参数，从持久化待审队列领取一项，返回是否尝试的 bool，业务失败已保存，数据库故障向上传递。"""
    with SessionLocal() as session:
        now = time.time()
        row = session.execute(select(Job.shop_id, Job.id).where(Job.status == "completed",
                              Job.feedback_id.is_(None), due_feedback(now)).order_by(Job.feedback_after, Job.created_at)
                              .with_for_update(skip_locked=True).limit(1)).first()
        if not row:
            return False
        job = session.scalar(select(Job).where(Job.shop_id == row.shop_id, Job.id == row.id))
        if not job:
            return False
        try:
            submit_feedback(session, job, peer)
        except HTTPException:
            # 业务错误已在任务上持久化，其他店铺不受单条失败影响。
            return True
    return True
