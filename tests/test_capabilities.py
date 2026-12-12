"""功能支持对照表：单一来源、显式回执、文档同步。

2026-12-12 用户反馈：「不支持的功能没有明确的返回」「似乎没有一份完整的功能支持对照表」。
本文件锁定三件事：
1. `app/capabilities.py` 的表与 `docs/FEATURE_SUPPORT.md` 逐字节一致（文档不会各说各话）；
2. 表里的数字与真实常量一致（不是手抄的过期值）；
3. 计划期对「点名了但做不到」的诉求必须给出结构化回执，而不是静默丢弃或静默降级。

按 AGENTS.md 的门禁纪律：行为用真实调用验证，源码字符串断言只作接线补充。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import capabilities
from app.fallback import build_fallback_plan
from app.models import MediaInfo
from app.planner import MAX_WATERMARKS, normalize_plan

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "FEATURE_SUPPORT.md"


def _video() -> MediaInfo:
    return MediaInfo(kind="upload", upload_id="u1", filename="a.mp4", duration_seconds=30)


# ── 表本身 ────────────────────────────────────────────────────────────────

def test_capability_keys_are_unique_and_statuses_known() -> None:
    keys = [cap.key for cap in capabilities.CAPABILITIES]
    assert len(keys) == len(set(keys)), keys
    for cap in capabilities.CAPABILITIES:
        assert cap.status in capabilities._STATUS_LABEL, cap
        assert cap.source in ("video", "image", "any"), cap
        # 不支持的条目必须写清为什么，否则用户只看到一句"不支持"
        if cap.status == capabilities.UNSUPPORTED:
            assert cap.reason, cap
        if cap.status == capabilities.CONDITIONAL:
            assert cap.reason, cap


def test_doc_matches_generated_markdown() -> None:
    """docs/FEATURE_SUPPORT.md 必须与 markdown() 逐字节一致。

    改了能力边界却忘了重新生成文档，这条会红——这正是"文档说支持、页面说做不到"的来源。
    """
    assert DOC.exists(), "缺少 docs/FEATURE_SUPPORT.md"
    assert DOC.read_text(encoding="utf-8") == capabilities.markdown()


def test_table_numbers_match_real_constants() -> None:
    from app.limits import GIF_MAX_COUNT, GIF_MAX_LENGTH, IMAGE_MAX_MB
    from app.models import IMAGE_OUTPUT_FORMATS, TARGET_CODECS, VIDEO_OUTPUT_FORMATS

    cap = capabilities.get("watermark.multi")
    assert cap is not None and str(MAX_WATERMARKS) in cap.detail

    cap = capabilities.get("image.gif")
    assert cap is not None
    assert str(GIF_MAX_COUNT) in cap.detail and str(GIF_MAX_LENGTH) in cap.detail

    cap = capabilities.get("platform.upload")
    assert cap is not None and str(IMAGE_MAX_MB) in cap.detail

    cap = capabilities.get("transcode.container")
    assert cap is not None
    for fmt in VIDEO_OUTPUT_FORMATS:
        assert fmt.upper() in cap.detail

    cap = capabilities.get("transcode.codec")
    assert cap is not None
    for codec in TARGET_CODECS:
        assert codec.upper() in cap.detail

    cap = capabilities.get("image.format")
    assert cap is not None
    for fmt in IMAGE_OUTPUT_FORMATS:
        assert fmt.upper() in cap.detail


def test_capabilities_endpoint_serves_the_same_table() -> None:
    from app.main import app

    with TestClient(app) as client:
        resp = client.get("/api/capabilities")
    assert resp.status_code == 200
    body = resp.json()
    assert body["capabilities"] == [capabilities.asdict(c) for c in capabilities.CAPABILITIES]
    assert body["counts"][capabilities.UNSUPPORTED] > 0


# ── 计划期：点名了但做不到 ────────────────────────────────────────────────

@pytest.mark.parametrize("prompt, key", [
    ("把视频转成 webm", "platform.webm_output"),
    ("导出 AVI 格式", "platform.webm_output"),
    ("帮我提取字幕", "platform.subtitle"),
    ("做一下视频指纹比对", "platform.fingerprint"),
    ("先帮我内容审核一下", "platform.moderation"),
    ("转码中途取消任务", "platform.cancel"),
    ("把源文件删除掉", "platform.delete"),
    ("把画面里的水印去掉", "watermark.remove"),
    ("给这个视频加隐形水印", "watermark.invisible"),
])
def test_unsupported_request_is_reported(prompt: str, key: str) -> None:
    plan = build_fallback_plan(prompt, _video(), mode="local")
    keys = [item.key for item in plan.unsupported]
    assert key in keys, (prompt, keys)
    entry = next(item for item in plan.unsupported if item.key == key)
    assert entry.reason, entry


@pytest.mark.parametrize("prompt", [
    "把 avi 转成 mp4",          # WebM/AVI 作为输入是支持的
    "webm 转成 mp4",
    "转成 MKV 格式",
    "压缩到 10MB 并加文字水印",
    "给这张图片加隐形水印",      # 隐形水印对图片是支持的
    "把这段视频做成 gif 动图",
    "剪出精彩片段",
])
def test_supported_request_is_not_flagged(prompt: str) -> None:
    """误报比漏报更糟：把支持的能力说成不支持，用户会以为功能坏了。"""
    plan = build_fallback_plan(prompt, _video(), mode="local")
    assert plan.unsupported == [], (prompt, plan.unsupported)


def test_unknown_tool_is_reported_not_silently_dropped() -> None:
    raw = {"pipeline": [
        {"tool": "video.inspect", "params": {}},
        {"tool": "local.transcode", "params": {}},
        {"tool": "made.up.tool", "params": {}},
        {"tool": "local.report", "params": {}},
    ]}
    plan = normalize_plan(raw, "随便做点什么", _video(), mode="local")
    assert [s.tool for s in plan.pipeline] == [
        "video.inspect", "local.transcode", "local.report",
    ]
    assert any("made.up.tool" in item.requested for item in plan.unsupported), plan.unsupported


def test_illegal_params_are_reported_not_silently_defaulted() -> None:
    """「转成 AVI」以前会被静默降级成「保持源格式」，用户看到的仍是「已完成」。"""
    raw = {"pipeline": [
        {"tool": "video.inspect", "params": {}},
        {"tool": "local.transcode", "params": {
            "format": "avi", "codec": "vp9", "resolution": "4k",
        }},
        {"tool": "local.report", "params": {}},
    ]}
    plan = normalize_plan(raw, "转成 avi", _video(), mode="local")
    transcode = next(s for s in plan.pipeline if s.tool == "local.transcode")
    assert transcode.params["format"] == ""
    assert transcode.params["codec"] == ""
    assert transcode.params["resolution"] == "source"
    reasons = " ".join(item.reason for item in plan.unsupported)
    assert "目标格式" in reasons and "avi" in reasons
    assert "目标编码器" in reasons and "vp9" in reasons
    assert "目标分辨率" in reasons and "4k" in reasons


def test_over_limit_watermarks_are_reported() -> None:
    pipeline = [{"tool": "video.inspect", "params": {}}]
    positions = ["BottomRight", "TopRight", "BottomLeft", "TopLeft", "Center",
                 "CenterScroll", "Scroll", "BottomRight"]
    styles = ["text", "text", "text", "text", "text", "text", "text", "tiled"]
    for pos, style in zip(positions, styles, strict=True):
        pipeline.append({"tool": "local.watermark",
                         "params": {"position": pos, "style": style, "text": "x"}})
    pipeline.append({"tool": "local.report", "params": {}})
    plan = normalize_plan({"pipeline": pipeline}, "加很多水印", _video(), mode="local")
    wm = [s for s in plan.pipeline if s.tool == "local.watermark"]
    assert len(wm) == MAX_WATERMARKS
    assert any("最多" in item.reason and "水印" in item.reason for item in plan.unsupported), plan.unsupported
