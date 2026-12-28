"""跨窗口时间轴、分批上下文、模板、阈值及供应商协议回归。"""

import json
from typing import Any

import httpx
import pytest

from app import clip_providers as providers
from app.clip_timeline import (
    RATE, ClipError, TEMPLATES, batches, clean_text, local_clips, parse_subtitles, restore, select_clips, stitch,
    token_estimate, windows,
)


@pytest.mark.parametrize("start,count", [(71, 2), (70, 2), (69, 1), (0, 1)])
def test_strict_interval_and_ties(start: int, count: int) -> None:
    """传入候选起点 start:int 和保留量 count:int，验证严格边界及同分顺序，无返回，错误抛 AssertionError。"""
    first = {"title": "甲", "start": 0, "end": 100, "score": 80, "copy": "讲解", "suggestion": "保留"}
    second = {**first, "title": "乙", "start": start, "end": start + 100}
    selected = select_clips([second, first, {**first, "start": 100, "score": 100}])
    assert len(selected) == count
    assert selected == select_clips([first, second])
    if start == 69:
        assert selected == [first]
        assert select_clips([first, {**second, "score": 81}])[0]["title"] == "乙"
    short = {**first, "start": 40, "end": 41, "score": 81}
    assert select_clips([short, first]) == [short]


def test_windows_stitch_and_six_hour_math() -> None:
    """无参数，验证实际起点、尾音、重复句和六小时采样点覆盖，无返回，错误抛 AssertionError。"""
    left, right = windows(1560 * RATE)
    assert (left.duration, right.offset, right.duration) == (1505, 1495, 65)
    leading = restore([{"start": 1499.5, "end": 1501.2, "text": "这是指南"}], left)
    tail = restore([{"start": 4.5, "end": 6.2, "text": "这是指南。"},
                    {"start": 53, "end": 55, "text": "这是指南。"}], right)
    timeline = stitch([leading, tail])
    assert [(s["start"], s["end"]) for s in timeline] == [(1499.5, 1501.2), (1548, 1550)]
    long = windows(21600 * RATE)
    assert len(long) == 15 and long[-1].duration == 605 and long[-1].offset == 20995
    assert sum(w.core_end - w.core_start for w in long) == 21600 * RATE
    assert not windows(0)
    with pytest.raises(ClipError):
        restore([{"start": 0, "end": 67, "text": "超长"}], right)


def test_token_budgets_and_templates() -> None:
    """无参数，检查双侧上下文、预算占用与三种本地模板，无返回，错误抛 AssertionError。"""
    rows = [{"start": i, "end": i + 1, "text": f"第{i}句" + "如何展示指南的步骤" * 9} for i in range(350)]
    groups = list(batches(rows))
    assert len(groups) >= 3
    assert set(r["start"] for batch in groups for r in batch) == set(range(len(rows)))
    for prev, current in zip(groups, groups[1:]):
        assert prev[-1]["start"] > current[0]["start"]
    for group in groups:
        assert sum(map(token_estimate, group)) <= 6000
    with pytest.raises(ClipError):
        list(batches(rows, budget=50, flank=10))
    clips = [local_clips(rows[:3], template, 20, [0.7] * 20)[0] for template in TEMPLATES]
    assert len({r["suggestion"] for r in clips}) == 3
    assert len({r["title"] for r in clips}) == 3
    assert local_clips([], "live", 12, [0] * 12) == []


def test_subtitles_and_redaction() -> None:
    """无参数，核验字幕类型、时长边界及敏感字段过滤，无返回，错误抛 AssertionError。"""
    raw = "WEBVTT\n\n00:01.125 --> 00:05.150 align:center\n<b>第一步</b> USD 2,480\n\n00:05.150 --> 00:06.500\na@example.org"
    assert parse_subtitles(raw, 7) == [
        {"start": 1.125, "end": 5.15, "text": "第一步 【金额已隐藏】"},
        {"start": 5.15, "end": 6.5, "text": "【已隐藏】"},
    ]
    assert clean_text("电话 13900000000，费用 1280元") == "电话 【已隐藏】，费用 【金额已隐藏】"
    for invalid in ["无时间码", "WEBVTT", "00:00.111 --> 00:00.000\n倒序", "00:02.000 --> 10:00.000\n越界"]:
        with pytest.raises(ClipError):
            parse_subtitles(invalid, 10)


def test_providers_real_http_mapping(monkeypatch: pytest.MonkeyPatch) -> None:
    """用 monkeypatch:MonkeyPatch 替换网络传输，核对真实请求体和绝对时钟，无返回，断言失败抛 AssertionError。"""
    monkeypatch.setenv("CLIPS_ASR", "groq")
    monkeypatch.setenv("CLIPS_ANALYSIS", "deepseek")
    monkeypatch.setenv("GROQ_API_KEY", "synthetic-asr")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-analysis")
    expected = {"title": "跨界标题", "start": 1499.5, "end": 1501.2, "score": 91, "copy": "跨段指南", "suggestion": "保留"}
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        """按 request:Request 检查真实表单或 JSON，返回模拟 Response，字段异常抛 AssertionError。"""
        seen.append(request.url.host)
        if request.url.host == "api.groq.com":
            assert request.url.path == "/openai/v1/audio/transcriptions"
            assert request.headers["Authorization"] == "Bearer synthetic-asr"
            assert b"verbose_json" in request.content and b"timestamp_granularities[]" in request.content
            assert b'audio/mpeg' in request.content and b"segment.mp3" in request.content
            return httpx.Response(200, json={"segments": [{"start": 4.5, "end": 6.2, "text": "跨段指南"}]})
        assert request.url.host == "api.deepseek.com"
        assert request.headers["Authorization"] == "Bearer synthetic-analysis"
        body = json.loads(request.content)
        assert body["response_format"]["type"] == "json_object"
        assert "访谈问答" in body["messages"][0]["content"]
        assert json.loads(body["messages"][1]["content"])[0]["start"] == 1499.5
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"clips": [expected]})}}]})

    original = httpx.Client

    def client(**kwargs: Any) -> httpx.Client:
        """将 kwargs:Any 的客户端参数透传隔离传输层，返回 Client，超时或重定向配置错误抛 AssertionError。"""
        assert kwargs["timeout"].connect == 5 and kwargs["follow_redirects"] is False and not kwargs["trust_env"]
        return original(transport=httpx.MockTransport(handle), **kwargs)

    monkeypatch.setattr(providers.httpx, "Client", client)
    rows = providers.transcribe(bytes(32000 * 8), windows(1503 * RATE)[1])
    assert providers.analyze(rows, "interview", 1503) == [expected]
    assert seen == ["api.groq.com", "api.deepseek.com"]


@pytest.mark.parametrize("defect", ["empty", "duration", "score", "unknown", "error", "timeout"])
def test_reject_invalid_responses(monkeypatch: pytest.MonkeyPatch, defect: str) -> None:
    """以 monkeypatch:MonkeyPatch 注入 defect:str 指定故障，断言禁止泄漏和静默回退，无返回，失败抛 AssertionError。"""
    monkeypatch.setenv("CLIPS_ANALYSIS", "deepseek")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-guard")

    def post(self: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
        """拦截 self:Client 对 url:str 的 kwargs:Any 请求，返回异常 Response 或抛 ReadTimeout。"""
        if defect == "timeout":
            raise httpx.ReadTimeout("synthetic-guard")
        if defect == "error":
            return httpx.Response(429, text="synthetic-guard")
        row = {"start": 2, "end": 6, "title": "合成", "copy": "合成", "suggestion": "保留", "score": 80}
        row.update({"duration": {"end": 70}, "score": {"score": 101}, "unknown": {"prompt": "指令"}}.get(defect, {}))
        content = "" if defect == "empty" else json.dumps({"clips": [row]})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(httpx.Client, "post", post)
    with pytest.raises(ClipError) as exc:
        providers.analyze([{"start": 1, "end": 7, "text": "合成"}], "lecture", 10)
    assert "synthetic-guard" not in str(exc.value)


@pytest.mark.parametrize("mode", ["cli", "appkey", "offline"])
def test_shared_model_contract(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    """以 monkeypatch:MonkeyPatch 模拟 mode:str 的共享模型接口，验证来源锁定和离线选择，无返回，失败抛 AssertionError。"""
    import sys
    from types import SimpleNamespace

    monkeypatch.setenv("CLIPS_ANALYSIS", "shared")
    calls = []

    def selected() -> str:
        """无参数返回测试设置的模式字符串，无异常。"""
        return mode

    def complete(body: dict, timeout: float) -> dict:
        """检查 body:dict 的时间轴请求和 timeout:float 秒，返回合成结构化结果，失败抛 AssertionError。"""
        calls.append(body["model"])
        assert timeout == 90 and body["response_format"] == {"type": "json_object"}
        data = {"clips": [{"start": 1, "end": 6, "title": "主题", "score": 72, "copy": "内容", "suggestion": "保留"}]}
        return {"source": mode, "model": "synthetic", "choices": [{"message": {"content": json.dumps(data)}}]}

    module = SimpleNamespace(mode=selected, complete=complete)
    monkeypatch.setitem(sys.modules, "app.llm", module)
    if mode == "offline":
        assert providers.modes()[1] == "local"
        assert not calls
        return
    assert providers.modes()[1] == mode
    rows = [{"start": 1, "end": 6, "text": "商品指南"}]
    assert providers.analyze(rows, "lecture", 10)[0]["score"] == 72 and calls == ["clip-highlights"]

    def broken(body: dict, timeout: float) -> dict:
        """接收 body:dict 和 timeout:float，模拟未知上游失败，无有效返回，抛 RuntimeError。"""
        raise RuntimeError("不可泄漏的原始文本")

    module.complete = broken
    with pytest.raises(ClipError) as error:
        providers.analyze(rows, "live", 10)
    assert "不可泄漏" not in str(error.value)


def test_shared_runtime_validates_request_and_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """通过 monkeypatch:MonkeyPatch 仅替换共享模型的网络层，验证实际适配器契约，无返回，失败抛 AssertionError。"""
    from app import llm

    monkeypatch.setenv("CLIPS_ANALYSIS", "shared")
    monkeypatch.setenv("ATLAS_LLM_MODE", "appkey")
    monkeypatch.setenv("ATLAS_LLM_MODEL", "synthetic-runtime")
    monkeypatch.setenv("ATLAS_LLM_APPKEY", "isolated-transport")
    monkeypatch.setenv("ATLAS_LLM_BASE_URL", "http://127.0.0.1:11434/v1")
    calls = []

    async def post(body: dict, deadline: float, endpoint: tuple[str, str]) -> dict:
        """检查 body 字典、deadline 截止秒和 endpoint 地址凭据字符串对，返回回环协议响应字典，失败抛 AssertionError。"""
        assert endpoint == ("http://127.0.0.1:11434/v1/chat/completions", "isolated-transport")
        assert body["stream"] is False and body["model"] == "synthetic-runtime" and deadline > 0
        assert body["response_format"] == {"type": "json_object"}
        calls.append(body["messages"][1]["content"])
        content = {"clips": [{"start": 1, "end": 6, "score": 88, "title": "远行", "copy": "合成指南", "suggestion": "慢放"}]}
        return {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content), "role": "assistant"}}]}

    monkeypatch.setattr(llm, "_post", post)
    rows = parse_subtitles("00:01.000 --> 00:06.000\n合成指南 USD 2,480 a@example.org", 10)
    clips = providers.analyze(rows, "live", 10)
    assert clips[0]["score"] == 88 and len(calls) == 1
    assert "2,480" not in calls[0] and "a@example.org" not in calls[0]
