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
    step = _wm_step("右下角加 BUKAOPU 文字水印")
    assert step is not None
    assert step.params["style"] == "text"
    assert step.params["position"] == "BottomRight"
    assert step.params["text"] == "BUKAOPU"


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
    assert step.params["opacity"] == 0.22
    assert step.params["angle"] == 45
    assert step.params["spacing"] == 24


def test_invisible_watermark_has_warning() -> None:
    step = _wm_step("加隐形水印")
    assert step is not None
    assert step.params["style"] == "invisible"
    assert step.params["opacity"] == 0.08
    plan = build_fallback_plan("加隐形水印", media())
    # 口径已从"弱可见图案、不可提取"改为"DWT-DCT 盲水印、可提取"
    assert any("DWT-DCT" in w for w in plan.warnings), plan.warnings


def test_invisible_watermark_warns_video_is_unsupported() -> None:
    """视频 + 隐形水印要在计划阶段就告知做不到，而不是跑完才发现没加水印。"""
    plan = build_fallback_plan("给这个视频加隐形水印", media())
    assert any("仅支持图片" in w for w in plan.warnings), plan.warnings


def test_invisible_watermark_does_not_warn_for_image() -> None:
    image = MediaInfo(kind="image", upload_id="img" + "0" * 13, filename="solo.png",
                      content_type="image/png", width=1600, height=900, codec="png",
                      probe_status="image", is_image=True)
    plan = build_fallback_plan("给这张图片加隐形水印", image)
    assert not any("仅支持图片" in w for w in plan.warnings), plan.warnings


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


# --- 2026-11-20 回归：纯截图/逐帧不得被误加水印 ---
NO_WATERMARK_PROMPTS = [
    "逐帧截图",
    "提取全部帧",
    "把视频逐帧导出",
    "完整逐帧",
    "截 3 张封面",
    "裁剪第 2 到第 8 秒",
    "剪出高光片段",
    "压缩到 50MB 发微信",
]


def test_pure_media_intent_has_no_watermark() -> None:
    """未提水印的需求一律不得注入水印步骤。"""
    for prompt in NO_WATERMARK_PROMPTS:
        step = _wm_step(prompt)
        assert step is None, f"{prompt!r} 被误加水印: {step.params if step else None}"


def test_explicit_negative_watermark_intent() -> None:
    """明确否定水印时也不得注入（连‘不要水印’都不能反向加上）。"""
    for prompt in [
        "逐帧截图，不要水印",
        "截封面，无需水印",
        "导出逐帧图，去掉水印",
        "压缩视频，移除水印",
        "截 3 张，不加水印",
        "frames, no watermark",
    ]:
        step = _wm_step(prompt)
        assert step is None, f"{prompt!r} 被误加水印: {step.params if step else None}"


def test_watermark_intent_without_text_uses_default() -> None:
    """确有水印意图但没给文字时，才回退到默认水印文字。"""
    step = _wm_step("给视频加个水印")
    assert step is not None
    assert step.params["text"] == "靠谱的不靠谱工坊"


def test_llm_hallucinated_watermark_is_stripped() -> None:
    """LLM 幻觉出水印步骤但用户没要求时，normalize_plan 必须剥掉。"""
    raw = {
        "plan": {
            "title": "逐帧",
            "summary": "逐帧截图",
            "preset": "custom",
            "confidence": 0.8,
            "pipeline": [
                {"tool": "video.inspect", "title": "读", "description": "", "params": {}},
                {"tool": "mpc.watermark", "title": "水印", "description": "",
                 "params": {"text": "靠谱的不靠谱工坊", "position": "BottomRight", "style": "text"}},
                {"tool": "mpc.thumbnail", "title": "截帧", "description": "",
                 "params": {"count": 120, "format": "jpg", "max_length": 1920}},
                {"tool": "mpc.report", "title": "报告", "description": "", "params": {}},
            ],
            "warnings": [],
            "assumptions": [],
        }
    }
    for prompt in ("逐帧截图", "截 3 张封面", "逐帧截图，不要水印"):
        step = _wm_step(prompt, raw=raw)
        assert step is None, f"{prompt!r}: LLM 幻觉的水印未被剥掉"

    # 用户明确要水印时，同样的 LLM 计划应保留水印步骤
    step = _wm_step("给视频加上靠谱工坊水印", raw=raw)
    assert step is not None, "明确要水印时不应被剥掉"


def _img_media() -> MediaInfo:
    return MediaInfo(kind="image", upload_id="img" + "0" * 13, filename="solo.png",
                     content_type="image/png", width=4096, height=4096, codec="png")


def _wm_steps(prompt: str) -> list:
    plan = build_fallback_plan(prompt, _img_media())
    return [s for s in plan.pipeline if s.tool.endswith(".watermark")]


def test_invisible_has_two_tiers_with_clear_labels() -> None:
    """隐形水印两档：只报"隐形水印"给护画质，点名抗压缩才给抗压缩档。

    用户 2026-11-24 的要求是"给用户两个选择，一个有点损伤画面但抗压缩强，
    一个不损伤画面，命名标注清楚" —— 所以默认必须是护画质，不能在用户只说
    "隐形水印"时擅自给一张有色斑的图。
    """
    clean = _wm_steps("加隐形水印")
    assert [s.params["style"] for s in clean] == ["invisible"]

    robust = _wm_steps("加隐形水印，要抗压缩的")
    assert [s.params["style"] for s in robust] == ["invisible_robust"]

    both = _wm_steps("隐形水印两个都来一份，一个抗压缩一个护画质")
    assert [s.params["style"] for s in both] == ["invisible", "invisible_robust"]


def test_invisible_tiers_have_distinct_warnings() -> None:
    """两档的代价要写在告警里：不写清楚用户没法选。"""
    clean_plan = build_fallback_plan("加隐形水印", _img_media())
    robust_plan = build_fallback_plan("加隐形水印，要抗压缩", _img_media())
    assert any("护画质档" in w for w in clean_plan.warnings), clean_plan.warnings
    assert any("抗压缩档" in w and "色斑" in w for w in robust_plan.warnings), robust_plan.warnings


def test_planner_prefers_robust_tier_without_dropping_it() -> None:
    """说"抗压缩"时不要把两档都塞进计划（否则白多一张图）。"""
    from app.planner import _implied_watermark_styles

    assert _implied_watermark_styles("加隐形水印，要抗压缩") == ["invisible_robust"]
    assert _implied_watermark_styles("加隐形水印") == ["invisible"]
    assert "invisible" in _implied_watermark_styles("隐形水印两个都来一份，一个抗压缩")
