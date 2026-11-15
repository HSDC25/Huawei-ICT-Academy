import { ACCESS_KEY } from "./core.js?v=20261115a";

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

export async function fetchJson(url, options = {}) {
  const { _accessRetry = false, ...fetchOptions } = options;
  const response = await requestJson(url, fetchOptions);
  if (response.status === 401 && !_accessRetry) {
    try {
      window.sessionStorage.removeItem(ACCESS_KEY);
    } catch {
      // Private mode: prompt only for this request.
    }
    const entered = window.prompt("请输入演示访问口令");
    if (entered && entered.trim()) {
      try {
        window.sessionStorage.setItem(ACCESS_KEY, entered.trim());
      } catch {
        // Keep the token only for the retry below.
      }
      return fetchJson(url, { ...fetchOptions, _accessRetry: true });
    }
  }

  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`;
    try {
      const body = await response.json();
      if (body && typeof body.detail === "string") message = body.detail;
    } catch {
      // 保留状态码提示
    }
    throw new Error(message);
  }
  return response.json();
}

export async function fetchText(url) {
  const response = await requestJson(url);
  if (!response.ok) throw new Error(`请求失败（HTTP ${response.status}）`);
  return response.text();
}