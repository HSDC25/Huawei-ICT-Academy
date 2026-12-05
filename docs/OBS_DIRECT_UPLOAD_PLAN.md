# OBS 直传直链改造计划书

> 版本：**v0.2（决策已确认）**　|　日期：2026-12-05
> 基线：`origin/main` @ `2462b21`（本地与远端一致，工作树干净）
> 状态：**代码改造已完成 3 个切片并通过测试**，真实桶/沙箱连通性待实测（见下）。
>
> **实施进度（2026-12-05）**：
> - ✅ 切片 1（commit `184b3f3`）：引入 `esdk-obs-python`，新增 `app/obs_sdk.py` 封装；下载改带 `response-content-disposition=attachment` 的 OBS 直链，前端直链放行，同源票据保留兼容。
> - ✅ 切片 2（commit `97883ae`）：上传改 OBS 多段直传 + complete HEAD 核验；前端 `putToObs` + `uploadFileChunked` 直传分支；元数据标 `probe_status=client`，转码仍重新 `probe_metadata`。
> - ✅ 切片 3（commit `0f9c7f1`）：新增 `POST /api/internal/jobs/{job_id}/callback`（HMAC + 时间窗 + nonce 去重 + 终态单向推进 + owner 不随回调）；沙箱侧 `_notify_transcode_callback` 在转码收尾调用。
> - ✅ 配套：`deploy/Caddyfile.129` 增加 `/api/internal/*` 路由（body 1MB）并纳入 `log_skip`；README 链路与能力表更新。
> - ⏳ 待实测（需凭证/环境）：真实桶的 attachment 行为、多段 PUT 的 CORS、沙箱出方向到 129 的连通性。
> - 测试：新增 `test_obs_sdk.py`（6）、`test_obs_direct_upload.py`（6）、`test_transcode_callback.py`（8）；全量 511 passed / 6 skipped，ruff 全过。
>
> **已确认决策（2026-12-05）**：
> 1. **转码留在沙箱 pod** —— 129 配置不够，不承担转码。因此必须新建"沙箱 → 129"的状态回传通道（见 3.3，这是本次新增的第二条链路）。
> 2. **129 允许开公网** —— 前端与 API 对外提供，配套落实 `deploy/Caddyfile.129` 的加固项。
> 3. **引入 OBS SDK（`esdk-obs-python`）** —— 多段上传签名与带 `response-content-disposition` 的下载签名都由官方 SDK 生成，不再依赖 `obsutil sign`。
> 4. 上传保留断点续传 → 走**多段上传**（第四节方案 B）。
> 5. OBS 桶 CORS 配置项由本计划给出，由您在桶管理侧执行（我无桶配置权限）。

---

## 一、为什么改

当前主链路的媒体流量**全部经过应用服务器中转**：

```text
上传：浏览器 → (隧道) → 沙箱 FastAPI 分片落盘 → 合并 → obsutil 上传 OBS
下载：浏览器 → (隧道) → 沙箱 /api/files/{token} → 从 OBS 拉回本地 tmp → FileResponse
```

由此带来三个问题：

1. **隧道成为单点瓶颈与故障源**。转码跑在沙箱 pod 里，浏览器到沙箱走 DevBridge 公网隧道；隧道配额/时长超限后，上传下载直接不可用。
2. **同一份媒体被搬运两次**。上传先进服务器磁盘再进 OBS；下载先从 OBS 拉回服务器再发给浏览器。2 GB 文件意味着 2 GB 上行 + 2 GB 下行的服务器流量，还占磁盘与内存。
3. **服务器带宽与并发被大文件吃掉**。`/api/files/{token}` 每命中一次就从 OBS 完整拉一遍对象（代码里已专门为此做了按 IP 的下载限流 SEC-02）。

**目标**：让媒体字节流**只在浏览器与 OBS 之间流动**，服务器只处理小 JSON（计划、状态、签发凭证）。

---

## 二、目标架构

```text
              ┌─────────────────────────────────────────┐
              │  129 中间机（Caddy + FastAPI，公网入口）  │
              │  · 托管前端静态页 /static、index.html     │
              │  · 签发 OBS 预签名 URL（上传/下载）       │
              │  · 计划 /api/plans、状态 /api/transcode   │
              │  · 上传完成核验 complete（HEAD 校验）     │
              └───────────────┬─────────────────────────┘
                              │ 仅小 JSON（不承载媒体字节）
        ┌─────────────────────┴──────────────────────┐
        │                                            │
   浏览器 JS                                    沙箱 pod（转码）
   · 直传 OBS（多段预签名 PUT）                · 从 OBS 拉源 → FFmpeg → 传回 OBS
   · 直链下载（带 attachment 的签名 URL）      · 完成后回调 129（出方向，不走隧道）
        │                                            │
        └──────────────► 华为云 OBS ◄────────────────┘
                     input/  output/  双桶隔离（不变）
```

**职责划分**：

| 角色 | 负责 | 不再负责 |
|---|---|---|
| 129（Caddy） | 前端静态托管、安全响应头、限流 | 媒体字节中转 |
| 129（FastAPI） | 签发预签名、计划、状态、上传核验、接收沙箱回调 | 分片落盘、文件合并、下载回源、**转码（配置不够）** |
| 沙箱 pod | FFmpeg 转码、产物回传 OBS、**完成后回调 129** | 对浏览器提供任何入站服务 |
| OBS | 媒体存储与传输（直传 + 直链） | — |

---

## 三、核心问题：两端如何互认"上传完成"与"下载就绪"

这是您点出的关键，本质是**把"文件到达了"这个事件的判定权交给谁**。当前架构里服务器因为经手了字节，所以天然知道；直传后服务器不经手字节，必须显式核验。

### 3.1 上传完成时间点 —— 前端声明 + 服务端核验

**不能让前端自己说"传完了"就算完**：那样任何人都能伪造一个 upload_id 指向别人或根本不存在的对象。

采用**声明 + 服务端 HEAD 核验**：

```text
1. POST /api/uploads/init
   服务端：校验类型/大小/配额 → 生成 upload_id + OBS 对象键
          input/{upload_id}/{filename}
   返回：upload_id + 预签名上传地址（或多段上传的各段地址）
   服务端此时记录 expected_size（声明大小，作为后续核验基准）

2. 浏览器把字节直接 PUT 到 OBS（不经过 129）

3. POST /api/uploads/{id}/complete
   服务端：
     a. 该 upload_id 属于当前会话主体（沿用现有归属校验）
     b. HEAD 该 OBS 对象：必须存在、Content-Length == expected_size
     c. 多段上传则先 CompleteMultipartUpload，再 HEAD
     d. 全部通过 → 状态置 ready，写 upload_records
   核验不通过 → 409，前端可重试（OBS 有秒级内的写入可见性，必要时短退避）

4. GET /api/uploads/{id}/status → ready（返回 media 元数据）
```

**时间点的权威定义**：以**服务端 complete 核验通过的那一刻**为准，而不是前端最后一片 PUT 成功的那一刻。这一点要写进代码注释与协议，避免日后两边理解不一致。

> 备选：OBS 事件通知（OBS → SMN → HTTP 回调到 129）。可以完全去掉 complete 调用，但引入 SMN 配置与回调鉴权，且事件到达有秒级延迟与乱序可能，需要额外幂等。**本期不建议**，complete + HEAD 已足够且可同步返回结果。

### 3.2 元数据从哪来（直传后服务器没有本地副本）

现状是"分片合并后服务端 ffprobe"，直传后服务器手里没有文件。

```text
上传阶段：浏览器用 <video> / <img> 读 duration / 宽高 / 大小（仅用于展示与耗时预估）
转码阶段：transcode() 已从 OBS 下载源文件后立即 probe_metadata(source_path)
         （transcode_service.py:2773）→ 服务端真实探测值覆盖客户端值
```

已核实：`transcode()` 在拉取源文件后**重新 ffprobe**，所以现有的"服务端元数据覆盖客户端值"防线在转码侧依然成立。需要补的是：**上传阶段不再把前端元数据当作权威值写入 upload_records 供后续安全判断使用**，而是标记为"未核验"，所有涉及配额/帧预算/时长的安全计算以转码时的 `probe_metadata` 为准。这是本次改造里**唯一的安全模型变化**，必须显式处理，不能顺手带过。

### 3.3 下载就绪时间点 —— 状态推进 + 前端轮询（不变）

```text
转码完成 → 产物上传 OBS → 生成带 attachment 的签名 URL → 状态置 succeeded
前端轮询 /api/transcode/{id}/status → 拿到签名 URL → 点击直接落盘
```

**时间点权威定义**：以转码执行体**写完产物并成功签名**为准，前端轮询只是发现机制。

**转码已确定留在沙箱**（129 配置不够）。因此新增一条**沙箱 → 129** 的状态回传通道。沙箱入方向走隧道（已超限），但**出方向不受隧道限制**，所以必须由沙箱主动推出，129 不能反向去拉沙箱。

**首选：沙箱回调 129（webhook）**

```text
沙箱转码完成/失败
  → POST https://129.204.17.193/api/internal/jobs/{job_id}/callback
     Body: { job_id, status, progress, result{...}, error?, ts, nonce }
     Header: X-Bukaopu-Timestamp / X-Bukaopu-Signature（HMAC-SHA256 签名）
  → 129 校验签名 + 时间窗 + nonce 去重 → 写入 _transcode_jobs[job_id]
  → 前端轮询 /api/transcode/{id}/status 拿到结果（与现状一致）
```

回调端点的设计要求：

| 项 | 要求 |
|---|---|
| 鉴权 | 共享密钥 `CALLBACK_SECRET`（129 与沙箱各自从环境变量读，不入库、不进 Git）；`HMAC-SHA256(secret, job_id + ts + nonce + body)`；常量时间比较（沿用 `app/security.py` 现有做法） |
| 防重放 | `ts` 偏差 >300s 拒绝；`nonce` 在 TTL 内去重（复用现有 `_remember` LRU） |
| 幂等 | 同一 `job_id` 重复回调直接 200 但不覆盖已有终态；只允许 queued/running → succeeded/failed 的单向推进 |
| 归属 | 回调只更新状态，不重新鉴权用户；`owner` 以 129 提交任务时记录为准，**不信回调里带的 owner** |
| 限额 | 该端点单独限流，且 Caddy 的 `/api/*` body 上限 128KB 对回调结果可能偏小（结果含逐帧链接数组），需为 `/api/internal/*` 单独设 1 MB |
| 日志 | 回调体含签名 URL，Caddy 的 `log_skip` 与脱敏规则要覆盖 `/api/internal/*` |

**兜底：写 OBS 状态文件 + 129 按需拉取**

若实测发现沙箱出方向也无法直连 129（例如沙箱出口有额外限制），退化为：
沙箱写 `output/{job_id}/status.json`，129 在前端轮询时按需拉取该文件。
代价是增加 OBS 请求量与秒级延迟，且要区分"文件不存在 = 还在跑"与"真失败"。**仅在回调不可用时启用**。

**实施第一步要实测的事**：沙箱能否 `curl https://129.204.17.193/api/health` 通。这决定走回调还是走 OBS 状态文件。

---

## 四、上传改造方案

| 方案 | 做法 | 优点 | 代价 |
|---|---|---|---|
| **A. 单预签名 PUT 整传** | 一次签发一个 PUT URL，前端整文件上传 | 改动最小，前端现有 for 循环可退化为单次 | 无断点续传；2 GB 大文件弱网体验差；进度只能靠 XHR upload.onprogress |
| **B. OBS 多段上传（推荐）** | InitiateMultipartUpload → 每段一个预签名 PUT → CompleteMultipartUpload | 与现有分片模型一一对应；保留断点续传与单片重试；片大小可沿用 2 MB 或提到 8 MB | 需要签发 N 个段的 URL（或前端按需逐个申请）；要完成多段合并调用 |

**推荐 B**，理由：现有前端已经是"分片 + 单片重试 3 次"的模型（`main.js:61-106`），改成多段上传后交互与可靠性不变，只是 PUT 的目标从 129 换成 OBS。

分片大小建议从 2 MB 提到 **8 MB**：OBS 多段最少 100 KB、单段上限 5 GB，段数上限 10000。2 GB / 8 MB = 250 段，签发与管理都轻松；2 MB 则是 1000 段，预签名签发次数偏多。

**签名方式选择**：当前用 `obsutil sign`（`obs.py:243-256`），它只能签**下载**用途的基础 URL，且不支持多段上传所需的 `uploadId`、段号等参数。因此上传侧需要改用 **OBS SDK（`esdk-obs-python`）** 或自行实现 V2 签名。这是新增依赖，见待确认 Q3。

---

## 五、下载改造方案

**核心障碍**（现有代码注释已写明）：OBS 签名 URL 是跨域链接，`<a download>` 在跨域时会被浏览器忽略，点击变成页面跳转而不是存盘——这正是当初要做 `/api/files/{token}` 同源票据的原因。

有三条出路：

| 方案 | 做法 | 评价 |
|---|---|---|
| **A. 签名 URL 带 `response-content-disposition=attachment`（推荐）** | 签发 GET URL 时把 `attachment; filename*=UTF-8''…` 编进该响应头参数，浏览器收到后强制存盘 | 最干净：浏览器原生下载、不占内存、支持大文件、文件名正确。**前提：该参数必须纳入签名**，`obsutil sign` 不支持，需要 OBS SDK 或自实现签名 |
| B. 前端流式写盘 | File System Access API（`showSaveFilePicker`）+ ReadableStream 边下边写 | 无需改签名，但 Safari/Firefox 不支持，需降级；多一层前端复杂度 |
| C. 保留 blob | fetch → blob → objectURL | 现有代码已踩过坑：大文件占内存、部分环境静默失败（`download.js` 注释）。**不建议** |

**推荐 A**。改造后 `/api/files/{token}` 可以保留为兼容路径（旧链接不报错），但前端默认走 OBS 直链。这样还能顺带解决 SEC-02 那个"同源下载放大带宽"的限流负担——下载流量不再经过 129。

**需要实测验证的点**：OBS 是否接受 `response-content-disposition` 参与 V2 签名并正确返回 `Content-Disposition: attachment`。这是方案 A 成立的前提，列入实施第一步的技术验证项。

---

## 六、配套改动清单（预估）

| 层 | 改动 |
|---|---|
| `app/obs.py` | 新增预签名上传（单段/多段）、带 `response-content-disposition` 的下载签名；保留 obsutil 用于管理操作（删对象、桶用量统计） |
| `app/main.py` | `init` 改为签发预签名；`complete` 改为 HEAD 核验而非本地合并；`status` 不变；`/api/files/{token}` 保留兼容；`uploads/content` 预览签名不变 |
| 前端 `main.js` | 分片 PUT 改为打 OBS；进度回调改读 OBS 的返回；`complete` 语义不变 |
| 前端 `download.js` | 默认识别带 attachment 的 OBS 直链直接放行，不再 probe + blob |
| 前端 `media.js` | 上传阶段补 `<video>`/`<img>` 元数据读取（现状部分已有，需对齐字段） |
| `deploy/Caddyfile.129` | 129 只托管静态 + 小 JSON API；`/api/uploads*` 的 8 MB body 限制可以大幅下调（媒体不再经过它） |
| CSP | 现有 `connect-src 'self' https://*.myhuaweicloud.com`、`img-src`/`media-src` 已含 OBS 域，预计无需改动，但需实测 PUT 是否被拦 |
| OBS 桶 CORS | **必须配置**：允许 `https://129.204.17.193` 的 PUT/GET/HEAD/POST，`ExposeHeaders` 至少含 `ETag`、`Content-Length`、`x-obs-*` |
| 协议文案 | `privacy.html` / `terms.html` 中"上传至 OBS""经 Caddy 反代"等描述需要按新链路核对修订（数据流向变了，协议要跟着改） |

---

## 七、分阶段实施

| 阶段 | 内容 | 验收 |
|---|---|---|
| **P0 技术验证** | 用 OBS SDK 签出带 `response-content-disposition` 的 GET URL，实测浏览器能否强制存盘；签出多段上传 URL，实测 PUT 是否被 CORS/CSP 放行 | 两项实测通过才继续 |
| **P1 下载直链** | 下载先切到 OBS 直链（不动上传），保留同源票据兜底 | 大文件能落盘、文件名正确、129 下载流量归零 |
| **P2 上传直传** | 多段上传 + complete 核验；元数据权威性交还给转码时 `probe_metadata` | 弱网重试、伪造 upload_id 被 409 拒绝 |
| **P3 部署切换** | 前端静态托管到 129；沙箱退出上传下载路径 | 隧道不再承载媒体流量 |
| **P4 收尾** | 协议文案修订、文档更新、旧端点标注废弃、测试补齐 | 全量 pytest + ruff 通过 |

**回滚**：每个阶段都保留旧路径开关（环境变量），OBS 直传出问题时可一键切回同源中转。前端版本号按既有门禁递增。

---

## 八、决策记录

| 编号 | 问题 | 结论 |
|---|---|---|
| Q1 | 转码在哪里跑 | **留在沙箱 pod**（129 配置不够）→ 新增沙箱→129 回调通道，见 3.3 |
| Q2 | 129 是否开公网 | **允许开公网**，配套落实 Caddy 加固配置 |
| Q3 | 签名实现方式 | **引入 OBS SDK（`esdk-obs-python`）**，不再用 `obsutil sign` 签业务 URL |
| Q4 | 是否保留断点续传 | **保留** → 走多段上传（方案 B），片大小建议 2 MB → 8 MB |
| Q5 | OBS 桶 CORS 谁配 | 本计划给出配置项，由您在桶管理侧执行（我无桶配置权限） |

**仍需在实施时实测确认（不阻塞计划，阻塞上线）**：

1. 沙箱出方向能否直连 `https://129.204.17.193`（决定走回调还是 OBS 状态文件）。
2. OBS 是否接受 `response-content-disposition` 参与签名并正确返回 `Content-Disposition: attachment`（下载方案 A 成立的前提）。
3. OBS 桶 CORS 放行后，浏览器多段 PUT 是否被 CSP 的 `connect-src` 放行。

---

## 九、风险

1. **元数据权威窗口**：直传后、转码前，服务端只有客户端自报的元数据。若配额闸/帧预算在这段窗口内用了未核验值，可能被绕过。必须在转码入口以 `probe_metadata` 重算（现状已具备，改造时不得弱化）。
2. **预签名 URL 泄露即越权**：持有 URL 就能读写对应对象。必须短时（上传建议 ≤15 分钟，下载沿用 1 小时）、绑定单个对象键、记录签发日志、不进访问日志（Caddy 已有 `log_skip` 规则，要扩展到新路径）。
3. **CORS 配错会导致全站上传失败**，且报错只在浏览器控制台。P0 必须先验证。
4. **OBS 直链绕过了服务端下载限流**：流量不再经过 129，现有按 IP 的下载限流失效，需要改为"限制签名签发频率"而不是"限制下载频率"。

---

## 附录 A：OBS 桶 CORS 配置项（Q5，由您在桶管理侧执行）

浏览器直传/直链是**跨域**请求（页面源 `https://129.204.17.193` → `https://<bucket>.obs.cn-south-1.myhuaweicloud.com`），必须在**上传桶与成品桶**上都配置 CORS，否则浏览器会在预检（OPTIONS）阶段就拦截。

```xml
<CORSConfiguration>
  <CORSRule>
    <AllowedOrigin>https://129.204.17.193</AllowedOrigin>
    <AllowedMethod>PUT</AllowedMethod>
    <AllowedMethod>GET</AllowedMethod>
    <AllowedMethod>HEAD</AllowedMethod>
    <AllowedMethod>POST</AllowedMethod>
    <AllowedHeader>*</AllowedHeader>
    <ExposeHeader>ETag</ExposeHeader>
    <ExposeHeader>Content-Length</ExposeHeader>
    <ExposeHeader>x-obs-uploadId</ExposeHeader>
    <ExposeHeader>x-obs-request-id</ExposeHeader>
    <MaxAgeSeconds>3000</MaxAgeSeconds>
  </CORSRule>
</CORSConfiguration>
```

要点：
- `AllowedOrigin` 必须精确写成页面的源（含 `https://` 与 IP，不含路径），不要用 `*`——签名 URL 虽然本身有鉴权，但放开所有源会扩大泄露面。
- 多段上传的"段号 + ETag"需要在 `complete` 时回传，所以 `ETag` 必须在 `ExposeHeader` 里，否则前端读不到。
- 若后续换域名，把域名加进 `AllowedOrigin`（可配多条 CORSRule）。

## 附录 B：本次改造的验收口径

- 上传 2 GB 文件，129 的网卡上行/下行不再出现等量媒体流量（媒体只走 OBS）。
- 伪造 `upload_id` 调 `complete` → 409/404；OBS 上对象大小与声明不符 → 409。
- 大文件点击下载直接落盘，文件名正确，不经过 `/api/files/{token}`。
- 沙箱转码完成后，129 上 `/api/transcode/{id}/status` 在前端轮询下能拿到终态（回调或状态文件）。
- 全量 `uv run pytest -q` 与 `uvx ruff@0.14.4 check .` 通过；新增测试覆盖 complete 核验与回调鉴权。
