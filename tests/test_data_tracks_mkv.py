"""数据轨搬运只对 MP4/MOV 生效；MKV 输出不应产生"size 异常"乱码提示。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.config import settings
from app.mp4_tracks import preserve_data_tracks


def _ffmpeg() -> str:
    configured = str(getattr(settings, "ffmpeg_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffmpeg")
    if not found:
        pytest.skip("本机没有可用的 ffmpeg")
    return found


def _make(tmp_path: Path, name: str) -> Path:
    out = tmp_path / name
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc2=s=160x90:d=0.5:r=10", "-c:v", "libx264", str(out)],
        check=True,
    )
    return out


def test_mkv_target_skips_data_track_migration(tmp_path: Path) -> None:
    src = _make(tmp_path, "src.mp4")
    dst = _make(tmp_path, "out.mkv")
    res = preserve_data_tracks(src, dst)
    assert res == {"tracks": 0, "reason": None}, res


def test_mp4_target_still_migrates(tmp_path: Path) -> None:
    src = _make(tmp_path, "src.mp4")
    dst = _make(tmp_path, "out.mp4")
    res = preserve_data_tracks(src, dst)
    # 没有 mett/mebx 数据轨：正常返回 0 条，且不带警告
    assert res.get("reason") is None, res
    assert res.get("tracks") == 0
