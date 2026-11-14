"""OBS 操作封装：用 obsutil CLI 做上传、下载、签名 URL。

obsutil 已在本机配置好 AK/SK 和 endpoint（cn-south-1），
这里通过 subprocess 调用它，避免引入额外 SDK 依赖。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .config import settings


def _obsutil(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    """执行 obsutil 命令。"""
    cmd = ["obsutil", *args]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def obs_key(upload_id: str, filename: str, prefix: str = "input") -> str:
    """生成 OBS 对象 key：input/{upload_id}/{filename}"""
    safe_name = Path(filename).name
    return f"{prefix}/{upload_id}/{safe_name}"


def upload_to_obs(local_path: Path, obs_object_key: str) -> bool:
    """上传本地文件到 OBS 桶，凭证失效时自动从沙箱注入文件刷新并重试一次。"""
    bucket = settings.obs_bucket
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


def download_from_obs(obs_object_key: str, local_dir: Path) -> Path | None:
    """从 OBS 桶下载文件到本地目录，返回本地路径。

    obsutil cp obs://bucket/key /local/dir -f
    """
    bucket = settings.obs_bucket
    obs_uri = f"obs://{bucket}/{obs_object_key}"
    local_dir.mkdir(parents=True, exist_ok=True)
    result = _obsutil("cp", obs_uri, str(local_dir) + "/", "-f", "-r", timeout=300)
    if result.returncode != 0:
        print(f"[OBS] download failed: {result.stderr[:200]}")
        return None
    # obsutil 下载后文件名就是 key 的最后一段
    filename = Path(obs_object_key).name
    local_file = local_dir / filename
    if local_file.exists():
        return local_file
    # 有时 obsutil 行为不同，找目录下最新文件
    files = sorted(local_dir.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def sign_url(obs_object_key: str, expire_seconds: int = 3600) -> str:
    """生成 OBS 临时下载链接。

    obsutil sign obs://bucket/key -e=3600
    返回带签名的 HTTPS URL，有效期默认 1 小时。
    """
    bucket = settings.obs_bucket
    obs_uri = f"obs://{bucket}/{obs_object_key}"
    result = _obsutil("sign", obs_uri, "-e", str(expire_seconds), timeout=30)
    if result.returncode != 0:
        print(f"[OBS] sign failed: {result.stderr[:200]}")
        return ""
    # obsutil sign 输出 URL 在 stdout
    output = result.stdout.strip()
    # 找 http 开头的行
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("http"):
            return line
    return output


def delete_from_obs(obs_object_key: str) -> bool:
    """删除 OBS 对象。"""
    bucket = settings.obs_bucket
    obs_uri = f"obs://{bucket}/{obs_object_key}"
    result = _obsutil("rm", obs_uri, "-f", timeout=60)
    return result.returncode == 0


def list_objects(prefix: str = "") -> list[str]:
    """列出 OBS 桶中指定前缀的对象。"""
    bucket = settings.obs_bucket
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

# --- obsutil 凭证自愈 -------------------------------------------------------
_obs_cred_signature: str | None = None
_OBS_CRED_FILE = Path("/tmp/hw_creds.sh")


def refresh_obs_credentials(force: bool = False) -> bool:
    """从沙箱注入的 /tmp/hw_creds.sh 同步 STS 到 obsutil 配置。

    沙箱每次恢复时会重新注入临时凭证；服务重启或上传前调用本函数即可
    避免沿用已过期的 AK/SK。没有注入文件时退回 .env 中的配置。
    """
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
