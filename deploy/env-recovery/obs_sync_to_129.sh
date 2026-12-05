#!/bin/bash
# OBS 临时凭证自动同步：沙箱 vault → 本地刷新 → 推送 129（变化时才推）并重载。
# 背景：vault 只在沙箱(平台刷新)，129 无 vault，故由沙箱定期把新 STS 推给 129。
# 用法: obs_sync_to_129.sh [once|loop]   (默认 loop)；INTERVAL 默认 1200s。
set -u
LOG=/tmp/obs_sync_129.log
KEY=/root/.ssh/huawei-ai-devspace
HOST=ubuntu@129.204.17.193
ENV=/root/job-envs/sandboxes/codearts-1792833111/bukaopu/.env
INTERVAL="${OBS_SYNC_INTERVAL:-1200}"
PIDF=/tmp/obs_sync_129.pid
SSHOPTS="-o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -i $KEY"
log(){ echo "$(date '+%F %T') $*" >>"$LOG"; }

do_sync(){
  chmod 600 "$KEY" 2>/dev/null
  python3 /root/persistent/sync_obs_creds.py >>"$LOG" 2>&1 || { log "sync_obs_creds 失败"; return 1; }
  local AK SK TK RUN
  AK=$(grep '^OBS_AK=' "$ENV" 2>/dev/null | cut -d= -f2-)
  SK=$(grep '^OBS_SK=' "$ENV" 2>/dev/null | cut -d= -f2-)
  TK=$(grep '^OBS_TOKEN=' "$ENV" 2>/dev/null | cut -d= -f2-)
  [ -z "$AK" ] && { log "本地无 AK，跳过"; return 1; }
  RUN=$(ssh $SSHOPTS "$HOST" 'grep "^OBS_AK=" ~/bukaopu/.env 2>/dev/null | cut -d= -f2-' 2>/dev/null)
  if [ "$AK" = "$RUN" ]; then log "129 凭证已最新，跳过 (ak=${AK:0:8})"; return 0; fi
  if ssh $SSHOPTS "$HOST" "cd ~/bukaopu && sed -i 's#^OBS_AK=.*#OBS_AK=$AK#' .env && sed -i 's#^OBS_SK=.*#OBS_SK=$SK#' .env && sed -i 's#^OBS_TOKEN=.*#OBS_TOKEN=$TK#' .env && sudo -n systemctl restart bukaopu && sleep 3 && echo reloaded:\$(systemctl is-active bukaopu)" >>"$LOG" 2>&1; then
    log "已推送新 OBS 凭证到 129 并重启 (ak=${AK:0:8})"
  else
    log "推送 129 失败"
  fi
}

case "${1:-loop}" in
  once) do_sync; exit $?;;
  loop)
    if [ -f "$PIDF" ] && kill -0 "$(cat "$PIDF" 2>/dev/null)" 2>/dev/null; then exit 0; fi
    echo $$ > "$PIDF"
    log "obs_sync_to_129 loop start pid=$$ interval=${INTERVAL}s"
    while true; do do_sync; sleep "$INTERVAL"; done;;
  *) echo "用法: $0 [once|loop]"; exit 1;;
esac
