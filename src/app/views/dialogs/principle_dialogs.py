"""原则编辑子对话框（复刻旧版 FmPcp 各窗体）。

从 principle_panel 迁移而来，供原则编辑主对话框（EnclosureEditDialog /
FoundationEditDialog，复刻 FormPE / FormPF）与横条等处复用：

* :class:`EnclosureWorkDialog` —— 多级围护编辑窗体（FormEcls：围护构件分级表 +
  右侧确认/取消，做法埋深与止水构件在原则主窗体编辑）；
* :class:`ComponentEditDialog` —— 构件编辑器（FormCpntEdit：左参数表、
  右公式表（围护 F 与支撑 Z 上下接续合并成一张表），行头显示键名）；
* :class:`WidthEditDialog` —— 面宽原则编辑（FormWorkWidth：按工作面宽度 /
  按沟槽总宽度两种计算口径，分段控件二选一，选中段即取值方式；四类管道各
  一张管径档表从左到右（GB 50268 数值整表预填）；包封埋管/箱涵-管廊不分档、
  恒按工作面宽方式，用堆叠页之外的常驻文本框编辑）；
* :class:`PrecipitationEditDialog` —— 挖填降水原则编辑（FormPrecipitation：
  左侧「挖填类型」面板 + 右侧井型表（措施名称 / 选用 / 埋深范围 / 侧数 /
  间隔，五种井型；埋深与范围两列表头合并成一格，见 MergedHeaderCell）左右
  布置；v10 起原降水措施原则并入挖填类型。

持久化约定（原版“编辑副本、确认生效”）：编辑过程只写共享会话不 commit，
「确认」才统一落库，「取消」回滚会话整体丢弃——编辑期间落库会让“取消修改”
形同虚设（做法表、子编辑器曾沿用即改即存，取消后修改仍然生效）。
"""

from __future__ import annotations

import re

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QDoubleValidator
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.calc.groove import cover_h_cm
from app.core.event_bus import bus
from app.core.models import base as orm
from app.core.models.models import (
    DOCK_CENTER,
    DOCK_COVER_H_DEFAULT,
    DOCK_MODES,
    DOCK_TOP,
    DOCK_TRENCH_TOP,
    GROOVE_WIDTH_B,
    GROOVE_WIDTH_WORK,
    PRECIPITATION_COLUMNS,
    PRECIPITATION_LABELS,
    Component,
    ComponentParam,
    EnclosureLevel,
    EnclosureWork,
    PcpEnclosure,
    PcpFoundation,
    PcpPrecipitation,
    PcpWidth,
    PrecipitationMeasure,
    WidthItem,
    WIDTH_KIND_WORK,
    WIDTH_KIND_GROOVE_B,
    dock_mode_of,
)
from app.services import project_io
from app.services.precipitation import (
    build_measure,
    materialize_component,
    measure_component,
    set_measure_type,
)
from app.services.steel_products import SteelProduct, kind_for_param, products_of
from app.views.widgets.cell_fill_table import CellFillTable
from app.views.widgets.frameless_dialog import (
    FramelessDialog,
    FramelessMessageBox,
    warn_later,
)
from app.views.widgets.merged_header import (
    MergedHeaderCell,
    range_order_error,
    range_value,
)
from app.views.widgets.platform_buttons import (
    CANCEL_TEXT,
    OK_TEXT,
    DialogButtonSpec,
    add_dialog_buttons,
)
from app.views.widgets.row_button_column import RowButtonColumn
from app.views.widgets.table_width import fixed_width_behavior

#: 「挖填类型」面板选项（原属围护原则窗体，v10 起并入挖填降水原则）
_EXCVT_CHOICES = ("Ⅰ、Ⅱ类土", "Ⅲ类土", "Ⅳ类土", "松石", "次坚石", "普坚石", "特坚石")
#: 「坞塝回填」下拉项（v11 起「至管顶50cm」与「至管顶标高」合并为「至管顶」，
#: 管顶以上回填高度改由右侧输入框填写，见 PcpPrecipitation.cover_h）
_DOCK_CHOICES = DOCK_MODES

#: 面宽表按管径分档的四类管道（每类一张管径档表，从左到右）
_WIDTH_DN_CATEGORIES = (
    "混凝土管-刚性接口",
    "混凝土管-柔性接口",
    "金属类管道",
    "化学建材管道",
)
#: 管径档表行尾按钮列压到最窄时的宽度：四张表并排时靠它把「+ / -」留在可视区内
_DN_BUTTON_MIN_WIDTH = 34
#: 降水措施表「公式描述」列的最小宽度：可视区再窄也留这么多（宁可出横向滚动条）
_DESC_MIN_WIDTH = 150
#: 降水措施表的可见行数：6 行完整可见 + 半行余量，超出的行在表格内部纵向滚动
#: （窗体高度运行中不变，见 PrecipitationEditDialog._fit_panel_heights）
_MEASURE_ROWS_VISIBLE = 6.5
#: 降水描述区固定占几行（行数再多也不撑高窗体；超出的文字用悬停提示看全文）
_DESC_AREA_LINES = 3
#: 措施类型下拉框文字 → 井型键（表格里选中哪一行就用哪种措施）
_MEASURE_KEY_BY_LABEL: dict[str, str] = {
    label: key for key, label in PRECIPITATION_LABELS.items()
}
#: 断面由构件自身决定、不分档的宽度类别（不进表，原则单值字段 + 常驻文本框）
_WIDTH_SINGLE_CATEGORIES = ("包封埋管", "箱涵-管廊")


def describe_component(component: Component | None) -> str:
    """构件描述（旧版 mcComponent.Discribe：描述公式去掉括号）。"""
    if component is None:
        return ""
    from app.core.calc.engine import load_params

    params = load_params(component)
    if not params:
        return component.formula
    text = component.formula
    for key in params:
        text = re.sub(r"\b" + re.escape(key) + r"\b", params[key][1], text)
    if "参数循环引用" in text:
        return "参数循环引用"
    return text.replace("(", "").replace(")", "")


def excavation_sentence(
    excvt: str,
    dock: str,
    cover: str,
    mode: str,
    cover_h: float = DOCK_COVER_H_DEFAULT,
) -> str:
    """按「坞塝回填」方式拼挖填方描述（编辑窗体实时预览与库内字段共用口径）。

    至管顶：「坞塝采用 X 回填至管顶以上 Ncm，顶部采用 Y 回填」（N = 0 时写作
    「回填至管顶标高」）；至管中心标高同理；至沟槽顶标高时全部同材质，
    合并成一句。
    """
    if mode == DOCK_TRENCH_TOP:
        return f"基坑挖{excvt}，全部采用{dock}回填至沟槽顶标高"
    if mode == DOCK_CENTER:
        return f"基坑挖{excvt}，坞塝采用{dock}回填至管中心标高，上部采用{cover}回填"
    target = "管顶标高" if cover_h <= 0 else f"管顶以上{cover_h:g}cm"
    return f"基坑挖{excvt}，坞塝采用{dock}回填至{target}，顶部采用{cover}回填"


def excavation_text(precipitation: PcpPrecipitation) -> str:
    """挖填方描述：基坑开挖土质 + 坞塝 / 顶部回填（回填方式按库内字段反推）。"""
    return excavation_sentence(
        precipitation.excvt,
        precipitation.dock_l,
        precipitation.cover,
        dock_mode_of(precipitation),
        cover_h_cm(precipitation),
    )


def precipitation_text(precipitation: PcpPrecipitation, excavation: str | None = None) -> str:
    """挖填方 + 降水描述（一段正常文字，窗体不够宽时自动换行）。

    前半句是挖填方描述（缺省取 :func:`excavation_text`；编辑窗体传当前
    面板的实时取值，让总结文字跟随挖填类型面板即时变化）；后半句按措施表
    逐层给出深度区间，区间口径与「范围」列一致：每层自其埋深到下一启用措施
    的埋深，最深启用层为「深度 X m 以下」，全部层深相同（埋深 0）时写
    「全程」。层与层之间用逗号连成一句，不再逐层换行。

    湿土排水取的是它到下一启用井型之间的**浅层区间**——旧版把「最后一个
    启用井型」的埋深（默认 15m）当成了湿土排水的下限，写出错误的
    「深度 15 m 以下，采用湿土排水」；此处按首条启用措施的埋深计算。
    """
    enabled: list[tuple[str, float]] = [
        (measure.key, float(measure.min_depth or 0.0))
        for measure in precipitation.measures_sorted()
    ]
    parts: list[str] = []
    for index, (key, elevation) in enumerate(enabled):
        upper = enabled[index + 1][1] if index + 1 < len(enabled) else None
        label = "湿土排水" if key == "wet_soil" else f"{PRECIPITATION_LABELS[key]}降水"
        if upper is None:
            # 最深一层：埋深 0 = 全程只有这一种做法
            parts.append("全程采用" + label if elevation <= 0 else f"深度{elevation:g}m以下采用{label}")
        elif index == 0:
            parts.append(f"沟槽深度{elevation:g}~{upper:g}m采用{label}")
        else:
            parts.append(f"{elevation:g}~{upper:g}m采用{label}")
    head = excavation if excavation is not None else excavation_text(precipitation)
    if not parts:
        return f"{head}；未设置降水。"
    return f"{head}；{'，'.join(parts)}。"


class PrincipleSubDialog(FramelessDialog):
    """原则子编辑对话框的公共骨架：无边框 + 确定 = 生效 / 取消 = 丢弃。

    修改只写共享会话、不落库：落库统一由原则主窗体（EnclosureEditDialog 等）
    在其「确认修改」时 commit，主窗体「取消修改」回滚会话时一并丢弃（与旧版
    FormPE 编辑副本的语义一致）。

    ``with_buttons=False`` 时不加底部按钮行，由子类自建。
    """

    def __init__(self, title: str, parent: QWidget | None = None, *, with_buttons: bool = True) -> None:
        super().__init__(parent, title)
        self.setMinimumWidth(560)
        self.saved = False
        self._loading = False
        self._body = QVBoxLayout()
        self._body.setSpacing(6)
        outer = self.bodyLayout()
        outer.setContentsMargins(16, 14, 16, 12)
        outer.setSpacing(10)
        outer.addLayout(self._body)
        if with_buttons:
            # 标准按钮行走全项目统一的 platform_buttons：顺序、默认按钮、
            # 对齐按平台规范，外观由 ButtonStyle 自绘（不再用 QDialogButtonBox
            # 的原生按钮）。
            button_row = QHBoxLayout()
            add_dialog_buttons(
                button_row,
                [
                    DialogButtonSpec(CANCEL_TEXT, "reject", on_click=self.reject),
                    DialogButtonSpec(OK_TEXT, "accept", on_click=self._accept),
                ],
            )
            outer.addLayout(button_row)

    def _accept(self) -> None:
        self.save()
        self.saved = True
        self.accept()

    def save(self) -> None:  # pragma: no cover - 子类实现
        raise NotImplementedError


class EnclosureWorkDialog(PrincipleSubDialog):
    """多级围护编辑窗体（旧版 FormEcls）：围护构件分级表 + 底部确定/取消。

    布局与交互照抄 FormEcls：固定勾选 ↔ 级高 1 / -1（均分级高只读显示
    “均分高度”）；围护类型下拉按库模板重建级构件；双击“围护形式描述”打开
    构件编辑器（FormCpntEdit）；Insert 插入分级、Delete 删除选中分级
    （至少保留一级）；“+” 加在最后。做法埋深与止水构件在原则主窗体
    （FormPE）编辑，本窗体不再重复。
    """

    def __init__(self, work: EnclosureWork, parent: QWidget | None = None) -> None:
        super().__init__("多级围护编辑窗体", parent, with_buttons=False)
        self.resize(695, 460)
        self._work = work
        self._repair_levels()
        # 取消恢复用：记下进入窗体时的分级子树（级字段 + 级构件及参数）。
        # 本窗体的编辑只写会话不落库，取消时按这份快照还原，最终生效与否
        # 由原则主窗体的 确认/取消 决定
        self._level_backup = self._snapshot_levels()
        self._build()
        self._fill()

    def _build(self) -> None:
        row = QHBoxLayout()
        self._level_table = _LevelTable()
        self._level_table.insert_requested.connect(
            lambda: self._insert_level(self._level_table.currentRow())
        )
        self._level_table.delete_requested.connect(self._delete_levels)
        self._level_table.itemChanged.connect(self._on_level_changed)
        self._level_table.cellDoubleClicked.connect(self._on_level_double_clicked)
        self._level_table.setToolTip(
            "Insert 插入分级；Delete 删除选中分级；双击“围护形式描述”编辑构件公式"
        )
        row.addWidget(self._level_table, 1)

        # 右侧竖排「+」添加分级（原版 BTNadd）；确认/取消改走底部标准按钮行
        # （两平台标准按钮都应为单行文字，见 widgets/platform_buttons.py）
        side = QVBoxLayout()
        btn_add = QPushButton("+")
        btn_add.setProperty("role", "icon-btn")
        btn_add.setFixedSize(28, 34)
        btn_add.setToolTip("添加分级（Insert）")
        btn_add.clicked.connect(self._add_level)
        side.addWidget(btn_add)
        side.addStretch(1)
        row.addLayout(side)
        self._body.addLayout(row, 1)
        button_row = QHBoxLayout()
        add_dialog_buttons(
            button_row,
            [
                DialogButtonSpec(CANCEL_TEXT, "reject", on_click=self.reject),
                DialogButtonSpec(OK_TEXT, "accept", on_click=self._accept),
            ],
        )
        self._body.addLayout(button_row)
        self._ei_names = project_io.component_library().names("Ei")

    def _fill(self) -> None:
        self._loading = True
        try:
            levels = list(self._work.levels)
            self._level_table.setRowCount(len(levels))
            for row_index, level in enumerate(levels):
                check = QTableWidgetItem()
                check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
                check.setCheckState(Qt.CheckState.Checked if level.h >= 0 else Qt.CheckState.Unchecked)
                self._level_table.setItem(row_index, 0, check)
                # 旧版 FlashdGVCpntRow：均分级显示“均分高度”且只读
                h_item = QTableWidgetItem("均分高度" if level.h < 0 else f"{level.h:g}")
                if level.h < 0:
                    h_item.setFlags(h_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._level_table.setItem(row_index, 1, h_item)
                self._level_table.setItem(row_index, 2, QTableWidgetItem(f"{level.step_width:g}"))
                component = level.components[0] if level.components else None
                cat_combo = QComboBox()
                cat_combo.addItems(self._ei_names)
                cat_combo.setCurrentText(level.name)
                cat_combo.currentTextChanged.connect(
                    lambda text, lv=level: self._on_level_category(lv, text)
                )
                self._level_table.setCellWidget(row_index, 3, cat_combo)
                describe_item = QTableWidgetItem(describe_component(component))
                describe_item.setFlags(describe_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                describe_item.setToolTip("双击编辑围护形式")
                self._level_table.setItem(row_index, 4, describe_item)
        finally:
            self._loading = False

    def _levels(self) -> list[EnclosureLevel]:
        return list(self._work.levels)

    def _snapshot_levels(self) -> list[dict]:
        """分级子树快照：级字段 + 级构件（名称、公式、参数），取消恢复用。"""
        snaps: list[dict] = []
        for level in self._levels():
            component = level.components[0] if level.components else None
            snaps.append(
                {
                    "name": level.name,
                    "h": level.h,
                    "step_width": level.step_width,
                    "component": None
                    if component is None
                    else {
                        "name": component.name,
                        "formula": component.formula,
                        "params": [(param.key, param.value) for param in component.params],
                    },
                }
            )
        return snaps

    def reject(self) -> None:  # noqa: N802 - Qt 命名
        """取消修改：把分级子树恢复为进入窗体时的样子。

        只写会话不落库——主窗体确认时随之生效、主窗体取消时随会话回滚。
        """
        from sqlalchemy import select

        session = orm.session()
        # 级列表直接按 DB 查（级集合在编辑过程中可能陈旧）；级联删除级构件与参数
        levels = session.scalars(
            select(EnclosureLevel)
            .where(EnclosureLevel.work_id == self._work.id)
            .order_by(EnclosureLevel.order_no)
        ).all()
        for level in levels:
            session.delete(level)
        session.flush()
        for order_no, snap in enumerate(self._level_backup):
            level = EnclosureLevel(
                work_id=self._work.id,
                name=snap["name"],
                h=snap["h"],
                step_width=snap["step_width"],
                order_no=order_no,
            )
            session.add(level)
            session.flush()
            component = snap["component"]
            if component is not None:
                rebuilt = Component(
                    name=component["name"],
                    formula=component["formula"],
                    enclosure_level_id=level.id,
                )
                for key, value in component["params"]:
                    rebuilt.params.append(ComponentParam(key=key, value=value))
                session.add(rebuilt)
        session.flush()
        session.expire(self._work)  # 让 levels 集合与恢复结果一致
        super().reject()

    def _add_level(self) -> None:
        # BTNadd（FormEcls）：新级加在最后
        self._insert_level()

    def _repair_levels(self) -> None:
        """补齐缺失级构件的历史行（旧版不变量：mcEclsCpnt 构造即带模板构件）。

        早期版本新增分级只建了级行没挂构件，描述为空且双击无法编辑；打开
        窗体时按级名从构件库补齐，级名不在库中时取库第一项。
        """
        from sqlalchemy import select

        library = project_io.component_library()
        names = library.names("Ei")
        session = orm.session()
        dirty = False
        # 级列表直接按 DB 查（expire_on_commit=False，work.levels 集合可能陈旧）
        levels = session.scalars(
            select(EnclosureLevel)
            .where(EnclosureLevel.work_id == self._work.id)
            .order_by(EnclosureLevel.order_no)
        ).all()
        for level in levels:
            if level.components:
                continue
            name = level.name if library.template("Ei", level.name) else (names[0] if names else "")
            if not name:
                continue
            project_io.component_from_template(
                session, library, "Ei", name, enclosure_level_id=level.id
            )
            orm.session().expire(level)  # expire_on_commit=False：让 components 集合重载
            dirty = True
        if dirty:
            orm.session().expire(self._work)

    def _insert_level(self, position: int | None = None) -> None:
        """InsertCpnt（FormEcls）：新增一级（默认加最后，Insert 键插到当前行前）。

        旧版 new mcEclsCpnt(Ecpnti.First().Key)：新级自带按模板复制的构件，
        描述列随即有内容、双击即可编辑。
        """
        library = project_io.component_library()
        names = library.names("Ei")
        levels = self._levels()
        if position is None or position < 0 or position > len(levels):
            position = len(levels)
        for item in levels:
            if item.order_no >= position:
                item.order_no += 1
        session = orm.session()
        level = EnclosureLevel(
            work_id=self._work.id,
            name=names[0] if names else "放坡",
            h=-1.0,
            step_width=1.0,
            order_no=position,
        )
        session.add(level)
        session.flush()
        if names and library.template("Ei", names[0]) is not None:
            project_io.component_from_template(
                session, library, "Ei", names[0], enclosure_level_id=level.id
            )
        session.expire(self._work)  # 让 levels 集合包含新行
        self._fill()

    def _delete_levels(self) -> None:
        """KeyUp Delete（FormEcls）：删除选中行，至少保留一级。"""
        rows = sorted({index.row() for index in self._level_table.selectedIndexes()}, reverse=True)
        if not rows:
            row = self._level_table.currentRow()
            rows = [row] if row >= 0 else []
        if not rows:
            return
        levels = self._levels()
        if len(rows) >= len(levels):
            FramelessMessageBox.information(self, "提示", "至少需要一级围护做法。")
            return
        for row in rows:
            orm.session().delete(levels[row])
        orm.session().flush()
        orm.session().expire(self._work)
        for index, level in enumerate(self._levels()):
            level.order_no = index
        orm.session().flush()  # expire 重载不做 autoflush，先写进事务
        self._fill()

    def _on_level_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        levels = self._levels()
        if item.row() >= len(levels):
            return
        level = levels[item.row()]
        if item.column() == 0:  # 固定高度勾选
            level.h = 1.0 if item.checkState() == Qt.CheckState.Checked else -1.0
        elif item.column() == 1:
            try:
                level.h = float(item.text() or -1)
            except ValueError:
                pass
        elif item.column() == 2:
            try:
                level.step_width = float(item.text() or 0)
            except ValueError:
                pass
        else:
            return
        self._fill()

    def _on_level_category(self, level: EnclosureLevel, text: str) -> None:
        """ColEclsCat（FormEcls）：级构件按库模板重建（旧版 tmEC.Cpnt = Ecpnti[value]）。"""
        if self._loading or level.name == text or not text:
            return
        library = project_io.component_library()
        if library.template("Ei", text) is None:
            return
        level.name = text
        old = level.components[0] if level.components else None
        if old is not None:
            orm.session().delete(old)
        project_io.component_from_template(
            orm.session(), library, "Ei", text, enclosure_level_id=level.id
        )
        orm.session().expire(level)  # 让 components 集合重载新构件
        # expire 重载不做 autoflush，先把级名等未 flush 修改写进事务
        orm.session().flush()
        self._fill()

    def _on_level_double_clicked(self, row: int, column: int) -> None:
        """CellDoubleClick（FormEcls）：双击“围护形式描述”打开构件编辑器。"""
        if self._loading or column != 4:
            return
        levels = self._levels()
        if row < 0 or row >= len(levels):
            return
        component = levels[row].components[0] if levels[row].components else None
        if component is None:
            return
        dialog = ComponentEditDialog(component, self)
        if dialog.exec() and dialog.saved:
            self._fill()

    def save(self) -> None:
        enclosure = orm.session().get(PcpEnclosure, self._work.enclosure_id)
        works = enclosure.works_sorted() if enclosure else []
        if self._work in works:
            for index, item in enumerate(works):
                item.order_no = index


class _LevelTable(CellFillTable):
    """做法分级表格：Insert 插入行 / Delete 删除选中行（原版 dGVCpnt_KeyUp）。"""

    insert_requested = Signal()
    delete_requested = Signal()

    def __init__(self) -> None:
        super().__init__(0, 5)
        self.setHorizontalHeaderLabels(["固定", "高度m", "平台单侧宽", "围护类型", "围护形式描述"])
        # 固定列宽（可拖动）：表格不随窗体宽度拉伸，右侧留白 / 窄时出横向滚动条
        fixed_width_behavior(self)
        self.setColumnWidth(0, 48)
        self.setColumnWidth(1, 76)
        self.setColumnWidth(2, 90)
        self.setColumnWidth(3, 130)
        self.setColumnWidth(4, 220)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.verticalHeader().setDefaultSectionSize(32)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() == Qt.Key.Key_Insert:
            self.insert_requested.emit()
            return
        if event.key() == Qt.Key.Key_Delete:
            self.delete_requested.emit()
            return
        super().keyPressEvent(event)


class ComponentEditDialog(PrincipleSubDialog):
    """构件编辑器（旧版 FormCpntEdit）：左「参数」表（A~Z），右「公式」表
    （内部键统一 FA~FZ，行头只显示 1、2、3…；围护 / 支撑只靠显示名类别
    区分），两个板块各用圆角线框框住，底部确认/取消修改。

    参数表行头显示参数键（A~Z），公式表行头显示序号（1、2、3…，真实键
    藏在行头 UserRole 里），行尾带「+ / -」按钮列（管材面板同款）：
    参数表与公式表都允许用户增删行。公式表的「类别 / 名称 / 单位」三列在
    库内仍拼成 ``类别|名称|单位`` 作为定额键（计算与导出沿用该格式）。

    参数表右键（旧版 dGVparam 的 ``CMS`` 菜单）：光标所在行的参数名若是钢制品
    类型（钢板桩型号 / 支撑延米重量 kg/m / 钢围檩延米重量 kg/m / 工法桩轴数 轴
    / 型钢延米重量 kg/m），列出该类型的型号，选中后把型号对应的参数值写进
    同名的「值」格（选钢板桩型号顺带填单桩宽度 / 桩中心间隔 / 单桩延米重量；
    「单桩延米重量 kg/m」行也能调出同一份钢板桩型号菜单，
    见 :mod:`app.services.steel_products`）。其余行右键不弹菜单。

    悬空引用（方案三）：公式引用了已不存在的参数键时，该公式单元格标红并
    以悬停提示列出缺失键，计算按 0（引擎既有语义）；新增参数取最小未占用
    且未被任何公式引用的字母，避免旧公式误绑到新参数。
    """

    #: (表键, 数据列表头)；末列固定为空表头，留给「+ / -」按钮列。
    #: "Q" = 公式表（内部键 FA~FZ，行头显示 1、2、3…）
    _GROUPS = (
        ("", ("名称", "单位", "值")),
        ("Q", ("类别", "名称", "单位", "计算公式")),
    )
    #: 各表用于铺满面板宽度的列（按钮列固定宽，不参与拉伸）
    _STRETCH_COLUMNS = {"": 2, "Q": 3}
    #: 各表「公式 / 参数值」所在列（悬空引用检查读取这里）
    _EXPRESSION_COLUMNS = {"": 2, "Q": 3}
    #: 参数键字母表（参数表 A~Z，公式表 FA~FZ）
    _ALPHABET = tuple(chr(code) for code in range(ord("A"), ord("Z") + 1))
    #: 公式里的函数 / 常量名（允许出现，不算“不存在的参数”）
    _FORMULA_NAMES = frozenset(
        {
            "HEIGHT", "WIDTH", "COUNT", "SIDES",
            "ABS", "ROUND", "ROUNDUP", "SQRT", "CEIL", "CEILING", "SIN", "COS", "PI",
        }
    )
    #: 参数键形态：1~2 个大写字母（A~Z / FA~FZ）
    _KEY_PATTERN = re.compile(r"^[A-Z]{1,2}$")
    #: 悬空引用告警色（浅色 / 深色主题下都足够醒目）
    _WARN_COLOR = QColor("#d93025")

    def __init__(self, component: Component, parent: QWidget | None = None) -> None:
        super().__init__("构件编辑器", parent)
        # 宽度加宽（940 → 1400）+ 公式面板占比提高（2:3 → 2:6）+ 参数面板
        # 最小宽度 420：计算公式列拉长为原来的三倍以上，长算式不再频繁出
        # 横向滚动；参数面板的「值」列也能完整显示
        self.resize(1400, 480)
        self._component = component
        self._tables: dict[str, QTableWidget] = {}
        self._buttons: dict[str, RowButtonColumn] = {}
        self._loading = False
        self._warn_updating = False
        self._deleted_keys: set[str] = set()
        self._build()
        self._fill()

    def _build(self) -> None:
        grid = QGridLayout()
        grid.setSpacing(6)
        boxes: dict[str, QGroupBox] = {}
        for prefix, headers in self._GROUPS:
            # 末列空表头 = 按钮列（「+」在表头格，行尾「-」删行）
            table = CellFillTable(0, len(headers) + 1)
            table.setHorizontalHeaderLabels([*headers, ""])
            fixed_width_behavior(table)
            # 行头最后一节也要保留右分割线（主题里 :last 会裁掉它）
            table.verticalHeader().setProperty("headerKind", "vertical")
            table.verticalHeader().setDefaultSectionSize(28)
            table.itemChanged.connect(
                lambda item, p=prefix: self._on_item_changed(p, item)
            )
            if prefix == "":
                # 参数表右键选钢制品（旧版 dGVparam.ContextMenuStrip = CMS）
                table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                table.customContextMenuRequested.connect(self._on_param_context_menu)
            self._tables[prefix] = table

            buttons = RowButtonColumn(
                table,
                add_tooltip="新增一行",
                delete_tooltip="删除该行",
            )
            if prefix == "":
                buttons.add_clicked.connect(lambda: self._add_row(""))
            else:
                # 公式统一 F 键：新增行固定取下一个 FA~FZ
                buttons.add_clicked.connect(lambda: self._add_row("F"))
            buttons.delete_clicked.connect(
                lambda row, p=prefix: self._delete_row(p, row)
            )
            buttons.attach()
            self._buttons[prefix] = buttons

            # 按钮列固定宽；另一列用 Stretch 铺满面板（本窗体是全项目
            # 「表格不随父控件拉伸」约定的例外，不能右侧留整块空白）
            table.horizontalHeader().setSectionResizeMode(
                self._STRETCH_COLUMNS[prefix], QHeaderView.ResizeMode.Stretch
            )
            if prefix == "":
                table.setColumnWidth(0, 120)
                table.setColumnWidth(1, 60)
            else:
                table.setColumnWidth(0, 90)
                table.setColumnWidth(1, 150)
                table.setColumnWidth(2, 60)

            # 每个表格套一个圆角线框（与地基处理原则窗体的「管道基础 /
            # 换填层」同款 QGroupBox）
            box = QGroupBox("参数" if prefix == "" else "公式")
            box_layout = QVBoxLayout(box)
            box_layout.addWidget(table, 1)
            boxes[prefix] = box

        grid.addWidget(boxes[""], 0, 0)
        grid.addWidget(boxes["Q"], 0, 1)
        # 公式面板拿大头（2:6）：计算公式列是Stretch列，面板越宽公式列越宽；
        # 参数面板设最小宽度（名称120 + 单位60 + 按钮列 + 值列 ≥ 200），
        # 「值」列完整显示、不出现横向滚动条
        grid.setColumnStretch(0, 2)
        grid.setColumnStretch(1, 6)
        grid.setColumnMinimumWidth(0, 420)
        grid.setRowStretch(0, 1)
        self._body.addLayout(grid, 1)

    # ------------------------------------------------------------------ 数据
    @staticmethod
    def _split_quantity_display(display: str) -> tuple[str, str, str]:
        """``类别|名称|单位`` → 三列；缺段按空字符串补齐（兼容旧库两段 / 一段）。"""
        parts = (display or "").split("|")
        if len(parts) >= 3:
            return parts[0], parts[1], parts[2]
        if len(parts) == 2:
            return parts[0], parts[1], ""
        return "", parts[0] if parts else "", ""

    @staticmethod
    def _split_param_display(display: str) -> tuple[str, str]:
        """参数显示名 ``名称 单位`` →（名称, 单位）；无空格时整串即名称。"""
        text = (display or "").strip()
        name, separator, unit = text.rpartition(" ")
        if not separator:
            return text, ""
        return name, unit

    @staticmethod
    def _row_key(table: QTableWidget, row: int) -> str:
        """行头隐藏的真实键（公式表行头显示序号，键存 UserRole）。"""
        header = table.verticalHeaderItem(row)
        if header is None:
            return ""
        key = header.data(Qt.ItemDataRole.UserRole)
        return str(key) if key else header.text()

    def _fill(self) -> None:
        from app.core.calc.engine import load_params

        self._loading = True
        try:
            params = load_params(self._component)
            groups: dict[str, list[tuple[str, str, str]]] = {
                prefix: [] for prefix, _headers in self._GROUPS
            }
            for key, (display, expression) in params.items():
                # 旧版 FlashdGV：长度 2 且 F 开头的进公式表，其余进参数表
                prefix = "Q" if key.startswith("F") and len(key) == 2 else ""
                groups[prefix].append((key, display, expression))
            # 公式表按公式键顺序排列（FA、FB…；围护 / 支撑只看类别列）
            groups["Q"].sort(key=lambda row: row[0])
            for prefix, table in self._tables.items():
                self._buttons[prefix].clear_row_buttons()
                rows = groups[prefix]
                table.setRowCount(len(rows))
                for index, (key, display, expression) in enumerate(rows):
                    # 公式表行头只显示 1、2、3…：键不再是用户可读/可引用的标识
                    header = QTableWidgetItem(str(index + 1) if prefix else key)
                    header.setData(Qt.ItemDataRole.UserRole, key)
                    table.setVerticalHeaderItem(index, header)
                    if prefix == "":
                        name, unit = self._split_param_display(display)
                        table.setItem(index, 0, QTableWidgetItem(name))
                        table.setItem(index, 1, QTableWidgetItem(unit))
                        table.setItem(index, 2, QTableWidgetItem(expression))
                    else:
                        category, name, unit = self._split_quantity_display(display)
                        table.setItem(index, 0, QTableWidgetItem(category))
                        table.setItem(index, 1, QTableWidgetItem(name))
                        table.setItem(index, 2, QTableWidgetItem(unit))
                        table.setItem(index, 3, QTableWidgetItem(expression))
                    self._buttons[prefix].add_row_button(index)
        finally:
            self._loading = False
        self._refresh_formula_warnings()

    # -------------------------------------------------------- 钢制品（右键）
    def _param_display_name(self, row: int) -> str:
        """参数表某行的显示名 ``名称 单位``（与库内存储格式一致，用于匹配类型）。"""
        table = self._tables[""]
        name_item = table.item(row, 0)
        unit_item = table.item(row, 1)
        name = name_item.text().strip() if name_item else ""
        unit = unit_item.text().strip() if unit_item else ""
        return f"{name} {unit}".strip()

    def _steel_products_for_row(self, row: int) -> tuple[SteelProduct, ...]:
        """该行参数名对应的钢制品候选（旧版 SelectionChanged 里的类型过滤）。"""
        return products_of(kind_for_param(self._param_display_name(row)))

    def _on_param_context_menu(self, position) -> None:
        """参数表右键：按光标所在行列出可选型号（旧版 dGVparam 的 CMS 菜单）。

        该行不是钢制品行时**不弹菜单**（右键无反应）：旧版是一个空菜单，点了
        只有一块白框，反而像界面坏了。
        """
        table = self._tables[""]
        row = table.rowAt(position.y())
        if row < 0:
            return
        products = self._steel_products_for_row(row)
        if not products:
            return
        menu = self._build_steel_menu(products)
        menu.exec(table.viewport().mapToGlobal(position))

    def _build_steel_menu(self, products: tuple[SteelProduct, ...]) -> QMenu:
        """型号菜单：型号名作菜单项，悬停给出重量 / 宽度 / 轴数。"""
        menu = QMenu(self._tables[""])
        menu.setToolTipsVisible(True)
        for product in products:
            action = menu.addAction(product.name)
            action.setToolTip(product.detail())
            action.triggered.connect(
                lambda _checked=False, item=product: self._apply_steel_product(item)
            )
        return menu

    def _apply_steel_product(self, product: SteelProduct) -> None:
        """把型号的参数值写进同名的参数行「值」列（旧版 CMS_ItemClicked 的回填）。

        只覆盖参数表里已有的行：旧版同样如此（缺行由构件库模板带出，用户可
        自行用行尾「+」补）。
        """
        table = self._tables[""]
        column = self._EXPRESSION_COLUMNS[""]
        values = product.param_values()
        for row in range(table.rowCount()):
            display = self._param_display_name(row)
            if display not in values:
                continue
            item = table.item(row, column)
            if item is None:
                item = QTableWidgetItem("")
                table.setItem(row, column, item)
            item.setText(values[display])

    # ------------------------------------------------------------------ 增删
    def _next_key(self, prefix: str) -> str | None:
        """该表下一个可用键：最小未占用、且未被任何公式引用（方案三）。"""
        used = {param.key for param in self._component.params}
        used |= self._deleted_keys
        for table in self._tables.values():
            for row in range(table.rowCount()):
                key = self._row_key(table, row)
                if key:
                    used.add(key)
        referenced = self._referenced_identifiers()
        if prefix == "":
            candidates = self._ALPHABET
        else:
            candidates = tuple("F" + letter for letter in self._ALPHABET)
        for key in candidates:
            if key not in used and key not in referenced:
                return key
        return None

    def _add_row(self, prefix: str) -> None:
        key = self._next_key(prefix)
        if key is None:
            FramelessMessageBox.information(
                self, "提示", "该表已没有可用的参数键（已被现有行或公式占用）。"
            )
            return
        table_key = "" if prefix == "" else "Q"
        table = self._tables[table_key]
        row = table.rowCount()
        table.insertRow(row)
        header = QTableWidgetItem(str(row + 1) if table_key == "Q" else key)
        header.setData(Qt.ItemDataRole.UserRole, key)
        table.setVerticalHeaderItem(row, header)
        for column in range(table.columnCount() - 1):
            table.setItem(row, column, QTableWidgetItem(""))
        # 行号变化会让已绑定行号的「-」按钮失效，统一按新行号重建
        self._rebuild_row_buttons(table_key)
        table.setCurrentCell(row, 0)
        table.scrollToItem(table.item(row, 0))
        self._refresh_formula_warnings()

    def _delete_row(self, prefix: str, row: int) -> None:
        table = self._tables[prefix]
        if row < 0 or row >= table.rowCount():
            return
        key = self._row_key(table, row)
        table.removeRow(row)
        if key:
            # 只记下待删键，真正删库留到「确定」：单机关闭子窗体（取消）
            # 不得把参数悄悄从工程里删掉
            self._deleted_keys.add(key)
        # 「-」回调闭包按行号绑定，删行后后续行的按钮必须按新行号重建
        self._rebuild_row_buttons(prefix)
        self._refresh_formula_warnings()

    def _rebuild_row_buttons(self, prefix: str) -> None:
        table = self._tables[prefix]
        buttons = self._buttons[prefix]
        buttons.clear_row_buttons()
        for row in range(table.rowCount()):
            buttons.add_row_button(row)

    # -------------------------------------------------------------- 悬空引用
    def _defined_keys(self) -> set[str]:
        keys: set[str] = set()
        for table in self._tables.values():
            for row in range(table.rowCount()):
                key = self._row_key(table, row)
                if key:
                    keys.add(key)
        return keys

    def _referenced_identifiers(self) -> set[str]:
        """当前编辑内容里被引用的参数键（参数值 / 工程量公式 / 描述公式）。"""
        texts = [self._component.formula or ""]
        for prefix, table in self._tables.items():
            column = self._EXPRESSION_COLUMNS[prefix]
            for row in range(table.rowCount()):
                item = table.item(row, column)
                if item is not None:
                    texts.append(item.text())
        return {
            identifier
            for text in texts
            for identifier in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text or "")
        }

    def _missing_identifiers(self, expression: str) -> list[str]:
        """公式里引用了但当前表中不存在的参数键（只认 A~Z / FA~FZ）。"""
        defined = self._defined_keys()
        missing: list[str] = []
        for identifier in sorted(set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expression or ""))):
            if identifier.upper() in self._FORMULA_NAMES:
                continue
            if not self._KEY_PATTERN.match(identifier):
                continue
            if identifier not in defined:
                missing.append(identifier)
        return missing

    def _on_item_changed(self, prefix: str, item: QTableWidgetItem) -> None:
        if self._loading or self._warn_updating:
            return
        self._refresh_formula_warnings()

    def _refresh_formula_warnings(self) -> None:
        """工程量公式引用不存在的参数时标红并给出提示；引用修正后自动恢复。"""
        if self._loading or self._warn_updating:
            return
        table = self._tables["Q"]
        column = self._EXPRESSION_COLUMNS["Q"]
        self._warn_updating = True
        try:
            for row in range(table.rowCount()):
                item = table.item(row, column)
                if item is None:
                    continue
                missing = self._missing_identifiers(item.text())
                if missing:
                    item.setForeground(self._WARN_COLOR)
                    item.setToolTip("引用了不存在的参数：" + "、".join(missing))
                else:
                    item.setData(Qt.ItemDataRole.ForegroundRole, None)
                    item.setToolTip("")
        finally:
            self._warn_updating = False

    # ------------------------------------------------------------------ 保存
    def save(self) -> None:
        component = self._component
        existing = {param.key: param for param in component.params}
        present_keys: set[str] = set()
        for prefix, table in self._tables.items():
            expression_column = self._EXPRESSION_COLUMNS[prefix]
            for index in range(table.rowCount()):
                key = self._row_key(table, index)
                if not key:
                    continue
                present_keys.add(key)
                expression_item = table.item(index, expression_column)
                expression = expression_item.text().strip() if expression_item else ""
                if prefix == "":
                    name_item = table.item(index, 0)
                    unit_item = table.item(index, 1)
                    name = name_item.text().strip() if name_item else ""
                    unit = unit_item.text().strip() if unit_item else ""
                    display = f"{name} {unit}".strip()
                    empty = name == "" and unit == "" and expression == ""
                else:
                    category_item = table.item(index, 0)
                    name_item = table.item(index, 1)
                    unit_item = table.item(index, 2)
                    category = category_item.text().strip() if category_item else ""
                    name = name_item.text().strip() if name_item else ""
                    unit = unit_item.text().strip() if unit_item else ""
                    display = "|".join([category, name, unit])
                    empty = category == "" and name == "" and unit == "" and expression == ""
                if empty:
                    if key in existing:
                        self._drop_param(existing.pop(key))
                    continue
                if key in existing:
                    existing[key].value = f"{display}|{expression}"
                else:
                    component.params.append(ComponentParam(key=key, value=f"{display}|{expression}"))
        # 点「确定」才真正删除被「-」移除的参数行
        for key in self._deleted_keys:
            if key not in present_keys and key in existing:
                self._drop_param(existing.pop(key))

    def _drop_param(self, param: ComponentParam) -> None:
        """立即从构件参数集合移除（delete-orphan 级联删库，取消则整体回滚）。"""
        if param in self._component.params:
            self._component.params.remove(param)
        else:
            orm.session().delete(param)


class _DepthTable(CellFillTable):
    """埋深档表：Insert 加一档（有选中行时插到其下方）/ Delete 删除选中行
    （围护做法表同款按键）。"""

    insert_requested = Signal()
    delete_requested = Signal()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() == Qt.Key.Key_Insert:
            self.insert_requested.emit()
            return
        if event.key() == Qt.Key.Key_Delete:
            self.delete_requested.emit()
            return
        super().keyPressEvent(event)


class WidthEditDialog(FramelessDialog):
    """面宽原则编辑（旧版 FormWorkWidth，v4 起独立成原则）。

    「按工作面宽度计算 / 按沟槽总宽度计算」是**二选一的计算口径**（旧版沟槽
    宽度单选 WorkWidth / B）：同一时刻只有一种口径决定槽底宽。因此用分段控件
    选择而不是 tab——tab 暗示两页并存、可并列浏览，与“选一个”的语义不符。

    宽度表按管径分档（1.0 口径）：「开槽埋管」圆角线框内是分段控件 + 口径
    说明 + 四类管道各一张的管径档表（从左到右，围护做法表同款表达：管径范围 /
    宽度，其中「管径 mm」与「范围」两列表头合并成一格「管径范围 mm」，
    见 MergedHeaderCell；四张表并排，列宽按可视区自动收窄到一屏放得下，
    默认不出横向滚动条，见 _fit_dn_columns；首行管径恒 0 只读、范围列 =
    下一行管径、末行 +∞ 只读，范围列可编辑（改范围即改下一行的管径，两格联动），
    行尾「-」删行；「+」有选中单元格时插到该行下方、管径取上下两行起点的平均值、
    宽度沿用上一行，无选中时追加到表尾），新建原则即按 GB 50268 数值按管径范围压缩预填（宽度相同的
    相邻档合并，如刚性接口默认 4 档）。包封埋管 / 箱涵-管廊**不分档、
    恒按工作面宽方式**参与槽底宽推算（无论选哪种口径），用线框之外的常驻
    文本框编辑。两张表的数据都照常保存，切回另一种口径立即生效。
    """

    #: (分段按钮文字, 表 kind, 行内说明, 说明 tooltip)
    _MODES = (
        (
            "按工作面宽度计算",
            WIDTH_KIND_WORK,
            "槽底宽 = 断面宽 + 2 ×（壁厚 + 工作面加宽 + 工作面），单侧工作面宽按管径取档",
            "四类管道按第一根管的管径（向百位取整）匹配管径档取单侧工作面宽；\n"
            "包封埋管 / 箱涵-管廊不分档、恒按工作面宽方式，取下方常驻文本框值。\n"
            "另一张沟槽宽度表的数据仍会保存，切回即生效。",
        ),
        (
            "按沟槽总宽度计算",
            WIDTH_KIND_GROOVE_B,
            "槽底宽直接取沟槽宽度表档位值，不再叠加工作面宽",
            "四类管道按管径匹配档位：槽底宽直接取表值；\n"
            "包封埋管 / 箱涵-管廊不受此口径影响，恒按 断面宽 + 2 ×（壁厚 + 工作面加宽 + 工作面）推算（下方常驻文本框）。\n"
            "另一张工作面宽度表的数据仍会保存，切回即生效。",
        ),
    )

    _COL_DN, _COL_RANGE, _COL_WIDTH = range(3)

    def __init__(self, width_id: int, parent: QWidget | None = None) -> None:
        super().__init__(parent, "工作面宽原则编辑")
        self.resize(1180, 600)
        self._width_id = width_id
        self._loading = False
        self._refreshing = False
        self._mode_index = 0
        #: kind -> [(管径档表, 类别), …]（四张表从左到右）
        self._tables: dict[str, list[tuple[_DepthTable, str]]] = {}
        #: 管径档表 -> 行尾按钮列
        self._row_buttons: dict[_DepthTable, RowButtonColumn] = {}
        #: 管径档表 -> 「管径范围 mm」合并表头格
        self._dn_headers: dict[_DepthTable, MergedHeaderCell] = {}
        #: 管径档表的 viewport -> 表（可视区一变就按新宽度重压列宽）
        self._fit_viewports: dict[QWidget, _DepthTable] = {}
        #: 管径档表 -> 上次压列宽时的可视区宽度（只按“宽度变了”重压，
        #: 滚动条出现 / 消失只改高度，不算）
        self._fit_widths: dict[_DepthTable, int] = {}
        #: 包封埋管 / 箱涵-管廊工作面宽（单值，堆叠页之外常驻）
        self._encased_edit: QLineEdit | None = None
        self._box_gallery_edit: QLineEdit | None = None
        self._build_ui()
        self._fill()

    # ------------------------------------------------------------------ 界面
    def _build_ui(self) -> None:
        root = self.bodyLayout()
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("原则名称:"))
        self._name = QLineEdit()
        name_row.addWidget(self._name, 1)
        root.addLayout(name_row)

        # 「开槽埋管」线框（与下方包封/箱涵面板同款圆角线框，标题在左上角）：
        # 计算方式分段控件（旧版 grooveWidth 单选，选中段即取值口径）+ 口径
        # 说明 + 四张管径档表都在框内；两种口径的差别写在分段控件右侧的说明里
        trench_box = QGroupBox("开槽埋管")
        trench_layout = QVBoxLayout(trench_box)
        trench_layout.setSpacing(6)
        mode_row = QHBoxLayout()
        mode_row.setSpacing(10)
        mode_row.addWidget(self._build_mode_control())
        self._mode_hint = QLabel()
        self._mode_hint.setProperty("role", "hint")
        # 说明永不参与撑宽：横向 sizeHint 忽略，窗口变窄时右侧截断而不是把窗体顶宽
        self._mode_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        mode_row.addWidget(self._mode_hint, 1)
        trench_layout.addLayout(mode_row)

        # 堆叠页：只显示当前口径的宽度表
        self._stack = QStackedWidget()
        for _title, kind, _desc, _tip in self._MODES:
            self._stack.addWidget(self._build_kind_page(kind))
        trench_layout.addWidget(self._stack, 1)
        root.addWidget(trench_box, 1)

        # 包封埋管 / 箱涵-管廊（单值，不分档）：与分段控件同层级、堆叠页之外的
        # 常驻面板——无论选哪种计算方式，这两种构件的槽底宽都恒按工作面宽方式
        # 推算（断面宽 + 2×(壁厚 0 + 工作面加宽 + 工作面宽)），不认沟槽宽度表
        box = QGroupBox("包封埋管 / 箱涵-管廊（恒按工作面宽计算）")
        form = QFormLayout(box)
        self._encased_edit = QLineEdit()
        self._encased_edit.setValidator(QDoubleValidator(0.0, 100000.0, 2, self._encased_edit))
        self._encased_edit.setToolTip(
            "包封埋管的单侧工作面宽 mm；槽底宽 = 断面宽 + 2 ×（壁厚 0 + 工作面加宽 + 工作面宽），"
            "两种计算方式下都按此式推算"
        )
        form.addRow("包封埋管工作面宽 mm", self._encased_edit)
        self._box_gallery_edit = QLineEdit()
        self._box_gallery_edit.setValidator(QDoubleValidator(0.0, 100000.0, 2, self._box_gallery_edit))
        self._box_gallery_edit.setToolTip(
            "箱涵-管廊的单侧工作面宽 mm；槽底宽 = 断面宽 + 2 ×（壁厚 0 + 工作面加宽 + 工作面宽），"
            "两种计算方式下都按此式推算"
        )
        form.addRow("箱涵-管廊工作面宽 mm", self._box_gallery_edit)
        root.addWidget(box)

        button_row = QHBoxLayout()
        btn_reset = QPushButton("恢复当前方式默认")
        btn_reset.setToolTip("把当前计算方式对应的宽度表恢复为 GB 50268 默认矩阵；另一张表与包封/箱涵文本框不动。")
        btn_reset.clicked.connect(self._reset_current)
        button_row.addWidget(btn_reset)
        # 标准按钮行（确定/取消）：顺序、默认按钮、对齐按平台规范，
        # 见 widgets/platform_buttons.py
        add_dialog_buttons(
            button_row,
            [
                DialogButtonSpec(CANCEL_TEXT, "reject", on_click=self.reject),
                DialogButtonSpec(OK_TEXT, "accept", on_click=self._confirm),
            ],
        )
        root.addLayout(button_row)

        self._set_mode(0)

    def _build_kind_page(self, kind: str) -> QWidget:
        """一个口径页：四张管径档表从左到右（GB 50268 数值按管径范围预填）。"""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(4, 4, 4, 4)

        tables_row = QHBoxLayout()
        tables_row.setSpacing(8)
        self._tables[kind] = []
        for category in _WIDTH_DN_CATEGORIES:
            host = QWidget()
            host_layout = QVBoxLayout(host)
            host_layout.setContentsMargins(0, 0, 0, 0)
            host_layout.setSpacing(2)
            title = QLabel(category)
            title.setProperty("role", "hint")
            host_layout.addWidget(title)
            # 3 列数据 + 1 列行尾「-」按钮（RowButtonColumn.attach 钉最后一列）
            table = _DepthTable(0, 4)
            table.setHorizontalHeaderLabels(["管径 mm", "范围", "宽度 mm", ""])
            # 管径 / 范围两列表示一段管径区间：表头合成一格「管径范围 mm」，
            # 数据区仍是两列（左列区间起点、右列区间终点，见 MergedHeaderCell）
            self._dn_headers[table] = MergedHeaderCell(
                table,
                self._COL_DN,
                2,
                tooltip="管径范围 mm：左列区间起点、右列区间终点（末行 +∞）",
            )
            table.verticalHeader().setVisible(False)
            table.verticalHeader().setDefaultSectionSize(24)
            fixed_width_behavior(table)
            table.itemChanged.connect(
                lambda item, t=table: self._on_depth_cell_changed(t, item.row(), item.column())
            )
            table.insert_requested.connect(lambda t=table: self._add_depth_row(t))
            table.delete_requested.connect(lambda t=table: self._delete_depth_rows(t))
            buttons = RowButtonColumn(
                table,
                add_tooltip=f"添加{category}管径档（Insert）",
                delete_tooltip="删除该管径档",
            )
            buttons.add_clicked.connect(lambda t=table: self._add_depth_row(t))
            buttons.delete_clicked.connect(lambda row, t=table: self._delete_depth_row(t, row))
            buttons.attach()
            self._row_buttons[table] = buttons
            # 可视区一变（窗体显示 / 切口径页 / 缩放）就按新宽度重压列宽：
            # 隐藏页的控件拿不到最终几何，只有等它真的被摆好才知道多宽
            self._fit_viewports[table.viewport()] = table
            table.viewport().installEventFilter(self)
            host_layout.addWidget(table, 1)
            tables_row.addWidget(host, 1)
            self._tables[kind].append((table, category))
        layout.addLayout(tables_row)
        return page

    def _build_mode_control(self) -> QWidget:
        """灰底圆角轨道 + 两段互斥按钮（计算方式二选一，样式见 theme.py 分段控件）。"""
        host = QWidget()
        host.setProperty("role", "segment-host")
        host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        seg = QHBoxLayout(host)
        seg.setContentsMargins(2, 2, 2, 2)
        seg.setSpacing(2)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        for index, (title, _kind, _desc, tip) in enumerate(self._MODES):
            button = QPushButton(title)
            button.setProperty("role", "segment-btn")
            button.setCheckable(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setChecked(index == 0)
            button.setToolTip(tip)  # 悬停即看该口径的口径说明（含包封/箱涵的口径说明）
            self._mode_group.addButton(button, index)
            seg.addWidget(button)
        # 只连 idClicked：QTabWidget::currentChanged 那种布局阶段的延迟补发
        # 在这里不存在，切方式不会再触发关窗后的会话重入（早先版本的
        # IllegalStateChangeError / ResourceClosedError 由此而来）
        self._mode_group.idClicked.connect(self._on_mode_clicked)
        return host

    # ------------------------------------------------------------------ 管径档行
    @staticmethod
    def _cell_float(item: QTableWidgetItem | None) -> float:
        try:
            return float(item.text()) if item is not None else 0.0
        except ValueError:
            return 0.0

    def _selected_depth_row(self, table: _DepthTable) -> int | None:
        """当前选中的最后一行（整行多选时取最下面那行）；无选中返回 None。"""
        rows = {index.row() for index in table.selectedIndexes()}
        return max(rows) if rows else None

    def _add_depth_row(self, table: _DepthTable) -> None:
        """「+」/Insert：有选中单元格时插到该行**下方**，管径取上下两行起点的
        平均值（插进原档位之间，范围列随下一行管径自动重算）；无选中时表尾
        加一档，管径取末行 +100（GB 表同款步长）。新档宽度默认沿用上一行的
        数值，插入后选中新行便于继续编辑。"""
        if self._loading:
            return
        anchor = self._selected_depth_row(table)
        if anchor is None:
            row = table.rowCount()
            dn = self._cell_float(table.item(row - 1, self._COL_DN)) + 100
        else:
            row = anchor + 1
            upper_dn = self._cell_float(table.item(anchor, self._COL_DN))
            # 选中末行时下方没有下界：仍按原「末行 +100」追加
            dn = (
                (upper_dn + self._cell_float(table.item(row, self._COL_DN))) / 2.0
                if row < table.rowCount()
                else upper_dn + 100
            )
        # 宽度默认取上一行（插入点上方）的数值，不要留空让用户重填
        upper_width = table.item(row - 1, self._COL_WIDTH)
        width_text = upper_width.text() if upper_width is not None else ""
        table.insertRow(row)
        table.setItem(row, self._COL_DN, QTableWidgetItem(f"{dn:g}"))
        table.setItem(row, self._COL_WIDTH, QTableWidgetItem(width_text))
        self._refresh_ranges(table)
        buttons = self._row_buttons[table]
        buttons.clear_row_buttons()
        for index in range(table.rowCount()):
            buttons.add_row_button(index)
        table.setCurrentCell(row, self._COL_DN)

    def _delete_depth_row(self, table: _DepthTable, row: int) -> None:
        """行尾「-」删该档；每张表至少保留一档（管径 0 = 全程同值）。"""
        if self._loading or table.rowCount() <= 1:
            return
        table.removeRow(row)
        self._refresh_ranges(table)
        buttons = self._row_buttons[table]
        buttons.clear_row_buttons()
        for index in range(table.rowCount()):
            if table.rowCount() > 1:
                buttons.add_row_button(index)
            else:
                buttons.set_row_undeletable(index)

    def _delete_depth_rows(self, table: _DepthTable) -> None:
        """Delete 键：删除选中行（整表至少保留一档）。"""
        if self._loading:
            return
        rows = sorted({index.row() for index in table.selectedIndexes()}, reverse=True)
        for row in rows:
            if table.rowCount() > 1:
                table.removeRow(row)
        self._refresh_ranges(table)
        buttons = self._row_buttons[table]
        buttons.clear_row_buttons()
        for index in range(table.rowCount()):
            if table.rowCount() > 1:
                buttons.add_row_button(index)
            else:
                buttons.set_row_undeletable(index)

    def _refresh_ranges(self, table: _DepthTable) -> None:
        """围护做法表同款“范围”列：下一行管径，末行 +∞；首行管径恒 0 只读。

        范围列除末行「+∞」外都可编辑——它就是下一行的管径，改哪一格另一格
        都跟着变（见 :meth:`_on_depth_cell_changed`）。

        本方法会改单元格文字（再发 itemChanged）：全程按“程序性刷新”处理
        （``_refreshing``，save/restore 兼容嵌套），推算出来的值不再当成用户
        编辑去校验。
        """
        was_refreshing = self._refreshing
        self._refreshing = True
        try:
            for row in range(table.rowCount()):
                dn_item = table.item(row, self._COL_DN)
                if dn_item is None:
                    dn_item = QTableWidgetItem()
                    table.setItem(row, self._COL_DN, dn_item)
                if row == 0:
                    dn_item.setText("0")
                    dn_item.setFlags(dn_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                else:
                    dn_item.setFlags(dn_item.flags() | Qt.ItemFlag.ItemIsEditable)
                next_dn = (
                    self._cell_float(table.item(row + 1, self._COL_DN))
                    if row + 1 < table.rowCount()
                    else None
                )
                range_item = table.item(row, self._COL_RANGE)
                if range_item is None:
                    range_item = QTableWidgetItem()
                    table.setItem(row, self._COL_RANGE, range_item)
                if next_dn is None:
                    # 末行范围恒 +∞（没有下一档），只读
                    range_item.setText("+∞")
                    range_item.setFlags(range_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    range_item.setToolTip("")
                else:
                    range_item.setText(f"{next_dn:g}")
                    range_item.setFlags(range_item.flags() | Qt.ItemFlag.ItemIsEditable)
                    range_item.setToolTip("双击编辑：等于下一行的管径")
        finally:
            self._refreshing = was_refreshing

    def _set_item_text(self, item: QTableWidgetItem, text: str) -> None:
        """程序性改单元格文字：不触发编辑校验（也不重入范围重算）。"""
        was_refreshing = self._refreshing
        self._refreshing = True
        try:
            item.setText(text)
        finally:
            self._refreshing = was_refreshing

    def _on_depth_cell_changed(self, table: _DepthTable, row: int, column: int) -> None:
        if self._loading or self._refreshing:
            return
        if column == self._COL_RANGE:
            self._apply_range_edit(table, row)
            return
        if column != self._COL_DN:
            return
        self._apply_dn_edit(table, row)

    def _apply_dn_edit(self, table: _DepthTable, row: int) -> None:
        """管径编辑：必须是数字、且落在上一档与下一档之间，否则提示并还原。

        档位逐档递增（本档管径 < 本档范围 = 下一档管径）；填大了会把「范围」
        列顶成倒挂。表里没有模型，本档管径的旧值就是**上一行的范围**文字。
        """
        item = table.item(row, self._COL_DN)
        previous_range = table.item(row - 1, self._COL_RANGE) if row > 0 else None
        if item is None or row == 0 or previous_range is None:
            self._refresh_ranges(table)
            return
        lower = self._cell_float(table.item(row - 1, self._COL_DN))
        next_item = table.item(row + 1, self._COL_DN) if row + 1 < table.rowCount() else None
        upper = self._cell_float(next_item) if next_item is not None else None
        value = range_value(item.text())
        error = None
        if value is None:
            error = "管径必须是数字。"
        elif value <= lower or (upper is not None and value >= upper):
            error = range_order_error(
                "管径",
                lower=lower,
                lower_hint="上一档的管径",
                upper=upper,
                upper_hint="本档的范围",
            )
        if error is not None:
            warn_later(self, "管径范围", error)
            # 上一行的范围就是本档管径的旧值（范围列还没重算）
            self._set_item_text(item, previous_range.text())
        else:
            self._set_item_text(item, f"{value:g}")  # 顺手去掉多余空格 / 小数尾零
        self._refresh_ranges(table)

    def _apply_range_edit(self, table: _DepthTable, row: int) -> None:
        """范围列编辑 = 改**下一行**的管径（「范围」就是下一行的起点）。

        末行「+∞」只读、进不到这里；不是数字或越界时提示并还原（不写下一档）。
        """
        item = table.item(row, self._COL_RANGE)
        next_item = table.item(row + 1, self._COL_DN) if row + 1 < table.rowCount() else None
        if item is None or next_item is None:
            self._refresh_ranges(table)
            return
        lower = self._cell_float(table.item(row, self._COL_DN))
        next_next = table.item(row + 2, self._COL_DN) if row + 2 < table.rowCount() else None
        upper = self._cell_float(next_next) if next_next is not None else None
        value = range_value(item.text())
        error = None
        if value is None:
            error = "范围必须是数字。"
        elif value <= lower or (upper is not None and value >= upper):
            error = range_order_error(
                "范围",
                lower=lower,
                lower_hint="本档的管径",
                upper=upper,
                upper_hint="下一档的范围",
            )
        if error is not None:
            warn_later(self, "管径范围", error)
            self._refresh_ranges(table)  # 按管径重算范围列，等于撤销
            return
        self._set_item_text(next_item, f"{value:g}")
        self._refresh_ranges(table)

    # ------------------------------------------------------------------ 数据
    def _width(self) -> PcpWidth | None:
        # expire 后的重载路径不做 autoflush，先把未 flush 的编辑写进事务
        # （flush 不提交，「取消」的回滚仍然整体丢弃），再强制重载 items
        orm.session().flush()
        width = orm.session().get(PcpWidth, self._width_id)
        if width is not None:
            orm.session().expire(width)
        return width

    def _fill(self) -> None:
        self._loading = True
        try:
            width = self._width()
            if width is None:
                return
            self._name.setText(width.name)
            index = 0 if width.groove_width != GROOVE_WIDTH_B else 1
            self._set_mode(index)
            data: dict[str, dict[str, list[tuple[int, float]]]] = {"work": {}, "groove_b": {}}
            for row in width.items:
                data.setdefault(row.kind, {}).setdefault(row.pipe_type, []).append(
                    (int(row.dn or 0), float(row.width or 0.0))
                )
            for kind, tables in self._tables.items():
                for table, category in tables:
                    self._load_table(table, data.get(kind, {}).get(category, []))
            self._encased_edit.setText(f"{width.encased_width or 0:g}")
            self._box_gallery_edit.setText(f"{width.box_gallery_width or 0:g}")
        finally:
            self._loading = False

    def _load_table(self, table: _DepthTable, rows: list[tuple[int, float]]) -> None:
        """按 (管径, 宽度) 行列表重建一张管径档表（行按管径升序）。"""
        rows = sorted(rows, key=lambda pair: pair[0])
        table.clearContents()
        table.setRowCount(max(len(rows), 1))
        for row_index, (dn, value) in enumerate(rows):
            table.setItem(row_index, self._COL_DN, QTableWidgetItem(f"{dn:g}"))
            table.setItem(
                row_index, self._COL_WIDTH, QTableWidgetItem("" if value == 0 else f"{value:g}")
            )
        if not rows:
            table.setItem(0, self._COL_DN, QTableWidgetItem("0"))
            table.setItem(0, self._COL_WIDTH, QTableWidgetItem(""))
        self._refresh_ranges(table)
        buttons = self._row_buttons[table]
        buttons.clear_row_buttons()
        for row_index in range(table.rowCount()):
            if table.rowCount() > 1:
                buttons.add_row_button(row_index)
            else:
                buttons.set_row_undeletable(row_index)
        # 首次装填按内容定初始列宽（Interactive 不会随内容自动重算），
        # 之后用户可拖动调整、宽度不再被覆盖
        table.resizeColumnsToContents()
        # 管径 / 范围是同一段区间的两个端点：合并表头下取等宽
        self._dn_headers[table].equalize_widths()
        # 再按可视区收窄前三列（按钮列左移、默认不出横向滚动条）
        self._fit_dn_table(table)
        table.fit_cell_widgets()

    def _fit_dn_columns(self) -> None:
        """四张管径档表一起按可视区收窄：按钮列左移、默认不出横向滚动条。"""
        for tables in self._tables.values():
            for table, _category in tables:
                self._fit_dn_table(table)

    def _fit_dn_table(self, table: _DepthTable) -> None:
        """把一张管径档表压到可视区放得下：前三列按内容定，按钮列左移。

        管径 / 范围等宽（合并表头），宽度列按表头文字；三列之和加按钮列超过
        可视区时，先把按钮列收窄到 ``_DN_BUTTON_MIN_WIDTH``（行尾「-」与表头
        「+」都还放得下），实在放不下才让表格出横向滚动条（宁可滚动也不把
        文字压没，全项目“表格不随父控件拉伸”的约定）。
        """
        header = table.horizontalHeader()
        cell = self._dn_headers.get(table)
        buttons = self._row_buttons.get(table)
        if cell is None or buttons is None or buttons.column < 0:
            return
        # 量文字前先刷上全局 QSS 字体：隐藏页 / 刚构造的控件还没 polish 时，
        # 量出来是默认 9pt 的窄字宽，会把列压得比实际需要更窄
        table.ensurePolished()
        header.ensurePolished()
        cell.label.ensurePolished()
        viewport = table.viewport().width()
        if viewport <= 0:
            return  # 还没布局（构造期），等窗体显示后再定
        # 管径 / 范围等宽：两列都要放得下各自的值，合起来还要放得下合并表头
        pair = max(
            table.sizeHintForColumn(self._COL_DN),
            table.sizeHintForColumn(self._COL_RANGE),
            -(-cell.required_width() // 2),
        )
        width_col = max(
            table.sizeHintForColumn(self._COL_WIDTH),
            self._header_need(table, self._COL_WIDTH),
        )
        button = buttons.column_width
        if pair * 2 + width_col + button > viewport:
            button = max(_DN_BUTTON_MIN_WIDTH, viewport - pair * 2 - width_col - 1)
        table.setColumnWidth(self._COL_DN, pair)
        table.setColumnWidth(self._COL_RANGE, pair)  # 等宽（合并表头，拖其一另一列跟）
        table.setColumnWidth(self._COL_WIDTH, width_col)
        table.setColumnWidth(buttons.column, button)
        self._fit_widths[table] = viewport

    @staticmethod
    def _header_need(table: _DepthTable, column: int) -> int:
        """该列表头文字放得下的宽度：文字 + 列头左右内边距 + 1px 分隔线。

        不用 ``sectionSizeHint``：它还含 delegate 的焦点框边距，比实际渲染所
        需宽 4~5px，按它算「宽度 mm」会白占宽度。
        """
        item = table.horizontalHeaderItem(column)
        if item is None:
            return table.horizontalHeader().sectionSizeHint(column)
        metrics = table.horizontalHeader().fontMetrics()
        return metrics.horizontalAdvance(item.text()) + 21  # QSS padding 左右各 10px

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        # 布局落地后再量可视区定列宽（showEvent 时子控件几何还没定）
        QTimer.singleShot(0, self, self._fit_dn_columns)

    def eventFilter(self, watched, event) -> bool:  # noqa: N802 - Qt 命名
        table = self._fit_viewports.get(watched)
        if table is not None and event.type() == QEvent.Type.Resize:
            # 表格拿到真实可视区宽（首次布局 / 切口径页 / 窗体缩放）就当场重压
            # 列宽：赶在首次绘制之前压好，不会先闪一下横向滚动条。只认宽度变化
            # ——滚动条出现 / 消失只改高度，用户拖宽的列不该被立刻压回去
            if self._fit_widths.get(table) != table.viewport().width():
                self._fit_dn_table(table)
        return super().eventFilter(watched, event)

    def _set_mode(self, index: int) -> None:
        """切换计算方式：分段按钮、堆叠页、口径说明同步（只改界面，不写会话）。"""
        index = 0 if index <= 0 else 1
        self._mode_index = index
        button = self._mode_group.button(index)
        if button is not None:
            button.setChecked(True)  # 互斥组内另一段自动取消选中
        self._stack.setCurrentIndex(index)
        _title, _kind, desc, tip = self._MODES[index]
        self._mode_hint.setText(desc)
        self._mode_hint.setToolTip(tip)
        # 切到另一页后该页的四张表才拿到真实可视区宽：再压一次列宽
        QTimer.singleShot(0, self, self._fit_dn_columns)

    def _mode_kind(self) -> str:
        """当前计算方式对应的宽度表 kind。"""
        return self._MODES[self._mode_index][1]

    def _on_mode_clicked(self, index: int) -> None:
        """点分段按钮：换表并记下取值口径（只写会话，确认才随本次编辑统一落库）。"""
        self._set_mode(index)
        if self._loading or not orm.is_open():
            return
        width = self._width()
        if width is None:
            return
        desired = GROOVE_WIDTH_WORK if index == 0 else GROOVE_WIDTH_B
        if width.groove_width == desired:
            return  # 值没变就不写：不产生多余的未落库修改
        width.groove_width = desired

    def _reset_current(self) -> None:
        """把当前计算方式的表恢复为 GB 50268 默认矩阵（另一张表与包封/箱涵文本框不动）。"""
        kind = self._mode_kind()
        work, groove = project_io.default_width_tables()
        table_data = work if kind == WIDTH_KIND_WORK else groove
        self._loading = True
        try:
            for table, category in self._tables[kind]:
                self._load_table(table, table_data.get(category, []))
        finally:
            self._loading = False
        self._apply_tables()

    def _apply_tables(self) -> None:
        if self._loading:
            return
        width = self._width()
        if width is None:
            return
        session = orm.session()
        for row in list(width.items):
            session.delete(row)
        session.flush()
        for kind, tables in self._tables.items():
            for table, category in tables:
                for row_index in range(table.rowCount()):
                    width_item = table.item(row_index, self._COL_WIDTH)
                    width_text = width_item.text().strip() if width_item else ""
                    try:
                        value = float(width_text)
                    except ValueError:
                        continue  # 宽度为空的档不落库（取值时回退首行/公式）
                    dn_item = table.item(row_index, self._COL_DN)
                    session.add(
                        WidthItem(
                            width_id=width.id,
                            pipe_type=category,
                            dn=int(self._cell_float(dn_item)),
                            width=value,
                            kind=kind,
                            order_no=row_index,
                        )
                    )
        session.expire(width)  # 强制重载 items
        # 单值字段在 expire 之后写：expire 会丢弃未 flush 的属性修改，
        # 这里只改属性（随确认 commit 落库），不影响上面的整表替换
        for edit, attr in (
            (self._encased_edit, "encased_width"),
            (self._box_gallery_edit, "box_gallery_width"),
        ):
            text = edit.text().strip()
            if text:
                try:
                    setattr(width, attr, float(text))
                except ValueError:
                    pass  # 留空/非法 = 不动原值
        # 不在此处落库：整表替换是未提交修改，确认时统一 commit、取消随会话回滚

    def _confirm(self) -> None:
        self._apply_tables()
        width = self._width()
        if width is not None:
            name = self._name.text().strip()
            if not name:
                FramelessMessageBox.warning(self, "提示", "原则名称不得为空。")
                return
            if name != width.name:
                project_io.rename_width(width.id, name)
                bus().tree_structure_changed.emit()  # 同步原则横条与引用名
        project_io.commit()  # 本次编辑（两张宽度表、取值方式、单值字段）在此统一落库
        bus().principle_changed.emit()
        self.accept()

    def reject(self) -> None:  # noqa: N802 - Qt 命名
        """取消：回滚会话，丢弃宽度表、取值方式与单值字段的全部未落库修改。"""
        orm.session().rollback()
        super().reject()


class _MeasureTable(CellFillTable):
    """措施表格：Insert 插入行 / Delete 删除选中行（与围护做法表同款按键）。"""

    insert_requested = Signal()
    delete_requested = Signal()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.key() == Qt.Key.Key_Insert:
            self.insert_requested.emit()
            return
        if event.key() == Qt.Key.Key_Delete:
            self.delete_requested.emit()
            return
        super().keyPressEvent(event)


class PrecipitationEditDialog(FramelessDialog):
    """挖填降水原则编辑（旧版 FormPrecipitation，v4 起独立成原则）。

    v10 起「挖填类型」面板（开挖类型 / 坞塝材质 / 坞塝回填 / 顶部回填，原属
    围护原则窗体）并入本窗体，与措施面板左右布置。

    v13 起措施表与围护做法表同构：埋深 / 范围 / 降水措施（下拉框）/ 公式描述，
    行可自由增删（表头「+」或 Insert 插到选中行下方、行尾「-」或 Delete 删行；
    与围护窗体相比每行只选一个措施类型，没有止水那一列）。「埋深」「范围」两列
    表头合并成一格（见 MergedHeaderCell），首行埋深恒 0 且只读，范围列自下一行
    埋深推算（末行 +∞）；范围列可编辑——改范围即改下一行的埋深（两格联动，
    +∞ 只读），两列都做数值与递增校验（range_value / range_order_error）。

    换措施类型（下拉框）时按该类型的默认模板重建公式构件（同围护做法换构件库
    条目）；**双击「公式描述」**打开构件编辑器（:class:`ComponentEditDialog`），
    间隔 / 侧数就是参数 A / B，座数算式就是公式 FA（默认见
    :mod:`app.services.precipitation`），用户可自定义参数与公式。

    下方实时给出挖填方 + 降水描述（一段正常文字，随窗体宽度自动换行，见
    :func:`precipitation_text`），措施表编辑与挖填类型面板调整选项都即时刷新
    （_describe_change / _excavation_changed，挖填类型用面板当前值预览，确认才
    落库）；措施表定高为 6 行（_fit_panel_heights），行数再多就在表格内部纵向
    滚动，窗体高度运行中不变；两面板下缘对齐。

    v11 起「坞塝回填」的「至管顶50cm」与「至管顶标高」合并为「至管顶」：
    选中时下拉框变短、右侧出现管顶以上高度（cm）输入框，填多少 cm 就按多少
    cm 回填（0 = 正好至管顶标高），工程量与断面图都按这个数计算。
    """

    _COL_DEPTH, _COL_RANGE, _COL_CAT, _COL_DESC = range(4)

    def __init__(self, precipitation_id: int, parent: QWidget | None = None) -> None:
        super().__init__(parent, "挖填降水原则编辑")
        # 加宽（760 → 910）：措施表与围护做法表同款（埋深 / 范围 / 措施 / 描述 /
        # 按钮列），默认不出横向滚动条
        self.resize(910, 505)
        self._precipitation_id = precipitation_id
        self._loading = False
        self._height_fitted = False
        self._box_height: int | None = None
        self._build_ui()
        self._fill()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        # 布局落定后再定面板高度（首帧表头高度未定，同地基窗体 _fit_replace_height）
        QTimer.singleShot(0, self, self._fit_panel_heights)

    # ------------------------------------------------------------------ 尺寸
    def _fit_desc_column(self) -> None:
        """「公式描述」列收窄到表格可视区刚好塞满：默认不出横向滚动条。

        其余列各有定宽（埋深 / 范围等宽、措施下拉框、按钮列），可视区减去它们
        就是描述列的宽；过窄时钳到最小可读宽度（那时宁可出横向滚动条）。
        纵向滚动条宽始终预留：行数超过表格定高时会出现纵向滚动条、可视区变窄，
        预留后两种状态都刚好塞满，不会因滚动条出现而再冒出横向滚动条。
        """
        table = self._table
        others = sum(
            table.columnWidth(column)
            for column in range(table.columnCount())
            if column != self._COL_DESC
        )
        reserved = table.verticalScrollBar().sizeHint().width()
        remaining = table.viewport().width() - others - reserved
        table.setColumnWidth(self._COL_DESC, max(_DESC_MIN_WIDTH, remaining))

    def _fit_panel_heights(self) -> None:
        """措施框定高为「6 行半表格 + 边框标题」；窗体高度只在首次显示时定一次。

        首次先按 6.5 行（实际行高）定表格高，再量出措施框整体高（含边框 / 标题 /
        边距）并锁死；随后表格**不再自己定高**，改由布局撑满框的内容区——表格
        下边缘永远落在圆角框线以内，不会压到线框上。行数超过可见行数时表格内部
        纵向滚动，窗体高度运行中不随增删行跳动。
        """
        table = self._table
        if self._box_height is None:
            row_height = (
                table.rowHeight(0)
                if table.rowCount()
                else table.verticalHeader().defaultSectionSize()
            )
            # 横向滚动条高度始终预留：滚动条可能在本轮布局之后才出现
            reserve = table.horizontalScrollBar().sizeHint().height()
            table.setFixedHeight(
                table.horizontalHeader().height()
                + int(round(_MEASURE_ROWS_VISIBLE * row_height))
                + 2 * table.frameWidth()
                + reserve
            )
            layout = self._well_box.layout()
            if layout is not None:
                layout.activate()  # 让 sizeHint 按表格定高算出来
            self._box_height = self._well_box.sizeHint().height()
            self._well_box.setFixedHeight(self._box_height)
            # 框高锁死后，表格改随布局撑满（不越界），纵向策略要能伸长
            policy = table.sizePolicy()
            policy.setVerticalPolicy(QSizePolicy.Policy.Expanding)
            table.setSizePolicy(policy)
            table.setMinimumHeight(0)
            table.setMaximumHeight(16_777_215)
            if layout is not None:
                layout.activate()
        self._well_box.setFixedHeight(self._box_height)
        if not self._height_fitted:
            # 窗体高度按「6 行半 + 挖填类型面板 + 描述 + 按钮」定一次后锁死
            self._height_fitted = True
            self.resize(
                self.width(), max(self.sizeHint().height(), self.minimumSizeHint().height())
            )
        self._fit_desc_column()  # 定高后可视区才最终确定

    # ------------------------------------------------------------------ 界面
    def _build_ui(self) -> None:
        root = self.bodyLayout()
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(6)

        name_row = QHBoxLayout()
        name_row.addWidget(QLabel("原则名称:"))
        self._name = QLineEdit()
        name_row.addWidget(self._name, 1)
        root.addLayout(name_row)

        box = QGroupBox("措施（埋深范围 / 降水措施 / 双击公式描述编辑参数与公式）")
        self._well_box = box
        layout = QVBoxLayout(box)
        table_row = QHBoxLayout()
        self._table = _MeasureTable()
        self._table.setColumnCount(5)
        self._table.setHorizontalHeaderLabels(["埋深 m", "范围", "降水措施", "公式描述", ""])
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.verticalHeader().setVisible(False)
        # 行高与围护做法表一致（32px）
        self._table.verticalHeader().setDefaultSectionSize(32)
        header = self._table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        # 埋深 / 范围两列表示一段埋深区间：表头合成一格「埋深范围」，
        # 数据区仍是两列（左列区间起点、右列区间终点，见 MergedHeaderCell）
        self._depth_range_header = MergedHeaderCell(
            self._table,
            self._COL_DEPTH,
            2,
            tooltip="埋深范围：左列区间起点、右列区间终点（末行 +∞）",
        )
        # 固定列宽（可拖动）：内容列装填后按内容定一次，总宽超出即出横向滚动条
        fixed_width_behavior(self._table)
        table_row.addWidget(self._table, 1)
        # 「+ / -」按钮列（围护做法表同款）：+ 在按钮列表头格，每行行尾「-」删该行
        self._buttons = RowButtonColumn(
            self._table,
            add_tooltip="添加降水措施（Insert）",
            delete_tooltip="删除该降水措施",
        )
        self._buttons.add_clicked.connect(lambda: self._insert_measure())
        self._buttons.delete_clicked.connect(lambda row: self._delete_measure_rows([row]))
        self._buttons.attach()
        layout.addLayout(table_row)
        self._table.itemChanged.connect(self._describe_change)
        self._table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        self._table.insert_requested.connect(lambda: self._insert_measure())
        self._table.delete_requested.connect(self._delete_selected_measures)

        # 「挖填类型」面板与措施面板左右布置；高度以措施表内容为准
        # （_fit_panel_heights 定高），不随窗体拉伸
        panels = QHBoxLayout()
        panels.addWidget(self._build_excavation_box())
        panels.addWidget(box, 1)
        root.addLayout(panels)

        # 降水描述在两面板下方（整宽，长文字换行可读；挖填方在前、逐层区间随后，
        # 见 precipitation_text）
        self._describe = QLabel("")
        self._describe.setProperty("role", "hint")
        self._describe.setWordWrap(True)
        self._describe.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        # 描述区定高：措施行增多时文字变长也不撑高窗体（全文见悬停提示）
        self._describe.setFixedHeight(
            self._describe.fontMetrics().lineSpacing() * _DESC_AREA_LINES + 6
        )
        root.addWidget(self._describe)

        button_row = QHBoxLayout()
        # 标准按钮行（确定/取消）：顺序、默认按钮、对齐按平台规范，
        # 见 widgets/platform_buttons.py
        add_dialog_buttons(
            button_row,
            [
                DialogButtonSpec(CANCEL_TEXT, "reject", on_click=self.reject),
                DialogButtonSpec(OK_TEXT, "accept", on_click=self._confirm),
            ],
        )
        root.addLayout(button_row)

    def _build_excavation_box(self) -> QGroupBox:
        """「挖填类型」面板（原属围护原则窗体，v10 起并入本原则）。

        四个选项任一变化都即时刷新下方总结文字（_excavation_changed），
        不等「确认」落库——编辑期间只写会话，预览用面板当前值。
        「坞塝回填 = 至管顶」时下拉框变短，右侧让出管顶以上高度（cm）输入框，
        用户填多少 cm 就按多少 cm 回填（0 = 正好至管顶标高）；选其他选项时
        输入框隐藏，下拉框撑满整行，与上方「坞塝材质」输入框一样宽。
        """
        box = QGroupBox("挖填类型")
        form = QFormLayout(box)
        self._excvt = QComboBox()
        self._excvt.addItems(_EXCVT_CHOICES)
        self._dock_material = QLineEdit()
        self._dock_mode = QComboBox()
        self._dock_mode.addItems(_DOCK_CHOICES)

        # 坞塝回填一行：下拉框 + （至管顶时）管顶以上高度 + cm
        dock_row = QWidget()
        dock_layout = QHBoxLayout(dock_row)
        dock_layout.setContentsMargins(0, 0, 0, 0)
        dock_layout.setSpacing(4)
        dock_layout.addWidget(self._dock_mode, 1)
        self._cover_h = QLineEdit()
        self._cover_h.setFixedWidth(64)
        self._cover_h.setPlaceholderText("0")
        self._cover_h.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self._cover_h.setToolTip("回填至管顶以上多少 cm（0 = 正好回填至管顶标高）")
        self._cover_h.setValidator(QDoubleValidator(0.0, 10000.0, 2, self._cover_h))
        self._cover_h_unit = QLabel("cm")
        dock_layout.addWidget(self._cover_h)
        dock_layout.addWidget(self._cover_h_unit)
        # 行最小宽度锁死为「输入框可见」时的行宽（构建期 cover_h 尚未隐藏）：
        # 切换至管顶 / 其他时窗体最小宽度不变，窗体宽度因此不跳动。行本身始终
        # 撑满字段列——非至管顶时下拉框独占整行，与「坞塝材质」输入框等宽；
        # 至管顶时下拉框 + 输入框 + cm 合计占满同一宽度，右缘对齐。
        dock_row.ensurePolished()
        dock_row.setMinimumWidth(dock_row.sizeHint().width())

        self._cover = QLineEdit()
        form.addRow("开挖类型", self._excvt)
        form.addRow("坞塝材质", self._dock_material)
        form.addRow("坞塝回填", dock_row)
        form.addRow("顶部回填", self._cover)
        self._excvt.currentTextChanged.connect(self._excavation_changed)
        self._dock_material.textChanged.connect(self._excavation_changed)
        self._dock_mode.currentTextChanged.connect(self._excavation_changed)
        self._cover_h.textChanged.connect(self._excavation_changed)
        self._cover.textChanged.connect(self._excavation_changed)
        return box

    def _excavation_changed(self, *_args) -> None:
        """挖填类型面板选项变化：总结文字实时跟随（装填期间跳过）。"""
        if self._loading:
            return
        self._update_cover_h_visible()
        self._update_describe()

    def _update_cover_h_visible(self) -> None:
        """「至管顶」才显示管顶以上高度输入框（其余方式的该层厚度沿用原值）。"""
        visible = self._dock_mode.currentText() == DOCK_TOP
        self._cover_h.setVisible(visible)
        self._cover_h_unit.setVisible(visible)

    def _cover_h_value(self) -> float:
        """管顶以上回填高度（cm）：空按 0、非数字按 0（确认时另有校验）。"""
        text = self._cover_h.text().strip()
        if not text:
            return 0.0
        try:
            return max(float(text), 0.0)
        except ValueError:
            return 0.0

    def _excavation_preview(self) -> str:
        """按面板当前取值拼挖填方描述（回填方式与管顶以上高度取面板当前值）。"""
        return excavation_sentence(
            self._excvt.currentText(),
            self._dock_material.text().strip(),
            self._cover.text().strip(),
            self._dock_mode.currentText(),
            self._cover_h_value(),
        )

    def _update_describe(self) -> None:
        precipitation = self._precipitation()
        if precipitation is not None:
            text = precipitation_text(
                precipitation, excavation=self._excavation_preview()
            )
            self._describe.setText(text)
            self._describe.setToolTip(text)

    def _precipitation(self) -> PcpPrecipitation | None:
        return orm.session().get(PcpPrecipitation, self._precipitation_id)

    def _fresh(self) -> PcpPrecipitation | None:
        """重载原则（丢弃已加载的 measures 集合缓存）。

        增删措施行 / 换类型后，会话里的集合可能与库内实况脱节（delete 不会把
        行从已加载的集合里拿掉）；先 flush 进事务（flush 不提交，「取消」的
        回滚仍然整体丢弃），再 expire 让集合重载。
        """
        orm.session().flush()
        precipitation = self._precipitation()
        if precipitation is not None:
            orm.session().expire(precipitation)
        return precipitation

    def _measure_at(self, row: int):
        """该行对应的措施（按埋深格里记的行 id 取，允许同类型多行）。"""
        item = self._table.item(row, self._COL_DEPTH)
        measure_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        if not measure_id:
            return None
        return orm.session().get(PrecipitationMeasure, measure_id)

    # ------------------------------------------------------------------ 装填
    def _fill(self, select_row: int | None = None) -> None:
        """重建措施表（围护做法表同款：清表 → 逐行装填 → 定列宽）。

        ``select_row`` 用于重建后把选中行落回指定行（新增措施后选中新行）。
        """
        precipitation = self._fresh()
        if precipitation is None:
            return
        self._loading = True
        try:
            self._name.setText(precipitation.name)
            # 挖填类型面板回填（CBOdock 反向映射，同原围护原则窗体 FlashDetail：
            # 至沟槽顶标高时顶部回填强制“素土”）
            self._excvt.setCurrentText(precipitation.excvt)
            self._dock_material.setText(precipitation.dock_l)
            self._cover.setText(precipitation.cover)
            mode = dock_mode_of(precipitation)
            self._dock_mode.setCurrentText(mode)
            self._cover_h.setText(f"{cover_h_cm(precipitation):g}")
            if mode == DOCK_TRENCH_TOP:
                self._cover.setText("素土")

            measures = precipitation.measures_sorted()
            table = self._table
            self._buttons.clear_row_buttons()
            table.clearContents()
            table.setRowCount(len(measures))
            labels = [PRECIPITATION_LABELS[key] for key in PRECIPITATION_COLUMNS]
            for row_index, measure in enumerate(measures):
                depth_item = QTableWidgetItem(f"{float(measure.min_depth or 0.0):g}")
                depth_item.setData(Qt.ItemDataRole.UserRole, measure.id)
                if row_index == 0:
                    depth_item.setFlags(depth_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row_index, self._COL_DEPTH, depth_item)

                range_item = QTableWidgetItem(
                    "+∞" if row_index + 1 >= len(measures)
                    else f"{float(measures[row_index + 1].min_depth or 0.0):g}"
                )
                range_item.setFlags(range_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                table.setItem(row_index, self._COL_RANGE, range_item)

                combo = QComboBox()
                combo.addItems(labels)
                combo.setCurrentText(PRECIPITATION_LABELS.get(measure.key, measure.key))
                combo.currentTextChanged.connect(
                    lambda text, m=measure: self._on_measure_type(m, text)
                )
                table.setCellWidget(row_index, self._COL_CAT, combo)

                desc_item = QTableWidgetItem(
                    describe_component(measure_component(measure))
                )
                desc_item.setFlags(desc_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                desc_item.setToolTip("双击编辑参数与公式")
                table.setItem(row_index, self._COL_DESC, desc_item)

                self._buttons.add_row_button(row_index)
                # 全表文字居中（含表头，见 _build_ui）
                for column in (self._COL_DEPTH, self._COL_RANGE, self._COL_DESC):
                    item = table.item(row_index, column)
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        finally:
            self._loading = False
        # 内容列按内容定宽（内嵌下拉框就位后再量，否则下拉列会被压窄）
        for column in (self._COL_DEPTH, self._COL_RANGE, self._COL_CAT):
            self._table.resizeColumnToContents(column)
        # 埋深 / 范围是同一段区间的两个端点：合并表头下取等宽
        self._depth_range_header.equalize_widths()
        self._update_cover_h_visible()  # 装填期间跳过信号，这里补一次可见性
        self._describe_change()
        if self.isVisible():
            self._fit_panel_heights()
        if select_row is not None and 0 <= select_row < self._table.rowCount():
            # 只设当前格（整行选择由 SelectRows 行为带出），不触发 itemChanged
            self._table.setCurrentCell(select_row, self._COL_DEPTH)
            self._table.scrollToItem(self._table.item(select_row, self._COL_DEPTH))

    # ------------------------------------------------------------------ 增删
    def _selected_row(self) -> int | None:
        """当前选中的最后一行（整行多选时取最下面那行）；无选中返回 None。"""
        rows = {index.row() for index in self._table.selectedIndexes()}
        return max(rows) if rows else None

    @staticmethod
    def _next_measure_key(measures) -> str:
        """新行的措施类型：优先没用过的类型，全用过就沿用最后一行的类型。"""
        used = {measure.key for measure in measures}
        for key in PRECIPITATION_COLUMNS:
            if key not in used:
                return key
        return measures[-1].key if measures else PRECIPITATION_COLUMNS[0]

    def _insert_measure(self) -> None:
        """「+」/Insert：插到选中行下方（无选中时追加），埋深取上下中值 / 末行 +3.5。"""
        precipitation = self._precipitation()
        if precipitation is None:
            return
        measures = precipitation.measures_sorted()
        selected = self._selected_row()
        position = len(measures) if selected is None else min(selected + 1, len(measures))
        if not measures:
            min_depth = 0.0
        elif position >= len(measures):
            min_depth = float(measures[-1].min_depth or 0.0) + 3.5
        else:
            min_depth = (
                float(measures[position - 1].min_depth or 0.0)
                + float(measures[position].min_depth or 0.0)
            ) / 2.0
        measure = build_measure(self._next_measure_key(measures), min_depth=min_depth)
        precipitation.measures.append(measure)
        ordered = [*measures]
        ordered.insert(position, measure)
        for index, item in enumerate(ordered):
            item.order_no = index
        # 先 flush 拿到新行 id（表格按 id 认行，未落库的行 id 为空）
        orm.session().flush()
        self._fill(select_row=position)

    def _delete_selected_measures(self) -> None:
        rows = sorted({index.row() for index in self._table.selectedIndexes()}, reverse=True)
        self._delete_measure_rows(rows)

    def _delete_measure_rows(self, rows: list[int]) -> None:
        """删指定行（行尾「-」单行 / Delete 键多行共用）；可以全删（无降水措施）。"""
        precipitation = self._precipitation()
        if precipitation is None or not rows:
            return
        for row in rows:
            measure = self._measure_at(row)
            if measure is not None:
                orm.session().delete(measure)
        precipitation = self._fresh()  # 让 measures 集合与库内实况一致
        remaining = precipitation.measures_sorted() if precipitation is not None else []
        if remaining:
            remaining[0].min_depth = 0.0  # 首行埋深恒 0（只读首行）
        for index, measure in enumerate(remaining):
            measure.order_no = index
        self._fill()

    # ------------------------------------------------------------------ 表格交互
    def _refresh_range(self) -> None:
        """范围列 = 下一行的埋深（末行 +∞）；除末行外可编辑。

        改范围即改下一行的埋深（两格是同一个阈值的两种看法）；末行 +∞ 只读。
        """
        if self._loading:
            return
        self._loading = True
        try:
            table = self._table
            for row in range(table.rowCount()):
                item = table.item(row, self._COL_RANGE)
                if item is None:
                    item = QTableWidgetItem()
                    table.setItem(row, self._COL_RANGE, item)
                below = (
                    self._depth_value(row + 1)
                    if row + 1 < table.rowCount()
                    else None
                )
                if below is None:
                    item.setText("+∞")
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    item.setToolTip("")
                else:
                    item.setText(f"{below:g}")
                    item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                    item.setToolTip("双击编辑：等于下一行的埋深")
        finally:
            self._loading = False

    def _depth_value(self, row: int) -> float | None:
        """该行埋深的数值；非数字返回 None。"""
        item = self._table.item(row, self._COL_DEPTH)
        return range_value(item.text()) if item is not None else None

    def _apply_depth_edit(self, row: int) -> None:
        """埋深编辑：必须是数字、且落在上一行与下一行之间（首行恒 0 只读）。

        区间端点逐行递增（本行埋深 < 本行范围 = 下一行埋深）；填大了会把「范围」
        列顶成倒挂。不合格时提示并还原成措施行的值（本次编辑还没写库）。
        """
        item = self._table.item(row, self._COL_DEPTH)
        if item is None or row <= 0:
            return
        lower = self._depth_value(row - 1)
        upper = self._depth_value(row + 1) if row + 1 < self._table.rowCount() else None
        value = range_value(item.text())
        error = None
        if value is None:
            error = "埋深必须是数字。"
        elif lower is not None and value <= lower or (
            upper is not None and value >= upper
        ):
            error = range_order_error(
                "埋深",
                lower=lower,
                lower_hint="上一行的埋深",
                upper=upper,
                upper_hint="本行的范围",
            )
        if error is not None:
            warn_later(self, "埋深范围", error)
            self._restore_depth(row)
            return
        self._loading = True
        try:
            item.setText(f"{value:g}")  # 顺手去掉多余空格 / 小数尾零
        finally:
            self._loading = False

    def _restore_depth(self, row: int) -> None:
        """把该行埋深还原成措施行的值（本次编辑还没写库）。"""
        measure = self._measure_at(row)
        item = self._table.item(row, self._COL_DEPTH)
        if measure is None or item is None:
            return
        self._loading = True
        try:
            item.setText(f"{float(measure.min_depth or 0.0):g}")
        finally:
            self._loading = False

    def _apply_range_edit(self, row: int) -> None:
        """范围列编辑 = 改**下一行**的埋深（「范围」就是下一行的起点）。

        不是数字或越界时提示并还原（调用方的 _refresh_range 按埋深重算）。
        末行「+∞」只读，进不到这里。
        """
        item = self._table.item(row, self._COL_RANGE)
        if item is None:
            return
        below = row + 1 if row + 1 < self._table.rowCount() else None
        own = self._depth_value(row)
        lower = 0.0 if own is None else own
        upper = self._depth_value(row + 2) if row + 2 < self._table.rowCount() else None
        value = range_value(item.text())
        error = None
        if value is None:
            error = "范围必须是数字。"
        elif below is None or value <= lower or (upper is not None and value >= upper):
            error = range_order_error(
                "范围",
                lower=lower,
                lower_hint="本行的埋深",
                upper=upper,
                upper_hint="下一行的范围",
            )
        if error is not None:
            warn_later(self, "埋深范围", error)
            return  # 调用方的 _refresh_range 按埋深重算，等于撤销
        depth_item = self._table.item(below, self._COL_DEPTH)
        if depth_item is not None:
            self._loading = True
            try:
                depth_item.setText(f"{value:g}")
            finally:
                self._loading = False

    def _describe_change(self, item: QTableWidgetItem | None = None) -> None:
        if item is not None and not self._loading:
            if item.column() == self._COL_RANGE:
                # 改范围 = 改下一行的埋深（会再触发一次本槽，列是埋深）
                self._apply_range_edit(item.row())
            elif item.column() == self._COL_DEPTH:
                self._apply_depth_edit(item.row())
        self._refresh_range()
        self._apply_rows()
        self._update_describe()

    def _apply_rows(self) -> None:
        """表格 → 措施行（埋深 / 行序）；本次编辑还没落库，确认时统一 commit。"""
        if self._loading:
            return
        for row in range(self._table.rowCount()):
            measure = self._measure_at(row)
            if measure is None:
                continue
            value = self._depth_value(row)
            if value is not None:
                measure.min_depth = value
            measure.order_no = row

    def _on_measure_type(self, measure, text: str) -> None:
        """下拉框换措施类型：按该类型默认模板重建公式构件（同围护做法换类型）。"""
        if self._loading or not text:
            return
        key = _MEASURE_KEY_BY_LABEL.get(text)
        if key is None or measure.key == key:
            return
        set_measure_type(measure, key)
        self._fill()

    def _on_cell_double_clicked(self, row: int, column: int) -> None:
        """双击「公式描述」：打开构件编辑器改参数与公式（与围护做法表同款）。"""
        if self._loading or row < 0 or column != self._COL_DESC:
            return
        measure = self._measure_at(row)
        if measure is None:
            return
        # 默认公式是临时对象：第一次编辑时落成真实的构件行（确认才提交）
        component = materialize_component(measure)
        dialog = ComponentEditDialog(component, self)
        if dialog.exec() and dialog.saved:
            self._fill()

    def _confirm(self) -> None:
        self._apply_rows()
        precipitation = self._precipitation()
        if precipitation is not None:
            name = self._name.text().strip()
            if not name:
                FramelessMessageBox.warning(self, "提示", "原则名称不得为空。")
                return
            if name != precipitation.name:
                project_io.rename_precipitation(precipitation.id, name)
                bus().tree_structure_changed.emit()  # 同步原则横条与引用名
            # 挖填类型走 principle_edit.apply_precipitation_excavation（与 AI 工具同路径）
            from app.services.principle_edit import apply_precipitation_excavation

            dock_mode = self._dock_mode.currentText()
            dock = self._dock_material.text().strip()
            cover = self._cover.text().strip()
            fields: dict = {
                "excvt": self._excvt.currentText(),
                "dock_l": dock,
            }
            # GetDetailFormFm 原版映射；v11 起「至管顶」按用户填写的 cm 回填
            if dock_mode == DOCK_TOP:
                text = self._cover_h.text().strip()
                try:
                    cover_h = max(float(text), 0.0) if text else 0.0
                except ValueError:
                    FramelessMessageBox.warning(
                        self, "提示", "管顶以上回填高度需为数字（cm）。"
                    )
                    return
                fields.update(
                    {
                        "cover_h": cover_h,
                        "dock_h": dock,
                        # 0cm：管顶以上没有回填层，材质随覆土（旧版「至管顶标高」口径）
                        "cover50": dock if cover_h > 0 else cover,
                        "cover": cover,
                    }
                )
            elif dock_mode == DOCK_CENTER:
                fields.update(
                    {"dock_h": cover, "cover50": cover, "cover": cover}
                )
            else:  # 至沟槽顶标高
                fields.update({"dock_h": dock, "cover50": dock, "cover": dock})
            apply_precipitation_excavation(precipitation.id, fields)
        project_io.commit()  # 本次编辑（措施行 / 公式构件 + 挖填类型）在此统一落库
        bus().principle_changed.emit()
        self.accept()

    def reject(self) -> None:  # noqa: N802 - Qt 命名
        """取消：回滚会话，丢弃措施行与公式构件的全部未落库修改。"""
        orm.session().rollback()
        super().reject()
