"""下载必须走同源地址，否则点"下载"会变成"离开网站"。

OBS 签名 URL 是跨域的，浏览器只对同源链接兑现 `<a download>`；跨域链接上
download 属性被忽略，点击变成当前页跳转 —— 于是页面的 beforeunload 守卫弹出
"是否离开该网站"，用户点取消什么也没下到，点确定则丢掉页面状态。

这里钉住三件事：结果里带同源 file_url、该地址能真的把文件流出来、前端优先用它。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.config import settings


def _ffmpeg() -> str:
    configured = str(getattr(settings, "ffmpeg_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffmpeg")
    if not found:
        pytest.skip("本机没有可用的 ffmpeg")
    return found


def _make_png(path: Path, color: str = "0x1A73E8") -> Path:
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi", "-i",
         f"color=c={color}:s=160x90:d=1", "-frames:v", "1", str(path)],
        check=True,
    )
    return path


@pytest.fixture()
def gif_result(monkeypatch, tmp_path: Path) -> dict:
    """跑一次 GIF 合成，拿到带 file_url 的响应。"""
    src_png = _make_png(tmp_path / "a.png")
    seq = iter([src_png, src_png])

    def fake_download(key, local_dir, bucket=None):
        d = Path(local_dir)
        d.mkdir(parents=True, exist_ok=True)
        if key.endswith("animation.gif"):
            out = d / "animation.gif"
            out.write_bytes(b"GIF89a-ticket-test")
            return out
        dst = d / f"src_{len(list(d.iterdir()))}.png"
        shutil.copy(next(seq, src_png), dst)
        return dst

    monkeypatch.setattr(main, "download_from_obs", fake_download)
    monkeypatch.setattr(main, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(main, "sign_url_autodelete", lambda *a, **k: "https://fake-obs/out")

    client = TestClient(main.app)
    resp = client.post(
        "/api/media/gif",
        json={"upload_ids": ["a" * 16, "b" * 16], "filenames": ["a.png", "b.png"],
              "fps": 2, "loop": 0, "max_length": 160},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_gif_result_carries_same_origin_url(gif_result: dict) -> None:
    file_url = gif_result.get("file_url") or ""
    assert file_url.startswith("/api/files/"), file_url
    # 跨域签名链接仍然保留，给 <img> 预览用（图片不受同源限制）
    assert gif_result.get("download_url", "").startswith("https://fake-obs/")


def test_ticket_url_streams_file_as_attachment(gif_result: dict) -> None:
    client = TestClient(main.app)
    resp = client.get(gif_result["file_url"])
    assert resp.status_code == 200, resp.text
    assert resp.content == b"GIF89a-ticket-test"
    disposition = resp.headers.get("content-disposition", "")
    assert "attachment" in disposition and "animation.gif" in disposition


def test_unknown_ticket_is_rejected() -> None:
    client = TestClient(main.app)
    resp = client.get("/api/files/deadbeefdeadbeef")
    assert resp.status_code in (403, 404), resp.text


def test_frontend_prefers_file_url() -> None:
    root = Path(__file__).resolve().parent.parent
    main_js = (root / "static" / "js" / "main.js").read_text(encoding="utf-8")
    transcode_js = (root / "static" / "js" / "transcode.js").read_text(encoding="utf-8")
    # GIF 下载卡
    assert "result.file_url || result.download_url" in main_js
    # 主产物与逐帧 ZIP
    assert "result.file_url || downloadUrl" in transcode_js
    assert "result.frames_zip_file_url || result.frames_zip_url" in transcode_js
    # 其余产物链接同样优先同源
    assert "a.file_url || a.download_url" in transcode_js
