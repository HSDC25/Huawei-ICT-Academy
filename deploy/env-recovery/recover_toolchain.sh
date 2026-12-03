#!/bin/bash
# 机器重启后恢复完整工具链（从 /root/persistent 备份）
# 只恢复工具链组件，不碰运行中的 /opt/job-envs、/opt/hwcloud、/opt/llmux
set -u
SRC=/root/persistent
PY314=/root/.local/share/uv/python/cpython-3.14.10-linux-aarch64-gnu/bin/python3.14

echo "[1] bin 工具 (uv/caddy/git/curl/openssl/git-lfs ...)"
cp -a $SRC/usr-local/bin/* /usr/local/bin/ 2>/dev/null
chmod +x /usr/local/bin/git* /usr/local/bin/curl /usr/local/bin/openssl /usr/local/bin/uv /usr/local/bin/uvx 2>/dev/null || true
# 覆盖 PATH 更靠前的旧 uv
[ -d /usr/local/python3.11/bin ] && cp -af $SRC/usr-local/bin/uv /usr/local/python3.11/bin/uv 2>/dev/null && chmod +x /usr/local/python3.11/bin/uv || true

echo "[2] lib / include"
cp -a $SRC/usr-local/lib/* /usr/local/lib/ 2>/dev/null
cp -r $SRC/usr-local/include/* /usr/local/include/ 2>/dev/null
echo "/usr/local/lib" > /etc/ld.so.conf.d/local.conf
ldconfig 2>/dev/null || true

echo "[3] Node v26.13.1"
rm -rf /usr/local/nodejs && cp -a $SRC/usr-local/nodejs /usr/local/nodejs 2>/dev/null
ln -sf /usr/local/nodejs/bin/node /usr/local/bin/node
ln -sf /usr/local/nodejs/bin/npm /usr/local/bin/npm
ln -sf /usr/local/nodejs/bin/npx /usr/local/bin/npx

echo "[4] JDK 21 (+TeamCity 后台)"
# JDK：目标缺失才拷贝(347M，必要工具链，同步)
[ -d /opt/jdk-21.0.13.1+2 ] || cp -a $SRC/opt/jdk-21.0.13.1+2 /opt/ 2>/dev/null || true
# TeamCity 体积大(3.7G)：已在则跳过；缺失则后台异步恢复，不阻塞开机自愈
if [ -d /opt/TeamCity ]; then
  echo "  TeamCity 已存在，跳过"
elif [ "${SKIP_TEAMCITY:-0}" = "1" ]; then
  echo "  SKIP_TEAMCITY=1，跳过 TeamCity"
else
  echo "  TeamCity(3.7G) 后台恢复中（不阻塞自愈）"
  ( cp -a $SRC/opt/TeamCity /opt/ >/tmp/teamcity_restore.log 2>&1 & ) || true
fi
ln -sf /opt/jdk-21.0.13.1+2/bin/java /usr/local/bin/java 2>/dev/null || true
ln -sf /opt/jdk-21.0.13.1+2/bin/javac /usr/local/bin/javac 2>/dev/null || true
printf 'export JAVA_HOME=/opt/jdk-21.0.13.1+2\nexport PATH=$JAVA_HOME/bin:$PATH\n' > /etc/profile.d/jdk21.sh

echo "[5] python3 -> 3.14.10"
if [ -x "$PY314" ]; then
  ln -sf "$PY314" /usr/local/bin/python3
  ln -sf "$PY314" /usr/local/bin/python
else
  echo "  WARN: $PY314 不存在"
fi

hash -r 2>/dev/null || true
echo "========== 恢复后验证 =========="
echo "python3: $(python3 --version 2>&1)"
echo "uv:      $(uv --version 2>&1)"
echo "node:    $(node -v 2>&1)"
echo "java:    $(java -version 2>&1 | head -1)"
echo "git:     $(git --version 2>&1)"
echo "openssl: $(openssl version 2>&1)"
echo "caddy:   $(caddy version 2>&1 | head -1)"
echo "hcloud:  $(hcloud version 2>&1 | head -1)"
echo "TeamCity:$(ls -d /opt/TeamCity 2>/dev/null || echo MISSING)"
echo "JDK:     $(ls -d /opt/jdk-21.0.13.1+2 2>/dev/null || echo MISSING)"
