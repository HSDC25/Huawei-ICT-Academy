"""裁剪容器兼容回归：webm(VP8)→mp4 必须重编码 H.264（mp4 不支持 VP8 视频），音频转 AAC。"""
from pathlib import Path
import subprocess
import pytest
from app.config import settings
from app.transcode_service import clip_video, probe_metadata

FFMPEG = str(getattr(settings, "ffmpeg_path", "") or "")
pytestmark = pytest.mark.skipif(not (FFMPEG and Path(FFMPEG).exists()), reason="无 ffmpeg 可执行")


def _mk_webm(p: Path) -> None:
    subprocess.run([FFMPEG, "-y", "-hide_banner", "-f", "lavfi",
                    "-i", "testsrc=duration=2:size=160x120:rate=15",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
                    "-c:v", "libvpx", "-c:a", "libopus", str(p)],
                   check=True, capture_output=True)


def test_clip_webm_vp8_to_mp4_reencodes_h264_aac(tmp_path):
    src = tmp_path / "s.webm"; _mk_webm(src)
    out = tmp_path / "o.mp4"
    r = clip_video(src, out, 0.0, end=1.0, precise=False)
    assert "error" not in r, r
    m = probe_metadata(out)
    assert m.get("codec") == "h264", m
    assert "aac" in (m.get("audio_codecs") or []), m
    assert out.stat().st_size > 0


def test_clip_webm_to_webm_ok(tmp_path):
    src = tmp_path / "s.webm"; _mk_webm(src)
    out = tmp_path / "o.webm"
    r = clip_video(src, out, 0.0, end=1.0, precise=False)
    assert "error" not in r, r
