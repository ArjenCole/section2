"""AI 操作确认对话框（复刻 Quotor views/dialogs/ai_confirm_dialog.py）。

Agent 要执行写操作（改工程量、删构件、改原则…）时先弹本窗让用户确认，
展示操作类型、目标、摘要与变更详情。

布局（尺寸与 Quotor 一致：宽 480、正文边距 20/16/20/16、行距 12）：

    ┌──────────────────────────────────┐
    │  AI 操作确认                      │
    ├──────────────────────────────────┤
    │  AI 助手请求执行以下操作：         │
    │  ┌────────────────────────────┐  │
    │  │ 操作: 套定额                │  │
    │  │ 目标: 清单 #123（平整场地）  │  │
    │  │ 摘要: …                     │  │
    │  │ 变更详情:                   │  │
    │  │  • 定额编码: 01-1-1-5       │  │
    │  └────────────────────────────┘  │
    │  提示：此操作可通过 Ctrl+Z 撤销    │
    │              [执行]    [取消]     │
    └──────────────────────────────────┘

与 Quotor 的差异：本项目的 ``confirm_policy.make_preview`` 把变更详情组织成
``"字段 = 值"`` 的字符串列表（Quotor 是 ``{"label", "value"}`` 字典列表），
这里两种都接受，字符串按整行渲染。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.resources.qss.theme import ThemeManager
from app.views.widgets.frameless_dialog import FramelessDialog
from app.views.widgets.platform_buttons import (
    CANCEL_TEXT,
    DialogButtonSpec,
    add_dialog_buttons,
)

#: 确认窗固定宽度（Quotor 同款：480px，高度随内容自适应）
_DIALOG_WIDTH = 480


def _detail_text(item: Any) -> str:
    """把一条变更详情统一成一行文字（字符串 / {"label","value"} 都接受）。"""
    if isinstance(item, dict):
        label = str(item.get("label") or "").strip()
        value = str(item.get("value") or "").strip()
        if label and value:
            return f"{label}: {value}"
        return label or value
    return str(item)


class AiConfirmDialog(FramelessDialog):
    """AI 写操作确认窗。

    Args:
        preview: 操作预览字典（见 ``agent.confirm_policy.make_preview``）：
            - ``action``: 操作名称（如 "套定额"）
            - ``target``: 操作目标描述
            - ``summary``: 一句话总结
            - ``details``: 变更详情列表（字符串或 ``{"label","value"}``）
            - ``risk``: 可选，风险提示
        parent: 父窗口
    """

    def __init__(
        self,
        preview: dict[str, Any],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, "AI 操作确认")
        self._preview = preview
        self._setup_ui()
        self.setModal(True)
        # 宽度固定 480、高度随内容自适应（Quotor 同款）。
        # 注意不能用 Quotor 的 ``resize(480, 0)``：QDialog 会把 0 高度夹到
        # 布局的 minimumSize（长参数换行后比 sizeHint 矮 50px），卡片底部
        # 会被裁掉。先锁宽度再 adjustSize，拿到的才是内容的自然高度。
        self.setFixedWidth(_DIALOG_WIDTH)
        self.adjustSize()

    def _setup_ui(self) -> None:
        layout = self.bodyLayout()
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)

        # 用显式主题色而非 palette()：主题只同步 QSS，暗色下 palette 仍是浅色
        colors = ThemeManager.instance().current()

        warn_label = QLabel("AI 助手请求执行以下操作：")
        warn_label.setStyleSheet("font-size: 13px; font-weight: 600;")
        layout.addWidget(warn_label)

        info_frame = QFrame()
        info_frame.setObjectName("AiConfirmInfoFrame")
        info_frame.setStyleSheet(
            f"QFrame#AiConfirmInfoFrame {{ background: {colors.bg_hover}; "
            f"border: 1px solid {colors.border}; "
            "border-radius: 6px; padding: 12px; }"
        )
        info_layout = QVBoxLayout(info_frame)
        info_layout.setContentsMargins(12, 10, 12, 10)
        info_layout.setSpacing(6)

        action = str(self._preview.get("action") or "")
        target = str(self._preview.get("target") or "")
        summary = str(self._preview.get("summary") or "")

        if action:
            row = QLabel(f"<b>操作:</b> {action}")
            row.setWordWrap(True)
            info_layout.addWidget(row)
        if target:
            row = QLabel(f"<b>目标:</b> {target}")
            row.setWordWrap(True)
            info_layout.addWidget(row)
        if summary:
            row = QLabel(f"<b>摘要:</b> {summary}")
            row.setWordWrap(True)
            info_layout.addWidget(row)

        details = self._preview.get("details") or []
        if details:
            info_layout.addWidget(QLabel("<b>变更详情:</b>"))
            for item in details:
                text = _detail_text(item)
                if not text:
                    continue
                detail_row = QLabel(f"  • {text}")
                detail_row.setWordWrap(True)
                detail_row.setStyleSheet(f"color: {colors.text_primary};")
                info_layout.addWidget(detail_row)

        batch_changes = self._preview.get("batch_changes") or []
        if batch_changes:
            info_layout.addWidget(
                QLabel(f"<b>批量变更 ({len(batch_changes)} 项):</b>")
            )
            # 超过 20 条只显示前 20 条 + 摘要（与 Quotor 一致，避免窗体撑爆）
            for item in batch_changes[:20]:
                change_row = QLabel(
                    f"  • {item.get('target', '')}: "
                    f"{item.get('old_value', '')} → {item.get('new_value', '')}"
                )
                change_row.setWordWrap(True)
                change_row.setStyleSheet(f"color: {colors.text_primary};")
                info_layout.addWidget(change_row)
            if len(batch_changes) > 20:
                more_label = QLabel(
                    f"  ...共 {len(batch_changes)} 项变更，已显示前 20 项"
                )
                more_label.setStyleSheet(
                    f"color: {colors.text_secondary}; font-size: 12px;"
                )
                info_layout.addWidget(more_label)

        risk = str(self._preview.get("risk") or "")
        if risk:
            risk_label = QLabel(f"⚠️ {risk}")
            risk_label.setStyleSheet(
                f"color: {colors.warning}; font-weight: 500;"
            )
            risk_label.setWordWrap(True)
            info_layout.addWidget(risk_label)

        layout.addWidget(info_frame)

        undo_hint = QLabel("提示：此操作可通过 Ctrl+Z 撤销")
        undo_hint.setStyleSheet(
            f"color: {colors.text_secondary}; font-size: 12px;"
        )
        layout.addWidget(undo_hint)

        # 底部按钮行（平台标准：Windows 执行在左 / macOS 取消在左；执行为主色默认按钮）
        button_row = QHBoxLayout()
        add_dialog_buttons(
            button_row,
            [
                DialogButtonSpec("执行", "accept", on_click=self.accept, default=True),
                DialogButtonSpec(CANCEL_TEXT, "reject", on_click=self.reject),
            ],
        )
        layout.addLayout(button_row)
