"""主窗体「未保存工程」关闭确认的三条分支。

用户报告回归（2026-11）：新建项目（临时工程）后关闭窗体，保存 / 不保存 /
取消三个按钮按哪个都没有效果。根因是 FramelessMessageBox 的按钮回调把
clicked(bool) 的 checked 位置参数当成了 StandardButton（_result 恒为
False），主窗体三条分支全部落空。消息框点击语义的单元级防护见
tests/test_platform_buttons.py，这里锁主窗体层面的流程结果。

另：已保存到文件的工程修改后标题会带 *，关闭程序时必须同样提示保存，
选择「不保存」要把 `.stn2` 恢复回最近一次显式保存的内容（本工程提交即
落盘，编辑其实已经自动写进文件，不能只是不弹窗）。
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QMessageBox

from app.services import project_io
from app.services import undo as undo_stack
from app.services.project_io import NewProjectSpec
from app.views.widgets import frameless_dialog as fd


@pytest.fixture()
def transient_window(qapp):
    """新建临时工程（未保存过）并挂一个主窗体。"""
    from app.views.main_window import MainWindow

    project_io.new_project(NewProjectSpec(path=None, unit_names=["雨水工程"]))
    assert project_io.is_transient()
    window = MainWindow()
    window.show()
    qapp.processEvents()
    yield window
    project_io.close_project()
    window.close()
    qapp.processEvents()


def _prompt_with(monkeypatch, reply: QMessageBox.StandardButton):
    """把确认框固定返回 reply，返回「是否允许继续」的结果。"""

    def fake_question(parent, title, text, buttons=None, default=None, **kwargs):
        assert buttons & QMessageBox.StandardButton.Save
        assert buttons & QMessageBox.StandardButton.Discard
        assert buttons & QMessageBox.StandardButton.Cancel
        return reply

    monkeypatch.setattr(fd.FramelessMessageBox, "question", staticmethod(fake_question))


def test_discard_continues_close(transient_window, monkeypatch) -> None:
    """不保存 → 允许继续关闭。"""
    _prompt_with(monkeypatch, QMessageBox.StandardButton.Discard)
    assert transient_window._prompt_save_if_unsaved("关闭") is True


def test_cancel_aborts_close(transient_window, monkeypatch) -> None:
    """取消 → 中止关闭。"""
    _prompt_with(monkeypatch, QMessageBox.StandardButton.Cancel)
    assert transient_window._prompt_save_if_unsaved("关闭") is False


def test_save_goes_to_save_as(transient_window, monkeypatch) -> None:
    """保存 → 走另存为；用户取消选路径时中止关闭。"""
    _prompt_with(monkeypatch, QMessageBox.StandardButton.Save)
    monkeypatch.setattr(transient_window, "_prompt_save_as_path", lambda caption: None)
    assert transient_window._prompt_save_if_unsaved("关闭") is False


def test_save_as_writes_file(transient_window, monkeypatch, tmp_path) -> None:
    """保存 → 另存为成功写出 .stn2 后允许继续。"""
    _prompt_with(monkeypatch, QMessageBox.StandardButton.Save)
    target = tmp_path / "另存工程.stn2"
    monkeypatch.setattr(
        transient_window, "_prompt_save_as_path", lambda caption: target
    )
    assert transient_window._prompt_save_if_unsaved("关闭") is True
    assert target.exists()


def test_saved_project_skips_prompt(qapp, project, monkeypatch) -> None:
    """已保存到文件的工程不再弹确认（直接允许）。"""
    from app.views.main_window import MainWindow

    called: list[str] = []
    monkeypatch.setattr(
        fd.FramelessMessageBox,
        "question",
        staticmethod(lambda *a, **k: called.append("asked")),
    )
    window = MainWindow(project_path=project)
    try:
        assert window._prompt_save_if_unsaved("关闭") is True
        assert called == []
    finally:
        window.deleteLater()
        qapp.processEvents()


@pytest.fixture()
def saved_window(qapp, project):
    """打开一个已保存工程的窗体（与真实启动一致：工程已打开、树已装填）。"""
    from app.views.main_window import MainWindow

    window = MainWindow(project_path=project)
    window.show()
    qapp.processEvents()
    yield window, project
    # 先关工程再关窗体：避免用例留下未保存修改时 teardown 又弹模态框
    project_io.close_project()
    window.close()
    qapp.processEvents()


def test_saved_project_with_changes_prompts_on_close(saved_window, monkeypatch) -> None:
    """已保存工程修改后（标题带 *）关闭时也要弹保存询问。"""
    window, _project = saved_window
    project_io.update_basic_info(author="张三")
    assert undo_stack.is_dirty()
    assert window.windowTitle().startswith("*")

    asked: list[tuple] = []

    def fake_question(parent, title, text, buttons=None, default=None, **kwargs):
        asked.append((title, text, buttons))
        return QMessageBox.StandardButton.Cancel

    monkeypatch.setattr(fd.FramelessMessageBox, "question", staticmethod(fake_question))
    assert window._prompt_save_if_unsaved("关闭") is False
    assert asked  # 弹了确认框
    assert asked[0][2] & QMessageBox.StandardButton.Save
    assert asked[0][2] & QMessageBox.StandardButton.Discard
    assert asked[0][2] & QMessageBox.StandardButton.Cancel


def test_close_cancel_keeps_program_open(saved_window, monkeypatch) -> None:
    """关闭时选「取消」：窗体不关、工程不关、修改仍在。"""
    window, _project = saved_window
    project_io.update_basic_info(author="张三")
    _prompt_with(monkeypatch, QMessageBox.StandardButton.Cancel)

    assert window.close() is False
    assert window.isVisible()
    assert project_io.is_open()
    assert undo_stack.is_dirty()


def test_close_save_writes_changes(saved_window, monkeypatch) -> None:
    """关闭时选「保存」：修改写进 `.stn2` 后再关闭。"""
    window, project = saved_window
    project_io.update_basic_info(author="张三")
    _prompt_with(monkeypatch, QMessageBox.StandardButton.Save)

    assert window.close() is True
    assert not project_io.is_open()
    assert "张三" in project.read_text(encoding="utf-8")


def test_close_save_failure_aborts_close(saved_window, monkeypatch) -> None:
    """关闭时保存失败：提示错误并中止关闭，不能关掉程序丢数据。"""
    window, _project = saved_window
    project_io.update_basic_info(author="张三")
    _prompt_with(monkeypatch, QMessageBox.StandardButton.Save)

    def fail_save():
        raise OSError("磁盘只读")

    errors: list[tuple[str, str]] = []
    monkeypatch.setattr(project_io, "save", fail_save)
    monkeypatch.setattr(
        window, "_error", lambda title, message: errors.append((title, message))
    )

    assert window.close() is False
    assert window.isVisible()
    assert project_io.is_open()
    assert errors


def test_close_discard_reverts_file(saved_window, monkeypatch) -> None:
    """关闭时选「不保存」：`.stn2` 恢复回最近一次显式保存的内容。

    本工程提交即落盘，编辑内容在关闭前已经写进文件；只做到“不弹窗直接
    关掉”仍等于强制保存，必须用保存点快照重写文件。
    """
    window, project = saved_window
    project_io.update_basic_info(author="张三")
    # 模拟防抖窗口已过：编辑内容已经自动写进 `.stn2`（关闭时最常见的情形）
    project_io.flush_pending_write()
    assert "张三" in project.read_text(encoding="utf-8")
    _prompt_with(monkeypatch, QMessageBox.StandardButton.Discard)

    assert window.close() is True
    assert not project_io.is_open()
    assert "张三" not in project.read_text(encoding="utf-8")


def test_discard_while_switching_clears_star(saved_window, monkeypatch) -> None:
    """切换工程时选「不保存」：工程保持打开、文件恢复、标题星号清掉。"""
    window, project = saved_window
    project_io.update_basic_info(author="张三")
    _prompt_with(monkeypatch, QMessageBox.StandardButton.Discard)

    assert window._prompt_save_if_unsaved("切换") is True
    assert project_io.is_open()
    assert not undo_stack.is_dirty()
    assert window.windowTitle() == "测试工程.stn2"
    assert "张三" not in project.read_text(encoding="utf-8")
