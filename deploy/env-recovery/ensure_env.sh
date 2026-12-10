#!/bin/bash
# 重启自愈（幂等、带锁）：安全基线工具链 + SSH 私钥权限 + OBS 临时凭证 + 服务自启
# 触发：容器启动时 process_dir/start.sh -> source /root/runtime/codearts/env-setup.sh；
#       以及登录/交互 shell（.bashrc / /etc/profile.d）。
# 说明：本文件与备份源都在 /root/persistent（跨重启持久），不依赖会被清空的 /tmp 或容器层 /usr/local。
#
# 部署前设置（不硬编码沙箱实例路径，避免公网仓库泄露）：
#   BUKAOPU_PROJ    项目在沙箱里的绝对路径（未设置则跳过服务自启）
#   DEBRIDGE_HOST   DevBridge 隧道主机标识（未设置则跳过隧道启动）
set -u
PROJ="${BUKAOPU_PROJ:-}"
PERSIST=/root/persistent
LOG=/tmp/ensure_env.log

exec 9>/tmp/ensure_env.lock
flock -n 9 || exit 0
log() { echo "$(date '+%F %T') $*" >>"$LOG"; }

# 1) 工具链：git 非 2.56（容器重置后退回旧版）-> 恢复基线
GV="$(git --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+' | head -1)"
case "$GV" in
  2.56*) : ;;
  *)
    log "工具链缺失/降级(git='${GV:-无}')，执行恢复"
    if [ -x "$PERSIST/recover_toolchain.sh" ]; then
      bash "$PERSIST/recover_toolchain.sh" >>"$LOG" 2>&1 || true
    elif [ -x /root/runtime/recover_toolchain.sh ]; then
      bash /root/runtime/recover_toolchain.sh >>"$LOG" 2>&1 || true
    fi
    ;;
esac

# 1b) 确保默认 git 指向源码版 2.56（/usr/local 重置后重建软链 + profile.d）
NEWGIT=/root/git-src/git-master/bin-wrappers/git
if [ -x "$NEWGIT" ]; then
  mkdir -p /usr/local/bin
  [ "$(readlink -f /usr/local/bin/git 2>/dev/null)" = "$(readlink -f "$NEWGIT")" ] || { ln -sf "$NEWGIT" /usr/local/bin/git; log "默认 git 软链到 2.56"; }
  printf 'case ":$PATH:" in *":/root/git-src/git-master/bin-wrappers:"*) ;; *) export PATH="/root/git-src/git-master/bin-wrappers:$PATH";; esac\n' > /etc/profile.d/git-newer.sh 2>/dev/null || true
  hash -r 2>/dev/null || true
fi

# 2) SSH 私钥权限（平台会反复把 0600 重置成 0750，导致 ssh/提交签名失败）
chmod 600 /root/.ssh/bukaopu_ed25519 /root/.ssh/bukaopu_team_ed25519 2>/dev/null || true

# 3) OBS 临时凭证（/tmp 重启清空；vault 是权威源）
if [ -f "$PERSIST/sync_obs_creds.py" ]; then
  python3 "$PERSIST/sync_obs_creds.py" >>"$LOG" 2>&1 || true
fi

# 4) 服务自启（仅当未运行，避免重复启动）
if [ -d "$PROJ" ]; then
  if ! (ss -tlnp 2>/dev/null || true) | grep -q ':8000'; then
    ( cd "$PROJ" && set -a && . ./.env && set +a && export APP_STATIC_DIR="$PROJ/static" && \
      setsid nohup .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 \
        >/tmp/fastapi.log 2>&1 </dev/null 9>&- 8>&- & )
    log "已启动 app(8000)"
  fi
  if ! (ss -tlnp 2>/dev/null || true) | grep -q ':8080'; then
    { echo '{'; echo '	admin off'; echo '}'; cat "$PROJ/Caddyfile"; } > /tmp/Caddyfile.deploy 2>/dev/null
    ( cd "$PROJ" && set -a && . ./.env && set +a && export APP_PORT=8000 APP_STATIC_DIR="$PROJ/static" && \
      setsid nohup caddy run --config /tmp/Caddyfile.deploy --adapter caddyfile \
        >/tmp/caddy.log 2>&1 </dev/null 9>&- 8>&- & )
    log "已启动 caddy(8080)"
  fi
  if [ -n "${DEBRIDGE_HOST:-}" ] && ! ps -eo args | grep -q "[d]evbridge host ${DEBRIDGE_HOST}"; then
    setsid bash -c "echo \$\$ > /root/runtime/tunnel.pid; exec /root/runtime/devbridge/devbridge host '${DEBRIDGE_HOST}'" \
      </dev/null >/tmp/devbridge.log 2>&1 9>&- 8>&- &
    log "已启动隧道 ${DEBRIDGE_HOST}"
  fi
fi

# 5) 钩子自维护：env-setup.sh 被 codearts 重解包覆盖(丢 ensure_env)时，下次运行补挂
ES=/root/runtime/codearts/env-setup.sh
if [ -f "$ES" ] && ! grep -q "ensure_env.sh" "$ES" 2>/dev/null; then
  cat /root/persistent/env_hook.snippet >> "$ES" && log "已重新补挂 ensure_env 钩子到 env-setup.sh"
fi

# 6) 看护进程自启（watchdog：发现工具链/服务掉线自动 ensure_env）
if ! pgrep -f "[w]atchdog\.sh" >/dev/null 2>&1; then
  setsid nohup bash /root/persistent/watchdog.sh >/dev/null 2>&1 </dev/null 9>&- 8>&- &
  log "已启动 watchdog"
fi

# 7) OBS 凭证定时同步到 129（沙箱 vault → 推 129，防 STS 过期）
if ! pgrep -f "[o]bs_sync_to_129\.sh" >/dev/null 2>&1; then
  setsid nohup bash /root/persistent/obs_sync_to_129.sh loop >/dev/null 2>&1 </dev/null 9>&- 8>&- &
  log "已启动 obs_sync_to_129"
fi

log "ensure_env 完成"
