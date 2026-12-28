"""租约守护的音频分析队列，支持逐窗口、逐批次恢复及多进程竞争。"""

import errno
import hashlib
import logging
import tempfile
import threading
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from . import clip_providers as providers
from .clip_media import decode, energies, normalize
from .clip_store import Audio, Checkpoint, Job, Lease, LostLease, advance, claim, fingerprint, owns, renew
from .clip_timeline import RATE, ClipError, batches, local_clips, select_clips, stitch, windows
from .core import SessionLocal

LOG = logging.getLogger("atlas.clips.worker")


def load(lease: Lease, path: Path) -> tuple[Job, dict]:
    """按 lease:Lease 重建 path:Path 的音轨，返回任务和检查点字典，失权抛 LostLease，数据缺失抛 ClipError。"""
    with SessionLocal() as session:
        job = session.scalar(select(Job).where(owns(lease)))
        if not job:
            raise LostLease
        # 预取字幕后即释放连接，不在耗时媒体操作或上游请求中保留事务。
        job.subtitles
        checkpoints = dict(session.execute(select(Checkpoint.key, Checkpoint.result)
                                           .where(Checkpoint.shop_id == lease.shop, Checkpoint.job_id == lease.job)).all())
        parts = session.scalars(select(Audio.content).where(Audio.shop_id == lease.shop, Audio.job_id == lease.job)
                                .order_by(Audio.part).execution_options(yield_per=2))
        digest = hashlib.sha256()
        with path.open("wb") as target:
            for block in parts:
                digest.update(block)
                target.write(block)
        if digest.hexdigest() != job.audio_hash:
            raise ClipError("源音频缺失或损坏，请重新导入")
        return job, checkpoints


def check_active(lease: Lease, stop: threading.Event) -> None:
    """按 lease:Lease 和 stop:Event 核对当前任务，无返回，停机或失权抛 LostLease。"""
    if stop.is_set() or not renew(lease):
        raise LostLease


def process(lease: Lease, stop: threading.Event) -> None:
    """按 lease:Lease 跑转写和选段，依 stop:Event 安全停止，无返回，业务异常抛 ClipError，失权抛 LostLease。"""
    begin = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="clip-work-") as root:
        path = Path(root) / "track.mp3"
        job, saved = load(lease, path)
        groups, levels = [], []
        chunks = windows(round(job.duration * RATE))
        advance(lease, "音轨分析", f"按采样点规划 {len(chunks)} 个窗口", 4)
        for index, window in enumerate(chunks, start=1):
            check_active(lease, stop)
            key = f"audio:{window.start}:{window.end}"
            if key in saved:
                result = saved[key]
            else:
                pcm = decode(path, window)
                if job.asr_mode == "groq":
                    check_active(lease, stop)
                    rows = providers.transcribe(pcm, window)
                elif job.asr_mode == "subtitles":
                    # 已有绝对时间的字幕仅按句首归入核心区，跨界句完整保留一次。
                    rows = [row for row in job.subtitles
                            if window.core_start <= round(row["start"] * RATE) < window.core_end]
                else:
                    rows = []
                result = {"rows": rows, "energy": energies(pcm, window)}
                del pcm
                label = {"groq": "分段转写", "subtitles": "字幕对齐", "local": "声音能量"}[job.asr_mode]
                advance(lease, label, f"窗口 {index}/{len(chunks)}，实际起点 {window.offset:.3f} 秒",
                        4 + round(56 * index / len(chunks)), (key, result))
            groups.append(result["rows"])
            levels.extend(result["energy"])
        transcribed = time.monotonic()
        transcript = stitch(groups)
        if job.asr_mode == "groq" and not transcript:
            raise ClipError("语音服务没有识别出可用语句，请检查音轨或提供字幕")
        if not transcript and job.analysis_mode != "local":
            raise ClipError("模型分析需要时间轴文本，请提供字幕或启用语音服务")
        normalized, waveform = normalize(levels)
        # 去掉编码器填充造成的尾部空窗，避免生成不可预览的候选。
        duration = min(job.duration, float(len(levels)))
        requests = list(batches(transcript)) or [[]]
        advance(lease, "候选分析", f"准备分析 {len(requests)} 批" if transcript else "无语义转写，仅按声音能量选段", 62)
        candidates = []
        for index, batch in enumerate(requests, start=1):
            check_active(lease, stop)
            key = "analysis:" + fingerprint({"batch": batch, "template": job.template, "mode": job.analysis_mode})
            if key in saved:
                output = saved[key]["clips"]
            else:
                if job.analysis_mode != "local":
                    if providers.modes()[1] != job.analysis_mode:
                        raise ClipError("分析模式已更改，请恢复原配置后再继续未完成批次")
                    output = providers.analyze(batch, job.template, duration)
                else:
                    output = local_clips(batch, job.template, duration, normalized)
                advance(lease, "候选分析", f"完成第 {index}/{len(requests)} 批，得到 {len(output)} 个候选",
                        62 + round(33 * index / len(requests)), (key, {"clips": output}))
            candidates.extend(output)
        clips = select_clips(candidates)
        if not clips:
            raise ClipError("未检测到可用片段，请检查音轨、字幕或分析模型输出")
        for clip in clips:
            # 标识只依赖不可变任务和绝对时段，重试不会给相同片段分配新的下游来源键。
            clip["id"] = fingerprint({"job": job.id, "start": clip["start"], "end": clip["end"]})[:24]
        finished = time.monotonic()
        metrics = {"audio_ms": round((transcribed - begin) * 1000), "analysis_ms": round((finished - transcribed) * 1000),
                   "total_ms": round((finished - begin) * 1000), "audio_windows": len(chunks),
                   "analysis_batches": len(requests), "resumed_batches": len(saved)}
        advance(lease, "分析完成", f"已选出 {len(clips)} 个候选，等待人工选用", 100, status="completed",
                transcript=transcript, clips=clips, clip_count=len(clips), waveform=waveform, subtitles=[], server_metrics=metrics)


def heartbeat(lease: Lease, done: threading.Event, stop: threading.Event) -> None:
    """按 lease:Lease 续租，done:Event 或 stop:Event 终止循环，无返回，数据库故障仅记脱敏告警。"""
    while not done.wait(20) and not stop.is_set():
        try:
            if not renew(lease):
                break
        except SQLAlchemyError:
            LOG.warning("任务续租失败 job=%s", lease.job)


def run_once(stop: threading.Event | None = None) -> bool:
    """尝试执行一次，stop:Event|None 为关闭信号，返回是否领取 bool，数据库不可用时抛驱动异常。"""
    stop = stop or threading.Event()
    lease = claim()
    if not lease:
        return False
    done = threading.Event()
    keeper = threading.Thread(target=heartbeat, args=(lease, done, stop), daemon=True)
    keeper.start()
    try:
        try:
            process(lease, stop)
            LOG.info("任务完成 job=%s", lease.job)
        except LostLease:
            raise
        except Exception as exc:
            # 未知异常不泄露上游正文、凭据、磁盘路径或 SQL 绑定参数。
            reason = str(exc) if isinstance(exc, ClipError) else "内部处理异常，请用任务编号查询服务日志后重试"
            if isinstance(exc, OSError) and exc.errno in {errno.ENOSPC, errno.EDQUOT}:
                reason = "工作进程临时空间不足，请释放空间后从检查点恢复"
            LOG.error("任务处理失败 job=%s category=%s", lease.job, type(exc).__name__)
            advance(lease, "处理失败", reason, status="failed", error=reason)
    except LostLease:
        LOG.info("租约失效或进程退出，放弃提交 job=%s", lease.job)
    finally:
        done.set()
        keeper.join(timeout=2)
    return True


def serve(stop: threading.Event) -> None:
    """持续领取直至 stop:Event 置位，无返回，异常退避并记录类别，避免工作线程静默退出。"""
    while not stop.is_set():
        try:
            if not run_once(stop):
                stop.wait(0.6)
        except Exception as exc:
            LOG.error("队列暂时不可用 category=%s", type(exc).__name__)
            stop.wait(3)


if __name__ == "__main__":
    import signal

    shutdown = threading.Event()

    def request_shutdown(number: int, frame: object) -> None:
        """接收信号 number:int 与栈帧 frame:object，通知工作循环退出，无返回，无异常。"""
        shutdown.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    serve(shutdown)
