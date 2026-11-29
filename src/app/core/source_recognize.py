"""来源列文本识别（1.0 ``FormUnit.Paste(string)``「字符串识别」分支的移植）。

从 Excel 等外部表格复制文字粘贴到主表格「来源」列时，按行识别管材 / 管径 /
埋深 / 数量——算法口径与 1.0 逐行一致（``getDN`` / ``getDouble`` /
``getmcElement`` / ``getmcPipe`` / ``getmcE3``），不含任何 AI 参与：

* 行文本含 座 / 只 / 个 / 套 → 附属构筑物；
* 无管径且含 × / * / x / X（或上一行是箱涵的「合并格延续」）→ 箱涵，
  按「净宽×净高」取尺寸（≥ 20 按 mm 折成 m）；
* 含 顶管 / 顶推 / 顶进 → 顶管；含 牵引 / 拖拉 / 定向钻 → 牵引管；
* 其余 → 直埋管道，材质按关键词识别（混凝土 / PE / HDPE / 球墨 / 钢管…），
  行内没有管径与材质关键词时沿用上一行管材（合并格延续）；
* 一行里数字 ≤ 1 个 → 空类别（旧版 mcE0）。

埋深 / 数量摘取（1.0「埋深/数量自动摘取」）：取行内全部数字，直埋剔除管径、
箱涵剔除净宽×净高（×1000 与 mm 数字对账）后，绝对值最大的作数量、最小的作
埋深；识别不出的字段留空。

识别只产出 :class:`RecognizedRow` 数据，写库由
``app.viewmodels.unit_vm.paste_source_rows`` 完成；行间的延续状态（上一行
管材 / 箱涵参数）在 :func:`recognize_rows` 内按 1.0 的口径推进。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.core.calc.engine import _DEFAULT_PARAMS
from app.core.evaluator import format_number
from app.core.models.models import (
    CATEGORY_BOX_CULVERT,
    CATEGORY_BURIED,
    CATEGORY_JACKING,
    CATEGORY_NONE,
    CATEGORY_PULLING,
    CATEGORY_STRUCTURE,
)

#: 1.0 默认管材（``new mcPipe()``：Ⅱ级混凝土管 DN600 含量 1）——识别序列里
#: 第一行之前、以及不认得任何关键词时的「合并格延续」起点
DEFAULT_PIPE = ("Ⅱ级混凝土管", 600, "1")

#: 箱涵默认参数（旧版 ``mcE3.initParam`` = 引擎 ``_DEFAULT_PARAMS`` 的箱涵表；
#: 键为 2.0 参数名、值为显示文本。识别中它充当第一条箱涵行之前的延续起点，
#: 加载时由 :func:`_init_box_defaults` 算出）

#: 埋深摘取的初值（1.0 的 1e16 哨兵：循环跑完仍是它 = 没识别出埋深）
_DEPTH_SENTINEL = 10000000000000000.0

#: 管径识别（1.0 ``getDN``：φ/Φ 先归一成 DN，再找第一个 D 后的第一个数字）
_DN_RE = re.compile(r"D.*?(\d+)", re.IGNORECASE | re.DOTALL)
#: 数字识别（1.0 ``getDouble``：``\d+\.?\d*``，不认负号与科学计数法——原样沿用）
_NUM_RE = re.compile(r"\d+\.?\d*")


def _to_double(text: str) -> float:
    """旧版 ``mscMslns.ToDouble``：解析失败按 0。"""
    try:
        return float(text)
    except (TypeError, ValueError):
        return 0.0


def _init_box_defaults() -> dict[str, str]:
    """箱涵默认参数（引擎默认表 → 显示文本），模块加载时算一次。"""
    return {
        key: format_number(value)
        for key, value in _DEFAULT_PARAMS[CATEGORY_BOX_CULVERT].items()
    }


_BOX_PARAM_DEFAULTS = _init_box_defaults()

#: 净宽 / 净高在 2.0 参数表里的键名（旧版「净宽 m(含内壁厚度)」/「净高 m」拆出单位后）
_BOX_WIDTH_KEY = "净宽(含内壁厚度)"
_BOX_HEIGHT_KEY = "净高"


@dataclass
class RecognizedRow:
    """一行来源文本的识别结果（写库由 paste_source_rows 消费）。

    ``pipe`` 为 (材质, 管径 mm, 含量)——只有直埋 / 顶管 / 牵引管带；
    ``box_params`` 为箱涵全参数（2.0 参数名 → 值文本，含默认的板厚 / 含钢量）——
    只有箱涵带；``depth`` / ``amount`` 是摘取出的原文（识别不出 = 空串）。
    """

    text: str
    category: int
    pipe: tuple[str, int, str] | None = None
    box_params: dict[str, str] | None = None
    depth: str = ""
    amount: str = ""


def parse_dn(text: str) -> str:
    """管径数字文本（1.0 ``getDN``）：φ/Φ 视作 DN，返回第一个 D 后的整数；没有则空串。

    >>> parse_dn("雨水管d400钢筋混凝土管")
    '400'
    >>> parse_dn("φ1000顶管")
    '1000'
    >>> parse_dn("HDPE双壁波纹管DN300")
    '300'
    """
    normalized = text.replace("φ", "DN").replace("Φ", "DN")
    match = _DN_RE.search(normalized)
    return match.group(1) if match else ""


def parse_doubles(text: str) -> list[float]:
    """行内全部数字（1.0 ``getDouble``），按出现顺序。"""
    return [_to_double(match.group(0)) for match in _NUM_RE.finditer(text)]


def _remove_first(values: list[float], target: float) -> None:
    """按值移除首个命中（旧版 ``List<double>.Remove``；没有则不动，不抛错）。"""
    try:
        values.remove(target)
    except ValueError:
        pass


def recognize_pipe_material(text: str, mat: str) -> str:
    """材质关键词识别（1.0 ``getmcPipe`` 的 if 链原样移植）。

    ``mat`` 入参是「合并格延续」的上一行材质：行内没有任何关键词时原样返回。
    分支顺序与 1.0 一致（HDPE 文本同时命中 PE 与 HDPE，后者覆盖前者；
    球墨 / 钢管是 elif 链）。
    """
    if "混凝土" in text or "砼" in text:
        mat = "钢筋混凝土Ⅱ级管"
        if "一级" in text or "Ⅰ" in text:
            mat = "钢筋混凝土Ⅰ级管"
        if "三级" in text or "Ⅲ" in text:
            mat = "钢筋混凝土Ⅲ级管"
    if "PE" in text or "pe" in text:
        mat = "聚氯乙烯(PE)双壁波纹管"
        if "缠绕" in text:
            mat = "聚氯乙烯(PE)缠绕结构壁管 A型"
            if "B" in text:
                mat = "聚氯乙烯(PE)缠绕结构壁管 B型"
        if "波纹" in text:
            mat = "聚氯乙烯(PE)双壁波纹管"
    if "HDPE" in text or "hdpe" in text:
        mat = "HDPE承插式双壁缠绕管"
        if "缠绕" in text:
            mat = "HDPE承插式双壁缠绕管"
        if "波纹" in text:
            mat = "HDPE双壁波纹管"
    if "球墨" in text or "球铁" in text or "铸铁" in text:
        level = " K9"
        if "K8" in text or "k8" in text:
            level = " K8"
        if "K10" in text or "k10" in text:
            level = " K10"
        mat = "球墨铸铁管" + level
    elif "钢管" in text:
        if "焊接" in text:
            mat = "焊接钢管1.0Mpa"
            if "1.6Mpa" in text or "1.6mpa" in text:
                mat = "焊接钢管1.6Mpa"
        elif "无缝" in text:
            mat = "无缝钢管"
        else:
            mat = "给水钢管"
    return mat


def _recognize_pipe(
    text: str, dn_text: str, default_pipe: tuple[str, int, str]
) -> tuple[str, int, str]:
    """管道识别（1.0 ``getmcPipe``）：无管径沿用上一行管径，材质按关键词。"""
    mat, dn, content = default_pipe
    if dn_text:
        dn = int(_to_double(dn_text))
    return (recognize_pipe_material(text, mat), dn, content)


def _recognize_box_params(
    text: str, default_params: dict[str, str] | None
) -> dict[str, str]:
    """箱涵参数（1.0 ``getmcE3``）：默认表或上一行参数做底，按「净宽×净高」覆盖。

    尺寸 < 20 按 m 直取、否则按 mm 折算（1.0 同款阈值）；跨列文本按制表符
    分段后取第一段含「×」的；段里数字不足两个时保持底值（1.0 会越界，这里
    只做防御）。
    """
    params = dict(default_params) if default_params is not None else dict(_BOX_PARAM_DEFAULTS)
    normalized = text.replace("*", "×").replace("x", "×").replace("X", "×")
    for segment in normalized.split("\t"):
        if "×" not in segment:
            continue
        numbers = parse_doubles(segment)
        if len(numbers) >= 2:
            width, height = numbers[0], numbers[1]
            params[_BOX_WIDTH_KEY] = format_number(width / 1000.0 if width >= 20 else width)
            params[_BOX_HEIGHT_KEY] = format_number(height / 1000.0 if height >= 20 else height)
        break
    return params


def _classify(
    text: str,
    dn_text: str,
    default_pipe: tuple[str, int, str],
    default_box: dict[str, str] | None,
) -> tuple[int, tuple[str, int, str] | None, dict[str, str] | None]:
    """类别判定（1.0 ``getmcElement`` 的分支顺序原样移植）。"""
    if "座" in text or "只" in text or "个" in text or "套" in text:
        return CATEGORY_STRUCTURE, None, None
    if dn_text == "" and (
        "×" in text or "*" in text or "x" in text or "X" in text or default_box is not None
    ):
        return CATEGORY_BOX_CULVERT, None, _recognize_box_params(text, default_box)
    if "顶管" in text or "顶推" in text or "顶进" in text:
        return CATEGORY_JACKING, _recognize_pipe(text, dn_text, default_pipe), None
    if "牵引" in text or "拖拉" in text or "定向钻" in text:
        return CATEGORY_PULLING, _recognize_pipe(text, dn_text, default_pipe), None
    return CATEGORY_BURIED, _recognize_pipe(text, dn_text, default_pipe), None


def _extract_depth_amount(
    text: str, dn_text: str, category: int, box_params: dict[str, str] | None
) -> tuple[str, str]:
    """埋深 / 数量摘取（1.0「埋深/数量自动摘取」原样移植）。

    剔除管径（直埋）或净宽×净高的 mm 对账值（箱涵）后，绝对值最大的作数量、
    最小的作埋深；与管径相等的数字一律跳过（顶管 / 牵引管靠这一步剔管径；
    空管径按 0 对账，顺带剔掉裸 0）。识别不出返回空串。
    """
    numbers = parse_doubles(text)
    if category == CATEGORY_BURIED:
        _remove_first(numbers, _to_double(dn_text))
    elif category == CATEGORY_BOX_CULVERT and box_params is not None:
        _remove_first(numbers, _to_double(box_params.get(_BOX_WIDTH_KEY, "")) * 1000.0)
        _remove_first(numbers, _to_double(box_params.get(_BOX_HEIGHT_KEY, "")) * 1000.0)
    dn_value = _to_double(dn_text)
    amount = 0.0
    depth = _DEPTH_SENTINEL
    for value in numbers:
        if value == dn_value:
            continue
        if abs(value) > abs(amount):
            amount = value
        if abs(value) < abs(depth):
            depth = value
    amount_text = "" if amount == 0 else format_number(amount)
    depth_text = "" if depth == _DEPTH_SENTINEL else format_number(depth)
    return depth_text, amount_text


def _recognize_line(
    line: str,
    default_pipe: tuple[str, int, str],
    default_box: dict[str, str] | None,
) -> RecognizedRow:
    """识别一行（1.0 主循环体）：数字 ≤ 1 个按空类别，其余走类别判定 + 摘取。"""
    dn_text = parse_dn(line)
    numbers = parse_doubles(line)
    if len(numbers) <= 1:
        category, pipe, box_params = CATEGORY_NONE, None, None
    else:
        category, pipe, box_params = _classify(line, dn_text, default_pipe, default_box)
    depth, amount = _extract_depth_amount(line, dn_text, category, box_params)
    return RecognizedRow(
        text=line,
        category=category,
        pipe=pipe,
        box_params=box_params,
        depth=depth,
        amount=amount,
    )


def recognize_rows(text: str) -> list[RecognizedRow]:
    """整段剪贴板文本按行识别（1.0 ``Paste(string)``）。

    与 1.0 一致：末尾若带一个空行则去掉（Excel 复制恒带行尾换行）。行分隔
    ``\\r\\n`` / ``\\n`` 都认——Excel 写入 Windows 剪贴板的是 CRLF，但 Qt 读
    剪贴板文本时会归一化成 LF（1.0 的 WinForms 拿到的是原始 CRLF，所以当年
    只需拆 ``\\r\\n``）；代价是单元格内换行（Excel 用 LF）无法再与行分隔区
    分，一并按行拆。「合并格延续」状态按行推进：管道行更新延续管材，箱涵
    行更新延续参数，其余行不动。
    """
    text = text.replace("\r\n", "\n")
    if text.endswith("\n"):
        text = text[:-1]
    lines = text.split("\n")
    rows: list[RecognizedRow] = []
    default_pipe = DEFAULT_PIPE
    default_box: dict[str, str] | None = None
    for line in lines:
        row = _recognize_line(line, default_pipe, default_box)
        rows.append(row)
        if row.pipe is not None:
            default_pipe = row.pipe
        if row.box_params is not None:
            default_box = dict(row.box_params)
    return rows
