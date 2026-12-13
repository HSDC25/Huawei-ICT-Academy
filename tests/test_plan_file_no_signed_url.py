"""可下载的计划文件里不许出现带临时凭证的下载链接。

2026-12-13 用户在下载目录里翻计划文件，发现 `plan_download_url` 带着 `exp`+`sig`
明晃晃躺在 JSON 里——那是一张 1 小时内可下载该计划的票据，发给别人就等于把票据
一起发了。处理报告早就是干净的（`download_url: ""` + `download_note`），计划文件
却还在 `json.dumps(model.model_dump())` 原样落盘。

门禁走真实调用：建计划 → 用签名地址把文件下下来 → 断言正文里没有签名参数。
只断言源码字符串的话，删掉真判定也照样绿（UPDATE_NOTES 22.2 的空转门禁）。
"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

import app.main as main
from app.config import settings

client = TestClient(main.app)

VIDEO_MEDIA = {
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
    "preview_url": "https://obs.example/upload/a.mp4?sig=preview-sig&exp=1893456000",
}

IMAGE_MEDIA = {
    "kind": "local",
    "filename": "shot.png",
    "content_type": "image/png",
    "size_bytes": 264168,
    "size_mb": 0.25,
    "probe_status": "image",
}


def _create_plan(media: dict, prompt: str = "截 2 帧封面") -> dict:
    response = client.post("/api/plans", json={"prompt": prompt, "media": media})
    assert response.status_code == 200, response.text
    return response.json()


def _download_plan_file(path: str) -> str:
    """带签名把计划文件下下来，返回正文。

    票据在无密钥状态下签发，这里现签一次（与 test_same_origin_download 同一做法），
    这样正文里的 exp/sig 是真实存在的——否则"文件里没有 sig="是句空话。
    """
    object.__setattr__(settings, "download_secret", "plan-file-gate-secret")
    object.__setattr__(settings, "allow_insecure_downloads", False)
    try:
        signed = main._download_url(path)
        assert "sig=" in signed and "exp=" in signed, signed
        response = client.get(signed)
        assert response.status_code == 200, response.text
        return response.text
    finally:
        object.__setattr__(settings, "download_secret", "")
        object.__setattr__(settings, "allow_insecure_downloads", True)


def test_local_plan_file_has_no_signed_download_url() -> None:
    plan = _create_plan(VIDEO_MEDIA)
    text = _download_plan_file(f"/api/plans/{plan['plan_id']}/plan")
    body = json.loads(text)
    assert "plan_download_url" not in body
    assert "exp=" not in text and "sig=" not in text, text
    assert body["download_note"]


def test_local_plan_file_drops_preview_url() -> None:
    """media.preview_url 是 OBS 预览签名链接（临时凭证），同样不能进文件。"""
    plan = _create_plan(VIDEO_MEDIA)
    assert plan["media"]["preview_url"], "前提：响应里带预览链接"
    text = _download_plan_file(f"/api/plans/{plan['plan_id']}/plan")
    assert "preview-sig" not in text
    assert "preview_url" not in json.loads(text)["media"]


def test_job_plan_file_has_no_signed_download_url() -> None:
    job = client.post("/api/jobs", json={"prompt": "压到 50MB 发微信"}).json()
    text = _download_plan_file(f"/api/jobs/{job['job_id']}/plan")
    body = json.loads(text)
    assert "plan_download_url" not in body
    assert "exp=" not in text and "sig=" not in text, text
    assert body["download_note"]


def test_api_response_still_carries_plan_download_url() -> None:
    """只有落盘那份要脱敏：前端下载按钮与 tests/test_api.py 都靠响应里的这个字段。"""
    plan = _create_plan(VIDEO_MEDIA)
    assert plan["plan_download_url"].startswith(f"/api/plans/{plan['plan_id']}/plan")

    job = client.post("/api/jobs", json={"prompt": "压到 50MB 发微信"}).json()
    assert job["plan_download_url"].startswith(f"/api/jobs/{job['job_id']}/plan")


def test_image_plan_note_does_not_say_video() -> None:
    """图片任务的计划说明不能照搬「视频已上传至 OBS…截帧」。"""
    note = _create_plan(IMAGE_MEDIA, prompt="叠加隐形水印")["note"]
    assert note.startswith("图片已上传至 OBS")
    assert "视频已上传至 OBS" not in note
    assert "截帧" not in note


def test_video_plan_note_still_says_video() -> None:
    note = _create_plan(VIDEO_MEDIA)["note"]
    assert note.startswith("视频已上传至 OBS")
    assert "截帧" in note
