"""CODE-02：`_sweep_transcode_jobs()` 的接线与在飞任务保护。

审计文档写的是「登记新任务时顺手扫一遍」，但该函数长期没有调用点（2026-12-04
复核勘误）。本测试锁住三件事：

1. sweep 真的被接线了（登记新任务的入口调了它）
2. 过期的终态任务会被清掉（这是它存在的理由）
3. **超 TTL 但仍在运行的任务不会被删** —— `store_ttl_seconds` 默认 3600s 而
   `transcode_max_seconds` 默认 7200s，长任务完全可能跑过 TTL；只按登记时间清
   会让 `_run_transcode_job` 拿到 None，结果静默丢失
"""

from __future__ import annotations

import logging
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace

from app import main as main_mod


def _reset_jobs() -> None:
    main_mod._transcode_jobs = OrderedDict()


def _stub_settings(monkeypatch, ttl: int) -> None:
    """settings 是 frozen dataclass，不能改字段；整体换成 stub。"""
    monkeypatch.setattr(main_mod, "settings", SimpleNamespace(store_ttl_seconds=ttl))


def test_sweep_is_wired_into_registration() -> None:
    """必须有调用点，否则函数是死代码。"""
    text = Path(main_mod.__file__ or "").read_text(encoding="utf-8")
    # 定义处 + 至少一处调用
    assert text.count("_sweep_transcode_jobs()") >= 2, \
        f"只有 {text.count('_sweep_transcode_jobs()')} 处提及，疑似未接线"


def test_sweep_removes_expired_terminal_jobs(monkeypatch) -> None:
    _reset_jobs()
    _stub_settings(monkeypatch, 3600)
    now = main_mod.monotonic()

    # 过期的终态任务：应被清掉
    main_mod._transcode_jobs["old-ok"] = (now - 7200, {"status": "succeeded"})
    main_mod._transcode_jobs["old-fail"] = (now - 7200, {"status": "failed"})
    # 未过期：应保留
    main_mod._transcode_jobs["fresh"] = (now - 10, {"status": "succeeded"})

    main_mod._sweep_transcode_jobs()

    assert "old-ok" not in main_mod._transcode_jobs
    assert "old-fail" not in main_mod._transcode_jobs
    assert "fresh" in main_mod._transcode_jobs


def test_sweep_keeps_inflight_jobs_even_past_ttl(monkeypatch) -> None:
    """超 TTL 的在飞任务必须保留——否则转码跑完前端也拿不到结果。"""
    _reset_jobs()
    _stub_settings(monkeypatch, 3600)
    now = main_mod.monotonic()

    # 跑了 2 小时（超过 3600s TTL）但还没结束
    main_mod._transcode_jobs["long-running"] = (now - 7200, {"status": "running"})
    main_mod._transcode_jobs["long-queued"] = (now - 7200, {"status": "queued"})
    # 同为过期但已结束：对照，应被清掉
    main_mod._transcode_jobs["long-done"] = (now - 7200, {"status": "succeeded"})

    main_mod._sweep_transcode_jobs()

    assert "long-running" in main_mod._transcode_jobs, "运行中的任务被误删"
    assert "long-queued" in main_mod._transcode_jobs, "排队中的任务被误删"
    assert "long-done" not in main_mod._transcode_jobs, "已结束的任务未被清理"


def test_sweep_tolerates_missing_status(monkeypatch) -> None:
    """状态字段缺失时不能抛异常（宁可多留一条，也不能让登记流程崩掉）。"""
    _reset_jobs()
    _stub_settings(monkeypatch, 3600)
    now = main_mod.monotonic()

    main_mod._transcode_jobs["no-status"] = (now - 7200, {})
    main_mod._transcode_jobs["weird"] = (now - 7200, {"status": "unknown"})

    main_mod._sweep_transcode_jobs()  # 不应抛错

    # 缺失/未知状态按「非在飞」处理 → 可清理
    assert "no-status" not in main_mod._transcode_jobs
    assert "weird" not in main_mod._transcode_jobs


def test_sweep_keeps_fresh_inflight_jobs(monkeypatch) -> None:
    """未超 TTL 的在飞任务当然也要保留（回归保护）。"""
    _reset_jobs()
    _stub_settings(monkeypatch, 3600)
    now = main_mod.monotonic()

    main_mod._transcode_jobs["just-started"] = (now - 5, {"status": "running"})
    main_mod._sweep_transcode_jobs()
    assert "just-started" in main_mod._transcode_jobs


def test_calibration_write_failure_is_logged(monkeypatch, caplog, tmp_path) -> None:
    """校准写盘失败必须留痕（ruff S110 的修复目标）。

    用「父路径是个已存在的文件」制造必然失败——Windows 下 `/nonexistent-root`
    会被解析成 `C:\\nonexistent-root` 并成功创建，测不出静默吞异常。
    """
    from app import estimate_calibration

    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    # 父路径是文件 → mkdir 必然抛 NotADirectoryError / FileExistsError
    target = blocker / "calib.json"
    monkeypatch.setattr(estimate_calibration, "_path", lambda: target)

    with caplog.at_level(logging.WARNING, logger="bukaopu.estimate_calibration"):
        rate = estimate_calibration.record("std", 0.5)

    assert rate is not None and rate > 0, "写盘失败不应影响返回值（内存仍生效）"
    assert any("失败" in r.getMessage() for r in caplog.records), "写盘失败被静默吞掉"
