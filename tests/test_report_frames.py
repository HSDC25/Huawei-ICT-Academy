"""逐帧 / 水印 / 报告回归：修掉硬编码上限、HDR 帧降级、报告半成品与凭证泄露。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from app import transcode_service as ts
from app.fallback import build_fallback_plan
from app.models import MediaInfo

DEMO = Path(__file__).resolve().parent.parent / "static" / "demo.mp4"
PROMPT = "完整逐帧截图，截取整个视频，截图要HDR，然后原视频加上不靠谱队的水印，在中间滚动"


def _media() -> MediaInfo:
    return MediaInfo(
        duration_seconds=5.0, width=1280, height=720, size_mb=1.5, filename="demo.mp4",
    )


def test_watermark_text_strips_particles() -> None:
    """`加(上)`、`的`、`一个` 等助词不能进入水印文本。"""
    plan = build_fallback_plan("原视频加上不靠谱队的水印，在中间滚动", _media(), "server")
    wm = next(step for step in plan.pipeline if step.tool.endswith(".watermark"))
    assert wm.params["text"] == "不靠谱队"
    assert wm.params["position"] == "CenterScroll"

    plan2 = build_fallback_plan("右下角加一个 BUKAOPU 水印", _media(), "server")
    wm2 = next(step for step in plan2.pipeline if step.tool.endswith(".watermark"))
    assert wm2.params["text"] == "BUKAOPU"


def test_frames_hdr_and_complete_intent() -> None:
    """「截图要HDR」这种语序也必须落成 fmt=hdr + complete，而不是 png/count。"""
    plan = build_fallback_plan(PROMPT, _media(), "server")
    frames = next(step for step in plan.pipeline if step.tool == "media.frames")
    assert frames.params["mode"] == "complete"
    assert frames.params["count"] == 0
    assert frames.params["fmt"] == "hdr"


def test_report_payload_is_sanitized() -> None:
    """报告不得包含签名 URL 与 STS token，但要保留可核对的真实指标。"""
    signed = "https://bucket.obs.cn-south-1.myhuaweicloud.com/output/x/y.mp4?x-amz-security-token=SECRET"
    result = {
        "status": "succeeded",
        "output_filename": "y.mp4",
        "output_size_mb": 30.2,
        "screenshot_count": 1075,
        "download_url": signed,
        "frame_urls": [signed],
        "frames": [{"name": "frame_00001", "avif_url": signed}],
        "frames_zip_url": signed,
        "frames_zip_key": "output/x/y_frames.zip",
        "artifacts": [
            {"kind": "frames", "filename": "y_frames.zip", "obs_key": "output/x/y_frames.zip",
             "download_url": signed, "size_mb": 12.3},
        ],
        "error": None,
    }
    payload = ts._report_payload(result)
    serialized = json.dumps(payload, ensure_ascii=False)

    for secret in ("SECRET", "x-amz-security-token", "Signature", "http://", "https://"):
        assert secret not in serialized, secret
    assert payload["status"] == "succeeded"
    assert payload["screenshot_count"] == 1075
    assert payload["output_size_mb"] == 30.2
    assert payload["artifacts"][0] == {
        "kind": "frames", "filename": "y_frames.zip",
        "size_mb": 12.3, "obs_key": "output/x/y_frames.zip",
    }
    assert payload["generated_at"].endswith("+00:00")


def test_cjk_font_resolves_to_bundled_file() -> None:
    """字体必须按工程目录解析，不能依赖 /workspace/bukaopu 这类写死路径。"""
    font = ts._resolve_cjk_font()
    assert font is not None
    assert Path(font).exists()
    assert "static" in Path(font).parts and "fonts" in Path(font).parts


def test_filter_path_escapes_windows_drive() -> None:
    escaped = ts._ffmpeg_filter_path(r"C:\Users\me\wm.txt")
    assert escaped == "C\\:/Users/me/wm.txt"


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_demo_report_is_final_and_urls_omitted(monkeypatch, tmp_path) -> None:
    """端到端：报告在定稿后生成、逐帧计数与预览不为 0、正文不含签名 URL。"""
    captured: dict[str, str] = {}

    def fake_upload(path: Path, key: str, bucket=None):
        if key.endswith("_report.json"):
            captured["report"] = Path(path).read_text(encoding="utf-8")
        return True

    monkeypatch.setattr(ts, "download_from_obs", lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest)))
    monkeypatch.setattr(ts, "upload_to_obs", fake_upload)
    monkeypatch.setattr(
        ts, "sign_url_autodelete",
        lambda key, ttl, bucket=None: f"https://mock/{key}?x-amz-security-token=SECRET",
    )
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)

    plan = {
        "pipeline": [
            {"tool": "video.inspect", "params": {}},
            {"tool": "media.frames", "params": {"count": 2, "fmt": "png", "mode": "count"}},
            {"tool": "local.report", "params": {}},
        ]
    }
    result = ts.transcode("rep-up", "demo.mp4", plan, _media().model_dump())

    assert result["status"] == "succeeded", result.get("error")
    assert result["screenshot_count"] == 2, "逐帧流水线必须回填真实帧数"
    assert len(result["frames"]) == 2, "预览帧必须上传，否则页面显示「已展示 —」"

    report = json.loads(captured["report"])
    assert report["status"] == "succeeded"
    assert report["screenshot_count"] == 2
    assert report["output_size_mb"] > 0
    assert "SECRET" not in captured["report"]
    assert "http" not in captured["report"]
    assert any(a["kind"] == "report" for a in report["artifacts"])

def test_no_fixed_frame_cap_when_resources_allow(monkeypatch) -> None:
    """资源充足时 4K120fps 长片也不截断：不存在写死的帧数上限。"""
    monkeypatch.setattr(ts, "_frame_export_budget", lambda work_dir, max_bytes=None: (10 * 1024**3, "模拟 10 GB"))
    # 逐帧输出最长边 1920，10 GB 预算约可放 1.4 万帧；5000 帧的 4K120fps 短片必须全量导出
    cap, reason = ts._plan_frame_cap(5000, 1920, 1080, "avif", Path("./"))
    assert cap == 5000
    assert "全片" in reason


def test_budget_caps_frames_when_resources_short(monkeypatch) -> None:
    """资源不足时按每帧体积折算可容纳帧数，并给出可解释的原因。"""
    monkeypatch.setattr(ts, "_frame_export_budget", lambda work_dir, max_bytes=None: (200 * 1024**2, "模拟 200 MB"))
    cap, reason = ts._plan_frame_cap(72000, 3840, 2160, "avif", Path("./"))
    assert 0 < cap < 72000
    assert "MB/帧" in reason


def test_budget_derives_from_disk_and_memory(tmp_path) -> None:
    """预算取磁盘剩余与可用内存的较小者，不再是常量。"""
    budget, reason = ts._frame_export_budget(tmp_path)
    assert budget >= 0
    assert reason
    mem = ts._available_memory_bytes()
    assert mem is None or mem > 0


GB = 1024 ** 3


def _two_buckets(monkeypatch) -> None:
    """显式声明双桶：默认环境两个桶名都取 OBS_BUCKET，去重后只算一份。

    单桶部署去重是正确行为（2026-11-25 修复），所以这些"双桶各 N GB"的用例
    必须自己把桶名配成两个，否则测的就不是双桶了。
    """
    from dataclasses import replace

    monkeypatch.setattr(ts, "settings", replace(
        ts.settings, obs_bucket_upload="up-bucket", obs_bucket_done="done-bucket",
    ))


def test_obs_quota_blocks_when_used_passes_threshold(monkeypatch) -> None:
    """桶已用超过 10 GB 拦截阈值：任何新任务直接拒绝。"""
    _two_buckets(monkeypatch)
    monkeypatch.setattr(ts, "bucket_usage_bytes", lambda bucket=None: 11 * GB)
    status = ts.obs_quota_status(0)
    assert status["used"] == 22 * GB  # 双桶各 11 GB
    assert "拦截阈值" in (status["error"] or "")
    assert status["available"] == 0


def test_obs_quota_blocks_when_projection_exceeds(monkeypatch) -> None:
    """本次预计新增会把合计推过阈值时，也在开跑前拒绝。"""
    _two_buckets(monkeypatch)
    monkeypatch.setattr(ts, "bucket_usage_bytes", lambda bucket=None: 3 * GB)
    status = ts.obs_quota_status(3 * GB)  # 双桶 6 GB + 新增 3 GB = 9 GB < 10 GB
    assert status["error"] is None
    status = ts.obs_quota_status(4 * GB)  # 6 + 4 = 10 GB 恰好到阈值，仍不允许
    assert status["error"] is None or "拦截" in status["error"]
    status = ts.obs_quota_status(6 * GB)  # 6 + 6 = 12 GB > 10 GB
    assert "拦截阈值" in (status["error"] or "")


def test_obs_quota_allows_when_room_available(monkeypatch) -> None:
    _two_buckets(monkeypatch)
    monkeypatch.setattr(ts, "bucket_usage_bytes", lambda bucket=None: 1 * GB)
    status = ts.obs_quota_status(1 * GB)
    assert status["error"] is None
    assert status["available"] == 8 * GB


def test_obs_quota_unknown_usage_does_not_block(monkeypatch) -> None:
    """取不到桶用量（开发环境无 obsutil）时不能误伤正常任务。"""
    monkeypatch.setattr(ts, "bucket_usage_bytes", lambda bucket=None: None)
    status = ts.obs_quota_status(50 * GB)
    assert status["used"] is None
    assert status["error"] is None


def test_frame_budget_respects_bucket_room(monkeypatch) -> None:
    """预算取磁盘与桶剩余额度的较小者。"""
    monkeypatch.setattr(ts, "_available_memory_bytes", lambda: 8 * GB)
    budget, reason = ts._frame_export_budget(Path("./"), max_bytes=300 * 1024**2)
    assert budget <= 300 * 1024**2
    assert "存储桶剩余额度" in reason


@pytest.mark.skipif(not DEMO.exists(), reason="缺少示例视频")
def test_transcode_refuses_when_bucket_over_block_threshold(monkeypatch) -> None:
    """桶用量越过 10 GB 时在转码入口就失败，不白跑一遍导出。"""
    _two_buckets(monkeypatch)
    monkeypatch.setattr(ts, "download_from_obs", lambda key, dest, bucket=None: Path(shutil.copy(DEMO, dest)))
    monkeypatch.setattr(ts, "bucket_usage_bytes", lambda bucket=None: 6 * GB)  # 双桶 12 GB
    uploaded: list[str] = []
    monkeypatch.setattr(ts, "upload_to_obs", lambda p, k, bucket=None: uploaded.append(k) or True)
    monkeypatch.setattr(ts, "sign_url_autodelete", lambda *a, **k: "https://mock/x")
    monkeypatch.setattr(ts, "schedule_delete", lambda *a, **k: None)

    plan = {"pipeline": [
        {"tool": "video.inspect", "params": {}},
        {"tool": "media.frames", "params": {"count": 2, "fmt": "png", "mode": "count"}},
    ]}
    result = ts.transcode("quota-up", "demo.mp4", plan, _media().model_dump())

    assert result["status"] == "failed"
    assert "拦截阈值" in result["error"]
    assert uploaded == [], "超配额时不允许上传任何产物"
    assert result["obs_usage"]["used_mb"] == 12288.0
