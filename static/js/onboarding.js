/**
 * P2-3 首次使用轻引导。
 *
 * 两件事，都遵循复核报告 F-05 的约束：可关闭、记已见、不封锁 UI、不重复展示。
 *
 *  1. 三步路径提示（#pathHint）：用户**首次聚焦输入框**时才出现，情境触发而非开场推送。
 *     关闭或提交过一次后写入 localStorage，此后不再出现。
 *  2. 结果区空状态（#resultEmpty）：与 #resultSection 互斥——结果区隐藏时它显示，
 *     说明「这里会出现什么 / 为什么有价值 / 下一步做什么」。常驻，不记已见
 *     （它不是引导，是空状态；重置后理应再次出现）。
 *
 * 刻意不做全屏多页引导：工具型单页应用强制引导是负担，且违反「情境触发」原则。
 */

import { dom } from "./core.js?v=20261206b";

const SEEN_KEY = "bukaopu-onboard-seen";

function readSeen() {
  try {
    return window.localStorage.getItem(SEEN_KEY) === "1";
  } catch {
    // 隐私模式/禁用存储：按「未见过」处理，最坏结果是每次都提示一次。
    return false;
  }
}

function writeSeen() {
  try {
    window.localStorage.setItem(SEEN_KEY, "1");
  } catch {
    // 存不了就存不了，本次会话内仍已关闭。
  }
}

/** 结果区与空状态互斥。show 为 true 表示「有结果」。 */
export function syncResultEmpty(show) {
  if (!dom.resultEmpty) return;
  dom.resultEmpty.classList.toggle("is-hidden", show);
}

function hidePathHint() {
  if (!dom.pathHint) return;
  dom.pathHint.classList.add("is-hidden");
}

/**
 * 挂载引导。
 *
 * 三步提示只在「未见过 + 首次聚焦输入框」时出现——不聚焦就不打扰，
 * 用户直接点示例按钮也不会被拦。
 */
export function setupOnboarding() {
  // 空状态初始可见（index.html 里 resultSection 带 is-hidden）。
  syncResultEmpty(false);

  if (!dom.pathHint || !dom.pathClose || !dom.prompt) return;

  let shown = false;
  const reveal = () => {
    if (shown || readSeen()) return;
    shown = true;
    dom.pathHint.classList.remove("is-hidden");
  };

  dom.prompt.addEventListener("focus", reveal, { once: true });
  dom.pathClose.addEventListener("click", () => {
    hidePathHint();
    writeSeen();
  });
}

/** 提交过一次就算「会用」了，此后不再提示。 */
export function markOnboarded() {
  writeSeen();
  hidePathHint();
}
