from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

# 环境变量必须在 import app.* 之前落定：app.config.settings 是 import 时实例化的
# frozen dataclass，之后再改 os.environ 不会回读。
os.environ["ACCESS_TOKEN"] = ""
os.environ["DOWNLOAD_SECRET"] = ""
os.environ["ALLOW_INSECURE_DOWNLOADS"] = "1"
# P1-c：测试不配置鉴权，必须显式允许，否则启动即报错
os.environ["ALLOW_INSECURE_ACCESS"] = "1"
# P1-d：CI/本机磁盘水位不参与断言，避免机器差异导致偶发 507
os.environ["UPLOAD_MIN_FREE_MB"] = "0"
# 限流桶：变量名必须与 app/config.py 里读取的完全一致，否则写了也不生效。
# 默认值（plans 12 / jobs 6 / uploads 180 每分钟）跑全量测试会撞限流。
os.environ["RATE_LIMIT_PLANS_PER_MINUTE"] = "9999"
os.environ["RATE_LIMIT_JOBS_PER_MINUTE"] = "9999"
os.environ["RATE_LIMIT_UPLOADS_PER_MINUTE"] = "9999"
# 下载桶是所有用例共享的 "testclient" 键，不放大就会在用例之间互相 429
os.environ["RATE_LIMIT_DOWNLOADS_PER_MINUTE"] = "9999"
os.environ["MAAS_API_KEY"] = ""
os.environ["MAAS_BUKAOPU_KEY"] = ""
os.environ["LLM_API_KEY"] = ""
os.environ["LLM_PROVIDER"] = ""

# 上传目录指到临时目录，避免测试往 data/uploads 里堆垃圾
TEST_UPLOAD_DIR = Path(tempfile.mkdtemp(prefix="yanlian-test-uploads-"))
os.environ["UPLOAD_DIR"] = str(TEST_UPLOAD_DIR)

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
def _reset_isolation():
    """每个测试前后清理全局单例、清空鉴权，防止测试间状态泄漏。

    .env 里配了 DOWNLOAD_SECRET（生产需要），但单元/接口测试不应因此全变
    401/403；test_security.py 用自己的假 settings 单测鉴权，不受此影响。
    LLM client 是进程级单例，测试之间必须重置，避免 fake 与真实 base_url 串台。
    """
    import app.llm as llm_module
    from app import config as config_module

    llm_module._async_client = None
    llm_module._sync_client = None
    # Settings 是 frozen dataclass，需用 object.__setattr__ 并手动恢复。
    s = config_module.settings
    saved = (s.download_secret, s.access_token, s.allow_insecure_downloads)
    object.__setattr__(s, "download_secret", "")
    object.__setattr__(s, "access_token", "")
    object.__setattr__(s, "allow_insecure_downloads", True)
    yield
    object.__setattr__(s, "download_secret", saved[0])
    object.__setattr__(s, "access_token", saved[1])
    object.__setattr__(s, "allow_insecure_downloads", saved[2])
    llm_module._async_client = None
    llm_module._sync_client = None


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
                        reason="ARM64 blind_watermark 兼容问题：提取结果 'yan,ian' != 'yanlian'",
                        strict=False,
                    )
                )
