# 项目记忆（AGENTS.md）

> 本文件记录这个项目的环境事实与协作约定，供后续会话直接使用。
> 最近更新：2026-12-13（拉取奇数尺寸修复 + 129 终态回调留痕，见第十二节）。
>
> **入库说明（2026-12-06）**：本文件已从 `.gitignore` 移出并入库。仓库是 public 的，
> 因此**环境事实表只保留协作所需的结构信息，不含可定位到具体机器的值**：
> 公网 IP、SSH 别名、本机绝对路径、内部邮箱域名一律不写。部署时按项目根的
> `deploy/` 模板与本机 `.env` 取值；需要具体值时问维护者，不要从仓库里翻。

## 一、协作约定（先读这个）

1. **不清楚就直接问**，不要猜、不要擅自替用户做决定——尤其是账号、目录、权限、凭证、是否对外开放服务。
2. **动手前先查现状**：系统里已有哪些用户、目录属主与权限、现有配置与备份，再决定怎么做。
3. **不要新建系统用户**，不要 `chown` 整个项目目录，不要改他人 shell/密码字段，不要复制 SSH 私钥到别的用户目录。
4. **破坏性操作先备份**；同一台机器上失败两次就停下来问，不要连续试探。
5. **公网服务默认保持关闭**，需要开启先问。
6. **敏感数据不进 GitHub**：`.env`、`data/`、`.obsutilconfig`、`session-state.json`、`.workbuddy/` 一律排除；同步代码必须显式排除 `.env`。
7. **每次修改完成必须提交**：代码/文档/测试改完并验证后，主动 commit + push，不等提醒；提交前只 `git add` 明确文件、检查 `git diff --cached` 无凭证。
8. **提交签名用团队 SSH 密钥**（已写入本仓库 git config，无需重配）：
   - `user.signingkey` 指向团队签名公钥（`.ssh/bukaopu_team_ed25519.pub`），`gpg.format = ssh`，`commit.gpgsign = true`
   - 推送 GitHub 用 `github_ed25519`（认证）；`bukaopu_team_ed25519` 是**签名**密钥，两者不是同一把。
   - **PowerShell 中文提交会乱码**：`git commit -m "中文"` 与 `git log | Out-File` 都会把 UTF-8 当 GBK 转。中文提交信息一律 `git commit -F <UTF-8 文件>`；验证用 `cmd /c "git log -1 --format=%B > 文件"` 再读，不要用 PowerShell 管道判断乱码。
   - main 分支禁止 force push，amend 只能在未推送的本地提交上做；推送前 `git fetch` + `git rev-list --left-right --count origin/main...HEAD` 核对。

## 二、环境事实

> 具体地址、别名、路径不入库（public 仓库）。下表只写「有什么」不写「在哪里」。

| 项 | 值 |
|---|---|
| 项目名 / 队伍名 | bukaopu（**是项目名，不是 Linux 用户**） |
| GitHub | `HSDC25/Huawei-ICT-Academy`（**公开**，main 分支；2026-12-01 起） |
| 中间机 | x86_64 Ubuntu 22.04，用户 **ubuntu**（自带 GitHub 密钥）；地址与 SSH 别名问维护者 |
| ARM 生产机 | aarch64，ffmpeg 在 `/root/ffmpeg-n9.0-latest-linuxarm64-gpl-9.0/bin/` |
| 服务运行账号 | **ubuntu**（不要用 yanlian，也不要新建 bukaopu 用户） |
| 服务单元 | `bukaopu.service`（中间机目前**公网已关闭**） |
| 反向代理 | Caddy 2.11，`/etc/caddy/Caddyfile` |
| OBS | 华为云，`obsutil` 5.8.9（只读 `/etc/passwd` 里的家目录，需 `~/.obsutilconfig`） |
| ffmpeg | 中间机用 `/usr/local/bin/ffmpeg`（n9.0.2 x86_64）；ARM 用各自 arm64 构建 |
| 部署目录 | 项目根的 `deploy/` 是模板；现网路径见模板内的 `User=` / `WorkingDirectory=` |

## 三、这次的教训（2026-11-26）

- 同步代码没排除 `.env`，覆盖了服务器原始配置（没有备份）→ 以后同步必须排除，且先备份。
- 没查现有用户就新建 `bukaopu` 用户并 chown 全部文件 → 账号体系被搞乱，全部回滚为 ubuntu。
- 为让新用户跑 git，复制私钥、改 shell、改密码字段 → 多余且危险，私钥副本必须删除。
- 反复用错误账号/密钥试 SSH，疑似触发 fail2ban 把本机 IP 封了 → 失败两次就停手问，不要硬试。
- 在服务器上拉 GitHub 很慢/失败时，可以改从本机 `git push` 到服务器，或先在本机打好 bundle 再传。

## 四、文档口径（2026-11-30 对齐）

- `README.md` / `TECHNICAL_REPORT.md` 已按 `main` @ `4570f5a` 重写：主链路是真实 FFmpeg + OBS，`/api/jobs` 才是模拟；旧「未接 OBS / DevBridge」口径已清除。
- 本机 `.env` 只有 LLM + `DOWNLOAD_SECRET`，**缺 ACCESS_TOKEN 与 OBS 凭证**，跑不了真实上传/转码；补齐前不要误判为代码 bug。
- 部署模板已统一（2026-12-01）：`deploy/` 只剩 `bukaopu.service`（`User=Group=ubuntu`）与 `Caddyfile.129`；`yanlian.service` 已删除，fail2ban 的 jail/filter/日志路径统一为 bukaopu。**仅模板层修改，服务器现网未动**，启用前需在目标机验证并 reload。
- 测试基线：全量 **621 passed / 6 skipped**（2026-12-12，含拆分式部署 B 的转发门禁）；少量用例因未入库的大文件样本跳过。
- `uvx ruff@0.14.4 check .` 已**清零**（2026-12-06 修掉 `9c2a236` 引入的 2 个 S110：把两处 `except Exception: pass` 改为记 warning）。新增 `try`/`except` 时不要静默吞异常——预估长期偏保守这类问题查不出原因就是因为它。
- 已知缺陷（**2026-12-06 已修复，经过三轮**）：`_sweep_transcode_jobs()` 曾定义但无调用点，废弃任务记录会驻留内存。三轮分别是——
  1. **接线**：在 `start_transcode` 的登记入口（`_idem_lock` 内）调用。
  2. **修误删**：原实现只按登记时间判过期，而 `store_ttl_seconds` 默认 3600s < `transcode_max_seconds` 默认 7200s，长任务会被误删（`_run_transcode_job` 里 `_transcode_jobs.get(job_id)` 拿到 None，结果静默丢失）。第二版改成"只清终态"。
  3. **修泄漏**（用户指出："怎么判断任务到底是死了还是只是比较复杂在跑"）：第二版仍有漏洞——status 是任务自己写的，线程崩了（finally 里 `_settle_fingerprint` / `release` 抛异常、或被 daemon 连带终止）就不写终态，记录永远停在 `running`。等于把"误删在飞任务"换成了"永久泄漏"。
- **最终方案：`_job_is_alive()` 三层存活信号**，任一成立即视为存活（宁可多留一条，不能删掉在跑的任务）：
  1. **线程 `Thread.is_alive()`** —— 唯一独立于任务自述的硬信号；
  2. **进度心跳 `_heartbeat` 新鲜** —— 抓"活着但卡死"（`proc.wait()` 卡住时线程仍 alive，但业务没前进）；
  3. **未超硬墙钟上限**（`transcode_max_seconds * 2 + 120s`）—— 兜底，防进度回调本身卡住导致心跳永远"新鲜"。
  配套：线程结束后 120s 宽限期（等 finally 写完终态）；`_lifespan` 起 daemon janitor 线程（周期 300s，只靠"登记时顺手扫"在演示环境空闲时没人清）；`_prune_transcode_jobs()` 按 `max_stored_items` 硬上限兜底但**绝不淘汰在跑任务**；状态查询接口 `transcode_job_status()` 的同类 bug 一并修掉。
- **设计依据**（联网核查 + 鸿蒙 MCP）：鸿蒙 HiCollie 的 watchdog 周期判活 + 业务线程超时双机制、分级判死（`stuckTimeout` 告警、2 倍才判卡死）；K8s 三探针分离（liveness 只查自身、readiness 查依赖、startup 给慢启动留宽限）；Neops Stuck Job Cleanup / bunqueue heartbeat+stall detection / PlayMolecule sentinel+心跳超时。**业界共识：心跳 ≠ 业务进展，必须区分 `heartbeat_at`（进程还在不在）与 `progress_at`（业务有没有前进）。**
- **门禁有效性用变异测试验证**：逐处破坏 7 个关键判定，**7/7 全部被检出**。过程中查出两个门禁缺陷（详见 `docs/UPDATE_NOTES.md` 22.2）：
  - **空转门禁**：源码字符串断言被上方注释里的同名标识符满足，删掉真判定测试照样绿。→ 改为**真实调用接口**验行为。
  - **判定互相掩护**：心跳判定与硬上限判定被同一用例覆盖，删任一条都绿。→ 拆成两条各自只触发一条判定的对照用例。
  - 教训：**源码字符串断言只能当补充，行为必须走真实调用；关键分支要保证每条都有独立用例。**

### 2026-11-30 前端两处 bug 修复（用户截图定位后确认）

- **免责声明串台**：`resetTranscode()` 没清理动态插入的 `.transcode-disclaimer`，先做高光再做普通转码时残留。新增 `clearHighlightDisclaimer()`，在 `resetTranscode()` 和 `runTranscode()` 入口各调一次（直接点"重新转码"不走 reset）。
- **"未上传源视频"提示泄漏**：计划生成于上传之前时写入该提示，`normalize_plan` 原样保留 + fallback 用默认 `kind="sample"` 重算又生成一次，执行成功后仍显示。修法：`planner.py` 加 `_is_stale_upload_warning()` 过滤（判据 `upload_id` 且 `kind != sample`）；`main.py` 执行入口用上传记录覆盖 `media.kind`/`upload_id`，`_run_transcode_job` 合并警告处再兜底过滤一次。
- 回归：`tests/test_stale_warning.py`（4 条）；Ruff 全过。
- **遗留**：截图里免责声明文字与当前 main 不一致（旧文案"发现模型按帧自动筛选"），说明 ARM 设备部署版本落后或浏览器缓存旧 JS；本次未处理，需单独确认部署。

## 五、2026-12-01 仓库转公开与隐私治理

- 全历史敏感扫描（1033 个文本 blob）干净：唯一命中是 `tests/test_security.py:31` 的测试假密钥；`.env` 从未入库。
- 历史邮箱已用 `git filter-repo --mailmap` 全部改为 no-reply（个人邮箱与内部域名共 95 个已清除）；改写前的裸仓库备份留在本机仓库目录之外，未入库。
- 强推前发现远端多出一个未知提交 `59f95b9`（当晚 23:09 的转码优化，8 文件 221 行）。**不要直接强推覆盖**：已 cherry-pick 保留后强推。教训：强推前必须 `ls-remote` + `fetch` 核对远端 HEAD。
- 本机 GitHub 通道优先用 **SSH**（`git@github.com`，密钥 `github_ed25519`），已验证可用；HTTPS 走 GCM 会因 `~/.gitconfig` 里带空格路径报 `C:/Program: No such file or directory`，且 `schannel` 易提前断连。临时绕过：`git -c credential.helper= -c credential.helper=manager`。
- 仓库已转 public；已启用 Secret Scanning + Push Protection + Dependabot；main 分支保护设置为禁止 force push / 删除。
- `git filter-repo` 会删除 origin remote，改写后必须重新添加。
- **⚠️ 上述"全历史扫描干净"的结论口径不足（2026-12-10 发现）**：那次扫描只覆盖了密钥/token/邮箱，**没有覆盖公网 IP、内网/沙箱绝对路径、运维主机邮箱**。实际存在明文泄露（均在 public 仓库、且从初始提交 `8234492` 起就在历史中）：
  - `app/config.py` — `PUBLIC_BASE_URL` 默认值写死 129 公网 IP（代码本身支持用同名环境变量覆盖）
  - `deploy/Caddyfile.129` — `email` 与 `default_sni`
  - `deploy/env-recovery/obs_sync_to_129.sh` — `HOST` / `KEY`（私钥**路径**，内容未入库）/ `ENV`（沙箱绝对路径）
  - `deploy/fail2ban-jail.local` — `ignoreip` 里的两个公网 IP
  - `docs/OBS_DIRECT_UPLOAD_PLAN.md` — 多处回调/CORS 示例
  - 泄露面是「机器地址 + 邮箱 + 目录结构 + 私钥文件名」，**凭证内容未入库**。
  - **2026-12-10 处置**：用户要求「当前改掉、历史不管」（服务器即将到期并迁移）。已清理**工作区全部入库文件**：
    - `app/config.py`：`PUBLIC_BASE_URL` 默认值改为空串；未配置时 `scripts/send_access_email.py` 明确报错，不再拼错误链接。**部署新机时必须在 `.env` 配 `PUBLIC_BASE_URL`，否则发信功能不可用。**
    - `deploy/Caddyfile.129`：改为 `<PUBLIC_HOST>` / `<ACME_EMAIL>` 占位符，文件头写明要替换。
    - `deploy/fail2ban-jail.local`：`ignoreip` 改为 `<维护者固定出口IP>` 占位符。
    - `deploy/env-recovery/` 四个脚本：沙箱实例路径改由 `BUKAOPU_PROJ` 注入（空值安全跳过）、同步脚本主机/私钥/`.env` 路径改由 `OBS_SYNC_HOST` / `OBS_SYNC_KEY` / `OBS_SYNC_ENV` 注入（`${VAR:?}` 必填）、DevBridge 主机改由 `DEBRIDGE_HOST` 注入。**迁移时先设这些变量再跑。**
    - `docs/OBS_DIRECT_UPLOAD_PLAN.md`、`docs/UPDATE_NOTES.md`、`docs/MEDIA_EXTENSION_PLAN.md`：具体地址/路径改为 `<公网主机地址>` / `<沙箱项目目录>` / `<本地验收素材目录>`。
    - 保留（有意）：`feedback@hsdc.cloud`（协议/隐私页的**产品公开联络邮箱**，面向用户，不是运维邮箱）；`/home/ubuntu/bukaopu`（部署目录，模板内本就保留）；`/root/persistent`、`/root/runtime/codearts/env-setup.sh`（CodeArts 平台固定约定路径，不可定位到具体机器）。
    - **git 历史未改写**（用户明确表示不处理）。历史中仍可查到原值。
  - **新增门禁 `tests/test_deploy_no_secrets.py`**（3 条）：扫 `deploy/`、`app/config.py`、`scripts/send_access_email.py`，禁止真实公网/私网 IP 与非 example 域邮箱；禁止 env-recovery 脚本硬编码 `codearts-` 实例 ID 与私钥文件名。允许回环、`0.0.0.0` 与 RFC 5737 示意段；`jdk-21.0.13.1+2` 这类四段版本号已排除。3 处变异全部被检出。
  - **以后写扫描规则时把 IP、绝对路径、运维邮箱加进去**，不要只看密钥。

## 八、2026-12-05 OBS 直传直链改造

计划书：`docs/OBS_DIRECT_UPLOAD_PLAN.md`（含决策记录与验收口径）。背景：转码在沙箱 pod，浏览器到沙箱的 DevBridge 公网隧道超限，媒体字节改为只在浏览器与 OBS 之间流动。

- **架构**：129 托管前端 + API + 签发预签名 + 接收回调；OBS 直传直链；**转码留沙箱**（129 配置不够）。
- **新增 `app/obs_sdk.py`**：业务签名走 `esdk-obs-python`（`obsutil sign` 不支持多段参数与 `response-content-disposition`）。凭证复用 `obs.current_credentials()`（沙箱 STS 优先），obsutil 仍管删除/桶用量。
- **上传**：init 签发多段预签名（分片 8MB）→ 前端 `putToObs` 直传收 ETag → complete 合并 + **HEAD 核验大小**。SDK 不就绪自动回退本地分片旧链路。
- **下载**：`sign_url_autodelete` 在 SDK 就绪时签带 `attachment` 的直链；预览 `sign_url_only` 保持 inline（不能 attachment）。前端 `download.js` 对带 `response-content-disposition` 的直链直接放行。
- **回调**：`POST /api/internal/jobs/{id}/callback`，`CALLBACK_SECRET` + HMAC-SHA256 + 300s 时间窗 + nonce 去重 + 终态单向推进；owner 不信回调。沙箱侧 `TRANSCODE_CALLBACK_URL` 配置后才回调。
- **安全红线**：直传后服务端无本地副本，元数据标 `probe_status=client` 仅供展示；转码时 `transcode()` 仍重新 `probe_metadata` 覆盖，不得弱化。
- **待实测**：真实桶 attachment 行为、多段 PUT 的 CORS、沙箱出方向到 129 连通性（需凭证与环境）。
- 测试：`test_obs_sdk.py` / `test_obs_direct_upload.py` / `test_transcode_callback.py`；全量 511 passed / 6 skipped。
- **2026-12-05 运维脚本加固（D-1）**：`deploy/env-recovery/obs_sync_to_129.sh` 原先把 OBS 凭证拼进 SSH 远程 `sed` 命令、且 `StrictHostKeyChecking=no`。已改为：凭证经 SSH **stdin** 传 3 行（ak/sk/token），远端跑固定 `python3 -c` 脚本（不含凭证、只用双引号且无 `$`）；SSH 改 `accept-new` + 默认持久 `known_hosts`。验证：提取脚本 heredoc 内 REMOTE_PY 用 python 模拟（替换/新增/保留键、文件缺失创建、空 sk 拒绝、特殊字符原样写入）全过；`bash -n` 语法通过。**真实 SSH 推送需目标环境，未在本地执行。**

## 九、2026-12-10 评审整改（音频 / 组合计划 / 口令墙）

评审报告：`靠谱的不靠谱工坊-参赛作品评审报告.docx`（外部，只读，未改动）。与音频审计合并处理。

- **MP4/MOV 音轨只留 AAC（硬规则）**：AC3 / E-AC3 / ALAC（以及 MP2）能写进 MP4 容器，但 **Chrome 实测解码不出声**，表现为"画面正常、没有声音"。旧实现的 `_AUDIO_MP4_OK = {aac, mp3, ac3, eac3, alac, mp2}` 白名单正是这个 bug 的来源。现在：
  - 政策集中在 `_audio_args_for_container(container, src_audio_codec)` 一处，`_build_transcode_args` / `_build_remux_args` / `clip_video` 全部复用；
  - **多音轨逐条决策**（`-c:a:0 copy` / `-c:a:1 aac`），不为修一条坏轨把已经兼容的 AAC 轨再压一遍；空列表表示确认无音轨，`None` 表示探测失败（此时保守全转 AAC）；
  - 成品不再"假设有声"：`probe_metadata` 新增 `audio_codecs`，`_audio_output_problem()` 在"源有音轨但成品没有"或"成品含非 AAC 音轨"时中止并删除坏产物；
  - 快速裁剪原先 `-c copy` 整条流，会把不兼容音轨原样带进 MP4，现在同样走政策。
  - 门禁 `tests/test_audio_container_compat.py` 27 条，含 5 条真实 FFmpeg 端到端（AC3→MP4 的换容器/快速裁剪/精确裁剪都必须产出 aac）。**改音频参数必须跑这个文件。**
- **组合需求不再丢意图（`app/fallback.py`）**：片段/高光分支原先直接 `return`，同句里的"压到 10MB、加文字水印、顺便提取 MP3"只在 warnings 里提一句就丢了。现在片段降级为链上一步（排最前，其余动作基于片段做），与压缩/水印/音频/动图/逐帧合成一条任务链。
  - "音频用 AAC"这类**编码要求**不得判成"只导出音频"：`_extract_audio_request()` 先找显式动词/短语，再看格式词；"转成 mp3"在已点名视频格式时不算提取。
  - 点名目标容器即视为转码诉求——即使目标与源同格式（`_video_target` 被清空）也保留 `format=""` 的转码步骤，否则"转成 MP4 并提取 MP3"只剩音频。
  - `media.frames` 已覆盖的 complete 截帧不再挂重复 `thumbnail`。
  - 门禁 `tests/test_media_intent.py`（20 条）。
- **口令墙失败不再报成功（`static/js/session-exchange.js`）**：`/api/session` 的语义是 401/403 拒绝、429 限流、400 缺参数、503 未配置 `DOWNLOAD_SECRET`。旧实现把"除 401/403 外的一切"当成"后端不支持兑换 → 存原口令 → 提示登录成功"，429 也会走进这个分支，用户随后每个请求都 401 却以为已登录。
  - `classifySessionExchange(status)` 与 `resolveSessionExchange(status, {exchangedToken, fallbackToken})` 是唯一判定来源；`main.js`（链接 `#token=` / `#access=`）与 `access.js`（手动输入）都复用它，**不要再写第二份状态码表**。
  - 放行只有两条路：换票成功，或 `unsupported` 且手里有原口令可回退。票据路径没有可回退口令，`unsupported` 也算失败。
  - 门禁 `tests/test_frontend_a11y.py`，其中口令判定用 **node 真实加载模块验行为**（`data:`/`file:` 动态 import）；源码字符串断言只作接线补充——旧字符串门禁在变异测试里漏过"口令被拒仍存原 token"。
- **前端其余**：语义状态标签中文化（READY/QUEUED/DONE/SERVER OUTPUT 等）；动态弹窗补 `aria-labelledby`；预估弹窗改 DOM 构建，不再 `innerHTML` 拼接口数据；`media.audio` 计入可执行步骤；扩展名徽标认不出时不写死 MP4；转动图能力由"下一阶段"改"已就绪"。
- **验证**：全量 572 passed / 6 skipped；Ruff 清零；6 处变异（401/403→unsupported、429→unsupported、失败回退原口令、unsupported 忽略回退口令、main.js 忽略判定、access.js 恢复内联状态表）全部被检出。

## 六、常用验证

- 本机：`uv run pytest tests -q`、`uvx ruff@0.14.4 check .`
- 服务器：进部署目录后 `sudo -u ubuntu git status`（路径见 `deploy/bukaopu.service` 的 `WorkingDirectory=`）
- OBS 连通：`sudo -u ubuntu obsutil ls -s -limit=1`

## 七、2026-12-01 设计规范审计与品牌统一（BUKAOPU）

审计文档：`docs/HarmonyOS设计规范_规则化审计_20261201.md`（v3 含逐项整改回执）、`docs/前端适老化与无障碍复核_20261204.md`（v4 复核 + P0/P1 整改）。规范仅作 Web 项目的参照系，不引入 ArkTS 原生组件。

- **主题链路**：`static/theme.js` 是唯一权威实现（键名 `bukaopu-theme`、旧键 `yanlink-theme` 一次性迁移、旧主题名映射、跨标签 storage 跟随）。六个页面都在 `<head>` 内 `theme-color` 之后、样式表之前**同步**引入，不要加 defer/module——否则非默认主题刷新会闪一帧深色。`core.js` / `theme-switch.js` 只保留入口，不要再各写一份映射表。**2026-12-04 已把 `core.js` 的第二套实现删掉**（原先还留着 `THEMES`/`THEME_COLORS`/`applyTheme`，与文档声称的"只保留入口"不符），现 `setupTheme` 与 `setupFontSize` 一样委托给 `window.BukaopuTheme`。
- **字号档位（2026-12-03 新增，12-04 扩到五档）**：`--fs-scale` **五档** normal/large/xlarge/huge/giant = 1/1.15/1.3/1.5/**1.75**，由 `theme.js` 的 `applyFs` 统一管理（键 `bukaopu-fontsize`、别名归一、跨标签跟随）。giant 档对齐鸿蒙"最大应调整至 1.75 倍"的建议上限，其硬性要求（布局不错乱 / 组件不叠加 / 文字不截断）已实测满足。**新增任何 `font-size` 都必须写成 `calc(Npx * var(--fs-scale, 1))`**，否则该元素会在大字号档位不跟随——2026-12-04 复核发现 `legal.css` 15 处漏改，导致五个法务页的字号切换完全空转、协议正文恒 15px。`clamp()` 标题与图标尺寸是有意不跟随（鸿蒙允许"不重要内容不跟随"）。**最小基准统一为 11px**：giant 档下 19.25px，跨过工信部 1.2.3 的 18px 门槛（品牌副标题曾用 10px 基准，giant 档 17.5px 差 0.5px）。
- **CSS 变量命名是反的**：`--ink` 是背景、`--paper` 是前景。曾因此出现两处 hover 文字消隐（已修为 `--paper`），变量区有醒目注释。**不要全站改名**，收益低风险高。
- **触摸命中区**：用 `::after { inset: -10px }` 扩命中区而不动视觉尺寸；`.frame-action` 因相邻间距仅 4px，水平方向只能用 `-2px`。
- **法务页导航/目录链接已提到 40vp（E-03，2026-12-06）**：`.legal-toc a` 与 `.legal-nav-links a` 改为 `display: inline-flex; align-items: center; min-height: 40px`——用 `min-height` 而非 `height`，字号放大后仍能长高；不改字号与行高。原先 18.8px 只靠 WCAG 2.5.8 的 Spacing 例外过关（TOC 中心距 26.8px，余量仅 2.8px），对老年用户偏小。命中区与视觉盒因此一致，无需再叠 `::after`。
- **顶栏不许压缩文字（2026-12-04 教训）**：`.topbar` 现为 `flex` + `flex-wrap` + 三项 `flex: 0 0 auto`。**不要改回 grid `1fr` 或 `auto` 列**——`1fr` 会在 1280px 的 normal 档就把导航链接压成两行；`auto` 列的 `min-content` 在 CJK 下会退化成单字宽度，901–1200px 反过来把品牌名压到换行。CJK 文字一旦被压缩就会逐字竖排，正确降级是整项换行（鸿蒙"将 X 轴扩展至 Y 轴"）。导航项与 `.theme-label` 已加 `white-space: nowrap`，`.system-state` 加 `word-break: keep-all`。
  - **`.topnav` 是例外，必须能被压缩**（`flex: 0 1 auto` + `min-width: 0` + `max-width: 100%` + 自身 `flex-wrap`）。只写 `flex: 0 0 auto` 时它会取内容自然宽度（390px 下 492px、giant 档 635px），**内部 `flex-wrap` 因容器比视口还宽而永远不触发**，整行被 `body` 的 `overflow-x: hidden` 静默裁掉，「菜单」按钮点不到。`min-width: 0` 是关键——flex item 默认 `min-width: auto` 不允许缩到内容以下。
- **CSS 括号必须配平（2026-12-04 教训）**：`styles.css` 曾有一个多余的 `}`，提前闭合了 `@media (max-width: 900px)`，造成三重后果：① 5 条窄屏规则泄漏成全局生效（1440px 桌面端也在用窄屏布局）② 悬空闭合吃掉紧随其后的 `@media (max-width: 590px)` 整块 ③ 该块内 `.brand-copy small { display: none }` 从未生效，窄屏副标题溢出 135.7px。**改完 CSS 用脚本核对大括号深度全程 ≥0 且末尾归零**，光看渲染结果发现不了——被吃掉的整块不会有任何报错。
- **阈值单一来源（2026-12-04）**：`IMAGE_MAX_MB` / `GIF_MAX_COUNT` / `GIF_MAX_LENGTH` 收进 `app/limits.py`（该模块不 import 任何项目模块，避免 `config` / `models` 循环导入）。`GifBuildRequest` 的约束引用其常量，`/api/health` 的 `limits` 字段下发，前端 `main.js` 用 `applyLimits()` 覆盖兜底。**改这三个值只动 `app/limits.py` 一处**；`tests/test_limits_single_source.py` 会拦住前端再写裸常量或兜底值漂移。
- **首次使用引导（2026-12-04）**：`static/js/onboarding.js` 承载两件事——三步路径提示（`#pathHint`，**仅首次聚焦输入框时出现**，可关闭，写 `localStorage` 键 `bukaopu-onboard-seen`）与结果区空状态（`#resultEmpty`，与 `#resultSection` 互斥，常驻不记已见）。**刻意不做全屏多页引导**——工具型单页应用强制引导是负担。`tests/test_onboarding.py` 拦住"改回全屏蒙层"与"默认不隐藏"。
- **静态资源版本号**：全站统一 `20261210a`，且所有 ES module import 必须与 `index.html` 的 `app.js` 入口同号（`tests/test_static_modules.py` 门禁）。改任何 js/css 都要递增。**两个例外**：字体 ttf 固定 `20261127a`（合计 15.7MB，递增会强制全量重下，由 `test_font_version_is_pinned` 守护）；HTML `<script src>` 直接引的非 ES module 脚本（`boot-guard.js`）由 `test_html_script_tags_share_entry_version` 守护——这两个门禁是 2026-12-04 补的，此前 `boot-guard.js` 停在 `20261118a` 无人管。
- **fail2ban 曾实际失效**：jail 读的日志路径与 Caddy 写入路径不一致、filter 名与模板文件名不符，已修。改日志路径时必须同时改 jail。
- **品牌残留的有意保留项**：`theme.js` 与 `privacy.html` 里的旧键名（迁移必需）、若干"旧实现为 …"的历史注释。复扫时不要把它们当遗漏。
- **括号体例（2026-12-01 已定）**：**UI 文案用鸿蒙体例**（半角括号 + 括号外半角空格，如 `图片水印素材 (可选)`），**协议/许可正文用国标**（全角，如 `（以下简称"本服务"）`）。改文案时按此分层，不要全站一刀切；`app/fallback.py:178` 的 `strip("（）()…")` 是解析逻辑，**不要动**。
- **未做**：圆角/间隔收敛（留待设计系统重构）、字重随档位加粗（Web 无等比例字重控制）、i18n/RTL 与跟随系统深浅色（有意不做）。
  - ~~焦点顺序与 200% 缩放的浏览器实测~~：**已完成**（审计文档 4.6 有 Playwright 实测表）。
  - ~~字号收敛~~：需区分两件事——**"可随档位缩放"已完成**（`styles.css` 133 处 + `legal.css` 15 处全部 calc 化）；**"收敛到设计 token"仍未做**。
  - ~~E-03 导航/目录链接 40vp~~：**已完成**（2026-12-06，见上）。
- **实测方法论**：矩形重叠检测（`getBoundingClientRect` 两两比对）会把绝对定位装饰层算进去，误报过"huge 档按钮互相重叠"；**必须配合截图目视**才能下结论。溢出裁切检测（`scrollWidth > clientWidth`）则抓不到"文字被压缩换行"这类变形——CJK 逐字竖排不触发溢出。两者都要跑。
  - **`scrollWidth > clientWidth` 会被 `::after` 热区误报**（`inset: -10px -2px` 让按钮 sw 比 cw 大 10~20px，normal 档就报）。改用 `Range.getClientRects()` 测真实文本宽度 vs 内容盒宽度，并排除 `text-overflow: ellipsis` 的有意省略。
  - **必须加「超出视口边缘」检测**（`rect.right > clientWidth`）。`body { overflow-x: hidden }` 会把溢出静默裁掉，`scrollWidth` 反映不出来——窄屏「菜单」按钮被裁掉 200+px 就是这样漏检的。同时排除有意的视觉隐藏（`.legal-table thead` 的 `clip: rect(0 0 0 0)`、`.mobile-nav-panel` 收起态）与装饰层（`.ambient`）。

## 十、2026-12-12 用户实测反馈整改

用户原话：「生成斜纹会卡住，没生成说生成了，不支持的功能没有明确的返回，视频高光片段截取容易引起歧义要改为精彩片段截取，似乎没有一份完整的功能支持对照表」。

- **斜纹"卡住"不是速度问题**：全画幅 `geq` 实测 4096² 只要 0.41s，真正的原因是**素材生成失败被静默吞掉**（失败后悄悄退回 `drawtext`，用户看到的是"转了很久然后没有斜纹"）。现在：斜纹按**周期单元**生成再平铺（`_PERIODIC_PHASES` / `_pattern_tile_args` / `_pattern_tile_timeout`），素材层返回显式 `applied` 标志，叠不上就 `_note_unapplied()` **硬失败并写明原因**，不再退化成看不见的降级。
  - **ffmpeg `crop` 的 x/y 默认是居中**（`(in_w-out_w)/2`），要像素级精确必须显式传 `x=0:y=0`——平铺单元对齐错位就是这么来的。
- **没生成不能说生成了**：`transcode()` 末尾两道判据——
  1. `needs_video_encode and not _nonempty(output_path)` → 失败（ffmpeg 返回 0 但输出 0 字节真实出现过）；
  2. `skipped and not artifacts and not needs_video_encode` → 失败（请求的步骤一个没落地、成品只是把源文件原样递回去）。
  请求过但没做成的步骤一律进 `skipped_steps` + `partial`，前端 `renderSkippedSteps()` 单独成块展示，状态文案改「部分完成 / 有 N 步没做成」。
  - **失败原因必须原样回显**：`_note_unapplied` 里的 reason 是写死的用户可读文案（不含临时路径 / OBS 键 / FFmpeg stderr），不能走 `public_error_detail()`——那会把它压成一个错误码，用户只看到"失败"却不知道该改什么。OBS 键等敏感信息只进 `_log`。
  - 门禁 `tests/test_honest_result.py`（2 条）。**分支隔离**：空产物场景里"成品音轨校验"会更早中止（探测 0 字节必然失败），必须把它放行才测得到判据一；判据二由 `tests/test_highlight_reason.py` 覆盖。
- **不支持的功能要有明确回执**：`AgentPlan.unsupported: list[UnsupportedItem]`（`app/models.py`）记录四类"点名了但没做"——未知工具、超限水印（`MAX_WATERMARKS`）、重复步骤、步骤数截断、非法参数回落默认值（`_note_rejected()`）。计划期另有 `detect_unsupported_requests()` 识别"用户点名但我们不做"的诉求（WebM/AVI 输出、字幕、指纹、审核、取消、删除、去水印、视频隐形水印）。前端 `#unsupportedBlock` 在计划确认区直接展示。
  - **误报比漏报更糟**：把支持的能力说成不支持，用户会以为功能坏了。门禁里有 7 条"支持的能力不得被标记"的反向用例。
  - **Python `\b` 在 CJK 语境下不成立**："webm并提取字幕" 里 "webm并" 没有词边界 → 结尾改用 `(?![a-z0-9])`。**动词在前 / 宾语在前两种语序都要认**（"把源文件删除掉"、"把画面里的水印去掉"）。
- **功能支持对照表单一来源（`app/capabilities.py`）**：18 支持 / 5 有条件 / 8 不支持，按类别分组。三处消费同一份数据——`GET /api/capabilities`（与 `/api/health` 一样不设口令，静态产品信息）、`docs/FEATURE_SUPPORT.md`（由 `markdown()` 生成，`tests/test_capabilities.py` **逐字节比对**）、`static/js/capabilities.js`（chips + 分组表格）。**改能力边界只改 `capabilities.py`，然后重新生成文档**；表里的数字必须引用真实常量（`GIF_MAX_COUNT` / `VIDEO_OUTPUT_FORMATS` / `MAX_WATERMARKS`…），门禁会核。
  - 该模块**只 import `limits` / `models` 两个叶子模块**——`planner` 被 `transcode_service` 反向依赖，任何反向 import 都会成环。
  - 写表时逐条对着代码核了一遍，查出两处旧口径错误：`llm.py` 系统提示写着"不支持 GIF"（而视频转 GIF 早已实现）、水印上限写 6 份（实际 `MAX_WATERMARKS = 7`）。**能力表不是照抄提示词，是照抄代码。**
- **高光 → 精彩片段**：输出文案、产物名、zip 说明、计划标题/摘要、状态与免责声明统一改「精彩片段」；`app/fallback.py` / `app/main.py` / `app/llm.py` 里把「高光」当**输入关键词**的判定有意保留（用户仍可能这么打字）。
- **门禁**：`tests/test_capabilities.py`（23 条）、`tests/test_capability_matrix_ui.py`（3 条，node 真实 import + 最小 DOM 桩 + 假 fetch 验渲染）、`tests/test_honest_result.py`（2 条）。变异测试 **16 处后端 + 4 处前端全部检出**。
  - 变异脚本要**断言锚点唯一**（`count != 1` 直接报"未施加"），否则会出现"变异没打上却记成漏过"的假结论——本次就有 1 处因缩进不匹配没打上，改对锚点后才确认检出。
- **踩坑**：计划参数与源同容器同编码时 `needs_video_encode=False`（直接原样输出、不跑 ffmpeg），要测编码分支必须让目标编码器与源不同（`codec: "hevc"`）；`zip()` 新增用例记得 `strict=True`，否则 Ruff B905 报错。

## 十一、2026-12-12 拆分式部署 B：129 转发任务到沙箱执行

用户在「A·网关式 / B·拆分式」里选了 **B**：129 出页面 + 计划 + 任务状态，转码**转发回沙箱**执行。
（对照表要点：A 只需改 Caddy + 反向隧道，天然一致、落地快；B 要两端改代码 + 回调通道，
但 129 挂了沙箱不受影响、沙箱挂了 129 还能出页面与计划。）

- **新增配置**（都不入库，各自 `.env` 取值）：
  | 端 | 变量 | 含义 |
  |---|---|---|
  | 129 | `TRANSCODE_SANDBOX_URL` | 沙箱地址。**空 = 本机转码（现状不变）**，配了才转发 |
  | 129 | `CALLBACK_SECRET` | 与沙箱共享的密钥（回调与转发共用） |
  | 沙箱 | `TRANSCODE_CALLBACK_URL` | 129 地址，转码结束/进度回推用 |
  | 129 | `TRANSCODE_DISPATCH_TIMEOUT_SECONDS` | 只等沙箱"受理"，默认 15（3–60） |
- **新端点 `POST /api/internal/jobs`（沙箱侧）**：与回调同一套鉴权，但**签名带 `dispatch` purpose 前缀**
  （域分离——否则抓一个合法回调签名就能反过来给沙箱派活）。另有 300s 时间窗、nonce 去重
  （与回调分开存）、体积 256KB / 32 步上限、`job_id`/`upload_id` 正则、`filename` 禁路径分隔符、
  **工具名必须在 `LOCAL_TOOLS` 白名单内**（纵深防御：密钥泄露也不能让沙箱跑未知工具）。
  同一 `job_id` 重复转发（129 网络抖动重发）**不重复起线程**。
  沙箱**不再跑 `normalize_plan`**（129 已归一化，重跑会改掉已告知用户的计划），只做形状与白名单校验。
- **129 侧**：`/api/transcode` 在**登记时**就写 `_dispatched` / `_fingerprint` / `_sem_held` /
  `_dispatch_deadline`——必须在派发前写好，沙箱可能秒回终态回调，那时再补标记就晚了。
  转发走 `run_in_threadpool`（同步 HTTP，别堵事件循环）。受理失败要回滚（删任务 + 结算指纹 +
  还名额），沙箱 429 映射成 429 + `Retry-After`；**但若任务已被回调推到终态（转发超时、沙箱其实已受理）
  则不回滚**，否则等于把已完成的结果抹掉。
- **生命周期**（转发任务**没有本地线程**，原有三层存活信号全部失效）：
  - `_job_is_alive()` 对 `_dispatched` 任务只看 `_dispatch_deadline`；
  - 终态回调里 `_finalize_dispatched_job()` 收尾（结算指纹 + 还名额，**只做一次**，靠 `_sem_held` 幂等）；
  - 沙箱迟迟不回报 → `_expire_dispatched_jobs_locked()`（在 `_sweep_transcode_jobs` 内、已持 `_idem_lock`）
    判失败并收尾，避免记录永远停在 running（与本机转码"永久泄漏"同一类问题）；
  - 回调新增接收 `status: "running"` 的**进度回推**（沙箱侧 `_maybe_push_progress` 5s 节流），
    否则前端在转发模式下没有任何进度来源；结果 `owner` 一律以 129 记录覆盖，回调里带的一律不信。
- **门禁**：`tests/test_sandbox_dispatch.py`（18 条）+ `tests/test_transcode_callback.py` 改 2 条
  （原「非终态一律忽略」拆成「running 进度生效」与「未知状态仍忽略」）。全量 **621 passed / 6 skipped**，
  Ruff 清零。变异测试 **16/16 检出**。
  - 过程中查出 1 处**判定互相掩护**：只测「同一 job_id + 同一 nonce」时，删掉 nonce 去重照样绿
    （被 job_id 去重顶包）。改成「**换一个 job_id 复用同一个 nonce**」才独立检出。
- **⚠️ 联调前必须由维护者确认（代码里看不出来）**：**129 → 沙箱的入方向可达性**。
  旧记录只说沙箱入方向走 DevBridge 公网隧道、媒体字节已超限；转发只是一条小 JSON，可能能过也可能不能，
  **不要假设能通**。另：129 仍需 OBS 读权限（`_attach_download_tickets` 靠 `obs_output_key` 等签票据），
  沙箱需 OBS 读写 + ffmpeg；`/api/internal/jobs` 在沙箱上必须能被 129 访问到（未配 `CALLBACK_SECRET` 时该端点 404）。

## 十二、2026-12-13 奇数尺寸转码失败 + 129 终态回调留痕

**用户反馈「后端视频转码失败」，129 上查不到任何原因**——两个任务都是 202 转发成功、回调 200，
但 1–3 秒就终止，done 桶里没有产物、输入也没进删除队列。129 侧**一条失败日志都没有**，
只能靠猜。两条改进：

- **129 收到终态回调必须留痕**（`app/main.py` 的 `transcode_callback` 终态分支）：
  失败记 `WARNING`（含 `status=failed` + 沙箱回传的 `error` 原文），成功记 `INFO`（含 `result_id`）。
  转发模式下沙箱的成败**只经这条回调回来**，不记日志 129 就是瞎的。门禁 3 条
  （失败留痕 / 成功留痕 / **非终态不得记终态日志**），变异测试 **6/6 检出**
  （删失败日志、删成功日志、每条回调都记终态、失败日志不写 status、失败降级成 info、失败不写 error）。
- **奇数宽高导致 ffmpeg `-22`（libx264 + yuv420p 不接受奇数尺寸）**：昨天失败的真实输入是一张
  竖版手机**图片**（`wx_camera_*.jpg`，约 1MB）。修复已在 main（`3c9c5dd` 强制偶数输出尺寸、
  `392df44` 文字图层 cols/rows +1 覆盖奇数帧），门禁 `tests/test_odd_dimensions.py`；
  复现口径是 1080×1919 报 `-22 Nothing was written`，修后转出 1080×1918 成功。
  **注意这是最可能的原因而非已证实的因果**——沙箱日志当时没取到，129 又没记回调，
  所以拿不到确切的 ffmpeg 报错；这正是下一条要补的洞。
  **⚠️ 修复落在 `app/transcode_service.py`，执行者是沙箱**——只更新 129 不够，
  **沙箱必须同步部署**，否则同样的竖版奇数图会继续失败。
- **排查时踩到的坑（已修复，务必记住）**：129 上 `~/.obsutilconfig` 是指向应用
  `data/obs-home/.obsutilconfig` 的**符号链接**，而 obsutil 每次运行都会用**运行用户专属**的
  IV（`/tmp/.obsutilAppData`）重写配置里的 ak/sk。**用 root 跑一次 obsutil 就会把服务账号的
  配置写坏**（ubuntu 随后 `rc=5 permission denied`）。结论：**排查 OBS 一律用服务账号
  （`sudo -u ubuntu`）跑 obsutil，不要用 root 试**；已 chown 回 ubuntu 并按应用格式重写配置，
  `obsutil ls` 与 `ls -s -limit=1` 均 rc=0。
- 验证：全量 **630 passed / 6 skipped**，Ruff 清零。

### 129 的实际部署方式（2026-12-13 摸清，别再按 git 拉取来部署）

- **129 的部署目录不是干净的 git 检出**：`git rev-parse HEAD` 停在 `4570f5a`（11-29），
  146 个已跟踪文件是本地修改，另有未跟踪的 `app/obs_sdk.py`、`deploy/env-recovery/` 等——
  现网代码是**文件同步**过去的。**不要在 129 上 `git pull`/`git checkout`**（会拒绝或覆盖现网代码）。
- **正确做法**（本次照此执行）：
  1. 先核对目标文件在 129 上的 sha256 与仓库对应 commit 的 blob 一致（一致才说明没有服务器侧私改）；
  2. 本机 `git show <commit>:<path> | ssh my-server 'cat > <path>.new'`——
     **必须取 blob（LF）**，本机 `core.autocrlf=true`、工作区是 CRLF，直接 scp 工作区文件会把 CRLF 带上去；
  3. 核对 `.new` 的 sha256 → `chmod` 保持原权限（现网是 755）→ `mv` 覆盖；覆盖前 `cp -p` 备份到 `~/bk_deploy_<时间戳>/`；
  4. `sudo -n systemctl restart bukaopu.service` → `curl 127.0.0.1:8000/api/health` 验 200，再看 `journalctl -u bukaopu`。
- 本次（2026-12-13）已部署 `d83e221` 的 `app/main.py` + `app/transcode_service.py`，
  备份 `~/bk_deploy_20261213_160434`，MainPID 换新、公网 `/api/health` 200。
- **沙箱从本机访问不到**（没有 shell 通道，只有 HTTP 健康检查），沙箱侧更新必须在沙箱会话里做；
  `app/transcode_service.py` 的奇数尺寸修复**只有沙箱部署了才生效**。

