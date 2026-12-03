import { dom, element, formatClock, lineIcon, toast } from "./core.js?v=20261203a";

export function setupVideoPlayer(video) {
  const shell = video.parentElement;
  if (!shell || shell.querySelector(".lc-controls")) return;
  shell.classList.add("video-player");
  video.removeAttribute("controls");

  const controls = element("div", "lc-controls");
  const play = element("button", "lc-button lc-play");
  play.type = "button";
  play.setAttribute("aria-label", "播放");
  play.append(element("span", "lc-play-icon"));

  const track = element("div", "lc-track");
  track.tabIndex = 0;
  track.setAttribute("role", "slider");
  track.setAttribute("aria-label", "播放进度");
  track.setAttribute("aria-valuemin", "0");
  track.setAttribute("aria-valuemax", "100");
  track.setAttribute("aria-valuenow", "0");
  track.append(
    element("span", "lc-rail"),
    element("span", "lc-progress"),
    element("span", "lc-thumb"),
  );

  const time = element("span", "lc-time");
  const current = element("span", "lc-current", "0:00");
  const durationLabel = element("span", "lc-duration", "0:00");
  time.append(current, element("span", "lc-sep", "/"), durationLabel);

  const full = element("button", "lc-button lc-full");
  full.type = "button";
  full.setAttribute("aria-label", "全屏播放");
  full.title = "全屏";
  full.append(lineIcon("M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5"));

  controls.append(play, track, time, full);
  shell.append(controls);

  let idleTimer = null;

  const hideControls = () => {
    if (video.paused || video.ended) return;
    shell.classList.add("is-idle");
  };

  const showControls = () => {
    shell.classList.remove("is-idle");
    window.clearTimeout(idleTimer);
    if (!video.paused && !video.ended) {
      idleTimer = window.setTimeout(hideControls, 2600);
    }
  };

  const syncPlayState = () => {
    const playing = !video.paused && !video.ended;
    play.classList.toggle("is-playing", playing);
    play.setAttribute("aria-label", playing ? "暂停" : "播放");
    shell.classList.toggle("is-playing", playing);
  };

  const refreshTime = () => {
    const total = Number.isFinite(video.duration) ? video.duration : 0;
    const position = Number.isFinite(video.currentTime) ? video.currentTime : 0;
    const percent = total > 0 ? Math.min(100, Math.max(0, (position / total) * 100)) : 0;
    current.textContent = formatClock(position);
    durationLabel.textContent = formatClock(total);
    track.style.setProperty("--progress", `${percent}%`);
    track.setAttribute("aria-valuenow", String(Math.round(percent)));
    track.setAttribute("aria-valuetext", `${formatClock(position)} / ${formatClock(total)}`);
  };

  const seekTo = (seconds) => {
    if (!Number.isFinite(video.duration) || video.duration <= 0) return;
    video.currentTime = Math.min(video.duration, Math.max(0, seconds));
  };

  const seekFromPointer = (event) => {
    const rect = track.getBoundingClientRect();
    if (!rect.width) return;
    const ratio = Math.min(1, Math.max(0, (event.clientX - rect.left) / rect.width));
    seekTo(ratio * (video.duration || 0));
  };

  play.addEventListener("click", () => {
    if (video.paused || video.ended) {
      video.play().catch(() => toast("请再点一次以播放。"));
    } else {
      video.pause();
    }
  });

  video.addEventListener("click", () => {
    if (video.paused || video.ended) {
      video.play().catch(() => toast("请再点一次以播放。"));
    } else {
      video.pause();
    }
    showControls();
  });

  track.addEventListener("pointerdown", (event) => {
    track.setPointerCapture(event.pointerId);
    seekFromPointer(event);
    showControls();
  });
  track.addEventListener("pointermove", (event) => {
    if (track.hasPointerCapture(event.pointerId)) seekFromPointer(event);
  });
  track.addEventListener("pointerup", (event) => {
    if (track.hasPointerCapture(event.pointerId)) track.releasePointerCapture(event.pointerId);
  });
  track.addEventListener("keydown", (event) => {
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      seekTo(video.currentTime - 5);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      seekTo(video.currentTime + 5);
    } else if (event.key === "Home") {
      event.preventDefault();
      seekTo(0);
    } else if (event.key === "End") {
      event.preventDefault();
      seekTo(video.duration || 0);
    }
  });

  full.addEventListener("click", async () => {
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      } else {
        await shell.requestFullscreen();
      }
    } catch {
      toast("当前设备不支持全屏播放。");
    }
  });

  video.addEventListener("play", () => {
    syncPlayState();
    showControls();
  });
  video.addEventListener("pause", () => {
    syncPlayState();
    showControls();
  });
  video.addEventListener("ended", () => {
    syncPlayState();
    showControls();
  });
  video.addEventListener("timeupdate", refreshTime);
  video.addEventListener("durationchange", refreshTime);
  video.addEventListener("loadedmetadata", refreshTime);
  video.addEventListener("seeking", refreshTime);
  video.addEventListener("seeked", refreshTime);

  shell.addEventListener("pointermove", showControls);
  shell.addEventListener("pointerleave", hideControls);
  shell.addEventListener("focusin", showControls);
  shell.addEventListener("focusout", (event) => {
    if (!shell.contains(event.relatedTarget)) hideControls();
  });

  syncPlayState();
  refreshTime();
}

export function setupVideoPlayers() {
  [dom.sourceVideo, dom.resultVideo].forEach(setupVideoPlayer);
}