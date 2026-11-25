# 技术报告：靠谱的不靠谱工坊 — 服务端视频转码系统

> 生成日期：2026-11-14　|　更新：2026-11-15  
> 版本：v0.3.0  
> 架构：FastAPI + Caddy + FFmpeg + 华为云 OBS（双桶）+ 华为云 MaaS + DevBridge Tunnel

---

## 1. 项目概述

### 1.1 背景

本项目原为"靠谱的不靠谱的不靠谱工坊"，是一个基于华为云 MaaS（大模型即服务）的智能视频工坊 Demo。原始架构在浏览器端使用 ffmpeg.wasm 进行视频转码（本地模式），受限于浏览器性能和内存限制，无法处理大文件和 HDR 内容。

项目已迁移至华为云 AI 开发者空间沙箱环境，并改造为**服务端 FFmpeg + OBS 云存储**架构。

### 1.2 改造对比

| 改造前（浏览器模式） | 改造后（服务端模式） |
|---|---|
| ffmpeg.wasm 在浏览器转码 | FFmpeg n9.0.2 在服务端转码 |
| 文件不离开浏览器 | 文件上传到 OBS → 服务端处理 → 回传 OBS |
| 无法处理大文件（浏览器内存限制） | 流式上传（默认上限 2GB / 2048MB，`MAX_UPLOAD_MB` 可调） |
| 无 HDR 支持 | 自动检测 HDR 并做 tone mapping |
| 无水印/截图能力 | 服务端加水印 + 截取封面帧 |

### 1.3 基本信息

- **应用名**：靠谱的不靠谱工坊
- **团队名**：不靠谱队
- **LLM 模型**：华为云 MaaS `deepseek-v4.1-flash-1017`（独立 key `MAAS_BUKAOPU_KEY`；未配置时回退演示用 LongCat-2.5）
- **公网地址**：DevBridge 隧道（见 `.env` 的 `PUBLIC_BASE_URL`，随会话变化）
- **项目目录**：当前沙箱 `/root/job-envs/sandboxes/codearts-1792833111/bukaopu`（部署路径以实际环境为准）
- **磁盘占用**：约 64 MB（另含 runtime 运行时）

---

## 2. 系统架构

### 2.1 架构图

```
用户浏览器
    │
    ▼ HTTPS
DevBridge Tunnel (mb3ssz7t)
    │
    ▼ HTTP :8080
Caddy (反向代理 + 静态文件)
    │
    ├─ /static/* → 文件服务器（JS/CSS/HTML）
    ├─ /api/*    → 反向代理 → FastAPI :8000
    └─ /         → SPA 回退 → index.html
                    │
                    ▼
              FastAPI (uvicorn)
                    │
            ┌───────┼───────┐
            ▼       ▼       ▼
        obsutil  FFmpeg  MaaS/LLM
            │       │       │
            ▼       ▼       ▼
         华为云   本地转码  MaaS
          OBS    /tmp/    规划
       (cn-south-1)
```

### 2.2 请求流转

**上传流程：**

1. 浏览器 `POST /api/uploads`（multipart/form-data，带 X-Access-Token 头）
2. Caddy 反向代理到 FastAPI
3. FastAPI 保存文件到本地临时目录
4. ffprobe 提取元数据（分辨率/时长/编解码/HDR 检测）
5. obsutil cp 上传到**上传桶**（`obs://video-transcode-upload/input/{id}/{file}`）；流式写入、上传后清理本地
6. 删除本地临时文件
7. 返回 upload_id + 元数据

**转码流程：**

1. 浏览器 `POST /api/transcode`（带 upload_id 和 plan）
2. FastAPI 从 OBS 下载源文件到 `/tmp/`
3. ffprobe 检测 HDR
4. FFmpeg 转码：
   - HDR 源 → `zscale→tonemap→zscale→libx264`（tone mapping）
   - SDR 源 → `libx264`（标准 bt709）
5. FFmpeg 加水印（overlay 滤镜）
6. FFmpeg 截取 3 张封面帧（5s/10s/15s）
7. obsutil cp 上传结果到**成品桶**（`obs://video-transcode-done/output/{id}/...`），仅转码成功后写入
8. obsutil sign 生成**短时**下载 URL（默认 3600s = 1 小时），并登记“过期即删”源文件与产物
9. 返回结果 + 下载链接

**规划流程：**

1. 浏览器 `POST /api/plans`（带 upload_id 和 prompt）
2. FastAPI 调用华为云 MaaS `deepseek-v4.1-flash-1017`（独立 key；未配置回退 LongCat-2.5，OpenAI 兼容接口）
3. LLM 根据视频元数据 + 用户需求生成转码计划
4. 返回 JSON 计划（目标大小/分辨率/水印/截图等）


---

## 3. 技术栈

### 3.1 运行环境

| 组件 | 版本 | 说明 |
|------|------|------|
| OS | Linux 5.10.0 (aarch64) | 华为云 AI 开发者空间沙箱 |
| Python | 3.14.10 | 通过 uv 管理 |
| Node.js | v22.23.3 | 前端构建/验证 |
| FFmpeg | n9.0.2-57 (GPL static) | 支持 zscale + tonemap（HDR 转码） |
| Caddy | v2.11.4 | 反向代理 + 静态文件 + 安全头 |
| obsutil | v5.8.9 | 华为云 OBS CLI 工具 |
| uv | 最新 | Python 包管理器 |

### 3.2 后端依赖

| 包 | 版本范围 | 用途 |
|------|------|------|
| fastapi | >=0.116,<1.0 | Web 框架 |
| uvicorn[standard] | >=0.35,<1.0 | ASGI 服务器 |
| httpx | >=0.28,<1.0 | HTTP 客户端（调用 LLM） |
| python-multipart | >=0.0.20,<1.0 | 文件上传解析 |

### 3.3 华为云服务

| 服务 | 用途 | 区域 |
|------|------|------|
| OBS（对象存储） | 双桶：上传桶(原始 input) + 成品桶(转码产物 output) | cn-south-1 |
| MaaS（DeepSeek-v4.1-flash-1017） | LLM 规划转码参数（独立 key，未配置回退 LongCat） | cn-southwest-2 / 全局端点 |
| DevBridge | 公网 HTTPS 隧道 | — |
| AI 开发者空间 | 沙箱运行环境 | — |

### 3.4 前端模块

```
static/
├── index.html          # 主页面
├── app.js              # 入口（import main.js）
├── styles.css          # 样式
├── legal.css           # 法律页面样式
├── theme.js            # 主题切换
├── demo.mp4            # 示例视频
├── favicon.svg         # 网站图标
├── privacy.html        # 隐私政策
├── terms.html          # 服务条款
├── debug.html          # 调试页面
└── js/
    ├── core.js         # 全局状态、DOM 引用、工具函数
    ├── api.js          # fetch 封装（含 401 重试）
    ├── main.js         # 主逻辑（init、事件绑定、上传、转码）
    ├── render.js       # UI 渲染
    ├── media.js        # 媒体信息处理
    ├── player.js       # 视频播放器
    ├── transcode.js    # 转码进度展示
    └── hdr.js          # HDR 信息展示
```

所有 JS 模块通过 ES Module `import` 链加载，带缓存破坏参数 `?v=20261114b`。

---

## 4. 核心模块详解

### 4.1 后端文件结构

```
app/
├── main.py              # FastAPI 应用 + 所有 HTTP 端点
├── config.py            # 配置管理（dataclass + 环境变量）
├── models.py            # Pydantic 数据模型
├── obs.py               # OBS 操作封装（obsutil CLI）
├── transcode_service.py # FFmpeg 转码服务（HDR 检测 + tone mapping）
├── llm.py               # LLM 规划器（调用 LongCat）
├── planner.py           # 规划逻辑
├── executor.py          # 执行器
├── fallback.py          # 降级规划（LLM 不可用时）
├── security.py          # 访问令牌 + 限流 + 签名
├── store.py             # 上传记录存储 + ffprobe
└── mpc.py               # 服务端 FFmpeg 模式（simulation）
```

### 4.2 API 端点

| 方法 | 路径 | 说明 | 认证 |
|------|------|------|------|
| GET | `/api/health` | 健康检查 | 无 |
| POST | `/api/session` | 创建会话 | 无 |
| POST | `/api/uploads` | 上传视频 | Access Token |
| GET | `/api/uploads/{id}/content` | 获取上传内容 | Access Token |
| GET | `/api/media/sample` | 获取示例视频 | 无 |
| POST | `/api/plans` | 生成转码计划 | Access Token |
| GET | `/api/plans/{id}/plan` | 获取计划详情 | 无 |
| POST | `/api/transcode` | 执行转码 | Access Token |
| GET | `/api/results/{id}/download` | 下载转码结果 | 签名 URL |
| POST | `/api/jobs` | 提交任务 | Access Token |
| GET | `/api/jobs/{id}` | 查询任务状态 | 无 |

### 4.3 OBS 操作（obs.py）

通过 `obsutil` CLI 工具操作 OBS，封装为 Python 函数：

| 函数 | obsutil 命令 | 说明 |
|------|------|------|
| `upload_to_obs()` | `obsutil cp /local obs://bucket/key -f -r` | 上传文件到 OBS |
| `download_from_obs()` | `obsutil cp obs://bucket/key /local/ -f -r` | 从 OBS 下载 |
| `sign_url()` | `obsutil sign obs://bucket/key -e {seconds}` | 生成短时下载 URL（按桶传参） |
| `sign_url_autodelete()` | `obsutil sign` + 调度删除 | 生成短时 URL，过期后自动删除对象 |
| `delete_from_obs()` | `obsutil rm obs://bucket/key -f` | 删除 OBS 对象 |
| `list_objects()` | `obsutil ls obs://bucket/{prefix}` | 列出对象 |

OBS 桶结构：

```
obs://video-transcode-upload/          # 上传桶（原始、不可信）
└── input/{upload_id}/{filename}       # 用户上传的源视频

obs://video-transcode-done/            # 成品桶（仅转码成功后写入）
├── output/{upload_id}/{filename}      # 转码后的视频
└── output/frames/{upload_id}/...      # 封面截图 + 打包 ZIP

obs://video-transcode/                 # 旧桶保留：历史数据 + backup/
```


### 4.4 水印引擎（`transcode_service.py`）

四类水印统一由 plan 的 `.watermark` 步骤驱动，`style` 字段区分类型，`position` 复用六方位枚举
（`BottomRight/TopRight/BottomLeft/TopLeft/Center/Scroll`）：

| style | FFmpeg 实现 | 素材来源 |
|---|---|---|
| `text` | `_create_watermark_png()` 生成透明底中文 TTF 水印 PNG → `overlay`；滚动走 `drawtext` 动态 x | 无 |
| `image` | 从 OBS 下载用户上传的图片素材 → `format=rgba` + 按比例缩放 → `overlay` 固定位置/动态 x 滚动 | 用户上传 PNG/JPG/WEBP |
| `tiled` | `_create_pattern_tile()` 用 `geq` 生成 45° 斜纹 tile，`loop=-1` + `overlay=0:0` 平铺全屏 | 无 |
| `invisible` | **不走 FFmpeg**：`app/invisible_wm.py` 调 `blind-watermark` 在 DWT-DCT 域嵌盲水印（仅 8-bit 图片；视频跳过并告警） | 无 |

`geq` 生成 tile 时**必须写全 r/g/b 四通道表达式**，否则 ffmpeg 报
`A luminance or RGB expression is mandatory`（实测）。斜纹相位用 `X+Y`（45°）/ `X-Y`（135°）近似。
图片素材上传走既有分块链路，图片 MIME/扩展名白名单在 `config.py:allowed_upload_mime`，
图片上限 32 MB（`IMAGE_MAX_MB`）；上传后在需求里注入 `图片水印素材 upload_id=... filename=...`，
由 fallback/LLM 解析出 `image_upload_id`。

**隐形水印的技术边界**：2026-11-22 起图片侧换成 **DWT-DCT 盲水印**（`app/invisible_wm.py`，
依赖 `blind-watermark` 0.4.4）。载荷定长 12 字节（≤10 字节文案 + CRC8），量化 LL 子带块 DCT
中频系数，改动摊成细微噪点，且**可以按口令原样提取**。
**两档可选的隐形水印（2026-11-24）**：库的 `embed()` 对 Y/U/V 三通道都做嵌入，色度分辨率低，
纯色背景上会留下肉眼可见的彩色斑块（用户反馈"隐形水印把背景弄花了"）；但只嵌亮度又会把
投票数砍到 1/3、抗重压缩能力掉一档。用户要的是"两个选择"，所以两档都保留、由 `style` 区分：

| 档位 | style | 嵌法 | 最大像素差 | PSNR | 抗 JPEG q:v8 下限 |
|---|---|---|---|---|---|
| 护画质（默认） | `invisible` | 只留嵌入后的 Y，色度换回原图（`_keep_luma`：亮度差等量加到三通道） | 7 | 45.9 dB | 1600×900 |
| 抗压缩 | `invisible_robust` | 三通道全嵌（库原样） | 16 | 39.4 dB | 640×360 |

`_keep_luma` 不能走 "BGR→YUV→换 UV→YUV→BGR"：cv2 的 8-bit 色度带 128 偏移量，饱和色来回转换
会被裁掉几十个灰阶（实测 testsrc2 上 PSNR 从 39.6 掉到 26.9 dB）。改成"亮度差等量加到三通道"后
通道间差值（色度）完全不变。提取侧两种投票都算（`_extract_bits`：`luma` 与 `all3`），
CRC 谁先过用谁 —— 用户不必记得自己选的是哪档，老三通道产物也照样读得回来。
**视频不做隐形水印**：逐帧 DWT 在无 GPU 的 8 核机器上太慢，H.264 量化也会削弱系数，
链路遇到 `style=invisible` 明确跳过并在结果里告警，不退回"看得见的斜纹"。
边界口径：**不提「防篡改 / 可追溯 / 抗裁剪」**——强裁剪、极端压缩后仍会丢失。

**多变体水印与打包（2026-11-23 定稿口径）**：一份计划里 `.watermark` 步骤允许出现多次（上限
`MAX_WATERMARKS = 7`，四角 4 + 斜纹 1 + 隐形两档 2）。**多份水印 = 多个变体文件，不是多层叠加**：每张图都从源图重新开始，
只叠一种水印，产出 `{stem}_{变体标签}.{ext}`（`_左上` / `_右上` / `_左下` / `_右下` /
`_全屏斜纹` / `_隐形-不伤画质` / `_隐形-抗压缩`），第一张作为主产物，其余登记为 `kind=watermark` 产物，全部进 `zip`。
旧实现把 6 层叠在同一张图上，实测只有四角文字可见：斜纹的线距固定 24 px，到 4096²
被稀释成一层淡灰（缩略图完全看不出），隐形水印本身就是不可见的——所以"多层叠加"在
视觉上等于"只有一层"。斜纹几何现在以 1080p 为基准等比缩放（`_tiled_geometry`：
4096² 上 24→91 px、线宽 3→11 px）；并且**斜纹层必须带字**（2026-11-24）：旧实现只画线，
用户第一反应是"全屏斜纹还真的是全屏斜纹啊，字都没有？"，现在用
`drawtext → rotate → loop → tile → crop` 把文案按角度旋转后平铺（`_create_tiled_text_layer`），
线条压到 80/255 当底纹，透明度默认 0.22。
注意 `rotate` 的 `ow=rotw(iw)` 是错的写法——`rotw()` 的参数是角度，写成 `rotw(iw)` 会得到
275×455 的怪图并让后续 crop 报 "Invalid too big or non positive size"。

解析侧的三个约束：watermark 的去重键是「工具 + 位置 + 样式」而不是工具名；prompt 只点名一种样式时
才校正 `style`，点名多种时按兜底规格重建整串水印（否则四角文字会被统一改成隐形）；
`pipeline` 的 middle 截断上限放宽到 `4 + MAX_WATERMARKS`，避免第 5、6 份和 `bundle` 被切掉。
`.bundle` 步骤在报告落盘后把全部变体图与报告压成一个 zip（`include ∈ {output, report}`），
登记为 `kind=bundle` 的产物，界面按钮「下载全部产物 ZIP」。
**视频源**仍只叠第 1 层：多变体要跑 N 次整片编码，在无 GPU 的 8 核机上不现实，链路会如实告警。

### 4.5 HDR 原样保留 / HDR Vivid 探测 / 截图（transcode_service.py）

这是本系统的核心技术亮点：**默认原样保留 HDR**（而非粗暴降 8-bit SDR），仅当用户明确要「SDR / 发微信 / 兼容普通设备」时才 tone map。

**HDR 检测（`probe_metadata` / `_detect_hdr`）：**

通过 `ffprobe` 读取视频流色彩信息，并按**帧级 side_data** 判定 HDR Vivid：

```python
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}  # PQ(HDR10) / HLG
HDR_PRIMARIES = {"bt2020", "bt2020nc"}
```

- `color_transfer = smpte2084` → **HDR10**（PQ）
- `color_transfer = arib-std-b67` → **HLG**
- `color_transfer = bt709/bt601` → **SDR**
- **HDR Vivid（菁彩 HDR / CUVA 005.1）**：基础层是 HLG/PQ，必须靠帧级 side_data 判定——
  `_probe_dynamic_metadata()` 读前 N 帧 `frame=side_data_list`，命中
  `HDR Dynamic Metadata CUVA 005.1 2021 (Vivid)` / `DYNAMIC_HDR_VIVID` 即判为 **HDR Vivid**；
  同时采集 `Mastering display metadata`、`Content light level metadata` 静态元数据类型。
  判据是「容器标签 → 帧级 side_data → 码流 SEI」三层，**不能只看 HLG 标签或文件名**。

> 实测边界（关键，答辩口径）：静态图（AVIF/JXL/JPEG）没有承载**逐帧动态元数据**的标准字段；
> 加水印/压缩这类**重编码同样会丢逐帧 CUVA 动态元数据**（x265 无 CUVA SEI 写入路径，`-c copy` 不重编码才保）。
> 我们保的是 **HDR 基础层 + 静态元数据**，不保逐帧动态层。

**主视频链路——「三条铁律」（preserve_hdr，默认）：**

```python
# 不做 tone mapping / zscale / scale / format；不降位深；不改色彩标签
["-c:v", "libx265", "-pix_fmt", "yuv420p10le",
 "-x265-params", f"colorprim={prim}:transfer={trc}:colormatrix={matrix}:range=limited",
 "-color_primaries", prim, "-color_trc", trc, "-colorspace", matrix,
 "-tag:v", "hvc1", "-fps_mode", "passthrough"]
```

1. 不做任何 tone mapping / zscale / scale / format 滤镜（主链路 `-vf` 只放水印）
2. 不降位深：libx265 + 显式 `yuv420p10le`（禁用默认 8-bit 的 libx264）
3. 不改色彩标签：`color_primaries/-trc/-colorspace` 从 ffprobe **原样复制**
   `-fps_mode passthrough` 对齐 VFR，避免默认 CFR 补帧/丢帧。
   转码后再 ffprobe 断言 pix_fmt 与三个 color 字段 == 源，不等则 job=failed（不静默产出 SDR）。

**SDR 路径（preserve_hdr=false，仅在明确要求时）：** 正确 tone map 链
`zscale=tin=arib-std-b67:pin=bt2020:min=bt2020nc:t=linear:npl=600 → format=gbrpf32le → tonemap=hable:desat=0 → zscale=p=bt709:t=bt709:m=bt709` → libx264。`tonemap` 只接受单精度浮点，必须先 `format=gbrpf32le`。

**逐帧截图（`_extract_thumbnails`，与主链路互斥）：**

- **HDR 源**：直出 10-bit HDR 静态图，CICP 原样保留 BT.2020 + HLG（9/18/9），不做 tone map。
  - `count`（少量预览）→ 每帧独立编码 **AVIF（libaom-av1）+ JXL（libjxl）**；前端 `<picture>` 自动选 JXL→AVIF 回退。
  - `fps/interval/complete`（批量逐帧）→ **JXL 16-bit 序列**（libaom 的 image2 序列仅第 1 帧可靠，故批量用 JXL）+ `-fps_mode passthrough`。
- **SDR 源**：JPG 序列 + `-fps_mode passthrough`。
- ZIP 打包全部帧；逐帧动态元数据（CUVA 005.1）不随静态图保留（格式边界）。

### 4.6 LLM 规划器（llm.py）

调用华为云 MaaS 的 `deepseek-v4.1-flash-1017` 模型（OpenAI 兼容接口；独立 key `MAAS_BUKAOPU_KEY`，未配置回退 LongCat-2.5）：

- **输入**：视频分辨率、时长、大小、编解码 + 用户自然语言需求
- **输出**：JSON 计划（目标大小、分辨率、水印文字、截图时间点等）
- **超时**：35 秒
- **重试**：最多 3 次
- **降级**：LLM 不可用时走 `fallback.py` 生成默认计划

### 4.7 安全机制（security.py）

| 机制 | 说明 |
|------|------|
| 访问令牌 | `X-Access-Token` 请求头验证（上传/转码/计划需要） |
| 限流 | 滑动窗口，按 IP 分桶；`assets`（上传/媒体/图片）180/min、`plans` 12/min、`jobs` 6/min、`downloads`（`/api/files/{token}`）30/min。分块 `PUT .../chunks/*` 不限流；`/api/session` 走票据校验、不参与限流 |
| 并发闸 | 同步媒体端点 `MEDIA_CONCURRENCY`（默认 2）；异步转码 `TRANSCODE_CONCURRENCY`（默认 2），名额满直接 429 + `Retry-After` 并回滚任务登记，不排队 |
| 结果下载 | OBS **短时预签名** URL（默认 3600s = 1 小时），过期后源文件与产物**自动删除** |
| 计划下载 | HMAC 签名链接（`DOWNLOAD_TTL_SECONDS`）；未配 `DOWNLOAD_SECRET` 时按 `ALLOW_INSECURE_DOWNLOADS` 决定放行或 503 |
| 上传安全 | 文件名净化（防路径遍历）、流式写入（防内存 DoS）、上限 2GB（MAX_UPLOAD_MB=2048） |
| CSP 头 | Caddy 设置 Content-Security-Policy，限制资源来源 |

---

## 5. 配置

### 5.1 环境变量（.env）

```bash
# 应用
APP_TEAM_NAME=不靠谱队

# 华为云 MaaS（独立 key，优先）
MAAS_BUKAOPU_KEY=<redacted>
MAAS_BUKAOPU_BASE_URL=https://api.modelarts-maas.com/openai/v1
MAAS_BUKAOPU_MODEL=deepseek-v4.1-flash-1017
# 回退（未配置上面的 key 时使用）
LLM_API_KEY=<redacted>
LLM_BASE_URL=https://api.longcat.chat/openai/v1
LLM_MODEL=LongCat-2.5
LLM_TIMEOUT_SECONDS=35
LLM_MAX_RETRIES=3

# 上传限制
MAX_UPLOAD_MB=2048
SIGNED_URL_TTL_SECONDS=3600
AUTO_DELETE_AFTER_EXPIRY=1

# 访问控制
ACCESS_TOKEN=<redacted>
TRUST_PROXY_HEADERS=1
RATE_LIMIT_PLANS_PER_MINUTE=12
RATE_LIMIT_JOBS_PER_MINUTE=6
RATE_LIMIT_DOWNLOADS_PER_MINUTE=30
MEDIA_CONCURRENCY=2
TRANSCODE_CONCURRENCY=2

# OBS（华为云对象存储）
OBS_BUCKET=video-transcode          # 旧桶(备份)
OBS_BUCKET_UPLOAD=video-transcode-upload
OBS_BUCKET_DONE=video-transcode-done
OBS_REGION=cn-south-1
OBS_ENDPOINT=obs.cn-south-1.myhuaweicloud.com
OBS_AK=<redacted>          # STS 临时 AK
OBS_SK=<redacted>          # STS 临时 SK
OBS_TOKEN=<redacted>       # STS Security Token

# FFmpeg
FFMPEG_PATH=/usr/local/bin/ffmpeg
FFPROBE_PATH=/usr/local/bin/ffprobe
```

### 5.2 Caddyfile

```caddyfile
:8080 {
    log {
        output stdout
        level DEBUG
    }

    route {
        # API 反向代理
        handle /api/* {
            reverse_proxy 127.0.0.1:8000 {
                header_up X-Real-IP {http.request.remote.host}
                transport http {
                    dial_timeout 10s
                    read_timeout 300s     # 5 分钟（大文件上传）
                    write_timeout 300s
                }
            }
        }

        # 静态资源（JS/HTML 不缓存）
        handle_path /static/* {
            root * /root/job-envs/sandboxes/codearts-1792833111/bukaopu/static  # 部署以实际为准
            @noCache path *.js *.html
            header @noCache Cache-Control "no-cache, must-revalidate"
            file_server { hide .* }
        }

        # SPA 回退
        handle {
            root * /root/job-envs/sandboxes/codearts-1792833111/bukaopu/static  # 部署以实际为准
            header Cache-Control "no-cache, must-revalidate"
            try_files {path} /index.html
            file_server { hide .* }
        }
    }

    header {
        -Server
        X-Content-Type-Options "nosniff"
        Referrer-Policy "same-origin"
    }
}
```

关键配置点：
- **no-cache**：所有 HTML 和 JS 文件都不缓存，避免浏览器使用旧版本
- **read_timeout 300s**：支持大文件上传（100MB 实测 22s；上限 2GB）
- 安全头：`X-Content-Type-Options: nosniff`、`Referrer-Policy: same-origin`

### 5.3 obsutil 配置（~/.obsutilconfig）

```ini
endpoint=obs.cn-south-1.myhuaweicloud.com
ak=<redacted>                    # STS 临时 AK
sk=<redacted>                    # STS 临时 SK
token=<redacted>                 # STS Security Token
maxRetryCount=3
maxConnections=1000
defaultBigfileThreshold=52428800 # 50MB 以上分片上传
```


---

## 6. 运行时状态

### 6.1 进程

| 进程 | PID | 端口 | 说明 |
|------|-----|------|------|
| uvicorn (FastAPI) | 888 | 127.0.0.1:8000 | 后端 API |
| caddy | 10513 | 0.0.0.0:8080 | 反向代理 + 静态文件 |
| devbridge host | 15411 | — | Tunnel 主机进程 |
| devbridge-server | 334 | 127.0.0.1:13000 | Tunnel 管理 API |
| tunnel-keepalive.sh | 15843 | — | 看门狗（每 5 分钟检查） |

### 6.2 启动命令

```bash
# 后端
cd /opt/yanlian
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000

# Caddy
cd /opt/yanlian
caddy run --config Caddyfile --adapter caddyfile

# DevBridge Tunnel
devbridge host mb3ssz7t -p 8080

# Keepalive 看门狗
/tmp/tunnel-keepalive.sh
```

### 6.3 Keepalive 看门狗

防止 DevBridge tunnel host 进程意外退出导致 502。每 5 分钟检查一次，如果 host 进程不存在则通过 DevBridge Web API 自动重启。

```bash
#!/bin/bash
while true; do
  if ! pgrep -f "devbridge host mb3ssz7t" > /dev/null; then
    curl -s -X POST http://127.0.0.1:13000/api/host \
      -H "Content-Type: application/json" \
      -d '{"tunnelId":"mb3ssz7t","port":8080}'
  fi
  curl -s --max-time 5 \
    "https://mb3ssz7t-8080.devbridge-s2.hwtunnel.com/api/health"
  sleep 300
done
```

---

## 7. 数据流详解

### 7.1 完整转码流程

```
步骤 1: 用户选择视频文件
         ↓
步骤 2: POST /api/uploads (file + X-Access-Token)
         → 保存到 /opt/yanlian/data/uploads/{id}/
         → ffprobe 提取元数据
         → obsutil cp 上传到**上传桶**（流式写入）
         → 删除本地临时文件
         → 返回 {upload_id, filename, size, duration, width, height, codec}
         ↓
步骤 3: POST /api/plans (upload_id + prompt)
         → 调用华为云 MaaS DeepSeek（或回退 LongCat）
         → 返回转码计划 {target_mb, width, watermark, thumbnails...}
         ↓
步骤 4: POST /api/transcode (upload_id + plan)
         → obsutil cp 从 OBS 下载源文件到 /tmp/transcode_{id}/source/
         → ffprobe 检测 HDR
         → ffmpeg 转码:
             ├─ HDR: -vf zscale→tonemap→zscale → libx264 bt709
             └─ SDR: libx264 bt709
         → ffmpeg 加水印 (overlay)
         → ffmpeg 截帧 (3 张, HDR 加 tone mapping)
         → obsutil cp 上传结果到**成品桶** output/{id}/（仅转码成功后）
         → obsutil sign 生成短时(3600s)下载 URL，过期即删源+产物
         → 返回 {result_id, download_url, screenshots, size, duration}
         ↓
步骤 5: 用户点击下载链接
         → GET /api/results/{id}/download?sig=...
         → 验证签名
         → 重定向到 OBS 临时 URL
```

### 7.2 OBS 凭证

使用 STS（Security Token Service）临时凭证访问 OBS：
- AK + SK + SecurityToken 三元组
- 从运行环境注入的本地凭据文件读取（默认 `/tmp/hw_creds.sh`，读取前校验属主与权限）
- 写入应用私有的 `.obsutilconfig`（目录 0700 / 文件 0600），凭据不进 obsutil 命令行参数
- 任一 obsutil 命令（上传/下载/签名/列举/删除）识别到 403 / ExpiredToken 后，
  强制重读本地凭据并重试一次；并发刷新由写锁串行化，配置原子替换

---

## 8. 遇到的问题与解决方案

### 8.1 浏览器缓存导致"点不动"

**现象**：页面加载后无法点击"选择视频"按钮。

**根因链**：
1. `render.js` 拼写错误：`dom.agentStatus.add(tone)` → 应为 `classList.add`
2. `init()` 初始化顺序错误：bindEvents 在 DOM 就绪前调用
3. JS 文件被浏览器缓存，加载的是旧版本
4. **最终根因**：`index.html` 本身被缓存，引用的是更旧的 `app.js?v=20261104e`

**解决**：
- 修复 `render.js` 拼写错误
- 修复 `player.js` 第 89 行语法错误（多余中文引号）
- Caddyfile 的 no-cache 头扩展到**所有文件**（不只是 .js）
- 所有 JS 添加缓存破坏参数 `?v=20261114b`

### 8.2 上传 502（OBS 配置错误）

**现象**：上传文件时后端返回 502。

**根因**：
- obsutil 配置指向 `cn-north-4`，但 OBS 桶 `video-transcode` 在 `cn-south-1`
- AK/SK 是旧的无效凭证

**解决**：
- 通过 `huaweicloud-devkit` MCP 工具的 `huaweicloud_setup_obs_config` 从全局凭证库同步
- 正确的 endpoint：`obs.cn-south-1.myhuaweicloud.com`
- 使用 STS 临时令牌（AK + SK + SecurityToken）

### 8.3 口令输入时机

**现象**：用户选文件后才报"需要口令"，体验差。

**根因**：`/api/health` 不需要口令（返回 200），所以 `init()` 的 health check 不会触发 401 重试。用户直到上传时才被提示。

**解决**：在 `init()` 中 health check 之后主动检查 `sessionStorage` 有没有口令，没有就立即弹窗提示。

### 8.4 HDR 视频亮度丢失

**现象**：HDR 视频转码后画面变暗，高光区域细节丢失。

**根因**：FFmpeg 管线硬编码 `-color_primaries bt709 -color_trc bt709`，HDR 视频（PQ/HLG）的高光信息被直接截断。

**解决**：
- 新增 `_detect_hdr()` 函数，通过 ffprobe 检测 `color_transfer` 和 `color_primaries`
- HDR 源：加 `zscale→tonemap(hable)→zscale` 滤镜链做正确的 tone mapping
- SDR 源：保持原有 bt709 逻辑不变
- 截帧也根据 HDR 检测结果决定是否加 tone mapping

### 8.5 DevBridge Tunnel 断开导致 502

**现象**：所有请求返回 502，后端日志无对应记录。

**根因**：调试时 `pkill` 杀掉了 tunnel host 进程，DevBridge API key 过期无法自动重启。Tunnel 死后所有请求返回 502 Bad Gateway。

**解决**：
- 通过 DevBridge Web API（`POST http://127.0.0.1:13000/api/host`）重新启动 host 进程
- 设置 keepalive 看门狗脚本，每 5 分钟检查并自动重启

---

## 9. 测试验证

### 9.1 端到端测试

| 步骤 | 结果 | 详情 |
|------|------|------|
| 上传 | ✅ | 1.5MB demo.mp4 → OBS，返回 upload_id |
| 规划 | ✅ | LongCat-2.5 生成 5 步 pipeline 计划 |
| 转码 | ✅ | 4.5s，输出 1.3MB，压缩率 13.3% |
| 截图 | ✅ | 3 张封面帧上传到 OBS |
| 下载 | ✅ | 20s 临时 URL，1.38MB 有效 MP4 |
| SDR 检测 | ✅ | 正确识别为 SDR，跳过 tone mapping |

### 9.2 大文件测试

| 文件大小 | 上传时间 | 结果 |
|----------|----------|------|
| 1.5 MB | 0.6s | ✅ 200 |
| 10 MB | 2.4s | ✅ 200 |
| 50 MB | 11.8s | ✅ 200 |
| 100 MB | 22.1s | ✅ 200 |

### 9.3 特殊文件名测试

| 文件名类型 | 结果 |
|------------|------|
| 中文名（测试视频.mp4） | ✅ |
| 带空格（my video file.mp4） | ✅ |
| 带括号（video(4K).mp4） | ✅ |

---

## 10. 待办与展望

### 10.1 已知限制

- STS token 有有效期；本地注入文件若长期不更新，自愈重试也无法恢复，需平台侧重新下发凭据
- DevBridge API key 可能过期，需要定期检查
- 上传限制默认 2GB（2048MB，`MAX_UPLOAD_MB` 可调）
- 本 Demo **未接入内容审核**（如实声明）
- `tests/` 中部分用例针对旧版，需重写
- 部署脚本 `start_all.sh`/`Caddyfile` 中 `/opt|/workspace/yanlian` 路径需按实际环境修正
- 转码在单机 `/tmp/` 目录进行，无分布式扩展能力

### 10.2 未来改进方向

- [x] 前后端上传上限已统一为 2GB（`MAX_UPLOAD_MB=2048`，前端 2GB 校验）
- [ ] HDR 视频实际端到端测试（需真实 HDR 片源）
- [x] STS 凭据自愈：403/ExpiredToken 时重读本地注入凭据并重试一次（并发安全）
- [ ] 转码进度实时推送（WebSocket 或 SSE）
- [ ] 批量转码支持
- [ ] 转码预设模板（社交媒体适配：抖音/B站/YouTube）

---

## 11. 现状更新（2026-11-15，以现状为准）

本轮集中改造，当前系统实际状态如下：

- **OBS 双桶隔离**：原始上传写入「上传桶」`video-transcode-upload`；转码/截图产物**仅在转码成功后**写入「成品桶」`video-transcode-done`。旧桶 `video-transcode` 保留历史与 `backup/`。
- **短时签名 + 过期即删**：所有对外签名链接为短时（`SIGNED_URL_TTL_SECONDS`，默认 3600s）；链接过期后后台调度线程**立即删除**对应 OBS 对象（源文件 + 产物），`AUTO_DELETE_AFTER_EXPIRY=1`。
- **LLM 切换华为云 MaaS**：优先用独立 key `MAAS_BUKAOPU_KEY` 调用 `deepseek-v4.1-flash-1017`（便于分开统计）；未配置时回退演示用 LongCat-2.5。**提交前须配置该 key**，以与本文档 MaaS 口径一致。
- **安全修复**：上传文件名净化（防路径遍历）、流式写入（防内存 DoS，上限 2GB）、限流覆盖 `uploads*`（分块 PUT 不限流；`/api/session` 走票据、不限流）、水印位置大小写修复。
- **无内容审核（如实声明）**：未接入云端内容审核或人工审核；「成品桶」门禁为「转码成功」，不含内容审核。
- **OBS 图片处理调研**：私有桶 + 预签名 URL 下，追加 `x-image-process` 会 403（签名失效），加请求头则返回原图（不生效）；当前架构下不可直接使用，需公有读桶或自定义签名。暂不采用。
- **部署与可迁移（Caddy 前端 + 自动 HTTPS）**：`scripts/start_all.sh` 已改为以脚本目录为项目根、自动选择解释器（venv/uv/python3），一键拉起 uvicorn + Caddy，不再硬编码旧路径。架构保留 Caddy 作为前端入口（反代 + 静态 + SPA）；生产设 `APP_ADDR=your.domain.com` 即由 Caddy 自动签发/续期 HTTPS 证书，沙箱内用 DevBridge 隧道暴露 `:8080`。实测经 Caddy `:8080` 的整链路通过。依赖环境用仓库 `runtime/python-3.14.10` + `uv sync` 准备。

## 12. 工程保障：本地持续集成回归门禁（2026-11-22）

赛题交付物包含完整的服务端转码链路（FFmpeg 调用、HDR 色调映射、逐帧提取、水印嵌入、OBS 分发），
单点改动容易牵动其他链路。为避免「改一处、坏一片」，我们在本机构建了持续集成回归门禁，
把「我们测过了」变成一条可复现、可核验的构建记录。

**构建配置**。TeamCity 2026.2.2（build 239308）原生部署在 Windows 主机上，构建配置
「本地测试 (pytest)」由两条命令组成：`uv sync --frozen` 保证依赖与 `uv.lock` 严格一致，
`uv run pytest -q` 执行完整测试集。默认运行环境为 PowerShell 7.x。

**覆盖范围**。测试集含 22 个测试文件、168 条用例：规则解析、工具白名单、参数钳制、上传探测、
API 任务、下载清单、队伍标识、水印（含 DWT-DCT 盲水印往返提取）、HDR 探测与逐帧输出。
其中转码、逐帧、动图合成、水印、HDR 等用例直接调用真实 FFmpeg 完成端到端校验，
不以 mock 替代转码链路。最近一次构建结果：163 通过、5 条条件跳过（依赖未入库的示例视频等大文件），
端到端耗时约 80 秒。

**为什么自托管**。转码结果与 FFmpeg 构建版本、字体、路径转义规则强相关，在与演示环境一致的
Windows 主机上跑通，比在异构容器中跑更具说服力；该链路不依赖外网与第三方 CI 额度，
在赛题演示环境下可稳定复现。构建配置不挂 VCS 根，由步骤脚本 `cd` 到工作副本执行，
重建入口为仓库内 `ci/teamcity_setup.ps1`（幂等）。

**能力边界（如实说明）**。该门禁只覆盖「代码与依赖已就绪时测试是否全绿」：不含覆盖率统计、
不含自动部署与制品发布、不含提交触发（当前为手动触发）；因复用工作副本已有的虚拟环境，
安装步骤接近空转，不等同于「从零环境可安装」验证。
