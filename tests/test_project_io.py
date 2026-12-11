"""工程文件读写测试（M2 验收标准）。

覆盖：新建 → 录入 → 关闭 → 重开数据完整、双开被拒、锁文件、自动备份、结构版本校验。
所有用例都在 tmp_path 下建工程，不碰用户目录里的任何真实文件。
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from app.core.version import APP_VERSION, SCHEMA_VERSION
from app.core.models import base as orm
from app.core.models.models import BasicInfo, Element, Pipe, Segment, Unit
from app.core.paths import app_data_dir
from app.services import project_io, stn_format
from app.services.project_io import (
    NewProjectSpec,
    ProjectLockedError,
    ProjectLockWriteError,
    ProjectIoError,
    backup_dir,
    lock_path,
)
from app.viewmodels import unit_vm


def _make_project(tmp_path: Path, name: str = "测试工程") -> Path:
    spec = NewProjectSpec(
        path=tmp_path / f"{name}.stn2",
        project_name=name,
        project_index="T-001",
        author="测试员",
        segment_names=["第一标段", "第二标段"],
        unit_names=["雨水工程", "污水工程"],
        enclosure_name="默认围护原则",
        foundation_name="默认地基原则",
    )
    return project_io.new_project(spec)


# --------------------------------------------------------------------------- #
# 新建 / 打开 / 数据完整
# --------------------------------------------------------------------------- #
def test_new_project_structure(tmp_path: Path) -> None:
    path = _make_project(tmp_path)

    assert path.exists()
    assert project_io.is_open()
    assert project_io.current_path() == path
    assert lock_path(path).exists()

    info = project_io.basic_info()
    assert info is not None
    assert (info.project_name, info.project_index, info.author) == ("测试工程", "T-001", "测试员")
    assert info.atlas_name == "06MS201-1"

    segments = project_io.segments()
    assert [segment.name for segment in segments] == ["第一标段", "第二标段"]
    assert [unit.name for unit in project_io.units(segments[0].id)] == ["雨水工程", "污水工程"]

    assert project_io.enclosure_names() == ["默认围护原则"]
    assert project_io.foundation_names() == ["默认地基原则"]

    meta = orm.read_meta()
    assert meta["schema_version"] == str(SCHEMA_VERSION)
    assert meta["app_version"]
    assert meta["created_at"] and meta["updated_at"]


def test_reopen_keeps_everything(tmp_path: Path) -> None:
    path = _make_project(tmp_path)
    unit = project_io.units(project_io.segments()[0].id)[0]

    element = unit_vm.create_element(unit.id, category=1, name="污水管 D600")
    assert element is not None
    unit_vm.update_element(element.id, depth="2.5+0.3", amount="100")
    unit_vm.create_pipe(element.id, mat="HDPE", dn=600, content="1")
    unit_vm.create_param(element.id, key="含钢量", value="35")

    project_io.close_project()
    assert not project_io.is_open()
    assert not lock_path(path).exists()

    project_io.open_project(path)
    rows = unit_vm.element_rows(unit.id)
    assert len(rows) == 1
    row = rows[0]
    assert row.name == "污水管 D600"
    assert row.depth == "2.5+0.3"  # 存字符串原文
    assert row.depth_value == pytest.approx(2.8)  # 运行时求值
    assert row.amount_value == pytest.approx(100.0)
    assert row.unit == "m"
    assert row.pe_name == "默认围护原则"
    assert row.pf_name == "默认地基原则"

    pipes = unit_vm.pipe_rows(element.id)
    assert [(pipe.mat, pipe.dn, pipe.content) for pipe in pipes] == [("HDPE", 600, "1")]
    params = unit_vm.param_rows(element.id)
    # 直埋构件带外径 / 内径 + 四行图集参数；有管材后参数值由候选自动匹配
    # 写入（HDPE 图集表没有 a / C1 列 → 两行为空 = 引擎回退自动），重开后保持一致
    assert [(param.key, param.unit) for param in params] == [
        ("管道外径", "mm"),
        ("管道内径", "mm"),
        ("管道壁厚", "mm"),
        ("工作面加宽", "mm"),
        ("垫层厚", "mm"),
        ("基础厚", "mm"),
        ("含钢量", ""),
    ]
    assert params[0].value == "620"  # HDPE DN600：iD 600 + 2×10
    assert params[1].value == "600"
    assert params[2].value == "10"  # HDPE DN600 120° 图集壁厚
    assert params[3].value == "" and params[4].value == ""
    assert params[5].value == "155"
    assert params[6].value == "35"


def test_commit_is_autosave(tmp_path: Path) -> None:
    """每次修改都 commit 落盘：工程文件（.stn2 JSON）里应能读到最新数据。"""
    path = _make_project(tmp_path)
    unit = project_io.units(project_io.segments()[0].id)[0]
    unit_vm.create_element(unit.id, name="落盘检查")

    data = stn_format.load_stn(path).data
    elements = data["segments"][0]["units"][0]["elements"]
    assert [item["name"] for item in elements] == ["落盘检查"]


def test_cascade_delete(tmp_path: Path) -> None:
    _make_project(tmp_path)
    segment = project_io.segments()[0]
    unit = project_io.units(segment.id)[0]
    element = unit_vm.create_element(unit.id, name="将被级联删除")
    assert element is not None
    unit_vm.create_pipe(element.id)

    session = orm.session()
    session.delete(session.get(Unit, unit.id))
    project_io.commit()

    session = orm.session()
    assert session.query(Element).count() == 0
    assert session.query(Pipe).count() == 0


# --------------------------------------------------------------------------- #
# 文件锁
# --------------------------------------------------------------------------- #
def test_double_open_rejected(tmp_path: Path) -> None:
    """另一个活着的进程持有锁时拒绝打开（M2 验收标准）。"""
    path = _make_project(tmp_path)
    project_io.close_project()

    holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        lock_path(path).write_text(
            json.dumps({"pid": holder.pid, "opened_at": "2026-09-21T10:00:00"}),
            encoding="utf-8",
        )
        with pytest.raises(ProjectLockedError):
            project_io.open_project(path)
    finally:
        holder.terminate()
        holder.wait(timeout=10)


def test_stale_lock_taken_over(tmp_path: Path) -> None:
    """上次崩溃留下的锁（进程已不存在）应被自动接管。"""
    path = _make_project(tmp_path)
    project_io.close_project()
    lock_path(path).write_text(
        json.dumps({"pid": 999_999_999, "opened_at": "2020-01-01T00:00:00"}),
        encoding="utf-8",
    )

    project_io.open_project(path)
    assert project_io.is_open()
    data = json.loads(lock_path(path).read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()


def test_release_lock_keeps_others_lock(tmp_path: Path) -> None:
    path = _make_project(tmp_path)
    project_io.close_project()
    lock_path(path).write_text(json.dumps({"pid": 999_999_999}), encoding="utf-8")
    project_io.release_lock(path)
    assert lock_path(path).exists()


def test_lock_is_office_style_owner_file_and_hidden_on_windows(tmp_path: Path) -> None:
    """锁文件用 Office 同款 ``~$工程文件.stn2``；Windows 上设为隐藏。"""
    path = _make_project(tmp_path)
    lock = lock_path(path)

    assert lock.name == f"~${path.name}"
    assert lock.exists()
    if os.name == "nt":
        import ctypes

        attributes = ctypes.windll.kernel32.GetFileAttributesW(str(lock))
        assert attributes & 0x2  # FILE_ATTRIBUTE_HIDDEN


def test_lock_records_owner_identity(tmp_path: Path) -> None:
    """锁里要能看出是谁、在哪台电脑、哪个进程打开的。"""
    path = _make_project(tmp_path)
    data = json.loads(lock_path(path).read_text(encoding="utf-8"))

    assert data["pid"] == os.getpid()
    assert data["hostname"] == socket.gethostname()
    assert data["username"]
    assert data["opened_at"]
    assert data["app_version"] == APP_VERSION


def test_lock_from_other_host_is_respected(tmp_path: Path) -> None:
    """异机锁不能只看本机 PID：即使 PID 在本机不存在，也视为仍被占用。"""
    path = _make_project(tmp_path)
    project_io.close_project()
    lock_path(path).write_text(
        json.dumps(
            {
                "pid": 999_999_999,
                "hostname": "另一台电脑",
                "username": "张三",
                "opened_at": "2026-11-19T10:00:00",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ProjectLockedError) as excinfo:
        project_io.open_project(path)
    message = str(excinfo.value)
    assert "张三" in message
    assert "另一台电脑" in message


def test_new_project_does_not_overwrite_locked_file(tmp_path: Path) -> None:
    """新建工程指向别人正打开的工程时，必须先报错，不能先把文件覆盖掉。"""
    path = _make_project(tmp_path)
    project_io.close_project()
    before = path.read_bytes()
    lock_path(path).write_text(
        json.dumps({"pid": 1, "hostname": "另一台电脑"}, ensure_ascii=False),
        encoding="utf-8",
    )

    with pytest.raises(ProjectLockedError):
        project_io.new_project(NewProjectSpec(path=path, unit_names=["雨水工程"]))

    assert not project_io.is_open()
    assert path.read_bytes() == before


def test_lock_write_failure_keeps_current_project_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """锁写不进去（只读目录等）→ 明确报错，且当前已打开的工程不受影响。"""
    first = _make_project(tmp_path, name="甲工程")
    project_io.close_project()
    second = _make_project(tmp_path, name="乙工程")

    def deny_write(lock: Path, payload: dict) -> None:
        raise PermissionError("拒绝访问")

    monkeypatch.setattr(project_io, "_write_lock", deny_write)

    with pytest.raises(ProjectLockWriteError) as excinfo:
        project_io.open_project(first)

    assert "锁文件" in str(excinfo.value)
    assert project_io.is_open()
    assert project_io.current_path() == second
    assert lock_path(second).exists()
    assert not lock_path(first).exists()


# --------------------------------------------------------------------------- #
# 备份
# --------------------------------------------------------------------------- #
def test_backup_on_first_change_and_on_save(tmp_path: Path) -> None:
    path = _make_project(tmp_path)
    folder = backup_dir(path)
    unit = project_io.units(project_io.segments()[0].id)[0]

    assert not list(folder.glob("*.stn2"))

    unit_vm.create_element(unit.id, name="第一次修改")  # 本次打开后的首次修改 → 备份 1 份
    first = list(folder.glob("*.stn2"))
    assert len(first) == 1
    assert first[0].name.startswith(f"{path.stem}_")

    unit_vm.create_element(unit.id, name="第二次修改")  # 不再重复备份
    assert len(list(folder.glob("*.stn2"))) == 1

    project_io.save()  # 显式保存 → 再备份一份
    assert len(list(folder.glob("*.stn2"))) == 2


def test_backup_goes_to_app_data_dir_not_project_dir(tmp_path: Path) -> None:
    """回归：保存后工程目录不能再凭空出现 Backup 文件夹（测试反馈的问题）。"""
    path = _make_project(tmp_path)
    unit = project_io.units(project_io.segments()[0].id)[0]
    unit_vm.create_element(unit.id, name="首次修改")

    assert not (tmp_path / "Backup").exists()
    folder = backup_dir(path)
    assert folder.parent == app_data_dir() / "Backup"
    assert len(list(folder.glob("*.stn2"))) == 1


def test_backup_folders_are_keyed_by_project_path(tmp_path: Path) -> None:
    """不同目录下的同名工程各用各的备份目录，互不覆盖、互不清理。"""
    first = backup_dir(tmp_path / "甲" / "同名工程.stn2")
    second = backup_dir(tmp_path / "乙" / "同名工程.stn2")

    assert first != second
    assert first.parent == second.parent == app_data_dir() / "Backup"


def test_backup_keeps_only_n(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(project_io, "BACKUP_KEEP", 3)
    path = _make_project(tmp_path)
    folder = backup_dir(path)

    for index in range(5):
        project_io.create_backup()
        # 文件名带秒级时间戳，避免同名覆盖影响计数
        target = sorted(folder.glob("*.stn2"))[-1]
        target.rename(folder / f"{path.stem}_250101_00000{index}{path.suffix}")

    remaining = sorted(folder.glob("*.stn2"))
    assert len(remaining) == 3
    assert [item.name for item in remaining] == [
        f"{path.stem}_250101_000002{path.suffix}",
        f"{path.stem}_250101_000003{path.suffix}",
        f"{path.stem}_250101_000004{path.suffix}",
    ]


def test_backup_content_is_readable_project(tmp_path: Path) -> None:
    path = _make_project(tmp_path)
    unit = project_io.units(project_io.segments()[0].id)[0]
    unit_vm.create_element(unit.id, name="备份内容")
    backup = sorted(backup_dir(path).glob("*.stn2"))[0]

    project_io.close_project()
    project_io.open_project(backup)
    assert project_io.project_name() == "测试工程"
    assert unit_vm.element_rows(unit.id)[0].name == "备份内容"


# --------------------------------------------------------------------------- #
# 另存为 / 结构版本
# --------------------------------------------------------------------------- #
def test_save_as_moves_lock_and_keeps_data(tmp_path: Path) -> None:
    path = _make_project(tmp_path)
    unit = project_io.units(project_io.segments()[0].id)[0]
    unit_vm.create_element(unit.id, name="另存前")

    target = tmp_path / "另存为" / "副本.stn2"
    saved = project_io.save_as(target)

    assert saved == target
    assert target.exists()
    assert path.exists()  # 原文件保留
    assert project_io.current_path() == target
    assert not lock_path(path).exists()
    assert lock_path(target).exists()
    assert unit_vm.element_rows(unit.id)[0].name == "另存前"

    project_io.close_project()
    project_io.open_project(target)
    assert unit_vm.element_rows(unit.id)[0].name == "另存前"


def test_stn_header_is_1_0_compatible(tmp_path: Path) -> None:
    """文件头沿用 1.0 格式：老软件误打开时能读出高版本号并提醒，而不是崩溃。"""
    path = _make_project(tmp_path)
    project_io.close_project()

    import xml.etree.ElementTree as ET

    from app.core.version import STN_FILE_VERSION, STN_HEADER_VERSION

    root = ET.parse(path).getroot()
    assert root.tag == "Root"
    # 1.0 的 mcDataCarrier 用 System.Version 解析 Assembly/Version → 必须纯数字
    assert root.find("Assembly/Version").text == STN_HEADER_VERSION
    assert STN_HEADER_VERSION.replace(".", "").isdigit()
    # 1.0 的 mcBasicInfo 构造函数对 ProjectName / ProjectIndex 不判空 → 必须存在
    info = root.find("mcBasicInfo")
    assert info is not None
    assert info.find("ProjectName").text == "测试工程"
    assert info.find("ProjectIndex").text == "T-001"
    # 1.0 只认 mcPcpEnclosure / mcSegment 等元素，Section2 会被它忽略
    assert root.find("Section2") is not None
    # 数据体是 JSON
    data = json.loads(root.find("Section2").text)
    assert data["format"] == "Section2"
    assert data["file_version"] == STN_FILE_VERSION
    assert data["basic_info"]["project_name"] == "测试工程"


def test_json_body_survives_cdata_breakers(tmp_path: Path) -> None:
    """参数值里出现 CDATA 终止序列 `]]>` 也能完整往返（信封保持合法 XML）。"""
    path = _make_project(tmp_path)
    unit = project_io.units(project_io.segments()[0].id)[0]
    element = unit_vm.create_element(unit.id, name="特殊字符")
    unit_vm.create_param(element.id, key="备注", value="含]]>的值")
    project_io.commit()
    project_io.close_project()

    import xml.etree.ElementTree as ET

    root = ET.parse(path).getroot()  # 整个文件仍是合法 XML
    project_io.open_project(path)
    params = unit_vm.param_rows(element.id)
    assert any(param.key == "备注" and param.value == "含]]>的值" for param in params)


def test_schema_too_new_is_rejected(tmp_path: Path) -> None:
    """文件由更新版本的程序保存（file_version 更高）→ 拒绝打开。"""
    path = _make_project(tmp_path)
    project_io.close_project()

    data = stn_format.load_stn(path).data
    data["file_version"] = 99
    stn_format.write_stn(path, data)

    with pytest.raises(orm.SchemaTooNewError):
        project_io.open_project(path)
    assert not project_io.is_open()


def test_file_version_older_is_upgraded(tmp_path: Path) -> None:
    """file_version 更低的文件（早期发布版结构）接受并就地升级，打开时给出提示。

    v1 文件可能带多原则引用（该功能已取消），stn_codec 按主原则降级读取，
    提示文案经 last_migration_notice 交给界面弹出。
    """
    path = _make_project(tmp_path)
    project_io.close_project()

    data = stn_format.load_stn(path).data
    data["file_version"] = 0
    stn_format.write_stn(path, data)

    project_io.open_project(path)
    try:
        assert project_io.is_open()
        assert "旧结构" in project_io.last_migration_notice()
        assert "多围护" in project_io.last_migration_notice()
    finally:
        project_io.close_project()


def test_file_version_2_notice_is_structure_upgrade_only(tmp_path: Path) -> None:
    """v2 文件（2.0 内测版 alpha.2 保存）打开：提示结构升级，不再提多原则降级。

    结构版本与程序版本不是一回事：v2 起已没有多围护/多地基引用，把 v1 的
    “按主原则降级”文案弹给 v2 文件，会让人误以为打开的是 1.0 文件。
    """
    path = _make_project(tmp_path)
    project_io.close_project()

    data = stn_format.load_stn(path).data
    data["file_version"] = 2
    data["app_version"] = "2.0.0-alpha.2"
    stn_format.write_stn(path, data)

    project_io.open_project(path)
    try:
        notice = project_io.last_migration_notice()
        assert "file_version 2" in notice
        assert "2.0.0-alpha.2" in notice  # 说清是哪个 2.0 版本保存的
        assert "多围护" not in notice  # v2 没有多原则，不该再提
        assert "面宽" in notice  # v4 的结构变化
        assert "降水" in notice  # v5 的结构变化
        assert project_io.last_migration_title() == "项目文件结构已升级"
    finally:
        project_io.close_project()


def test_current_version_has_no_notice(tmp_path: Path) -> None:
    """当前结构版本的文件：不弹提示，标题也为空。"""
    path = _make_project(tmp_path)
    project_io.close_project()

    project_io.open_project(path)
    try:
        assert project_io.last_migration_notice() == ""
        assert project_io.last_migration_title() == ""
    finally:
        project_io.close_project()


def test_precipitation_measures_upgrade_from_well_columns(tmp_path: Path) -> None:
    """v4 及更早的 .stn：降水是五个固定列（"深度|间隔|侧数"）→ 措施行 + 默认公式。

    v13 起措施是行 + 公式构件；旧文件打开时按默认公式转换，勾选状态与间隔 /
    侧数（参数 A / B）沿用旧值。
    """
    path = _make_project(tmp_path)
    project_io.close_project()

    data = stn_format.load_stn(path).data
    item = data["principles"]["precipitations"][0]
    item.pop("measures", None)
    item.update(
        {
            "wet_soil": "2|0|0",
            "light_well": "-1|2.5|3",
            "jet_well": "6|2.5|2",
            "big_well": "10|10|2",
            "deep_well": "12|18|2",
        }
    )
    data["file_version"] = 4
    stn_format.write_stn(path, data)

    project_io.open_project(path)
    try:
        precipitation = project_io.precipitations()[0]
        measures = {measure.key: measure for measure in precipitation.measures_sorted()}
        # 行即选用：旧版未选用的 light_well 不建行
        assert list(measures) == ["wet_soil", "jet_well", "big_well", "deep_well"]
        assert measures["wet_soil"].min_depth == 2.0
        assert measures["deep_well"].min_depth == 12.0

        from app.core.calc.engine import load_params
        from app.services.precipitation import well_strings

        params = load_params(measures["deep_well"].component)
        assert params["A"] == ("间隔 m", "18")
        assert params["B"] == ("侧数", "2")
        assert params["FA"][1] == "CEILING(count/A,1)*B/count"
        assert well_strings(precipitation)["deep_well"] == "12|18|2"
    finally:
        project_io.close_project()


def test_precipitation_measure_formula_roundtrip(tmp_path: Path) -> None:
    """措施行 + 公式构件的参数 / 公式随 .stn 往返（用户自定义公式不丢）。"""
    path = _make_project(tmp_path)
    precipitation = project_io.precipitations()[0]
    from app.services.precipitation import materialize_component

    measure = precipitation.measure_of("light_well")
    measure.min_depth = 2.5
    for row in materialize_component(measure).params:
        if row.key == "A":
            row.value = "间隔 m|3"
        elif row.key == "FA":
            row.value = "降水|轻型井点|根|CEILING(count/A,1)*B/count*2"
    project_io.commit()
    project_io.close_project()

    project_io.open_project(path)
    try:
        measure = project_io.precipitations()[0].measure_of("light_well")
        assert measure is not None and measure.min_depth == 2.5
        params = {row.key: row.value for row in measure.component.params}
        assert params["A"] == "间隔 m|3"
        assert params["B"] == "侧数|2"
        assert params["FA"] == "降水|轻型井点|根|CEILING(count/A,1)*B/count*2"
        assert measure.component.name == "轻型井点"
    finally:
        project_io.close_project()


def test_not_a_project_file_is_rejected(tmp_path: Path) -> None:
    bogus = tmp_path / "随便一个文件.stn"
    bogus.write_text(
        '<?xml version="1.0" encoding="utf-8"?><Root><Other>既不是 2.0 格式'
        "（没有 Assembly 头与 JSON 体），也不构成 1.0 工程（没有可识别内容）</Other></Root>",
        encoding="utf-8",
    )

    with pytest.raises(orm.NotAProjectFileError):
        project_io.open_project(bogus)
    assert not project_io.is_open()

    # 伪装成 .stn 的 SQLite 库（旧 stn2 时代的文件）也不是有效 1.0 工程文件
    import sqlite3

    fake = tmp_path / "旧版库.stn"
    connection = sqlite3.connect(fake)
    connection.execute("CREATE TABLE other (id INTEGER)")
    connection.commit()
    connection.close()

    with pytest.raises(orm.NotAProjectFileError):
        project_io.open_project(fake)
    assert not project_io.is_open()


def test_open_legacy_file_converts_to_transient(tmp_path: Path) -> None:
    """打开 1.0 旧文件（brackets 同款）：自动转译成临时工程，原文件只备份、不覆盖。

    * 工程处于"尚未保存"的临时状态（首次保存走另存为，绝不动原文件）；
    * 原文件字节不变，且备份到软件数据目录的 migration_backup；
    * last_migration_notice 给出界面要弹的转译 + 备份提示。
    """
    import shutil

    from app.core.paths import app_data_dir

    sample = next(iter(sorted((Path(__file__).parent / "fixtures" / "legacy").glob("*.stn"))))
    legacy = tmp_path / "转译源工程.stn"
    shutil.copy2(sample, legacy)
    before = legacy.read_bytes()

    opened = project_io.open_project(legacy)

    assert opened is None  # 转译结果在临时工作库里，没有文件路径
    assert project_io.is_open()
    assert project_io.is_transient()
    assert project_io.current_path() is None
    assert not lock_path(legacy).exists()  # 旧文件不是我们的工程文件，不加锁
    assert legacy.read_bytes() == before  # 原文件未被修改
    assert project_io.segments()  # 转译数据可读

    backup_dir = app_data_dir() / "migration_backup"
    backups = list(backup_dir.glob("转译源工程_v*.stn"))
    assert len(backups) == 1
    notice = project_io.last_migration_notice()
    assert "转译" in notice
    assert str(backups[0]) in notice
    assert "另存为" in notice
    assert project_io.last_migration_title() == "已转译旧版项目"

    # 未保存状态下首次保存 → 另存为新路径，数据完整；原 1.0 文件依旧未动
    target = tmp_path / "转译后保存.stn2"
    project_io.save_as(target)
    assert project_io.current_path() == target
    project_io.close_project()
    assert legacy.read_bytes() == before
    project_io.open_project(target)
    try:
        assert project_io.project_name()
        assert project_io.segments()
    finally:
        project_io.close_project()


def test_migration_notice_resets_on_next_open(tmp_path: Path) -> None:
    """转译提示只在本次打开有效：再打开普通 2.0 工程后清空。"""
    import shutil

    sample = next(iter(sorted((Path(__file__).parent / "fixtures" / "legacy").glob("*.stn"))))
    legacy = tmp_path / "提示重置工程.stn"
    shutil.copy2(sample, legacy)
    project_io.open_project(legacy)
    assert project_io.last_migration_notice()

    project_io.close_project()
    _make_project(tmp_path)
    assert project_io.last_migration_notice() == ""


def test_garbage_file_is_rejected(tmp_path: Path) -> None:
    """把普通文本改名成 .stn 也要给出明确提示，不能抛底层数据库异常。"""
    bogus = tmp_path / "伪装成工程.txt.stn"
    bogus.write_text("这不是一个 SQLite 库", encoding="utf-8")

    with pytest.raises(orm.NotAProjectFileError):
        project_io.open_project(bogus)
    assert not project_io.is_open()
    assert not lock_path(bogus).exists()  # 失败的打开要释放锁


def test_open_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ProjectIoError):
        project_io.open_project(tmp_path / "不存在.stn")


def test_new_project_and_save_as_force_stn2(tmp_path: Path) -> None:
    """2.0 新建 / 另存为只写 .stn2：用户输入 .stn 也自动改成 .stn2。"""
    requested = tmp_path / "输入了旧后缀.stn"
    created = project_io.new_project(
        NewProjectSpec(path=requested, unit_names=["雨水工程"])
    )

    assert created == tmp_path / "输入了旧后缀.stn2"
    assert created is not None and created.exists()
    assert not requested.exists()  # 绝不能把 2.0 内容写成 .stn

    saved = project_io.save_as(tmp_path / "另存也写旧后缀.stn")
    assert saved == tmp_path / "另存也写旧后缀.stn2"
    assert saved.exists()
    assert project_io.current_path() == saved


def test_open_stn_with_2_0_content_is_rejected(tmp_path: Path) -> None:
    """内测阶段用 .stn 保存的 2.0 文件不再兼容：按 .stn = 1.0 的规则拒绝。

    1.0 迁移器会把没有旧节点的 2.0 XML 读成空工程；这里必须在进入迁移器前
    拦住，避免静默丢数据。
    """
    source = _make_project(tmp_path)
    project_io.close_project()
    legacy_suffix = tmp_path / "内测版工程.stn"
    legacy_suffix.write_bytes(source.read_bytes())

    with pytest.raises(ProjectIoError) as excinfo:
        project_io.open_project(legacy_suffix)

    message = str(excinfo.value)
    assert ".stn" in message
    assert "不再兼容" in message
    assert not project_io.is_open()


def test_open_stn2_with_legacy_content_is_rejected(tmp_path: Path) -> None:
    """后缀是 .stn2 但内容其实是 1.0：提示改回 .stn，不按 2.0 硬解析。"""
    import shutil

    sample = next(iter(sorted((Path(__file__).parent / "fixtures" / "legacy").glob("*.stn"))))
    wrong_suffix = tmp_path / "旧版改了后缀.stn2"
    shutil.copy2(sample, wrong_suffix)

    with pytest.raises(ProjectIoError) as excinfo:
        project_io.open_project(wrong_suffix)

    assert "改为 .stn" in str(excinfo.value)
    assert not project_io.is_open()


def test_new_project_overwrites_existing(tmp_path: Path) -> None:
    path = _make_project(tmp_path)
    project_io.close_project()
    again = _make_project(tmp_path)
    assert again == path
    assert project_io.segments()[0].name == "第一标段"
    assert orm.session().query(BasicInfo).count() == 1
    assert orm.session().query(Segment).count() == 2


# --------------------------------------------------------------------------- #
# 临时工程（新建不选路径，首次保存时才定位置，与 Quotor 一致）
# --------------------------------------------------------------------------- #
def test_transient_new_project_has_no_path(tmp_path: Path) -> None:
    spec = NewProjectSpec(project_name="临时工程", unit_names=["雨水工程"])
    project_io.new_project(spec)

    assert project_io.is_open()
    assert project_io.is_transient()
    assert project_io.current_path() is None  # 没有正式文件，标题栏/最近列表不能拿到路径
    assert project_io.project_name() == "临时工程"
    # 数据本身完整可用
    assert [u.name for u in project_io.units(project_io.segments()[0].id)] == ["雨水工程"]
    assert project_io.enclosure_names() == ["默认围护原则"]


def test_transient_save_requires_path_first(tmp_path: Path) -> None:
    spec = NewProjectSpec(project_name="临时工程")
    project_io.new_project(spec)

    with pytest.raises(ProjectIoError):
        project_io.save()  # 界面层引导用户走另存为；直接 save 必须报错而不是写丢


def test_transient_first_save_promotes_to_real_file(tmp_path: Path) -> None:
    spec = NewProjectSpec(project_name="首次保存")
    project_io.new_project(spec)
    temp_path = orm.working_path()
    assert temp_path is not None and temp_path.exists()

    target = tmp_path / "首次保存.stn2"
    saved = project_io.save_as(target)

    assert saved == target
    assert target.exists()
    assert not project_io.is_transient()
    assert project_io.current_path() == target
    assert lock_path(target).exists()  # 首次保存后才有文件锁
    assert temp_path.exists()  # 工作库继续使用（另存为只写文件，不重开库）
    # 保存后的工程数据完整
    assert project_io.project_name() == "首次保存"


def test_transient_close_discards_temp_database(tmp_path: Path) -> None:
    spec = NewProjectSpec(project_name="关闭即弃")
    project_io.new_project(spec)
    temp_path = orm.working_path()

    project_io.close_project()

    assert not project_io.is_open()
    assert temp_path is not None and not temp_path.exists()  # 临时库不残留
    assert project_io.current_path() is None


def test_transient_switching_to_open_keeps_data(tmp_path: Path) -> None:
    spec = NewProjectSpec(project_name="带数据临时工程", unit_names=["雨水工程"])
    project_io.new_project(spec)
    unit = project_io.units(project_io.segments()[0].id)[0]
    element = unit_vm.create_element(unit.id, category=1, name="雨水管 D800")
    assert element is not None
    temp_path = orm.working_path()

    target = tmp_path / "带数据临时工程.stn2"
    project_io.save_as(target)
    project_io.close_project()
    project_io.open_project(target)

    units = project_io.units(project_io.segments()[0].id)
    assert units
    assert orm.session().query(Element).filter(Element.unit_id == units[0].id).count() >= 1
    assert temp_path is not None and not temp_path.exists()


def test_width_tables_v2_dn_dict_migrated_on_open(tmp_path: Path) -> None:
    """v2 文件的 DN 分档宽度表打开时无损迁移为 dn 行列表；单值类别迁出为原则字段。

    v4 语义 = v2 语义（按管径分档），旧 dict 直接转行列表不丢档；包封埋管 /
    箱涵-管廊从表行迁到 PcpWidth 的单值字段。
    """
    path = _make_project(tmp_path)
    project_io.close_project()

    data = stn_format.load_stn(path).data
    data["file_version"] = 2
    data["principles"]["widths"] = [
        {
            "name": "旧面宽",
            "groove_width": "B",
            "tables": {
                "work": {
                    "混凝土管-刚性接口": {"0": 400, "600": 500, "3000": 900},
                    "包封埋管": {"0": 550},
                },
                "groove_b": {"箱涵-管廊": {"0": 1600}, "金属类管道": {"0": 700}},
            },
        }
    ]
    stn_format.write_stn(path, data)

    project_io.open_project(path)
    try:
        assert project_io.is_open()
        width = next(w for w in project_io.width_principles() if w.name == "旧面宽")
        work = {(row.pipe_type, int(row.dn)): row.width for row in width.items if row.kind == "work"}
        groove = {(row.pipe_type, int(row.dn)): row.width for row in width.items if row.kind == "groove_b"}
        # 四类管道 dn 档无损
        assert work[("混凝土管-刚性接口", 0)] == 400.0
        assert work[("混凝土管-刚性接口", 600)] == 500.0
        assert work[("混凝土管-刚性接口", 3000)] == 900.0
        assert groove[("金属类管道", 0)] == 700.0
        # 包封埋管 / 箱涵-管廊迁出为单值字段（groove_b 口径的行不迁）
        assert width.encased_width == 550.0
        assert width.box_gallery_width == 1000.0  # 默认（groove_b 行不迁、work 无行）
        assert width.groove_width == "B"
        project_io.commit()
    finally:
        project_io.close_project()

    # 保存后即为 v4 行列表结构（单值类别不再出现在表里）
    data = stn_format.load_stn(path).data
    dumped = data["principles"]["widths"][0]
    assert dumped["encased_width"] == 550.0
    rows = dumped["tables"]["work"]["混凝土管-刚性接口"]
    assert rows == [
        {"dn": 0, "width": 400.0},
        {"dn": 600, "width": 500.0},
        {"dn": 3000, "width": 900.0},
    ]
    assert "包封埋管" not in dumped["tables"]["work"]


def test_width_tables_v3_depth_rows_reseeded_on_open(tmp_path: Path) -> None:
    """v3 未发布中间结构（按埋深分档）的深度档行无法对应管径：打开时整表按默认补齐。"""
    path = _make_project(tmp_path)
    project_io.close_project()

    data = stn_format.load_stn(path).data
    data["file_version"] = 3
    data["principles"]["widths"] = [
        {
            "name": "深度面宽",
            "groove_width": "WorkWidth",
            "tables": {
                "work": {"混凝土管-刚性接口": [{"min_depth": 0.0, "width": 400.0}]},
                "groove_b": {},
            },
        }
    ]
    stn_format.write_stn(path, data)

    project_io.open_project(path)
    try:
        width = next(w for w in project_io.width_principles() if w.name == "深度面宽")
        rows = [
            (row.dn, row.width)
            for row in width.items
            if row.kind == "work" and row.pipe_type == "混凝土管-刚性接口"
        ]
        assert rows == [(0, 400.0), (600, 500.0), (1100, 600.0), (1600, 900.0)]  # 默认范围档
        project_io.commit()
    finally:
        project_io.close_project()


def test_width_spcp_roundtrip_and_legacy_dn(tmp_path: Path) -> None:
    """面宽 spcp：管径档行导出导入往返；旧 d{dn} 节点导入无损转行。"""
    from app.core.models.models import WidthItem

    path = _make_project(tmp_path)
    width = project_io.width_principles()[0]
    session = orm.session()
    for row in list(width.items):
        session.delete(row)
    session.flush()
    session.add(WidthItem(width_id=width.id, pipe_type="混凝土管-刚性接口", dn=0, width=500, kind="work", order_no=0))
    session.add(WidthItem(width_id=width.id, pipe_type="混凝土管-刚性接口", dn=600, width=600, kind="work", order_no=1))
    session.add(WidthItem(width_id=width.id, pipe_type="金属类管道", dn=0, width=300, kind="groove_b", order_no=2))
    width.encased_width = 550.0
    width.box_gallery_width = 1100.0
    project_io.commit()

    spcp = tmp_path / "面宽.spcp"
    project_io.export_width_spcp(width.id, spcp)
    text = spcp.read_text(encoding="utf-8")
    assert 'DN="600"' in text and 'Width="600"' in text
    assert "<EncasedWidth>550</EncasedWidth>" in text

    # 导入重名自动加后缀，行与单值字段完整往返
    kind, name = project_io.import_spcp(spcp)
    assert kind == "width"
    imported = next(w for w in project_io.width_principles() if w.name == name)
    rows = sorted(
        (row.dn, row.width)
        for row in imported.items
        if row.kind == "work" and row.pipe_type == "混凝土管-刚性接口"
    )
    assert rows == [(0, 500.0), (600, 600.0)]
    assert imported.encased_width == 550.0 and imported.box_gallery_width == 1100.0
    assert imported.box_gallery_width == 1100.0

    # 旧版 spcp（d{dn} 节点 + 包封埋管/箱涵-管廊表行）：无损转行、单值迁出
    legacy = tmp_path / "旧面宽.spcp"
    legacy.write_text(
        '<?xml version="1.0" encoding="utf-8"?><mcPcpWidth><Name>旧面宽</Name>'
        "<grooveWidth>WorkWidth</grooveWidth><WorkWidth><混凝土管-刚性接口>"
        "<d0>400</d0><d600>500</d600></混凝土管-刚性接口><包封埋管><d0>550</d0>"
        "</包封埋管></WorkWidth></mcPcpWidth>",
        encoding="utf-8",
    )
    kind, name = project_io.import_spcp(legacy)
    assert kind == "width"
    migrated = next(w for w in project_io.width_principles() if w.name == name)
    rows = sorted(
        (row.dn, row.width)
        for row in migrated.items
        if row.pipe_type == "混凝土管-刚性接口"
    )
    assert rows == [(0, 400.0), (600, 500.0)]  # 旧 DN 档无损
    assert migrated.encased_width == 550.0  # 单值类别行迁出为原则字段
