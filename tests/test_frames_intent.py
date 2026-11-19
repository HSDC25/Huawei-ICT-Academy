"""完整逐帧意图回归：LLM 给出的 count=2 必须被"完整/每一帧"覆盖。"""
from __future__ import annotations

from app.models import MediaInfo
from app.planner import normalize_plan

RAW = {
    "title": "逐帧",
    "summary": "导出逐帧图集",
    "pipeline": [
        {"tool": "video.inspect", "params": {}},
        {"tool": "media.frames", "params": {"count": 2, "fmt": "png", "mode": "count"}},
        {"tool": "local.report", "params": {}},
    ],
    "warnings": [],
}


def _media() -> MediaInfo:
    return MediaInfo(
        duration_seconds=35.7, width=1920, height=1080, size_mb=58.4,
        filename="VID_288.mp4", upload_id="abcdef0123456789",
    )


def _frames(plan):
    return next(step for step in plan.pipeline if step.tool == "media.frames")


def test_complete_intent_forces_complete_mode() -> None:
    plan = normalize_plan(
        RAW, "完整逐帧截图，截取整个视频，截图要HDR", _media(), mode="local"
    )
    frames = _frames(plan)
    assert frames.params["mode"] == "complete"
    assert frames.params["count"] == 0
    assert frames.params["fmt"] == "hdr"


def test_complete_intent_adds_missing_frames_step() -> None:
    raw = {
        "title": "只要报告",
        "summary": "",
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {"tool": "local.report", "params": {}},
        ],
        "warnings": [],
    }
    plan = normalize_plan(raw, "把整段视频每一帧都导出来", _media(), mode="local")
    frames = _frames(plan)
    assert frames.params["mode"] == "complete"


def test_explicit_count_is_not_overridden() -> None:
    plan = normalize_plan(RAW, "截 2 帧封面", _media(), mode="local")
    frames = _frames(plan)
    assert frames.params["mode"] == "count"
    assert frames.params["count"] == 2

def test_run_ffmpeg_timeout_is_graceful(monkeypatch):
    """超时不能抛异常穿透——必须降级为 (False, 原因)。"""
    import subprocess as sp

    from app import transcode_service as ts

    def boom(*a, **kw):
        raise sp.TimeoutExpired(cmd="ffmpeg", timeout=kw.get("timeout", 0))

    monkeypatch.setattr(ts.subprocess, "run", boom)
    ok, err = ts._run_ffmpeg(["-version"], timeout=180)
    assert ok is False
    assert "超时" in err


def test_run_ffmpeg_missing_binary_is_graceful(monkeypatch):
    from app import transcode_service as ts

    def boom(*a, **kw):
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr(ts.subprocess, "run", boom)
    ok, err = ts._run_ffmpeg(["-version"], timeout=10)
    assert ok is False
    assert "无法执行" in err


def test_bulk_encode_timeout_scales_with_frames():
    from app import transcode_service as ts

    assert ts._bulk_encode_timeout(10) == 180          # 小批量走下限
    assert ts._bulk_encode_timeout(1075) >= 1200       # 大批量必须放大
    assert ts._bulk_encode_timeout(2000) > ts._bulk_encode_timeout(1000)
