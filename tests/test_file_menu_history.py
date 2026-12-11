"""文件菜单分组与「历史保存记录」行为。

- 最近打开记录 | 保存 / 另存为 / 历史保存记录 | 导出 Excel | 关闭项目 / 退出
- 打开工程只进「最近打开记录」，显式保存 / 另存为才进「历史保存记录」
"""

from __future__ import annotations

from app.core import config
from app.core.event_bus import bus


def _file_menu(window):
    menubar = window.menuBar() if window._title_bar is None else window._title_bar.menu_bar
    return next(
        action.menu() for action in menubar.actions() if action.text().startswith("文件")
    )


def _texts(menu) -> list[str]:
    return [action.text() for action in menu.actions()]


def test_file_menu_groups_and_labels(qapp) -> None:
    from app.views.main_window import MainWindow

    window = MainWindow()
    try:
        labels = _texts(_file_menu(window))
        assert labels == [
            "新建项目(&N)",
            "打开项目(&O)…",
            "最近打开记录(&R)",
            "",
            "保存(&S)",
            "另存为(&A)…",
            "历史保存记录(&H)",
            "",
            "导出 Excel(&E)…",
            "",
            "关闭项目(&C)",
            "退出(&Q)",
        ]
        assert window._history_menu.actions()[0].text() == "清除历史记录(&C)…"
        assert window._recent_menu.actions()[0].text() == "清除最近记录(&C)…"
    finally:
        window.close()
        qapp.processEvents()


def test_history_only_records_saves(qapp, project) -> None:
    from app.views.main_window import MainWindow

    config.clear_save_history()
    config.remove_recent_project(str(project))
    window = MainWindow()
    try:
        bus().project_opened.emit(str(project))
        assert str(project) in config.get_config().recent_projects
        assert str(project) not in config.get_config().save_history

        assert window._save_project() is True
        assert config.get_config().save_history[0] == str(project)
        assert [action.text() for action in window._history_actions][0] == str(project)
    finally:
        window.close()
        qapp.processEvents()
        config.clear_save_history()


def test_clear_history_keeps_clear_action(qapp, tmp_path) -> None:
    from app.views.main_window import MainWindow

    config.clear_save_history()
    config.add_save_history(tmp_path / "已保存.stn2")
    window = MainWindow()
    try:
        assert str(tmp_path / "已保存.stn2") in [
            action.text() for action in window._history_actions
        ]
        window._clear_history()
        assert config.get_config().save_history == []
        assert window._history_actions == []
        assert window._history_menu.actions()[0].text() == "清除历史记录(&C)…"
    finally:
        window.close()
        qapp.processEvents()
        config.clear_save_history()


def test_clear_recent_keeps_clear_action(qapp, tmp_path) -> None:
    from app.views.main_window import MainWindow

    path = tmp_path / "最近打开.stn2"
    config.clear_recent_projects()
    config.add_recent_project(path)
    window = MainWindow()
    try:
        assert str(path) in [action.text() for action in window._recent_actions]
        window._clear_recent()
        assert config.get_config().recent_projects == []
        assert window._recent_actions == []
        assert window._recent_menu.actions()[0].text() == "清除最近记录(&C)…"
        assert "（空）" in _texts(window._recent_menu)
    finally:
        window.close()
        qapp.processEvents()
        config.clear_recent_projects()
