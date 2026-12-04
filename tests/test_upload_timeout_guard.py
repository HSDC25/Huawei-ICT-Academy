"""上传链路必须有请求超时——否则弱网下会永久卡死。

2026-12-05 用户反馈"手机端上传到一半卡了、卡出去了"。

根因：`fetch` 全链路没有任何超时。移动网络下（电梯 / 地铁 / 切后台 / 基站切换）
TCP 会进入半开状态，此时 fetch **既不 resolve 也不 reject，永久 pending**。

后果比"报错"更糟：上传循环里的重试写在 `catch` 里，而挂起不抛错，
catch 永远不执行 —— 用户看到进度条停在某个百分比、界面完全无反应，
且没有"重试"入口可以自救（重试按钮只在 failed 状态出现）。

本文件锁三件事（行为已由 Playwright 对真实慢端点实测验证，见提交说明）：
1. `api.js` 的每个请求都必须经过带超时的 signal；
2. 上传链路的关键请求（init / 分片 / complete / status 轮询）都要显式传超时；
3. 断网 / 切后台必须有感知，且断网中断必须落到 failed（可重试）而非静默 return。

⚠️ 门禁写法说明（两次踩坑后确立）：
- 用**语义断言**而非字面量匹配。`assert "describeDetail(body && body.detail)" in API_JS`
  这类"锁写法"的断言会在无害重构后误报，逼着人把代码改回旧写法。
- 凡是基于源码文本的门禁，**必须先剥注释**。注释里的 `fetch()` / `clearTimeout`
  字样会让断言空转通过。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_API_JS = (ROOT / "static" / "js" / "api.js").read_text(encoding="utf-8")
RAW_MAIN_JS = (ROOT / "static" / "js" / "main.js").read_text(encoding="utf-8")


def _strip_comments(source: str) -> str:
    """去掉 JS 注释，避免文档里的标识符字样满足断言。"""
    no_block = re.sub(r"/\*[\s\S]*?\*/", "", source)
    return re.sub(r"(?m)^\s*//.*$", "", no_block)


API_JS = _strip_comments(RAW_API_JS)
MAIN_JS = _strip_comments(RAW_MAIN_JS)


# ── api.js：请求层必须有超时 ──────────────────────────────────────────

def test_every_fetch_goes_through_timeout_guard() -> None:
    """`fetch` 必须用带超时的 signal，不能裸调。

    裸 `fetch(url, {...})` 在弱网下永久 pending，是本次故障的直接原因。
    """
    calls = re.findall(r"(?:await|=)\s+fetch\(([\s\S]*?)\);", API_JS)
    assert calls, "api.js 里找不到 fetch 调用语句（正则可能失效，需人工确认）"
    for call in calls:
        assert "signal" in call, f"存在未带 signal 的 fetch 调用：{call[:80]}"


def test_timeout_is_composed_with_caller_signal() -> None:
    """超时 signal 必须与调用方的 signal 合成，不能互相覆盖。

    调用方（performUpload）传 AbortController 的 signal 用于"用户取消上传"，
    若超时实现直接替换掉它，用户点 × 就取消不掉了。
    """
    assert "function withTimeout" in API_JS, "缺少超时合成函数"
    assert re.search(r"signal\.addEventListener\(\s*[\"']abort[\"']", API_JS), (
        "未监听调用方 signal 的 abort，用户取消会失效"
    )


def test_timeout_timer_is_cleared() -> None:
    """必须清理超时定时器，否则每次请求泄漏一个 timer。

    变异测试 M3 存活过：只断言 "clearTimeout" 字样存在会被注释满足，
    必须确认它在 withTimeout 的 cleanup 里真正被调用。
    """
    fn = re.search(r"function withTimeout\([^{]*\{([\s\S]*?)\n\}", API_JS)
    assert fn, "找不到 withTimeout 的实现"
    cleanup = re.search(r"const cleanup = \(\) => \{([\s\S]*?)\};", fn.group(1))
    assert cleanup, "找不到 cleanup 定义"
    assert "clearTimeout(timer)" in cleanup.group(1), (
        "cleanup 未清理定时器，每个请求会泄漏一个 timer"
    )
    assert "guard.cleanup()" in API_JS, "cleanup 未被调用"


def test_timeout_covers_body_read() -> None:
    """超时必须覆盖到 body 读完，不能在响应头到达就清掉。

    `await fetch()` 在响应头到达时即 resolve，真正的 `response.json()`
    在之后。提前 clearTimeout 等于 body 下载阶段完全没有超时保护。
    """
    assert re.search(r"finally\s*\{\s*guard\.cleanup\(\)", API_JS), (
        "超时清理必须放在 finally，确保覆盖 body 读取阶段"
    )
    assert re.search(r"await parse\(response\)", API_JS), (
        "body 读取应在超时保护范围内"
    )


def test_timeout_and_network_errors_become_human_readable() -> None:
    """超时 / 断网 / 取消都要转成人话。

    浏览器原生给的是 "The user aborted a request." / "Failed to fetch"，
    直接甩给用户既看不懂，也分不清是"我取消了"还是"网断了"。
    """
    fn = re.search(r"function describeNetworkError\([^{]*\{([\s\S]*?)\n\}", API_JS)
    assert fn, "找不到 describeNetworkError 的实现"
    body = fn.group(1)
    # 三类错误在**函数体内部**就必须各自给出可读文案，
    # 只在文件别处出现这些字样不够（变异测试 M5 存活过）。
    for phrase, label in [("网络超时", "超时"), ("网络中断", "断网"), ("上传已取消", "取消")]:
        assert phrase in body, f"describeNetworkError 内部缺少「{label}」的可读提示"


def test_timeout_constants_are_exported() -> None:
    """上传链路要用自己的超时档位（分片慢、轮询快）。"""
    for name in ("CHUNK_TIMEOUT_MS", "QUICK_TIMEOUT_MS"):
        assert re.search(rf"export const {name}\s*=", API_JS), f"缺少 {name}"


# ── main.js：上传链路必须真的用上超时 ─────────────────────────────────

def test_upload_requests_pass_explicit_timeout() -> None:
    """init / 分片 / complete / status 四类请求都要显式传超时。

    只在 api.js 加默认值不够：分片 2MB 在弱网下要几十秒，
    和轻量请求用同一个值会互相拖累。
    """
    for pattern, label in [
        (r"/api/uploads/init[\s\S]{0,400}?QUICK_TIMEOUT_MS", "init"),
        (r"/chunks/\$\{index\}[\s\S]{0,400}?CHUNK_TIMEOUT_MS", "分片 PUT"),
        (r"/complete[\s\S]{0,300}?QUICK_TIMEOUT_MS", "complete"),
        (r"/status[\s\S]{0,300}?QUICK_TIMEOUT_MS", "status 轮询"),
    ]:
        assert re.search(pattern, MAIN_JS), f"{label} 请求未显式传超时"


def test_retry_loop_cannot_hang_forever() -> None:
    """重试循环里的每次尝试都必须带超时。

    重试写在 `catch` 里，而挂起不抛错 —— 不加超时的话，
    `while (attempt < 3 && !ok)` 里的 `await` 永远不返回，循环形同虚设。
    """
    loop = re.search(r"while \(attempt < 3 && !ok\) \{[\s\S]*?\n    \}", MAIN_JS)
    assert loop, "找不到分片重试循环"
    body = loop.group(0)
    assert "timeoutMs" in body or "CHUNK_TIMEOUT_MS" in body, (
        "重试循环内的请求未带超时，挂起时循环永远进不去"
    )


def test_offline_and_visibility_are_handled() -> None:
    """断网 / 切后台必须有感知，不能静默卡住。"""
    assert "function setupNetworkGuards" in MAIN_JS, "缺少弱网兜底"
    assert 'addEventListener("offline"' in MAIN_JS, "未监听断网"
    assert "visibilitychange" in MAIN_JS, "未监听切后台"
    assert "setupNetworkGuards()" in MAIN_JS, "setupNetworkGuards 未接线"


def test_network_abort_falls_through_to_failed_state() -> None:
    """断网导致的中断必须落到 failed（可重试），不能当成"用户主动取消"。

    ⚠️ 这是最容易漏的一处：`catch` 里 `if (controller.signal.aborted) return`
    会把断网触发的 abort 也吞掉 —— 界面既不进 failed 也不提示，
    用户又回到"静默卡死、无重试入口"的状态。

    两条上传路径（单文件 performUpload / 多图 GIF 队列）都要覆盖。
    """
    assert "networkAborted" in MAIN_JS, "缺少断网中断的区分标记"
    hits = re.findall(
        r"controller\.signal\.aborted\s*&&\s*!state\.networkAborted", MAIN_JS
    )
    assert len(hits) >= 2, (
        f"只有 {len(hits)} 处区分了断网与用户取消，"
        "两条上传路径（单文件 / GIF 队列）都必须覆盖，否则断网会静默卡死"
    )


def test_uploading_state_tells_user_they_can_cancel() -> None:
    """上传中必须告知可取消——挂起时这是用户唯一的自救手段。

    旧文案只说"请稍候"，用户以为只能干等。
    """
    block = re.search(r"uploading:\s*\{[\s\S]*?\n  \},", MAIN_JS)
    assert block, "找不到 uploading 状态定义"
    assert "取消" in block.group(0), "uploading 状态未提示可取消"
