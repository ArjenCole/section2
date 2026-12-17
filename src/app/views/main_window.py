"""主窗体：单窗体 + 三栏，不做 MDI、不做子窗体。

    ┌ 菜单栏 + 工具栏 ─────────────────────────────┐
    │ 项目树 250px │ 中部工作区 │ AI 助手 360px │
    └─────────────────────────────────────────────┘

中部工作区是 QStackedWidget，项目树选中的任何节点都显示对应
单位工程的工程量工作台；原则编辑走顶部原则横条 + 模态对话框。

不带状态栏：三栏直接顶到窗体最下方，瞬时提示改由底部浮层
（_StatusToast）显示，浮层绝对定位、不占布局高度。
"""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QPropertyAnimation, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMenuBar,
    QSizePolicy,
    QTabWidget,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from app.agent import context as agent_context
from app.agent.confirm_policy import install_confirm_handler
from app.core.config import (
    add_recent_project,
    add_save_history,
    clear_recent_projects,
    clear_save_history,
    get_config,
    remove_recent_project,
    remove_save_history,
    update_config,
)
from app.core.event_bus import bus, connect_weak
from app.mcp_server.controller import McpServerController
from app.core.version import (
    APP_DISPLAY_NAME,
    APP_TITLE_NAME,
    APP_VERSION,
    IS_PRERELEASE,
    PROJECT_FILE_FILTER,
    PROJECT_OPEN_FILE_FILTER,
)
from app.core.models.base import NotAProjectFileError, ProjectFileError, SchemaTooNewError
from app.core.paths import resources_dir
from app.resources.qss.theme import ThemeManager
from app.services import project_io
from app.services import undo as undo_stack
from app.services.project_io import ProjectIoError, ProjectLockedError, NewProjectSpec
from app.viewmodels.project_vm import KIND_UNIT, TreeNode
from app.views.panels.ai_panel import AiPanel
from app.views.panels.principle_bar import PrincipleBar
from app.views.panels.tree_panel import TreePanel
from app.views.panels.quantity_detail_panel import QuantityDetailPanel
from app.views.panels.summary_panel import SummaryPanel
from app.views.panels.unit_panel import UnitPanel
from app.views.widgets.frameless_dialog import FramelessMessageBox
from app.views.widgets.mac_window import (
    TRAFFIC_LIGHT_INSET_ALL,
    apply_mac_window_chrome,
    is_mac,
)
from app.views.widgets.panel_splitter import (
    SPLITTER_HANDLE_WIDTH,
    TOGGLE_BAR_WIDTH,
    DragToggleBar,
    LineSplitter,
)
from app.views.widgets.rounded_window import RoundedWindowHelper
from app.views.dialogs.new_project_wizard import (
    NewProjectWizard,
    suggested_dir,
    suggested_file_name,
)
from app.views.dialogs.project_info_dialog import ProjectInfoDialog

_TREE_WIDTH = 250  # 左侧面板默认宽度（取自运行实例实测）
#: 右侧 AI 面板内容宽度：Quotor 的 _ai_saved_width = 346（加 14px 展开/收起
#: 竖条正好 360）。面板宽度决定来源按钮可用宽度与换行，跟着 Quotor 走
#: 两边的输入区留白和按钮位置才对得上。
_AI_WIDTH = 346


class _WindowButton(QToolButton):
    """窗口控制按钮：悬停切换高亮图标（照搬 Quotor views/widgets/title_bar.py）。"""

    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("WindowBtn")
        self.setProperty("kind", kind)
        self.setAutoRaise(True)
        self.setFixedSize(46, 36)
        self._kind = kind
        self._normal_color = "#C0C0C0"
        self._hover_color = "#FFFFFF"
        self._hovered = False
        self._refresh()

    def set_colors(self, normal: str, hover: str) -> None:
        self._normal_color = normal
        self._hover_color = hover
        self._refresh()

    def set_kind(self, kind: str) -> None:
        if kind != self._kind:
            self._kind = kind
            self._refresh()

    def _refresh(self) -> None:
        self._normal_icon = _make_window_icon(self._kind, self._normal_color)
        self._hover_icon = _make_window_icon(self._kind, self._hover_color)
        self.setIcon(self._hover_icon if self._hovered else self._normal_icon)

    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = True
        self.setIcon(self._hover_icon)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._hovered = False
        self.setIcon(self._normal_icon)
        super().leaveEvent(event)


def _make_window_icon(kind: str, color: str):
    """程序绘制窗口控制图标，避免外部资源依赖（照搬 Quotor）。"""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

    size = 16
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(QPen(QColor(color), 1.3))
    if kind == "minimize":
        painter.drawLine(3, size - 5, size - 3, size - 5)
    elif kind == "maximize":
        painter.drawRect(QRectF(4, 4, size - 8, size - 8))
    elif kind == "restore":
        painter.drawRect(QRectF(6.5, 3.5, 8, 8))
        painter.drawRect(QRectF(3.5, 6.5, 8, 8))
    elif kind == "close":
        painter.drawLine(4, 4, size - 4, size - 4)
        painter.drawLine(size - 4, 4, 4, size - 4)
    painter.end()
    return QIcon(pixmap)


class _TitleBarFileName(QLabel):
    """标题栏中段的当前文件名（未保存时带 * 前缀）。

    文字居中，超出可用宽度时用省略号截断；鼠标事件穿透到标题栏，否则
    中段这一大片空白会吃掉拖动窗口 / 双击最大化的鼠标操作。

    几何位置由 :class:`FramelessTitleBar` 手工摆放（不参与标题栏布局）：
    文件名要按**整个标题栏宽度**居中，而不是在菜单栏右侧的剩余空间里居中。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("TitleBarFileName")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        # 左右内边距放在代码里（而不是 QSS padding）：preferred_width 与
        # contentsRect 都用得到，代码里设才拿得准
        self.setContentsMargins(12, 0, 12, 0)
        self._full_text = ""

    def file_name(self) -> str:
        """完整文件名（含未保存星号），不受界面上的省略号影响。"""
        return self._full_text

    def set_file_name(self, name: str) -> None:
        self._full_text = name or ""
        self._apply_elided_text()

    def preferred_width(self) -> int:
        """完整文件名一行显示所需宽度（含左右内边距）。"""
        margins = self.contentsMargins()
        return (
            self.fontMetrics().horizontalAdvance(self._full_text)
            + margins.left()
            + margins.right()
        )

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._apply_elided_text()

    def _apply_elided_text(self) -> None:
        text = self._full_text
        width = self.contentsRect().width()
        if text and width > 0:
            text = self.fontMetrics().elidedText(
                text, Qt.TextElideMode.ElideMiddle, width
            )
        super().setText(text)


class FramelessTitleBar(QFrame):
    """无边框窗口的自绘标题栏：应用标识 + 菜单栏 + 文件名 + 最小化/最大化/关闭。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("FramelessTitleBar")
        self.setFixedHeight(36)
        self._pressed = False
        self._drag_offset = None
        self._drag_from_max = False
        self._drag_start = None
        self._press_pos = None

        layout = QHBoxLayout(self)
        layout.setSpacing(8)
        self._mac = is_mac()
        layout.setContentsMargins(TRAFFIC_LIGHT_INSET_ALL if self._mac else 12, 0, 0, 0)

        self._icon_label = QLabel("§")
        self._icon_label.setObjectName("TitleBarIcon")
        self._icon_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        # 左上角标识用软件 logo（app/resources/logo/icon_512.png），缺文件时退回 § 占位
        logo_file = resources_dir() / "logo" / "icon_512.png"
        if logo_file.exists():
            self._icon_label.setPixmap(
                QPixmap(str(logo_file)).scaled(
                    22, 22, Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

        self._menu_bar = QMenuBar(self)
        self._menu_bar.setObjectName("TitleBarMenuBar")
        self._menu_bar.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)

        # 当前文件名：不进布局，由 _layout_file_name 按整个标题栏宽度居中
        self._file_label = _TitleBarFileName(self)
        self._file_label.hide()

        layout.addWidget(self._icon_label, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self._menu_bar, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addStretch()

        self._btn_min = _WindowButton("minimize", self)
        self._btn_max = _WindowButton("maximize", self)
        self._btn_close = _WindowButton("close", self)
        layout.addWidget(self._btn_min)
        layout.addWidget(self._btn_max)
        layout.addWidget(self._btn_close)

        self._btn_min.clicked.connect(self._on_minimize)
        self._btn_max.clicked.connect(self._on_toggle_max)
        self._btn_close.clicked.connect(self._on_close)
        if self._mac:
            # Apple HIG：关闭/最小化/缩放用系统红绿灯（左上角），隐藏自绘控制按钮
            for button in (self._btn_min, self._btn_max, self._btn_close):
                button.setVisible(False)

    @property
    def menu_bar(self) -> QMenuBar:
        """供 MainWindow 填充菜单。"""
        return self._menu_bar

    @property
    def file_name(self) -> str:
        """标题栏中段显示的完整文件名（含未保存星号；未开工程为空串）。"""
        return self._file_label.file_name()

    def set_file_name(self, name: str) -> None:
        """更新标题栏中段的文件名；传空串表示当前没有打开工程。"""
        self._file_label.set_file_name(name)
        self._layout_file_name()

    def _layout_file_name(self) -> None:
        """把文件名摆到整个标题栏的水平中心。

        文件名不参与布局（布局里只有 logo + 菜单 + 弹性空白 + 窗口按钮），
        因此中心点可以直接取标题栏宽度的一半；宽度只取文字实宽，再夹到
        「菜单栏右缘 ~ 窗口按钮左缘」之间，长文件名不会压住菜单或按钮。
        """
        label = self._file_label
        if not label.file_name():
            label.hide()
            return
        layout = self.layout()
        if layout is not None:
            layout.activate()
        spacing = layout.spacing() if layout is not None else 8
        left = self._menu_bar.geometry().right() + 1 + spacing
        right = self.width() - 1
        if not self._btn_min.isHidden():
            right = self._btn_min.geometry().left() - spacing
        available = right - left
        if available <= 0:
            label.hide()
            return
        width = min(label.preferred_width(), available)
        # 以标题栏中心为目标；空间不够时贴到可用区左/右，绝不压住菜单/按钮
        x = (self.width() - width) // 2
        x = max(left, min(x, right - width))
        label.setGeometry(x, 0, width, self.height())
        label.show()
        label.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._layout_file_name()

    def refresh_theme(self, colors) -> None:
        self._btn_min.set_colors(colors.text_secondary, colors.text_primary)
        self._btn_max.set_colors(colors.text_secondary, colors.text_primary)
        self._btn_close.set_colors(colors.text_secondary, colors.text_inverse)
        self.update_max_icon()
        # 主题切换可能改变菜单栏宽度：重摆文件名，保持整栏居中
        self._layout_file_name()

    def update_max_icon(self) -> None:
        window = self.window()
        maximized = bool(window is not None and window.isMaximized())
        self._btn_max.set_kind("restore" if maximized else "maximize")

    def _on_minimize(self) -> None:
        window = self.window()
        if window is not None:
            window.showMinimized()

    def _on_toggle_max(self) -> None:
        window = self.window()
        if window is None:
            return
        if window.isMaximized():
            window.showNormal()
        else:
            window.showMaximized()

    def _on_close(self) -> None:
        window = self.window()
        if window is not None:
            window.close()

    # --- 拖拽移动（照搬 Quotor：从最大化拖出自动还原） ---
    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            window = self.window()
            if window is not None:
                self._pressed = True
                self._drag_start = event.globalPosition().toPoint()
                if window.isMaximized():
                    self._drag_from_max = True
                    self._press_pos = event.position().toPoint()
                else:
                    self._drag_from_max = False
                    self._drag_offset = (
                        event.globalPosition().toPoint() - window.frameGeometry().topLeft()
                    )
        event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if not self._pressed or self._drag_start is None:
            return
        window = self.window()
        if window is None:
            return
        if self._drag_from_max:
            if (event.globalPosition().toPoint() - self._drag_start).manhattanLength() <= 5:
                event.accept()
                return
            screen = window.screen()
            if screen is not None:
                available = screen.availableGeometry()
                target_w = min(1440, int(available.width() * 0.8))
                target_h = min(900, int(available.height() * 0.8))
            else:
                target_w, target_h = 1440, 900
            ratio = self._press_pos.x() / max(self.width(), 1)
            new_x = int(event.globalPosition().x() - target_w * ratio)
            new_y = int(event.globalPosition().y() - self._press_pos.y())
            if screen is not None:
                available = screen.availableGeometry()
                new_x = max(available.left() + 10, min(new_x, available.right() - target_w - 10))
                new_y = max(available.top() + 10, min(new_y, available.bottom() - target_h - 10))
            if sys.platform == "win32":
                import ctypes

                hwnd = int(window.winId())
                ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                ctypes.windll.user32.MoveWindow(hwnd, new_x, new_y, target_w, target_h, True)
                window.setWindowState(Qt.WindowState.WindowNoState)
            else:
                window.showNormal()
                window.setGeometry(new_x, new_y, target_w, target_h)
            self.update_max_icon()
            self._drag_from_max = False
            self._drag_offset = event.globalPosition().toPoint() - QPoint(new_x, new_y)
        elif self._drag_offset is not None:
            window.move(event.globalPosition().toPoint() - self._drag_offset)
        event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._pressed = False
        self._drag_from_max = False
        self._drag_offset = None
        event.accept()

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_toggle_max()
        event.accept()


class _StatusToast(QLabel):
    """底部状态浮层，替代已移除的状态栏。

    状态栏那一行去掉后，界面元素直接顶到窗体最下方；但原来的瞬时提示
    （算式结果、拖拽被拒、MCP 启动失败等）仍需可见，于是改成这个
    **绝对定位的子控件**：不参与 QMainWindow 布局，因此不占任何高度，
    贴在窗体右下角之上，鼠标穿透、常驻半秒后淡出隐藏。
    """

    #: 与窗体边缘的间距（逻辑像素）
    _MARGIN = 14
    #: 左右内边距合计（QSS 里 12px padding × 2 + 1px border × 2）
    _PAD_H = 26
    #: 宽度余量：实宽贴着文字宽时（内边距假设与实机字体/DPI 的几像素差），
    #: 末字会被折到第二行、第二行又被单行高度裁掉——余量保证不触发折行
    _WIDTH_SLACK = 12
    #: 提示常驻时长（半秒）：到点后进入淡出，调用方传的超时只作上限
    _HOLD_MS = 500
    #: 淡出动画时长（半秒）
    _FADE_MS = 500

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("StatusToast")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.setWordWrap(True)
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        # 超时不直接隐藏：先淡出（透明度 1 → 0），动画结束后再隐藏
        self._effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._effect)
        self._fade = QPropertyAnimation(self._effect, b"opacity", self)
        self._fade.setDuration(self._FADE_MS)
        self._fade.setStartValue(1.0)
        self._fade.setEndValue(0.0)
        self._fade.finished.connect(self._on_fade_finished)
        self._timer.timeout.connect(self._fade.start)

    def show_message(self, text: str, timeout_ms: int = 0) -> None:
        text = (text or "").strip()
        if not text:
            self.clear()
            return
        self._fade.stop()
        self._effect.setOpacity(1.0)  # 打断进行中的淡出，新提示从不透明起步
        self.setText(text)
        self._reposition()
        self.show()
        self.raise_()
        # 统一最长半秒：调用方传的超时只作上限，超过半秒也被压到半秒
        self._timer.start(min(timeout_ms, self._HOLD_MS) if timeout_ms > 0 else self._HOLD_MS)

    def clear(self) -> None:
        self._timer.stop()
        self._fade.stop()
        self._effect.setOpacity(1.0)
        self.hide()

    def _on_fade_finished(self) -> None:
        self.hide()
        self._effect.setOpacity(1.0)  # 复位，下次显示直接全不透明

    def refresh_position(self) -> None:
        if self.isVisible():
            self._reposition()

    def _reposition(self) -> None:
        """贴在窗体右下角；宽度 = 文字实宽 + 余量，高度按实宽折行后计算。"""
        parent = self.parentWidget()
        if parent is None:
            return
        hint = self.sizeHint()
        # wordWrap 下的 sizeHint 是"窄宽 + 已折行高度"，不能用；按文字实际宽度取自然宽
        natural = (
            max(hint.width(), self.fontMetrics().horizontalAdvance(self.text()) + self._PAD_H)
            + self._WIDTH_SLACK
        )
        max_w = max(160, parent.width() - 2 * self._MARGIN)
        width = min(natural, max_w)
        # 高度按最终实宽算（heightForWidth 含 QSS 内边距与边框）：宽放得下是
        # 单行高，放不下是折行后的高，与往返宽度一致才不会裁字
        height = self.heightForWidth(width) or hint.height()
        self.resize(width, height)
        self.move(
            max(self._MARGIN, parent.width() - width - self._MARGIN),
            max(self._MARGIN, parent.height() - self._MARGIN - height),
        )


class MainWindow(QMainWindow):
    """Section 2.0 主窗体。"""

    def __init__(self, project_path: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        if is_mac():
            # mac：保留原生窗口（系统圆角/阴影/红绿灯），标题栏由 mac_window.py 藏进自绘界面
            self.setWindowFlags(Qt.WindowType.Window)
        else:
            self.setWindowFlags(Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        self.resize(1440, 900)
        if is_mac():
            # Apple HIG：主窗体不放自绘标题栏行，菜单挂系统菜单栏，
            # 红绿灯（系统绘制）浮在工具栏上方左上角
            self._title_bar = None
        else:
            self._title_bar = FramelessTitleBar()
            self.setMenuWidget(self._title_bar)  # 标题栏替代原生菜单栏行
            # Windows/Linux：自绘圆角（不依赖 Win11 DWM，Win10/11 外观一致）
            self._rounded = RoundedWindowHelper.install(self)
        self._build_central()
        self._build_actions()
        self._build_menus()
        self._build_toolbar()
        self._build_toast()
        self._connect_events()
        # AI / MCP 写操作确认：统一走全局确认处理器（内置面板与外部 MCP 共用）
        install_confirm_handler(self._confirm_ai_write)
        self._update_title()
        self._refresh_recent_menu()
        QTimer.singleShot(0, self._start_mcp_if_enabled)
        if is_mac():
            # mac 的 chrome 在首次 showEvent 里套用：show 时 Qt 会按窗口标志重置
            # NSWindow 样式掩码，提前设置会被覆盖（对话框无此问题，见 FramelessDialog）
            self._mac_chrome_applied = False
            self.winId()
        if project_path:
            QTimer.singleShot(0, lambda: self._open_path(project_path))

    # ------------------------------------------------------------------ 原生窗口辅助
    def nativeEvent(self, event_type, message):  # noqa: N802 - Qt 命名
        """Windows：无边框窗口的边缘缩放（WM_NCHITTEST）。照搬 Quotor。"""
        if event_type == "windows_generic_MSG":
            import ctypes
            from ctypes import wintypes

            try:
                message_struct = wintypes.MSG.from_address(int(message))
            except Exception:
                return super().nativeEvent(event_type, message)
            if message_struct.message == 0x0084 and not self.isMaximized():
                x = ctypes.c_short(message_struct.lParam & 0xFFFF).value
                y = ctypes.c_short((message_struct.lParam >> 16) & 0xFFFF).value
                position = self.mapFromGlobal(QPoint(x, y))
                border = 6
                rect = self.rect()
                on_left = position.x() <= border
                on_right = position.x() >= rect.width() - border
                on_top = position.y() <= border
                on_bottom = position.y() >= rect.height() - border
                if on_top and on_left:
                    return True, 13
                if on_top and on_right:
                    return True, 14
                if on_bottom and on_left:
                    return True, 16
                if on_bottom and on_right:
                    return True, 17
                if on_left:
                    return True, 10
                if on_right:
                    return True, 11
                if on_top:
                    return True, 12
                if on_bottom:
                    return True, 15
        return super().nativeEvent(event_type, message)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if is_mac() and not self._mac_chrome_applied:
            self._mac_chrome_applied = True
            apply_mac_window_chrome(self)
        super().showEvent(event)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if (
            event.type() == QEvent.Type.WindowStateChange
            and getattr(self, "_title_bar", None) is not None
        ):
            self._title_bar.update_max_icon()
        super().changeEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # 状态浮层是绝对定位子控件，不随布局走，尺寸变化时自己贴回右下角
        super().resizeEvent(event)
        toast = getattr(self, "_toast", None)
        if toast is not None:
            toast.refresh_position()

    # ------------------------------------------------------------------ 布局
    def _build_central(self) -> None:
        self._tree_panel = TreePanel()
        # 无状态栏：左右两栏直接落在窗体底部，自己倒圆下角（QSS 按 objectName 命中）
        self._tree_panel.setObjectName("TreePanelColumn")
        self._unit_panel = UnitPanel()
        self._ai_panel = AiPanel()
        self._ai_panel.setObjectName("AiPanelColumn")

        # 主面板：一组 tab，按左侧选中节点性质切换显示
        #  0 占位（未选节点）｜1 构件列表｜2 工程量明细表｜3 费用汇总表｜4 综合单价汇总表
        self._main_tabs = QTabWidget()
        if not is_mac():
            self._main_tabs.setDocumentMode(True)
        self._main_tabs.tabBar().setDrawBase(False)

        placeholder = QLabel("请从左侧选择节点。\n文件 → 新建项目 / 打开项目")
        placeholder.setProperty("role", "placeholder")
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._main_tabs.addTab(placeholder, "")

        # 原则横条挂在主面板 tab 之外、所有 tab 的上方：无论左侧选中哪个节点、
        # 主面板停在哪个页签，都保持可见可编辑（仅随工程开关显隐，见 PrincipleBar.reload）。
        self._principle_bar = PrincipleBar()
        self._principle_bar.setVisible(False)

        # 构件列表页：单位工程工作台（原中部工作区全部内容）
        self._main_tabs.addTab(self._unit_panel, "构件列表")

        self._quantity_detail = QuantityDetailPanel()
        self._main_tabs.addTab(self._quantity_detail, "工程量明细表")

        # 汇总页控制器：两个页面分别作为主面板顶级 tab。控制器是挂在窗体下的
        # QObject（页面本身挂进 tab 组）——随窗体销毁，避免窗口关闭后残留的
        # EventBus 连接还触到已删除的页面（工程量明细页是 QWidget，天然随
        # tab 组销毁，无此问题）
        self._summary_panel = SummaryPanel(self)
        self._main_tabs.addTab(self._summary_panel.cost_page, "费用汇总表")
        self._main_tabs.addTab(self._summary_panel.price_page, "综合单价汇总表")
        self._main_tabs.currentChanged.connect(self._on_main_tab_changed)
        self._show_main_tabs(0)

        self._tree_panel.insert_requested.connect(self._insert_template)

        center_page = QWidget()
        center_layout = QVBoxLayout(center_page)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(0)
        center_layout.addWidget(self._principle_bar)
        center_layout.addWidget(self._main_tabs, 1)

        ai_container = QWidget()
        ai_container.setObjectName("AiColumnContainer")
        ai_layout = QHBoxLayout(ai_container)
        ai_layout.setContentsMargins(0, 0, 0, 0)
        ai_layout.setSpacing(0)
        self._ai_toggle = DragToggleBar()
        self._ai_toggle.setObjectName("AiToggleColumn")
        self._ai_toggle.clicked.connect(self._toggle_ai_panel)
        ai_layout.addWidget(self._ai_toggle)
        ai_layout.addWidget(self._ai_panel)
        self._ai_container = ai_container

        # 自绘 1px 线的手柄：抓取区宽 6px，鼠标才落得上去、悬停高亮才看得见
        splitter = LineSplitter(Qt.Orientation.Horizontal)
        # 无状态栏：splitter 自身也会铺满窗体最底部，底角同样要倒圆
        splitter.setObjectName("MainSplitter")
        splitter.addWidget(self._tree_panel)
        splitter.addWidget(center_page)
        splitter.addWidget(ai_container)
        splitter.setHandleWidth(SPLITTER_HANDLE_WIDTH)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        # AI 面板左侧那条线要贴着展开/收起竖条画（线落在 6px 抓取区的右缘）：
        # 竖条悬停时铺满 bg_hover，线若居中就会在两者之间空出 3px 背景。
        # Quotor 的手柄只有 1px、线与竖条本来就贴着，观感才一致。
        splitter.set_handle_line_at_end(2)
        self._splitter = splitter
        self.setCentralWidget(splitter)

        self._ai_saved_width = _AI_WIDTH
        expanded = get_config().ai_panel_expanded
        self._apply_ai_visible(expanded, initial=True)
        # 未打开项目时：项目结构 / 构件库（左栏）与主面板都不显示，中间只留
        # 空白工作区与 AI 竖条；打开项目后按打开前的栏宽恢复（见
        # _set_project_ui_visible）。
        self._project_ui_visible = True
        self._saved_splitter_sizes: list[int] | None = None
        self._set_project_ui_visible(False)

    def _insert_template(self, template) -> None:
        """构件库双击：当前树选中的必须是单位工程（原版守卫逻辑）。"""
        node = self._tree_panel.current_node
        if node is None or not node.is_unit:
            self._set_status("请于项目树中选中单位工程后再插入构件。", 4000)
            return
        if self._main_tabs.currentIndex() != 1:
            # 工程量明细表等其它 tab 下不落地插入，避免构件插进看不见的列表
            self._set_status("请切换到「构件列表」页后再插入构件。", 4000)
            return
        self._unit_panel.insert_template(template)

    def _apply_ai_visible(self, expanded: bool, *, initial: bool = False) -> None:
        self._ai_panel.setVisible(expanded)
        self._ai_toggle.set_expanded(expanded)
        self._ai_toggle.setToolTip(
            "折叠 AI 助手 (Ctrl+L)" if expanded else "展开 AI 助手 (Ctrl+L)"
        )
        if expanded:
            self._ai_container.setMaximumWidth(16777215)
        else:
            self._ai_container.setMaximumWidth(TOGGLE_BAR_WIDTH)

        if initial:
            # 窗口还没显示过，splitter.sizes() 全是 0，直接用默认宽度
            # （中间给 600，剩下的宽度由窗口分配，保证左右两栏拿到 250 / 360）
            sizes = [
                _TREE_WIDTH,
                600,
                _AI_WIDTH + TOGGLE_BAR_WIDTH if expanded else TOGGLE_BAR_WIDTH,
            ]
        else:
            sizes = self._splitter.sizes()
            if expanded:
                target = self._ai_saved_width + TOGGLE_BAR_WIDTH
                take = min(max(0, target - sizes[2]), max(0, sizes[1] - 200))
                sizes[1] -= take
                sizes[2] += take
            else:
                self._ai_saved_width = max(240, self._ai_panel.width())
                sizes[1] += max(0, sizes[2] - TOGGLE_BAR_WIDTH)
                sizes[2] = TOGGLE_BAR_WIDTH
        self._splitter.setSizes(sizes)
        toast = getattr(self, "_toast", None)
        if toast is not None:
            # AI 面板折叠/展开会改变浮层的避让目标，重新贴位
            toast.refresh_position()

    def _set_project_ui_visible(self, visible: bool) -> None:
        """按是否打开项目显示 / 隐藏项目结构、构件库与主面板。

        未打开项目（启动后 / 关闭项目后）时左栏与主面板都不显示；中间的
        工作区容器保留（空白），AI 助手竖条仍可展开。重新打开项目后恢复
        隐藏前的栏宽；期间窗口宽度或 AI 面板宽度变过时，由中间栏吸收差值。
        """
        if visible == self._project_ui_visible:
            return
        self._project_ui_visible = visible
        if visible:
            self._tree_panel.show()
            self._main_tabs.show()
            saved = self._saved_splitter_sizes
            self._saved_splitter_sizes = None
            current = self._splitter.sizes()
            total = sum(current)
            if total > 0:
                # 启动后首次打开：还没有「隐藏前的栏宽」，用默认左栏宽。
                tree_width = saved[0] if saved and saved[0] > 0 else _TREE_WIDTH
                ai_width = current[2] if len(current) > 2 else 0
                self._splitter.setSizes(
                    [tree_width, max(0, total - tree_width - ai_width), ai_width]
                )
        else:
            # 窗口还没显示过（启动时）时 splitter 尚未完成布局，尺寸不可用；
            # 不保存，等打开项目时按默认栏宽处理。
            self._saved_splitter_sizes = (
                list(self._splitter.sizes()) if self.isVisible() else None
            )
            self._tree_panel.hide()
            self._main_tabs.hide()

    # ------------------------------------------------------------------ 动作
    #: 动作 → Lucide 图标名（工具栏与菜单共用；svg 随主题重着色，Quotor 同款机制）
    _ACTION_ICONS = {
        # 新建项目：文件夹 + 加号（与 brackets2 新画的新建项目 LOGO 同款）
        "act_new": "folder-plus",
        "act_open": "folder-open",
        "act_save": "save",
        "act_export_excel": "export-excel",
        "act_undo": "undo",
        "act_redo": "redo",
        # 编辑菜单「项目基本信息…」与工具栏「基本信息」共用同一枚图标
        "act_project_info": "file-text",
        "act_basic_info": "file-text",
        "act_cut": "scissors",
        "act_copy": "copy",
        "act_paste": "clipboard",
        "act_format_painter": "paintbrush",
        "act_theme": "moon",
        "act_ai_panel": "panel-right",
        "act_manual": "book-open",
        "act_associate": "link",
    }

    def _build_actions(self) -> None:
        self._act_new = self._action("新建项目(&N)", self._new_project, "Ctrl+N")
        self._act_open = self._action("打开项目(&O)…", self._open_project, "Ctrl+O")
        self._act_save = self._action("保存(&S)", self._save_project, "Ctrl+S")
        self._act_save_as = self._action("另存为(&A)…", self._save_project_as, "Ctrl+Shift+S")
        # 导出工程数量表（brackets2 同款图标 / Ctrl+E）
        self._act_export_excel = self._action("导出 Excel(&E)…", self._export_excel, "Ctrl+E")
        self._act_undo = self._action("撤销(&U)", self._undo, "Ctrl+Z")
        self._act_redo = self._action("重做(&R)", self._redo, "Ctrl+Y")
        self._act_project_info = self._action("项目基本信息(&I)…", self._edit_project_info)
        # 工具栏「基本信息」：与编辑菜单同一个入口，按钮只显示 brackets 同款图标
        self._act_basic_info = self._action("基本信息", self._edit_project_info)
        # 复制 / 剪切 / 粘贴（brackets 同款：编辑菜单 + 快捷键，构件剪贴板跨文件可用）
        self._act_cut = self._action("剪切(&T)", self._unit_panel.cut_selection, "Ctrl+X")
        self._act_copy = self._action("复制(&C)", self._unit_panel.copy_selection, "Ctrl+C")
        self._act_paste = self._action("粘贴(&P)", self._unit_panel.paste_selection, "Ctrl+V")
        # 合槽菜单项（右键菜单同款入口）：可用态在编辑菜单打开时按当前选中刷新
        self._act_group_create = self._action(
            "合槽编组", self._unit_panel.create_group_from_selection
        )
        self._act_group_dissolve = self._action(
            "解散合槽", self._unit_panel.dissolve_selected_group
        )
        self._act_group_remove = self._action(
            "移出合槽", self._unit_panel.remove_selected_from_group
        )
        self._act_group_move_left = self._action(
            "组内左移（上移）", self._move_selected_in_group_left
        )
        self._act_group_move_right = self._action(
            "组内右移（下移）", self._move_selected_in_group_right
        )
        # 格式刷是勾选动作：接 toggled 而不是 triggered，面板反向同步
        # setChecked（样板失效自动弹起）时也会走同一条开关路径
        self._act_format_painter = QAction("格式刷(&F)", self)
        self._act_format_painter.setCheckable(True)
        self._act_format_painter.toggled.connect(self._toggle_format_painter)
        self._act_close = self._action("关闭项目(&C)", self._close_project)
        self._act_exit = self._action("退出(&Q)", self.close, "Ctrl+Q")

        # 动作一律接绑定方法：QAction 是窗口的 C++ 子对象，lambda 抓 self 会形成
        # 跨 C++/Python 边界的循环引用——Python GC 看不见 C++ 那条边，窗口永不释放
        # （close() 只是隐藏）。见 2026-10-22 的崩溃排查记录。
        # 新增标段 / 新增单位工程只保留在项目结构树的右键菜单里，工具栏不再放入口
        self._act_theme = self._action("切换暗色主题", self._toggle_theme, "Ctrl+Shift+T")
        self._act_ai_panel = self._action("AI 助手", self._toggle_ai_panel, "Ctrl+L")
        # 埋深 / 数量列显示口径是勾选动作（同格式刷：接 toggled 而不是 triggered）：
        # 勾选 = 非编辑态显示算式原文，取消勾选 = 显示求值结果（默认）；
        # 双击编辑始终进算式原文，不受此开关影响
        self._act_formula_display = QAction("显示算式", self)
        self._act_formula_display.setCheckable(True)
        self._act_formula_display.setChecked(get_config().depth_amount_display == "formula")
        self._act_formula_display.toggled.connect(self._toggle_formula_display)
        self._act_ai_settings = self._action("AI 设置…", self._ai_settings)
        self._act_mcp = self._action("MCP 服务…", self._mcp_settings)
        # 使用手册：打开随程序分发的 resources/manual/Section2使用手册.docx
        self._act_manual = self._action("使用手册(&M)", self._open_manual)
        self._act_about = self._action("关于 Section", self._about)
        # 文件关联：把 .stn2 关联到本程序，并安装基于 1.0 .stn 图标绘制的 .stn2 图标
        self._act_associate = self._action(
            "关联 .stn2 项目文件…", self._associate_project_files
        )

        for attr, icon_name in self._ACTION_ICONS.items():
            action = getattr(self, f"_{attr}")
            # setData 存图标名，主题切换时按新主题色重载（Quotor _make_action 同款）
            action.setData(icon_name)
            self._apply_action_icon(action)

        # 格式刷按钮勾选态由面板反向同步（样板失效 / Esc 取消时自动弹起）
        self._unit_panel.format_painter_changed.connect(self._act_format_painter.setChecked)

        for action in (
            self._act_save,
            self._act_save_as,
            self._act_close,
            self._act_export_excel,
            self._act_undo,
            self._act_redo,
            self._act_project_info,
            self._act_basic_info,
            self._act_group_create,
            self._act_group_dissolve,
            self._act_group_remove,
            self._act_group_move_left,
            self._act_group_move_right,
            self._act_cut,
            self._act_copy,
            self._act_paste,
            self._act_format_painter,
        ):
            action.setEnabled(False)
        self._project_actions = (
            self._act_save,
            self._act_save_as,
            self._act_close,
            self._act_export_excel,
            self._act_undo,
            self._act_redo,
            self._act_project_info,
            self._act_basic_info,
            # 剪切 / 复制 / 粘贴的有效性与格式刷一致：未开工程禁用，
            # 打开工程后与格式刷一起恢复（_set_project_actions）
            self._act_cut,
            self._act_copy,
            self._act_paste,
            self._act_format_painter,
        )

    def _action(self, text: str, slot, shortcut: str | None = None) -> QAction:
        action = QAction(text, self)
        action.triggered.connect(slot)
        if shortcut:
            action.setShortcut(QKeySequence(shortcut))
        return action

    def _apply_action_icon(self, action: QAction) -> None:
        """按 action.data() 里存的图标名，用当前主题色渲染 SVG 图标。"""
        icon_name = action.data()
        if not isinstance(icon_name, str) or not icon_name:
            return
        from app.views.widgets.frameless_dialog import load_icon

        color = ThemeManager.instance().current().text_primary
        action.setIcon(load_icon(icon_name, color=color, size=18))

    def _refresh_action_icons(self) -> None:
        """主题切换后遍历工具栏 + 菜单栏动作，用新主题色重载图标（Quotor 同款）。"""
        menubar = self.menuBar() if self._title_bar is None else self._title_bar.menu_bar
        containers = [menubar, self._toolbar]
        for container in containers:
            for action in container.actions():
                self._apply_action_icon(action)
                menu = action.menu()
                if menu is not None:
                    for sub_action in menu.actions():
                        self._apply_action_icon(sub_action)

    def _set_theme_action_icon(self) -> None:
        """主题按钮图标：暗色显示太阳（切到亮色）、亮色显示月亮（切到暗色），Quotor 同款。"""
        dark = ThemeManager.instance().is_dark()
        self._act_theme.setData("sun" if dark else "moon")
        self._apply_action_icon(self._act_theme)

    def _build_menus(self) -> None:
        if self._title_bar is not None:
            menubar = self._title_bar.menu_bar  # Windows 无边框：菜单栏在自绘标题栏内
        else:
            menubar = self.menuBar()  # mac：原生菜单栏（QMenuBar 在 mac 默认原生化）
            # Apple HIG：「退出」「关于」归系统菜单栏的应用菜单，从业务菜单里移走
            self._act_exit.setMenuRole(QAction.MenuRole.QuitRole)
            self._act_about.setMenuRole(QAction.MenuRole.AboutRole)

        file_menu = menubar.addMenu("文件(&F)")
        file_menu.addAction(self._act_new)
        file_menu.addAction(self._act_open)
        self._recent_menu = file_menu.addMenu("最近打开记录(&R)")
        self._act_clear_recent = self._recent_menu.addAction("清除最近记录(&C)…")
        self._act_clear_recent.triggered.connect(self._clear_recent)
        self._recent_menu.addSeparator()
        self._recent_actions: list[QAction] = []
        self._refresh_recent_menu()
        file_menu.addSeparator()
        # 保存组：保存 / 另存为 / 历史保存记录（brackets2 同款分组）
        file_menu.addAction(self._act_save)
        file_menu.addAction(self._act_save_as)
        self._history_menu = file_menu.addMenu("历史保存记录(&H)")
        self._act_clear_history = self._history_menu.addAction("清除历史记录(&C)…")
        self._act_clear_history.triggered.connect(self._clear_history)
        self._history_menu.addSeparator()
        self._history_actions: list[QAction] = []
        self._refresh_history_menu()
        file_menu.addSeparator()
        # 导出单独一组
        file_menu.addAction(self._act_export_excel)
        file_menu.addSeparator()
        # 关闭项目 / 退出同组
        file_menu.addAction(self._act_close)
        file_menu.addAction(self._act_exit)

        # 项目基本信息放在编辑菜单第一行（项目级入口，先于撤销/重做）
        edit_menu = menubar.addMenu("编辑(&E)")
        self._edit_menu = edit_menu
        edit_menu.addAction(self._act_project_info)
        edit_menu.addSeparator()
        edit_menu.addAction(self._act_undo)
        edit_menu.addAction(self._act_redo)
        edit_menu.addSeparator()
        edit_menu.addAction(self._act_cut)
        edit_menu.addAction(self._act_copy)
        edit_menu.addAction(self._act_paste)
        edit_menu.addSeparator()
        edit_menu.addAction(self._act_format_painter)
        # 合槽（右键菜单同款）：一个分隔组，打开编辑菜单时只显示当前有效项
        self._group_separator = edit_menu.addSeparator()
        edit_menu.addAction(self._act_group_create)
        self._group_join_menu = edit_menu.addMenu("加入合槽…")
        edit_menu.addAction(self._act_group_dissolve)
        edit_menu.addAction(self._act_group_remove)
        edit_menu.addAction(self._act_group_move_left)
        edit_menu.addAction(self._act_group_move_right)
        edit_menu.aboutToShow.connect(self._refresh_group_actions)

        view_menu = menubar.addMenu("视图(&V)")
        view_menu.addAction(self._act_theme)
        view_menu.addAction(self._act_formula_display)
        view_menu.addSeparator()
        view_menu.addAction(self._act_ai_panel)

        ai_menu = menubar.addMenu("AI(&A)")
        ai_menu.addAction(self._act_ai_panel)
        ai_menu.addAction(self._act_ai_settings)
        ai_menu.addSeparator()
        ai_menu.addAction(self._act_mcp)

        help_menu = menubar.addMenu("帮助(&H)")
        help_menu.addAction(self._act_manual)
        help_menu.addSeparator()
        help_menu.addAction(self._act_associate)
        help_menu.addSeparator()
        help_menu.addAction(self._act_about)

    def _build_toolbar(self) -> None:
        toolbar = QToolBar("主工具栏", self)
        toolbar.setMovable(False)
        toolbar.setIconSize(QSize(18, 18))  # Quotor 同款：纯图标 + 18px
        self.addToolBar(toolbar)
        self._toolbar = toolbar
        toolbar.addAction(self._act_new)
        toolbar.addAction(self._act_open)
        toolbar.addAction(self._act_save)
        # 撤销 / 重做单独一组（文件操作与编辑操作之间隔开）
        toolbar.addSeparator()
        toolbar.addAction(self._act_undo)
        toolbar.addAction(self._act_redo)
        toolbar.addSeparator()
        # 剪切 / 复制 / 粘贴单独一组（撤销/重做与格式刷之间）
        toolbar.addAction(self._act_cut)
        toolbar.addAction(self._act_copy)
        toolbar.addAction(self._act_paste)
        toolbar.addSeparator()
        toolbar.addAction(self._act_format_painter)
        toolbar.addSeparator()
        # 项目基本信息与导出工程数量表同组（brackets2 工具栏同款分组习惯）
        toolbar.addAction(self._act_basic_info)
        toolbar.addAction(self._act_export_excel)
        toolbar.addSeparator()
        toolbar.addAction(self._act_theme)
        toolbar.addAction(self._act_ai_panel)
        self.addToolBar(toolbar)

    def _build_toast(self) -> None:
        """主窗体不放状态栏：三栏直接顶到窗体底部，提示改由右下角浮层承载。"""
        self._toast = _StatusToast(self)

    # ------------------------------------------------------------------ 事件
    def _connect_events(self) -> None:
        bus().project_opened.connect(self._on_project_opened)
        bus().project_closed.connect(self._on_project_closed)
        bus().project_saved.connect(self._on_project_saved)
        bus().node_selected.connect(self._on_node_selected)
        # 工程名可能在任意入口被改（编辑菜单 / 树根节点重命名 / AI 工具），
        # 结构广播后统一刷新窗口标题；根节点重命名也会走这条路径。
        bus().tree_structure_changed.connect(self._update_title)
        bus().ai_context_changed.connect(self._on_ai_context_changed)
        bus().status_message.connect(self._set_status)
        ThemeManager.instance().theme_changed.connect(self._on_theme_changed)
        # 撤销快照的界面状态由主窗体提供，栈变化后刷新按钮可用态（brackets2 同款注入）
        undo_stack.set_ui_provider(self._capture_ui_state)
        undo_stack.set_listener(self._update_undo_actions)
        # commit 的 .stn2 落盘防抖：连续编辑（回车跳行录数）窗口内只写一次文件。
        # 挂起的写出在关闭工程 / 另存为 / 退出前由 project_io 主动落盘兜底。
        self._install_deferred_save()
        # commit 时刻界面还没按新数据刷新（unit_changed → QTimer 延后重装表格），
        # 广播落定后再回填栈顶快照的界面状态，撤销/重做恢复的选中才与用户所见一致
        for signal in (
            bus().unit_changed,
            bus().tree_structure_changed,
            bus().principle_changed,
            bus().project_opened,
        ):
            signal.connect(self._schedule_ui_patch)
        # 主题切换按钮文字与图标随当前主题变化：暗色 → 太阳「切换亮色…」、亮色 → 月亮「切换暗色…」
        self._act_theme.setText("切换亮色主题" if ThemeManager.instance().is_dark() else "切换暗色主题")
        self._set_theme_action_icon()

    def _on_project_opened(self, path: str) -> None:
        from app.core.models import base as _orm

        self._set_project_ui_visible(True)
        agent_context.update_context(
            unit_id=None,
            unit_name="",
            element_id=None,
            element_name="",
            source="gui" if _orm.is_open() else "headless",
        )
        if project_io.is_transient():
            # 临时工程：临时路径不进最近列表，浮层提示尚未保存
            self._set_project_actions(True)
            self._update_undo_actions()
            self._update_title()
            self._set_status("已创建临时项目（尚未保存），点击「保存」选择文件位置", 5000)
            return
        add_recent_project(path)
        update_config({"ui": {"last_dir": str(Path(path).parent)}})
        self._refresh_recent_menu()
        self._set_project_actions(True)
        self._update_undo_actions()
        self._update_title()
        self._set_status(f"已打开项目：{path}")

    def _on_project_saved(self, path: str) -> None:
        """保存成功提示（绑定方法连接：PySide 只持弱引用，窗口销毁自动断开）。"""
        # 显式保存 / 另存为（含 AI 保存工具）都广播本信号：
        # 写入「历史保存记录」，与「最近打开记录」各记各的（brackets2 同款）
        add_save_history(path)
        self._refresh_history_menu()
        # 显式保存已在 project_io 里刷新已保存点，这里刷新标题清星号；
        # 界面保存与 AI 保存工具都广播本信号，标题在此统一刷新
        self._update_title()
        self._set_status(f"已保存：{path}")

    def _on_project_closed(self) -> None:
        agent_context.reset_context()
        self._set_project_actions(False)
        self._update_undo_actions()
        self._update_title()
        self._summary_panel.set_node(None)
        self._quantity_detail.set_node(None)
        self._show_main_tabs(0)
        self._set_project_ui_visible(False)

    def _on_node_selected(self, node: TreeNode | None) -> None:
        is_unit = node is not None and node.kind == KIND_UNIT
        agent_context.update_context(
            unit_id=node.id if is_unit else None,
            unit_name=node.name if is_unit else "",
            element_id=None,
            element_name="",
        )
        self._ai_panel.set_current_unit(
            node.id if is_unit else None,
            node.name if is_unit else "",
        )
        if node is None:
            self._show_main_tabs(0)
            return
        if node.kind == KIND_UNIT:
            # 子节点：构件列表 + 工程量明细表
            self._quantity_detail.set_node(node)
            self._show_main_tabs(1, 2)
        else:
            # 非子节点（工程根 / 标段）：费用汇总表 + 综合单价汇总表
            self._summary_panel.set_node(node)
            self._show_main_tabs(3, 4)

    def _show_main_tabs(self, *indexes: int) -> None:
        """按选中节点性质显示主面板 tab 组：未列出的 tab 一律隐藏。"""
        bar = self._main_tabs.tabBar()
        for index in range(bar.count()):
            bar.setTabVisible(index, index in indexes)
        if indexes:
            self._main_tabs.setCurrentIndex(indexes[0])

    def _on_main_tab_changed(self, _index: int) -> None:
        # 切换主面板 tab：页面不可见期间标脏的数据在此补载
        self._summary_panel.maybe_reload()
        self._quantity_detail.maybe_reload()

    def _on_theme_changed(self, _name: str) -> None:
        self._act_theme.setText("切换亮色主题" if ThemeManager.instance().is_dark() else "切换暗色主题")
        self._set_theme_action_icon()
        self._refresh_action_icons()
        if self._title_bar is not None:  # mac 上没有自绘标题栏
            self._title_bar.refresh_theme(ThemeManager.instance().current())
        elif is_mac():
            # mac：重套 chrome 同步 NSWindow 外观，系统标题文字颜色跟随主题亮暗
            apply_mac_window_chrome(self)
        self._unit_panel.refresh()
        self._ai_panel.refresh_theme()

    def _set_status(self, message: str, timeout: int = 0) -> None:
        """瞬时提示：走右下角浮层（状态栏已移除，界面顶到窗体底部）。"""
        self._toast.show_message(message, timeout)

    def _set_project_actions(self, enabled: bool) -> None:
        for action in self._project_actions:
            action.setEnabled(enabled)
        if not enabled:
            # 关闭工程后合槽项一律隐藏，等下次打开编辑菜单再按选中刷新
            for action in self._group_menu_actions():
                action.setVisible(False)
                action.setEnabled(False)
            join_menu = getattr(self, "_group_join_menu", None)
            if join_menu is not None:
                join_menu.menuAction().setVisible(False)
                join_menu.setEnabled(False)
            separator = getattr(self, "_group_separator", None)
            if separator is not None:
                separator.setVisible(False)

    def _group_menu_actions(self) -> tuple[QAction, ...]:
        return (
            self._act_group_create,
            self._act_group_dissolve,
            self._act_group_remove,
            self._act_group_move_left,
            self._act_group_move_right,
        )

    def _refresh_group_actions(self) -> None:
        """编辑菜单的合槽项：打开菜单时按当前选中刷新，口径与右键菜单一致。

        与右键菜单一样只显示当前有效的条目；整段没有任何有效项时连前面
        的分隔线一并隐藏。
        """
        from sqlalchemy import select

        from app.core.models import base as orm
        from app.core.models.models import TrenchGroup
        from app.services import project_io

        state = self._unit_panel.group_menu_state()
        groups = (
            list(orm.session().scalars(select(TrenchGroup).order_by(TrenchGroup.id)))
            if project_io.is_open()
            else []
        )
        can_group = state["can_group"]
        can_dissolve = state["can_dissolve"]
        is_member = state["member_id"] is not None
        can_join = state["can_join"] and bool(groups)

        def _show(action: QAction, visible: bool) -> None:
            action.setVisible(visible)
            action.setEnabled(visible)

        _show(self._act_group_create, can_group)
        _show(self._group_join_menu.menuAction(), can_join)
        _show(self._act_group_dissolve, can_dissolve)
        _show(self._act_group_remove, is_member)
        _show(self._act_group_move_left, is_member)
        _show(self._act_group_move_right, is_member)
        self._group_separator.setVisible(can_group or can_dissolve or is_member or can_join)

        self._group_join_menu.clear()
        if can_join:
            for group in groups:
                action = self._group_join_menu.addAction(group.name)
                connect_weak(
                    action.triggered,
                    self._unit_panel,
                    "join_group_from_selection",
                    group.id,
                )

    def _move_selected_in_group_left(self) -> None:
        self._unit_panel.move_selected_in_group(-1)

    def _move_selected_in_group_right(self) -> None:
        self._unit_panel.move_selected_in_group(1)

    def _update_title(self) -> None:
        path_hint = ""
        file_name = ""
        if not project_io.is_open():
            # 未开工程：标题就是应用名本身——Qt 会把 applicationDisplayName
            # （Section2）追加到窗口标题后，标题已含本名时不再追加，任务栏
            # 就只显示 Section2（开工程时显示“工程.stn2 - Section2”）
            title = APP_TITLE_NAME
        else:
            # 任务栏 / 开始菜单只显示文件名（Quotor 同款，不拼应用名）：
            # 已保存工程用工程文件名，临时工程按项目名给建议文件名（与
            # 保存对话框的建议一致）；距已保存点有修改时加 * 前缀
            path = project_io.current_path()
            name = (
                Path(path).name
                if path is not None
                else suggested_file_name(project_io.project_name())
            )
            title = f"{'*' if undo_stack.is_dirty() else ''}{name}"
            # 标题栏中段与窗口标题同源：同一份文件名 + 星号
            file_name = title
            # 状态栏已移除：工程路径改挂在标题提示上，信息不丢
            path_hint = str(path) if path else "（尚未保存到文件）"
        self.setWindowTitle(title)
        if self._title_bar is not None:  # mac 上标题只由系统菜单栏/红绿灯行呈现
            self._title_bar.set_file_name(file_name)
            self._title_bar.setToolTip(f"{title}\n{path_hint}" if path_hint else title)

    def _refresh_recent_menu(self) -> None:
        """重建「最近打开记录」条目；顶部清除项固定保留（brackets2 同款）。"""
        for action in self._recent_actions:
            self._recent_menu.removeAction(action)
            action.deleteLater()
        self._recent_actions.clear()
        recent = get_config().recent_projects
        if not recent:
            action = self._recent_menu.addAction("（空）")
            action.setEnabled(False)
            return
        for path in recent:
            action = self._recent_menu.addAction(path)
            # 夹带路径参数，走弱引用连接（lambda 会钉住主窗体）
            connect_weak(action.triggered, self, "_open_path", path)
            self._recent_actions.append(action)

    def _clear_recent(self) -> None:
        clear_recent_projects()
        self._refresh_recent_menu()

    def _refresh_history_menu(self) -> None:
        """重建「历史保存记录」条目；顶部清除项固定保留（brackets2 同款）。"""
        for action in self._history_actions:
            self._history_menu.removeAction(action)
            action.deleteLater()
        self._history_actions.clear()
        for path in get_config().save_history:
            action = self._history_menu.addAction(path)
            connect_weak(action.triggered, self, "_open_path", path)
            self._history_actions.append(action)

    def _clear_history(self) -> None:
        clear_save_history()
        self._refresh_history_menu()

    # ------------------------------------------------------------------ 工程操作
    def _edit_project_info(self) -> None:
        """编辑菜单「项目基本信息…」：编辑项目名称 / 项目编号 / 编制人。"""
        if not project_io.is_open():
            return
        info = project_io.basic_info()
        dialog = ProjectInfoDialog(
            self,
            project_name=(info.project_name or "") if info is not None else "",
            project_index=(info.project_index or "") if info is not None else "",
            author=(info.author or "") if info is not None else "",
        )
        if dialog.exec() != ProjectInfoDialog.DialogCode.Accepted:
            return
        self._apply_project_info(dialog.values())

    def _apply_project_info(self, values: dict) -> bool:
        """写回基本信息并刷新树 / 标题；返回是否真的发生了修改。"""
        try:
            changed = project_io.update_basic_info(**values)
        except ProjectIoError as error:
            self._error("项目基本信息", str(error))
            return False
        if changed:
            # 树面板比对结构指纹后重建（根节点显示名来自 BasicInfo），
            # 费用汇总等订阅方也会随广播刷新；标题由 tree_structure_changed 更新
            bus().tree_structure_changed.emit()
            self._update_title()
            self._set_status("项目基本信息已更新")
        return changed

    def _new_project(self) -> None:
        # 当前有未保存的临时工程时先询问（Quotor 同款）
        if not self._prompt_save_if_unsaved():
            return
        wizard = NewProjectWizard(self)
        if wizard.exec() != NewProjectWizard.DialogCode.Accepted:
            return
        values = wizard.values()
        # 不立即要求选择保存位置：先建临时工程，首次保存时再定路径
        spec = NewProjectSpec(**values)
        try:
            project_io.new_project(spec)
        except ProjectIoError as error:
            self._error("新建项目失败", str(error))
            return
        bus().project_opened.emit("")
        self._tree_panel.vm.load()

    def _prompt_save_if_unsaved(self, verb: str = "切换", *, refresh: bool = True) -> bool:
        """当前工程有未保存修改时提示保存（新建 / 打开 / 关闭工程 / 退出前）。

        “未保存”以窗口标题的 * 为准（撤销栈距已保存点有修改）：本工程提交即
        落盘，编辑内容其实已经自动写进 `.stn2`，但界面上仍是“未保存”；直接
        关掉会像强制保存，所以这里按标题星号询问。

        返回是否可以继续：
        - True：无未保存修改 / 已保存 / 用户选择不保存 → 继续
        - False：用户取消（或保存失败）→ 调用方应中止当前操作

        ``refresh=False`` 用于马上要关闭 / 替换工程的调用方：选择不保存时恢复
        出的工作库马上就被关掉，不必再刷新树与表格（避免关闭过程中触发重载）。
        """
        if not project_io.is_open() or not undo_stack.is_dirty():
            return True
        name = project_io.project_name() or "当前项目"
        if project_io.is_transient():
            message = f"“{name}”尚未保存到文件，是否在{verb}前保存？"
        else:
            message = f"“{name}”有未保存的修改，是否在{verb}前保存？"
        reply = FramelessMessageBox.question(
            self,
            f"确认{verb}",
            message,
            FramelessMessageBox.StandardButton.Save
            | FramelessMessageBox.StandardButton.Discard
            | FramelessMessageBox.StandardButton.Cancel,
            FramelessMessageBox.StandardButton.Save,
        )
        if reply == FramelessMessageBox.StandardButton.Save:
            return self._save_project()
        if reply == FramelessMessageBox.StandardButton.Discard:
            return self._discard_unsaved_changes(refresh=refresh)
        return False

    def _discard_unsaved_changes(self, *, refresh: bool = True) -> bool:
        """放弃未保存修改：工程文件与工作库恢复为最近一次显式保存的内容。

        工程提交即落盘，编辑内容通常已经在 `.stn2` 里；只丢弃挂起的写出不够，
        project_io 会用保存点快照重写文件并重建工作库。返回是否允许继续。
        """
        state = self._capture_ui_state() if refresh else None
        try:
            changed = project_io.discard_unsaved_changes()
        except (ProjectFileError, OSError) as error:
            if not project_io.is_open():
                bus().project_closed.emit()
            self._error("放弃修改失败", str(error))
            return False
        if changed:
            if refresh and state is not None:
                self._refresh_after_discard(state)
            self._set_status("已放弃未保存的修改", 3000)
        return True

    def _refresh_after_discard(self, state: dict) -> None:
        """按恢复出的工作库刷新界面（撤销恢复同款：重建树后按位置恢复选中）。"""
        self._unit_panel.mark_ids_stale()
        self._tree_panel.vm.load()
        bus().tree_structure_changed.emit()
        self._tree_panel.select_by_path(state.get("tree"))
        self._unit_panel.restore_ui_state(state.get("element"))
        self._update_undo_actions()

    def _open_project(self) -> None:
        if not self._prompt_save_if_unsaved():
            return
        start = get_config().last_dir or str(suggested_dir())
        target, _filter = QFileDialog.getOpenFileName(
            self, "打开项目", start, PROJECT_OPEN_FILE_FILTER
        )
        if target:
            self._open_path(target)

    def _open_path(self, path: str) -> None:
        # 重开当前工程不需要保存确认：open_project 会先把挂起的修改落盘再
        # 读回，内容不会丢（启动参数带工程时也走这里，此时还没有已打开工程）
        current = project_io.current_path()
        reopening_same = (
            current is not None and Path(path).resolve() == Path(current).resolve()
        )
        if not reopening_same and not self._prompt_save_if_unsaved():
            return
        if not Path(path).exists():
            self._error("打开项目失败", f"文件不存在：{path}")
            remove_recent_project(path)
            remove_save_history(path)
            self._refresh_recent_menu()
            self._refresh_history_menu()
            return
        try:
            opened = project_io.open_project(path)
        except ProjectLockedError as error:
            self._error("项目已打开", str(error))
            return
        except SchemaTooNewError as error:
            self._error("版本不兼容", str(error))
            return
        except NotAProjectFileError as error:
            self._error("无法打开", str(error))
            return
        except ProjectFileError as error:
            self._error("打开项目失败", str(error))
            return
        bus().project_opened.emit(str(opened) if opened else "")
        self._tree_panel.vm.load()
        self._show_migration_notice()

    def _show_migration_notice(self) -> None:
        """打开旧版文件 / 旧结构文件后的提示（brackets 同款：last_migration_notice）。

        标题由 project_io 给出：1.0 文件是“已转译旧版工程”，2.0 早期内测版
        保存的旧结构 .stn2 只是结构升级，不能也叫“旧版工程”。
        """
        notice = project_io.last_migration_notice()
        if notice:
            title = project_io.last_migration_title() or "项目文件已升级"
            FramelessMessageBox.information(self, title, notice)

    def _save_project(self) -> bool:
        """保存当前工程；返回是否成功（临时工程走另存为，取消选路径视为未保存）。"""
        if project_io.is_transient():
            # 首次保存：临时工程还没有文件，选好位置后转为正式工程
            target = self._prompt_save_as_path("保存项目")
            if target is None:
                return False
            return self._save_as_target(target, "保存失败")
        try:
            path = project_io.save()
        except (ProjectIoError, OSError) as error:
            self._error("保存失败", str(error))
            return False
        if path is not None:
            bus().project_saved.emit(str(path))
        return True

    def _save_project_as(self) -> None:
        target = self._prompt_save_as_path()
        if target is None:
            return
        self._save_as_target(target, "另存为失败")

    def _prompt_save_as_path(self, caption: str = "另存为") -> Path | None:
        """弹出文件选择框，让用户选保存位置（首次保存 / 另存为共用，Quotor 同款）。"""
        name = project_io.project_name() or "新建项目"
        current = project_io.current_path()
        if current is not None:
            start = str(current)
        else:
            start = str(Path(get_config().last_dir or str(suggested_dir())) / suggested_file_name(name))
        target, _filter = QFileDialog.getSaveFileName(self, caption, start, PROJECT_FILE_FILTER)
        return Path(target) if target else None

    def _save_as_target(self, target: Path, error_title: str) -> bool:
        """把当前工程保存到 target 并广播刷新；成功返回 True。"""
        try:
            path = project_io.save_as(target)
        except (ProjectIoError, OSError) as error:
            self._error(error_title, str(error))
            return False
        bus().project_saved.emit(str(path))
        bus().project_opened.emit(str(path))
        self._tree_panel.vm.load()
        return True

    def _export_excel(self) -> None:
        """导出工程数量表（定额 + 清单，brackets2 同款图标与交互）。"""
        from app.views.dialogs.export_excel_dialog import ExportExcelDialog

        dialog = ExportExcelDialog(self)
        dialog.exec()

    def _close_project(self) -> None:
        if not project_io.is_open():
            return
        # 关闭工程后工作库随即释放：放弃修改时不必再刷新界面
        if not self._prompt_save_if_unsaved("关闭", refresh=False):
            return
        project_io.close_project()
        bus().project_closed.emit()

    # ------------------------------------------------------------------ 撤销 / 重做
    def _install_deferred_save(self) -> None:
        """给 project_io 注入 `.stn2` 落盘防抖调度器（QTimer 单次触发）。

        连续 commit 时反复重启计时（窗口 = project_io._DEFERRED_FLUSH_MS），
        归零后执行挂起的写出；期间显式保存会把挂起清掉，回调空跑一次无害。
        """
        self._deferred_save_timer = QTimer(self)
        self._deferred_save_timer.setSingleShot(True)
        self._deferred_save_timer.setInterval(project_io._DEFERRED_FLUSH_MS)
        self._deferred_save_timer.timeout.connect(project_io.flush_pending_write)
        project_io.set_flush_scheduler(self._schedule_deferred_save)

    def _schedule_deferred_save(self, _callback) -> None:
        """防抖调度入口（project_io 每次带挂起内容的 commit 调用）：重置计时。

        回调固定是 project_io.flush_pending_write（timeout 信号已直连）。
        窗口销毁后底层 QTimer 已删除（测试里建窗又关窗的场景）：退回同步
        落盘，挂起内容不丢。
        """
        timer = self._deferred_save_timer
        try:
            import shiboken6

            if not shiboken6.isValid(timer):
                project_io.flush_pending_write()
                return
        except Exception:  # noqa: BLE001 - shiboken 不可用时照常走定时器
            pass
        timer.start()

    def _capture_ui_state(self) -> dict:
        """撤销快照携带的界面状态：树选中位置 + 工作台焦点（brackets2 同款）。"""
        return {
            "tree": self._tree_panel.selection_path(),
            "element": self._unit_panel.ui_state(),
        }

    def _schedule_ui_patch(self, *_args) -> None:
        """提交广播落定后（延后的表格重装执行完）回填栈顶快照的界面状态。"""
        QTimer.singleShot(0, self._patch_top_ui)

    def _patch_top_ui(self) -> None:
        if project_io.is_open():
            undo_stack.patch_top_ui(self._capture_ui_state())

    def _update_undo_actions(self) -> None:
        self._act_undo.setEnabled(project_io.is_open() and undo_stack.can_undo())
        self._act_redo.setEnabled(project_io.is_open() and undo_stack.can_redo())
        # 撤销栈变化（修改 / 撤销 / 重做 / 新开工程）后同步标题星号：
        # 当前内容与已保存点不同 → 加 *（is_dirty 按内容比较，撤销回
        # 已保存内容时星号自动消失；标题刷新与按钮可用态同源同频）
        self._update_title()

    def _undo(self) -> None:
        self._restore_from_stack(undo_stack.undo(), "撤销")

    def _toggle_format_painter(self, checked: bool) -> None:
        """格式刷开关（工具栏 / 编辑菜单）：面板据此取样板或结束。"""
        self._unit_panel.set_format_painter(checked)

    def _redo(self) -> None:
        self._restore_from_stack(undo_stack.redo(), "重做")

    def _restore_from_stack(self, result, verb: str) -> None:
        """撤销 / 重做：重建工作库 → 重建树与原则横条 → 恢复选中与焦点。

        树面板按新库重建后 id 全部改变，树选中、主表格焦点都按快照里的
        位置恢复；位置失效（如撤销"新增"后该行已不存在）时逐级回落。
        """
        if result is None:
            return
        data, ui = result
        try:
            project_io.restore_snapshot(data)
        except ProjectIoError as error:
            if not project_io.is_open():
                bus().project_closed.emit()
            self._error(f"{verb}失败", str(error))
            return
        state = ui if isinstance(ui, dict) else {}
        tree_path = state.get("tree")
        # 撤销 / 重做的选中以"该步修改的条目"为准（相邻快照对比得出，
        # 不受操作间浏览影响）；无可定位差异时退回快照携带的视图。
        # 单价步骤（"price", key）在树选中恢复后另跳单价表，见 _focus_price_edit
        focus = undo_stack.last_focus()
        price_key = None
        if isinstance(focus, tuple) and len(focus) == 2 and focus[0] == "price":
            price_key = str(focus[1])
        elif focus is not None:
            (seg_index, unit_index), row = focus
            tree_path = (seg_index, unit_index)
            element_state = state.get("element")
            if not isinstance(element_state, dict):
                element_state = {}
                state["element"] = element_state
            prev_cell = element_state.get("cell")
            column = (
                int(prev_cell[1])
                if isinstance(prev_cell, (tuple, list)) and len(prev_cell) == 2
                else 0
            )
            element_state["cell"] = (-1, -1) if row is None else (row, column)
        # 重建后的库里构件 id 按位置重新编号：表格行上的旧 id 全部作废，
        # 重载期间不得再按 id 恢复选中（否则会跳到任意行），选中由快照恢复
        self._unit_panel.mark_ids_stale()
        # 先重建树并广播结构变化（原则横条重载、旧单位工程引用作废），
        # 再恢复树选中（联动单位工程面板装填），最后恢复表格焦点与页签
        self._tree_panel.vm.load()
        bus().tree_structure_changed.emit()
        self._tree_panel.select_by_path(tree_path)
        self._unit_panel.restore_ui_state(state.get("element"))
        if price_key is not None:
            self._focus_price_edit(price_key)
        self._update_undo_actions()

    def _focus_price_edit(self, key: str) -> None:
        """单价步骤的撤销 / 重做：跳到该步实际修改的单价单元格。

        落点按恢复后的树选中决定（单价编辑只发生在两张表里，编辑发生时的
        树选中性质就是这张表）：单位工程 → 工程量明细表，工程根 / 标段 →
        综合单价汇总表。切 tab 触发 currentChanged → maybe_reload 补载脏页，
        面板定位不到（联动兄弟行 / key 不在范围）时保持当前选中。
        """
        node = self._tree_panel.current_node
        if node is None:
            return
        if node.kind == KIND_UNIT:
            self._main_tabs.setCurrentWidget(self._quantity_detail)
            self._quantity_detail.locate_price_row(key)
        else:
            self._main_tabs.setCurrentWidget(self._summary_panel.price_page)
            self._summary_panel.locate_price_row(key)

    def _toggle_theme(self) -> None:
        name = ThemeManager.instance().toggle(QApplication.instance())
        update_config({"ui": {"theme": name}})
        self._set_status("已切换到暗色主题" if name == "dark" else "已切换到亮色主题", 3000)

    def _toggle_formula_display(self, checked: bool) -> None:
        """视图菜单「显示算式」：切主表格埋深 / 数量列非编辑态的显示口径。"""
        update_config({"ui": {"depth_amount_display": "formula" if checked else "result"}})
        self._unit_panel.refresh_depth_amount_display()
        self._set_status(
            "埋深 / 数量列非编辑状态将显示算式原文" if checked else "埋深 / 数量列非编辑状态将显示计算结果",
            3000,
        )

    def _toggle_ai_panel(self) -> None:
        expanded = not self._ai_panel.isVisible()
        self._apply_ai_visible(expanded)
        update_config({"ui": {"ai_panel_expanded": expanded}})

    def _ai_settings(self) -> None:
        """AI 模型配置（M7）。"""
        from app.views.dialogs.ai_settings_dialog import AiSettingsDialog

        dialog = AiSettingsDialog(self)
        dialog.exec()
        self._ai_panel._refresh_hint()

    # ------------------------------------------------------------------ MCP
    def _mcp_settings(self) -> None:
        from app.views.dialogs.mcp_settings_dialog import McpSettingsDialog

        dialog = McpSettingsDialog(self)
        dialog.exec()

    def _start_mcp_if_enabled(self) -> None:
        # 状态栏已移除：MCP 运行状态改在「AI → MCP 服务」对话框里看，
        # 启动结果走底部浮层提示一次，不再常驻占一行界面
        if not get_config().mcp_enabled:
            return
        ok, message = McpServerController.instance().start()
        if ok:
            status = McpServerController.instance().status()
            port = status.get("port")
            bus().status_message.emit(f"MCP 服务已启动 · 127.0.0.1:{port}", 5000)
        else:
            bus().status_message.emit(message, 8000)

    def _on_ai_context_changed(self, payload) -> None:
        """子面板（主表格选中行）更新 AI 上下文中的构件信息。"""
        if not isinstance(payload, dict):
            return
        agent_context.update_context(
            element_id=payload.get("element_id"),
            element_name=payload.get("element_name", ""),
        )

    def _confirm_ai_write(self, preview: dict) -> bool:
        """全局写操作确认卡（内置 AI 与外部 MCP 共用，界面线程执行）。

        用 Quotor 同款的结构化确认窗（宽 480 的卡片：操作 / 目标 / 摘要 /
        变更详情 / 撤销提示），而不是一行行拼进消息框——消息框宽度随文字
        伸缩，长参数会把窗体撑得又宽又扁，和 Quotor 的确认卡完全不同。
        """
        from app.views.dialogs.ai_confirm_dialog import AiConfirmDialog

        dialog = AiConfirmDialog(preview, self)
        approved = dialog.exec() == QDialog.DialogCode.Accepted
        if approved:
            bus().status_message.emit("AI 正在执行写操作…", 3000)
        return approved

    def _associate_project_files(self) -> None:
        """把 .stn2 设为当前程序的默认打开类型，并安装金色 .stn2 文件图标。

        1.0 版启动时会询问是否关联 .stn；2.0 改成帮助菜单里的显式入口，避免
        每次启动都打扰用户。关联写入当前用户注册表（HKCU\\Software\\Classes），
        不需要管理员权限；同时清掉旧的 UserChoice，让本程序真正成为默认程序，
        并安装 resources/icons/stn2.ico（金色 .stn2 文件图标）。
        """
        from app.services import file_association

        if not file_association.is_supported():
            FramelessMessageBox.information(
                self,
                "关联 .stn2 项目文件",
                "文件关联功能目前只支持 Windows。",
            )
            return

        try:
            source = file_association.icon_source_path()
            if not source.is_file():
                raise file_association.FileAssociationError(
                    f"找不到 .stn2 文件图标：{source}\n"
                    "安装包可能不完整，请重新安装软件。"
                )
            program = file_association.application_display_path()
            icon = file_association.icon_target_path()
        except Exception as error:  # noqa: BLE001 - 只提示，不打断主流程
            self._error("关联 .stn2 项目文件", str(error))
            return

        approved = (
            FramelessMessageBox.question(
                self,
                "关联 .stn2 项目文件",
                "将把 .stn2 项目文件设为用当前程序打开，并把系统里的 .stn2\n"
                "文件图标换成新的金色图标。\n\n"
                f"程序：{program}\n"
                f"图标：{icon}\n\n"
                "关联写入当前用户的注册表，不需要管理员权限。是否继续？",
                FramelessMessageBox.StandardButton.Yes
                | FramelessMessageBox.StandardButton.No,
                FramelessMessageBox.StandardButton.Yes,
                button_texts={
                    FramelessMessageBox.StandardButton.Yes: "关联",
                    FramelessMessageBox.StandardButton.No: "取消",
                },
            )
            == FramelessMessageBox.StandardButton.Yes
        )
        if not approved:
            return

        try:
            result = file_association.associate()
        except Exception as error:  # noqa: BLE001 - 注册表失败要给用户看原因
            self._error("关联失败", f"未能写入 .stn2 文件关联：\n{error}")
            return

        if result.user_choice_existed and not result.user_choice_cleared:
            default_note = (
                "\n\n注意：系统里原本已有 .stn2 的默认打开方式，Windows 不允许"
                "程序自动替换。\n请在 .stn2 文件上右键 → 打开方式 → 选择其他应用 →"
                " Section 2.0，并勾选“始终使用此应用”。"
            )
        else:
            default_note = "\n\n已将 Section 2.0 设为 .stn2 文件的默认打开程序。"
        dev_note = (
            ""
            if getattr(sys, "frozen", False)
            else "\n\n当前是开发环境：关联指向 Python 解释器和 main.py；"
            "打包版会关联 Section2.exe。"
        )
        FramelessMessageBox.information(
            self,
            "关联成功",
            ".stn2 项目文件已关联到 Section 2.0，文件图标也已更新。"
            f"{default_note}\n\n"
            f"图标：{result.icon_path}\n\n"
            "如果资源管理器没有立即刷新图标，请稍等几秒或重新打开一个文件夹。"
            f"{dev_note}",
        )

    def _about(self) -> None:
        # 内测版额外标注渠道并提醒备份：同事拿到的包可能不是正式数据格式
        channel = "内测版" if IS_PRERELEASE else "正式版"
        notice = (
            "<br><br><b>这是内测版本，请先备份项目数据后再试用。</b><br>"
            "反馈问题时请附上上面的完整版本号。"
            if IS_PRERELEASE
            else ""
        )
        FramelessMessageBox.about(
            self,
            "关于 Section",
            f"{APP_DISPLAY_NAME}　版本 {APP_VERSION}（{channel}）<br><br>"
            "线性工程（市政管道）工程量计算软件，Python + PySide6 重写版。<br>"
            "项目文件：.stn2（1.0 兼容头 + JSON 数据体；.stn 为 1.0 旧版文件）<br><br>"
            "参考初代 C# 版 section 1.2.2.171220_beta。"
            f"{notice}",
        )

    def _error(self, title: str, message: str) -> None:
        FramelessMessageBox.warning(self, title, message)

    def _open_manual(self) -> None:
        """打开随程序分发的使用手册（resources/manual/Section2使用手册.pdf）。

        用系统默认的 PDF 阅读器打开（QDesktopServices 按文件关联选应用），
        软件不内嵌文档查看器；手册缺失（如手工删改了安装目录）时提示而不是崩溃。
        手册的 Word 源文件在仓库 docs/Section2使用手册.docx，改版后重新导出 PDF。
        """
        manual_path = resources_dir() / "manual" / "Section2使用手册.pdf"
        if not manual_path.is_file():
            FramelessMessageBox.warning(
                self,
                "使用手册",
                f"未找到使用手册文件：\n{manual_path}\n\n"
                "请重新安装软件，或向软件提供方索取手册文件。",
            )
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(manual_path)))

    # ------------------------------------------------------------------ 退出
    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """退出前检查未保存修改，然后停止 MCP、落盘并释放锁。"""
        # 有未保存修改（标题带 *）时先提示保存；用户取消则不关闭。
        # 关闭后工作库随即释放：放弃修改时不必再刷新界面
        if not self._prompt_save_if_unsaved("关闭", refresh=False):
            event.ignore()
            return
        McpServerController.instance().stop()
        from app.agent.confirm_policy import uninstall_confirm_handler

        uninstall_confirm_handler()
        try:
            project_io.close_project()
        except Exception as error:  # pragma: no cover - 退出路径不阻塞
            self._set_status(f"关闭项目时出错：{error}", 5000)
        # 撤销防抖调度器：窗口销毁后 QTimer 随之删除，恢复同步写避免悬空调用
        project_io.set_flush_scheduler(None)
        super().closeEvent(event)
