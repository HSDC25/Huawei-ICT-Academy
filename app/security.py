from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import deque

# H-2: token 有效期上限（24 小时），拒绝伪造的远期过期时间。
_MAX_TOKEN_TTL = 86400
_TOKEN_ID_RE = re.compile(r"^[0-9a-f]{8,64}$")


class SlidingWindowLimiter:
    """Small in-process limiter for the public planning endpoint.

    This is not a replacement for a WAF. It only reduces casual abuse and
    accidental self-inflicted request storms in a single-process demo.
    """

    def __init__(self, max_keys: int = 2000) -> None:
        self._max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}
        # 审计 S2-15：中间件在事件循环里用，同步下载端点却在线程池里用，
        # 旧实现「查长度 → 追加」之间没有同步，并发下多个线程会同时看到未超限，
        # 限流被成倍穿透。窗口清理、判定、追加、淘汰必须在同一临界区。
        self._lock = threading.Lock()

    def allow(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= now - window_seconds:
                bucket.popleft()

            if len(bucket) >= limit:
                retry_after = max(1, int(bucket[0] + window_seconds - now))
                return False, retry_after

            bucket.append(now)
            if len(self._hits) > self._max_keys:
                oldest = min(self._hits, key=lambda item: self._hits[item][0] if self._hits[item] else now)
                if oldest != key:
                    self._hits.pop(oldest, None)
            return True, 0

    def reset(self, key: str | None = None) -> None:
        """清空计数；key 为空则全清。测试要一个确定的起点时用。"""
        if key is None:
            self._hits.clear()
        else:
            self._hits.pop(key, None)


def _safe_compare(left: str, right: str) -> bool:
    """M-4: compare_digest 对非 ASCII 会抛 TypeError，统一编码并降级为 False。"""
    try:
        return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
    except (TypeError, ValueError, AttributeError):
        return False


def _signature(path: str, expires: int, secret: str) -> str:
    message = f"{path}\n{expires}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def _token_signature(purpose: str, expires: int, token_id: str, secret: str) -> str:
    # M-8: 把 jti 纳入签名，保证同一秒签发的 token 也唯一，并可按 jti 吊销。
    message = f"access:{purpose}:{token_id}\n{expires}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def sign_download(path: str, secret: str, ttl_seconds: int = 600) -> str:
    """Return a path with a short-lived HMAC signature.

    If no secret is configured the path is returned unchanged; the caller is
    already unauthenticated in local development at that point.
    """
    if not secret:
        return path
    expires = int(time.time()) + max(1, ttl_seconds)
    signature = _signature(path, expires, secret)
    return f"{path}?exp={expires}&sig={signature}"


def verify_download(
    path: str,
    expires: str | None,
    signature: str | None,
    secret: str,
    now: int | None = None,
) -> bool:
    if not secret:
        # M-7: secret 为空时默认拒绝，而不是放行。
        return False
    if not expires or not signature:
        return False
    try:
        expires_at = int(expires)
    except (TypeError, ValueError):
        return False
    current = int(time.time()) if now is None else int(now)
    if expires_at < current:
        return False
    expected = _signature(path, expires_at, secret)
    return _safe_compare(expected, signature)


def issue_scoped_token(
    purpose: str,
    secret: str,
    ttl_seconds: int,
    token_id: str | None = None,
) -> str:
    """Issue a signed bearer token scoped to login/session purposes.

    Token format: ``<expires>.<jti>.<signature>``. The jti lets the caller keep
    a server-side session table so a single token can be revoked.
    """
    if not secret:
        return ""
    expires = int(time.time()) + max(1, min(ttl_seconds, _MAX_TOKEN_TTL))
    token_id = token_id or secrets.token_hex(8)
    signature = _token_signature(purpose, expires, token_id, secret)
    return f"{expires}.{token_id}.{signature}"


def parse_scoped_token(
    token: str | None,
    purpose: str,
    secret: str,
    now: int | None = None,
) -> tuple[str, int] | None:
    """Return ``(jti, expires_at)`` for a valid token, else ``None``."""
    if not secret or not token:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    raw_expires, token_id, signature = parts
    if not _TOKEN_ID_RE.match(token_id):
        return None
    try:
        expires_at = int(raw_expires)
    except (TypeError, ValueError):
        return None
    current = int(time.time()) if now is None else int(now)
    if expires_at < current:
        return None
    # H-2: 拒绝超过上限的远期 token（例如伪造的 2099 年 token）。
    if expires_at > current + _MAX_TOKEN_TTL:
        return None
    expected = _token_signature(purpose, expires_at, token_id, secret)
    if not _safe_compare(expected, signature):
        return None
    return token_id, expires_at


def verify_scoped_token(
    token: str | None,
    purpose: str,
    secret: str,
    now: int | None = None,
) -> bool:
    return parse_scoped_token(token, purpose, secret, now=now) is not None