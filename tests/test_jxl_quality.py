"""JXL 编码质量回归：distance 必须是视觉无损档（1.0），不是旧的低质量 7。"""
from __future__ import annotations

from pathlib import Path

import app.transcode_service as ts
from app.models import MediaInfo  # noqa: F401 - 保持与项目其它测试一致

CM = {
    "color_primaries": "bt2020",
    "color_transfer": "arib-std-b67",
    "color_space": "bt2020nc",
}


def _jxl_distance_calls(mode: str) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(args, timeout=None):
        calls.append(list(args))
        for a in args:
            if a.endswith("frame_%05d.jxl"):
                Path(a).parent.joinpath("frame_00001.jxl").touch()
            if a.endswith("frame_%05d.jpg"):
                Path(a).parent.joinpath("frame_00001.jpg").touch()
        return True, ""

    orig = ts._run_ffmpeg
    ts._run_ffmpeg = fake_run
    try:
        out = Path("docs/internal/tools/_jxl_q") / mode
        out.mkdir(parents=True, exist_ok=True)
        ts._extract_thumbnails(
            video_path=Path("fake.mp4"),
            output_dir=out,
            count=0,
            duration=10.0,
            is_hdr=True,
            want_hdr=True,
            color_meta=CM,
            mode=mode,
        )
    finally:
        ts._run_ffmpeg = orig
    return [c for c in calls if "libjxl" in c]


def _distance_of(args: list[str]) -> str | None:
    for i, a in enumerate(args):
        if a == "-distance" and i + 1 < len(args):
            return args[i + 1]
    return None


def test_bulk_jxl_distance_is_visually_lossless() -> None:
    """批量路径（complete / fps / interval）JXL distance 必须是 1.0。"""
    for mode in ("complete", "fps", "interval"):
        jxl_calls = _jxl_distance_calls(mode)
        assert jxl_calls, f"{mode}: 未找到 JXL 编码调用"
        for args in jxl_calls:
            d = _distance_of(args)
            assert d is not None and float(d) == 1.0, f"{mode}: JXL distance={d!r}，期望 1.0（字符串可能是 1.00）'"


def test_count_jxl_distance_is_visually_lossless() -> None:
    """count 模式单帧 JXL 也必须用 1.0，不能留旧的 7。"""
    calls: list[list[str]] = []

    def fake_run(args, timeout=None):
        calls.append(list(args))
        return True, ""

    orig = ts._run_ffmpeg
    ts._run_ffmpeg = fake_run
    try:
        out = Path("docs/internal/tools/_jxl_q/count")
        out.mkdir(parents=True, exist_ok=True)
        ts._extract_thumbnails(
            video_path=Path("fake.mp4"),
            output_dir=out,
            count=1,
            duration=10.0,
            is_hdr=True,
            want_hdr=True,
            color_meta=CM,
            mode="count",
        )
    finally:
        ts._run_ffmpeg = orig

    jxl_calls = [c for c in calls if "libjxl" in c]
    assert jxl_calls, "count: 未找到 JXL 编码调用"
    for args in jxl_calls:
        d = _distance_of(args)
        assert d is not None and float(d) == 1.0, f"count: JXL distance={d!r}，期望 1.0（字符串可能是 1.00）"
