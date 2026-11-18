/** 法务页配色切换：与主页共用 yanlink-theme，切换后所有协议页底色同步。 */
const KEY = "yanlink-theme";
const THEMES = ["lime", "porcelain", "teal"];
const META_COLORS = { lime: "#0b0d0a", porcelain: "#f4f1ea", teal: "#071417" };

function applyTheme(theme) {
  if (!THEMES.includes(theme)) theme = "lime";
  document.documentElement.dataset.theme = theme;
  try { window.localStorage.setItem(KEY, theme); } catch (_) { /* 隐私模式忽略 */ }
  document.querySelectorAll("[data-theme-choice]").forEach((button) => {
    const active = button.dataset.themeChoice === theme;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", META_COLORS[theme] || META_COLORS.lime);
}

applyTheme(document.documentElement.dataset.theme || "lime");
document.querySelectorAll("[data-theme-choice]").forEach((button) => {
  button.addEventListener("click", () => applyTheme(button.dataset.themeChoice));
});

// 主页在另一个标签页切换主题时，协议页实时跟随
window.addEventListener("storage", (event) => {
  if (event.key === KEY && event.newValue) applyTheme(event.newValue);
});
