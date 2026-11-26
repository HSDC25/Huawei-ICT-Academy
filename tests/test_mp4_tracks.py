"""数据轨搬运 + 图片水印自适应尺寸的回归（2026-11-26）。

背景见 `app/mp4_tracks.py` 顶部注释：FFmpeg 的 mp4 复用器写不出 `mett`
（Android EIS 逐帧防抖元数据），只要重编码就必丢。真实文件的搬运在本机用
一段 1080P HLG 素材实测过——搬完这条轨的载荷 MD5 与源完全一致，视频帧逐位
不变、音轨 MD5 不变。这里落成测试的是两条硬约束：

1. **没有数据轨时必须是纯 no-op**（不能因为多一次调用就改动成品字节）；
2. **输入坏了也不能毁掉成品**（先写临时文件、失败原样保留）。

自适应尺寸那组用例锁的是"旧实现写死 width // 5"这个回归点：
1920 宽给 384px，占画面宽 20%，用户实测反馈压画面。
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

from app.config import settings


def _bin(name: str) -> str:
    configured = str(getattr(settings, f"{name}_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which(name)
    if not found:
        pytest.skip(f"本机没有可用的 {name}")
    return found


def _make_mp4(path: Path, seconds: int = 1) -> Path:
    subprocess.run(
        [_bin("ffmpeg"), "-y", "-v", "error", "-f", "lavfi",
         "-i", f"testsrc2=size=160x120:rate=10:duration={seconds}",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )
    return path


def _make_png(path: Path, size: str) -> Path:
    subprocess.run(
        [_bin("ffmpeg"), "-y", "-v", "error", "-f", "lavfi",
         "-i", f"color=c=red:s={size},format=rgba", "-frames:v", "1", str(path)],
        check=True,
    )
    return path


def _md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes(), usedforsecurity=False).hexdigest()


@pytest.fixture()
def plain_mp4s(tmp_path: Path) -> tuple[Path, Path]:
    return _make_mp4(tmp_path / "src.mp4"), _make_mp4(tmp_path / "dst.mp4")


def test_noop_when_source_has_no_data_track(plain_mp4s: tuple[Path, Path]) -> None:
    from app.mp4_tracks import preserve_data_tracks

    src, dst = plain_mp4s
    before = _md5(dst)
    result = preserve_data_tracks(src, dst)

    assert result == {"tracks": 0, "reason": None}, result
    assert _md5(dst) == before, "没有数据轨时不允许改动成品任何一个字节"


def test_corrupt_source_never_damages_output(plain_mp4s: tuple[Path, Path], tmp_path: Path) -> None:
    from app.mp4_tracks import preserve_data_tracks

    _src, dst = plain_mp4s
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"\x00\x00\x00\x20ftypisom")  # 声明 32 字节但只有 12 字节

    before = _md5(dst)
    result = preserve_data_tracks(broken, dst)

    assert result["tracks"] == 0
    assert result["reason"], "失败必须给出原因，不能静默返回"
    assert _md5(dst) == before, "搬运失败时成品必须原样保留"


def test_missing_source_file_is_reported(tmp_path: Path) -> None:
    from app.mp4_tracks import preserve_data_tracks

    dst = _make_mp4(tmp_path / "dst.mp4")
    before = _md5(dst)
    result = preserve_data_tracks(tmp_path / "nope.mp4", dst)

    assert result["tracks"] == 0
    assert result["reason"]
    assert _md5(dst) == before


@pytest.mark.parametrize("frame,dst_short", [
    ((1920, 1080), 1080),
    ((1080, 1920), 1080),   # 竖屏取宽度做短边
    ((640, 360), 360),
    ((3840, 2160), 2160),
])
def test_watermark_scale_follows_short_side(
    tmp_path: Path, frame: tuple[int, int], dst_short: int
) -> None:
    from app.transcode_service import WM_IMAGE_SHORT_SIDE_RATIO, _watermark_scale_filter

    logo = _make_png(tmp_path / "logo.png", "512x512")
    expr = _watermark_scale_filter(logo, *frame)

    w, h = (int(x) for x in expr.replace("scale=", "").split(":")[:2])
    expected = round(dst_short * WM_IMAGE_SHORT_SIDE_RATIO)
    expected = max(64, min(576, expected))
    expected -= expected % 2  # 目标长边取偶数，避免 475×476 这种差一像素的宽高比
    assert max(w, h) == expected, expr
    # 保持宽高比、且是偶数（避免后续 yuv420 半像素错位）
    assert abs(w - h) <= 2, expr
    assert w % 2 == 0 and h % 2 == 0, expr


def test_watermark_scale_is_not_upscaled(tmp_path: Path) -> None:
    from app.transcode_service import _watermark_scale_filter

    logo = _make_png(tmp_path / "tiny.png", "64x64")
    assert _watermark_scale_filter(logo, 1920, 1080) == "scale=64:64:flags=lanczos"


def test_watermark_scale_clamped_on_extreme_frames(tmp_path: Path) -> None:
    from app.transcode_service import _watermark_scale_filter

    logo = _make_png(tmp_path / "logo.png", "1024x1024")
    huge = _watermark_scale_filter(logo, 7680, 4320)      # 上限 576
    tiny = _watermark_scale_filter(logo, 120, 68)         # 下限 64
    assert huge.startswith("scale=576:"), huge
    assert tiny.startswith("scale=64:"), tiny


def test_watermark_scale_falls_back_when_asset_unprobeable(tmp_path: Path) -> None:
    from app.transcode_service import _watermark_scale_filter

    junk = tmp_path / "broken.png"
    junk.write_bytes(b"definitely not a png")
    expr = _watermark_scale_filter(junk, 1920, 1080)
    # 探不到尺寸时退回"按目标长边夹宽度"的表达式，不能抛异常
    assert expr == "scale='min(238,iw)':-2:flags=lanczos", expr


def test_portrait_logo_keeps_aspect(tmp_path: Path) -> None:
    from app.transcode_service import _watermark_scale_filter

    logo = _make_png(tmp_path / "portrait.png", "200x600")
    expr = _watermark_scale_filter(logo, 1920, 1080)
    w, h = (int(x) for x in expr.replace("scale=", "").split(":")[:2])
    assert h == 238          # 长边对齐目标
    assert w == 80           # 200/600 比例，且取偶数
