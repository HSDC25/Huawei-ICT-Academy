from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest


TEST_UPLOAD_DIR = Path(tempfile.mkdtemp(prefix="yanlian-test-uploads-"))
os.environ["UPLOAD_DIR"] = str(TEST_UPLOAD_DIR)


@pytest.fixture(scope="session", autouse=True)
def cleanup_test_uploads():
    yield
    shutil.rmtree(TEST_UPLOAD_DIR, ignore_errors=True)