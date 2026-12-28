"""切片任务、音频分块、检查点、可续传事件及跨服务投递凭证的事务存储。"""

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import JSON, BigInteger, ForeignKey, Index, LargeBinary, String, UniqueConstraint, and_, or_, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from .core import Actor, Base, SessionLocal, audit
from .clip_timeline import ClipError

LEASE_SECONDS = 100
PART_SIZE = 1024 * 1024


def uid() -> str:
    """无参数生成随机标识，返回十六进制 str，系统随机源异常向上传递。"""
    return uuid.uuid4().hex


def iso(timestamp: float) -> str:
    """把 timestamp:float 秒转换为 UTC ISO 字符串，非法时间抛 ValueError。"""
    return datetime.fromtimestamp(timestamp, UTC).isoformat(timespec="milliseconds")


class Job(Base):
    """按店铺隔离的切片任务，租约和事件序号与每次状态迁移原子更新。"""

    __tablename__ = "clip_jobs"
    __table_args__ = (UniqueConstraint("shop_id", "request_id"), Index("ix_clips_queue", "status", "lease_until", "created_at"),
                      Index("ix_clips_history", "shop_id", "created_at"),
                      Index("ix_clips_feedback_queue", "feedback_status", "feedback_after"))
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=uid)
    shop_id: Mapped[str] = mapped_column(String(100))
    creator: Mapped[str] = mapped_column(String(128))
    request_id: Mapped[str] = mapped_column(String(96))
    fingerprint: Mapped[str] = mapped_column(String(64))
    audio_hash: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(120))
    product_id: Mapped[str] = mapped_column(String(80))
    template: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[float] = mapped_column(default=time.time)
    status: Mapped[str] = mapped_column(String(16), default="queued")
    stage: Mapped[str] = mapped_column(String(80), default="等待处理")
    progress: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(String(400))
    attempts: Mapped[int] = mapped_column(default=0)
    sequence: Mapped[int] = mapped_column(default=1)
    lease: Mapped[str | None] = mapped_column(String(32))
    lease_until: Mapped[float] = mapped_column(default=0)
    sample: Mapped[bool] = mapped_column(default=False)
    original_bytes: Mapped[int] = mapped_column(BigInteger)
    audio_bytes: Mapped[int] = mapped_column(BigInteger)
    duration: Mapped[float]
    asr_mode: Mapped[str] = mapped_column(String(16))
    analysis_mode: Mapped[str] = mapped_column(String(16))
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    server_metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    subtitles: Mapped[list] = mapped_column(JSON, default=list, deferred=True)
    transcript: Mapped[list] = mapped_column(JSON, default=list, deferred=True)
    waveform: Mapped[list] = mapped_column(JSON, default=list, deferred=True)
    clips: Mapped[list] = mapped_column(JSON, default=list, deferred=True)
    clip_count: Mapped[int] = mapped_column(default=0)
    feedback_id: Mapped[str | None] = mapped_column(String(200))
    provenance: Mapped[dict] = mapped_column(JSON, default=dict)
    feedback_status: Mapped[str] = mapped_column(String(16), default="manual")
    feedback_attempts: Mapped[int] = mapped_column(default=0)
    feedback_after: Mapped[float] = mapped_column(default=0.0)
    feedback_token: Mapped[str | None] = mapped_column(String(32))
    feedback_error: Mapped[str | None] = mapped_column(String(240))


class Audio(Base):
    """原子保存的有限大小音频块，可由任意工作进程顺序重建，任务成功后清理。"""

    __tablename__ = "clip_audio"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("clip_jobs.id", ondelete="CASCADE"), primary_key=True)
    part: Mapped[int] = mapped_column(primary_key=True)
    content: Mapped[bytes] = mapped_column(LargeBinary)


class Event(Base):
    """按任务维护连续事件序号，订阅者独立持有游标，重连可回放。"""

    __tablename__ = "clip_events"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("clip_jobs.id", ondelete="CASCADE"), primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(16))
    stage: Mapped[str] = mapped_column(String(80))
    progress: Mapped[int]
    message: Mapped[str] = mapped_column(String(400))
    created_at: Mapped[float] = mapped_column(default=time.time)


class Checkpoint(Base):
    """保存完成的语音窗口或分析批次，恢复时跳过已确认成功的外部调用。"""

    __tablename__ = "clip_checkpoints"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("clip_jobs.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(96), primary_key=True)
    result: Mapped[dict] = mapped_column(JSON)


class Delivery(Base):
    """按店铺、任务、版本和目的片段固定幂等键，记录投递租约及下游回执。"""

    __tablename__ = "clip_deliveries"
    shop_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("clip_jobs.id", ondelete="CASCADE"), primary_key=True)
    key: Mapped[str] = mapped_column(String(96), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64))
    token: Mapped[str] = mapped_column(String(32))
    expires: Mapped[float]
    remote_id: Mapped[str | None] = mapped_column(String(200))
    error: Mapped[str | None] = mapped_column(String(200))


def append_event(session: Session, job: Job, message: str) -> None:
    """以 session:Session 记录 job:Job 当前快照及 message:str，无返回，冲突由提交抛出。"""
    session.add(Event(shop_id=job.shop_id, job_id=job.id, number=job.sequence, status=job.status,
                      progress=job.progress, stage=job.stage, message=message))


def fingerprint(fields: dict) -> str:
    """按固定 JSON 顺序为 fields:dict 生成摘要字符串，无法序列化抛 TypeError。"""
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def enqueue(session: Session, me: Actor, path: Path, request_id: str, **fields: object) -> tuple[Job, bool]:
    """用 session:Session 为 me:Actor 入队 path:Path 的音轨，request_id:str 与 fields:object 定义幂等内容，返回任务和创建标记，冲突抛 ClipError。"""
    with path.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    signature = fingerprint({"file": digest, **{k: v for k, v in fields.items() if k not in ("asr_mode", "analysis_mode", "provenance")}})
    existing = session.scalar(select(Job).where(Job.shop_id == me.shop_id, Job.request_id == request_id))
    if existing:
        if existing.fingerprint != signature:
            raise ClipError("请求标识已被不同内容使用，请更换标识")
        return existing, False
    job = Job(shop_id=me.shop_id, creator=me.user_id, audio_hash=digest, fingerprint=signature,
              audio_bytes=path.stat().st_size, request_id=request_id, **fields)
    session.add(job)
    session.flush()
    with path.open("rb") as source:
        part = 0
        while block := source.read(PART_SIZE):
            session.add(Audio(job_id=job.id, shop_id=job.shop_id, part=part, content=block))
            # 控制 ORM 持有的二进制峰值，同时保留同一入队事务。
            session.flush()
            part += 1
    append_event(session, job, "已校验音频，等待工作进程领取")
    audit(session, me, "clips.enqueue", job.id, {"audio_bytes": job.audio_bytes, "template": job.template})
    return job, True


@dataclass(frozen=True)
class Lease:
    """一次独占领取的任务标识、租户和随机令牌，令牌只在进程内使用。"""

    shop: str
    job: str
    token: str


class LostLease(Exception):
    """租约已过期或被替换，旧进程必须立即停止持久化。"""


def eligible(now: float):
    """接收 now:float 秒，返回 SQLAlchemy 可领取谓词，无常规异常。"""
    return or_(Job.status == "queued", and_(Job.status == "running", Job.lease_until <= now))


def claim() -> Lease | None:
    """无参数从共享队列原子领取一条任务，返回 Lease 或 None，连接失败抛数据库异常。"""
    with SessionLocal.begin() as session:
        now = time.time()
        # 调度器跨租户只取任务标识，业务数据读取和最终写入都需同时持有店铺及租约。
        row = session.execute(select(Job.shop_id, Job.id, Job.status).where(eligible(now))
                              .order_by(Job.created_at, Job.id).with_for_update(skip_locked=True).limit(1)).first()
        if row is None:
            return None
        lease = Lease(row.shop_id, row.id, uid())
        # SQLite 测试环境不支持跳锁，最终更新仍复核领取条件，竞争失败不会生成重复事件。
        job = session.scalar(update(Job).where(Job.shop_id == row.shop_id, Job.id == row.id, eligible(now))
                             .values(lease=lease.token, lease_until=now + LEASE_SECONDS, status="running",
                                     stage="恢复检查点" if row.status == "running" else "准备音轨",
                                     attempts=Job.attempts + 1, sequence=Job.sequence + 1)
                             .returning(Job))
        if job is None:
            return None
        append_event(session, job, "已回收过期租约，保留已完成批次" if row.status == "running" else "已领取分析任务")
        return lease


def owns(lease: Lease):
    """为 lease:Lease 生成有效期和所有权 SQL 谓词，返回 SQLAlchemy 布尔表达式，无常规异常。"""
    return and_(Job.id == lease.job, Job.shop_id == lease.shop, Job.status == "running",
                Job.lease == lease.token, Job.lease_until > time.time())


def renew(lease: Lease) -> bool:
    """仅为仍有效的 lease:Lease 续期，返回成功布尔值，数据库故障向上传递。"""
    with SessionLocal.begin() as session:
        return session.execute(update(Job).where(owns(lease)).values(lease_until=time.time() + LEASE_SECONDS)).rowcount == 1


def advance(lease: Lease, stage: str, message: str, progress: int | None = None,
            checkpoint: tuple[str, dict] | None = None, **fields: object) -> None:
    """用 lease:Lease 写 stage:str、message:str、progress:int、可选 checkpoint:tuple 与 fields:object，无返回，过期抛 LostLease。"""
    from sqlalchemy import delete, case
    with SessionLocal.begin() as session:
        if progress is not None:
            fields["progress"] = case((Job.progress < progress, progress), else_=Job.progress)
        if fields.get("status") in {"failed", "completed"}:
            fields.update(lease=None, lease_until=0.0)
        job = session.scalar(update(Job).where(owns(lease)).values(stage=stage, sequence=Job.sequence + 1, **fields)
                             .returning(Job))
        if job is None:
            raise LostLease
        if checkpoint:
            key, data = checkpoint
            session.add(Checkpoint(shop_id=lease.shop, job_id=lease.job, key=key, result=data))
        if job.status == "completed":
            # 终态和清理同事务提交，重试期间始终保留原始音频和成功批次。
            for table in (Audio, Checkpoint):
                session.execute(delete(table).where(table.shop_id == lease.shop, table.job_id == lease.job))
        append_event(session, job, message)
