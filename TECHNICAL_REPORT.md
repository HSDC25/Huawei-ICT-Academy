# 技术报告：靠谱的不靠谱工坊

> **团队**：不靠谱队  
> **产品**：靠谱的不靠谱工坊（bukaopu）——基于华为云 MaaS + 服务端 FFmpeg + OBS 的智能视频工坊  
> **版本**：v0.2.0  
> **许可证**：GPL-2.0  
> **代码仓库**：`HSDC25/Huawei-ICT-Academy`（GitHub 私有）  
> **日期**：2026-11-14

---

## 1. 产品概述

### 1.1 一句话

用户上传视频，用自然语言描述需求（如"转成 720p、加水印、截 3 张图"），系统调用 LLM 生成执行计划，服务端 FFmpeg 完成转码，结果上传华为云 OBS 成品桶并返回短时临时下载链接（链接过期后自动删除源文件与产物）。

### 1.2 核心流程

```
用户 → 前端 → 分块上传到后端 → 后端存到 OBS
                                    ↓
用户 → 自然语言 → LLM(MaaS DeepSeek) → 生成 JSON 计划
                                    ↓
                        服务端 FFmpeg 转码（含 HDR 检测 + tone mapping）
                                    ↓
                    转码结果 + 截图 + 水印 → 上传 OBS
                                    ↓
                        短时签名 URL（过期即删）→ 用户下载
```

### 1.3 与原 YanLink 的区别

| 维度 | 原 YanLink | 现 bukaopu |
|------|-----------|------------|
| 转码位置 | 浏览器 ffmpeg.wasm | 服务端 FFmpeg n9.0 |
| 视频存储 | 本地文件系统 | 华为云 OBS |
| LLM | 无 | 华为云 MaaS DeepSeek-v4.1 |
| 上传方式 | 单文件 | 分块上传（chunked） |
| HDR 处理 | 无 | zscale + tonemap（HDR→SDR） |
| 下载 | 本地 URL | OBS 签名临时 URL |
| 部署 | 远程服务器 | 华为云 AI 开发者空间沙箱 |

---

## 2. 技术栈与版本

### 2.1 后端

| 组件 | 版本 | 说明 |
|------|------|------|
| Python | 3.14.10 | aarch64 静态构建，仓库 `runtime/` 目录内 |
| FastAPI | >=0.116, <1.0 | ASGI Web 框架 |
| uvicorn[standard] | >=0.35, <1.0 | ASGI 服务器 |
| httpx | >=0.28, <1.0 | HTTP 客户端（调用 MaaS） |
| python-multipart | >=0.0.20, <1.0 | 分块上传支持 |
| uv | 最新 | Python 包管理器，`uv.lock` 锁定依赖 |

### 2.2 前端

| 组件 | 说明 |
|------|------|
| 原生 HTML/CSS/JS | 无框架，无构建步骤 |
| HarmonyOS Sans SC | 中文字体（woff2，11.8MB） |
| 模块化 | ES modules，`static/js/` 下 8 个文件 |

### 2.3 基础设施

| 组件 | 版本 | 说明 |
|------|------|------|
| FFmpeg | n9.0.2-57 GPL | aarch64 静态构建，支持 zscale/tonemap |
| ffprobe | n9.0.2-57 | 视频元数据探测 |
| Caddy | 最新 | 反向代理 + 静态文件服务 |
| obsutil | 最新 | 华为云 OBS CLI |
| DevBridge | 0.2.x | 公网隧道暴露 |

### 2.4 华为云服务

| 服务 | 用途 |
|------|------|
| OBS（对象存储） | 视频上传/下载/转码结果，上传桶 `video-transcode-upload` / 成品桶 `video-transcode-done`（旧桶 `video-transcode` 保留备份），区域 `cn-south-1` |
| MaaS（模型即服务） | LLM 推理，DeepSeek-v4.1-flash-1017，OpenAI 兼容接口 |
| AI 开发者空间 | 沙箱运行环境，持久盘 `/dev/sda` |


---

## 3. 项目结构

```
Huawei-ICT-Academy/
├── app/                          # 后端
│   ├── __init__.py
│   ├── main.py                   # FastAPI 应用，22 个端点 (28,798 B)
│   ├── config.py                 # 配置加载，dataclass Settings (6,567 B)
│   ├── transcode_service.py      # FFmpeg 转码 + HDR 检测 (22,204 B)
│   ├── obs.py                    # OBS 操作封装 (6,203 B)
│   ├── llm.py                    # MaaS LLM 调用 (12,824 B)
│   ├── planner.py                # LLM 响应解析与规范化 (8,507 B)
│   ├── fallback.py               # LLM 失败时的规则引擎 (8,521 B)
│   ├── executor.py               # 执行计划模拟 (3,670 B)
│   ├── models.py                 # Pydantic 数据模型 (3,994 B)
│   ├── security.py               # 签名/限流/令牌 (3,302 B)
│   ├── store.py                  # 上传存储管理 (2,691 B)
│   └── mpc.py                    # MPC 集成（simulation 模式）(4,521 B)
├── static/                       # 前端
│   ├── index.html                # 主页面 (21,309 B)
│   ├── styles.css                # 样式 (55,227 B)
│   ├── js/
│   │   ├── core.js               # 核心控制器 (203 行)
│   │   ├── main.js               # 主逻辑 (424 行)
│   │   ├── transcode.js          # 转码 UI (281 行)
│   │   ├── media.js              # 媒体处理 (256 行)
│   │   ├── render.js             # 渲染 (162 行)
│   │   ├── player.js             # 播放器 (173 行)
│   │   ├── api.js                # API 封装 (52 行)
│   │   └── hdr.js                # HDR 检测前端 (56 行)
│   ├── privacy.html              # 隐私政策
│   ├── terms.html                # 服务条款
│   ├── fonts/                    # HarmonyOS 字体
│   └── demo.mp4                  # 示例视频
├── docs/
│   ├── HDR_PIPELINE_PLAN.md      # HDR 处理方案
│   └── restore.md                # 部署恢复指南
├── runtime/
│   └── python-3.14.10-linux-aarch64.tar.xz  # Python 运行时 (51 MB)
├── scripts/
│   ├── start_all.sh              # 一键启动脚本
│   ├── send_access_email.py      # 口令邮件发送
│   └── test_chunk_upload.sh      # 分块上传测试
├── tests/
│   ├── conftest.py               # pytest 配置
│   ├── test_api.py               # API 测试
│   └── test_planner.py           # 计划解析测试
├── deploy/
│   ├── Caddyfile.129             # 远程服务器 Caddy 配置
│   ├── yanlian.service           # systemd 服务
│   └── fail2ban-*.conf           # 安全防护
├── bin/                           # FFmpeg 软链
├── .env.example                   # 环境变量模板
├── .python-version                # Python 版本锁定
├── pyproject.toml                 # 项目依赖声明
├── uv.lock                        # 依赖锁文件 (73,465 B)
├── Caddyfile                      # Caddy 配置
├── run.py                         # uvicorn 启动入口
├── start.ps1                      # Windows 启动脚本
├── LICENSE                        # GPL-2.0
├── README.md                      # 项目说明
└── TECHNICAL_REPORT.md            # 本文档
```

---

## 4. 后端设计

### 4.1 API 端点一览

| 方法 | 路径 | 功能 |
|------|------|------|
| POST | `/api/session` | 创建会话，签发 scoped token |
| GET | `/api/health` | 健康检查（含 LLM/OBS 状态） |
| POST | `/api/uploads/init` | 初始化分块上传 |
| PUT | `/api/uploads/{id}/chunks/{index}` | 上传分块 |
| POST | `/api/uploads/{id}/complete` | 合并分块完成上传 |
| GET | `/api/uploads/{id}/status` | 查询上传状态 |
| POST | `/api/uploads` | 简单上传（小文件） |
| GET | `/api/uploads/{id}/content` | 获取已上传内容 |
| GET | `/api/media/sample` | 获取示例视频 |
| POST | `/api/plans` | 生成转码计划（LLM） |
| GET | `/api/plans/{id}/plan` | 查询计划详情 |
| POST | `/api/transcode` | 执行转码 |
| GET | `/api/transcode/{id}/status` | 查询转码状态 |
| GET | `/api/results/{id}/download` | 下载转码结果 |
| POST | `/api/jobs` | 创建作业（计划+执行） |
| GET | `/api/jobs/{id}` | 查询作业状态 |
| GET | `/api/jobs/{id}/plan` | 查询作业计划 |
| GET | `/api` | API 信息 |
| GET | `/robots.txt` | 爬虫规则 |
| GET | `/privacy.html` | 隐私政策 |
| GET | `/terms.html` | 服务条款 |
| GET | `/fonts.html` | 字体说明 |
| GET | `/` | 主页（SPA） |

### 4.2 分块上传系统

```
前端                          后端                          OBS
  │                             │                             │
  │── POST /uploads/init ──────→│                             │
  │   (filename, size, chunks)  │                             │
  │←── upload_id ───────────────│                             │
  │                             │                             │
  │── PUT /chunks/0 ───────────→│  存到 data/uploads/        │
  │── PUT /chunks/1 ───────────→│                             │
  │── PUT /chunks/N ───────────→│                             │
  │                             │                             │
  │── POST /complete ──────────→│  合并分块                   │
  │                             │── upload_to_obs() ─────────→│
  │←── {obs_key, ...} ──────────│←── ok ──────────────────────│
```

- 分块大小由 `UPLOAD_CHUNK_SIZE_MB` 环境变量控制
- 上传记录保存在内存 `OrderedDict` 中，带 TTL 自动过期
- 合并后上传到 OBS `input/{upload_id}/{filename}`

### 4.3 转码服务（`transcode_service.py`）

核心函数 `transcode()` 流程：

1. `download_from_obs()` — 从 OBS 下载源视频
2. `probe_metadata()` — ffprobe 探测元数据
   - `_detect_hdr()` — 检测 HDR（color_primaries / color_transfer）
3. `_build_transcode_args()` — 构建 FFmpeg 命令
   - HDR 源 → zscale + tonemap + zscale（HDR→SDR tone mapping）
   - SDR 源 → 直接 bt709
4. `_create_watermark_png()` — 生成水印图片（含中文支持）
5. `_extract_thumbnails()` — 截取缩略图
   - HDR 源 → 截帧也加 zscale tone mapping
6. `upload_to_obs()` — 结果上传 OBS
7. `sign_url_autodelete()` — 生成短时签名 URL，过期自动删除对应对象

### 4.4 HDR 检测与 Tone Mapping

**检测逻辑**（`_detect_hdr`）：

```python
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}  # PQ (HDR10), HLG
HDR_PRIMARIES = {"bt2020", "bt2020nc"}

# 从 ffprobe 读取 color_transfer, color_primaries, color_space
# 判断是否 HDR，识别 HDR10 / HLG / DolbyVision
```

**Tone Mapping 滤镜链**（HDR → SDR）：

```
zscale=t=linear:npl=100:p=bt709:m=bt709:r=tv,
tonemap=tonemap=hable:desat=0,
zscale=p=bt709:m=bt709:t=bt709:r=tv
```

- `zscale`：色彩空间转换（bt2020 → bt709）
- `tonemap=hable`：Hable tone mapping 曲线，保留暗部细节
- `desat=0`：不降低饱和度
- 输出编码：libx264，yuv420p，bt709

### 4.5 LLM 集成（`llm.py`）

- **接口**：华为云 MaaS，OpenAI 兼容 API
- **模型**：`deepseek-v4.1-flash-1017`
- **端点**：`https://api.modelarts-maas.com/openai/v1`
- **重试**：指数退避，最多 `LLM_MAX_RETRIES` 次
- **超时**：`LLM_TIMEOUT_SECONDS`（默认 35s）
- **降级**：LLM 失败时走 `fallback.py` 规则引擎生成计划
- **安全**：`_clean_untrusted_text()` 清洗输入，`_looks_like_injection()` 检测注入

### 4.6 安全机制（`security.py`）

| 机制 | 实现 |
|------|------|
| 访问口令 | `ACCESS_TOKEN` 环境变量，`X-Access-Token` header 或 Bearer |
| 下载签名 | HMAC-SHA256，带过期时间，`exp` + `sig` 参数 |
| Scoped Token | 签发限时令牌，用于会话级权限 |
| 限流 | 滑动窗口（`SlidingWindowLimiter`），计划/作业分别限流 |
| 安全头 | CSP、X-Frame-Options、X-Content-Type-Options、Referrer-Policy |

### 4.7 OBS 集成（`obs.py`）

| 函数 | 功能 |
|------|------|
| `upload_to_obs()` | 上传文件到 OBS |
| `download_from_obs()` | 从 OBS 下载到本地 |
| `sign_url_autodelete()` | 生成短时签名 URL（默认 600s，过期自动删除对象） |
| `delete_from_obs()` | 删除 OBS 对象 |
| `list_objects()` | 列举 OBS 对象 |
| `refresh_obs_credentials()` | 刷新 STS 凭证 |

- 使用 `obsutil` CLI 通过 subprocess 调用
- 上传桶：`video-transcode-upload`；成品桶：`video-transcode-done`
- 区域：`cn-south-1`
- 端点：`obs.cn-south-1.myhuaweicloud.com`


---

## 5. 前端设计

### 5.1 模块结构

| 文件 | 行数 | 职责 |
|------|------|------|
| `core.js` | 203 | 核心控制器，状态管理 |
| `main.js` | 424 | 主逻辑，UI 事件绑定 |
| `transcode.js` | 281 | 转码流程 UI |
| `media.js` | 256 | 媒体信息处理 |
| `player.js` | 173 | 视频播放器 |
| `render.js` | 162 | DOM 渲染 |
| `api.js` | 52 | API 调用封装 |
| `hdr.js` | 56 | HDR 信息展示 |

### 5.2 前端特性

- 纯原生 JS，无框架无构建
- ES modules 模块化
- 分块上传前端逻辑
- 转码进度轮询
- 深色/浅色主题切换（`theme.js`）
- 响应式布局

---

## 6. 部署架构

### 6.1 运行时拓扑

```
公网用户
    │
    ▼
DevBridge 隧道 (https://xxx.devbridge-s2.hwtunnel.com)
    │
    ▼
Caddy (:8080) ── 静态文件 (static/)
    │
    ├── /api/* ──→ FastAPI/uvicorn (:8000)
    │                   │
    │                   ├── MaaS DeepSeek (HTTPS)
    │                   └── obsutil ──→ OBS (cn-south-1)
    │
    └── /* ──→ index.html (SPA fallback)
```

### 6.2 持久化策略

| 内容 | 位置 | 持久性 |
|------|------|--------|
| 项目代码 | GitHub 仓库 + 沙箱 `/dev/sda` | 永久（GitHub）/ 持久盘 |
| Python 3.14.10 | 仓库 `runtime/` + `/dev/sda` | 永久 |
| FFmpeg n9.0 | OBS 备份 + `/dev/sda` | 永久（OBS）/ 持久盘 |
| `.env` 密钥 | 沙箱 `/dev/sda` | 持久盘（不进仓库） |
| 运行数据 | OBS `input/` `output/` | OBS 持久 |

### 6.3 启动流程（`scripts/start_all.sh`）

1. 设置 PATH（持久盘 `/workspace/persist/bin`）
2. 检查并同步 STS 凭证到 `.env`
3. 启动 uvicorn（FastAPI，端口 8000）
4. 启动 Caddy（反向代理，端口 8080）
5. 健康检查

### 6.4 Caddy 配置

- 监听 `:8080`（可通过 `CADDY_PORT` 环境变量配置）
- `/api/*` 反向代理到 `127.0.0.1:8000`（300s 超时）
- `/static/*` 静态文件服务（JS/HTML 禁缓存）
- `/*` SPA 回退到 `index.html`
- 安全头：隐藏 Server、nosniff、same-origin

---

## 7. OBS 存储状态

### 7.1 桶信息

| 属性 | 值 |
|------|-----|
| 上传桶 | `video-transcode-upload` |
| 成品桶 | `video-transcode-done` |
| 区域 | `cn-south-1`（西南-贵阳一） |
| 端点 | `obs.cn-south-1.myhuaweicloud.com` |
| 创建时间 | 2026-11-13 |
| 存储类型 | standard |

### 7.2 目录结构

```
obs://video-transcode/
├── input/{upload_id}/{filename}     # 用户上传的源视频
├── output/{upload_id}/{filename}    # 转码结果
└── backup/                          # 备份文件
    ├── bukaopu-workshop-*.tar.gz    # 项目整包备份
    ├── bukaopu-runtime-*.tar.gz     # 运行时依赖包
    ├── ffmpeg-bundle.tar.gz         # FFmpeg 包
    ├── ffmpeg-n9.0-*.tar.xz         # FFmpeg 原始包
    ├── HDR_PIPELINE_PLAN.md         # HDR 方案文档
    ├── TECHNICAL_REPORT.md          # 技术报告
    └── yanlian-app-*.tar.gz         # 历史备份
```

### 7.3 当前存储统计

- input/ 目录：42 个子目录（42 次上传会话）
- output/ 目录：11 个子目录（11 次转码结果）
- backup/ 目录：14 个备份文件

---

## 8. 测试

### 8.1 测试文件

| 文件 | 内容 |
|------|------|
| `tests/test_api.py` | API 端点测试（TestClient） |
| `tests/test_planner.py` | LLM 计划解析测试 |
| `scripts/test_chunk_upload.sh` | 分块上传集成测试 |

### 8.2 运行测试

```bash
uv run pytest tests/ -v
```

---

## 9. 配置项

### 9.1 环境变量（`.env`）

| 变量 | 说明 | 默认值 |
|------|------|--------|
| `APP_TEAM_NAME` | 团队名称 | 不靠谱队 |
| `LLM_API_KEY` | MaaS API Key | 必填 |
| `LLM_BASE_URL` | MaaS 端点 | `https://api.modelarts-maas.com/openai/v1` |
| `LLM_MODEL` | 模型名 | `deepseek-v4.1-flash-1017` |
| `LLM_TIMEOUT_SECONDS` | LLM 超时 | 35 |
| `LLM_MAX_RETRIES` | LLM 重试次数 | 3 |
| `OBS_BUCKET` | OBS 桶名 | `video-transcode` |
| `OBS_REGION` | OBS 区域 | `cn-south-1` |
| `OBS_ENDPOINT` | OBS 端点 | `obs.cn-south-1.myhuaweicloud.com` |
| `OBS_AK` / `OBS_SK` | OBS 凭证 | 必填 |
| `OBS_TOKEN` | STS 临时 token | 可选 |
| `FFMPEG_PATH` | FFmpeg 路径 | `/usr/bin/ffmpeg` |
| `FFPROBE_PATH` | ffprobe 路径 | `/usr/bin/ffprobe` |
| `MAX_UPLOAD_MB` | 上传大小限制 | 100 |
| `UPLOAD_CHUNK_SIZE_MB` | 分块大小 | 5 |
| `ACCESS_TOKEN` | 访问口令 | 必填 |
| `MPC_MODE` | MPC 模式 | `simulation` |
| `MPC_REGION` | MPC 区域 | `cn-southwest-2` |
| `RATE_LIMIT_JOBS_PER_MINUTE` | 作业限流 | 10 |
| `STORE_TTL_SECONDS` | 存储 TTL | 3600 |
| `MAX_STORED_ITEMS` | 最大存储条目 | 100 |
| `PUBLIC_BASE_URL` | 公网基础 URL | 隧道 URL |
| `SMTP_*` | 邮件配置 | 可选 |

---

## 10. SSH 密钥

### 10.1 ed25519 密钥对

| 属性 | 值 |
|------|-----|
| 类型 | Ed25519 |
| 名称 | `bukaopu_ed25519` |
| 私钥路径 | `~/.ssh/bukaopu_ed25519` |
| 公钥路径 | `~/.ssh/bukaopu_ed25519.pub` |
| 注释 | `bukaopu@huaweicloud` |
| 用途 | 产品部署、Git 操作、服务器连接 |

---

## 11. 版本锁定策略

所有依赖在 `pyproject.toml` 中使用范围约束，`uv.lock` 锁定精确版本：

- Python：`.python-version` 锁定 `3.14.10`
- 后端依赖：`pyproject.toml` + `uv.lock`
- FFmpeg：静态构建 n9.0.2-57，不自动更新
- 前端：无依赖，无需锁定

---

## 12. 已知限制与未来计划

### 12.1 当前限制

- 上传记录存储在内存中，重启后丢失（OBS 中持久）
- STS token 需手动刷新（`refresh_obs_credentials()` 可自动）
- DevBridge 隧道可能过期，需 keepalive
- 沙箱空闲 1h 后自动关机（持久盘数据不丢）

### 12.2 未来计划

- 数据库持久化上传记录
- STS token 自动定时刷新
- 支持更多视频格式（MOV, MKV, AVI）
- 批量转码队列
- 转码进度 WebSocket 实时推送

---

## 13. 架构变更（双桶 + 短时签名自动删除）

> 变更日期：2026-11-15

- **双桶分离**：原始上传写入「上传桶」`video-transcode-upload`；转码/截图产物**仅在转码成功后**写入「成品桶」`video-transcode-done`。旧桶 `video-transcode` 保留用于历史与 backup/。
- **短时签名 + 过期即删**：对外签名链接均为短时（`SIGNED_URL_TTL_SECONDS`，默认 600s）；链接过期后后台调度线程立即删除对应 OBS 对象（源文件 + 产物），避免视频滞留（`AUTO_DELETE_AFTER_EXPIRY=1`）。
- **无内容审核（如实声明）**：本 Demo 未接入云端内容审核或人工审核，与隐私协议一致；「成品桶」门禁为「转码成功」，**不含内容审核**。
- **LLM**：目标为华为云 MaaS `deepseek-v4.1-flash-1017`，通过独立 key `MAAS_BUKAOPU_KEY`（便于分开统计）调用；**未配置该 key 时会回落到演示用 LongCat**。提交前须配置 `MAAS_BUKAOPU_KEY` 以与本文档 MaaS 口径一致。
