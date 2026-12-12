"""单图水印链路回归（2026-11-21）。

覆盖四个曾经断开的环节：
1. 422 —— 服务端把单图标成 probe_status="image" / kind="image"，MediaInfo 必须收，
   否则用户一提交"给这张图片加隐形水印"就被 pydantic 打回 422。
2. 计划 —— 图片源不得被塞进 local.transcode 视频链（否则产出 0.04 秒 mp4）。
3. 复校验 —— /api/transcode 用空 prompt 调 normalize_plan 时不得剥掉水印步骤。
4. 产物 —— 单图水印输出仍是图片；隐形走 DWT-DCT 盲水印（可提取、肉眼不可辨），
   可见斜纹（tiled）仍是图案叠加。
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import invisible_wm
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
    out = tmp_path / "solo_watermarked.png"
    info = watermark_image(
        still_png, out,
        text="bukaopu", style="invisible",
        width=320, height=180, pix_fmt="rgb24",
    )
    assert "error" not in info, info
    assert info.get("mode") == "dwt-dct", info
    assert out.exists() and out.suffix == ".png"

    probe = subprocess.run(
        [_ffprobe(), "-v", "error", "-show_entries",
         "stream=width,height,codec_name", "-of", "default=nw=1", str(out)],
        capture_output=True, text=True,
    )
    assert "width=320" in probe.stdout and "height=180" in probe.stdout, probe.stdout
    assert "codec_name=png" in probe.stdout, probe.stdout


def test_invisible_watermark_covers_full_frame_but_stays_invisible(
    tmp_path: Path, still_png: Path
) -> None:
    """整幅都被改动，但改动极小——这才是"隐形"。

    旧实现是平铺斜纹：≥3% 才测得出来，而那时条纹已经看得见。
    DWT-DCT 把 bit 摊到 LL 子带的所有块里，所以每个区域都有变化（PSNR≠inf），
    同时每块的偏移只有几个灰阶（PSNR 很高）。
    """
    out = tmp_path / "solo_watermarked.png"
    info = watermark_image(still_png, out, text="bukaopu", style="invisible",
                           width=320, height=180, pix_fmt="rgb24")
    assert "error" not in info, info

    for crop in ("60:60:0:0", "60:60:260:0", "60:60:0:120", "60:60:260:120", "60:60:130:60"):
        average = _psnr_average(still_png, out, crop)
        assert average and average != "inf", f"区域 {crop} 没有被嵌入（PSNR={average}）"
        assert float(average) > 30, f"区域 {crop} 改动过大，已经不算隐形（PSNR={average}）"


def test_invisible_watermark_survives_roundtrip(tmp_path: Path) -> None:
    """嵌入 → 提取必须还原原字符串（PNG 无损 / 重压缩 JPEG 各来一遍）。

    重压缩这一段必须用 ≥1600×900 的图：现在只嵌亮度通道（色度回填原图），
    投票数从"3 通道 × 重复块"降到"1 通道 × 重复块"，小图重复次数不够，
    过一遍 JPEG q70 就取不回来了（实测 640×360 / 1280×720 均失败，
    1600×900 起 q80/q70/q60 全部通过）。
    """
    payload = "bukaopu"
    src = tmp_path / "src.png"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc2=size=1600x900:rate=1:duration=1", "-frames:v", "1", str(src)],
        check=True,
    )

    lossless = tmp_path / "src_wm.png"
    info = watermark_image(src, lossless, text=payload, style="invisible",
                           width=1600, height=900, pix_fmt="rgb24")
    assert "error" not in info, info
    assert not info.get("warnings"), info  # 1600×900 已达到可抗重压缩的下限
    got = invisible_wm.extract(lossless)
    assert got.get("ok"), got
    assert got["verified"] is True, got
    assert got["payload"] == payload, got

    # 被重压缩过（社交平台/相册常见）仍然要能读回来
    sq = tmp_path / "src_wm.jpg"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-i", str(lossless), "-q:v", "8", str(sq)],
        check=True,
    )
    got_jpeg = invisible_wm.extract(sq)
    assert got_jpeg.get("ok"), got_jpeg
    assert got_jpeg["payload"] == payload, got_jpeg


def test_invisible_two_tiers_trade_off_chroma_for_robustness(tmp_path: Path) -> None:
    """两档的差别必须真的落在像素上，而不是只换个名字。

    护画质档（默认）只嵌亮度，色度逐像素回填原图；抗压缩档保留库的三通道全嵌，
    色度会有明显改动（纯色背景上的细碎色斑就是这么来的）。两档都要能从无损
    PNG 里取回载荷——用户选哪个都不能变成"加了提取不出来"。
    """
    import numpy as np
    import cv2

    src = tmp_path / "src.png"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc2=size=640x360:rate=1:duration=1", "-frames:v", "1", str(src)],
        check=True,
    )

    def _uv(path: Path) -> np.ndarray:
        bgr, _ = invisible_wm._read_bgr(path)
        return cv2.cvtColor(bgr, cv2.COLOR_BGR2YUV)[:, :, 1:].astype(int)

    clean = tmp_path / "clean.png"
    robust = tmp_path / "robust.png"
    info_clean = invisible_wm.embed(src, clean, payload="bukaopu", robust=False)
    info_robust = invisible_wm.embed(src, robust, payload="bukaopu", robust=True)
    assert "error" not in info_clean, info_clean
    assert "error" not in info_robust, info_robust
    assert info_clean["mode"] == "dwt-dct"
    assert info_robust["mode"] == "dwt-dct-robust"

    uv_src = _uv(src)
    # 色度改动比例才是两档的分水岭（单点最大差会被饱和色边缘的取整噪声带偏）：
    # 实测 640×360 上护画质档 uv 差 >2 的像素占 0.0%（全是三通道各自取整的 ±1 抖动），
    # 抗压缩档占 12.6% —— 那一片就是肉眼看到的"细碎色斑"。
    share_clean = (np.abs(_uv(clean) - uv_src).max(axis=2) > 2).mean()
    share_robust = (np.abs(_uv(robust) - uv_src).max(axis=2) > 2).mean()
    assert share_clean <= 0.01, share_clean
    assert share_robust >= 0.05, share_robust

    assert invisible_wm.extract(clean).get("verified") is True
    assert invisible_wm.extract(robust).get("verified") is True

    # 小图告警按档区分：640×360 对护画质档偏小、对全三通道档正好够
    warn_clean = " ".join(info_clean.get("warnings") or [])
    warn_robust = " ".join(info_robust.get("warnings") or [])
    assert "1600×900" in warn_clean, warn_clean
    assert "1600×900" not in warn_robust, warn_robust


def test_clean_image_extracts_no_meaningful_text(tmp_path: Path) -> None:
    """无水印的图也能读出 12 字节，但 CRC 必须对不上——否则判定就是误报。

    早期版本只看"能不能解出可打印前缀"，实测 6 张干净图里有 2 张被误判成有水印
    （噪声里恰好出现 'D' / 'd' 这种单字节可打印前缀），所以加了 CRC8。
    """
    for name, filt in (
        ("testsrc2", "testsrc2=size=640x360:rate=1:duration=1"),
        ("smptebars", "smptebars=size=640x360:rate=1:duration=1"),
        ("gradient", "gradients=size=640x360:rate=1:duration=1"),
    ):
        clean = tmp_path / f"clean_{name}.png"
        subprocess.run(
            [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi", "-i", filt,
             "-frames:v", "1", str(clean)],
            check=True,
        )
        got = invisible_wm.looks_like_text(clean)
        assert got.get("ok") is False, (name, got)


def test_chinese_payload_roundtrip_keeps_utf8_intact(tmp_path: Path) -> None:
    """中文按字节截断不能切碎 UTF-8，否则提取出替换符＝验证脚本误判"无水印"。"""
    src = tmp_path / "src.png"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc2=size=640x360:rate=1:duration=1", "-frames:v", "1", str(src)],
        check=True,
    )
    out = tmp_path / "cn_wm.png"
    info = watermark_image(src, out, text="靠谱的不靠谱工坊", style="invisible",
                           width=640, height=360, pix_fmt="rgb24")
    assert "error" not in info, info
    # 11 字节上限 ⇒ 只能装 3 个汉字；截断后必须是合法的完整字符
    assert info["payload"] == "靠谱的", info
    warnings = info.get("warnings") or []
    assert any("靠谱的" in w for w in warnings), info  # 文案被截断要明确告知

    got = invisible_wm.extract(out)
    assert got["payload"] == "靠谱的", got
    assert "\ufffd" not in got["payload"], got


def test_small_image_gets_robustness_warning(tmp_path: Path, still_png: Path) -> None:
    """小图不拦，但要老实提示"重压缩后可能取不回"。"""
    out = tmp_path / "solo_wm.png"
    info = watermark_image(still_png, out, text="bukaopu", style="invisible",
                           width=320, height=180, pix_fmt="rgb24")
    assert "error" not in info, info
    warnings = info.get("warnings") or []
    assert any("较小" in w for w in warnings), info


# ---------------------------------------------------------------- 端到端（走 transcode）
@pytest.fixture()
def obs_stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """把 OBS 读写换成本地目录，让 transcode() 能整条跑完。"""
    from app import transcode_service as ts

    source_holder: dict[str, Path] = {}
    uploaded: dict[str, Path] = {}

    def fake_download(key, dest, bucket=None):
        return source_holder.get("path")

    def fake_upload(path, key, bucket=None):
        target = tmp_path / "obs_out" / Path(key).name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        uploaded[key] = target
        return True

    monkeypatch.setattr(ts, "download_from_obs", fake_download)
    monkeypatch.setattr(ts, "upload_to_obs", fake_upload)
    return {"source": source_holder, "uploaded": uploaded}


def test_pipeline_embeds_extractable_blind_watermark(tmp_path: Path, obs_stub) -> None:
    """整条流水线跑完，产物必须能提取出载荷，且不该挂"视频不支持"的告警。"""
    from app import transcode_service as ts

    src = tmp_path / "photo.png"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "mandelbrot=size=1280x720:rate=1", "-frames:v", "1", str(src)],
        check=True,
    )
    obs_stub["source"]["path"] = src

    media = MediaInfo(
        kind="image", upload_id="img" + "0" * 13, filename="photo.png",
        content_type="image/png", size_bytes=src.stat().st_size,
        width=1280, height=720, codec="png", probe_status="image", is_image=True,
    )
    plan = build_fallback_plan("给这张图片加隐形水印", media, mode="local")
    next(s for s in plan.pipeline if s.tool.endswith(".watermark")).params["text"] = "bukaopu"

    result = ts.transcode(media.upload_id, media.filename, plan.model_dump(),
                          media.model_dump(), progress_cb=None)
    assert result["status"] == "succeeded", result.get("error")
    assert result["output_kind"] == "image"
    assert not any("仅支持图片" in w for w in (result.get("warnings") or [])), result["warnings"]

    outputs = [p for p in obs_stub["uploaded"].values() if p.suffix == ".png"]
    assert outputs, obs_stub["uploaded"]
    assert invisible_wm.looks_like_text(outputs[0])["payload"] == "bukaopu"


def test_pipeline_skips_invisible_watermark_for_video(tmp_path: Path, obs_stub) -> None:
    """视频不做隐形水印：明确跳过并告警，而不是偷偷画上看不见的斜纹。"""
    from app import transcode_service as ts

    src = tmp_path / "clip.mp4"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc2=size=320x180:rate=15:duration=2", "-c:v", "libx264",
         "-pix_fmt", "yuv420p", str(src)],
        check=True,
    )
    obs_stub["source"]["path"] = src

    media = MediaInfo(
        kind="upload", upload_id="vid" + "0" * 13, filename="clip.mp4",
        content_type="video/mp4", size_bytes=src.stat().st_size,
        duration_seconds=2.0, width=320, height=180, codec="h264", probe_status="ok",
    )
    plan = build_fallback_plan("给这个视频加隐形水印", media, mode="local")
    result = ts.transcode(media.upload_id, media.filename, plan.model_dump(),
                          media.model_dump(), progress_cb=None)

    assert result["status"] == "succeeded", result.get("error")
    assert result.get("output_kind") != "image"  # 视频产物不该被标成图片
    assert result["output_filename"].endswith(".mp4"), result["output_filename"]
    assert any("仅支持图片" in w for w in (result.get("warnings") or [])), result.get("warnings")
    # 跳过 ≠ 完成：必须有账，且整体标成"部分完成"，不能只靠一条 warning 蒙混过去。
    assert result.get("skipped_steps"), result
    assert result.get("partial") is True, result


@pytest.mark.parametrize("position", ["Scroll", "CenterScroll"])
@pytest.mark.parametrize("style", ["invisible", "invisible_robust"])
def test_video_invisible_watermark_never_burns_visible_scrolling_text(
    tmp_path: Path, position: str, style: str
) -> None:
    """视频压根不给隐形水印这个功能：滚动位置也不能把文案烧成可见字。

    2026-11-25 审计 H2：_prepare_watermark_asset 只把素材 path 置 None 并告警，
    文案 text 仍留着；_build_transcode_args 的滚动分支只看 `watermark_text`
    是否非空、不看 style，于是 "滚动的隐形水印" 会被 drawtext 画成一行明字，
    与"视频跳过隐形水印"的口径直接冲突。
    """
    from app import transcode_service as ts

    # 素材准备层：视频隐形档必须连文案一起清空。
    prep = ts._prepare_watermark_asset(
        {"style": style, "text": "客户名单", "position": position},
        tmp_path, 320, 180, is_still_source=False, tag="vid",
    )
    assert prep["path"] is None
    assert prep["text"] == "", "视频隐形水印的文案必须一并清掉，否则滚动分支会烧成可见字"
    assert any("仅支持图片" in w for w in prep["warnings"])

    # 滤镜层双保险：即使绕过素材准备、直接传 text + invisible，也不准出 drawtext。
    args = ts._build_transcode_args(
        tmp_path / "in.mp4", tmp_path / "out.mp4", None, 2.0, 1.0,
        watermark_path=None, watermark_position=position, watermark_text="客户名单",
        width=320, height=180, wm_style=style, wm_opacity=0.08,
    )
    vf = args[args.index("-vf") + 1] if "-vf" in args else ""
    complex_filter = args[args.index("-filter_complex") + 1] if "-filter_complex" in args else ""
    assert "drawtext" not in vf and "drawtext" not in complex_filter, (
        f"视频隐形水印被烧成可见滚动字：style={style} position={position}"
    )


def _phase_score(path: Path, width: int, height: int, spacing: int = 24, line_w: int = 2) -> float:
    """45° 斜纹的可检出度：(x+y)%spacing 落在 [0,line_w) 的相位均值 − 其余相位均值。

    只用于可见的 tiled 水印：干净的平色图这个差值 ≈ 0。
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


def test_invisible_watermark_rejects_16bit_source(tmp_path: Path) -> None:
    """16-bit 源直接报错跳过，而不是静默降位深。"""
    src = tmp_path / "deep.png"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc2=size=160x120:rate=1:duration=1", "-frames:v", "1",
         "-c:v", "png", "-pix_fmt", "rgb48be", str(src)],
        check=True,
    )
    out = tmp_path / "deep_wm.png"
    info = watermark_image(src, out, text="bukaopu", style="invisible",
                           width=160, height=120, pix_fmt="rgb48be")
    assert "error" in info, info
    assert "8-bit" in info["error"], info


def test_tiled_watermark_visible_pattern(tmp_path: Path) -> None:
    """可见的斜纹水印（tiled）保持不变：仍是图案叠加，而且肉眼确实看得见。

    平色图上用相位统计判定：干净图 (x+y)%24 各相位均值几乎相同，
    叠了 45° 斜纹之后前两条相位明显更亮。
    """
    clean = tmp_path / "flat.png"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "color=c=0xB0B8E0:s=192x144:d=1", "-frames:v", "1", str(clean)],
        check=True,
    )
    tile = tmp_path / "wm.png"
    _create_pattern_tile(tile, style="tiled", spacing=24, color="0xFFFFFF",
                         width=192, height=144)
    out = tmp_path / "flat_tiled.png"
    info = watermark_image(clean, out, watermark_path=tile, style="tiled",
                           width=192, height=144, pix_fmt="rgb24")
    assert "error" not in info, info

    before = _phase_score(clean, 192, 144)
    after = _phase_score(out, 192, 144)
    assert abs(before) < 0.5, f"干净图不该有相位结构（score={before:+.2f}）"
    assert after > 1.5, f"斜纹水印强度不足（score={after:+.2f}）"


def _tile_alpha_stats(path: Path) -> tuple[int, int]:
    """统计斜纹素材两层的像素数：(底纹线 alpha≈80 的个数, 文字 alpha≈255 的个数)。

    斜纹素材是"斜排文字 + 更淡的同角度细线"两层合成的遮罩，alpha 天然分档：
    线固定 80/255、文字 255/255。按档计数就能分别判定"线在不在""字在不在"，
    不用解 PNG、也不依赖 OpenCV —— 上一版测试只校验文件名和数量，
    正好漏掉了"文件名叫全屏斜纹、实际上只有条纹没有字"这个 bug。
    """
    size = subprocess.run(
        [_ffprobe(), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout.strip().split(",")
    width, height = int(size[0]), int(size[1])
    raw = subprocess.run(
        [_ffmpeg(), "-v", "error", "-i", str(path), "-vf", "format=rgba",
         "-f", "rawvideo", "-"],
        capture_output=True,
    ).stdout
    assert len(raw) == width * height * 4, f"rgba 帧长度异常：{len(raw)} != {width * height * 4}"
    alpha = raw[3::4]
    line = sum(1 for a in alpha if 60 <= a <= 100)
    text = sum(1 for a in alpha if a >= 200)
    return line, text


def test_tiled_pattern_always_ships_text(tmp_path: Path) -> None:
    """斜纹必须带斜排文字 —— 文案为空时回落默认文案，而不是退化成纯条纹。

    用户 2026-11-24 连提两次"全屏斜纹还真的是全屏斜纹啊，字都没有？""为什么还是没有
    文字，默认也没有，指定也没有"。根因有两层：
      1. 旧实现只画 geq 斜线，压根没有文字层；
      2. 加了文字层之后，文案为空串时仍走"只有线"的分支，而且线的 alpha 会从 80
         回到 255 —— 比带字时更亮，于是线上产物看上去就是"一屏更亮的纯斜纹"。
    这里直接从素材的 alpha 分档判定，任一层缺失都会失败。
    """
    _ffmpeg()
    _ffprobe()
    from app import transcode_service as ts

    prep = ts._prepare_watermark_asset(
        {"style": "tiled", "text": "", "position": "Center"},
        tmp_path, 800, 600, is_still_source=True, tag="t",
    )
    assert prep["path"] is not None and prep["path"].exists()
    assert prep["text"].strip(), "斜纹文案为空时必须回落默认文案，否则退化成纯条纹"

    line, text = _tile_alpha_stats(prep["path"])
    assert line > 0, "斜纹素材缺少底纹线层"
    assert text > 200, f"斜纹素材里没有文字像素（text={text}）"

def _video_clip(tmp_path: Path) -> Path:
    src = tmp_path / "clip.mp4"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi",
         "-i", "testsrc2=size=320x180:rate=15:duration=1", "-c:v", "libx264",
         "-pix_fmt", "yuv420p", str(src)],
        check=True,
    )
    return src


def _image_wm_plan() -> dict:
    return {
        "title": "图片水印",
        "pipeline": [
            {"tool": "video.inspect", "params": {"filename": "clip.mp4"}},
            {"tool": "mpc.watermark",
             "params": {"style": "image", "position": "BottomRight", "text": "",
                        "image_upload_id": "abcdef0123456789", "image_filename": "logo.png"}},
            {"tool": "mpc.report", "params": {"include": ["size"]}},
        ],
    }


def test_missing_image_asset_is_reported_not_silent(
    tmp_path: Path, obs_stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """素材下载不到时必须让任务失败，而不是报成功。

    旧行为：status=succeeded、watermark_style=image、画面完全没水印，只有一行 print，
    用户只能得出"图片没进去"的结论（2026-11-25 排查）。
    2026-12-12 起进一步收紧：只警告不够，请求的水印没叠上就不许报"已完成"。
    """
    from app import transcode_service as ts

    src = _video_clip(tmp_path)
    obs_stub["source"]["path"] = src
    monkeypatch.setattr(
        ts, "download_from_obs",
        lambda key, dest, bucket=None: src if key.endswith(".mp4") else None,
    )

    media = MediaInfo(
        kind="upload", upload_id="vid" + "0" * 13, filename="clip.mp4",
        content_type="video/mp4", size_bytes=src.stat().st_size, duration_seconds=1.0,
        width=320, height=180, codec="h264", probe_status="ok",
    )
    result = ts.transcode(media.upload_id, media.filename, _image_wm_plan(), media.model_dump())

    assert result["status"] == "failed", result
    assert "下载失败" in (result.get("error") or ""), result.get("error")
    warnings = result.get("warnings") or []
    assert any("下载失败" in w for w in warnings), warnings


def test_undecodable_image_asset_is_reported(
    tmp_path: Path, obs_stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """素材是坏图（不是真 PNG）时，缩放那步失败也要落到 warnings，不能只 print。"""
    from app import transcode_service as ts

    src = _video_clip(tmp_path)
    obs_stub["source"]["path"] = src
    broken = tmp_path / "broken.png"
    broken.write_text("this is not a png", encoding="utf-8")

    def with_broken(key, dest, bucket=None):
        if key.endswith(".mp4"):
            return src
        if "logo" in key:
            target_dir = Path(dest)
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / "logo.png"
            shutil.copy2(broken, target)
            return target
        return None

    monkeypatch.setattr(ts, "download_from_obs", with_broken)

    media = MediaInfo(
        kind="upload", upload_id="vid" + "0" * 13, filename="clip.mp4",
        content_type="video/mp4", size_bytes=src.stat().st_size, duration_seconds=1.0,
        width=320, height=180, codec="h264", probe_status="ok",
    )
    result = ts.transcode(media.upload_id, media.filename, _image_wm_plan(), media.model_dump())

    assert result["status"] == "failed", result
    assert "解码失败" in (result.get("error") or ""), result.get("error")
    warnings = result.get("warnings") or []
    assert any("解码失败" in w for w in warnings), warnings
