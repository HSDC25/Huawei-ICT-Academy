"""杜比视界容器元数据：dvvC 生成与 MP4 补盒（2026-11-29）。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from app.config import settings
from app.dv_meta import build_dovi_config, patch_mp4_dovi


def _ffmpeg() -> str:
    configured = str(getattr(settings, "ffmpeg_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffmpeg")
    if not found:
        pytest.skip("本机没有可用的 ffmpeg")
    return found


def _ffprobe() -> str:
    configured = str(getattr(settings, "ffprobe_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffprobe")
    if not found:
        pytest.skip("本机没有可用的 ffprobe")
    return found


def test_dovi_config_bytes_match_real_sample() -> None:
    cfg = build_dovi_config(8, 7, 4)
    assert len(cfg) == 24
    # 与源片 dvvC 实测字节一致：01 00 10 3d 40
    assert cfg[:5] == bytes.fromhex("0100103d40")


@pytest.fixture()
def hevc_mp4(tmp_path: Path) -> Path:
    out = tmp_path / "plain.mp4"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc2=s=320x180:d=1:r=30",
         "-c:v", "libx265", "-pix_fmt", "yuv420p10le",
         "-movflags", "+faststart", str(out)],
        check=True,
    )
    return out


def _probe(path: Path) -> dict:
    proc = subprocess.run(
        [_ffprobe(), "-v", "error", "-show_streams", "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return json.loads(proc.stdout)


def _packets(path: Path) -> int:
    proc = subprocess.run(
        [_ffprobe(), "-v", "error", "-select_streams", "v:0", "-count_packets",
         "-show_entries", "stream=nb_read_packets", "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return int(proc.stdout.strip() or 0)


def test_patch_adds_dovi_config_without_breaking_samples(hevc_mp4: Path) -> None:
    before = _packets(hevc_mp4)
    assert patch_mp4_dovi(hevc_mp4, 8, 7, 4) is True

    stream = next(s for s in _probe(hevc_mp4)["streams"] if s.get("codec_type") == "video")
    dovi = next((sd for sd in stream.get("side_data_list") or []
                 if "DOVI" in sd.get("side_data_type", "")), None)
    assert dovi is not None, stream.get("side_data_list")
    assert dovi["dv_profile"] == 8
    assert dovi["dv_level"] == 7
    assert dovi["dv_bl_signal_compatibility_id"] == 4
    # faststart 下 moov 在 mdat 前，补盒后 stco 必须已平移，包数不能变
    assert _packets(hevc_mp4) == before


def test_patch_is_idempotent(hevc_mp4: Path) -> None:
    assert patch_mp4_dovi(hevc_mp4, 8, 7, 4) is True
    assert patch_mp4_dovi(hevc_mp4, 8, 7, 4) is False
