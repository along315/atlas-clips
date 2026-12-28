"""直播切片入口。原片保留在浏览器，运营只提交分析音频与明确选用的独立成片。"""

import asyncio
import errno
import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import FormData, UploadFile

from .clip_delivery import deliver, ensure_delivery, operator, submit_feedback
from .clip_media import AUDIO_LIMIT, CLIP_LIMIT, LINKED_SAMPLE, run_media, sample_audio, validate_audio, validate_clip
from .clip_providers import modes
from .clip_sources import asr_readiness, auto_feedback, demo_audio, demo_text, production, provenance, sample_available
from .clip_store import Audio, Checkpoint, Delivery, Event, Job, append_event, enqueue, fingerprint, iso, uid
from .clip_timeline import ClipError, clean_text, parse_subtitles
from .clip_worker import serve
from .core import Actor, SessionLocal, actor, audit, db, peer, require

router = APIRouter()
read_access = require("operator", "reviewer")
write_access = require("operator")
upload_slot = threading.BoundedSemaphore(1)


class Input(BaseModel):
    """严格限定分析元数据，身份、状态、模式和文件路径不可由客户端设置。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=120)
    template: Literal["live", "interview", "lecture"]
    product_id: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9._-]{1,80}$")
    original_bytes: int = Field(gt=0, le=10**15)
    request_id: str = Field(default_factory=uid, pattern=r"^[a-zA-Z0-9._-]{1,96}$")
    subtitles: str = ""


class Metrics(BaseModel):
    """限制浏览器测量项及有限取值，避免前端写入后端耗时和未测指标。"""

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)
    peak_memory_bytes: int | None = Field(default=None, gt=0, le=2**50)
    extract_ms: float | None = Field(default=None, ge=0, le=86400000)
    upload_ms: float | None = Field(default=None, ge=0, le=86400000)
    cut_ms: float | None = Field(default=None, ge=0, le=86400000)
    zip_ms: float | None = Field(default=None, ge=0, le=86400000)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """为 app:FastAPI 管理后台工作线程，异步迭代一次 None，启动异常向上传递。"""
    if os.getenv("CLIPS_WORKER", "1") == "0":
        yield
        return
    stop = threading.Event()
    thread = threading.Thread(target=serve, args=(stop,), name="clip-worker", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        await asyncio.to_thread(thread.join, 5)


@lru_cache(maxsize=1)
def demo_excerpt() -> bytes:
    """从仓内授权素材取一段不涉及指南数量的演示片给乙店，无参数，返回 MP4 字节，缺工具抛 ClipError。"""
    # 仅为固定合成素材按关键帧无损封装，不向用户开放服务器裁剪接口。
    with tempfile.TemporaryDirectory(prefix="clip-sample-") as folder:
        path = Path(folder) / "excerpt.mp4"
        run_media(["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-ss", "25",
                   "-i", str(LINKED_SAMPLE), "-t", "35", "-c", "copy", "-map_metadata", "-1", str(path)])
        return path.read_bytes()


def sample_text(shop: str) -> str:
    """按 shop:str 选择配套字幕并复位乙店时间轴，返回 SRT 字符串，样本缺失抛 OSError。"""
    raw = LINKED_SAMPLE.with_suffix(".srt").read_text(encoding="utf-8")
    if shop != "shop-b":
        return raw
    rows = parse_subtitles(raw, 140)
    return "\n\n".join(f"{i}\n00:00:{int(row['start'] - 25):02d},000 --> 00:00:{int(row['end'] - 25):02d},000\n{row['text']}"
                      for i, row in enumerate((r for r in rows if r["start"] >= 25 and r["end"] <= 60), 1))


def seed(session: Session, shop_id: str) -> None:
    """在调用者 session:Session 为 shop_id:str 幂等入队真实合成素材，无返回，缺样本或转码失败抛 ClipError。"""
    if production():
        raise ClipError("正式部署禁止初始化演示内容")
    request_id = "builtin-guide-v1"
    if session.scalar(select(Job.id).where(Job.shop_id == shop_id, Job.request_id == request_id)):
        return
    with tempfile.TemporaryDirectory(prefix="clip-seed-") as folder:
        video = LINKED_SAMPLE
        if shop_id == "shop-b":
            video = Path(folder) / "excerpt.mp4"
            video.write_bytes(demo_excerpt())
        path = Path(folder) / "track.mp3"
        path.write_bytes(sample_audio(video))
        duration = validate_audio(path)
        enqueue(session, Actor("seed", "admin", shop_id, "合成样本"), path, request_id,
                sample=True, title="远行服务包 · 行前清单" if shop_id == "shop-b" else "远行服务包 · 使用指南直播",
                template="live", product_id="TRAVEL-01", original_bytes=video.stat().st_size,
                subtitles=parse_subtitles(sample_text(shop_id), duration), duration=duration, asr_mode="subtitles", analysis_mode="local",
                provenance={**provenance("subtitles", "local"), "demo": True})


@router.get("/sample")
def sample(me: Actor = Depends(read_access)) -> Response:
    """向有权限的 me:Actor 返回固定合成原片 Response，资源缺失抛 503。"""
    if not sample_available():
        raise HTTPException(404, "未开放演示素材")
    if not LINKED_SAMPLE.is_file():
        raise HTTPException(503, "仓内合成样本缺失")
    if me.shop_id == "shop-b":
        try:
            return Response(demo_excerpt(), media_type="video/mp4")
        except ClipError as exc:
            raise HTTPException(503, str(exc)) from exc
    return FileResponse(LINKED_SAMPLE, media_type="video/mp4", filename="guide.mp4")


@router.get("/sample/subtitles")
def sample_subtitles(me: Actor = Depends(read_access)) -> dict:
    """为 me:Actor 返回对应样本字幕字典，文件不可用时抛 503。"""
    if not sample_available():
        raise HTTPException(404, "未开放演示素材")
    try:
        return {"subtitles": sample_text(me.shop_id)}
    except (OSError, ClipError) as exc:
        raise HTTPException(503, "配套字幕暂不可用") from exc


def fetch(session: Session, me: Actor, job_id: str, lock: bool = False) -> Job:
    """按 session:Session、me:Actor、job_id:str 和 lock:bool 查店内任务，返回 Job，未知或越权抛 404。"""
    query = select(Job).where(Job.shop_id == me.shop_id, Job.id == job_id)
    if production():
        query = query.where(Job.sample.is_(False))
    job = session.scalar(query.with_for_update() if lock else query)
    if not job:
        audit(session, me, "clips.resource.denied", fingerprint({"id": job_id})[:24])
        session.commit()
        raise HTTPException(404, "任务不存在或无权访问")
    return job


def events_since(session: Session, job: Job, after: int) -> list[dict]:
    """从 session:Session 读取 job:Job 中大于 after:int 的已提交事件，返回字典列表，数据库异常向上传递。"""
    rows = session.scalars(select(Event).where(Event.shop_id == job.shop_id, Event.job_id == job.id,
                           Event.number > after, Event.number <= job.sequence).order_by(Event.number))
    return [{"id": row.number, "job_id": row.job_id, "status": row.status, "stage": row.stage, "progress": row.progress,
             "message": row.message, "created_at": iso(row.created_at)} for row in rows]


def view(job: Job, session: Session | None = None) -> dict:
    """将 job:Job 序列化为摘要，传入 session:Session 时附详情，返回字典，数据库异常向上传递。"""
    data = {name: getattr(job, name) for name in ("id", "title", "product_id", "template", "status", "stage", "progress",
            "error", "duration", "original_bytes", "audio_bytes", "asr_mode", "analysis_mode", "sample", "attempts",
            "feedback_id", "clip_count", "feedback_status", "feedback_attempts", "feedback_error")}
    data.update(created_at=iso(job.created_at), saved_percent=round(100 * (1 - job.audio_bytes / job.original_bytes), 3),
                metrics={**job.metrics, **job.server_metrics})
    if session:
        receipts = session.scalars(select(Delivery).where(Delivery.shop_id == job.shop_id, Delivery.job_id == job.id)).all()
        assets = {row.key: row.remote_id for row in receipts}
        data["provenance"] = {name: job.provenance.get(name, "") for name in
                              ("asr_mode", "analysis_mode", "asr_model", "analysis_model", "language")}
        data.update(clips=[{**clip, "asset_id": assets.get(clip["id"])} for clip in job.clips],
                    events=events_since(session, job, 0), waveform=job.waveform, transcript=job.transcript,
                    delivery_errors={row.key: row.error for row in receipts if row.error})
    return data


@router.get("/jobs")
def jobs(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0), me: Actor = Depends(read_access),
         session: Session = Depends(db)) -> dict:
    """按 limit:int 和 offset:int 在 session:Session 分页读取 me:Actor 所属店铺，返回摘要字典，配置错误抛 503。"""
    try:
        asr, model = modes()
        automatic = auto_feedback()
    except ClipError as exc:
        raise HTTPException(503, str(exc)) from exc
    query = select(Job).where(Job.shop_id == me.shop_id)
    if production():
        query = query.where(Job.sample.is_(False))
    rows = session.scalars(query.order_by(Job.created_at.desc(), Job.id).offset(offset).limit(limit))
    ready, note = asr_readiness(asr)
    return {"items": [view(job) for job in rows], "asr_mode": asr, "analysis_mode": model,
            "asr_ready": ready, "asr_note": note, "auto_feedback": automatic,
            "sample_available": sample_available(), "production": production()}


@router.get("/jobs/{job_id}")
def detail(job_id: str, me: Actor = Depends(read_access), session: Session = Depends(db)) -> dict:
    """按 job_id:str、me:Actor、session:Session 返回任务详情字典，未知或跨店抛 404。"""
    return view(fetch(session, me, job_id), session)


async def bounded_form(request: Request, me: Actor = Depends(write_access)) -> AsyncIterator[FormData]:
    """为 me:Actor 限制 request:Request 体积和文件数，迭代 FormData 后关闭上传文件，异常抛 4xx。"""
    maximum = AUDIO_LIMIT if request.url.path.endswith("/jobs") else CLIP_LIMIT
    length = request.headers.get("content-length", "")
    if not length.isdecimal() or len(length) > 12:
        raise HTTPException(411, "请提供有效的上传长度")
    if int(length) > maximum + 1_100_000:
        raise HTTPException(413, "上传文件超过限制")
    # 解析 multipart 之前就限并发，避免两个大上传或工作进程解码挤满容器临时卷。
    if not upload_slot.acquire(blocking=False):
        raise HTTPException(429, "另一个媒体上传正在处理，请稍后重试", headers={"Retry-After": "3"})
    try:
        copies = 1 if Path("/proc/self/fd").is_dir() else 2
        if shutil.disk_usage(tempfile.gettempdir()).free < copies * int(length) + 16 * 1024 * 1024:
            raise HTTPException(507, "媒体临时空间不足，请释放空间后重试")
        async with request.form(max_files=1, max_fields=8, max_part_size=1_000_000) as form:
            if len(form.multi_items()) != len(form):
                raise HTTPException(422, "不允许重复上传字段")
            yield form
    except OSError as exc:
        if exc.errno in {errno.ENOSPC, errno.EDQUOT}:
            raise HTTPException(507, "媒体临时空间不足，请释放空间后重试") from exc
        raise
    finally:
        upload_slot.release()


@contextmanager
def input_path(file: object, limit: int) -> Iterator[Path]:
    """将 file:object 限量 limit:int 字节写入私有临时路径，迭代 Path 后清理，空文件或违规抛 HTTPException。"""
    if not isinstance(file, UploadFile) or not file.size:
        raise HTTPException(422, "请提供有效媒体文件")
    if file.size > limit:
        raise HTTPException(413, "文件超过大小限制")
    if Path("/proc/self/fd").is_dir():
        # 复用框架已隔离的临时文件，句柄始终由请求持有，探测子进程结束后自动关闭。
        file.file.flush()
        yield Path("/proc/self/fd") / str(file.file.fileno())
        return
    with tempfile.TemporaryDirectory(prefix="clip-in-") as folder:
        path = Path(folder) / "media"
        with path.open("wb") as target:
            while block := file.file.read(1024 * 1024):
                target.write(block)
                if target.tell() > limit:
                    raise HTTPException(413, "文件超过大小限制")
        yield path


@router.post("/jobs")
def create(request: Request, form: FormData = Depends(bounded_form), me: Actor = Depends(write_access),
           session: Session = Depends(db)) -> dict:
    """核对 request:Request 和 form:FormData，按 me:Actor 写入 session:Session，返回任务字典，格式或配置异常抛 4xx/503。"""
    try:
        info = Input.model_validate({name: value for name, value in form.items() if name != "audio"})
        asr, model = modes()
    except ValidationError as exc:
        raise HTTPException(422, "请检查标题、模板、商品、原片字节数及上传字段") from exc
    except ClipError as exc:
        raise HTTPException(503, str(exc)) from exc
    if production() and not info.product_id:
        raise HTTPException(422, "正式任务必须指定已授权的商品编码")
    if info.request_id.startswith("builtin-"):
        raise HTTPException(422, "请求标识为保留前缀")
    with input_path(form.get("audio"), AUDIO_LIMIT) as path:
        try:
            duration = validate_audio(path)
            subtitles = parse_subtitles(info.subtitles, duration)
        except ClipError as exc:
            raise HTTPException(422, str(exc)) from exc
        # 旧版下载的合成音轨、字幕也必须保留来源，不能通过改名或重新编码进入正式服务。
        try:
            demo = demo_text(subtitles) or demo_audio(path, duration)
        except (OSError, ClipError) as exc:
            raise HTTPException(503, "暂时无法核对素材来源") from exc
        if production() and demo:
            raise HTTPException(422, "演示音轨或演示字幕不能用于正式任务")
        source = "subtitles" if subtitles else asr
        if production() and not subtitles:
            ready, note = asr_readiness(asr)
            if not ready:
                raise HTTPException(422 if asr == "local" else 503, note)
        analysis = "local" if source == "local" else model
        try:
            origin = {**provenance(source, analysis), "demo": demo}
        except (ClipError, OSError) as exc:
            raise HTTPException(503, str(exc) if isinstance(exc, ClipError) else "语音模型不可用") from exc
        for attempt in range(2):
            try:
                job, created = enqueue(session, me, path, info.request_id, title=clean_text(info.title)[:120],
                                       product_id=info.product_id or "", template=info.template, sample=False, provenance=origin,
                                       original_bytes=info.original_bytes, duration=duration, subtitles=subtitles,
                                       asr_mode=source, analysis_mode=analysis)
                # 音轨净字节和实际接收的 multipart 体积独立留证，重放也占用上传带宽。
                audit(session, me, "clips.upload", job.id, {"audio_bytes": job.audio_bytes, "replay": not created,
                      "body_bytes": int(request.headers["content-length"])})
                session.commit()
                return view(job, session)
            except ClipError as exc:
                raise HTTPException(409, str(exc)) from exc
            except IntegrityError as exc:
                # 并发重放可能同时未命中，唯一约束确定胜者，失败方回滚后重新比对载荷。
                session.rollback()
                if attempt:
                    raise HTTPException(409, "任务提交冲突，请刷新后重试") from exc


@router.post("/jobs/{job_id}/retry")
def retry(job_id: str, me: Actor = Depends(write_access), session: Session = Depends(db)) -> dict:
    """在 session:Session 为 me:Actor 恢复失败的 job_id:str，返回详情，状态冲突或缺源抛 409。"""
    job = fetch(session, me, job_id)
    if not session.scalar(select(Audio.job_id).where(Audio.job_id == job_id, Audio.shop_id == me.shop_id).limit(1)):
        raise HTTPException(409, "任务没有可恢复的源音频，请确认状态或重新导入")
    recovered = session.scalar(update(Job).where(Job.shop_id == me.shop_id, Job.id == job_id, Job.status == "failed",
                               Job.sequence == job.sequence).values(status="queued", error=None, stage="等待恢复",
                               sequence=Job.sequence + 1).returning(Job).execution_options(populate_existing=True))
    if not recovered:
        raise HTTPException(409, "仅失败任务可以恢复，或已有其他人处理")
    # 上游合法返回全空结果时，没有任何可复用的语义。只重算空阶段，保留已完成的非空转写和分析。
    checkpoints = session.scalars(select(Checkpoint).where(Checkpoint.job_id == job_id,
                                                          Checkpoint.shop_id == me.shop_id)).all()
    for stage, field in (("audio:", "rows"), ("analysis:", "clips")):
        records = [row for row in checkpoints if row.key.startswith(stage)]
        if stage == "audio:" and recovered.asr_mode in {"local", "subtitles"}:
            continue
        if records and not any(row.result.get(field) for row in records):
            for record in records:
                session.delete(record)
    append_event(session, recovered, "已请求恢复，保留成功窗口和分析批次")
    audit(session, me, "clips.retry", job.id)
    session.commit()
    return view(recovered, session)


@router.post("/jobs/{job_id}/metrics")
def metrics(job_id: str, values: Metrics, me: Actor = Depends(write_access), session: Session = Depends(db)) -> dict:
    """在 session:Session 保存 me:Actor 对 job_id:str 的 values:Metrics 实测值，返回详情，空指标抛 422。"""
    additions = values.model_dump(exclude_none=True)
    if not additions:
        raise HTTPException(422, "请至少提供一项已测量指标")
    job = fetch(session, me, job_id, lock=True)
    measured = {**job.metrics, **additions}
    if "peak_memory_bytes" in additions:
        measured["peak_memory_bytes"] = max(job.metrics.get("peak_memory_bytes", 0), additions["peak_memory_bytes"])
    job.metrics = measured
    audit(session, me, "clips.metrics", job.id, {"fields": sorted(additions)})
    session.commit()
    return view(job, session)


def read_stream_batch(request: Request, me: Actor, job_id: str, cursor: int) -> tuple[list[dict], bool]:
    """用 request:Request 复核 me:Actor，读取 job_id:str 在 cursor:int 后的事件，返回列表及结束标记，数据库故障向上传递。"""
    try:
        if actor(request) != me:
            return [], True
    except HTTPException:
        return [], True
    with SessionLocal() as session:
        job = session.scalar(select(Job).where(Job.shop_id == me.shop_id, Job.id == job_id))
        if not job:
            return [], True
        return events_since(session, job, cursor), job.status in {"completed", "failed"}


async def stream(request: Request, me: Actor, job_id: str, cursor: int) -> AsyncIterator[str]:
    """为 request:Request 和 me:Actor 续传 job_id:str 在 cursor:int 后的 SSE 字符串，终态结束，数据库异常向上传递。"""
    until = time.monotonic() + 55
    pulse = time.monotonic() + 10
    while time.monotonic() < until:
        # 只在线程池内执行短查询，等待事件时不占用连接或线程，注销后不再发新进度。
        rows, terminal = await asyncio.to_thread(read_stream_batch, request, me, job_id, cursor)
        for row in rows:
            cursor = row["id"]
            yield f"id: {cursor}\ndata: {json.dumps(row, ensure_ascii=False)}\n\n"
        if terminal:
            return
        if time.monotonic() >= pulse:
            yield ": keep-alive\n\n"
            pulse = time.monotonic() + 10
        await asyncio.sleep(0.55)


@router.get("/jobs/{job_id}/events")
def subscribe(request: Request, job_id: str, after: int = Query(0, ge=0), last: str = Header("", alias="Last-Event-ID"),
              me: Actor = Depends(read_access)) -> StreamingResponse:
    """按 request:Request、job_id:str、after:int、last:str 为 me:Actor 返回 StreamingResponse，越权或非法游标抛 4xx。"""
    if last and (not last.isdecimal() or len(last) > 12):
        raise HTTPException(422, "事件游标格式不正确")
    cursor = max(after, int(last or 0))
    with SessionLocal() as session:
        job = fetch(session, me, job_id)
        if cursor > job.sequence:
            raise HTTPException(409, "事件游标超出范围，请刷新任务详情")
    return StreamingResponse(stream(request, me, job_id, cursor), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


@router.post("/jobs/{job_id}/clips/{clip_id}/publish")
def publish(job_id: str, clip_id: str, form: FormData = Depends(bounded_form), me: Actor = Depends(write_access),
            session: Session = Depends(db)) -> dict:
    """验证 me:Actor 选择的 job_id:str 和 clip_id:str，将 form:FormData 成片经 session:Session 去重投递，返回回执，异常抛 4xx/5xx。"""
    job = fetch(session, me, job_id)
    ensure_delivery(job)
    clip = next((row for row in job.clips if row["id"] == clip_id), None)
    if not clip:
        raise HTTPException(404, "该任务没有此候选片段")
    if set(form) != {"file"}:
        raise HTTPException(422, "仅允许选用一个已裁切的成片")
    with input_path(form["file"], CLIP_LIMIT) as path:
        try:
            validate_clip(path, clip["end"] - clip["start"], job.duration)
        except ClipError as exc:
            raise HTTPException(422, str(exc)) from exc
        with path.open("rb") as file:
            digest = hashlib.file_digest(file, "sha256").hexdigest()
        data = {"source": "P09", "external_id": f"{job.id}:{clip_id}:v1", "product_id": job.product_id,
                "title": clip["title"], "description": f"{clip['copy']}（原片 {clip['start']:.3f}–{clip['end']:.3f} 秒）"}

        def send() -> httpx.Response:
            """使用已复核的店铺身份与固定字段上传成片，无参数，返回 Response，配置异常抛 HTTPException。"""
            verified = operator(session, me.shop_id, me.user_id, me.trace_id)
            session.commit()
            with path.open("rb") as media:
                return peer("atlas-assets", verified, "POST", "/api/assets/import", data=data,
                            files={"file": ("clip.mp4", media, "video/mp4")}, timeout=60)

        audit(session, me, "clips.selected.upload", job.id, {"clip_id": clip_id, "bytes": path.stat().st_size})
        session.commit()
        return deliver(session, me, job.id, clip_id, digest, send, job.product_id)


@router.post("/jobs/{job_id}/feedback")
def feedback(job_id: str, me: Actor = Depends(write_access), session: Session = Depends(db)) -> dict:
    """按 job_id:str 将 me:Actor 选用的转写经 session:Session 分批送待审，返回回执字典，空文本或失败抛 4xx/5xx。"""
    job = fetch(session, me, job_id)
    return submit_feedback(session, job, peer, me)
