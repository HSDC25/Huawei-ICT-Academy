/* UI 偏好唯一权威实现：同步加载，必须在首帧绘制前跑完（防 FOUC）。
 *
 * 使用方式：六个页面都在 <head> 内、<meta name="theme-color"> 之后、样式表之前
 * 以【阻塞同步】方式引入（不要加 defer / async / type="module"）：
 *   <script src="/static/theme.js?v=YYYYMMDDx"></script>
 *
 * 管理两类偏好：
 *   1. 配色主题（dataset.theme / meta theme-color / 色板 aria-pressed）
 *   2. 字体档位（dataset.fontsize / 字号按钮 aria-pressed；CSS 侧由 --fs-scale 消费）
 *
 * 职责单一来源：
 *   - localStorage 键名与旧键迁移（yanlink-theme → bukaopu-theme）
 *   - 历史主题名映射（forest/huawei/amber → lime，ocean → teal）
 *   - dataset.theme / meta theme-color / 色板 aria-pressed 的写入
 *   - dataset.fontsize 的写入（五档：normal / large / xlarge / huge / giant）
 *   - 跨标签页 storage 跟随
 * core.js（主页）与 theme-switch.js（法务页）只保留各自入口，不再各写一份映射表。
 */
(function () {
  var KEY = "bukaopu-theme";
  var LEGACY_KEY = "yanlink-theme";
  var THEMES = ["lime", "porcelain", "teal"];
  var LEGACY_NAMES = { forest: "lime", huawei: "lime", amber: "lime", ocean: "teal" };
  var COLORS = { lime: "#0b0d0a", porcelain: "#f4f1ea", teal: "#071417" };

  // 字号档位：倍率由 CSS 的 --fs-scale 定义，这里只负责选中态与持久化。
  // 五档，对齐鸿蒙《支持适老化》的标准/大1/大2/大3 档，并把大3 档 1.45 上调到
  // 1.5（让 12px 正文跨过工信部 1.2.3 的 18px 门槛）；第 5 档 1.75 是鸿蒙建议的
  // 跟随上限（原文"最大应调整至 1.75 倍"），其硬性要求"1.75 倍及以上布局不得
  // 错乱、组件不得叠加、文字不得截断"已实测满足。
  var FS_KEY = "bukaopu-fontsize";
  var FS_LEVELS = ["normal", "large", "xlarge", "huge", "giant"];
  // 兼容可能的旧称/英文别名，统一收敛到五档
  var FS_ALIASES = {
    standard: "normal",
    default: "normal",
    base: "normal",
    big: "large",
    xl: "xlarge",
    xxl: "giant",
    largest: "giant",
    max: "giant",
  };

  function normalize(value) {
    if (value && LEGACY_NAMES[value]) value = LEGACY_NAMES[value];
    return THEMES.indexOf(value) !== -1 ? value : "lime";
  }

  function store(theme) {
    try {
      window.localStorage.setItem(KEY, theme);
    } catch (_) {
      /* 隐私模式/禁用存储：仅保留当页主题 */
    }
  }

  /** 读取已选主题；旧键与旧主题名在这里一次性迁移，其它模块无需再处理。 */
  function read() {
    var saved = null;
    try {
      saved = window.localStorage.getItem(KEY);
      if (!saved) {
        var old = window.localStorage.getItem(LEGACY_KEY);
        if (old) {
          // 一次性迁移：写新键、删旧键，避免老访客的主题偏好丢失
          var migrated = normalize(old);
          store(migrated);
          window.localStorage.removeItem(LEGACY_KEY);
          return migrated;
        }
      }
      var normalized = normalize(saved);
      // 旧主题名（forest/huawei/amber/ocean）此前只做映射、不回写，存储会一直
      // 残留旧值；日后若删掉 LEGACY_NAMES，这些访客会静默降级成默认主题。
      // 这里补齐"一次性迁移"的语义：发生映射即落盘规范化后的值。
      if (saved && normalized !== saved) store(normalized);
      return normalized;
    } catch (_) {
      return normalize(null);
    }
  }

  function apply(theme, persist) {
    var selected = normalize(theme);
    document.documentElement.dataset.theme = selected;
    var meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", COLORS[selected]);
    // 同步脚本在 <head> 执行时色板尚未解析，此处为空集，属预期；
    // 用户点击切换时 DOM 已就绪，会正常刷新选中态。
    document.querySelectorAll("[data-theme-choice]").forEach(function (button) {
      var active = button.dataset.themeChoice === selected;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", String(active));
    });
    if (persist === false) return;
    store(selected);
  }

  function normalizeFs(value) {
    if (value && FS_ALIASES[value]) value = FS_ALIASES[value];
    return FS_LEVELS.indexOf(value) !== -1 ? value : "normal";
  }

  function readFs() {
    try {
      return normalizeFs(window.localStorage.getItem(FS_KEY));
    } catch (_) {
      return "normal";
    }
  }

  function applyFs(level, persist) {
    var selected = normalizeFs(level);
    document.documentElement.dataset.fontsize = selected;
    // 与色板一致：<head> 执行时按钮尚未解析，此处为空集属预期
    document.querySelectorAll("[data-fontsize-choice]").forEach(function (button) {
      var active = button.dataset.fontsizeChoice === selected;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", String(active));
    });
    if (persist === false) return;
    try {
      window.localStorage.setItem(FS_KEY, selected);
    } catch (_) {
      /* 忽略存储异常 */
    }
  }

  window.BukaopuTheme = {
    KEY: KEY,
    LEGACY_KEY: LEGACY_KEY,
    THEMES: THEMES,
    COLORS: COLORS,
    normalize: normalize,
    read: read,
    apply: apply,
    FS_KEY: FS_KEY,
    FS_LEVELS: FS_LEVELS,
    normalizeFs: normalizeFs,
    readFs: readFs,
    applyFs: applyFs,
  };

  // 首帧前应用一次，不重复写存储（read 内部已完成必要迁移）
  apply(read(), false);
  applyFs(readFs(), false);

  // 同源其它标签页切换主题/字号时实时跟随（主页与协议页共用）
  window.addEventListener("storage", function (event) {
    if ((event.key === KEY || event.key === LEGACY_KEY) && event.newValue) {
      apply(event.newValue, false);
    }
    if (event.key === FS_KEY && event.newValue) {
      applyFs(event.newValue, false);
    }
  });
})();
