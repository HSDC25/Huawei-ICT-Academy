"""红蓝对抗回归：提示词注入后的下游信任边界（2026-11-28）。

对应红队报告 R-03/R-06/R-07/R-08/R-09/R-10/R-11/R-14/R-15/R-18/R-21。
这里不打模型本身，只验证「模型被骗之后，执行层还能不能扛住」：
- 客户端尺寸/时长不得覆盖服务端 ffprobe 结果
- 计划里的 image_upload_id 必须做格式与归属校验
- 空计划不得静默回落成默认转码
- 上传状态接口必须验归属、且不泄露 obs_key/owner
- 产物名/水印文案剥双向控制符
- bitrate / estimate 入参有白名单与 400
"""
from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import main as m
from app.config import settings
from app.models import MediaInfo
from app.obs import obs_key
from app.planner import _safe_text, _sanitize_params, normalize_plan

MINI_MEDIA = MediaInfo(duration_seconds=10, width=1920, height=1080, size_mb=5)


@pytest.fixture(autouse=True)
def restore_auth():
    """各用例可能临时打开鉴权，结束后必须还原，否则后续用例全被 401。"""
    saved = (settings.download_secret, settings.access_token, settings.allow_shared_access_token)
    yield
    object.__setattr__(settings, "download_secret", saved[0])
    object.__setattr__(settings, "access_token", saved[1])
    object.__setattr__(settings, "allow_shared_access_token", saved[2])


@pytest.fixture
def clean_state():
    m._transcode_inflight.clear()
    m._transcode_done.clear()
    m._transcode_jobs.clear()
    m.upload_records.clear()
    m.transcode_results.clear()
    m.planner_limiter._hits.clear()
    yield
    m._transcode_inflight.clear()
    m._transcode_done.clear()
    m._transcode_jobs.clear()
    m.upload_records.clear()
    m.transcode_results.clear()
    m.planner_limiter._hits.clear()


@pytest.fixture
def api(monkeypatch):
    # 中间件直接调 _access_failure，必须两处都放行才能测到业务层
    monkeypatch.setattr(m, "_access_failure", lambda request: None)
    monkeypatch.setattr(m, "_require_access", lambda request: None)


def _watermark_plan(image_id: str) -> dict:
    return {
        "title": "加水印",
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {
                "tool": "local.watermark",
                "params": {
                    "style": "image",
                    "image_upload_id": image_id,
                    "image_filename": "logo.png",
                    "position": "BottomRight",
                },
            },
            {"tool": "local.report", "params": {}},
        ],
        "warnings": [],
    }


def _watermark_params(plan: dict) -> dict:
    for step in plan.get("pipeline") or []:
        if str(step.get("tool", "")).endswith(".watermark"):
            return step.get("params") or {}
    return {}


def _seed(upload_id: str, *, owner: str = "sess:a", **extra) -> None:
    record = {
        "filename": "demo.mp4",
        "duration_seconds": 60.0,
        "width": 3840,
        "height": 2160,
        "size_mb": 8.0,
        "obs_key": f"input/{upload_id}/demo.mp4",
        "owner": owner,
    }
    record.update(extra)
    m._remember(m.upload_records, upload_id, record)


# ---------------------------------------------------------------- R-10 控制符


def test_safe_text_strips_bidi_and_zero_width() -> None:
    assert _safe_text("a\u202eb.txt", "d", 60) == "ab.txt"
    assert _safe_text("\u200b\u2066x\ufeff", "d", 60) == "x"


# ------------------------------------------------- R-11 / R-14 对象键与归属


def test_obs_key_sanitizes_upload_id() -> None:
    key = obs_key("../../done", "x.png")
    assert "/../" not in key and ".." not in key
    assert key.startswith("input/")


def test_obs_key_rejects_all_illegal_id() -> None:
    with pytest.raises(ValueError):
        obs_key("../..", "x.png")


def test_planner_drops_traversal_image_upload_id() -> None:
    plan = normalize_plan(_watermark_plan("../../done"), "", MINI_MEDIA, mode="local")
    assert "image_upload_id" not in _watermark_params(plan.model_dump())


def test_planner_keeps_hex_image_upload_id() -> None:
    valid = "a1b2c3d4e5f60718"
    plan = normalize_plan(_watermark_plan(valid), "", MINI_MEDIA, mode="local")
    assert _watermark_params(plan.model_dump())["image_upload_id"] == valid


def test_transcode_rejects_foreign_watermark_asset(api, monkeypatch) -> None:
    object.__setattr__(settings, "download_secret", "unit-test-secret")
    monkeypatch.setattr(m, "_request_subject", lambda request: "sess:a")
    _seed("up-mine", owner="sess:a")
    _seed("img-other", owner="sess:b", is_image=True, probe_status="image")
    client = TestClient(m.app)
    resp = client.post(
        "/api/transcode",
        json={
            "upload_id": "up-mine",
            "filename": "demo.mp4",
            "plan": _watermark_plan("img-other"),
        },
    )
    assert resp.status_code == 404, resp.text


def test_transcode_rejects_non_image_watermark_asset(api, monkeypatch) -> None:
    object.__setattr__(settings, "download_secret", "unit-test-secret")
    monkeypatch.setattr(m, "_request_subject", lambda request: "sess:a")
    _seed("up-mine", owner="sess:a")
    _seed("vid-same", owner="sess:a", is_image=False)
    client = TestClient(m.app)
    resp = client.post(
        "/api/transcode",
        json={
            "upload_id": "up-mine",
            "filename": "demo.mp4",
            "plan": _watermark_plan("vid-same"),
        },
    )
    assert resp.status_code == 400, resp.text


# ------------------------------------------------------- R-15 上传状态越权


def test_upload_status_checks_owner_and_hides_internal_fields(api, monkeypatch) -> None:
    object.__setattr__(settings, "download_secret", "unit-test-secret")
    _seed("up-b", owner="sess:b")

    monkeypatch.setattr(m, "_request_subject", lambda request: "sess:a")
    client = TestClient(m.app)
    assert client.get("/api/uploads/up-b/status").status_code == 404

    monkeypatch.setattr(m, "_request_subject", lambda request: "sess:b")
    ok = client.get("/api/uploads/up-b/status")
    assert ok.status_code == 200, ok.text
    media = ok.json()["media"]
    assert media["filename"] == "demo.mp4"
    assert "obs_key" not in media
    assert "owner" not in media


# ------------------------------------------------- R-18 / R-21 元数据以探测为准


def test_transcode_uses_probed_media_not_client_values(api, monkeypatch) -> None:
    monkeypatch.setattr(m, "_request_subject", lambda request: "sess:a")
    _seed("up-4k", owner="sess:a")
    captured: dict = {}

    def _fake_job(job_id, upload_id, filename, plan, media, fingerprint):
        captured.update(media)
        m._TRANSCODE_SEM.release()

    monkeypatch.setattr(m, "_run_transcode_job", _fake_job)
    client = TestClient(m.app)
    resp = client.post(
        "/api/transcode",
        json={
            "upload_id": "up-4k",
            "filename": "demo.mp4",
            "plan": {
                "title": "转码",
                "pipeline": [
                    {"tool": "video.inspect", "params": {}},
                    {"tool": "local.transcode", "params": {"max_size_mb": 50}},
                    {"tool": "local.report", "params": {}},
                ],
            },
            # 伪造 1×1 / 1s：不能覆盖服务端记录里的 3840×2160 / 60s
            "media": {"width": 1, "height": 1, "duration_seconds": 1, "size_mb": 8},
        },
    )
    assert resp.status_code == 202, resp.text
    for _ in range(50):
        if captured:
            break
        time.sleep(0.02)
    assert captured["width"] == 3840
    assert captured["height"] == 2160
    assert captured["duration_seconds"] == 60.0


def test_media_info_rejects_degenerate_dimensions() -> None:
    with pytest.raises(ValidationError):
        MediaInfo(width=0, height=0, duration_seconds=10)
    with pytest.raises(ValidationError):
        MediaInfo(duration_seconds=-1)


# ------------------------------------------------------------- R-03 / R-06


def test_empty_plan_is_rejected(api, monkeypatch) -> None:
    _seed("up-empty")
    monkeypatch.setattr(m, "_request_subject", lambda request: "sess:a")
    client = TestClient(m.app)
    resp = client.post("/api/transcode", json={"upload_id": "up-empty", "plan": {"pipeline": []}})
    assert resp.status_code == 400, resp.text


def test_transcode_revalidation_honours_prompt(api, monkeypatch) -> None:
    monkeypatch.setattr(m, "_request_subject", lambda request: "sess:a")
    _seed("up-nw", owner="sess:a")
    captured: dict = {}

    def _fake_job(job_id, upload_id, filename, plan, media, fingerprint):
        captured["plan"] = plan
        m._TRANSCODE_SEM.release()

    monkeypatch.setattr(m, "_run_transcode_job", _fake_job)
    client = TestClient(m.app)
    resp = client.post(
        "/api/transcode",
        json={
            "upload_id": "up-nw",
            "filename": "demo.mp4",
            "prompt": "只截三张封面图，不要水印",
            "plan": _watermark_plan("a1b2c3d4e5f60718"),
        },
    )
    assert resp.status_code == 202, resp.text
    for _ in range(50):
        if captured:
            break
        time.sleep(0.02)
    tools = [str(s.get("tool", "")) for s in captured["plan"].get("pipeline") or []]
    assert not any(t.endswith(".watermark") for t in tools)


# ------------------------------------------------------------- R-08 / R-09


def test_audio_bitrate_is_whitelisted() -> None:
    huge = "x" * 100_000
    assert _sanitize_params("media.audio", {"bitrate": huge}, None)["bitrate"] == "192k"
    assert _sanitize_params("media.audio", {"bitrate": "9999k"}, None)["bitrate"] == "512k"
    assert _sanitize_params("media.audio", {"bitrate": "64k"}, None)["bitrate"] == "64k"


@pytest.mark.parametrize(
    "media",
    [
        {"duration_seconds": "abc"},
        {"duration_seconds": "1e999", "fps": "abc"},
        {"width": {"x": 1}},
    ],
)
def test_estimate_rejects_malformed_media(api, media) -> None:
    client = TestClient(m.app)
    resp = client.post(
        "/api/estimate",
        json={
            "plan": {"pipeline": [{"tool": "media.frames", "params": {"mode": "complete"}}]},
            "media": media,
        },
    )
    assert resp.status_code == 400, resp.text