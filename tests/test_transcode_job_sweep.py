"""CODE-02：转码任务的存活判定与僵尸清理。

要解决的核心问题：**怎么区分"任务死了"和"任务只是慢"**。

不能靠 status 字段——它是任务自己写的，线程崩了（finally 里 `_settle_fingerprint`
/ `release` 抛异常、或被 daemon 连带终止）就不会写终态，记录会永远停在 running。
2026-12-06 第一版就是踩了这个坑：只清终态，把"误删在飞任务"换成了"永久泄漏"。

本测试锁住三层存活信号（`_job_is_alive`）：
1. 线程 `is_alive()` —— 独立于任务自述的硬信号
2. 进度心跳 `_heartbeat` —— 抓"活着但卡死"（`proc.wait()` 卡住时线程仍 alive）
3. 硬墙钟上限 —— 兜底，防心跳回调本身也卡住
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app import main as main_mod


def _reset_jobs() -> None:
    main_mod._transcode_jobs = OrderedDict()


def _stub_settings(monkeypatch, ttl: int = 3600, max_seconds: int = 7200,
                   max_items: int = 500) -> None:
    """settings 是 frozen dataclass，不能改字段；整体换成 stub。"""
    monkeypatch.setattr(main_mod, "settings", SimpleNamespace(
        store_ttl_seconds=ttl,
        transcode_max_seconds=max_seconds,
        max_stored_items=max_items,
    ))


class _FakeThread:
    """假的线程对象，可控 is_alive()。"""

    def __init__(self, alive: bool) -> None:
        self._alive = alive

    def is_alive(self) -> bool:
        return self._alive


def test_sweep_is_wired_into_registration() -> None:
    """必须有调用点，否则函数是死代码。"""
    text = Path(main_mod.__file__ or "").read_text(encoding="utf-8")
    assert text.count("_sweep_transcode_jobs()") >= 2, "疑似未接线"


def test_janitor_thread_is_started() -> None:
    """周期清理必须真的在 lifespan 里起了线程。

    只靠"登记新任务时顺手扫"不够：演示环境空闲时没有新任务，僵尸永远没人清。
    """
    text = Path(main_mod.__file__ or "").read_text(encoding="utf-8")
    assert "_janitor_loop" in text
    assert 'target=_janitor_loop' in text, "janitor 线程未启动"
    assert "daemon=True" in text


# ── 存活判定：三层信号 ────────────────────────────────────────────────

def test_alive_thread_is_kept_even_past_ttl(monkeypatch) -> None:
    """线程活着 + 心跳新鲜 → 即使超 TTL 也必须保留（否则丢结果）。"""
    _reset_jobs()
    _stub_settings(monkeypatch)
    now = main_mod.monotonic()

    main_mod._transcode_jobs["running"] = (
        now - 7200,  # 登记 2 小时前，远超 3600s TTL
        {"status": "running", "_thread": _FakeThread(True), "_heartbeat": now},
    )
    main_mod._sweep_transcode_jobs()
    assert "running" in main_mod._transcode_jobs, "运行中的任务被误删"


def test_dead_thread_without_terminal_status_is_cleaned(monkeypatch) -> None:
    """线程死了但没写终态（status 永远停在 running）→ 必须清掉。

    这是第一版泄漏的场景：只按 status 判断会永远跳过它。
    """
    _reset_jobs()
    _stub_settings(monkeypatch)
    now = main_mod.monotonic()

    main_mod._transcode_jobs["zombie"] = (
        now - 7200,
        # status 是 running，但线程早已结束；心跳也停在很久以前
        {"status": "running", "_thread": _FakeThread(False), "_heartbeat": now - 7000},
    )
    main_mod._sweep_transcode_jobs()
    assert "zombie" not in main_mod._transcode_jobs, "僵尸任务永久泄漏"


def test_alive_but_stalled_is_cleaned(monkeypatch) -> None:
    """线程活着但进度停滞超阈值 → 判定僵死并清理。

    抓的是 `proc.wait()` 卡死这类：线程 is_alive() 为真，但业务没有在前进。
    阈值 = transcode_max_seconds * 2 + 宽限，避免把正常的重活误判成僵死。

    ⚠️ 登记时间刻意**不超硬上限**：这条只让"心跳停滞"这一条判定生效。
    否则硬墙钟上限会顺带把它也判死，把心跳判定整段删掉测试照样绿
    （变异测试实测 M1 存活过）。
    """
    _reset_jobs()
    _stub_settings(monkeypatch, ttl=3600, max_seconds=7200)
    now = main_mod.monotonic()
    stall = main_mod._stall_threshold()  # 7200*2+120 = 14520s

    main_mod._transcode_jobs["stalled"] = (
        now - 7000,  # 超 TTL(3600) 才会被 sweep 扫到，但没超硬上限(14520)
        {"status": "running", "_thread": _FakeThread(True), "_heartbeat": now - stall - 100},
    )
    main_mod._sweep_transcode_jobs()
    assert "stalled" not in main_mod._transcode_jobs, \
        "卡死的任务未清理——心跳停滞判定可能已被删掉"


def test_fresh_heartbeat_still_dies_past_hard_cap(monkeypatch) -> None:
    """心跳新鲜但已超硬墙钟上限 → 仍判死。

    防的是"进度回调本身卡住导致心跳永远新鲜"：比如 `_on_progress` 里等一把
    永远拿不到的锁，此时心跳停在最后一次写入、线程也活着，光看前两个信号
    会把它永远当成在跑。

    这条与上一条**互为对照**：上一条只触发心跳判定，这条只触发硬上限判定。
    变异测试 M1/M2 必须双双被检出，否则说明有判定被另一条掩护掉了。
    """
    _reset_jobs()
    _stub_settings(monkeypatch, ttl=3600, max_seconds=7200)
    now = main_mod.monotonic()
    stall = main_mod._stall_threshold()

    main_mod._transcode_jobs["eternal-heartbeat"] = (
        now - stall - 100,  # 超硬上限
        {"status": "running", "_thread": _FakeThread(True), "_heartbeat": now},  # 心跳新鲜
    )
    main_mod._sweep_transcode_jobs()
    assert "eternal-heartbeat" not in main_mod._transcode_jobs, \
        "超硬上限的任务未清理——硬墙钟兜底可能已被删掉"


def test_fresh_heartbeat_prevents_cleanup(monkeypatch) -> None:
    """慢但仍在前进的任务不能被当僵尸清掉。

    这是"复杂"与"死了"的分界线：心跳新鲜 = 业务确实在前进。
    """
    _reset_jobs()
    _stub_settings(monkeypatch, max_seconds=7200)
    now = main_mod.monotonic()

    # 登记很久（超 TTL）、线程活着、心跳刚刚刷新
    main_mod._transcode_jobs["slow-but-alive"] = (
        now - 7200,
        {"status": "running", "_thread": _FakeThread(True), "_heartbeat": now - 1},
    )
    main_mod._sweep_transcode_jobs()
    assert "slow-but-alive" in main_mod._transcode_jobs, "慢任务被误判为僵死"


def test_expired_terminal_job_is_cleaned(monkeypatch) -> None:
    """正常跑完的过期任务照常清理（这是 sweep 存在的理由）。"""
    _reset_jobs()
    _stub_settings(monkeypatch)
    now = main_mod.monotonic()

    main_mod._transcode_jobs["done"] = (now - 7200, {"status": "succeeded"})
    main_mod._transcode_jobs["failed"] = (now - 7200, {"status": "failed"})
    main_mod._transcode_jobs["fresh"] = (now - 10, {"status": "succeeded"})

    main_mod._sweep_transcode_jobs()
    assert "done" not in main_mod._transcode_jobs
    assert "failed" not in main_mod._transcode_jobs
    assert "fresh" in main_mod._transcode_jobs, "未过期的任务被误删"


def test_just_finished_thread_gets_grace_period(monkeypatch) -> None:
    """线程刚结束但还没写完终态 → 宽限期内不删（否则丢结果）。

    线程结束的那一瞬间 is_alive() 就翻假，但 finally 里还有
    `_settle_fingerprint` / `release` 要跑，立刻删会丢终态。
    """
    _reset_jobs()
    _stub_settings(monkeypatch)
    now = main_mod.monotonic()

    main_mod._transcode_jobs["just-finished"] = (
        now - 5,  # 刚登记不久
        {"status": "running", "_thread": _FakeThread(False), "_heartbeat": now},
    )
    main_mod._sweep_transcode_jobs()
    assert "just-finished" in main_mod._transcode_jobs, "宽限期内被误删"


def test_entry_without_thread_is_tolerated(monkeypatch) -> None:
    """旧记录没有 _thread 字段时不能抛异常（兼容历史数据）。"""
    _reset_jobs()
    _stub_settings(monkeypatch)
    now = main_mod.monotonic()

    main_mod._transcode_jobs["legacy"] = (now - 7200, {"status": "succeeded"})
    main_mod._transcode_jobs["legacy-no-status"] = (now - 7200, {})

    main_mod._sweep_transcode_jobs()  # 不应抛错
    assert "legacy" not in main_mod._transcode_jobs
    assert "legacy-no-status" not in main_mod._transcode_jobs


# ── 硬上限 ──────────────────────────────────────────────────────────

def test_prune_enforces_hard_limit(monkeypatch) -> None:
    """_transcode_jobs 是唯一不走 _remember LRU 的表，需要自己防膨胀。"""
    _reset_jobs()
    _stub_settings(monkeypatch, max_items=10)
    now = main_mod.monotonic()

    # 塞 200 条已结束的过期记录（超过 max(64, 10) = 64 的上限）
    for i in range(200):
        main_mod._transcode_jobs[f"j{i}"] = (now - 7200, {"status": "succeeded"})

    main_mod._prune_transcode_jobs()
    assert len(main_mod._transcode_jobs) <= 64, \
        f"硬上限未生效，仍有 {len(main_mod._transcode_jobs)} 条"


def test_prune_never_removes_alive_jobs(monkeypatch) -> None:
    """超限时也绝不能淘汰正在跑的任务（宁可超限也不能丢结果）。"""
    _reset_jobs()
    _stub_settings(monkeypatch, max_items=10)
    now = main_mod.monotonic()

    # 100 条在跑的任务
    for i in range(100):
        main_mod._transcode_jobs[f"alive{i}"] = (
            now - 7200,
            {"status": "running", "_thread": _FakeThread(True), "_heartbeat": now},
        )
    main_mod._prune_transcode_jobs()
    assert len(main_mod._transcode_jobs) == 100, "在跑的任务被淘汰"


# ── 状态查询接口不能删掉在飞任务 ──────────────────────────────────────

def _call_status(job_id: str) -> tuple[int, dict]:
    """直接调用状态查询接口，返回 (HTTP 码, JSON 体)。

    绕开 TestClient 是为了不牵连鉴权中间件：这里要验的是"存活判定会不会误删
    在飞任务"，不是鉴权本身。
    """
    resp = asyncio.run(main_mod.transcode_job_status(job_id, None))
    return resp.status_code, json.loads(bytes(resp.body).decode("utf-8"))


def test_status_endpoint_does_not_drop_inflight_job(monkeypatch) -> None:
    """`/api/transcode/{job_id}/status` 曾按登记时间直接 pop 超 TTL 的任务。

    store_ttl(3600s) < transcode_max(7200s)，长任务跑到一半被 pop，
    前端轮询 404、转码跑完也没人接收结果。

    ⚠️ 这里**必须走真实调用**，不能用 `assert "_job_is_alive" in 源码` 这种
    字符串门禁——2026-12-06 就踩了坑：函数上方的注释里恰好含有这个标识符，
    断言被注释满足，把真判定代码整段删掉测试照样绿（空转门禁）。
    """
    _reset_jobs()
    _stub_settings(monkeypatch)
    monkeypatch.setattr(main_mod, "_require_access", lambda request: None)
    monkeypatch.setattr(main_mod, "_authorize_subject", lambda *a, **k: None)
    now = main_mod.monotonic()

    main_mod._transcode_jobs["inflight"] = (
        now - 7200,  # 远超 TTL
        {"status": "running", "progress": 40, "stage": "编码中",
         "_thread": _FakeThread(True), "_heartbeat": now},
    )

    code, body = _call_status("inflight")
    assert code == 200, f"在飞任务被当成过期返回 {code}"
    assert body["status"] == "running"
    assert "inflight" in main_mod._transcode_jobs, "在飞任务被状态查询误删"


def test_status_endpoint_drops_expired_dead_job(monkeypatch) -> None:
    """反向门禁：真过期且线程已死的记录，查询时仍要正常 404 并回收。

    与上一条成对——只守住"不误删"会退化成"永不删"，同样不行。
    """
    _reset_jobs()
    _stub_settings(monkeypatch)
    monkeypatch.setattr(main_mod, "_require_access", lambda request: None)
    monkeypatch.setattr(main_mod, "_authorize_subject", lambda *a, **k: None)
    now = main_mod.monotonic()

    main_mod._transcode_jobs["dead"] = (
        now - 7200,
        {"status": "running", "_thread": _FakeThread(False), "_heartbeat": now - 7000},
    )

    with pytest.raises(HTTPException) as exc:
        _call_status("dead")
    assert exc.value.status_code == 404
    assert "dead" not in main_mod._transcode_jobs, "过期僵尸未回收"


# ── 心跳真的被写入 ────────────────────────────────────────────────────

def test_heartbeat_and_thread_are_recorded() -> None:
    """`_run_transcode_job` 必须写入 _heartbeat 与 _thread，否则判定无从谈起。"""
    text = Path(main_mod.__file__ or "").read_text(encoding="utf-8")
    assert '_heartbeat"] = monotonic()' in text
    assert '_thread"] = threading.current_thread()' in text
    # 进度回调也要刷新心跳（业务前进的证据）
    assert text.count('_heartbeat"] = monotonic()') >= 2, \
        "进度回调未刷新心跳，无法区分'活着'与'在前进'"


def test_internal_fields_not_leaked_to_client(monkeypatch) -> None:
    """`_thread` / `_heartbeat` 是内部字段，不能出现在返回给前端的 JSON 里。

    `_thread` 是 Thread 对象，`json.dumps` 直接抛 TypeError；就算换成字符串也会
    泄漏内部实现。这里走真实调用验返回体的键集合——将来有人改成
    `return JSONResponse(content=state)` 就会立刻变红。
    """
    _reset_jobs()
    _stub_settings(monkeypatch)
    monkeypatch.setattr(main_mod, "_require_access", lambda request: None)
    monkeypatch.setattr(main_mod, "_authorize_subject", lambda *a, **k: None)
    now = main_mod.monotonic()

    main_mod._transcode_jobs["probe"] = (
        now,
        {"status": "running", "progress": 12, "stage": "排队",
         "owner": "u1", "_thread": _FakeThread(True), "_heartbeat": now},
    )

    code, body = _call_status("probe")
    assert code == 200
    leaked = {"_thread", "_heartbeat", "owner"} & set(body)
    assert not leaked, f"内部字段泄漏给前端：{sorted(leaked)}"


def test_calibration_write_failure_is_logged(monkeypatch, caplog, tmp_path) -> None:
    """校准写盘失败必须留痕（ruff S110 的修复目标）。

    用「父路径是个已存在的文件」制造必然失败——Windows 下 `/nonexistent-root`
    会被解析成 `C:\\nonexistent-root` 并成功创建，测不出静默吞异常。
    """
    from app import estimate_calibration

    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    target = blocker / "calib.json"
    monkeypatch.setattr(estimate_calibration, "_path", lambda: target)

    with caplog.at_level(logging.WARNING, logger="bukaopu.estimate_calibration"):
        rate = estimate_calibration.record("std", 0.5)

    assert rate is not None and rate > 0, "写盘失败不应影响返回值（内存仍生效）"
    assert any("失败" in r.getMessage() for r in caplog.records), "写盘失败被静默吞掉"
