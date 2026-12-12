"""功能支持对照表——单一来源。

用户反馈（2026-12-12）：「不支持的功能没有明确的返回」「似乎没有一份完整的功能
支持对照表」。此前支持边界散落在 `llm.py` 的系统提示、`fallback.py` 的关键词表、
`planner.py` 的参数净化与 `transcode_service.py` 的分支里，四处口径互不一致
（`llm.py` 甚至写着"不支持 GIF"，而视频转 GIF 早已实现），用户问一个不支持的
能力时只能拿到一句笼统的"已完成"。

这里把边界集中成一份数据，三处消费同一份：
- `GET /api/capabilities` —— 前端「功能支持对照表」面板；
- `docs/FEATURE_SUPPORT.md` —— 人读版，由 `markdown()` 生成，`tests/test_capabilities.py`
  逐字节比对，文档与代码不会各说各话；
- `detect_unsupported_requests()` —— 计划期把"用户点名了但我们做不到"的诉求
  显式回给用户，而不是让计划悄悄少一步。

本模块只依赖 `limits` / `models` 两个叶子模块，因此 `planner` 可以放心 import 它
（`planner` 被 `transcode_service` 反向依赖，任何反向 import 都会成环）。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from .limits import GIF_MAX_COUNT, GIF_MAX_LENGTH, IMAGE_MAX_MB
from .models import IMAGE_OUTPUT_FORMATS, TARGET_CODECS, VIDEO_OUTPUT_FORMATS

SUPPORTED = "supported"
CONDITIONAL = "conditional"
UNSUPPORTED = "unsupported"

_STATUS_LABEL = {
    SUPPORTED: "支持",
    CONDITIONAL: "有条件支持",
    UNSUPPORTED: "不支持",
}

_SOURCE_LABEL = {"video": "视频", "image": "图片", "any": "通用"}


@dataclass(frozen=True)
class Capability:
    key: str
    name: str
    category: str
    status: str
    source: str  # video / image / any
    detail: str
    reason: str = ""


def _fmt_list(values: tuple[str, ...]) -> str:
    return " / ".join(values).upper()


CAPABILITIES: tuple[Capability, ...] = (
    # ── 视频：转码 ──
    Capability(
        "transcode.compress", "压缩到指定体积", "视频转码", SUPPORTED, "video",
        "目标体积 1–4096 MB；未提体积时不压缩。",
    ),
    Capability(
        "transcode.container", "转换容器格式", "视频转码", SUPPORTED, "video",
        f"可输出 {_fmt_list(VIDEO_OUTPUT_FORMATS)}；仅换容器时走流拷贝（不重编码），"
        "目标与源同格式时直接复用源文件。",
    ),
    Capability(
        "transcode.codec", "更换视频编码器", "视频转码", SUPPORTED, "video",
        f"可输出 {_fmt_list(TARGET_CODECS)}；仅在用户明确点名编码器时才重编码。",
    ),
    Capability(
        "transcode.resolution", "调整分辨率", "视频转码", SUPPORTED, "video",
        "source / 2160p / 1080p / 720p / 480p。",
    ),
    Capability(
        "transcode.audio", "视频转音频", "视频转码", SUPPORTED, "video",
        "可输出 MP3 / AAC / M4A / WAV / FLAC / OGG，码率 32k–512k。",
    ),
    # ── 视频：片段与画面 ──
    Capability(
        "video.clip", "按时间裁剪片段", "视频片段", SUPPORTED, "video",
        "快速（流拷贝）/ 精确（重编码）两种模式；越界时间自动收敛到片尾。",
    ),
    Capability(
        "video.highlight", "精彩片段自动识别裁剪", "视频片段", CONDITIONAL, "video",
        "抽帧交视觉模型选时间窗，最多 5 段，多段打包成带说明的 zip。",
        "依赖视觉模型可用；抽帧会以 base64 发送到模型服务（页面已明示）。"
        "模型没选出有效时间窗时任务直接失败并写明「未生成精彩片段」，不会假装成功。",
    ),
    Capability(
        "video.frames", "逐帧导出图片", "视频片段", SUPPORTED, "video",
        "按张数（1–120）/ 帧率 / 间隔 / 完整逐帧四种模式导出 PNG、JPG 或 HDR（AVIF/JXL）。",
    ),
    Capability(
        "video.gif", "视频转 GIF 动图", "视频片段", SUPPORTED, "video",
        "连续抽取 2–60 帧合成动图（不是全片均匀抽样的幻灯片），单次抽帧总预算 600 秒。",
    ),
    Capability(
        "video.thumbnail", "截帧 / 封面", "视频片段", SUPPORTED, "video",
        "1–120 张，长边 240–4096 像素；可要求 HDR 截图（10bit AVIF/JXL）。",
    ),
    Capability(
        "video.hdr_capture", "HDR 截图与逐帧", "视频片段", CONDITIONAL, "video",
        "额外产出 10bit AVIF / JXL 主文件。",
        "仅当源视频本身是 HDR 时才有意义；逐帧动态 HDR 元数据（CUVA 005.1）不随截图保留。",
    ),
    # ── 水印 ──
    Capability(
        "watermark.text", "文字水印", "水印", SUPPORTED, "any",
        "文案最多 48 字；位置 BottomRight / TopRight / BottomLeft / TopLeft / Center / Scroll / CenterScroll。",
    ),
    Capability(
        "watermark.image", "图片水印", "水印", CONDITIONAL, "any",
        "用已上传的 PNG / JPG / WEBP 素材，按画面短边自适应缩放。",
        "素材必须先上传成功；下载或解码失败时任务直接失败并说明原因，不会退化成无水印成品。",
    ),
    Capability(
        "watermark.tiled", "全屏斜纹水印", "水印", SUPPORTED, "any",
        "斜排文字 + 底纹线，可调角度、间距、颜色、不透明度。",
    ),
    Capability(
        "watermark.invisible", "隐形水印（盲水印）", "水印", CONDITIONAL, "image",
        "DWT-DCT 盲水印，两档：invisible 护画质、invisible_robust 抗压缩。",
        "只支持图片。视频逐帧 DWT 在无 GPU 机器上太慢、H.264 量化又会削弱系数，"
        "因此视频会明确跳过并记账，不退化成看得见的斜纹。",
    ),
    Capability(
        "watermark.multi", "多重水印", "水印", SUPPORTED, "any",
        "一份计划最多 7 份水印（位置 + 样式不同的各算一份）；超出部分会被拒绝并明确告知。",
    ),
    Capability(
        "watermark.remove", "去除已有水印", "水印", UNSUPPORTED, "any",
        "",
        "只能叠加水印，不能从已有画面里抹掉水印或字幕。",
    ),
    # ── 图片 ──
    Capability(
        "image.format", "图片换格式", "图片", SUPPORTED, "image",
        f"可输出 {_fmt_list(IMAGE_OUTPUT_FORMATS)}；AVIF 需本机有 avifenc 才能保留透明通道。",
    ),
    Capability(
        "image.resize", "图片缩放", "图片", SUPPORTED, "image",
        "按宽度 / 最大边 / 百分比缩放，输出 PNG / JPG / JPEG / WEBP。",
    ),
    Capability(
        "image.gif", "多图合成 GIF", "图片", SUPPORTED, "image",
        f"一次最多 {GIF_MAX_COUNT} 张，长边不超过 {GIF_MAX_LENGTH} 像素。",
    ),
    # ── 产物 ──
    Capability(
        "artifact.bundle", "打包下载", "产物", SUPPORTED, "any",
        "把所有产物压成一个 zip；精彩片段任务本身就会打包成一个带说明的 zip。",
    ),
    Capability(
        "artifact.report", "处理报告", "产物", SUPPORTED, "any",
        "汇总处理指标；临时凭证（签名链接、STS token）不写进报告。",
    ),
    Capability(
        "artifact.ttl", "下载链接有效期", "产物", CONDITIONAL, "any",
        "产物存入 OBS 后签发限时下载链接，到期自动删除。",
        "链接过期后需要重新生成任务；产物不会长期保留。",
    ),
    # ── 平台边界 ──
    Capability(
        "platform.upload", "上传格式", "平台", SUPPORTED, "any",
        f"视频 MP4 / MOV / M4V / WebM / MKV；图片 PNG / JPG / WEBP / AVIF，"
        f"单张图片不超过 {IMAGE_MAX_MB} MB。",
    ),
    Capability(
        "platform.webm_output", "输出 WebM / AVI / FLV 等容器", "平台", UNSUPPORTED, "video",
        "",
        f"输出容器只支持 {_fmt_list(VIDEO_OUTPUT_FORMATS)}；WebM 可以作为输入。",
    ),
    Capability(
        "platform.subtitle", "字幕 / 转录 / 语音识别", "平台", UNSUPPORTED, "video",
        "",
        "没有字幕生成、语音转文字或文字提取能力。",
    ),
    Capability(
        "platform.fingerprint", "视频指纹 / 内容比对", "平台", UNSUPPORTED, "video",
        "",
        "不做视频指纹、DNA 或相似度比对。",
    ),
    Capability(
        "platform.moderation", "内容审核", "平台", UNSUPPORTED, "any",
        "",
        "没有内容审核、涉黄涉暴检测；上传与处理的内容由用户自行负责。",
    ),
    Capability(
        "platform.cancel", "取消已提交的任务", "平台", UNSUPPORTED, "any",
        "",
        "转码提交后不可取消，只能等它跑完。",
    ),
    Capability(
        "platform.delete", "删除源文件或产物", "平台", UNSUPPORTED, "any",
        "",
        "用户不能删除已上传的素材或已生成的产物；产物按有效期自动清理。",
    ),
    Capability(
        "platform.state", "任务状态跨重启保留", "平台", UNSUPPORTED, "any",
        "",
        "任务与票据是单实例内存态，服务重启后丢失。",
    ),
)

_BY_KEY = {cap.key: cap for cap in CAPABILITIES}


def get(key: str) -> Capability | None:
    return _BY_KEY.get(key)


def as_dict() -> dict:
    """给 GET /api/capabilities 的下发体。"""
    return {
        "capabilities": [asdict(cap) for cap in CAPABILITIES],
        "status_labels": dict(_STATUS_LABEL),
        "counts": {
            status: sum(1 for cap in CAPABILITIES if cap.status == status)
            for status in (SUPPORTED, CONDITIONAL, UNSUPPORTED)
        },
    }


def markdown() -> str:
    """生成 docs/FEATURE_SUPPORT.md 的正文（不含生成时间戳，便于逐字节比对）。"""
    lines = [
        "# 功能支持对照表",
        "",
        "> 本文件由 `app/capabilities.py` 的 `markdown()` 生成，**不要手改**。",
        "> 改能力边界请改 `app/capabilities.py`，然后运行",
        "> `uv run python -c \"from app import capabilities; print(capabilities.markdown())\"` 覆盖本文件；",
        "> `tests/test_capabilities.py` 会逐字节比对，防止文档与代码各说各话。",
        "",
        "状态含义：**支持** = 直接可用；**有条件支持** = 满足前提才可用，前提写在「说明」里；",
        "**不支持** = 明确不做，计划期就会告诉用户，不会假装完成。",
        "",
        "源类型：视频 / 图片 / 通用。",
        "",
    ]
    categories: list[str] = []
    for cap in CAPABILITIES:
        if cap.category not in categories:
            categories.append(cap.category)
    for category in categories:
        lines += [
            f"## {category}",
            "",
            "| 能力 | 源类型 | 状态 | 说明 |",
            "|---|---|---|---|",
        ]
        for cap in CAPABILITIES:
            if cap.category != category:
                continue
            detail = cap.detail or cap.reason
            if cap.detail and cap.reason:
                detail = f"{cap.detail} **限制**：{cap.reason}"
            lines.append(
                f"| {cap.name} | {_SOURCE_LABEL.get(cap.source, cap.source)} "
                f"| {_STATUS_LABEL[cap.status]} | {detail} |"
            )
        lines.append("")
    lines += [
        "## 不支持时会发生什么",
        "",
        "- **计划期**（`POST /api/plans`）：用户点名了做不到的诉求时，响应的 `plan.unsupported`",
        "  会列出每一条「什么没做、为什么」，前端在计划确认区直接展示，而不是只塞进底部提示。",
        "- **执行期**（`POST /api/transcode`）：请求过但没落地的步骤记入 `skipped_steps`，",
        "  `partial=true` 表示「部分完成」；如果什么都没产出、成品只是把源文件原样递回去，",
        "  任务直接判失败并写明原因。",
        "",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 计划期：用户点名了但做不到的诉求
# ---------------------------------------------------------------------------

_UNSUPPORTED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "platform.webm_output",
        re.compile(
            r"(?:转成|转为|转换成|转换为|输出|导出|另存为|保存为|存成|换成|改成)"
            r"\s*(?:视频|文件|格式)?\s*"
            # 结尾不能跟 ASCII 字母数字（否则 "webmfoo" 也会命中），但允许紧跟中文。
            r"(webm|avi|flv|wmv|rmvb|rm|3gp|ts|m4v|mpg|mpeg|vob|asf|f4v|ogv)(?![a-z0-9])"
        ),
    ),
    (
        "platform.subtitle",
        re.compile(r"(字幕|转录|语音识别|语音转文字|提取文字|文本提取|srt\b|ass\b)"),
    ),
    (
        "platform.fingerprint",
        re.compile(r"(视频指纹|内容指纹|视频dna|相似视频|视频比对|查重)"),
    ),
    (
        "platform.moderation",
        re.compile(r"(内容审核|鉴黄|涉黄|违规检测|敏感内容检测|审核一下)"),
    ),
    (
        "platform.cancel",
        re.compile(r"(取消(?:转码|任务|处理)|停止任务|中止转码|中途停止)"),
    ),
    (
        "platform.delete",
        # 动词在前（删除源文件）与宾语在前（源文件删除掉）两种语序都要认。
        re.compile(
            r"(?:删除|删掉|清空|清理)(?:掉|了)?(?:源|原|上传)?(?:文件|视频|素材)"
            r"|(?:源|原|上传)?(?:文件|视频|素材)(?:删除|删掉|清空)(?:掉|了)?"
        ),
    ),
    (
        "watermark.remove",
        re.compile(
            r"(?:去除|去掉|删除|消除|抹掉|抹去|去)水印"
            r"|水印(?:去除|去掉|删除|消除|抹掉|抹去)"
        ),
    ),
)

# 视频 + 隐形水印：能力本身存在，但只对图片生效，必须在计划期就讲清。
_VIDEO_INVISIBLE = re.compile(r"(视频|影片|片子|录屏)")
_INVISIBLE = re.compile(r"(隐形水印|不可见水印|暗水印|盲水印)")


def detect_unsupported_requests(prompt: str) -> list[dict[str, str]]:
    """从用户原始需求里找出「点名了但我们做不到」的诉求。

    只报能确定做不到的：宁可少报，也不要对支持的能力误报"不支持"——
    误报会让用户以为功能坏了，比漏报更糟。
    """
    text = re.sub(r"\s+", "", str(prompt or "").lower())
    if not text:
        return []
    found: list[dict[str, str]] = []
    seen: set[str] = set()
    for key, pattern in _UNSUPPORTED_PATTERNS:
        cap = _BY_KEY[key]
        match = pattern.search(text)
        if match is None or key in seen:
            continue
        seen.add(key)
        found.append({
            "key": key,
            "name": cap.name,
            "requested": match.group(0),
            "reason": cap.reason or cap.detail,
        })
    if _VIDEO_INVISIBLE.search(text) and _INVISIBLE.search(text) and "watermark.invisible" not in seen:
        cap = _BY_KEY["watermark.invisible"]
        found.append({
            "key": "watermark.invisible",
            "name": f"{cap.name}（视频）",
            "requested": "视频隐形水印",
            "reason": cap.reason,
        })
    return found
