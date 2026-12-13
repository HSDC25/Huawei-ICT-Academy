"""奇数尺寸转码回归测试。

背景（2026-12-12 线上失败）：用户上传 1080×1919 竖版手机图，转码经 libx264 + yuv420p
编码时报 `-22 Invalid argument`（"Could not open encoder before EOF / Nothing was
written"）整单失败。根因：H.264/H.265 的 yuv420p/yuv420p10le 半像素采样要求宽高均为偶数，
奇数尺寸会让编码器直接打不开。修复：`_build_transcode_args` 在源尺寸为奇数（或缩放目标高
为奇数）时，对输出强制 `scale=trunc(iw/2)*2:trunc(ih/2)*2` 取偶；偶数源不受影响。
"""
from pathlib import Path

from app.transcode_service import _build_transcode_args

EVEN = "scale=trunc(iw/2)*2:trunc(ih/2)*2"


def _video_filter(args: list[str]) -> str:
    if "-filter_complex" in args:
        return args[args.index("-filter_complex") + 1]
    if "-vf" in args:
        return args[args.index("-vf") + 1]
    return ""


def test_odd_height_forces_even_scale_plain():
    args = _build_transcode_args(
        Path("in.jpg"), Path("out.mp4"), None, 2.0, 1.0,
        watermark_path=None, watermark_position="BottomRight", watermark_text="",
        width=1080, height=1919, container="mp4",
    )
    assert EVEN in _video_filter(args), "1080x1919 奇数高未取偶，libx264 会 -22 失败"


def test_odd_height_forces_even_scale_tiled(tmp_path):
    """本次线上真实场景：1080x1919 + 全屏斜纹水印。"""
    wm = tmp_path / "wm0_tiled.png"
    wm.write_bytes(b"png")
    args = _build_transcode_args(
        Path("in.jpg"), tmp_path / "out.mp4", None, 2.0, 1.0,
        watermark_path=wm, watermark_position="BottomRight", watermark_text="不靠谱队",
        width=1080, height=1919, wm_style="tiled",
    )
    assert EVEN in _video_filter(args)


def test_odd_width_forces_even_scale():
    args = _build_transcode_args(
        Path("in.mp4"), Path("out.mp4"), None, 2.0, 1.0,
        watermark_path=None, watermark_position="BottomRight", watermark_text="",
        width=1081, height=1920, container="mp4",
    )
    assert EVEN in _video_filter(args)


def test_even_dims_not_scaled():
    """偶数源不应产生多余取偶缩放（保持既有行为，避免影响现有视频转码）。"""
    for w, h in [(1080, 1920), (1920, 1080), (320, 180), (3840, 2160)]:
        args = _build_transcode_args(
            Path("in.mp4"), Path("out.mp4"), None, 2.0, 1.0,
            watermark_path=None, watermark_position="BottomRight", watermark_text="",
            width=w, height=h, container="mp4",
        )
        assert EVEN not in _video_filter(args), f"{w}x{h} 偶数不应取偶缩放"


def test_odd_target_height_forces_even():
    """缩放到奇数目标高时也要取偶。"""
    args = _build_transcode_args(
        Path("in.mp4"), Path("out.mp4"), None, 2.0, 1.0,
        watermark_path=None, watermark_position="BottomRight", watermark_text="",
        width=1920, height=1080, target_height=721, container="mp4",
    )
    assert EVEN in _video_filter(args)


def test_tiled_text_layer_covers_odd_frame(tmp_path):
    """斜排文字层：奇数高(1080x1919)时 tile 网格必须覆盖画面，crop 不越界、能产出 PNG。

    回归 2026-12-13：rows 按 int()+2 高估值算，导致 5x8 网格实际仅 1195x1912 < 画面高 1919，
    crop=1080:1919 越界 → ffmpeg -22（Could not open encoder / Nothing was written）。
    修复：cols/rows 各 +1 保证覆盖。
    """
    import pytest

    from app import transcode_service as ts

    if not ts._resolve_cjk_font():
        pytest.skip("no CJK font for drawtext")
    out = tmp_path / "wm_words.png"
    ts._create_tiled_text_layer(out, 1080, 1919, "不靠谱队", -45, "0xFFFFFF", 26)
    assert out.exists() and out.stat().st_size > 0, "斜纹文字层在 1080x1919 未产出（crop 越界？）"
