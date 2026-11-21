"""源/结果预览按素材类型分流：图片走 <img>，视频走 <video>。

旧实现 `applyMedia()` 把 preview_url 一律塞进 `<video>`。视频元素解不了静态图，
图片源在预览区就只剩一个黑框（无 controls 时连播放条都没有），用户会以为上传失败。
这里把"按类型分流 + 清掉 video 的 src"钉住，防止再退回单标签写法。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(*parts: str) -> str:
    return (ROOT.joinpath(*parts)).read_text(encoding="utf-8")


def test_preview_containers_have_img_siblings() -> None:
    index = _read("static", "index.html")
    assert 'id="sourcePreview"' in index, "源预览容器缺少 id，CSS 无法按类型切显示"
    assert 'id="sourceImage"' in index, "源预览缺少 <img>，图片只能塞进 <video>"
    assert 'id="resultVideoWrap"' in index
    assert 'id="resultImage"' in index, "结果预览缺少 <img>"


def test_apply_media_paints_by_media_kind() -> None:
    media = _read("static", "js", "media.js")
    assert "export function isImageMedia" in media
    assert "export function paintPreview" in media
    # 图片分支必须清掉 video 的 src，否则浏览器仍去解静态图、控制台刷 MEDIA_ELEMENT_ERROR
    assert "removeAttribute(\"src\")" in media
    # 不能退回"把 preview 直接塞进 video"的旧写法
    assert "dom.sourceVideo.src = preview" not in media
    # 图片没有 video 元数据：规格要有占位文案，再由 <img> load 补齐
    assert "尺寸待读取" in media
    main_js = _read("static", "js", "main.js")
    assert "sourceImage" in main_js and "naturalWidth" in main_js


def test_result_preview_uses_same_helper() -> None:
    transcode = _read("static", "js", "transcode.js")
    assert "paintPreview(" in transcode, "结果预览应复用统一入口，别再手搓 img"
    # 旧的动态插入 + 内联样式写法不应残留
    assert "img.style.cssText" not in transcode
    assert "img.result-preview-img'" not in transcode


def test_image_mode_hides_video_and_its_controls() -> None:
    css = _read("static", "styles.css")
    assert ".source-preview.is-image > video" in css
    # player.js 把自定义控制条挂在 .source-preview 下，图片模式要一起隐藏
    assert ".source-preview.is-image > .lc-controls" in css
    assert ".result-video-wrap.is-image > video" in css
    assert ".preview-media" in css and "object-fit: contain" in css


def test_image_mode_also_hides_controls_via_hidden_attribute() -> None:
    """双保险：只更新到新 JS、CSS 仍是旧版时，控制条也不能残留。"""
    media = _read("static", "js", "media.js")
    assert 'wrapper.querySelectorAll(".lc-controls")' in media
    assert "el.hidden = Boolean(isImage)" in media
