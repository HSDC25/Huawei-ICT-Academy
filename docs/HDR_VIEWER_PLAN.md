# 浏览器内本地 HDR 查看器 · 计划书

> 版本 v0.1（2026-11-21）· 状态：待评审 · 不涉及服务端改造
> 目标读者：项目组、答辩演示设计

---

## 1. 结论先行

**做，但只做"本地预览器"，不做"云端看图服务"。**

用户把 JXL/AVIF 送进浏览器，由 WebAssembly 解码器在本地解出 16-bit 浮点像素，再用 WebGL2 做可控的 tone map 显示。**文件绝不会被上传**——结果页跳转时只发生一次对 OBS 的只读下载，本地拖放时连这一次都没有（见 §4.4）。核心价值不是"把图看清楚"，而是**解决当前产物最大的使用障碍**——HDR 原始信号在任何普通看图软件里打开都会发暗、发灰，用户第一反应是"文件坏了"。

| 方案 | 解码 | 显示 | 结论 |
|---|---|---|---|
| A 原生直显 | 浏览器内置（JXL: Chrome 155+ / Firefox 158+；AVIF: 全平台） | 浏览器色彩管理 | 作为快速路径保留，不可控 |
| **B WASM + WebGL2（推荐）** | jxl-oxide-wasm（f32/u16 输出） | 自定义 tone map | **MVP 主干**，兼容性最好、曲线可调 |
| C WebGPU HDR 直显 | 同上 | `rec2100-hlg` + float16 canvas | 增强项，覆盖率不足，不进 MVP |

AVIF 单独说明：它**基础支持面很广（约 93.4%）但 HDR 不可控**（Firefox 至今不支持 HDR 图像，Chrome/Safari 各做各的 tone map），因此只做 P1 的"原生直显"，能否升级为精确解码取决于 PoC，详见 §3.1.1。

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

### 3.1 浏览器对 JXL / AVIF 的原生支持

| 浏览器 | JXL 原生解码 | AVIF 基础 | AVIF HDR 显示 |
|---|---|---|---|
| Chrome 155+ / Edge | ✅ 默认开启（jxl-rs） | ✅ 85+ 起 | ✅ 在 HDR 屏上（Edge 同 Chromium） |
| Firefox 158+ | ✅ 默认开启 | ✅ 93+ 起 | ❌ **完全不支持 HDR 图像** |
| Safari 17+ / 26+ | ⚠️ 部分（仅静态图） | ✅ 16.4+ 起 | ✅ 26+ |
| Edge（旧版） | ❌ | ✅ | ✅ |

结论有四条：

1. **JXL 不能只靠原生**——Edge 与旧版 Chrome 不支持，必须 WASM 兜底
2. **AVIF 基础支持面极广**（约 93.4% 用户），可以放心走原生
3. **但"能打开 AVIF" ≠ "能看 HDR AVIF"**：Firefox 至今没有 HDR 图像支持，也没有排期
4. **演示机浏览器版本未定**（2026-11-21 确认"不清楚"）→ 按最坏情况（Edge / 旧版 Chrome，原生 JXL 不可用）设计，**WASM 为默认路径，原生仅作加载优化**。同时提供环境自检面板，把"不清楚"变成演示前 30 秒可消除的项（见 §7.2）

### 3.1.1 为什么 AVIF 的"支持好"帮不上 HDR 的忙

这是本项目最容易误判的一点。AVIF 支持率高，但那是**基础 SDR AVIF**：

| 场景 | 浏览器行为 | 用户看到 |
|---|---|---|
| SDR AVIF | 直接解码显示 | 正常 |
| HDR AVIF + HDR 屏 + HDR 系统 | 浏览器做 tone map 后输出 | 正常，范围扩展 |
| HDR AVIF + SDR 屏 | 浏览器**自动** tone map 压到 SDR | 正常，但曲线不可控 |
| HDR AVIF + Firefox | 按 SDR 解码 | **发暗发灰** |

关键问题在于：**tone map 是浏览器替你做的，曲线、峰值亮度、投影方式全都不可调**。同一张图在 Chrome 和 Safari 上亮度可能差一档，在 Firefox 上直接失真。这与 JXL 当前遇到的问题本质相同——只是 JXL 连"打开"都做不到，AVIF 是"打开了但不受控"。

另一个技术细节：`createImageBitmap(avifBlob)` 或 `ImageDecoder` 解出的都是 **8-bit RGBA**，HDR 信息在解码出口就被 tone map 掉了。**拿不到浮点像素，就做不了自定义曲线。**

### 3.1.2 因此查看器的输入策略

| 输入 | 解码路径 | 可控性 |
|---|---|---|
| **JXL（主）** | jxl-oxide-wasm → f32 | 完全可控 |
| AVIF（可选） | 先试原生 → 失败或需要精确控制时走 WASM | 原生不可控，WASM 可控 |
| PNG 16-bit | 原生 `createImageBitmap`（保留 16-bit 需 `colorSpaceConversion:'none'`） | 部分可控 |

AVIF 走 WASM 的话要用 libavif 的 wasm 构建（`@jsquash/avif` 同样只有 8-bit 出口），**需要单独 PoC 确认能否拿到 10-bit**。在确认之前，AVIF 只做"原生直显"，并在界面上标注"当前由浏览器 tone map，曲线不可调"。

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

**不要指望原生路径：它拿不到像素**

一个容易搞错的点——就算浏览器能原生显示 JXL（Chrome 155+ / Firefox 158+），`<img>` 渲染的结果**只存在于合成器里**，拿不到 `f32` 数据，也就无法调曲线。原生路径只能回答"这文件能不能打开"，无法提供本项目的核心能力。

因此定位调整为：

| 路径 | 何时使用 | 能力 |
|---|---|---|
| **WASM（默认）** | 始终优先 | 可 tone map、可调曝光/曲线、可读元数据 |
| 原生 `<img>` | 仅当 WASM 加载失败或 WebGL2 不可用 | 只能看，不可调；且 Edge 下直接不可用 |

由于演示机浏览器版本未定，**不做"原生优先"的乐观假设**。探测代码保留，但用途是"WASM 不可用时的兜底提示"，而不是加速：

```js
// 兜底探测：WASM 挂了才用，能显示就至少让用户看到图
const canNative = await new Promise((resolve) => {
  const img = new Image();
  img.onload = () => resolve(true);
  img.onerror = () => resolve(false);
  img.src = PROBE_JXL_URL; // 内置 1×1 探测图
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

不是嘴上说，而是**用浏览器策略锁死**。这里要区分两件事：

- **上传**：任何时候都不允许，没有任何出口
- **下载**：结果页跳转过来时需要（从 OBS 拉产物），只读、只 GET

```http
Content-Security-Policy:
  default-src 'self';
  script-src 'self' 'wasm-unsafe-eval';
  img-src 'self' blob: data: https://*.myhuaweicloud.com;
  connect-src https://*.myhuaweicloud.com;
  form-action 'none';
```

关键在于 **`connect-src` 里没有 `'self'`**：

| 行为 | 结果 |
|---|---|
| `fetch('https://obs.../frame.jxl')` | ✅ 允许（只读下载） |
| `fetch('/api/uploads/init', {method:'POST'})` | ❌ 被 CSP 拒绝 |
| `XMLHttpRequest` 到本站 | ❌ 被 CSP 拒绝 |
| `<form method="post">` | ❌ `form-action 'none'` |
| `navigator.sendBeacon('/api/...')` | ❌ 被 CSP 拒绝 |

也就是说：**页面在物理上没有上传通道**，连自己的后端都调不到。这条比任何文案都硬。

再加一条可见证据：角落显示"对外请求：1 次下载 / 0 次上传"，用 `PerformanceObserver` 统计 `resource` 条目并按 `initiatorType` 分类。

> 纯本地文件模式（用户自己拖文件进来）下，连这次下载都没有，计数为 0/0。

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

**入口一：结果页按钮跳转（主路径）**

```text
结果页「在浏览器中查看 HDR」
  → /static/hdr-viewer.html?src=<签名URL>&name=frame_00001.jxl&hint=hlg
  → fetch(src) 只读拉取（CSP 仅放行 OBS 域）
  → arrayBuffer
  → postMessage 到 Worker
  → jxl-oxide 解码 → { width, height, f32: Float32Array, cicp }
  → transfer 回主线程（Transferable，零拷贝）
  → WebGL2 纹理（RGBA16F）
  → shader tone map → canvas
```

**入口二：纯本地拖放**

```text
File (拖入 / 粘贴)
  → arrayBuffer()
  → 同上的 Worker → 渲染链路
```

两个入口在上游分叉、在解码前合流，渲染层完全复用。

### 5.3 结果页按钮的实现要点

- 按钮只在**产物含 JXL 时**出现（`media_artifact === 'frames'` 且格式为 hdr），否则不显示，避免点了才发现不支持
- 传什么：优先单帧 JXL 的签名 URL（`result.frames[i].jxl_url`），没有则用 `frames_zip_url` 并提示"ZIP 需先解压"
- `src` 参数做严格校验：只接受 `https://*.myhuaweicloud.com` 或 `blob:`，其它一律拒绝，避免被当成开放代理
- 新标签页打开（`target="_blank" rel="noopener"`），不打断当前转码流程
- 签名 URL 有效期 1 小时，过期后查看器提示"链接已过期，请重新生成"，并给出"改从本地选择文件"的兜底

### 5.4 关键实现约束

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
- 页头标注来源：`来自结果页 · 只读下载 1 次` / `本地文件 · 无任何网络请求`

---

## 7. 验收标准

### 7.1 功能与性能

功能：

- [ ] 拖入 1920×1080 HLG JXL，1.5 秒内出现正确亮度画面
- [ ] 拖入 4K PQ JXL，正常显示且缩放流畅
- [ ] `空格` 切换"原样 / tone map"，亮度差异明显可辨
- [ ] 元数据面板正确读出 CICP、位深、尺寸
- [ ] 断网后仍然可用（除首次加载静态资源）
- [ ] 结果页点「在浏览器中查看 HDR」→ 新标签页打开对应帧，只发生 1 次只读下载
- [ ] 签名 URL 过期时给出提示，并能一键改为"从本地选择文件"
- [ ] AVIF 拖入可显示；Firefox 下明确标注"当前浏览器不支持 HDR 图像，已按 SDR 显示"

非功能：

- [ ] DevTools Network 面板：拖入文件后**零新增请求**
- [ ] 拖动曝光滑块时 ≥ 50 fps
- [ ] 单图内存峰值 ≤ 250 MB
- [ ] Edge / Chrome / Firefox 三家均可显示（**全部走 WASM 路径**）

### 7.2 环境自检面板（演示前 30 秒必做）

演示机浏览器版本尚未确定，与其猜，不如让页面自己报。查看器页内置一个自检区（`?selftest=1` 或右上角"环境"按钮），逐项列出：

| 检查项 | 方法 | 不满足时的含义 |
|---|---|---|
| 浏览器与版本 | UA 解析 | 仅作记录，不阻断 |
| 原生 JXL 支持 | 1×1 探测图 | 不支持 → 只能走 WASM（预期常态） |
| WebAssembly | `typeof WebAssembly` | 不支持 → 查看器不可用 |
| WebGL2 | `getContext('webgl2')` | 不支持 → 退到 Canvas2D 8-bit 预览 |
| `EXT_color_buffer_float` | `getExtension(...)` | 缺失 → 用 RGBA8 纹理，高光会削顶 |
| HDR 屏幕 | `matchMedia('(dynamic-range: high)')` | 为 false → 只能看 tone map 后的 SDR（预期常态） |

面板底部给一句结论，例如：

> 当前环境：Edge 155 · WASM ✅ · WebGL2 ✅ · float 纹理 ✅ · HDR 屏 ❌
> 推荐路径：**WASM + tone map**（预期表现，可正常演示）

这项不是锦上添花——**它把"浏览器版本不清楚"这个风险，变成演示前点一下就能确认的事实**。

---

## 8. 风险与对策

| 风险 | 影响 | 对策 |
|---|---|---|
| WASM 首次加载 1–2 s | 首屏空窗 | 骨架屏 + 预加载提示；主站不加载，只在查看器页拉取 |
| 4K/8K 图内存爆炸 | 标签页崩溃 | 降采样解码（1/2、1/4）；超过 2000 万像素提示 |
| WebGL2 float 纹理不支持 | 无法渲染 | 探测 `EXT_color_buffer_float`，降级到 8-bit 预览 + 提示 |
| Edge 无原生 JXL | 打不开 | 一律走 WASM 路径，不依赖原生 |
| **演示机浏览器版本未知** | 现场才发现不支持 | 默认 WASM 路径 + 环境自检面板（§7.2），演示前 30 秒自查；并提前预热 WASM 缓存 |
| 用户以为"没上传=不安全" | 信任问题 | CSP 锁死 + 请求计数可见 + 文案直说 |
| tone map 与服务器不一致 | 对比困惑 | 默认曲线与 `_build_tonemap_filter` 完全对齐（Mobius 0.3 / npl 150） |
| 结果页签名 URL 1 小时过期 | 点开是 403 | 过期提示 + 一键改为"从本地选择文件" |
| AVIF 在 Firefox 上 HDR 失真 | 用户以为项目产物有问题 | 检测 `matchMedia('(dynamic-range: high)')` 与引擎，明确标注"当前浏览器不支持 HDR 图像，显示为 SDR" |

---

## 9. 分期

**P0 · 能用（MVP）**

- 独立页 + 拖放 + 单文件
- jxl-oxide-wasm 解码 f32（**默认路径，不等待原生能力**）
- WebGL2 tone map（Mobius 固定）
- 元数据面板
- CSP 零上传（`connect-src` 仅 OBS 域）
- **环境自检面板**（§7.2）——演示机版本不确定，先让它自报
- 结果页「在浏览器中查看 HDR」按钮 + `?src=` 跳转

**P1 · 好用**

- 曝光/高光实时调节
- 三种曲线 + 原样对比（空格）
- 多文件队列 + 缩略图条
- 缩放/平移、像素级查看
- **AVIF 输入（原生直显 + 标注"浏览器 tone map，不可调"）**

**P2 · 增强（视演示需要）**

- AVIF 走 WASM 精确解码（需先 PoC 确认能否拿到 10-bit）
- 16-bit PNG 输入
- 直方图、削顶高光警告
- HDR 直显（WebGPU）

> 原计划里的"与服务器 tone map 结果并排对比"已按用户决定**取消**（2026-11-21），不做。

---

## 10. 明确不做

- ❌ 不做任何形式的上传、转存、分享链接
- ❌ 不做图片编辑（裁剪/调色导出）
- ❌ 不做批量格式转换（那会诱导"顺便传一下服务器"）
- ❌ **不做与服务器 tone map 结果的并排对比**（用户明确不需要）
- ❌ 不往主站首页塞入口，避免首屏背 WASM 包

---

## 11. 已定与待定

**已定（2026-11-21 用户拍板）**

| 事项 | 结论 | 对方案的影响 |
|---|---|---|
| 入口位置 | 结果页加「在浏览器中查看 HDR」按钮，新标签页跳转 | 需要 `?src=` 参数 + CSP 放行 OBS 域（§4.4、§5.3） |
| 并排对比 | **不需要** | 从 P2 移除，界面只保留单图视图，工作量减少 |
| 演示机浏览器版本 | **不清楚** | 不做原生优先假设，**WASM 为默认路径**（§3.1 第 4 条）；新增环境自检面板（§7.2） |

**仍待确认**

1. AVIF 是要"能看就行"（原生，P1），还是需要"曲线可控"（WASM 精确解码，须先做 PoC）？
