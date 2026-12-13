"""引导文案不得把「视频」写死：图片用户必须拿到图片自己的引导与示例。

2026-12-13 用户反馈：三步路径第 2 步写死「传视频」，状态文案写死「视频已上传至 OBS」，
示例几乎全是视频场景；点「隐形水印」这种只支持图片的示例时引导仍然让他传视频。

判定以**真实调用** media-kind.js 的行为为准（node 直接加载模块），源码字符串只作接线补充。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
INDEX_HTML = (STATIC / "index.html").read_text(encoding="utf-8")
MAIN_JS = (STATIC / "js" / "main.js").read_text(encoding="utf-8")
RENDER_JS = (STATIC / "js" / "render.js").read_text(encoding="utf-8")
TRANSCODE_JS = (STATIC / "js" / "transcode.js").read_text(encoding="utf-8")

# fake DOM：applyMediaKind 只用到这几个接口
FAKE_DOM = """
function makeEl(dataset) {
  const el = {
    dataset: dataset || {},
    textContent: "",
    open: false,
    hiddenClasses: new Set(),
  };
  el.classList = {
    toggle(name, on) { if (on) el.hiddenClasses.add(name); else el.hiddenClasses.delete(name); },
  };
  return el;
}
function buildDoc() {
  const step = { textContent: "" };
  const videoGroup = makeEl({ mediaGroup: "video" });
  const imageGroup = makeEl({ mediaGroup: "image" });
  const videoChip = makeEl({ media: "video" });
  const imageChip = makeEl({ media: "image" });
  const anyChip = makeEl({ media: "any" });
  return {
    step, videoGroup, imageGroup, videoChip, imageChip, anyChip,
    querySelector(sel) { return sel === "#pathStepUpload" ? step : null; },
    querySelectorAll(sel) {
      if (sel === "[data-media-group]") return [videoGroup, imageGroup];
      if (sel === ".starter[data-media]") return [videoChip, imageChip, anyChip];
      return [];
    },
  };
}
"""

LABELS_SCRIPT = """
const out = {
  none: { noun: m.mediaNoun("none"), step: m.uploadStepLabel("none"), keep: m.keepOutputLabel("none") },
  video: { noun: m.mediaNoun("video"), step: m.uploadStepLabel("video"), keep: m.keepOutputLabel("video") },
  image: { noun: m.mediaNoun("image"), step: m.uploadStepLabel("image"), keep: m.keepOutputLabel("image") },
};
console.log(JSON.stringify(out));
"""


def _run_module(script_body: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用，跳过前端模块行为测试")
    module_uri = (STATIC / "js" / "media-kind.js").as_uri()
    script = f"const m = await import({json.dumps(module_uri)});\n{FAKE_DOM}\n{script_body}\n"
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, f"node 执行失败：{result.stderr}"
    return json.loads(result.stdout)


# ── 措辞：未选素材时不能替用户预设成视频 ──────────────────────────────
def test_labels_follow_media_kind() -> None:
    labels = _run_module(LABELS_SCRIPT)
    assert labels["none"]["step"] == "传素材"
    assert labels["video"]["step"] == "传视频"
    assert labels["image"]["step"] == "传图片"
    # 图片没有「截帧」，保留原样的措辞会把图片用户引到做不到的动作上
    assert "截帧" not in labels["image"]["keep"]
    assert "截帧" in labels["video"]["keep"]


# ── 类型判定：已选素材优先于示例意图 ──────────────────────────────────
def test_resolved_kind_prefers_selected_media_over_intent() -> None:
    out = _run_module(
        """
        const cases = {
          // 没选素材：点「隐形水印」这类图片示例就该切到图片
          intentOnly: m.resolveKind({ intent: "image" }),
          noIntent: m.resolveKind({}),
          // 真传了视频：之前点过的图片示例不能再把引导拽回图片
          videoBeatsImageIntent: m.resolveKind({ file: { name: "a.mp4", type: "video/mp4" }, intent: "image" }),
          imageBeatsVideoIntent: m.resolveKind({ file: { name: "a.png", type: "image/png" }, intent: "video" }),
          extWithoutMime: m.resolveKind({ file: { name: "a.WEBP", type: "" } }),
          queue: m.resolveKind({ hasImageQueue: true, intent: "video" }),
          uploadedImage: m.resolveKind({ uploadedIsImage: true }),
          uploadedVideo: m.resolveKind({ uploadedIsImage: false }),
          bogusIntent: m.resolveKind({ intent: "audio" }),
        };
        console.log(JSON.stringify(cases));
        """
    )
    assert out["intentOnly"] == "image"
    assert out["noIntent"] == "none"
    assert out["videoBeatsImageIntent"] == "video"
    assert out["imageBeatsVideoIntent"] == "image"
    assert out["extWithoutMime"] == "image"
    assert out["queue"] == "image"
    assert out["uploadedImage"] == "image"
    assert out["uploadedVideo"] == "video"
    assert out["bogusIntent"] == "none"


# ── DOM 行为：步骤文案与示例显隐真的切换 ──────────────────────────────
def test_apply_media_kind_switches_step_and_chips() -> None:
    out = _run_module(
        """
        const snapshot = (kind) => {
          const doc = buildDoc();
          m.applyMediaKind(kind, doc);
          return {
            step: doc.step.textContent,
            videoChip: doc.videoChip.hiddenClasses.has("is-hidden"),
            imageChip: doc.imageChip.hiddenClasses.has("is-hidden"),
            anyChip: doc.anyChip.hiddenClasses.has("is-hidden"),
            videoGroup: doc.videoGroup.hiddenClasses.has("is-hidden"),
            imageGroup: doc.imageGroup.hiddenClasses.has("is-hidden"),
            imageGroupOpen: doc.imageGroup.open,
            videoGroupOpen: doc.videoGroup.open,
          };
        };
        console.log(JSON.stringify({ none: snapshot("none"), video: snapshot("video"), image: snapshot("image") }));
        """
    )
    # 没选素材：两组示例都留着，两类用户都找得到
    assert out["none"]["step"] == "传素材"
    assert not out["none"]["videoChip"] and not out["none"]["imageChip"]
    assert not out["none"]["videoGroup"] and not out["none"]["imageGroup"]

    # 选定视频：图片示例与图片组都收起来
    assert out["video"]["step"] == "传视频"
    assert out["video"]["imageChip"] and not out["video"]["videoChip"]
    assert out["video"]["imageGroup"] and not out["video"]["videoGroup"]

    # 选定图片：视频示例收起来，图片组自动展开（否则图片用户还得自己找折叠入口）
    assert out["image"]["step"] == "传图片"
    assert out["image"]["videoChip"] and not out["image"]["imageChip"]
    assert out["image"]["videoGroup"] and not out["image"]["imageGroup"]
    assert out["image"]["imageGroupOpen"] is True

    # 视频组不能被顺手展开：常用 4 个已经直接展示，展开会破坏首屏密度（P2-04）
    assert out["video"]["videoGroupOpen"] is False

    # 通用能力（文字水印/斜纹）在两种素材下都留着
    for kind in ("video", "image"):
        assert not out[kind]["anyChip"], f"{kind} 模式下通用示例被误隐藏"


# ── index.html 结构：每个示例都标了素材类型，图片组齐全 ────────────────
def test_every_starter_declares_its_media_kind() -> None:
    starters = re.findall(r'<button class="starter"[^>]*>', INDEX_HTML)
    assert starters, "示例按钮一个都没找到，页面结构变了？"
    for tag in starters:
        assert "data-media=" in tag, f"示例未标注素材类型：{tag}"


def test_image_examples_exist_and_invisible_watermark_is_image_only() -> None:
    image_group = INDEX_HTML.split('data-media-group="image"')[1].split("</details>")[0]
    video_group = INDEX_HTML.split('data-media-group="video"')[1].split("</details>")[0]
    for label in ("图片缩放", "文字水印", "图片水印", "全屏斜纹", "隐形水印"):
        assert label in image_group, f"图片示例组缺少「{label}」"

    # 组内归属必须自洽：把图片专属能力标成 video，就是给视频用户一句做不到的承诺
    for tag in re.findall(r'<button class="starter"[^>]*>', image_group):
        assert 'data-media="image"' in tag, f"图片组里混进了非图片示例：{tag}"
    for tag in re.findall(r'<button class="starter"[^>]*>', video_group):
        assert 'data-media="video"' in tag, f"视频组里混进了非视频示例：{tag}"

    # 隐形水印只支持图片：视频组里留着它就是一句做不到的承诺
    assert "隐形水印" not in video_group
    assert 'data-prompt="叠加隐形水印"' in image_group
    # 全文件范围再查一次归属：只看「图片组里有没有」会漏掉「它被标成了视频」
    invisible_tags = re.findall(r'<button class="starter"[^>]*data-prompt="叠加隐形水印"[^>]*>', INDEX_HTML)
    assert invisible_tags, "没找到隐形水印示例，页面结构变了？"
    for tag in invisible_tags:
        assert 'data-media="image"' in tag, f"隐形水印示例被标成了非图片：{tag}"

    # 图片示例不能带「截 N 帧封面」这类视频动作
    image_prompts = re.findall(r'data-media="image"[^>]*data-prompt="([^"]+)"', INDEX_HTML)
    assert image_prompts, "没解析到任何图片示例，属性顺序变了？"
    for prompt in image_prompts:
        assert "帧" not in prompt, f"图片示例带视频动作：{prompt}"
        assert "封面" not in prompt, f"图片示例带视频动作：{prompt}"


def test_path_step_is_not_hardcoded_to_video() -> None:
    assert '<span id="pathStepUpload">传素材</span>' in INDEX_HTML
    assert "<li><b>2</b> 传视频</li>" not in INDEX_HTML


# ── 接线：素材类型变化时必须真的同步一次 ──────────────────────────────
def test_media_kind_is_synced_on_every_material_change() -> None:
    assert 'from "./media-kind.js' in MAIN_JS
    assert "function syncMediaKind()" in MAIN_JS
    # 选文件 / 清空 / 队列变化 / 上传完成 / 点示例 / 启动
    for anchor in (
        'state.mediaIntent = button.dataset.media;\n      syncMediaKind();',
        "setComposerState(\"uploading\");\n  syncMediaKind();",
        "state.uploadedMedia = result;\n    syncMediaKind();",
        "setComposerState(\"idle\");\n  syncMediaKind();",
        "state.imageQueue.push(...added);\n  syncMediaKind();",
        'dom.gifDownload.removeAttribute("href");\n  syncMediaKind();',
        "bindEvents();\nsyncMediaKind();",
    ):
        assert anchor in MAIN_JS, f"缺少引导同步点：{anchor!r}"


def test_no_hardcoded_video_wording_in_guidance() -> None:
    """引导文案里不许再写死「视频」——图片用户会照着做然后失败。"""
    for name, text in (("index.html", INDEX_HTML), ("main.js", MAIN_JS),
                       ("render.js", RENDER_JS), ("transcode.js", TRANSCODE_JS)):
        for phrase in ("视频已上传至 OBS", "请先上传视频", "传视频</li>", "移除已选视频"):
            assert phrase not in text, f"{name} 仍有写死的视频引导：{phrase}"


def test_render_uses_media_kind_for_keep_output_label() -> None:
    assert 'from "./media-kind.js' in RENDER_JS
    assert "keepOutputLabel(state.mediaKind)" in RENDER_JS
    assert '"原视频 (仅水印/截帧)"' not in RENDER_JS
