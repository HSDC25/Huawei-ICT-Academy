from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .limits import GIF_MAX_COUNT, GIF_MAX_LENGTH, GIF_MIN_LENGTH

ToolName = Literal[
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
    "local.transcode",
    "local.watermark",
    "local.thumbnail",
    "local.report",
    "local.bundle",
]

# 目标格式白名单（2026-11-28「格式转换」）。
# 取值对齐 MyApplication2 主页的格式表（ConverterModels.ets 的 IMAGE_FORMATS /
# VIDEO_FORMATS）：图片 JPG/PNG/WebP，视频 MP4/MKV/MOV。AVIF 不做输出——
# 无 GPU 机器上 libaom 编一张 1080p 要十几秒，放进交互链路不划算。
#
# 放在 models 里而不是 transcode_service：planner 要用它做参数净化，
# 而 transcode_service 已经反过来 import planner，写在任一侧都会成环。
IMAGE_OUTPUT_FORMATS = ("png", "jpg", "webp", "avif")
VIDEO_OUTPUT_FORMATS = ("mp4", "mkv", "mov")

_TARGET_FORMAT_ALIASES = {
    "jpeg": "jpg",
    "pjpeg": "jpg",
    "matroska": "mkv",
    "m4v": "mp4",
    "quicktime": "mov",
}


_CODEC_ALIASES = {
    "h264": "h264", "h.264": "h264", "avc": "h264", "x264": "h264",
    "h265": "hevc", "h.265": "hevc", "hevc": "hevc", "x265": "hevc",
    "av1": "av1",
}
TARGET_CODECS = ("h264", "hevc", "av1")


def normalize_target_codec(raw: Any) -> str:
    """归一化目标编码器；空串/未识别返回空串（= 保持源编码，不重新编码）。"""
    token = str(raw or "").strip().lower().lstrip(".")
    token = _CODEC_ALIASES.get(token, token)
    return token if token in TARGET_CODECS else ""


def normalize_target_format(raw: Any, allowed: tuple[str, ...]) -> str:
    """把用户/模型给的目标格式归一化，非法值返回空串（= 保持源格式）。

    只判断"认不认得"，不做猜测：给图片指定 mkv 时返回空串，让调用方走默认
    路径，而不是硬塞一个扩展名把产物写成打不开的文件。
    """
    token = str(raw or "").strip().lower().lstrip(".")
    token = _TARGET_FORMAT_ALIASES.get(token, token)
    return token if token in allowed else ""


class MediaInfo(BaseModel):
    # kind / probe_status 都要容纳 "image"：上传单张图片时服务端就是这么标的，
    # 前端把上传响应原样回传过来。曾经 Literal 只认 ok/unknown，单图用户
    # 一提交计划就被 pydantic 拦成 422（2026-11-21 定位）。
    kind: Literal["upload", "sample", "local", "image"] = "sample"
    upload_id: str | None = None
    filename: str = "bukaopu-demo.mp4"
    content_type: str = "video/mp4"
    size_bytes: int = 0
    size_mb: float = 0.0
    # 红队 R-18/R-21：客户端尺寸/时长只作为展示值，但仍要有物理上界，
    # 避免 1×1 或 86400s 这类值把预算估算带偏（真正以 ffprobe 结果为准）。
    duration_seconds: float | None = Field(default=None, ge=0, le=86400)
    width: int | None = Field(default=None, ge=1, le=8192)
    height: int | None = Field(default=None, ge=1, le=8192)
    codec: str | None = None
    preview_url: str | None = None
    probe_status: Literal["ok", "unknown", "image"] = "unknown"
    is_image: bool = False
    is_hdr: bool | None = None
    hdr_type: str | None = None
    color_primaries: str | None = None
    color_transfer: str | None = None

    @model_validator(mode="after")
    def fill_size_mb(self) -> MediaInfo:
        if self.size_mb <= 0 and self.size_bytes > 0:
            self.size_mb = round(self.size_bytes / (1024 * 1024), 2)
        # 单图标记不能靠调用方记得传 is_image：前端只用 kind/probe_status/content_type
        # 标"这是图片"，漏传 is_image 会让 normalize_plan 给静图补一层容器转码，
        # 结果一张图被转成 0.04 秒的 mp4（2026-11-22 复现）。
        if not self.is_image:
            self.is_image = (
                self.kind == "image"
                or self.probe_status == "image"
                or str(self.content_type or "").lower().startswith("image/")
            )
        return self


class ImageResizeRequest(BaseModel):
    upload_id: str = Field(min_length=1, max_length=64, pattern=r"^[0-9a-zA-Z_\-]+$")
    filename: str = Field(default="image.png", max_length=255)
    width: int = Field(default=0, ge=0, le=8192)
    height: int = Field(default=0, ge=0, le=8192)
    max_length: int = Field(default=0, ge=0, le=8192)
    percent: int = Field(default=0, ge=0, le=1000)
    fmt: str = Field(default="", max_length=8)


class GifBuildRequest(BaseModel):
    # 阈值来自 app/limits.py（前后端单一来源）；前端经 /api/health 的 limits 字段拿到同一份值。
    upload_ids: list[str] = Field(min_length=1, max_length=GIF_MAX_COUNT)
    @field_validator("upload_ids")
    @classmethod
    def _validate_ids(cls, v):
        import re
        for uid in v:
            if not re.match(r"^[0-9a-zA-Z_\-]+$", uid):
                raise ValueError(f"非法 upload_id: {uid}")
        return v
    filenames: list[str] = Field(default_factory=list, max_length=GIF_MAX_COUNT)
    filename: str = Field(default="frame.png", max_length=255)
    fps: float = Field(default=2.0, ge=0.1, le=30)
    loop: int = Field(default=0, ge=0, le=1000)
    max_length: int = Field(default=GIF_MAX_LENGTH, ge=GIF_MIN_LENGTH, le=1920)


class GifFramesRequest(BaseModel):
    upload_id: str = Field(min_length=1, max_length=64, pattern=r"^[0-9a-zA-Z_\-]+$")
    filename: str = Field(default="anim.gif", max_length=255)
    fmt: str = Field(default="png", max_length=4)


class ClipRequest(BaseModel):
    upload_id: str = Field(min_length=1, max_length=64, pattern=r"^[0-9a-zA-Z_\-]+$")
    filename: str = Field(default="video.mp4", max_length=255)
    start: float = Field(default=0, ge=0, le=100000)
    end: float = Field(default=0, ge=0, le=100000)
    duration: float = Field(default=0, ge=0, le=100000)
    precise: bool = Field(default=False)


class HighlightRequest(BaseModel):
    upload_id: str = Field(min_length=1, max_length=64, pattern=r"^[0-9a-zA-Z_\-]+$")
    filename: str = Field(default="video.mp4", max_length=255)
    duration: float = Field(default=0, ge=0, le=100000)
    interval: float = Field(default=10, ge=1, le=120)
    top_k: int = Field(default=2, ge=1, le=5)
    instruction: str = Field(default="", max_length=200)


class PlanRequest(BaseModel):
    prompt: str = Field(min_length=2, max_length=1200)

    @field_validator("prompt")
    @classmethod
    def clean_prompt(cls, value: str) -> str:
        value = " ".join(value.split()).strip()
        if not value:
            raise ValueError("请输入具体需求")
        return value


class LocalPlanRequest(BaseModel):
    prompt: str = Field(min_length=2, max_length=1200)
    media: MediaInfo

    @field_validator("prompt")
    @classmethod
    def clean_prompt(cls, value: str) -> str:
        value = " ".join(value.split()).strip()
        if not value:
            raise ValueError("请输入具体需求")
        return value


class ActionStep(BaseModel):
    id: str
    tool: ToolName
    title: str
    description: str
    params: dict[str, Any] = Field(default_factory=dict)


class UnsupportedItem(BaseModel):
    """计划里「点名了但做不到 / 被丢掉」的一条。

    2026-12-12 用户反馈「不支持的功能没有明确的返回」：以前这些情况要么静默丢弃
    （未知工具、超限水印、步骤截断），要么静默降级（非法格式回落到默认），用户只看到
    一个"完成"。现在每一条都落到这里，前端在计划确认区直接展示。
    """

    key: str = ""
    name: str
    reason: str
    requested: str = ""


class AgentPlan(BaseModel):
    title: str
    summary: str
    preset: str = "custom"
    confidence: float = 0.7
    pipeline: list[ActionStep]
    warnings: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    unsupported: list[UnsupportedItem] = Field(default_factory=list)


class Stage(BaseModel):
    id: str
    tool: str
    title: str
    detail: str
    status: Literal["queued", "running", "succeeded", "warning", "failed"] = "succeeded"
    duration_ms: int = 0
    params: dict[str, Any] = Field(default_factory=dict)


class Metrics(BaseModel):
    input_size_mb: float
    output_size_mb: float
    compression_ratio: float
    duration_seconds: float | None = None
    screenshot_count: int = 0
    simulated_elapsed_seconds: float = 0.0
    target_size_mb: float | None = None


class ExecutionResult(BaseModel):
    mode: Literal["simulation", "remote"]
    stages: list[Stage]
    metrics: Metrics
    output_filename: str
    mpc_requests: list[dict[str, Any]]
    disclaimer: str


class PlannerInfo(BaseModel):
    mode: Literal["llm", "fallback"]
    model: str
    label: str
    reason: str | None = None
    # 思考能力位：forced = 模型强制思考，不能靠关思考省额度，只能给足 max_tokens
    thinking_mode: str = "forced"


class JobResponse(BaseModel):
    job_id: str
    status: Literal["succeeded"]
    team_name: str
    created_at: str
    planner: PlannerInfo
    plan: AgentPlan
    execution: ExecutionResult
    media: MediaInfo
    plan_download_url: str


class LocalPlanResponse(BaseModel):
    plan_id: str
    status: Literal["planned"]
    mode: Literal["server-ffmpeg"]
    team_name: str
    created_at: str
    planner: PlannerInfo
    plan: AgentPlan
    media: MediaInfo
    note: str
    plan_download_url: str


class HealthResponse(BaseModel):
    status: str
    app: str
    team_name: str
    llm_configured: bool
    llm_model: str
    llm_provider: str
    mpc_mode: str
    real_mpc_configured: bool
    llm_key_valid: bool = True
    llm_key_error: str = ""
    thinking_mode: str = "forced"
    # 前后端共享的上传/合成阈值（app/limits.py）。前端启动时读这份值，
    # 不再自己写死常量——避免改后端忘改前端导致"前端放过、后端 422"。
    limits: dict[str, int] = Field(default_factory=dict)
class SessionRequest(BaseModel):
    # 二选一：登录链接 ticket，或集体口令 access_token（兑换成独立 session token）
    ticket: str = Field(default="", max_length=400)
    access_token: str = Field(default="", max_length=512)


class SessionResponse(BaseModel):
    token: str
    expires_in: int
