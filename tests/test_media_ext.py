"""GIF 合成/逐帧、视频裁剪、时间解析 单测。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.config import settings
from app.fallback import _extract_clip_range
from app.transcode_service import build_gif, clip_video, extract_gif_frames


def _make_images(d: Path, n: int = 3) -> list[Path]:
    d.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(n):
        p = d / f"{i:05d}.png"
        subprocess.run([settings.ffmpeg_path, "-y", "-f", "lavfi", "-i",
                        f"color=c=0x{(0x1A73E8 + i * 0x222222):06X}:s=160x90:d=1",
                        "-frames:v", "1", str(p)], capture_output=True)
        paths.append(p)
    return paths


def test_clip_range_parser() -> None:
    assert _extract_clip_range("裁剪第10到第25秒") == (10.0, 25.0)
    assert _extract_clip_range("剪出 5-12 秒的片段") == (5.0, 12.0)
    assert _extract_clip_range("截取 00:10-00:25 这段") == (10.0, 25.0)
    assert _extract_clip_range("裁剪：从第30秒开始持续10秒") == (30.0, 40.0)
    assert _extract_clip_range("从开头5秒到结尾2秒裁剪", 100) == (5.0, 98.0)
    assert _extract_clip_range("压到50MB发微信") is None


def test_build_gif_and_extract_frames(tmp_path: Path) -> None:
    imgs = _make_images(tmp_path / "in")
    gif = tmp_path / "out.gif"
    r = build_gif(imgs, gif, fps=2, max_length=160)
    assert "error" not in r, r
    assert gif.exists() and gif.stat().st_size > 0
    fd = tmp_path / "frames"
    fr = extract_gif_frames(gif, fd)
    assert "error" not in fr, fr
    assert fr["frames"] == 3


def test_clip_video_fast_and_precise(tmp_path: Path) -> None:
    src = Path("/tmp/wm_test/src.mp4")
    if not src.exists():
        pytest.skip("测试视频不存在")
    out_fast = tmp_path / "fast.mp4"
    rf = clip_video(src, out_fast, 0.5, duration=1.0, precise=False)
    assert "error" not in rf, rf
    assert out_fast.exists()
    out_precise = tmp_path / "precise.mp4"
    rp = clip_video(src, out_precise, 0.5, duration=1.0, precise=True)
    assert "error" not in rp, rp
    assert out_precise.exists()


def test_clip_video_bad_range(tmp_path: Path) -> None:
    r = clip_video(Path("/tmp/wm_test/src.mp4"), tmp_path / "x.mp4", -1, duration=1)
    assert "error" in r
