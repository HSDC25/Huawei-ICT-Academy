/* 主题唯一权威实现：同步加载，必须在首帧绘制前跑完（防 FOUC）。
 *
 * 使用方式：六个页面都在 <head> 内、<meta name="theme-color"> 之后、样式表之前
 * 以【阻塞同步】方式引入（不要加 defer / async / type="module"）：
 *   <script src="/static/theme.js?v=YYYYMMDDx"></script>
 *
 * 职责单一来源：
 *   - localStorage 键名与旧键迁移（yanlink-theme → bukaopu-theme）
 *   - 历史主题名映射（forest/huawei/amber → lime，ocean → teal）
 *   - dataset.theme / meta theme-color / 色板 aria-pressed 的写入
 *   - 跨标签页 storage 跟随
 * core.js（主页）与 theme-switch.js（法务页）只保留各自入口，不再各写一份映射表。
 */
(function () {
  var KEY = "bukaopu-theme";
  var LEGACY_KEY = "yanlink-theme";
  var THEMES = ["lime", "porcelain", "teal"];
  var LEGACY_NAMES = { forest: "lime", huawei: "lime", amber: "lime", ocean: "teal" };
  var COLORS = { lime: "#0b0d0a", porcelain: "#f4f1ea", teal: "#071417" };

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
          saved = old;
          // 一次性迁移：写新键、删旧键，避免老访客的主题偏好丢失
          store(normalize(old));
          window.localStorage.removeItem(LEGACY_KEY);
        }
      }
    } catch (_) {
      saved = null;
    }
    return normalize(saved);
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

  window.BukaopuTheme = {
    KEY: KEY,
    LEGACY_KEY: LEGACY_KEY,
    THEMES: THEMES,
    COLORS: COLORS,
    normalize: normalize,
    read: read,
    apply: apply,
  };

  // 首帧前应用一次，不重复写存储（read 内部已完成必要迁移）
  apply(read(), false);

  // 同源其它标签页切换主题时实时跟随（主页与协议页共用）
  window.addEventListener("storage", function (event) {
    if ((event.key === KEY || event.key === LEGACY_KEY) && event.newValue) {
      apply(event.newValue, false);
    }
  });
})();
