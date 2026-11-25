from __future__ import annotations

import os

import uvicorn

from app.logging_utils import configure_logging


def _env_flag(name: str, default: bool = True) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def main() -> None:
    host = os.getenv("HOST", "127.0.0.1")
    port = int(os.getenv("PORT", "8000"))
    reload_enabled = _env_flag("RELOAD", True)
    # P2：统一日志格式 + 签名 URL/票据/密钥脱敏（含 uvicorn.access 访问日志）
    configure_logging()

    uvicorn.run(
        "app.main:app",
        host=host,
        port=port,
        reload=reload_enabled,
        log_level="info",
    )


if __name__ == "__main__":
    main()