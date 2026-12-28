"""正式数据与合成素材隔离、语音配置预检、持久化任务的模型来源核对。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
from array import array
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from .clip_media import LINKED_SAMPLE, run_media
from .clip_timeline import ClipError, Window, restore

ASR_MODES = frozenset({"whisper", "compatible", "groq"})


def production() -> bool:
    """无参数，返回当前是否为正式部署的 bool，不抛异常。"""
    return os.getenv("ATLAS_ENV", "").strip().lower() == "production"


def auto_feedback() -> bool:
    """无参数，返回当前部署是否自动回流真实识别结果的 bool，非法开关抛 ClipError。"""
    value = os.getenv("CLIPS_AUTO_FEEDBACK", "1" if production() else "0")
    if value not in {"0", "1"}:
        raise ClipError("CLIPS_AUTO_FEEDBACK 只能设置为 0 或 1")
    return value == "1"


def sample_available() -> bool:
    """无参数，返回允许下载且存在内置样本的 bool，不抛异常。"""
    return not production() and LINKED_SAMPLE.is_file() and LINKED_SAMPLE.with_suffix(".srt").is_file()


def language() -> str:
    """无参数，返回配置的 ISO 语言代码或 auto 字符串，格式异常抛 ClipError。"""
    value = os.getenv("CLIPS_LANGUAGE", "auto").lower()
    if not re.fullmatch(r"[a-z]{2,3}|auto", value):
        raise ClipError("CLIPS_LANGUAGE 请填写语言代码或 auto")
    return value


def setting(name: str, default: int, low: int, high: int) -> int:
    """读取 name:str 对应整数，缺省取 default:int，返回 low:int 至 high:int 间的 int，越界抛 ClipError。"""
    try:
        number = int(os.getenv(name, str(default)))
    except ValueError as exc:
        raise ClipError(f"{name} 需要整数") from exc
    if not low <= number <= high:
        raise ClipError(f"{name} 需在 {low} 至 {high} 之间")
    return number


def local_model() -> Path:
    """无参数，返回已安装的本地 GGML 模型绝对 Path，缺文件或依赖时抛 ClipError。"""
    location = os.getenv("CLIPS_WHISPER_MODEL", "")
    path = Path(location)
    if not location or not path.is_file() or not os.access(path, os.R_OK):
        raise ClipError("本地 Whisper 模型不可用，请配置 CLIPS_WHISPER_MODEL 或上传字幕")
    if not importlib.util.find_spec("pywhispercpp") or not importlib.util.find_spec("numpy"):
        raise ClipError("本地 Whisper 缺少 pywhispercpp 或 numpy 依赖")
    return path.resolve()


@lru_cache(maxsize=4)
def model_digest(path: Path, size: int, modified: int) -> str:
    """对 path:Path 的本地模型取 SHA-256 字符串，size:int 和 modified:int 用于换版失效，文件不可读抛 ClipError。"""
    try:
        with path.open("rb") as file:
            return hashlib.file_digest(file, "sha256").hexdigest()
    except OSError as exc:
        raise ClipError("本地 Whisper 模型读取失败") from exc


def speech_endpoint() -> tuple[str, str]:
    """无参数，返回兼容服务的转写端点及令牌字符串二元组，非安全地址或凭据缺失抛 ClipError。"""
    base = os.getenv("CLIPS_ASR_BASE_URL", "").rstrip("/")
    key = os.getenv("CLIPS_ASR_API_KEY", "")
    try:
        parts = urlsplit(base)
        local = parts.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not parts.hostname or parts.username is not None or parts.password is not None
                or parts.port == 0 or any(c in base for c in ("?", "#", "%", "\\", " "))
                or not re.fullmatch(r"(?:/[a-zA-Z0-9_.-]+)*/v1", parts.path)
                or (parts.scheme != "https" and not (parts.scheme == "http" and local))):
            raise ValueError
        if not local and not key or key and not re.fullmatch(r"[!-~]{1,4096}", key):
            raise ValueError
    except ValueError as exc:
        raise ClipError("兼容 ASR 需要安全的 /v1 地址和凭据，仅允许受控回环使用 HTTP") from exc
    return base + "/audio/transcriptions", key


def asr_readiness(mode: str) -> tuple[bool, str]:
    """检查 mode:str 的语音依赖，返回可用性 bool 和中文说明 str，不发起网络请求，异常转为不可用状态。"""
    try:
        language()
        if mode == "whisper":
            provenance("whisper", "local")
            setting("CLIPS_WHISPER_THREADS", 2, 1, 32)
            setting("CLIPS_WHISPER_TIMEOUT", 900, 10, 7200)
            return True, "本地 Whisper 已配置，音频在本机识别"
        if mode == "compatible":
            speech_endpoint()
            return True, "兼容语音服务已配置，按分段提交音轨"
        if mode == "groq":
            if not os.getenv("GROQ_API_KEY"):
                raise ClipError("Groq 凭据未配置，请提供字幕或配置语音服务")
            return True, "Groq Whisper 已配置，按分段提交音轨"
        return False, "未配置语音识别，请提供带时间轴的字幕" if production() else "仅分析声音强度，没有语义转写"
    except (ClipError, OSError) as exc:
        return False, str(exc) if isinstance(exc, ClipError) else "本地语音依赖不可读"


def provenance(asr: str, analysis: str) -> dict:
    """获取 asr:str 和 analysis:str 的可公开模型标识，返回来源字典，不保存凭据或地址，配置异常抛 ClipError。"""
    acoustic = {"local": "rms-v2", "subtitles": "srt-vtt-v1", "groq": os.getenv("GROQ_MODEL", "whisper-large-v3-turbo"),
                "compatible": os.getenv("CLIPS_ASR_MODEL", "whisper-1")}
    if asr == "whisper":
        path = local_model()
        stat = path.stat()
        digest = model_digest(path, stat.st_size, stat.st_mtime_ns)
        if os.getenv("CLIPS_WHISPER_SHA256") and os.environ["CLIPS_WHISPER_SHA256"].lower() != digest:
            raise ClipError("本地 Whisper 模型校验不通过")
        acoustic[asr] = "whisper.cpp:" + digest
    chosen = ""
    if analysis in {"cli", "appkey"}:
        try:
            from .llm import model_for
            chosen = model_for("clip-highlights")
        except (ImportError, RuntimeError) as exc:
            raise ClipError("共享模型路由未获授权或配置已变化") from exc
    content = {"local": "features-v2", "cli": chosen, "appkey": chosen,
               "deepseek": os.getenv("DEEPSEEK_MODEL", "deepseek-flash")}
    for model in (acoustic[asr], content[analysis]):
        if (not re.fullmatch(r"[a-zA-Z0-9._:/-]{1,128}", model) or "://" in model
                or model.startswith(("sk-", "gw_live_"))):
            raise ClipError("模型名称不合法")
    # 同名兼容模型可以来自不同部署，摘要只供恢复核验，接口不暴露内部地址。
    endpoint = hashlib.sha256(speech_endpoint()[0].encode()).hexdigest() if asr == "compatible" else ""
    return {"asr_mode": asr, "analysis_mode": analysis, "asr_model": acoustic[asr], "endpoint": endpoint,
            "analysis_model": content[analysis], "language": language() if asr in ASR_MODES else "",
            "auto_feedback": asr in ASR_MODES and auto_feedback()}


def whisper(pcm: bytes, window: Window) -> list[dict]:
    """在受限子进程中识别 pcm:bytes，依据 window:Window 还原绝对时间并返回列表，超时或坏响应抛 ClipError。"""
    env = {"CLIPS_WHISPER_MODEL": str(local_model()), "CLIPS_LANGUAGE": language(),
           "CLIPS_WHISPER_THREADS": str(setting("CLIPS_WHISPER_THREADS", 2, 1, 32)),
           "OPENBLAS_NUM_THREADS": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"}
    try:
        # 原生引擎异常或超时只影响本窗，子进程不继承服务令牌和代理变量。
        task = subprocess.run([sys.executable, str(Path(__file__).with_name("clip_whisper.py"))],
                              input=pcm, capture_output=True, env=env, check=True,
                              timeout=setting("CLIPS_WHISPER_TIMEOUT", 900, 10, 7200))
        return restore(json.loads(task.stdout), window)
    except subprocess.TimeoutExpired as exc:
        raise ClipError("本地 Whisper 识别超时，调整预算后可恢复失败窗口") from exc
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        raise ClipError("本地 Whisper 识别失败，请核对模型格式、依赖与内存") from exc


def compact(text: str) -> str:
    """将 text:str 转成可比较的连续文本 str，去除标点及空格，不抛异常。"""
    return re.sub(r"\W", "", text).casefold()


@lru_cache(maxsize=1)
def sample_lines() -> tuple[str, ...]:
    """无参数，从内置合成字幕提取识别依据字符串元组，缺资源时返回空元组，读取失败抛 OSError。"""
    script = LINKED_SAMPLE.with_suffix(".srt")
    if not script.is_file():
        return ()
    return tuple(compact(line) for line in script.read_text(encoding="utf-8").splitlines()
                 if "-->" not in line and len(compact(line)) >= 8)


def demo_text(rows: list[dict]) -> bool:
    """核对 rows:list[dict] 与演示字幕，返回是否复用了样例的 bool，缺失文本字段抛 KeyError。"""
    text = compact("".join(r["text"] for r in rows))
    # 避免因单个通用短语误伤商品语料，单句完整重放或多条连续样例均阻断。
    lines = sample_lines()
    return bool(text) and (any(compact(r["text"]) in lines for r in rows)
                           or any(len(line) >= 12 and line in text for line in lines)
                           or sum(line in text for line in lines) >= 2)


def envelope(path: Path, start: int) -> list[float]:
    """抽取 path:Path 从 start:int 秒起的归一化声音包络列表，音轨无法解析抛 ClipError。"""
    raw = run_media(["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-ss", str(start),
                     "-i", str(path), "-t", "14", "-map", "0:a:0", "-ac", "1", "-ar", "8000", "-f", "s16le", "pipe:1"])
    frames = array("h", raw)
    # 每 10 毫秒滑动一个 100 毫秒窗口，避免约 69 毫秒的 MP3 编码器前置填充造成漏判。
    bins = [sum(v * v for v in frames[i:i + 80]) for i in range(0, len(frames) - 79, 80)]
    return [math.sqrt(sum(bins[i:i + 10]) / 800) for i in range(len(bins) - 9)]


@lru_cache(maxsize=2)
def sample_envelope(start: int) -> list[float]:
    """提取 start:int 秒起的可信合成样本包络列表并缓存，解码失败抛 ClipError。"""
    return envelope(LINKED_SAMPLE, start)


def demo_audio(path: Path, duration: float) -> bool:
    """按 path:Path 和 duration:float 秒比较内置全片和节选指纹，返回 bool，无法核验抛 ClipError。"""
    if not LINKED_SAMPLE.is_file() or min(abs(duration - 140), abs(duration - 35)) > 0.6:
        return False
    ref = sample_envelope(0 if duration > 100 else 25)
    actual = envelope(path, 0)
    # WAV/MP3 的起始填充不同，在前后 200 毫秒内对齐，但不依赖原文件名、标签或编码器版本。
    for offset in range(-20, 21):
        a, b = ref[30:1330:10], actual[30 + offset:1330 + offset:10]
        scale = math.sqrt(sum(x * x for x in a) * sum(x * x for x in b))
        if scale and sum(x * y for x, y in zip(a, b)) / scale > 0.965:
            return True
    return False
