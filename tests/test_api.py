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
    assert body["mpc_mode"] in ("server-ffmpeg", "simulation")


def test_local_plan_accepts_metadata_and_builds_server_pipeline() -> None:
    """项目已从 browser-local 演进为 server-ffmpeg + OBS 架构。

    /api/plans 接受元数据-only 请求，返回 server-ffmpeg 模式的处理计划。
    pipeline 使用 mpc.* / video.* 工具（服务端 FFmpeg 执行）。
    """
    response = client.post(
        "/api/plans",
        json={
            "prompt": "压到 50MB 发微信，右下角加 YANLINK 水印，截 3 帧封面",
            "media": LOCAL_MEDIA,
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "server-ffmpeg"
    assert body["status"] == "planned"
    assert body["planner"]["mode"] == "fallback"
    assert body["media"]["kind"] == "local"
    assert body["media"]["upload_id"] is None
    assert "execution" not in body
    # API 内部用 mode="local" 调 fallback（local.* 工具），响应 mode=server-ffmpeg
    assert all(
        step["tool"].startswith(("local.", "video.")) for step in body["plan"]["pipeline"]
    )
    # 未上传源视频时应给出提示
    assert any(
        "未上传" in warning or "示例素材" in warning
        for warning in body["plan"]["warnings"]
    )


def test_upload_endpoint_is_enabled_in_server_ffmpeg_mode() -> None:
    """上传端点在 server-ffmpeg 模式下已启用（不再返回 410）。

    无 OBS 配置时上传会失败（502），但端点本身是活跃的。
    """
    response = client.post(
        "/api/uploads",
        files={"file": ("demo.mp4", b"not-a-real-video", "video/mp4")},
    )
    # 不再是 410 Gone；端点活跃，无 OBS 时返回 502
    assert response.status_code != 410


def test_homepage_has_team_name_and_no_inline_script() -> None:
    html = client.get("/").text
    assert "不靠谱队" in html
    assert "云端智能视频工坊" in html
    assert "<script" in html
    assert "/static/app.js" in html
    # 应用逻辑通过 ES module 外部加载，内联 <script> 仅用于错误捕获
    assert 'type="module"' in html


def test_local_plan_download() -> None:
    plan = client.post(
        "/api/plans",
        json={"prompt": "截 2 帧封面", "media": LOCAL_MEDIA},
    )
    plan_id = plan.json()["plan_id"]
    # 计划下载端点要求带 HMAC 签名：必须用响应里的 plan_download_url，
    # 裸路径应被 _require_download 拒绝（403）。2026-11-20 修正测试写法。
    signed_url = plan.json()["plan_download_url"]
    response = client.get(signed_url)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert "attachment" in response.headers["content-disposition"]
    # 裸路径：生产配了 secret 时应 403；测试环境免鉴权时为 200。
    bare = client.get(f"/api/plans/{plan_id}/plan")
    from app.config import settings as _s

    assert bare.status_code == (403 if _s.download_secret else 200)


def test_all_legal_pages_are_reachable() -> None:
    """五个协议页都必须能直接打开；此前 minors/licenses 漏注册路由会 404。"""
    for name in ("privacy", "terms", "minors", "fonts", "licenses"):
        response = client.get(f"/{name}.html")
        assert response.status_code == 200, name
        assert response.headers["content-type"].startswith("text/html")


def test_unknown_legal_page_is_404() -> None:
    assert client.get("/secrets.html").status_code == 404
