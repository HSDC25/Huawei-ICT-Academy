/** 法务页配色切换入口：实现已全部收敛到 theme.js（含键名、迁移、跨标签跟随）。
 *  本文件只负责把色板点击事件接到统一实现上。 */
const Theme = window.BukaopuTheme;

if (Theme) {
  // theme.js 已在首帧前应用过主题，这里只刷新一次色板选中态
  Theme.apply(document.documentElement.dataset.theme || "lime", false);
  document.querySelectorAll("[data-theme-choice]").forEach((button) => {
    button.addEventListener("click", () => Theme.apply(button.dataset.themeChoice));
  });
}
