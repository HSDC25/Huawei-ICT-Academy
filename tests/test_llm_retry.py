"""请求层回归测试：假 OpenAI 兼容服务端，不访问真实模型。"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.config import settings as base_settings
from app.llm import DEGRADABLE_ERROR, request_llm_plan, request_vision_highlights
from app.models import MediaInfo
from app.planner import extract_json_object


class _ScriptedHandler(BaseHTTPRequestHandler):
    scenarios: list[dict] = []
    requests: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw or b"{}")
        except ValueError:
            payload = {}
        type(self).requests.append({"payload": payload, "headers": dict(self.headers)})
        index = min(len(type(self).requests) - 1, len(type(self).scenarios) - 1)
        step = type(self).scenarios[index]
        if step.get("delay"):
            time.sleep(step["delay"])
        body = step.get("body", {})
        if isinstance(body, (dict, list)):
            data = json.dumps(body).encode()
            content_type = step.get("content_type", "application/json")
        else:
            data = str(body).encode()
            content_type = step.get("content_type", "text/html")
        self.send_response(step.get("status", 200))
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if step.get("retry_after") is not None:
            self.send_header("Retry-After", str(step["retry_after"]))
        if step.get("request_id"):
            self.send_header("x-request-id", step["request_id"])
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # 保持测试输出干净
        pass


@pytest.fixture()
def scripted_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ScriptedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    _ScriptedHandler.scenarios = []
    _ScriptedHandler.requests = []
    yield server
    server.shutdown()
    server.server_close()


def _settings(server, **overrides):
    kwargs = dict(
        llm_api_key="test-key",
        llm_base_url=f"http://127.0.0.1:{server.server_address[1]}",
        llm_timeout_seconds=5,
        llm_total_budget_seconds=20,
        llm_max_retries=3,
    )
    kwargs.update(overrides)
    return replace(base_settings, **kwargs)


def _media() -> MediaInfo:
    return MediaInfo(filename="demo.mp4", duration_seconds=60.0, size_mb=10.0)


def _plan_body(finish: str = "stop", content: str | None = None, usage: dict | None = None) -> dict:
    if content is None:
        content = json.dumps({
            "title": "计划", "summary": "测试", "preset": "custom", "confidence": 0.8,
            "pipeline": [
                {"tool": "video.inspect", "title": "读", "description": "读", "params": {}},
                {"tool": "local.report", "title": "报", "description": "报", "params": {}},
            ],
            "warnings": [], "assumptions": [],
        }, ensure_ascii=False)
    body = {"choices": [{"finish_reason": finish, "message": {"content": content}}]}
    if usage:
        body["usage"] = usage
    return body


def test_retry_after_honoured_and_user_agent(scripted_server):
    _ScriptedHandler.scenarios = [
        {"status": 429, "retry_after": 0.2, "body": {"error": {"message": "slow down"}}},
        {"body": _plan_body(usage={"prompt_tokens": 100, "completion_tokens": 20})},
    ]
    plan, reason = asyncio.run(request_llm_plan("压缩视频", _media(), _settings(scripted_server), mode="local"))
    assert plan is not None, reason
    assert len(_ScriptedHandler.requests) == 2
    ua = _ScriptedHandler.requests[0]["headers"].get("User-Agent", "")
    assert ua.startswith("bukaopu-media/")
    assert "test-key" not in ua


def test_retry_after_above_limit_gives_up(scripted_server):
    _ScriptedHandler.scenarios = [{"status": 429, "retry_after": 60, "body": {}}]
    plan, reason = asyncio.run(request_llm_plan("压缩视频", _media(), _settings(scripted_server), mode="local"))
    assert plan is None
    assert len(_ScriptedHandler.requests) == 1
    assert "频率超限" in (reason or "")


def test_503_then_success(scripted_server):
    _ScriptedHandler.scenarios = [
        {"status": 503, "body": {}},
        {"status": 503, "body": {}},
        {"body": _plan_body()},
    ]
    plan, _ = asyncio.run(request_llm_plan("压缩视频", _media(), _settings(scripted_server), mode="local"))
    assert plan is not None
    assert len(_ScriptedHandler.requests) == 3


def test_500_is_retried(scripted_server):
    _ScriptedHandler.scenarios = [{"status": 500, "body": {}}, {"body": _plan_body()}]
    plan, _ = asyncio.run(request_llm_plan("压缩视频", _media(), _settings(scripted_server), mode="local"))
    assert plan is not None
    assert len(_ScriptedHandler.requests) == 2


def test_401_not_retried(scripted_server):
    _ScriptedHandler.scenarios = [{"status": 401, "body": {"error": {"message": "bad key"}}}]
    plan, reason = asyncio.run(request_llm_plan("压缩视频", _media(), _settings(scripted_server), mode="local"))
    assert plan is None
    assert len(_ScriptedHandler.requests) == 1
    assert "鉴权失败" in (reason or "")


def test_402_quota(scripted_server):
    _ScriptedHandler.scenarios = [{"status": 402, "body": {"error": {"message": "insufficient balance"}}}]
    plan, reason = asyncio.run(request_llm_plan("压缩视频", _media(), _settings(scripted_server), mode="local"))
    assert plan is None
    assert "额度不足" in (reason or "")


def test_truncated_retries_with_larger_budget(scripted_server):
    _ScriptedHandler.scenarios = [
        {"body": _plan_body(finish="length", content="{\"title\": \"截断")},
        {"body": _plan_body()},
    ]
    plan, _ = asyncio.run(request_llm_plan("压缩视频", _media(), _settings(scripted_server), mode="local"))
    assert plan is not None
    assert len(_ScriptedHandler.requests) == 2
    assert _ScriptedHandler.requests[1]["payload"]["max_tokens"] == 3200


def test_refusal_not_retried(scripted_server):
    _ScriptedHandler.scenarios = [{"body": _plan_body(finish="content_filter", content="")}]
    plan, reason = asyncio.run(request_llm_plan("压缩视频", _media(), _settings(scripted_server), mode="local"))
    assert plan is None
    assert len(_ScriptedHandler.requests) == 1
    assert "拒绝" in (reason or "")


def test_html_response_is_protocol_error(scripted_server):
    _ScriptedHandler.scenarios = [{"body": "<html><title>502 Bad Gateway</title></html>"}]
    plan, reason = asyncio.run(request_llm_plan("压缩视频", _media(), _settings(scripted_server), mode="local"))
    assert plan is None
    assert "非 JSON" in (reason or "")


def test_empty_choices_retried_once(scripted_server):
    _ScriptedHandler.scenarios = [{"body": {"choices": []}}, {"body": {"choices": []}}]
    plan, reason = asyncio.run(request_llm_plan("压缩视频", _media(), _settings(scripted_server), mode="local"))
    assert plan is None
    assert len(_ScriptedHandler.requests) == 2
    assert "空内容" in (reason or "")


def test_total_budget_bounds_attempts(scripted_server):
    _ScriptedHandler.scenarios = [{"status": 503, "delay": 2, "body": {}}] * 4
    settings = _settings(scripted_server, llm_total_budget_seconds=3, llm_timeout_seconds=2)
    start = time.monotonic()
    plan, _ = asyncio.run(request_llm_plan("压缩视频", _media(), settings, mode="local"))
    elapsed = time.monotonic() - start
    assert plan is None
    assert len(_ScriptedHandler.requests) <= 2
    assert elapsed < 6


def test_repair_json_with_raw_newline():
    raw = '{"title": "第一行\n第二行", "summary": "含未转义换行"}'
    assert extract_json_object(raw) is not None
    assert extract_json_object('{"a": 1}') == {"a": 1}


def test_vision_retry_and_degradable(scripted_server):
    frames = [(0.0, "aGk="), (10.0, "aGk=")]
    _ScriptedHandler.scenarios = [{"status": 503, "body": {}}, {"status": 503, "body": {}}]
    _, err = request_vision_highlights(frames, _settings(scripted_server))
    assert err
    assert len(_ScriptedHandler.requests) >= 2

    _ScriptedHandler.scenarios = [{"status": 413, "body": {"error": {"message": "request too large"}}}]
    _ScriptedHandler.requests = []
    _, err = request_vision_highlights(frames, _settings(scripted_server))
    assert err == DEGRADABLE_ERROR
