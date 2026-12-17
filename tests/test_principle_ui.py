"""原则 UI 复刻相关回归测试。

覆盖：构件库解析、原则重名后缀、删除并入语义、*.spcp 导入导出回路、
v1→v2 结构迁移（element.source 列）、原则编辑对话框与原则横条的关键交互。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app.services import project_io
from app.services.project_io import NewProjectSpec
from app.services.element_library import element_library
from app.viewmodels import unit_vm


# --------------------------------------------------------------------------- #
# 构件库
# --------------------------------------------------------------------------- #
def test_element_library_categories_and_templates() -> None:
    library = element_library()
    assert library.categories == (
        "直埋混凝土管", "直埋塑料管", "直埋金属类管道", "混凝土结构", "非开挖管道", "附属构筑物",
    )
    templates = [tpl for units in library.units.values() for unit in units for tpl in unit.elements]
    # 407 个旧库模板 + 3 个合成模板（钢带增强 PE 螺旋波纹管 DN800/1000/1200，
    # 见 build_element_inventory.SYNTHESIZED_UNITS）
    assert len(templates) == 410
    assert all(tpl.label for tpl in templates)
    steel_unit = next(
        unit for unit in library.units_of("直埋塑料管") if "钢带" in unit.name
    )
    assert steel_unit.name == "钢带增强聚乙烯(PE)螺旋波纹管"
    assert [pipe.dn for tpl in steel_unit.elements for pipe in tpl.pipes] == [800, 1000, 1200]
    # 附属构筑物（构筑物类）：24 座检查井 + 单篦/双篦雨水口 + 排放口 + 自定义构筑物
    structures = library.units_of("附属构筑物")[0].elements
    assert len(structures) == 3
    well = structures[0]
    assert well.category == 7
    assert well.params[0] == ("-名称", well.label)
    assert ("-井筒 个", "1") in well.params
    assert ("-井筒 m3/m", "0.71") in well.params
    assert any(key == "构筑物|垫层|m3" for key, _value in well.params)
    assert not well.pipes
    # 雨水口 / 排放口 / 自定义构筑物：Name 为空的模板靠“-名称”参数兜底显示
    rain_inlets = library.units_of("附属构筑物")[4].elements
    assert [tpl.label for tpl in rain_inlets] == ["单篦式雨水口", "双篦式雨水口"]


def test_insert_template_attaches_first_principles(project) -> None:
    unit = project_io.units(project_io.segments()[0].id)[0]
    template = element_library().units_of("直埋混凝土管")[0].elements[0]
    element = unit_vm.insert_element_template(unit.id, template)
    assert element is not None
    assert element.pe_name == project_io.enclosure_names()[0]
    assert element.pf_name == project_io.foundation_names()[0]
    assert element.pipes, "模板的管材应一并带入"
    assert unit_vm.element_rows(unit.id)[0].spec == "Ⅰ级混凝土管 DN150"


def test_insert_template_before_selected_row(project) -> None:
    unit = project_io.units(project_io.segments()[0].id)[0]
    first = unit_vm.insert_blank_element(unit.id)
    template = element_library().units_of("直埋混凝土管")[0].elements[0]
    inserted = unit_vm.insert_element_template(unit.id, template, before_element_id=first.id)
    rows = unit_vm.element_rows(unit.id)
    assert [row.id for row in rows] == [inserted.id, first.id]


# --------------------------------------------------------------------------- #
# 原则增删改（原版交互语义）
# --------------------------------------------------------------------------- #
def test_unique_principle_name_suffix(project) -> None:
    assert project_io.unique_principle_name("钢板桩", ["默认围护原则"]) == "钢板桩"
    assert project_io.unique_principle_name("钢板桩", ["默认围护原则", "钢板桩"]) == "钢板桩1"
    assert project_io.unique_principle_name("钢板桩", ["钢板桩", "钢板桩1"]) == "钢板桩2"
    # create_enclosure 重名时按同一规则自动加后缀
    first = project_io.create_enclosure("钢板桩")
    second = project_io.create_enclosure("钢板桩")
    assert (first.name, second.name) == ("钢板桩", "钢板桩1")


def test_delete_enclosure_merges_references(project) -> None:
    unit = project_io.units(project_io.segments()[0].id)[0]
    element = unit_vm.create_element(unit.id, name="管子")
    replaced = project_io.create_enclosure("钢板桩")
    target = project_io.merge_target_enclosure("默认围护原则")
    assert target == replaced.name
    error = project_io.delete_enclosure(
        project_io.enclosures()[0].id, project_io.merge_target_enclosure("默认围护原则")
    )
    assert error is None
    assert unit_vm.orm.session().get(type(element), element.id).pe_name == target


def test_delete_last_principle_is_rejected(project) -> None:
    error = project_io.delete_foundation(project_io.foundations()[0].id)
    assert error == "至少需要一种地基处理原则。"
    error = project_io.delete_enclosure(project_io.enclosures()[0].id)
    assert error == "至少需要一种沟槽围护原则。"


# --------------------------------------------------------------------------- #
# *.spcp 导入/导出
# --------------------------------------------------------------------------- #
def test_spcp_roundtrip(project, tmp_path: Path) -> None:
    pe = project_io.enclosures()[0]
    pf = project_io.foundations()[0]
    out_pe = tmp_path / "pe.spcp"
    out_pf = tmp_path / "pf.spcp"
    project_io.export_enclosure_spcp(pe.id, out_pe)
    project_io.export_foundation_spcp(pf.id, out_pf)
    kind, name = project_io.import_spcp(out_pe)
    assert (kind, name) == ("enclosure", "默认围护原则1")
    kind, name = project_io.import_spcp(out_pf)
    assert (kind, name) == ("foundation", "默认地基原则1")
    original, cloned = project_io.enclosures()[0], project_io.enclosures()[1]
    # v10：围护原则只带名称与做法表（管道基础归地基、挖填类型归挖填降水）
    assert len(original.works) == len(cloned.works)
    # 地基原则随 spcp 往返保留管道基础字段与垫层
    orig_pf, clone_pf = project_io.foundations()[0], project_io.foundations()[1]
    assert (orig_pf.con_found, orig_pf.found_angle) == (clone_pf.con_found, clone_pf.found_angle)
    assert [c.name for c in orig_pf.cushions] == [c.name for c in clone_pf.cushions]
    # 旧版 mcPcpEnclosure 文件随围护导入拆出同名降水/面宽原则；
    # 新版围护导出已不含降水/宽度数据 → 拆出的是旧版默认井型与默认宽度表
    pp = next(p for p in project_io.precipitations() if p.name == "默认围护原则1")
    pw = next(w for w in project_io.width_principles() if w.name == "默认围护原则1")
    from app.core.models.models import GROOVE_WIDTH_WORK
    from app.services.precipitation import well_strings

    defaults = {
        "wet_soil": "0|0|0",
        "light_well": "3.5|1.2|2",
        "jet_well": "6|2.5|2",
        "big_well": "10|10|2",
        "deep_well": "15|20|1",
    }
    assert well_strings(pp) == defaults  # 措施行按旧格式还原
    assert pw.groove_width == GROOVE_WIDTH_WORK
    assert len(pw.items) > 0

    # 降水 / 面宽原则自身的导出导入回路
    out_pp = tmp_path / "pp.spcp"
    out_pw = tmp_path / "pw.spcp"
    pp.cover_h = 25.0  # 管顶以上回填高度随 spcp 一起往返
    project_io.commit()
    project_io.export_precipitation_spcp(pp.id, out_pp)
    project_io.export_width_spcp(pw.id, out_pw)
    kind, name = project_io.import_spcp(out_pp)
    assert kind == "precipitation"
    cloned_pp = next(p for p in project_io.precipitations() if p.name == name)
    assert well_strings(cloned_pp) == well_strings(pp)
    assert cloned_pp.cover_h == 25.0
    kind, name = project_io.import_spcp(out_pw)
    assert kind == "width"
    cloned_pw = next(w for w in project_io.width_principles() if w.name == name)
    assert len(cloned_pw.items) == len(pw.items)


def test_spcp_rejects_wrong_root(project, tmp_path: Path) -> None:
    bad = tmp_path / "bad.spcp"
    bad.write_text("<?xml version='1.0'?><Something/>", encoding="utf-8")
    with pytest.raises(project_io.ProjectIoError):
        project_io.import_spcp(bad)


# --------------------------------------------------------------------------- #
# 原则编辑窗体 UI 调整（2026-10）：标题、按钮文案与顺序、板块布局、1.0 列头
# --------------------------------------------------------------------------- #
def test_principle_dialog_titles(qapp, project) -> None:
    """窗体标题：沟槽围护原则编辑 / 多级围护编辑窗体 / 地基处理原则编辑。"""
    from app.views.dialogs.enclosure_edit_dialog import EnclosureEditDialog
    from app.views.dialogs.foundation_edit_dialog import FoundationEditDialog
    from app.views.dialogs.principle_dialogs import EnclosureWorkDialog

    enclosure = EnclosureEditDialog(project_io.enclosures()[0].id)
    work_dialog = EnclosureWorkDialog(project_io.enclosures()[0].works_sorted()[0])
    foundation = FoundationEditDialog(project_io.foundations()[0].id)
    try:
        assert enclosure.windowTitle() == "沟槽围护原则编辑"
        assert work_dialog.windowTitle() == "多级围护编辑窗体"
        assert foundation.windowTitle() == "地基处理原则编辑"
    finally:
        enclosure.close()
        work_dialog.close()
        foundation.close()


def test_width_and_precipitation_dialog_titles(qapp, project) -> None:
    """工作面宽 / 挖填降水原则编辑窗体的全称标题。"""
    from app.views.dialogs.principle_dialogs import (
        PrecipitationEditDialog,
        WidthEditDialog,
    )

    width = WidthEditDialog(project_io.width_principles()[0].id)
    precipitation = PrecipitationEditDialog(project_io.precipitations()[0].id)
    try:
        assert width.windowTitle() == "工作面宽原则编辑"
        assert precipitation.windowTitle() == "挖填降水原则编辑"
    finally:
        width.close()
        precipitation.close()


def test_enclosure_dialog_no_precipitation_box_and_button_position(qapp, project) -> None:
    """围护原则编辑：v10 起只留围护做法表，无任何板块（挖填类型归挖填降水、管道基础归地基）。"""
    from PySide6.QtWidgets import QGroupBox

    from app.views.dialogs.enclosure_edit_dialog import EnclosureEditDialog

    dialog = EnclosureEditDialog(project_io.enclosures()[0].id)
    try:
        boxes = [box.title() for box in dialog.findChildren(QGroupBox)]
        assert boxes == []
    finally:
        dialog.close()


def test_foundation_dialog_layout(qapp, project) -> None:
    """地基原则编辑：换填层 3 行起滚动、+/-按钮同列（+ 在按钮列表头格）、
    构件类型行 2:1、描述在框下方、底部 取消/确认（Apple HIG）。"""
    from PySide6.QtWidgets import QPushButton, QVBoxLayout

    from app.core.models import base as orm
    from app.core.models.models import FoundationReplacement
    from app.views.dialogs.foundation_edit_dialog import FoundationEditDialog

    foundation = project_io.foundations()[0]
    for order in range(1, 5):  # 5 行换填：默认窗口下只显示 3 行，其余滚动
        orm.session().add(
            FoundationReplacement(foundation_id=foundation.id, name="碎石", h=200.0, order_no=order)
        )
    project_io.commit()

    dialog = FoundationEditDialog(foundation.id)
    try:
        dialog.show()
        qapp.processEvents()
        table = dialog._replace_table
        # 板块高度 = 表头 + 3 行（4 行起出纵向滚动条）
        expected = table.horizontalHeader().height() + 3 * 32
        assert table.minimumHeight() == expected
        assert table.maximumHeight() == expected
        # 「+」钉在按钮列的表头格里（与行尾「-」同一列）；按钮列固定 40px
        button_col = dialog._replace_buttons.column
        header = table.horizontalHeader()
        from PySide6.QtWidgets import QHeaderView

        assert table.columnWidth(button_col) == 40
        assert header.sectionResizeMode(button_col) == QHeaderView.ResizeMode.Interactive
        add_button = dialog._replace_buttons.add_button
        assert add_button.isVisibleTo(dialog)
        assert add_button.x() == header.sectionViewportPosition(button_col) + 3
        assert add_button.y() + add_button.height() <= header.height()
        # 每行行尾都有「-」
        for row in range(table.rowCount()):
            holder = table.cellWidget(row, button_col)
            delete_button = holder.findChild(QPushButton)
            assert delete_button is not None and delete_button.text() == "-"
        # 构件类型行：下拉与编辑按钮同行，宽度 2:1
        picker = dialog._component_picker
        edit_button = picker.parentWidget().layout().itemAt(1).widget()
        assert isinstance(edit_button, QPushButton) and edit_button.text() == "编辑"
        picker_layout = picker.parentWidget().layout()
        assert picker_layout.stretch(0) == 2 and picker_layout.stretch(1) == 1
        # 描述 Label 在特殊地基框下方（不再属于其表单行）
        assert dialog._describe.parentWidget() is not picker.parentWidget()
        # 底部标准按钮行：顺序按平台规范（platform_buttons：Windows 确定在左、
        # macOS 取消在左），确定是默认按钮
        button_row = dialog._name.parentWidget()
        buttons = [b for b in dialog.findChildren(QPushButton) if b.text() in ("确定", "取消")]
        expected = ["确定", "取消"] if sys.platform != "darwin" else ["取消", "确定"]
        assert [b.text() for b in buttons] == expected
        assert buttons[0 if sys.platform != "darwin" else 1].isDefault()
    finally:
        dialog.close()


def test_precipitation_dialog_columns_per_1_0(qapp, project) -> None:
    """降水原则编辑：措施表与围护做法表同构（埋深范围 / 降水措施 / 公式描述 / 按钮列），
    范围列自下一行向浅处推算，行可自由增删。"""
    from app.views.dialogs.principle_dialogs import PrecipitationEditDialog

    dialog = PrecipitationEditDialog(project_io.precipitations()[0].id)
    table = dialog._table
    try:
        headers = [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())]
        # 间隔 / 侧数已变成公式参数（双击「公式描述」编辑），不再是表格列
        assert headers == ["埋深 m", "范围", "降水措施", "公式描述", ""]
        # 行序同 1.0（湿土排水 → 深井）；范围 = 下一行埋深，末行 +∞
        assert [table.item(r, 0).text() for r in range(5)] == ["0", "3.5", "6", "10", "15"]
        assert [table.cellWidget(r, 2).currentText() for r in range(5)] == [
            "湿土排水", "轻型井点", "喷射井点", "大口径井点", "深井",
        ]
        assert [table.item(r, 1).text() for r in range(5)] == ["3.5", "6", "10", "15", "+∞"]
        # 公式描述列：代入参数后的描述（井距 / 侧数），湿土排水是断面挖方说明
        assert table.item(0, 3).text() == "沟槽深度−1m 断面挖方"
        assert table.item(1, 3).text() == "井距 1.2 m × 2 侧"
        # 全表文字居中
        assert table.item(0, 0).textAlignment() & 0x0004  # Qt.AlignHCenter
        # 删掉“轻型井点”行：湿土排水的范围改为喷射井点埋深，行数减一
        dialog._delete_measure_rows([1])
        assert table.rowCount() == 4
        assert table.item(0, 1).text() == "6"
        assert dialog._precipitation().measure_of("light_well") is None
    finally:
        dialog.close()


def test_precipitation_measures_add_delete_and_type_change(qapp, project) -> None:
    """措施表与围护做法表同款：行可自由增删，每行下拉框选措施类型，
    换类型按该类型默认模板重建公式构件。"""
    from PySide6.QtCore import Qt

    from app.views.dialogs.principle_dialogs import PrecipitationEditDialog

    dialog = PrecipitationEditDialog(project_io.precipitations()[0].id)
    try:
        dialog.show()
        qapp.processEvents()
        table = dialog._table
        assert table.rowCount() == 5
        # 选中第二行 →「+」插到它下方：埋深取上下中值，类型沿用末行（五种都已用）
        table.setCurrentCell(1, 0)
        dialog._buttons.add_button.click()
        assert table.rowCount() == 6
        assert [table.item(r, 0).text() for r in range(6)] == [
            "0", "3.5", "4.75", "6", "10", "15",
        ]
        assert table.cellWidget(2, 2).currentText() == "深井"
        # 换类型 → 按该类型默认模板重建公式构件（描述 / 参数跟着变）
        table.cellWidget(2, 2).setCurrentText("湿土排水")
        assert table.item(2, 3).text() == "沟槽深度−1m 断面挖方"
        measure = dialog._precipitation().measures_sorted()[2]
        assert measure.key == "wet_soil"
        from app.services.precipitation import measure_component

        assert [row.key for row in measure_component(measure).params] == ["FA"]
        # 行尾「-」删该行
        dialog._delete_measure_rows([2])
        assert table.rowCount() == 5
        assert table.item(0, 0).text() == "0"
        # 可以全删（无降水措施），再从空表加一行
        dialog._delete_measure_rows(list(range(table.rowCount())))
        assert table.rowCount() == 0
        assert "未设置降水" in dialog._describe.text()
        dialog._insert_measure()
        assert table.rowCount() == 1
        assert table.item(0, 0).text() == "0"
        assert not (table.item(0, 0).flags() & Qt.ItemFlag.ItemIsEditable)  # 首行只读
        # 确认后落库
        dialog._confirm()
        assert len(project_io.precipitations()[0].measures_sorted()) == 1
    finally:
        dialog.close()


def test_precipitation_dialog_height_fixed_and_six_rows(qapp, project) -> None:
    """窗体高度按「6 行半」措施定一次后运行中不再变；超过 6 行时表格内部纵向滚动。"""
    from app.views.dialogs.principle_dialogs import PrecipitationEditDialog

    dialog = PrecipitationEditDialog(project_io.precipitations()[0].id)
    try:
        dialog.show()
        for _ in range(3):
            qapp.processEvents()
        table = dialog._table
        row_height = table.rowHeight(0)
        # 前 6 行完整可见，下面还留半行（横向滚动条出现时也不吃掉这半行）
        assert table.viewport().height() >= 6.5 * row_height
        assert not table.verticalScrollBar().isVisible()
        # 表格下边缘落在措施框线框以内（不会压到圆角线框上）
        box = dialog._well_box
        assert table.geometry().bottom() <= box.contentsRect().bottom()
        height = dialog.height()
        # 加到 9 行：窗体高度不变，表格出纵向滚动条，横向仍不出
        for _ in range(4):
            table.setCurrentCell(table.rowCount() - 1, 0)
            dialog._insert_measure()
            for _ in range(2):
                qapp.processEvents()
        assert table.rowCount() == 9
        assert dialog.height() == height
        assert table.verticalScrollBar().isVisible()
        assert not table.horizontalScrollBar().isVisible()
        # 删回 5 行：高度仍不变，滚动条消失
        dialog._delete_measure_rows(list(range(5, 9)))
        for _ in range(3):
            qapp.processEvents()
        assert table.rowCount() == 5
        assert dialog.height() == height
        assert not table.verticalScrollBar().isVisible()
    finally:
        dialog.close()


def test_precipitation_double_click_opens_component_editor(qapp, project, monkeypatch) -> None:
    """双击「公式描述」打开构件编辑器（参数 + 公式），其它列不响应。"""
    from app.views.dialogs import principle_dialogs as mod

    opened: list[object] = []

    class _FakeComponentDialog:
        def __init__(self, component, parent=None) -> None:
            self.component = component
            self.saved = False
            opened.append(component)

        def exec(self) -> int:
            self.saved = True  # 模拟用户点了确定
            return 1

    monkeypatch.setattr(mod, "ComponentEditDialog", _FakeComponentDialog)
    dialog = mod.PrecipitationEditDialog(project_io.precipitations()[0].id)
    try:
        # 其它列双击不打开编辑器
        dialog._on_cell_double_clicked(1, dialog._COL_CAT)
        dialog._on_cell_double_clicked(1, dialog._COL_DEPTH)
        assert opened == []
        # 公式描述列：打开的就是该行措施的构件（含间隔 / 侧数参数与座数公式）
        dialog._on_cell_double_clicked(1, dialog._COL_DESC)
        measure = dialog._precipitation().measure_of("light_well")
        assert opened == [measure.component]
    finally:
        dialog.close()


def test_precipitation_description_follows_component_params(qapp, project) -> None:
    """公式描述列显示构件描述（参数代入）：改了参数 / 公式，描述与表格跟着变。"""
    from app.views.dialogs.principle_dialogs import PrecipitationEditDialog

    dialog = PrecipitationEditDialog(project_io.precipitations()[0].id)
    try:
        table = dialog._table
        assert table.item(1, dialog._COL_DESC).text() == "井距 1.2 m × 2 侧"
        from app.services.precipitation import materialize_component

        measure = dialog._precipitation().measure_of("light_well")
        for row in materialize_component(measure).params:
            if row.key == "A":
                row.value = "间隔 m|3.5"
        dialog._fill()  # 相当于构件编辑器点确定后的刷新
        assert table.item(1, dialog._COL_DESC).text() == "井距 3.5 m × 2 侧"
    finally:
        dialog.close()


def test_dialog_bottom_buttons_platform_standard(qapp, project) -> None:
    """降水/面宽编辑：底部标准按钮行（确定/取消）按平台规范排布与默认。"""
    import sys

    from PySide6.QtWidgets import QPushButton

    from app.views.dialogs.principle_dialogs import PrecipitationEditDialog, WidthEditDialog

    precipitation = PrecipitationEditDialog(project_io.precipitations()[0].id)
    width = WidthEditDialog(project_io.width_principles()[0].id)
    is_mac = sys.platform == "darwin"
    expected = ["取消", "确定"] if is_mac else ["确定", "取消"]
    try:
        for dialog in (precipitation, width):
            dialog.show()
            qapp.processEvents()
            buttons = [
                button for button in dialog.findChildren(QPushButton)
                if button.text() in ("取消", "确定")
            ]
            assert [button.text() for button in buttons] == expected
            confirm = buttons[expected.index("确定")]
            assert confirm.isDefault()
            # 自绘主色：确定按钮 primary=True，取消按钮显式 False
            assert confirm.property("primary") is True
            assert buttons[expected.index("取消")].property("primary") is False
            # 右对齐：取消按钮起点在按钮行中线右侧（右侧还有确定按钮）
            row_mid = dialog.width() / 2
            assert buttons[0].x() > row_mid - buttons[0].width()
    finally:
        precipitation.close()
        width.close()


def test_enclosure_table_column_widths_stable_across_rebuilds(qapp, project) -> None:
    """做法表重建（_fill）后内容列宽不变：setRowCount 触发的自动重算发生在
    内嵌下拉框创建之前，会把下拉列压窄、表头文字移位（视觉上字体忽粗忽细）；
    _fill 末尾按控件实尺寸重算一次后应保持稳定。"""
    from app.views.dialogs.enclosure_edit_dialog import EnclosureEditDialog

    dialog = EnclosureEditDialog(project_io.enclosures()[0].id)
    header = dialog._work_table.horizontalHeader()
    try:
        widths = [header.sectionSize(c) for c in range(6)]
        dialog._fill()
        widths_after = [header.sectionSize(c) for c in range(6)]
        assert widths_after == widths, f"{widths} != {widths_after}"
    finally:
        dialog.close()


# --------------------------------------------------------------------------- #
# 取消修改丢弃本次编辑（编辑只写会话，确认才统一落库）
# --------------------------------------------------------------------------- #
def test_enclosure_dialog_cancel_discards_work_edits(qapp, project) -> None:
    """围护原则编辑：取消修改后，新增/删行/埋深编辑全部失效，确认才落库。"""
    from app.core.models import base as orm
    from app.views.dialogs.enclosure_edit_dialog import EnclosureEditDialog

    def works_snapshot() -> list[tuple[float, str]]:
        enclosure = project_io.enclosures()[0]
        orm.session().flush()
        orm.session().expire(enclosure)
        return [(work.min_depth, work.cpnt_cat) for work in enclosure.works_sorted()]

    before = works_snapshot()
    dialog = EnclosureEditDialog(project_io.enclosures()[0].id)
    try:
        dialog._insert_work()  # 追加做法（未落库）
        dialog._insert_work()  # 再追加一条（未落库）
        dialog._work_table.item(1, 0).setText("5")  # 改中间行埋深（未落库）
        dialog._delete_work_rows([1])  # 删中间行（未落库）
        assert works_snapshot() != before  # 编辑期间会话里已生效
        dialog.reject()  # 取消修改 → 回滚
        assert works_snapshot() == before
    finally:
        dialog.close()

    confirmed = EnclosureEditDialog(project_io.enclosures()[0].id)
    try:
        confirmed._insert_work()
        confirmed._confirm()  # 确认修改 → 统一落库
        assert len(works_snapshot()) == len(before) + 1
    finally:
        confirmed.close()


def test_foundation_dialog_cancel_discards_edits(qapp, project) -> None:
    """地基原则编辑：取消修改后，换填层的增行/改材质失效，确认才落库。"""
    from app.core.models import base as orm
    from app.views.dialogs.foundation_edit_dialog import FoundationEditDialog

    foundation = project_io.foundations()[0]

    def replacements_snapshot() -> list[tuple[str, float]]:
        orm.session().flush()
        orm.session().expire(foundation)
        return [(layer.name, layer.h) for layer in foundation.replacements]

    before = replacements_snapshot()
    dialog = FoundationEditDialog(foundation.id)
    try:
        dialog._insert_replacement()
        dialog._replace_table.item(0, 0).setText("砂砾")  # 改首行材质（未落库）
        assert replacements_snapshot() != before
        dialog.reject()
        assert replacements_snapshot() == before
    finally:
        dialog.close()

    confirmed = FoundationEditDialog(foundation.id)
    try:
        confirmed._insert_replacement()
        confirmed._confirm()
        assert len(replacements_snapshot()) == len(before) + 1
    finally:
        confirmed.close()


def test_width_dialog_cancel_discards_changes(qapp, project) -> None:
    """面宽原则编辑：取消后取值方式与宽度表编辑失效，确认才落库。"""
    from app.core.models import base as orm
    from app.core.models.models import WIDTH_KIND_WORK, WidthItem
    from app.views.dialogs.principle_dialogs import WidthEditDialog, _WIDTH_DN_CATEGORIES

    from sqlalchemy import select

    width = project_io.width_principles()[0]
    original_mode = width.groove_width
    dialog = WidthEditDialog(width.id)
    try:
        # 点另一段计算方式（分段控件互斥，idClicked 即写会话）
        dialog._mode_group.button(0 if original_mode != "WorkWidth" else 1).click()
        dialog.reject()
        orm.session().expire(width)
        assert width.groove_width == original_mode
    finally:
        dialog.close()

    confirmed = WidthEditDialog(width.id)
    try:
        category = _WIDTH_DN_CATEGORIES[0]
        table = confirmed._tables[WIDTH_KIND_WORK][0][0]
        row_dn600 = next(
            row for row in range(table.rowCount()) if table.item(row, 0).text() == "600"
        )
        table.item(row_dn600, confirmed._COL_WIDTH).setText("123")  # DN600 档宽度格
        confirmed._confirm()
        orm.session().expire(width)
        hit = (
            orm.session()
            .scalars(
                select(WidthItem).where(
                    WidthItem.width_id == width.id,
                    WidthItem.kind == WIDTH_KIND_WORK,
                    WidthItem.pipe_type == category,
                    WidthItem.dn == 600,
                )
            )
            .first()
        )
        assert hit is not None and hit.width == 123
    finally:
        confirmed.close()


def test_width_dialog_mode_is_segmented_control(qapp, project) -> None:
    """面宽原则编辑：计算方式用互斥分段控件选择（不是 tab），换方式即换表。

    tab 暗示两种口径并存、可并列浏览；这里其实是二选一的取值口径，同一时刻
    只有一张表参与计算，所以用分段控件 + 堆叠页表达。
    """
    from PySide6.QtWidgets import QLabel, QTabWidget

    from app.core.models.models import GROOVE_WIDTH_B, WIDTH_KIND_GROOVE_B, WIDTH_KIND_WORK
    from app.views.dialogs.principle_dialogs import WidthEditDialog

    width = project_io.width_principles()[0]
    dialog = WidthEditDialog(width.id)
    try:
        dialog.show()
        qapp.processEvents()
        assert not dialog.findChildren(QTabWidget)
        assert [button.text() for button in dialog._mode_group.buttons()] == [
            "按工作面宽度计算",
            "按沟槽总宽度计算",
        ]
        # 没有「计算方式:」前缀行；说明与分段控件同一行、位于其右侧
        assert "计算方式:" not in [label.text() for label in dialog.findChildren(QLabel)]
        host = dialog._mode_group.buttons()[0].parentWidget()
        hint = dialog._mode_hint
        assert hint.x() > host.geometry().right()
        assert host.y() < hint.geometry().bottom() and hint.y() < host.geometry().bottom()

        # 当前口径的表可见，另一张表整页隐藏（不并列展示）
        dialog._mode_group.button(0).click()
        assert dialog._stack.currentIndex() == 0
        assert dialog._tables[WIDTH_KIND_WORK][0][0].isVisible()
        assert not dialog._tables[WIDTH_KIND_GROOVE_B][0][0].isVisible()
        assert "工作面加宽" in hint.text()

        dialog._mode_group.button(1).click()
        assert dialog._stack.currentIndex() == 1
        assert dialog._tables[WIDTH_KIND_GROOVE_B][0][0].isVisible()
        assert not dialog._tables[WIDTH_KIND_WORK][0][0].isVisible()
        assert "直接取沟槽宽度表" in hint.text()
        assert width.groove_width == GROOVE_WIDTH_B  # 只写会话，确认才落库
        # 互斥：选中一段时另一段自动取消
        assert not dialog._mode_group.button(0).isChecked()
        assert dialog._mode_group.button(1).isChecked()
    finally:
        dialog.reject()  # 回滚，避免污染后续用例的取值方式


def test_precipitation_dialog_cancel_discards_edits(qapp, project) -> None:
    """降水原则编辑：取消后措施表的增删失效，确认才落库。"""
    from app.core.models import base as orm
    from app.views.dialogs.principle_dialogs import PrecipitationEditDialog

    precipitation = project_io.precipitations()[0]
    assert precipitation.measure_of("light_well") is not None
    dialog = PrecipitationEditDialog(precipitation.id)
    try:
        dialog._delete_measure_rows([1])  # 删掉轻型井点行
        assert dialog._table.rowCount() == 4
        dialog.reject()
        orm.session().expire(precipitation)
        assert precipitation.measure_of("light_well") is not None
    finally:
        dialog.close()

    confirmed = PrecipitationEditDialog(precipitation.id)
    try:
        confirmed._delete_measure_rows([1])
        confirmed._confirm()
        orm.session().expire(precipitation)
        assert precipitation.measure_of("light_well") is None
    finally:
        confirmed.close()


def test_enclosure_work_dialog_cancel_restores_levels(qapp, project) -> None:
    """多级围护编辑窗体：取消修改把分级子树恢复为进入时的样子，确认才生效。"""
    from app.core.models import base as orm
    from app.views.dialogs.principle_dialogs import EnclosureWorkDialog

    work = project_io.enclosures()[0].works_sorted()[0]

    def levels_snapshot() -> list[tuple[str, float, float]]:
        orm.session().flush()
        orm.session().expire(work)
        return [(level.name, level.h, level.step_width) for level in work.levels]

    before = levels_snapshot()
    dialog = EnclosureWorkDialog(work)
    try:
        dialog._insert_level()
        assert len(levels_snapshot()) == len(before) + 1
        dialog.reject()  # 取消修改 → 分级子树恢复
        assert levels_snapshot() == before
    finally:
        dialog.close()

    confirmed = EnclosureWorkDialog(work)
    try:
        confirmed._insert_level()
        confirmed._accept()  # 确认修改：本窗体只标记生效，落库由原则主窗体统一提交
        project_io.commit()  # 模拟主窗体「确认修改」
        assert len(levels_snapshot()) == len(before) + 1
    finally:
        confirmed.close()


def test_component_editor_layout_fills_and_separators(qapp, project) -> None:
    """构件编辑器：左「参数」表与右「公式」表各自套一个圆角线框，
    表格撑满线框、末列按钮列固定宽。"""
    from PySide6.QtWidgets import QGroupBox, QHeaderView

    from app.views.dialogs.principle_dialogs import ComponentEditDialog

    component = project_io.enclosures()[0].works_sorted()[0].levels[0].components[0]
    dialog = ComponentEditDialog(component)
    try:
        dialog.show()
        qapp.processEvents()
        param = dialog._tables[""]
        formula_table = dialog._tables["Q"]
        # 两个圆角线框的标题
        assert {box.title() for box in dialog.findChildren(QGroupBox)} == {"参数", "公式"}
        # 左右两表顶底一致（同一行、行高一致）
        assert param.geometry().top() == formula_table.geometry().top()
        assert param.geometry().bottom() == formula_table.geometry().bottom()
        # 公式表：全部公式统一 F 键，围护 / 支撑只由「类别」列区分
        assert [
            formula_table.horizontalHeaderItem(col).text()
            for col in range(formula_table.columnCount())
        ] == ["类别", "名称", "单位", "计算公式", ""]
        # 参数表：名称 / 单位 / 值 + 按钮列
        assert [
            param.horizontalHeaderItem(col).text()
            for col in range(param.columnCount())
        ] == ["名称", "单位", "值", ""]
        for table, stretch_col in ((param, 2), (formula_table, 3)):
            header = table.horizontalHeader()
            assert not header.stretchLastSection()
            assert header.sectionResizeMode(stretch_col) == QHeaderView.ResizeMode.Stretch
            buttons = header.sectionResizeMode(table.columnCount() - 1)
            assert buttons == QHeaderView.ResizeMode.Interactive
            assert table.columnWidth(table.columnCount() - 1) == 40
            # 行头带标记：主题据此给最后一节补回右分割线
            assert table.verticalHeader().property("headerKind") == "vertical"
    finally:
        dialog.close()


def test_component_editor_add_delete_rows_and_dangling_warning(qapp, project) -> None:
    """构件编辑器增删行：公式行按 类别|名称|单位 入库；删除被公式引用的参数
    后公式标红告警，新增参数不复用该字母；公式键统一为 F 类。"""
    from PySide6.QtCore import Qt

    from app.views.dialogs.principle_dialogs import ComponentEditDialog

    component = project_io.enclosures()[0].works_sorted()[0].levels[0].components[0]
    dialog = ComponentEditDialog(component)
    try:
        qapp.processEvents()
        param_table = dialog._tables[""]
        formula_table = dialog._tables["Q"]

        # 参数显示名「放坡系数 1:X」已拆成 名称 / 单位 / 值 三列
        assert [
            param_table.item(0, col).text() for col in range(3)
        ] == ["放坡系数", "1:X", "1"]

        # 新增公式行：界面显示序号 1，内部键 FA
        dialog._add_row("F")
        assert formula_table.rowCount() == 1
        assert formula_table.verticalHeaderItem(0).text() == "1"
        assert formula_table.verticalHeaderItem(0).data(Qt.ItemDataRole.UserRole) == "FA"
        assert formula_table.cellWidget(0, formula_table.columnCount() - 1) is not None
        formula_table.item(0, 0).setText("围护")
        formula_table.item(0, 1).setText("喷射砼")
        formula_table.item(0, 2).setText("m3")
        formula_table.item(0, 3).setText("A*2")
        assert formula_table.item(0, 3).toolTip() == ""

        # 删除参数 A：公式悬空 → 标红 + 悬停提示
        dialog._delete_row("", 0)
        assert formula_table.item(0, 3).foreground().color().name() == "#d93025"
        assert formula_table.item(0, 3).toolTip() == "引用了不存在的参数：A"

        # 公式行行头显示 1、2（真实键仍按 F 类递增：FA、FB）
        dialog._add_row("F")
        assert [
            formula_table.verticalHeaderItem(row).text()
            for row in range(formula_table.rowCount())
        ] == ["1", "2"]
        assert [
            formula_table.verticalHeaderItem(row).data(Qt.ItemDataRole.UserRole)
            for row in range(formula_table.rowCount())
        ] == ["FA", "FB"]
        dialog._delete_row("Q", 1)

        # 新增参数不复用仍被公式引用的字母 A
        dialog._add_row("")
        assert param_table.rowCount() == 1
        assert param_table.verticalHeaderItem(0).text() == "B"
        param_table.item(0, 0).setText("深度")
        param_table.item(0, 1).setText("m")
        param_table.item(0, 2).setText("1.5")

        # 保存：工程量仍拼成 类别|名称|单位|公式，新参数以新键入库
        dialog.save()
        assert {(param.key, param.value) for param in component.params} == {
            ("FA", "围护|喷射砼|m3|A*2"),
            ("B", "深度 m|1.5"),
        }
    finally:
        dialog.close()


def test_precipitation_text_paragraph_and_excavation(qapp, project) -> None:
    """挖填方 + 降水描述：一段正常文字；湿土排水取浅层区间（默认不再是"深度15m以下"）。

    旧版把最深启用井型的埋深（默认 15m）当成湿土排水的下限，写出错误的
    "深度15m以下，采用湿土排水"；现按「范围」列口径取浅层区间。
    """
    from app.core.models import base as orm

    from app.views.dialogs.principle_dialogs import precipitation_text

    pp = project_io.precipitations()[0]
    text = precipitation_text(pp)
    assert text.startswith(
        "基坑挖Ⅲ类土，下坞塝采用中粗砂，上坞塝采用中粗砂，"
        "管顶以上50cm采用中粗砂，回填土采用素土；"
    )
    assert "沟槽深度0~3.5m采用湿土排水" in text
    assert "3.5~6m采用轻型井点降水" in text
    assert "10~15m采用大口径井点降水" in text
    assert "深度15m以下采用深井降水" in text
    assert chr(10) not in text and text.endswith("。")

    # 只留湿土排水：删掉四个井点行
    for measure in [m for m in pp.measures if m.key != "wet_soil"]:
        orm.session().delete(measure)
    project_io.commit()
    orm.session().expire(pp)
    assert "全程采用湿土排水" in precipitation_text(pp)

    # 全删：只剩挖填方描述 + 未设置降水
    for measure in list(pp.measures):
        orm.session().delete(measure)
    project_io.commit()
    orm.session().expire(pp)
    text = precipitation_text(pp)
    assert text.startswith("基坑挖Ⅲ类土") and text.endswith("未设置降水。")
    assert "降水，" not in text


def test_precipitation_dialog_describe_follows_excavation_panel(qapp, project) -> None:
    """挖填类型面板调整选项时，下方总结文字实时跟随（不点确认也预览）。"""
    from app.core.models import base as orm

    from app.views.dialogs.principle_dialogs import PrecipitationEditDialog

    dialog = PrecipitationEditDialog(project_io.precipitations()[0].id)
    try:
        dialog.show()
        qapp.processEvents()
        assert (
            "基坑挖Ⅲ类土，下坞塝采用中粗砂，上坞塝采用中粗砂，"
            "管顶以上50cm采用中粗砂，回填土采用素土"
        ) in dialog._describe.text()
        # 开挖类型变化 → 描述里的土质跟着变
        dialog._excvt.setCurrentText("Ⅳ类土")
        assert "基坑挖Ⅳ类土" in dialog._describe.text()
        # 四种回填材质各自独立，改哪个只影响哪一层
        dialog._dock_l.setText("碎石")
        assert "下坞塝采用碎石" in dialog._describe.text()
        dialog._dock_h.setText("砂砾")
        assert "上坞塝采用砂砾" in dialog._describe.text()
        dialog._cover50.setText("黄土")
        assert "管顶以上50cm采用黄土" in dialog._describe.text()
        dialog._cover.setText("黄土")
        assert "回填土采用黄土" in dialog._describe.text()
        # 管顶回填高度文本框常驻，改数字即时改描述
        assert not dialog._cover_h.isHidden() and dialog._cover_h_unit.text() == "cm"
        dialog._cover_h.setText("30")
        assert "管顶以上30cm采用黄土" in dialog._describe.text()
        dialog._cover_h.setText("0")
        assert "管顶以上0cm采用黄土" in dialog._describe.text()
        dialog._cover_h.setText("")
        assert "管顶以上50cm采用黄土" in dialog._describe.text()
        # 井型表编辑仍然刷新降水段（两处来源共用一个标签）
        assert "沟槽深度0~3.5m采用湿土排水" in dialog._describe.text()

        # 取消：挖填类型的调整不落库，库内仍是默认值
        dialog.reject()
        pp = project_io.precipitations()[0]
        assert (
            pp.excvt == "Ⅲ类土"
            and pp.dock_l == "中粗砂"
            and pp.dock_h == "中粗砂"
            and pp.cover50 == "中粗砂"
            and pp.cover == "素土"
        )
        assert pp.cover_h == 50.0
    finally:
        dialog.close()


def test_width_dialog_special_single_value_boxes(qapp, project) -> None:
    """包封埋管 / 箱涵-管廊恒按工作面宽方式：单值文本框在堆叠页之外、不随计算方式变化。"""
    from app.core.models import base as orm
    from app.core.models.models import GROOVE_WIDTH_B
    from PySide6.QtWidgets import QGroupBox

    from app.views.dialogs.principle_dialogs import WidthEditDialog

    width = project_io.width_principles()[0]
    dialog = WidthEditDialog(width.id)
    try:
        dialog.show()
        qapp.processEvents()
        box = next(b for b in dialog.findChildren(QGroupBox) if "包封埋管" in b.title())
        # 文本框面板在堆叠页之外（不是当前口径页的子控件），与分段控件同层级
        assert box.parentWidget() is not dialog._stack.currentWidget()
        assert dialog._encased_edit.text() == "500"
        assert dialog._box_gallery_edit.text() == "1000"
        # 切到沟槽宽度方式：文本框原样保留（口径不影响这两种构件）
        dialog._mode_group.button(1).click()
        assert dialog._encased_edit.text() == "500"
        dialog._encased_edit.setText("520")
        dialog._box_gallery_edit.setText("1100")
        dialog._confirm()
        orm.session().expire(width)
        assert width.encased_width == 520 and width.box_gallery_width == 1100
        assert width.groove_width == GROOVE_WIDTH_B
    finally:
        dialog.close()


def test_width_dialog_dn_tier_rows(qapp, project) -> None:
    """管径档表：默认按 GB 50268 数值压缩成管径范围档（刚性接口 4 档）；
    + 加档取末行 +100、宽度沿用末行、范围列自下一行推算、至少保留一档。"""
    from app.core.models import base as orm
    from app.core.models.models import WIDTH_KIND_WORK, WidthItem
    from sqlalchemy import select

    from app.views.dialogs.principle_dialogs import WidthEditDialog, _WIDTH_DN_CATEGORIES

    width = project_io.width_principles()[0]
    dialog = WidthEditDialog(width.id)
    try:
        table = dialog._tables[WIDTH_KIND_WORK][0][0]
        # 默认档 = GB 50268 相邻等值档合并：0~600→400、600~1100→500、
        # 1100~1600→600、1600 以上→900
        assert table.rowCount() == 4
        assert [table.item(row, dialog._COL_DN).text() for row in range(4)] == [
            "0",
            "600",
            "1100",
            "1600",
        ]
        assert [table.item(row, dialog._COL_RANGE).text() for row in range(4)] == [
            "600",
            "1100",
            "1600",
            "+∞",
        ]
        assert [table.item(row, dialog._COL_WIDTH).text() for row in range(4)] == [
            "400",
            "500",
            "600",
            "900",
        ]

        # 加档：管径 = 1600 + 100，宽度沿用末行 900，范围列随之更新
        dialog._add_depth_row(table)
        assert table.rowCount() == 5
        assert table.item(4, dialog._COL_DN).text() == "1700"
        assert table.item(4, dialog._COL_WIDTH).text() == "900"
        assert table.item(4, dialog._COL_RANGE).text() == "+∞"

        # 首行管径只读
        from PySide6.QtCore import Qt

        assert not table.item(0, dialog._COL_DN).flags() & Qt.ItemFlag.ItemIsEditable

        # 改 DN600 档宽度并确认 → 落库
        table.item(1, dialog._COL_WIDTH).setText("560")
        dialog._confirm()
        orm.session().expire(width)
        row = (
            orm.session()
            .scalars(
                select(WidthItem).where(
                    WidthItem.width_id == width.id,
                    WidthItem.kind == WIDTH_KIND_WORK,
                    WidthItem.pipe_type == _WIDTH_DN_CATEGORIES[0],
                    WidthItem.dn == 600,
                )
            )
            .first()
        )
        assert row is not None and row.width == 560
    finally:
        dialog.close()

    # 重开：加档宽度有值已落库（共 5 档）；删档后首行管径归 0（首行恒 0
    # 的表语义）；至少保留一档
    dialog = WidthEditDialog(width.id)
    try:
        table = dialog._tables[WIDTH_KIND_WORK][0][0]
        assert table.rowCount() == 5
        dialog._delete_depth_row(table, 0)
        assert table.rowCount() == 4
        # 原第二档（DN600）变成首行：管径归 0、范围 = 1100
        assert table.item(0, dialog._COL_DN).text() == "0"
        assert table.item(0, dialog._COL_RANGE).text() == "1100"
    finally:
        dialog.reject()


# --------------------------------------------------------------------------- #
# 范围列表头合并：两列表示一个区间，表头合成一格、数据区仍是两列
# --------------------------------------------------------------------------- #
def _assert_merged_header(qapp, table, cell, text: str) -> None:
    """合并表头格：文字对、横跨两列（末节右边线留 1px）、随列宽变化重摆。

    合并只发生在表头——被合并的两列照旧存在，各自的原表头文字也保留
    （合并格盖在上面；万一合并格不显示，退回原来的两格，数据列不受影响）。
    """
    from PySide6.QtCore import Qt

    header = table.horizontalHeader()
    label = cell.label
    first, span = cell.span
    last = first + span - 1
    assert label.parentWidget() is header
    assert label.property("role") == "merged-header"
    # 只是“画”在表头上：列宽拖动的边界照旧可用，合并格不拦鼠标
    assert label.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    assert cell.text == text and label.text() == text
    assert label.isVisible()
    # 合并格左缘 = 首列左缘，右缘 = 末列右边线前 1px（那条线留给分节自己画）
    rect = label.geometry()
    assert rect.x() == max(0, header.sectionViewportPosition(first))
    assert rect.right() + 2 == (
        header.sectionViewportPosition(last) + header.sectionSize(last)
    )
    assert rect.height() == header.height() - 1
    # 内部那条分节竖线（首列右边线）落在合并格内 → 表头看不见它
    assert rect.x() <= header.sectionViewportPosition(last) - 1 <= rect.right()
    # 确实盖住了两列（比任一单列都宽），中间的分隔线才看不见
    assert rect.width() > header.sectionSize(first)
    # 拖动列宽后跟着重摆（加宽首列：合并格右缘仍在可视区内，不涉及裁剪）
    header.resizeSection(first, header.sectionSize(first) + 30)
    qapp.processEvents()
    assert label.geometry().right() + 2 == (
        header.sectionViewportPosition(last) + header.sectionSize(last)
    )
    # 被合并的列整列隐藏时一起藏，恢复后重新出现（列显隐没有信号，靠重绘兜底，
    # 延后一轮事件循环才重摆）
    table.setColumnHidden(last, True)
    for _ in range(2):
        qapp.processEvents()
    assert not label.isVisible()
    table.setColumnHidden(last, False)
    for _ in range(2):
        qapp.processEvents()
    assert label.isVisible()


def test_merged_range_header_text_fusion() -> None:
    """合并表头文字 = 两个单元格文字融合：「范围」插在单位前，无单位直接接上。"""
    from app.views.widgets.merged_header import merged_range_text

    assert merged_range_text("管径 mm") == "管径范围 mm"
    assert merged_range_text("埋深 m") == "埋深范围 m"
    assert merged_range_text("埋深") == "埋深范围"


def test_enclosure_dialog_depth_range_header_merged(qapp, project) -> None:
    """围护做法表：埋深 / 范围两列表头合成「埋深范围 m」，数据区仍是两列。"""
    from app.views.dialogs.enclosure_edit_dialog import EnclosureEditDialog

    dialog = EnclosureEditDialog(project_io.enclosures()[0].id)
    try:
        dialog.show()
        qapp.processEvents()
        table = dialog._work_table
        cell = dialog._depth_range_header
        assert table.columnCount() == 7  # 数据列一列没少
        assert cell.span == (0, 2)
        # 原两格表头文字保留（列宽按它们量，合并格只盖显示）
        assert table.horizontalHeaderItem(0).text() == "埋深 m"
        assert table.horizontalHeaderItem(1).text() == "范围"
        _assert_merged_header(qapp, table, cell, "埋深范围 m")
        # 重建做法表（_fill）后仍盖住两列
        dialog._fill()
        qapp.processEvents()
        assert cell.label.isVisible()
    finally:
        dialog.close()


def test_width_dialog_dn_range_header_merged(qapp, project) -> None:
    """面宽原则四张管径档表：管径 / 范围两列表头合成「管径范围 mm」。"""
    from app.core.models.models import WIDTH_KIND_GROOVE_B, WIDTH_KIND_WORK
    from app.views.dialogs.principle_dialogs import WidthEditDialog

    dialog = WidthEditDialog(project_io.width_principles()[0].id)
    try:
        dialog.show()
        qapp.processEvents()
        # 两种口径页各四张表，每张表都有合并表头
        for kind in (WIDTH_KIND_WORK, WIDTH_KIND_GROOVE_B):
            for table, _category in dialog._tables[kind]:
                cell = dialog._dn_headers[table]
                assert cell.span == (0, 2)
                assert table.columnCount() == 4  # 管径 / 范围 / 宽度 / 按钮列
                assert table.horizontalHeaderItem(0).text() == "管径 mm"
                assert table.horizontalHeaderItem(1).text() == "范围"
                assert cell.text == "管径范围 mm"
        _assert_merged_header(
            qapp,
            dialog._tables[WIDTH_KIND_WORK][0][0],
            dialog._dn_headers[dialog._tables[WIDTH_KIND_WORK][0][0]],
            "管径范围 mm",
        )
        # 切到沟槽宽度口径：另一页的四张表显示后合并格也贴住两列
        dialog._mode_group.button(1).click()
        qapp.processEvents()
        table = dialog._tables[WIDTH_KIND_GROOVE_B][0][0]
        cell = dialog._dn_headers[table]
        assert cell.label.isVisible()
        assert cell.label.geometry().right() + 2 == (
            table.horizontalHeader().sectionViewportPosition(1)
            + table.horizontalHeader().sectionSize(1)
        )
    finally:
        dialog.close()


def test_precipitation_dialog_depth_range_header_merged(qapp, project) -> None:
    """降水措施表：埋深 / 范围两列表头合成「埋深范围」（整表居中对齐照旧）。"""
    from app.views.dialogs.principle_dialogs import PrecipitationEditDialog

    dialog = PrecipitationEditDialog(project_io.precipitations()[0].id)
    try:
        dialog.show()
        qapp.processEvents()
        table = dialog._table
        cell = dialog._depth_range_header
        assert table.columnCount() == 5  # 埋深 / 范围 / 降水措施 / 公式描述 / 按钮列
        assert cell.span == (0, 2)
        assert table.horizontalHeaderItem(0).text() == "埋深 m"
        assert table.horizontalHeaderItem(1).text() == "范围"
        _assert_merged_header(qapp, table, cell, "埋深范围 m")
        # 与整表一致：合并格文字居中
        from PySide6.QtCore import Qt

        assert cell.label.alignment() & Qt.AlignmentFlag.AlignHCenter
    finally:
        dialog.close()


# --------------------------------------------------------------------------- #
# 范围列联动编辑：两列等宽，右列可改（= 改下一行的左列），+∞ 只读
# --------------------------------------------------------------------------- #
def test_range_columns_equal_width(qapp, project) -> None:
    """范围两列等宽：合并表头下两列是同一区间的两个端点，宽度取齐且拖动联动。"""
    from app.views.dialogs.enclosure_edit_dialog import EnclosureEditDialog
    from app.views.dialogs.principle_dialogs import (
        PrecipitationEditDialog,
        WidthEditDialog,
    )

    enclosure = EnclosureEditDialog(project_io.enclosures()[0].id)
    width = WidthEditDialog(project_io.width_principles()[0].id)
    precipitation = PrecipitationEditDialog(project_io.precipitations()[0].id)
    try:
        for dialog in (enclosure, width, precipitation):
            dialog.show()
        qapp.processEvents()
        pairs = [(enclosure._work_table, 0)]
        pairs += [(table, 0) for tables in width._tables.values() for table, _c in tables]
        pairs.append((precipitation._table, 0))
        for table, first in pairs:
            # 等宽：区间两个端点一样宽
            assert table.columnWidth(first) == table.columnWidth(first + 1) > 0
            # 拖动其中一列的边界，另一列跟着同宽（两边都试）
            table.setColumnWidth(first, 120)
            assert table.columnWidth(first) == table.columnWidth(first + 1) == 120
            table.setColumnWidth(first + 1, 70)
            assert table.columnWidth(first) == table.columnWidth(first + 1) == 70
    finally:
        enclosure.close()
        width.close()
        precipitation.close()


def test_width_dialog_columns_fit_without_horizontal_scroll(qapp, project) -> None:
    """四张管径档表并排：前三列按内容收窄、按钮列左移，默认不出横向滚动条，
    且单元格的值、表头文字与「+」按钮都完整落在可视区内。"""
    from app.core.models.models import WIDTH_KIND_GROOVE_B, WIDTH_KIND_WORK
    from app.views.dialogs.principle_dialogs import WidthEditDialog

    def check_page(kind: str) -> None:
        for table, category in dialog._tables[kind]:
            header = table.horizontalHeader()
            widths = [table.columnWidth(c) for c in range(table.columnCount())]
            # 默认不出横向滚动条：四列之和落在可视区内
            assert not table.horizontalScrollBar().isVisible(), (category, widths)
            assert sum(widths) <= table.viewport().width(), (category, widths)
            # 前三列都比“按内容+表头”的旧宽度窄，按钮列左移
            assert widths[0] == widths[1] < 90, (category, widths)
            assert widths[2] < 90, (category, widths)
            # 值 / 表头文字都还放得下（不被省略号裁掉）
            assert widths[0] >= table.sizeHintForColumn(0), (category, widths)
            assert widths[2] >= dialog._header_need(table, 2), (category, widths)
            # 「+」按钮完整落在按钮列里
            buttons = dialog._row_buttons[table]
            column = buttons.column
            left = header.sectionViewportPosition(column)
            add = buttons.add_button.geometry()
            assert buttons.add_button.isVisible()
            assert left <= add.x() and add.x() + add.width() <= left + table.columnWidth(column)

    dialog = WidthEditDialog(project_io.width_principles()[0].id)
    try:
        dialog.show()
        for _ in range(2):
            qapp.processEvents()
        check_page(WIDTH_KIND_WORK)
        # 切到沟槽宽度口径：那一页的四张表显示后也要重新压好
        dialog._mode_group.button(1).click()
        for _ in range(2):
            qapp.processEvents()
        check_page(WIDTH_KIND_GROOVE_B)
    finally:
        dialog.close()


def test_enclosure_range_cell_edits_next_row_depth(qapp, project, monkeypatch) -> None:
    """围护做法表：改第 r 行范围 = 改第 r+1 行埋深（末行 +∞ 只读）；
    非数字 / 越界（会倒挂）时提示并还原。"""
    from PySide6.QtCore import Qt

    from app.views.dialogs.enclosure_edit_dialog import EnclosureEditDialog

    warnings: list[str] = []
    monkeypatch.setattr(
        "app.views.dialogs.enclosure_edit_dialog.FramelessMessageBox.warning",
        lambda *args, **_kwargs: warnings.append(args[2] if len(args) > 2 else ""),
    )
    dialog = EnclosureEditDialog(project_io.enclosures()[0].id)
    try:
        dialog.show()
        qapp.processEvents()
        # 默认只有一种做法（范围恒 +∞）；加两种才有可编辑的范围格与上下界
        dialog._insert_work()
        dialog._insert_work()
        qapp.processEvents()
        table = dialog._work_table
        assert table.rowCount() == 3
        assert [table.item(row, 0).text() for row in range(3)] == ["0", "3.5", "7"]
        assert table.item(0, 1).text() == table.item(1, 0).text()  # 范围 = 下一行埋深
        assert table.item(0, 1).flags() & Qt.ItemFlag.ItemIsEditable
        assert not table.item(2, 1).flags() & Qt.ItemFlag.ItemIsEditable  # 末行 +∞
        # 改第一行的范围 → 第二行埋深联动，第一行范围随之显示新值
        table.item(0, 1).setText("5")
        assert table.item(1, 0).text() == "5"
        assert table.item(0, 1).text() == "5"
        # 越界（大于下一行的范围 7）→ 提示并还原
        table.item(0, 1).setText("8")
        qapp.processEvents()  # 提示延到下一轮事件循环
        assert warnings and "范围必须" in warnings[-1] and "小于" in warnings[-1]
        assert table.item(0, 1).text() == "5"
        assert table.item(1, 0).text() == "5"
        # 埋深同理：填到下一行范围之外 → 提示并还原
        table.item(1, 0).setText("9")
        qapp.processEvents()
        assert warnings and "埋深必须" in warnings[-1]
        assert table.item(1, 0).text() == "5"
        # 填的不是数字：提示并还原
        table.item(0, 1).setText("abc")
        qapp.processEvents()
        assert warnings and "数字" in warnings[-1]
        assert table.item(0, 1).text() == "5"
        assert table.item(1, 0).text() == "5"
    finally:
        dialog.reject()


def test_width_dialog_range_cell_edits_next_row_dn(qapp, project, monkeypatch) -> None:
    """管径档表：改第 r 行范围 = 改第 r+1 行管径；末行 +∞ 只读；
    非数字 / 越界（会倒挂）时提示并还原。"""
    from PySide6.QtCore import Qt

    from app.core.models.models import WIDTH_KIND_WORK
    from app.views.dialogs.principle_dialogs import WidthEditDialog

    warnings: list[str] = []
    monkeypatch.setattr(
        "app.views.dialogs.principle_dialogs.FramelessMessageBox.warning",
        lambda *args, **_kwargs: warnings.append(args[2] if len(args) > 2 else ""),
    )
    dialog = WidthEditDialog(project_io.width_principles()[0].id)
    try:
        dialog.show()
        qapp.processEvents()
        table = dialog._tables[WIDTH_KIND_WORK][0][0]
        assert table.item(0, dialog._COL_RANGE).text() == "600"
        assert table.item(0, dialog._COL_RANGE).flags() & Qt.ItemFlag.ItemIsEditable
        last = table.rowCount() - 1
        assert table.item(last, dialog._COL_RANGE).text() == "+∞"
        assert not table.item(last, dialog._COL_RANGE).flags() & Qt.ItemFlag.ItemIsEditable
        # 改第 0 档的范围 → 第 1 档管径变成 700，第 0 档范围显示 700
        table.item(0, dialog._COL_RANGE).setText("700")
        assert table.item(1, dialog._COL_DN).text() == "700"
        assert table.item(0, dialog._COL_RANGE).text() == "700"
        # 下一档自己的范围（= 再下一档管径）不受影响
        assert table.item(1, dialog._COL_RANGE).text() == "1100"
        # 改第 1 档的范围 → 第 2 档管径联动
        table.item(1, dialog._COL_RANGE).setText("1500")
        assert table.item(2, dialog._COL_DN).text() == "1500"
        assert table.item(1, dialog._COL_RANGE).text() == "1500"
        # 越界（大于下一档的范围 1600）→ 提示并还原
        table.item(1, dialog._COL_RANGE).setText("1700")
        qapp.processEvents()  # 提示延到下一轮事件循环
        assert warnings and "范围必须" in warnings[-1]
        assert table.item(1, dialog._COL_RANGE).text() == "1500"
        assert table.item(2, dialog._COL_DN).text() == "1500"
        # 管径同理：填到本档范围之外 → 提示并还原成上一行的范围（旧管径）
        table.item(2, dialog._COL_DN).setText("1700")
        qapp.processEvents()
        assert warnings and "管径必须" in warnings[-1]
        assert table.item(2, dialog._COL_DN).text() == "1500"
        # 填的不是数字：提示并还原
        table.item(0, dialog._COL_RANGE).setText("abc")
        qapp.processEvents()
        assert warnings and "数字" in warnings[-1]
        assert table.item(0, dialog._COL_RANGE).text() == "700"
    finally:
        dialog.reject()


def test_precipitation_range_cell_edits_next_row_depth(qapp, project, monkeypatch) -> None:
    """措施表：改第 r 行范围 = 改下一行的埋深；末行 +∞ 只读；
    非数字 / 越界（会倒挂）时提示并还原。"""
    from PySide6.QtCore import Qt

    from app.views.dialogs.principle_dialogs import PrecipitationEditDialog

    warnings: list[str] = []
    monkeypatch.setattr(
        "app.views.dialogs.principle_dialogs.FramelessMessageBox.warning",
        lambda *args, **_kwargs: warnings.append(args[2] if len(args) > 2 else ""),
    )
    dialog = PrecipitationEditDialog(project_io.precipitations()[0].id)
    try:
        dialog.show()
        qapp.processEvents()
        table = dialog._table
        assert table.item(0, 1).text() == "3.5"  # 范围 = 下一行（轻型井点）埋深
        assert table.item(0, 1).flags() & Qt.ItemFlag.ItemIsEditable
        last = table.rowCount() - 1
        assert table.item(last, 1).text() == "+∞"
        assert not table.item(last, 1).flags() & Qt.ItemFlag.ItemIsEditable
        # 改湿土排水的范围 → 轻型井点的埋深联动
        table.item(0, 1).setText("4")
        assert table.item(1, 0).text() == "4"
        assert table.item(0, 1).text() == "4"
        # 越界（大于下一行的范围 6）→ 提示并还原
        table.item(0, 1).setText("7")
        qapp.processEvents()  # 提示延到下一轮事件循环
        assert warnings and "范围必须" in warnings[-1]
        assert table.item(0, 1).text() == "4"
        assert table.item(1, 0).text() == "4"
        # 埋深同理：填到本行范围之外 → 提示并还原
        table.item(1, 0).setText("12")
        qapp.processEvents()
        assert warnings and "埋深必须" in warnings[-1]
        assert table.item(1, 0).text() == "4"
        # 负数 → 提示并还原
        table.item(1, 0).setText("-1")
        qapp.processEvents()
        assert warnings and "0" in warnings[-1]
        assert table.item(1, 0).text() == "4"
        # 删掉轻型井点行：湿土排水的范围改看下一行（喷射井点）
        dialog._delete_measure_rows([1])
        assert table.item(0, 1).text() == "6"
    finally:
        dialog.reject()


def test_width_dialog_dn_add_inserts_below_selected_cell(qapp, project) -> None:
    """管径档表「+」：有选中单元格时插到该行下方，管径取上下两行起点的
    平均值（范围列随下一行管径重算），宽度默认沿用上一行；末行选中时没有
    下界，仍按末行 +100 追加。"""
    from app.core.models.models import WIDTH_KIND_WORK
    from app.views.dialogs.principle_dialogs import WidthEditDialog

    width = project_io.width_principles()[0]
    dialog = WidthEditDialog(width.id)
    try:
        table = dialog._tables[WIDTH_KIND_WORK][0][0]
        buttons = dialog._row_buttons[table]
        # 选中 DN600 档（宽度 500）→ 新行插到它下方，管径 = (600 + 1100) / 2
        table.setCurrentCell(1, dialog._COL_DN)
        buttons.add_button.click()
        assert table.rowCount() == 5
        assert [table.item(row, dialog._COL_DN).text() for row in range(5)] == [
            "0",
            "600",
            "850",
            "1100",
            "1600",
        ]
        assert table.item(1, dialog._COL_RANGE).text() == "850"
        assert table.item(2, dialog._COL_RANGE).text() == "1100"
        # 新档宽度不是空白，默认沿用上一行（DN600 档）的 500
        assert table.item(2, dialog._COL_WIDTH).text() == "500"
        # 插入后选中新行，再点「+」继续插到它下方：(850 + 1100) / 2
        assert table.currentRow() == 2
        buttons.add_button.click()
        assert table.item(3, dialog._COL_DN).text() == "975"
        assert table.item(3, dialog._COL_WIDTH).text() == "500"
        # 选中末行（DN1600，宽度 900）时下方没有下界 → 仍按末行 +100 追加
        table.setCurrentCell(table.rowCount() - 1, dialog._COL_DN)
        buttons.add_button.click()
        assert table.item(table.rowCount() - 1, dialog._COL_DN).text() == "1700"
        assert table.item(table.rowCount() - 1, dialog._COL_WIDTH).text() == "900"
    finally:
        dialog.reject()
