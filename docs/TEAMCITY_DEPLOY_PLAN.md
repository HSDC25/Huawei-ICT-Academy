# TeamCity 本机部署可行性评估与计划书

> 评估时间：2026-11-22  
> 评估机器：华为云 AI 开发者空间沙箱（openEuler 22.03 / aarch64）

---

## 一、机器环境概览

| 项目 | 值 | 评估 |
|------|-----|------|
| 操作系统 | openEuler 22.03 LTS | ✅ Linux，TeamCity 支持 |
| CPU 架构 | **aarch64 (ARM64)** | ⚠️ 需确认 JDK 有 ARM64 版本 |
| CPU 核数 | 7 核 | ✅ 充足 |
| 内存 | 12 GB 总 / **9.5 GB 可用** | ✅ TeamCity server+agent 约需 2.5GB |
| 磁盘 | 119 GB 可用（/）+ 42 GB（/root） | ✅ 充足 |
| Java | **未安装** | ❌ 需安装 JDK 17+ |
| Docker | 未安装 | — 不走 Docker 方案 |
| systemd | v249 | ✅ 可做服务管理 |
| 包管理器 | dnf / yum | ✅ |
| 端口 8111/8112 | 空闲 | ✅ TeamCity 默认端口可用 |

### 已有服务占用

| 服务 | 端口 | 内存占用 |
|------|------|---------|
| FastAPI (uvicorn) | 8000 | ~200MB |
| Caddy | 8080 | ~40MB |
| DevBridge 隧道 | — | ~15MB |
| **合计** | | **~255MB** |

剩余可用内存 9.5GB，TeamCity server（~2GB）+ agent（~0.5GB）= 2.5GB，**绰绰有余**。

---

## 二、TeamCity 系统要求对照

| 要求 | 本机 | 结论 |
|------|------|------|
| JRE 17+ (TeamCity 2024+) | 无，但可从 GitHub 下载 Temurin JDK 17 ARM64 | ⚠️ 需手动安装 |
| 2GB+ 内存 | 9.5GB 可用 | ✅ |
| 5GB+ 磁盘 | 119GB 可用 | ✅ |
| Linux x86_64 或 ARM64 | aarch64 | ✅ TeamCity 是 Java 应用，JDK 有 ARM64 版即可 |
| 网络访问（首次下载） | JetBrains CDN 可达（302）、GitHub 可达 | ✅ |

### 关键发现

1. **dnf 仓库只有 Java 11**，TeamCity 2024+ 要求 JRE 17+
2. **Adoptium Temurin JDK 17 有 aarch64 版本**，GitHub 下载可达（HTTP 302）
3. **TeamCity tar.gz 可从 JetBrains 下载**（HTTP 302 重定向到 CDN）
4. TeamCity 是纯 Java 应用，**只要有 ARM64 JDK 就能跑**，不依赖原生二进制

---

## 三、队友现有 CI 方案

队友在 README 中描述：

> 持续集成跑在本机 TeamCity（2026.2.2）上，构建配置「本地测试 (pytest)」由两步组成：
> `uv sync --frozen` → `uv run pytest -q`；最近一次构建 163 通过 / 5 跳过，耗时约 80 秒。

队友的 `ci/teamcity_setup.ps1` 是 **Windows PowerShell 脚本**，用于在 Windows 本机创建 TeamCity 构建配置。本机是 Linux，需要改写为 bash/curl 等价脚本。

---

## 四、部署计划

### 阶段 1：安装 JDK 17（Temurin ARM64）

```
1. 从 GitHub 下载 Temurin JDK 17 aarch64 tar.gz
   URL: https://github.com/adoptium/temurin17-binaries/releases/download/jdk-17.0.13%2B11/OpenJDK17U-jdk_aarch64_linux_hotspot_17.0.13_11.tar.gz
2. 解压到 /opt/jdk17
3. 配置 JAVA_HOME 和 PATH
4. 验证 java -version
```

**预计耗时**：2-5 分钟（取决于下载速度）  
**风险**：GitHub 下载可能慢，可换华为镜像或 SDKMAN

### 阶段 2：下载并安装 TeamCity Server

```
1. 下载 TeamCity tar.gz
   URL: https://download.jetbrains.com/teamcity/TeamCity-2024.1.tar.gz
2. 解压到 /opt/TeamCity
3. 配置 server.port=8111（默认）
4. 首次启动会初始化 H2 内置数据库（足够 CI 用，无需外部数据库）
5. 访问 http://127.0.0.1:8111 完成首次设置（创建管理员账号）
```

**预计耗时**：5-10 分钟（下载 + 首次启动初始化）  
**内存占用**：~2GB  
**风险**：首次启动需 Web 向导完成初始化，可通过 REST API 或配置文件跳过

### 阶段 3：安装并注册 Build Agent

```
1. 从 TeamCity server 下载 agent.zip
   URL: http://127.0.0.1:8111/update/agent.zip
2. 解压到 /opt/TeamCity/buildAgent
3. 配置 agent.properties 指向 serverUrl=http://127.0.0.1:8111
4. 启动 agent（agent.sh start）
5. 在 Web UI 中授权 agent
```

**预计耗时**：2-3 分钟  
**内存占用**：~0.5GB

### 阶段 4：创建构建配置（改写 PowerShell → bash）

将队友的 `ci/teamcity_setup.ps1` 逻辑改写为 bash + curl：

```
1. 通过 TeamCity REST API 创建项目 "yanlian"
2. 创建构建配置 "本地测试 (pytest)"
3. 添加构建步骤 1: uv sync --frozen
4. 添加构建步骤 2: uv run pytest -q
5. 不挂 VCS 根，步骤脚本 cd 到工作副本直接跑
6. 触发首次构建
```

**预计耗时**：2 分钟

### 阶段 5：配置 systemd 服务（可选，防重启丢失）

```
1. 创建 /etc/systemd/system/teamcity-server.service
2. 创建 /etc/systemd/system/teamcity-agent.service
3. systemctl enable + start
```

---

## 五、资源影响评估

| 项目 | 部署前 | 部署后 | 影响 |
|------|--------|--------|------|
| 内存 | 2.4GB 已用 | ~5GB 已用 | 仍有 7GB 可用，不影响 FastAPI/Caddy |
| 磁盘 | 68GB 已用 | ~73GB 已用 | TeamCity+JDK 约占 5GB |
| CPU | 低 | 构建时短暂高 | 构建约 80 秒，非持续 |
| 端口 | 8000/8080 | +8111 | 不冲突 |

**结论：对现有服务无实质影响。**

---

## 六、风险与缓解

| 风险 | 概率 | 缓解方案 |
|------|------|---------|
| JDK 下载慢/失败 | 中 | 备选：SDKMAN、华为镜像、dnf 装 java-11 + 降级 TeamCity 到支持 J11 的旧版 |
| TeamCity 下载慢 | 中 | 备选：分块下载、换镜像源 |
| 首次设置 Web 向导需手动 | 低 | 可通过 REST API 或 `teamcity-server.properties` 预配置跳过 |
| ARM64 兼容问题 | 低 | TeamCity 是纯 Java，JDK 有 ARM64 版即可 |
| 沙箱重启后丢失 | 高 | 用 systemd 服务 + 数据目录持久化到 /root |

---

## 七、总结

**这台机器可以跑 TeamCity。**

- 硬件资源充足（9.5GB 内存、119GB 磁盘、7 核 CPU）
- 只需补一个 JDK 17（仓库没有，但可从 GitHub 下载 ARM64 版）
- TeamCity 本身是纯 Java 应用，平台无关
- 队友的 PowerShell 脚本需改写为 bash 版本
- 对现有 FastAPI + Caddy 服务无影响

**预计总部署时间：15-25 分钟**
