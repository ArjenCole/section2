"""图集与构件库加载（M3）。

三块数据都来自随程序分发的 xlsx（只读，openpyxl）：

* **图集** ``app/resources/atlas/*.xlsx`` —— 复刻旧版 mcAtlas：10 张表按
  管径 + 角度 + 级别 查 ``oD/t/a/C1/C2``；
* **构件库** ``app/resources/inventory/ComponentInventory.xlsx`` —— 复刻旧版
  mscInventory.LoadCpnti：Ei(围护)/WSi(止水)/Fi(地基) 三页，每个构件两行
  （discribe=显示名 / value=公式值），参数键 A~Z、FA~FZ；
* **宽度默认表** ``GB 50268-2008.xlsx`` 的 WorkWidth / GrooveB 两页 —— 新建
  面宽原则时的初始宽度表（四类管道按 1.0 从规范提取的数值压缩成管径
  范围档）；包封埋管 / 箱涵-管廊不进表，取两页 dn0 档值作为
  原则单值字段（恒按工作面宽方式参与槽底宽推算）。

与旧版的两处偏差（均为修正旧版缺陷，默认取值模式下结果不变，见各处注释）：
``GetWidthOrB`` 旧版恒读 WorkWidth 表（GrooveB 形同虚设）且把 mm 当 m 用。
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from functools import lru_cache

import openpyxl

from app.core.models.models import (
    CATEGORY_BOX_CULVERT,
    CATEGORY_ENCASED,
    CATEGORY_GALLERY,
    GROOVE_WIDTH_B,
)
from app.core.paths import atlas_dir, resources_dir
from app.core.pipe_category import CONCRETE_PIPE_CATEGORIES

INVENTORY_DIR = resources_dir() / "inventory"

#: 垫层以上没有包角管座基础的类别（包封埋管 / 箱涵 / 管廊）：基础厚 C2 恒为 0
C2_ZERO_CATEGORIES: tuple[int, ...] = (CATEGORY_ENCASED, CATEGORY_BOX_CULVERT, CATEGORY_GALLERY)

#: 每张图集表 ``D`` 的语义：ID = 公称内径，OD = 外径，NOM_OD = 公称外径，
#: DN = 公称直径。PVC-U / PE 表按级别细分（加筋、缠绕 A/B 为 ID）。
D_KIND_ID = "ID"
D_KIND_OD = "OD"
D_KIND_NOM_OD = "NOM_OD"
D_KIND_DN = "DN"


def d_kind(table_index: int | None, level: str = "") -> str:
    """图集表 + 级别的 ``D`` 语义（见模块说明与报告）。"""
    if table_index in (0, 1, 2, 3):
        return D_KIND_ID
    if table_index == 4:
        return D_KIND_OD
    if table_index == 5:
        return D_KIND_ID if "加筋" in (level or "") else D_KIND_NOM_OD
    if table_index == 6:
        return D_KIND_ID if "缠绕" in (level or "") else D_KIND_NOM_OD
    if table_index in (7, 8, 9):
        return D_KIND_DN
    return D_KIND_NOM_OD


#: 图集表，顺序与旧版 mcAtlas.Init() 的 pvDS.Tables 下标一致
ATLAS_TABLES: tuple[tuple[str, str], ...] = (
    ("06MS201-1.xlsx", "砼管砼基础"),  # 0
    ("06MS201-1.xlsx", "砼管砂基础"),  # 1
    ("JC-T 640-1996.xlsx", "砼顶管"),  # 2
    ("HDPE-PE.xlsx", "HDPE承插式双壁缠绕管"),  # 3
    ("HDPE-PE.xlsx", "PE管"),  # 4
    ("06MS201-2.xlsx", "硬聚氯乙烯(PVC-U)管"),  # 5
    ("06MS201-2.xlsx", "聚氯乙烯(PE)管"),  # 6
    ("06MS201-2.xlsx", "钢带增强聚乙烯(PE)管"),  # 7
    ("金属管道.xlsx", "球墨铸铁管"),  # 8
    ("金属管道.xlsx", "钢管"),  # 9
)


@dataclass(frozen=True)
class AtlasParam:
    """一次图集查询的结果（字段含义同旧版 mcAtlas 的公有字段，长度单位 mm）。"""

    od: float = -1.0  # 外径 oD mm；-1 表示图集未提供
    id: float = -1.0  # 内径 iD mm；-1 表示图集未提供
    t: float = 0.0  # 壁厚 t mm（几何有效壁厚 = (oD-iD)/2）
    a: float = 0.0  # 工作面加宽 mm
    c1: float = 0.0  # 垫层厚 mm
    c2: float = 0.0  # 基础厚 mm
    workwidth: float = 0.0  # 工作面宽度 mm（单侧）
    groove_b: float = 0.0  # 沟槽底宽 m（旧版 grooveB；0 表示按断面推算）
    q: float = 0.0
    #: 本组 (oD, iD, t) 的"图集直取对"：``"id_t"`` / ``"od_t"`` / ``"od_id"``，
    #: 另一个值由这两个反算（见 :meth:`AtlasCatalog.read`）；"" = 非查表来源
    #: （条目快照短路 / 包封等类别 / 管道覆盖），图集对应关系未知
    direct: str = ""


@dataclass
class PipeSpec:
    """查询图集所需的管道信息（管材类别、材质、DN、oD/iD、壁厚覆盖值）。

    ``cat`` 是计算唯一依据（面宽表行 + 图集表分流）；空值才按 ``mat`` 折算
    （见 :func:`app.core.pipe_category.category_of_mat`，仅供库外构件兜底）。
    ``od`` / ``inner_d`` 为构件库快照或详情面板的显式直径（mm）；None = 旧数据，
    按 DN + 壁厚兜底。``t`` 为有效壁厚（mm）；None = 自动按图集。
    ``direct`` 为"图集直取对"标记（``"id_t"`` / ``"od_t"`` / ``"od_id"``，
    见 :meth:`AtlasCatalog.read`）：只供计算表达式窗体标注哪个值是图集直取、
    哪个由另外两个反算，不影响任何数值。
    """

    mat: str = ""
    dn: int = 600
    t: float | None = None
    cat: str = ""
    od: float | None = None
    inner_d: float | None = None
    direct: str = ""

    def resolved_category(self) -> str:
        from app.core.pipe_category import normalize_category

        return normalize_category(self.cat, mat=self.mat)

    @property
    def iD(self) -> float:
        """内径 iD mm；旧数据按 DN 兜底。"""
        from app.core.pipe_dimensions import normalize

        _od, inner, _t = normalize(self.dn, self.od, self.inner_d, self.t)
        return inner

    @property
    def oD(self) -> float:
        """外径 oD mm；旧数据按 DN+2t 兜底。"""
        from app.core.pipe_dimensions import normalize

        outer, _inner, _t = normalize(self.dn, self.od, self.inner_d, self.t)
        return outer


@dataclass
class AtlasQuery:
    """图集查询输入：构件类别 + 首管道 + 围护原则相关设定。

    ``a`` / ``c1`` / ``c2`` 为详情面板参数行（工作面加宽 / 垫层厚 / 基础厚）
    的用户覆盖值；None = 未覆盖，按图集行取值。显式 0 是有效覆盖
    （唯垫层厚 0 在引擎处仍按“垫层取原则”的旧语义回退）。
    """

    category: int
    pipes: list[PipeSpec] = field(default_factory=list)
    con_found: bool = True
    found_angle: int = 120
    #: 沟槽宽度取值方式：WorkWidth（按断面推算）/ B（用沟槽宽度表）
    groove_width: str = "WorkWidth"
    size_b: float = 0.0  # 断面宽 m
    #: 工作面宽度表：{类别: [(管径档下限 mm, 宽度 mm), …]}，行按管径升序
    widths: dict[str, list[tuple[int, float]]] = field(default_factory=dict)
    #: 沟槽宽度表：同 widths 结构（值 = 槽底宽 mm）
    groove_bs: dict[str, list[tuple[int, float]]] = field(default_factory=dict)
    #: 包封埋管工作面宽 mm（单值，恒按工作面宽方式参与槽底宽推算）
    encased_width: float = 500.0
    #: 箱涵-管廊工作面宽 mm（单值，恒按工作面宽方式参与槽底宽推算）
    box_gallery_width: float = 1000.0
    a: float | None = None
    c1: float | None = None
    c2: float | None = None
    #: 角度必须精确命中（不做就近兜底）。候选快照生成用：图集没有该角度的
    #: 行时按"无数据"记空，而不是把 120/180 的值当成 150° 存下来。
    strict_angle: bool = False


def _num(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _key_text(value) -> str:
    """把单元格值转成旧版 DataTable.Select 用的字符串键。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return repr(number)


@lru_cache(maxsize=8)
def _load_sheet(path_text: str, sheet: str) -> tuple[tuple[str, ...], ...]:
    workbook = openpyxl.load_workbook(path_text, data_only=True, read_only=True)
    try:
        worksheet = workbook[sheet]
        return tuple(
            tuple("" if cell is None else str(cell) for cell in row)
            for row in worksheet.iter_rows(values_only=True)
        )
    finally:
        workbook.close()


class AtlasCatalog:
    """图集数据目录：加载 10 张表并提供按 管径+角度+级别 的查询。"""

    def __init__(self) -> None:
        self._rows: dict[int, list[dict[str, str]]] = {}
        folder = atlas_dir()
        for index, (file_name, sheet) in enumerate(ATLAS_TABLES):
            path = folder / file_name
            if not path.exists():
                self._rows[index] = []
                continue
            raw = _load_sheet(str(path), sheet)
            if not raw:
                self._rows[index] = []
                continue
            header = [cell.strip() for cell in raw[0]]
            rows: list[dict[str, str]] = []
            for line in raw[1:]:
                record: dict[str, str] = {}
                for column in range(len(header)):
                    name = header[column]
                    if not name:
                        continue
                    # 砼管砼基础表尾部还有一个重名 level 列（图集标识等级 1 / 2、3），
                    # 与旧版 CSV 的 level1 列同源；重名列以首个为准，否则 Ⅱ/Ⅲ 级管查不到
                    if name in record:
                        continue
                    record[name] = _key_text(line[column]) if column < len(line) else ""
                # 标题行（D 列是“D=600~3000…”之类）不参与匹配
                if not record.get("D", "").replace(".", "", 1).isdigit():
                    continue
                rows.append(record)
            self._rows[index] = rows

    def find(
        self,
        table_index: int,
        dn: str,
        angle: str | None = None,
        level: str | None = None,
    ) -> dict[str, str] | None:
        """按 管径(±角度±级别) 查表；多条命中取最后一条（同旧版覆盖语义）。"""
        found: dict[str, str] | None = None
        for record in self._rows.get(table_index, []):
            if record.get("D") != dn:
                continue
            if angle is not None and record.get("angle") != angle:
                continue
            if level is not None and record.get("level") != level:
                continue
            found = record
        return found

    def find_nearest_angle(
        self,
        table_index: int,
        dn: str,
        angle: str,
        level: str | None = None,
    ) -> dict[str, str] | None:
        """同一张表里按 (管径 ± 级别) 取角度最近的一行；等距取小角度。

        用于"图集没有该角度的行"时的兜底（如砼基础表没有 150°，取 120°）——
        旧版是丢掉角度条件取最后一条命中行，实际落到 180°，与"就近"无关。
        """
        try:
            target = float(angle)
        except (TypeError, ValueError):
            return None
        best: dict[str, str] | None = None
        best_key: tuple[float, float] | None = None
        for record in self._rows.get(table_index, []):
            if record.get("D") != dn:
                continue
            if level is not None and record.get("level") != level:
                continue
            try:
                value = float(record.get("angle"))
            except (TypeError, ValueError):
                continue
            key = (abs(value - target), value)
            # 同角度的重复行取最后一条（与 find 的"多条命中取最后一条"一致：
            # 图集里同一 D+级别 会有小管径表和大管径表两处）
            if best_key is None or key <= best_key:
                best, best_key = record, key
        return best

    @staticmethod
    def read(
        record: dict[str, str] | None,
        table_index: int | None = None,
        level: str | None = None,
    ) -> tuple[float, float, float, float, float, float, float, str]:
        """从图集行读 ``(oD, iD, t, a, C1, C2, Q, direct)``。

        ``oD`` 列存在时直接用它；没有 ``oD`` 列的表按 ``D`` 的语义推算：

        * ``D`` 是内径（混凝土 / 顶管 / HDPE 缠绕 / PVC-U 加筋 / PE 缠绕）：
          ``iD=D``、``oD=D+2t``；
        * ``D`` 是外径（PE 给水管）：``oD=D``、``iD=D-2t``；
        * ``D`` 是公称外径 / DN 且无 ``oD``（本图集没有这种表）：``oD=D``、
          ``iD=D-2t``。

        有 ``oD`` 时，``D`` 是内径的管类 ``iD=D``（加筋管肋高、PE 缠绕的
        结构壁不在 ``t`` 里），其余 ``iD=oD-2t``。

        ``direct`` 是本行的"图集直取对"标记（构件库快照只存这两个值，第三个
        由这两个反算，见 ``PipeTemplate.direct``），与上面的推算分支一一对应：

        * ``"id_t"``：iD 与 t 直取，oD = iD+2t 反算（D 是内径且无 oD 列）；
        * ``"od_t"``：oD 与 t 直取，iD = oD-2t 反算（D 是外径 / 公称外径，
          或有 oD 列且 D 不是内径）；
        * ``"od_id"``：oD 与 iD 直取，t = (oD-iD)/2 反算（有 oD 列且 D 是
          内径：图集 t 不含结构壁，不是几何壁厚）；
        * ``""``：无行（record 为 None）。
        """
        if record is None:
            return (-1.0, -1.0, 0.0, 0.0, 0.0, 0.0, 0.0, "")
        diameter = _num(record.get("D"))
        t = _num(record.get("t"))
        has_od = bool(record.get("oD"))
        oD = _num(record.get("oD")) if has_od else -1.0
        kind = d_kind(table_index, level or record.get("level", ""))
        if has_od:
            od = oD
            inner = diameter if kind == "ID" else max(oD - 2.0 * t, 0.0)
            direct = "od_id" if kind == "ID" else "od_t"
        elif kind == "ID":
            inner = diameter
            od = diameter + 2.0 * t
            direct = "id_t"
        else:
            od = diameter
            inner = max(diameter - 2.0 * t, 0.0)
            direct = "od_t"
        return (
            od,
            inner,
            t,
            _num(record.get("a")),
            _num(record.get("C1")),
            _num(record.get("C2")),
            _num(record.get("Q")),
            direct,
        )


_CATALOG: AtlasCatalog | None = None


def catalog() -> AtlasCatalog:
    global _CATALOG
    if _CATALOG is None:
        _CATALOG = AtlasCatalog()
    return _CATALOG


def width_at(rows: list[tuple[int, float]] | None, key: float | None) -> float:
    """按档位取值（mm）：最后一个 ``下限 ≤ key`` 的行值。

    行的下限 = 管径档位（mm）。key 落在首档之前时退回首行、没有行时取 0
    （槽底宽回退公式推算），语义与围护做法选档（``engine.choice_work``）一致；
    ``key`` 为 None 时取首行兜底。
    """
    rows = rows or []
    if not rows:
        return 0.0
    chosen = rows[0][1]
    if key is None:
        return chosen
    for lower, value in rows:
        if lower <= key:
            chosen = value
        else:
            break
    return chosen


def _width_pair(query: AtlasQuery) -> tuple[float, float]:
    """(工作面宽度 mm, 沟槽底宽 m)：行由构件类别 + 管材类别决定。

    直埋管道取第一根管的管材类别选行、按管径（向百位取整）取档；
    包封埋管 / 箱涵 / 管廊不分档：无论取值方式，槽底宽都按 断面宽 +
    2×(壁厚 0 + 工作面加宽 + 工作面宽) 推算（groove_b 恒 0），工作面宽取
    原则单值字段（``encased_width`` / ``box_gallery_width``）。

    注意：工作面 / 沟槽宽度表按**管径**分档；几何计算（槽底宽、基础宽、
    断面）仍用 oD / iD，见 ``atlas_dims``。
    """
    from app.core.pipe_category import width_dn_for, width_row_for

    if query.category in (CATEGORY_ENCASED, CATEGORY_BOX_CULVERT, CATEGORY_GALLERY):
        scalar = (
            query.encased_width
            if query.category == CATEGORY_ENCASED
            else query.box_gallery_width
        )
        return scalar, 0.0
    pipe = query.pipes[0] if query.pipes else None
    row = width_row_for(query.category, pipe.resolved_category() if pipe else "")
    dn = width_dn_for(query.category, pipe.dn if pipe else 0)
    key = _dn_key(dn)
    workwidth = width_at(query.widths.get(row), key)
    groove_b = (
        0.0
        if query.groove_width == "WorkWidth"
        else width_at(query.groove_bs.get(row), key) / 1000.0
    )
    return workwidth, groove_b


def _snapshot_atlas(query: AtlasQuery) -> AtlasParam | None:
    """快照短路：参数齐了就不再查图集表，返回 None 表示需要查表兜底。

    v8 起构件库资产在插入时就把 工作面加宽 / 垫层厚 / 基础厚 与每根管的壁厚
    快照进条目，计算、断面、包封扣管位都只读这些值。只有库外构件或用户删了
    参数行时才回落查表。
    """
    if not query.pipes:
        return None
    if query.a is None or query.c1 is None:
        return None
    zero_c2 = query.category in C2_ZERO_CATEGORIES
    if not zero_c2 and query.c2 is None:
        return None
    pipe = query.pipes[0]
    if zero_c2:
        # 包封 / 箱涵 / 管廊：断面由构件自身参数决定，管道直径不参与
        od = inner = -1.0
        t = 0.0
    elif pipe.od is not None and pipe.inner_d is not None:
        od, inner = float(pipe.od), float(pipe.inner_d)
        t = max((od - inner) / 2.0, 0.0)
    elif pipe.t is not None:
        # 旧数据：DN 兜底内径，oD = iD + 2t
        t = float(pipe.t)
        inner = float(pipe.dn)
        od = inner + 2.0 * t
    else:
        return None
    workwidth, groove_b = _width_pair(query)
    return AtlasParam(
        od=od,
        id=inner,
        t=t,
        a=float(query.a),
        c1=float(query.c1),
        c2=0.0 if zero_c2 else float(query.c2),
        workwidth=workwidth,
        groove_b=groove_b,
        q=0.0,
    )


def resolve_atlas(query: AtlasQuery) -> AtlasParam:
    """图集参数：优先按条目快照返回，参数不齐时才按管材类别查表。

    分流键是 **管材类别**（``PipeSpec.cat``，见 app.core.pipe_category），
    不再是材质名称；材质名称只用来在本表里细分级别（Ⅱ级 / K9 / 1.6Mpa …），
    且仅走兜底路径时使用。
    """
    snapshot = _snapshot_atlas(query)
    if snapshot is not None:
        return snapshot

    cat = catalog()
    od, inner, t, a, c1, c2, q = -1.0, -1.0, 0.0, 0.0, 0.0, 0.0, 0.0
    direct = ""
    workwidth = 0.0
    groove_b = 0.0
    angle = str(query.found_angle)
    dn_text = _key_text(query.pipes[0].dn if query.pipes else 0)
    pipe_cat = query.pipes[0].resolved_category() if query.pipes else ""

    if query.category == 2:  # 包封埋管
        workwidth, groove_b = _width_pair(query)
        return _apply_overrides(
            query,
            AtlasParam(t=0, a=100, c1=100, c2=0, workwidth=workwidth, groove_b=groove_b),
        )
    if query.category in (3, 6):  # 箱涵 / 管廊
        workwidth, groove_b = _width_pair(query)
        return _apply_overrides(
            query,
            AtlasParam(t=0, a=100, c1=100, c2=0, workwidth=workwidth, groove_b=groove_b),
        )

    mat = query.pipes[0].mat if query.pipes else ""
    level = ""

    if query.category == 4:  # 顶管
        tmp_level = "双插口管"
        if "平口" in mat:
            tmp_level = "平口管"
        if "企口" in mat:
            tmp_level = "企口管"
        if "双插口" in mat:
            tmp_level = "双插口管"
        if "钢承口" in mat:
            tmp_level = "钢承口管"
        od, inner, t, a, c1, c2, q, direct = cat.read(
            cat.find(2, dn_text, level=tmp_level), 2, tmp_level
        )
    elif query.category == 5:  # 牵引管
        od, inner, t, a, c1, c2, q, direct = cat.read(cat.find(4, dn_text), 4, "0")
    elif query.category == 1:  # 直埋管道
        is_con_pipe = pipe_cat in CONCRETE_PIPE_CATEGORIES
        if is_con_pipe and query.con_found and ("预应力" not in mat):
            # 混凝土基础：按级别（Ⅰ/Ⅱ/Ⅲ 级管）查砼管砼基础表
            if ("Ⅰ" in mat) or ("一级" in mat):
                level = "1"
            if ("Ⅱ" in mat) or ("二级" in mat):
                level = "2"
            if ("Ⅲ" in mat) or ("三级" in mat):
                level = "3"
            row = cat.find(0, dn_text, angle, level)
            if row is None or _num(row.get("t")) == 0:
                # 该角度图集没有这一行（06MS201-1 砼基础表只有 90/120/180）：
                # 除非要求精确命中，否则取角度最近的一行（等距取小角度）。
                # 旧版是丢掉角度条件取最后一条命中行，实际恒定落到 180°。
                row = (
                    None
                    if query.strict_angle
                    else cat.find_nearest_angle(0, dn_text, angle, level)
                )
            od, inner, t, a, c1, c2, q, direct = cat.read(row, 0, level)
            workwidth = width_at(query.widths.get(pipe_cat), _dn_key(query.pipes[0].dn))
            groove_b = _groove_b(query, pipe_cat, query.pipes[0].dn)
        elif is_con_pipe:
            # 砂基础：06MS201-1 页8~11 是非预应力（90/120/150/180°），
            # 页12~14 是预应力（90/120/180°，**没有 150°**）
            tmp_level = "非预应力"
            if "预应力" in mat:
                tmp_level = "预应力"
            if "非预应力" in mat:
                tmp_level = "非预应力"
            tmp_angle = angle
            if tmp_level == "预应力" and query.size_b < 0.6 and tmp_angle == "90":
                tmp_angle = "120"
            od, inner, t, a, c1, c2, q, direct = cat.read(
                cat.find(1, dn_text, tmp_angle, tmp_level), 1, tmp_level
            )
            workwidth = 0.0
            groove_b = _groove_b(query, pipe_cat, query.pipes[0].dn)
        else:
            # 非混凝土：管材类别决定面宽表行（用户可改），材质文字只用于在本
            # 表内细分级别（HDPE / PVC / PE / 球墨 K9 / 焊接 1.6MPa …）。
            width_category = pipe_cat
            if "HDPE" in mat:
                od, inner, t, a, c1, c2, q, direct = cat.read(
                    cat.find(3, dn_text, angle), 3, "0"
                )
            elif ("PVC" in mat) or ("pvc" in mat):
                tmp_level = "硬聚氯乙烯(PVC-U)双壁波纹管"
                if "加筋管" in mat:
                    tmp_level = "硬聚氯乙烯(PVC-U)加筋管"
                if "平壁管" in mat:
                    tmp_level = "硬聚氯乙烯(PVC-U)平壁管 4kN/m2"
                    if "8" in mat:
                        tmp_level = "硬聚氯乙烯(PVC-U)平壁管 8kN/m2"
                od, inner, t, a, c1, c2, q, direct = cat.read(
                    cat.find(5, dn_text, angle, tmp_level), 5, tmp_level
                )
            elif "PE" in mat:
                if query.size_b < 0.15:
                    od, inner, t, a, c1, c2, q, direct = cat.read(
                        cat.find(4, dn_text), 4, "0"
                    )
                elif "钢带" in mat:
                    # 级别文字 = 图集表内 level 列值（06MS201-2 钢带增强 PE
                    # 螺旋波纹管；sheet 名"钢带增强聚乙烯(PE)管"与 level 列
                    # 不一致——旧版 mcAtlas.cs 用 sheet 名过滤，永远查不到行）
                    od, inner, t, a, c1, c2, q, direct = cat.read(
                        cat.find(7, dn_text, angle, "钢带增强聚乙烯(PE)螺旋波纹管"),
                        7,
                        "钢带增强聚乙烯(PE)螺旋波纹管",
                    )
                else:
                    tmp_level = "聚氯乙烯(PE)双壁波纹管"
                    if "缠绕" in mat:
                        tmp_level = (
                            "聚氯乙烯(PE)缠绕结构壁管 A型"
                            if ("B" in mat or "b" in mat)
                            else "聚氯乙烯(PE)缠绕结构壁管 B型"
                        )
                    od, inner, t, a, c1, c2, q, direct = cat.read(
                        cat.find(6, dn_text, angle, tmp_level), 6, tmp_level
                    )
            elif ("球墨" in mat) or ("球铁" in mat) or ("铸铁" in mat):
                tmp_level = "K9"
                if ("K8" in mat) or ("k8" in mat):
                    tmp_level = "K8"
                if ("K10" in mat) or ("k10" in mat):
                    tmp_level = "K10"
                od, inner, t, a, c1, c2, q, direct = cat.read(
                    cat.find(8, dn_text, angle, tmp_level), 8, tmp_level
                )
            elif "钢管" in mat:
                tmp_level = "给水钢管"
                if query.size_b <= 0.15:
                    tmp_level = "焊接钢管1.0Mpa"
                else:
                    tmp_level = "无缝钢管"
                if "焊接" in mat:
                    tmp_level = "焊接钢管1.0Mpa"
                    if ("1.6Mpa" in mat) or ("1.6mpa" in mat):
                        tmp_level = "焊接钢管1.6Mpa"
                elif "无缝" in mat:
                    tmp_level = "无缝钢管"
                od, inner, t, a, c1, c2, q, direct = cat.read(
                    cat.find(9, dn_text, angle, tmp_level), 9, tmp_level
                )
            width_dn = query.pipes[0].dn if query.pipes else 0
            workwidth = width_at(query.widths.get(width_category), _dn_key(width_dn))
            groove_b = _groove_b(query, width_category, width_dn)

    if query.groove_width == "WorkWidth":
        groove_b = 0.0

    return _apply_overrides(
        query,
        AtlasParam(
            od=od,
            id=inner,
            t=t,
            a=a,
            c1=c1,
            c2=c2,
            workwidth=workwidth,
            groove_b=groove_b,
            q=q,
            direct=direct,
        ),
    )


def _apply_overrides(query: AtlasQuery, at: AtlasParam) -> AtlasParam:
    """详情面板覆盖值：工作面加宽 / 垫层厚 / 基础厚（None = 未覆盖，按图集行）。

    覆盖值由计算引擎与断面图按构件类别决定传不传（直埋传三行、包封 / 箱涵 /
    管廊传工作面加宽与垫层厚，见 param_naming.ATLAS_PARAM_CATEGORIES）。
    包封 / 箱涵 / 管廊垫层以上没有包角管座基础，基础厚恒为 0，不认覆盖值。
    管道壁厚只在真正按管线查图的类别生效：包封 / 箱涵 / 管廊的断面宽由自身
    参数决定；壁厚被覆盖时外径按 内径 + 2×壁厚 重推，与图集 oD 列同源。
    """
    a, c1, c2, t, od, inner = at.a, at.c1, at.c2, at.t, at.od, at.id
    direct = at.direct
    if query.a is not None:
        a = query.a
    if query.c1 is not None:
        c1 = query.c1
    if query.c2 is not None and query.category not in C2_ZERO_CATEGORIES:
        c2 = query.c2
    if query.pipes and query.category not in (2, 3, 6):
        pipe = query.pipes[0]
        if pipe.od is not None and pipe.inner_d is not None:
            od, inner = float(pipe.od), float(pipe.inner_d)
            t = max((od - inner) / 2.0, 0.0)
            direct = ""  # 三值改由条目快照提供，图集行对应关系不再适用
        elif pipe.t is not None:
            t = float(pipe.t)
            inner = float(pipe.dn)
            od = inner + 2.0 * t
            direct = ""
    return dataclasses.replace(
        at, od=od, id=inner, t=t, a=a, c1=c1, c2=c2, direct=direct
    )


def _dn_key(dn_mm: float) -> int:
    """管径 → 宽度表取档键：向百位取整并钳到 0~3000（旧版 GetWidthOrB 语义）。"""
    return max(0, min(3000, int(round(float(dn_mm) / 100.0) * 100)))


def _groove_b(query: AtlasQuery, category: str, dn_mm: float) -> float:
    """沟槽底宽（m）：B 方式下按管径取档查 GrooveB 表，WorkWidth 方式恒 0。

    旧版 GetWidthOrB 恒读 WorkWidth 表且未除以 1000（把 mm 当 m 用），
    “沟槽宽度表”形同虚设；这里按字面语义查 GrooveB 表并换算成 m。
    默认模式（WorkWidth）下旧版直接置 0，两者一致。
    """
    if query.groove_width != GROOVE_WIDTH_B:
        return 0.0
    return width_at(query.groove_bs.get(category), _dn_key(dn_mm)) / 1000.0


# --------------------------------------------------------------------------- #
# 构件库（旧版 mscInventory：ComponentInventory.xlsx 的 Ei / WSi / Fi）
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ComponentTemplate:
    """构件库条目：名称 + 描述公式 + 参数（key → (显示名, 表达式)）。"""

    group: str
    name: str
    describe: str
    params: dict[str, tuple[str, str]]


class ComponentLibrary:
    """构件库：Ei(围护) / WSi(止水) / Fi(地基)。"""

    def __init__(self) -> None:
        self.groups: dict[str, dict[str, ComponentTemplate]] = {"Ei": {}, "WSi": {}, "Fi": {}}
        path = INVENTORY_DIR / "ComponentInventory.xlsx"
        if not path.exists():
            return
        workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            for sheet in ("Ei", "WSi", "Fi"):
                worksheet = workbook[sheet]
                rows = tuple(tuple(cell for cell in row) for row in worksheet.iter_rows(values_only=True))
                self._load_group(sheet, rows)
        finally:
            workbook.close()

    def _load_group(self, group: str, rows: tuple[tuple, ...]) -> None:
        if len(rows) < 3:
            return
        header = [str(cell).strip() if cell is not None else "" for cell in rows[0]]
        index = 1
        while index + 1 < len(rows) + 1 and index < len(rows):
            describe_row = rows[index]
            value_row = rows[index + 1] if index + 1 < len(rows) else None
            index += 2
            if value_row is None:
                break
            name = str(describe_row[1] or "").strip()
            if not name:
                continue
            params: dict[str, tuple[str, str]] = {}
            for column in range(2, len(header)):
                key = header[column]
                if not key:
                    continue
                display = str(describe_row[column] or "") if column < len(describe_row) else ""
                value = str(value_row[column] or "") if column < len(value_row) else ""
                if display == "" and value == "":
                    continue
                params[key] = (display, value)
            self.groups[group][name] = ComponentTemplate(
                group=group,
                name=name,
                describe=str(value_row[1] or ""),
                params=params,
            )

    def names(self, group: str) -> list[str]:
        return list(self.groups.get(group, {}))

    def template(self, group: str, name: str) -> ComponentTemplate | None:
        return self.groups.get(group, {}).get(name)


_LIBRARY: ComponentLibrary | None = None


def component_library() -> ComponentLibrary:
    global _LIBRARY
    if _LIBRARY is None:
        _LIBRARY = ComponentLibrary()
    return _LIBRARY


def default_width_tables() -> tuple[dict[str, list[tuple[int, float]]], dict[str, list[tuple[int, float]]]]:
    """读 GB 50268-2008.xlsx 的 WorkWidth / GrooveB 两页（1.0 从规范提取的数值）。

    返回 (工作面宽度表, 沟槽宽度表)，结构 {类别: [(管径档下限 mm, 宽度 mm), …]}，
    只取四类管道（混凝土管-刚性/柔性接口、金属类、化学建材），并按**管径范围**
    压缩成档（宽度相同的相邻百位档合并成一行，围护做法表同款的编辑方式），
    例如刚性接口工作面宽默认 4 档：0~600→400、600~1100→500、1100~1600→600、
    1600 以上→900。包封埋管 / 箱涵-管廊不进表——它们不分档，默认值见
    :func:`default_special_widths`。
    """
    raw_work, raw_groove = _read_default_width_sheets()
    keep = _WIDTH_TABLE_CATEGORIES
    work = {name: _condense_dn_rows(raw_work.get(name, {})) for name in keep}
    groove = {}
    for name in keep:
        # 沟槽宽度（= 管外径 + 2×工作面宽）随管径逐档变化，没有天然的等值区间：
        # 档位沿用工作面宽度的规范分档，取各档下限的沟槽宽度作起始值，
        # 用户按自己的设计口径改值
        work_rows = work[name]
        groove[name] = [
            (dn, raw_groove.get(name, {}).get(dn, 0.0)) for dn, _width in work_rows
        ]
    return work, groove


def default_special_widths() -> tuple[float, float]:
    """包封埋管 / 箱涵-管廊的默认工作面宽 mm（两页 dn0 档值，缺省 500 / 1000）。"""
    raw_work, _raw_groove = _read_default_width_sheets()
    encased = raw_work.get("包封埋管", {}).get(0, 500.0)
    box_gallery = raw_work.get("箱涵-管廊", {}).get(0, 1000.0)
    return float(encased or 500.0), float(box_gallery or 1000.0)


#: 宽度默认表保留的类别（四类管道；包封埋管 / 箱涵-管廊走原则单值字段）
_WIDTH_TABLE_CATEGORIES = (
    "混凝土管-刚性接口",
    "混凝土管-柔性接口",
    "金属类管道",
    "化学建材管道",
)


def _condense_dn_rows(values: dict[int, float]) -> list[tuple[int, float]]:
    """{dn: 宽度} → 管径范围档行：宽度相同的相邻百位档合并，行 = (范围下限, 宽度)。"""
    out: list[tuple[int, float]] = []
    for dn in sorted(values):
        width = float(values[dn])
        if not out or out[-1][1] != width:
            out.append((dn, width))
    return out


def _read_default_width_sheets() -> tuple[dict[str, dict[int, float]], dict[str, dict[int, float]]]:
    """GB 50268-2008.xlsx 的 WorkWidth / GrooveB 两页原始矩阵（{类别: {dn: 宽度}}）。"""
    work: dict[str, dict[int, float]] = {}
    groove: dict[str, dict[int, float]] = {}
    path = atlas_dir() / "GB 50268-2008.xlsx"
    if path.exists():
        workbook = openpyxl.load_workbook(path, data_only=True, read_only=True)
        try:
            for sheet, target in (("WorkWidth", work), ("GrooveB", groove)):
                if sheet not in workbook.sheetnames:
                    continue
                worksheet = workbook[sheet]
                rows = list(worksheet.iter_rows(values_only=True))
                if len(rows) < 2:
                    continue
                header = [str(cell).strip() if cell is not None else "" for cell in rows[0]]
                for line in rows[1:]:
                    if not line or line[0] is None:
                        continue
                    name = str(line[0]).strip()
                    values: dict[int, float] = {}
                    for column in range(1, len(header)):
                        if not header[column].isdigit():
                            continue
                        values[int(header[column])] = _num(line[column]) if column < len(line) else 0.0
                    target[name] = values
        finally:
            workbook.close()
    return work, groove
