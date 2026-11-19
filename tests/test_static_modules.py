"""静态资源回归：同一 ES 模块在所有 import 处必须使用同一个版本号。

否则浏览器会把它加载成两份实例（两份 state / 两份 dom），表现为
"上传成功却提示缺少 upload_id"这类跨实例读不到状态的问题。
"""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMPORT_RE = re.compile(r"""["'](?:\./|/static/js/|/js/)([a-z-]+\.js)\?v=([0-9a-z]+)["']""")
ENTRY_RE = re.compile(r"/static/app\.js\?v=([0-9a-z]+)")


def test_es_module_versions_are_consistent() -> None:
    versions: dict[str, set[str]] = defaultdict(set)
    for path in list((ROOT / "static" / "js").glob("*.js")) + [ROOT / "static" / "app.js"]:
        for match in IMPORT_RE.finditer(path.read_text(encoding="utf-8")):
            versions[match.group(1)].add(match.group(2))
    offenders = {name: sorted(v) for name, v in versions.items() if len(v) > 1}
    assert not offenders, f"同一模块存在多个版本号：{offenders}"


def test_entry_and_modules_share_one_version() -> None:
    index = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    entry = ENTRY_RE.search(index)
    assert entry, "首页未引用 app.js"
    module_versions: set[str] = set()
    for path in (ROOT / "static" / "js").glob("*.js"):
        for match in IMPORT_RE.finditer(path.read_text(encoding="utf-8")):
            module_versions.add(match.group(2))
    assert module_versions == {entry.group(1)}, (module_versions, entry.group(1))