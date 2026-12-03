export const state = {
  composerState: "idle",
  file: null,
  objectUrl: null,
  uploadedMedia: null,
  uploadId: null,
  // 上传门禁：seq 用于丢弃被取消/被取代的旧上传回调，abort 用于真正中断分片请求
  uploadSeq: 0,
  uploadAbort: null,
  watermarkAsset: null,
  // 多图合成 GIF：一次选中 ≥2 张图片时进入。数组顺序就是 GIF 帧顺序，
  // 每一项 { key, file, name, sizeMb, thumbUrl, uploadId, media, status, error }
  imageQueue: [],
  gifBusy: false,
  gifResult: null,
  sample: null,
  busy: false,
  transcoding: false,
  engineState: "idle",
  ffmpeg: null,
  ffmpegPromise: null,
  transcodeStep: null,
  transcodeMedia: null,
  outputUrl: null,
  frames: [],
  frameUrls: [],
  framesZipUrl: null,
  job: null,
  planElapsedMs: 0,
  toastTimer: null,
};

export const $ = (selector) => document.querySelector(selector);
export const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// 主题键名与 legacy 迁移由 theme.js 统一负责（首页在 <head> 同步引入，首帧前完成）。
// 这里只保留 applyTheme 的 persist 语义与色板事件绑定，不再重复维护旧主题名映射表。
export const THEME_KEY = "bukaopu-theme";
export const ACCESS_KEY = "bukaopu-access";
export const THEMES = ["lime", "porcelain", "teal"];
export const THEME_COLORS = {
  lime: "#0b0d0a",
  porcelain: "#f4f1ea",
  teal: "#071417",
};

export function applyTheme(theme, persist = true) {
  const selected = THEMES.includes(theme) ? theme : "lime";
  document.documentElement.dataset.theme = selected;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", THEME_COLORS[selected]);
  document.querySelectorAll("[data-theme-choice]").forEach((button) => {
    const active = button.dataset.themeChoice === selected;
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-pressed", String(active));
  });
  if (!persist) return;
  try {
    window.localStorage.setItem(THEME_KEY, selected);
  } catch {
    // Private mode or storage disabled: keep the in-page theme only.
  }
}

export function setupTheme() {
  // theme.js 已在首帧前完成读取、旧主题名映射与旧键迁移，这里直接读新键即可
  let saved = "lime";
  try {
    saved = window.localStorage.getItem(THEME_KEY) || "lime";
  } catch {
    saved = "lime";
  }
  applyTheme(saved, false);
  document.querySelectorAll("[data-theme-choice]").forEach((button) => {
    button.addEventListener("click", () => applyTheme(button.dataset.themeChoice));
  });
}

// 字号档位：权威实现在 theme.js（含持久化与跨标签跟随），这里只做事件绑定。
// 四档 normal / large / xlarge / huge 由 CSS 的 --fs-scale 消费。
export const FONT_SIZE_KEY = "bukaopu-fontsize";

export function applyFontSize(level, persist = true) {
  if (window.BukaopuTheme && typeof window.BukaopuTheme.applyFs === "function") {
    window.BukaopuTheme.applyFs(level, persist);
    return;
  }
  // 兜底：theme.js 未加载时至少同步 dataset，CSS 仍能生效（不持久化）
  document.documentElement.dataset.fontsize = level || "normal";
}

export function setupFontSize() {
  document.querySelectorAll("[data-fontsize-choice]").forEach((button) => {
    button.addEventListener("click", () => applyFontSize(button.dataset.fontsizeChoice));
  });
}

export const dom = {
  form: $("#promptForm"),
  prompt: $("#promptInput"),
  promptCount: $("#promptCount"),
  runButton: $("#runButton"),
  runLabel: $("#runLabel"),
  systemStatus: $("#systemStatus"),
  statusOrb: document.querySelector(".status-orb"),
  engineName: $("#engineName"),
  engineModel: $("#engineModel"),
  sourcePreview: $("#sourcePreview"),
  sourceVideo: $("#sourceVideo"),
  sourceImage: $("#sourceImage"),
  resultVideoWrap: $("#resultVideoWrap"),
  resultVideo: $("#resultVideo"),
  resultImage: $("#resultImage"),
  sourceKind: $("#sourceKind"),
  sourceName: $("#sourceName"),
  sourceSpec: $("#sourceSpec"),
  sourceHdr: $("#sourceHdr"),
  sourceSize: $("#sourceSize"),
  dropzone: $("#dropzone"),
  dropTitle: $("#dropTitle"),
  dropHint: $("#dropHint"),
  fileInput: $("#fileInput"),
  fileCard: $("#fileCard"),
  fileName: $("#fileName"),
  fileMeta: $("#fileMeta"),
  fileRetry: $("#fileRetry"),
  fileRemove: $("#fileRemove"),
  // 多图合成 GIF：胶片带 + 结果卡（一次选中 ≥2 张图片时出现）
  frameStrip: $("#frameStrip"),
  frameList: $("#frameList"),
  frameStripCount: $("#frameStripCount"),
  frameStripClear: $("#frameStripClear"),
  frameStripNote: $("#frameStripNote"),
  frameBuildButton: $("#frameBuildButton"),
  gifResult: $("#gifResult"),
  gifPreview: $("#gifPreview"),
  gifTitle: $("#gifTitle"),
  gifMeta: $("#gifMeta"),
  gifDownload: $("#gifDownload"),
  gifClose: $("#gifClose"),
  wmFileInput: $("#wmFileInput"),
  wmAssetTrigger: $("#wmAssetTrigger"),
  wmAssetLabel: $("#wmAssetLabel"),
  wmAssetStatus: $("#wmAssetStatus"),
  wmAssetClear: $("#wmAssetClear"),
  workspace: $("#workspace"),
  timeline: $("#timeline"),
  emptyTimeline: $("#emptyTimeline"),
  plannerMode: $("#plannerMode"),
  jobIdentity: $("#jobIdentity"),
  agentStatus: $("#agentStatus"),
  planBrief: $("#planBrief"),
  planTitle: $("#planTitle"),
  planSummary: $("#planSummary"),
  timelineFooter: $("#timelineFooter"),
  confidenceValue: $("#confidenceValue"),
  confidenceBar: $("#confidenceBar"),
  warningBlock: $("#warningBlock"),
  warningCount: $("#warningCount"),
  warningList: $("#warningList"),
  requestBlock: $("#requestBlock"),
  mpcJson: $("#mpcJson"),
  copyRequest: $("#copyRequest"),
  resultSection: $("#resultSection"),
  metricCompression: $("#metricCompression"),
  metricSizes: $("#metricSizes"),
  metricShots: $("#metricShots"),
  metricElapsed: $("#metricElapsed"),
  metricElapsedLabel: $("#metricElapsedLabel"),
  metricCompressionLabel: $("#metricCompressionLabel"),
  metricSizesLabel: $("#metricSizesLabel"),
  metricShotsLabel: $("#metricShotsLabel"),
  downloadOutputText: $("#downloadOutputText"),
  resultJobId: $("#resultJobId"),
  transcodePanel: $("#transcodePanel"),
  transcodeButton: $("#transcodeButton"),
  transcodeMeter: $("#transcodeMeter"),
  transcodeProgress: $("#transcodeProgress"),
  transcodeStatus: $("#transcodeStatus"),
  transcodeNote: $("#transcodeNote"),
  transcodeTitle: $("#transcodeTitle"),
  localEngine: $("#localEngine"),
  localEngineCopy: $("#localEngineCopy"),
  localEngineMeter: $("#localEngineMeter"),
  downloadOutput: $("#downloadOutput"),
  resultOverlay: $("#resultOverlay"),
  resultOverlayLabel: $("#resultOverlayLabel"),
  resultOverlayNote: $("#resultOverlayNote"),
  reportJobSuffix: $("#reportJobSuffix"),
  reportTitle: $("#reportTitle"),
  reportSummary: $("#reportSummary"),
  outputName: $("#outputName"),
  targetSize: $("#targetSize"),
  reportEngine: $("#reportEngine"),
  requestCount: $("#requestCount"),
  shotGrid: $("#shotGrid"),
  shotKind: $("#shotKind"),
  shotNote: $("#shotNote"),
  downloadFrames: $("#downloadFrames"),
  disclaimer: $("#disclaimer"),
  simulationChip: $("#simulationChip"),
  downloadPlan: $("#downloadPlan"),
  toast: $("#toast"),
};

export function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

/**
 * 等平滑滚动结束。
 *
 * 平滑滚动由主线程驱动，滚动期间任何长任务（fetch 回调、DOM 重建、逐帧 seek）
 * 都会把动画卡成一段一段。调用方应在发起 scrollIntoView 后 await 本函数，
 * 再做重活；`scrollend` 不支持的浏览器用超时兜底。
 */
export function scrollSettled(timeout = 800) {
  if (reduceMotion) return Promise.resolve();
  return new Promise((resolve) => {
    let done = false;
    const finish = () => {
      if (done) return;
      done = true;
      window.removeEventListener("scrollend", finish);
      window.clearTimeout(timer);
      resolve();
    };
    const timer = window.setTimeout(finish, timeout);
    if ("onscrollend" in window) {
      window.addEventListener("scrollend", finish, { once: true });
    }
  });
}

export function wait(ms) {
  return new Promise((resolve) => window.setTimeout(resolve, reduceMotion ? 0 : ms));
}

export function toast(message) {
  window.clearTimeout(state.toastTimer);
  dom.toast.textContent = message;
  dom.toast.classList.add("is-visible");
  state.toastTimer = window.setTimeout(() => dom.toast.classList.remove("is-visible"), 4200);
}

export function formatSize(value) {
  const number = Number(value || 0);
  return number >= 100 ? number.toFixed(0) : number >= 10 ? number.toFixed(1) : number.toFixed(2);
}

export function formatDuration(seconds) {
  if (!seconds && seconds !== 0) return "—";
  const total = Math.max(0, Number(seconds));
  return total < 10 ? `${total.toFixed(1)}s` : `${total.toFixed(0)}s`;
}

export function formatClock(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  const total = Math.floor(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (hours) {
    return `${hours}:${String(minutes).padStart(2, "0")}:${String(rest).padStart(2, "0")}`;
  }
  return `${minutes}:${String(rest).padStart(2, "0")}`;
}

export function lineIcon(pathData) {
  const namespace = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(namespace, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("fill", "none");
  svg.setAttribute("stroke", "currentColor");
  svg.setAttribute("stroke-width", "1.6");
  svg.setAttribute("stroke-linecap", "round");
  svg.setAttribute("stroke-linejoin", "round");
  svg.setAttribute("aria-hidden", "true");
  const path = document.createElementNS(namespace, "path");
  path.setAttribute("d", pathData);
  svg.append(path);
  return svg;
}