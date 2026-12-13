"""主题与全局样式表。

一套 ThemeColors 调色板 + 由调色板生成整份 QSS / QPalette / 原生 color scheme
+ ThemeManager 单例，切换主题时重新生成并 setStyleSheet / setPalette，同时
发出 theme_changed 供自绘控件重绘。

QSS 用 string.Template（$token）而不是 f-string：样式表里 {} 太多，
f-string 需要把每个大括号都转义成 {{}}，极易出错。

标准按钮（对话框/消息框里的确定、取消、保存等）**不再交给系统原生样式**，
统一由 app/views/widgets/button_style.py 的 ButtonStyle（QProxyStyle）自绘，
外观与悬停/按下反馈回到 alpha.2 的按钮 QSS 观感。平台差异只剩按钮的排列
顺序、默认按钮与宽度策略，见 app/views/widgets/platform_buttons.py。

因此 QSS 里不写任何通用 QPushButton 背景/边框规则：一旦写了，Qt 会改走
QStyleSheetStyle 渲染，ButtonStyle 就接管不到。带 role / objectName 的
功能性按钮（icon-btn、分段控件、AI 发送等）仍由 QSS 绘制，它们本来就是
alpha.2 的自绘规则。

注意：Windows 的原生样式（Win11 的 windows11）绘制其它原生控件时并不读
应用 QPalette，而是读 QStyleHints.colorScheme()（系统深/浅色）。只同步
调色板会出现“深色软件界面 + 浅色系统 = 浅色文字画在浅色控件上”的不可见
控件，所以 apply 里还要用 _sync_color_scheme 把 color scheme 一并覆盖成
应用主题。
"""

from __future__ import annotations

from dataclasses import dataclass
from string import Template

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtSvg import QSvgRenderer

from app.core.paths import ensure_app_data_dir


@dataclass(frozen=True)
class ThemeColors:
    name: str
    primary: str
    primary_hover: str
    primary_pressed: str
    primary_soft: str
    bg_window: str
    bg_card: str
    bg_input: str
    bg_hover: str
    bg_pressed: str
    bg_dialog: str
    item_hover: str
    text_primary: str
    text_secondary: str
    text_disabled: str
    text_inverse: str
    border: str
    border_strong: str
    border_focus: str
    success: str
    warning: str
    danger: str
    table_alt_row: str
    table_grid: str
    table_selected_bg: str
    table_selected_border: str
    scrollbar_handle: str
    scrollbar_handle_hover: str
    font_family: str
    font_family_mono: str


_CJK_FONTS = '"Source Han Sans SC", "Noto Sans CJK SC", "PingFang SC", "Microsoft YaHei", sans-serif'
_MONO_FONTS = '"JetBrains Mono", "Cascadia Mono", Consolas, monospace'

LIGHT = ThemeColors(
    name="light",
    primary="#3B82F6",
    primary_hover="#2563EB",
    primary_pressed="#1D4ED8",
    primary_soft="#EFF6FF",
    bg_window="#F7F8FA",
    bg_card="#FFFFFF",
    bg_input="#FFFFFF",
    bg_hover="#F1F5F9",
    bg_pressed="#E2E8F0",
    bg_dialog="#FFFFFF",
    item_hover="#DCE8FB",
    text_primary="#0F172A",
    text_secondary="#64748B",
    text_disabled="#94A3B8",
    text_inverse="#FFFFFF",
    border="#E5E7EB",
    border_strong="#D1D5DB",
    border_focus="#3B82F6",
    success="#10B981",
    warning="#F59E0B",
    danger="#EF4444",
    table_alt_row="#F2F4F7",
    table_grid="#D1D5DB",
    table_selected_bg="#B4D6FF",
    table_selected_border="#1D4ED8",
    scrollbar_handle="#CBD5E1",
    scrollbar_handle_hover="#94A3B8",
    font_family=_CJK_FONTS,
    font_family_mono=_MONO_FONTS,
)

DARK = ThemeColors(
    name="dark",
    primary="#60A5FA",
    primary_hover="#93C5FD",
    primary_pressed="#3B82F6",
    primary_soft="#2F3B4D",
    bg_window="#383838",
    bg_card="#3D3D3D",
    bg_input="#424242",
    bg_hover="#454545",
    bg_pressed="#4D4D4D",
    bg_dialog="#3D3D3D",
    item_hover="#2D5A8A",
    text_primary="#F0F0F0",
    text_secondary="#C0C0C0",
    text_disabled="#7A7A7A",
    text_inverse="#0F172A",
    border="#4A4A4A",
    border_strong="#5A5A5A",
    border_focus="#60A5FA",
    success="#34D399",
    warning="#FBBF24",
    danger="#F87171",
    table_alt_row="#383838",
    table_grid="#4A4A4A",
    table_selected_bg="#345E8C",
    table_selected_border="#6366F1",
    scrollbar_handle="#5A5A5A",
    scrollbar_handle_hover="#6A6A6A",
    font_family=_CJK_FONTS,
    font_family_mono=_MONO_FONTS,
)


def _write_svg(name: str, color: str, body: str, view_box: str = "0 0 24 24") -> str:
    """把随主题变色的极简 SVG 写到用户数据目录并返回 QSS 可用的路径。

    组合框箭头、复选框对勾用 QSS 的 border 画在高分屏上会变成小圆点，
    所以落成 svg 文件由 QSS image 引用。``view_box`` 可裁掉 glyph 周围的
    空白（如下拉箭头只占 24 视图框的中间部分），让 12px 图像里箭头贴满。
    """
    path = ensure_app_data_dir() / f"section2-{name}-{color.lstrip('#')}-{view_box.replace(' ', '')}.svg"
    if not path.exists():
        path.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="{box}" '
            'fill="none" stroke="{color}" stroke-width="2.4" stroke-linecap="round" '
            'stroke-linejoin="round">{body}</svg>'.format(box=view_box, color=color, body=body),
            encoding="utf-8",
        )
    return path.as_posix()


_QSS = Template(
    """
/* ===================== 全局 ===================== */
/* 不设全局 color / outline：文字色由 build_palette 同步进 QPalette，键盘
   焦点指示交还原生控件样式；标准按钮的键盘焦点用 1px 边框变色表达
   （不画内侧焦点框，alpha.2 的按钮 QSS 也没有），需要抹掉焦点框的其它
   自绘控件在各自规则里单独写 outline: none。
   主窗体是无边框半透明窗口（rounded_window），普通 QWidget 容器必须有
   不透明底色，否则整块透明透出桌面——用 .QWidget（精确类选择器，只命中
   QWidget 本身、不命中 QPushButton 等子类）恢复全局底色，标准按钮
   （ButtonStyle 自绘）不受影响。 */
* {
    font-family: $font_family;
    font-size: 13px;
}
.QWidget { background-color: $bg_window; }
QMainWindow, QDialog { background-color: $bg_window; }
/* 对话框内部保持透明（对话框 body 是 bg_dialog，容器不再垫 bg_window）；
   .QWidget 的特异性高于 QDialog QWidget 类型选择器，必须用 QDialog .QWidget */
QDialog .QWidget { background: transparent; }
QWidget[role="panel"] { background-color: $bg_card; }
/* 白底页面里的辅助行/容器：让页面底色透出来（否则全局 QWidget 灰底显成灰条） */
QWidget[role="ghost"] { background: transparent; }
QWidget[role="card"], QFrame[role="card"] {
    background-color: $bg_card;
    border: 1px solid $border;
    border-radius: 8px;
}
QWidget[role="toolbar-strip"] {
    background-color: $bg_card;
    border-bottom: 1px solid $border;
}
QLabel { background: transparent; }
QLabel[role="title"] { font-size: 13px; font-weight: 600; color: $text_secondary; padding: 2px 4px; }
QLabel[role="hint"] { color: $text_secondary; }
QLabel[role="error"] { color: $danger; }
QLabel[role="mono"] { font-family: $font_family_mono; }
/* 占位提示与普通文字同号：Quotor 没有 14px 的例外，全局只有 13px 一档正文 */
QLabel[role="placeholder"] { color: $text_disabled; }
QLabel[role="badge"] {
    background-color: $primary_soft;
    color: $primary;
    border-radius: 4px;
    padding: 2px 6px;
    font-size: 12px;
}

/* ===================== 菜单栏 / 菜单 ===================== */
QMenuBar {
    background-color: $bg_card;
    border-bottom: 1px solid $border;
    padding: 2px 4px;
}
QMenuBar#TitleBarMenuBar { background: transparent; border: none; spacing: 2px; }
QMenuBar#TitleBarMenuBar::item { padding: 6px 10px; background: transparent; border-radius: 4px; color: $text_secondary; }
QMenuBar#TitleBarMenuBar::item:selected { background-color: $bg_hover; color: $text_primary; }
QMenuBar#TitleBarMenuBar::item:pressed { background-color: $bg_pressed; }
QFrame#FramelessTitleBar {
    background-color: $bg_card;
    border-bottom: 1px solid $border;
    /* 无边框窗体的自绘圆角（rounded_window._RADIUS），QSS 抗锯齿填充，
       mask 已移除，贴角子控件自己画出圆角轮廓 */
    border-top-left-radius: 8px;
    border-top-right-radius: 8px;
}
QLabel#TitleBarIcon { color: $primary; font-weight: 700; font-size: 15px; background: transparent; padding: 0 2px 0 0; }
/* 标题栏中段的当前文件名：按整个标题栏宽度居中（几何由主窗体摆放） */
QLabel#TitleBarFileName {
    background: transparent;
    color: $text_primary;
    font-size: 13px;
    font-weight: 500;
}
QToolButton#WindowBtn {
    background: transparent;
    border: none;
    border-radius: 0;
    padding: 0;
}
QToolButton#WindowBtn:hover { background-color: $bg_hover; }
QToolButton#WindowBtn:pressed { background-color: $bg_pressed; }
/* 关闭按钮位于窗体右上角：悬停/按下的背景要随窗体轮廓裁圆，否则红色
   悬停块会以方角探出圆角弧线 */
QToolButton#WindowBtn[kind="close"] {
    border: 1px solid transparent;
    border-top-right-radius: 8px;
}
QToolButton#WindowBtn[kind="close"]:hover { background-color: $danger; }
QMenuBar::item { padding: 5px 10px; background: transparent; border-radius: 6px; }
QMenuBar::item:selected { background-color: $bg_hover; }
QMenuBar::item:pressed { background-color: $bg_pressed; }
/* 菜单（浮层卡片化，尺寸与 Quotor 一致：外边距 6px、条目左右 12/24px、
   条目圆角 4px）。AI 面板的模型来源下拉直接用这套规则，条目内边距再大就会
   比 Quotor 的菜单又宽又挤 */
QMenu {
    background-color: $bg_card;
    border: 1px solid $border;
    border-radius: 8px;
    padding: 6px;
}
QMenu::item { padding: 6px 24px 6px 12px; border-radius: 4px; color: $text_primary; }
QMenu::item:selected { background-color: $item_hover; }
QMenu::item:disabled { color: $text_disabled; }
QMenu::separator { height: 1px; background-color: $border; margin: 4px 8px; }
QMenu::icon { padding-left: 8px; }

/* ===================== 工具栏 ===================== */
QToolBar {
    background-color: $bg_card;
    border-bottom: 1px solid $border;
    padding: 6px 10px;
    spacing: 4px;
}
QToolBar::separator { width: 1px; background-color: $border; margin: 6px 6px; }
QToolButton {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 6px 10px;
    color: $text_primary;
    outline: none;
}
QToolButton:hover { background-color: $bg_hover; }
QToolButton:pressed { background-color: $bg_pressed; }
QToolButton:disabled { color: $text_disabled; }
QToolButton[role="icon-btn"] { padding: 4px 6px; }
/* AI 面板展开/收起竖条：底色与箭头全部自绘（widgets/panel_splitter.py），
   QSS 只负责把 QPushButton 的默认白底和边框让掉，免得悬停时出现双层背景 */
QPushButton[role="toggle-bar"] {
    background: transparent;
    border: none;
    border-radius: 0;
    padding: 0;
    margin: 0;
    outline: none;
}

/* ===================== 状态提示浮层 / 窗体底部圆角 ===================== */
/* 主窗体没有状态栏（三栏直接顶到窗体最下方），瞬时提示改为绝对定位的
   浮层，浮在内容之上、不占布局高度。 */
QLabel#StatusToast {
    background-color: $bg_card;
    border: 1px solid $border;
    border-radius: 6px;
    color: $text_secondary;
    padding: 6px 12px;
}
/* 贴窗体底部的左右两栏自己倒圆下角：否则方角会顶出窗体圆角弧线外面
   （Qt 的 QSS 背景只有规则里带 border 时才按圆角裁剪）。
   border 必须填成面板自身的底色，不能写 transparent —— 无边框窗体的
   背景是透明的，透明 border 那 1px 会直接透出窗体后方，形成一条缝隙。 */
QSplitter#MainSplitter {
    background-color: $bg_window;
    border: 1px solid $bg_window;
    border-bottom-left-radius: 8px;
    border-bottom-right-radius: 8px;
}
/* 左右两栏是 TreePanel / AiPanel 子类（.QWidget 命不中），显式给底色 */
QWidget#TreePanelColumn {
    background-color: $bg_window;
    border: 1px solid $bg_window;
    border-bottom-left-radius: 8px;
}
QWidget#AiPanelColumn, QWidget#AiColumnContainer {
    background-color: $bg_window;
    border: 1px solid $bg_window;
    border-bottom-right-radius: 8px;
}
/* 竖条自身的底色/圆角由自绘负责（折叠时贴窗体右下角，见 panel_splitter） */

/* ===================== 分隔条 ===================== */
/* 应用内的分割条都换成了自绘手柄（widgets/panel_splitter.py）：抓取区 6px、
   只画居中 1px 线，悬停/拖拽时线变 border_focus。实际粗细由各处的
   setHandleWidth(SPLITTER_HANDLE_WIDTH) 决定，下面这几条只是给万一出现的
   原生 QSplitter 兜底，手柄自身的背景由控件级样式让空 */
QSplitter::handle { background-color: $border; }
QSplitter::handle:horizontal { width: 1px; }
QSplitter::handle:vertical { height: 1px; }
QSplitter::handle:hover { background-color: $border_focus; }
/* 主三栏保持兜底：万一自绘失效，::handle:hover 也别把整条抓取区刷成实色 */
QSplitter#MainSplitter::handle,
QSplitter#MainSplitter::handle:hover { background: transparent; }

/* ===================== 输入控件 ===================== */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit, QTimeEdit, QPlainTextEdit, QTextEdit, QTextBrowser {
    background-color: $bg_input;
    border: 1px solid $border;
    border-radius: 6px;
    padding: 6px 10px;
    selection-background-color: $primary;
    selection-color: $text_inverse;
    /* 焦点指示由 :focus 的 border_focus 边框表达，不再叠加原生焦点框 */
    outline: none;
}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover, QPlainTextEdit:hover, QTextEdit:hover {
    border-color: $border_strong;
}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus,
QDateEdit:focus, QPlainTextEdit:focus, QTextEdit:focus {
    border-color: $border_focus;
}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled,
QPlainTextEdit:disabled, QTextEdit:disabled {
    background-color: $bg_hover;
    color: $text_disabled;
}
QLineEdit[invalid="true"], QComboBox[invalid="true"] { border-color: $warning; }
/* 组合框：与 Quotor 新建窗体一致（下拉箭头用主题色 SVG，列表项圆角悬停）。
   右内边距压到 2px（左 10px 不变）：文字与箭头之间的白边主要是右内边距 +
   箭头区叠加出来的，收掉右内边距即可，箭头图形本身保持原样 */
QComboBox {
    padding: 6px 2px 6px 10px;
}
QComboBox::drop-down { border: none; width: 14px; background: transparent; }
QComboBox::down-arrow { image: url($combo_arrow); width: 12px; height: 12px; margin-right: 2px; }
QComboBox::down-arrow:disabled { image: url($combo_arrow_disabled); }
QComboBox QAbstractItemView {
    background-color: $bg_card;
    border: 1px solid $border;
    border-radius: 6px;
    padding: 4px;
    selection-background-color: $item_hover;
    selection-color: $text_primary;
    outline: none;
}
QComboBox QAbstractItemView::item {
    padding: 0px 0px;
    border-radius: 4px;
    color: $text_primary;
    background-color: transparent;
}
QComboBox QAbstractItemView::item:hover,
QComboBox QAbstractItemView::item:selected {
    background-color: $item_hover;
    color: $text_primary;
}

/* ===================== 按钮 ===================== */
/* 标准按钮由 ButtonStyle（views/widgets/button_style.py）自绘：普通按钮
   bg_card + border_strong + 6px 圆角，默认按钮主色填充；悬停/按下/禁用
   分别是 bg_hover / bg_pressed / text_disabled。这里刻意不写通用 QPushButton
   规则——写了就会改走 QStyleSheetStyle，ButtonStyle 接管不到。
   顺序/默认按钮/对齐/宽度仍由 widgets/platform_buttons.py 统一安排。
   只有自绘功能性控件（+/- 小方块、分段控件、AI 发送等）保留 QSS。 */
/* 固定尺寸的小方块按钮（+、↑、↓ 等）：不套通用按钮规则后自带完整盒子，
   默认内边距会把单字符裁掉。字号按 Quotor 的图标尺寸取 16px（Quotor 这些
   按钮画的是 16px 的 svg 图标）：18px 是纯文字号，比周围 13px 正文重一圈，
   也是全项目唯一比 Quotor 明显偏大的控件文字 */
QPushButton[role="icon-btn"] {
    background-color: $bg_card;
    border: 1px solid $border_strong;
    border-radius: 6px;
    padding: 2px;
    font-size: 16px;
    color: $text_primary;
    outline: none;
}
QPushButton[role="icon-btn"]:hover { background-color: $bg_hover; }
QPushButton[role="icon-btn"]:pressed { background-color: $bg_pressed; }
QPushButton[role="icon-btn"]:disabled {
    color: $text_disabled;
    border-color: $border;
    background-color: $bg_hover;
}
/* 工程量明细表表头右侧的表格动作按钮（SVG 图标 + 文字）：常态透明，
   与同排分段控件的未选中态同色，悬停才浮起一层浅底 */
QToolButton[role="table-action"] {
    background: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 4px 10px;
    color: $text_secondary;
    outline: none;
}
QToolButton[role="table-action"]:hover {
    background-color: $bg_hover;
    color: $text_primary;
}
QToolButton[role="table-action"]:pressed { background-color: $bg_pressed; }
QToolButton[role="table-action"]:disabled { color: $text_disabled; }

/* ===================== 勾选 ===================== */
QCheckBox, QRadioButton { background: transparent; spacing: 6px; }
/* 指示器 14px / 圆角 3px（Quotor 同款）：15px 比 13px 正文高出一截，
   表单里一列勾选框看起来比标签还重 */
QCheckBox::indicator, QRadioButton::indicator { width: 14px; height: 14px; }
QCheckBox::indicator {
    background-color: $bg_input;
    border: 1px solid $border_strong;
    border-radius: 3px;
}
QCheckBox::indicator:checked {
    background-color: $primary;
    border-color: $primary;
    image: url($check_mark);
}
QCheckBox::indicator:disabled { background-color: $bg_hover; border-color: $border; }
QRadioButton::indicator { border: 1px solid $border_strong; border-radius: 7px; background-color: $bg_input; }
QRadioButton::indicator:checked { background-color: $primary; border-color: $primary; }

/* ===================== 分组框 ===================== */
QGroupBox {
    background-color: transparent;
    border: 1px solid $border;
    border-radius: 8px;
    margin-top: 10px;
    padding: 10px 10px 8px 10px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 4px;
    color: $text_secondary;
    font-weight: 600;
}

/* ===================== 标签页 ===================== */
QTabWidget::pane {
    background-color: $bg_card;
    border: 1px solid $border;
    border-radius: 8px;
    top: -1px;
}
QTabBar { background: transparent; outline: none; }
QTabBar::tab {
    background: transparent;
    border: 1px solid transparent;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 14px;
    margin-right: 2px;
    color: $text_secondary;
}
QTabBar::tab:hover { background-color: $bg_hover; color: $text_primary; }
QTabBar::tab:selected {
    background-color: $bg_card;
    border-color: $border;
    border-bottom-color: $bg_card;
    color: $primary;
    font-weight: 600;
}

/* ===================== 分段控件（页内同层视图切换，Apple HIG NSSegmentedControl 同款） ===================== */
/* 轨道用 bg_pressed（暗色 #4D4D4D / 亮色 #E2E8F0），在 bg_card 页面上足够跳出来；
   选中段浮起 primary_soft 卡片底 + primary 文字（与主面板 tab 选中色一致） */
QWidget[role="segment-host"] {
    background-color: $bg_pressed;
    border: 1px solid $border;
    border-radius: 8px;
}
QPushButton[role="segment-btn"] {
    background: transparent;
    border: none;
    border-radius: 6px;
    padding: 3px 16px;
    color: $text_secondary;
    outline: none;
}
QPushButton[role="segment-btn"]:hover { color: $text_primary; }
QPushButton[role="segment-btn"]:checked {
    background-color: $primary_soft;
    color: $primary;
    font-weight: 600;
}

/* ===================== 树 ===================== */
QTreeWidget, QTreeView {
    background-color: $bg_window;
    border: none;
    show-decoration-selected: 1;
    selection-background-color: $table_selected_bg;
    selection-color: $text_primary;
    outline: none;
}
QTreeView::item { padding: 5px 8px; border: none; color: $text_primary; }
QTreeView::item:hover { background-color: $item_hover; }
QTreeView::item:selected { background-color: $table_selected_bg; color: $text_primary; }
QTreeView::item:selected:active { background-color: $table_selected_bg; }
QTreeView::item:disabled { color: $text_disabled; }

/* ===================== 表格 ===================== */
QTableWidget, QTableView {
    background-color: $bg_card;
    alternate-background-color: $table_alt_row;
    border: none;
    gridline-color: $table_grid;
    selection-background-color: $table_selected_bg;
    selection-color: $text_primary;
    outline: none;
}
/* ::indicator 有 QSS 规则而 item 无背景规则时，QStyleSheetStyle 画完 QSS 指示器
   后再用 baseStyle 画单元格并裁掉指示器区（qstylesheetstyle.cpp CE_ItemViewItem）；
   半透明窗体（自绘圆角）上 Win10 主题绘制回退经典几何，逃出裁剪区，原生勾选框
   与 QSS 勾选框叠画。给 item 补透明背景让其走纯 QSS 绘制路径 */
QTableWidget::item, QTableView::item { padding: 5px 8px; background-color: transparent; }
QTableWidget::item:selected, QTableView::item:selected {
    background-color: $table_selected_bg;
    color: $text_primary;
}
QHeaderView { background-color: transparent; border: none; }
QHeaderView::section {
    background-color: $bg_window;
    color: $text_secondary;
    font-weight: 500;
    border: none;
    border-right: 1px solid $table_grid;
    border-bottom: 1px solid $table_grid;
    padding: 8px 10px;
}
QHeaderView::section:last { border-right: none; }
/* 行头（竖向 QHeaderView）的「最后一节」也需要右分割线：上面的 :last
   是为横向表头最右列去重边用的，但同时命中了竖向表头的最后一行，导致
   最后一行与首列之间缺一条竖线（构件编辑器右侧两表尤为明显） */
QHeaderView[headerKind="vertical"]::section:last { border-right: 1px solid $table_grid; }
QHeaderView::section:hover { background-color: $bg_hover; }
/* 跨列表头（范围列的两节合并成一格，见 widgets/merged_header.py）：盖住
   两节之间的竖线与各自的原文字，外观与 QHeaderView::section 一致；底边 /
   右边留出 1px 由分节自己画分割线，所以这里不写 border */
QHeaderView QLabel[role="merged-header"] {
    background-color: $bg_window;
    color: $text_secondary;
    font-weight: 500;
    border: none;
    padding: 8px 10px;
}
QTableCornerButton::section { background-color: $bg_window; border: none; }
/* 明细面板页签里的表格（cardHeader=true）：行头 / 列头 / 左上角块底色与
   页签页面同色（各页 role="panel" 底为 bg_card），避免白底页面配灰底表头 */
QTableWidget[cardHeader="true"] QHeaderView::section { background-color: $bg_card; }
QTableWidget[cardHeader="true"] QTableCornerButton::section { background-color: $bg_card; border: none; }
/* 表格单元格内嵌的下拉框 / 文本框：纵向内边距压小，行高才能收回到 32px 且文字完整 */
QTableWidget QComboBox, QTableView QComboBox {
    padding-top: 2px;
    padding-bottom: 2px;
}
/* 单元格内嵌的文本框（如详情面板「工作面宽」页的中心距离输入）：默认 6px 纵向
   内边距 + 1px 边框在 32px 行里会把文字上下裁掉；横向对齐单元格文字的 8px 内边距 */
QTableWidget QLineEdit, QTableView QLineEdit {
    padding: 2px 8px;
}
/* 项目结构树的行内重命名编辑器：树行比表格行矮（约 28px），
   纵向内边距压到 1px，文字才不会被编辑器上下边框裁掉 */
QTreeWidget QLineEdit, QTreeView QLineEdit {
    padding: 1px 8px;
}

/* ===================== 列表 ===================== */
QListView {
    background-color: $bg_card;
    border: 1px solid $border;
    border-radius: 6px;
    padding: 4px;
    outline: none;
}
/* 条目不留纵向内边距：Qt 的条目委托本身已经给了 12px 行间余量，再加 5px
   上下内边距，一行会从 31px 涨到 41px（Quotor 的列表行是 31px）——AI 模型
   设置里的 provider 列表因此比 Quotor 高出一大截 */
QListView::item { padding: 0px 6px; border-radius: 4px; }
QListView::item:hover { background-color: $item_hover; }
QListView::item:selected { background-color: $table_selected_bg; color: $text_primary; }

/* ===================== 滚动条 ===================== */
/* 8px 轨道 + 4px 圆角滑块（Quotor 同款）：10px 轨道在 13px 正文旁边显得粗，
   滚动条一多整页看起来就"胖" */
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; border: none; }
QScrollBar::handle:vertical {
    background-color: $scrollbar_handle;
    border-radius: 4px;
    min-height: 30px;
    margin: 2px;
}
QScrollBar::handle:vertical:hover { background-color: $scrollbar_handle_hover; }
QScrollBar:horizontal { background: transparent; height: 8px; margin: 0; border: none; }
QScrollBar::handle:horizontal {
    background-color: $scrollbar_handle;
    border-radius: 4px;
    min-width: 30px;
    margin: 2px;
}
QScrollBar::handle:horizontal:hover { background-color: $scrollbar_handle_hover; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; background: none; border: none; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }

/* ===================== 提示 / 分隔线 ===================== */
QToolTip {
    background-color: $bg_card;
    color: $text_primary;
    border: 1px solid $border_strong;
    border-radius: 6px;
    padding: 5px 8px;
}
QFrame[role="hline"] { background-color: $border; max-height: 1px; border: none; }
QFrame[role="vline"] { background-color: $border; max-width: 1px; border: none; }

/* ===================== 无边框对话框 / 统一消息框 ===================== */
/* QDialog QWidget 透明会让对话框里的表格丢背景，这里恢复输入类控件的原色 */
QDialog QTableWidget, QDialog QTableView, QDialog QTreeWidget, QDialog QListView {
    background-color: $bg_card;
}
QDialog QHeaderView::section { background-color: $bg_card; color: $text_secondary; }
/* 跨列表头格（范围列合并，见 widgets/merged_header.py）跟随对话框里表头底色 */
QDialog QHeaderView QLabel[role="merged-header"] { background-color: $bg_card; }
QTableWidget[cardHeader="true"] QHeaderView QLabel[role="merged-header"] {
    background-color: $bg_card;
}
QDialog #FramelessTitleBar, QDialog #FramelessDialogBody { background-color: $bg_dialog; }
/* Qt 的 QSS 背景只有在规则带 border 时才按圆角裁剪（走 border 盒子路径），
   没有 border 的规则背景一律方角填充——这里和下面的圆角规则都要带 border。
   border 用 body 自己的底色（不是 transparent）：无边框对话框的窗体背景
   是透明的，透明 border 会让那 1px 露出窗体后方，表现为标题栏下方一条缝。 */
QDialog #FramelessDialogBody {
    border: 1px solid $bg_dialog;
    border-bottom-left-radius: 8px;
    border-bottom-right-radius: 8px;
}
/* 向导内嵌页齐边充满 body，底部两角随窗体轮廓一起倒圆 */
QWizard {
    border: 1px solid $bg_dialog;
    border-bottom-left-radius: 8px;
    border-bottom-right-radius: 8px;
}
QLabel[role="dialog-title"] { font-size: 13px; font-weight: 600; color: $text_primary; }

/* ===================== AI 面板 ===================== */
/* AI 面板输入框: 圆角矩形布满宽度, 作为发送按钮的 overlay 容器 */
QPlainTextEdit#aiInputEdit {
    border-radius: 10px;
    padding: 8px 12px;
    background-color: $bg_input;
    border: 1px solid $border;
}
QPlainTextEdit#aiInputEdit:hover { border-color: $border_strong; }
QPlainTextEdit#aiInputEdit:focus { border-color: $border_focus; }

/* AI 面板发送按钮: 小正方形 overlay, 处于输入框右下角 */
QPushButton#aiSendBtn {
    border: none;
    border-radius: 8px;
    padding: 0;
    margin: 0;
    background-color: $primary;
    color: $text_inverse;
    outline: none;
}
QPushButton#aiSendBtn:hover { background-color: $primary_hover; }
QPushButton#aiSendBtn:pressed { background-color: $primary_pressed; }
QPushButton#aiSendBtn:disabled { background-color: $bg_pressed; color: $text_disabled; }

/* AI 面板模型来源选择器: 发送按钮左侧, provider 显示名 + 下拉箭头
   右侧 24px 内边距留给自绘箭头（与 QComboBox::down-arrow 同款 SVG） */
QPushButton#aiSourceBtn {
    border: none;
    border-radius: 8px;
    padding: 0 24px 0 8px;
    background: transparent;
    color: $text_secondary;
    font-size: 12px;
    text-align: left;
    outline: none;
}
QPushButton#aiSourceBtn:hover { background-color: $bg_hover; color: $text_primary; }
QPushButton#aiSourceBtn:pressed { background-color: $bg_pressed; }
QPushButton#aiSourceBtn:disabled { background: transparent; color: $text_disabled; }

/* ===================== 表格/列表里的勾选指示器 ===================== */
QTableView::indicator, QTableWidget::indicator, QTreeView::indicator, QListView::indicator {
    width: 14px;
    height: 14px;
    background-color: $bg_input;
    border: 1px solid $border_strong;
    border-radius: 3px;
}
QTableView::indicator:checked, QTableWidget::indicator:checked,
QTreeView::indicator:checked, QListView::indicator:checked {
    background-color: $primary;
    border-color: $primary;
    image: url($check_mark);
}
QTableView::indicator:disabled, QTableWidget::indicator:disabled { background-color: $bg_hover; border-color: $border; }
QDialog QMenu { background-color: $bg_card; }
QDialog QComboBox QAbstractItemView { background-color: $bg_card; }
"""
)


_COMBO_ARROW_BODY = '<path d="m6 9 6 6 6-6" />'


def combo_arrow_path(color: str) -> str:
    """组合框下拉箭头 SVG 文件路径（QSS 用）。"""
    return _write_svg("combo-arrow", color, _COMBO_ARROW_BODY)


def combo_arrow_renderer(color: str) -> QSvgRenderer:
    """组合框下拉箭头同款矢量渲染器（自绘按钮用）。

    直接渲染到 QPainter（而不是先转 pixmap），高分屏下箭头不会发虚、
    也不会因 devicePixelRatio 被裁切。
    """
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" '
        'viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="2.4" '
        'stroke-linecap="round" stroke-linejoin="round">{body}</svg>'
    ).format(color=color, body=_COMBO_ARROW_BODY)
    return QSvgRenderer(svg.encode("utf-8"))


def build_stylesheet(colors: ThemeColors) -> str:
    """由调色板生成整份 QSS。

    标准按钮不写 QSS：由 ButtonStyle（views/widgets/button_style.py）自绘，
    否则 QStyleSheetStyle 会接管绘制、ButtonStyle 失效。
    """
    combo_arrow = combo_arrow_path(colors.text_secondary)
    combo_arrow_disabled = combo_arrow_path(colors.text_disabled)
    check_mark = _write_svg(
        "check-mark", colors.text_inverse, '<path d="m5 12 5 5 9-10" />'
    )
    values = {field: getattr(colors, field) for field in colors.__dataclass_fields__}
    return _QSS.substitute(
        **values,
        combo_arrow=combo_arrow,
        combo_arrow_disabled=combo_arrow_disabled,
        check_mark=check_mark,
    )


def _sync_color_scheme(colors: ThemeColors, hints=None) -> None:
    """把 Qt 的 color scheme 覆盖为应用主题（原生控件按它取色）。

    Windows 11 的 windows11 样式绘制滚动条、菜单等原生控件时读
    QStyleHints.colorScheme() 而不是应用 QPalette：只同步调色板时，应用
    深色 + 系统浅色会得到浅色控件配浅色文字（控件“消失”）。显式
    setColorScheme 后原生控件跟随应用主题，不再随系统主题漂移。标准按钮
    已改由 ButtonStyle 自绘，不再依赖这条同步，但其它原生控件仍需要。

    ``setColorScheme`` 是 Qt 6.8 才有的接口；旧版本（或离屏平台）没有该方法
    时静默跳过，不能因为换肤把启动流程打断。``hints`` 仅供测试注入。
    """
    if hints is None:
        hints = QGuiApplication.styleHints()
    set_scheme = getattr(hints, "setColorScheme", None)
    if set_scheme is None:
        return
    scheme = Qt.ColorScheme.Dark if colors.name == "dark" else Qt.ColorScheme.Light
    set_scheme(scheme)


def build_palette(colors: ThemeColors) -> QPalette:
    """由 ThemeColors 生成 QPalette，与 QSS 同步应用。

    标准按钮已由 ButtonStyle 自绘，这里仍把窗口/文字/按钮/高亮色同步进
    QPalette：输入框、表格、菜单等原生控件只读调色板不读样式表，两套主题
    下才能与 QSS 面板观感一致。Windows 原生控件还要配合 _sync_color_scheme
    才会跟随应用主题（见其 docstring）。
    """
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(colors.bg_window))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(colors.text_primary))
    palette.setColor(QPalette.ColorRole.Base, QColor(colors.bg_card))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(colors.table_alt_row))
    palette.setColor(QPalette.ColorRole.Text, QColor(colors.text_primary))
    palette.setColor(QPalette.ColorRole.Button, QColor(colors.bg_card))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(colors.text_primary))
    palette.setColor(QPalette.ColorRole.ToolTipBase, QColor(colors.bg_card))
    palette.setColor(QPalette.ColorRole.ToolTipText, QColor(colors.text_primary))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(colors.table_selected_bg))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(colors.text_primary))
    palette.setColor(QPalette.ColorRole.BrightText, QColor(colors.text_inverse))
    palette.setColor(QPalette.ColorRole.Link, QColor(colors.primary))
    palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(colors.text_disabled))
    for role in (
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.Text,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(colors.text_disabled))
    return palette


class ThemeManager(QObject):
    """全局主题单例：apply / toggle 后所有窗口立即换肤。"""

    _instance: "ThemeManager | None" = None

    theme_changed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._colors: ThemeColors = LIGHT
        self._applied = False

    @classmethod
    def instance(cls) -> "ThemeManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def current(self) -> ThemeColors:
        return self._colors

    def is_dark(self) -> bool:
        return self._colors.name == "dark"

    def apply(self, app, theme_name: str) -> None:
        colors = DARK if theme_name == "dark" else LIGHT
        if colors is self._colors and self._applied:
            return
        self._colors = colors
        # 必须在 setPalette 之前：color scheme 变化时 Qt 会重算默认调色板，
        # 随后应用的 build_palette 才是最终生效的那一份
        _sync_color_scheme(colors)
        app.setPalette(build_palette(colors))
        app.setStyleSheet(build_stylesheet(colors))
        self._applied = True
        self.theme_changed.emit(colors.name)

    def toggle(self, app) -> str:
        name = "dark" if self._colors.name == "light" else "light"
        self.apply(app, name)
        return name


def apply_initial_theme(app) -> None:
    """启动时按 config.toml 里的 ui.theme 上色。"""
    from app.core.config import get_config

    ThemeManager.instance().apply(app, get_config().ui_theme)
