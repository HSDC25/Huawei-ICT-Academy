"""转 mp4 音频兼容回归：remux 快路径与重编码路径都不得把 Opus/Vorbis 塞进 mp4。"""
from pathlib import Path
from app.transcode_service import _build_remux_args, _build_transcode_args


def _codec_for(args, key):
    return args[args.index(key) + 1] if key in args else None


def test_remux_mp4_opus_video_copy_audio_aac():
    args = _build_remux_args(Path("a.mkv"), Path("b.mp4"), "mp4", "opus")
    assert _codec_for(args, "-c:v") == "copy", "视频应 copy"
    assert _codec_for(args, "-c:a") == "aac", "mp4+opus 音频必须转 aac"


def test_remux_mp4_aac_keeps_streamcopy():
    args = _build_remux_args(Path("a.mkv"), Path("b.mp4"), "mp4", "aac")
    assert "-c" in args and "copy" in args
    assert "-c:a" not in args, "aac 源对 mp4 应整体 -c copy，无需转码"


def test_remux_mkv_opus_keeps_copy():
    args = _build_remux_args(Path("a.webm"), Path("b.mkv"), "mkv", "opus")
    assert "-c" in args and "copy" in args and "-c:a" not in args, "mkv 支持 opus，保持 copy"


def test_transcode_mp4_opus_audio_aac():
    args = _build_transcode_args(Path("a.webm"), Path("o.mp4"), None, 3.0, 0.1, None,
                                 container="mp4", src_audio_codec="opus")
    assert _codec_for(args, "-c:a") == "aac"


def test_transcode_mp4_aac_audio_copy():
    args = _build_transcode_args(Path("a.webm"), Path("o.mp4"), None, 3.0, 0.1, None,
                                 container="mp4", src_audio_codec="aac")
    assert _codec_for(args, "-c:a") == "copy"
