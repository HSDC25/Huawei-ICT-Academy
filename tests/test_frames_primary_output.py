"""纯图片/动图任务的主产物回归。

背景（2026-11-21 用户报障）：只要求逐帧截图的任务，页面却出现一个
"下载水印视频"按钮，点开是原视频——既没有水印，也没有任何视频产物需求。
根因是后端把「未重编码」时的源文件当成主输出再签了一次 URL，
前端据此判定主产物是视频，又把按钮文案硬写成"水印视频"。
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app import transcode_service as ts


DEMO = Path(__file__).resolve().parent.parent / "static" / "demo.mp4"


def _patch_obs(monkeypatch) -> None:
    monkeypatch.setattr(
        ts,
        "download_from_obs",
        lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest)),
    )
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)


MEDIA = {
    "filename": "demo.mp4",
    "duration_seconds": 5.0,
    "size_mb": 1.5,
    "width": 1280,
    "height": 720,
}


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_pure_frames_primary_output_is_zip_not_source_video(monkeypatch):
    """纯逐帧：主产物必须是逐帧 ZIP，不能把源视频当输出。"""
    _patch_obs(monkeypatch)

    plan = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {"tool": "media.frames", "params": {"mode": "count", "fmt": "png", "count": 3}},
            {"tool": "local.report", "params": {}},
        ]
    }

    result = ts.transcode("test-upload", "demo.mp4", plan, MEDIA)

    assert result["status"] == "succeeded", result.get("error")
    assert result["output_filename"].endswith("_frames.zip"), result["output_filename"]
    assert result["frames_zip_url"], "逐帧 ZIP 必须有下载链接"
    # 主下载即 ZIP，不再额外给源视频签名
    assert result["download_url"] == result["frames_zip_url"]
    assert not result["output_filename"].endswith(".mp4")


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_pure_frames_do_not_report_watermark(monkeypatch):
    """纯逐帧不含水印步骤时，结果里不能出现 watermark_text（前端据此判断是否显示水印按钮）。"""
    _patch_obs(monkeypatch)

    plan = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {"tool": "media.frames", "params": {"mode": "count", "fmt": "png", "count": 2}},
            {"tool": "local.report", "params": {}},
        ]
    }

    result = ts.transcode("test-upload", "demo.mp4", plan, MEDIA)

    assert result["status"] == "succeeded", result.get("error")
    assert not str(result.get("watermark_text") or "").strip()
