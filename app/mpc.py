from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from .config import Settings
from .models import AgentPlan, MediaInfo


def _screenshot_dots(count: int, duration: float | None) -> list[int]:
    duration_seconds = max(3.0, duration or 18.0)
    if count <= 1:
        return [max(1, round(duration_seconds * 0.42))]
    points = {
        max(1, min(int(duration_seconds) - 1, round(duration_seconds * (index + 1) / (count + 1))))
        for index in range(count)
    }
    return sorted(points)


def _source_object(media: MediaInfo) -> str:
    filename = Path(media.filename).name or "source.mp4"
    folder = media.upload_id or "demo"
    return f"input/{folder}/{filename}"


def _output_object(media: MediaInfo) -> str:
    folder = media.upload_id or "demo"
    return f"output/{folder}/"


def build_mpc_requests(plan: AgentPlan, media: MediaInfo, config: Settings) -> list[dict[str, Any]]:
    """生成 MPC 请求预览；不发送请求，也不包含任何真实凭证。"""
    by_tool = {step.tool: step for step in plan.pipeline}
    transcode = by_tool.get("mpc.transcode")
    watermark = by_tool.get("mpc.watermark")
    thumbnail = by_tool.get("mpc.thumbnail")
    if not transcode and not thumbnail:
        return []

    endpoint = config.mpc_endpoint or "{MPC_ENDPOINT}"
    project = config.mpc_project_id or "{PROJECT_ID}"
    bucket = config.obs_bucket or "{OBS_BUCKET}"
    location = config.obs_location or config.mpc_region
    source_object = _source_object(media)
    output_object = _output_object(media)
    requests: list[dict[str, Any]] = []

    if transcode:
        template = config.mpc_trans_template_id or "{TRANS_TEMPLATE_ID}"
        template_value: int | str = int(template) if str(template).isdigit() else template
        body: dict[str, Any] = {
            "input": {"bucket": bucket, "location": location, "object": source_object},
            "output": {"bucket": bucket, "location": location, "object": output_object},
            "trans_template_id": [template_value],
        }
        if watermark:
            text = str(watermark.params.get("text", "靠谱工坊"))
            text_b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
            body["watermarks"] = [
                {
                    "text_context": text_b64,
                    "text_watermark": {
                        "referpos": watermark.params.get("position", "BottomRight"),
                        "dx": "24",
                        "dy": "24",
                        "timeline_start": "0",
                        "timeline_duration": "ToEND",
                    },
                }
            ]
        requests.append(
            {
                "name": "创建 MPC 转码任务",
                "method": "POST",
                "url": f"https://{endpoint}/v1/{project}/transcodings",
                "headers": {
                    "X-Auth-Token": "<IAM_TOKEN>",
                    "Content-Type": "application/json",
                },
                "body": body,
                "note": "转码与文字水印合并下发；源文件必须位于同区域已授权 OBS 桶。",
            }
        )

    if thumbnail:
        count = int(thumbnail.params.get("count", 3))
        dots = _screenshot_dots(count, media.duration_seconds)
        requests.append(
            {
                "name": "创建 MPC 截图任务",
                "method": "POST",
                "url": f"https://{endpoint}/v1/{project}/thumbnails",
                "headers": {
                    "X-Auth-Token": "<IAM_TOKEN>",
                    "Content-Type": "application/json",
                },
                "body": {
                    "input": {"bucket": bucket, "location": location, "object": source_object},
                    "output": {
                        "bucket": bucket,
                        "location": location,
                        "object": f"{output_object}frames/",
                    },
                    "tar": 1,
                    "sync": 0,
                    "thumbnail_para": {
                        "type": "DOTS",
                        "dots": dots,
                        "format": 1,
                        "max_length": int(thumbnail.params.get("max_length", 960)),
                    },
                },
                "note": "异步 DOTS 截图，最多 10 个时间点；当前计划最多 6 帧。",
            }
        )

    return requests