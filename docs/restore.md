# 项目恢复与部署指南（靠谱的不靠谱工坊）

本项目为「靠谱的不靠谱工坊」云端视频工坊（FastAPI + 服务端 FFmpeg + OBS）。
**代码与大型二进制分两处保存**，换机/重建沙箱时按本指南恢复。

> 安全约定：本文档不包含任何密钥、口令或具体敏感配置。所有 `<...>` 均为占位符，请从团队的安全渠道（密钥管理服务 / 控制台）获取后替换。`.env` 永不提交到 GitHub。

## 1. 组件分布

| 内容 | 位置 |
|---|---|
| 项目完整代码、`LICENSE`(GPL-2.0)、README | GitHub：`HSDC25/Huawei-ICT-Academy`（main） |
| 编译好的 Python 3.14.10（aarch64） | GitHub：`runtime/python-3.14.10-linux-aarch64.tar.xz` |
| FFmpeg n9.0 静态包（aarch64） | OBS：`<OBS_BACKUP_PREFIX>/ffmpeg-n9.0-latest-linuxarm64-gpl-9.0.tar.xz` |
| Caddy / obsutil / 中文字体（运行时包） | OBS：`<OBS_BACKUP_PREFIX>/bukaopu-runtime-<date>.tar.gz` |
| 项目整包备份 | OBS：`<OBS_BACKUP_PREFIX>/bukaopu-workshop-<date>.tar.gz` |
| HDR 处理方案文档 | OBS：`<OBS_BACKUP_PREFIX>/HDR_PIPELINE_PLAN.md` |

原则：**代码走 GitHub，大二进制走 OBS**。

## 2. 前置条件

- aarch64 Linux（EulerOS / openEuler 或兼容）
- `git`、`curl`、`tar`、`xz`、`uv`、系统 `python3`
- OBS 访问凭证（STS 临时凭证或永久 AK/SK）
- DevBridge API Key（仅需要公网访问时）

## 3. 目录约定（全部放持久盘）

```
/workspace/yanlian        # 项目代码（git clone）
/workspace/persist/       # 运行时依赖（Python/FFmpeg/Caddy/obsutil/字体）
```

## 4. 恢复步骤

### 4.1 拉取代码

```bash
cd /workspace
git clone git@github.com:HSDC25/Huawei-ICT-Academy.git yanlian
cd yanlian
```

### 4.2 解压 Python 运行时（版本必须为 3.14.10）

```bash
mkdir -p /workspace/persist
tar xJf runtime/python-3.14.10-linux-aarch64.tar.xz -C /workspace/persist
/workspace/persist/python3.14/bin/python3.14 -V   # 应输出 Python 3.14.10
```

### 4.3 准备 obsutil 并配置凭证

```bash
mkdir -p /workspace/persist/bin /workspace/persist/fonts
curl -sSL -o /tmp/obsutil.tgz <OBSUTIL_ARM64_DOWNLOAD_URL>
tar xzf /tmp/obsutil.tgz -C /workspace/persist
ln -sfn $(ls -d /workspace/persist/obsutil_linux_arm64*/obsutil | head -1) /workspace/persist/bin/obsutil

# 用环境变量注入凭证（不要写进文档或仓库）
/workspace/persist/bin/obsutil config \
  -i="$HW_ACCESS_KEY" -k="$HW_SECRET_KEY" -t="$HW_SECURITY_TOKEN" -e=<OBS_ENDPOINT>
```

### 4.4 拉取 OBS 上的大二进制

```bash
# FFmpeg
/workspace/persist/bin/obsutil cp <OBS_BACKUP_PREFIX>/ffmpeg-n9.0-latest-linuxarm64-gpl-9.0.tar.xz /workspace/persist/ -f -p=8 -j=8
tar xJf /workspace/persist/ffmpeg-n9.0-latest-linuxarm64-gpl-9.0.tar.xz -C /workspace/persist
ln -sfn /workspace/persist/ffmpeg-n9.0-latest-linuxarm64-gpl-9.0 /workspace/persist/ffmpeg

# Caddy / 字体等（运行时包）
/workspace/persist/bin/obsutil cp <OBS_BACKUP_PREFIX>/bukaopu-runtime-<date>.tar.gz /workspace/persist/ -f -p=8 -j=8
tar xzf /workspace/persist/bukaopu-runtime-<date>.tar.gz -C /workspace/persist
```

### 4.5 建虚拟环境并装依赖

```bash
cd /workspace/yanlian
rm -rf .venv
uv venv --python /workspace/persist/python3.14/bin/python3.14 .venv
uv sync --python /workspace/persist/python3.14/bin/python3.14 \
        --index https://pypi.tuna.tsinghua.edu.cn/simple
```

### 4.6 配置 .env（占位，值从安全渠道获取）

```bash
cp docs/env.template .env    # 若无模板，按 .env.example 新建
```

需要配置的关键项（**值不要写进文档/仓库**）：

- `OBS_BUCKET` / `OBS_REGION` / `OBS_ENDPOINT`
- `OBS_AK` / `OBS_SK` / `OBS_TOKEN`
- `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`
- `ACCESS_TOKEN`（页面访问口令）
- `FFMPEG_PATH=/workspace/persist/ffmpeg/bin/ffmpeg`
- `FFPROBE_PATH=/workspace/persist/ffmpeg/bin/ffprobe`
- `MPC_MODE=server-ffmpeg`

### 4.7 启动服务

```bash
cd /workspace/yanlian
export APP_PORT=8000 CADDY_PORT=8080 APP_STATIC_DIR=/workspace/yanlian/static PRESERVE_HDR=1
bash scripts/start_all.sh
```

### 4.8 暴露公网（可选）

```bash
devbridge host <tunnelId> -p 8080
# 或调用 DevKit MCP：huaweicloud_sandbox_expose_tunnel(port=8080)
```

## 5. 验证

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/api/health
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/
# 公网：https://<tunnelId>-8080.devbridge-s2.hwtunnel.com/
```

上传走 2MB 分片、转码走异步任务 + 进度轮询；HDR 源默认 `PRESERVE_HDR=1` 原样保留（10bit/色彩标签不变）。

## 6. 备份策略

- 每次改动：`git add -A && git commit && git push`（代码）。
- 大二进制与整包：上传 OBS `<OBS_BACKUP_PREFIX>/`。
- 不要在 GitHub 提交 `.env`、`.venv/`、上传数据、日志。

## 7. 许可与说明

- 项目 GPL-2.0；FFmpeg 为 `--enable-gpl` 静态构建，分发需保留对应源码与许可。
- 公网地址随沙箱存亡：持久沙箱闲置 1 小时自动关机，重连后需重新暴露；回收上限 7 天。
