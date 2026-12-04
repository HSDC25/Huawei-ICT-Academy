"""移动端素材信息区不得被长文件名撑破视口。

2026-12-06 用户报障：移动端上传视频前显示正常，上传后右侧被裁
（文件名 / 规格 / 体积 / 置信度全部超出右边缘）。

根因是**两层 CSS Grid 的 `auto` 最小尺寸**：
1. `.workspace-grid` 窄屏 `grid-template-columns: 1fr`
   —— `1fr` 等于 `minmax(auto, 1fr)`，`auto` 取内容的 min-content。
2. `.source-facts` 只写 `display: grid` 没声明列
   —— 隐式单列就是 `auto`，同样取 min-content。

配合 `.source-facts strong` 的 `white-space: nowrap`，长文件名把 min-content
撑大，轨道被撑破视口。`text-overflow: ellipsis` 救不了——它是在轨道**已被撑开
之后**才裁的。

注意 `body { overflow-x: hidden }` 会让 `documentElement.scrollWidth` 始终等于
视口宽度，所以"文档横向溢出"这类检测完全测不出这个 bug；必须比对元素的
`getBoundingClientRect().right` 与视口宽度。

本文件只锁静态事实（CSS 必须用 minmax(0,1fr) / min-width:0），行为由
Playwright 实测覆盖（390/360/320px × 1~3.2 倍字号 × 长短文件名）。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CSS = (ROOT / "static" / "styles.css").read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    """取包含某选择器的首个规则块内容（不含嵌套块）。

    选择器可能出现在合并规则里（如 `.source-facts div,\\n.report-list div {`），
    所以不要求行首锚定，只要块的选择器部分包含它即可。
    """
    match = re.search(
        rf"^([^{{}}]*?{re.escape(selector)}[^{{}}]*?)\{{([^}}]*)\}}", CSS, re.M
    )
    assert match, f"找不到 {selector} 的规则"
    return match.group(2)


def test_source_facts_declares_zero_min_column() -> None:
    """`.source-facts` 必须显式 `minmax(0, 1fr)`。

    只写 `display: grid` 时隐式单列是 `auto`（= min-content），长文件名会撑破。
    """
    block = _rule(".source-facts")
    assert "grid-template-columns" in block, (
        ".source-facts 未声明列，隐式单列是 auto，长内容会撑破面板"
    )
    assert "minmax(0, 1fr)" in block, (
        ".source-facts 的列必须是 minmax(0, 1fr)，不能是 1fr 或 auto"
    )


def test_narrow_workspace_grid_uses_zero_min_column() -> None:
    """窄屏 `.workspace-grid` 的单列必须是 `minmax(0, 1fr)`。

    `1fr` = `minmax(auto, 1fr)`，auto 最小尺寸取内容 min-content，
    是本次故障的第一层根因。
    """
    offenders = []
    for match in re.finditer(r"\.workspace-grid\s*\{([^}]*)\}", CSS):
        block = match.group(1)
        cols = re.search(r"grid-template-columns:\s*([^;]+);", block)
        if not cols:
            continue
        value = cols.group(1).strip()
        # 允许桌面端的多列写法（已含 minmax），拒绝裸 1fr / auto
        if value in {"1fr", "auto"}:
            offenders.append(value)
    assert not offenders, f".workspace-grid 出现会撑破的列定义：{offenders}"


def test_fact_rows_and_values_allow_shrinking() -> None:
    """事实行与其值必须能收缩，否则省略号永远不出现。

    flex / grid item 默认 `min-width: auto`，会拒绝收缩到内容以下。
    """
    row = _rule(".source-facts div")
    assert "min-width: 0" in row, ".source-facts div 缺 min-width:0，flex 行拒绝收缩"

    value = _rule(".source-facts strong")
    assert "min-width: 0" in value, ".source-facts strong 缺 min-width:0，省略号不会生效"
    assert "text-overflow: ellipsis" in value, "长值应省略而非撑破"
    assert "white-space: nowrap" in value


def test_confidence_value_can_shrink() -> None:
    """置信度百分比在极大字号下不能顶破 `.block-head`。"""
    block = _rule(".confidence-block strong")
    assert "min-width: 0" in block, "置信度数值缺 min-width:0，极大字号下会溢出"
    assert "text-overflow: ellipsis" in block


def test_no_bare_single_fr_columns_in_narrow_media() -> None:
    """所有媒体查询里的单列网格都应写成 `minmax(0, 1fr)`。

    泛化检查：避免其它单列网格将来踩同一个坑。
    """
    offenders = []
    for media in re.finditer(r"@media[^{]*\{(.*?)\n\}", CSS, re.S):
        body = media.group(1)
        for m in re.finditer(r"grid-template-columns:\s*1fr\s*;", body):
            line_no = CSS[: media.start(1) + m.start()].count("\n") + 1
            offenders.append(line_no)
    assert not offenders, (
        f"媒体查询里仍有裸 1fr 单列（行号 {offenders}），"
        "auto 最小尺寸会取 min-content 撑破视口"
    )
