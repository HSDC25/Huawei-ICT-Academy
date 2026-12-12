"""精彩片段：推荐理由要落到结果与产物，识别失败要明确"未生成"。"""
from __future__ import annotations

import shutil
import zipfile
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
    return {"title": "精彩片段", "pipeline": [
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
def test_highlight_bundle_zip_has_all_segments_and_note(local_obs, monkeypatch) -> None:
    """精彩片段多段必须打包成一个 zip 主产物，包内含全部片段与时间段/理由说明。"""
    import app.llm as llm

    monkeypatch.setattr(llm, "request_vision_highlights", lambda *a, **k: ([
        {"start": 0.5, "end": 2.0, "reason": "动作最密集"},
        {"start": 2.5, "end": 4.0, "reason": "画面最有冲击力"},
    ], ""))

    # 临时目录在 transcode() 返回后会被清理，必须在上传回调里趁文件还在读包内容。
    captured: dict[str, tuple[list[str], str]] = {}
    _orig = ts.upload_to_obs

    def _capture(path, *a, **k):
        p = Path(path)
        if p.suffix == ".zip" and p.name.startswith("精彩片段"):
            with zipfile.ZipFile(p) as zf:
                names = zf.namelist()
                txts = [n for n in names if n.endswith(".txt")]
                text = zf.read(txts[0]).decode("utf-8") if txts else ""
                captured[p.name] = (names, text)
        return _orig(path, *a, **k)

    monkeypatch.setattr(ts, "upload_to_obs", _capture)

    result = ts.transcode("hl-zip", "demo.mp4", _plan(), dict(MEDIA))
    assert result["status"] == "succeeded", result.get("error")
    assert result["output_filename"].endswith(".zip"), result["output_filename"]
    bundle = result["highlight_bundle"]
    assert bundle["segment_count"] == 2

    # 主产物 zip 确实被上传，且包内 = 2 段 mp4 + 1 份说明
    assert result["output_filename"] in captured, captured
    names, text = captured[result["output_filename"]]
    mp4s = [n for n in names if n.endswith(".mp4")]
    notes = [n for n in names if n.endswith(".txt")]
    assert len(mp4s) == 2, names
    assert len(notes) == 1, names
    assert "共裁剪 2 段" in text, text
    assert "0.5-2.0 秒" in text and "动作最密集" in text, text
    assert "2.5-4.0 秒" in text and "画面最有冲击力" in text, text


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_highlight_failure_is_explicit(local_obs, monkeypatch) -> None:
    import app.llm as llm

    monkeypatch.setattr(llm, "request_vision_highlights", lambda *a, **k: ([], "视觉模型超时"))

    result = ts.transcode("hl-up2", "demo.mp4", _plan(), dict(MEDIA))
    assert result["highlight_generated"] is False
    assert any("未生成精彩片段" in w for w in result.get("warnings") or []), result.get("warnings")
    # 只要求了精彩片段、它又没生成：成品只是把源文件原样递回去，不能报成功。
    assert result["status"] == "failed", result
    assert "未生成精彩片段" in (result.get("error") or ""), result.get("error")
    assert result.get("skipped_steps"), result
