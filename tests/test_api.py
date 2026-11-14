from __future__ import annotations

import os
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)
LOCAL_MEDIA = {
    "kind": "local",
    "filename": "clip.mp4",
    "content_type": "video/mp4",
    "size_bytes": 52428800,
    "size_mb": 50.0,
    "duration_seconds": 30.0,
    "width": 1920,
    "height": 1080,
    "codec": "h264",
    "probe_status": "ok",
}


def test_health_exposes_fixed_team_name() -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["team_name"] == "不靠谱队"
    assert body["mpc_mode"] == "simulation"


def test_local_plan_accepts_metadata_only_and_never_uploads() -> None:
    response = client.post(
        "/api/plans",
        json={
            "prompt": "压到 50MB 发微信，右下角加 YANLINK 水印，截 3 帧封面",
            "media": LOCAL_MEDIA,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "browser-local"
    assert body["status"] == "planned"
    assert body["planner"]["mode"] == "fallback"
    assert body["media"]["kind"] == "local"
    assert body["media"]["upload_id"] is None
    assert "execution" not in body
    assert all(step["tool"].startswith(("local.", "video.")) for step in body["plan"]["pipeline"])
    assert any("视频未上传" in warning or "未生成新视频" in warning for warning in body["plan"]["warnings"])
    assert not any(Path(os.environ["UPLOAD_DIR"]).iterdir())


def test_upload_endpoint_is_disabled_in_browser_local_mode() -> None:
    response = client.post(
        "/api/uploads",
        files={"file": ("demo.mp4", b"not-a-real-video", "video/mp4")},
    )
    assert response.status_code == 410
    assert "上传已关闭" in response.json()["detail"]
    assert not any(Path(os.environ["UPLOAD_DIR"]).iterdir())


def test_homepage_has_team_name_and_no_inline_script() -> None:
    html = client.get("/").text
    assert "不靠谱队" in html
    assert "视频不离开浏览器" in html
    assert "<script" in html
    assert "<script>" not in html
    assert "/static/app.js" in html


def test_local_plan_download() -> None:
    plan = client.post(
        "/api/plans",
        json={"prompt": "截 2 帧封面", "media": LOCAL_MEDIA},
    )
    plan_id = plan.json()["plan_id"]
    response = client.get(f"/api/plans/{plan_id}/plan")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert "attachment" in response.headers["content-disposition"]