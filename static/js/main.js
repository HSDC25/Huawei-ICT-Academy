import {
  ACCESS_KEY,
  dom,
  formatDuration,
  formatSize,
  reduceMotion,
  setupTheme,
  state,
  toast,
} from "./core.js?v=20261118f";
import { fetchJson } from "./api.js?v=20261118f";
import { applyMedia, waitForMetadata } from "./media.js?v=20261118f";
import { setupVideoPlayers } from "./player.js?v=20261118f";
import { resetTranscode, runTranscode, scheduleEnginePreload } from "./transcode.js?v=20261118f";
import { renderRun, setAgentStatus, showError, showThinking } from "./render.js?v=20261118f";

function setButtonLoading(loading) {
  state.busy = loading;
  dom.runButton.disabled = loading;
  dom.runButton.classList.toggle("is-loading", loading);
  dom.runLabel.textContent = loading ? "Agent 正在编排…" : state.job ? "重新生成计划" : "生成执行计划";
}

/** 获取当前 access token，没有则弹窗让用户输入 */
function getAccessToken() {
  let access = "";
  try {
    access = window.sessionStorage.getItem(ACCESS_KEY) || "";
  } catch {}
  return access;
}

/** 分片上传：绕过 DevBridge 单请求约 30s 的上限，OBS 入库在服务端后台完成 */
async function uploadFileChunked(file, onProgress = null) {
  const init = await fetchJson("/api/uploads/init", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      filename: file.name,
      size_bytes: file.size,
      content_type: file.type || "video/mp4",
    }),
  });
  const uploadId = init.upload_id;
  const chunkSize = init.chunk_size || 4 * 1024 * 1024;
  const total = file.size;
  for (let offset = 0, index = 0; offset < total; offset += chunkSize, index += 1) {
    const blob = file.slice(offset, Math.min(offset + chunkSize, total));
    let attempt = 0;
    let ok = false;
    let lastErr = null;
    while (attempt < 3 && !ok) {
      try {
        await fetchJson(`/api/uploads/${uploadId}/chunks/${index}`, {
          method: "PUT",
          headers: { "Content-Type": "application/octet-stream" },
          body: blob,
        });
        ok = true;
      } catch (err) {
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
  await fetchJson(`/api/uploads/${uploadId}/complete`, { method: "POST" });
  const _clouding = `${formatSize(total / 1024 / 1024)} MB · 云端入库中…`;
  if (onProgress) onProgress(_clouding); else dom.fileMeta.textContent = _clouding;
  const deadline = Date.now() + 15 * 60 * 1000;
  while (Date.now() < deadline) {
    await new Promise((resolve) => window.setTimeout(resolve, 2000));
    const status = await fetchJson(`/api/uploads/${uploadId}/status`);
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
  });

  document.querySelectorAll(".starter").forEach((button) => {
    button.addEventListener("click", () => {
      dom.prompt.value = button.dataset.prompt || "";
      dom.promptCount.textContent = String(dom.prompt.value.length);
      dom.prompt.focus();
    });
  });

  dom.form.addEventListener("submit", handleSubmit);
  dom.fileInput.addEventListener("change", () => {
    const file = dom.fileInput.files && dom.fileInput.files[0];
    if (file) selectFile(file);
  });

  dom.dropzone.addEventListener("click", () => dom.fileInput.click());
  dom.dropzone.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      dom.fileInput.click();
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
    const file = event.dataTransfer.files && event.dataTransfer.files[0];
    if (file) selectFile(file);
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
}

/** 上传图片水印素材：上传成功后把 upload_id 记入 state，提交时注入 prompt */
async function selectWatermarkAsset(file) {
  const isImage = ["png", "jpg", "jpeg", "webp"].includes((file.name.split(".").pop() || "").toLowerCase())
    || file.type.startsWith("image/");
  if (!isImage) {
    toast("水印素材请选择 PNG、JPG 或 WEBP 图片。");
    return;
  }
  if (file.size > 32 * 1024 * 1024) {
    toast("图片水印素材不能超过 32 MB。");
    return;
  }
  dom.wmAssetStatus.textContent = "上传中…";
  dom.wmAssetClear?.classList.add("is-hidden");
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
  }
}

function clearWatermarkAsset() {
  state.watermarkAsset = null;
  if (dom.wmFileInput) dom.wmFileInput.value = "";
  if (dom.wmAssetLabel) dom.wmAssetLabel.textContent = "图片水印素材（可选）";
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

async function selectFile(file) {
  const allowed = ["video/mp4", "video/quicktime", "video/webm", "video/x-matroska", "video/x-m4v",
    "image/png", "image/jpeg", "image/webp"];
  const extension = (file.name.split(".").pop() || "").toLowerCase();
  const isImage = ["png", "jpg", "jpeg", "webp"].includes(extension) || file.type.startsWith("image/");
  if (!allowed.includes(file.type) && !["mp4", "mov", "m4v", "webm", "mkv", "png", "jpg", "jpeg", "webp"].includes(extension)) {
    toast("请选择 MP4/MOV/M4V/WebM/MKV 视频，或 PNG/JPG/WEBP 图片水印素材。");
    return;
  }
  const sizeLimit = isImage ? 32 * 1024 * 1024 : 2 * 1024 * 1024 * 1024;
  if (file.size > sizeLimit) {
    toast(isImage ? "图片超过 32 MB，请缩小水印素材。" : "视频超过 2 GB，请先压缩再上传。");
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
  dom.fileMeta.textContent = `${formatSize(file.size / 1024 / 1024)} MB · 上传中…`;
  dom.dropTitle.textContent = "素材已就位";
  dom.dropHint.textContent = "点击可替换；视频将上传至 OBS";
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
  dom.fileMeta.textContent = `${formatSize(total / 1024 / 1024)} MB · 上传中…`;
  if (dom.fileRetry) dom.fileRetry.classList.add("is-hidden");

  try {
    const result = await uploadFileChunked(file);
    state.uploadId = result.upload_id;
    state.uploadedMedia = result;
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
    if (dom.fileRetry) dom.fileRetry.classList.add("is-hidden");

    // 更新媒体元数据
    if (result.duration_seconds && result.width && result.height) {
      const duration = formatDuration(result.duration_seconds);
      dom.sourceSpec.textContent = `${result.width}×${result.height} · ${duration}`;
    }

    toast(`视频已上传至 OBS：${formatSize(result.size_mb)} MB`);
  } catch (error) {
    console.error("upload failed", error);
    dom.fileMeta.textContent = `${formatSize(total / 1024 / 1024)} MB · 上传失败，点重试`;
    if (dom.fileRetry) dom.fileRetry.classList.remove("is-hidden");
    toast(error instanceof Error ? error.message : "视频上传失败，点重试按钮再试一次。");
    state.uploadId = null;
  }
}

function clearFile(event) {
  event.stopPropagation();
  resetTranscode();
  if (state.objectUrl) URL.revokeObjectURL(state.objectUrl);
  state.file = null;
  state.objectUrl = null;
  state.uploadId = null;
  state.uploadedMedia = null;
  dom.fileInput.value = "";
  if (dom.fileRetry) dom.fileRetry.classList.add("is-hidden");
  dom.fileCard.classList.add("is-hidden");
  dom.dropTitle.textContent = "拖入一段视频，或点击选择";
  dom.dropHint.textContent = "视频将上传至 OBS · 服务端 FFmpeg 转码 · 最大 2 GB";
  if (state.sample) applyMedia(state.sample);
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
      probe_status: sample.probe_status || "unknown",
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
      probe_status: state.uploadedMedia.probe_status || "unknown",
      upload_id: state.uploadId,
      // fix-2: 双保险，发给 /api/plans 的 media 自带 preview_url，服务端回传后自然不丢
      preview_url: state.objectUrl || state.uploadedMedia?.preview_url || null,
    };
  }


  // 回退到浏览器元数据
  await waitForMetadata(dom.sourceVideo);
  const video = dom.sourceVideo;
  const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : null;
  const extension = (state.file.name.split(".").pop() || "video").toLowerCase();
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
  const prompt = dom.prompt.value.trim();
  if (prompt.length < 2) {
    toast("先写一句具体需求，例如：压到 50MB，右下角加水印，截 3 帧。");
    dom.prompt.focus();
    return;
  }

  // 如果选了文件但还没上传成功
  if (state.file && !state.uploadId) {
    toast("视频还在上传中，请稍候再提交。");
    return;
  }

  setButtonLoading(true);
  setAgentStatus("THINKING", "is-running");
  dom.workspace.scrollIntoView({ behavior: reduceMotion ? "auto" : "smooth", block: "start" });
  showThinking();

  try {
    const media = await buildLocalMedia();
    const finalPrompt = promptWithWatermarkAsset(prompt);
    const startedAt = performance.now();
    const plan = await fetchJson("/api/plans", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt: finalPrompt, media }),
    });
    state.planElapsedMs = performance.now() - startedAt;
    state.job = plan;
    if (state.file) dom.fileMeta.textContent = `${formatSize(media.size_mb)} MB · 已上传至 OBS`;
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

async function bootstrapAccess() {
  const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
  const directToken = hash.get("token");
  if (directToken) {
    window.sessionStorage.setItem(ACCESS_KEY, directToken);
    toast("登录成功，本次链接 30 分钟内有效。");
    return;
  }
  const ticket = hash.get("access");
  if (!ticket) return;
  window.history.replaceState(null, "", window.location.pathname + window.location.search);
  try {
    const response = await fetch("/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ticket }),
    });
    if (!response.ok) {
      throw new Error("登录链接无效或已过期");
    }
    const data = await response.json();
    window.sessionStorage.setItem(ACCESS_KEY, data.token);
    toast("登录成功，本次标签页已获得临时访问权限。");
  } catch (error) {
    toast(error instanceof Error ? error.message : "登录链接无效或已过期");
  }
}

// 先绑定事件，再做 async 初始化 — 保证页面可交互
bindEvents();
setupTheme();
setupVideoPlayers();

async function init() {
  await bootstrapAccess();
  try {
    const health = await fetchJson("/api/health");
    if (health.llm_configured) {
      dom.statusOrb.classList.add("is-live");
      dom.systemStatus.textContent = `${health.llm_provider} 已配置 · 服务端 FFmpeg + OBS`;
      dom.engineName.textContent = `${health.llm_provider.toUpperCase()} / READY`;
      dom.engineModel.textContent = health.llm_model;
    } else {
      dom.statusOrb.classList.add("is-fallback");
      dom.systemStatus.textContent = "规则引擎 · 演示模式";
      dom.engineName.textContent = "RULES / DEMO";
      dom.engineModel.textContent = "配置 LLM_API_KEY 后启用大模型";
    }
  } catch (err) {
    console.error("health check failed", err);
    dom.statusOrb.classList.add("is-fallback");
    dom.systemStatus.textContent = "后端未连接";
  }

  // 主动检查口令：如果没有 access token，提前提示用户输入
  // 这样选文件上传时不会因为 401 失败
  try {
    const existing = window.sessionStorage.getItem(ACCESS_KEY);
    if (!existing) {
      const entered = window.prompt("请输入演示访问口令（上传和转码需要）");
      if (entered && entered.trim()) {
        window.sessionStorage.setItem(ACCESS_KEY, entered.trim());
      }
    }
  } catch {}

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
