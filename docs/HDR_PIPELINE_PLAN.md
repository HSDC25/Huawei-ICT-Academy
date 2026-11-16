# HDR 处理方案 v2（HDR 原样保留 / 转 SDR / 截图 / 杜比视界 / HDR Vivid）

> 更新：在原方案基础上，纳入 2026-11-14 的本机实测报告与 FFmpeg 官方文档交叉验证。
> 实测环境：本机 gyan.dev FFmpeg（libavcodec 62 / libx265 4.1+211 10bit）；云端为项目静态包 `n9.0.2-57-gd838f9f9ae-20261112`（aarch64）。云端需再复核一次（§13）。

---

## 0. 摘要：三条铁律（HDR 原样保留）

**压缩 / 加水印后，位深、色彩元数据、亮度曲线、分辨率、帧率全部与源一致是可以做到的**。之前输出 HDR 全丢，是因为同时踩了三件事：降成 8bit、打上 bt709 标签、tone mapping 没跑。反过来守住三条即可：

| # | 铁律 | 做法 |
|---|---|---|
| 1 | **不做任何 tone mapping / zscale / scale / format 滤镜** | 主视频链路 `-vf` 只放水印（或为空） |
| 2 | **不降位深** | `libx265` + 显式 `-pix_fmt yuv420p10le`；禁止 `libx264`(默认 8bit) |
| 3 | **不改色彩标签** | `-color_primaries/-color_trc/-colorspace` 从 ffprobe **原样复制**，绝不硬编码 bt709 |

> 截图例外（见 §7）：**SDR JPEG 预览**才 tone map；**HDR 截图直出 10-bit AVIF/JXL**，不做 tone map，CICP 保留 BT.2020+HLG。

---

## 1. 实测证据（本机已跑通）

### 1.1 输出元数据（ffprobe）

| 项 | 源 | 保留 HDR 输出 | 之前的错误输出 |
|---|---|---|---|
| codec/profile | hevc / Main 10 | **hevc / Main 10** | h264 / High |
| pix_fmt | yuv420p10le | **yuv420p10le** | yuv420p |
| color_primaries | bt2020 | **bt2020** | bt709 |
| color_transfer | arib-std-b67 | **arib-std-b67** | bt709 |
| color_space | bt2020nc | **bt2020nc** | bt709 |
| color_range | tv | **tv** | tv |
| codec_tag | hvc1 | **hvc1**（需 `-tag:v hvc1`） | avc1 |

### 1.2 亮度分布（第 10 帧，signalstats，10-bit 尺度 0–1023）

| 路径 | YMIN | YAVG | YHIGH | YMAX |
|---|---|---|---|---|
| 源 | 27 | **538.789** | **830** | 979 |
| 纯压缩保留 HDR | 31 | **538.778** | **830** | 984 |
| 压缩 + drawtext 水印 | 31 | **539.239** | **830** | 984 |

YAVG 差约 0.002%，YHIGH 完全相同；YMIN/YMAX 几级差来自有损压缩，不是色彩转换。

### 1.3 drawtext 原生支持 10-bit（无需先降 8bit 再升回）

滤镜协商日志：`pixfmt:yuv420p10le ... csp:bt2020nc ... arib-std-b67`，未插入 `auto_scale`，没有降位深。→ 水印可直接烧在 10-bit HLG 主画面上。

### 1.4 “一模一样”的边界

- 完全一致：位深、色彩三要素标签、色域、传递函数、亮度曲线、分辨率、帧率、时长、音轨（`-c:a copy`）。
- 必然微差：逐像素码值（CRF 20~23 下肉眼不可辨）。字面无损用 `-qp 0`（体积更大，失去“压缩”意义）。

---

## 2. 现有代码 Bug 清单（对照本项目 `app/transcode_service.py`）

| Bug | 现象 | 位置/原因 | 修法 |
|---|---|---|---|
| 强制 HDR→SDR | 输出无 HDR、偏暗 | `_build_tonemap_filter()` 无条件 tonemap+hable+bt709 | 改为“按模式”：默认**不做 tonemap**，仅保留水印滤镜 |
| 降位深 | 10bit→8bit | `_build_transcode_args()` 固定 `-pix_fmt yuv420p` + `libx264` | HDR 直通用 `libx265 + yuv420p10le` |
| 色彩标签写死 | 元数据丢失 | 固定 `-color_primaries bt709 ...` | 用 probe 读到的 `prim/trc/matrix` 原样写 |
| 截图发灰 | ZIP 内图片灰 | `_extract_thumbnails()` 源自 `output_path`（已 SDR），又对 `is_hdr` 再 tonemap 一次 → **二次映射** | 截图统一从**源文件**一次解码 + **一次** tonemap（§7） |
| 截图尺寸写死 | 分辨率不符 | 固定 `scale=480:-1` | 用计划 `max_length` 计算 `scale='min(N,iw)':-2` |
| 两遍解码 | 慢 | 先出 `output.mp4` 再打开它截帧 | 截帧从源、一次解码；可合并单进程 `split`（§8） |
| HDR 识别不全 | HLG 被误判 SDR | `_detect_hdr()` 未读 `pix_fmt`(位深)/`side_data`(DV/HDR10+/Vivid) | 扩展 probe（§6.1） |
| 旧文档的错滤镜 | 直接报错 | `zscale=cin=2020` 是错的：`cin`=input chroma location(-1..5) | 输入原语用 `pin/min/tin`（§5.3） |

---

## 3. HDR 基础（务必按“标签+位深+元数据”三维处理）

- transfer：`smpte2084`=PQ(HDR10/HDR10+/DV)；`arib-std-b67`=HLG；`bt709`=SDR。
- primaries/space：HDR 用 `bt2020 / bt2020nc`；SDR 用 `bt709`。
- 位深：HDR 母版 10bit(`yuv420p10le`)；H.264(8bit) 无法承载 HDR，保留必须 HEVC main10 或 AV1 10bit。
- 静态元数据：HDR10 的 mastering-display / MaxCLL；HLG 通常没有；HDR10+/DV/Vivid 是动态元数据。
- **判断文件对不对，用 `ffprobe` 看元数据，不要用 SDR 屏肉眼判断**（SDR 播放 10bit HLG 天然发灰，是显示链路问题）。

---

## 4. 策略矩阵与双模式

| 模式 | 输出 | 速度 | 适用 |
|---|---|---|---|
| `preserve_hdr=true`（默认，源是 HDR 时） | HEVC Main10 / 同源 PQ 或 HLG / 10bit，与源同规格 | 慢 | 保留 HDR、素材本身 HDR |
| `preserve_hdr=false` | H.264 8bit bt709（正确 tone map） | 快 | 需要广泛兼容 / 播放器不支持 HDR |
| 仅截图 | 不转码，从源截帧 | 快 | 只要封面 |

规则：**默认保留 HDR；只有用户明确“要 SDR/发微信/兼容普通设备”才转 SDR**。计划/UI 要有这个显式开关与标签。

---

## 5. 可直接用的命令（已实测）

### 5.1 纯压缩，保留 HDR
```bash
ffmpeg -y -i input.mp4 \
  -c:v libx265 -pix_fmt yuv420p10le -preset fast -crf 20 \
  -x265-params "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc:range=limited" \
  -color_primaries bt2020 -color_trc arib-std-b67 -colorspace bt2020nc \
  -tag:v hvc1 -movflags +faststart -c:a copy output_hdr.mp4
```

### 5.2 压缩 + 文字水印，保留 HDR
```bash
ffmpeg -y -i input.mp4 \
  -vf "drawtext=text='靠谱的不靠谱工坊':fontfile=/usr/share/fonts/cjkuni-ukai/ukai.ttc:\
fontsize=h*0.04:fontcolor=white@0.7:x=w-tw-20:y=h-th-20:shadowx=2:shadowy=2:shadowcolor=black@0.5" \
  -c:v libx265 -pix_fmt yuv420p10le -preset fast -crf 20 \
  -x265-params "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc:range=limited" \
  -color_primaries bt2020 -color_trc arib-std-b67 -colorspace bt2020nc \
  -tag:v hvc1 -movflags +faststart -c:a copy output_hdr_wm.mp4
```

### 5.3 参数要点

- `-pix_fmt yuv420p10le` 显式锁 10bit；`-tag:v hvc1`（x265 默认写 `hev1`，苹果/浏览器只认 `hvc1`）。
- `-color_*` 三件套 + `-x265-params colorprim/transfer/colormatrix`：标签与编码器内部双保险。
- **禁止** `-colorspace bt709`、`zscale`/`tonemap`/`format=yuv420p`（主视频链路）。
- zscale 输入原语：`primaries`=`pin`、`matrix`=`min`、`transfer`=`tin`；**`cin` 是 input chroma location（-1..5），写成 `cin=2020` 直接报错**。
- 目标体积：HEVC 同画质码率约为 H.264 的 50–70%，沿用旧公式需乘 ~0.6。

### 5.4 保留目标体积（两遍编码可选）
两遍只为精确控体积；演示优先**单遍 CRF**。若必须两遍：pass1 用 `-b:v {bitrate} -pass 1 -an -f mp4 /dev/null`，pass2 加 `-pass 2` 与上述 HDR 参数。

---

## 6. 服务器代码修正片段

### 6.1 ffprobe 字段名（最易错）
```python
def probe_color_meta(stream: dict) -> dict:
    prim = stream.get("color_primaries", "")
    trc  = stream.get("color_transfer", "")   # 字段是 color_transfer，不是 color_trc
    mtx  = stream.get("color_space", "")
    fmt  = stream.get("pix_fmt", "")
    is_hdr = prim == "bt2020" and trc in ("smpte2084", "arib-std-b67")
    is_10bit = ("10" in fmt) or ("12" in fmt)
    kind = "hdr10" if trc == "smpte2084" else "hlg" if trc == "arib-std-b67" else "sdr"
    return {"prim": prim, "trc": trc, "matrix": mtx, "pix_fmt": fmt,
            "is_hdr": is_hdr, "is_10bit": is_10bit, "kind": kind}
```
> 源是 `arib-std-b67`(HLG) 而非 `smpte2084`(PQ)；若只判 PQ 或读错字段名，HDR 分支整条不进 → 被当 SDR 处理并打 bt709。

### 6.2 分支化命令构造
```python
def build_video_args(meta, preserve_hdr=True, watermark_vf="", bitrate=None):
    args=[]
    if preserve_hdr and meta["is_hdr"]:
        args += ["-c:v","libx265","-pix_fmt","yuv420p10le","-preset","fast"]
        args += (["-crf","20"] if bitrate is None else ["-b:v",str(bitrate)])
        args += ["-x265-params",
                 f"colorprim={meta['prim']}:transfer={meta['trc']}:colormatrix={meta['matrix']}:range=limited"]
        args += ["-color_primaries",meta["prim"],"-color_trc",meta["trc"],"-colorspace",meta["matrix"]]
        args += ["-tag:v","hvc1"]
        vf = watermark_vf    # 只允许水印，绝不拼 tonemap/scale/format
    else:
        args += ["-c:v","libx264","-pix_fmt","yuv420p","-preset","fast"]
        args += (["-crf","20"] if bitrate is None else ["-b:v",str(bitrate)])
        args += ["-color_primaries","bt709","-color_trc","bt709","-colorspace","bt709"]
        vf = (tonemap_sdr_chain() if meta["is_hdr"] else "setsar=1")
        if watermark_vf: vf += "," + watermark_vf
    if vf: args += ["-vf", vf]
    return args
```

### 6.3 必须补的三件事
1. **日志留痕**：打印 `meta` 判定、`preserve_hdr`、最终 `-vf` 与 `-color_*`（这次踩坑就是没留痕）。
2. **回归断言**：转码后再 `ffprobe` 输出，断言 `pix_fmt` 与三个 color 字段 == 源；不等则 job=failed 并报错，绝不静默产出 SDR。
3. **修掉旧链错误**：`zscale=cin=2020` 非法；正确用 `pin/min/tin`。

---

## 7. 截图：默认只出 SDR JPEG（tone map 一次）；HDR 静态图按需直出 10-bit

默认目标是 **8-bit SDR JPEG**：HLG 直写会发白，必须走下面的 tone map 链。只有用户明确要 HDR 图片时（计划层 `thumbnail.params.format = "hdr"`），才额外产出 **HDR 静态图（10-bit AVIF/JXL）**——直出、不做 tone map，CICP 原样保留 BT.2020 + HLG。**主视频不转；仅 SDR 截图才转**。默认单轨而不双轨的原因见 §7.1：双轨全片约 3.9GB，是「单轨 + 300 帧上限」的数十倍。

```bash
ffmpeg -y -ss {t} -i input.mp4 -frames:v 1 \
  -vf "zscale=tin=arib-std-b67:pin=bt2020:min=bt2020nc:t=linear:npl=150,\
format=gbrpf32le,tonemap=tonemap=mobius:param=0.3:desat=0,\
zscale=p=bt709:t=bt709:m=bt709:r=tv,format=yuv420p,\
hqdn3d=8:6:12:9,scale='min(1920,iw)':-2:flags=lanczos" \
  -q:v 2 frame.jpg
```

- `tonemap` **只接受单精度浮点**（`gbrpf32le/gbrapf32le`），必须在 `zscale=t=linear` 后插 `format=gbrpf32le`——旧链缺这个是真 bug。
- 算法与参数：`npl=150` + `tonemap=mobius:param=0.3:desat=0`。`hable` 在 HLG 链上等于压两次（HLG 已被 zscale 按 OOTF 线性化），实测真 Vivid 片源下 luma 均值只有 34.1、83.6% 像素亮度 <40，已弃用；`desat=0` 保饱和（默认 2 会掉色）。
- `npl` 为什么是 150：舞台大屏是高饱和蓝，`desat=0` 保饱和会让蓝通道先顶到 255。实测「任一通道 >=254」的像素占比在 84.95s 帧 9.20%、320s 全亮帧 11.12%（近白像素 Y>=250 只有 0.34%，所以不是整体过曝，是单通道削顶把屏上渐变糊平）。`npl=100` 改为 150 后降到 3.79% / 5.23%（约减半），亮度降 9~12%（Yavg 66.2->59.0），仍比旧 `hable/npl=600`（34.1）亮 1.7 倍；取 160 / 200 则边际递减（320s 帧 5.23%->4.49% / 1.81%，亮度再掉 2% / 12%）。
- 需要“保留 HDR 的截图素材”：额外导出 **16bit PNG**（不 tonemap，保留 bt2020/PQ/HLG 标签）：
  `... -vf "scale='min(1920,iw)':-2:flags=lanczos" -pix_fmt rgb48be frame_hdr.png`
- ZIP 内默认只给 `*.jpg`（SDR）；用户明确要 HDR 图片时再额外给 `*.jxl` / `*.avif`。双轨全片 8154 帧按 FFmpeg 9.0 实测外推约 3.9GB（单轨约 3.2GB、单轨加 300 帧上限约 116MB），且 JPEG/JXL 已是压缩格式，ZIP deflate 压缩率只有 100.0~100.3%，压不下来。
- `max_length` 默认 1920（`scale='min(<N>,iw)':-2:flags=lanczos`）；默认 960 时 4K 片源缩到 540p 会明显发软。`complete` 模式另有 `FRAME_HARD_LIMIT = 300` 帧硬上限，防止 GB 级 ZIP 与超长编码。

### 7.1 为什么默认单轨（2026-11-15 实测）

真 Vivid 片源（3840x2160 yuv420p10le，8154 帧），用 FFmpeg 9.0（含 libjxl）在 1920 长边下实测
30 帧：JXL（`-distance 7`）均值 86.3KB/帧，同帧 SDR JPEG（`-q:v 2`）均值 396.3KB/帧。
按 8154 帧外推：仅 JXL 约 700MB、仅 SDR JPG 约 3.2GB、双轨约 3.9GB；而新默认
（单轨 SDR + `FRAME_HARD_LIMIT=300`）只有约 116MB。ZIP 对 JPEG/JXL 的 deflate 压缩率
仍是 100.0~100.3%，压不动。每帧 SDR JPG 比 JXL 大约 4.6 倍，所以默认只留 SDR。

> 早期版本这里写的是「双轨 2811.6MB、单轨 363MB、7.7 倍」，那组数字来自本地 Python 侧 libjxl，
> 编码时把 Y/U/V 三平面拼成了单通道灰度图（见 cloud 文档 §11.11 四），单帧只有 45.4KB，偏低约一半，
> 已作废。

编码耗时（同机实测，4K 源 → 1920 输出）：JXL 294ms/帧、SDR JPEG 82ms/帧、AVIF（`-cpu-used 4 -crf 30`）
单帧 2.97 秒。AVIF 比 JXL 慢约 10 倍且体积更大（112KB vs 86KB），但 Safari 与旧版 Chrome 不认 JXL，
所以 HDR 主文件两条都保留，前端按 JXL → AVIF → JPEG 回退。

降噪参数：暗区高频能量在 tone map 提亮后从 6.65 升到 21.20；`hqdn3d=8:6:12:9` 降到 16.08
（-6.7%）同时细节只掉 5.0%（15.73 -> 14.94），是实测最平衡的一档。`nlmeans` 更干净但吃细节，
`hqdn3d=16` 细节掉得更多，均不采用。降噪只挂在截图链，主视频不降噪。


---

## 8. 消除“两遍解码”与性能

- **禁止**：先转码出 `output.mp4`，再打开 `output.mp4` 截帧（源被解码两次、截二次压缩产物）。
- 方案 A（推荐）：单进程一次解码，`-filter_complex "[0:v]split=2[vmain][vshot]"`，转码 map `[vout]`，截帧用 `select` 一次输出多帧。
- 方案 B（折中）：截帧直接从 `source_path` 解码，多个时间点用 `select` 合并到一次 ffmpeg。
- 性能：4 核无 GPU，x265 `medium` 基本跑满；演示用 `-preset fast/veryfast` + **单遍 CRF**；异步 job + 进度轮询兜住（已实现）。

---

## 9. Dolby Vision（DV）

- 探测 `dv_profile`/`dv_level`/`dv_bl_signal_compatibility_id`（FFmpeg 解析 `DOVI configuration record`）。
- 保留：`-c copy` 仅重封装（可加水印则需重编码，DV RPU 保真需 `dovi_tool` 抽取/注入或 `dovi_split` 处理多层）。
- 转 SDR：有 GPU 可用 `libplacebo`（读 DV 动态元数据）；无 GPU 按 HDR10 基底层 tonemap，**动态元数据丢失**需明示。
- `dv_profile=5`（纯 IPT）普通 tonemap 会偏色，需专门处理。

---

## 10. HDR Vivid（菁彩 HDR / CUVA 005.1）

- 本构建**可解析**：`DYNAMIC_HDR_VIVID`、`HDR Dynamic Metadata CUVA 005.1 2021 (Vivid)`、`av_dynamic_hdr_vivid_*`；ffprobe 侧数据可判定。
- **编码器不原生写回** Vivid SEI（libx265 无对应参数，FFmpeg bitstream filters 仅 `dovi_rpu/dovi_split`，无 vivid）。
- 策略：① 保留＝`-c copy` 重封装；② 转 SDR＝按 PQ/HLG 基底层 tonemap（动态元数据丢失）；③ 重编码保 Vivid＝本机 FFmpeg 做不到（x265 无 CUVA SEI 写入路径），需自研 HEVC SEI(T.35) 注入或广电级转码器；本项目的转码即**服务端 FFmpeg**，不依赖华为云 MPC。
- 探测要点：Vivid 基础层颜色标签可为 **HLG（`bt2020 + arib-std-b67`，本项目真片源实测）** 或 PQ（`smpte2084`）；**必须靠帧级 side_data（`DYNAMIC_HDR_VIVID` / `CUVA 005.1`）区分**，不能只看 transfer，也不能看文件名。

---

## 11. FFmpeg 9.0 特性核查（云端）

- 版本串 `n9.0.2-57-g...-20261112` = 9.0.2 之后第 57 提交的滚动快照；全库 ABI 跃迁（libavcodec 63 / libavfilter 12 / libswscale 10）。**演示前不要升级二进制**（已 OBS 备份）。
- 对本机（aarch64，无 GPU）**真正受益**：AArch64 NEON 优化、SMPTE 2094-50 动态 HDR 元数据解析/透传、ffprobe 新 side data。GPU 类（libplacebo/Vulkan/CUDA/AMF）**一律用不上，别当卖点**。
- 对 §0 三条铁律**无影响**（已在 9.0 官方 filters 文档交叉验证：cin 范围、tonemap 需 gbrpf32le、tin=arib-std-b67 均一致）。
- 云端必须实测一次（本机是 8.x dev）：见 §13。

---

## 12. 实施步骤与验收

1. **probe 增强**：pix_fmt/位深、DV/HDR10+/Vivid side_data、mastering/CLL；`hdr_type` 含 HDR10/HLG/HDR10+/DolbyVision/HDR Vivid。
2. **双模式转码**：默认 `preserve_hdr`；输出 HDR 时用 libx265+yuv420p10le+源色彩标签；转 SDR 时才 tonemap。
3. **截图修复**：从源一次解码、一次 tonemap、`max_length` 生效、JPG+16bit PNG。
4. **去两遍解码**：合并/直取源，耗时目标下降 ≥30%。
5. **断言与日志**：输出元数据 == 源，否则失败并报错。
6. **DV/Vivid 边界**：策略与文案（保留=重封装 / 转 SDR=丢动态元数据 / 重编码保 Vivid 需 MPC）。

验收：`ffprobe` 输出 `pix_fmt=yuv420p10le` 且三色字段与源逐字一致；截图亮度正常；同片源耗时下降。

---

## 13. 复核命令

```bash
ffmpeg -version | head -3
ffmpeg -hide_banner -h filter=zscale | grep -A8 "cin"
ffmpeg -hide_banner -h filter=tonemap | grep -iE "single precision|gbrpf32le|desat"
ffmpeg -decoders 2>/dev/null | grep -iE "dav1d|av1"
ffprobe -v error -select_streams v:0 \
  -show_entries stream=codec_name,profile,pix_fmt,color_range,color_space,color_transfer,color_primaries,codec_tag_string \
  -of default=nw=1 OUT.mp4
ffmpeg -v error -i FILE -vf "select=eq(n\,10),signalstats,metadata=print:file=-" -frames:v 1 -f null - | grep -E "YAVG|YHIGH"
```

---

## 14. 风险与参考

- 无 GPU：libplacebo/Vulkan 不可依赖；高质量 tonemap 用 `zscale+tonemap(mobius/hable)`。
- H.264 8bit 无法携带 HDR；保留 HDR 必须 HEVC/AV1 10bit（播放器兼容需评估）。
- DV/Vivid 动态元数据的“重编码保留”依赖外部工具/MPC，本机 FFmpeg 原生做不到。
- 参考：FFmpeg filters `tonemap`/`zscale`/`libplacebo`、codecs `libx265`；FFmpeg 9.0 Changelog；`dovi_tool`；UWA HDR Vivid（CUVA 005.1）。

---

## 15. 实施状态（2026-11-15 落地到 app/transcode_service.py）

本方案 §10 的「HDR Vivid 探测」已从规划落地为代码：

- **`_probe_dynamic_metadata(path)`**：读前 N 帧 `frame=side_data_list`，命中
  `HDR Dynamic Metadata CUVA 005.1 2021 (Vivid)` / `DYNAMIC_HDR_VIVID` 判为 HDR Vivid，
  并采集 `Mastering display` / `Content light level` 静态元数据类型。
- **`probe_metadata`** 输出新增字段：`is_hdr_vivid`、`has_dynamic_metadata`、
  `dynamic_metadata_types`、`static_metadata_types`；命中 Vivid 时 `hdr_type` 标为 `"HDR Vivid"`。
- 判据遵循 §11.7「容器标签 → 帧级 side_data → 码流 SEI」三层，不看文件名/HLG 标签。

逐帧截图实现要点（对齐 §11.9 实测结论）：

- **主视频**：`preserve_hdr` 默认开启，libx265 + yuv420p10le + 源色彩标签 + `-fps_mode passthrough`（三条铁律）。
- **截图 HDR**：`count`（少量预览）每帧独立编码 AVIF+JXL；`fps/interval/complete`（批量）用 JXL 序列
  （libaom image2 序列仅第 1 帧可靠，批量改用 JXL）+ `-fps_mode passthrough`（VFR 对齐）。
- **截图 SDR**：JPG 序列 + `-fps_mode passthrough`。
- **边界口径**：静态图与重编码均不承载逐帧 CUVA 005.1 动态元数据；保留的是 10-bit / BT.2020 / HLG 基础层与静态元数据。
