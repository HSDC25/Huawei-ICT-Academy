from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest


TEST_UPLOAD_DIR = Path(tempfile.mkdtemp(prefix="yanlian-test-uploads-"))
os.environ["UPLOAD_DIR"] = str(TEST_UPLOAD_DIR)

# 测试环境需指向本机真实 ffmpeg/ffprobe（否则 config.py 默认 /usr/local/bin 不存在）
for _bin, _env in (("ffmpeg", "FFMPEG_PATH"), ("ffprobe", "FFPROBE_PATH")):
    if not os.environ.get(_env):
        import shutil as _shutil
        found = _shutil.which(_bin)
        if not found:
            for _cand in Path("/root").glob(f"ffmpeg-*/bin/{_bin}"):
                found = str(_cand)
                break
        if found:
            os.environ[_env] = found


@pytest.fixture(autouse=True)
def isolated_download_auth(monkeypatch: pytest.MonkeyPatch):
    """测试环境不启用演示口令与下载签名，保持与 .env 配置无关。

    .env 里配了 DOWNLOAD_SECRET（生产需要），但单元/接口测试不应因此
    全变 401/403。这里把全局 settings 的鉴权字段临时清空；
    test_security.py 用自己的假 settings 单测鉴权，不受此 fixture 影响。
    """
    from app import config as config_module

    s = config_module.settings
    # Settings 是 frozen dataclass，需用 object.__setattr__ 并手动恢复。
    saved = (s.download_secret, s.access_token, s.allow_insecure_downloads)
    object.__setattr__(s, "download_secret", "")
    object.__setattr__(s, "access_token", "")
    object.__setattr__(s, "allow_insecure_downloads", True)
    yield
    object.__setattr__(s, "download_secret", saved[0])
    object.__setattr__(s, "access_token", saved[1])
    object.__setattr__(s, "allow_insecure_downloads", saved[2])


@pytest.fixture(autouse=True)
def reset_llm_http_clients():
    """LLM client 是进程级单例，测试之间必须重置，避免 fake 与真实 base_url 串台。"""
    import app.llm as llm_module

    llm_module._async_client = None
    llm_module._sync_client = None
    yield
    llm_module._async_client = None
    llm_module._sync_client = None


@pytest.fixture(scope="session", autouse=True)
def cleanup_test_uploads():
    yield
    shutil.rmtree(TEST_UPLOAD_DIR, ignore_errors=True)