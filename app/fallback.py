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

    只有用户明确表达水印意图时才返回非空 text；纯截图 / 逐帧 / 裁剪等
    未提水印的需求一律返回空。否定表达（不要 / 无需 / 去掉水印）也返回空。
    """
    text = ""
    position = "BottomRight"
    warning = None
    lower = prompt.lower()
    style = "text"
    extra: dict = {}

    # 0. 否定意图优先：明确不要水印 → 直接不叠加。
    negative_markers = (
        "不要水印", "不用水印", "不需要水印", "无需水印", "无水印",
        "不加水印", "不添加水印", "别加水印", "别添加水印", "不接受水印",
        "去掉水印", "移除水印", "去除水印", "删除水印", "取消水印", "不带水印",
        "不要加水印", "不用加水印", "不需要加水印",
        "no watermark", "without watermark", "remove watermark",
    )
    if any(marker in lower for marker in negative_markers):
        return "", position, style, extra, None

    # 1. 水印意图门槛：必须先出现水印字样才继续。
    #    旧实现无条件把 text 填成默认值，导致"逐帧截图""截 3 张封面"
    #    等纯截图需求也被注入水印步骤（见 2026-11-20 的排查）。
    if "水印" not in prompt and "watermark" not in lower:
        return "", position, style, extra, None

    # 2. 提取水印文字。
    #    先匹配「加(上) XXX 水印」（文字在水印前面）。
    match = re.search(r"加(?:上|入|进)?\s*[「『\"']?(.+?)[」』\"']?\s*水印", prompt)
    if match:
        text = match.group(1).strip()
        # 去掉紧邻"水印"的类型修饰词（文字/图片/隐形/全屏斜纹），避免提取成"YANLINK 文字"
        text = re.sub(r"(?:文字|图片|隐形|全屏斜纹|斜纹|滚动)$", "", text).strip()
        # 去掉数量词/助词残留："加一个 LOGO 水印"、"不靠谱队的" → "LOGO"、"不靠谱队"
        text = re.sub(r"^(?:一个|一下|个)\s*", "", text).strip()
        text = re.sub(r"(?:的|字样)$", "", text).strip()
    else:
        # 「水印：XXX」/「水印 XXX」：锚定到句尾，避免旧正则只取首字符
        match = re.search(r"水印[：:\s]*[「『\"']?(.+?)[」』\"']?\s*$", prompt)
        if match:
            text = match.group(1).strip()

    # 滚动方向
    if "从左到右" in prompt or "左到右" in prompt:
        scroll_dir = "ltr"
    elif "从右到左" in prompt or "右到左" in prompt:
        scroll_dir = "rtl"
    else:
        scroll_dir = "rtl"  # 默认从右到左

    if "左上" in prompt:
        position = "TopLeft"
    elif "右上" in prompt:
        position = "TopRight"
    elif "左下" in prompt:
        position = "BottomLeft"
    elif "右下" in prompt:
        position = "BottomRight"
    elif ("中间" in prompt or "居中" in prompt) and ("滚动" in prompt or "跑马灯" in prompt):
        position = "CenterScroll"
    elif "滚动" in prompt or "跑马灯" in prompt:
        position = "Scroll"
    elif "居中" in prompt or "中间" in prompt:
        position = "Center"

    # 水印类型识别（优先级：隐形 > 斜纹 > 图片 > 文字）
    if "隐形水印" in prompt or "不可见水印" in prompt or "暗水印" in prompt:
        style = "invisible"
        extra["opacity"] = 0.08
        # 从"弱可见图案"改成 DWT-DCT 盲水印后，这句老告警（不具备防提取能力）已经不成立
        warning = (
            "隐形水印为 DWT-DCT 盲水印：肉眼不可见、按口令可提取；"
            "仅图片支持，强裁剪或极端压缩后可能取不回。"
        )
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

    # 3. 确有水印意图但没给文字 → 才用默认文字（不再是无条件填充）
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

    # ── 单张图片源：只叠水印 / 缩放，不进视频转码链 ──
    # 图片没有帧和时长，塞进 local.transcode 只会得到一个 0.04 秒的 mp4。
    if media.is_image:
        _img_tight = re.sub(r"\s+", "", compact.lower())
        wm_text, wm_pos, wm_style, wm_extra, wm_warn = _extract_watermark(compact)
        if wm_warn:
            warnings.append(wm_warn)
        img_steps: list[ActionStep] = [
            ActionStep(
                id="inspect",
                tool="video.inspect",
                title="读取图片素材",
                description="确认图片分辨率与色彩信息。",
                params={"filename": media.filename, "width": media.width, "height": media.height},
            )
        ]
        if wm_text:
            img_steps.append(
                ActionStep(
                    id="watermark",
                    tool=f"{tool_prefix}.watermark",  # type: ignore[arg-type]
                    title={
                        "text": "叠加文字水印",
                        "image": "叠加图片水印",
                        "tiled": "叠加全屏斜纹",
                        "invisible": "叠加隐形水印",
                    }.get(wm_style, "叠加水印"),
                    description={
                        "text": f"将“{wm_text}”叠在图片 {wm_pos}，输出保持原格式。",
                        "image": f"将上传的图片素材叠在图片 {wm_pos}（若未指定素材则跳过）。",
                        "tiled": "整幅图片平铺低对比斜纹水印。",
                        "invisible": "在 DWT-DCT 变换域嵌入盲水印：肉眼不可见，可按口令提取。",
                    }.get(wm_style, f"叠加水印（{wm_pos}）。"),
                    params={
                        "text": wm_text,
                        "position": wm_pos,
                        "style": wm_style,
                        "text_context_base64": None,
                        **wm_extra,
                    },
                )
            )
        _img_resize = any(
            kw in _img_tight
            for kw in ("缩放图片", "图片缩放", "缩小图片", "放大图片", "缩小到", "放大到", "缩放到", "缩小一半", "放大一半")
        ) or ("缩放" in _img_tight and "截图" not in _img_tight)
        if _img_resize and not wm_text:
            m = re.search(r"(\d{3,4})\s*(?:px|像素|宽)", compact)
            img_steps.append(
                ActionStep(
                    id="resize",
                    tool="media.resize",
                    title="调整图片尺寸",
                    description="按指定宽度缩放图片，保持宽高比输出。",
                    params={"width": int(m.group(1)) if m else 1280, "max_length": 0,
                            "percent": 0, "fmt": ""},
                )
            )
        img_steps.append(
            ActionStep(
                id="report",
                tool=f"{tool_prefix}.report",  # type: ignore[arg-type]
                title="生成处理报告",
                description="输出图片分辨率与体积信息。",
                params={"include": ["size"]},
            )
        )
        if not (wm_text or _img_resize):
            warnings.append("只识别到一张图片，没有明确的水印或缩放需求；图片将原样回传，不重编码。")
        _img_title = "图片水印" if wm_text else ("图片缩放" if _img_resize else "图片素材")
        return AgentPlan(
            title=_img_title,
            summary="识别到单张图片：服务端 FFmpeg 直接在图片上处理，输出同格式图片，不上视频转码链。",
            preset="image",
            confidence=0.86 if (wm_text or _img_resize) else 0.55,
            pipeline=img_steps,
            warnings=warnings,
            assumptions=["图片按原格式输出：PNG 无损、JPEG q2、WebP 质量 92；不产生视频文件。"],
        )

    # ── 视频片段操作（裁剪 / 高光）：作为独立主任务，优先于常规转码链 ──
    clip_range = _extract_clip_range(compact, float(media.duration_seconds or 0))
    wants_highlight = ("高光" in compact or ("精彩" in compact and "片段" in compact) or "最精彩的" in compact)
    if clip_range or wants_highlight:
        if wants_highlight and not clip_range:
            main_step = ActionStep(
                id="highlight",
                tool="media.highlight",
                title="智能识别高光并裁剪",
                description="抽取关键帧交由多模态模型识别高光时间窗，自动裁剪最精彩片段。",
                params={"interval": 10, "top_k": 2,
                        "instruction": "指出最精彩、最值得保留的片段。"},
            )
            title = "智能高光裁剪"
        else:
            s, e = clip_range
            precise = "精确" in compact or "逐帧" in compact
            main_step = ActionStep(
                id="clip",
                tool="media.clip",
                title=f"裁剪片段 {s:g}-{e:g} 秒",
                description=f"按用户指定的时间窗裁剪视频（{'精确重编码' if precise else '快速无损'}模式）。",
                params={"start": s, "end": e, "precise": precise},
            )
            title = f"视频裁剪 {s:g}-{e:g} 秒"
        return AgentPlan(
            title=title,
            summary=f"识别出片段操作意图，服务端 FFmpeg 将从 OBS 拉取源视频，{'识别高光' if wants_highlight and not clip_range else '按指定时间窗'}裁剪后传回 OBS。",
            preset="clip",
            confidence=0.86,
            pipeline=[
                ActionStep(id="inspect", tool="video.inspect", title="读取源视频",
                           description="确认时长与 HDR 信息，用于裁剪范围校验。",
                           params={"filename": media.filename,
                                   "duration_seconds": media.duration_seconds}),
                main_step,
                ActionStep(id="report", tool=f"{tool_prefix}.report", title="生成处理报告",
                           description="输出裁剪片段与时间窗信息。",
                           params={"include": ["size", "duration", "screenshots"]}),
            ],
            warnings=[] if (media.upload_id and media.kind != "sample") else ["当前未上传源视频，裁剪需要已上传的视频。"],
            assumptions=["裁剪基于已上传视频的时长范围，越界时间将自动收敛到视频末尾。"],
        )

    # ── 图片/动图生成（视频源 → GIF / 逐帧图集 / 首帧缩放图）──
    # 关键词匹配用"去掉全部空白"的版本：中文里常写成「做成 GIF 动图」，
    # compact 只把连续空白压成一个空格，直接匹配 "做成gif" 会漏掉。
    tight = re.sub(r"\s+", "", prompt.lower())
    _wants_gif = any(kw in tight for kw in ("做成gif", "转成gif", "合成gif", "生成gif", "转动图", "做动图"))
    _wants_frames = any(kw in tight for kw in (
        "逐帧截图", "逐帧导出", "拆成图片", "逐帧图片",
        "完整逐帧", "每一帧", "所有帧", "全部帧", "全片逐帧", "整段逐帧", "截完",
    )) and "高光" not in tight
    _wants_resize = any(kw in tight for kw in ("缩放图片", "图片缩放", "缩小图片", "放大图片", "缩小到", "放大到", "缩放到", "缩小一半", "放大一半", "缩小视频", "放大视频", "视频缩放", "缩放视频")) or (
        "缩放" in tight and "截图" not in tight and "转码" not in tight)
    if _wants_gif or _wants_frames or _wants_resize:
        if _wants_gif:
            main_step = ActionStep(id="gif", tool="media.gif", title="视频转成 GIF 动图",
                description="从视频指定位置连续截取一段，合成 GIF 动图。",
                params={"fps": 2, "max_length": 480, "frames": 12, "start": 0})
            title = "视频转 GIF 动图"
        elif _wants_frames:
            _frames_hdr = any(kw in tight for kw in (
                "hdr截图", "hdr截帧",
                "保留hdr", "hdrexport", "hdr导出",
                "avif截", "jxl截", "avif导出", "jxl导出",
                "10bit", "10位", "高动态范围截图",
            )) or "hdr" in tight  # "截图要HDR""HDR 逐帧"这类语序不再漏判
            _frames_complete = "完整" in compact or "截完" in compact or "每一帧" in compact
            _frames_count = 0 if _frames_complete else 12
            main_step = ActionStep(id="frames", tool="media.frames", title="视频逐帧导出图片",
                description="将视频逐帧拆解为图片序列并打包。" + ("HDR 10-bit 输出。" if _frames_hdr else "") + ("完整模式：截取每一帧。" if _frames_complete else ""),
                params={"count": _frames_count, "fmt": "hdr" if _frames_hdr else "png", "mode": "complete" if _frames_complete else "count"})
            title = "视频逐帧图集" + ("（HDR）" if _frames_hdr else "") + ("（完整）" if _frames_complete else "")
        else:
            m = re.search(r"(\d{3,4})\s*(?:px|像素|宽)", compact)
            w = int(m.group(1)) if m else 640
            _resize_hdr = any(kw in tight for kw in (
                "hdr截图", "hdr截帧", "保留hdr", "hdrexport",
                "avif截", "jxl截", "10bit", "10位",
            ))
            main_step = ActionStep(id="resize", tool="media.resize", title="提取并缩放图片",
                description="提取视频代表帧并按需缩放输出图片。" + ("HDR 10-bit 输出。" if _resize_hdr else ""),
                params={"width": w, "max_length": 0, "percent": 0, "fmt": "hdr" if _resize_hdr else "png"})
            title = "图片缩放" + ("（HDR）" if _resize_hdr else "")
        # 检测水印意图（逐帧/GIF/缩放分支也支持水印）
        _wm_text, _wm_pos, _wm_style, _wm_extra, _wm_warn = _extract_watermark(compact)
        _wm_steps = []
        if _wm_text:
            _wm_steps.append(ActionStep(id="watermark", tool=f"{tool_prefix}.watermark", title="叠加水印",
                description=f'将"{_wm_text}"放在画面 {_wm_pos}。',
                params={"text": _wm_text, "position": _wm_pos, "style": _wm_style, **_wm_extra}))
        return AgentPlan(
            title=title,
            summary=f"识别出图片/动图生成意图，服务端 FFmpeg 将从 OBS 拉取源视频，{title}后传回 OBS。",
            preset="media",
            confidence=0.82,
            pipeline=[
                ActionStep(id="inspect", tool="video.inspect", title="读取源视频",
                           description="确认时长与尺寸，用于抽帧。",
                           params={"filename": media.filename, "duration_seconds": media.duration_seconds}),
                *_wm_steps,
                main_step,
                ActionStep(id="report", tool=f"{tool_prefix}.report", title="生成处理报告",
                           description="输出媒体文件与参数信息。",
                           params={"include": ["size", "duration"]}),
            ],
            warnings=[] if (media.upload_id and media.kind != "sample") else ["当前未上传源视频，需要先上传。"],
            assumptions=["图片/动图基于已上传视频的代表帧生成。"],
        )

    target_mb = _extract_target_mb(compact)
    shot_cfg = _extract_screenshot_config(compact)
    shot_count = shot_cfg["count"]
    resolution = _extract_resolution(compact)
    watermark_text, watermark_position, watermark_style, watermark_extra, watermark_warning = _extract_watermark(compact)
    if watermark_warning:
        warnings.append(watermark_warning)
    if watermark_text and watermark_style == "invisible":
        # 隐形水印只有图片能做（DWT-DCT 盲水印）。视频逐帧 DWT 在无 GPU 机器上太慢，
        # H.264 量化也会削弱系数——所以提前告知，别让用户等到跑完才看到没加水印。
        warnings.append(
            "隐形水印仅支持图片：本次视频不会叠加水印，可改用文字水印或全屏斜纹。"
        )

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
            "invisible": f"嵌入 DWT-DCT 盲水印（肉眼不可见，可按口令提取）。",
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
