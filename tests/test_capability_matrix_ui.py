"""功能支持对照表的前端渲染：真的把模块跑起来验行为。

2026-12-12 用户反馈「似乎没有一份完整的功能支持对照表」。页面此前是一排写死的能力标签
（还把「视频指纹」标成"下一阶段"，而后端口径是明确不做）。现在改由 `/api/capabilities`
下发、`static/js/capabilities.js` 渲染。

按 AGENTS.md 的门禁纪律：行为必须走真实调用。这里用 node 真实 import 模块，
配一个最小 DOM 桩与假 fetch，断言渲染结果而不是源码字符串。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "static" / "js" / "capabilities.js"
INDEX = ROOT / "static" / "index.html"

NODE_SCRIPT = r"""
const registry = new Map();
function makeNode(tag) {
  return {
    tagName: tag, className: "", textContent: "", title: "", children: [],
    attrs: {}, listeners: {}, hidden: false, value: "",
    classList: { add() {}, remove() {}, contains() { return false; } },
    append(...kids) { this.children.push(...kids); },
    replaceChildren(...kids) { this.children = [...kids]; },
    setAttribute(k, v) { this.attrs[k] = v; }, removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    click() { for (const fn of (this.listeners.click || [])) fn({ target: this }); },
    dispatchInput(value) {
      this.value = value;
      for (const fn of (this.listeners.input || [])) fn({ target: this });
    },
    style: {},
  };
}
function ser(node) {
  if (node.__text !== undefined) return node.__text;
  const kids = (node.children || []).map(ser).join("");
  const title = node.title ? ` title="${node.title}"` : "";
  return `<${node.tagName} class="${node.className}"${title}>`
    + (node.textContent || "") + kids + `</${node.tagName}>`;
}
globalThis.document = {
  createElement: (tag) => makeNode(tag),
  createTextNode: (t) => ({ __text: t, textContent: t }),
  getElementById: (id) => {
    if (!registry.has(id)) registry.set(id, makeNode("div"));
    return registry.get(id);
  },
  querySelector: () => makeNode("div"),
  querySelectorAll: () => [],
  addEventListener() {},
  body: makeNode("body"),
  documentElement: makeNode("html"),
};
globalThis.window = globalThis;
globalThis.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
globalThis.matchMedia = () => ({ matches: false, addEventListener() {}, addListener() {} });

const payload = {
  capabilities: [
    { key: "transcode.compress", name: "压缩到指定体积", category: "视频转码",
      status: "supported", source: "video", detail: "目标体积 1–4096 MB。", reason: "" },
    { key: "video.highlight", name: "精彩片段自动识别裁剪", category: "视频片段",
      status: "conditional", source: "video", detail: "最多 5 段。", reason: "依赖视觉模型可用。" },
    { key: "watermark.remove", name: "去除已有水印", category: "水印",
      status: "unsupported", source: "any", detail: "", reason: "只能叠加水印。" },
  ],
  status_labels: { supported: "支持", conditional: "有条件支持", unsupported: "不支持" },
};

let failNext = false;
globalThis.fetch = async () => {
  if (failNext) throw new Error("network down");
  return { ok: true, json: async () => payload };
};

const mod = await import(MODULE_URI);
await mod.setupCapabilityMatrix();
const ok = {
  chips: ser(registry.get("capabilityList")),
  matrix: ser(registry.get("capabilityMatrix")),
};

// 搜索 / 状态筛选：用真实事件触发渲染，断言 chips 与完整表同步收敛
const search = registry.get("capabilitySearch");
const filters = registry.get("capabilityFilters");
const count = registry.get("capabilityCount");
const empty = registry.get("capabilityEmpty");
const snap = () => ({
  chips: ser(registry.get("capabilityList")),
  matrix: ser(registry.get("capabilityMatrix")),
  count: count.textContent,
  emptyHidden: empty.hidden,
  pressed: filters.children
    .filter((b) => b.attrs["aria-pressed"] === "true")
    .map((b) => b.textContent),
});
const interaction = { initial: snap() };
search.dispatchInput("水印");
interaction.searchHit = snap();
search.dispatchInput("不存在的能力");
interaction.searchMiss = snap();
search.dispatchInput("");
filters.children.find((b) => b.textContent.startsWith("不支持")).click();
interaction.statusFilter = snap();
filters.children.find((b) => b.textContent.startsWith("支持")).click();
interaction.supportedOnly = snap();

failNext = true;
registry.clear();
await mod.setupCapabilityMatrix();
const degraded = {
  chips: ser(registry.get("capabilityList")),
  matrix: ser(registry.get("capabilityMatrix")),
};

console.log(JSON.stringify({ ok, interaction, degraded }));
"""


def _run_node() -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用，跳过前端模块行为测试")
    script = f"const MODULE_URI = {json.dumps(MODULE.as_uri())};\n" + NODE_SCRIPT
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120, check=False,
    )
    assert result.returncode == 0, f"node 执行失败：{result.stderr}"
    return json.loads(result.stdout)


def test_capability_matrix_renders_every_status() -> None:
    body = _run_node()
    chips = body["ok"]["chips"]
    matrix = body["ok"]["matrix"]

    # 三种状态各有自己的样式类，不能只靠文字区分。
    assert 'class="capability is-ready"' in chips, chips
    assert 'class="capability is-conditional"' in chips, chips
    assert 'class="capability is-off"' in chips, chips
    # 不支持/有条件的条目必须带出原因（title），否则用户只看到一句"不支持"。
    assert 'title="只能叠加水印。"' in chips, chips
    assert 'title="依赖视觉模型可用。"' in chips, chips

    # 表格按类别分组，且"原因/限制"前缀不能丢。
    assert '<h3 class="">视频转码</h3>' in matrix, matrix
    assert '<strong class="">原因：</strong>只能叠加水印。' in matrix, matrix
    assert '<strong class="">限制：</strong>依赖视觉模型可用。' in matrix, matrix
    assert "不支持" in matrix and "有条件支持" in matrix, matrix


def test_capability_search_and_status_filter_sync_both_views() -> None:
    """搜索与状态筛选必须同时作用于速览 chips 与完整表，并同步计数/空态/选中态。"""
    it = _run_node()["interaction"]
    assert it["initial"]["count"] == "显示 3 / 3 项"
    assert it["initial"]["emptyHidden"] is True
    assert it["initial"]["pressed"] == ["全部 3"]

    hit = it["searchHit"]
    assert "去除已有水印" in hit["chips"]
    assert "压缩到指定体积" not in hit["chips"]
    assert "压缩到指定体积" not in hit["matrix"]
    assert hit["count"] == "显示 1 / 3 项"
    assert hit["emptyHidden"] is True

    miss = it["searchMiss"]
    assert miss["count"] == "显示 0 / 3 项"
    assert miss["emptyHidden"] is False
    assert "没有匹配的能力" in miss["matrix"]

    unsupported = it["statusFilter"]
    assert "去除已有水印" in unsupported["chips"]
    assert "压缩到指定体积" not in unsupported["chips"]
    assert unsupported["pressed"] == ["不支持 1"]

    supported = it["supportedOnly"]
    assert "压缩到指定体积" in supported["chips"]
    assert "去除已有水印" not in supported["chips"]
    assert supported["pressed"] == ["支持 1"]


def test_capability_matrix_degrades_without_throwing() -> None:
    """接口取不到时给一句人话，不能让整个面板空着或抛异常。"""
    body = _run_node()
    for part in (body["degraded"]["chips"], body["degraded"]["matrix"]):
        assert "capability-fallback" in part, part
        assert "能力清单暂时取不到" in part, part


def test_index_html_has_the_containers_the_module_fills() -> None:
    """行为测试用的是 DOM 桩，真实 id 必须由页面提供——接线单独钉一条。"""
    html = INDEX.read_text(encoding="utf-8")
    for marker in ('id="capabilityList"', 'id="capabilityMatrix"',
                   'id="capabilitySearch"', 'id="capabilityFilters"',
                   'id="capabilityCount"', 'id="capabilityEmpty"',
                   'id="unsupportedBlock"', 'id="skippedBlock"'):
        assert marker in html, marker
    # 写死的能力标签已删：页面不再自己维护一份能力清单。
    assert "视频指纹" not in html, "页面仍写死能力标签，会与 /api/capabilities 各说各话"
