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
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath

from .config import BASE_DIR, settings
from .logging_utils import get_logger

_log = get_logger(__name__)

# M-3: 不再通过 obsutil 命令行参数传递 AK/SK/Token。凭据写入应用私有目录下的
# .obsutilconfig（目录 0700、文件 0600），并通过 HOME 指向该目录让 obsutil 读取。
_OBS_HOME = Path(
    (os.getenv("OBS_HOME", "").strip() or str(BASE_DIR / "data" / "obs-home"))
)
_OBS_CONFIG = _OBS_HOME / ".obsutilconfig"
_obs_env: dict[str, str] = {}
_obs_lock = threading.Lock()
# 凭据配置写锁：上传/下载/签名/配额检查可能并发触发 refresh_obs_credentials，
# 固定 .tmp 路径 + os.replace 在并发下会互相覆盖或抛 FileNotFoundError（审计 M4）。
_obs_config_lock = threading.RLock()


def _obsutil(
    *args: str,
    timeout: int = 120,
    quiet: bool = False,
    stderr_to_file: bool = False,
) -> subprocess.CompletedProcess:
    """带凭证过期自愈的 obsutil 包装（审计 M3）。

    旧实现只有 upload/delete 自己判断 403 刷新，sign/download/list 在 STS token
    过期后会一直 403。这里统一：任何命令检测到凭证过期 → 强制刷新 → 重跑一次。
    quiet 模式（下载）没有 stderr 可判断，但 cp -f 是幂等的：失败时同样刷新重试
    一次，避免"STS 过期 → 源码下载不下来 → 整条转码失败"。
    """
    result = _obsutil_once(*args, timeout=timeout, quiet=quiet,
                           stderr_to_file=stderr_to_file)
    if not _is_credential_expired(result):
        return result
    if getattr(_credential_retry_local, "retrying", False):
        return result
    _credential_retry_local.retrying = True
    try:
        _log.info(f"[OBS] credential expired on '{args[0]}', refreshing and retrying once")
        refresh_obs_credentials(force=True)
        return _obsutil_once(*args, timeout=timeout, quiet=quiet,
                             stderr_to_file=stderr_to_file)
    finally:
        _credential_retry_local.retrying = False


def _obsutil_once(
    *args: str,
    timeout: int = 120,
    quiet: bool = False,
    stderr_to_file: bool = False,
) -> subprocess.CompletedProcess:
    """执行 obsutil 命令，凭据只通过私有配置文件和子进程环境传递。

    三种输出模式，按"是否会被大输出撑爆管道"选：

    - 默认 ``capture_output=True``：短输出命令（sign / rm / du / ls）拿文本回显。
    - ``quiet=True``：stdout/stderr 都导 DEVNULL。用于**下载**——obsutil 进度条
      输出量巨大，管道缓冲写满会让进程阻塞（55db3f5）。下载失败只需 returncode。
    - ``stderr_to_file=True``：stdout 导 DEVNULL，stderr 写**临时文件**而非管道。
      用于**上传**——同样要避开进度条撑爆管道，但 ``upload_to_obs`` 依赖 stderr
      里的 403/ExpiredToken 等关键字做凭证自愈重试，不能直接导 DEVNULL。
      临时文件随进程结束自动回收；失败时读尾部 300 字符填回 result.stderr。

    注意：模式必须显式选，不能为了"统一"把上传也改成 quiet=True —— 那会让
    凭证过期时无法识别错误、自愈逻辑永久失效。
    """
    if not _obs_env:
        refresh_obs_credentials()
    env = os.environ.copy()
    with _obs_lock:
        env.update(_obs_env)
    # 显式指定私有 config：obsutil 不认 HOME/OBSUTIL_CONFIG 环境变量，
    # 若不指定会读默认 ~/.obsutilconfig（可能被 devkit 覆盖成 cn-north-4），
    # 导致大文件分片上传 NoSuchBucket。固定指向 _OBS_CONFIG 保证 region 正确。
    cmd = ["obsutil", *args, f"-config={_OBS_CONFIG}"]
    try:
        if quiet:
            return subprocess.run(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=timeout, check=False, env=env
            )
        if stderr_to_file:
            # 临时文件不受管道缓冲区大小限制：进度条写多少都不会阻塞子进程。
            with tempfile.TemporaryFile(mode="w+b") as err_file:
                result = subprocess.run(
                    cmd, stdout=subprocess.DEVNULL, stderr=err_file,
                    timeout=timeout, check=False, env=env
                )
                err_file.seek(0)
                tail = err_file.read(8192).decode("utf-8", errors="replace")[-300:]
            return subprocess.CompletedProcess(cmd, result.returncode, "", tail)
        return subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False, env=env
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
    except UnicodeDecodeError as exc:
        # capture_output=True + text=True, encoding="utf-8", errors="replace" 遇到非 UTF-8 输出会抛；按普通 OBS 失败处理。
        return subprocess.CompletedProcess(
            cmd, 125, stdout="", stderr=f"obsutil output decode failed: {exc}"
        )


def _write_obs_config(ak: str, sk: str, token: str) -> None:
    """原子写入 obsutil 配置，权限收紧到 0600。

    审计 M4：刷新凭据可能由多个请求线程同时触发，写 .tmp + os.replace 必须串行；
    .tmp 文件名带 pid/thread id，避免同机多进程实例互相踩对方的中转文件。
    """
    with _obs_config_lock:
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
        tmp = _OBS_CONFIG.with_name(
            f".obsutilconfig.tmp.{os.getpid()}.{threading.get_ident()}"
        )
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
    """生成 OBS 对象 key：{prefix}/{upload_id}/{filename}

    红队 R-11：upload_id 也必须净化。之前只取 filename 的 basename，
    `image_upload_id="../../done"` 会拼出 `input/../../done/x.png`。
    这里剥掉路径分隔符与点号，只留字母数字/下划线/短横。
    """
    safe_name = Path(filename).name
    safe_id = re.sub(r"[^0-9A-Za-z_\-]", "", str(upload_id or ""))[:64]
    if not safe_id:
        raise ValueError("非法的 upload_id")
    return f"{prefix}/{safe_id}/{safe_name}"


def _resolve_bucket(bucket: str | None, default: str) -> str:
    return bucket or default


def upload_to_obs(local_path: Path, obs_object_key: str, bucket: str | None = None) -> bool:
    """上传本地文件到指定 OBS 桶（默认上传桶），凭证失效时自动刷新重试一次。"""
    bucket = _resolve_bucket(bucket, settings.obs_bucket_upload)
    obs_uri = f"obs://{bucket}/{obs_object_key}"
    _log.info(f"[OBS] uploading {local_path} ({local_path.stat().st_size} bytes) -> {obs_uri}")
    refresh_obs_credentials()
    for attempt in (1, 2):
        if attempt == 2:
            _log.info("[OBS] retry with refreshed credentials")
            refresh_obs_credentials(force=True)
        # stderr_to_file 而非 quiet：避开大文件上传时进度条撑爆管道，
        # 同时保留 403/ExpiredToken 关键字供下方凭证自愈重试使用。
        result = _obsutil("cp", str(local_path), obs_uri, "-f", "-r",
                          timeout=300, stderr_to_file=True)
        if result.returncode == 0:
            _log.info(f"[OBS] upload OK: {obs_uri}")
            return True
        err = (result.stderr or "") + (result.stdout or "")
        _log.info(f"[OBS] upload FAILED attempt={attempt}: rc={result.returncode} {err[:300]}")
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
        # 注意：ruff 的 target-version=py311，f-string 内嵌表达式不能复用外层双引号
        # （那是 3.12+ 才支持的 PEP 701）。先把错误截到局部变量，避免 CI 静态门禁挂掉。
        err_tail = (result.stderr or "")[:200]
        _log.info(f"[OBS] download failed: rc={result.returncode} {err_tail}")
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
        _log.info(f"[OBS] sign failed: {result.stderr[:200]}")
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
        _log.info(f"[OBS] deleted {obs_uri}")
        return True
    _log.info(f"[OBS] delete failed {obs_uri}: {(result.stderr or '')[:150]}")
    return False


_SIZE_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4,
               "PB": 1024**5}
_SIZE_RE = re.compile(r"([\d.]+)\s*(B|KB|MB|GB|TB|PB)", re.IGNORECASE)

# 华为云 obsutil 的官方统计口径是 `ls -du`（不是 `du`）：
#   obsutil ls obs://bucket -du -limit=0 -bf=raw
# 输出（raw）:  [DU] Total bucket size: 18119393280
# 输出（human）: [DU] Total bucket size: 16.88GB
#               [DU] Total prefix [input/] size: 990.85MB
_DU_TOTAL_RE = re.compile(
    r"\[DU\]\s*Total\s+(?:bucket|prefix)[^:]*?:\s*([\d.]+)\s*([KMGTP]?B)?",
    re.IGNORECASE,
)
# 不带 -du 的普通列举结尾：[DU] 缺失时用这行兜底
#   Total size of bucket is: 200B / Total size of prefix [x]:: 0B
_LS_TOTAL_RE = re.compile(
    r"Total\s+size\s+of\s+(?:bucket|prefix)[^:]*:+\s*([\d.]+)\s*([KMGTP]?B)?",
    re.IGNORECASE,
)
# 有日期 + 纯字节 + 存储类 + ETag 的才是对象行；只有这种行的大小可以累加。
# 旧实现拿 `ls -s` 的每一行做"数字+单位"正则，等于在**对象名**里找大小，
# 会把 payload 里的数字算成容量（2026-11-25 16.9GB 误报的来源之一）。
_OBJECT_LINE_RE = re.compile(
    r"^obs://\S+\s+\d{4}-\d{2}-\d{2}T\S+\s+(\d+)\s+\S+\s+\"?[0-9a-fA-F]{32}",
    re.MULTILINE,
)


def _size_to_bytes(value: str, unit: str | None) -> int | None:
    unit = (unit or "B").upper()
    factor = _SIZE_UNITS.get(unit)
    if factor is None:
        return None
    try:
        num = float(value)
    except ValueError:
        return None
    # 纯字节必须是整数；出现小数点说明单位判断错了，宁可放弃也不瞎猜
    if unit == "B" and num != int(num):
        return None
    return int(num * factor)


def _parse_obs_total_size(text: str) -> int | None:
    """从 obsutil 输出里取桶/前缀总大小，返回字节数。

    只认官方两种汇总行，不再"含 total 就抓第一串数字+单位"——那个写法会
    把 `Total number is: 1342` 或对象名里的数字误当容量。
    """
    for regex in (_DU_TOTAL_RE, _LS_TOTAL_RE):
        m = regex.search(text or "")
        if not m:
            continue
        parsed = _size_to_bytes(m.group(1), m.group(2))
        if parsed is not None:
            return parsed
    # 中文环境兜底：只接受带冒号的"总大小/合计"行
    for line in (text or "").splitlines():
        if "总大小" not in line and "合计" not in line:
            continue
        if ":" not in line and "：" not in line:
            continue
        m = _SIZE_RE.search(line.split(":", 1)[-1].split("：", 1)[-1])
        if m:
            parsed = _size_to_bytes(m.group(1), m.group(2))
            if parsed is not None:
                return parsed
    return None


def _sum_object_line_bytes(stdout: str) -> int | None:
    """老版本没有 -du 时的兜底：只累加标准对象行的纯字节 Size 列。

    必须匹配"日期 + 纯字节 + 存储类 + 32 位 ETag"，否则宁可返回 None，
    也不要把对象名/文件数当容量（这正是 16.9GB 误报的根因）。
    """
    sizes = [int(m.group(1)) for m in _OBJECT_LINE_RE.finditer(stdout or "")]
    return sum(sizes) if sizes else None


_usage_cache: dict[str, tuple[float, int | None]] = {}
_usage_cache_lock = threading.Lock()
# 审计 M4：原来的"查缓存 → 探测 → 写缓存"三段式没有跨段锁，并发请求会同时
# 穿透缓存、各自跑一遍 du/ls（且都慢 90–120s）。按桶加 single-flight 锁，
# 拿到锁后再复查一次缓存，确保每个桶每 30s 最多探测一次。
_usage_probe_locks: dict[str, threading.Lock] = {}
_usage_probe_locks_guard = threading.Lock()
_USAGE_TTL_SECONDS = 30


def _usage_probe_lock(bucket: str) -> threading.Lock:
    with _usage_probe_locks_guard:
        lock = _usage_probe_locks.get(bucket)
        if lock is None:
            lock = threading.Lock()
            _usage_probe_locks[bucket] = lock
        return lock


def bucket_usage_bytes(bucket: str | None = None) -> int | None:
    """统计单个桶的已用字节数；取不到返回 None（调用方不得当成 0）。

    优先 obsutil du；不同版本输出差异较大时回退 ls -s 逐条累加。
    结果缓存 30 秒：配额闸每次请求都会查，不能让 du 变成新瓶颈。
    并发访问同一桶时只有一个线程真去探测，其余等待后复用结果。
    """
    bucket = _resolve_bucket(bucket, settings.obs_bucket_done)
    if not bucket:
        return None
    with _usage_cache_lock:
        cached = _usage_cache.get(bucket)
    if cached and time.time() - cached[0] < _USAGE_TTL_SECONDS:
        return cached[1]
    with _usage_probe_lock(bucket):
        # 等锁期间别的线程可能已经探测完并写了缓存，必须复查。
        with _usage_cache_lock:
            cached = _usage_cache.get(bucket)
        if cached and time.time() - cached[0] < _USAGE_TTL_SECONDS:
            return cached[1]
        value = _probe_bucket_usage(bucket)
        with _usage_cache_lock:
            _usage_cache[bucket] = (time.time(), value)
        return value


def _probe_bucket_usage(bucket: str) -> int | None:
    """探测单个桶已用字节数；任何不确定都返回 None（放行），绝不误拦。

    2026-11-25 排查：旧实现用 `obsutil du`（华为云没有这个子命令的等价物，
    官方是 `ls -du`），且回退到 `ls -s` 后逐行用"数字+单位"正则求和 ——
    而 `-s` 是"精简输出、只留对象名"，结果等于在**对象名里**找容量，
    拼出 16.9 GB 这种远超实际的数字，把正常提交拦死。

    现在的顺序（每一步都可审计）：
      1. `ls obs://bucket -du -limit=0 -bf=raw`  → [DU] Total bucket size: <纯字节>
      2. `ls obs://bucket -du -limit=0`          → [DU] Total bucket size: 16.88GB
      3. `ls obs://bucket -limit=0 -bf=raw`      → 只累加"日期+纯字节+ETag"对象行
      4. 全失败 → None（配额闸放行并打日志），绝不用猜的数字拦截用户
    """
    uri = f"obs://{bucket}"
    try:
        for args, label in (
            (("ls", uri, "-du", "-limit=0", "-bf=raw"), "ls -du -bf=raw"),
            (("ls", uri, "-du", "-limit=0"), "ls -du"),
        ):
            result = _obsutil(*args, timeout=180)
            text = f"{result.stdout or ''}\n{result.stderr or ''}"
            if result.returncode != 0:
                _log.info(f"[OBS] usage probe {label} failed for {bucket}: "
                      f"{(result.stderr or '').strip()[:160]}")
                continue
            total = _parse_obs_total_size(text)
            if total is not None:
                _log.info(f"[OBS] usage {bucket}: {total} bytes (via {label})")
                return total
            _log.info(f"[OBS] usage parse failed via {label} for {bucket}: "
                  f"{text.strip()[:200]!r}")

        # 老版本 obsutil 没有 -du：严格按对象行累加，累加不到就放弃。
        fallback = _obsutil("ls", uri, "-limit=0", "-bf=raw", timeout=180)
        if fallback.returncode == 0:
            total = _sum_object_line_bytes(fallback.stdout or "")
            if total is not None:
                _log.info(f"[OBS] usage {bucket}: {total} bytes (via object lines)")
                return total
        else:
            _log.info(f"[OBS] usage object-line fallback failed for {bucket}: "
                  f"{(fallback.stderr or '').strip()[:160]}")

        _log.info(f"[OBS] usage unavailable for {bucket}: 无法从 obsutil 输出解析容量，"
              "本次跳过配额拦截（建议升级 obsutil ≥5.4.6 以支持 -du）")
        return None
    except (OSError, subprocess.SubprocessError) as exc:
        # obsutil 缺失/超时只应让配额闸失效，绝不能把请求打成 500
        _log.info(f"[OBS] usage probe unavailable for {bucket}: {exc}")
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
# 堆元素：(deadline, seq, bucket, key)。seq 用来在"同一 key 被重复调度"时
# 让旧任务失效——否则最早那条 deadline 会把刚被新签名引用的对象提前删掉。
_delete_heap: list[tuple[float, int, str, str]] = []
_delete_deadlines: dict[tuple[str, str], float] = {}  # (bucket, key) -> 最新 deadline
_delete_seq = 0
_delete_lock = threading.Lock()
_delete_worker_started = False

# 凭证过期自愈：_obsutil 统一在 403/ExpiredToken 时强制刷新并重跑一次。
# refresh_obs_credentials 不调 _obsutil，但保险起见用标志位挡住递归。
_credential_retry_local = threading.local()
_CRED_EXPIRED_MARKERS = (
    "InvalidAccessKeyId", "AccessDenied", "ExpiredToken",
    "SecurityToken", "403",
)


def _is_credential_expired(result: subprocess.CompletedProcess) -> bool:
    if result.returncode == 0:
        return False
    text = f"{result.stderr or ''} {result.stdout or ''}"
    if not text.strip():
        # quiet 模式 stdout/stderr 都是 DEVNULL，拿不到错误文本。下载失败时
        # 一律按"可能凭证过期"处理：cp -f 幂等，重试一次成本很低。
        return True
    return any(k in text for k in _CRED_EXPIRED_MARKERS)


_DELETE_RETRIES = 3
# 持久化：进程重启后堆不会消失，对象仍会在到期后被删（协议承诺"1 小时过期即删"）。
_DELETE_STATE_FILE = _OBS_HOME / "pending-deletes.json"


def _save_delete_state() -> None:
    """把待删任务落盘（调用方已持有 _delete_lock）。写失败只告警，不影响主流程。"""
    try:
        _OBS_HOME.mkdir(parents=True, exist_ok=True)
        payload = [
            {"deadline": deadline, "bucket": bucket, "key": key}
            for (bucket, key), deadline in _delete_deadlines.items()
        ]
        tmp = _DELETE_STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(__import__("json").dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(_DELETE_STATE_FILE)
    except OSError as exc:
        _log.info(f"[OBS] persist delete state failed: {exc}")


def _load_delete_state() -> None:
    """启动时重建待删队列：已过期的立即入堆，未过期的按原 deadline 等待。"""
    global _delete_seq
    if not _DELETE_STATE_FILE.exists():
        return
    try:
        import json
        items = json.loads(_DELETE_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _log.info(f"[OBS] load delete state failed: {exc}")
        return
    for item in items:
        try:
            deadline = float(item["deadline"])
            bucket, key = str(item["bucket"]), str(item["key"])
        except (KeyError, TypeError, ValueError):
            continue
        if not bucket or not key:
            continue
        _delete_seq += 1
        heapq.heappush(_delete_heap, (deadline, _delete_seq, bucket, key))
        _delete_deadlines[(bucket, key)] = deadline


def _delete_worker() -> None:
    while True:
        now = time.time()
        due: list[tuple[float, int, str, str]] = []
        with _delete_lock:
            while _delete_heap and _delete_heap[0][0] <= now:
                entry = heapq.heappop(_delete_heap)
                deadline, seq, bucket, key = entry
                # seq 与当前登记不一致 = 已被后续调度取代，丢弃这条旧任务。
                if _delete_deadlines.get((bucket, key)) != deadline:
                    continue
                due.append(entry)
        if not due:
            time.sleep(2)
            continue
        for _deadline, _seq, bucket, key in due:
            ok = False
            for attempt in range(_DELETE_RETRIES):
                try:
                    ok = bool(delete_from_obs(key, bucket=bucket))
                    if ok:
                        break
                except Exception as exc:  # noqa: BLE001
                    _log.info(f"[OBS] auto-delete error obs://{bucket}/{key} attempt={attempt+1}: {exc}")
                if attempt + 1 < _DELETE_RETRIES:
                    time.sleep(2 * (attempt + 1))
            with _delete_lock:
                if not ok:
                    # 删除失败：重新入队限次重试，避免"弹栈后失败即永久丢失"。
                    # 审计 S2-10：旧代码只入堆、不同步 _delete_deadlines，
                    # 60 秒后出队时新 deadline 与字典里的旧值不一致，
                    # 会被上面的 seq/deadline 校验当成"已被取代的旧任务"直接丢弃，
                    # 重试一次都不会执行。这里必须同步登记新 deadline。
                    retry_deadline = time.time() + 60
                    seq = _next_delete_seq()
                    _delete_deadlines[(bucket, key)] = retry_deadline
                    heapq.heappush(
                        _delete_heap, (retry_deadline, seq, bucket, key)
                    )
                    _log.info(f"[OBS] auto-delete retry scheduled obs://{bucket}/{key}")
                elif _delete_deadlines.get((bucket, key)) == _deadline:
                    # 只清理自己这一版：执行删除期间同 key 可能已被重新签名，
                    # 无条件 pop 会把新任务的登记抹掉，导致新产物不再被清理。
                    _delete_deadlines.pop((bucket, key), None)
                _save_delete_state()


def _next_delete_seq() -> int:
    global _delete_seq
    _delete_seq += 1
    return _delete_seq


def _ensure_delete_worker() -> None:
    global _delete_worker_started
    with _delete_lock:
        if _delete_worker_started:
            return
        _load_delete_state()
        threading.Thread(target=_delete_worker, daemon=True, name="obs-autodelete").start()
        _delete_worker_started = True


def schedule_delete(bucket: str, key: str, delay_seconds: int) -> None:
    """在 delay_seconds 之后删除指定对象（短时签名过期即删）。

    同一 (bucket, key) 重复调度时只保留最新 deadline：旧任务留在堆里但在出队时
    被 seq 校验丢弃，避免"旧的删除时间到了，把新链接还在用的对象删掉"。
    """
    if not settings.auto_delete_after_expiry:
        return
    _ensure_delete_worker()
    with _delete_lock:
        deadline = time.time() + max(1, int(delay_seconds))
        _delete_deadlines[(bucket, key)] = deadline
        heapq.heappush(_delete_heap, (deadline, _next_delete_seq(), bucket, key))
        _save_delete_state()
    _log.info(f"[OBS] scheduled delete obs://{bucket}/{key} in {delay_seconds}s")


def sign_url_autodelete(
    obs_object_key: str, expire_seconds: int | None = None, bucket: str | None = None
) -> str:
    """生成短时签名 URL；URL 过期后自动删除该对象。

    SDK 就绪时改用带 `response-content-disposition=attachment` 的 OBS 直链：
    跨域 `<a download>` 会被浏览器忽略，而这个响应头能强制落盘，
    于是产物下载不再必须经过 /api/files/{token} 回源中转（省一次 OBS→服务器→浏览器）。
    未配置凭证/未装 SDK 时回退 obsutil 签名，保持旧行为。
    预览请用 sign_url_only（不能 attachment，否则视频无法在线播放）。
    """
    ttl = int(expire_seconds if expire_seconds is not None else settings.signed_url_ttl_seconds)
    bucket = _resolve_bucket(bucket, settings.obs_bucket_done)
    url = ""
    # 延迟 import：obs_sdk 依赖本模块的 current_credentials，顶层 import 会成环
    from .obs_sdk import sdk_ready, sign_download_url

    if sdk_ready():
        filename = PurePosixPath(obs_object_key).name
        url = sign_download_url(obs_object_key, filename, bucket=bucket, expires=ttl)
    if not url:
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
        _log.info(
            f"[OBS] 警告：{path} 可被组/其他用户写入（mode={oct(st.st_mode)}），"
            "存在凭据被替换的风险，本次跳过该文件。"
        )
        return False
    geteuid = getattr(os, "geteuid", None)
    if geteuid is not None and st.st_uid != geteuid():
        _log.info(
            f"[OBS] 警告：{path} 属主 uid={st.st_uid} 与当前进程 uid={geteuid()} 不一致，"
            "本次跳过该文件。"
        )
        return False
    return True


def current_credentials() -> tuple[str, str, str]:
    """读取当前 OBS 凭证：沙箱注入的 STS 优先，其次 .env / 环境变量。

    与 refresh_obs_credentials 同一来源；预签名（obs_sdk）与 obsutil 共用，
    避免两套凭证来源漂移。返回 (ak, sk, token)，未配置时 ak/sk 为空。
    """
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
    return ak, sk, token


def refresh_obs_credentials(force: bool = False) -> bool:
    """从沙箱注入的 /tmp/hw_creds.sh 同步 STS 到私有 obsutil 配置。

    M-3：凭据不再作为 obsutil 命令行参数出现；写入 0600 配置文件，并通过
    HOME/OBS_ACCESS_KEY_ID 等环境变量传给子进程。
    """
    global _obs_cred_signature, _obs_env
    ak, sk, token = current_credentials()
    if not ak or not sk:
        return False
    signature = hashlib.sha256((ak + sk + token).encode()).hexdigest()[:12]
    # 审计 M4：签名比对、配置写入、子进程环境更新必须在一个临界区内，
    # 否则并发刷新会重复写文件，甚至把旧凭据写回 _obs_env。
    with _obs_config_lock:
        if not force and signature == _obs_cred_signature:
            return True
        try:
            _write_obs_config(ak, sk, token)
        except OSError as exc:
            _log.info(f"[OBS] credential file write failed: {exc}")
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
    _log.info(f"[OBS] credentials synced (sig={signature})")
    return True


# ---- 上传初期 OBS 凭证预检（缓存，避免每次 init 都打 OBS）----
_obs_access_cache: "tuple[float, tuple[bool, str]] | None" = None


def check_obs_access(ttl: float = 60.0) -> tuple[bool, str]:
    """轻量校验 OBS 凭证是否可用于上传，返回 (ok, err_message)，缓存 ttl 秒。

    用于上传 init 阶段预检：凭证过期时立刻拒绝，避免用户把分片全部传完
    （进度条走完）后，到 complete 阶段才因 OBS 凭证失效而失败。
    """
    global _obs_access_cache
    # 未配置 OBS 的本地开发/测试环境不做预检（交给实际上传阶段按原逻辑报错），
    # 否则没有 obsutil 或凭证的机器会在 init 就被 503，既有用例与本地开发全挂。
    if not getattr(settings, "obs_access_precheck", True):
        return True, ""
    if not settings.obs_ak or not settings.obs_sk:
        return True, ""
    now = time.monotonic()
    if _obs_access_cache is not None and now - _obs_access_cache[0] < ttl:
        return _obs_access_cache[1]
    try:
        bk = settings.obs_bucket_upload
        r = _obsutil("ls", f"obs://{bk}/", "-limit=1", timeout=20)
        out = (getattr(r, "stdout", "") or "") + (getattr(r, "stderr", "") or "")
        low = out.lower()
        bad = ("invalidaccesskeyid" in low or "expiredtoken" in low
               or "security token is invalid" in low or "accessdenied" in low
               or "status [403]" in low)
        if bad:
            res = (False, "OBS 存储凭证已过期或无效，请刷新凭证后重试 (管理员需更新 OBS_AK/SK/TOKEN)。")
        elif r.returncode == 127:
            # obsutil 不存在（如本地开发机）：跳过预检，不阻断上传入口
            res = (True, "")
        elif r.returncode != 0 and "nosuchbucket" not in low:
            res = (False, f"OBS 连接异常 (rc={r.returncode})，请稍后重试或联系管理员。")
        else:
            res = (True, "")
    except Exception as e:  # noqa: BLE001
        res = (False, f"OBS 连通性检查失败：{e}")
    _obs_access_cache = (now, res)
    return res

