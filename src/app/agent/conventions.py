"""领域约定单一事实来源。

工具 description、system prompt 基础层与 `get_conventions` 工具都从这里取文本，
避免三处各写一份（改一处即可）。
"""

from __future__ import annotations

from app.core.models.models import CATEGORY_CHOICES, CATEGORY_NAMES, DOCK_MODES
from app.core.pipe_category import PIPE_CATEGORIES, WIDTH_PIPE_TYPES

#: 构件类别枚举（不含空类别）
CATEGORY_ENUM: list[str] = [CATEGORY_NAMES[value] for value in CATEGORY_CHOICES]

#: 原则类型枚举
PRINCIPLE_KINDS: dict[str, str] = {
    "enclosure": "沟槽围护原则",
    "foundation": "地基处理原则",
    "precipitation": "挖填降水原则",
    "width": "面宽原则",
}

#: 开挖土质枚举（挖填降水原则 excvt，v10 起由围护原则移入）
EXCVT_CHOICES: tuple[str, ...] = (
    "Ⅰ、Ⅱ类土",
    "Ⅲ类土",
    "Ⅳ类土",
    "松石",
    "次坚石",
    "普坚石",
    "特坚石",
)

#: 坞塝回填枚举（挖填降水原则的「坞塝回填」下拉；v11 起至管顶以上高度自定义）
DOCK_CHOICES: tuple[str, ...] = DOCK_MODES

#: 降水井型（五个列名）
PRECIPITATION_WELLS: tuple[str, ...] = (
    "湿土排水",
    "轻型井点",
    "喷射井点",
    "大口径井点",
    "深井",
)

#: 面宽原则的六类管材接口（宽度表行）——定义在 core.pipe_category，此处仅转出
#: （前四类是管道行“管材”列的候选；包封埋管 / 箱涵-管廊由构件类别固定取）

CONVENTIONS_TEXT = f"""\
# Section 2.0 领域约定（AI 工具必读）

## 构件与原则
- 构件类别：{'、'.join(CATEGORY_ENUM)}。
- 每个构件按名字引用四类原则：沟槽围护(pe_name)、地基处理(pf_name)、降水(pp_name)、
  面宽(pw_name)。原则名必须来自 list_principles 的结果，禁止编造。
  （多围护/多地基原则引用已取消：每个构件只引用一条围护、一条地基原则。）
- 构件埋深(depth)/数量(amount)/参数值/管材含量都可写算式原文（如 "2.5+0.3"），
  工具按字符串原文接收，另返回 *_value 数值。
- 挖填降水原则的「坞塝回填」（dock_mode，只读派生）= {' / '.join(DOCK_MODES)}；
  存库仍是 dock_l / dock_h / cover50 / cover 四个材质字段 + cover_h（cm，
  管顶以上回填高度：至管顶时用户自定义，0 = 正好至管顶标高，默认 50）。

## 管材与图集（v9）
- 每根管材都有“类别” cat，取值只能是：{' / '.join(PIPE_CATEGORIES)}。
  它是**计算的唯一依据**（面宽表行 / 图集表分流 / 断面图是否画砼基础 / 包封砼扣管位），
  mat（材质文字，如“球墨铸铁管 K9”）只用于显示与规格，不参与计算。
- 三直径：DN（公称直径，名义规格，不参与几何计算）、oD（外径）、iD（内径）。
  管材行只显示 DN；oD / iD / 壁厚在构件参数页编辑，且始终满足 oD = iD + 2t。
  改 oD 时 iD = oD - 2t；改 iD 时 oD = iD + 2t；改壁厚默认联动外径（iD 不动）。
- 面宽匹配：只有直埋构件读类别与公称直径（取第一根管）；包封埋管固定取
  “包封埋管”行，箱涵 / 管廊固定取“箱涵-管廊”行，不看 cat。
- **候选参数列（v10）**：直埋构件的 管道壁厚 / 工作面加宽 / 垫层厚 / 基础厚 来自
  element_atlas_candidate 表的 8 组快照（采用/不采用混凝土基础 × 90/120/150/180，
  含 t；混凝土管 8 组、其他管材 4 组值相同）。参数值按当前围护原则的
  con_found + found_angle 自动选组，**参数值列锁定不可手填**；候选本身是一次性
  快照，用户可改，改完立即自动重匹配。围护原则 / 管材类别变化都会自动重匹配。
  管道外径 / 内径两行是合成行，参数值可手填，候选列固定 “-”。
- 图集事实：06MS201-1 砼管**砼基础表没有 150° 行**（砂基础有），所以
  “采用混凝土基础-150°”的候选为空，匹配时按就近角度跳过空组；金属 / 化学建材
  管材图集的 a / C1 列常为空（候选 None → 参数值空 = 引擎回退自动查表）。
- 管材行不再列壁厚；壁厚在构件参数页「管道壁厚」行（直埋由候选值带出）。
- 包封埋管 / 箱涵 / 管廊 / 顶管 / 牵引管没有候选列，参数值仍由用户自由编辑。
- 管材行数限制：直埋管道 / 顶管 / 牵引管只允许一条管材（不能 add_pipe 也不能
  delete_pipe）；附属构筑物不带管材（不能 add_pipe）。只有包封埋管 / 箱涵 /
  管廊可以增删管材行。
- add_pipe / update_pipe 传 cat 会立即触发重匹配；不传则按 mat 折算。
- resolve_atlas 工具仍可用于核对某个材质 + 管径的图集取值（单位 mm，groove_b 为 m）。

## 单位与格式
- 图集查询（resolve_atlas）返回的 od/id/t/a/c1/c2/workwidth/groove_b 单位是 mm；
  groove_b 例外：已换算为 m。
- 降水措施（v13 起）是行 + 公式构件（与围护做法同构，行可自由增删）：
  每行 {{key, min_depth, component}}，构件参数 A = 间隔 m、B = 侧数，公式
  FA = 座数（默认 `CEILING(count/A,1)*B/count`，每延米）；湿土排水的公式默认
  是引擎提供的 `wet` 变量（= 沟槽深度−1m 断面挖方）。set_precipitation_wells
  仍按旧口径 {{enabled, elevation, gap, sides}} 写：enabled=false 删该井型的行、
  true 没有行就新建（gap/sides 落到参数 A/B）；自定义公式走
  update_component_params 改 FA。
- 构件参数（component_param）值格式 "显示名|表达式"；update_component_params
  按 key 传 {{display, expression}}。
- 面宽原则宽度表：按管径分档（行 {{pipe_type, dn, width, kind}}），dn 为
  管径档下限 mm（首档 0、末档即 +∞）、width 单位 mm，默认按 GB 50268 整表
  预填并压缩成管径范围档，如刚性接口 0~600→400、600~1100→500、
  1100~1600→600、1600 以上→900）；包封埋管 / 箱涵-管廊不分档（原则字段
  encased_width / box_gallery_width，恒按工作面宽方式参与槽底宽推算，无论
  取值方式选哪种）；四类管道按构件管径向百位取整取档；取值方式
  WorkWidth=按工作面宽度表，B=按沟槽宽度表。

## 计算表达式（产品核心规则，改数据前必须理解）
- 每个工程量除数值外还有一条“数值代入”算式；派生量不做预运算
  （槽底宽、换填总厚、弓形占位都写全过程）。
- **记法口径**：几何尺寸全程以 mm 进算式（`Dim.s=3`，`v` 仍是 m）——图集 /
  原则表值原样出现（600 而不是 0.6），用户按 m 录入的埋深等纯数字折叠成
  mm 整数（2.5 → 2500）、录入算式保留原文并 ×1000（2.5+0.3 → (2.5+0.3)*1000）；
  每延米的断面式是纯 mm² 算式，记录时统一追加 `/10^6`（体积）或 `/10^3`
  （面积），末尾乘数量（m 原文）。
- 用户公式（原则 / 库模板按 m 口径编写）保持 m 记法不动：引擎代入的
  height / width / count 已是 m 记法视图，公式里的 `/1000` 等系数照旧；
  含钢量的 `/1000`（kg/m³→t/m³）是系数换算，同样保留。
- 只有直接录入或查表的原始数据与软件常数是单个数字；不要替用户把 mm 值
  预算成 m 小数。
- 中间步骤（steps）逐项为“说明 + 该步算式”，各步拼接恒等于完整算式；
  工具返回的 steps 不得自行改写或拼接。
- `display_expression` 是给人看的主算式（槽底宽 / 计算深度等已提成符号），
  `definitions` 给出每个符号的原始参数代入式与来源；`expression` 仍是完整
  数值算式，复制 Excel / 核算时用它，不要拿定义结果反代回公式。
- 多分项体积量（各分项都带同一 `/10^s*数量` 换算尾）的主算式为合并形态
  `V=(S1+S2-…)/10^s*数量`：分项即断面面积（值为面积式求值，mm²），
  几何分项另带 `geometry`（自槽底深度区间 + 左右缘，m）供界面在断面图上
  高亮，不参与计算。
- 用户录入的算式以原文进表达式，不要替用户预计算后回写。

## 操作约定
- 写操作即时 commit 落盘（自动保存），首次修改自动备份到软件数据目录的 Backup\\（不写工程同级）。
- 禁止编造 id / 原则名：先查询（get_project_tree / list_elements /
  list_principles / list_library_templates）再写。
- 找不到目标时按错误文案里的指引先查询，不要反复重试同一调用。
- 大批量操作前先用只读工具确认范围；写操作在客户端会请求用户确认。
"""
