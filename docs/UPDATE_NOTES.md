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
- 所有对外签名链接为**短时**：`SIGNED_URL_TTL_SECONDS`（默认 600s；obsutil 要求 ≥60s）。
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
| `SIGNED_URL_TTL_SECONDS` | 短时签名有效期（秒，≥60） | 600 |
| `AUTO_DELETE_AFTER_EXPIRY` | 过期后自动删除对象 | 1 |
| `MAAS_BUKAOPU_KEY` | 华为云 MaaS 独立 API Key（优先） | 空 |
| `MAAS_BUKAOPU_BASE_URL` | MaaS 端点 | `https://api.modelarts-maas.com/openai/v1` |
| `MAAS_BUKAOPU_MODEL` | MaaS 模型 | `deepseek-v4.1-flash-1017` |
| `MAX_UPLOAD_MB` | 单文件上传上限 | 2048 |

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
