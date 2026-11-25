"""P1-a 归属与主体隔离回归（对应 S2-01 与「集体口令默认不直连」决策）。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import main as m
from app.config import settings
from app.security import issue_scoped_token


@pytest.fixture
def secure_mode():
    """打开鉴权：有集体口令 + 会话签名密钥，且默认不允许口令直连。"""
    saved = (settings.download_secret, settings.access_token, settings.allow_shared_access_token)
    object.__setattr__(settings, "download_secret", "unit-test-secret")
    object.__setattr__(settings, "access_token", "shared-secret")
    object.__setattr__(settings, "allow_shared_access_token", False)
    m.active_sessions.clear()
    m.revoked_sessions.clear()
    m.upload_records.clear()
    yield
    object.__setattr__(settings, "download_secret", saved[0])
    object.__setattr__(settings, "access_token", saved[1])
    object.__setattr__(settings, "allow_shared_access_token", saved[2])
    m.upload_records.clear()


class _Req:
    def __init__(self, token: str) -> None:
        self.headers = {"x-access-token": token}


def _session_token() -> str:
    return issue_scoped_token("session", settings.download_secret, 3600)


def test_subject_is_per_session(secure_mode) -> None:
    a, b = _session_token(), _session_token()
    assert m._request_subject(_Req(a)) != m._request_subject(_Req(b))
    assert m._request_subject(_Req(a)).startswith("sess:")


def test_shared_token_cannot_access_directly_by_default(secure_mode) -> None:
    client = TestClient(m.app)
    resp = client.get("/api/uploads/nope/content", headers={"x-access-token": "shared-secret"})
    assert resp.status_code == 401, resp.text


def test_shared_token_can_be_enabled_on_demand(secure_mode, monkeypatch) -> None:
    object.__setattr__(settings, "allow_shared_access_token", True)
    monkeypatch.setattr(m, "sign_url_only", lambda *a, **k: "https://example.com/x")
    m._remember(m.upload_records, "mine", {"obs_key": "input/mine/a.mp4", "owner": ""})
    client = TestClient(m.app)
    resp = client.get("/api/uploads/mine/content", headers={"x-access-token": "shared-secret"})
    # 旧行为恢复：口令即身份；owner 为空的老记录不额外拒绝
    assert resp.status_code == 200, resp.text


def test_session_exchange_with_shared_secret(secure_mode) -> None:
    client = TestClient(m.app)
    bad = client.post("/api/session", json={"access_token": "wrong"})
    assert bad.status_code == 401

    good = client.post("/api/session", json={"access_token": "shared-secret"})
    assert good.status_code == 200, good.text
    token = good.json()["token"]
    assert token != "shared-secret", "必须换成独立 token，而不是把口令原样返回"

    # 换到的独立 token 可以通过鉴权（素材不存在是 404，而不是 401）
    resp = client.get("/api/uploads/nope/content", headers={"x-access-token": token})
    assert resp.status_code == 404, resp.text


def test_cross_subject_upload_record_is_hidden(secure_mode, monkeypatch) -> None:
    token_a, token_b = _session_token(), _session_token()
    owner_a = m._request_subject(_Req(token_a))
    owner_b = m._request_subject(_Req(token_b))
    m._remember(m.upload_records, "a-asset", {"obs_key": "input/a-asset/a.mp4", "owner": owner_a})
    m._remember(m.upload_records, "b-asset", {"obs_key": "input/b-asset/b.mp4", "owner": owner_b})
    monkeypatch.setattr(m, "sign_url_only", lambda *a, **k: "https://example.com/x")

    client = TestClient(m.app)
    # A 读 B 的素材 → 404（不泄露存在性）
    resp = client.get("/api/uploads/b-asset/content", headers={"x-access-token": token_a})
    assert resp.status_code == 404
    # B 读自己的 → 正常
    resp = client.get("/api/uploads/b-asset/content", headers={"x-access-token": token_b})
    assert resp.status_code == 200, resp.text


def test_media_endpoint_requires_owned_record(secure_mode) -> None:
    token_a, token_b = _session_token(), _session_token()
    owner_b = m._request_subject(_Req(token_b))
    m._remember(m.upload_records, "b-asset", {"obs_key": "input/b-asset/b.mp4", "owner": owner_b})
    client = TestClient(m.app)

    body = {"upload_id": "b-asset", "filename": "b.mp4", "width": 640}
    # 别人的素材：404，且不会走到 OBS 下载
    resp = client.post("/api/image/resize", json=body, headers={"x-access-token": token_a})
    assert resp.status_code == 404, resp.text
    # 不存在的素材：配置了鉴权时同样 404，不再凭 ID 直接访问 OBS
    resp = client.post(
        "/api/image/resize",
        json={"upload_id": "ghost", "filename": "g.mp4", "width": 640},
        headers={"x-access-token": token_a},
    )
    assert resp.status_code == 404, resp.text


def test_transcode_job_and_result_are_owner_scoped(secure_mode) -> None:
    from time import monotonic

    token_a, token_b = _session_token(), _session_token()
    owner_b = m._request_subject(_Req(token_b))
    m._transcode_jobs["job-b"] = (monotonic(), {"status": "running", "owner": owner_b})
    m._remember(m.transcode_results, "res-b", {"owner": owner_b, "download_url": "https://x"})

    client = TestClient(m.app)
    assert client.get("/api/transcode/job-b/status",
                      headers={"x-access-token": token_a}).status_code == 404
    assert client.get("/api/transcode/job-b/status",
                      headers={"x-access-token": token_b}).status_code == 200
    assert client.get("/api/results/res-b/download",
                      headers={"x-access-token": token_a}).status_code == 404
    assert client.get("/api/results/res-b/download",
                      headers={"x-access-token": token_b}).status_code == 200
    m._transcode_jobs.pop("job-b", None)


def test_legacy_record_without_owner_still_works(secure_mode, monkeypatch) -> None:
    token = _session_token()
    m._remember(m.upload_records, "legacy", {"obs_key": "input/legacy/a.mp4"})
    monkeypatch.setattr(m, "sign_url_only", lambda *a, **k: "https://example.com/x")
    client = TestClient(m.app)
    resp = client.get("/api/uploads/legacy/content", headers={"x-access-token": token})
    assert resp.status_code == 200, resp.text


def test_shared_token_still_works_when_no_session_secret(secure_mode, monkeypatch) -> None:
    """没配 DOWNLOAD_SECRET 时无法兑换独立 token，口令直连必须仍可用。"""
    object.__setattr__(settings, "download_secret", "")
    m._remember(m.upload_records, "mine", {"obs_key": "input/mine/a.mp4", "owner": ""})
    monkeypatch.setattr(m, "sign_url_only", lambda *a, **k: "https://example.com/x")
    client = TestClient(m.app)
    resp = client.get("/api/uploads/mine/content", headers={"x-access-token": "shared-secret"})
    assert resp.status_code == 200, resp.text
