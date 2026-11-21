# 浏览器内本地 HDR 查看器 · 计划书

> 版本 v0.1（2026-11-21）· 状态：待评审 · 不涉及服务端改造
> 目标读者：项目组、答辩演示设计

---

## 1. 结论先行

**做，但只做"本地预览器"，不做"云端看图服务"。**

用户把 JXL/AVIF 拖进浏览器，文件**不经网络、不进 OBS、不产生任何后端请求**，由 WebAssembly 解码器在本地解出 16-bit 浮点像素，再用 WebGL2 做可控的 tone map 显示。核心价值不是"把图看清楚"，而是**解决当前产物最大的使用障碍**——HDR 原始信号在任何普通看图软件里打开都会发暗、发灰，用户第一反应是"文件坏了"。

| 方案 | 解码 | 显示 | 结论 |
|---|---|---|---|
| A 原生直显 | 浏览器内置（Chrome 155+ / Firefox 158+） | 浏览器色彩管理 | 作为快速路径保留，不可控 |
| **B WASM + WebGL2（推荐）** | jxl-oxide-wasm（f32/u16 输出） | 自定义 tone map | **MVP 主干**，兼容性最好、曲线可调 |
| C WebGPU HDR 直显 | 同上 | `rec2100-hlg` + float16 canvas | 增强项，覆盖率不足，不进 MVP |

---

## 2. 为什么要做

### 2.1 现状缺口

当前链路的产物是 JXL（`rgb48le` / BT.2020 / HLG）。它是对的——信号级比对 PSNR 49.8 dB，HDR 真正原样保留。但**用户拿到手没法看**：

- Windows 照片、微信、QQ 图片查看器不认 JXL
- 即便认得，也不做 tone map，HLG 信号直接压到 SDR 屏幕上 → 发暗发灰
- 唯一"正常"的是那 6 张 SDR JPG 预览，数量太少

于是出现典型的体验断裂：**技术上完全正确，用户却以为文件坏了**。

### 2.2 为什么必须是"本地"

不是技术上不能上传，而是**不该上传**：

1. 用户素材是私人的，看一张图不该产生一次云端副本
2. 演示场合网络不可靠，本地解码没有等待
3. 与主链路解耦——查看器挂了不影响转码

### 2.3 与现有链路的关系

```text
现有：上传 → OBS → FFmpeg → JXL 产物 → 下载到本地
新增：下载到本地 → 拖进浏览器 → 本地解码 → 屏幕
                                        ↑ 只在这一段加东西，前面不动
```

查看器是**纯前端附加页**，不改后端一行代码。

---

## 3. 硬约束（2026-11 实测）

### 3.1 浏览器对 JXL 的原生支持

| 浏览器 | 原生解码 | 备注 |
|---|---|---|
| Chrome 155+ | ✅ 默认开启 | 用 jxl-rs（Rust）解码器，2026-10 稳定 |
| Firefox 158+ | ✅ 默认开启 | 同一 Rust 解码器 |
| Safari 17+ | ⚠️ 部分 | 仅静态图，无动画/渐进 |
| Edge | ❌ | 同 Chromium 但未列入支持 |

结论：**不能只靠原生**。Edge 在桌面端占比不低，且演示机不确定。

### 3.2 HDR 显示的三个不可控层

即使浏览器解码成功，能否"看到 HDR"取决于：

1. 浏览器是否启用 HDR 渲染路径（Chrome 需 HDR 屏 + 系统 HDR 开启）
2. 系统是否处于 HDR 输出状态
3. 显示器是否真的支持 HDR

**任何一层不满足，用户看到的仍是 SDR。** 这是查看器必须自带 tone map 的根本原因——不能把"看起来正常"寄托在用户环境上。

### 3.3 体积与性能预算

| 项 | 预算 |
|---|---|
| 解码器 WASM（jxl-oxide，br 压缩后） | ≤ 400 KB |
| 首屏 JS + CSS | ≤ 80 KB |
| 1080p 单帧解码 | ≤ 500 ms |
| 4K 单帧解码 | ≤ 2 s |
| 拖动滑块时渲染 | ≥ 50 fps |
| 单图内存峰值 | ≤ 250 MB |

---

## 4. 技术方案

### 4.1 解码层

**主选：`jxl-oxide-wasm`（v0.12.6+）**

选它的理由：

| 维度 | 说明 |
|---|---|
| 输出格式 | 原生支持 `f32 [0,1]` / `u16` / `u8` 三种，**这是能不能看 HDR 的分水岭** |
| 体积 | 约 143 KB wasm 增量（社区实测），远小于 libjxl 完整构建 |
| 安全性 | 纯 Rust、MIT/Apache-2.0、无 unsafe，与 Chrome 采用同类实现思路 |
| 色彩 | 支持 CICP / ICC，可拿到原始 transfer（HLG/PQ） |

**次选：`@jsquash/jxl`（libjxl WASM）**
问题是 `decode()` 只返回 8-bit `ImageData`，HDR 精度在这一步就丢了。**仅作为降级方案**，用于"能看就行"的场景。

**快速路径：原生 `<img>`**
若 `HTMLImageElement` 能成功解码 `.jxl`（Chrome 155+/Firefox 158+），可以直接走原生，省掉 WASM 下载。用特性探测决定走哪条：

```js
const canNative = await new Promise((resolve) => {
  const img = new Image();
  img.onload = () => resolve(true);
  img.onerror = () => resolve(false);
  img.src = blobUrl; // 一张内置的 1×1 探测 JXL
});
```

### 4.2 渲染层

**SDR 路径（MVP，必须做）**

```text
WASM 解出 f32 RGB（按 CICP 判定 HLG/PQ）
  → 上传为 WebGL2 RGBA16F 纹理
  → 片元着色器：EOTF 还原（HLG/PQ → 线性）→ 曝光/曲线 → OETF 到 sRGB
  → 输出到 canvas（display-p3 或 srgb）
```

tone map 曲线提供三档，与服务器链路对齐：

| 曲线 | 特点 | 对应场景 |
|---|---|---|
| Mobius (param 0.3) | 与 `_build_tonemap_filter` 一致 | **默认**，与产物口径统一 |
| ACES Filmic | 高光更柔，饱和度略降 | 展示用 |
| Reinhard | 平缓，适合暗场 | 调试用 |

另加"线性（不 tone map）"档，用于肉眼确认文件里到底存了什么。

**HDR 直显路径（增强，可选）**

WebGPU：`rgba16float` + `colorSpace: 'rec2100-hlg'` + `toneMapping: { mode: 'extended' }`。
仅在 `navigator.gpu` 可用且系统处于 HDR 时启用，否则隐藏开关。**不作为验收项**。

### 4.3 色彩管理要点

- 从 JXL 头部读 CICP：`primaries` / `transfer` / `matrix` / `range`
- HLG 用 `arib-std-b67` 的 EOTF，PQ 用 `smpte2084`
- 必须先**线性化再 tone map**，顺序反了就是当前"发暗发灰"的根因
- 输出色彩空间按显示器能力选 `srgb` / `display-p3`，用 `canvas.getContext('2d', {colorSpace})` 或 WebGL 的 `drawingBufferColorSpace`

### 4.4 "零上传"怎么证明

不是嘴上说，而是**用浏览器策略锁死**：

```http
Content-Security-Policy:
  default-src 'self';
  script-src 'self' 'wasm-unsafe-eval';
  img-src 'self' blob: data:;
  connect-src 'none';
  form-action 'none';
```

`connect-src 'none'` 意味着页面内的 `fetch`/`XHR`/`WebSocket`/`sendBeacon` **全部被浏览器拒绝**。文件只能经 `File` → `ArrayBuffer` → WASM 内存，物理上没有出口。

再加一条可见证据：页面角落显示"本次会话对外请求：0（静态资源除外）"，用 `PerformanceObserver` 统计。

---

## 5. 架构

### 5.1 模块划分

```text
static/hdr-viewer.html          独立页面，不依赖主站 JS
static/js/hdr-viewer/
  main.js          入口：拖放、文件队列、UI 绑定
  decode.worker.js 解码 Worker（WASM 在此加载，不阻塞主线程）
  renderer.js      WebGL2：纹理上传、tone map shader、缩放平移
  color.js         CICP 解析、EOTF/OETF、色彩空间换算
  meta.js          元数据面板（分辨率/位深/CICP/文件大小/distance 估算）
  wasm/            jxl_oxide_bg.wasm + 胶水层
```

### 5.2 数据流

```text
File (拖入)
  → arrayBuffer()
  → postMessage 到 Worker
  → jxl-oxide 解码 → { width, height, f32: Float32Array, cicp }
  → transfer 回主线程（Transferable，零拷贝）
  → WebGL2 纹理（RGBA16F）
  → shader tone map → canvas
```

### 5.3 关键实现约束

- Worker 里解码，主线程只做渲染，**保证拖动滑块不掉帧**
- `Float32Array` 用 Transferable 移交，避免结构化克隆的整块拷贝
- 多图队列串行解码，同一时刻只保留 1 张全量像素 + N 张缩略图
- 缩略图按需解码（jxl-oxide 支持降采样解码，可直接出 1/8 尺寸）

---

## 6. 界面

一屏三区，不做多页跳转：

```text
┌──────────────────────────────────────────────┐
│ 拖入 .jxl / .avif 文件    零上传 · 本地解码    │
├──────────────────────┬───────────────────────┤
│                      │ 元数据                │
│      图像预览         │  1920×1080 · 10bit    │
│   （可缩放/平移）      │  BT.2020 / HLG        │
│                      │  284 KB · distance≈1  │
│                      ├───────────────────────┤
│                      │ 显示                  │
│                      │  曲线 [Mobius ▾]      │
│                      │  曝光 ────●────       │
│                      │  高光 ──●──────       │
│                      │  [ ] 显示 HDR 原始     │
├──────────────────────┴───────────────────────┤
│ 缩略图条（多文件时出现）                        │
└──────────────────────────────────────────────┘
```

必备交互：

- 拖放 / 点击选择 / 粘贴（Ctrl+V 从剪贴板）
- 滚轮缩放、拖拽平移、双击复位
- `空格` 在 tone map 与原样之间切换（演示时最直观的对比）
- 多文件时方向键切换

---

## 7. 验收标准

功能：

- [ ] 拖入 1920×1080 HLG JXL，1.5 秒内出现正确亮度画面
- [ ] 拖入 4K PQ JXL，正常显示且缩放流畅
- [ ] `空格` 切换"原样 / tone map"，亮度差异明显可辨
- [ ] 元数据面板正确读出 CICP、位深、尺寸
- [ ] 断网后仍然可用（除首次加载静态资源）

非功能：

- [ ] DevTools Network 面板：拖入文件后**零新增请求**
- [ ] 拖动曝光滑块时 ≥ 50 fps
- [ ] 单图内存峰值 ≤ 250 MB
- [ ] Edge / Chrome / Firefox 三家均可显示（Edge 走 WASM 路径）

---

## 8. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| WASM 首次加载 1–2 s | 首屏空窗 | 骨架屏 + 预加载提示；主站不加载，只在查看器页拉取 |
| 4K/8K 图内存爆炸 | 标签页崩溃 | 降采样解码（1/2、1/4）；超过 2000 万像素提示 |
| WebGL2 float 纹理不支持 | 无法渲染 | 探测 `EXT_color_buffer_float`，降级到 8-bit 预览 + 提示 |
| Edge 无原生 JXL | 打不开 | 一律走 WASM 路径，不依赖原生 |
| 用户以为"没上传=不安全" | 信任问题 | CSP 锁死 + 请求计数可见 + 文案直说 |
| tone map 与服务器不一致 | 对比困惑 | 默认曲线与 `_build_tonemap_filter` 完全对齐（Mobius 0.3 / npl 150） |

---

## 9. 分期

**P0 · 能用（MVP）**

- 独立页 + 拖放 + 单文件
- jxl-oxide-wasm 解码 f32
- WebGL2 tone map（Mobius 固定）
- 元数据面板
- CSP 零上传

**P1 · 好用**

- 曝光/高光实时调节
- 三种曲线 + 原样对比（空格）
- 多文件队列 + 缩略图条
- 缩放/平移、像素级查看

**P2 · 增强（视演示需要）**

- AVIF / 16-bit PNG 输入
- 直方图、削顶高光警告
- HDR 直显（WebGPU）
- 与服务器产物并排对比（同一帧的 JXL vs SDR JPG）

---

## 10. 明确不做

- ❌ 不做任何形式的上传、转存、分享链接
- ❌ 不做图片编辑（裁剪/调色导出）
- ❌ 不做批量格式转换（那会诱导"顺便传一下服务器"）
- ❌ 不往主站首页塞入口，避免首屏背 WASM 包

---

## 11. 待确认（需要拍板）

1. 入口位置：独立页 `/static/hdr-viewer.html` 直接给链接，还是在结果页加"在浏览器中查看 HDR"按钮跳转？
2. 是否需要与服务器 tone map 结果做并排对比（P2 项，实现成本中等）？
3. 演示机浏览器版本是否需要提前锁定（决定原生路径能否用上）？
