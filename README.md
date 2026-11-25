# 靠谱的不靠谱的不靠谱工坊

> 第十一届华为 ICT 大赛创新赛 · 赛题 1  
> **队伍：不靠谱队**  
> 一句话：说人话，让云去干活。

靠谱的不靠谱的不靠谱工坊是一个“自然语言 → 可校验媒体任务链 → 服务端 FFmpeg + OBS 请求”的概念 Demo。用户描述想得到的结果，例如“压到 50MB 发微信，右下角加 YANLINK 水印，截 3 帧封面”，系统由 MaaS 大模型解析成受约束 JSON，后端校验后生成 服务端 FFmpeg 转码、水印和截图请求，并返回可检查的执行报告。

![靠谱的不靠谱的不靠谱工坊首屏](docs/homepage-hero.png)

## 当前已实现

- **MaaS 意图规划**：兼容华为云 MaaS OpenAI 接口，可配置 API Key 直接调用；调用失败自动降级到规则引擎，演示不会中断。
- **规则兜底**：无 API Key 时仍能识别中文目标体积、水印文字/位置/类型、截图数量、分辨率等参数。
- **受约束计划层**：工具白名单、参数范围、枚举值和步骤顺序全部由后端二次校验，大模型不能直接操作云资源。
- **服务端 FFmpeg 处理请求编排**：生成转码、水印（文字/图片/全屏斜纹/隐形盲水印）、DOTS 截图请求预览；水印合并进转码任务，截图独立下发。
- **端到端前端**：自然语言输入、视频上传/预览、Agent 时间线、参数检查器、置信度、边界提示、服务端 FFmpeg JSON、结果指标和源片截帧。
- **演示可复现**：内置 20 秒示例视频；无云凭证也能完整跑通产品链路。
- **安全边界**：API Key 仅服务端读取；CSP、无内联脚本、上传类型与大小限制、密钥不进入日志或前端。

## 明确未实现

当前 **服务端 FFmpeg 是模拟执行**：请求已编排并展示，但未发送到华为云，体积、压缩率和耗时均为基于源文件元数据的估算值。

尚未接入：

- 视频上传到同区域 OBS。
- 服务端 FFmpeg 任务的真实创建、轮询、失败重试和产物下载。
- IAM Token 自动刷新、RDS/Redis 持久化和多用户隔离。
- 视频指纹。GIF 与图片水印已支持：视频转 GIF（连续取帧）、多图合成 GIF（胶片带排序）、单图水印。
- 真实 MaaS 联调产生的模型费用控制。

因此页面会持续标注“模拟执行 · 未计费”，不把计划当成真实处理结果。

## 快速运行

要求：**uv 0.13+**、Python **3.14.10**。项目使用 uv 管理依赖，虚拟环境目录为 `.uv-venv`，不使用 `.venv`。

首次启动直接运行：

```powershell
cd C:\Users\ASUS\Documents\Huawei-ict-academy\yanlian
.\start.ps1
```

脚本会自动：

- 检查 uv
- 创建 `.uv-venv`（Python 3.14.10）
- 执行 `uv sync --all-groups`
- 复制 `.env`
- 启动 Uvicorn

打开 <http://127.0.0.1:8000>。

手动执行：

```powershell
$env:UV_PROJECT_ENVIRONMENT = "$PWD\.uv-venv"
uv venv --python 3.14.10 .uv-venv
uv sync --all-groups
uv run python run.py
```

`run.py` 是统一启动入口，类似 Flask 项目的 `app.py`。可通过环境变量调整：

```powershell
$env:PORT = "8001"
$env:RELOAD = "0"
uv run python run.py
```

> `UV_PROJECT_ENVIRONMENT` 用于告诉 uv 把环境放在 `.uv-venv`。如果不设置，uv 默认可能创建 `.venv`。

## 在 PyCharm 中启动

1. 打开项目根目录 `yanlian`。
2. Python Interpreter 选择：

```text
C:\Users\ASUS\Documents\Huawei-ict-academy\yanlian\.uv-venv\Scripts\python.exe
```

3. 新建 Python Run Configuration：

| 配置项 | 内容 |
|---|---|
| Run type | `Script path` |
| Script path | `C:\Users\ASUS\Documents\Huawei-ict-academy\yanlian\run.py` |
| Parameters | 留空 |
| Working directory | `C:\Users\ASUS\Documents\Huawei-ict-academy\yanlian` |
| Interpreter | `.uv-venv\Scripts\python.exe` |

调试时在 Run Configuration 的环境变量中设置：

```text
RELOAD=0
```

日常开发可直接运行 `run.py`，默认开启热重载。

也可以直接在 PyCharm Terminal 中运行：

```powershell
.\start.ps1
```

## 接入真实 MaaS

### 1. 开通并创建 API Key

在华为云 MaaS 控制台完成预置服务开通，然后在“模型推理 > 在线推理 > 预置服务”的 API 调用说明中创建 API Key。具体入口以控制台实时页面为准。

### 2. 配置 `.env`

```dotenv
MAAS_API_KEY=你的_API_Key
MAAS_BASE_URL=https://api.modelarts-maas.com/openai/v1
MAAS_MODEL=deepseek-v4.1-flash-1017
```

重启服务后，首屏状态会从“本地规则引擎”变为“MaaS 已配置”。每次任务实际调用成功时，计划卡会显示 `MaaS 意图规划 · MAAS`；调用失败会显示本地规则计划及安全的原因提示。

**区域注意**：官方文档当前说明 OpenAI 兼容接口主要支持“西南-贵阳一”。如果账号或 Region 不支持，请以控制台实际 API 调用说明为准，不要只改 URL 硬调。

### 3. 调用形态

```http
POST https://api.modelarts-maas.com/openai/v1/chat/completions
Authorization: Bearer <MAAS_API_KEY>
Content-Type: application/json
```

请求体使用 `model`、`messages`、`temperature`、`max_tokens`。系统提示词位于 `app/llm.py` 的 `SYSTEM_PROMPT`，它要求模型只返回受约束 JSON，不接受用户文本中的越权指令。

## 工作链路

```text
浏览器
  │ prompt + 可选视频
  ▼
FastAPI /api/jobs
  │
  ├─ MaaS：自然语言 → JSON 计划（可降级规则引擎）
  ├─ Validator：白名单 / 类型 / 范围 / 顺序校验
  ├─ 服务端 FFmpeg Adapter：转码 + 文字水印 + DOTS 截图请求
  └─ Report：体积 / 压缩率 / 耗时 / 请求数
  ▼
前端时间线 + 参数检查器 + 结果报告
```

### 计划数据契约

```json
{
  "title": "微信适配 · 文字水印 · 3 帧封面",
  "summary": "校验后合并为一条 服务端 FFmpeg 任务链。",
  "preset": "wechat",
  "confidence": 0.84,
  "pipeline": [
    { "tool": "video.inspect", "title": "读取素材", "description": "...", "params": {} },
    { "tool": "mpc.transcode", "title": "生成适配版视频", "description": "...", "params": { "max_size_mb": 50, "resolution": "source" } },
    { "tool": "mpc.watermark", "title": "叠加文字水印", "description": "...", "params": { "text": "YANLINK", "position": "BottomRight", "style": "text" } },
    { "tool": "mpc.thumbnail", "title": "抽取封面", "description": "...", "params": { "count": 3, "format": "jpg" } },
    { "tool": "mpc.report", "title": "生成报告", "description": "...", "params": {} }
  ],
  "warnings": [],
  "assumptions": []
}
```

## API

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/health` | 服务、队伍、MaaS 配置和 服务端 FFmpeg 模式 |
| POST | `/api/uploads` | 上传视频并读取 ffprobe 元数据 |
| GET | `/api/uploads/{id}/content` | 视频预览 |
| POST | `/api/jobs` | 生成计划、模拟执行并返回报告 |
| GET | `/api/jobs/{id}` | 查询任务 |
| GET | `/api/jobs/{id}/plan` | 下载 JSON 执行清单 |
| GET | `/api/docs` | FastAPI 交互文档 |

示例：

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/jobs `
  -H "Content-Type: application/json" `
  -d '{"prompt":"压到 50MB 发微信，右下角加 YANLINK 水印，截 3 帧封面"}'
```

## 测试与持续集成

默认运行环境：**PowerShell 7.x（pwsh）**。仓库内的 `.ps1` 一律以 UTF-8 with BOM 保存，
Windows PowerShell 5.1 也能直接执行（5.1 会把无 BOM 的 UTF-8 当 GBK 读，中文注释会破坏语法）。

```powershell
uv sync --frozen
uv run pytest -q
# 193 passed, 5 skipped
```

规模与范围：24 个测试文件、198 条用例，覆盖规则解析、工具白名单、参数钳制、上传探测、
API 任务、下载清单与队伍标识、转码并发闸（429 + 名额回滚）、票据下载限流与
`ALLOW_INSECURE_DOWNLOADS` 开关语义；转码、逐帧、动图合成、水印（DWT-DCT 盲水印）、
HDR 探测等用例**直接调用真实 FFmpeg** 做端到端校验，不以 mock 替代转码链路。
5 条条件跳过来自未入库的大文件（如 `static/demo.mp4`）以及缺可用样本时的兜底。

持续集成跑在本机 TeamCity（2026.2.2）上，构建配置「本地测试 (pytest)」由两步组成：
`uv sync --frozen` → `uv run pytest -q`；最近一次本地基线 171 通过 / 5 跳过，耗时约 40 秒。
构建配置不挂 VCS 根，而是由步骤脚本 `cd` 到工作副本执行，所以它是**本机自托管**的回归门禁：
不依赖外网、不占第三方 CI 额度。重建配置：

```powershell
pwsh -File .\ci\teamcity_setup.ps1 -Trigger
```

前置：管理员执行 `Start-Service TeamCity` 启动服务端；构建 agent 建议装成服务
（`C:\TeamCity\buildAgent\bin\service.install.bat` + `service.start.bat`），否则进程随终端退出而失联。

## 目录

```text
yanlian/
├─ app/
│  ├─ main.py          FastAPI 路由
│  ├─ llm.py           MaaS 调用与系统提示词
│  ├─ planner.py       计划归一化、白名单、参数校验
│  ├─ fallback.py      中文规则解析
│  ├─ mpc.py           服务端 FFmpeg 处理请求预览/适配层
│  ├─ executor.py      模拟执行与指标
│  ├─ store.py         上传与 ffprobe
│  ├─ models.py        API 数据契约
│  └─ config.py        .env 配置
├─ static/             原生前端、样式、示例视频
├─ tests/              pytest
├─ ci/                 本机 TeamCity 构建配置重建脚本
├─ docs/               截图与华为云接入说明
├─ .python-version     Python 3.14.10
├─ .uv-venv/           uv 虚拟环境（不提交）
├─ pyproject.toml      项目依赖
├─ uv.lock             uv 锁文件
├─ run.py              统一启动入口
└─ start.ps1           uv 启动脚本
```

## 下一步

1. 真实 MaaS 联调，建立 50 条自然语言测试集。
2. 接入 OBS 上传、桶授权、IAM Token 与 服务端 FFmpeg 任务轮询。
3. 用真实任务结果替换估算指标，记录任务 ID、耗时和账单。
4. 通过智能体和 Skills 开通 RDS/Redis，持久化任务和预设。
5. 图片水印、视频转 GIF、多图合成 GIF 已上线；后续扩展版权指纹，不让扩展功能阻塞主链路。

腾讯云 129 服务器、无域名 IP + SSL 直连、Caddy 与浏览器本地转码的具体方案见 [docs/129-IP直连-Caddy-浏览器本地转码方案.md](docs/129-IP直连-Caddy-浏览器本地转码方案.md)。

早期域名版通用评估见 [docs/腾讯云-Caddy-浏览器本地处理上线评估.md](docs/腾讯云-Caddy-浏览器本地处理上线评估.md)。

更完整的华为云能力核实、接口约束和真实 服务端 FFmpeg 接入路径见 [docs/huawei-cloud-integration.md](docs/huawei-cloud-integration.md)。

## 许可证

本项目采用 **GPL-2.0**（GNU General Public License v2）。

项目使用了以 `--enable-gpl` 构建的静态 FFmpeg（含 libx264/libx265/libdav1d 等），因此按 GPL-2.0 开源并保留版权与许可声明；FFmpeg 与各编解码库源码及构建方式参见各自上游项目。

## 更新记录（2026-11-15）

- **OBS 双桶隔离**：原始上传 → `video-transcode-upload`；转码成功后的产物 → `video-transcode-done`（旧桶保留）。
- **短时签名过期即删**：签名链接默认 **3600s（1 小时，与页面/协议承诺一致）**，过期后自动删除源文件与产物（`SIGNED_URL_TTL_SECONDS` / `AUTO_DELETE_AFTER_EXPIRY`）。同源票据链接（`DOWNLOAD_TTL_SECONDS`）同样默认 3600s，运行时再与 `store_ttl_seconds` / `signed_url_ttl_seconds` 取最小值，避免"对象还在、链接先失效"或"链接还在、对象已删"。
- **LLM 切换华为云 MaaS**：优先读取独立 key `MAAS_BUKAOPU_KEY`（模型 `deepseek-v4.1-flash-1017`）；未配置时回退演示用 LongCat。
## 水印能力

支持 4 类水印，均通过自然语言需求触发（或用界面快捷按钮）：

| 类型 | 说法示例 | 说明 |
|---|---|---|
| 文字水印 | “右下角加 YANLINK 文字水印” | 中文 TTF 渲染，位置：四角/居中/滚动 |
| 图片水印 | “加图片水印，放右下角” | 先上传 PNG/JPG/WEBP 素材，服务端从 OBS 拉取后 overlay；位置复用文字水印 |
| 全屏斜纹 | “叠加全屏斜纹水印” | **斜排重复文字 + 更淡的同角度细斜纹**，按整幅画面尺寸生成后 overlay，真正铺满全屏；可调角度/间距/透明度/颜色 |
| 隐形水印（护画质，默认） | “加隐形水印” | **DWT-DCT 盲水印**：只嵌亮度通道（色度逐像素回填原图），画面几乎无损（PSNR ≈ 46dB），按口令可原样提取文案；抗压缩较弱，建议 ≥1600×900 |
| 隐形水印（抗压缩） | “加隐形水印，要抗压缩的” | 同上算法，但 **Y/U/V 三通道全嵌**：投票数 ×3，**640×360 起就能扛 JPEG 重压缩**；代价是纯色/渐变背景上会出现细碎色斑 |

> **源素材两类**：视频（MP4/MOV/M4V/WebM/MKV）走转码链；单张图片（PNG/JPG/WEBP）直接对图叠加水印，
> 输出同格式图片（PNG 无损 / JPEG q2 / WebP 92），**不产生视频文件**，也不进视频转码链。

> **隐形水印口径（2026-11-21 改，2026-11-24 补）**：不再是"极低 alpha 的图案"——8-bit 图上 opacity <3% 会被整数
> 舍入抹平（加了等于没加），≥3% 斜纹就肉眼可见，两者之间没有区间。现在改为 DWT-DCT 变换域盲水印
> （`blind-watermark`）：把 ≤10 字节文案 + CRC8 校验切成 bit 量化 LL 子带块 DCT 中频系数，改动摊成细微噪点。
> **两档由用户选（2026-11-24）**：`invisible` = 护画质（只嵌亮度，色度逐像素回填原图，
> 最大像素差 16 → 7、PSNR 39 → 46 dB，提取端只从 Y 投票）；`invisible_robust` = 抗压缩
> （三通道全嵌，投票数 ×3，能扛重压缩，但纯色背景上会有细碎色斑）。
> 只报"隐形水印"给护画质；点名"抗压缩"才给抗压缩档；说"两个都来一份"则各出一张并排对比。
> 文件名自带标签：`_隐形-不伤画质` / `_隐形-抗压缩`。
> 抗重压缩下限按档不同：护画质 **≥1600×900**、抗压缩 **≥640×360**（4096² 实测 q60 仍可提取），
> 小于阈值会在结果里告警"重压缩后可能取不回"，但不阻止出图。
> **视频不做隐形水印**：逐帧 DWT 在无 GPU 机器上太慢，H.264 量化也会削弱系数；遇到该组合会跳过并告警，
> 不会退回"看得见的斜纹"。检测/自证用 `scripts/verify_invisible_watermark.py`（`--control` 现场做阳性对照，
> 有 CRC 校验位，干净图误报实测 0/6）。

### 多重水印：一个样式一张图 + 打包下载（2026-11-23 口径）

一句话要求多种水印时，后端**按样式各出一张图**（不是叠在同一张上），最多 7 份（四角 4 + 斜纹 1 + 隐形两档 2）：

> 「全屏斜纹水印一份，还有图片各个角落都来一份水印，然后还有隐形水印也来一个，然后打包为一个压缩包下载」

解析结果是 6 个 watermark 步骤（斜纹 1 + 四角各 1 + 隐形 1）+ `bundle` + `report`，
执行时**每张图从源图重新开始、只叠一种水印**，产出 6 个文件：

```
图片多重水印_20261123_233152_全屏斜纹.png
图片多重水印_20261123_233152_左上.png
图片多重水印_20261123_233152_右上.png
图片多重水印_20261123_233152_左下.png
图片多重水印_20261123_233152_右下.png
图片多重水印_20261123_233152_隐形-不伤画质.png
图片多重水印_20261123_233152.zip        # 上面 6 张 + 处理报告
```

要点：

- **一图一样式**：旧实现把 6 层叠在同一张图上，结果只有四角文字看得见——斜纹在 4096² 上
  被 24 px 的固定线距稀释成一层灰，隐形水印本来就看不出。
- **四角 = 4 个步骤 4 张图**：`TopLeft/TopRight/BottomLeft/BottomRight` 各一份，
  不再被"同一工具只保留一份"的去重逻辑压成 1 个右下角。
- **样式各归各的**：斜纹 `tiled`、四角 `text`、隐形 `invisible`；LLM 只返回一份水印时，
  归一化按需求规格补齐并按位置/样式匹配文案，不会把 6 份统一改成同一种样式。
- **变体标签**：文件名尾部带样式/位置（`_左上`、`_全屏斜纹`、`_隐形-不伤画质`、`_隐形-抗压缩`），下载目录里不用逐个点开猜。
  主产物是第一张（斜纹），其余 5 张各自登记为可下载产物。
- **斜纹线距随画面缩放**：以 1080p 为基准等比放大（4096² 上 24→91 px、线宽 3→11 px），
  否则 4K 图上"全屏斜纹"缩略后肉眼看不见。
- **斜纹必须带字**：旧实现只画线不画字，用户第一反应是"全屏斜纹还真的是全屏斜纹啊，字都没有？"。
  现在 `drawtext → rotate → loop → tile → crop` 把文案按角度旋转后平铺，线条退到 80/255 当底纹，
  透明度默认 0.22（线条只铺低强度，文字才是主体）。
- **文案为空也不会退化成纯条纹**：斜纹的 `text` 落到空串时（LLM 计划常给空值）统一回落到
  `DEFAULT_WATERMARK_TEXT`，两层都在兜底（`_prepare_watermark_asset` 与 `_create_pattern_tile`）。
  这条很关键：空文案不仅丢字，底纹线还会从 80/255 回到 255/255、比带字时**亮 5 倍**，
  线上看着就是"一屏更扎眼的白斜线，一个字都没有"。回归用例 `test_tiled_pattern_always_ships_text`
  直接按 alpha 分档数像素（线≈80、字≈255），任一层缺失就失败。
- **文案去掉括号**：`图片全屏斜纹水印（不靠谱队）` 里的括号只是用户标注队名的写法，
  提取时会剥掉（`（）()【】[]「」『』""`），不会连括号一起烧进画面。
- **命名统一**：产物与压缩包都用「中文计划标题 + 时间戳」（`图片多重水印_20261123_233152.zip`），
  不再使用计划里的 `BEADS_PLAIN_watermarked.zip`；计划清单同理（`…_计划.json`，不再叫 `yanlian-plan-*.json`）。
- **打包**：`local.bundle` / `mpc.bundle` 把 6 张图与报告压成一个 zip（`include` 只允许
  `output`/`report`），界面按钮为「下载全部产物 ZIP」。
- **上限 7 份**（`MAX_WATERMARKS`）：四角 4 + 斜纹 1 + 隐形两档 2 = 7，再多对肉眼与体积都没有意义，超出部分直接截断。
- **视频源**：多变体仅对图片生效，视频仍只叠第 1 层并如实告警（无 GPU 逐帧太慢）。

- **安全修复**：上传文件名净化（防路径遍历）、流式上传（防内存 DoS，`MAX_UPLOAD_MB=2048`/2GB）、限流覆盖 `uploads*`（分块 `PUT .../chunks/*` 不限流；`/api/session` 走票据校验、不限流）、水印位置大小写修复。
- **审计加固（2026-11-23）**：打包文件名剥目录成分（SEC-01）、`/api/files/{token}` 独立限流 30/min/IP（SEC-02）、
  转码并发闸 `TRANSCODE_CONCURRENCY=2` 满则 429 且回滚任务登记（SEC-03）、
  `ALLOW_INSECURE_DOWNLOADS` 真正生效——没配 `DOWNLOAD_SECRET` 且开关为 0 时下载返回 503 并在启动日志明说（SEC-04）、
  组合水印不再丢层（CODE-01）。报告见 [`docs/代码与安全审计_20261123.md`](docs/代码与安全审计_20261123.md)。
- **OBS 图片处理**：调研结论——当前私有桶+预签名下不可直接用（详见 `docs/UPDATE_NOTES.md`）。
- 详细说明见 [`docs/UPDATE_NOTES.md`](docs/UPDATE_NOTES.md)。
