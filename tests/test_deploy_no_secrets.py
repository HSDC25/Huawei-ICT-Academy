"""部署模板与默认配置里不得出现真实公网 IP / 运维邮箱。

AGENTS.md 约定（public 仓库）：不写公网 IP、SSH 别名、本机绝对路径、内部运维邮箱。
2026-12-10 清理时发现 `129.204.17.193`、维护者出口 IP、ACME 通知邮箱、沙箱实例路径
从初始提交起就明文存在于 `deploy/` 与 `app/config.py`，因此补一道门禁防止回填。

只检查「部署模板 / 默认配置 / 发信脚本」这三类最容易被直接复制的文件；
文档里的示意值不在范围内（可能包含示例地址）。
"""
from __future__ import annotations

import ipaddress
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

TARGETS = [
    ROOT / "app" / "config.py",
    ROOT / "scripts" / "send_access_email.py",
    *sorted((ROOT / "deploy").rglob("*")),
]

# 前后边界排除 `-`/`+`，避免把 jdk-21.0.13.1+2 这类四段版本号当成 IP
IPV4 = re.compile(r"(?<![\d.\-])(\d{1,3}(?:\.\d{1,3}){3})(?![\d.+])")
# 允许出现的地址：回环、未指定、文档保留段（RFC 5737 示意地址）
ALLOWED_NETS = [
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("0.0.0.0/32"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
]
# 运维/证书邮箱：模板里只留占位符
BANNED_EMAILS = re.compile(r"\b[\w.+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}\b")
ALLOWED_EMAIL_DOMAINS = {"example.com", "example.org", "example.net"}


def _iter_text_files():
    for path in TARGETS:
        if path.is_file() and path.suffix not in {".pyc"}:
            yield path


def _is_allowed_ip(raw: str) -> bool:
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return True  # 不是合法 IPv4（如版本号 1.2.3.4 之外的畸形串），不判违规
    return any(addr in net for net in ALLOWED_NETS)


def test_deploy_templates_have_no_real_ip() -> None:
    offenders: list[str] = []
    for path in _iter_text_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in IPV4.finditer(text):
            if not _is_allowed_ip(match.group(1)):
                rel = path.relative_to(ROOT)
                offenders.append(f"{rel}:{match.group(1)}")
    assert not offenders, "部署模板/默认配置出现真实 IP（应改为占位符或环境变量）：" + ", ".join(offenders)


def test_deploy_templates_have_no_ops_email() -> None:
    offenders: list[str] = []
    for path in _iter_text_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in BANNED_EMAILS.finditer(text):
            domain = match.group(0).rsplit("@", 1)[-1].lower()
            if domain not in ALLOWED_EMAIL_DOMAINS:
                rel = path.relative_to(ROOT)
                offenders.append(f"{rel}:{match.group(0)}")
    assert not offenders, "部署模板出现真实邮箱（应改为占位符）：" + ", ".join(offenders)


def test_env_recovery_scripts_read_paths_from_env() -> None:
    """沙箱自愈脚本不得硬编码实例路径与私钥文件名。"""
    for name in ("ensure_env.sh", "watchdog.sh", "obs_sync_to_129.sh", "sync_obs_creds.py"):
        text = (ROOT / "deploy" / "env-recovery" / name).read_text(encoding="utf-8")
        for banned in ("codearts-", "huawei-ai-devspace"):
            assert banned not in text, f"{name} 仍硬编码机器特有值：{banned}"
