"""工程文件生命周期。

新建 / 打开 / 保存 / 另存为 / 关闭、``.lock`` 文件锁防双开、Backup 自动备份
（存软件数据目录，不写工程文件旁边）。
工程文件是 `.stn2`（1.0 风格 XML 头 + JSON 数据体，见 stn_format / stn_codec）；
内存里的工作载体是临时 SQLite 工作库（见 core.models.base），保存 = 把工作库
整体写出为 `.stn2`。业务代码不直接建连接，统一走这里。

后缀名决定文件按哪个版本处理：``.stn`` 一律当作 1.0 旧版文件（自动转译，
见 open_legacy_project），``.stn2`` 才是 2.0 文件。2.0 内测阶段用 ``.stn``
保存的少量文件不再兼容——它们会被当作 1.0 文件而拒绝，避免误读成空工程。

打开 1.0 旧版文件时自动转译（brackets 同款，见 open_legacy_project）：
原文件备份到软件数据目录的 migration_backup 后原样保留，转译结果处于
“尚未保存”的临时工程状态。本模块刻意不依赖 Qt，方便直接跑测试；
界面层的刷新由调用方通过 EventBus 广播。
"""

from __future__ import annotations

import ctypes
import errno
import getpass
import hashlib
import json
import os
import shutil
import socket
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from xml.etree.ElementTree import SubElement

from sqlalchemy import func, select

from app.services import stn_codec, stn_format, undo as undo_stack
from app.core.version import (
    APP_VERSION,
    BACKUP_DIR_NAME,
    BACKUP_KEEP,
    DEFAULT_ATLAS_NAME,
    LEGACY_PROJECT_SUFFIX,
    LOCK_PREFIX,
    STN_FILE_VERSION,
    with_project_suffix,
)
from app.core.main_thread import ensure_main_thread
from app.core.models import base as orm
from app.core.paths import app_data_dir
from app.core.models.models import (
    DOCK_COVER_H_DEFAULT,
    GROOVE_WIDTH_WORK,
    MULTI_LEVEL_TEXT,
    BasicInfo,
    Component,
    ComponentParam,
    EnclosureLevel,
    EnclosureWork,
    FoundationCushion,
    PcpEnclosure,
    PcpFoundation,
    PcpPrecipitation,
    PcpWidth,
    Segment,
    Unit,
    WidthItem,
    dock_cover_h_for,
)

class ProjectIoError(orm.ProjectFileError):
    """工程文件操作失败（统一继承 orm.ProjectFileError，上层只 catch 基类即可）。"""


class ProjectLockedError(ProjectIoError):
    """工程已在另一个窗口或另一台电脑上打开。"""

    def __init__(self, path: Path, info: dict) -> None:
        self.path = Path(path)
        self.pid = _lock_pid(info) or None
        self.opened_at = str(info.get("opened_at") or "")
        self.hostname = str(info.get("hostname") or "")
        self.username = str(info.get("username") or "")

        owner = [f"用户 {self.username or '未知'}"]
        owner.append(f"主机 {self.hostname or '未知'}")
        if self.pid:
            owner.append(f"进程 {self.pid}")
        if self.opened_at:
            owner.append(self.opened_at)
        super().__init__(
            "该项目已被打开，不能同时编辑。\n"
            f"打开者：{'，'.join(owner)}\n"
            f"锁文件：{lock_path(self.path)}\n"
            "若确认没有其他人在使用（例如上次异常退出），删除锁文件后重试。"
        )


class ProjectLockWriteError(ProjectIoError):
    """工程所在目录不可写，无法创建锁文件，因此拒绝打开/保存。"""

    def __init__(self, path: Path, error: OSError) -> None:
        self.path = Path(path)
        self.lock = lock_path(path)
        super().__init__(
            f"无法在项目目录创建锁文件：\n{self.lock}\n"
            f"原因：{error}\n"
            "项目所在目录可能只读、无写入权限或磁盘已满。"
            "请检查目录权限，或把项目另存到可写目录后再试。"
        )


@dataclass
class NewProjectSpec:
    """新建向导收集到的信息。

    ``path`` 为 ``None`` 时新建"临时工程"：尚未有工程文件，首次保存
    （另存为）时才确定文件路径（与 Quotor 的临时项目机制一致）。
    """

    path: Path | None = None
    project_name: str = "新建项目"
    project_index: str = "001"
    author: str = ""
    atlas_name: str = DEFAULT_ATLAS_NAME
    #: 标段名称列表（向导里通常都是“新建标段”）
    segment_names: list[str] = field(default_factory=lambda: ["新建标段"])
    #: 每个标段下默认建的单位工程名称（对应旧版“涵盖专业”勾选项）
    unit_names: list[str] = field(default_factory=list)
    #: 默认围护原则（v10 起只剩名称与围护做法）
    enclosure_name: str = "默认围护原则"
    #: 默认地基原则（含管道基础：砼基础开关 / 基础角度 / 垫层）
    foundation_name: str = "默认地基原则"
    foundation_found_angle: int = 120
    foundation_con_found: bool = True
    #: 默认挖填降水 / 面宽原则（v4 起与围护、地基同级）
    precipitation_name: str = "默认挖填原则"
    precipitation_excvt: str = "Ⅲ类土"
    width_name: str = "默认面宽原则"


# 最近一次“首次修改备份”是否已做过：每打开一个工程重置一次
_backup_done_for_session = False
# 工程原文件路径；None 表示临时工程（尚未保存到文件，数据库在临时目录）。
# 打开 1.0 旧版文件自动转译后同样处于临时状态（原文件不覆盖）。
_original_path: Path | None = None
# 打开旧版文件转译后给界面的提示文案（brackets2 同款 last_migration_notice）
_last_migration_notice = ""
#: 上面那条提示的标题：1.0 转译与“旧结构升级”不是一回事，标题要分开
_last_migration_title = ""

#: 结构版本升级时值得告诉用户的变化：``(file_version, 说明)``，file_version 是
#: 该变化引入的版本。打开旧结构文件时只列它之后的变化——v2 起已没有多原则
#: 引用，再把“多围护已按主原则降级”弹给 v2 文件，会让人误以为打开的是 1.0 文件。
_STRUCTURE_CHANGES: tuple[tuple[int, str], ...] = (
    (
        2,
        "多围护/多地基原则引用（2.0 已取消该功能）已按主要原则降级为单原则，"
        "占比信息见迁移备份或原文件。",
    ),
    (
        4,
        "工作面宽表改为按管径分档：旧表的管径档已无损转成行，"
        "包封埋管 / 箱涵-管廊的宽度改为原则上的单值。",
    ),
    (
        5,
        "降水措施由“深度|间隔|侧数”五个固定列改为措施行（埋深阈值 + 公式构件），"
        "勾选状态与间隔 / 侧数沿用原值。",
    ),
)
# 撤销 / 重做恢复工作库期间为 True：commit 只落盘不再压撤销快照
# （brackets2 reload_from_doc(snapshot=False) 的同款语义）
_restoring_snapshot = False

# 落盘防抖窗口（毫秒）：窗口内的连续提交只写一次 `.stn2`。撤销快照仍每次
# commit 即时入栈（内存操作），延后的只是文件写入——崩溃最多丢窗口内最后
# 几百毫秒的文件落盘，工作库与 Backup 机制兜底。
_DEFERRED_FLUSH_MS = 400
# 主窗体注入的防抖调度器：scheduler(callback) 在窗口后执行一次 callback，
# 连续提交时重置计时。None = 同步写（headless / 测试保持原语义，见
# set_flush_scheduler）。
_flush_scheduler = None
# 防抖窗口内待写出的整库 JSON（最近一次 commit 的导出结果；内容永远比
# 磁盘文件新——任何更新的 commit 都会覆盖它）
_write_pending: dict | None = None


# --------------------------------------------------------------------------- #
# 路径与锁
# --------------------------------------------------------------------------- #
def lock_path(path: str | Path) -> Path:
    """锁文件路径：工程同目录下的 ``~$工程文件.stn2``（Office 属主文件同款）。"""
    project = Path(path)
    return project.with_name(f"{LOCK_PREFIX}{project.name}")


def backup_root_dir() -> Path:
    """备份根目录：软件数据目录下的 Backup（不放在工程文件旁边）。"""
    return app_data_dir() / BACKUP_DIR_NAME


def backup_dir(path: str | Path) -> Path:
    """某个工程的备份目录：``<软件数据目录>\\Backup\\<工程名>_<路径摘要>``。

    备份曾写在工程同级，工程文件放在共享盘、只读目录或版本库工作区时会写失败，
    也会在用户的工程目录里凭空多出一个 Backup 文件夹。现在统一放软件数据目录
    （与 config.toml / logs / migration_backup 一致），并按工程文件全路径取摘要
    分子目录：不同目录下的同名工程互不干扰，清理旧备份也不会误删别的工程。
    """
    project = Path(path)
    digest = hashlib.blake2b(
        os.path.normcase(str(project.resolve())).encode("utf-8"), digest_size=4
    ).hexdigest()
    return backup_root_dir() / f"{project.stem}_{digest}"


def _process_alive(pid: int) -> bool:
    """判断进程是否还活着（不依赖第三方库）。

    Windows 上不能用 os.kill(pid, 0)——那会真的把目标进程 TerminateProcess 掉。
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        return _process_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except OSError as error:
        return error.errno == errno.EPERM  # 无权限 = 进程存在
    return True


def _process_alive_windows(pid: int) -> bool:
    """OpenProcess + GetExitCodeProcess；HANDLE 是 64 位，必须显式声明 restype。"""
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    ERROR_ACCESS_DENIED = 5

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    kernel32.GetExitCodeProcess.restype = ctypes.c_int
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # 打不开：拒绝访问说明进程还在（只是权限不够），其余情况视为不存在
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _current_hostname() -> str:
    """本机主机名（锁文件用来区分“同一台电脑”还是“另一台电脑”）。"""
    try:
        return socket.gethostname()
    except OSError:
        return ""


def _current_username() -> str:
    """当前登录用户名；取不到时退回环境变量。"""
    try:
        return getpass.getuser()
    except Exception:  # noqa: BLE001 - 用户名只用于提示，取不到不影响加锁
        return os.environ.get("USERNAME") or os.environ.get("USER") or ""


def _lock_payload() -> dict:
    """锁文件内容：谁、在哪台电脑、哪个进程、什么时候打开的。"""
    return {
        "pid": os.getpid(),
        "hostname": _current_hostname(),
        "username": _current_username(),
        "opened_at": datetime.now().isoformat(timespec="seconds"),
        "app_version": APP_VERSION,
    }


def _read_lock(lock: Path) -> dict:
    """读锁文件；不存在、损坏或不是对象时返回空 dict（按“无锁”处理）。"""
    try:
        data = json.loads(lock.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def _lock_pid(info: dict) -> int:
    """锁里的 pid；缺失或不是数字时按 0（未知）处理。"""
    try:
        return int(info.get("pid") or 0)
    except (TypeError, ValueError):
        return 0


def _lock_is_live(info: dict) -> bool:
    """锁的持有者是否仍在编辑。

    同一台电脑：PID 还活着才算占用（崩溃/强杀留下的锁自动接管）。
    另一台电脑：本机无法探测对方进程，保守视为占用，由用户确认后删锁。
    """
    pid = _lock_pid(info)
    if pid <= 0:
        return False
    host = str(info.get("hostname") or "").strip()
    if host and host.casefold() != _current_hostname().casefold():
        return True
    return pid != os.getpid() and _process_alive(pid)


def _hide_on_windows(path: Path) -> None:
    """Windows 上把锁文件设为隐藏（Office 属主文件同款）；失败不影响加锁。"""
    if os.name != "nt":
        return
    file_attribute_hidden = 0x2
    invalid_file_attributes = 0xFFFFFFFF
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetFileAttributesW.restype = ctypes.c_ulong
        kernel32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_ulong]
        kernel32.SetFileAttributesW.restype = ctypes.c_int
        attributes = kernel32.GetFileAttributesW(str(path))
        if attributes == invalid_file_attributes:
            return
        if not attributes & file_attribute_hidden:
            kernel32.SetFileAttributesW(str(path), attributes | file_attribute_hidden)
    except (OSError, AttributeError):
        pass


def _write_lock(lock: Path, payload: dict) -> None:
    """写出锁文件并隐藏；失败抛 OSError，由 acquire_lock 转成可读错误。"""
    lock.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError:
        # 写了一半（磁盘满 / 权限变化）时别留下一个空锁
        try:
            lock.unlink()
        except OSError:
            pass
        raise
    _hide_on_windows(lock)


def acquire_lock(path: str | Path) -> None:
    """获取工程锁；已被存活进程占用则抛 ProjectLockedError。

    锁文件里记录 pid / 主机名 / 用户名 / 打开时间。同机 pid 已死（上次崩溃、
    强杀）时自动接管；异机锁保守视为占用，避免共享盘上两边同时写。
    目录只读等原因写不了锁时抛 ProjectLockWriteError，调用方据此放弃打开。
    """
    lock = lock_path(path)
    info = _read_lock(lock)
    if _lock_is_live(info):
        raise ProjectLockedError(Path(path), info)
    try:
        _write_lock(lock, _lock_payload())
    except OSError as error:
        raise ProjectLockWriteError(Path(path), error) from error


def release_lock(path: str | Path | None) -> None:
    """释放自己持有的锁；别人的锁不动。"""
    if path is None:
        return
    lock = lock_path(path)
    if not lock.exists():
        return
    data = _read_lock(lock)
    if _lock_pid(data) not in (0, os.getpid()):
        return
    try:
        lock.unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# 新建 / 打开 / 保存 / 关闭
# --------------------------------------------------------------------------- #
def new_project(spec: NewProjectSpec) -> Path | None:
    """按向导收集的信息建工程并打开。

    ``spec.path`` 为 ``None`` 时新建临时工程：还没有工程文件，首次保存
    （save_as）时才确定正式路径。指定路径时立即写出 `.stn2` 文件，
    同路径已存在的旧文件会被覆盖。返回工程文件路径（临时工程为 None）。
    """
    global _original_path, _backup_done_for_session

    ensure_main_thread("新建项目")
    path = Path(spec.path) if spec.path is not None else None
    close_project()
    orm.create_working_database()
    try:
        _seed_new_project(spec)
    except Exception:
        orm.close_database()
        raise
    if path is None:
        _original_path = None
        _backup_done_for_session = False
        # 临时工程内容尚未保存到任何文件：不设保存点，标题从一开始就带 *
        undo_stack.reset(stn_codec.dump_database(), saved=False)
        return None
    path = with_project_suffix(path)
    try:
        acquire_lock(path)  # 先抢锁：已被别的进程打开时不覆盖文件
        _write_project_file(path)
    except Exception:
        orm.close_database()
        release_lock(path)
        raise
    _original_path = path
    _backup_done_for_session = False
    undo_stack.reset(stn_codec.dump_database())
    return path


def _seed_new_project(spec: NewProjectSpec) -> None:
    """往刚建好的空库里写项目信息、标段/单位工程与默认原则。"""
    session = orm.session()
    session.add(
        BasicInfo(
            id=1,
            project_name=spec.project_name or "新建项目",
            project_index=spec.project_index,
            author=spec.author,
            atlas_name=spec.atlas_name or DEFAULT_ATLAS_NAME,
        )
    )
    root_names = spec.segment_names or ["新建标段"]
    for index, name in enumerate(root_names):
        segment = Segment(name=name or "新建标段", order_no=index)
        for unit_index, unit_name in enumerate(spec.unit_names):
            segment.units.append(Unit(name=unit_name, order_no=unit_index))
        session.add(segment)
    _seed_default_principles(session, spec)
    orm.commit()


def _structure_upgrade_notice(file_version: int, app_version: str) -> str:
    """旧结构 ``.stn2`` 打开时的提示文案。

    结构版本（``file_version``）与程序版本不是一回事：2.0 内测期每改一次
    JSON 结构就 +1，alpha.2 写的文件是 v2，当前程序已是 v5。这类文件确实是
    2.0 程序保存的，提示里要说清“由哪个版本保存”，并且只列它之后的结构变化。
    """
    lines = [
        f"项目文件是旧结构（file_version {file_version}）保存的，"
        f"已升级到当前结构（file_version {STN_FILE_VERSION}）。",
        (
            f"该文件由 Section {app_version} 保存（2.0 内测版），内容已按当前结构读取。"
            if app_version
            else "该文件由 2.0 早期内测版保存，内容已按当前结构读取。"
        ),
    ]
    lines.extend(
        f"· {text}" for since, text in _STRUCTURE_CHANGES if file_version < since
    )
    if file_version == 3:
        # v3 是未发布的中间结构（面宽表按埋深分档），深度档无法对应管径
        lines.append(
            "· v3 未发布中间结构（面宽表按埋深分档）的深度档行无法对应管径，"
            "已按默认表补齐。"
        )
    lines.append("保存后文件即写为当前结构；若要保留原结构，请先备份原文件。")
    return "\n".join(lines)


def open_project(path: str | Path) -> Path | None:
    """打开工程，返回工程文件路径。

    后缀名决定按哪个版本处理：

    * ``.stn``：一律按 1.0 旧版文件处理，自动转译（见
      :func:`open_legacy_project`），工程进入“尚未保存”的临时状态，返回
      None；提示文案见 :func:`last_migration_notice`。
    * ``.stn2``：2.0 文件，先检查占用 → 解析 → 抢锁 → 由 JSON 重建工作库，
      返回文件路径。

    2.0 内测阶段用 ``.stn`` 保存的少量文件不再兼容：即使内容其实是 2.0
    格式，也会按“``.stn`` = 1.0”的规则拒绝，绝不让 1.0 迁移器把它读成
    空工程。
    """
    global _original_path, _backup_done_for_session
    global _last_migration_notice, _last_migration_title

    ensure_main_thread("打开项目")
    target = Path(path)
    if not target.exists():
        raise ProjectIoError(f"项目文件不存在：{target}")

    reopening_same = (
        _original_path is not None
        and target.resolve() == Path(_original_path).resolve()
    )

    # 后缀名是唯一分派依据：.stn = 1.0，.stn2（及其它后缀）= 2.0。
    if target.suffix.lower() == LEGACY_PROJECT_SUFFIX:
        if stn_format.looks_like_2_0_file(target):
            raise ProjectIoError(
                f"“{target.name}”的后缀名是 .stn，2.0 会把 .stn 一律当作 1.0 旧版文件。\n"
                "这个文件实际是 2.0 格式（内测阶段用 .stn 保存的项目），"
                "2.0 已不再兼容这种文件。"
            )
        if not stn_format.looks_like_legacy_file(target):
            # 后缀对，但内容既不是 1.0 也不是 2.0（损坏 / 改了扩展名的其它文件）。
            # 不能交给迁移器：它会把没有旧节点的 XML 读成空工程，静默丢数据。
            raise orm.NotAProjectFileError(
                f"不是有效的 1.0 项目文件：{target}\n"
                "文件缺少 1.0 的 Root / Assembly/Version 头。"
            )
        if not reopening_same:
            close_project()
        return open_legacy_project(target)

    if not reopening_same:
        # 先看占用，避免读到别人正在写的半成品；真正抢锁在解析成功后
        _reject_foreign_lock(target)
    if reopening_same:
        # 同一路径重开：先把防抖挂起的修改落盘再读文件，否则会读到旧内容
        close_project()

    try:
        document = stn_format.load_stn(target)
    except orm.NotAProjectFileError as error:
        if stn_format.looks_like_legacy_file(target):
            raise ProjectIoError(
                f"“{target.name}”的内容是 1.0 旧版项目，但后缀名是 .stn2。\n"
                "2.0 只把 .stn 当作 1.0 文件；请把后缀名改为 .stn 后再打开。"
            ) from error
        raise

    file_version = int(document.data.get("file_version") or 0)
    if not reopening_same:
        # 先抢新工程的锁：目录只读 / 工程被占用时直接失败，当前工程保持打开
        acquire_lock(target)
    try:
        if not reopening_same:
            close_project()
        else:
            acquire_lock(target)  # close_project 已释放本进程的锁，重新抢回
        try:
            orm.create_working_database()
            stn_codec.load_database(document.data)
            _ensure_basic_info()
        except Exception as error:
            orm.close_database()
            if isinstance(error, orm.ProjectFileError):
                raise
            raise ProjectIoError(f"打开项目失败：{error}") from error
    except Exception:
        release_lock(target)
        raise

    if file_version < STN_FILE_VERSION:
        # 旧结构版本：stn_codec 已兼容读取；提示只讲这个文件真正经历过的变化
        _last_migration_notice = _structure_upgrade_notice(
            file_version, str(document.data.get("app_version") or "")
        )
        _last_migration_title = "项目文件结构已升级"
    _original_path = target
    _backup_done_for_session = False
    undo_stack.reset(stn_codec.dump_database())
    return target


def open_legacy_project(path: str | Path) -> None:
    """打开 1.0 旧版文件并自动转译（brackets2 open_file 的迁移提示同款）。

    转译结果只进临时工作库：工程处于“尚未保存”的临时状态，首次保存走
    另存为选择新路径，用户打开的原文件任何情况下不被覆盖；原文件先备份
    到软件数据目录的 migration_backup（备份失败只降级提示、不阻断打开）。
    转译完成后处于打开状态，返回 None（临时工程没有文件路径）。
    """
    global _original_path, _backup_done_for_session
    global _last_migration_notice, _last_migration_title

    ensure_main_thread("打开旧版项目")
    source = Path(path)
    migration_module = None
    try:
        # 延迟 import：迁移包只允许在检测到 1.0 文件后进入（架构约束，
        # 见 docs/legacy_migration_plan.md §0.1.1）
        from app.services import legacy_migration as migration_module

        report = migration_module.build_legacy_database(source)
    except Exception as error:
        orm.close_database()
        if isinstance(error, orm.ProjectFileError):
            raise
        if migration_module is not None and isinstance(
            error, migration_module.MigrationError
        ):
            raise orm.NotAProjectFileError(
                f"不是有效的 1.0 项目文件：{source}\n{error}"
            ) from error
        raise ProjectIoError(f"打开旧版项目失败：{error}") from error
    _original_path = None
    _backup_done_for_session = False
    try:
        from app.services.legacy_migration import backup_legacy_file

        backup = backup_legacy_file(source, report.schema_version)
        backup_note = f"原文件已备份至：{backup}"
    except OSError:
        backup_note = "原文件备份失败，请手动留存原文件。"
    _last_migration_notice = (
        f"打开的是老版本（{report.schema_version or '版本未知'}）文件，"
        "已自动转译为 2.0 格式。\n"
        f"{backup_note}\n"
        "当前项目尚未保存到文件，原文件不会被覆盖；请用「另存为」保存为新的 .stn2 项目。"
    )
    _last_migration_title = "已转译旧版项目"
    # 转译结果只进临时工作库：内容尚未保存到任何文件，不设保存点（标题带 *）
    undo_stack.reset(stn_codec.dump_database(), saved=False)


def last_migration_notice() -> str:
    """最近一次打开工程若发生旧版文件转译，这里给出界面要弹的提示文案；否则为空。

    每次打开工程开始时清空（brackets2 同名属性的模块级等价物）。
    """
    return _last_migration_notice


def last_migration_title() -> str:
    """最近一次打开工程所弹提示的标题（1.0 转译 / 旧结构升级）；无提示时为空。"""
    return _last_migration_title


def save() -> Path | None:
    """显式保存：把工作库整体写出为 `.stn2` + 备份一份。

    临时工程（尚未保存过）没有可保存的文件，由界面层引导用户
    走另存为流程选择保存位置。
    """
    ensure_main_thread("保存项目")
    if _original_path is None:
        raise ProjectIoError("项目尚未保存过，请先选择保存位置。")
    if not orm.is_open():
        return None
    orm.commit()
    _write_project_file()
    _discard_pending_write()  # 刚写出的就是最新内容，防抖挂起不再需要
    create_backup()
    _backup_done_for_session = True
    undo_stack.mark_saved()  # 显式保存：刷新已保存点，窗口标题清星号
    return _original_path


def save_as(path: str | Path) -> Path:
    """另存为（也承担临时工程的首次保存）：把当前内容整体写到新路径，
    之后继续在新文件上工作；工作库保持不变，无需重开。"""
    global _original_path, _backup_done_for_session

    ensure_main_thread("另存项目")
    if not orm.is_open():
        raise ProjectIoError("尚未打开项目，无法另存为。")
    old_path = _original_path
    was_transient = old_path is None
    target = with_project_suffix(path)
    if not was_transient and target.resolve() == Path(old_path).resolve():
        return _original_path
    _reject_foreign_lock(target)

    orm.commit()  # 先落盘，保证写出的是最新内容
    _discard_pending_write()  # 挂起内容属于旧路径，另存后由下次 commit 重新挂起
    target.parent.mkdir(parents=True, exist_ok=True)
    acquire_lock(target)  # 先抢新锁；失败时旧工程保持打开、旧锁不释放
    try:
        _write_project_file(target)
    except Exception:
        release_lock(target)
        raise
    release_lock(old_path)
    _original_path = target
    _backup_done_for_session = False
    undo_stack.mark_saved()  # 另存为同样是显式保存：刷新已保存点，窗口标题清星号
    return target


def _discard_pending_write() -> None:
    """丢弃防抖挂起的写出内容（显式保存 / 另存为刚写过，挂起已过期）。"""
    global _write_pending
    _write_pending = None


def discard_unsaved_changes() -> bool:
    """放弃距上次显式保存的修改：工程文件与工作库都恢复为保存点内容。

    本工程提交即落盘（自动保存），编辑后的内容通常已经写进 `.stn2`；
    关闭时用户选择「不保存」不能只丢弃防抖挂起，必须用保存点快照重写文件
    并重建工作库，否则重新打开仍会看到被放弃的修改。撤销栈也回到保存点
    （被放弃的修改不再可撤销）。返回是否发生了恢复；临时工程（没有保存点）
    或未打开工程时返回 False。
    """
    ensure_main_thread("放弃未保存修改")
    data = undo_stack.saved_data()
    if data is None or not orm.is_open():
        return False
    # 与撤销 / 重做同一条恢复路径：重建工作库，并经防抖调度器重写文件。
    restore_snapshot(data)
    flush_pending_write()  # 立即写回保存点内容：失败要抛给调用方，不能悄悄关掉
    undo_stack.reset(data)  # 保存点即当前内容：清星号，丢弃被放弃修改的撤销历史
    return True


def close_project() -> Path | None:
    """关闭工程：落盘 → 关会话（删除临时工作库）→ 释放锁；转译提示一并清空。

    防抖窗口内挂起的写出在关闭前立即落盘，不会丢在窗口里。
    """
    global _original_path, _backup_done_for_session
    global _last_migration_notice, _last_migration_title

    ensure_main_thread("关闭项目")
    path = _original_path
    if not orm.is_open():
        _original_path = None
        _backup_done_for_session = False
        _last_migration_notice = ""
        _last_migration_title = ""
        _discard_pending_write()
        undo_stack.clear()
        return None
    try:
        flush_pending_write()  # 挂起的修改先落盘（写失败则工程保持打开）
        orm.commit()
    finally:
        orm.close_database()
        if path is not None:
            release_lock(path)
    undo_stack.clear()
    _original_path = None
    _backup_done_for_session = False
    _last_migration_notice = ""
    _last_migration_title = ""
    return path


def commit() -> None:
    """一次修改落盘（自动保存）；本次打开后的第一次修改会顺手备份一份。

    业务侧的所有修改都汇聚到本函数，因此这里同时是撤销快照的唯一入口：
    整库导出一份 JSON，既压进撤销栈又供 `.stn2` 写出复用（不导出两遍）。
    撤销 / 重做恢复期间（``_restoring_snapshot``）不记录。

    文件写出默认经防抖调度器延后合并（见 :func:`set_flush_scheduler`）：
    连续录数不再每格写一次全文件；未注入调度器（headless / 测试）时保持
    同步写。
    """
    ensure_main_thread("保存项目数据")
    if not orm.is_open():
        return
    orm.commit()
    # before_flush 勾出的“原则 / 面宽变化”标记：提交成功后再清计算缓存。
    # 普通构件编辑（埋深 / 数量）不打标，连续点击仍复用原则名称与面宽表缓存。
    _clear_calc_cache_if_dirty()
    _finish_commit(stn_codec.dump_database())


def _clear_calc_cache_if_dirty() -> None:
    """before_flush 打了“原则 / 面宽变化”标时清计算缓存（commit / 撤销共用）。"""
    if not orm.is_open():
        return
    session = orm.session()
    if session.info.pop(orm.CALC_CACHE_DIRTY_KEY, False):
        from app.core.calc.engine import clear_calculation_caches

        clear_calculation_caches(session)


def _finish_commit(data: dict) -> None:
    """commit 的后半段：撤销快照入栈 + `.stn2` 写出（同步或防抖）+ 首改备份。

    撤销 / 重做（:func:`restore_snapshot`）复用：恢复期间抑制快照记录，
    且直接复用恢复用的 JSON，不再整库重复导出一遍。
    """
    global _write_pending

    if not _restoring_snapshot:
        undo_stack.record(data)
    if _original_path is None:
        return  # 临时工程没有正式文件，写出留到首次另存为
    if _flush_scheduler is None:
        _write_project_file(data=data)
        _backup_after_write()
        return
    # 防抖：挂起最新导出并安排一次写出；窗口内再次 commit 会覆盖挂起内容
    # 并重置计时（调度器实现方负责），最终只有最新一份落盘。
    _write_pending = data
    _flush_scheduler(flush_pending_write)


def set_flush_scheduler(scheduler) -> None:
    """注入落盘防抖调度器（主窗体启动时用 QTimer 调用）；None 恢复同步写。

    ``scheduler(callback)`` 应安排 callback 在 ``_DEFERRED_FLUSH_MS`` 后执行
    一次，窗口内的重复调用重置计时；callback 幂等，执行时已无挂起内容则
    直接返回（例如窗口期间已显式保存）。
    """
    global _flush_scheduler
    _flush_scheduler = scheduler


def flush_pending_write() -> None:
    """立即写出防抖窗口内挂起的工程文件（关闭工程 / 另存为 / 退出前调用）。

    无挂起内容时空操作；写出失败异常原样抛出（与同步写同语义）。
    """
    global _write_pending
    data, _write_pending = _write_pending, None
    if data is None:
        return
    if _original_path is not None:
        _write_project_file(data=data)
        _backup_after_write()


def _backup_after_write() -> None:
    """本次打开后的第一次写出（自动保存或显式保存都算）后备份一份。

    与写盘动作绑定：防抖模式下备份跟随真正的落盘时机，内容语义与同步
    写完全一致（备份 = 刚写出的工程状态）。
    """
    global _backup_done_for_session
    if not _backup_done_for_session:
        create_backup()
        _backup_done_for_session = True


def restore_snapshot(data: dict) -> None:
    """撤销 / 重做：用快照 JSON 重建临时工作库（工程路径与锁保持不变）。

    恢复本身也是一次内容变更：重建后经 :func:`_finish_commit` 落盘（自动
    保存语义不变，防抖同样生效），期间 ``_restoring_snapshot`` 抑制撤销栈
    记录；界面刷新由调用方通过 EventBus 广播。失败时关闭工程并抛出
    （转 ProjectIoError）。
    """
    global _restoring_snapshot

    ensure_main_thread("撤销 / 重做")
    _restoring_snapshot = True
    try:
        orm.create_working_database()
        stn_codec.load_database(data)
        # load_database 内部已 orm.commit 落库（updated_at 一并刷新），这里
        # 只需清计算缓存并落盘；复用恢复用的 JSON，不再整库重复导出一遍。
        _clear_calc_cache_if_dirty()
        _finish_commit(data)
    except Exception as error:
        orm.close_database()
        undo_stack.clear()
        if isinstance(error, orm.ProjectFileError):
            raise
        raise ProjectIoError(f"撤销 / 重做失败：{error}") from error
    finally:
        _restoring_snapshot = False


def _write_project_file(path: Path | None = None, *, data: dict | None = None) -> Path:
    """把当前工作库整体写出为 `.stn2` 工程文件（保存 / 另存为 / 新建共用）。

    ``data`` 传入已导出的 JSON 数据体时直接使用：commit 的导出结果同时
    供撤销快照复用，避免整库导出两遍。
    """
    target = Path(path) if path is not None else _original_path
    if target is None:
        raise ProjectIoError("尚未确定项目文件路径。")
    stn_format.write_stn(target, data if data is not None else stn_codec.dump_database())
    return target


def _reject_foreign_lock(path: Path) -> None:
    """path 已被其他存活进程加锁时拒绝覆盖（另存为 / 新建防误覆盖）。"""
    info = _read_lock(lock_path(path))
    if _lock_is_live(info):
        raise ProjectLockedError(Path(path), info)


def current_path() -> Path | None:
    """工程原文件路径；临时工程（尚未保存）返回 None。"""
    return _original_path


def is_transient() -> bool:
    """当前是否为临时工程：已打开但从未保存到文件。"""
    return orm.is_open() and _original_path is None


def is_open() -> bool:
    return orm.is_open()


def project_name() -> str:
    if not orm.is_open():
        return ""
    session = orm.session()
    info = session.get(BasicInfo, 1)
    return info.project_name if info is not None else ""


def basic_info() -> BasicInfo | None:
    if not orm.is_open():
        return None
    return orm.session().get(BasicInfo, 1)


def update_basic_info(
    *,
    project_name: str | None = None,
    project_index: str | None = None,
    author: str | None = None,
) -> bool:
    """更新项目基本信息（项目名称 / 项目编号 / 编制人），有改动时落盘并返回 True。

    只改传入的字段（``None`` = 保持不变）。写入走 :func:`commit`，因此自动保存、
    撤销快照与 `.stn2` 头部 ``mcBasicInfo`` 的镜像都会同步更新。项目名称是
    1.0 文件头的必填项，不允许为空。
    """
    if not orm.is_open():
        return False
    session = orm.session()
    info = session.get(BasicInfo, 1)
    changed = False
    if info is None:
        info = BasicInfo(id=1, project_name="新建项目", project_index="001", author="")
        session.add(info)
        changed = True
    if project_name is not None:
        name = project_name.strip()
        if not name:
            raise ProjectIoError("项目名称不可为空。")
        if info.project_name != name:
            info.project_name = name
            changed = True
    if project_index is not None:
        index = project_index.strip()
        if info.project_index != index:
            info.project_index = index
            changed = True
    if author is not None:
        author_name = author.strip()
        if info.author != author_name:
            info.author = author_name
            changed = True
    if not changed:
        return False
    commit()
    return True


# --------------------------------------------------------------------------- #
# 查询辅助（供树面板 / 下拉框使用）
# --------------------------------------------------------------------------- #
def segments() -> list[Segment]:
    if not orm.is_open():
        return []
    return list(orm.session().scalars(select(Segment).order_by(Segment.order_no, Segment.id)))


def units(segment_id: int) -> list[Unit]:
    if not orm.is_open():
        return []
    return list(
        orm.session().scalars(
            select(Unit).where(Unit.segment_id == segment_id).order_by(Unit.order_no, Unit.id)
        )
    )


def move_segment(segment_id: int, index: int) -> None:
    """把标段移到同级第 index 个位置（其余标段顺序归一化；Quotor move_node 语义）。"""
    if not orm.is_open():
        return
    session = orm.session()
    segment = session.get(Segment, segment_id)
    if segment is None:
        return
    ordered = [item for item in segments() if item.id != segment_id]
    index = max(0, min(index, len(ordered)))
    ordered.insert(index, segment)
    for position, item in enumerate(ordered):
        item.order_no = position
    commit()


def move_unit(unit_id: int, target_segment_id: int, index: int) -> None:
    """把单位工程移到 target_segment 下第 index 个位置（跨标段移动与排序二合一）。"""
    if not orm.is_open():
        return
    session = orm.session()
    unit = session.get(Unit, unit_id)
    if unit is None or session.get(Segment, target_segment_id) is None:
        return
    unit.segment_id = target_segment_id
    siblings = [item for item in units(target_segment_id) if item.id != unit_id]
    index = max(0, min(index, len(siblings)))
    siblings.insert(index, unit)
    for position, item in enumerate(siblings):
        item.order_no = position
    commit()


def unit_names() -> list[str]:
    if not orm.is_open():
        return []
    return [unit.name for unit in orm.session().scalars(select(Unit).order_by(Unit.order_no, Unit.id))]


def enclosure_names() -> list[str]:
    if not orm.is_open():
        return []
    return [
        row
        for row in orm.session().scalars(
            select(PcpEnclosure.name).order_by(PcpEnclosure.order_no, PcpEnclosure.id)
        )
    ]


def foundation_names() -> list[str]:
    if not orm.is_open():
        return []
    return [
        row
        for row in orm.session().scalars(
            select(PcpFoundation.name).order_by(PcpFoundation.order_no, PcpFoundation.id)
        )
    ]


def precipitation_names() -> list[str]:
    if not orm.is_open():
        return []
    return [
        row
        for row in orm.session().scalars(
            select(PcpPrecipitation.name).order_by(PcpPrecipitation.order_no, PcpPrecipitation.id)
        )
    ]


def width_names() -> list[str]:
    if not orm.is_open():
        return []
    return [
        row
        for row in orm.session().scalars(
            select(PcpWidth.name).order_by(PcpWidth.order_no, PcpWidth.id)
        )
    ]


# --------------------------------------------------------------------------- #
# 单价字典（key = 类别|项目|单位；旧版迁移会把旧工程单价写进 price 表）
# --------------------------------------------------------------------------- #
def next_order_no(model, **filters) -> int:
    """取某张表在给定父行下的下一个 order_no。"""
    if not orm.is_open():
        return 0
    statement = select(func.coalesce(func.max(model.order_no), -1) + 1)
    for column, value in filters.items():
        statement = statement.where(getattr(model, column) == value)
    return int(orm.session().scalar(statement) or 0)


# --------------------------------------------------------------------------- #
# 原则的增删改（M3 原则编辑器用）
# --------------------------------------------------------------------------- #
def enclosures() -> list[PcpEnclosure]:
    if not orm.is_open():
        return []
    return list(
        orm.session().scalars(
            select(PcpEnclosure).order_by(PcpEnclosure.order_no, PcpEnclosure.id)
        )
    )


def foundations() -> list[PcpFoundation]:
    if not orm.is_open():
        return []
    return list(
        orm.session().scalars(
            select(PcpFoundation).order_by(PcpFoundation.order_no, PcpFoundation.id)
        )
    )


def precipitations() -> list[PcpPrecipitation]:
    if not orm.is_open():
        return []
    return list(
        orm.session().scalars(
            select(PcpPrecipitation).order_by(PcpPrecipitation.order_no, PcpPrecipitation.id)
        )
    )


def width_principles() -> list[PcpWidth]:
    if not orm.is_open():
        return []
    return list(
        orm.session().scalars(
            select(PcpWidth).order_by(PcpWidth.order_no, PcpWidth.id)
        )
    )


def create_enclosure(name: str = "新围护原则") -> PcpEnclosure | None:
    """新建围护原则：默认做法（复刻旧版 mcPcpEnclosure 构造；降水/面宽已独立）。

    重名时自动追加数字后缀（原版 mscMslns.ReNameToAdd）。
    """
    if not orm.is_open():
        return None
    library = component_library()
    session = orm.session()
    enclosure = PcpEnclosure(
        name=unique_principle_name(name or "新围护原则", enclosure_names()),
        order_no=next_order_no(PcpEnclosure),
    )
    session.add(enclosure)
    orm.session().flush()
    new_enclosure_work(session, enclosure, library, order_no=0)
    commit()
    return enclosure


def create_precipitation(name: str = "新增挖填原则") -> PcpPrecipitation | None:
    """新建挖填降水原则（五种措施取旧版构造函数默认值，挖填类型取列默认）。重名自动加后缀。"""
    if not orm.is_open():
        return None
    from app.services.precipitation import apply_default_measures

    session = orm.session()
    precipitation = PcpPrecipitation(
        name=unique_principle_name(name or "新增挖填原则", precipitation_names()),
        order_no=next_order_no(PcpPrecipitation),
    )
    apply_default_measures(precipitation)
    session.add(precipitation)
    commit()
    return precipitation


def create_width(name: str = "新面宽原则") -> PcpWidth | None:
    """新建面宽原则：默认宽度表（复刻旧版构造函数的 WorkWidth/GrooveB）。重名自动加后缀。"""
    if not orm.is_open():
        return None
    session = orm.session()
    width = PcpWidth(
        name=unique_principle_name(name or "新面宽原则", width_names()),
        order_no=next_order_no(PcpWidth),
    )
    session.add(width)
    orm.session().flush()
    seed_width_tables(session, width, *default_width_tables())
    width.encased_width, width.box_gallery_width = _default_special_widths()
    commit()
    return width


def _default_special_widths() -> tuple[float, float]:
    """包封埋管 / 箱涵-管廊的默认工作面宽（见 services.atlas.default_special_widths）。"""
    from app.services.atlas import default_special_widths

    return default_special_widths()


def create_foundation(name: str = "新地基原则") -> PcpFoundation | None:
    """新建地基原则（管道基础默认 + 垫层“中粗砂 200mm” + 换填层为空 + 特殊地基“无”）。"""
    if not orm.is_open():
        return None
    session = orm.session()
    foundation = PcpFoundation(
        name=unique_principle_name(name or "新地基原则", foundation_names()),
        order_no=next_order_no(PcpFoundation),
        con_found=True,
        found_angle=120,
    )
    foundation.cushions.append(FoundationCushion(name="中粗砂", h=200.0, order_no=0))
    session.add(foundation)
    orm.session().flush()
    attach_foundation_component(session, foundation, component_library())
    commit()
    return foundation


#: 构件上引用围护原则名的全部字段：普通构件 ``pe_name`` + 左右分设 / 合槽组员
#: 的 ``pe_left_name`` / ``pe_right_name``（改名与删除并入时三者一起跟随）
_ENCLOSURE_REF_FIELDS = ("pe_name", "pe_left_name", "pe_right_name")


def rename_enclosure(enclosure_id: int, name: str) -> None:
    enclosure = orm.session().get(PcpEnclosure, enclosure_id)
    if enclosure is None or not name.strip() or enclosure.name == name.strip():
        return
    old = enclosure.name
    new = name.strip()
    enclosure.name = new
    _rename_principle_reference(orm.session(), _ENCLOSURE_REF_FIELDS, old, new)
    commit()


def rename_foundation(foundation_id: int, name: str) -> None:
    foundation = orm.session().get(PcpFoundation, foundation_id)
    if foundation is None or not name.strip() or foundation.name == name.strip():
        return
    old = foundation.name
    new = name.strip()
    foundation.name = new
    _rename_principle_reference(orm.session(), "pf_name", old, new)
    commit()


def rename_precipitation(precipitation_id: int, name: str) -> None:
    precipitation = orm.session().get(PcpPrecipitation, precipitation_id)
    if precipitation is None or not name.strip() or precipitation.name == name.strip():
        return
    old = precipitation.name
    new = name.strip()
    precipitation.name = new
    _rename_principle_reference(orm.session(), "pp_name", old, new)
    commit()


def rename_width(width_id: int, name: str) -> None:
    width = orm.session().get(PcpWidth, width_id)
    if width is None or not name.strip() or width.name == name.strip():
        return
    old = width.name
    new = name.strip()
    width.name = new
    _rename_principle_reference(orm.session(), "pw_name", old, new)
    commit()


def _rename_principle_reference(session, field: str | tuple[str, ...], old: str, new: str) -> None:
    """把构件上引用 ``old`` 的原则名改成 ``new``。

    ``field`` 可以是单个字段名，也可以是字段组——围护原则除了普通构件的
    ``pe_name``，还被左右分设构件 / 合槽组员的 ``pe_left_name`` /
    ``pe_right_name`` 按名引用（改名、删除并入时这些引用必须一起跟随，
    否则它们会悬空、计算时静默回退到库中第一条原则）。
    """
    from app.core.models.models import Element

    for name in (field,) if isinstance(field, str) else field:
        for element in session.scalars(select(Element).where(getattr(Element, name) == old)):
            setattr(element, name, new)


def merge_target_enclosure(name: str) -> str | None:
    """删除围护原则时引用的替代去向（原版取“其余原则的最后一条”）。"""
    names = [item.name for item in enclosures() if item.name != name]
    return names[-1] if names else None


def merge_target_foundation(name: str) -> str | None:
    names = [item.name for item in foundations() if item.name != name]
    return names[-1] if names else None


def merge_target_precipitation(name: str) -> str | None:
    names = [item.name for item in precipitations() if item.name != name]
    return names[-1] if names else None


def merge_target_width(name: str) -> str | None:
    names = [item.name for item in width_principles() if item.name != name]
    return names[-1] if names else None


def unique_principle_name(base: str, existing: list[str]) -> str:
    """原则名重名时自动追加数字后缀（原版 mscMslns.ReNameToAdd）。"""
    name = base
    index = 1
    while name in existing:
        name = f"{base}{index}"
        index += 1
    return name


def delete_enclosure(enclosure_id: int, replacement: str | None = None) -> str | None:
    """删除围护原则（原版 mscCtrl.Delete 语义）。

    只剩最后一条时返回提示文案、不删除；删除时所有引用并入 ``replacement``
    原则（缺省取其余原则的最后一条），调用方负责先弹确认框。
    """
    if not orm.is_open():
        return "尚未打开项目。"
    enclosure = orm.session().get(PcpEnclosure, enclosure_id)
    if enclosure is None:
        return None
    if len(enclosures()) <= 1:
        return "至少需要一种沟槽围护原则。"
    target = replacement or merge_target_enclosure(enclosure.name)
    if not target or target == enclosure.name:
        return "找不到可替代引用的围护原则。"
    _rename_principle_reference(orm.session(), _ENCLOSURE_REF_FIELDS, enclosure.name, target)
    orm.session().delete(enclosure)
    commit()
    return None


def delete_foundation(foundation_id: int, replacement: str | None = None) -> str | None:
    """删除地基原则（原版 mscCtrl.Delete 语义），引用并入另一条。"""
    if not orm.is_open():
        return "尚未打开项目。"
    foundation = orm.session().get(PcpFoundation, foundation_id)
    if foundation is None:
        return None
    if len(foundations()) <= 1:
        return "至少需要一种地基处理原则。"
    target = replacement or merge_target_foundation(foundation.name)
    if not target or target == foundation.name:
        return "找不到可替代引用的地基处理原则。"
    _rename_principle_reference(orm.session(), "pf_name", foundation.name, target)
    orm.session().delete(foundation)
    commit()
    return None


def delete_precipitation(precipitation_id: int, replacement: str | None = None) -> str | None:
    """删除降水原则，引用并入另一条。"""
    if not orm.is_open():
        return "尚未打开项目。"
    precipitation = orm.session().get(PcpPrecipitation, precipitation_id)
    if precipitation is None:
        return None
    if len(precipitations()) <= 1:
        return "至少需要一种降水原则。"
    target = replacement or merge_target_precipitation(precipitation.name)
    if not target or target == precipitation.name:
        return "找不到可替代引用的降水原则。"
    _rename_principle_reference(orm.session(), "pp_name", precipitation.name, target)
    orm.session().delete(precipitation)
    commit()
    return None


def delete_width(width_id: int, replacement: str | None = None) -> str | None:
    """删除面宽原则，引用并入另一条。"""
    if not orm.is_open():
        return "尚未打开项目。"
    width = orm.session().get(PcpWidth, width_id)
    if width is None:
        return None
    if len(width_principles()) <= 1:
        return "至少需要一种面宽原则。"
    target = replacement or merge_target_width(width.name)
    if not target or target == width.name:
        return "找不到可替代引用的面宽原则。"
    _rename_principle_reference(orm.session(), "pw_name", width.name, target)
    orm.session().delete(width)
    commit()
    return None


# --------------------------------------------------------------------------- #
# *.spcp 单原则导入/导出（复刻旧版 CMSpcp 菜单，XML 字段与旧版 toXML 一致）
# --------------------------------------------------------------------------- #
_SPCP_PE_ROOT = "mcPcpEnclosure"
_SPCP_PF_ROOT = "mcPcpFoundation"
_SPCP_PP_ROOT = "mcPcpPrecipitation"
_SPCP_PW_ROOT = "mcPcpWidth"
_PRECIPITATION_XML_KEYS = (
    ("wet_soil", "wetsoild"),
    ("light_well", "lightwell"),
    ("jet_well", "jetwell"),
    ("big_well", "bigwell"),
    ("deep_well", "deepwell"),
)
#: 挖填类型字段（v10 起并入挖填降水原则；拼写沿用旧版围护原则）
_EXCAVATION_XML_KEYS = (
    ("excvt", "Excvt", "Ⅲ类土"),
    ("dock_l", "DockL", "中粗砂"),
    ("dock_h", "DockH", "中粗砂"),
    ("cover50", "Cover50", "中粗砂"),
    ("cover", "Cover", "素土"),
)
#: 管顶回填高度（cm，v11 新增）：单独一个数字标签，旧文件缺省按旧材质组合反推
_COVER_H_XML_TAG = "CoverH"


def export_enclosure_spcp(enclosure_id: int, path: str | Path) -> Path:
    """导出围护原则为 *.spcp（v10 起只剩名称与围护做法；降水/面宽/挖填/基础已独立）。"""
    enclosure = orm.session().get(PcpEnclosure, enclosure_id)
    if enclosure is None:
        raise ProjectIoError("围护原则不存在。")
    root = ET.Element(_SPCP_PE_ROOT)
    SubElement(root, "Name").text = enclosure.name
    for work in enclosure.works:
        work_node = SubElement(root, "mcEnclosure")
        SubElement(work_node, "MinDepth").text = _number_text(work.min_depth)
        SubElement(work_node, "eCpntCat").text = work.cpnt_cat
        for level in work.levels:
            level_node = SubElement(work_node, "mcEclsCpnt")
            SubElement(level_node, "name").text = level.name
            SubElement(level_node, "H").text = _number_text(level.h)
            SubElement(level_node, "stepWidth").text = _number_text(level.step_width)
            for component in level.components:
                level_node.append(_component_xml(component))
        waterstop_node = SubElement(work_node, "WSCpnt")
        for component in work.waterstops:
            waterstop_node.append(_component_xml(component))
    return _write_spcp(root, path)


def export_foundation_spcp(foundation_id: int, path: str | Path) -> Path:
    """导出地基处理原则为 *.spcp（v10 起含管道基础：砼基础开关 / 角度 / 垫层）。"""
    foundation = orm.session().get(PcpFoundation, foundation_id)
    if foundation is None:
        raise ProjectIoError("地基处理原则不存在。")
    root = ET.Element(_SPCP_PF_ROOT)
    SubElement(root, "Name").text = foundation.name
    SubElement(root, "ConFound").text = "true" if foundation.con_found else "false"
    SubElement(root, "FoundAngle").text = str(foundation.found_angle)
    cushion = root.makeelement("Cush", {})
    for item in foundation.cushions:
        replacement = SubElement(cushion, "msReplacement")
        SubElement(replacement, "Name").text = item.name
        SubElement(replacement, "H").text = _number_text(item.h)
    root.append(cushion)
    for item in foundation.replacements:
        replacement = SubElement(root, "msReplacement")
        SubElement(replacement, "Name").text = item.name
        SubElement(replacement, "H").text = _number_text(item.h)
    foundation_node = SubElement(root, "Foundation")
    for component in foundation.components:
        foundation_node.append(_component_xml(component))
    return _write_spcp(root, path)


def export_precipitation_spcp(precipitation_id: int, path: str | Path) -> Path:
    """导出挖填降水原则为 *.spcp（井型 + v10 起并入的挖填类型，拼写沿用旧版）。

    井型仍按旧版五个标签（``"深度|间隔|侧数"``）写出：v13 起原则内部是措施行 +
    公式构件，这里按措施还原成旧格式（间隔 / 侧数取参数 A / B），保证与 1.0 /
    旧 2.0 的 spcp 互认；公式与自定义参数不进 spcp（旧格式没有承载位置）。
    """
    from app.services.precipitation import well_strings

    precipitation = orm.session().get(PcpPrecipitation, precipitation_id)
    if precipitation is None:
        raise ProjectIoError("降水原则不存在。")
    root = ET.Element(_SPCP_PP_ROOT)
    SubElement(root, "Name").text = precipitation.name
    values = well_strings(precipitation)
    for field, tag in _PRECIPITATION_XML_KEYS:
        SubElement(root, tag).text = values.get(field, "0|0|0")
    for field, tag, _default in _EXCAVATION_XML_KEYS:
        SubElement(root, tag).text = getattr(precipitation, field)
    SubElement(root, _COVER_H_XML_TAG).text = _number_text(precipitation.cover_h)
    return _write_spcp(root, path)


def export_width_spcp(width_id: int, path: str | Path) -> Path:
    """导出面宽原则为 *.spcp（面宽独立成原则后的 XML；宽度表按管径档行列表）。"""
    width = orm.session().get(PcpWidth, width_id)
    if width is None:
        raise ProjectIoError("面宽原则不存在。")
    root = ET.Element(_SPCP_PW_ROOT)
    SubElement(root, "Name").text = width.name
    SubElement(root, "grooveWidth").text = width.groove_width
    SubElement(root, "EncasedWidth").text = _number_text(width.encased_width or 0.0)
    SubElement(root, "BoxGalleryWidth").text = _number_text(width.box_gallery_width or 0.0)
    for kind, tag in (("work", "WorkWidth"), ("groove_b", "GrooveB")):
        container = SubElement(root, tag)
        tables: dict[str, list[tuple[int, float]]] = {}
        for row in width.items:
            if row.kind != kind or row.pipe_type in ("包封埋管", "箱涵-管廊"):
                continue  # 单值类别挂在原则字段上，不进表
            tables.setdefault(row.pipe_type, []).append(
                (int(row.dn or 0), float(row.width or 0.0))
            )
        for pipe_type in sorted(tables):
            category_node = SubElement(container, pipe_type)
            for dn, value in sorted(tables[pipe_type]):
                row_node = SubElement(category_node, "Row")
                row_node.set("DN", str(dn))
                row_node.set("Width", _number_text(value))
    return _write_spcp(root, path)


def import_spcp(path: str | Path) -> tuple[str, str]:
    """导入 *.spcp，返回 (kind, 新原则名)；kind 为 enclosure/foundation/precipitation/width。

    旧版 mcPcpEnclosure 文件里的降水/宽度表随导入拆成同名降水/面宽原则；
    原则名与现有原则重名时自动加后缀。
    """
    source = Path(path)
    try:
        root = ET.parse(source).getroot()
    except ET.ParseError as error:
        raise ProjectIoError(f"原则文件不是有效的 XML：{error}") from error
    # 延迟 import：.spcp 单原则导入走 legacy_migration（架构约束同 open_legacy_project）
    from app.services import legacy_migration
    from app.services.atlas import component_library

    library = component_library()
    session = orm.session()
    if root.tag == _SPCP_PE_ROOT:
        legacy = legacy_migration._parse_enclosure(root, "")
        legacy.name = unique_principle_name(legacy.name, enclosure_names())
        enclosure = legacy_migration.write_legacy_enclosure(session, legacy, library,
                                                            order_no=next_order_no(PcpEnclosure))
        commit()
        return "enclosure", enclosure.name
    if root.tag == _SPCP_PF_ROOT:
        name, replacements, component, pipe_base = legacy_migration._parse_foundation(root)
        name = unique_principle_name(name, foundation_names())
        foundation = legacy_migration.write_legacy_foundation(
            session, (name, replacements, component), library,
            order_no=next_order_no(PcpFoundation), pipe_base=pipe_base,
        )
        commit()
        return "foundation", foundation.name
    if root.tag == _SPCP_PP_ROOT:
        from app.services.precipitation import measures_from_well_strings

        name = unique_principle_name(_text_of(root, "Name", "导入挖填降水原则"), precipitation_names())
        precipitation = PcpPrecipitation(name=name, order_no=next_order_no(PcpPrecipitation))
        # 旧格式的五个井型标签（"深度|间隔|侧数"）→ 措施行 + 默认公式
        measures_from_well_strings(
            precipitation,
            {
                field: _text_of(root, tag, "0|0|0")
                for field, tag in _PRECIPITATION_XML_KEYS
            },
        )
        for field, tag, default in _EXCAVATION_XML_KEYS:
            setattr(precipitation, field, _text_of(root, tag, default))
        # 旧版 spcp 没有 CoverH：按四个材质字段反推管顶以上高度（cm）
        cover_h = root.find(_COVER_H_XML_TAG)
        try:
            precipitation.cover_h = (
                float((cover_h.text or "").strip())
                if cover_h is not None and (cover_h.text or "").strip()
                else dock_cover_h_for(
                    precipitation.dock_l, precipitation.dock_h,
                    precipitation.cover50, precipitation.cover,
                )
            )
        except ValueError:
            precipitation.cover_h = DOCK_COVER_H_DEFAULT
        session.add(precipitation)
        commit()
        return "precipitation", precipitation.name
    if root.tag == _SPCP_PW_ROOT:
        name = unique_principle_name(_text_of(root, "Name", "导入面宽原则"), width_names())
        width = PcpWidth(
            name=name,
            groove_width=_text_of(root, "grooveWidth", GROOVE_WIDTH_WORK),
            order_no=next_order_no(PcpWidth),
        )
        session.add(width)
        session.flush()
        # 单值字段：新节点显式读，旧文件的 包封埋管/箱涵-管廊 dn0 行迁出为字段
        encased = _text_of(root, "EncasedWidth", "")
        box_gallery = _text_of(root, "BoxGalleryWidth", "")
        for kind, tag in (("work", "WorkWidth"), ("groove_b", "GrooveB")):
            container = root.find(tag)
            if container is None:
                continue
            for category_node in container:
                rows: list[tuple[int, float]] = []
                legacy_values: dict[str, float] = {}
                for node in category_node:
                    if node.tag == "Row":
                        try:
                            rows.append(
                                (
                                    int(node.get("DN") or 0),
                                    float(node.get("Width") or 0.0),
                                )
                            )
                        except ValueError:
                            continue
                    else:
                        dn_text = node.tag.lstrip("d")
                        try:
                            legacy_values[dn_text] = float(node.text or 0)
                        except ValueError:
                            continue
                if category_node.tag in ("包封埋管", "箱涵-管廊"):
                    # 旧版 spcp：单值类别行迁出为原则字段（首个非零宽度）
                    value = next((v for _dn, v in sorted(legacy_values.items()) if v > 0), 0.0)
                    if kind == "work" and value > 0:
                        if category_node.tag == "包封埋管":
                            encased = encased or _number_text(value)
                        else:
                            box_gallery = box_gallery or _number_text(value)
                    continue
                if not rows and legacy_values:
                    rows = [(int(dn), value) for dn, value in sorted(legacy_values.items())]
                for dn, value in sorted(rows):
                    session.add(
                        WidthItem(
                            width_id=width.id,
                            pipe_type=category_node.tag,
                            dn=dn,
                            width=value,
                            kind=kind,
                            order_no=0,
                        )
                    )
        if encased:
            width.encased_width = float(encased)
        if box_gallery:
            width.box_gallery_width = float(box_gallery)
        commit()
        return "width", width.name
    raise ProjectIoError("不是有效的原则文件（无法识别的根元素）。")


def _text_of(node: ET.Element, tag: str, default: str = "") -> str:
    child = node.find(tag)
    return child.text.strip() if child is not None and child.text else default


def _component_xml(component: Component) -> ET.Element:
    node = ET.Element("mcComponent")
    SubElement(node, "Name").text = f"{component.name}|{component.formula or ''}"
    for param in component.params:
        SubElement(node, param.key).text = param.value or ""
    return node


def _write_spcp(root: ET.Element, path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(root)
    body = ET.tostring(root, encoding="unicode")
    text = '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n' + body
    target.write_text(text, encoding="utf-8")
    return target


def _number_text(value) -> str:
    number = float(value)
    return f"{number:g}"


# --------------------------------------------------------------------------- #
# 备份
# --------------------------------------------------------------------------- #
def backup_count(path: str | Path) -> int:
    """该工程已有的备份份数（只统计它自己的备份目录）。"""
    return len(_backup_files(Path(path)))


def create_backup() -> Path | None:
    """把当前工程文件复制到软件数据目录的备份文件夹，并只保留最近 20 份。

    目标：``<软件数据目录>\\Backup\\<工程名>_<路径摘要>\\<工程名>_yyMMdd_HHmmss.stn2``。
    """
    path = _original_path
    if path is None or not path.exists():
        return None
    target = _next_backup_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
    _prune_backups(path)
    return target


def _next_backup_path(path: Path) -> Path:
    folder = backup_dir(path)
    stamp = datetime.now().strftime("%y%m%d_%H%M%S")
    candidate = folder / f"{path.stem}_{stamp}{path.suffix}"
    counter = 1
    while candidate.exists():
        candidate = folder / f"{path.stem}_{stamp}_{counter}{path.suffix}"
        counter += 1
    return candidate


def _backup_files(path: Path) -> list[Path]:
    """本工程目录下的备份文件（按文件名时间戳升序）。

    不用 glob：工程名里合法的 ``[`` / ``*`` 等字符会被当成通配符。
    """
    folder = backup_dir(path)
    if not folder.is_dir():
        return []
    prefix = f"{path.stem}_"
    return sorted(
        (
            item
            for item in folder.iterdir()
            if item.is_file()
            and item.name.startswith(prefix)
            and item.suffix == path.suffix
        ),
        key=lambda item: item.name,
    )


def _prune_backups(path: Path) -> None:
    """本工程的备份只保留最近 BACKUP_KEEP 份（按文件名时间戳排序）。"""
    for stale in _backup_files(path)[:-BACKUP_KEEP]:
        try:
            stale.unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# 内部
# --------------------------------------------------------------------------- #
def _ensure_basic_info() -> None:
    """老文件或异常文件缺 basic_info 行时补一行，避免界面取不到工程名。"""
    session = orm.session()
    if session.get(BasicInfo, 1) is None:
        session.add(BasicInfo(id=1))
        orm.commit()


def _seed_default_principles(session, spec: NewProjectSpec) -> None:
    """新工程按向导选定的名称建默认原则（复刻旧版构造函数的初始状态）。

    围护 / 地基 / 挖填降水 / 面宽 v10 起各司其职：围护只带围护做法，管道基础
    与垫层挂在地基原则下，挖填类型与降水井型挂在挖填降水原则下，宽度表挂在
    面宽原则下。
    """
    library = component_library()
    work_widths, groove_bs = default_width_tables()

    enclosure = PcpEnclosure(
        name=spec.enclosure_name or "默认围护原则",
        order_no=0,
    )
    session.add(enclosure)
    session.flush()
    new_enclosure_work(session, enclosure, library, order_no=0)

    foundation = PcpFoundation(
        name=spec.foundation_name or "默认地基原则",
        con_found=bool(spec.foundation_con_found),
        found_angle=int(spec.foundation_found_angle),
        order_no=0,
    )
    foundation.cushions.append(FoundationCushion(name="中粗砂", h=200.0, order_no=0))
    session.add(foundation)
    session.flush()
    attach_foundation_component(session, foundation, library)

    precipitation = PcpPrecipitation(
        name=spec.precipitation_name or "默认挖填原则",
        excvt=spec.precipitation_excvt or "Ⅲ类土",
        order_no=0,
    )
    from app.services.precipitation import apply_default_measures

    apply_default_measures(precipitation)
    session.add(precipitation)

    width = PcpWidth(name=spec.width_name or "默认面宽原则", order_no=0)
    session.add(width)
    session.flush()
    seed_width_tables(session, width, work_widths, groove_bs)


# --------------------------------------------------------------------------- #
# 原则结构装配（新建向导与原则编辑器共用）
# --------------------------------------------------------------------------- #
def component_library():
    """构件库（Ei/WSi/Fi，见 services.atlas）。"""
    from app.services.atlas import component_library as _load

    return _load()


def default_width_tables():
    """默认工作面 / 沟槽宽度表（按管径分档整表矩阵，见 services.atlas.default_width_tables）。"""
    from app.services.atlas import default_width_tables as _load

    return _load()


def component_from_template(session, library, group: str, name: str, **owner) -> Component:
    """把构件库条目复制成一条 Component（含参数），挂在 owner 外键上。"""
    template = library.template(group, name)
    if template is None:
        names = library.names(group)
        template = library.template(group, names[0]) if names else None
    component = Component(
        name=template.name if template else (name or ""),
        formula=template.describe if template else "",
        **owner,
    )
    if template is not None:
        for key, (display, value) in template.params.items():
            component.params.append(ComponentParam(key=key, value=f"{display}|{value}"))
    session.add(component)
    session.flush()
    return component


def new_enclosure_work(
    session,
    enclosure: PcpEnclosure,
    library,
    *,
    min_depth: float = 0.0,
    level_name: str | None = None,
    waterstop_name: str | None = None,
    order_no: int = 0,
) -> EnclosureWork:
    """给围护原则新增一条做法（旧版 mcPcpEnclosure.Add(new mcEnclosure())）。"""
    ei_names = library.names("Ei")
    ws_names = library.names("WSi")
    level_name = level_name or (ei_names[0] if ei_names else "放坡")
    waterstop_name = waterstop_name or (ws_names[0] if ws_names else "无")
    work = EnclosureWork(
        enclosure_id=enclosure.id,
        min_depth=min_depth,
        cpnt_cat=level_name,
        order_no=order_no,
    )
    session.add(work)
    session.flush()

    level = EnclosureLevel(work_id=work.id, name=level_name, h=-1.0, step_width=1.0, order_no=0)
    session.add(level)
    session.flush()
    component_from_template(session, library, "Ei", level_name, enclosure_level_id=level.id)
    component_from_template(session, library, "WSi", waterstop_name, enclosure_work_id=work.id)
    return work


def set_work_category(session, work: EnclosureWork, library, category: str) -> None:
    """切换做法的围护类型（旧版 mcEnclosure.setECpnt，FormPE ColEclsCat）。

    清空做法原有分级，按构件库模板重建一级（级高 -1 均分、平台宽 1）；
    选“多级围护”时一级取库第一项（旧版 Ecpnti.First().Key，进入做法编辑再分级）。
    级列表直接按 DB 查（会话 expire_on_commit=False，work.levels 集合可能陈旧），
    结束时 expire(work) 让 levels 集合与重建结果一致。
    """
    level_name = category
    if category == MULTI_LEVEL_TEXT or library.template("Ei", level_name) is None:
        ei_names = library.names("Ei")
        level_name = ei_names[0] if ei_names else "放坡"
    for level in session.scalars(
        select(EnclosureLevel).where(EnclosureLevel.work_id == work.id)
    ):
        session.delete(level)
    session.flush()
    work.cpnt_cat = category
    session.add(
        EnclosureLevel(work_id=work.id, name=level_name, h=-1.0, step_width=1.0, order_no=0)
    )
    session.flush()
    component_from_template(session, library, "Ei", level_name, enclosure_level_id=_last_level_id(session, work.id))
    session.expire(work)


def _last_level_id(session, work_id: int) -> int:
    """做法下最新一级的 id（重建后仅此一级）。"""
    return session.scalar(
        select(EnclosureLevel.id).where(EnclosureLevel.work_id == work_id).order_by(EnclosureLevel.id.desc())
    )


def seed_width_tables(session, width: PcpWidth, work_widths: dict, groove_bs: dict) -> None:
    """把工作面 / 沟槽宽度默认表写进面宽原则（管径档行列表，见 services.atlas.default_width_tables）。

    单值类别（包封埋管 / 箱涵-管廊）不进表：由调用方按
    :func:`app.services.atlas.default_special_widths` 写原则字段。
    """
    for kind, table in (("work", work_widths), ("groove_b", groove_bs)):
        for category_index, (category, rows) in enumerate(table.items()):
            for dn_index, (dn, value) in enumerate(rows):
                session.add(
                    WidthItem(
                        width_id=width.id,
                        pipe_type=category,
                        dn=int(dn),
                        width=float(value or 0.0),
                        kind=kind,
                        order_no=category_index * 100 + dn_index,
                    )
                )


def attach_foundation_component(session, foundation: PcpFoundation, library, name: str | None = None) -> Component:
    """给地基原则挂特殊地基构件（旧版 Fcpnti 第一项，默认“无”）。"""
    names = library.names("Fi")
    return component_from_template(
        session, library, "Fi", name or (names[0] if names else "无"), foundation_id=foundation.id
    )
