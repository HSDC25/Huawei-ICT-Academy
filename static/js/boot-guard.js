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
  banner.style.cssText = "position:fixed;top:0;left:0;right:0;background:#c00;color:#fff;padding:12px;font:14px monospace;z-index:99999";
  banner.textContent = `JS 加载失败: ${target.src || "unknown"}`;
  document.body.prepend(banner);
}, true);

window.addEventListener("unhandledrejection", (event) => {
  console.error("Unhandled rejection:", event.reason);
});
