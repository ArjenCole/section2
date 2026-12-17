"""断面示意图测试（M8）：场景构建的几何数据与旧版 mcPictureBox 语义一致。

所有用例都在 tmp_path 下建工程，不碰用户目录里的任何真实文件；
Qt 部分用离屏平台渲染，不弹窗口。
"""

from __future__ import annotations

import pytest

from app.core.models import base as orm
from app.services import project_io
from app.services.project_io import NewProjectSpec


@pytest.fixture()
def project_with_element(tmp_path):
    """一个带默认围护/地基原则的工程 + 一条 Dn1200 直埋混凝土管。"""
    spec = NewProjectSpec(
        path=tmp_path / "断面工程.stn2",
        project_name="断面工程",
        unit_names=["雨水工程"],
    )
    project_io.new_project(spec)
    from app.viewmodels import unit_vm

    unit_id = project_io.units(project_io.segments()[0].id)[0].id
    element = unit_vm.create_element(unit_id, category=1, name="雨水管 D1200")
    unit_vm.create_pipe(element.id, mat="Ⅱ级钢筋混凝土管", dn=1200)
    unit_vm.update_element(element.id, depth="2.5", amount="100")
    return element.id


def _make_view(qapp, element_id):
    from app.views.panels.section_view import SectionView

    view = SectionView()
    view.resize(320, 420)
    view.set_element(element_id)
    return view


def test_section_view_wheel_zoom_and_drag(qapp, project_with_element) -> None:
    """断面图：滚轮缩放、中键拖动、手形 / 握拳 / 默认光标切换。"""
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent, QWheelEvent

    view = _make_view(qapp, project_with_element)
    view.show()
    qapp.processEvents()

    qapp.sendEvent(view, QEvent(QEvent.Type.Enter))
    assert view.cursor().shape() == Qt.CursorShape.OpenHandCursor

    before = view._view_zoom
    wheel = QWheelEvent(
        QPointF(160, 200),
        QPointF(160, 200),
        QPoint(0, 0),
        QPoint(0, 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    qapp.sendEvent(view, wheel)
    assert view._view_zoom > before

    start = QPointF(160, 200)
    pan_before = QPointF(view._pan)
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        start,
        start,
        Qt.MouseButton.MiddleButton,
        Qt.MouseButton.MiddleButton,
        Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(view, press)
    assert view.cursor().shape() == Qt.CursorShape.ClosedHandCursor

    moved = QPointF(190, 220)
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        moved,
        moved,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.MiddleButton,
        Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(view, move)
    assert view._pan.x() == pytest.approx(pan_before.x() + 30)
    assert view._pan.y() == pytest.approx(pan_before.y() + 20)

    release = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        moved,
        moved,
        Qt.MouseButton.MiddleButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(view, release)
    assert view.cursor().shape() == Qt.CursorShape.OpenHandCursor

    # 左键拖拽与中键等效
    pan_before = QPointF(view._pan)
    left_press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        start,
        start,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(view, left_press)
    assert view.cursor().shape() == Qt.CursorShape.ClosedHandCursor
    left_moved = QPointF(200, 230)
    left_move = QMouseEvent(
        QEvent.Type.MouseMove,
        left_moved,
        left_moved,
        Qt.MouseButton.NoButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(view, left_move)
    assert view._pan.x() == pytest.approx(pan_before.x() + 40)
    assert view._pan.y() == pytest.approx(pan_before.y() + 30)
    left_release = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        left_moved,
        left_moved,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    qapp.sendEvent(view, left_release)
    assert view.cursor().shape() == Qt.CursorShape.OpenHandCursor

    # 双击中键 / 右键恢复默认视图
    for button in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton):
        double_click = QMouseEvent(
            QEvent.Type.MouseButtonDblClick,
            start,
            start,
            button,
            button,
            Qt.KeyboardModifier.NoModifier,
        )
        qapp.sendEvent(view, double_click)
        assert view._view_zoom == pytest.approx(1.0)
        assert view._pan.x() == pytest.approx(0.0)
        assert view._pan.y() == pytest.approx(0.0)

    qapp.sendEvent(view, QEvent(QEvent.Type.Leave))
    assert view.cursor().shape() == Qt.CursorShape.ArrowCursor
    view.close()


def test_trench_scene_geometry(qapp, project_with_element) -> None:
    """沟槽场景：分层回填段、总深与槽顶宽都来自计算引擎的同一套函数。"""
    from app.core.calc.engine import build_atlas_query, build_element_input, resolve_atlas
    from app.views.panels.section_view import _build_scene

    scene, hint = _build_scene(project_with_element, 320, 420)
    assert hint == ""
    assert scene is not None
    # 分层键自底向上：换填（无换填层时为 0）→ 垫层 → 坞膀下半/上半 → 管顶50 → 覆土
    keys = [segment.key for segment in scene.segments if segment.h_delta > 0]
    assert keys[0].startswith(("换填|", "垫层|"))
    assert any(key.startswith("垫层|") for key in keys)
    assert sum(key.startswith("回填|") for key in keys) >= 3
    assert keys[-1].startswith("回填|")
    # 总深 = 埋深 + (换填 + 壁厚 + 垫层)/1000，槽顶宽 > 槽底宽（放坡）
    assert scene.total_h > 2.5
    assert scene.top_width > 0
    assert 0 < scene.zoom <= 1.0
    # 图集参数文本与本体形状（外皮圆 + 内壁圆）
    assert scene.atlas_text.startswith("oD=")
    kinds = [shape.kind for shape in scene.shapes]
    assert kinds.count("Ellipse") == 2


def test_trench_scene_follows_dock_cover_h(qapp, project_with_element) -> None:
    """管顶回填高度的 cm 数直接决定断面图上的管顶以上层厚。"""
    from app.views.panels.section_view import _build_scene

    def scene_of():
        scene, hint = _build_scene(project_with_element, 320, 420)
        assert hint == "" and scene is not None
        # 覆土层是最后一层：其层底标高 = 管顶 + cover_h
        return scene, scene.segments[-1].h_current

    scene, cover_bottom = scene_of()
    assert scene.segments[-2].h_delta == pytest.approx(0.5)  # 默认 50cm

    precipitation = project_io.precipitations()[0]
    precipitation.cover_h = 30.0
    project_io.commit()
    orm.session().expire_all()
    custom, custom_bottom = scene_of()
    assert custom.segments[-2].h_delta == pytest.approx(0.3)
    assert custom_bottom == pytest.approx(cover_bottom - 0.2)
    # 断面总深 / 槽顶宽与回填高度无关（只移动材质分界）
    assert custom.total_h == pytest.approx(scene.total_h)
    assert custom.top_width == pytest.approx(scene.top_width)

    # 0cm：管顶以上层消失，覆土直接从管顶起
    precipitation = project_io.precipitations()[0]
    precipitation.cover_h = 0.0
    project_io.commit()
    orm.session().expire_all()
    zero, zero_bottom = scene_of()
    assert zero_bottom == pytest.approx(cover_bottom - 0.5)
    assert zero.total_h == pytest.approx(scene.total_h)


def test_lr_walk_layers_keeps_each_side_aligned() -> None:
    """左右放坡系数不同：每侧折线连续，槽顶半宽按本侧坡度累加（不取两侧平均）。"""
    from types import SimpleNamespace as NS

    from app.core.calc.tracer import dim
    from app.views.panels.section_view import _walk_layers_sided

    def level(height, slope, step_width=0.0):
        component = NS(params=[NS(key="A", value=f"放坡系数 1:X|{slope}")])
        return NS(h=height, step_width=step_width, components=[component])

    layers = [("a", dim(1.5), ""), ("b", dim(1.5), "")]
    left, right = _walk_layers_sided(
        [level(-1, 0.5)], [level(-1, 0.0)], layers, bottom=1.0, depth=3.0
    )
    for segments, slope in ((left, 0.5), (right, 0.0)):
        for previous, segment in zip(segments, segments[1:]):
            start = previous.bottom / 2 + previous.h_delta * previous.slope
            assert segment.bottom / 2 == pytest.approx(start)
        top_half = segments[-1].bottom / 2 + segments[-1].h_delta * segments[-1].slope
        assert top_half == pytest.approx(1.0 / 2 + 3.0 * slope)


def test_view_renders_offscreen(qapp, project_with_element) -> None:
    """离屏渲染不崩，且选中清空后回到占位提示。"""
    view = _make_view(qapp, project_with_element)
    view.grab()  # 强制走一遍 paintEvent
    assert view._scene is not None
    view.set_element(None)
    view.grab()
    assert view._scene is None
    assert view._hint == "请选择构件条目"


def test_scene_without_principle(qapp, tmp_path) -> None:
    spec = NewProjectSpec(path=tmp_path / "无原则.stn2", unit_names=["雨水工程"])
    project_io.new_project(spec)
    from app.viewmodels import unit_vm

    unit_id = project_io.units(project_io.segments()[0].id)[0].id
    element = unit_vm.create_element(unit_id, category=1, name="无原则管")
    unit_vm.update_element(element.id, pe_name="不存在的原则")
    view = _make_view(qapp, element.id)
    assert view._scene is None
    assert "原则" in view._hint
    assert orm.is_open()


def test_detail_reload_sentinel_zero_without_project(qapp) -> None:
    """未打开工程时的空明细重载（哨兵 id=0）不得触碰工作库。

    VM 的 ``load_unit(None)`` 发 ``detail_loaded(0, [], [], [])``——0 是
    “没有条目”的哨兵，不是真实 id；断面刷新必须把它与 None 同等对待，
    否则启动时（尚未打开项目）就抛 NoProjectOpenError。
    """
    assert not orm.is_open()
    from app.viewmodels.unit_vm import UnitViewModel
    from app.views.panels.unit_panel import UnitPanel

    panel = UnitPanel()  # __init__ 即走 _show_unit(None) → load_unit(None)
    panel._vm = UnitViewModel()
    panel._vm.detail_loaded.connect(panel._on_detail_loaded)
    panel._vm.load_unit(None)  # 空明细重载：哨兵 0
    panel._on_detail_loaded(0, [], [], [])  # 同一哨兵直接走处理器也不崩
    assert not orm.is_open()


def test_stale_detail_id_after_project_close(qapp, project_with_element) -> None:
    """回归（2026-10-29 08:29）：工程关闭后延迟到达的旧 id 不得再查工作库。

    现场栈：``_on_detail_loaded → _refresh_section_for → set_element →
    _build_scene → orm.session() → NoProjectOpenError``。旧 id 不是 None，
    必须在进断面构建前被拦住。
    """
    from app.views.panels.section_view import _build_group_scene, _build_scene
    from app.views.panels.unit_panel import UnitPanel

    stale_id = project_with_element
    project_io.close_project()
    assert not orm.is_open()

    panel = UnitPanel()
    # 延迟信号直接打到处理器：必须静默忽略，不能抛
    panel._on_detail_loaded(stale_id, [], [], [])
    panel._refresh_section_for(stale_id)
    assert panel._section_view._element_id is None

    # 兜底：即使有人绕过面板直接构建场景，也只能返回提示
    scene, hint = _build_scene(stale_id, 320, 420)
    assert scene is None and hint == "尚未打开项目"
    scene, hint = _build_group_scene(1, 320, 420)
    assert scene is None and hint == "尚未打开项目"


# --------------------------------------------------------------------------- #
# 分层递推的进度保护（2026-10-29：分级高度异常时旧版 while True 会卡死）
# --------------------------------------------------------------------------- #
def _walk_level(height, slope=0.5, step_width=0.0):
    from types import SimpleNamespace as NS

    component = NS(params=[NS(key="A", value=f"放坡系数 1:X|{slope}")])
    return NS(h=height, step_width=step_width, components=[component])


def _walk_layers():
    from app.views.panels import section_view

    return section_view._walk_layers


def test_walk_layers_normal_has_no_problem() -> None:
    from app.core.calc.tracer import dim

    problem: list[str] = []
    segments = _walk_layers()(
        [_walk_level(-1)],
        [("a", dim(1.5), ""), ("b", dim(1.5), "")],
        bottom=1.0,
        depth=3.0,
        problem=problem,
    )
    assert problem == []
    assert segments


def test_walk_layers_stops_on_zero_height_level() -> None:
    """固定级高为 0：递推无法前进，必须立即停下（旧版会原地死循环）。"""
    from app.core.calc.tracer import dim

    problem: list[str] = []
    segments = _walk_layers()(
        [_walk_level(0.0)],
        [("a", dim(1.5), "")],
        bottom=1.0,
        depth=3.0,
        problem=problem,
    )
    assert problem and "围护分级高度异常" in problem[0]
    assert segments == []


def test_walk_layers_stops_on_non_monotonic_levels() -> None:
    """固定级高之和大于槽深后出现非单调标高：不得死循环，也不得画出负段。"""
    from app.core.calc.tracer import dim

    problem: list[str] = []
    segments = _walk_layers()(
        [_walk_level(4.0), _walk_level(-1), _walk_level(2.0)],
        [("a", dim(1.5), ""), ("b", dim(1.5), "")],
        bottom=1.0,
        depth=3.0,
        problem=problem,
    )
    assert problem and "围护分级高度异常" in problem[0]
    assert all(segment.h_delta >= 0 for segment in segments)


def test_walk_layers_stops_at_iteration_cap(monkeypatch) -> None:
    from app.core.calc.tracer import dim
    from app.views.panels import section_view

    monkeypatch.setattr(section_view, "_MAX_WALK_STEPS", 1)
    problem: list[str] = []
    section_view._walk_layers(
        [_walk_level(1.0), _walk_level(-1)],
        [("a", dim(1.5), ""), ("b", dim(1.5), "")],
        bottom=1.0,
        depth=3.0,
        problem=problem,
    )
    assert problem and "步数异常" in problem[0]


def test_walk_layers_sided_stops_on_zero_height_level() -> None:
    from app.core.calc.tracer import dim
    from app.views.panels.section_view import _walk_layers_sided

    problem: list[str] = []
    left, right = _walk_layers_sided(
        [_walk_level(0.0)],
        [_walk_level(-1)],
        [("a", dim(1.5), "")],
        bottom=1.0,
        depth=3.0,
        problem=problem,
    )
    assert problem and "围护分级高度异常" in problem[0]
    assert left == [] and right == []


def test_build_scene_reports_walk_problem(tmp_path) -> None:
    """围护分级高度异常时，断面构建返回提示而不是卡死。"""
    spec = NewProjectSpec(path=tmp_path / "异常分级.stn2", unit_names=["雨水工程"])
    project_io.new_project(spec)
    from app.core.models import base as orm
    from app.core.models.models import PcpEnclosure
    from app.views.panels.section_view import _build_scene
    from app.viewmodels import unit_vm

    session = orm.session()
    pe = PcpEnclosure(name="零级高原则", order_no=90)
    session.add(pe)
    session.flush()
    project_io.new_enclosure_work(
        session, pe, project_io.component_library(), order_no=0, level_name="钢板桩"
    )
    project_io.commit()
    # 把唯一一级的固定级高改成 0：递推无法从槽底前进
    pe.works_sorted()[0].levels[0].h = 0.0
    project_io.commit()

    unit_id = project_io.units(project_io.segments()[0].id)[0].id
    element = unit_vm.create_element(
        unit_id, category=1, name="异常分级管", depth="3", amount="100", pe_name=pe.name
    )
    unit_vm.create_pipe(element.id, mat="Ⅱ级钢筋混凝土管", dn=1200)
    scene, hint = _build_scene(element.id, 320, 420)
    assert scene is None
    assert "围护分级高度异常" in hint


def test_group_left_slope_platform_opens_outward(tmp_path) -> None:
    """回归：合槽最左侧边坡在切级平台处应向外阔出一个平台后再向上放坡。

    做法取两级均分（每级平台宽 0.5m、上段 1:0.3 / 下段 1:0.5）。左边坡折线
    自地面向下时必须始终向内收（外扩宽单调减小），平台处同样是“向下收进一
    个平台”。旧实现按深度**升序稳定排序**，把切级处同一深度的下段坡顶点
    排在上段坡底点之前，结果平台处反而向外跳、折线呈 Z 形。
    """
    from app.core.models import base as orm
    from app.core.models.models import MULTI_LEVEL_TEXT, PcpEnclosure
    from app.services import principle_edit
    from app.viewmodels import unit_vm
    from app.views.panels.section_view import _build_group_scene

    spec = NewProjectSpec(path=tmp_path / "合槽平台.stn2", unit_names=["雨水工程"])
    project_io.new_project(spec)
    unit_id = project_io.units(project_io.segments()[0].id)[0].id

    # 两级放坡做法（多级围护），均分槽深 + 平台宽 0.5m
    pe = PcpEnclosure(name="两级放坡平台", order_no=90)
    orm.session().add(pe)
    project_io.commit()
    principle_edit.apply_enclosure_works(
        pe.id,
        [
            {
                "min_depth": 0,
                "cpnt_cat": MULTI_LEVEL_TEXT,
                "stop_type": "无",
                "levels": [
                    {"level_type": "放坡", "h": -1, "step_width": 0.5},
                    {"level_type": "放坡", "h": -1, "step_width": 0.5},
                ],
            }
        ],
    )
    # 上段（靠地面）1:0.3、下段 1:0.5，平台跳变处外扩宽差更明显
    for level, slope in zip(
        orm.session().get(PcpEnclosure, pe.id).works_sorted()[0].levels, (0.3, 0.5)
    ):
        for param in level.components[0].params:
            if param.key == "A":
                param.value = f"放坡系数 1:X|{slope}"
    project_io.commit()

    e1 = unit_vm.create_element(
        unit_id, category=1, name="左管", depth="3", amount="100",
        pipes=[("Ⅱ级混凝土管", 600, "1")], pe_name="两级放坡平台",
        seed_atlas_defaults=True,
    )
    e2 = unit_vm.create_element(
        unit_id, category=1, name="右管", depth="3", amount="100",
        pipes=[("Ⅱ级混凝土管", 600, "1")], seed_atlas_defaults=True,
    )
    group, error = unit_vm.create_trench_group([e1.id, e2.id])
    assert group is not None and error is None

    scene, hint = _build_group_scene(group.id, 640, 480)
    assert hint == "" and scene is not None and scene.outline
    outline = scene.outline
    # 左边坡 = 首个到达最深槽底的折点之前的部分（其后为槽底 / 右边坡）
    y_min = min(y for _x, y in outline)
    end = next(index for index, (_x, y) in enumerate(outline) if abs(y - y_min) <= 1e-9)
    left = outline[:end]
    assert len(left) >= 3
    # 确实存在切级平台（同一深度两个点），否则本用例就测不到该回归
    assert any(
        abs(left[i][1] - left[i + 1][1]) <= 1e-9 for i in range(len(left) - 1)
    ), left
    runs = [-x for x, _y in left]
    for previous, current in zip(runs, runs[1:]):
        assert current <= previous + 1e-9, f"左侧边坡在平台处向外跳变（Z 形）：{runs}"


def _group_pair_fixture(tmp_path, name: str, depth2: str = "4", dn2: int = 800):
    """双管合槽（浅 3m dn600 + 深/异径右管），返回 (group, e1, e2)。"""
    from app.viewmodels import unit_vm

    spec = NewProjectSpec(path=tmp_path / f"{name}.stn2", unit_names=["雨水工程"])
    project_io.new_project(spec)
    unit_id = project_io.units(project_io.segments()[0].id)[0].id
    e1 = unit_vm.create_element(
        unit_id, category=1, name="浅管", depth="3", amount="100",
        pipes=[("Ⅱ级混凝土管", 600, "1")], seed_atlas_defaults=True,
    )
    e2 = unit_vm.create_element(
        unit_id, category=1, name="右管", depth=depth2, amount="100",
        pipes=[("Ⅱ级混凝土管", dn2, "1")], seed_atlas_defaults=True,
    )
    group, error = unit_vm.create_trench_group([e1.id, e2.id])
    assert group is not None and error is None, error
    return group, e1, e2


def test_expression_dialog_member_hover_hits_own_span(qapp, tmp_path) -> None:
    """合槽成员单选的表达式窗体：悬停分项行 → 整槽图上高亮该成员的断面范围。

    回归（2026-10-31）：成员单选路径此前给行传 member_id=None，合槽场景下
    按成员定位永远落空，悬停全部无高亮。
    """
    from app.viewmodels.unit_vm import compute_elements
    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog

    group, e1, e2 = _group_pair_fixture(tmp_path, "成员悬停高亮")
    _summary, detail = compute_elements([e1.id])
    dig = detail[0][1].get("开挖|Ⅲ类土|m3")

    dialog = ExpressionDetailDialog(None, dig, ("group", group.id, e1.id))
    dialog.show()
    qapp.processEvents()
    assert dialog._scene is not None and dialog._scene.outline is not None
    dialog._on_term_entered(0, 0)
    highlight = dialog._canvas._highlight
    assert highlight is not None, "成员单选悬停未产生高亮（member_id 未定位到成员）"
    # 高亮的 x 都在本成员中心附近，而不是另一成员一侧
    spans = {span[0]: span for span in dialog._scene.member_spans}
    own_center = spans[e1.id][1]
    other_center = spans[e2.id][1]
    for x, _y in highlight:
        assert abs(x - own_center) < abs(x - other_center)
    dialog.close()


def test_expression_dialog_pipe_chords_horizontal(qapp, project_with_element) -> None:
    """管径 / 壁厚标注：测量切面取管中心标高处的水平切线（向下引出）。

    回归（2026-11-06）：t/iD/oD 此前从管体椭圆取竖向尺寸、往右侧引出标注；
    改为水平切线与内外圆的交点作为引出线起点，与工作面宽度 a 同款画法。
    """
    from app.core.calc.tracer import sorted_items
    from app.viewmodels.unit_vm import compute_elements
    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog

    _summary, detail = compute_elements([project_with_element])
    quantity = sorted_items(detail[0][1])[0]
    dialog = ExpressionDetailDialog(
        None, quantity, ("element", project_with_element, None)
    )
    dialog.show()
    qapp.processEvents()
    scene = dialog._scene
    assert scene is not None and scene.shapes
    ellipses = sorted(
        (shape for shape in scene.shapes if shape.kind == "Ellipse"),
        key=lambda shape: shape.w,
        reverse=True,
    )
    outer, inner = ellipses[0], ellipses[1]
    cy = (outer.y + outer.h / 2.0 + scene.shift) / 1000.0
    cx = (outer.x + outer.w / 2.0) / 1000.0

    d_line = dialog._scene_line_for("iD")
    assert d_line is not None
    (x1, y1), (x2, y2) = d_line
    assert y1 == pytest.approx(cy)
    assert y2 == pytest.approx(cy)  # 水平切线在管中心标高
    assert x2 - x1 == pytest.approx(inner.w / 1000.0)  # 弦长 = 内径
    assert (x1 + x2) / 2.0 == pytest.approx(cx)

    do_line = dialog._scene_line_for("oD")
    assert do_line is not None
    assert do_line[1][0] - do_line[0][0] == pytest.approx(outer.w / 1000.0)

    t_line = dialog._scene_line_for("t")
    assert t_line is not None
    # 管右侧壁厚：内圆交点 → 外圆交点，弦长 = (oD - iD) / 2
    assert t_line[1][0] - t_line[0][0] == pytest.approx(
        (outer.w - inner.w) / 2000.0
    )
    dialog.close()


def test_expression_dialog_group_member_chord_and_placement(qapp, tmp_path) -> None:
    """合槽成员：t/iD/oD 按成员取自己的管体弦线；竖向标注贴成员布置。

    最左构件的竖向标注放到构件左侧（引出线自断面左缘起画，不横穿构件断面），
    中间构件放到就近虚拟分割线外侧，最右构件放到构件右侧（与最左镜像）。
    """
    from app.core.calc.tracer import sorted_items
    from app.viewmodels import unit_vm
    from app.views.dialogs.expression_detail_dialog import (
        _Dimension,
        ExpressionDetailDialog,
    )
    from app.views.panels import section_view

    spec = NewProjectSpec(path=tmp_path / "三管合槽标注.stn2", unit_names=["雨水工程"])
    project_io.new_project(spec)
    unit_id = project_io.units(project_io.segments()[0].id)[0].id
    ids = []
    for name, dn, depth in (
        ("左管", 600, "3"),
        ("中管", 1000, "4"),
        ("右管", 800, "3.5"),
    ):
        element = unit_vm.create_element(
            unit_id, category=1, name=name, depth=depth, amount="100",
            pipes=[("Ⅱ级混凝土管", dn, "1")], seed_atlas_defaults=True,
        )
        ids.append(element.id)
    group, error = unit_vm.create_trench_group(ids)
    assert group is not None and error is None, error

    _summary, detail = unit_vm.compute_elements([ids[0]])
    quantity = sorted_items(detail[0][1])[0]
    dialog = ExpressionDetailDialog(None, quantity, ("group", group.id, ids[0]))
    dialog.show()
    qapp.processEvents()
    canvas = dialog._canvas
    scene = dialog._scene
    assert scene is not None and scene.outline is not None
    spans = {span[0]: span for span in scene.member_spans}
    # 用画布自己的视图变换（场景按画布尺寸适配，端部标注不会被画布边裁掉）
    zoom = scene.zoom
    center_x = canvas.view_origin()[0]

    # 悬停基本参数页的 iD 行：弦心 = 本成员管中心（不再因合槽场景返回 None）
    table = dialog._inter_tables[0]
    row = next(
        index for index in range(table.rowCount()) if table.item(index, 0).text() == "iD"
    )
    dialog._on_inter_entered(table, row, 0)
    dimension = canvas._dimension
    assert dimension is not None and dimension.member_id == ids[0]
    (x1, y1), (x2, y2) = dimension.points
    assert y1 == pytest.approx(y2)
    assert (x1 + x2) / 2.0 == pytest.approx(spans[ids[0]][1])

    # 最左构件的竖向标注 → 构件左侧，引出线起点 = 该标高处断面左缘
    own = spans[ids[0]][1]
    base_y = scene.total_h - spans[ids[0]][2]  # 该成员槽底在整槽图中的高度
    left_dim = _Dimension(
        points=((own, base_y + 0.3), (own, base_y + 0.6)),
        text="H=0.5",
        member_id=ids[0],
    )
    placement = canvas._group_vertical_placement(left_dim, zoom, center_x)
    assert placement is not None
    right, start1, _start2, dim_x = placement
    assert right is False
    span_left = section_view._outline_span(scene.outline, base_y + 0.3)[0]
    assert start1 == pytest.approx(center_x + span_left * 1000.0 * zoom)
    assert dim_x < start1

    # 中间构件：测量线靠右缘 → 右侧分割线外；靠左缘 → 左侧分割线外
    mid = spans[ids[1]][1]
    dividers = sorted(
        x1 for x1, y1, x2, _y2 in scene.dashed_lines if abs(x2 - x1) <= 1e-6
    )
    assert len(dividers) == 2
    for offset_x, divider, expect_right in (
        (0.3, dividers[1], True),
        (-0.3, dividers[0], False),
    ):
        mid_dim = _Dimension(
            points=((mid + offset_x, 1.0), (mid + offset_x, 1.5)),
            text="H=0.5",
            member_id=ids[1],
        )
        placement = canvas._group_vertical_placement(mid_dim, zoom, center_x)
        assert placement is not None
        right, _s1, _s2, dim_x = placement
        assert right is expect_right
        # 尺寸线落在分割线外侧 24px（避让到分割线外侧即可，不必到整槽外缘）
        assert dim_x == pytest.approx(
            center_x + divider * 1000.0 * zoom + (24.0 if expect_right else -24.0)
        )

    # 最右构件 → 构件右侧（与最左构件镜像），引出线起点 = 该标高处断面右缘
    rightmost = spans[ids[2]][1]
    base_right = scene.total_h - spans[ids[2]][2]
    right_dim = _Dimension(
        points=((rightmost, base_right + 0.3), (rightmost, base_right + 0.6)),
        text="H=0.5",
        member_id=ids[2],
    )
    placement = canvas._group_vertical_placement(right_dim, zoom, center_x)
    assert placement is not None
    right, start1, _start2, dim_x = placement
    assert right is True
    span_right = section_view._outline_span(scene.outline, base_right + 0.3)[1]
    assert start1 == pytest.approx(center_x + span_right * 1000.0 * zoom)
    assert dim_x > start1
    dialog.close()


def test_expression_dialog_group_member_basic_geometry(qapp, tmp_path) -> None:
    """合槽成员覆土工程量：a / C1 / C2 / b1 悬停要有断面标注。

    回归（2026-11-06）：合槽成员的挖填算式按左右两侧分别累计宽度，没有
    “槽底宽 B / 基础宽度 b”符号，基本参数页的 a/C1/C2 拿不到断面几何，
    悬停时断面图没有任何标注（现场：覆土工程量的 a、C1、C2 都不显示）。
    """
    from app.viewmodels.unit_vm import compute_elements
    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog

    group, e1, _e2 = _group_pair_fixture(tmp_path, "合槽基本参数标注")
    _summary, detail = compute_elements([e1.id])
    cover = next(
        quantity
        for quantity in detail[0][1].items()
        if any(term.note == "覆土" for term in quantity.terms)
    )
    dialog = ExpressionDetailDialog(None, cover, ("group", group.id, e1.id))
    dialog.show()
    qapp.processEvents()
    assert dialog._scene is not None and dialog._scene.outline is not None
    basic = dialog._inter_tables[0]
    rows = {basic.item(row, 0).text(): row for row in range(basic.rowCount())}
    for symbol in ("a", "C1", "C2", "b1"):
        assert symbol in rows, f"覆土工程量的基本参数页缺少 {symbol}"
        dialog._on_inter_entered(basic, rows[symbol], 0)
        dimension = dialog._canvas._dimension
        assert dimension is not None, f"{symbol} 没有尺寸标注"
        assert dimension.text.startswith(symbol)
        assert dimension.member_id == e1.id
    dialog.close()


def test_expression_dialog_group_layer_height_annotation(qapp, tmp_path) -> None:
    """合槽成员：面积行被浅构件槽底切开时，层高行悬停仍要有断面标注。

    回归（2026-11-17）：浅构件槽底切进深构件垫层后，垫层被拆成两段
    （0~浅槽底、浅槽底~垫层顶），``H1 = C1+C2`` 不再是任何一段的“高”，
    tracer 拿不到面积行边线；合槽场景又没有单构件的分段兜底，悬停 H1 时
    断面图完全没有标注。改为按层号累加分层高定位后，垫层的 H1 与挖方的
    H1/H2/H3/H5（合并分层段同样没有单独边线）都要有标注；父行合并行里
    每个成员按各自槽底定位。
    """
    from app.viewmodels.unit_vm import compute_elements
    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog
    from app.views.panels.unit_panel import UnitPanel

    group, e1, e2 = _group_pair_fixture(tmp_path, "层高标注", depth2="3.2")
    _summary, detail = compute_elements([e1.id, e2.id])
    per_member = {row.id: dq for row, dq in detail}
    quantities = {quantity.key: quantity for quantity in per_member[e2.id].items()}

    def hover_rows(quantity, context):
        dialog = ExpressionDetailDialog(None, quantity, context)
        dialog.show()
        qapp.processEvents()
        assert dialog._scene is not None and dialog._scene.outline is not None
        scene = dialog._scene
        spans = {span[0]: span for span in scene.member_spans}
        rows = []
        for table in dialog._inter_tables:
            for row in range(table.rowCount()):
                symbol = table.item(row, 0).text()
                if not (symbol[:1] == "H" and symbol[1:].isdigit()):
                    continue
                dialog._on_inter_entered(table, row, 0)
                dimension = dialog._canvas._dimension
                if dimension is not None:
                    rows.append(
                        (
                            symbol,
                            dimension.member_id,
                            dimension,
                            float(table.item(row, 3).text()),
                        )
                    )
        dialog.close()
        return rows, scene, spans

    def check_vertical(dimension, value_mm):
        """竖向标注：两端同 x，跨距 = 该行计算结果（mm→m）；返回层底标高。"""
        (x1, y1), (x2, y2) = dimension.points
        assert x1 == pytest.approx(x2)
        assert y2 - y1 == pytest.approx(value_mm / 1000.0, abs=1e-6)
        return y1

    cushion = next(
        quantity for key, quantity in quantities.items() if key.startswith("垫层|")
    )
    rows, _scene, spans = hover_rows(cushion, ("group", group.id, e2.id))
    h1 = next((row for row in rows if row[0] == "H1"), None)
    assert h1 is not None, "垫层 H1=C1+C2 悬停没有标注"
    _symbol, member, dimension, value_mm = h1
    assert member == e2.id
    # 深构件槽底在整槽底面：H1 自槽底起，跨满垫层厚（C1+C2）
    assert check_vertical(dimension, value_mm) == pytest.approx(0.0)
    assert dimension.points[0][0] > spans[e2.id][1]  # 尺寸线在构件右侧

    dig = next(
        quantity for key, quantity in quantities.items() if key.startswith("开挖|")
    )
    rows, _scene, _spans = hover_rows(dig, ("group", group.id, e2.id))
    symbols = {row[0] for row in rows}
    for symbol in ("H1", "H2", "H3", "H5"):
        assert symbol in symbols, f"挖方 {symbol} 悬停没有标注"
    for _symbol, _member, dimension, value_mm in rows:
        check_vertical(dimension, value_mm)

    # 父行合并行（多成员堆叠）：每个成员的 H1 按各自槽底定位
    merged = next(
        quantity
        for quantity in UnitPanel._merge_quantities(
            [(member_id, dq) for member_id, dq in per_member.items()]
        )
        if quantity.key.startswith("垫层|")
    )
    rows, scene, spans = hover_rows(merged, ("group", group.id, None))
    h1_members = {row[1] for row in rows if row[0] == "H1"}
    assert h1_members == {e1.id, e2.id}, "合并行两个成员的 H1 都要有标注"
    for _symbol, member, dimension, value_mm in rows:
        bottom = check_vertical(dimension, value_mm)
        assert bottom == pytest.approx(scene.total_h - spans[member][2], abs=1e-6)


def test_expression_dialog_single_annotation_stays_right(qapp, tmp_path) -> None:
    """非合槽构件：竖向标注统一画在断面右侧，宽断面也不翻到左侧。

    回归（2026-11-06）：右侧空间不足时旧实现把尺寸线翻到断面左侧；现在场景
    构建为标注预留右侧空间（``right_reserve``），标注始终在右侧。
    """
    from PySide6.QtGui import QColor

    from app.core.calc.tracer import sorted_items
    from app.core.models.models import CATEGORY_BOX_CULVERT
    from app.viewmodels import unit_vm
    from app.views.dialogs.expression_detail_dialog import ExpressionDetailDialog

    spec = NewProjectSpec(path=tmp_path / "宽断面标注.stn2", unit_names=["雨水工程"])
    project_io.new_project(spec)
    unit_id = project_io.units(project_io.segments()[0].id)[0].id
    element = unit_vm.create_element(
        unit_id, category=CATEGORY_BOX_CULVERT, name="箱涵",
        depth="2.5", amount="100", seed_atlas_defaults=True,
    )
    _summary, detail = unit_vm.compute_elements([element.id])
    quantity = sorted_items(detail[0][1])[0]
    dialog = ExpressionDetailDialog(None, quantity, ("element", element.id, None))
    dialog.setFixedSize(1100, 860)
    dialog.show()
    qapp.processEvents()
    dialog._load_scene()
    qapp.processEvents()
    canvas = dialog._canvas
    scene = dialog._scene
    assert scene is not None and scene.outline is None
    assert scene.right_reserve > 0

    basic = dialog._inter_tables[0]
    row = next(i for i in range(basic.rowCount()) if basic.item(i, 0).text() == "C1")
    dialog._on_inter_entered(basic, row, 0)
    assert canvas._dimension is not None

    image = canvas.grab().toImage()
    center_x, _origin_y = canvas.view_origin()
    half_px = (scene.top_width / 2.0) * 1000.0 * scene.zoom
    left_edge, right_edge = center_x - half_px, center_x + half_px
    green = QColor("#00FF00").rgb()
    left_green = right_green = 0
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixel(x, y) == green:
                if x < left_edge - 2:
                    left_green += 1
                elif x > right_edge + 2:
                    right_green += 1
    assert left_green == 0, "竖向标注画到了断面左侧"
    assert right_green > 0, "竖向标注没有画到断面右侧"
    dialog.close()


def test_group_unified_layer_lines_span_trench(tmp_path) -> None:
    """统一回填标高：每条统筹界面画一条贯通整槽的水平线。

    统筹界面（手算 oracle = 各构件层顶标高逐角色取最浅）与独立口径的
    "构件边界之间" 分层线不同：统一口径下每条线横跨轮廓在该标高的全部宽度。
    """
    from app.core.calc.groove import layer_roles
    from app.core.calc.trench_group import _member_layers, _resolve_member
    from app.viewmodels import unit_vm
    from app.views.panels.section_view import _build_group_scene

    group, _e1, _e2 = _group_pair_fixture(tmp_path, "统一回填断面")
    session = orm.session()

    def scene_of(mode):
        unit_vm.update_group(group.id, backfill_mode=mode)
        scene, hint = _build_group_scene(group.id, 640, 480)
        assert hint == "" and scene is not None and scene.outline
        return scene

    independent = scene_of("独立回填标高")
    unified = scene_of("统一回填标高")

    # 手算统筹界面（地面以下深度，逐角色取最浅）
    best: dict[tuple[str, int], float] = {}
    for element in sorted(group.members, key=lambda item: (item.order_no, item.id)):
        member, _error = _resolve_member(session, element)
        cum = 0.0
        layers = _member_layers(member)
        for (base, occurrence), (_key, layer, _note) in zip(layer_roles(layers), layers):
            cum += layer.v
            if layer.v <= 0:
                continue
            role = (base, occurrence)
            elevation = member.depth.v - cum
            deeper = base == "垫层"  # 垫层顶分割线取最深，其余取最浅
            take = (
                role not in best
                or (deeper and elevation > best[role] + 1e-9)
                or (not deeper and elevation < best[role] - 1e-9)
            )
            if take:
                best[role] = elevation
    h_max = max(member.depth.v for member in (_resolve_member(session, element)[0] for element in group.members))
    # 只画材质分界（垫层顶 / 管顶50cm / 换填）：坞膀下半顶（管中心）与
    # 坞膀上半顶（管顶）是计算分层界面，不画
    expected_ys = sorted(
        round(h_max - value, 9)
        for (base, _occurrence), value in best.items()
        if not base.startswith("坞膀") and 1e-9 < value < h_max - 1e-9
    )
    actual_ys = sorted({round(line[1], 9) for line in unified.layer_lines})
    assert actual_ys == expected_ys
    # 每条线水平，且跨度 >= 独立口径中任意一条线（贯通整槽）
    assert all(abs(line[3] - line[1]) <= 1e-9 for line in unified.layer_lines)
    assert all(abs(line[3] - line[1]) <= 1e-9 for line in independent.layer_lines)
    assert unified.layer_lines
    assert independent.layer_lines
    widest_unified = max(line[2] - line[0] for line in unified.layer_lines)
    widest_independent = max(line[2] - line[0] for line in independent.layer_lines)
    assert widest_unified > widest_independent


def test_group_unified_layer_lines_follow_material_changes(tmp_path) -> None:
    """统一回填标高下，材质不同的回填界面（管顶 / 管中心）也要画分界线。

    下 / 上坞塝 / 管顶回填的材质各自独立后，管顶或管中心也可能是材质分界；
    同材质时仍不画中间那条计算分层线。
    """
    from app.core.models import base as orm
    from app.services import project_io
    from app.viewmodels import unit_vm
    from app.views.panels.section_view import _build_group_scene

    group, _e1, _e2 = _group_pair_fixture(tmp_path, "统一回填材质分界")
    unit_vm.update_group(group.id, backfill_mode="统一回填标高")
    base_scene, hint = _build_group_scene(group.id, 640, 480)
    assert hint == "" and base_scene is not None
    base_ys = sorted({round(line[1], 9) for line in base_scene.layer_lines})

    # 管顶回填换成碎石：管顶标高多一条材质分界线（碎石 / 素土分界仍在）
    pp = project_io.precipitations()[0]
    pp.cover50 = "碎石"
    project_io.commit()
    orm.session().expire_all()
    scene, hint = _build_group_scene(group.id, 640, 480)
    assert hint == "" and scene is not None
    ys = sorted({round(line[1], 9) for line in scene.layer_lines})
    assert len(ys) == len(base_ys) + 1

    # 下坞塝换成砂砾（上坞塝 / 管顶回填仍为中粗砂）：管中心标高多一条分界线
    pp = project_io.precipitations()[0]
    pp.cover50 = "中粗砂"
    pp.dock_l = "砂砾"
    project_io.commit()
    orm.session().expire_all()
    scene, hint = _build_group_scene(group.id, 640, 480)
    assert hint == "" and scene is not None
    ys = sorted({round(line[1], 9) for line in scene.layer_lines})
    assert len(ys) == len(base_ys) + 1


def test_group_center_split_wall_at_center_midpoint(tmp_path) -> None:
    """管中心分隔：虚拟分界墙移到两构件中心连线的中点，并下探到较深槽底。"""
    from app.viewmodels import unit_vm
    from app.views.panels.section_view import _build_group_scene

    group, e1, e2 = _group_pair_fixture(tmp_path, "中心分界断面", depth2="3", dn2=1000)
    # 右管更深（壁厚差）且共享侧内坡 1:0.5，几何完全确定
    slope_pe_name = None
    from app.core.models.models import PcpEnclosure
    from app.services import principle_edit

    pe = PcpEnclosure(name="断面内坡0.5", order_no=95)
    orm.session().add(pe)
    project_io.commit()
    principle_edit.apply_enclosure_works(
        pe.id,
        [
            {
                "min_depth": 0,
                "cpnt_cat": "放坡",
                "stop_type": "无",
                "levels": [{"level_type": "放坡", "h": -1, "step_width": 0.0}],
            }
        ],
    )
    for param in orm.session().get(PcpEnclosure, pe.id).works_sorted()[0].levels[0].components[0].params:
        if param.key == "A":
            param.value = "放坡系数 1:X|0.5"
    project_io.commit()
    slope_pe_name = pe.name
    unit_vm.update_element(e2.id, pe_left_name=slope_pe_name)

    def scene_of(split_mode):
        unit_vm.update_group(group.id, split_mode=split_mode)
        scene, hint = _build_group_scene(group.id, 640, 480)
        assert hint == "" and scene is not None
        return scene

    scene_slope = scene_of("起坡点分隔")
    scene_center = scene_of("管中心分隔")
    assert len(scene_slope.dashed_lines) == 1
    assert len(scene_center.dashed_lines) == 1
    # 成员区间：表达式详情弹窗按 element_id 把分项几何定位到整槽图上
    assert [span[0] for span in scene_slope.member_spans] == [e1.id, e2.id]
    centers = [span[1] for span in scene_slope.member_spans]
    assert centers[0] < centers[1]  # 自左向右
    assert scene_slope.member_spans[1][2] > scene_slope.member_spans[0][2]  # 右管更深
    wall_slope = scene_slope.dashed_lines[0]
    wall_center = scene_center.dashed_lines[0]

    # 手算平面几何（自槽左缘起算）：起坡点分界 = 浅管工作面外缘；中点分界 = 两中心中点
    from sqlalchemy import select

    from app.core.calc.engine import (
        atlas_dims,
        build_atlas_query,
        build_element_input,
        workwidth_of,
    )
    from app.core.calc.measures import foundation_thickness as fd
    from app.core.models.models import (
        Element,
        PcpFoundation,
        PcpPrecipitation,
        PcpWidth,
    )
    from app.services.atlas import resolve_atlas

    session = orm.session()
    geometry = []
    for element_id in (e1.id, e2.id):
        element = session.get(Element, element_id)
        pw = session.scalars(select(PcpWidth).where(PcpWidth.name == element.pw_name)).first()
        pf = session.scalars(select(PcpFoundation).where(PcpFoundation.name == element.pf_name)).first()
        pp = session.scalars(select(PcpPrecipitation).where(PcpPrecipitation.name == element.pp_name)).first()
        info = build_element_input(element, None, pf, pp=pp, pw=pw)
        at = resolve_atlas(build_atlas_query(info, pf, pw))
        ad = atlas_dims(info, at)
        geometry.append(
            {
                "b": info.size_b + ad.t.v * 2 + ad.a.v * 2,
                "h": info.depth + fd(pf).v / 1000 + ad.t.v + ad.c1.v,
                "ww": workwidth_of(pw, info) / 1000,
            }
        )
    g1, g2 = geometry
    assert g2["h"] > g1["h"] + 1e-9  # dn1000 壁厚更大 → 右管更深
    run = (g2["h"] - g1["h"]) * 0.5
    wall_x = g1["ww"] + g1["b"] + g1["ww"]  # 起坡点分界（坡顶）
    base_left_2 = wall_x + run + g2["ww"]
    c1 = g1["ww"] + g1["b"] / 2
    c2 = base_left_2 + g2["b"] / 2
    half = (wall_x + run + g2["ww"] + g2["b"] + g2["ww"]) / 2.0

    assert wall_slope[0] == pytest.approx(wall_x - half, rel=1e-9)
    assert wall_center[0] == pytest.approx((c1 + c2) / 2 - half, rel=1e-9)
    assert wall_center[0] != pytest.approx(wall_slope[0])
    # 管中心分隔的分界墙下探到较深槽底；起坡点分界止于浅槽底
    assert wall_slope[1] == pytest.approx(max(scene_slope.total_h - g1["h"], 0.0), abs=1e-9)
    assert wall_center[1] == pytest.approx(max(scene_center.total_h - g2["h"], 0.0), abs=1e-9)
    assert wall_center[3] == pytest.approx(scene_center.total_h, abs=1e-9)


def _center_pair_with_slope(tmp_path, name: str):
    """浅左 dn600@3 + 右 dn1000@3（壁厚差更深）、共享侧内坡 1:0.5 的合槽组。"""
    from app.core.models.models import PcpEnclosure
    from app.services import principle_edit
    from app.viewmodels import unit_vm

    group, e1, e2 = _group_pair_fixture(tmp_path, name, depth2="3", dn2=1000)
    pe = PcpEnclosure(name=f"{name}内坡0.5", order_no=96)
    orm.session().add(pe)
    project_io.commit()
    principle_edit.apply_enclosure_works(
        pe.id,
        [
            {
                "min_depth": 0,
                "cpnt_cat": "放坡",
                "stop_type": "无",
                "levels": [{"level_type": "放坡", "h": -1, "step_width": 0.0}],
            }
        ],
    )
    for param in orm.session().get(PcpEnclosure, pe.id).works_sorted()[0].levels[0].components[0].params:
        if param.key == "A":
            param.value = "放坡系数 1:X|0.5"
    project_io.commit()
    unit_vm.update_element(e2.id, pe_left_name=pe.name)
    return group, e1, e2, pe.name


def _pair_division_geometry(e1, e2, mode: str):
    """手算分界竖线与半宽（自槽左缘起算的平面几何），返回 (div_x, half, wall_x)。"""
    from sqlalchemy import select

    from app.core.calc.engine import (
        atlas_dims,
        build_atlas_query,
        build_element_input,
        workwidth_of,
    )
    from app.core.calc.measures import foundation_thickness as fd
    from app.core.models.models import (
        Element,
        PcpFoundation,
        PcpPrecipitation,
        PcpWidth,
    )
    from app.services.atlas import resolve_atlas

    session = orm.session()
    geometry = []
    for element_id in (e1.id, e2.id):
        element = session.get(Element, element_id)
        pw = session.scalars(select(PcpWidth).where(PcpWidth.name == element.pw_name)).first()
        pf = session.scalars(select(PcpFoundation).where(PcpFoundation.name == element.pf_name)).first()
        pp = session.scalars(select(PcpPrecipitation).where(PcpPrecipitation.name == element.pp_name)).first()
        info = build_element_input(element, None, pf, pp=pp, pw=pw)
        at = resolve_atlas(build_atlas_query(info, pf, pw))
        ad = atlas_dims(info, at)
        geometry.append(
            {
                "b": info.size_b + ad.t.v * 2 + ad.a.v * 2,
                "h": info.depth + fd(pf).v / 1000 + ad.t.v + ad.c1.v,
                "ww": workwidth_of(pw, info) / 1000,
            }
        )
    g1, g2 = geometry
    assert g2["h"] > g1["h"] + 1e-9
    run = (g2["h"] - g1["h"]) * 0.5
    wall_x = g1["ww"] + g1["b"] + g1["ww"]  # 起坡点分界（坡顶）
    base_left_2 = wall_x + run + g2["ww"]
    c1 = g1["ww"] + g1["b"] / 2
    c2 = base_left_2 + g2["b"] / 2
    half = (wall_x + run + g2["ww"] + g2["b"] + g2["ww"]) / 2.0
    if mode == "管中心分隔":
        div_x = (c1 + c2) / 2
    else:  # 间距平分分隔：锚点 = 两管混凝土基础的共享侧边线
        anchor_left = g1["ww"] + g1["b"]
        anchor_right = base_left_2
        div_x = (anchor_left + anchor_right) / 2
    return div_x, half, wall_x, g1, g2


def test_group_center_split_layer_lines_clip_at_division(tmp_path) -> None:
    """独立回填标高 + 管中心分隔：分层线在分界竖线处截断（不再按起坡点截断）。

    起坡点分隔下深管分层线自坡顶向右延伸、会跨越管中心分界竖线；切换为
    管中心分隔后，任何分层线都不得跨越分界竖线，且应有线止于 / 起于该竖线
    ——即分层线的构件切换位置随分隔竖线调整。
    """
    from app.viewmodels import unit_vm
    from app.views.panels.section_view import _build_group_scene

    group, e1, e2, _pe_name = _center_pair_with_slope(tmp_path, "中心分层线")

    def scene_of(split_mode):
        unit_vm.update_group(group.id, split_mode=split_mode)
        scene, hint = _build_group_scene(group.id, 640, 480)
        assert hint == "" and scene is not None
        return scene

    scene_slope = scene_of("起坡点分隔")
    scene_center = scene_of("管中心分隔")
    div_x, half, _wall_x, _g1, _g2 = _pair_division_geometry(e1, e2, "管中心分隔")
    div_rel = div_x - half

    def crosses(lines):
        return any(
            x1 < div_rel - 1e-9 and x2 > div_rel + 1e-9
            for x1, _y1, x2, _y2 in lines
        )

    assert scene_slope.layer_lines and scene_center.layer_lines
    # 起坡点口径：分层线按起坡点截断，会跨越管中心分界竖线
    assert crosses(scene_slope.layer_lines)
    # 管中心分隔：分层线全部在分界竖线处切换
    assert not crosses(scene_center.layer_lines)
    assert any(abs(x2 - div_rel) <= 1e-9 for x1, _y1, x2, _y2 in scene_center.layer_lines)
    assert any(abs(x1 - div_rel) <= 1e-9 for x1, _y1, _x2, _y2 in scene_center.layer_lines)


def test_group_spacing_mid_wall_at_anchor_midpoint(tmp_path) -> None:
    """间距平分分隔：虚拟分界墙移到两构件间距计算起始点（砼基础边线）的中点。"""
    from app.viewmodels import unit_vm
    from app.views.panels.section_view import _build_group_scene

    group, e1, e2, _pe_name = _center_pair_with_slope(tmp_path, "间距分界断面")
    unit_vm.update_group(group.id, split_mode="间距平分分隔")
    scene, hint = _build_group_scene(group.id, 640, 480)
    assert hint == "" and scene is not None
    assert len(scene.dashed_lines) == 1
    div_x, half, wall_x, g1, g2 = _pair_division_geometry(e1, e2, "间距平分分隔")
    assert scene.dashed_lines[0][0] == pytest.approx(div_x - half, rel=1e-9)
    # 与起坡点分界不重合（间距锚点中点在坡顶右侧）
    assert scene.dashed_lines[0][0] != pytest.approx(wall_x - half)
    # 分界墙同样下探到较深槽底
    deeper = max(g1["h"], g2["h"])
    assert scene.dashed_lines[0][1] == pytest.approx(max(scene.total_h - deeper, 0.0), abs=1e-6)
