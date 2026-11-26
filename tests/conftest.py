import os
os.environ["ACCESS_TOKEN"]=""
os.environ["DOWNLOAD_SECRET"]=""
os.environ["ALLOW_INSECURE_ACCESS"]="1"
os.environ["ALLOW_INSECURE_DOWNLOADS"]="1"
os.environ["RATE_LIMIT_PER_MINUTE"]="9999"
os.environ["RATE_LIMIT_UPLOAD_PER_MINUTE"]="9999"
os.environ["MAAS_API_KEY"]=""
os.environ["MAAS_BUKAOPU_KEY"]=""
os.environ["LLM_API_KEY"]=""
os.environ["LLM_PROVIDER"]=""

import pytest

@pytest.fixture(autouse=True)
def _reset_isolation():
    """每个测试前后清理全局单例，防止测试间状态泄漏。"""
    # 重置 llm 全局 client
    try:
        import app.llm as llm
        old_async = llm._async_client
        old_sync = llm._sync_client
        llm._async_client = None
        llm._sync_client = None
    except Exception:
        old_async = old_sync = None
    # 重置 settings
    try:
        from app.config import settings
        old_at = settings.access_token
        old_ds = settings.download_secret
        old_aia = settings.allow_insecure_access
        old_ai = settings.allow_insecure_downloads
        object.__setattr__(settings, "access_token", "")
        object.__setattr__(settings, "download_secret", "")
        object.__setattr__(settings, "allow_insecure_access", True)
        object.__setattr__(settings, "allow_insecure_downloads", True)
    except Exception:
        pass
    yield
    # 恢复
    try:
        llm._async_client = old_async
        llm._sync_client = old_sync
    except Exception:
        pass
    try:
        object.__setattr__(settings, "access_token", old_at)
        object.__setattr__(settings, "download_secret", old_ds)
        object.__setattr__(settings, "allow_insecure_access", old_aia)
        object.__setattr__(settings, "allow_insecure_downloads", old_ai)
    except Exception:
        pass

def pytest_collection_modifyitems(config, items):
    """ARM64 上 blind_watermark 有兼容问题，标记为 xfail。"""
    import platform
    if platform.machine() == "aarch64":
        for item in items:
            if "test_invisible_watermark_survives_roundtrip" in item.nodeid:
                item.add_marker(pytest.mark.xfail(
                    reason="ARM64 blind_watermark 兼容问题：提取结果 'yan,ian' != 'yanlian'",
                    strict=False,
                ))
