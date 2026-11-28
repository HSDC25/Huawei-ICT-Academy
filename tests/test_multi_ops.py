"""R-07：同一计划里的多个媒体操作必须全部执行，不再只跑第一个。"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app import transcode_service as ts

DEMO = Path(__file__).resolve().parent.parent / "static" / "demo.mp4"


@pytest.fixture()
def local_obs(monkeypatch):
    monkeypatch.setattr(
        ts, "download_from_obs",
        lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest)),
    )
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)


MEDIA = {
    "filename": "demo.mp4",
    "duration_seconds": 5.0,
    "size_mb": 1.5,
    "width": 1280,
    "height": 720,
}


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_gif_frames_resize_all_produce_artifacts(local_obs):
    plan = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {"tool": "media.gif", "params": {"frames": 2, "fps": 1, "max_length": 320}},
            {"tool": "media.frames", "params": {"mode": "count", "count": 2, "fmt": "jpg"}},
            {"tool": "media.resize", "params": {"width": 320, "fmt": "png"}},
            {"tool": "local.report", "params": {}},
        ]
    }
    result = ts.transcode("multi-op", "demo.mp4", plan, dict(MEDIA))
    assert result["status"] == "succeeded", result.get("error")
    kinds = {a["kind"] for a in result["artifacts"]}
    assert {"gif", "frames", "resize"} <= kinds, result["artifacts"]
    # 主产物仍是第一个操作，保持旧字段语义
    assert result["media_artifact"] == "gif"
    assert result["output_filename"].endswith(".gif")
    assert result["frames_zip_url"]
    # 不再有"其余已跳过"的告警
    assert not any("其余已跳过" in w for w in result.get("warnings", []))
