"""降水计算（v13 起由措施构件驱动；旧版是 mscGroove.cal_precipitation 的写死算法）。

旧版按沟槽深度阈值从深井到轻型井点依次判定井型，座数 = ⌈长度/井距⌉×侧数。
v13 起措施表与围护做法表同构：每行一个措施类型 + 埋深阈值 + 公式构件（默认内容
见 :mod:`app.services.precipitation`）：

* **井点**（轻型 / 喷射 / 大口径 / 深井）：默认公式
  ``CEILING(count/A,1)*B/count``——每延米座数（A = 间隔、B = 侧数），引擎最后
  统一 ×数量还原成总座数，输出算式与旧版逐字节一致；参数 / 公式都能改。
* **湿土排水**：量是「沟槽深度−1m 断面的挖方」（完整断面算式，含放坡分层），
  没法用一条简单公式等价表达，所以引擎把这段挖方作为变量 ``wet`` 交给公式。
  默认公式就是 ``wet`` 本身（直接复用挖方算式与符号标记，结果与旧版一致）；
  用户把公式改成 ``wet*1.1`` 之类时按普通公式求值。

命中顺序按埋深阈值由深到浅；某条措施的公式求不出量（如间隔填 0 导致除零）时
继续往浅里找，与旧版 ``gap > 0`` 的跳过语义一致。湿土排水另按旧版口径要求
计算深度 > 1m（那 1m 是湿土层的固定厚度），因此它的适用深度取
``max(埋深阈值, 1)``。
"""

from __future__ import annotations

from app.core.models.models import PRECIPITATION_LABELS
from app.core.calc import groove
from app.core.calc.measures import AtlasDims
from app.core.calc.tracer import Dim, QDict, fmt, mm, raw_dim
from app.services.precipitation import WET_DIG_VAR, measure_component

#: 湿土排水的固定厚度 m：旧版只看「计算深度 > 1m」（湿土层厚度）
_WET_SOIL_LAYER = 1.0


def _measures_by_depth(pp) -> list:
    """措施按埋深阈值由深到浅（深井 → 湿土排水），与旧版判定顺序一致。"""
    return sorted(pp.measures_sorted(), key=lambda measure: measure.min_depth, reverse=True)


def cal_precipitation(
    pp,
    work,
    pf,
    ad: AtlasDims,
    info,
    groove_depth: Dim,
    out: QDict,
    work_r=None,
    cushion_name: str | None = None,
    wet_dig=None,
) -> None:
    """降水工程量（每延米），结果写入 ``out``；措施与挖填类型都取挖填降水原则 ``pp``。

    湿土排水的沟槽断面（深度−1m）按 ``pp`` 的开挖/回填结构算（挖填类型 v10
    起属 ``pp``）；左右分设模式传 ``work_r``（右做法）时走双侧几何，垫层材质
    由 ``cushion_name`` 显式传入（地基原则）。

    ``wet_dig``（合槽用）：预计算的湿土排水量（Dim，按归属带宽的简化断面），
    传入时跳过单管断面副调用直接采用。
    """
    from app.core.calc.engine import component_quantities

    # 公式里的 count 是构件数量（数量为算式时原文进表达式，如 40*2）
    amount_dim = raw_dim(info.amount_text, info.amount or 1.0)
    # 公式里的 width 取槽底宽（与挖方 / 特殊地基同一条 groove_width）
    width = groove.groove_width(ad, info.size_b_dim).to_m()
    for measure in _measures_by_depth(pp):
        if groove_depth.v <= measure.min_depth:
            continue
        if measure.key == "wet_soil":
            if _cal_wet_soil(
                measure, pp, work, pf, ad, info, groove_depth, out,
                work_r, cushion_name, wet_dig,
            ):
                return
            continue  # 湿土排水不够深（<=1m）：继续往浅里找
        label = PRECIPITATION_LABELS.get(measure.key, measure.key)
        sub = QDict()
        component_quantities(
            measure_component(measure),
            groove_depth,
            width,
            amount_dim,
            "F",
            sub,
            f"深度 {fmt(groove_depth.v)}m > {fmt(measure.min_depth)}m，采用{label}",
        )
        if not sub.items():
            continue  # 公式算不出量（如间隔 0 除零）：往浅里找下一种
        out.extend(sub)
        return


def _cal_wet_soil(
    measure, pp, work, pf, ad, info, groove_depth: Dim, out: QDict,
    work_r, cushion_name, wet_dig,
) -> bool:
    """湿土排水：计算深度 > max(埋深阈值, 1m) 时输出「深度−1m 断面挖方」。

    返回是否写入了工程量行（没写入时调用方继续往浅里找）。
    """
    if groove_depth.v <= max(float(measure.min_depth or 0.0), _WET_SOIL_LAYER):
        return False
    from app.core.calc.engine import (
        evaluate_or_default,
        key_exp,
        load_params,
        prettify_formula,
        substitute_variable,
        value_exp,
    )

    component = measure_component(measure)
    params = load_params(component)
    formula = value_exp(params, "FA") if "FA" in params else ""
    # 挖方（每延米）：合槽用预计算的简化断面，单管 / 左右分设走断面副调用
    dig_tags: tuple = ()
    dig_area = None
    if wet_dig is not None:
        if wet_dig.v == 0:
            return False
        dig_value, dig_expr = wet_dig.v, wet_dig.e
    else:
        sub = QDict()
        if work_r is None:
            groove.cal_groove(
                pp, work, pf, ad, info.size_b_dim, info.size_h_dim, groove_depth - mm(1000), sub
            )
        else:
            groove.cal_groove_sided(
                pp, work, work_r, pf, ad, info.size_b_dim, info.size_h_dim,
                groove_depth - mm(1000), sub, cushion_name,
            )
        dig = sub.get(f"开挖|{pp.excvt}|m3")
        if dig is None:
            return False
        dig_value, dig_expr = dig.value, dig.expression
        # 复用挖方算式：各项已带 /10^6 换算尾，按原样（m 记法字符串）并入；
        # 来源标记随算式一起带过来，展示层才能把槽底宽 / 计算深度等提成符号，
        # 并把图集参数（t/a/C1/C2）提到中间符号表。
        dig_tags = tuple(tag for term in dig.terms for tag in term.tags)
        dig_area = dig.terms[0].area if len(dig.terms) == 1 else None
    if not formula.strip() or formula.strip() == WET_DIG_VAR:
        # 默认公式（就是湿土挖方变量本身）：逐字节复用挖方算式
        out.add(
            "降水|湿土排水|m3",
            dig_value,
            dig_expr,
            "湿土排水 = 沟槽深度−1m 断面挖方",
            tags=dig_tags,
            area=dig_area,
        )
        return True
    # 用户改过公式：把湿土挖方作为变量代入求值（每延米，引擎最后统一 ×数量）
    numeric = prettify_formula(substitute_variable(formula, WET_DIG_VAR, dig_expr))
    value = evaluate_or_default(numeric)
    if value == 0:
        return False
    out.add(
        key_exp(params, "FA"),
        value,
        numeric,
        "湿土排水 = 按公式计算（深度−1m 断面挖方为变量）",
        tags=dig_tags,
        area=dig_area,
    )
    return True
