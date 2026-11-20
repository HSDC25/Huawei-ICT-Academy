"""滚动期性能回归：避免把全视口合成开销和主线程重活塞进平滑滚动窗口。

真机（尤其 ARM 手机）上的"点一下就开始卡"来自三件事：
1. 全视口 fixed 层上的 mix-blend-mode —— 滚动每帧都要重新混合整屏；
2. 大面积 backdrop-filter —— 滚动每帧都要重新采样+模糊，面板内若有持续动画则更糟；
3. 平滑滚动期间跑主线程重活（fetch 回调渲染、逐帧 seek + canvas.toBlob）。
前两条用静态断言守住，第三条守住调用顺序。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")
MAIN = (ROOT / "static" / "js" / "main.js").read_text(encoding="utf-8")
RENDER = (ROOT / "static" / "js" / "render.js").read_text(encoding="utf-8")


COMMENT_RE = re.compile(r"/\*.*?\*/", re.S)


def _rule(selector: str) -> str:
    """取选择器的声明体，并剥掉注释（注释里会解释为什么禁用某属性）。"""
    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert match, f"未找到样式块：{selector}"
    return COMMENT_RE.sub("", match.group(1))


def test_page_noise_has_no_blend_mode() -> None:
    """全视口 fixed 噪点层不得使用混合模式（会为整屏建立混合组）。"""
    body = _rule(".page-noise")
    assert "mix-blend-mode" not in body
    assert "position: fixed" in body  # 仍是固定层，只是不再混合


def test_large_surfaces_avoid_backdrop_filter() -> None:
    """大面积且内含持续动画的面板不得使用 backdrop-filter。"""
    for selector in (".composer", ".agent-panel"):
        assert "backdrop-filter" not in _rule(selector), selector


def test_plan_render_waits_for_smooth_scroll() -> None:
    """滚动落定后才做 fetch 回调渲染，避免与滚动动画抢主线程。"""
    scroll_at = MAIN.index("scrollIntoView")
    settled_at = MAIN.index("await scrollSettled()", scroll_at)
    render_at = MAIN.index("await planPromise", scroll_at)
    assert settled_at < render_at


def test_capture_frames_runs_after_scroll() -> None:
    """逐帧 seek + toBlob 必须在滚动结束后执行。"""
    scroll_at = RENDER.index("scrollIntoView")
    settled_at = RENDER.index("scrollSettled()", scroll_at)
    capture_at = RENDER.index("captureFrames(media, shotCount)", scroll_at)
    assert settled_at < capture_at
