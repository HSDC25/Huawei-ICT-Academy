"""回归：过期的"未上传源视频"提示不能出现在已执行成功的结果里。

线上现象（2026-11-30）：用户用示例素材生成了裁剪/精彩片段计划，计划里因此
写入"当前未上传源视频"。随后上传视频并执行成功，结果说明却仍显示这句
矛盾的提示。根因有两处：

1. normalize_plan 把 candidate.warnings 原样保留，且 fallback 用默认
   kind="sample" 重算时又生成一次；
2. 前端精彩片段免责声明是动态插入的，resetTranscode 没清掉，导致普通转码
   任务也显示精彩片段专属声明。

本文件锁定这两条修复，避免再次回退。
"""

from __future__ import annotations

from pathlib import Path

from app.models import MediaInfo
from app.planner import _is_stale_upload_warning, normalize_plan

ROOT = Path(__file__).resolve().parent.parent
TRANSCODE_JS = (ROOT / "static" / "js" / "transcode.js").read_text(encoding="utf-8")

STALE = "当前未上传源视频，裁剪需要已上传的视频。"
KEEP = "护画质档在 1600×900 以下抗压缩较弱。"


def _clip_plan(warnings: list[str]) -> dict:
    return {
        "title": "智能精彩片段裁剪",
        "pipeline": [
            {"tool": "video.inspect", "title": "读取源视频", "params": {}},
            {"tool": "media.highlight", "title": "识别精彩片段并裁剪",
             "params": {"interval": 10, "top_k": 2}},
            {"tool": "local.report", "title": "生成报告", "params": {}},
        ],
        "warnings": warnings,
    }


def test_stale_upload_warning_matcher() -> None:
    assert _is_stale_upload_warning(STALE)
    assert _is_stale_upload_warning("当前未上传源视频，需要先上传。")
    assert _is_stale_upload_warning("当前未上传源视频，使用示例素材元数据；真实转码需要已上传的视频。")
    assert not _is_stale_upload_warning(KEEP)


def test_uploaded_media_drops_stale_warning() -> None:
    """执行阶段：有 upload_id 且非 sample → 过期的未上传提示必须消失。"""
    media = MediaInfo(kind="upload", upload_id="up-123", duration_seconds=60)
    plan = normalize_plan(_clip_plan([STALE, KEEP]), "智能识别精彩片段并裁剪", media, mode="local")
    assert all("未上传源视频" not in w for w in plan.warnings), plan.warnings
    assert any("护画质档" in w for w in plan.warnings), plan.warnings


def test_sample_media_keeps_upload_hint() -> None:
    """计划阶段：示例素材仍需保留提示，告诉用户真实执行前要上传。"""
    media = MediaInfo(kind="sample", duration_seconds=20)
    plan = normalize_plan(_clip_plan([STALE]), "智能识别精彩片段并裁剪", media, mode="local")
    assert any("未上传" in w for w in plan.warnings), plan.warnings


def test_highlight_disclaimer_is_cleared_on_reset_and_each_run() -> None:
    """非精彩片段任务开始前必须清掉上一条精彩片段任务插入的免责声明。"""
    assert "function clearHighlightDisclaimer()" in TRANSCODE_JS
    assert 'querySelector(".transcode-disclaimer")' in TRANSCODE_JS
    # resetTranscode() 与 runTranscode() 两处都要调用，缺一不可：
    # 直接点「重新转码」不会走 resetTranscode。
    reset_block = TRANSCODE_JS.split("export function resetTranscode()")[1].split("export function")[0]
    assert "clearHighlightDisclaimer();" in reset_block
    run_block = TRANSCODE_JS.split("export async function runTranscode()")[1][:2500]
    assert "clearHighlightDisclaimer();" in run_block
