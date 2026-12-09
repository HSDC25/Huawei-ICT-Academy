"""前端评审整改回归：语义标签中文化、动态弹窗可访问名称、音频计划可执行、口令墙失败提示。

这些是"评审报告 + 音频审计"里剩下的前端项。判定一律读源码字符串，
但每条都对应一个真实行为（标签会显示在界面上、属性会被读屏软件读取）。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "static"
TRANSCODE_JS = (STATIC / "js" / "transcode.js").read_text(encoding="utf-8")
RENDER_JS = (STATIC / "js" / "render.js").read_text(encoding="utf-8")
MAIN_JS = (STATIC / "js" / "main.js").read_text(encoding="utf-8")
INDEX_HTML = (STATIC / "index.html").read_text(encoding="utf-8")


# ── 状态标签：界面上的语义标签必须是中文 ──────────────────────────────
def test_transcode_status_labels_are_localized() -> None:
    for label in ("READY /", "IDLE /", "SKIP /", "WARN /", "DONE /", "ERROR /",
                  "PREPARE /", "DOWNLOAD /", "TRANSCODE /", "UPLOAD /"):
        assert label not in TRANSCODE_JS, f"仍存在英文状态标签：{label}"


def test_render_status_labels_are_localized() -> None:
    for label in ("RUN FAILED", "PLAN RECEIVED", "PLAN READY", '"QUEUED"',
                  '"READY"', '"OK"', '"RUNNING"', '"DONE"'):
        assert label not in RENDER_JS, f"仍存在英文状态标签：{label}"


def test_index_semantic_labels_are_localized() -> None:
    for label in ("READY / 等待第一句需求", "SOURCE ONLY", "服务端 FFmpeg · READY"):
        assert label not in INDEX_HTML, f"仍存在英文状态标签：{label}"


def test_capability_badges_are_localized() -> None:
    assert "<small>READY</small>" not in INDEX_HTML
    assert "<small>NEXT</small>" not in INDEX_HTML


def test_gif_capability_is_no_longer_marked_as_next_phase() -> None:
    """转动图已有 media.gif 执行链，标成"下一阶段"会误导用户以为不能用。"""
    assert 'class="capability is-next">转动图' not in INDEX_HTML


# ── 动态弹窗：必须有可访问名称 ────────────────────────────────────────
def test_dynamic_dialogs_have_accessible_names() -> None:
    for fn in ("showLossyWarningDialog", "showEstimateDialog"):
        block = TRANSCODE_JS.split(f"function {fn}(")[1].split("\nfunction ")[0]
        assert 'setAttribute("aria-labelledby"' in block, f"{fn} 未给 <dialog> 设置可访问名称"
        assert "titleId" in block, f"{fn} 标题未与 aria-labelledby 关联"


def test_estimate_dialog_does_not_interpolate_server_data_into_html() -> None:
    """预估弹窗的档位名/帧数来自接口响应，不能拼进 innerHTML。"""
    block = TRANSCODE_JS.split("function showEstimateDialog(")[1].split("\nfunction ")[0]
    assert "innerHTML" not in block, "预估弹窗仍用 innerHTML 拼接接口数据"
    assert "textContent" in block


# ── 音频计划必须能启动 ────────────────────────────────────────────────
def test_audio_step_counts_as_executable() -> None:
    block = TRANSCODE_JS.split("const hasExecutable")[1].split(");")[0]
    assert 'item.tool === "media.audio"' in block, "纯音频计划会被判成无可执行步骤"


def test_render_recognises_audio_step() -> None:
    assert 'step.tool === "media.audio"' in RENDER_JS, "计划面板未识别音频步骤"


# ── 口令墙：失败不能报成功 ────────────────────────────────────────────
def _run_session_exchange_module(script_body: str) -> dict:
    """真的把模块跑起来取值，而不是读源码字符串。

    旧门禁只断言源码里出现 "rejected"，变异测试直接漏过：把
    `rejected = true` 改成 `token = directToken`（口令被拒仍存原 token 并提示
    "登录成功"）测试照样绿。判定逻辑抽到无依赖模块后就可以脱离浏览器单测。
    """
    node = shutil.which("node")
    if not node:
        pytest.skip("node 不可用，跳过前端模块行为测试")
    module_uri = (STATIC / "js" / "session-exchange.js").as_uri()
    script = f"const m = await import({json.dumps(module_uri)});\n{script_body}\n"
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, f"node 执行失败：{result.stderr}"
    return json.loads(result.stdout)


def test_session_exchange_classification_is_behavioral() -> None:
    """换票结果判定必须真的调用验证：判错的后果是"口令被拒却提示登录成功"。"""
    statuses = [200, 204, 400, 401, 403, 404, 405, 429, 500, 503]
    payload = _run_session_exchange_module(
        f"const out = {{}};\n"
        f"for (const s of {json.dumps(statuses)}) out[s] = m.classifySessionExchange(s);\n"
        "console.log(JSON.stringify({ outcomes: out, messages: m.SESSION_EXCHANGE_MESSAGES }));"
    )
    outcomes = payload["outcomes"]
    assert outcomes["200"] == "exchanged"
    assert outcomes["204"] == "exchanged"
    # 明确拒绝：绝不能落到"按原口令直连"
    assert outcomes["401"] == "rejected"
    assert outcomes["403"] == "rejected"
    # 限流与缺参数同样是失败，旧实现把它们和"后端不支持"混为一谈
    assert outcomes["429"] == "throttled"
    assert outcomes["400"] == "failed"
    assert outcomes["500"] == "failed"
    # 只有后端确实没有兑换能力时才可以回退原口令
    assert outcomes["404"] == "unsupported"
    assert outcomes["405"] == "unsupported"
    assert outcomes["503"] == "unsupported"
    # 每个失败分支都要有人话提示，不能静默
    messages = payload["messages"]
    for key in ("rejected", "throttled", "unsupported", "failed", "empty"):
        assert messages.get(key), f"{key} 分支缺少用户可读提示"


def test_rejected_or_throttled_login_never_yields_a_token() -> None:
    """口令被拒/限流/异常时绝不能返回 token——这是"提示登录成功却处处 401"的根因。"""
    cases = [
        # (状态码, exchangedToken, fallbackToken)
        (401, "", "集体口令"),
        (403, "", "集体口令"),
        (429, "", "集体口令"),
        (400, "", "集体口令"),
        (500, "", "集体口令"),
        # 票据路径没有可回退的原口令：后端不支持兑换同样算失败
        (404, "", ""),
        (503, "", ""),
        # 2xx 但响应体里没有 token，也不能凭空放行
        (200, "", ""),
    ]
    payload = _run_session_exchange_module(
        f"const cases = {json.dumps(cases)};\n"
        "console.log(JSON.stringify(cases.map(([s, e, f]) => "
        "m.resolveSessionExchange(s, { exchangedToken: e, fallbackToken: f }))));"
    )
    for (status, _, _), result in zip(cases, payload, strict=True):
        assert result["token"] == "", f"{status} 不该放行，却拿到 token：{result}"
        assert result["message"], f"{status} 失败时没有用户可读提示"


def test_only_exchanged_or_unsupported_fallback_may_proceed() -> None:
    """放行只有两条路：换票成功，或后端不支持兑换时回退原口令。"""
    payload = _run_session_exchange_module(
        "const out = {};\n"
        "out.exchanged = m.resolveSessionExchange(200, { exchangedToken: 'session-1' });\n"
        "out.exchangedFallback = m.resolveSessionExchange(200, { exchangedToken: '', fallbackToken: 'raw' });\n"
        "out.unsupported = m.resolveSessionExchange(503, { fallbackToken: 'raw' });\n"
        "console.log(JSON.stringify(out));"
    )
    assert payload["exchanged"] == {"token": "session-1", "message": ""}
    assert payload["exchangedFallback"] == {"token": "raw", "message": ""}
    assert payload["unsupported"] == {"token": "raw", "message": ""}


def test_bootstrap_access_delegates_to_the_resolver() -> None:
    """main.js 不得再自带状态码兜底：放行判定只有一个来源。"""
    assert 'from "./session-exchange.js' in MAIN_JS, "main.js 未引入换票判定模块"
    block = MAIN_JS.split("async function bootstrapAccess()")[1].split("\nasync function ")[0]
    assert block.count("resolveSessionExchange(") == 2, "口令与票据两条路径都要走统一判定"
    # 内联状态码分支必须彻底消失，否则判定会分叉
    for banned in ("response.status ===", 'outcome === "exchanged"', "rejected"):
        assert banned not in block, f"bootstrapAccess 仍在自行判定换票结果：{banned}"
    # 拿不到 token 就必须重新弹口令输入并中止，不能写会话或提示成功
    for guard in (r"if \(!result\.token\) \{", r"if \(!ticketResult\.token\) \{"):
        match = re.search(guard + r"[^}]*\}", block)
        assert match, f"缺少失败拦截：{guard}"
        body = match.group(0)
        assert "promptForTokenAfterFailure" in body, f"{guard} 未引导重新输入口令"
        assert "return;" in body, f"{guard} 未中止后续登录流程"
        assert "storeAccessToken" not in body, f"{guard} 失败分支仍写入会话"


def test_access_token_write_is_guarded() -> None:
    block = MAIN_JS.split("function storeAccessToken(")[1].split("\n}\n")[0]
    assert "try" in block and "catch" in block, "sessionStorage 写入未做异常保护"


def test_failed_login_opens_the_token_dialog() -> None:
    block = MAIN_JS.split("async function promptForTokenAfterFailure(")[1].split("\n}\n")[0]
    assert "requestAccessToken" in block


def test_dialog_exchange_shares_one_status_table() -> None:
    """手动输入口令的兑换也要走统一判定：限流不能报成"口令不正确"。

    旧实现在 access.js 里另抄了一份状态码表，429 会被说成口令错误，
    用户只会反复重试，越试越被限流。
    """
    access_js = (STATIC / "js" / "access.js").read_text(encoding="utf-8")
    assert 'from "./session-exchange.js' in access_js, "access.js 未复用统一判定"
    block = access_js.split("async function exchangeForSession(")[1].split("\n}\n")[0]
    assert "classifySessionExchange(" in block
    assert "response.status === 503" not in block, "仍在维护第二份状态码表"
    # 失败必须抛错让调用方提示重试，不能悄悄回退成原口令
    assert "throw new Error" in block


# ── 扩展名徽标：认不出时不能冒充 MP4 ──────────────────────────────────
def test_extension_badge_does_not_claim_mp4() -> None:
    assert '<span id="fileExtBadge">MP4</span>' not in INDEX_HTML
    block = MAIN_JS.split("if (dom.fileExtBadge)")[1].split("}\n")[0]
    assert '"MP4"' not in block, "认不出扩展名时仍回退成 MP4"
