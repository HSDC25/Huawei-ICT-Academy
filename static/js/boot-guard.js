/**
 * 启动期守卫：捕获 ES module 加载失败与未处理的 Promise 拒绝。
 * 原先是 index.html 里的内联 <script>，被 CSP（script-src 'self'）拦截后静默失效，
 * 因此外置为独立文件，既符合 CSP，也便于维护。
 */
window.addEventListener("error", (event) => {
  const target = event.target;
  if (!target || target.tagName !== "SCRIPT") return;
  const banner = document.createElement("div");
  banner.setAttribute("role", "alert");
  // 样式收敛到 styles.css 的 .boot-guard-banner：内联 style 拿不到 --fs-scale，
  // 适老用户在大字号档位下看到的仍是 14px 错误提示（2026-12-04 复核 B-04）。
  banner.className = "boot-guard-banner";
  banner.textContent = `JS 加载失败: ${target.src || "unknown"}`;
  document.body.prepend(banner);
}, true);

window.addEventListener("unhandledrejection", (event) => {
  console.error("Unhandled rejection:", event.reason);
});
