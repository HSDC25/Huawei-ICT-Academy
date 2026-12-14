"""前端示例语句必须真的命中对应能力（2026-12-13）。

背景：示例「按最大边 1280 缩放」原先只是碰巧等于默认宽度 1280（换成 1600 就被吞），
用户在演示里手输「帮我截图出你认为的最精彩的部分」只拿到 3 帧封面——示例看起来对、
实际没命中。这里从 static/index.html 真实读出全部 data-prompt，逐条调规则引擎验行为；
新增示例没登记预期能力会直接失败，避免"看起来对"再次发生。
"""
from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.fallback import _extract_clip_range, build_fallback_plan
from app.main import app
from app.models import MediaInfo

INDEX_HTML = Path(__file__).resolve().parents[1] / "static" / "index.html"
STARTER_RE = re.compile(r'data-media="(video|image)"\s+data-prompt="([^"]+)"')

client = TestClient(app)


def video() -> MediaInfo:
    return MediaInfo(
        kind="upload", upload_id="v" * 16, filename="demo.mp4", content_type="video/mp4",
        size_bytes=104857600, size_mb=100.0, duration_seconds=60.0,
        width=1920, height=1080, codec="h264", probe_status="ok",
    )


def image() -> MediaInfo:
    return MediaInfo(
        kind="image", upload_id="i" * 16, filename="logo.png", content_type="image/png",
        size_bytes=1048576, size_mb=1.0, width=800, height=600, probe_status="image",
    )


# prompt → 必须出现的工具后缀；None 表示"源已是该格式，应给出说明而不是空跑一步"
EXPECTED: dict[str, set[str] | None] = {
    "压到 50MB 发微信，右下角加 靠谱工坊 水印，截 3 帧封面": {"transcode", "watermark", "thumbnail"},
    "转成 4K 超清版，右上角加「不靠谱队」水印，截 2 帧封面，用于官网首屏": {"transcode", "watermark", "thumbnail"},
    "做一个 1080p 高清版，截 4 帧封面，适合校园公众号排版": {"transcode", "thumbnail"},
    "每 2 帧截一张，覆盖整个视频": {"thumbnail"},
    "每 5 秒截一张，覆盖整个视频": {"thumbnail"},
    "完整逐帧截图，截取整个视频": {"frames"},
    "剪出最精彩的片段": {"highlight"},
    "裁剪第 5 秒到第 15 秒": {"clip"},
    "把第 5 秒到第 15 秒做成 GIF": {"gif"},
    "提取 MP3 音频": {"audio"},
    "右下角加 BUKAOPU 文字水印，截 3 帧封面": {"transcode", "watermark", "thumbnail"},
    "加图片水印，放在右下角，截 3 帧封面 (先上传图片水印素材)": {"watermark"},
    "叠加全屏斜纹水印，截 3 帧封面": {"watermark"},
    "转成 MKV": {"transcode"},
    "转成 MOV 格式": {"transcode"},
    "转成 MP4 格式": {"transcode"},
    "缩放到 800 像素宽": {"resize"},
    "按最大边 1280 缩放": {"resize"},
    "右下角加 BUKAOPU 文字水印": {"watermark"},
    "加图片水印，放在右下角 (先上传图片水印素材)": {"watermark"},
    "叠加全屏斜纹水印": {"watermark"},
    "叠加隐形水印": {"watermark"},
    "转成 PNG 格式": None,
    "转成 JPG 格式": {"transcode"},
    "转成 WebP": {"transcode"},
}


def _starters() -> list[tuple[str, str]]:
    return STARTER_RE.findall(INDEX_HTML.read_text(encoding="utf-8"))


def _step(plan, suffix: str):
    return next((s for s in plan.pipeline if s.tool.rsplit(".", 1)[-1] == suffix), None)


def test_every_starter_prompt_is_registered() -> None:
    """index.html 里的示例必须都在 EXPECTED 里登记过。"""
    missing = [p for _, p in _starters() if p not in EXPECTED]
    assert not missing, f"新增示例未登记预期能力：{missing}"


def test_every_registered_prompt_is_still_in_page() -> None:
    """EXPECTED 里不能留已下线的示例（否则门禁会慢慢变成空转）。"""
    on_page = {p for _, p in _starters()}
    stale = [p for p in EXPECTED if p not in on_page]
    assert not stale, f"已不在页面上的示例仍留在门禁里：{stale}"


def test_starters_hit_expected_capabilities() -> None:
    for kind, prompt in _starters():
        plan = build_fallback_plan(prompt, image() if kind == "image" else video(), mode="local")
        tools = {s.tool.rsplit(".", 1)[-1] for s in plan.pipeline}
        expected = EXPECTED[prompt]
        if expected is None:
            # 源已是目标格式：不重编码，但必须如实说明，不能静默空跑。
            assert tools <= {"inspect", "report"}, prompt
            assert any("已经是" in w for w in plan.warnings), prompt
            continue
        assert expected <= tools, f"{prompt} 期望 {expected}，实际 {tools}"


# ── 最大边缩放：数字不能被吞，且不能把图放大 ─────────────────────────────
def test_max_side_phrases_use_max_length() -> None:
    for prompt in ("按最大边 1280 缩放", "按最大边 1600 缩放", "最长边 1600 缩放", "长边不超过 1600"):
        plan = build_fallback_plan(prompt, image(), mode="local")
        r = _step(plan, "resize")
        assert r is not None, prompt
        assert r.params["max_length"] == int(re.search(r"(\d{3,4})", prompt).group(1)), prompt
        assert r.params["width"] == 0, prompt


def test_width_phrases_use_width() -> None:
    for prompt in ("缩放到 800 像素宽", "宽度缩放到 1600", "缩放到 1600"):
        plan = build_fallback_plan(prompt, image(), mode="local")
        r = _step(plan, "resize")
        assert r is not None, prompt
        assert r.params["width"] == int(re.search(r"(\d{3,4})", prompt).group(1)), prompt
        assert r.params["max_length"] == 0, prompt


def test_resolution_and_size_are_not_pixels() -> None:
    """「缩放到 1080p」「缩小到 500KB」里的数字不是像素尺寸，不能当宽度用。"""
    for prompt in ("缩放到 1080p", "缩小到 500KB"):
        plan = build_fallback_plan(prompt, image(), mode="local")
        r = _step(plan, "resize")
        assert r is not None, prompt
        assert r.params["width"] not in (1080, 500), prompt
        assert r.params["max_length"] == 0, prompt


# ── 时间窗：空格不能吃掉整句 ─────────────────────────────────────────────
def test_clip_range_tolerates_spaces_after_di() -> None:
    assert _extract_clip_range("裁剪第 5 秒到第 15 秒") == (5.0, 15.0)
    assert _extract_clip_range("截取第 5 秒到第 15 秒") == (5.0, 15.0)
    assert _extract_clip_range("裁剪第5秒到第15秒") == (5.0, 15.0)
    assert _extract_clip_range("裁剪第 5 秒到 15 秒") == (5.0, 15.0)


def test_clip_range_still_needs_a_clip_verb() -> None:
    assert _extract_clip_range("把第5秒到第15秒做成GIF") is None
    assert _extract_clip_range("每 5 秒截一张") is None


def test_gif_uses_time_window_when_no_clip_verb() -> None:
    plan = build_fallback_plan("把第 5 秒到第 15 秒做成 GIF", video(), mode="local")
    g = _step(plan, "gif")
    assert g is not None
    assert g.params["start"] == 5.0
    assert g.params["frames"] == 20  # 10 秒 × 2 帧/秒
    assert _step(plan, "clip") is None


def test_gif_after_clip_starts_at_zero() -> None:
    """有剪辑动词时时间窗由 clip 接走，GIF 基于片段做，不能再叠一次偏移。"""
    plan = build_fallback_plan("裁剪第5秒到第15秒做成GIF", video(), mode="local")
    clip = _step(plan, "clip")
    g = _step(plan, "gif")
    assert clip is not None and clip.params["start"] == 5.0 and clip.params["end"] == 15.0
    assert g is not None and g.params["start"] == 0


def test_long_gif_window_is_capped_with_warning() -> None:
    plan = build_fallback_plan("把第 0 秒到第 120 秒做成 GIF", video(), mode="local")
    g = _step(plan, "gif")
    assert g is not None and g.params["frames"] == 60
    assert any("30 秒上限" in w for w in plan.warnings), plan.warnings


# ── 精彩片段：说法不能只认那几个动词 ─────────────────────────────────────
def test_highlight_phrasings_hit_highlight() -> None:
    for prompt in (
        "帮我截图出你认为的最精彩的部分",
        "截图出最精彩的部分",
        "把最精彩的部分截图出来",
        "帮我找出最精彩的部分",
        "自动找出精彩镜头",
        "剪出最精彩的片段",
        "提取高光片段",
    ):
        plan = build_fallback_plan(prompt, video(), mode="local")
        assert _step(plan, "highlight") is not None, prompt


def test_descriptive_highlight_does_not_short_circuit() -> None:
    """P0-1 回归：「高光录像」是描述素材，不是要剪片段，常规链必须保住。"""
    plan = build_fallback_plan("高光录像压到2MB加水印截封面", video(), mode="local")
    tools = {s.tool.rsplit(".", 1)[-1] for s in plan.pipeline}
    assert "highlight" not in tools and "clip" not in tools
    assert {"transcode", "watermark", "thumbnail"} <= tools
    assert any("精彩片段" in w for w in plan.warnings), plan.warnings


def test_unrecognized_highlight_warns_instead_of_silence() -> None:
    plan = build_fallback_plan("高光", video(), mode="local")
    assert _step(plan, "highlight") is None
    assert any("没有识别出片段裁剪动作" in w for w in plan.warnings), plan.warnings


# ── 端到端：规则引擎必须真的被选中（否则 LLM 一介入行为又变了）──────────
def test_api_routes_superlative_highlight_to_rule_engine() -> None:
    """「最精彩镜头」不含「最精彩的」，端点仍必须选中规则引擎（否则 LLM 一介入行为又变了）。"""
    resp = client.post(
        "/api/plans",
        json={"prompt": "把最精彩镜头截图出来", "media": video().model_dump()},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "规则引擎" in body["planner"]["reason"], body["planner"]
    assert any(s["tool"] == "media.highlight" for s in body["plan"]["pipeline"]), body["plan"]
