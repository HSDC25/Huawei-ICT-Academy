"""独立图片缩放功能单测（resize_image 函数 + /api/image/resize 端点）。"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.transcode_service import probe_metadata, resize_image


SAMPLE_PNG = Path("/tmp/wm_test/logo.png")  # 120x40；CI 无此文件时跳过


def _sample() -> Path:
    if not SAMPLE_PNG.exists():
        pytest.skip("本地测试图片不存在")
    return SAMPLE_PNG


def test_resize_by_width_keeps_aspect(tmp_path: Path) -> None:
    out = tmp_path / "w.png"
    info = resize_image(_sample(), out, width=240)
    assert "error" not in info, info
    assert info["width"] == 240
    assert info["height"] == 80  # 120x40 → 240x80


def test_resize_by_percent(tmp_path: Path) -> None:
    out = tmp_path / "p.png"
    info = resize_image(_sample(), out, percent=50)
    assert "error" not in info
    assert info["width"] == 60 and info["height"] == 20


def test_resize_by_max_length(tmp_path: Path) -> None:
    out = tmp_path / "m.png"
    info = resize_image(_sample(), out, max_length=60)
    assert "error" not in info
    assert info["width"] == 60 and info["height"] == 20


def test_resize_no_size_returns_error(tmp_path: Path) -> None:
    info = resize_image(_sample(), tmp_path / "x.png")
    assert "error" in info


def test_resize_api_endpoint(monkeypatch, tmp_path: Path) -> None:
    src = _sample()

    def fake_download(key, local_dir, bucket=None):
        d = Path(local_dir); d.mkdir(parents=True, exist_ok=True)
        dst = d / "image.png"; shutil.copy(src, dst); return dst

    monkeypatch.setattr(main, "download_from_obs", fake_download)
    monkeypatch.setattr(main, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(main, "sign_url_autodelete", lambda *a, **k: "http://local/mock")

    client = TestClient(main.app)
    resp = client.post(
        "/api/image/resize",
        headers={"Authorization": "Bearer 13dc85f34171f6c3ba2fbe931d19b6f719efcc4e9bb2046e"},
        json={"upload_id": "i" * 16, "filename": "logo.png", "width": 240, "fmt": "png"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["width"] == 240 and body["height"] == 80
    assert body["format"] == "png"
    assert "download_url" in body


def test_resize_api_requires_size(monkeypatch) -> None:
    client = TestClient(main.app)
    resp = client.post(
        "/api/image/resize",
        headers={"Authorization": "Bearer 13dc85f34171f6c3ba2fbe931d19b6f719efcc4e9bb2046e"},
        json={"upload_id": "i" * 16, "filename": "logo.png"},
    )
    assert resp.status_code == 400
