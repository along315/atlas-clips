"""对受限媒体做格式核验、按采样点读取、声音能量计算和合成样本准备。"""

import json
import math
import os
import subprocess
import sys
from array import array
from pathlib import Path
from typing import BinaryIO

from .clip_timeline import ClipError, RATE, Window

AUDIO_LIMIT = 205 * 1024 * 1024
CLIP_LIMIT = 64 * 1024 * 1024
LINKED_SAMPLE = Path(__file__).resolve().parents[1] / "docs" / "samples" / "guide.mp4"


def run_media(args: list[str], data: bytes | None = None, timeout: int = 90) -> bytes:
    """以 args:list[str] 运行固定媒体工具，data:bytes|None 为标准输入，timeout:int 为秒，返回 bytes，失败抛 ClipError。"""
    try:
        # Linux 下仅向该次探测显式传入已校验的上传文件描述符，既不复制整份音频，也不继承其他连接。
        descriptors = tuple(int(arg.rsplit("/", 1)[1]) for arg in args if arg.startswith("/proc/self/fd/"))
        process = subprocess.run(args, input=data, capture_output=True, timeout=timeout, check=False, pass_fds=descriptors)
    except FileNotFoundError as exc:
        raise ClipError("缺少 FFmpeg 或 FFprobe，请检查媒体工具安装和 PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise ClipError("媒体处理超时，请检查输入文件后重试") from exc
    if process.returncode:
        # 外部工具的诊断会带本地路径或来自媒体的任意文本，禁止直接传到日志和接口。
        raise ClipError("媒体解析失败，请检查文件是否损坏或重新导出")
    return process.stdout


def probe(path: Path, kind: str) -> tuple[list, float]:
    """用强制解复用器检查 path:Path，kind:str 为 mp3 或 mov，返回流列表和秒数，异常抛 ClipError。"""
    output = run_media(["ffprobe", "-v", "error", "-max_alloc", "67108864", "-protocol_whitelist", "file",
                        "-f", kind, "-show_entries", "format=duration:stream=codec_type,codec_name,sample_rate,channels,bit_rate,duration,start_time",
                        "-of", "json", str(path)], timeout=20)
    try:
        media = json.loads(output)
        duration = float(media["format"]["duration"])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError
        return media["streams"], duration
    except (KeyError, ValueError, TypeError) as exc:
        raise ClipError("媒体缺少有效时长或音视频轨道") from exc


def check_frames(file: BinaryIO, size: int) -> int:
    """逐帧检查 file:BinaryIO 与 size:int 字节数，返回 MPEG2 Layer III 帧数 int，夹带非音频数据抛 ClipError。"""
    file.seek(0)
    head = file.read(10)
    start = 0
    if head.startswith(b"ID3"):
        if len(head) != 10 or max(head[6:]) > 127:
            raise ClipError("音频标签格式异常")
        start = 10 + sum(n << (7 * (3 - i)) for i, n in enumerate(head[6:]))
        if start > 65536:
            raise ClipError("请移除封面或超大音频标签")
    file.seek(start)
    count = 0
    # 16 kHz 使用 MPEG-2，64 kbps 的每帧为 576 个采样点、288 字节。逐帧排除伪装文件和拼接原片。
    while start < size:
        header = file.read(4)
        if (len(header) != 4 or header[0] != 0xFF or (header[1] & 0xFE) != 0xF2
                or (header[2] & 0xFC) != 0x88 or (header[3] & 0xC0) != 0xC0):
            raise ClipError("仅支持 16 kHz、单声道、恒定 64 kbps 的纯 MP3 音轨")
        step = 288 + ((header[2] >> 1) & 1)
        file.seek(step - 4, os.SEEK_CUR)
        count += 1
        start += step
    file.seek(0)
    if start != size or count < 28:
        raise ClipError("音轨过短或尾帧损坏")
    return count


def validate_audio(path: Path) -> float:
    """检查 path:Path 的实际音轨和码率，返回秒数 float，格式不符、过长或无法解码时抛 ClipError。"""
    size = path.stat().st_size
    if not 0 < size <= AUDIO_LIMIT:
        raise ClipError("音频大小须在 1 字节到 205 MiB 内")
    with path.open("rb") as file:
        frames = check_frames(file, size)
    streams, duration = probe(path, "mp3")
    if (len(streams) != 1 or streams[0].get("codec_name") != "mp3" or streams[0].get("channels") != 1
            or streams[0].get("sample_rate") != "16000" or streams[0].get("bit_rate") != "64000"):
        raise ClipError("请抽取 16 kHz、单声道、64 kbps MP3")
    if duration > 7 * 3600 + 0.2 or duration < 1 or abs(duration - frames * 576 / RATE) > 0.25:
        raise ClipError("仅支持 1 秒至 7 小时且时长有效的音轨")
    return round(duration, 3)


def validate_clip(path: Path, expected: float, original: float) -> None:
    """检查 path:Path 成片与 expected:float 选段及 original:float 全长的差异，无返回，违规抛 ClipError。"""
    with path.open("rb") as file:
        head = file.read(12)
    if len(head) < 12 or head[4:8] != b"ftyp" or not 0 < path.stat().st_size <= CLIP_LIMIT:
        raise ClipError("仅允许不超过 64 MiB 的 MP4 成片")
    streams, duration = probe(path, "mov")
    if sorted(s.get("codec_type", "") for s in streams) != ["audio", "video"]:
        raise ClipError("成片必须恰有一条视频轨和一条音轨")
    if duration >= original - 0.25 or abs(expected - duration) > 0.7:
        raise ClipError("成片时长与选段不符，禁止提交整部原片")
    try:
        starts = [float(s["start_time"]) for s in streams]
        lengths = [float(s["duration"]) for s in streams]
    except (ValueError, KeyError, TypeError) as exc:
        raise ClipError("成片缺少音视频时钟") from exc
    if (not all(math.isfinite(n) for n in starts + lengths) or abs(starts[0] - starts[1]) > 0.25
            or abs(lengths[0] - lengths[1]) > 0.5 or max(lengths) > expected + 0.7):
        raise ClipError("成片音画时钟不一致，请重新裁切")


def decode(path: Path, window: Window) -> bytes:
    """读取 path:Path 中 window:Window 对应的 16 kHz 单声道 PCM，返回 bytes，缺失音频抛 ClipError。"""
    pcm = run_media(["ffmpeg", "-v", "error", "-xerror", "-nostdin", "-protocol_whitelist", "file", "-f", "mp3",
                     "-ss", f"{window.offset:.6f}", "-i", str(path), "-t", f"{window.duration:.6f}",
                     "-map", "0:a:0", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "pipe:1"])
    # MP3 首尾存在编码延迟，超过容差不能假装时间轴仍然准确。
    if abs(len(pcm) / (2 * RATE) - window.duration) > 0.25:
        raise ClipError("解码长度偏离时间轴，请重新抽取音频")
    return pcm


def energies(pcm: bytes, window: Window) -> list[float]:
    """计算 pcm:bytes 在 window:Window 核心区每秒的近似均方根，返回 float 列表，畸形字节抛 ValueError。"""
    start = 2 * (window.core_start - window.start)
    end = min(2 * (window.core_end - window.start), len(pcm))
    result = []
    for pos in range(start, end, RATE * 2):
        values = array("h", pcm[pos:min(pos + RATE * 2, end)])
        if sys.byteorder != "little":
            values.byteswap()
        # 选用互质的降采样间隔，避免对正弦信号固定取到零点。
        sampled = values[::31]
        result.append(round(math.sqrt(sum(x * x for x in sampled) / max(1, len(sampled))), 3))
    return result


def normalize(levels: list[float], bins: int = 180) -> tuple[list[float], list[float]]:
    """将 levels:list[float] 归一化并降到 bins:int 个显示柱，返回两组列表；无有效声音时返回零值。"""
    peak = max(16.0, max(levels, default=0.0))
    normalized = [round(v / peak, 4) for v in levels]
    width = min(len(levels), bins)
    waveform = [max(normalized[i * len(levels) // width:(i + 1) * len(levels) // width]) for i in range(width)]
    return normalized, waveform


def encode_chunk(pcm: bytes) -> bytes:
    """把 pcm:bytes 转成小于单次识别上传限制的 MP3 bytes，转换失败抛 ClipError。"""
    return run_media(["ffmpeg", "-v", "error", "-nostdin", "-f", "s16le", "-ar", str(RATE), "-ac", "1", "-i",
                      "pipe:0", "-codec:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"], pcm)


def sample_audio(path: Path = LINKED_SAMPLE) -> bytes:
    """只读取内置授权样本 path:Path 的音轨用于初始化，返回 MP3 bytes，资源缺失或无法抽取抛 ClipError。"""
    return run_media(["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-i", str(path),
                      "-map", "0:a:0", "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-b:a", "64k", "-f", "mp3", "pipe:1"])


def copy_window(window: Window) -> tuple[bytes, Window]:
    """对 window:Window 的已校验 MP3 按帧流拷贝，返回原码流 bytes 与实际起点 Window，缺源或长度异常抛 ClipError。"""
    if not window.source:
        raise ClipError("找不到分段语音源")
    streams, _ = probe(window.source, "mp3")
    delay = round(float(streams[0].get("start_time", 0)) * RATE)
    # 每个 MPEG-2 Layer III 帧固定 576 个采样点。以可定位的帧向外扩边，保留第一帧解码所需的储备池上下文。
    first = max(0, (window.start + delay) // 576 - 3)
    last = (window.end + delay + 575) // 576
    start = max(0, first * 576 - delay)
    # -copyts 保留源包时钟，输出侧按完整包切分，不重新量化原本已压缩的语音。
    payload = run_media(["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "file", "-copyts",
                         "-f", "mp3", "-i", str(window.source), "-map", "0:a:0", "-ss", f"{first * 576 / RATE:.6f}",
                         "-t", f"{(last - first) * 576 / RATE:.6f}", "-c:a", "copy", "-write_xing", "0",
                         "-id3v2_version", "0", "-f", "mp3", "pipe:1"])
    if not payload or len(payload) > 13_000_000 or abs(len(payload) / 8000 - window.duration) > 0.35:
        raise ClipError("语音源分段的实际长度异常")
    return payload, Window(start, min(window.end, start + round(len(payload) / 8000 * RATE)), window.core_start, window.core_end)
