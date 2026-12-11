"""中部工作区：单位工程面板。

上部：构件录入表（复刻旧版 dGVmain）。
下部横向三栏（旧版 FormUnit 的 spltCtnerR 布局）：
  左  选中构件的明细（管材 / 构件参数 / 工程量 / 多原则）；
  中  工程量表（定额工程量 / 清单工程量）——“计算表达式”列在“工程量”列之前；
  右  断面示意图（旧版 mcPictureBox，随选中构件联动重绘）。

埋深、数量两列允许写算式（如 2.5+0.3）：平时单元格显示求值结果，双击
编辑算式原文，单元格 tooltip 显示求值结果；算式不合法时用警示色标出并给出
原因，不静默按 0 处理。
"""

from __future__ import annotations

import re

from PySide6.QtCore import QEvent, QItemSelectionModel, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QStyle,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.config import get_config
from app.core.evaluator import EvalError, evaluate, format_number
from app.core.event_bus import bus, connect_weak
from app.core.atlas_candidates import MATCH_LEVEL_LABELS, columns_for, is_cross_group
from app.core.param_naming import (
    PARAM_A_NAME,
    PARAM_C1_NAME,
    PARAM_C2_NAME,
    PARAM_T_NAME,
)
from app.core.pipe_category import is_concrete as _pipe_is_concrete
from app.views.widgets.mac_window import is_mac
from app.core.models.models import (
    BACKFILL_MODES,
    CATEGORY_BOX_CULVERT,
    CATEGORY_BURIED,
    CATEGORY_ENCASED,
    CATEGORY_GALLERY,
    CATEGORY_JACKING,
    CATEGORY_PULLING,
    CATEGORY_STRUCTURE,
    LR_PE_TEXT,
    SPLIT_MODES,
    category_name,
)
from app.core.pipe_category import PIPE_CATEGORIES
from app.core.quantity_keys import split_display
from app.resources.qss.theme import ThemeManager
from app.services import project_io
from app.services.summary import listing_item_name
from app.viewmodels.project_vm import TreeNode
from app.viewmodels.unit_vm import (
    ElementRow,
    GroupRow,
    ParamRow,
    PipeRow,
    QuantityRow,
    SINGLE_PIPE_CATEGORIES,
    UnitViewModel,
    group_side_plan,
    update_group,
)
from app.views.widgets.cell_fill_table import CellFillTable
from app.views.widgets.frameless_dialog import FramelessMessageBox
from app.views.widgets.panel_splitter import SPLITTER_HANDLE_WIDTH, LineSplitter
from app.views.widgets.row_button_column import RowButtonColumn
from app.views.widgets.table_edit_delegate import ENTER_NEXT_COLUMNS_ATTR, TableEditDelegate
from app.views.widgets.table_width import fixed_width_behavior, header_fit_width

_ELEMENT_ROLE = Qt.ItemDataRole.UserRole + 1

#: 树形列元数据（Quotor ResourceSeqDelegate 同款）：构件表挂在名称列、
#: 费用汇总表挂在序号列；父行 / 子行挂
#: {"indent": int, "has_children": bool, "expanded": bool}，普通行不挂
_TREE_ROLE = Qt.ItemDataRole.UserRole + 2
#: 行的类别（name item 上，规格 / 单位列编辑时分流：附属构筑物可改，其他只读）
_ELEMENT_CATEGORY_ROLE = Qt.ItemDataRole.UserRole + 6
#: 合槽父节点行的标记（name item 的 UserRole 数据 = ("group", 组 id)）
_GROUP_ROLE_TAG = "group"
_COL_NAME, _COL_CATEGORY, _COL_SPEC, _COL_DEPTH, _COL_UNIT, _COL_AMOUNT, _COL_PE, _COL_PF, _COL_PP, _COL_PW, _COL_SOURCE = range(11)
_ELEMENT_HEADERS = ["名称", "类型", "规格", "埋深", "单位", "数量", "沟槽围护原则", "地基处理原则", "挖填降水原则", "工作面宽原则", "来源"]
#: 复刻旧版 dGVmain 列结构（类型 / 来源列只读；规格 / 单位列仅附属构筑物可改）
#: 围护/地基原则两列等宽（下拉框完整显示 6 个字）；
#: 规格列两倍宽；埋深=数量列宽；类型/单位列容得下表头两字；埋深/单位/数量居中；
#: 来源列 200px（旧版 mainColSource 同宽——外部表格整列粘贴进来时文字放得下）；
#: 埋深 / 数量列在原先 70px 基础上加宽，容得下更长的求值结果
_ELEMENT_WIDTHS = [130, 48, 280, 90, 48, 90, 130, 130, 130, 130, 200]

#: 详情面板「围护原则」tab（左右分设构件显示）：四行的行头
_LR_ROWS = ("左侧围护", "右侧围护", "左侧支撑", "右侧支撑")

#: 详情面板「工作面宽」tab（合槽子构件显示）：四行的行头。前两行只读展示
#: 面宽原则匹配到的工作面宽，后两行是「与相邻构件中心距离」输入（mm）
_DISTANCE_ROWS = (
    "左侧工作面宽(mm)",
    "右侧工作面宽(mm)",
    "与左侧构件中心距离(mm)",
    "与右侧构件中心距离(mm)",
)

#: 类型列简称（仅显示层，数据库 / 工程量 / 导出等仍用完整类别名）：
#: 直埋管道→直；包封埋管/箱涵/管廊（构件库“混凝土结构”组）→箱；
#: 顶管/牵引管（构件库“非开挖管道”组）→顶；构筑物（附属构筑物）→附
_CATEGORY_ABBRS = {
    CATEGORY_BURIED: "直",
    CATEGORY_ENCASED: "箱",
    CATEGORY_BOX_CULVERT: "箱",
    CATEGORY_GALLERY: "箱",
    CATEGORY_JACKING: "顶",
    CATEGORY_PULLING: "顶",
    CATEGORY_STRUCTURE: "附",
}

_QUANTITY_HEADERS = ["编号", "类别", "项目", "单位", "工程量", "计算表达式"]
_QCOL_EXPRESSION = 5
_QCOL_AMOUNT = 4
#: 工程量表“计算表达式”格的懒加载数据：quantity 对象 / 已生成的主式 /
#: 详情弹窗正文 / 是否已生成（首屏只显示 expression_outline，双击才生成详情）
_EXPR_QUANTITY_ROLE = Qt.ItemDataRole.UserRole + 10
_EXPR_MAIN_ROLE = Qt.ItemDataRole.UserRole + 11
_EXPR_READY_ROLE = Qt.ItemDataRole.UserRole + 12
_EXPR_DETAIL_ROLE = Qt.ItemDataRole.UserRole + 13
#: 主表格埋深 / 数量列「平时显示求值结果、双击编辑算式」的显示覆盖文本
#: （空串 = 不覆盖）。条目的 DisplayRole 必须保持算式原文——行内编辑器读的
#: 就是它，双击才能改回算式；绘制时由 _FocusCellDelegate.initStyleOption
#: 换成这里的结果文本。视图菜单「显示算式」勾选后改画算式原文：
#: _apply_expression_hint 不再写结果覆盖（_EXPRESSION_DISPLAY_ROLE 恒空）。
_EXPRESSION_DISPLAY_ROLE = Qt.ItemDataRole.UserRole + 14
#: 纯数字原文（含正负号 / 科学计数法）：不换成求值结果，保留用户录入的精度
_PLAIN_NUMBER = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$")
#: 定额/清单表格列宽默认值（取自运行实例实测；末列不拉伸，保持实测宽度）
_QUANTITY_WIDTHS = [77, 66, 193, 48, 135, 434]

_PIPE_ROLE = Qt.ItemDataRole.UserRole + 1
#: 管材表 5 列：管材（材质文字）/ 公称直径（(mm) 换行放第二行）/ 含量 / 类别 /
#: 行尾「-」删行按钮。
#: 壁厚不再在管材行列示：外径 / 内径 / 壁厚统一在「构件参数」页编辑（oD/iD/t）。
#: "类别"是计算唯一依据（面宽表行、图集分流、断面图砼判断都读它），默认由
#: 构件库快照写入；"管材"是材质描述文字（规格与设备材料表用），不参与计算。
#: 删行按钮列只在包封 / 箱涵 / 管廊显示（直埋 / 非开挖恒一条管材、构筑物
#: 不带管材，增删入口整列隐藏，见 _pipe_panel_editable）。
_PIPE_HEADERS = ["管材", "公称直径\n(mm)", "含量", "类别", ""]
_PIPE_COL_MAT = 0
_PIPE_COL_DN = 1
_PIPE_COL_CONTENT = 2
_PIPE_COL_CAT = 3
_PIPE_COL_DEL = 4
_PARAM_ROLE = Qt.ItemDataRole.UserRole + 1
#: 合成直径行（管道外径 / 内径）的值格携带 (pipe_id, "od" / "inner_d")
_PIPE_DIAMETER_ROLE = Qt.ItemDataRole.UserRole + 5
#: 候选参数格携带 (候选行 id, 字段名 a/c1/c2)
_CANDIDATE_ROLE = Qt.ItemDataRole.UserRole + 2
#: 该组合还没有候选行（图集没这组数据）时空格携带 (构件 id, 列键, 字段名)；
#: 手填即建行，见 unit_vm.set_atlas_candidate_value
_CANDIDATE_NEW_ROLE = Qt.ItemDataRole.UserRole + 4
#: 当前匹配到的候选格的底色标记（"same" / "cross"）。只存语义、不存颜色：
#: 颜色在绘制代理里按当前主题现算，切换深浅主题时自动跟着变。必须走代理自绘：
#: 全局 QSS 里 ``QTableWidget::item { background-color: transparent }`` 会让
#: QStyleSheetStyle 接管单元格背景绘制、忽略 Qt.BackgroundRole 的刷子
#: （``setBackground`` 静默无效，实测像素与相邻格完全一致）。
_MATCH_BG_ROLE = Qt.ItemDataRole.UserRole + 3
#: 同组命中（砼/非砼各自组内）
_MATCH_BG_SAME = "same"
#: 跨组借值（另一组的同角度值）
_MATCH_BG_CROSS = "cross"
#: 图籍参数列的统一灰底（未命中标记时，所有候选格默认铺灰）
_MATCH_BG_GRAY = "gray"
#: 参数名 / 单位 / 参数值三列；直埋构件在"参数值"右侧追加候选参数列
#: （砼基础/非砼基础 × 90/120/150/180，混凝土管 8 列、其他管材 4 列）。
#: 锁定行（该类别显示的图集参数行）参数名 / 单位只读，单位列居中
_PARAM_HEADERS = ["参数名", "单位", "参数值"]
#: 直埋 + 有候选时参数值列锁定（自动从候选里选），候选列可编辑
_CANDIDATE_FIELD_BY_PARAM = {
    PARAM_T_NAME: "t",
    PARAM_A_NAME: "a",
    PARAM_C1_NAME: "c1",
    PARAM_C2_NAME: "c2",
}
#: 参数表列宽：参数名列窄、单位列宽（单位内容居中显示）；
#: 参数值列与候选参数列按列头文字定宽（见 header_fit_width）
_PARAM_NAME_WIDTH = 90
#: 单位列：刚好容下表头「单位」两个字与 mm 值
_PARAM_UNIT_WIDTH = 52
_QTY_ROLE = Qt.ItemDataRole.UserRole + 1
#: 附属构筑物的工程量行（类别|项目|单位 三段合一 + 含量算式）；末列空表头 = 按钮
#: 列（「+」表头格 + 行尾「-」，见 RowButtonColumn）。列头叫“含量”：
#: 工程量 = 构件数量 × 该行含量（旧版叫“值”，语义含混）
_QTY_HEADERS = ["类别", "项目", "单位", "含量", ""]

#: 共享单元格焦点的归属标记（挂在 QTableWidget 实例属性上，Quotor _GLOBAL_LATEST 同款）
_FOCUS_OWNER_ATTR = "_unit_panel_focus_owner"
#: 格式刷防抖（毫秒）：选中变化后停顿此时长才整体生效一次并退出——
#: 覆盖拖选 / Ctrl·Shift 多选的选中间隔，单击目标也只多等这一瞬
_FORMAT_PAINTER_DEBOUNCE_MS = 300
#: 明细面板四张表标记（多选边框 / 选区互斥只作用于它们，主表格行选不受影响）
_DETAIL_TABLE_ATTR = "_unit_panel_detail_table"


def _select_row(table: QTableWidget, row: int, column: int) -> None:
    """把主表格的当前单元格与选中行设到 (row, column)，**清除其余选中**。

    必须走显式 ``ClearAndSelect | Rows`` 命令而不是 ``setCurrentCell``：
    撤销 / 重做在 Ctrl+Z / Ctrl+Y 按键处理过程中同步执行，Ctrl 修饰键还
    按着，QAbstractItemView 的 selectionCommand 会把 setCurrentCell 推断成
    "追加选择"——重做的每一步都把新行加进选区，最终整表被持续选中。
    显式命令不受修饰键影响。
    """
    table.selectionModel().setCurrentIndex(
        table.model().index(row, column),
        QItemSelectionModel.SelectionFlag.ClearAndSelect
        | QItemSelectionModel.SelectionFlag.Rows,
    )


class _FocusCellDelegate(TableEditDelegate):
    """当前单元格用加粗边框表示（Quotor FullCellDelegate 同款）。

    主表格与下方面板（管材/构件参数/定额工程量/清单工程量）共享唯一焦点：
    只有"最新点选"的那张表（``_FOCUS_OWNER_ATTR`` 为 True）绘制当前单元格
    边框，其余表的选中行保持普通高亮，不画边框。

    明细面板四张表（``_DETAIL_TABLE_ATTR`` 为 True）额外支持多选边框：
    拖拽 / Ctrl 点选的每个选中单元格画 2px 边框，相邻单元格的边自动
    合并成包围整个选区的外框（逐边判断：跨边邻居被选中则不画该边）。

    编辑态抛光（去边框/清边距/占满单元格）由基类 TableEditDelegate 提供。
    """

    def initStyleOption(self, option, index) -> None:  # noqa: N802 - Qt 命名
        """埋深 / 数量列平时绘制求值结果（双击仍按 DisplayRole 的算式原文编辑）。

        只在条目挂 ``_EXPRESSION_DISPLAY_ROLE`` 时替换；算式原文留在
        DisplayRole 里，行内编辑器读到的仍是算式，双击即可继续改算式。
        """
        super().initStyleOption(option, index)
        display = index.data(_EXPRESSION_DISPLAY_ROLE)
        if display:
            option.text = str(display)

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802 - Qt 命名
        view = self.parent()
        is_table = isinstance(view, QTableWidget)
        is_focus_cell = (
            is_table
            and getattr(view, _FOCUS_OWNER_ATTR, False)
            and view.currentIndex() == index
        )
        is_detail = is_table and getattr(view, _DETAIL_TABLE_ATTR, False)
        # 底色先铺：QSS 的 ::item 背景是 transparent，样式表接管后不会画
        # BackgroundRole，只能在这里自己填（见 _MATCH_BG_ROLE 的说明）
        match_bg = index.data(_MATCH_BG_ROLE)
        if match_bg:
            if match_bg == _MATCH_BG_CROSS:
                bg = _candidate_borrowed_bg()
            elif match_bg == _MATCH_BG_GRAY:
                bg = _candidate_gray_bg()
            else:
                bg = _candidate_selected_bg()
            painter.fillRect(option.rect, bg)
        # 去掉默认的虚线焦点框，统一用边框表示
        option.state &= ~QStyle.StateFlag.State_HasFocus
        super().paint(painter, option, index)
        if is_focus_cell:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setPen(QPen(QColor(ThemeManager.instance().current().table_selected_border), 3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRect(option.rect).adjusted(1, 1, -2, -2))
            painter.restore()
        if is_detail:
            self._draw_selection_outline(painter, option, index, view)

    def _draw_selection_outline(self, painter: QPainter, option, index, view: QTableWidget) -> None:
        """给选中单元格画 2px 边框；相邻选中格的边自动合并成选区外框。"""
        selection_model = view.selectionModel()
        if selection_model is None or not selection_model.isSelected(index):
            return
        row, column = index.row(), index.column()

        def selected(neighbor_row: int, neighbor_column: int) -> bool:
            if not (0 <= neighbor_row < view.rowCount() and 0 <= neighbor_column < view.columnCount()):
                return False
            return selection_model.isSelected(view.model().index(neighbor_row, neighbor_column))

        top = not selected(row - 1, column)
        bottom = not selected(row + 1, column)
        left = not selected(row, column - 1)
        right = not selected(row, column + 1)
        if not (top or bottom or left or right):
            return  # 四边都有选中邻居：整个大选区的内部，无需画线

        rect = QRect(option.rect)
        line_left = rect.left() + 1
        line_top = rect.top() + 1
        line_right = rect.right() - 1
        line_bottom = rect.bottom() - 1
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setPen(QPen(QColor(ThemeManager.instance().current().table_selected_border), 2))
        if top:
            painter.drawLine(line_left, line_top, line_right, line_top)
        if bottom:
            painter.drawLine(line_left, line_bottom, line_right, line_bottom)
        if left:
            painter.drawLine(line_left, line_top, line_left, line_bottom)
        if right:
            painter.drawLine(line_right, line_top, line_right, line_bottom)
        painter.restore()

    # --- 编辑态抛光见基类 TableEditDelegate（去 QLineEdit 边框/边距并占满单元格） ---


class _ElementNameDelegate(_FocusCellDelegate):
    """树形列委托：父行画 +/- 展开方框，成员行画缩进竖线（Quotor
    ResourceSeqDelegate 同款视觉语言）。

    构件表用在名称列（合槽父行），费用汇总表用在序号列（项目结构节点）。
    树形元数据存于该列条目的 _TREE_ROLE（dict），普通行不带该角色、按
    基类原样绘制。点击父行的 +/- 方框区域触发 toggle_callback 切换展开。

    ``alt_rows``：所在表格开了交替行底色时置 True。本委托自绘单元格底色，
    奇数行必须跟着铺 table_alt_row，否则自绘列会成一条纯色竖带。
    """

    INDENT_UNIT = 18      # 每级缩进像素
    ICON_SIZE = 11        # 方框图标边长
    ICON_LINE_WIDTH = 1
    TEXT_MARGIN = 6
    LEFT_PADDING = 8      # 与 QSS ::item 的 8px 左内边距对齐
    LINE_INSET = 3        # +/- 线条距方框边缘的缩进

    def __init__(
        self, parent: QWidget | None = None, toggle_callback=None, *, alt_rows: bool = False
    ) -> None:
        super().__init__(parent)
        self._toggle_callback = toggle_callback
        self._alt_rows = alt_rows

    def _icon_slot_x(self, rect, indent_level: int) -> float:
        return rect.x() + self.LEFT_PADDING + self.INDENT_UNIT * indent_level

    def _text_x(self, rect, indent: int) -> float:
        return self._icon_slot_x(rect, indent) + self.ICON_SIZE + self.TEXT_MARGIN

    def _icon_rect(self, rect, meta) -> QRectF:
        icon_y = rect.center().y() - self.ICON_SIZE / 2.0
        return QRectF(
            self._icon_slot_x(rect, meta["indent"]), icon_y,
            self.ICON_SIZE, self.ICON_SIZE,
        )

    def paint(self, painter: QPainter, option, index) -> None:  # noqa: N802 - Qt 命名
        meta = index.data(_TREE_ROLE)
        if meta is None:
            super().paint(painter, option, index)
            return
        view = self.parent()
        is_focus_cell = (
            isinstance(view, QTableWidget)
            and getattr(view, _FOCUS_OWNER_ATTR, False)
            and view.currentIndex() == index
        )
        indent = int(meta.get("indent", 0))
        has_children = bool(meta.get("has_children"))
        expanded = bool(meta.get("expanded"))

        painter.save()
        # 底色自绘（Quotor ResourceSeqDelegate 同款）：选中行 = QSS ::item:selected
        # 的 table_selected_bg；未选中行统一 = 表背景 bg_card（构件表不画交替行
        # 条纹），所在表格开了交替行底色时奇数行跟铺 table_alt_row
        theme = ThemeManager.instance().current()
        if option.state & QStyle.StateFlag.State_Selected:
            painter.fillRect(option.rect, QColor(theme.table_selected_bg))
        elif self._alt_rows and index.row() % 2 == 1:
            painter.fillRect(option.rect, QColor(theme.table_alt_row))
        else:
            # 构件表不使用交替行底色：未选中行统一取两种条纹色中更浅的 bg_card
            painter.fillRect(option.rect, QColor(theme.bg_card))

        rect = option.rect
        # 缩进竖线（成员行）：在该级图标槽位之后
        if indent >= 1:
            line_x = self._icon_slot_x(rect, indent) - self.TEXT_MARGIN / 2.0
            painter.setPen(QPen(QColor(theme.text_disabled), self.ICON_LINE_WIDTH))
            painter.drawLine(
                QPointF(line_x, rect.y() + 0.5),
                QPointF(line_x, rect.bottom() - 0.5),
            )

        # +/- 方框（仅父行）：展开 = 「−」，收起 = 「+」
        if has_children:
            icon_y = rect.center().y() - self.ICON_SIZE / 2.0
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            pen = QPen(QColor(theme.text_primary), self.ICON_LINE_WIDTH)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            box = QRectF(
                self._icon_slot_x(rect, indent), icon_y,
                self.ICON_SIZE, self.ICON_SIZE,
            )
            painter.drawRect(box)
            center_y = icon_y + self.ICON_SIZE / 2.0
            painter.drawLine(
                QPointF(box.left() + self.LINE_INSET, center_y),
                QPointF(box.right() - self.LINE_INSET, center_y),
            )
            if not expanded:
                center_x = box.center().x()
                painter.drawLine(
                    QPointF(center_x, box.top() + self.LINE_INSET),
                    QPointF(center_x, box.bottom() - self.LINE_INSET),
                )
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

        # 名称文本（从图标槽位之后统一 x 起始，同级对齐）
        text_x = self._text_x(rect, indent)
        # 文字色取条目自身的 ForegroundRole（序号列是次要文字色），未设则用正文色
        foreground = index.data(Qt.ItemDataRole.ForegroundRole)
        text_color = (
            foreground.color() if isinstance(foreground, QBrush) else QColor(theme.text_primary)
        )
        painter.setPen(QPen(text_color))
        text_rect = QRect(
            int(text_x), rect.y(), rect.right() - int(text_x) - self.LEFT_PADDING,
            rect.height(),
        )
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, index.data(Qt.ItemDataRole.DisplayRole) or "")
        painter.restore()

        # 当前单元格加粗边框（与 _FocusCellDelegate 同款）
        if is_focus_cell:
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setPen(QPen(QColor(ThemeManager.instance().current().table_selected_border), 3))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(QRect(option.rect).adjusted(1, 1, -2, -2))
            painter.restore()

    def editorEvent(self, event, model, option, index) -> bool:  # noqa: N802 - Qt 命名
        """点击 +/- 方框区域 → 切换合槽组展开/收起（Quotor 同款交互）。"""
        if (
            event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
        ):
            meta = index.data(_TREE_ROLE)
            if meta and meta.get("has_children"):
                if self._icon_rect(option.rect, meta).contains(event.position()):
                    if self._toggle_callback is not None:
                        self._toggle_callback(index.row())
                    return True
        return super().editorEvent(event, model, option, index)


class UnitPanel(QWidget):
    """单位工程工作台。"""

    #: 格式刷状态变化（开启 / 取消）——主窗体据此同步工具栏按钮的勾选态
    format_painter_changed = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("role", "panel")
        # 视图模型挂在面板下：随面板销毁，EventBus 连接（unit_changed）自动
        # 断开——否则窗口关闭后残留的模型还会响应广播（见 SummaryPanel 同款）
        self._vm = UnitViewModel(self)
        self._unit_id: int | None = None
        self._loading = False
        # 构件库插入后待选中的新条目 id：表格刷新经 unit_changed → QTimer 延后，
        # 插入返回时还是旧行，由 _on_unit_loaded 在重载落地后按它选中新行
        self._pending_select_id: int | None = None
        # 明细面板跟随主表格选中行：多选时左右中三块都显示占位/合计
        self._multi_detail = False
        self._current_detail_id: int | None = None
        # 撤销 / 重做重建工作库后置位：表格行上的构件 id 已失效，
        # 下一次 _on_unit_loaded 不再按 id 恢复选中（见 mark_ids_stale）
        self._ids_stale = False
        #: 参数表当前显示的候选列（直埋构件有候选时非空，见 _on_detail_loaded）
        self._candidate_columns: list = []
        #: 最近一次装填的表格行（含父节点行；_current_element_row 用）
        self._rows_cache: list = []
        #: 收起的合槽组 id（跨表格重载保留；仅视图状态，不入库）
        self._collapsed_group_ids: set[int] = set()
        #: 合槽父行选中时的成员 id（工程量合计 / 断面图用；空 = 非父行态）
        self._group_member_ids: list[int] = []
        #: 合槽父行选中的组 id（表达式详情窗体画整槽断面用；None = 非父行态）
        self._current_group_id: int | None = None
        #: 格式刷：True = 等待把样板构件的四项原则刷到后续选中的构件上
        self._format_painter_active = False
        self._format_painter_source: int | None = None
        #: 格式刷光标覆盖是否已设置（进出成对，避免重复 set / restore）
        self._format_painter_cursor_active = False
        #: 格式刷防抖：选中包含样板以外的构件后停顿片刻才整体生效一次并退出
        #: （拖选 / Ctrl·Shift 多选是逐步发生的，见 _schedule_format_painter）
        self._format_painter_timer = QTimer(self)
        self._format_painter_timer.setSingleShot(True)
        self._format_painter_timer.setInterval(_FORMAT_PAINTER_DEBOUNCE_MS)
        self._format_painter_timer.timeout.connect(self._flush_format_painter)
        self._build_ui()
        self._connect()
        self._show_unit(None)

    # ------------------------------------------------------------------ 界面
    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(6)

        # 自绘 1px 线的手柄：抓取区加宽，鼠标移上去线会高亮
        splitter = LineSplitter(Qt.Orientation.Vertical)
        splitter.setHandleWidth(SPLITTER_HANDLE_WIDTH)
        splitter.addWidget(self._build_element_table())
        splitter.addWidget(self._build_bottom_area())
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        # 主表格区 / 明细面板默认高度（取自运行实例实测）
        splitter.setSizes([536, 311])
        self._work_area = splitter
        layout.addWidget(splitter, 1)

        self._placeholder = QLabel("请先在左侧选择单位工程。")
        self._placeholder.setProperty("role", "placeholder")
        self._placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._placeholder, 1)
        self._placeholder.setVisible(False)

    def _build_element_table(self) -> QTableWidget:
        self._element_table = self._make_table(_ELEMENT_HEADERS)
        # 主表格不画交替行条纹：所有单元格统一用更浅的底色（见 _ElementNameDelegate）
        self._element_table.setAlternatingRowColors(False)
        # 全部列都按 _ELEMENT_WIDTHS 定宽（含末列「来源」）：表格总宽即各列之和，
        # 不随父控件拉伸（固定列宽约定见 table_width 模块）
        for index, width in enumerate(_ELEMENT_WIDTHS):
            self._element_table.setColumnWidth(index, width)
        self._element_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._element_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        # 名称列树形委托：合槽父行 +/- 展开方框（点击切换），成员行缩进竖线
        self._element_table.setItemDelegateForColumn(
            _COL_NAME, _ElementNameDelegate(self._element_table, self._on_group_toggle_requested)
        )
        self._element_table.setSortingEnabled(False)
        self._element_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._element_table.customContextMenuRequested.connect(self._on_element_context_menu)
        self._element_table.installEventFilter(self)
        # 回车编辑约定（旧版 dGVmain 同款）：埋深 / 数量列的编辑器里按回车 =
        # 提交并把当前格移到下一可见行同一列（跳过收起的合槽成员行），批量
        # 录数不用碰鼠标；委托 eventFilter 读取，见 TableEditDelegate
        setattr(self._element_table, ENTER_NEXT_COLUMNS_ATTR, (_COL_DEPTH, _COL_AMOUNT))
        return self._element_table

    def _build_bottom_area(self) -> QWidget:
        """横向三栏：构件明细（管材/构件参数/工程量/多原则）｜工程量表（定额/清单）｜断面示意图。"""
        bottom = LineSplitter(Qt.Orientation.Horizontal)
        bottom.setHandleWidth(SPLITTER_HANDLE_WIDTH)

        # 左：选中构件的明细
        detail = QTabWidget()
        # Windows：documentMode 让页签文字左对齐、外观交给全局 QSS；
        # mac 不能开 documentMode——QMacStyle 会在页签首次显示时重置窗口
        # 样式掩码，把透明标题栏打回系统样式（对齐由 MacStyleTweaks 处理）
        if not is_mac():
            detail.setDocumentMode(True)
        detail.tabBar().setDrawBase(False)
        self._pipe_table = self._make_table(_PIPE_HEADERS, card_header=True)
        self._param_table = self._make_table(_PARAM_HEADERS, card_header=True)
        # 手设列宽：管径/壁厚列收窄到刚好完整显示列头四个字（管径、壁厚、含量
        # 三列的内容居中显示，见 _on_detail_loaded）；末列是按钮列（「+」表头格
        # + 每行行尾「-」，见 RowButtonColumn），类别列固定宽
        self._pipe_table.setColumnWidth(_PIPE_COL_MAT, 120)
        self._pipe_table.setColumnWidth(
            _PIPE_COL_DN,
            # 列头两行显示（公称直径 / (mm)）：列宽按最宽一行定，
            # 表头加高一行容下第二行文字
            max(
                max(
                    header_fit_width(self._pipe_table, line)
                    for line in _PIPE_HEADERS[_PIPE_COL_DN].splitlines()
                ),
                52,
            ),
        )
        _pipe_header = self._pipe_table.horizontalHeader()
        _pipe_header.setFixedHeight(
            self._pipe_table.fontMetrics().height() * 2 + 17
        )  # 上下 QSS padding 8px + 底边线 1px + 两行文字
        self._pipe_table.setColumnWidth(_PIPE_COL_CONTENT, 66)
        # 类别列宽：容下最长的类别文字（「混凝土管-刚性接口」）+ QSS 左右内边距
        # （10px×2）+ 下拉区（14px）+ 边框（1px×2）
        self._pipe_table.setColumnWidth(
            _PIPE_COL_CAT,
            max(
                self._pipe_table.fontMetrics().horizontalAdvance(text)
                for text in PIPE_CATEGORIES
            )
            + 38,
        )
        self._pipe_table.setColumnHidden(_PIPE_COL_DEL, True)
        self._pipe_table.setItemDelegate(_FocusCellDelegate(self._pipe_table))
        # 构件参数表：不画交替行条纹（与主表单同底色）；单位列收窄到刚好
        # 容下「单位」两个字与 mm 值
        self._param_table.setAlternatingRowColors(False)
        self._param_table.setColumnWidth(0, _PARAM_NAME_WIDTH)
        self._param_table.setColumnWidth(1, _PARAM_UNIT_WIDTH)
        self._param_table.setColumnWidth(2, header_fit_width(self._param_table, _PARAM_HEADERS[2]))
        self._qty_table = self._make_table(_QTY_HEADERS, card_header=True)
        # 类别列刚好容纳内容「构筑物」三个字（实测 62px：55px 会被截成省略号）
        self._qty_table.setColumnWidth(0, 62)
        self._qty_table.setColumnWidth(1, 140)
        self._qty_table.setColumnWidth(2, 56)
        self._qty_table.setColumnWidth(3, 120)
        # 管材/工程量两张表的「+ / -」按钮列：+ 在按钮列表头格，每行行尾「-」
        # 删该行；类别不允许时整列不显示（_update_pipe_buttons / _on_detail_loaded
        # 控制显隐）。参数表不装按钮列——参数行由图集/构件库自动带出，不允许
        # 用户增删（AI 工具走 VM 层 add_param，不经此 UI）
        self._pipe_buttons = RowButtonColumn(
            self._pipe_table,
            add_tooltip="为选中构件新增一行管材",
            delete_tooltip="删除该管材行",
        )
        self._pipe_buttons.add_clicked.connect(self._add_pipe)
        self._pipe_buttons.delete_clicked.connect(self._delete_pipe_row)
        self._pipe_buttons.attach()
        self._qty_buttons = RowButtonColumn(
            self._qty_table,
            add_tooltip="为选中构筑物新增一行工程量",
            delete_tooltip="删除该工程量行",
        )
        self._qty_buttons.add_clicked.connect(self._add_quantity)
        self._qty_buttons.delete_clicked.connect(self._delete_qty_row)
        self._qty_buttons.attach()
        self._qty_buttons.set_visible(False)  # 仅附属构筑物显示，等明细加载定

        pipe_page = QWidget()
        # 页面背景与表格空白区同色（bg_card，浅色主题即白色），表格外区域不再发灰
        pipe_page.setProperty("role", "panel")
        pipe_page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        pipe_layout = QVBoxLayout(pipe_page)
        pipe_layout.setContentsMargins(6, 6, 6, 6)
        pipe_layout.setSpacing(4)
        pipe_layout.addWidget(self._pipe_table, 1)

        param_page = QWidget()
        # 页面底色与管材页一致（bg_card，role="panel" + WA_StyledBackground 同款）
        param_page.setProperty("role", "panel")
        param_page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        param_layout = QVBoxLayout(param_page)
        param_layout.setContentsMargins(6, 6, 6, 6)
        param_layout.setSpacing(4)
        param_layout.addWidget(self._param_table, 1)

        # 附属构筑物的工程量行（类别 / 项目 / 单位 三段合一的编辑界面）；
        # 其它类别不显示表格，空面板居中提示（多原则 Tab 的 placeholder 同款）
        qty_page = QWidget()
        qty_page.setProperty("role", "panel")
        qty_page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        qty_layout = QVBoxLayout(qty_page)
        qty_layout.setContentsMargins(6, 6, 6, 6)
        qty_layout.setSpacing(4)
        qty_layout.addWidget(self._qty_table, 1)
        self._qty_placeholder = QLabel(
            "仅附属构筑物可录入工程量行。\n"
            "选中附属构筑物后在此逐行录入类别｜项目｜单位｜含量算式。"
        )
        self._qty_placeholder.setProperty("role", "placeholder")
        self._qty_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._qty_placeholder.setWordWrap(True)
        self._qty_placeholder.setVisible(False)
        qty_layout.addWidget(self._qty_placeholder, 1)

        # 左右分设构件的「围护原则」页（v3）：四行（行头见 _LR_ROWS），
        # 未选分设的构件整页隐藏（setTabVisible）。合槽子节点的左侧行由父节点
        # 接管，置灰展示。v10 起挖填类型 / 管道基础分别归挖填降水原则与地基原则，
        # 不再因左右围护不一致而分侧取值，故本页不再出现这两项。
        lr_page = QWidget()
        lr_page.setProperty("role", "panel")
        lr_page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        lr_layout = QVBoxLayout(lr_page)
        lr_layout.setContentsMargins(6, 6, 6, 6)
        lr_layout.setSpacing(4)
        # 用 CellFillTable 而不是 QTableWidget：与「工作面宽」页同款——QSS 给
        # QTableWidget::item 的 padding（5px 8px）会把 setCellWidget 放进去的
        # 下拉框按「单元格内容区」缩一圈，CellFillTable 每次布局后把控件铺回
        # 整个单元格，下拉框与主表格原则列一样撑满单元格
        self._lr_table = CellFillTable(0, 1)
        self._lr_table.setVerticalHeaderLabels([])
        self._lr_table.setHorizontalHeaderLabels(["取值"])
        self._lr_table.setProperty("cardHeader", True)
        self._lr_table.verticalHeader().setVisible(True)
        self._lr_table.verticalHeader().setDefaultSectionSize(32)
        # 主题 QSS 的 QHeaderView::section:last 会把行头最后一行的右分割线裁掉
        # （该规则本意是横向表头去重边）：标记 headerKind 让最后一行保留竖线
        self._lr_table.verticalHeader().setProperty("headerKind", "vertical")
        fixed_width_behavior(self._lr_table)
        # 取值列宽 = 「计算支撑（类别“支撑”）」整行文字 + 勾选框指示器宽度：
        # 复选框文字完整显示，不截省略号
        self._lr_table.setColumnWidth(
            0,
            header_fit_width(self._lr_table, "计算支撑（类别“支撑”）")
            + 24,  # 指示器 15px + spacing 6px + 余量
        )
        self._lr_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._lr_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        lr_layout.addWidget(self._lr_table, 1)
        self._lr_placeholder = QLabel(
            "该构件未使用左右分设。\n"
            "在主表格「沟槽围护原则」列选择「左右分设」后在此设置左右原则与支撑。"
        )
        self._lr_placeholder.setProperty("role", "placeholder")
        self._lr_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lr_placeholder.setWordWrap(True)
        self._lr_placeholder.setVisible(False)
        lr_layout.addWidget(self._lr_placeholder, 1)

        # 合槽子构件的「工作面宽」页：四行（行头见 _DISTANCE_ROWS）。前两行只读
        # 展示面宽原则匹配到的工作面宽；后两行可填「与相邻构件中心距离」（mm），
        # 填了的一侧该侧工作面宽失效，按中心距离摆放构件。非合槽子构件整页
        # 显示占位说明（与「围护原则」页同款）。
        distance_page = QWidget()
        distance_page.setProperty("role", "panel")
        distance_page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        distance_layout = QVBoxLayout(distance_page)
        distance_layout.setContentsMargins(6, 6, 6, 6)
        distance_layout.setSpacing(4)
        # 用 CellFillTable 而不是 QTableWidget：QSS 给 QTableWidget::item 的
        # padding（5px 8px）会把 setCellWidget 放进去的控件按「单元格内容区」
        # 缩一圈（32px 行里只剩 21px 高），本页的中心距离文本框因此没撑满
        # 单元格，再叠加 QLineEdit 自身的纵向内边距后文字只剩 7px 高被裁掉。
        # CellFillTable 每次布局后把单元格控件铺回整个单元格。
        self._distance_table = CellFillTable(0, 1)
        self._distance_table.setVerticalHeaderLabels([])
        self._distance_table.setHorizontalHeaderLabels(["取值"])
        self._distance_table.setProperty("cardHeader", True)
        self._distance_table.horizontalHeader().setHighlightSections(False)
        self._distance_table.verticalHeader().setVisible(True)
        self._distance_table.verticalHeader().setDefaultSectionSize(32)
        # 与「围护原则」页同款：行头最后一行保留右分割线
        self._distance_table.verticalHeader().setProperty("headerKind", "vertical")
        fixed_width_behavior(self._distance_table)
        self._distance_table.setColumnWidth(0, 200)
        self._distance_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._distance_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        distance_layout.addWidget(self._distance_table, 1)
        self._distance_placeholder = QLabel(
            "该页仅对合槽子构件有效。\n"
            "选中合槽子构件后，可在此查看工作面宽并填写与相邻构件的中心距离。"
        )
        self._distance_placeholder.setProperty("role", "placeholder")
        self._distance_placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._distance_placeholder.setWordWrap(True)
        self._distance_placeholder.setVisible(False)
        distance_layout.addWidget(self._distance_placeholder, 1)

        # 1.0 迁移构件的「来源信息」页（只读、可复制）：仅当构件带
        # legacy_meta 留档时显示（setTabVisible），普通 2.0 工程不出现空页。
        # 内容是格式化 JSON：show/main 原则名、PE/PF 引用与比例、assigned
        # 信息、旧版本号与旧来源原文（主表格「来源」列只放摘要）。
        meta_page = QWidget()
        meta_page.setProperty("role", "panel")
        meta_page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        meta_layout = QVBoxLayout(meta_page)
        meta_layout.setContentsMargins(6, 6, 6, 6)
        meta_layout.setSpacing(4)
        self._meta_view = QPlainTextEdit()
        self._meta_view.setReadOnly(True)
        self._meta_view.setPlaceholderText("该构件没有 1.0 迁移留档。")
        meta_layout.addWidget(self._meta_view, 1)
        self._meta_copy = QPushButton("复制")
        self._meta_copy.clicked.connect(self._copy_legacy_meta)
        meta_row = QHBoxLayout()
        meta_row.addStretch(1)
        meta_row.addWidget(self._meta_copy)
        meta_layout.addLayout(meta_row)

        detail.addTab(pipe_page, "管材")
        detail.addTab(param_page, "构件参数")
        detail.addTab(qty_page, "工程量")
        detail.addTab(lr_page, "围护原则")
        detail.addTab(distance_page, "工作面宽")
        detail.addTab(meta_page, "来源信息")

        # 三个页签（管材/构件参数/工程量）在窄面板下会被省略并出现滚动箭头：
        # 按页签条完整宽度设最小宽度，保证全部页签可见
        detail.setMinimumWidth(detail.tabBar().sizeHint().width() + 16)
        self._detail_tabs = detail
        bottom.addWidget(detail)

        # 中：工程量表（定额工程量 / 清单工程量）
        bottom.addWidget(self._build_quantity_area())

        # 右：断面示意图（旧版 FormUnit 右侧 spltCtnerR.Panel2 + PNLpicCtrler）
        section_page = QWidget()
        section_layout = QVBoxLayout(section_page)
        section_layout.setContentsMargins(6, 6, 6, 6)
        section_layout.setSpacing(4)
        section_title = QLabel("断 面 示 意 图")
        section_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        section_layout.addWidget(section_title)
        from app.views.panels.section_view import SectionPanel

        self._section_view = SectionPanel()
        section_layout.addWidget(self._section_view, 1)
        bottom.addWidget(section_page)

        bottom.setStretchFactor(0, 2)
        bottom.setStretchFactor(1, 3)
        bottom.setStretchFactor(2, 2)
        # 管材/构件参数｜定额/清单｜断面图 默认宽度：左栏加宽以容下三个明细页签
        bottom.setSizes([500, 880, 286])
        return bottom

    def _build_quantity_area(self) -> QWidget:
        tabs = QTabWidget()
        if not is_mac():
            tabs.setDocumentMode(True)
        tabs.tabBar().setDrawBase(False)
        self._quantity_tables: dict[str, QTableWidget] = {}
        for name in ("定额工程量", "清单工程量"):
            page = QWidget()
            page.setProperty("role", "panel")
            page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            page_layout = QVBoxLayout(page)
            page_layout.setContentsMargins(6, 6, 6, 6)
            page_layout.setSpacing(4)
            table = self._make_table(_QUANTITY_HEADERS, card_header=True)
            table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            table.setWordWrap(False)
            # 首屏直接显示 expression_outline，悬停不刷新、不弹 tooltip；
            # 双击打开详情弹窗（详情按需生成一次，缓存在 item data role 里）
            table.itemDoubleClicked.connect(self._show_expression_detail)
            table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            table.customContextMenuRequested.connect(self._on_quantity_context_menu)
            # 列宽取自运行实例实测（定额/清单共用同一组），固定列宽不随父控件拉伸
            for index, width in enumerate(_QUANTITY_WIDTHS):
                table.setColumnWidth(index, width)
            self._quantity_tables[name] = table
            page_layout.addWidget(table, 1)
            tabs.addTab(page, name)
        self._quantity_tabs = tabs
        return tabs

    @staticmethod
    def _make_table(headers: list[str], *, card_header: bool = False) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        if card_header:
            # 明细面板页签里的表格：行头 / 列头底色与页签页面同色（bg_card），
            # 否则白底页面配一圈灰底表头（QSS 按 [cardHeader="true"] 命中）
            table.setProperty("cardHeader", True)
        table.setAlternatingRowColors(True)
        # 固定列宽（可拖动调整）：表格不随父控件拉伸，父控件宽时右侧留白、
        # 窄时出横向滚动条（全项目约定，见 table_width.fixed_width_behavior）
        fixed_width_behavior(table)
        # 选中单元格时对应列的列头不再加粗重绘（QSS 列头规则没有 :selected
        # 背景，highlightSections 的唯一表现是选中列列头文字变粗，见 CellFillTable）
        table.horizontalHeader().setHighlightSections(False)
        # 行高与 Quotor 计价主表一致（32px）：表格内嵌下拉框的纵向内边距
        # 已在 QSS 里压到 2px，32px 行高足以完整显示文字
        table.verticalHeader().setDefaultSectionSize(32)
        table.setWordWrap(False)
        table.setItemDelegate(_FocusCellDelegate(table))
        setattr(table, _FOCUS_OWNER_ATTR, False)
        return table

    def _focus_tables(self) -> list[QTableWidget]:
        """共享单元格焦点的六张表：主表格 + 管材/构件参数/工程量/定额/清单。"""
        return [
            self._element_table,
            self._pipe_table,
            self._param_table,
            self._qty_table,
            *self._quantity_tables.values(),
        ]

    def _detail_tables(self) -> list[QTableWidget]:
        """明细面板五张表（多选边框 / 选区互斥的作用范围）。"""
        return [
            self._pipe_table,
            self._param_table,
            self._qty_table,
            *self._quantity_tables.values(),
        ]

    def _mark_focus_table(self, table: QTableWidget) -> None:
        """把共享焦点转移到 table：只有它绘制当前单元格边框。"""
        for other in self._focus_tables():
            is_owner = other is table
            if getattr(other, _FOCUS_OWNER_ATTR, False) != is_owner:
                setattr(other, _FOCUS_OWNER_ATTR, is_owner)
                other.viewport().update()

    def _on_detail_selection_changed(self, source: QTableWidget) -> None:
        """四张明细表只能有一个处于多选状态：一张表出现新选区，其余三张自动取消。

        选区变化时强制重绘整个视口：拖拽扩选时 Qt 只重绘状态变化的单元格，
        而已选中单元格的内侧边（邻居新加入选中）也变了，不重绘会残留边框线。
        """
        if self._syncing_detail_selection:
            return
        self._syncing_detail_selection = True
        try:
            for other in self._detail_tables():
                if other is not source:
                    if other.selectionModel().hasSelection():
                        other.clearSelection()
                    other.viewport().update()
            source.viewport().update()  # 擦掉大边框内部因扩选残留的边框线
        finally:
            self._syncing_detail_selection = False

    def _on_detail_tab_changed(self, *_args) -> None:
        """切走 tab 时清空该 tab 下表格的多选（管材↔构件参数↔工程量、定额↔清单）。"""
        self._clear_detail_selections(
            self._pipe_table, self._param_table, self._qty_table
        )
        self._clear_detail_selections(*self._quantity_tables.values())

    def _clear_detail_selections(self, *tables: QTableWidget) -> None:
        if self._syncing_detail_selection:
            return
        self._syncing_detail_selection = True
        try:
            for table in tables:
                if table.selectionModel().hasSelection():
                    table.clearSelection()
        finally:
            self._syncing_detail_selection = False

    def _connect(self) -> None:
        self._vm.unit_loaded.connect(self._on_unit_loaded)
        self._vm.detail_loaded.connect(self._on_detail_loaded)
        self._vm.error_occurred.connect(lambda message: bus().status_message.emit(message, 4000))
        self._element_table.itemChanged.connect(self._on_element_item_changed)
        self._element_table.currentCellChanged.connect(self._on_current_element_changed)
        self._element_table.itemSelectionChanged.connect(self._on_element_selection_changed)
        self._pipe_table.itemChanged.connect(self._on_pipe_item_changed)
        self._param_table.itemChanged.connect(self._on_param_item_changed)
        self._qty_table.itemChanged.connect(self._on_qty_item_changed)
        # 共享单元格焦点：任一表被点选/键盘导航即成为焦点归属表
        for table in self._focus_tables():
            table.cellClicked.connect(lambda _row, _col, t=table: self._mark_focus_table(t))
            table.currentCellChanged.connect(
                lambda _r, _c, _pr, _pc, t=table: self._mark_focus_table(t)
            )
        setattr(self._element_table, _FOCUS_OWNER_ATTR, True)  # 初始焦点在主表格
        # 明细面板四张表：多选边框 + 选区互斥（一张表出现新选区，其余自动取消）
        self._syncing_detail_selection = False
        for table in self._detail_tables():
            setattr(table, _DETAIL_TABLE_ATTR, True)
            table.itemSelectionChanged.connect(
                lambda t=table: self._on_detail_selection_changed(t)
            )
        # 切走 tab 时清空该 tab 下表格的多选
        self._detail_tabs.currentChanged.connect(self._on_detail_tab_changed)
        self._quantity_tabs.currentChanged.connect(self._on_detail_tab_changed)
        bus().node_selected.connect(self._on_node_selected)
        # 新增构件获得焦点：面板在延后的表格重装落地后选中新行
        # （构件库插入、AI/MCP 新增共用一条路径）
        bus().element_focused.connect(self._on_element_focused)
        # 换成连接时先清空选中：夹带常量 None，走弱引用连接
        connect_weak(bus().project_closed, self, "_show_unit", None)
        connect_weak(bus().project_opened, self, "_show_unit", None)
        # 原则窗体确认修改：工程量与断面图重算（编辑过程中不刷新）
        bus().principle_changed.connect(self._on_principle_changed)
        # 原则增删改名 / 标段单位变化：整表重载（原则下拉、工程量、断面全刷新）
        bus().tree_structure_changed.connect(self._on_tree_structure_changed)

    # ------------------------------------------------------------------ 选中
    def _on_node_selected(self, node: TreeNode | None) -> None:
        if node is not None and node.is_unit:
            self._show_unit(node.id, node.name)
        # 选中其它节点时保留当前内容，切回来不用重新加载

    def _on_element_focused(self, unit_id: int, element_id: int) -> None:
        """新增构件获得焦点：记下待选中 id，表格延后重装落地后选中新行。"""
        if unit_id == self._unit_id:
            self._pending_select_id = element_id

    def _on_principle_changed(self) -> None:
        """原则窗体点击确认修改后：工程量与断面图按确认后的原则重算重绘。"""
        if self._unit_id is None:
            return
        self._fill_quantities()
        # 面宽原则改了矩阵 / 围护原则改了做法：合槽子构件「工作面宽」tab 的
        # 工作面宽与可填侧（槽深推导）都要跟着刷新
        from app.viewmodels.unit_vm import _element

        element_id = self._current_element_id()
        element = _element(element_id) if element_id is not None else None
        if element is not None and element.group_id is not None:
            self._fill_distance_tab(element)
        if self._multi_detail:
            self._section_view.show_multi()
        else:
            self._section_view.refresh()

    def _on_tree_structure_changed(self) -> None:
        """原则增删改名 / 标段单位变化：重载当前单位工程（含原则下拉、工程量、断面）。

        当前单位工程已被删除时退回占位页。
        """
        if self._unit_id is None:
            return
        from app.core.models import base as orm
        from app.core.models.models import Unit

        if orm.session().get(Unit, self._unit_id) is None:
            self._show_unit(None)
            return
        self.refresh()
        # 明细区（尤其「围护原则」tab 的左右下拉）也要按新原则表重建：refresh()
        # 只重载主表格，重新选中同一构件时 _sync_detail_to_selection 不再重填明细，
        # 下拉项会停留在旧原则列表——新增的原则选不到，只剩默认那一条。
        element_id = self._current_element_id()
        if element_id is not None and not self._multi_detail:
            self._show_single_detail(element_id)

    def _show_unit(self, unit_id: int | None, name: str = "") -> None:
        self._unit_id = unit_id
        self._multi_detail = False
        self._current_detail_id = None
        self._current_group_id = None
        self._pending_select_id = None
        # 切换单位工程 / 关闭工程：样板不再有效，格式刷自动结束（撤销未生效的待刷）
        self._cancel_format_painter()
        has_unit = unit_id is not None
        self._placeholder.setVisible(not has_unit)
        self._work_area.setVisible(has_unit)
        if not has_unit:
            self._vm.load_unit(None)
            self._element_table.setRowCount(0)
            self._pipe_buttons.clear_row_buttons()  # 行尾「-」按钮显式销毁
            self._pipe_table.setRowCount(0)
            self._param_table.setRowCount(0)
            self._qty_table.setRowCount(0)
            # 未选中单位工程：工程量页签同样显示空面板提示
            self._qty_table.setVisible(False)
            self._qty_placeholder.setVisible(True)
            self._section_view.set_element(None)
            bus().ai_context_changed.emit({"element_id": None, "element_name": ""})
            return
        self._vm.load_unit(unit_id)

    # ------------------------------------------------------------------ 构件表
    def _on_unit_loaded(self, unit_id: int, rows: list[ElementRow] | None, changed_ids: list[int] | None) -> None:
        if unit_id != self._unit_id:
            return
        if rows is None:
            # 局部刷新：unit_changed 带了受影响构件 id（热路径，如改埋深/名称）
            self._partial_reload(changed_ids or [])
            return
        keep_element = self._current_element_id()
        keep_group = self._group_id_at(self._element_table.currentRow())
        keep_column = self._element_table.currentColumn()
        if self._ids_stale:
            # 撤销 / 重做重建了工作库：旧 id 在新库里要么缺失（_restore_current_element
            # 会回落第 0 行）要么撞到别的构件（选中跳到毫不相干的行）——一律不信，
            # 选中由撤销快照按行号恢复（restore_ui_state 紧随其后）
            keep_element = None
            keep_group = None
            self._ids_stale = False
        pending = self._pending_select_id
        self._pending_select_id = None
        self._loading = True
        try:
            _clear_cell_widgets(self._element_table)  # 旧内嵌下拉框显式销毁，避免残留叠加
            self._rows_cache = rows
            self._element_table.setRowCount(len(rows))
            enclosure_names = _combo_names(project_io.enclosure_names(), rows, "pe_name")
            foundation_names = _combo_names(project_io.foundation_names(), rows, "pf_name")
            precipitation_names = _combo_names(project_io.precipitation_names(), rows, "pp_name")
            width_names = _combo_names(project_io.width_names(), rows, "pw_name")
            for index, row in enumerate(rows):
                self._fill_element_row(
                    index, row, enclosure_names, foundation_names, precipitation_names, width_names
                )
            self._apply_group_visibility()
        finally:
            self._loading = False
        self._loading = True
        try:
            self._restore_current_element(
                pending if pending is not None else keep_element,
                keep_column,
                None
                if (pending is not None or keep_element is not None)
                else keep_group,
            )
        finally:
            self._loading = False
        # 恢复出的选中索引可能与重载前完全相同（不发 currentCellChanged），
        # 这里显式同步一次，保证父行/构件的明细一定按最新数据重算。
        self._sync_detail_to_selection()
        # 合槽父行：上一步已重建占位、成员合计工程量与整槽断面；不能再走下面
        # 按构件 id 的分支（_current_element_id() 为 None 会触发 _clear_detail，
        # 把刚填好的父行明细与断面全部清掉）。
        if self._group_id_at(self._element_table.currentRow()) is not None:
            return
        if self._current_element_id() is None:
            # 表格空（撤销 / 重做到没有构件的状态，或构件被删光）：明细面板
            # 不能停留在上一个构件的内容上
            self._clear_detail()
            return
        self._refresh_grouped_lr_tab()
        self._refresh_section_for(self._current_element_id())

    def _partial_reload(self, element_ids: list[int]) -> None:
        """按受影响构件 id 局部刷新主表格行（热路径：改埋深 / 名称 / 参数值）。

        行序不变、不整表重装：只重填受影响行与它们所在的合槽父行，再同步
        明细 / 工程量 / 断面。任何受影响行定位失败（构件不存在 / 行不在表上）
        就回落整表重装——AI / MCP 批量操作与竞态下宁可全刷也不漏刷。
        """
        from app.viewmodels.unit_vm import element_row, group_row_for

        fresh: dict[int, ElementRow] = {}
        for element_id in element_ids:
            row_data = element_row(element_id)
            if row_data is None or self._row_of_element(element_id) is None:
                self.refresh()  # 回落整表重装
                return
            fresh[element_id] = row_data
        group_ids = {row.group_id for row in fresh.values() if row.group_id is not None}
        group_rows: dict[int, GroupRow] = {}
        for group_id in group_ids:
            grow = group_row_for(group_id)
            if grow is None or self._row_of_group(group_id) is None:
                self.refresh()
                return
            group_rows[group_id] = grow
        name_rows = self._rows_cache  # 下拉项兜底按全表行算（含未受影响的行）
        enclosure_names = _combo_names(project_io.enclosure_names(), name_rows, "pe_name")
        foundation_names = _combo_names(project_io.foundation_names(), name_rows, "pf_name")
        precipitation_names = _combo_names(project_io.precipitation_names(), name_rows, "pp_name")
        width_names = _combo_names(project_io.width_names(), name_rows, "pw_name")
        self._loading = True
        try:
            for element_id, row_data in fresh.items():
                index = self._row_of_element(element_id)
                self._rows_cache[index] = row_data
                self._fill_element_row(
                    index,
                    row_data,
                    enclosure_names,
                    foundation_names,
                    precipitation_names,
                    width_names,
                    reuse_combos=True,
                )
            for group_id, grow in group_rows.items():
                index = self._row_of_group(group_id)
                self._rows_cache[index] = grow
                self._fill_group_row(index, grow, reuse_combos=True)
        finally:
            self._loading = False
        # 与整表重装同口径：明细 / 工程量 / 断面按当前选中重算（VM 已按新
        # 数据补发 detail_loaded，这里只负责工程量与断面）
        self._sync_detail_to_selection()
        if self._group_id_at(self._element_table.currentRow()) is None:
            self._refresh_section_for(self._current_element_id())

    def _refresh_grouped_lr_tab(self) -> None:
        """埋深变化后刷新合槽子节点的「围护原则」tab 左右侧可编辑状态。

        同一条构件重新加载时选中行不变，``_sync_detail_to_selection`` 只刷新
        工程量、不会重建 LR tab；而合槽子节点的某一侧是否可选取决于与相邻
        构件的槽底深度比较（规则 4 / 5），埋深一改就必须重建。
        """
        element_id = self._current_element_id()
        if element_id is None:
            return
        from app.viewmodels.unit_vm import _element

        element = _element(element_id)
        if element is None or element.group_id is None:
            return
        self._loading = True
        try:
            self._fill_lr_tab(element)
            # 埋深变化也会改变「工作面宽」tab 哪一侧可填（更浅侧）
            self._fill_distance_tab(element)
        finally:
            self._loading = False

    def _fill_quantities(self) -> None:
        """填充工程量表：显示主表格当前选中行的工程量与计算表达式。

        单行 → 该行的定额/清单；多行 → 各键求和（表达式用 " + " 连接，
        仍可直接求值复核）。
        """
        from app.core.calc.tracer import fmt as calc_fmt
        from app.core.calc.tracer import order_key, sorted_items
        from app.viewmodels.unit_vm import compute_elements

        if self._unit_id is None:
            for table in self._quantity_tables.values():
                table.setRowCount(0)
            return
        ids = self._selected_element_ids() or (
            [self._current_detail_id] if self._current_detail_id else []
        )
        if not ids and getattr(self, "_group_member_ids", None):
            ids = list(self._group_member_ids)  # 合槽父行选中：成员合计
        # 只算当前显示对象：点击/切换选中时不再遍历整个单位工程。
        _summary, detail = compute_elements(ids)
        per_element = {row.id: (row, dq) for row, dq in detail}
        chosen = [per_element[i] for i in ids if i in per_element]
        if not chosen:
            for table in self._quantity_tables.values():
                table.setRowCount(0)
            return

        digests = self._quantity_tables["定额工程量"]
        digests.setRowCount(0)
        if len(chosen) == 1:
            quantities = sorted_items(chosen[0][1])
        else:
            quantities = self._merge_quantities([(row.id, dq) for row, dq in chosen])
        digests.setRowCount(len(quantities))
        for row_index, quantity in enumerate(quantities):
            category, item_name, unit_name = split_display(quantity.key)
            for column, text in enumerate(("", category, item_name, unit_name)):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                digests.setItem(row_index, column, item)
            display = getattr(quantity, "expression_outline", quantity.expression)
            expression = QTableWidgetItem(display)
            expression.setFlags(expression.flags() & ~Qt.ItemFlag.ItemIsEditable)
            expression.setData(Qt.ItemDataRole.UserRole, quantity.expression)
            expression.setData(_EXPR_QUANTITY_ROLE, quantity)
            digests.setItem(row_index, _QCOL_EXPRESSION, expression)
            amount = QTableWidgetItem(calc_fmt(quantity.value))
            amount.setFlags(amount.flags() & ~Qt.ItemFlag.ItemIsEditable)
            digests.setItem(row_index, _QCOL_AMOUNT, amount)

        listing = self._quantity_tables["清单工程量"]
        listing.clearSpans()
        listing.setRowCount(0)
        row_index = 0
        from app.core.models.models import category_name
        from app.resources.qss.theme import ThemeManager

        highlight = QBrush(QColor(ThemeManager.instance().current().primary_soft))

        def _shade_row(row: int) -> None:
            for column in range(len(_QUANTITY_HEADERS)):
                cell = listing.item(row, column)
                if cell is None:
                    cell = QTableWidgetItem("")
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    listing.setItem(row, column, cell)
                cell.setBackground(highlight)

        # 多选时先给一行合计（工程量 = 选中行数量求和）
        if len(chosen) > 1:
            listing.setRowCount(row_index + 1)
            total_amount = sum(element_row.amount_value for element_row, _dq in chosen)
            for offset, text in enumerate(
                ("清单项目", f"（{len(chosen)} 行合计）", "", "", calc_fmt(total_amount))
            ):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                listing.setItem(row_index, offset, item)
            _shade_row(row_index)
            row_index += 1

        for element_row, dq in chosen:
            # 清单项目行（浅蓝标记行）：类别 / 项目（规格 + 埋深）/ 单位 /
            # 工程量 = 用户输入的数量算式的计算结果 / 计算表达式 = 该算式
            listing.setRowCount(row_index + 1)
            header_cells = (
                "清单项目",
                category_name(element_row.category),
                listing_item_name(element_row, with_depth=True),
                element_row.unit,
                calc_fmt(element_row.amount_value),
                element_row.amount,
            )
            for offset, text in enumerate(header_cells):
                item = QTableWidgetItem(text)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                listing.setItem(row_index, offset, item)
            _shade_row(row_index)
            row_index += 1

            # 定额拆解行（原样式）
            for quantity in sorted_items(dq):
                listing.setRowCount(row_index + 1)
                category, item_name, unit_name = split_display(quantity.key)
                cells = (
                    "",
                    category,
                    item_name,
                    unit_name,
                    calc_fmt(quantity.value),
                    getattr(quantity, "expression_outline", quantity.expression),
                )
                for column, text in enumerate(cells):
                    item = QTableWidgetItem(text)
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if column == _QCOL_EXPRESSION:
                        item.setData(Qt.ItemDataRole.UserRole, quantity.expression)
                        item.setData(_EXPR_QUANTITY_ROLE, quantity)
                    listing.setItem(row_index, column, item)
                row_index += 1

    @staticmethod
    def _merge_quantities(qlists: list) -> list:
        """把多个构件的工程量按键合并：数值求和、表达式用 " + " 连接，步骤逐条累加。

        ``qlists`` 的元素是 ``(构件id, QDict)``：合并行 ``quantities`` 记录
        ``(构件id, Quantity)``，详情弹窗按成员把分项几何定位到整槽断面图上。
        """
        from app.core.calc.tracer import order_key

        merged: dict[str, dict] = {}
        for element_index, (element_id, dq) in enumerate(qlists, start=1):
            for quantity in sorted(dq.items(), key=lambda q: (order_key(q.key), q.key)):
                entry = merged.setdefault(
                    quantity.key,
                    {"value": 0.0, "exprs": [], "steps": [], "quantities": []},
                )
                entry["value"] += quantity.value
                if quantity.value or quantity.expression not in ("", "0"):
                    entry["exprs"].append(quantity.expression)
                entry["quantities"].append((element_id, quantity))
                entry["steps"].extend(
                    (f"[构件{element_index}] {note}" if note else f"[构件{element_index}]", text)
                    for note, text in quantity.steps()
                )

        class _Merged:
            """多选合并行：主算式按构件编号汇总，展开后逐构件列计算逻辑。"""

            __slots__ = ("key", "value", "expression", "display_expression", "_steps", "quantities")
            #: 展示层据此换用“按构件列出”的说法（只有同一构件内的步骤才构成该构件的算式）
            per_element = True

            def __init__(
                self,
                key: str,
                value: float,
                expression: str,
                steps: list,
                quantities: list,
            ) -> None:
                self.key = key
                self.value = value
                self.expression = expression
                self._steps = steps
                self.quantities = quantities
                symbols = [f"V{index}" for index in range(1, len(quantities) + 1)]
                self.display_expression = "+".join(symbols) if symbols else "0"

            def steps(self) -> list:
                return self._steps

        return [
            _Merged(
                key,
                entry["value"],
                " + ".join(entry["exprs"]) or "0",
                entry["steps"],
                entry["quantities"],
            )
            for key, entry in merged.items()
        ]

    def _ensure_expression_item(self, item: QTableWidgetItem) -> bool:
        """按需生成某条工程量的详情说明（双击 / 右键复制主式时调用）。

        表格刷新阶段只写 ``expression_outline``，不解析任何表达式；首屏内容
        就是要显示的内容（单分项原式或多分项带符号说明），悬停不再刷新单元格、
        也不弹 tooltip。双击打开详情或右键复制时才解析一次，用 item 的
        data role 缓存，同一格不重复解析。
        """
        if item.column() != _QCOL_EXPRESSION:
            return False
        quantity = item.data(_EXPR_QUANTITY_ROLE)
        if quantity is None:
            return False
        if item.data(_EXPR_READY_ROLE):
            return True
        try:
            detail = _expression_detail(quantity)
            main = getattr(quantity, "display_expression", None)
        except Exception as error:  # 展示失败不影响工程量表本身
            detail = f"计算过程生成失败：{error}"
            main = None
        if main:
            item.setData(_EXPR_MAIN_ROLE, main)
        item.setData(_EXPR_DETAIL_ROLE, detail)
        item.setData(_EXPR_READY_ROLE, True)
        return True

    def _on_quantity_context_menu(self, position) -> None:
        """工程量表右键：复制主算式 / 完整数值算式，或打开计算过程。"""
        table = self.sender()
        if not isinstance(table, QTableWidget):
            return
        item = table.itemAt(position)
        if item is None or item.column() != _QCOL_EXPRESSION:
            return
        menu = QMenu(self)
        copy_main = menu.addAction("复制主算式")
        copy_full = menu.addAction("复制完整数值算式（Excel）")
        menu.addSeparator()
        show_detail = menu.addAction("查看计算过程…")
        chosen = menu.exec(table.viewport().mapToGlobal(position))
        clipboard = QGuiApplication.clipboard()
        if chosen is copy_main:
            self._ensure_expression_item(item)
            clipboard.setText(str(item.data(_EXPR_MAIN_ROLE) or item.text()))
        elif chosen is copy_full:
            clipboard.setText(str(item.data(Qt.ItemDataRole.UserRole) or item.text()))
        elif chosen is show_detail:
            self._show_expression_detail(item)

    def _show_expression_detail(self, item: QTableWidgetItem) -> None:
        """双击“计算表达式”列：打开详情窗体（断面图 + 分项/中间量表）。"""
        from app.views.dialogs.expression_detail_dialog import (
            _CONTEXT_ELEMENT,
            _CONTEXT_GROUP,
            _CONTEXT_MULTI,
            ExpressionDetailDialog,
        )

        if not self._ensure_expression_item(item):
            return
        quantity = item.data(_EXPR_QUANTITY_ROLE)
        if quantity is None:
            return
        # 断面图上下文：合槽父行画整槽（合并行自带成员 id）；组员单选也画
        # 整槽并带自己的成员 id（分项高亮定位用，与断面面板同口径）；
        # 普通构件画自己的断面；多选不画
        if self._group_member_ids:
            context = (_CONTEXT_GROUP, self._current_group_id, None)
        elif self._current_detail_id is not None:
            from app.viewmodels.unit_vm import _element

            element = _element(self._current_detail_id)
            if element is not None and element.group_id is not None:
                context = (_CONTEXT_GROUP, element.group_id, element.id)
            else:
                context = (_CONTEXT_ELEMENT, self._current_detail_id, None)
        else:
            context = (_CONTEXT_MULTI, None, None)
        dialog = ExpressionDetailDialog(self, quantity, context)
        dialog.exec()

    def _combo_for(
        self,
        index: int,
        column: int,
        key: tuple,
        options: list[str],
        current: str,
        on_change,
        *,
        reuse: bool,
    ) -> QComboBox:
        """取该格的原则 / 口径下拉：局部刷新时优先原地复用（第三档性能项）。

        整表重装（reuse=False）沿用旧行为——每次新建（_clear_cell_widgets 已把
        旧控件清掉）。局部刷新（reuse=True）时行序不变，先看本格现有下拉：
        选项一致就原地复用并只更新当前值——正在交互的下拉（改围护原则弹出
        的列表）不会被销毁；选项变了（原则库增删/改名）才重建。重建前显式
        removeCellWidget + deleteLater 旧控件（setCellWidget 只隐藏被替换的
        控件，不删）。
        """
        table = self._element_table
        combo: QComboBox | None = None
        in_place = table.cellWidget(index, column)
        if reuse and isinstance(in_place, QComboBox) and getattr(in_place, "_combo_options", None) == options:
            combo = in_place
        elif in_place is not None:
            in_place.blockSignals(True)
            table.removeCellWidget(index, column)
            in_place.deleteLater()
        if combo is None:
            combo = QComboBox()
            combo.addItems(options)
            combo._combo_options = options
            combo.currentTextChanged.connect(on_change)
        combo.blockSignals(True)
        if combo.currentText() != current:
            combo.setCurrentText(current)
        combo.blockSignals(False)
        if combo is not in_place:
            table.setCellWidget(index, column, combo)
        return combo

    def _fill_element_row(
        self,
        index: int,
        row,
        enclosure_names: list[str],
        foundation_names: list[str],
        precipitation_names: list[str],
        width_names: list[str],
        reuse_combos: bool = False,
    ) -> None:
        if isinstance(row, GroupRow):
            self._fill_group_row(index, row, reuse_combos=reuse_combos)
            return
        is_structure = row.category == CATEGORY_STRUCTURE
        name_item = QTableWidgetItem(row.name)
        name_item.setData(_ELEMENT_ROLE, row.id)
        name_item.setData(_ELEMENT_CATEGORY_ROLE, row.category)
        if row.group_id is not None:
            # 合槽子节点：委托画缩进竖线（组内从上到下 = 沟槽从左到右）
            name_item.setData(_TREE_ROLE, {"indent": 1, "has_children": False, "expanded": False})
            name_item.setToolTip(f"合槽组成员（左起第 {row.group_index + 1} 条），上下移动即左右排序。")
        self._element_table.setItem(index, _COL_NAME, name_item)

        category_item = QTableWidgetItem(_category_abbr(row.category))
        category_item.setFlags(category_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        category_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        category_item.setForeground(QBrush(_secondary_color()))
        category_item.setToolTip(category_name(row.category))
        self._element_table.setItem(index, _COL_CATEGORY, category_item)

        spec_item = QTableWidgetItem(row.spec)
        if is_structure:
            # 附属构筑物：规格直接在主表格编辑（写回“名称”参数行，
            # 见 set_structure_spec）；其他类别规格由库 / 参数推导，只读
            spec_item.setToolTip("附属构筑物规格：直接在此编辑，显示在清单 / 定额与导出表。")
        else:
            spec_item.setFlags(spec_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            spec_item.setForeground(QBrush(_secondary_color()))
        self._element_table.setItem(index, _COL_SPEC, spec_item)

        depth_item = QTableWidgetItem(row.depth)
        depth_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        self._element_table.setItem(index, _COL_DEPTH, depth_item)
        _apply_expression_hint(depth_item, row.depth, row.depth_error, display_result=True)

        unit_item = QTableWidgetItem(row.unit)
        unit_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if is_structure:
            # 附属构筑物：单位直接在主表格编辑（写回“单位”参数行，
            # 见 set_structure_unit）；其他类别单位恒 m / 个，只读
            unit_item.setToolTip("附属构筑物单位（座 / 个 / 套…）：直接在此编辑，清空即显示空。")
        else:
            unit_item.setFlags(unit_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            unit_item.setForeground(QBrush(_secondary_color()))
        self._element_table.setItem(index, _COL_UNIT, unit_item)

        amount_item = QTableWidgetItem(row.amount)
        amount_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if row.group_id is not None:
            # 合槽子节点：数量强制取父节点（只读，改父行即同步）
            amount_item.setFlags(amount_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            amount_item.setForeground(QBrush(_secondary_color()))
            amount_item.setToolTip("合槽子构件数量由父节点统一控制（只读）。")
        self._element_table.setItem(index, _COL_AMOUNT, amount_item)
        _apply_expression_hint(amount_item, row.amount, row.amount_error, display_result=True)

        if row.group_id is not None:
            # 合槽子节点：围护原则强制「左右分设」，具体左右侧在「围护原则」tab 选
            pe_item = QTableWidgetItem(LR_PE_TEXT)
            pe_item.setFlags(pe_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            pe_item.setForeground(QBrush(_secondary_color()))
            pe_item.setToolTip(
                "合槽子节点强制左右分设：左右侧围护原则在下方「围护原则」tab 选择。"
            )
            self._element_table.setItem(index, _COL_PE, pe_item)
        else:
            # 普通构件：库原则 + 「左右分设」占位
            pe_options = enclosure_names + ([] if LR_PE_TEXT in enclosure_names else [LR_PE_TEXT])
            self._combo_for(
                index,
                _COL_PE,
                ("pe", row.id),
                pe_options,
                row.pe_name,
                lambda text, element_id=row.id: self._vm.set_element_field(
                    element_id, "pe_name", text
                ),
                reuse=reuse_combos,
            )

        self._combo_for(
            index,
            _COL_PF,
            ("pf", row.id),
            foundation_names,
            row.pf_name,
            lambda text, element_id=row.id: self._vm.set_element_field(element_id, "pf_name", text),
            reuse=reuse_combos,
        )

        self._combo_for(
            index,
            _COL_PP,
            ("pp", row.id),
            precipitation_names,
            row.pp_name,
            lambda text, element_id=row.id: self._vm.set_element_field(element_id, "pp_name", text),
            reuse=reuse_combos,
        )

        self._combo_for(
            index,
            _COL_PW,
            ("pw", row.id),
            width_names,
            row.pw_name,
            lambda text, element_id=row.id: self._vm.set_element_field(element_id, "pw_name", text),
            reuse=reuse_combos,
        )

        source_item = QTableWidgetItem(row.source)
        source_item.setFlags(source_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        source_item.setForeground(QBrush(_secondary_color()))
        self._element_table.setItem(index, _COL_SOURCE, source_item)

    def _fill_group_row(self, index: int, row: GroupRow, *, reuse_combos: bool = False) -> None:
        """合槽父节点行：名称 / 数量（L_组）可编辑；埋深恒 "-"、不参与计算。"""
        name_item = QTableWidgetItem(row.name)
        name_item.setData(_ELEMENT_ROLE, (_GROUP_ROLE_TAG, row.id))
        name_item.setData(
            _TREE_ROLE,
            {"indent": 0, "has_children": True, "expanded": row.id not in self._collapsed_group_ids},
        )
        name_item.setToolTip(
            f"合槽组（{row.member_count} 条构件，从上到下 = 从左到右）。"
            "父节点不持有工程量，仅作子构件合计视图；围护 / 面宽原则全部由子构件自己决定。"
            "点击 +/- 展开或收起成员行。"
        )
        brush = QBrush(QColor(ThemeManager.instance().current().primary_soft))
        for column in range(len(_ELEMENT_HEADERS)):
            item = QTableWidgetItem()
            item.setBackground(brush)
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self._element_table.setItem(index, column, item)
        self._element_table.setItem(index, _COL_NAME, name_item)
        # 名称可编辑（改的是父节点名称）
        name_item.setFlags(name_item.flags() | Qt.ItemFlag.ItemIsEditable)

        category_item = self._element_table.item(index, _COL_CATEGORY)
        category_item.setText("组")
        category_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        spec_item = self._element_table.item(index, _COL_SPEC)
        spec_item.setText(row.spec)
        depth_item = self._element_table.item(index, _COL_DEPTH)
        depth_item.setText(row.depth)
        depth_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        depth_item.setToolTip("父节点埋深不参与计算（显示 -），组内槽深由各子构件自己的埋深推导。")
        depth_item.setForeground(QBrush(_secondary_color()))
        unit_item = self._element_table.item(index, _COL_UNIT)
        unit_item.setText("m")
        unit_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        amount_item = self._element_table.item(index, _COL_AMOUNT)
        amount_item.setText(row.amount)
        amount_item.setToolTip("L_组：子构件数量统一取此值，修改后同步全部子构件。")
        amount_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        # 数量列可编辑（改父节点即同步全部子构件）
        amount_item.setFlags(amount_item.flags() | Qt.ItemFlag.ItemIsEditable)
        _apply_expression_hint(amount_item, row.amount, row.amount_error, display_result=True)

        # 父节点围护 / 地基两格恒留空：原则全部由子构件自己的决定；
        # 挖填降水 / 面宽两格是整槽口径下拉（回填分层方式 / 断面划分方式）
        for column, tooltip in (
            (_COL_PE, "父节点不选围护原则：左边坡取首构件左原则、右边坡取末构件右原则。"),
            (_COL_PF, "父节点不选地基处理原则：每条构件按自己的地基处理原则计算。"),
        ):
            item = self._element_table.item(index, column)
            item.setText("")
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setForeground(QBrush(_secondary_color()))
            item.setToolTip(tooltip)

        group_id = row.id
        fill_combo = self._combo_for(
            index,
            _COL_PP,
            ("fill", group_id),
            list(BACKFILL_MODES),
            row.backfill_mode,
            lambda text, group_id=group_id: update_group(group_id, backfill_mode=text),
            reuse=reuse_combos,
        )
        fill_combo.setToolTip(
            "合槽回填分层方式：\n"
            "· 独立回填标高——每条构件按自己的回填分层界面计算；\n"
            "· 统一回填标高——每条构件先各自算出每层顶标高，再逐层统筹，"
            "取组内最浅标高作为所有构件该层的界面（分层线贯通整槽）。"
        )

        split_combo = self._combo_for(
            index,
            _COL_PW,
            ("split", group_id),
            list(SPLIT_MODES),
            row.split_mode,
            lambda text, group_id=group_id: update_group(group_id, split_mode=text),
            reuse=reuse_combos,
        )
        split_combo.setToolTip(
            "合槽断面划分方式：\n"
            "· 起坡点分隔——相邻构件以深侧起坡点为分界（深侧含放坡投影）；\n"
            "· 管中心分隔——以相邻两构件水平中心连线的中点作虚拟竖直线分界；\n"
            "· 间距平分分隔——以相邻构件「间距计算起始点」的水平中点作虚拟竖直线"
            "分界（砼基础管道取基础共享侧边线、砂基础管道取管外皮共享侧切线、"
            "混凝土结构取结构本体共享侧最外侧边线）。"
            "后两种方式分界两侧工程量分别归属。"
        )

    def _on_group_toggle_requested(self, row_index: int) -> None:
        """点击合槽父行 +/- 方框：切换该组成员行的显示/隐藏（Quotor 组合定额同款）。"""
        item = self._element_table.item(row_index, _COL_NAME)
        if item is None:
            return
        data = item.data(_ELEMENT_ROLE)
        if not (isinstance(data, tuple) and data[0] == _GROUP_ROLE_TAG):
            return
        group_id = data[1]
        collapsed = group_id not in self._collapsed_group_ids
        if collapsed:
            self._collapsed_group_ids.add(group_id)
        else:
            self._collapsed_group_ids.discard(group_id)
        # 图标重绘走 setData（触发 itemChanged），用 _loading 挡住重命名逻辑
        self._loading = True
        try:
            item.setData(
                _TREE_ROLE,
                {"indent": 0, "has_children": True, "expanded": not collapsed},
            )
            self._apply_group_visibility()
        finally:
            self._loading = False
        # 焦点落在被隐藏的成员行上时移回父行，避免选中态悬空
        current = self._element_table.currentRow()
        if current >= 0 and self._element_table.isRowHidden(current):
            _select_row(self._element_table, row_index, _COL_NAME)
            self._sync_detail_to_selection()

    def _apply_group_visibility(self) -> None:
        """按收起集合显隐成员行：收起的组，其成员行全部隐藏，父行恒显示。"""
        for index, row in enumerate(self._rows_cache):
            if isinstance(row, ElementRow) and row.group_id is not None:
                self._element_table.setRowHidden(
                    index, row.group_id in self._collapsed_group_ids
                )

    def _on_element_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        row = item.row()
        group_id = self._group_id_at(row)
        if group_id is not None:
            # 合槽父节点行：名称 / 数量（L_组）可编辑
            if item.column() == _COL_NAME:
                from app.viewmodels.unit_vm import update_group

                update_group(group_id, name=item.text().strip())
            elif item.column() == _COL_AMOUNT:
                from app.viewmodels.unit_vm import update_group

                text = item.text()
                _apply_expression_hint(item, text, "", display_result=True)
                update_group(group_id, amount=text)
            return
        element_id = self._element_id_at(row)
        if element_id is None:
            return
        field = {_COL_NAME: "name", _COL_DEPTH: "depth", _COL_AMOUNT: "amount"}.get(item.column())
        if field is None:
            # 规格 / 单位列：仅附属构筑物可编辑（格子的 flags 已挡住其他类别，
            # 这里再按类别分流一次防绕过），内容写回“名称 / 单位”参数行
            if item.column() == _COL_SPEC:
                if self._row_category(row) == CATEGORY_STRUCTURE:
                    self._vm.set_structure_spec(element_id, item.text())
                return
            if item.column() == _COL_UNIT:
                if self._row_category(row) == CATEGORY_STRUCTURE:
                    self._vm.set_structure_unit(element_id, item.text())
                return
            return
        text = item.text()
        if field == "name":
            self._vm.set_element_field(element_id, field, text)
            return
        _apply_expression_hint(item, text, "", display_result=True)
        self._vm.set_element_field(element_id, field, text)
        label = "埋深" if field == "depth" else "数量"
        try:
            value = evaluate(text)
        except EvalError as error:
            bus().status_message.emit(f"{label}算式错误：{error}", 6000)
        else:
            bus().status_message.emit(f"{label} {text} = {format_number(value)}", 4000)

    def _row_category(self, row: int) -> int:
        """主表格某行的构件类别（name item 的 _ELEMENT_CATEGORY_ROLE）。"""
        item = self._element_table.item(row, _COL_NAME)
        category = item.data(_ELEMENT_CATEGORY_ROLE) if item is not None else None
        return int(category or 0)

    def _on_current_element_changed(self, row: int, _column: int, _previous_row: int, _previous_column: int) -> None:
        if self._loading:
            return
        self._sync_detail_to_selection()

    def _on_element_selection_changed(self) -> None:
        if self._loading:
            return
        self._sync_detail_to_selection()

    # ------------------------------------------------------------------ 明细面板跟随选中行
    def _sync_detail_to_selection(self) -> None:
        """明细面板（管材/参数、围护原则、工程量、断面）跟随主表格当前选中行。

        多选（≥2 行）→ 左侧显示 *多种管材/*多种参数、断面显示 *多种断面、
        工程量显示选中行求和；合槽父行 → 成员合计工程量 + 整槽断面；
        单行 → 显示该行内容。
        """
        if self._format_painter_active and not self._loading:
            self._schedule_format_painter()
        ids = self._selected_element_ids()
        if len(ids) >= 2:
            self._show_multi_detail()
            return
        if not ids:
            group_id = self._selected_group_row_id()
            if group_id is not None:
                self._show_group_detail(group_id)
                return
        element_id = ids[0] if ids else self._current_element_id()
        if element_id is None:
            if self._current_detail_id is not None or self._multi_detail:
                self._clear_detail()
            return
        if self._multi_detail or element_id != self._current_detail_id:
            self._show_single_detail(element_id)
        else:
            self._fill_quantities()  # 同一行重新选中：只刷新工程量

    # ------------------------------------------------------------------ 格式刷
    def set_format_painter(self, on: bool) -> None:
        """格式刷开关（主窗体工具栏按钮 / 编辑菜单调用）。

        开启时以当前选中构件为样板；随后选中的构件自动同步其四项原则
        （围护 / 地基 / 挖填降水 / 面宽），**生效一次后自动退出**；
        Esc 或再次点击可提前结束。
        """
        if on:
            source_id = self._current_element_id()
            if source_id is None:
                self._format_painter_active = False
                self._format_painter_source = None
                bus().status_message.emit("请先选中一条构件，再使用格式刷。", 4000)
                self.format_painter_changed.emit(False)
                return
            self._format_painter_timer.stop()
            self._format_painter_active = True
            self._format_painter_source = source_id
            self._set_format_painter_cursor(True)
            bus().status_message.emit(
                "格式刷已取样板：点选或框选其他构件即同步其四项原则（生效一次后自动退出，Esc 取消）。", 0
            )
        else:
            self._cancel_format_painter()

    def _set_format_painter_cursor(self, active: bool) -> None:
        """格式刷状态期间把鼠标换成刷形光标（应用级覆盖，退出即恢复原样）。

        热点在刷毛外缘中点（图标左下 (6, 16)），点选的位置就是刷毛指的位置。
        """
        from PySide6.QtGui import QCursor
        from PySide6.QtWidgets import QApplication

        if active:
            if self._format_painter_cursor_active:
                return
            from app.views.widgets.frameless_dialog import load_icon

            color = ThemeManager.instance().current().text_primary
            pixmap = load_icon("paintbrush", color=color, size=24).pixmap(24, 24)
            self._format_painter_cursor_active = True
            QApplication.setOverrideCursor(QCursor(pixmap, 6, 16))
        else:
            if not self._format_painter_cursor_active:
                return
            self._format_painter_cursor_active = False
            QApplication.restoreOverrideCursor()

    def _cancel_format_painter(self) -> None:
        if not self._format_painter_active and self._format_painter_source is None:
            return
        self._format_painter_timer.stop()
        self._format_painter_active = False
        self._format_painter_source = None
        self._set_format_painter_cursor(False)
        self.format_painter_changed.emit(False)
        bus().status_message.emit("", 0)

    def _schedule_format_painter(self) -> None:
        """选中变化时的格式刷调度（防抖）：以**最后一次选中**为准，一次刷完。

        拖选 / Ctrl·Shift 多选的选中是逐步发生的（每次都会触发选中事件），
        不能在第一个事件就生效退出；这里在选中包含样板以外的构件时启动
        短防抖定时器，选中继续变化就重置，停顿片刻后整体生效一次。
        只选中样板（或没选中构件）时保持待刷并撤销未生效的定时。
        """
        if not self._format_painter_active:
            return
        source_id = self._format_painter_source
        if any(element_id != source_id for element_id in self._selected_element_ids()):
            self._format_painter_timer.start()
        else:
            self._format_painter_timer.stop()

    def _flush_format_painter(self) -> None:
        """防抖到点：把样板构件的四项原则刷到当前选中的构件上，然后自动退出。"""
        if not self._format_painter_active:
            return
        source_id = self._format_painter_source
        # 先退出再刷：update_element 触发表格重载，重载路径不得再进入格式刷调度
        self._format_painter_active = False
        self._format_painter_source = None
        self._set_format_painter_cursor(False)
        self.format_painter_changed.emit(False)
        from app.core.models.models import LR_PE_TEXT
        from app.viewmodels.unit_vm import _element, update_element

        source = _element(source_id)
        if source is None:
            bus().status_message.emit("格式刷：样板构件已不存在，已退出。", 1000)
            return
        # 左右分设样板：把分设格式（占位 + 左右原则 + 支撑勾选）整体复制，
        # 而不是退化成单条左原则
        source_lr = source.pe_name == LR_PE_TEXT
        changed = 0
        for element_id in self._selected_element_ids():
            if element_id == source_id:
                continue
            element = _element(element_id)
            if element is None:
                continue
            fields: dict = {}
            if element.group_id is None:  # 合槽子节点的围护由组规则接管
                if source_lr:
                    lr_fields = {
                        "pe_name": LR_PE_TEXT,
                        "pe_left_name": source.pe_left_name or "",
                        "pe_right_name": source.pe_right_name or "",
                        "support_left": bool(source.support_left),
                        "support_right": bool(source.support_right),
                    }
                    if any(getattr(element, key) != value for key, value in lr_fields.items()):
                        fields.update(lr_fields)
                elif source.pe_name and element.pe_name != source.pe_name:
                    fields["pe_name"] = source.pe_name
            if source.pf_name and element.pf_name != source.pf_name:
                fields["pf_name"] = source.pf_name
            if source.pp_name and element.pp_name != source.pp_name:
                fields["pp_name"] = source.pp_name
            if source.pw_name and element.pw_name != source.pw_name:
                fields["pw_name"] = source.pw_name
            if not fields:
                continue
            update_element(element_id, **fields)
            changed += 1
        if changed:
            bus().status_message.emit(
                f"格式刷：已同步 {changed} 条构件的原则，已自动退出格式刷。", 1000
            )
        else:
            bus().status_message.emit("格式刷：目标与样板原则一致，已退出。", 1000)

    def _show_group_detail(self, group_id: int) -> None:
        """合槽父行选中：明细占位 + 成员合计工程量 + 整槽断面图。"""
        from app.core.models import base as orm
        from app.core.models.models import TrenchGroup

        self._multi_detail = True
        self._vm.clear_detail()  # 父行没有构件明细，别让后续重载补发上一个构件的内容
        self._current_detail_id = None
        group = orm.session().get(TrenchGroup, group_id)
        self._current_group_id = group_id if group is not None else None
        self._group_member_ids = (
            [member.id for member in sorted(group.members, key=lambda item: (item.order_no, item.id))]
            if group is not None
            else []
        )
        self._update_pipe_buttons(None)
        self._fill_multi_placeholders()
        self._section_view.set_group(group_id)
        self._fill_quantities()
        bus().ai_context_changed.emit({"element_id": None, "element_name": ""})

    def _show_single_detail(self, element_id: int) -> None:
        self._multi_detail = False
        self._current_detail_id = element_id
        self._current_group_id = None
        self._group_member_ids = []
        # load_detail 会同步触发 _on_detail_loaded，那里已经刷新断面；
        # 这里不再重复 build 一次断面图。
        self._vm.load_detail(element_id)
        self._fill_quantities()
        from app.viewmodels.unit_vm import _element

        element = _element(element_id)
        bus().ai_context_changed.emit(
            {
                "element_id": element_id,
                "element_name": element.name if element is not None else "",
            }
        )

    def _refresh_section_for(self, element_id: int | None) -> None:
        """断面图跟随选中构件：合槽成员也画整个合槽断面。

        选中的是合槽组成员时看的是整槽全景（与选中父行一致），普通构件
        才画自己的单管断面。
        """
        from app.viewmodels.unit_vm import _element

        # VM 空明细的哨兵是 0（load_unit(None) 发 detail_loaded(0, [], [], [])），
        # 不是 None：不归一成 None，set_element(0) 会跳过空态短路直接查工作库，
        # 启动时（还没打开工程）就抛 NoProjectOpenError
        element_id = element_id or None
        if element_id is None:
            self._section_view.set_element(None)
            return
        element = _element(element_id)
        if element is None:
            # 工程已关闭 / 构件已删除：延迟到达的 detail_loaded 带着旧 id，
            # 不能把它继续传给 _build_scene（会直接查工作库并抛异常）。
            self._section_view.set_element(None)
            return
        if element.group_id is not None:
            self._section_view.set_group(element.group_id)
        else:
            self._section_view.set_element(element_id)

    def _show_multi_detail(self) -> None:
        self._multi_detail = True
        self._vm.clear_detail()  # 多选没有单一构件明细（同上）
        self._current_detail_id = None
        self._current_group_id = None
        self._group_member_ids = []
        # 多选显示占位行：增删没有明确目标构件，按钮一律禁用
        self._update_pipe_buttons(None)
        self._fill_multi_placeholders()
        self._section_view.show_multi()
        self._fill_quantities()
        bus().ai_context_changed.emit({"element_id": None, "element_name": ""})

    def _fill_multi_placeholders(self) -> None:
        """管材 / 构件参数 / 工程量三张表显示居中的“*多种…”占位行。"""
        # 多选下增删没有明确目标行：行尾「-」全部销毁，按钮列整列隐藏
        # （参数表没有按钮列，无需处理）
        self._pipe_buttons.clear_row_buttons()
        self._qty_buttons.clear_row_buttons()
        self._qty_buttons.set_visible(False)
        # 多选恢复显示工程量表（非构筑物选中态把它换成了空面板提示）
        self._qty_table.setVisible(True)
        self._qty_placeholder.setVisible(False)
        _clear_cell_widgets(self._pipe_table)  # 旧类别下拉显式销毁，避免残留叠加
        _clear_cell_widgets(self._lr_table)
        self._lr_table.setRowCount(0)
        self._lr_table.setVisible(False)
        self._lr_placeholder.setVisible(True)
        _clear_cell_widgets(self._distance_table)
        self._distance_table.setRowCount(0)
        self._distance_table.setVisible(False)
        self._distance_placeholder.setVisible(True)
        for table, text in (
            (self._pipe_table, "*多种管材"),
            (self._param_table, "*多种参数"),
            (self._qty_table, "*多种工程量"),
        ):
            table.clearSpans()
            table.setRowCount(1)
            placeholder = QTableWidgetItem(text)
            placeholder.setFlags(Qt.ItemFlag.ItemIsEnabled)
            placeholder.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            placeholder.setForeground(QBrush(_secondary_color()))
            table.setItem(0, 0, placeholder)
            table.setSpan(0, 0, 1, table.columnCount())

    def _clear_detail(self) -> None:
        """主表格没有选中行（表格空 / 撤销回到没有构件的状态）：清空明细面板。

        此前无选中时各路径直接返回，管材 / 构件参数表会残留上一个构件的
        内容——撤销 / 重做到某单位工程没有构件的状态时，下方面板显示的
        还是撤销前的过期参数。工程量与断面图随之清空，多原则页签、AI
        上下文一并复位。
        """
        self._multi_detail = False
        self._vm.clear_detail()  # 无选中构件：清掉明细目标，避免重载补发过期明细
        self._current_detail_id = None
        self._current_group_id = None
        self._group_member_ids = []
        self._pipe_buttons.clear_row_buttons()
        self._pipe_buttons.set_visible(False)
        _clear_cell_widgets(self._pipe_table)  # 旧类别下拉显式销毁，避免残留叠加
        self._pipe_table.setRowCount(0)
        self._param_table.clearSpans()
        # 候选参数列是按上一个构件动态追加的，一并撤掉（回到三列基础布局）
        self._param_table.setColumnCount(len(_PARAM_HEADERS))
        self._param_table.setHorizontalHeaderLabels(list(_PARAM_HEADERS))
        self._param_table.setRowCount(0)
        self._qty_buttons.clear_row_buttons()
        self._qty_buttons.set_visible(False)
        self._qty_table.clearSpans()
        self._qty_table.setRowCount(0)
        self._qty_table.setVisible(False)
        self._qty_placeholder.setVisible(True)
        _clear_cell_widgets(self._lr_table)
        self._lr_table.setRowCount(0)
        self._lr_table.setVisible(False)
        self._lr_placeholder.setVisible(True)
        _clear_cell_widgets(self._distance_table)
        self._distance_table.setRowCount(0)
        self._distance_table.setVisible(False)
        self._distance_placeholder.setVisible(True)
        self._section_view.set_element(None)
        self._fill_quantities()
        bus().ai_context_changed.emit({"element_id": None, "element_name": ""})

    def _current_element_id(self) -> int | None:
        return self._element_id_at(self._element_table.currentRow())

    def _element_id_at(self, row: int) -> int | None:
        item = self._element_table.item(row, _COL_NAME) if row >= 0 else None
        if item is None:
            return None
        data = item.data(_ELEMENT_ROLE)
        if isinstance(data, tuple):
            return None  # 合槽父节点行（不是构件）
        return data

    def _group_id_at(self, row: int) -> int | None:
        """该行若是合槽父节点行，返回组 id；否则 None。"""
        item = self._element_table.item(row, _COL_NAME) if row >= 0 else None
        if item is None:
            return None
        data = item.data(_ELEMENT_ROLE)
        if isinstance(data, tuple) and data[0] == _GROUP_ROLE_TAG:
            return int(data[1])
        return None

    def _row_of_element(self, element_id: int) -> int | None:
        """按构件 id 反查主表格行号（局部刷新用）；不在表上返回 None。"""
        if element_id is None:
            return None
        for row in range(self._element_table.rowCount()):
            if self._element_id_at(row) == element_id:
                return row
        return None

    def _row_of_group(self, group_id: int) -> int | None:
        """按合槽组 id 反查父节点行号（局部刷新用）；不在表上返回 None。"""
        if group_id is None:
            return None
        for row in range(self._element_table.rowCount()):
            if self._group_id_at(row) == group_id:
                return row
        return None

    def _insertion_target(self) -> tuple[int | None, int | None]:
        """粘贴 / 构件库双击共用的落点，返回 (目标合槽组 id, 锚点构件 id)。

        * 选中合槽成员 → (组 id, 所选成员 id)：新条目作为该组成员插到所选
          成员之后（粘贴多条时依次排在其后）；
        * 其余情况 → (None, anchor)：anchor 是"新条目插到它之前"的构件 id——
          选中普通构件 = 它之后的第一条构件；选中合槽父行 = 整组之后的第一条
          构件（新条目不插进组内、也不替换父行）；没有选中条目 = None，追加末尾。
        """
        from app.viewmodels.unit_vm import element_id_after_element, element_id_after_group

        target_group = self._paste_target_group()
        if target_group is not None:
            return target_group, self._current_element_id()
        anchor = None  # None = 追加末尾（无选中条目时的兜底）
        current_element = self._current_element_id()
        if current_element is not None:
            anchor = element_id_after_element(current_element)
        else:
            selected_group = self._selected_group_row_id()
            if selected_group is not None:
                anchor = element_id_after_group(selected_group)
        return None, anchor

    def _restore_current_element(
        self, element_id: int | None, column: int, group_id: int | None = None
    ) -> None:
        """重建表格后恢复选中行；本来没有选中就选第一行，让明细区直接可用。

        ``group_id`` 用于恢复合槽父行的选中：父行不是构件（``_element_id_at``
        恒为 None），只按构件 id 恢复会让编辑父节点后选中跳到第 0 行。
        """
        if self._element_table.rowCount() == 0:
            return
        if element_id is None and group_id is None:
            _select_row(self._element_table, 0, max(0, column))
            return
        for row in range(self._element_table.rowCount()):
            if element_id is not None:
                if self._element_id_at(row) == element_id:
                    _select_row(self._element_table, row, max(0, column))
                    return
            elif self._group_id_at(row) == group_id:
                _select_row(self._element_table, row, max(0, column))
                return
        _select_row(self._element_table, 0, max(0, column))

    def refresh(self) -> None:
        """重新加载当前单位工程（主题切换、树结构变化时用）。"""
        if self._unit_id is not None:
            self._vm.load_unit(self._unit_id)

    def refresh_depth_amount_display(self) -> None:
        """视图菜单切换埋深 / 数量列显示口径（算式原文 ↔ 计算结果）后重算显示覆盖。

        只动这两列的 ``_EXPRESSION_DISPLAY_ROLE``（tooltip / 前景色不变），
        按行缓存重算——合槽父行只有数量列挂了覆盖（父行埋深恒 "-"，其
        tooltip / 灰字是 ``_fill_group_row`` 单独设的，不能重算成警示色）。
        """
        for index, row in enumerate(self._rows_cache):
            if isinstance(row, GroupRow):
                item = self._element_table.item(index, _COL_AMOUNT)
                if item is not None:
                    _apply_expression_hint(item, row.amount, row.amount_error, display_result=True)
                continue
            depth_item = self._element_table.item(index, _COL_DEPTH)
            if depth_item is not None:
                _apply_expression_hint(depth_item, row.depth, row.depth_error, display_result=True)
            amount_item = self._element_table.item(index, _COL_AMOUNT)
            if amount_item is not None:
                _apply_expression_hint(amount_item, row.amount, row.amount_error, display_result=True)

    def ui_state(self) -> dict:
        """撤销快照携带的工作台状态：主表格焦点/滚动 + 明细与工程量页签。

        与项目树一样按位置记录——撤销恢复会重建工作库，构件 id 全部改变，
        只有行序跨快照稳定（brackets2 快照携带焦点单元格/滚动位置同款）。
        """
        table = self._element_table
        return {
            "cell": (table.currentRow(), table.currentColumn()),
            "scroll": (table.horizontalScrollBar().value(), table.verticalScrollBar().value()),
            "detail_tab": self._detail_tabs.currentIndex(),
            "qty_tab": self._quantity_tabs.currentIndex(),
        }

    def restore_ui_state(self, state) -> None:
        """撤销 / 重做后恢复工作台状态（须在主表格按新数据装填后调用）。

        行号越界（如重做落到内容更少的快照）时收敛到相邻行；-1 表示快照
        里本来就没有选中，保持不选中。
        """
        if not isinstance(state, dict) or self._unit_id is None:
            return
        index = state.get("detail_tab")
        if isinstance(index, int) and 0 <= index < self._detail_tabs.count():
            self._detail_tabs.setCurrentIndex(index)
        index = state.get("qty_tab")
        if isinstance(index, int) and 0 <= index < self._quantity_tabs.count():
            self._quantity_tabs.setCurrentIndex(index)
        table = self._element_table
        cell = state.get("cell")
        if isinstance(cell, (tuple, list)) and len(cell) == 2 and table.rowCount() > 0:
            try:
                row, column = int(cell[0]), int(cell[1])
            except (TypeError, ValueError):
                return
            if row < 0 or column < 0:
                return  # 快照记录的就是"无选中"
            row = min(row, table.rowCount() - 1)
            column = min(column, table.columnCount() - 1)
            _select_row(table, row, column)
        scroll = state.get("scroll")
        if isinstance(scroll, (tuple, list)) and len(scroll) == 2:
            try:
                table.horizontalScrollBar().setValue(int(scroll[0]))
                table.verticalScrollBar().setValue(int(scroll[1]))
            except (TypeError, ValueError):
                pass

    def mark_ids_stale(self) -> None:
        """撤销 / 重做重建工作库后调用：表格行上的构件 id 已全部失效。

        重建后的库按位置重新编号，旧 id 要么缺失、要么撞到别的构件；
        随后的重载不再按 id 恢复选中（选中由撤销快照按行号恢复）。
        """
        self._ids_stale = True

    def _delete_element(self) -> None:
        element_id = self._current_element_id()
        if element_id is None:
            return
        answer = FramelessMessageBox.question(
            self,
            "删除确认",
            "确定删除该构件条目及其管材、参数？",
            FramelessMessageBox.StandardButton.Yes | FramelessMessageBox.StandardButton.No,
            FramelessMessageBox.StandardButton.No,
        )
        if answer == FramelessMessageBox.StandardButton.Yes:
            self._vm.remove_element(element_id)

    def _move_element(self, delta: int) -> None:
        element_id = self._current_element_id()
        if element_id is not None:
            self._vm.move_element(element_id, delta)

    def _insert_empty_row(self) -> None:
        """主表格插入空行（右键「插入空行」/ Insert 键）：附属构筑物占位构件。

        落点跟随当前选中行（与粘贴同口径）：选中普通构件 → 插到它之后；
        选中合槽（成员或父行）→ 插到整组之后——空行不进组，组员必须连续；
        没有选中条目 → 追加末尾。插入后选中新行（_pending_select_id）。
        """
        if self._unit_id is None:
            bus().status_message.emit("请先选中单位工程，再插入空行。", 4000)
            return
        from app.viewmodels.unit_vm import element_id_after_group, insert_empty_row

        target_group, anchor = self._insertion_target()
        if target_group is not None:
            anchor = element_id_after_group(target_group)
        element = insert_empty_row(self._unit_id, anchor)
        if element is None:
            bus().status_message.emit("插入空行失败：单位工程不存在。", 5000)

    # ------------------------------------------------------------------ 主表格快捷键 / 右键菜单（复刻旧版 dGVmain_KeyUp / CMSmain）
    def eventFilter(self, source, event) -> bool:  # noqa: N802
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent, QKeySequence

        if source is self._element_table and event.type() == QEvent.Type.KeyPress:
            assert isinstance(event, QKeyEvent)
            if event.key() == Qt.Key.Key_Delete:
                self._delete_selected_elements()
                return True
            if event.key() == Qt.Key.Key_Insert:
                # Insert 键：在当前行后插入空行（附属构筑物占位构件）
                self._insert_empty_row()
                return True
            # 复制 / 剪切 / 粘贴（brackets 同款：Ctrl+C/X/V，剪贴板内容可跨文件）
            if event.matches(QKeySequence.StandardKey.Copy):
                self._copy_elements()
                return True
            if event.matches(QKeySequence.StandardKey.Cut):
                self._cut_elements()
                return True
            if event.matches(QKeySequence.StandardKey.Paste):
                self._paste_elements()
                return True
            if event.key() == Qt.Key.Key_Escape and self._format_painter_active:
                self._cancel_format_painter()
                return True
        return super().eventFilter(source, event)

    def _selected_element_ids(self) -> list[int]:
        """选中行对应的构件 id（多选，按行号升序）。"""
        rows = sorted({index.row() for index in self._element_table.selectedIndexes()})
        return [element_id for element_id in (self._element_id_at(row) for row in rows) if element_id]

    def _delete_selected_elements(self) -> None:
        """Delete 键：删除选中行（与原版一致，不经确认）。

        合槽父节点行的删除语义 = 父节点连同全部子节点一并删除；只想删父节点
        而保留子节点时用右键「解散合槽」。
        """
        from app.viewmodels.unit_vm import delete_trench_group

        # 先把选中行快照成 id：删除会经 unit_changed 触发整表重载，行号随即失效
        rows = sorted({index.row() for index in self._element_table.selectedIndexes()})
        group_ids = [group_id for row in rows if (group_id := self._group_id_at(row)) is not None]
        element_ids = [element_id for row in rows if (element_id := self._element_id_at(row)) is not None]
        for group_id in group_ids:
            self._collapsed_group_ids.discard(group_id)
            delete_trench_group(group_id)
        for element_id in element_ids:
            self._vm.remove_element(element_id)

    def _selected_group_row_id(self) -> int | None:
        """选中行里的合槽父节点组 id（单选父行时用）。"""
        return self._group_id_at(self._element_table.currentRow())

    def _on_element_context_menu(self, position) -> None:
        menu = self._build_element_context_menu()
        menu.exec(self._element_table.viewport().mapToGlobal(position))

    def _build_element_context_menu(self):
        """构建主表格右键菜单（不弹出；弹出在 :meth:`_on_element_context_menu`）。"""
        from PySide6.QtWidgets import QMenu

        menu = QMenu(self)
        menu.addAction("插入空行\tInsert", self._insert_empty_row)
        menu.addAction("删除选中构件", self._delete_selected_elements)
        menu.addSeparator()
        # 快捷键提示写进文案（\t 后段由样式渲染成右侧的快捷键列）。
        # 不用 setShortcut 真注册：每次右键都会新建一个挂在面板上的菜单，
        # 关闭后 C++ 对象仍随父控件存活，真注册会让历史菜单的快捷键一直有效
        menu.addAction("复制\tCtrl+C", self._copy_elements)
        menu.addAction("剪切\tCtrl+X", self._cut_elements)
        paste = menu.addAction("粘贴\tCtrl+V", self._paste_elements)
        from PySide6.QtWidgets import QApplication

        from app.services import element_clipboard

        # 构件快照优先（Ctrl+C 复制过构件）；否则外部表格文字也能贴
        # （来源列识别建构件、埋深 / 数量列批量填充，见 _paste_text）
        paste.setEnabled(
            element_clipboard.has_payload() or bool(QApplication.clipboard().text())
        )
        # 批量设置原则：仅多选（≥2 条）出现——单条构件直接改表格里的原则下拉框
        if len(self._selected_element_ids()) >= 2:
            menu.addSeparator()
            for title, names, field in (
                ("选择沟槽围护原则", project_io.enclosure_names(), "pe_name"),
                ("选择地基处理原则", project_io.foundation_names(), "pf_name"),
                ("选择挖填降水原则", project_io.precipitation_names(), "pp_name"),
                ("选择工作面宽原则", project_io.width_names(), "pw_name"),
            ):
                submenu = menu.addMenu(title)
                for name in names:
                    submenu.addAction(
                        name,
                        lambda name=name, field=field: self._apply_to_selected(field, name),
                    )
        # ---- 合槽编组（v3）：只显示当前有效的条目，整段共用一个分隔组 ----
        state = self.group_menu_state()
        show_create = state["can_group"]
        show_dissolve = state["can_dissolve"]
        show_member = state["member_id"] is not None
        groups: list = []
        if state["can_join"]:
            from app.core.models import base as orm
            from app.core.models.models import TrenchGroup
            from sqlalchemy import select

            groups = list(orm.session().scalars(select(TrenchGroup).order_by(TrenchGroup.id)))
        show_join = state["can_join"] and bool(groups)
        if show_create or show_dissolve or show_member or show_join:
            menu.addSeparator()
            if show_create:
                group_action = menu.addAction("合槽编组", self.create_group_from_selection)
                group_action.setToolTip(
                    "多选构件后编组：成员转为左右分设，上下顺序 = 沟槽从左到右；"
                    "约束不满足时状态栏提示原因。"
                )
            if show_join:
                join_menu = menu.addMenu("加入合槽…")
                for group in groups:
                    join_menu.addAction(
                        group.name,
                        lambda group_id=group.id: self.join_group_from_selection(group_id),
                    )
            if show_dissolve:
                menu.addAction("解散合槽", self.dissolve_selected_group)
            if show_member:
                menu.addAction("移出合槽", self.remove_selected_from_group)
                menu.addAction(
                    "组内左移（上移）", lambda: self.move_selected_in_group(-1)
                )
                menu.addAction(
                    "组内右移（下移）", lambda: self.move_selected_in_group(1)
                )
        return menu

    def _current_element_row(self):
        """当前选中行的 ElementRow（父行 / 空表返回 None）。"""
        element_id = self._current_element_id()
        if element_id is None:
            return None
        for row in self._rows_cache:
            if isinstance(row, ElementRow) and row.id == element_id:
                return row
        return None

    def _copy_elements(self, *, cut: bool = False) -> None:
        """复制选中行到构件剪贴板（系统剪贴板，跨文件/跨工程可用）。

        选中合槽父行时整组复制；只选中部分成员（没选父行）时按独立构件
        复制（还原为普通单原则）。剪切 = 复制 + 删除原条目。
        """
        from app.services import element_clipboard
        from app.viewmodels.unit_vm import element_copy_snapshot, group_snapshot

        rows = sorted({index.row() for index in self._element_table.selectedIndexes()})
        items: list[dict] = []
        seen_groups: set[int] = set()
        element_ids: list[int] = []
        group_ids: list[int] = []
        for row in rows:
            group_id = self._group_id_at(row)
            if group_id is not None:
                if group_id in seen_groups:
                    continue
                seen_groups.add(group_id)
                data = group_snapshot(group_id)
                if data is not None:
                    items.append({"type": "group", "data": data})
                    group_ids.append(group_id)
                continue
            element_id = self._element_id_at(row)
            if element_id is None:
                continue
            from app.viewmodels.unit_vm import _element

            element = _element(element_id)
            if element is not None and element.group_id is not None:
                if element.group_id in seen_groups:
                    continue  # 整组已随父行复制
            data = element_copy_snapshot(element_id)
            if data is not None:
                items.append({"type": "element", "data": data})
                element_ids.append(element_id)
        if not items:
            return
        element_clipboard.write_items(items)
        if cut:
            from app.viewmodels.unit_vm import delete_trench_group

            for group_id in group_ids:
                self._collapsed_group_ids.discard(group_id)
                delete_trench_group(group_id)
            for element_id in element_ids:
                self._vm.remove_element(element_id)
        verb = "剪切" if cut else "复制"
        bus().status_message.emit(
            f"已{verb} {len(items)} 项到剪贴板（跨项目文件可用）。", 4000
        )

    def _cut_elements(self) -> None:
        self._copy_elements(cut=True)

    # 编辑菜单 / 快捷键入口（主窗体调用）
    def copy_selection(self) -> None:
        self._copy_elements()

    def cut_selection(self) -> None:
        self._cut_elements()

    def paste_selection(self) -> None:
        self._paste_elements()

    # ---- 合槽菜单（右键菜单 / 编辑菜单共用同一口径）----
    def group_menu_state(self) -> dict:
        """合槽相关菜单项的可用态与操作对象。

        右键菜单和菜单栏「编辑」菜单都从这里取状态，避免两处判定漂移。
        """
        ids = self._selected_element_ids()
        element = self._current_element_row()
        group_id = self._selected_group_row_id()
        if group_id is None and element is not None:
            group_id = element.group_id
        member_id = element.id if element is not None and element.group_id is not None else None
        target_id = element.id if element is not None else (ids[0] if ids else None)
        return {
            "can_group": len(ids) >= 2,
            "group_id": group_id,
            "member_id": member_id,
            # 解散只对父行开放：选中子条目时菜单里不出现「解散合槽」
            "can_dissolve": group_id is not None and member_id is None,
            "can_join": group_id is None and target_id is not None,
            "join_target": target_id,
        }

    def create_group_from_selection(self) -> None:
        """多选构件合槽编组（编辑菜单 / 右键菜单）。"""
        self._vm.create_group(self._selected_element_ids())

    def dissolve_selected_group(self) -> None:
        """解散当前选中行所属的合槽组。"""
        group_id = self.group_menu_state()["group_id"]
        if group_id is not None:
            self._vm.dissolve_group(group_id)

    def remove_selected_from_group(self) -> None:
        """把当前选中的合槽成员移出组。"""
        member_id = self.group_menu_state()["member_id"]
        if member_id is not None:
            self._vm.remove_from_group(member_id)

    def move_selected_in_group(self, delta: int) -> None:
        """当前选中的合槽成员组内左移 / 右移。"""
        member_id = self.group_menu_state()["member_id"]
        if member_id is not None:
            self._vm.move_element(member_id, delta)

    def join_group_from_selection(self, group_id: int) -> None:
        """把当前选中的独立构件加入指定合槽组。"""
        target_id = self.group_menu_state()["join_target"]
        if target_id is not None:
            self._vm.add_to_group(target_id, group_id)

    def _paste_target_group(self) -> int | None:
        """粘贴目标合槽组：仅选中组成员时返回其组。

        选中父行不算目标组——父行代表整条合槽，粘贴应落在它与同层级
        相邻构件之间，而不是变成该合槽的子条目。
        """
        element = self._current_element_row()
        if element is not None and element.group_id is not None:
            return element.group_id
        return None

    def _paste_elements(self) -> None:
        """粘贴剪贴板内容：构件快照优先，其次外部表格文本（1.0 口径）。

        剪贴板里有本程序的构件快照（Ctrl+C 复制 / 剪切过构件）→ 按快照粘贴。
        插入点跟随当前选中条目：
        1. 普通构件 → 插到该条目之后；
        2. 合槽父行 → 整组视为一条，插到该组之后（同层级）；
        3. 合槽成员 → 作为该组子构件插到所选成员之后（不追加到组尾）；
        4. 没有选中条目 → 追加到表单末尾。
        粘贴合槽组到合槽内被拒（合槽不允许嵌套）。
        没有快照时按 1.0 ``Paste`` 的文本分支处理外部表格文字（见
        :meth:`_paste_text`）。
        """
        from app.services import element_clipboard

        items = element_clipboard.read_items()
        if not items:
            self._paste_text()
            return
        if self._unit_id is None:
            return
        items = element_clipboard.remap_items(items)
        target_group, anchor = self._insertion_target()
        if target_group is not None:
            if any(item.get("type") == "group" for item in items):
                bus().status_message.emit("合槽不允许嵌套：不能把合槽组粘贴到另一组合槽内。", 5000)
                return
            from app.viewmodels.unit_vm import add_to_group, insert_element_data

            after_element_id = anchor
            pasted = 0
            for item in items:
                element = insert_element_data(self._unit_id, item.get("data") or {}, None)
                if element is None:
                    continue
                ok, error = add_to_group(element.id, target_group, after_element_id)
                if ok:
                    pasted += 1
                    after_element_id = element.id  # 后续条目依次排在其后
                elif error:
                    bus().status_message.emit(error, 5000)
            if pasted:
                bus().status_message.emit(f"已粘贴 {pasted} 条构件到合槽组。", 4000)
            return
        from app.viewmodels.unit_vm import (
            element_id_after_group,
            insert_element_data,
            insert_group_data,
        )

        count = 0
        for item in items:
            if item.get("type") == "group":
                group = insert_group_data(self._unit_id, item.get("data") or {}, anchor)
                if group is not None:
                    count += 1
                    anchor = element_id_after_group(group.id)
            else:
                element = insert_element_data(self._unit_id, item.get("data") or {}, anchor)
                if element is not None:
                    count += 1
        if count:
            bus().status_message.emit(f"已粘贴 {count} 项。", 4000)

    # ------------------------------------------------------------------ 外部表格文本粘贴（1.0 Paste(string) 口径）
    def _paste_text(self) -> None:
        """剪贴板是外部表格文字时的粘贴分派（1.0 ``FormUnit.Paste(string)``）。

        * 当前格在「来源」列 → 整段文字按行识别（管材 / 管径 / 埋深 / 数量），
          从当前行向下整行替换构件行，多出的行在表尾追加（1.0 ``SetmEx`` 口径）；
        * 其他列 → 制表符分列、按行批量写入埋深 / 数量（1.0 普通粘贴只认
          名称 / 埋深 / 数量列，2.0 按需求收窄为埋深 / 数量）；超出的文本行
          丢弃（1.0 到表尾 break 的口径）。
        """
        from PySide6.QtWidgets import QApplication

        text = QApplication.clipboard().text()
        if not text or self._unit_id is None:
            return
        # Excel 写入剪贴板的行分隔是 CRLF，Qt 读出来归一化成 LF：统一按 \n 拆行
        # （1.0 的 WinForms 拿到原始 CRLF 只拆 \r\n；行尾空行剥离 = 去掉末尾一个换行）
        text = text.replace("\r\n", "\n")
        if text.endswith("\n"):
            text = text[:-1]
        table = self._element_table
        start_row = table.currentRow()
        start_column = table.currentColumn()
        if start_column == _COL_SOURCE:
            from app.core.source_recognize import recognize_rows
            from app.viewmodels.unit_vm import paste_source_rows

            rows = recognize_rows(text)
            count = paste_source_rows(self._unit_id, self._element_rows_from(start_row), rows)
            if count:
                bus().status_message.emit(f"已识别剪贴板并写入 {count} 行（来源列）。", 4000)
            return
        updates = self._grid_text_updates(text, start_row, start_column)
        if updates:
            from app.viewmodels.unit_vm import paste_cell_texts

            count = paste_cell_texts(updates)
            bus().status_message.emit(f"已从剪贴板粘贴 {count} 格（埋深 / 数量）。", 4000)
        else:
            bus().status_message.emit(
                "剪贴板文本只能粘贴到「来源」列（识别建构件）或「埋深 / 数量」列。", 5000
            )

    def _element_rows_from(self, start_row: int) -> list[int]:
        """当前行向下依次取到的构件行 id（含当前行）。

        跳过合槽父行（不是构件）与隐藏行（收起的合槽成员不占粘贴行位——用户
        按可见行复制，落到看不见的行上会错位）；没有选中行（start_row < 0）
        返回空列表，识别行全部追加到表尾。
        """
        if start_row < 0:
            return []
        table = self._element_table
        element_ids: list[int] = []
        for row in range(start_row, table.rowCount()):
            if table.isRowHidden(row):
                continue
            element_id = self._element_id_at(row)
            if element_id is not None:
                element_ids.append(element_id)
        return element_ids

    def _grid_text_updates(
        self, text: str, start_row: int, start_column: int
    ) -> list[tuple[int, str, str]]:
        """普通文本粘贴拆格（1.0 普通粘贴分支）：制表符分列，只写埋深 / 数量。

        文本行逐行落到当前行向下的构件行（跳过合槽父行与隐藏行，落点与
        :meth:`_element_rows_from` 同口径）；每行的第 j 格写到
        「当前列 + j」列上，列不在可写集合（埋深 / 数量）时丢弃该格。
        ``text`` 已由 :meth:`_paste_text` 归一化成 \\n 分行。
        """
        if start_row < 0:
            return []
        targets = self._element_rows_from(start_row)
        writable = {_COL_DEPTH: "depth", _COL_AMOUNT: "amount"}
        updates: list[tuple[int, str, str]] = []
        for line_index, line in enumerate(text.split("\n")):
            if line_index >= len(targets):
                break  # 1.0 同款：文本行数超出表尾即停，不追加
            element_id = targets[line_index]
            for cell_index, cell_text in enumerate(line.split("\t")):
                field = writable.get(start_column + cell_index)
                if field is not None:
                    updates.append((element_id, field, cell_text))
        return updates

    def _apply_to_selected(self, field: str, value: str) -> None:
        """把所选原则批量应用到多选构件（右键「选择…原则」菜单）。

        围护原则（pe_name）特殊：合槽子构件强制左右分设，围护由组规则接管，
        改不动 pe_name——跳过并弹窗说明哪些没生效、其余已生效，不再静默无效。
        """
        ids = self._selected_element_ids()
        if not ids:
            return
        if field != "pe_name":
            for element_id in ids:
                self._vm.set_element_field(element_id, field, value)
            return
        from app.viewmodels.unit_vm import _element

        applied = 0
        skipped: list[str] = []
        for element_id in ids:
            element = _element(element_id)
            if element is not None and element.group_id is not None:
                skipped.append(element.name or f"条目{element_id}")
                continue
            self._vm.set_element_field(element_id, field, value)
            applied += 1
        if not skipped:
            return
        names = "、".join(skipped[:6]) + ("…" if len(skipped) > 6 else "")
        if applied:
            message = (
                f"已为 {applied} 条构件应用沟槽围护原则「{value}」。\n\n"
                f"另有 {len(skipped)} 条合槽子构件未应用（{names}）："
                "合槽成员强制左右分设，围护原则由合槽规则统一接管，"
                "请选中成员后在下方面板「围护原则」页签按左右侧设置。"
            )
        else:
            message = (
                f"选中的 {len(skipped)} 条构件均为合槽子构件（{names}），"
                "沟槽围护原则未生效：合槽成员强制左右分设，围护原则由合槽规则统一接管，"
                "请选中成员后在下方面板「围护原则」页签按左右侧设置。"
            )
        FramelessMessageBox.information(self, "围护原则", message)

    # ------------------------------------------------------------------ 构件库插入（原版 FormMdi 构件库双击）
    def insert_template(self, template) -> None:
        """把构件库模板插入当前单位工程主表格，并选中新条目。

        插入点与粘贴构件完全同口径（``_insertion_target``）：选中合槽成员时
        作为该组成员插到所选成员之后；选中普通构件时插到它之后；选中合槽
        父行时插到整组之后（同层级）；没有选中条目时追加末尾。
        """
        if self._unit_id is None:
            bus().status_message.emit("请先选中单位工程，再从构件库插入。", 4000)
            return
        from app.viewmodels.unit_vm import add_to_group, insert_element_template

        # 表格刷新经 unit_changed → QTimer.singleShot(0) 延后，此处只记下新 id，
        # 由 _on_unit_loaded 在重载落地后选中新行
        target_group, anchor = self._insertion_target()
        if target_group is not None:
            # 先追加末尾再入组（与粘贴进合槽同一条路径）：入组会重排 order_no
            element = insert_element_template(self._unit_id, template, None)
            if element is not None:
                ok, error = add_to_group(element.id, target_group, anchor)
                if not ok:
                    if error:
                        bus().status_message.emit(error, 5000)
                    return  # 入组失败：新条目留在表尾，不算插入成功
        else:
            element = insert_element_template(self._unit_id, template, anchor)
        if element is not None:
            self._pending_select_id = element.id

    # ------------------------------------------------------------------ 明细
    def _on_detail_loaded(
        self,
        element_id: int,
        pipes: list[PipeRow],
        params: list[ParamRow],
        quantities: list[QuantityRow],
        legacy_meta: str = "",
    ) -> None:
        if self._multi_detail:
            return  # 多选模式显示占位行，不显示具体条目
        if not project_io.is_open():
            # 工程已关闭：忽略延迟到达的明细信号（旧 id 已不可查）
            return
        # 1.0 迁移留档页：legacy_meta 非空才显示（普通 2.0 工程不出现空页）
        meta_index = self._detail_tabs.indexOf(self._meta_view)
        self._meta_view.setPlainText(legacy_meta)
        self._detail_tabs.setTabVisible(meta_index, bool(legacy_meta))
        from app.viewmodels.unit_vm import (
            _element,
            auto_atlas_params,
            selected_candidate_combo,
        )

        self._loading = True
        try:
            element = _element(element_id)
            # 管材增删入口随类别显隐（直埋/非开挖一条、构筑物无管材时不显示）
            pipe_editable = self._update_pipe_buttons(element)
            # 管材表：只显示 DN；外径 / 内径 / 壁厚在构件参数页（合成 oD/iD 行）
            self._pipe_buttons.clear_row_buttons()  # 旧的行尾「-」按钮显式销毁
            self._pipe_table.clearSpans()
            # 旧类别下拉显式销毁（PySide6 下 setCellWidget 只隐藏不删除，
            # 行数变少时旧控件会残留叠加）
            _clear_cell_widgets(self._pipe_table)
            self._pipe_table.setRowCount(len(pipes))
            for index, pipe in enumerate(pipes):
                mat_item = QTableWidgetItem(pipe.mat)
                mat_item.setData(_PIPE_ROLE, pipe.id)
                mat_item.setToolTip("管材（材质文字）：只用于规格与设备材料表，不参与计算。")
                self._pipe_table.setItem(index, _PIPE_COL_MAT, mat_item)
                # 管材表只显示公称直径 DN；外径 / 内径 / 壁厚在「构件参数」页编辑
                dn_item = QTableWidgetItem(str(pipe.dn))
                dn_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                dn_item.setToolTip(
                    "公称直径 DN：名义规格，只用于显示与图集查找，不参与几何计算。"
                )
                self._pipe_table.setItem(index, _PIPE_COL_DN, dn_item)
                content_item = QTableWidgetItem(pipe.content)
                content_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._pipe_table.setItem(index, _PIPE_COL_CONTENT, content_item)
                # 类别列：内嵌下拉框（与主表格原则列同款，单击即开）；库外值
                # 保留显示，避免被兜底覆盖后看不出原值
                cat_combo = QComboBox()
                cat_combo.addItems(list(PIPE_CATEGORIES))
                if pipe.cat and pipe.cat not in PIPE_CATEGORIES:
                    cat_combo.addItem(pipe.cat)
                cat_combo.setCurrentText(pipe.cat)
                cat_combo.setToolTip(
                    "类别（计算唯一依据）：决定面宽表行、图集分流、断面图是否砼基础、"
                    "包封砼扣管位取壁厚。默认由构件库快照写入，可改。"
                )
                cat_combo.currentTextChanged.connect(
                    lambda text, pipe_id=pipe.id: self._vm.set_pipe_field(pipe_id, "cat", text)
                )
                self._pipe_table.setCellWidget(index, _PIPE_COL_CAT, cat_combo)
                if pipe_editable:
                    # 行尾「-」删行按钮：与条目行对齐，一行一个（无行即无按钮）
                    self._pipe_buttons.add_row_button(index)

            # 参数表：直埋构件且有候选时，"参数值"右侧追加候选参数列
            # （混凝土管 8 列 / 其他管材 4 列）；此时参数值列锁定（自动从
            # 候选里选），候选列可编辑。其他构件维持三列、值可编辑。
            show_candidates = (
                element is not None
                and element.category == CATEGORY_BURIED
                and bool(element.atlas_candidates)
            )
            first_pipe = element.pipes[0] if (element is not None and element.pipes) else None
            self._candidate_columns = list(
                columns_for(
                    _pipe_is_concrete(
                        first_pipe.cat if first_pipe else "",
                        mat=first_pipe.mat if first_pipe else "",
                    )
                )
                if show_candidates
                else ()
            )
            headers = list(_PARAM_HEADERS) + [c.label for c in self._candidate_columns]
            self._param_table.clearSpans()
            self._param_table.setColumnCount(len(headers))
            self._param_table.setHorizontalHeaderLabels(headers)
            # 候选列宽统一取最宽一列（180°）的列头定宽：所有图籍参数列等宽
            candidate_width = max(
                (
                    header_fit_width(self._param_table, column.label)
                    for column in self._candidate_columns
                ),
                default=0,
            )
            for offset in range(len(self._candidate_columns)):
                self._param_table.setColumnWidth(
                    len(_PARAM_HEADERS) + offset, candidate_width
                )
            self._param_table.setRowCount(len(params))
            auto_params = auto_atlas_params(element) if element is not None else {}
            # 当前匹配到的候选组合（键 + 层级）：那一列的格子用浅底色标出来，
            # 跨组借值时换警示浅色，让"这格不是本组的数"一眼可见。
            selected_key, selected_level = (
                selected_candidate_combo(element_id) if show_candidates else (None, None)
            )
            selected_column = next(
                (c for c in self._candidate_columns if c.key == selected_key), None
            )
            level_label = MATCH_LEVEL_LABELS.get(selected_level or "", "")
            for index, param in enumerate(params):
                key_item = QTableWidgetItem(param.key)
                key_item.setData(_PARAM_ROLE, param.id)
                unit_item = QTableWidgetItem(param.unit)
                unit_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                value_item = QTableWidgetItem(param.value)
                if param.pipe_field:
                    # 合成直径行：参数值可编辑，直接写首根管的 oD / iD
                    value_item.setData(
                        _PIPE_DIAMETER_ROLE, (param.pipe_id, param.pipe_field)
                    )
                    value_item.setToolTip(
                        "管道外径 oD / 内径 iD（mm）：改任意一个，另一个按当前壁厚联动；"
                        "壁厚在下一行「管道壁厚」修改，默认联动外径。"
                    )
                elif (
                    param.lock_name
                    and not param.value.strip()
                    and param.unit == "mm"
                    and param.key in auto_params
                ):
                    auto_value = auto_params[param.key]
                    value_item = QTableWidgetItem(format_number(auto_value))
                    value_item.setForeground(QBrush(_secondary_color()))
                    value_item.setToolTip(
                        f"参数值：空 = 自动按图集（图集值 {format_number(auto_value)}）。"
                    )
                value_locked = (
                    bool(show_candidates)
                    and param.key in _CANDIDATE_FIELD_BY_PARAM
                    and not param.pipe_field
                )
                if param.lock_name or param.pipe_field:
                    key_item.setFlags(key_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    unit_item.setFlags(unit_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if value_locked:
                    value_item.setFlags(value_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    if selected_column is None:
                        value_tip = (
                            "没有可用的候选参数（四级匹配都没命中）→ 参数值留空，"
                            "计算按图集自动查表。"
                        )
                    else:
                        value_tip = (
                            f"参数值 = 当前匹配的候选「{selected_column.label}」"
                            f"（{level_label}），改候选列即可生效。"
                        )
                        if is_cross_group(selected_level):
                            value_tip += (
                                "本组没有可用数据，借用了另一组（砼基础 ↔ 非砼基础）"
                                "的角度对应值。"
                            )
                    value_item.setToolTip(value_tip)
                self._param_table.setItem(index, 0, key_item)
                self._param_table.setItem(index, 1, unit_item)
                # 除参数名列外全部居中（单位 / 值 / 图籍参数列）
                value_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._param_table.setItem(index, 2, value_item)
                if show_candidates:
                    candidate_field = _CANDIDATE_FIELD_BY_PARAM.get(param.key)
                    for offset, column in enumerate(self._candidate_columns):
                        entry = param.candidates.get(column.key)
                        if param.pipe_field:
                            # 外径 / 内径不是按基础角度变化的量：候选列一律 “-” 且锁定
                            cell = QTableWidgetItem("-")
                            cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                            cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                            cell.setToolTip(
                                "管道外径 / 内径与基础角度无关，不参与候选参数。"
                            )
                        elif candidate_field is None:
                            cell = QTableWidgetItem("")
                            cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                        elif entry is None:
                            # 图集没这组数据（如 dn<600 的砂基础 90°）：留空格但
                            # 允许手填，填了就建一行候选（见 set_atlas_candidate_value）
                            cell = QTableWidgetItem("")
                            cell.setData(
                                _CANDIDATE_NEW_ROLE,
                                (element_id, column.key, candidate_field),
                            )
                            cell.setToolTip(
                                f"图集没有这一组（{column.label}）的数据，可直接填；"
                                f"填了就作为该组的候选值参与自动匹配。{column.tooltip}"
                            )
                        else:
                            cid, raw_value = entry
                            cell = QTableWidgetItem(
                                "" if raw_value is None else format_number(raw_value)
                            )
                            cell.setData(_CANDIDATE_ROLE, (cid, candidate_field))
                            if column.key == selected_key:
                                cell.setData(
                                    _MATCH_BG_ROLE,
                                    _MATCH_BG_CROSS
                                    if is_cross_group(selected_level)
                                    else _MATCH_BG_SAME,
                                )
                                cell.setToolTip(
                                    f"当前选中（{level_label}）：参数值取这一列。{column.tooltip}"
                                )
                            else:
                                cell.setToolTip(column.tooltip)
                        # 图籍参数列统一铺灰底（当前匹配列的标记色在上面已覆盖）；
                        # 内容与表头一样居中显示
                        cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                        if cell.data(_MATCH_BG_ROLE) is None:
                            cell.setData(_MATCH_BG_ROLE, _MATCH_BG_GRAY)
                        self._param_table.setItem(index, len(_PARAM_HEADERS) + offset, cell)

            # 工程量表：仅附属构筑物可录入；其它类别显示占位说明，
            # 按钮列（+ 表头格 + 行尾「-」）只在构筑物下显示
            self._qty_table.clearSpans()
            is_structure = element is not None and element.category == CATEGORY_STRUCTURE
            self._qty_buttons.set_visible(is_structure)
            self._qty_buttons.clear_row_buttons()
            # 非附属构筑物不显示表格，空面板居中提示（多原则 Tab 同款）
            self._qty_table.setVisible(is_structure)
            self._qty_placeholder.setVisible(not is_structure)
            if is_structure:
                self._qty_table.setRowCount(len(quantities))
                for index, quantity in enumerate(quantities):
                    category_item = QTableWidgetItem(quantity.category)
                    category_item.setData(_QTY_ROLE, quantity.id)
                    # 1.0 迁移行：三列按 1.0 规则显示，旧键原文放 tooltip
                    if quantity.raw_key:
                        category_item.setToolTip(f"旧版工程量键：{quantity.raw_key}")
                    self._qty_table.setItem(index, 0, category_item)
                    self._qty_table.setItem(index, 1, QTableWidgetItem(quantity.item))
                    # 单位 / 含量列内容居中（数值口径列与主表格埋深 / 数量同款）
                    unit_item = QTableWidgetItem(quantity.unit)
                    unit_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self._qty_table.setItem(index, 2, unit_item)
                    value_item = QTableWidgetItem(quantity.value)
                    value_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self._qty_table.setItem(index, 3, value_item)
                    self._qty_buttons.add_row_button(index)
            else:
                self._qty_table.setRowCount(0)

            # 「围护原则」tab：左右分设构件显示四行设置，其余显示占位说明；
            # 「工作面宽」tab：合槽子构件显示工作面宽与中心距离
            self._fill_lr_tab(element)
            self._fill_distance_tab(element)
        finally:
            self._loading = False
        # 管径/壁厚/参数/工程量都影响断面几何与工程量结果，明细变化后重绘；
        # 合槽成员看整槽全景（与选中父行一致），不能跳回单构件断面
        self._refresh_section_for(element_id)

    def _fill_lr_tab(self, element) -> None:
        """「围护原则」tab：分设构件显示四行设置，其余显示占位说明。

        合槽子节点：只有首构件左侧、末构件右侧、以及比相邻构件更深的一侧
        可编辑；等深 / 更浅的一侧强制 "-"（虚拟垂直空围护），对应支撑勾选
        同步禁用。左右支撑语义 = 该构件朝向该面的支撑。
        v10 起挖填类型 / 管道基础归各自原则，不再在此分侧取值。
        """
        is_lr = element is not None and element.pe_name == LR_PE_TEXT
        grouped = is_lr and element.group_id is not None
        _clear_cell_widgets(self._lr_table)
        self._lr_table.setVisible(is_lr)
        self._lr_placeholder.setVisible(not is_lr)
        if not is_lr:
            return
        element_id = element.id
        names = project_io.enclosure_names() or [""]
        left_active = right_active = True
        if grouped:
            left_active, right_active = group_side_plan(element.group_id).get(element.id, (True, True))

        def _side_combo(active: bool, field: str, current: str, active_tip: str, forced_tip: str) -> QComboBox:
            combo = QComboBox()
            if active:
                combo.addItems([name for name in names if name != LR_PE_TEXT])
                combo.setCurrentText(current or "")
                combo.currentTextChanged.connect(
                    lambda text, eid=element_id, f=field: self._vm.set_element_field(eid, f, text)
                )
                combo.setToolTip(active_tip)
            else:
                combo.addItem("-")
                combo.setEnabled(False)
                combo.setToolTip(forced_tip)
            return combo

        left = _side_combo(
            left_active,
            "pe_left_name",
            element.pe_left_name,
            "左侧围护原则（合槽首构件 = 左边坡；其余 = 比左邻更深时的内侧放坡）。",
            "等深 / 更浅的一侧不设围护：强制 \"-\"，由自身工作面宽 + 虚拟垂直空围护承担。",
        )
        right = _side_combo(
            right_active,
            "pe_right_name",
            element.pe_right_name,
            "右侧围护原则（合槽末构件 = 右边坡；其余 = 比右邻更深时的内侧放坡）。",
            "等深 / 更浅的一侧不设围护：强制 \"-\"，由自身工作面宽 + 虚拟垂直空围护承担。",
        )

        support_left = QCheckBox("计算支撑（类别“支撑”）")
        support_left.setChecked(bool(element.support_left))
        support_left.toggled.connect(
            lambda checked, eid=element_id: self._vm.set_element_field(eid, "support_left", checked)
        )
        if grouped and not left_active:
            support_left.setEnabled(False)
            support_left.setToolTip("该侧围护为 \"-\"（更浅 / 等深），不产生支撑量。")
        else:
            support_left.setToolTip(
                "勾选 = 左侧做法的支撑 / 围檩公式参与计算（合槽首构件 = 左边坡支撑；"
                "深侧构件 = 其左侧内侧坡支撑）。"
            )

        support_right = QCheckBox("计算支撑（类别“支撑”）")
        support_right.setChecked(bool(element.support_right))
        support_right.toggled.connect(
            lambda checked, eid=element_id: self._vm.set_element_field(eid, "support_right", checked)
        )
        if grouped and not right_active:
            support_right.setEnabled(False)
            support_right.setToolTip("该侧围护为 \"-\"（更浅 / 等深），不产生支撑量。")
        else:
            support_right.setToolTip(
                "勾选 = 右侧做法的支撑 / 围檩公式参与计算（合槽末构件 = 右边坡支撑；"
                "深侧构件 = 其右侧内侧坡支撑）。"
            )

        widgets = (left, right, support_left, support_right)
        self._lr_table.setRowCount(len(widgets))
        self._lr_table.setVerticalHeaderLabels(list(_LR_ROWS))
        for row, widget in enumerate(widgets):
            self._lr_table.setCellWidget(row, 0, widget)
        # setRowCount 之后行列位置可能还是旧的：显式把控件铺回各自单元格
        self._lr_table.fit_cell_widgets()

    def _fill_distance_tab(self, element) -> None:
        """「工作面宽」tab：合槽子构件显示工作面宽与相邻构件中心距离。

        前两行只读展示面宽原则匹配到的单侧工作面宽；后两行是可填的中心距离
        （mm，可写算式）。只有共享面的更浅一侧可填（等深时按规则填在左侧
        构件的右侧），外边缘 / 更深侧显示成只含 "-" 的禁用下拉框。填了距离的
        一侧，其工作面宽行标注「已失效」。
        """
        from app.viewmodels.unit_vm import (
            element_work_width,
            group_distance_plan,
            group_neighbor_names,
        )

        grouped = element is not None and element.group_id is not None
        _clear_cell_widgets(self._distance_table)
        self._distance_table.setRowCount(0)
        self._distance_table.setVisible(grouped)
        self._distance_placeholder.setVisible(not grouped)
        if not grouped:
            return

        plan = group_distance_plan(element.group_id)
        left_active, right_active = plan.get(element.id, (False, False))
        left_name, right_name = group_neighbor_names(element.id)
        width = element_work_width(element.id)
        width_text = "-" if width is None else format_number(width)
        left_distance = (element.center_distance_left or "").strip()
        right_distance = (element.center_distance_right or "").strip()

        def _width_item(side: str, active: bool, distance_text: str, neighbor: str):
            item = QTableWidgetItem(width_text)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if distance_text and active:
                item.setText(f"{width_text}（已失效）")
                item.setForeground(QBrush(_secondary_color()))
                item.setToolTip(
                    f"该侧已填写与{'左' if side == 'left' else '右'}侧构件"
                    f"「{neighbor}」的中心距离，面宽原则匹配的工作面宽不再控制这一侧。"
                )
            elif width is None:
                item.setToolTip("面宽原则没有匹配到工作面宽（按 0 处理）。")
            else:
                item.setToolTip(
                    f"面宽原则匹配到的{'左' if side == 'left' else '右'}侧工作面宽（mm）。"
                )
            return item

        def _distance_editor(
            side: str, active: bool, current: str, neighbor: str, outer: bool
        ) -> QLineEdit:
            """可填侧 = 中心距离文本框；不可填侧 = 只含 "-" 的禁用文本框。

            不可填（合槽外边缘 / 不是更浅侧）统一显示成禁用的文本框：值本就
            不可选、只起占位说明作用；原因写在 tooltip 里。
            """
            if not active:
                forced = QLineEdit("-")
                forced.setFrame(False)
                forced.setEnabled(False)
                forced.setAlignment(Qt.AlignmentFlag.AlignCenter)
                if outer:
                    forced.setToolTip(
                        "合槽外边缘没有相邻构件，按面宽原则匹配的工作面宽控制。"
                    )
                else:
                    forced.setToolTip(
                        "该侧不是更浅侧：中心距离填在更浅一侧的构件（等深时填在"
                        "左侧构件的「工作面宽」页）。"
                    )
                return forced
            editor = QLineEdit(current)
            editor.setFrame(False)
            # 取值列单元格内容居中显示（与禁用侧的 "-" 一致）
            editor.setAlignment(Qt.AlignmentFlag.AlignCenter)
            editor.setPlaceholderText("留空 = 按面宽原则")
            editor.setToolTip(
                f"与{'左' if side == 'left' else '右'}侧构件「{neighbor}」的中心距离"
                "（mm，可写算式）。填写后本侧按中心距离摆放，面宽原则匹配的"
                "工作面宽失效；留空 = 仍按面宽原则。"
            )
            editor.editingFinished.connect(
                lambda eid=element.id, s=side, w=editor: self._on_distance_edited(
                    eid, s, w
                )
            )
            return editor

        self._distance_table.setRowCount(len(_DISTANCE_ROWS))
        self._distance_table.setVerticalHeaderLabels(list(_DISTANCE_ROWS))
        self._distance_table.setItem(
            0, 0, _width_item("left", left_active, left_distance, left_name)
        )
        self._distance_table.setItem(
            1, 0, _width_item("right", right_active, right_distance, right_name)
        )
        self._distance_table.setCellWidget(
            2,
            0,
            _distance_editor(
                "left", left_active, left_distance, left_name, not left_name
            ),
        )
        self._distance_table.setCellWidget(
            3,
            0,
            _distance_editor(
                "right", right_active, right_distance, right_name, not right_name
            ),
        )
        # setRowCount 之后行列位置可能还是旧的：setCellWidget 会把控件按旧位置
        # （常常是第 0 行）摆放，这里显式铺回各自单元格（下一轮事件循环再补一次）
        self._distance_table.fit_cell_widgets()

    def _on_distance_edited(
        self, element_id: int, side: str, editor: QLineEdit
    ) -> None:
        """中心距离输入完成：校验 → 写库；不合法时提示并还原原值。"""
        from app.viewmodels.unit_vm import _element, distance_validation_error

        element = _element(element_id)
        if element is None:
            return
        field = "center_distance_left" if side == "left" else "center_distance_right"
        current = (getattr(element, field) or "").strip()
        text = editor.text().strip()
        if text == current:
            return
        error = distance_validation_error(element_id, side, text)
        if error:
            FramelessMessageBox.warning(self, "构件中心距离", error)
            editor.setText(current)
            return
        self._vm.set_element_field(element_id, field, text)

    def _on_pipe_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        pipe_id = self._pipe_id_at(item.row())
        if pipe_id is None:
            return
        field = {
            _PIPE_COL_MAT: "mat",
            _PIPE_COL_DN: "dn",
            _PIPE_COL_CONTENT: "content",
        }.get(item.column())
        if field is None:
            return
        if field == "dn":
            try:
                value = int(float(item.text().strip() or 0))
            except ValueError:
                bus().status_message.emit("公称直径 DN 需为数字（mm）。", 5000)
                return
            self._vm.set_pipe_field(pipe_id, field, value)
            return
        self._vm.set_pipe_field(pipe_id, field, item.text())

    def _on_param_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        diameter = item.data(_PIPE_DIAMETER_ROLE)
        if diameter is not None and item.column() == 2:
            pipe_id, field = diameter
            text = item.text().strip()
            try:
                value = float(text)
            except ValueError:
                bus().status_message.emit("管道外径 / 内径需为数字（mm）。", 5000)
                from app.viewmodels.unit_vm import _pipe

                pipe = _pipe(pipe_id)
                current = ""
                if pipe is not None:
                    current = format_number(pipe.oD if field == "od" else pipe.iD)
                self._loading = True
                try:
                    self._param_table.setItem(
                        item.row(), item.column(), QTableWidgetItem(current)
                    )
                finally:
                    self._loading = False
                return
            if value <= 0:
                bus().status_message.emit("管道外径 / 内径需大于 0（mm）。", 5000)
                from app.viewmodels.unit_vm import _pipe

                pipe = _pipe(pipe_id)
                current = format_number(pipe.oD if field == "od" else pipe.iD) if pipe else ""
                self._loading = True
                try:
                    self._param_table.setItem(
                        item.row(), item.column(), QTableWidgetItem(current)
                    )
                finally:
                    self._loading = False
                return
            self._vm.set_pipe_diameter(pipe_id, field, value)
            return
        param_id = self._param_id_at(item.row())
        if param_id is None or param_id == 0:
            return  # 0 = 外径 / 内径合成行，已在上面处理
        field = {0: "key", 1: "unit", 2: "value"}.get(item.column())
        if field is not None:
            self._vm.set_param_field(param_id, field, item.text())
            return
        # 候选参数列：格子带着 (候选行 id, 字段 a/c1/c2)；空格带的是
        # (构件 id, 列键, 字段) —— 图集没这组数据，手填即建行。
        offset = item.column() - len(_PARAM_HEADERS)
        if not 0 <= offset < len(self._candidate_columns):
            return
        payload = item.data(_CANDIDATE_ROLE)
        if payload is not None:
            candidate_id, candidate_field = payload
            self._vm.update_atlas_candidate(candidate_id, candidate_field, item.text())
            return
        blank = item.data(_CANDIDATE_NEW_ROLE)
        if blank is not None:
            element_id, combo, candidate_field = blank
            self._vm.set_atlas_candidate_value(
                element_id, combo, candidate_field, item.text()
            )

    def _on_qty_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        quantity_id = self._qty_id_at(item.row())
        if quantity_id is None:
            return
        field = {0: "category", 1: "item", 2: "unit", 3: "value"}.get(item.column())
        if field is not None:
            self._vm.set_quantity_field(quantity_id, field, item.text())

    def _pipe_id_at(self, row: int) -> int | None:
        item = self._pipe_table.item(row, 0) if row >= 0 else None
        return item.data(_PIPE_ROLE) if item is not None else None

    def _param_id_at(self, row: int) -> int | None:
        item = self._param_table.item(row, 0) if row >= 0 else None
        return item.data(_PARAM_ROLE) if item is not None else None

    def _qty_id_at(self, row: int) -> int | None:
        item = self._qty_table.item(row, 0) if row >= 0 else None
        return item.data(_QTY_ROLE) if item is not None else None

    def _add_pipe(self) -> None:
        self._vm.add_pipe()

    def _delete_pipe_row(self, row: int) -> None:
        pipe_id = self._pipe_id_at(row)
        if pipe_id is not None:
            self._vm.remove_pipe(pipe_id)

    def _update_pipe_buttons(self, element) -> bool:
        """按构件类别显隐管材增删入口，返回是否可增删（决定是否建行尾「-」按钮）。

        直埋 / 顶管 / 牵引管恒为一条管材、附属构筑物不带管材——「+」和删行
        按钮列直接不显示（不做禁用态）；包封 / 箱涵 / 管廊可增删：「+」在
        按钮列的表头格里，每行行尾一个「-」（无管材行即无按钮）。
        """
        editable = _pipe_panel_editable(element)
        self._pipe_buttons.set_visible(editable)
        return editable

    def _add_quantity(self) -> None:
        self._vm.add_quantity()

    def _delete_qty_row(self, row: int) -> None:
        quantity_id = self._qty_id_at(row)
        if quantity_id is not None:
            self._vm.remove_quantity(quantity_id)

    def _copy_legacy_meta(self) -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.clipboard().setText(self._meta_view.toPlainText())
        bus().status_message.emit("来源信息已复制到剪贴板。", 3000)


# --------------------------------------------------------------------------- #
# 辅助
# --------------------------------------------------------------------------- #
def _clear_cell_widgets(table: QTableWidget) -> None:
    """显式销毁表格里的旧单元格控件。

    QTableWidget.setCellWidget 在 PySide6 下只隐藏被替换的控件并不删除；模型重置
    （setRowCount(0)）还会把控件从 persistent 表里摘掉、留在视口里，之后
    ``cellWidget()`` 已经找不到它们——旧控件继续显示并叠在第 0 行上。所以除了
    按行列清理，还要清掉视口里所有不属于当前单元格的残留控件。
    """
    for row in range(table.rowCount()):
        for column in range(table.columnCount()):
            old = table.cellWidget(row, column)
            if old is not None:
                # 先断信号再删除：移除带焦点的输入框时 Qt 可能补发
                # editingFinished，控件已进入销毁流程时回调会访问半销毁的面板
                old.blockSignals(True)
                table.removeCellWidget(row, column)
                old.deleteLater()
    # 此时按行列已找不到的单元格控件都是残留（含被模型重置摘掉的旧控件）
    for child in table.viewport().children():
        if not isinstance(child, (QComboBox, QLineEdit, QCheckBox)):
            continue
        child.blockSignals(True)
        child.hide()
        child.deleteLater()


def _category_abbr(category: int) -> str:
    """类型列显示文本：类别简称（仅显示层）；不在简称表里的类别回退完整名。"""
    return _CATEGORY_ABBRS.get(int(category or 0)) or category_name(category)


def _pipe_panel_editable(element) -> bool:
    """管材增删入口是否显示：只有包封 / 箱涵 / 管廊可增删管材行。

    直埋 / 顶管 / 牵引管恒为一条管材、附属构筑物不带管材——增删按钮直接
    不显示（数据层的拦截见 unit_vm.pipe_add_error / pipe_delete_error）。
    """
    return element is not None and element.category not in (
        CATEGORY_STRUCTURE,
        *SINGLE_PIPE_CATEGORIES,
    )


def _combo_names(names: list[str], rows: list[ElementRow], field: str) -> list[str]:
    """下拉项 = 库中原则名；若某构件引用的名字已不在库里也保留，避免显示为空。

    "-" 是合槽父节点的占位文本、不是原则名，不进入下拉项（本项目不存在
    "-" 类型的原则）。
    """
    result = [name for name in names if name and name != "-"]
    for row in rows:
        value = getattr(row, field)
        if value and value != "-" and value not in result:
            result.append(value)
    if not result:
        result = [""]
    return result


def _definition_lines(definitions) -> list[str]:
    """中间量定义的纯文本行（符号、含义、原始参数代入式、结果、来源）。"""
    lines: list[str] = []
    for item in definitions:
        value = format_number(item.value)
        source = f"    来源：{item.source}" if item.source else ""
        lines.append(f"{item.symbol}（{item.label}）＝ {item.expression} ＝ {value}{source}")
    return lines


def _single_expression_detail(quantity) -> str:
    view = quantity.presentation()
    lines = [f"{view.formula} ＝ {format_number(quantity.value)}"]
    subtotals = [item for item in view.definitions if item.kind == "subtotal"]
    intermediates = [item for item in view.definitions if item.kind != "subtotal"]

    if subtotals:
        lines += ["", "分项（按主算式中的符号相加）："]
        lines += _definition_lines(subtotals)
    if intermediates:
        lines += ["", "中间量与参数（符号定义；数值仍由原始参数代入，结果只用于核对，不代回公式）："]
        lines += _definition_lines(intermediates)
    elif not subtotals:
        notes = [note for note, _text in quantity.steps() if note]
        if notes:
            lines += ["", *notes]
    lines += ["", "完整数值算式（可复制到 Excel 复核）：", view.full]
    return "\n".join(lines)


def _merged_expression_detail(quantity) -> str:
    """多选合并行：主算式按构件编号汇总，展开后逐构件给出定义与完整式。"""
    lines = [f"V={quantity.display_expression} ＝ {format_number(quantity.value)}"]
    for index, (_element_id, component) in enumerate(
        getattr(quantity, "quantities", []), start=1
    ):
        view = component.presentation()
        lines += ["", f"构件{index}：{view.formula} ＝ {format_number(component.value)}"]
        subtotals = [item for item in view.definitions if item.kind == "subtotal"]
        intermediates = [item for item in view.definitions if item.kind != "subtotal"]
        if subtotals:
            lines += _definition_lines(subtotals)
        if intermediates:
            lines.append("中间量与参数：")
            lines += _definition_lines(intermediates)
        lines += [f"完整式：{view.full}"]
    return "\n".join(lines)


def _expression_detail(quantity) -> str:
    """「计算表达式」列的 tooltip / 详情弹窗正文。

    默认展示“主算式 + 分项 + 中间量定义”，完整数值算式放在最后供复核/复制。
    多选合并行（``_Merged``）按构件分组，各自的中间量互不串名。
    """
    if getattr(quantity, "per_element", False):
        return _merged_expression_detail(quantity)
    if hasattr(quantity, "presentation"):
        return _single_expression_detail(quantity)
    return quantity.expression


def _apply_expression_hint(
    item: QTableWidgetItem,
    text: str,
    error: str,
    *,
    display_result: bool = False,
) -> None:
    """把算式求值结果显示在 tooltip；不合法时用警示色标出。

    ``display_result=True``（主表格埋深 / 数量列）：平时单元格显示算式求值
    结果，算式原文留在 DisplayRole 里供双击编辑——绘制时由
    ``_FocusCellDelegate.initStyleOption`` 用 ``_EXPRESSION_DISPLAY_ROLE``
    替换显示文本。纯数字（``_PLAIN_NUMBER``）不替换，保留用户录入的精度，
    例如 ``0.00005`` / ``-0.00005`` 不会被 format_number 舍成 ``0.0001`` / ``0``。
    视图菜单「显示算式」勾选时改画算式原文：覆盖文本恒空，
    tooltip 里的「原文 = 结果」保留，便于核对。
    """
    display = ""
    if not text.strip():
        item.setToolTip("")
        item.setForeground(QBrush(_primary_color()))
    elif error:
        item.setToolTip(f"算式错误：{error}")
        item.setForeground(QBrush(_warning_color()))
    else:
        try:
            value = evaluate(text)
        except EvalError as exc:
            item.setToolTip(f"算式错误：{exc}")
            item.setForeground(QBrush(_warning_color()))
        else:
            item.setToolTip(f"{text} = {format_number(value)}")
            item.setForeground(QBrush(_primary_color()))
            if display_result and not _PLAIN_NUMBER.match(text.strip()):
                display = format_number(value)
    if display_result:
        # 视图菜单勾选「显示算式」：清掉结果覆盖（含此前旧值），非编辑态
        # 直接画 DisplayRole 的算式原文
        if get_config().depth_amount_display == "formula":
            display = ""
        # 显示覆盖不是数据变更：挡住表格的 itemChanged，免得再走一遍写库 / 刷新；
        # 模型 dataChanged 不受影响，单元格照常重绘。
        table = item.tableWidget()
        blocked = table.blockSignals(True) if table is not None else False
        try:
            item.setData(_EXPRESSION_DISPLAY_ROLE, display)
        finally:
            if table is not None:
                table.blockSignals(blocked)


def _primary_color() -> QColor:
    return QColor(ThemeManager.instance().current().text_primary)


def _secondary_color() -> QColor:
    return QColor(ThemeManager.instance().current().text_secondary)


def _warning_color() -> QColor:
    return QColor(ThemeManager.instance().current().warning)


def _mix(base: QColor, target: QColor, ratio: float) -> QColor:
    """把 base 按 ratio 混向 target（ratio=0 → base，1 → target）。"""
    ratio = max(0.0, min(1.0, float(ratio)))
    return QColor(
        round(base.red() + (target.red() - base.red()) * ratio),
        round(base.green() + (target.green() - base.green()) * ratio),
        round(base.blue() + (target.blue() - base.blue()) * ratio),
    )


def _candidate_selected_bg() -> QColor:
    """当前匹配到的候选格底色：主题主色按 12% 混进卡片底色（很浅但可辨）。"""
    theme = ThemeManager.instance().current()
    return _mix(QColor(theme.bg_card), QColor(theme.primary), 0.12)


def _candidate_borrowed_bg() -> QColor:
    """跨组借值时的底色：警示色按 14% 混进卡片底色，仍是浅色但偏暖。"""
    theme = ThemeManager.instance().current()
    return _mix(QColor(theme.bg_card), QColor(theme.warning), 0.14)


def _candidate_gray_bg() -> QColor:
    """图籍参数列的统一灰底：bg_hover 与卡片底色对半混（浅灰，亮暗主题都成立）。"""
    theme = ThemeManager.instance().current()
    return _mix(QColor(theme.bg_card), QColor(theme.bg_hover), 0.9)
