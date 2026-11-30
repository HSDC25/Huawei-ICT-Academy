"""格式转换（2026-11-28）：目标格式归一化、容器参数收口、remux 判定、意图识别。

覆盖四件容易回归的事：

1. `format` 必须活着穿过三层（规则引擎 → 计划净化 → 执行），
   历史上 planner 把 `container` 写死 mp4，任何格式诉求都会被静默丢掉；
2. `-movflags` / `-tag:v hvc1` 是 mp4 私有选项，换 mkv/mov 时必须摘掉，
   否则 ffmpeg 直接报未知选项，整单失败；
3. 仅换容器必须走 `-c copy`（不重编码），但一旦有水印/体积/分辨率诉求就不能走；
4. 意图识别只认「动词 + 格式名」，不能把"把 png 压到 50MB"里的源格式当目标格式。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.models import (
    IMAGE_OUTPUT_FORMATS,
    VIDEO_OUTPUT_FORMATS,
    MediaInfo,
    normalize_target_format,
)


@pytest.mark.parametrize("raw,expected", [
    ("png", "png"),
    ("PNG", "png"),
    (".webp", "webp"),
    ("jpeg", "jpg"),
    ("JPEG", "jpg"),
    ("  jpg  ", "jpg"),
])
def test_normalize_accepts_known_image_formats(raw: str, expected: str) -> None:
    assert normalize_target_format(raw, IMAGE_OUTPUT_FORMATS) == expected


@pytest.mark.parametrize("raw", ["", None, "mkv", "gif", "bmp", "mp4"])
def test_normalize_rejects_foreign_image_formats(raw) -> None:
    """图片白名单里没有的格式一律返回空串（= 保持源格式），不猜、不硬塞。"""
    assert normalize_target_format(raw, IMAGE_OUTPUT_FORMATS) == ""


@pytest.mark.parametrize("raw,expected", [
    ("mp4", "mp4"), ("MKV", "mkv"), ("matroska", "mkv"),
    ("quicktime", "mov"), ("m4v", "mp4"),
])
def test_normalize_video_aliases(raw: str, expected: str) -> None:
    assert normalize_target_format(raw, VIDEO_OUTPUT_FORMATS) == expected


def test_normalize_video_rejects_image_formats() -> None:
    assert normalize_target_format("webp", VIDEO_OUTPUT_FORMATS) == ""


# ── 计划净化层：format 必须保留 ────────────────────────────────────────────


def test_sanitize_transcode_keeps_image_format() -> None:
    from app.planner import _sanitize_params

    params = _sanitize_params("mpc.transcode", {"format": "webp"}, None)
    assert params["format"] == "webp"
    # 图片目标不该把 container 也改成 webp
    assert params["container"] == "mp4"


def test_sanitize_transcode_keeps_video_format() -> None:
    from app.planner import _sanitize_params

    params = _sanitize_params("mpc.transcode", {"format": "mkv"}, None)
    assert params["format"] == "mkv"
    assert params["container"] == "mkv"


def test_sanitize_transcode_drops_unknown_format() -> None:
    from app.planner import _sanitize_params

    params = _sanitize_params("mpc.transcode", {"format": "avi"}, None)
    assert params["format"] == ""
    assert params["container"] == "mp4"


# ── 容器专属参数收口 ──────────────────────────────────────────────────────


def _args(container: str) -> list[str]:
    from app.transcode_service import _build_transcode_args

    return _build_transcode_args(
        Path("in.mp4"), Path(f"out.{container}"),
        None, 30.0, 60.0,
        watermark_path=None, watermark_position="BottomRight", watermark_text="",
        width=1920, height=1080, is_hdr=False, color_meta={},
        preserve_hdr=True, target_height=0, wm_style="text",
        wm_opacity=1.0, wm_extra={}, container=container,
    )


def test_mp4_keeps_faststart() -> None:
    assert "+faststart" in _args("mp4")


@pytest.mark.parametrize("container", ["mov", "MOV"])
def test_mov_keeps_faststart(container: str) -> None:
    """mov 与 mp4 共用 movenc 复用器，movflags 是合法的。

    上一版把它和 mkv 一起摘掉，差点让 .mov 产物丢了 faststart 与 hvc1 标签。
    """
    assert "+faststart" in _args(container)


@pytest.mark.parametrize("container", ["mkv", "MKV"])
def test_mkv_drops_movflags(container: str) -> None:
    """matroska 复用器不认 -movflags；带上就是 "Option not found"。"""
    assert "+faststart" not in _args(container)


def test_hdr_hvc1_tag_mov_family_only() -> None:
    """hvc1 是 QuickTime/Safari 认 HEVC 的唯一依据，mp4/mov 必须有，mkv 必须没有。"""
    from app.transcode_service import _build_transcode_args

    common = dict(
        input_path=Path("in.mp4"), target_mb=None, duration=30.0, source_size_mb=60.0,
        width=3840, height=2160, is_hdr=True, color_meta={"color_transfer": "arib-std-b67"},
        preserve_hdr=True,
    )
    mp4 = _build_transcode_args(output_path=Path("o.mp4"), container="mp4", **common)
    mov = _build_transcode_args(output_path=Path("o.mov"), container="mov", **common)
    mkv = _build_transcode_args(output_path=Path("o.mkv"), container="mkv", **common)
    assert "hvc1" in mp4 and "hvc1" in mov
    assert "hvc1" not in mkv
    # 三种容器都必须是 10bit HEVC，别为了换容器把 HDR 丢了
    for args in (mp4, mov, mkv):
        assert "libx265" in args and "yuv420p10le" in args


# ── remux 判定 ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("container", ["mkv", "mov"])
def test_remux_allowed_for_pure_container_change(container: str) -> None:
    from app.transcode_service import _can_remux_container

    assert _can_remux_container(
        source_ext="mp4", container=container, transcode_params={},
        has_watermark=False, has_media_op=False,
    )


@pytest.mark.parametrize("kwargs", [
    {"transcode_params": {"max_size_mb": 50}},          # 要压体积 → 必须重编码
    {"transcode_params": {"resolution": "1080p"}},      # 要改分辨率 → 必须重编码
    {"has_watermark": True},                            # 要叠水印 → 必须重编码
    {"has_media_op": True},                             # 裁剪/GIF → 必须重编码
])
def test_remux_blocked_when_pixels_change(kwargs: dict) -> None:
    from app.transcode_service import _can_remux_container

    base = dict(source_ext="mp4", container="mkv", transcode_params={},
                has_watermark=False, has_media_op=False)
    base.update(kwargs)
    assert not _can_remux_container(**base)


def test_remux_blocked_when_container_unchanged() -> None:
    """同容器没有"换"这回事；该由调用方直接复用源文件。"""
    from app.transcode_service import _can_remux_container

    assert not _can_remux_container(
        source_ext="mp4", container="mp4", transcode_params={},
        has_watermark=False, has_media_op=False,
    )


# ── 规则引擎意图识别 ──────────────────────────────────────────────────────


@pytest.mark.parametrize("prompt,expected", [
    ("转成 MKV", "mkv"),
    ("把这个视频转成 mov 格式", "mov"),
    ("换成 MP4", "mp4"),
    ("导出为 MKV 容器", "mkv"),
])
def test_extract_video_target(prompt: str, expected: str) -> None:
    from app.fallback import _extract_target_format

    assert _extract_target_format(prompt, VIDEO_OUTPUT_FORMATS) == expected


@pytest.mark.parametrize("prompt,expected", [
    ("转成 webp", "webp"),
    ("换成 JPG 格式", "jpg"),
    ("保存为 png", "png"),
])
def test_extract_image_target(prompt: str, expected: str) -> None:
    from app.fallback import _extract_target_format

    assert _extract_target_format(prompt, IMAGE_OUTPUT_FORMATS) == expected


def test_extract_ignores_bare_format_word() -> None:
    """"把 png 压到 2MB"描述的是源格式，不是目标格式。"""
    from app.fallback import _extract_target_format

    assert _extract_target_format("把 png 压到 2MB", IMAGE_OUTPUT_FORMATS) == ""


def _video(**kw) -> MediaInfo:
    base = dict(kind="upload", upload_id="u" * 8, filename="a.mp4",
                content_type="video/mp4", size_mb=60.0, duration_seconds=30.0)
    base.update(kw)
    return MediaInfo(**base)


def test_fallback_video_target_sets_format_without_size() -> None:
    from app.fallback import build_fallback_plan

    plan = build_fallback_plan("转成 MKV", _video())
    step = next(s for s in plan.pipeline if s.tool.endswith(".transcode"))
    assert step.params["format"] == "mkv"
    # 关键是别顺手塞体积：一旦有 max_size_mb，后端就会放弃流拷贝去重编码
    assert not step.params.get("max_size_mb")
    assert "MKV" in plan.title


def test_fallback_video_same_container_is_noop() -> None:
    from app.fallback import build_fallback_plan

    plan = build_fallback_plan("转成 mp4", _video())
    step = next(s for s in plan.pipeline if s.tool.endswith(".transcode"))
    assert step.params["format"] == ""


def test_fallback_image_conversion_adds_step() -> None:
    from app.fallback import build_fallback_plan

    plan = build_fallback_plan(
        "转成 webp",
        MediaInfo(kind="image", upload_id="u" * 8, filename="a.png",
                  content_type="image/png", size_mb=1.0, is_image=True),
    )
    step = next(s for s in plan.pipeline if s.tool.endswith(".transcode"))
    assert step.params["format"] == "webp"
    assert plan.title == "图片格式转换"


def test_fallback_image_same_format_warns_instead_of_reencoding() -> None:
    from app.fallback import build_fallback_plan

    plan = build_fallback_plan(
        "转成 png",
        MediaInfo(kind="image", upload_id="u" * 8, filename="a.png",
                  content_type="image/png", size_mb=1.0, is_image=True),
    )
    assert not any(s.tool.endswith(".transcode") for s in plan.pipeline)
    assert any("已经是 PNG" in w for w in plan.warnings)


def test_remux_blocked_when_codec_changes() -> None:
    """换编码器（如 av1→h264）无法用 -c copy 实现，必须重编码。"""
    from app.transcode_service import _can_remux_container

    assert not _can_remux_container(
        source_ext="mp4", container="mkv", transcode_params={},
        has_watermark=False, has_media_op=False, codec_change=True,
    )


@pytest.mark.parametrize("raw,expected", [
    ("h265", "hevc"), ("x265", "hevc"), ("x264", "h264"),
    ("AVC", "h264"), ("AV1", "av1"), ("hevc", "hevc"), ("", ""),
])
def test_norm_codec_aliases(raw: str, expected: str) -> None:
    from app.transcode_service import _norm_codec
    assert _norm_codec(raw) == expected


# ── 显式换编码器模型（2026-12）：codec 默认空=保持源编码 ──────────────────


@pytest.mark.parametrize("text,expected", [
    ("把MOV的AV1视频转成h264", "h264"),
    ("转成H.265", "hevc"),
    ("改成AV1编码", "av1"),
    ("换编码器为h264", "h264"),
    ("输出为h264", "h264"),
    ("转成mkv格式", ""),
    ("压缩到50MB", ""),
    ("裁剪第3到第5秒", ""),
])
def test_detect_requested_codec(text, expected):
    from app.fallback import _detect_requested_codec
    assert _detect_requested_codec(text) == expected


@pytest.mark.parametrize("raw,expected", [
    ("H.265", "hevc"), ("h264", "h264"), ("avc", "h264"),
    ("AV1", "av1"), ("", ""), ("mp4", ""),
])
def test_normalize_target_codec(raw, expected):
    from app.models import normalize_target_codec
    assert normalize_target_codec(raw) == expected
