"""串行化选片与转写的逐项投递，保留下游回执，拒绝跨租户和载荷冲突。"""

import time
from collections.abc import Callable

import httpx
from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .clip_store import Delivery, Job, uid
from .core import Actor, audit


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
            send: Callable[[], httpx.Response]) -> dict:
    """为 session:Session 和 me:Actor 锁定 job_id:str、key:str、digest:str，调用 send:Callable，返回回执字典，失败抛 HTTPException。"""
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
        remote_id = result["id"]
        duplicate = result.get("duplicate") is True
    except HTTPException as exc:
        error = exc
    except (httpx.HTTPError, ValueError, TypeError):
        error = HTTPException(502, "未收到有效下游回执，请核对后按相同来源重试")
    changed = session.execute(update(Delivery).where(Delivery.shop_id == me.shop_id, Delivery.job_id == job_id,
                              Delivery.key == key, Delivery.token == token, Delivery.remote_id.is_(None))
                              .values(remote_id=remote_id, expires=0.0, error=str(error.detail)[:200] if error else None))
    if not changed.rowcount:
        session.rollback()
        raise HTTPException(409, "投递租约已被接管，请刷新确认回执")
    audit(session, me, "clips.delivery.failed" if error else "clips.delivery.done", job_id, {"key": key})
    session.commit()
    if error:
        raise error
    return {"id": remote_id, "duplicate": duplicate}


def save_feedback(session: Session, me: Actor, job_id: str, remote_id: str) -> None:
    """以 session:Session 复核 me:Actor 店内 job_id:str 的终态后写 remote_id:str，无返回，冲突抛 HTTPException。"""
    result = session.execute(update(Job).where(Job.id == job_id, Job.shop_id == me.shop_id,
                             Job.status == "completed").values(feedback_id=remote_id))
    if not result.rowcount:
        raise HTTPException(409, "任务状态已变化")
    session.commit()
