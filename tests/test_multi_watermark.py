"""多重水印 + 打包下载回归（2026-11-22）。

用户原话：「全屏斜纹水印一份，还有图片各个角落都来一份水印，然后还有隐形水印
也来一个，然后打包为一个压缩包下载」——这句话要求的是 6 层水印 + 一个 zip。

曾经断在三个地方：
1. normalize_plan 的去重键是「工具名」，同名 watermark 只留第一份；
2. normalize_plan 的水印样式校正把 middle 里所有水印统一改成同一 style，
   四角文字水印被改成隐形；
3. pipeline=[inspect, *middle[:4], report] 硬截断 4 步，第 5、6 层水印和
   打包步骤被直接丢掉。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from app import transcode_service as ts
from app.config import settings
from app.fallback import _extract_watermarks, build_fallback_plan
from app.models import MediaInfo
from app.planner import MAX_WATERMARKS, normalize_plan

MULTI_PROMPT = (
    "全屏斜纹水印一份，还有图片各个角落都来一份水印，"
    "然后还有隐形水印也来一个，然后打包为一个压缩包下载"
)

IMAGE_MEDIA = {
    "kind": "image",
    "upload_id": "img" + "0" * 13,
    "filename": "solo.png",
    "content_type": "image/png",
    "size_bytes": 240_000,
    "size_mb": 0.23,
    "width": 320,
    "height": 180,
    "codec": "png",
    "probe_status": "image",
    "is_image": True,
}


def image_media() -> MediaInfo:
    return MediaInfo(**IMAGE_MEDIA)


def video_media() -> MediaInfo:
    return MediaInfo(
        kind="upload",
        upload_id="a" * 16,
        filename="clip.mp4",
        size_mb=86.0,
        duration_seconds=24.0,
        width=1920,
        height=1080,
        codec="h264",
        probe_status="ok",
    )


def _wms(plan) -> list:
    return [s for s in plan.pipeline if s.tool.endswith(".watermark")]


# ── 计划层 ────────────────────────────────────────────────────────────────


def test_fallback_splits_six_watermarks_for_image() -> None:
    """"斜纹 + 四角 + 隐形"必须拆成 6 份水印，顺序为斜纹 → 四角 → 隐形。"""
    plan = build_fallback_plan(MULTI_PROMPT, image_media(), mode="local")
    wms = _wms(plan)
    assert len(wms) == 6, [s.params for s in wms]
    assert [s.params["style"] for s in wms] == [
        "tiled", "text", "text", "text", "text", "invisible",
    ]
    assert [s.params["position"] for s in wms] == [
        "Center", "TopLeft", "TopRight", "BottomLeft", "BottomRight", "BottomRight",
    ]
    # 斜纹可见、隐形不可见，两者不能互相覆盖透明度
    assert wms[0].params["opacity"] == pytest.approx(0.35)
    assert wms[-1].params["opacity"] == pytest.approx(0.08)


def test_image_plan_adds_bundle_and_no_transcode() -> None:
    plan = build_fallback_plan(MULTI_PROMPT, image_media(), mode="local")
    tools = [s.tool for s in plan.pipeline]
    assert "local.bundle" in tools, tools
    assert "local.report" == tools[-1], "报告必须是最后一步"
    assert not any(t.endswith(".transcode") for t in tools), "单图不进视频转码链"


def test_requirement_sentence_is_not_burned_into_picture() -> None:
    """需求句子不能被当成水印文案（旧正则会圈出"一份，还有图片各个角落…"）。"""
    plan = build_fallback_plan(MULTI_PROMPT, image_media(), mode="local")
    texts = {s.params.get("text") for s in _wms(plan)}
    assert texts == {"靠谱的不靠谱工坊"}, texts


def test_normalize_keeps_every_layer_and_style() -> None:
    """LLM 只返回 1 份水印时，也要按需求补齐 6 层且样式各不相同。"""
    raw = {
        "plan": {
            "title": "多重水印",
            "summary": "叠加多层水印并打包",
            "preset": "custom",
            "confidence": 0.8,
            "pipeline": [
                {"tool": "video.inspect", "title": "读", "description": "", "params": {}},
                {"tool": "local.watermark", "title": "水印", "description": "",
                 "params": {"text": "靠谱的不靠谱工坊", "position": "BottomRight", "style": "text"}},
                {"tool": "local.bundle", "title": "打包", "description": "",
                 "params": {"include": ["output", "report"]}},
                {"tool": "local.report", "title": "报告", "description": "", "params": {}},
            ],
        }
    }
    plan = normalize_plan(raw, MULTI_PROMPT, image_media(), mode="local")
    wms = _wms(plan)
    assert len(wms) == 6, [(s.params.get("style"), s.params.get("position")) for s in wms]
    assert [s.params["style"] for s in wms] == [
        "tiled", "text", "text", "text", "text", "invisible",
    ]
    tools = [s.tool for s in plan.pipeline]
    assert "local.bundle" in tools, "打包步骤不能被截断逻辑丢掉"
    assert tools[-1] == "local.report"
    # 水印要排在打包之前：先叠完再压包，zip 里才是最终图
    assert tools.index("local.bundle") > max(i for i, t in enumerate(tools) if t.endswith(".watermark"))


def test_watermark_count_is_capped() -> None:
    """LLM 幻觉出十几份水印时按 MAX_WATERMARKS 截断。"""
    pipeline = [{"tool": "video.inspect", "params": {}}]
    for i in range(12):
        pipeline.append({
            "tool": "local.watermark",
            "title": "水印",
            "description": "",
            "params": {"text": "x", "position": "TopLeft" if i % 2 else "TopRight",
                       "style": "text" if i % 3 else "tiled"},
        })
    pipeline.append({"tool": "local.report", "params": {}})
    plan = normalize_plan({"pipeline": pipeline}, MULTI_PROMPT, image_media(), mode="local")
    assert 0 < len(_wms(plan)) <= MAX_WATERMARKS, len(_wms(plan))


def test_single_style_prompt_still_overrides_llm_style() -> None:
    """单一样式需求仍按 prompt 校正（回归 test_watermark.test_llm_style_override_from_prompt）。"""
    raw = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {"tool": "local.watermark", "title": "水印", "description": "",
             "params": {"text": "x", "position": "BottomRight", "style": "text"}},
            {"tool": "local.report", "params": {}},
        ]
    }
    plan = normalize_plan(raw, "给视频加隐形水印", video_media(), mode="local")
    wms = _wms(plan)
    assert len(wms) == 1
    assert wms[0].params["style"] == "invisible"


def test_bundle_params_sanitized() -> None:
    raw = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {"tool": "local.watermark", "params": {"text": "x", "style": "text"}},
            {"tool": "local.bundle", "title": "打包", "description": "",
             "params": {"include": ["output", "report", "../../etc/passwd"],
                        "filename": "交付.zip"}},
            {"tool": "local.report", "params": {}},
        ]
    }
    plan = normalize_plan(raw, "加个水印然后打包", video_media(), mode="local")
    bundle = next(s for s in plan.pipeline if s.tool.endswith(".bundle"))
    assert bundle.params["include"] == ["output", "report"], bundle.params
    assert bundle.params["filename"] == "交付.zip"


def test_bundle_filename_cannot_escape_tmp() -> None:
    """包名参与落盘路径，必须剥掉目录成分（审计 SEC-01）。"""
    for evil in ("../../../../tmp/pwn.zip", "..\\..\\pwn.zip", "/etc/cron.d/x.zip", ".."):
        raw = {
            "pipeline": [
                {"tool": "video.inspect", "params": {}},
                {"tool": "local.watermark", "params": {"text": "x", "style": "text"}},
                {"tool": "local.bundle", "params": {"include": ["output"], "filename": evil}},
                {"tool": "local.report", "params": {}},
            ]
        }
        plan = normalize_plan(raw, "加个水印然后打包", video_media(), mode="local")
        bundle = next(s for s in plan.pipeline if s.tool.endswith(".bundle"))
        name = bundle.params.get("filename")
        if name:
            assert "/" not in name and "\\" not in name, (evil, name)
            assert name not in {"..", "."}, (evil, name)
            # 拼出来的落盘路径必须仍在 output 目录内
            from pathlib import Path as _P
            base = _P("C:/tmp/transcode_x/output")
            assert (base / name).resolve().parent == base.resolve(), (evil, name)


# ── 组合水印不丢层（CODE-01）────────────────────────────────────────────────
# 旧实现用 if/elif 串把样式做成互斥的：先命中的样式把另一份挤掉，
# 于是"文字水印 + 隐形水印"只剩隐形、"文字 + 斜纹"只剩斜纹。


@pytest.mark.parametrize(
    ("prompt", "expected_styles"),
    [
        ("加文字水印和隐形水印", ["text", "invisible"]),
        ("右下角加文字水印，再叠一层全屏斜纹", ["tiled", "text"]),
        ("加隐形水印和图片水印 素材 upload_id=0123456789abcdef", ["image", "invisible"]),
        ("四角都加文字水印，另外加隐形水印", ["text", "text", "text", "text", "invisible"]),
    ],
)
def test_combined_prompt_keeps_every_named_style(
    prompt: str, expected_styles: list[str]
) -> None:
    specs, _ = _extract_watermarks(prompt)
    assert [s["style"] for s in specs] == expected_styles, specs


def test_text_plus_invisible_recovers_text_layer() -> None:
    """LLM 只返一份隐形水印时，规格里点名的文字水印不能被挤掉。"""
    raw = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {"tool": "local.watermark", "title": "水印", "description": "",
             "params": {"text": "不靠谱队", "position": "BottomRight", "style": "invisible"}},
            {"tool": "local.report", "params": {}},
        ]
    }
    plan = normalize_plan(raw, "加文字水印和隐形水印", image_media(), mode="local")
    wms = _wms(plan)
    assert [s.params["style"] for s in wms] == ["text", "invisible"], [s.params for s in wms]
    # 文字层沿用 LLM 给的文案，位置沿用需求里的右下角
    assert wms[0].params["position"] == "BottomRight"
    assert wms[0].params["text"] == "不靠谱队"


def test_image_layer_keeps_upload_id_and_full_opacity() -> None:
    """"隐形 + 图片水印"同现时，图片层要带 upload_id 且不能继承隐形的 0.08 透明度。"""
    specs, _ = _extract_watermarks("加隐形水印和图片水印 素材 upload_id=0123456789abcdef")
    image_spec = next(s for s in specs if s["style"] == "image")
    assert image_spec["image_upload_id"] == "0123456789abcdef", image_spec
    assert image_spec["opacity"] == pytest.approx(1.0), image_spec


def test_tiled_plus_image_keeps_both_visual_params() -> None:
    """斜纹 + 图片水印：斜纹 0.35、图片 1.0，不能互相串味。"""
    specs, _ = _extract_watermarks(
        "加全屏斜纹水印，再叠一层图片水印 素材 upload_id=0123456789abcdef"
    )
    tiled = next(s for s in specs if s["style"] == "tiled")
    image = next(s for s in specs if s["style"] == "image")
    assert tiled["opacity"] == pytest.approx(0.35)
    assert image["opacity"] == pytest.approx(1.0)
    assert image["image_upload_id"] == "0123456789abcdef"
    assert [s["style"] for s in specs] == ["tiled", "image"], specs


def test_corner_prompt_does_not_add_extra_single_text() -> None:
    """四角 + 隐形：四角已经覆盖了文字层，不能再多出一处右下角。"""
    specs, _ = _extract_watermarks("四角都加文字水印，另外加隐形水印")
    assert [s["style"] for s in specs] == ["text"] * 4 + ["invisible"], specs
    assert [s["position"] for s in specs] == [
        "TopLeft", "TopRight", "BottomLeft", "BottomRight", "BottomRight",
    ]


# ── 产物命名 ──────────────────────────────────────────────────────────────


def test_artifact_stem_uses_chinese_title_and_timestamp() -> None:
    """产物名 = 中文计划标题 + 时间戳，不再从源文件名派生。"""
    stem = ts._artifact_stem([], "图片多重水印", "BEADS_PLAIN_1788577736758.png")
    assert re.fullmatch(r"图片多重水印_\d{8}_\d{6}", stem), stem


def test_artifact_stem_sanitizes_illegal_chars() -> None:
    stem = ts._artifact_stem([], "微信 适配/文字水印:v2", "a.mp4")
    assert not set(stem) & set('\\/:*?"<>|'), stem
    assert stem.startswith("微信-适配文字水印v2_"), stem


def test_artifact_stem_falls_back_to_step_inference() -> None:
    """计划没有 title 时按步骤推断中文名，不能退化成源文件名。"""
    two_wm = ts._artifact_stem([{"tool": "local.watermark"}, {"tool": "local.watermark"}], "", "a.png")
    assert two_wm.startswith("多重水印_"), two_wm
    plain = ts._artifact_stem([{"tool": "local.transcode"}], "", "a.mp4")
    assert plain.startswith("转码结果_"), plain


def test_invisible_watermark_supports_chinese_paths(tmp_path: Path, still_png: Path) -> None:
    """产物改中文名后 cv2.imread/imwrite 在 Windows 上读不了这种路径，必须仍能嵌入/提取。"""
    from app import invisible_wm

    src = tmp_path / "源图.png"
    shutil.copy(still_png, src)
    out = tmp_path / "图片多重水印_20261123_220630.png"

    info = invisible_wm.embed(src, out, payload="靠谱队")
    assert "error" not in info, info
    assert out.exists()

    got = invisible_wm.extract(out)
    assert got.get("verified") is True, got
    assert got.get("payload") == "靠谱队", got


# ── 执行层 ────────────────────────────────────────────────────────────────


def _ffmpeg() -> str:
    configured = str(getattr(settings, "ffmpeg_path", "") or "")
    if configured and Path(configured).exists():
        return configured
    found = shutil.which("ffmpeg")
    if not found:
        pytest.skip("本机没有可用的 ffmpeg")
    return found


@pytest.fixture()
def still_png(tmp_path: Path) -> Path:
    out = tmp_path / "solo.png"
    subprocess.run(
        [_ffmpeg(), "-y", "-v", "error", "-f", "lavfi", "-i",
         "testsrc2=size=320x180:rate=1:duration=1", "-frames:v", "1", str(out)],
        check=True,
    )
    return out


def test_multi_watermark_transcode_produces_bundle(
    tmp_path: Path, still_png: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6 层水印跑真链路：输出仍是 PNG，zip 里有图和报告，报告带队名。"""
    monkeypatch.setattr(ts, "download_from_obs", lambda key, dest, bucket=None: Path(shutil.copy(still_png, dest)))
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)

    # 保留临时工作目录，测试结束后才能检查 zip / 报告内容
    work = tmp_path / "work"

    class _KeepTmp:
        def __init__(self, *a, **k) -> None:
            self.name = str(work)

        def __enter__(self) -> str:
            work.mkdir(parents=True, exist_ok=True)
            return self.name

        def __exit__(self, *exc) -> bool:
            return False

    monkeypatch.setattr(ts.tempfile, "TemporaryDirectory", _KeepTmp)

    plan_model = build_fallback_plan(MULTI_PROMPT, image_media(), mode="local")
    plan = plan_model.model_dump()

    result = ts.transcode("img" + "0" * 13, "solo.png", plan, dict(IMAGE_MEDIA))

    assert result["status"] == "succeeded", result.get("error")
    # 产物名 = 中文计划标题 + 时间戳，图片与压缩包同名不同扩展名
    assert re.fullmatch(r"图片多重水印_\d{8}_\d{6}\.png", result["output_filename"]), result["output_filename"]
    assert re.fullmatch(r"图片多重水印_\d{8}_\d{6}\.zip", result["bundle_filename"]), result["bundle_filename"]
    assert result["bundle_filename"][:-4] == result["output_filename"][:-4]
    assert result.get("watermark_count") == 6, result.get("watermarks")
    assert [w.get("style") for w in result.get("watermarks", [])] == [
        "tiled", "text", "text", "text", "text", "invisible",
    ]

    kinds = {a["kind"] for a in result["artifacts"]}
    assert "bundle" in kinds, kinds
    assert "report" in kinds, kinds
    assert result.get("bundle_filename", "").endswith(".zip")

    zips = list(work.rglob("*.zip"))
    assert zips, "没有产出 zip"
    with zipfile.ZipFile(zips[0]) as zf:
        names = zf.namelist()
    assert any(n.endswith(".png") for n in names), names
    assert any("report" in n for n in names), names

    reports = [p for p in work.rglob("*report*.json")]
    assert reports, "没有产出报告"
    payload = json.loads(reports[0].read_text(encoding="utf-8"))
    assert payload.get("team_name") == settings.team_name, payload.get("team_name")
    assert payload.get("watermark_count") == 6, payload.get("watermark_count")
    assert payload.get("bundle", {}).get("filename", "").endswith(".zip")


DEMO = Path(__file__).resolve().parent.parent / "static" / "demo.mp4"


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_video_multi_watermark_applies_first_layer_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """视频源做不到多层叠加时必须如实告警，且计数按实际生效层数写。"""
    monkeypatch.setattr(ts, "download_from_obs", lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest)))
    monkeypatch.setattr(ts, "upload_to_obs", lambda *a, **k: True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "http://local/mock")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)

    plan = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {"tool": "local.watermark", "title": "斜纹", "description": "",
             "params": {"text": "yanlian", "position": "Center", "style": "tiled", "opacity": 0.35}},
            {"tool": "local.watermark", "title": "文字", "description": "",
             "params": {"text": "yanlian", "position": "TopLeft", "style": "text"}},
            {"tool": "local.report", "params": {}},
        ]
    }
    media = {
        "filename": "demo.mp4",
        "duration_seconds": 5.0,
        "size_mb": 1.5,
        "width": 1280,
        "height": 720,
    }

    result = ts.transcode("b" * 16, "demo.mp4", plan, media)

    assert result["status"] == "succeeded", result.get("error")
    assert result.get("watermark_count") == 1, result.get("watermarks")
    assert any("只叠加第 1 层" in w for w in result.get("warnings", [])), result.get("warnings")
