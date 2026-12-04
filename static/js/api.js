import { ACCESS_KEY } from "./core.js?v=20261206b";
import { requestAccessToken } from "./access.js?v=20261206b";

async function requestJson(url, options = {}) {
  const headers = new Headers(options.headers || {});
  let access = "";
  try {
    access = window.sessionStorage.getItem(ACCESS_KEY) || "";
  } catch {
    access = "";
  }
  if (access) headers.set("X-Access-Token", access);

  return fetch(url, { ...options, headers });
}

/**
 * 把 FastAPI 的 detail 压成一句人话。
 *
 * 422 的 detail 是**数组**（pydantic 校验错误列表），旧实现只认字符串，
 * 于是所有参数问题在界面上都显示成"请求失败（HTTP 422）"——完全看不出是哪个字段。
 */
function describeDetail(detail) {
  if (!detail) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const lines = detail.slice(0, 4).map((item) => {
      if (!item || typeof item !== "object") return String(item);
      const loc = Array.isArray(item.loc)
        ? item.loc.filter((part) => part !== "body" && part !== "query" && part !== "path").join(".")
        : "";
      const msg = item.msg || item.type || "校验失败";
      return loc ? `${loc}：${msg}` : msg;
    });
    return `请求参数不被接受 (${lines.join("；")})`;
  }
  if (typeof detail === "object") return detail.msg || detail.message || JSON.stringify(detail);
  return String(detail);
}

export async function fetchJson(url, options = {}) {
  const { _accessRetry = false, ...fetchOptions } = options;
  const response = await requestJson(url, fetchOptions);
  if (response.status === 401 && !_accessRetry) {
    try {
      window.sessionStorage.removeItem(ACCESS_KEY);
    } catch {
      // Private mode: prompt only for this request.
    }
    const entered = await requestAccessToken("上传与转码需要访问口令，输入后仅保存在本标签页。");
    if (entered) {
      return fetchJson(url, { ...fetchOptions, _accessRetry: true });
    }
  }

  if (!response.ok) {
    let message = `请求失败 (HTTP ${response.status})`;
    try {
      const body = await response.json();
      const described = describeDetail(body && body.detail);
      if (described) message = described;
    } catch {
      // 保留状态码提示
    }
    throw new Error(message);
  }
  return response.json();
}

export async function fetchText(url) {
  const response = await requestJson(url);
  if (!response.ok) throw new Error(`请求失败 (HTTP ${response.status})`);
  return response.text();
}