"""PNG→JPG：透明区域必须合成白底并给出警告（2026-11-28 用户反馈）。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app import transcode_service as ts
from app.config import settings


def _ffmpeg() -> str:
    configured = str(getattr(settings, "ffmpeg_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffmpeg")
    if not found:
        pytest.skip("本机没有可用的 ffmpeg")
    return found


def _transparent_png(path: Path) -> None:
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "color=c=red@0.0:s=64x64,format=rgba",
         "-frames:v", "1", str(path)],
        check=True,
    )


def _corner_rgb(path: Path, tmp: Path) -> bytes:
    """解出首帧首个像素（AVIF 的 crop 滤镜在当前 ffmpeg 上取不到尺寸，故整帧解码）。"""
    raw = tmp / "corner.rgb"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-i", str(path),
         "-frames:v", "1", "-pix_fmt", "rgb24",
         "-f", "rawvideo", str(raw)],
        check=True,
    )
    return raw.read_bytes()[:3]


def test_transparent_png_watermark_to_jpg_flattens_white(tmp_path: Path) -> None:
    src = tmp_path / "src.png"
    out = tmp_path / "out.jpg"
    _transparent_png(src)

    res = ts.watermark_image(src, out, width=64, height=64, text="")
    assert "error" not in res, res
    assert out.exists()
    assert any("透明" in w and "白色" in w for w in res.get("warnings", [])), res

    assert min(_corner_rgb(out, tmp_path)) >= 240, "透明区域没有被合成到白底"


def test_transparent_png_resize_to_jpg_flattens_white(tmp_path: Path) -> None:
    src = tmp_path / "src.png"
    out = tmp_path / "scaled.jpg"
    _transparent_png(src)

    res = ts.resize_image(src, out, width=32, fmt="jpg")
    assert "error" not in res, res
    assert any("透明" in w for w in res.get("warnings", [])), res
    assert min(_corner_rgb(out, tmp_path)) >= 240


def _opaque_png(path: Path) -> None:
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "color=c=red:s=32x32,format=rgb24",
         "-frames:v", "1", str(path)],
        check=True,
    )


def test_opaque_png_to_avif(tmp_path: Path) -> None:
    src = tmp_path / "opaque.png"
    out = tmp_path / "out.avif"
    _opaque_png(src)
    res = ts.watermark_image(src, out, width=32, height=32, text="")
    assert "error" not in res, res
    assert out.exists() and out.stat().st_size > 0
    assert not res.get("warnings")


def _avifdec() -> Path | None:
    enc = Path(str(getattr(settings, "avifenc_path", "") or ""))
    cand = enc.with_name("avifdec.exe" if enc.suffix.lower() == ".exe" else "avifdec")
    return cand if cand.exists() else None


def test_transparent_png_to_avif_preserves_alpha_with_encoder(tmp_path: Path) -> None:
    if not ts.avif_encoder_available():
        pytest.skip("没有 avifenc")
    dec = _avifdec()
    if dec is None:
        pytest.skip("没有 avifdec")

    src = tmp_path / "src.png"
    out = tmp_path / "out.avif"
    _transparent_png(src)
    res = ts.watermark_image(src, out, width=64, height=64, text="")
    assert "error" not in res, res
    assert not res.get("warnings"), res

    png = tmp_path / "decoded.png"
    subprocess.run([str(dec), str(out), str(png)], check=True, capture_output=True)
    raw = tmp_path / "decoded.rgba"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-i", str(png), "-frames:v", "1",
         "-pix_fmt", "rgba", "-f", "rawvideo", str(raw)],
        check=True,
    )
    alpha = raw.read_bytes()[3::4]
    assert min(alpha) == 0, "AVIF 没有保留透明区域"


def test_transparent_png_to_avif_fallback_without_encoder(tmp_path: Path) -> None:
    """没有 avifenc 时退回 ffmpeg：合成白底并警告。"""
    saved = settings.avifenc_path
    object.__setattr__(settings, "avifenc_path", "")
    try:
        src = tmp_path / "src.png"
        out = tmp_path / "out.avif"
        _transparent_png(src)
        res = ts.watermark_image(src, out, width=64, height=64, text="")
        assert "error" not in res, res
        assert any("AVIF" in w and "透明" in w for w in res.get("warnings", [])), res
        assert min(_corner_rgb(out, tmp_path)) >= 240
    finally:
        object.__setattr__(settings, "avifenc_path", saved)
