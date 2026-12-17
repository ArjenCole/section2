"""`.stn2` JSON 数据体 ↔ 工程数据库 的编解码。

数据体是**重新规划的层级结构**（工程 → 标段 → 单位工程 → 构件 → 明细，
原则独立成节），不是 SQLite 表结构的逐表镜像：库里为了关系化引入的
``id`` / 外键 / ``order_no`` 都不进文件，顺序由 JSON 数组次序表达，
落库时按数组次序重排 ``order_no``。

形状约定（与 1.0 的 XML 无关，2.0 专有）：

```json
{
  "format": "Section2",
  "file_version": 2,
  "app_version": "2.0.0.0",
  "created_at": "…", "saved_at": "…",
  "basic_info": {"project_name": "…", "project_index": "…", "author": "…", "atlas_name": "…"},
  "principles": {
    "enclosures":    [{"name": "…",
                       "works": [{"min_depth": 0.0, "cpnt_cat": "放坡",
                                  "levels": [{"name": "放坡", "h": -1.0, "step_width": 1.0,
                                              "component": {"name": "…", "formula": "…",
                                                            "params": {"A": "显示名|算式"}}}],
                                  "waterstop": {"name": "…", "formula": "…", "params": {}}}]}],
    "foundations":   [{"name": "…", "con_found": true, "found_angle": 120,
                       "cushions": [{"name": "中粗砂", "h": 200.0}],
                       "replacements": [{"name": "…", "h": 200.0}], "component": {…}}],
    "precipitations": [{"name": "…",
                        "measures": [{"key": "light_well", "enabled": true, "min_depth": 3.5,
                                      "component": {"name": "轻型井点", "formula": "…",
                                                    "params": {"A": "间隔 m|1.2",
                                                               "FA": "降水|轻型井点|根|…"}}}],
                        "excvt": "Ⅲ类土", "dock_l": "…", "dock_h": "…",
                        "cover50": "…", "cover": "…", "cover_h": 50.0}],
    "widths":        [{"name": "…", "groove_width": "WorkWidth",
                       "tables": {"work": {"承插式": {"300": 1.06}}, "groove_b": {…}}}]
  },
  "segments": [{"name": "…", "units": [{"name": "…", "elements": [element…]}]}],
  "prices": [{"key": "…", "value": 100.0}]
}
```

构件（element）字段：``category`` / ``name`` / ``depth`` / ``amount`` /
``pe_name`` / ``pf_name`` / ``pp_name`` / ``pw_name`` / ``source``，
加 ``pipes``（``{"cat","mat","dn","od","id","content","t","direct"}``；旧文件
可缺 ``od``/``id``/``direct``，direct = 图集直取对标记，见 core.models.Pipe）、
``params``（``[{"key","unit","value"}]``）、
``quantities``（``[{"category","item","unit","value"}]``）、
``atlas_candidates``（``[{"con_found","angle","t","a","c1","c2"}]``，值为 null
表示图集该组合无数据）。
v3 起左右分设构件（``pe_name == "左右分设"``）另带 ``pe_left_name`` /
``pe_right_name`` / ``support_left`` / ``support_right``，编组成员另带
``group``（单位工程 ``groups`` 数组的下标）；这些字段全部可缺省，缺省即
普通构件 / 无编组（v2 文件兼容读入）。v10 起挖填类型与管道基础不再随左右
围护不一致而分侧取用，旧文件里的 ``excvt_side`` / ``foundation_side`` 读取
时忽略。

file_version 1 的文件带 ``main_pe_name`` / ``pe_refs`` / ``pf_refs``（多原则
引用，2.0 已取消该功能）：读取时按主原则降级成单引用，见 :func:`_load_element`。

本模块只做忠实的双向转换：值一律存数据库原文（字符串算式、``"显示名|算式"``
等不解不拆），保证 存盘 → 重开 后数据零漂移。
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.version import APP_VERSION, STN_FILE_VERSION
from app.core.models import base as orm
from app.core.models.models import (
    BACKFILL_INDEPENDENT,
    DOCK_COVER_H_DEFAULT,
    LR_PE_TEXT,
    SPLIT_MODE_ALIASES,
    SPLIT_SLOPE_POINT,
    BasicInfo,
    Component,
    ComponentParam,
    Element,
    ElementAtlasCandidate,
    ElementParam,
    ElementQuantity,
    EnclosureLevel,
    EnclosureWork,
    FoundationCushion,
    FoundationReplacement,
    PcpEnclosure,
    PcpFoundation,
    PcpPrecipitation,
    PcpWidth,
    Pipe,
    PrecipitationMeasure,
    Price,
    Segment,
    TrenchGroup,
    Unit,
    WidthItem,
    dock_cover_h_for,
)

#: 挖填类型字段（v10 起并入挖填降水原则）及其缺省值
_EXCAVATION_FIELDS = (
    ("excvt", "Ⅲ类土"),
    ("dock_l", "中粗砂"),
    ("dock_h", "中粗砂"),
    ("cover50", "中粗砂"),
    ("cover", "素土"),
)
#: v10 前挂在围护原则 payload 下、现属挖填降水 / 地基原则的字段（旧文件兜底用）
_LEGACY_PE_KEYS = (
    "con_found",
    "excvt",
    "found_angle",
    "dock_l",
    "dock_h",
    "cover50",
    "cover",
    "cushions",
)


# --------------------------------------------------------------------------- #
# 导出：数据库 → JSON
# --------------------------------------------------------------------------- #
#: 慢路径全量装填后钉住的顶层实体列表（见 dump_database 的快慢双路径）。
#: SQLAlchemy 身份映射对持久对象是**弱引用**：没有任何外部引用的行会被
#: 回收出映射（实测 251 条构件的工程，commit 后映射里只剩被组员关系牵着
#: 的 32 条）——快路径因此不能遍历身份映射，改为遍历这里钉住的会话对象。
#: 钉住整棵树（顶层列表 → 集合 → 子行）还有第二个作用：此后任何查询都
#: 命中身份映射、复用同一批 Python 对象，内存集合与库内实况才可能有
#: "纯属性修改不碰集合"这条不变式。
_keepalive: list = []


def dump_database() -> dict:
    """把当前打开的工程整体导出成 JSON 数据体（调用前先 orm.commit()）。

    快慢双路径（打标见 base.COLLECTION_DIRTY_KEY 的 before_flush）：

    * **慢路径**：本轮 flush 增删过行 / 改过外键（个别写法仍绕开集合直接按
      外键插子行，如 unit_vm.create_pipe / create_param），relationship 集合
      可能与库内实况脱节：expire_all 全部过期 + selectinload 全表重读
      （expire_on_commit=False 下 selectinload 对已加载集合不会重查，必须先
      expire 才能真正刷新）。装填结果钉进 :data:`_keepalive`。
    * **快路径**：本轮 flush 纯属性修改（改埋深 / 名称 / 参数值——绝大多数
      编辑）不碰集合，直接遍历 :data:`_keepalive` 钉住的内存对象导出，**不发
      任何查询**。commit 每次编辑都 dump 一遍，这条路把单次导出从 ~45ms
      压到 ~2ms，是"改一格就整库导出"能成立的关键。

    会话里还有未 flush 的修改时先显式 flush：让 before_flush 先打上标，
    否则快慢路径判断发生在打标之前，可能导出陈旧集合。
    """
    session = orm.session()
    if session.new or session.dirty or session.deleted:
        session.flush()
    if session.info.pop(orm.COLLECTION_DIRTY_KEY, False) or not _keepalive:
        return _dump_slow(session)
    return _dump_keepalive(session)


def _dump_slow(session) -> dict:
    """全量过期重读 + selectinload 装填（打开工程 / 撤销重建 / 增删行后的 dump）。"""
    session.expire_all()
    enclosures = _ordered(
        session,
        PcpEnclosure,
        selectinload(PcpEnclosure.works)
        .selectinload(EnclosureWork.levels)
        .selectinload(EnclosureLevel.components)
        .selectinload(Component.params),
        selectinload(PcpEnclosure.works)
        .selectinload(EnclosureWork.waterstops)
        .selectinload(Component.params),
    )
    foundations = _ordered(
        session,
        PcpFoundation,
        selectinload(PcpFoundation.cushions),
        selectinload(PcpFoundation.replacements),
        selectinload(PcpFoundation.components).selectinload(Component.params),
    )
    precipitations = _ordered(
        session,
        PcpPrecipitation,
        selectinload(PcpPrecipitation.measures)
        .selectinload(PrecipitationMeasure.components)
        .selectinload(Component.params),
    )
    widths = _ordered(session, PcpWidth, selectinload(PcpWidth.items))
    segments = _ordered(
        session,
        Segment,
        selectinload(Segment.units).selectinload(Unit.elements).selectinload(Element.pipes),
        selectinload(Segment.units).selectinload(Unit.elements).selectinload(Element.params),
        selectinload(Segment.units)
        .selectinload(Unit.elements)
        .selectinload(Element.atlas_candidates),
        selectinload(Segment.units)
        .selectinload(Unit.elements)
        .selectinload(Element.quantities),
        selectinload(Segment.units).selectinload(Unit.groups),
    )
    prices = list(session.query(Price).order_by(Price.id))
    # 钉住本次装填的对象树，替换掉上一个会话 / 上一轮的引用
    _keepalive.clear()
    _keepalive.extend((enclosures, foundations, precipitations, widths, segments, prices))
    return _dump_document(
        session,
        enclosures=enclosures,
        foundations=foundations,
        precipitations=precipitations,
        widths=widths,
        segments=segments,
        prices=prices,
    )


def _dump_keepalive(session) -> dict:
    """快路径导出：遍历钉住的内存对象，不发查询。

    前提见 dump_database：最近一次慢路径 dump 已把全部业务行连同集合装进
    会话并钉住，此后没有增删行 / 外键变更——内存集合即库内实况，属性修改
    直接反映在这些对象上。顶层列表（原则 / 标段 / 单价）按 (order_no, id)
    排序与慢路径同口径；下级（单位工程 / 构件 / 管材…）的排序由 _dump_*
    内部完成（同样基于集合）。
    """
    enclosures, foundations, precipitations, widths, segments, prices = _keepalive
    by_order = lambda item: (item.order_no, item.id)
    return _dump_document(
        session,
        enclosures=sorted(enclosures, key=by_order),
        foundations=sorted(foundations, key=by_order),
        precipitations=sorted(precipitations, key=by_order),
        widths=sorted(widths, key=by_order),
        segments=sorted(segments, key=by_order),
        prices=sorted(prices, key=lambda item: item.id),
    )


def _dump_document(
    session,
    *,
    enclosures: list,
    foundations: list,
    precipitations: list,
    widths: list,
    segments: list,
    prices: list,
) -> dict:
    """由给定的顶层实体列表拼出 JSON 数据体（查询 / 身份映射两路径共用）。"""
    info = session.get(BasicInfo, 1)
    return {
        "format": "Section2",
        "file_version": STN_FILE_VERSION,
        "app_version": APP_VERSION,
        "created_at": orm.get_meta("created_at"),
        "saved_at": orm.get_meta("updated_at"),
        "basic_info": {
            "project_name": (info.project_name or "") if info else "",
            "project_index": (info.project_index or "") if info else "",
            "author": (info.author or "") if info else "",
            "atlas_name": (info.atlas_name or "") if info else "",
            # 1.0 迁移来源留档（可选字段，普通工程为空不写出）
            **({"legacy_meta": info.legacy_meta} if info and info.legacy_meta else {}),
        },
        "principles": {
            "enclosures": [_dump_enclosure(item) for item in enclosures],
            "foundations": [_dump_foundation(item) for item in foundations],
            "precipitations": [_dump_precipitation(item) for item in precipitations],
            "widths": [_dump_width(item) for item in widths],
        },
        "segments": [_dump_segment(item) for item in segments],
        "prices": [
            {"key": item.key or "", "value": float(item.value or 0.0)}
            for item in prices
        ],
    }


def _ordered(session, model, *options) -> list:
    """按界面语义排序取全表（order_no 优先，同号按 id 稳定）。

    ``options`` 用于 selectinload 关系：慢路径先 expire_all，不批量预载时
    每个 relationship 都会各发一条 SQL（工程大时提交会明显卡顿）。
    """
    query = select(model).options(*options).order_by(model.order_no, model.id)
    return list(session.scalars(query))


def _dump_enclosure(item: PcpEnclosure) -> dict:
    works = sorted(item.works, key=lambda work: (work.order_no, work.id))
    return {
        "name": item.name or "",
        "works": [_dump_work(work) for work in works],
    }


def _dump_work(work: EnclosureWork) -> dict:
    levels = sorted(work.levels, key=lambda row: (row.order_no, row.id))
    waterstop = next(iter(work.waterstops), None)
    return {
        "min_depth": float(work.min_depth or 0.0),
        "cpnt_cat": work.cpnt_cat or "",
        "levels": [
            {
                "name": level.name or "",
                "h": float(level.h or 0.0),
                "step_width": float(level.step_width or 0.0),
                "component": _dump_component(next(iter(level.components), None)),
            }
            for level in levels
        ],
        "waterstop": _dump_component(waterstop),
    }


def _dump_foundation(item: PcpFoundation) -> dict:
    component = next(iter(item.components), None)
    return {
        "name": item.name or "",
        "con_found": bool(item.con_found),
        "found_angle": int(item.found_angle or 0),
        "cushions": [
            {"name": cushion.name or "", "h": float(cushion.h or 0.0)}
            for cushion in sorted(item.cushions, key=lambda row: (row.order_no, row.id))
        ],
        "replacements": [
            {"name": row.name or "", "h": float(row.h or 0.0)}
            for row in sorted(item.replacements, key=lambda row: (row.order_no, row.id))
        ],
        "component": _dump_component(component),
    }


def _dump_precipitation(item: PcpPrecipitation) -> dict:
    return {
        "name": item.name or "",
        # v13 起降水措施是行（措施类型 + 埋深阈值 + 公式构件），不再是五个固定列
        "measures": [
            {
                "key": measure.key or "",
                "min_depth": float(measure.min_depth or 0.0),
                "component": _dump_component(measure.component),
            }
            for measure in item.measures_sorted()
        ],
        "excvt": item.excvt or "",
        "dock_l": item.dock_l or "",
        "dock_h": item.dock_h or "",
        "cover50": item.cover50 or "",
        "cover": item.cover or "",
        # v11 新增：管顶回填高度 cm（默认 50，0 = 没有管顶回填层）
        "cover_h": float(item.cover_h if item.cover_h is not None else DOCK_COVER_H_DEFAULT),
    }


#: 断面由构件自身决定、不分档的宽度表类别：v4 起不再进宽度表，
#: 挂在 PcpWidth 的 encased_width / box_gallery_width 单值字段上
SINGLE_VALUE_WIDTH_TYPES = ("包封埋管", "箱涵-管廊")


def _width_rows(rows) -> list[tuple[int, float]]:
    """宽度表某类别的行 → [(管径下限 mm, 宽度 mm)]（按管径升序）。

    * v4 列表 ``[{"dn", "width"}]``：直读；
    * v2 旧 dict ``{"dn": width}``：无损转行列表；
    * v3 未发布中间结构 ``[{"min_depth", "width"}]``（按埋深分档）：无法对应
      管径，丢弃（打开后按默认表补齐，见 _load_width）。
    """
    if isinstance(rows, dict):
        out: list[tuple[int, float]] = []
        for dn_text, value in rows.items():
            try:
                out.append((int(str(dn_text)), float(value or 0.0)))
            except (TypeError, ValueError):
                continue
        out.sort(key=lambda pair: pair[0])
        return out
    out = []
    for row in rows or ():
        if not isinstance(row, dict) or row.get("dn") is None:
            continue  # v3 深度档行（无 dn 键）丢弃
        try:
            out.append((int(row.get("dn")), float(row.get("width") or 0.0)))
        except (TypeError, ValueError):
            continue
    out.sort(key=lambda pair: pair[0])
    return out


def _scalar_from_rows(rows) -> float:
    """旧数据单值类别的取值：首个非零宽度（v2 恒只有 dn0 一档有值）。"""
    for _key, value in _width_rows(rows):
        if value > 0:
            return value
    return 0.0


def _dump_width(item: PcpWidth) -> dict:
    tables: dict[str, dict[str, list[dict[str, float]]]] = {"work": {}, "groove_b": {}}
    for row in sorted(item.items, key=lambda entry: (entry.dn or 0, entry.order_no, entry.id)):
        kind = row.kind if row.kind in tables else "work"
        if row.pipe_type in SINGLE_VALUE_WIDTH_TYPES:
            continue  # 单值类别挂在原则字段上（v4）
        tables[kind].setdefault(row.pipe_type or "", []).append(
            {"dn": int(row.dn or 0), "width": float(row.width or 0.0)}
        )
    return {
        "name": item.name or "",
        "groove_width": item.groove_width or "",
        "encased_width": float(item.encased_width or 0.0),
        "box_gallery_width": float(item.box_gallery_width or 0.0),
        "tables": tables,
    }


def _dump_component(component: Component | None) -> dict | None:
    """构件 → JSON；``null`` 表示该位置没有构件（如做法缺止水构件）。"""
    if component is None:
        return None
    return {
        "name": component.name or "",
        "formula": component.formula or "",
        "params": {param.key: param.value or "" for param in component.params},
    }


def _dump_segment(item: Segment) -> dict:
    return {
        "name": item.name or "",
        "units": [_dump_unit(unit) for unit in sorted(item.units, key=lambda row: (row.order_no, row.id))],
    }


def _dump_unit(unit: Unit) -> dict:
    """单位工程 → JSON：elements（带 group 序号）+ groups（父节点，按首成员顺序）。

    合槽组在 JSON 里没有自己的 id：元素携带 ``group`` = 该单位工程 groups
    数组的下标；groups 数组按"首个成员的 order_no"排序，落库时按数组次序
    重建 order_no。v2 及更早的文件没有这两块，读取时全部缺省 = 无编组。
    """
    elements = sorted(unit.elements, key=lambda row: (row.order_no, row.id))
    groups = sorted(unit.groups, key=lambda row: (row.order_no, row.id))
    # 组的排序键取首个成员的 order_no（成员必连续，父行显示在首成员位置）
    member_head = {}
    for element in elements:
        if element.group_id is not None and element.group_id not in member_head:
            member_head[element.group_id] = element.order_no
    groups.sort(key=lambda group: (member_head.get(group.id, group.order_no), group.order_no, group.id))
    group_index = {group.id: index for index, group in enumerate(groups)}
    return {
        "name": unit.name or "",
        "elements": [
            _dump_element(element, group_index.get(element.group_id))
            for element in elements
        ],
        "groups": [
            {
                "name": group.name or "",
                "amount": group.amount or "",
                "pe_name": group.pe_name or "",
                "pw_name": group.pw_name or "",
                "backfill_mode": group.backfill_mode or "",
                "split_mode": group.split_mode or "",
            }
            for group in groups
        ],
    }


def _dump_element(element: Element, group_index: int | None = None) -> dict:
    data = {
        "category": int(element.category or 0),
        "name": element.name or "",
        "depth": element.depth or "",
        "amount": element.amount or "",
        "pe_name": element.pe_name or "",
        "pf_name": element.pf_name or "",
        "pp_name": element.pp_name or "",
        "pw_name": element.pw_name or "",
        "source": element.source or "",
        "pipes": [
            {
                "cat": pipe.cat or "",
                "mat": pipe.mat or "",
                "dn": int(pipe.dn or 0),
                "content": pipe.content or "",
                "od": None if pipe.od is None else float(pipe.od),
                "id": None if pipe.inner_d is None else float(pipe.inner_d),
                "t": None if pipe.t is None else float(pipe.t),
                # 图集直取对标记（v10，可缺省）：旧文件缺键 = ""（来源未知）
                "direct": pipe.direct or "",
            }
            for pipe in element.pipes
        ],
        "params": [
            {"key": param.key or "", "unit": param.unit or "", "value": param.value or ""}
            for param in element.params
        ],
        "quantities": [
            {
                "category": row.category or "",
                "item": row.item or "",
                "unit": row.unit or "",
                "value": row.value or "",
                # 1.0 工程量键原文（可选字段，普通工程为空不写出）
                **({"raw_key": row.raw_key} if row.raw_key else {}),
            }
            for row in sorted(element.quantities, key=lambda row: (row.order_no, row.id))
        ],
        "atlas_candidates": [
            {
                "con_found": bool(row.con_found),
                "angle": int(row.angle or 0),
                "t": None if row.t is None else float(row.t),
                "a": None if row.a is None else float(row.a),
                "c1": None if row.c1 is None else float(row.c1),
                "c2": None if row.c2 is None else float(row.c2),
            }
            for row in sorted(element.atlas_candidates, key=lambda row: (row.order_no, row.id))
        ],
    }
    # 左右分设（v3）：只在分设模式下写出，普通构件不携带（零漂移）
    if (element.pe_left_name or element.pe_right_name) and element.pe_name == LR_PE_TEXT:
        data["pe_left_name"] = element.pe_left_name or ""
        data["pe_right_name"] = element.pe_right_name or ""
        data["support_left"] = bool(element.support_left)
        data["support_right"] = bool(element.support_right)
    # 合槽子构件的中心距离（v3.2）：只写有值的侧，旧文件 / 未填时缺省
    if element.center_distance_left:
        data["center_distance_left"] = element.center_distance_left
    if element.center_distance_right:
        data["center_distance_right"] = element.center_distance_right
    if group_index is not None:
        data["group"] = int(group_index)
    # 1.0 迁移留档（可选字段，普通工程为空不写出，保持零漂移）
    if element.legacy_meta:
        data["legacy_meta"] = element.legacy_meta
    return data


# --------------------------------------------------------------------------- #
# 导入：JSON → 数据库（要求刚建好的空工作库，见 orm.create_working_database）
# --------------------------------------------------------------------------- #
def load_database(data: dict) -> None:
    """把 JSON 数据体写进当前打开的空工作库并提交。"""
    global _keepalive
    _keepalive = []  # 新会话：旧工程钉住的对象树全部作废（首次 dump 走慢路径重建）
    session = orm.session()

    info = data.get("basic_info") or {}
    session.add(
        BasicInfo(
            id=1,
            project_name=info.get("project_name") or "新建项目",
            project_index=info.get("project_index") or "001",
            author=info.get("author") or "",
            atlas_name=info.get("atlas_name") or "",
            # 1.0 迁移来源留档（可选字段，缺省为空）
            legacy_meta=str(info.get("legacy_meta") or ""),
        )
    )

    principles = data.get("principles") or {}
    enclosure_items = principles.get("enclosures") or []
    # v10 前旧文件把挖填类型 / 管道基础 / 垫层挂在围护原则下：按名索引旧 payload
    # 作兜底（新结构文件里这些字段已不在 enclosures 里，索引为空即无兜底）
    legacy_pe_by_name = {
        str(item.get("name") or ""): item
        for item in enclosure_items
        if any(key in item for key in _LEGACY_PE_KEYS)
    }
    legacy_pe_default = next(iter(legacy_pe_by_name.values()), None)
    for index, item in enumerate(enclosure_items):
        _load_enclosure(session, item, order_no=index)
    for index, item in enumerate(principles.get("foundations") or []):
        legacy_pe = legacy_pe_by_name.get(str(item.get("name") or ""), legacy_pe_default)
        _load_foundation(session, item, order_no=index, legacy_pe=legacy_pe)
    for index, item in enumerate(principles.get("precipitations") or []):
        legacy_pe = legacy_pe_by_name.get(str(item.get("name") or ""), legacy_pe_default)
        _load_precipitation(session, item, order_no=index, legacy_pe=legacy_pe)
    for index, item in enumerate(principles.get("widths") or []):
        _load_width(session, item, order_no=index)

    for index, item in enumerate(data.get("segments") or []):
        segment = Segment(name=item.get("name") or "新建标段", order_no=index)
        for unit_index, unit_data in enumerate(item.get("units") or []):
            unit = Unit(name=unit_data.get("name") or "新建单位工程", order_no=unit_index)
            segment.units.append(unit)
            # 合槽组（父节点）先建，元素按 group 下标挂到组上（v3；缺省 = 无编组）
            groups: list[TrenchGroup] = []
            for group_index, group_data in enumerate(unit_data.get("groups") or []):
                # 旧文件缺省 = 现状口径（独立回填标高 / 起坡点分隔）；
                # 早期措辞「起坡点分割」归一化到现值
                split_mode = group_data.get("split_mode") or SPLIT_SLOPE_POINT
                split_mode = SPLIT_MODE_ALIASES.get(split_mode, split_mode)
                group = TrenchGroup(
                    name=group_data.get("name") or "合槽组",
                    amount=group_data.get("amount") or "",
                    pe_name=group_data.get("pe_name") or "",
                    pw_name=group_data.get("pw_name") or "",
                    backfill_mode=group_data.get("backfill_mode") or BACKFILL_INDEPENDENT,
                    split_mode=split_mode,
                    order_no=group_index,
                )
                unit.groups.append(group)
                groups.append(group)
            for element_index, element_data in enumerate(unit_data.get("elements") or []):
                element = _load_element(element_data, order_no=element_index)
                group_ref = element_data.get("group")
                if group_ref is not None:
                    try:
                        position = int(group_ref)
                    except (TypeError, ValueError):
                        position = -1
                    if 0 <= position < len(groups):
                        element.group = groups[position]
                unit.elements.append(element)
            # 合槽数量归父节点：旧工程（无 amount）取首成员数量兜底，
            # 并把全部组员强制对齐到父节点（子构件不单独持有数量）
            for group in groups:
                members = sorted(group.members, key=lambda item: (item.order_no, item.id))
                if not group.amount and members:
                    group.amount = members[0].amount or ""
                if group.amount:
                    for member in members:
                        member.amount = group.amount
        session.add(segment)

    for price in data.get("prices") or []:
        session.add(Price(key=price.get("key") or "", value=float(price.get("value") or 0.0)))

    # meta 写入不触发 autoflush：全库插入留给 orm.commit 一次 flush 完成
    with session.no_autoflush:
        if data.get("created_at"):
            orm.set_meta("created_at", str(data["created_at"]))
        if data.get("saved_at"):
            orm.set_meta("updated_at", str(data["saved_at"]))
    orm.commit()


def _upgrade_param_keys(params: dict[str, str]) -> dict[str, str]:
    """旧版 Z 类支撑公式键（ZA~ZZ）转写为下一个空闲 F 键（FA~FZ）。

    构件公式已统一为 F 类（围护 / 支撑只由显示名类别区分）；旧工程文件里
    的 Z 行按原顺序依次占用最小的空闲 F 键，与当前构件库模板的编号一致
    （如 钢板桩 FA + ZA/ZB → FA/FB/FC）。
    """
    if not any(len(key) == 2 and key.startswith("Z") for key in params):
        return params
    used = set(params)
    upgraded: dict[str, str] = {}
    for key, value in params.items():
        if len(key) == 2 and key.startswith("Z"):
            candidate = next(
                (
                    "F" + chr(code)
                    for code in range(ord("A"), ord("Z") + 1)
                    if "F" + chr(code) not in used
                ),
                None,
            )
            if candidate is None:  # 旧数据异常（F 键已用尽）：原样保留，避免丢行
                upgraded[key] = value
                continue
            used.add(candidate)
            upgraded[candidate] = value
        else:
            upgraded[key] = value
    return upgraded


def _load_component(parent, data: dict | None) -> None:
    """在 parent（构件的三种所有者之一）下建构件；data 为 None 时保持无构件。"""
    if data is None:
        return
    component = Component(name=data.get("name") or "", formula=data.get("formula") or "")
    for key, value in _upgrade_param_keys(dict(data.get("params") or {})).items():
        component.params.append(ComponentParam(key=key, value=value))
    _attach_component(parent, component)


def _attach_component(parent, component: Component) -> None:
    """把构件挂到它的所有者（与模型里四种外键一一对应）。"""
    if isinstance(parent, PcpFoundation):
        parent.components.append(component)
    elif isinstance(parent, EnclosureLevel):
        parent.components.append(component)
    elif isinstance(parent, EnclosureWork):
        parent.waterstops.append(component)
    elif isinstance(parent, PrecipitationMeasure):
        parent.components.append(component)
    else:  # pragma: no cover - 所有者类型只可能有这四种
        raise TypeError(f"构件不能挂在 {type(parent).__name__} 上")


def _load_enclosure(session, data: dict, *, order_no: int) -> None:
    """围护原则：v10 起只剩名称与做法；旧 payload 里的挖填/基础字段一律忽略。

    子行一律经 relationship 集合追加（append 而非外键直插）：外键由
    flush 时按集合关系回填，全库插入由收尾的 orm.commit 一次 flush 完成。
    """
    enclosure = PcpEnclosure(
        name=data.get("name") or "新围护原则",
        order_no=order_no,
    )
    session.add(enclosure)
    for work_index, work_data in enumerate(data.get("works") or []):
        work = EnclosureWork(
            min_depth=float(work_data.get("min_depth") or 0.0),
            cpnt_cat=work_data.get("cpnt_cat") or "",
            order_no=work_index,
        )
        enclosure.works.append(work)
        for level_index, level_data in enumerate(work_data.get("levels") or []):
            level = EnclosureLevel(
                name=level_data.get("name") or "",
                h=float(level_data.get("h") or 0.0),
                step_width=float(level_data.get("step_width") or 0.0),
                order_no=level_index,
            )
            work.levels.append(level)
            _load_component(level, level_data.get("component"))
        _load_component(work, work_data.get("waterstop"))


def _load_precipitation(session, data: dict, *, order_no: int, legacy_pe: dict | None) -> None:
    """挖填降水原则：措施行（类型 / 埋深 / 公式构件）+ 挖填类型。

    旧文件缺挖填字段时按旧围护原则 payload 兜底。v4 及更早的文件没有
    ``measures``，只有五个固定列（``"elevation|gap|sides"``）：读取时按**勾选的**
    井型转成措施行 + 默认公式（见 :func:`app.services.precipitation.measures_from_well_strings`）。

    旧文件没有 ``cover_h``（v11 新增的管顶回填高度）：按旧版四个材质字段反推——
    旧版「至管顶标高」为 0cm，「至管顶50cm」及其余方式为 50cm。新文件总是写出
    ``cover_h``，四层材质各自独立，不再由高度 / 材质反推回填方式。
    """
    from app.services.precipitation import measures_from_well_strings

    legacy_pe = legacy_pe or {}
    precipitation = PcpPrecipitation(
        name=data.get("name") or "新挖填降水原则",
        order_no=order_no,
    )
    for key, default in _EXCAVATION_FIELDS:
        value = data.get(key) or legacy_pe.get(key)
        setattr(precipitation, key, str(value) if value else default)
    cover_h = data.get("cover_h")
    try:
        precipitation.cover_h = (
            float(cover_h) if cover_h not in (None, "") else dock_cover_h_for(
                precipitation.dock_l, precipitation.dock_h,
                precipitation.cover50, precipitation.cover,
            )
        )
    except (TypeError, ValueError):
        precipitation.cover_h = DOCK_COVER_H_DEFAULT
    session.add(precipitation)
    measures = data.get("measures")
    if measures:
        for measure_index, measure_data in enumerate(measures):
            measure = PrecipitationMeasure(
                key=measure_data.get("key") or "",
                min_depth=float(measure_data.get("min_depth") or 0.0),
                order_no=measure_index,
            )
            precipitation.measures.append(measure)
            _load_component(measure, measure_data.get("component"))
    else:
        measures_from_well_strings(precipitation, data)


def _load_foundation(session, data: dict, *, order_no: int, legacy_pe: dict | None) -> None:
    """地基原则：管道基础（砼基础 / 角度 / 垫层）+ 换填层 + 特殊地基构件。

    旧文件的管道基础与垫层挂在围护原则下，``legacy_pe`` 为同名（或第一条）
    旧围护原则 payload，用于兜底；新结构文件里 ``data`` 自带这些字段。
    """
    legacy_pe = legacy_pe or {}
    foundation = PcpFoundation(
        name=data.get("name") or "新地基原则",
        order_no=order_no,
        con_found=bool(data.get("con_found", legacy_pe.get("con_found", True))),
        found_angle=int(data.get("found_angle") or legacy_pe.get("found_angle") or 120),
    )
    session.add(foundation)
    for cushion_index, cushion in enumerate(
        data.get("cushions", legacy_pe.get("cushions")) or []
    ):
        foundation.cushions.append(
            FoundationCushion(
                name=cushion.get("name") or "中粗砂",
                h=float(cushion.get("h") or 0.0),
                order_no=cushion_index,
            )
        )
    for replace_index, replacement in enumerate(data.get("replacements") or []):
        foundation.replacements.append(
            FoundationReplacement(
                name=replacement.get("name") or "中粗砂",
                h=float(replacement.get("h") or 0.0),
                order_no=replace_index,
            )
        )
    _load_component(foundation, data.get("component"))


def _load_width(session, data: dict, *, order_no: int) -> None:
    from app.services.atlas import default_special_widths, default_width_tables

    width = PcpWidth(
        name=data.get("name") or "新面宽原则",
        groove_width=data.get("groove_width") or "WorkWidth",
        order_no=order_no,
    )
    session.add(width)
    tables = data.get("tables") or {}
    row_no = 0
    pipeline_rows = 0
    for kind in ("work", "groove_b"):
        for pipe_type, rows in (tables.get(kind) or {}).items():
            if pipe_type in SINGLE_VALUE_WIDTH_TYPES:
                # v2/v3 旧数据：单值类别挂在原则上（取首个非零宽度，work 口径）
                if kind == "work":
                    value = _scalar_from_rows(rows)
                    if pipe_type == "包封埋管" and value > 0:
                        width.encased_width = value
                    if pipe_type == "箱涵-管廊" and value > 0:
                        width.box_gallery_width = value
                continue
            for dn, value in _width_rows(rows):
                width.items.append(
                    WidthItem(
                        pipe_type=pipe_type,
                        dn=dn,
                        width=float(value or 0.0),
                        kind=kind,
                        order_no=row_no,
                    )
                )
                row_no += 1
                pipeline_rows += 1
    # 单值字段：v4 显式键优先，否则沿用上面从旧行迁出的值（模型默认兜底）
    if data.get("encased_width") is not None:
        width.encased_width = float(data.get("encased_width") or 0.0)
    if data.get("box_gallery_width") is not None:
        width.box_gallery_width = float(data.get("box_gallery_width") or 0.0)
    if pipeline_rows == 0:
        # v3 未发布中间结构（按埋深分档）的管道行已全部丢弃：按默认表整表补齐，
        # 保证原则开箱可用（单值字段保持上面迁出值 / 默认）
        work, groove = default_width_tables()
        for kind, table in (("work", work), ("groove_b", groove)):
            for category, rows in table.items():
                for dn, value in rows:
                    width.items.append(
                        WidthItem(
                            pipe_type=category,
                            dn=dn,
                            width=value,
                            kind=kind,
                            order_no=row_no,
                        )
                    )
                    row_no += 1
        default_encased, default_box = default_special_widths()
        if not width.encased_width:
            width.encased_width = default_encased
        if not width.box_gallery_width:
            width.box_gallery_width = default_box


def _load_element(data: dict, *, order_no: int) -> Element:
    pe_name = data.get("pe_name") or ""
    pf_name = data.get("pf_name") or ""
    # file_version 1 的文件带多原则引用（pe_refs/pf_refs/main_pe_name，2.0 已取消
    # 该功能）：按主原则降级成单引用——围护取 main_pe_name（失效取第一条引用），
    # 地基取第一条引用；旧 show 名若是“多围护原则”等占位文字一并被覆盖
    legacy_main = str(data.get("main_pe_name") or "")
    pe_refs = data.get("pe_refs") or []
    if pe_refs:
        ref_names = [str(ref.get("name") or "") for ref in pe_refs]
        pe_name = legacy_main if legacy_main in ref_names else ref_names[0]
    pf_refs = data.get("pf_refs") or []
    if pf_refs:
        pf_name = str(pf_refs[0].get("name") or "")
    element = Element(
        category=int(data.get("category") or 0),
        name=data.get("name") or "",
        depth=data.get("depth") or "0",
        amount=data.get("amount") or "0",
        pe_name=pe_name,
        pf_name=pf_name,
        pp_name=data.get("pp_name") or "",
        pw_name=data.get("pw_name") or "",
        # 左右分设（v3，可缺省）：两列皆空 = 普通单原则模式
        pe_left_name=str(data.get("pe_left_name") or ""),
        pe_right_name=str(data.get("pe_right_name") or ""),
        support_left=bool(data.get("support_left", True)),
        support_right=bool(data.get("support_right", True)),
        center_distance_left=str(data.get("center_distance_left") or ""),
        center_distance_right=str(data.get("center_distance_right") or ""),
        source=data.get("source") or "",
        # 1.0 迁移留档（可选字段，缺省为空）
        legacy_meta=str(data.get("legacy_meta") or ""),
        order_no=order_no,
    )
    from app.core.pipe_dimensions import normalize

    for pipe_data in data.get("pipes") or []:
        thickness = pipe_data.get("t")
        od_raw = pipe_data.get("od")
        id_raw = pipe_data.get("id", pipe_data.get("iD"))
        if od_raw is None and id_raw is None and thickness is None:
            od = inner = t_value = None  # 旧数据：保留“按图集自动”语义
        else:
            od, inner, t_value = normalize(
                int(pipe_data.get("dn") or 0),
                float(od_raw) if od_raw is not None else None,
                float(id_raw) if id_raw is not None else None,
                None if thickness is None else float(thickness),
            )
        element.pipes.append(
            Pipe(
                cat=pipe_data.get("cat") or "",
                mat=pipe_data.get("mat") or "",
                dn=int(pipe_data.get("dn") or 0),
                content=pipe_data.get("content") or "1",
                od=od,
                inner_d=inner,
                t=t_value,
                direct=str(pipe_data.get("direct") or ""),
            )
        )
    for param in data.get("params") or []:
        element.params.append(
            ElementParam(
                key=param.get("key") or "",
                unit=param.get("unit") or "",
                value=param.get("value") or "",
            )
        )
    for row_index, row in enumerate(data.get("quantities") or []):
        element.quantities.append(
            ElementQuantity(
                category=row.get("category") or "",
                item=row.get("item") or "",
                unit=row.get("unit") or "",
                value=row.get("value") or "0",
                raw_key=str(row.get("raw_key") or ""),
                order_no=row_index,
            )
        )
    for row_index, row in enumerate(data.get("atlas_candidates") or []):
        element.atlas_candidates.append(
            ElementAtlasCandidate(
                con_found=bool(row.get("con_found", True)),
                angle=int(row.get("angle") or 120),
                t=None if row.get("t") is None else float(row["t"]),
                a=None if row.get("a") is None else float(row["a"]),
                c1=None if row.get("c1") is None else float(row["c1"]),
                c2=None if row.get("c2") is None else float(row["c2"]),
                order_no=row_index,
            )
        )
    return element
