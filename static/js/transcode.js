import { dom, formatSize, state, toast } from "./core.js?v=20261115q";
import { fetchJson } from "./api.js?v=20261115q";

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
    dom.transcodeStatus.textContent = "READY / 点击开始服务端转码";
  }
}

function setTranscodeProgress(percent, message) {
  const value = Math.max(0, Math.min(100, Math.round(percent)));
  dom.transcodeMeter.style.width = `${value}%`;
  dom.transcodeProgress.setAttribute("aria-valuenow", String(value));
  if (message) dom.transcodeStatus.textContent = message;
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
  dom.transcodePanel.classList.remove("is-running", "is-done", "is-error");
  dom.transcodeButton.disabled = true;
  dom.transcodeButton.textContent = "开始服务端转码";
  dom.transcodeMeter.style.width = "0%";
  dom.transcodeProgress.setAttribute("aria-valuenow", "0");
  dom.transcodeStatus.textContent = "IDLE / 等待计划";
  dom.transcodeNote.textContent = "视频已上传至 OBS；点击转码后服务端 FFmpeg 处理，结果传回 OBS。";
  dom.transcodeTitle.textContent = "服务端 FFmpeg 转码";
  dom.downloadOutput.classList.add("is-hidden");
  dom.downloadOutput.removeAttribute("href");
  dom.simulationChip.classList.remove("is-success");
  dom.resultOverlay.classList.remove("is-success");
  dom.resultOverlayLabel.textContent = "SERVER OUTPUT";
  dom.resultOverlayNote.textContent = "服务端转码 · 结果存入 OBS";
  dom.metricElapsedLabel.textContent = "计划生成";
  // 清理截帧
  dom.shotGrid.replaceChildren();
  if (dom.downloadFrames) {
    dom.downloadFrames.classList.add("is-hidden");
    dom.downloadFrames.removeAttribute("href");
  }
}

export function configureTranscode(plan, media) {
  const step = plan.pipeline.find((item) => item.tool.endsWith(".transcode"));
  state.transcodeStep = step || null;
  state.transcodeMedia = media || null;
  dom.transcodePanel.classList.remove("is-running", "is-done", "is-error");

  if (!step) {
    dom.transcodeButton.disabled = true;
    dom.transcodeTitle.textContent = "当前计划没有转码步骤";
    dom.transcodeNote.textContent = "当前计划没有转码步骤。";
    dom.transcodeStatus.textContent = "SKIP / 当前计划不含转码";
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
    dom.localEngineCopy.textContent = "服务端 FFmpeg · READY";
    dom.localEngineMeter.style.width = "100%";
  }
}

export async function runTranscode() {
  if (state.transcoding || !state.transcodeStep) return;
  const step = state.transcodeStep;
  const media = state.transcodeMedia || state.job?.media || {};
  const startedAt = performance.now();
  let completed = false;

  state.transcoding = true;
  dom.transcodeButton.disabled = true;
  dom.transcodeButton.textContent = "转码中…";
  dom.transcodePanel.classList.remove("is-error", "is-done");
  dom.transcodePanel.classList.add("is-running");
  dom.transcodeProgress.setAttribute("aria-valuenow", "0");
  dom.transcodeMeter.style.width = "2%";
  dom.transcodeStatus.textContent = "PREPARE / 从 OBS 拉取源文件…";
  dom.localEngineCopy.textContent = "服务端 FFmpeg · 处理中…";

  try {
    // 需要 upload_id
    const uploadId = state.uploadId;
    if (!uploadId) {
      throw new Error("缺少 upload_id，请先上传视频。");
    }

    setTranscodeProgress(5, "DOWNLOAD / 从 OBS 拉取源文件…");

    // 构建转码请求
    const plan = state.job?.plan;
    const transcodePayload = {
      upload_id: uploadId,
      filename: media.filename || "upload.mp4",
      plan: plan,
      media: {
        duration_seconds: media.duration_seconds,
        width: media.width,
        height: media.height,
        size_mb: media.size_mb,
      },
    };

    setTranscodeProgress(15, "TRANSCODE / 服务端 FFmpeg 转码中，请稍候…");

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
          ? `TRANSCODE / ${jobStatus.stage} · ${pct.toFixed(0)}%`
          : `TRANSCODE / 服务端 FFmpeg 处理中… ${pct.toFixed(0)}%`,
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
    const stem = (media.filename || "yanlian-demo").replace(/\.[^.]+$/, "");
    const outputFilename = result.output_filename || `${stem}_yanlian.mp4`;

    // 展示结果
    setTranscodeProgress(90, "UPLOAD / 结果已传回 OBS，生成下载链接…");

    const downloadUrl = result.download_url;
    if (downloadUrl) {
      dom.downloadOutput.href = downloadUrl;
      dom.downloadOutput.setAttribute("download", outputFilename);
      dom.downloadOutput.target = "_blank";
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
      if (result.frames_zip_url) {
        dom.downloadFrames.href = result.frames_zip_url;
        dom.downloadFrames.setAttribute("download", "frames.zip");
        dom.downloadFrames.textContent = "下载全部封面 (ZIP)";
        dom.downloadFrames.classList.remove("is-hidden");
      }
      const totalFrames = result.screenshot_count || frameItems.length;
      dom.shotNote.textContent = totalFrames > frameItems.length
        ? `共 ${totalFrames} 帧，此处展示前 ${frameItems.length} 张预览，完整集请下载 ZIP。`
        : `已截取 ${frameItems.length} 帧，均可单帧或打包下载。`;
    }

    dom.outputName.textContent = outputFilename;
    dom.metricCompression.textContent = compression >= 0
      ? `${compression.toFixed(1)}%`
      : `+${Math.abs(compression).toFixed(1)}%`;
    dom.metricSizes.textContent = `${formatSize(media.size_mb)} → ${formatSize(outputMb)}`;
    dom.metricElapsed.textContent = `${(result.elapsed_seconds || elapsed).toFixed(1)}s`;
    dom.metricElapsedLabel.textContent = "服务端转码耗时";
    dom.simulationChip.textContent = "服务端真实转码";
    dom.simulationChip.classList.add("is-success");
    dom.requestCount.textContent = "1 · 服务端 FFmpeg";
    dom.disclaimer.textContent = result.watermark_text
      ? `由服务端 FFmpeg 生成；已叠加"${result.watermark_text}"文字水印；结果已上传至 OBS；下载链接 1 小时内有效。`
      : "由服务端 FFmpeg 生成；结果已上传至 OBS；下载链接 1 小时内有效。";
    dom.resultOverlay.classList.add("is-success");
    dom.resultOverlayLabel.textContent = "SERVER OUTPUT";
    dom.resultOverlayNote.textContent = `FFmpeg 已生成 ${formatSize(outputMb)} MB · 已存入 OBS`;

    // 如果有预览 URL，设置结果视频
    if (downloadUrl) {
      dom.resultVideo.src = downloadUrl;
      dom.resultVideo.load();
    }

    dom.transcodePanel.classList.remove("is-running");
    dom.transcodePanel.classList.add("is-done");
    dom.transcodeButton.textContent = "重新转码";
    dom.transcodeNote.textContent = `已生成 ${outputFilename}；结果已存入 OBS，下载链接 1 小时内有效。`;
    setTranscodeProgress(100, `DONE / ${(result.elapsed_seconds || elapsed).toFixed(1)}s · ${formatSize(outputMb)} MB`);
    dom.localEngineCopy.textContent = `服务端 FFmpeg · DONE · ${formatSize(outputMb)} MB`;
    dom.localEngineMeter.style.width = "100%";
    completed = true;
    toast(`服务端转码完成：${formatSize(outputMb)} MB，已存入 OBS。`);
  } catch (error) {
    console.error("server transcode failed", error);
    dom.transcodePanel.classList.remove("is-running");
    dom.transcodePanel.classList.add("is-error");
    dom.transcodeStatus.textContent = `ERROR / ${error instanceof Error ? error.message : "转码失败"}`;
    dom.transcodeButton.textContent = "重试转码";
    dom.localEngineCopy.textContent = "服务端 FFmpeg · 转码失败，可重试";
    toast("服务端转码失败，请查看错误信息。");
  } finally {
    state.transcoding = false;
    syncTranscodeButton();
    if (completed) dom.transcodeButton.textContent = "重新转码";
  }
}
