"""验证一张图片是否带本项目的隐形水印（45° 细斜线图案）。

原理
----
隐形水印是整幅平铺的斜线（默认线宽 2px、间距 24px、45°），相位条件是
`(x + y) % 24 < 2` 的像素被按 opacity 提亮。若图片带这种水印，按相位分组求灰度均值，
**线相位（0、1）会系统性偏高**——这就是一次匹配滤波。

两种模式
--------
1. 装了 numpy/opencv 时（推荐）：**盲扫** spacing 6~64 × 两个方向，不预设间距；
   再用 2D FFT 在该间距对应频率上找谱峰，给出相对中位数的 dB 信噪比作为旁证。
   `uv run --with opencv-python-headless --with numpy python scripts/verify_invisible_watermark.py x.png`
2. 没装时：退回纯 Python，只在默认间距上算两个方向的相位分。

用法
----
    uv run python scripts/verify_invisible_watermark.py photo.png
    uv run python scripts/verify_invisible_watermark.py photo.png --control

`--control` 会现场给这张图加一次水印（走流水线默认强度）再测一遍。**只有对照能测出、
待检测文件测不出，"没有水印"这个结论才成立。**

判定：匹配分 ≥1.0 有水印 / 0.4~1.0 疑似 / <0.4 无水印
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings  # noqa: E402

try:  # 可选加速：盲扫 + FFT 需要 numpy
    import cv2
    import numpy as np

    HAVE_NUMPY = True
except Exception:  # pragma: no cover - 依赖缺失时走纯 Python
    HAVE_NUMPY = False

VERDICT_HIT = 1.0
VERDICT_MAYBE = 0.4


def _size(path: Path) -> tuple[int, int, str]:
    out = subprocess.run(
        [settings.ffprobe_path, "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,pix_fmt", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout.strip()
    parts = [p for p in out.split(",") if p]
    return int(parts[0]), int(parts[1]), (parts[2] if len(parts) > 2 else "?")


def _grey(path: Path) -> tuple[bytes, int, int]:
    proc = subprocess.run(
        [settings.ffmpeg_path, "-v", "error", "-i", str(path), "-vf", "format=gray",
         "-f", "rawvideo", "-"],
        capture_output=True,
    )
    if not proc.stdout:
        raise SystemExit(f"取像素失败：{path}")
    width, height, _ = _size(path)
    return proc.stdout, width, height


def verdict(score: float) -> str:
    if score >= VERDICT_HIT:
        return "有水印"
    if score >= VERDICT_MAYBE:
        return "疑似"
    return "无水印"


# ---------------------------------------------------------------- 纯 Python 退化路径
def _phase_score_py(data: bytes, width: int, height: int, sign: int,
                    spacing: int, line_w: int, step: int = 8) -> float:
    total = [0] * spacing
    count = [0] * spacing
    for y in range(0, height, step):
        row = y * width
        for x in range(width):
            phase = (x + sign * y) % spacing
            total[phase] += data[row + x]
            count[phase] += 1
    means = [total[i] / count[i] if count[i] else 0.0 for i in range(spacing)]
    line = sum(means[:line_w]) / line_w
    other = sum(means[line_w:]) / (len(means) - line_w)
    return line - other


# ---------------------------------------------------------------- numpy 路径
def _high_pass(img: "np.ndarray", sigma: float = 3.0) -> "np.ndarray":
    blur = cv2.GaussianBlur(img.astype(np.float32), (0, 0), sigma)
    return img.astype(np.float32) - blur


def _matched(res: "np.ndarray", spacing: int, sign: int, line_w: int = 2) -> float:
    h, w = res.shape
    yy, xx = np.mgrid[0:h, 0:w]
    mask = ((xx + sign * yy) % spacing) < line_w
    return float(res[mask].mean() - res[~mask].mean())


def _fft_snr(res: "np.ndarray", spacing: int, angle: int) -> float:
    h, w = res.shape
    win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
    spectrum = np.abs(np.fft.fftshift(np.fft.fft2(res * win)))
    cy, cx = h // 2, w // 2
    fy = h / spacing
    fx = (w / spacing) * (1 if angle == 45 else -1)
    y0, x0 = int(round(cy + fy)), int(round(cx + fx))
    patch = spectrum[max(0, y0 - 3): y0 + 4, max(0, x0 - 3): x0 + 4]
    median = float(np.median(spectrum))
    if not patch.size or median <= 0 or patch.max() <= 0:
        return 0.0
    return float(20 * np.log10(patch.max() / median))


def analyse(path: Path, spacing: int, line_w: int) -> dict:
    if HAVE_NUMPY:
        img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if img is None:
            raise SystemExit(f"读不到图片：{path}")
        res = _high_pass(img)
        best = {"score": 0.0, "spacing": 0, "angle": 0}
        for s in range(6, 65):
            for sign, angle in ((1, 45), (-1, 135)):
                score = _matched(res, s, sign, line_w)
                if score > best["score"]:
                    best = {"score": score, "spacing": s, "angle": angle}
        best["snr_db"] = _fft_snr(res, best["spacing"], best["angle"]) if best["spacing"] else 0.0
        best["mode"] = "盲扫 + FFT"
        return best

    data, width, height = _grey(path)
    best = {"score": 0.0, "spacing": spacing, "angle": 0}
    for sign, angle in ((1, 45), (-1, 135)):
        score = _phase_score_py(data, width, height, sign, spacing, line_w)
        if score > best["score"]:
            best = {"score": score, "spacing": spacing, "angle": angle}
    best["snr_db"] = None
    best["mode"] = f"相位统计（固定间距 {spacing}）"
    return best


def show(tag: str, path: Path, spacing: int, line_w: int) -> dict:
    width, height, _ = _size(path)
    m = analyse(path, spacing, line_w)
    print(f"\n=== {tag} ({width}×{height}) ===")
    print(f"  方式：{m['mode']}")
    print(f"  最强匹配：spacing={m['spacing']} 方向={m['angle']}° 分数={m['score']:+.3f}")
    if m["snr_db"] is not None:
        print(f"  频谱峰 SNR = {m['snr_db']:+.2f} dB（相对全谱中位数）")
    print(f"  判定：{verdict(m['score'])}")
    return m


def main() -> None:
    ap = argparse.ArgumentParser(description="检测图片是否带本项目的隐形水印")
    ap.add_argument("image", type=Path)
    ap.add_argument("--spacing", type=int, default=24, help="纯 Python 模式下的间距（默认 24）")
    ap.add_argument("--line-width", type=int, default=2)
    ap.add_argument("--control", action="store_true", help="现场加水印作阳性对照")
    args = ap.parse_args()

    if not args.image.exists():
        raise SystemExit(f"文件不存在：{args.image}")
    print(f"文件：{args.image}")
    show("待检测文件", args.image, args.spacing, args.line_width)

    if args.control:
        from app.transcode_service import _create_pattern_tile, watermark_image

        width, height, _ = _size(args.image)
        with tempfile.TemporaryDirectory(prefix="wmverify_") as td:
            tile = Path(td) / "tile.png"
            _create_pattern_tile(tile, style="invisible", angle_deg=45, spacing=args.spacing,
                                 color="0xFFFFFF", width=width, height=height)
            out = Path(td) / f"control{args.image.suffix or '.png'}"
            # 不传 opacity：走流水线默认强度（隐形 0.04），测的就是线上实际效果
            info = watermark_image(args.image, out, watermark_path=tile if tile.exists() else None,
                                   style="invisible", width=width, height=height, pix_fmt="rgb24")
            if not out.exists():
                raise SystemExit(f"对照样本生成失败：{info.get('error')}")
            show("阳性对照（流水线默认强度）", out, args.spacing, args.line_width)
        print("\n对照能测出、待检测文件测不出 ⇒ 该文件确实没有隐形水印。")

    if not HAVE_NUMPY:
        print("\n提示：加 --with numpy --with opencv-python-headless 可启用盲扫与 FFT 频谱验证。")


if __name__ == "__main__":
    main()
