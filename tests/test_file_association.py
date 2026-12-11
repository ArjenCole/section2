"""`.stn2` 文件关联与文件图标测试。

注册表写入用 monkeypatch 截住，不在测试机真实注册表里留东西；图标复制走
``SECTION2_DATA_DIR`` 指向的临时目录（见 tests/conftest.py）。
"""

from __future__ import annotations

import struct
import sys
from pathlib import Path

import app  # noqa: F401  # ICU 预加载必须先于 PySide6

from app.core.paths import app_data_dir
from app.services import file_association


def _ico_sizes(path: Path) -> list[tuple[int, int]]:
    data = path.read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert reserved == 0 and kind == 1
    sizes = []
    for index in range(count):
        offset = 6 + index * 16
        width, height = data[offset], data[offset + 1]
        sizes.append((width or 256, height or 256))
    return sizes


def test_stn2_icon_asset_is_multi_size_ico() -> None:
    icon = file_association.icon_source_path()
    assert icon.is_file(), f"缺少 .stn2 文件图标：{icon}"
    sizes = _ico_sizes(icon)
    assert (256, 256) in sizes
    assert (32, 32) in sizes
    assert (16, 16) in sizes
    assert len(sizes) >= 5
    # 不是 1.0 图标的简单复制：2.0 用的是单独设计的金色版本图标
    assert icon.read_bytes() != icon.with_name("legacy_stn.ico").read_bytes()


def test_stn2_icon_is_readable_by_qt(qapp) -> None:
    """Qt 能读出金色 .stn2 图标（资源管理器用的也是同一份 ICO 容器）。"""
    from PySide6.QtGui import QIcon

    icon = QIcon(str(file_association.icon_source_path()))
    assert not icon.isNull()
    pixmap = icon.pixmap(256, 256)
    assert not pixmap.isNull()

    # 图标里要有金色标识；不能再出现鲜艳的蓝色圆形角标
    # （蓝色右下角标容易和网盘“正在同步”状态图标混淆）
    image = pixmap.toImage()
    size = 256
    gold = vivid = 0
    for y in range(size):
        for x in range(size):
            color = image.pixelColor(x, y)
            if color.alpha() < 200:
                continue
            if (
                color.red() > 140
                and color.green() > 90
                and color.blue() < 140
                and color.red() > color.blue() + 30
            ):
                gold += 1
            if color.blue() > 180 and color.red() < 100 and color.green() < 150:
                vivid += 1
    assert gold > 500
    assert vivid < 10


def test_ensure_icon_copies_into_app_data_dir() -> None:
    source = file_association.icon_source_path()
    target = file_association.ensure_icon()

    assert target.is_file()
    assert target.parent == app_data_dir() / "file_icons"
    assert target.name.startswith("section2-stn2-")  # 文件名带内容摘要
    assert target.read_bytes() == source.read_bytes()


def test_association_entries_target_stn2_and_current_app() -> None:
    command = '"C:\\Program Files\\Section2\\Section2.exe" "%1"'
    icon = Path(r"C:\Users\测试\AppData\Roaming\Section2\file_icons\section2-stn2.ico")

    entries = file_association.association_entries(command, icon)

    extension = entries[r"Software\Classes\.stn2"]
    assert extension[""] == file_association.PROG_ID
    assert extension["Content Type"] == file_association.CONTENT_TYPE

    # 扩展名键上直接写图标和打开命令（不依赖旧资源管理器解析 ProgID）
    assert entries[r"Software\Classes\.stn2\DefaultIcon"][""] == f'"{icon}",0'
    assert (
        entries[r"Software\Classes\.stn2\shell\open\command"][""] == command
    )

    prog = entries[rf"Software\Classes\{file_association.PROG_ID}"]
    assert prog[""] == file_association.FILE_TYPE_NAME

    default_icon = entries[
        rf"Software\Classes\{file_association.PROG_ID}\DefaultIcon"
    ][""]
    assert default_icon == f'"{icon}",0'

    open_command = entries[
        rf"Software\Classes\{file_association.PROG_ID}\shell\open\command"
    ][""]
    assert open_command == command

    # “默认应用”设置页 / 打开方式列表里也能找到本程序
    assert (
        entries[r"Software\RegisteredApplications"][file_association.APP_NAME]
        == file_association.CAPABILITIES_KEY
    )
    capabilities = entries[file_association.CAPABILITIES_KEY]
    assert capabilities["ApplicationName"] == file_association.APP_DISPLAY_NAME
    assert capabilities["ApplicationIcon"] == f'"{icon}",0'
    assert (
        entries[rf"{file_association.CAPABILITIES_KEY}\FileAssociations"][".stn2"]
        == file_association.PROG_ID
    )
    assert (
        entries[
            r"Software\Microsoft\Windows\CurrentVersion\Explorer"
            r"\FileExts\.stn2\OpenWithProgids"
        ][file_association.PROG_ID]
        == ""
    )


def test_clear_user_choice_reports_result(monkeypatch) -> None:
    """UserChoice 清理：不存在 / 被系统保护 / 删除成功三种结果。"""

    class _FakeWinreg:
        HKEY_CURRENT_USER = object()

        def __init__(self, error=None):
            self.error = error
            self.deleted: list[str] = []

        def DeleteKey(self, _root, path):
            self.deleted.append(path)
            if self.error is not None:
                raise self.error

    missing = _FakeWinreg(FileNotFoundError())
    monkeypatch.setitem(sys.modules, "winreg", missing)
    assert file_association._clear_user_choice() == (False, False)
    assert missing.deleted[-1].endswith(r"FileExts\.stn2\UserChoice")

    protected = _FakeWinreg(PermissionError())
    monkeypatch.setitem(sys.modules, "winreg", protected)
    assert file_association._clear_user_choice() == (True, False)

    removed = _FakeWinreg()
    monkeypatch.setitem(sys.modules, "winreg", removed)
    assert file_association._clear_user_choice() == (True, True)


def test_associate_writes_entries_and_notifies_shell(monkeypatch) -> None:
    written: dict[str, dict[str, str]] = {}
    notified: list[bool] = []

    monkeypatch.setattr(
        file_association,
        "application_command",
        lambda: '"C:\\Apps\\Section2.exe" "%1"',
    )
    monkeypatch.setattr(
        file_association,
        "_write_entries",
        lambda entries: written.update(entries),
    )
    # 不碰测试机真实注册表里的 .stn2 UserChoice
    monkeypatch.setattr(
        file_association,
        "_clear_user_choice",
        lambda: (True, False),
    )
    monkeypatch.setattr(
        file_association,
        "_notify_shell",
        lambda: notified.append(True),
    )

    result = file_association.associate()

    assert result.command == '"C:\\Apps\\Section2.exe" "%1"'
    assert result.icon_path.is_file()
    assert result.user_choice_existed is True
    assert result.user_choice_cleared is False
    assert written[r"Software\Classes\.stn2"][""] == file_association.PROG_ID
    assert notified == [True]


def test_application_command_for_frozen_app(monkeypatch) -> None:
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\Apps\Section2\Section2.exe")

    assert file_association.application_command() == r'"C:\Apps\Section2\Section2.exe" "%1"'


def test_application_command_for_dev_runs_main_script(monkeypatch) -> None:
    monkeypatch.delattr(sys, "frozen", raising=False)

    command = file_association.application_command()

    assert "main.py" in command
    assert command.endswith('"%1"')


def test_help_menu_has_association_action(qapp) -> None:
    """帮助菜单里有「关联 .stn2 项目文件…」入口，文件菜单里不再放。"""
    from app.views.main_window import MainWindow

    window = MainWindow()
    try:
        assert "关联 .stn2 项目文件" in window._act_associate.text()
        menubar = (
            window.menuBar() if window._title_bar is None else window._title_bar.menu_bar
        )
        help_menu = next(
            action.menu()
            for action in menubar.actions()
            if action.text().startswith("帮助")
        )
        file_menu = next(
            action.menu()
            for action in menubar.actions()
            if action.text().startswith("文件")
        )
        assert window._act_associate in help_menu.actions()
        assert window._act_associate not in file_menu.actions()
    finally:
        window.close()
        qapp.processEvents()
