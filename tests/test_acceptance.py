"""独立验收 P09。覆盖音轨边界、真实任务、时间窗还原及重叠裁决。"""

import json
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.clip_timeline import RATE, restore, select_clips, stitch, windows


@pytest.mark.parametrize(("overlap", "expected"), [(2.9, 2), (3.0, 2), (3.1, 1)])
def test_overlap_threshold_uses_shorter_interval(overlap: float, expected: int) -> None:
    """验证不同长度片段的临界重叠。参数为交集秒数和预期保留数。无返回值，断言失败抛 AssertionError。"""
    low = {"start": 0, "end": 20, "title": "开场", "copy": "开场", "suggestion": "简剪", "score": 70}
    high = {**low, "start": 20 - overlap, "end": 30 - overlap, "score": 95, "title": "问答"}
    # 较长片排在前面，防止实现误用首段或并集作分母。
    for candidates in ([low, high], [high, low]):
        chosen = select_clips([*candidates, {**low, "start": 20, "score": 100}])
        assert high in chosen and len(chosen) == expected


def test_partial_window_restores_absolute_timeline() -> None:
    """验证跨二十五分钟的重复语句与尾段时间定位。无参数、无返回值，断言失败抛 AssertionError。"""
    left, right = windows(1508 * RATE)
    assert right.offset == 1495 and right.duration == 13
    first = restore([{"start": 1499, "end": 1501, "text": "跨段指南"}], left)
    tail = restore([
        {"start": 4, "end": 6, "text": "跨段指南"},
        {"start": 11.5, "end": 13, "text": "最后一步"},
    ], right)
    assert stitch([first, tail]) == [
        {"start": 1499, "end": 1501, "text": "跨段指南"},
        {"start": 1506.5, "end": 1508, "text": "最后一步"},
    ]


def test_audio_job_replay_and_resume_cursor(
    client: TestClient, other_client: TestClient, reviewer_client: TestClient, tmp_path: Path
) -> None:
    """核对真实音轨落库、权限与事件断点。参数为甲乙店管理员、审核员客户端及临时路径。无返回值，失败抛进程异常或 AssertionError。"""
    source = Path(__file__).resolve().parents[1] / "docs" / "samples" / "guide.mp4"
    output = tmp_path / "audio.mp3"
    subprocess.run([
        "ffmpeg", "-v", "error", "-i", str(source), "-t", "12", "-vn", "-ar", "16000",
        "-ac", "1", "-b:a", "64k", str(output),
    ], timeout=30, check=True)
    data = {
        "title": "远行指南合成讲解", "template": "lecture", "original_bytes": str(source.stat().st_size),
        "request_id": str(uuid4()), "subtitles": "1\n00:00:01,250 --> 00:00:09,750\n首先准备两份指南。",
    }
    files = {"audio": ("guide.mp3", output.read_bytes(), "audio/mpeg")}
    assert reviewer_client.post("/api/jobs", data=data, files=files).status_code == 403
    fake = {"audio": ("fake.mp3", source.read_bytes()[:4096], "audio/mpeg")}
    assert client.post("/api/jobs", data=data, files=fake).status_code in (400, 415, 422)
    assert client.get("/api/jobs").json()["items"] == []
    job = client.post("/api/jobs", data=data, files=files).raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    assert other_client.get(path).status_code == 404
    assert client.post("/api/jobs", data=data, files=files).json()["id"] == job["id"]
    deadline = time.monotonic() + 20
    while job["status"] in ("queued", "running") and time.monotonic() < deadline:
        time.sleep(0.05)
        job = client.get(path).raise_for_status().json()
    assert job["status"] == "completed" and job["progress"] == 100, job["error"]
    assert len(client.get("/api/jobs").json()["items"]) == 1
    assert job["audio_bytes"] == output.stat().st_size and job["asr_mode"] == "subtitles"
    assert job["transcript"][0]["start"] == 1.25 and job["clips"][0]["end"] == 9.75
    assert len(job["events"]) >= 2
    cursor = job["events"][-2]["id"]
    stream = client.get(path + "/events", headers={"Last-Event-ID": str(cursor)}).raise_for_status()
    events = [json.loads(line[5:]) for line in stream.text.splitlines() if line.startswith("data:")]
    assert [event["id"] for event in events] == [job["events"][-1]["id"]]
