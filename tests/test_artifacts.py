"""产物清单回归：转码/水印与逐帧不再互斥，产物全部可下载。"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app import transcode_service as ts


DEMO = Path(__file__).resolve().parent.parent / "static" / "demo.mp4"


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_transcode_and_frames_are_not_mutually_exclusive(monkeypatch):
    """计划里同时有 local.transcode 与 media.frames 时，视频与逐帧 ZIP 都必须产出。"""
    monkeypatch.setattr(
        ts,
        "download_from_obs",
        lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest)),
    )
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)

    plan = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {
                "tool": "local.transcode",
                "params": {"resolution": "480p", "container": "mp4", "codec": "h264"},
            },
            {"tool": "media.frames", "params": {"mode": "complete", "fmt": "png", "count": 0}},
            {"tool": "local.report", "params": {}},
        ]
    }
    media = {
        "filename": "demo.mp4",
        "duration_seconds": 5.0,
        "size_mb": 1.5,
        "width": 1280,
        "height": 720,
    }

    result = ts.transcode("test-upload", "demo.mp4", plan, media)

    assert result["status"] == "succeeded", result.get("error")
    assert result["download_url"]
    kinds = {a["kind"] for a in result["artifacts"]}
    assert "frames" in kinds, result["artifacts"]
    assert "report" in kinds, result["artifacts"]
    assert result["frames_zip_url"], "逐帧 ZIP 必须有独立下载链接"
    # 主输出仍是视频，ZIP 与报告在 artifacts 中，互斥已解除
    assert result["output_filename"].endswith(".mp4")


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_same_format_video_directly_outputs_source(monkeypatch):
    """同格式（h264→mp4，无其它诉求）应直接原样输出，不重新编码。"""
    monkeypatch.setattr(ts, "download_from_obs",
                        lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest)))
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)

    plan = {"pipeline": [
        {"tool": "video.inspect", "params": {}},
        {"tool": "local.transcode", "params": {"format": "mp4", "container": "mp4", "codec": "h264"}},
    ]}
    media = {"filename": "demo.mp4", "duration_seconds": 5.0, "size_mb": 1.5,
             "width": 1280, "height": 720}
    result = ts.transcode("test-upload", "demo.mp4", plan, media)

    assert result["status"] == "succeeded", result.get("error")
    assert result.get("same_format_direct") is True, result
    assert result["output_filename"].endswith(".mp4")
    # 未重编码：压缩率为 0，输出体积≈源体积
    assert abs(float(result["output_size_mb"]) - 1.5) < 0.01


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_codec_change_forces_encode(monkeypatch):
    """显式换编码器诉求（这里通过 max_size 之外的方式不容易造 av1 源，改用有水印诉求验证会编码）——
    核心断言：有水印时必须走编码分支，不会被同格式直出短路。"""
    monkeypatch.setattr(ts, "download_from_obs",
                        lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest)))
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)

    plan = {"pipeline": [
        {"tool": "video.inspect", "params": {}},
        {"tool": "local.transcode", "params": {"format": "mp4", "container": "mp4", "codec": "h264"}},
        {"tool": "local.watermark", "params": {"text": "test", "position": "BottomRight", "style": "text"}},
    ]}
    media = {"filename": "demo.mp4", "duration_seconds": 3.0, "size_mb": 1.5,
             "width": 1280, "height": 720}
    result = ts.transcode("test-upload2", "demo.mp4", plan, media)
    assert result["status"] == "succeeded", result.get("error")
    assert not result.get("same_format_direct"), "有水印时不应走同格式直出"


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_container_change_without_codec_remuxes(monkeypatch):
    """只换容器、未要求换编码器 → 流拷贝(remux)，不重编码。"""
    def _dl(key, dest, bucket=None):
        d = Path(dest); d.mkdir(parents=True, exist_ok=True)
        f = d / DEMO.name; shutil.copy(DEMO, f); return f
    monkeypatch.setattr(ts, "download_from_obs", _dl)
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)
    plan = {"pipeline": [
        {"tool": "video.inspect", "params": {}},
        {"tool": "local.transcode", "params": {"format": "mkv", "container": "mkv"}},
    ]}
    media = {"filename": "demo.mp4", "duration_seconds": 5.0, "size_mb": 1.5,
             "width": 1280, "height": 720}
    result = ts.transcode("test-upload3", "demo.mp4", plan, media)
    assert result["status"] == "succeeded", result.get("error")
    assert result.get("remuxed") is True, result
    assert not result.get("same_format_direct")
    assert result["output_filename"].endswith(".mkv")
