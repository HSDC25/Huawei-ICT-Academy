/**
 * 下载链接取舍：带 attachment 的 OBS 直链优先，同源票据兜底。
 *
 * 后端给每个产物同时返回两个地址：
 *   - download_url：OBS 预签名直链。sign_download_url 已把
 *     response-content-disposition=attachment 放进签名参数，浏览器收到该响应头就
 *     强制落盘，跨域也能下载，字节只在 OBS 与浏览器之间流动；
 *   - file_url：同源票据 /api/files/{token}。服务端先用 obsutil 把整个对象从 OBS
 *     拉到本地磁盘，再 FileResponse 发出去 —— 两跳、两次完整传输，还占服务器带宽。
 *
 * 2026-12-13 之前前端一律票据优先，直链签了从没被用过，下载因此慢一倍。
 * 现在直链优先；票据只在直链缺失或签名没带 attachment 时兜底。
 */

/** 预签名直链是否带 attachment（带则浏览器强制落盘，不依赖同源）。 */
export function isAttachmentDirectUrl(url) {
  return typeof url === "string" && url.includes("response-content-disposition=");
}

/**
 * 选下载地址。
 *
 * needsNewTab 仅在「跨域且无 attachment」时为真：那时 `<a download>` 会被浏览器
 * 忽略、点击变成当前页跳转并触发 beforeunload，必须开新标签才不丢页面状态。
 *
 * @param {unknown} directUrl OBS 预签名直链
 * @param {unknown} ticketUrl 同源票据地址
 * @returns {{href: string, needsNewTab: boolean}}
 */
export function pickDownloadHref(directUrl, ticketUrl) {
  if (isAttachmentDirectUrl(directUrl)) return { href: directUrl, needsNewTab: false };
  if (ticketUrl) return { href: ticketUrl, needsNewTab: false };
  if (directUrl) return { href: directUrl, needsNewTab: true };
  return { href: "", needsNewTab: false };
}
