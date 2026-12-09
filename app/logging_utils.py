"""统一日志与脱敏（P2：C2-04 / S2-11 / S2-17 / S2-18）。

为什么要有这个模块：
1. 旧代码 97 处 `print()`，没有级别、没有模块名、没有脱敏，排障只能全文检索。
2. 签名 URL 的 `sig=` / `exp=`、票据路径、水印文案里的 CR/LF 都可能进日志，
   造成凭证泄露与多行日志注入。

约定：
- 业务代码统一 `from .logging_utils import get_logger`，然后 `_log.info(...)`。
- `info/warning/error` 接受与 `print` 相同的多参数形式，便于逐点替换。
- 所有输出先过 `sanitize()`：控制字符转义 + 敏感片段打码。
"""
from __future__ import annotations

import logging
import re
import sys

# 签名/票据类敏感片段：值一律打码，键名保留便于排障
_SENSITIVE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"([?&](?:sig|signature|exp|expires|token|access_token)=)[^&\s]+", re.I), r"\1***"),
    (re.compile(r"(/api/files/)[0-9a-fA-F]{16,64}"), r"\1***"),
    (re.compile(r"(?i)\b(sk|ak|secret|api[_-]?key|access[_-]?key|password|passwd)\b([\"'\s:=]+)([^\s,;\"']+)"), r"\1\2***"),
)

# 换行/回车/制表符等：转义成可见形式，避免伪造多行日志（S2-18）
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize(text: object) -> str:
    """把任意日志输入变成单行、无敏感值的字符串。"""
    message = str(text)
    message = (
        message.replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    message = _CONTROL_CHARS.sub("", message)
    for pattern, replacement in _SENSITIVE_RULES:
        message = pattern.sub(replacement, message)
    return message


class SanitizeFilter(logging.Filter):
    """给任意 logger（含 uvicorn.access）挂上的脱敏过滤器。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if record.args:
                # uvicorn.access 的 formatter 依赖固定长度的 args 元组
                # (client, method, uri, http_version, status)，清空会直接抛
                # "not enough values to unpack"。必须逐个脱敏、保持结构不变。
                record.args = tuple(
                    sanitize(item) if isinstance(item, str) else item
                    for item in record.args
                )
                return True
            record.msg = sanitize(record.getMessage())
            record.args = ()
        except Exception:  # noqa: BLE001, S110 - 脱敏失败绝不阻断业务请求
            pass
        return True


class _CompatLogger:
    """print 风格的多参数日志接口，内部统一走标准 logging + 脱敏。"""

    def __init__(self, name: str) -> None:
        self._logger = logging.getLogger(name)

    def _emit(self, level: int, args: tuple) -> None:
        if not args:
            return
        message = " ".join(str(item) for item in args)
        self._logger.log(level, sanitize(message))

    def info(self, *args) -> None:
        self._emit(logging.INFO, args)

    def warning(self, *args) -> None:
        self._emit(logging.WARNING, args)

    def error(self, *args) -> None:
        self._emit(logging.ERROR, args)


_configured = False


def configure_logging(level: int = logging.INFO) -> None:
    """配置根 logger；重复调用安全（uvicorn 启动时会再次配置，不覆盖它）。"""
    global _configured
    if _configured:
        return
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s | %(message)s")
        )
        handler.addFilter(SanitizeFilter())
        root.addHandler(handler)
    root.setLevel(level)
    # 访问日志里的签名 URL 也要脱敏（S2-11）
    logging.getLogger("uvicorn.access").addFilter(SanitizeFilter())
    _configured = True


def get_logger(name: str) -> _CompatLogger:
    configure_logging()
    return _CompatLogger(name)


def public_error_detail(detail: object, *, where: str = "处理") -> str:
    """把内部错误细节记入日志，只向客户端返回结论与关联 ID。"""
    import uuid

    error_id = uuid.uuid4().hex[:8]
    logging.getLogger("app.error").error(
        "%s", sanitize(f"[{where}] error_id={error_id}: {detail}")
    )
    return f"{where}失败 (错误码 {error_id})。如持续出现请提供该错误码给运维排查。"


def public_error(exc: BaseException, *, where: str = "处理") -> str:
    """给客户端看的错误文案：只说结论 + 关联 ID，细节进服务端日志（S2-17）。

    旧实现把原始异常（含本地临时路径、OBS 对象键、FFmpeg stderr）直接回显。
    """
    return public_error_detail(f"{type(exc).__name__}: {exc}", where=where)
