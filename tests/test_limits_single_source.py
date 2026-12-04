"""前后端阈值单一来源（app/limits.py）的门禁。

要防的是「改了后端忘改前端」：以前 IMAGE_MAX_MB / GIF_MAX_COUNT / GIF_MAX_LENGTH
在 static/js/main.js 和 app/models.py 各写一份，两边漂移时用户会先在前端通过、
点提交才被后端 422 拒掉。这里用测试把两端锁到同一个来源上。
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi.testclient import TestClient

from app import limits
from app.main import app
from app.models import GifBuildRequest

client = TestClient(app)
STATIC = Path(__file__).resolve().parent.parent / "static"


def test_health_exposes_limits() -> None:
    """/api/health 必须下发 limits，前端靠它覆盖本地兜底值。"""
    body = client.get("/api/health").json()
    assert body["limits"] == {
        "image_max_mb": limits.IMAGE_MAX_MB,
        "gif_max_count": limits.GIF_MAX_COUNT,
        "gif_max_length": limits.GIF_MAX_LENGTH,
    }


def test_pydantic_constraints_match_limits() -> None:
    """后端校验用的就是 limits 里的值，不是另写的一份。"""
    fields = GifBuildRequest.model_fields
    assert fields["upload_ids"].metadata  # 有约束
    assert limits.GIF_MAX_COUNT in [
        m.max_length for m in fields["upload_ids"].metadata if hasattr(m, "max_length")
    ]
    assert limits.GIF_MAX_COUNT in [
        m.max_length for m in fields["filenames"].metadata if hasattr(m, "max_length")
    ]
    assert fields["max_length"].default == limits.GIF_MAX_LENGTH


def test_gif_max_count_boundary_enforced() -> None:
    """恰好 GIF_MAX_COUNT 张通过，多一张被拒——证明约束真的取自 limits。"""
    ok = GifBuildRequest(upload_ids=["a"] * limits.GIF_MAX_COUNT)
    assert len(ok.upload_ids) == limits.GIF_MAX_COUNT
    try:
        GifBuildRequest(upload_ids=["a"] * (limits.GIF_MAX_COUNT + 1))
    except Exception as exc:  # pydantic ValidationError
        assert "upload_ids" in str(exc)
    else:
        raise AssertionError("超出 GIF_MAX_COUNT 竟然通过了校验")


def test_frontend_reads_limits_from_backend() -> None:
    """前端不得再出现独立写死的阈值常量，只能读 limits.* 或兜底对象。

    兜底字面量允许存在（接口不可达时用），但必须放在 limits 对象里，
    且模块里不能再有 GIF_MAX_COUNT / GIF_MAX_LENGTH / IMAGE_MAX_MB 这类裸常量。
    """
    source = (STATIC / "js" / "main.js").read_text(encoding="utf-8")
    for name in ("GIF_MAX_COUNT", "GIF_MAX_LENGTH", "IMAGE_MAX_MB"):
        assert not re.search(rf"\b{name}\b", source), f"main.js 仍有裸常量 {name}"
    # 必须真的在用 limits 对象
    assert "limits.gifMaxCount" in source
    assert "limits.gifMaxLength" in source
    assert "limits.imageMaxMb" in source
    # 必须从 /api/health 应用服务端值
    assert "applyLimits(health.limits)" in source


def test_frontend_fallback_matches_backend_defaults() -> None:
    """兜底值必须与后端默认值一致，否则接口不可达时前端会放过后端会拒的请求。"""
    source = (STATIC / "js" / "main.js").read_text(encoding="utf-8")
    block = re.search(r"const limits = \{(.*?)\};", source, re.S)
    assert block, "找不到 limits 兜底对象"
    text = block.group(1)
    assert re.search(rf"imageMaxMb:\s*{limits.IMAGE_MAX_MB}\b", text)
    assert re.search(rf"gifMaxCount:\s*{limits.GIF_MAX_COUNT}\b", text)
    assert re.search(rf"gifMaxLength:\s*{limits.GIF_MAX_LENGTH}\b", text)
