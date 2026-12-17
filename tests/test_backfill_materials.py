"""回填材质独立填写 + 相邻同材质回填层合并计算。

需求：下坞塝（垫层顶→管中心）、上坞塝（管中心→管顶）、管顶回填（管顶
以上 cover_h cm）、回填土（再往上）四层材质各自独立；相邻回填层材质相同
时合并成一条大梯形（并只留一条管位扣减），材质不同则分开计算。
"""

import pytest

from app.core.evaluator import evaluate
from conftest import make_element


def _compute(element_id: int):
    from app.viewmodels import unit_vm

    _summary, detail = unit_vm.compute_elements([element_id])
    return detail[0][1]


def _pp():
    from app.services import project_io

    return project_io.precipitations()[0]


def _expire():
    from app.core.models import base as orm

    orm.session().expire_all()


def _positive(quantity):
    return [term for term in quantity.terms if term.value > 0]


def _sand_and_cover(element_id: int):
    dq = _compute(element_id)
    return dq.get("回填|中粗砂|m3"), dq.get("回填|素土|m3")


def test_same_material_backfill_merges_into_one_trapezoid(project) -> None:
    """下 / 上坞塝与管顶回填都是中粗砂：一条大梯形 − 一条管位扣减。"""
    element_id = make_element("合并砂回填", depth="2.5+0.3", amount="100")
    dq = _compute(element_id)
    sand = dq.get("回填|中粗砂|m3")
    assert sand is not None

    positive = _positive(sand)
    assert len(positive) == 1, [term.note for term in positive]
    term = positive[0]
    assert "坞膀下半" in term.note and "管顶以上" in term.note
    # 大梯形自垫层顶（C1+C2 = 312mm）到管顶以上 50cm（860+500mm）
    assert term.geometry[0] == pytest.approx((130 + 182) / 1000.0)
    assert term.geometry[1] == pytest.approx((130 + 730) / 1000.0 + 0.5)

    deductions = [item for item in sand.terms if item.value < 0]
    assert [item.note for item in deductions] == ["扣管位·弓形"]
    assert evaluate(sand.expression) == pytest.approx(sand.value, rel=1e-9)


def test_different_cover50_splits_trapezoid_at_pipe_top(project) -> None:
    """上、下坞塝同为中粗砂、管顶回填不同：梯形只算到管顶标高。"""
    element_id = make_element("管顶碎石", depth="2.5+0.3", amount="100")
    default_sand = _compute(element_id).get("回填|中粗砂|m3").value

    pp = _pp()
    pp.cover50 = "碎石"
    from app.services import project_io

    project_io.commit()
    _expire()

    dq = _compute(element_id)
    sand = dq.get("回填|中粗砂|m3")
    gravel = dq.get("回填|碎石|m3")
    assert sand is not None and gravel is not None

    sand_positive = _positive(sand)
    assert len(sand_positive) == 1
    assert sand_positive[0].note == "坞膀下半~坞膀上半"
    assert sand_positive[0].geometry[0] == pytest.approx((130 + 182) / 1000.0)
    assert sand_positive[0].geometry[1] == pytest.approx((130 + 730) / 1000.0)

    gravel_positive = _positive(gravel)
    assert len(gravel_positive) == 1
    assert gravel_positive[0].note == "管顶以上"
    assert gravel_positive[0].geometry[0] == pytest.approx((130 + 730) / 1000.0)
    assert gravel_positive[0].geometry[1] == pytest.approx(
        (130 + 730) / 1000.0 + 0.5
    )

    # 材质拆分只改变列式方式：两段之和 = 合并时的中粗砂回填量
    assert sand.value + gravel.value == pytest.approx(default_sand, rel=1e-9)
    # 管位扣减跟着中粗砂段走，碎石段没有管道占位
    assert [item.note for item in sand.terms if item.value < 0] == ["扣管位·弓形"]
    assert all(item.value > 0 for item in gravel.terms)


def test_different_dock_l_splits_trapezoid_at_pipe_center(project) -> None:
    """下坞塝与上坞塝材质不同：在管中心标高分开计算。"""
    element_id = make_element("下坞塝不同", depth="2.5+0.3", amount="100")
    default_sand = _compute(element_id).get("回填|中粗砂|m3").value

    pp = _pp()
    pp.dock_l = "砂砾"
    from app.services import project_io

    project_io.commit()
    _expire()

    dq = _compute(element_id)
    lower = dq.get("回填|砂砾|m3")
    upper = dq.get("回填|中粗砂|m3")
    assert lower is not None and upper is not None

    lower_positive = _positive(lower)
    assert len(lower_positive) == 1
    assert lower_positive[0].note == "坞膀下半"
    assert lower_positive[0].geometry[0] == pytest.approx((130 + 182) / 1000.0)
    assert lower_positive[0].geometry[1] == pytest.approx((130 + 365) / 1000.0)
    assert [item.note for item in lower.terms if item.value < 0] == ["坞膀扣弓形"]

    upper_positive = _positive(upper)
    assert len(upper_positive) == 1
    assert upper_positive[0].note == "坞膀上半~管顶以上"
    assert upper_positive[0].geometry[0] == pytest.approx((130 + 365) / 1000.0)
    assert upper_positive[0].geometry[1] == pytest.approx(
        (130 + 730) / 1000.0 + 0.5
    )
    assert [item.note for item in upper.terms if item.value < 0] == [
        "上半回填扣半圆"
    ]

    assert lower.value + upper.value == pytest.approx(default_sand, rel=1e-9)


def test_cover50_same_as_cover_merges_upward(project) -> None:
    """管顶回填与回填土同为素土：合并到地面；坞塝段仍单独一条梯形。"""
    element_id = make_element("管顶随覆土", depth="2.5+0.3", amount="100")
    default_total = sum(
        quantity.value
        for quantity in (
            _compute(element_id).get("回填|中粗砂|m3"),
            _compute(element_id).get("回填|素土|m3"),
        )
        if quantity is not None
    )

    pp = _pp()
    pp.cover50 = "素土"
    from app.services import project_io

    project_io.commit()
    _expire()

    dq = _compute(element_id)
    sand = dq.get("回填|中粗砂|m3")
    soil = dq.get("回填|素土|m3")
    assert sand is not None and soil is not None

    sand_positive = _positive(sand)
    assert len(sand_positive) == 1
    assert sand_positive[0].note == "坞膀下半~坞膀上半"
    assert sand_positive[0].geometry[1] == pytest.approx((130 + 730) / 1000.0)

    soil_positive = _positive(soil)
    assert len(soil_positive) == 1
    assert soil_positive[0].note == "管顶以上~覆土"
    assert soil_positive[0].geometry[0] == pytest.approx((130 + 730) / 1000.0)
    assert soil_positive[0].geometry[1] > 2.9

    assert sand.value + soil.value == pytest.approx(default_total, rel=1e-9)


def test_zero_cover_height_removes_pipe_top_layer(project) -> None:
    """管顶回填高度 0：没有管顶回填层，回填土直接从管顶起算。"""
    element_id = make_element("零管顶回填", depth="2.5+0.3", amount="100")
    default_total = sum(
        quantity.value
        for quantity in (
            _compute(element_id).get("回填|中粗砂|m3"),
            _compute(element_id).get("回填|素土|m3"),
        )
        if quantity is not None
    )

    pp = _pp()
    pp.cover_h = 0.0
    pp.cover50 = "碎石"
    from app.services import project_io

    project_io.commit()
    _expire()

    dq = _compute(element_id)
    assert dq.get("回填|碎石|m3") is None  # 零厚度层不生成工程量行
    sand = dq.get("回填|中粗砂|m3")
    soil = dq.get("回填|素土|m3")
    assert sand is not None and soil is not None
    assert _positive(sand)[0].geometry[1] == pytest.approx((130 + 730) / 1000.0)
    assert _positive(soil)[0].geometry[0] == pytest.approx((130 + 730) / 1000.0)
    assert sand.value + soil.value == pytest.approx(default_total, rel=1e-9)


def test_all_same_material_merges_to_surface(project) -> None:
    """四层全部同材质：从垫层顶到地面的一个大梯形，只扣管位。"""
    element_id = make_element("全部中粗砂", depth="2.5+0.3", amount="100")
    pp = _pp()
    pp.cover = "中粗砂"
    from app.services import project_io

    project_io.commit()
    _expire()

    dq = _compute(element_id)
    assert dq.get("回填|素土|m3") is None
    sand = dq.get("回填|中粗砂|m3")
    assert sand is not None
    positive = _positive(sand)
    assert len(positive) == 1
    assert positive[0].note == "坞膀下半~覆土"
    assert positive[0].geometry[0] == pytest.approx((130 + 182) / 1000.0)
    assert positive[0].geometry[1] == pytest.approx(2.995)
    assert [item.note for item in sand.terms if item.value < 0] == ["扣管位·弓形"]


def test_cover_h_validation_rejects_negative(project) -> None:
    """管顶回填高度可写 0，负数与非数字被服务层拒绝。"""
    from app.services.principle_edit import (
        PrincipleEditError,
        apply_precipitation_excavation,
    )

    pp = _pp()
    assert pp.cover_h == 50.0
    apply_precipitation_excavation(pp.id, {"cover_h": 0})
    assert _pp().cover_h == 0.0
    with pytest.raises(PrincipleEditError):
        apply_precipitation_excavation(pp.id, {"cover_h": -0.1})
    with pytest.raises(PrincipleEditError):
        apply_precipitation_excavation(pp.id, {"cover_h": "abc"})
    assert _pp().cover_h == 0.0
