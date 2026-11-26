"""多图合成 GIF：接口顺序语义 + 前端多选接线。

后端 `/api/media/gif` 早就支持 `upload_ids[]`，但页面上既没有多选也没有任何
调用点，用户无法把「一堆图片 → 一段 GIF」这件事做出来。这里把两端都钉住：
接口按数组顺序出帧，前端必须走多选 + 胶片带 + 该接口。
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


def _make_png(path: Path, color: str, size: str = "160x90") -> Path:
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi", "-i",
         f"color=c={color}:s={size}:d=1", "-frames:v", "1", str(path)],
        check=True,
    )
    return path


@pytest.fixture()
def pngs(tmp_path: Path) -> list[Path]:
    return [
        _make_png(tmp_path / "a.png", "0x1A73E8"),
        _make_png(tmp_path / "b.png", "0xD6604A"),
        _make_png(tmp_path / "c.png", "0x2E7D32"),
    ]


def test_gif_endpoint_merges_images_in_order(monkeypatch, pngs: list[Path]) -> None:
    """按 upload_ids 顺序合成：3 张图 → 3 帧 GIF，产物有下载链接。"""
    seq = iter(pngs)

    def fake_download(key, local_dir, bucket=None):
        d = Path(local_dir)
        d.mkdir(parents=True, exist_ok=True)
        src = next(seq, pngs[0])
        dst = d / f"src_{len(list(d.glob('*.png')))}.png"
        shutil.copy(src, dst)
        return dst

    uploaded: list[str] = []

    def fake_upload(path, key, bucket=None):
        uploaded.append(key)
        return True

    monkeypatch.setattr(main, "download_from_obs", fake_download)
    monkeypatch.setattr(main, "upload_to_obs", fake_upload)
    monkeypatch.setattr(main, "sign_url_autodelete", lambda *a, **k: "https://fake/animation.gif")

    client = TestClient(main.app)
    resp = client.post(
        "/api/media/gif",
        json={
            "upload_ids": ["a" * 16, "b" * 16, "c" * 16],
            "filenames": ["a.png", "b.png", "c.png"],
            "fps": 2,
            "loop": 0,
            "max_length": 160,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["frames"] == 3, body
    assert body["download_url"] == "https://fake/animation.gif"
    assert body["width"] and body["height"]
    # GIF 落在成品桶
    assert any(key.endswith("animation.gif") for key in uploaded), uploaded


def test_gif_endpoint_rejects_missing_image(monkeypatch) -> None:
    monkeypatch.setattr(main, "download_from_obs", lambda *a, **k: None)
    monkeypatch.setattr(main, "upload_to_obs", lambda *a, **k: True)
    client = TestClient(main.app)
    resp = client.post(
        "/api/media/gif",
        json={"upload_ids": ["d" * 16, "e" * 16], "filenames": ["x.png", "y.png"]},
    )
    assert resp.status_code == 404
    assert "第 1 张图片" in resp.json()["detail"]


def test_asset_uploads_do_not_consume_job_quota(monkeypatch) -> None:
    """上传与图片处理共用一个桶，不能吃掉作业桶（6/min）的额度。

    多图合成 GIF 一次要 init+complete 共 2N 个上传请求，若和 /api/media/gif
    共用同一个滑动窗口，GIF 那一步必然 429（6 张图实测复现）。
    这里不调阈值，直接打到默认配置：上传桶 180/min、作业桶 6/min。
    """
    monkeypatch.setattr(main, "download_from_obs", lambda *a, **k: None)
    monkeypatch.setattr(main, "upload_to_obs", lambda *a, **k: True)
    main.planner_limiter._hits.clear()

    client = TestClient(main.app)
    # 8 次上传初始化：已超过作业桶的 6/min，但都该放行（素材桶 180/min）
    for index in range(8):
        resp = client.post(
            "/api/uploads/init",
            json={"filename": f"{index}.png", "size_bytes": 8, "content_type": "image/png"},
        )
        assert resp.status_code == 200, f"第 {index + 1} 次上传失败：{resp.status_code} {resp.text}"

    # 紧接着合成 GIF：业务上会 404（桩里下载不到图），但必须不是 429
    gif = client.post(
        "/api/media/gif",
        json={"upload_ids": ["a" * 16], "filenames": ["a.png"]},
    )
    assert gif.status_code != 429, f"上传把 GIF 的额度挤掉了：{gif.text}"
    main.planner_limiter._hits.clear()
    main.upload_records.clear()


def test_frontend_wires_multi_select_to_gif() -> None:
    """前端必须：input 可多选、有 handleFiles 分流、有胶片带、真的调 /api/media/gif。"""
    root = Path(__file__).resolve().parent.parent
    index = (root / "static" / "index.html").read_text(encoding="utf-8")
    main_js = (root / "static" / "js" / "main.js").read_text(encoding="utf-8")
    core_js = (root / "static" / "js" / "core.js").read_text(encoding="utf-8")

    assert 'id="fileInput"' in index
    assert "multiple" in index.split('id="fileInput"')[1].split(">")[0], "文件选择器未开启多选"
    assert 'id="frameStrip"' in index and 'id="frameBuildButton"' in index, "缺少多图胶片带"

    assert "function handleFiles" in main_js, "缺少多选分流入口"
    assert "function addImageFiles" in main_js and "function runQueueUploads" in main_js
    assert "function buildGif" in main_js, "缺少合成 GIF 动作"
    assert "/api/media/gif" in main_js, "前端没有调用 GIF 接口"
    # 顺序即帧顺序：移动/删除必须存在
    assert "function moveFrame" in main_js and "function removeFrame" in main_js
    # 视频 + 图片可以一起选：图片作为水印素材并行上传
    assert "视频 + 图片一起选" in main_js
    assert "selectWatermarkAsset(images[0])" in main_js
    assert "wmAssetUploading" in main_js, "水印素材上传缺少并发保护"
    assert "imageQueue" in core_js and "gifBusy" in core_js, "state 缺少多图字段"
