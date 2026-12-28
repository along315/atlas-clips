"""直播切片时间轴，统一用整数毫秒比较边界，对外只传秒。"""

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

RATE = 16_000
SPAN = 1_500
CONTEXT = 5
TEMPLATES = {
    "live": ("直播亮点", "卖点演示、观众提问与答复", "保留演示动作，在关键卖点处加字幕", r"演示|包含|重点|推荐|展示|适合|支持|切换|可以|使用|\b(?:includes?|features?|supports?)\b"),
    "interview": ("访谈问答", "完整问答、分歧和经验", "保留提问与回答的衔接，切镜避开说话中段", "为什么|怎么|如何|经历|问题|回答|[？?]"),
    "lecture": ("讲座要点", "定义、步骤、案例和结论", "按步骤加章节标题，留足展示图表的时间", "首先|其次|步骤|结论|例如|最后|方法"),
}


class ClipError(Exception):
    """仅携带可向运营展示的中文错误，隔离上游响应、文件位置及凭据。"""


@dataclass(frozen=True)
class Window:
    """一段带两侧上下文的音频，start 和 end 为相对原片的采样点边界。"""

    start: int
    end: int
    core_start: int
    core_end: int
    source: Path | None = None

    @property
    def offset(self) -> float:
        """返回实际起点秒数 float，无额外参数，不抛异常。"""
        return self.start / RATE

    @property
    def duration(self) -> float:
        """返回包含上下文的时长 float 秒，无额外参数，不抛异常。"""
        return (self.end - self.start) / RATE


def windows(samples: int) -> list[Window]:
    """按总采样点数 samples:int 生成有界窗口列表，非正数返回空列表，不抛异常。"""
    step, pad = SPAN * RATE, CONTEXT * RATE
    return [Window(max(0, pos - pad), min(pos + step + pad, samples), pos, min(pos + step, samples))
            for pos in range(0, samples, step)]


def clean_text(text: str) -> str:
    """清洗 text:str 的联系方式、密钥和金额，返回安全文本 str，不抛异常。"""
    text = re.sub(r"(?i)\b[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:\+?\d[ -]?){7,19}|(?:sk-|bearer\s+)\S+|https?://\S+", "【已隐藏】", text)
    text = re.sub(r"(?i)(?:USD|EUR|CNY|RMB|[¥￥$€])\s*[\d,.]+|[\d,.]+\s*(?:美元|元|欧元|USD|EUR|CNY)", "【金额已隐藏】", text)
    return " ".join(text.split())


def parse_subtitles(raw: str, duration: float) -> list[dict]:
    """解析 raw:str 的 SRT 或 VTT，按 duration:float 秒核对边界，返回字幕字典列表，非法时抛 ClipError。"""
    if not raw.strip():
        return []
    if len(raw.encode()) > 1_000_000:
        raise ClipError("字幕不能超过 1 MB")
    stamp = r"(?:(\d{1,3}):)?([0-5]\d):([0-5]\d)[.,](\d{3})"
    result = []
    for block in re.split(r"\n\s*\n", raw.replace("\r", "").lstrip("\ufeff").strip()):
        lines = block.splitlines()
        if lines[0].startswith(("WEBVTT", "NOTE ", "STYLE", "REGION")):
            continue
        index = 0 if "-->" in lines[0] else 1
        match = re.fullmatch(stamp + r"\s+-->\s+" + stamp + r"(?:\s+.*)?", lines[index].strip()) if index < len(lines) else None
        if not match:
            raise ClipError("字幕时间格式无效，请上传带时间码的 SRT 或 WebVTT")
        values = [int(val or 0) for val in match.groups()]
        start, end = [h * 3600 + m * 60 + s + ms / 1000
                      for h, m, s, ms in (values[:4], values[4:])]
        body = clean_text(re.sub(r"<[^>]*>", "", " ".join(lines[index + 1:])))
        if not body or len(body) > 1800 or not (0 <= start < min(end, duration)) or end > duration + 0.25:
            raise ClipError("字幕为空、过长或时间超出音轨")
        result.append({"start": round(start, 3), "end": round(min(duration, end), 3), "text": body})
        if len(result) > 20000:
            raise ClipError("字幕条数超过两万，请拆分任务")
    if not result:
        raise ClipError("未找到可用的字幕")
    return sorted(result, key=_time_key)


def _time_key(row: dict) -> tuple:
    """从 row:dict 提取稳定时间排序键 tuple，缺字段时抛 KeyError。"""
    return row["start"], row["end"], row.get("text", "")


def restore(rows: list, window: Window) -> list[dict]:
    """按 window:Window 实际起点换算 ASR rows:list，返回绝对时间列表，坏响应抛 ClipError。"""
    result = []
    if not isinstance(rows, list) or len(rows) > 5000:
        raise ClipError("语音服务的分段数量不合法")
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("text"), str):
            raise ClipError("语音服务的分段缺少文本")
        start, end = row.get("start"), row.get("end")
        if any(type(t) not in (int, float) or not math.isfinite(t) for t in (start, end)):
            raise ClipError("语音服务返回无效时间码")
        text = clean_text(row["text"])
        if not 0 <= start < end <= window.duration + 0.3 or start >= window.duration or len(text) > 1800:
            raise ClipError("语音服务返回的时间码或文本超出分段范围")
        if text:
            result.append({"start": round(window.offset + start, 3),
                           "end": round(window.offset + min(end, window.duration), 3), "text": text})
    return result


def stitch(groups: Iterable[list[dict]]) -> list[dict]:
    """合并各窗口 groups:Iterable[list[dict]]，返回按时间排序的转写；字段不全时抛 KeyError。"""
    merged = []
    for group in groups:
        # 只比较来自上一窗口的交叠部分，避免误删同一段内主播主动重复的句子。
        previous = len(merged)
        for row in sorted(group, key=_time_key):
            key = re.sub(r"\W", "", row["text"]).casefold()
            duplicate = False
            for index in range(previous - 1, -1, -1):
                other = merged[index]
                if other["end"] < row["start"] - 0.4:
                    break
                old = re.sub(r"\W", "", other["text"]).casefold()
                overlap = min(row["end"], other["end"]) - max(row["start"], other["start"])
                short = min(row["end"] - row["start"], other["end"] - other["start"])
                # 保留上下文中较完整的一句，边缘截断不应覆盖完整转写。
                if key and old and (key in old or old in key) and overlap > short * 0.45:
                    duplicate = True
                    if (len(key), row["end"] - row["start"]) > (len(old), other["end"] - other["start"]):
                        merged[index] = row
                    break
            if not duplicate:
                merged.append(row)
        merged.sort(key=_time_key)
    return merged


def token_estimate(row: dict) -> int:
    """估算序列化 row:dict 的模型输入 Token 数 int，非 JSON 数据抛 TypeError。"""
    text = json.dumps(row, ensure_ascii=False, separators=(",", ":"))
    # 中文按每字一个 Token，ASCII 约三字符一个，同时计入时间戳、标点和字段名。
    ascii_count = sum(c.isascii() for c in text)
    return len(text) - ascii_count + (ascii_count + 2) // 3 + 1


def batches(rows: list[dict], budget: int = 6000, flank: int = 450) -> Iterable[list[dict]]:
    """将 rows:list[dict] 按 budget:int 估算 Token 和每侧 flank:int 重叠分批，返回迭代器，超长抛 ClipError。"""
    costs = [token_estimate(row) for row in rows]
    if flank < 0 or budget <= 2 * flank or any(cost > budget - 2 * flank for cost in costs):
        raise ClipError("单条转写超出分析预算，请拆分字幕")
    # 长字幕可能比固定的上下文预算还大。尽量预留两侧各一整句，同时保证至少能放下核心句。
    longest = max(costs, default=0)
    flank = max(flank, min(longest, (budget - longest) // 2))
    first = 0
    while first < len(rows):
        last, remain = first, budget - 2 * flank
        while last < len(rows) and costs[last] <= remain:
            remain -= costs[last]
            last += 1
        left, right = first, last
        # 左右都补上下文，确保跨批的提问和回答可以在同一请求内被模型看到。
        spare = flank + remain // 2
        while left > 0 and costs[left - 1] <= spare:
            spare -= costs[left - 1]
            left -= 1
        spare = flank + (remain - remain // 2)
        while right < len(rows) and costs[right] <= spare:
            spare -= costs[right]
            right += 1
        yield rows[left:right]
        first = last


def _priority(row: dict) -> tuple:
    """返回 row:dict 的分数优先及同分裁决键 tuple，缺字段抛 KeyError。"""
    return -row["score"], row["start"], row["end"], row["title"], row["copy"], row["suggestion"]


def select_clips(rows: Iterable[dict], limit: int = 120) -> list[dict]:
    """从 rows:Iterable[dict] 去掉无效或重叠候选，按时间返回至多 limit:int 条，字段不全抛 KeyError。"""
    chosen = []
    for row in sorted(rows, key=_priority):
        start, end = round(1000 * row["start"]), round(1000 * row["end"])
        if start < 0 or end <= start:
            continue
        for other in chosen:
            a, b = round(1000 * other["start"]), round(1000 * other["end"])
            # 以短片为分母，整数交叉乘法让恰好 30% 的两段都能保留。
            if (min(end, b) - max(start, a)) * 10 > min(end - start, b - a) * 3:
                break
        else:
            chosen.append(row)
            if len(chosen) >= limit:
                break
    return sorted(chosen, key=_time_key)


def acoustic_groups(energy: list[float], duration: float) -> list[list[dict]]:
    """按 energy:list[float] 每秒相对响度与 duration:float 有效秒数划分连续声音，返回区间组列表，参数无效抛 ValueError。"""
    groups = []
    first = 0
    while first < len(energy):
        if energy[first] < 0.015:
            first += 1
            continue
        last = first + 1
        while last < len(energy) and energy[last] >= 0.015 and last - first < 35:
            last += 1
        # 连续有声时，在后半段的音量谷底断开，避免机械等分或把整部原片视作亮点。
        if last - first >= 3 and (last - first == 35 or (first == 0 and last >= duration - 0.25)):
            left = first + (last - first) // 2
            last = min(range(left, last), key=energy.__getitem__)
        groups.append([{"start": first, "end": min(last, duration), "text": ""}])
        first = last
    return groups


def local_clips(rows: list[dict], template: str, duration: float, energy: list[float]) -> list[dict]:
    """按 rows:list[dict]、template:str、duration:float 秒和 energy:list[float] 实测响度生成可解释候选，返回列表，模板未知抛 KeyError。"""
    topic, focus, advice, pattern = TEMPLATES[template]
    groups = []
    for row in rows:
        # 句间长停顿优先断开，连续讲解仅在已有句界切分，绝不按整片固定百分比截断台词。
        if (not groups or row["end"] - groups[-1][0]["start"] > 32
                or row["start"] - groups[-1][-1]["end"] > 4):
            groups.append([])
        groups[-1].append(row)
    if not rows:
        groups = acoustic_groups(energy, duration)
    elif (len(groups) == 1 and len(rows) > 1
          and max(r["end"] for r in rows) - rows[0]["start"] >= duration - 0.25):
        # 短录屏也可能恰好从第一句话延伸到最后一帧，选择停顿最长的句间分界。
        split = max(range(1, len(rows)), key=lambda i: (rows[i]["start"] - rows[i - 1]["end"],
                                                        -abs(rows[i]["start"] - duration / 2)))
        groups = [rows[:split], rows[split:]]
    result = []
    for group in groups:
        start, end = group[0]["start"], min(duration, max(r["end"] for r in group))
        if not 0.5 <= end - start <= 120 or end - start >= duration - 0.25:
            continue
        section = energy[int(start):math.ceil(end)]
        mean = sum(section) / max(1, len(section))
        variation = max(section, default=0) - min(section, default=0)
        words = " ".join(r["text"] for r in group)
        if rows:
            signals = set(re.findall(pattern, words.casefold()))
            # 以不同主题词、语句信息量、相对音强和音量变化四项共同排序，重复刷词不会不断加分。
            units = re.findall(r"[a-z0-9]+|[^\W_]", words.casefold())
            richness = min(1, len(set(units)) / max(6, (end - start) * 2))
            score = round(35 * (1 - math.exp(-len(signals))) + 30 * richness + 25 * mean + 10 * variation)
            evidence = f"{len(group)} 句，模板命中 {len(signals)} 类，信息密度 {richness:.0%}，相对音强 {mean:.0%}，起伏 {variation:.0%}"
            title, copy = f"{topic} · {words[:28]}", words[:300]
        else:
            score = round(70 * mean + 30 * variation)
            evidence = f"仅声音，相对音强 {mean:.0%}，起伏 {variation:.0%}"
            title = f"{topic} · 声音片段 {int(start // 60):02d}:{int(start % 60):02d}"
            copy = f"仅检测声音强度，请试听并核对{focus}。"
        result.append({"start": start, "end": end, "score": score, "title": title, "copy": copy,
                       "suggestion": advice, "evidence": evidence})
    return result
