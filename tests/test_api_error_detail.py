"""前端必须把 422 的 detail 数组翻译成人话。

FastAPI 的 422 是 `detail: [{loc, msg, type}, ...]`，旧实现只认字符串 detail，
于是所有参数问题在界面上都长成"请求失败（HTTP 422）"——用户拿不到任何线索，
排查只能靠翻服务端日志。这条测试锚住"字段名要出现在提示里"。
"""
from __future__ import annotations

import re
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
    """错误消息必须来自 `describeDetail(...)`，而不是直接甩状态码。

    ⚠️ 这里刻意**不锁变量名**：原写法是 `assert "describeDetail(body && body.detail)" in API_JS`，
    2026-12-05 把 `requestJson` 重构为返回 `{status, ok, body}` 之后，表达式变成
    `describeDetail(res.body && res.body.detail)`，行为完全正确但字面量对不上——
    这类"锁写法"的门禁会逼着人把代码改回旧写法，而不是改测试。

    改为语义断言：只要错误消息确实取自 describeDetail 的返回值即可，
    变量名叫 body 还是 res.body 都不影响正确性。
    """
    # describeDetail 的结果必须参与构造抛出的错误
    assert re.search(r"throw new Error\(\s*described\s*\|\|", API_JS), (
        "错误消息未使用 describeDetail 的结果，422 会退化成『请求失败 (HTTP 422)』"
    )
    # 且必须确实调用了它，并把 detail 传进去（参数名不锁）
    assert re.search(r"describeDetail\(\s*\w+(?:\.\w+)*\s*&&\s*\w+(?:\.\w+)*\.detail\s*\)", API_JS), (
        "未把 detail 传给 describeDetail"
    )
    # 旧写法只认字符串 detail，已删
    assert 'typeof body.detail === "string"' not in API_JS
    # 不能出现"拿到 detail 却不处理"的退化
    assert "detail" in API_JS
