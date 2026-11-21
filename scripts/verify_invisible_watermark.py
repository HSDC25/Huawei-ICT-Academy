"""验证一张图片是否带本项目的隐形水印。

现在的隐形水印是 DWT-DCT 盲水印（`app/invisible_wm.py`），所以验证方式变了：
不再是"找条纹"，而是**按口令真的把载荷提取出来**。载荷定长 12 字节
（≤10 字节文案 + CRC8 校验位 + 保留位），一次提取就够。

三档判定：
  - 提取成功且 CRC 通过 → **有水印**
  - 正文可读但 CRC 不通过 → **疑似**（多半是重压缩把校验位压坏了，建议拿原图复核）
  - 其余 → **无水印**（无水印的图也能读出 12 字节噪声，靠 CRC 把误报压到 1/256 量级）

`--pattern` 保留旧的 45° 斜纹扫描，用来验证**可见**的 tiled 水印（那类仍是图案）。

用法
----
    uv run python scripts/verify_invisible_watermark.py photo.png
    uv run python scripts/verify_invisible_watermark.py photo.png --control
    uv run python scripts/verify_invisible_watermark.py tiled.png --pattern

`--control` 会现场给这张图嵌一次盲水印再提取。**只有对照能提取出来、待检测文件
提取不出来，"没有水印"这个结论才成立。**
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import invisible_wm  # noqa: E402
from app.config import settings  # noqa: E402

try:  # 可选：图案扫描需要 numpy/opencv
    import cv2
    import numpy as np

    HAVE_NUMPY = True
except Exception:  # pragma: no cover - 依赖缺失时跳过图案扫描
    HAVE_NUMPY = False

VERDICT_HIT = 1.0
VERDICT_MAYBE = 0.4


def _ffprobe() -> str:
    """配置里没写就退到 PATH，再退到"和 ffmpeg 同目录"。"""
    configured = str(getattr(settings, "ffprobe_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffprobe")
    if found:
        return found
    ff = str(getattr(settings, "ffmpeg_path", "") or "") or shutil.which("ffmpeg") or ""
    if not ff:
        raise SystemExit("找不到 ffprobe：请在 .env 里配置，或把 ffmpeg 放进 PATH")
    path = Path(ff)
    return str(path.with_name(path.name.replace("ffmpeg", "ffprobe")))


def _size(path: Path) -> tuple[int, int, str]:
    out = subprocess.run(
        [_ffprobe(), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height,pix_fmt", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout.strip()
    parts = [p for p in out.split(",") if p]
    return int(parts[0]), int(parts[1]), (parts[2] if len(parts) > 2 else "?")


# ---------------------------------------------------------------- 盲水印提取
def show_blind(tag: str, path: Path) -> dict:
    width, height, _ = _size(path)
    got = invisible_wm.looks_like_text(path)
    print(f"\n=== {tag}（盲水印 / {width}×{height}）===")
    if "error" in got:
        print(f"  提取失败：{got['error']}")
        print("  判定：无法判断")
        return got
    if got["ok"] and got["verified"]:
        print(f"  提取成功、CRC 校验通过：{got['payload']!r}")
        print("  判定：有水印")
    elif got["ok"]:
        print(f"  正文可读但校验位未通过：{got['payload']!r}")
        print("  判定：疑似（多半是重压缩把校验位压坏了，建议拿原图复核）")
    else:
        print(f"  提取结果为噪声（{got['raw'][:12]!r}），不是文案")
        print("  判定：无水印")
    return got


# ---------------------------------------------------------------- 图案（tiled）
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


def scan_pattern(path: Path, line_w: int = 2) -> dict:
    """盲扫 spacing 6~64 × 两个方向，给最强匹配与频谱 SNR。"""
    if not HAVE_NUMPY:
        return {"unsupported": True}
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return {"unsupported": True}
    res = img.astype(np.float32) - cv2.GaussianBlur(img.astype(np.float32), (0, 0), 3.0)
    best = {"score": 0.0, "spacing": 0, "angle": 0}
    for spacing in range(6, 65):
        for sign, angle in ((1, 45), (-1, 135)):
            score = _matched(res, spacing, sign, line_w)
            if score > best["score"]:
                best = {"score": score, "spacing": spacing, "angle": angle}
    best["snr_db"] = _fft_snr(res, best["spacing"], best["angle"]) if best["spacing"] else 0.0
    return best


def show_pattern(path: Path) -> None:
    best = scan_pattern(path)
    print("\n--- 45° 斜纹扫描（可见的 tiled 水印）---")
    if best.get("unsupported"):
        print("  跳过：需要 numpy + opencv")
        return
    text = ("有水印" if best["score"] >= VERDICT_HIT
            else "疑似" if best["score"] >= VERDICT_MAYBE else "无水印")
    print(f"  最强匹配：spacing={best['spacing']} 方向={best['angle']}° 分数={best['score']:+.3f}")
    print(f"  频谱峰 SNR = {best['snr_db']:+.2f} dB（相对全谱中位数）")
    print(f"  判定：{text}")


# ---------------------------------------------------------------- 入口
def main() -> None:
    ap = argparse.ArgumentParser(description="检测图片是否带本项目的隐形水印（DWT-DCT 盲水印）")
    ap.add_argument("image", type=Path)
    ap.add_argument("--payload", default="yanlian", help="--control 时嵌入的载荷（≤12 字节）")
    ap.add_argument("--control", action="store_true", help="现场嵌一次盲水印作阳性对照")
    ap.add_argument("--pattern", action="store_true", help="额外扫一遍 45° 斜纹（tiled 可见水印）")
    args = ap.parse_args()

    if not args.image.exists():
        raise SystemExit(f"文件不存在：{args.image}")
    print(f"文件：{args.image}")
    show_blind("待检测文件", args.image)
    if args.pattern:
        show_pattern(args.image)

    if args.control:
        with tempfile.TemporaryDirectory(prefix="wmverify_") as td:
            out = Path(td) / f"control{args.image.suffix or '.png'}"
            info = invisible_wm.embed(args.image, out, args.payload)
            if "error" in info:
                raise SystemExit(f"对照样本生成失败：{info['error']}")
            show_blind("阳性对照（现场嵌入）", out)
        print("\n对照能提取、待检测文件提取不出 ⇒ 该文件确实没有盲水印。")

    if not HAVE_NUMPY:
        print("\n提示：加 --with numpy --with opencv-python-headless 才能用 --pattern。")


if __name__ == "__main__":
    main()
