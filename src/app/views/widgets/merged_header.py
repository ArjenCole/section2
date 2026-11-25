"""跨列表头格：把相邻两列的表头在视觉上合成一个单元格。

范围类的表格列（围护做法表的「埋深 m / 范围」、面宽原则管径档表的
「管径 mm / 范围」、降水井型表的「埋深 / 范围」）都是**两列表示一个区间**：
左列是区间起点、右列是终点。两列各占一个表头格时，读者要自己把
「埋深 m」和「范围」拼起来才知道这是一段区间，表头还被一条竖线劈开。

Qt 的 QHeaderView 不支持列头合并（``QTableView.setSpan`` 只作用于数据格），
所以这里沿用 :mod:`app.views.widgets.row_button_column` 的做法：在表头上
盖一个子控件，横跨要合并的几节，把中间那条分节竖线和两节各自的表头文字
一起盖住；控件底边 / 右边各留 1px，露出分节自己画的表格分割线。底色 /
字色 / 内边距由 ``theme.py`` 里 ``QHeaderView QLabel[role="merged-header"]``
规则给出，与 ``QHeaderView::section`` 完全一致，合并格与左右相邻的列头之间
看不出接缝。

数据区仍是原来的两列（各自可编辑）：合并只发生在表头。两列是同一个区间的两个
端点，所以宽度取齐（:meth:`MergedHeaderCell.equalize_widths`，之后拖任一列的
边界另一列跟着同宽），像一格一样对称。

区间端点必须**逐行递增**（本行起点 < 本行终点 = 下一行起点），所以两列都做
数值与顺序校验（:func:`range_value` / :func:`range_order_error`）：填的不是
数字、或越出上一行 / 下一行时，各窗体提示一句并把单元格还原。

列宽拖动、横向滚动、表头改高、列显隐都会重新摆放；表格重建表头
（``setHorizontalHeaderLabels``）不影响本控件（按列号定位，与表头文字无关）。
"""

from __future__ import annotations

import math

import shiboken6
from PySide6.QtCore import QEvent, QObject, QRect, Qt, QTimer
from PySide6.QtWidgets import QLabel, QTableWidget

#: 合并格底边 / 右边各留出的像素：分节自己的 border-bottom / border-right
#: 就画在最后 1px 上，留出来才不会把表格分割线盖掉
_EDGE = 1


def merged_range_text(first_text: str) -> str:
    """范围列合并后的表头文字：「管径 mm」+「范围」→「管径范围 mm」。

    「范围」插在单位前面（无单位时直接接在文字后面），所以
    「埋深 m」→「埋深范围 m」、「管径 mm」→「管径范围 mm」、「埋深」→
    「埋深范围」。
    """
    base, _, unit = first_text.rpartition(" ")
    return f"{base}范围 {unit}" if base else f"{first_text}范围"


def range_value(text: str) -> float | None:
    """区间端点文字 → 有限数值；空 / 非数字 / nan / inf 返回 None。

    用 ``float`` 解析（容忍前后空格），但 ``nan`` 与 ``inf`` 一律当非法：前者
    与任何数比较都是 False，会绕过递增校验写进表里。
    """
    try:
        value = float(text.strip())
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def range_order_error(
    subject: str,
    *,
    lower: float | None,
    lower_hint: str,
    upper: float | None,
    upper_hint: str,
) -> str:
    """区间端点越界时的提示：把具体的上下界写进去（数值按 g 格式）。"""
    bounds = []
    if lower is not None:
        bounds.append(f"大于{lower_hint}（{lower:g}）")
    if upper is not None:
        bounds.append(f"小于{upper_hint}（{upper:g}）")
    return f"{subject}必须" + "、".join(bounds) + "。"


class MergedHeaderCell(QObject):
    """横跨 ``span`` 列的表头格（盖住分节文字与分节之间的竖线），两列等宽。

    本对象由表格持有（QObject 父对象是表格），合并格控件挂在表头上，表格
    销毁时一起销毁；调用方一般存到自己的属性上（测试 / 调试要读文字与几何）。
    """

    def __init__(
        self,
        table: QTableWidget,
        first: int,
        span: int = 2,
        *,
        text: str | None = None,
        tooltip: str = "",
    ) -> None:
        super().__init__(table)
        self._table = table
        self._header = table.horizontalHeader()
        #: 分节都画在表头的 viewport 里（重绘事件也落在它上面，见 eventFilter）
        self._viewport = self._header.viewport()
        self._first = first
        self._span = max(1, span)
        #: 正在程序里统一两列宽度（避免 sectionResized 里的等宽联动重入）
        self._resizing = False
        if text is None:
            text = merged_range_text(self._header_text(first))
        self.label = QLabel(self._header)
        self.label.setProperty("role", "merged-header")
        self.label.setText(text)
        self.label.setToolTip(tooltip or text)
        # 对齐跟表头走（井型表整表居中、其余表格用表头默认对齐），合并格与
        # 相邻列头的文字位置一致
        self.label.setAlignment(
            self._header.defaultAlignment() | Qt.AlignmentFlag.AlignVCenter
        )
        # 表头自己收鼠标事件（列宽拖动的边界照旧可用），合并格只是“画”在上面
        self.label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        header = self._header
        # 单列宽度变化只发 sectionResized，不重发 geometriesChanged（同
        # RowButtonColumn 的注释）；两者都跟，横向滚动再跟一次。宽度变化还要
        # 让两列保持等宽（见 _on_section_resized）
        header.sectionResized.connect(self._on_section_resized)
        header.geometriesChanged.connect(self.place)
        header.sectionMoved.connect(self.place)
        table.horizontalScrollBar().valueChanged.connect(self.place)
        # 表头改高（缩放 / 换主题字体）跟表头自己；重绘事件落在表头的
        # viewport 上（QAbstractItemView 的绘制都在 viewport），列显隐没有
        # 信号、只让表头重画，借 viewport 的重绘补一次摆放
        header.installEventFilter(self)
        self._viewport.installEventFilter(self)
        self.place()

    # ------------------------------------------------------------------ 宽度
    def _on_section_resized(self, logical: int, _old: int, new: int) -> None:
        """两列始终等宽：拖动其中一列的边界，另一列跟着变成同宽。"""
        if not self._resizing and self._first <= logical < self._first + self._span:
            self._resizing = True
            try:
                for column in range(self._first, self._first + self._span):
                    if self._header.sectionSize(column) != new:
                        self._table.setColumnWidth(column, new)
            finally:
                self._resizing = False
        self.place()

    def equalize_widths(self) -> None:
        """把合并的两列调成等宽（区间两个端点看着一样宽）。

        每列各按「内容宽度（``sizeHintForColumn``：单元格文字 + QSS 内边距）与
        表头文字宽度（``sectionSizeHint``）的较大者」算，两列再取齐；另外保证
        合并格放得下自己的表头文字（文字横跨两列，两列加起来不够宽会被裁掉）。
        不读当前列宽：等宽联动可能已经把两列都改成了较窄那一列的宽度。
        调用方按内容定完列宽后调一次即可；之后拖动任一列的边界，另一列仍跟着
        同宽（见 :meth:`_on_section_resized`）。
        """
        header = self._header
        columns = range(self._first, self._first + self._span)
        needed = -(-self.required_width() // self._span)  # 向上取整
        width = max(
            max(self._table.sizeHintForColumn(column) for column in columns),
            max(header.sectionSizeHint(column) for column in columns),
            needed,
        )
        self._resizing = True
        try:
            for column in columns:
                if header.sectionSize(column) != width:
                    self._table.setColumnWidth(column, width)
        finally:
            self._resizing = False
        self.place()

    def required_width(self) -> int:
        """合并格放得下自己的表头文字所需的**总**宽度（两列之和）。

        表格要按可视区压列宽时，两列之和不能低于这个数（合并格横跨两列，
        文字放不下就会被裁）。
        """
        # 左右内边距各 10px（见 QSS）+ 8px 余量
        self.label.ensurePolished()
        return self.label.fontMetrics().horizontalAdvance(self.label.text()) + 28

    # ------------------------------------------------------------------ 摆放
    def place(self, *_args) -> None:
        """按当前列宽 / 滚动位置重摆合并格；被合并的列不可见时一起藏起来。"""
        if not self._alive():
            return  # 表头已随表格销毁（挂起的延迟摆放会晚于销毁一步）
        rect = self._expected_rect()
        if rect is None:
            self.label.hide()
            return
        if self.label.geometry() != rect:
            self.label.setGeometry(rect)
        self.label.show()

    def _alive(self) -> bool:
        """表头 / viewport 的 C++ 对象是否还在（关闭弹窗时过滤器还会被调到）。"""
        return shiboken6.isValid(self._header) and shiboken6.isValid(self._viewport)

    def _expected_rect(self) -> QRect | None:
        """合并格该占的矩形；列不存在 / 被隐藏 / 还没布局（宽高为 0）时 None。"""
        header = self._header
        first, span = self._first, self._span
        last = first + span - 1
        if (
            first < 0
            or last >= header.count()
            or header.isSectionHidden(first)
            or header.isSectionHidden(last)
        ):
            return None
        start = header.sectionViewportPosition(first)
        end = header.sectionViewportPosition(last) + header.sectionSize(last)
        viewport = self._viewport
        left = max(0, start)
        right = min(viewport.width(), end)
        width = right - left - _EDGE  # 末节右分割线留给分节自己画
        height = max(viewport.height(), header.height()) - _EDGE  # 底部分割线同上
        if width <= 0 or height <= 0:
            return None
        return QRect(left, 0, width, height)

    def _in_place(self) -> bool:
        """合并格是否已经摆到位（只读判断，供重绘兜底用）。"""
        rect = self._expected_rect()
        if rect is None:
            return not self.label.isVisible()
        return self.label.isVisible() and self.label.geometry() == rect

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        if not self._alive():
            return False
        if watched is self._header:
            if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
                self.place()
        elif watched is self._viewport:
            if event.type() == QEvent.Type.Paint and not self._in_place():
                # 列显隐没有信号（setColumnHidden 只让表头重画），借重绘补一次
                # 摆放；paint 里不能改子控件几何，延到下一轮事件循环
                QTimer.singleShot(0, self, self.place)
        return super().eventFilter(watched, event)

    # ------------------------------------------------------------------ 数据
    def _header_text(self, column: int) -> str:
        item = self._table.horizontalHeaderItem(column)
        return item.text() if item is not None else ""

    @property
    def text(self) -> str:
        """合并后的表头文字（测试与调试用）。"""
        return self.label.text()

    @property
    def span(self) -> tuple[int, int]:
        """合并的 ``(起始列, 列数)``。"""
        return self._first, self._span
