/**
 * 链接登录换票结果的判定。
 *
 * 单独成模块、不引任何依赖，是为了能脱离浏览器单测：这里判错的后果是
 * 「口令被拒绝却提示登录成功」，用户随后每个请求都 401 却以为已经登录。
 *
 * - exchanged   2xx：拿到一人一个的 session token
 * - rejected    401/403：口令或票据被明确拒绝，绝不能当成功
 * - throttled   429：登录限流，稍后重试
 * - unsupported 404/405/503：后端没有兑换能力（未配置 DOWNLOAD_SECRET 等）
 * - failed      其它状态：按失败处理
 */
export function classifySessionExchange(status) {
  if (status >= 200 && status < 300) return "exchanged";
  if (status === 401 || status === 403) return "rejected";
  if (status === 429) return "throttled";
  if (status === 404 || status === 405 || status === 503) return "unsupported";
  return "failed";
}

export const SESSION_EXCHANGE_MESSAGES = {
  rejected: "链接里的访问口令无效或已过期，请重新输入。",
  throttled: "登录尝试过于频繁，请稍后再试。",
  unsupported: "当前部署不支持链接登录，请手动输入口令。",
  failed: "登录服务异常，请稍后重试或手动输入口令。",
  empty: "登录链接无效或已过期，请重新输入。",
};

/**
 * 把换票响应收敛成「能不能登录」。
 *
 * 返回 { token, message }：token 非空才允许写会话；token 为空时 message 必须
 * 拿去提示用户重输。只有 exchanged 与「unsupported 且手里有原口令可回退」才放行，
 * 其余一律拒绝——旧实现在这里把 429/400 也当成成功。
 *
 * @param {number} status            /api/session 的 HTTP 状态码
 * @param {object} [options]
 * @param {string} [options.exchangedToken] 2xx 响应体里的 session token
 * @param {string} [options.fallbackToken]  后端不支持兑换时可回退使用的原口令
 */
export function resolveSessionExchange(status, { exchangedToken = "", fallbackToken = "" } = {}) {
  const outcome = classifySessionExchange(status);
  if (outcome === "exchanged") {
    const token = exchangedToken || fallbackToken || "";
    return token
      ? { token, message: "" }
      : { token: "", message: SESSION_EXCHANGE_MESSAGES.empty };
  }
  if (outcome === "unsupported" && fallbackToken) {
    return { token: fallbackToken, message: "" };
  }
  return { token: "", message: SESSION_EXCHANGE_MESSAGES[outcome] || SESSION_EXCHANGE_MESSAGES.failed };
}
