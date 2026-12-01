from __future__ import annotations

import asyncio
import base64
import json

from app.config import Settings, settings
from app.executor import build_execution
from app.fallback import build_fallback_plan
from app.llm import request_maas_plan
from app.models import MediaInfo
from app.mpc import build_mpc_requests
from app.planner import normalize_plan


def media(size_mb: float = 86.0) -> MediaInfo:
    return MediaInfo(
        kind="upload",
        upload_id="testupload",
        filename="clip.mp4",
        size_mb=size_mb,
        duration_seconds=24.0,
        width=1920,
        height=1080,
        codec="h264",
        preview_url="/api/uploads/testupload/content",
        probe_status="ok",
    )


def test_chinese_wechat_request_builds_expected_pipeline() -> None:
    plan = build_fallback_plan("压到 50MB 发微信，右下角加 BUKAOPU 水印，截 3 帧封面", media())
    assert [step.tool for step in plan.pipeline] == [
        "video.inspect",
        "mpc.transcode",
        "mpc.watermark",
        "mpc.thumbnail",
        "mpc.report",
    ]
    assert plan.pipeline[1].params["max_size_mb"] == 50
    assert plan.pipeline[2].params["text"] == "BUKAOPU"
    assert plan.pipeline[2].params["position"] == "BottomRight"
    assert plan.pipeline[3].params["count"] == 3
    assert plan.confidence >= 0.8


def test_watermark_only_still_requires_transcode() -> None:
    plan = build_fallback_plan("在右上角加“不靠谱队”文字水印", media())
    tools = [step.tool for step in plan.pipeline]
    assert "mpc.transcode" in tools
    assert "mpc.watermark" in tools
    assert tools.index("mpc.transcode") < tools.index("mpc.watermark")


def test_local_fallback_uses_local_tools_and_documents_server_architecture() -> None:
    """local 模式使用 local.* 工具，并说明服务端 FFmpeg + OBS 架构。"""
    plan = build_fallback_plan("压到 50MB，右下角加 BUKAOPU 水印，截 3 帧封面", media(), mode="local")
    tools = [step.tool for step in plan.pipeline]
    assert tools == [
        "video.inspect",
        "local.transcode",
        "local.watermark",
        "local.thumbnail",
        "local.report",
    ]
    assert all(not tool.startswith("mpc.") for tool in tools)
    # assumptions 描述服务端 FFmpeg + OBS 架构
    assert any("OBS" in item or "服务端" in item for item in plan.assumptions)
    assert "服务端" in plan.summary or "FFmpeg" in plan.summary


def test_local_plan_normalization_rejects_mpc_tool() -> None:
    raw = {
        "pipeline": [
            {"tool": "video.inspect", "title": "读取", "description": "", "params": {}},
            {"tool": "mpc.transcode", "title": "越权", "description": "", "params": {}},
            {"tool": "local.thumbnail", "title": "截图", "description": "", "params": {"count": 2}},
            {"tool": "local.report", "title": "报告", "description": "", "params": {}},
        ],
        "warnings": [],
        "assumptions": [],
        "confidence": 0.8,
    }
    plan = normalize_plan(raw, "截 2 帧", media(), mode="local")
    assert all(not step.tool.startswith("mpc.") for step in plan.pipeline)
    assert any(step.tool == "local.thumbnail" for step in plan.pipeline)


def test_chinese_frame_count_and_low_target_warning() -> None:
    plan = build_fallback_plan("压到 3MB，截四帧封面", media())
    assert plan.pipeline[-2].params["count"] == 4
    assert any("目标体积小于 5 MB" in warning for warning in plan.warnings)


def test_normalize_rejects_unknown_tool_and_clamps_values() -> None:
    raw = {
        "title": "危险计划",
        "summary": "试图越过工具白名单",
        "confidence": 3,
        "pipeline": [
            {"tool": "video.inspect", "title": "读取", "description": "", "params": {}},
            {
                "tool": "shell.exec",
                "title": "rm -rf",
                "description": "not allowed",
                "params": {"command": "whoami"},
            },
            {
                "tool": "mpc.thumbnail",
                "title": "截图",
                "description": "截图",
                "params": {"count": 99, "max_length": 99999},
            },
            {"tool": "mpc.report", "title": "报告", "description": "", "params": {}},
        ],
        "warnings": ["测试边界"],
        "assumptions": [],
    }
    plan = normalize_plan(raw, "截很多帧", media())
    tools = [step.tool for step in plan.pipeline]
    assert "shell.exec" not in tools
    thumbnail = next(step for step in plan.pipeline if step.tool == "mpc.thumbnail")
    # count 上限已从 6 放宽到 120（支持逐帧截图场景）
    assert thumbnail.params["count"] == 99
    assert thumbnail.params["max_length"] == 4096
    assert plan.confidence == 1


def test_mpc_preview_has_transcode_watermark_and_thumbnails() -> None:
    plan = build_fallback_plan("压到 50MB，右下角加 BUKAOPU 水印，截 3 帧封面", media())
    requests = build_mpc_requests(plan, media(), settings)
    assert len(requests) == 2
    transcode = requests[0]
    assert "/transcodings" in transcode["url"]
    assert transcode["headers"]["X-Auth-Token"] == "<IAM_TOKEN>"
    text = transcode["body"]["watermarks"][0]["text_context"]
    assert base64.b64decode(text).decode("utf-8") == "BUKAOPU"
    thumbnail = requests[1]
    assert "/thumbnails" in thumbnail["url"]
    assert thumbnail["body"]["thumbnail_para"]["type"] == "DOTS"
    assert len(thumbnail["body"]["thumbnail_para"]["dots"]) == 3


def test_execution_metrics_are_clearly_simulated() -> None:
    plan = build_fallback_plan("压到 30MB，截 3 帧封面", media(80))
    result = build_execution(plan, media(80), settings)
    assert result.mode == "simulation"
    assert "未发送到华为云" in result.disclaimer
    assert result.metrics.output_size_mb < 80
    assert result.metrics.screenshot_count == 3
    assert len(result.stages) == len(plan.pipeline)


def test_maas_openai_request_is_correctly_shaped(monkeypatch) -> None:
    seen = {}
    plan_payload = {
        "title": "MaaS 计划",
        "summary": "模型返回了受约束计划",
        "preset": "wechat",
        "confidence": 0.93,
        "pipeline": [
            {"tool": "video.inspect", "title": "读取素材", "description": "读取", "params": {}},
            {
                "tool": "mpc.transcode",
                "title": "转码",
                "description": "压缩",
                "params": {"max_size_mb": 50, "resolution": "source"},
            },
            {
                "tool": "mpc.thumbnail",
                "title": "截图",
                "description": "截三帧",
                "params": {"count": 3},
            },
            {"tool": "mpc.report", "title": "报告", "description": "汇总", "params": {}},
        ],
        "warnings": [],
        "assumptions": [],
    }

    class FakeResponse:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": json.dumps(plan_payload, ensure_ascii=False)}}]}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, url, headers, json, **kwargs):
            seen["url"] = url
            seen["headers"] = headers
            seen["payload"] = json
            return FakeResponse()

    monkeypatch.setattr("app.llm.httpx.AsyncClient", FakeClient)
    configured = Settings(llm_api_key="test-key", llm_base_url="https://example.test/openai/v1")
    plan, reason = asyncio.run(request_maas_plan("压到50MB并截3帧", media(), configured))

    assert reason is None
    assert seen["url"] == "https://example.test/openai/v1/chat/completions"
    assert seen["headers"]["Authorization"] == "Bearer test-key"
    assert seen["payload"]["model"] == configured.llm_model
    assert plan is not None and plan.title == "MaaS 计划"
    assert [step.tool for step in plan.pipeline][-2] == "mpc.thumbnail"


def test_maas_invalid_json_falls_back_without_leaking_details(monkeypatch) -> None:
    class FakeResponse:
        status_code = 200

        def json(self):
            return {"choices": [{"message": {"content": "not json"}}]}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def post(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr("app.llm.httpx.AsyncClient", FakeClient)
    configured = Settings(llm_api_key="test-key")
    plan, reason = asyncio.run(request_maas_plan("截 2 帧", media(), configured))
    assert plan is None
    assert "返回内容不是有效 JSON" in reason and "已回退规则引擎" in reason
    assert "test-key" not in reason
