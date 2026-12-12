# 技术报告：靠谱的不靠谱工坊 — 服务端媒体处理系统

> 文档口径：2026-11-29（`main` @ `4570f5a`）。本报告描述**当前代码实际实现**；
> 早期 v0.3.0 版本中的「浏览器 ffmpeg.wasm / DevBridge 隧道 / 模拟执行」等内容已过时，历史可在 Git 中查阅。

---

## 1. 项目概述

### 1.1 定位

面向第十一届华为 ICT 大赛创新赛的媒体处理 Demo。用户用一句中文描述目标（压缩到指定体积、加水印、截封面、剪精彩片段、换格式等），系统完成：

```text
自然语言 → 受约束 JSON 计划 → 服务端真实 FFmpeg + OBS → 可下载产物 + 执行报告
```

核心原则：**模型只负责提意图，服务端负责信任边界**。所有参数都经过白名单、类型、范围、归属与配额校验后才能落到媒体任务。

### 1.2 与早期版本的差别

| 早期版本（浏览器/模拟） | 当前版本 |
|---|---|
| ffmpeg.wasm 在浏览器转码，大文件受限 | 服务端 FFmpeg n9.0.2，流式分片上传，单文件上限 2GB |
| 只生成 MPC 请求预览、指标为估算 | 真实转码/水印/截帧/裁剪/GIF，产物入 OBS 并可下载 |
| 无 HDR / 无水印 | HDR 原样保留、DV 元数据保留、四类水印 + 多变体打包 |
| 无鉴权/无隔离 | 会话 token、对象归属、限流、并发闸、签名票据、日志脱敏 |

早期 `/api/jobs` + `executor.py` + `mpc.py` 仍保留为兼容演示接口，输出明确标注 `mode="simulation"`，**不参与主链路、不产生真实云调用**。

---

## 2. 系统架构

### 2.1 部署拓扑（当前）

```text
用户浏览器
    │ HTTPS（Caddy :8080 / 域名自动证书 / IP 短时证书）
    ▼
Caddy 2.11 ── /api/* 反代 127.0.0.1:8000
            ├─ /static/* 静态直出（JS/CSS/字体/图标）
            └─ 其他 → SPA 回退 index.html
                    │
                    ▼
              FastAPI + Uvicorn（单 worker）
                    │
        ┌───────────┼────────────┬─────────────┐
        ▼           ▼            ▼             ▼
   Planner/LLM   FFmpeg/ffprobe  obsutil CLI   MaaS/OpenAI 兼容接口
   （规则兜底）   （本地转码）     （OBS 双桶）   （规划 + 视觉识别）
```

本地开发可绕过 Caddy 直连 `http://127.0.0.1:8000`。129 中间机使用 `deploy/Caddyfile.129`（IP 直连 HTTPS、请求体限制、敏感路径拦截、日志脱敏、CSP）。**公网服务默认关闭**。

### 2.2 请求流转

**上传**：`init`（预算预留 + OBS 凭证预检）→ 2MB 分片 `PUT` → `complete` → 后台 ffprobe + OBS 上传 → 前端轮询到 `ready`。

**计划**：LLM/规则引擎产出原始计划 → `planner.normalize_plan()` 工具白名单、参数钳制、水印去重 → `plan_id`。

**执行**：`POST /api/transcode` 复校验（服务端元数据覆盖客户端值、计划与素材绑定、水印素材鉴权）→ 幂等指纹 → 并发闸 → 后台线程调 `transcode()`。

**下载**：结果 OBS 键换成同源 `/api/files/{token}` 票据链接；票据与 `DOWNLOAD_TTL_SECONDS`/`STORE_TTL_SECONDS`/`SIGNED_URL_TTL_SECONDS` 取最小有效期。

---

## 3. 技术栈与代码结构

### 3.1 运行环境

| 组件 | 版本/说明 |
|---|---|
| OS | 本机 Windows / 129 为 Ubuntu 22.04 x86_64 / 生产 ARM64 |
| Python | 3.14.10，uv 0.13+ 管理，本机虚拟环境 `.venv`（脚本默认 `.uv-venv`） |
| FFmpeg | n9.0.2 GPL static（129 在 `/usr/local/bin`，ARM 机用各自 arm64 构建） |
| Caddy | 2.11 |
| obsutil | 5.8.9（CLI 封装，非 SDK） |
| 前端 | 原生 HTML/CSS/ES Modules，无 npm、无打包器 |

### 3.2 后端模块

| 文件 | 职责 |
|---|---|
| `run.py` | 配置日志 + 启动 Uvicorn（`HOST=127.0.0.1`, `PORT=8000`, `RELOAD=1` 默认） |
| `app/main.py` | 应用主体（~2130 行）：中间件、鉴权、限流、全部路由、任务状态、下载票据 |
| `app/config.py` | 冻结 dataclass `Settings`，集中解析所有环境变量与默认值 |
| `app/models.py` | Pydantic 契约；`IMAGE_OUTPUT_FORMATS`、`VIDEO_OUTPUT_FORMATS`、`normalize_target_format()` |
| `app/planner.py` | 工具白名单（`ALLOWED_TOOLS`）、参数钳制、水印规则、`plan_fingerprint()` |
| `app/fallback.py` | 中文规则引擎：体积/时间窗/截帧模式/水印样式/格式转换/GIF/音频等意图 |
| `app/llm.py` | MaaS OpenAI 兼容客户端；注入检测、指数退避、预算、视觉精彩片段识别 |
| `app/transcode_service.py` | 执行核心（~3472 行）：FFmpeg 参数、HDR、水印、截帧、配额投影、报告 |
| `app/obs.py` | obsutil 上传/下载/签名/删除/容量统计；STS 凭据自愈；过期删除队列 |
| `app/security.py` | HMAC 签名、scoped token（purpose 分离 + jti 吊销）、滑动窗口限流 |
| `app/invisible_wm.py` | DWT-DCT 盲水印（护画质/抗压缩两档） |
| `app/mp4_tracks.py` / `app/dv_meta.py` | 字节级搬运 `mett/mebx` 数据轨、补 Dolby Vision `dvvC` 盒 |
| `app/executor.py` / `app/mpc.py` | 遗留模拟执行与请求预览（仅 `/api/jobs`） |
| `app/store.py` / `app/logging_utils.py` | 示例素材与 ffprobe；统一日志与脱敏 |

### 3.3 前端模块

`static/index.html` 单页应用，分 Hero / Composer / Workspace / Result / System / Footer 六区；`static/js/` 下 `core.js`（状态与主题）、`api.js`（401 重试）、`access.js`（口令对话框）、`main.js`（上传与编排）、`render.js`（时间线与结果）、`media.js`（预览与截帧 ZIP）、`player.js`（自建播放器）、`transcode.js`（提交/轮询/结果适配）、`download.js`（同源票据与 blob 下载）、`boot-guard.js` / `theme-switch.js`。三套主题（lime/porcelain/teal），5 个法务页，全中文硬编码，无 i18n。

---

## 4. API 概览

| 分组 | 路由 | 说明 |
|---|---|---|
| 会话 | `POST /api/session`、`POST /api/session/logout` | 口令/票据换独立 session token；吊销 |
| 健康 | `GET /api/health`、`GET /api/health/llm` | 状态与 LLM 探活（后者需口令） |
| 上传 | `POST /api/uploads/init`、`PUT /api/uploads/{id}/chunks/{i}`、`POST /api/uploads/{id}/complete`、`GET /api/uploads/{id}/status` | 分片上传主链路 |
| 兼容上传 | `POST /api/uploads`、`GET /api/uploads/{id}/content` | 整文件直传与预览 |
| 计划 | `POST /api/plans`、`GET /api/plans/{id}/plan`、`POST /api/estimate` | 计划生成/下载/耗时预估 |
| 媒体 | `POST /api/image/resize`、`POST /api/media/gif`、`POST /api/media/gif/frames`、`POST /api/media/clip`、`POST /api/media/highlight`、`GET /api/media/sample` | 同步端点（有并发闸） |
| 执行 | `POST /api/transcode/preflight`、`POST /api/transcode`、`GET /api/transcode/{id}/status` | 预检、提交、轮询 |
| 下载 | `GET /api/files/{token}`、`GET /api/results/{id}/download` | 同源票据 / OBS 签名 URL |
| 兼容演示 | `POST /api/jobs`、`GET /api/jobs/{id}`、`GET /api/jobs/{id}/plan` | 模拟执行，不用于生产 |
| 页面 | `GET /`、`GET /{page}.html`、`GET /robots.txt` | SPA + 法务页白名单 |

`/api/docs`、`/api/redoc`、`/api/openapi.json` 已在 FastAPI 层关闭；Caddy 强化配置额外返回 404。

---

## 5. 核心执行链路

### 5.1 上传与计划

1. `init`：校验 MIME/扩展名、预留全局字节预算、检查磁盘最低剩余与 OBS 凭证（`OBS_ACCESS_PRECHECK`）。
2. 分片：2MB/片，同素材并发上限 4，超限立刻 413；`complete` 后由有界线程池做 ffprobe + OBS 上传。
3. 计划：命中 clip/highlight/GIF/frames/resize 意图直接走规则引擎，否则调 LLM；失败降级规则引擎。
4. `planner.normalize_plan()`：工具白名单、数值 clamp、水印去重（上限 7）、按 prompt 二次校正样式、补 `video.inspect`/`report`。

### 5.2 转码主流水线（`transcode_service.py`）

```text
下载源（上传桶）
 → ffprobe 元数据复检（覆盖客户端值）
 → OBS 配额投影（真实编码采样 3 帧，HDR 时 JXL+JPG 合计，×1.2 冗余）
 → 水印素材准备（文字/图片/斜纹/隐形）
 → 裁剪 / 精彩片段 / GIF / 逐帧 / 缩放 / 音频，各自独立产物
 → 视频编码（HDR 走 libx265 yuv420p10le 保色彩标签；纯换容器 -c copy）
 → Dolby Vision RPU 注入 + dvvC 补盒 + mett 数据轨搬运
 → 截帧（HDR 可产 JXL 主文件 + SDR JPG 兜底）
 → 上传成品桶 → 短时签名 + 过期删除调度 → 报告与 ZIP
```

任务级 `TRANSCODE_MAX_SECONDS`（默认 7200s）墙钟预算在各阶段检查；逐帧预算按磁盘 60% + 内存低位保护动态折算。

### 5.3 状态与持久化

| 层 | 内容 |
|---|---|
| 进程内存 `OrderedDict` | 上传记录、计划、任务、幂等指纹、下载票据、会话、限流窗口（真 LRU + TTL） |
| 本地磁盘 | `data/session-state.json`（会话/吊销/票据，原子写 0600）；`data/obs-home/pending-deletes.json`（待删队列）；`data/uploads/`（临时分片） |
| OBS 双桶 | 上传桶 `input/{upload_id}/{filename}`；成品桶 `output/{fingerprint[:8]}/...` 与 `done/{upload_id}/{operation-digest}/...` |

**单实例约束**：状态不共享，重启后任务与票据失效；不要起多 worker。

---

## 6. 水印引擎

### 6.1 四类样式

| style | 实现 | 素材 |
|---|---|---|
| `text` | 生成透明底中文 TTF PNG → overlay；滚动走 drawtext 动态 x | 无 |
| `image` | OBS 下载用户素材 → `format=rgba` + 等比缩放 → overlay | 上传 PNG/JPG/WEBP（≤32MB） |
| `tiled` | 旋转文案后 `loop` + `tile` 平铺整幅；线条压到 80/255 当底纹，透明度默认 0.22 | 无 |
| `invisible` / `invisible_robust` | `blind-watermark` DWT-DCT 盲水印（不走 FFmpeg）；视频跳过并告警 | 无 |

### 6.2 隐形水印两档

载荷定长 12 字节（≤10 字节文案 + CRC8），量化 LL 子带块 DCT 中频系数。

| 档位 | style | 嵌法 | 最大像素差 | PSNR | 抗 JPEG q:v8 下限 |
|---|---|---|---|---|---|
| 护画质（默认） | `invisible` | 仅保留嵌入后的 Y，色度回填原图（亮度差等量加到三通道） | 7 | 45.9 dB | 1600×900 |
| 抗压缩 | `invisible_robust` | Y/U/V 三通道全嵌，投票数 ×3 | 16 | 39.4 dB | 640×360 |

`_keep_luma` 不能走 BGR→YUV→换 UV→YUV→BGR（8-bit 色度 128 偏移会裁掉灰阶，实测 PSNR 39.6→26.9 dB）。提取侧同时算 `luma` 与 `all3` 投票，CRC 先过者为准。中文路径通过 monkey-patch `cv2.imread/imwrite` + 全局 RLock 解决。

口径边界：**不宣称防篡改/可追溯/抗裁剪**；强裁剪与极端压缩会丢失。

### 6.3 多变体打包

一份计划允许最多 7 个 watermark 步骤（四角 4 + 斜纹 1 + 隐形两档 2），**每张图从源图重新开始、只叠一种样式**，文件名带变体标签，第一张为主产物，其余登记为产物并统一进 `local.bundle`/`mpc.bundle` ZIP。斜纹几何按 1080p 基准等比放大（4096² 上间距 24→91px、线宽 3→11px），避免缩略后看不见；文案为空时回落默认文字（否则底纹会亮 5 倍且没字）。视频源只叠第一层并如实告警。

---

## 7. HDR 与色彩保真

### 7.1 探测

`ffprobe` 读色彩标签（`smpte2084` = PQ/HDR10，`arib-std-b67` = HLG），并按**帧级 side_data** 判定 HDR Vivid（CUVA 005.1）。判据为「容器标签 → 帧级 side_data → 码流 SEI」三层，不能只看 HLG 标签或文件名。

### 7.2 主视频链路：三条铁律（默认 `preserve_hdr=1`）

1. 不做 tone mapping / zscale / scale / format 滤镜；
2. 不降位深：`libx265` + 显式 `yuv420p10le`；
3. 不改色彩标签：`color_primaries`/`color_trc`/`colorspace` 从 ffprobe 原样复制，`-fps_mode passthrough` 对齐 VFR。

转码后再次 ffprobe 断言 `pix_fmt` 与三个色彩字段与源一致，不一致则任务失败，**不静默产出 SDR**。

仅在用户明确要求 SDR/兼容普通设备时走 tone map：`zscale(tin=arib-std-b67, pin=bt2020, t=linear, npl=150) → format=gbrpf32le → tonemap=mobius:param=0.3:desat=0 → zscale(p=bt709...)`（旧 `hable:desat=2` + `npl=600` 会把画面压暗约 60%）。

### 7.3 Dolby Vision 与数据轨

- `dv_meta.py`：给 MP4/MOV 补 24 字节 `dvvC` 配置盒，同步 stsd→moov box size，必要时平移 `stco/co64`；只处理 32-bit box size，遇 64-bit/压缩 moov 放弃并告警。
- `mp4_tracks.py`：字节级搬运 `mett/mebx`（手机 EIS 防抖元数据），解析 `stsz/stsc/stco` 重建 trak 并平移 chunk offset；峰值内存约 2× 文件大小，>2GB 或 MKV 输出跳过。

### 7.4 截帧

默认 SDR JPG（tone map 到 BT.709，长边 1920，`hqdn3d` 温和降噪），`complete` 模式硬上限 300 帧。用户明确要 HDR 时，少量截图每帧独立编码 AVIF + JXL（前端 `<picture>` 自动选），批量逐帧用 16-bit JXL 序列。静态图不承载逐帧 CUVA 动态元数据，重编码同样会丢该层——保的是 HDR 基础层 + 静态元数据。

---

## 8. 安全与资源治理

### 8.1 访问控制

- `ACCESS_TOKEN` 是集体口令，默认只能在 `/api/session` 换每人独立 session token（`ALLOW_SHARED_ACCESS_TOKEN=0`）；`DOWNLOAD_SECRET` 独立签名，禁止相同；两者皆空且未显式 `ALLOW_INSECURE_ACCESS=1` 时启动直接失败。
- scoped token 格式 `expires.jti.signature`，purpose 分离（login/session），jti 纳入 HMAC 可按 jti 吊销；一次性登录票据落盘防重启复用。
- 归属隔离：请求主体优先 session jti，不匹配一律 404（不暴露存在性）；水印素材单独鉴权。
- 幂等：`plan_fingerprint(upload_id, normalized_plan)`；客户端 `Idempotency-Key` 必须绑定「主体+素材+计划」。

### 8.2 限流与并发闸

- `SlidingWindowLimiter` 按用途+IP 分桶：assets 180/min、plans 12/min、jobs 6/min、downloads 30/min；仅 `TRUST_PROXY_HEADERS=1` 时相信 `X-Real-IP`。
- `_MEDIA_SEM` / `_TRANSCODE_SEM` 默认各 2，取不到直接 429 + `Retry-After`，**不排队**（避免前端轮询一个永远不动的 queued）。
- 上传全局字节预算、磁盘最低剩余、任务墙钟预算、OBS 桶容量闸（20GB 容量 / 10GB 拦截）共同兜底。

### 8.3 输出与日志

安全头中间件（CSP/nosniff/Referrer-Policy/X-Frame-Options，`/api/` 加 `no-store`）；`sanitize()` 脱敏签名与密钥；`public_error()` 只回错误码；报告剔除临时凭证；Caddy 日志删除认证头并跳过签名路径。

### 8.4 已知工程缺口

- `_sweep_transcode_jobs()` 已定义但**没有调用点**，废弃任务记录只在被轮询且超 TTL 时才删，存在内存驻留。
- 状态全在进程内存；`/api/jobs` 模拟链路与真实链路并存，易被误读。
- 部分降级是刻意 fail-open（OBS 容量探测失败放行、水印素材失败跳过但任务仍成功并告警）。

---

## 9. 配置要点

完整清单见 `.env.example`。关键项：

| 类别 | 变量 |
|---|---|
| 应用 | `APP_NAME`、`APP_TEAM_NAME`、`HOST`、`PORT`、`RELOAD`、`TRUST_PROXY_HEADERS` |
| LLM | `MAAS_BUKAOPU_KEY`（优先）、`LLM_API_KEY`/`MAAS_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`、`LLM_TIMEOUT_SECONDS`、`LLM_MAX_RETRIES` |
| 安全 | `ACCESS_TOKEN`、`DOWNLOAD_SECRET`、`ALLOW_SHARED_ACCESS_TOKEN`、`ALLOW_INSECURE_ACCESS`、`ALLOW_INSECURE_DOWNLOADS`、`DOWNLOAD_TTL_SECONDS`、`SESSION_TTL_SECONDS` |
| 上传 | `MAX_UPLOAD_MB`(2048)、`IMAGE_MAX_MB`(32)、`UPLOAD_CHUNK_SIZE_MB`(2)、`UPLOAD_TOTAL_MAX_MB`(20480)、`UPLOAD_MIN_FREE_MB`(5120)、`OBS_ACCESS_PRECHECK` |
| OBS | `OBS_BUCKET_UPLOAD`、`OBS_BUCKET_DONE`、`OBS_AK`/`OBS_SK`/`OBS_TOKEN`、`OBS_REGION`、`SIGNED_URL_TTL_SECONDS`(3600)、`AUTO_DELETE_AFTER_EXPIRY` |
| 执行 | `FFMPEG_PATH`/`FFPROBE_PATH`、`TRANSCODE_CONCURRENCY`(2)、`MEDIA_CONCURRENCY`(2)、`TRANSCODE_MAX_SECONDS`(7200)、`PRESERVE_HDR`(1)、`AVIFENC_PATH`、`DOVI_TOOL_PATH` |
| 限流 | `RATE_LIMIT_PLANS_PER_MINUTE`(12)、`RATE_LIMIT_JOBS_PER_MINUTE`(6)、`RATE_LIMIT_UPLOADS_PER_MINUTE`(180)、`RATE_LIMIT_DOWNLOADS_PER_MINUTE`(30)、`STORE_TTL_SECONDS`(3600) |

---

## 10. 测试与工程保障

```powershell
uv sync --frozen
uv run pytest -q
uvx ruff@0.14.4 check .
```

- 2026-11-30 收集 **397 条用例**；转码、逐帧、GIF、水印（DWT-DCT 往返提取）、HDR 探测等直接调用真实 FFmpeg，不以 mock 替代。
- 少数用例因缺少未入库的大文件样本条件跳过。
- 本机 TeamCity 2026.2.2 构建配置「本地测试 (pytest)」：`uv sync --frozen` → `uv run pytest -q`，手动触发、不挂 VCS 根，重建脚本 `ci/teamcity_setup.ps1`。它是本机自托管门禁，不含覆盖率统计与从零环境安装验证。
- Ruff 门禁口径：安全（S）+ bugbear（B）+ pyflakes（F）+ 语法错误（E9），已人工核实项为白名单忽略。

---

## 11. 已知限制与后续方向

1. **文档与代码漂移**：本文件与 README 已按当前代码更新；`docs/UPDATE_NOTES.md` 是逐轮变更日志，其中早期条目的口径以本文档为准。
2. **部署模板**：已于 2026-12-01 统一为 `deploy/bukaopu.service`（`User=Group=ubuntu` + `/home/ubuntu/bukaopu`）+ `deploy/Caddyfile.129`（静态根 `/home/ubuntu/bukaopu/static`），与 129 中间机实际目录一致；旧 `deploy/yanlian.service` 已删除，fail2ban 的 jail/filter/日志路径同步统一为 `bukaopu`。改动仅限模板，未触碰服务器现网配置，启用前需在目标机验证并 reload。
3. **状态治理**：单实例、重启丢任务；需要多实例时应引入共享存储并迁移票据/幂等/限流。
4. **前端体验**：转码不可取消、无断点续传、刷新丢状态、GIF 合成无进度、无 i18n。
5. **资源与边界**：OBS 容量探测失败 fail-open；数据轨/DV 补盒失败仅告警；多 worker 不可用；公网默认关闭。
6. **安全自证**：已完成多轮红蓝对抗与代码审计（见 `docs/` 审计报告），但仍无内容审核，且精彩片段识别会把画面帧发给视觉模型，需在对外材料中如实说明。
