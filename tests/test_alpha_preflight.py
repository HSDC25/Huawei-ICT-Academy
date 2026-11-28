"""透明图转 JPG 的执行前预检与强制确认（2026-11-28）。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import main as m


@pytest.fixture(autouse=True)
def clean_state():
    m._transcode_inflight.clear()
    m._transcode_done.clear()
    m._transcode_jobs.clear()
    m.upload_records.clear()
    m.transcode_results.clear()
    m.local_plans.clear()
    m.local_plan_context.clear()
    m.planner_limiter._hits.clear()
    yield
    m._transcode_inflight.clear()
    m._transcode_done.clear()
    m._transcode_jobs.clear()
    m.upload_records.clear()
    m.transcode_results.clear()
    m.local_plans.clear()
    m.local_plan_context.clear()


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(m, "_access_failure", lambda request: None)
    monkeypatch.setattr(m, "_require_access", lambda request: None)


def _seed(upload_id: str, *, pix_fmt: str = "rgba", is_image: bool = True, name: str = "a.png") -> None:
    m._remember(m.upload_records, upload_id, {
        "filename": name,
        "is_image": is_image,
        "pix_fmt": pix_fmt,
        "size_mb": 1.0,
        "width": 2560,
        "height": 2560,
        "obs_key": f"input/{upload_id}/{name}",
        "owner": "",
    })


def _plan(format_: str = "jpg") -> dict:
    return {"title": "格式转换", "pipeline": [
        {"tool": "video.inspect", "params": {}},
        {"tool": "local.transcode", "params": {"format": format_}},
    ]}


def _job_stub(monkeypatch):
    def _fake_job(job_id, upload_id, filename, plan, media, fingerprint):
        m._TRANSCODE_SEM.release()

    monkeypatch.setattr(m, "_run_transcode_job", _fake_job)


def test_preflight_flags_alpha_to_jpeg(api, register_plan) -> None:
    _seed("img-alpha")
    pid = register_plan(_plan("jpg"), upload_id="img-alpha")
    client = TestClient(m.app)
    body = client.post("/api/transcode/preflight",
                       json={"upload_id": "img-alpha", "plan_id": pid}).json()
    assert body["requires_confirmation"] is True
    assert body["warnings"][0]["code"] == "alpha_lossy"


@pytest.mark.parametrize("pix_fmt,format_", [("rgb24", "jpg"), ("rgba", "png")])
def test_preflight_silent_when_lossless(api, register_plan, pix_fmt, format_) -> None:
    _seed("img-safe", pix_fmt=pix_fmt)
    pid = register_plan(_plan(format_), upload_id="img-safe")
    client = TestClient(m.app)
    body = client.post("/api/transcode/preflight",
                       json={"upload_id": "img-safe", "plan_id": pid}).json()
    assert body["requires_confirmation"] is False
    assert body["warnings"] == []


def test_transcode_blocks_unconfirmed_alpha_to_jpeg(api, monkeypatch, register_plan) -> None:
    _seed("img-block")
    pid = register_plan(_plan("jpg"), upload_id="img-block")
    monkeypatch.setattr(m, "_request_subject", lambda request: "")
    client = TestClient(m.app)
    resp = client.post("/api/transcode", json={"upload_id": "img-block", "plan_id": pid})
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["requires_confirmation"] is True
    assert body["warnings"][0]["code"] == "alpha_lossy"


def test_transcode_runs_after_confirmation(api, monkeypatch, register_plan) -> None:
    _seed("img-ok")
    pid = register_plan(_plan("jpg"), upload_id="img-ok")
    monkeypatch.setattr(m, "_request_subject", lambda request: "")
    _job_stub(monkeypatch)
    client = TestClient(m.app)
    resp = client.post("/api/transcode", json={
        "upload_id": "img-ok", "plan_id": pid, "confirm_warnings": True,
    })
    assert resp.status_code == 202, resp.text


def test_preflight_suggests_webp_for_webp_source(api, register_plan) -> None:
    _seed("img-webp", name="a.webp")
    pid = register_plan(_plan("jpg"), upload_id="img-webp")
    client = TestClient(m.app)
    body = client.post("/api/transcode/preflight",
                       json={"upload_id": "img-webp", "plan_id": pid}).json()
    assert body["requires_confirmation"] is True
    assert body["suggested_format"] == "webp"


def test_prefer_lossless_switches_plan_to_png(api, monkeypatch, register_plan) -> None:
    _seed("img-auto")
    pid = register_plan(_plan("jpg"), upload_id="img-auto")
    monkeypatch.setattr(m, "_request_subject", lambda request: "")
    captured: dict = {}

    def _fake_job(job_id, upload_id, filename, plan, media, fingerprint):
        captured["plan"] = plan
        m._TRANSCODE_SEM.release()

    monkeypatch.setattr(m, "_run_transcode_job", _fake_job)
    client = TestClient(m.app)
    resp = client.post("/api/transcode", json={
        "upload_id": "img-auto", "plan_id": pid, "prefer_lossless": True,
    })
    assert resp.status_code == 202, resp.text
    for _ in range(50):
        if captured:
            break
        import time as _t
        _t.sleep(0.02)
    fmts = [str((s.get("params") or {}).get("format") or "")
            for s in captured["plan"].get("pipeline") or []
            if str(s.get("tool", "")).endswith(".transcode")]
    assert "png" in fmts, fmts
    assert any("PNG" in w for w in captured["plan"].get("warnings") or [])


def test_preflight_alpha_to_avif_without_encoder(api, register_plan) -> None:
    """没有 avifenc 时 AVIF 会丢 alpha，必须确认。"""
    saved = m.settings.avifenc_path
    object.__setattr__(m.settings, "avifenc_path", "")
    try:
        _seed("img-avif")
        pid = register_plan(_plan("avif"), upload_id="img-avif")
        client = TestClient(m.app)
        body = client.post("/api/transcode/preflight",
                           json={"upload_id": "img-avif", "plan_id": pid}).json()
        assert body["requires_confirmation"] is True
        assert body["warnings"][0]["code"] == "alpha_lossy"
        assert "AVIF" in body["warnings"][0]["message"]
        assert body["suggested_format"] == "png"
    finally:
        object.__setattr__(m.settings, "avifenc_path", saved)


def test_preflight_alpha_to_avif_is_lossless_with_encoder(api, register_plan) -> None:
    from app import transcode_service as ts
    if not ts.avif_encoder_available():
        pytest.skip("没有 avifenc")
    _seed("img-avif2")
    pid = register_plan(_plan("avif"), upload_id="img-avif2")
    client = TestClient(m.app)
    body = client.post("/api/transcode/preflight",
                       json={"upload_id": "img-avif2", "plan_id": pid}).json()
    assert body["requires_confirmation"] is False
    assert body["warnings"] == []


def test_prefer_lossless_switches_avif_plan_to_png(api, monkeypatch, register_plan) -> None:
    from app import transcode_service as ts
    if ts.avif_encoder_available():
        pytest.skip("avifenc 可用时 alpha→AVIF 无损，不会触发确认")
    _seed("img-avif-auto")
    pid = register_plan(_plan("avif"), upload_id="img-avif-auto")
    monkeypatch.setattr(m, "_request_subject", lambda request: "")
    captured: dict = {}

    def _fake_job(job_id, upload_id, filename, plan, media, fingerprint):
        captured["plan"] = plan
        m._TRANSCODE_SEM.release()

    monkeypatch.setattr(m, "_run_transcode_job", _fake_job)
    client = TestClient(m.app)
    resp = client.post("/api/transcode", json={
        "upload_id": "img-avif-auto", "plan_id": pid, "prefer_lossless": True,
    })
    assert resp.status_code == 202, resp.text
    import time as _t
    for _ in range(50):
        if captured:
            break
        _t.sleep(0.02)
    fmts = [str((s.get("params") or {}).get("format") or "")
            for s in captured["plan"].get("pipeline") or []
            if str(s.get("tool", "")).endswith(".transcode")]
    assert "png" in fmts, fmts
