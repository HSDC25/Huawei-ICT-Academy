import { ACCESS_KEY } from "./core.js?v=20261205b";
import { requestAccessToken } from "./access.js?v=20261205b";

/**
 * 默认超时（毫秒）。
 *
 * 2026-12-05 用户反馈"手机端上传到一半卡了、卡出去了"。根因是 `fetch` 全链路
 * 没有任何超时：移动网络下（电梯 / 地铁 / 切后台 / 基站切换）TCP 会进入半开
 * 状态，此时 fetch 既不 resolve 也不 reject，**永久 pending**。
 *
 * 后果比"报错"更糟：上传循环里的重试写在 `catch` 里，而挂起不抛错，
 * catch 永远不执行 —— 用户看到进度条停在某个百分比、界面完全无反应，
 * 且没有"重试"入口可以自救（重试按钮只在 failed 状态出现）。
 */
const DEFAULT_TIMEOUT_MS = 60_000;

/** 分片 PUT 的超时：2MB 分片在弱网下可能要几十秒，给足 90s 再判死。 */
export const CHUNK_TIMEOUT_MS = 90_000;

/** 轻量请求（init / status / complete）的超时。 */
export const QUICK_TIMEOUT_MS = 20_000;

/**
 * 把"调用方 signal"与"超时 signal"合成一个。
 *
 * 不能直接用 `AbortSignal.timeout()`：调用方（performUpload）自己传了
 * AbortController 的 signal 用于"用户取消上传"，两者必须**任一触发即中断**。
 * `AbortSignal.any()` 需要较新的浏览器，这里手写以保证兼容。
 */
function withTimeout(signal, timeoutMs) {
  const controller = new AbortController();
  let timedOut = false;
  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  const onOuterAbort = () => controller.abort();
  if (signal) {
    if (signal.aborted) controller.abort();
    else signal.addEventListener("abort", onOuterAbort, { once: true });
  }

  const cleanup = () => {
    window.clearTimeout(timer);
    if (signal) signal.removeEventListener("abort", onOuterAbort);
  };

  return { signal: controller.signal, cleanup, isTimeout: () => timedOut };
}

/**
 * 超时/网络中断统一转成一句人话。
 *
 * 浏览器原生给的是 "The user aborted a request." / "Failed to fetch"，
 * 直接甩给用户既看不懂也分不清是"我取消了"还是"网断了"。
 */
function describeNetworkError(err, timedOut) {
  if (timedOut) return "网络超时，请检查网络后重试。";
  if (err && err.name === "AbortError") return "上传已取消。";
  if (err instanceof TypeError) return "网络中断，请检查网络后重试。";
  return err;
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

/**
 * 发请求并读 body，**全程**保持超时有效。
 *
 * ⚠️ 不能在 `await fetch()` 之后就 clearTimeout：fetch 在响应头到达时即 resolve，
 * 真正的 body 读取（`response.json()`）发生在之后。提前清掉定时器等于 body
 * 下载阶段完全没有超时保护 —— 弱网下卡在 body 一样会永久挂起。
 *
 * 返回 { status, ok, body }；body 已解析（读不出来时为 null）。
 */
async function request(url, options = {}, parse = (r) => r.json()) {
  const { timeoutMs = DEFAULT_TIMEOUT_MS, ...rest } = options;
  const headers = new Headers(rest.headers || {});
  let access = "";
  try {
    access = window.sessionStorage.getItem(ACCESS_KEY) || "";
  } catch {
    access = "";
  }
  if (access) headers.set("X-Access-Token", access);

  const guard = withTimeout(rest.signal, timeoutMs);
  try {
    const response = await fetch(url, { ...rest, headers, signal: guard.signal });
    let body = null;
    try {
      body = await parse(response);
    } catch {
      // body 读失败（空响应 / 非 JSON）：不致命，交给调用方按状态码处理。
      // 但如果是超时/断网导致的，必须抛 —— 否则会被当成"接口返回了空"。
      if (guard.isTimeout()) throw new Error(describeNetworkError(null, true));
    }
    return { status: response.status, ok: response.ok, body };
  } catch (err) {
    // 网络层失败（超时 / 断网 / 主动取消）：统一成人话
    if (err instanceof Error && /^(网络超时|网络中断|上传已取消)/.test(err.message)) throw err;
    throw new Error(describeNetworkError(err, guard.isTimeout()));
  } finally {
    guard.cleanup();
  }
}

export async function fetchJson(url, options = {}) {
  const { _accessRetry = false, ...fetchOptions } = options;
  const res = await request(url, fetchOptions);

  if (res.status === 401 && !_accessRetry) {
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

  if (!res.ok) {
    const described = describeDetail(res.body && res.body.detail);
    throw new Error(described || `请求失败 (HTTP ${res.status})`);
  }
  return res.body;
}

export async function fetchText(url) {
  const res = await request(url, {}, (r) => r.text());
  if (!res.ok) throw new Error(`请求失败 (HTTP ${res.status})`);
  return res.body;
}
