/**
 * 访问口令对话框：用原生 <dialog> 替代 window.prompt。
 *
 * 为什么改：window.prompt 会阻塞脚本、无法被读屏软件朗读、移动端弹窗样式不可控，
 * 而且页面一加载就强制弹窗对「只想看看」的用户很不友好（WCAG 2.4.3 / 3.3.1 / 3.3.2）。
 * 现在改成：按需触发（接口 401 或用户点「访问口令」），带 label、错误提示与焦点管理。
 */
import { ACCESS_KEY } from "./core.js?v=20261210a";
import {
  SESSION_EXCHANGE_MESSAGES,
  classifySessionExchange,
} from "./session-exchange.js?v=20261210a";

let dialogEl = null;
let inputEl = null;
let errorEl = null;
let pendingResolve = null;

export function hasAccessToken() {
  try {
    return Boolean(window.sessionStorage.getItem(ACCESS_KEY));
  } catch {
    return false;
  }
}


/**
 * 用集体口令换独立 session token。
 * 返回 null 表示后端没有兑换能力（未配置 DOWNLOAD_SECRET 等），调用方回退口令直连；
 * 口令错误、限流或服务不可用则抛错，由调用方提示并允许重试。
 */
async function exchangeForSession(secret) {
  let response;
  try {
    response = await fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ access_token: secret }),
    });
  } catch {
    return null; // 网络都不可达时不要堵住本地开发
  }
  // 状态码语义只有一处定义：限流不能报成"口令不正确"，否则用户会反复重试。
  const outcome = classifySessionExchange(response.status);
  if (outcome === "unsupported") return null;
  if (outcome !== "exchanged") {
    throw new Error(SESSION_EXCHANGE_MESSAGES[outcome] || SESSION_EXCHANGE_MESSAGES.failed);
  }
  const data = await response.json();
  return data.token || null;
}

function ensureDialog() {
  if (dialogEl && document.body.contains(dialogEl)) return dialogEl;
  dialogEl = document.getElementById("accessDialog");
  if (!dialogEl) return null;
  inputEl = dialogEl.querySelector("#accessInput");
  errorEl = dialogEl.querySelector("#accessError");
  dialogEl.addEventListener("close", async () => {
    const value = dialogEl.returnValue === "ok" ? (inputEl?.value || "").trim() : "";
    let token = value;
    if (value) {
      // P1-a：集体口令不再直接当访问身份，先换成每人独立的 session token。
      // 后端不支持兑换（本地无鉴权 / 旧部署）时回退到口令直连。
      try {
        const exchanged = await exchangeForSession(value);
        if (exchanged) token = exchanged;
      } catch (err) {
        token = "";
        if (errorEl) {
          errorEl.textContent = err instanceof Error ? err.message : "口令校验失败";
          errorEl.hidden = false;
        }
        if (typeof dialogEl.showModal === "function") dialogEl.showModal();
      }
    }
    if (token) {
      try {
        window.sessionStorage.setItem(ACCESS_KEY, token);
      } catch {
        // 隐私模式：只用于本次请求
      }
    }
    if (pendingResolve) {
      const resolve = pendingResolve;
      pendingResolve = null;
      resolve(token);
    }
  });
  return dialogEl;
}

/**
 * 请求访问口令。返回 Promise<string>：用户确认则返回口令，取消返回空串。
 * 支持键盘：Enter 提交、Escape 关闭（原生 dialog 行为）。
 */
export function requestAccessToken(reason = "") {
  const dialog = ensureDialog();
  if (!dialog || typeof dialog.showModal !== "function") {
    // 兜底：极老浏览器仍可用 prompt，但不再是默认路径
    const entered = window.prompt(reason || "请输入演示访问口令");
    return Promise.resolve(entered ? entered.trim() : "");
  }
  if (dialog.open) dialog.close("cancel");
  dialog.returnValue = "";
  if (inputEl) inputEl.value = "";
  if (errorEl) errorEl.hidden = true;
  const desc = dialog.querySelector("#accessDialogDesc");
  if (desc && reason) desc.textContent = reason;
  dialog.showModal();
  if (inputEl) {
    inputEl.focus();
    inputEl.select();
  }
  return new Promise((resolve) => {
    pendingResolve = resolve;
  });
}

/** 页面上「访问口令」入口：用户主动触发，不阻塞首屏。 */
export function bindAccessTrigger(selector = "#accessLink") {
  const trigger = document.querySelector(selector);
  if (!trigger) return;
  trigger.addEventListener("click", (event) => {
    event.preventDefault();
    requestAccessToken("上传与转码需要访问口令，口令只保存在本标签页。");
  });
}