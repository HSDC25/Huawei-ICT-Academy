#!/bin/bash
# HDR 静态图格式复核（本机 / 云端 FFmpeg 9.0 静态构建通用）
# 目的：实测确认 AVIF(count 路径) 与 JXL(批量路径) 的真输出参数与 CICP，定死文档口径。
# 用法： FFMPEG_BIN=/path/ffmpeg FFPROBE_BIN=/path/ffprobe ./scripts/verify_hdr_formats.sh <video> [起始秒]
set -u
FF="${FFMPEG_BIN:-ffmpeg}"
FP="${FFPROBE_BIN:-ffprobe}"
IN="${1:?用法: $0 <video> [start_sec]}"
T="${2:-1}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

echo "== 环境 =="
"$FF" -version 2>/dev/null | head -1

echo ""
echo "== §11.1 AVIF（count 路径：逐帧独立编码，libaom-av1）=="
"$FF" -y -ss "$T" -i "$IN" -frames:v 1 \
  -c:v libaom-av1 -cpu-used 6 -crf 18 -pix_fmt yuv420p10le \
  -color_primaries bt2020 -color_trc arib-std-b67 -colorspace bt2020nc \
  "$TMP/f.avif" 2>/dev/null
"$FP" -v error -show_streams -select_streams v:0 "$TMP/f.avif" \
  | grep -iE 'codec_name|pix_fmt|color_range|color_space|color_transfer|color_primaries'
echo "  期望: av1 / yuv420p10le / tv / bt2020nc / arib-std-b67 / bt2020 ; colr/nclx CICP=9/18/9"
python3 - "$TMP/f.avif" <<'PY'
import sys
b = open(sys.argv[1], 'rb').read()
i = b.find(b'nclx')
if i >= 0:
    d = b[i+4:i+11]
    prim = int.from_bytes(d[0:2],'big'); trc = int.from_bytes(d[2:4],'big')
    mtx = int.from_bytes(d[4:6],'big'); fr = (d[6] >> 7) & 1
    print(f'  nclx: primaries={prim} transfer={trc} matrix={mtx} full_range={fr}')
else:
    i = b.find(b'colr')
    print('  colr at', i, '(无 nclx)', 'NOT FOUND' if i < 0 else '')
PY

echo ""
echo "== §11.2 JXL（批量路径：libjxl 序列 + -fps_mode passthrough）=="
"$FF" -y -i "$IN" -fps_mode passthrough -frames:v 3 \
  -vf "scale='min(1280,iw)':-2:flags=lanczos" \
  -c:v libjxl -distance 7 -pix_fmt yuv420p10le \
  -color_primaries bt2020 -color_trc arib-std-b67 -colorspace bt2020nc \
  -f image2 "$TMP/f_%05d.jxl" 2>/dev/null
n=0
for f in "$TMP"/f_*.jxl; do
  [ -f "$f" ] || continue
  n=$((n+1))
  echo "  --- $(basename "$f") ---"
  "$FP" -v error -show_streams -select_streams v:0 "$f" \
    | grep -iE 'codec_name|pix_fmt|color_range|color_space|color_transfer|color_primaries'
done
echo "  共 $n 帧；期望: codec_name=jpegxl / pix_fmt=rgb48le / color_primaries=bt2020 / color_transfer=arib-std-b67"
echo "  说明: JXL 为 RGB(rgb48le) 表示，matrix 概念不适用；primaries 9 / transfer 18 存于码流 color_encoding。"

echo ""
echo "== 结论判据 =="
echo "  AVIF: 10-bit YUV + CICP 9/18/9（matrix=9/bt2020nc 有）"
echo "  JXL : rgb48le(RGB) + primaries 9 / transfer 18（matrix 不适用）"
echo "  两者均不做 tone map，保留 HLG 基础层；逐帧动态元数据不承载（格式边界）。"
