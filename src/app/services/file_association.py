"""Windows 文件关联：把 ``.stn2`` 指向本程序，并安装专用的文件图标。

1.0 版启动时会检测 ``.stn`` 是否关联到本程序，未关联就弹窗询问，然后把
``Res\\sFile.ico`` 写进 ``.stn`` 的 ``DefaultIcon``。2.0 把这件事改成菜单里的
显式入口（文件 → 关联 .stn2 工程文件…），原因：

* 每次启动都弹窗打扰用户；
* 2.0 的工程后缀已经改成 ``.stn2``，不能覆盖 1.0 的 ``.stn`` 关联；
* 2.0 需要自己的文件图标（设计稿 ``resources/icons/stn2.ico``，金色 .stn2 标识）。

注册表写在 ``HKEY_CURRENT_USER\\Software\\Classes`` 下（不需要管理员权限，
只影响当前用户），写完调用 ``SHChangeNotify(SHCNE_ASSOCCHANGED)`` 让资源
管理器刷新关联和图标。Windows 10/11 的默认程序还会优先看
``FileExts\\.stn2\\UserChoice``，因此关联时会 best-effort 删除它，让本程序
真正成为默认打开程序；系统保护导致删不掉时由界面提示用户手动选择。
非 Windows 平台直接报“不支持”，不碰任何系统设置。
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import shutil
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from app.core.paths import app_data_dir, resources_dir
from app.core.version import APP_DISPLAY_NAME, APP_NAME, PROJECT_SUFFIX

#: 文件类型 ProgID（每个扩展名一个，避免和 1.0 的 .stn 关联混用）
PROG_ID = "Section2.Project"
#: 资源管理器“类型”列显示的名称
FILE_TYPE_NAME = "Section 2.0 工程文件"
#: MIME 内容类型（写进 .stn2 键的 Content Type）
CONTENT_TYPE = "application/x-section2-project"
#: 安装到用户数据目录的图标文件名
ICON_FILE_NAME = "section2-stn2.ico"
#: 随程序分发的 .stn2 图标（相对 resources 目录）
_ICON_RESOURCE = ("icons", "stn2.ico")
#: “默认应用”里显示的应用名 / 说明（RegisteredApplications → Capabilities）
CAPABILITIES_KEY = rf"Software\{APP_NAME}\Capabilities"
APPLICATION_DESCRIPTION = "线性工程（市政管道）工程量计算软件"

_SHCNE_ASSOCCHANGED = 0x08000000
_SHCNF_IDLIST = 0x0000
_SHCNF_FLUSH = 0x1000


class FileAssociationError(RuntimeError):
    """文件关联失败（图标缺失、注册表不可写、平台不支持等）。"""


@dataclass(frozen=True)
class AssociationResult:
    """一次成功关联的结果（界面用来展示命令、图标路径与默认程序状态）。"""

    command: str
    icon_path: Path
    prog_id: str = PROG_ID
    #: 系统里原本是否已有 .stn2 的 UserChoice（用户手动选过默认程序）
    user_choice_existed: bool = False
    #: 是否成功清掉旧的 UserChoice；False 且 existed=True 表示系统不让程序改默认
    user_choice_cleared: bool = False


def is_supported() -> bool:
    """当前平台是否支持写 Windows 文件关联。"""
    return os.name == "nt"


def icon_source_path() -> Path:
    """随程序分发的 .stn2 图标路径。"""
    return resources_dir().joinpath(*_ICON_RESOURCE)


def icon_target_path() -> Path:
    """安装到用户数据目录的图标路径（注册表引用这个稳定路径）。

    文件名带图标内容摘要（``section2-stn2-<hash>.ico``）：图标一换，路径就变，
    资源管理器不会继续用旧路径的缓存图标，也不会和正在被占用的旧文件冲突。
    不能直接引用安装目录里的 resources：程序升级 / 换目录 / 只读安装时，
    注册表里的图标路径会失效。复制到 ``<软件数据目录>\\file_icons`` 后，
    即使程序目录变化，资源管理器仍能找到图标。
    """
    source = icon_source_path()
    if source.is_file():
        digest = hashlib.blake2b(source.read_bytes(), digest_size=4).hexdigest()
        name = f"section2-stn2-{digest}.ico"
    else:
        name = ICON_FILE_NAME
    return app_data_dir() / "file_icons" / name


def ensure_icon() -> Path:
    """把随程序分发的 .stn2 图标复制到用户数据目录，返回目标路径。"""
    source = icon_source_path()
    if not source.is_file():
        raise FileAssociationError(
            f"找不到 .stn2 文件图标：{source}\n"
            "安装包可能不完整，请重新安装软件。"
        )
    target = icon_target_path()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        # 摘要名相同 = 内容相同：已有文件直接复用，避免重复写被占用的文件
        if not target.is_file() or target.read_bytes() != source.read_bytes():
            shutil.copyfile(source, target)
    except PermissionError:
        # 极少数情况下目标仍被资源管理器占用：换一个时间戳文件名保证新图标生效
        fallback = target.with_name(
            f"{target.stem}-{time.time_ns()}{target.suffix}"
        )
        try:
            shutil.copyfile(source, fallback)
        except OSError as error:
            raise FileAssociationError(
                f"无法安装 .stn2 文件图标：{fallback}\n{error}"
            ) from error
        target = fallback
    except OSError as error:
        raise FileAssociationError(
            f"无法安装 .stn2 文件图标：{target}\n{error}"
        ) from error
    return target


def application_command() -> str:
    """注册表 ``shell\\open\\command`` 要写的命令行（``%1`` 为文件路径）。

    打包版直接指向 ``Section2.exe``；开发环境指向当前解释器 + ``main.py``，
    优先用 ``pythonw.exe`` 避免打开工程时闪出一个控制台窗口。
    """
    executable = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return f'"{executable}" "%1"'

    script = Path(__file__).resolve().parents[1] / "main.py"
    if not script.is_file():
        raise FileAssociationError(f"找不到程序入口：{script}")
    if os.name == "nt":
        pythonw = executable.with_name("pythonw.exe")
        if pythonw.is_file():
            executable = pythonw
    return f'"{executable}" "{script}" "%1"'


def application_display_path() -> str:
    """给确认对话框展示的程序路径（开发环境同时显示解释器和入口脚本）。"""
    executable = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return str(executable)
    script = Path(__file__).resolve().parents[1] / "main.py"
    return f"{executable}  {script}"


def association_entries(command: str, icon_path: str | Path) -> dict[str, dict[str, str]]:
    """构造要写入的注册表项（纯数据，便于测试时不碰真实注册表）。

    键是 ``HKCU`` 下的完整子键路径，值名 → 值。空字符串值名是默认值。
    """
    icon_value = f'"{Path(icon_path)}",0'
    extension_key = rf"Software\Classes\{PROJECT_SUFFIX}"
    prog_key = rf"Software\Classes\{PROG_ID}"
    file_exts_key = (
        rf"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\{PROJECT_SUFFIX}"
    )
    return {
        # 扩展名 → ProgID；同时在扩展名键上直接写图标和打开命令，
        # 兼容那些不按 ProgID 解析 DefaultIcon 的旧资源管理器。
        extension_key: {
            "": PROG_ID,
            "Content Type": CONTENT_TYPE,
            "PerceivedType": "document",
        },
        rf"{extension_key}\DefaultIcon": {
            "": icon_value,
        },
        rf"{extension_key}\shell\open\command": {
            "": command,
        },
        rf"{extension_key}\OpenWithProgids": {
            PROG_ID: "",
        },
        # “打开方式”列表里也放一份，方便用户手动切换
        rf"{file_exts_key}\OpenWithProgids": {
            PROG_ID: "",
        },
        # ProgID 本体：类型名 + 默认图标 + 打开命令
        prog_key: {
            "": FILE_TYPE_NAME,
            "FriendlyTypeName": FILE_TYPE_NAME,
        },
        rf"{prog_key}\DefaultIcon": {
            "": icon_value,
        },
        rf"{prog_key}\shell\open\command": {
            "": command,
        },
        # “默认应用”设置页里能看到本程序（Capabilities）
        r"Software\RegisteredApplications": {
            APP_NAME: CAPABILITIES_KEY,
        },
        CAPABILITIES_KEY: {
            "ApplicationName": APP_DISPLAY_NAME,
            "ApplicationDescription": APPLICATION_DESCRIPTION,
            "ApplicationIcon": icon_value,
        },
        rf"{CAPABILITIES_KEY}\FileAssociations": {
            PROJECT_SUFFIX: PROG_ID,
        },
    }


def _write_entries(entries: dict[str, dict[str, str]]) -> None:
    """把 ``association_entries`` 的结果写进当前用户注册表。"""
    import winreg

    try:
        for subkey, values in entries.items():
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_WRITE
            ) as key:
                for name, value in values.items():
                    winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
    except OSError as error:
        raise FileAssociationError(f"写入注册表失败：{error}") from error


def _clear_user_choice() -> tuple[bool, bool]:
    """删除 ``.stn2`` 的 UserChoice（用户手动选过的默认程序）。

    返回 ``(原本是否存在, 是否删除成功)``。Windows 10/11 的默认程序由
    ``FileExts\\.stn2\\UserChoice`` 优先决定；只写 ``HKCU\\Software\\Classes``
    而不清掉它时，用户之前选过的程序仍会继续生效。这里做 best-effort 删除：
    系统保护 / 权限不足时返回 ``(True, False)``，界面会提示用户手动切换。
    """
    import winreg

    key_path = (
        rf"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts"
        rf"\{PROJECT_SUFFIX}\UserChoice"
    )
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key_path)
    except FileNotFoundError:
        return False, False
    except OSError:
        return True, False
    return True, True


def _notify_shell() -> None:
    """通知资源管理器关联 / 图标已变化（不杀 explorer，不强制注销）。"""
    if os.name != "nt":
        return
    try:
        shell32 = ctypes.windll.shell32
        shell32.SHChangeNotify.argtypes = [
            ctypes.c_long,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        shell32.SHChangeNotify.restype = None
        shell32.SHChangeNotify(
            _SHCNE_ASSOCCHANGED,
            _SHCNF_IDLIST | _SHCNF_FLUSH,
            None,
            None,
        )
    except Exception:  # noqa: BLE001 - 通知失败不影响注册表已经写入
        pass


def associate() -> AssociationResult:
    """执行 .stn2 文件关联：安装图标 → 写注册表 → 清旧默认 → 刷新资源管理器。"""
    if not is_supported():
        raise FileAssociationError("文件关联功能目前只支持 Windows。")
    icon = ensure_icon()
    command = application_command()
    _write_entries(association_entries(command, icon))
    # 注册表项写成功后再清 UserChoice：失败也不会让用户失去原来的默认程序
    user_choice_existed, user_choice_cleared = _clear_user_choice()
    _notify_shell()
    return AssociationResult(
        command=command,
        icon_path=icon,
        user_choice_existed=user_choice_existed,
        user_choice_cleared=user_choice_cleared,
    )


def is_associated() -> bool:
    """当前用户是否已经把 .stn2 关联到本程序（命令行完全一致才算）。"""
    if not is_supported():
        return False
    import winreg

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            rf"Software\Classes\{PROG_ID}\shell\open\command",
        ) as key:
            value, _kind = winreg.QueryValueEx(key, "")
    except OSError:
        return False
    try:
        expected = application_command()
    except FileAssociationError:
        return False
    return str(value).strip().casefold() == expected.strip().casefold()
