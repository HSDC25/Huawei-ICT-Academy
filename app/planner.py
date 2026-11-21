from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .fallback import _extract_watermark, build_fallback_plan
from .models import ActionStep, AgentPlan, MediaInfo


def plan_fingerprint(upload_id: str, plan: dict[str, Any]) -> str:
    """请求幂等指纹：同一 upload_id + 同一份规范化计划 => 同一指纹。

    用于转码去重（在飞/已完成）与输出命名空间隔离，避免并发重复提交互相覆盖。
    """
    raw = json.dumps(plan or {}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(f"{upload_id}|{raw}".encode("utf-8")).hexdigest()

MPC_TOOLS = {
    "video.inspect",
    "media.clip",
    "media.highlight",
    "media.gif",
    "media.frames",
    "media.resize",
    "mpc.transcode",
    "mpc.watermark",
    "mpc.thumbnail",
    "mpc.report",
}
LOCAL_TOOLS = {
    "video.inspect",
    "media.clip",
    "media.highlight",
    "media.gif",
    "media.frames",
    "media.resize",
    "local.transcode",
    "local.watermark",
    "local.thumbnail",
    "local.report",
}
ALLOWED_TOOLS = MPC_TOOLS | LOCAL_TOOLS
POSITIONS = {"BottomRight", "TopRight", "BottomLeft", "TopLeft", "Center", "Scroll", "CenterScroll"}
RESOLUTIONS = {"source", "2160p", "1080p", "720p", "480p"}
# 截图产出格式：jpg（默认，8bit SDR，任何设备可打开）/ hdr（额外产出 10bit HDR 主文件）
THUMB_FORMATS = {"jpg", "hdr"}
WM_STYLES = {"text", "image", "tiled", "invisible"}


_JSON_ESCAPES = set('"\\/bfnrt')


def _repair_json(text: str) -> str:
    """修复模型常见的不规范 JSON：字符串内原始控制字符转义、非法反斜杠加倍。"""
    out: list[str] = []
    in_string = False
    i = 0
    while i < len(text):
        ch = text[i]
        if not in_string:
            out.append(ch)
            if ch == '"':
                in_string = True
            i += 1
            continue
        if ch == '"':
            out.append(ch)
            in_string = False
            i += 1
            continue
        if ch == "\\":
            nxt = text[i + 1] if i + 1 < len(text) else ""
            if not nxt:
                out.append("\\\\")
                i += 1
                continue
            if nxt == "u":
                digits = text[i + 2 : i + 6]
                if re.fullmatch(r"[0-9a-fA-F]{4}", digits or ""):
                    out.append("\\u" + digits)
                    i += 6
                    continue
            if nxt in _JSON_ESCAPES:
                out.append("\\" + nxt)
                i += 2
                continue
            out.append("\\\\")
            i += 1
            continue
        code = ord(ch)
        if code <= 0x1F:
            mapping = {"\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
            out.append(mapping.get(ch, f"\\u{code:04x}"))
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def extract_json_object(text: str) -> dict[str, Any] | None:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return None
    candidate = cleaned[start : end + 1]
    try:
        value = json.loads(candidate)
    except (json.JSONDecodeError, ValueError):
        repaired = _repair_json(candidate)
        if repaired == candidate:
            return None
        try:
            value = json.loads(repaired)
        except (json.JSONDecodeError, ValueError):
            return None
    return value if isinstance(value, dict) else None


def _safe_text(value: Any, default: str, limit: int) -> str:
    if not isinstance(value, str):
        return default
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value).strip()
    return text[:limit] or default


def _safe_string_list(value: Any, limit: int = 6) -> list[str]:
    if not isinstance(value, list):
        return []
    output: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip():
            text = item.strip()[:180]
            if text not in output:
                output.append(text)
        if len(output) >= limit:
            break
    return output


def _number(value: Any, default: float, low: float, high: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    return round(min(high, max(low, parsed)), 2)


def _sanitize_params(tool: str, raw: Any, fallback: ActionStep | None) -> dict[str, Any]:
    source = raw if isinstance(raw, dict) else {}
    defaults = fallback.params if fallback else {}
    base_tool = tool.rsplit(".", 1)[-1]
    if base_tool == "inspect":
        return {}
    if base_tool == "gif":
        return {"fps": _number(source.get("fps", defaults.get("fps", 2)), 2, 0.1, 30),
                "max_length": int(_number(source.get("max_length", defaults.get("max_length", 480)), 480, 64, 1920)),
                "frames": int(_number(source.get("frames", defaults.get("frames", 12)), 12, 2, 60)),
                "start": _number(source.get("start", defaults.get("start", 0)), 0, 0, 100000)}
    if base_tool == "frames":
        # mode 必须保留：旧实现只回填 count/fmt，把 mode=complete 丢掉；
        # count 又被 clamp 到最小 2，于是"完整逐帧"永远只剩 2 张。
        mode = str(source.get("mode", defaults.get("mode", "count")) or "count").strip().lower()
        if mode not in ("count", "fps", "interval", "complete"):
            mode = "count"
        raw_count = source.get("count", defaults.get("count", 12))
        count = 0 if mode == "complete" else int(_number(raw_count, 12, 1, 120))
        fmt = str(source.get("fmt", defaults.get("fmt", "png")) or "png").strip().lower()
        if fmt not in ("png", "jpg", "jpeg", "hdr", "avif", "jxl", "hdr10"):
            fmt = "png"
        params = {"count": count, "fmt": fmt, "mode": mode}
        if mode in ("fps", "interval"):
            params["fps_value"] = _number(
                source.get("fps_value", defaults.get("fps_value", 0)), 0, 0, 30
            )
        return params
    if base_tool == "resize":
        return {"width": int(_number(source.get("width", defaults.get("width", 0)), 0, 0, 8192)),
                "max_length": int(_number(source.get("max_length", defaults.get("max_length", 0)), 0, 0, 8192)),
                "percent": int(_number(source.get("percent", defaults.get("percent", 0)), 0, 0, 1000)),
                "fmt": str(source.get("fmt", defaults.get("fmt", "png"))) if str(source.get("fmt", defaults.get("fmt", "png"))) in ("png","jpg","jpeg","webp") else "png"}
    if base_tool == "clip":
        start = _number(source.get("start", defaults.get("start", 0)), 0, 0, 100000)
        end = _number(source.get("end", defaults.get("end", 0)), 0, 0, 100000)
        return {"start": start, "end": end,
                "precise": bool(source.get("precise", defaults.get("precise", False)))}
    if base_tool == "highlight":
        return {
            "interval": _number(source.get("interval", defaults.get("interval", 10)), 10, 1, 120),
            "top_k": int(_number(source.get("top_k", defaults.get("top_k", 2)), 2, 1, 5)),
            "instruction": str(source.get("instruction", defaults.get("instruction", "")))[:200],
        }
    if base_tool == "transcode":
        resolution = source.get("resolution", defaults.get("resolution", "source"))
        raw_size = source.get("max_size_mb")
        if raw_size in (None, "", 0):
            raw_size = defaults.get("max_size_mb")
        max_size = _number(raw_size, 0, 1, 4096) if raw_size not in (None, "", 0) else None
        return {
            "max_size_mb": max_size,
            "container": "mp4",
            "codec": "h264",
            "resolution": resolution if resolution in RESOLUTIONS else "source",
            "preset": _safe_text(source.get("preset"), str(defaults.get("preset", "balanced")), 24),
        }
    if base_tool == "watermark":
        position = source.get("position", defaults.get("position", "BottomRight"))
        text = _safe_text(source.get("text"), str(defaults.get("text", "靠谱的不靠谱工坊")), 48)
        style = str(source.get("style", defaults.get("style", "text")) or "text").lower()
        if style not in WM_STYLES:
            style = "text"
        result = {
            "text": text,
            "position": position if position in POSITIONS else "BottomRight",
            "style": style,
            "text_context_base64": None,
        }
        # 图片素材 upload_id / filename
        if source.get("image_upload_id") or defaults.get("image_upload_id"):
            result["image_upload_id"] = str(source.get("image_upload_id") or defaults.get("image_upload_id"))[:64]
        if source.get("image_filename") or defaults.get("image_filename"):
            result["image_filename"] = Path(str(source.get("image_filename") or defaults.get("image_filename"))).name[:128]
        # 视觉参数（clamp 到合理范围）
        if "opacity" in source or "opacity" in defaults:
            result["opacity"] = _number(source.get("opacity", defaults.get("opacity", 1)), 1, 0.01, 1)
        if "angle" in source or "angle" in defaults:
            result["angle"] = _number(source.get("angle", defaults.get("angle", 45)), 45, 0, 180)
        if "spacing" in source or "spacing" in defaults:
            result["spacing"] = int(_number(source.get("spacing", defaults.get("spacing", 24)), 24, 4, 200))
        if source.get("color") or defaults.get("color"):
            result["color"] = str(source.get("color") or defaults.get("color"))[:16]
        return result
    if base_tool == "thumbnail":
        count = _number(source.get("count"), float(defaults.get("count", 3)), 1, 120)
        mode = str(source.get("mode", defaults.get("mode", "count")))
        if mode not in ("count", "fps", "interval", "complete"):
            mode = "count"
        fps_value = _number(source.get("fps_value"), float(defaults.get("fps_value", 0)), 0, 120)
        # 默认 jpg（8bit SDR）；只有用户明确要 HDR 图片时才切到 hdr
        fmt = str(source.get("format", defaults.get("format", "jpg"))).strip().lower()
        if fmt not in THUMB_FORMATS:
            fmt = "hdr" if fmt in ("avif", "jxl", "hdr10", "hdr-jxl", "hdr-avif") else "jpg"
        return {
            "count": int(count),
            "mode": mode,
            "fps_value": float(fps_value),
            "format": fmt,
            "max_length": int(_number(source.get("max_length"), float(defaults.get("max_length", 1920)), 240, 4096)),
        }
    if base_tool == "report":
        include = source.get("include", defaults.get("include", ["size", "compression", "duration"]))
        allowed = {"size", "compression", "duration", "screenshots"}
        include = [str(item) for item in include if str(item) in allowed] if isinstance(include, list) else []
        return {"include": include or ["size", "compression", "duration"]}
    return {}


def normalize_plan(
    raw: dict[str, Any] | None,
    prompt: str,
    media: MediaInfo,
    mode: str = "mpc",
) -> AgentPlan:
    local_mode = mode == "local"
    tool_prefix = "local" if local_mode else "mpc"
    allowed_tools = LOCAL_TOOLS if local_mode else MPC_TOOLS
    fallback = build_fallback_plan(prompt, media, mode)
    if not raw:
        return fallback

    candidate = raw.get("plan") if isinstance(raw.get("plan"), dict) else raw
    if not isinstance(candidate, dict):
        return fallback

    raw_pipeline = candidate.get("pipeline") or candidate.get("steps")
    if not isinstance(raw_pipeline, list):
        return fallback

    fallback_by_tool = {step.tool: step for step in fallback.pipeline}
    steps: list[ActionStep] = []
    seen_tools: set[str] = set()

    for index, item in enumerate(raw_pipeline):
        if not isinstance(item, dict):
            continue
        tool = item.get("tool")
        if tool not in allowed_tools or tool in seen_tools:
            continue
        fallback_step = fallback_by_tool.get(tool)
        defaults = {
            "video.inspect": ("读取素材", "确认源视频与需求上下文。"),
            f"{tool_prefix}.transcode": ("生成适配版视频", "按目标体积处理。"),
            f"{tool_prefix}.watermark": ("叠加文字水印", "展示水印位置。"),
            f"{tool_prefix}.thumbnail": ("截取视频封面", "按时间点生成截图。"),
            f"{tool_prefix}.report": ("生成处理报告", "汇总处理指标。"),
            # media.* 也要有兜底标题：模型给出 media.gif 这类步骤、而兜底计划里
            # 没有同名步骤时（兜底是按关键词推的，本来就常常对不上），
            # 旧代码 defaults[tool] 会直接 KeyError，把整个请求打成 500。
            "media.clip": ("裁剪视频片段", "按时间范围截取片段。"),
            "media.highlight": ("截取高光片段", "识别并截出最值得看的一段。"),
            "media.gif": ("生成 GIF 动图", "截取一段连续画面合成动图。"),
            "media.frames": ("逐帧导出图片", "把视频按时点抽成图片序列。"),
            "media.resize": ("缩放图片尺寸", "按宽度、最大边或百分比缩放一张图片。"),
        }
        default_title, default_description = (
            (fallback_step.title, fallback_step.description) if fallback_step
            else defaults.get(tool, (tool, ""))
        )
        if tool == "video.inspect":
            params = {
                "filename": media.filename,
                "duration_seconds": media.duration_seconds,
                "size_mb": media.size_mb,
            }
        else:
            params = _sanitize_params(tool, item.get("params"), fallback_step)
        steps.append(
            ActionStep(
                id=f"{tool.replace('.', '-')}-{index + 1}",
                tool=tool,  # type: ignore[arg-type]
                title=_safe_text(item.get("title"), default_title, 60),
                description=_safe_text(item.get("description"), default_description, 180),
                params=params,
            )
        )
        seen_tools.add(tool)

    report_tool = f"{tool_prefix}.report"
    media_actions = [step for step in steps if step.tool not in {"video.inspect", report_tool}]
    if not media_actions:
        return fallback

    # 2026-11-20 代码层保险：LLM 即使幻觉出水印步骤，也要按 prompt 的真实意图过滤。
    # 纯截图/逐帧/裁剪需求或明确不要水印时，剥掉所有 watermark 步骤，
    # 避免"没要求却被加水印"（此前 system prompt 的 few-shot 示例会诱导模型照抄）。
    #
    # 2026-11-21 修正：prompt 为空时不代表"没要求水印"，而是"调用方没有意图信息"。
    # /api/transcode 复校验计划时从来不传 prompt，旧逻辑于是把每个水印请求都剥成
    # 无水的转码——用户明明要水印，成品却没有水印。意图过滤只在拿到 prompt 时生效。
    _wm_text, _, _, _, _ = _extract_watermark(prompt)
    if prompt.strip() and not _wm_text:
        steps = [s for s in steps if not s.tool.endswith(".watermark")]

    inspect = next((step for step in steps if step.tool == "video.inspect"), None)
    report = next((step for step in steps if step.tool == report_tool), None)
    middle = [step for step in steps if step.tool not in {"video.inspect", report_tool}]
    if inspect is None:
        inspect = fallback.pipeline[0].model_copy(
            update={
                "params": {
                    "filename": media.filename,
                    "duration_seconds": media.duration_seconds,
                    "size_mb": media.size_mb,
                }
            }
        )
    if report is None:
        report = fallback.pipeline[-1]
    if (
        any(step.tool == f"{tool_prefix}.watermark" for step in middle)
        and not any(step.tool == f"{tool_prefix}.transcode" for step in middle)
        # 单图源的"水印"不需要容器转码兜底：直接重编码图片即可，
        # 补一个 local.transcode 会把静图变成 0.04 秒的 mp4。
        and not media.is_image
    ):
        fallback_transcode = fallback_by_tool.get(f"{tool_prefix}.transcode")
        if fallback_transcode:
            middle.insert(0, fallback_transcode)

    warnings = _safe_string_list(candidate.get("warnings"))
    for warning in fallback.warnings:
        if warning not in warnings:
            warnings.append(warning)
    assumptions = _safe_string_list(candidate.get("assumptions"))
    for assumption in fallback.assumptions:
        if assumption not in assumptions:
            assumptions.append(assumption)

    title = _safe_text(candidate.get("title"), fallback.title, 60)
    summary = _safe_text(candidate.get("summary"), fallback.summary, 220)
    preset = _safe_text(candidate.get("preset"), fallback.preset, 24)
    confidence = _number(candidate.get("confidence"), fallback.confidence, 0, 1)

    # HDR 截图意图覆盖：prompt 含 HDR/AVIF/JXL 截图关键词时，
    # 强制 thumbnail format=hdr（LLM 可能不知道 HDR 格式选项，返回了 jpg）
    prompt_lower = prompt.lower()
    prompt_tight = re.sub(r"\s+", "", prompt_lower)
    if any(kw in prompt_lower for kw in (
        "hdr 截图", "hdr截图", "hdr 截帧", "hdr截帧",
        "保留 hdr", "hdr 原样", "hdr原样",
        "avif 截", "jxl 截", "avif截", "jxl截",
    )):
        for step in middle:
            if step.tool.endswith(".thumbnail"):
                step.params["format"] = "hdr"
            if step.tool == "media.frames":
                step.params["fmt"] = "hdr"
            if step.tool == "media.resize":
                step.params["fmt"] = "hdr"

    # 「完整逐帧」意图覆盖：LLM 常把"逐帧截图"理解成 count=2/12，
    # 用户明确说完整/每一帧时必须落成 mode=complete、count=0，
    # 缺步骤时用兜底计划里的 media.frames 补上（否则 ZIP 里只有 2 帧）。
    wants_complete = any(kw in prompt_tight for kw in (
        "完整逐帧", "逐帧完整", "每一帧", "所有帧", "全部帧", "全片逐帧", "整段逐帧", "截完",
    ))
    explicit_count = bool(re.search(r"(\d+)\s*(?:帧|张)", prompt))
    if wants_complete and not explicit_count:
        frames_step = next((step for step in middle if step.tool == "media.frames"), None)
        if frames_step is None:
            fallback_frames = fallback_by_tool.get("media.frames")
            if fallback_frames is not None:
                frames_step = fallback_frames.model_copy(deep=True)
                middle.append(frames_step)
            else:
                # 兜底计划也没识别出逐帧意图时，按"完整逐帧"直接补一步
                frames_step = ActionStep(
                    id="frames",
                    tool="media.frames",
                    title="视频逐帧导出图片",
                    description="完整逐帧：导出整段视频的每一帧。",
                    params={"count": 0, "fmt": "png", "mode": "complete"},
                )
                middle.append(frames_step)
        if frames_step is not None:
            frames_step.params["mode"] = "complete"
            frames_step.params["count"] = 0
            if any(kw in prompt_tight for kw in ("hdr", "10bit", "10位", "avif", "jxl")):
                frames_step.params["fmt"] = "hdr"
            elif not frames_step.params.get("fmt"):
                frames_step.params["fmt"] = "png"

    # 水印类型意图覆盖：LLM 可能忽略 style 字段，按 prompt 关键词强制校正
    _style_from_prompt = None
    if any(kw in prompt for kw in ("隐形水印", "不可见水印", "暗水印")):
        _style_from_prompt = "invisible"
    elif any(kw in prompt for kw in ("全屏斜纹", "斜纹水印", "斜纹")):
        _style_from_prompt = "tiled"
    elif any(kw in prompt for kw in ("图片水印", "logo水印", "logo 水印")):
        _style_from_prompt = "image"
    if _style_from_prompt:
        for step in middle:
            if step.tool.endswith(".watermark"):
                step.params["style"] = _style_from_prompt
                # 从 fallback 继承该 style 的额外参数（opacity/angle/image_upload_id 等）
                fb_wm = fallback_by_tool.get(step.tool)
                if fb_wm:
                    for key in ("opacity", "angle", "spacing", "color", "image_upload_id", "image_filename"):
                        if key in fb_wm.params:
                            step.params[key] = fb_wm.params[key]

    return AgentPlan(
        title=title,
        summary=summary,
        preset=preset,
        confidence=confidence,
        pipeline=[inspect, *middle[:4], report],
        warnings=warnings[:8],
        assumptions=assumptions[:6],
    )