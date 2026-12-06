"""登录端点限流回归（审计低危项）：集体口令不能被无限次暴力猜测。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app import main as m
from app.config import settings
from app.main import app


@pytest.fixture()
def client() -> TestClient:
    return TestClient(app)


def test_session_login_is_rate_limited(client: TestClient) -> None:
    object.__setattr__(settings, "download_secret", "ds-for-test")
    object.__setattr__(settings, "access_token", "correct-token")
    try:
        codes = []
        for _ in range(12):
            resp = client.post("/api/session", json={"access_token": "wrong-token"})
            codes.append(resp.status_code)
        # 前 10 次是 401（口令错误），超过窗口后应出现 429
        assert 429 in codes, codes
    finally:
        # 清掉限流键，避免影响其它用例（planner_limiter 是全局共享）
        m.planner_limiter._hits.clear()
        object.__setattr__(settings, "download_secret", "")
        object.__setattr__(settings, "access_token", "")
