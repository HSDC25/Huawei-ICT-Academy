#!/bin/bash
# OBS 临时凭证自动同步：沙箱 vault → 本地刷新 → 推送 129（变化时才推）并重载。
# 背景：vault 只在沙箱(平台刷新)，129 无 vault，故由沙箱定期把新 STS 推给 129。
# 用法: obs_sync_to_129.sh [once|loop]   (默认 loop)；INTERVAL 默认 1200s。
# 安全加固(2026-12-05)：凭证一律经 SSH stdin 传递，绝不拼进远程命令行；SSH 用 accept-new 校验主机。
set -u
LOG=/tmp/obs_sync_129.log
KEY=/root/.ssh/huawei-ai-devspace
HOST=ubuntu@129.204.17.193
ENV=/root/job-envs/sandboxes/codearts-1792833111/bukaopu/.env
INTERVAL="${OBS_SYNC_INTERVAL:-1200}"
PIDF=/tmp/obs_sync_129.pid
SSHOPTS="-o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new -i $KEY"
log(){ echo "$(date '+%F %T') $*" >>"$LOG"; }

# 远端固定脚本（不含任何凭证）：从 stdin 读 3 行 ak/sk/token，幂等更新 129 的 .env。
# 以 python3 -c '<脚本>' 下发；脚本内只用双引号、不含单引号与 $，避免与远端单引号包裹/本地展开冲突。
read -r -d '' REMOTE_PY <<'PYEOF' || true
import sys, pathlib
ak = sys.stdin.readline().rstrip("\n")
sk = sys.stdin.readline().rstrip("\n")
tk = sys.stdin.readline().rstrip("\n")
if not ak or not sk:
    sys.exit("empty ak/sk")
env = pathlib.Path.home() / "bukaopu" / ".env"
lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
want = {"OBS_AK": ak, "OBS_SK": sk, "OBS_TOKEN": tk}
out, seen = [], set()
for ln in lines:
    k = ln.split("=", 1)[0]
    if k in want:
        out.append(k + "=" + want[k])
        seen.add(k)
    else:
        out.append(ln)
for k, v in want.items():
    if k not in seen:
        out.append(k + "=" + v)
env.write_text("\n".join(out) + "\n", encoding="utf-8")
print("env updated")
PYEOF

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
  # 凭证经 stdin 传递（3 行），远端脚本固定、不含凭证；随后重启使新凭证生效
  if printf '%s\n%s\n%s\n' "$AK" "$SK" "$TK" | ssh $SSHOPTS "$HOST" "python3 -c '$REMOTE_PY'" >>"$LOG" 2>&1 \
     && ssh $SSHOPTS "$HOST" 'sudo -n systemctl restart bukaopu && sleep 3 && systemctl is-active bukaopu' >>"$LOG" 2>&1; then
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
