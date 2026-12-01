"""静态资源回归：同一 ES 模块在所有 import 处必须使用同一个版本号。

否则浏览器会把它加载成两份实例（两份 state / 两份 dom），表现为
"上传成功却提示缺少 upload_id"这类跨实例读不到状态的问题。
"""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# 前缀必须含 ./js/：app.js 的入口是 import "./js/main.js?v=..."，
# 旧写法只有 ./，匹配不到带目录的形式，导致入口 main.js 的版本号游离于门禁之外。
IMPORT_RE = re.compile(r"""["'](?:\./js/|\./|/static/js/|/js/)([a-z-]+\.js)\?v=([0-9a-z]+)["']""")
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
    # 必须把 app.js 自己那行 import 也纳入：它是首页入口，
    # 旧实现只扫 static/js/*.js，漏掉 app.js 的 main.js?v=20261122b，
    # 导致入口与其余模块版本不一致且门禁测不出来（2026-11-25 审计 M7）。
    for path in list((ROOT / "static" / "js").glob("*.js")) + [ROOT / "static" / "app.js"]:
        for match in IMPORT_RE.finditer(path.read_text(encoding="utf-8")):
            module_versions.add(match.group(2))
    assert module_versions == {entry.group(1)}, (module_versions, entry.group(1))


def test_upload_guard_blocks_concurrent_uploads() -> None:
    """上传门禁：上传中不得再次发起上传，且被取消的旧上传不能写回状态。

    旧版本没有这道门：拖拽区在上传中仍可点，用户能并行发起两路上传，
    两路回调先后写 state 并各自弹“上传成功”，后完成的那路覆盖前者。
    """
    main_js = (ROOT / "static" / "js" / "main.js").read_text(encoding="utf-8")

    assert "function uploadInFlight" in main_js, "缺少上传进行中判定"
    # selectFile 必须在上传中直接返回
    assert "if (uploadInFlight())" in main_js, "selectFile 未做上传中拦截"
    # 打开文件选择框也要挡
    assert "const openFilePicker" in main_js, "dropzone 未走统一的选文件入口"
    # 取消要真正中断请求，而不是只改界面状态
    assert "AbortController" in main_js, "上传未使用 AbortController"
    assert "controller.signal.aborted" in main_js, "陈旧上传回调未做丢弃"
    # 序号校验：防止被取代的上传回写 state / 弹成功提示
    assert "mySeq !== state.uploadSeq" in main_js, "缺少上传序号校验"
    core_js = (ROOT / "static" / "js" / "core.js").read_text(encoding="utf-8")
    assert "uploadSeq" in core_js and "uploadAbort" in core_js, "state 缺少上传控制字段"


def test_unload_guard_is_registered() -> None:
    """离开页面守卫：有未保存内容时关标签页要触发浏览器确认。"""
    main_js = (ROOT / "static" / "js" / "main.js").read_text(encoding="utf-8")

    assert "function hasUnsavedWork" in main_js, "缺少未保存判定"
    assert 'window.addEventListener("beforeunload"' in main_js, "未注册 beforeunload"
    assert "bindUnloadGuard();" in main_js, "beforeunload 守卫未在启动时绑定"
    assert "state.uploadId" in main_js and "state.job" in main_js, "未保存判定未覆盖上传与计划"