import re
from typing import Any

from .models import ActionStep, AgentPlan, MediaInfo


def _extract_target_mb(prompt: str) -> float | None:
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:m|mb|mib)", prompt, re.IGNORECASE)
    if match:
        value = float(match.group(1))
        if 1 <= value <= 4096:
            return value
    if "压到" in prompt and "一半" in prompt:
        return -1.0
    return None


def _extract_screenshot_config(prompt: str) -> dict:
    """解析截帧意图，返回 {mode, count, fps_value}。

    mode:
      "complete" — 完整截取每一帧（"完整截图"/"逐帧截图"/"截完"）
      "fps"      — 按帧率（"每秒2帧"/"每秒N帧"）
      "interval" — 按秒数（"每5秒一帧"/"每N秒"）
      "count"    — 按数量（"截3帧"/"截N帧"）
    """
    # 每 N 帧截一张 / 每隔 N 帧截一帧（按帧间隔）
    m = re.search(r"每\s*(\d+)\s*帧\s*截", prompt)
    if m:
        return {"mode": "fps", "count": 0, "fps_value": float(m.group(1))}
    m = re.search(r"每隔\s*(\d+)\s*帧", prompt)
    if m:
        return {"mode": "fps", "count": 0, "fps_value": float(m.group(1))}

    # 每 N 秒截一张 / 每 N 秒一帧（按秒数）
    m = re.search(r"每\s*(\d+(?:\.\d+)?)\s*秒\s*截", prompt)
    if m:
        return {"mode": "interval", "count": 0, "fps_value": float(m.group(1))}
    m = re.search(r"每\s*(\d+(?:\.\d+)?)\s*秒.*(?:一|1)\s*帧", prompt)
    if m:
        return {"mode": "interval", "count": 0, "fps_value": float(m.group(1))}

    # 完整截取
    if ("完整" in prompt and ("截" in prompt or "帧" in prompt)) or "逐帧" in prompt or "截完" in prompt:
        return {"mode": "complete", "count": 0, "fps_value": 0}

    # 截 N 帧（支持阿拉伯数字和中文数字）
    _cn = {"一":1,"二":2,"两":2,"三":3,"四":4,"五":5,"六":6,"七":7,"八":8,"九":9,"十":10}
    m = re.search(r"截\s*(\d+)\s*帧", prompt)
    if m:
        return {"mode": "count", "count": min(int(m.group(1)), 120), "fps_value": 0}
    m = re.search(r"截\s*([一二两三四五六七八九十])\s*帧", prompt)
    if m:
        return {"mode": "count", "count": min(_cn.get(m.group(1), 3), 120), "fps_value": 0}

    # 默认截帧
    if "截帧" in prompt or "封面" in prompt or "截图" in prompt:
        return {"mode": "count", "count": 3, "fps_value": 0}

    return {"mode": "count", "count": 0, "fps_value": 0}


def _extract_screenshot_count(prompt: str) -> int:
    """兼容旧调用"""
    cfg = _extract_screenshot_config(prompt)
    return cfg["count"]


def _extract_resolution(prompt: str) -> str | None:
    lower = prompt.lower()
    if "4k" in lower or "2160" in lower:
        return "2160p"
    match = re.search(r"(1080|720|480)\s*p?", lower)
    if match:
        return f"{match.group(1)}p"
    return None


def _extract_clip_range(prompt: str, duration: float = 0) -> tuple[float, float] | None:
    """从需求中解析裁剪时间窗，返回 (start, end) 秒；无裁剪意图返回 None。

    支持：第X到第Y秒 / X-Y秒 / 00:10-00:25 / 开头N秒到结尾M秒 / 从X秒开始持续N秒。
    """
    import re as _re
    lo = prompt.lower()
    has_clip = any(kw in prompt for kw in ("裁剪", "剪出", "剪下", "截取", "截一段", "剪切"))
    if not has_clip:
        return None

    def tc(s: str) -> float:
        s = s.strip()
        if ":" in s:
            parts = [float(x) for x in s.split(":")]
            v = 0.0
            for p in parts:
                v = v * 60 + p
            return v
        return float(s)

    # 时间码范围 00:10-00:25 或 00:10 到 00:25
    m = _re.search(r"(\d{1,2}:\d{2}(?::\d{2})?)\s*(?:-|~|到|至|—)\s*(\d{1,2}:\d{2}(?::\d{2})?)", prompt)
    if m:
        return tc(m.group(1)), tc(m.group(2))
    # 第X到第Y秒 / X-Y秒 / X到Y秒
    m = _re.search(r"(?:第)?(\d+(?:\.\d+)?)\s*秒?\s*(?:-|~|到|至|—)\s*(?:第)?(\d+(?:\.\d+)?)\s*秒", prompt)
    if m:
        return float(m.group(1)), float(m.group(2))
    # 开头N秒到结尾M秒
    m = _re.search(r"开头\s*(\d+(?:\.\d+)?)\s*秒.*?结尾\s*(\d+(?:\.\d+)?)\s*秒", prompt)
    if m and duration > 0:
        return float(m.group(1)), max(float(m.group(1)) + 1, duration - float(m.group(2)))
    # 从第X秒开始持续N秒
    m = _re.search(r"从\s*(?:第)?(\d+(?:\.\d+)?)\s*秒.*?(?:持续|时长|剪)\s*(\d+(?:\.\d+)?)\s*秒", prompt)
    if m:
        s = float(m.group(1)); return s, s + float(m.group(2))
    return None


def _extract_watermark(prompt: str) -> tuple[str, str, str, dict, str | None]:
    """从需求中提取水印意图。

    返回 (text, position, style, extra_params, warning)：
      style ∈ text / image / tiled / invisible
      extra_params 含 image_upload_id / opacity / angle / spacing / color
    """
    text = ""
    position = "BottomRight"
    warning = None
    lower = prompt.lower()
    style = "text"
    extra: dict = {}

    # 先匹配「加 XXX 水印」（文字在水印前面）
    match = re.search(r"加\s*[「『\"']?(.+?)[」』\"']?\s*水印", prompt)
    if match:
        text = match.group(1).strip()
        # 去掉紧邻"水印"的类型修饰词（文字/图片/隐形/全屏斜纹），避免提取成"YANLINK 文字"
        text = re.sub(r"(?:文字|图片|隐形|全屏斜纹|斜纹|滚动)$", "", text).strip()
    else:
        match = re.search(r"水印[：:\s]*[「『\"']?(.+?)[」』\"']?", prompt)
        if match:
            text = match.group(1).strip()

    if "左上" in prompt:
        position = "TopLeft"
    elif "右上" in prompt:
        position = "TopRight"
    elif "左下" in prompt:
        position = "BottomLeft"
    elif "右下" in prompt:
        position = "BottomRight"
    elif "滚动" in prompt or "跑马灯" in prompt:
        position = "Scroll"
    elif "居中" in prompt or "中间" in prompt:
        position = "Center"

    # 水印类型识别（优先级：隐形 > 斜纹 > 图片 > 文字）
    if "隐形水印" in prompt or "不可见水印" in prompt or "暗水印" in prompt:
        style = "invisible"
        extra["opacity"] = 0.08
        warning = "低可见度水印仅供演示，不具备防提取能力，有损压缩后会失真。"
    elif "全屏斜纹" in prompt or "斜纹水印" in prompt or "斜纹" in prompt or "tiled" in lower:
        style = "tiled"
        extra["opacity"] = 0.35
        extra["angle"] = 45
        extra["spacing"] = 24
    elif any(kw in prompt for kw in ("图片水印", "logo 水印", "logo水印", "图片logo")) or "image watermark" in lower:
        style = "image"
        # 尝试从「素材 upload_id=xxx」或「图片素材 xxx」中提取 upload_id
        m = re.search(r"(?:upload_id|素材)[=:\s]*([0-9a-f]{16})", lower)
        if m:
            extra["image_upload_id"] = m.group(1)
        m = re.search(r"([\w\-]+\.(?:png|jpe?g|webp))", lower)
        if m:
            extra["image_filename"] = m.group(1)
        if not extra.get("image_upload_id"):
            warning = "图片水印需提供已上传的图片素材 upload_id；未指定时不会叠加图片。"

    if not text:
        text = "靠谱的不靠谱工坊"
    return text[:24], position, style, extra, warning


def build_fallback_plan(prompt: str, media: MediaInfo, mode: str = "mpc") -> AgentPlan:
    local_mode = mode == "local"
    tool_prefix = "local" if local_mode else "mpc"
    compact = re.sub(r"\s+", " ", prompt).strip()
    compact_lower = compact.lower()
    warnings: list[str] = []

    # 统一使用服务端 FFmpeg + OBS 的描述
    assumptions = [
        "视频已上传至 OBS，服务端 FFmpeg 从 OBS 拉取源文件处理。",
        "截图时间点由服务端按视频时长均匀采样，最多 6 帧。",
        "转码、文字水印和截帧均在服务端 FFmpeg 完成，结果传回 OBS。",
        "未指定编码时默认使用 H.264 + MP4，优先保证微信与浏览器兼容性。",
    ]

    target_mb = _extract_target_mb(compact)
    shot_cfg = _extract_screenshot_config(compact)
    shot_count = shot_cfg["count"]
    resolution = _extract_resolution(compact)
    watermark_text, watermark_position, watermark_style, watermark_extra, watermark_warning = _extract_watermark(compact)
    if watermark_warning:
        warnings.append(watermark_warning)

    wants_transcode = any(
        word in compact
        for word in ("压缩", "微信", "码率", "转码", "体积", "大小", "分辨率", "mp4", "4k", "高清", "超清")
    )
    if target_mb is not None:
        wants_transcode = True
    if target_mb is not None and target_mb < 5:
        warnings.append("目标体积小于 5 MB，可能明显损伤画质；建议先以 10 MB 以上做画质基线。")
    if target_mb is not None and media.size_mb > 0 and target_mb >= media.size_mb * 0.95:
        warnings.append(
            f"源片约 {media.size_mb:.1f} MB，已低于 {target_mb:g} MB 目标；"
            "本次体积压缩空间有限，主要演示兼容转码、水印与截帧链路。"
        )

    if watermark_text:
        wants_transcode = True
        assumptions.append("文字水印随转码任务一并下发，避免重复编码。")

    lower = compact.lower()
    if "webm" in lower:
        warnings.append("当前版本输出固定为 MP4；WebM 已从本次执行计划中移除。")
    if "gif" in lower or "动图" in lower:
        warnings.append("转动图暂列为下一阶段能力，本版不阻塞转码、水印与截图主链路。")
    if "指纹" in compact or "版权" in compact:
        warnings.append("视频指纹属于差异化扩展，本版只展示入口，不发起实际版权任务。")

    if media.kind == "sample" or not media.upload_id:
        warnings.append("当前未上传源视频，使用示例素材元数据；真实转码需要已上传的视频。")

    if not any((wants_transcode, shot_count, watermark_text)):
        wants_transcode = True
        assumptions.append("需求中没有明确媒体参数，默认先做一次微信分享友好的压缩。")

    if not target_mb and wants_transcode and "微信" in compact:
        target_mb = 50.0
        assumptions.append("检测到微信分享场景，默认目标体积为 50 MB。")

    actions: list[ActionStep] = [
        ActionStep(
            id="inspect",
            tool="video.inspect",
            title="读取素材与需求上下文",
            description="确认源视频元数据、目标平台和可执行的媒体参数。",
            params={
                "filename": media.filename,
                "duration_seconds": media.duration_seconds,
                "size_mb": media.size_mb,
            },
        )
    ]

    if wants_transcode:
        params: dict[str, Any] = {
            "max_size_mb": target_mb if target_mb else None,
            "container": "mp4",
            "codec": "h264",
            "resolution": resolution or "source",
            "preset": "wechat" if target_mb == 50.0 or "微信" in compact else "balanced",
        }
        res_label = resolution or "源分辨率"
        actions.append(
            ActionStep(
                id="transcode",
                tool=f"{tool_prefix}.transcode",  # type: ignore[arg-type]
                title=f"服务端转码 {res_label}",
                description=(
                    f"按 H.264 / MP4 转码，{f'控制在 {target_mb:g} MB 以内' if target_mb else '保持原体积'}；"
                    "服务端 FFmpeg 从 OBS 拉取源文件，转码后传回 OBS。"
                ),
                params=params,
            )
        )

    if watermark_text:
        _wm_title = {
            "text": "叠加文字水印",
            "image": "叠加图片水印",
            "tiled": "叠加全屏斜纹",
            "invisible": "叠加隐形水印",
        }.get(watermark_style, "叠加水印")
        _wm_desc = {
            "text": f"将“{watermark_text}”放在画面 {watermark_position}，随转码一并下发。",
            "image": f"将上传的图片素材放在画面 {watermark_position}（若未指定素材则跳过）。",
            "tiled": f"全屏平铺斜纹水印（低对比），随转码一并下发。",
            "invisible": f"全屏叠加低可见度水印（仅供演示，不具备防提取能力）。",
        }.get(watermark_style, f"叠加水印（{watermark_position}）。")
        _wm_params = {
            "text": watermark_text,
            "position": watermark_position,
            "style": watermark_style,
            "text_context_base64": None,
        }
        _wm_params.update(watermark_extra)
        actions.append(
            ActionStep(
                id="watermark",
                tool=f"{tool_prefix}.watermark",  # type: ignore[arg-type]
                title=_wm_title,
                description=_wm_desc,
                params=_wm_params,
            )
        )

    if shot_cfg["mode"] != "count" or shot_count > 0:
        mode_label = {
            "complete": "完整逐帧截取",
            "fps": f"每 {int(shot_cfg['fps_value'])} 帧截一帧",
            "interval": f"每 {shot_cfg['fps_value']} 秒截一张",
            "count": f"抽取 {shot_count} 帧封面",
        }.get(shot_cfg["mode"], "截取封面")
        actions.append(
            ActionStep(
                id="thumbnail",
                tool=f"{tool_prefix}.thumbnail",  # type: ignore[arg-type]
                title=mode_label,
                description="服务端 FFmpeg 批量截帧，默认输出 SDR JPEG；需要 HDR 图片时在计划里指定 format=hdr。",
                params={
                    "count": shot_count,
                    "mode": shot_cfg["mode"],
                    "fps_value": shot_cfg["fps_value"],
                    "format": "hdr" if any(
                        kw in compact_lower for kw in (
                            "hdr 截图", "hdr截图", "hdr 截帧", "hdr截帧",
                            "保留 hdr", "hdr 原样", "hdr原样",
                            "avif", "jxl", "10bit 截", "10-bit 截",
                        )
                    ) else "jpg",
                    "max_length": 1920,
                },
            )
        )

    actions.append(
        ActionStep(
            id="report",
            tool=f"{tool_prefix}.report",  # type: ignore[arg-type]
            title="生成处理报告",
            description="对比处理前后体积、压缩率与任务耗时，输出可下载的执行清单。",
            params={"include": ["size", "compression", "duration", "screenshots"]},
        )
    )

    title_parts = []
    if wants_transcode:
        title_parts.append("微信适配" if "微信" in compact else "视频转码")
    if watermark_text:
        title_parts.append("文字水印")
    if shot_count:
        title_parts.append(f"{shot_count} 帧封面")
    title = " · ".join(title_parts) or "智能媒体处理"

    preset = "wechat" if "微信" in compact or target_mb == 50.0 else "cover" if shot_count else "custom"
    confidence = 0.84 if any((target_mb, shot_count, watermark_text, resolution)) else 0.63
    summary = (
        f"从一句自然语言中识别出 {len(actions) - 2} 个媒体动作，"
        "校验后合并为一条服务端 FFmpeg 任务链，结果传回 OBS 并生成可追溯的执行报告。"
    )

    return AgentPlan(
        title=title,
        summary=summary,
        preset=preset,
        confidence=confidence,
        pipeline=actions,
        warnings=warnings,
        assumptions=assumptions,
    )
