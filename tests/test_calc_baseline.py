"""计算引擎对拍测试（M4 验收）。

基准构成：

1. **闭合手算**——对典型断面按图集/原则参数手算出闭环公式，断言结果一致；
2. **表达式一致性**——“算式求值与表达式拼接共用同一套数值”，
   对每一条工程量的 expression 重新求值，与数值误差必须 < 0.5%；
3. **基准文件回归**——tests/baselines/ 里存放整表结果（由本测试生成/更新，
   人工确认后冻结），任何算法改动引起数值变化都会被拦下。

拿到旧版 C# 软件对同一算例的输出后，把数值填进 baselines 的 json
即可完成新旧对拍（误差 < 0.5%）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.core.evaluator import evaluate
from app.core.models import base as orm
from app.services import project_io
from app.core.calc.engine import build_element_input, compute_element
from app.core.calc.tracer import QDict, sorted_items
from app.services.project_io import NewProjectSpec
from app.viewmodels import unit_vm

BASELINE_DIR = Path(__file__).parent / "baselines"


@pytest.fixture()
def project(tmp_path: Path):
    """一个标准算例工程：混凝土管 / 包封 / 箱涵 各一条，默认放坡原则。"""
    path = project_io.new_project(
        NewProjectSpec(
            path=tmp_path / "对拍.stn2",
            project_name="对拍工程",
            segment_names=["标段一"],
            unit_names=["雨水工程"],
            enclosure_name="放坡原则",
            foundation_name="地基原则",
        )
    )
    unit = project_io.units(project_io.segments()[0].id)[0]
    e1 = unit_vm.create_element(unit.id, category=1, name="混凝土管", depth="2.5+0.3", amount="100")
    unit_vm.create_pipe(e1.id, mat="Ⅱ级混凝土管", dn=600, content="1")
    e2 = unit_vm.create_element(unit.id, category=2, name="包封管", depth="3", amount="50")
    unit_vm.create_pipe(e2.id, mat="Ⅱ级混凝土管", dn=800, content="1")
    e3 = unit_vm.create_element(unit.id, category=3, name="箱涵", depth="4", amount="40")
    yield unit
    project_io.close_project()


def _results(unit) -> dict[int, QDict]:
    _summary, detail = unit_vm.compute_unit(unit.id)
    return {row.id: dq for row, dq in detail}


def test_closed_form_trapezoid(project) -> None:
    """直埋混凝土管 DN600、埋深 2.8、放坡 1:1：挖方 = 单个梯形断面 × 长度。"""
    unit = project
    elements = {element.name: element for element in _elements(unit)}
    dq = _results(unit)[elements["混凝土管"].id]

    # 图集 06MS201-1 砼管砼基础：Ⅱ级 / 120° / D600 → t=65, a=130, C1=130, C2=182
    t, a, c1, c2 = 65.0, 130.0, 130.0, 182.0
    groove_depth = 2.8 + (t + c1) / 1000.0
    bottom = 0.6 + (2 * t + 2 * a + 2 * 500) / 1000.0  # 工作面宽度表 DN600 档（GB 50268）= 500mm
    dig_per_meter = (2 * bottom + 2 * groove_depth) * groove_depth / 2
    assert dig_per_meter == pytest.approx(dq.get("开挖|Ⅲ类土|m3").value / 100, rel=1e-9)

    # 算式不预运算：下底边（槽底宽 = 管径 + 2×(壁厚+工作面加宽+工作面)，mm 记法）
    # 与沟槽深度（埋深原文 ×1000 + 壁厚+垫层厚）都把来源写全，不出现算好的数字；
    # 每延米断面式为纯 mm²，记录时统一 /10^6
    dig = dq.get("开挖|Ⅲ类土|m3")
    assert "600+(730-600)/2*2+130*2+500*2" in dig.expression
    assert "(2.5+0.3)*1000+(730-600)/2+130" in dig.expression
    assert dig.expression.endswith("/2/10^6*100")  # 梯形 (2*B+2*H*m)*H/2，mm²→m³

    # 分层合计 = 挖方（无平台跳级时连续梯形闭合）
    layers = (c1 + c2) / 1000 + (0.3 + (t - c2) / 1000) + (0.3 + t / 1000) + 0.5 + (
        groove_depth - 0.6 - (t * 2 + c1) / 1000 - 0.5
    )
    assert layers == pytest.approx(groove_depth, rel=1e-9)


def test_dock_cover_height_customizes_pipe_top_layer(project) -> None:
    """管顶回填高度按用户填写的 cm 生效：管顶以上层厚随 cover_h 变化。

    默认 50cm；0cm 即没有管顶回填层。相邻同材质回填层（默认下 / 上坞塝与
    管顶回填都是中粗砂）合并成一条大梯形；覆土随之让位，总回填量守恒。
    """
    unit = project
    element = {item.name: item for item in _elements(unit)}["混凝土管"]
    assert project_io.precipitations()[0].cover_h == 50.0

    def layers() -> tuple[object, object, float]:
        dq = _results(unit)[element.id]
        sand = dq.get("回填|中粗砂|m3")
        soil = dq.get("回填|素土|m3")
        return sand, soil, (sand.value if sand else 0.0) + (soil.value if soil else 0.0)

    def positive(quantity):
        return [term for term in quantity.terms if term.value > 0]

    sand, soil, total = layers()
    merged = positive(sand)
    assert len(merged) == 1, [term.note for term in merged]
    assert "坞膀下半" in merged[0].note and "管顶以上" in merged[0].note
    # 大梯形自垫层顶（C1+C2）到管顶以上 50cm
    assert merged[0].geometry[0] == pytest.approx((130 + 182) / 1000.0)
    assert merged[0].geometry[1] == pytest.approx((130 + 730) / 1000.0 + 0.5)
    # 同材质层的管位扣减也合成一条
    deductions = [term for term in sand.terms if term.value < 0]
    assert [term.note for term in deductions] == ["扣管位·弓形"]

    # 30cm：管顶以上层薄 0.2m，覆土底标高随之下降，总回填不变
    precipitation = project_io.precipitations()[0]
    precipitation.cover_h = 30.0
    project_io.commit()
    orm.session().expire_all()
    custom_sand, custom_soil, custom_total = layers()
    custom_top = positive(custom_sand)[0]
    assert custom_top.geometry[1] == pytest.approx((130 + 730) / 1000.0 + 0.3)
    assert positive(custom_soil)[0].geometry[0] == pytest.approx(
        merged[0].geometry[1] - 0.2
    )
    assert custom_total == pytest.approx(total)

    # 0cm：没有管顶回填层，同材质的下 / 上坞塝合并到管顶，覆土直接从管顶起
    precipitation = project_io.precipitations()[0]
    precipitation.cover_h = 0.0
    project_io.commit()
    orm.session().expire_all()
    zero_sand, zero_soil, zero_total = layers()
    zero_top = positive(zero_sand)[0]
    assert "管顶以上" not in zero_top.note
    assert zero_top.geometry[1] == pytest.approx((130 + 730) / 1000.0)
    assert positive(zero_soil)[0].geometry[0] == pytest.approx(
        (130 + 730) / 1000.0
    )
    assert zero_total == pytest.approx(total)


def test_expression_matches_value(project) -> None:
    """每条工程量的算式重新求值必须等于数值（误差 < 0.5%）。"""
    unit = project
    for element in _elements(unit):
        for quantity in sorted_items(_results(unit)[element.id]):
            assert quantity.expression, f"{quantity.key} 缺少算式"
            replay = evaluate(quantity.expression)
            assert replay == pytest.approx(
                quantity.value, rel=0.005, abs=1e-6
            ), f"{quantity.key}: 算式 {quantity.expression} 重算 {replay} ≠ {quantity.value}"


def test_presentation_matches_full_expression(project) -> None:
    """展示层主算式经定义逐层展开后，仍等于完整算式与工程量。"""
    import re

    unit = project
    for element in _elements(unit):
        for quantity in sorted_items(_results(unit)[element.id]):
            view = quantity.presentation()
            expanded = view.main
            definitions = {item.symbol: item for item in view.definitions}
            for _ in range(len(definitions) + 1):
                for symbol, item in definitions.items():
                    expanded = re.sub(rf"\b{symbol}\b", f"({item.expression})", expanded)
            assert not any(
                re.search(rf"\b{symbol}\b", expanded) for symbol in definitions
            ), f"{quantity.key} 有未展开的中间量：{expanded}"
            assert evaluate(expanded) == pytest.approx(
                quantity.value, rel=1e-9
            ), f"{quantity.key}: 展开式 {expanded} ≠ {quantity.value}"
            assert evaluate(view.full) == pytest.approx(quantity.value, rel=1e-9)


def test_presentation_symbolizes_component_parameters(project) -> None:
    """计算表达式：图集参数 t/a/C1/C2 进中间符号表，算式里用符号代替数值。"""
    unit = project
    elements = {element.name: element for element in _elements(unit)}
    dig = _results(unit)[elements["混凝土管"].id].get("开挖|Ⅲ类土|m3")
    view = dig.presentation()
    definitions = {item.symbol: item for item in view.definitions}

    assert {"t", "a", "C1", "iD", "oD"} <= definitions.keys()
    assert definitions["t"].expression == "(oD-iD)/2"
    assert definitions["a"].expression == "130"
    assert definitions["C1"].expression == "130"
    assert definitions["iD"].expression == "600"
    assert definitions["oD"].expression == "730"
    # a 与 C1 同为 130，但定义式各归各的：B 用 a、H 用 C1
    assert definitions["B"].expression == "iD+t*2+a*2+b1*2"
    assert definitions["H"].expression == "h0+t+C1"
    assert definitions["B"].label == "槽底宽"
    assert definitions["H"].label == "计算深度"
    # 梯形面积行统一成 (u1+v1)*h1/2
    assert view.terms[0].expression == "((u1+v1)*h1/2)/10^6*100"
    # u/v/h 只代入一个符号时直接写该符号的计算式
    assert definitions["u1"].expression == "iD+t*2+a*2+b1*2"
    assert definitions["v1"].expression == "B+2*H*1"
    assert definitions["h1"].expression == "h0+t+C1"
    # 完整数值算式保持数字（复制 Excel / 复核用）
    assert "730" in view.full and "600" in view.full and "t" not in view.full


def test_presentation_area_tabs_and_u_v_h(project) -> None:
    """梯形面积行统一成 (u+v)*h/2；基本参数单独一页，面积页不重复。"""
    unit = project
    elements = {element.name: element for element in _elements(unit)}
    backfill = _results(unit)[elements["混凝土管"].id].get("回填|中粗砂|m3")
    view = backfill.presentation()

    terms = {term.symbol: term for term in view.terms}
    assert terms["S1"].expression == "(u1+v1)*h1/2"
    assert [part.symbol for part in terms["S1"].parts] == ["u1", "v1", "h1"]
    # u=下底宽、v=上底宽、h=高：相邻同材质层合并后，回填从垫层上方（B1）
    # 一直到管顶以上 50cm（B4），总高 = 下坞塝 + 上坞塝 + 管顶以上层厚
    assert terms["S1"].parts[0].expression == "B1"
    assert terms["S1"].parts[1].expression == "B4"
    assert terms["S1"].parts[2].expression == "H2+iD/2+t+500"

    basic = {item.symbol for item in view.basic_definitions}
    assert {"t", "a", "C1", "C2", "iD", "oD", "b1", "B"} <= basic
    # 基础宽度 b 只在用到它的数量（垫层 / 管道基础）里出现
    cushion = _results(unit)[elements["混凝土管"].id].get("垫层|中粗砂|m3")
    cushion_basic = {item.symbol for item in cushion.presentation().basic_definitions}
    assert {"b", "b1", "B"} <= cushion_basic

    groups = {group.symbol: group for group in view.groups}
    s1_symbols = {item.symbol for item in groups["S1"].definitions}
    assert {"u1", "v1", "h1", "B1", "B4", "H2"} <= s1_symbols
    assert not (s1_symbols & basic)
    # u/v/h 只代入一个符号时，直接写该符号的计算式
    s1_defs = {item.symbol: item for item in groups["S1"].definitions}
    assert s1_defs["u1"].expression == "B+2*H1*1"
    assert s1_defs["v1"].expression == "B1+2*H2*1+2*H3*1+2*b1*1"
    assert s1_defs["h1"].expression == "H2+iD/2+t+500"
    # 垫层厚度不再提成 h_c：分层高度是 H1，代入式展开 C1+C2
    assert "h_c" not in {item.symbol for item in view.definitions}
    h1 = next(item for item in view.definitions if item.symbol == "H1")
    assert h1.expression == "C1+C2"
    assert h1.label == "垫层厚度"
    # 层高用到管道内径时必须引用 iD，不能落成裸数字 600
    h3 = next(item for item in view.definitions if item.symbol == "H3")
    assert h3.expression == "iD/2+t"
    assert "iD" in h3.expression
    # 整个槽底宽叫 B，层底宽叫 B1/B2…；分层高 H1/H2…，总高 H
    assert next(item for item in view.definitions if item.symbol == "B").label == "槽底宽"
    assert next(item for item in view.definitions if item.symbol == "B1").label == "层底宽"


def test_expression_has_no_redundant_parentheses(project) -> None:
    """算式只在语法必需处加括号：与 ast.unparse（最小括号形式）的括号数一致。"""
    import ast

    from app.core.evaluator import normalize

    unit = project
    for element in _elements(unit):
        for quantity in sorted_items(_results(unit)[element.id]):
            minimal = ast.unparse(ast.parse(normalize(quantity.expression)))
            # PI() 是 Excel 的零参函数、Python 里是常量 pi（不带括号），比对时先抹平
            expression = quantity.expression.replace("PI()", "PI")
            assert expression.count("(") == minimal.count("("), (
                f"{quantity.key} 有多余括号：{quantity.expression}"
            )


def test_terms_carry_trapezoid_geometry(project) -> None:
    """几何分项记录梯形断面范围（自槽底深度区间 + 左右缘），供详情弹窗高亮。"""
    unit = project
    elements = {element.name: element for element in _elements(unit)}
    dq = _results(unit)[elements["混凝土管"].id]

    # 挖方：单段合并项，自槽底 0 到槽深，底宽/顶宽对称（放坡 1:1 双侧）
    dig = dq.get("开挖|Ⅲ类土|m3")
    assert len(dig.terms) == 1
    h0, h1, l0, r0, l1, r1 = dig.terms[0].geometry
    groove_depth = 2.8 + (65 + 130) / 1000.0
    assert (h0, h1) == (0.0, pytest.approx(groove_depth))
    bottom = 0.6 + (2 * 65 + 2 * 130 + 2 * 500) / 1000.0
    top = bottom + 2 * groove_depth
    assert (l0, r0) == (pytest.approx(-bottom / 2), pytest.approx(bottom / 2))
    assert (l1, r1) == (pytest.approx(-top / 2), pytest.approx(top / 2))

    # 回填分层：垫层占 [0, C1+C2]，宽度即基础宽（未放坡前）
    cushion = dq.get("垫层|中粗砂|m3")
    ch0, ch1, cl0, cr0, _cl1, _cr1 = cushion.terms[0].geometry
    assert (ch0, ch1) == (0.0, pytest.approx((130 + 182) / 1000.0))
    assert cl0 == pytest.approx(-bottom / 2) and cr0 == pytest.approx(bottom / 2)

    # 钢筋记录整体外框（垫层顶到箱涵顶、外包半宽）；管材含量/降水类无断面范围
    steel = _results(unit)[elements["箱涵"].id].get("箱涵|钢筋|t")
    assert steel.terms[0].geometry == (
        0.1,
        pytest.approx(0.1 + 2.7),
        pytest.approx(-2.1),
        pytest.approx(2.1),
        pytest.approx(-2.1),
        pytest.approx(2.1),
    )
    pipes = _results(unit)[elements["混凝土管"].id].get("管材|Ⅱ级混凝土管 DN600|m")
    assert pipes.terms[0].geometry is None


def test_detail_dialog_hover_highlights_section(project, qapp) -> None:
    """表达式详情窗体：真实鼠标移动到分项行 → 断面画布收到高亮梯形。"""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtTest import QTest

    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog

    unit = project
    elements = {element.name: element for element in _elements(unit)}
    backfill = _results(unit)[elements["混凝土管"].id].get("回填|中粗砂|m3")

    dialog = ExpressionDetailDialog(
        None, backfill, ("element", elements["混凝土管"].id, None)
    )
    dialog.show()
    qapp.processEvents()
    assert dialog._scene is not None, "断面场景未加载（弹窗布局后必须构建）"

    table = dialog._term_table
    assert table.rowCount() >= 2
    # 中间符号表按面积行分页：第一页基本参数，后面每个面积行一页
    inter_symbols = [
        dialog._inter_table.item(row, 0).text()
        for row in range(dialog._inter_table.rowCount())
    ]
    assert {"t", "a", "C1", "C2", "iD", "oD", "b1", "B"} <= set(inter_symbols)
    titles = [
        dialog._inter_tabs.tabText(index)
        for index in range(dialog._inter_tabs.count())
    ]
    assert titles[0] == "基本参数"
    assert any(title.startswith("S1") for title in titles)
    # 面积页不再重复基本参数
    s1_table = dialog._inter_tabs.widget(1)
    s1_symbols = {
        s1_table.item(row, 0).text() for row in range(s1_table.rowCount())
    }
    assert not (
        s1_symbols & {"t", "a", "C1", "C2", "iD", "oD", "b", "b1", "B"}
    )
    viewport = table.viewport()
    pos = QPoint(
        table.columnViewportPosition(0) + 10,
        table.rowViewportPosition(0) + table.rowHeight(0) // 2,
    )
    QTest.mouseMove(viewport, pos)
    qapp.processEvents()
    if dialog._canvas._highlight is None:  # 个别平台 QTest 不投递悬停：直接补发移动事件
        event = QMouseEvent(
            QEvent.Type.MouseMove, QPointF(pos), QPointF(pos),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        )
        qapp.sendEvent(viewport, event)
        qapp.processEvents()

    highlight = dialog._canvas._highlight
    assert highlight is not None, "悬停分项行未产生断面高亮"
    # 高亮 = 该分项的梯形范围（自槽底深度区间 + 左右缘，m）
    # 多边形顶点序：(l0,h0) (r0,h0) (r1,h1) (l1,h1)
    expected = backfill.terms[0].geometry
    assert len(highlight) == 4
    assert highlight[0] == pytest.approx((expected[2], expected[0]), abs=1e-9)
    assert highlight[3] == pytest.approx((expected[4], expected[1]), abs=1e-9)
    dialog.close()


def test_detail_dialog_copy_expression(project, qapp) -> None:
    """数值计算式右侧的复制按钮：点击后完整算式进入系统剪贴板。"""
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QTextBrowser

    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog

    unit = project
    elements = {element.name: element for element in _elements(unit)}
    backfill = _results(unit)[elements["混凝土管"].id].get("回填|中粗砂|m3")
    dialog = ExpressionDetailDialog(
        None, backfill, ("element", elements["混凝土管"].id, None)
    )
    dialog.show()
    qapp.processEvents()

    # 底部完整算式框固定为 6 行文字高度，其余高度给断面图
    full = dialog.findChild(QTextBrowser)
    line_height = full.fontMetrics().lineSpacing()
    assert line_height * 6 <= full.height() <= line_height * 6 + 14

    copy_icon_key = dialog._copy_button.icon().cacheKey()
    dialog._copy_button.click()
    qapp.processEvents()
    assert QGuiApplication.clipboard().text() == dialog._full_text()
    assert dialog._copy_button.toolTip() == "已复制"
    assert dialog._copy_button.icon().cacheKey() != copy_icon_key  # 变成勾
    dialog._reset_copy_button()
    assert dialog._copy_button.icon().cacheKey() == copy_icon_key
    dialog.close()


def test_detail_dialog_centers_on_parent(project, qapp) -> None:
    """计算表达式窗体首次显示时居中到父窗体。"""
    from PySide6.QtWidgets import QWidget

    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog

    unit = project
    elements = {element.name: element for element in _elements(unit)}
    backfill = _results(unit)[elements["混凝土管"].id].get("回填|中粗砂|m3")
    parent = QWidget()
    parent.setGeometry(120, 80, 1200, 900)
    parent.show()
    qapp.processEvents()

    dialog = ExpressionDetailDialog(
        parent, backfill, ("element", elements["混凝土管"].id, None)
    )
    dialog.show()
    qapp.processEvents()
    assert dialog.frameGeometry().center() == parent.frameGeometry().center()
    dialog.close()
    parent.close()


def test_detail_dialog_construction_shows_no_extra_window(project, qapp) -> None:
    """构造表达式详情窗体时不能有额外顶层窗口被显示出来（闪烁回归）。

    背景：``_fit_tab_height()`` 在中间符号 QTabWidget 加入 body 布局之前就
    调 ``setVisible(True)``；无父 QWidget 一旦 setVisible(True) 就变成顶层
    窗口，于是双击工程量表的表达式列时，先闪一个 260×220 左右的空白小窗体
    （标签页），再弹出详情窗体。控件必须在创建时就挂到对话框上。
    """
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QWidget

    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog

    unit = project
    elements = {element.name: element for element in _elements(unit)}
    backfill = _results(unit)[elements["混凝土管"].id].get("回填|中粗砂|m3")

    shown: list[str] = []

    class _TopLevelShowWatcher(QObject):
        def eventFilter(self, obj, event):  # noqa: N802 - Qt 命名
            if (
                event.type() == QEvent.Type.Show
                and isinstance(obj, QWidget)
                and obj.isWindow()
            ):
                shown.append(type(obj).__name__)
            return False

    watcher = _TopLevelShowWatcher()
    qapp.installEventFilter(watcher)
    try:
        dialog = ExpressionDetailDialog(
            None, backfill, ("element", elements["混凝土管"].id, None)
        )
    finally:
        qapp.removeEventFilter(watcher)

    # 构造期（尚未 show）不应显示任何顶层窗口：有就说明某个控件被当成窗口弹出来了
    assert shown == [], f"构造期弹出了额外的顶层窗口：{shown}"
    dialog.close()


def test_bow_and_half_circle_highlights_use_arc_polygons(project) -> None:
    """管位扣减的高亮几何是弧线多边形，不再退化成外包矩形。

    默认同材质回填层的管位扣减已合并成一条「扣管位·弓形」；下 / 上坞塝
    材质不同时仍是「坞膀扣弓形」+「上半回填扣半圆」两条。
    """
    unit = project
    elements = {element.name: element for element in _elements(unit)}
    backfill = _results(unit)[elements["混凝土管"].id].get("回填|中粗砂|m3")
    terms = {term.note: term for term in backfill.terms}
    geometry = terms["扣管位·弓形"].geometry
    assert geometry, "扣管位·弓形 缺少高亮几何"
    # 弧线多边形：元素是 (x, y) 点，而不是 6 元组矩形
    assert isinstance(geometry[0], tuple), "扣管位·弓形 仍是外包矩形"
    assert len(geometry) > 6


def test_inter_table_hover_highlights_layer_edges(project, qapp) -> None:
    """中间符号行悬停：宽度行给横线，高度行给竖线（断面图上亮绿描边）。"""
    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog

    unit = project
    elements = {element.name: element for element in _elements(unit)}
    backfill = _results(unit)[elements["混凝土管"].id].get("回填|中粗砂|m3")
    dialog = ExpressionDetailDialog(
        None, backfill, ("element", elements["混凝土管"].id, None)
    )
    dialog.show()
    qapp.processEvents()
    assert dialog._scene is not None

    def line_for(table, symbol):
        rows = {
            table.item(row, 0).text(): row for row in range(table.rowCount())
        }
        dialog._on_inter_entered(table, rows[symbol], 0)
        dimension = dialog._canvas._dimension
        assert dimension is not None, f"{symbol} 没有尺寸标注"
        assert dimension.text.startswith(symbol)
        return dimension.points

    s1_table = dialog._inter_tabs.widget(1)
    # u1 / B1 是横线：两端 y 相同
    for symbol in ("u1", "B1"):
        line = line_for(s1_table, symbol)
        assert line and len(line) == 2
        assert line[0][1] == pytest.approx(line[1][1])
    # h1 是竖线：两端 x 相同
    for symbol in ("h1", "H1"):
        line = line_for(s1_table, symbol)
        assert line and len(line) == 2
        assert line[0][0] == pytest.approx(line[1][0])
    # 基本参数页的 B 也描出整个槽底横线
    basic_line = line_for(dialog._inter_tabs.widget(0), "B")
    assert basic_line and basic_line[0][1] == pytest.approx(basic_line[1][1])
    dialog.close()


def test_inter_table_hover_annotates_pipe_wall_and_diameter(project, qapp) -> None:
    """基本参数页悬停 t / iD / oD：管中心标高水平切线的交点向下引出标注。

    测量切面取管中心标高处的水平切线（与内外圆的交点为引出线起点），
    与工作面宽度 a 同款向下引出，不再是管顶竖向标注。
    """
    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog

    unit = project
    elements = {element.name: element for element in _elements(unit)}
    backfill = _results(unit)[elements["混凝土管"].id].get("回填|中粗砂|m3")
    dialog = ExpressionDetailDialog(
        None, backfill, ("element", elements["混凝土管"].id, None)
    )
    dialog.show()
    qapp.processEvents()
    assert dialog._scene is not None

    basic = dialog._inter_tabs.widget(0)
    rows = {basic.item(row, 0).text(): row for row in range(basic.rowCount())}
    for symbol, expected in (("t", 0.065), ("iD", 0.6), ("oD", 0.73)):
        dialog._on_inter_entered(basic, rows[symbol], 0)
        dimension = dialog._canvas._dimension
        assert dimension is not None, f"{symbol} 没有尺寸标注"
        assert dimension.text.startswith(symbol)
        (x1, y1), (x2, y2) = dimension.points
        assert y1 == pytest.approx(y2)  # 水平切线：两端同在管中心标高
        assert abs(x2 - x1) == pytest.approx(expected, abs=1e-6)
    dialog.close()


def test_user_expression_in_output(project) -> None:
    """埋深 / 数量列写的算式要以算式形式进入工程量计算表达式。"""
    unit = project
    elements = {element.name: element for element in _elements(unit)}
    dig = _results(unit)[elements["混凝土管"].id].get("开挖|Ⅲ类土|m3")
    # 埋深 "2.5+0.3"：挖方层厚 = 埋深原文 + 垫层/板厚调整（调整量也不预运算，
    # (65+130)/1000 写全图集壁厚与垫层厚）；数量 100 纯数字照旧
    assert "(2.5+0.3)*1000+(730-600)/2+130" in dig.expression
    assert dig.expression.endswith("/10^6*100")

    # 数量写算式：*数量 按原文进每条算式（不带多余括号）
    e4 = unit_vm.create_element(unit.id, category=1, name="数量算式", depth="3", amount="50*2")
    unit_vm.create_pipe(e4.id, mat="Ⅱ级混凝土管", dn=600, content="1")
    dig4 = _results(unit)[e4.id].get("开挖|Ⅲ类土|m3")
    assert "*50*2" in dig4.expression
    assert evaluate(dig4.expression) == pytest.approx(dig4.value, rel=0.005)


def test_well_point_expression_with_amount_expression(project) -> None:
    """降水量座数不预运算：CEILING(长度/井距,1)*侧数 写全，数量写算式时 /数量 不丢括号。

    v13 起井型参数是措施行的公式构件：间隔 / 侧数是参数 A / B，座数是公式 FA，
    这里走 AI 同一条写入口（apply_precipitation_wells）改参数。
    """
    from app.core.models.models import PcpPrecipitation
    from app.services.principle_edit import apply_precipitation_wells
    from sqlalchemy import select

    unit = project
    pp = orm.session().scalars(select(PcpPrecipitation)).first()
    # 阈值 1m → 深度 3m 命中轻型井点（井距 1.2m、双侧）
    apply_precipitation_wells(
        pp.id, {"轻型井点": {"enabled": True, "elevation": 1, "gap": 1.2, "sides": 2}}
    )
    element = unit_vm.create_element(unit.id, category=1, name="井点", depth="3", amount="40*2")
    unit_vm.create_pipe(element.id, mat="Ⅱ级混凝土管", dn=600, content="1")

    row = _results(unit)[element.id].get("降水|轻型井点|根")
    # 除数位置的括号是必需的（/(40*2)，不能写成 /40*2）；分子按通用公式代入
    # 规则不补括号——乘除同级左结合，40*2/1.2 与 (40*2)/1.2 等价
    assert row.expression == "CEILING(40*2/1.2,1)*2/(40*2)*40*2"
    assert row.value == pytest.approx(134.0)
    assert evaluate(row.expression) == pytest.approx(row.value)


def test_well_point_exact_division_keeps_count(project) -> None:
    """长度正好是井距整数倍时不多算一座：4.2/1.4 的浮点噪声只在求值内部收敛。

    4.2/1.4 在二进制浮点里是 3.0000000000000004，直接 ceil 会得 4 座；收敛后应为
    3 座，且**输出的算式里不能出现 ROUND 之类的收敛函数**（保持 Excel 标准写法）。
    """
    from app.core.models.models import PcpPrecipitation
    from app.services.principle_edit import apply_precipitation_wells
    from sqlalchemy import select

    unit = project
    pp = orm.session().scalars(select(PcpPrecipitation)).first()
    # 阈值 1m、井距 1.4m、单侧
    apply_precipitation_wells(
        pp.id, {"轻型井点": {"enabled": True, "elevation": 1, "gap": 1.4, "sides": 1}}
    )
    element = unit_vm.create_element(unit.id, category=1, name="整除井点", depth="3", amount="4.2")
    unit_vm.create_pipe(element.id, mat="Ⅱ级混凝土管", dn=600, content="1")

    row = _results(unit)[element.id].get("降水|轻型井点|根")
    assert row.expression == "CEILING(4.2/1.4,1)*1/4.2*4.2"
    assert "ROUND" not in row.expression
    assert row.value == pytest.approx(3.0)
    assert evaluate(row.expression) == pytest.approx(row.value)


def test_precipitation_measure_formula_is_editable(project) -> None:
    """降水措施是公式构件：改参数（间隔 / 侧数）或公式，工程量跟着变。

    v13 起座数不再写死在引擎里：默认公式 ``CEILING(count/A,1)*B/count``，
    A = 间隔、B = 侧数；用户把公式改成别的（这里 ×2）就按新公式算。
    """
    from app.core.models.models import PcpPrecipitation
    from app.core.calc.engine import load_params
    from sqlalchemy import select

    unit = project
    pp = orm.session().scalars(select(PcpPrecipitation)).first()
    from app.services.precipitation import materialize_component

    measure = pp.measure_of("light_well")
    measure.min_depth = 1.0
    component = materialize_component(measure)
    for row in component.params:
        if row.key == "A":
            row.value = "间隔 m|2"
        elif row.key == "B":
            row.value = "侧数|4"
    project_io.commit()
    element = unit_vm.create_element(unit.id, category=1, name="参数井点", depth="3", amount="40")
    unit_vm.create_pipe(element.id, mat="Ⅱ级混凝土管", dn=600, content="1")

    row = _results(unit)[element.id].get("降水|轻型井点|根")
    assert row.expression == "CEILING(40/2,1)*4/40*40"
    assert row.value == pytest.approx(80.0)

    # 改公式（×2）：参数与算式一起变
    for row in component.params:
        if row.key == "FA":
            row.value = "降水|轻型井点|根|CEILING(count/A,1)*B/count*2"
    project_io.commit()
    row = _results(unit)[element.id].get("降水|轻型井点|根")
    assert row.expression == "CEILING(40/2,1)*4/40*2*40"
    assert row.value == pytest.approx(160.0)
    assert load_params(component)["FA"][1].endswith("*2")


def test_wet_soil_custom_formula_uses_dig_variable(project) -> None:
    """湿土排水默认公式就是引擎给的「湿土挖方」变量；改成 wet*1.1 后按公式算。

    默认公式（``wet``）逐字节复用挖方算式（见基准文件），改过之后按普通公式
    求值，挖方算式作为变量代入（顶层加减会补括号）。
    """
    from app.core.models.models import PcpPrecipitation
    from sqlalchemy import select

    unit = project
    pp = orm.session().scalars(select(PcpPrecipitation)).first()
    # 只留湿土排水：删掉四个井点行（行即选用）
    for measure in [m for m in pp.measures if m.key != "wet_soil"]:
        orm.session().delete(measure)
    from app.services.precipitation import materialize_component

    wet = pp.measure_of("wet_soil")
    wet_component = materialize_component(wet)
    project_io.commit()
    element = unit_vm.create_element(unit.id, category=1, name="湿土", depth="3", amount="10")
    unit_vm.create_pipe(element.id, mat="Ⅱ级混凝土管", dn=600, content="1")

    base = _results(unit)[element.id].get("降水|湿土排水|m3")
    assert base is not None and base.value > 0

    for row in wet_component.params:
        if row.key == "FA":
            row.value = "降水|湿土排水|m3|wet*1.1"
    project_io.commit()
    scaled = _results(unit)[element.id].get("降水|湿土排水|m3")
    assert scaled.value == pytest.approx(base.value * 1.1)
    # 挖方算式作为 wet 变量代入（顶层加减补括号），再乘 1.1
    assert scaled.expression.startswith("(") and "*1.1" in scaled.expression
    assert evaluate(scaled.expression) == pytest.approx(scaled.value)


def test_steps_match_expression(project) -> None:
    """中间步骤与算式同源：各步算式按顺序拼接 = 完整算式，多项条目每项都有说明。"""
    unit = project
    checked = 0
    for element in _elements(unit):
        for quantity in sorted_items(_results(unit)[element.id]):
            steps = quantity.steps()
            joined = "".join(text for _note, text in steps) or "0"
            assert joined == quantity.expression, f"{quantity.key}：步骤拼接 ≠ 算式"
            if len(steps) > 1:
                assert all(note for note, _text in steps), f"{quantity.key} 有没说明的步骤"
                checked += 1
    assert checked, "基准算例里应有多步条目"


def test_baseline_file(project) -> None:
    """基准回归：结果与 tests/baselines/对拍工程.json 一致。"""
    unit = project
    summary, detail = unit_vm.compute_unit(unit.id)
    current = _as_baseline(summary, detail)

    baseline_path = BASELINE_DIR / "对拍工程.json"
    if not baseline_path.exists():  # 首次运行生成基准，人工确认后冻结
        BASELINE_DIR.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps(current, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
        )
        pytest.skip("已生成基准文件，请人工确认数值后重跑")
    frozen = json.loads(baseline_path.read_text(encoding="utf-8"))
    assert current == frozen, "计算结果与基准不一致：若为有意修改，请更新 baselines 文件并复核"


def test_compute_elements_only_calculates_selected(project, monkeypatch) -> None:
    """工程量面板只算选中构件，不再随单位工程构件数线性变慢。"""
    from app.core.calc import engine

    unit = project
    elements = _elements(unit)
    target = elements[0]
    calls: list[int] = []
    real = engine.compute_element

    def wrapped(info):
        calls.append(info.amount)
        return real(info)

    monkeypatch.setattr(engine, "compute_element", wrapped)
    summary, detail = unit_vm.compute_elements([target.id])

    assert [row.id for row, _dq in detail] == [target.id]
    assert len(calls) == 1
    assert summary.get("开挖|Ⅲ类土|m3") is not None


def test_principle_lookup_cache_invalidated_on_create(project) -> None:
    """原则名称缓存命中“未找到”后，新建同名原则并 commit 必须立即失效。"""
    from app.core.calc.engine import lookup_principle
    from app.core.models import base as orm
    from app.core.models.models import PcpFoundation

    unit = project
    name = "缓存失效测试地基"
    session = orm.session()
    assert lookup_principle(session, PcpFoundation, name) is None
    created = project_io.create_foundation(name)
    assert created is not None and created.name == name
    assert lookup_principle(orm.session(), PcpFoundation, name) is created


def test_width_tables_cache_invalidated_on_edit(project) -> None:
    """面宽表缓存必须随面宽原则 / 宽度行修改而失效。"""
    from app.core.calc.engine import _width_tables
    from app.core.models import base as orm
    from app.core.models.models import PcpWidth, WidthItem

    session = orm.session()
    pw = session.query(PcpWidth).order_by(PcpWidth.order_no, PcpWidth.id).first()
    assert pw is not None and pw.items
    row = session.query(WidthItem).filter(WidthItem.width_id == pw.id).first()
    assert row is not None
    before = row.width
    first_widths, _ = _width_tables(pw)
    # 管径档结构：{类别: [(管径下限 mm, 宽度 mm), …]}（默认整表预填 31 档）
    assert dict(first_widths[row.pipe_type])[int(row.dn)] == before

    row.width = before + 0.123
    project_io.commit()
    after_widths, _ = _width_tables(session.get(PcpWidth, pw.id))
    assert dict(after_widths[row.pipe_type])[int(row.dn)] == pytest.approx(before + 0.123)


def _as_baseline(summary: QDict, detail) -> dict:
    document: dict[str, object] = {
        "定额汇总": {
            quantity.key: {
                "value": round(quantity.value, 4),
                "expression": quantity.expression,
            }
            for quantity in sorted_items(summary)
        },
        "清单": [],
    }
    for row, dq in detail:
        document["清单"].append(
            {
                "name": row.name,
                "category": row.category,
                "spec": row.spec,
                "amount": row.amount_value,
                "error": row.error,
                "quantities": {
                    quantity.key: {
                        "value": round(quantity.value, 4),
                        "expression": quantity.expression,
                    }
                    for quantity in sorted_items(dq)
                },
            }
        )
    return document


def _elements(unit):
    from app.core.models.models import Element
    from sqlalchemy import select

    from app.core.models import base as orm

    return list(
        orm.session().scalars(select(Element).where(Element.unit_id == unit.id).order_by(Element.order_no))
    )


def test_box_culvert_steel(project) -> None:
    """箱涵钢筋 = 含钢量 × (底板 + 箱涵壁 + 顶板)。"""
    unit = project
    elements = {element.name: element for element in _elements(unit)}
    info = _input_of(elements["箱涵"])
    dq = compute_element(info)
    bottom = dq.get("箱涵|底板|m3").value / info.amount
    wall = dq.get("箱涵|箱涵壁|m3").value / info.amount
    roof = dq.get("箱涵|顶板|m3").value / info.amount
    steel = dq.get("箱涵|钢筋|t").value / info.amount
    assert steel == pytest.approx(0.15 * (bottom + wall + roof), rel=1e-9)


# --------------------------------------------------------------------------- #
# 顶管 / 牵引管（1.0 mcE4 / mcE5：只算管材）
# --------------------------------------------------------------------------- #
def test_trenchless_only_pipes(project) -> None:
    """顶管 / 牵引管不开槽：只有 “顶管|…” / “拖拉管|…” 一条管材量 × 长度。"""
    from app.core.models.models import CATEGORY_JACKING, CATEGORY_PULLING

    unit = project
    jacking = unit_vm.create_element(
        unit.id, category=CATEGORY_JACKING, name="顶管 D1000", depth="5", amount="30"
    )
    unit_vm.create_pipe(jacking.id, mat="钢筋混凝土钢承口管 顶管", dn=1000, content="1")
    pulling = unit_vm.create_element(
        unit.id, category=CATEGORY_PULLING, name="拖拉管 D400", depth="2.5", amount="20*2"
    )
    unit_vm.create_pipe(pulling.id, mat="PE给水管", dn=400, content="1")

    results = _results(unit)
    jacking_dq = results[jacking.id]
    pulling_dq = results[pulling.id]
    assert list(jacking_dq.keys()) == ["顶管|钢筋混凝土钢承口管 顶管 DN1000|m"]
    assert list(pulling_dq.keys()) == ["拖拉管|PE给水管 DN400|m"]
    assert jacking_dq.get("顶管|钢筋混凝土钢承口管 顶管 DN1000|m").value == pytest.approx(30.0)
    # 数量写算式：*数量 按原文进算式（乘除左结合，不带多余括号）
    assert pulling_dq.get("拖拉管|PE给水管 DN400|m").expression == "1*20*2"
    # 沟槽 / 回填 / 降水 / 围护 / 基础一概没有
    for key in [*jacking_dq.keys(), *pulling_dq.keys()]:
        assert not key.startswith(("开挖|", "回填|", "垫层|", "围护|", "支撑|", "降水|", "管道基础|"))

    # 没有录入管材：算不出量但也不该报“覆土不足”
    empty = unit_vm.create_element(
        unit.id, category=CATEGORY_JACKING, name="没录管材", depth="5", amount="10"
    )
    _summary, detail = unit_vm.compute_unit(unit.id)
    rows = {row.id: row for row, _dq in detail}
    assert compute_element(_input_of(empty)) is None
    assert rows[empty.id].error == "未录入管材，顶管 / 牵引管只计算管材。"


def test_buried_atlas_param_rows_show_atlas_defaults_and_apply(project) -> None:
    """直埋管道显示管道壁厚 / 工作面加宽 / 垫层厚 / 基础厚：默认按图集，改值生效。"""
    from app.core.models.models import ElementParam

    unit = project
    element = {item.name: item for item in _elements(unit)}["混凝土管"]
    rows = [(param.key, param.unit, param.lock_name) for param in unit_vm.param_rows(element.id)]
    assert rows == [
        ("管道外径", "mm", True),
        ("管道内径", "mm", True),
        ("管道壁厚", "mm", True),
        ("工作面加宽", "mm", True),
        ("垫层厚", "mm", True),
        ("基础厚", "mm", True),
    ]
    # 空值行 = 自动按图集：灰字显示的自动值就是图集行（DN600 Ⅱ级 120°）
    assert unit_vm.auto_atlas_params(element) == {
        "管道壁厚": 65.0,
        "工作面加宽": 130.0,
        "垫层厚": 130.0,
        "基础厚": 182.0,
    }

    def param_value(name: str) -> float:
        return _results(unit)[element.id].get(name).value

    amount = {row.name: row for row in unit_vm.element_rows(unit.id)}["混凝土管"].amount_value
    base_form = param_value("管道基础|模板|m2")
    # 垫层厚 130 → 260：基础模板 = (C1+C2)×2/1000 变厚；清空回到自动
    thickness = next(item for item in element.params if item.key == "垫层厚")
    unit_vm.update_param(thickness.id, value="260")
    assert param_value("管道基础|模板|m2") == pytest.approx(base_form * (260 + 182) / (130 + 182), rel=1e-9)
    unit_vm.update_param(thickness.id, value="")
    assert param_value("管道基础|模板|m2") == pytest.approx(base_form, rel=1e-9)

    # 工作面加宽 130 → 260：基础宽 +0.26m，管道基础混凝土按 (C1+C2)/1000 × 0.26 增加
    base_found = param_value("管道基础|混凝土|m3")
    width_param = next(item for item in element.params if item.key == "工作面加宽")
    unit_vm.update_param(width_param.id, value="260")
    assert param_value("管道基础|混凝土|m3") - base_found == pytest.approx(
        (130 + 182) / 1000.0 * 0.26 * amount, rel=1e-9
    )
    unit_vm.update_param(width_param.id, value="")

    # 基础厚 182 → 0：管座取消，基础模板只剩垫层厚 130
    foundation = next(item for item in element.params if item.key == "基础厚")
    unit_vm.update_param(foundation.id, value="0")
    assert param_value("管道基础|模板|m2") == pytest.approx(0.26 * amount, rel=1e-9)

    # 单位不是 mm 的同名参数只是普通参数行（不锁定），不影响图集取值
    orm.session().add(ElementParam(element_id=element.id, key="工作面加宽", unit="cm", value="30"))
    project_io.commit()
    orm.session().expire_all()  # 关系集合是旧数据，手动失效后才看得到新行
    rows = [(param.key, param.unit, param.lock_name) for param in unit_vm.param_rows(element.id)]
    assert ("工作面加宽", "cm", False) in rows
    assert unit_vm.auto_atlas_params(element)["工作面加宽"] == 130.0


def test_atlas_param_rows_scope_by_category(project) -> None:
    """基础厚只属于直埋：包封 / 箱涵 / 管廊不显示也不能加，顶管 / 牵引管三行都不显示。"""
    from app.core.models.models import (
        CATEGORY_GALLERY,
        CATEGORY_JACKING,
        CATEGORY_PULLING,
        ElementParam,
    )
    from app.core.param_naming import PARAM_A_NAME, PARAM_C2_NAME

    unit = project
    box = {item.name: item for item in _elements(unit)}["箱涵"]
    assert [param.key for param in unit_vm.param_rows(box.id)][-2:] == ["工作面加宽", "垫层厚"]
    # 基础厚既不能加也不能改名进来
    assert unit_vm.create_param(box.id, key=PARAM_C2_NAME, unit="mm", value="500") is None
    row = unit_vm.create_param(box.id, key="含钢量", unit="kg/m3", value="150")
    assert unit_vm.update_param(row.id, key=PARAM_C2_NAME, unit="mm") is None
    assert (row.key, row.unit, row.value) == ("含钢量", "kg/m3", "150")

    # 老库残留的基础厚行不显示、不参与计算（基础厚恒为 0）
    before = {quantity.key: quantity.value for quantity in sorted_items(_results(unit)[box.id])}
    orm.session().add(ElementParam(element_id=box.id, key=PARAM_C2_NAME, unit="mm", value="500"))
    project_io.commit()
    orm.session().expire_all()  # 关系集合是旧数据，手动失效后才看得到新行
    assert PARAM_C2_NAME not in [param.key for param in unit_vm.param_rows(box.id)]
    after = {quantity.key: quantity.value for quantity in sorted_items(_results(unit)[box.id])}
    assert after == before

    # 包封埋管同样不显示基础厚；工作面加宽 / 垫层厚保留
    encased = {item.name: item for item in _elements(unit)}["包封管"]
    assert [param.key for param in unit_vm.param_rows(encased.id)][-2:] == ["工作面加宽", "垫层厚"]
    assert unit_vm.create_param(encased.id, key=PARAM_C2_NAME, unit="mm", value="500") is None
    # 管廊与箱涵同规则
    gallery = unit_vm.create_element(unit.id, category=CATEGORY_GALLERY, name="管廊")
    assert [param.key for param in unit_vm.param_rows(gallery.id)][-2:] == ["工作面加宽", "垫层厚"]
    assert unit_vm.create_param(gallery.id, key=PARAM_C2_NAME, unit="mm", value="500") is None

    # 顶管 / 牵引管只算管材：三行都不显示，新增也被拒
    for category in (CATEGORY_JACKING, CATEGORY_PULLING):
        element = unit_vm.create_element(unit.id, category=category, name="非开挖")
        assert unit_vm.param_rows(element.id) == []
        assert unit_vm.create_param(element.id, key=PARAM_A_NAME, unit="mm", value="100") is None


def test_encased_keeps_editable_atlas_params_and_they_apply(project) -> None:
    """包封埋管显示外径 / 内径 + 包封宽高 + 工作面加宽 / 垫层厚，改垫层厚生效。"""
    from app.core.models.models import CATEGORY_ENCASED, ElementParam
    from app.core.param_naming import PARAM_C1_NAME, PARAM_C2_NAME

    unit = project
    element = {item.name: item for item in _elements(unit)}["包封管"]
    keys = [param.key for param in unit_vm.param_rows(element.id)]
    assert keys == ["管道外径", "管道内径", "包封宽", "包封高", "工作面加宽", "垫层厚"]
    # 基础厚不显示（恒为 0）——库里就算有旧行也看不到
    orm.session().add(ElementParam(element_id=element.id, key=PARAM_C2_NAME, unit="mm", value="500"))
    project_io.commit()
    orm.session().expire_all()  # 关系集合是旧数据，手动失效后才看得到新行
    assert PARAM_C2_NAME not in [param.key for param in unit_vm.param_rows(element.id)]

    before = _results(unit)[element.id].get("垫层|混凝土|m3").value
    param = next(
        item for item in element.params if item.key == PARAM_C1_NAME
    )
    unit_vm.update_param(param.id, value="200")  # 垫层厚 100 → 200
    after = _results(unit)[element.id].get("垫层|混凝土|m3").value
    assert after == pytest.approx(before * 2, rel=1e-9)


def test_category_switch_reconciles_atlas_rows(project) -> None:
    """类别切换按新类别增删图集行：基础厚跟着直埋，切到非开挖类别三行全删。"""
    from app.core.models.models import (
        CATEGORY_BOX_CULVERT,
        CATEGORY_ENCASED,
        CATEGORY_JACKING,
    )

    unit = project
    element = {item.name: item for item in _elements(unit)}["混凝土管"]
    assert [param.key for param in unit_vm.param_rows(element.id)] == [
        "管道外径",
        "管道内径",
        "管道壁厚",
        "工作面加宽",
        "垫层厚",
        "基础厚",
    ]

    # 直埋 → 包封：基础厚 / 壁厚行删掉（包封断面由自身参数决定）
    unit_vm.update_element(element.id, category=CATEGORY_ENCASED)
    assert [param.key for param in unit_vm.param_rows(element.id)] == [
        "管道外径",
        "管道内径",
        "工作面加宽",
        "垫层厚",
    ]

    # 包封 → 箱涵：同样只留工作面加宽 / 垫层厚（外加两行管道直径）
    unit_vm.update_element(element.id, category=CATEGORY_BOX_CULVERT)
    assert [param.key for param in unit_vm.param_rows(element.id)] == [
        "管道外径",
        "管道内径",
        "工作面加宽",
        "垫层厚",
    ]

    # 箱涵 → 直埋：壁厚 / 基础厚行补回，且按 v9 自动匹配写值
    unit_vm.update_element(element.id, category=1)
    rows = [(param.key, param.value) for param in unit_vm.param_rows(element.id)]
    assert [key for key, _value in rows] == [
        "管道外径",
        "管道内径",
        "管道壁厚",
        "工作面加宽",
        "垫层厚",
        "基础厚",
    ]
    refreshed = {
        param.key: param.value for param in unit_vm.param_rows(element.id)
    }
    assert refreshed["基础厚"] != ""  # 自动匹配已从候选里选了当前围护原则的组

    # 直埋 → 顶管：图集参数行全删，但外径 / 内径两行仍保留（只算管材）
    unit_vm.update_element(element.id, category=CATEGORY_JACKING)
    assert [param.key for param in unit_vm.param_rows(element.id)] == [
        "管道外径",
        "管道内径",
    ]


def _input_of(element):
    from app.core.models.models import PcpEnclosure, PcpFoundation
    from sqlalchemy import select

    from app.core.calc.engine import resolve_element_principles
    from app.core.models import base as orm

    session = orm.session()
    pe = session.scalar(select(PcpEnclosure).where(PcpEnclosure.name == element.pe_name))
    pf = session.scalar(select(PcpFoundation).where(PcpFoundation.name == element.pf_name))
    _pe, _pf, pp, pw = resolve_element_principles(element, session)
    return build_element_input(element, pe, pf, pp=pp, pw=pw)


def test_width_tier_follows_pipe_dn(project) -> None:
    """面宽档位按第一根管的管径取（向百位取整，旧版 GetWidthOrB 口径）。"""
    from app.core.models import base as orm
    from app.core.models.models import PcpWidth, WidthItem

    unit = project
    element = {item.name: item for item in _elements(unit)}["混凝土管"]
    session = orm.session()
    pw = session.query(PcpWidth).order_by(PcpWidth.order_no, PcpWidth.id).first()
    assert pw is not None
    for row in list(pw.items):
        session.delete(row)
    session.flush()
    session.add(WidthItem(width_id=pw.id, pipe_type="混凝土管-刚性接口", dn=0, width=400, kind="work", order_no=0))
    session.add(WidthItem(width_id=pw.id, pipe_type="混凝土管-刚性接口", dn=600, width=900, kind="work", order_no=1))
    project_io.commit()
    # 构件 DN600 → 命中 600 档（而不是首档 400）
    dq = _results(unit)[element.id]
    assert "900*2" in dq.get("开挖|Ⅲ类土|m3").expression
