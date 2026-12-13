"""拆分式部署（129 出计划 + 沙箱跑转码）的转发链路。

两条方向都要钉住：

* **129 → 沙箱**：`POST /api/internal/jobs`，签名（与回调同密钥但带 purpose 前缀）、
  时间窗、nonce 去重、参数形状校验、同一 job_id 不重复起线程。
* **129 侧生命周期**：转发成功后本地不再起 FFmpeg；终态由回调收尾（还并发名额、
  结算幂等指纹、结果归属以 129 记录为准）；沙箱迟迟不回报要判失败而不是永远 running。

按 AGENTS.md 的门禁纪律：行为一律走真实调用（TestClient + 真实签名），
不做源码字符串断言。
"""
from __future__ import annotations

import json
import logging
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.config import settings
from app.main import app

SECRET = "test-dispatch-secret"
SANDBOX_URL = "https://sandbox.invalid"
CALLBACK_URL = "https://front.invalid"

INSPECT_ONLY = [{"tool": "video.inspect", "params": {}}]

client = TestClient(app)


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    main._transcode_inflight.clear()
    main._transcode_done.clear()
    main._transcode_jobs.clear()
    main.upload_records.clear()
    main.transcode_results.clear()
    main._dispatch_nonces.clear()
    main._callback_nonces.clear()
    monkeypatch.setattr(main, "_TRANSCODE_SEM", threading.BoundedSemaphore(2))
    monkeypatch.setattr(main, "_require_access", lambda request: None)
    yield
    main._transcode_inflight.clear()
    main._transcode_done.clear()
    main._transcode_jobs.clear()
    main.upload_records.clear()
    main.transcode_results.clear()
    main._dispatch_nonces.clear()
    main._callback_nonces.clear()


@pytest.fixture()
def secrets_set():
    """settings 是 frozen dataclass，只能 object.__setattr__，用完还原。"""
    before = (
        settings.callback_secret,
        settings.transcode_sandbox_url,
        settings.transcode_callback_url,
    )
    object.__setattr__(settings, "callback_secret", SECRET)
    object.__setattr__(settings, "transcode_sandbox_url", SANDBOX_URL)
    object.__setattr__(settings, "transcode_callback_url", "")
    yield
    object.__setattr__(settings, "callback_secret", before[0])
    object.__setattr__(settings, "transcode_sandbox_url", before[1])
    object.__setattr__(settings, "transcode_callback_url", before[2])


def _signed_dispatch(payload: dict, *, ts: str | None = None, nonce: str = "d-nonce-1"):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ts = ts or str(int(time.time()))
    signature = main._dispatch_signature(str(payload.get("job_id") or ""), ts, nonce, body)
    return {
        "content": body,
        "headers": {
            "Content-Type": "application/json",
            "X-Bukaopu-Timestamp": ts,
            "X-Bukaopu-Nonce": nonce,
            "X-Bukaopu-Signature": signature,
        },
    }


def _signed_callback(job_id: str, payload: dict, *, nonce: str | None = None):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ts = str(int(time.time()))
    # nonce 跨用例不通用：回调端点按 nonce 去重，复用会被当成重放直接吞掉。
    nonce = nonce or f"c-{job_id}"
    signature = main._callback_signature(job_id, ts, nonce, body)
    return {
        "content": body,
        "headers": {
            "Content-Type": "application/json",
            "X-Bukaopu-Timestamp": ts,
            "X-Bukaopu-Nonce": nonce,
            "X-Bukaopu-Signature": signature,
        },
    }


def _dispatch_payload(job_id: str = "job-dispatch-1", **overrides) -> dict:
    payload = {
        "job_id": job_id,
        "upload_id": "up-dispatch-1",
        "filename": "demo.mp4",
        "plan": {"title": "转发", "pipeline": INSPECT_ONLY},
        "media": {"duration_seconds": 5.0, "width": 1280, "height": 720, "size_mb": 1.5},
    }
    payload.update(overrides)
    return payload


def _wait_terminal(job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        entry = main._transcode_jobs.get(job_id)
        if entry is not None and entry[1].get("status") in ("succeeded", "failed"):
            return entry[1]
        time.sleep(0.02)
    raise AssertionError(f"任务 {job_id} 在 {timeout}s 内没有进入终态")


def _seed_upload(upload_id: str) -> dict:
    main._remember(
        main.upload_records,
        upload_id,
        {
            "filename": "demo.mp4",
            "duration_seconds": 5.0,
            "width": 1280,
            "height": 720,
            "size_mb": 1.5,
            "obs_key": f"input/{upload_id}/demo.mp4",
        },
    )
    return {
        "upload_id": upload_id,
        "filename": "demo.mp4",
        "plan_id": "",
        "media": {
            "duration_seconds": 5.0,
            "width": 1280,
            "height": 720,
            "size_mb": 1.5,
            "filename": "demo.mp4",
        },
    }


class _FakeResponse:
    def __init__(self, status_code: int, text: str = "") -> None:
        self.status_code = status_code
        self.text = text


# ---------------------------------------------------------------------------
# 沙箱侧：接收转发
# ---------------------------------------------------------------------------


def test_dispatch_404_when_secret_not_configured() -> None:
    """未配置 CALLBACK_SECRET 时端点不暴露。"""
    object.__setattr__(settings, "callback_secret", "")
    try:
        resp = client.post("/api/internal/jobs", **_signed_dispatch(_dispatch_payload()))
    finally:
        object.__setattr__(settings, "callback_secret", SECRET)
    assert resp.status_code == 404, resp.text


def test_dispatch_rejects_bad_signature(secrets_set) -> None:
    req = _signed_dispatch(_dispatch_payload())
    req["headers"]["X-Bukaopu-Signature"] = "0" * 64
    resp = client.post("/api/internal/jobs", **req)
    assert resp.status_code == 401, resp.text
    assert main._transcode_jobs == {}


def test_dispatch_rejects_stale_timestamp(secrets_set) -> None:
    old_ts = str(int(time.time()) - 1000)
    resp = client.post(
        "/api/internal/jobs", **_signed_dispatch(_dispatch_payload(), ts=old_ts)
    )
    assert resp.status_code == 401, resp.text


def test_dispatch_rejects_callback_signature_replay(secrets_set) -> None:
    """回调签名不能拿来派活：方向相反，后果更大，必须域分离。"""
    payload = _dispatch_payload()
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ts = str(int(time.time()))
    signature = main._callback_signature(payload["job_id"], ts, "cross-1", body)
    resp = client.post(
        "/api/internal/jobs",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Bukaopu-Timestamp": ts,
            "X-Bukaopu-Nonce": "cross-1",
            "X-Bukaopu-Signature": signature,
        },
    )
    assert resp.status_code == 401, resp.text


def test_dispatch_rejects_unauthorized_tool(secrets_set) -> None:
    """纵深防御：密钥泄露也不能让沙箱跑白名单之外的工具。"""
    payload = _dispatch_payload()
    payload["plan"] = {"title": "坏", "pipeline": [{"tool": "evil.exec", "params": {}}]}
    resp = client.post("/api/internal/jobs", **_signed_dispatch(payload))
    assert resp.status_code == 400, resp.text
    assert main._transcode_jobs == {}


def test_dispatch_rejects_path_traversal_filename(secrets_set) -> None:
    payload = _dispatch_payload(filename="../../etc/passwd")
    resp = client.post("/api/internal/jobs", **_signed_dispatch(payload))
    assert resp.status_code == 400, resp.text
    assert main._transcode_jobs == {}


def test_dispatch_runs_job_locally_and_pushes_terminal_callback(
    secrets_set, monkeypatch
) -> None:
    """沙箱拿到整份计划后本地跑，跑完把终态推回 129。"""
    seen: dict = {}
    pushed: list[tuple[str, str, bool]] = []

    def fake_transcode(upload_id, filename, plan, media, progress_cb=None):
        seen["upload_id"] = upload_id
        seen["filename"] = filename
        seen["plan"] = plan
        seen["media"] = media
        if progress_cb:
            progress_cb(50, "编码中")
        return {
            "status": "succeeded",
            "artifacts": [],
            "output_filename": "out.mp4",
            "download_url": "",
        }

    monkeypatch.setattr(main, "transcode", fake_transcode)
    monkeypatch.setattr(
        main,
        "_notify_transcode_callback",
        lambda job_id, state, **kw: pushed.append(
            (job_id, str(state.get("status")), bool(kw.get("terminal", True)))
        ),
    )

    payload = _dispatch_payload()
    resp = client.post("/api/internal/jobs", **_signed_dispatch(payload))
    assert resp.status_code == 202, resp.text

    state = _wait_terminal(payload["job_id"])
    assert state["status"] == "succeeded", state
    # 沙箱确实按转发的计划跑，而不是本地另算一份
    assert seen["upload_id"] == "up-dispatch-1"
    assert seen["filename"] == "demo.mp4"
    assert seen["plan"]["pipeline"] == INSPECT_ONLY
    assert seen["media"]["upload_id"] == "up-dispatch-1"
    # 终态被推回 129（沙箱不持有会话，owner 由 129 记账）
    assert pushed, pushed
    assert pushed[-1][0] == payload["job_id"]
    assert pushed[-1][1] == "succeeded"
    assert pushed[-1][2] is True
    # 并发名额还回来了
    assert main._TRANSCODE_SEM.acquire(blocking=False)
    main._TRANSCODE_SEM.release()


def test_dispatch_same_job_id_does_not_start_second_run(secrets_set, monkeypatch) -> None:
    """129 网络抖动重发同一 job_id：只跑一次。"""
    runs: list[str] = []

    def fake_transcode(upload_id, filename, plan, media, progress_cb=None):
        runs.append(upload_id)
        return {"status": "succeeded", "artifacts": [], "output_filename": "out.mp4"}

    monkeypatch.setattr(main, "transcode", fake_transcode)
    monkeypatch.setattr(main, "_notify_transcode_callback", lambda *a, **k: None)

    payload = _dispatch_payload("job-dedupe-1")
    first = client.post("/api/internal/jobs", **_signed_dispatch(payload, nonce="n-a"))
    assert first.status_code == 202, first.text
    _wait_terminal(payload["job_id"])

    second = client.post("/api/internal/jobs", **_signed_dispatch(payload, nonce="n-b"))
    assert second.status_code == 202, second.text
    assert second.json().get("deduplicated") is True
    assert runs == ["up-dispatch-1"], runs


def test_dispatch_replay_with_same_nonce_is_deduplicated(secrets_set, monkeypatch) -> None:
    """防重放必须独立成立：换一个 job_id 复用 nonce 也不能起线程。

    （只测"同一 job_id + 同一 nonce"会被 job_id 去重掩护 —— 两个判定互相顶包，
    删掉任何一个测试都还是绿的。）
    """
    runs: list[str] = []

    def fake_transcode(upload_id, *args, **kwargs):
        runs.append(upload_id)
        return {"status": "succeeded", "artifacts": []}

    monkeypatch.setattr(main, "transcode", fake_transcode)
    monkeypatch.setattr(main, "_notify_transcode_callback", lambda *a, **k: None)

    first = _dispatch_payload("job-replay-a")
    assert client.post("/api/internal/jobs", **_signed_dispatch(first, nonce="replay-x")).status_code == 202
    _wait_terminal("job-replay-a")

    second = _dispatch_payload("job-replay-b", upload_id="up-dispatch-2")
    again = client.post("/api/internal/jobs", **_signed_dispatch(second, nonce="replay-x"))
    assert again.status_code == 202, again.text
    assert again.json().get("deduplicated") is True
    assert "job-replay-b" not in main._transcode_jobs
    assert runs == ["up-dispatch-1"], runs


def test_dispatch_rejects_when_sandbox_slots_full(secrets_set, monkeypatch) -> None:
    monkeypatch.setattr(main, "_TRANSCODE_SEM", threading.BoundedSemaphore(1))
    main._TRANSCODE_SEM.acquire()
    try:
        resp = client.post("/api/internal/jobs", **_signed_dispatch(_dispatch_payload()))
    finally:
        main._TRANSCODE_SEM.release()
    assert resp.status_code == 429, resp.text
    assert main._transcode_jobs == {}
    assert main._transcode_inflight == {}


def test_progress_push_is_throttled(secrets_set, monkeypatch) -> None:
    """逐帧导出每秒几十次回调，不节流会把回调通道打满。"""
    object.__setattr__(settings, "transcode_callback_url", CALLBACK_URL)
    pushed: list[bool] = []
    monkeypatch.setattr(
        main,
        "_notify_transcode_callback",
        lambda job_id, state, **kw: pushed.append(bool(kw.get("terminal", True))),
    )
    state = {"status": "running", "progress": 1, "stage": "准备中"}
    main._maybe_push_progress("job-x", state)
    main._maybe_push_progress("job-x", state)
    assert pushed == [False], pushed


# ---------------------------------------------------------------------------
# 129 侧：转发与生命周期
# ---------------------------------------------------------------------------


def _post_transcode(register_plan, upload_id: str = "up-front-1"):
    payload = _seed_upload(upload_id)
    payload["plan_id"] = register_plan(
        {"title": "转发", "pipeline": INSPECT_ONLY}, upload_id=upload_id
    )
    return client.post("/api/transcode", json=payload)


def test_front_forwards_plan_and_does_not_run_ffmpeg(
    secrets_set, monkeypatch, register_plan
) -> None:
    posted: dict = {}

    def fake_post(url, content=None, headers=None, timeout=None):
        posted["url"] = url
        posted["body"] = json.loads(content)
        posted["headers"] = headers
        posted["timeout"] = timeout
        return _FakeResponse(202)

    def boom(*args, **kwargs):
        raise AssertionError("转发模式下 129 不应本地转码")

    monkeypatch.setattr(main.httpx, "post", fake_post)
    monkeypatch.setattr(main, "transcode", boom)

    resp = _post_transcode(register_plan)
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]

    assert posted["url"] == f"{SANDBOX_URL}/api/internal/jobs"
    assert posted["body"]["upload_id"] == "up-front-1"
    assert posted["body"]["filename"] == "demo.mp4"
    # 整份计划必须发过去：plan_id 只存在 129，沙箱自己算不出来
    assert posted["body"]["plan"]["pipeline"], posted["body"]
    assert posted["headers"]["X-Bukaopu-Signature"]

    state = main._transcode_jobs[job_id][1]
    assert state["_dispatched"] is True
    assert state["status"] == "running"
    assert state["_sem_held"] is True


def test_front_rolls_back_when_sandbox_unreachable(
    secrets_set, monkeypatch, register_plan
) -> None:
    def fake_post(*args, **kwargs):
        raise httpx.ConnectError("沙箱连不上")

    monkeypatch.setattr(main.httpx, "post", fake_post)
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(main, "_TRANSCODE_SEM", sem)

    resp = _post_transcode(register_plan)
    assert resp.status_code == 502, resp.text
    # 任务、幂等记录、并发名额都要回滚，否则同一份计划再也提交不上去
    assert main._transcode_jobs == {}
    assert main._transcode_inflight == {}
    assert sem.acquire(blocking=False), "转发失败后名额没还回来"
    sem.release()


def test_front_maps_sandbox_busy_to_429(secrets_set, monkeypatch, register_plan) -> None:
    monkeypatch.setattr(main.httpx, "post", lambda *a, **k: _FakeResponse(429))
    resp = _post_transcode(register_plan)
    assert resp.status_code == 429, resp.text
    assert int(resp.headers["Retry-After"]) >= 1
    assert main._transcode_jobs == {}
    assert main._transcode_inflight == {}


def test_callback_finalizes_dispatched_job(secrets_set, monkeypatch, register_plan) -> None:
    """终态回调要替转发任务收尾：还名额、结算指纹、结果归属以 129 为准。"""
    monkeypatch.setattr(main.httpx, "post", lambda *a, **k: _FakeResponse(202))
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(main, "_TRANSCODE_SEM", sem)

    resp = _post_transcode(register_plan)
    assert resp.status_code == 202, resp.text
    job_id = resp.json()["job_id"]
    state = main._transcode_jobs[job_id][1]
    fingerprint = state["_fingerprint"]
    owner = state["owner"]
    assert fingerprint in main._transcode_inflight

    result = {
        "result_id": "res-dispatch-1",
        "output_filename": "out.mp4",
        "owner": "attacker-supplied-owner",
    }
    cb = client.post(
        f"/api/internal/jobs/{job_id}/callback",
        **_signed_callback(job_id, {"status": "succeeded", "progress": 100, "result": result}),
    )
    assert cb.status_code == 200, cb.text

    assert state["status"] == "succeeded"
    # 回调里带的 owner 一律不信
    assert state["result"]["owner"] == owner
    assert main._recall(main.transcode_results, "res-dispatch-1") is not None
    # 指纹已结算：同一份计划可以再次提交
    assert fingerprint not in main._transcode_inflight
    assert fingerprint in main._transcode_done
    # 名额还回来了
    assert sem.acquire(blocking=False), "终态回调后名额没还回来"
    sem.release()


def test_dispatched_job_survives_without_local_thread(secrets_set) -> None:
    """转发任务没有本地线程，存活判定必须走沙箱期限而不是线程信号。"""
    entry = (
        main.monotonic(),
        {
            "status": "running",
            "_dispatched": True,
            "_dispatch_deadline": main.monotonic() + 600,
        },
    )
    assert main._job_is_alive(entry) is True

    expired = (
        main.monotonic(),
        {
            "status": "running",
            "_dispatched": True,
            "_dispatch_deadline": main.monotonic() - 1,
        },
    )
    assert main._job_is_alive(expired) is False


def test_dispatched_job_without_callback_is_failed_and_released(secrets_set, monkeypatch) -> None:
    """沙箱迟迟不回报 → 判失败并还名额，不能永远停在 running。"""
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(main, "_TRANSCODE_SEM", sem)
    sem.acquire()  # 模拟转发时占掉的那个名额
    job_id = "job-expire-1"
    main._transcode_jobs[job_id] = (
        main.monotonic(),
        {
            "status": "running",
            "progress": 10,
            "stage": "已转发到转码机",
            "owner": "anonymous",
            "_dispatched": True,
            "_fingerprint": "fp-expire-1",
            "_sem_held": True,
            "_dispatch_deadline": main.monotonic() - 1,
        },
    )
    main._transcode_inflight["fp-expire-1"] = job_id

    main._sweep_transcode_jobs()

    state = main._transcode_jobs[job_id][1]
    assert state["status"] == "failed", state
    assert "没有回报" in state["error"]
    assert main._transcode_inflight == {}
    assert sem.acquire(blocking=False), "超期判失败后名额没还回来"
    sem.release()


def test_progress_callback_updates_dispatched_job(secrets_set) -> None:
    """转发模式下 129 看不到本地线程，进度只能靠沙箱回推。"""
    job_id = "job-progress-1"
    main._transcode_jobs[job_id] = (
        main.monotonic(),
        {
            "status": "running",
            "progress": 1,
            "stage": "已转发到转码机",
            "owner": "anonymous",
            "_dispatched": True,
            "_sem_held": True,
            "_dispatch_deadline": main.monotonic() + 600,
        },
    )
    resp = client.post(
        f"/api/internal/jobs/{job_id}/callback",
        **_signed_callback(job_id, {"status": "running", "progress": 42, "stage": "编码中"}),
    )
    assert resp.status_code == 200, resp.text
    state = main._transcode_jobs[job_id][1]
    assert state["status"] == "running"
    assert state["progress"] == 42
    assert state["stage"] == "编码中"
    # 进度回推不能触发收尾（名额还在占着）
    assert state["_sem_held"] is True


# ---------------------------------------------------------------------------
# 129 侧：终态回调必须留痕
# ---------------------------------------------------------------------------


def _seed_dispatched_job(job_id: str) -> dict:
    state = {
        "status": "running",
        "progress": 0,
        "stage": "已转发到转码机",
        "owner": "anonymous",
        "_dispatched": True,
    }
    main._transcode_jobs[job_id] = (main.monotonic(), state)
    return state


def test_terminal_callback_logs_failure_with_status_and_error(secrets_set, caplog) -> None:
    """转发模式下 129 不跑 FFmpeg，失败证据只有这条回调 —— 必须记下 status 与 error。"""
    job_id = "job-log-failed-1"
    _seed_dispatched_job(job_id)
    error = "ffmpeg 返回 -22: Nothing was written"
    with caplog.at_level(logging.DEBUG, logger="app.main"):
        resp = client.post(
            f"/api/internal/jobs/{job_id}/callback",
            **_signed_callback(job_id, {"status": "failed", "error": error}),
        )
    assert resp.status_code == 200, resp.text
    hits = [
        r for r in caplog.records
        if r.levelno == logging.WARNING and job_id in r.getMessage()
    ]
    assert hits, [r.getMessage() for r in caplog.records]
    message = hits[0].getMessage()
    assert "status=failed" in message, message
    assert error in message, message


def test_terminal_callback_logs_success_with_result_id(secrets_set, caplog) -> None:
    job_id = "job-log-ok-1"
    _seed_dispatched_job(job_id)
    with caplog.at_level(logging.DEBUG, logger="app.main"):
        resp = client.post(
            f"/api/internal/jobs/{job_id}/callback",
            **_signed_callback(
                job_id, {"status": "succeeded", "result": {"result_id": "res-log-1"}}
            ),
        )
    assert resp.status_code == 200, resp.text
    hits = [
        r for r in caplog.records
        if r.levelno == logging.INFO and job_id in r.getMessage()
    ]
    assert hits, [r.getMessage() for r in caplog.records]
    message = hits[0].getMessage()
    assert "status=succeeded" in message, message
    assert "res-log-1" in message, message


def test_non_terminal_callback_does_not_log_terminal(secrets_set, caplog) -> None:
    """进度回推不是终态：每条回调都记一条"终态回调"的话日志就失去意义。"""
    job_id = "job-log-progress-1"
    _seed_dispatched_job(job_id)
    with caplog.at_level(logging.DEBUG, logger="app.main"):
        resp = client.post(
            f"/api/internal/jobs/{job_id}/callback",
            **_signed_callback(job_id, {"status": "running", "progress": 40, "stage": "编码中"}),
        )
    assert resp.status_code == 200, resp.text
    terminal = [
        r for r in caplog.records
        if job_id in r.getMessage() and "终态回调" in r.getMessage()
    ]
    assert not terminal, [r.getMessage() for r in caplog.records]
