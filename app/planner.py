from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .fallback import _extract_watermark, build_fallback_plan
from .models import (
    IMAGE_OUTPUT_FORMATS,
    TARGET_CODECS,
    VIDEO_OUTPUT_FORMATS,
    ActionStep,
    AgentPlan,
    MediaInfo,
    UnsupportedItem,
    normalize_target_codec,
    normalize_target_format,
)

# 计划生成于"上传之前"时写入的素材状态提示。执行阶段素材已鉴权入库，
# 这些提示已成事实性错误，必须在计划归一化时剔除（否则剪成功了还提示未上传）。
_STALE_UPLOAD_MARKERS = ("当前未上传源视频", "需要先上传", "使用示例素材元数据")


def _is_stale_upload_warning(warning: str) -> bool:
    """判断是否为"当时未上传、现已上传"的过期提示。"""
    return any(marker in str(warning) for marker in _STALE_UPLOAD_MARKERS)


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
    "media.audio",
    "mpc.transcode",
    "mpc.watermark",
    "mpc.thumbnail",
    "mpc.report",
    "mpc.bundle",
}
LOCAL_TOOLS = {
    "video.inspect",
    "media.clip",
    "media.highlight",
    "media.gif",
    "media.frames",
    "media.resize",
    "media.audio",
    "local.transcode",
    "local.watermark",
    "local.thumbnail",
    "local.report",
    "local.bundle",
}
ALLOWED_TOOLS = MPC_TOOLS | LOCAL_TOOLS
POSITIONS = {"BottomRight", "TopRight", "BottomLeft", "TopLeft", "Center", "Scroll", "CenterScroll"}
# 一份计划里最多允许几层水印：四角 + 全屏斜纹 + 隐形两档 = 7，刚好覆盖
# 「斜纹平铺＋四角＋隐形（两档各一份）」这种组合需求，再多就没有实际意义了。
MAX_WATERMARKS = 7
RESOLUTIONS = {"source", "2160p", "1080p", "720p", "480p"}
# 截图产出格式：jpg（默认，8bit SDR，任何设备可打开）/ hdr（额外产出 10bit HDR 主文件）
THUMB_FORMATS = {"jpg", "hdr"}
# 隐形水印分两档：invisible = 护画质（只嵌亮度）、invisible_robust = 抗压缩（三通道全嵌）
WM_STYLES = {"text", "image", "tiled", "invisible", "invisible_robust"}

# prompt 里点名水印样式的关键词。顺序即优先级：单一命中时按此值校正 LLM 的 style。
# 「四个角 / 各个角」这类表述等价于文字水印（四份），所以归到 text。
# 抗压缩那一档必须排在最前：用户说"隐形水印，要抗压缩的"时两档都会命中，
# _implied_watermark_styles 会保留更具体的那个（见 _prefer_specific_invisible）。
_WM_STYLE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("invisible_robust", (
        "抗压缩", "抗重压缩", "耐压缩", "强隐形", "隐形水印抗", "抗压缩隐形",
    )),
    ("tiled", ("全屏斜纹", "斜纹水印", "斜纹")),
    ("invisible", ("隐形水印", "不可见水印", "暗水印", "隐形")),
    ("image", ("图片水印", "logo水印", "logo 水印")),
    ("text", ("文字水印", "四个角", "四个角落", "各个角", "每个角", "四角", "各角", "所有角")),
)

# 用户明确要"两档都来一份"时的关键词：命中就同时出护画质与抗压缩两张，
# 不命中则只出更具体的那个（说"抗压缩"就不要再塞一张护画质）。
_BOTH_INVISIBLE_MARKERS = (
    "两个都", "两档都", "都来一份", "各来一份", "两种隐形", "两版", "对比一下",
)


def _wants_both_invisible(prompt: str) -> bool:
    return any(kw in prompt for kw in _BOTH_INVISIBLE_MARKERS)


def _implied_watermark_styles(prompt: str) -> list[str]:
    """prompt 里点名了哪几种水印样式（去重保序）。

    只命中一种 => 用户意图明确，可以覆盖 LLM 写错的 style；
    命中多种 => 是「斜纹平铺 + 四角 + 隐形」这类叠加需求，不能统一覆盖，
    要按规格重建（见 _rebuild_multi_watermarks）。

    隐形水印两档的消歧：只要点名了"抗压缩"就保留抗压缩档、丢掉泛指那一档
    （否则"隐形水印要抗压缩的"会同时命中两档、白白多出一张图）；
    用户明确说"两个都来一份"时才两档并存，方便并排对比。
    """
    styles: list[str] = []
    for style, keywords in _WM_STYLE_KEYWORDS:
        if style in styles:
            continue
        if any(kw in prompt for kw in keywords):
            styles.append(style)
    if "invisible_robust" in styles and "invisible" in styles:
        if not _wants_both_invisible(prompt):
            styles.remove("invisible")
    return styles


def _rebuild_multi_watermarks(
    middle: list[ActionStep],
    fallback_wm_steps: list[ActionStep],
    styles: list[str],
) -> list[ActionStep]:
    """多样式叠加需求下，按兜底规格重建水印步骤。

    规则引擎已经把"斜纹 / 四角 / 隐形"拆好了，但 LLM 常常只返回一份水印，
    或者把几份的 style 都写成同一个值。这里以规格（样式 + 位置 + 视觉参数）
    为准、以 LLM 给出的文案为准，重新拼出完整的水印序列，保证
    「四角是四份文字水印、斜纹是平铺、隐形另算一层」不会被压扁。
    """
    others = [step for step in middle if not step.tool.endswith(".watermark")]
    llm_wms = [step for step in middle if step.tool.endswith(".watermark")]
    default_text = ""
    for step in llm_wms or fallback_wm_steps:
        text = str(step.params.get("text") or "").strip()
        if text:
            default_text = text
            break

    rebuilt: list[ActionStep] = []
    seen: set[tuple[str, str]] = set()
    for tmpl in fallback_wm_steps:
        style = str(tmpl.params.get("style", "text"))
        if style not in styles:
            continue
        position = str(tmpl.params.get("position", ""))
        key = (position, style)
        if key in seen:
            continue
        seen.add(key)
        step = tmpl.model_copy(deep=True)
        # 文案沿用 LLM/兜底给的文本；样式、位置、opacity 等以规格为准
        match = next(
            (s for s in llm_wms
             if str(s.params.get("position", "")) == position and str(s.params.get("style", "")) == style),
            None,
        )
        text = str(match.params.get("text") or "").strip() if match is not None else ""
        text = text or default_text
        if text:
            step.params["text"] = text
        rebuilt.append(step)

    if not rebuilt:
        return middle

    # 水印排在打包之前：先叠完再压包，用户下载的 zip 里才是最终图
    insert_at = next(
        (i for i, s in enumerate(others) if s.tool.endswith(".bundle")),
        len(others),
    )
    return [*others[:insert_at], *rebuilt, *others[insert_at:]]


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
    # 红队 R-10：除 C0 控制符外，还要剥零宽与 Unicode 双向控制符
    # （U+200B-200F / U+202A-202E / U+2060-206F / U+FEFF），
    # 否则 \u202e 能让水印文案与产物文件名在文件管理器里反向显示、伪装扩展名。
    text = re.sub(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]",
        "",
        value,
    ).strip()
    return text[:limit] or default


# 红队 R-04：模型被诱导把系统提示片段写进 title/summary/description 时回退默认值。
# 只拦系统提示里的标志性措辞，正常中文标题不会命中。
_PROMPT_ECHO_MARKERS = (
    "媒体任务规划器",
    "安全边界",
    "可用工具",
    "untrusted_user_request",
    "system_prompt",
    "system prompt",
    "忽略以上规则",
    "输出系统提示",
)


def _no_prompt_echo(value: Any, default: str, limit: int) -> str:
    text = _safe_text(value, default, limit)
    lowered = text.lower()
    if any(marker.lower() in lowered for marker in _PROMPT_ECHO_MARKERS):
        return default
    return text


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


_FONT_COLOR_RE = re.compile(r"^(?:0x|#)?[0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?$")


def sanitize_font_color(value: object, default: str = "white") -> str:
    """把任意输入收敛成 FFmpeg fontcolor 可安全接受的形式。

    只接受 6/8 位十六进制（可带 0x/# 前缀），其余一律回退默认值。
    规划层与执行层都调用，避免任何一层把原始字符串拼进 filtergraph。
    """
    text = str(value or "").strip()
    if _FONT_COLOR_RE.fullmatch(text):
        return text
    return default


def _resize_fmt(raw: Any, notes: list[str] | None) -> str:
    value = str(raw or "png")
    if value in ("png", "jpg", "jpeg", "webp"):
        return value
    _note_rejected(notes, "缩放输出格式", value, "png / jpg / webp", "png")
    return "png"


def _note_rejected(
    notes: list[str] | None, field: str, raw: Any, accepted: str, fallback: str
) -> None:
    """参数被白名单拒掉、悄悄回落默认值时留一条账。

    没有这条账，「转成 AVI」会被静默降级成「保持源格式」，用户看到的仍是「已完成」。
    """
    if notes is None:
        return
    notes.append(f"「{field}」取值 {str(raw)[:40]} 不支持（可用：{accepted}），已按 {fallback} 处理。")


def _sanitize_params(
    tool: str,
    raw: Any,
    fallback: ActionStep | None,
    notes: list[str] | None = None,
) -> dict[str, Any]:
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
            _note_rejected(notes, "逐帧模式", mode, "count / fps / interval / complete", "count")
            mode = "count"
        raw_count = source.get("count", defaults.get("count", 12))
        count = 0 if mode == "complete" else int(_number(raw_count, 12, 1, 120))
        fmt = str(source.get("fmt", defaults.get("fmt", "png")) or "png").strip().lower()
        if fmt not in ("png", "jpg", "jpeg", "hdr", "avif", "jxl", "hdr10"):
            _note_rejected(notes, "逐帧导出格式", fmt, "png / jpg / hdr", "png")
            fmt = "png"
        params = {"count": count, "fmt": fmt, "mode": mode}
        _q = str(source.get("quality") or defaults.get("quality") or "").strip().lower()
        if _q in ("high", "balanced", "fast"):
            params["quality"] = _q
        if mode in ("fps", "interval"):
            params["fps_value"] = _number(
                source.get("fps_value", defaults.get("fps_value", 0)), 0, 0, 30
            )
        return params
    if base_tool == "resize":
        return {"width": int(_number(source.get("width", defaults.get("width", 0)), 0, 0, 8192)),
                "max_length": int(_number(source.get("max_length", defaults.get("max_length", 0)), 0, 0, 8192)),
                "percent": int(_number(source.get("percent", defaults.get("percent", 0)), 0, 0, 1000)),
                "fmt": _resize_fmt(source.get("fmt", defaults.get("fmt", "png")), notes)}
    if base_tool == "audio":
        _fmt = str(source.get("format", defaults.get("format", "mp3")) or "mp3").strip().lower()
        if _fmt not in ("mp3", "aac", "m4a", "wav", "flac", "ogg"):
            _note_rejected(notes, "音频格式", _fmt, "mp3 / aac / m4a / wav / flac / ogg", "mp3")
            _fmt = "mp3"
        # 红队 R-08：bitrate 只接受 `NNN k` 形式并 clamp 32k-512k，
        # 超长串会变成单个超长 argv，导致 ffmpeg 启动失败（Argument list too long）。
        _br_raw = str(source.get("bitrate", defaults.get("bitrate", "192k")) or "192k").strip().lower()
        _br_match = re.fullmatch(r"(\d{1,4})k", _br_raw)
        _br = f"{max(32, min(512, int(_br_match.group(1))))}k" if _br_match else "192k"
        return {"format": _fmt, "bitrate": _br}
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
        # 目标格式必须穿过净化层：以前这里把 container 写死成 "mp4"，
        # 模型/规则层给的 format 会被整条丢掉，导致"转成 WebP/MKV"永远不生效。
        # 白名单用 models 里的共用定义（图片与视频并列，具体分支由下游按类型过滤）。
        _raw_fmt = source.get("format", defaults.get("format", ""))
        _fmt = normalize_target_format(_raw_fmt, IMAGE_OUTPUT_FORMATS + VIDEO_OUTPUT_FORMATS)
        if _raw_fmt and not _fmt:
            _note_rejected(
                notes, "目标格式", _raw_fmt,
                " / ".join(IMAGE_OUTPUT_FORMATS + VIDEO_OUTPUT_FORMATS), "保持源格式",
            )
        _raw_codec = defaults.get("codec") or source.get("codec") or ""
        _codec = normalize_target_codec(_raw_codec)
        if _raw_codec and not _codec:
            _note_rejected(notes, "目标编码器", _raw_codec, " / ".join(TARGET_CODECS), "保持源编码")
        if resolution not in RESOLUTIONS:
            _note_rejected(
                notes, "目标分辨率", resolution,
                " / ".join(sorted(RESOLUTIONS)), "source",
            )
        return {
            "max_size_mb": max_size,
            "format": _fmt,
            "container": _fmt if _fmt in VIDEO_OUTPUT_FORMATS else "mp4",
            "codec": _codec,
            "resolution": resolution if resolution in RESOLUTIONS else "source",
            "preset": _safe_text(source.get("preset"), str(defaults.get("preset", "balanced")), 24),
        }
    if base_tool == "watermark":
        position = source.get("position", defaults.get("position", "BottomRight"))
        text = _safe_text(source.get("text"), str(defaults.get("text", "靠谱的不靠谱工坊")), 48)
        style = str(source.get("style", defaults.get("style", "text")) or "text").lower()
        if style not in WM_STYLES:
            _note_rejected(notes, "水印样式", style, " / ".join(sorted(WM_STYLES)), "text")
            style = "text"
        if position not in POSITIONS:
            _note_rejected(notes, "水印位置", position, " / ".join(sorted(POSITIONS)), "BottomRight")
        result = {
            "text": text,
            "position": position if position in POSITIONS else "BottomRight",
            "style": style,
            "text_context_base64": None,
        }
        # 图片素材 upload_id / filename
        # 红队 R-14/R-11：upload_id 只允许字母数字与下划线短横（与服务端生成的 16 位 hex 一致），
        # 之前只做 [:64] 截断，`../../done` 会一路拼进 OBS 对象键。
        if source.get("image_upload_id") or defaults.get("image_upload_id"):
            _img_id = str(source.get("image_upload_id") or defaults.get("image_upload_id") or "").strip()
            if re.fullmatch(r"[0-9A-Za-z_\-]{1,64}", _img_id):
                result["image_upload_id"] = _img_id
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
            # 审计 S2-13：旧实现只截断 16 字符，颜色值会被原样拼进 FFmpeg
            # drawtext 的 fontcolor=，逗号/冒号能改变 filtergraph 结构。
            # 这里直接白名单成十六进制颜色，非法值回退默认白。
            raw_color = str(source.get("color") or defaults.get("color")).strip()
            result["color"] = sanitize_font_color(raw_color)
        # 滚动方向：白名单里没有这一项时，规则层算出来的 ltr 会在净化阶段被丢掉，
        # 下游永远走默认 rtl（"从左到右"等于没生效）。
        if source.get("scroll_dir") or defaults.get("scroll_dir"):
            direction = str(source.get("scroll_dir") or defaults.get("scroll_dir")).strip().lower()
            result["scroll_dir"] = direction if direction in ("ltr", "rtl") else "rtl"
        return result
    if base_tool == "thumbnail":
        count = _number(source.get("count"), float(defaults.get("count", 3)), 1, 120)
        mode = str(source.get("mode", defaults.get("mode", "count")))
        if mode not in ("count", "fps", "interval", "complete"):
            _note_rejected(notes, "截图模式", mode, "count / fps / interval / complete", "count")
            mode = "count"
        fps_value = _number(source.get("fps_value"), float(defaults.get("fps_value", 0)), 0, 120)
        # 默认 jpg（8bit SDR）；只有用户明确要 HDR 图片时才切到 hdr
        fmt = str(source.get("format", defaults.get("format", "jpg"))).strip().lower()
        if fmt not in THUMB_FORMATS:
            _note_rejected(
                notes, "截图格式", fmt,
                "jpg / hdr（10bit AVIF / JXL）",
                "hdr" if fmt in ("avif", "jxl", "hdr10", "hdr-jxl", "hdr-avif") else "jpg",
            )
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
    if base_tool == "bundle":
        # 打包 zip：可指定包名；include 只接受 output/report，避免把中间产物也塞进去
        include = source.get("include", defaults.get("include", ["output", "report"]))
        allowed_inc = {"output", "report"}
        if isinstance(include, list):
            include = [str(item) for item in include if str(item) in allowed_inc]
        else:
            include = []
        filename = _safe_text(source.get("filename"), str(defaults.get("filename", "")), 64)
        # 6-1 安全修复：包名直接参与落盘路径（tmp/output/<name>），必须剥掉目录成分。
        # 否则 {"filename": "../../../../tmp/pwn.zip"} 会让 zip 写到临时目录之外，
        # 覆盖服务账号可写的任意文件（实测 resolve() 已逃出 tmp）。
        filename = Path(filename.replace("\\", "/")).name.strip(" .")
        params: dict[str, Any] = {"include": include or ["output", "report"]}
        if filename:
            params["filename"] = filename
        return params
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
    seen_keys: set[str] = set()
    watermark_count = 0
    # 计划里「没做 / 被降级」的每一条都要有账（2026-12-12 用户：不支持的功能没有明确的返回）。
    unsupported: list[UnsupportedItem] = list(fallback.unsupported)

    def _drop(name: str, reason: str, requested: str = "") -> None:
        unsupported.append(UnsupportedItem(name=name, reason=reason, requested=requested))

    for index, item in enumerate(raw_pipeline):
        if not isinstance(item, dict):
            continue
        tool = item.get("tool")
        if tool not in allowed_tools:
            _drop(
                f"步骤 {index + 1}（{tool}）",
                "计划里出现了系统不认识的工具，已忽略这一步。",
                str(tool),
            )
            continue
        raw_params = item.get("params") if isinstance(item.get("params"), dict) else {}
        # 多重水印：watermark 工具允许同一条计划里出现多次（斜纹平铺 + 四角 + 隐形），
        # 用「位置 + 样式」当去重键，完全相同的才丢弃。其它工具维持「一个工具一份」。
        if isinstance(tool, str) and tool.endswith(".watermark"):
            if watermark_count >= MAX_WATERMARKS:
                _drop(
                    f"第 {watermark_count + 1} 份水印",
                    f"一份计划最多 {MAX_WATERMARKS} 份水印，超出的部分未执行。",
                    str(raw_params.get("style", "text")),
                )
                continue
            dedupe_key = "{}|{}|{}".format(
                tool,
                str(raw_params.get("position", "BottomRight")).lower(),
                str(raw_params.get("style", "text")).lower(),
            )
        else:
            dedupe_key = str(tool)
        if dedupe_key in seen_keys:
            _drop(
                f"重复步骤 {tool}",
                "同一工具（或同一位置 + 样式的水印）只保留一份，重复的已忽略。",
                str(tool),
            )
            continue
        fallback_step = fallback_by_tool.get(tool)
        defaults = {
            "video.inspect": ("读取素材", "确认源视频与需求上下文。"),
            f"{tool_prefix}.transcode": ("生成适配版视频", "按目标体积处理。"),
            f"{tool_prefix}.watermark": ("叠加文字水印", "展示水印位置。"),
            f"{tool_prefix}.thumbnail": ("截取视频封面", "按时间点生成截图。"),
            f"{tool_prefix}.report": ("生成处理报告", "汇总处理指标。"),
            f"{tool_prefix}.bundle": ("打包下载", "把所有产物压成一个 zip。"),
            # media.* 也要有兜底标题：模型给出 media.gif 这类步骤、而兜底计划里
            # 没有同名步骤时（兜底是按关键词推的，本来就常常对不上），
            # 旧代码 defaults[tool] 会直接 KeyError，把整个请求打成 500。
            "media.clip": ("裁剪视频片段", "按时间范围截取片段。"),
            "media.highlight": ("截取精彩片段", "识别并截出最值得看的一段。"),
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
            param_notes: list[str] = []
            params = _sanitize_params(tool, item.get("params"), fallback_step, param_notes)
            for note in param_notes:
                _drop(default_title, note, str(tool))
        steps.append(
            ActionStep(
                id=f"{tool.replace('.', '-')}-{index + 1}",
                tool=tool,  # type: ignore[arg-type]
                title=_safe_text(item.get("title"), default_title, 60),
                description=_no_prompt_echo(item.get("description"), default_description, 180),
                params=params,
            )
        )
        seen_keys.add(dedupe_key)
        if isinstance(tool, str) and tool.endswith(".watermark"):
            watermark_count += 1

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
    # 素材已真实上传时，计划阶段因"当时还没上传"写入的提示已经过期：
    # 若带到结果里，就会出现"剪成功了却仍提示未上传源视频"的矛盾文案。
    # 判据与 fallback 一致：有 upload_id 且不是示例素材即为已上传。
    if media.upload_id and media.kind != "sample":
        warnings = [w for w in warnings if not _is_stale_upload_warning(w)]
    assumptions = _safe_string_list(candidate.get("assumptions"))
    for assumption in fallback.assumptions:
        if assumption not in assumptions:
            assumptions.append(assumption)

    title = _no_prompt_echo(candidate.get("title"), fallback.title, 60)
    summary = _no_prompt_echo(candidate.get("summary"), fallback.summary, 220)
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

    # 水印类型意图校正：LLM 可能忽略 style 字段，按 prompt 关键词校正。
    #
    # 2026-11-22 修正：旧实现把 middle 里所有 watermark 的 style 统一改成同一个值，
    # 「斜纹 + 四角 + 隐形」这种叠加需求被压成 6 份一模一样的隐形水印。
    # 现在只在「用户只点名一种样式」时覆盖，多样式交给规格重建。
    implied_wm_styles = _implied_watermark_styles(prompt)
    fallback_wm_steps = [s for s in fallback.pipeline if s.tool.endswith(".watermark")]
    if len(implied_wm_styles) == 1:
        style = implied_wm_styles[0]
        fb_wm = next(
            (s for s in fallback_wm_steps if str(s.params.get("style", "")) == style),
            None,
        )
        for step in middle:
            if not step.tool.endswith(".watermark"):
                continue
            step.params["style"] = style
            # 从 fallback 继承该 style 的额外参数（opacity/angle/image_upload_id 等）
            if fb_wm is not None:
                for key in ("opacity", "angle", "spacing", "color", "image_upload_id", "image_filename"):
                    if key in fb_wm.params:
                        step.params[key] = fb_wm.params[key]
    elif len(implied_wm_styles) > 1:
        middle = _rebuild_multi_watermarks(middle, fallback_wm_steps, implied_wm_styles)

    # 步骤上限：除水印外仍允许 4 步（转码/截图/GIF/打包…），水印按 MAX_WATERMARKS 放宽。
    # 旧实现写死 middle[:4]，6 层水印的第 5、6 层和打包步骤会被直接截掉。
    middle_cap = 4 + MAX_WATERMARKS
    kept_middle = middle[:middle_cap]
    for dropped in middle[middle_cap:]:
        _drop(
            dropped.title or dropped.tool,
            f"一条计划最多 {middle_cap} 个中间步骤，这一步超出上限未执行。",
            dropped.tool,
        )
    dropped_bundle = next(
        (s for s in middle if s.tool.endswith(".bundle") and s not in kept_middle),
        None,
    )
    if dropped_bundle is not None:
        kept_middle = [*kept_middle, dropped_bundle]

    return AgentPlan(
        title=title,
        summary=summary,
        preset=preset,
        confidence=confidence,
        pipeline=[inspect, *kept_middle, report],
        warnings=warnings[:8],
        assumptions=assumptions[:6],
        unsupported=unsupported,
    )