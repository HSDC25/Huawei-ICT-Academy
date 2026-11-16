# 扩展能力计划书：图片合成 GIF / GIF 逐帧 / 视频裁剪 / 多模态高光分析

> 状态：**计划中（未实现）** —— 本文档是可行性调研 + 实施方案，供决策，不代表已上线。
> 调研日期：2026-11-16。所有 FFmpeg 能力均在本机 ffmpeg n9.0.2 实测验证。

---

## 0. 结论速览

| 需求 | 可行性 | 难度 | 本期建议 |
|---|---|---|---|
| 图片合成 GIF | ✅ 已实测通过 | 低 | 做 |
| GIF 逐帧截图 | ✅ 已实测通过 | 低 | 做 |
| 视频片段裁剪（指定起止时间） | ✅ 已实测通过 | 低 | 做 |
| 多模态大模型分析高光并裁剪 | ⚠️ 需换视觉模型 + 新建链路 | 高 | 拆成两期，先做"抽帧 + 文本模型打分" |

三个"简单"需求（GIF 合成、GIF 逐帧、视频裁剪）都是 FFmpeg 基础能力，本机实测全部通过，可低成本加入。
"多模态高光分析"是另一回事——当前 MaaS 模型是纯文本模型，不具备看图能力，需要单独设计。

---

## 1. 图片合成 GIF

### 1.1 需求
把用户上传的多张图片（PNG/JPG/WEBP）按顺序合成一个 GIF 动图，可设帧间隔、循环、尺寸。

### 1.2 技术方案
FFmpeg 两遍法（`palettegen` + `paletteuse`），保证颜色不失真：

```bash
# 第一遍：生成最优调色板
ffmpeg -framerate 2 -i img%d.png -filter_complex \
  "[0:v]split[a][b];[a]palettegen[p];[b][p]paletteuse" -loop 0 out.gif
```

- 输入：用户上传的图片素材（复用现有 `/api/uploads` 图片上传链路，`style=image` 那套白名单）。
- 参数：`fps`（帧率，默认 2）、`loop`（0 永久循环 / N 次）、`scale`（最大边长）。
- 实测：3 张图合成 4.9KB GIF，成功。

### 1.3 改动点
- `transcode_service.py`：新增 `build_gif(image_paths, out_path, fps, loop, scale)`。
- `fallback.py` / `planner.py`：新增工具 `media.gif`（或复用 `.transcode` 加 `output=gif`），解析"把这几张图做成 GIF"。
- `main.py`：新增 `/api/gif` 端点（或并入 `/api/transcode`）。
- 前端：多图选择 + 合成入口。
- 能力清单：GIF 转动图 `NEXT → READY`。

### 1.4 风险
- 图片尺寸不一致时需先统一 `scale + pad`，否则 GIF 画布跳动。
- 帧数过多会导致 GIF 体积暴涨，需设上限（建议 ≤ 60 帧）。

---

## 2. GIF 逐帧截图

### 2.1 需求
把 GIF 动图拆成逐帧图片（PNG/JPG），供进一步分析或截图集下载。

### 2.2 技术方案
```bash
ffmpeg -i in.gif -fps_mode passthrough frame_%03d.png
```
> 注意：必须用 `-fps_mode passthrough`，旧写法 `-vsync 0` 在本机 n9.0 实测拆出 0 帧（已踩坑）。

- 实测：3 帧 GIF 正确拆出 3 张 PNG。

### 2.3 改动点
- `transcode_service.py`：GIF 输入时复用 `_extract_thumbnails` 的图片序列分支，或新增 `extract_gif_frames()`。
- 可打包 ZIP 下载（复用现有 ZIP 逻辑）。
- 前端：GIF 上传 + 逐帧预览（复用现有 `<picture>`/截图预览 UI）。

### 2.4 风险
- GIF 调色板色深仅 256 色，拆出的帧画质有限，属正常现象，需向用户说明。

---

## 3. 视频片段裁剪

### 3.1 需求
按起止时间裁剪视频片段，两种模式：

| 模式 | 命令 | 特点 |
|---|---|---|
| 快速裁剪 | `-ss START -t DUR -c copy` | 秒级、不重编码、保持 HDR/Vivid 元数据；但起止点对齐到关键帧，可能不精确 |
| 精确裁剪 | `-ss START -t DUR -c:v libx264` | 帧级精确；需重编码，HDR 片源需走 preserve_hdr 分支保元数据 |

- 实测：stream copy 裁剪 182KB、重编码裁剪均成功。

### 3.2 改动点
- `transcode_service.py`：新增 `clip_video(src, out, start, duration, precise=False, color_meta=...)`。
  - HDR 片源精确裁剪时复用 `_build_transcode_args(preserve_hdr=True)`，避免丢 HDR。
- `fallback.py` / `planner.py`：解析"截取第 X 到第 Y 秒""剪出 00:10-00:25 片段"→ `media.clip` 工具 + `start`/`duration` 参数。
- `llm.py`：system prompt 补 `media.clip` 工具说明。
- 前端：起止时间输入（或自然语言）。

### 3.3 风险
- **stream copy 起点关键帧对齐**：用户说"从第 5 秒剪"可能实际从第 3 秒关键帧开始。需在 UI 说明，或默认精确模式（重编码）。
- 精确模式对 4K HDR 长片耗时明显（ARM 无 GPU），需进度反馈。

---

## 4. 多模态大模型分析高光片段并裁剪（分期）

### 4.1 现状约束（关键）
- 当前 MaaS 模型 `deepseek-v4.1-flash-1017` 是**纯文本模型**。
- `app/llm.py` 的请求体只有 `messages[{role, content(text)}]`，没有 `image_url` / vision 输入。
- 因此**当前链路无法直接"看图"分析高光**。

### 4.2 两条可行路线

**路线 A（本期可做，低成本）：抽帧 + 文本模型打分**
1. 均匀抽帧（复用 `_extract_thumbnails`，如每 5 秒 1 帧）。
2. 对每帧做客观指标分析（亮度/运动强度/场景切换），用 FFmpeg `signalstats`/`scdet` 提取分数——这部分不需要大模型。
3. 把分数序列作为文本喂给文本模型，让它选出"高光"时间窗。
4. 按选中的时间窗调用 §3 裁剪。
- 优点：不改模型、不加多模态依赖，纯 FFmpeg + 现有 MaaS。
- 缺点：是"基于指标的伪高光"，不是真正理解画面语义。

**路线 B（二期，需决策）：换视觉大模型**
1. MaaS 换支持图片输入的模型（如具备 vision 的多模态模型），需确认华为云 MaaS 当前可用模型清单与额度。
2. 抽帧 → base64 编码图片 → 构造 `messages[].content` 为多模态数组（`text` + `image_url`）发给模型。
3. 模型直接理解画面，返回高光时间戳 → 裁剪。
- 优点：真正的语义级高光识别。
- 缺点：需换模型/加额度、base64 图片增大请求体、成本与延迟上升、需新建多模态请求封装。

### 4.3 建议
- 本期落地 **§1 + §2 + §3**（三个简单能力），§4 先做**路线 A** 作为"智能裁剪"的 MVP，明确标注"基于画面指标，非语义理解"。
- 路线 B 待确认 MaaS 视觉模型可用性后单独立项。

---

## 5. 实施顺序与工作量估算

| 阶段 | 内容 | 估算 |
|---|---|---|
| P1 | 图片合成 GIF + GIF 逐帧 | 0.5 天 |
| P2 | 视频片段裁剪（快速 + 精确 + HDR 保元数据） | 0.5 天 |
| P3 | 意图解析三处对齐（fallback/planner/llm）+ 前端入口 | 0.5 天 |
| P4 | 高光分析路线 A（抽帧指标 + 文本模型选窗） | 1 天 |
| P5 | 单测 + 端到端实测 + 文档 | 0.5 天 |
| 二期 | 高光分析路线 B（多模态模型） | 待评估 |

---

## 6. 验收标准
- GIF 合成：多图输入 → 输出可播放 GIF，帧序正确、颜色无明显失真。
- GIF 逐帧：GIF → N 张图片，帧数与 GIF 实际帧数一致。
- 视频裁剪：指定时间窗 → 输出片段时长正确；HDR 片源裁剪后 CICP 保留（保留模式）。
- 高光分析（路线 A）：输出选中时间窗 + 依据分数，标注"基于指标非语义"。

---

## 7. 素材处理约定
- 所有测试素材（mp4 / gif / png / zip / avif / jxl）**不入库**，仅保留在本地 `/root/hdr_acceptance/` 等工作目录。
- 建议在 `.gitignore` 补充 `*.gif *.avif *.jxl *.mp4 *.mov *.png *.jpg *.jpeg *.webp`，防止误提交大文件（`static/demo.mp4` 为既有跟踪文件，需单独确认是否保留）。
