// 功能支持对照表：由 /api/capabilities 下发，前端不再自己写死一份能力清单。
//
// 2026-12-12 用户反馈「似乎没有一份完整的功能支持对照表」。此前页面只有一排写死的
// 能力标签（还把「视频指纹」标成"下一阶段"，而后端口径是明确不做），与实际能力边界
// 各说各话。现在同一份数据三处消费：/api/capabilities、docs/FEATURE_SUPPORT.md、这里。

import { element } from "./core.js?v=20261213a";

const STATUS_CLASS = {
  supported: "is-ready",
  conditional: "is-conditional",
  unsupported: "is-off",
};

function statusLabel(status, labels) {
  return labels?.[status] || status;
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
    row.append(element("td", "", { video: "视频", image: "图片", any: "通用" }[cap.source] || cap.source));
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

export async function setupCapabilityMatrix() {
  const chipBox = document.getElementById("capabilityList");
  const tableBox = document.getElementById("capabilityMatrix");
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
    return;
  }

  const caps = Array.isArray(payload.capabilities) ? payload.capabilities : [];
  const labels = payload.status_labels || {};

  if (chipBox) {
    chipBox.replaceChildren(...caps.map((cap) => renderChip(cap, labels)));
  }
  if (tableBox) {
    tableBox.replaceChildren(renderCategories(caps, labels));
  }
}
