import re
from typing import Any

from .capabilities import detect_unsupported_requests
from .models import (
    IMAGE_OUTPUT_FORMATS,
    VIDEO_OUTPUT_FORMATS,
    ActionStep,
    AgentPlan,
    MediaInfo,
    UnsupportedItem,
    normalize_target_format,
)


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


def _parse_time_window(prompt: str, duration: float = 0) -> tuple[float, float] | None:
    """从文本里解析时间窗，返回 (start, end) 秒；不判意图，无匹配返回 None。

    支持：第X到第Y秒 / X-Y秒 / 00:10-00:25 / 开头N秒到结尾M秒 / 从X秒开始持续N秒。
    """
    import re as _re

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
    # 第X到第Y秒 / X-Y秒 / X到Y秒。「第」与数字之间允许空格：
    # 旧写法 `(?:第)?(\d+…)` 要求紧邻，「第 5 秒到第 15 秒」在第二个「第 15」处断掉，
    # 整句时间窗被静默丢弃（2026-12-13 实测）。
    m = _re.search(
        r"(?:第\s*)?(\d+(?:\.\d+)?)\s*秒?\s*(?:-|~|到|至|—)\s*(?:第\s*)?(\d+(?:\.\d+)?)\s*秒",
        prompt,
    )
    if m:
        return float(m.group(1)), float(m.group(2))
    # 开头N秒到结尾M秒
    m = _re.search(r"开头\s*(\d+(?:\.\d+)?)\s*秒.*?结尾\s*(\d+(?:\.\d+)?)\s*秒", prompt)
    if m and duration > 0:
        return float(m.group(1)), max(float(m.group(1)) + 1, duration - float(m.group(2)))
    # 从第X秒开始持续N秒
    m = _re.search(r"从\s*(?:第\s*)?(\d+(?:\.\d+)?)\s*秒.*?(?:持续|时长|剪)\s*(\d+(?:\.\d+)?)\s*秒", prompt)
    if m:
        s = float(m.group(1)); return s, s + float(m.group(2))
    return None


def _extract_clip_range(prompt: str, duration: float = 0) -> tuple[float, float] | None:
    """从需求中解析裁剪时间窗，返回 (start, end) 秒；无裁剪意图返回 None。

    必须出现剪辑动词：光有时间窗不足以判定要裁剪（"每 5 秒截一张"也带秒数）。
    """
    if not any(kw in prompt for kw in ("裁剪", "剪出", "剪下", "截取", "截一段", "剪切")):
        return None
    return _parse_time_window(prompt, duration)


# 数字后面跟 p/KB/MB/GB/字节 的是分辨率档或体积，不是像素尺寸。
_RESIZE_NOT_PIXELS = r"(?!\s*(?:p|kb|mb|gb|字节))"
_RESIZE_MAX_SIDE_RE = re.compile(
    r"(?:最大边|最长边|长边)\s*(?:不超过|不大于|限制在|限制|限|为|到|是|改成|缩到|缩放到)?\s*"
    r"(\d{3,4})" + _RESIZE_NOT_PIXELS,
    re.IGNORECASE,
)
_RESIZE_UNIT_RE = re.compile(r"(\d{3,4})\s*(?:px|像素|宽)", re.IGNORECASE)
_RESIZE_WIDTH_RE = re.compile(
    r"(?<!带)(?:宽度|宽)\s*(?:缩放到|缩放为|缩放|调整到|调整|改为|改成|设为|设|调到|调|限|到|为|成|至)?\s*"
    r"(\d{3,4})" + _RESIZE_NOT_PIXELS,
    re.IGNORECASE,
)
_RESIZE_BARE_RE = re.compile(
    r"(?:缩放到|缩小到|放大到|缩放为|调整为|调整到)\s*(\d{3,4})" + _RESIZE_NOT_PIXELS,
    re.IGNORECASE,
)


def _extract_resize_params(prompt: str, default_width: int) -> dict[str, int]:
    """解析缩放尺寸：说「最大边/最长边」按最长边限幅（不放大），其余按宽度。

    执行层 resize_image 的优先级是 max_length > percent > width。旧实现只认
    「数字 + px/像素/宽」，「按最大边 1600 缩放」会被吞掉数字落默认宽度；而 width
    分支是 scale=N:-2，会把 800×600 的小图放大到 1280，与「最大边不超过」正好相反。
    """
    m = _RESIZE_MAX_SIDE_RE.search(prompt)
    if m:
        return {"width": 0, "max_length": int(m.group(1)), "percent": 0}
    for rx in (_RESIZE_UNIT_RE, _RESIZE_WIDTH_RE, _RESIZE_BARE_RE):
        m = rx.search(prompt)
        if m:
            return {"width": int(m.group(1)), "max_length": 0, "percent": 0}
    return {"width": default_width, "max_length": 0, "percent": 0}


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
        # 去掉紧邻"水印"的类型修饰词（文字/图片/隐形/全屏斜纹），避免提取成"BUKAOPU 文字"
        text = re.sub(r"(?:文字|图片|隐形|全屏斜纹|斜纹|滚动)$", "", text).strip()
        # 去掉数量词/助词残留："加一个 LOGO 水印"、"不靠谱队的" → "LOGO"、"不靠谱队"
        text = re.sub(r"^(?:一个|一下|个)\s*", "", text).strip()
        text = re.sub(r"(?:的|字样)$", "", text).strip()
    else:
        # 「水印：XXX」/「水印 XXX」：锚定到句尾，避免旧正则只取首字符
        match = re.search(r"水印[：:\s]*[「『\"']?(.+?)[」』\"']?\s*$", prompt)
        if match:
            text = match.group(1).strip()

    # 括号只是用户标注队名/备注的写法，不属于水印内容：
    # "图片全屏斜纹水印（不靠谱队）" 会连全角括号一起烧进画面（2026-11-24 实测）。
    # 剥空则交给第 3 步落默认文案。
    text = text.strip("（）()【】[]「」『』“”\"'　 ")

    # 滚动方向：以前算出来就丢掉了（ruff F841），下游 `wm_extra.get("scroll_dir", "rtl")`
    # 永远拿到默认值 —— 用户说"从左到右"实际还是右到左。现在写进 extra 一路带下去。
    if "从左到右" in prompt or "左到右" in prompt or "ltr" in lower:
        extra["scroll_dir"] = "ltr"
    elif "从右到左" in prompt or "右到左" in prompt or "rtl" in lower:
        extra["scroll_dir"] = "rtl"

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
    if any(kw in prompt for kw in _INVISIBLE_MARKERS):
        # 两档：抗压缩（三通道全嵌，能扛重压缩，但纯色背景有细碎色斑）
        #      护画质（只嵌亮度，画面几乎无损，抗压缩弱）—— 默认走护画质。
        if any(kw in prompt for kw in _INVISIBLE_ROBUST_MARKERS):
            style = "invisible_robust"
            warning = (
                "隐形水印·抗压缩档 (DWT-DCT 盲水印)：三通道全嵌，640×360 起可扛 JPEG 重压缩；"
                "代价是纯色/渐变背景上会出现细碎色斑 (画面有轻微损伤)。"
            )
        else:
            style = "invisible"
            warning = (
                "隐形水印·护画质档 (DWT-DCT 盲水印)：只嵌亮度通道，画面几乎无损；"
                "代价是抗压缩较弱，建议 ≥1600×900 再转社交平台。"
            )
        extra["opacity"] = 0.08
        # 从"弱可见图案"改成 DWT-DCT 盲水印后，这句老告警（不具备防提取能力）已经不成立
        warning += "仅图片支持，强裁剪或极端压缩后可能取不回。"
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
        m = re.search(r"([\w\-]+\.(?:png|jpe?g|webp))", prompt, re.IGNORECASE)
        if m:
            extra["image_filename"] = m.group(1)
        if not extra.get("image_upload_id"):
            warning = "图片水印需提供已上传的图片素材 upload_id；未指定时不会叠加图片。"

    # 2.5 文案清洗：抓到的"文字"其实是需求描述片段时丢弃。
    #     例："全屏斜纹水印一份，还有图片各个角落都来一份水印，然后还有隐形水印也来一个"
    #     的正则会圈出 "一份，还有图片各个角落都来一份水印，然后还有隐形"，
    #     这句话会被烧进画面、也会被写进报告的水印文案字段。
    #     命中需求词或长度异常 -> 视为用户没给文案，交给第 3 步落默认值。
    _wm_noise = (
        "水印", "斜纹", "打包", "压缩包", "然后", "都来", "也来", "各个", "角落",
        "隐形", "一份", "下载", "叠加", "同时", "并且", "再加", "添加",
    )
    if text and (len(text) > 20 or any(kw in text for kw in _wm_noise)):
        text = ""

    # 3. 确有水印意图但没给文字 → 才用默认文字（不再是无条件填充）
    if not text:
        text = "靠谱的不靠谱工坊"
    return text[:24], position, style, extra, warning


_WM_STYLE_LABEL = {
    "text": "文字", "image": "图片", "tiled": "全屏斜纹",
    "invisible": "隐形 (护画质)", "invisible_robust": "隐形 (抗压缩)",
}
# 隐形水印两档的分档关键词。抗压缩档必须带"压缩/重压缩/强隐形"这类明确诉求，
# 否则一律走护画质档 —— 用户只说了"隐形水印"时不该默认给他一张有色斑的图。
_INVISIBLE_MARKERS = ("隐形水印", "不可见水印", "暗水印", "隐形")
_INVISIBLE_ROBUST_MARKERS = ("抗压缩", "抗重压缩", "耐压缩", "强隐形")
# "两个都来一份"：同时出护画质与抗压缩两张，方便并排比较（否则只出更具体的那个）
_BOTH_INVISIBLE_MARKERS = ("两个都", "两档都", "都来一份", "各来一份", "两种隐形", "两版", "对比一下")
_CORNER_MARKERS = ("四个角", "四个角落", "各个角", "每个角", "四角", "各角", "所有角")
_IMAGE_MARKERS = ("图片水印", "logo 水印", "logo水印", "图片logo")
# 只认明确点名的"文字水印"，不能把泛指的"加个水印"也算进来 ——
# 泛指场景由下面的"其他样式都没命中"分支兜到文字水印，语义一致。
_TEXT_MARKERS = ("文字水印", "文字 水印", "text watermark")


def _wants_bundle(prompt: str) -> bool:
    """是否要求把所有产物打成一个压缩包。"""
    lower = prompt.lower()
    if "zip" in lower:
        return True
    return any(kw in prompt for kw in ("打包", "压缩包", "压成一个包", "打包下载"))


def _pick_image_params(prompt: str, extra: dict) -> dict:
    lower = prompt.lower()
    """捞出图片水印自己的参数，别把别的样式的视觉参数带进来。

    `_extract_watermark` 的 style 优先级是「隐形 > 斜纹 > 图片 > 文字」，所以
    句子里同时点名"斜纹 + 图片水印"或"隐形 + 图片水印"时，图片那一步根本没进
    `elif style == "image"` 分支，`upload_id` / 文件名不会被提取，`extra` 里躺着
    的反而是斜纹的 opacity=0.35 或隐形的 0.08 —— 直接展开会让 logo 淡到看不见。
    """
    if extra.get("image_upload_id"):
        return {
            "image_upload_id": extra["image_upload_id"],
            "image_filename": extra.get("image_filename"),
        }
    picked: dict = {}
    m = re.search(r"(?:upload_id|素材)[=:\s]*([0-9a-f]{16})", lower)
    if m:
        picked["image_upload_id"] = m.group(1)
    m = re.search(r"([\w\-]+\.(?:png|jpe?g|webp))", prompt, re.IGNORECASE)
    if m:
        picked["image_filename"] = m.group(1)
    return picked


def _extract_watermarks(prompt: str) -> tuple[list[dict], list[str]]:
    """把水印需求拆成多份（全屏斜纹 / 四角 / 文字 / 图片 / 隐形可以同时存在）。

    返回 (specs, warnings)。specs 每项是一份独立的水印参数，顺序按
    「先全屏斜纹 → 再四角/文字/图片 → 最后隐形」排列：隐形水印要嵌在已经叠过
    可见水印的图上，这样用户说的"依次叠加"和实际执行顺序一致。

    旧实现只返回一份（斜纹/隐形互斥），"四个角各来一份"会被压成右下角一处。

    CODE-01 修复：旧实现用 `elif` 串把样式做成互斥的 —— 先命中的样式会把另一份
    挤掉，"加文字水印和隐形水印"只剩隐形、"右下角加文字水印，再叠一层全屏斜纹"
    只剩斜纹。现在每种样式各自独立判定，句子里点名几种就出几份。
    """
    text, position, style, extra, warning = _extract_watermark(prompt)
    if not text:
        return [], []
    warnings = [warning] if warning else []

    lower = prompt.lower()
    has_tiled = any(kw in prompt for kw in ("全屏斜纹", "斜纹")) or "tiled" in lower
    has_invisible = any(kw in prompt for kw in _INVISIBLE_MARKERS)
    has_corners = any(kw in prompt for kw in _CORNER_MARKERS)
    has_image = (
        style == "image" or any(kw in prompt for kw in _IMAGE_MARKERS) or "image watermark" in lower
    )
    has_text = any(kw in lower for kw in _TEXT_MARKERS)

    specs: list[dict] = []
    if has_tiled:
        specs.append({
            "text": text,
            "position": "Center",
            "style": "tiled",
            # 斜纹的对比度固定 0.22：不能沿用 _extract_watermark 的 extra，
            # 那里 style 优先级是「隐形 > 斜纹」，两者同时出现时 extra["opacity"]
            # 会是隐形的 0.08，斜纹被压到几乎看不见。
            # 0.35 → 0.22：斜纹现在带斜排文字（主体），线条只铺到 80/255 当底纹，
            # 文字在 0.22 已经清楚，再高就把画面压成灰片。
            "opacity": 0.22,
            "angle": extra.get("angle", 45) if style == "tiled" else 45,
            "spacing": extra.get("spacing", 24) if style == "tiled" else 24,
            "color": extra.get("color", "0xFFFFFF") if style == "tiled" else "0xFFFFFF",
        })
    if has_corners:
        for corner in ("TopLeft", "TopRight", "BottomLeft", "BottomRight"):
            specs.append({"text": text, "position": corner, "style": "text", "opacity": 1.0})
    else:
        # 四角优先于单点文字：用户说"四个角各来一份"时不该再多出一处右下角。
        if has_text or not (has_tiled or has_image or has_invisible):
            specs.append({"text": text, "position": position, "style": "text", "opacity": 1.0})
        if has_image:
            specs.append({
                **_pick_image_params(prompt, extra),
                "text": text,
                "position": position,
                "style": "image",
                "opacity": 1.0,
            })
    if has_invisible:
        # 两档各是一个独立样式：护画质（只嵌亮度）/ 抗压缩（三通道全嵌）。
        # 默认只出护画质；点名"抗压缩"只出抗压缩；说"两个都要"才并排各出一张。
        _robust = any(kw in prompt for kw in _INVISIBLE_ROBUST_MARKERS)
        _both = _robust and any(kw in prompt for kw in _BOTH_INVISIBLE_MARKERS)
        if not _robust or _both:
            specs.append({"text": text, "position": position,
                          "style": "invisible", "opacity": 0.08})
        if _robust:
            specs.append({"text": text, "position": position,
                          "style": "invisible_robust", "opacity": 0.08})
    if not specs:
        specs.append({"text": text, "position": position, "style": style, **extra})
    return specs, warnings


_CODEC_RE_ALIASES = {
    "h264": "h264", "h.264": "h264", "avc": "h264", "x264": "h264",
    "h265": "hevc", "h.265": "hevc", "hevc": "hevc", "x265": "hevc",
    "av1": "av1",
}


def _detect_requested_codec(text: str) -> str:
    """识别"明确要求换编码器"的目标编码（如 AV1转h264 / 转成H.265 / 改成AV1）。
    必须同时出现转换意图 + 目标编码名才认，避免素材描述里的编码名被误伤。
    没有明确诉求返回空串 = 保持源编码、不重新编码。"""
    t = str(text or "").lower()
    if not re.search(r"(转|换|改|转换|编码器|编码格式|输出|→|->|to)", t):
        return ""
    m = re.search(
        r"(?:转(?:成|为|码|换)?|换成|改(?:为|成)|转换为|变成|"
        r"编码(?:器|格式)?(?:为|成)?|输出(?:为|成)?|to)\s*[:：]?\s*"
        r"(h\.?264|avc|x264|h\.?265|hevc|x265|av1)", t)
    if m:
        return _CODEC_RE_ALIASES.get(m.group(1), "")
    return ""


def _extract_target_format(prompt: str, allowed: tuple[str, ...]) -> str:
    """从自然语言里认出"目标格式"（2026-11-28 格式转换入口）。

    只匹配**动词 + 格式名**的搭配，不做裸格式名扫描：
    "把 png 压到 50MB" 里的 png 是源格式描述，不是目标格式；一旦当成目标格式，
    用户会拿到一张名字没变、内容被重编码的图，比不识别更糟。
    allowed 决定"图片只认 png/jpg/webp、视频只认 mp4/mkv/mov"。
    """
    text = re.sub(r"\s+", " ", prompt).lower()
    names = "|".join(re.escape(x) for x in allowed) + "|jpeg"
    # 动词表要覆盖口语里的各种说法：转成/转为/转换成/换成/改为/导出为/保存成…
    # 漏一个就会表现为"用户明明说了要 MKV，计划里却没有格式参数"。
    verbs = (
        r"(?:转换(?:到|成|为)?|转(?:成|为|到)?|换成|换为|改成|改为|"
        r"导出(?:成|为)?|输出(?:成|为)?|保存(?:成|为)|另存(?:为)?|存成|存为|变成)"
    )
    patterns = (
        rf"{verbs}\s*(?:格式\s*)?(?:为|成)?\s*({names})\b",
        rf"({names})\s*格式",
        rf"\b(?:to|into)\s+({names})\b",
    )
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            token = m.group(1).lower()
            return normalize_target_format(token, allowed)
    return ""


_AUDIO_FORMATS = ("flac", "wav", "m4a", "mp3", "aac", "ogg")
_AUDIO_EXTRACT_PHRASES = (
    "视频转音频", "提取音频", "导出音频", "转音频", "音频提取", "提取声音",
    "只要声音", "只要音频", "要音频", "要声音", "纯音频", "去掉视频", "去掉画面",
    "转成音频",
)


def _extract_audio_request(prompt: str, video_target: str = "") -> tuple[bool, str]:
    """识别“另存一份音频”的诉求，避免把“音频用 AAC”误判成只导出音频。"""
    tight = re.sub(r"\s+", "", str(prompt or "").lower())
    explicit = any(phrase in tight for phrase in _AUDIO_EXTRACT_PHRASES)
    format_match = re.search(
        r"(提取|导出|另存(?:为)?|保存(?:成|为)?|输出(?:成|为)?|"
        r"转(?:成|为|换)?|转换(?:成|为)?)\s*(?:音频|声音|音轨)?\s*(?:成|为)?\s*"
        r"(flac|wav|m4a|mp3|aac|ogg)",
        tight,
    )
    if not explicit and not format_match:
        return False, "mp3"
    if format_match and video_target and not explicit:
        verb = format_match.group(1)
        if verb.startswith(("转", "转换")):
            return False, "mp3"
    for fmt in _AUDIO_FORMATS:
        if fmt in tight:
            return True, fmt
    return True, "mp3"


def build_fallback_plan(prompt: str, media: MediaInfo, mode: str = "mpc") -> AgentPlan:
    """规则引擎兜底计划；外层统一补上「点名了但做不到」的显式回执。"""
    plan = _build_fallback_plan(prompt, media, mode)
    plan.unsupported = [UnsupportedItem(**item) for item in detect_unsupported_requests(prompt)]
    return plan


def _build_fallback_plan(prompt: str, media: MediaInfo, mode: str = "mpc") -> AgentPlan:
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
        img_specs, img_wm_warnings = _extract_watermarks(compact)
        warnings.extend(w for w in img_wm_warnings if w not in warnings)
        img_steps: list[ActionStep] = [
            ActionStep(
                id="inspect",
                tool="video.inspect",
                title="读取图片素材",
                description="确认图片分辨率与色彩信息。",
                params={"filename": media.filename, "width": media.width, "height": media.height},
            )
        ]
        # 多份水印（斜纹 / 四角 / 隐形）各出一张图，不是叠在同一张上：
        # 用户说的"四个角各来一份"是 4 份文字水印 + 可能另有斜纹和隐形，共 6 张图。
        for _i, _spec in enumerate(img_specs, 1):
            _style = str(_spec.get("style", "text"))
            img_steps.append(
                ActionStep(
                    id=f"watermark-{_i}",
                    tool=f"{tool_prefix}.watermark",  # type: ignore[arg-type]
                    title=f"{_WM_STYLE_LABEL.get(_style, '文字')}水印图 ({_spec.get('position')})",
                    description={
                        "text": f"单独输出一张只在 {_spec.get('position')} 带“{_spec.get('text', '')}”的图，不与其他水印叠加。",
                        "image": f"单独输出一张只在 {_spec.get('position')} 叠图片素材的图 (若未指定素材则跳过)。",
                        "tiled": "单独输出一张整幅平铺低对比斜纹的图。",
                        "invisible": "单独输出一张嵌了 DWT-DCT 盲水印的图 (护画质档)：只嵌亮度通道，画面几乎无损，可按口令提取。",
                        "invisible_robust": "单独输出一张嵌了 DWT-DCT 盲水印的图 (抗压缩档)：三通道全嵌，能扛 JPEG 重压缩；纯色背景上会有细碎色斑。",
                    }.get(_style, f"单独输出一张带水印的图 ({_spec.get('position')})。"),
                    params={
                        **_spec,
                        "text_context_base64": None,
                    },
                )
            )
        _img_resize = any(
            kw in _img_tight
            for kw in ("缩放图片", "图片缩放", "缩小图片", "放大图片", "缩小到", "放大到", "缩放到", "缩小一半", "放大一半")
        ) or ("缩放" in _img_tight and "截图" not in _img_tight) or any(
            kw in _img_tight for kw in ("最大边", "最长边", "长边")
        )
        if _img_resize and not img_specs:
            _rp = _extract_resize_params(compact, 1280)
            img_steps.append(
                ActionStep(
                    id="resize",
                    tool="media.resize",
                    title="调整图片尺寸",
                    description=(
                        f"按最大边限幅缩放图片 (最长边不超过 {_rp['max_length']} 像素，不放大)。"
                        if _rp["max_length"] else "按指定宽度缩放图片，保持宽高比输出。"
                    ),
                    params={**_rp, "fmt": ""},
                )
            )
        # 图片格式转换（2026-11-28）：只换编码格式，不动尺寸、不叠水印。
        # 目标格式与源格式相同时不建步骤 —— 否则会白白重编码一遍（有损）。
        _img_target = _extract_target_format(compact, IMAGE_OUTPUT_FORMATS)
        _src_img_ext = media.filename.rsplit(".", 1)[-1].lower() if "." in media.filename else ""
        _img_convert = bool(_img_target) and _img_target != _src_img_ext
        if _img_convert:
            img_steps.append(
                ActionStep(
                    id="convert",
                    tool=f"{tool_prefix}.transcode",  # type: ignore[arg-type]
                    title=f"转换为 {_img_target.upper()}",
                    description=f"把图片重新编码为 {_img_target.upper()}，保持原分辨率与画面内容。",
                    params={"max_size_mb": None, "format": _img_target},
                )
            )
        if _wants_bundle(compact):
            img_steps.append(
                ActionStep(
                    id="bundle",
                    tool=f"{tool_prefix}.bundle",  # type: ignore[arg-type]
                    title="打包为压缩包",
                    description="把处理后的图片与处理报告压成一个 zip，一次下载。",
                    params={"include": ["output", "report"]},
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
        if not (img_specs or _img_resize or _img_target):
            warnings.append("只识别到一张图片，没有明确的水印、格式或缩放需求；图片将原样回传，不重编码。")
        if _img_target and not _img_convert and not (img_specs or _img_resize):
            # 用户确实提了格式，只是"源已经是这个格式"——这不算没识别到需求，
            # 直接重编码一遍纯属浪费且有损，如实说明即可。
            warnings.append(f"源图片已经是 {_img_target.upper()}，无需转换，将原样回传。")
        _img_title = (
            "图片多重水印" if len(img_specs) > 1
            else ("图片水印" if img_specs
                  else ("图片格式转换" if _img_convert
                        else ("图片缩放" if _img_resize else "图片素材")))
        )
        return AgentPlan(
            title=_img_title,
            summary=("识别到单张图片：服务端 FFmpeg 直接在图片上处理，"
                     + (f"输出 {_img_target.upper()}。" if _img_convert else "输出同格式图片。")
                     + "不上视频转码链。"),
            preset="image",
            confidence=0.86 if (img_specs or _img_resize or _img_convert) else 0.55,
            pipeline=img_steps,
            warnings=warnings,
            assumptions=[
                f"图片输出为 {_img_target.upper()}：{'JPEG q2，不支持透明通道' if _img_target == 'jpg' else ('WebP 质量 92，可选保留透明' if _img_target == 'webp' else 'PNG 无损，保留透明')}；不产生视频文件。"
                if _img_convert
                else "图片按原格式输出：PNG 无损、JPEG q2、WebP 质量 92；不产生视频文件。"
            ],
        )

    # 视频需求先统一解析，避免片段/音频分支提前返回时漏掉同一句里的其它要求。
    target_mb = _extract_target_mb(compact)
    shot_cfg = _extract_screenshot_config(compact)
    shot_count = shot_cfg["count"]
    resolution = _extract_resolution(compact)
    watermark_specs, watermark_warnings = _extract_watermarks(compact)
    warnings.extend(watermark_warnings)
    watermark_text = watermark_specs[0]["text"] if watermark_specs else ""
    _video_target = _extract_target_format(compact, VIDEO_OUTPUT_FORMATS)
    # 用户点名了目标容器就算提了转码诉求；即使目标与源同格式（_video_target 被清空），
    # 也仍要保留一条 format="" 的转码步骤，否则"转成 MP4 并提取 MP3"会只剩音频。
    _format_requested = bool(_video_target)
    _src_video_ext = media.filename.rsplit(".", 1)[-1].lower() if "." in media.filename else ""
    if _video_target and _video_target == _src_video_ext:
        _video_target = ""
    _requested_codec = _detect_requested_codec(compact)
    wants_transcode = any(
        word in compact
        for word in ("压缩", "微信", "码率", "转码", "体积", "大小", "分辨率", "mp4", "4k", "高清", "超清")
    )
    if (
        _video_target or _format_requested or target_mb is not None
        or resolution or _requested_codec or watermark_specs
    ):
        wants_transcode = True

    tight = re.sub(r"\s+", "", prompt.lower())
    _wants_gif = any(kw in tight for kw in ("做成gif", "转成gif", "合成gif", "生成gif", "转动图", "做动图"))
    _wants_frames = any(kw in tight for kw in (
        "逐帧截图", "逐帧导出", "拆成图片", "逐帧图片",
        "完整逐帧", "每一帧", "所有帧", "全部帧", "全片逐帧", "整段逐帧", "截完",
    )) and "高光" not in tight
    _wants_resize = any(kw in tight for kw in (
        "缩放图片", "图片缩放", "缩小图片", "放大图片", "缩小到", "放大到", "缩放到",
        "缩小一半", "放大一半", "缩小视频", "放大视频", "视频缩放", "缩放视频",
    )) or ("缩放" in tight and "截图" not in tight and "转码" not in tight) or any(
        kw in tight for kw in ("最大边", "最长边", "长边")
    )
    _wants_audio, _audio_format = _extract_audio_request(compact, _video_target)

    # ── 视频片段操作（裁剪 / 精彩片段）意图：GIF 也要用到，先于 media_steps 判定 ──
    clip_range = _extract_clip_range(compact, float(media.duration_seconds or 0))
    # P0-1 修复：仅当"高光/精彩/集锦"且伴随剪辑动作词时判定精彩片段裁剪；否则（"高光录像…压2MB加水印截封面"这种描述性"高光"）不短路，落常规链保住压缩/水印/截帧。
    # 2026-12-13 补：动词表加"找出"；「最精彩」是 superlative 诉求（不是描述素材），
    # 单独出现即算意图——「帮我截图出你认为的最精彩的部分」原先只出 3 帧封面。
    _clip_verbs = ("剪", "裁", "截取", "挑出", "选出", "找出", "剪辑", "抽出", "提取", "片段")
    _highlight_words = ("高光", "精彩", "集锦")
    wants_highlight = (
        any(w in compact for w in _highlight_words) and any(v in compact for v in _clip_verbs)
    ) or "最精彩" in compact

    # "逐帧截图/完整逐帧"同时命中截帧配置与 media.frames；已由 frames 步骤覆盖的
    # complete 截帧不再额外挂 thumbnail，否则用户会拿到两份重复的图集。
    _shot_covered_by_frames = _wants_frames and shot_cfg["mode"] == "complete"
    shot_requested = (shot_cfg["mode"] != "count" or shot_count > 0) and not _shot_covered_by_frames
    media_steps: list[ActionStep] = []
    if _wants_gif:
        _gif_params: dict[str, Any] = {"fps": 2, "max_length": 480, "frames": 12, "start": 0}
        if clip_range is None:
            # 没有剪辑动词时（"把第 5 秒到第 15 秒做成 GIF"）时间窗不会被 clip 接走，
            # 直接落到 GIF 自己的 start/frames 上，否则用户给的时间窗被静默丢弃。
            _gif_window = _parse_time_window(compact, float(media.duration_seconds or 0))
            if _gif_window:
                _gs, _ge = _gif_window
                _gif_frames = int(round((_ge - _gs) * 2))
                if _gif_frames > 60:
                    warnings.append(
                        f"GIF 时间窗 {_ge - _gs:g} 秒超过 30 秒上限 (2 帧/秒 × 60 帧)，只取前 30 秒。"
                    )
                    _gif_frames = 60
                _gif_params = {**_gif_params, "frames": max(2, _gif_frames), "start": _gs}
        media_steps.append(ActionStep(
            id="gif", tool="media.gif", title="视频转成 GIF 动图",
            description="从视频指定位置连续截取一段，合成 GIF 动图。",
            params=_gif_params,
        ))
    if _wants_frames:
        _frames_hdr = any(kw in tight for kw in (
            "hdr截图", "hdr截帧", "保留hdr", "hdrexport", "hdr导出",
            "avif截", "jxl截", "avif导出", "jxl导出", "10bit", "10位", "高动态范围截图",
        )) or "hdr" in tight
        _frames_complete = "完整" in compact or "截完" in compact or "每一帧" in compact
        media_steps.append(ActionStep(
            id="frames", tool="media.frames", title="视频逐帧导出图片",
            description="将视频逐帧拆解为图片序列并打包。"
                        + ("HDR 10-bit 输出。" if _frames_hdr else "")
                        + ("完整模式：截取每一帧。" if _frames_complete else ""),
            params={"count": 0 if _frames_complete else 12, "fmt": "hdr" if _frames_hdr else "png",
                    "mode": "complete" if _frames_complete else "count"},
        ))
    if _wants_resize:
        _resize_hdr = any(kw in tight for kw in (
            "hdr截图", "hdr截帧", "保留hdr", "hdrexport", "avif截", "jxl截", "10bit", "10位",
        ))
        _rp = _extract_resize_params(compact, 640)
        media_steps.append(ActionStep(
            id="resize", tool="media.resize", title="提取并缩放图片",
            description="提取视频代表帧并按需缩放输出图片。"
                        + (f"最长边不超过 {_rp['max_length']} 像素，不放大。" if _rp["max_length"] else "")
                        + ("HDR 10-bit 输出。" if _resize_hdr else ""),
            params={**_rp, "fmt": "hdr" if _resize_hdr else "png"},
        ))
    if _wants_audio:
        media_steps.append(ActionStep(
            id="audio", tool="media.audio", title="视频转音频",
            description=f"从视频默认音轨提取音频，输出 {_audio_format.upper()} 音频文件。",
            params={"format": _audio_format, "bitrate": "192k"},
        ))
    regular_requested = bool(
        wants_transcode or shot_requested or watermark_specs or resolution or _requested_codec
    )
    bundle_requested = _wants_bundle(compact)

    # ── 视频片段操作（裁剪 / 精彩片段）：纯片段保持独立，组合需求进入统一任务链 ──
    if not wants_highlight and not clip_range and any(w in compact for w in _highlight_words):
        # 说了「高光/精彩」却没被当成片段裁剪：必须明说，不能静默按常规链处理。
        warnings.append(
            "检测到「高光/精彩」但没有识别出片段裁剪动作，本次按常规处理；"
            "如需精彩片段请说「剪出最精彩的片段」。"
        )
    clip_step: ActionStep | None = None
    clip_title = ""
    if clip_range or wants_highlight:
        if wants_highlight and not clip_range:
            clip_step = ActionStep(
                id="highlight",
                tool="media.highlight",
                title="智能识别精彩片段并裁剪",
                description="抽取关键帧交由多模态模型识别精彩时间窗，自动裁剪最精彩片段。",
                params={"interval": 10, "top_k": 2,
                        "instruction": "指出最精彩、最值得保留的片段。"},
            )
            clip_title = "智能精彩片段裁剪"
        else:
            s, e = clip_range
            precise = "精确" in compact or "逐帧" in compact
            clip_step = ActionStep(
                id="clip",
                tool="media.clip",
                title=f"裁剪片段 {s:g}-{e:g} 秒",
                description=f"按用户指定的时间窗裁剪视频 ({'精确重编码' if precise else '快速无损'}模式)。",
                params={"start": s, "end": e, "precise": precise},
            )
            clip_title = f"视频裁剪 {s:g}-{e:g} 秒"

    # 片段是唯一诉求时保持独立计划；与压缩/水印/音频/动图等并存时合成一条任务链，
    # 旧实现直接短路返回，会把同句里的其它要求悄悄丢掉。
    if clip_step is not None and not (regular_requested or bundle_requested or media_steps):
        return AgentPlan(
            title=clip_title,
            summary=f"识别出片段操作意图，服务端 FFmpeg 将从 OBS 拉取源视频，{'识别精彩片段' if wants_highlight and not clip_range else '按指定时间窗'}裁剪后传回 OBS。",
            preset="clip",
            confidence=0.86,
            pipeline=[
                ActionStep(id="inspect", tool="video.inspect", title="读取源视频",
                           description="确认时长与 HDR 信息，用于裁剪范围校验。",
                           params={"filename": media.filename,
                                   "duration_seconds": media.duration_seconds}),
                clip_step,
                ActionStep(id="report", tool=f"{tool_prefix}.report", title="生成处理报告",
                           description="输出裁剪片段与时间窗信息。",
                           params={"include": ["size", "duration", "screenshots"]}),
            ],
            warnings=[] if (media.upload_id and media.kind != "sample") else ["当前未上传源视频，裁剪需要已上传的视频。"],
            assumptions=["裁剪基于已上传视频的时长范围，越界时间将自动收敛到视频末尾。"],
        )

    # ── 图片/动图/音频生成：只有这些诉求时独立返回，组合诉求落到下面的统一任务链 ──
    if media_steps and not (clip_step is not None or regular_requested or bundle_requested):
        _media_title = media_steps[0].title
        return AgentPlan(
            title=_media_title,
            summary=f"识别出图片/动图/音频生成意图，服务端 FFmpeg 将从 OBS 拉取源视频，{_media_title}后传回 OBS。",
            preset="media",
            confidence=0.82,
            pipeline=[
                ActionStep(id="inspect", tool="video.inspect", title="读取源视频",
                           description="确认时长与尺寸，用于抽帧。",
                           params={"filename": media.filename, "duration_seconds": media.duration_seconds}),
                *media_steps,
                ActionStep(id="report", tool=f"{tool_prefix}.report", title="生成处理报告",
                           description="输出媒体文件与参数信息。",
                           params={"include": ["size", "duration"]}),
            ],
            warnings=warnings + ([] if (media.upload_id and media.kind != "sample") else ["当前未上传源视频，需要先上传。"]),
            assumptions=["图片/动图基于已上传视频的代表帧生成。"],
        )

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

    # 静图判定：单图源叠隐形水印是支持的，别给它挂"视频不会叠加"的告警
    _is_still = media.kind == "image" or str(media.content_type or "").startswith("image/")
    if (
        watermark_specs
        and any(str(spec.get("style", "")).startswith("invisible") for spec in watermark_specs)
        and not _is_still
    ):
        # 隐形水印只有图片能做（DWT-DCT 盲水印）。视频逐帧 DWT 在无 GPU 机器上太慢，
        # H.264 量化也会削弱系数——所以提前告知，别让用户等到跑完才看到没加水印。
        warnings.append(
            "隐形水印仅支持图片：本次视频不会叠加隐形水印，可改用文字水印或全屏斜纹。"
        )

    lower = compact.lower()
    if "webm" in lower:
        warnings.append("当前版本输出固定为 MP4；WebM 已从本次执行计划中移除。")
    if ("gif" in lower or "动图" in lower) and not _wants_gif:
        warnings.append("转动图暂列为下一阶段能力，本版不阻塞转码、水印与截图主链路。")
    if "指纹" in compact or "版权" in compact:
        warnings.append("视频指纹属于差异化扩展，本版只展示入口，不发起实际版权任务。")

    if media.kind == "sample" or not media.upload_id:
        warnings.append("当前未上传源视频，使用示例素材元数据；真实转码需要已上传的视频。")

    if not any((wants_transcode, shot_requested, watermark_text, clip_step, media_steps)):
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

    # 片段要排在转码/水印之前：执行侧先把源裁成片段，其余动作都基于片段做。
    if clip_step is not None:
        actions.append(clip_step)

    if wants_transcode:
        # 目标容器上面已算好（_video_target），这里只决定体积与标题措辞。
        # 只说格式、没提体积时 max_size_mb 留空 —— 让后端走流拷贝（不重编码），
        # 一旦填了体积就必须重编码，用户拿到的就不是"原画质换个封装"了。
        _container = _video_target or "mp4"
        params: dict[str, Any] = {
            "max_size_mb": target_mb if target_mb else None,
            "format": _video_target or "",
            "container": _container,
            "codec": _detect_requested_codec(compact),
            "resolution": resolution or "source",
            "preset": "wechat" if target_mb == 50.0 or "微信" in compact else "balanced",
        }
        res_label = resolution or "源分辨率"
        if _video_target:
            _fmt_note = (
                f"仅换容器为 {_container.upper()} (流拷贝，不重编码、画质不变)；"
                if not target_mb and not resolution
                else f"转码为 {_container.upper()} 容器；"
            )
            _trans_title = f"转换为 {_container.upper()}"
        else:
            _fmt_note = (
                f"按 H.264 / MP4 转码，{f'控制在 {target_mb:g} MB 以内' if target_mb else '保持原体积'}；"
            )
            _trans_title = f"服务端转码 {res_label}"
        actions.append(
            ActionStep(
                id="transcode",
                tool=f"{tool_prefix}.transcode",  # type: ignore[arg-type]
                title=_trans_title,
                description=(
                    _fmt_note
                    + "服务端 FFmpeg 从 OBS 拉取源文件，处理后传回 OBS。"
                ),
                params=params,
            )
        )

    for _i, _spec in enumerate(watermark_specs, 1):
        _style = _spec.get("style", "text")
        _label = _WM_STYLE_LABEL.get(_style, "文字")
        _desc = {
            "text": f"将“{_spec.get('text', '')}”放在画面 {_spec.get('position')}。",
            "image": f"将上传的图片素材放在画面 {_spec.get('position')} (若未指定素材则跳过)。",
            "tiled": "全屏平铺斜纹水印 (低对比)，铺满整幅画面。",
            "invisible": "嵌入 DWT-DCT 盲水印 (护画质档：只嵌亮度，画面几乎无损，可按口令提取)。",
            "invisible_robust": "嵌入 DWT-DCT 盲水印 (抗压缩档：三通道全嵌，能扛重压缩，纯色背景有细碎色斑)。",
        }.get(_style, f"叠加水印 ({_spec.get('position')})。")
        actions.append(
            ActionStep(
                id=f"watermark-{_i}",
                tool=f"{tool_prefix}.watermark",  # type: ignore[arg-type]
                title=f"叠加{_label}水印 ({_spec.get('position')})",
                description=f"第 {_i} 层：{_desc}",
                params={**_spec, "text_context_base64": None},
            )
        )

    # 动图/逐帧/缩放/音频排在打包与截帧之前：它们是本次的产物主体。
    actions.extend(media_steps)

    if bundle_requested:
        actions.append(
            ActionStep(
                id="bundle",
                tool=f"{tool_prefix}.bundle",  # type: ignore[arg-type]
                title="打包为压缩包",
                description="把所有产物与处理报告压成一个 zip，一次下载。",
                params={"include": ["output", "report"]},
            )
        )

    if shot_requested:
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
    if clip_step is not None:
        title_parts.append(clip_title)
    if wants_transcode:
        if _video_target:
            title_parts.append(f"转换为 {_video_target.upper()}")
        else:
            title_parts.append("微信适配" if "微信" in compact else "视频转码")
    if watermark_text:
        title_parts.append("文字水印")
    for _step in media_steps:
        title_parts.append(_step.title)
    if shot_count:
        title_parts.append(f"{shot_count} 帧封面")
    title = " · ".join(title_parts) or "智能媒体处理"

    preset = "wechat" if "微信" in compact or target_mb == 50.0 else "cover" if shot_count else "custom"
    confidence = 0.84 if any(
        (target_mb, shot_count, watermark_text, resolution, _video_target,
         clip_step is not None, media_steps)
    ) else 0.63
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
