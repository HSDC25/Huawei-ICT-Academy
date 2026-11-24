/**
 * 同源票据下载（/api/files/{token}）的兜底与报错。
 *
 * 为什么不能只靠 <a download>：下载是浏览器自己发起的导航，服务端返回 403/404 时
 * 用户只看到"无法下载 - 出现问题。请重试，或联系你的组织。"——既不知道原因，
 * 也没法自救。这里拦下点击，先探 1 个字节：
 *   - 拿不到 → 把服务端的 detail 原样 toast 出来（链接失效 / 产物过期 / …）
 *   - 拿得到且文件不大 → 直接 fetch 成 blob 再存盘，绕开浏览器对下载链路的额外判断
 *   - 文件很大（视频）→ 交回浏览器原生下载，避免把几百 MB 塞进内存
 */
import { toast } from "./core.js?v=20261124a";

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
 * 全局接管：所有指向 /api/files/ 的 <a download> 都走上面这套。
 * 用事件委托而不是逐个按钮 bind，新加的产物卡片自动生效。
 */
export function installTicketDownloads() {
  document.addEventListener("click", (event) => {
    const link = event.target instanceof Element ? event.target.closest("a[download]") : null;
    if (!link) return;
    const href = link.getAttribute("href") || "";
    if (!href.includes("/api/files/")) return;
    event.preventDefault();
    const filename = link.getAttribute("download") || "";
    void downloadTicket(href, filename);
  });
}
