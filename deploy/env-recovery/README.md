# 环境自愈 / 重启恢复说明（env-recovery）

## 背景
本沙箱是「临时根」容器：`/usr/local`、`/etc`、`/opt`、`/workspace` 都挂在 virtiofs(`/`)，
**每次重启会被重置回镜像默认**；只有 `/root` 在 `/dev/vda`(ext4) 上持久。
后果：重启后 git/curl/openssl/uv/node/python 等工具链退回旧版，`/tmp` 下的 OBS 临时凭证丢失，服务下线。

## 目标
开机**自动**把工具链恢复到基线 + 重建 OBS 临时凭证 + 拉起服务（app:8000 / caddy:8080 / DevBridge 隧道），无需人工。

## 机制（三层）
1. **触发**：平台每次开机执行 `process_dir/start.sh`，它固定 `source /root/runtime/codearts/env-setup.sh`。
   我们把一行钩子（`env_hook.snippet`）追加到 `env-setup.sh` 末尾 → 后台运行 `ensure_env.sh`。
2. **总控 `ensure_env.sh`**（放 `/root/persistent`，持久）：
   工具链健康门（git 非 2.56 才恢复）→ 恢复工具链 → 修 SSH 私钥权限 → 重建 OBS 凭证 → 服务自启（仅未运行时）。
   幂等 + `flock`，可反复执行。
3. **支撑脚本**：
   - `recover_toolchain.sh`：从 `/root/persistent` 备份恢复 git/curl/openssl/uv/node/python/caddy/hcloud/git-lfs 等到 `/usr/local`；
     **TeamCity(3.7G) 改为后台异步恢复**（存在则跳过，缺失则后台拷，不阻塞开机自愈），JDK 目标存在则跳过。
   - `sync_obs_creds.py`：从平台 vault(`/root/.config/huaweicloud/credentials.json`) 重建
     `/tmp/hw_creds.sh`(0600) 与项目 `.env` 的 OBS_AK/SK/TOKEN。
   - `env_hook.snippet`：要追加到 `env-setup.sh` 的那行钩子。

## 安装（新机器 / 重建时）
```bash
mkdir -p /root/persistent
cp ensure_env.sh sync_obs_creds.py recover_toolchain.sh env_hook.snippet /root/persistent/
chmod +x /root/persistent/*.sh /root/persistent/*.py
# 挂到开机必执行的 env-setup.sh（幂等）
ES=/root/runtime/codearts/env-setup.sh
grep -q ensure_env.sh "$ES" || cat /root/persistent/env_hook.snippet >> "$ES"
```
> 另需把基线工具链备份放在 `/root/persistent/usr-local`、`/root/persistent/opt`（由之前的编译/安装步骤生成），`recover_toolchain.sh` 依赖它。

## 手动入口
```bash
bash /root/persistent/ensure_env.sh     # 幂等；日志 /tmp/ensure_env.log
```

## 验证
```bash
# 1) 模拟工具链被重置（伪装旧 git）
mkdir -p /tmp/fakebin; printf '#!/bin/sh\necho "git version 2.33.0"\n' >/tmp/fakebin/git; chmod +x /tmp/fakebin/git
PATH=/tmp/fakebin:$PATH bash /root/persistent/ensure_env.sh
tail -5 /tmp/ensure_env.log     # 应见「工具链缺失/降级…执行恢复」→「ensure_env 完成」
rm -rf /tmp/fakebin

# 2) 模拟开机（source 开机钩子）
env -i HOME=/root PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
  bash -c 'source /root/runtime/codearts/env-setup.sh'
```
预期：工具链恢复为 git 2.56 / node v26 / python3.14 / JDK21，OBS `check_obs_access=True`，三层服务 200。

## 注意 / 局限
- **codearts 包版本升级**会覆盖 `env-setup.sh`（钩子被抹）。`ensure_env.sh` 内含「自维护」：每次运行若检测到钩子丢失会重新补挂。
  因此升级后第一次靠「会话开始跑一次 ensure_env」或手动入口即可恢复自愈。
- **TeamCity**(3.7G) 默认后台异步恢复，不阻塞；不需要时 `SKIP_TEAMCITY=1`。
- OBS 是 24h 临时 STS 凭证，来自平台 vault；本机制开机/运行时自动重建。
- 本目录为**参考副本/可复现来源**；运行时实际使用 `/root/persistent/` 下的同名脚本。
