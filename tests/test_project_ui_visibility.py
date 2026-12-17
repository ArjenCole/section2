"""未打开项目时的工作区显隐：项目结构 / 构件库 / 主面板都不显示，打开后恢复。"""

from __future__ import annotations


def _make_window(qapp):
    from app.views.main_window import MainWindow

    window = MainWindow()
    window.resize(1440, 900)
    window.show()
    qapp.processEvents()
    return window


def test_no_project_hides_tree_library_and_main_tabs(qapp) -> None:
    window = _make_window(qapp)
    try:
        # 左栏（项目结构 + 构件库）与主面板整体不显示，只留空白工作区
        assert not window._tree_panel.isVisible()
        assert window._tree_panel.isHidden()
        assert not window._tree_panel._library.isVisible()
        assert not window._main_tabs.isVisible()
        assert not window._principle_bar.isVisible()
        # 新建 / 打开入口与 AI 竖条仍可用
        assert window._act_new.isEnabled()
        assert window._act_open.isEnabled()
        assert window._ai_toggle.isVisible()
    finally:
        window.close()
        qapp.processEvents()


def test_opening_project_shows_ui_and_closing_hides_it_again(qapp, project) -> None:
    window = _make_window(qapp)
    try:
        window._open_path(str(project))
        qapp.processEvents()
        assert window._tree_panel.isVisible()
        assert window._tree_panel._library.isVisible()
        assert window._main_tabs.isVisible()
        assert window._tree_panel._stack.currentIndex() == 1
        assert window._main_tabs.currentIndex() in (3, 4)
        # 默认左栏宽 250，与改动前一致
        assert window._splitter.sizes()[0] == 250

        window._splitter.setSizes([320, 1094, 14])
        qapp.processEvents()
        assert window._splitter.sizes()[0] == 320

        window._close_project()
        qapp.processEvents()
        assert not window._tree_panel.isVisible()
        assert not window._tree_panel._library.isVisible()
        assert not window._main_tabs.isVisible()
        assert window._tree_panel._stack.currentIndex() == 0

        # 重新打开：栏宽按关闭前恢复
        window._open_path(str(project))
        qapp.processEvents()
        assert window._tree_panel.isVisible()
        assert window._main_tabs.isVisible()
        assert window._splitter.sizes()[0] == 320
    finally:
        window.close()
        qapp.processEvents()


def test_ai_panel_toggle_works_without_project_and_keeps_width_on_open(
    qapp, project
) -> None:
    window = _make_window(qapp)
    try:
        window._apply_ai_visible(True)
        qapp.processEvents()
        assert window._ai_panel.isVisible()
        assert window._ai_panel.width() > 300
        assert not window._tree_panel.isVisible()
        assert not window._main_tabs.isVisible()

        window._open_path(str(project))
        qapp.processEvents()
        assert window._tree_panel.isVisible()
        assert window._main_tabs.isVisible()
        assert window._ai_panel.isVisible()
        assert window._ai_panel.width() > 300
        assert window._splitter.sizes()[0] == 250
    finally:
        window.close()
        qapp.processEvents()
