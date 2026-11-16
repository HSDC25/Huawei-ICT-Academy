"""一句话 → media.* plan → 执行 的意图路由集成测试。"""
from __future__ import annotations

from app.fallback import build_fallback_plan
from app.models import MediaInfo
from app.planner import normalize_plan


def media() -> MediaInfo:
    return MediaInfo(
        kind="upload", upload_id="h" * 16, filename="v.mp4", size_mb=58.0,
        duration_seconds=20.0, width=3840, height=2160, codec="hevc",
        preview_url="", probe_status="ok",
    )


def tools(prompt: str) -> list[str]:
    p = build_fallback_plan(prompt, media(), mode="local")
    return [s.tool for s in p.pipeline]


def test_clip_intent_generates_media_clip() -> None:
    p = build_fallback_plan("裁剪第5到第12秒", media(), mode="local")
    clip = next((s for s in p.pipeline if s.tool == "media.clip"), None)
    assert clip is not None
    assert clip.params["start"] == 5.0
    assert clip.params["end"] == 12.0
    assert clip.params["precise"] is False


def test_clip_duration_intent() -> None:
    p = build_fallback_plan("从第5秒开始持续8秒裁剪", media(), mode="local")
    clip = next(s for s in p.pipeline if s.tool == "media.clip")
    assert clip.params["start"] == 5.0 and clip.params["end"] == 13.0


def test_precise_clip_intent() -> None:
    p = build_fallback_plan("精确裁剪第3到第9秒", media(), mode="local")
    clip = next(s for s in p.pipeline if s.tool == "media.clip")
    assert clip.params["precise"] is True


def test_highlight_intent_generates_media_highlight() -> None:
    p = build_fallback_plan("剪出最精彩的片段", media(), mode="local")
    hl = next((s for s in p.pipeline if s.tool == "media.highlight"), None)
    assert hl is not None
    assert hl.params["interval"] == 10
    assert hl.params["top_k"] == 2


def test_clip_plan_is_exclusive_no_transcode() -> None:
    # 片段操作应替代常规转码链（不出现 transcode/watermark）
    t = tools("裁剪第5到第12秒")
    assert "media.clip" in t
    assert not any(x.endswith(".transcode") or x.endswith(".watermark") for x in t)


def test_normalize_keeps_media_clip() -> None:
    raw = {"plan": {"pipeline": [
        {"tool": "video.inspect", "title": "读", "description": "", "params": {}},
        {"tool": "media.clip", "title": "裁剪", "description": "",
         "params": {"start": 2, "end": 8, "precise": True}},
        {"tool": "local.report", "title": "报告", "description": "", "params": {}},
    ]}}
    p = normalize_plan(raw, "裁剪第2到第8秒", media(), mode="local")
    clip = next(s for s in p.pipeline if s.tool == "media.clip")
    assert clip.params["start"] == 2 and clip.params["end"] == 8


def test_normal_clip_intent_keeps_transcode() -> None:
    # 普通需求不应被误判成片段操作
    t = tools("压到50MB发微信，截3帧")
    assert any(x.endswith(".transcode") for x in t)
    assert "media.clip" not in t and "media.highlight" not in t


def test_gif_intent() -> None:
    p = build_fallback_plan("把这段视频做成gif动图", media(), mode="local")
    g = next((s for s in p.pipeline if s.tool == "media.gif"), None)
    assert g is not None and g.params["fps"] == 2


def test_frames_intent() -> None:
    p = build_fallback_plan("视频逐帧截图导出", media(), mode="local")
    f = next((s for s in p.pipeline if s.tool == "media.frames"), None)
    assert f is not None and f.params["fmt"] == "png"


def test_resize_intent() -> None:
    p = build_fallback_plan("缩放图片到800px", media(), mode="local")
    r = next((s for s in p.pipeline if s.tool == "media.resize"), None)
    assert r is not None and r.params["width"] == 800
