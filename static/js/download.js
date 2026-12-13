/**
 * 同源票据下载（/api/files/{token}）与 OBS 直链下载的兜底与报错。
 *
 * 2026-12-05 OBS 直链改造：产物签名 URL 现在带 response-content-disposition=attachment，
 * 浏览器收到该响应头会强制落盘——跨域也能下载，不再需要同源回源或 blob 中转。
 * 这类链接直接放行给浏览器原生处理（不 probe、不 blob、不占内存）。
 *
 * 历史：旧实现用 probe + fetchAsBlob 两步走，每次下载消耗 2 个限流配额，
 * 且 blob 方式在某些浏览器/隧道环境下静默失败（不弹下载框）。
 * 不带 attachment 的旧跨域签名 URL 仍保留 probe + blob 兜底。
 */
import { toast } from "./core.js?v=20261213a";
import { isAttachmentDirectUrl } from "./download-href.js?v=20261213a";

// 超过这个体积就不再整块读进内存，交回浏览器
const BLOB_LIMIT_BYTES = 48 * 1024 * 1024;

/** 从响应里挖出人话版错误，拿不到就退回状态码。 */
async function describeFailure(response) {
  try {
    const data = await response.json();
    const detail = data && data.detail;
    if (typeof detail === "string" && detail.trim()) return detail;
  } catch {
    // 非 JSON（网关错误页等）走下面的状态码兜底
  }
  if (response.status === 403) return "下载链接已失效，请重新生成计划后再试。";
  if (response.status === 404) return "产物不存在或已过期，请重新生成。";
  if (response.status === 429) return "请求过于频繁，请稍后重试。";
  return `服务端返回 HTTP ${response.status}`;
}

/** 探 1 字节，顺便拿到真实体积（Content-Range 的总长）。 */
async function probe(url) {
  let response;
  try {
    response = await fetch(url, {
      method: "GET",
      headers: { Range: "bytes=0-0" },
      cache: "no-store",
    });
  } catch {
    return { ok: false, message: "网络中断，没能连上服务端。" };
  }
  if (!response.ok) {
    return { ok: false, message: await describeFailure(response) };
  }
  const range = response.headers.get("content-range") || "";
  const total = Number(range.split("/")[1] || response.headers.get("content-length") || 0);
  try {
    response.body?.cancel();
  } catch {
    // 探针的那 1 个字节读不读都无所谓
  }
  return { ok: true, total };
}

/** 触发一次真正的"存盘"，filename 交给 download 属性。 */
function saveLink(url, filename) {
  const link = document.createElement("a");
  link.href = url;
  link.download = filename || "download";
  link.rel = "noopener";
  link.style.display = "none";
  document.body.append(link);
  link.click();
  link.remove();
}

async function fetchAsBlob(url, filename) {
  let response;
  try {
    response = await fetch(url, { cache: "no-store" });
  } catch {
    toast("下载失败：网络中断。");
    return;
  }
  if (!response.ok) {
    toast(`下载失败：${await describeFailure(response)}`);
    return;
  }
  const blob = await response.blob();
  const objectUrl = URL.createObjectURL(blob);
  saveLink(objectUrl, filename);
  // 立刻 revoke 会让部分浏览器来不及取数据，给一拍再回收
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 20000);
}

/** 下载一个票据链接；失败时把原因说出来。 */
export async function downloadTicket(url, filename) {
  const head = await probe(url);
  if (!head.ok) {
    toast(`下载失败：${head.message}`);
    return;
  }
  if (head.total && head.total > BLOB_LIMIT_BYTES) {
    saveLink(url, filename); // 大文件：交给浏览器，别再复制一份到内存
    return;
  }
  await fetchAsBlob(url, filename);
}

/**
 * 全局接管：只拦截跨域链接（OBS 签名 URL）。
 * 同源 /api/files/ 链接直接让浏览器原生处理：
 *   - 服务端已设 Content-Disposition: attachment → 浏览器弹下载框
 *   - <a download> 属性同源时生效 → 文件名正确
 *   - 不消耗额外限流配额（不再 probe）
 *   - 不经过 blob 中转 → 不会静默失败
 */
export function installTicketDownloads() {
  document.addEventListener("click", (event) => {
    const link = event.target instanceof Element ? event.target.closest("a[download]") : null;
    if (!link) return;
    const href = link.getAttribute("href") || "";
    // 同源 /api/files/ 链接：不拦截，让浏览器原生下载
    if (href.startsWith("/api/files/") || href.includes("/api/files/")) return;
    // OBS 直链（带 response-content-disposition）：服务端已要求 attachment，
    // 浏览器原生下载即可落盘，不 probe、不 blob、不占内存
    if (isAttachmentDirectUrl(href)) return;
    // 不带 attachment 的旧跨域 OBS 签名 URL：走 probe + blob 逻辑
    if (!href.startsWith("http")) return;
    event.preventDefault();
    const filename = link.getAttribute("download") || "";
    void downloadTicket(href, filename);
  });
}
