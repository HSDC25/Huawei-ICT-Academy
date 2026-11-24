from __future__ import annotations

from pathlib import Path

from .config import Settings
from .models import AgentPlan, ExecutionResult, MediaInfo, Metrics, Stage
from .mpc import build_mpc_requests

_POSITION_LABELS = {
    "BottomRight": "右下角",
    "TopRight": "右上角",
    "BottomLeft": "左下角",
    "TopLeft": "左上角",
}


def _stage_detail(step_tool: str, params: dict, media: MediaInfo) -> str:
    if step_tool == "video.inspect":
        if media.probe_status == "ok" and media.duration_seconds:
            return f"{media.width or '?'}×{media.height or '?'} · {media.duration_seconds:g}s · {media.codec or 'video'}"
        return f"{media.size_mb:g} MB · 元数据未知，保留源参数"
    if step_tool == "mpc.transcode":
        return (
            f"H.264 / MP4 · 目标 ≤ {params.get('max_size_mb', 50):g} MB · "
            f"{params.get('resolution', 'source')}"
        )
    if step_tool == "mpc.watermark":
        return f"“{params.get('text', '')}” · {_POSITION_LABELS.get(params.get('position'), '右下角')}"
    if step_tool == "mpc.thumbnail":
        return f"按时间点生成 {params.get('count', 3)} 帧 JPG"
    if step_tool == "mpc.report":
        return "体积、压缩率、耗时与截图数量已汇总"
    return "已校验"


def _stage_duration(tool: str) -> int:
    return {
        "video.inspect": 360,
        "mpc.transcode": 2200,
        "mpc.watermark": 760,
        "mpc.thumbnail": 1080,
        "mpc.report": 520,
    }.get(tool, 600)


def build_execution(plan: AgentPlan, media: MediaInfo, config: Settings) -> ExecutionResult:
    stages = [
        Stage(
            id=step.id,
            tool=step.tool,
            title=step.title,
            detail=_stage_detail(step.tool, step.params, media),
            status="succeeded",
            duration_ms=_stage_duration(step.tool),
            params=step.params,
        )
        for step in plan.pipeline
    ]

    input_mb = media.size_mb if media.size_mb > 0 else 28.6
    transcode = next((step for step in plan.pipeline if step.tool == "mpc.transcode"), None)
    target_mb = float(transcode.params.get("max_size_mb", 50)) if transcode else None
    if transcode:
        if target_mb and input_mb > target_mb * 1.02:
            predicted = min(input_mb * 0.34, target_mb * 0.94)
        else:
            predicted = input_mb * 0.92
        output_mb = max(0.5, predicted)
    else:
        output_mb = input_mb
    compression = max(0.0, (1 - (output_mb / input_mb)) * 100) if input_mb else 0.0
    screenshot_count = sum(
        int(step.params.get("count", 0)) for step in plan.pipeline if step.tool == "mpc.thumbnail"
    )

    # 模拟执行的输出名不带品牌拼写：旧值是 `{stem}_yanlian.mp4`，在页面上会被当成
    # 真实产物名，和「中文名 + 时间戳」的命名口径打架（用户追问过"为什么还是 yanlian"）。
    stem = Path(media.filename).stem or "demo"
    output_filename = f"{stem}_演示.mp4"

    return ExecutionResult(
        mode="simulation",
        stages=stages,
        metrics=Metrics(
            input_size_mb=round(input_mb, 2),
            output_size_mb=round(output_mb, 2),
            compression_ratio=round(compression, 1),
            duration_seconds=media.duration_seconds,
            screenshot_count=screenshot_count,
            simulated_elapsed_seconds=round(sum(stage.duration_ms for stage in stages) / 1000, 1),
            target_size_mb=target_mb,
        ),
        output_filename=output_filename,
        mpc_requests=build_mpc_requests(plan, media, config),
        disclaimer=(
            "当前为演示执行：已完成意图解析、参数校验和 MPC 请求编排，但请求未发送到华为云；"
            "体积与耗时为基于源文件元数据的估算值，不代表真实媒体处理结果。"
        ),
    )