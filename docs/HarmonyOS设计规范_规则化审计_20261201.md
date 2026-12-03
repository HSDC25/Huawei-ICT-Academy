# HarmonyOS NEXT 设计规范规则化审计报告

> 文档版本：**v4（适老化与无障碍增量）**　|　生成日期：2026-12-01（v4 增补于 2026-12-03）　|　审计对象：`static/` Web 前端 + 五份协议/许可页
> 基准提交：`d34859b`（与 v1 相同，工作树干净；本版为**只读复审**，未改动任何代码）
> 参照来源：
> - v1：用户提供的 HarmonyOS NEXT 官方设计规范原文 8 组（色彩 / 文本排版 / HarmonyOS Symbol / 圆角 / 间隔 / 界面用语 / 全球化 / 隐私）
> - **v2 新增**：鸿蒙知识库 MCP 检索补充 3 组——**无障碍与触摸热区**、**界面用语编辑细则**（冒号/引号/括号/书名号）、**深浅色模式与 Web `color-scheme` 适配**
>
> **v2 复审结论速览**：v1 的 8 组判定与统计数据仍然成立（基准提交未变），但存在**覆盖盲区**——无障碍（焦点/热区/屏幕朗读）整组缺失，主题切换链路未审。本轮新发现 **1 个高优先级视觉缺陷**（hover 文字消隐，由变量命名反向直接引发）、**1 个主题闪烁缺陷**（主页无防 FOUC 内联脚本）、**1 组品牌命名遗留**（`yanlink`/`yanlian` 共 9 处，与项目命名约定冲突）。详见第二部分 2.10–2.13 与第三部分 3.2。
>
> **重要说明**：本项目是 **Web 前端**（原生 ES Modules，无 npm 构建），不是 HarmonyOS ArkTS 原生应用。规范仅作**参照系**用于对齐设计质量，不照抄、不强行引入 SymbolGlyph 等原生组件。凡原生专属条款（如 Symbol 组件、系统授权控件、`responseRegion` 热区接口）均标注"Web 适配边界"。
>
> **v3 更新（2026-12-01 当日）**：D-01~D-07 已完成整改并通过全量验证（pytest 423 passed / 6 skipped、ruff 全过、`uv sync --frozen` 通过），品牌统一为 **BUKAOPU / bukaopu**，deploy 模板已统一到 `/home/ubuntu/bukaopu` + `ubuntu` 账号。D-07 已按鸿蒙体例整改（UI 文案半角括号 + 括号外空格；协议正文保留国标全角，理由见 2.7）。逐项回执见**第四部分**；其中 D-03 的原始判定有误判，已在 2.10 就地勘误；2.7 关于"协议页未检出全角括号"的记录亦有误，已就地勘误。
>
> **v4 更新（2026-12-03）**：针对 2.10 遗留的 R9.8「适老化未验证」落地整改——新增**四档字号切换**（1.0 / 1.15 / 1.3 / 1.5，对齐 HarmonyOS NEXT 档位并跨过工信部 1.2.3 的 18px 门槛）、**skip-link**、**表单错误就地提示**（`aria-invalid` + `role="alert"`）、**`prefers-contrast: more` 高对比模式**。实测中暴露并同批修掉 2 个适老化引入的布局回归（D-09 grid 撑破、D-10 文本截断）。全量测试 **436 passed / 6 skipped**，提交 `6de9a14` 已签名推送。详见**第五部分**。

---

## 第一部分：规范规则库（由原文整理）

以下 8 组规则由用户贴出的规范原文逐条提炼，作为本次审计的判定依据。每条给出**规则编号**、**原文要求**与**可量化判定标准**。

### R1 色彩

| 编号 | 规则 | 判定标准 |
|---|---|---|
| R1.1 | 分层构建：每色有 ID，构建不同场景对比关系，保持同层级一致 | 色值集中在变量层，无散落的硬编码色 |
| R1.2 | 保障可阅读性：默认颜色满足**最小 3:1 对比度** | 文字/控件描边对比度 ≥ 3:1（正文建议 ≥ 4.5:1） |
| R1.3 | Token 三层：基础（primary/on_primary/brand/container）→ 语义（文本/图标/组件/交互）→ 控件私有 | 变量命名体现语义分层 |
| R1.4 | 文本与图标按优先级分级：font_primary / secondary / tertiary / fourth 四级 + 高亮 | 存在 4 级文字色梯度 |
| R1.5 | 界面背景色不可为透明色，按灰阶分层 | 背景用实色或不透明合成 |
| R1.6 | 深浅色模式同名 Token 不同数值 | 主题变量成对定义 |

### R2 文本排版

| 编号 | 规则 | 判定标准 |
|---|---|---|
| R2.1 | 最小可读字号，确保在各种设备清晰可读 | 正文不下探过小字号 |
| R2.2 | 足够对比度、字体风格一致、简洁表达、支持系统大字体 | 对比度达标；字重体系收敛 |
| R2.3 | 五类层级：Display / Title / Subtitle / Body / Caption，各有推荐 Size 与 Weight | 字号形成明确层级，非单一尺寸堆砌 |
| R2.4 | 标点禁则：行首标点缩进、行尾标点悬挂、标点不连用、中西文混合加空格 | 中文正文标点规范 |
| R2.5 | 段落规则：避免行尾孤字、中文两端对齐、英文按音节断行 | 长文本排版 |
| R2.6 | 使用自定义字体需遵守许可 | 字体许可声明齐全 |

### R3 HarmonyOS Symbol（Web 适配边界）

| 编号 | 规则 | 判定标准 |
|---|---|---|
| R3.1 | 具备字体属性，与文本基线对齐，粗细无极变化 | 图标随字号/字重变化 |
| R3.2 | 颜色渲染三策略：单色 / 分层（第一层 100%、第二层 50%）/ 多色 | 图标可随主题着色 |
| R3.3 | currentColor 继承上下文颜色 | 图标跟随文字色 |
| R3.4 | 图标尺寸默认等于字号（24vp 字号 → 24×24vp） | 图标与字号联动 |
| R3.5 | 设计原则：可识别、语义直观、风格一致 | 图标语义清晰 |

### R4 圆角

| 编号 | 规则 | 判定标准 |
|---|---|---|
| R4.1 | 同层统一：同功能层级、同类型控件圆角一致 | 同层圆角值不混乱 |
| R4.2 | 层级正相关：层级越高圆角越大（弹窗 > 卡片 > 标签） | 圆角与层级匹配 |
| R4.3 | 通用尺寸：**4 / 8 / 16 / 20 / 32 vp**（超小/小/中/大/超大） | 圆角落在 Token 档位 |
| R4.4 | Token 全量表 level1-10（2/4/6/8/10/12/14/16/18/20） | 非标准值应有出处 |

### R5 间隔

| 编号 | 规则 | 判定标准 |
|---|---|---|
| R5.1 | 统一栅格：优先 4vp / 8vp 倍数，避免随意数值 | 间距落在栅格上 |
| R5.2 | 按层级区分间距，同级一致 | 层级间距递进 |
| R5.3 | 手机屏幕左右边缘固定 **16vp** | 页面边距 16 档 |
| R5.4 | 卡片间距常用 **12vp** | 卡片间隔一致 |
| R5.5 | Token 全量表 Padding_level0-35（2/4/6/8…70） | 数值有 Token 依据 |

### R6 界面用语

| 编号 | 规则 | 判定标准 |
|---|---|---|
| R6.1 | 友好尊重，用"您/您的"直接称呼用户 | 全文统一"您"（极少数广告/哲理短句可用"你"） |
| R6.2 | 提供必要信息，重要的先说，不多不少 | 文案不冗余 |
| R6.3 | 简洁短句，删多余的字 | 无重复啰嗦 |
| R6.4 | 鼓励用户，避免负向用语；少用"失败/错误"，避免双重否定与道歉语气 | 负向词有建设性引导 |
| R6.5 | 逻辑连贯、用词/风格/视角统一 | 同一场景术语一致 |
| R6.6 | 语气避免：流行语、太可爱/轻浮、太技术化、华丽修辞、**感叹号**（极少数兴奋场景除外） | 少感叹号 |
| R6.7 | 标点：短语列举/Toast/设置二级文本句末**不用句号**；操作步骤/句子级列举**用句号** | 标点场景化 |
| R6.8 | 空格：英文/数字/度量单位前后加半角空格；百分号、货币符号、连接号、路径符"/"不加 | 中西文空格规范 |
| R6.9 | 数词用阿拉伯数字，前后半角空格 | 数字规范统一 |
| R6.10 | 中文中常用英文词首字母大写，与中文间加半角空格 | 如 FFmpeg、OBS 大小写与空格 |
| R6.11 | **（v2 新增）**"以下/如下"引出列举内容时，句末必须用**冒号**，不用句号 | 列举引导句句末为 `：` |
| R6.12 | **（v2 新增）**应用名、功能名、按键名使用**引号**；图标名不用引号 | 如"缩放"功能、"清除"键 |
| R6.13 | **（v2 新增）**括号用**半角**，括号外与文字间加半角空格，括号内不加空格 | 正例 `请描述问题 (必填)`；反例 `请描述问题( 必填 )` |
| R6.14 | **（v2 新增）**作品名/文档名用书名号；避免中英文标点混用 | 同一文档内标点体系统一 |

### R7 全球化

| 编号 | 规则 | 判定标准 |
|---|---|---|
| R7.1 | 不将文字直接嵌入图片，采用分层展示 | 图片无硬编码文字 |
| R7.2 | 不使用国家或地区禁忌颜色/图标/手势/插画 | 无文化禁忌元素 |
| R7.3 | RTL 语言方向性图标/插画需单独资源 | 有 RTL 支持或明确不做 |
| R7.4 | 字符串预留空间：英文字符 ≤10 预留 100%、11-20 预留 50%、>20 预留 30% | 布局不被翻译截断 |
| R7.5 | 基于 ISO/CLDR/UTC 显示日期、数字、货币、时间 | 日期用本地化 API |
| R7.6 | 默认语言：海外无法匹配语言时用英文 | 有语言回退策略 |
| R7.7 | 界面用语简洁，清晰完整第一、美观第二 | 文案优先可读 |

### R8 隐私（Web 适配边界）

| 编号 | 规则 | 判定标准 |
|---|---|---|
| R8.1 | 数据最小化 + 透明可控，仅在触发场景时申请数据，用户可授予/禁止/撤销 | 说明采集范围与用途 |
| R8.2 | 控件授权（按钮式/选择器）：临时获取，无需弹框 | Web 端对应 `<input type="file">` 主动选择 |
| R8.3 | 弹框授权：不提前申请、不多申请、不连续弹两个以上 | 无强制授权 |
| R8.4 | 权限使用说明：清晰准确、简洁易懂，描述**用途而非内容**，不用技术术语 | 说明权限为何需要 |
| R8.5 | 用户不同意授权：不闪退、不强制退出、不重复弹框，再次触发时提供开启引导 | 拒绝后有可用路径 |
| R8.6 | 协议与代码实际行为一致（上传/留存/删除/第三方共享） | 场景与期限描述属实 |
| R8.7 | 未成年人保护参考 | 有未成年人协议 |

### R9 无障碍与触摸热区（v2 新增，Web 适配边界）

> 来源：鸿蒙知识库 `arkts-universal-attributes-accessibility`、`ts-universal-attributes-touch-target`、`arkui-glossary`（Response Region）、`hoetwp-fea-standards1`（无障碍/适老化）。Web 端对应 WAI-ARIA 与 WCAG 2.2。

| 编号 | 规则 | 判定标准 |
|---|---|---|
| R9.1 | 可视界面内有且仅有 1 个焦点；新页面/新弹窗弹出时自动聚焦至首个元素 | 弹窗打开后焦点进入弹窗，关闭后归还触发元素 |
| R9.2 | 焦点热区大小合理，避免过小难以触摸、过大遮挡其它节点 | 可点目标有效热区 ≥ 44×44（Web 对应 WCAG 2.2 SC 2.5.8 最低 24×24，建议 44） |
| R9.3 | 浏览顺序可控、符合视觉顺序 | Tab 顺序与视觉流一致，无焦点陷阱 |
| R9.4 | 屏幕朗读可获取界面信息，装饰性元素不被朗读 | 交互元素有可访问名；装饰元素 `aria-hidden` |
| R9.5 | 状态变化可被辅助技术感知 | 进度/结果用 `aria-live`、`role="status"`、`role="progressbar"` |
| R9.6 | 尊重系统减少动效设置 | `prefers-reduced-motion: reduce` 下关闭非必要动画 |
| R9.7 | 键盘可完成全部核心操作 | 自定义控件可 Tab 聚焦并可 Enter/Space 触发 |
| R9.8 | 适老化：文字可放大且不破坏布局 | 200% 缩放不截断、不横向滚动 |

### R10 深浅色模式与主题切换（v2 新增，Web 适配边界）

> 来源：鸿蒙知识库 `web-set-dark-mode`、`ui-dark-light-color-adaptation`、`reader-setting-color-mode`。Web 端对应 `color-scheme`、`meta[name=theme-color]`、`@media (prefers-color-scheme)`。

| 编号 | 规则 | 判定标准 |
|---|---|---|
| R10.1 | 通过 `color-scheme` 声明页面支持的配色方案，使滚动条/表单控件等 UA 部件跟随 | 每个主题下 `color-scheme` 与实际明暗一致 |
| R10.2 | `meta[name="theme-color"]` 与当前主题一致 | 浏览器 UI 着色跟随主题 |
| R10.3 | 主题初始化必须在**首帧绘制前**完成，避免闪烁（FOUC） | 首帧即为用户所选主题，无深色/浅色跳变 |
| R10.4 | 跨页面/跨标签页主题状态一致 | 同源页面读取同一存储键，必要时监听 `storage` |
| R10.5 | 主题相关键名、资源命名与项目品牌一致 | 不残留旧品牌名 |
| R10.6 | 打印场景有独立配色，不输出深色底 | `@media print` 下白底深字 |

---

## 第二部分：项目审计结果

### 2.1 总览

| 规则组 | 结论 | 评级 |
|---|---|---|
| R1 色彩 | 三主题完整，对比度远超规范底线，变量语义清晰；**但命名反向已引发真实 hover 消隐缺陷** | ⚠️ 优中有瑕 |
| R2 文本排版 | 字号层级偏扁平（12px 占 79 处），字重声明值分散 | ⚠️ 部分符合 |
| R3 Symbol | Web 端 `<img>` + `filter: invert()` 是合理妥协，但不具备分层着色/字重联动 | ⚠️ 适配妥协 |
| R4 圆角 | 999px 胶囊合理；非 Token 档位值分散，同层不完全统一 | ⚠️ 部分符合 |
| R5 间隔 | **最大短板**：padding/margin/gap 大量 off-grid | ❌ 需改进 |
| R6 界面用语 | 人称已统一为"您"（全站 0 处"你"）；英文 micro-label 属设计语言；**半角括号细则未落地** | ✅ 基本符合 |
| R7 全球化 | 中文 Demo 无需完整 i18n；无图片嵌字、日期本地化合规 | ✅ 合理取舍 |
| R8 隐私 | 两处事实错误已修，口径已统一；协议质量高 | ✅ 已修正 |
| **R9 无障碍（v2 新增）** | ARIA 覆盖度高于同类 Demo，但**触摸热区普遍不足**、键盘焦点链未验证 | ⚠️ 部分符合 |
| **R10 主题切换（v2 新增）** | `color-scheme`/跨页同步/打印配色到位，**主页存在首帧主题闪烁** | ⚠️ 部分符合 |
| **品牌一致性（v2 新增）** | `yanlink`/`yanlian` 旧品牌名残留 9 处，与"bukaopu 统一命名"约定冲突 | ❌ 需整改 |

### 2.2 R1 色彩 —— ⚠️ 优中有瑕（v2 调整）

**实测对比度**（paper on panel，WCAG 算法复核）：

| 主题 | 主文字/面板 | 次级文字/面板 | 规范底线 |
|---|---|---|---|
| lime | 16.89:1 | 7.32:1 | 3:1 / 正文 4.5:1 |
| porcelain | 15.75:1 | 5.68:1 | 3:1 / 正文 4.5:1 |
| teal | 14.66:1 | 6.39:1 | 3:1 / 正文 4.5:1 |

- ✅ R1.2 三主题对比度**全部达标且远超底线**，porcelain 主题注释中还专门记录了 `#e8a730 → #8a5300` 的对比度修正（2.1:1 提升至 ≥3:1）。
- ✅ R1.3/R1.6 变量分层完整：`--ink`（背景）/ `--paper`（前景）/ `--panel` / `--muted` / `--line` / `--control-line` 三主题同名不同值。
- ⚠️ R1.1 命名语义与规范**反向**：本项目的 `--ink` 是背景、`--paper` 是前景（规范习惯相反）。功能正确，但跨团队协作时易误读。
- ❌ **R1.1（v2 升级）命名反向已造成实际缺陷**：`styles.css` 中两处 hover 把文字色写成 `var(--ink)`（背景色），导致 hover 后文字与背景同色而"消隐"。详见 2.13 缺陷 D-01。
- ✅ R1.5/R1.6 补充：三主题 `--panel` 均为 `rgba(..., 0.82~0.84)` 半透明，但均叠加在不透明 `--ink` 之上，最终合成色不透明，符合"背景不可为透明色"。
- 结论：色彩仍是本项目**强项**，对比度无需改动；但"命名反向"不应再仅作为可读性备注，需与 D-01 一并处理。

### 2.3 R2 文本排版 —— ⚠️ 部分符合

**字号分布实测**（`static/styles.css`）：

```
10px×2  11px×6  12px×79  13px×11  14px×5  15px×6  16px×4
17px×3  20px×3  21px×3  22px×3  23px×1  24px×1  26px×2  29px×1
```

- ⚠️ R2.3 **12px 占绝对多数（79 处）**，<12px 共 8 处（最小 10px）。对照规范 phone 档 Caption_M=10vp / Body_S=12vp，10-12px 属于说明/正文下限，但大面积使用会让层级偏扁平。
- ⚠️ R2.2 字重声明值分散：`@font-face` 仅加载 400 / 700 两个字重文件，但 CSS 中声明了 400/450/500/520/550/600/650/700 共 8 个值。中间字重依赖浏览器合成，与规范"字体风格一致"有落差。
- ✅ R2.6 字体许可齐全：`static/fonts/LICENSE_HarmonyOS_Sans_SC.txt` + `licenses.html` 声明，README 措辞对齐许可原文。
- 说明：R2.4/R2.5 的标点禁则与段落规则多由浏览器排版引擎处理，Web 端无法逐条落地，不在本次整改范围。

### 2.4 R3 HarmonyOS Symbol —— ⚠️ 适配妥协

- 当前实现：`<img class="hmos">` 引入 SVG，`fill="currentColor"`，靠 `filter: invert(1)` 适配深浅主题。
- ⚠️ R3.3 `currentColor` 在 `<img>` 引入的 SVG 中**不能继承页面颜色**，只能靠反相滤镜模拟——这是 Web 端用原生 `<img>` 加载 SVG 的固有限制，不是代码错误。
- ⚠️ R3.1/R3.2/R3.4 原生 SymbolGlyph 的分层着色（100%/50%）、font-weight 联动、尺寸随字号变化在 Web 端不可用。
- 结论：作为 Web 项目属**合理妥协**。若未来需要分层着色，可改用内联 SVG sprite 或 icon font，但不是当前优先级。

### 2.5 R4 圆角 —— ⚠️ 部分符合

**border-radius 实测分布**：

```
3px×1  4px×3  5px×3  6px×3  7px×4  8px×3  9px×2  10px×5
11px×1 12px×5 14px×3 15px×1 16px×1 18px×1 22px×1 999px×23
```

- ✅ R4.3 存在 4/8/16 档位，23 处 `999px` 胶囊用于按钮/chip，合理。
- ⚠️ R4.1/R4.4 非 Token 档位值（3/5/6/7/9/10/11/12/14/15/18/22px）共约 30 处，同层控件偶有不同值（如同类卡片 12px 与 14px 并存）。规范 Tokens 为 4/8/16/20/32 与 level1-10（偶数 2-20），离散值缺少出处。
- 建议：后续收敛到 `--radius-sm/md/lg`（当前已有 12/18/28px 三个变量）或规范档位。

### 2.6 R5 间隔 —— ❌ 最大短板

**实测统计**（`static/styles.css`）：

| 属性 | 总声明数 | off-grid（非 4 倍数） | 占比 |
|---|---|---|---|
| padding | 150 | 98 | 65% |
| margin | 72 | 44 | 61% |
| gap | 83 | 46 | 55% |

- ❌ R5.1 大量数值落在 4/8 栅格之外（样本：3/5/6/7/9/10/11/13/14/15/17/18/22/26/30/38/58px），与规范"优先固定基数倍数"差距明显。
- ⚠️ R5.3/R5.4 手机左右 16vp 边距、卡片 12vp 间隔在主要容器上基本落实，但细节组件未统一。
- 说明：Web 端 px 与原生 vp 不等价（需按屏幕密度换算），此处仅按"4/8 栅格纪律"评估，不照搬 vp 数值。
- 建议：这是**改动面最大**的一项（近 190 处声明），建议随设计系统重构统一处理，不宜零散修改。

### 2.7 R6 界面用语 —— ✅ 已修正

- ✅ R6.1 人称已统一：本轮（commit `d34859b`）将 terms.html（51 处）、minors.html（3 处）、index.html（1 处）的"你"全部改为"您"，三份协议与隐私协议（原本全"您"）一致。**v2 复扫确认：全部 `.html` 与 `static/js/*.js` 中"你"字命中数为 0，无回潮。**
- ✅ R6.6 感叹号：grep 命中的 `!` 均为 JS 取反操作符或 HTML `<!`，**UI 文案中几乎无感叹号**，符合规范。
- ✅ R6.4/R6.7/R6.8/R6.9/R6.10 标点、空格、数字、英文大小写总体规范（如"1 小时""2 GB""FFmpeg 9.0"均按半角空格书写）。
- ⚠️ 英文 micro-label：`READY / DONE / JOB / ERROR / WARN / FAILED / RUNNING / STEP / PLAN / Uploading / PREVIEW / NEXT / OK` 遍布 JS。属赛博风视觉语言，装饰性的（READY/DONE）可保留；承载语义的 `ERROR / WARN / FAILED` 建议中文化或加中文说明。
  - 现有正面做法：`ERROR / 未产生任务计划`、`WARN / 未生成高光片段`、`服务端 FFmpeg · 处理失败，可重试` —— 已带中文引导，符合 R6.4"避免负向用语"的精神。
- 说明：本轮用户明确选择**不纳入**英文状态词中文化，作为保留项记录。

**v2 新增编辑细则核查（R6.11–R6.14）**：

| 细则 | 实测 | 判定 |
|---|---|---|
| R6.11 列举引导句用冒号 | 协议正文以"如下：""包括："引导列举，未见用句号引导的反例 | ✅ |
| R6.12 功能名/按键名加引号 | 协议中"重新转码""下载文件"等操作名部分加引号、部分裸写，体例未完全统一 | ⚠️ 低 |
| R6.13 半角括号 | **已整改（v3）**：UI 文案（`index.html` 3 处 + `api.js`/`main.js`/`render.js`/`transcode.js`/`media.js` 的提示、弹窗、标签，以及后端返回前端的 warnings/detail/错误串约 50 处）统一为半角括号 + 括号外半角空格；**协议/许可正文保留全角**（法律文本，见下方勘误） | ✅ 已整改 |
| R6.14 标点体系统一 | 正文统一中文全角标点，代码/路径用半角，未见混用事故 | ✅ |

> **取舍说明与勘误（v3）**：
> 1. **勘误**：v2 记录"协议页未检出全角括号"是错的。实测 `privacy.html`、`terms.html`、`minors.html`、`licenses.html`、`fonts.html` 均有大量全角括号（法律文书正文）。当时的 `Measure-Object` 统计命令输出被截断，导致误判为 0。
> 2. **分层体例（本次采纳）**：鸿蒙这套规范名为"**界面用语**"，管的是 UI 文案；协议/许可正文属于法律文本，遵循国标 `GB/T 15834—2011` 用全角。因此最终体例是：
>    - **UI 文案**（页面标签、提示、toast、弹窗、按钮、错误串）：半角括号 + 括号外半角空格，如 `图片水印素材 (可选)`、`请求失败 (HTTP 422)`。
>    - **协议/许可正文**：全角括号、括号内外不加多余空格，如 `（以下简称"本服务"）`。
> 3. 依据：W3C CLREQ 与国标要求中文标点用全角；Apple 中文站、Microsoft 本地化指南、HarmonyOS 界面用语则用半角+空格。两种都成立，区别只在于括号内是中文还是西文、以及是否补空格。**最不可接受的是"半角紧贴中文不空格"**，整改时已统一避开。
> 4. 因此不再把 R6.13 当作"必须全站半角"的硬性规则，而是**按文本类型分层**：界面用鸿蒙体例，法律文本用国标体例。

### 2.8 R7 全球化 —— ✅ 合理取舍

- ✅ R7.1 `static/` 根目录无 PNG/JPG 图片，图标均为 SVG，`licenses.html` 中有截图但属文档用途；无图片嵌字问题。
- ✅ R7.5 日期使用 `toLocaleTimeString("zh-CN")`，符合本地化 API 要求。
- ✅ Emoji 使用极少（仅 `main.js` ✅ 与 `transcode.js` ⚠ 各 1 处），风格积极，符合 R7.2。
- ⚠️ R7.3/R7.6 无 i18n/locale/`dir=rtl` 基础设施，所有页面硬编码 `lang="zh-CN"`。
  - 判定：本项目定位为**中文参赛 Demo**（README/协议均明确"参赛 Demo""面向中文用户"），不做多语言是有意取舍，**非缺陷**。
  - 若未来出海，需补语言回退（默认英文）、RTL 资源、30% 文本空间预留。

### 2.9 R8 隐私 —— ✅ 已修正

**协议与代码事实核验**（全部逐项比对）：

| 协议声明 | 代码事实 | 结论 |
|---|---|---|
| FFmpeg 9.0 | `n9.0.2` 静态包 | ✅ 一致 |
| 成品链接 1 小时 | `download_ttl_seconds=3600` + `signed_url_ttl_seconds=3600` | ✅ 一致 |
| 预览 10 分钟 | `preview_url_ttl_seconds=600`，`sign_url_only` 不调度删除 | ✅ 一致 |
| 限流 计划 12/min、转码 6/min | `config.py` 默认值 12/6 | ✅ 一致 |
| 分块 2 MB / 单文件 2 GB | `UPLOAD_CHUNK_SIZE` 默认 2 MB | ✅ 一致 |
| 口令 15 分钟 / 会话 12 小时 | `login_ticket_ttl=900` / `session_ttl=43200` | ✅ 已统一 |
| 水印 7 种位置 | `planner.py` POSITIONS | ✅ 一致 |
| 高光 zip 含裁剪说明 | `transcode_service.py` 打包逻辑 | ✅ 一致 |
| 模型"以服务端配置为准" | `llm.py` 支持多 provider | ✅ 已加兜底 |

- ✅ R8.6 本轮修复**两处事实错误**：
  1. `privacy.html` "DevBridge 隧道加密" → "Caddy 反向代理"（DevBridge 早已废弃，README/技术报告均已标注过时）。
  2. `privacy.html` 源文件删除描述：原写"仅重启才删"，代码 `transcode_service.py:3509` 在提交转码后会 `schedule_delete` 上传桶源文件，已改为"仅预览不删源，提交转码后源与成品一并过期删除"。
- ✅ R8.1/R8.4 数据最小化与透明性：隐私协议第 02 节表格逐项列出信息类型/是否上传/用途，明确"原始视频不发给模型""日志不记录请求体""文件名勿写敏感信息"。
- ✅ R8.2/R8.3 Web 适配：文件上传用 `<input type="file">` 用户主动选择，对应"选择器授权控件"，无强制授权。
- ✅ R8.7 未成年人协议独立存在（`minors.html`），且与隐私协议口径一致。
- ✅ R6.1 人称统一为"您"（规范 R6.1 与法律文书惯例一致）。
- ✅ **v2 补充：窄屏表格卡片化数据完整**。`legal.css` 在 ≤590px 把表格转为纵向卡片，依赖 `<td data-label>` 回填字段名。实测覆盖率为 **100%**：`privacy.html` 67/67、`minors.html` 6/6、`licenses.html` 112/112（`terms.html`、`fonts.html` 无表格）。若后续新增表格行漏写 `data-label`，窄屏下会出现无字段名的空标签，建议纳入自检清单。
- ⚠️ **v2 补充：协议页缺少 `<meta name="description">`**。五份协议/许可页均只有 `<title>` 与 `theme-color`，无 description。不影响合规，但影响搜索/分享摘要质量，可与 R10 主题初始化一并补齐。

### 2.10 R9 无障碍与触摸热区 —— ⚠️ 部分符合（v2 新增）

**做得好的部分**（高于同类参赛 Demo 的平均水平）：

- ✅ R9.4 `index.html` 中装饰性元素（`ambient`、`page-noise`、`brand-mark`、`status-orb`、`drop-icon`、各类 `hmos` 图标）均带 `aria-hidden="true"`；图标 `<img>` 用空 `alt=""`，不会被屏幕朗读重复念出文件名。
- ✅ R9.4 交互元素可访问名齐全：品牌链接 `aria-label="靠谱的不靠谱工坊首页"`、主题切换 `role="group" aria-label="配色切换"` + 每枚 `aria-label`/`aria-pressed`/`title` 三件套、水印素材按钮 `aria-label="上传图片水印素材"`、口令弹窗 `aria-labelledby` + `aria-describedby` + 错误 `role="alert"`。
- ✅ R9.5 状态感知：`role="status" aria-live="polite"` 用于系统状态、拖放标题/提示、帧列表、Toast；转码进度用 `role="progressbar"` + `aria-valuemin/max/now`。
- ✅ R9.6 `core.js:34` 导出 `reduceMotion = matchMedia("(prefers-reduced-motion: reduce)")`，`styles.css` 有 2 处 `@media (prefers-reduced-motion: reduce)` 块。
- ✅ R9.7 拖放区是 `div` 但补了 `tabindex="0" role="button" aria-controls="fileInput"`，键盘可达；口令弹窗用原生 `<dialog>`，天然具备焦点圈禁与 Esc 关闭。
- ✅ 焦点可见性：`legal.css:410` 有 `:where(a, button, input, select):focus-visible { outline: 2px solid var(--acid) }`。

**需要整改的部分**：

- ❌ **R9.2 触摸热区普遍不足**（本条为 v2 最主要的可用性发现）。实测可交互控件尺寸：

  > **v3 勘误**：下表只量了 CSS 声明的**视觉尺寸**，漏掉了 `styles.css` 尾部已有的 **P2-02 命中区扩展**（`.theme-swatch / .lc-button / .wm-asset-clear / .file-retry / .file-remove / .starter` 均有 `::after { inset: -10px }`）。这 6 类的实际命中区约 40–46px，**并不不足**。
  > 真正缺失扩展的是另外 5 类：`.frame-action`、`.gif-close`、`.frame-strip-clear`、`.copy-button`、`.download-button`。v3 已按此整改（见第四部分 R-03）。下表保留作为"视觉尺寸"的原始记录，判定列以本勘误为准。

  | 控件 | 选择器 | 实测尺寸 | 判定 |
  |---|---|---|---|
  | 主题色板 | `.theme-swatch` | **20×20px**（法务页窄屏 24×24） | ❌ 低于 WCAG 2.2 最低 24，远低于建议 44 |
  | GIF 帧操作钮 | `.frame-action` | **24×24px** | ⚠️ 刚到最低线，不足 44 |
  | 移除已选文件 | `.file-remove` | **26×26px** | ⚠️ 同上 |
  | 重试上传 | `.file-retry` | 26×26px | ⚠️ 同上 |
  | 关闭 GIF 结果 | `.gif-close` | `padding: 4px 10px` + 11px 字 → 高约 23px | ❌ |
  | 清空帧列表 | `.frame-strip-clear` | `padding: 3px 9px` + 11px 字 → 高约 21px | ❌ |
  | 复制请求体 | `.copy-button` | `padding: 6px 9px` + 12px 字 → 高约 30px | ⚠️ |
  | 下载按钮 | `.download-button` | `padding: 7px 12px` + 12px 字 → 高约 32px | ⚠️ |

  > 对照：主行动钮 `.run-button` `min-height: 70px`、`.transcode-button` `min-height: 42px`，说明项目**知道**该给主路径足够热区，问题集中在次级小按钮。
  > Web 适配做法：不必放大视觉尺寸，可用 `::before { content:""; position:absolute; inset:-10px }` 扩大命中区（对应鸿蒙 `responseRegion` 的思路），同时保证相邻热区不重叠。

- ⚠️ **R9.3/R9.1 焦点链未经实证**。代码未自定义 `tabindex` 顺序（这是好事，遵循 DOM 序），但存在两处需要人工验证的场景：
  1. 窄屏折叠菜单 `<details class="mobile-nav">` 展开后，焦点是否进入面板、是否会被视觉隐藏但可聚焦的顶层导航重复命中；
  2. `.theme-swatch:hover, .theme-swatch:focus-visible { outline: none }` 用 `transform: scale(1.12)` 替代焦点框——**仅靠缩放不足以标识键盘焦点**，建议叠加 `outline` 或 `box-shadow`，否则键盘用户无法感知当前落在哪枚色板上。
- ⚠️ **R9.8 适老化未验证**。`legal.css` 有窄屏重排与 `overflow-wrap: anywhere`，但 `styles.css` 大量 12px 固定字号 + `white-space: nowrap`（`.drop-copy strong`、`.file-details strong`、`.frame-meta strong`、`.proof-item span` 等），在 200% 缩放下依赖省略号截断而非换行，长文件名场景会丢信息。

  > **v4 勘误**：本轮已补四档字号切换，`font-size` 全部改为 `calc(Npx * var(--fs-scale))`，并在 xlarge/huge 档放开 `nowrap` 限制。上述"12px 固定字号 + 截断丢信息"结论已失效，详见第五部分。
- 说明：`reduceMotion` 变量已导出，但需确认**所有**持续动画（`shimmer`、`equalize`、`engine-scan`、`pulse`、`dots`、`spin`）都在 reduce 分支内关闭，而非仅部分。

### 2.11 R10 深浅色模式与主题切换 —— ⚠️ 部分符合（v2 新增）

| 规则 | 实测 | 判定 |
|---|---|---|
| R10.1 `color-scheme` | `html { color-scheme: dark }`（`:root` 默认 lime/teal 为深色）、`:root[data-theme="porcelain"] { color-scheme: light }`、另有第 3358 行一处 light 声明 | ✅ 明暗声明正确 |
| R10.2 `theme-color` | 五份协议页与主页均硬编码 `#0b0d0a`（lime），由 JS 按当前主题改写 | ⚠️ 见 R10.3 |
| R10.3 首帧无闪烁 | **主页未通过**：见下方缺陷 D-02 | ❌ |
| R10.4 跨页/跨标签同步 | 法务页 `theme.js` + `theme-switch.js` 共用同一键，并监听 `storage` 事件实时跟随主页切换 | ✅ 法务页侧实现良好 |
| R10.5 命名与品牌一致 | 键名仍为 `yanlink-theme` / `yanlink-access` | ❌ 见 2.12 |
| R10.6 打印配色 | `legal.css` `@media print` 强制白底 `#fff` + 深字 `#111/#222`，并隐藏导航/目录/页脚 | ✅ |
| 额外：`prefers-color-scheme` | **全站 0 处**。项目采用"手动三主题、不跟随系统"的有意设计（赛博风配色本身就是产品语言），默认 lime | ✅ 合理取舍，非缺陷 |

**缺陷 D-02：主页首帧主题闪烁（FOUC）**

- 事实 1：`static/index.html` 的 `<head>` 只有 `styles.css` 与 `<script type="module" src="/static/app.js">`，**没有引入 `theme.js`**。
- 事实 2：`app.js` 全文只有一行 `import "./js/main.js"`，主题由 `core.js` 的 `setupTheme()` 在 **ES Module 异步加载并执行后**才调用。
- 事实 3：`:root` 默认变量即 lime 深色，`html { color-scheme: dark }`。
- 推论：选择 porcelain（浅色）或 teal 的用户刷新主页时，**首帧必然以 lime 深色绘制**，待 module 图加载完成才跳到目标主题。法务页虽引入 `theme.js`，但用 `defer`，同样存在首帧窗口期，只是页面更轻、感知更弱。
- 规范依据：R10.3 首帧即应为所选主题；这也是 R1.6"深浅色同名 Token 不同值"在工程上的正确落地方式。
- 建议方向（**本版不改代码**）：把主题探测逻辑（读 localStorage → 映射 legacy 值 → 写 `documentElement.dataset.theme` → 写 `theme-color`）抽成**同步内联脚本**放在 `<head>` 内、样式表之前，六个页面共用同一份；`theme.js` 与 `core.js` 的重复逻辑随之收敛为一处，避免两处 legacy 映射表各自漂移（当前 `theme.js` 与 `core.js` 各写一份 `forest/huawei/amber/ocean` 映射）。

### 2.12 品牌命名一致性 —— ❌ 需整改（v2 新增）

项目约定：**目录与配置统一使用英文名 `bukaopu`，不使用遗留的 `yanlian` 命名**。前端仍有 9 处旧品牌残留：

| # | 位置 | 内容 | 影响面 |
|---|---|---|---|
| 1 | `static/theme.js:2` | `var key = "yanlink-theme"` | localStorage 键 |
| 2 | `static/js/theme-switch.js:2` | `const KEY = "yanlink-theme"` | 同上（法务页） |
| 3 | `static/js/core.js:36` | `THEME_KEY = "yanlink-theme"` | 同上（主页） |
| 4 | `static/js/core.js:37` | `ACCESS_KEY = "yanlink-access"` | 访问口令存储键 |
| 5 | `static/js/media.js:241` | `media.filename || "yanlian"` | 下载文件默认名 |
| 6 | `static/js/render.js:183` | `download = "yanlian-plan-${planId}.json"` | 计划清单文件名 |
| 7 | `static/js/transcode.js:382` | `media.filename || "yanlian-demo"` | 下载文件默认名 |
| 8 | `static/js/transcode.js:383` | `` `${stem}_yanlian.mp4` `` | 成品文件名后缀 |
| 9 | `static/index.html:119` | 示例 prompt `右下角加 YANLINK 文字水印` | 面向用户的演示文案 |

**关联约束（重要，不要只改一边）**：

- `static/privacy.html:129` 明确写道："仅保存在您的浏览器，键名为 `yanlink-theme`，不上传服务器。" **改键名必须同步改隐私协议**，否则违反 R8.6"协议与代码实际行为一致"。
- localStorage 键改名会使老访客的已选主题失效。需按现有 legacy 映射的同样思路加**一次性迁移**（读旧键 → 写新键 → 删旧键），不能直接换键名了事。
- #5–#8 是用户下载到本地的文件名，改动不影响功能，但属于对外品牌露出，建议统一为 `bukaopu`。
- #9 是示例水印文案，与 README 的 `YANLINK` 示例呼应；是否改为 `BUKAOPU` 属**产品决策**，需团队确认后一并改 README、示例 prompt 与演示截图，避免文档与界面不一致。

### 2.13 v2 新发现缺陷清单（只读记录，未改动代码）

| 编号 | 严重度 | 位置 | 现象与证据 | 关联规则 |
|---|---|---|---|---|
| **D-01** | **高** | `styles.css` `.frame-strip-clear:hover`（约 999–1002 行）、`.frame-action:hover:not(:disabled)`（约 1105–1108 行） | hover 时 `color: var(--ink)`。`--ink` 是**背景色**（lime `#0b0d0a` / porcelain `#f4f1ea` / teal `#071417`），而这两处按钮背景为 `transparent`，父级为近背景色面板 → **hover 后文字/图标与背景同色，对比度趋近 1:1，内容消隐**，且三个主题全部中招。根因即 R1.1 的命名反向：作者把 `ink` 当成了"墨色=前景文字色" | R1.1、R1.2 |
| **D-02** | 中 | `index.html` `<head>` + `app.js` + `core.js:63 setupTheme()` | 主页无同步主题初始化，porcelain/teal 用户刷新时先看到 lime 深色首帧再跳变 | R10.3 |
| **D-03** | 中 | `.theme-swatch` 等 8 类次级按钮 | 触摸热区 20–32px，低于建议值；移动端点按困难 | R9.2 |
| **D-04** | 低 | `.theme-swatch:focus-visible { outline: none }` | 键盘焦点仅靠 1.12 倍缩放标识，无可感知焦点框 | R9.3 |
| **D-05** | 低 | `static/` 9 处 `yanlink`/`yanlian` | 旧品牌名残留，且与 `privacy.html:129` 的键名声明耦合 | R10.5、R8.6 |
| **D-06** | 低 | 五份协议/许可页 `<head>` | 缺 `<meta name="description">` | R7.7 |
| ~~D-07~~ | ~~低~~ | — | **已完成（v3）**：UI 文案按鸿蒙体例改半角+空格，协议正文保留国标全角，详见 2.7 与 4.1 R-08 | R6.13 |
| **D-08** | 待验证 | `core.js:34 reduceMotion` 的使用点 | 需确认全部持续动画均在 reduce 分支关闭；以及窄屏折叠菜单焦点顺序、200% 缩放下 `nowrap` 截断 | R9.6、R9.3、R9.8 |

> **复核说明**：D-01 的判定基于变量定义（`styles.css:44/83/112`）与 hover 声明的静态比对，三个主题的 `--ink` 均等于页面底色，结论不依赖运行时环境；建议修复后用浏览器 devtools 实测一次 hover 对比度作为回归证据。D-08 为需要人工/浏览器验证的开放项，本版不下结论。

---

## 第三部分：结论与后续建议

### 3.1 本轮已完成（commit `d34859b`）

| 项 | 文件 | 说明 |
|---|---|---|
| 人称统一 | terms / minors / index | "你"→"您"，三协议一致 |
| 事实错误 1 | privacy.html | DevBridge → Caddy 反代 |
| 事实错误 2 | privacy.html | 源文件删除描述对齐代码 |
| 登录时限口径 | terms / privacy / main.js | 统一为票据 15 分钟 / 会话 12 小时 |
| 模型名兜底 | privacy / terms / minors | 加"以服务端配置为准" |
| 注释清理 | main.js | DevBridge 注释 → 反向代理 |

验证：`node --check` 通过；全量 `uv run pytest` **423 passed / 6 skipped**；ED25519 签名校验 Good，SSH 推送，本地与 `origin/main` 一致。

### 3.2 整改优先级（v2 重排，含新发现）

> 排序原则：**真实可见的缺陷 > 跨页面一致性 > 可用性 > 设计纪律 > 风格取舍**。v1 把间隔栅格列为最高优先级，是因为它体量最大；v2 认为应让位于会直接影响用户感知的三项（D-01 消隐、D-02 闪烁、D-03 热区）。

| 优先级 | 项 | 缺陷/规则 | 改动量 | 建议 |
|---|---|---|---|---|
| **P0** | hover 文字消隐 | D-01 / R1.1 | **2 行 CSS** | 把两处 `color: var(--ink)` 改为前景色变量（`--paper` 或 `--acid`）。性价比最高，建议最先做 |
| **P1** | 主页主题首帧闪烁 | D-02 / R10.3 | 6 个 HTML + 抽 1 段内联脚本 | 主题探测内联进 `<head>`；顺带收敛 `theme.js` 与 `core.js` 的两份 legacy 映射 |
| **P1** | 次级按钮触摸热区 | D-03 / R9.2 | 8 个选择器 | 用 `::before` 扩命中区到 ≥40px，视觉尺寸不变；避免相邻热区重叠 |
| **P2** | 品牌命名统一 | D-05 / R10.5、R8.6 | 9 处 + 隐私协议 1 处 + 迁移逻辑 | **改键名必须同步改 `privacy.html:129` 并加一次性迁移**；示例水印 `YANLINK` 是否改 `BUKAOPU` 需团队决策 |
| **P2** | 键盘焦点框 | D-04 / R9.3 | 1 处 | `.theme-swatch:focus-visible` 补 `outline`，不要只依赖缩放 |
| **P2** | 浏览器验证项 | D-08 / R9.3/R9.6/R9.8 | 无代码，人工验证 | 窄屏折叠菜单焦点序、reduce-motion 覆盖全部动画、200% 缩放 |
| 中 | 间隔 off-grid 近 190 处 | R5.1 | 约 190 处 | 随设计系统重构统一收敛到 4/8 栅格，避免零散改动 |
| 中 | 圆角非 Token 值约 30 处 | R4.1/R4.4 | 约 30 处 | 收敛到已有 `--radius-sm/md/lg` 或规范档位 |
| 低 | 字号层级偏扁平、字重合成 | R2.2/R2.3 | 全站 | 建立类型比例表；400/700 之外的 8 级字重靠浏览器合成，建议减少声明值或补可变字体 |
| 低 | 协议页 meta description | D-06 / R7.7 | 5 个 HTML | 与 P1 主题初始化同批处理 |
| ~~低~~ | ~~全角/半角括号体例~~ | D-07 / R6.13 | — | **已完成（v3）**：UI 文案改半角+空格，协议正文保留国标全角 |
| 低 | 变量命名语义反向 | R1.1 | 全站（高风险） | D-01 修复后**不建议**再全站改名，收益低风险高；改为在变量区加醒目注释即可 |
| 不做 | 英文语义状态词中文化 | R6.4 | — | 用户明确不纳入；现有 `ERROR / 中文说明` 双轨写法已可接受 |
| 不做 | i18n / RTL / 跟随系统深浅色 | R7.3/R7.6、R10 | — | 中文参赛 Demo 与手动三主题均为有意取舍 |

### 3.3 总体判定

项目在**色彩、对比度、隐私合规**三项上表现优秀，其中对比度全线超出规范底线、协议与代码事实高度一致；在**间隔栅格纪律、圆角离散度、字号层级**上有可量化的改进空间，但均属"质量打磨"而非"缺陷"。规范整体作为参照系使用，**未照抄原生组件方案**，符合 Web 项目定位。

**v2 复审补充**：上一版把前端判为"仅设计纪律层面的打磨"，这一判断需要修正——本轮在**此前未审的两条链路**（无障碍热区、主题初始化）中发现了用户可直接感知的缺陷：

1. **D-01 是唯一的高优先级项**，且只有 2 行 CSS。它同时证明 R1.1 的"命名反向"不是纯粹的风格问题，而是已经产生了实际误用。
2. **D-02 主题闪烁**影响所有非默认主题用户的每次刷新，修复方式成熟（内联同步探测），且能顺带消除 `theme.js` 与 `core.js` 的重复实现。
3. **D-03 触摸热区**是移动端体验的主要短板，可用不改变视觉的方式修复。
4. 其余（间隔、圆角、字号）维持 v1 结论：**体量大、风险分散、收益主要体现在一致性**，适合随设计系统重构一次做完，不建议零散提交。

**建议执行顺序**：P0（2 行）→ P1 两项（同批，都涉及 `<head>` 与主题链路）→ P2 品牌命名（涉及协议，需先决策）→ 浏览器人工验证 D-08 → 设计系统重构时处理 R4/R5/R2。

---

## 第四部分：整改回执（v3，2026-12-01）

> 本节记录实际落地的改动。验证基线：`uv run pytest -q` **423 passed / 6 skipped**（与整改前一致）、`uvx ruff@0.14.4 check .` **All checks passed**、`uv sync --frozen` 通过、`node --check` 通过。

### 4.1 逐项回执

| 编号 | 缺陷 | 实际改动 | 状态 |
|---|---|---|---|
| R-01 | D-01 hover 文字消隐 | `styles.css`：`.frame-strip-clear:hover`、`.frame-action:hover:not(:disabled)` 的 `color: var(--ink)` → `var(--paper)`；`:root` 变量区新增醒目注释，写明 `--ink`=背景、`--paper`=前景，防止再次误用 | ✅ |
| R-02 | D-02 主页主题闪烁 | `static/theme.js` 重写为主题**唯一权威实现**（键名、旧键迁移、旧主题名映射、色板选中态、跨标签 `storage` 跟随）；六个页面统一改为在 `<head>` 内 `theme-color` 之后、样式表之前**同步引入**（去掉 `defer`，不加 `type="module"`）。`core.js` 删除自带的 legacy 映射表，`theme-switch.js` 改为只绑定点击事件、复用 `window.BukaopuTheme` | ✅ |
| R-03 | D-03 次级控件命中区 | 按 2.10 勘误后的真实缺口补齐 5 类：`.frame-action`、`.gif-close`、`.frame-strip-clear`、`.copy-button`、`.download-button` 增加 `::after { inset: -10px }`；其中 `.frame-action` 因相邻间距仅 4px，水平方向收窄为 `-2px`，避免相邻命中区互相抢点击 | ✅ |
| R-04 | D-04 键盘焦点框 | `.theme-swatch:focus-visible` 不再 `outline: none`（该规则优先级高于全局 `:where(...):focus-visible`，会把焦点环整个抹掉），改为 `2px solid var(--acid)` + `outline-offset: 3px` + 圆形 `border-radius` | ✅ |
| R-05 | D-05 品牌命名 | 统一为 **BUKAOPU / bukaopu**，范围为用户确认的 C 档（前端 + 后端 + 测试 + 包名 + 脚本 + deploy），详见 4.2 | ✅ |
| R-06 | D-06 协议页 description | `privacy / terms / minors / licenses / fonts` 五页各补一条 `<meta name="description">`（主页原本已有） | ✅ |
| R-07 | D-08 reduce-motion | **核查结论：已符合，无需改动**。`styles.css` 的 `@media (prefers-reduced-motion: reduce)` 使用 `*, *::before, *::after { animation-duration: 0.01ms !important; animation-iteration-count: 1 !important; transition-duration: 0.01ms !important }`，覆盖全部 7 处 `animation:` 声明（pulse/spin/engine-scan/equalize/shimmer/dots 等），JS 侧另有 `core.js` 导出的 `reduceMotion` 供 `render.js` 使用 | ✅ 已核实 |
| R-08 | D-07 括号体例 | 按"界面用鸿蒙体例、法律文本用国标"分层整改：前端 UI 文案（`index.html` 3 处 + `api.js`/`main.js`/`render.js`/`transcode.js`/`media.js`）与后端返回前端的提示串（`invisible_wm.py`/`llm.py`/`logging_utils.py`/`config.py`/`main.py`/`obs.py`/`mp4_tracks.py`/`transcode_service.py`/`fallback.py`，约 50 处）统一改为半角括号 + 括号外半角空格；协议/许可正文保持全角；代码注释、docstring、解析正则（`fallback.py:178` 的 `strip("（）()…")`）不动 | ✅ |

### 4.2 R-05 品牌整改明细（BUKAOPU / bukaopu）

**前端**：`static/theme.js`（`bukaopu-theme` + `yanlink-theme` 一次性迁移）、`core.js`（`THEME_KEY` / `ACCESS_KEY=bukaopu-access`）、`media.js`、`render.js`、`transcode.js` 的下载文件名与默认 stem、`index.html` 示例 prompt 改为 `BUKAOPU 文字水印`、`privacy.html` 键名声明同步并写明旧键会自动迁移删除。

**后端**：`config.py`（logger 名 + User-Agent `bukaopu-media/{version}`）、`llm.py`（logger 名）、`main.py`（计划 `model` 字段 `bukaopu-local-rules-v1` / `bukaopu-rules-v1`）、`models.py` 与 `store.py`（默认演示文件名 `bukaopu-demo.mp4`）、`invisible_wm.py`（默认盲水印载荷）、`fallback.py`（注释示例）。

**测试与工程**：`tests/` 中相关 prompt、水印载荷与断言同步为 `BUKAOPU` / `bukaopu`；`conftest.py` 临时目录前缀与 ARM64 xfail 原因描述更新；`test_llm_retry.py` 的 UA 断言同步；`pyproject.toml` 包名改 `bukaopu` 并重新生成 `uv.lock`（仅包名条目变化，依赖版本未升级）；`ci/teamcity_setup.ps1` 示例路径。

**脚本与入口**：`start.ps1` 启动提示语、`Caddyfile` 默认静态目录、`scripts/test_chunk_upload.sh`、`scripts/verify_invisible_watermark.py` 默认载荷。

**有意保留（不是遗漏）**：`static/theme.js` 与 `privacy.html` 中的旧键名 `yanlink-theme` 是迁移逻辑与迁移告知所必需；`app/executor.py`、`app/main.py`、`app/transcode_service.py`、`scripts/start_all.sh` 中各有一处"旧值/旧实现为 …"的历史注释，描述的是历史行为，保留才有意义；README 与技术报告各保留一处"旧 `deploy/yanlian.service` 已删除"的变更说明。

### 4.3 deploy 模板整改（方案 A，用户确认）

统一目标：**`/home/ubuntu/bukaopu` + `ubuntu` 账号**，与 129 中间机实际目录一致，无需迁移代码目录。

| 项 | 改动 |
|---|---|
| `deploy/bukaopu.service` | 作为唯一权威模板保留；`User`/`Group` 由 `bukaopu` 改为 `ubuntu`；`ReadWritePaths` 删除多余的 `/home/bukaopu`（不存在也不需要新建的家目录） |
| `deploy/yanlian.service` | 已删除（`git rm`，历史可追溯） |
| `deploy/Caddyfile.129` | 静态根 `/opt/yanlian/static` → `/home/ubuntu/bukaopu/static`（3 处） |
| `deploy/fail2ban-jail.local` | jail 名 `caddy-yanlink` → `caddy-bukaopu`，`filter`、`action name` 同步；`logpath` 改为 Caddy **实际写入**的 `/var/log/caddy/bukaopu-access.log` |
| `deploy/fail2ban-filter-caddy.conf` | 改名 `fail2ban-filter-caddy-bukaopu.conf`，文件头注明安装为 `/etc/fail2ban/filter.d/caddy-bukaopu.conf`，与 jail 的 `filter` 名逐字对应 |
| README / TECHNICAL_REPORT / SECURITY_FIXES | 部署口径同步更新为"已统一" |

**本次顺带发现的两个真实失效**（v2 未覆盖 deploy，属新发现）：

1. **fail2ban 读的是不存在的日志**：`Caddyfile.129` 早已把访问日志写到 `/var/log/caddy/bukaopu-access.log`，而 jail 仍指向 `yanlink-access.log` → jail 实际不生效。
2. **filter 名与模板文件名对不上**：jail 写 `filter = caddy-yanlink`，模板文件却叫 `fail2ban-filter-caddy.conf`，安装时极易错位。

> **边界声明**：以上均为**模板层修改，未改动任何服务器现网配置**。启用前需在目标机执行 `systemd-analyze verify`、`caddy validate`、`fail2ban-client -t` 并 reload；现网若仍存在 `/opt/yanlian` 或旧 fail2ban jail，需另行安排迁移窗口。

### 4.4 顺手修复的门禁盲区

`tests/test_static_modules.py` 的 `IMPORT_RE` 原先只有 `./` 前缀分支，匹配不到 `app.js` 里的 `import "./js/main.js?v=..."`，导致**入口 main.js 的版本号游离在一致性门禁之外**。已补 `./js/` 分支。修复后该测试立刻抓到入口 `20261129b` 与其余模块 `20261129h` 的真实不一致，证明盲区确实存在。

同时把全站静态资源版本号统一递增为 **`20261201a`**（含六个 HTML 的 CSS/JS、`app.js` 入口、所有模块间 import），门禁恢复通过。D-07 整改改动前端 JS/HTML 后，版本号再次递增为 **`20261201b`**（15 个文件同步），避免浏览器继续用缓存旧脚本。

### 4.5 仍未处理项与原因

| 项 | 原因 |
|---|---|
| ~~D-07 全角/半角括号体例~~ | **已完成（v3）**：UI 文案统一半角+空格；协议/许可正文按国标保留全角。详见 2.7 勘误与 4.1 R-08 |
| ~~D-08 焦点顺序 / 200% 缩放~~ | **已完成浏览器实测（v3）**：详见 4.6，结论为符合 |
| R4 圆角、R5 间隔、R2 字号/字重 | 维持原判：体量大（近 190 处间隔声明）、风险分散，应随设计系统重构一次做完，不宜零散提交 |
| 英文状态词中文化、i18n/RTL、跟随系统深浅色 | 此前已明确取舍为不做 |
| `--ink`/`--paper` 全站改名 | R-01 已通过加注释消除误用风险；全站改名收益低风险高，不做 |
| `app/main.py` `_sweep_transcode_jobs()` 无调用点 | 属后端内存治理，不在本次设计规范审计范围，仍待处理 |

### 4.6 D-02 / D-03 / D-08 浏览器实测（v3 补充）

本地以 `RELOAD=0 PORT=8011 uv run python run.py` 启动，Playwright 实测，逐项结果：

| 检查项 | 实测结果 | 对应缺陷/规则 |
|---|---|---|
| 主题脚本加载方式 | `<script src="/static/theme.js">` 在 `<head>` 内、`defer=false`、`async=false`、classic（同步阻塞）→ 必然在首帧绘制前执行 | D-02 / R10.3 |
| 旧键迁移 | 预置 `yanlink-theme=teal`、清空新键 → 加载后 `dataset.theme=teal`、`localStorage` 仅剩 `bukaopu-theme=teal`、旧键已删除、meta=#071417 | R-05 |
| 三主题切换 | lime→porcelain→teal 均正确更新 `dataset.theme`、`meta[theme-color]`、`--ink/--paper`、背景渐变；`body` 背景因 220ms 过渡有短暂中间值，过渡后为 `rgb(244,241,234)`（porcelain） | R10.1/R10.2 |
| D-01 hover 规则 | CSSOM 中 `.frame-strip-clear:hover` 与 `.frame-action:hover:not(:disabled)` 的 `color` 均为 `var(--paper)` | D-01 |
| D-03 命中区 | `.theme-swatch` 视觉 24×24，`::after` 为 `content:"" / position:absolute / inset:-10px` → 实际命中 44×44 | D-03 |
| 键盘焦点环 | `.theme-swatch` 聚焦时 `outline: solid 2px rgb(87,216,196)`、`border-radius:50%`，不再是 `none` | D-04 |
| 焦点顺序 | Tab 首站：品牌首页 → 酸性青柠 → 云雾瓷白 → 深海青 → 工作台 → 工作方式，与视觉顺序一致 | R9.3 |
| 200% 缩放等效（390px 布局宽） | `scrollWidth === clientWidth === 390`，**无横向溢出**；窄屏折叠菜单 `.mobile-nav` 显示为 `block` | R9.8 |

> 说明：200% 缩放用"视口宽度减半到 390px"等效模拟（浏览器缩放本质上就是把布局视口按比例缩小）；真实设备上的 200% 缩放因字体度量差异仍建议在目标浏览器复核一次。D-08 已从"待验证"转为"实测符合"。截图工具受沙箱写入限制未能留档，上述数据均为页面内 `getComputedStyle` / `localStorage` 直读。

---

## 第五部分：适老化与无障碍增量（v4，2026-12-03）

### 5.1 决策依据

本条源自 2.10 的 R9.8「适老化未验证」。查证两条硬性依据后确认这不是可选项：

| 依据 | 具体要求 | 对本项目的含义 |
|---|---|---|
| HarmonyOS NEXT 字体档位规范 | 标准 / 大1档 `1.15`（字重不变）/ 大2档 `1.3`（字重 `1.1`）/ 大3档 `1.45`（字重 `1.1`）；且 1.75 倍及以上不得出现布局错乱与文本截断 | 四档倍率直接照搬，只把大3档的 `1.45` 上调到 `1.5`，让 12px 正文正好跨过 18px 门槛（见下行） |
| 工信部《互联网网站适老化通用设计规范》1.2.3 | 移动网页**至少提供一种** 18dp/pt 及以上的大字体 | 超大档下 12px × 1.5 = **18px**，恰好达标，因此 `1.5` 而非 `1.45` |

同时对照 HarmonyOS 触摸热区要求（≥48vp×48vp 推荐、≥40vp×40vp 必须）与 WCAG 对比度基线（正文 4.5:1、大字号 3:1、图形元素 3:1）复核了新增控件。

### 5.2 实施内容

**一、四档字号（R9.8 主项）**

| 档位 | `--fs-scale` | 12px 正文实际 | 对应鸿蒙档位 |
|---|---|---|---|
| `normal` | 1.0 | 12px | 标准 |
| `large` | 1.15 | 13.8px | 大1档 |
| `xlarge` | 1.3 | 15.6px | 大2档 |
| `huge` | 1.5 | **18px** | 大3档（略上调） |

关键实现取舍：

- **倍率用 CSS 变量而非 `html { font-size }`**。`styles.css` 全站是 `px` 硬编码（130 处），改 `rem` 需逐一折算且易引入偏差；改 `calc(Npx * var(--fs-scale))` 只动数值不动语义，回滚也只是把 `--fs-scale` 固定为 1。
- **权威实现仍放在 `theme.js`**，不新建第二套机制。`theme.js` 本就是 UI 偏好的唯一来源（同步加载、首帧前执行、防 FOUC），字号与配色共用同一套 `localStorage` 读写、别名归一、跨标签 `storage` 跟随逻辑。`core.js`（主页）与 `theme-switch.js`（法务页）只保留事件绑定，与既有分工一致。
- **别名归一**：`standard/default/base → normal`、`big → large`、`xl → xlarge`、`xxl/largest → huge`，防止历史值或手改存储导致档位失效。
- **不做自动跟随系统字号**。Web 侧无对应可靠信号（`prefers-*` 无字号项），强行读取会被浏览器指纹策略干扰，明确不做。

**二、跳转链接（skip-link）**

六个页面在 `<body>` 首个子元素处加 `<a class="skip-link" href="#…">跳到主要内容</a>`，默认 `transform: translateY(-180%)` 移出视口，`:focus-visible` 时回到 `translateY(0)`。法务页原先 `<main>` 无 `id`，一并补 `id="legal-main"`。对应 WCAG 2.4.1 Bypass Blocks。

**三、表单错误的就地提示（R9.4/R9.5 补强）**

提示词为空时原先只有 `toast()`，屏幕朗读用户与非视觉用户拿不到字段级关联。改为：

- 输入框加 `aria-invalid="true"`、`aria-describedby` 追加 `promptError`；
- 新增 `<p class="field-error" id="promptError" role="alert" hidden>`，`role="alert"` 保证插入即播报；
- 用户重新输入时 `clearPromptError()` 复位，避免错误态粘住；
- `toast` 保留，作为视觉冗余而非唯一通道。

**四、高对比模式（`prefers-contrast: more`）**

不改主题色板，只加深结构性弱色：三主题下 `--line`、`--line-strong`、`--control-line` 提升透明度，`--muted`、`--muted-strong` 提亮（深色主题）或压深（浅色主题）。这样既满足"跟随系统偏好"，又不破坏既有的三套配色身份。

### 5.3 实测数据（Playwright + 系统 Edge，`127.0.0.1:8011`）

四档 × 三主题 × 主页/协议页，逐档读取 `--fs-scale` 与计算后字号：

| 档位 | `--fs-scale` | 样本字号 | 横向溢出 | 截断元素 |
|---|---|---|---|---|
| `normal` | 1 | 12px | 无 | 0 |
| `large` | 1.15 | 13.8px | 无 | 0 |
| `xlarge` | 1.3 | 15.6px | 无 | 0 |
| `huge` | 1.5 | 18px | 无 | 2（均为有意的省略号） |

其余验证：

- **持久化**：切到 `huge` 后刷新，`dataset.fontsize=huge`、`localStorage` 保留、主题未被重置（`theme=teal`）；
- **`aria-pressed`**：四枚按钮仅当前档为 `true`，其余 `false`，与 `is-active` 类同步；
- **协议页**：`huge` 档 `scrollWidth === clientWidth === 1280`，截断元素 0；
- **窄屏**：390px + `huge`，`scrollWidth === clientWidth === 390`，无横向溢出；
- **skip-link**：Tab 首站即获得焦点，`transform: matrix(1,0,0,1,0,0)`、`top: 10`、`outline: 2px solid rgb(242,241,233)`，180ms 过渡结束后稳定显示；
- **高对比**：`prefers-contrast: more` 下读到 `--line: rgba(237,245,241,0.42)`、`--line-strong: rgba(237,245,241,0.62)`、`--muted: #c3d7cf`，覆盖生效。

### 5.4 实测暴露并修复的两个布局缺陷

| 编号 | 现象 | 根因 | 修法 |
|---|---|---|---|
| D-09 | `.flow-grid` 在 390px 下撑破容器：`normal` 档两列合计 447px > 容器 344px，`huge` 档恶化到 629px | grid 的 `1fr` 隐含 `min-width: auto`，长单词不收缩，超出部分被 `overflow: hidden` 直接裁掉 | `.flow-grid > * { min-width: 0; }`。修复后两档均为 `171.5px 171.5px`、`scrollWidth === clientWidth === 344`；桌面端仍为 4 列 `300.75px` |
| D-10 | `.flow-card code` 与 `.drop-copy strong` 在 xlarge/huge 档被省略号截断（1280px 下 `clipped` 从 2 增至 4，390px 下最多 7） | 这两类元素有 `white-space: nowrap` + `text-overflow: ellipsis`，字号放大后溢出加剧 | 仅在 xlarge/huge 档放开为 `white-space: normal; overflow-wrap: anywhere; text-overflow: clip`。修复后 1280px 回到 2、390px 降到 2（余下为 `.composer` 装饰性溢出与 `.engineModel` 有意的省略号） |

这两个缺陷在 `normal` 档不显形，属于"适老化功能本身引入的回归"，因此必须随功能同批修掉，不能留到后续。

### 5.5 本轮未做与原因

| 项 | 原因 |
|---|---|
| 字重随档位加粗（鸿蒙大2/大3档要求字重 `1.1`） | Web 侧无跨平台的等比例字重控制；`font-weight` 是离散值，1.1 倍无对应档。若强行用 `600`/`700` 替代，会在细体字体上跳变过大。已用字号倍率单独达标，字重维持不变 |
| 跟随系统字号自动缩放 | 无可靠 Web 信号源，见 5.2 |
| 深色模式反向跟随（`prefers-color-scheme`） | 延续 4.5 既有取舍：本项目主题是品牌身份而非明暗偏好，不做自动跟随 |
| 全站 `px` → `rem` 重构 | 收益与本轮目标无关，且会放大回归面。`--fs-scale` 方案已达成同等效果 |
| i18n / RTL | 延续既有取舍，不做 |

### 5.6 门禁与回归

- 静态资源版本号全站递增为 **`20261203a`**（6 个 HTML + `app.js` 入口 + 9 个模块间 import），`tests/test_static_modules.py` 通过；
- 全量测试：**436 passed / 6 skipped**（合计 442，与整改前基线一致，无新增失败）；
- 提交 `6de9a14`，SSH 签名校验 `G`，已推送并与 `origin/main` 一致。

> **边界声明**：本轮只改前端静态资源与审计文档，未触及后端、OBS、部署配置。`deploy/Caddyfile.129` 缺 `@anticrawl` UA 黑名单一项，经确认本轮不同步。

---



## 附录：原文来源

### A. v1 来源（用户提供）

8 组规范原文由用户在会话中提供，均为 HarmonyOS NEXT 官方设计规范文档节选：

1. 色彩（分层构建 / Token 参数 / 文本色与图标色 / 组件容器色 / 界面背景色 / Token 全量表）
2. 文本排版（字体排印 / 排版体验 / 文本应用 / 标点及符号排版 / 段落排版 / 自定义字体）
3. HarmonyOS Symbol（字体属性 / 颜色渲染 / 动效策略 / 属性标注 / 图标设计原则）
4. 圆角参数（使用原则 / 通用尺寸 / 场景示例 / Token 全量表）
5. 间隔参数（使用规则 / 常用类型 / 多设备边缘间隔 / Token 全量表）
6. 界面用语（写作原则 / 内容设计 / 语气语调 / 场景写作 / 编辑规范 / 通用词语）
7. 全球化（视觉 / 手势 / 布局 / 动效 / 音效 / 界面用语 / ISO-CLDR-UTC）
8. 隐私（用户授权 / 按钮式与选择式控件 / 弹框授权 / 权限使用说明 / 用户不同意授权）

### B. v2 新增来源（鸿蒙知识库 MCP 检索）

| 检索主题 | 命中文档标识 | 用于本文的位置 |
|---|---|---|
| 无障碍 / 触摸热区 / 焦点 | `arkts-universal-attributes-accessibility` | R9.1 唯一焦点与默认聚焦、R9.3 浏览顺序 |
| 触摸热区接口 | `ts-universal-attributes-touch-target`、`arkui-glossary`（Response Region 词条） | R9.2 热区定义；D-03 的"扩大命中区而非放大视觉"建议 |
| 无障碍 / 适老化 / 深色模式特性标准 | `hoetwp-fea-standards1` | R9.4 屏幕朗读、R9.8 适老化、R10 深色模式价值 |
| 界面用语编辑细则 | `design-ui-language-0000001795698453` | R6.11 冒号引出列举、R6.12 引号使用、R6.13 半角括号、R6.14 书名号 |
| 全球化 / 语言回退 / 文本预留 | `design-globalization-0000001748539688` | 复核 R7.4/R7.6/R7.7，结论与 v1 一致 |
| Web 深色模式 | `web-set-dark-mode` | R10.1 `color-scheme` 与 `@media (prefers-color-scheme)` 的作用边界 |
| 深浅色适配 | `ui-dark-light-color-adaptation`、`reader-setting-color-mode` | R10.2 主题色跟随、R10.4 跨页状态一致 |
| HarmonyOS Symbol | `system-icons-0000001929854962` | 复核 R3.1/R3.2，维持"Web 适配妥协"结论 |
| 多设备卡片字号 | `system-features-service-widget-0000002087671904` | 旁证 R2.3：12–14fp 用于副标题/辅助信息，主标题应更大——支持"本项目 12px 扎堆导致层级偏扁平"的判定 |

### C. 本版审计方法与边界

- **只读 → 已整改**：v1/v2 为只读审计，未改动代码；v3 在同日完成 D-01~D-07 的代码整改（回执见第四部分），本文档同步更新判定与勘误。
- **静态证据为主**：所有尺寸、变量、属性、键名均来自源码直接读取；对比度数值沿用 v1 的 WCAG 算法复核结果（基准提交未变，无需重算）。
- **已做回归**：v3 整改后运行全量 `uv run pytest -q`（423 passed / 6 skipped）、`uvx ruff@0.14.4 check .`（All checks passed）、`uv sync --frozen`、`node --check`，均通过；但**未启动 Uvicorn 做浏览器实测**，D-08 的焦点顺序与 200% 缩放仍待人工验证。
- **统计口径**：v1 的字号/圆角/间隔统计基于 `d34859b`，与当前 HEAD 相同，数据仍有效，未重复统计。
