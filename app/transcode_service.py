"""服务端转码服务：从 OBS 下载源文件 → FFmpeg 转码+水印+截帧 → 上传结果到 OBS。

使用 /usr/local/bin/ffmpeg（9.0.2 static build），不依赖浏览器 ffmpeg.wasm。
支持 HDR 检测和 tone mapping（HDR→SDR），避免亮度丢失。
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .config import settings
from .models import (
    IMAGE_OUTPUT_FORMATS,
    VIDEO_OUTPUT_FORMATS,
    normalize_target_format,
)
from .obs import (
    bucket_usage_bytes,
    download_from_obs,
    obs_key,
    schedule_delete,
    sign_url_autodelete,
    upload_to_obs,
)
from .planner import plan_fingerprint, sanitize_font_color
from .dv_meta import patch_mp4_dovi
from .logging_utils import get_logger, public_error_detail
from . import estimate_calibration

_log = get_logger(__name__)

# 单张图片源支持的扩展名（上传白名单只放行这三类）
STILL_IMAGE_EXTS = {"png", "jpg", "jpeg", "webp", "avif"}


def _is_deep_pix_fmt(pix_fmt: str) -> bool:
    """判断像素格式是否高于 8 bit（16-bit PNG / 10-bit 等）。

    单图水印若统一按 8 bit 处理，16-bit PNG 会被静默降位深。
    overlay 默认 format=auto 实测直接退成 rgba，必须显式用 rgba64 工作位深。
    """
    pf = (pix_fmt or "").lower()
    if not pf:
        return False
    return any(token in pf for token in ("48", "64", "16le", "16be", "p10", "p12", "p16"))



def _image_pattern(first: Path) -> tuple[str, int]:
    """从首张图片名推出 image2 序列 pattern 与起始序号。

    例：00000.png -> ("%05d.png", 0)、frame_0001.jpg -> ("frame_%04d.jpg", 1)。
    推不出数字时退回原文件名（序列退化为单文件）。
    """
    m = re.match(r"^(.*?)(\d+)(\.[^.]+)$", first.name)
    if not m:
        return first.name, 0
    prefix, digits, suffix = m.groups()
    return f"{prefix}%0{len(digits)}d{suffix}", int(digits)


def build_gif(
    image_paths: list[Path], out: Path, fps: float = 2.0,
    loop: int = 0, max_length: int = 640,
) -> dict[str, Any]:
    """多张图片合成 GIF（palettegen + paletteuse 两遍法）。

    序列 pattern 由首张文件名推导，并按真实起始序号传 -start_number：
    旧实现硬编码 %05d.png，输入是 jpg 或序号不从 0 开始时会静默取错帧。
    """
    if not image_paths:
        return {"error": "没有输入图片。"}
    pattern, start_no = _image_pattern(image_paths[0])
    scale = f"scale='min({max_length},iw)':-2:flags=lanczos"
    cmd = [
        "-framerate", str(fps),
        "-start_number", str(start_no),
        "-i", str(image_paths[0].parent / pattern),
        "-filter_complex",
        f"[0:v]split[a][b];[a]{scale},palettegen=stats_mode=diff[p];"
        f"[b]{scale}[s];[s][p]paletteuse=dither=bayer[v]",
        "-map", "[v]", "-loop", str(loop), "-y", str(out),
    ]
    ok, msg = _run_ffmpeg(cmd, timeout=120)
    if not ok or not out.exists():
        return {"error": f"GIF 合成失败: {msg[-250:]}"}
    info = probe_metadata(out)
    return {"width": info.get("width"), "height": info.get("height"), "bytes": out.stat().st_size}


def extract_gif_frames(gif: Path, out_dir: Path, fmt: str = "png") -> dict[str, Any]:
    """GIF 逐帧拆解。必须用 -fps_mode passthrough（-vsync 0 在 n9.0 拆出 0 帧）。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    ext = fmt if fmt in ("png", "jpg", "jpeg") else "png"
    pattern = str(out_dir / f"frame_%04d.{ext}")
    args = ["-i", str(gif), "-fps_mode", "passthrough"]
    if ext in ("jpg", "jpeg"):
        args += ["-c:v", "mjpeg", "-q:v", "2"]
    args += ["-y", pattern]
    ok, msg = _run_ffmpeg(args, timeout=120)
    if not ok:
        return {"error": f"GIF 拆帧失败: {msg[-250:]}"}
    frames = sorted(out_dir.glob(f"frame_*.{ext}"))
    return {"frames": len(frames), "format": ext, "paths": frames}


_MOV_FAMILY_CONTAINERS = {"mp4", "mov"}
_AAC_BITRATE = "128k"


def _audio_codec_list(src_audio_codec: str | list[str] | tuple[str, ...] | None) -> list[str] | None:
    """归一化源音轨编码；None 表示探测失败，[] 表示确认没有音轨。"""
    if src_audio_codec is None:
        return None
    if isinstance(src_audio_codec, str):
        codec = src_audio_codec.strip().lower()
        return [codec] if codec else None
    return [str(codec or "").strip().lower() for codec in src_audio_codec]


def _audio_args_for_container(
    container: str, src_audio_codec: str | list[str] | tuple[str, ...] | None
) -> list[str]:
    """按目标容器给全部音轨选择编码参数。

    MP4/MOV 成品只保留 AAC：AC3/E-AC3/ALAC 虽能写入容器，但 Chrome 实测无法解码，
    会表现为“画面正常但没有声音”。多音轨逐条决策，避免为了修一条坏轨把已经
    兼容的 AAC 轨再压一遍。
    """
    if str(container or "").lower() not in _MOV_FAMILY_CONTAINERS:
        return ["-c:a", "copy"]
    codecs = _audio_codec_list(src_audio_codec)
    if codecs is None:
        return ["-c:a", "aac", "-b:a", _AAC_BITRATE]
    if not codecs:
        return ["-c:a", "copy"]
    args: list[str] = []
    for index, codec in enumerate(codecs):
        if codec == "aac":
            args += [f"-c:a:{index}", "copy"]
        else:
            args += [f"-c:a:{index}", "aac", f"-b:a:{index}", _AAC_BITRATE]
    return args


def _audio_output_problem(
    source_audio_codec: str | list[str] | tuple[str, ...] | None,
    output_meta: dict[str, Any],
    container: str,
) -> str | None:
    """返回会破坏“成品有声且可播放”的硬问题；仅提示项由调用方写 warnings。"""
    if not output_meta or "audio_codecs" not in output_meta:
        return "无法确认成品音轨，任务已中止。"
    output_codecs = _audio_codec_list(output_meta.get("audio_codecs")) or []
    source_codecs = _audio_codec_list(source_audio_codec)
    if source_codecs and not output_codecs:
        return "源视频含音轨，但成品未保留音轨，任务已中止。"
    if str(container or "").lower() in _MOV_FAMILY_CONTAINERS:
        incompatible = [codec or "未知" for codec in output_codecs if codec != "aac"]
        if incompatible:
            return "成品音轨编码不兼容浏览器播放，任务已中止。"
    return None


def _audio_output_warnings(
    source_audio_codec: str | list[str] | tuple[str, ...] | None,
    output_meta: dict[str, Any],
) -> list[str]:
    source_codecs = _audio_codec_list(source_audio_codec)
    output_codecs = _audio_codec_list(output_meta.get("audio_codecs")) or []
    if source_codecs == []:
        return ["源视频没有音轨，成品无声属于源素材特性。"]
    if source_codecs and len(output_codecs) < len(source_codecs):
        return [f"源视频有 {len(source_codecs)} 条音轨，成品保留了 {len(output_codecs)} 条。"]
    return []


def clip_video(
    src: Path, out: Path, start: float, end: float = 0, duration: float = 0,
    precise: bool = False, is_hdr: bool = False, color_meta: dict | None = None,
) -> dict[str, Any]:
    """视频裁剪。start/end 秒或 start+duration。precise=True 重编码帧级精确（HDR 走 preserve_hdr）。"""
    if end > 0:
        dur = max(0.1, end - start)
    elif duration > 0:
        dur = duration
    else:
        return {"error": "需指定 end 或 duration。"}
    if start < 0 or dur <= 0:
        return {"error": "时间范围非法。"}
    source_meta = probe_metadata(src)
    source_audio_codecs = source_meta.get("audio_codecs") if source_meta else None
    container = out.suffix.lstrip(".").lower() or "mp4"
    if precise:
        args = _build_transcode_args(
            src, out, None, dur, 0, None, "BottomRight", "",
            (color_meta or {}).get("width", 0) or 640,
            is_hdr=is_hdr, color_meta=color_meta, preserve_hdr=True, target_height=0,
            container=container, src_audio_codec=source_audio_codecs,
        )
        args = ["-ss", f"{start:.3f}"] + args
        idx = args.index("-y")
        args = args[:idx] + ["-t", f"{dur:.3f}"] + args[idx:]
    else:
        # mp4/mov 不支持 VP8/VP9 视频：webm 源切 mp4 时 `-c:v copy` 会直接失败
        # （ffmpeg "Nothing was written ... Invalid argument"）。此时视频改重编码 H.264，
        # 音频仍按容器策略（mp4/mov -> AAC）。与"opus 音频 copy 进 mp4 无声"同类，是视频维度的漏判。
        _src_vcodec = str((source_meta or {}).get("codec") or "").strip().lower()
        _vcopy_ok = not (container in _MOV_FAMILY_CONTAINERS and _src_vcodec in ("vp8", "vp9"))
        _vargs = ["-c:v", "copy"] if _vcopy_ok else [
            "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p"]
        args = [
            "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{dur:.3f}",
            "-map", "0:v:0", "-map", "0:a?", "-map", "0:s?",
            *_vargs, *_audio_args_for_container(container, source_audio_codecs),
            "-c:s", "copy", "-avoid_negative_ts", "make_zero",
        ]
        if container in _MOV_FAMILY_CONTAINERS:
            args += ["-movflags", "+faststart"]
        args += ["-y", str(out)]
    ok, msg = _run_ffmpeg(args, timeout=900)
    if not ok or not out.exists():
        return {"error": public_error_detail(msg, where="视频裁剪")}
    info = probe_metadata(out)
    problem = _audio_output_problem(source_audio_codecs, info, container)
    if problem:
        out.unlink(missing_ok=True)
        return {"error": problem}
    return {"width": info.get("width"), "height": info.get("height"),
            "duration_seconds": info.get("duration_seconds"),
            "is_hdr": info.get("is_hdr"), "color_transfer": info.get("color_transfer"),
            "audio_codecs": info.get("audio_codecs") or [],
            "bytes": out.stat().st_size}


# JPEG 等不支持透明通道的目标：透明像素必须显式合成到白底。
# 直接转 rgb24/yuvj444p 会丢弃 alpha，透明区域常是 RGB(0,0,0)，留下黑底与暗边，
# 用户看到的就是"图片被压坏了"（2026-11-28 反馈）。split+drawbox+overlay 在单链路内完成合成。
_FLATTEN_ON_WHITE = (
    "split=2[bg][fg];"
    "[bg]drawbox=x=0:y=0:w=iw:h=ih:color=white@1:t=fill[wb];"
    "[wb][fg]overlay=format=auto,format=rgb24"
)


def _image_has_alpha(path: Path) -> bool:
    """源图是否带 alpha（rgba / yuva / gbrap / ya 系列）。"""
    meta = _run_ffprobe(path)
    for stream in meta.get("streams") or []:
        if stream.get("codec_type") == "video":
            pix = str(stream.get("pix_fmt") or "").lower()
            return pix.startswith(("rgba", "yuva", "gbrap", "ya")) or pix in {"argb", "abgr"}
    return False


def avif_encoder_available() -> bool:
    """是否有真正的 AVIF 编码器（libavif avifenc，能保留 alpha）。"""
    path = str(getattr(settings, "avifenc_path", "") or "")
    return bool(path) and Path(path).exists()


def _run_avifenc(src: Path, out: Path) -> tuple[bool, str]:
    """用 avifenc 把 PNG 编成 AVIF（保留 alpha）。失败返回 (False, 原因)。"""
    encoder = str(getattr(settings, "avifenc_path", "") or "")
    if not encoder or not Path(encoder).exists():
        return False, "未找到 avifenc"
    cmd = [encoder, "--min", "0", "--max", "50",
           "--minalpha", "0", "--maxalpha", "50",
           "--speed", "6", "--jobs", "all", str(src), str(out)]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=300, check=False)
    except OSError as exc:
        return False, f"avifenc 无法执行：{exc}"
    if proc.returncode != 0 or not out.exists():
        return False, (proc.stderr or proc.stdout or "avifenc 失败")[-300:]
    return True, proc.stdout[-200:]


def dovi_tool_available() -> bool:
    path = str(getattr(settings, "dovi_tool_path", "") or "")
    return bool(path) and Path(path).exists()


def _run_dovi(args: list[str], timeout: int = 900) -> tuple[bool, str]:
    exe = str(getattr(settings, "dovi_tool_path", "") or "")
    if not exe or not Path(exe).exists():
        return False, "未找到 dovi_tool"
    try:
        proc = subprocess.run([exe, *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace",
                              timeout=timeout, check=False)
    except OSError as exc:
        return False, f"dovi_tool 无法执行：{exc}"
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "dovi_tool 失败")[-400:]
    return True, proc.stdout[-200:]


def _preserve_dv_metadata(
    encoded: Path, source: Path, tmp: Path, meta: dict[str, Any], container: str
) -> Path | None:
    """把源片 RPU 注入重编码结果，并在 MP4/MOV 里补 dvvC。失败返回 None。

    RPU 只能从**源片**抽取：x265 重编码后的文件本身不含 RPU。
    """
    profile = int(meta.get("dv_profile") or 8)
    level = int(meta.get("dv_level") or 7)
    compat = int(meta.get("dv_bl_compatibility_id") or 4)
    container = str(container or "").lower()

    # 1) 从源片抽 RPU
    src_hevc = tmp / "dv_src.hevc"
    ok, _ = _run_ffmpeg(["-i", str(source), "-map", "0:v:0", "-c", "copy",
                         "-f", "hevc", str(src_hevc)], timeout=1800)
    if not ok:
        return None
    rpu = tmp / "dv_rpu.bin"
    ok, _ = _run_dovi(["extract-rpu", "-i", str(src_hevc), "-o", str(rpu)])
    if not ok:
        return None
    # 2) 从重编码结果抽裸流，注入 RPU
    plain = tmp / "dv_plain.hevc"
    ok, _ = _run_ffmpeg(["-i", str(encoded), "-map", "0:v:0", "-c", "copy",
                         "-f", "hevc", str(plain)], timeout=900)
    if not ok:
        return None
    injected = tmp / "dv_injected.hevc"
    ok, _ = _run_dovi(["inject-rpu", "-i", str(plain), "--rpu-in", str(rpu),
                       "-o", str(injected)])
    if not ok:
        return None
    # 先把带 RPU 的视频单独封成 MP4（实测 MP4 复用能保住 NAL 62），再补 dvvC
    video_only = tmp / "dv_video.mp4"
    ok, _ = _run_ffmpeg(["-i", str(injected), "-map", "0:v", "-c", "copy",
                         "-movflags", "+faststart", str(video_only)], timeout=900)
    if not ok or not video_only.exists():
        return None
    # 3) 先带音轨回封成 MP4，再补盒。
    # 实测：补过盒的文件再被 ffmpeg 读取时会丢 RPU，所以补盒必须放在最后一次封装之后。
    av_mp4 = tmp / "dv_av.mp4"
    ok, _ = _run_ffmpeg([
        "-i", str(video_only), "-i", str(encoded),
        "-map", "0:v:0", "-map", "1:a?", "-c", "copy",
        "-strict", "unofficial", "-movflags", "+faststart", "-y", str(av_mp4),
    ], timeout=1800)
    if not ok or not av_mp4.exists():
        return None
    patch_mp4_dovi(av_mp4, profile, level, compat)

    final = tmp / f"dv_final.{container}"
    if container == "mkv":
        ok, _ = _run_ffmpeg(["-i", str(av_mp4), "-map", "0", "-c", "copy",
                             "-y", str(final)], timeout=1800)
        if not ok or not final.exists():
            return None
    else:
        final.write_bytes(av_mp4.read_bytes())
    return final


def resize_image(
    src: Path,
    out: Path,
    width: int = 0,
    height: int = 0,
    max_length: int = 0,
    percent: int = 0,
    fmt: str = "",
) -> dict[str, Any]:
    """独立图片缩放：按宽度/高度/最大边/百分比缩放一张图片。

    优先级：max_length > percent > width/height。保持宽高比（-2 保证偶数）。
    fmt 为空时保持原格式；指定时按扩展名选编码器（png→png, jpg/jpeg→mjpeg, webp→libwebp）。
    返回 {"width","height","pix_fmt"} 或 {"error":...}。
    """
    # 构建 scale 表达式
    if max_length > 0:
        # 限定最大边，另一边按比例（用 min 防放大超过原尺寸由 ffmpeg 自行按表达式算）
        vf = f"scale='if(gt(iw,ih),min({max_length},iw),-2)':'if(gt(iw,ih),-2,min({max_length},ih))':flags=lanczos"
    elif percent > 0:
        p = max(1, min(1000, percent)) / 100.0
        vf = f"scale='trunc(iw*{p}/2)*2':'trunc(ih*{p}/2)*2':flags=lanczos"
    elif width > 0 and height > 0:
        vf = f"scale={width}:{height}:flags=lanczos"
    elif width > 0:
        vf = f"scale={width}:-2:flags=lanczos"
    elif height > 0:
        vf = f"scale=-2:{height}:flags=lanczos"
    else:
        return {"error": "未指定缩放尺寸 (width/height/max_length/percent)。"}

    ext = out.suffix.lower()
    if fmt:
        ext = "." + fmt.lstrip(".")
    warnings: list[str] = []
    use_avifenc = ext == ".avif" and avif_encoder_available()
    encode_ext = ".png" if use_avifenc else ext
    if ext in (".jpg", ".jpeg") or (ext == ".avif" and not use_avifenc):
        vf = f"{vf},{_FLATTEN_ON_WHITE}"
        if _image_has_alpha(src):
            warnings.append(
                f"{ext.lstrip('.').upper()} 输出不保留透明通道：透明区域已合成到白色背景；"
                "需要保留透明请选 PNG 或 WebP。"
            )
    args = ["-i", str(src), "-vf", vf]
    codec_args = {
        ".png": ["-c:v", "png"],
        ".jpg": ["-c:v", "mjpeg", "-q:v", "2"],
        ".jpeg": ["-c:v", "mjpeg", "-q:v", "2"],
        ".webp": ["-c:v", "libwebp", "-quality", "90"],
        ".avif": ["-c:v", "libaom-av1", "-crf", "30", "-cpu-used", "4",
                  "-still-picture", "1", "-pix_fmt", "yuv420p"],
    }.get(encode_ext, [])
    encode_target = out.with_name(f".{out.stem}_avif_src.png") if use_avifenc else out
    args += codec_args + ["-frames:v", "1", "-y", str(encode_target)]
    ok, msg = _run_ffmpeg(args, timeout=60)
    if ok and use_avifenc:
        ok, msg = _run_avifenc(encode_target, out)
        encode_target.unlink(missing_ok=True)
    elif use_avifenc:
        encode_target.unlink(missing_ok=True)
    if not ok or not out.exists():
        return {"error": f"缩放失败: {msg[-200:]}"}

    info = probe_metadata(out)
    payload = {
        "width": info.get("width"),
        "height": info.get("height"),
        "pix_fmt": info.get("pix_fmt"),
        "bytes": out.stat().st_size,
    }
    if warnings:
        payload["warnings"] = warnings
    return payload


def _run_ffmpeg_progress(
    args: list[str], timeout: int, duration: float, on_pct
) -> tuple[bool, str]:
    """执行 ffmpeg 并从 stderr 的 time= 解析真实进度（0-100）。"""
    cmd = [settings.ffmpeg_path, *args]
    _log.info(f"[FFmpeg] {' '.join(cmd[:8])}...")
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        # ffmpeg 输出是 UTF-8；Windows 默认用 GBK 解码会在读线程里抛
        # UnicodeDecodeError（进度丢失 + PytestUnhandledThreadException）。
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    tail: list[str] = []
    # 显式判定而非 assert：`python -O` 会把 assert 整条删掉（审计 CODE-05）。
    stderr = proc.stderr
    if stderr is None:
        proc.kill()
        return False, "ffmpeg 未提供 stderr 管道，无法解析进度"

    def _pump() -> None:
        # 审计 S2-05：旧实现在主线程 `for line in stderr` 等到 EOF 之后才
        # proc.wait(timeout=...)，FFmpeg 只要不退出，超时计时永远开始不了，
        # 进程/工作线程/并发名额被永久占用。改为独立线程读 stderr，
        # 主线程直接带超时 wait。
        for line in stderr:
            tail.append(line)
            if len(tail) > 80:
                tail.pop(0)
            if duration > 0 and "time=" in line:
                m = re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", line)
                if m:
                    sec = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
                    on_pct(min(99.0, max(0.0, sec / duration * 100)))

    reader = threading.Thread(target=_pump, name="ffmpeg-stderr", daemon=True)
    reader.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        # 回收子进程并让读线程随 EOF 退出，避免僵尸进程与句柄泄漏。
        try:
            proc.communicate(timeout=10)
        except Exception as exc:  # noqa: BLE001
            # 回收失败只影响资源清理，不改变"已超时"这一结论；留个痕迹便于排查。
            _log.info(f"[FFmpeg] reap after timeout failed: {exc}")
        reader.join(timeout=5)
        return False, "ffmpeg timeout"
    reader.join(timeout=10)
    if proc.returncode != 0:
        return False, f"ffmpeg 返回 {proc.returncode}: {''.join(tail)[-500:]}"
    return True, "".join(tail)[-500:]


def _bulk_encode_timeout(frames: int, per_frame: float = 1.2, minimum: int = 180) -> int:
    """批量编码超时：按帧数折算，避免固定 180s 把整段逐帧直接判死。"""
    return max(int(minimum), int(max(1, frames) * per_frame) + 60)

# 预估：单帧墙钟基准（1080p / JXL distance=1.0 / effort=7，实测约 0.42s/帧）。
# 关键：JXL 编码速度由 effort 决定（distance 只控质量/体积）。实测单帧 1080p：
#   d1.0/e7=414ms  d2/e7=435ms(无提速)  d2/e4=174ms(~2.4x)  d2/e2=156ms(~2.8x)
_FRAME_ENCODE_BASE_SEC = 0.42
_QUALITY_TIERS = {
    "high":     {"label": "高画质 (视觉无损)", "distance": 1.0, "effort": 7, "factor": 1.0},
    # 2026-12-03 本机实测：标准档 7780 帧 JXL 编码 ~1065s ≈ 0.137s/帧（旧基准按 0.174 偏保守）。
    # 据此下调 balanced/fast 的 factor（保持 fast:balanced 原比例 0.36/0.42），并配合自适应校准长期贴合。
    "balanced": {"label": "标准画质 (快约 3 倍)", "distance": 2.0, "effort": 4, "factor": 0.33},
    "fast":     {"label": "快速 (画质略降，快约 3.6 倍)", "distance": 4.0, "effort": 2, "factor": 0.28},
}

# ── 打包+上传(逐帧 ZIP 打包 + 传 OBS)额外耗时 ──
# 此前预估只算"编码"，漏了编码完成后的打包与上传。据实测：7780 帧 HDR 导出，
# 编码完成后打包+上传(≈1.4GB)约 60~90s。这里给一个保守估算补上。
_PACK_FIXED_SEC = 15.0        # 固定开销（ZIP 收尾/报告/连接建立）
_PACK_PER_FRAME_SEC = 0.006   # 每帧打包/落盘（SDR 兜底 + ZIP 逐帧写盘）
_UPLOAD_MBPS = 120.0          # 上传带宽保守估计（MB/s）


def _packaging_overhead_seconds(frames: int, out_w: int, out_h: int, est_fmt: str) -> float:
    """估算"编码之外"的打包+上传耗时（秒）。"""
    try:
        frames = max(0, int(frames))
    except Exception:
        return 0.0
    if frames <= 0:
        return 0.0
    try:
        est_bytes = frames * _frame_bytes_estimate(out_w, out_h, est_fmt)
    except Exception:
        est_bytes = 0
    upload = est_bytes / (_UPLOAD_MBPS * 1024 * 1024) if _UPLOAD_MBPS > 0 else 0.0
    return _PACK_FIXED_SEC + frames * _PACK_PER_FRAME_SEC + upload


def estimate_plan_time(plan: dict, media: dict) -> dict:
    """估算重量级任务（当前聚焦逐帧导出）耗时，供前端弹窗让用户选画质档位。

    返回 {heavy, kind, frames, want_hdr, threshold_seconds,
          options:[{id,label,distance,est_seconds}]}
    """
    steps = (plan or {}).get("pipeline") or []
    frames_step = next((st for st in steps if st.get("tool") == "media.frames"), None)
    if not frames_step:
        return {"heavy": False, "kind": None, "options": []}
    pr = frames_step.get("params") or {}
    mode = str(pr.get("mode", "count") or "count").lower()
    fmt = str(pr.get("fmt", "png") or "png").lower()
    want_hdr = fmt in ("hdr", "avif", "jxl", "hdr10")
    md = media or {}
    duration = float(md.get("duration_seconds") or 0)
    src_w = int(md.get("width") or 1920)
    src_h = int(md.get("height") or 1080)
    fps = float(md.get("fps") or 30) or 30.0
    if mode == "complete":
        frames = int(duration * fps) if duration else 0
    elif mode in ("fps", "interval"):
        val = float(pr.get("fps") or pr.get("interval") or 1) or 1.0
        frames = int(duration * val) if duration else 0
    else:
        frames = int(pr.get("count") or 12)
    frames = max(0, frames)
    if frames <= 0:
        return {"heavy": False, "kind": "frames", "frames": 0, "options": []}
    out_w = min(1920, max(1, src_w))
    out_h = max(1, int(round(src_h * out_w / max(1, src_w))))
    res_factor = (out_w * out_h) / (1920 * 1080)
    base = _FRAME_ENCODE_BASE_SEC * res_factor
    est_fmt = "jxl" if want_hdr else ("jpg" if mode == "complete" else (fmt if fmt in _FRAME_BYTES_PER_PIXEL else "jpg"))
    overhead = _packaging_overhead_seconds(frames, out_w, out_h, est_fmt)
    options = []
    for tid, t in _QUALITY_TIERS.items():
        calib = estimate_calibration.get_rate(tid)   # 自适应校准优先
        rate = calib if calib else (base * t["factor"])
        secs = frames * rate + overhead
        options.append({"id": tid, "label": t["label"], "distance": t["distance"],
                        "est_seconds": int(round(secs)), "calibrated": bool(calib)})
    max_sec = max(o["est_seconds"] for o in options)
    return {"heavy": bool(mode == "complete" or max_sec >= 120),
            "kind": "frames", "frames": frames, "want_hdr": want_hdr,
            "threshold_seconds": 120, "options": options}


def _run_ffmpeg(args: list[str], timeout: int = 600) -> tuple[bool, str]:
    """执行 ffmpeg 命令，返回 (成功, 输出)。

    TimeoutExpired / ffmpeg 缺失都必须降级为 (False, 原因)：
    否则异常会穿透到 transcode 顶层，整条任务失败（例如 AVIF 序列超时）。
    """
    cmd = [settings.ffmpeg_path, *args]
    _log.info(f"[FFmpeg] {' '.join(cmd[:8])}...")
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        return False, f"ffmpeg 超时 ({timeout}s)"
    except OSError as exc:
        return False, f"ffmpeg 无法执行：{exc}"
    output = result.stderr[-500:] if result.stderr else ""
    if result.returncode != 0:
        return False, f"ffmpeg 返回 {result.returncode}: {output}"
    return True, output


def _nonempty(path: Path | None) -> bool:
    """产物是否真实可用：存在且不是 0 字节。

    只判 `exists()` 会把"ffmpeg 建了文件但一个字节都没写进去"当成成功，
    用户拿到一个 0 字节的下载链接 —— 报告里却写着"已完成"。
    """
    try:
        return path is not None and path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def _run_ffprobe(path: Path) -> dict[str, Any]:
    """用 ffprobe 获取视频元数据。"""
    cmd = [
        settings.ffprobe_path,
        "-v", "error",
        "-print_format", "json",
        "-show_format", "-show_streams",
        str(path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
        if result.returncode != 0:
            return {}
        return json.loads(result.stdout)
    except Exception:
        return {}


# HDR 相关的 transfer characteristics（ffprobe 的 color_transfer 字段）
# smpte2084 = PQ (HDR10), arib-std-b67 = HLG (HDR HLG)
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
# HDR 相关的 color primaries
HDR_PRIMARIES = {"bt2020", "bt2020nc"}
# 逐帧截图：单页预览展示的最大帧数（也是批量 HDR 生成 SDR JPEG 兜底的帧数）
FRAME_PREVIEW_LIMIT = 6

# 图片水印尺寸自适应（2026-11-26 用户反馈"偏大"）。
# 旧实现把素材固定缩到 宽 = 画面宽/5（1080p 上是 384px），右下角一个 logo 就吃掉
# 将近五分之一的画面。改为按**画面短边**取比例，并双向夹住：
#   1080p 短边 → 238px；360p 短边 → 79→78px；4K 短边 → 475→474px。
WM_IMAGE_SHORT_SIDE_RATIO = 0.22
WM_IMAGE_MIN_PX = 64      # 再小就成噪点，低于此值不缩
WM_IMAGE_MAX_PX = 576     # 再大就盖住画面主体，高于此值不放大

# 目标格式（2026-11-28「格式转换」）：白名单与归一化放在 models 里，
# 因为 planner 做参数净化时要用同一份定义，而本模块已反向依赖 planner。
# 这里保留同名别名，模块内直接可用，也方便测试从两个位置任一导入。

# 隐形水印两档（2026-11-24 用户要求"给用户两个选择"）：
#   invisible        护画质：只嵌亮度，色度回填原图 → 画面基本无损，抗压缩弱
#   invisible_robust 抗压缩：Y/U/V 三通道全嵌 → 投票数 ×3，纯色背景上会有细碎色斑
# 两档都走 DWT-DCT 盲水印，都不做视频（见 _prepare_watermark_asset）。
INVISIBLE_STYLES = {"invisible", "invisible_robust"}

# 水印默认文案。斜纹（tiled）**必须**有字，这一点比"文案是否优美"重要：
# 空文案会让 _create_pattern_tile 退化成"只有斜线"的底纹（线 alpha 也从 80 回到
# 255，反而更抢眼），用户看到的就是"全屏斜纹还真的是全屏斜纹啊，字都没有？"
# （2026-11-24 第二次复现：LLM 计划里 tiled 的 text 是空串，产物是纯斜线）。
DEFAULT_WATERMARK_TEXT = "靠谱的不靠谱工坊"


_REPORT_DROP_KEYS = {
    # 签名 URL / STS token / 逐帧 URL 列表都属于临时凭证，不写进可下载的报告
    "download_url",
    "frame_urls",
    "frames",
    "frames_zip_url",
    "frames_zip_key",
    # 打包 zip 的签名链接同理：报告里只留文件名，链接走页面下载按钮
    "bundle_url",
    "bundle_key",
    "error",
}


def _report_payload(result: dict[str, Any]) -> dict[str, Any]:
    """生成可对外分发的报告：去掉签名 URL 与临时凭证，保留可核对的指标。"""
    payload: dict[str, Any] = {}
    for key, value in result.items():
        if key in _REPORT_DROP_KEYS:
            continue
        if key == "artifacts":
            payload["artifacts"] = [
                {
                    "kind": item.get("kind"),
                    "filename": item.get("filename"),
                    "size_mb": item.get("size_mb"),
                    "obs_key": item.get("obs_key", ""),
                }
                for item in (value or [])
            ]
            continue
        payload[key] = value
    payload["download_url"] = ""
    payload["download_note"] = "签名下载链接含临时凭证，不写入报告；请在页面下载按钮处获取。"
    # 报告要能独立核对"这单是谁做的"：队名统一取配置，避免报告与页面口径不一致
    payload.setdefault("team_name", settings.team_name)
    payload["generated_at"] = datetime.now(UTC).isoformat(timespec="seconds")
    return payload


# 不同格式的每像素字节数（用于把资源预算折算成帧数 / 配额回退估算）。
# 2026-11-21 实测校准：FFmpeg 9.0 libjxl distance=1.0 在 1920x1080 单帧
# 302KB(1080p 源) / 367KB(4K 缩 1080p)，约 0.15 / 0.18 B/px。
# 旧值 jxl=0.35 / avif=0.22 高估 2-3 倍，会把完整逐帧误判超配额拦截；
# 这里取 0.15（配合配额回退的 ×1.6 冗余后仍略高于实测，不低估）。
_FRAME_BYTES_PER_PIXEL = {
    "png": 4.0,
    "jxl": 0.15,
    "avif": 0.15,
    "jpg": 0.30,
    "jpeg": 0.30,
    "webp": 0.25,
}


def _available_memory_bytes() -> int | None:
    """读取当前可用物理内存；取不到时返回 None（退化为只看磁盘）。"""
    if os.name == "nt":
        import ctypes

        class _MemoryStatusEx(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = _MemoryStatusEx()
        status.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return int(status.ullAvailPhys)
        return None
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except OSError:
        return None
    return None


def _frame_export_budget(work_dir: Path, max_bytes: int | None = None) -> tuple[int, str]:
    """本次逐帧导出可用的字节预算与来源说明。

    逐帧是"边解码边落盘"的流式链路，真正的瓶颈是磁盘而不是内存，所以预算
    以磁盘剩余为主（留 40% 余量）；内存只作低位保护：可用内存过低时收缩预算，
    避免与 FFmpeg 编码/压缩抢内存。不设固定帧数上限——4K120fps 只要空间够就全量导出。
    """
    override_mb = settings.frame_budget_mb
    if override_mb > 0:
        return override_mb * 1024 * 1024, f"FRAME_BUDGET_MB={override_mb}"
    try:
        disk_free = shutil.disk_usage(work_dir).free
    except OSError:
        disk_free = 0
    disk_part = int(disk_free * 0.6)
    source = f"磁盘剩余约 {disk_part // 1024 // 1024} MB"
    if max_bytes is not None:
        # 存储桶剩余额度是硬约束：超过拦截阈值前就停下
        if disk_part > max_bytes:
            disk_part = int(max_bytes)
            source = f"存储桶剩余额度约 {disk_part // 1024 // 1024} MB"
    mem = _available_memory_bytes()
    low_mem = 256 * 1024 * 1024
    if mem is not None and mem < low_mem:
        tight = min(disk_part, int(mem * 0.5))
        return max(0, tight), f"可用内存仅 {mem // 1024 // 1024} MB，预算已收缩"
    return max(0, disk_part), source


def _frame_bytes_estimate(width: int, height: int, fmt: str) -> int:
    """单帧落盘大小的保守估计（含 10-bit / 压缩格式差异）。"""
    per_px = _FRAME_BYTES_PER_PIXEL.get((fmt or "").lower(), 0.35)
    w = max(1, int(width or 1920))
    h = max(1, int(height or 1080))
    return max(64 * 1024, int(w * h * per_px))


def _measure_frame_bytes(
    video_path: Path,
    color_meta: dict | None,
    *,
    want_hdr: bool,
    duration: float = 0,
    max_length: int = 1920,
    samples: int = 3,
) -> int | None:
    """真实编码少量分散帧，测平均落盘字节数（配额投影用，替代拍脑袋的像素系数）。

    用与 _extract_thumbnails 批量路径完全相同的滤镜链与编码参数：
      - HDR 主文件：JXL distance=1.0 / yuv420p10le / CICP 标签 / scale_vf
      - SDR 兜底：_shot_vf（tone map + 降噪 + 缩放）/ mjpeg q:v 2
    按 duration 比例在视频前中后各取一帧，取中位数；任一帧失败则该样本作废，
    全部失败返回 None，调用方回退到 _frame_bytes_estimate。
    duration<=0 时退化为按采样序号取秒（短片段兜底）。

    HDR 模式（want_hdr=True 且源片 is_hdr）下 _extract_thumbnails 的 complete
    路径每帧产出两个文件：JXL（HDR 主文件）+ JPG（SDR 兜底，供 <picture> 回退）。
    旧实现只测 JXL，低估约 59%（JPG 兜底与 JXL 同帧号、同分辨率，体积相当），
    导致 10 分钟 1080p 视频投影 6.3 GB、实际 15.4 GB，越过 10 GB 拦截阈值
    却被放行。现在 HDR 时同时测两种格式，返回中位数合计。
    """
    cm = color_meta or {}
    ml = max(64, int(max_length or 1920))
    scale_vf = f"scale='min({ml},iw)':-2:flags=lanczos"
    is_hdr = bool(cm.get("color_transfer") or cm.get("color_primaries"))

    # HDR 路径的编码参数
    hdr_codec_args: list[str] | None = None
    hdr_vf = ""
    if want_hdr and is_hdr:
        prim = str(cm.get("color_primaries") or "bt2020")
        trc = str(cm.get("color_transfer") or "arib-std-b67")
        matrix = str(cm.get("color_space") or "bt2020nc")
        hdr_codec_args = [
            "-c:v", "libjxl", "-distance", "1.0", "-pix_fmt", "yuv420p10le",
            "-color_primaries", prim, "-color_trc", trc, "-colorspace", matrix,
            "-color_range", "tv",
        ]
        hdr_vf = scale_vf  # HDR 基础层不做 tone map，与批量导出一致

    # SDR 兜底始终用 JPG（tone map + 降噪 + 缩放 / mjpeg q:v 2）
    sdr_codec_args = ["-q:v", "2"]
    sdr_vf = _shot_vf(cm, is_hdr, ml)

    # 要测的格式列表：HDR 时 [JXL, JPG]，SDR 时 [JPG]
    probes: list[tuple[str, str, list[str]]] = []
    if hdr_codec_args:
        probes.append(("jxl", hdr_vf, hdr_codec_args))
    probes.append(("jpg", sdr_vf, sdr_codec_args))

    # 每种格式独立采样，取各自中位数，最后求和
    per_format_medians: list[int] = []
    with tempfile.TemporaryDirectory(prefix="frame-probe-") as td:
        td_path = Path(td)
        for ext, vf, codec_args in probes:
            sizes: list[int] = []
            for i in range(samples):
                frac = (i + 1) / (samples + 1)
                t = frac * duration if duration > 0 else float(i + 1)
                fp = td_path / f"probe_{ext}_{i}.{ext}"
                args = [
                    "-y", "-v", "error", "-ss", f"{t:.4f}", "-i", str(video_path),
                    "-frames:v", "1", "-vf", vf, *codec_args, str(fp),
                ]
                ok, _ = _run_ffmpeg(args, timeout=90)
                if ok and fp.exists() and fp.stat().st_size > 0:
                    sizes.append(fp.stat().st_size)
            if not sizes:
                # HDR 的 JXL 测不到（编码器缺失等）不算致命：只测到 JPG 也比没有强
                if ext == "jxl":
                    continue
                return None  # SDR JPG 都测不到 → 放弃，调用方回退到估算
            sizes.sort()
            per_format_medians.append(sizes[len(sizes) // 2])

    if not per_format_medians:
        return None
    return sum(per_format_medians)


def obs_quota_status(projected_bytes: int = 0) -> dict[str, Any]:
    """存储桶配额快照：双桶合计用量、拦截阈值、剩余额度与拦截原因。

    桶容量 20 GB / 拦截阈值 10 GB 来自 settings.obs_quota_mb / obs_block_mb。
    取不到用量时 used=None 且不拦截（开发环境无 obsutil），并在日志中说明。
    """
    # 双桶可能是同一个桶（单桶部署）：同一名字只算一次，避免用量凭空翻倍。
    names = [settings.obs_bucket_upload, settings.obs_bucket_done]
    buckets: dict[str, int] = {}
    for name in dict.fromkeys(n for n in names if n):
        value = bucket_usage_bytes(name)
        if value is not None:
            buckets[name] = value
    usages = list(buckets.values())
    block = max(1, settings.obs_block_mb) * 1024 * 1024
    quota = max(1, settings.obs_quota_mb) * 1024 * 1024
    if not usages:
        _log.info("[OBS] quota guard skipped: bucket usage unavailable")
        return {
            "used": None, "block": block, "quota": quota,
            "available": None, "error": None, "buckets": {},
        }
    used = sum(usages)
    gb = 1024 ** 3
    available = max(0, block - used)
    # 报错必须说清"哪个桶占了多少"：只有一个总数时，用户无法判断是上传桶积压
    # 还是成品桶没删，也没法和控制台逐个核对（2026-11-25 16.9GB 误报就是这么来的）。
    breakdown = "，".join(f"{name} {size / gb:.2f} GB" for name, size in buckets.items())
    error: str | None = None
    if used >= block:
        error = (
            f"存储桶已用 {used / gb:.2f} GB ({breakdown})，"
            f"超过 {settings.obs_block_mb / 1024:.0f} GB 拦截阈值，"
            "请先清理过期产物再提交。"
        )
    elif used + max(0, projected_bytes) > quota:
        error = (
            f"存储桶容量不足：已用 {used / gb:.2f} GB ({breakdown})，本次预计新增 "
            f"{projected_bytes / gb:.2f} GB，超过 {settings.obs_quota_mb / 1024:.0f} GB 总容量。"
        )
    elif used + max(0, projected_bytes) > block:
        error = (
            f"本次预计新增 {projected_bytes / 1024 / 1024:.0f} MB，"
            f"存储桶合计将达 {(used + projected_bytes) / gb:.2f} GB (当前 {breakdown})，"
            f"超过 {settings.obs_block_mb / 1024:.0f} GB 拦截阈值"
            f" (桶容量 {settings.obs_quota_mb / 1024:.0f} GB)。"
            "请降低分辨率 / 帧数，或先清理产物。"
        )
    return {
        "used": used, "block": block, "quota": quota,
        "available": available, "error": error, "buckets": buckets,
    }


def obs_quota_error(projected_bytes: int = 0) -> str | None:
    """兼容入口：只返回拦截文案。"""
    return obs_quota_status(projected_bytes).get("error")


def _plan_frame_cap(
    total_frames: int,
    width: int,
    height: int,
    fmt: str,
    work_dir: Path,
    max_bytes: int | None = None,
) -> tuple[int, str]:
    """按资源预算折算可导出的帧数；总帧数已知且预算足够时返回全片帧数。"""
    budget, reason = _frame_export_budget(work_dir, max_bytes=max_bytes)
    frame_bytes = _frame_bytes_estimate(width, height, fmt)
    # 帧文件 + ZIP 同时存在，按 1.6 倍占用估算
    cap = max(1, int(budget // (frame_bytes * 1.6)))
    if total_frames and cap >= total_frames:
        return total_frames, f"{reason}，预算足够覆盖全片 {total_frames} 帧"
    if not budget:
        return cap, f"资源预算不可用 ({reason})，按 1 帧兜底"
    return cap, (
        f"{reason}，{fmt} 约 {frame_bytes / 1024 / 1024:.2f} MB/帧，"
        f"可容纳 {cap} 帧"
    )


def _probe_dynamic_metadata(path: Path, sample_frames: int = 10) -> dict[str, Any]:
    """探测帧级动态 HDR 元数据（HDR Vivid / CUVA 005.1、HDR10+ 等）。

    通过读取前 N 帧的 frame side_data_list 判定——这是判断一份素材是否为
    「真正带逐帧动态元数据的 HDR Vivid」的决定性判据（不能只看 HLG 标签/文件名）。
    返回 {"is_hdr_vivid", "has_dynamic_metadata", "dynamic_types", "static_types"}。
    """
    empty = {"is_hdr_vivid": False, "has_dynamic_metadata": False,
             "dynamic_types": [], "static_types": []}
    cmd = [
        settings.ffprobe_path, "-v", "error", "-select_streams", "v:0",
        "-read_intervals", f"%+#{max(1, sample_frames)}", "-show_frames",
        "-show_entries", "frame=side_data_list", "-of", "json", str(path),
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False)
        if r.returncode != 0 or not r.stdout.strip():
            return empty
        data = json.loads(r.stdout)
    except Exception:
        return empty

    types: set[str] = set()
    for fr in data.get("frames", []):
        for sd in (fr.get("side_data_list") or []):
            t = str((sd or {}).get("side_data_type", ""))
            if t:
                types.add(t)

    vivid = any(
        ("CUVA" in t and "Vivid" in t) or "DYNAMIC_HDR_VIVID" in t or "HDR Vivid" in t
        for t in types
    )
    dynamic = vivid or any(
        ("HDR10+" in t) or ("Dynamic HDR" in t) or ("2094-40" in t) or ("2094-50" in t)
        for t in types
    )
    static = sorted(t for t in types if ("Mastering display" in t) or ("Content light" in t))
    return {
        "is_hdr_vivid": vivid,
        "has_dynamic_metadata": dynamic,
        "dynamic_types": sorted(types),
        "static_types": static,
    }


def _detect_hdr(stream: dict[str, Any]) -> dict[str, Any]:
    """从 ffprobe video stream 检测 HDR 信息。

    返回:
      {
        "is_hdr": bool,
        "color_primaries": str,
        "color_transfer": str,
        "color_space": str,
        "hdr_type": "HDR10" | "HLG" | "SDR" | "unknown",
      }
    """
    cp = str(stream.get("color_primaries", "")).lower()
    ct = str(stream.get("color_transfer", "")).lower()
    cs = str(stream.get("color_space", "")).lower()

    side = stream.get("side_data_list") or []
    dolby_vision = any("DOVI" in str((item or {}).get("side_data_type", "")) for item in side if isinstance(item, dict))
    dv_profile = dv_level = dv_compat = 0
    for item in side:
        if isinstance(item, dict) and "DOVI" in str(item.get("side_data_type", "")):
            dv_profile = int(item.get("dv_profile") or 0)
            dv_level = int(item.get("dv_level") or 0)
            dv_compat = int(item.get("dv_bl_signal_compatibility_id") or 0)
            break
    # Dolby Vision profile 5 / 8.1 的基础层是 PQ，但源通常不写 transfer 标签。
    # 若沿用下游的 HLG 回退，静帧会被播放器按 HLG 解释，亮度与源明显不符
    # （实测 129 上 4K DV 片源的逐帧 JXL 被标成 arib-std-b67）。
    # 仅当源自己标了 transfer（如 profile 8.4 = HLG）时保留原值。
    if dolby_vision and not ct:
        ct = "smpte2084"
    is_hdr = ct in HDR_TRANSFERS or cp in HDR_PRIMARIES or dolby_vision

    if ct == "smpte2084":
        hdr_type = "HDR10"
    elif ct == "arib-std-b67":
        hdr_type = "HLG"
    elif is_hdr:
        hdr_type = "HDR10"
    else:
        hdr_type = "SDR" if ct in ("bt709", "bt601", "smpte170m") else "unknown"

    if dolby_vision:
        hdr_type = "DolbyVision"
    return {
        "is_hdr": is_hdr,
        "color_primaries": cp,
        "color_transfer": ct,
        "color_space": cs,
        "hdr_type": hdr_type,
        "dolby_vision": dolby_vision,
        "dv_profile": dv_profile,
        "dv_level": dv_level,
        "dv_bl_compatibility_id": dv_compat,
    }


def probe_metadata(path: Path) -> dict[str, Any]:
    """从 ffprobe 结果中提取关键元数据，包括 HDR 检测。"""
    raw = _run_ffprobe(path)
    if not raw:
        return {}
    streams = raw.get("streams", [])
    vs = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    as_ = audio_streams[0] if audio_streams else None
    fmt = raw.get("format", {})
    if not vs:
        return {}
    try:
        duration = float(fmt.get("duration") or vs.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0

    hdr_info = _detect_hdr(vs)

    # HDR 源才探测帧级动态元数据（HDR Vivid / CUVA 005.1）；SDR 跳过，省时
    if hdr_info["is_hdr"]:
        dyn = _probe_dynamic_metadata(path)
    else:
        dyn = {"is_hdr_vivid": False, "has_dynamic_metadata": False,
               "dynamic_types": [], "static_types": []}

    hdr_type = hdr_info["hdr_type"]
    if dyn["is_hdr_vivid"]:
        hdr_type = "HDR Vivid"  # 基础层之上带逐帧 CUVA 005.1 动态元数据

    # 帧率/总帧数：完整逐帧按真实总帧数决策，不再猜 30fps
    fps = 0.0
    rate = str(vs.get("r_frame_rate") or vs.get("avg_frame_rate") or "")
    if "/" in rate:
        num, _, den = rate.partition("/")
        try:
            fps = float(num) / float(den) if float(den) else 0.0
        except (TypeError, ValueError):
            fps = 0.0
    total_frames = 0
    try:
        total_frames = int(vs.get("nb_frames") or 0)
    except (TypeError, ValueError):
        total_frames = 0
    if not total_frames and fps > 0 and duration > 0:
        total_frames = int(round(duration * fps))

    return {
        "duration_seconds": round(duration, 2) if duration > 0 else None,
        "width": int(vs.get("width") or 0) or None,
        "height": int(vs.get("height") or 0) or None,
        "fps": round(fps, 3) if fps > 0 else None,
        "total_frames": total_frames or None,
        "codec": str(vs.get("codec_name") or "")[:24] or None,
        "audio_codec": ((str(as_.get("codec_name") or "")[:24]) or None) if as_ else None,
        "audio_codecs": [str(s.get("codec_name") or "").strip().lower() for s in audio_streams],
        "is_hdr": hdr_info["is_hdr"],
        "dv_profile": hdr_info["dv_profile"],
        "dv_level": hdr_info["dv_level"],
        "dv_bl_compatibility_id": hdr_info["dv_bl_compatibility_id"],
        "hdr_type": hdr_type,
        "color_primaries": hdr_info["color_primaries"],
        "color_transfer": hdr_info["color_transfer"],
        "color_space": hdr_info["color_space"],
        "pix_fmt": str(vs.get("pix_fmt") or ""),
        "is_10bit": ("10" in str(vs.get("pix_fmt") or "")) or ("12" in str(vs.get("pix_fmt") or "")),
        "dolby_vision": hdr_info.get("dolby_vision", False),
        "is_hdr_vivid": dyn["is_hdr_vivid"],
        "has_dynamic_metadata": dyn["has_dynamic_metadata"],
        "dynamic_metadata_types": dyn["dynamic_types"],
        "static_metadata_types": dyn["static_types"],
    }


def _zscale_prim(p: str) -> str:
    return {"bt2020": "2020", "bt2020nc": "2020", "bt2020c": "2020",
            "bt709": "709", "smpte170m": "170m"}.get((p or "").lower(), "input")


def _zscale_matrix(m: str) -> str:
    return {"bt2020nc": "2020_ncl", "bt2020c": "2020_cl", "bt2020": "2020_ncl",
            "bt709": "709", "smpte170m": "170m"}.get((m or "").lower(), "input")


def _build_tonemap_filter(color_meta: dict | None = None) -> str:
    """HDR→SDR tone mapping 正确链：必须线性 + 单精度浮点 + tonemap + bt709 + 8bit。

    注意：仅在“要输出 SDR”时使用；保留 HDR 时绝不调用。
    """
    cm = color_meta or {}
    tin = cm.get("color_transfer") or "arib-std-b67"
    pin = _zscale_prim(cm.get("color_primaries") or "bt2020")
    min_ = _zscale_matrix(cm.get("color_space") or "bt2020nc")
    return (
    # fix-7: 回退 fix-6 的 npl=600 / hable。实测真 HDR Vivid 片源
    # (VID_20250802_220421) 下 Y 均值仅 34.1、83.6% 像素亮度 <40，明显偏暗：
    # HLG 已被 zscale 线性化，再套 filmic(hable) 等于压两次，npl=600 又进一步压暗。
    # 改为 mobius:param=0.3 + desat=0 后稳定提亮 2.4~2.65 倍（84.95s: 27.4->66.1、
    # 169.9s: 12.5->33.3、254.9s: 21.0->54.8），验收按「同帧新旧对比 >=2x」的相对断言，
    # 不用绝对亮度阈值（绝对亮度随内容变化，暗场帧本身就只有十几）。
    # fix-8: npl 100 -> 150。舞台大屏是高饱和蓝，desat=0 保饱和会让蓝通道先顶到 255：
    # 实测「任一通道 >=254」占比在 84.95s 帧达 9.20%、320s 全亮帧达 11.12%，屏上渐变糊成一片。
    # npl=150 后降到 3.79% / 5.23%（约减半），代价是整体亮度降 9~12%（Yavg 66.2->59.0），
    # 仍比旧 hable/npl=600（Yavg 34.1）亮 1.7 倍。npl 再往上（160 / 200）边际递减，故取 150。
        f"zscale=tin={tin}:pin={pin}:min={min_}:t=linear:npl=150,"
        "format=gbrpf32le,"
        "tonemap=tonemap=mobius:param=0.3:desat=0,"
        "zscale=p=bt709:t=bt709:m=bt709:r=tv,"
        "format=yuv420p"
    )


def _shot_vf(
    color_meta: dict | None, is_hdr: bool, max_length: int = 1920,
) -> str:
    """抽帧统一滤镜：HDR 源先 tone map 再温和降噪，SDR 源只缩放。

    mpc.thumbnail 与 media.gif / media.frames / media.resize 共用本函数。
    这三条分支原来直接 `ffmpeg -ss -i -frames:v 1 x.png`，绕过 tone map：
    HLG 源直出 GIF/PNG 会发闷偏暗，PQ 源更糟，且与截图链路形成两套色彩口径。
    max_length<=0 时只做色彩处理、不缩放（供 media.resize 先取原尺寸帧）。
    """
    parts: list[str] = []
    if is_hdr:
        parts.append(_build_tonemap_filter(color_meta))
        parts.append("hqdn3d=8:6:12:9")
    if max_length and max_length > 0:
        parts.append(f"scale='min({int(max_length)},iw)':-2:flags=lanczos")
    return ",".join(parts) if parts else "null"



def _build_transcode_args(
    input_path: Path,
    output_path: Path,
    target_mb: float | None,
    duration: float,
    source_size_mb: float,
    watermark_path: Path | None = None,
    watermark_position: str = "BottomRight",
    watermark_text: str = "",
    width: int = 1280,
    height: int = 720,
    is_hdr: bool = False,
    color_meta: dict | None = None,
    preserve_hdr: bool = True,
    target_height: int = 0,
    wm_style: str = "text",
    wm_opacity: float = 1.0,
    wm_extra: dict | None = None,
    container: str = "mp4",
    src_audio_codec: str | list[str] | tuple[str, ...] | None = "",
) -> list[str]:
    """构建 ffmpeg 参数。

    preserve_hdr=True 且源是 HDR 时：不做任何 tonemap/scale/format 转换，
    用 libx265 + yuv420p10le + 源色彩标签，保 HDR 原样。否则走 SDR 路径。

    container 决定输出容器（mp4/mkv/mov）。`-tag:v hvc1` 与 `-movflags` 是
    mov/mp4 这一族复用器的选项（mov 也认），只有 matroska 两个都不认，必须摘掉：
      - `-tag:v hvc1`   QuickTime/Safari 靠它认 HEVC，缺了 HDR 会黑屏
      - `-movflags`     faststart，让网页能边下边播
    """
    cm = color_meta or {}
    prim = cm.get("color_primaries") or "bt709"
    trc = cm.get("color_transfer") or "bt709"
    matrix = cm.get("color_space") or "bt709"
    preserve = bool(preserve_hdr and is_hdr)
    # `-movflags` 与 `-tag:v hvc1` 由 mov/mp4 共用的复用器（movenc）提供，
    # **mov 也支持**，只有 matroska 两个都不认。hvc1 对 HDR 尤其关键：
    # QuickTime / Safari 靠这个 tag 认 HEVC，缺了会直接拒播或黑屏。
    # （2026-11-28 修正：上一版写成 container == "mp4"，把 mov 也误伤了。）
    _is_mov_family = str(container or "mp4").lower() in _MOV_FAMILY_CONTAINERS
    audio_args = _audio_args_for_container(container, src_audio_codec)

    # 构建 scale 滤镜（target_height > 0 时缩放，保持宽高比）
    # H.264/H.265 的 yuv420p/yuv420p10le 要求宽高均为偶数；奇数会让编码器直接报
    #   -22（"Could not open encoder before EOF / Nothing was written"）而整单失败。
    # 真实案例 2026-12-12：1080×1919 竖版手机图转码失败。这里统一保证输出尺寸取偶：
    #   - 有 target_height 缩放：scale=-2 已把宽取偶，仅当目标高为奇数时末尾补一次取偶；
    #   - 无缩放：源宽或高为奇数才强制取偶；偶数源保持原样（不产生多余缩放，测试不受影响）。
    if target_height and target_height > 0:
        scale_filter = f"scale=-2:{target_height}:flags=lanczos"
        if int(target_height) % 2:
            scale_filter += ",scale=trunc(iw/2)*2:trunc(ih/2)*2"
    elif (width and int(width) % 2) or (height and int(height) % 2):
        scale_filter = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    else:
        scale_filter = ""
    _tonemap = _build_tonemap_filter(cm) if (is_hdr and not preserve) else ""
    used_complex = False

    args = ["-i", str(input_path)]
    _wpos = str(watermark_position or "").lower().replace("-", "")
    _is_scroll = "scroll" in _wpos
    _style = str(wm_style or "text").lower()
    wm_extra = wm_extra or {}

    # 全屏斜纹水印：tile 循环铺满整屏，无位置概念。
    # （invisible 不再走这里：图片走盲水印，视频跳过，压根没有 tile。）
    if _style == "tiled" and watermark_path:
        # 强度只在这里乘一次（tile 是不透明遮罩）
        opacity = wm_opacity if 0 < wm_opacity <= 1 else 0.20
        _pre = f"[0:v]{_tonemap}[vtm];" if _tonemap else ""
        _src = "[vtm]" if _tonemap else "[0:v]"
        overlay = (
            f"{_pre}[1:v]format=rgba,loop=loop=-1:size=1,"
            f"colorchannelmixer=aa={opacity:.4f}[wm];"
            f"{_src}[wm]overlay=0:0:shortest=1:format=auto"
            f"{',' + scale_filter if scale_filter else ''}[v]"
        )
        args.extend([
            "-i", str(watermark_path),
            "-filter_complex", overlay,
            "-map", "[v]", "-map", "0:a?",
        ])
        used_complex = True
    elif _is_scroll and watermark_path:
        # 图片水印滚动：overlay x 用 mod(t*speed, W+w)-w 实现从右进入向左滚出
        speed = max(80, width // 6)
        y_expr = "(H-h)/2" if "center" in _wpos else "H-h-20"
        _pre = f"[0:v]{_tonemap}[vtm];" if _tonemap else ""
        _src = "[vtm]" if _tonemap else "[0:v]"
        overlay = (
            f"{_pre}[1:v]format=rgba[wm];"
            f"{_src}[wm]overlay=x='mod(t*{speed}\\,W+w)-w':y={y_expr}:format=auto"
            f"{',' + scale_filter if scale_filter else ''}[v]"
        )
        args.extend([
            "-i", str(watermark_path),
            "-filter_complex", overlay,
            "-map", "[v]", "-map", "0:a?",
        ])
        used_complex = True
    elif _is_scroll and watermark_text and _style not in INVISIBLE_STYLES:
        # 文字滚动水印：drawtext 动态 x。
        # 隐形两档在视频上必须彻底跳过：_prepare_watermark_asset 已把这类 text 清空，
        # 这里再挡一次，防止将来有调用点绕过素材准备、直接传 text+invisible 进来
        # 把"隐形水印"烧成一行看得见的滚动字（图片链 watermark_image 有同样的早退）。
        fontfile = _resolve_cjk_font()
        font_size = max(22, round(max(width, height) * 0.036))
        margin = max(16, round(height * 0.05))
        _wm_txt = output_path.parent / "_scroll_wm.txt"
        _wm_txt.write_text(watermark_text, encoding="utf-8")
        scroll_speed = max(80, width // 6)
        # y 位置：CenterScroll → 垂直居中，普通 Scroll → 底部
        _is_center_scroll = "center" in _wpos
        y_expr = "(H-text_h)/2" if _is_center_scroll else f"H-text_h-{margin}"
        # 滚动方向：ltr = 从左到右，rtl = 从右到左
        _scroll_dir = str(wm_extra.get("scroll_dir", "rtl") or "rtl")
        if _scroll_dir == "ltr":
            # 从左到右：x = mod(t*speed, W+text_w) - text_w
            x_expr = f"mod(t*{scroll_speed}\\,w+text_w)-text_w"
        else:
            # 从右到左：x = W - mod(t*speed, W+text_w)
            x_expr = f"w-mod(t*{scroll_speed}\\,w+text_w)"
        drawtext = (
            f"drawtext=textfile='{_ffmpeg_filter_path(_wm_txt)}':fontcolor=0xB0B0B0:fontsize={font_size}"
            f":borderw=2:bordercolor=black@0.55"
            f":x={x_expr}:y={y_expr}:expansion=none"
        )
        if fontfile:
            drawtext += f":fontfile='{_ffmpeg_filter_path(fontfile)}'"
        vf_scroll = drawtext
        if scale_filter:
            vf_scroll += f",{scale_filter}"
        args.extend(["-vf", vf_scroll, "-map", "0:v:0", "-map", "0:a?"])
    elif watermark_path:
        # 固定位置水印（文字 PNG 或用户上传图片素材）
        margin = max(16, round(width * 0.022))
        if "center" in _wpos:
            x = "(W-w)/2"
            y = "(H-h)/2"
        else:
            x = f"W-w-{margin}" if "right" in _wpos else f"{margin}"
            y = f"H-h-{margin}" if "bottom" in _wpos else f"{margin}"
        _pre = f"[0:v]{_tonemap}[vtm];" if _tonemap else ""
        _src = "[vtm]" if _tonemap else "[0:v]"
        args.extend([
            "-i", str(watermark_path),
            "-filter_complex", f"{_pre}{_src}[1:v]overlay={x}:{y}:format=auto{(',' + scale_filter) if scale_filter else ''}[v]",
            "-map", "[v]", "-map", "0:a?",
        ])
        used_complex = True
    else:
        args.extend(["-map", "0:v:0", "-map", "0:a?"])

    high_quality = not (target_mb and target_mb > 0 and duration > 0)

    if preserve:
        if scale_filter and not used_complex:
            args.extend(["-vf", scale_filter])
        args.extend([
            "-c:v", "libx265",
            "-preset", "medium" if high_quality else "veryfast",
            "-pix_fmt", "yuv420p10le",
            "-x265-params",
            f"colorprim={prim}:transfer={trc}:colormatrix={matrix}:range=limited",
            "-color_primaries", prim, "-color_trc", trc, "-colorspace", matrix,
            "-color_range", "tv",
            *audio_args,
            "-fps_mode", "passthrough",
        ])
        if _is_mov_family:
            # hvc1 让 QuickTime/Safari 认 HDR；faststart 让网页边下边播。
            # 换到 mkv 时这两项必须摘掉，否则复用器直接报未知选项。
            args.extend(["-tag:v", "hvc1", "-movflags", "+faststart"])
        if not high_quality:
            target_kbps = (target_mb * 8 * 1024) / duration
            video_kbps = max(160, min(20000, target_kbps * 0.6))
            args.extend(["-b:v", f"{round(video_kbps)}k"])
        else:
            args.extend(["-crf", "20"])
    else:
        if not used_complex:
            vf_parts = []
            if is_hdr:
                vf_parts.append(_build_tonemap_filter(cm))
            if scale_filter:
                vf_parts.append(scale_filter)
            if vf_parts:
                args.extend(["-vf", ",".join(vf_parts)])
        args.extend([
            "-c:v", "libx264",
            "-preset", "medium" if high_quality else "veryfast",
            "-pix_fmt", "yuv420p",
            "-color_primaries", "bt709", "-color_trc", "bt709",
            "-colorspace", "bt709", "-color_range", "tv",
            *audio_args,
            "-fps_mode", "passthrough",
        ])
        if _is_mov_family:
            args.extend(["-movflags", "+faststart"])
        if not high_quality:
            source_kbps = (source_size_mb * 8 * 1024) / duration if duration > 0 else 0
            target_kbps = (target_mb * 8 * 1024) / duration
            cap = source_kbps * 0.92 if source_kbps > 0 else target_kbps
            video_kbps = max(160, min(8000, min(target_kbps - 96, cap)))
            args.extend(["-b:v", f"{round(video_kbps)}k",
                         "-maxrate", f"{round(video_kbps * 1.15)}k",
                         "-bufsize", f"{round(video_kbps * 2)}k"])
        else:
            args.extend(["-crf", "18"])

    args.extend(["-y", str(output_path)])
    return args



_CJK_FONT_CANDIDATES = [
    "/usr/share/fonts/harmonyos/HarmonyOS_Sans_SC_Regular.ttf",
    "/usr/share/fonts/harmonyos/HarmonyOS_Sans_SC_Bold.ttf",
    "/workspace/persist/fonts/ukai.ttc",
    "/usr/share/fonts/cjkuni-ukai/ukai.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
]


def _resolve_cjk_font() -> str | None:
    """定位一个支持中文的字体文件，供 ffmpeg drawtext 使用。

    优先级：仓库自带字体（相对工程目录解析，不依赖部署路径）→ 常见系统字体。
    旧实现把 /workspace/yanlian/... 写死，换部署目录就会退回默认字体，中文变成方框。
    """
    bundled = (
        Path(__file__).resolve().parent.parent / "static" / "fonts"
        / "HarmonyOS_Sans_SC_Regular.ttf"
    )
    if bundled.exists():
        return str(bundled)
    for candidate in _CJK_FONT_CANDIDATES:
        if Path(candidate).exists():
            return candidate
    project_fonts = Path(__file__).resolve().parent.parent / "static" / "fonts"
    for pattern in (
        str(project_fonts / "*HarmonyOS*SC*Regular*.ttf"),
        "/usr/share/fonts/**/*HarmonyOS*SC*Regular*.ttf",
        "/usr/share/fonts/**/*CJK*.ttc",
        "/usr/share/fonts/**/*CJK*.otf",
        "/usr/share/fonts/**/ukai.ttc",
        "/usr/share/fonts/**/wqy*.ttc",
    ):
        for match in glob.glob(pattern, recursive=True):
            return match
    return None


def _ffmpeg_filter_path(path: str | Path) -> str:
    """把本机路径转成 filter 参数可用的形式：正斜杠 + 转义盘符冒号。

    filtergraph 里 ':' 是选项分隔符，Windows 的 C:\\... 不转义会报
    "No option name near ..."。Linux 路径不含冒号，转换后保持不变。
    """
    text = str(path).replace("\\", "/")
    return text.replace(":", "\\:")


def _tiled_geometry(
    width: int, height: int, spacing: int, style: str = "tiled"
) -> tuple[int, int]:
    """按画面尺寸等比换算斜纹的线距与线宽，返回 (spacing, line_w)。

    线距固定 24 px 时，1080p 上是 80 条清晰的斜线，到 4096² 就变成 170 条 3 px
    细线：缩略图上一平均只剩一层淡淡的灰，用户看到的第一反应是"斜纹根本没加上"
    （2026-11-23 实测 4096×4096 像素画，报告里 watermark_count=6 但肉眼看不出斜纹）。

    以 1080p 为基准等比放大，保证不同分辨率下"看上去的密度"一致；小图不缩小
    （scale 下限 1.0），否则 320 px 缩略图上的线会细到 1 px 以下而消失。
    """
    base_w = 3 if style == "tiled" else 2
    if width <= 0 or height <= 0:
        return max(4, int(spacing)), base_w
    scale = max(1.0, min(int(width), int(height)) / 1080)
    return max(4, int(round(spacing * scale))), max(1, int(round(base_w * scale)))


def _create_pattern_tile(
    output_path: Path,
    style: str = "tiled",
    angle_deg: float = 45,
    spacing: int = 24,
    color: str = "0xFFFFFF",
    alpha: int = 255,
    width: int = 0,
    height: int = 0,
    text: str = "",
    font_size: int = 0,
) -> bool:
    """生成可平铺的水印图案（PNG/RGBA），返回遮罩是否真的落盘。

    style=tiled     —— 全屏斜纹：**斜排重复文字** + 更淡的同角度细斜线
    style=invisible —— 弱可见水印，细密斜线（叠加时取低 opacity）

    为什么斜纹必须带字：旧实现只画线不画字，用户看到的第一反应是"全屏斜纹
    还真的是全屏斜纹啊，字都没有？"—— 只有规律条纹，既不像水印也不说明归属。
    现在文字按 angle 旋转后平铺，线条退到 80/255 当底纹。

    产物是**不透明遮罩**：线 alpha 恒为 255，`alpha` 参数仅为兼容旧调用保留。
    可见强度由叠加方的 colorchannelmixer=aa=<opacity> 决定，且只乘一次 —— 乘两次
    会让隐形水印只剩 0.6%，在纯色区域被舍入抹平（见 §14）。

    传入 width/height 时直接按整幅画面尺寸生成：旧实现只生成 spacing×4 的
    小 tile，overlay 放在 0:0，结果"全屏斜纹"实际只有左上角一小块
    （2026-11-21 实测 PSNR：角落 34 dB / 其余 46 dB）。

    生成方式按相位是否整周期分两路（见下方 `_PERIODIC_PHASES`），整周期走
    "最小单元 + tile 铺满"，结果与整幅直接 geq 逐像素等价但便宜三个数量级。

    geq 表达式必须写全 r/g/b 四通道，否则 ffmpeg 报
    'A luminance or RGB expression is mandatory'（实测）。
    45°/-45° 用 X+Y / X-Y 实现；其他角度用 tan(angle) 近似。
    """
    import math

    # 解析颜色 0xRRGGBB
    try:
        cval = int(str(color).replace("0x", "").replace("#", ""), 16)
        r, g, b = (cval >> 16) & 0xFF, (cval >> 8) & 0xFF, cval & 0xFF
    except (ValueError, TypeError):
        r = g = b = 255

    # 兜底：斜纹的文案为空时用默认文案，绝不退化成"只有斜线"。
    # 上游（LLM 计划 / 前端手填 / 复校验）任何一处把 text 传成空串，这里都接住。
    if style == "tiled" and not str(text or "").strip():
        text = DEFAULT_WATERMARK_TEXT

    # 斜纹相位表达式：45°→X+Y，-45°→X-Y，其他→X+tan(a)*Y
    a = float(angle_deg) % 180
    if abs(a - 45) < 3:
        phase = "X+Y"
    elif abs(a - 135) < 3:
        phase = "X-Y"
    elif a < 1:
        phase = "Y"
    elif abs(a - 90) < 1:
        phase = "X"
    else:
        import math
        phase = f"X+{math.tan(math.radians(a)):.4f}*Y"

    if width > 0 and height > 0:
        tile_w, tile_h = int(width), int(height)
    else:
        # 未给画面尺寸时退回小 tile（仅用于需要平铺的旧调用）
        tile_w = tile_h = max(32, int(spacing) * 4)
    spacing, line_w = _tiled_geometry(width, height, spacing, style)
    # 这个 PNG 只当"遮罩"用：线完全不透明，真实可见强度由叠加时的
    # colorchannelmixer=aa=<opacity> 决定，只乘一次。
    #
    # 旧实现把强度写进 tile（invisible 固定 20/255、tiled 用传入 alpha），叠加时
    # 又乘一次 opacity，实际强度 = 20/255 × 0.08 ≈ 0.63%：在纯色块上 0.08 个灰阶
    # 会被整数舍入抹掉，实测"加与不加一个像素都没变"，水印等于没加（2026-11-21）。
    a_hi = 255
    # 斜纹铺底时压到 80/255：文字才是主体，线条只负责"斜纹"这个视觉印象
    line_alpha = 80 if (style == "tiled" and str(text or "").strip()) else a_hi
    # geq 四通道：r/g/b 跟着 a 一起归零。只写 a 而 r/g/b 恒为 255 时，overlay
    # 的 straight alpha 会把"透明但有颜色"的像素掺进来（实测整幅泛白）。
    # 逗号必须转义成 `\,`，否则会被当成 filtergraph 的滤镜分隔符。
    cond = f"lt(mod({phase}\\,{spacing})\\,{line_w})"
    ge = (
        f"geq=r='if({cond}\\,{r}\\,0)':g='if({cond}\\,{g}\\,0)':b='if({cond}\\,{b}\\,0)':"
        f"a='if({cond}\\,{line_alpha}\\,0)'"
    )
    args = _pattern_tile_args(
        ge, tile_w, tile_h, spacing, phase, output_path
    )
    ok, msg = _run_ffmpeg(args, timeout=_pattern_tile_timeout(phase))
    if not ok:
        _log.warning(f"[Watermark] pattern tile generate failed: {msg[:300]}")
        return False

    if style == "tiled" and str(text or "").strip() and width > 0 and height > 0:
        # 第二层：斜排重复文字；与斜线层按原位置合成，最终仍是一张遮罩
        words = output_path.with_name(output_path.stem + "_words.png")
        _create_tiled_text_layer(
            words, width, height, text, angle_deg, color, font_size
        )
        if words.exists():
            merged = output_path.with_name(output_path.stem + "_merged.png")
            ok, msg = _run_ffmpeg(
                [
                    "-i", str(output_path), "-i", str(words),
                    "-filter_complex", "[0][1]overlay=0:0:format=auto",
                    "-frames:v", "1", "-y", str(merged),
                ],
                timeout=60,
            )
            if ok and merged.exists():
                merged.replace(output_path)
            else:
                _log.warning(f"[Watermark] tiled text merge failed: {msg[:300]}")
            merged.unlink(missing_ok=True)
            words.unlink(missing_ok=True)
    return output_path.exists() and output_path.stat().st_size > 0


# 相位表达式在 X、Y 两个方向都以 spacing 为周期的写法。
# mod(a,b) 在 ffmpeg 里是 a-b*floor(a/b)，对正 b 恒落在 [0,b)，所以
# mod(X-Y, spacing) 与 mod(X+Y, spacing) 都是非负且按 spacing 周期；
# 于是 (x+y) mod s == ((x mod s)+(y mod s)) mod s，平铺最小单元与整幅计算等价。
_PERIODIC_PHASES = ("X+Y", "X-Y", "X", "Y")


def _pattern_tile_timeout(phase: str) -> int:
    """整周期走最小单元（便宜），任意角度仍需整幅 geq（贵），超时给够。"""
    return 60 if phase in _PERIODIC_PHASES else 180


def _pattern_tile_args(
    ge: str, tile_w: int, tile_h: int, spacing: int, phase: str, output_path: Path
) -> list[str]:
    """拼斜纹遮罩的 ffmpeg 参数。

    整周期相位（45°/135°/轴向）只算一个 spacing×spacing 的最小单元，再用
    `loop` + `tile` 铺满并裁到画面尺寸：与"整幅直接 geq"逐像素等价，
    计算量却从 W×H 降到 spacing²（4096² 上约 2000 倍）。整幅 geq 是单线程
    逐像素表达式，在低配 ARM 上会顶穿超时，而超时后旧实现只打一行 info
    就 return —— 调用方拿到不存在的文件、任务照样报成功。
    """
    if phase in _PERIODIC_PHASES:
        import math

        unit = max(1, int(spacing))
        cols = max(1, math.ceil(tile_w / unit))
        rows = max(1, math.ceil(tile_h / unit))
        src = f"color=c=black@0:s={unit}x{unit}:d=0.04,format=rgba"
        # tile 要凑满 cols×rows 帧才吐一帧，单帧输入必须先 loop 出足够的份数。
        # crop 的 x/y 默认是居中（(in-out)/2），不显式写 x=0:y=0 会让图案整体偏移。
        vf = (
            f"{ge},format=rgba,loop=loop={cols * rows - 1}:size=1:start=0,"
            f"tile={cols}x{rows}:padding=0:margin=0,"
            f"crop={tile_w}:{tile_h}:x=0:y=0,format=rgba"
        )
    else:
        # 任意角度 X+tan(a)*Y 在 Y 方向不整周期，最小单元拼不起来，只能整幅算。
        src = f"color=c=black@0:s={tile_w}x{tile_h}:d=0.04,format=rgba"
        vf = f"{ge},format=rgba"
    return [
        "-f", "lavfi", "-i", src,
        "-vf", vf,
        "-frames:v", "1", "-y", str(output_path),
    ]


def _create_tiled_text_layer(
    output_path: Path,
    width: int,
    height: int,
    text: str,
    angle_deg: float,
    color: str = "0xFFFFFF",
    font_size: int = 0,
) -> None:
    """斜排重复文字层（PNG/RGBA），作为"全屏斜纹"的主体。

    做法是 **drawtext → rotate → loop → tile → crop**：
    先把文案画进一个单元格，整格按 `-angle` 旋转，再复制成 cols×rows 的网格，
    最后裁到画面尺寸。相比"逐条 drawtext 手算坐标"，网格间距天然均匀，
    也不用担心文案长度变化时坐标算错。

    关键坑（实测）：`rotate` 的 `ow=rotw(iw)` 是**错的** —— `rotw()` 的参数是
    角度，不是宽度。写成 `rotw(iw)` 会得到一张 275×455 的怪图，后续 tile/crop
    直接报 "Invalid too big or non positive size"。必须 `ow=rotw(<弧度>)`。
    """
    import math

    fontfile = _resolve_cjk_font()
    if not fontfile:
        _log.info("[Watermark] no CJK font, skip tiled text layer")
        return
    # 审计 S2-13：规划层已做白名单，执行层再兜一次——
    # 任何一层漏网都不会把原始字符串拼进 filtergraph。
    color = sanitize_font_color(color)
    try:
        cval = int(str(color).replace("0x", "").replace("#", ""), 16)
        _r, _g, _b = (cval >> 16) & 0xFF, (cval >> 8) & 0xFF, cval & 0xFF
    except (ValueError, TypeError):
        pass  # 颜色非法时沿用传入的 color 串，drawtext 会自行回落到默认值

    fs = int(font_size) if font_size and font_size > 0 else max(
        24, round(min(width, height) * 0.024)
    )
    # 单元格：一行文案 + 上下留白。宽度按字符数估（中文等宽），宁可宽一点，
    # 免得长文案被 x=(w-text_w)/2 的负偏移裁掉两端。
    cell_w = int(fs * (len(text) * 1.10 + 2.2))
    cell_h = int(fs * 2.0)
    rad = math.radians(-float(angle_deg))
    rot_w = int(abs(cell_w * math.cos(rad)) + abs(cell_h * math.sin(rad))) + 2
    rot_h = int(abs(cell_w * math.sin(rad)) + abs(cell_h * math.cos(rad))) + 2
    # rotate 后每格的实际尺寸比 rot_w/rot_h 预估略小（ffmpeg 的 rotw()/roth() 会向下取整），
    # 只按 ceil 铺会得到比画面小 1~2px 的网格，crop=width:height 越界 → ffmpeg -22（Nothing was written）。
    # 2026-12-13：1080x1919 时 5x8 网格实际仅 1195x1912 < 画面高 1919，crop 失败。多铺一格(+1)保证覆盖。
    cols = max(1, math.ceil(width / rot_w) + 1)
    rows = max(1, math.ceil(height / rot_h) + 1)

    text_file = output_path.with_suffix(".txt")
    text_file.write_text(text, encoding="utf-8")
    drawtext = (
        f"drawtext=textfile='{_ffmpeg_filter_path(text_file)}'"
        f":fontfile='{_ffmpeg_filter_path(fontfile)}'"
        f":fontcolor={color}:fontsize={fs}"
        f":borderw={max(2, fs // 40)}:bordercolor=black@0.45"
        f":x=(w-text_w)/2:y=(h-text_h)/2:expansion=none"
    )
    vf = (
        f"{drawtext},format=rgba,"
        f"rotate={rad:.6f}:ow=rotw({rad:.6f}):oh=roth({rad:.6f}):c=black@0,"
        f"loop=loop={cols * rows - 1}:size=1:start=0,"
        f"tile={cols}x{rows}:padding=0:margin=0,"
        f"crop={width}:{height},format=rgba"
    )
    args = [
        "-f", "lavfi", "-i", f"color=c=black@0.0:s={cell_w}x{cell_h}:d=0.04,format=rgba",
        "-vf", vf, "-frames:v", "1", "-y", str(output_path),
    ]
    ok, msg = _run_ffmpeg(args, timeout=60)
    text_file.unlink(missing_ok=True)
    if not ok:
        _log.info(f"[Watermark] tiled text layer failed: {msg[:300]}")


def _create_watermark_png(
    width: int, height: int, text: str, output_path: Path
) -> None:
    """生成透明背景、白字带描边、支持中文的水印 PNG（无底色）。"""
    font_size = max(22, round(max(width, height) * 0.036))
    fontfile = _resolve_cjk_font()
    text_file = output_path.with_suffix(".txt")
    text_file.write_text(text, encoding="utf-8")
    box_w = int(len(text) * font_size * 1.08) + font_size * 2
    box_h = int(font_size * 1.9)
    drawtext = (
        f"drawtext=textfile='{_ffmpeg_filter_path(text_file)}':fontcolor=0xB0B0B0:fontsize={font_size}"
        f":borderw=2:bordercolor=black@0.55"
        f":x=(w-text_w)/2:y=(h-text_h)/2:expansion=none"
    )
    if fontfile:
        drawtext += f":fontfile='{_ffmpeg_filter_path(fontfile)}'"
    args = [
        "-f", "lavfi", "-i",
        f"color=c=black@0.0:s={box_w}x{box_h}:d=0.04,format=rgba",
        "-vf", drawtext + ",format=rgba",
        "-frames:v", "1",
        "-y", str(output_path),
    ]
    ok, msg = _run_ffmpeg(args, timeout=30)
    if not ok:
        _log.info(f"[Watermark] generate failed: {msg[:300]}")


def watermark_image(
    src: Path,
    out: Path,
    *,
    watermark_path: Path | None = None,
    position: str = "BottomRight",
    text: str = "",
    style: str = "text",
    opacity: float = 0.0,
    extra: dict | None = None,
    width: int = 0,
    height: int = 0,
    pix_fmt: str = "",
) -> dict[str, Any]:
    """给单张图片叠加水印，产物仍是图片（不是视频）。

    单图源没有"帧"和"时长"概念：旧实现直接走视频编码链，实测产出一个
    nb_frames=1、duration=0.04 的 mp4，还把 RGB 压成 yuv420p，等于把 4K 图
    变成一段 0.04 秒的废片。这里按图片重编码：
      - tiled / invisible —— 整幅平铺（tile 由调用方按画面尺寸生成）
      - text / image      —— 按 position 常量叠加
    位深高于 8 bit 时用 rgba64 工作格式，避免 16-bit PNG 被静默降位深。
    """
    deep = _is_deep_pix_fmt(pix_fmt)
    work_fmt = "rgba64" if deep else "rgba"
    ext = out.suffix.lower()
    wpos = str(position or "").lower().replace("-", "")
    wm_style = str(style or "text").lower()
    out.parent.mkdir(parents=True, exist_ok=True)

    # 隐形水印走 DWT-DCT 盲水印，不再叠图案。
    # 图案在 8-bit 图上做不到"既看不见又测得出"：<3% 会被舍入抹平，≥3% 已能看出条纹。
    # 两档：invisible 只嵌亮度（护画质）、invisible_robust 三通道全嵌（抗压缩）。
    if wm_style in INVISIBLE_STYLES:
        from .invisible_wm import embed as _embed_blind

        blind = _embed_blind(src, out, text, robust=(wm_style == "invisible_robust"))
        if "error" in blind:
            return {"error": blind["error"]}
        blind["bytes"] = out.stat().st_size
        if not blind.get("warnings"):
            blind.pop("warnings", None)  # 空列表不要往下传，免得前端显示空提示
        return blind

    args = ["-i", str(src)]
    vf = ""
    graph = ""
    warnings: list[str] = []
    use_avifenc = ext == ".avif" and avif_encoder_available()
    encode_ext = ".png" if use_avifenc else ext
    # AVIF + avifenc：真透明；AVIF 无 avifenc / JPG：丢 alpha，必须合成白底
    is_lossy_alpha = ext in (".jpg", ".jpeg") or (ext == ".avif" and not use_avifenc)
    if is_lossy_alpha and _image_has_alpha(src):
        warnings.append(
            f"{ext.lstrip('.').upper()} 输出不保留透明通道：透明区域已合成到白色背景；"
            "需要保留透明请选 PNG 或 WebP。"
        )
    if watermark_path is not None and watermark_path.exists():
        if wm_style == "tiled":
            # 同上：tile 是不透明遮罩，强度只在这里乘一次。
            # tiled 默认 0.20：斜排文字是主体，0.12 时在浅色背景上几乎读不出字。
            op = opacity if 0 < opacity <= 1 else 0.20
            graph = (
                f"[0:v]format={work_fmt}[base];"
                f"[1:v]format={work_fmt},colorchannelmixer=aa={op:.4f}[wm];"
                f"[base][wm]overlay=0:0:format=auto[v]"
            )
        else:
            margin = max(16, round((width or 1280) * 0.022))
            if "center" in wpos:
                x, y = "(W-w)/2", "(H-h)/2"
            else:
                x = f"W-w-{margin}" if "right" in wpos else f"{margin}"
                y = f"H-h-{margin}" if "bottom" in wpos else f"{margin}"
            graph = (
                f"[0:v]format={work_fmt}[base];"
                f"[1:v]format={work_fmt}[wm];"
                f"[base][wm]overlay={x}:{y}:format=auto[v]"
            )
        args += ["-i", str(watermark_path)]
    elif text and wm_style not in INVISIBLE_STYLES:
        # 没有 PNG 素材（例如滚动文字样式落在静图上）：滚动对单图无意义，落成静态文字。
        # 隐形两档在上面已提前 return，这里再排一次是防回归：万一将来有人挪走那段
        # 早退，也不能把"隐形水印"烧成一行看得见的文字。
        fontfile = _resolve_cjk_font()
        font_size = max(22, round(max(width or 1280, height or 720) * 0.036))
        margin = max(16, round((height or 720) * 0.05))
        txt = out.parent / "_still_wm.txt"
        txt.write_text(text, encoding="utf-8")
        drawtext = (
            f"drawtext=textfile='{_ffmpeg_filter_path(txt)}':fontcolor=0xB0B0B0"
            f":fontsize={font_size}:borderw=2:bordercolor=black@0.55"
            f":x=(w-text_w)/2:y=h-text_h-{margin}:expansion=none"
        )
        if fontfile:
            drawtext += f":fontfile='{_ffmpeg_filter_path(fontfile)}'"
        vf = drawtext

    codec_args = {
        ".png": ["-c:v", "png", "-pix_fmt", "rgba64be" if deep else "rgba"],
        ".jpg": ["-c:v", "mjpeg", "-q:v", "2", "-pix_fmt", "yuvj444p"],
        ".jpeg": ["-c:v", "mjpeg", "-q:v", "2", "-pix_fmt", "yuvj444p"],
        ".webp": ["-c:v", "libwebp", "-quality", "92", "-pix_fmt", "yuva420p"],
        # 本机 ffmpeg 的 AVIF 输出不保留 alpha（解码后全 255），因此与 JPG 同路：先合成白底
        ".avif": ["-c:v", "libaom-av1", "-crf", "30", "-cpu-used", "4",
                  "-still-picture", "1", "-pix_fmt", "yuv420p"],
    }.get(encode_ext, ["-c:v", "png", "-pix_fmt", "rgba64be" if deep else "rgba"])
    if is_lossy_alpha:
        # 透明像素合成到白底；没有水印/文字时也要走这条链
        if graph:
            graph = f"{graph};[v]{_FLATTEN_ON_WHITE}[vflat]"
        elif vf:
            vf = f"{vf},{_FLATTEN_ON_WHITE}"
        else:
            vf = _FLATTEN_ON_WHITE
    if graph:
        args += ["-filter_complex", graph, "-map", "[vflat]" if is_lossy_alpha else "[v]"]
    elif vf:
        args += ["-vf", vf]
    encode_target = out.with_name(f".{out.stem}_avif_src.png") if use_avifenc else out
    args += ["-frames:v", "1", *codec_args, "-y", str(encode_target)]

    ok, msg = _run_ffmpeg(args, timeout=180)
    if ok and use_avifenc:
        ok, msg = _run_avifenc(encode_target, out)
        encode_target.unlink(missing_ok=True)
    elif use_avifenc:
        encode_target.unlink(missing_ok=True)
    if not ok or not out.exists():
        return {"error": f"图片水印处理失败: {msg[-300:]}"}
    payload: dict[str, Any] = {"ok": True, "bytes": out.stat().st_size}
    if warnings:
        payload["warnings"] = warnings
    return payload


def _extract_thumbnails(
    video_path: Path,
    output_dir: Path,
    count: int,
    duration: float,
    is_hdr: bool = False,
    want_hdr: bool = False,
    max_length: int = 1920,
    color_meta: dict | None = None,
    mode: str = "count",
    fps_value: float = 0,
    max_frames: int = 0,
    jxl_distance: float = 1.0,
    jxl_effort: int = 7,
    deadline: float | None = None,
) -> list[Path]:
    """从源视频截帧。

    mode:
      "count"    — 截 count 帧均匀采样（逐次 -ss seek，适合少量）
      "fps"      — 按帧率截取（fps_value 帧/秒，FFmpeg fps 滤镜批量）
      "interval" — 按秒数截取（每 fps_value 秒一帧）
      "complete" — 截完整个视频每一帧

    is_hdr   : 源片是否 HDR —— 决定 SDR 输出前是否必须 tone map。
    want_hdr : 是否额外产出 HDR 主文件（JXL）。默认 False，只出 SDR JPEG；
               由计划层 mpc.thumbnail.params.format = "hdr" 打开。
               HDR 源 + want_hdr：JXL 基础层（CICP 9/18/9，不做 tone map）+
               一份 tone map 后的 SDR JPEG 兜底；批量只给前 FRAME_PREVIEW_LIMIT 帧。
               批量不产 AVIF（libaom image2 序列仅首帧可靠）；count 模式仍逐帧产 AVIF。
               HDR 源 + 不要 HDR：只出 tone map 后的 SDR JPEG（任何设备都能打开）。
    SDR 源：输出 JPG。
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    frames: list[Path] = []
    ml = max(64, int(max_length or 1920))
    scale_vf = f"scale='min({ml},iw)':-2:flags=lanczos"

    if is_hdr:
        cm = color_meta or {}
        prim = cm.get("color_primaries") or "bt2020"
        trc = cm.get("color_transfer") or "arib-std-b67"
        matrix = cm.get("color_space") or "bt2020nc"
        _log.info(f"[Frames] HDR src (CICP {prim}/{trc}/{matrix}); want_hdr={want_hdr} -> "
              f"{'JXL + SDR JPEG' if want_hdr else 'SDR JPEG only (tone mapped)'}")
    else:
        prim = trc = matrix = None

    # ── count 模式：逐次 seek（少量帧，精确控制时间点）──
    if mode == "count":
        count = max(1, min(120, count))
        _log.info(f"[Frames] count mode: {count} frames from {duration:.1f}s, HDR={is_hdr}")
        for i in range(count):
            if deadline is not None and deadline - time.monotonic() <= 0:
                _log.info("[Frames] count 模式遇到任务墙钟预算，提前结束")
                break
            point = duration * ((i + 1) / (count + 1))
            tag = f"frame-{i+1:04d} @ {point:.1f}s/{duration:.1f}s"
            if is_hdr and want_hdr:
                for ext, enc_args in [
                    ("avif", ["-c:v", "libaom-av1", "-cpu-used", "4", "-crf", "30",
                              "-pix_fmt", "yuv420p10le"]),
                    ("jxl",  ["-c:v", "libjxl", "-distance", f"{jxl_distance:.2f}", "-effort", str(jxl_effort),
                              "-pix_fmt", "yuv420p10le"]),
                ]:
                    fp = output_dir / f"frame-{i+1:04d}.{ext}"
                    # libjxl 只按帧级色彩属性写 CICP：实测（n9.0.2）编码器的
                    # -color_trc/-color_primaries 会被忽略，无标签的 HDR 源会被写成 sRGB，
                    # 必须用 setparams 把 CICP 打到帧上。
                    hdr_vf = (f"{scale_vf},setparams=color_primaries={prim}"
                              f":color_trc={trc}:colorspace={matrix}")
                    args = ["-ss", f"{point:.2f}", "-i", str(video_path),
                            "-frames:v", "1", "-vf", hdr_vf] + enc_args + [
                            "-color_primaries", prim, "-color_trc", trc, "-colorspace", matrix,
                            "-color_range", "tv", "-y", str(fp)]
                    ok, err = _run_ffmpeg(args, timeout=60)
                    if ok and fp.exists():
                        frames.append(fp)
                        _log.info(f"[Frames]   {tag} OK ({ext})")
                    else:
                        _log.info(f"[Frames]   {tag} FAILED {ext}: {err[:80]}")
                # count 模式的 SDR JPEG 兜底：与批量模式一致，一次 tone map。
                # 同帧号同 stem → result.frames 自动带 jpg_url → 前端 <picture> 回退。
                # 用户下载到本机双击时，Windows 照片 / macOS 预览 / 手机相册一定能打开。
                sdr_fp = output_dir / f"frame-{i+1:04d}.jpg"
                sdr_vf = _shot_vf(color_meta, True, ml)
                sdr_args = ["-ss", f"{point:.2f}", "-i", str(video_path),
                            "-frames:v", "1", "-vf", sdr_vf, "-q:v", "2",
                            "-y", str(sdr_fp)]
                ok, err = _run_ffmpeg(sdr_args, timeout=60)
                if ok and sdr_fp.exists():
                    frames.append(sdr_fp)
                    _log.info(f"[Frames]   {tag} OK (jpg fallback)")
                else:
                    _log.info(f"[Frames]   {tag} FAILED jpg fallback: {err[:80]}")
            elif is_hdr:
                # 默认路径：HDR 源只出 SDR JPEG（tone map 一次），不产出 HDR 主文件
                sdr_fp = output_dir / f"frame-{i+1:04d}.jpg"
                sdr_vf = _shot_vf(color_meta, True, ml)
                sdr_args = ["-ss", f"{point:.2f}", "-i", str(video_path),
                            "-frames:v", "1", "-vf", sdr_vf, "-q:v", "2",
                            "-y", str(sdr_fp)]
                ok, err = _run_ffmpeg(sdr_args, timeout=60)
                if ok and sdr_fp.exists():
                    frames.append(sdr_fp)
                    _log.info(f"[Frames]   {tag} OK (jpg, SDR)")
                else:
                    _log.info(f"[Frames]   {tag} FAILED jpg: {err[:80]}")
            else:
                fp = output_dir / f"frame-{i+1:04d}.jpg"
                args = ["-ss", f"{point:.2f}", "-i", str(video_path),
                        "-frames:v", "1", "-vf", scale_vf, "-q:v", "2", "-y", str(fp)]
                ok, err = _run_ffmpeg(args, timeout=60)
                if ok and fp.exists():
                    frames.append(fp)
                    _log.info(f"[Frames]   {tag} OK (jpg)")
                else:
                    _log.info(f"[Frames]   {tag} FAILED: {err[:80]}")
        _log.info(f"[Frames] done: {len(frames)} files for {count} frames")
        return frames

    # ── fps / interval / complete 模式：FFmpeg fps 滤镜批量截取 ──
    if mode == "fps":
        # 按帧间隔：每 N 帧截一帧 → select=not(mod(n,N))
        frame_interval = max(2, int(fps_value or 2))
        fps_filter = f"select=not(mod(n\\,{frame_interval}))"
        est = int(duration * 30 / frame_interval)  # 粗估，实际取决于源 fps
        _log.info(f"[Frames] fps mode: every {frame_interval} frames ≈ {est} frames, HDR={is_hdr}")
    elif mode == "interval":
        interval = max(0.5, float(fps_value or 5))
        fps_filter = f"fps=1/{interval}"
        est = int(duration / interval)
        _log.info(f"[Frames] interval mode: every {interval}s ≈ {est} frames, HDR={is_hdr}")
    else:  # complete
        fps_filter = ""
        est = int(duration * 30)
        _log.info(f"[Frames] complete mode: every frame, HDR={is_hdr}")

    # 构建 vf 链
    vf = f"{fps_filter},{scale_vf}" if fps_filter else scale_vf

    # 批量输出（逐帧 / fps / interval / complete）
    # 默认（want_hdr=False）：只出 SDR JPEG 序列（一次 tone map + hqdn3d 降噪），任何设备都能打开。
    # 降噪只加在截图链：提亮会放大暗部噪点（实测噪点指标 6.65->21.20），主视频链路不加。
    # want_hdr=True：HDR 主文件 JXL 序列 + 前 N 帧 SDR JPEG 兜底（供 <picture> 回退）。
    # 批量路径不产 AVIF：libaom image2 序列只有首帧可靠，其余是空壳（见文档结论）。
    # 上限由调用方按"磁盘/内存预算"算好后传入（max_frames=0 表示不限制）
    timeout = 600 if mode == "complete" else 300

    # R-19：服从任务级墙钟预算，剩余不足就不再起新的 FFmpeg 进程。
    def _batch(args: list[str], to: int) -> tuple[bool, str]:
        if deadline is not None:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False, "任务墙钟预算已用尽"
            to = max(30, min(to, int(rem)))
        return _run_ffmpeg(args, timeout=to)

    if deadline is not None and deadline - time.monotonic() <= 0:
        _log.info("[Frames] 任务墙钟预算已用尽，跳过截帧")
        return frames
    if mode == "complete":
        cap = max_frames
        if cap:
            _log.info(f"[Frames] complete mode capped at {cap} frames (resource budget)")
    else:
        # 审计 S2-06：fps/interval 旧实现 cap 恒为 0，既不传 -frames:v，
        # 也不参与 OBS 配额投影。长视频在 300s 超时窗口内就能写满磁盘。
        # 现在与 complete 走同一套预算，估算量与预算上限取小。
        est = max(1, int(est))
        if max_frames:
            cap = min(est, max_frames)
        else:
            est_fmt = "jxl" if (is_hdr and want_hdr) else "jpg"
            budget_cap = _plan_frame_cap(
                est, ml, max(1, int(ml * 9 / 16)), est_fmt, output_dir)[0]
            cap = min(est, budget_cap)
        if cap < est:
            _log.info(f"[Frames] {mode} mode capped at {cap}/{est} frames (resource budget)")

    if is_hdr and want_hdr:
        # 1) JXL 序列（HDR 基础层）
        # CICP 必须用 setparams 打到帧上：libjxl 不读编码器的 -color_* 参数，
        # 无标签源会被静默写成 sRGB（已实测）。
        hdr_vf = (f"{vf},setparams=color_primaries={prim}"
                  f":color_trc={trc}:colorspace={matrix}")
        jxl_pattern = str(output_dir / "frame_%05d.jxl")
        # distance=1.0 ≈ libjpeg q90（视觉无损，libjxl 官方默认 / 推荐区间 0.5-3.0）。
        # 旧值 7 相当于 q30 以下，属于低质量有损，用户反馈"图片被压得很低"（2026-11-20）。
        jxl_args = ["-i", str(video_path), "-fps_mode", "passthrough", "-vf", hdr_vf,
                    "-f", "image2", "-c:v", "libjxl", "-distance", f"{jxl_distance:.2f}", "-effort", str(jxl_effort),
                    "-pix_fmt", "yuv420p10le",
                    "-color_primaries", prim, "-color_trc", trc, "-colorspace", matrix,
                    "-color_range", "tv"]
        if cap:
            jxl_args += ["-frames:v", str(cap)]
        jxl_args += ["-y", jxl_pattern]
        jxl_timeout = _bulk_encode_timeout(cap, per_frame=1.0, minimum=timeout) if cap else timeout
        ok, err = _batch(jxl_args, jxl_timeout)
        if ok:
            gen = sorted(output_dir.glob("frame_*.jxl"))
            frames.extend(gen)
            _log.info(f"[Frames]   jxl: {len(gen)} files")
        else:
            _log.info(f"[Frames]   jxl FAILED: {err[:120]}")

        # 1b) 批量路径不再产 AVIF：libaom 的 image2 序列只有第 1 帧可靠，
        #     其余大量空壳帧（实测 1075 帧中 92.7% 的 mdat 异常）。
        #     见 docs/HDR_PIPELINE_PLAN.md:307「批量改用 JXL」的既有结论。
        #     AVIF 只保留在 count 模式（逐帧独立 -frames:v 1，单帧可靠）。

        # 2) SDR JPEG 兜底（一次 tone map；只生成前 N 帧，用于预览回退）
        jpg_vf = ((fps_filter + ",") if fps_filter else "") + _shot_vf(cm, True, ml)
        jpg_pattern = str(output_dir / "frame_%05d.jpg")
        jpg_args = ["-i", str(video_path), "-fps_mode", "passthrough", "-vf", jpg_vf,
                    "-f", "image2", "-frames:v", str(FRAME_PREVIEW_LIMIT),
                    "-q:v", "2", "-y", jpg_pattern]
        ok, err = _batch(jpg_args, 180)
        if ok:
            gen = sorted(output_dir.glob("frame_*.jpg"))
            frames.extend(gen)
            _log.info(f"[Frames]   jpg(fallback): {len(gen)} files")
        else:
            _log.info(f"[Frames]   jpg fallback FAILED: {err[:120]}")
    elif is_hdr:
        # 默认路径：HDR 源只出 SDR JPEG 序列（tone map 一次），不产出 HDR 主文件
        jpg_vf = ((fps_filter + ",") if fps_filter else "") + _shot_vf(cm, True, ml)
        jpg_pattern = str(output_dir / "frame_%05d.jpg")
        jpg_args = ["-i", str(video_path), "-fps_mode", "passthrough", "-vf", jpg_vf,
                    "-f", "image2", "-q:v", "2"]
        if cap:
            jpg_args += ["-frames:v", str(cap)]
        jpg_args += ["-y", jpg_pattern]
        ok, err = _batch(jpg_args, timeout)
        if ok:
            gen = sorted(output_dir.glob("frame_*.jpg"))
            frames.extend(gen)
            _log.info(f"[Frames]   jpg(SDR only): {len(gen)} files")
        else:
            _log.info(f"[Frames]   jpg FAILED: {err[:120]}")
    else:
        jpg_pattern = str(output_dir / "frame_%05d.jpg")
        jpg_args = ["-i", str(video_path), "-fps_mode", "passthrough", "-vf", vf,
                    "-f", "image2", "-q:v", "2"]
        if cap:
            jpg_args += ["-frames:v", str(cap)]
        jpg_args += ["-y", jpg_pattern]
        ok, err = _batch(jpg_args, timeout)
        if ok:
            gen = sorted(output_dir.glob("frame_*.jpg"))
            frames.extend(gen)
            _log.info(f"[Frames]   jpg: {len(gen)} files")
        else:
            _log.info(f"[Frames]   jpg FAILED: {err[:120]}")

    frames.sort()
    _log.info(f"[Frames] done: {len(frames)} files")
    return frames



def _probe_image_size(path: Path) -> tuple[int, int]:
    """用 ffprobe 读图片素材的像素尺寸，失败返回 (0, 0)。

    只用于算缩放比例，探不到不算错误 —— 调用方会回退到表达式写法。
    """
    cmd = [
        settings.ffprobe_path, "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height",
        "-of", "csv=p=0:s=x",
        str(path),
    ]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=15, check=False)
        if r.returncode != 0:
            return 0, 0
        w, _, h = (r.stdout or "").strip().splitlines()[0].partition("x")
        return int(w), int(h)
    except Exception:
        return 0, 0


def _watermark_scale_filter(asset: Path, width: int, height: int) -> str:
    """按画面尺寸算出图片水印的 scale 表达式。

    规则：目标长边 = clamp(round(画面短边 × 0.22), 64, 576)，取偶数。
    - 素材长边已经比目标小 → 不放大，保持原尺寸（放大只会糊）。
    - 否则按比例把**长边**缩到目标值，短边跟着算，同样取偶数。
    取偶数是硬要求：yuv420p 的半像素采样会让奇数宽高出现边缘错位。
    """
    short = max(1, min(int(width or 1280), int(height or 720)))
    target = int(round(short * WM_IMAGE_SHORT_SIDE_RATIO))
    target = max(WM_IMAGE_MIN_PX, min(WM_IMAGE_MAX_PX, target))
    target -= target % 2

    aw, ah = _probe_image_size(asset)
    if aw <= 0 or ah <= 0:
        # 探不到尺寸：只能按目标长边去夹宽度，高度交给 ffmpeg 保比例
        return f"scale='min({target},iw)':-2:flags=lanczos"

    if max(aw, ah) <= target:
        # 不放大。仍然要取偶数，否则奇数尺寸的素材后面叠图会错位
        w = max(2, aw - aw % 2)
        h = max(2, ah - ah % 2)
        return f"scale={w}:{h}:flags=lanczos"

    if aw >= ah:
        # 横版/方形：长边是宽
        w = target
        h = int(round(target * ah / aw))
    else:
        # 竖版：长边是高（200×600 的 logo 缩到 80×238，不是 238×714）
        h = target
        w = int(round(target * aw / ah))
    w += w % 2   # 向上取偶，避免 79.33 → 78 把比例拉偏
    h += h % 2
    return f"scale={w}:{h}:flags=lanczos"


def _prepare_watermark_asset(
    params: dict[str, Any],
    tmp: Path,
    width: int,
    height: int,
    *,
    is_still_source: bool,
    tag: str = "wm",
) -> dict[str, Any]:
    """按一份水印参数准备叠加素材（多重水印时每份独立调用一次）。

    返回 {text, position, style, opacity, extra, path, warnings}。
    tag 只用于区分落盘文件名：多份水印都写 tmp/watermark.png 会互相覆盖，
    第二层就可能叠成第一层的图案。
    """
    params = params or {}
    # 注意不能写成 params.get("text", DEFAULT)：LLM 计划里通常**有这个键但值是空串**，
    # 默认值参数救不了空串。斜纹在下面单独兜底，其余样式保留"空文案=不加字"的老行为。
    text = str(params.get("text") or "").strip()
    position = str(params.get("position", "BottomRight"))
    style = str(params.get("style", "text") or "text").lower()
    opacity = float(params.get("opacity", 0) or 0)
    extra = {k: v for k, v in params.items() if k not in ("text", "position", "style", "opacity")}
    warnings: list[str] = []
    path: Path | None = None

    if style == "image":
        # 图片水印：从 OBS 下载用户上传的素材并统一成 RGBA
        img_upload_id = str(params.get("image_upload_id") or "")
        img_filename = str(params.get("image_filename") or "watermark.png")
        if img_upload_id:
            img_key = obs_key(img_upload_id, Path(img_filename).name, "input")
            _log.info(f"[Watermark] downloading image asset {img_key}")
            downloaded = download_from_obs(img_key, tmp / "wm_asset", bucket=settings.obs_bucket_upload)
            if downloaded:
                path = tmp / f"{tag}_image_rgba.png"
                # 尺寸自适应：按画面短边取比例，不再固定「画面宽/5」
                _wf = _watermark_scale_filter(downloaded, width, height)
                _log.info(f"[Watermark] image asset scale: {_wf}")
                norm_args = [
                    "-i", str(downloaded),
                    "-vf", f"format=rgba,{_wf}",
                    "-frames:v", "1", "-y", str(path),
                ]
                ok, msg = _run_ffmpeg(norm_args, timeout=30)
                if not ok or not path.exists():
                    path = None
                    _log.warning(f"[Watermark] normalize image failed ({img_key}): {msg[:200]}")
                    # 这里以前只有一行 print：解码失败时成品照常 succeeded，
                    # 报告里 style 还写着 image，用户只能看到"没有图片"却查不到原因。
                    # OBS 键只进日志：这条文案会原样进 result["error"]，不夹带内部路径。
                    warnings.append(
                        "图片水印素材解码失败，本次未叠加水印；"
                        "请确认上传的是 PNG/JPG/WEBP 图片且未损坏。"
                    )
            else:
                _log.warning(f"[Watermark] image asset download failed: {img_key}")
                warnings.append("图片水印素材下载失败，本次未叠加水印；请确认素材已成功上传。")
        else:
            warnings.append("未指定图片水印素材 upload_id，已跳过。")
    elif style in INVISIBLE_STYLES:
        # 隐形水印只做图片（DWT-DCT 盲水印）。视频逐帧 DWT 在无 GPU 机器上太慢，
        # H.264 量化又会削弱系数，所以视频明确跳过并告警，不退化成"看得见的斜纹"。
        if not is_still_source:
            # 关键：连文案一起清掉。只把 path 设为 None 不够 —— 滚动位置分支
            # （_build_transcode_args 的 `elif _is_scroll and watermark_text`）
            # 不看 style，会拿这段 text 走 drawtext 烧成可见滚动字。
            # 视频压根不给隐形水印这个功能，文案必须一起消失。
            text = ""
            warnings.append("隐形水印仅支持图片，本次视频未叠加水印。")
    elif style == "tiled":
        spacing = int(params.get("spacing", 24) or 24)
        angle = float(params.get("angle", 45) or 45)
        color = str(params.get("color", "0xFFFFFF") or "0xFFFFFF")
        if not text:
            # 斜纹的主体是斜排文字，空文案只剩底纹线 —— 这条路 2026-11-24 被用户
            # 连提两次（"字都没有"），所以无文案时强制回落到默认文案。
            text = DEFAULT_WATERMARK_TEXT
        path = tmp / f"{tag}_tiled.png"
        # 文案跟着走：斜纹必须是"斜排文字 + 底纹线"，只有线不叫水印
        if not _create_pattern_tile(path, style=style, angle_deg=angle, spacing=spacing,
                                   color=color, width=width, height=height, text=text):
            path = None
            warnings.append(
                "全屏斜纹水印素材生成失败，本次未叠加斜纹；"
                "请重试，或改用文字水印 / 图片水印。"
            )
    elif "scroll" in position.lower():
        _log.info(f"[Watermark] scroll text mode: '{text}' (drawtext dynamic x)")
    else:
        path = tmp / f"{tag}_text.png"
        _create_watermark_png(width, height, text, path)
        if not path.exists():
            path = None

    # 兜底：style=image 但最终没拿到可叠素材时，必须留下可复现的说明。
    # 否则 _build_transcode_args 会走 `-map 0:v:0`（原样输出，无水印），
    # 结果状态仍是 succeeded、watermark_style 仍是 image —— 用户只能断定"图片没进去"。
    if style == "image" and path is None and not warnings:
        warnings.append("图片水印未生效：没有拿到可用的图片素材，本次成品未叠加水印。")

    # 这份水印到底叠不叠得上。下游必须据此中止，而不是"退而求其次"烧一行文字
    # 顶替 —— 斜纹素材生成失败时旧实现就是这么把"没生成"报成"已生成"的。
    if style in INVISIBLE_STYLES:
        applied = is_still_source
    elif style in ("image", "tiled"):
        applied = path is not None
    else:
        # 文字 / 滚动不依赖素材，有文案就能叠（滚动走 drawtext 动态坐标）。
        applied = bool(text)
        if not applied and not warnings:
            warnings.append("文字水印没有文案，本次未叠加水印。")

    return {
        "text": text,
        "position": position,
        "style": style,
        "opacity": opacity,
        "extra": extra,
        "path": path,
        "warnings": warnings,
        "applied": applied,
    }


def _artifact_stem(pipeline: list[dict[str, Any]], plan_title: str, filename: str) -> str:
    """产物文件名主干：**中文名 + 时间戳**。

    用户要求产物一眼能看出"是什么 + 什么时候出的"（`图片多重水印_20261123_220630.png`），
    而不是 `BEADS_PLAIN_1788577736758_watermarked.png` 这种源文件名派生。

    中文名优先用计划标题（`normalize_plan` 会填），没有标题时按步骤推断；
    时间戳精确到秒，同一计划重复提交也各出一份，不会互相覆盖。
    """
    title = re.sub(r"[\r\n\t]+", " ", str(plan_title or "")).strip()
    # 红队 R-10：剥零宽与双向控制符，避免文件名反向显示、伪装扩展名
    title = re.sub(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]",
        "",
        title,
    )
    # Windows 文件名非法字符 + 首尾点号，一并清掉；中文、数字、短横线保留
    title = re.sub(r'[\\/:*?"<>|]+', "", title).strip(" .")
    # 空白（含全角空格）收成短横线，避免文件名里出现空格
    title = re.sub(r"[\s\u3000]+", "-", title)
    title = title[:24].strip("-.")
    if not title:
        tools = [str(step.get("tool", "")) for step in pipeline if isinstance(step, dict)]
        watermarks = sum(1 for tool in tools if tool.endswith(".watermark"))
        if watermarks >= 2:
            title = "多重水印"
        elif watermarks == 1:
            title = "加水印"
        elif any(tool == "media.frames" for tool in tools):
            title = "逐帧导出"
        elif any(tool == "media.gif" for tool in tools):
            title = "动图生成"
        elif any(tool == "media.resize" for tool in tools):
            title = "图片缩放"
        elif any(tool == "media.audio" for tool in tools):
            title = "视频转音频"
        elif any(tool in ("media.clip", "media.highlight") for tool in tools):
            title = "片段截取"
        else:
            title = "转码结果"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{title}_{stamp}"


def _watermark_variant_label(style: str, position: str) -> str:
    """多变体输出时给每个水印起的短标签，拼在文件名尾（`…_左上.png`）。

    用户的诉求是"一个样式一张图"：隐形一张、四角各一张、斜纹一张，
    文件名必须自己说明是哪一份，否则下载目录里 6 个 PNG 长得一样。

    隐形水印有两档，标签必须把差别写出来（用户 2026-11-24 要求"命名标注清楚"）：
    护画质 = 只嵌亮度、画面几乎无损但抗压缩弱；抗压缩 = 三通道全嵌、能扛重压缩
    但纯色背景上会看到细碎色斑。下载目录里并排放着不能靠猜。
    """
    style = str(style or "text").lower()
    position = str(position or "").lower().replace("-", "")
    if style == "invisible_robust":
        return "隐形-抗压缩"
    if style == "invisible":
        return "隐形-不伤画质"
    if style == "tiled":
        return "全屏斜纹"
    pos = {
        "topleft": "左上",
        "topright": "右上",
        "bottomleft": "左下",
        "bottomright": "右下",
        "center": "居中",
        "centerscroll": "居中滚动",
        "scroll": "滚动",
    }.get(position, "")
    if style == "image":
        return f"图片{pos}"
    return pos or "水印"


def _build_remux_args(
    src: Path, dst: Path, container: str,
    src_audio_codec: str | list[str] | tuple[str, ...] | None = "",
) -> list[str]:
    """纯换容器参数。MP4/MOV 成品只保留 AAC 音轨，其余音轨逐条转码。"""
    _mov = str(container).lower() in _MOV_FAMILY_CONTAINERS
    args = ["-i", str(src), "-map", "0:v:0", "-map", "0:a?", "-map", "0:s?"]
    if _mov:
        args += ["-c:v", "copy", *_audio_args_for_container(container, src_audio_codec), "-c:s", "copy"]
    else:
        args += ["-c", "copy"]
    if _mov:
        args += ["-movflags", "+faststart"]
    args += ["-y", str(dst)]
    return args


def remux_to_container(
    src: Path, dst: Path, container: str,
    src_audio_codec: str | list[str] | tuple[str, ...] | None = "",
) -> tuple[bool, str]:
    """只换容器、不重编码（`-c copy` 直通）。

    对齐 MyApplication2 主页 `shouldStreamCopy()` 的语义：用户说「转成 MKV」时，
    真正需要的只是换个封装，重新编码既慢又损画质。流拷贝还能天然保住 HDR
    色彩元数据——比"解码再编码一遍"更可靠。

    刻意只映射 v/a/s 三类流：`-map 0` 会把相机写入的 mett 数据轨一起带上，
    而 matroska 复用器认不出 codec=none 的轨，会直接把整单任务报错。
    mp4 目标的数据轨由调用方用 mp4_tracks 补回。
    """
    return _run_ffmpeg(_build_remux_args(src, dst, container, src_audio_codec), timeout=1800)


def _norm_codec(name) -> str:
    """归一化编码器名，便于比较源/目标是否为同一编码。"""
    c = str(name or "").strip().lower()
    return {"h265": "hevc", "x265": "hevc", "x264": "h264", "avc": "h264",
            "hevc(h265)": "hevc"}.get(c, c)


def _can_remux_container(
    *,
    source_ext: str,
    container: str,
    transcode_params: dict,
    has_watermark: bool,
    has_media_op: bool,
    codec_change: bool = False,
) -> bool:
    """判断能否走「仅换容器」的流拷贝路径。

    条件刻意收紧——remux 无法满足任何"改变画面"的诉求，只要有一项动到像素
    就必须退回常规编码：
      - 有水印 / 裁剪 / 精彩片段 / GIF → 必须重编码；
      - 指定了目标体积或分辨率 → 必须重编码；
      - 目标容器与源扩展名相同 → 调用方应直接复用源文件，不必 remux。
    """
    if has_watermark or has_media_op:
        return False
    if codec_change:
        return False  # 换编码器无法靠 -c copy 实现，必须重编码
    target = str(container or "").lower()
    if target not in VIDEO_OUTPUT_FORMATS:
        return False
    if target == str(source_ext or "").lower():
        return False
    if transcode_params.get("max_size_mb"):
        return False
    if str(transcode_params.get("resolution", "source") or "source").lower() != "source":
        return False
    return True


class _MediaOpFailed(Exception):
    """媒体操作失败：由 transcode() 转成原有的 failed result。"""


def _run_media_ops(
    *,
    gif_step: dict[str, Any] | None,
    frames_step: dict[str, Any] | None,
    resize_step: dict[str, Any] | None,
    audio_step: dict[str, Any] | None,
    source_path: Path,
    duration: float,
    meta: dict[str, Any],
    is_hdr: bool,
    width: int,
    height: int,
    stem: str,
    tmp: Path,
    upload_id: str,
    frames_ns: str,
    quota_available: int | None,
    deadline: float,
    needs_video_encode: bool,
    result: dict[str, Any],
    frame_urls: list[str],
    report,
) -> tuple[
    str | None,
    Path | None,
    str,
    list[tuple[str, Path, str]],
    int,
    tuple[Path, str] | None,
    Path | None,
]:
    """执行图片/动图与音频操作，并返回主产物及后续截帧所需状态。"""
    media_artifact = None
    artifact_path: Path | None = None
    artifact_filename = ""
    # R-07：每个媒体操作各自产出 (kind, path, filename)，不再共用一个 output_path。
    op_outputs: list[tuple[str, Path, str]] = []
    frames_total = 0
    primary_output: tuple[Path, str] | None = None
    frames_source: Path | None = None
    if gif_step or frames_step or resize_step or audio_step:
        # R-07：GIF / 逐帧 / 缩放 / 音频改为各自独立的 if，全部执行并分别登记产物。
        out_dir = tmp / "output"; out_dir.mkdir(parents=True, exist_ok=True)
        if gif_step:
            gp = gif_step.get("params", {})
            n = int(gp.get("frames", 12) or 12)
            fps = float(gp.get("fps", 2) or 2)
            ml = int(gp.get("max_length", 480) or 480)
            gif_start = max(0.0, float(gp.get("start", 0) or 0))
            # 连续截取 n/fps 秒（真动图）。旧实现按 i*duration/n 全片均匀抽样，
            # 出来是幻灯片不是动图。
            gif_vf = _shot_vf(meta, is_hdr, ml)
            seq = out_dir / "gifseq"; seq.mkdir(parents=True, exist_ok=True)
            # 红队 R-20：单帧 60s × 60 帧最坏 1 小时占用并发名额，给整段抽帧加 600s 总预算
            gif_deadline = time.monotonic() + 600
            for i in range(n):
                remaining = gif_deadline - time.monotonic()
                if remaining <= 1:
                    result["warnings"] = result.get("warnings", []) + [
                        f"GIF 抽帧超过 600 秒总预算，已截断到 {i} 帧。"
                    ]
                    break
                t = min(max(0.0, duration - 0.05), gif_start + i / max(0.1, fps))
                subprocess.run([settings.ffmpeg_path, "-y", "-ss", f"{t:.3f}", "-i", str(source_path),
                                "-frames:v", "1", "-vf", gif_vf,
                                str(seq / f"{i:05d}.png")], capture_output=True,
                               timeout=min(60, max(1, int(remaining))))
            imgs = sorted(seq.glob("*.png"))
            output_filename = f"{stem}.gif"
            output_path = out_dir / output_filename
            gi = build_gif(imgs, output_path, fps=fps, max_length=ml)
            if "error" in gi:
                raise _MediaOpFailed(public_error_detail(gi["error"], where="GIF 合成"))
            media_artifact = "gif"
            op_outputs.append(("gif", output_path, output_filename))
        if frames_step:
            fp_ = frames_step.get("params", {})
            frames_mode = str(fp_.get("mode", "count") or "count")
            raw_cnt = fp_.get("count", 12)
            cnt = int(raw_cnt) if raw_cnt else (0 if frames_mode == "complete" else 12)
            fmt = str(fp_.get("fmt", "png") or "png")
            want_hdr_frames = fmt in ("hdr", "avif", "jxl", "hdr10")
            _q = str(fp_.get("quality", "high") or "high").strip().lower()
            _tier = {"high": (1.0, 7), "balanced": (2.0, 4), "fast": (4.0, 2)}.get(_q, (1.0, 7))
            _jxl_distance, _jxl_effort = _tier
            seq2 = out_dir / "framesseq"; seq2.mkdir(parents=True, exist_ok=True)
            # 完整逐帧不设固定帧数上限：按当前磁盘/内存预算折算可导出帧数。
            # 4K120fps 只要资源够就全量导出；不够时按预算截断并说明真实原因。
            frame_cap, cap_reason = 0, ""
            if frames_mode == "complete":
                total_frames = int(meta.get("total_frames") or 0)
                if not total_frames:
                    fps_est = float(meta.get("fps") or 30.0)
                    total_frames = int(duration * fps_est)
                src_w = max(1, int(width or 1920))
                out_w = min(1920, src_w)
                out_h = max(1, int(round((height or 1080) * out_w / src_w)))
                # 估算必须按「实际会产出的格式」算，不能照抄用户要求的 fmt：
                # complete 模式的 SDR 分支固定输出 JPEG（见 _extract_thumbnails 末尾），
                # 若仍按 fmt=png 估算（7.91 MB/帧 vs 实际 0.18 MB/帧，高估 40 倍），
                # 明明能全导的片子会被预算截断成几百帧（1075 帧只给了 809 帧）。
                estimate_fmt = "jxl" if want_hdr_frames else "jpg"
                frame_cap, cap_reason = _plan_frame_cap(
                    total_frames, out_w, out_h, estimate_fmt,
                    out_dir, max_bytes=quota_available)
                result["frame_budget"] = cap_reason
                _log.info(f"[Frames] budget: {cap_reason} -> cap {frame_cap}")
            _frames_enc_t0 = time.monotonic()
            if source_path.suffix.lower() == ".gif":
                # GIF 源：直接拆帧。-fps_mode passthrough 必需，n9.0 下 -vsync 0 会拆出 0 帧。
                ext = fmt if fmt in ("png", "jpg", "jpeg") else "png"
                fr = extract_gif_frames(source_path, seq2, fmt=ext)
                if "error" in fr:
                    raise _MediaOpFailed(public_error_detail(fr["error"], where="逐帧导出"))
                frame_files = sorted(seq2.glob(f"frame_*.{ext}"))
            elif want_hdr_frames:
                # HDR 逐帧：走 _extract_thumbnails 的 HDR 路径；
                # count 模式产 10-bit AVIF+JXL，批量模式只产 10-bit JXL + SDR JPG
                _log.info(f"[Frames] HDR mode: fmt={fmt} count={cnt} mode={frames_mode} src_hdr={is_hdr}")
                frames_out = _extract_thumbnails(
                    source_path, seq2, count=max(1, cnt), duration=duration,
                    is_hdr=is_hdr, want_hdr=True, max_length=1920, color_meta=meta,
                    mode=frames_mode, max_frames=frame_cap, jxl_distance=_jxl_distance, jxl_effort=_jxl_effort, deadline=deadline)
                frame_files = frames_out if isinstance(frames_out, list) else []
            else:
                if frames_mode == "complete":
                    # 完整模式：用 _extract_thumbnails 的 complete 路径
                    # want_hdr 必须跟随 fmt（旧代码写死 False，导致"HDR 逐帧"永远只出 SDR）
                    _log.info(f"[Frames] complete mode: every frame, HDR={want_hdr_frames}")
                    frames_out = _extract_thumbnails(
                        source_path, seq2, count=0, duration=duration,
                        is_hdr=is_hdr, want_hdr=want_hdr_frames, max_length=1920,
                        color_meta=meta, mode="complete", max_frames=frame_cap, jxl_distance=_jxl_distance, jxl_effort=_jxl_effort, deadline=deadline)
                    frame_files = frames_out if isinstance(frames_out, list) else []
                else:
                    ext = fmt if fmt in ("png", "jpg", "jpeg") else "png"
                    frame_vf = _shot_vf(meta, is_hdr, 1920)
                    for i in range(cnt):
                        t = min(max(0.0, duration - 0.1), i * max(0.1, duration / max(1, cnt)))
                        subprocess.run([settings.ffmpeg_path, "-y", "-ss", f"{t:.2f}", "-i", str(source_path),
                                        "-frames:v", "1", "-vf", frame_vf,
                                        str(seq2 / f"frame_{i:04d}.{ext}")], capture_output=True, timeout=60)
                    frame_files = sorted(seq2.glob(f"frame_*.{ext}"))
            # 完整模式的截断必须显式告知，避免用户误以为拿到了全片每一帧
            frames_total = len({f.stem for f in frame_files})
            # 自适应回填：用本次「真实大导出」的每帧编码墙钟更新该画质档（供下次预估更准）。
            # 仅对足够大的导出回填：count/预览等小样本会被固定开销摊薄成假速率；荒谬值也不采信。
            try:
                _enc_dt = time.monotonic() - _frames_enc_t0
                if frames_total >= 200 and _enc_dt > 0:
                    _rate = _enc_dt / frames_total
                    if 0.01 <= _rate <= 5.0:
                        estimate_calibration.record(_q, _rate)
            except Exception as exc:  # noqa: BLE001
                # 回填失败只影响"下次预估准不准"，不影响本次导出结果；
                # 但静默吞掉会让预估长期偏保守却查不出原因。
                _log.warning("逐帧耗时校准回填失败（画质档 %s）：%s", _q, exc)
            if is_hdr and want_hdr_frames and frame_files and not any(
                    f.suffix.lower() == ".jxl" for f in frame_files):
                # JXL 缺失时按实际产物如实告知：count 模式有 AVIF 兜底，
                # 批量模式已停掉 AVIF，只剩 tone map 后的 SDR JPEG。
                if any(f.suffix.lower() == ".avif" for f in frame_files):
                    warn = "当前 FFmpeg 构建不支持 JXL 编码，HDR 逐帧已改用 10-bit AVIF 输出。"
                else:
                    warn = "当前 FFmpeg 构建不支持 JXL 编码，HDR 逐帧仅提供 tone map 后的 SDR JPEG。"
                result["warnings"] = result.get("warnings", []) + [warn]
            if frames_mode == "complete" and frame_cap and total_frames > frame_cap \
                    and frames_total >= frame_cap:
                result["frames_capped"] = True
                result["warnings"] = result.get("warnings", []) + [
                    f"完整逐帧受资源预算限制 ({cap_reason})，本次导出 {frames_total} 帧。"
                ]
            # FFmpeg 抽帧失败时显式拦截，避免空 ZIP
            if not frame_files:
                raise _MediaOpFailed("逐帧抽取没有产出任何图片 (源文件损坏或色彩标记异常)")
            import zipfile as _zf
            output_filename = f"{stem}_frames.zip"
            output_path = out_dir / output_filename
            # 完整逐帧(HDR)图集：ZIP 只打包 JXL 主格式，JPG 仅作浏览器预览
            # （前 FRAME_PREVIEW_LIMIT 帧单独上传），不再混入 ZIP，保持图集纯净。
            _has_jxl = any(f.suffix.lower() == ".jxl" for f in frame_files)
            _pack_files = ([f for f in frame_files if f.suffix.lower() == ".jxl"]
                           if _has_jxl else frame_files)
            with _zf.ZipFile(output_path, "w", _zf.ZIP_DEFLATED) as z:
                for f in _pack_files:
                    z.write(f, f.name)

            # 预览帧：只上传前 FRAME_PREVIEW_LIMIT 帧（同帧号的全部格式一起），其余在 ZIP 里。
            # 旧版逐帧流水线完全不上传单帧，页面才会出现"已展示 —"。
            ordered_stems = list(dict.fromkeys(f.stem for f in frame_files))
            preview_set = set(ordered_stems[:FRAME_PREVIEW_LIMIT])
            pair_map: dict[str, dict] = {}
            for f in frame_files:
                if f.stem not in preview_set:
                    continue
                frame_key = obs_key(upload_id, f.name, frames_ns)
                if not upload_to_obs(f, frame_key, bucket=settings.obs_bucket_done):
                    continue
                url = sign_url_autodelete(
                    frame_key, settings.signed_url_ttl_seconds,
                    bucket=settings.obs_bucket_done)
                if not url:
                    continue
                frame_urls.append(url)
                entry = pair_map.setdefault(f.stem, {"name": f.stem})
                ext = f.suffix.lstrip(".")
                entry[f"{ext}_url"] = url
                entry[f"{ext}_name"] = f.name
            result["frames"].extend(pair_map[k] for k in sorted(pair_map))
            media_artifact = "frames"
            op_outputs.append(("frames", output_path, output_filename))
        if resize_step:  # resize
            rp = resize_step.get("params", {})
            rw = int(rp.get("width", 0) or 0)
            rml = int(rp.get("max_length", 0) or 0)
            rpct = int(rp.get("percent", 0) or 0)
            if not (rw or rml or rpct):
                rw = 640
            rfmt = str(rp.get("fmt", "png") or "png")
            want_hdr_resize = rfmt in ("hdr", "avif", "jxl", "hdr10")
            if want_hdr_resize:
                # HDR 缩放：走 _extract_thumbnails 取 HDR 首帧，再缩放
                seq_r = out_dir / "resize_src"; seq_r.mkdir(parents=True, exist_ok=True)
                fr_result = _extract_thumbnails(
                    source_path, seq_r, count=1, duration=duration,
                    is_hdr=is_hdr, want_hdr=True, max_length=0, color_meta=meta,
                    mode="count", deadline=deadline)
                if "error" in fr_result:
                    raise _MediaOpFailed(public_error_detail(fr_result["error"], where="HDR 首帧提取"))
                # 找到产出的 HDR 文件作为缩放源
                hdr_src = sorted(list(seq_r.glob("*.avif")) + list(seq_r.glob("*.jxl")) + list(seq_r.glob("*.jpg")))
                if not hdr_src:
                    raise _MediaOpFailed("HDR 首帧提取失败")
                frame = hdr_src[0]
                rfmt = frame.suffix.lstrip(".")
            else:
                frame = out_dir / f"source.{rfmt}"
                # HDR 源先把首帧 tone map 到 SDR 再缩放，否则得到一张发闷的图
                subprocess.run([settings.ffmpeg_path, "-y", "-ss", "0", "-i", str(source_path),
                                "-frames:v", "1", "-vf", _shot_vf(meta, is_hdr, 0), str(frame)],
                               capture_output=True, timeout=60)
            output_filename = f"{stem}_scaled.{rfmt}"
            output_path = out_dir / output_filename
            ri = resize_image(frame, output_path, width=rw, max_length=rml,
                              percent=rpct, fmt=rfmt)
            if "error" in ri:
                raise _MediaOpFailed(public_error_detail(ri["error"], where="图片缩放"))
            if ri.get("warnings"):
                result["warnings"] = result.get("warnings", []) + list(ri["warnings"])
            media_artifact = "resize"
            op_outputs.append(("resize", output_path, output_filename))
        if audio_step:
            ap = audio_step.get("params", {})
            afmt = str(ap.get("format", "mp3") or "mp3").lower()
            if afmt not in ("mp3", "aac", "m4a", "wav", "flac", "ogg"):
                afmt = "mp3"
            abit = str(ap.get("bitrate", "192k") or "192k")
            _acodec = {"mp3": "libmp3lame", "aac": "aac", "m4a": "aac",
                       "wav": "pcm_s16le", "flac": "flac", "ogg": "libvorbis"}[afmt]
            aext = "m4a" if afmt == "m4a" else afmt
            output_filename = f"{stem}.{aext}"
            output_path = out_dir / output_filename
            if _audio_codec_list(meta.get("audio_codecs") if meta else None) == []:
                raise _MediaOpFailed("源视频没有音轨，无法提取音频。")
            _aargs = ["-i", str(source_path), "-vn", "-map", "0:a:0?",
                      "-c:a", _acodec]
            if afmt not in ("wav", "flac"):
                _aargs += ["-b:a", abit]
            _aargs += ["-y", str(output_path)]
            _aok, _aerr = _run_ffmpeg(_aargs, timeout=600)
            if not _aok or not output_path.exists():
                raise _MediaOpFailed(public_error_detail(_aerr, where="音频提取"))
            media_artifact = "audio"
            op_outputs.append(("audio", output_path, output_filename))
        if op_outputs:
            # 第一个操作仍是主产物（保持旧字段与前端语义），其余操作各自有产物。
            media_artifact, artifact_path, artifact_filename = op_outputs[0]
            if not needs_video_encode:
                output_path, output_filename = op_outputs[0][1], op_outputs[0][2]
                primary_output = (output_path, output_filename)
        frames_source = source_path
        result["media_artifact"] = media_artifact
        report(70, f"{media_artifact} 生成完成")
    return (
        media_artifact,
        artifact_path,
        artifact_filename,
        op_outputs,
        frames_total,
        primary_output,
        frames_source,
    )


def _write_report_and_bundle(
    *,
    stem: str,
    tmp: Path,
    upload_id: str,
    out_ns: str,
    bundle_step: dict[str, Any] | None,
    result: dict[str, Any],
    output_path: Path,
    output_filename: str,
    variant_files: list[tuple[Path, str, dict[str, Any]]],
    op_outputs: list[tuple[str, Path, str]],
    highlight_files: list[tuple[Path, dict]],
    report,
    register_artifact,
) -> None:
    """生成脱敏报告，按需打包并登记报告与 bundle 产物。"""
    report_filename = f"{stem}_report.json"
    report_path = tmp / "output" / report_filename
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_payload = _report_payload(result)
    report_payload.setdefault("artifacts", []).append({
        "kind": "report",
        "filename": report_filename,
        "size_mb": None,
        "obs_key": obs_key(upload_id, report_filename, out_ns),
    })

    # 5c. 打包：把主产物与报告压成一个 zip，用户只需下载一个文件
    bundle_zip_name = ""
    bundle_zip_path: Path | None = None
    want: set[str] = set()
    if bundle_step:
        bundle_params = bundle_step.get("params", {}) or {}
        want = set(bundle_params.get("include") or ["output", "report"])
        # 与主产物同名（只是扩展名不同）：图片 + 报告都在这一个包里。
        # 包名统一跟主产物同名（中文标题 + 时间戳）。计划里的 filename 来自 LLM，
        # 经常是源文件名派生（`BEADS_PLAIN_watermarked.zip`），与「中文名 + 时间戳」
        # 的产物口径冲突 —— 用户看到下载目录里一半中文一半英文。
        bundle_zip_name = f"{stem}.zip"
        bundle_zip_path = tmp / "output" / bundle_zip_name
        report_payload["bundle"] = {"filename": bundle_zip_name}
        # 报告里也要列这个 zip：旧实现只写 bundle.filename，artifacts 里没有
        # bundle 项 —— 用户拿到压缩包再翻报告，会以为"报告说打了包但没有"。
        # 顺序上这里必须赶在 report_path.write_text() 之前（zip 里装的是这份报告）。
        report_payload.setdefault("artifacts", []).append({
            "kind": "bundle",
            "filename": bundle_zip_name,
            "size_mb": None,
            "obs_key": "",
        })
    report_path.write_text(json.dumps(report_payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if bundle_zip_path is not None:
        try:
            with zipfile.ZipFile(bundle_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                if "output" in want:
                    if output_path.exists():
                        zf.write(output_path, output_filename)
                    # 多变体：每份水印图都要进包，用户下的是"6 张图 + 报告"
                    for vpath, vname, _vm in variant_files:
                        if vpath.exists() and vpath != output_path:
                            zf.write(vpath, vname)
                    for _kind, _path, _name in op_outputs:
                        if _path.exists() and _path != output_path:
                            zf.write(_path, _name)
                    for seg_path, _seg in highlight_files:
                        if seg_path.exists():
                            zf.write(seg_path, seg_path.name)
                if "report" in want and report_path.exists():
                    zf.write(report_path, report_filename)
            register_artifact("bundle", bundle_zip_path, bundle_zip_name)
            last = result["artifacts"][-1] if result["artifacts"] else {}
            if last.get("kind") == "bundle":
                result["bundle_url"] = last.get("download_url", "")
                result["bundle_key"] = last.get("obs_key", "")
                result["bundle_filename"] = bundle_zip_name
                result["bundle_size_mb"] = last.get("size_mb")
            report(95, "打包完成")
        except Exception as _be:  # noqa: BLE001
            result["warnings"] = result.get("warnings", []) + [f"打包失败：{_be}"]

    register_artifact("report", report_path, report_filename)


def transcode(
    upload_id: str,
    filename: str,
    plan: dict[str, Any],
    media: dict[str, Any],
    progress_cb=None,
) -> dict[str, Any]:
    """执行完整转码流程：

    1. 从 OBS 下载源文件
    2. FFmpeg 转码（+水印，HDR tone mapping）
    3. 截取封面帧（HDR tone mapping）
    4. 上传结果到 OBS
    5. 生成签名下载 URL

    返回结果字典。
    """
    started = time.time()
    # R-19：任务级墙钟预算，超时按 failed 收尾，避免无限占用 _TRANSCODE_SEM 名额。
    deadline = started + float(settings.transcode_max_seconds)

    def report(pct: float, stage: str) -> None:
        if progress_cb:
            try:
                progress_cb(max(0.0, min(100.0, float(pct))), stage)
            except Exception as exc:  # noqa: BLE001
                # 进度回调由调用方提供，写坏了不能连累转码主流程；但必须留痕，
                # 否则线上只会表现为"进度条不动"，查不出根因（审计 CODE-06）。
                _log.info(f"[Progress] 回调异常（已忽略，不影响转码）：{exc!r}")

    result: dict[str, Any] = {
        "status": "processing",
        "output_filename": "",
        "output_size_mb": 0,
        "compression_ratio": 0,
        "elapsed_seconds": 0,
        "screenshot_count": 0,
        "download_url": "",
        "frame_urls": [],
        "frames": [],
        "frames_zip_url": "",
        "frames_zip_key": "",
        # 产物清单：主视频之外的全部可下载产物（逐帧 ZIP / GIF / 缩放图 / 精彩片段多段 / 报告）
        "artifacts": [],
        "frames_capped": False,
        "error": None,
    }

    def _expired() -> bool:
        return time.monotonic() > deadline

    def _timeout(stage: str) -> dict[str, Any]:
        result["status"] = "failed"
        result["error"] = f"任务超过最长执行时间 {settings.transcode_max_seconds}s ({stage})。"
        return result

    pipeline = plan.get("pipeline", [])
    # 计划标题用于产物命名（中文名 + 时间戳），normalize_plan 后的计划里带 title
    plan_title = str(plan.get("title") or "")
    # 输出命名空间按请求指纹隔离：不同计划同源时互不覆盖，重复提交复用同一路径
    out_ns = f"output/{plan_fingerprint(upload_id, plan)[:8]}"
    frames_ns = f"{out_ns}/frames"
    transcode_step = next((s for s in pipeline if s.get("tool", "").endswith(".transcode")), None)
    # 多重水印：一条计划里允许出现多份 watermark（斜纹平铺 + 四角 + 隐形），
    # 按计划顺序依次叠加。watermark_step 保留"第一份"，供视频链与兼容逻辑使用。
    watermark_steps = [s for s in pipeline if str(s.get("tool", "")).endswith(".watermark")]
    watermark_step = watermark_steps[0] if watermark_steps else None
    bundle_step = next((s for s in pipeline if str(s.get("tool", "")).endswith(".bundle")), None)
    thumbnail_step = next((s for s in pipeline if s.get("tool", "").endswith(".thumbnail")), None)
    clip_step = next((s for s in pipeline if s.get("tool", "") == "media.clip"), None)
    highlight_step = next((s for s in pipeline if s.get("tool", "") == "media.highlight"), None)
    gif_step = next((s for s in pipeline if s.get("tool", "") == "media.gif"), None)
    frames_step = next((s for s in pipeline if s.get("tool", "") == "media.frames"), None)
    resize_step = next((s for s in pipeline if s.get("tool", "") == "media.resize"), None)
    audio_step = next((s for s in pipeline if s.get("tool", "") == "media.audio"), None)

    # 目标格式（2026-11-28「格式转换」）：只认规范名，不认就留空 = 保持源格式。
    # 放在这里统一取，图片分支和视频分支各按自己的白名单过滤一次，
    # 避免"图片要 mkv"这种非法组合被硬塞进扩展名，产出一个打不开的文件。
    _raw_target_format = str((transcode_step or {}).get("params", {}).get("format", "") or "")

    target_mb = float(transcode_step["params"]["max_size_mb"]) if (transcode_step and transcode_step.get("params", {}).get("max_size_mb")) else None
    duration = float(media.get("duration_seconds") or 0)
    width = int(media.get("width") or 1280)
    height = int(media.get("height") or 720)
    source_size_mb = float(media.get("size_mb") or 0)

    # H-1 安全修复：硬 clamp 防止资源耗尽
    target_mb = max(0, min(4096, target_mb)) if target_mb else None
    duration = max(0.1, min(86400, duration)) if duration > 0 else duration
    width = max(1, min(8192, width))
    height = max(1, min(8192, height))
    source_size_mb = max(0, min(65536, source_size_mb))

    with tempfile.TemporaryDirectory(prefix="transcode_") as tmpdir:
        tmp = Path(tmpdir)

        # 1. 从 OBS 下载源文件
        source_key = obs_key(upload_id, filename, "input")
        report(4, "从 OBS 下载源文件")
        _log.info(f"[Transcode] downloading {source_key} from OBS...")
        source_path = download_from_obs(source_key, tmp / "source", bucket=settings.obs_bucket_upload)
        if not source_path:
            result["status"] = "failed"
            result["error"] = public_error_detail(
                f"从 OBS 下载源文件失败: {source_key}", where="读取源文件"
            )
            return result

        report(13, "读取源视频元数据")
        # 用 ffprobe 获取完整元数据（包括 HDR 检测）
        meta = probe_metadata(source_path)
        # 红队 R-18/R-21：尺寸与时长一律以 ffprobe 为准。
        # 旧实现只在 duration<=0 时覆盖，客户端传 width=1 就能把
        # _plan_frame_cap 的每帧字节估算放大 3-10 倍（4K 源被当成 1×1）。
        if meta.get("duration_seconds"):
            duration = float(meta["duration_seconds"])
        if meta.get("width"):
            width = int(meta["width"])
        if meta.get("height"):
            height = int(meta["height"])
        duration = max(0.1, min(86400, duration)) if duration > 0 else duration
        width = max(1, min(8192, width))
        height = max(1, min(8192, height))

        # HDR 检测
        is_hdr = meta.get("is_hdr", False)
        hdr_type = meta.get("hdr_type", "unknown")
        preserve_hdr = os.getenv("PRESERVE_HDR", "1").lower() not in ("0", "false", "no")
        if is_hdr:
            _log.info(f"[Transcode] HDR detected: {hdr_type} "
                  f"(primaries={meta.get('color_primaries')}, "
                  f"transfer={meta.get('color_transfer')})")
            result["hdr_type"] = hdr_type
        else:
            _log.info(f"[Transcode] SDR content (transfer={meta.get('color_transfer', 'unknown')})")

        # 单张图片源：没有帧/时长概念，水印要叠在图上，不能走视频编码。
        # 判定用 media.is_image（上传时已标）或扩展名 + 无时长双保险。
        # 源扩展名：优先取下载文件后缀；兼容下载产物无后缀（如临时名）时回退用上传文件名后缀。
        src_ext = (source_path.suffix or Path(filename).suffix).lower().lstrip(".")
        is_still_source = bool(media.get("is_image")) or (
            src_ext in STILL_IMAGE_EXTS and not meta.get("duration_seconds")
        )
        # 源编码取自 ffprobe。"是否换编码器"只由用户明确诉求（transcode params.codec）决定，
        # 默认 codec 为空 = 保持源编码、不重新编码（用户口径：只有要换编码器才转）。
        _src_codec = _norm_codec(meta.get("codec"))
        if is_still_source:
            _log.info(f"[Transcode] still image source detected (ext={src_ext})")
        elif len(watermark_steps) > 1:
            # 视频链只把第一层水印并进同一次编码的滤镜图（叠 6 层要重编码 6 次，
            # 无 GPU 机器上时间与画质都不可接受）。做不到就如实说明，不能让报告
            # 显示"6 层水印"而画面只有一层。
            result["warnings"] = result.get("warnings", []) + [
                f"计划里有 {len(watermark_steps)} 层水印，视频源当前只叠加第 1 层"
                f" ({watermark_steps[0].get('params', {}).get('style', 'text')})；"
                "多层叠加目前仅对单张图片生效。"
            ]

        # 1b. 存储桶配额闸：桶容量 20 GB / 拦截阈值 10 GB（settings.obs_quota_mb / obs_block_mb）
        # 整段逐帧会批量落盘再上传，必须先把"本次预计新增"算进去，超阈值直接拒绝，
        # 避免白跑一遍导出再把成品桶撑爆。
        frames_projection = 0
        frames_params = frames_step.get("params", {}) if frames_step else {}
        frames_mode_proj = str(frames_params.get("mode", ""))
        # 审计 S2-06：只有 complete 参与投影时，fps/interval 的批量导出完全不占配额预估。
        if frames_step and frames_mode_proj in ("complete", "fps", "interval"):
            src_fps = float(meta.get("fps") or 30.0)
            if frames_mode_proj == "complete":
                est_total = int(meta.get("total_frames") or 0) or int(duration * src_fps)
            elif frames_mode_proj == "fps":
                every = max(2, int(frames_params.get("fps_value") or 2))
                est_total = int(duration * src_fps / every)
            else:  # interval
                every_sec = max(0.5, float(frames_params.get("fps_value") or 5))
                est_total = int(duration / every_sec)
            est_total = max(1, est_total)
            est_fmt = str(frames_params.get("fmt", "png") or "png")
            est_fmt = "avif" if est_fmt in ("hdr", "avif", "jxl", "hdr10") else est_fmt
            src_w = max(1, int(width or 1920))
            out_w = min(1920, src_w)
            out_h = max(1, int(round((height or 1080) * out_w / src_w)))

            # 方案 B：真实编码 3 帧测平均大小，替代拍脑袋的 w*h*per_px。
            # _measure_frame_bytes 在 HDR 时已同时测 JXL+JPG 两种文件，返回合计。
            # 实测路径加 ×1.2 安全冗余：帧间体积差异（I/P/B 帧复杂度不同）可能
            # 让采样帧偏小，1.2 倍覆盖正常波动而不至于像旧 fallback 的 1.6 倍那样
            # 把能跑的任务误拦。
            # 采样失败（编码器缺失等）则回退到保守估算，不阻塞任务。
            measured = _measure_frame_bytes(
                source_path, meta, want_hdr=(est_fmt == "avif"),
                duration=float(meta.get("duration_seconds") or duration), max_length=1920)
            if measured:
                frames_projection = int(est_total * measured * 1.2)
                _log.info(f"[OBS] quota projection: measured {measured // 1024}KB/frame "
                      f"x {est_total} frames x 1.2 = {frames_projection / 1024 / 1024:.0f} MB")
            else:
                frames_projection = int(
                    est_total * _frame_bytes_estimate(out_w, out_h, est_fmt) * 1.6)
                _log.info(f"[OBS] quota projection: sampling failed, fallback estimate "
                      f"{frames_projection / 1024 / 1024:.0f} MB")
        quota = obs_quota_status(frames_projection)
        result["obs_usage"] = {
            "used_mb": round(quota["used"] / 1024 / 1024, 1) if quota["used"] is not None else None,
            "block_mb": settings.obs_block_mb,
            "quota_mb": settings.obs_quota_mb,
            "projected_mb": round(frames_projection / 1024 / 1024, 1),
            # 分桶明细：排查"到底是哪个桶涨了"时不用再猜
            "buckets_mb": {
                name: round(size / 1024 / 1024, 1)
                for name, size in (quota.get("buckets") or {}).items()
            },
        }
        if quota.get("error"):
            _log.info(f"[OBS] quota blocked: {quota['error']}")
            result["status"] = "failed"
            result["error"] = quota["error"]
            return result
        quota_available = quota.get("available")

        # 2. 生成水印素材（如有）
        #    style=text（默认）——透明底中文字 PNG；滚动文字走 drawtext
        #    style=image       ——用户上传的图片素材（从 OBS 下载）
        #    style=tiled       ——全屏斜纹 tile（可见水印）
        #    style=invisible   ——不生成素材：图片走 DWT-DCT 盲水印，视频跳过
        #
        # 进度必须报在生成**之前**：斜纹遮罩按画面尺寸整幅生成，4K/8K 源上这一步
        # 本身就要几秒到几十秒，旧实现把 report(16) 放在它之后，期间既没有进度
        # 也没有心跳，前端假进度条会停在 85% 一动不动 —— 用户看到的就是"卡住"。
        report(16, "生成水印素材")
        watermark_path = None
        wm_style = "text"
        wm_opacity = 1.0
        wm_extra: dict[str, Any] = {}
        # 请求过但没能落地的步骤。空列表 = 计划里的每一步都做了。
        skipped: list[dict[str, str]] = []
        # 同一份计划里参数完全相同的水印只生成一次素材：多变体输出时每张图各自
        # 重编码，但遮罩是同一张，重复生成只是白烧 CPU。
        _wm_preps: dict[str, dict[str, Any]] = {}

        def _prep_watermark(step: dict[str, Any], tag: str) -> tuple[dict[str, Any], bool]:
            """返回 (素材信息, 是否本次新生成)。命中缓存时不重复落盘、不重复报警告。"""
            params = step.get("params", {}) or {}
            key = "{!r}|{}x{}|{}".format(
                sorted((str(k), str(v)) for k, v in params.items()),
                width, height, is_still_source,
            )
            cached = _wm_preps.get(key)
            if cached is not None:
                return cached, False
            prep = _prepare_watermark_asset(
                params, tmp, width, height, is_still_source=is_still_source, tag=tag
            )
            _wm_preps[key] = prep
            if prep["warnings"]:
                result["warnings"] = result.get("warnings", []) + prep["warnings"]
            return prep, True

        def _note_unapplied(tool: str, prep: dict[str, Any]) -> bool:
            """水印叠不上时记账。返回 True 表示这是硬失败（系统出错），应中止任务。"""
            reason = "；".join(prep["warnings"]) or f"{prep['style']} 水印未能生成素材。"
            if prep["style"] in INVISIBLE_STYLES:
                # 能力边界：视频不支持隐形水印。计划期已提前告知，这里如实记账，
                # 不把"跳过了"算成"做完了"。
                skipped.append({"tool": tool, "reason": reason})
                return False
            result["status"] = "failed"
            # 这些 reason 是 _prepare_watermark_asset 里写死的用户可读文案（不含临时路径、
            # OBS 键、FFmpeg stderr），必须原样回显 —— public_error_detail 会把它压成
            # 一个错误码，用户只看到"失败"却不知道该改什么，正是"没生成说生成了"的后半段。
            _log.error(f"[Watermark] {tool} not applied: {reason}")
            result["error"] = f"请求的水印没有叠加：{reason}"
            result["skipped_steps"] = skipped
            result["partial"] = True
            return True

        def _skip_step(tool: str, reason: str) -> None:
            """请求过但没做成的步骤：进 warnings 的同时单独记账，末尾据此判定成败。"""
            skipped.append({"tool": tool, "reason": reason})
            result["warnings"] = result.get("warnings", []) + [reason]

        if watermark_step:
            wm_prep, _ = _prep_watermark(watermark_step, "wm0")
            watermark_path = wm_prep["path"]
            wm_style = wm_prep["style"]
            wm_opacity = wm_prep["opacity"]
            wm_extra = wm_prep["extra"]
            result["watermark_text"] = wm_prep["text"]
            result["watermark_style"] = wm_prep["style"]
            if not wm_prep["applied"] and _note_unapplied("watermark", wm_prep):
                return result
            if _expired():
                return _timeout("生成水印素材")

        stem = _artifact_stem(pipeline, plan_title, filename)

        # ── 媒体片段操作（裁剪 / 精彩片段）：作为主输出，跳过常规转码 ──
        media_op = None
        highlight_files: list[tuple[Path, dict]] = []
        # 单图多变体输出（每份水印一张图）：(落盘路径, 文件名, 水印元信息)。
        # 第 0 项即主产物，其余在 5b 里登记成 artifacts 各自可下载、并全部进 zip。
        variant_files: list[tuple[Path, str, dict[str, Any]]] = []
        if clip_step:
            cp = clip_step.get("params", {})
            s = float(cp.get("start", 0) or 0)
            e = float(cp.get("end", 0) or 0)
            if e <= 0 and duration > 0:
                e = duration
            if total_duration_hint := (meta.get("duration_seconds") or 0):
                e = min(e, float(total_duration_hint))
            media_op = ("clip", {"start": s, "end": e,
                                 "precise": bool(cp.get("precise", False))})
            result["clip_range"] = {"start": s, "end": e}
        elif highlight_step:
            result["highlight_generated"] = False
            hp = highlight_step.get("params", {})
            interval = float(hp.get("interval", 10) or 10)
            # top_k 之前只读不用、后面硬编码 hls[:3]，用户要 5 段也只给 3 段（审计 CODE-07）。
            # 上限与 planner 白名单一致（1–5）：每段都是一次真实裁剪+编码。
            top_k = max(1, min(5, int(hp.get("top_k", 2) or 2)))
            instruction = str(hp.get("instruction", "") or "")
            # 抽帧 → 视觉模型选精彩片段 → 取第一段裁剪
            import base64 as _b64
            frames_b64: list[tuple[float, str]] = []
            total_d = float(meta.get("duration_seconds") or duration)
            n = min(30, max(1, int(total_d / interval)))
            samp_dir = tmp / "hl_samples"; samp_dir.mkdir(parents=True, exist_ok=True)
            for i in range(n):
                t = min(max(0.0, total_d - 0.1), i * interval)
                fp = samp_dir / f"s_{i:03d}.jpg"
                # 送模型的样帧同样要走 tone map：HDR 源直出是发闷偏暗的图，
                # 视觉模型看到的画面和用户最终拿到的 SDR 成品不是同一个样子，选片段会选偏。
                # 返回值不看：抽帧失败时下面的 fp.exists() 自然为假，跳过该时间点即可
                subprocess.run([settings.ffmpeg_path, "-y", "-ss", f"{t:.2f}", "-i", str(source_path),
                                "-frames:v", "1", "-vf", _shot_vf(meta, is_hdr, 320), "-q:v", "5", str(fp)],
                               capture_output=True, timeout=60)
                if fp.exists():
                    frames_b64.append((round(t, 2), _b64.b64encode(fp.read_bytes()).decode()))
            if frames_b64:
                # 注意：抽帧会以 base64 送到视觉模型（MaaS），画面离开本机。
                # 材料口径必须如实写「精彩片段识别会上传抽帧」，不能笼统宣称数据不外传。
                _log.info(f"[Highlight] sending {len(frames_b64)} frames to vision model "
                      f"(画面帧会离开本机)")
                from .llm import request_vision_highlights
                hls, herr = request_vision_highlights(frames_b64, settings, instruction)
                if hls:
                    # 多段精彩片段全部保留：第一段作为主输出，其余段进入 artifacts
                    segs: list[dict] = []
                    for h in hls[:top_k]:
                        bs = max(0.0, float(h["start"])); be = min(total_d, float(h["end"]))
                        if be > bs:
                            segs.append({"start": bs, "end": be, "reason": h.get("reason", "")})
                    if segs:
                        media_op = ("clip", {"start": segs[0]["start"], "end": segs[0]["end"], "precise": False})
                        result["highlight"] = segs[0]
                        result["clip_range"] = {"start": segs[0]["start"], "end": segs[0]["end"]}
                        result["highlight_segments"] = segs
                        result["highlight_generated"] = True
                        for idx, seg in enumerate(segs[1:], start=2):
                            seg_path = tmp / "output" / f"{stem}_highlight_{idx}.mp4"
                            seg_path.parent.mkdir(parents=True, exist_ok=True)
                            ci = clip_video(source_path, seg_path, seg["start"], end=seg["end"],
                                            precise=False, is_hdr=is_hdr, color_meta=meta)
                            if "error" not in ci and seg_path.exists():
                                highlight_files.append((seg_path, seg))
                    else:
                        _skip_step("media.highlight",
                                   f"本次未生成精彩片段 (视觉模型返回的时间窗无效)：{herr}")
                else:
                    _skip_step("media.highlight",
                               f"本次未生成精彩片段 (视觉模型识别失败)：{herr}")
            else:
                _skip_step("media.highlight",
                           "本次未生成精彩片段 (抽帧失败，源文件可能损坏或没有可解码画面)。")

        # 3. 编码诉求收口（用户口径：只有要换编码器/改分辨率/压体积/加水印等改动才重编码，
        #    否则一律不重编码——同容器直接原样输出，换容器走流拷贝 -c copy）。
        _tp_early = (transcode_step.get("params", {}) if transcode_step else {}) or {}
        _has_size = bool(_tp_early.get("max_size_mb"))
        _res_changed = str(_tp_early.get("resolution", "source") or "source").lower() != "source"
        # 用户是否明确要求换编码器：params.codec 非空且与源编码不同
        _req_codec = _norm_codec(_tp_early.get("codec"))
        codec_change = bool(_req_codec) and (not _src_codec or _req_codec != _src_codec)
        if is_still_source:
            _tgt_ext = normalize_target_format(_raw_target_format, IMAGE_OUTPUT_FORMATS) or src_ext
            _container_changed = _tgt_ext != src_ext
        else:
            _tgt_container = normalize_target_format(_raw_target_format, VIDEO_OUTPUT_FORMATS) or src_ext
            _container_changed = _tgt_container != src_ext
        _pixels_change = (bool(watermark_step) or bool(media_op) or _has_size
                          or _res_changed or codec_change)
        if _pixels_change:
            needs_video_encode = True
        elif _container_changed:
            needs_video_encode = True  # 仅换容器：进入下方 remux(-c copy) 分支，不重编码
        else:
            needs_video_encode = False  # 同容器、同编码、无其它诉求 → 直接原样输出
            result["target_format"] = src_ext
            result["same_format_direct"] = True
            result["warnings"] = result.get("warnings", []) + [
                f"源文件已是目标格式 ({src_ext.upper()}，编码 {meta.get('codec') or '源'})，"
                "直接原样输出，不重新编码。"
            ]

        # 审计 M5：裁剪 + 水印/转码同在一份计划时，旧代码只走"常规编码"分支，
        # media_op 被静默忽略——用户拿到的是整片加水印，不是裁剪片段加水印。
        # 这里把裁剪真正执行成中间文件，后续编码链改以它为输入；失败就显式报错，
        # 绝不退回"未裁剪"的成品冒充成功。
        encode_source = source_path
        encode_duration = duration
        media_meta = meta
        media_duration = duration
        clip_prepared = False
        has_encode_step = bool(watermark_step or transcode_step)
        has_secondary_step = bool(gif_step or frames_step or resize_step or audio_step or thumbnail_step)
        if media_op and (has_encode_step or has_secondary_step):
            if is_still_source:
                result["warnings"] = result.get("warnings", []) + [
                    "裁剪仅支持视频源，本次为图片源，已跳过裁剪。"
                ]
            else:
                if has_encode_step:
                    clipped = tmp / "clip" / f"{stem}_clipped.mp4"
                else:
                    output_filename = f"{stem}_clip.mp4"
                    output_path = tmp / "output" / output_filename
                    clipped = output_path
                clipped.parent.mkdir(parents=True, exist_ok=True)
                ci = clip_video(
                    source_path, clipped, media_op[1]["start"], end=media_op[1]["end"],
                    precise=media_op[1]["precise"], is_hdr=is_hdr, color_meta=meta,
                )
                if "error" in ci or not clipped.exists():
                    result["status"] = "failed"
                    result["error"] = "裁剪失败: " + str(ci.get("error") or "未生成片段文件")
                    return result
                encode_source = clipped
                media_meta = probe_metadata(clipped) or meta
                media_duration = float(ci.get("duration_seconds") or 0) or duration
                encode_duration = media_duration
                result["clip_applied_before_encode"] = True
                if has_encode_step:
                    result["warnings"] = result.get("warnings", []) + [
                        "裁剪已作为前置步骤执行，水印/转码作用于裁剪后的片段。"
                    ]
                else:
                    clip_prepared = True
                    frames_source = clipped
        # 图片/动图生成（视频源 → GIF / 逐帧 ZIP / 首帧缩放图）
        # 与转码/水印不再互斥：产物各自独立，统一进入 result["artifacts"]。
        # 单帧签名链接与预览清单：frames/thumbnail 两条分支都要往里写，必须提前初始化
        frame_urls: list[str] = []
        if _expired():
            return _timeout("媒体操作前")
        try:
            (
                media_artifact,
                artifact_path,
                artifact_filename,
                op_outputs,
                frames_total,
                primary_output,
                media_frames_source,
            ) = _run_media_ops(
                gif_step=gif_step,
                frames_step=frames_step,
                resize_step=resize_step,
                audio_step=audio_step,
                source_path=encode_source,
                duration=media_duration,
                meta=media_meta,
                is_hdr=bool(media_meta.get("is_hdr", is_hdr)),
                width=int(media_meta.get("width") or width),
                height=int(media_meta.get("height") or height),
                stem=stem,
                tmp=tmp,
                upload_id=upload_id,
                frames_ns=frames_ns,
                quota_available=quota_available,
                deadline=deadline,
                needs_video_encode=needs_video_encode,
                result=result,
                frame_urls=frame_urls,
                report=report,
            )
        except _MediaOpFailed as exc:
            result["status"] = "failed"
            result["error"] = str(exc)
            return result
        if primary_output is not None:
            output_path, output_filename = primary_output
        if media_frames_source is not None:
            frames_source = media_frames_source

        if media_op and needs_video_encode and not (watermark_step or transcode_step):
            # 无常规转码需求：直接裁剪生成主输出。组合任务已在前置步骤裁好时直接复用。
            if not clip_prepared:
                output_filename = f"{stem}_clip.mp4"
                output_path = tmp / "output" / output_filename
                output_path.parent.mkdir(parents=True, exist_ok=True)
                ci = clip_video(source_path, output_path, media_op[1]["start"], end=media_op[1]["end"],
                                precise=media_op[1]["precise"], is_hdr=is_hdr, color_meta=meta)
                if "error" in ci:
                    result["status"] = "failed"
                    result["error"] = ci["error"]
                    return result
            output_size_mb = round(output_path.stat().st_size / 1024 / 1024, 2)
            frames_source = output_path  # 从裁剪结果截帧
            report(70, "片段裁剪完成")
            # 精彩片段任务：把全部片段 + 一份「时间段 / 推荐理由」说明打包成 zip，
            # 并让这个 zip 成为主产物——前端只需一个下载入口，不再逐段列按钮。
            # 说明文件也给前端文案提供同一份口径（段数 + 理由来自 result）。
            hl_segments = result.get("highlight_segments") or []
            if result.get("highlight_generated") and hl_segments and output_path.exists():
                try:
                    highlight_zip_name = f"{stem}.zip"
                    highlight_zip_path = tmp / "output" / highlight_zip_name
                    with zipfile.ZipFile(highlight_zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                        zf.write(output_path, output_filename)
                        for seg_path, _seg in highlight_files:
                            if seg_path.exists():
                                zf.write(seg_path, seg_path.name)
                        note_lines = [
                            "精彩片段裁剪说明",
                            f"本次共裁剪 {len(hl_segments)} 段：",
                        ]
                        for _idx, _seg in enumerate(hl_segments, 1):
                            note_lines.append(
                                f"{_idx}. {float(_seg['start']):.1f}-{float(_seg['end']):.1f} 秒"
                                f"　理由：{str(_seg.get('reason') or '').strip() or '(未提供)'}"
                            )
                        note_lines += [
                            "",
                            "说明：精彩片段由视觉模型按抽样帧自动挑选，仅代表模型判断，",
                            "不保证符合您的预期；识别过程会上传抽样画面帧至模型服务。",
                        ]
                        zf.writestr(f"{stem}_裁剪说明.txt", "\n".join(note_lines))
                    output_path = highlight_zip_path
                    output_filename = highlight_zip_name
                    output_size_mb = round(highlight_zip_path.stat().st_size / 1024 / 1024, 2)
                    result["highlight_bundle"] = {
                        "filename": highlight_zip_name,
                        "note_filename": f"{stem}_裁剪说明.txt",
                        "segment_count": len(hl_segments),
                    }
                    # 已经自己打包过：避免通用 bundle 逻辑把 zip 再套一层 zip。
                    bundle_step = None
                except Exception as _ze:  # noqa: BLE001
                    result["warnings"] = result.get("warnings", []) + [
                        f"精彩片段打包失败，仍可单独下载各片段：{_ze}"]
        elif needs_video_encode and is_still_source:
            # 单图源：叠水印后仍输出图片，绝不产出 0.04 秒的假视频。
            # 文件名不再拼 _watermarked/_output：stem 已经带了中文标题，
            # 再挂英文后缀只会变成「图片多重水印_20261123_220630_watermarked.png」。
            #
            # 多份水印 = **多个变体文件，不是多层叠加**（2026-11-23 用户明确口径）：
            # "隐形一个图，四个角每个角一个，斜纹也是" —— 6 份水印出 6 张图，
            # 每张只带一种水印；旧实现是把 6 层糊在同一张上，最终只剩四角文字看得见。
            # 目标扩展名：显式指定优先（转 PNG/WebP），否则沿用源格式。
            # 这里的 src_ext 就是「保持原格式」，所以纯格式转换只需把 format 传进来。
            _img_target = normalize_target_format(_raw_target_format, IMAGE_OUTPUT_FORMATS)
            out_ext = _img_target or (src_ext if src_ext in STILL_IMAGE_EXTS else "png")
            if _img_target and _img_target != src_ext:
                _log.info(f"[Transcode] image format convert: {src_ext} -> {_img_target}")
            output_path = tmp / "output" / f"{stem}.{out_ext}"
            output_path.parent.mkdir(parents=True, exist_ok=True)
            real_wm = [s for s in (watermark_steps or [watermark_step]) if s]
            steps_to_apply = real_wm
            if not steps_to_apply:
                # 没有水印步骤（只要转码/缩放）也要走一次图片重编码，保持原行为
                steps_to_apply = [{"params": {"style": "text", "text": "", "position": "BottomRight"}}]
            multi_variant = len(steps_to_apply) > 1
            applied: list[dict[str, Any]] = []
            used_labels: dict[str, int] = {}
            for idx, step in enumerate(steps_to_apply):
                report(16 + int(24 * idx / max(1, len(steps_to_apply))),
                       f"生成水印素材 {idx + 1}/{len(steps_to_apply)}")
                prep, _ = _prep_watermark(step, f"wms{idx}")
                if real_wm and not prep["applied"] and _note_unapplied("watermark", prep):
                    return result
                if multi_variant:
                    label = _watermark_variant_label(prep["style"], prep["position"])
                    # 同名标签（例如两份都落在右下角）加序号，避免后一张覆盖前一张
                    used_labels[label] = used_labels.get(label, 0) + 1
                    if used_labels[label] > 1:
                        label = f"{label}{used_labels[label]}"
                    target = tmp / "output" / f"{stem}_{label}.{out_ext}"
                else:
                    target = output_path
                target.parent.mkdir(parents=True, exist_ok=True)
                _log.info(f"[Transcode] watermark {idx + 1}/{len(steps_to_apply)} "
                      f"style={prep['style']} pos={prep['position']} -> {target.name}")
                # 每张都从**源图**开始，不在上一张的结果上继续叠
                wi = watermark_image(
                    source_path, target,
                    watermark_path=prep["path"],
                    position=prep["position"],
                    text=prep["text"],
                    style=prep["style"],
                    opacity=prep["opacity"],
                    extra=prep["extra"],
                    width=width,
                    height=height,
                    pix_fmt=str(meta.get("pix_fmt") or ""),
                )
                if "error" in wi:
                    result["status"] = "failed"
                    result["error"] = public_error_detail(wi["error"], where="图片水印")
                    return result
                if wi.get("warnings"):
                    result["warnings"] = result.get("warnings", []) + list(wi["warnings"])
                entry = {"style": prep["style"], "position": prep["position"],
                         "text": prep["text"], "output_filename": target.name}
                applied.append(entry)
                variant_files.append((target, target.name, {
                    "style": prep["style"], "position": prep["position"],
                }))
            if applied:
                result["watermarks"] = applied
                result["watermark_count"] = len(applied)
            if multi_variant:
                result["watermark_variants"] = len(variant_files)
                result["warnings"] = result.get("warnings", []) + [
                    f"已按「一个样式一张图」输出 {len(variant_files)} 张："
                    + "、".join(vname for _p, vname, _m in variant_files)
                ]
            # 主产物取第一张（与 zip 同名的那份），其余进 artifacts 各自可下载
            output_path, output_filename, _ = variant_files[0]
            report(80, "图片水印完成")
            output_size_mb = round(output_path.stat().st_size / 1024 / 1024, 2)
            frames_source = source_path
            result["output_kind"] = "image"
            result["target_format"] = out_ext
        elif needs_video_encode:
            # 目标容器：显式指定优先（mp4/mkv/mov），否则维持 mp4 —— 既是历史行为，
            # 也正是 MyApplication2 主页 getFormatsForMediaType(VIDEO)[0] 的默认值。
            video_container = normalize_target_format(_raw_target_format, VIDEO_OUTPUT_FORMATS) or "mp4"
            output_filename = f"{stem}.{video_container}"
            output_path = tmp / "output" / output_filename
            output_path.parent.mkdir(parents=True, exist_ok=True)
            # 从计划参数提取目标分辨率，转为 target_height
            _res_map = {"2160p": 2160, "1080p": 1080, "720p": 720, "480p": 480}
            _tparams = (transcode_step or {}).get("params", {}) or {}
            _resolution = _tparams.get("resolution", "source")
            target_height = _res_map.get(_resolution, 0)  # source → 0（不缩放）
            if target_height:
                _log.info(f"[Transcode] target resolution: {_resolution} (scale to height {target_height})")
            _wm_pos = watermark_step.get("params", {}).get("position", "BottomRight") if watermark_step else "BottomRight"
            _wm_text = str(watermark_step.get("params", {}).get("text", "")) if watermark_step else ""

            # 3a. 仅换容器 → 直接流拷贝（快且无损，还能原样保住 HDR 元数据）。
            # 这是 App 主页 shouldStreamCopy() 的等价逻辑：只有"改封装"这一个诉求时
            # 不该付出重编码的代价。remux 失败不致命，退回常规编码路径。
            _remuxed = False
            _source_audio_codecs = meta.get("audio_codecs") if meta else None
            if _can_remux_container(
                source_ext=src_ext,
                container=video_container,
                transcode_params=_tparams,
                has_watermark=bool(watermark_step),
                has_media_op=bool(media_op or clip_step or highlight_step or gif_step),
                codec_change=codec_change,
            ):
                _log.info(f"[Transcode] 仅换容器 {src_ext} -> {video_container}，走 -c copy")
                _rok, _rmsg = remux_to_container(
                    source_path, output_path, video_container, _source_audio_codecs
                )
                if _rok and output_path.exists():
                    _remuxed = True
                    result["remuxed"] = True
                    result["target_format"] = video_container
                    report(60, "换容器完成")
                else:
                    _log.info(f"[Transcode] remux 失败，退回重编码：{str(_rmsg)[:150]}")

            if not _remuxed:
                args = _build_transcode_args(
                    encode_source, output_path, target_mb, encode_duration, source_size_mb,
                    watermark_path,
                    _wm_pos,
                    _wm_text,
                    width,
                    height,
                    is_hdr=is_hdr,
                    color_meta=meta,
                    preserve_hdr=preserve_hdr,
                    target_height=target_height,
                    wm_style=wm_style,
                    wm_opacity=wm_opacity,
                    wm_extra=wm_extra,
                    container=video_container,
                    src_audio_codec=_source_audio_codecs,
                )
                # 日志措辞必须分清两条路：preserve_hdr 下是原样搬运色彩元数据（不 tonemap），
                # 只有 preserve_hdr=False 才真做 HLG→SDR 转换。以前一律写 "tone mapping"，
                # 排查时会把「HDR 原样保留」误判成「被转成 SDR 了」。
                if is_hdr:
                    _hdr_note = " + HDR 原样保留" if preserve_hdr else " + HDR tone mapping"
                else:
                    _hdr_note = ""
                _log.info(f"[Transcode] running ffmpeg (encode -> {video_container}){_hdr_note}...")
                ok, msg = _run_ffmpeg_progress(
                    args, min(1800, max(60, int(deadline - time.monotonic()))),
                    encode_duration, lambda p: report(16 + p * 0.66, "转码中"))
                if not ok:
                    result["status"] = "failed"
                    result["error"] = public_error_detail(msg, where="视频转码")
                    return result
                # P1-1 体积达标：设了目标体积且首遍明显超标时，按比例反算码率再编一遍（仅一次），修"目标3MB实出3.51MB超17%"。
                if target_mb and output_path.exists():
                    _sz_first = round(output_path.stat().st_size / 1024 / 1024, 2)
                    if _sz_first > target_mb * 1.03:
                        _retry_target = max(0.5, round(target_mb * (target_mb / _sz_first) * 0.95, 3))
                        _log.info(f"[Transcode] 体积超标 {_sz_first}MB > 目标 {target_mb}MB，按 {_retry_target}MB 重编码一次")
                        _rargs = _build_transcode_args(
                            encode_source, output_path, _retry_target, encode_duration, source_size_mb,
                            watermark_path, _wm_pos, _wm_text, width, height,
                            is_hdr=is_hdr, color_meta=meta, preserve_hdr=preserve_hdr,
                            target_height=target_height, wm_style=wm_style, wm_opacity=wm_opacity,
                            wm_extra=wm_extra, container=video_container,
                            src_audio_codec=_source_audio_codecs,
                        )
                        _ok2, _msg2 = _run_ffmpeg_progress(
                            _rargs, min(1800, max(60, int(deadline - time.monotonic()))),
                            encode_duration, lambda p: report(16 + p * 0.66, "转码中(体积重试)"))
                        if _ok2 and output_path.exists():
                            _sz_retry = round(output_path.stat().st_size / 1024 / 1024, 2)
                            result["size_retry"] = True
                            _tail = "仍略超（素材复杂，已尽力）" if _sz_retry > target_mb * 1.03 else "已达标"
                            result["warnings"] = result.get("warnings", []) + [
                                f"目标 {target_mb}MB，已按体积重编码一次，实际 {_sz_retry}MB，{_tail}。"
                            ]
            # 2c. 杜比视界：重编码不会自动带 RPU/dvvC，必须显式抽注 + 补盒
            if meta.get("dolby_vision"):
                _dv_ok = False
                if _remuxed:
                    if video_container in ("mp4", "mov"):
                        _dv_ok = patch_mp4_dovi(
                            output_path,
                            int(meta.get("dv_profile") or 8),
                            int(meta.get("dv_level") or 7),
                            int(meta.get("dv_bl_compatibility_id") or 4),
                        )
                    else:
                        _dv_ok = True  # MKV 流拷贝实测保留 dvvC 与 RPU
                elif dovi_tool_available():
                    _dv_path = _preserve_dv_metadata(
                        output_path, encode_source, tmp, meta, video_container)
                    if _dv_path is not None:
                        output_path = _dv_path
                        output_filename = _dv_path.name
                        _dv_ok = True
                result["dv_preserved"] = _dv_ok
                if not _dv_ok:
                    result["warnings"] = result.get("warnings", []) + [
                        "检测到杜比视界，但 DV 元数据 (RPU/dvvC) 未能保留；输出按 HLG HDR 播放。"
                    ]

            out_meta = probe_metadata(output_path)
            if preserve_hdr and is_hdr and (
                out_meta.get("color_primaries") != meta.get("color_primaries")
                or out_meta.get("color_transfer") != meta.get("color_transfer")
                or not out_meta.get("is_10bit")
            ):
                result["status"] = "failed"
                result["error"] = public_error_detail(
                    "HDR 色彩元数据未保留: "
                    + repr({k: out_meta.get(k) for k in ("pix_fmt", "color_primaries", "color_transfer", "is_10bit")}),
                    where="HDR 校验",
                )
                return result
            audio_problem = _audio_output_problem(_source_audio_codecs, out_meta, video_container)
            if audio_problem:
                result["status"] = "failed"
                result["error"] = audio_problem
                return result
            result["warnings"] = result.get("warnings", []) + _audio_output_warnings(
                _source_audio_codecs, out_meta
            )
            # 3b. 补回 FFmpeg 写不出的数据轨（鸿蒙/Android 相机的 mett EIS 元数据等）
            # mp4 复用器对 codec=none 的轨直接报 "Could not find tag for codec none"，
            # -tag:d / -strict -2 / +use_metadata_tags 全部救不回来，只能字节级搬 trak。
            # 失败绝不能动成品：mp4_tracks 内部先写临时文件再 os.replace。
            # 仅 MP4/MOV 目标需要字节级搬数据轨；MKV 是 EBML，走这套解析只会报假错
            if output_path != source_path and output_path.exists() \
                    and video_container in ("mp4", "mov", "m4v"):
                try:
                    from .mp4_tracks import preserve_data_tracks

                    moved = preserve_data_tracks(source_path, output_path)
                    if moved.get("tracks"):
                        result["data_tracks_preserved"] = moved["tracks"]
                        _log.info(f"[DataTrack] 补回 {moved['tracks']} 条数据轨")
                    if moved.get("reason"):
                        _log.info(f"[DataTrack] {moved['reason']}")
                        result["warnings"] = result.get("warnings", []) + [
                            "本机未随成品保留相机的辅助数据轨（不影响画面与声音）。"
                        ]
                except Exception as exc:  # 搬运是增值能力，不能拖垮整条转码
                    _log.info(f"[DataTrack] skipped: {exc!r}")
                    result["warnings"] = result.get("warnings", []) + [
                        "本机未随成品保留相机的辅助数据轨（不影响画面与声音）。"
                    ]
            output_size_mb = round(output_path.stat().st_size / 1024 / 1024, 2)
            frames_source = encode_source  # 无裁剪时即源片；裁剪组合时取裁剪后的片段
            if watermark_step:
                # 视频链只并了第一层，计数按实际生效的层数写，不能跟着计划写 6
                result["watermarks"] = [{
                    "style": wm_style,
                    "position": _wm_pos,
                    "text": _wm_text,
                }]
                result["watermark_count"] = 1
        else:
            output_filename = Path(filename).name
            output_path = source_path
            output_size_mb = round(source_size_mb, 2)
            frames_source = source_path
        compression = round((1 - output_size_mb / source_size_mb) * 100, 1) if source_size_mb > 0 else 0

        # 4. 截取封面帧（frame_urls 已在产物分支前初始化，这里不再重置）
        screenshot_count = 0
        if thumbnail_step:
            shot_count = int(thumbnail_step.get("params", {}).get("count", 3))
            shot_mode = thumbnail_step.get("params", {}).get("mode", "count")
            shot_fps = float(thumbnail_step.get("params", {}).get("fps_value", 0) or 0)
            shot_fmt = str(thumbnail_step.get("params", {}).get("format", "jpg")).strip().lower()
            want_hdr = shot_fmt in ("hdr", "avif", "jxl", "hdr10")
            frames_dir = tmp / "frames"
            max_len = int(thumbnail_step.get("params", {}).get("max_length") or 1920)
            thumbnail_meta = media_meta
            thumbnail_duration = media_duration
            thumbnail_is_hdr = bool(thumbnail_meta.get("is_hdr", is_hdr))
            thumbnail_width = int(thumbnail_meta.get("width") or width or 1920)
            thumbnail_height = int(thumbnail_meta.get("height") or height or 1080)
            _log.info(f"[Frames] format={shot_fmt} want_hdr={want_hdr} src_hdr={thumbnail_is_hdr}")
            shot_cap, shot_cap_reason = 0, ""
            if shot_mode == "complete":
                shot_total = int(thumbnail_meta.get("total_frames") or 0) or int(
                    thumbnail_duration * float(thumbnail_meta.get("fps") or 30.0))
                src_w = max(1, thumbnail_width)
                out_w = min(max_len, src_w)
                out_h = max(1, int(round(thumbnail_height * out_w / src_w)))
                shot_cap, shot_cap_reason = _plan_frame_cap(
                    shot_total, out_w, out_h,
                    "avif" if want_hdr else "jpg", frames_dir,
                    max_bytes=quota_available)
                result["frame_budget"] = shot_cap_reason
            frames = _extract_thumbnails(
                frames_source, frames_dir, shot_count, thumbnail_duration,
                is_hdr=thumbnail_is_hdr, want_hdr=want_hdr, max_length=max_len,
                color_meta=thumbnail_meta, mode=shot_mode, fps_value=shot_fps,
                max_frames=shot_cap, deadline=deadline,
            )
            # 帧数 = 去重后的帧号数量（同帧号可能多后缀：count 有 avif+jxl+jpg；
            # 批量 HDR 有 jxl+jpg；SDR 仅 jpg），按 stem 去重才是真实帧数
            screenshot_count = len({f.stem for f in frames})
            if shot_mode == "complete" and shot_cap and shot_total > shot_cap \
                    and screenshot_count >= shot_cap:
                result["frames_capped"] = True
                result["warnings"] = result.get("warnings", []) + [
                    f"完整逐帧受资源预算限制 ({shot_cap_reason})，本次导出 {screenshot_count} 帧。"
                ]
            _log.info(f"[Frames] total: {len(frames)} files = {screenshot_count} frames")
            # 逐帧产物的实际分辨率与 CICP 写进报告，外部可直接用 ffprobe 对照核对
            _out_long = max(64, int(max_len or 1920))
            _src_w = max(1, thumbnail_width)
            _out_w = min(_out_long, _src_w)
            _out_h = max(1, int(round(thumbnail_height * _out_w / _src_w)))
            result["frame_resolution"] = f"{_out_w}x{_out_h}"
            result["output_color"] = {
                "primaries": str(thumbnail_meta.get("color_primaries") or ("bt2020" if thumbnail_is_hdr else "bt709")),
                "transfer": str(thumbnail_meta.get("color_transfer") or ("arib-std-b67" if thumbnail_is_hdr else "bt709")),
                "matrix": str(thumbnail_meta.get("color_space") or ("bt2020nc" if thumbnail_is_hdr else "bt709")),
                "range": "tv",
                "bit_depth": 10 if want_hdr else 8,
            }
            report(86, "截取封面")

            # 全部帧入 ZIP 上传 OBS
            if frames:
                zip_path = frames_dir / f"{stem}_frames.zip"
                with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                    for frame in frames:
                        zf.write(frame, arcname=frame.name)
                zip_key = obs_key(upload_id, zip_path.name, frames_ns)
                if upload_to_obs(zip_path, zip_key, bucket=settings.obs_bucket_done):
                    zip_url = sign_url_autodelete(zip_key, settings.signed_url_ttl_seconds, bucket=settings.obs_bucket_done)
                    if zip_url:
                        result["frames_zip_url"] = zip_url
                        result["frames_zip_key"] = zip_key

            # 单帧 URL：帧数多时只给前 50 张做预览，其余在 ZIP 里
            # 预览：按帧号（stem）取前 FRAME_PREVIEW_LIMIT 帧的「所有格式」一起上传
            # （count: avif+jxl+jpg；批量 HDR: jxl+jpg；SDR: jpg），保证 <picture> 有回退源
            stems_in_order = []
            _seen = set()
            for f in frames:
                if f.stem not in _seen:
                    _seen.add(f.stem)
                    stems_in_order.append(f.stem)
            preview_stems = set(stems_in_order[:FRAME_PREVIEW_LIMIT])
            preview_frames = [f for f in frames if f.stem in preview_stems]
            if len(stems_in_order) > FRAME_PREVIEW_LIMIT:
                _log.info(f"[Frames] {len(stems_in_order)} frames total, uploading first {FRAME_PREVIEW_LIMIT} for preview + ZIP for all")

            if is_hdr and want_hdr:
                # 按帧号配对所有 HDR 后缀（count: avif+jxl+jpg；批量: jxl+jpg）
                pair_map: dict[str, dict] = {}
                for frame in preview_frames:
                    stem_f = frame.stem  # e.g. "frame_00001"
                    ext = frame.suffix.lstrip(".")
                    frame_key = obs_key(upload_id, frame.name, frames_ns)
                    if upload_to_obs(frame, frame_key, bucket=settings.obs_bucket_done):
                        url = sign_url_autodelete(frame_key, settings.signed_url_ttl_seconds, bucket=settings.obs_bucket_done)
                        if url:
                            frame_urls.append(url)
                            if stem_f not in pair_map:
                                pair_map[stem_f] = {"name": stem_f}
                            pair_map[stem_f][f"{ext}_url"] = url
                            pair_map[stem_f][f"{ext}_name"] = frame.name
                for k in sorted(pair_map):
                    result["frames"].append(pair_map[k])
            else:
                for frame in preview_frames:
                    frame_key = obs_key(upload_id, frame.name, frames_ns)
                    if upload_to_obs(frame, frame_key, bucket=settings.obs_bucket_done):
                        url = sign_url_autodelete(frame_key, settings.signed_url_ttl_seconds, bucket=settings.obs_bucket_done)
                        if url:
                            frame_urls.append(url)
                            result["frames"].append({"name": frame.name, "url": url})

        if _expired():
            return _timeout("上传前")
        # 5. 上传结果到 OBS（仅重编码时上传；仅截帧时复用源文件）
        if needs_video_encode:
            output_key = obs_key(upload_id, output_filename, out_ns)
            _log.info(f"[Transcode] uploading result to OBS: {output_key}")
            if not upload_to_obs(output_path, output_key, bucket=settings.obs_bucket_done):
                result["status"] = "failed"
                result["error"] = "上传转码结果到 OBS 失败"
                return result
        else:
            output_key = source_key

        # 5b. 上传其余产物并生成签名链接（不再只有主视频一个出口）
        def _register_artifact(kind: str, path: Path, filename: str, extra: dict | None = None) -> None:
            if not _nonempty(path):
                result["warnings"] = result.get("warnings", []) + [
                    f"{kind} 产物为空或缺失，已跳过：{filename}"]
                return
            key = obs_key(upload_id, filename, out_ns)
            if not upload_to_obs(path, key, bucket=settings.obs_bucket_done):
                result["warnings"] = result.get("warnings", []) + [f"{kind} 产物上传 OBS 失败：{filename}"]
                return
            url = sign_url_autodelete(key, settings.signed_url_ttl_seconds, bucket=settings.obs_bucket_done)
            if not url:
                result["warnings"] = result.get("warnings", []) + [
                    f"{kind} 产物签名链接生成失败，已跳过：{filename}"]
                return
            item = {
                "kind": kind,
                "filename": filename,
                "obs_key": key,
                "download_url": url,
                "size_mb": round(path.stat().st_size / 1024 / 1024, 3),
            }
            if extra:
                item.update(extra)
            result["artifacts"].append(item)

        media_item: dict | None = None
        for _kind, _path, _name in op_outputs:
            if not _nonempty(_path):
                result["warnings"] = result.get("warnings", []) + [f"{_kind} 产物为空或缺失，已跳过：{_name}"]
                continue
            before_artifacts = len(result["artifacts"])
            _register_artifact(_kind, _path, _name)
            if len(result["artifacts"]) > before_artifacts:
                # 主产物 = 第一个成功登记的操作产物（与旧单操作行为一致）
                if media_item is None:
                    media_item = result["artifacts"][-1]
                if _kind == "frames":
                    _frames_item = result["artifacts"][-1]
                    result["frames_zip_url"] = _frames_item["download_url"]
                    result["frames_zip_key"] = _frames_item["obs_key"]

        for seg_path, seg in highlight_files:
            _register_artifact("highlight", seg_path, seg_path.name,
                               {"start": seg["start"], "end": seg["end"], "reason": seg.get("reason", "")})

        # 多变体水印图：第 0 张是主产物，其余各自登记（前端会各给一个下载按钮）
        for vpath, vname, vmeta in variant_files[1:]:
            _register_artifact("watermark", vpath, vname, vmeta)

        report(96, "上传结果到 OBS")
        # 纯图片/动图任务（无转码、无水印、无裁剪）的主产物就是该产物本身。
        # 旧实现把源视频换个签名当成"输出"，页面上就多出一个下载原片的按钮——
        # 用户没有要求视频产物时它没有任何意义，还会让前端误判主产物是视频。
        if media_item and not needs_video_encode:
            output_filename = media_item["filename"]
            output_size_mb = media_item["size_mb"]
            output_key = media_item["obs_key"]
            download_url = media_item["download_url"]
        else:
            # 6. 生成短时签名下载 URL；过期后自动删除成品与源文件
            output_bucket = settings.obs_bucket_done if needs_video_encode else settings.obs_bucket_upload
            download_url = sign_url_autodelete(output_key, settings.signed_url_ttl_seconds, bucket=output_bucket)
        # 源文件（上传桶）在短时链接过期后也自动删除
        schedule_delete(settings.obs_bucket_upload, source_key, settings.signed_url_ttl_seconds)

        elapsed = round(time.time() - started, 1)
        # 逐帧流水线不走 thumbnail 分支，计数需回落到 frames_total；
        # 旧版这里固定取 screenshot_count，页面才会显示"图片总数 0 张"。
        effective_shots = screenshot_count or frames_total

        # ── 没生成就不能报成功（2026-12-12 用户实测："没生成说生成了"）──
        # 判据一：要重编码就必须真的产出非空文件。只判 ffmpeg 返回码是不够的，
        # 返回 0 但输出是 0 字节的情况真实出现过（抽帧/音频可选映射尤其容易）。
        if needs_video_encode and not _nonempty(output_path):
            result["status"] = "failed"
            result["error"] = "转码未产出有效文件（文件不存在或为 0 字节）。"
            return result
        # 判据二：请求过的步骤一个都没落地，且成品只是把源文件原样递回去 ——
        # 那不叫"生成了"。此时必须失败，并把原因原样告诉用户。
        result["skipped_steps"] = skipped
        result["partial"] = bool(skipped)
        if skipped and not result["artifacts"] and not needs_video_encode:
            result["status"] = "failed"
            result["error"] = "；".join(s["reason"] for s in skipped)
            return result

        result.update({
            "status": "succeeded",
            "output_filename": output_filename,
            "output_size_mb": output_size_mb,
            "compression_ratio": compression,
            "elapsed_seconds": elapsed,
            "screenshot_count": effective_shots,
            "download_url": download_url,
            "frame_urls": frame_urls,
            "frames": result.get("frames", []),
            "frames_zip_url": result.get("frames_zip_url", ""),
            "frames_zip_key": result.get("frames_zip_key", ""),
            "obs_output_key": output_key,
        })

        # 处理报告必须在 result 定稿之后生成：早期版本先写报告再 update，
        # 下载到的 JSON 永远是 status=processing、体积/帧数全 0 的半成品。
        # 报告内容经 _report_payload 脱敏：签名 URL 与 STS token 不落盘。
        _write_report_and_bundle(
            stem=stem,
            tmp=tmp,
            upload_id=upload_id,
            out_ns=out_ns,
            bundle_step=bundle_step,
            result=result,
            output_path=output_path,
            output_filename=output_filename,
            variant_files=variant_files,
            op_outputs=op_outputs,
            highlight_files=highlight_files,
            report=report,
            register_artifact=_register_artifact,
        )

        report(100, "完成")
        _log.info(f"[Transcode] done in {elapsed}s, output {output_size_mb} MB"
              f"{' (HDR→SDR tone mapped)' if is_hdr else ''}")
        return result
