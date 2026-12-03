"""逐帧耗时预估：自适应校准 + 打包/上传项 的回归测试。

覆盖：
- 校准模块 get_rate/record/EMA/持久化/非法输入；
- estimate_plan_time 在模型基础上加上"打包+上传"开销；
- estimate_plan_time 优先使用校准值（自适应回填生效）；
- 打包开销随帧数增长。
"""
from __future__ import annotations

import pytest

from app import estimate_calibration
from app.transcode_service import (
    _FRAME_ENCODE_BASE_SEC,
    _QUALITY_TIERS,
    _packaging_overhead_seconds,
    estimate_plan_time,
)

_FACTORS = {tid: t["factor"] for tid, t in _QUALITY_TIERS.items()}


@pytest.fixture(autouse=True)
def _isolate_calibration(tmp_path, monkeypatch):
    """每个测试用独立校准文件，避免相互污染 / 写入真实 data/。"""
    monkeypatch.setenv("ESTIMATE_CALIBRATION_PATH", str(tmp_path / "calib.json"))


def _frames_plan(fmt="hdr", count=0, mode="complete"):
    return {"pipeline": [{"tool": "media.frames",
                          "params": {"mode": mode, "count": count, "fmt": fmt}}]}


def _media(duration=10.0, w=1920, h=1080, fps=30.0):
    return {"duration_seconds": duration, "width": w, "height": h, "fps": fps}


# ── 校准模块 ──
def test_get_rate_none_when_empty():
    assert estimate_calibration.get_rate("balanced") is None


def test_record_then_get():
    r = estimate_calibration.record("balanced", 0.137)
    assert r == pytest.approx(0.137, rel=1e-3)
    assert estimate_calibration.get_rate("balanced") == pytest.approx(0.137, rel=1e-3)


def test_ema_converges():
    estimate_calibration.record("fast", 0.2)
    estimate_calibration.record("fast", 0.1)  # 0.2*0.6 + 0.1*0.4 = 0.16
    assert estimate_calibration.get_rate("fast") == pytest.approx(0.16, rel=1e-2)


def test_invalid_record_ignored():
    assert estimate_calibration.record("high", 0) is None
    assert estimate_calibration.record("", 0.1) is None
    assert estimate_calibration.get_rate("high") is None


# ── 打包/上传开销 ──
def test_packaging_overhead_scales_with_frames():
    o1 = _packaging_overhead_seconds(100, 1920, 1080, "jxl")
    o2 = _packaging_overhead_seconds(1000, 1920, 1080, "jxl")
    assert o2 > o1 > 0
    assert _packaging_overhead_seconds(0, 1920, 1080, "jxl") == 0.0


# ── estimate_plan_time ──
def test_estimate_includes_overhead():
    est = estimate_plan_time(_frames_plan(), _media())
    assert est["frames"] == 300
    for opt in est["options"]:
        encode_only = 300 * _FRAME_ENCODE_BASE_SEC * _FACTORS[opt["id"]]
        assert opt["est_seconds"] > encode_only  # 已加上打包+上传开销
        assert opt["calibrated"] is False


def test_estimate_uses_calibration():
    estimate_calibration.record("balanced", 0.05)  # 实测"非常快"
    est = estimate_plan_time(_frames_plan(), _media())
    bal = next(o for o in est["options"] if o["id"] == "balanced")
    default_bal = 300 * _FRAME_ENCODE_BASE_SEC * _FACTORS["balanced"]  # 模型默认=52.9s
    assert bal["calibrated"] is True
    assert bal["est_seconds"] < default_bal  # 校准后应明显小于模型默认


def test_estimate_frames_zero_not_heavy():
    est = estimate_plan_time(_frames_plan(mode="complete"), _media(duration=0.0))
    assert est["frames"] == 0
    assert est["options"] == []
