#!/bin/bash
# 持久沙箱重启后一键拉起言链：uvicorn + caddy
set -u
export PATH=/workspace/persist/bin:$PATH
export PERSIST_BIN=/workspace/persist/bin
cd /workspace/yanlian
mkdir -p log data/uploads

APP_HOST="${APP_HOST:-127.0.0.1}"
APP_PORT="${APP_PORT:-8000}"
CADDY_PORT="${CADDY_PORT:-8080}"
APP_STATIC_DIR="${APP_STATIC_DIR:-$PWD/static}"
PRESERVE_HDR="${PRESERVE_HDR:-1}"
export APP_HOST APP_PORT CADDY_PORT APP_STATIC_DIR PRESERVE_HDR

# 1) 若平台重新注入了 STS，则同步到 .env（obsutil 配置由应用在上传时自愈）
if [ -f /tmp/hw_creds.sh ]; then
  /usr/local/python3.14/bin/python3.14 - <<'EOF'
import re, os
from pathlib import Path
creds = {}
p = Path('/tmp/hw_creds.sh')
for line in p.read_text(errors='ignore').splitlines():
    line = line.strip()
    if not line.startswith('export '):
        continue
    k, _, v = line[7:].partition('=')
    creds[k.strip()] = v.strip().strip('"').strip("'")
env = Path('/workspace/yanlian/.env')
txt = env.read_text()
def setk(txt, k, v):
    if re.search(rf'^{k}=.*$', txt, re.M):
        return re.sub(rf'^{k}=.*$', f'{k}={v}', txt, flags=re.M)
    return txt.rstrip('\n') + f'\n{k}={v}\n'
if creds.get('HW_ACCESS_KEY'):
    txt = setk(txt, 'OBS_AK', creds['HW_ACCESS_KEY'])
    txt = setk(txt, 'OBS_SK', creds['HW_SECRET_KEY'])
    txt = setk(txt, 'OBS_TOKEN', creds.get('HW_SECURITY_TOKEN', ''))
    env.write_text(txt)
    os.chmod(env, 0o600)
    print('env STS synced')
EOF
fi

# 2) uvicorn
if ! pgrep -f 'uvicorn app.main:app' >/dev/null; then
  setsid nohup .venv/bin/python -m uvicorn app.main:app --host "$APP_HOST" --port "$APP_PORT" >> log/uvicorn.log 2>&1 &
  echo "uvicorn started"
else
  echo "uvicorn already running"
fi

# 3) caddy
if ! pgrep -f 'caddy run --config' >/dev/null; then
  setsid nohup /workspace/persist/bin/caddy run --config /workspace/yanlian/Caddyfile --adapter caddyfile >> log/caddy.log 2>&1 &
  echo "caddy started"
else
  echo "caddy already running"
fi

sleep 3
curl -s -o /dev/null -w 'health:%{http_code}\n' http://127.0.0.1:$APP_PORT/api/health
curl -s -o /dev/null -w 'site:%{http_code}\n' http://127.0.0.1:$CADDY_PORT/
echo "提示：公网隧道需通过 huaweicloud_sandbox_expose_tunnel 重新暴露 $CADDY_PORT 端口"
