"""OBS 操作封装：用 obsutil CLI 做上传、下载、签名 URL、删除，并支持短时签名过期后自动删除。

双桶架构：
- 上传桶 obs_bucket_upload：存放原始上传 input/{upload_id}/...
- 成品桶 obs_bucket_done  ：仅存放转码成功后的产物 output/...

每个通过 sign_url_autodelete() 签发的短时 URL，在过期后（若开启 auto_delete_after_expiry）
会立即把对应 OBS 对象删除，避免视频长期滞留。
"""
from __future__ import annotations

import hashlib
import heapq
import os
import subprocess
import threading
import time
from pathlib import Path

from .config import settings


def _obsutil(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    """执行 obsutil 命令。"""
    cmd = ["obsutil", *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def obs_key(upload_id: str, filename: str, prefix: str = "input") -> str:
    """生成 OBS 对象 key：{prefix}/{upload_id}/{filename}"""
    safe_name = Path(filename).name
    return f"{prefix}/{upload_id}/{safe_name}"


def _resolve_bucket(bucket: str | None, default: str) -> str:
    return bucket or default


def upload_to_obs(local_path: Path, obs_object_key: str, bucket: str | None = None) -> bool:
    """上传本地文件到指定 OBS 桶（默认上传桶），凭证失效时自动刷新重试一次。"""
    bucket = _resolve_bucket(bucket, settings.obs_bucket_upload)
    obs_uri = f"obs://{bucket}/{obs_object_key}"
    print(f"[OBS] uploading {local_path} ({local_path.stat().st_size} bytes) -> {obs_uri}")
    refresh_obs_credentials()
    for attempt in (1, 2):
        if attempt == 2:
            print("[OBS] retry with refreshed credentials")
            refresh_obs_credentials(force=True)
        result = _obsutil("cp", str(local_path), obs_uri, "-f", "-r", timeout=300)
        if result.returncode == 0:
            print(f"[OBS] upload OK: {obs_uri}")
            return True
        err = (result.stderr or "") + (result.stdout or "")
        print(f"[OBS] upload FAILED attempt={attempt}: rc={result.returncode} {err[:300]}")
        if attempt == 1 and not any(
            key in err
            for key in (
                "InvalidAccessKeyId",
                "AccessDenied",
                "403",
                "ExpiredToken",
                "SecurityToken",
            )
        ):
            return False
    return False


def download_from_obs(obs_object_key: str, local_dir: Path, bucket: str | None = None) -> Path | None:
    """从指定 OBS 桶（默认上传桶）下载文件到本地目录，返回本地路径。"""
    bucket = _resolve_bucket(bucket, settings.obs_bucket_upload)
    obs_uri = f"obs://{bucket}/{obs_object_key}"
    local_dir.mkdir(parents=True, exist_ok=True)
    result = _obsutil("cp", obs_uri, str(local_dir) + "/", "-f", "-r", timeout=300)
    if result.returncode != 0:
        print(f"[OBS] download failed: {result.stderr[:200]}")
        return None
    filename = Path(obs_object_key).name
    local_file = local_dir / filename
    if local_file.exists():
        return local_file
    files = sorted(local_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def sign_url(obs_object_key: str, expire_seconds: int = 600, bucket: str | None = None) -> str:
    """生成 OBS 临时下载链接（obsutil sign，服务端预签名）。"""
    bucket = _resolve_bucket(bucket, settings.obs_bucket_done)
    obs_uri = f"obs://{bucket}/{obs_object_key}"
    result = _obsutil("sign", obs_uri, "-e", str(expire_seconds), timeout=30)
    if result.returncode != 0:
        print(f"[OBS] sign failed: {result.stderr[:200]}")
        return ""
    output = result.stdout.strip()
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("http"):
            return line
    return output


def delete_from_obs(obs_object_key: str, bucket: str | None = None) -> bool:
    """删除指定 OBS 桶中的对象。"""
    bucket = _resolve_bucket(bucket, settings.obs_bucket_done)
    obs_uri = f"obs://{bucket}/{obs_object_key}"
    refresh_obs_credentials()
    result = _obsutil("rm", obs_uri, "-f", timeout=60)
    if result.returncode == 0:
        print(f"[OBS] deleted {obs_uri}")
        return True
    print(f"[OBS] delete failed {obs_uri}: {(result.stderr or '')[:150]}")
    return False


def list_objects(prefix: str = "", bucket: str | None = None) -> list[str]:
    """列出指定 OBS 桶中指定前缀的对象。"""
    bucket = _resolve_bucket(bucket, settings.obs_bucket_upload)
    obs_uri = f"obs://{bucket}/{prefix}" if prefix else f"obs://{bucket}"
    result = _obsutil("ls", obs_uri, "-s", timeout=60)
    if result.returncode != 0:
        return []
    keys = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if line.startswith(f"obs://{bucket}/"):
            key = line[len(f"obs://{bucket}/"):]
            if key:
                keys.append(key)
    return keys


# --- 短时签名过期后自动删除 -------------------------------------------------
_delete_heap: list[tuple[float, str, str]] = []
_delete_lock = threading.Lock()
_delete_worker_started = False


def _delete_worker() -> None:
    while True:
        now = time.time()
        due: list[tuple[str, str]] = []
        with _delete_lock:
            while _delete_heap and _delete_heap[0][0] <= now:
                _, bucket, key = heapq.heappop(_delete_heap)
                due.append((bucket, key))
        if not due:
            time.sleep(2)
            continue
        for bucket, key in due:
            try:
                delete_from_obs(key, bucket=bucket)
            except Exception as exc:  # noqa: BLE001
                print(f"[OBS] auto-delete error obs://{bucket}/{key}: {exc}")


def _ensure_delete_worker() -> None:
    global _delete_worker_started
    with _delete_lock:
        if _delete_worker_started:
            return
        threading.Thread(target=_delete_worker, daemon=True, name="obs-autodelete").start()
        _delete_worker_started = True


def schedule_delete(bucket: str, key: str, delay_seconds: int) -> None:
    """在 delay_seconds 之后删除指定对象（短时签名过期即删）。"""
    if not settings.auto_delete_after_expiry:
        return
    _ensure_delete_worker()
    with _delete_lock:
        heapq.heappush(_delete_heap, (time.time() + max(1, int(delay_seconds)), bucket, key))
    print(f"[OBS] scheduled delete obs://{bucket}/{key} in {delay_seconds}s")


def sign_url_autodelete(
    obs_object_key: str, expire_seconds: int | None = None, bucket: str | None = None
) -> str:
    """生成短时签名 URL；URL 过期后自动删除该对象。"""
    ttl = int(expire_seconds if expire_seconds is not None else settings.signed_url_ttl_seconds)
    bucket = _resolve_bucket(bucket, settings.obs_bucket_done)
    url = sign_url(obs_object_key, ttl, bucket=bucket)
    if url:
        schedule_delete(bucket, obs_object_key, ttl)
    return url


def sign_url_only(
    obs_object_key: str, expire_seconds: int | None = None, bucket: str | None = None
) -> str:
    """H-4 安全修复：只签名不调度删除，用于预览 URL。"""
    ttl = int(expire_seconds if expire_seconds is not None else settings.signed_url_ttl_seconds)
    bucket = _resolve_bucket(bucket, settings.obs_bucket_done)
    return sign_url(obs_object_key, ttl, bucket=bucket)


# --- obsutil 凭证自愈 -------------------------------------------------------
_obs_cred_signature: str | None = None
_OBS_CRED_FILE = Path("/tmp/hw_creds.sh")


def refresh_obs_credentials(force: bool = False) -> bool:
    """从沙箱注入的 /tmp/hw_creds.sh 同步 STS 到 obsutil 配置，凭证过期自动刷新。"""
    global _obs_cred_signature
    creds: dict[str, str] = {}
    if _OBS_CRED_FILE.exists():
        for line in _OBS_CRED_FILE.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line.startswith("export "):
                continue
            key, _, value = line[7:].partition("=")
            creds[key.strip()] = value.strip().strip('"').strip("'")
    ak = creds.get("HW_ACCESS_KEY") or settings.obs_ak
    sk = creds.get("HW_SECRET_KEY") or settings.obs_sk
    token = creds.get("HW_SECURITY_TOKEN") or os.getenv("OBS_TOKEN", "")
    if not ak or not sk:
        return False
    signature = hashlib.sha256((ak + sk + token).encode()).hexdigest()[:12]
    if not force and signature == _obs_cred_signature:
        return True
    args = ["config", f"-i={ak}", f"-k={sk}", f"-e={settings.obs_endpoint}"]
    if token:
        args.append(f"-t={token}")
    result = _obsutil(*args, timeout=30)
    if result.returncode != 0:
        print(f"[OBS] credential sync failed: {result.stderr[:200]}")
        return False
    _obs_cred_signature = signature
    print(f"[OBS] credentials synced (sig={signature})")
    return True
