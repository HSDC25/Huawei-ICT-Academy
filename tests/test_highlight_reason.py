"""高光片段：推荐理由要落到结果与产物，识别失败要明确"未生成"。"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app import transcode_service as ts

DEMO = Path(__file__).resolve().parent.parent / "static" / "demo.mp4"
MEDIA = {"filename": "demo.mp4", "duration_seconds": 5.0, "size_mb": 1.5,
         "width": 1280, "height": 720}


@pytest.fixture()
def local_obs(monkeypatch):
    monkeypatch.setattr(ts, "download_from_obs",
                        lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest)))
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)


def _plan(top_k: int = 2) -> dict:
    return {"title": "高光", "pipeline": [
        {"tool": "video.inspect", "params": {}},
        {"tool": "media.highlight", "params": {"interval": 2, "top_k": top_k}},
        {"tool": "local.report", "params": {}},
    ]}


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_highlight_keeps_reason(local_obs, monkeypatch) -> None:
    import app.llm as llm

    monkeypatch.setattr(llm, "request_vision_highlights", lambda *a, **k: ([
        {"start": 0.5, "end": 2.0, "reason": "动作最密集"},
        {"start": 2.5, "end": 4.0, "reason": "画面最有冲击力"},
    ], ""))

    result = ts.transcode("hl-up", "demo.mp4", _plan(), dict(MEDIA))
    assert result["status"] == "succeeded", result.get("error")
    assert result["highlight_generated"] is True
    assert result["highlight"]["reason"] == "动作最密集"
    assert result["highlight_segments"][1]["reason"] == "画面最有冲击力"
    seg_artifacts = [a for a in result["artifacts"] if a["kind"] == "highlight"]
    assert seg_artifacts, result["artifacts"]
    assert seg_artifacts[0]["reason"] == "画面最有冲击力"


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_highlight_failure_is_explicit(local_obs, monkeypatch) -> None:
    import app.llm as llm

    monkeypatch.setattr(llm, "request_vision_highlights", lambda *a, **k: ([], "视觉模型超时"))

    result = ts.transcode("hl-up2", "demo.mp4", _plan(), dict(MEDIA))
    assert result["highlight_generated"] is False
    assert any("未生成高光片段" in w for w in result.get("warnings") or []), result.get("warnings")
