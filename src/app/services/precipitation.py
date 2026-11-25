"""降水措施的默认构件与默认公式（v13：措施 = 埋深阈值 + 公式构件）。

旧版五种井型的参数是围护原则下的五个固定列（``"elevation|gap|sides"``），座数
由引擎写死：``⌈长度/井距⌉ × 侧数``。v13 起措施表与围护做法表同构——每行一个
措施类型 + 埋深阈值 + 一个公式构件，行可自由增删；默认内容即把这条写死的算法
表达出来：

* 参数表：``A`` = 间隔 m、``B`` = 侧数；
* 公式表：``FA`` = ``降水|{名称}|{单位}`` = ``CEILING(count/A,1)*B/count``
  （**每延米**座数；引擎算完再按构件数量还原成总座数，与旧版算式逐字节一致）；
* 描述公式（构件的 formula 字段）：「井距 A m × B 侧」，界面「公式描述」列
  直接显示代入参数后的文字。

湿土排水的量是「沟槽深度−1m 断面的挖方」（完整断面算式，含放坡与分层），没法
用一条简单公式等价表达：引擎把这段挖方作为变量 :data:`WET_DIG_VAR` 提供给公式，
默认公式就是该变量本身（结果与旧版逐字节一致），用户可以在它外面再改公式
（如 ``wet*1.1``）。
"""

from __future__ import annotations

from app.core.models.models import (
    PRECIPITATION_COLUMNS,
    PRECIPITATION_LABELS,
    Component,
    ComponentParam,
    PrecipitationMeasure,
)

#: 井型键 → 计量单位（与输出键 ``降水|名称|单位`` 一致）
WELL_UNITS: dict[str, str] = {
    "wet_soil": "m3",
    "light_well": "根",
    "jet_well": "根",
    "big_well": "座",
    "deep_well": "座",
}

#: 湿土排水公式里的变量名：引擎把「深度−1m 断面挖方」按它代入（每延米）
WET_DIG_VAR = "wet"

#: 默认间隔 m（旧版 mcPcpEnclosure 构造值）
DEFAULT_GAP: dict[str, float] = {
    "light_well": 1.2,
    "jet_well": 2.5,
    "big_well": 10.0,
    "deep_well": 20.0,
}

#: 默认侧数（旧版构造值）
DEFAULT_SIDES: dict[str, float] = {
    "light_well": 2.0,
    "jet_well": 2.0,
    "big_well": 2.0,
    "deep_well": 1.0,
}

#: 默认适用埋深 m（旧版五个固定列的深度阈值）
DEFAULT_MIN_DEPTH: dict[str, float] = {
    "wet_soil": 0.0,
    "light_well": 3.5,
    "jet_well": 6.0,
    "big_well": 10.0,
    "deep_well": 15.0,
}


def measure_label(key: str) -> str:
    """措施类型的界面名称（下拉框 / 表格列）。"""
    return PRECIPITATION_LABELS.get(key, key)


def well_formula(key: str) -> str:
    """井点座数默认公式（每延米）：``CEILING(count/间隔,1)*侧数/count``。"""
    return "CEILING(count/A,1)*B/count"


def wet_soil_formula() -> str:
    """湿土排水默认公式：引擎提供的「湿土挖方」变量本身。"""
    return WET_DIG_VAR


def measure_description(key: str) -> str:
    """措施的描述公式（界面「公式描述」列）：井距 A m × B 侧 / 湿土排水说明。"""
    if key == "wet_soil":
        return "沟槽深度−1m 断面挖方"
    return "井距 A m × B 侧"


def build_component(key: str, *, gap: float | None = None, sides: float | None = None) -> Component:
    """该措施类型的默认公式构件（参数 + 公式）。"""
    label = measure_label(key)
    component = Component(name=label, formula=measure_description(key))
    unit = WELL_UNITS.get(key, "")
    if key == "wet_soil":
        component.params.append(
            ComponentParam(key="FA", value=f"降水|{label}|{unit}|{wet_soil_formula()}")
        )
        return component
    component.params.append(
        ComponentParam(
            key="A",
            value=f"间隔 m|{float(DEFAULT_GAP.get(key, 0.0) if gap is None else gap):g}",
        )
    )
    component.params.append(
        ComponentParam(
            key="B",
            value=f"侧数|{float(DEFAULT_SIDES.get(key, 1.0) if sides is None else sides):g}",
        )
    )
    component.params.append(
        ComponentParam(key="FA", value=f"降水|{label}|{unit}|{well_formula(key)}")
    )
    return component


def build_measure(
    key: str,
    *,
    min_depth: float | None = None,
    gap: float | None = None,
    sides: float | None = None,
    order_no: int = 0,
    with_component: bool = True,
) -> PrecipitationMeasure:
    """新建一条措施（默认带公式构件；``with_component=False`` 只建行）。

    默认措施表只建行、不落构件：没编辑过的措施由 :func:`measure_component`
    即时给出默认构件（临时对象，不写库），用户第一次编辑时才
    :func:`materialize_component` 落库——省掉每个工程预先写 5 套构件 / 参数行。
    """
    measure = PrecipitationMeasure(
        key=key,
        min_depth=float(
            DEFAULT_MIN_DEPTH.get(key, 0.0) if min_depth is None else min_depth
        ),
        order_no=order_no,
    )
    if with_component:
        measure.components.append(build_component(key, gap=gap, sides=sides))
    return measure


def measure_component(measure: PrecipitationMeasure) -> Component:
    """措施的公式构件：没落库时返回该类型的默认构件（临时对象，不写库）。

    计算与界面展示都走这里，所以默认公式不必预先写进库；用户编辑过（或新建
    行时）就有真实的构件行。
    """
    component = measure.component
    if component is not None:
        return component
    return build_component(measure.key)


def materialize_component(measure: PrecipitationMeasure) -> Component:
    """确保措施有落库的公式构件（第一次编辑参数 / 公式时调）。"""
    component = measure.component
    if component is not None:
        return component
    component = build_component(measure.key)
    measure.components.append(component)
    return component


def set_measure_type(measure: PrecipitationMeasure, key: str) -> None:
    """换措施类型：清掉旧构件，回到新类型的默认公式（同围护做法换构件库条目）。

    埋深与行序不动；默认构件由 :func:`measure_component` 按新类型即时给出，
    用户之前的自定义参数 / 公式随旧构件一起丢弃。
    """
    measure.key = key
    measure.components.clear()


def apply_default_measures(precipitation) -> None:
    """新建原则时的默认措施表：五种措施各一行（旧版构造函数默认值）。

    只建行不建构件：默认公式由 :func:`measure_component` 即时提供。
    """
    for order_no, key in enumerate(PRECIPITATION_COLUMNS):
        precipitation.measures.append(
            build_measure(key, order_no=order_no, with_component=False)
        )


def measures_from_well_strings(precipitation, values: dict[str, str]) -> None:
    """旧版五个固定列（``"elevation|gap|sides"``）→ 措施行（含默认公式）。

    只给**勾选的**井型建行（``elevation < 0`` = 旧版未选用 → 不建行，与“行即
    选用”的新语义一致）；行序按深度阈值升序。
    """
    from app.core.models.models import parse_precipitation

    rows: list[tuple[float, str, float, float]] = []
    for key in PRECIPITATION_COLUMNS:
        elevation, gap, sides = parse_precipitation(values.get(key), key)
        if elevation < 0:
            continue
        rows.append((elevation, key, gap, sides))
    for order_no, (elevation, key, gap, sides) in enumerate(
        sorted(rows, key=lambda row: row[0])
    ):
        precipitation.measures.append(
            build_measure(key, min_depth=elevation, gap=gap, sides=sides, order_no=order_no)
        )


def well_strings(precipitation) -> dict[str, str]:
    """措施行 → 旧版五个固定列（spcp 导出 / 兼容读用）。

    同一井型有多行时取最浅的一行（旧格式只有五个固定槽位）；没有该井型的行
    写成 ``-1|间隔|侧数``（旧版“未选用”约定）。湿土排水没有间隔 / 侧数，恒写
    ``0|0``。
    """
    from app.core.models.models import format_precipitation

    out: dict[str, str] = {}
    rows = precipitation.measures_sorted()
    for key in PRECIPITATION_COLUMNS:
        candidates = [measure for measure in rows if measure.key == key]
        if not candidates:
            gap = 0.0 if key == "wet_soil" else DEFAULT_GAP.get(key, 0.0)
            sides = 0.0 if key == "wet_soil" else DEFAULT_SIDES.get(key, 1.0)
            out[key] = format_precipitation(-1.0, gap, sides)
            continue
        measure = candidates[0]
        elevation = float(measure.min_depth or 0.0)
        if key == "wet_soil":
            gap = sides = 0.0
        else:
            gap, sides = measure_params(measure)
        out[key] = format_precipitation(elevation, gap, sides)
    return out


def measure_params(measure: PrecipitationMeasure) -> tuple[float, float]:
    """措施的（间隔 m, 侧数）：取参数 A / B 的数值表达式，缺省回落到旧版默认。"""
    from app.core.calc.engine import load_params

    params = load_params(measure_component(measure))
    values: list[float] = []
    for key, fallback in (
        ("A", DEFAULT_GAP.get(measure.key, 0.0)),
        ("B", DEFAULT_SIDES.get(measure.key, 1.0)),
    ):
        text = params.get(key, ("", ""))[1].strip()
        try:
            values.append(float(text))
        except ValueError:
            values.append(float(fallback))
    return values[0], values[1]
