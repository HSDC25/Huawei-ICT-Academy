# 更新说明 · 2026-11-15

本轮围绕 **OBS 双桶隔离、短时签名过期即删、LLM 切换华为云 MaaS、安全漏洞修复** 做了一次集中改造。下面是逐项说明与运维注意事项。

## 1. OBS 双桶隔离
- 新增两个桶（区域 `cn-south-1`，multi-az，private，standard）：
  - `video-transcode-upload`：存放**原始上传** `input/{upload_id}/...`
  - `video-transcode-done`：**只存放转码成功后的产物** `output/{upload_id}/...`（视频、截图、ZIP）
- 旧桶 `video-transcode` 保留（历史数据与 `backup/` 不动）。
- 门禁：产物**仅在转码成功后**写入 `done` 桶；转码失败不会进入成品桶。
- 相关环境变量：`OBS_BUCKET_UPLOAD`、`OBS_BUCKET_DONE`（未设置时回退到 `OBS_BUCKET`）。

## 2. 短时签名 + 过期立即删除
- 所有对外签名链接为**短时**：`SIGNED_URL_TTL_SECONDS`（默认 **3600s = 1 小时**，与页面/协议承诺一致；obsutil 要求 ≥60s）。2026-11-24 更正：早期文档写 600s，与"1 小时有效"的承诺不符，若照旧文档在 `.env` 里写死 600 会让对象 10 分钟就被删，务必检查线上 env。
- 链接过期后，后台调度线程会**立即删除对应 OBS 对象**（源文件 + 产物），避免视频长期滞留。
- 开关：`AUTO_DELETE_AFTER_EXPIRY=1`（默认开）。
- 实现：`app/obs.py` 的 `sign_url_autodelete()` / `schedule_delete()`（daemon 线程 + 最小堆调度）。

## 3. LLM 切换华为云 MaaS（独立 key，便于统计）
- 新增优先配置：`MAAS_BUKAOPU_KEY`（在 MaaS 控制台**新建**的独立 API Key，勿复用旧 key）。
- 生效顺序：`MAAS_BUKAOPU_KEY` 存在 → 用华为云 MaaS（`MAAS_BUKAOPU_BASE_URL` / `MAAS_BUKAOPU_MODEL`，默认 `https://api.modelarts-maas.com/openai/v1` / `deepseek-v4.1-flash-1017`）；否则回退到原有 `LLM_*`（演示用 LongCat）。
- **提交前必须配置 `MAAS_BUKAOPU_KEY`**，否则运行的是 LongCat，与本仓库文档的 MaaS 口径不一致（红线：代码与材料须一致）。

## 4. 安全漏洞修复
- **上传路径遍历**：单文件上传文件名改为 `Path(file.filename).name`，杜绝 `../` 越权写盘。
- **整文件入内存 DoS**：单文件上传改为**流式写入**（1MB/块）并在超过上限时中止清理；`MAX_UPLOAD_MB` 现为 2048（2GB，支持大文件；曾短暂降为 200 保护内存，已按需求恢复）。
- **限流覆盖**：中间件限流扩展到 `POST/PUT /api/uploads*`（其中分块 `PUT .../chunks/N` 不参与限流，避免大文件误伤）。`/api/session` 走一次性票据校验（票据本身即凭证），不参与口令/限流集合。
- **水印位置 Bug**：位置判断改为大小写无关（`bottom-right` 等也能正确落到右下角）。
- 仍建议后续处理：认证 token 不绑用户/无吊销、`TRUST_PROXY_HEADERS` 下 `X-Real-IP` 可伪造、测试用例 `tests/` 过时（需重写）。

## 5. OBS 图片处理能力调研结论
- OBS 提供图片处理（`x-image-process=image/resize,w_200` 等，支持缩放/裁剪/旋转/水印/格式转换）。
- **实测（本项目私有桶 + 预签名 URL）**：
  - URL 追加 `&x-image-process=...` → **HTTP 403**（预签名被破坏，参数未纳入签名）；
  - 改用请求头 `x-image-process` → **HTTP 200 但返回原图（未生效）**。
- 结论：**当前「私有桶 + 预签名」架构下无法直接使用**。要用需满足其一：
  1. 相关桶设 **public-read**（有安全代价，与当前 private 相悖）；
  2. **手动构造把 `x-image-process` 纳入签名的 URL**（自行实现 OBS 签名，工作量较大）。
- 建议：暂不接入。缩略图/水印仍由服务端 FFmpeg 处理已稳定；若后续确需，可考虑**单独一个仅放缩略图的公开读桶**用 `x-image-process` 实时缩放。

## 6. 运行/部署注意事项
- 本沙箱为**恢复环境**：`scripts/start_all.sh` 与 `Caddyfile` 中默认的 `/workspace/yanlian`、`/usr/local/python3.14` **均不存在**；当前项目实际位于 `/root/job-envs/sandboxes/codearts-1792833111/bukaopu`。正式部署前需修正这两处路径，并用仓库 `runtime/python-3.14.10` + `uv sync` 准备带依赖的虚拟环境。
- `tests/` 中 `test_api.py` / `test_planner.py` 针对旧版，当前会失败，需后续重写。

## 7. 新增/变更配置项
| 变量 | 说明 | 默认 |
|---|---|---|
| `OBS_BUCKET_UPLOAD` | 上传桶 | 回退 `OBS_BUCKET` |
| `OBS_BUCKET_DONE` | 成品桶 | 回退 `OBS_BUCKET` |
| `SIGNED_URL_TTL_SECONDS` | 短时签名有效期（秒，≥60） | 3600（1 小时） |
| `AUTO_DELETE_AFTER_EXPIRY` | 过期后自动删除对象 | 1 |
| `MAAS_BUKAOPU_KEY` | 华为云 MaaS 独立 API Key（优先） | 空 |
| `MAAS_BUKAOPU_BASE_URL` | MaaS 端点 | `https://api.modelarts-maas.com/openai/v1` |
| `MAAS_BUKAOPU_MODEL` | MaaS 模型 | `deepseek-v4.1-flash-1017` |
| `MAX_UPLOAD_MB` | 单文件上传上限 | 2048 |
| `RATE_LIMIT_UPLOADS_PER_MINUTE` | 素材上传 + 图片处理（含 GIF 合成）每分钟次数 | 180 |

## 8. Caddy 前端 / 自动 HTTPS（可迁移）
- 架构保留 **Caddy 作为前端入口**：`/api/*` 反向代理到 uvicorn(:8000)，静态资源与 SPA 回退由 Caddy 提供；这保证了后续迁移到任意主机/域名时行为一致。
- **自动 HTTPS**：`Caddyfile` 站点地址改为 `{$APP_ADDR::8080}`。生产部署设 `APP_ADDR=your.domain.com`，Caddy 自动申请并续期 Let's Encrypt 证书；沙箱内则用 DevBridge 隧道把 `:8080` 暴露为 HTTPS。
- **可迁移启动**：`scripts/start_all.sh` 以脚本所在目录为项目根，自动选择解释器（venv/uv/python3），一键拉起 uvicorn + Caddy，不再硬编码 `/workspace/yanlian`、`python3.14` 等旧路径。
- 已验证：经 Caddy `:8080` 的整链路（首页/静态/上传/规划/转码/下载）全部通过。

## 9. 逐帧截图口径反转：默认只出 SDR JPEG
- **默认输出改成 SDR JPEG**：HDR 源只做一次 tone map 到 BT.709，不再默认产出 HDR 主文件。
  用户明确要 HDR 图片时，在计划里指定 `thumbnail.params.format = "hdr"` 才额外产出 10-bit AVIF/JXL
  （保留 BT.2020 + HLG 基础层，显式丢弃逐帧 CUVA 005.1 动态元数据）。
- **原因**：真 4K Vivid 片源用 FFmpeg 9.0 实测（1920 长边、8154 帧），JXL 86.3KB/帧、SDR JPEG
  396.3KB/帧；外推全片双轨约 3.9GB、单轨约 3.2GB，而单轨 + 300 帧上限只有约 116MB。
  JPEG/JXL 本身已压缩，ZIP deflate 压缩率仅 100.0~100.3%，压不下来。
- **tone map 修正**：旧链 `npl=600 + hable:desat=2` 会把画面压暗约 60%（luma 均值 34.1、
  83.6% 像素亮度 <40）。改为 `mobius:param=0.3:desat=0`，同帧提亮 2.4~2.65 倍。
- **npl 100 -> 150**：`desat=0` 保饱和导致高饱和蓝单通道先顶到 255，实测「任一通道 >=254」
  占比 9.20%（84.95s）/ 11.12%（320s 全亮帧），屏上渐变被糊平；npl=150 后降到 3.79% / 5.23%，
  亮度降 9~12%，仍比旧 hable/npl=600 亮 1.7 倍。对应提交 `b3e87860`。
- **画质修正**：截图默认长边 960 -> 1920（4K 缩 540p 太软）；截图链加 `hqdn3d=8:6:12:9`
  温和降噪（噪点 -6.7%，细节 -5.0%）。降噪只作用于截图，主视频不降噪。
- **新增上限**：`complete` 逐帧最多 `FRAME_HARD_LIMIT = 300` 帧，避免 GB 级 ZIP 与超长编码。
- 相关提交：`379db32b`（默认 SDR + tone map 修正）、`3b6229e3`（1920 + 降噪）。

## 10. 单图 + 隐形水印：422 / 无水印 / 0.04 秒假视频 三个连环 bug（2026-11-21）

用户操作路径：只上传一张 PNG，在需求里写"给这张图片加隐形水印"。当时一提交就回 422。

**10.1 422 的根因是契约不对齐，不是用户输入问题**
- 上传单张图片时服务端把记录标成 `probe_status="image"`、`kind="image"`（`app/main.py` 分块与整文件两个上传入口），
  而 `MediaInfo.probe_status` 的 `Literal` 只允许 `ok/unknown`。
- 前端 `buildLocalMedia()` 又把上传响应的 `probe_status` 原样回传，pydantic 校验直接失败 → 422
  （`detail` 是数组，前端只显示"请求失败（HTTP 422）"，所以看起来毫无线索）。
- 修法：`MediaInfo` 接受 `image` 并新增 `is_image` 字段；前端加 `safeProbeStatus()` 白名单收敛，
  任何未知取值都不再整单 422。

**10.2 /api/transcode 复校验把水印步骤剥掉了**
- `normalize_plan(raw_plan, "", media, mode="local")` 传入空 prompt，而按意图过滤水印的守卫写成
  "`_extract_watermark(prompt)` 为空就删掉所有 watermark 步骤"——空 prompt 被当成"用户不要水印"，
  于是**每个水印请求在转码阶段都被静默降级成无水转码**（这也是此前"明明要了水印却没有水印"的真因）。
- 修法：只在 prompt 非空时做意图过滤；空 prompt 表示调用方没有意图信息，直接信任已校验过的计划。

**10.3 单图源被塞进视频链，产出 0.04 秒 mp4**
- `needs_video_encode` 只看有没有 watermark/transcode 步骤，图片源也走 `libx264 → yuv420p`，
  实测产物 `nb_frames=1, duration=0.04`，且 RGB 被压成 4:2:0，画质白扔。
- 修法：
  - 计划层：`media.is_image` 时只出 `watermark`（可选 `resize`）+ `report`，不再拼 `local.transcode`
    （`normalize_plan` 也不再为图片补 transcode 兜底）。
  - 执行层：新增 `watermark_image()`，按图片重编码（PNG 无损 / JPEG q:v 2 / WebP 92）；
    16-bit 源用 `rgba64` 工作格式，避免 PNG 被静默降位深（实测 `rgb48be` 源输出仍是 `rgba64be`）。
  - 前端：结果页对图片产物用"图片处理 / 下载图片"，不再标成"下载 MP4"；水印口径按
    `watermark_style` 区分文字/图片/斜纹/隐形。

**10.4 顺带修掉的：全屏斜纹 / 隐形水印其实只盖了左上角 96×96**
- `_create_pattern_tile` 只生成 `spacing×4` 的小 tile，`overlay=0:0` 贴在原点，
  所以"全屏斜纹"实际是左上角一小块（PSNR 实测：角落 34 dB、其余 46 dB）。
- 修法：按整幅画面尺寸生成图案（1080p 约 0.2 s、4K 约 0.3 s，一次性），再整幅 overlay。
  修后视频四角 + 中心 PSNR 都在 39~45 dB，图片源四个角落全部有差异（PNG 无损，未覆盖区域会是 inf）。

**验证**：`tests/test_image_watermark.py`（6 条：契约、计划、复校验、产物格式、全幅覆盖）+ 全量
`131 passed / 5 skipped`。真实 ffmpeg 产物另做人工核验：文字水印落在右下角且可读、隐形斜纹整幅铺满、
视频 2.000 s / 50 帧时长不变。

## 11. 多图合成 GIF：多选入口 + 胶片带排序 + 限流分桶（2026-11-21）

后端 `/api/media/gif`（`GifBuildRequest`：1–60 个 `upload_ids`、`fps`、`loop`、`max_length`）
其实一直都在，但页面上既没有多选、也没有任何调用点，用户没法把"一堆图 → 一段 GIF"做出来。
本次把前端那条链补齐，并顺带修掉一个会把这条路堵死的限流缺陷。

**11.1 入口：复用主上传区，不新开页签**
- `<input type="file" multiple>`，拖拽同样支持多文件；`handleFiles()` 统一分流：
  视频 → 原单文件流程；图片 1 张 → 原单图流程；图片 ≥2 张 → 进入胶片带队列。
- 视频与图片**不允许混选**（既有视频时选图、既有图片时选视频都直接拦截并提示），
  避免"以为在做 GIF，其实提交了视频计划"。
- 多图模式下再点主表单提交会被拦下并指路"点胶片带上的合成 GIF"，防止误出视频转码计划。

**11.2 胶片带：顺序即帧顺序**
- 每项 `{ key, file, name, sizeMb, thumbUrl, uploadId, media, status, error }`，
  `status ∈ pending/uploading/ready/failed`；对应 UI 状态"排队中 / 上传中… / 已上传 / 上传失败 · 点 ↻ 重试"。
- 支持 前移 / 后移 / 单张重试 / 删除 / 清空；GIF 的帧顺序就是数组顺序，
  `moveFrame` 改数组即改帧序（E2E 实测：把 `a.png` 后移后请求体 filenames 变为
  `["b.png","a.png","c.png",...]`，与界面一致）。
- **串行上传**（复用 `uploadFileChunked`），不并发打 OBS；`uploadInFlight()` 扩展为
  `composerState === "uploading" || queueUploading()`，队列没传完时禁止新的选文件动作。
- 任一帧失败时"合成 GIF"保持禁用，并提示还剩几张失败，避免交出残帧 GIF。

**11.3 参数：完全按默认，不做控件**
`fps=2`、`max_length=640`、`loop=0`（无限循环），与后端默认一致；界面上只以一行说明展示
"顺序即播放顺序 · 2 fps · 长边 640 · 无限循环"。要做可调参数再加控件，先把主链路跑通。

**11.4 限流：从"一个窗口"改成"按用途分桶"**
- 现象：6 张图合成时，前 3 张上传正常，第 4 张起 `429`，点合成也是"请求过于频繁"。
- 根因：`/api/uploads/*`、`/api/media/*`、`/api/image/*`、`/api/plans`、`/api/jobs`、`/api/transcode`
  共用同一个 client key 的滑动窗口，阈值 `rate_limit_jobs_per_minute = 6`。
  一次 2N 个上传请求就把自己的桶打满，后面的 GIF 必然 429。
- 修法：
  - 新增 `RATE_LIMIT_UPLOADS_PER_MINUTE`（默认 180），覆盖素材上传 + 图片处理这条链。
  - 限流 key 加上桶前缀（`assets:` / `plans:` / `jobs:`），三个窗口独立计数，
    素材链的请求不再消耗作业配额。
  - 60 张上限 → 120 次上传 + 1 次合成 = 121，仍在 180 内。

**验证**：
- `tests/test_multi_image_gif.py`（4 条）：接口按序合帧、缺图返回"第 N 张图片"、前端接线，
  以及"8 次上传初始化后 GIF 仍不被 429"（直接打默认配置，锚住分桶行为）。
- 全量 `135 passed / 5 skipped`。
- 无头 Chrome E2E（6 张 PNG，真实拖拽 + 串行上传 + 排序 + 点合成）：
  6 行全部"已上传"、`合成 GIF` 可点、请求体
  `upload_ids`/`filenames` 顺序与界面移动结果一致、`fps=2 loop=0 max_length=640`、
  无 console 异常；GIF 请求穿过限流层落到业务层（桩里故意让 `download_from_obs` 返回 `None`，
  因此业务层回"第 1 张图片不存在或已过期"，正是预期）。

## 12. 预览区按素材类型分流：图片走 `<img>`（2026-11-21）

**现象**：单图上传后，"SOURCE / 素材"面板的预览是一个**纯黑框**。能上传、能出结果，只是观感像失败。

**根因**：`applyMedia()` 把 `preview_url` 一律写进 `<video>`。视频元素解不了静态图，
既拿不到 `loadedmetadata`，也不渲染画面，剩下的只有容器背景色；
`setupVideoPlayer()` 又在同一容器里挂了自定义控制条（播放键 + 进度条），于是黑框下面还多一条无意义的控制栏。

**修法**：
- HTML 里给两个预览容器各加一个 `<img>` 兄弟节点（`#sourceImage` / `#resultImage`），
  容器加 id 便于按类型切显示（`#sourcePreview` / `#resultVideoWrap`）。
- 新增统一入口 `paintPreview(wrapper, video, image, url, isImage, alt)`：
  切 `is-image` 类、按类型赋 `src`。图片分支**主动清掉 video 的 src**，
  否则浏览器仍去解一张静态图，控制台刷 `MEDIA_ELEMENT_ERROR`（这次实测确认过）。
- `isImageMedia(media)`：优先看 `is_image`（上传响应已带），回退按文件名 / `codec` 扩展名判断，
  兼容历史数据。
- 结果预览复用同一入口：`transcode.js` 原来手搓 `img` + 内联样式插进容器，现在统一走
  `paintPreview`，也顺手去掉了 `video.style.display` 的内联操作。
- CSS：`.source-preview.is-image > video` 与 `> .lc-controls` 一起隐藏；
  `.preview-media { object-fit: contain }` —— 预览要看整幅画面（尤其核对水印位置），不能裁切；
  图片产物时 `.result-overlay` 不再需要给控制条让位（`bottom: 46px → 12px`）。
- 图片没有 video 元数据，`sourceSpec` 先写"图片 · 尺寸待读取"，
  由 `<img>` 的 `load` 事件用 `naturalWidth × naturalHeight` 补齐。

**验证**：
- `tests/test_image_preview.py`（4 条）：两容器都有 `<img>` 兄弟、`applyMedia` 按类型分流且不残留
  旧写法、结果预览复用统一入口（无内联样式 / 无动态插入）、图片模式同时隐藏 video 与控制条。
- 全量 `139 passed / 5 skipped`。
- 无头 Chrome 实测：单图上传后 `imageMode=true`、`video` 无 src 且不可见、控制条不可见、
  `<img>` 可见且 `naturalWidth` 回填到"规格"；无 console error / exception。
  移除素材切回示例视频后 `imageMode=false`、video 与自定义控制条**都恢复可见**（无回归）。

## 13. 下载不再弹"是否离开该网站"：改为同源票据下载（2026-11-21）

**现象**：点「下载 GIF」弹"是否离开该网站？"。点取消什么也没下到，点确定则跳走、页面里的上传素材与结果全丢。

**根因**（两件事叠加）：
1. 结果里的 `download_url` 是 **OBS 跨域签名 URL**。浏览器只对**同源**链接兑现 `<a download>`；
   跨域链接上 download 属性被忽略，点击就退化成"当前页导航到那个 URL"。
2. 页面有 `beforeunload` 守卫（素材与结果只在内存里，离开就丢），于是这次导航被拦下来问话。

也就是说，弹窗不是 bug 的起因，而是**跨域链接无法直接下载**这件事被守卫暴露了出来。
同一个坑对"下载 MP4 / 下载图片 / 逐帧 ZIP / 各产物链接"都成立（MP4 那个之前靠 `target="_blank"`
遮住了，实际是新开标签而不是下载）。

**修法**：
- 后端新增 **一次性下载票据**：`_ticket_url(obs_key, filename, media_type)` 登记
  `{key, bucket, filename, media_type}`，返回**同源**地址 `/api/files/{token}`。
  桶按对象键前缀判定（`output/` → 成品桶，其余 → 上传桶），避免签名签到错误的桶上。
- `/api/files/{token}` 用 `download_from_obs` 取回对象，`FileResponse(filename=...)`
  自带 `Content-Disposition: attachment`，响应结束后用 `BackgroundTask` 清临时目录。
- **鉴权走路径签名而不是口令头**：下载是普通 `<a>` 导航，带不上 `X-Access-Token`，
  所以复用仓库已有的 `_download_url()`（与 `/api/plans/{id}/plan` 同一套机制），
  路由里用 `_require_download()` 验签 —— 否则链接会 401。
- 覆盖点：GIF 合成、GIF 拆帧 ZIP、裁剪、高光、图片缩放，以及转码结果
  （`_attach_download_tickets()` 给主产物 / 各产物 / 逐帧 ZIP 补 `file_url`，
  用浅拷贝避免每次轮询都签发新票据）。
- 前端优先用同源地址：`file_url` 存在时去掉 `target`，让下载原地落盘；
  旧结果没有票据时才回退到跨域 URL + `target="_blank"`（至少不带走当前页）。

**验证**：
- `tests/test_same_origin_download.py`（4 条）：结果带同源 `file_url`、票据能把文件流成
  `attachment`、未知票据被拒、前端四处下载点都优先 `file_url`。
- 全量 `145 passed / 5 skipped`。
- 无头 Chrome 实测（真实拖 2 张图 → 合成 GIF → 点下载）：
  `href=/api/files/{token}?exp=…&sig=…`（同源 + 带签名）、`target` 为空、`download` 属性在、
  **点击前后 `Page.frameNavigated` 计数不变（没有发生导航）**、下载目录里真的出现
  `animation.gif`、页面 URL 仍是应用本身。

## 14. 隐形水印"加了等于没加"：alpha 被乘了两次（2026-11-21）

**起因**：用户拿一张导出的 PNG 问"这个加了水印吗，能不能验证"。

**排查方法**（可复现）：隐形水印是整幅平铺的 45° 细斜线，线宽 2px、间距 24px，
即 `(x+y) % 24 < 2` 的像素被提亮。于是把图转成灰度原始像素，按这个相位分组求均值：
带水印时**相位 0、1 会系统性偏高**，干净图不会有这个结构。

**结果**：
- 用户那张图（4096×4096）：45° score `+0.17`，最亮相位是 8/9/12（内容结构），**未检出** ——
  确实没有水印。
- 但**现场给它加一次水印再测，score 只有 `+0.57`**；左上角 420×300 纯色区更是
  `0/126000` 个像素发生变化。也就是说：**即使真的加了，也几乎测不出来。**

**根因**：强度被乘了两次。
`_create_pattern_tile` 把 alpha 写进 tile（invisible 固定 `20/255`），
叠加时又用 `colorchannelmixer=aa=0.08` 乘一次，实际强度
`20/255 × 0.08 ≈ 0.63%`。在纯色块上只有 `0.63% × (255−196) ≈ 0.37` 个灰阶，
**整数舍入直接抹平**。所以"隐形水印"实际上是空操作。
顺带一个副作用：用户指定的 `opacity` 对隐形/斜纹完全无效（tile 的 alpha 会覆盖它）。

**修法**：tile 只当**不透明遮罩**（线 alpha 恒 255），强度只在叠加时乘一次：
- `invisible` 默认 `opacity=0.04`（弱可见，纯色区约 2~3 个灰阶，可检出）
- `tiled` 默认 `opacity=0.12`（与旧实现的等效 12% 保持一致，画面观感不变）
- 用户显式给 `opacity` 时按它来，不再被 tile 覆盖

**验证**：
- 新增 `scripts/verify_invisible_watermark.py`：相位统计 + 判定（明显/疑似/未检出），
  `--control` 会现场加一次水印做阳性对照。
- 修后同一张图：原图仍 `+0.17 未检出`；对照 `+2.38 明显带水印`（修前 `+0.57`）。
- 新增 `test_invisible_watermark_strength_is_detectable`：干净纯色图 score < 0.5，
  加水印后 > 1.5 —— 直接锚住"水印必须真的画上去"。
- 全量 `147 passed / 5 skipped`。

**注意**：同一套 file 也被视频链路使用（`transcode_service` 的 loop + overlay），
所以视频的隐形水印强度同样从 0.63% 提到 4%；`tiled` 观感不变。

## 15. 隐形水印检测升级为"盲扫 + FFT 频谱"，并评估专业盲水印库（2026-11-21）

§14 修完强度后，用更严格的方法复核了一遍，顺带回答了"要不要换专业库"。

**检测方法升级**（`scripts/verify_invisible_watermark.py`，装了 numpy/opencv 时自动启用）：
1. **盲扫**：不再预设 24px / 45°，对 spacing 6~64 与两个对角方向做匹配滤波，取最强；
2. **FFT 旁证**：在最强间距对应的频率上取谱峰，报告相对全谱中位数的 dB 信噪比。
纯 Python 环境自动退回固定间距的相位统计，功能不丢。

**对同一张 4096×4096 实测**：

| 样本 | 盲扫结果 | 匹配分 | 频谱 SNR | 判定 |
|---|---|---|---|---|
| 用户那张导出图 | spacing=8 / 45°（杂散） | +0.331 | −17.48 dB | 无水印 |
| 阳性对照（流水线默认强度现场加） | **spacing=24 / 45°** | +1.989 | **+43.17 dB** | 有水印 |

盲扫在**不知道参数**的情况下自己命中 24px / 45°，频谱上出现 43 dB 的确定谱峰；
原图对应的谱峰是负值（低于全谱中位数）。这两条互相独立地证明：修好的水印确实存在且可检出。

**专业库评估（blind-watermark 0.4.4，DWT-DCT）**：
- 本机 Python 3.14.10 + numpy 2.5.5 下**能装能跑**；1024² 图嵌入约 3.0s、提取约 1.9s。
- `mode="bit"` 往返正确，**JPEG q=70 压缩后仍能完整提取**；嵌入改动平均 2.9 灰阶（肉眼不可辨）。
- 但 `mode="str"` 的解码路径有 bug：`bytes.fromhex(hex(int(bits))[2:])` 遇到高位为 0 的字节
  （十六进制奇数位）直接抛 `ValueError`，所以字符串载荷要自己做 bit 编解码。
- 结论：**不建议现在换**。当前方案是"可见度很低的图案水印"，定位是演示级防误用；
  DWT-DCT 属于"抗压缩的盲水印"，能扛 JPEG 但同样扛不住裁剪与缩放，且要多引入
  numpy/opencv（约 50 MB）与一套自维护的编解码。真要做，按"独立能力"单开，不要塞进主链路。

**另外**：图片预览的"视频进度条"补了第二道保险——除 CSS 隐藏外，`paintPreview()`
同时给 `.lc-controls` 置 `hidden`，只更新到新 JS 时也不会残留。

## 16. 隐形水印换成 DWT-DCT 真盲水印（图片），视频明确不支持（2026-11-21）

§15 的结论是"不换"，但那条结论的前提是"图案水印凑合能用"。用户看完对照图后否掉了这个前提：
**全幅覆盖、可肉眼核查的斜纹，本来就不该叫隐形水印**。于是按"图片走真盲水印、视频不做"重做。

**为什么图案水印这条路走不通**（实测扫描，192×144 平色图）：
| opacity | 纯色区灰阶变化 | 结果 |
|---|---|---|
| 0.5% ~ 2% | 0.4 ~ 1.5 | 被整数舍入抹平，**一个像素都不变** |
| 3% | 2 | 测得出，但斜纹已经肉眼可见 |
| 4% | 2.5 ~ 3 | 明显可见 |

8-bit 图上"看不见"和"测得出"之间没有区间——这不是参数没调好，是原理上没解。

**新实现**（`app/invisible_wm.py`，blind-watermark 0.4.4）：
- 把载荷切成 bit，量化 LL 子带块 DCT 的中频系数，逆变换回去；改动摊成细微噪点（平均 ~3 灰阶，无规则条纹）。
- 载荷**定长 12 字节**：`[0..9] 文案（≤10 字节）+ [10] CRC8 + [11] 保留 0`。定长不是偷懒：
  实测长度对不上会让 bits 的散布方式整体改变，按 8 字节去读一段 7 字节的产物得到的是乱码，
  而不是"前 7 字节正确"。
- **CRC8 是必需的，不是锦上添花**：无水印的图照样能"读"出 12 字节噪声，其中约 37% 的字节
  本身就是可打印 ASCII。第一版只判"能不能解出可打印前缀"，实测 6 张干净图有 2 张被误判成
  "有水印"（噪声里恰好出现 `D` / `d`）。加 CRC 后误报 **0/6**，判据也清晰了：
  CRC 通过 = 有水印；校验位被压坏但正文≥4 字节且后面是零填充 = 疑似；其余 = 无水印。
- 文案**按字节**截断且不切断多字节字符：按字符截会把"靠谱的"后面第 4 个汉字腰斩，
  提取端 decode 出替换符，验证脚本就会把"有水印"误判成"无水印"。超长时结果的 warnings
  会写清实际嵌入了什么（`载荷上限 10 字节（中文约 3 字），实际嵌入：靠谱的`），不静默改文案。
- 口令 `PASSWORD_IMG = PASSWORD_WM = 20261121`，换值会让历史产物无法提取（不是加密，只是避免随手能读）。
- 只处理 8-bit 图片：16-bit / HDR 源直接报错跳过，不做静默降位深。
- 单图上限 `BLIND_WM_MAX_PIXELS`（默认 2000 万像素）：4096² 约 41s，再大明显拖慢交互。

**实测**（本机 8 核，无 GPU；✅ = CRC 通过，⚠️ = 正文可读但校验位被压坏）：

| 尺寸 | 嵌入耗时 | PSNR | PNG | JPEG q:v2 | q:v5 | q:v8 |
|---|---|---|---|---|---|---|
| 320×180 | 0.12s | 39.4 dB | ✅ | ⚠️ | ✗ | ✗ |
| 640×360 | 0.23s | 39.3 dB | ✅ | ✅ | ✅ | ✅（中文）/ ⚠️（ASCII 校验位被压坏）|
| 1280×720 | 0.87s | 39.4 dB | ✅ | ✅ | ✅ | ✅ |

小图（<640×360）不拦，但会在结果里带一条告警：「图片较小，重压缩（社交平台转发等）后可能无法提取水印。」
PNG 无损往返始终正确，只是扛不住再压一次。

**视频**：不做。逐帧 DWT 在无 GPU 的 8 核机器上太慢，H.264 量化又会削弱系数；
如果退回"看得见的斜纹"，又与"隐形"名实不符。所以视频链遇到 `style=invisible` 明确跳过并告警
「隐形水印仅支持图片，本次视频未叠加水印」。

**顺带修掉的误报**：这条告警原本挂在"生成水印素材"阶段，图片任务也会走到，导致图片产物带着
"本次视频未叠加水印"。现在加了 `not is_still_source` 前置条件，端到端测试锁死。

**依赖变化**：`pyproject.toml` 新增 `numpy>=2,<3`、`pywavelets>=1.6,<2`、`blind-watermark>=0.4.4,<1.0`。
注意 `opencv-python` 是 blind-watermark 的传递依赖；`uv remove opencv-python-headless` 会连带删掉
共用的 `cv2/` 目录导致 `import cv2` 失败，正确修法是 `uv sync --reinstall-package opencv-python`。

**验证脚本重写**（`scripts/verify_invisible_watermark.py`）：
- 主路径变为**真的把载荷提取出来**，三档判定：CRC 通过 = 有水印 / 正文可读但 CRC 未过 = 疑似 / 其余 = 无水印。
- `--control` 现场嵌一次再提取，构成阳性对照；`--pattern` 保留 45° 斜纹扫描，用于验证可见的 tiled 水印。
- 顺带修了 `ffprobe_path` 未配置时直接崩的问题：现在按"配置 → PATH → 与 ffmpeg 同目录"逐级回退。

**UI 不再谎报**：视频选了隐形水印时，结果区原本会照着 `watermark_style` 写"已叠加隐形水印"。
现在 `transcode.js` 看结果里的 warnings，命中"仅支持图片"就改说「隐形水印仅支持图片，本次视频未叠加水印」；
计划阶段（`fallback.py`）也会先给一条同类提示，别让用户等跑完才发现。

**测试**（`tests/test_image_watermark.py` 11 → 14 条）：图案时代的"整幅覆盖 / 相位强度"判据已不适用，
替换为「区域 PSNR≠inf 且 >30dB（整幅都有改动但肉眼不可辨）」「PNG 与 JPEG q:v8 往返一致且 CRC 通过」
「干净图 3 种纹理都不得误判」「中文载荷不被切碎」「16-bit 源被拒」「小图带告警」「tiled 仍走图案」，
外加两条走 `transcode()` 的端到端（图片能提取出载荷且无"视频不支持"告警 / 视频确实跳过并告警）。
`tests/test_watermark.py` 同步把"不具备防提取能力"的旧口径换成 DWT-DCT，并锁住"视频+隐形要在计划阶段就告警"。

## 17. 图片预览残留播放条 + 下载失败只剩浏览器一句话（2026-11-22）

**现象一：图片结果底下还挂着播放按钮和 `0:00 / 0:00`。**
`paintPreview()` 已经给容器加了 `is-image`，也把 `.lc-controls` 标了 `hidden`，
但 `.lc-controls` 自己声明了 `display: flex` —— **类选择器的优先级高于浏览器对
`[hidden]` 的默认 `display: none`**，属性形同废纸。而结果区只写了
`.result-video-wrap.is-image > video`，没管控制条（源预览区有，所以只有结果区复现）。
补两条 CSS：`.result-video-wrap.is-image > .lc-controls { display: none }` 与
`.lc-controls[hidden] { display: none }`，后者兜住"只有新 JS、CSS 没更新"的中间态。

**现象二：点下载弹"无法下载 - 出现问题。请重试，或联系你的组织。"**
这是浏览器自己的下载失败页，服务端返回的 detail 它一个字都不显示，所以从截图
根本看不出是 403、404 还是 OBS 挂了。定位到两条真问题：

1. **没配 `DOWNLOAD_SECRET` 时，票据下载必然 403。** `sign_download()` 在密钥为空时
   原样返回路径（不带 `exp`/`sig`），而 `_require_download()` 又要验签
   （`verify_download` 对空密钥返回 False）。于是部署方只要漏配这一项，就会出现
   "上传、转码、预览全正常，唯独下载全挂" —— 因为预览用的是 OBS 签名 URL，不经过这里。
   现在改为：没密钥时按"令牌即能力凭证"放行（128 位随机 uuid + 1 小时 TTL），
   并在启动日志打印一次提示。配了密钥依旧强制验签。
2. **票据每次轮询都重新签发。** `_attach_download_tickets()` 在每个 succeeded 状态
   轮询里都 `uuid4()` 一批新票据，`max_stored_items=500` 的存储会被长时间轮询冲掉，
   用户真去点时那条链接已经被 LRU 淘汰 → 404。现在按 `(对象键, 文件名, MIME)` 复用
   同一个 token，只刷新 `exp` 与 LRU 位置。

**前端兜底**（`static/js/download.js`）：全局接管指向 `/api/files/` 的 `<a download>`，
先发一个 `Range: bytes=0-0` 探针：
- 失败 → 把服务端 detail 原样 toast（"下载链接已失效，请重新生成" / "产物不存在或已过期"），
  用户和开发者都能立刻看到原因；
- 成功且 ≤48 MB → fetch 成 blob 再存盘，绕开浏览器对下载链路的额外判断；
- 更大（视频）→ 交回浏览器原生下载，不把几百 MB 塞进内存。
用事件委托而不是逐个按钮 bind，后续新加的产物卡片自动生效。

顺手把静态资源版本号统一到 `20261122a`，否则改完 JS 用户浏览器还在跑旧缓存。

## 18. 回归门禁搬到本机 TeamCity（2026-11-22）

GitHub Actions 那套撤了（`19757ec` 删除 `.github/workflows/ci.yml`），改为本机 TeamCity
自托管：不占第三方额度、不依赖外网，演示现场也能跑。

- 构建配置「本地测试 (pytest)」两步：`uv sync --frozen` → `uv run pytest -q`；
  最近构建 163 通过 / 5 跳过，约 80 秒。
- 重建入口 `ci/teamcity_setup.ps1`（幂等），默认 PowerShell 7.x；文件以 UTF-8 with BOM
  保存，5.1 也能跑。
- **不挂 VCS 根**，步骤里 `cd /d "%repo.dir%"` 直接跑工作副本。原因有二：本地仓库是
  blobless 部分克隆（`promisor=true` / `blob:none`），从本地路径 clone 会回源取对象并报
  `possible repository corruption`；从 GitHub 克隆实测被限速到约 50 KB/s，不可用。
- 踩过的坑（都已固化在脚本里）：`.ps1` 无 BOM 会被 5.1 按 GBK 解码导致语法错；
  用 `Invoke-WebRequest` 探 `/app/rest/server` 会因匿名 401 误判「服务没起来」；
  超级用户令牌要走 Basic（空用户名 + 令牌当密码），Bearer 不通；TeamCity 2026.2 建项目的
  元素名是 `newProjectDescription`；步骤脚本塞进 XML 属性时 `"` 要转义、换行用 `&#10;`；
  agent 必须装成 Windows 服务，否则随终端退出而失联（构建会被 cancel）。
- 边界：只有「代码与依赖已就绪时测试是否全绿」，无覆盖率、无部署、无提交触发；
  安装步骤因复用工作副本的 `.venv` 接近空转，不等于从零安装验证。

## 19. 多重水印叠加与打包下载（2026-11-22）

用户原话：「全屏斜纹水印一份，还有图片各个角落都来一份水印，然后还有隐形水印也来一个，
然后打包为一个压缩包下载」。当时语义层与执行层各断一半，实测只产出 1 份水印、没有 zip。
现在这句话固定解析成 9 步（斜纹 → 四角 ×4 → 隐形 → 打包 → 报告）。

**语义层（`app/planner.py`、`app/fallback.py`）**
1. `normalize_plan` 的去重键从「工具名」改成「工具 + 位置 + 样式」，同名 watermark 才允许重复出现，
   并加 `MAX_WATERMARKS = 6` 封顶。
2. 水印样式校正不再一把梭：旧代码命中"隐形"关键词就把 `middle` 里**所有** watermark 的 style
   改成 `invisible`，四角文字水印全被改掉。现在 `_implied_watermark_styles()` 先看 prompt 点名了
   几种样式——只命中一种才覆盖；命中多种走 `_rebuild_multi_watermarks()`，以兜底规格（样式 +
   位置 + 视觉参数）为准、以 LLM 给的文案为准重建整串水印。
3. `pipeline=[inspect, *middle[:4], report]` 的硬截断把第 5、6 层水印和打包步骤直接切掉，
   改为 `4 + MAX_WATERMARKS`，并额外保证 bundle 步骤不被截。
4. 单图分支原先只生成一份水印、也不认"打包"，改用与视频分支同一套 `_extract_watermarks()`。
5. 斜纹透明度固定 0.35。`_extract_watermark` 的样式优先级是「隐形 > 斜纹」，两者同时出现时
   `extra["opacity"]` 是隐形的 0.08，照着抄会让可见斜纹几乎看不见。
6. 水印文案清洗：旧正则会从"…水印一份，还有图片各个角落都来一份水印…"里圈出
   "一份，还有图片各个角落都来一份水印，然后还有隐形"当文案，既烧进画面也写进报告。
   命中需求词或超长时一律视为"用户没给文案"，落回默认值。
7. `MediaInfo.is_image` 由 `kind/probe_status/content_type` 自动推导。调用方漏传这个字段时，
   单图计划会被补一层容器转码，一张图变成 0.04 秒的 mp4。

**执行层（`app/transcode_service.py`）**
8. 抽出 `_prepare_watermark_asset()`，多份水印各自落盘（`wms0`/`wms1`…），不再互相覆盖
   同一个 `tmp/watermark.png`；单图分支按顺序逐层叠加，中间产物 `wm_stages/{stem}_wm{idx}.{ext}`。
   这里踩了个低级坑：`out_ext` 不带点，拼成 `solo_wm0png` 让 ffmpeg 报 `Invalid argument`。
9. 新增 `bundle` 步骤：报告落盘后再压包，`include` 只允许 `output`/`report`，zip 里含主产物
   与处理报告；产物清单登记为 `kind=bundle`，返回 `bundle_url`/`bundle_key`/`bundle_filename`。
10. 报告补 `team_name`（`settings.team_name`，默认「不靠谱队」），并补 `watermark_count`
    与 `watermarks[]`（每层的样式/位置/文案），此前报告里完全没有队伍标识。

**前端**：产物清单新增「下载全部产物 ZIP」按钮文案；静态资源版本统一升到 `20261122b`。

11. 视频源如实交代能力边界：视频链只把第一层水印并进同一次编码的滤镜图（叠 6 层要重编码 6 次，
    无 GPU 机器上时间和画质都不可接受），现在遇到多层会明确告警「只叠加第 1 层」，
    并把 `watermark_count` 按实际生效层数（1）写进结果与报告，不跟着计划写 6。

**测试**：新增 `tests/test_multi_watermark.py`（9 条），覆盖 6 层拆分与样式顺序、LLM 只返回
1 份时的补齐、水印上限、bundle 参数净化、需求句子不被当文案、单图不补转码，以及两条真 FFmpeg
端到端（6 层水印 → PNG 主产物 + zip 内含图与报告 + 报告带队名；视频源多层只叠第 1 层且告警）。
全量 172 通过 / 5 跳过。

## 20. 产物改用中文名 + 时间戳（2026-11-23）

用户要求下载目录里一眼看得出"是什么 + 什么时候出的"，而不是 `BEADS_PLAIN_1788577736758_watermarked.png`
这种源文件名派生。现在主产物与压缩包同名（只是扩展名不同）：

```
图片多重水印_20261123_221225.png      ← 6 层水印成品
图片多重水印_20261123_221225.zip      ← 里面是这张图 + 报告
图片多重水印_20261123_221225_report.json
```

- `_artifact_stem()`：中文名优先取计划标题（`normalize_plan` 会填，如「图片多重水印」「微信适配」），
  没有标题时按步骤推断（多重水印 / 加水印 / 逐帧导出 / 动图生成 / 图片缩放 / 片段截取 / 转码结果）；
  清掉 Windows 非法字符、空白收成短横线、截 24 字；后缀固定 `_YYYYmmdd_HHMMSS`。
- 顺带去掉 `_watermarked` / `_output` 这类英文后缀——标题已经说清做了什么，留着只会变成
  「图片多重水印_20261123_221225_watermarked.png」。压缩包默认与主产物同名（不再是 `_bundle.zip`）。
- **踩坑：cv2 在 Windows 上不认中文路径**。产物改名后 `cv2.imread/imwrite` 直接返回 None，
  而 blind-watermark 库内部硬编码了这两个函数，隐形水印那一步报
  `can't open/read file`。修法：`invisible_wm` 加 `_unicode_safe_cv2()`，在库调用期间把
  `cv2.imread/imwrite` 换成 `imdecode/imencode` + numpy 落盘（退出即还原），读图走 `_read_raw`。
- **顺带压体积**：库的 `embed(filename)` 用 `cv2.imwrite` 默认 PNG level 1，盲水印又抬高全图熵，
  4096² 的图从 7.7 MB 涨到 22 MB。改成 `embed()` 只取数组、自己按目标格式写
  （PNG level 6 / JPEG q95 / WebP 95），同一张图回落到 10.3 MB，比源文件还小。

**测试**：新增 4 条（命名规则、非法字符清洗、无标题时的推断、中文路径下盲水印嵌入+提取）。
全量 176 通过 / 5 跳过。

## 21. 审计四项中危全部落地（2026-11-23）

`docs/代码与安全审计_20261123.md` 里的 1 高 4 中，SEC-01 之后把剩下四项一起修了。
每条都在报告对应小节末尾补了「修复」段，这里只讲结论和踩到的坑。

**CODE-01 组合水印丢层（用户可见）**
`_extract_watermarks` 原来是 `if/elif` 串，样式互斥：先命中的把另一份挤掉。
"加文字水印和隐形水印"只剩隐形、"右下角加文字水印，再叠一层全屏斜纹"只剩斜纹。
现在每种样式独立判定（新增 `has_text` / `has_image` 探针），句子里点名几种就出几份，
顺序仍是「斜纹 → 四角/文字/图片 → 隐形」。
**连带 bug**：图片水印的参数（`upload_id` / 文件名）原本只在 `elif style == "image"` 分支里
提取，样式被隐形或斜纹占用时根本没捞到；而 `extra` 里躺着的是别人的 `opacity`，
`{**extra}` 一展开，logo 就被压到 0.08 或 0.35。抽出 `_pick_image_params()` 只挑图片自己的键。

**SEC-03 转码并发闸**
新增 `TRANSCODE_CONCURRENCY`（默认 2）+ `_TRANSCODE_SEM`。`/api/transcode` 起线程前先占名额，
满了直接 429 + `Retry-After: 20`，**不排队**——排队会让前端一直轮询一个永远不动的 `queued`。
被拒时要把刚登记的 `_transcode_jobs[job_id]` 和 `_transcode_inflight[fingerprint]` 回滚掉，
否则会留下幽灵任务。名额在 `_run_transcode_job` 的 `finally` 里还，失败路径也还。

**SEC-02 下载限流**
`/api/files/{token}` 是 GET，不经过中间件里只管 POST/PUT 的限流；每命中一次就要从 OBS
完整拉一遍对象，票据按对象键复用又能反复用，等于给了条放大通道。加独立桶
`downloads:<ip>`，默认 30/min，配置项 `RATE_LIMIT_DOWNLOADS_PER_MINUTE`。
没做"同 ticket 并发去重"：`FileResponse` 的流式发送发生在 `return` 之后，
去重锁得活到响应体发完，复杂度和收益不匹配。

**SEC-04 不安全下载开关名不副实**
`ALLOW_INSECURE_DOWNLOADS` 在文档里写"仅本地开发可置 1"，但代码里 `DOWNLOAD_SECRET` 为空时
**无条件放行**，默认值 0 等于没作用。现在按开关分流：`=1` 放行 + 打一次警告，`=0` 抛 503
（不是 403：链接没被伪造，是服务端没配好）。新增 `_report_download_config()` 在 lifespan
启动时就打印结论，不用等用户点下载才发现漏配。

**配置补充**：`.env.example` 补上 `MEDIA_CONCURRENCY` / `TRANSCODE_CONCURRENCY` 与四个
`RATE_LIMIT_*` 的注释档位；`SlidingWindowLimiter` 加了 `reset(key=None)`，测试要确定起点时用。

**测试**：新增 14 条（组合水印 8 条含参数化、转码闸 4 条、下载开关 2 条），
改写 1 条（`test_ticket_works_without_download_secret` 拆成"开关关=503 / 开关开=200"两条）。
全量 191 通过 / 5 跳过。

## 22. 口径纠正：多变体输出 + 斜纹几何 + 低危清零 + CI 门禁（2026-11-23）

### 22.1 多重水印 = 一个样式一张图（不是我之前理解的"多层叠加"）

用户实际口径：「隐形水印一个图，然后四个角的水印每个角一个，斜纹也是，这个样子，
而不是都叠在一个图片上面」。我之前把「一份」理解成"叠一层"，做成了 6 层糊在同一张图上；
实测那张 4096² 的成品里只有四角 4 处文字看得出来，用户直接说"这不还是只有一个"。

现在单图多水印走**变体输出**：每张都从源图重新开始、只叠一种水印，文件名带变体标签
（`_左上` / `_右上` / `_左下` / `_右下` / `_全屏斜纹` / `_隐形`），第一张是主产物，
其余登记为 `kind=watermark` 产物，6 张 + 报告一起进 zip。视频源不变：仍只叠第 1 层并告警
（多变体要跑 N 次整片编码，无 GPU 不现实）。

**顺带修的第二个 bug**：斜纹线距固定 24 px、线宽 3 px，不管是 320 px 缩略图还是 4096² 原图。
到 4K 就是 170 条 3 px 细线，缩略图上一平均只剩一层淡灰 —— 这也是"看着像没加"的另一半原因。
新增 `_tiled_geometry()`：以 1080p 为基准等比缩放（4096² → 线距 91 px、线宽 11 px），
小图不缩小（否则线细到 1 px 以下直接消失）。

### 22.2 低危 CODE-02～08 全清

| 项 | 改动 |
|---|---|
| CODE-02 | `_transcode_jobs` 只在被轮询且超 TTL 时才删，废弃任务永久驻留（每条含完整结果字典）。新增 `_sweep_transcode_jobs()`，登记新任务时顺手扫一遍 |
| CODE-03 | `store.probe_video()` 只 `shutil.which("ffprobe")`，配置里的 `ffprobe_path` 被忽略 → 抽出 `_ffprobe_bin()`：先配置后 PATH |
| CODE-04 | 读 `/tmp/hw_creds.sh` 前校验权限位（组/其他可写即拒绝）与属主 uid，不通过就退回 `settings.obs_ak/sk`，不崩 |
| CODE-05 | `_run_ffmpeg_progress()` 的 `assert proc.stderr is not None` 改显式判定 —— `python -O` 会把 assert 删掉，那时会在 for 里抛 TypeError |
| CODE-06 | 进度回调的 `except Exception: pass` 改成打印 cause；否则线上只表现为"进度条不动" |
| CODE-07 | 12 处未使用变量清理。其中两处是**真 bug**：`top_k` 读了没用（后面硬编码 `hls[:3]`，用户要 5 段也只给 3 段）；`scroll_dir` 算完就丢（"从左到右"永远走默认 rtl，现在写进 `extra` 并加进参数白名单） |
| CODE-08 | `raise HTTPException(...) from _e`，保留异常链 |

> **勘误（2026-12-04 复核）**：CODE-02 写的"登记新任务时顺手扫一遍"**曾与代码不符**——
> `_sweep_transcode_jobs()` 确实已定义（`app/main.py`），但**全仓库没有任何调用点**，
> 废弃任务记录仍然只在被轮询且超 TTL 时才删。
>
> **已修复（2026-12-06）**：已在 `start_transcode` 的登记入口（`_idem_lock` 内）接线。
> 接线时发现原实现有**更严重的问题**：它只按登记时间判过期，而
> `store_ttl_seconds` 默认 3600s < `transcode_max_seconds` 默认 7200s（上限 86400s），
> 长任务完全可能跑过 TTL —— 会被**误删**，`_run_transcode_job` 里的
> `_transcode_jobs.get(job_id)` 拿到 None，转码跑完了但结果静默丢失。
> **再次勘误（2026-12-06 晚）**：上面"只清终态"是**第二版，仍然有漏洞**——
> status 是任务自己写的，线程崩了（finally 里 `_settle_fingerprint` / `release` 抛异常，
> 或被 daemon 连带终止）就不会写终态，记录会永远停在 `running`。
> 等于把"误删在飞任务"换成了"永久泄漏"。
>
> **最终方案（三层存活信号）**：见 `app/main.py` 的 `_job_is_alive()`，
> 任一成立即视为存活：
> 1. **线程 `Thread.is_alive()`** —— 唯一独立于任务自述的硬信号；
> 2. **进度心跳 `_heartbeat` 新鲜** —— 抓"活着但卡死"（`proc.wait()` 卡住时线程仍 alive）；
> 3. **未超硬墙钟上限**（`transcode_max_seconds * 2 + 120s`）—— 兜底，防进度回调本身卡住
>    导致心跳永远"新鲜"。
>
> 配套：线程结束后有 120s 宽限期（等 finally 写完终态）；`_lifespan` 里起
> daemon janitor 线程（周期 300s）—— 光靠"登记新任务时顺手扫"在演示环境空闲时
> 没人清；`_prune_transcode_jobs()` 按 `max_stored_items` 硬上限兜底，但**绝不淘汰在跑任务**。
> 状态查询接口 `transcode_job_status()` 的同类 bug 一并修掉。
>
> 设计依据：鸿蒙 HiCollie 的 watchdog 周期判活 + 业务超时双机制、分级判死
> （`stuckTimeout` 告警、2 倍才判卡死）；Kubernetes 三探针分离（liveness 只查自身、
> readiness 查依赖、startup 给慢启动留宽限）；Neops Stuck Job Cleanup / bunqueue
> heartbeat + stall detection / PlayMolecule sentinel + 心跳超时——业界共识是
> **心跳 ≠ 业务进展**，必须区分 `heartbeat_at`（进程还在不在）与 `progress_at`（业务有没有前进）。
>
> `tests/test_transcode_job_sweep.py`（17 条）锁住行为，并用**变异测试**验证门禁本身有效：
> 逐处破坏 7 个关键判定（心跳停滞、硬上限、线程存活、sweep 豁免、状态查询、janitor 启动、
> 进度回调刷心跳），**7/7 全部被检出**。
>
> ⚠️ 教训：门禁最初写成了 `assert "_job_is_alive" in 源码切片`——函数上方的注释里
> 恰好含这个标识符，断言被注释满足，把真判定整段删掉测试照样绿（空转门禁）。
> **源码字符串断言只能当补充，行为必须走真实调用验证。**
> 另一条：心跳判定与硬上限判定最初被同一个测试用例覆盖，删掉任一条测试都绿
> （互相掩护）。拆成两条**各自只触发一条判定**的对照用例后双双检出。

### 22.3 CI 静态门禁

`pyproject.toml` 里固化 ruff 规则集：`select = ["S","B","F","E9"]`，忽略项都写了理由
（S603 list 形参无 shell=True、S311 重试抖动、S108 平台注入的只读凭据、B008 FastAPI 惯用法），
`tests/*` 额外忽略 S101/S105。基线已清零（`ruff check` → All checks passed）。

> **勘误（2026-12-04）**："基线已清零"曾一度不成立——`9c2a236` 引入了 2 个 S110。
> **已修复（2026-12-06）**：两处 `except Exception: pass` 改为 `_log.warning(...)`，
> `ruff check .` 重新清零。
> （`try`-`except`-`pass`），位于 `app/estimate_calibration.py:94` 与
> `app/transcode_service.py:2441`，尚未处理。

TeamCity 构建从 2 步扩到 4 步：安装依赖 → 跑测试 → 静态门禁（ruff）→ 依赖漏洞（pip-audit）。
`pip-audit` 需要联网访问 PyPI/OSV，离线机器上这一步会失败（门禁本意如此）。
当前 `pip-audit` 扫项目环境：**No known vulnerabilities found**。

**测试**：193 通过 / 5 跳过（新增斜纹几何 1 条、变体标签 1 条、变体输出改写 1 条）。
**文档**：README / TECHNICAL_REPORT 的多重水印小节按新口径重写，去掉"逐层叠加"表述。

## 23. 斜纹带字、隐形只嵌亮度、命名统一（2026-11-24）

用户对着 6 张变体图逐张看后的两条反馈：

> 「全屏斜纹还真的是全屏斜纹啊，字都没有？」
> 「隐形水印感觉会对背景造成影响，然后会影响画面」

### 23.1 全屏斜纹：只有线条不叫水印

旧实现 `_create_pattern_tile()` 只做 `geq` 斜线，**没有一个字**。名字叫"全屏斜纹"，
但用户看到的是一张规律条纹图 —— 既不像水印，也不说明归属。

现在斜纹层是两层合成的遮罩：

| 层 | 做法 | 强度 |
|---|---|---|
| 文字 | `drawtext → rotate → loop → tile → crop`，文案按角度旋转后平铺（`_create_tiled_text_layer`） | 255（主体） |
| 斜线 | 原 `geq` 斜纹，相位不变 | 80（底纹） |

单元格尺寸按字数估（`fs × (len × 1.10 + 2.2)`），旋转后的包围盒决定 cols/rows，`tile` 铺满后
`crop` 到画面尺寸。4096² 上实测 6×8 = 48 处水印，字号 98 px。

**踩坑**：`rotate` 的 `ow=rotw(iw)` 是错的 —— `rotw()` 的参数是**角度**而不是宽度。
写成 `rotw(iw)` 会得到 275×455 的怪图，后续 `crop` 直接报
`Invalid too big or non positive size`。正确写法 `ow=rotw(-0.523599)`。

**顺带修的视觉问题**：`geq` 原来只写 `a=`，`r/g/b` 恒为 255。overlay 走 straight alpha，
透明像素的 RGB 仍参与合成，结果是整幅微微泛白（实测 alpha=0 的像素 RGB 全是 255）。
现在 `r/g/b/a` 由同一个条件表达式给出，透明处 RGB 一起归零。

透明度默认从 0.12（斜线时代）调到 0.22（文字时代）：线条只铺 80/255，0.12 时浅色背景上
几乎读不出字。兜底规格 `fallback.py` 里斜纹的 0.35 同步降到 0.22。

### 23.2 隐形水印：只嵌亮度，别碰色度

`blind-watermark` 的 `embed()` 对 Y/U/V **三个通道都做** DWT-DCT 嵌入。色度通道分辨率低，
纯色/渐变背景上一点扰动就是肉眼可见的彩色斑块 —— 这正是"影响背景、影响画面"的来源。

改法：embed 之后只保留嵌入后的亮度，色度换回原图。实现上**不能**走
"BGR→YUV→换 UV→YUV→BGR"：cv2 的 8-bit 色度带 128 偏移量，饱和色来回转换会被裁掉几十个灰阶，
实测 testsrc2 上 PSNR 从 39.6 dB 掉到 26.9 dB，比不加还糟。
现在用"亮度差等量加到三通道"：`delta = Y(嵌入) - Y(原图)`，`原图 + delta` ——
三通道同加一个量，通道间差值（色度）完全不变。

| 指标 | 三通道全嵌（旧） | 只嵌亮度（新） |
|---|---|---|
| 最大像素差 | 16 | 7 |
| 平均像素差 | 2.27 | 1.71 |
| PSNR（4096² 实测） | 39.4 dB | 45.9 dB |
| 色度是否被改 | 是（彩色斑块） | 否 |

提取侧同步改成**只从 Y 投票**（`_extract_luma_only`）：库的 `extract()` 对 3 通道求平均，
U/V 现在是原图响应（等于噪声），一起平均会把分离度稀释到 1/3。这里沿用库的分块索引、
口令打乱、kmeans 二值化，只把 `extract_raw()` 的结果截成 Y 那一行；老的三通道产物一样读得回来。
两个 `wm_size` 都要设（`core` 的给 `extract_avg`、`WaterMark` 的给 `extract_decrypt`），
只设 core 的会报 `shape (96,) could not be broadcast to shape (0,)`。

**代价**：投票数从「3 通道 × 重复块」降到「1 通道 × 重复块」，抗重压缩下限从 640×360@q70
提到 **1600×900@q70**（实测 640×360、1280×720 均失败，1600×900 起 q80/q70/q60 全通过；
4096² 真实图 q60 仍 verified）。`MIN_ROBUST_PIXELS` 同步改为 1_440_000，
低于此值仍在结果里告警"重压缩后可能取不回"，不阻止出图。

### 23.3 命名统一：产物、压缩包、计划清单

| 位置 | 旧 | 新 |
|---|---|---|
| 压缩包 | `BEADS_PLAIN_watermarked.zip`（计划里 LLM 给的 `bundle.params.filename`） | `{stem}.zip`（中文标题 + 时间戳，与主产物同名） |
| 计划清单 | `yanlian-local-plan-{id}.json` / `yanlian-plan-{job_id}.json` | `{标题}_{时间戳}_计划.json`（`_plan_json_headers()`，RFC 5987 `filename*=UTF-8''…`） |
| 模拟执行输出 | `{stem}_yanlian.mp4` | `{stem}_演示.mp4` |

`Content-Disposition` 的 ASCII `filename=` 仍然保留（`plan-{id}.json`）作兜底，
中文走 `filename*`；HTTP 头只能 latin-1，不这么写会直接抛编码错误。

**测试**：193 通过 / 5 跳过（斜纹透明度断言 0.35 → 0.22；隐形水印往返用例改用 1600×900）。

## 24. 隐形水印做成两档可选项（2026-11-24）

用户原话：

> 「那干脆给用户两个选择，一个有点损伤画面，但是抗压缩强，一个就是不损伤画面的，命名标注清楚」

23.2 那一版把隐形水印统一改成"只嵌亮度"，画面干净了，但抗重压缩下限从 640×360 掉到 1600×900 ——
本质是拿鲁棒性换画质。这次不替用户做取舍，两档都留着，让用户按场景挑。

### 24.1 两档定义

| 档位 | style | 命名标签 | 嵌法 | 最大像素差 | PSNR | 抗 JPEG q:v8 |
|---|---|---|---|---|---|---|
| 护画质（默认） | `invisible` | `_隐形-不伤画质` | 只留嵌入后的 Y，色度逐像素回填原图 | 7 | 45.9 dB | 需 ≥1600×900 |
| 抗压缩 | `invisible_robust` | `_隐形-抗压缩` | Y/U/V 三通道全嵌（库原样） | 16 | 39.4 dB | 需 ≥640×360 |

`invisible_mod.embed(..., robust=False|True)` 一个开关，产物 `mode` 分别是 `dwt-dct` /
`dwt-dct-robust`，告警文案按档写清代价（"色斑" / "抗压缩较弱"），不再让用户猜。

### 24.2 自然语言怎么选

| 用户说法 | 出几张 | 结果 |
|---|---|---|
| 「加隐形水印」 | 1 | 护画质档（默认，画面几乎无损） |
| 「加隐形水印，要抗压缩的」 | 1 | 抗压缩档 |
| 「隐形水印两个都来一份」 | 2 | 护画质 + 抗压缩，并排对比 |

消歧在 `_implied_watermark_styles()`：两档同时命中时保留更具体的抗压缩档，
只有出现"两个都 / 两档都 / 各来一份 / 对比一下"这类词才两档并存。
`_BOTH_INVISIBLE_MARKERS` 与 fallback 里的同名常量保持一致，两层判定不能打架。

`MAX_WATERMARKS` 6 → 7：四角 4 + 斜纹 1 + 隐形 2 正好放得下。

### 24.3 提取端：不需要用户记得选的是哪档

`_extract_bits()` 同时算两种投票（`luma` 只 Y、`all3` 三通道），CRC 谁先过用谁；
都不过时返回 `all3` 的结果（投票多、误报低）。好处有两条：
- 用户不必记住产物是哪档，`scripts/verify_invisible_watermark.py` 也不用传参；
- **老产物（三通道全嵌）继续可读**，不存在历史不兼容。

### 24.4 测试

- `test_invisible_two_tiers_trade_off_chroma_for_robustness`：两档的差别必须落在像素上 ——
  色度差 >2 的像素占比，护画质档 ≈0%、抗压缩档 ≈12.6%（那一片就是肉眼看到的色斑）；
  两档都要能从无损 PNG 取回载荷；告警按档区分（护画质 640×360 会提示"建议 ≥1600×900"）。
- `test_invisible_has_two_tiers_with_clear_labels` / `test_invisible_tiers_have_distinct_warnings`
  / `test_planner_prefers_robust_tier_without_dropping_it`：三种说法的产出与告警。
- 变体标签断言补 `_隐形-抗压缩`；`test_watermark.py` 的隐形告警断言改成新文案（仍含 DWT-DCT）。

共 197 通过 / 5 跳过，`ruff check` 全过。

---

## 25. 全屏斜纹"没有文字"的第二次定位（2026-11-24 收尾）

### 25.1 现象与量化证据

用户在站点上跑「图片全屏斜纹水印（不靠谱队）」，拿到的 4096² 产物是**满强度白斜线、一个字都没有**，
而本地同一份代码、同一条 `transcode()` 链路（`_tmp_real_e2e.py`）产出的图斜排文字清清楚楚。

把两张图放在一起量，结论就没有歧义了：

| 指标 | 站点产物 | 本地当前代码 |
|---|---|---|
| 45° 相位峰值差 `p2p`（spacing=91） | **17.33** | **3.42** |
| alpha≥200 的"文字像素" | 0 | 11757（800×600 素材，占 2.45%） |

- 底纹线的 alpha 只有两种取值：带字时 80/255、不带字时 255/255。乘 opacity 0.22 后
  相位差分别是 ≈3.4 与 ≈17 —— 站点那份正好是"不带字"那一档，而且是**当前代码不可能产生**的形态
  （当前代码对 `tiled` 强制带字，`line_alpha` 恒为 80）。
- 站点用的还是 LLM 计划（产物标题是原始 prompt，而 fallback 会归一成"图片水印"），
  说明两侧代码版本不同：本地已含 22:06 的 `4714fb9`，站点那份没有。

**结论：站点跑的是旧代码，产物时间 22:27 在提交之后，但进程/部署没有跟着更新。**
处理办法是更新代码并重启服务；本次同时把"空文案"这一条路彻底堵死，避免旧形态再出现。

### 25.2 两处兜底（即使上游传空也不退化）

1. `_prepare_watermark_asset`：`text = str(params.get("text") or "").strip()`。
   旧写法 `params.get("text", DEFAULT)` 救不了"有这个键但值是空串"——而 LLM 计划恰恰常给空串。
2. `_create_pattern_tile`：`style == "tiled"` 且文案为空时回落到 `DEFAULT_WATERMARK_TEXT`。
   放在生成函数里是双保险：以后有人新增调用点也不会漏。

其余样式（`text` / `image`）保留"空文案 = 不加字"的老行为，不受影响。

### 25.3 文案清洗：括号不算水印内容

`图片全屏斜纹水印（不靠谱队）` 走 `水印[：:\s]*(.+?)$` 会把 `（不靠谱队）` 整段抓出来，
连全角括号一起烧进画面。`_extract_watermark` 现在统一剥掉首尾的
`（）()【】[]「」『』""`，剥空则落默认文案。

### 25.4 回归用例

`tests/test_image_watermark.py::test_tiled_pattern_always_ships_text`：
传 `text=""` 走 `_prepare_watermark_asset`，断言返回文案非空，并从素材 RGBA 的 alpha 里
分别数"线像素（60–100）"与"字像素（≥200）"，任一层缺失即失败。
上一版测试只校验文件名与数量（`_全屏斜纹.png` 存在就算过），正是这一处漏了 bug。

共 198 通过 / 5 跳过，`ruff check` 全过。

---

## 26. 下载"没到 1 小时就失效/被删"的三处时间口径（2026-11-24）

### 26.1 现象

用户反馈下载的东西还没到 1 小时就没了。实际有三条独立的时间线，此前互相打架：

| 时间线 | 配置项 | 修复前 | 修复后 | 作用 |
|---|---|---|---|---|
| OBS 对象存活 + 跨域签名 | `SIGNED_URL_TTL_SECONDS` | 3600（代码）/ 600（文档） | 3600 | 到期删对象 |
| 内存票据 / 任务结果存活 | `STORE_TTL_SECONDS` | 3600 | 3600 | LRU + TTL 淘汰 |
| **同源票据 URL 的 HMAC 签名** | `DOWNLOAD_TTL_SECONDS` | **600（10 分钟）** | **3600** | 用户**实际点击**的链接 |
| 预览链接 | `PREVIEW_URL_TTL_SECONDS` | 600 | 600 | 只签名不删源 |

### 26.2 真正的 bug

前端按"同源优先"用 `file_url`（`_ticket_url()` → `_download_url()`），而
`_download_url()` 旧代码只按 `download_ttl_seconds=600` 签名。于是：

> OBS 对象还在、内存票据也还在，用户点的那条链接**10 分钟就先过期**，
> 403「下载链接已失效」——观感就是"没到 1 小时就被删了"。

跨域 `download_url` 签的是 3600s，同源 `file_url` 签的是 600s，同一个产物两条链接
寿命差 6 倍，而页面/条款全在承诺 1 小时。

### 26.3 修复

1. `DOWNLOAD_TTL_SECONDS` 默认 600 → **3600**，与承诺一致（`.env.example` 同步）。
2. `_download_url()` 取 `min(download_ttl, store_ttl, signed_url_ttl)`：任何一项被调小，
   链接寿命都跟着缩，绝不会出现"链接有效但对象已删"的 404。
3. 文档口径统一：README / TECHNICAL_REPORT / UPDATE_NOTES §2 的"（默认 600s）"全部改为 3600s。

### 26.4 运维提示（云端 env 需自查）

代码默认已是 3600，但**云端 `.env` 若照旧文档显式写了 `SIGNED_URL_TTL_SECONDS=600`，
默认值救不了它**——对象仍会 10 分钟被删。检查线上 env，确认：

```
SIGNED_URL_TTL_SECONDS=3600
DOWNLOAD_TTL_SECONDS=3600
AUTO_DELETE_AFTER_EXPIRY=1
```

### 26.5 测试

`tests/test_same_origin_download.py::test_ticket_url_lives_as_long_as_the_one_hour_promise`：
断言默认签名寿命 ≥3500s；并分别把 `signed_url_ttl_seconds` / `store_ttl_seconds` 调小，
断言链接寿命随之缩短（防止再次出现"链接比对象活得久"或"10 分钟就过期"）。

---

## 27. 全面审计后的 12 项修复（2026-11-25）

> 完整清单与复现细节见 `docs/全面审计报告_20261125.md`。本次只动本机代码，
> **未推送、未重启云端服务**。修复后 `pytest` 214 通过 / 5 跳过，`ruff check .` 全过。

### 27.1 会直接坏功能的三项

- **同源下载拿错桶（H1）**：5 个同步媒体端点（缩放 / GIF / 帧 ZIP / 裁剪 / 高光）产物用
  `done/` 前缀，票据只认 `output/`，点下载就去上传桶找 → 404。现按 `output/` + `done/`
  双前缀判成品桶，并加参数化测试。
- **视频隐形水印烧成滚动明字（H2）**：产品口径是视频根本不给这个功能，但滚动位置会绕过
  早退走 drawtext。现入口连文案一起清空 + 滤镜分支排除隐形两档，四种组合参数化回归。
- **裁剪 + 水印组合丢裁剪（M5）**：一份计划里同时有 `media.clip` 与 watermark 时，
  旧代码走进通用编码分支，`media_op` 被静默忽略。现把裁剪真正执行成中间文件，
  编码链以它为输入、按裁剪后时长算码率；裁剪失败显式报错，绝不拿整片冒充。

### 27.2 OBS 层四项

- **上传管道阻塞（H3）**：上传不再 `capture_output=True` 吞进度条，改 `stderr_to_file=True`
  写临时文件；stdout 导 `DEVNULL`，但保留 stderr 里的 403/ExpiredToken 供自愈。
- **凭证过期统一自愈（M3）**：以前只有上传会识别 403；现在 `_obsutil` 统一包装，
  sign/download/list/du/rm 任一条命令发现凭证过期都强制刷新并重跑一次，thread-local 防递归。
- **配置并发写（M4）**：刷新凭据加写锁、临时文件名带 pid/thread、原子替换；
  配额探测按桶 single-flight，并发请求不再各自跑一遍 `du`/`ls`。
- **删除任务重启丢失（H5）**：待删队列落 `pending-deletes.json`，同 key 去重 + seq 校验 +
  失败重试，服务重启后按原 deadline 继续删，兑现"1 小时过期即删"。

### 27.3 鉴权与工程化五项

- 票据两套 LRU 同步淘汰（M1）：命中也 `move_to_end`，淘汰索引时同步清存储侧 token。
- 代理层强制覆盖 `X-Real-IP`（M2）：客户端伪造 IP 绕限流的口子堵上。
- 文档水印上限 6 → 7（M6）；`static/app.js` 版本串补到 `20261124b` 并纳入测试（M7）。
- ruff py311 语法错误（H4）：f-string 复用外层引号改为局部变量。
- 技术报告 §7.2 的 STS 描述改正：不再写"通过 MCP 从全局凭证库同步"，
  实际是"重读本地注入凭据文件 + 上传/签名等链路 403 自愈一次"。

---

## 28. 配额误报「已用 16.9 GB」：统计口径用错了命令（2026-11-25）

### 28.1 现象

站点提交任务被拦：

> 存储桶已用 16.9 GB，超过 10 GB 拦截阈值，请先清理过期产物再提交。

但 OBS 控制台里两个桶加起来不到 2 GB。

### 28.2 根因（代码侧，已确认）

1. **用错了命令**：华为云 obsutil 的官方统计方式是
   `obsutil ls obs://bucket -du -limit=0`（输出 `[DU] Total bucket size: …`），
   代码却用了 `obsutil du`。不同构建下 `du` 是否存在、语义是否包含历史版本/分片
   都不确定，拿到的数字不可解释。
2. **回退分支等于在对象名里找大小**：`du` 失败后走 `ls -s`，再对每行做
   「数字 + 单位」正则求和。而华为 obsutil 的 `-s` 是**精简输出、只留对象名**，
   压根没有大小列。对象名里一旦出现 `…_1080p`、`frame_20260101GB.png` 这类片段，
   就会拼出几 GB 甚至 PB 级的假容量。
3. **汇总行解析太宽**：旧 `_parse_obs_total_size` 只要求行内含 `total`，
   再抓第一串「数字+单位」，`Total number is: 1342` 也能被当成容量。
4. **同桶双算**：上传桶与成品桶配成同一个名字时，用量会被加两遍。

### 28.3 修复

- 统计改为官方口径，按可靠性逐级回退，每一步都打日志（便于下次对账）：
  1. `ls obs://bucket -du -limit=0 -bf=raw` → 纯字节，直接采用；
  2. `ls obs://bucket -du -limit=0` → `[DU] Total bucket size: 16.88GB`；
  3. `ls obs://bucket -limit=0 -bf=raw` → 只累加「日期 + 纯字节 + 存储类 + 32 位 ETag」的对象行；
  4. 全部失败 → `None`（配额闸放行并告警），**绝不用猜出来的数字拦人**。
- 汇总行只认 `[DU] Total (bucket|prefix) … size:` 与 `Total size of (bucket|prefix) …:`，
  不再"含 total 就抓数字"。
- 双桶同名只算一次；报错文案带上分桶明细，例如
  `已用 11.00 GB（up-bucket 1.00 GB，done-bucket 10.00 GB）`，
  转码结果里的 `obs_usage` 也新增 `buckets_mb`。
- 新增只读诊断脚本 `scripts/obs_usage_report.py`：按桶 + 按前缀（`input/` / `output/` /
  `done/`）打印真实占用，并附 `obsutil stat` 原始输出；不删除任何对象。

### 28.4 如果修复后数字仍然很大

那说明桶里确实有 16.9 GB，只是控制台没体现。按顺序排查：

1. 控制台「存储用量」**按天更新**，刚跑完的大批量产物还没计入；
2. 开过**版本控制**：覆盖写会保留历史版本，`obsutil ls -v` 能看到；
3. **未完成的分片**：对象列表里看不见，但仍占容量，`obsutil stat` 的容量与对象数会对不上。

定位命令（只读）：

```bash
uv run python scripts/obs_usage_report.py
obsutil stat obs://<bucket>                       # 对象数 + 各存储类型容量
obsutil ls obs://<bucket>/output/ -du -limit=0    # 单个前缀的真实占用
obsutil ls obs://<bucket> -v -limit=20            # 是否有历史版本
```

确认前缀后再手工清理（脚本不会替你删）：

```bash
obsutil rm obs://<bucket>/output/ -r -f
```

### 28.5 测试

新增 `tests/test_obs_usage.py`（13 条）：

- 官方三种汇总行都能解析（raw 字节 / `16.88GB` / `Total size of bucket is: 200B`）；
- `Total number is: 1342`、空输出不会被当成容量；
- `ls -s` 精简对象名（含 `…20260101GB.png`）**不得**被求和；
- 探测顺序必须是 `ls -du -bf=raw` 优先，超时 ≥180s；
- 解析失败返回 `None`（放行），不误拦；
- 双桶同名只算一次；报错含分桶明细。

## 29. 数据轨补齐 + 图片水印尺寸自适应（2026-11-26）

### 29.1 现象

用户验收带图片水印的 HDR 视频时提了两件事：

1. 「丢了一条元数据轨」—— 源文件是 `hevc / aac / data(mett)` 三条流，
   成品只剩 `hevc / aac`；
2. 「偏大」—— 右下角 logo 铺了 384×384，在 1080p 画面上吃掉接近 1/5。

### 29.2 数据轨为什么必须靠字节级搬运

`mett` 是鸿蒙/Android 相机写入的逐帧 EIS 防抖元数据（`codec_type=data`，
载荷以 `com.android.camera.eisFrameVideo` 开头，实测 1076 帧 × 3052 B = 3.28 MB）。

FFmpeg 的 mp4 复用器**写不出** codec 为 none 的轨：

- `Could not find tag for codec none in stream #2`；
- `-tag:d mett`、`-strict -2`、`-movflags +use_metadata_tags` 全被拒；
- `-f mov` 能写出来，但标成占位 `stts`，再转回 mp4 依旧被拒；
- `-f ipod` 连 HEVC 都不支持。

所以新增 `app/mp4_tracks.py`，直接改字节：

1. 读源 `stsz/stsc/stco`，把全部样本拼成**一个 chunk**；
2. 重建 trak（只换 `stsc` 成单条 `(first_chunk=1, samples_per_chunk=N, sdi=1)` 和 `stco`）；
3. 追加到成品 `moov` 末尾，原有 trak 的 `stco/co64` 整体 `+delta`；
4. 样本作为新 `mdat` 追加到文件尾；
5. `track_id` 撞号就换号，并同步 `mvhd.next_track_ID`。

**坑：stco 的相对偏移要穿过 4 层盒头** —— `trak(8) + mdia(8) + minf(8) + stbl(8)`。
少算一层，值就写到别的字段上，表现是 ffprobe 显示数据轨 `pos=0`，
导出的 "mett.bin" 其实是整个 mp4 的头部。同时 `new_stco` 载荷必须是
`">III"`（version/flags + entry_count + 1 个 offset），写成 `">IIII"` 同样错位。

失败绝不改成品：先写 `dst + ".datatrack.tmp"`，再 `os.replace`。
超 2 GB 直接跳过（防 OOM）。

### 29.3 水印尺寸改为自适应

旧实现：`scale='min(画面宽/5, iw)'`，1080p → 384px。

新实现（`_watermark_scale_filter`）：

```
目标长边 = clamp(round(画面短边 × 0.22), 64, 576)，取偶数
素材长边 < 目标 → 不放大，保持原尺寸
否则按比例把素材长边缩到目标，短边跟随
```

- 1080p → 238px；360p → 78px；4K → 474px；
- 竖版素材 200×600 → 80×238（长边对齐），不是 238×714；
- 取偶数是硬要求，yuv420p 半像素采样会让奇数宽高边缘错位；
- ffprobe 探不到素材尺寸时回退 `scale='min(238,iw)':-2:flags=lanczos`，不抛异常。

### 29.4 顺带修正的日志口径

`[Transcode] running ffmpeg (encode)` 以前只要有 HDR 就打 `+ HDR tone mapping`，
但 `preserve_hdr=True` 这条路上根本没做 tonemap（只是搬运色彩元数据）。
排查时会把「HDR 原样保留」误判成「被转成 SDR」。现在分两种措辞：
`+ HDR 原样保留` / `+ HDR tone mapping`。

### 29.5 实测

同一段 `VID_288` 1080p30 HLG 素材端到端重跑：

| 项 | 结果 |
| --- | --- |
| 流 | 3 条（hevc / aac / data mett），`data_tracks_preserved: 1` |
| mett 载荷 MD5 | `639dee8f…`，与源逐位一致 |
| 18s 处帧 MD5 | `4902ef2…`，与源一致 |
| 音轨 MD5 | `0ba9fc28…`，未变 |
| HDR | `arib-std-b67 / bt2020 / yuv420p10le / hevc Main10` 全部与源一致 |
| 水印 | `scale=238:238`，bbox 高 236 行，下边距 44px |
| 体积 | 61.3 MB → 32.29 MB |

### 29.6 测试

新增 `tests/test_mp4_tracks.py`（11 条）：

- 无数据轨时必须**纯 no-op**（成品字节完全不变）；
- 源损坏 / 源缺失不得改动成品；
- 水印尺寸按画面短边算，并夹在 [64, 576]；
- 小素材不放大；竖版保比例；探不到尺寸回退表达式。

全量：`290 passed, 5 skipped`。

## 30. 图片/视频格式转换：补齐独立入口（2026-11-28）

### 30.1 原来缺什么

两项能力都"底层有、没入口"：

| 能力 | 卡在哪 |
| --- | --- |
| 图片 png/jpg/webp | `/api/image/resize` 明确拒绝纯格式转换（`main.py`：无尺寸参数直接 400）；计划链路里 `out_ext` 恒等于源格式 |
| 视频换容器 | 产物扩展名写死 `output_filename = f"{stem}.mp4"`，`-movflags +faststart` / `-tag:v hvc1` 无条件加 |

### 30.2 做法：一个 `format` 参数贯穿到底

不新造工具，复用已有的转码步骤，只加一个目标格式参数：

- `models.py` 提供共用白名单与归一化：
  `IMAGE_OUTPUT_FORMATS = (png, jpg, webp)`、`VIDEO_OUTPUT_FORMATS = (mp4, mkv, mov)`，
  别名收敛 `jpeg→jpg`、`matroska→mkv`、`quicktime→mov`、`m4v→mp4`；
  非法值返回空串（= 保持源格式），绝不硬塞扩展名产出坏文件。
- 放在 `models.py` 而不是 `transcode_service.py`：`planner` 做参数净化时要用同一份定义，
  而 `transcode_service` 已经反向 import `planner`，写在任一侧都会成环。
- 图片分支：`out_ext` 取目标格式，走既有编码器映射（`.png→png`、`.jpg→mjpeg q2`、
  `.webp→libwebp q92`）；转 JPG 时提示"不支持透明通道，需要透明请选 PNG/WebP"。
- 视频分支：扩展名取目标容器；`-movflags` 与 `-tag:v hvc1` 只在 mp4 下加。

### 30.3 只换容器不重编码（对齐客户端 `shouldStreamCopy()`）

`remux_to_container()` 用 `-c copy` 直通，条件从严：

- 必须有目标容器且与源扩展名不同；
- 不得有水印、裁剪、高光、GIF；
- 不得指定 `max_size_mb` 或非 source 分辨率。

任何一条不满足就退回常规编码（remux 失败也自动回落，不会让整单失败）。
刻意只 `-map 0:v:0 -map 0:a? -map 0:s?`：`-map 0` 会把相机写的 mett 数据轨带到
matroska 复用器里，而它认不出 `codec=none`，直接报错；mp4 目标的数据轨仍由
`mp4_tracks` 在编码/remux 后补回。

流拷贝的附带好处：HDR 色彩元数据原样保留，比"解码再编码"更可靠。

### 30.4 入口与提示词

- 首页加「格式转换」折叠组（6 个快捷项：图片 PNG/JPG/WebP、视频 MKV/MOV/MP4），
  复用 `.starter` 的 `data-prompt` 机制，点击只填输入框、不自动提交；折叠是为守住
  P2-04 的手机端信息密度。
- 规则引擎 `_extract_target_format()` 只认"动词 + 格式名"（转成/换成/导出为/保存为…），
  不做裸格式名扫描 —— "把 png 压到 2MB" 里的 png 是源格式，当目标格式会白白重编码。
- 目标格式同时计入转码意图：用户只说"转成 MOV"时没有任何体积关键词，
  漏这条会落进"默认压缩"分支，偷偷改掉用户没要求的画质。
- 两侧 LLM 提示词同步：`format` 可选值、以及"只填 format 别填体积"的约束。

### 30.5 按用户口径砍掉的一条

客户端主页"选文件后自动选中该媒体类型第一个格式"这条**不移植**：
本项目没有格式选择器，格式由大模型从自然语言里解析，默认仍是"保持源格式 / MP4"。

### 30.6 测试

新增 `tests/test_target_format.py`（45 条）：格式归一化、别名、非法值、
参数净化三层不丢 `format`、容器专属参数收口、HDR 下换容器仍保 10bit HEVC、
remux 四种阻断条件、意图识别与"裸格式名不误判"。

全量：`341 passed, 5 skipped`（5 条 skip 是需要真 ffmpeg 的用例，
本机 FFMPEG_PATH 指向 Linux 的 `/usr/local/bin/ffmpeg`，需在 129 上跑）。
