"""产物清单回归：转码/水印与逐帧不再互斥，产物全部可下载。"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app import transcode_service as ts


DEMO = Path(__file__).resolve().parent.parent / "static" / "demo.mp4"


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_transcode_and_frames_are_not_mutually_exclusive(monkeypatch):
    """计划里同时有 local.transcode 与 media.frames 时，视频与逐帧 ZIP 都必须产出。"""
    monkeypatch.setattr(
        ts,
        "download_from_obs",
        lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest)),
    )
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)

    plan = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {
                "tool": "local.transcode",
                "params": {"resolution": "480p", "container": "mp4", "codec": "h264"},
            },
            {"tool": "media.frames", "params": {"mode": "complete", "fmt": "png", "count": 0}},
            {"tool": "local.report", "params": {}},
        ]
    }
    media = {
        "filename": "demo.mp4",
        "duration_seconds": 5.0,
        "size_mb": 1.5,
        "width": 1280,
        "height": 720,
    }

    result = ts.transcode("test-upload", "demo.mp4", plan, media)

    assert result["status"] == "succeeded", result.get("error")
    assert result["download_url"]
    kinds = {a["kind"] for a in result["artifacts"]}
    assert "frames" in kinds, result["artifacts"]
    assert "report" in kinds, result["artifacts"]
    assert result["frames_zip_url"], "逐帧 ZIP 必须有独立下载链接"
    # 主输出仍是视频，ZIP 与报告在 artifacts 中，互斥已解除
    assert result["output_filename"].endswith(".mp4")
