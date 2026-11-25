"""GIF 合成/逐帧、视频裁剪、时间解析 单测。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.config import settings
from app.fallback import _extract_clip_range
from app.transcode_service import (
    _image_pattern,
    _shot_vf,
    build_gif,
    clip_video,
    extract_gif_frames,
)


@pytest.fixture(scope="module")
def src_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """现场生成测试视频，不依赖 /tmp/wm_test 这种外部约定路径。

    mpeg4 是各发行版 ffmpeg 静态构建都带的编码器，比 libx264 更保险。
    """
    d = tmp_path_factory.mktemp("src")
    p = d / "src.mp4"
    subprocess.run([settings.ffmpeg_path, "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=320x180:r=25:d=3", "-c:v", "mpeg4",
                    "-pix_fmt", "yuv420p", str(p)], capture_output=True)
    if not p.exists() or p.stat().st_size == 0:
        pytest.skip("无法用 lavfi 生成测试视频")
    return p


@pytest.fixture(scope="module")
def hdr_video(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """8bit HLG 样片：只带色彩标签、不依赖 10bit 编码器。

    8bit HLG 在真实片源里存在，zscale 同样能处理，所以用它测色彩链路最省依赖。
    注意不能拿"无标签的 SDR"冒充 HDR——zimg 会报 no path between colorspaces，
    那是非法输入，不是需要兼容的场景。
    """
    d = tmp_path_factory.mktemp("hdr")
    p = d / "hdr8.mp4"
    subprocess.run([settings.ffmpeg_path, "-y", "-f", "lavfi", "-i",
                    "testsrc2=s=320x180:r=25:d=3", "-vf",
                    "setparams=color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc",
                    "-c:v", "mpeg4", "-pix_fmt", "yuv420p", str(p)], capture_output=True)
    if not p.exists() or p.stat().st_size == 0:
        pytest.skip("无法用 lavfi 生成 HLG 样片")
    return p


def _make_images(d: Path, n: int = 3) -> list[Path]:
    d.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(n):
        p = d / f"{i:05d}.png"
        subprocess.run([settings.ffmpeg_path, "-y", "-f", "lavfi", "-i",
                        f"color=c=0x{(0x1A73E8 + i * 0x222222):06X}:s=160x90:d=1",
                        "-frames:v", "1", str(p)], capture_output=True)
        paths.append(p)
    return paths


def test_clip_range_parser() -> None:
    assert _extract_clip_range("裁剪第10到第25秒") == (10.0, 25.0)
    assert _extract_clip_range("剪出 5-12 秒的片段") == (5.0, 12.0)
    assert _extract_clip_range("截取 00:10-00:25 这段") == (10.0, 25.0)
    assert _extract_clip_range("裁剪：从第30秒开始持续10秒") == (30.0, 40.0)
    assert _extract_clip_range("从开头5秒到结尾2秒裁剪", 100) == (5.0, 98.0)
    assert _extract_clip_range("压到50MB发微信") is None


def test_build_gif_and_extract_frames(tmp_path: Path) -> None:
    imgs = _make_images(tmp_path / "in")
    gif = tmp_path / "out.gif"
    r = build_gif(imgs, gif, fps=2, max_length=160)
    assert "error" not in r, r
    assert gif.exists() and gif.stat().st_size > 0
    fd = tmp_path / "frames"
    fr = extract_gif_frames(gif, fd)
    assert "error" not in fr, fr
    assert fr["frames"] == 3


def test_clip_video_fast_and_precise(tmp_path: Path, src_video: Path) -> None:
    src = src_video
    out_fast = tmp_path / "fast.mp4"
    rf = clip_video(src, out_fast, 0.5, duration=1.0, precise=False)
    assert "error" not in rf, rf
    assert out_fast.exists()
    out_precise = tmp_path / "precise.mp4"
    rp = clip_video(src, out_precise, 0.5, duration=1.0, precise=True)
    assert "error" not in rp, rp
    assert out_precise.exists()


def test_clip_video_bad_range(tmp_path: Path, src_video: Path) -> None:
    r = clip_video(src_video, tmp_path / "x.mp4", -1, duration=1)
    assert "error" in r


# ── fix-9：抽帧口径统一 ────────────────────────────────────────────────
def test_image_pattern_from_name() -> None:
    """pattern 与起始序号由首图文件名推出，不再硬编码 %05d.png。"""
    assert _image_pattern(Path("00000.png")) == ("%05d.png", 0)
    assert _image_pattern(Path("frame_0001.jpg")) == ("frame_%04d.jpg", 1)
    assert _image_pattern(Path("v2_frame_012.png")) == ("v2_frame_%03d.png", 12)
    # 推不出数字时退化为单文件，不能抛异常
    assert _image_pattern(Path("shot.png")) == ("shot.png", 0)


def test_build_gif_accepts_jpg_sequence_with_offset(tmp_path: Path) -> None:
    """jpg 序列 + 起始序号非 0：旧实现硬编码 %05d.png 会一帧都取不到。"""
    d = tmp_path / "seq"
    d.mkdir(parents=True, exist_ok=True)
    imgs = []
    for i in range(1, 4):
        p = d / f"frame_{i:04d}.jpg"
        subprocess.run([settings.ffmpeg_path, "-y", "-f", "lavfi", "-i",
                        f"color=c=0x{(0x1A73E8 + i * 0x222222):06X}:s=160x90:d=1",
                        "-frames:v", "1", str(p)], capture_output=True)
        imgs.append(p)
    gif = tmp_path / "out.gif"
    r = build_gif(imgs, gif, fps=2, max_length=160)
    assert "error" not in r, r
    assert gif.exists() and gif.stat().st_size > 0
    fr = extract_gif_frames(gif, tmp_path / "frames")
    assert "error" not in fr, fr
    assert fr["frames"] == 3


def test_shot_vf_pipeline() -> None:
    """HDR 源必须 tone map + 降噪 + 缩放；SDR 源只缩放；不缩放时给 null。"""
    cm = {"color_primaries": "bt2020", "color_transfer": "arib-std-b67", "color_space": "bt2020nc"}
    hdr = _shot_vf(cm, True, 1920)
    # zscale 的枚举名是 2020 / 2020_ncl，不是 bt2020 / bt2020nc（由 _zscale_prim/_zscale_matrix 归一化）
    assert hdr.startswith("zscale=tin=arib-std-b67:pin=2020:min=2020_ncl:t=linear:npl=150")
    assert "format=gbrpf32le" in hdr
    assert "tonemap=tonemap=mobius:param=0.3:desat=0" in hdr
    assert "zscale=p=bt709:t=bt709:m=bt709:r=tv" in hdr
    assert "hqdn3d=8:6:12:9" in hdr
    assert hdr.endswith("scale='min(1920,iw)':-2:flags=lanczos")
    # 顺序：先 tone map（出 yuv420p）再降噪，最后缩放
    assert hdr.index("tonemap=") < hdr.index("hqdn3d=") < hdr.index(",scale=")

    assert _shot_vf(cm, True, 0).endswith("hqdn3d=8:6:12:9")
    assert ",scale=" not in _shot_vf(cm, True, 0)

    sdr = _shot_vf(cm, False, 1920)
    assert sdr == "scale='min(1920,iw)':-2:flags=lanczos"
    assert "tonemap" not in sdr and "zscale" not in sdr
    assert _shot_vf(cm, False, 0) == "null"


def test_frames_branch_tone_maps_hdr(tmp_path: Path, hdr_video: Path) -> None:
    """同一帧：统一滤镜产物必须与直出不同。

    这是"分支绕过 tone map"这类回归的守门测试——直接比对两种滤镜的产物。
    """
    from app.transcode_service import probe_metadata

    meta = probe_metadata(hdr_video)
    assert meta.get("is_hdr") is True
    vf = _shot_vf(meta, True, 320)
    assert "tonemap" in vf and "zscale" in vf

    def grab(name: str, filter_: str) -> Path:
        out = tmp_path / name
        subprocess.run([settings.ffmpeg_path, "-y", "-ss", "1.0", "-i", str(hdr_video),
                        "-frames:v", "1", "-vf", filter_, str(out)], capture_output=True)
        assert out.exists() and out.stat().st_size > 0
        return out

    tm = grab("tm.png", vf)
    plain = grab("plain.png", "scale='min(320,iw)':-2:flags=lanczos")
    assert tm.read_bytes() != plain.read_bytes()


def test_resize_image_priority(tmp_path: Path, src_video: Path) -> None:
    """max_length > percent > width，且三参皆空要报错而不是静默 640。"""
    from app.transcode_service import resize_image

    frame = tmp_path / "f.png"
    subprocess.run([settings.ffmpeg_path, "-y", "-ss", "0.5", "-i", str(src_video),
                    "-frames:v", "1", str(frame)], capture_output=True)
    assert frame.exists()

    r = resize_image(frame, tmp_path / "ml.png", width=100, max_length=200)
    assert "error" not in r, r
    assert r["width"] == 200

    r = resize_image(frame, tmp_path / "pct.png", percent=50)
    assert "error" not in r, r
    assert r["width"] == 160

    r = resize_image(frame, tmp_path / "w.png", width=100)
    assert "error" not in r, r
    assert r["width"] == 100

    r = resize_image(frame, tmp_path / "none.png")
    assert "error" in r


# ── 审计 M5：裁剪 + 水印/转码组合，裁剪必须真正作用到主输出 ──────────────
def test_clip_and_watermark_compose(
    tmp_path: Path, src_video: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同一份计划里同时要裁剪和加水印时，成品必须是裁剪后的片段加水印。

    旧代码只有"纯裁剪"分支会调用 clip_video；一旦计划里还有 watermark/transcode
    步，就落进通用编码分支，media_op 被静默忽略——用户拿到整片加水印，
    完全不是他要求的时间窗。修法：裁剪作为前置步骤执行，编码链以其为输入。
    """
    from app import transcode_service as ts
    from app.models import MediaInfo

    uploaded: dict[str, Path] = {}

    def fake_download(key, dest, bucket=None):
        return src_video

    def fake_upload(path, key, bucket=None):
        target = tmp_path / "uploaded" / Path(key).name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        uploaded[key] = target
        return True

    monkeypatch.setattr(ts, "download_from_obs", fake_download)
    monkeypatch.setattr(ts, "upload_to_obs", fake_upload)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "https://example.invalid/f")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)

    media = MediaInfo(
        kind="upload", upload_id="clipwm" + "0" * 10, filename="src.mp4",
        content_type="video/mp4", size_bytes=src_video.stat().st_size,
        duration_seconds=3.0, width=320, height=180, codec="mpeg4", probe_status="ok",
    )
    plan = {
        "title": "裁剪并加文字水印",
        "pipeline": [
            {"id": "inspect", "tool": "video.inspect", "title": "读元数据",
             "description": "", "params": {}},
            {"id": "clip", "tool": "media.clip", "title": "裁剪 0.5-1.5 秒",
             "description": "", "params": {"start": 0.5, "end": 1.5, "precise": False}},
            {"id": "wm", "tool": "local.watermark", "title": "文字水印",
             "description": "", "params": {"style": "text", "text": "测试水印",
                                            "position": "BottomRight"}},
        ],
    }
    result = ts.transcode(media.upload_id, media.filename, plan, media.model_dump(), None)
    assert result["status"] == "succeeded", result.get("error")
    assert result.get("clip_applied_before_encode") is True, result
    assert any("裁剪已作为前置步骤" in w for w in (result.get("warnings") or [])), result

    outputs = [p for p in uploaded.values() if p.suffix == ".mp4" and "clipped" not in p.name]
    assert outputs, uploaded
    info = ts.probe_metadata(outputs[0])
    assert 0.4 <= float(info.get("duration_seconds") or 0) <= 1.6, (
        f"成品时长应接近裁剪后的 1 秒，而不是整片 3 秒：{info}"
    )
