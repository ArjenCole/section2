"""无边框对话框基类与统一消息框。

为所有弹出窗体提供统一风格：
- 去除系统标题栏与边框（Qt.FramelessWindowHint）+ 自定义标题栏（支持拖拽）
- Windows/Linux 完全自绘圆角与外阴影（不调用 DWM 圆角、不依赖系统阴影），
  Win10/Win11 外观一致；macOS 保留原生窗口边框（见 mac_window.py）
- :class:`FramelessMessageBox` 提供与 QMessageBox 一致的静态方法 API，
  图标为 Lucide SVG 着色渲染，标准按钮的文案/顺序/默认按钮/对齐按平台
  规范统一由 platform_buttons 安排，全项目统一用它替换 QMessageBox。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.views.widgets.mac_window import apply_mac_window_chrome, is_mac
from app.views.widgets.platform_buttons import (
    CANCEL_TEXT,
    DialogButtonSpec,
    OK_TEXT,
    add_dialog_buttons,
)
from app.views.widgets.rounded_window import RoundedWindowHelper

# 消息框正文超出限高时使用的纵向滚动条宽度（显式设置，样式与占位宽度保持一致）
_SCROLL_BAR_WIDTH = 12

# 消息框按钮文案映射（StandardButton → 中文）
_BUTTON_TEXT = {
    QMessageBox.StandardButton.Ok: "确定",
    QMessageBox.StandardButton.Cancel: "取消",
    QMessageBox.StandardButton.Yes: "是",
    QMessageBox.StandardButton.No: "否",
    QMessageBox.StandardButton.Save: "保存",
    QMessageBox.StandardButton.Discard: "不保存",
    QMessageBox.StandardButton.Close: "关闭",
    QMessageBox.StandardButton.Abort: "中止",
    QMessageBox.StandardButton.Retry: "重试",
    QMessageBox.StandardButton.Ignore: "忽略",
    QMessageBox.StandardButton.Apply: "应用",
    QMessageBox.StandardButton.Reset: "重置",
    QMessageBox.StandardButton.RestoreDefaults: "恢复默认",
    QMessageBox.StandardButton.Help: "帮助",
    QMessageBox.StandardButton.SaveAll: "全部保存",
    QMessageBox.StandardButton.YesAll: "全是",
    QMessageBox.StandardButton.NoAll: "全否",
}

# 图标：Lucide SVG（currentColor 运行时着色），path 与 Quotor resources/icons 一致
_ICON_BODIES = {
    "info": '<circle cx="12" cy="12" r="10" /><path d="M12 16v-4" /><path d="M12 8h.01" />',
    "alert-circle": (
        '<circle cx="12" cy="12" r="10" /><line x1="12" x2="12" y1="8" y2="12" />'
        '<line x1="12" x2="12.01" y1="16" y2="16" />'
    ),
    "help-circle": (
        '<circle cx="12" cy="12" r="10" />'
        '<path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" /><path d="M12 17h.01" />'
    ),
    # Lucide book-open：帮助菜单「使用手册」
    "book-open": (
        '<path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z" />'
        '<path d="M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z" />'
    ),
    "moon": (
        '<path d="M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803'
        'a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401" />'
    ),
    "sun": (
        '<circle cx="12" cy="12" r="4" /><path d="M12 2v2" /><path d="M12 20v2" />'
        '<path d="m4.93 4.93 1.41 1.41" /><path d="m17.66 17.66 1.41 1.41" />'
        '<path d="M2 12h2" /><path d="M20 12h2" /><path d="m6.34 17.66-1.41 1.41" />'
        '<path d="m19.07 4.93-1.41 1.41" />'
    ),
    "folder": '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z" />',
    "folder-open": (
        '<path d="m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4'
        'a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2" />'
    ),
    "folder-plus": (
        '<path d="M12 10v6" /><path d="M9 13h6" />'
        '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4'
        'a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z" />'
    ),
    "file-text": (
        '<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12'
        'a2 2 0 0 1-2 2z" /><path d="M14 2v5a1 1 0 0 0 1 1h5" /><path d="M10 9H8" />'
        '<path d="M16 13H8" /><path d="M16 17H8" />'
    ),
    "file-plus": (
        '<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12'
        'a2 2 0 0 1-2 2z" /><path d="M14 2v5a1 1 0 0 0 1 1h5" /><path d="M9 15h6" /><path d="M12 18v-6" />'
    ),
    "save": (
        '<path d="M15.2 3a2 2 0 0 1 1.4.6l3.8 3.8a2 2 0 0 1 .6 1.4V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5'
        'a2 2 0 0 1 2-2z" /><path d="M17 21v-7a1 1 0 0 0-1-1H8a1 1 0 0 0-1 1v7" /><path d="M7 3v4a1 1 0 0 0 1 1h7" />'
    ),
    "plus": '<path d="M5 12h14" /><path d="M12 5v14" />',
    "panel-right": (
        '<rect x="4" y="6" width="15" height="13" rx="2" /><path d="M12 6v13" />'
        '<path d="M18 3l1 2 2 1-2 1-1 2-1-2-2-1 2-1z" />'
    ),
    "chevron-up": '<path d="m18 15-6-6-6 6" />',
    "chevron-down": '<path d="m6 9 6 6 6-6" />',
    "chevron-left": '<path d="m15 18-6-6 6-6" />',
    "chevron-right": '<path d="m9 18 6-6-6-6" />',
    # 格式刷：T 形把手 / 金属箍沿用原造型；刷毛是贴着金属箍下沿的矩形块，
    # 外缘带一点弧度（模拟刷毛），不再是只画左半的开口轮廓
    "paintbrush": (
        '<path d="M18.376 2.622a1 1 0 1 1 3.002 3.002L17.36 9.643a.5.5 0 0 0 0 .707l.944.944'
        'a2.41 2.41 0 0 1 0 3.408l-.944.944a.5.5 0 0 1-.707 0L8.354 7.348a.5.5 0 0 1 0-.707'
        'l.944-.944a2.41 2.41 0 0 1 3.408 0l.944.944a.5.5 0 0 0 .707 0Z" />'
        '<path d="M8.354 7.348 15.472 15.646 10.16 20.2Q5.95 16.75 3.04 11.91Z" />'
    ),
    "settings": (
        '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08'
        'a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09'
        'a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20'
        'a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73'
        'l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73'
        'l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z" />'
        '<circle cx="12" cy="12" r="3" />'
    ),
    "refresh-cw": (
        '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8" />'
        '<path d="M21 3v5h-5" /><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16" />'
        '<path d="M8 16H3v5" />'
    ),
    # 剪切 / 复制 / 粘贴（Lucide scissors / copy / clipboard）
    "scissors": (
        '<circle cx="6" cy="6" r="3" /><path d="M8.12 8.12 12 12" />'
        '<path d="M20 4 8.12 15.88" /><circle cx="6" cy="18" r="3" />'
        '<path d="M14.8 14.8 20 20" />'
    ),
    "copy": (
        '<rect width="14" height="14" x="8" y="8" rx="2" ry="2" />'
        '<path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2" />'
    ),
    "clipboard": (
        '<rect width="8" height="4" x="8" y="2" rx="1" ry="1" />'
        '<path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6'
        'a2 2 0 0 1 2-2h2" />'
    ),
    # 撤销 / 重做（Lucide undo / redo，与 brackets2 同款路径）
    "undo": (
        '<path d="M3 7v6h6" />'
        '<path d="M21 17a9 9 0 0 0-9-9 9 9 0 0 0-6 2.3L3 13" />'
    ),
    "redo": (
        '<path d="M21 7v6h-6" />'
        '<path d="M3 17a9 9 0 0 1 9-9 9 9 0 0 1 6 2.3L21 13" />'
    ),
    # AI 面板「上传文件」按钮（Lucide paperclip）
    "paperclip": (
        '<path d="m16 6-8.414 8.586a2 2 0 0 0 2.829 2.829l8.414-8.586'
        'a4 4 0 1 0-5.657-5.657l-8.379 8.551a6 6 0 1 0 8.485 8.485l8.379-8.551" />'
    ),
    # 文件关联（Lucide link）：两段锁链，菜单里的「关联 .stn2 工程文件」用
    "link": (
        '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />'
        '<path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />'
    ),
    # 工程量明细表「展开 / 收起表格」：表格轮廓（含表头线）+ 下方折叠箭头，
    # 向下 = 展开多出行、向上 = 收起只剩清单项目行
    "table-expand": (
        '<rect width="18" height="9" x="3" y="2" rx="2" />'
        '<path d="M3 6h18" />'
        '<path d="m8 15 4 4 4-4" />'
    ),
    "table-collapse": (
        '<rect width="18" height="9" x="3" y="2" rx="2" />'
        '<path d="M3 6h18" />'
        '<path d="m8 19 4-4 4 4" />'
    ),
    # 导出 EXCEL（brackets2 同款）：折角页面 + 前景 Excel 绿磁贴（白 X），
    # 磁贴/白 X 带显式颜色，亮暗主题都保持 Office 文件图标的样子
    "export-excel": (
        '<path d="M6 2h9l5 5v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2z" stroke-width="1.8"/>'
        '<path d="M15 2v3a2 2 0 0 0 2 2h3" stroke-width="1.8"/>'
        '<rect x="2" y="8" width="13" height="12" rx="2.5" fill="#21A366" stroke="none"/>'
        '<path d="m5.7 11.4 5.6 5.6" stroke="#FFFFFF" stroke-width="2.3"/>'
        '<path d="m11.3 11.4-5.6 5.6" stroke="#FFFFFF" stroke-width="2.3"/>'
    ),
}

_ICON_SVG = {
    QMessageBox.Icon.Information: "info",
    QMessageBox.Icon.Warning: "alert-circle",
    QMessageBox.Icon.Critical: "alert-circle",
    QMessageBox.Icon.Question: "help-circle",
}

# 图标颜色亮暗主题同色
_ICON_COLOR = {
    QMessageBox.Icon.Information: "#3B82F6",
    QMessageBox.Icon.Warning: "#F59E0B",
    QMessageBox.Icon.Critical: "#EF4444",
    QMessageBox.Icon.Question: "#3B82F6",
}

# 禁用态图标的整体不透明度（brackets2 load_icon 同款：原色变淡，不转灰）
_DISABLED_ICON_OPACITY = 0.25

# 按钮显示顺序的输入池：肯定操作在前 → 破坏性居中 → 取消/关闭最后。
# 实际视觉顺序按平台重排（platform_buttons.ordered）。
_ALL_BUTTONS = [
    QMessageBox.StandardButton.Save,
    QMessageBox.StandardButton.SaveAll,
    QMessageBox.StandardButton.Yes,
    QMessageBox.StandardButton.YesAll,
    QMessageBox.StandardButton.Ok,
    QMessageBox.StandardButton.Apply,
    QMessageBox.StandardButton.Retry,
    QMessageBox.StandardButton.Ignore,
    QMessageBox.StandardButton.Discard,
    QMessageBox.StandardButton.No,
    QMessageBox.StandardButton.NoAll,
    QMessageBox.StandardButton.Abort,
    QMessageBox.StandardButton.Reset,
    QMessageBox.StandardButton.RestoreDefaults,
    QMessageBox.StandardButton.Close,
    QMessageBox.StandardButton.Cancel,
    QMessageBox.StandardButton.Help,
]

# StandardButton → 平台排序角色：accept=肯定动作（默认按钮，Windows 最左 /
# mac 最右）、reject=取消/关闭（dismiss）、other=其余辅助动作。
_STANDARD_BUTTON_ROLES = {
    QMessageBox.StandardButton.Ok: "accept",
    QMessageBox.StandardButton.Yes: "accept",
    QMessageBox.StandardButton.YesAll: "accept",
    QMessageBox.StandardButton.Save: "accept",
    QMessageBox.StandardButton.SaveAll: "accept",
    QMessageBox.StandardButton.Apply: "accept",
    QMessageBox.StandardButton.Retry: "other",
    QMessageBox.StandardButton.Ignore: "other",
    QMessageBox.StandardButton.Discard: "other",
    QMessageBox.StandardButton.No: "other",
    QMessageBox.StandardButton.NoAll: "other",
    QMessageBox.StandardButton.Reset: "other",
    QMessageBox.StandardButton.RestoreDefaults: "other",
    QMessageBox.StandardButton.Help: "other",
    QMessageBox.StandardButton.Abort: "reject",
    QMessageBox.StandardButton.Close: "reject",
    QMessageBox.StandardButton.Cancel: "reject",
}


def load_icon(name: str, color: str, size: int = 24) -> QIcon:
    """把内置 Lucide SVG 按 color 着色渲染成 QIcon（供菜单/工具栏动作复用）。

    禁用态显式补一张同色 25% 不透明度的位图（brackets2 ``load_icon`` 同款）：
    只给 Normal 位图时 Qt 会按当前样式自动生成禁用图标，颜色被转成中性灰，
    工具栏按钮置灰时与 brackets2 的观感不一致；显式位图则保持原色、只是变淡。
    """
    body = _ICON_BODIES[name]
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" '
        'fill="none" stroke="{color}" stroke-width="2" stroke-linecap="round" '
        'stroke-linejoin="round">{body}</svg>'.format(color=color, body=body)
    )
    renderer = QSvgRenderer(svg.encode("utf-8"))

    def _render(opacity: float) -> QPixmap:
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setOpacity(opacity)
        renderer.render(painter)
        painter.end()
        return pixmap

    icon = QIcon(_render(1.0))
    icon.addPixmap(
        _render(_DISABLED_ICON_OPACITY), QIcon.Mode.Disabled, QIcon.State.Off
    )
    return icon


def _make_close_icon(color: str) -> QIcon:
    """绘制关闭按钮 X 图标。"""
    size = 16
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(QPen(QColor(color), 1.6))
    painter.drawLine(4, 4, size - 4, size - 4)
    painter.drawLine(size - 4, 4, 4, size - 4)
    painter.end()
    return QIcon(pm)


class _DialogCloseButton(QToolButton):
    """对话框关闭按钮：悬停时切换图标颜色。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("WindowBtn")
        self.setProperty("kind", "close")
        self.setFixedSize(46, 36)
        self._normal_color = "#C0C0C0"
        self._hover_color = "#FFFFFF"
        self._hovered = False
        self._refresh()

    def set_colors(self, normal: str, hover: str) -> None:
        self._normal_color = normal
        self._hover_color = hover
        self._refresh()

    def _refresh(self) -> None:
        self.setIcon(_make_close_icon(self._hover_color if self._hovered else self._normal_color))

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        self._refresh()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        self._refresh()
        super().leaveEvent(event)


class DialogTitleBar(QFrame):
    """对话框自定义标题栏（标题 + 关闭按钮，支持拖拽移动）。"""

    def __init__(self, title: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("FramelessTitleBar")
        self.setFixedHeight(36)

        self._pressed = False
        self._drag_offset: QPoint | None = None

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 0, 0)
        layout.setSpacing(8)

        self._title_label = QLabel(title)
        self._title_label.setProperty("role", "dialog-title")
        # 透传鼠标事件到标题栏，点标题文字也能拖拽
        self._title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(self._title_label, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch(1)

        self._btn_close = _DialogCloseButton(self)
        layout.addWidget(self._btn_close)
        self._btn_close.clicked.connect(self._on_close)

        self._apply_theme()

    def set_title(self, title: str) -> None:
        self._title_label.setText(title)

    def _apply_theme(self) -> None:
        from app.resources.qss.theme import ThemeManager

        colors = ThemeManager.instance().current()
        self._btn_close.set_colors(colors.text_primary, colors.text_inverse)

    def refresh_theme(self) -> None:
        self._apply_theme()

    def _on_close(self) -> None:
        window = self.window()
        if window is not None:
            window.close()

    # --- 拖拽移动 ---
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            window = self.window()
            if window is not None:
                self._pressed = True
                self._drag_offset = (
                    event.globalPosition().toPoint() - window.frameGeometry().topLeft()
                )
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._pressed or self._drag_offset is None:
            return
        window = self.window()
        if window is not None:
            window.move(event.globalPosition().toPoint() - self._drag_offset)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._pressed = False
        self._drag_offset = None
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        event.accept()


class FramelessDialog(QDialog):
    """无边框对话框基类：子类向 bodyLayout() 添加内容。"""

    def __init__(self, parent: QWidget | None = None, title: str = "") -> None:
        super().__init__(parent)
        # 注意：这里刻意不设 WA_DeleteOnClose——它经 QDialog.done() 内部的
        # close() 触发 deferred delete，嵌套 exec 循环一退出（即 exec() 返回到
        # 调用方之前）就把 C++ 析构掉，``wizard.values()`` 这类"exec 返回后读
        # 控件"的调用会 RuntimeError（2026-10-31 新建工程报错）。确定性销毁
        # 统一放在 done() 里用 0ms 定时器排期，见 done() 的注释。
        self._mac = is_mac()
        if self._mac:
            # mac：保留原生标题栏（红绿灯 + 标题文字同一行，Apple HIG），只留关闭红绿灯
            self.setWindowFlags(Qt.WindowType.Window)
        else:
            self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
            # Windows/Linux：完全自绘圆角与阴影（不调用 Win11 DWM），Win10/11 外观一致
            self._rounded = RoundedWindowHelper.install(self)

        self._title_bar = None if self._mac else DialogTitleBar(title, self)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        if self._title_bar is not None:
            outer.addWidget(self._title_bar)

        self._body = QWidget()
        self._body.setObjectName("FramelessDialogBody")
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(self._body, stretch=1)

        if self._mac:
            # 与主窗体同一套标题栏：透明标题栏 + 红绿灯 + 系统标题文字；
            # 内容从标题栏下方开始（Qt 安全区内边距），先创建原生句柄并隐藏多余红绿灯
            self.winId()
            apply_mac_window_chrome(self, close_only=True)
            self._mac_chrome_reapplied = False
        self.setWindowTitle(title)

    def bodyLayout(self) -> QVBoxLayout:
        return self._body_layout

    def setWindowTitle(self, title: str) -> None:  # noqa: N802 - Qt 命名
        super().setWindowTitle(title)
        if self._title_bar is not None:
            self._title_bar.set_title(title)

    def done(self, result: int) -> None:  # noqa: N802 - Qt 命名
        """accept()/reject() 的统一收尾漏斗：收尾后排期销毁。

        QDialog.done() 覆盖 accept/reject/点 X（closeEvent 默认走 reject）三条
        收尾路径。这里不能用 ``deleteLater()``：deferred delete 的语义是"嵌套
        事件循环一退出就析构"，exec() 还没返回到调用方 C++ 就没了——
        ``wizard.values()`` 这类"exec 返回后读控件"的调用直接 RuntimeError
        （2026-10-31 新建工程报错）。0ms 定时器是普通事件，嵌套循环退出时不
        派发，析构推迟到调用方栈完全回到主循环之后。
        """
        super().done(result)
        QTimer.singleShot(0, self, self.deleteLater)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if self._mac:
            if not getattr(self, "_mac_chrome_reapplied", True):
                # show 时 Qt 会按窗口标志重置 NSWindow 装饰，这里补一次（幂等）
                self._mac_chrome_reapplied = True
                apply_mac_window_chrome(self, close_only=True)
            self._mac_fit_safe_area()
            # 安全区边距在本轮事件循环才更新到位，延迟再校一次（绑定接收者，
            # 窗体销毁后挂起回调自动取消，避免打到已删除对象）
            QTimer.singleShot(0, self, self._mac_fit_safe_area)
        super().showEvent(event)

    def _mac_fit_safe_area(self) -> None:
        """fullSizeContentView 的安全区内边距（标题栏高度）会把布局压下 28pt，
        但 sizeHint 不含它——不加高窗口，底部按钮就会被窗口边缘裁掉。"""
        handle = self.windowHandle()
        if handle is None:
            return
        extra = handle.safeAreaMargins().top()
        if not extra:
            return
        needed = self.sizeHint().height() + extra
        if self.height() < needed:
            self.resize(self.width(), needed)


class FramelessMessageBox(FramelessDialog):
    """无边框消息框：与 QMessageBox 一致的静态方法 API，可直接替换。"""

    # === 重新导出 QMessageBox 常量 ===
    StandardButton = QMessageBox.StandardButton
    ButtonRole = QMessageBox.ButtonRole
    Icon = QMessageBox.Icon

    NoIcon = QMessageBox.Icon.NoIcon
    Information = QMessageBox.Icon.Information
    Warning = QMessageBox.Icon.Warning
    Critical = QMessageBox.Icon.Critical
    Question = QMessageBox.Icon.Question

    NoButton = QMessageBox.StandardButton.NoButton
    Ok = QMessageBox.StandardButton.Ok
    Cancel = QMessageBox.StandardButton.Cancel
    Yes = QMessageBox.StandardButton.Yes
    No = QMessageBox.StandardButton.No
    Save = QMessageBox.StandardButton.Save
    Discard = QMessageBox.StandardButton.Discard
    Close = QMessageBox.StandardButton.Close
    Abort = QMessageBox.StandardButton.Abort
    Retry = QMessageBox.StandardButton.Retry
    Ignore = QMessageBox.StandardButton.Ignore
    Apply = QMessageBox.StandardButton.Apply
    Reset = QMessageBox.StandardButton.Reset
    RestoreDefaults = QMessageBox.StandardButton.RestoreDefaults
    Help = QMessageBox.StandardButton.Help
    SaveAll = QMessageBox.StandardButton.SaveAll
    YesAll = QMessageBox.StandardButton.YesAll
    NoAll = QMessageBox.StandardButton.NoAll

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent, "")
        self.setModal(True)
        self._result: QMessageBox.StandardButton = QMessageBox.StandardButton.NoButton
        self._buttons: QMessageBox.StandardButton = QMessageBox.StandardButton.NoButton
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = self.bodyLayout()
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)

        content = QHBoxLayout()
        content.setSpacing(12)
        self._icon_label = QLabel()
        self._icon_label.setFixedSize(24, 24)
        self._icon_label.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._text_label = QLabel()
        self._text_label.setWordWrap(True)
        self._text_label.setTextFormat(Qt.TextFormat.RichText)
        self._text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._text_label.setMinimumWidth(300)
        content.addWidget(self._icon_label, alignment=Qt.AlignmentFlag.AlignTop)
        content.addWidget(self._text_label, stretch=1)
        layout.addLayout(content)
        self._content_layout = content
        self._scroll: QScrollArea | None = None

        # 按钮行右对齐（Windows/macOS 对话框惯例一致），行首 stretch 由
        # add_dialog_buttons 负责；顺序与默认按钮按平台规范排布
        self._button_row = QHBoxLayout()
        self._button_row.setSpacing(8)
        layout.addLayout(self._button_row)

    def _set_icon(self, icon_type: QMessageBox.Icon) -> None:
        svg_name = _ICON_SVG.get(icon_type)
        if svg_name:
            color = _ICON_COLOR.get(icon_type, "#3B82F6")
            self._icon_label.setPixmap(load_icon(svg_name, color, 24).pixmap(24, 24))
        else:
            self._icon_label.clear()

    def _set_text(self, text: str) -> None:
        self._text_label.setText(text)
        self.adjustSize()

    def _fit_width(self, width: int, max_height: int | None = None) -> None:
        """按指定窗宽重排正文（长文本换行）；给定最大高度时，超出部分改为纵向滚动。"""
        self.setFixedWidth(width)
        text_width = self._text_width_for(width)
        self._set_text_block_size(text_width)
        if max_height is None:
            self.adjustSize()
            return
        chrome = self._chrome_height()
        content_height = max(self._icon_label.height(), self._text_label.height())
        if chrome + content_height <= max_height:
            # 正文放得下：窗体按内容定高，不建滚动区
            self.setFixedSize(width, chrome + content_height)
            return
        # 正文超高：移入滚动区；为滚动条预留宽度后重排（避免滚动条出现时再换行）
        self._set_text_block_size(max(120, text_width - self._scroll_bar_width()))
        scroll = self._ensure_scroll_area()
        scroll.setFixedHeight(max(self._icon_label.height(), max_height - chrome))
        # 直接定死窗体尺寸，不再依赖 adjustSize：布局的最小高度缓存是本轮才失效的，
        # 交给 adjustSize 会被旧的尺寸提示顶回去（窗体超出屏幕、滚动条落在屏幕外）
        self.setFixedSize(width, max_height)

    def _text_width_for(self, width: int) -> int:
        """给定窗宽时正文的换行宽度（扣掉左右内边距、图标与图标间距）。"""
        margins = self._body_layout.contentsMargins()
        return max(120, width - margins.left() - margins.right() - self._icon_label.width() - 12)

    def _scroll_bar_width(self) -> int:
        """滚动条占位宽度：与滚动区样式里显式设置的宽度一致。"""
        return _SCROLL_BAR_WIDTH

    def _chrome_height(self) -> int:
        """正文一行之外的全部固定高度：标题栏 + 上下内边距 + 布局间距 + 按钮行。

        不能用 ``QLayout.sizeHint()`` 反推：正文 ``setFixedSize`` 后，布局的尺寸
        提示缓存不会在同一轮事件循环内失效（实测正文已变成 355px，布局仍按
        1290px 报 hint），据此算出的可用高度会变成负数、被兜成 80px——正文被
        压成一条、窗体其余部分留白，看上去就是“没有纵向滚动条”。这里直接按
        已知固定部件的高度求和，不受布局缓存影响。
        """
        title = self._title_bar.height() if self._title_bar is not None else 0
        margins = self._body_layout.contentsMargins()
        return (
            title
            + margins.top()
            + margins.bottom()
            + self._body_layout.spacing()
            + self._button_container.sizeHint().height()
        )

    def _set_text_block_size(self, text_width: int) -> None:
        """按固定宽度给正文换行，并同步设置正文尺寸。"""
        height = self._text_label.heightForWidth(text_width)
        if height < 0:  # 未启用换行时 heightForWidth 返回 -1
            height = self._text_label.height()
        self._text_label.setFixedSize(text_width, height)

    def _ensure_scroll_area(self) -> QScrollArea:
        """把正文从内容行挪进滚动区（仅在内容超高时创建一次）。"""
        if self._scroll is None:
            scroll = QScrollArea()
            scroll.setObjectName("FramelessMessageScroll")
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidgetResizable(False)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            scroll.viewport().setAutoFillBackground(False)
            # 滚动条显式加宽并给滑块实色：全局主题里滚动条只有 10px、滑块很浅，
            # 长文本弹窗里几乎看不出来，用户会误以为“没有纵向滚动条”
            scroll.setStyleSheet(
                "#FramelessMessageScroll, #FramelessMessageScroll > QWidget > QWidget"
                " { background: transparent; }"
                "#FramelessMessageScroll QScrollBar:vertical {"
                f" background: transparent; width: {_SCROLL_BAR_WIDTH}px;"
                " margin: 2px 0 2px 0; }"
                "#FramelessMessageScroll QScrollBar::handle:vertical {"
                " background: #94A3B8; border-radius: 5px; min-height: 40px; }"
                "#FramelessMessageScroll QScrollBar::handle:vertical:hover {"
                " background: #64748B; }"
                "#FramelessMessageScroll QScrollBar::add-line:vertical,"
                "#FramelessMessageScroll QScrollBar::sub-line:vertical"
                " { height: 0; width: 0; background: none; border: none; }"
                "#FramelessMessageScroll QScrollBar::add-page:vertical,"
                "#FramelessMessageScroll QScrollBar::sub-page:vertical"
                " { background: transparent; }"
            )
            self._content_layout.removeWidget(self._text_label)
            self._content_layout.insertWidget(1, scroll, 1)
            scroll.setWidget(self._text_label)
            self._scroll = scroll
        return self._scroll

    def _add_buttons(
        self,
        buttons: QMessageBox.StandardButton,
        default: QMessageBox.StandardButton,
        button_texts: dict | None = None,
    ) -> None:
        self._buttons = buttons
        while self._button_row.count():
            item = self._button_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

        specs = [
            DialogButtonSpec(
                (button_texts or {}).get(
                    button_value, _BUTTON_TEXT.get(button_value, str(button_value))
                ),
                role=_STANDARD_BUTTON_ROLES.get(button_value, "other"),
                # clicked(bool) 会把 checked 位置传入：必须先用 checked=False
                # 接住，value 才能拿到按钮对应的 StandardButton（否则 _result
                # 恒为 False，保存/不保存等确认全部失效）
                on_click=lambda checked=False, value=button_value: self._on_button_clicked(value),
                default=button_value == default,
            )
            for button_value in _ALL_BUTTONS
            if buttons & button_value
        ]
        add_dialog_buttons(self._button_row, specs)

    def _on_button_clicked(self, button: QMessageBox.StandardButton) -> None:
        self._result = button
        self.accept()

    def reject(self) -> None:  # noqa: N802 - Qt 命名
        # X / Esc 关闭：有 Cancel 时归为 Cancel
        if self._result == QMessageBox.StandardButton.NoButton:
            if self._buttons & QMessageBox.StandardButton.Cancel:
                self._result = QMessageBox.StandardButton.Cancel
        super().reject()

    # === 静态方法（匹配 QMessageBox API） ===

    @staticmethod
    def information(
        parent: QWidget | None,
        title: str,
        text: str,
        buttons: QMessageBox.StandardButton = QMessageBox.StandardButton.Ok,
        default: QMessageBox.StandardButton = QMessageBox.StandardButton.NoButton,
        width: int | None = None,
        max_height: int | None = None,
    ) -> QMessageBox.StandardButton:
        box = FramelessMessageBox(parent)
        box.setWindowTitle(title)
        box._set_icon(QMessageBox.Icon.Information)
        box._set_text(text)
        box._add_buttons(buttons, default)
        if width is not None:
            box._fit_width(width, max_height)
        box.exec()
        return box._result

    @staticmethod
    def warning(
        parent: QWidget | None,
        title: str,
        text: str,
        buttons: QMessageBox.StandardButton = QMessageBox.StandardButton.Ok,
        default: QMessageBox.StandardButton = QMessageBox.StandardButton.NoButton,
    ) -> QMessageBox.StandardButton:
        box = FramelessMessageBox(parent)
        box.setWindowTitle(title)
        box._set_icon(QMessageBox.Icon.Warning)
        box._set_text(text)
        box._add_buttons(buttons, default)
        box.exec()
        return box._result

    @staticmethod
    def critical(
        parent: QWidget | None,
        title: str,
        text: str,
        buttons: QMessageBox.StandardButton = QMessageBox.StandardButton.Ok,
        default: QMessageBox.StandardButton = QMessageBox.StandardButton.NoButton,
    ) -> QMessageBox.StandardButton:
        box = FramelessMessageBox(parent)
        box.setWindowTitle(title)
        box._set_icon(QMessageBox.Icon.Critical)
        box._set_text(text)
        box._add_buttons(buttons, default)
        box.exec()
        return box._result

    @staticmethod
    def question(
        parent: QWidget | None,
        title: str,
        text: str,
        buttons: QMessageBox.StandardButton = QMessageBox.StandardButton.Yes
        | QMessageBox.StandardButton.No,
        default: QMessageBox.StandardButton = QMessageBox.StandardButton.NoButton,
        button_texts: dict | None = None,
    ) -> QMessageBox.StandardButton:
        box = FramelessMessageBox(parent)
        box.setWindowTitle(title)
        box._set_icon(QMessageBox.Icon.Question)
        box._set_text(text)
        box._add_buttons(buttons, default, button_texts=button_texts)
        box.exec()
        return box._result

    @staticmethod
    def about(parent: QWidget | None, title: str, text: str) -> None:
        box = FramelessMessageBox(parent)
        box.setWindowTitle(title)
        box._set_icon(QMessageBox.Icon.Information)
        box._set_text(text)
        box._add_buttons(QMessageBox.StandardButton.Ok, QMessageBox.StandardButton.Ok)
        box.exec()


def warn_later(parent: QWidget, title: str, text: str) -> None:
    """延后一轮事件循环再弹警告（表格单元格校验失败时用）。

    单元格提交（``cellChanged``）发生在表格 delegate 的 ``setModelData`` 调用栈
    里，编辑器这时还没收起来；在这里直接 ``exec()`` 一个模态框，模态框抢焦点
    会让编辑器再提交一次同样的值。延到编辑结束之后再弹。
    """
    QTimer.singleShot(0, parent, lambda: FramelessMessageBox.warning(parent, title, text))


class FramelessInputDialog(FramelessDialog):
    """无边框文本输入对话框（QInputDialog.getText 的自绘替代，API 一致）。"""

    def __init__(
        self, parent: QWidget | None, title: str, label: str, text: str = ""
    ) -> None:
        super().__init__(parent, title)
        self.setMinimumWidth(380)
        layout = self.bodyLayout()
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        self._label = QLabel(label)
        self._label.setWordWrap(True)
        layout.addWidget(self._label)
        self._edit = QLineEdit(text)
        self._edit.selectAll()
        layout.addWidget(self._edit)
        button_row = QHBoxLayout()
        # 标准按钮行：顺序/默认按钮/对齐按平台规范（见 platform_buttons）
        add_dialog_buttons(
            button_row,
            [
                DialogButtonSpec(CANCEL_TEXT, "reject", on_click=self.reject),
                DialogButtonSpec(OK_TEXT, "accept", on_click=self.accept),
            ],
        )
        layout.addLayout(button_row)

    def textValue(self) -> str:
        return self._edit.text()

    @staticmethod
    def getText(
        parent: QWidget | None, title: str, label: str, text: str = ""
    ) -> tuple[str, bool]:
        """返回 (文本, 是否确认)，签名与 QInputDialog.getText 一致。"""
        dialog = FramelessInputDialog(parent, title, label, text)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        return dialog.textValue(), accepted
