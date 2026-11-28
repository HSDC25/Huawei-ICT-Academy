"""并发重复提交幂等：同一 upload_id + 同一计划只跑一次，不同计划互不覆盖。"""
from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import transcode_service as ts
from app.main import app
from app.planner import plan_fingerprint

client = TestClient(app)
DEMO = Path(__file__).resolve().parent.parent / "static" / "demo.mp4"


@pytest.fixture(autouse=True)
def reset_idem_state():
    """幂等状态与存储均为进程级，测试之间必须清空。"""
    main._transcode_inflight.clear()
    main._transcode_done.clear()
    main._transcode_jobs.clear()
    main.upload_records.clear()
    main.transcode_results.clear()
    # 同一 TestClient 共用 "testclient" 这个客户端键，清空滑动窗口避免用例间互相 429
    main.planner_limiter._hits.clear()
    yield
    main._transcode_inflight.clear()
    main._transcode_done.clear()
    main._transcode_jobs.clear()
    main.upload_records.clear()
    main.transcode_results.clear()
    main.planner_limiter._hits.clear()


@pytest.fixture
def api(monkeypatch):
    """跳过访问令牌（本文件只验证幂等语义）。"""
    monkeypatch.setattr(main, "_require_access", lambda request: None)


def _seed_record(upload_id: str) -> None:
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


def _payload(upload_id: str, plan_id: str) -> dict:
    return {
        "upload_id": upload_id,
        "filename": "demo.mp4",
        "plan_id": plan_id,
        "media": {
            "duration_seconds": 5.0,
            "width": 1280,
            "height": 720,
            "size_mb": 1.5,
            "filename": "demo.mp4",
        },
    }


def _wait_status(job_id: str, timeout: float = 15.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/transcode/{job_id}/status").json()
        if body["status"] in ("succeeded", "failed"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"任务 {job_id} 在 {timeout}s 内未结束")


INSPECT_ONLY = [{"tool": "video.inspect", "params": {}}]
# normalize_plan 会用兜底计划补齐缺失步骤，所以"不同计划"必须体现在参数上
DIFFERENT_PLAN = [
    {"tool": "video.inspect", "params": {}},
    {"tool": "local.transcode", "params": {"max_size_mb": 20}},
]


def test_fingerprint_is_order_insensitive_and_upload_scoped() -> None:
    assert plan_fingerprint("u1", {"a": 1, "b": 2}) == plan_fingerprint(
        "u1", {"b": 2, "a": 1}
    )
    assert plan_fingerprint("u1", {"a": 1}) != plan_fingerprint("u2", {"a": 1})
    assert plan_fingerprint("u1", {"a": 1}) != plan_fingerprint("u1", {"a": 2})


def test_concurrent_duplicate_submission_runs_only_once(monkeypatch, api, register_plan) -> None:
    calls: list[str] = []
    gate = threading.Event()
    started = threading.Event()

    def fake_transcode(upload_id, filename, plan, media, progress_cb=None):
        calls.append(upload_id)
        started.set()
        assert gate.wait(10), "测试闸门未放行"
        return {
            "status": "succeeded",
            "download_url": "http://obs/mock/out.mp4",
            "output_filename": "out.mp4",
            "artifacts": [],
            "warnings": [],
        }

    monkeypatch.setattr(main, "transcode", fake_transcode)
    _seed_record("up-idem-1")
    payload = _payload("up-idem-1", register_plan(
        {"title": "幂等测试", "pipeline": INSPECT_ONLY}, upload_id="up-idem-1"))

    first = client.post("/api/transcode", json=payload)
    assert first.status_code == 202, first.text
    assert started.wait(5), "首个任务未启动"

    # 在飞期间重复提交：直接复用同一 job_id，不再启动第二个 FFmpeg
    second = client.post("/api/transcode", json=payload)
    assert second.status_code == 202, second.text
    assert second.json()["deduplicated"] is True
    assert second.json()["job_id"] == first.json()["job_id"]

    gate.set()
    done = _wait_status(first.json()["job_id"])
    assert done["status"] == "succeeded", done
    assert len(calls) == 1

    # 完成后再提交：直接返回已有结果
    third = client.post("/api/transcode", json=payload)
    assert third.status_code == 200, third.text
    body = third.json()
    assert body["deduplicated"] is True
    assert body["status"] == "succeeded"
    assert body["result"]["result_id"] == done["result"]["result_id"]
    assert len(calls) == 1


def test_different_plan_is_not_deduplicated(monkeypatch, api, register_plan) -> None:
    seen: list[str] = []

    def fake_transcode(upload_id, filename, plan, media, progress_cb=None):
        seen.append(upload_id)
        return {
            "status": "succeeded",
            "download_url": "http://obs/mock/out.mp4",
            "output_filename": "out.mp4",
            "artifacts": [],
            "warnings": [],
        }

    monkeypatch.setattr(main, "transcode", fake_transcode)
    _seed_record("up-idem-2")

    first_payload = _payload("up-idem-2", register_plan(
        {"title": "A", "pipeline": INSPECT_ONLY}, upload_id="up-idem-2"))
    first = client.post("/api/transcode", json=first_payload)
    assert first.status_code == 202
    _wait_status(first.json()["job_id"])

    repeat = client.post("/api/transcode", json=first_payload)
    assert repeat.json()["deduplicated"] is True
    assert len(seen) == 1

    other = client.post(
        "/api/transcode", json=_payload(
            "up-idem-2", register_plan({"title": "B", "pipeline": DIFFERENT_PLAN}, upload_id="up-idem-2"))
    )
    assert other.status_code == 202
    assert not other.json().get("deduplicated")
    assert other.json()["job_id"] != first.json()["job_id"]
    _wait_status(other.json()["job_id"])
    assert len(seen) == 2


def test_failed_job_releases_inflight_slot(monkeypatch, api, register_plan) -> None:
    """失败不登记为已完成，用户可以原样重试。"""
    seen: list[str] = []
    outcomes = iter(
        [
            {"status": "failed", "error": "ffmpeg 失败"},
            {
                "status": "succeeded",
                "download_url": "http://obs/mock/out.mp4",
                "output_filename": "out.mp4",
                "artifacts": [],
                "warnings": [],
            },
        ]
    )

    def fake_transcode(upload_id, filename, plan, media, progress_cb=None):
        seen.append(upload_id)
        return next(outcomes)

    monkeypatch.setattr(main, "transcode", fake_transcode)
    _seed_record("up-idem-3")
    payload = _payload("up-idem-3", register_plan(
        {"title": "重试", "pipeline": INSPECT_ONLY}, upload_id="up-idem-3"))

    failed = client.post("/api/transcode", json=payload)
    body = _wait_status(failed.json()["job_id"])
    assert body["status"] == "failed"

    retry = client.post("/api/transcode", json=payload)
    assert retry.status_code == 202, retry.text
    assert not retry.json().get("deduplicated")
    assert len(seen) == 2


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_output_namespace_isolated_per_plan(monkeypatch) -> None:
    uploaded: list[str] = []
    monkeypatch.setattr(
        ts, "download_from_obs", lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest))
    )
    monkeypatch.setattr(ts, "upload_to_obs", lambda path, key, bucket=None: uploaded.append(key) or True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)

    media = {
        "filename": "demo.mp4",
        "duration_seconds": 5.0,
        "size_mb": 1.5,
        "width": 1280,
        "height": 720,
    }
    plan_a = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {
                "tool": "local.transcode",
                "params": {"resolution": "480p", "container": "mp4", "codec": "h264"},
            },
        ]
    }
    plan_b = {
        "pipeline": plan_a["pipeline"] + [{"tool": "local.report", "params": {}}]
    }

    result_a = ts.transcode("ns-upload", "demo.mp4", plan_a, media)
    assert result_a["status"] == "succeeded", result_a.get("error")
    namespaces_a = {k.split("/")[1] for k in uploaded if k.startswith("output/")}

    uploaded.clear()
    result_b = ts.transcode("ns-upload", "demo.mp4", plan_b, media)
    assert result_b["status"] == "succeeded", result_b.get("error")
    namespaces_b = {k.split("/")[1] for k in uploaded if k.startswith("output/")}

    assert len(namespaces_a) == 1
    assert len(namespaces_b) == 1
    assert namespaces_a != namespaces_b, "不同计划的输出必须落在不同命名空间"