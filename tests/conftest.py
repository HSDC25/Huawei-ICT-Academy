from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

# 环境变量必须在 import app.* 之前落定：app.config.settings 是 import 时实例化的
# frozen dataclass，之后再改 os.environ 不会回读。
os.environ["ACCESS_TOKEN"] = ""
os.environ["DOWNLOAD_SECRET"] = ""
os.environ["ALLOW_INSECURE_ACCESS"] = "1"
os.environ["ALLOW_INSECURE_DOWNLOADS"] = "1"
# 测试环境关闭 OBS 上传预检：避免用过期 STS 凭证真实调 obsutil 导致 init 503、拖慢用例。
os.environ["OBS_ACCESS_PRECHECK"] = "0"
# 限流桶：变量名必须与 app/config.py 里读取的完全一致，否则写了也不生效。
os.environ["RATE_LIMIT_PLANS_PER_MINUTE"] = "9999"
os.environ["RATE_LIMIT_JOBS_PER_MINUTE"] = "9999"
os.environ["RATE_LIMIT_UPLOADS_PER_MINUTE"] = "9999"
os.environ["RATE_LIMIT_DOWNLOADS_PER_MINUTE"] = "9999"
os.environ["MAAS_API_KEY"] = ""
os.environ["MAAS_BUKAOPU_KEY"] = ""
os.environ["LLM_API_KEY"] = ""
os.environ["LLM_PROVIDER"] = ""

# 上传目录指到临时目录，避免测试往 data/uploads 里堆垃圾
TEST_UPLOAD_DIR = Path(tempfile.mkdtemp(prefix="bukaopu-test-uploads-"))
os.environ["UPLOAD_DIR"] = str(TEST_UPLOAD_DIR)
# 本机磁盘水位不参与断言，避免不同机器偶发 507
os.environ["UPLOAD_MIN_FREE_MB"] = "0"
# 逐帧耗时预估自适应校准：测试写到临时文件，避免污染真实 data/estimate_calibration.json
os.environ["ESTIMATE_CALIBRATION_PATH"] = str(
    Path(tempfile.mkdtemp(prefix="bukaopu-test-calib-")) / "estimate_calibration.json"
)

# 测试环境需指向本机真实 ffmpeg/ffprobe（否则 config.py 默认 /usr/local/bin 不存在）
for _bin, _env in (("ffmpeg", "FFMPEG_PATH"), ("ffprobe", "FFPROBE_PATH")):
    if not os.environ.get(_env):
        found = shutil.which(_bin)
        if not found:
            for _cand in Path("/root").glob(f"ffmpeg-*/bin/{_bin}"):
                found = str(_cand)
                break
        if found:
            os.environ[_env] = found

import pytest  # noqa: E402  （必须在上面那批 os.environ 之后 import）


@pytest.fixture(autouse=True)
def _stub_obs_usage_network(monkeypatch):
    """测试不真实调用 obsutil 探测桶用量：ST​S 过期时 obsutil 会长时间重试卡死用例。
    返回 None 表示"用量未知"，配额闸按'开发环境无 obsutil'放行（代码本身允许）。
    需要真实用量语义的用例会自行 monkeypatch ts.bucket_usage_bytes 覆盖本桩。"""
    try:
        import app.transcode_service as ts
        monkeypatch.setattr(ts, "bucket_usage_bytes", lambda *a, **k: None)
    except Exception:  # noqa: S110 - 模块不可用时跳过打桩，用例自行覆盖
        pass
    yield


@pytest.fixture(autouse=True)
def _reset_isolation():
    """每个测试前后清理全局单例、清空鉴权，防止测试间状态泄漏。"""
    try:
        import app.llm as llm

        old_async = llm._async_client
        old_sync = llm._sync_client
        llm._async_client = None
        llm._sync_client = None
    except Exception:
        old_async = old_sync = None

    try:
        from app.config import settings

        old_at = settings.access_token
        old_ds = settings.download_secret
        old_aia = settings.allow_insecure_access
        old_ai = settings.allow_insecure_downloads
        # Settings 是 frozen dataclass，需用 object.__setattr__ 并手动恢复。
        object.__setattr__(settings, "access_token", "")
        object.__setattr__(settings, "download_secret", "")
        object.__setattr__(settings, "allow_insecure_access", True)
        object.__setattr__(settings, "allow_insecure_downloads", True)
    except Exception:
        old_at = old_ds = old_aia = old_ai = None

    yield

    try:
        llm._async_client = old_async
        llm._sync_client = old_sync
    except Exception:  # noqa: S110 - 测试恢复失败不影响后续用例
        pass
    try:
        if old_at is not None:
            object.__setattr__(settings, "access_token", old_at)
            object.__setattr__(settings, "download_secret", old_ds)
            object.__setattr__(settings, "allow_insecure_access", old_aia)
            object.__setattr__(settings, "allow_insecure_downloads", old_ai)
    except Exception:  # noqa: S110 - 测试恢复失败不影响后续用例
        pass


@pytest.fixture(scope="session", autouse=True)
def cleanup_test_uploads():
    yield
    shutil.rmtree(TEST_UPLOAD_DIR, ignore_errors=True)


def pytest_collection_modifyitems(config, items):
    """ARM64 上 blind_watermark 有兼容问题，标记为 xfail。"""
    import platform

    if platform.machine() == "aarch64":
        for item in items:
            if "test_invisible_watermark_survives_roundtrip" in item.nodeid:
                item.add_marker(
                    pytest.mark.xfail(
                        reason="ARM64 blind_watermark 兼容问题：提取结果出现错位乱码，与嵌入载荷不一致",
                        strict=False,
                    )
                )

@pytest.fixture()
def register_plan():
    """把一份原始计划登记为服务端计划，返回 plan_id。

    /api/transcode 现在只认 plan_id，测试也要走同一条路径。
    """
    import uuid
    from types import SimpleNamespace

    from app import main as m
    from app.models import MediaInfo
    from app.planner import normalize_plan

    def _register(raw_plan, prompt="", upload_id=None, owner="", media=None):
        media_obj = media or MediaInfo(
            duration_seconds=60, width=3840, height=2160, size_mb=8, upload_id=upload_id
        )
        normalized = normalize_plan(raw_plan, prompt, media_obj, mode="local")
        pid = uuid.uuid4().hex
        m._remember(m.local_plans, pid, SimpleNamespace(plan=normalized, media=media_obj))
        m._remember(m.local_plan_context, pid, {"prompt": prompt, "owner": owner})
        return pid

    return _register
