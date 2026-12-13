from __future__ import annotations

import base64
import functools
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
import time
import zipfile
import threading
import uuid
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from urllib.parse import quote

import httpx
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from . import capabilities
from .config import STATIC_DIR, settings
from .executor import build_execution
from .fallback import build_fallback_plan, _extract_clip_range
from . import limits
from .llm import (
    DEGRADABLE_ERROR,
    aclose_http_client,
    planner_label,
    request_llm_plan,
    request_vision_highlights,
)
from .models import (
    AgentPlan,
    HealthResponse,
    ImageResizeRequest,
    GifBuildRequest,
    GifFramesRequest,
    ClipRequest,
    HighlightRequest,
    JobResponse,
    LocalPlanRequest,
    LocalPlanResponse,
    MediaInfo,
    PlannerInfo,
    PlanRequest,
    SessionRequest,
    SessionResponse,
)
from .obs import download_from_obs, obs_key, sign_url_autodelete, sign_url_only, upload_to_obs
from .planner import plan_fingerprint
from .security import (
    SlidingWindowLimiter,
    issue_scoped_token,
    parse_scoped_token,
    sign_download,
    verify_download,
    verify_scoped_token,
)
from .store import UploadStore
from .transcode_service import (
    _artifact_stem,
    build_gif,
    clip_video,
    extract_gif_frames,
    obs_quota_error,
    probe_metadata,
    resize_image,
    transcode,
)
from .logging_utils import get_logger, public_error, public_error_detail

_log = get_logger(__name__)

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # P1-c：没有任何访问控制时必须显式声明"我就是在本地开发"，
    # 否则误部署到公网就是上传/转码/LLM 全开放（审计 S2-09）。
    if not settings.access_token and not settings.download_secret and not settings.allow_insecure_access:
        raise RuntimeError(
            "未配置访问控制：请设置 ACCESS_TOKEN / DOWNLOAD_SECRET，"
            "或显式 ALLOW_INSECURE_ACCESS=1（仅限本地开发）。"
        )
    _load_session_state()
    _report_download_config()
    janitor = threading.Thread(target=_janitor_loop, name="transcode-janitor", daemon=True)
    janitor.start()
    yield
    # 关闭时排空在飞请求，避免半写计划、半传 OBS
    await aclose_http_client()


def _report_download_config() -> None:
    """启动时把"下载能不能用"说清楚（SEC-04）。

    旧实现两处都只在第一次点击下载时才打日志，运维要等到用户报"下不了"才知道
    漏配。这里在启动时直接给结论：要么暗示可以跳过验签，要么明确说会 503。
    """
    if settings.download_secret:
        return
    if settings.allow_insecure_downloads:
        _log.info(
            "[Download] DOWNLOAD_SECRET 未配置，ALLOW_INSECURE_DOWNLOADS=1："
            "票据下载跳过签名校验（仅限本地演示）。"
        )
    else:
        _log.info(
            "[Download] DOWNLOAD_SECRET 未配置且 ALLOW_INSECURE_DOWNLOADS=0："
            "所有票据下载会返回 503。请在 .env 配置 DOWNLOAD_SECRET，"
            "或临时设 ALLOW_INSECURE_DOWNLOADS=1。"
        )


app = FastAPI(
    title="靠谱的不靠谱工坊 Demo",
    version="0.2.0",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=_lifespan,
)

# 媒体端点并发闸：与按速率的 SlidingWindowLimiter 互补，防止线程池被打满
_MEDIA_SEM = threading.BoundedSemaphore(settings.media_concurrency)

# 异步转码并发闸（SEC-03）：同一时刻最多 N 条 FFmpeg 链在跑，取不到直接 429。
# 和 _MEDIA_SEM 一样用阻塞式信号量而非队列：排队会让前端轮询一个永远不动的 queued，
# 直接拒绝反而能让用户看到"稍后重试"。
_TRANSCODE_SEM = threading.BoundedSemaphore(settings.transcode_concurrency)


def _media_limited(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        if not _MEDIA_SEM.acquire(blocking=False):
            return JSONResponse(
                status_code=429,
                content={"detail": "媒体任务排队中，请稍后重试。"},
                headers={"Retry-After": "15"},
            )
        try:
            return func(*args, **kwargs)
        finally:
            _MEDIA_SEM.release()

    return wrapper

uploads = UploadStore(settings)
jobs: OrderedDict[str, tuple[float, JobResponse]] = OrderedDict()
local_plans: OrderedDict[str, tuple[float, LocalPlanResponse]] = OrderedDict()
# 计划上下文：生成时的原始 prompt 与归属主体。转码只认 plan_id，prompt 以这里为准。
local_plan_context: OrderedDict[str, tuple[float, dict]] = OrderedDict()
planner_limiter = SlidingWindowLimiter()

# 服务端模式：上传记录和转码结果
upload_records: OrderedDict[str, tuple[float, dict]] = OrderedDict()
transcode_results: OrderedDict[str, tuple[float, dict]] = OrderedDict()

# 幂等：同一 upload_id + 同一份规范化计划只执行一次。
# _transcode_inflight: fingerprint -> job_id（在飞）
# _transcode_done:     fingerprint -> result_id（已完成，可直接复用结果）
_idem_lock = threading.Lock()
_transcode_inflight: dict[str, str] = {}
_transcode_done: dict[str, str] = {}


def _request_subject(request: Request) -> str:
    """调用主体的稳定标识（只存哈希，不落 token 明文）。

    共享 ACCESS_TOKEN 的部署里无法区分真实用户，但仍能把「不同会话/不同口令」
    隔开；独立 session token 的场景下每个访客一个主体。
    """
    supplied = _extract_token(request)
    if not supplied:
        return "anonymous"
    # P1-a：优先按 session 的 jti 识别主体——每个访客独立 token，天然隔离。
    if settings.download_secret:
        claims = parse_scoped_token(supplied, "session", settings.download_secret)
        if claims is not None:
            return "sess:" + claims[0]
    return "shared:" + hashlib.sha256(supplied.encode("utf-8")).hexdigest()[:16]


def _authorize_subject(request: Request, owner: object, *, what: str = "对象") -> None:
    """归属校验：有归属且与当前主体不符 → 404（不暴露对象是否存在）。

    归属为空的记录（升级前的残留、本地无鉴权模式）不额外拒绝，
    避免升级瞬间把在飞的合法请求全部打成 404。
    """
    if owner and str(owner) != _request_subject(request):
        raise HTTPException(status_code=404, detail=f"{what}不存在或已过期。")


def _authorize_upload(request: Request, upload_id: str, *, what: str = "素材"):
    """按 upload_id 取上传记录并做归属校验。

    审计 S2-01：同步媒体端点旧实现不查记录、直接按客户端给的 ID 访问 OBS。
    现在配置了鉴权时，无记录一律 404；未配置鉴权的本地/测试模式保持旧行为。
    """
    record = _recall(upload_records, upload_id)
    if record is None:
        if settings.access_token or settings.download_secret:
            raise HTTPException(status_code=404, detail=f"{what}不存在或已过期，请重新上传。")
        return None
    _authorize_subject(request, record.get("owner"), what=what)
    return record


# 上传状态接口可回传的展示字段（不含 obs_key / owner 等内部信息）
_MEDIA_PUBLIC_FIELDS = frozenset({
    "upload_id", "filename", "content_type", "size_bytes", "size_mb",
    "duration_seconds", "width", "height", "codec", "fps",
    "is_image", "is_hdr", "hdr_type", "color_primaries", "color_transfer",
    "probe_status",
})


def _idempotency_fingerprint(request: Request, upload_id: str, plan: dict) -> str:
    """幂等指纹。

    审计 S2-02：旧实现把调用方 Idempotency-Key 直接当全局指纹（"client:"+key），
    任何人只要猜中别人的 key，就能命中他人的已完成任务并拿到含签名 URL 的完整结果。
    现在客户端幂等键必须同时绑定「调用主体 + 素材 + 计划」才生效。
    """
    base = plan_fingerprint(upload_id, plan)
    supplied = (request.headers.get("idempotency-key") or "").strip()
    if supplied:
        subject = _request_subject(request)
        return hashlib.sha256(
            f"{subject}\0{supplied[:128]}\0{base}".encode("utf-8")
        ).hexdigest()
    return base


def _remember(store: OrderedDict, key: str, value: object) -> None:
    # OrderedDict 对已存在的 key 重新赋值**不会**移到末尾，旧实现注释说
    # "刷新 LRU 位置"其实是 FIFO：一个被反复轮询、用户正持有的票据，
    # 会因为它是最早签发的而被 popitem(last=False) 淘汰 → 链接 403。
    # 这里显式 move_to_end 才是真 LRU（2026-11-25 审计 M1）。
    store[key] = (monotonic(), value)
    store.move_to_end(key)
    while len(store) > settings.max_stored_items:
        store.popitem(last=False)


def _recall(store: OrderedDict, key: str):
    entry = store.get(key)
    if entry is None:
        return None
    created_at, value = entry
    if monotonic() - created_at > settings.store_ttl_seconds:
        store.pop(key, None)
        return None
    return value


# 同源下载票据。
#
# OBS 签名 URL 是**跨域**的，而浏览器只对同源链接兑现 <a download>；跨域链接上
# download 属性被忽略，点击会变成"当前页跳转"——于是页面的 beforeunload 守卫
# 弹出"是否离开该网站"，用户点取消就什么也没下到，点确定则丢失页面状态。
# 这里改为签发一次性票据，由 /api/files/{token} 同源流式回传。
download_tickets: OrderedDict[str, object] = OrderedDict()
# (对象键, 文件名, MIME) → 令牌：同一个产物在多次轮询里复用同一个地址。
# 旧实现每次轮询都新签一批票据，一个长时间轮询的任务会把 500 条上限的存储冲掉，
# 用户真去点时那条链接已经没了；顺带也能吃到浏览器/CDN 的缓存。
_ticket_index: OrderedDict[tuple[str, str, str], tuple[str, dict]] = OrderedDict()
_ticket_lock = threading.Lock()


def _bucket_for_key(obs_object_key: str) -> str:
    """按对象键前缀判断落在哪个桶。

    成品桶有两个命名空间：
      - ``output/{fingerprint}/...`` —— 异步转码主链（transcode_service.py:1762）
      - ``done/{upload_id}/...``     —— 5 个同步媒体端点：图片缩放、GIF 合成、
        GIF 帧 ZIP、视频裁剪、精彩片段（main.py:936/978/1006/1043/1116）

    旧实现只认 ``output/``，导致同步端点用 ``done/`` 前缀的产物流向上传桶：
    ``file_url`` 票据拿错桶、点下载就是 404「产物不存在或已过期」。
    其余前缀（input/ 等源文件）仍走上传桶。
    """
    if str(obs_object_key).startswith(("output/", "done/")):
        return settings.obs_bucket_done
    return settings.obs_bucket_upload


def _artifact_key(upload_id: str, operation: str, params: dict, filename: str) -> str:
    """不可变产物键：done/{upload_id}/{operation}-{digest}/{filename}。

    审计 S2-12：同步媒体端点旧实现用固定键（animation.gif/clip.mp4/...），
    同一素材重复操作会覆盖同名对象，旧票据和旧签名 URL 下载到的是新内容。
    digest 由「操作 + 参数 + 素材」算出：同参数重复操作落同一个键（幂等省空间），
    参数不同则永不覆盖，旧链接始终指向签发时的内容。
    """
    try:
        blob = json.dumps(
            {"op": operation, "params": params, "src": upload_id},
            sort_keys=True, ensure_ascii=False, default=str,
        )
    except (TypeError, ValueError):
        blob = f"{operation}|{upload_id}|{filename}"
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:12]
    return f"done/{upload_id}/{operation}-{digest}/{Path(filename).name}"


def _ticket_url(obs_object_key: str, filename: str, media_type: str = "application/octet-stream") -> str:
    """在结果里附一个同源下载地址；没有对象键时返回空串，前端回落到签名 URL。

    地址用 `_download_url()` 签名（与 `/api/plans/{id}/plan` 同一套机制）：
    下载是普通 `<a>` 导航，带不上 X-Access-Token 头，只能靠路径签名放行。
    """
    if not obs_object_key:
        return ""
    safe_name = Path(filename).name or "download"
    cache_key = (obs_object_key, safe_name, media_type)
    with _ticket_lock:
        cached = _ticket_index.get(cache_key)
        if cached and cached[0] in download_tickets:
            # 审计 M1：两套 LRU 必须同步淘汰顺序，命中也要 move_to_end，
            # 否则索引里留着已被存储侧淘汰的 token，页面拿到的是死链。
            token, value = cached
            _ticket_index.move_to_end(cache_key)
        else:
            if cached:
                _ticket_index.pop(cache_key, None)
            token = uuid.uuid4().hex
            value = {
                "key": obs_object_key,
                "filename": safe_name,
                "bucket": _bucket_for_key(obs_object_key),
                "media_type": media_type,
            }
            _ticket_index[cache_key] = (token, value)
            while len(_ticket_index) > settings.max_stored_items:
                _old_key, (old_token, _) = _ticket_index.popitem(last=False)
                download_tickets.pop(old_token, None)
        # 每次签发都刷新存储里的时间戳与 LRU 位置，避免"页面开着就被 TTL 淘汰"
        _remember(download_tickets, token, value)
    return _download_url(f"/api/files/{token}")


_ALPHA_PIX_FMTS = ("rgba", "yuva", "gbrap", "ya", "argb", "abgr")


def _alpha_to_jpeg_warning(record: dict, plan: dict) -> list[dict]:
    """预检：透明图转 JPG 会丢 alpha（服务端会合成白底，不可恢复），必须先确认。"""
    if not record.get("is_image"):
        return []
    pix = str(record.get("pix_fmt") or "").lower()
    if not pix.startswith(_ALPHA_PIX_FMTS):
        return []
    target = ""
    for step in plan.get("pipeline") or []:
        if isinstance(step, dict) and str(step.get("tool", "")).endswith(".transcode"):
            target = str((step.get("params") or {}).get("format") or "").lower()
            break
    if target not in ("jpg", "jpeg", "avif"):
        return []
    if target == "avif":
        # 有 avifenc 时 AVIF 能保留 alpha，不再算有损
        from .transcode_service import avif_encoder_available
        if avif_encoder_available():
            return []
    label = "AVIF" if target == "avif" else "JPG"
    return [{
        "code": "alpha_lossy",
        "message": (
            f"源图含透明背景，转成 {label} 会把透明区域合成白底且不可恢复。"
            "需要保留透明请改用 PNG 或 WebP；确认继续将输出白底 " + label + "。"
        ),
    }]


def _lossless_target(record: dict) -> str:
    """透明源图的自动无损目标：WebP 源保持 WebP，其余用 PNG（都能保留 alpha）。"""
    suffix = str(record.get("filename") or "").lower().rsplit(".", 1)[-1]
    return "webp" if suffix in ("webp", "avif") else "png"


def _override_image_format(plan: dict, fmt: str) -> None:
    """把计划里的图片目标格式改成 fmt（用于自动改用无损格式）。"""
    for step in plan.get("pipeline") or []:
        if isinstance(step, dict) and str(step.get("tool", "")).endswith(".transcode"):
            params = step.get("params")
            if isinstance(params, dict):
                params["format"] = fmt


_FRAME_QUALITY_LEVELS = ("high", "balanced", "fast")


def _apply_frames_quality(plan: dict, quality: str) -> bool:
    """把前端预估弹窗所选的画质档位并入计划里的逐帧步骤。

    只接受受控枚举 high/balanced/fast；找不到逐帧步骤返回 False。
    计划本体仍只来自服务端存档（R-01/R-02），这里仅放行这一个受控参数，
    避免"选了标准档却按默认高画质跑"的断链。
    """
    q = str(quality or "").strip().lower()
    if q not in _FRAME_QUALITY_LEVELS:
        return False
    applied = False
    for step in (plan.get("pipeline") or []):
        if isinstance(step, dict) and str(step.get("tool", "")).rsplit(".", 1)[-1] == "frames":
            params = step.get("params")
            if not isinstance(params, dict):
                params = {}
                step["params"] = params
            params["quality"] = q
            applied = True
    return applied


def _attach_download_tickets(result: dict) -> dict:
    """给转码结果补同源下载地址（主产物、各产物、逐帧 ZIP）。

    返回浅拷贝，避免把票据写回已存储的结果——那样每次轮询都会签发一批新票据。
    """
    if not isinstance(result, dict) or not result:
        return result
    decorated = dict(result)
    main_key = decorated.get("obs_output_key") or ""
    if main_key:
        decorated["file_url"] = _ticket_url(main_key, decorated.get("output_filename") or "output")
    artifacts = decorated.get("artifacts")
    if isinstance(artifacts, list) and artifacts:
        decorated["artifacts"] = [
            {
                **{k: v for k, v in item.items() if k != "obs_key"},
                "file_url": _ticket_url(item.get("obs_key", ""), item.get("filename") or "artifact"),
            }
            if isinstance(item, dict) and item.get("obs_key")
            else item
            for item in artifacts
        ]
    zip_key = decorated.get("frames_zip_key") or ""
    if zip_key:
        decorated["frames_zip_file_url"] = _ticket_url(zip_key, "frames.zip", "application/zip")
    # 红队 R-05：票据已经签好，内部 OBS 对象键就不必再回给浏览器。
    # 存储层仍保留原值（这里返回的是浅拷贝），下载接口与自动删除计划不受影响。
    for _internal in ("obs_output_key", "source_key", "frames_zip_key"):
        decorated.pop(_internal, None)
    return decorated


used_login_tickets: OrderedDict[str, float] = OrderedDict()

# M-8: 服务端会话表，jti -> (创建时间 monotonic, 过期时间 epoch)。
# 只有本进程签发且未吊销的 session token 才能访问；重启后所有 session 失效，
# 需要重新使用登录票据换取 token。
active_sessions: OrderedDict[str, tuple[float, int]] = OrderedDict()
# M-8: 已吊销的 jti。邮件直发链接不在 active_sessions 中，仍可放行；
# 但经 /api/session/logout 吊销的会话必须立即失效。
revoked_sessions: OrderedDict[str, float] = OrderedDict()
_MAX_ACTIVE_SESSIONS = 10000

# P1-c：会话/吊销/一次性票据落盘。旧实现全在内存，重启后旧 session 与已吊销的
# token 一起"复活"、一次性登录链接可再次兑换（审计 S2-08）。
# 与 obs.py 的 pending-deletes 同款：原子写 + 启动加载 + 损坏备份。
# 仅支持单 worker；多实例需要共享存储，README 已注明。
_SESSION_LOCK = threading.Lock()


def _session_state_path() -> Path:
    return Path(settings.upload_dir).parent / "session-state.json"


def _save_session_state() -> None:
    payload = {
        "active": {jti: exp for jti, (_, exp) in active_sessions.items()},
        "revoked": dict(revoked_sessions),
        "used_tickets": dict(used_login_tickets),
    }
    with _SESSION_LOCK:
        path = _session_state_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{os.getpid()}.tmp")
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp, path)
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        except OSError as exc:
            _log.info(f"[Session] 状态落盘失败：{exc}")


def _load_session_state() -> None:
    path = _session_state_path()
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        backup = path.with_suffix(f".broken-{int(time.time())}")
        try:
            os.replace(path, backup)
        except OSError:
            pass
        _log.info(f"[Session] 状态文件损坏，已备份为 {backup.name}：{exc}")
        return
    now = time.time()
    for jti, exp in (data.get("active") or {}).items():
        if float(exp) >= now:
            active_sessions[str(jti)] = (monotonic(), int(exp))
    for jti, ts in (data.get("revoked") or {}).items():
        revoked_sessions[str(jti)] = float(ts)
    for ticket, seen in (data.get("used_tickets") or {}).items():
        used_login_tickets[str(ticket)] = float(seen)
    _prune_active_sessions()
    _log.info(f"[Session] 已从 {path.name} 恢复 {len(active_sessions)} 个有效会话")


def _prune_active_sessions() -> None:
    now = time.time()
    for jti in [key for key, (_, expires) in active_sessions.items() if expires < now]:
        active_sessions.pop(jti, None)
    while len(active_sessions) > _MAX_ACTIVE_SESSIONS:
        active_sessions.popitem(last=False)
    # 吊销记录只需保留到 session 自身过期即可，避免无限增长
    for jti, revoked_at in list(revoked_sessions.items()):
        if now - revoked_at > settings.session_ttl_seconds:
            revoked_sessions.pop(jti, None)


def _consume_login_ticket(ticket: str) -> bool:
    now = monotonic()
    while used_login_tickets:
        first_key, first_seen = next(iter(used_login_tickets.items()))
        if now - first_seen <= settings.login_ticket_ttl_seconds:
            break
        used_login_tickets.pop(first_key, None)
    if ticket in used_login_tickets:
        return False
    used_login_tickets[ticket] = now
    while len(used_login_tickets) > settings.max_stored_items:
        used_login_tickets.popitem(last=False)
    _save_session_state()
    return True


def _extract_token(request: Request) -> str:
    supplied = request.headers.get("x-access-token", "").strip()
    if not supplied:
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
    return supplied


def _access_failure(request: Request) -> JSONResponse | None:
    if not settings.access_token and not settings.download_secret:
        if settings.allow_insecure_access:
            return None
        return JSONResponse(
            status_code=503,
            content={"detail": "服务端未配置访问控制，暂不可用。"},
        )
    supplied = _extract_token(request)
    # P1-a：集体口令默认不再直接当访问身份，只能去 /api/session 换独立 token；
    # ALLOW_SHARED_ACCESS_TOKEN=1 时才恢复「口令即身份」的旧行为。
    # 注意：未配置 DOWNLOAD_SECRET 时 /api/session 无法签发独立 token，
    # 此时共享口令是唯一可用身份，必须放行，否则会把这类部署锁死在 401。
    if supplied and settings.access_token and (
        settings.allow_shared_access_token or not settings.download_secret
    ):
        try:
            if secrets.compare_digest(
                supplied[:512].encode("utf-8"),
                settings.access_token.encode("utf-8"),
            ):
                return None
        except (TypeError, ValueError):
            pass
    # session token：签名有效且未过期即放行。
    # active_sessions 表用于 logout 主动吊销；不在表中 = 不可吊销但签名仍有效（邮件直发场景）。
    if settings.download_secret:
        claims = parse_scoped_token(supplied, "session", settings.download_secret)
        if claims is not None:
            _prune_active_sessions()
            if claims[0] in revoked_sessions:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "会话已吊销，请重新获取访问口令。"},
                    headers={"WWW-Authenticate": "Bearer"},
                )
            entry = active_sessions.get(claims[0])
            if entry is None:
                # 不在会话表中，但签名有效且未过期 → 放行（邮件直发的可复用链接）
                return None
            if entry[1] >= int(time.time()):
                return None
    return JSONResponse(
        status_code=401,
        content={"detail": "需要演示访问口令。"},
        headers={"WWW-Authenticate": "Bearer"},
    )


def _require_access(request: Request) -> None:
    denial = _access_failure(request)
    if denial is not None:
        raise HTTPException(
            status_code=401,
            detail="需要演示访问口令。",
            headers={"WWW-Authenticate": "Bearer"},
        )


def _download_url(path: str) -> str:
    """签发同源票据 URL，有效期同时受三道 TTL 约束，取最小值。

    2026-11-24 定位：旧代码只按 ``download_ttl_seconds``（默认 600s = 10 分钟）
    签名，但页面/协议承诺"下载链接 1 小时有效"，且票据本体在内存里存
    ``store_ttl_seconds``（3600s）、OBS 对象在 ``signed_url_ttl_seconds``（3600s）
    后才删。结果就是**对象还没删、票据也还在，链接先失效**：用户 10 分钟后点下载
    拿到 403「下载链接已失效」。

    这里取三者最小值：既兑现"1 小时"承诺（默认三者都是 3600），又保证任何一项
    被调小（如运维把 OBS 签名改短）时链接不会比对象/票据活得更久，避免出现
    "链接有效但对象已删"的 404。
    """
    ttl = min(
        settings.download_ttl_seconds,
        settings.store_ttl_seconds,
        settings.signed_url_ttl_seconds,
    )
    return sign_download(path, settings.download_secret, ttl)


_download_secret_warned = False


def _require_download(request: Request) -> None:
    global _download_secret_warned
    # 没配 DOWNLOAD_SECRET 时 sign_download() 原样返回路径（不带 exp/sig），此时照旧
    # 要求签名会让所有票据下载都 403 —— 前端只能看到浏览器那句"无法下载 - 出现问题"。
    # 但"放行"必须是显式选择（SEC-04）：旧实现无条件放行，运维按默认值
    # ALLOW_INSECURE_DOWNLOADS=0 以为不安全下载已关闭，实际仍在放行，只是打一行 print。
    if not settings.download_secret:
        if not settings.allow_insecure_downloads:
            raise HTTPException(
                status_code=503,
                detail=(
                    "服务端未配置 DOWNLOAD_SECRET，票据下载已禁用。"
                    "请在 .env 配置该密钥；仅本地演示可临时设 ALLOW_INSECURE_DOWNLOADS=1。"
                ),
            )
        if not _download_secret_warned:
            _log.info(
                "[Download] DOWNLOAD_SECRET 未配置，且 ALLOW_INSECURE_DOWNLOADS=1："
                "票据下载仅凭不可猜的 token 放行（无签名、无过期校验）。"
                "生产环境务必配置 DOWNLOAD_SECRET 并关掉该开关。"
            )
            _download_secret_warned = True
        return
    if verify_download(
        request.url.path,
        request.query_params.get("exp"),
        request.query_params.get("sig"),
        settings.download_secret,
    ):
        return
    raise HTTPException(status_code=403, detail="下载链接已失效，请重新生成计划。")


def _apply_security_headers(response: Response, request: Request) -> None:
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: blob: https:; "
        "media-src 'self' blob: https:; "
        "style-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
        "connect-src 'self' https:; "
        "worker-src 'self' blob:; object-src 'none'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'"
    )
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"


def _client_key(request: Request) -> str:
    peer = request.client.host if request.client else "unknown"
    if settings.trust_proxy_headers and peer in {"127.0.0.1", "::1"}:
        real_ip = request.headers.get("x-real-ip", "").strip()
        if real_ip:
            return real_ip[:64]
    return peer or "unknown"


@app.middleware("http")
async def harden_response(request: Request, call_next):
    _rl_path = request.url.path
    _is_chunk = _rl_path.startswith("/api/uploads/") and "/chunks/" in _rl_path
    # 口令校验：所有写操作都要过（含分块上传）
    if request.method in {"POST", "PUT"} and (
        _rl_path.startswith("/api/uploads")
        or _rl_path.startswith("/api/media/")
        or _rl_path.startswith("/api/image/")
        or _rl_path in {"/api/plans", "/api/jobs", "/api/transcode", "/api/transcode/preflight"}
    ):
        denial = _access_failure(request)
        if denial is not None:
            _apply_security_headers(denial, request)
            return denial
    # 限流：分块上传(PUT .../chunks/N)不限流，只限初始化和任务类接口
    # M-5: /api/media/ 和 /api/image/ 纯入限流
    if request.method in {"POST", "PUT"} and not _is_chunk and (
        _rl_path.startswith("/api/uploads")
        or _rl_path.startswith("/api/media/")
        or _rl_path.startswith("/api/image/")
        or _rl_path in {"/api/plans", "/api/jobs", "/api/transcode", "/api/transcode/preflight"}
    ):
        # 按用途分桶：三个窗口共用同一个 client key 时，一次"传 60 张图 + 合成 GIF"
        # 会先把自己的 6/min 作业桶打满，GIF 那一步直接 429（实测 6 张就复现）。
        # 素材上传/图片处理属于同一条链，共用一个桶；计划与作业各自独立。
        if (
            _rl_path.startswith("/api/uploads")
            or _rl_path.startswith("/api/media/")
            or _rl_path.startswith("/api/image/")
        ):
            _bucket, limit = "assets", settings.rate_limit_uploads_per_minute
        elif request.url.path == "/api/plans":
            _bucket, limit = "plans", settings.rate_limit_plans_per_minute
        else:
            _bucket, limit = "jobs", settings.rate_limit_jobs_per_minute
        allowed, retry_after = planner_limiter.allow(
            f"{_bucket}:{_client_key(request)}", limit, 60
        )
        if not allowed:
            response = JSONResponse(
                status_code=429,
                content={"detail": "请求过于频繁，请稍后重试。"},
                headers={"Retry-After": str(retry_after)},
            )
            _apply_security_headers(response, request)
            return response

    response = await call_next(request)
    _apply_security_headers(response, request)
    return response


@app.post("/api/session", response_model=SessionResponse)
async def create_session(payload: SessionRequest, request: Request) -> SessionResponse:
    # 登录限流（审计低危项）：集体口令可被暴力猜测，按来源 IP 滑动窗口限频。
    # 键只用 IP，不把提交的口令当 key（否则限流字典随尝试次数无限膨胀）。
    _allowed, _retry_after = planner_limiter.allow(f"session:{_client_key(request)}", 10, 60)
    if not _allowed:
        raise HTTPException(
            status_code=429,
            detail="登录尝试过于频繁，请稍后重试。",
            headers={"Retry-After": str(_retry_after)},
        )
    if not settings.download_secret:
        raise HTTPException(status_code=503, detail="登录票据功能未配置。")
    if payload.access_token:
        # 集体口令只当登录凭证：换一人一个的 session token，之后按会话隔离。
        if not settings.access_token or not secrets.compare_digest(
            payload.access_token[:512].encode("utf-8"),
            settings.access_token.encode("utf-8"),
        ):
            raise HTTPException(status_code=401, detail="访问口令不正确。")
    else:
        if not payload.ticket:
            raise HTTPException(status_code=400, detail="缺少登录票据或访问口令。")
        if not verify_scoped_token(payload.ticket, "login", settings.download_secret):
            raise HTTPException(status_code=401, detail="登录链接无效或已过期。")
        if not _consume_login_ticket(payload.ticket):
            raise HTTPException(status_code=401, detail="登录链接已使用，请重新获取。")
    token = issue_scoped_token(
        "session", settings.download_secret, settings.session_ttl_seconds
    )
    claims = parse_scoped_token(token, "session", settings.download_secret)
    if claims is None:
        raise HTTPException(status_code=500, detail="会话签发失败。")
    _prune_active_sessions()
    active_sessions[claims[0]] = (monotonic(), claims[1])
    _save_session_state()
    return SessionResponse(token=token, expires_in=settings.session_ttl_seconds)


@app.post("/api/session/logout")
async def logout_session(request: Request) -> Response:
    """M-8: 主动吊销当前 session token（幂等，无 token 也返回 204）。"""
    token = _extract_token(request)
    if token and settings.download_secret:
        claims = parse_scoped_token(token, "session", settings.download_secret)
        if claims is not None:
            active_sessions.pop(claims[0], None)
            revoked_sessions[claims[0]] = time.time()
            _save_session_state()
    return Response(status_code=204)


@app.get("/api/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(
        status="ok",
        app=settings.app_name,
        team_name=settings.team_name,
        llm_configured=settings.llm_configured,
        llm_model=settings.llm_model,
        llm_provider=settings.llm_provider,
        mpc_mode="server-ffmpeg" if settings.obs_configured else "simulation",
        real_mpc_configured=settings.obs_configured,
        llm_key_valid=settings.llm_key_valid,
        llm_key_error=settings.llm_key_error,
        thinking_mode=settings.llm_thinking_mode,
        limits=limits.as_dict(),
    )


@app.get("/api/capabilities")
async def capability_matrix() -> JSONResponse:
    """功能支持对照表。静态产品信息、不含任何用户数据，因此与 /api/health 一样不设口令。

    前端「功能支持对照表」面板与 docs/FEATURE_SUPPORT.md 都取自这一份，
    避免"文档写着支持、页面说做不到"这种各说各话。
    """
    return JSONResponse(content=capabilities.as_dict())


@app.get("/api/health/llm")
def llm_probe(request: Request) -> JSONResponse:
    """演示前一条命令确认 provider / model / 可达性（GET /models，不产生生成费用）。"""
    _require_access(request)
    result: dict = {
        "provider": settings.llm_provider,
        "model": settings.llm_model,
        "base_url": settings.llm_base_url,
        "key_valid": settings.llm_key_valid,
        "key_error": settings.llm_key_error,
        "thinking_mode": settings.llm_thinking_mode,
    }
    if not settings.llm_configured:
        return JSONResponse(content={**result, "reachable": False, "error": "未配置或 Key 非法"})
    try:
        resp = httpx.get(
            f"{settings.llm_base_url}/models",
            headers={
                "Authorization": f"Bearer {settings.llm_api_key}",
                "User-Agent": settings.llm_user_agent,
            },
            timeout=httpx.Timeout(10.0, connect=5.0),
        )
        return JSONResponse(content={
            **result,
            "reachable": resp.status_code == 200,
            "status": resp.status_code,
        })
    except httpx.HTTPError as exc:
        return JSONResponse(content={**result, "reachable": False, "error": type(exc).__name__})


# ---------------------------------------------------------------------------
# 分片上传：DevBridge 隧道单请求约 30s 上限，大文件必须切片后后台入库 OBS
# ---------------------------------------------------------------------------

UPLOAD_CHUNK_SIZE = max(1, int(os.getenv("UPLOAD_CHUNK_SIZE_MB", "2"))) * 1024 * 1024
# OBS 直传的分片大小：8MB，比中转分片（2MB）大，减少预签名签发与请求次数。
# 2GB 文件 = 250 段（OBS 多段上限 10000，余量充足）。
DIRECT_UPLOAD_PART_SIZE = max(1, int(os.getenv("DIRECT_UPLOAD_PART_SIZE_MB", "8"))) * 1024 * 1024
_upload_sessions: dict[str, dict] = {}

# 图片水印素材：MIME + 扩展名白名单（水印支持 PNG/JPG/WEBP）
IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp"}
IMAGE_EXTS = {"png", "jpg", "jpeg", "webp", "avif"}


# 图片/视频扩展名分类：MIME 与扩展名必须属于同一类别，防止 video/mp4 + .html
# 之类的伪装上传。空 MIME 时允许按扩展名兜底（浏览器常见行为），但类别仍受限。
VIDEO_EXTS = {"mp4", "mov", "m4v", "webm", "mkv"}


def _is_image_upload(content_type: str | None, filename: str) -> bool:
    """判断本次上传是否为图片素材（水印用）。"""
    ct = (content_type or "").lower().split(";")[0].strip()
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    # 只有扩展名是图片且 MIME 为空/图片类时才按图片处理，避免 OR 逻辑误判。
    return ext in IMAGE_EXTS and (not ct or ct.startswith("image/"))


def _validate_upload_type(content_type: str | None, filename: str) -> None:
    """校验上传类型在白名单内（视频主链路 + 图片水印素材）。未知类型直接 415。"""
    ct = (content_type or "").lower().split(";")[0].strip()
    ext = (filename.rsplit(".", 1)[-1] if "." in filename else "").lower()
    allowed_ct = set(settings.allowed_upload_mime)
    if not ct:
        # 浏览器未提供 MIME 时按扩展名兜底，但只允许视频/图片两类扩展名。
        if ext in VIDEO_EXTS or ext in IMAGE_EXTS:
            return
    elif ct in allowed_ct:
        # M-1: MIME 与扩展名必须同类别（video/* 配视频扩展名，image/* 配图片扩展名）。
        if (ct.startswith("video/") and ext in VIDEO_EXTS) or (
            ct.startswith("image/") and ext in IMAGE_EXTS
        ):
            return
    raise HTTPException(
        status_code=415,
        detail=f"不支持的文件类型 ({ct or ext or '未知'})；仅支持 MP4/MOV/M4V/WebM/MKV 视频与 PNG/JPG/WEBP/AVIF 图片。",
    )


class UploadInitRequest(BaseModel):
    filename: str
    size_bytes: int
    content_type: str | None = None


_last_upload_cleanup = 0.0


def _cleanup_stale_upload_dirs() -> None:
    """M-2: 定期清理超过 24 小时未完成的上传目录，避免失败/放弃会话堆积占盘。"""
    global _last_upload_cleanup
    now = monotonic()
    if now - _last_upload_cleanup < 600:
        return
    _last_upload_cleanup = now
    cutoff = time.time() - 24 * 3600
    try:
        for entry in settings.upload_dir.iterdir():
            if entry.is_dir() and entry.stat().st_mtime < cutoff:
                shutil.rmtree(entry, ignore_errors=True)
    except OSError:
        pass


from concurrent.futures import ThreadPoolExecutor

# P1-d：入库后台处理的有界执行器（ffprobe + obsutil 都是重 IO 子进程）
_UPLOAD_EXECUTOR = ThreadPoolExecutor(
    max_workers=max(1, int(settings.upload_process_concurrency or 2)),
    thread_name_prefix="upload-proc",
)

_upload_budget_lock = threading.Lock()
_upload_reserved_bytes = 0


def _reserve_upload(size_bytes: int) -> None:
    """P1-d：上传全局预算。旧实现只限制单文件与会话数，
    200 个会话 × 2GB 就能把磁盘打满（审计 S2-04）。init 时预留，结束/失败/过期释放。
    """
    global _upload_reserved_bytes
    with _upload_budget_lock:
        limit = int(settings.upload_total_max_mb or 0) * 1024 * 1024
        if limit and _upload_reserved_bytes + size_bytes > limit:
            raise HTTPException(status_code=507, detail="上传总量超出全局预算，请稍后再试。")
        floor = int(settings.upload_min_free_mb or 0) * 1024 * 1024
        if floor:
            free = shutil.disk_usage(settings.upload_dir).free
            if free - size_bytes < floor:
                raise HTTPException(status_code=507, detail="服务器磁盘空间不足，请稍后再试。")
        _upload_reserved_bytes += size_bytes


def _release_upload_reservation(session: dict) -> None:
    global _upload_reserved_bytes
    reserved = int(session.pop("reserved", 0) or 0)
    if reserved:
        with _upload_budget_lock:
            _upload_reserved_bytes = max(0, _upload_reserved_bytes - reserved)


def _drop_upload_session(upload_id: str) -> None:
    session = _upload_sessions.pop(upload_id, None)
    if session:
        _release_upload_reservation(session)


def _prune_upload_sessions() -> None:
    cutoff = monotonic() - 6 * 3600
    for key in [k for k, v in _upload_sessions.items() if v.get("created", 0) < cutoff]:
        session = _upload_sessions.get(key)
        # 直传模式：过期会话必须终止 OBS 上未完成的多段上传（审计高危项）。
        # 否则已上传的分段长期滞留并产生存储费用，而本地只清了内存与磁盘。
        if session and session.get("mode") == "obs_direct" and session.get("obs_upload_id"):
            from . import obs_sdk

            # 网络调用丢给有界线程池，prune 本身不阻塞事件循环
            _UPLOAD_EXECUTOR.submit(
                obs_sdk.abort_multipart,
                session["obs_key"],
                session["obs_upload_id"],
                bucket=settings.obs_bucket_upload,
            )
        _drop_upload_session(key)
        # M-2: 会话过期时同步删除磁盘目录，避免只清内存不释放磁盘。
        shutil.rmtree(settings.upload_dir / key, ignore_errors=True)
    _cleanup_stale_upload_dirs()


def _process_chunked_upload(upload_id: str, session: dict, local_path: Path) -> None:
    session["state"] = "processing"
    try:
        meta = probe_metadata(local_path)
        obs_object_key = obs_key(upload_id, session["filename"], "input")
        if not upload_to_obs(local_path, obs_object_key, bucket=settings.obs_bucket_upload):
            session["state"] = "failed"
            session["error"] = "上传到 OBS 失败 (请检查 obsutil 凭证)。"
            return
        media_info = {
            "upload_id": upload_id,
            "filename": session["filename"],
            "content_type": session["content_type"] or "video/mp4",
            "size_bytes": session["size_bytes"],
            "size_mb": round(session["size_bytes"] / 1024 / 1024, 2),
            "duration_seconds": meta.get("duration_seconds"),
            "width": meta.get("width"),
            "height": meta.get("height"),
            "codec": meta.get("codec"),
            "kind": "image" if session.get("is_image") else "upload",
            "is_image": bool(session.get("is_image")),
            "probe_status": "image" if session.get("is_image") else ("ok" if meta else "unknown"),
            "is_hdr": meta.get("is_hdr"),
            "hdr_type": meta.get("hdr_type"),
            "is_hdr_vivid": meta.get("is_hdr_vivid"),
            "has_dynamic_metadata": meta.get("has_dynamic_metadata"),
            "is_10bit": meta.get("is_10bit"),
            "pix_fmt": meta.get("pix_fmt"),
            "color_primaries": meta.get("color_primaries"),
            "color_transfer": meta.get("color_transfer"),
            "obs_key": obs_object_key,
            "preview_url": sign_url_only(obs_object_key, settings.preview_url_ttl_seconds, bucket=settings.obs_bucket_upload) or "",
        }
        media_info["owner"] = str(session.get("owner") or "")
        _remember(upload_records, upload_id, media_info)
        session["media"] = media_info
        session["state"] = "ready"
        shutil.rmtree(local_path.parent, ignore_errors=True)
    except Exception as exc:  # noqa: BLE001
        session["state"] = "failed"
        session["error"] = public_error(exc, where="上传处理")
        _log.info(f"[upload] chunked processing failed: {exc}")
        # M-2: 处理失败时也清理本地临时目录，避免残留文件占盘。
        shutil.rmtree(local_path.parent, ignore_errors=True)
    finally:
        # P1-d：入库结束（无论成败）都释放全局预留额度，避免额度泄漏。
        _release_upload_reservation(session)


def _complete_direct_upload(upload_id: str, session: dict, payload: dict) -> JSONResponse:
    """OBS 直传的 complete：合并多段 + HEAD 核验 + 落 upload_records。

    与旧链路的分界：媒体字节已由浏览器直接 PUT 到 OBS，本服务不再经手内容。
    "上传完成"的权威时间点是**本函数 HEAD 核验通过**的那一刻，
    而不是前端最后一片 PUT 成功的那一刻（前端自述不可信，必须服务端核验）。
    """
    from . import obs_sdk

    object_key = session["obs_key"]
    obs_upload_id = session["obs_upload_id"]
    expected_size = int(session.get("size_bytes") or 0)
    expected_parts = int(session.get("expected_parts") or 0)
    parts = payload.get("parts") or []
    if not isinstance(parts, list) or not parts:
        raise HTTPException(status_code=400, detail="缺少分段清单 (parts)。")
    if expected_parts and len(parts) != expected_parts:
        raise HTTPException(status_code=400, detail="分段数量与声明大小不匹配，请重试。")

    # 1. complete 前用 ListParts 核验**实际**上传的总字节数。
    #    预签名 URL 只绑定段号/uploadId，并不限制浏览器实际 PUT 多少字节；
    #    只有在合并前拦住，才能避免超限字节产生 OBS 存储费用。
    listed = obs_sdk.list_parts(object_key, obs_upload_id, bucket=settings.obs_bucket_upload)
    if listed is not None and expected_size:
        actual_total = sum(int(p.get("size") or 0) for p in listed)
        if actual_total != expected_size:
            obs_sdk.abort_multipart(object_key, obs_upload_id, bucket=settings.obs_bucket_upload)
            raise HTTPException(status_code=409, detail="实际上传大小与声明不一致，请重新上传。")

    # 2. 合并多段（CompleteMultipartUpload）；失败即终止多段，回收已传分段，防 OBS 滞留
    if not obs_sdk.complete_multipart(object_key, obs_upload_id, parts, bucket=settings.obs_bucket_upload):
        obs_sdk.abort_multipart(object_key, obs_upload_id, bucket=settings.obs_bucket_upload)
        raise HTTPException(status_code=409, detail="云端合并失败，请重试。")

    # 3. HEAD 核验：对象必须存在且大小与 init 声明一致，挡住伪造 upload_id / 少传
    head = obs_sdk.head_object(object_key, bucket=settings.obs_bucket_upload)
    if head is None:
        raise HTTPException(status_code=409, detail="云端对象尚未就绪，请稍后重试。")
    actual = head.get("size")
    # 大小必须严格一致；读不到大小同样判失败（head_object 对非 2xx/缺 size 已返回 None）。
    # 旧写法 `actual is not None and ...` 会在读不到大小时跳过比较，等于失败开放。
    if expected_size and (actual is None or int(actual) != expected_size):
        # 已合并对象与声明不符：删除，避免超限字节滞留 OBS
        from .obs import delete_from_obs

        delete_from_obs(object_key, bucket=settings.obs_bucket_upload)
        raise HTTPException(status_code=409, detail="云端文件大小与声明不一致，请重新上传。")

    # 3. 元数据：直传后服务端没有本地副本，无法 ffprobe。
    #    前端 <video>/<img> 探测值仅用于展示与耗时预估；转码时 transcode() 会重新
    #    probe_metadata(source_path) 覆盖（transcode_service.py:2773），权威值以转码侧为准。
    client_media = payload.get("media") or {}
    if not isinstance(client_media, dict):
        client_media = {}
    media_info = {
        "upload_id": upload_id,
        "filename": session["filename"],
        "content_type": session["content_type"] or "video/mp4",
        "size_bytes": expected_size,
        "size_mb": round(expected_size / 1024 / 1024, 2),
        "duration_seconds": client_media.get("duration_seconds"),
        "width": client_media.get("width"),
        "height": client_media.get("height"),
        "codec": client_media.get("codec"),
        "kind": "image" if session.get("is_image") else "upload",
        "is_image": bool(session.get("is_image")),
        # 标记元数据来自客户端、尚未服务端核验；转码时会以真实 ffprobe 覆盖
        "probe_status": "client",
        "obs_key": object_key,
        "preview_url": sign_url_only(
            object_key, settings.preview_url_ttl_seconds, bucket=settings.obs_bucket_upload
        ) or "",
    }
    media_info["owner"] = str(session.get("owner") or "")
    _remember(upload_records, upload_id, media_info)
    session["media"] = media_info
    session["state"] = "ready"
    # 与 _process_chunked_upload 一致：入库结束释放全局预留额度
    _release_upload_reservation(session)
    return JSONResponse(content={"upload_id": upload_id, "state": "ready"})


@app.post("/api/uploads/init")
async def init_chunked_upload(payload: UploadInitRequest, request: Request) -> JSONResponse:
    _require_access(request)
    # 上传初期预检 OBS 凭证：过期立即 503 告知，避免分片全传完（进度条走完）才失败
    from .obs import check_obs_access
    _obs_ok, _obs_err = check_obs_access()
    if not _obs_ok:
        raise HTTPException(status_code=503, detail=_obs_err)
    _prune_upload_sessions()
    # M-2: 限制同时存在的上传会话数，避免内存/磁盘被大量空会话占满。
    if len(_upload_sessions) >= 200:
        raise HTTPException(status_code=429, detail="上传会话过多，请稍后重试。")
    filename = Path(payload.filename or "upload.mp4").name
    _validate_upload_type(payload.content_type, filename)
    is_image = _is_image_upload(payload.content_type, filename)
    # 图片素材用更小的上限（水印 logo 通常 <5MB）
    limit_mb = settings.image_max_mb if is_image else settings.max_upload_mb
    max_bytes = limit_mb * 1024 * 1024
    if payload.size_bytes <= 0 or payload.size_bytes > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"文件超过 {limit_mb} MB 限制。",
        )
    # P1-d：先占全局额度再建目录；额度不足直接 507，不产生任何残留。
    _reserve_upload(int(payload.size_bytes))
    upload_id = uuid.uuid4().hex[:16]

    # OBS 直传（多段上传）：媒体字节不经过本服务，浏览器直接 PUT 到 OBS。
    # SDK/凭证不就绪或 initiate 失败时回退本地分片旧链路，保证本地/测试环境可用。
    from . import obs_sdk

    if obs_sdk.sdk_ready():
        object_key = obs_key(upload_id, filename, "input")
        # OBS 网络调用放线程池：同步 SDK 若直接在事件循环里跑会阻塞全服务
        obs_upload_id = await run_in_threadpool(
            obs_sdk.initiate_multipart, object_key, content_type=payload.content_type
        )
        if obs_upload_id:
            part_size = DIRECT_UPLOAD_PART_SIZE
            expected_parts = (payload.size_bytes + part_size - 1) // part_size
            parts = [
                {
                    "partNumber": i + 1,
                    "url": obs_sdk.sign_upload_part_url(object_key, obs_upload_id, i + 1),
                }
                for i in range(expected_parts)
            ]
            _upload_sessions[upload_id] = {
                "owner": _request_subject(request),
                "filename": filename,
                "content_type": payload.content_type,
                "size_bytes": payload.size_bytes,
                "reserved": int(payload.size_bytes),
                "expected_parts": expected_parts,
                "received_bytes": 0,
                "is_image": is_image,
                "parts": 0,
                "state": "uploading",
                "created": monotonic(),
                # 直传模式：complete 走 _complete_direct_upload，不合并本地分片
                "mode": "obs_direct",
                "obs_key": object_key,
                "obs_upload_id": obs_upload_id,
            }
            return JSONResponse(content={
                "upload_id": upload_id,
                "chunk_size": part_size,
                "mode": "obs_direct",
                "parts": parts,
            })
        _log.info("[upload] OBS 直传 initiate 失败，回退本地分片")

    local_dir = settings.upload_dir / upload_id
    (local_dir / "chunks").mkdir(parents=True, exist_ok=True)
    # M-2: 一次性算出期望分片数；后续 PUT 只能落在 [0, expected_parts) 内。
    expected_parts = (payload.size_bytes + UPLOAD_CHUNK_SIZE - 1) // UPLOAD_CHUNK_SIZE
    _upload_sessions[upload_id] = {
        "owner": _request_subject(request),
        "filename": filename,
        "content_type": payload.content_type,
        "size_bytes": payload.size_bytes,
        "reserved": int(payload.size_bytes),
        "expected_parts": expected_parts,
        "received_bytes": 0,
        "is_image": is_image,
        "parts": 0,
        "state": "uploading",
        "created": monotonic(),
    }
    return JSONResponse(content={"upload_id": upload_id, "chunk_size": UPLOAD_CHUNK_SIZE})


@app.put("/api/uploads/{upload_id}/chunks/{index}")
async def put_upload_chunk(upload_id: str, index: int, request: Request) -> JSONResponse:
    """P1-d：分片 PUT 豁免全局限流，至少要限制同一素材的并发写，避免被打爆。"""
    session = _upload_sessions.get(upload_id)
    # 归属校验（审计中危项）：先确认 upload_id 属于当前主体，再动 inflight 计数器与文件。
    if session is not None:
        _authorize_subject(request, session.get("owner"), what="上传会话")
    if session is not None and int(session.get("inflight", 0)) >= 4:
        raise HTTPException(status_code=429, detail="同一素材的分片并发过多，请稍后再试。")
    if session is not None:
        session["inflight"] = int(session.get("inflight", 0)) + 1
    try:
        return await _put_upload_chunk_impl(upload_id, index, request)
    finally:
        if session is not None:
            session["inflight"] = max(0, int(session.get("inflight", 1)) - 1)


async def _put_upload_chunk_impl(upload_id: str, index: int, request: Request) -> JSONResponse:
    _require_access(request)
    session = _upload_sessions.get(upload_id)
    if session is None:
        raise HTTPException(status_code=404, detail="上传会话不存在或已过期。")
    if session.get("state") != "uploading":
        raise HTTPException(status_code=409, detail="上传会话状态异常。")
    expected_parts = int(session.get("expected_parts") or 0)
    if index < 0 or index >= 100000 or (expected_parts and index >= expected_parts):
        raise HTTPException(status_code=400, detail="分片序号非法。")
    chunk_dir = settings.upload_dir / upload_id / "chunks"
    if not chunk_dir.is_dir():
        raise HTTPException(status_code=404, detail="上传会话不存在或已过期。")
    # 审计 S2-03：旧代码先 `await request.body()` 再查大小，等于先把任意大的
    # 请求体读进内存，2MB 分片限制根本拦不住内存耗尽。改为流式读取，
    # 累计超过分片上限立即 413，不再为超限请求分配整块内存。
    buf = bytearray()
    async for part in request.stream():
        buf.extend(part)
        if len(buf) > UPLOAD_CHUNK_SIZE:
            raise HTTPException(status_code=413, detail="分片过大。")
    body = bytes(buf)
    if not body:
        raise HTTPException(status_code=400, detail="分片内容为空。")
    # M-2: 累计写入量不得超过初始化时声明的大小；超限立即删除会话目录并作废会话。
    # 同一分片允许覆盖（网络重试幂等），按旧片大小修正累计值。
    received = int(session.get("received_bytes", 0))
    size_bytes = int(session.get("size_bytes", 0))
    chunk_path = chunk_dir / f"{index:06d}.part"
    old_size = chunk_path.stat().st_size if chunk_path.exists() else 0
    new_total = received - old_size + len(body)
    if new_total > size_bytes:
        shutil.rmtree(settings.upload_dir / upload_id, ignore_errors=True)
        _drop_upload_session(upload_id)
        raise HTTPException(status_code=413, detail="分片总量超过声明大小。")
    chunk_path.write_bytes(body)
    session["received_bytes"] = max(0, new_total)
    session["parts"] = max(session.get("parts", 0), index + 1)
    return JSONResponse(content={"index": index, "bytes": len(body)})


@app.post("/api/uploads/{upload_id}/complete")
async def complete_chunked_upload(upload_id: str, request: Request) -> JSONResponse:
    _require_access(request)
    session = _upload_sessions.get(upload_id)
    if session is None:
        raise HTTPException(status_code=404, detail="上传会话不存在或已过期。")
    # 归属校验（审计中危项）：complete 会推进状态/合并 OBS 对象，必须先验归属，
    # 否则拿到他人 upload_id 就能越权合并/中断别人的上传。
    _authorize_subject(request, session.get("owner"), what="上传会话")
    if session.get("state") != "uploading":
        raise HTTPException(status_code=409, detail="上传会话状态异常。")

    # OBS 直传模式：媒体字节已由浏览器直接 PUT 到 OBS，不走本地分片合并。
    # 与旧链路的唯一区别是"字节在哪"，complete 的语义不变：服务端核验后才 ready。
    if session.get("mode") == "obs_direct":
        try:
            payload = await request.json()
        except Exception:  # noqa: BLE001 - 空 body / 非 JSON 统一按空 dict 走参数校验
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        # 整个合并 + HEAD 核验含多次同步 OBS 调用，放线程池，避免阻塞事件循环
        return await run_in_threadpool(_complete_direct_upload, upload_id, session, payload)

    upload_dir = settings.upload_dir / upload_id
    chunk_dir = upload_dir / "chunks"
    expected_parts = int(session.get("expected_parts") or 0)
    try:
        parts = sorted(chunk_dir.glob("*.part"))
        if not parts:
            raise HTTPException(status_code=400, detail="未收到任何分片。")
        if expected_parts and len(parts) != expected_parts:
            raise HTTPException(status_code=400, detail="分片数量与声明大小不匹配。")
        if [p.name for p in parts] != [f"{i:06d}.part" for i in range(len(parts))]:
            raise HTTPException(status_code=400, detail="分片缺失，请重新上传。")
        local_path = upload_dir / session["filename"]
        with local_path.open("wb") as target:
            for part in parts:
                target.write(part.read_bytes())
        if local_path.stat().st_size != session["size_bytes"]:
            raise HTTPException(status_code=400, detail="合并后文件大小不一致。")
        shutil.rmtree(chunk_dir, ignore_errors=True)
    except Exception:
        # M-2: 任何合并失败都清理目录并作废会话，避免残留占盘。
        shutil.rmtree(upload_dir, ignore_errors=True)
        _drop_upload_session(upload_id)
        raise
    session["state"] = "processing"
    # P1-d：有界线程池替代"每次 complete 新建一个线程"。
    # 并发 ffprobe/obsutil 的数量由 UPLOAD_PROCESS_CONCURRENCY 限制，多余任务排队。
    _UPLOAD_EXECUTOR.submit(_process_chunked_upload, upload_id, session, local_path)
    return JSONResponse(content={"upload_id": upload_id, "state": "processing"})


@app.get("/api/uploads/{upload_id}/status")
async def chunked_upload_status(upload_id: str, request: Request) -> JSONResponse:
    _require_access(request)
    session = _upload_sessions.get(upload_id)
    record = _recall(upload_records, upload_id)
    if session is None and record is None:
        raise HTTPException(status_code=404, detail="上传会话不存在或已过期。")
    # 红队 R-15：旧实现只验口令不验归属，任何合法会话拿到 upload_id 就能读他人素材元数据。
    _owner = (record or {}).get("owner") or (session or {}).get("owner")
    _authorize_subject(request, _owner, what="上传记录")
    state = session.get("state") if session else "ready"
    payload: dict = {"upload_id": upload_id, "state": state}
    if state == "ready":
        # 只回传展示必需字段，obs_key / owner 属于内部信息
        _media = record or (session or {}).get("media") or {}
        if isinstance(_media, dict):
            _media = {k: v for k, v in _media.items() if k in _MEDIA_PUBLIC_FIELDS}
        payload["media"] = _media
    elif state == "failed" and session:
        payload["error"] = session.get("error", "上传失败。")
    return JSONResponse(content=payload)


# ---------------------------------------------------------------------------
# 文件上传: 接收视频 -> 存本地临时 -> 上传 OBS -> ffprobe -> 返回元数据
# ---------------------------------------------------------------------------

@app.post("/api/uploads")
async def upload_video(
    file: UploadFile = File(...), request: Request = None  # noqa: B008
) -> Response:
    """接收视频文件上传，存到 OBS，返回 upload_id 和元数据。"""
    _require_access(request)

    # 文件名净化：仅取 basename，杜绝 ../ 路径遍历
    filename = Path(file.filename or "upload.mp4").name or "upload.mp4"
    _validate_upload_type(file.content_type, filename)
    is_image = _is_image_upload(file.content_type, filename)
    limit_mb = settings.image_max_mb if is_image else settings.max_upload_mb
    max_bytes = limit_mb * 1024 * 1024

    upload_id = uuid.uuid4().hex[:16]

    # 流式写入本地临时目录，避免整文件读入内存；超限立即中止并清理
    local_dir = settings.upload_dir / upload_id
    local_dir.mkdir(parents=True, exist_ok=True)
    local_path = local_dir / filename
    size_bytes = 0
    try:
        with local_path.open("wb") as target:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size_bytes += len(chunk)
                if size_bytes > max_bytes:
                    raise HTTPException(
                        status_code=413,
                        detail=f"文件超过 {limit_mb} MB 限制。",
                    )
                target.write(chunk)
        if size_bytes == 0:
            raise HTTPException(status_code=400, detail="空文件。")
    except HTTPException:
        shutil.rmtree(local_dir, ignore_errors=True)
        raise

    # ffprobe 获取元数据（子进程，线程化避免阻塞事件循环）
    meta = await run_in_threadpool(probe_metadata, local_path)

    # 上传到 OBS
    obs_object_key = obs_key(upload_id, filename, "input")
    obs_ok = await run_in_threadpool(
        upload_to_obs, local_path, obs_object_key, bucket=settings.obs_bucket_upload
    )

    # 清理本地临时文件（已传到 OBS）
    shutil.rmtree(local_dir, ignore_errors=True)

    if not obs_ok:
        raise HTTPException(status_code=502, detail="上传到 OBS 失败。")

    media_info = {
        "upload_id": upload_id,
        "filename": filename,
        "content_type": file.content_type or "video/mp4",
        "size_bytes": size_bytes,
        "size_mb": round(size_bytes / 1024 / 1024, 2),
        "duration_seconds": meta.get("duration_seconds"),
        "width": meta.get("width"),
        "height": meta.get("height"),
        "codec": meta.get("codec"),
        "kind": "image" if is_image else "upload",
        "is_image": is_image,
        "probe_status": "image" if is_image else ("ok" if meta else "unknown"),
        "is_hdr": meta.get("is_hdr"),
        "hdr_type": meta.get("hdr_type"),
        "is_hdr_vivid": meta.get("is_hdr_vivid"),
        "has_dynamic_metadata": meta.get("has_dynamic_metadata"),
        "is_10bit": meta.get("is_10bit"),
        "pix_fmt": meta.get("pix_fmt"),
        "color_primaries": meta.get("color_primaries"),
        "color_transfer": meta.get("color_transfer"),
        "obs_key": obs_object_key,
    }
    media_info["owner"] = _request_subject(request)
    _remember(upload_records, upload_id, media_info)

    return JSONResponse(content=media_info)


@app.post("/api/image/resize")
@_media_limited
def image_resize(payload: ImageResizeRequest, request: Request) -> Response:
    """独立图片缩放：从 OBS 下载已上传图片，按尺寸缩放后写回 OBS，返回短时签名下载链接。"""
    _require_access(request)
    if not (payload.width or payload.height or payload.max_length or payload.percent):
        raise HTTPException(status_code=400, detail="请指定缩放尺寸 (width/height/max_length/percent)。")

    _authorize_upload(request, payload.upload_id)
    src_key = obs_key(payload.upload_id, Path(payload.filename).name, "input")
    with tempfile.TemporaryDirectory(prefix="img_resize_") as td:
        tmp = Path(td)
        src = download_from_obs(src_key, tmp / "src", bucket=settings.obs_bucket_upload)
        if not src:
            raise HTTPException(status_code=404, detail="源图片不存在或已过期。")
        ext = (payload.fmt or src.suffix.lstrip(".") or "png").lower().lstrip(".")
        if ext not in ("png", "jpg", "jpeg", "webp"):
            ext = "png"
        out_name = f"{Path(payload.filename).stem}_resized.{ext}"
        out = tmp / out_name
        info = resize_image(src, out, payload.width, payload.height,
                            payload.max_length, payload.percent, fmt=ext)
        if "error" in info:
            raise HTTPException(status_code=422, detail=info["error"])

        out_key = _artifact_key(payload.upload_id, "resize", payload.model_dump(), out_name)
        if not upload_to_obs(out, out_key, bucket=settings.obs_bucket_done):
            raise HTTPException(status_code=502, detail="缩放结果上传 OBS 失败。")

    url = sign_url_autodelete(out_key, settings.signed_url_ttl_seconds, bucket=settings.obs_bucket_done) or ""
    return JSONResponse(content={
        "upload_id": payload.upload_id,
        "filename": out_name,
        "width": info.get("width"),
        "height": info.get("height"),
        "pix_fmt": info.get("pix_fmt"),
        "bytes": info.get("bytes"),
        "format": ext,
        "download_url": url,
        "file_url": _ticket_url(out_key, out_name),
        "obs_key": out_key,
    })


@app.post("/api/media/gif")
@_media_limited
def media_build_gif(payload: GifBuildRequest, request: Request) -> Response:
    """多张图片（按 upload_ids 顺序）合成 GIF。"""
    _require_access(request)
    with tempfile.TemporaryDirectory(prefix="gif_build_") as td:
        tmp = Path(td)
        imgs: list[Path] = []
        for i, uid in enumerate(payload.upload_ids):
            fn = payload.filenames[i] if i < len(payload.filenames) else payload.filename
            _authorize_upload(request, uid)
            src = download_from_obs(obs_key(uid, Path(fn).name, "input"), tmp / "src", bucket=settings.obs_bucket_upload)
            if not src:
                raise HTTPException(status_code=404, detail=f"第 {i+1} 张图片不存在或已过期。")
            # 统一按序命名（build_gif 读 %05d.png）
            dst = tmp / f"{i:05d}.png"
            norm = resize_image(src, dst, max_length=payload.max_length, fmt="png")
            if "error" in norm:
                raise HTTPException(status_code=422, detail=f"第 {i+1} 张图片处理失败: {norm['error']}")
            imgs.append(dst)
        out = tmp / "animation.gif"
        info = build_gif(imgs, out, fps=payload.fps, loop=payload.loop, max_length=payload.max_length)
        if "error" in info:
            raise HTTPException(status_code=422, detail=info["error"])
        out_key = _artifact_key(payload.upload_ids[0], "gif", payload.model_dump(), "animation.gif")
        if not upload_to_obs(out, out_key, bucket=settings.obs_bucket_done):
            raise HTTPException(status_code=502, detail="GIF 上传 OBS 失败。")
    url = sign_url_autodelete(out_key, settings.signed_url_ttl_seconds, bucket=settings.obs_bucket_done) or ""
    return JSONResponse(content={"obs_key": out_key, "download_url": url,
                                 "file_url": _ticket_url(out_key, "animation.gif", "image/gif"),
                                 "width": info.get("width"), "height": info.get("height"),
                                 "bytes": info.get("bytes"), "frames": len(imgs)})


@app.post("/api/media/gif/frames")
@_media_limited
def media_gif_frames(payload: GifFramesRequest, request: Request) -> Response:
    """GIF 逐帧拆解，打包 ZIP 返回。"""
    _require_access(request)
    with tempfile.TemporaryDirectory(prefix="gif_frames_") as td:
        tmp = Path(td)
        _authorize_upload(request, payload.upload_id)
        src = download_from_obs(obs_key(payload.upload_id, payload.filename, "input"), tmp / "src", bucket=settings.obs_bucket_upload)
        if not src:
            raise HTTPException(status_code=404, detail="GIF 不存在或已过期。")
        fd = tmp / "frames"
        info = extract_gif_frames(src, fd, fmt=payload.fmt)
        if "error" in info:
            raise HTTPException(status_code=422, detail=info["error"])
        zip_path = tmp / "gif_frames.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in info["paths"]:
                zf.write(f, f.name)
        out_key = _artifact_key(payload.upload_id, "gif_frames", payload.model_dump(), "gif_frames.zip")
        if not upload_to_obs(zip_path, out_key, bucket=settings.obs_bucket_done):
            raise HTTPException(status_code=502, detail="逐帧 ZIP 上传 OBS 失败。")
    url = sign_url_autodelete(out_key, settings.signed_url_ttl_seconds, bucket=settings.obs_bucket_done) or ""
    return JSONResponse(content={"obs_key": out_key, "download_url": url,
                                 "file_url": _ticket_url(out_key, "gif_frames.zip", "application/zip"),
                                 "frames": info["frames"], "format": info["format"]})


@app.post("/api/media/clip")
@_media_limited
def media_clip(payload: ClipRequest, request: Request) -> Response:
    """按起止时间裁剪视频片段（方案A：用户直述时间）。"""
    _require_access(request)
    if not (payload.end > 0 or payload.duration > 0):
        raise HTTPException(status_code=400, detail="请指定 end 或 duration。")
    _authorize_upload(request, payload.upload_id)
    src_key = obs_key(payload.upload_id, Path(payload.filename).name, "input")
    with tempfile.TemporaryDirectory(prefix="clip_") as td:
        tmp = Path(td)
        src = download_from_obs(src_key, tmp / "src", bucket=settings.obs_bucket_upload)
        if not src:
            raise HTTPException(status_code=404, detail="源视频不存在或已过期。")
        meta = probe_metadata(src)
        end = payload.end
        if end <= 0:
            end = payload.start + payload.duration
        # 越界 clamp
        total = meta.get("duration_seconds") or end
        if total > 0:
            end = min(end, float(total))
        if end <= payload.start:
            raise HTTPException(status_code=400, detail="裁剪时间超出视频范围。")
        out = tmp / "clip.mp4"
        info = clip_video(src, out, payload.start, end=end, precise=payload.precise,
                          is_hdr=bool(meta.get("is_hdr")), color_meta=meta)
        if "error" in info:
            raise HTTPException(status_code=422, detail=info["error"])
        out_key = _artifact_key(payload.upload_id, "clip", payload.model_dump(), "clip.mp4")
        if not upload_to_obs(out, out_key, bucket=settings.obs_bucket_done):
            raise HTTPException(status_code=502, detail="裁剪结果上传 OBS 失败。")
    url = sign_url_autodelete(out_key, settings.signed_url_ttl_seconds, bucket=settings.obs_bucket_done) or ""
    return JSONResponse(content={"obs_key": out_key, "download_url": url,
                                 "file_url": _ticket_url(out_key, "clip.mp4", "video/mp4"),
                                 "start": payload.start, "end": end, "precise": payload.precise,
                                 "duration_seconds": info.get("duration_seconds"),
                                 "is_hdr": info.get("is_hdr"), "bytes": info.get("bytes")})


@app.post("/api/media/highlight")
@_media_limited
def media_highlight(payload: HighlightRequest, request: Request) -> Response:
    """LLM 识别精彩片段并裁剪（方案B）。抽帧→多模态模型选时间窗→裁剪。"""
    _require_access(request)
    _authorize_upload(request, payload.upload_id)
    src_key = obs_key(payload.upload_id, Path(payload.filename).name, "input")
    with tempfile.TemporaryDirectory(prefix="highlight_") as td:
        tmp = Path(td)
        src = download_from_obs(src_key, tmp / "src", bucket=settings.obs_bucket_upload)
        if not src:
            raise HTTPException(status_code=404, detail="源视频不存在或已过期。")
        meta = probe_metadata(src)
        total = payload.duration or (meta.get("duration_seconds") or 0)
        if total <= 0:
            raise HTTPException(status_code=422, detail="无法确定视频时长，请传 duration。")
        # 抽帧：最多 30 帧，间隔 interval
        n = min(30, max(1, int(total / payload.interval)))
        frames_b64: list[tuple[float, str]] = []
        fd = tmp / "samples"; fd.mkdir(parents=True, exist_ok=True)
        # 逐次 seek 抽帧（视频）
        for i in range(n):
            t = min(total - 0.1, i * payload.interval)
            fp = fd / f"s_{i:03d}.jpg"
            subprocess.run([settings.ffmpeg_path, "-y", "-ss", f"{t:.2f}", "-i", str(src),
                            "-frames:v", "1", "-vf", "scale=320:-2", "-q:v", "5", str(fp)],
                           capture_output=True, timeout=60)
            if fp.exists():
                frames_b64.append((round(t, 2), base64.b64encode(fp.read_bytes()).decode()))
        if not frames_b64:
            raise HTTPException(status_code=422, detail="抽帧失败。")
        # 精彩片段识别：请求体过大或图片不被接受时均匀抽稀（30→15→8→4），
        # 并同步把新的抽帧间隔传给 prompt，否则模型按旧间隔推算时间戳会整体错位。
        sampled_total = len(frames_b64)
        interval = payload.interval
        degraded = False
        highlights: list[dict] = []
        err = ""
        for _ in range(4):
            highlights, err = request_vision_highlights(
                frames_b64, settings, payload.instruction, interval_seconds=interval
            )
            if not err:
                break
            if err != DEGRADABLE_ERROR or len(frames_b64) <= 4:
                break
            frames_b64 = frames_b64[::2]
            interval *= 2
            degraded = True
        if err or not highlights:
            raise HTTPException(
                status_code=502,
                detail=public_error_detail(err or "无结果", where="精彩片段识别"),
            )

        # 裁剪每段精彩片段
        results = []
        for idx, h in enumerate(highlights):
            s = max(0.0, h["start"]); e = min(total, h["end"])
            if e <= s:
                continue
            out = tmp / f"highlight_{idx+1}.mp4"
            ci = clip_video(src, out, s, end=e, precise=False,
                            is_hdr=bool(meta.get("is_hdr")), color_meta=meta)
            if "error" in ci:
                continue
            out_key = _artifact_key(payload.upload_id, "highlight", {**payload.model_dump(), "index": idx + 1}, f"highlight_{idx+1}.mp4")
            if upload_to_obs(out, out_key, bucket=settings.obs_bucket_done):
                results.append({"start": s, "end": e, "reason": h.get("reason", ""),
                                "download_url": sign_url_autodelete(out_key, settings.signed_url_ttl_seconds, bucket=settings.obs_bucket_done) or "",
                                "file_url": _ticket_url(out_key, f"highlight_{idx+1}.mp4", "video/mp4"),
                                "obs_key": out_key, "bytes": ci.get("bytes")})
        if not results:
            raise HTTPException(status_code=422, detail="精彩片段裁剪未产出文件。")
    return JSONResponse(content={
        "highlights": results,
        "frames_sampled": sampled_total,
        "frames_used": len(frames_b64),
        "degraded": degraded,
    })


@app.get("/api/uploads/{upload_id}/content")
def uploaded_content(upload_id: str, request: Request) -> Response:
    """获取上传视频的预览 URL（OBS 签名 URL）。"""
    _require_access(request)
    record = _authorize_upload(request, upload_id)
    if not record:
        raise HTTPException(status_code=404, detail="上传记录不存在或已过期。")
    obs_object_key = record.get("obs_key", "")
    if not obs_object_key:
        raise HTTPException(status_code=404, detail="OBS 对象键缺失。")
    url = sign_url_only(obs_object_key, settings.preview_url_ttl_seconds, bucket=settings.obs_bucket_upload)
    if not url:
        raise HTTPException(status_code=502, detail="生成 OBS 下载链接失败。")
    return JSONResponse(content={"preview_url": url})


@app.get("/api/files/{token}")
def download_by_ticket(token: str, request: Request) -> Response:
    """按票据同源回传产物。

    OBS 签名 URL 跨域，`<a download>` 在跨域链接上会被浏览器忽略，点击变成当前页
    跳转，触发 beforeunload 的"是否离开该网站"。同源接口 + Content-Disposition
    才能让下载真的落到磁盘，且不打断页面状态。
    """
    # 只校验路径签名，不校验访问口令头：下载是普通 <a> 导航，带不上自定义头
    _require_download(request)
    # SEC-02：这是 GET，不走中间件里只管 POST/PUT 的限流；而每命中一次就要从 OBS
    # 完整拉一遍对象（mkdtemp → 落盘 → FileResponse），票据又按对象键复用，
    # 同一条 URL 一小时内可无限次触发。独立分桶按 IP 限速，挡住放大式下载。
    _allowed, _retry_after = planner_limiter.allow(
        f"downloads:{_client_key(request)}",
        settings.rate_limit_downloads_per_minute,
        60,
    )
    if not _allowed:
        raise HTTPException(
            status_code=429,
            detail="下载请求过于频繁，请稍后重试。",
            headers={"Retry-After": str(_retry_after)},
        )
    ticket = _recall(download_tickets, token)
    if not ticket:
        # 前端会把这个 detail 原样 toast 出来，所以要说清是哪一类失效
        _log.info(f"[Download] ticket miss: {token[:8]}… (未知或已过期)")
        raise HTTPException(status_code=404, detail="下载链接已失效，请重新生成。")
    tmp = tempfile.mkdtemp(prefix="dl_")
    path = download_from_obs(ticket["key"], tmp, bucket=ticket["bucket"])
    if not path:
        shutil.rmtree(tmp, ignore_errors=True)
        # 带上桶和键，日志里才能判断是权限、桶配错还是对象真没了
        _log.info(f"[Download] obs fetch failed: bucket={ticket['bucket']} key={ticket['key']}")
        raise HTTPException(status_code=404, detail="产物不存在或已过期，请重新生成。")
    return FileResponse(
        path,
        filename=ticket["filename"],
        media_type=ticket["media_type"],
        background=BackgroundTask(shutil.rmtree, tmp, ignore_errors=True),
    )


@app.get("/api/media/sample")
async def sample_media() -> MediaInfo:
    return uploads.default_media()


# ---------------------------------------------------------------------------
# 计划生成
# ---------------------------------------------------------------------------


def _plan_note(media: MediaInfo) -> str:
    """计划说明按素材类型切换：图片没有「截帧」这回事，不能照搬视频措辞。"""
    noun = "图片" if media.is_image else "视频"
    actions = "转码、水印与缩放" if media.is_image else "转码、水印与截帧"
    return (
        f"{noun}已上传至 OBS；点击「开始转码」后服务端 FFmpeg 将从 OBS 拉取源文件，"
        f"执行{actions}，结果传回 OBS 并生成 1 小时有效的下载链接。"
    )


def _plan_file_content(model: BaseModel) -> str:
    """可下载计划文件的正文：剔除带 exp/sig 的临时凭证链接，与报告同一口径。

    API 响应仍保留 ``plan_download_url``（前端下载按钮与 tests/test_api.py 都依赖它），
    只有落进文件的那一份要脱敏——用户把计划文件发给别人时，不该顺带把 1 小时内
    可下载该计划的票据、以及 OBS 预览签名链接一起发出去。
    """
    payload = model.model_dump()
    payload.pop("plan_download_url", None)
    media = payload.get("media")
    if isinstance(media, dict):
        media.pop("preview_url", None)
    payload["download_note"] = "签名下载链接含临时凭证，不写入计划文件；请在页面下载按钮处获取。"
    return json.dumps(payload, ensure_ascii=False, indent=2)


@app.post("/api/plans", response_model=LocalPlanResponse)
async def create_local_plan(
    payload: LocalPlanRequest, request: Request
) -> LocalPlanResponse:
    """生成执行计划（服务端 FFmpeg 模式）。"""
    _require_access(request)
    media = payload.media
    plan: AgentPlan | None = None
    planner_reason: str | None = None

    # 片段操作（裁剪/精彩片段）意图明确，优先用规则引擎生成 media.* 计划，
    # 避免 LLM 忽略新工具而回退成普通截帧（核心卖点：一句话驱动片段操作）。
    _pp = payload.prompt
    _pp_lower = _pp.lower()
    _media_intent = bool(
        _extract_clip_range(_pp, float(media.duration_seconds or 0))
        or ("高光" in _pp or ("精彩" in _pp and "片段" in _pp) or "最精彩的" in _pp)
        or any(kw in _pp_lower for kw in ("做成gif", "转成gif", "合成gif", "生成gif", "转动图", "做动图",
                                    "逐帧截图", "逐帧导出", "拆成图片", "逐帧图片", "缩放图片", "图片缩放", "缩小图片", "放大图片", "缩小到", "放大到", "缩放到", "缩小一半", "放大一半", "缩小视频", "放大视频", "视频缩放", "缩放视频"))
    )
    if _media_intent:
        planner_reason = "检测到片段操作意图，使用规则引擎精确编排。"
    elif settings.llm_configured:
        plan, planner_reason = await request_llm_plan(
            payload.prompt, media, mode="local", is_disconnected=request.is_disconnected
        )
    else:
        planner_reason = "未配置 LLM_API_KEY；已使用本地规则计划。"

    planner_mode = "llm" if (plan is not None and not _media_intent) else "fallback"
    if plan is None:
        plan = build_fallback_plan(payload.prompt, media, mode="local")

    plan_id = uuid.uuid4().hex
    response = LocalPlanResponse(
        plan_id=plan_id,
        status="planned",
        mode="server-ffmpeg",
        team_name=settings.team_name,
        created_at=datetime.now(UTC).isoformat(),
        planner=PlannerInfo(
            mode=planner_mode,
            model=settings.llm_model if planner_mode == "llm" else "bukaopu-local-rules-v1",
            label=planner_label(planner_mode, settings.llm_provider),
            reason=planner_reason,
            thinking_mode=settings.llm_thinking_mode,
        ),
        plan=plan,
        media=media,
        note=_plan_note(media),
        plan_download_url=_download_url(f"/api/plans/{plan_id}/plan"),
    )
    _remember(local_plans, plan_id, response)
    _remember(local_plan_context, plan_id,
              {"prompt": payload.prompt, "owner": _request_subject(request)})
    return response


def _plan_json_headers(title: str, plan_id: str) -> dict[str, str]:
    """计划清单 JSON 的下载名：中文计划标题 + 时间戳 +「计划」（2026-11-24）。

    旧实现固定 `yanlian-local-plan-<id>.json`，和产物「中文名 + 时间戳」的口径不一致，
    用户下载目录里一半中文一半英文（他还以为是拼音/品牌名）。

    HTTP 头只能放 latin-1，中文必须按 RFC 5987 走 `filename*=UTF-8''…`；
    同时保留一个 ASCII 的 `filename` 兜老旧客户端（它会优先用带星号的那个）。
    """
    name = f"{_artifact_stem([], title, '')}_计划.json"
    return {
        "Content-Disposition": (
            f'attachment; filename="plan-{plan_id}.json"; '
            f"filename*=UTF-8''{quote(name, safe='')}"
        )
    }


@app.get("/api/plans/{plan_id}/plan")
async def download_local_plan(plan_id: str, request: Request) -> Response:
    _require_download(request)
    plan = _recall(local_plans, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="本地计划不存在或已过期。")
    content = _plan_file_content(plan)
    return Response(
        content=content,
        media_type="application/json; charset=utf-8",
        headers=_plan_json_headers(getattr(plan, "title", ""), plan_id),
    )


# ---------------------------------------------------------------------------
# 服务端转码: 从 OBS 拉源文件 -> FFmpeg -> 结果传回 OBS -> 返回下载链接
# ---------------------------------------------------------------------------

_transcode_jobs: OrderedDict[str, tuple[float, dict]] = OrderedDict()

# 僵尸任务的宽限期：在「线程已死」或「进度停滞」之上再等这么久才清理。
# 不用 0：线程刚结束的那一瞬间 is_alive() 已翻假，但状态字段可能还没写完
# （finally 里还有 _settle_fingerprint / release），立刻删会丢终态结果。
_ZOMBIE_GRACE_SECONDS = 120

# 进度停滞阈值：线程活着但长时间没有任何进度回调 = 卡死（不是"慢"）。
# 取 transcode_max_seconds 的 2 倍，参照鸿蒙 HiCollie 的分级判死（stuckTimeout
# 告警、2 倍才判卡死）与 Kubernetes 三探针分离的设计：存活/就绪/启动各管一件事，
# 这里同理——线程存活管"进程还在不在"，进度心跳管"业务有没有前进"。
# 之所以不用固定值：逐帧导出单步就可能跑十几分钟（_bulk_encode_timeout 按帧数
# 折算），固定阈值会把正常的重活误判成僵死。
def _stall_threshold() -> float:
    return float(settings.transcode_max_seconds) * 2 + _ZOMBIE_GRACE_SECONDS


def _job_is_alive(entry: tuple[float, dict]) -> bool:
    """任务是否仍有真实进展。

    三个独立信号，任一成立即视为存活（宁可多留一条，不能删掉在跑的任务）：

    1. **线程存活**（`Thread.is_alive()`）—— 唯一能区分"死了"和"在跑"的硬信号。
       状态字段是任务自己写的，线程崩了就不会写终态，光看 status 会把僵尸
       永远当成在跑。
    2. **进度心跳新鲜** —— 抓"活着但卡死"：`proc.wait()` 卡住时线程仍 is_alive()，
       但业务没有前进。
    3. **未超硬墙钟上限** —— `transcode_max_seconds` + 宽限。兜底，防止
       进度回调本身也卡住导致心跳永远"新鲜"（如回调里等锁）。

    转发到沙箱执行的任务（`_dispatched`）没有本地线程，上面三条信号全部失效：
    存活与否只能看"沙箱有没有在期限内回报"，由 `_dispatch_deadline` 单独判定。
    """
    state = entry[1]
    if state.get("_dispatched"):
        deadline = state.get("_dispatch_deadline")
        return deadline is None or monotonic() <= deadline
    thread = state.get("_thread")
    if thread is not None and thread.is_alive():
        # 线程活着，但要看它是不是卡住了
        now = monotonic()
        beat = state.get("_heartbeat")
        if beat is not None and now - beat > _stall_threshold():
            return False  # 活着但进度停滞超过阈值 → 僵死
        if now - entry[0] > _stall_threshold():
            return False  # 超硬上限，即使心跳新鲜也不信
        return True
    # 线程已结束（或从未启动）：给它一点时间写终态
    return monotonic() - entry[0] <= _ZOMBIE_GRACE_SECONDS


def _sweep_transcode_jobs() -> None:
    """清掉过期任务（审计 CODE-02）。

    旧实现只在前端**继续轮询**且发现超 TTL 时才删：用户关掉页面、或者任务跑完
    没人再问，那条记录就永久驻留 —— 而每条都带着完整结果字典（产物清单、逐帧
    链接、水印数组）。演示环境连跑几天就是只涨不降。
    登记新任务时顺手扫一遍：O(n) 且 n 被 TTL 兜住，不额外起线程。

    ⚠️ 不能只按登记时间清：`store_ttl_seconds` 默认 3600s，而
    `transcode_max_seconds` 默认 7200s（上限 86400s）—— 长任务完全可能跑过 TTL，
    删掉会让 `_run_transcode_job` 里的 `_transcode_jobs.get(job_id)` 拿到 None，
    转码跑完了但结果静默丢失。

    ⚠️ 也不能只按 status 清：status 是任务自己写的，线程崩了（finally 里
    `_settle_fingerprint` / `release` 抛异常、或被 daemon 连带终止）就不会写终态，
    那条记录会永远停在 running。2026-12-06 的第一版就踩了这个坑——把"误删在飞
    任务"换成了"永久泄漏"。因此判存活要用 `_job_is_alive()` 的三层信号，
    其中线程 `is_alive()` 是独立于任务自述的硬信号。
    """
    cutoff = monotonic() - settings.store_ttl_seconds
    _expire_dispatched_jobs_locked()
    for job_id, entry in list(_transcode_jobs.items()):
        if entry[0] > cutoff:
            continue  # 未过期
        if _job_is_alive(entry):
            continue  # 真的还在跑（或刚结束还没写完终态）
        _transcode_jobs.pop(job_id, None)


def _prune_transcode_jobs() -> None:
    """硬上限兜底：`_transcode_jobs` 是唯一不走 `_remember` LRU 的表。

    sweep 只在登记新任务时触发，如果服务再没有新任务进来、或僵尸记录卡在
    "活着"判定边缘，表仍会只涨不降。这里按 `max_stored_items` 淘汰最旧的，
    与 `_remember` 的行为对齐。注意只在记录已过期且非存活时才淘汰——
    宁可超限也不能删掉正在跑的任务（那会丢结果）。
    """
    limit = max(64, settings.max_stored_items)
    if len(_transcode_jobs) <= limit:
        return
    for job_id, entry in list(_transcode_jobs.items()):
        if len(_transcode_jobs) <= limit:
            break
        if _job_is_alive(entry):
            continue
        _transcode_jobs.pop(job_id, None)


# 周期清理间隔。参照 Neops 的 BLACKBOARD_JOB_CHECK_INTERVAL（每分钟）与鸿蒙
# HiCollie 的 watchdog 周期判活：光靠"登记新任务时顺手扫"不够——演示环境
# 空闲时没有新任务，僵尸记录就永远没人清。5 分钟一次足够：TTL 本身是小时级，
# 清理延迟几分钟不影响内存曲线，过于频繁反而徒增锁竞争。
_JANITOR_INTERVAL_SECONDS = 300


def _janitor_loop() -> None:
    """周期清理僵尸转码任务。

    放在 lifespan 里以 daemon 线程起，停机时随进程退出，不阻塞关闭。
    整个循环吞异常并留痕：清理线程崩了不能连累主服务，但也不能静默——
    否则内存只涨不降时没人知道是 janitor 死了。
    """
    while True:
        time.sleep(_JANITOR_INTERVAL_SECONDS)
        try:
            with _idem_lock:
                _sweep_transcode_jobs()
                _prune_transcode_jobs()
        except Exception as exc:  # noqa: BLE001
            _log.warning(f"[Janitor] 清理转码任务失败（不影响主流程）：{exc!r}")


def _settle_fingerprint_locked(fingerprint: str, result_id: str | None = None) -> None:
    """结算幂等状态。调用方必须已持 `_idem_lock`。"""
    _transcode_inflight.pop(fingerprint, None)
    if result_id:
        _transcode_done[fingerprint] = result_id
        limit = max(64, settings.max_stored_items)
        while len(_transcode_done) > limit:
            _transcode_done.pop(next(iter(_transcode_done)))


def _settle_fingerprint(fingerprint: str, result_id: str | None = None) -> None:
    """任务结束时结算幂等状态：失败只释放在飞名额，成功额外登记可复用结果。"""
    with _idem_lock:
        _settle_fingerprint_locked(fingerprint, result_id)


def _finalize_dispatched_job(state: dict, *, locked: bool = False) -> None:
    """转发任务的收尾：结算幂等指纹 + 还并发名额，只做一次。

    本机转码在 `_run_transcode_job` 的 finally 里收尾；转发任务没有本地线程，
    收尾只能落在"收到终态回调"和"超期判失败"两处 —— 漏掉任何一处，
    在飞名额与 `_transcode_inflight` 就永远不还，同一份计划再也提交不上去。
    """
    if not state.pop("_sem_held", False):
        return
    fingerprint = str(state.get("_fingerprint") or "")
    result_id = str((state.get("result") or {}).get("result_id") or "") or None
    if fingerprint:
        if locked:
            _settle_fingerprint_locked(fingerprint, result_id)
        else:
            _settle_fingerprint(fingerprint, result_id)
    _TRANSCODE_SEM.release()


def _expire_dispatched_jobs_locked() -> None:
    """转发任务超期未回调 → 判失败并收尾。调用方必须已持 `_idem_lock`。"""
    now = monotonic()
    for job_id, entry in list(_transcode_jobs.items()):
        state = entry[1]
        if not state.get("_dispatched"):
            continue
        if state.get("status") in ("succeeded", "failed"):
            continue
        deadline = state.get("_dispatch_deadline")
        if deadline is None or now <= deadline:
            continue
        state["status"] = "failed"
        state["stage"] = "失败"
        state["error"] = "转码机在限定时间内没有回报结果，任务已判失败。"
        _log.warning(f"[Dispatch] 任务超期未回调，已判失败 job={job_id}")
        _finalize_dispatched_job(state, locked=True)


def _transcode_poll_interval_ms() -> int:
    try:
        return max(500, int(os.getenv("TRANSCODE_POLL_INTERVAL_MS", "1500")))
    except ValueError:
        return 1500


def _run_transcode_job(
    job_id: str,
    upload_id: str,
    filename: str,
    plan: dict,
    media: dict,
    fingerprint: str,
) -> None:
    entry = _transcode_jobs.get(job_id)
    if entry is not None:
        entry[1]["status"] = "running"
        entry[1]["progress"] = 1
        entry[1]["stage"] = "准备中"
        # 心跳 + 线程引用：sweep 靠这两个信号区分"在跑"和"死了"（见 _job_is_alive）。
        entry[1]["_heartbeat"] = monotonic()
        entry[1]["_thread"] = threading.current_thread()

    def _on_progress(pct: float, stage: str) -> None:
        current = _transcode_jobs.get(job_id)
        if current is not None:
            current[1]["progress"] = round(float(pct), 1)
            current[1]["stage"] = stage
            # 每次进度回调刷新心跳：这是"业务确实在前进"的证据，
            # 区别于线程存活（线程可能活着但卡在 proc.wait()）。
            current[1]["_heartbeat"] = monotonic()
            _maybe_push_progress(job_id, current[1])

    result_id: str | None = None
    try:
        result = transcode(upload_id, filename, plan, media, progress_cb=_on_progress)
        # 计划级提示（例如"已自动改用 PNG"）也要出现在结果里，前端才能展示。
        # 但"未上传源视频"类提示是计划生成于上传之前时的历史状态：既然本任务
        # 已经带着鉴权通过的 upload_id 执行完成，这条提示就是事实性错误，必须剔除。
        _plan_warnings = [str(w) for w in (plan.get("warnings") or [])]
        if upload_id:
            from .planner import _is_stale_upload_warning
            _plan_warnings = [w for w in _plan_warnings if not _is_stale_upload_warning(w)]
        if _plan_warnings and result.get("status") != "failed":
            result["warnings"] = _plan_warnings + list(result.get("warnings") or [])
        if result.get("status") == "failed":
            entry = _transcode_jobs.get(job_id)
            if entry is not None:
                entry[1]["status"] = "failed"
                entry[1]["error"] = result.get("error", "转码失败。")
                entry[1]["result"] = result
            return
        result_id = uuid.uuid4().hex[:16]
        result["result_id"] = result_id
        owner_entry = _transcode_jobs.get(job_id)
        result["owner"] = str(owner_entry[1].get("owner") or "") if owner_entry else ""
        _remember(transcode_results, result_id, result)
        entry = _transcode_jobs.get(job_id)
        if entry is not None:
            entry[1]["status"] = "succeeded"
            entry[1]["progress"] = 100
            entry[1]["stage"] = "完成"
            entry[1]["result"] = result
    except Exception as exc:  # noqa: BLE001
        _log.info(f"[transcode] job {job_id} failed: {exc}")
        entry = _transcode_jobs.get(job_id)
        if entry is not None:
            entry[1]["status"] = "failed"
            entry[1]["error"] = public_error(exc, where="转码")
    finally:
        # 失败/异常只释放在飞名额（允许重试）；成功额外登记结果供重复提交复用
        _settle_fingerprint(fingerprint, result_id)
        # SEC-03：与 start_transcode 里的 acquire 成对，成功失败都要还名额
        _TRANSCODE_SEM.release()
        # 沙箱→129：转码结束回调。129 配置不够所以转码在沙箱，
        # 沙箱入方向走隧道（已超限）、出方向不受限，终态由沙箱主动推回 129。
        # 未配置 TRANSCODE_CALLBACK_URL 时（本机/129 自转码）为 no-op。
        _entry = _transcode_jobs.get(job_id)
        if _entry is not None:
            _notify_transcode_callback(job_id, _entry[1])


# ---------------------------------------------------------------------------
# 沙箱 → 129 转码回调
# 沙箱入方向走隧道（已超限），出方向不受限，所以转码结果由沙箱主动回调 129。
# 129 只负责前端 + API + 签发预签名；转码在沙箱（129 配置不够）。
# ---------------------------------------------------------------------------

# 回调 nonce 去重（防重放）：nonce -> 收到时的 monotonic
_callback_nonces: OrderedDict[str, float] = OrderedDict()
_CALLBACK_TS_WINDOW_SECONDS = 300


def _callback_signature(job_id: str, ts: str, nonce: str, body: bytes) -> str:
    """回调签名：HMAC-SHA256(CALLBACK_SECRET, job_id.ts.nonce.body)。"""
    message = b".".join([job_id.encode(), ts.encode(), nonce.encode(), body])
    return hmac.new(settings.callback_secret.encode(), message, hashlib.sha256).hexdigest()


def _prune_callback_nonces() -> None:
    cutoff = monotonic() - _CALLBACK_TS_WINDOW_SECONDS * 2
    for key, ts in list(_callback_nonces.items()):
        if ts < cutoff:
            _callback_nonces.pop(key, None)


def _notify_transcode_callback(job_id: str, state: dict, *, terminal: bool = True) -> None:
    """把任务状态推回 129（沙箱侧）。TRANSCODE_CALLBACK_URL 未配置则跳过。

    `terminal=False` 是节流后的进度回推：只带状态/进度/阶段，不带结果与错误。
    回调失败只记日志，不能拖垮转码收尾（产物已在 OBS）。
    """
    base = settings.transcode_callback_url
    if not base or not settings.callback_secret:
        return
    payload = {
        "job_id": job_id,
        "status": state.get("status"),
        "progress": state.get("progress", 0),
        "stage": state.get("stage", ""),
        "result": state.get("result") if terminal else None,
        "error": state.get("error", "") if terminal else "",
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    ts = str(int(time.time()))
    nonce = secrets.token_hex(8)
    signature = _callback_signature(job_id, ts, nonce, body)
    url = f"{base}/api/internal/jobs/{job_id}/callback"
    try:
        httpx.post(
            url,
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Bukaopu-Timestamp": ts,
                "X-Bukaopu-Nonce": nonce,
                "X-Bukaopu-Signature": signature,
            },
            timeout=10 if terminal else 5,
        )
    except Exception as exc:  # noqa: BLE001 - 回调失败不能拖垮转码收尾
        _log.info(f"[Callback] 转码回调失败 job={job_id}: {exc!r}")


# 进度回推节流：逐帧导出每秒能回调几十次，不节流会把回调通道打满，
# 也会把沙箱的转码线程拖在 HTTP 上。
_PROGRESS_PUSH_INTERVAL_SECONDS = 5.0


def _maybe_push_progress(job_id: str, state: dict) -> None:
    """把进行中的进度节流后推给 129（沙箱侧）。

    转发模式下 129 看不到本地线程与心跳，只能靠回调了解进展；本机转码时
    129 自己就有线程与心跳，回推是 no-op 之外的额外开销，所以只在配了
    TRANSCODE_CALLBACK_URL 时才推。
    """
    if not settings.transcode_callback_url or not settings.callback_secret:
        return
    now = monotonic()
    if now - float(state.get("_last_push") or 0.0) < _PROGRESS_PUSH_INTERVAL_SECONDS:
        return
    state["_last_push"] = now
    _notify_transcode_callback(job_id, state, terminal=False)


@app.post("/api/internal/jobs/{job_id}/callback")
async def transcode_callback(job_id: str, request: Request) -> JSONResponse:
    """接收沙箱转码回调（129 侧）。

    安全：CALLBACK_SECRET + HMAC-SHA256 + 300s 时间窗 + nonce 去重。
    归属：owner 以 129 提交任务时的记录为准，**不信回调里带的 owner**。
    """
    if not settings.callback_secret:
        raise HTTPException(status_code=404, detail="Not Found")
    body = await request.body()
    ts = request.headers.get("X-Bukaopu-Timestamp", "")
    nonce = request.headers.get("X-Bukaopu-Nonce", "")
    signature = request.headers.get("X-Bukaopu-Signature", "")
    try:
        ts_val = int(ts)
    except ValueError:
        raise HTTPException(status_code=400, detail="缺少或非法的时间戳。") from None
    if abs(time.time() - ts_val) > _CALLBACK_TS_WINDOW_SECONDS:
        raise HTTPException(status_code=401, detail="回调时间戳超出允许窗口。")
    if not nonce or not signature:
        raise HTTPException(status_code=400, detail="缺少 nonce 或签名。")
    expected = _callback_signature(job_id, ts, nonce, body)
    # 常量时间比较，防时序侧信道（与 security.py 的 _safe_compare 同一做法）
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise HTTPException(status_code=401, detail="回调签名校验失败。")
    _prune_callback_nonces()
    if nonce in _callback_nonces:
        return JSONResponse(content={"ok": True, "deduplicated": True})
    _callback_nonces[nonce] = monotonic()
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="回调体不是合法 JSON。") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="回调体必须是 JSON 对象。")
    entry = _transcode_jobs.get(job_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="转码任务不存在或已过期。")
    state = entry[1]
    status = str(payload.get("status") or "")
    # 终态单向推进：只允许 queued/running → succeeded/failed，不覆盖已有终态
    if state.get("status") in ("succeeded", "failed"):
        return JSONResponse(content={"ok": True, "already_terminal": True})
    if status == "running":
        # 进度回推：只更新进度与阶段，不动终态。转发模式下 129 没有本地线程，
        # 这是前端唯一的进度来源。
        progress = payload.get("progress")
        if isinstance(progress, (int, float)) and not isinstance(progress, bool):
            state["progress"] = round(min(100.0, max(0.0, float(progress))), 1)
        stage = payload.get("stage")
        if isinstance(stage, str) and stage:
            state["stage"] = stage[:60]
        state["_heartbeat"] = monotonic()
        return JSONResponse(content={"ok": True, "progress": True})
    if status not in ("succeeded", "failed"):
        return JSONResponse(content={"ok": True, "ignored": "非终态"})
    state["status"] = status
    state["progress"] = 100 if status == "succeeded" else state.get("progress", 0)
    state["stage"] = payload.get("stage") or ("完成" if status == "succeeded" else "失败")
    result = payload.get("result")
    result_id = ""
    if isinstance(result, dict):
        # 归属以 129 自己的记录为准：回调里带的 owner 一律不信。
        result = dict(result)
        result["owner"] = str(state.get("owner") or "")
        state["result"] = result
        result_id = str(result.get("result_id") or "")
        if result_id:
            _remember(transcode_results, result_id, result)
    if status == "failed":
        state["error"] = payload.get("error") or "转码失败。"
    # 转发模式下沙箱的成败只经这条回调回来，不记日志 129 侧就没有任何痕迹
    # （2026-12-12 排查实测：任务失败了却只能靠猜）。
    if status == "failed":
        _log.warning(
            f"[Callback] 终态回调 job={job_id} status=failed stage={state['stage']} error={state['error']}"
        )
    else:
        _log.info(
            f"[Callback] 终态回调 job={job_id} status=succeeded stage={state['stage']} result_id={result_id or '-'}"
        )
    # 转发任务的收尾（结算幂等指纹 + 还并发名额）在这里做，本机转码已在
    # 线程 finally 里做过，_sem_held 不存在时本函数直接返回。
    _finalize_dispatched_job(state)
    return JSONResponse(content={"ok": True})


# ---------------------------------------------------------------------------
# 129 → 沙箱 任务转发（拆分式部署）
# 129 出方向不受限、沙箱入方向走隧道：把整份已归一化的计划签名后 POST 给沙箱，
# 沙箱起本地转码线程，跑完经上面的回调通道把终态推回 129。
# 计划与任务状态留在 129（plan_id、owner、幂等指纹都在 129），沙箱只拿到
# 「用什么素材、按哪份计划跑」—— 素材字节始终在 OBS，两边都不搬。
# ---------------------------------------------------------------------------

# 转发 nonce 去重（防重放）：nonce -> 收到时的 monotonic。与回调分开存，
# 两个方向的 nonce 互不通用。
_dispatch_nonces: OrderedDict[str, float] = OrderedDict()
_DISPATCH_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
_DISPATCH_MAX_BODY_BYTES = 262_144
_DISPATCH_MAX_STEPS = 32
# 沙箱受理后迟迟不回调的兜底：转码预算 + 宽限，超了直接判失败并还名额，
# 否则记录会永远停在 running（与本机转码的"永久泄漏"是同一类问题）。
_DISPATCH_GRACE_SECONDS = 300


def _dispatch_signature(job_id: str, ts: str, nonce: str, body: bytes) -> str:
    """转发签名：与回调共用 CALLBACK_SECRET，但加 purpose 前缀做域分离。

    不加前缀的话，抓到一个合法回调签名就能改成"给沙箱派活"的请求 —— 方向相反、
    后果更大（可以拿别人的素材跑任意计划）。
    """
    message = b".".join([b"dispatch", job_id.encode(), ts.encode(), nonce.encode(), body])
    return hmac.new(settings.callback_secret.encode(), message, hashlib.sha256).hexdigest()


def _prune_dispatch_nonces() -> None:
    cutoff = monotonic() - _CALLBACK_TS_WINDOW_SECONDS * 2
    for key, seen in list(_dispatch_nonces.items()):
        if seen < cutoff:
            _dispatch_nonces.pop(key, None)


def _dispatch_to_sandbox(
    job_id: str,
    upload_id: str,
    filename: str,
    plan: dict,
    media: dict,
) -> tuple[bool, str, int]:
    """把任务签名后 POST 给沙箱（129 侧）。返回 (是否受理, 失败原因, 建议状态码)。"""
    base = settings.transcode_sandbox_url
    if not base:
        return False, "未配置转码机地址。", 502
    if not settings.callback_secret:
        return False, "未配置 CALLBACK_SECRET，无法签名转发请求。", 502
    body = json.dumps(
        {
            "job_id": job_id,
            "upload_id": upload_id,
            "filename": filename,
            "plan": plan,
            "media": media,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    ts = str(int(time.time()))
    nonce = secrets.token_hex(8)
    signature = _dispatch_signature(job_id, ts, nonce, body)
    try:
        response = httpx.post(
            f"{base}/api/internal/jobs",
            content=body,
            headers={
                "Content-Type": "application/json",
                "X-Bukaopu-Timestamp": ts,
                "X-Bukaopu-Nonce": nonce,
                "X-Bukaopu-Signature": signature,
            },
            timeout=settings.transcode_dispatch_timeout_seconds,
        )
    except Exception as exc:  # noqa: BLE001 - 网络异常一律按"未受理"处理
        _log.warning(f"[Dispatch] 转发失败 job={job_id}: {exc!r}")
        return False, "无法连接转码机，任务未开始。", 502
    if response.status_code not in (200, 202):
        _log.warning(
            f"[Dispatch] 转码机拒绝受理 job={job_id} status={response.status_code}"
        )
        if response.status_code == 429:
            return False, "转码机正在处理其他任务，请稍后重试。", 429
        return False, f"转码机拒绝受理（HTTP {response.status_code}）。", 502
    return True, "", 202


@app.post("/api/internal/jobs")
async def accept_dispatched_job(request: Request) -> JSONResponse:
    """接收 129 转发过来的转码任务（沙箱侧）。

    鉴权与回调同一套（共享密钥 + 时间窗 + nonce 去重），但签名带 purpose 前缀。
    任务参数里没有会话概念：owner 由 129 记账，沙箱不认也不需要。
    同一 job_id 重复转发（129 网络抖动重发）不重复起线程。
    """
    if not settings.callback_secret:
        raise HTTPException(status_code=404, detail="Not Found")
    body = await request.body()
    if len(body) > _DISPATCH_MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="转发体过大。")
    ts = request.headers.get("X-Bukaopu-Timestamp", "")
    nonce = request.headers.get("X-Bukaopu-Nonce", "")
    signature = request.headers.get("X-Bukaopu-Signature", "")
    try:
        ts_val = int(ts)
    except ValueError:
        raise HTTPException(status_code=400, detail="缺少或非法的时间戳。") from None
    if abs(time.time() - ts_val) > _CALLBACK_TS_WINDOW_SECONDS:
        raise HTTPException(status_code=401, detail="转发时间戳超出允许窗口。")
    if not nonce or not signature:
        raise HTTPException(status_code=400, detail="缺少 nonce 或签名。")
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="转发体不是合法 JSON。") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="转发体必须是 JSON 对象。")
    job_id = str(payload.get("job_id") or "")
    if not _DISPATCH_ID_RE.fullmatch(job_id):
        raise HTTPException(status_code=400, detail="job_id 非法。")
    expected = _dispatch_signature(job_id, ts, nonce, body)
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise HTTPException(status_code=401, detail="转发签名校验失败。")
    _prune_dispatch_nonces()
    if nonce in _dispatch_nonces:
        return JSONResponse(status_code=202, content={"job_id": job_id, "deduplicated": True})
    _dispatch_nonces[nonce] = monotonic()

    upload_id = str(payload.get("upload_id") or "")
    filename = str(payload.get("filename") or "")
    plan = payload.get("plan")
    media = payload.get("media")
    if not _DISPATCH_ID_RE.fullmatch(upload_id):
        raise HTTPException(status_code=400, detail="upload_id 非法。")
    if (
        not filename
        or len(filename) > 255
        or "/" in filename
        or "\\" in filename
        or filename in {".", ".."}
    ):
        raise HTTPException(status_code=400, detail="filename 非法。")
    if not isinstance(plan, dict) or not isinstance(plan.get("pipeline"), list):
        raise HTTPException(status_code=400, detail="plan 非法。")
    if not isinstance(media, dict):
        raise HTTPException(status_code=400, detail="media 非法。")
    pipeline = plan["pipeline"]
    if not pipeline or len(pipeline) > _DISPATCH_MAX_STEPS:
        raise HTTPException(status_code=400, detail="plan 步骤数非法。")
    # 纵深防御：沙箱不再跑 normalize_plan（129 已归一化，重跑会改掉已告知用户的
    # 计划），但工具名必须落在白名单里 —— 密钥万一泄露，也不能让沙箱跑未知工具。
    from .planner import LOCAL_TOOLS
    for item in pipeline:
        if not isinstance(item, dict) or item.get("tool") not in LOCAL_TOOLS:
            raise HTTPException(status_code=400, detail="plan 含未授权的工具。")

    plan = dict(plan)
    media = dict(media)
    media["upload_id"] = upload_id
    fingerprint = plan_fingerprint(upload_id, plan)

    with _idem_lock:
        _sweep_transcode_jobs()
        _prune_transcode_jobs()
        existing = _transcode_jobs.get(job_id)
        if existing is not None:
            return JSONResponse(
                status_code=202,
                content={
                    "job_id": job_id,
                    "status": existing[1].get("status", "queued"),
                    "deduplicated": True,
                },
            )
        _transcode_jobs[job_id] = (
            monotonic(),
            {
                "status": "queued",
                "upload_id": upload_id,
                "owner": "",
                "poll_interval_ms": _transcode_poll_interval_ms(),
                "progress": 0,
                "stage": "排队中",
            },
        )
        _transcode_inflight[fingerprint] = job_id

    if not _TRANSCODE_SEM.acquire(blocking=False):
        with _idem_lock:
            _transcode_jobs.pop(job_id, None)
            if _transcode_inflight.get(fingerprint) == job_id:
                _transcode_inflight.pop(fingerprint, None)
        raise HTTPException(status_code=429, detail="转码机并发已满，请稍后重试。")

    threading.Thread(
        target=_run_transcode_job,
        args=(job_id, upload_id, filename, plan, media, fingerprint),
        daemon=True,
    ).start()
    return JSONResponse(status_code=202, content={"job_id": job_id, "status": "queued"})


@app.post("/api/estimate")
async def estimate_transcode(payload: dict, request: Request) -> JSONResponse:
    """预估重量级任务（逐帧导出等）耗时，供前端弹出画质选择框。"""
    _require_access(request)
    plan = payload.get("plan") or {}
    media = dict(payload.get("media") or {})
    if not isinstance(plan, dict) or not isinstance(media, dict):
        raise HTTPException(status_code=400, detail="plan 与 media 必须是 JSON 对象。")
    # 与 /api/transcode 一致：带 upload_id 时以服务端探测记录为准，
    # 客户端伪造的 width/duration 不会再扭曲预估耗时。
    _est_id = payload.get("upload_id")
    if _est_id:
        _est_record = _recall(upload_records, str(_est_id))
        if _est_record:
            for _k in ("duration_seconds", "width", "height", "size_mb", "fps"):
                if _est_record.get(_k):
                    media[_k] = _est_record[_k]
    from .transcode_service import estimate_plan_time
    # 红队 R-09：旧实现直接 float("abc") / int(inf*fps) 抛未捕获异常 → 500。
    try:
        return JSONResponse(content=estimate_plan_time(plan, media))
    except (TypeError, ValueError, OverflowError, ZeroDivisionError) as _e:
        raise HTTPException(status_code=400, detail="media 参数格式不正确。") from _e


@app.post("/api/transcode/preflight")
async def transcode_preflight(payload: dict, request: Request) -> JSONResponse:
    """执行前预检：返回必须让用户确认的警告（目前是透明图转 JPG）。"""
    _require_access(request)
    upload_id = str(payload.get("upload_id") or "")
    plan_id = str(payload.get("plan_id") or "")
    if not upload_id or not plan_id:
        raise HTTPException(status_code=400, detail="缺少 upload_id 或 plan_id。")
    record = _authorize_upload(request, upload_id)
    if not record:
        raise HTTPException(status_code=404, detail="上传记录不存在或已过期。")
    stored_plan = _recall(local_plans, plan_id)
    if stored_plan is None:
        raise HTTPException(status_code=404, detail="计划不存在或已过期，请重新生成。")
    plan_ctx = _recall(local_plan_context, plan_id) or {}
    _authorize_subject(request, plan_ctx.get("owner"), what="执行计划")
    _plan_upload = getattr(getattr(stored_plan, "media", None), "upload_id", None)
    if _plan_upload and str(_plan_upload) != upload_id:
        raise HTTPException(status_code=400, detail="计划与素材不匹配，请重新生成计划。")
    warnings = _alpha_to_jpeg_warning(record, stored_plan.plan.model_dump())
    return JSONResponse(content={
        "requires_confirmation": bool(warnings),
        "warnings": warnings,
        "suggested_format": _lossless_target(record) if warnings else "",
    })


@app.post("/api/transcode")
async def start_transcode(payload: dict, request: Request) -> Response:
    """提交异步转码任务：立即返回 job_id，前端轮询状态，避免长请求超过隧道超时。"""
    _require_access(request)
    subject = _request_subject(request)

    upload_id = payload.get("upload_id")
    if not upload_id:
        raise HTTPException(status_code=400, detail="缺少 upload_id。")
    record = _authorize_upload(request, upload_id)
    if not record:
        raise HTTPException(
            status_code=404, detail="上传记录不存在或已过期，请重新上传视频。"
        )

    _authorize_subject(request, record.get("owner"), what="素材")
    filename = payload.get("filename") or record.get("filename") or "upload.mp4"
    media = dict(payload.get("media") or {})
    # 红队 R-18/R-21：上传记录里的尺寸/时长来自服务端 ffprobe，是权威值。
    # 旧实现只在客户端没传时补齐，客户端传 width=1 即可绕过帧预算。
    for key in ("duration_seconds", "width", "height", "size_mb"):
        if record.get(key):
            media[key] = record.get(key)

    # 计划阶段的 media 可能来自示例素材（kind=sample、无 upload_id），规则引擎据此
    # 写入"未上传源视频"提示。执行阶段素材已鉴权入库：把权威字段覆盖回 media 再
    # 归一化，避免 fallback 重算时又把过期提示生成出来。
    media["kind"] = record.get("kind") or "upload"
    media["upload_id"] = upload_id

    # 红队 R-01/R-02：只接受服务端签发并保存的 plan_id。
    # 客户端不再能直接塞一份任意 plan（少步骤/多步骤/伪造意图都从这里断掉）。
    plan_id = str(payload.get("plan_id") or "").strip()
    if not plan_id:
        raise HTTPException(status_code=400, detail="缺少 plan_id，请先在页面生成计划。")
    stored_plan = _recall(local_plans, plan_id)
    if stored_plan is None:
        raise HTTPException(status_code=404, detail="计划不存在或已过期，请重新生成。")
    plan_ctx = _recall(local_plan_context, plan_id) or {}
    _authorize_subject(request, plan_ctx.get("owner"), what="执行计划")
    # 计划与素材绑定：不能拿 A 视频的计划去跑 B 视频
    _plan_upload = getattr(getattr(stored_plan, "media", None), "upload_id", None)
    if _plan_upload and str(_plan_upload) != str(upload_id):
        raise HTTPException(status_code=400, detail="计划与素材不匹配，请重新生成计划。")
    raw_plan = stored_plan.plan.model_dump()
    # R-03：复校验用生成计划时的原始 prompt，而不是客户端这次提交的内容
    prompt = str(plan_ctx.get("prompt") or "")
    if not raw_plan.get("pipeline"):
        raise HTTPException(status_code=400, detail="计划为空，请重新生成。")

    # 画质档位：前端预估弹窗所选的单个受控枚举参数（high/balanced/fast），
    # 并入逐帧步骤后再走 normalize_plan，JXL effort 才会真正生效。
    _fq = str(payload.get("frames_quality") or "").strip().lower()
    if _fq:
        _apply_frames_quality(raw_plan, _fq)

    # H-1 安全修复：/api/transcode 也必须过 normalize_plan 白名单校验
    # 防止客户端直连绕过工具白名单、数值上限和枚举校验
    try:
        from .planner import normalize_plan
        from .models import MediaInfo
        media_obj = MediaInfo(**{k: v for k, v in media.items()
                                 if k in ("duration_seconds", "width", "height", "size_mb",
                                          "filename", "upload_id", "codec")})
        normalized = normalize_plan(raw_plan, prompt, media_obj, mode="local")
        plan = normalized.model_dump()
    except Exception as _e:
        raise HTTPException(status_code=400, detail=f"计划参数校验失败：{_e}") from _e

    # 透明图转 JPG：二选一 —— 自动改用无损格式，或显式确认合成白底。
    _pre_warnings = _alpha_to_jpeg_warning(record, plan)
    if _pre_warnings:
        if payload.get("prefer_lossless") is True:
            _lossless = _lossless_target(record)
            _override_image_format(plan, _lossless)
            plan["warnings"] = list(plan.get("warnings") or []) + [
                f"已自动改用 {_lossless.upper()} 输出，保留透明背景 (原目标 JPG 不支持 alpha)。"
            ]
            _pre_warnings = []
        elif payload.get("confirm_warnings") is not True:
            return JSONResponse(
                status_code=409,
                content={
                    "detail": "该操作会丢失透明背景，请确认后重试。",
                    "requires_confirmation": True,
                    "warnings": _pre_warnings,
                    "suggested_format": _lossless_target(record),
                },
            )

    # 红队 R-14：水印素材的 image_upload_id 不在顶层 upload_id 的鉴权范围内，
    # 必须逐个做归属校验，否则可把他人上传的图片下载并叠进自己的成品。
    for _step in plan.get("pipeline") or []:
        if not isinstance(_step, dict) or not str(_step.get("tool", "")).endswith(".watermark"):
            continue
        _img_id = (_step.get("params") or {}).get("image_upload_id")
        if not _img_id:
            continue
        _img_record = _authorize_upload(request, str(_img_id), what="图片水印素材")
        if _img_record and not _img_record.get("is_image"):
            raise HTTPException(status_code=400, detail="图片水印素材必须是图片文件。")

    # 存储桶配额闸（桶容量 20 GB / 拦截阈值 10 GB）：超阈值直接 507，不排队白跑
    quota_err = obs_quota_error(int(float(record.get("size_mb") or 0) * 1024 * 1024))
    if quota_err:
        raise HTTPException(status_code=507, detail=quota_err)

    fingerprint = _idempotency_fingerprint(request, upload_id, plan)
    replay: dict | None = None
    job_id = ""
    with _idem_lock:
        # CODE-02：登记新任务前顺手清掉过期记录。放在锁内，与登记/删除互斥，
        # 避免 sweep 与后台线程的写入竞争。sweep 自身会跳过存活任务。
        _sweep_transcode_jobs()
        # 硬上限兜底：_transcode_jobs 不走 _remember 的 LRU，需要自己防膨胀。
        _prune_transcode_jobs()
        existing_job = _transcode_inflight.get(fingerprint)
        if existing_job is not None:
            entry = _transcode_jobs.get(existing_job)
            if entry is None:
                _transcode_inflight.pop(fingerprint, None)
            else:
                # 同一请求正在执行：直接返回已有 job_id，不重复跑 FFmpeg
                replay = {
                    "job_id": existing_job,
                    "status": entry[1].get("status", "queued"),
                    "poll_interval_ms": entry[1].get(
                        "poll_interval_ms", _transcode_poll_interval_ms()
                    ),
                    "deduplicated": True,
                }
        if replay is None:
            cached_id = _transcode_done.get(fingerprint)
            if cached_id is not None:
                cached = _recall(transcode_results, cached_id)
                if cached is None:
                    _transcode_done.pop(fingerprint, None)
                else:
                    # 已完成过：登记一个立即成功的任务，轮询与直读结果都可用
                    job_id = uuid.uuid4().hex[:16]
                    _transcode_jobs[job_id] = (
                        monotonic(),
                        {
                            "status": "succeeded",
                            "upload_id": upload_id,
                            "owner": subject,
                            "poll_interval_ms": _transcode_poll_interval_ms(),
                            "progress": 100,
                            "stage": "完成 (复用已有结果)",
                            "result": cached,
                        },
                    )
                    replay = {
                        "job_id": job_id,
                        "status": "succeeded",
                        "poll_interval_ms": _transcode_poll_interval_ms(),
                        "expires_in": settings.store_ttl_seconds,
                        "deduplicated": True,
                        "result": cached,
                    }
        if replay is None:
            job_id = uuid.uuid4().hex[:16]
            job_state: dict = {
                "status": "queued",
                "upload_id": upload_id,
                "owner": subject,
                "poll_interval_ms": _transcode_poll_interval_ms(),
                "progress": 0,
                "stage": "排队中",
            }
            if settings.transcode_sandbox_url:
                # 转发任务的标记必须在派发之前写好：沙箱可能秒回终态回调，
                # 那时再补标记就晚了（收尾会漏掉还名额与结算指纹）。
                job_state.update(
                    {
                        "_dispatched": True,
                        "_fingerprint": fingerprint,
                        "_sem_held": False,
                        "_dispatch_deadline": (
                            monotonic()
                            + float(settings.transcode_max_seconds)
                            + _DISPATCH_GRACE_SECONDS
                        ),
                    }
                )
            _transcode_jobs[job_id] = (monotonic(), job_state)
            _transcode_inflight[fingerprint] = job_id

    if replay is not None:
        status_code = 202 if replay["status"] in ("queued", "running") else 200
        return JSONResponse(status_code=status_code, content=replay)

    # SEC-03 并发闸：起线程前先占名额。取不到就回滚刚登记的任务 —— 否则前端会一直
    # 轮询一个永远不会动的 queued，比直接 429 更难排查。
    if not _TRANSCODE_SEM.acquire(blocking=False):
        with _idem_lock:
            _transcode_jobs.pop(job_id, None)
            if _transcode_inflight.get(fingerprint) == job_id:
                _transcode_inflight.pop(fingerprint, None)
        raise HTTPException(
            status_code=429,
            detail=(
                "服务器正在处理其他转码任务"
                f" (并发上限 {settings.transcode_concurrency})，请稍后重试。"
            ),
            headers={"Retry-After": "20"},
        )

    if settings.transcode_sandbox_url:
        entry = _transcode_jobs.get(job_id)
        if entry is not None:
            entry[1]["_sem_held"] = True
            entry[1]["status"] = "running"
            entry[1]["progress"] = 1
            entry[1]["stage"] = "已转发到转码机"
            entry[1]["_heartbeat"] = monotonic()
        # 转发是同步 HTTP，放线程池里跑，别把事件循环堵住 15 秒。
        accepted, reason, status_code = await run_in_threadpool(
            _dispatch_to_sandbox, job_id, upload_id, filename, plan, media
        )
        if accepted:
            return JSONResponse(
                status_code=202,
                content={
                    "job_id": job_id,
                    "status": "running",
                    "poll_interval_ms": _transcode_poll_interval_ms(),
                    "expires_in": settings.store_ttl_seconds,
                },
            )
        # 受理失败要回滚：删任务、结算指纹、还名额，否则同一份计划再也提交不上去。
        # 但沙箱可能"已受理、只是 202 没赶回来"（转发超时）——那种情况下回调已经把
        # 任务推到终态，这时回滚等于把已完成的结果抹掉，必须按已受理处理。
        final_state: dict | None = None
        sem_held = False
        with _idem_lock:
            current = _transcode_jobs.get(job_id)
            if current is not None and current[1].get("status") in ("succeeded", "failed"):
                final_state = current[1]
            else:
                removed = _transcode_jobs.pop(job_id, None)
                sem_held = bool(removed and removed[1].pop("_sem_held", False))
                if _transcode_inflight.get(fingerprint) == job_id:
                    _transcode_inflight.pop(fingerprint, None)
        if final_state is not None:
            return JSONResponse(
                status_code=202,
                content={
                    "job_id": job_id,
                    "status": final_state.get("status"),
                    "poll_interval_ms": final_state.get(
                        "poll_interval_ms", _transcode_poll_interval_ms()
                    ),
                    "expires_in": settings.store_ttl_seconds,
                },
            )
        if sem_held:
            _settle_fingerprint(fingerprint)
            _TRANSCODE_SEM.release()
        raise HTTPException(
            status_code=status_code,
            detail=reason,
            headers={"Retry-After": "20"} if status_code == 429 else None,
        )

    threading.Thread(
        target=_run_transcode_job,
        args=(job_id, upload_id, filename, plan, media, fingerprint),
        daemon=True,
    ).start()
    return JSONResponse(
        status_code=202,
        content={
            "job_id": job_id,
            "status": "queued",
            "poll_interval_ms": _transcode_poll_interval_ms(),
            "expires_in": settings.store_ttl_seconds,
        },
    )


@app.get("/api/transcode/{job_id}/status")
async def transcode_job_status(job_id: str, request: Request) -> JSONResponse:
    _require_access(request)
    entry = _transcode_jobs.get(job_id)
    if entry is None:
        raise HTTPException(status_code=404, detail="转码任务不存在或已过期。")
    created, state = entry
    _authorize_subject(request, state.get("owner"), what="转码任务")
    # ⚠️ 不能只看登记时间：store_ttl_seconds(3600s) < transcode_max_seconds(7200s)，
    # 长任务跑到一半被这里 pop 掉，前端轮询直接 404，转码跑完也没人接收结果。
    # 与 _sweep_transcode_jobs 同一类 bug，统一走 _job_is_alive 判定。
    if monotonic() - created > settings.store_ttl_seconds and not _job_is_alive(entry):
        _transcode_jobs.pop(job_id, None)
        raise HTTPException(status_code=404, detail="转码任务不存在或已过期。")
    content: dict = {
        "job_id": job_id,
        "status": state["status"],
        "progress": state.get("progress", 0),
        "stage": state.get("stage", ""),
        "poll_interval_ms": state.get("poll_interval_ms", _transcode_poll_interval_ms()),
    }
    if state["status"] == "succeeded":
        content["result"] = _attach_download_tickets(state.get("result") or {})
    elif state["status"] == "failed":
        content["error"] = state.get("error", "转码失败。")
        if state.get("result"):
            content["result"] = _attach_download_tickets(state["result"])
    return JSONResponse(content=content)


@app.get("/api/results/{result_id}/download")
async def download_result(result_id: str, request: Request) -> Response:
    """获取转码结果的 OBS 下载链接。"""
    _require_access(request)
    result = _recall(transcode_results, result_id)
    if not result:
        raise HTTPException(status_code=404, detail="结果不存在或已过期。")
    _authorize_subject(request, result.get("owner"), what="转码结果")
    url = result.get("download_url", "")
    if not url:
        raise HTTPException(status_code=404, detail="下载链接缺失。")
    main_key = result.get("obs_output_key") or ""
    return JSONResponse(
        content={
            "download_url": url,
            "filename": result.get("output_filename", ""),
            "file_url": _ticket_url(main_key, result.get("output_filename") or "output") if main_key else "",
        }
    )


# ---------------------------------------------------------------------------
# 原有 /api/jobs 端点保留
# ---------------------------------------------------------------------------

@app.post("/api/jobs", response_model=JobResponse)
async def create_job(payload: PlanRequest, request: Request) -> JobResponse:
    _require_access(request)
    media = uploads.default_media()

    plan: AgentPlan | None = None
    planner_reason: str | None = None
    if settings.llm_configured:
        plan, planner_reason = await request_llm_plan(payload.prompt, media)
    else:
        planner_reason = "未配置 LLM_API_KEY；已使用本地规则引擎生成计划。"

    planner_mode = "llm" if plan is not None else "fallback"
    if plan is None:
        plan = build_fallback_plan(payload.prompt, media)

    job_id = uuid.uuid4().hex
    execution = build_execution(plan, media, settings)
    response = JobResponse(
        job_id=job_id,
        status="succeeded",
        team_name=settings.team_name,
        created_at=datetime.now(UTC).isoformat(),
        planner=PlannerInfo(
            mode=planner_mode,
            model=settings.llm_model if planner_mode == "llm" else "bukaopu-rules-v1",
            label=planner_label(planner_mode, settings.llm_provider),
            reason=planner_reason,
        ),
        plan=plan,
        execution=execution,
        media=media,
        plan_download_url=_download_url(f"/api/jobs/{job_id}/plan"),
    )
    _remember(jobs, job_id, response)
    return response


@app.get("/api/jobs/{job_id}", response_model=JobResponse)
async def get_job(job_id: str, request: Request) -> JobResponse:
    _require_access(request)
    job = _recall(jobs, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在。")
    return job


@app.get("/api/jobs/{job_id}/plan")
async def download_plan(job_id: str, request: Request) -> Response:
    _require_download(request)
    job = _recall(jobs, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在。")
    content = _plan_file_content(job)
    return Response(
        content=content,
        media_type="application/json; charset=utf-8",
        headers=_plan_json_headers(getattr(getattr(job, "plan", None), "title", ""), job_id),
    )


@app.get("/api")
async def api_index() -> JSONResponse:
    return JSONResponse(
        {
            "app": settings.app_name,
            "team": settings.team_name,
            "endpoints": [
                "/api/health",
                "/api/uploads",
                "/api/plans",
                "/api/transcode",
                "/api/media/sample",
            ],
        }
    )


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/robots.txt", include_in_schema=False)
async def robots_txt() -> FileResponse:
    return FileResponse(STATIC_DIR / "robots.txt", media_type="text/plain")


# 法务页白名单：只暴露这几份协议，避免 /{page}.html 变成任意文件读取入口。
# 之前只给 privacy/terms/fonts 注册了路由，minors/licenses 全站链接点过去是 404。
_LEGAL_PAGES = {"privacy.html", "terms.html", "minors.html", "fonts.html", "licenses.html"}


@app.get("/{page}.html", include_in_schema=False)
async def legal_page(page: str) -> FileResponse:
    name = f"{page}.html"
    if name not in _LEGAL_PAGES:
        raise HTTPException(status_code=404, detail="Not Found")
    # no-cache：协议文案更新后浏览器必须回源校验，避免继续看旧版本
    return FileResponse(
        STATIC_DIR / name, media_type="text/html",
        headers={"Cache-Control": "no-cache"},
    )


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")
