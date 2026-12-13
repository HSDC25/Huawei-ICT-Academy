// 引导文案里的「视频 / 图片 / 素材」只在这里定义一次，别处不要再各写一份。
//
// 2026-12-13 用户反馈：前端引导把「视频」写死了——三步路径第 2 步是「传视频」，
// 状态文案是「视频已上传至 OBS」，示例几乎全是视频场景；图片用户从头到尾都被
// 引导去传视频。点「隐形水印」这种只支持图片的示例时更是自相矛盾。
//
// 刻意不 import core.js：保持无依赖，node 可以直接加载做行为测试
// （与 session-exchange.js 同一做法）。

export const MEDIA_KINDS = ["none", "video", "image"];

const NOUN = { none: "素材", video: "视频", image: "图片" };

export function mediaNoun(kind) {
  return NOUN[kind] || NOUN.none;
}

/** 三步路径第 2 步：还没选素材时不能替用户预设成视频。 */
export function uploadStepLabel(kind) {
  return `传${mediaNoun(kind)}`;
}

/** 只加水印/截帧、不重编码时的主产物名。图片没有「截帧」这回事。 */
export function keepOutputLabel(kind) {
  if (kind === "video") return "原视频 (仅水印/截帧)";
  if (kind === "image") return "原图片 (仅水印/缩放)";
  return "原素材";
}

/** 示例 chip 是否该显示：没选素材时全显示，两类用户都要找得到自己的示例。 */
export function chipVisible(kind, media) {
  if (kind === "none") return true;
  if (media === "any") return true;
  return media === kind;
}

const IMAGE_EXTENSIONS = new Set(["png", "jpg", "jpeg", "webp", "avif"]);

export function kindOfFile(file) {
  if (!file) return "none";
  const ext = (String(file.name || "").split(".").pop() || "").toLowerCase();
  if (IMAGE_EXTENSIONS.has(ext) || String(file.type || "").startsWith("image/")) return "image";
  return "video";
}

/**
 * 已选素材优先于示例意图：真传了文件就不能再按 chip 预设。
 * uploadedIsImage 传 null 表示服务端元数据还没回来。
 */
export function resolveKind({ file = null, hasImageQueue = false, uploadedIsImage = null, intent = "none" } = {}) {
  if (hasImageQueue) return "image";
  if (file) return kindOfFile(file);
  if (uploadedIsImage === true) return "image";
  if (uploadedIsImage === false) return "video";
  return MEDIA_KINDS.includes(intent) ? intent : "none";
}

/** 把类型应用到 DOM：步骤文案 + 示例显隐。doc 可注入，便于单测。 */
export function applyMediaKind(kind, doc = document) {
  const step = doc.querySelector("#pathStepUpload");
  if (step) step.textContent = uploadStepLabel(kind);

  doc.querySelectorAll("[data-media-group]").forEach((group) => {
    const media = group.dataset.mediaGroup;
    group.classList.toggle("is-hidden", !chipVisible(kind, media));
    // 常用 4 个示例全是视频场景，图片示例全部收在折叠组里：不展开图片用户就什么都看不到。
    // 视频组保持默认折叠，守住 P2-04 的首屏密度。
    if (media === "image" && kind === "image") group.open = true;
  });

  doc.querySelectorAll(".starter[data-media]").forEach((chip) => {
    chip.classList.toggle("is-hidden", !chipVisible(kind, chip.dataset.media));
  });
}
