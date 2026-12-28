"""本地 CPU 语音识别子进程。仅处理来自父进程的限长单声道 PCM，不接触数据库或网络。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

RATE = 16_000


def speech_regions(samples: object) -> list[tuple[int, int]]:
    """从 samples（NumPy 一维浮点采样数组）按静音间隙取绝对采样区间列表，空音轨返回空列表，形状非法抛 ValueError。"""
    import numpy as np

    width = RATE // 10
    padded = np.pad(samples, (0, (-len(samples)) % width))
    # 不把静音送进生成式识别器，避免在长静音中生成不存在的字幕。前后留白保护首尾辅音。
    rms = np.sqrt(np.mean(np.square(padded.reshape(-1, width)), axis=1))
    active = np.flatnonzero(rms > 0.002)
    if not len(active):
        return []
    blocks = np.split(active, np.flatnonzero(np.diff(active) > 9) + 1)
    return [(max(0, int(block[0] - 3) * width), min(len(samples), int(block[-1] + 5) * width))
            for block in blocks if len(block) >= 2]


def recognize(pcm: bytes, model: Path, language: str, threads: int) -> list[dict]:
    """用 model（本地 Path）、language（语种 str）、threads（线程数 int）识别 pcm（bytes），返回相对秒数列表，异常抛 ValueError 或运行库错误。"""
    import numpy as np
    from pywhispercpp.model import Model

    if not model.is_file() or not 0 < len(pcm) <= 1511 * RATE * 2 or len(pcm) % 2:
        raise ValueError("模型或音轨不可用")
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    regions = speech_regions(samples)
    if not regions:
        return []
    # 显式传已存在的模型文件，避免原生绑定将短名称解释成自动下载指令。
    recognizer = Model(str(model), language=language, n_threads=threads, print_progress=False,
                       print_realtime=False, print_timestamps=False, no_context=True, suppress_blank=True,
                       translate=False, redirect_whispercpp_logs_to=None)
    result = []
    for begin, end in regions:
        for segment in recognizer.transcribe(samples[begin:end]):
            # whisper.cpp 的时间戳是百分之一秒；先恢复静音裁剪偏移，窗口偏移留给统一时间轴层。
            start = begin / RATE + segment.t0 / 100
            finish = min(end / RATE, begin / RATE + segment.t1 / 100)
            text = segment.text.strip()
            if text and 0 <= start < finish:
                result.append({"start": round(start, 3), "end": round(finish, 3), "text": text})
            if len(result) > 5000:
                raise ValueError("识别条目过多")
    return result


def main() -> None:
    """无参数，受控读取环境中的本地模型配置及标准输入，写 JSON 到标准输出，无返回，运行异常以非零进程码结束。"""
    payload = sys.stdin.buffer.read(1511 * RATE * 2 + 1)
    result = recognize(payload, Path(os.environ["CLIPS_WHISPER_MODEL"]), os.environ["CLIPS_LANGUAGE"],
                       int(os.environ["CLIPS_WHISPER_THREADS"]))
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
