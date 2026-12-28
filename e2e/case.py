"""录制合成直播回放的候选预览和浏览器裁切，核对实际下载的压缩包。"""

from collections.abc import Callable
import json
from zipfile import ZipFile

from playwright.sync_api import Download, Page, expect


def check_download(download: Download, count: int) -> None:
    """读取 Playwright 的 Download 和预期片段数 count，验证下载内容，无返回值。

    下载失败或时间轴不符时抛 AssertionError，文件损坏时抛 BadZipFile，
    清单损坏时可能抛出 JSONDecodeError、KeyError 或 TypeError。
    """
    assert download.failure() is None, "浏览器未能保存导出结果"
    assert download.suggested_filename.lower().endswith(".zip"), "导出文件不是 ZIP"
    with ZipFile(download.path()) as archive:
        assert archive.testzip() is None, "压缩包校验失败"
        entries = json.loads(archive.read("manifest.json"))["clips"]
        assert len(entries) == count, "所选片段与实际成片数量不一致"
        # 有清单不代表文件已生成，逐一核对封装标记和浏览器测得的播放时长。
        for clip in entries:
            length = clip["end"] - clip["start"]
            assert length > 0 and abs(clip["duration"] - length) <= 0.7, "选段时长偏差过大"
            with archive.open(clip["file"]) as movie:
                assert movie.read(8)[4:] == b"ftyp", "成片缺少 MP4 文件头"


def export_clips(page: Page, shot: Callable[[str], None], count: int) -> None:
    """等待 Page 中 count 个候选裁切完毕，下载并通过 shot(str) 留存结果，无返回值。

    成片数量或下载内容不符抛 AssertionError，播放器及下载等待超时抛 TimeoutError，
    清单解析错误与截图异常向上传递。
    """
    dialog = page.get_by_role("dialog", name="批量裁切" if count > 1 else "成片预览")
    expect(dialog.locator(".clip-output-list .clip-good")).to_have_count(count, timeout=100_000)
    player = dialog.get_by_label("成片播放器")
    expect(player).to_be_visible()
    # 点击真实播放器使静止海报进入播放态，确认成片在当前浏览器可解码。
    player.click()
    expect(player).to_have_js_property("paused", False)
    page.wait_for_timeout(1_355)
    player.click()
    with page.expect_download(timeout=35_000) as pending:
        dialog.get_by_role("button", name=f"下载 ZIP（{count}）").click()
    check_download(pending.value, count)
    expect(dialog.get_by_text("已发起 ZIP 下载", exact=False)).to_be_visible()
    page.wait_for_timeout(700)
    shot("result")
    page.wait_for_timeout(850)
    dialog.get_by_role("button", name="关闭预览").click()
    page.wait_for_timeout(850)


def run(page: Page, shot: Callable[[str], None]) -> None:
    """使用 Page 的合成示例预览高光、调整本地导出范围并生成成片，通过 shot(str) 截图，无返回值。

    缺少可播放样本、候选或导出文件时抛 AssertionError；等待超时抛 TimeoutError，
    时间转换、下载检查和截图错误向上传递。
    """
    expect(page.locator(".clip-file")).to_contain_text("合成示例", timeout=20_000)
    candidates = page.locator(".clip-target")
    expect(candidates.first).to_be_visible()
    monitor = page.locator(".clip-monitor")
    expect(monitor.locator(".waveform i").first).to_be_attached()
    page.wait_for_timeout(850)

    # 切换候选后由产品自身定位时间轴，原片内容和已存分析结果保持不变。
    candidates.nth(1 if candidates.count() > 1 else 0).click()
    page.get_by_role("button", name="播放选段").click()
    expect(monitor.get_by_label("原片", exact=True)).to_have_js_property("paused", False)
    page.wait_for_timeout(850)
    shot("overview")
    page.wait_for_timeout(850)
    pause = monitor.get_by_role("button", name="暂停", exact=True)
    if pause.is_visible():
        pause.click()
    page.get_by_role("button", name="编辑本地导出稿", exact=True).click()
    draft = page.get_by_role("dialog", name="编辑本地导出稿")
    start = float(draft.locator('input[name="start"]').input_value())
    end = draft.locator('input[name="end"]')
    # 用同一候选的前四秒做短版预览，保留原片的起点和最大结束边界。
    end.fill(f"{min(float(end.input_value()), start + 4):.3f}")
    page.wait_for_timeout(850)
    draft.get_by_role("button", name="应用到导出稿").click()
    expect(page.locator(".clip-card.is-active")).to_contain_text("已编辑")
    page.wait_for_timeout(700)
    page.get_by_role("button", name="生成成片", exact=True).click()
    export_clips(page, shot, 1)
