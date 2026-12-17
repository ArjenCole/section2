"""新建项目 LOGO：采用 brackets2 新画的「文件夹 + 加号」（Lucide folder-plus）。"""

from __future__ import annotations

from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon

from app.resources.qss.theme import LIGHT
from app.views.widgets.frameless_dialog import _ICON_BODIES, load_icon


def test_new_project_uses_folder_plus_icon(qapp) -> None:
    from app.views.main_window import MainWindow

    assert MainWindow._ACTION_ICONS["act_new"] == "folder-plus"

    # 与 brackets2 新画的新建项目 LOGO 同款：文件夹轮廓 + 中间的加号
    body = _ICON_BODIES["folder-plus"]
    assert '<path d="M12 10v6" />' in body
    assert '<path d="M9 13h6" />' in body

    window = MainWindow()
    try:
        action = window._act_new
        assert action.text() == "新建项目(&N)"
        assert action.data() == "folder-plus"
        assert not action.icon().isNull()
        assert action in window._toolbar.actions()
    finally:
        window.close()
        qapp.processEvents()


def test_folder_plus_icon_renders(qapp) -> None:
    icon = load_icon("folder-plus", color=LIGHT.text_primary, size=18)
    image = icon.pixmap(QSize(18, 18), QIcon.Mode.Normal).toImage()
    assert not image.isNull()
    assert any(
        image.pixelColor(x, y).alpha() > 0
        for y in range(image.height())
        for x in range(image.width())
    )
