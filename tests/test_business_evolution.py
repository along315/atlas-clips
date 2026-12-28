"""P09 业务复审。只使用本机临时数据库、合成音轨、回环协议和显式授权的本地模型。"""

import hashlib
import json
import os
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app import clip_delivery, clip_providers, clip_sources, clip_worker, domain
from app.clip_media import run_media, sample_audio
from app.clip_store import Audio, Checkpoint, Delivery, Job
from app.clip_timeline import ClipError, batches, local_clips, token_estimate
from app.core import Account, Actor, SessionLocal

CAPTIONS = """1
00:00:01,000 --> 00:00:04,000
折叠露营灯可以挂在帐篷顶部。

2
00:00:04,000 --> 00:00:08,000
按两次按钮切换到柔光模式，适合夜间阅读。
"""


@pytest.fixture(autouse=True)
def manual(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 monkeypatch:MonkeyPatch 关闭后台轮询并隔离网络模式，无返回，补丁失败抛测试异常。"""
    monkeypatch.setenv("CLIPS_WORKER", "0")
    monkeypatch.setenv("CLIPS_ASR", "local")
    monkeypatch.setenv("CLIPS_ANALYSIS", "local")


@pytest.fixture(scope="module")
def track() -> bytes:
    """无参数，生成带静音和强弱变化的合成测试信号，返回 MP3 字节，编码失败抛 ClipError。"""
    return run_media(["ffmpeg", "-v", "error", "-f", "lavfi", "-i",
                      "sine=frequency=477:sample_rate=16000:duration=12", "-af", "afade=t=in:d=4,afade=t=out:st=7:d=4",
                      "-ac", "1", "-b:a", "64k", "-f", "mp3", "pipe:1"])


def upload(client: TestClient, audio: bytes, sku: str | None = "LAMP-X7", **fields: str) -> httpx.Response:
    """以 client:TestClient 上传 audio:bytes、sku:str|None 与 fields:str 表单项，返回 Response，通信故障抛客户端异常。"""
    form = {"title": "户外装备操作演示", "original_bytes": str(len(audio) * 4), "template": "live", **fields}
    if sku is not None:
        form["product_id"] = sku
    return client.post("/api/jobs", data=form, files={"audio": ("renamed.mp3", audio, "audio/mpeg")})


def run(client: TestClient, path: str) -> dict:
    """显式调度一次并用 client:TestClient 读取 path:str，返回任务详情字典，未领取任务抛 AssertionError。"""
    assert clip_worker.run_once()
    return client.get(path).raise_for_status().json()


@pytest.mark.skipif(not os.getenv("P09_WHISPER_MODEL") or not os.getenv("P09_ASR_TRACK"), reason="未指定本地权重与跨窗合成音轨")
def test_native_whisper_boundary(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """用 client:TestClient 和 monkeypatch:MonkeyPatch 验证真实无字幕跨窗识别，无返回，权重、时钟或内容不符抛断言异常。"""
    model, audio = Path(os.environ["P09_WHISPER_MODEL"]), Path(os.environ["P09_ASR_TRACK"])
    monkeypatch.setenv("ATLAS_ENV", "production")
    monkeypatch.setenv("CLIPS_AUTO_FEEDBACK", "0")
    monkeypatch.setenv("CLIPS_ASR", "whisper")
    monkeypatch.setenv("CLIPS_WHISPER_MODEL", str(model))
    monkeypatch.setenv("CLIPS_LANGUAGE", "en")
    with model.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    monkeypatch.setenv("CLIPS_WHISPER_SHA256", digest)
    state = client.get("/api/jobs").raise_for_status().json()
    assert state["asr_ready"] and not state["sample_available"]
    job = upload(client, audio.read_bytes(), "SYNTH-AUDIO").raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    done = run(client, path)
    assert done["status"] == "completed", done["error"]
    assert done["provenance"]["asr_model"] == "whisper.cpp:" + digest
    assert done["feedback_status"] == "manual" and done["metrics"]["audio_windows"] == 2
    assert len(done["transcript"]) == 3 and len(done["clips"]) == 3
    for phrase, position in (("travel store", 125), ("two travel guides", 1498.8), ("tomorrow morning", 1548)):
        matches = [row for row in done["transcript"] if phrase in row["text"].casefold()]
        assert len(matches) == 1 and abs(matches[0]["start"] - position) < 0.7
        assert any(item["start"] == matches[0]["start"] and item["end"] == matches[0]["end"] for item in done["clips"])
    assert done["transcript"][1]["start"] < 1500 < done["transcript"][1]["end"]
    assert not clip_delivery.run_feedback()
    with SessionLocal() as db:
        assert db.scalar(select(Audio.job_id)) is None and db.scalar(select(Checkpoint.job_id)) is None


@pytest.mark.skipif(os.getenv("ATLAS_LLM_LIVE") != "1", reason="未显式启用回环 CLI 实测")
def test_local_cli_timeline(monkeypatch: pytest.MonkeyPatch) -> None:
    """由 monkeypatch:MonkeyPatch 指定本地模型，验证候选与真实输入时钟，无返回，非法来源或结构抛断言异常。"""
    assert os.environ["OLLAMA_HOST"] in ("http://127.0.0.1:11544", "http://127.0.0.1:11434")
    monkeypatch.setenv("ATLAS_LLM_MODE", "cli")
    monkeypatch.setenv("ATLAS_LLM_MODEL", "qwen2.5:3b")
    monkeypatch.setenv("CLIPS_ANALYSIS", "shared")
    monkeypatch.setenv("CLIPS_ANALYSIS_TIMEOUT", "300")
    rows = [{"start": 1.0, "end": 5.0, "text": "今天我们测试一盏折叠露营灯。"},
            {"start": 5.0, "end": 11.0, "text": "旋转底座打开支架，可以挂在帐篷顶部。"},
            {"start": 11.0, "end": 17.0, "text": "按两次按钮切换到柔光模式，适合夜间阅读。"},
            {"start": 17.0, "end": 23.0, "text": "收起支架以后，灯体可以装进口袋。"}]
    clips = clip_providers.analyze(rows, "live", 26)
    assert clips and any(word in str(clips) for word in ("露营灯", "支架", "柔光", "帐篷"))
    for clip in clips:
        assert clip["start"] in {r["start"] for r in rows} and clip["end"] in {r["end"] for r in rows}
        assert clip["end"] > clip["start"] and 0 <= clip["score"] <= 100


@pytest.fixture
def compatible(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[list, list]]:
    """用 monkeypatch:MonkeyPatch 指向回环 ASR，迭代一次请求与应答列表二元组，端口不可用抛 OSError。"""
    received, replies = [], []

    class Handler(BaseHTTPRequestHandler):
        """在测试进程内接收真实 multipart 并逐条给出协议样本，全程不访问公网。"""

        def do_POST(self) -> None:
            """无额外参数，读取带长度的表单并写回本地 JSON，无返回，网络异常抛 OSError。"""
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, self.headers.get("Authorization"), raw))
            status, body = replies.pop(0) if replies else (503, {"error": "无可用响应"})
            data = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, format: str, *args: Any) -> None:
            """接收 format:str 和 args:Any 的服务器诊断并丢弃，避免输出表单内容，无返回，无异常。"""

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setenv("CLIPS_ASR", "compatible")
        monkeypatch.setenv("CLIPS_ASR_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
        monkeypatch.setenv("CLIPS_LANGUAGE", "zh")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield received, replies
        finally:
            server.shutdown()
            thread.join(timeout=5)


def test_production_empty_store_and_subtitles(client: TestClient, other_client: TestClient, reviewer_client: TestClient,
                                               monkeypatch: pytest.MonkeyPatch, track: bytes) -> None:
    """用三种 TestClient、monkeypatch:MonkeyPatch 和 track:bytes 检验空库、强制来源及商品隔离，无返回，错误抛 AssertionError。"""
    monkeypatch.setenv("ATLAS_ENV", "production")
    state = client.get("/api/jobs").raise_for_status().json()
    assert state["production"] and not state["sample_available"] and not state["asr_ready"] and not state["items"]
    assert state["auto_feedback"] and "字幕" in state["asr_note"]
    for url in ("/api/sample", "/api/sample/subtitles"):
        assert client.get(url).status_code == 404
    with SessionLocal() as db, pytest.raises(ClipError, match="演示"):
        domain.seed(db, "shop-a")
    assert upload(client, track, sku=None, subtitles=CAPTIONS).status_code == 422
    assert upload(client, track).status_code == 422
    monkeypatch.setenv("CLIPS_ASR", "whisper")
    assert upload(client, track).status_code == 503
    monkeypatch.setenv("CLIPS_ASR", "compatible")
    assert upload(client, track).status_code == 503
    assert upload(reviewer_client, track, subtitles=CAPTIONS).status_code == 403
    assert not client.get("/api/jobs").json()["items"]
    job = upload(client, track, subtitles=CAPTIONS).raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    done = run(client, path)
    assert done["status"] == "completed" and done["product_id"] == "LAMP-X7"
    assert done["asr_mode"] == "subtitles" and done["provenance"]["asr_model"] == "srt-vtt-v1"
    assert done["feedback_status"] == "manual" and not clip_delivery.run_feedback()
    assert done["clips"][0]["start"] == 1 and done["clips"][0]["end"] == 8
    assert "折叠露营灯" in done["clips"][0]["copy"] and "相对音强" in done["clips"][0]["evidence"]
    assert other_client.post(path + "/feedback").status_code == 404
    assert reviewer_client.post(path + "/feedback").status_code == 403


def test_sample_reupload_blocked(client: TestClient, monkeypatch: pytest.MonkeyPatch, track: bytes, tmp_path: Path) -> None:
    """用 client:TestClient、monkeypatch:MonkeyPatch、track:bytes 和 tmp_path:Path 验证改名、重编码、旧任务的样本隔离，无返回，错误抛 AssertionError。"""
    audio = sample_audio()
    excerpt = tmp_path / "excerpt.mp4"
    excerpt.write_bytes(domain.demo_excerpt())
    partial = sample_audio(excerpt)
    caption = "00:00:01.000 --> 00:00:05.000\n<b>打开服务包，先找到两份指南。</b>"
    existing = upload(client, track, subtitles=caption).raise_for_status().json()
    path = "/api/jobs/" + existing["id"]
    done = run(client, path)
    assert done["status"] == "completed"
    with SessionLocal.begin() as db:
        job = db.get(Job, done["id"])
        assert job.provenance["demo"]
        # 复现旧版下载后重传且缺失演示标志的情况，验证发布时仍会查实际转写。
        job.provenance = {**job.provenance, "demo": False}
    monkeypatch.setenv("ATLAS_ENV", "production")
    for submitted in (audio, partial):
        response = upload(client, submitted, subtitles=CAPTIONS)
        assert response.status_code == 422 and "演示" in response.text
    for submitted_text in (caption, CAPTIONS + "\n" + caption):
        assert upload(client, track, subtitles=submitted_text).status_code == 422
    assert client.post(path + "/feedback").status_code == 409
    url = path + "/clips/" + done["clips"][0]["id"] + "/publish"
    assert client.post(url, files={"file": ("clip.mp4", b"untrusted")}).status_code == 409
    with SessionLocal() as db:
        assert db.scalar(select(Delivery.key)) is None


def test_compatible_empty_retry_and_auto_feedback(client: TestClient, monkeypatch: pytest.MonkeyPatch,
                                                   track: bytes, compatible: tuple[list, list]) -> None:
    """通过 client:TestClient、monkeypatch:MonkeyPatch、track:bytes 和 compatible:tuple 测试空结果恢复与回流退避，无返回，错误抛 AssertionError。"""
    requests, replies = compatible
    monkeypatch.setenv("ATLAS_ENV", "production")
    replies.extend([(200, {"segments": []}),
                    (200, {"model": "whisper-1", "segments": [{"start": 1.2, "end": 5.4,
                                                             "text": "折叠灯操作步骤，咨询 test@example.org"}]})])
    job = upload(client, track, sku="CUSTOM-001").raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    first = run(client, path)
    assert first["status"] == "failed" and "没有识别" in first["error"] and not first["transcript"]
    assert not clip_delivery.run_feedback()
    assert client.post(path + "/retry").raise_for_status().json()["status"] == "queued"
    done = run(client, path)
    assert done["status"] == "completed" and done["feedback_status"] == "pending"
    assert done["provenance"]["language"] == "zh" and done["provenance"]["asr_mode"] == "compatible"
    assert done["transcript"] == [{"start": 1.2, "end": 5.4, "text": "折叠灯操作步骤，咨询 【已隐藏】"}]
    assert len(requests) == 2 and not replies
    for url, token, payload in requests:
        assert url == "/v1/audio/transcriptions" and not token and b"verbose_json" in payload
        assert b"whisper-1" in payload and b"timestamp_granularities[]" in payload and b"audio/mpeg" in payload
        # 输入中段必须原字节存在，二次有损编码即使音量相近也无法满足这个断言。
        assert track[5000:18000] in payload
    sent = []

    def ingest(service: str, me: Actor, method: str, endpoint: str, **kwargs: Any) -> httpx.Response:
        """核对 service:str、me:Actor、method:str、endpoint:str 和 kwargs:Any，首发返回 503 再返回成功 Response，异常抛 AssertionError。"""
        assert (service, me.shop_id, method, endpoint) == ("atlas-conversations", "shop-a", "POST", "/api/ingest")
        sent.append(kwargs["json"])
        if len(sent) == 1:
            return httpx.Response(503, text="禁止回显的内容")
        return httpx.Response(201, json={"id": "pending-claim", "source": "P09", "external_id": sent[-1]["external_id"]})

    monkeypatch.setattr(clip_delivery, "peer", ingest)
    assert clip_delivery.run_feedback() and not clip_delivery.run_feedback()
    failed = client.get(path).raise_for_status().json()
    assert failed["feedback_status"] == "failed" and failed["feedback_attempts"] == 1
    assert "503" in failed["feedback_error"] and "禁止回显" not in str(failed)
    with SessionLocal.begin() as db:
        db.execute(update(Job).where(Job.id == job["id"]).values(feedback_after=time.time() - 1))
    assert clip_delivery.run_feedback() and not clip_delivery.run_feedback()
    final = client.get(path).raise_for_status().json()
    assert final["feedback_status"] == "sent" and final["feedback_attempts"] == 2 and not final["feedback_error"]
    assert final["feedback_id"] == "pending-claim" and not final["delivery_errors"]
    assert sent[0] == sent[1] == {"source": "P09", "external_id": f"{job['id']}:transcript-v1-1",
                                  "product_id": "CUSTOM-001", "text": done["transcript"][0]["text"]}
    assert client.post(path + "/feedback").raise_for_status().json()["duplicate"] and len(sent) == 2


def test_selected_asset_validates_identity(client: TestClient, monkeypatch: pytest.MonkeyPatch,
                                           track: bytes, tmp_path: Path) -> None:
    """用 client:TestClient、monkeypatch:MonkeyPatch、track:bytes、tmp_path:Path 核验真实 MP4 和回执身份，无返回，失败抛断言异常。"""
    monkeypatch.setenv("ATLAS_ENV", "production")
    job = upload(client, track, subtitles=CAPTIONS).raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    done = run(client, path)
    clip = done["clips"][0]
    out = tmp_path / "export.mp4"
    run_media(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=160x90:rate=20:duration=7",
               "-ss", "1", "-f", "mp3", "-i", "pipe:0", "-t", "7", "-c:v", "libx264", "-preset", "ultrafast",
               "-c:a", "aac", "-movflags", "+faststart", str(out)], track)
    sent = []

    def ingest(service: str, me: Actor, method: str, endpoint: str, **kwargs: Any) -> httpx.Response:
        """按 service:str、me:Actor、method:str、endpoint:str 和 kwargs:Any 校验文件并返回两次不同回执 Response，错误抛 AssertionError。"""
        assert (service, me.shop_id, method, endpoint) == ("atlas-assets", "shop-a", "POST", "/api/assets/import")
        assert kwargs["files"]["file"][1].read() == out.read_bytes()
        payload = kwargs["data"]
        sent.append(payload)
        assert payload["product_id"] == "LAMP-X7" and "折叠露营灯" in payload["description"]
        assert payload["external_id"] == f"{job['id']}:{clip['id']}:v1" and payload["source"] == "P09"
        return httpx.Response(201, json={"id": "asset-test", "kind": "image" if len(sent) == 1 else "video",
                                        "source": "P09", "external_id": payload["external_id"]})

    monkeypatch.setattr(domain, "peer", ingest)
    assert not clip_delivery.run_feedback() and not sent
    url = path + "/clips/" + clip["id"] + "/publish"
    files = {"file": ("export.mp4", out.read_bytes(), "video/mp4")}
    assert client.post(url, files=files).status_code == 502
    assert not client.get(path).json()["clips"][0]["asset_id"]
    assert client.post(url, files=files).raise_for_status().json() == {"id": "asset-test", "duplicate": False}
    assert client.post(url, files=files).raise_for_status().json()["duplicate"] and len(sent) == 2
    assert client.get(path).json()["clips"][0]["asset_id"] == "asset-test"


@pytest.mark.parametrize("endpoint", ["http://service.invalid/v1", "https://user@service.invalid/v1",
                                       "https://service.invalid/v1?drop=1", "https://service.invalid/v1"])
def test_asr_configuration_fails_closed(monkeypatch: pytest.MonkeyPatch, endpoint: str) -> None:
    """按 monkeypatch:MonkeyPatch 和 endpoint:str 验证危险地址或缺失鉴权不会被启用，无返回，错误抛断言异常。"""
    monkeypatch.setenv("CLIPS_ASR_BASE_URL", endpoint)
    ok, note = clip_sources.asr_readiness("compatible")
    assert not ok and "ASR" in note and endpoint not in note
    with pytest.raises(ClipError):
        clip_sources.speech_endpoint()


def test_long_context_and_data_driven_scores() -> None:
    """无参数，核验超出默认重叠的长句仍有双侧上下文、音强和内容影响选段，无返回，错误抛 AssertionError。"""
    rows = [{"start": i, "end": i + 1, "text": str(i) + "甲" * 750} for i in range(19)]
    groups = list(batches(rows))
    assert len(groups) > 1 and all(sum(map(token_estimate, group)) <= 6000 for group in groups)
    for before, after in zip(groups, groups[1:]):
        assert before[-1]["start"] > after[0]["start"]
    weak = [{"start": 1, "end": 7, "text": "嗯嗯嗯。"}]
    rich = [{"start": 1, "end": 7, "text": "展示折叠支架如何使用，可以切换柔光模式。"}]
    scores = [local_clips(text, "live", 12, [level] * 12)[0]["score"]
              for text, level in ((weak, 0.1), (rich, 0.1), (rich, 0.8))]
    assert scores[0] < scores[1] < scores[2]
    assert local_clips([], "live", 8, [0, 0.3, 0.7, 0.5, 0, 0, 0, 0])[0]["end"] == 4
    assert not local_clips([{"start": 0, "end": 12, "text": "整片单句"}], "live", 12, [0.2] * 12)


def test_resume_rejects_model_change_and_revocation(client: TestClient, operator_client: TestClient,
                                                    monkeypatch: pytest.MonkeyPatch, track: bytes,
                                                    compatible: tuple[list, list]) -> None:
    """借助两个 TestClient、monkeypatch:MonkeyPatch、track:bytes 和 compatible:tuple 验证配置及撤权栅栏，无返回，错误抛 AssertionError。"""
    requests, replies = compatible
    monkeypatch.setenv("ATLAS_ENV", "production")
    job = upload(operator_client, track).raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    monkeypatch.setenv("CLIPS_ASR_MODEL", "other")
    assert "模型" in run(client, path)["error"] and not requests
    monkeypatch.delenv("CLIPS_ASR_MODEL")
    assert client.post(path + "/retry").status_code == 200
    replies.append((200, {"segments": [{"start": 1.1, "end": 6.1, "text": "如何打开折叠灯"}]}))
    assert run(client, path)["feedback_status"] == "pending" and len(requests) == 1
    with SessionLocal.begin() as db:
        db.execute(update(Account).where(Account.id == "operator-a").values(enabled=False))
    assert clip_delivery.run_feedback() and not clip_delivery.run_feedback()
    failed = client.get(path).raise_for_status().json()
    assert failed["feedback_status"] == "failed" and "权限" in failed["feedback_error"]
    with SessionLocal() as db:
        assert db.scalar(select(Delivery.key)) is None


def test_retry_empty_model_batch_and_bind_copy(client: TestClient, monkeypatch: pytest.MonkeyPatch, track: bytes) -> None:
    """用 client:TestClient、monkeypatch:MonkeyPatch 和 track:bytes 复现空候选、越段引用并检查恢复，无返回，错误抛 AssertionError。"""
    calls = []

    def analyze(rows: list[dict], template: str, duration: float) -> list[dict]:
        """核验 rows:list[dict]、template:str、duration:float 传参，返回两次协议样本，错误抛 AssertionError。"""
        assert template == "live" and duration > 11 and len(rows) == 2
        calls.append(rows)
        if len(calls) == 1:
            return []
        return [{"start": 1.0, "end": 4.0, "score": 73, "title": "帐篷里的灯", "suggestion": "保留悬挂演示",
                 "copy": rows[0]["text"] + rows[1]["text"]}]

    monkeypatch.setenv("CLIPS_ANALYSIS", "deepseek")
    monkeypatch.setattr(clip_providers, "analyze", analyze)
    job = upload(client, track, subtitles=CAPTIONS).raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    failed = run(client, path)
    assert failed["status"] == "failed" and "未检测到" in failed["error"]
    assert client.post(path + "/retry").status_code == 200
    done = run(client, path)
    assert done["status"] == "completed" and done["metrics"]["resumed_batches"] == 1
    assert len(calls) == 2 and done["clips"][0]["copy"] == calls[0][0]["text"]
    assert done["clips"][0]["score"] == 73 and "1句原文" in done["clips"][0]["evidence"]


def test_expired_delivery_cannot_write(client: TestClient, monkeypatch: pytest.MonkeyPatch, track: bytes) -> None:
    """通过 client:TestClient、monkeypatch:MonkeyPatch 和 track:bytes 模拟回执晚于租约，无返回，过期写入抛 AssertionError。"""
    job = upload(client, track, subtitles=CAPTIONS).raise_for_status().json()
    path = "/api/jobs/" + job["id"]
    assert run(client, path)["status"] == "completed"

    def delayed(*args: Any, **kwargs: Any) -> httpx.Response:
        """接收 args:Any 和 kwargs:Any 请求，在返回 Response 前过期条目，无效数据库操作抛驱动异常。"""
        with SessionLocal.begin() as db:
            db.execute(update(Delivery).where(Delivery.job_id == job["id"]).values(expires=time.time() - 1))
        return httpx.Response(201, json={"id": "stale-receipt"})

    monkeypatch.setattr(domain, "peer", delayed)
    assert client.post(path + "/feedback").status_code == 409
    assert not client.get(path).json()["feedback_id"]
    with SessionLocal() as db:
        receipt = db.scalar(select(Delivery).where(Delivery.job_id == job["id"]))
        assert receipt is not None and receipt.remote_id is None
