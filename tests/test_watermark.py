"""图片水印 / 全屏斜纹 / 隐形弱可见水印的意图解析单测。"""
from __future__ import annotations

from app.fallback import build_fallback_plan
from app.models import MediaInfo
from app.planner import normalize_plan


def media() -> MediaInfo:
    return MediaInfo(
        kind="upload",
        upload_id="a" * 16,
        filename="clip.mp4",
        size_mb=86.0,
        duration_seconds=24.0,
        width=1920,
        height=1080,
        codec="h264",
        preview_url="/api/uploads/" + "a" * 16 + "/content",
        probe_status="ok",
    )


def _wm_step(prompt: str, mode: str = "mpc", raw: dict | None = None):
    if raw is not None:
        plan = normalize_plan(raw, prompt, media(), mode=mode)
    else:
        plan = build_fallback_plan(prompt, media(), mode=mode)
    return next((s for s in plan.pipeline if s.tool.endswith(".watermark")), None)


def test_text_watermark_default_style() -> None:
    step = _wm_step("右下角加 YANLINK 文字水印")
    assert step is not None
    assert step.params["style"] == "text"
    assert step.params["position"] == "BottomRight"
    assert step.params["text"] == "YANLINK"


def test_image_watermark_extracts_upload_id() -> None:
    step = _wm_step("加图片水印，素材 upload_id=abcdef0123456789 logo.png")
    assert step is not None
    assert step.params["style"] == "image"
    assert step.params["image_upload_id"] == "abcdef0123456789"
    assert step.params["image_filename"] == "logo.png"


def test_tiled_watermark_params() -> None:
    step = _wm_step("叠加全屏斜纹水印")
    assert step is not None
    assert step.params["style"] == "tiled"
    assert step.params["opacity"] == 0.35
    assert step.params["angle"] == 45
    assert step.params["spacing"] == 24


def test_invisible_watermark_has_warning() -> None:
    step = _wm_step("加隐形水印")
    assert step is not None
    assert step.params["style"] == "invisible"
    assert step.params["opacity"] == 0.08
    plan = build_fallback_plan("加隐形水印", media())
    assert any("不具备防提取能力" in w for w in plan.warnings)


def test_scroll_position_reused_for_image() -> None:
    step = _wm_step("滚动图片水印，素材 upload_id=abcdef0123456789")
    assert step is not None
    assert step.params["style"] == "image"
    assert step.params["position"] == "Scroll"


def test_llm_style_override_from_prompt() -> None:
    """LLM 返回 style=text 时，prompt 的图片/斜纹/隐形意图应覆盖它。"""
    raw = {
        "plan": {
            "pipeline": [
                {"tool": "video.inspect", "title": "读", "description": "", "params": {}},
                {"tool": "mpc.watermark", "title": "水印", "description": "",
                 "params": {"text": "x", "position": "BottomRight", "style": "text"}},
                {"tool": "mpc.report", "title": "报告", "description": "", "params": {}},
            ]
        }
    }
    for prompt, expected in [
        ("加图片水印 素材 abcdef0123456789", "image"),
        ("全屏斜纹水印", "tiled"),
        ("加隐形水印", "invisible"),
    ]:
        step = _wm_step(prompt, raw=raw)
        assert step is not None and step.params["style"] == expected, (prompt, step.params if step else None)


def test_injected_asset_prompt_parsed() -> None:
    """前端注入的「图片水印素材 upload_id=... filename=...」应被正确解析。"""
    prompt = "压到 50MB 发微信 图片水印素材 upload_id=abcdef0123456789 filename=logo.png"
    step = _wm_step(prompt)
    assert step is not None
    assert step.params["style"] == "image"
    assert step.params["image_upload_id"] == "abcdef0123456789"
