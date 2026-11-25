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
import re
import subprocess
import threading
import time
from pathlib import Path

from .config import BASE_DIR, settings

# M-3: 不再通过 obsutil 命令行参数传递 AK/SK/Token。凭据写入应用私有目录下的
# .obsutilconfig（目录 0700、文件 0600），并通过 HOME 指向该目录让 obsutil 读取。
_OBS_HOME = Path(
    (os.getenv("OBS_HOME", "").strip() or str(BASE_DIR / "data" / "obs-home"))
)
_OBS_CONFIG = _OBS_HOME / ".obsutilconfig"
_obs_env: dict[str, str] = {}
_obs_lock = threading.Lock()


def _obsutil(*args: str, timeout: int = 120, quiet: bool = False) -> subprocess.CompletedProcess:
    """执行 obsutil 命令，凭据只通过私有配置文件和子进程环境传递。

    quiet=True 时把 stdout/stderr 导到 DEVNULL 而非管道，避免大文件下载时
    obsutil 进度条输出量巨大撑爆管道缓冲区导致进程阻塞失败。
    """
    if not _obs_env:
        refresh_obs_credentials()
    env = os.environ.copy()
    with _obs_lock:
        env.update(_obs_env)
    cmd = ["obsutil", *args]
    try:
        if quiet:
            return subprocess.run(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=timeout, check=False, env=env
            )
        return subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False, env=env
        )
    except FileNotFoundError as exc:
        # obsutil 未安装/不在 PATH：按普通 OBS 失败处理（127 = command not found），
        # 避免上层端点因未捕获异常直接 500。
        return subprocess.CompletedProcess(
            cmd, 127, stdout="", stderr=f"obsutil not found: {exc}"
        )
    except subprocess.TimeoutExpired as exc:
        return subprocess.CompletedProcess(
            cmd, 124, stdout="", stderr=f"obsutil timeout after {timeout}s: {exc}"
        )


def _write_obs_config(ak: str, sk: str, token: str) -> None:
    """原子写入 obsutil 配置，权限收紧到 0600。"""
    _OBS_HOME.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(_OBS_HOME, 0o700)
    except OSError:
        pass
    lines = [
        f"endpoint={settings.obs_endpoint}",
        f"ak={ak}",
        f"sk={sk}",
        f"token={token}",
        # 允许 obsutil 从 OBS_ACCESS_KEY_ID 等环境变量链式获取凭据（新版本支持）。
        "autoChooseSecurityProvider=true",
        "",
    ]
    tmp = _OBS_CONFIG.with_name(".obsutilconfig.tmp")
    tmp.write_text("\n".join(lines), encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, _OBS_CONFIG)
    try:
        os.chmod(_OBS_CONFIG, 0o600)
    except OSError:
        pass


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
    local_dir = Path(local_dir)
    local_dir.mkdir(parents=True, exist_ok=True)
    result = _obsutil("cp", obs_uri, str(local_dir) + "/", "-f", "-r", timeout=300, quiet=True)
    if result.returncode != 0:
        print(f"[OBS] download failed: rc={result.returncode} {(result.stderr or "")[:200]}")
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


_SIZE_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
_SIZE_RE = re.compile(r"([\d.]+)\s*(B|KB|MB|GB|TB)", re.IGNORECASE)


def _parse_obs_total_size(text: str) -> int | None:
    """从 obsutil du 输出里取"总大小"（中英文两种输出都兼容）。"""
    for line in text.splitlines():
        low = line.lower()
        if "total" not in low and "总大小" not in line and "合计" not in line:
            continue
        m = _SIZE_RE.search(line)
        if m:
            return int(float(m.group(1)) * _SIZE_UNITS[m.group(2).upper()])
    return None


def _sum_obs_listing_sizes(stdout: str) -> int | None:
    """回退方案：ls -s 每行带对象大小，逐行累加。"""
    total = 0
    seen = False
    for line in stdout.splitlines():
        if not line.strip().startswith("obs://"):
            continue
        m = _SIZE_RE.search(line)
        if m:
            total += int(float(m.group(1)) * _SIZE_UNITS[m.group(2).upper()])
            seen = True
    return total if seen else None


_usage_cache: dict[str, tuple[float, int | None]] = {}
_usage_cache_lock = threading.Lock()
_USAGE_TTL_SECONDS = 30


def bucket_usage_bytes(bucket: str | None = None) -> int | None:
    """统计单个桶的已用字节数；取不到返回 None（调用方不得当成 0）。

    优先 obsutil du；不同版本输出差异较大时回退 ls -s 逐条累加。
    结果缓存 30 秒：配额闸每次请求都会查，不能让 du 变成新瓶颈。
    """
    bucket = _resolve_bucket(bucket, settings.obs_bucket_done)
    if not bucket:
        return None
    now = time.time()
    with _usage_cache_lock:
        cached = _usage_cache.get(bucket)
    if cached and now - cached[0] < _USAGE_TTL_SECONDS:
        return cached[1]
    value = _probe_bucket_usage(bucket)
    with _usage_cache_lock:
        _usage_cache[bucket] = (now, value)
    return value


def _probe_bucket_usage(bucket: str) -> int | None:
    try:
        result = _obsutil("du", f"obs://{bucket}", timeout=90)
        text = (result.stdout or "") + "\n" + (result.stderr or "")
        if result.returncode == 0:
            total = _parse_obs_total_size(text)
            if total is not None:
                return total
        fallback = _obsutil("ls", f"obs://{bucket}", "-s", timeout=120)
        if fallback.returncode != 0:
            print(f"[OBS] usage probe failed for {bucket}: {(fallback.stderr or '')[:160]}")
            return None
        total = _sum_obs_listing_sizes(fallback.stdout or "")
        if total is None:
            print(f"[OBS] usage parse failed for {bucket}")
        return total
    except (OSError, subprocess.SubprocessError) as exc:
        # obsutil 缺失/超时只应让配额闸失效，绝不能把请求打成 500
        print(f"[OBS] usage probe unavailable for {bucket}: {exc}")
        return None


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
    """只签名不调度删除，用于预览 URL（H-4）。"""
    ttl = int(expire_seconds if expire_seconds is not None else settings.signed_url_ttl_seconds)
    bucket = _resolve_bucket(bucket, settings.obs_bucket_done)
    return sign_url(obs_object_key, ttl, bucket=bucket)


# --- obsutil 凭证自愈 -------------------------------------------------------
_obs_cred_signature: str | None = None
_OBS_CRED_FILE = Path("/tmp/hw_creds.sh")


def _creds_file_is_trusted(path: Path) -> bool:
    """读平台注入的凭据文件前先看权限（审计 CODE-04）。

    路径是固定的 /tmp/hw_creds.sh：同一台机上的其他用户若能写它，就能把我们
    的 OBS 凭据换成自己的（上传/删除都走这个 AK）。单租户容器里属低危，但仍然
    值得一挡 —— 判定不通过就退回 settings 里的 AK/SK，不崩、不静默用坏凭据。
    """
    try:
        st = path.stat()
    except OSError:
        return False
    if os.name == "nt":  # Windows 无 POSIX 权限位，跳过该层校验
        return True
    if st.st_mode & 0o022:
        print(
            f"[OBS] 警告：{path} 可被组/其他用户写入（mode={oct(st.st_mode)}），"
            "存在凭据被替换的风险，本次跳过该文件。"
        )
        return False
    geteuid = getattr(os, "geteuid", None)
    if geteuid is not None and st.st_uid != geteuid():
        print(
            f"[OBS] 警告：{path} 属主 uid={st.st_uid} 与当前进程 uid={geteuid()} 不一致，"
            "本次跳过该文件。"
        )
        return False
    return True


def refresh_obs_credentials(force: bool = False) -> bool:
    """从沙箱注入的 /tmp/hw_creds.sh 同步 STS 到私有 obsutil 配置。

    M-3：凭据不再作为 obsutil 命令行参数出现；写入 0600 配置文件，并通过
    HOME/OBS_ACCESS_KEY_ID 等环境变量传给子进程。
    """
    global _obs_cred_signature, _obs_env
    creds: dict[str, str] = {}
    if _OBS_CRED_FILE.exists() and _creds_file_is_trusted(_OBS_CRED_FILE):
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
    try:
        _write_obs_config(ak, sk, token)
    except OSError as exc:
        print(f"[OBS] credential file write failed: {exc}")
        return False
    new_env = {
        "HOME": str(_OBS_HOME),
        "OBS_ACCESS_KEY_ID": ak,
        "OBS_SECRET_ACCESS_KEY": sk,
        "OBS_SECURITY_TOKEN": token,
        "OBSUTIL_CONFIG": str(_OBS_CONFIG),
    }
    with _obs_lock:
        _obs_env.clear()
        _obs_env.update(new_env)
    _obs_cred_signature = signature
    print(f"[OBS] credentials synced (sig={signature})")
    return True