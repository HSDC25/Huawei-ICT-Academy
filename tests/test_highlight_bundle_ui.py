"""精彩片段结果页简化：一段话说明 + 一个压缩包下载入口。

2026-11-30 用户口径："本次裁剪共裁剪了 XX 段，理由是 XXX，已经打包为压缩包了，
前端这个样子会简洁一点"。锁定前端不再逐段铺按钮。
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TRANSCODE_JS = (ROOT / "static" / "js" / "transcode.js").read_text(encoding="utf-8")


def test_highlight_note_mentions_count_reason_and_bundle() -> None:
    assert "本次裁剪共 ${count} 段" in TRANSCODE_JS
    assert "已打包为压缩包" in TRANSCODE_JS
    assert "reasonText" in TRANSCODE_JS
    assert "segment_count" in TRANSCODE_JS


def test_highlight_single_download_entry() -> None:
    # 主下载按钮文案指向压缩包；逐段精彩片段按钮被清单过滤。
    assert 'dlText: "下载精彩片段包"' in TRANSCODE_JS
    assert 'isHighlight && a && a.kind === "highlight"' in TRANSCODE_JS
    # 免责声明仍保留（模型判断不保证符合预期）
    assert "transcode-disclaimer" in TRANSCODE_JS
    assert "不保证符合您的预期" in TRANSCODE_JS
