"""转码并发闸（审计 SEC-03）。

/api/transcode 是"起线程就跑"：没有并发上限时，多 IP 或共享演示口令下
FFmpeg 进程数无界，8192² 水印画布 + 完整逐帧这种重任务几条就能把 8 核机打满，
而它恰好是演示现场最容易踩的坑。

这里钉住三件事：
1. 名额满了直接 429 + Retry-After，不排队（排队会让前端轮询一个永远不动的 queued）；
2. 被拒的请求要把刚登记的任务回滚掉，不能留下幽灵 job；
3. 正常跑完（成功或失败）都要把名额还回来，否则闸会永久卡死。
"""
from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.main import app

client = TestClient(app)

INSPECT_ONLY = [{"tool": "video.inspect", "params": {}}]


@pytest.fixture(autouse=True)
def reset_state():
    main._transcode_inflight.clear()
    main._transcode_done.clear()
    main._transcode_jobs.clear()
    main.upload_records.clear()
    main.transcode_results.clear()
    main.planner_limiter.reset()
    yield
    main._transcode_inflight.clear()
    main._transcode_done.clear()
    main._transcode_jobs.clear()
    main.upload_records.clear()
    main.transcode_results.clear()
    main.planner_limiter.reset()


@pytest.fixture(autouse=True)
def no_access_token(monkeypatch):
    monkeypatch.setattr(main, "_require_access", lambda request: None)


def _seed(upload_id: str, plan_id: str) -> dict:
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
        "plan_id": plan_id,
        "media": {
            "duration_seconds": 5.0,
            "width": 1280,
            "height": 720,
            "size_mb": 1.5,
            "filename": "demo.mp4",
        },
    }


def _wait(job_id: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get(f"/api/transcode/{job_id}/status").json()
        if body["status"] in ("succeeded", "failed"):
            return body
        time.sleep(0.05)
    raise AssertionError(f"任务 {job_id} 在 {timeout}s 内未结束")


def test_rejects_with_429_when_all_slots_taken(monkeypatch, register_plan) -> None:
    """名额满 → 429，并且不能在 _transcode_jobs 里留下幽灵任务。"""
    sem = threading.BoundedSemaphore(1)
    sem.acquire()  # 模拟已有任务占满
    monkeypatch.setattr(main, "_TRANSCODE_SEM", sem)

    payload = _seed("up-gate-1", register_plan({"title": "并发闸", "pipeline": INSPECT_ONLY}, upload_id="up-gate-1"))
    resp = client.post("/api/transcode", json=payload)

    assert resp.status_code == 429, resp.text
    assert int(resp.headers["Retry-After"]) >= 1
    assert "并发上限" in resp.json()["detail"]
    # 回滚：既没有残留任务，也没有残留幂等记录，否则前端会一直轮询不存在的 job
    assert main._transcode_jobs == {}, main._transcode_jobs
    assert main._transcode_inflight == {}, main._transcode_inflight
    sem.release()


def test_slot_is_released_after_job_finishes(monkeypatch, register_plan) -> None:
    """跑完必须还名额，否则闸只会越来越紧，最后永久卡死。"""
    sem = threading.BoundedSemaphore(2)
    monkeypatch.setattr(main, "_TRANSCODE_SEM", sem)

    before = sem._value  # noqa: SLF001 私有属性仅用于断言名额数
    resp = client.post("/api/transcode", json=_seed("up-gate-2", register_plan({"title": "并发闸", "pipeline": INSPECT_ONLY}, upload_id="up-gate-2")))
    assert resp.status_code == 202, resp.text
    body = _wait(resp.json()["job_id"])
    assert body["status"] in ("succeeded", "failed")
    # 任务线程已结束，名额应回到起点（允许 ±1 的时序抖动：线程 finally 刚执行完）
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and sem._value != before:  # noqa: SLF001
        time.sleep(0.02)
    assert sem._value == before, (before, sem._value)  # noqa: SLF001


def test_failing_job_still_releases_slot(monkeypatch, register_plan) -> None:
    """失败路径同样要还名额：旧代码只在成功分支收尾时容易漏掉。"""

    def boom(*args, **kwargs):
        raise RuntimeError("故意炸一个")

    monkeypatch.setattr(main, "transcode", boom)
    sem = threading.BoundedSemaphore(1)
    monkeypatch.setattr(main, "_TRANSCODE_SEM", sem)

    resp = client.post("/api/transcode", json=_seed("up-gate-3", register_plan({"title": "并发闸", "pipeline": INSPECT_ONLY}, upload_id="up-gate-3")))
    assert resp.status_code == 202, resp.text
    body = _wait(resp.json()["job_id"])
    assert body["status"] == "failed"
    assert sem.acquire(blocking=False), "失败后名额没还回来"
    sem.release()


def test_default_concurrency_is_bounded() -> None:
    """默认值要保守：8 核机上并发 2 条已经是能接受的演示档位。"""
    from app.config import settings

    assert 1 <= settings.transcode_concurrency <= 4


def test_dolby_vision_without_transfer_is_tagged_pq() -> None:
    """DV profile 5/8.1 的源通常不写 transfer；不能回退成 HLG（会改变亮度解释）。"""
    from app.transcode_service import _detect_hdr

    dv_stream = {
        "color_primaries": "bt2020",
        "color_transfer": "",
        "color_space": "bt2020nc",
        "side_data_list": [
            {"side_data_type": "DOVI configuration record"},
        ],
    }
    info = _detect_hdr(dv_stream)
    assert info["hdr_type"] == "DolbyVision"
    assert info["color_transfer"] == "smpte2084", info

    # 源自己标了 HLG（profile 8.4）时必须保留
    hlh_stream = dict(dv_stream, color_transfer="arib-std-b67")
    assert _detect_hdr(hlh_stream)["color_transfer"] == "arib-std-b67"


def test_hdr_frame_paths_write_cicp_via_setparams() -> None:
    """libjxl 不读编码器的 -color_* 参数，必须用 setparams 把 CICP 打到帧上。

    129 实测：未加 setparams 时，无色彩标签的 HDR 源逐帧 JXL 会被写成
    bt709 / iec61966-2-1（sRGB），播放器按 SDR 解释，画面发灰。
    """
    from pathlib import Path as _P

    src = _P(__file__).resolve().parents[1] / "app" / "transcode_service.py"
    text = src.read_text(encoding="utf-8")
    assert text.count("setparams=color_primaries=") >= 2, "count 与批量路径都必须带 setparams"
