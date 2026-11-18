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