"""P0 安全修复回归（对应 docs/全面审计报告_20261125_v2.md 的 S2-02/03/05/06/10/13/15）。"""
from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import obs, planner
from app import transcode_service as ts
from app.main import UPLOAD_CHUNK_SIZE, _idempotency_fingerprint, app
from app.security import SlidingWindowLimiter


# ---------------------------------------------------------------- S2-02 幂等键越权
class _Req:
    def __init__(self, key: str, token: str) -> None:
        self.headers = {"idempotency-key": key, "authorization": f"Bearer {token}"}


def test_client_idempotency_key_is_scoped_to_subject_and_plan() -> None:
    plan = {"pipeline": [{"tool": "mpc.transcode", "params": {"crf": 23}}]}
    other_plan = {"pipeline": [{"tool": "mpc.transcode", "params": {"crf": 28}}]}

    same_a = _idempotency_fingerprint(_Req("1", "token-a"), "up-1", plan)
    same_b = _idempotency_fingerprint(_Req("1", "token-a"), "up-1", plan)
    assert same_a == same_b, "同主体同素材同计划必须仍然幂等"

    # 不同主体：不能再命中他人的已完成任务
    assert _idempotency_fingerprint(_Req("1", "token-b"), "up-1", plan) != same_a
    # 不同素材 / 不同计划：也不能复用结果
    assert _idempotency_fingerprint(_Req("1", "token-a"), "up-2", plan) != same_a
    assert _idempotency_fingerprint(_Req("1", "token-a"), "up-1", other_plan) != same_a


def test_anonymous_client_key_is_not_global() -> None:
    plan = {"pipeline": []}
    fp = _idempotency_fingerprint(_Req("test", ""), "up-1", plan)
    assert fp != "client:test", "裸 client: 前缀的全局键必须消失"


# ---------------------------------------------------------------- S2-03 分片超限
def test_oversized_chunk_is_rejected() -> None:
    client = TestClient(app)
    init = client.post("/api/uploads/init", json={
        "filename": "big.mp4", "size_bytes": UPLOAD_CHUNK_SIZE * 2,
        "content_type": "video/mp4",
    })
    assert init.status_code == 200, init.text
    upload_id = init.json()["upload_id"]

    resp = client.put(
        f"/api/uploads/{upload_id}/chunks/0",
        content=b"x" * (UPLOAD_CHUNK_SIZE + 1),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert resp.status_code == 413, resp.text


def test_normal_chunk_still_accepted() -> None:
    client = TestClient(app)
    init = client.post("/api/uploads/init", json={
        "filename": "ok.mp4", "size_bytes": 1024, "content_type": "video/mp4",
    })
    upload_id = init.json()["upload_id"]
    resp = client.put(
        f"/api/uploads/{upload_id}/chunks/0",
        content=b"x" * 1024,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert resp.status_code == 200, resp.text


# ---------------------------------------------------------------- S2-05 FFmpeg 超时
def test_ffmpeg_progress_timeout_actually_fires(monkeypatch: pytest.MonkeyPatch) -> None:
    """进程不退出也不关 stderr 时，必须在 timeout 内返回，而不是永久阻塞。"""
    # Settings 是 frozen dataclass，monkeypatch.setattr 会被拒，需手动设置并恢复。
    original = ts.settings.ffmpeg_path
    object.__setattr__(ts.settings, "ffmpeg_path", sys.executable)
    try:
        started = time.monotonic()
        ok, err = ts._run_ffmpeg_progress(
            ["-c", "import time; time.sleep(60)"], timeout=1, duration=0, on_pct=lambda _p: None
        )
        elapsed = time.monotonic() - started
    finally:
        object.__setattr__(ts.settings, "ffmpeg_path", original)
    assert ok is False
    assert "timeout" in err
    assert elapsed < 15, f"超时应及时触发，实际耗时 {elapsed:.1f}s"


# ---------------------------------------------------------------- S2-06 逐帧硬上限
@pytest.mark.parametrize("mode,fps_value,max_est", [("fps", 2, 9000), ("interval", 5, 120)])
def test_bulk_frame_modes_emit_hard_frame_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, fps_value: int, max_est: int
) -> None:
    captured: list[list[str]] = []

    def fake_ffmpeg(args, timeout=600):
        captured.append(list(args))
        return True, ""

    monkeypatch.setattr(ts, "_run_ffmpeg", fake_ffmpeg)
    ts._extract_thumbnails(
        Path("dummy.mp4"), tmp_path, count=0, duration=600.0,
        is_hdr=False, want_hdr=False, mode=mode, fps_value=fps_value,
    )
    assert captured, "批量模式应调用 ffmpeg"
    args = captured[0]
    assert "-frames:v" in args, f"{mode} 模式没有硬帧数上限：{args}"
    limit = int(args[args.index("-frames:v") + 1])
    assert 0 < limit <= max_est


# ---------------------------------------------------------------- S2-10 删除重试
class _StopWorker(Exception):
    pass


def test_failed_delete_retry_updates_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """重试必须同步 _delete_deadlines，否则下一轮出队会被当作过期任务丢弃。"""
    key = ("bucket", "output/x.mp4")
    old_deadline = time.time() - 5
    obs._delete_heap.clear()
    obs._delete_deadlines.clear()
    obs._delete_deadlines[key] = old_deadline
    import heapq

    heapq.heappush(obs._delete_heap, (old_deadline, 1, key[0], key[1]))

    monkeypatch.setattr(obs, "_DELETE_RETRIES", 1)
    monkeypatch.setattr(obs, "delete_from_obs", lambda *a, **k: False)
    monkeypatch.setattr(obs, "_save_delete_state", lambda: None)

    def stop_when_idle(_seconds):
        raise _StopWorker

    monkeypatch.setattr(obs.time, "sleep", stop_when_idle)
    with pytest.raises(_StopWorker):
        obs._delete_worker()

    new_deadline = obs._delete_deadlines.get(key)
    assert new_deadline is not None, "重试后 deadline 不应被丢弃"
    assert new_deadline > old_deadline, "重试必须登记新的 deadline，否则会被 seq 校验丢弃"


# ---------------------------------------------------------------- S2-13 颜色白名单
@pytest.mark.parametrize("raw", ["red,drawtext", "red", "white:fontsize=99", "", "0x12", "#zzz"])
def test_font_color_rejects_injection(raw: str) -> None:
    assert planner.sanitize_font_color(raw) == "white"


@pytest.mark.parametrize("raw", ["#a1b2c3", "0xA1B2C3", "a1b2c3", "#a1b2c3d4"])
def test_font_color_accepts_hex(raw: str) -> None:
    assert planner.sanitize_font_color(raw) == raw


# ---------------------------------------------------------------- S2-15 限流并发
def test_rate_limiter_is_not_bypassed_by_threads() -> None:
    limiter = SlidingWindowLimiter()
    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(lambda _i: limiter.allow("same-ip", 10, 60)[0], range(200)))
    allowed = sum(1 for r in results if r)
    assert allowed == 10, f"并发穿透限流：放行 {allowed} 次，预期 10 次"


def test_rate_limiter_still_allows_after_window(monkeypatch: pytest.MonkeyPatch) -> None:
    limiter = SlidingWindowLimiter()
    assert limiter.allow("k", 2, 60)[0] is True
    assert limiter.allow("k", 2, 60)[0] is True
    assert limiter.allow("k", 2, 60)[0] is False
