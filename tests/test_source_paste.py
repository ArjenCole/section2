"""外部表格文本粘贴（来源列识别 + 埋深 / 数量批量填充）测试。

覆盖：1.0 识别算法的移植口径（管材关键词 / 管径 / 箱涵净宽×净高与 mm 阈值 /
埋深数量摘取 / 合并格延续 / 空类别）、paste_source_rows 整行替换与表尾追加
（名称与原则保留、箱涵参数重建、构筑物默认行、合槽成员数量钳制）、
paste_cell_texts 批量写格，以及主表格 Ctrl+V 的分派（构件快照优先、来源列 /
埋深数量列 / 不可写列提示）。Qt 部分离屏运行。
"""

from __future__ import annotations

import pytest

from PySide6.QtWidgets import QApplication

from app.core.models import base as orm
from app.core.models.models import CATEGORY_BURIED, CATEGORY_NONE, Element
from app.core.source_recognize import recognize_rows
from app.services import element_clipboard, project_io
from app.services.project_io import NewProjectSpec
from app.viewmodels import unit_vm


@pytest.fixture()
def one_unit_project(tmp_path):
    """一个单位工程的临时工程，返回 unit。"""
    project_io.new_project(NewProjectSpec(path=tmp_path / "来源粘贴.stn2", unit_names=["雨水"]))
    return project_io.units(project_io.segments()[0].id)[0]


def _make_pipe(unit_id: int, name: str, dn: int = 600, depth: str = "3", amount: str = "10"):
    element = unit_vm.create_element(
        unit_id, category=CATEGORY_BURIED, name=name, depth=depth, amount=amount
    )
    unit_vm.create_pipe(element.id, mat="Ⅱ级混凝土管", dn=dn, content="1")
    return element


# --------------------------------------------------------------------------- #
# 识别算法（1.0 FormUnit.Paste 字符串识别分支的移植口径）
# --------------------------------------------------------------------------- #
def test_recognize_buried_pipe_with_material() -> None:
    """直埋管道：识别管径、材质关键词与埋深数量（数量=大数、埋深=小数）。"""
    row = recognize_rows("雨水管d400 钢筋混凝土 埋深2.5 长100")[0]
    assert row.category == CATEGORY_BURIED
    assert row.pipe == ("钢筋混凝土Ⅱ级管", 400, "1")
    assert row.depth == "2.5" and row.amount == "100"
    assert row.text == "雨水管d400 钢筋混凝土 埋深2.5 长100"


def test_recognize_dn_variants() -> None:
    """管径写法：d / DN / φ（φ 先归一成 DN）都识别；HDPE 里的 D 不误取。"""
    assert recognize_rows("φ1000 Ⅰ级砼管 3.0 200")[0].pipe == ("钢筋混凝土Ⅰ级管", 1000, "1")
    assert recognize_rows("顶管DN1200 长50 埋深5")[0].pipe[1] == 1200
    assert recognize_rows("HDPE波纹管DN300 100 2")[0].pipe == ("HDPE双壁波纹管", 300, "1")


def test_recognize_material_keywords() -> None:
    """材质关键词：PE/HDPE/球墨（K8/K9/K10）/钢管三态/砼等级，沿用 1.0 名称。"""
    cases = {
        "PE缠绕B型": "聚氯乙烯(PE)缠绕结构壁管 B型",
        "PE缠绕管": "聚氯乙烯(PE)缠绕结构壁管 A型",
        "PE双壁波纹管": "聚氯乙烯(PE)双壁波纹管",
        "HDPE缠绕管": "HDPE承插式双壁缠绕管",
        "球墨铸铁管K8": "球墨铸铁管 K8",
        "铸铁管k10": "球墨铸铁管 K10",
        "球墨管": "球墨铸铁管 K9",
        "焊接钢管1.6Mpa": "焊接钢管1.6Mpa",
        "焊接钢管": "焊接钢管1.0Mpa",
        "无缝钢管": "无缝钢管",
        "钢管": "给水钢管",
        "砼三级管": "钢筋混凝土Ⅲ级管",
    }
    for keyword, mat in cases.items():
        row = recognize_rows(f"d600 {keyword} 100 2")[0]
        assert row.pipe is not None and row.pipe[0] == mat, keyword


def test_recognize_jacking_pulling_structure() -> None:
    """顶管 / 牵引管 / 构筑物（座只个套）分类；顶管管径靠「与管径相等跳过」剔除。"""
    assert recognize_rows("顶管DN1200 长50 埋深5")[0].category == 4
    assert recognize_rows("牵引管d500 拖拉施工 40 2.5")[0].category == 5
    assert recognize_rows("定向钻d600 30 2")[0].category == 5
    well = recognize_rows("雨水检查井 1000×1000 座 20")[0]
    assert well.category == 7
    # 1.0 口径：数量取绝对值最大（1000），埋深取最小（20）——朴素摘取原样保留
    assert well.amount == "1000" and well.depth == "20"


def test_recognize_box_culvert_and_threshold() -> None:
    """箱涵：净宽×净高，≥20 按 mm 折 m；埋深数量剔除净宽净高的 mm 对账值。"""
    row = recognize_rows("3000×2500箱涵 埋深4 50")[0]
    assert row.category == 3
    assert row.box_params["净宽(含内壁厚度)"] == "3"
    assert row.box_params["净高"] == "2.5"
    # 默认板厚 / 含钢量等整表带出（1.0 mcE3.initParam 同款）
    assert row.box_params["底板厚"] == "400" and row.box_params["含钢量"] == "150"
    assert row.depth == "4" and row.amount == "50"
    # 米制写法（< 20 直取 m）：剔除是 m 值 ×1000 的对账（对不上不动）；
    # 1.0 朴素摘取：净宽净高（3、2）留在数字里 → 埋深取绝对值最小的 2
    row = recognize_rows("3×2箱涵 100 4")[0]
    assert row.box_params["净宽(含内壁厚度)"] == "3"
    assert row.depth == "2" and row.amount == "100"


def test_recognize_box_culvert_continuation() -> None:
    """箱涵延续：后续无 × 的行沿用上一行箱涵参数（1.0 合并格口径）。"""
    first, second = recognize_rows("3×2箱涵 100 4\r\n50 5")
    assert second.category == 3
    assert second.box_params == first.box_params
    assert second.depth == "5" and second.amount == "50"


def test_recognize_pipe_continuation() -> None:
    """管道延续：无管径无材质的行沿用上一行管材（合并格口径）。"""
    first, second = recognize_rows("d800 PE缠绕B型管 100 2\r\n雨水管 90 2.5")
    assert first.pipe == ("聚氯乙烯(PE)缠绕结构壁管 B型", 800, "1")
    assert second.pipe == first.pipe
    assert second.depth == "2.5" and second.amount == "90"


def test_recognize_empty_category_and_trailing_line() -> None:
    """数字 ≤ 1 个 → 空类别（1.0 mcE0）；末尾一个空行去掉（Excel 行尾换行）。"""
    row = recognize_rows("备注说明")[0]
    assert row.category == CATEGORY_NONE and row.pipe is None
    assert row.depth == "" and row.amount == ""
    # 单数字行：1.0 口径数量与埋深都取它
    row = recognize_rows("100")[0]
    assert row.category == CATEGORY_NONE and row.amount == "100" and row.depth == "100"
    rows = recognize_rows("d400 钢管 100 2\r\n")
    assert len(rows) == 1


def test_recognize_row_split_crlf_and_lf() -> None:
    """行分隔 \r\n 与 \n 都拆（Excel 的 CRLF 经 Qt 读剪贴板会被归一化成 LF）。"""
    rows = recognize_rows("雨水管d400 混凝土 100 2\r\n污水管d500 90 3")
    assert len(rows) == 2 and rows[0].pipe[1] == 400
    rows = recognize_rows("雨水管d400 混凝土 100 2\n污水管d500 90 3")
    assert len(rows) == 2 and rows[1].pipe[1] == 500
    # 行尾换行同样两种都剥
    assert len(recognize_rows("d400 100 2\r\n")) == 1
    assert len(recognize_rows("d400 100 2\n")) == 1


# --------------------------------------------------------------------------- #
# paste_source_rows：整行替换 / 表尾追加
# --------------------------------------------------------------------------- #
def test_paste_source_rows_replaces_and_appends(one_unit_project) -> None:
    """前 N 行整行替换（名称与原则保留），多出的行表尾追加（名称空、原则取第一条）。"""
    unit = one_unit_project
    e1 = _make_pipe(unit.id, "雨水干管", dn=600)
    e2 = _make_pipe(unit.id, "雨水支管", dn=800)
    text = "雨水管d400 钢筋混凝土 埋深2.5 100\r\n3×2箱涵 埋深4 50\r\n顶管DN1200 长50 埋深5"
    rows = recognize_rows(text)
    count = unit_vm.paste_source_rows(unit.id, [e1.id, e2.id], rows)
    assert count == 3
    orm.session().expire_all()
    e1_row = orm.session().get(Element, e1.id)
    e2_row = orm.session().get(Element, e2.id)
    # 行 1：直埋管道，名称与围护原则保留
    assert e1_row.category == CATEGORY_BURIED
    assert e1_row.name == "雨水干管"
    assert e1_row.pe_name != ""
    assert e1_row.depth == "2.5" and e1_row.amount == "100"
    assert e1_row.source == "雨水管d400 钢筋混凝土 埋深2.5 100"
    assert len(e1_row.pipes) == 1
    assert e1_row.pipes[0].mat == "钢筋混凝土Ⅱ级管" and e1_row.pipes[0].dn == 400
    # 行 2：箱涵参数整表重建（默认板厚 + 净宽净高）
    assert e2_row.category == 3
    assert e2_row.name == "雨水支管"
    params = {param.key: param.value for param in e2_row.params}
    assert params["净宽(含内壁厚度)"] == "3" and params["净高"] == "2"
    assert params["底板厚"] == "400"
    # 追加行：名称为空、顶管带单管
    appended = [
        element
        for element in orm.session().query(Element).filter_by(unit_id=unit.id)
        if element.id not in (e1.id, e2.id)
    ]
    assert len(appended) == 1
    assert appended[0].name == ""
    assert appended[0].category == 4
    assert appended[0].pipes[0].dn == 1200
    assert appended[0].pe_name != ""


def test_paste_source_rows_structure_and_empty(one_unit_project) -> None:
    """识别成构筑物 → 默认参数 + 工程量行、管材清空；识别成空类别 → 参数清空。"""
    unit = one_unit_project
    e1 = _make_pipe(unit.id, "原管道")
    e2 = _make_pipe(unit.id, "原管道2")
    rows = recognize_rows("雨水检查井 1000 座 20\r\n备注说明")
    unit_vm.paste_source_rows(unit.id, [e1.id, e2.id], rows)
    orm.session().expire_all()
    well = orm.session().get(Element, e1.id)
    assert well.category == 7
    assert not well.pipes
    keys = {param.key for param in well.params}
    assert "名称" in keys and "单位" in keys
    assert len(well.quantities) == 1
    empty = orm.session().get(Element, e2.id)
    assert empty.category == CATEGORY_NONE
    assert not empty.pipes and not empty.params and not empty.quantities


def test_paste_source_rows_member_amount_clamped(one_unit_project) -> None:
    """合槽成员：识别出的数量被钳制为父节点 L_组（与 update_element 同口径）。"""
    unit = one_unit_project
    e1 = _make_pipe(unit.id, "左")
    e2 = _make_pipe(unit.id, "右")
    group, _error = unit_vm.create_trench_group([e1.id, e2.id])
    assert group is not None
    rows = recognize_rows("d600 100 2.5")
    unit_vm.paste_source_rows(unit.id, [e1.id], rows)
    orm.session().expire_all()
    member = orm.session().get(Element, e1.id)
    assert member.group_id == group.id
    # 编组时 L_组 = 首成员数量（10）：识别出的 100 不落到组员头上
    assert member.amount == "10"
    assert member.pipes[0].dn == 600


def test_paste_source_rows_updates_atlas_params(one_unit_project) -> None:
    """直埋换管径后：图集候选参数值重选（管道壁厚 / 工作面加宽等随之刷新）。"""
    unit = one_unit_project
    e1 = _make_pipe(unit.id, "管道", dn=600)
    assert e1.atlas_candidates  # 建构件时已带候选
    rows = recognize_rows("d1200 混凝土 100 2.5")
    unit_vm.paste_source_rows(unit.id, [e1.id], rows)
    orm.session().expire_all()
    element = orm.session().get(Element, e1.id)
    assert element.pipes[0].dn == 1200
    # 图集参数行保留且直埋三行仍显示（候选重选不丢行）
    from app.core.param_naming import PARAM_A_NAME

    values = {param.key: param.value for param in element.params}
    assert PARAM_A_NAME in values


# --------------------------------------------------------------------------- #
# paste_cell_texts：埋深 / 数量批量写格
# --------------------------------------------------------------------------- #
def test_paste_cell_texts_depth_amount(one_unit_project) -> None:
    """埋深 / 数量按格写入；其它字段名忽略；返回写入格数。"""
    unit = one_unit_project
    e1 = _make_pipe(unit.id, "甲")
    e2 = _make_pipe(unit.id, "乙")
    written = unit_vm.paste_cell_texts(
        [
            (e1.id, "depth", "2.5+0.3"),
            (e1.id, "amount", "100"),
            (e2.id, "depth", "3"),
            (e2.id, "name", "不应写入"),
        ]
    )
    assert written == 3
    orm.session().expire_all()
    assert orm.session().get(Element, e1.id).depth == "2.5+0.3"
    assert orm.session().get(Element, e1.id).amount == "100"
    assert orm.session().get(Element, e2.id).depth == "3"
    assert orm.session().get(Element, e2.id).name == "乙"


def test_paste_cell_texts_member_amount_clamped(one_unit_project) -> None:
    """合槽成员数量钳制为父节点 L_组（写入生效但取组值）；埋深正常写。"""
    unit = one_unit_project
    e1 = _make_pipe(unit.id, "左")
    e2 = _make_pipe(unit.id, "右")
    group, _error = unit_vm.create_trench_group([e1.id, e2.id])
    written = unit_vm.paste_cell_texts([(e1.id, "amount", "999"), (e1.id, "depth", "5")])
    assert written == 2
    orm.session().expire_all()
    assert orm.session().get(Element, e1.id).depth == "5"
    # 成员数量恒等于父节点：写入值 999 被换成 L_组（编组时的 10）
    assert orm.session().get(Element, e1.id).amount == "10"
    assert group.amount != "999"  # 父节点数量未被成员粘贴改写


# --------------------------------------------------------------------------- #
# 主表格 Ctrl+V 分派（构件快照优先；来源列识别；埋深数量列；不可写列提示）
# --------------------------------------------------------------------------- #
def _panel_for(qapp, unit):
    from app.views.panels.unit_panel import UnitPanel

    panel = UnitPanel()
    panel._show_unit(unit.id, unit.name)
    qapp.processEvents()
    return panel


def _element_row(panel, element_id: int) -> int:
    return next(
        index
        for index, row in enumerate(panel._rows_cache)
        if not hasattr(row, "member_count") and getattr(row, "id", None) == element_id
    )


def test_paste_text_recognizes_into_source_column(qapp, one_unit_project) -> None:
    """来源列 Ctrl+V：按行识别并替换构件行；规格列随之刷新。"""
    from app.views.panels.unit_panel import _COL_SOURCE

    unit = one_unit_project
    e1 = _make_pipe(unit.id, "管道1")
    e2 = _make_pipe(unit.id, "管道2")
    panel = _panel_for(qapp, unit)
    QApplication.clipboard().setText("d800 球墨铸铁管K9 埋深3 120\r\nDN800 延续 90 3.5\r\n")
    panel._element_table.setCurrentCell(_element_row(panel, e1.id), _COL_SOURCE)
    panel._paste_elements()
    qapp.processEvents()
    orm.session().expire_all()
    first = orm.session().get(Element, e1.id)
    second = orm.session().get(Element, e2.id)
    assert first.pipes[0].mat == "球墨铸铁管 K9" and first.pipes[0].dn == 800
    assert first.amount == "120" and first.depth == "3"
    # 第二行无材质关键词 → 延续第一行管材；管径已剔不再当数量
    assert second.pipes[0].mat == "球墨铸铁管 K9" and second.pipes[0].dn == 800
    assert second.amount == "90" and second.depth == "3.5"
    # 表格同步刷新：来源列显示识别原文
    source_item = panel._element_table.item(_element_row(panel, e1.id), _COL_SOURCE)
    assert source_item.text() == "d800 球墨铸铁管K9 埋深3 120"


def test_paste_text_appends_beyond_last_row(qapp, one_unit_project) -> None:
    """来源列粘贴行数多于表尾：多出的行追加为新构件（1.0 SetmEx 越界口径）。"""
    from app.views.panels.unit_panel import _COL_SOURCE
    from app.viewmodels.unit_vm import table_rows

    unit = one_unit_project
    e1 = _make_pipe(unit.id, "管道1")
    panel = _panel_for(qapp, unit)
    QApplication.clipboard().setText("d600 100 2\r\nd800 90 3\r\nd1000 80 4")
    panel._element_table.setCurrentCell(_element_row(panel, e1.id), _COL_SOURCE)
    panel._paste_elements()
    qapp.processEvents()
    names = [row.name for row in table_rows(unit.id)]
    assert names == ["管道1", "", ""]
    appended = (
        orm.session().query(Element)
        .filter(Element.unit_id == unit.id, Element.name == "")
        .all()
    )
    assert len(appended) == 2
    assert sorted(pipe.dn for element in appended for pipe in element.pipes) == [800, 1000]


def test_paste_text_grid_into_depth_amount_columns(qapp, one_unit_project) -> None:
    """埋深 / 数量列 Ctrl+V：按列位写入（1.0 口径）。

    从埋深列起贴两列文字，第二格落在单位列（不可写，丢弃——1.0 同款）；
    从数量列起贴单列、或隔一格的三个格，才能一次写入埋深 + 数量。
    """
    from app.views.panels.unit_panel import _COL_AMOUNT, _COL_DEPTH

    unit = one_unit_project
    e1 = _make_pipe(unit.id, "甲")
    e2 = _make_pipe(unit.id, "乙")
    panel = _panel_for(qapp, unit)
    QApplication.clipboard().setText("2.5\t100\r\n3\t120\r\n多余的行")
    panel._element_table.setCurrentCell(_element_row(panel, e1.id), _COL_DEPTH)
    panel._paste_elements()
    qapp.processEvents()
    orm.session().expire_all()
    assert orm.session().get(Element, e1.id).depth == "2.5"
    assert orm.session().get(Element, e2.id).depth == "3"
    # 第二列落在单位列：数量不被覆盖（1.0 位置映射同款）
    assert orm.session().get(Element, e1.id).amount == "10"
    # 单独一列数量，从数量列起贴
    QApplication.clipboard().setText("100\r\n120")
    panel._element_table.setCurrentCell(_element_row(panel, e1.id), _COL_AMOUNT)
    panel._paste_elements()
    qapp.processEvents()
    orm.session().expire_all()
    assert orm.session().get(Element, e1.id).amount == "100"
    assert orm.session().get(Element, e2.id).amount == "120"
    # 隔一格（埋深、空、数量）：一次写入两列
    QApplication.clipboard().setText("4\t\t200")
    panel._element_table.setCurrentCell(_element_row(panel, e1.id), _COL_DEPTH)
    panel._paste_elements()
    qapp.processEvents()
    orm.session().expire_all()
    assert orm.session().get(Element, e1.id).depth == "4"
    assert orm.session().get(Element, e1.id).amount == "200"


def test_paste_text_unwritable_column_shows_hint(qapp, one_unit_project) -> None:
    """不可写列（名称列等）粘贴普通文本：提示可粘贴的目标列，不改动数据。"""
    from app.core.event_bus import bus
    from app.views.panels.unit_panel import _COL_SPEC

    unit = one_unit_project
    e1 = _make_pipe(unit.id, "甲")
    panel = _panel_for(qapp, unit)
    messages: list[str] = []
    bus().status_message.connect(lambda text, _ms: messages.append(text))
    QApplication.clipboard().setText("随便一段文字")
    panel._element_table.setCurrentCell(_element_row(panel, e1.id), _COL_SPEC)
    panel._paste_elements()
    qapp.processEvents()
    assert any("来源" in message for message in messages)
    orm.session().expire_all()
    element = orm.session().get(Element, e1.id)
    assert element.depth == "3" and element.amount == "10" and element.source == ""


def test_paste_elements_snapshot_has_priority_over_text(qapp, one_unit_project) -> None:
    """分派优先级：剪贴板有构件快照走快照粘贴；纯文本（无快照 MIME）走识别。"""
    from app.views.panels.unit_panel import _COL_SOURCE
    from app.viewmodels.unit_vm import table_rows

    unit = one_unit_project
    e1 = _make_pipe(unit.id, "甲")
    e2 = _make_pipe(unit.id, "乙")
    panel = _panel_for(qapp, unit)
    # 纯文本、无快照 → 来源列识别（乙行被识别替换）
    QApplication.clipboard().setText("d600 100 2")
    panel._element_table.setCurrentCell(_element_row(panel, e2.id), _COL_SOURCE)
    panel._paste_elements()
    qapp.processEvents()
    orm.session().expire_all()
    assert orm.session().get(Element, e2.id).amount == "100"
    # 复制构件（快照 + 附带纯文本进剪贴板）→ 粘贴走快照分支，插出复制件
    panel._element_table.setCurrentCell(_element_row(panel, e1.id), 0)
    panel._copy_elements()
    assert element_clipboard.has_payload()
    panel._element_table.setCurrentCell(_element_row(panel, e2.id), _COL_SOURCE)
    panel._paste_elements()
    qapp.processEvents()
    names = [row.name for row in table_rows(unit.id)]
    assert names == ["甲", "乙", "甲"]


def test_context_menu_paste_enabled_with_plain_text(qapp, one_unit_project) -> None:
    """右键菜单「粘贴」可用态：有构件快照或剪贴板有文本都可用。"""
    unit = one_unit_project
    e1 = _make_pipe(unit.id, "甲")
    panel = _panel_for(qapp, unit)
    QApplication.clipboard().setText("")
    menu = panel._build_element_context_menu()
    paste_action = next(action for action in menu.actions() if "粘贴" in action.text())
    assert not paste_action.isEnabled()
    QApplication.clipboard().setText("d600 100 2")
    menu = panel._build_element_context_menu()
    paste_action = next(action for action in menu.actions() if "粘贴" in action.text())
    assert paste_action.isEnabled()
    # 构件快照同样可用
    panel._element_table.setCurrentCell(_element_row(panel, e1.id), 0)
    panel._copy_elements()
    menu = panel._build_element_context_menu()
    paste_action = next(action for action in menu.actions() if "粘贴" in action.text())
    assert paste_action.isEnabled()


def test_paste_text_skips_group_parent_row(qapp, one_unit_project) -> None:
    """从合槽父行开始粘贴：父行不占文本行，识别落到组员行。"""
    from app.views.panels.unit_panel import _COL_SOURCE

    unit = one_unit_project
    e1 = _make_pipe(unit.id, "左")
    e2 = _make_pipe(unit.id, "右")
    e3 = _make_pipe(unit.id, "下游")
    group, _error = unit_vm.create_trench_group([e1.id, e2.id])
    panel = _panel_for(qapp, unit)
    parent_row = next(
        index
        for index, row in enumerate(panel._rows_cache)
        if hasattr(row, "member_count")
    )
    QApplication.clipboard().setText("d600 100 2\r\nd800 90 3\r\nd1000 80 4")
    panel._element_table.setCurrentCell(parent_row, _COL_SOURCE)
    panel._paste_elements()
    qapp.processEvents()
    orm.session().expire_all()
    assert orm.session().get(Element, e1.id).pipes[0].dn == 600
    assert orm.session().get(Element, e2.id).pipes[0].dn == 800
    assert orm.session().get(Element, e3.id).pipes[0].dn == 1000
    assert group.id is not None


def test_paste_excel_clipboard_multiple_rows(qapp, one_unit_project) -> None:
    """回归：Excel 复制多行粘进软件只进第一行。

    Excel 写 CF_UNICODETEXT 用 CRLF 分行，Qt 读剪贴板文本归一化成 LF
    （Windows 原生平台实测：写 CRLF 读出 LF；离屏平台假剪贴板读不到外部
    写入，这里用 setText 模拟归一化后的真实输入）。拆行必须按 LF 拆——
    来源列识别与埋深 / 数量批量贴各验一次多行。
    """
    from app.views.panels.unit_panel import _COL_DEPTH, _COL_SOURCE

    unit = one_unit_project
    e1 = _make_pipe(unit.id, "管道1")
    e2 = _make_pipe(unit.id, "管道2")
    e3 = _make_pipe(unit.id, "管道3")
    panel = _panel_for(qapp, unit)

    # 来源列：识别出 3 行（Qt 归一化后的 LF 分行）
    QApplication.clipboard().setText("d600 混凝土 100 2\nd800 PE管 90 3\nd1000 80 4\n")
    panel._element_table.setCurrentCell(_element_row(panel, e1.id), _COL_SOURCE)
    panel._paste_elements()
    qapp.processEvents()
    orm.session().expire_all()
    assert orm.session().get(Element, e1.id).pipes[0].dn == 600
    assert orm.session().get(Element, e2.id).pipes[0].dn == 800
    assert orm.session().get(Element, e3.id).pipes[0].dn == 1000

    # 埋深列：贴进 3 行埋深 / 数量
    QApplication.clipboard().setText("2.5\t100\n3\t120\n4\t80\n")
    panel._element_table.setCurrentCell(_element_row(panel, e1.id), _COL_DEPTH)
    panel._paste_elements()
    qapp.processEvents()
    orm.session().expire_all()
    assert orm.session().get(Element, e1.id).depth == "2.5"
    assert orm.session().get(Element, e2.id).depth == "3"
    assert orm.session().get(Element, e3.id).depth == "4"
