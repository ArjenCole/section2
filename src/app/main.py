"""程序入口。

用法：

    .venv\\Scripts\\python.exe src\\app\\main.py [工程文件.stn2]

启动参数可带一个 .stn2 路径，直接打开该工程；带 .stn 则按 1.0 旧版文件
自动转译。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path


def _bootstrap_path() -> None:
    """支持 `python app/main.py` 直接运行：把项目根目录加进 sys.path。"""
    if __package__ in (None, ""):
        root = str(Path(__file__).resolve().parent.parent)
        if root not in sys.path:
            sys.path.insert(0, root)


_bootstrap_path()

import app  # noqa: E402,F401  先导入本包：内含 Windows 系统 ICU 预加载，必须早于 PySide6
from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator  # noqa: E402
from PySide6.QtGui import QFontDatabase, QIcon  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.core.log_mailer import mark_session_offset, send_session_log  # noqa: E402
from app.core.main_thread import install_main_thread_executor  # noqa: E402
from app.core.native_crash import install as install_native_crash  # noqa: E402
from app.core.paths import fonts_dir, log_dir, resources_dir  # noqa: E402
from app.core.window_diag import install as install_window_diag  # noqa: E402
from app.core.window_diag import shutdown as shutdown_window_diag  # noqa: E402
from app.core.version import (  # noqa: E402
    APP_DISPLAY_NAME,
    APP_NAME,
    APP_ORG_DOMAIN,
    APP_ORG_NAME,
    APP_TITLE_NAME,
    APP_VERSION,
    LEGACY_PROJECT_SUFFIX,
    PROJECT_SUFFIX,
)
from app.resources.qss.theme import apply_initial_theme  # noqa: E402
from app.views.main_window import MainWindow  # noqa: E402
from app.views.widgets.frameless_dialog import FramelessMessageBox

_logger = logging.getLogger("section2")


def setup_logging() -> None:
    """日志同时写 stderr 与用户数据目录下的 section2.log。"""
    # 在 FileHandler 打开前记录日志文件大小：退出时 log_mailer 按这个偏移
    # 截取"本次会话新增的日志"作为附件发送（1.0 SendLog 的做法）
    mark_session_offset()
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    try:
        handlers.append(logging.FileHandler(log_dir() / "section2.log", encoding="utf-8"))
    except OSError:  # 目录不可写时只保留 stderr
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _install_excepthook() -> None:
    """未捕获异常写日志并提示，避免界面无声退出。"""

    def _hook(exc_type, exc_value, exc_traceback):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_traceback)
            return
        _logger.error("未捕获异常", exc_info=(exc_type, exc_value, exc_traceback))
        FramelessMessageBox.critical(
            None,
            "程序错误",
            f"发生未处理的错误：\n{exc_type.__name__}: {exc_value}\n\n"
            f"详细信息见日志：{log_dir() / 'section2.log'}",
        )

    sys.excepthook = _hook


def _load_fonts() -> None:
    """加载随程序分发的字体（app/resources/fonts，缺失则用系统字体）。"""
    folder = fonts_dir()
    if not folder.exists():
        return
    for font_file in folder.iterdir():
        if font_file.suffix.lower() in {".ttf", ".otf"}:
            QFontDatabase.addApplicationFont(str(font_file))


def install_translations(app: QApplication) -> None:
    """装 Qt 自带的中文翻译，让向导/消息框的标准按钮也是中文。"""
    translator = QTranslator(app)
    translations = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
    locale = QLocale.system().name()  # 例如 zh_CN
    for name in (f"qtbase_{locale}", f"qt_{locale}", "qtbase_zh_CN"):
        if translator.load(name, translations):
            app.installTranslator(translator)
            _logger.info("已加载 Qt 翻译：%s", name)
            return
    _logger.info("未找到 Qt 中文翻译，界面按钮使用英文")


def _apply_window_icon(app: QApplication) -> None:
    """用随程序分发的 logo 设置窗口/Dock 图标（app/resources/logo/icon_512.png）。"""
    icon_file = resources_dir() / "logo" / "icon_512.png"
    if icon_file.exists():
        app.setWindowIcon(QIcon(str(icon_file)))


def _project_from_args(argv: list[str]) -> str | None:
    for argument in argv[1:]:
        if argument.startswith("-"):
            continue
        if argument.lower().endswith(
            (PROJECT_SUFFIX, LEGACY_PROJECT_SUFFIX)
        ) or Path(argument).exists():
            return argument
    return None


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv if argv is None else argv)
    setup_logging()
    # 原生崩溃兜底（Qt/C++ 层 fast-fail 不走 sys.excepthook）：越早装越好，
    # 连 QApplication 初始化阶段的崩溃也要能留下 minidump。
    install_native_crash()
    _logger.info("启动 %s %s", APP_DISPLAY_NAME, APP_VERSION)

    app = QApplication(arguments)
    # 数据层是单会话、非线程安全：所有 AI/MCP 工具执行与工程生命周期操作
    # 都经这个执行器回到主线程（见 app.core.main_thread）。
    install_main_thread_executor()
    app.setApplicationName(APP_NAME)
    # 任务栏 / 窗口标题后缀（Qt 追加 “ - <display name>”）：用短名 Section2，
    # 不用带版本的 APP_DISPLAY_NAME（标题里不需要重复版本号）
    app.setApplicationDisplayName(APP_TITLE_NAME)
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName(APP_ORG_NAME)
    app.setOrganizationDomain(APP_ORG_DOMAIN)
    # 不设 Fusion：Fusion 对非可编辑组合框返回 SH_ComboBox_Popup=true，弹出层被按
    # 菜单渲染（位置带偏移、容器带框和阴影）；系统原生样式（Windows 6.7+ 默认
    # windows11）下弹出层紧贴输入框、无框无影。标准按钮不再用原生样式绘制：
    # 由 ButtonStyle 统一自绘（alpha.2 观感），平台差异只剩按钮排列顺序。
    if sys.platform == "darwin":
        # mac 原生样式同样把组合框弹层按菜单渲染（层叠在按钮上、宽度收缩）、
        # 页签条整体居中：用薄代理样式只纠正这两点，其余保持原生
        from app.views.widgets.mac_window import MacStyleTweaks

        app.setStyle(MacStyleTweaks())

    # 全平台接管标准按钮绘制：只重写 CE_PushButton，其它控件仍委托底层样式。
    from app.views.widgets.button_style import ButtonStyle

    app.setStyle(ButtonStyle(app.style()))

    _load_fonts()
    install_translations(app)
    apply_initial_theme(app)
    if sys.platform == "darwin":
        # mac 上其它原生控件（下拉弹层、滚动条等）按 NSAppearance 绘制：应用
        # 主题（亮/暗）切换时同步整个应用的 NSAppearance，否则与 QSS 面板
        # 一亮一暗不搭。标准按钮已由 ButtonStyle 自绘，不受影响。
        from app.resources.qss.theme import ThemeManager
        from app.views.widgets.mac_window import apply_mac_app_appearance

        apply_mac_app_appearance(app)
        ThemeManager.instance().theme_changed.connect(
            lambda _name: apply_mac_app_appearance(app)
        )
    from app.views.widgets.rounded_window import install_menu_rounding

    install_menu_rounding(app)
    _apply_window_icon(app)
    _install_excepthook()
    # 窗口"消失"诊断黑匣子：只有设置 SECTION2_DIAG=1 时才启用，
    # 正常启动这里返回 None、record() 全是空操作（见 app/core/window_diag.py）
    install_window_diag(app)

    window = MainWindow(project_path=_project_from_args(arguments))
    window.showMaximized()
    try:
        return app.exec()
    finally:
        shutdown_window_diag()
        # 退出前把本次会话日志发到监督邮箱（1.0 SendLog：无网络则跳过）
        send_session_log()


if __name__ == "__main__":
    raise SystemExit(main())
