from __future__ import annotations

import logging
import os
import re
import shutil
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _find_dovi_tool() -> str:
    """定位 dovi_tool：显式环境变量 > PATH > 项目 .tools/。"""
    explicit = os.getenv("DOVI_TOOL_PATH", "").strip()
    if explicit:
        return explicit
    found = shutil.which("dovi_tool")
    if found:
        return found
    local = BASE_DIR / ".tools" / ("dovi_tool.exe" if os.name == "nt" else "dovi_tool")
    return str(local) if local.exists() else ""


def _find_avifenc() -> str:
    """定位 avifenc：显式环境变量 > PATH > 项目 .tools/（本机开发用）。"""
    explicit = os.getenv("AVIFENC_PATH", "").strip()
    if explicit:
        return explicit
    found = shutil.which("avifenc")
    if found:
        return found
    local = BASE_DIR / ".tools" / ("avifenc.exe" if os.name == "nt" else "avifenc")
    return str(local) if local.exists() else ""
logger = logging.getLogger("bukaopu.config")


def _load_local_env(path: Path) -> None:
    """读取简单 KEY=VALUE 形式的 .env，避免把密钥写进代码。"""
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


_load_local_env(BASE_DIR / ".env")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("配置 %s=%r 不是整数，已回退默认值 %s", name, raw, default)
        return default


def _clamp_int(name: str, value: int, low: int, high: int) -> int:
    if value < low or value > high:
        logger.warning("配置 %s=%s 超出 [%s, %s]，已收敛到边界值", name, value, low, high)
        return max(low, min(value, high))
    return value


_API_KEY_RE = re.compile(r"^[\x21-\x7E]+$")


def _clean_api_key(raw: str) -> str:
    """去掉首尾空白；含零宽字符等非法字符时给出可解释告警，而不是换远端 401。"""
    value = raw.strip()
    if value and not _API_KEY_RE.fullmatch(value):
        logger.warning("LLM API Key 含非法字符（可能复制时带入零宽字符），已按未配置处理")
    return value


def _default_user_agent() -> str:
    """产品身份只含公开信息：版本号取自包元数据，避免手抄漂移。"""
    version = "0.1.0"
    try:
        with (BASE_DIR / "pyproject.toml").open("rb") as fh:
            version = tomllib.load(fh).get("project", {}).get("version", version)
    except (OSError, tomllib.TOMLDecodeError):
        pass
    return f"bukaopu-media/{version} (+https://github.com/HSDC25/Huawei-ICT-Academy)"


@dataclass(frozen=True)
class Settings:
    app_name: str = os.getenv("APP_NAME", "靠谱的不靠谱工坊")
    team_name: str = os.getenv("APP_TEAM_NAME", "不靠谱队")

    # 大模型：默认使用 LongCat OpenAI 兼容接口。
    # 华为云 MaaS 专用（新开 key，便于分开统计；填了 MAAS_BUKAOPU_KEY 即优先走 MaaS）
    _maas_key: str = field(default_factory=lambda: os.getenv("MAAS_BUKAOPU_KEY", "").strip())
    llm_provider: str = field(
        default_factory=lambda: (
            "MaaS" if os.getenv("MAAS_BUKAOPU_KEY", "").strip()
            else os.getenv("LLM_PROVIDER", "LongCat").strip() or "LongCat"
        )
    )
    llm_api_key: str = field(
        default_factory=lambda: _clean_api_key(
            os.getenv("MAAS_BUKAOPU_KEY", "").strip()
            or os.getenv("LLM_API_KEY", "").strip()
            or os.getenv("MAAS_API_KEY", "").strip()
        )
    )
    llm_base_url: str = field(
        default_factory=lambda: (
            (os.getenv("MAAS_BUKAOPU_BASE_URL", "").strip()
             if os.getenv("MAAS_BUKAOPU_KEY", "").strip() else "")
            or os.getenv("LLM_BASE_URL", "").strip()
            or os.getenv("MAAS_BASE_URL", "").strip()
            or "https://api.longcat.chat/openai/v1"
        ).rstrip("/")
    )
    llm_model: str = field(
        default_factory=lambda: (
            (os.getenv("MAAS_BUKAOPU_MODEL", "").strip()
             if os.getenv("MAAS_BUKAOPU_KEY", "").strip() else "")
            or os.getenv("LLM_MODEL", "").strip()
            or os.getenv("MAAS_MODEL", "").strip()
            or "LongCat-2.5"
        ).strip()
    )
    llm_timeout_seconds: int = field(
        default_factory=lambda: _clamp_int(
            "LLM_TIMEOUT_SECONDS",
            _env_int("LLM_TIMEOUT_SECONDS", _env_int("MAAS_TIMEOUT_SECONDS", 35)),
            5,
            120,
        )
    )
    llm_total_budget_seconds: int = field(
        default_factory=lambda: _clamp_int(
            "LLM_TOTAL_BUDGET_SECONDS", _env_int("LLM_TOTAL_BUDGET_SECONDS", 45), 5, 300
        )
    )
    llm_max_retries: int = field(
        default_factory=lambda: max(0, min(5, _env_int("LLM_MAX_RETRIES", 3)))
    )
    # 模型思考能力位：forced = 强制思考（关不掉，必须给足 max_tokens）
    llm_thinking_mode: str = field(
        default_factory=lambda: os.getenv("LLM_THINKING_MODE", "forced").strip() or "forced"
    )
    llm_user_agent: str = field(
        default_factory=lambda: os.getenv("LLM_USER_AGENT", "").strip() or _default_user_agent()
    )
    # 媒体端点并发闸（与按速率的 SlidingWindowLimiter 互补：限流管速率，闸管并发）
    media_concurrency: int = field(
        default_factory=lambda: _clamp_int("MEDIA_CONCURRENCY", _env_int("MEDIA_CONCURRENCY", 2), 1, 8)
    )
    # 异步转码并发闸（SEC-03）：/api/transcode 是"起线程就跑"，没有闸时多 IP 或共享口令
    # 下 FFmpeg 进程数无界，8192² 水印画布 + 完整逐帧几条就能把 8 核机打满。
    # 取不到名额直接 429，不排队 —— 排队会让前端轮询等一个永远不动的 queued。
    transcode_concurrency: int = field(
        default_factory=lambda: _clamp_int(
            "TRANSCODE_CONCURRENCY", _env_int("TRANSCODE_CONCURRENCY", 2), 1, 8
        )
    )
    # R-19：单任务墙钟预算（秒）。complete 逐帧在大磁盘机器上可能跑数小时，
    # 给整个 transcode() 一个上限，超时按 failed 收尾，不无限占用并发名额。
    # AVIF 真透明依赖 libavif 的 avifenc（ffmpeg 自带 AVIF 编码会丢 alpha）
    avifenc_path: str = field(default_factory=_find_avifenc)
    # Dolby Vision RPU 抽取/注入（ffmpeg 重编码不会自动保留 DV 元数据）
    dovi_tool_path: str = field(default_factory=_find_dovi_tool)
    transcode_max_seconds: int = field(
        default_factory=lambda: _clamp_int(
            "TRANSCODE_MAX_SECONDS", _env_int("TRANSCODE_MAX_SECONDS", 7200), 60, 86400
        )
    )
    # 完整逐帧不设固定帧数上限：按"可用磁盘 + 可用内存"动态折算可导出的帧数。
    # frame_budget_mb=0 表示自动（min(磁盘剩余*0.6, 可用内存*0.35)）；显式指定则作为硬预算。
    frame_budget_mb: int = field(
        default_factory=lambda: max(0, _env_int("FRAME_BUDGET_MB", 0))
    )
    rate_limit_plans_per_minute: int = field(
        default_factory=lambda: max(1, _env_int("RATE_LIMIT_PLANS_PER_MINUTE", 12))
    )
    rate_limit_jobs_per_minute: int = field(
        default_factory=lambda: max(1, _env_int("RATE_LIMIT_JOBS_PER_MINUTE", 6))
    )
    # 上传会话单独限流：多图合成 GIF 一次最多 60 张，每张 init + complete 两个请求，
    # 沿用 jobs 的 6/min 会在第 3 张就被 429 打回（实测）。
    rate_limit_uploads_per_minute: int = field(
        default_factory=lambda: max(1, _env_int("RATE_LIMIT_UPLOADS_PER_MINUTE", 180))
    )
    # 票据下载单独限流（SEC-02）：/api/files/{token} 是 GET，不走中间件里只管
    # POST/PUT 的那套；每命中一次就要从 OBS 完整拉一遍对象，同一条票据一小时内
    # 可无限次触发，等于任意访客都能放大带宽与磁盘 IO。
    rate_limit_downloads_per_minute: int = field(
        default_factory=lambda: max(1, _env_int("RATE_LIMIT_DOWNLOADS_PER_MINUTE", 30))
    )
    store_ttl_seconds: int = field(
        default_factory=lambda: max(60, _env_int("STORE_TTL_SECONDS", 3600))
    )
    max_stored_items: int = field(
        default_factory=lambda: max(10, min(5000, _env_int("MAX_STORED_ITEMS", 500)))
    )
    trust_proxy_headers: bool = field(
        default_factory=lambda: os.getenv("TRUST_PROXY_HEADERS", "0").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    access_token: str = field(default_factory=lambda: os.getenv("ACCESS_TOKEN", "").strip())
    # H-2 安全修复：DOWNLOAD_SECRET 必须独立配置，不再回退到 ACCESS_TOKEN
    download_secret: str = field(
        default_factory=lambda: os.getenv("DOWNLOAD_SECRET", "").strip()
    )
    # 沙箱→服务端 转码回调：共享密钥（服务端与沙箱配同一个值，各自从环境变量读，不入库）。
    # 为空时回调端点直接 404（不暴露），沙箱侧也不会发起回调。
    callback_secret: str = field(
        default_factory=lambda: os.getenv("CALLBACK_SECRET", "").strip()
    )
    # 沙箱侧：转码完成后回调本服务（服务端主机地址）的地址，如 https://<你的域名或IP>。
    # 为空表示本机转码或未启用回调（服务端主机自身不设这个值）。
    transcode_callback_url: str = field(
        default_factory=lambda: os.getenv("TRANSCODE_CALLBACK_URL", "").strip().rstrip("/")
    )
    # 服务端侧：把转码任务转发给沙箱执行的地址（拆分式部署）。
    # 为空 = 本机转码（现状）。配置后 /api/transcode 不再起本地 FFmpeg，而是把
    # 整份已归一化的计划签名后 POST 给沙箱，由沙箱跑完再回调终态。
    transcode_sandbox_url: str = field(
        default_factory=lambda: os.getenv("TRANSCODE_SANDBOX_URL", "").strip().rstrip("/")
    )
    # 转发只等沙箱"受理"（起线程就返回），不等转码跑完；超时按未受理处理。
    transcode_dispatch_timeout_seconds: int = field(
        default_factory=lambda: _clamp_int(
            "TRANSCODE_DISPATCH_TIMEOUT_SECONDS",
            _env_int("TRANSCODE_DISPATCH_TIMEOUT_SECONDS", 15),
            3,
            60,
        )
    )
    # P1-a：集体口令（ACCESS_TOKEN）是否允许**直接**作为访问身份。
    # 默认关闭：口令只能在 /api/session 里当「登录凭证」换取每人独立的 session token，
    # 之后按会话隔离。置 1 则回到旧行为（同一口令=同一主体，组内不隔离），按需启用。
    allow_shared_access_token: bool = field(
        default_factory=lambda: os.getenv("ALLOW_SHARED_ACCESS_TOKEN", "0").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    # P1-c：未配置任何访问控制时是否允许启动（仅限本地开发）。
    # 默认 0：ACCESS_TOKEN 与 DOWNLOAD_SECRET 都为空时启动直接报错，
    # 避免误把无鉴权实例部署到公网（审计 S2-09）。
    allow_insecure_access: bool = field(
        default_factory=lambda: os.getenv("ALLOW_INSECURE_ACCESS", "0").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    # P1-d：上传全局预算（区别于单文件上限），防止多会话并发把磁盘打满（审计 S2-04）。
    upload_total_max_mb: int = field(
        default_factory=lambda: _env_int("UPLOAD_TOTAL_MAX_MB", 20480)
    )
    upload_min_free_mb: int = field(
        default_factory=lambda: _env_int("UPLOAD_MIN_FREE_MB", 5120)
    )
    upload_process_concurrency: int = field(
        default_factory=lambda: max(1, _env_int("UPLOAD_PROCESS_CONCURRENCY", 2))
    )
    # 上传 init 阶段是否预检 OBS 凭证（凭证过期时立刻拒绝，避免传完才失败）。
    # 默认开；测试/本地无有效凭证的环境设 OBS_ACCESS_PRECHECK=0 关闭。
    obs_access_precheck: bool = field(
        default_factory=lambda: os.getenv("OBS_ACCESS_PRECHECK", "1").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    allow_insecure_downloads: bool = field(
        default_factory=lambda: os.getenv("ALLOW_INSECURE_DOWNLOADS", "0").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    # 同源下载票据（/api/files/{token} 与计划 JSON）URL 的签名有效期。
    # 2026-11-24 修正：这里是用户**实际点击**的下载链接，旧默认 600s（10 分钟）
    # 与 index.html / terms / privacy 承诺的「1 小时有效」冲突 —— 对象还在 OBS、
    # 票据也还在内存，链接却先 403「下载链接已失效」。默认改为 3600 与承诺一致；
    # main._download_url() 再按 store_ttl / signed_url_ttl 取最小值兜底。
    download_ttl_seconds: int = field(
        default_factory=lambda: max(60, min(3600, _env_int("DOWNLOAD_TTL_SECONDS", 3600)))
    )
    access_email_to: str = field(
        default_factory=lambda: os.getenv("ACCESS_EMAIL_TO", "").strip()
    )
    login_ticket_ttl_seconds: int = field(
        default_factory=lambda: max(60, min(1800, _env_int("LOGIN_TICKET_TTL_SECONDS", 900)))
    )
    session_ttl_seconds: int = field(
        default_factory=lambda: max(300, min(86400, _env_int("SESSION_TTL_SECONDS", 43200)))
    )
    # 对外可访问的服务地址（用于生成访问邮件里的绝对链接）。
    # 必须由部署方通过 PUBLIC_BASE_URL 显式配置；留空时发信脚本会明确报错，
    # 而不是拼出一个指向错误主机的链接。
    public_base_url: str = field(
        default_factory=lambda: os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    )
    smtp_host: str = field(default_factory=lambda: os.getenv("SMTP_HOST", "").strip())
    smtp_port: int = field(default_factory=lambda: max(1, _env_int("SMTP_PORT", 465)))
    smtp_user: str = field(default_factory=lambda: os.getenv("SMTP_USER", "").strip())
    smtp_password: str = field(default_factory=lambda: os.getenv("SMTP_PASSWORD", "").strip())
    smtp_from: str = field(
        default_factory=lambda: (
            os.getenv("SMTP_FROM", "").strip() or os.getenv("SMTP_USER", "").strip()
        )
    )
    smtp_ssl: bool = field(
        default_factory=lambda: os.getenv("SMTP_SSL", "1").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    smtp_starttls: bool = field(
        default_factory=lambda: os.getenv("SMTP_STARTTLS", "0").strip().lower()
        in {"1", "true", "yes", "on"}
    )

    # 服务端 FFmpeg + OBS 模式（mpc_* 字段仅为兼容保留，不再调用华为云 MPC）。
    mpc_region: str = field(
        default_factory=lambda: os.getenv("MPC_REGION", "cn-southwest-2")
    )
    mpc_endpoint: str = field(default_factory=lambda: os.getenv("MPC_ENDPOINT", ""))
    mpc_project_id: str = field(default_factory=lambda: os.getenv("MPC_PROJECT_ID", ""))
    mpc_trans_template_id: str = field(
        default_factory=lambda: os.getenv("MPC_TRANS_TEMPLATE_ID", "")
    )
    obs_bucket: str = field(default_factory=lambda: os.getenv("OBS_BUCKET", ""))
    obs_location: str = field(
        default_factory=lambda: os.getenv("OBS_LOCATION", os.getenv("MPC_REGION", "cn-southwest-2"))
    )

    # 双桶架构：原始上传桶 vs 成品桶（成品仅在转码成功后写入）
    obs_bucket_upload: str = field(
        default_factory=lambda: (os.getenv("OBS_BUCKET_UPLOAD") or os.getenv("OBS_BUCKET", "")).strip()
    )
    obs_bucket_done: str = field(
        default_factory=lambda: (os.getenv("OBS_BUCKET_DONE") or os.getenv("OBS_BUCKET", "")).strip()
    )
    # 存储桶容量与拦截阈值：桶总容量 20 GB，累计占用超过 10 GB 就拒绝新任务。
    # 说明：双桶（上传桶 + 成品桶）合计计算；两值都可按实际套餐调整。
    obs_quota_mb: int = field(
        default_factory=lambda: max(1024, _env_int("OBS_QUOTA_MB", 20480))
    )
    obs_block_mb: int = field(
        default_factory=lambda: max(1, _env_int("OBS_BLOCK_MB", 10240))
    )
    # 短时签名链接有效期（秒）：成品 1 小时（与 terms/privacy 一致）；过期后若开启自动删除则立即删除对应对象
    signed_url_ttl_seconds: int = field(
        default_factory=lambda: max(60, min(86400, _env_int("SIGNED_URL_TTL_SECONDS", 3600)))
    )
    # 源文件预览链接有效期（秒）：协议承诺「预览 10 分钟」，与成品分开配置
    preview_url_ttl_seconds: int = field(
        default_factory=lambda: max(60, min(86400, _env_int("PREVIEW_URL_TTL_SECONDS", 600)))
    )
    auto_delete_after_expiry: bool = field(
        default_factory=lambda: os.getenv("AUTO_DELETE_AFTER_EXPIRY", "1").strip().lower()
        in {"1", "true", "yes", "on"}
    )

    # --- 服务端 FFmpeg + OBS 模式 ---
    obs_region: str = field(
        default_factory=lambda: os.getenv("OBS_REGION", "cn-south-1").strip()
    )
    obs_endpoint: str = field(
        default_factory=lambda: os.getenv(
            "OBS_ENDPOINT", "obs.cn-south-1.myhuaweicloud.com"
        ).strip()
    )
    obs_ak: str = field(default_factory=lambda: os.getenv("OBS_AK", "").strip())
    obs_sk: str = field(default_factory=lambda: os.getenv("OBS_SK", "").strip())
    ffmpeg_path: str = field(
        default_factory=lambda: os.getenv("FFMPEG_PATH", "/usr/local/bin/ffmpeg").strip()
    )
    ffprobe_path: str = field(
        default_factory=lambda: os.getenv("FFPROBE_PATH", "/usr/local/bin/ffprobe").strip()
    )
    max_upload_mb: int = field(
        default_factory=lambda: max(1, _env_int("MAX_UPLOAD_MB", 2048))
    )
    # 图片水印素材体积上限（远小于视频；水印 logo 通常 <5MB）
    image_max_mb: int = field(
        default_factory=lambda: max(1, _env_int("IMAGE_MAX_MB", 32))
    )
    # 允许的上传类型：视频（主链路）+ 图片（水印素材）
    allowed_upload_mime: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            m.strip() for m in os.getenv(
                "ALLOWED_UPLOAD_MIME",
                "video/mp4,video/quicktime,video/webm,video/x-matroska,video/x-m4v,"
                "image/png,image/jpeg,image/webp,image/avif",
            ).split(",") if m.strip()
        )
    )

    upload_dir: Path = field(default_factory=lambda: Path(os.getenv("UPLOAD_DIR", str(BASE_DIR / "data" / "uploads"))))

    @property
    def llm_key_valid(self) -> bool:
        return not self.llm_api_key or bool(_API_KEY_RE.fullmatch(self.llm_api_key))

    @property
    def llm_key_error(self) -> str:
        if self.llm_api_key and not self.llm_key_valid:
            return "API Key 含非法字符 (可能复制时带入零宽字符)，请重新复制。"
        return ""

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key) and self.llm_key_valid

    @property
    def obs_configured(self) -> bool:
        return bool(self.obs_bucket_upload and self.obs_bucket_done and self.obs_ak and self.obs_sk)


settings = Settings()

# 跨字段断言：单次超时若大于总预算，预算名存实亡（dsh resolveBackoff 的同类校验）
if settings.llm_timeout_seconds > settings.llm_total_budget_seconds:
    logger.warning(
        "LLM_TIMEOUT_SECONDS(%s) 大于 LLM_TOTAL_BUDGET_SECONDS(%s)：单次请求将被预算截断，请调小超时或调大预算",
        settings.llm_timeout_seconds,
        settings.llm_total_budget_seconds,
    )

STATIC_DIR = BASE_DIR / "static"
settings.upload_dir.mkdir(parents=True, exist_ok=True)
