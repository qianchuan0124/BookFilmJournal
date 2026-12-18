import ctypes
import faulthandler
import gc
import os
import sys
import traceback


def _relax_webengine_sandbox_when_elevated() -> None:
    """以管理员身份运行时，Chromium 渲染进程的沙箱无法启动，
    内嵌的豆瓣登录页会白屏甚至让进程直接退出；这种环境下只能关掉它的沙箱。
    普通权限运行不受影响，保持默认沙箱。"""
    if sys.platform != 'win32':
        return
    try:
        elevated = bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return
    if not elevated:
        return
    flags = os.environ.get('QTWEBENGINE_CHROMIUM_FLAGS', '').strip()
    if '--no-sandbox' in flags.split():
        return
    os.environ['QTWEBENGINE_CHROMIUM_FLAGS'] = f'{flags} --no-sandbox'.strip()


# 必须在导入 QtWebEngine（登录弹窗依赖它）之前设置。
_relax_webengine_sandbox_when_elevated()

from PySide6.QtCore import QLocale, Qt, QTimer
from PySide6.QtWidgets import QApplication, QLabel
from qfluentwidgets import Theme, setTheme, setThemeColor
from qfluentwidgets.components.date_time.calendar_view import DayScrollView, MonthScrollView

from app.db import Database
from app.profile import migrate_legacy_profile
from app.single_instance import acquire as acquire_single_instance
from app.ui.connectivity import service as connectivity_service
from app.ui.main_window import MainWindow
from app.ui.styles import install_flat_buttons, install_global_scrollbar_style


CN_MONTHS = [f'{month} 月' for month in range(1, 13)]
CN_WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日']


def _patch_calendar_months() -> None:
    """qfluentwidgets 的月份网格使用硬编码英文，这里替换成中文。"""
    if getattr(MonthScrollView, '_cn_months_patched', False):
        return
    original_months = MonthScrollView._initItems

    def patched_months(self):
        original_months(self)
        for index in range(self.count()):
            item = self.item(index)
            if item is not None:
                item.setText(CN_MONTHS[index % 12])

    MonthScrollView._initItems = patched_months
    MonthScrollView._cn_months_patched = True

    original_day = DayScrollView.__init__

    def patched_day(self, *args, **kwargs):
        original_day(self, *args, **kwargs)
        labels = self.weekDayGroup.findChildren(QLabel)
        for label, text in zip(labels, CN_WEEKDAYS):
            label.setText(text)

    DayScrollView.__init__ = patched_day


def _log_uncaught(exc_type, exc_value, exc_tb) -> None:
    if sys.stderr is None:
        return
    traceback.print_exception(exc_type, exc_value, exc_tb)
    sys.stderr.flush()


def main() -> None:
    # 打包后的窗口程序没有控制台，sys.stderr 为 None，faulthandler 会直接抛错
    if sys.stderr is not None:
        faulthandler.enable()
    sys.excepthook = _log_uncaught
    if not acquire_single_instance():
        return
    QLocale.setDefault(QLocale(QLocale.Language.Chinese, QLocale.Country.China))
    _patch_calendar_months()
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv)
    app.setApplicationName('书影记录')
    db = Database()
    migrate_legacy_profile(db)
    setTheme(Theme.LIGHT if db.get_setting('theme') == 'light' else Theme.DARK)
    install_flat_buttons()
    install_global_scrollbar_style(app)
    setThemeColor('#e5b45f')
    window = MainWindow(db)
    window.show()
    _install_safe_gc(app)
    # 退出时让后台连通性检测线程收尾，避免 QThread 在运行中被销毁。
    app.aboutToQuit.connect(connectivity_service().shutdown)
    sys.exit(app.exec())


def _install_safe_gc(app: QApplication) -> None:
    """避免 Python 循环 GC 在 Qt 事件过滤器回调中回收 QDialog 导致 Shiboken 段错误。

    PySide6 的 QObject 包装器若处在引用环中，自动 GC 可能在事件分发/事件过滤器
    执行期间析构 C++ 对话框；这里关闭自动循环 GC，改为没有模态/弹出窗口时在
    事件循环定时器中安全回收。
    """
    gc.disable()
    timer = QTimer(app)
    timer.setInterval(15000)

    def _collect() -> None:
        if (QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None):
            gc.collect()

    timer.timeout.connect(_collect)
    timer.start()
    app._safe_gc_timer = timer
