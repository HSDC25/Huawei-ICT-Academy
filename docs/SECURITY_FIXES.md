# 安全修复说明（2026-11-17 复审后）

本次针对审计报告中未修复/半修项做了第二轮修复，范围：

| 编号 | 状态 | 修复内容 |
|---|---|---|
| H-3 | 已修复 | `Caddyfile` / `deploy/Caddyfile.129` 的访问日志使用 `format filter` 删除 `X-Access-Token`、`Authorization`、`Cookie`、`Proxy-Authorization` 与响应 `Set-Cookie`；日志级别为 INFO |
| M-2 | 已修复 | 分块上传按 `size_bytes` 计算 `expected_parts`，限制分片序号与累计写入量；超限/合并失败立即删除目录并作废会话；过期会话与 24h 残留目录定期清理；并发会话上限 200 |
| M-3 | 已修复 | 不再通过 `obsutil config -i/-k/-t` 传递凭据；改为写入 `data/obs-home/.obsutilconfig`（目录 0700、文件 0600），并通过 `HOME` / `OBS_ACCESS_KEY_ID` 等子进程环境传给 obsutil |
| M-8 | 已修复 | token 改为 `<expires>.<jti>.<signature>`，增加服务端会话表 `active_sessions`；新增 `POST /api/session/logout` 按 `jti` 吊销；重启后所有旧 session 失效 |
| M-1 | 完善 | MIME 与扩展名必须同类别（`video/*` 配视频扩展名、`image/*` 配图片扩展名）；空 MIME 时按扩展名兜底；`_is_image_upload` 去掉 OR 误判 |
| M-7 | 保持 | `DOWNLOAD_SECRET` 为空时默认拒绝下载；仅 `ALLOW_INSECURE_DOWNLOADS=1` 的开发模式放行 |
| 配置 | 补齐 | `.env.example` 增加 `ACCESS_TOKEN`、`DOWNLOAD_SECRET`、TTL、分块大小、FFmpeg 路径、OBS 直连/私有目录等变量 |
| 测试 | 重写 | `tests/test_security.py` 覆盖 H-1/H-2/M-1/M-2/M-4/M-6/M-7/M-8、OBS argv 与 Caddy 脱敏配置 |

## 部署前必须处理

1. **配置独立签名密钥**
   ```bash
   openssl rand -hex 32   # 填入 DOWNLOAD_SECRET
   ```
   `DOWNLOAD_SECRET` 不得等于 `ACCESS_TOKEN`。未配置时 `/api/session` 返回 503，计划下载返回 403。

2. **旧 token 全部失效**
   token 格式已从 `<expires>.<sig>` 改为 `<expires>.<jti>.<sig>`。升级后旧的 session token、登录链接（包括邮件中的）都无法使用，需要重新执行 `scripts/send_access_email.py` 发码。

3. **Caddy 版本**
   `format filter` 需要 Caddy >= 2.5。低于该版本请先升级，否则配置无法加载。升级后轮转并清理历史日志：旧日志可能已经记录了 `X-Access-Token`，应视为已泄露凭据。

4. **OBS 凭据目录**
   默认写入 `data/obs-home/.obsutilconfig`（0700/0600），可通过 `OBS_HOME` 覆盖。`deploy/bukaopu.service` 的 `ReadWritePaths=/home/ubuntu/bukaopu/data` 已覆盖默认路径；`ProtectHome=read-only` 不再影响 obsutil。若使用自定义 `OBS_HOME`，需同步加入 `ReadWritePaths`。

5. **分块上传行为变化**
   - 初始化时声明的大小是硬上限，累计分片超过即 413 并清理会话；
   - 分片序号必须小于 `ceil(size_bytes / chunk_size)`；
   - 同一分片允许覆盖（网络重试幂等）；
   - 超过 24 小时的残留上传目录会被自动删除。

## 测试

```bash
uv run pytest tests/test_security.py -q
```

本机（Windows，无 fastapi/pytest）只做了 Python 3.8 语法编译和 `app.security` 纯函数自测（token 三段格式、TTL 上限、下载签名、非 ASCII 比较均通过）。完整路由测试需在项目依赖环境中执行。

## 仍未修复

- **M-5**：媒体接口已纳入限流，但仍无全局 FFmpeg 并发信号量/任务队列上限；高并发下 CPU 仍可能被打满。
- **H-4（部分）**：预览不再删除源文件，但转码结束后源文件仍在 600s 后被删除，同一 `upload_id` 转码完成 10 分钟后无法二次转码。若需要二次处理，请调大 `SIGNED_URL_TTL_SECONDS` 或改为桶生命周期清理。
- **M-8（部分）**：登录票据一次性仍存于单进程内存，多 worker / 水平扩展下需改用 Redis 或数据库实现原子消费。
- **L-2/L-3/L-4/L-6**：应用层 CSP 仍允许任意 `https:`；主 Caddyfile 未加 HSTS/COOP/COEP/Permissions-Policy；`deploy/Caddyfile.129` 仍把 `/api/uploads*` 固定返回 410；fail2ban 的 `ignoreip` 公网 IP 与 `index.html` 内联脚本问题仍在。
- **M-1 剩余**：同类别内容伪装仍可能（例如 `image/png` + `.png` 里放非图片数据），尚未加入文件头魔数校验；建议下一步用 `ffprobe` / 图片解码验证真实类型。