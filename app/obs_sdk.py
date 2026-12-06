"""OBS 预签名封装：浏览器直传 / 直链下载（本模块不承载媒体字节）。

设计见 `docs/OBS_DIRECT_UPLOAD_PLAN.md`。

为什么新增这个模块而不是继续用 `obsutil sign`：
- `obsutil sign` 只能签基础下载 URL，不支持多段上传的 `partNumber`/`uploadId` 参数，
  也不支持 `response-content-disposition`（跨域 `<a download>` 会被浏览器忽略，
  必须靠它让浏览器强制落盘）。
- 因此**业务签名**改走官方 SDK（esdk-obs-python）；`obsutil` 仍负责删除对象、
  桶用量统计等管理操作，两者并存。

凭证来源与 `obs.refresh_obs_credentials` 完全一致（沙箱注入的 STS 优先），
避免"obsutil 用的是新 STS、SDK 用的是过期旧值"这类漂移。

降级约定：未安装 SDK 或未配置凭证时，签名函数返回空串 / None / False，
由调用方回退到旧链路（同源票据、服务端中转），不要在本地/测试环境直接炸。
"""
from __future__ import annotations

from typing import Any
from urllib.parse import quote

import certifi

from .config import settings
from .logging_utils import get_logger
from .obs import current_credentials

_log = get_logger(__name__)

try:
    from obs import CompleteMultipartUploadRequest, CompletePart, ObsClient

    _SDK_IMPORT_ERROR: ImportError | None = None
except ImportError as exc:  # 本地最小环境允许无 SDK：回退 obsutil，不阻断启动
    CompleteMultipartUploadRequest = CompletePart = ObsClient = None  # type: ignore[assignment]
    _SDK_IMPORT_ERROR = exc

# 上传预签名默认 15 分钟：够覆盖一次分段上传的申请窗口，又不至于长期暴露。
# 下载沿用 settings.signed_url_ttl_seconds（默认 3600s，与协议承诺的 1 小时一致）。
UPLOAD_SIGN_TTL_SECONDS = 900


if _SDK_IMPORT_ERROR is None:

    class _VerifiedObsClient(ObsClient):  # type: ignore[misc]
        """强制开启证书链 + 主机名校验的 ObsClient。

        SDK 的 `_init_ssl_context` 在创建 SSL context 时把 `check_hostname` 硬编码为
        False（obs/client.py:408），仅传 `ssl_verify` 只能验证书链、不能防主机名伪造。
        这里在 context 创建后补开主机名校验；证书链由 ssl_verify=certifi.where() 保证。
        """

        def _init_ssl_context(self, custom_ciphers):  # noqa: D102 - 覆盖父类
            super()._init_ssl_context(custom_ciphers)
            ctx = getattr(self, "context", None)
            if ctx is not None and hasattr(ctx, "check_hostname"):
                ctx.check_hostname = True

else:
    _VerifiedObsClient = None  # type: ignore[assignment]


def sdk_ready() -> bool:
    """SDK 与凭证是否都就绪。不就绪时调用方应回退旧链路。"""
    if _SDK_IMPORT_ERROR is not None:
        return False
    ak, sk, _token = current_credentials()
    return bool(ak and sk)


def _client(signature: str | None = None) -> Any:
    """构造 OBS 客户端。每次新建：SDK 的 createSignedUrl 是纯本地签名，开销可忽略；
    且沙箱 STS 会轮换，缓存客户端会拿着过期 token 签名。

    安全（审计高危项）：SDK 默认 `ssl_verify=False`，且 `_init_ssl_context` 把
    `check_hostname` 硬编码为 False（obs/client.py:408）——只传 CA 还不够，
    必须同时覆盖该方法补上主机名校验，否则 HTTPS 形同虚设（可被中间人伪造 OBS 响应）。
    """
    ak, sk, token = current_credentials()
    if not ak or not sk:
        raise RuntimeError("OBS 凭证未配置")
    server = settings.obs_endpoint
    if not server.startswith("http"):
        server = f"https://{server}"
    kwargs: dict[str, Any] = dict(
        access_key_id=ak,
        secret_access_key=sk,
        security_token=token or None,
        server=server,
        timeout=30,
        # 用受信任 CA bundle 开启证书链校验（certifi 随 requests 一并安装）
        ssl_verify=certifi.where(),
    )
    if signature:
        kwargs["signature"] = signature
    return _VerifiedObsClient(**kwargs)


def _signed_url(res: Any) -> str:
    """createSignedUrl 的返回值兼容 dict 与对象两种访问方式。"""
    if res is None:
        return ""
    if isinstance(res, dict):
        return str(res.get("signedUrl") or "")
    return str(getattr(res, "signedUrl", "") or "")


def sign_download_url(
    object_key: str, filename: str, *, bucket: str | None = None, expires: int | None = None
) -> str:
    """签出带 `Content-Disposition: attachment` 的 GET 直链，浏览器点击即落盘。

    关键：`response-content-disposition` 必须放进 queryParams **参与签名**，
    事后拼到 URL 上会导致签名不匹配。filename 用 RFC 5987 编码，兼容中文产物名。
    """
    if not sdk_ready():
        return ""
    bucket = bucket or settings.obs_bucket_done
    ttl = int(expires or settings.signed_url_ttl_seconds)
    disposition = f"attachment; filename*=UTF-8''{quote(filename or 'download', safe='')}"
    res = _client().createSignedUrl(
        method="GET",
        bucketName=bucket,
        objectKey=object_key,
        expires=ttl,
        queryParams={"response-content-disposition": disposition},
    )
    return _signed_url(res)


def sign_put_url(
    object_key: str, *, bucket: str | None = None, content_type: str = "", expires: int | None = None
) -> str:
    """单文件整传的 PUT 直传地址（小图/水印素材等不需要多段的场景）。

    content_type 一旦参与签名，前端 PUT 时必须带同一个 Content-Type，
    否则 OBS 报签名不匹配（官方文档明确的坑）。默认不参与签名，由前端自行决定。
    """
    if not sdk_ready():
        return ""
    bucket = bucket or settings.obs_bucket_upload
    headers = {"Content-Type": content_type} if content_type else None
    res = _client().createSignedUrl(
        method="PUT",
        bucketName=bucket,
        objectKey=object_key,
        expires=int(expires or UPLOAD_SIGN_TTL_SECONDS),
        headers=headers,
    )
    return _signed_url(res)


def sign_upload_part_url(
    object_key: str,
    upload_id: str,
    part_number: int,
    *,
    bucket: str | None = None,
    expires: int | None = None,
) -> str:
    """签出多段上传中**某一段**的 PUT 直传地址。

    partNumber 从 1 开始；uploadId 由 initiate_multipart() 签发。
    """
    if not sdk_ready():
        return ""
    bucket = bucket or settings.obs_bucket_upload
    res = _client("v4").createSignedUrl(
        method="PUT",
        bucketName=bucket,
        objectKey=object_key,
        expires=int(expires or UPLOAD_SIGN_TTL_SECONDS),
        queryParams={"partNumber": int(part_number), "uploadId": str(upload_id)},
    )
    return _signed_url(res)


def initiate_multipart(
    object_key: str, *, bucket: str | None = None, content_type: str = ""
) -> str:
    """创建多段上传任务，返回 uploadId；失败返回空串（调用方回退旧链路）。"""
    if not sdk_ready():
        return ""
    bucket = bucket or settings.obs_bucket_upload
    try:
        res = _client().initiateMultipartUpload(
            bucket, object_key, contentType=content_type or "application/octet-stream"
        )
        body = getattr(res, "body", None)
        upload_id = getattr(body, "uploadId", "") if body is not None else ""
        return str(upload_id or "")
    except Exception as exc:  # noqa: BLE001 - SDK 异常种类多，统一降级
        _log.info(f"[OBS] initiate multipart failed: {exc!r}")
        return ""


def complete_multipart(
    object_key: str, upload_id: str, parts: list[dict[str, Any]], *, bucket: str | None = None
) -> bool:
    """按 `[{partNumber, etag}]` 完成多段合并。parts 顺序即段顺序。"""
    if not sdk_ready() or not parts:
        return False
    bucket = bucket or settings.obs_bucket_upload
    try:
        request = CompleteMultipartUploadRequest(
            parts=[
                CompletePart(partNum=int(p["partNumber"]), etag=str(p["etag"]))
                for p in parts
            ]
        )
        res = _client().completeMultipartUpload(bucket, object_key, str(upload_id), request)
        status = getattr(res, "status", 0)
        return bool(status and status < 300)
    except Exception as exc:  # noqa: BLE001
        _log.info(f"[OBS] complete multipart failed: {exc!r}")
        return False


def head_object(object_key: str, *, bucket: str | None = None) -> dict[str, Any] | None:
    """HEAD 校验对象：返回 `{"size": int, "etag": str}`；不存在/失败返回 None。

    用于 complete 阶段核验"浏览器声称传完了"是否属实：对象必须存在且大小与声明一致。

    安全（审计中危项）：只接受 2xx 响应；size 缺失或非法一律返回 None（核验失败）。
    旧实现把"读不到 contentLength"当成 `size=None` 返回，调用方又因 `actual is None`
    跳过大小比较 —— 等于核验失败时反而放行。这里直接判失败。
    """
    if not sdk_ready():
        return None
    bucket = bucket or settings.obs_bucket_upload
    try:
        res = _client().getObjectMetadata(bucket, object_key)
        # 非 2xx（403/404 等）一律视为失败
        status = getattr(res, "status", 0)
        if not status or status >= 300:
            return None
        size = getattr(res, "contentLength", None)
        if size is None:
            body = getattr(res, "body", None)
            size = getattr(body, "contentLength", None) if body is not None else None
        if size is None:
            return None
        return {
            "size": int(size),
            "etag": str(getattr(res, "etag", "") or ""),
        }
    except Exception as exc:  # noqa: BLE001
        _log.info(f"[OBS] head object failed: {exc!r}")
        return None


def list_parts(object_key: str, upload_id: str, *, bucket: str | None = None) -> list[dict[str, Any]] | None:
    """列出多段上传已收到的分段，用于 complete 前核验**实际**上传的字节数。

    预签名 URL 只绑定对象键/段号/uploadId/有效期，并不限制浏览器实际 PUT 多少字节
    （V4 用 UNSIGNED-PAYLOAD）。所以必须在 complete 前用 ListParts 核对总大小，
    不能只看段数。失败返回 None。
    """
    if not sdk_ready():
        return None
    bucket = bucket or settings.obs_bucket_upload
    try:
        res = _client().listParts(bucket, object_key, str(upload_id))
        body = getattr(res, "body", None)
        parts = getattr(body, "parts", None) if body is not None else None
        out: list[dict[str, Any]] = []
        for p in parts or []:
            out.append({
                "partNumber": int(getattr(p, "partNumber", 0) or 0),
                "size": int(getattr(p, "size", 0) or 0),
                "etag": str(getattr(p, "etag", "") or ""),
            })
        return out
    except Exception as exc:  # noqa: BLE001
        _log.info(f"[OBS] list parts failed: {exc!r}")
        return None


def abort_multipart(object_key: str, upload_id: str, *, bucket: str | None = None) -> bool:
    """终止未完成的多段上传，回收已上传分段（失败/过期/放弃时清理，防 OBS 滞留）。"""
    if not sdk_ready():
        return False
    bucket = bucket or settings.obs_bucket_upload
    try:
        res = _client().abortMultipartUpload(bucket, object_key, str(upload_id))
        status = getattr(res, "status", 0)
        return bool(status and status < 300)
    except Exception as exc:  # noqa: BLE001
        _log.info(f"[OBS] abort multipart failed: {exc!r}")
        return False

