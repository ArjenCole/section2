"""AI 面板 Markdown：表格紧贴上一段文字时补空行，否则整张表退化成一行竖线。

Qt 的 QTextBrowser.setMarkdown 走 md4c，规则同 CommonMark/GFM：表头紧跟在
段落文字下一行会被当成段落续行，`| 标段 | 完成情况 |` 就只剩一串竖线。
"""

from __future__ import annotations

from app.views.panels.ai_panel import _MessageBubble, _ensure_table_separation

#: 模型实际给出的写法：说明文字下一行直接是表头（中间没有空行）
LEAD_IN_TABLE = """各标段完成情况
| 标段 | 完成情况 |
|---|---|
| 加油站 | 全部 6 个单位工程完成 |
| 浔阳西路 | 尚未录入 |
"""


def test_table_after_paragraph_gets_blank_line() -> None:
    fixed = _ensure_table_separation(LEAD_IN_TABLE)
    assert fixed.startswith("各标段完成情况\n\n| 标段 | 完成情况 |\n|---|---|")


def test_already_separated_table_is_untouched() -> None:
    text = "各标段完成情况\n\n| 标段 | 完成情况 |\n|---|---|\n| 加油站 | 完成 |\n"
    assert _ensure_table_separation(text) == text


def test_table_at_message_start_is_untouched() -> None:
    text = "| 标段 | 完成情况 |\n|---|---|\n| 加油站 | 完成 |\n"
    assert _ensure_table_separation(text) == text


def test_table_following_table_is_untouched() -> None:
    """表格接表格是歧义写法（后表头其实是前表的数据行），不擅自插空行。"""
    text = "| a | b |\n|---|---|\n| c | d |\n| e | f |\n|---|---|\n"
    assert _ensure_table_separation(text) == text


def test_thematic_break_is_not_a_table_delimiter() -> None:
    """光秃秃的「---」（分隔线 / setext 标题下划线）不能被当成表格分隔行。"""
    text = "各标段完成情况\n---\n"
    assert _ensure_table_separation(text) == text


def test_message_bubble_renders_table(qapp) -> None:
    """真实控件路径：补空行后 QTextDocument 里必须出现 <table>。"""
    bubble = _MessageBubble("ai", LEAD_IN_TABLE)
    html = bubble._content_view.document().toHtml()
    assert "<table" in html
