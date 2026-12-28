"""从浏览器契约到真实音频、任务租约、SSE 与下游投递的隔离集成测试。"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import clip_worker, domain
from app.clip_media import LINKED_SAMPLE, run_media
from app.clip_store import Audio, Checkpoint, Delivery, Job, LostLease, advance, claim, renew
from app.clip_timeline import ClipError, Window
from app.core import Actor, AuditEvent, SessionLocal


@pytest.fixture(autouse=True)
def manual_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 monkeypatch:MonkeyPatch 隔离供应商和后台线程，显式调度每次领取，无返回，配置失败抛测试异常。"""
    monkeypatch.setenv("CLIPS_WORKER", "0")
    monkeypatch.setenv("CLIPS_ASR", "local")
    monkeypatch.setenv("CLIPS_ANALYSIS", "local")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)


def speech(seconds: int = 12, channels: int = 1, rate: int = 16000, bitrate: str = "64k") -> bytes:
    """按 seconds:int、channels:int、rate:int、bitrate:str 从合成样本抽 MP3，返回 bytes，工具失败抛 ClipError。"""
    return run_media(["ffmpeg", "-v", "error", "-i", str(LINKED_SAMPLE), "-t", str(seconds), "-map", "0:a:0",
                      "-ac", str(channels), "-ar", str(rate), "-b:a", bitrate, "-f", "mp3", "pipe:1"])


def create(client: TestClient, audio: bytes, **extra: str) -> httpx.Response:
    """使用 client:TestClient 提交 audio:bytes 及 extra:str 可选字段，返回 Response，通信失败抛客户端异常。"""
    data = {"title": "远行服务包演示", "original_bytes": "5000000000", "template": "live", **extra}
    return client.post("/api/jobs", data=data, files={"audio": ("audio.mp3", audio, "audio/mpeg")})


def test_upload_whitelist_and_roles(client: TestClient, reviewer_client: TestClient, visitor_client: TestClient,
                                    operator_client: TestClient, other_client: TestClient) -> None:
    """向五种 TestClient 测试上传、查询与写入授权，无返回，越权或异常放行抛 AssertionError。"""
    valid = speech()
    assert create(reviewer_client, valid).status_code == 403
    assert visitor_client.get("/api/jobs").status_code == 403
    assert visitor_client.get("/api/sample").status_code == 403
    for bad in (speech(channels=2), speech(rate=44100), speech(bitrate="32k"), valid[:-12], valid + b"ftyp",
                LINKED_SAMPLE.read_bytes()[:8096], b""):
        assert create(client, bad).status_code == 422
    assert create(client, valid, shop_id="shop-b").status_code == 422
    assert create(client, valid, template="unknown").status_code == 422
    assert create(client, valid, subtitles="坏字幕").status_code == 422
    assert client.post("/api/jobs", files={"audio": ("a", valid), "video": ("b", b"mp4")}).status_code == 400
    assert client.get("/api/jobs").json()["items"] == []
    job = create(operator_client, valid, request_id="only-one").raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    assert job["original_bytes"] == 5_000_000_000 and job["audio_bytes"] == len(valid)
    assert job["saved_percent"] == round((1 - len(valid) / 5_000_000_000) * 100, 3)
    assert create(client, valid, request_id="only-one").json()["id"] == job["id"]
    assert create(client, valid, request_id="only-one", title="新的任务").status_code == 409
    assert create(other_client, valid, request_id="only-one").json()["id"] != job["id"]
    assert reviewer_client.get(path).status_code == 200
    for url in (path, path + "/events"):
        assert other_client.get(url).status_code == 404
    for endpoint in ("/feedback", "/retry"):
        assert other_client.post(path + endpoint).status_code == 404
        assert reviewer_client.post(path + endpoint).status_code == 403
    assert other_client.post(path + "/metrics", json={"upload_ms": 12}).status_code == 404
    assert client.post(path + "/metrics", json={"total_ms": 12}).status_code == 422
    assert client.post(path + "/metrics", json={"cut_ms": -50}).status_code == 422
    assert client.post(path + "/metrics", json={}).status_code == 422
    client.post(path + "/metrics", json={"peak_memory_bytes": 8192, "upload_ms": 125}).raise_for_status()
    latest = client.post(path + "/metrics", json={"peak_memory_bytes": 4096, "cut_ms": 66}).json()
    assert latest["metrics"] == {"upload_ms": 125, "cut_ms": 66, "peak_memory_bytes": 8192}
    assert client.get(path + "/events?after=99999").status_code == 409
    assert client.get(path + "/events", headers={"Last-Event-ID": "-3"}).status_code == 422


def test_claim_concurrency_and_fencing(client: TestClient) -> None:
    """用 client:TestClient 入队真实音频，同时领取及模拟宕机，无返回，重复领取或旧令牌可写抛 AssertionError。"""
    job = create(client, speech()).json()
    gate = threading.Barrier(4)

    def contest() -> Any:
        """等待全部线程后竞争一个任务，无参数，返回 Lease 或 None，同步超时抛 BrokenBarrierError。"""
        gate.wait(timeout=10)
        return claim()

    with ThreadPoolExecutor(max_workers=4) as pool:
        acquired = [future.result() for future in [pool.submit(contest) for _ in range(4)]]
    tokens = [token for token in acquired if token]
    assert len(tokens) == 1 and tokens[0].job == job["id"]
    old = tokens[0]
    advance(old, "分段转写", "窗口一完成", 45, ("audio:test", {"rows": []}))
    assert renew(old) and claim() is None
    with SessionLocal.begin() as db:
        db.execute(update(Job).where(Job.id == old.job, Job.shop_id == old.shop).values(lease_until=time.time() - 1))
    assert not renew(old)
    new = claim()
    assert new and old.token != new.token and new.job == old.job and new.shop == old.shop
    with pytest.raises(LostLease):
        advance(old, "错误终态", "禁止提交", 100, status="completed")
    advance(new, "恢复中", "保持进度", 10)
    state = client.get("/api/jobs/" + job["id"]).json()
    assert state["progress"] == 45 and state["status"] == "running" and state["attempts"] == 2
    assert [e["id"] for e in state["events"]] == [1, 2, 3, 4, 5]
    assert any("过期租约" in e["message"] for e in state["events"])
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Checkpoint)) == 1


def test_seed_two_shops_events_and_audio_cleanup(client: TestClient, other_client: TestClient, session: Session) -> None:
    """为 session:Session 生成两店样本，验证两端 TestClient 分流与断点续传，无返回，异常抛 AssertionError。"""
    for shop in ("shop-a", "shop-b"):
        domain.seed(session, shop)
        domain.seed(session, shop)
    session.commit()
    assert clip_worker.run_once() and clip_worker.run_once() and not clip_worker.run_once()
    for browser, expected in [(client, 28), (other_client, 7)]:
        items = browser.get("/api/jobs").json()["items"]
        assert len(items) == 1 and items[0]["sample"]
        path = "/api/jobs/" + items[0]["id"]
        response = browser.get("/api/sample").raise_for_status()
        assert response.headers["content-type"] == "video/mp4" and len(response.content) == items[0]["original_bytes"]
        job = browser.get(path).json()
        assert len(job["transcript"]) == expected and len(job["waveform"]) >= 35
        assert job["clip_count"] >= 2 and job["status"] == "completed"
        assert job["progress"] == 100 and job["attempts"] == 1 and job["metrics"]["audio_windows"] == 1
        assert all(0 <= value <= 1 for value in job["waveform"])
        assert all(c["start"] < c["end"] <= job["duration"] for c in job["clips"])
        if expected == 28:
            assert job["transcript"][25]["start"] == 125
        else:
            assert "两份" not in browser.get("/api/sample/subtitles").json()["subtitles"]
        streams = [browser.get(path + "/events?after=2"), browser.get(path + "/events", headers={"Last-Event-ID": "2"})]
        received = [[json.loads(l[5:]) for l in item.text.splitlines() if l.startswith("data:")] for item in streams]
        assert received[0] == received[1] == job["events"][2:]
        assert browser.get(path + "/events?after=" + str(job["events"][-1]["id"])).text == ""
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Audio)) == 0
        assert db.scalar(select(func.count()).select_from(Checkpoint)) == 0


@pytest.mark.parametrize("selected", [None, "appkey", "offline"])
def test_default_analysis_routes_by_text_source(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, selected: str | None,
) -> None:
    """用 client（TestClient）和 monkeypatch（配置补丁）检验 selected（str 或 None）下有无字幕两条路径，返回 None，失败抛 AssertionError。"""
    from app import llm

    monkeypatch.delenv("CLIPS_ANALYSIS")
    if selected is None:
        monkeypatch.delenv("ATLAS_LLM_MODE")
    else:
        monkeypatch.setenv("ATLAS_LLM_MODE", selected)
    expected = {None: "cli", "appkey": "appkey", "offline": "local"}[selected]
    calls: list[str] = []

    def complete(body: dict, timeout: float) -> dict:
        """核对 body（dict 时间轴请求）与 timeout（float 秒），返回 dict 模型响应，参数错误抛 AssertionError。"""
        content = body["messages"][1]["content"]
        assert timeout == 90 and "使用指南" in content and "13800000000" not in content
        calls.append(content)
        clip = {"start": 1, "end": 6, "title": "指南", "copy": "使用步骤", "suggestion": "保留", "score": 87}
        return {"source": expected, "choices": [{"message": {"content": json.dumps({"clips": [clip]})}}]}

    monkeypatch.setattr(llm, "complete", complete)
    audio = speech()
    assert client.get("/api/jobs").json()["analysis_mode"] == expected
    energy = create(client, audio).raise_for_status().json()
    assert (energy["asr_mode"], energy["analysis_mode"]) == ("local", "local")
    assert clip_worker.run_once()
    result = client.get("/api/jobs/" + energy["id"]).raise_for_status().json()
    assert result["status"] == "completed" and result["clips"] and not result["transcript"] and not calls
    assert any("仅按声音能量选段" in event["message"] for event in result["events"])

    # 已有字幕时不用向语音平台上传音频，即便部署者已启用语音识别。
    monkeypatch.setenv("CLIPS_ASR", "groq")
    subtitles = "1\n00:00:01,000 --> 00:00:06,000\n使用指南 13800000000"
    job = create(client, audio, subtitles=subtitles).raise_for_status().json()
    assert (job["asr_mode"], job["analysis_mode"]) == ("subtitles", expected)
    assert clip_worker.run_once()
    result = client.get("/api/jobs/" + job["id"]).raise_for_status().json()
    assert result["status"] == "completed" and result["clips"] and result["transcript"]
    assert len(calls) == (0 if selected == "offline" else 1)
    if calls:
        assert result["clips"][0]["score"] == 87


def test_default_model_failure_is_visible(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client（TestClient）和 monkeypatch（配置补丁）验证默认模型失败不会改走规则，返回 None，失败抛 AssertionError。"""
    from app import llm

    monkeypatch.delenv("CLIPS_ANALYSIS")
    monkeypatch.delenv("ATLAS_LLM_MODE")

    def unavailable(body: dict, timeout: float) -> dict:
        """接收 body（dict 请求）与 timeout（float 秒），无正常返回，抛 ModelError 模拟模型服务不可用。"""
        raise llm.ModelError("unavailable")

    monkeypatch.setattr(llm, "complete", unavailable)
    captions = "1\n00:00:01,000 --> 00:00:06,000\n使用指南"
    job = create(client, speech(), subtitles=captions).raise_for_status().json()
    assert clip_worker.run_once()
    result = client.get("/api/jobs/" + job["id"]).raise_for_status().json()
    assert result["status"] == "failed" and result["analysis_mode"] == "cli"
    assert "unavailable" in result["error"] and result["clips"] == []


def test_no_transcript_and_provider_failure(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """传入 client:TestClient 与 monkeypatch:MonkeyPatch 验证无语义路径和失败可恢复性，无返回，失败抛 AssertionError。"""
    job = create(client, speech()).json()
    assert clip_worker.run_once()
    path = "/api/jobs/" + job["id"]
    actual = client.get(path).json()
    assert actual["clips"] and not actual["transcript"] and actual["asr_mode"] == "local"
    assert client.post(path + "/feedback").status_code == 409
    assert client.post(path + "/retry").status_code == 409
    monkeypatch.setenv("CLIPS_ASR", "groq")
    failed = create(client, speech()).json()
    assert clip_worker.run_once()
    path = "/api/jobs/" + failed["id"]
    actual = client.get(path).json()
    assert actual["status"] == "failed" and "凭据" in actual["error"]
    assert client.post(path + "/retry").status_code == 200
    assert client.post(path + "/retry").status_code == 409


def test_two_windows_recover_only_failed_one(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client:TestClient 处理 26 分钟真实编码音轨，monkeypatch:MonkeyPatch 模拟边界 ASR 故障，无返回，失败抛 AssertionError。"""
    # 独立 MP3 帧未使用跨帧比特储备，可重复拼出真实可解码音频而无需提交大型二进制。
    block = run_media(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=660:sample_rate=16000:duration=12",
                       "-ac", "1", "-b:a", "64k", "-reservoir", "0", "-id3v2_version", "0", "-write_xing", "0",
                       "-f", "mp3", "pipe:1"])
    audio = (block * 131)[:round(1560 * 16000 / 576) * 288]
    seen = []

    def fake(pcm: bytes, window: Window) -> list[dict]:
        """核对 pcm:bytes 时长和 window:Window 起点，返回已换算合成转写，第二次故意抛 ClipError。"""
        seen.append(window.offset)
        assert abs(len(pcm) / 32000 - window.duration) < 0.25
        if len(seen) == 2:
            raise ClipError("第二个窗口临时中断")
        words = [{"start": 1499.5, "end": 1501.2, "text": "边界测试语句"}]
        if window.offset:
            words.append({"start": 1548, "end": 1555, "text": "尾段测试语句"})
        return words

    monkeypatch.setenv("CLIPS_ASR", "groq")
    monkeypatch.setattr(clip_worker.providers, "transcribe", fake)
    job = create(client, audio).raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    assert clip_worker.run_once()
    failed = client.get(path).json()
    assert failed["status"] == "failed" and failed["error"] == "第二个窗口临时中断"
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Checkpoint)) == 1
    assert client.post(path + "/retry").json()["status"] == "queued"
    assert clip_worker.run_once()
    done = client.get(path).json()
    assert done["status"] == "completed" and seen == [0, 1495, 1495]
    assert [r["start"] for r in done["transcript"]] == [1499.5, 1548]
    assert done["metrics"]["resumed_batches"] == 1 and done["metrics"]["audio_windows"] == 2
    assert [e["progress"] for e in done["events"]] == sorted(e["progress"] for e in done["events"])


def test_real_clip_and_transcript_delivery(client: TestClient, other_client: TestClient, reviewer_client: TestClient,
                                           monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """用三种 TestClient、monkeypatch:MonkeyPatch 和 tmp_path:Path 测试真成片及转写投递，无返回，失败抛 AssertionError。"""
    job = create(client, speech(), subtitles="1\n00:00:02,000 --> 00:00:07,000\n指南演示 USD 2,480\n").json()
    assert clip_worker.run_once()
    path = "/api/jobs/" + job["id"]
    clip = client.get(path).json()["clips"][0]
    publish = path + "/clips/" + clip["id"] + "/publish"
    output = tmp_path / "selected.mp4"
    run_media(["ffmpeg", "-v", "error", "-ss", "2", "-i", str(LINKED_SAMPLE), "-t", "5", "-preset", "ultrafast",
               "-c:v", "libx264", "-c:a", "aac", "-movflags", "+faststart", str(output)])
    files = {"file": ("selected.mp4", output.read_bytes(), "video/mp4")}
    assert client.post(publish, files={"file": ("original.mp4", LINKED_SAMPLE.read_bytes())}).status_code == 422
    assert other_client.post(publish, files=files).status_code == 404
    assert reviewer_client.post(publish, files=files).status_code == 403
    assert client.post(publish, files=files).status_code == 503
    assert client.get(path).json()["delivery_errors"][clip["id"]]
    sent = []

    def peer(service: str, me: Actor, method: str, endpoint: str, **kwargs: Any) -> httpx.Response:
        """检查 service:str、me:Actor、method:str、endpoint:str 和 kwargs:Any 的实际参数，返回模拟回执，错误抛 AssertionError。"""
        assert method == "POST" and me.shop_id == "shop-a"
        sent.append(endpoint)
        if service == "atlas-assets":
            assert endpoint == "/api/assets/import" and kwargs["files"]["file"][1].read() == output.read_bytes()
            payload = kwargs["data"]
            assert payload["source"] == "P09" and payload["external_id"] == f"{job['id']}:{clip['id']}:v1"
            assert "2.000–7.000" in payload["description"] and "2,480" not in payload["description"]
            return httpx.Response(201, json={"id": "asset-01"})
        assert endpoint == "/api/ingest" and service == "atlas-conversations"
        assert "2,480" not in kwargs["json"]["text"] and kwargs["json"]["source"] == "P09"
        return httpx.Response(200, json={"id": "pending-02"})

    monkeypatch.setattr(domain, "peer", peer)
    for duplicate in (False, True):
        assert client.post(publish, files=files).json() == {"id": "asset-01", "duplicate": duplicate}
        body = client.post(path + "/feedback").json()
        assert body["id"] == "pending-02" and body["duplicate"] is duplicate
    assert sent == ["/api/assets/import", "/api/ingest"]
    view = client.get(path).json()
    assert view["clips"][0]["asset_id"] == "asset-01" and view["feedback_id"] == "pending-02"
    assert view["delivery_errors"] == {}
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(Delivery)) == 2
        assert db.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == "clips.delivery.done")) == 2


def test_kill_claiming_process(client: TestClient) -> None:
    """通过 client:TestClient 入队并终止独立领取进程，核对过期前后行为，无返回，进程超时或失败抛断言异常。"""
    import subprocess
    import sys

    job = create(client, speech()).raise_for_status().json()
    # 子进程继承 conftest 的隔离库，领取成功才报告编号；只终止本测试创建的进程。
    code = "from app.clip_store import claim; import time; lease=claim(); print(lease.job,flush=True); time.sleep(45)"
    with subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True) as child:
        try:
            assert child.stdout.readline().strip() == job["id"]
            assert claim() is None
        finally:
            child.kill()
            child.wait(timeout=5)
    assert claim() is None
    with SessionLocal.begin() as db:
        db.execute(update(Job).where(Job.id == job["id"], Job.shop_id == "shop-a").values(lease_until=time.time() - 1))
    assert clip_worker.run_once()
    view = client.get("/api/jobs/" + job["id"]).json()
    assert view["status"] == "completed" and view["attempts"] == 2


def test_recover_multi_batch_analysis_and_feedback(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """以 client:TestClient 及 monkeypatch:MonkeyPatch 复现模型、回流分批恢复和重复提交，无返回，错误抛 AssertionError。"""
    monkeypatch.setenv("CLIPS_ANALYSIS", "deepseek")
    captions = "\n\n".join(f"{i}\n00:00:{i:02d},000 --> 00:00:{i+1:02d},000\n第{i}段" + "使用指南步骤" * 125 for i in range(11))
    counts = []
    delivered = []

    def analyze(rows: list[dict], template: str, duration: float) -> list[dict]:
        """核对 rows:list[dict]、template:str、duration:float，返回合成候选列表，模拟第二批抛 ClipError。"""
        counts.append(rows[0]["start"])
        if len(counts) == 2:
            raise ClipError("分析批次失败")
        return [{"start": rows[0]["start"], "end": rows[-1]["end"], "title": "合成片段",
                 "copy": "合成文案", "score": 79, "suggestion": "保留"}]

    def send(service: str, me: Actor, method: str, endpoint: str, **kwargs: Any) -> httpx.Response:
        """按 service:str、me:Actor、method:str、endpoint:str 验证 kwargs:Any 分批，返回含一次故障的 Response，异常抛 AssertionError。"""
        payload = kwargs["json"]
        assert 1 <= len(payload["text"]) <= 1800 and endpoint == "/api/ingest"
        delivered.append(payload["external_id"])
        if len(delivered) == 2:
            return httpx.Response(503, text="不应透传此文本")
        return httpx.Response(201, json={"id": payload["external_id"]})

    monkeypatch.setattr(clip_worker.providers, "analyze", analyze)
    monkeypatch.setattr(domain, "peer", send)
    job = create(client, speech(), subtitles=captions).raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    assert clip_worker.run_once()
    assert client.get(path).json()["status"] == "failed"
    assert client.post(path + "/retry").status_code == 200
    assert clip_worker.run_once()
    done = client.get(path).json()
    assert done["status"] == "completed" and counts.count(0) == 1 and counts[1] == counts[2]
    assert done["metrics"]["resumed_batches"] == 2
    failure = client.post(path + "/feedback")
    assert failure.status_code == 502 and "不应透传" not in failure.text
    assert client.get(path).json()["feedback_id"] is None
    response = client.post(path + "/feedback").raise_for_status().json()
    assert len(response["ids"]) == 6 and not response["duplicate"]
    assert delivered.count(delivered[0]) == 1 and delivered[1] == delivered[2]
    assert client.post(path + "/feedback").json()["duplicate"] and len(delivered) == 7


def test_concurrent_feedback_one_request(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client:TestClient 和 monkeypatch:MonkeyPatch 模拟前一请求未返回时的重复提交，无返回，重复投递抛 AssertionError。"""
    started, finish = threading.Event(), threading.Event()
    calls = []

    def slow_peer(*args: Any, **kwargs: Any) -> httpx.Response:
        """记录 args:Any 与 kwargs:Any 代表的跨仓投递，阻塞后返回 Response，超时抛 AssertionError。"""
        calls.append(kwargs["json"]["external_id"])
        started.set()
        assert finish.wait(10)
        return httpx.Response(201, json={"id": "pending"})

    monkeypatch.setattr(domain, "peer", slow_peer)
    job = create(client, speech(), subtitles="00:01.000 --> 00:05.000\n远行指南").json()
    assert clip_worker.run_once()
    path = "/api/jobs/" + job["id"] + "/feedback"
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.post, path)
        try:
            assert started.wait(5)
            assert client.post(path).status_code == 409
        finally:
            finish.set()
        assert first.result().json()["id"] == "pending"
    assert len(calls) == 1 and client.post(path).json()["duplicate"]


def test_upload_backpressure_and_disk_recovery(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client:TestClient、monkeypatch:MonkeyPatch 模拟并发和满盘，验证资源释放，无返回，错误抛 AssertionError。"""
    import errno
    from types import SimpleNamespace

    audio = speech()
    with domain.upload_slot:
        assert create(client, audio).status_code == 429
    with monkeypatch.context() as patch:
        def full_disk(path: str) -> SimpleNamespace:
            """为 path:str 返回零剩余容量的模拟对象，无异常。"""
            return SimpleNamespace(free=0)

        patch.setattr(domain.shutil, "disk_usage", full_disk)
        assert create(client, audio).status_code == 507
    assert client.get("/api/jobs").json()["items"] == []
    job = create(client, audio).raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    with monkeypatch.context() as patch:
        def broken_decode(path: Path, window: Window) -> bytes:
            """接收 path:Path 和 window:Window，模拟磁盘已满，始终抛 OSError，无正常字节返回。"""
            raise OSError(errno.ENOSPC, "磁盘已满")

        patch.setattr(clip_worker, "decode", broken_decode)
        assert clip_worker.run_once()
    assert "空间不足" in client.get(path).json()["error"]
    assert client.post(path + "/retry").status_code == 200
    assert clip_worker.run_once() and client.get(path).json()["status"] == "completed"
