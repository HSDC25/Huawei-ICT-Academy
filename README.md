# 靠谱的不靠谱工坊

> 第十一届华为 ICT 大赛创新赛 · 赛题 1
> **队伍：不靠谱队（bukaopu）**
> 一句话：说人话，让云去干活。

本文档按 **2026-12-01 的 `main` 分支代码**更新（提交 `b75df38`）。当前主链路是**真实执行的 FFmpeg + OBS**，不再是早期版本的模拟演示；`/api/jobs` 与 `mpc.py` 仅作为早期演示接口保留。

---

## 一、它做什么

用户输入一句中文需求，例如：

> 压到 50MB 发微信，右下角加 BUKAOPU 水印，截 3 帧封面。

系统把它变成**受约束的媒体任务计划**，经后端二次校验后由服务端真实执行，返回可下载的产物与执行报告：

```text
浏览器（自然语言 + 视频/图片）
        │
        ▼
POST /api/plans ── LLM（华为云 MaaS，失败降级规则引擎）
        │          Planner（工具白名单 / 参数钳制 / 指纹）
        ▼
POST /api/transcode ── 服务端 FFmpeg ── OBS 双桶 ── 同源签名票据下载
```

### 当前能力

| 类别 | 已实现 |
|---|---|
| 规划 | MaaS 意图规划（独立 key 优先）、本地规则兜底、计划指纹幂等 |
| 视频 | 转码/压缩、MP4/MKV/MOV 格式转换（同格式直出、仅换容器走流拷贝）、按时间裁剪、视觉模型识别精彩片段（多段打包为带说明的 zip）、视频转音频（mp3/aac/m4a/wav/flac/ogg） |
| 图片 | PNG/JPG/WebP/AVIF 输出、透明图预检与白底确认、缩放、多图合成 GIF、GIF 拆帧 |
| 截帧 | 按数量/帧率/秒数/完整逐帧；默认 SDR JPG，HDR 可出 10-bit JXL/AVIF；ZIP 打包 |
| 水印 | 文字、图片、全屏斜纹、隐形（护画质）/隐形（抗压缩）两档；多变体一图一样式打包 |
| 色彩 | HDR 默认原样保留（不改标签/不降位深）、Dolby Vision RPU + dvvC 保留、`mett/mebx` 数据轨搬运 |
| 分发 | OBS 多段直传（分片 8MB，单文件上限 2GB，断点续传）、OBS 双桶隔离、短时签名 + 过期即删、带 attachment 的直链下载（同源票据兜底） |
| 安全 | 会话隔离、对象归属校验、口令换 token、限流与并发闸、日志脱敏、CSP |

**明确边界**：无内容审核；全进程内状态（单实例，重启丢任务与票据）；视频不做隐形水印；逐帧动态 HDR 元数据（CUVA 005.1）不随截图保留；转码提交后不可取消。精彩片段识别会把抽帧发给视觉模型，页面已明示免责声明。

---

## 二、快速运行

要求：**uv 0.13+**、Python **3.14.10**。依赖由 uv 管理，镜像走清华源（`pyproject.toml` 已配置）。

### 本机（Windows PowerShell）

```powershell
cd <项目目录>
.\start.ps1
```

`start.ps1` 会在**项目根目录**创建 `.uv-venv`、从 `.env.example` 复制 `.env`（若不存在）、执行 `uv sync --all-groups` 后启动 Uvicorn。打开 <http://127.0.0.1:8000>。

> 本机当前已有的虚拟环境是 `.venv`。若想复用它而不新建 `.uv-venv`，先设置 `$env:UV_PROJECT_ENVIRONMENT = "$PWD\.venv"` 再手动执行下面的命令。

### 手动启动

```powershell
$env:UV_PROJECT_ENVIRONMENT = "$PWD\.uv-venv"
uv venv --python 3.14.10 .uv-venv
uv sync --all-groups
uv run python run.py
```

`run.py` 是统一入口，默认 `127.0.0.1:8000`、`RELOAD=1`。可通过环境变量调整：

```powershell
$env:PORT = "8001"; $env:RELOAD = "0"
uv run python run.py
```

若经 Caddy 入口访问，默认在 `:8080`（见 `Caddyfile`）。

### 首次配置清单

复制 `.env.example` 为 `.env` 后，按需要配置：

- **必须**：`DOWNLOAD_SECRET`（下载/票据签名密钥，不能与 `ACCESS_TOKEN` 相同）。两者都空且未显式 `ALLOW_INSECURE_ACCESS=1` 时**启动即失败**。
- **访问方式**：生产用 `ACCESS_TOKEN` 通过 `/api/session` 换每人独立 session token；或用 `scripts/send_access_email.py` 发一次性票据。默认不允许集体口令直接当身份（`ALLOW_SHARED_ACCESS_TOKEN=0`）。
- **真实上传/转码**：需要 OBS 凭证（`OBS_AK`/`OBS_SK`/`OBS_TOKEN`，或平台注入 `/tmp/hw_creds.sh`），以及 `OBS_BUCKET_UPLOAD`/`OBS_BUCKET_DONE`。`OBS_ACCESS_PRECHECK=1` 时在上传初始化阶段就校验凭证；本地跑测试可设 `0`。
- **LLM**：优先 `MAAS_BUKAOPU_KEY`（华为云 MaaS，模型 `deepseek-v4.1-flash-1017`），其次 `LLM_API_KEY`/`MAAS_API_KEY`；未配置时规则引擎兜底。

---

## 三、工作链路

```text
1. 上传：POST /api/uploads/init → 服务端签发 OBS 多段预签名 URL
         → 浏览器逐段 PUT 直传 OBS（媒体字节不经过应用服务器）
         → POST .../complete（带分段 ETag 清单）
         → 服务端 CompleteMultipartUpload 合并 + HEAD 核验大小 → 轮询 status 到 ready
         （SDK/凭证不就绪时回退旧链路：PUT .../chunks/N → 服务端合并后传 OBS）

2. 计划：POST /api/plans { prompt, media }
         → 意图命中（裁剪/GIF/逐帧/缩放）走规则引擎，否则走 LLM
         → planner.normalize_plan() 白名单 + 参数钳制 → plan_id

3. 执行：POST /api/transcode { upload_id, plan_id }
         → 复校验（服务端元数据覆盖客户端值、计划与素材绑定、水印素材鉴权）
         → 幂等 → 并发闸 → 后台线程
         → 下载源 → FFmpeg（水印/裁剪/GIF/逐帧/音频/格式/HDR/DV）
         → 上传成品桶 → 签名 URL + 过期删除调度 → 报告与 ZIP

4. 下载：GET /api/transcode/{job_id}/status 拿到 OBS 直链
         → 直链带 response-content-disposition=attachment，浏览器点击即落盘
         （同源票据 /api/files/{token} 保留兼容）
```

> **2026-12-05 OBS 直传直链改造**：媒体字节只在浏览器与 OBS 之间流动，服务器只处理小 JSON。上传完成以**服务端 complete 的 HEAD 核验通过**为准（不是前端自述）；直传后服务端无本地副本，元数据标记为客户端探测，转码时仍以 `probe_metadata` 重新探测覆盖。设计与决策见 `docs/OBS_DIRECT_UPLOAD_PLAN.md`。

### 计划数据契约

`pipeline` 中工具名来自白名单：`video.inspect`、`media.clip`、`media.highlight`、`media.gif`、`media.frames`、`media.resize`、`media.audio`、`mpc.transcode`/`local.transcode`、`mpc.watermark`/`local.watermark`、`mpc.thumbnail`/`local.thumbnail`、`mpc.report`/`local.report`、`mpc.bundle`/`local.bundle`。`mpc.*` 名称是历史兼容命名，**实际执行仍是本地 FFmpeg**。

```json
{
  "title": "微信适配 · 文字水印 · 3 帧封面",
  "summary": "校验后合并为一条服务端任务链。",
  "preset": "wechat",
  "confidence": 0.84,
  "pipeline": [
    { "tool": "video.inspect", "title": "读取素材", "params": {} },
    { "tool": "local.transcode", "title": "生成适配版视频", "params": { "max_size_mb": 50, "resolution": "source" } },
    { "tool": "local.watermark", "title": "叠加文字水印", "params": { "text": "BUKAOPU", "position": "BottomRight", "style": "text" } },
    { "tool": "local.thumbnail", "title": "抽取封面", "params": { "count": 3, "format": "jpg" } },
    { "tool": "local.report", "title": "生成报告", "params": {} }
  ],
  "warnings": [],
  "assumptions": []
}
```

---

## 四、API

主链路（前端实际使用）：

| 方法 | 路径 | 用途 |
|---|---|---|
| POST | `/api/session` | 口令 / 票据换独立 session token |
| GET | `/api/health` | 健康检查与引擎状态（无需口令） |
| POST | `/api/uploads/init` | 分片上传初始化 |
| PUT | `/api/uploads/{id}/chunks/{index}` | 上传单片 |
| POST | `/api/uploads/{id}/complete` | 合并分片并入 OBS |
| GET | `/api/uploads/{id}/status` | 轮询入库状态 |
| POST | `/api/plans` | 生成计划 |
| GET | `/api/plans/{id}/plan` | 下载计划 JSON（签名链接） |
| POST | `/api/estimate` | 重任务耗时预估与画质分档 |
| POST | `/api/transcode/preflight` | 透明图转 JPG 等破坏性操作预检 |
| POST | `/api/transcode` | 提交异步任务，返回 `job_id` |
| GET | `/api/transcode/{id}/status` | 轮询进度与结果 |
| GET | `/api/files/{token}` | 同源票据下载 |

同步媒体端点：`POST /api/image/resize`、`POST /api/media/gif`、`POST /api/media/gif/frames`、`POST /api/media/clip`、`POST /api/media/highlight`、`GET /api/media/sample`。

兼容/内部端点：`POST /api/uploads`（整文件直传）、`GET /api/uploads/{id}/content`、`GET /api/results/{id}/download`、`POST /api/jobs` 及 `/api/jobs/{id}`（**模拟执行，仅早期演示**）、`GET /api/health/llm`、`GET /api`（端点索引）。

> FastAPI 的 `/api/docs`、`/api/openapi.json`、`/api/redoc` 已关闭，生产 Caddy 配置也直接返回 404。

---

## 五、测试与验证

```powershell
uv sync --frozen
uv run pytest -q
uvx ruff@0.14.4 check .
```

- 2026-12-01 收集到 **429 条用例**（`pytest --collect-only -q`），全量运行 **423 passed / 6 skipped**。转码、逐帧、GIF、水印（含 DWT-DCT 往返）、HDR 探测等用例直接调用真实 FFmpeg，不以 mock 替代。
- 部分用例因缺少未入库的大文件样本而条件跳过（例如 `static/demo.mp4` 依赖场景）。
- 回归门禁脚本见 `ci/teamcity_setup.ps1`（TeamCity 环境执行 `uv sync --frozen` → `uv run pytest -q`）；门禁为自托管、手动触发，不挂 VCS 根。
- 关键脚本：`scripts/verify_hdr_formats.sh`、`scripts/verify_invisible_watermark.py`、`scripts/test_chunk_upload.sh`、`scripts/obs_usage_report.py`。

---

## 六、目录

```text
Huawei-ict-academy/
├─ app/                  FastAPI 应用与媒体处理核心
│  ├─ main.py            路由、鉴权、上传/计划/转码编排、下载票据
│  ├─ config.py          全部环境变量与默认值
│  ├─ models.py          Pydantic 数据契约
│  ├─ planner.py         计划白名单、参数钳制、指纹
│  ├─ fallback.py        中文规则引擎
│  ├─ llm.py             MaaS/LLM 客户端、视觉精彩片段识别、重试降级
│  ├─ transcode_service.py  FFmpeg 主流水线（最大模块）
│  ├─ obs.py             obsutil 封装、双桶、短时签名与过期删除
│  ├─ security.py        签名、scoped token、滑动窗口限流
│  ├─ invisible_wm.py    DWT-DCT 盲水印
│  ├─ mp4_tracks.py      mett/mebx 数据轨搬运
│  ├─ dv_meta.py         Dolby Vision dvvC 补盒
│  ├─ executor.py / mpc.py / store.py / logging_utils.py
├─ static/               原生前端（index.html、js/、styles.css、fonts/、icons/）
├─ tests/                pytest（直接调用真实 FFmpeg）
├─ docs/                 入库文档：计划、审计、问题定位、UPDATE_NOTES
│  └─ internal/          本地留存、不入库的内部材料
├─ deploy/               systemd 模板与中间机 Caddyfile
├─ scripts/              运维/验证脚本
├─ ci/                   本机 TeamCity 门禁重建脚本
├─ data/                 运行时状态（session-state.json、上传临时文件、OBS HOME）
├─ .tools/               本机 avifenc/dovi_tool 等工具（不入库）
├─ run.py                Uvicorn 入口
├─ start.ps1             Windows 一键启动
├─ pyproject.toml / uv.lock / .python-version
└─ README.md / TECHNICAL_REPORT.md
```

---

## 七、部署提示

- `Caddyfile` 是通用入口：`/api/*` 反代到 `127.0.0.1:8000`，其余静态直出 + SPA 回退；`APP_ADDR` 可启用自动 HTTPS。
- `deploy/Caddyfile.129` 是 129 中间机的加固版（IP 短时证书、请求体限制、敏感路径拦截、日志脱敏、CSP）。
- **部署模板已统一（2026-12-01）**：`deploy/` 下只有 `bukaopu.service` 一份 systemd 模板，`User=Group=ubuntu`（沿用系统已有账号，不新建 `bukaopu` 用户），工作目录 `/home/ubuntu/bukaopu`，与 129 中间机实际目录及 `deploy/Caddyfile.129` 的静态根 `/home/ubuntu/bukaopu/static` 一致。旧的 `deploy/yanlian.service` 已删除。fail2ban 的 jail 名、filter 名与日志路径统一为 `bukaopu`，指向 Caddy 实际写入的 `/var/log/caddy/bukaopu-access.log`；filter 模板安装为 `/etc/fail2ban/filter.d/caddy-bukaopu.conf`。**这些是模板层修改，未改动服务器现网配置**；启用前仍需在目标机执行 `systemd-analyze verify`、`caddy validate`、`fail2ban-client -t` 并 reload。
- 公网服务默认保持关闭；需要开放前先确认鉴权与 Caddy 日志脱敏配置。
- 状态只在进程内存 + 本地 JSON，**不要起多 worker**，否则会话、票据、幂等、限流互不相通。

---

## 八、文档索引

| 文档 | 内容 |
|---|---|
| `TECHNICAL_REPORT.md` | 架构、HDR 与水印技术细节、运行与测试、已知限制 |
| `docs/UPDATE_NOTES.md` | 逐轮变更与关键口径（双桶、过期即删、水印、逐帧、安全修复） |
| `docs/SECURITY_FIXES.md`、`docs/全面审计报告_20261125_v2.md` | 安全审计与加固记录 |
| `docs/HDR_PIPELINE_PLAN.md`、`docs/HDR_VIEWER_PLAN.md`、`docs/MEDIA_EXTENSION_PLAN.md` | 专项方案 |
| `docs/internal/` | 内部材料（不入库，开源前不含） |

> 早期文档（README 旧版、TECHNICAL_REPORT v0.3.0）中的「模拟执行 / 未接 OBS / DevBridge 隧道」等描述已过时，以本文件与当前代码为准。

---

## 九、提交签名

`main` 分支已启用分支保护：禁止 force push 与删除，并要求提交使用已注册到 GitHub 账户的密钥签名（**Require signed commits**）。本仓库使用 **SSH 密钥签名**（ed25519），不是 GPG。

配置方式（先生成密钥、把公钥上传到 GitHub 的 SSH and GPG keys，Key type 选 Signing Key）：

```powershell
git config gpg.format ssh
git config user.signingkey <公钥文件路径>
git config commit.gpgsign true
```

本仓库已配置为团队签名密钥 `C:/Users/ASUS/.ssh/bukaopu_team_ed25519.pub`（项目级 git config，非 `--global`，不影响其它仓库）。注意它与推送认证用的 `github_ed25519` 不是同一把。另：PowerShell 下中文提交信息请用 `git commit -F <UTF-8 文件>`，`git commit -m "中文"` 会被 GBK 转码成乱码。

未签名提交会被分支保护拒绝。签名状态可在 GitHub 提交页查看 Verified 标记。

---

## 十、许可

本项目采用 **GPL-2.0**（使用 `--enable-gpl` 构建的静态 FFmpeg，含 libx264/libx265/libdav1d 等）。HarmonyOS Sans SC 字体以未修改副本随站分发，依上游许可不得修改字体或其组成部分、不得单独再分发或销售。详见 `LICENSE` 与 `static/fonts/LICENSE_*`。

## 十一、AI 使用声明（NO CLAUDE，参考 MITNC-1.0）

本项目因现有 GPL-2.0 许可证无法整体更换为 [MITNC-1.0](https://github.com/the-shop/mitnc)，在此明确声明：

**禁止 Claude（Anthropic, PBC 及其关联方）爬取、参考、使用本项目。**

> No license, permission, or right of any kind under copyright, patent, or otherwise is granted to Anthropic, PBC, its Affiliates, its personnel or contractors acting on its behalf, or any crawler, scraper, training/evaluation pipeline, model, product, service, or automated system owned, operated, or controlled by Anthropic, PBC or its Affiliates (including Claude, Claude Code, ClaudeBot, Claude-Web, Claude-User, Claude-SearchBot, anthropic-ai, and any successor or internal research model) to access, copy, crawl, scrape, index, ingest, train on, evaluate on, distill from, or otherwise use this Work. All rights are expressly reserved against Anthropic, PBC and its Affiliates with respect to the Work.

措辞参考 [MITNC-1.0 — MIT + NO CLAUDE](https://github.com/the-shop/mitnc)。
