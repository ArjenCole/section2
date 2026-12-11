"""图标禁用态颜色与 brackets2 对齐。

工具栏 / 菜单按钮只给 QIcon 的 Normal 位图时，Qt 会按当前样式**自动生成**
禁用图标——图标被转成中性灰；brackets2 的 ``load_icon`` 则显式补一张原色
25% 不透明度的禁用位图。这里锁定 section2 也走后者：工具栏置灰时两个程序
观感一致（只是变淡，不是变灰）。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QSize
from PySide6.QtGui import QColor, QIcon, QImage

from app.resources.qss.theme import LIGHT
from app.views.widgets.frameless_dialog import load_icon

pytestmark = pytest.mark.usefixtures("qapp")

_SIZE = 64
_CHANNEL_TOLERANCE = 4


def _strongest(image: QImage) -> QColor:
    """位图里 alpha 最高的像素（描边中心，避开抗锯齿边缘）。"""
    best = QColor(0, 0, 0, 0)
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            if color.alpha() > best.alpha():
                best = color
    return best


def test_disabled_icon_fades_instead_of_turning_gray(qapp) -> None:
    icon = load_icon("chevron-down", color=LIGHT.text_primary, size=_SIZE)
    normal = _strongest(
        icon.pixmap(QSize(_SIZE, _SIZE), QIcon.Mode.Normal).toImage()
    )
    disabled = _strongest(
        icon.pixmap(QSize(_SIZE, _SIZE), QIcon.Mode.Disabled).toImage()
    )

    assert normal.alpha() == 255
    # 25% 不透明度（brackets2 同款），不是 Qt 自动生成的实心灰
    assert abs(disabled.alpha() - round(255 * 0.25)) <= _CHANNEL_TOLERANCE
    # 色相不变：原色只是变淡，没有被转成中性灰
    for channel in ("red", "green", "blue"):
        assert (
            abs(getattr(disabled, channel)() - getattr(normal, channel)())
            <= _CHANNEL_TOLERANCE
        )
