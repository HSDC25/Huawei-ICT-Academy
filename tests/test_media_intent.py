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


# ── 音频提取意图：只认"另存一份音频"，不认"音频用某编码" ──────────────
def test_audio_extract_intent() -> None:
    p = build_fallback_plan("把这段视频提取音频", media(), mode="local")
    a = next((s for s in p.pipeline if s.tool == "media.audio"), None)
    assert a is not None and a.params["format"] == "mp3"


def test_audio_extract_respects_requested_format() -> None:
    p = build_fallback_plan("导出音频为 FLAC", media(), mode="local")
    a = next(s for s in p.pipeline if s.tool == "media.audio")
    assert a.params["format"] == "flac"


def test_codec_mention_is_not_audio_extraction() -> None:
    """「音频用 AAC / 音轨保持 MP3」是转码参数，不是"只要音频"。"""
    for prompt in (
        "把视频转成 MP4，音频用 AAC",
        "转成 MKV，音轨保持 MP3",
        "转成 MOV，视频编码 H264，音频 AAC",
    ):
        t = tools(prompt)
        assert "media.audio" not in t, prompt
        assert any(x.endswith(".transcode") for x in t), prompt


def test_video_conversion_plus_audio_extraction() -> None:
    t = tools("把视频转成 MP4 并提取 MP3")
    assert any(x.endswith(".transcode") for x in t)
    assert "media.audio" in t


def test_audio_extraction_plus_compression() -> None:
    t = tools("提取 MP3 并压到 50MB")
    assert any(x.endswith(".transcode") for x in t)
    assert "media.audio" in t


# ── 组合诉求：片段不再短路丢弃同一句里的其它要求 ──────────────────────
def test_clip_plus_audio_extraction_composes() -> None:
    t = tools("裁剪第5到第12秒并提取MP3")
    assert "media.clip" in t and "media.audio" in t


def test_clip_plus_compression_composes() -> None:
    t = tools("裁剪第5到第12秒并压到20MB")
    assert "media.clip" in t
    assert any(x.endswith(".transcode") for x in t)


def test_composite_plan_no_longer_warns_about_dropped_intents() -> None:
    p = build_fallback_plan("裁剪第5到第12秒并压到20MB", media(), mode="local")
    assert not any("未被包含" in w for w in p.warnings), p.warnings


def test_frames_request_does_not_duplicate_thumbnail() -> None:
    """「逐帧截图」已由 media.frames 覆盖，不能再挂一个 thumbnail 产出重复图集。"""
    t = tools("视频逐帧截图导出")
    assert "media.frames" in t
    assert not any(x.endswith(".thumbnail") for x in t)


def test_frames_plus_compression_keeps_both() -> None:
    t = tools("逐帧截图并压到 20MB")
    assert "media.frames" in t
    assert any(x.endswith(".transcode") for x in t)
