#!/bin/bash
# 一键拉起：uvicorn(后端) + Caddy(前端入口：反向代理 + 静态文件 + 自动 HTTPS)
# 可迁移：以脚本所在目录为项目根，不再硬编码 /workspace/yanlian 等路径。
set -u
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
mkdir -p log data/uploads

APP_HOST="${APP_HOST:-127.0.0.1}"
APP_PORT="${APP_PORT:-8000}"
CADDY_PORT="${CADDY_PORT:-8080}"
# 站点地址：默认监听 :CADDY_PORT（本地 / 隧道后）。
# 生产部署到有域名的主机时设 APP_ADDR=your.domain.com → Caddy 自动签发并续期 HTTPS 证书。
APP_ADDR="${APP_ADDR:-:$CADDY_PORT}"
APP_STATIC_DIR="${APP_STATIC_DIR:-$ROOT/static}"
PRESERVE_HDR="${PRESERVE_HDR:-1}"
export APP_HOST APP_PORT CADDY_PORT APP_ADDR APP_STATIC_DIR PRESERVE_HDR

# 选择 Python 解释器：优先 $PYTHON；其次项目 venv；再次 uv；最后 python3
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for c in "$ROOT/.uv-venv/bin/python" "$ROOT/.venv/bin/python"; do
    [ -x "$c" ] && PY="$c" && break
  done
fi
[ -z "$PY" ] && command -v uv >/dev/null 2>&1 && PY="uv run python"
[ -z "$PY" ] && PY="python3"
echo "[start_all] ROOT=$ROOT  PY=$PY  APP_ADDR=$APP_ADDR"

# 1) 平台若重新注入 STS，则同步到 .env（obsutil 配置由应用在上传时自愈）
if [ -f /tmp/hw_creds.sh ]; then
  "$PY" - <<'EOF'
import re, os
from pathlib import Path
creds = {}
for line in Path('/tmp/hw_creds.sh').read_text(errors='ignore').splitlines():
    line = line.strip()
    if line.startswith('export '):
        k, _, v = line[7:].partition('=')
        creds[k.strip()] = v.strip().strip('"').strip("'")
env = Path('.env')
if env.exists() and creds.get('HW_ACCESS_KEY'):
    txt = env.read_text()
    def setk(txt, k, v):
        if re.search(rf'^{k}=.*$', txt, re.M):
            return re.sub(rf'^{k}=.*$', f'{k}={v}', txt, flags=re.M)
        return txt.rstrip('\n') + f'\n{k}={v}\n'
    txt = setk(txt, 'OBS_AK', creds['HW_ACCESS_KEY'])
    txt = setk(txt, 'OBS_SK', creds['HW_SECRET_KEY'])
    txt = setk(txt, 'OBS_TOKEN', creds.get('HW_SECURITY_TOKEN', ''))
    env.write_text(txt)
    os.chmod(env, 0o600)
    print('env STS synced')
EOF
fi

# 2) uvicorn（后端）
if ! pgrep -f 'uvicorn app.main:app' >/dev/null; then
  setsid nohup $PY -m uvicorn app.main:app --host "$APP_HOST" --port "$APP_PORT" >> log/uvicorn.log 2>&1 &
  echo "uvicorn started :$APP_PORT"
else
  echo "uvicorn already running"
fi

# 3) Caddy（前端入口：反代 /api、静态资源、SPA、域名自动 HTTPS）
CADDY_BIN="$(command -v caddy || echo caddy)"
if ! pgrep -f 'caddy run --config' >/dev/null; then
  setsid nohup "$CADDY_BIN" run --config "$ROOT/Caddyfile" --adapter caddyfile >> log/caddy.log 2>&1 &
  echo "caddy started :$APP_ADDR"
else
  echo "caddy already running"
fi

sleep 4
curl -s -o /dev/null -w 'health(api):%{http_code}\n' "http://127.0.0.1:$APP_PORT/api/health"
curl -s -o /dev/null -w 'site(caddy):%{http_code}\n' "http://127.0.0.1:$CADDY_PORT/"
echo "提示：公网访问用 huaweicloud_sandbox_expose_tunnel 暴露 $CADDY_PORT；生产用域名时设 APP_ADDR=your.domain，Caddy 自动 HTTPS"
