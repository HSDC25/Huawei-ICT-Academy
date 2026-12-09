import { dom, element, formatDuration, formatSize, state } from "./core.js?v=20261205b";

const IMAGE_MEDIA_RE = /\.(png|jpe?g|webp|gif|bmp|avif)$/i;

/** 素材是不是图片：单图上传带 is_image，历史/回退数据按文件名或 codec 判断。 */
export function isImageMedia(media) {
  if (!media) return false;
  if (media.is_image === true) return true;
  return IMAGE_MEDIA_RE.test(String(media.filename || "")) || IMAGE_MEDIA_RE.test(String(media.codec || ""));
}

/**
 * 源/结果预览统一入口：图片走 <img>，视频走 <video>。
 *
 * 以前 applyMedia 把 preview_url 一律塞进 <video>，图片源在预览区就是一个纯黑框
 * （video 解不了静态图，只剩背景色），用户会以为上传失败。现在按类型分流，
 * 容器加 is-image 由 CSS 决定显示哪个元素（含隐藏 video 自定义控件条）。
 */
export function paintPreview(wrapper, video, image, url, isImage, alt) {
  if (!wrapper || !video || !image) return;
  wrapper.classList.toggle("is-image", Boolean(isImage));
  // 双保险：控制条由 player.js 注入，这里同时用 hidden 属性开关，
  // 即便拿到的还是旧 CSS（只有新 JS），图片模式下也不会残留视频进度条。
  wrapper.querySelectorAll(".lc-controls").forEach((el) => {
    el.hidden = Boolean(isImage);
  });
  if (isImage) {
    // 必须清掉 video 的 src：否则浏览器仍去解一张静态图，控制台刷 MEDIA_ELEMENT_ERROR
    if (video.getAttribute("src")) {
      video.removeAttribute("src");
      video.load();
    }
    image.classList.remove("is-hidden");
    image.src = url;
    image.alt = alt || "图片预览";
    return;
  }
  image.classList.add("is-hidden");
  image.removeAttribute("src");
  video.src = url;
  video.load();
}

export function applyMedia(media) {
  if (!media) return;
  const preview = media.preview_url || "/static/demo.mp4";
  const isImage = isImageMedia(media);
  const alt = `${media.filename || "素材"} 预览`;
  paintPreview(dom.sourcePreview, dom.sourceVideo, dom.sourceImage, preview, isImage, alt);
  paintPreview(dom.resultVideoWrap, dom.resultVideo, dom.resultImage, preview, isImage, alt);
  dom.sourceKind.textContent = media.kind === "sample" ? "示例素材" : "已上传素材";
  dom.sourceName.textContent = media.filename || "—";
  dom.sourceSize.textContent = media.size_mb ? `${formatSize(media.size_mb)} MB` : "—";
  if (media.width && media.height) {
    const duration = media.duration_seconds ? ` · ${formatDuration(media.duration_seconds)}` : "";
    dom.sourceSpec.textContent = `${media.width}×${media.height}${duration}`;
  } else if (isImage) {
    // 图片没有 video 元数据，尺寸由 <img> 的 load 事件补（见 main.js）
    dom.sourceSpec.textContent = "图片 · 尺寸待读取";
  } else {
    const _specParts = [];
    if (media.codec) _specParts.push(String(media.codec).toUpperCase());
    if (media.size_mb) _specParts.push(`${formatSize(media.size_mb)} MB`);
    if (media.duration_seconds) _specParts.push(formatDuration(media.duration_seconds));
    dom.sourceSpec.textContent = _specParts.length ? _specParts.join(" · ") : "规格元数据待探测";
  }
  if (dom.sourceHdr) {
    if (media.is_hdr === true) {
      dom.sourceHdr.textContent = media.hdr_type || "HDR";
      dom.sourceHdr.dataset.dynamicRange = "hdr";
      dom.sourceHdr.title = media.is_hdr_vivid
        ? "HDR Vivid：基础层 (BT.2020 + HLG) + 逐帧 CUVA 005.1 动态元数据。截图/重编码保留基础层，逐帧动态元数据不随静态图保留。"
        : (media.has_dynamic_metadata ? "检测到动态 HDR 元数据；静态图仅保留基础层。" : "");
    } else if (media.is_hdr === false) {
      dom.sourceHdr.textContent = "SDR";
      dom.sourceHdr.dataset.dynamicRange = "sdr";
    } else {
      dom.sourceHdr.textContent = "—";
      delete dom.sourceHdr.dataset.dynamicRange;
    }
  }
}

export function resetFrames() {
  state.frameUrls.forEach((url) => URL.revokeObjectURL(url));
  state.frameUrls = [];
  state.frames = [];
  if (state.framesZipUrl) {
    URL.revokeObjectURL(state.framesZipUrl);
    state.framesZipUrl = null;
  }
  if (dom.downloadFrames) {
    dom.downloadFrames.classList.add("is-hidden");
    dom.downloadFrames.removeAttribute("href");
  }
}

export async function waitForMetadata(video) {
  if (video.readyState >= 1) return true;
  return new Promise((resolve) => {
    const done = () => {
      cleanup();
      resolve(true);
    };
    const fail = () => {
      cleanup();
      resolve(false);
    };
    const cleanup = () => {
      video.removeEventListener("loadedmetadata", done);
      video.removeEventListener("error", fail);
      window.clearTimeout(timer);
    };
    const timer = window.setTimeout(fail, 2500);
    video.addEventListener("loadedmetadata", done, { once: true });
    video.addEventListener("error", fail, { once: true });
  });
}

function seekVideo(video, seconds) {
  return new Promise((resolve) => {
    const done = () => {
      cleanup();
      resolve(true);
    };
    const cleanup = () => {
      video.removeEventListener("seeked", done);
      window.clearTimeout(timer);
    };
    const timer = window.setTimeout(() => {
      cleanup();
      resolve(false);
    }, 1800);
    video.addEventListener("seeked", done, { once: true });
    try {
      video.currentTime = Math.max(0, seconds);
    } catch {
      cleanup();
      resolve(false);
    }
  });
}

const CRC32_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let index = 0; index < 256; index += 1) {
    let value = index;
    for (let bit = 0; bit < 8; bit += 1) {
      value = value & 1 ? 0xedb88320 ^ (value >>> 1) : value >>> 1;
    }
    table[index] = value >>> 0;
  }
  return table;
})();

function crc32(bytes) {
  let value = 0xffffffff;
  for (let index = 0; index < bytes.length; index += 1) {
    value = CRC32_TABLE[(value ^ bytes[index]) & 0xff] ^ (value >>> 8);
  }
  return (value ^ 0xffffffff) >>> 0;
}

function makeZip(files) {
  const encoder = new TextEncoder();
  const now = new Date();
  const dosTime = (now.getHours() << 11) | (now.getMinutes() << 5) | Math.floor(now.getSeconds() / 2);
  const dosDate = ((now.getFullYear() - 1980) << 9) | ((now.getMonth() + 1) << 5) | now.getDate();
  const chunks = [];
  const central = [];
  let offset = 0;

  files.forEach((file) => {
    const name = encoder.encode(file.name);
    const data = file.data;
    const crc = crc32(data);

    const local = new Uint8Array(30 + name.length);
    const localView = new DataView(local.buffer);
    localView.setUint32(0, 0x04034b50, true);
    localView.setUint16(4, 20, true);
    localView.setUint16(6, 0x0800, true);
    localView.setUint16(8, 0, true);
    localView.setUint16(10, dosTime, true);
    localView.setUint16(12, dosDate, true);
    localView.setUint32(14, crc, true);
    localView.setUint32(18, data.length, true);
    localView.setUint32(22, data.length, true);
    localView.setUint16(26, name.length, true);
    localView.setUint16(28, 0, true);
    local.set(name, 30);

    const header = new Uint8Array(46 + name.length);
    const headerView = new DataView(header.buffer);
    headerView.setUint32(0, 0x02014b50, true);
    headerView.setUint16(4, 20, true);
    headerView.setUint16(6, 20, true);
    headerView.setUint16(8, 0x0800, true);
    headerView.setUint16(10, 0, true);
    headerView.setUint16(12, dosTime, true);
    headerView.setUint16(14, dosDate, true);
    headerView.setUint32(16, crc, true);
    headerView.setUint32(20, data.length, true);
    headerView.setUint32(24, data.length, true);
    headerView.setUint16(28, name.length, true);
    headerView.setUint16(30, 0, true);
    headerView.setUint16(32, 0, true);
    headerView.setUint16(34, 0, true);
    headerView.setUint16(36, 0, true);
    headerView.setUint32(38, 0, true);
    headerView.setUint32(42, offset, true);
    header.set(name, 46);

    chunks.push(local, data);
    central.push(header);
    offset += local.length + data.length;
  });

  const centralSize = central.reduce((total, item) => total + item.length, 0);
  const end = new Uint8Array(22);
  const endView = new DataView(end.buffer);
  endView.setUint32(0, 0x06054b50, true);
  endView.setUint16(4, 0, true);
  endView.setUint16(6, 0, true);
  endView.setUint16(8, files.length, true);
  endView.setUint16(10, files.length, true);
  endView.setUint32(12, centralSize, true);
  endView.setUint32(16, offset, true);
  endView.setUint16(20, 0, true);

  return new Blob([...chunks, ...central, end], { type: "application/zip" });
}

export async function buildFramesZip(media) {
  if (!state.frames.length) return;
  const files = await Promise.all(
    state.frames.map(async (frame) => ({
      name: frame.name,
      data: new Uint8Array(await frame.blob.arrayBuffer()),
    })),
  );
  const zip = makeZip(files);
  if (state.framesZipUrl) URL.revokeObjectURL(state.framesZipUrl);
  state.framesZipUrl = URL.createObjectURL(zip);
  const stem = (media.filename || "bukaopu").replace(/\.[^.]+$/, "");
  dom.downloadFrames.href = state.framesZipUrl;
  dom.downloadFrames.setAttribute("download", `${stem}_covers.zip`);
  dom.downloadFrames.classList.remove("is-hidden");
}

export async function captureFrames(media, count, watermarked = false) {
  resetFrames();
  dom.shotGrid.replaceChildren();
  const frameCount = Math.max(0, Number(count || 0));
  if (!frameCount) {
    const empty = element("div", "shot-placeholder", "NO FRAME");
    empty.classList.add("is-wide");
    dom.shotGrid.append(empty);
    return;
  }
  // fix-5: HDR 源片浏览器端 canvas 不做 tone mapping，截帧会过曝泛白
  if (media.is_hdr) {
    const isVivid = media.is_hdr_vivid;
    const hdrNote = element("div", "shot-placeholder",
      isVivid ? "HDR Vivid 源片 · 逐帧截图保留 HLG 基础层" : "HDR 源片 · 截帧将在转码后由服务端 FFmpeg 生成");
    hdrNote.classList.add("is-wide");
    dom.shotGrid.append(hdrNote);
    dom.shotKind.textContent = isVivid ? "HDR Vivid 源片" : "HDR 源片";
    dom.shotNote.textContent = isVivid
      ? "HDR Vivid：截图输出 10-bit HDR (BT.2020 + HLG 基础层，CICP 9/18/9)；逐帧 CUVA 005.1 动态元数据为时间序列信号，静态图与重编码均不承载。"
      : "浏览器端 Canvas 不支持 HDR tone mapping，截帧将在转码后由服务端 FFmpeg 生成。";
    return;
  }

  const placeholders = Array.from({ length: frameCount }, (_, index) => {
    const placeholder = element("div", "shot-placeholder", `FRAME ${String(index + 1).padStart(2, "0")}`);
    dom.shotGrid.append(placeholder);
    return placeholder;
  });

  // fix-8: 用独立隐藏 video 元素截帧，避免在可见视频上 seek 导致画面抽动
  const video = document.createElement("video");
  video.src = dom.resultVideo.src;
  video.muted = true;
  video.crossOrigin = "anonymous";
  const ready = await waitForMetadata(video);
  if (!ready || !video.videoWidth) return;

  const duration = Number(media.duration_seconds || video.duration || 0);
  if (!duration) return;
  const canvas = document.createElement("canvas");
  canvas.width = 480;
  canvas.height = 300;
  const context = canvas.getContext("2d");
  if (!context) return;

  // 独立隐藏 video 元素，无需保存/恢复可见视频时间点
  for (let index = 0; index < frameCount; index += 1) {
    const point = duration * ((index + 1) / (frameCount + 1));
    const seeked = await seekVideo(video, point);
    if (!seeked) break;
    context.drawImage(video, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.86));
    if (!blob) break;
    const url = URL.createObjectURL(blob);
    state.frameUrls.push(url);
    state.frames.push({ name: `frame-${String(index + 1).padStart(2, "0")}.jpg`, blob });
    const image = document.createElement("img");
    image.src = url;
    image.alt = `第 ${index + 1} 帧预览`;
    placeholders[index].replaceWith(image);
  }
  // 独立 video 元素用完即弃，无需恢复时间点

  if (state.frames.length && watermarked) {
    dom.shotKind.textContent = "带水印产物截帧";
    await buildFramesZip(media);
    dom.shotNote.textContent = `已从带水印的转码产物截取 ${state.frames.length} 帧；ZIP 内含 JPG，可直接下载。`;
  } else if (state.frames.length) {
    dom.shotKind.textContent = "源片截帧";
    dom.shotNote.textContent = "这些帧由服务端 FFmpeg 截取，JPG 已存入 OBS。";
  }
}