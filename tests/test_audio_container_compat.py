"""MP4/MOV 音频兼容回归：成品音轨必须是浏览器能解码的 AAC。

Chrome 实测（2026-12 审计）：AAC/MP3/MP2/Opus/Vorbis 可解码，AC3/E-AC3/ALAC
解码出 0 字节音频——表现为「画面正常但没声音」。因此 MP4/MOV 一律只留 AAC，
多音轨逐条决策，避免为修一条坏轨把已经兼容的 AAC 轨再压一遍。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.config import settings
from app.transcode_service import (
    _audio_args_for_container,
    _audio_output_problem,
    _audio_output_warnings,
    _build_remux_args,
    _build_transcode_args,
    clip_video,
    probe_metadata,
    remux_to_container,
)

# 逐条音轨选择器：多音轨时每个 -c:a:N 只管第 N 条。
BROWSER_UNPLAYABLE = ("ac3", "eac3", "alac")


def _value_after(args: list[str], key: str) -> str | None:
    return args[args.index(key) + 1] if key in args else None


def _stream_codec(args: list[str], index: int) -> str | None:
    return _value_after(args, f"-c:a:{index}")


def _has_global_audio(args: list[str]) -> bool:
    return "-c:a" in args


# ── 参数层 ────────────────────────────────────────────────────────────
def test_mp4_aac_source_copies_track() -> None:
    args = _audio_args_for_container("mp4", "aac")
    assert args == ["-c:a:0", "copy"]


def test_mov_is_treated_like_mp4() -> None:
    assert _audio_args_for_container("mov", "ac3") == _audio_args_for_container("mp4", "ac3")


@pytest.mark.parametrize("codec", BROWSER_UNPLAYABLE + ("mp3", "opus", "vorbis", "mp2"))
def test_mp4_non_aac_source_converts_to_aac(codec: str) -> None:
    args = _audio_args_for_container("mp4", codec)
    assert _stream_codec(args, 0) == "aac"
    assert _value_after(args, "-b:a:0") == "128k"


def test_mp4_unknown_codec_falls_back_to_global_aac() -> None:
    """探测失败时不能赌源编码兼容，直接整体转 AAC。"""
    assert _audio_args_for_container("mp4", None) == ["-c:a", "aac", "-b:a", "128k"]
    assert _audio_args_for_container("mp4", "") == ["-c:a", "aac", "-b:a", "128k"]


def test_mp4_without_audio_keeps_copy() -> None:
    """确认没有音轨时不要凭空造一条。"""
    assert _audio_args_for_container("mp4", []) == ["-c:a", "copy"]


def test_mp4_multi_audio_decides_per_track() -> None:
    args = _audio_args_for_container("mp4", ["aac", "ac3", "alac"])
    assert _stream_codec(args, 0) == "copy", "已兼容的 AAC 轨不该被再压一遍"
    assert _stream_codec(args, 1) == "aac"
    assert _stream_codec(args, 2) == "aac"
    assert not _has_global_audio(args)


def test_mkv_keeps_source_audio() -> None:
    assert _audio_args_for_container("mkv", ["ac3", "opus"]) == ["-c:a", "copy"]


def test_remux_mp4_applies_audio_policy() -> None:
    args = _build_remux_args(Path("a.mkv"), Path("b.mp4"), "mp4", ["opus"])
    assert _value_after(args, "-c:v") == "copy", "视频必须保持流拷贝"
    assert _stream_codec(args, 0) == "aac"
    assert "+faststart" in args


def test_remux_mkv_keeps_full_stream_copy() -> None:
    args = _build_remux_args(Path("a.webm"), Path("b.mkv"), "mkv", "opus")
    assert _value_after(args, "-c") == "copy"
    assert not _has_global_audio(args) and "-c:a:0" not in args


def test_transcode_mp4_applies_audio_policy() -> None:
    args = _build_transcode_args(
        Path("a.webm"), Path("o.mp4"), None, 3.0, 0.1, None,
        container="mp4", src_audio_codec=["ac3"],
    )
    assert _stream_codec(args, 0) == "aac"


def test_transcode_mp4_aac_keeps_copy() -> None:
    args = _build_transcode_args(
        Path("a.webm"), Path("o.mp4"), None, 3.0, 0.1, None,
        container="mp4", src_audio_codec=["aac"],
    )
    assert _stream_codec(args, 0) == "copy"


# ── 成品校验层 ────────────────────────────────────────────────────────
def test_output_problem_when_metadata_missing() -> None:
    assert _audio_output_problem(["aac"], {}, "mp4")


def test_output_problem_when_audio_dropped() -> None:
    assert _audio_output_problem(["aac"], {"audio_codecs": []}, "mp4")


def test_output_problem_when_incompatible_codec_survives() -> None:
    assert _audio_output_problem(["ac3"], {"audio_codecs": ["ac3"]}, "mp4")
    assert _audio_output_problem(["ac3"], {"audio_codecs": ["ac3"]}, "mov")


def test_output_ok_for_aac_and_for_mkv() -> None:
    assert _audio_output_problem(["ac3"], {"audio_codecs": ["aac"]}, "mp4") is None
    assert _audio_output_problem(["ac3"], {"audio_codecs": ["ac3"]}, "mkv") is None
    assert _audio_output_problem([], {"audio_codecs": []}, "mp4") is None


def test_output_warnings() -> None:
    assert any("没有音轨" in w for w in _audio_output_warnings([], {"audio_codecs": []}))
    assert any("保留了 1 条" in w for w in _audio_output_warnings(
        ["aac", "ac3"], {"audio_codecs": ["aac"]}))
    assert _audio_output_warnings(["aac"], {"audio_codecs": ["aac"]}) == []


# ── 真实 FFmpeg ──────────────────────────────────────────────────────
def _make_video(path: Path, audio_codec: str | None) -> Path:
    args = [settings.ffmpeg_path, "-y", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=25:d=3"]
    if audio_codec:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-c:a", audio_codec]
    else:
        args += ["-an"]
    args += ["-c:v", "mpeg4", "-pix_fmt", "yuv420p", str(path)]
    subprocess.run(args, capture_output=True)
    if not path.exists() or path.stat().st_size == 0:
        pytest.skip(f"无法生成 {audio_codec or '无音轨'} 测试源")
    return path


@pytest.fixture(scope="module")
def ac3_source(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _make_video(tmp_path_factory.mktemp("ac3") / "src.mkv", "ac3")


def test_real_remux_ac3_to_mp4_yields_aac(
    tmp_path: Path, ac3_source: Path
) -> None:
    out = tmp_path / "out.mp4"
    ok, msg = remux_to_container(ac3_source, out, "mp4", ["ac3"])
    assert ok, msg
    assert probe_metadata(out)["audio_codecs"] == ["aac"]


def test_real_fast_clip_ac3_to_mp4_yields_aac(
    tmp_path: Path, ac3_source: Path
) -> None:
    r = clip_video(ac3_source, tmp_path / "clip.mp4", 0.5, duration=1.0, precise=False)
    assert "error" not in r, r
    assert r["audio_codecs"] == ["aac"]


def test_real_precise_clip_ac3_to_mp4_yields_aac(
    tmp_path: Path, ac3_source: Path
) -> None:
    r = clip_video(ac3_source, tmp_path / "clip_p.mp4", 0.5, duration=1.0, precise=True)
    assert "error" not in r, r
    assert r["audio_codecs"] == ["aac"]


def test_real_fast_clip_keeps_aac_track(tmp_path: Path) -> None:
    src = _make_video(tmp_path / "aac_src.mkv", "aac")
    r = clip_video(src, tmp_path / "clip_aac.mp4", 0.5, duration=1.0, precise=False)
    assert "error" not in r, r
    assert r["audio_codecs"] == ["aac"]


def test_real_clip_of_silent_source_stays_silent(tmp_path: Path) -> None:
    src = _make_video(tmp_path / "silent.mp4", None)
    r = clip_video(src, tmp_path / "clip_silent.mp4", 0.5, duration=1.0, precise=False)
    assert "error" not in r, r
    assert r["audio_codecs"] == []
