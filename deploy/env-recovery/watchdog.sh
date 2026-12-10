#!/bin/bash
# 极简应用保活看护（minimal watchdog）：只保证 app:8000 活着。
# 刻意【不用 flock、不调全量 ensure_env】——避免锁 fd 泄漏 / ensure_env 挂死把恢复链堵死。
# 单实例用 pidfile + kill -0。工具链/凭证的完整恢复由 ensure_env（开机钩子/会话启动）负责。
set -u
LOG=/tmp/watchdog.log
INTERVAL="${WATCHDOG_INTERVAL:-60}"
# 项目绝对路径由环境注入，不硬编码沙箱实例路径
PROJ="${BUKAOPU_PROJ:-}"
PIDF=/tmp/watchdog.pid

if [ -z "$PROJ" ]; then
  echo "BUKAOPU_PROJ 未设置，watchdog 无事可做，退出。" >>"$LOG"
  exit 0
fi

if [ -f "$PIDF" ]; then
  old=$(cat "$PIDF" 2>/dev/null || true)
  [ -n "${old:-}" ] && kill -0 "$old" 2>/dev/null && exit 0
fi
echo $$ > "$PIDF"
log() { echo "$(date '+%F %T') $*" >>"$LOG"; }
log "watchdog(min) start pid=$$ interval=${INTERVAL}s"

while true; do
  c=$(curl -s -m5 -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/health 2>/dev/null)
  if [ "$c" != "200" ] && ! (ss -tlnp 2>/dev/null || true) | grep -q ':8000'; then
    log "app(8000) 掉线($c) -> 重启"
    ( cd "$PROJ" && set -a && . ./.env && set +a && export APP_STATIC_DIR="$PROJ/static" && \
      setsid nohup .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 \
        >/tmp/fastapi.log 2>&1 </dev/null & )
  fi
  sleep "$INTERVAL"
done
