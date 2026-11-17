from __future__ import annotations

import hashlib
import hmac
import time
from collections import deque


class SlidingWindowLimiter:
    """Small in-process limiter for the public planning endpoint.

    This is not a replacement for a WAF. It only reduces casual abuse and
    accidental self-inflicted request storms in a single-process demo.
    """

    def __init__(self, max_keys: int = 2000) -> None:
        self._max_keys = max_keys
        self._hits: dict[str, deque[float]] = {}

    def allow(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int]:
        now = time.monotonic()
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


def _safe_compare(left: str, right: str) -> bool:
    """M-4 安全修复：compare_digest 对非 ASCII 抛 TypeError，统一包装。"""
    try:
        return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))
    except (TypeError, ValueError, AttributeError):
        return False


# H-2: token 过期时间上限（不超过 24 小时）
_MAX_TOKEN_TTL = 86400


def _signature(path: str, expires: int, secret: str) -> str:
    message = f"{path}\n{expires}".encode()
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
        # M-7 安全修复：secret 为空时默认拒绝，而非放行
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
def issue_scoped_token(purpose: str, secret: str, ttl_seconds: int) -> str:
    """Issue a signed bearer token scoped to login/session purposes."""
    if not secret:
        return ""
    expires = int(time.time()) + max(1, min(ttl_seconds, _MAX_TOKEN_TTL))
    signature = _signature(f"access:{purpose}", expires, secret)
    return f"{expires}.{signature}"


def verify_scoped_token(
    token: str | None,
    purpose: str,
    secret: str,
    now: int | None = None,
) -> bool:
    if not secret or not token or "." not in token:
        return False
    raw_expires, signature = token.split(".", 1)
    try:
        expires_at = int(raw_expires)
    except (TypeError, ValueError):
        return False
    current = int(time.time()) if now is None else int(now)
    if expires_at < current:
        return False
    # H-2: 拒绝超长有效期 token（伪造的 2099 年 token）
    if expires_at > current + _MAX_TOKEN_TTL:
        return False
    expected = _signature(f"access:{purpose}", expires_at, secret)
    return _safe_compare(expected, signature)
