"""验证一张图片是否带本项目的隐形水印（45° 白色细斜线图案）。

原理
----
隐形水印是"整幅平铺的斜线"：线宽 2px、间距 24px（默认），相位条件是
`(x + y) % 24 < 2`。若图片带这种水印，那么在任意像素上按相位分组求灰度均值，
**相位 0、1 会系统性偏高**；干净的图不会有这个结构（最亮的相位是随机的）。

用法
----
    # 检测某张图
    uv run python scripts/verify_invisible_watermark.py photo.png
    # 自检：现场给这张图加一次水印，再测一遍，证明检测器能测出差别
    uv run python scripts/verify_invisible_watermark.py photo.png --control

判定
----
    score = 线相位均值 − 其余相位均值（单位：灰阶）
    score >= 1.5   明显带水印
    0.5 ~ 1.5      弱信号，疑似（可能被压缩/缩放削弱）
    < 0.5          未检出
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402


def _size(path: Path) -> tuple[int, int, str]:
    out = subprocess.run(
        [settings.ffprobe_path, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,pix_fmt", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout.strip()
    parts = [p for p in out.split(",") if p]
    width, height = int(parts[0]), int(parts[1])
    pix_fmt = parts[2] if len(parts) > 2 else "?"
    return width, height, pix_fmt


def _grey(path: Path, crop: str | None) -> tuple[bytes, int, int]:
    """取 8-bit 灰度原始像素（可按 w:h:x:y 裁剪）。"""
    vf = f"crop={crop},format=gray" if crop else "format=gray"
    proc = subprocess.run(
        [settings.ffmpeg_path, "-v", "error", "-i", str(path), "-vf", vf,
         "-f", "rawvideo", "-"],
        capture_output=True,
    )
    if crop:
        w, h = (int(v) for v in crop.split(":")[:2])
    else:
        w, h, _ = _size(path)
    return proc.stdout, w, h


def phase_means(data: bytes, width: int, height: int, sign: int, spacing: int, step: int = 8) -> list[float]:
    """sign=+1 → (x+y) 即 45°；sign=-1 → (x−y) 即 135°。"""
    total = [0] * spacing
    count = [0] * spacing
    for y in range(0, height, step):
        row = y * width
        for x in range(width):
            phase = (x + sign * y) % spacing
            total[phase] += data[row + x]
            count[phase] += 1
    return [total[i] / count[i] if count[i] else 0.0 for i in range(spacing)]


def measure(path: Path, spacing: int, line_w: int) -> dict:
    data, width, height = _grey(path, None)
    if not data:
        raise SystemExit(f"取像素失败：{path}")
    result = {"width": width, "height": height}
    for sign, key in ((1, "d45"), (-1, "d135")):
        stats = phase_means(data, width, height, sign, spacing)
        line = sum(stats[:line_w]) / line_w
        other = sum(stats[line_w:]) / (len(stats) - line_w)
        order = sorted(range(len(stats)), key=lambda i: -stats[i])[:3]
        result[key] = {"score": line - other, "top": order, "stats": stats}
    return result


def verdict(score: float, top: list[int], line_w: int) -> str:
    if score >= 1.5 and set(top[:line_w]) == set(range(line_w)):
        return "明显带水印"
    if score >= 0.5 and 0 in top:
        return "弱信号·疑似"
    return "未检出"


def show(tag: str, path: Path, spacing: int, line_w: int) -> None:
    m = measure(path, spacing, line_w)
    print(f"\n=== {tag} ({m['width']}×{m['height']}) ===")
    for key, name in (("d45", "45°(x+y)"), ("d135", "135°(x−y)")):
        item = m[key]
        print(f"  {name:<12} score={item['score']:+.2f}  最亮相位={item['top']}  "
              f"→ {verdict(item['score'], item['top'], line_w)}")


def main() -> None:
    ap = argparse.ArgumentParser(description="检测图片是否带本项目的隐形水印")
    ap.add_argument("image", type=Path)
    ap.add_argument("--spacing", type=int, default=24, help="斜线间距（默认 24）")
    ap.add_argument("--line-width", type=int, default=2, help="单根线宽（默认 2）")
    ap.add_argument("--control", action="store_true", help="现场加一次水印作为阳性对照")
    args = ap.parse_args()

    if not args.image.exists():
        raise SystemExit(f"文件不存在：{args.image}")

    print(f"文件：{args.image}")
    _, _, pix_fmt = _size(args.image)
    print(f"像素格式：{pix_fmt}")
    show("待检测文件", args.image, args.spacing, args.line_width)

    if not args.control:
        return

    from app.transcode_service import _create_pattern_tile, watermark_image

    width, height, _ = _size(args.image)
    with tempfile.TemporaryDirectory(prefix="wmverify_") as td:
        tile = Path(td) / "tile.png"
        _create_pattern_tile(tile, style="invisible", angle_deg=45, spacing=args.spacing,
                             color="0xFFFFFF", alpha=20, width=width, height=height)
        out = Path(td) / f"control{args.image.suffix or '.png'}"
        res = watermark_image(args.image, out, watermark_path=tile if tile.exists() else None,
                              style="invisible", width=width, height=height, pix_fmt="rgb24")
        if not out.exists():
            raise SystemExit(f"对照样本生成失败：{res.get('error')}")
        show("阳性对照（现场加隐形水印）", out, args.spacing, args.line_width)
        print("\n若对照能测出、待检测文件测不出，说明该文件确实没有隐形水印。")


if __name__ == "__main__":
    main()
