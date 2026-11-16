# 扩展能力计划书：图片合成 GIF / GIF 逐帧 / 视频裁剪 / 多模态高光分析

> 状态：**已实现并验收** —— GIF 合成/逐帧、视频裁剪（A 直述时间 / B LLM 高光）、独立图片缩放均已落地，
> 且已接入「一句话 → /api/plans → /api/transcode」核心链路（media.* 工具步骤）。验收见文末与 /root/hdr_acceptance/。
> 调研日期：2026-11-16。所有 FFmpeg 能力均在本机 ffmpeg n9.0.2 实测验证。

---

## 0. 结论速览

| 需求 | 可行性 | 难度 | 本期建议 |
|---|---|---|---|
| 图片合成 GIF | ✅ 已实测通过 | 低 | 做 |
| GIF 逐帧截图 | ✅ 已实测通过 | 低 | 做 |
| 视频片段裁剪（指定起止时间） | ✅ 已实测通过 | 低 | 做 |
| 多模态大模型分析高光并裁剪 | ✅ 已实测通过（现模型原生支持图片） | 中 | 本期做，无需换模型 |

三个"简单"需求（GIF 合成、GIF 逐帧、视频裁剪）都是 FFmpeg 基础能力，本机实测全部通过，可低成本加入。
"多模态高光分析"同样可行：当前 MaaS 模型 `deepseek-v4.1-flash-1017` **原生支持视觉理解**，
华为云 MaaS OpenAI 兼容接口的 `image_url` 字段正是 DeepSeek-V4.1-Flash 系列支持的能力，本机已用真实图片实测通过（见 §4.1）。

> **勘误**：本计划早期版本误判该模型为"纯文本"，错误已修正。事实是：`llm.py` 当前只构造文本消息
> （implementation 现状），但**模型本身支持图片**——两者不能混为一谈。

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

## 4. 多模态大模型分析高光片段并裁剪（本期可做）

### 4.1 模型能力实测（关键修正）
- `deepseek-v4.1-flash-1017` **原生支持视觉理解**：华为云官方说明该模型输入支持"图片 + 文本"，
  OpenAI 兼容接口 `messages.content[]` 的 `image_url` 类型**仅 DeepSeek-V4.1-Flash 系列支持**。
- 本机用真实 HDR 抽帧图（`probe_84s.jpg`）调用实测：HTTP 200，模型准确描述了演唱会现场画面，
  甚至识别出 "HUAWEI Mate30 Pro | XMAGE" 水印。多模态链路**当前环境已可用，无需换模型**。
- 调用格式（OpenAI 兼容）：
  ```json
  {"model": "deepseek-v4.1-flash-1017", "messages": [{"role": "user", "content": [
    {"type": "text", "text": "..."},
    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,..."}}
  ]}]}
  ```
- **实测踩坑**：该模型默认开启深度思考，`reasoning_content` 会占用输出额度。首次 `max_tokens=200`
  时 content 为空（309 个 reasoning_tokens 吃光），提到 1000 后正常返回。实现时须给足
  `max_tokens`（建议 ≥1000）或显式关闭思考模式。

### 4.2 实施方案（语义级高光识别）
1. 均匀抽帧：复用 `_extract_thumbnails`，每隔 N 秒抽 1 帧，文件名带时间戳（如 `t_0084s.png`）。
2. 图片 base64 编码，构造多模态消息：文本指令"这些是视频每隔 N 秒的抽帧，请指出最精彩/高光的 1-3 个时间段，按'开始秒-结束秒'列出并说明理由" + 每个 `image_url`。
3. 调用 `deepseek-v4.1-flash-1017`，解析返回的时间窗（需容错：模型可能给模糊答案，做正则 + 范围裁剪）。
4. 按时间窗调用 §3 裁剪（HDR 片源走 preserve_hdr 分支保元数据）。
5. 输出：裁剪片段 + 一段"为什么选这里"的模型说明，增强可解释性。

### 4.3 改动点
- `llm.py`：新增 `request_vision_highlights(frames, prompt, settings)` 封装多模态请求（content 数组 + base64 + 充足 max_tokens）。
- `transcode_service.py`：抽帧 → 裁剪编排；复用 `clip_video`。
- `fallback.py` / `planner.py`：新增 `media.highlight_clip` 工具 + `interval`/`top_k` 参数。
- 前端：高光裁剪入口 + 时间窗结果展示（可解释性）。

### 4.4 风险与边界
- **成本与延迟**：每张图按 token 计费（约 230 prompt_tokens/张），长视频抽帧多则请求体大、费用上升；需限制抽帧数（建议 ≤30 帧）。
- **时间定位精度**：模型给的是"大致高光"，时间戳可能不准，需做范围校验 + 回退（如取最近关键帧）。
- **抽帧丢细节**：每隔 N 秒抽帧会漏掉短暂高光（如几秒的精彩瞬间），N 需权衡。
- **并非视频理解**：模型看的是抽帧图片序列，不是视频时序本身；运动类高光（快速动作）识别弱于画面类。

## 5. 实施顺序与工作量估算

| 阶段 | 内容 | 估算 |
|---|---|---|
| P1 | 图片合成 GIF + GIF 逐帧 | 0.5 天 |
| P2 | 视频片段裁剪（快速 + 精确 + HDR 保元数据） | 0.5 天 |
| P3 | 意图解析三处对齐（fallback/planner/llm）+ 前端入口 | 0.5 天 |
| P4 | 高光分析（抽帧 + 多模态视觉模型选窗 + 裁剪） | 1 天 |
| P5 | 单测 + 端到端实测 + 文档 | 0.5 天 |

---

## 6. 验收标准
- GIF 合成：多图输入 → 输出可播放 GIF，帧序正确、颜色无明显失真。
- GIF 逐帧：GIF → N 张图片，帧数与 GIF 实际帧数一致。
- 视频裁剪：指定时间窗 → 输出片段时长正确；HDR 片源裁剪后 CICP 保留（保留模式）。
- 高光分析：输出选中时间窗 + 裁剪片段 + 模型说明；时间戳落在视频时长内，抽帧数不超上限。

---

## 7. 素材处理约定
- 所有测试素材（mp4 / gif / png / zip / avif / jxl）**不入库**，仅保留在本地 `/root/hdr_acceptance/` 等工作目录。
- 建议在 `.gitignore` 补充 `*.gif *.avif *.jxl *.mp4 *.mov *.png *.jpg *.jpeg *.webp`，防止误提交大文件（`static/demo.mp4` 为既有跟踪文件，需单独确认是否保留）。
