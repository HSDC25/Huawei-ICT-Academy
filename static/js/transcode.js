import { dom, formatSize, state, toast } from "./core.js?v=20261213a";
import { fetchJson } from "./api.js?v=20261213a";
import { paintPreview } from "./media.js?v=20261213a";
import { syncResultEmpty } from "./onboarding.js?v=20261213a";
import { pickDownloadHref } from "./download-href.js?v=20261213a";

// 服务端 FFmpeg + OBS 模式：不再加载 ffmpeg.wasm
// 流程：调 /api/transcode → 服务端从 OBS 拉源文件 → FFmpeg 转码 → 结果传回 OBS → 返回下载链接

function syncTranscodeButton() {
  if (!dom.transcodeButton || state.transcoding) return;

  if (!state.transcodeStep) {
    dom.transcodeButton.disabled = true;
    return;
  }

  const done = dom.transcodePanel.classList.contains("is-done");
  const failed = dom.transcodePanel.classList.contains("is-error");

  dom.transcodeButton.disabled = false;
  if (done) {
    dom.transcodeButton.textContent = "重新转码";
  } else if (failed) {
    dom.transcodeButton.textContent = "重试转码";
  } else {
    dom.transcodeButton.textContent = "开始服务端转码";
  }
  if (!done && !failed) {
    dom.transcodeStatus.textContent = "就绪 / 点击开始服务端转码";
  }
}

function setTranscodeProgress(percent, message) {
  const value = Math.max(0, Math.min(100, Math.round(percent)));
  dom.transcodeMeter.style.width = `${value}%`;
  dom.transcodeProgress.setAttribute("aria-valuenow", String(value));
  if (message) dom.transcodeStatus.textContent = message;
}

// 精彩片段免责声明是动态插入到结果面板里的 <p>，不属于 index.html 的固定结构。
// resetTranscode() 和每次任务完成都必须清掉它，否则「先做精彩片段、再做普通转码」
// 时上一条免责声明会残留在结果页，看起来像转码任务也走了视觉模型。
function clearHighlightDisclaimer() {
  const stale = dom.transcodePanel?.querySelector(".transcode-disclaimer");
  if (stale) stale.remove();
}

export function resetTranscode() {
  if (state.outputUrl) {
    URL.revokeObjectURL(state.outputUrl);
    state.outputUrl = null;
  }
  state.transcodeStep = null;
  state.transcodeMedia = null;
  state.transcoding = false;
  dom.resultSection.classList.add("is-hidden");
  syncResultEmpty(false);
  dom.transcodePanel.classList.remove("is-running", "is-done", "is-error");
  dom.transcodeButton.disabled = true;
  dom.transcodeButton.textContent = "开始服务端转码";
  dom.transcodeMeter.style.width = "0%";
  dom.transcodeProgress.setAttribute("aria-valuenow", "0");
  dom.transcodeStatus.textContent = "待命 / 等待计划";
  dom.transcodeNote.textContent = "素材已上传至 OBS；点击转码后服务端 FFmpeg 处理，结果传回 OBS。";
  dom.transcodeTitle.textContent = "服务端 FFmpeg 转码";
  dom.downloadOutput.classList.add("is-hidden");
  dom.downloadOutput.removeAttribute("href");
  dom.simulationChip.classList.remove("is-success");
  dom.resultOverlay.classList.remove("is-success");
  dom.resultOverlayLabel.textContent = "服务端产物";
  dom.resultOverlayNote.textContent = "服务端转码 · 结果存入 OBS";
  // 清理图片预览：上一次可能是图片产物，只退出图片模式，不动 video 的 src
  // （此处 resultSection 已隐藏，重新 load demo.mp4 是白费一次请求）
  if (dom.resultVideoWrap && dom.resultImage) {
    dom.resultVideoWrap.classList.remove("is-image");
    dom.resultImage.classList.add("is-hidden");
    dom.resultImage.removeAttribute("src");
  }
  // 重置动态 label
  if (dom.downloadOutputText) dom.downloadOutputText.textContent = "下载文件";
  if (dom.metricCompressionLabel) dom.metricCompressionLabel.textContent = "转码输出";
  if (dom.metricSizesLabel) dom.metricSizesLabel.textContent = "源文件";
  if (dom.metricShotsLabel) dom.metricShotsLabel.textContent = "服务端截帧";
  dom.metricElapsedLabel.textContent = "计划生成";
  // 清理截帧
  dom.shotGrid.replaceChildren();
  if (dom.downloadFrames) {
    dom.downloadFrames.classList.add("is-hidden");
    dom.downloadFrames.removeAttribute("href");
  }
  // 清理上一次精彩片段任务留下的免责声明（见 clearHighlightDisclaimer 注释）
  clearHighlightDisclaimer();
  clearSkippedSteps();
}

// 请求过但没落地的步骤：必须显眼列出，不能只混在底部提示里。
// 2026-12-12 用户反馈「没生成说生成了」——服务端现在会记 skipped_steps / partial，
// 前端不展示就等于没修。
function clearSkippedSteps() {
  if (!dom.skippedBlock) return;
  dom.skippedBlock.classList.add("is-hidden");
  dom.skippedList.replaceChildren();
}

function renderSkippedSteps(result) {
  if (!dom.skippedBlock) return;
  const steps = Array.isArray(result.skipped_steps) ? result.skipped_steps : [];
  dom.skippedList.replaceChildren();
  if (!steps.length) {
    dom.skippedBlock.classList.add("is-hidden");
    return;
  }
  steps.forEach((item) => {
    const li = document.createElement("li");
    const name = document.createElement("strong");
    name.textContent = item.tool || "未命名步骤";
    const reason = document.createElement("span");
    reason.textContent = item.reason || "";
    li.append(name, reason);
    dom.skippedList.append(li);
  });
  dom.skippedBlock.classList.remove("is-hidden");
}

export function configureTranscode(plan, media) {
  const step = plan.pipeline.find((item) => item.tool.endsWith(".transcode"));
  // 任何可执行步骤都允许启动（转码、截帧、水印、裁剪、GIF、逐帧、缩放等）
  const hasExecutable = plan.pipeline.some((item) =>
    item.tool.endsWith(".transcode") ||
    item.tool.endsWith(".thumbnail") ||
    item.tool.endsWith(".watermark") ||
    item.tool === "media.clip" ||
    item.tool === "media.gif" ||
    item.tool === "media.frames" ||
    item.tool === "media.resize" ||
    item.tool === "media.highlight" ||
    item.tool === "media.audio"
  );
  state.transcodeStep = step || (hasExecutable ? plan.pipeline.find((item) => !item.tool.endsWith(".inspect") && !item.tool.endsWith(".report")) : null);
  state.transcodeMedia = media || null;
  dom.transcodePanel.classList.remove("is-running", "is-done", "is-error");

  if (!hasExecutable) {
    dom.transcodeButton.disabled = true;
    dom.transcodeTitle.textContent = "当前计划没有可执行步骤";
    dom.transcodeNote.textContent = "当前计划没有可执行步骤。";
    dom.transcodeStatus.textContent = "跳过 / 当前计划不含可执行步骤";
    return;
  }

  if (!step) {
    // 有可执行步骤但不是转码（如逐帧截图、GIF、裁剪等）
    const actionStep = state.transcodeStep;
    const actionName = actionStep ? actionStep.title || actionStep.tool : "媒体操作";
    dom.transcodeTitle.textContent = actionName;
    dom.transcodeNote.textContent = "点击开始执行，服务端 FFmpeg 处理后传回 OBS。";
    dom.transcodeStatus.textContent = "就绪 / 点击开始执行";
    syncTranscodeButton();
    return;
  }

  // fix-3: 从计划参数中提取完整目标，重点在「本次目标」而非「压缩」
  const params = step.params || {};
  const targetMb = Number(params.max_size_mb || 0);
  const resolution = params.resolution && params.resolution !== "source" ? params.resolution : null;
  const preset = params.preset || null;

  // 拼接目标摘要：本次目标 · 1080p · ≤ 50 MB（仅当用户明确提了体积才显示 MB）
  const targetParts = ["本次目标"];
  if (resolution) targetParts.push(resolution);
  if (preset && preset !== "custom") targetParts.push(preset);
  if (targetMb > 0) targetParts.push(`≤ ${formatSize(targetMb)} MB`);
  const targetLabel = targetParts.join(" · ");

  dom.transcodeTitle.textContent = targetLabel;
  dom.transcodeNote.textContent = `服务端 FFmpeg 从 OBS 拉取源文件，按上述目标转码后传回 OBS。`;

  syncTranscodeButton();
}

export function scheduleEnginePreload() {
  // 服务端模式不需要预加载引擎
  if (dom.localEngine) {
    dom.localEngine.dataset.state = "ready";
    dom.localEngineCopy.textContent = "服务端 FFmpeg · 就绪";
    dom.localEngineMeter.style.width = "100%";
  }
}

function _fmtDuration(sec) {
  sec = Math.max(0, Math.round(Number(sec) || 0));
  if (sec < 60) return `约 ${sec} 秒`;
  const m = Math.floor(sec / 60), s = sec % 60;
  if (m < 60) return `约 ${m} 分${s ? ` ${s} 秒` : ""}`;
  const h = Math.floor(m / 60), mm = m % 60;
  return `约 ${h} 小时${mm ? ` ${mm} 分` : ""}`;
}

// 需要用户确认的破坏性提示（当前用于透明图转 JPG）。
// 返回 "lossless"（自动改用 PNG/WebP）或 "jpg"（确认合成白底）。
// 动态弹窗标题要能被读屏软件念出来：<dialog> 没有可访问名称时，
// 屏幕阅读器只会报「对话框」，用户不知道这里要他确认什么。
let _dialogSeq = 0;

function showLossyWarningDialog(warnings, suggestedFormat) {
  return new Promise((resolve) => {
    const dlg = document.createElement("dialog");
    dlg.className = "access-dialog";
    const titleId = `lossyDialogTitle-${++_dialogSeq}`;
    dlg.setAttribute("aria-labelledby", titleId);
    dlg.innerHTML = `
      <form method="dialog" class="access-dialog-form">
        <h2 id="${titleId}">⚠ 会丢失透明背景</h2>
        <ul data-role="tips" style="margin:0;padding-left:18px;line-height:1.7;"></ul>
        <p style="opacity:.85;">JPG 输出不保留透明通道 (缺少 avifenc 时 AVIF 亦然)。推荐自动改用无损格式 (系统按源图选 PNG/WebP)，透明背景完整保留。</p>
        <div class="access-actions">
          <button type="button" data-act="lossless" class="download-button">改用无损格式 (自动 <span data-role="fmt"></span>)</button>
          <button type="button" data-act="ok" class="download-button">仍然转 JPG (合成白底)</button>
        </div>
      </form>`;
    const list = dlg.querySelector('[data-role="tips"]');
    for (const w of warnings || []) {
      const li = document.createElement("li");
      li.textContent = w.message || String(w);
      list.append(li);
    }
    // 服务端给的目标格式只走 textContent，不拼进 innerHTML
    dlg.querySelector('[data-role="fmt"]').textContent =
      String(suggestedFormat || "png").toUpperCase();
    document.body.append(dlg);
    const done = (val) => { try { dlg.close(); } catch (_) {} dlg.remove(); resolve(val); };
    dlg.querySelector('[data-act="lossless"]').addEventListener("click", () => done("lossless"));
    dlg.querySelector('[data-act="ok"]').addEventListener("click", () => done("jpg"));
    // Esc 等同"改用无损"，不再静默中止
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); done("lossless"); });
    dlg.showModal();
  });
}

// 重量级任务预估弹窗：让用户在高画质(慢)/标准/快速(低画质)之间选择，每档显示预估耗时。
function showEstimateDialog(est) {
  return new Promise((resolve) => {
    const dlg = document.createElement("dialog");
    dlg.className = "access-dialog";
    const opts = est.options;
    const defId = (opts.find((o) => o.id === "balanced") || opts[0]).id;
    const titleId = `estimateDialogTitle-${++_dialogSeq}`;
    dlg.setAttribute("aria-labelledby", titleId);

    const form = document.createElement("form");
    form.method = "dialog";
    form.className = "access-dialog-form";

    const heading = document.createElement("h2");
    heading.id = titleId;
    heading.textContent = "⏱ 这个操作可能耗时较长";

    const lead = document.createElement("p");
    lead.append("本次预计导出 ");
    const frames = document.createElement("b");
    frames.textContent = String(est.frames ?? "");
    lead.append(frames, " 帧。画质越高越慢，可按需选择：");

    const list = document.createElement("div");
    list.style.cssText = "display:grid;gap:8px;margin:2px 0 4px;";
    for (const o of opts) {
      const label = document.createElement("label");
      label.style.cssText = "display:flex;align-items:center;gap:10px;padding:10px 12px;border:1px solid var(--control-line,#3a3a3a);border-radius:12px;cursor:pointer;";
      const radio = document.createElement("input");
      radio.type = "radio";
      radio.name = "est-quality";
      radio.value = String(o.id);
      radio.checked = o.id === defId;
      const name = document.createElement("span");
      name.style.cssText = "flex:1;font-weight:600;";
      name.textContent = String(o.label ?? "");
      const cost = document.createElement("span");
      cost.style.cssText = "font-variant-numeric:tabular-nums;opacity:.85;";
      cost.textContent = _fmtDuration(o.est_seconds);
      label.append(radio, name, cost);
      list.append(label);
    }

    const actions = document.createElement("div");
    actions.className = "access-actions";
    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.dataset.act = "cancel";
    cancelBtn.className = "download-button";
    cancelBtn.textContent = "取消";
    const okBtn = document.createElement("button");
    okBtn.type = "button";
    okBtn.dataset.act = "ok";
    okBtn.className = "download-button";
    okBtn.textContent = "按此画质开始";
    actions.append(cancelBtn, okBtn);

    form.append(heading, lead, list, actions);
    dlg.append(form);
    document.body.append(dlg);
    const done = (val) => { try { dlg.close(); } catch (_) {} dlg.remove(); resolve(val); };
    cancelBtn.addEventListener("click", () => done(null));
    okBtn.addEventListener("click", () => {
      const sel = dlg.querySelector('input[name="est-quality"]:checked');
      done(sel ? sel.value : defId);
    });
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); done(null); });
    dlg.showModal();
  });
}

// 按产物实际扩展名给出准确下载文案：避免非 mp4 产物（.mov/.mkv/.mp3/.zip 等）误标“下载 MP4”。
function downloadLabelFor(filename, fallback) {
  const name = String(filename || "");
  const ext = (name.split(".").pop() || "").toLowerCase();
  if (/^(png|jpe?g|webp|gif|bmp|avif|jxl)$/.test(ext)) return "下载图片";
  if (/^(mp3|wav|aac|m4a|flac|ogg|opus)$/.test(ext)) return "下载音频";
  if (ext === "zip") return "下载压缩包";
  if (/^(mp4|mov|webm|mkv|m4v|avi|ts|flv)$/.test(ext)) return `下载 ${ext.toUpperCase()} 视频`;
  return fallback || "下载文件";
}

export async function runTranscode() {
  if (state.transcoding || !state.transcodeStep) return;
  const step = state.transcodeStep;
  const media = state.transcodeMedia || state.job?.media || {};
  const startedAt = performance.now();
  let completed = false;
  let chosenQuality = ""; // 预估弹窗所选画质档位（标准/快速…），随提交上送服务端

  // 每次提交都先清掉上一条任务（可能是精彩片段）插入的免责声明。
  // 直接点「重新转码」不会走 resetTranscode()，这里兜底。
  clearHighlightDisclaimer();
  clearSkippedSteps();

  // 重量级任务预估：逐帧导出等耗时长的操作，先弹窗让用户选画质档位（含预估时间）
  try {
    const estPlan = state.job?.plan;
    if (estPlan && Array.isArray(estPlan.pipeline)
        && estPlan.pipeline.some((s) => s.tool === "media.frames")) {
      const est = await fetchJson("/api/estimate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          plan: estPlan,
          upload_id: state.uploadId,
          media: {
            duration_seconds: media.duration_seconds,
            width: media.width, height: media.height, fps: media.fps,
          },
        }),
      });
      if (est && est.heavy && Array.isArray(est.options) && est.options.length) {
        const choice = await showEstimateDialog(est);
        if (!choice) return; // 用户取消：不提交
        chosenQuality = choice; // 提交时随 plan_id 一起上送，决定逐帧 JXL effort 档位
      }
    }
  } catch (e) {
    console.warn("estimate skipped", e);
  }

  state.transcoding = true;
  dom.transcodeButton.disabled = true;
  dom.transcodeButton.textContent = "转码中…";
  dom.transcodePanel.classList.remove("is-error", "is-done");
  dom.transcodePanel.classList.add("is-running");
  dom.transcodeProgress.setAttribute("aria-valuenow", "0");
  dom.transcodeMeter.style.width = "2%";
  dom.transcodeStatus.textContent = "准备 / 从 OBS 拉取源文件…";
  dom.localEngineCopy.textContent = "服务端 FFmpeg · 处理中…";

  try {
    // 需要 upload_id
    const uploadId = state.uploadId;
    if (!uploadId) {
      throw new Error("缺少 upload_id，请先上传素材。");
    }

    setTranscodeProgress(5, "下载 / 从 OBS 拉取源文件…");

    // 构建转码请求（只带 plan_id，计划本体在服务端）
    const transcodePayload = {
      upload_id: uploadId,
      filename: media.filename || "upload.mp4",
      // R-01/R-02：只传服务端签发的 plan_id，计划与原始 prompt 以服务端存档为准
      plan_id: state.job?.plan_id,
      // 画质档位单独上送（受控枚举）；R-01/R-02 不接受整份 plan
      ...(chosenQuality ? { frames_quality: chosenQuality } : {}),
      media: {
        duration_seconds: media.duration_seconds,
        width: media.width,
        height: media.height,
        size_mb: media.size_mb,
      },
    };

    setTranscodeProgress(15, "转码 / 服务端 FFmpeg 转码中，请稍候…");

    // 执行前预检：破坏性操作（透明图转 JPG）必须先确认，服务端也会二次拦截
    const preflight = await fetchJson("/api/transcode/preflight", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ upload_id: uploadId, plan_id: transcodePayload.plan_id }),
    });
    if (preflight && preflight.requires_confirmation) {
      const choice = await showLossyWarningDialog(
        preflight.warnings, preflight.suggested_format);
      if (choice === "lossless") {
        // 系统自动选 PNG/WebP，继续执行且保留透明背景
        transcodePayload.prefer_lossless = true;
        toast(`已自动改用 ${(preflight.suggested_format || "png").toUpperCase()} 输出，透明背景保留。`);
      } else {
        transcodePayload.confirm_warnings = true;
      }
    }

    // 提交异步转码任务，然后轮询状态（间隔/超时均取服务端实际返回值）
    const submission = await fetchJson("/api/transcode", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(transcodePayload),
    });

    const pollInterval = Math.max(500, Number(submission.poll_interval_ms) || 1500);
    const deadline = Date.now() +
      Math.max(60, Number(submission.expires_in) || 3600) * 1000;
    let result = null;
    let pollCount = 0;
    while (Date.now() < deadline) {
      await new Promise((resolve) => window.setTimeout(resolve, pollInterval));
      pollCount += 1;
      const jobStatus = await fetchJson(
        `/api/transcode/${submission.job_id}/status`,
      );
      const realProgress = Number(jobStatus.progress);
      const pct = Number.isFinite(realProgress) && realProgress > 0
        ? Math.max(1, Math.min(99, realProgress))
        : Math.min(85, 15 + pollCount * 3);
      setTranscodeProgress(
        pct,
        jobStatus.stage
          ? `转码 / ${jobStatus.stage} · ${pct.toFixed(0)}%`
          : `转码 / 服务端 FFmpeg 处理中… ${pct.toFixed(0)}%`,
      );
      if (jobStatus.status === "succeeded") {
        result = jobStatus.result;
        break;
      }
      if (jobStatus.status === "failed") {
        throw new Error(jobStatus.error || "服务端转码失败。");
      }
    }
    if (!result) {
      throw new Error("转码超时，请稍后重试。");
    }
    if (result.status === "failed") {
      throw new Error(result.error || "服务端转码失败。");
    }

    const elapsed = (performance.now() - startedAt) / 1000;
    const outputMb = result.output_size_mb || 0;
    const compression = result.compression_ratio || 0;
    const stem = (media.filename || "bukaopu-demo").replace(/\.[^.]+$/, "");
    const outputFilename = result.output_filename || `${stem}_bukaopu.mp4`;

    // 展示结果
    setTranscodeProgress(90, "回传 / 结果已传回 OBS，生成下载链接…");

    const downloadUrl = result.download_url;
    // 直链优先：带 attachment 的 OBS 签名链接浏览器会强制落盘，字节不必经过服务器
    // （/api/files/{token} 要先把整文件拉到服务器磁盘再转发，两跳）。票据只作兜底。
    const { href: downloadHref, needsNewTab } = pickDownloadHref(downloadUrl, result.file_url);
    if (downloadHref) {
      dom.downloadOutput.href = downloadHref;
      dom.downloadOutput.setAttribute("download", outputFilename);
      if (needsNewTab) dom.downloadOutput.target = "_blank";
      else dom.downloadOutput.removeAttribute("target");
      dom.downloadOutput.classList.remove("is-hidden");
    }

    // 展示截帧
    const frameUrls = result.frame_urls || [];
    const frameItems = Array.isArray(result.frames) && result.frames.length
      ? result.frames
      : frameUrls.map((url, i) => ({ name: url.split("/").pop() || `frame-${i + 1}`, url }));
    if (frameItems.length) {
      dom.shotGrid.replaceChildren();
      frameItems.forEach((fr, i) => {
        const link = document.createElement("a");
        link.className = "shot-item";
        link.target = "_blank";
        link.rel = "noopener";

        // 通用 <picture>：按可用格式构建 source，img 用最兼容格式兜底。
        //   count HDR  → jxl + avif      （AVIF 约 96.7% 支持）
        //   批量 HDR   → jxl + jpg       （JXL 支持有限，SDR JPEG 全浏览器兜底）
        //   SDR        → jpg / url
        // 浏览器选第一个它支持的 <source>；都不支持时显示 <img>。
        const sources = []; // [type, url]
        if (fr.jxl_url) sources.push(["image/jxl", fr.jxl_url]);
        if (fr.avif_url) sources.push(["image/avif", fr.avif_url]);
        if (fr.jpg_url) sources.push(["image/jpeg", fr.jpg_url]);
        const singleUrl = fr.url || fr.jpg_url || fr.avif_url || fr.jxl_url;
        const downloadUrl = fr.jxl_url || fr.avif_url || fr.jpg_url || fr.url;
        // 下载文件名：优先 HDR 原格式
        const dlName = fr.jxl_name || fr.avif_name || fr.jpg_name || fr.name || `frame-${i + 1}`;

        if (sources.length >= 1) {
          link.href = downloadUrl;
          link.download = dlName;
          const pic = document.createElement("picture");
          for (const [type, url] of sources) {
            const s = document.createElement("source");
            s.srcset = url;
            s.type = type;
            pic.append(s);
          }
          const img = document.createElement("img");
          // img 兜底取最兼容的：jpg > avif > jxl > 单帧 url
          img.src = fr.jpg_url || fr.avif_url || fr.jxl_url || singleUrl;
          img.alt = `第 ${i + 1} 帧封面`;
          img.loading = "lazy";
          pic.append(img);
          link.append(pic);
        } else if (singleUrl) {
          link.href = singleUrl;
          link.download = dlName;
          const img = document.createElement("img");
          img.src = singleUrl;
          img.alt = `第 ${i + 1} 帧封面`;
          img.loading = "lazy";
          link.append(img);
        }
        dom.shotGrid.append(link);
      });
      dom.shotKind.textContent = "服务端截取封面";
      const { href: zipHref, needsNewTab: zipNeedsNewTab } =
        pickDownloadHref(result.frames_zip_url, result.frames_zip_file_url);
      if (zipHref) {
        dom.downloadFrames.href = zipHref;
        dom.downloadFrames.setAttribute("download", "frames.zip");
        if (zipNeedsNewTab) dom.downloadFrames.target = "_blank";
        else dom.downloadFrames.removeAttribute("target");
        dom.downloadFrames.textContent = "下载全部封面 (ZIP)";
        dom.downloadFrames.classList.remove("is-hidden");
      }
      const totalFrames = result.screenshot_count || frameItems.length;
      dom.shotNote.textContent = totalFrames > frameItems.length
        ? `共 ${totalFrames} 帧，此处展示前 ${frameItems.length} 张预览，完整集请下载 ZIP。`
        : `已截取 ${frameItems.length} 帧，均可单帧或打包下载。`;
    }

    // ── 根据操作类型动态适配所有展示字段 ──
    const artifact = result.media_artifact || "";
    const planSteps = (state.job?.plan?.pipeline || []).map(s => s.tool);
    const isGif = artifact === "gif" || planSteps.includes("media.gif");
    const isFrames = artifact === "frames" || planSteps.includes("media.frames");
    const isResize = artifact === "resize" || planSteps.includes("media.resize");
    const isClip = planSteps.includes("media.clip");
    const isHighlight = planSteps.includes("media.highlight");
    // 单图源产物是图片：不能沿用默认分支的"下载 MP4"文案
    const isImageOutput = /\.(png|jpe?g|webp|avif)$/i.test(outputFilename || "");
    const isAudio = artifact === "audio" || planSteps.includes("media.audio");

    // 操作类型元数据：标签、按钮文案、overlay 文本
    const opMeta = isGif ? {
        label: "GIF 动图", verb: "生成", button: "重新生成 GIF",
        overlay: "GIF 产物", chip: "服务端 GIF 生成",
        compressionLabel: "GIF 体积", sizesLabel: "源视频 → GIF",
        shotsLabel: "GIF 帧数", dlText: "下载 GIF",
    } : isFrames ? {
        label: "逐帧图集", verb: "导出", button: "重新逐帧导出",
        overlay: "逐帧产物", chip: "服务端逐帧导出",
        compressionLabel: "图片总数", sizesLabel: "源视频 → 图集",
        shotsLabel: "已展示", dlText: "下载图集",
    } : isResize ? {
        label: "缩放图片", verb: "生成", button: "重新缩放",
        overlay: "图片产物", chip: "服务端图片缩放",
        compressionLabel: "输出尺寸", sizesLabel: "源帧 → 缩放",
        shotsLabel: "图片数", dlText: "下载图片",
    } : isAudio ? {
        label: "音频", verb: "提取", button: "重新提取音频",
        overlay: "音频产物", chip: "视频转音频",
        compressionLabel: "音频大小", sizesLabel: "源视频 → 音频",
        shotsLabel: "—", dlText: "下载音频",
    } : isImageOutput ? {
        label: "图片处理", verb: "处理", button: "重新处理图片",
        overlay: "图片产物", chip: "服务端图片处理",
        compressionLabel: "输出体积", sizesLabel: "源图 → 输出",
        shotsLabel: "输出图片", dlText: "下载图片",
    } : isClip ? {
        label: "裁剪片段", verb: "生成", button: "重新裁剪",
        overlay: "片段产物", chip: "服务端视频裁剪",
        compressionLabel: "裁剪输出", sizesLabel: "源视频 → 片段",
        shotsLabel: "截帧预览", dlText: "下载片段",
    } : isHighlight ? {
        label: "精彩片段", verb: "生成", button: "重新提取精彩片段",
        overlay: "精彩片段产物", chip: "服务端精彩片段提取",
        compressionLabel: "精彩片段输出", sizesLabel: "源视频 → 精彩片段",
        shotsLabel: "截帧预览", dlText: "下载精彩片段包",
    } : {
        label: "转码", verb: "转码", button: "重新转码",
        overlay: "服务端产物", chip: "服务端真实转码",
        compressionLabel: "转码输出", sizesLabel: "源文件",
        shotsLabel: "服务端截帧", dlText: "下载文件",
    };

    const elapsedSec = (result.elapsed_seconds || elapsed).toFixed(1);

    // 输出文件名
    dom.outputName.textContent = outputFilename;

    // 压缩/体积指标：不同类型显示不同内容
    if (isFrames) {
      const total = result.screenshot_count || frameItems.length;
      dom.metricCompression.textContent = `${total} 张`;
    } else if (isResize) {
      dom.metricCompression.textContent = `${result.output_width || 0}×${result.output_height || 0}`;
    } else if (isGif) {
      dom.metricCompression.textContent = formatSize(outputMb);
    } else {
      dom.metricCompression.textContent = compression >= 0
        ? `${compression.toFixed(1)}%`
        : `+${Math.abs(compression).toFixed(1)}%`;
    }
    dom.metricCompressionLabel.textContent = opMeta.compressionLabel;

    // 源 → 输出大小
    dom.metricSizes.textContent = `${formatSize(media.size_mb)} → ${formatSize(outputMb)}`;
    dom.metricSizesLabel.textContent = opMeta.sizesLabel;

    // 截帧数
    dom.metricShots.textContent = frameItems.length ? `${frameItems.length} 帧` : "—";
    dom.metricShotsLabel.textContent = opMeta.shotsLabel;

    // 耗时
    dom.metricElapsed.textContent = `${elapsedSec}s`;
    dom.metricElapsedLabel.textContent = `服务端${opMeta.verb}耗时`;

    // chip 和请求计数
    dom.simulationChip.textContent = opMeta.chip;
    dom.simulationChip.classList.add("is-success");
    dom.requestCount.textContent = "1 · 服务端 FFmpeg";

    // disclaimer
    const wmText = result.watermark_text;
    const wmStyle = String(result.watermark_style || "text").toLowerCase();
    const wmLabel = wmStyle === "invisible" ? "隐形水印 (护画质)"
      : wmStyle === "invisible_robust" ? "隐形水印 (抗压缩)"
      : wmStyle === "tiled" ? "全屏斜纹水印"
      : wmStyle === "image" ? "图片水印" : "文字水印";
    // 视频选了隐形水印时服务端会跳过（只支持图片），别在这里谎称"已叠加"
    const wmSkipped = (result.warnings || []).some((w) => String(w).includes("仅支持图片"));
    if (wmSkipped) {
      dom.disclaimer.textContent = `由服务端 FFmpeg ${opMeta.verb}；隐形水印仅支持图片，本次视频未叠加水印；结果已上传至 OBS；下载链接 1 小时内有效。`;
    } else {
      dom.disclaimer.textContent = wmText
        ? `由服务端 FFmpeg ${opMeta.verb}；已叠加"${wmText}"${wmLabel}；结果已上传至 OBS；下载链接 1 小时内有效。`
        : `由服务端 FFmpeg ${opMeta.verb}；结果已上传至 OBS；下载链接 1 小时内有效。`;
    }

    // overlay
    dom.resultOverlay.classList.add("is-success");
    dom.resultOverlayLabel.textContent = opMeta.overlay;
    dom.resultOverlayNote.textContent = `FFmpeg 已${opMeta.verb} ${formatSize(outputMb)} MB · 已存入 OBS`;

    // 下载按钮文案：只有真的叠加了水印、且主产物是视频时才叫"下载水印视频"。
    // 旧实现只看"逐帧 + 主产物是视频 + 有 ZIP"，纯逐帧任务的主产物一直是源视频，
    // 于是没要求水印的用户也会看到一个"下载水印视频"按钮，点开还是原片。
    if (dom.downloadOutputText) {
      const hasWatermark = Boolean(String(result.watermark_text || "").trim());
      const primaryIsVideo = /\.(mp4|mov|webm)$/i.test(outputFilename || "");
      const watermarkedPrimary = isFrames && hasWatermark && primaryIsVideo && Boolean(result.frames_zip_url);
      dom.downloadOutputText.textContent = watermarkedPrimary
        ? "下载水印视频"
        : downloadLabelFor(outputFilename, opMeta.dlText);
    }

    // 产物清单：主视频之外的可下载产物（逐帧 ZIP / GIF / 缩放图 / 精彩片段多段 / 报告）
    const artifactBox = document.getElementById("artifactLinks");
    if (artifactBox) {
      artifactBox.replaceChildren();
      const artifacts = Array.isArray(result.artifacts) ? result.artifacts : [];
      const seen = new Set();
      const labelMap = {
        bundle: "下载全部产物 ZIP",
        frames: "下载逐帧 ZIP",
        gif: "下载 GIF",
        resize: "下载缩放图",
        report: "下载处理报告",
      };
      artifacts.forEach((a) => {
        // 精彩片段已全部打进主产物 zip：清单里不再逐段列按钮，
        // 否则一段一个按钮，结果区被撑得很长（2026-11-30 用户要求简化）。
        if (isHighlight && a && a.kind === "highlight") return;
        // 直链优先、票据兜底。download_url 可能是空串（签名失败），那时只能靠
        // file_url —— 旧判据只看 download_url 会把这些产物整条过滤掉，按钮凭空消失。
        const { href, needsNewTab } = pickDownloadHref(a && a.download_url, a && a.file_url);
        if (!href || seen.has(href) || href === downloadUrl) return;
        seen.add(href);
        const link = document.createElement("a");
        link.className = "download-button";
        link.href = href;
        if (needsNewTab) {
          link.target = "_blank";
          link.rel = "noopener";
        }
        link.setAttribute("download", a.filename || "artifact");
        const icon = document.createElement("img");
        icon.className = "hmos";
        icon.src = "/static/icons/download.svg?v=20261212a";
        icon.alt = "";
        link.append(icon);
        const hlReason = a.kind === "highlight" && a.reason
          ? ` · ${String(a.reason).slice(0, 40)}` : "";
        const text = a.kind === "highlight" && typeof a.start === "number"
          ? `下载精彩片段 ${a.start.toFixed(1)}–${(a.end || 0).toFixed(1)}s${hlReason}`
          : (labelMap[a.kind] || `下载 ${a.filename || "产物"}`);
        link.append(document.createTextNode(" " + text));
        artifactBox.append(link);
      });
      if (result.frames_capped) {
        // 预算说明是"导出结果说明"，不是可下载产物：旧实现把它塞进按钮容器，
        // 长句和下载按钮挤在同一内联流里，才出现按钮区错行、文字压边的情况。
        const budget = result.frame_budget ? ` (${result.frame_budget})` : "";
        const shown = frameItems.length;
        const total = result.screenshot_count || shown;
        dom.shotNote.textContent =
          `共 ${total} 帧 (完整逐帧受资源预算限制${budget})，此处展示前 ${shown} 张，完整集请下载 ZIP。`;
      }
    }

    // 预览：只有主产物真的是视频才交给 <video>。
    // 逐帧任务的主产物是 ZIP，旧实现把 zip URL 直接设成 video.src，
    // 浏览器解码失败 → 结果区一直黑屏，看起来就是"转码完成后视频看不了"。
    const primaryIsVideoOut = /\.(mp4|mov|webm)$/i.test(outputFilename || "");
    const previewAsImage = isGif || isResize || isImageOutput;
    if (primaryIsVideoOut && downloadUrl) {
      paintPreview(dom.resultVideoWrap, dom.resultVideo, dom.resultImage, downloadUrl,
                   previewAsImage, `${opMeta.label} 预览`);
    } else if (previewAsImage && downloadUrl) {
      paintPreview(dom.resultVideoWrap, dom.resultVideo, dom.resultImage, downloadUrl,
                   true, `${opMeta.label} 预览`);
    } else if (isFrames && frameItems.length) {
      // 逐帧图集：用第一帧当预览图，既不依赖源素材签名 TTL，也不会误喂 ZIP
      const firstFrame = frameItems[0] || {};
      const firstFrameUrl = firstFrame.jpg_url || firstFrame.avif_url
        || firstFrame.jxl_url || firstFrame.url || "";
      if (firstFrameUrl) {
        paintPreview(dom.resultVideoWrap, dom.resultVideo, dom.resultImage, firstFrameUrl,
                     true, "逐帧图集 · 第 1 帧");
      }
    } else {
      // 其余非视频主产物（理论上不会走到）：保持源素材预览，不清空播放器
      const sourcePreview = state.uploadedMedia?.preview_url || state.objectUrl || "";
      if (sourcePreview) {
        paintPreview(dom.resultVideoWrap, dom.resultVideo, dom.resultImage, sourcePreview,
                     false, "源素材预览");
      }
    }

    // 截帧区域文案
    if (frameItems.length) {
      dom.shotKind.textContent = isFrames ? "逐帧导出结果" : (isGif ? "GIF 逐帧" : "服务端截取封面");
    }

    dom.transcodePanel.classList.remove("is-running");
    dom.transcodePanel.classList.add("is-done");
    dom.transcodeButton.textContent = opMeta.button;
    // 精彩片段：一段话说清「裁了几段 / 理由 / 已打包」，不再逐段铺按钮。
    // 非精彩片段维持原有文案。
    if (isHighlight) {
      const bundle = result.highlight_bundle || {};
      const segs = Array.isArray(result.highlight_segments) ? result.highlight_segments : [];
      const count = Number(bundle.segment_count || segs.length || 1);
      const reasons = segs
        .map((s) => (s && s.reason ? String(s.reason).trim() : ""))
        .filter(Boolean);
      const reasonText = reasons.length
        ? `理由：${reasons.map((r) => `「${r}」`).join("；")}；`
        : "理由由视觉模型按抽样帧判断；";
      dom.transcodeNote.textContent =
        `本次裁剪共 ${count} 段，${reasonText}已打包为压缩包 ${outputFilename}；`
        + "结果已存入 OBS，下载链接 1 小时内有效。";
    } else {
      dom.transcodeNote.textContent = `已${opMeta.verb} ${outputFilename}；结果已存入 OBS，下载链接 1 小时内有效。`;
    }
    // 精彩片段：固定免责声明（模型判断，不保证符合预期）
    if (isHighlight) {
      const stale = dom.transcodePanel.querySelector(".transcode-disclaimer");
      if (stale) stale.remove();
      const tip = document.createElement("p");
      tip.className = "transcode-disclaimer";
      const failed = result.highlight_generated === false;
      tip.textContent = failed
        ? "免责声明：本次未生成精彩片段 (视觉模型未识别出有效片段)，可调整描述或改用「裁剪片段」。"
        : "免责声明：精彩片段由视觉模型按抽样帧自动挑选，仅代表模型判断，不保证符合您的预期；"
          + "请在发布前自行复核。识别过程会上传抽样画面帧至模型服务。";
      dom.transcodeNote.after(tip);
      if (failed) dom.transcodeStatus.textContent = "提醒 / 未生成精彩片段";
    }
    setTranscodeProgress(100, `完成 / ${elapsedSec}s · ${formatSize(outputMb)} MB`);
    dom.localEngineCopy.textContent = `服务端 FFmpeg · 完成 · ${formatSize(outputMb)} MB`;
    dom.localEngineMeter.style.width = "100%";
    completed = true;
    renderSkippedSteps(result);
    if (result.partial) {
      const skippedCount = Array.isArray(result.skipped_steps) ? result.skipped_steps.length : 0;
      dom.transcodeStatus.textContent = `部分完成 / 有 ${skippedCount} 步没做成`;
      toast("部分完成：有些步骤没有执行，原因见「部分完成」列表。");
    }
    // 结果级警告（例如 PNG→JPG 透明区域合成白底）必须让用户看得到
    const resultWarnings = Array.isArray(result.warnings) ? result.warnings : [];
    if (resultWarnings.length) {
      dom.transcodeNote.textContent += ` 提示：${resultWarnings.join(" ")}`;
      toast(resultWarnings[0]);
    }
    toast(`服务端${opMeta.verb}完成：${formatSize(outputMb)} MB，已存入 OBS。`);
  } catch (error) {
    console.error("server transcode failed", error);
    dom.transcodePanel.classList.remove("is-running");
    dom.transcodePanel.classList.add("is-error");
    dom.transcodeStatus.textContent = `出错 / ${error instanceof Error ? error.message : "处理失败"}`;
    dom.transcodeButton.textContent = "重试";
    dom.localEngineCopy.textContent = "服务端 FFmpeg · 处理失败，可重试";
    toast("服务端处理失败，请查看错误信息。");
  } finally {
    state.transcoding = false;
    syncTranscodeButton();
    // button text already set by opMeta above
  }
}
