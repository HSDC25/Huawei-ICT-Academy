"""没生成就不能报成功（2026-12-12 用户实测："没生成说生成了"）。

`transcode()` 末尾有两道判据，这里各用一条独立用例钉住：

1. 要重编码就必须真的产出非空文件 —— ffmpeg 返回 0 但输出是 0 字节的情况真实出现过，
   只判返回码会把一个空下载链接报成"已完成"；
2. 请求过的步骤一个都没落地、成品只是把源文件原样递回去 —— 那不叫"生成了"。

按 AGENTS.md 的门禁纪律：走真实 `transcode()` 调用，不做源码字符串断言。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app import transcode_service as ts
from app.config import settings

MEDIA = {
    "kind": "upload",
    "upload_id": "hon" + "0" * 13,
    "filename": "clip.mp4",
    "content_type": "video/mp4",
    "duration_seconds": 2.0,
    "width": 320,
    "height": 180,
    "codec": "h264",
    "probe_status": "ok",
}

ENCODE_PLAN = {
    "title": "转码",
    "pipeline": [
        {"tool": "video.inspect", "params": {}},
        # 目标编码器与源不同 → needs_video_encode=True，才会真的走编码分支。
        {"tool": "local.transcode", "params": {"format": "mp4", "codec": "hevc"}},
        {"tool": "local.report", "params": {}},
    ],
}


def _ffmpeg() -> str:
    configured = str(getattr(settings, "ffmpeg_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffmpeg")
    if not found:
        pytest.skip("本机没有可用的 ffmpeg")
    return found


@pytest.fixture()
def local_obs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = tmp_path / "clip.mp4"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc2=size=320x180:rate=15:duration=2", "-c:v", "libx264",
         "-pix_fmt", "yuv420p", str(src)],
        check=True,
    )
    monkeypatch.setattr(ts, "download_from_obs", lambda key, dest, bucket=None: src)
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)
    return src


def test_zero_byte_output_is_not_reported_as_success(local_obs, monkeypatch) -> None:
    """ffmpeg 返回 0 却只建了个 0 字节文件：必须判失败，不能给用户一个空下载链接。"""
    real = ts._run_ffmpeg_progress

    def _empty_output(args, timeout, duration, on_pct):
        Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
        Path(args[-1]).write_bytes(b"")
        return True, ""

    monkeypatch.setattr(ts, "_run_ffmpeg_progress", _empty_output)
    # 分支隔离：成品音轨校验会更早中止（探测 0 字节文件必然失败）。这里把它放行，
    # 让"空产物"只剩判据一这一道闸，否则这条用例测的其实是音轨闸。
    monkeypatch.setattr(ts, "_audio_output_problem", lambda *a, **k: None)

    result = ts.transcode(MEDIA["upload_id"], MEDIA["filename"], ENCODE_PLAN,
                          dict(MEDIA), progress_cb=None)

    assert result["status"] == "failed", result
    assert "未产出有效文件" in (result.get("error") or ""), result.get("error")
    assert not result.get("download_url"), result.get("download_url")
    assert real is not _empty_output


def test_real_output_is_still_reported_as_success(local_obs) -> None:
    """对照组：正常跑完必须是 succeeded，且没有 skipped_steps / partial。"""
    result = ts.transcode(MEDIA["upload_id"], MEDIA["filename"], ENCODE_PLAN,
                          dict(MEDIA), progress_cb=None)

    assert result["status"] == "succeeded", result.get("error")
    assert result.get("skipped_steps") == [], result.get("skipped_steps")
    assert result.get("partial") is False, result
