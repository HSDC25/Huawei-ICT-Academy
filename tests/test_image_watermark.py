"""单图水印链路回归（2026-11-21）。

覆盖四个曾经断开的环节：
1. 422 —— 服务端把单图标成 probe_status="image" / kind="image"，MediaInfo 必须收，
   否则用户一提交"给这张图片加隐形水印"就被 pydantic 打回 422。
2. 计划 —— 图片源不得被塞进 local.transcode 视频链（否则产出 0.04 秒 mp4）。
3. 复校验 —— /api/transcode 用空 prompt 调 normalize_plan 时不得剥掉水印步骤。
4. 产物 —— 单图水印输出仍是图片，且"隐形/斜纹"水印铺满整幅画面。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.config import settings
from app.fallback import build_fallback_plan
from app.models import MediaInfo
from app.planner import normalize_plan
from app.transcode_service import _create_pattern_tile, watermark_image

IMAGE_MEDIA = {
    "kind": "image",  # 服务端上传响应里就是这么标的
    "upload_id": "img" + "0" * 13,
    "filename": "solo.png",
    "content_type": "image/png",
    "size_bytes": 240_000,
    "size_mb": 0.23,
    "width": 1600,
    "height": 900,
    "codec": "png",
    "probe_status": "image",
    "is_image": True,
}


def _ffmpeg() -> str:
    configured = str(getattr(settings, "ffmpeg_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffmpeg")
    if not found:
        pytest.skip("本机没有可用的 ffmpeg")
    return found


def _ffprobe() -> str:
    configured = str(getattr(settings, "ffprobe_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffprobe")
    if found:
        return found
    # 退而从同目录的 ffmpeg 推：只替换文件名，别碰目录名（ffmpeg/bin/ffmpeg.EXE）
    ff = Path(_ffmpeg())
    return str(ff.with_name(ff.name.replace("ffmpeg", "ffprobe")))


@pytest.fixture()
def still_png(tmp_path: Path) -> Path:
    ff = _ffmpeg()
    out = tmp_path / "solo.png"
    subprocess.run(
        [ff, "-y", "-v", "error", "-f", "lavfi", "-i",
         "testsrc2=size=320x180:rate=1:duration=1", "-frames:v", "1", str(out)],
        check=True,
    )
    return out


def _psnr_average(a: Path, b: Path, crop: str) -> str:
    """比较两张图同一区域的 PSNR，返回 average 字段（完全相同时为 'inf'）。"""
    ff = _ffmpeg()
    proc = subprocess.run(
        [ff, "-hide_banner", "-i", str(a), "-i", str(b), "-filter_complex",
         f"[0:v]crop={crop}[x];[1:v]crop={crop}[y];[x][y]psnr", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    for line in proc.stderr.splitlines():
        if "average:" in line:
            return line.split("average:")[1].split()[0]
    return ""


def test_media_info_accepts_image_metadata() -> None:
    """kind / probe_status = image 必须能过校验，这是 422 的直接原因。"""
    media = MediaInfo(**IMAGE_MEDIA)
    assert media.is_image is True
    assert media.probe_status == "image"
    assert media.kind == "image"


def test_plan_request_accepts_image_probe_status() -> None:
    client = TestClient(main.app)
    resp = client.post(
        "/api/plans",
        json={"prompt": "给这张图片加隐形水印", "media": IMAGE_MEDIA},
    )
    assert resp.status_code == 200, resp.text
    tools = [step["tool"] for step in resp.json()["plan"]["pipeline"]]
    assert any(tool.endswith(".watermark") for tool in tools), tools
    assert not any(tool.endswith(".transcode") for tool in tools), tools


def test_image_plan_has_no_video_transcode() -> None:
    media = MediaInfo(**IMAGE_MEDIA)
    plan = build_fallback_plan("给这张图片加隐形水印", media, mode="local")
    tools = [step.tool for step in plan.pipeline]
    assert "local.watermark" in tools
    assert "local.transcode" not in tools
    assert "图片" in plan.title


def test_transcode_revalidation_keeps_watermark_without_prompt() -> None:
    """/api/transcode 复校验时没有 prompt：这不能等于"没要求水印"。"""
    media = MediaInfo(**IMAGE_MEDIA)
    plan = build_fallback_plan("给这张图片加隐形水印", media, mode="local")
    normalized = normalize_plan(plan.model_dump(), "", media, mode="local")
    tools = [step.tool for step in normalized.pipeline]
    assert "local.watermark" in tools, tools
    # 图片源不需要容器转码兜底
    assert "local.transcode" not in tools, tools


def test_still_image_watermark_outputs_image(tmp_path: Path, still_png: Path) -> None:
    """单图水印的产物必须是图片，同尺寸、同格式，而不是 1 帧 mp4。"""
    tile = tmp_path / "wm.png"
    _create_pattern_tile(tile, style="invisible", spacing=24, color="0xFFFFFF",
                         alpha=90, width=320, height=180)
    out = tmp_path / "solo_watermarked.png"
    info = watermark_image(
        still_png, out,
        watermark_path=tile, position="Center", style="invisible",
        opacity=0.08, width=320, height=180, pix_fmt="rgb24",
    )
    assert "error" not in info, info
    assert out.exists() and out.suffix == ".png"

    ff = _ffmpeg()
    probe = subprocess.run(
        [_ffprobe(), "-v", "error", "-show_entries",
         "stream=width,height,codec_name", "-of", "default=nw=1", str(out)],
        capture_output=True, text=True,
    )
    assert "width=320" in probe.stdout and "height=180" in probe.stdout, probe.stdout
    assert "codec_name=png" in probe.stdout, probe.stdout


def test_invisible_watermark_covers_full_frame(tmp_path: Path, still_png: Path) -> None:
    """四个角落都必须有差异：旧实现只在左上角铺了 96x96 一小块。

    PNG 无损，未被覆盖的区域 PSNR 会是 inf。
    """
    tile = tmp_path / "wm.png"
    _create_pattern_tile(tile, style="invisible", spacing=24, color="0xFFFFFF",
                         alpha=90, width=320, height=180)
    out = tmp_path / "solo_watermarked.png"
    info = watermark_image(
        still_png, out,
        watermark_path=tile, position="Center", style="invisible",
        opacity=0.08, width=320, height=180, pix_fmt="rgb24",
    )
    assert "error" not in info, info

    for crop in ("60:60:0:0", "60:60:260:0", "60:60:0:120", "60:60:260:120", "60:60:130:60"):
        average = _psnr_average(still_png, out, crop)
        assert average and average != "inf", f"区域 {crop} 没有水印（PSNR={average}）"


def _phase_score(path: Path, width: int, height: int, spacing: int = 24, line_w: int = 2) -> float:
    """45° 斜纹的可检出度：(x+y)%spacing 落在 [0,line_w) 的相位均值 − 其余相位均值。

    这是"水印到底有没有真的画上去"的判据：干净的纯色图这个差值 ≈ 0。
    """
    raw = subprocess.run(
        [_ffmpeg(), "-v", "error", "-i", str(path), "-vf", "format=gray",
         "-f", "rawvideo", "-"],
        capture_output=True,
    ).stdout
    assert raw, "取灰度像素失败"
    total = [0] * spacing
    count = [0] * spacing
    for y in range(height):
        row = y * width
        for x in range(width):
            phase = (x + y) % spacing
            total[phase] += raw[row + x]
            count[phase] += 1
    means = [total[i] / count[i] for i in range(spacing)]
    line = sum(means[:line_w]) / line_w
    other = sum(means[line_w:]) / (len(means) - line_w)
    return line - other


def test_invisible_watermark_strength_is_detectable(tmp_path: Path) -> None:
    """隐形水印必须真的画在画面上，不能是"加了等于没加"。

    旧实现把强度写进 tile（20/255）又在叠加时乘一次 opacity（0.08），实际只有
    0.63%：纯色区 0.08 个灰阶被整数舍入抹平，实测加与不加一个像素都不变。
    这里用相位统计判定，差值必须显著大于干净图。
    """
    clean = tmp_path / "flat.png"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "color=c=0xB0B8E0:s=192x144:d=1", "-frames:v", "1", str(clean)],
        check=True,
    )
    tile = tmp_path / "wm.png"
    _create_pattern_tile(tile, style="invisible", spacing=24, color="0xFFFFFF",
                         width=192, height=144)
    out = tmp_path / "flat_wm.png"
    info = watermark_image(clean, out, watermark_path=tile, style="invisible",
                           width=192, height=144, pix_fmt="rgb24")
    assert "error" not in info, info

    before = _phase_score(clean, 192, 144)
    after = _phase_score(out, 192, 144)
    assert abs(before) < 0.5, f"干净图不该有相位结构（score={before:+.2f}）"
    assert after > 1.5, f"隐形水印强度不足，几乎不可检出（score={after:+.2f}）"
