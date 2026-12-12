"""沙箱→129 转码回调端点的安全回归测试。

回调是 129 上唯一接收外部状态推进的入口，必须验证：
签名、时间窗、nonce 防重放、终态单向推进、归属不随从回调。
"""
from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from app import main as m
from app.config import settings
from app.main import app

SECRET = "test-callback-secret"


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture()
def with_secret(monkeypatch: pytest.MonkeyPatch):
    object.__setattr__(settings, "callback_secret", SECRET)
    yield
    object.__setattr__(settings, "callback_secret", "")


@pytest.fixture()
def pending_job():
    """登记一条 queued 任务，供回调推进。"""
    job_id = "jobtest123456"
    m._transcode_jobs[job_id] = (
        m.monotonic(),
        {"status": "running", "progress": 10, "stage": "转码中", "owner": "sess:abc"},
    )
    yield job_id
    m._transcode_jobs.pop(job_id, None)


def _signed_request(job_id: str, payload: dict, *, ts: str | None = None, nonce: str = "n1"):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ts = ts or str(int(time.time()))
    sig = m._callback_signature(job_id, ts, nonce, body)
    return {
        "content": body,
        "headers": {
            "Content-Type": "application/json",
            "X-Bukaopu-Timestamp": ts,
            "X-Bukaopu-Nonce": nonce,
            "X-Bukaopu-Signature": sig,
        },
    }


def test_callback_404_when_secret_not_configured(client: TestClient, pending_job: str) -> None:
    """未配置 CALLBACK_SECRET 时不暴露端点。"""
    object.__setattr__(settings, "callback_secret", "")
    req = _signed_request(pending_job, {"status": "succeeded"})
    resp = client.post(f"/api/internal/jobs/{pending_job}/callback", **req)
    assert resp.status_code == 404, resp.text


def test_callback_rejects_bad_signature(client: TestClient, with_secret, pending_job: str) -> None:
    req = _signed_request(pending_job, {"status": "succeeded"})
    req["headers"]["X-Bukaopu-Signature"] = "0" * 64
    resp = client.post(f"/api/internal/jobs/{pending_job}/callback", **req)
    assert resp.status_code == 401, resp.text


def test_callback_rejects_stale_timestamp(client: TestClient, with_secret, pending_job: str) -> None:
    old_ts = str(int(time.time()) - 1000)
    req = _signed_request(pending_job, {"status": "succeeded"}, ts=old_ts)
    resp = client.post(f"/api/internal/jobs/{pending_job}/callback", **req)
    assert resp.status_code == 401, resp.text


def test_callback_rejects_unknown_job(client: TestClient, with_secret) -> None:
    req = _signed_request("no-such-job", {"status": "succeeded"})
    resp = client.post("/api/internal/jobs/no-such-job/callback", **req)
    assert resp.status_code == 404, resp.text


def test_callback_advances_to_succeeded(client: TestClient, with_secret, pending_job: str) -> None:
    req = _signed_request(pending_job, {
        "status": "succeeded", "progress": 100, "result": {"output_filename": "out.mp4"},
    }, nonce="good-1")
    resp = client.post(f"/api/internal/jobs/{pending_job}/callback", **req)
    assert resp.status_code == 200, resp.text
    state = m._transcode_jobs[pending_job][1]
    assert state["status"] == "succeeded", state
    assert state["progress"] == 100
    assert state["result"]["output_filename"] == "out.mp4"
    # 归属不被回调改写
    assert state["owner"] == "sess:abc", state


def test_callback_nonce_replay_is_deduplicated(client: TestClient, with_secret, pending_job: str) -> None:
    req = _signed_request(pending_job, {"status": "succeeded"}, nonce="replay-1")
    first = client.post(f"/api/internal/jobs/{pending_job}/callback", **req)
    assert first.status_code == 200
    # 同一 nonce 重放：不重复处理（幂等），但不报错
    second = client.post(f"/api/internal/jobs/{pending_job}/callback", **req)
    assert second.status_code == 200
    assert second.json().get("deduplicated") is True or second.json().get("already_terminal") is True


def test_callback_does_not_overwrite_terminal_state(client: TestClient, with_secret, pending_job: str) -> None:
    m._transcode_jobs[pending_job][1]["status"] = "failed"
    m._transcode_jobs[pending_job][1]["error"] = "原始失败原因"
    req = _signed_request(pending_job, {"status": "succeeded"}, nonce="term-1")
    resp = client.post(f"/api/internal/jobs/{pending_job}/callback", **req)
    assert resp.status_code == 200
    assert resp.json().get("already_terminal") is True
    # 终态不被覆盖
    assert m._transcode_jobs[pending_job][1]["status"] == "failed"
    assert m._transcode_jobs[pending_job][1]["error"] == "原始失败原因"


def test_callback_applies_progress_without_touching_status(
    client: TestClient, with_secret, pending_job: str
) -> None:
    """转发模式下 129 没有本地线程，进度只能靠沙箱回推。"""
    req = _signed_request(
        pending_job, {"status": "running", "progress": 50, "stage": "编码中"}, nonce="run-1"
    )
    resp = client.post(f"/api/internal/jobs/{pending_job}/callback", **req)
    assert resp.status_code == 200
    assert resp.json().get("progress") is True
    state = m._transcode_jobs[pending_job][1]
    assert state["status"] == "running", state
    assert state["progress"] == 50
    assert state["stage"] == "编码中"


def test_callback_ignores_unknown_status(client: TestClient, with_secret, pending_job: str) -> None:
    req = _signed_request(pending_job, {"status": "queued", "progress": 50}, nonce="queued-1")
    resp = client.post(f"/api/internal/jobs/{pending_job}/callback", **req)
    assert resp.status_code == 200
    assert resp.json().get("ignored") == "非终态"
    assert m._transcode_jobs[pending_job][1]["status"] == "running"
    assert m._transcode_jobs[pending_job][1]["progress"] == 10
