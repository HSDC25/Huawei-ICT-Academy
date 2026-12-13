import { dom, element, formatSize, reduceMotion, scrollSettled, state, wait } from "./core.js?v=20261212a";
import { applyMedia, captureFrames } from "./media.js?v=20261212a";
import { configureTranscode, resetTranscode } from "./transcode.js?v=20261212a";
import { syncResultEmpty } from "./onboarding.js?v=20261212a";
import { keepOutputLabel } from "./media-kind.js?v=20261212a";

export function showThinking() {
  dom.planBrief.classList.add("is-hidden");
  dom.timeline.replaceChildren();
  const box = element("div", "thinking");
  for (let index = 0; index < 4; index += 1) {
    box.append(element("div", "thinking-line"));
  }
  dom.timeline.append(box);
  dom.timelineFooter.textContent = "服务端 / 正在读取素材并生成计划";
  dom.confidenceBar.value = 0;
  dom.confidenceValue.textContent = "—";
}

export function showError(message) {
  dom.timeline.replaceChildren();
  const box = element("div", "run-error");
  box.append(element("p", "micro-label", "执行失败"));
  box.append(element("h3", "", "这次没有跑起来"));
  box.append(element("p", "", message));
  dom.timeline.append(box);
  dom.timelineFooter.textContent = "出错 / 未产生任务计划";
}

export async function renderRun(job) {
  state.job = job;
  const plan = job.plan;
  const planner = job.planner;
  const planId = job.plan_id || job.job_id;
  // fix-1: 确保计划渲染后源视频仍显示用户上传的视频，不回退到 demo.mp4
  if (state.uploadedMedia?.preview_url) {
    job.media.preview_url = state.uploadedMedia.preview_url;
  } else if (state.objectUrl) {
    job.media.preview_url = state.objectUrl;
  }
  applyMedia(job.media);

  dom.planBrief.classList.remove("is-hidden");
  dom.planTitle.textContent = plan.title;
  dom.planSummary.textContent = plan.summary;
  dom.jobIdentity.textContent = `JOB ${String(planId).toUpperCase()} · ${new Date(job.created_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })}`;
  dom.plannerMode.textContent = `${planner.label} · ${planner.mode.toUpperCase()}`;
  dom.plannerMode.classList.toggle("is-llm", planner.mode === "llm");
  dom.plannerMode.classList.toggle("is-fallback", planner.mode === "fallback");
  setAgentStatus("执行中", "is-running");

  const confidencePercent = Math.round(plan.confidence * 100);
  dom.confidenceValue.textContent = `${confidencePercent}%`;
  dom.confidenceBar.value = confidencePercent;

  renderWarnings(plan.warnings);
  renderUnsupported(plan.unsupported);
  dom.mpcJson.textContent = JSON.stringify(plan, null, 2);
  dom.requestBlock.open = false;

  dom.emptyTimeline?.remove();
  dom.timeline.replaceChildren();

  const stageViews = plan.pipeline.map((stage, index) => {
    const item = element("div", "timeline-item");
    const marker = element("span", "stage-marker", String(index + 1).padStart(2, "0"));
    const card = element("div", "stage-card");
    const topline = element("div", "stage-topline");
    const titleGroup = element("div");
    titleGroup.append(element("strong", "", stage.title));
    titleGroup.append(element("span", "stage-tool", stage.tool.toUpperCase()));
    const stateLabel = element("span", "stage-state", "排队中");
    topline.append(titleGroup, stateLabel);
    const detail = element("p", "stage-detail", stage.description);
    card.append(topline, detail);

    if (stage.params && Object.keys(stage.params).length) {
      const details = element("details", "stage-params");
      details.append(element("summary", "", "查看参数"));
      details.append(element("pre", "", JSON.stringify(stage.params, null, 2)));
      card.append(details);
    }

    item.append(marker, card);
    dom.timeline.append(item);
    return { item, stateLabel, detail };
  });

  dom.timelineFooter.textContent = `已收到计划 / 共 ${stageViews.length} 步`;
  await wait(260);

  for (let index = 0; index < stageViews.length; index += 1) {
    const view = stageViews[index];
    const stage = plan.pipeline[index];
    view.item.classList.add("is-visible", "is-active");
    view.stateLabel.textContent = "就绪";
    view.detail.classList.add("is-running");
    dom.timelineFooter.textContent = `第 ${String(index + 1).padStart(2, "0")} 步 / ${stage.tool.toUpperCase()}`;
    await wait(400);
    view.detail.classList.remove("is-running");
    view.item.classList.remove("is-active");
    view.item.classList.add("is-succeeded");
    view.stateLabel.textContent = "完成";
  }

  setAgentStatus("已完成", null);
  dom.timelineFooter.textContent = `计划就绪 / 共 ${plan.pipeline.length} 步`;
  renderResult(job);
}

function renderUnsupported(items) {
  const list = Array.isArray(items) ? items : [];
  if (!dom.unsupportedList) return;
  dom.unsupportedList.replaceChildren();
  if (!list.length) {
    dom.unsupportedBlock.classList.add("is-hidden");
    dom.unsupportedCount.textContent = "0";
    return;
  }
  dom.unsupportedBlock.classList.remove("is-hidden");
  dom.unsupportedCount.textContent = String(list.length);
  list.forEach((item) => {
    const li = element("li");
    li.append(element("strong", "", item.name || "未命名诉求"));
    if (item.requested) li.append(element("code", "", item.requested));
    li.append(element("span", "", item.reason || ""));
    dom.unsupportedList.append(li);
  });
}

function renderWarnings(warnings) {
  dom.warningList.replaceChildren();
  if (!warnings || !warnings.length) {
    dom.warningBlock.classList.add("is-hidden");
    dom.warningCount.textContent = "0";
    return;
  }
  dom.warningBlock.classList.remove("is-hidden");
  dom.warningCount.textContent = String(warnings.length);
  warnings.forEach((warning) => dom.warningList.append(element("li", "", warning)));
}

async function renderResult(job) {
  const plan = job.plan;
  const planId = job.plan_id || job.job_id;
  const media = job.media;
  const thumbnailStep = plan.pipeline.find((step) => step.tool.endsWith(".thumbnail"));
  const transcodeStep = plan.pipeline.find((step) => step.tool.endsWith(".transcode"));
  const gifStep = plan.pipeline.find((step) => step.tool === "media.gif");
  const framesStep = plan.pipeline.find((step) => step.tool === "media.frames");
  const resizeStep = plan.pipeline.find((step) => step.tool === "media.resize");
  const clipStep = plan.pipeline.find((step) => step.tool === "media.clip");
  const highlightStep = plan.pipeline.find((step) => step.tool === "media.highlight");
  const audioStep = plan.pipeline.find((step) => step.tool === "media.audio");
  // 截帧数：thumbnail 或 media.frames 都算
  const shotCount = Number(thumbnailStep?.params?.count || framesStep?.params?.count || 0);
  const targetMb = transcodeStep?.params?.max_size_mb;
  const elapsedSeconds = state.planElapsedMs ? state.planElapsedMs / 1000 : null;

  // 按操作类型设定计划阶段的标签
  const hasMediaOp = gifStep || framesStep || resizeStep || clipStep || highlightStep || audioStep;
  const opLabel = transcodeStep ? "待转码"
    : gifStep ? "待生成 GIF"
    : framesStep ? "待逐帧导出"
    : resizeStep ? "待缩放图片"
    : clipStep ? "待裁剪视频"
    : highlightStep ? "待提取精彩片段"
    : audioStep ? "待提取音频"
    : "保持原码率";
  const outputLabel = transcodeStep ? "待服务端转码"
    : gifStep ? "待生成 GIF 动图"
    : framesStep ? "待逐帧导出图片"
    : resizeStep ? "待缩放输出图片"
    : clipStep ? "待裁剪输出片段"
    : highlightStep ? "待提取精彩片段"
    : audioStep ? "待提取音频文件"
    : keepOutputLabel(state.mediaKind);

  dom.resultSection.classList.remove("is-hidden");
  syncResultEmpty(true);

  dom.metricCompression.textContent = opLabel;
  dom.metricSizes.textContent = `${formatSize(media.size_mb)} MB`;
  dom.metricShots.textContent = String(shotCount);
  dom.metricElapsed.textContent = elapsedSeconds !== null ? `${elapsedSeconds.toFixed(1)}s` : "—";
  dom.resultJobId.textContent = `PLAN ${String(planId).slice(0, 12).toUpperCase()}`;
  dom.reportJobSuffix.textContent = String(planId).slice(-3).toUpperCase();
  dom.reportTitle.textContent = plan.title;
  dom.reportSummary.textContent = plan.summary;
  dom.outputName.textContent = outputLabel;
  // fix-3: 统一措辞，展示完整目标摘要，不默认带 MB
  {
    const _params = transcodeStep?.params || {};
    const _res = _params.resolution && _params.resolution !== "source" ? _params.resolution : null;
    const _mb = Number(_params.max_size_mb || 0);
    if (transcodeStep) {
      const _parts = [];
      if (_res) _parts.push(_res);
      if (_mb > 0) _parts.push(`≤ ${formatSize(_mb)} MB`);
      dom.targetSize.textContent = _parts.length ? _parts.join(" · ") : "保持原体积";
    } else {
      dom.targetSize.textContent = "保持原体积";
    }
  }
  dom.reportEngine.textContent = job.planner.mode === "llm" ? `${job.planner.model} · LLM` : "规则计划 v1";
  dom.requestCount.textContent = (transcodeStep || hasMediaOp) ? "0 · 待执行" : "未安排转码";
  dom.disclaimer.textContent = job.note || "素材已上传至 OBS，点击转码后服务端 FFmpeg 处理。";
  dom.simulationChip.textContent = "服务端计划";
  dom.downloadPlan.href = job.plan_download_url || `/api/plans/${planId}/plan`;
  dom.downloadPlan.setAttribute("download", `bukaopu-plan-${planId}.json`);

  configureTranscode(plan, media);

  if (job.planner.reason) {
    dom.plannerMode.title = job.planner.reason;
  }

  // 顺序很重要：captureFrames 内部会反复 seek + drawImage + toBlob（主线程重活），
  // 与平滑滚动并行时会把动画卡成一段一段。先发起滚动，落定后再截帧。
  dom.resultSection.scrollIntoView({
    behavior: reduceMotion ? "auto" : "smooth",
    block: "start",
  });
  scrollSettled()
    .then(() => captureFrames(media, shotCount))
    .catch((err) => console.warn("captureFrames failed", err));
}

export function setAgentStatus(label, tone) {
  dom.agentStatus.classList.remove("is-running", "is-fallback");
  if (tone) dom.agentStatus.classList.add(tone);
  dom.agentStatus.lastElementChild.textContent = label;
}
