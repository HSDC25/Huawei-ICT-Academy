"""配额投影回归：完整逐帧用真实采样测单帧大小，而非拍脑袋的像素系数。"""
from __future__ import annotations

from pathlib import Path

import app.transcode_service as ts

CM_JXL = {
    "color_primaries": "bt2020",
    "color_transfer": "arib-std-b67",
    "color_space": "bt2020nc",
}


def test_measure_frame_bytes_uses_duration_proportional_seek(monkeypatch) -> None:
    """3 个采样点必须按 duration 比例分散，不能全挤在开头。"""
    seen: list[str] = []

    def fake_run(args, timeout=None):
        # 记录 -ss 的值
        for i, a in enumerate(args):
            if a == "-ss" and i + 1 < len(args):
                seen.append(args[i + 1])
        # 造一个占位文件，让采样成功
        out = Path(args[-1])
        out.write_bytes(b"x" * 1000)
        return True, ""

    monkeypatch.setattr(ts, "_run_ffmpeg", fake_run)
    result = ts._measure_frame_bytes(
        Path("fake.mp4"), {}, want_hdr=False, duration=300.0, samples=3)
    assert result == 1000
    assert len(seen) == 3
    # 期望 75 / 150 / 225 秒
    vals = [float(x) for x in seen]
    assert abs(vals[0] - 75) < 1 and abs(vals[1] - 150) < 1 and abs(vals[2] - 225) < 1, vals


def test_measure_frame_bytes_failed_sampling_returns_none(monkeypatch) -> None:
    """采样全部失败时返回 None（调用方据此回退保守估算）。"""
    monkeypatch.setattr(ts, "_run_ffmpeg", lambda args, timeout=None: (False, "no encoder"))
    result = ts._measure_frame_bytes(
        Path("fake.mp4"), CM_JXL, want_hdr=True, duration=100.0)
    assert result is None


def test_measure_frame_bytes_median_of_samples(monkeypatch) -> None:
    """取中位数而非首个/均值，抗异常帧。"""
    sizes = [100, 900, 120]
    counter = {"i": 0}

    def fake_run(args, timeout=None):
        idx = counter["i"]
        counter["i"] += 1
        out = Path(args[-1])
        out.write_bytes(b"x" * sizes[idx % len(sizes)])
        return True, ""

    monkeypatch.setattr(ts, "_run_ffmpeg", fake_run)
    result = ts._measure_frame_bytes(
        Path("fake.mp4"), {}, want_hdr=False, duration=100.0, samples=3)
    assert result == 120  # median of [100, 900, 120]
