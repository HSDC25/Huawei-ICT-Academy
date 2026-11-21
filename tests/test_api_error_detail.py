"""前端必须把 422 的 detail 数组翻译成人话。

FastAPI 的 422 是 `detail: [{loc, msg, type}, ...]`，旧实现只认字符串 detail，
于是所有参数问题在界面上都长成"请求失败（HTTP 422）"——用户拿不到任何线索，
排查只能靠翻服务端日志。这条测试锚住"字段名要出现在提示里"。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API_JS = (ROOT / "static" / "js" / "api.js").read_text(encoding="utf-8")


def test_detail_array_is_described() -> None:
    assert "function describeDetail" in API_JS
    assert "Array.isArray(detail)" in API_JS, "422 的 detail 是数组，必须单独处理"
    # loc 里的 body/query/path 前缀对用户没意义，要去掉
    for prefix in ("body", "query", "path"):
        assert f'part !== "{prefix}"' in API_JS
    # 必须把 loc 与 msg 拼起来，否则只有"Input should be ..."没有字段名
    assert "loc ? `${loc}：${msg}` : msg" in API_JS


def test_fetch_json_uses_described_detail() -> None:
    assert "describeDetail(body && body.detail)" in API_JS
    # 旧写法只认字符串 detail，已删
    assert 'typeof body.detail === "string"' not in API_JS
