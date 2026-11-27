"""结果区预览回归：非视频主产物不能被塞进 <video>。

线上现象：逐帧任务完成后结果区黑屏。原因是主产物是 ZIP，
旧代码把 zip 的 URL 直接赋给 video.src，浏览器解码失败。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRANSCODE_JS = (ROOT / "static" / "js" / "transcode.js").read_text(encoding="utf-8")
CADDY_129 = (ROOT / "deploy" / "Caddyfile.129").read_text(encoding="utf-8")


def test_preview_only_uses_video_for_video_artifacts() -> None:
    assert "primaryIsVideoOut" in TRANSCODE_JS, "缺少主产物类型判断"
    assert "isFrames && frameItems.length" in TRANSCODE_JS, "逐帧任务需要走图片预览分支"


def test_frames_preview_falls_back_to_first_frame() -> None:
    assert "逐帧图集 · 第 1 帧" in TRANSCODE_JS
    for key in ("jpg_url", "avif_url", "jxl_url"):
        assert key in TRANSCODE_JS


def test_caddy_does_not_block_cross_origin_obs_media() -> None:
    """COEP require-corp 会拦掉没有 CORP 头的 OBS 跨域视频，必须保持关闭。"""
    assert "Cross-Origin-Embedder-Policy" not in CADDY_129
