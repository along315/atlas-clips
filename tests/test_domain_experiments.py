"""可独立复跑的长音频实验，不需要外部识别服务或真实原片。"""

import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clip_worker
from app.clip_media import run_media, validate_audio
from app.clip_store import Job, enqueue
from app.clip_timeline import Window
from app.core import Actor, SessionLocal


@pytest.mark.skipif(os.getenv("CLIPS_LONG_TEST") != "1", reason="长音频实验需约 1 GiB 临时可用空间，设置 CLIPS_LONG_TEST=1 启用")
def test_six_hours_real_audio(tmp_path: Path, session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """以 tmp_path:Path、session:Session 和 monkeypatch:MonkeyPatch 追踪六小时 MP3 实际窗口，无返回，偏差超限抛 AssertionError。"""
    source = tmp_path / "six-hours.mp3"
    # 36 秒恰含一千个 MPEG-2 帧，关闭储备池后独立帧可以重复且没有段间取整漂移。
    block = run_media(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=16000:duration=36",
                       "-af", "volume=enable='not(between(t,1,3))':volume=0", "-ac", "1", "-b:a", "64k",
                       "-reservoir", "0", "-id3v2_version", "0", "-write_xing", "0", "-f", "mp3", "pipe:1"])[:288000]
    assert len(block) == 288000
    with source.open("wb") as stream:
        for _ in range(600):
            stream.write(block)
    assert source.stat().st_size == 172800000
    duration = validate_audio(source)
    assert duration == 21600
    started = time.perf_counter()
    # 只构造音轨，original_bytes 设为音轨本身，禁止据此宣称测过视频上传节省量。
    job, _ = enqueue(session, Actor("operator-a", "operator", "shop-a", "操作员"), source, "long-audio",
                     title="六小时分窗实测", template="lecture", product_id="TRAVEL-01", sample=False,
                     original_bytes=source.stat().st_size, duration=duration, subtitles=[], asr_mode="local", analysis_mode="local")
    session.commit()
    committed = time.perf_counter()
    actual = []
    original = clip_worker.energies

    def observe(pcm: bytes, window: Window) -> list[float]:
        """采集 pcm:bytes 在 window:Window 内的逐秒实测能量，返回列表，格式异常抛 ValueError。"""
        values = original(pcm, window)
        actual.extend(values)
        return values

    monkeypatch.setattr(clip_worker, "energies", observe)
    assert clip_worker.run_once()
    with SessionLocal() as check:
        result = check.scalar(select(Job).where(Job.id == job.id, Job.shop_id == "shop-a"))
        assert result.status == "completed", result.error
        assert result.server_metrics["audio_windows"] == 15 and result.audio_bytes == 172800000
        assert len(actual) == 21600
        # 每段标记的第 1、2 秒应显著响于静音区，检查全程六百次，容差按一秒能量桶计算。
        for start in range(0, 21600, 36):
            assert min(actual[start + 1:start + 3]) > 1800 and actual[start + 8] < 1, start
        print(json.dumps({"audio_bytes": result.audio_bytes, "duration": result.duration,
                          "persist_ms": round(1000 * (committed - started)), "markers": 600,
                          "head_middle_tail": [actual[1], actual[10801], actual[21565]], **result.server_metrics}))


def test_short_sample_upload_accounting(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client:TestClient 和 monkeypatch:MonkeyPatch 隔离外部服务及计量合成样本上传，无返回，计量错误抛 AssertionError。"""
    from app.clip_media import LINKED_SAMPLE, sample_audio
    from app.core import AuditEvent

    monkeypatch.setenv("CLIPS_ASR", "local")
    monkeypatch.setenv("CLIPS_ANALYSIS", "local")
    source = LINKED_SAMPLE.stat().st_size
    audio = sample_audio()
    form = {"title": "合成直播上传计量", "template": "live", "original_bytes": str(source), "request_id": "measurement-a",
            "subtitles": LINKED_SAMPLE.with_suffix(".srt").read_text(encoding="utf-8")}
    for _ in range(2):
        job = client.post("/api/jobs", data=form, files={"audio": ("track.mp3", audio, "audio/mpeg")}).raise_for_status().json()
    assert job["audio_bytes"] == len(audio) and job["saved_percent"] == round((1 - len(audio) / source) * 100, 3)
    with SessionLocal() as session:
        events = list(session.scalars(select(AuditEvent).where(AuditEvent.shop_id == "shop-a", AuditEvent.action == "clips.upload",
                                                               AuditEvent.resource == job["id"])))
        assert len(events) == 2 and sum(e.detail["replay"] for e in events) == 1
        bodies = [e.detail["body_bytes"] for e in events]
        assert all(len(audio) < size < source for size in bodies)
        print(json.dumps({"original_bytes": source, "audio_bytes": len(audio), "body_bytes": bodies,
                          "net_saved_percent": job["saved_percent"], "duration": job["duration"]}))
