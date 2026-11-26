"""P1-b/c/d 回归：不可变产物键、会话落盘、上传全局预算。"""
from __future__ import annotations

import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import main as m
from app.config import settings


@pytest.fixture(autouse=True)
def _reset_upload_budget():
    m._upload_sessions.clear()
    with m._upload_budget_lock:
        m._upload_reserved_bytes = 0
    yield
    m._upload_sessions.clear()
    with m._upload_budget_lock:
        m._upload_reserved_bytes = 0


# ------------------------------------------------------------------ P1-b
def test_artifact_key_is_stable_for_same_params() -> None:
    params = {"width": 640, "fmt": "png"}
    a = m._artifact_key("u1", "resize", params, "a.png")
    b = m._artifact_key("u1", "resize", {"fmt": "png", "width": 640}, "a.png")
    assert a == b, "同素材同参数必须落同一个键（幂等）"


def test_artifact_key_never_overwrites_other_params() -> None:
    base = m._artifact_key("u1", "resize", {"width": 640}, "a.png")
    other = m._artifact_key("u1", "resize", {"width": 800}, "a.png")
    clip = m._artifact_key("u1", "clip", {"width": 640}, "a.png")
    assert base != other
    assert base != clip, "不同操作也不能互相覆盖"


def test_artifact_key_has_no_path_traversal() -> None:
    key = m._artifact_key("u1", "clip", {}, "../../etc/passwd")
    assert ".." not in key
    assert key.startswith("done/u1/clip-")


# ------------------------------------------------------------------ P1-c
def test_session_state_roundtrip(tmp_path: Path) -> None:
    original_dir = settings.upload_dir
    object.__setattr__(settings, "upload_dir", tmp_path)
    try:
        future = int(time.time()) + 3600
        m.active_sessions.clear()
        m.revoked_sessions.clear()
        m.used_login_tickets.clear()
        m.active_sessions["jti-live"] = (0.0, future)
        m.active_sessions["jti-dead"] = (0.0, int(time.time()) - 10)
        m.revoked_sessions["jti-revoked"] = time.time()
        m.used_login_tickets["ticket-1"] = 123.0

        m._save_session_state()
        assert m._session_state_path().exists()

        m.active_sessions.clear()
        m.revoked_sessions.clear()
        m.used_login_tickets.clear()
        m._load_session_state()

        assert "jti-live" in m.active_sessions, "重启后有效会话应恢复"
        assert "jti-dead" not in m.active_sessions, "已过期会话不应复活"
        assert "jti-revoked" in m.revoked_sessions, "已吊销记录必须保留"
        assert "ticket-1" in m.used_login_tickets, "一次性票据不能二次兑换"
    finally:
        object.__setattr__(settings, "upload_dir", original_dir)
        m.active_sessions.clear()
        m.revoked_sessions.clear()
        m.used_login_tickets.clear()


def test_corrupted_session_state_is_backed_up(tmp_path: Path) -> None:
    original_dir = settings.upload_dir
    object.__setattr__(settings, "upload_dir", tmp_path)
    try:
        path = m._session_state_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        m._load_session_state()  # 不应抛异常
        # 状态文件位于 upload_dir 的上一级（data/），备份也在同目录
        assert list(path.parent.glob("session-state.broken-*")), "损坏文件应被备份而不是硬吞"
    finally:
        object.__setattr__(settings, "upload_dir", original_dir)


def test_empty_auth_config_is_not_silently_open() -> None:
    saved = (settings.access_token, settings.download_secret, settings.allow_insecure_access)
    object.__setattr__(settings, "access_token", "")
    object.__setattr__(settings, "download_secret", "")
    object.__setattr__(settings, "allow_insecure_access", False)
    try:
        denial = m._access_failure(_FakeRequest())
        assert denial is not None and denial.status_code == 503
    finally:
        object.__setattr__(settings, "access_token", saved[0])
        object.__setattr__(settings, "download_secret", saved[1])
        object.__setattr__(settings, "allow_insecure_access", saved[2])


class _FakeRequest:
    headers: dict = {}


# ------------------------------------------------------------------ P1-d
def test_upload_global_budget_blocks_and_releases() -> None:
    original = settings.upload_total_max_mb
    object.__setattr__(settings, "upload_total_max_mb", 1)  # 1 MB 全局预算
    try:
        m._reserve_upload(700_000)
        with pytest.raises(HTTPException) as exc:
            m._reserve_upload(700_000)
        assert exc.value.status_code == 507

        m._release_upload_reservation({"reserved": 700_000})
        m._reserve_upload(700_000)  # 释放后应可再次预留
    finally:
        object.__setattr__(settings, "upload_total_max_mb", original)


def test_init_returns_507_when_global_budget_exceeded() -> None:
    original = settings.upload_total_max_mb
    object.__setattr__(settings, "upload_total_max_mb", 1)
    try:
        client = TestClient(m.app)
        resp = client.post("/api/uploads/init", json={
            "filename": "big.mp4", "size_bytes": 2 * 1024 * 1024,
            "content_type": "video/mp4",
        })
        assert resp.status_code == 507, resp.text
        assert not m._upload_sessions, "预算不足时不应留下空会话"
    finally:
        object.__setattr__(settings, "upload_total_max_mb", original)


def test_drop_session_releases_reservation() -> None:
    m._reserve_upload(500_000)
    m._upload_sessions["u1"] = {"reserved": 500_000}
    m._drop_upload_session("u1")
    with m._upload_budget_lock:
        assert m._upload_reserved_bytes == 0, "会话作废必须同步释放额度"


def test_chunk_put_concurrency_is_capped() -> None:
    client = TestClient(m.app)
    init = client.post("/api/uploads/init", json={
        "filename": "a.mp4", "size_bytes": 1024, "content_type": "video/mp4",
    })
    upload_id = init.json()["upload_id"]
    m._upload_sessions[upload_id]["inflight"] = 4
    resp = client.put(
        f"/api/uploads/{upload_id}/chunks/0",
        content=b"x" * 16,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert resp.status_code == 429, resp.text
    # 并发槽位释放后可以正常写入
    m._upload_sessions[upload_id]["inflight"] = 0
    resp = client.put(
        f"/api/uploads/{upload_id}/chunks/0",
        content=b"x" * 1024,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert resp.status_code == 200, resp.text
    assert m._upload_sessions[upload_id]["inflight"] == 0, "请求结束后必须归还并发槽位"


def test_uploaded_media_kind_passes_plan_validation(tmp_path, monkeypatch) -> None:
    """上传入库返回的 media 要直接能喂给 /api/plans。

    线上实测（129）：kind 被写成 "video"，MediaInfo 只接受
    upload/sample/local/image，导致计划接口 422。
    """
    from app.models import MediaInfo

    src = tmp_path / "sample.mp4"
    src.write_bytes(b"fake-video")
    session = {
        "filename": "sample.mp4", "content_type": "video/mp4",
        "size_bytes": src.stat().st_size, "is_image": False, "owner": "tester",
    }
    monkeypatch.setattr(m, "probe_metadata", lambda _p: {"duration_seconds": 2.0})
    monkeypatch.setattr(m, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(m, "sign_url_only", lambda *a, **k: "https://example.com/x")

    m._process_chunked_upload("uid-kind", session, src)

    media = session["media"]
    assert media["kind"] == "upload"
    MediaInfo.model_validate(media)  # 不应再抛 literal_error
