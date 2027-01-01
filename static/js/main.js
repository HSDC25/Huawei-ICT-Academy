import {
  ACCESS_KEY,
  dom,
  formatDuration,
  formatSize,
  reduceMotion,
  scrollSettled,
  setupFontSize,
  setupTheme,
  state,
  toast,
} from "./core.js?v=20270101b";
import { bindAccessTrigger, requestAccessToken } from "./access.js?v=20270101b";
import {
  SESSION_EXCHANGE_MESSAGES,
  resolveSessionExchange,
} from "./session-exchange.js?v=20270101b";
import { CHUNK_TIMEOUT_MS, QUICK_TIMEOUT_MS, fetchJson } from "./api.js?v=20270101b";
import { applyMedia, waitForMetadata } from "./media.js?v=20270101b";
import { setupVideoPlayers } from "./player.js?v=20270101b";
import { resetTranscode, runTranscode, scheduleEnginePreload } from "./transcode.js?v=20270101b";
import { renderRun, setAgentStatus, showError, showThinking } from "./render.js?v=20270101b";
import { installTicketDownloads } from "./download.js?v=20270101b";
import { pickDownloadHref } from "./download-href.js?v=20270101b";
import { markOnboarded, setupOnboarding } from "./onboarding.js?v=20270101b";
import { setupCapabilityMatrix } from "./capabilities.js?v=20270101b";
import { applyMediaKind, resolveKind } from "./media-kind.js?v=20270101b";

function setButtonLoading(loading) {
  state.busy = loading;
  dom.runButton.disabled = loading;
  dom.runButton.classList.toggle("is-loading", loading);
  dom.runLabel.textContent = loading ? "Agent 正在编排…" : state.job ? "重新生成计划" : "生成执行计划";
}

// 表单错误：toast 一闪而过且屏幕朗读不一定捕获，这里同步到 aria-invalid + role="alert" 的文本节点，
// 让读屏用户也能获知具体原因；用户开始输入即清除。
function showPromptError(message) {
  dom.prompt.setAttribute("aria-invalid", "true");
  const box = document.getElementById("promptError");
  if (box) {
    box.textContent = message;
    box.hidden = false;
  }
}

function clearPromptError() {
  dom.prompt.removeAttribute("aria-invalid");
  const box = document.getElementById("promptError");
  if (box) {
    box.hidden = true;
    box.textContent = "";
  }
}

/** 获取当前 access token，没有则弹窗让用户输入 */
function getAccessToken() {
  let access = "";
  try {
    access = window.sessionStorage.getItem(ACCESS_KEY) || "";
  } catch {}
  return access;
}

/** 直传一片到 OBS，返回 ETag（多段合并必需）。带超时与取消，不经过应用服务器。 */
async function putToObs(url, blob, timeoutMs, signal) {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  const onAbort = () => controller.abort();
  if (signal) signal.addEventListener("abort", onAbort, { once: true });
  try {
    const res = await fetch(url, {
      method: "PUT",
      headers: { "Content-Type": "application/octet-stream" },
      body: blob,
      signal: controller.signal,
    });
    if (!res.ok) throw new Error(`云端返回 HTTP ${res.status}`);
    // ETag 必须在 OBS 桶 CORS 的 ExposeHeader 里，否则这里读到 null
    return res.headers.get("ETag") || "";
  } finally {
    window.clearTimeout(timer);
    if (signal) signal.removeEventListener("abort", onAbort);
  }
}

/** 分片上传：绕过反向代理单请求约 30s 的上限，OBS 入库在服务端后台完成 */
async function uploadFileChunked(file, onProgress = null, signal = null) {
  const opts = (base, timeoutMs) => (signal ? { ...base, signal, timeoutMs } : { ...base, timeoutMs });
  const init = await fetchJson("/api/uploads/init", opts({
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      filename: file.name,
      size_bytes: file.size,
      content_type: file.type || "video/mp4",
    }),
  }, QUICK_TIMEOUT_MS));
  const uploadId = init.upload_id;
  const chunkSize = init.chunk_size || 4 * 1024 * 1024;
  const total = file.size;
  // OBS 直传模式：init 已签发各段预签名 URL，字节直接 PUT 到 OBS，不经过本服务
  const directParts = init.mode === "obs_direct" ? (init.parts || []) : null;
  const uploadedParts = [];
  for (let offset = 0, index = 0; offset < total; offset += chunkSize, index += 1) {
    const blob = file.slice(offset, Math.min(offset + chunkSize, total));
    let attempt = 0;
    let ok = false;
    let lastErr = null;
    while (attempt < 3 && !ok) {
      if (signal?.aborted) throw new DOMException("上传已取消", "AbortError");
      try {
        if (directParts) {
          // 直传：PUT 到 OBS 预签名地址，收 ETag 供 complete 合并
          const part = directParts[index];
          if (!part) throw new Error(`缺少第 ${index + 1} 段的直传地址`);
          const etag = await putToObs(part.url, blob, CHUNK_TIMEOUT_MS, signal);
          uploadedParts.push({ partNumber: part.partNumber, etag });
        } else {
          // 每个分片都带超时：挂起的请求不会自己失败，不加超时重试循环永远进不去。
          await fetchJson(`/api/uploads/${uploadId}/chunks/${index}`, opts({
            method: "PUT",
            headers: { "Content-Type": "application/octet-stream" },
            body: blob,
          }, CHUNK_TIMEOUT_MS));
        }
        ok = true;
      } catch (err) {
        if (signal?.aborted) throw new DOMException("上传已取消", "AbortError");
        lastErr = err;
        attempt += 1;
        if (attempt < 3) {
          await new Promise((r) => window.setTimeout(r, 800 * attempt));
        }
      }
    }
    if (!ok) throw lastErr || new Error(`分片 ${index} 上传失败`);
    const percent = Math.min(99, Math.round(((offset + chunkSize) / total) * 100));
    const _progress = `${formatSize(total / 1024 / 1024)} MB · 上传中 ${Math.min(percent, 100)}%`;
    if (onProgress) onProgress(_progress); else dom.fileMeta.textContent = _progress;
  }
  // complete：直传带分段 ETag 清单 + 前端探测的元数据（服务端合并并 HEAD 核验）；
  // 元数据仅供展示与预估，转码时服务端会重新 ffprobe 覆盖。
  // 旧路径保持空 body。
  const completePayload = directParts ? {
    parts: uploadedParts,
    media: {
      duration_seconds: state.uploadedMedia?.duration_seconds ?? null,
      width: state.uploadedMedia?.width ?? null,
      height: state.uploadedMedia?.height ?? null,
    },
  } : null;
  await fetchJson(`/api/uploads/${uploadId}/complete`, opts(completePayload ? {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(completePayload),
  } : { method: "POST" }, QUICK_TIMEOUT_MS));
  const _clouding = `${formatSize(total / 1024 / 1024)} MB · 云端入库中…`;
  if (onProgress) onProgress(_clouding); else dom.fileMeta.textContent = _clouding;
  const deadline = Date.now() + 15 * 60 * 1000;
  while (Date.now() < deadline) {
    await new Promise((resolve) => window.setTimeout(resolve, 2000));
    if (signal?.aborted) throw new DOMException("上传已取消", "AbortError");
    // 轮询同样要超时：单次挂起会让整个 deadline 循环卡死，deadline 形同虚设。
    const status = await fetchJson(
      `/api/uploads/${uploadId}/status`,
      opts({}, QUICK_TIMEOUT_MS),
    );
    if (status.state === "ready") return status.media;
    if (status.state === "failed") {
      throw new Error(status.error || "上传到云存储失败，请稍后重试。");
    }
  }
  throw new Error("云端入库超时，请稍后重试。");
}

function bindEvents() {
  dom.prompt.addEventListener("input", () => {
    dom.promptCount.textContent = String(dom.prompt.value.length);
    clearPromptError();
  });

  document.querySelectorAll(".starter").forEach((button) => {
    button.addEventListener("click", () => {
      dom.prompt.value = button.dataset.prompt || "";
      dom.promptCount.textContent = String(dom.prompt.value.length);
      // 点「隐形水印」这类只支持图片的示例时，引导必须立刻切到图片，
      // 否则用户接着看到的是「传视频」（2026-12-13 用户反馈）。已选素材优先于意图。
      if (button.dataset.media) state.mediaIntent = button.dataset.media;
      syncMediaKind();
      dom.prompt.focus();
    });
  });

  dom.form.addEventListener("submit", handleSubmit);
  dom.fileInput.addEventListener("change", () => {
    const files = dom.fileInput.files;
    if (files && files.length) handleFiles(files);
  });

  // 拖拽区只在上传空闲时打开选择框；上传中点击给出明确说明而不是静默无反应
  const openFilePicker = () => {
    if (uploadInFlight()) {
      toast("正在上传，请等它完成；要换文件请点文件卡片右侧 × 取消后再选。");
      return;
    }
    dom.fileInput.click();
  };
  dom.dropzone.addEventListener("click", openFilePicker);
  dom.dropzone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openFilePicker();
    }
  });

  ["dragenter", "dragover"].forEach((name) => {
    dom.dropzone.addEventListener(name, (event) => {
      event.preventDefault();
      dom.dropzone.classList.add("is-dragging");
    });
  });
  ["dragleave", "drop"].forEach((name) => {
    dom.dropzone.addEventListener(name, (event) => {
      event.preventDefault();
      dom.dropzone.classList.remove("is-dragging");
    });
  });
  dom.dropzone.addEventListener("drop", (event) => {
    const files = event.dataTransfer.files;
    if (files && files.length) handleFiles(files);
  });

  dom.frameStripClear?.addEventListener("click", () => clearQueue());
  dom.frameBuildButton?.addEventListener("click", buildGif);
  dom.gifClose?.addEventListener("click", () => {
    dom.gifResult?.classList.add("is-hidden");
    state.gifResult = null;
  });

  dom.fileRemove.addEventListener("click", clearFile);
  if (dom.fileRetry) dom.fileRetry.addEventListener("click", () => {
    if (state.file) performUpload(state.file);
  });
  // 图片水印素材上传
  dom.wmAssetTrigger?.addEventListener("click", () => dom.wmFileInput?.click());
  dom.wmFileInput?.addEventListener("change", () => {
    const file = dom.wmFileInput.files && dom.wmFileInput.files[0];
    if (file) selectWatermarkAsset(file);
  });
  dom.wmAssetClear?.addEventListener("click", clearWatermarkAsset);
  dom.copyRequest.addEventListener("click", copyRequestJson);
  dom.transcodeButton.addEventListener("click", runTranscode);

  dom.sourceVideo.addEventListener("loadedmetadata", () => {
    if (state.file || !state.sample || !dom.sourceSpec.textContent.includes("待")) return;
    if (dom.sourceVideo.videoWidth && dom.sourceVideo.videoHeight) {
      const duration = dom.sourceVideo.duration ? ` · ${formatDuration(dom.sourceVideo.duration)}` : "";
      dom.sourceSpec.textContent = `${dom.sourceVideo.videoWidth}×${dom.sourceVideo.videoHeight}${duration}`;
    }
  });
  // 图片源没有 video 元数据：规格从 <img> 的自然尺寸补齐（applyMedia 只写占位文案）
  dom.sourceImage?.addEventListener("load", () => {
    if (!dom.sourcePreview?.classList.contains("is-image")) return;
    if (!dom.sourceImage.naturalWidth || !dom.sourceImage.naturalHeight) return;
    dom.sourceSpec.textContent = `${dom.sourceImage.naturalWidth}×${dom.sourceImage.naturalHeight}`;
  });
}

/** 上传图片水印素材：上传成功后把 upload_id 记入 state，提交时注入 prompt */
async function selectWatermarkAsset(file) {
  // 视频上传期间也允许单独上传水印素材：两路互不覆盖 state。
  if (state.wmAssetUploading) {
    toast("水印素材正在上传，请稍候。");
    return;
  }
  const isImage = ["png", "jpg", "jpeg", "webp", "avif"].includes((file.name.split(".").pop() || "").toLowerCase())
    || file.type.startsWith("image/");
  if (!isImage) {
    toast("水印素材请选择 PNG、JPG、WEBP 或 AVIF 图片。");
    return;
  }
  if (file.size > 32 * 1024 * 1024) {
    toast("图片水印素材不能超过 32 MB。");
    return;
  }
  dom.wmAssetStatus.textContent = "上传中…";
  dom.wmAssetClear?.classList.add("is-hidden");
  state.wmAssetUploading = true;
  try {
    const media = await uploadFileChunked(file, (msg) => {
      dom.wmAssetStatus.textContent = msg;
    });
    state.watermarkAsset = {
      upload_id: media.upload_id,
      filename: media.filename || file.name,
    };
    dom.wmAssetLabel.textContent = media.filename || file.name;
    dom.wmAssetStatus.textContent = "✅ 水印素材已就绪";
    dom.wmAssetClear?.classList.remove("is-hidden");
    toast("图片水印素材已上传，可在需求里说“加图片水印”。");
  } catch (err) {
    dom.wmAssetStatus.textContent = "上传失败";
    state.watermarkAsset = null;
    toast(err instanceof Error ? err.message : "水印素材上传失败。");
  } finally {
    state.wmAssetUploading = false;
  }
}

function clearWatermarkAsset() {
  state.watermarkAsset = null;
  if (dom.wmFileInput) dom.wmFileInput.value = "";
  if (dom.wmAssetLabel) dom.wmAssetLabel.textContent = "图片水印素材 (可选)";
  if (dom.wmAssetStatus) dom.wmAssetStatus.textContent = "";
  dom.wmAssetClear?.classList.add("is-hidden");
}

/** 把水印素材 upload_id 注入 prompt（fallback 与 LLM 都能解析到） */
function promptWithWatermarkAsset(prompt) {
  if (!state.watermarkAsset) return prompt;
  const { upload_id, filename } = state.watermarkAsset;
  // 若 prompt 已带该 upload_id，避免重复注入
  if (prompt.includes(upload_id)) return prompt;
  return `${prompt} 图片水印素材 upload_id=${upload_id} filename=${filename}`;
}


// 上传卡片状态机：标题/提示/主按钮三者必须同时切换，避免"素材已就位 + 上传失败"并存
const COMPOSER_STATES = {
  idle: {
    title: "拖入视频或图片，或点击选择",
    hint: "视频最大 2 GB · 图片 (PNG/JPG/WEBP/AVIF) 最大 32 MB · 多选 2 张以上图片可直接合成 GIF",
    label: "生成执行计划",
    disabled: false,
    retry: false,
  },
  uploading: {
    title: "正在上传素材…",
    // 明确告知可以取消：挂起时用户唯一的自救手段就是点右侧 ×，
    // 旧文案只说"请稍候"，用户以为只能干等（2026-12-05 反馈的"卡出去了"）。
    hint: "上传完成前无法生成计划 · 网络卡住可点右侧 × 取消后重试",
    label: "上传中…",
    disabled: true,
    retry: false,
  },
  uploaded: {
    title: "素材已就位",
    hint: "点击可替换；素材已上传至 OBS",
    label: "生成执行计划",
    disabled: false,
    retry: false,
  },
  failed: {
    title: "上传失败",
    hint: "点右侧重试图标重新上传，或重新选择文件",
    label: "上传失败，请先重试",
    disabled: true,
    retry: true,
  },
};

/**
 * 引导文案与示例分组跟着素材类型走：已选素材优先，没有素材时用用户点过的示例意图。
 * 图片用户不该在「传视频」的引导下选文件，也不该只看到视频示例。
 */
function syncMediaKind() {
  const kind = resolveKind({
    file: state.file,
    hasImageQueue: state.imageQueue.length > 0,
    uploadedIsImage: state.uploadedMedia ? Boolean(state.uploadedMedia.is_image) : null,
    intent: state.mediaIntent,
  });
  state.mediaKind = kind;
  applyMediaKind(kind);
}

function setComposerState(name) {
  const conf = COMPOSER_STATES[name] || COMPOSER_STATES.idle;
  state.composerState = name;
  if (dom.dropTitle) dom.dropTitle.textContent = conf.title;
  if (dom.dropHint) dom.dropHint.textContent = conf.hint;
  if (dom.runLabel) dom.runLabel.textContent = conf.label;
  if (dom.runButton) {
    dom.runButton.disabled = conf.disabled;
    dom.runButton.classList.toggle("is-blocked", conf.disabled);
    dom.runButton.setAttribute("aria-disabled", String(conf.disabled));
  }
  if (dom.fileRetry) dom.fileRetry.classList.toggle("is-hidden", !conf.retry);
  // 上传期间把拖拽区标成忙碌：旧版只置灰了「生成计划」按钮，拖拽区本身
  // 仍然可点可拖，于是同一个页面上能并行发起两路上传，最后两路都报成功。
  if (dom.dropzone) {
    const busy = name === "uploading";
    dom.dropzone.classList.toggle("is-busy", busy);
    dom.dropzone.setAttribute("aria-busy", String(busy));
    dom.dropzone.setAttribute("aria-disabled", String(busy));
  }
}

/** 上传进行中：任何新的选文件动作都要被挡住，避免两路上传互相覆盖状态 */
function uploadInFlight() {
  return state.composerState === "uploading" || queueUploading();
}

async function selectFile(file) {
  // 门禁：上传进行中不接受新文件。旧版本这里没有拦截，用户可以在「云端入库中」
  // 再拖一个文件进来，两路分片并行、两个回调都写 state，最后都提示上传成功。
  if (uploadInFlight()) {
    dom.fileInput.value = "";
    toast("正在上传，请等它完成；要换文件请点文件卡片右侧 × 取消后再选。");
    return;
  }
  const allowed = ["video/mp4", "video/quicktime", "video/webm", "video/x-matroska", "video/x-m4v",
    "image/png", "image/jpeg", "image/webp", "image/avif"];
  const extension = (file.name.split(".").pop() || "").toLowerCase();
  const isImage = ["png", "jpg", "jpeg", "webp", "avif"].includes(extension) || file.type.startsWith("image/");
  if (!allowed.includes(file.type) && !["mp4", "mov", "m4v", "webm", "mkv", "png", "jpg", "jpeg", "webp", "avif"].includes(extension)) {
    toast("请选择 MP4/MOV/M4V/WebM/MKV 视频，或 PNG/JPG/WEBP/AVIF 图片水印素材。");
    return;
  }
  const sizeLimit = isImage ? 32 * 1024 * 1024 : 2 * 1024 * 1024 * 1024;
  if (file.size > sizeLimit) {
    toast(isImage ? "图片超过 32 MB，请先缩小再上传。" : "视频超过 2 GB，请先压缩再上传。");
    return;
  }

  resetTranscode();
  if (state.objectUrl) URL.revokeObjectURL(state.objectUrl);
  state.file = file;
  state.uploadId = null;
  state.uploadedMedia = null;
  state.objectUrl = URL.createObjectURL(file);

  dom.fileCard.classList.remove("is-hidden");
  dom.fileName.textContent = file.name;
  if (dom.fileExtBadge) {
    // 只认真正带点的扩展名；认不出时不能写死 MP4，用户会以为系统确认过格式
    const _dot = file.name.lastIndexOf(".");
    const _ext = _dot > 0 ? file.name.slice(_dot + 1).toUpperCase() : "";
    dom.fileExtBadge.textContent = /^[A-Z0-9]{2,5}$/.test(_ext) ? _ext : "文件";
  }
  dom.fileMeta.textContent = `${formatSize(file.size / 1024 / 1024)} MB · 上传中…`;
  setComposerState("uploading");
  syncMediaKind();
  applyMedia({
    kind: "local",
    filename: file.name,
    size_bytes: file.size,
    size_mb: file.size / 1024 / 1024,
    preview_url: state.objectUrl,
    codec: extension,
  });

  // 上传到服务端 → OBS
  await performUpload(file);
}

async function performUpload(file) {
  const total = file.size;
  const mySeq = (state.uploadSeq += 1);
  // 同一时刻只允许一路上传：先中断上一路，再接管状态
  state.uploadAbort?.abort();
  const controller = new AbortController();
  state.uploadAbort = controller;
  dom.fileMeta.textContent = `${formatSize(total / 1024 / 1024)} MB · 上传中…`;
  setComposerState("uploading");

  try {
    const result = await uploadFileChunked(file, null, controller.signal);
    // 被取消或被后来的上传取代：这次结果直接丢弃，不再改 state、不再弹成功提示
    if (mySeq !== state.uploadSeq || controller.signal.aborted) return;
    state.uploadId = result.upload_id;
    state.uploadedMedia = result;
    syncMediaKind();
    if (dom.sourceHdr) {
      if (result.is_hdr === true) {
        dom.sourceHdr.textContent = result.hdr_type || "HDR";
        dom.sourceHdr.dataset.dynamicRange = "hdr";
      } else if (result.is_hdr === false) {
        dom.sourceHdr.textContent = "SDR";
        dom.sourceHdr.dataset.dynamicRange = "sdr";
      }
    }
    if (result.preview_url) {
      applyMedia({ ...result, kind: "upload" });
    } else {
      try {
        const preview = await fetchJson(`/api/uploads/${result.upload_id}/content`);
        if (preview && preview.preview_url) {
          applyMedia({ ...result, kind: "upload", preview_url: preview.preview_url });
        }
      } catch (err) {
        console.warn("preview fetch failed", err);
      }
    }

    dom.fileMeta.textContent = `${formatSize(result.size_mb)} MB · 已上传至 OBS`;
    setComposerState("uploaded");

    // 更新媒体元数据
    if (result.duration_seconds && result.width && result.height) {
      const duration = formatDuration(result.duration_seconds);
      dom.sourceSpec.textContent = `${result.width}×${result.height} · ${duration}`;
    }

    toast(`素材已上传至 OBS：${formatSize(result.size_mb)} MB`);
  } catch (error) {
    // 主动取消不算失败：不要把界面打成 failed，也不弹错误。
    // 但"断网导致的中断"必须算失败 —— 否则界面既不进 failed 也不提示，
    // 用户又回到"静默卡死、无重试入口"的状态（2026-12-05 反馈的正是这个）。
    const userCancelled = mySeq !== state.uploadSeq || (controller.signal.aborted && !state.networkAborted);
    if (userCancelled) return;
    state.networkAborted = false;
    console.error("upload failed", error);
    dom.fileMeta.textContent = `${formatSize(total / 1024 / 1024)} MB · 上传失败，点右侧图标重试`;
    setComposerState("failed");
    toast(error instanceof Error ? error.message : "素材上传失败，点重试按钮再试一次。");
    state.uploadId = null;
  } finally {
    if (state.uploadAbort === controller) state.uploadAbort = null;
  }
}

function clearFile(event) {
  if (event) event.stopPropagation();
  const wasUploading = state.composerState === "uploading";
  resetSingleFile();
  if (state.sample) applyMedia(state.sample);
  if (wasUploading) toast("已取消本次上传。");
}

/** 只清空"单素材"状态（视频 / 单图），不影响多图 GIF 队列 */
function resetSingleFile() {
  // 取消上传：递增 seq 让在途回调作废，abort 真正中断分片请求
  state.uploadSeq += 1;
  state.uploadAbort?.abort();
  state.uploadAbort = null;
  resetTranscode();
  if (state.objectUrl) URL.revokeObjectURL(state.objectUrl);
  state.file = null;
  state.objectUrl = null;
  state.uploadId = null;
  state.uploadedMedia = null;
  dom.fileInput.value = "";
  dom.fileCard.classList.add("is-hidden");
  setComposerState("idle");
  syncMediaKind();
}

// ─────────────────────────────────────────────────────────────
// 多图合成 GIF
//
// 一次选中 ≥2 张图片就进入这个模式：顺序即帧顺序，串行上传（避免并发打 OBS），
// 上传完成后点「合成 GIF」调 /api/media/gif。视频与图片不允许混选：
// 视频走计划 → 服务端转码，图片走这里，两条链的产物语义不同。
// ─────────────────────────────────────────────────────────────
const GIF_FPS = 2;
const GIF_LOOP = 0; // 0 = 无限循环

// 阈值以【后端为单一来源】：/api/health 的 limits 字段下发（后端在 app/limits.py）。
// 这里的字面量只是接口不可达时的兜底，init() 拿到 limits 后会覆盖。
// 以前两端各写一遍，改一处忘另一处就会"前端放过、后端 422"。
const limits = {
  imageMaxMb: 32,
  gifMaxCount: 60,
  gifMaxLength: 640,
};

/** 用后端下发的 limits 覆盖本地兜底值；字段缺失或非法时保留兜底。 */
function applyLimits(fromServer) {
  if (!fromServer || typeof fromServer !== "object") return;
  const num = (value, fallback) =>
    Number.isFinite(value) && value > 0 ? value : fallback;
  limits.imageMaxMb = num(fromServer.image_max_mb, limits.imageMaxMb);
  limits.gifMaxCount = num(fromServer.gif_max_count, limits.gifMaxCount);
  limits.gifMaxLength = num(fromServer.gif_max_length, limits.gifMaxLength);
}

function isImageFile(file) {
  const ext = (file.name.split(".").pop() || "").toLowerCase();
  return IMAGE_EXTENSIONS.has(ext) || (file.type || "").startsWith("image/");
}

function queueUploading() {
  return state.imageQueue.some((item) => item.status === "uploading");
}

/** 多图模式：单素材卡片让位，表单主按钮也不再是"生成计划" */
function frameButton(text, label, onClick, disabled) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "frame-action";
  button.textContent = text;
  button.title = label;
  button.setAttribute("aria-label", label);
  button.disabled = Boolean(disabled);
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    onClick();
  });
  return button;
}

function renderImageQueue() {
  if (!dom.frameStrip || !dom.frameList) return;
  const count = state.imageQueue.length;
  dom.frameStrip.classList.toggle("is-hidden", count === 0);
  if (dom.frameStripCount) dom.frameStripCount.textContent = `${count} 张`;
  if (count > 0) {
    if (dom.dropTitle) dom.dropTitle.textContent = "继续添加图片，或点这里选择";
    if (dom.dropHint) {
      dom.dropHint.textContent =
        `多图合成 GIF · 已选 ${count} 张 · 顺序即播放顺序 · 最多 ${limits.gifMaxCount} 张`;
    }
  } else if (state.composerState === "idle") {
    const idle = COMPOSER_STATES.idle;
    if (dom.dropTitle) dom.dropTitle.textContent = idle.title;
    if (dom.dropHint) dom.dropHint.textContent = idle.hint;
  }

  const ready = state.imageQueue.filter((item) => item.status === "ready").length;
  const failed = state.imageQueue.filter((item) => item.status === "failed").length;
  if (dom.frameStripNote) {
    if (failed) {
      dom.frameStripNote.textContent = `${failed} 张上传失败，点该图的 ↻ 重试`;
    } else if (ready < count) {
      dom.frameStripNote.textContent = `已就绪 ${ready}/${count} · 顺序即播放顺序`;
    } else {
      dom.frameStripNote.textContent =
        `顺序即播放顺序 · ${GIF_FPS} fps · 长边 ${limits.gifMaxLength} · 无限循环`;
    }
  }
  if (dom.frameBuildButton) {
    dom.frameBuildButton.disabled = count < 2 || ready < count || state.gifBusy;
    dom.frameBuildButton.textContent = state.gifBusy ? "合成中…" : "合成 GIF";
  }

  dom.frameList.textContent = "";
  state.imageQueue.forEach((item, index) => {
    const row = document.createElement("li");
    row.className = `frame-item is-${item.status}`;

    const thumb = document.createElement("div");
    thumb.className = "frame-thumb";
    if (item.thumbUrl) {
      const img = document.createElement("img");
      img.src = item.thumbUrl;
      img.alt = "";
      img.loading = "lazy";
      thumb.append(img);
    }
    const badge = document.createElement("span");
    badge.className = "frame-index";
    badge.textContent = String(index + 1);
    thumb.append(badge);

    const meta = document.createElement("div");
    meta.className = "frame-meta";
    const name = document.createElement("strong");
    name.textContent = item.name;
    name.title = item.name;
    const status = document.createElement("span");
    status.textContent = item.status === "ready"
      ? `${formatSize(item.sizeMb)} MB · 已上传`
      : item.status === "failed"
        ? "上传失败 · 点 ↻ 重试"
        : item.status === "uploading"
          ? `${formatSize(item.sizeMb)} MB · 上传中…`
          : `${formatSize(item.sizeMb)} MB · 排队中`;
    meta.append(name, status);

    const actions = document.createElement("div");
    actions.className = "frame-actions";
    const locked = queueUploading();
    actions.append(
      frameButton("↑", "前移一张", () => moveFrame(index, -1), locked || index === 0),
      frameButton("↓", "后移一张", () => moveFrame(index, 1), locked || index === count - 1),
      frameButton("↻", "重新上传这张", () => retryFrame(index), locked || item.status !== "failed"),
      frameButton("×", "移除这张", () => removeFrame(index), locked),
    );

    row.append(thumb, meta, actions);
    dom.frameList.append(row);
  });
}

/** 队列上传是串行的：手机热点/隧道下并发分片只会互相拖慢并放大失败率 */
async function runQueueUploads() {
  if (queueUploading()) return;
  const pending = state.imageQueue.filter(
    (item) => item.status === "pending" || item.status === "failed",
  );
  if (!pending.length) {
    renderImageQueue();
    return;
  }
  state.uploadSeq += 1;
  const mySeq = state.uploadSeq;
  const controller = new AbortController();
  state.uploadAbort = controller;

  for (const item of pending) {
    if (mySeq !== state.uploadSeq || controller.signal.aborted) break;
    item.status = "uploading";
    item.error = null;
    renderImageQueue();
    if (dom.frameStripNote) dom.frameStripNote.textContent = `${item.name} · 上传中…`;
    try {
      const media = await uploadFileChunked(
        item.file,
        (msg) => {
          if (mySeq === state.uploadSeq && dom.frameStripNote) {
            dom.frameStripNote.textContent = `${item.name} · ${msg}`;
          }
        },
        controller.signal,
      );
      if (mySeq !== state.uploadSeq) return;
      item.uploadId = media.upload_id;
      item.media = media;
      item.status = "ready";
    } catch (error) {
      // 同 performUpload：断网导致的中断必须落到 failed（可重试），
      // 否则队列会静默停在 uploading，用户看不到任何重试入口。
      const userCancelled = mySeq !== state.uploadSeq || (controller.signal.aborted && !state.networkAborted);
      if (userCancelled) return;
      item.status = "failed";
      item.error = error instanceof Error ? error.message : "上传失败";
      // 断网时继续跑后续分片只会连环失败，直接收尾并给出明确提示。
      if (state.networkAborted) {
        state.networkAborted = false;
        renderImageQueue();
        toast("网络已断开，剩余图片未上传。恢复网络后请重试。");
        return;
      }
    }
    renderImageQueue();
  }
  if (state.uploadAbort === controller) state.uploadAbort = null;
  renderImageQueue();
  if (state.imageQueue.length && state.imageQueue.every((item) => item.status === "ready")) {
    toast(`${state.imageQueue.length} 张图片已就绪，可以合成 GIF。`);
  }
}

function addImageFiles(files) {
  // 已经有一张图片走单图流程（已上传）→ 先并进队列，避免两套素材状态并存
  if (state.file && !state.uploadId) {
    toast("这张图片还在上传，等它完成再添加更多。");
    return;
  }
  if (state.uploadedMedia?.is_image) adoptSingleImageIntoQueue();

  const added = [];
  for (const file of files) {
    if (!isImageFile(file)) {
      toast(`已跳过非图片文件：${file.name}`);
      continue;
    }
    if (file.size > limits.imageMaxMb * 1024 * 1024) {
      toast(`图片超过 ${limits.imageMaxMb} MB，已跳过：${file.name}`);
      continue;
    }
    const key = `${file.name}:${file.size}`;
    // 同一批次重复拖入同名同尺寸文件时不重复入队
    if (state.imageQueue.some((item) => item.key === key) || added.some((item) => item.key === key)) {
      continue;
    }
    if (added.length + state.imageQueue.length >= limits.gifMaxCount) {
      toast(`一次最多 ${limits.gifMaxCount} 张图片。`);
      break;
    }
    added.push({
      key,
      file,
      name: file.name,
      sizeMb: file.size / 1024 / 1024,
      thumbUrl: URL.createObjectURL(file),
      uploadId: null,
      media: null,
      status: "pending",
      error: null,
    });
  }
  if (!added.length) return;
  state.imageQueue.push(...added);
  syncMediaKind();
  renderImageQueue();
  runQueueUploads();
}

/** 已上传的单张图片就地转成队列成员：用户先传 1 张、再补 1 张也能合成 GIF */
function adoptSingleImageIntoQueue() {
  const media = state.uploadedMedia;
  if (!media || !media.is_image || !state.uploadId) return false;
  const name = media.filename || (state.file && state.file.name) || "image";
  state.imageQueue.push({
    key: `${name}:${media.size_bytes || 0}`,
    file: state.file,
    name,
    sizeMb: Number(media.size_mb || 0),
    thumbUrl: state.objectUrl, // 缩略图对象 URL 的所有权转给队列
    uploadId: state.uploadId,
    media,
    status: "ready",
    error: null,
  });
  // 下面这些必须手工清：resetSingleFile 会把 objectUrl 一并 revoke 掉
  state.file = null;
  state.objectUrl = null;
  state.uploadId = null;
  state.uploadedMedia = null;
  dom.fileInput.value = "";
  dom.fileCard.classList.add("is-hidden");
  resetTranscode();
  setComposerState("idle");
  syncMediaKind();
  renderImageQueue();
  return true;
}

function moveFrame(index, delta) {
  if (queueUploading()) {
    toast("正在上传，稍后再调整顺序。");
    return;
  }
  const target = index + delta;
  if (target < 0 || target >= state.imageQueue.length) return;
  const [item] = state.imageQueue.splice(index, 1);
  state.imageQueue.splice(target, 0, item);
  renderImageQueue();
}

function removeFrame(index) {
  if (queueUploading()) {
    toast("正在上传，稍后再删除图片。");
    return;
  }
  const [item] = state.imageQueue.splice(index, 1);
  if (item?.thumbUrl) URL.revokeObjectURL(item.thumbUrl);
  renderImageQueue();
}

function retryFrame(index) {
  const item = state.imageQueue[index];
  if (!item || item.status !== "failed") return;
  item.status = "pending";
  renderImageQueue();
  runQueueUploads();
}

function clearQueue(options = {}) {
  if (!options.silent && queueUploading()) {
    toast("正在上传，等上传结束再清空。");
    return;
  }
  state.uploadSeq += 1; // 作废在途回调
  state.uploadAbort?.abort();
  state.uploadAbort = null;
  state.imageQueue.forEach((item) => {
    if (item.thumbUrl) URL.revokeObjectURL(item.thumbUrl);
  });
  state.imageQueue = [];
  state.gifResult = null;
  dom.gifResult?.classList.add("is-hidden");
  if (dom.gifDownload) dom.gifDownload.removeAttribute("href");
  syncMediaKind();
  renderImageQueue();
}

function renderGifResult(result) {
  if (!dom.gifResult) return;
  const mb = (Number(result.bytes) || 0) / 1024 / 1024;
  if (dom.gifPreview) {
    dom.gifPreview.src = result.download_url || "";
    dom.gifPreview.alt = `GIF 预览 (${result.frames || 0} 帧)`;
  }
  if (dom.gifTitle) dom.gifTitle.textContent = `GIF 已生成 · ${result.frames || 0} 帧`;
  if (dom.gifMeta) {
    dom.gifMeta.textContent =
      `${result.width || "?"}×${result.height || "?"} · ${result.frames || 0} 帧 · ${formatSize(mb)} MB`;
  }
  if (dom.gifDownload) {
    // 直链优先：带 attachment 的 OBS 签名链接浏览器强制落盘，不必经服务器回源；
    // 票据兜底；两者都没有的跨域链接才开新标签，免得点击把当前页带走。
    const { href, needsNewTab } = pickDownloadHref(result.download_url, result.file_url);
    dom.gifDownload.href = href || "#";
    dom.gifDownload.setAttribute("download", "animation.gif");
    if (href && needsNewTab) dom.gifDownload.target = "_blank";
    else dom.gifDownload.removeAttribute("target");
    dom.gifDownload.classList.toggle("is-hidden", !href);
  }
  dom.gifResult.classList.remove("is-hidden");
}

async function buildGif() {
  if (state.gifBusy) return;
  const items = state.imageQueue;
  if (items.length < 2) {
    toast("至少选两张图片才能合成 GIF。");
    return;
  }
  if (items.some((item) => item.status !== "ready" || !item.uploadId)) {
    toast("还有图片没上传完成，等上传结束或先重试失败的图片。");
    return;
  }
  state.gifBusy = true;
  renderImageQueue();
  try {
    const result = await fetchJson("/api/media/gif", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        upload_ids: items.map((item) => item.uploadId),
        filenames: items.map((item) => item.media?.filename || item.name),
        filename: "animation.gif",
        fps: GIF_FPS,
        loop: GIF_LOOP,
        max_length: limits.gifMaxLength,
      }),
    });
    state.gifResult = result;
    renderGifResult(result);
    toast(`GIF 已生成：${result.frames} 帧 · ${formatSize((result.bytes || 0) / 1024 / 1024)} MB`);
  } catch (error) {
    toast(error instanceof Error ? error.message : "GIF 合成失败，请稍后重试。");
  } finally {
    state.gifBusy = false;
    renderImageQueue();
  }
}

/** 统一入口：区分视频（单文件转码链）与图片（水印素材 / 多图 GIF） */
function handleFiles(fileList) {
  const files = Array.from(fileList || []);
  if (!files.length) return;

  const images = files.filter((file) => isImageFile(file));
  const videos = files.filter((file) => !isImageFile(file));
  const uploading = uploadInFlight();
  const currentIsVideo = Boolean(state.file && !isImageFile(state.file))
    || Boolean(state.uploadedMedia && !state.uploadedMedia.is_image);

  // 视频 + 图片一起选：视频走主素材上传，图片直接当水印素材，两路并行。
  // 旧实现直接拒绝混选，必须先传完视频才能再传水印图。
  if (videos.length && images.length) {
    if (uploading) {
      dom.fileInput.value = "";
      toast("主素材正在上传，请等它完成；水印素材可以单独再选。");
      return;
    }
    if (images.length > 1) toast("已选视频：多张图片只取第一张作为水印素材。");
    if (!state.watermarkAsset) selectWatermarkAsset(images[0]);
    selectFile(videos[0]);
    return;
  }

  // 已选/已上传视频时，图片不再被拒绝，一律当水印素材；视频仍在传也允许并行上传。
  if (images.length && currentIsVideo) {
    if (images.length > 1) toast("已选视频：多张图片只取第一张作为水印素材。");
    if (state.watermarkAsset) {
      toast("水印素材已存在，点素材右侧 × 移除后可更换。");
    } else {
      selectWatermarkAsset(images[0]);
    }
    dom.fileInput.value = "";
    return;
  }

  if (uploading) {
    dom.fileInput.value = "";
    toast("正在上传，请等它完成；要取消请点文件卡片右侧 ×。");
    return;
  }

  if (videos.length) {
    if (videos.length > 1) toast("一次只能上传一个视频，已取第一个。");
    if (state.imageQueue.length) clearQueue({ silent: true });
    selectFile(videos[0]);
    return;
  }

  // 只有图片：单张且队列为空时保持原来的单图流程（图片水印/缩放）
  if (images.length === 1 && state.imageQueue.length === 0) {
    if (adoptSingleImageIntoQueue()) {
      addImageFiles(images);
      return;
    }
    if (!state.uploadedMedia) {
      selectFile(images[0]);
      return;
    }
  }
  addImageFiles(images);
}


// 服务端返回的 probe_status 必须收敛到契约内的取值再回传。
// 单图上传时服务端标的是 "image"，早期 MediaInfo 只认 ok/unknown，
// 原样回传会让 /api/plans 直接 422（前端只看到"请求失败（HTTP 422）"）。
const PROBE_STATUSES = new Set(["ok", "unknown", "image"]);
const IMAGE_EXTENSIONS = new Set(["png", "jpg", "jpeg", "webp", "avif"]);
function safeProbeStatus(value, fallback = "unknown") {
  const text = String(value || "").trim();
  return PROBE_STATUSES.has(text) ? text : fallback;
}

async function buildLocalMedia() {
  if (!state.file) {
    const sample = state.sample || {};
    return {
      kind: "sample",
      filename: sample.filename || "sample.mp4",
      content_type: sample.content_type || "video/mp4",
      size_bytes: sample.size_bytes || 0,
      size_mb: sample.size_mb || 0,
      duration_seconds: sample.duration_seconds ?? null,
      width: sample.width ?? null,
      height: sample.height ?? null,
      codec: sample.codec ?? null,
      probe_status: safeProbeStatus(sample.probe_status),
    };
  }

  // 优先使用服务端返回的元数据
  if (state.uploadedMedia) {
    return {
      kind: "local",
      filename: state.uploadedMedia.filename || state.file.name,
      content_type: state.uploadedMedia.content_type || "video/mp4",
      size_bytes: state.uploadedMedia.size_bytes || state.file.size,
      size_mb: state.uploadedMedia.size_mb || state.file.size / 1024 / 1024,
      duration_seconds: state.uploadedMedia.duration_seconds ?? null,
      width: state.uploadedMedia.width ?? null,
      height: state.uploadedMedia.height ?? null,
      codec: state.uploadedMedia.codec ?? null,
      probe_status: safeProbeStatus(state.uploadedMedia.probe_status),
      // 单图源要显式带上去：服务端据此走"图片水印"而非"视频转码"分支
      is_image: Boolean(state.uploadedMedia.is_image),
      upload_id: state.uploadId,
      // fix-2: 双保险，发给 /api/plans 的 media 自带 preview_url，服务端回传后自然不丢
      preview_url: state.objectUrl || state.uploadedMedia?.preview_url || null,
    };
  }


  // 回退到浏览器元数据
  const extension = (state.file.name.split(".").pop() || "video").toLowerCase();
  const looksLikeImage = IMAGE_EXTENSIONS.has(extension) || (state.file.type || "").startsWith("image/");
  if (looksLikeImage) {
    // 图片没有 video 元数据可等，直接按图片上报
    return {
      kind: "local",
      filename: state.file.name,
      content_type: state.file.type || `image/${extension === "jpg" ? "jpeg" : extension}`,
      size_bytes: state.file.size,
      size_mb: state.file.size / 1024 / 1024,
      duration_seconds: null,
      width: null,
      height: null,
      codec: extension,
      probe_status: "image",
      is_image: true,
      upload_id: state.uploadId,
    };
  }
  await waitForMetadata(dom.sourceVideo);
  const video = dom.sourceVideo;
  const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : null;
  return {
    kind: "local",
    filename: state.file.name,
    content_type: state.file.type || "video/mp4",
    size_bytes: state.file.size,
    size_mb: state.file.size / 1024 / 1024,
    duration_seconds: duration,
    width: video.videoWidth || null,
    height: video.videoHeight || null,
    codec: extension,
    probe_status: duration ? "ok" : "unknown",
    upload_id: state.uploadId,
  };
}

async function handleSubmit(event) {
  event.preventDefault();
  if (state.busy) return;
  // 多图 GIF 模式：这条表单走的是"计划 → 服务端转码"，与多图合成是两条链，
  // 不要在用户选了 8 张图之后还让他误点出"压到 50MB"的计划。
  if (state.imageQueue.length) {
    toast("当前是多图合成 GIF 模式，点胶片带上的「合成 GIF」；要回到单素材流程请先清空列表。");
    return;
  }
  const prompt = dom.prompt.value.trim();
  if (prompt.length < 2) {
    const message = "先写一句具体需求，例如：压到 50MB，右下角加水印，截 3 帧。";
    showPromptError(message);
    toast(message);
    dom.prompt.focus();
    return;
  }
  clearPromptError();

  // 选了文件但还没有 upload_id：区分"上传中"与"上传失败"，避免拿示例素材偷偷代替
  if (state.file && !state.uploadId) {
    toast(state.composerState === "failed"
      ? "素材上传失败，请先点重试或重新选择文件。"
      : "素材还在上传中，请稍候再提交。");
    return;
  }

  // 需求里点名"图片水印"但素材没上传：服务端只能跳过这一层，成品看起来"根本没有水印"。
  // 首页示例按钮点一下就填了这句话，素材却是可选项，所以这里必须拦一次。
  const wantsImageWm = /图片\s*水印|logo\s*水印|图片\s*logo|image\s*watermark/i.test(prompt);
  if (wantsImageWm && !state.watermarkAsset) {
    toast("需求里要图片水印，但还没上传水印素材。请点左侧「图片水印素材」选一张 PNG/JPG/WEBP/AVIF。");
    dom.wmAssetTrigger?.focus();
    return;
  }

  setButtonLoading(true);
  setAgentStatus("THINKING", "is-running");
  showThinking();

  try {
    const media = await buildLocalMedia();
    const finalPrompt = promptWithWatermarkAsset(prompt);
    const startedAt = performance.now();

    // 平滑滚动是主线程动画：先发请求（网络等待不占主线程），
    // 发起滚动并等它落定后再渲染。否则 fetch 回调 + renderRun 的
    // DOM 重建会和滚动动画抢主线程，表现就是一跳一顿。
    const planPromise = fetchJson("/api/plans", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: finalPrompt, media }),
    });
    // P2-01：创建请求后立即挂 rejection 处理——否则平滑滚动期间请求就失败时，
    // 浏览器会先报一次 Uncaught (in promise)。这里只标记"已处理"，
    // 真正的错误仍由下方 await 抛给外层 catch 统一渲染。
    planPromise.catch(() => {});
    dom.workspace.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "start" });
    await scrollSettled();

    const plan = await planPromise;
    state.planElapsedMs = performance.now() - startedAt;
    state.job = plan;
    if (state.file) dom.fileMeta.textContent = `${formatSize(media.size_mb)} MB · 已上传至 OBS`;
    // 走完一次完整流程就算「会用」了，三步提示此后不再出现。
    markOnboarded();
    await renderRun(plan);
  } catch (error) {
    setButtonLoading(false);
    setAgentStatus("ERROR", "is-fallback");
    showError(error instanceof Error ? error.message : "运行失败，请稍后重试。");
  } finally {
    setButtonLoading(false);
  }
}

async function copyRequestJson() {
  const text = dom.mpcJson.textContent || "{}";
  try {
    await navigator.clipboard.writeText(text);
    toast("计划 JSON 已复制。");
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    document.body.append(area);
    area.select();
    document.execCommand("copy");
    area.remove();
    toast("计划 JSON 已复制。");
  }
}

/** 写入本次会话的访问令牌；隐私模式等场景下 storage 不可用时静默降级为仅本次请求有效。 */
function storeAccessToken(token) {
  try {
    window.sessionStorage.setItem(ACCESS_KEY, token);
    return true;
  } catch {
    return false;
  }
}

/**
 * 链接登录失败时不要只弹一句 toast 就把用户留在 401 循环里：
 * 主动打开口令对话框，让用户能直接重输。
 */
async function promptForTokenAfterFailure(reason) {
  toast(reason);
  try {
    const token = await requestAccessToken(reason);
    if (token) toast("口令已更新，可继续操作。");
  } catch (error) {
    console.warn("access dialog failed", error);
  }
}

async function bootstrapAccess() {
  const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  const directToken = hash.get("token");
  if (directToken) {
    // 令牌不能留在地址栏/浏览器历史里（审计 S2-16）：先清地址栏，再换票。
    window.history.replaceState(null, "", window.location.pathname + window.location.search);
    // P1-a：链接里带的可能是集体口令——先换成独立 session token。
    // 放行与否全部交给 resolveSessionExchange：旧实现把 429/400 也当成
    // "后端不支持 → 存原 token → 提示登录成功"，用户随后每个请求都 401。
    let result;
    try {
      const response = await fetch("/api/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ access_token: directToken }),
      });
      const data = response.ok ? await response.json().catch(() => ({})) : {};
      result = resolveSessionExchange(response.status, {
        exchangedToken: data.token || "",
        fallbackToken: directToken,
      });
    } catch {
      // 网络异常时仍按原口令使用，由后续请求决定是否 401
      result = { token: directToken, message: "" };
    }
    if (!result.token) {
      await promptForTokenAfterFailure(result.message || SESSION_EXCHANGE_MESSAGES.failed);
      return;
    }
    const stored = storeAccessToken(result.token);
    toast(stored
      ? "登录成功，本次会话 12 小时内有效。"
      : "登录成功；当前浏览器禁止保存会话，刷新页面后需要重新输入口令。");
    return;
  }
  const ticket = hash.get("access");
  if (!ticket) return;
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  let ticketResult;
  try {
    const response = await fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ticket }),
    });
    const data = response.ok ? await response.json().catch(() => ({})) : {};
    // 票据没有可回退的原口令：后端不支持兑换时同样算失败
    ticketResult = resolveSessionExchange(response.status, { exchangedToken: data.token || "" });
  } catch {
    ticketResult = { token: "", message: "登录服务不可达，请手动输入口令。" };
  }
  if (!ticketResult.token) {
    await promptForTokenAfterFailure(ticketResult.message || SESSION_EXCHANGE_MESSAGES.failed);
    return;
  }
  storeAccessToken(ticketResult.token);
  toast("登录成功，本次标签页已获得临时访问权限。");
}

/** 页面里是否存在只存活于本标签页、离开就会消失的东西 */
function hasUnsavedWork() {
  return Boolean(
    state.file
    || state.uploadId
    || state.uploadedMedia
    || state.uploadAbort
    || state.transcoding
    || state.job
    || state.outputUrl
    || state.framesZipUrl
    || (Array.isArray(state.frames) && state.frames.length > 0)
    || (Array.isArray(state.imageQueue) && state.imageQueue.length > 0)
    || (dom.prompt && dom.prompt.value.trim().length > 0)
  );
}

/**
 * 关标签页/刷新/跳转前拦一下。
 *
 * 上传素材、生成的计划、转码结果都只在前端内存里，页面一关就没了。
 * 注意：浏览器出于防滥用，只显示自己的标准文案（“您所做的更改可能不会保存”），
 * 页面里设置的字符串不会出现在弹窗上，这是规范行为，不是没生效。
 */
function bindUnloadGuard() {
  window.addEventListener("beforeunload", (event) => {
    if (!hasUnsavedWork()) return;
    event.preventDefault();
    // 部分旧浏览器仍读取 returnValue 判断是否拦截，保留兼容写法
    event.returnValue = "当前页面的上传素材与转码结果在离开后会丢失。";
    return event.returnValue;
  });
}

/**
 * 弱网 / 切后台的兜底感知。
 *
 * 2026-12-05 用户反馈"手机端上传到一半卡了、卡出去了"。除请求超时外，还有两类
 * 场景此前完全没有处理：
 *
 *  1. **断网**：`navigator.onLine` 变 false 时浏览器不会主动让 fetch 失败
 *     （TCP 半开），请求继续挂着。这里立刻中断并给明确提示，避免用户对着
 *     一个永远不会动的进度条干等。
 *  2. **切后台**：手机上切到微信回条消息，页面被系统冻结，上传静默停住。
 *     回到前台时如果发现上传已中断，明确提示而不是静默卡死。
 *
 * 两者都只是"把静默变成可见"——真正的兜底仍是每个请求上的超时。
 */
function setupNetworkGuards() {
  window.addEventListener("offline", () => {
    if (!uploadInFlight()) return;
    // 标记"这次中断是断网造成的，不是用户点的 ×"：performUpload 的 catch 靠它
    // 区分两者 —— 不标记的话断网会被当成主动取消，界面又回到静默卡死。
    state.networkAborted = true;
    state.uploadAbort?.abort();
    toast("网络已断开，上传已中断。恢复网络后请点重试。");
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    if (!uploadInFlight()) return;
    if (navigator.onLine === false) {
      toast("网络仍未恢复，上传无法继续。");
      return;
    }
    // 回到前台且网络正常：分片超时会在 90s 内自己判死并重试，这里只提示用户别急着关页面。
    toast("已回到前台，上传继续中…");
  });
}

// 先绑定事件，再做 async 初始化 — 保证页面可交互
bindEvents();
syncMediaKind();
bindUnloadGuard();
setupTheme();
setupFontSize();
setupVideoPlayers();
installTicketDownloads();
setupNetworkGuards();
// 能力清单是静态产品信息，不需要口令；失败时面板自己给出提示，不阻塞主链路。
setupCapabilityMatrix();

async function init() {
  await bootstrapAccess();
  setupOnboarding();
  try {
    const health = await fetchJson("/api/health");
    // 阈值以服务端为单一来源；失败时 applyLimits 不动兜底值，界面照常可用。
    applyLimits(health.limits);
    if (health.llm_configured) {
      dom.statusOrb.classList.add("is-live");
      dom.systemStatus.textContent = `${health.llm_provider} 已配置 · 服务端 FFmpeg + OBS`;
      dom.engineName.textContent = `${health.llm_provider.toUpperCase()} / READY`;
      dom.engineModel.textContent = health.llm_model;
    } else {
      dom.statusOrb.classList.add("is-fallback");
      dom.systemStatus.textContent = "规则引擎 · 本地兜底";
      dom.engineName.textContent = "RULES ENGINE";
      dom.engineModel.textContent = "配置 MAAS_BUKAOPU_KEY 或 LLM_API_KEY 后启用大模型";
    }
  } catch (err) {
    console.error("health check failed", err);
    dom.statusOrb.classList.add("is-fallback");
    dom.systemStatus.textContent = "后端未连接";
  }

  // 口令改为按需触发：首屏不再弹窗（window.prompt 会阻塞且读屏不可用），
  // 用户点「访问口令」或接口返回 401 时再打开可访问对话框（见 access.js）。
  bindAccessTrigger("#accessLink");

  try {
    state.sample = await fetchJson("/api/media/sample");
    if (!state.file) applyMedia(state.sample);
  } catch {
    applyMedia({
      kind: "sample",
      filename: "sample.mp4",
      size_mb: 7.4,
      preview_url: "/static/demo.mp4",
    });
  }

  scheduleEnginePreload();
}

init().catch((err) => console.error("init failed", err));
