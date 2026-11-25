from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from .config import BASE_DIR, Settings, settings
from .models import MediaInfo


def _ffprobe_bin() -> str:
    """优先用配置里的 ffprobe，再回退 PATH（审计 CODE-03）。

    旧实现只 which()：容器里 ffprobe 装在 /usr/local/bin 而配置指向别处时，
    probe_video 会静默返回 {}，表现为"上传成功但没有时长/分辨率"，很难查。
    """
    configured = str(getattr(settings, "ffprobe_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    return shutil.which("ffprobe") or ""


def probe_video(path: Path) -> dict:
    ffprobe = _ffprobe_bin()
    if not ffprobe or not path.exists():
        return {}
    command = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=8, check=False)
        if result.returncode != 0:
            return {}
        payload = json.loads(result.stdout)
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError):
        return {}
    streams = payload.get("streams") if isinstance(payload, dict) else None
    if not isinstance(streams, list):
        return {}
    video_stream = next(
        (stream for stream in streams if isinstance(stream, dict) and stream.get("codec_type") == "video"),
        None,
    )
    if not video_stream:
        return {}
    format_info = payload.get("format", {}) if isinstance(payload.get("format"), dict) else {}
    try:
        duration = float(format_info.get("duration") or video_stream.get("duration") or 0)
    except (TypeError, ValueError):
        duration = 0.0
    try:
        width = int(video_stream.get("width") or 0)
        height = int(video_stream.get("height") or 0)
    except (TypeError, ValueError):
        width = height = 0
    return {
        "duration_seconds": round(duration, 2) if duration > 0 else None,
        "width": width or None,
        "height": height or None,
        "codec": str(video_stream.get("codec_name") or "")[:24] or None,
    }


def _sample_media(config: Settings) -> MediaInfo:
    path = BASE_DIR / "static" / "demo.mp4"
    size = path.stat().st_size if path.exists() else 0
    details = probe_video(path) if path.exists() else {}
    return MediaInfo(
        kind="sample",
        upload_id=None,
        filename="yanlian-demo.mp4",
        content_type="video/mp4",
        size_bytes=size,
        size_mb=round(size / 1024 / 1024, 2) if size else 7.4,
        duration_seconds=details.get("duration_seconds") or 18.0,
        width=details.get("width") or 1280,
        height=details.get("height") or 720,
        codec=details.get("codec") or "h264",
        preview_url="/static/demo.mp4",
        probe_status="ok" if details else "unknown",
    )


class UploadStore:
    def __init__(self, config: Settings):
        self.sample = _sample_media(config)

    def default_media(self) -> MediaInfo:
        return self.sample