"""逐帧画质档位回传链路回归（2026-12）。

背景：前端「耗时预估」弹窗里选的 high/balanced/fast 必须真正并入执行计划，
否则服务端只会按默认高画质（JXL effort=7）跑——用户选了标准档也不提速。
断链点在于：提交 /api/transcode 只带 plan_id，原先选择只写在浏览器本地副本上。
本文件锁住修复：受控枚举参数 frames_quality 由服务端并入逐帧步骤后再归一化。
"""
from __future__ import annotations

import pytest

from app.main import _apply_frames_quality
from app.models import MediaInfo
from app.planner import normalize_plan


def _plan(*steps):
    return {"pipeline": list(steps)}


def test_sets_media_frames_quality():
    p = _plan(
        {"tool": "video.inspect", "params": {}},
        {"tool": "media.frames", "params": {"mode": "complete", "fmt": "jxl"}},
    )
    assert _apply_frames_quality(p, "balanced") is True
    assert p["pipeline"][1]["params"]["quality"] == "balanced"


@pytest.mark.parametrize("tool", ["media.frames", "local.frames", "mpc.frames"])
def test_accepts_prefixed_frames_tool(tool):
    p = _plan({"tool": tool, "params": {}})
    assert _apply_frames_quality(p, "fast") is True
    assert p["pipeline"][0]["params"]["quality"] == "fast"


@pytest.mark.parametrize("bad", ["", " ", "ultra", "medium", "high；drop", None])
def test_rejects_non_whitelisted(bad):
    p = _plan({"tool": "media.frames", "params": {}})
    assert _apply_frames_quality(p, bad) is False
    assert "quality" not in p["pipeline"][0]["params"]


def test_normalizes_case_and_whitespace():
    p = _plan({"tool": "media.frames", "params": {}})
    assert _apply_frames_quality(p, "  BALANCED ") is True
    assert p["pipeline"][0]["params"]["quality"] == "balanced"


def test_noop_when_no_frames_step():
    p = _plan({"tool": "video.inspect", "params": {}})
    assert _apply_frames_quality(p, "balanced") is False


def test_applied_choice_survives_normalize():
    """并入后仍要经得起 normalize_plan 白名单净化（否则等于没并）。"""
    p = _plan(
        {"tool": "video.inspect", "params": {}},
        {"tool": "media.frames", "params": {"mode": "count", "fmt": "jxl", "count": 5}},
    )
    assert _apply_frames_quality(p, "fast") is True
    media = MediaInfo(duration_seconds=10, width=1920, height=1080, size_mb=5, filename="x.mp4")
    norm = normalize_plan(p, "", media, mode="local")
    fs = next(s for s in norm.pipeline if s.tool.endswith("frames"))
    assert fs.params.get("quality") == "fast"
