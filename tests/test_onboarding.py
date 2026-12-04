"""P2-3 首次使用轻引导的静态门禁。

引导本身的行为（情境触发 / 可关闭 / 记已见 / 不重复）已用 Playwright 实测验证；
这里只锁「结构与约束」这类静态事实，防止后续改动把它悄悄改回全屏引导或删掉。

约束来自复核报告 F-05：可关闭、记已见、不封锁 UI、不重复展示、不做全屏蒙层。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"


def _index() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def _onboarding() -> str:
    return (STATIC / "js" / "onboarding.js").read_text(encoding="utf-8")


def test_path_hint_and_empty_state_exist() -> None:
    html = _index()
    assert 'id="pathHint"' in html
    assert 'id="pathClose"' in html
    assert 'id="resultEmpty"' in html
    # 三步路径的文案不能被改丢
    for step in ("说需求", "传视频", "拿结果"):
        assert step in html, f"三步路径缺少「{step}」"
    # 空状态必须回答「这里会出现什么」
    for card in ("执行清单", "服务端截帧", "下载入口"):
        assert card in html, f"空状态缺少「{card}」"
    # 必须有明确 CTA
    assert 'id="resultEmptyCta"' in html


def test_path_hint_defaults_hidden() -> None:
    """提示条默认必须 hidden——情境触发，不能一进页面就推送。"""
    html = _index()
    match = re.search(r'<div class="path-hint([^"]*)" id="pathHint"', html)
    assert match, "找不到 pathHint 元素"
    assert "is-hidden" in match.group(1), "pathHint 默认未隐藏，违反情境触发原则"


def test_onboarding_never_blocks_ui() -> None:
    """不得出现全屏蒙层 / 模态 / 导览锁定。

    这是 F-05 的红线：工具型单页应用强制引导是负担。
    """
    source = _onboarding()
    for banned in ("showModal", "<dialog", "backdrop", "overlay", "pointer-events"):
        assert banned not in source, f"onboarding.js 出现疑似封锁 UI 的写法：{banned}"
    css = (STATIC / "styles.css").read_text(encoding="utf-8")
    # 引导相关样式块里不得有 fixed 全屏遮罩
    for block in re.findall(r"\.(?:path-hint|result-empty)[^{]*\{[^}]*\}", css):
        assert "position: fixed" not in block, f"引导样式出现全屏遮罩：{block[:60]}"


def test_onboarding_persists_seen_state() -> None:
    """关闭或走完流程后必须写 localStorage，避免反复打扰。"""
    source = _onboarding()
    assert "bukaopu-onboard-seen" in source
    assert "localStorage.setItem" in source
    assert "localStorage.getItem" in source
    # 两个写入路径：手动关闭 + 走完流程
    assert source.count("writeSeen()") >= 2
    assert "markOnboarded" in source


def test_result_empty_is_synced_with_result_section() -> None:
    """空状态与结果区必须互斥：显示结果时藏空状态，重置时恢复。"""
    render = (STATIC / "js" / "render.js").read_text(encoding="utf-8")
    transcode = (STATIC / "js" / "transcode.js").read_text(encoding="utf-8")
    assert "syncResultEmpty(true)" in render, "显示结果时未隐藏空状态"
    assert "syncResultEmpty(false)" in transcode, "重置时未恢复空状态"


def test_onboarding_module_is_wired() -> None:
    """main.js 必须真的挂载引导，否则模块是死代码。"""
    main = (STATIC / "js" / "main.js").read_text(encoding="utf-8")
    assert "setupOnboarding()" in main
    assert "markOnboarded()" in main


def test_guidance_styles_follow_font_scale() -> None:
    """引导文案必须跟随字号档位（giant 档 1.75 倍下不得溢出）。"""
    css = (STATIC / "styles.css").read_text(encoding="utf-8")
    for selector in (".path-steps", ".path-close", ".result-empty-list span",
                     ".result-empty-list strong", ".result-empty-cta"):
        match = re.search(rf"^\.{re.escape(selector.lstrip('.'))}[^{{]*\{{([^}}]*)\}}", css, re.M)
        assert match, f"找不到 {selector} 的样式"
        block = match.group(1)
        sizes = re.findall(r"font-size:\s*([^;]+);", block)
        assert sizes, f"{selector} 未声明 font-size"
        for size in sizes:
            assert "var(--fs-scale" in size, f"{selector} 的 font-size 未跟随档位：{size}"
