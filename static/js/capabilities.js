// 功能支持对照表：由 /api/capabilities 下发，前端不再自己写死一份能力清单。
//
// 2026-12-12 用户反馈「似乎没有一份完整的功能支持对照表」。此前页面只有一排写死的
// 能力标签（还把「视频指纹」标成"下一阶段"，而后端口径是明确不做），与实际能力边界
// 各说各话。现在同一份数据三处消费：/api/capabilities、docs/FEATURE_SUPPORT.md、这里。
//
// 2027-01-01：能力速览与完整表此前分散在两块（详情折叠 + 边界 chips），同一批数据
// 渲染两遍且没有搜索。现在合并为「功能支持对照表」一块：搜索 + 状态筛选同时作用于
// 速览 chips 与「完整说明」表格，计数与空状态由同一份过滤结果驱动。

import { element } from "./core.js?v=20270101b";

const STATUS_CLASS = {
  supported: "is-ready",
  conditional: "is-conditional",
  unsupported: "is-off",
};

const STATUS_ORDER = ["supported", "conditional", "unsupported"];
const SOURCE_LABELS = { video: "视频", image: "图片", any: "通用" };

function statusLabel(status, labels) {
  return labels?.[status] || status;
}

function sourceLabel(cap) {
  return SOURCE_LABELS[cap.source] || cap.source || "";
}

function renderChip(cap, labels) {
  const chip = element("span", `capability ${STATUS_CLASS[cap.status] || ""}`);
  chip.append(document.createTextNode(cap.name + " "));
  chip.append(element("small", "", statusLabel(cap.status, labels)));
  if (cap.status !== "supported") chip.title = cap.reason || cap.detail;
  return chip;
}

function renderTable(caps, labels) {
  const table = element("table", "capability-table");
  const thead = element("thead");
  const headRow = element("tr");
  for (const title of ["能力", "源类型", "状态", "说明"]) {
    headRow.append(element("th", "", title));
  }
  thead.append(headRow);
  table.append(thead);

  const tbody = element("tbody");
  for (const cap of caps) {
    const row = element("tr", STATUS_CLASS[cap.status] || "");
    row.append(element("td", "", cap.name));
    row.append(element("td", "", sourceLabel(cap)));
    row.append(element("td", "", statusLabel(cap.status, labels)));
    const detail = element("td");
    if (cap.detail) detail.append(document.createTextNode(cap.detail));
    if (cap.detail && cap.reason) detail.append(document.createTextNode(" "));
    if (cap.reason) {
      const limit = element("strong", "", cap.status === "unsupported" ? "原因：" : "限制：");
      detail.append(limit, document.createTextNode(cap.reason));
    }
    row.append(detail);
    tbody.append(row);
  }
  table.append(tbody);
  return table;
}

function renderCategories(caps, labels) {
  const wrap = element("div", "capability-groups");
  const categories = [];
  for (const cap of caps) {
    if (!categories.includes(cap.category)) categories.push(cap.category);
  }
  for (const category of categories) {
    const group = element("section", "capability-group");
    group.append(element("h3", "", category));
    group.append(renderTable(caps.filter((cap) => cap.category === category), labels));
    wrap.append(group);
  }
  return wrap;
}

function matchesCapability(cap, state) {
  if (state.status !== "all" && cap.status !== state.status) return false;
  const words = state.query.trim().toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const haystack = [cap.name, cap.category, cap.detail, cap.reason, sourceLabel(cap)]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return words.every((word) => haystack.includes(word));
}

export async function setupCapabilityMatrix() {
  const chipBox = document.getElementById("capabilityList");
  const tableBox = document.getElementById("capabilityMatrix");
  const searchInput = document.getElementById("capabilitySearch");
  const filterBox = document.getElementById("capabilityFilters");
  const countEl = document.getElementById("capabilityCount");
  const emptyEl = document.getElementById("capabilityEmpty");
  if (!chipBox && !tableBox) return;

  let payload;
  try {
    const resp = await fetch("/api/capabilities", { headers: { Accept: "application/json" } });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    payload = await resp.json();
  } catch (error) {
    console.warn("capability matrix unavailable", error);
    const fallback = "能力清单暂时取不到，请稍后刷新页面。";
    if (chipBox) chipBox.replaceChildren(element("p", "capability-fallback", fallback));
    if (tableBox) tableBox.replaceChildren(element("p", "capability-fallback", fallback));
    if (countEl) countEl.textContent = "";
    if (emptyEl) emptyEl.hidden = true;
    if (filterBox) filterBox.replaceChildren();
    return;
  }

  const caps = Array.isArray(payload.capabilities) ? payload.capabilities : [];
  const labels = payload.status_labels || {};
  const state = { query: "", status: "all" };
  const filterButtons = [];

  function render() {
    const visible = caps.filter((cap) => matchesCapability(cap, state));
    if (chipBox) {
      chipBox.replaceChildren(...visible.map((cap) => renderChip(cap, labels)));
    }
    if (tableBox) {
      if (visible.length) {
        tableBox.replaceChildren(renderCategories(visible, labels));
      } else {
        tableBox.replaceChildren(element("p", "capability-fallback", "没有匹配的能力。"));
      }
    }
    if (countEl) countEl.textContent = `显示 ${visible.length} / ${caps.length} 项`;
    if (emptyEl) emptyEl.hidden = visible.length > 0;
    for (const { status, button } of filterButtons) {
      const active = status === state.status;
      button.setAttribute("aria-pressed", active ? "true" : "false");
      if (active) button.classList.add("is-active");
      else button.classList.remove("is-active");
    }
  }

  if (filterBox) {
    const counts = { all: caps.length };
    for (const status of STATUS_ORDER) {
      counts[status] = caps.filter((cap) => cap.status === status).length;
    }
    const specs = [["all", "全部"]];
    for (const status of STATUS_ORDER) {
      if (counts[status] > 0) specs.push([status, statusLabel(status, labels)]);
    }
    for (const [status, label] of specs) {
      const button = element("button", "capability-filter", `${label} ${counts[status] ?? 0}`);
      button.type = "button";
      button.setAttribute("aria-pressed", status === state.status ? "true" : "false");
      if (status === state.status) button.classList.add("is-active");
      button.addEventListener("click", () => {
        if (state.status === status) return;
        state.status = status;
        render();
      });
      filterBox.append(button);
      filterButtons.push({ status, button });
    }
  }

  if (searchInput) {
    searchInput.addEventListener("input", () => {
      state.query = String(searchInput.value || "");
      render();
    });
  }

  render();
}
