from PySide6.QtCore import (
    QEasingCurve, QPointF, QRectF, QThread, QTimer, QVariantAnimation, Qt,
)
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

from qfluentwidgets import (
    CaptionLabel, FluentIcon, FluentWindow, InfoBar, InfoBarPosition,
    NavigationItemPosition, Theme, qconfig, setTheme,
)

from app.cloud_sync import auto_backup, auto_restore
from app.config import APP_VERSION_TEXT, is_debug_build
from app.db import Database
from app.top250 import refresh_top250
from app.media_meta import seed_from_doulist_items, sync_community_ratings
from app.ui.records_page import RecordsPage
from app.ui.doulist_page import DoulistPage
from app.ui.report_page import ReportPage
from app.ui.plan_page import PlanPage
from app.ui.data_page import DataPage
from app.ui.recycle_page import RecyclePage
from app.ui.explore_page import ExplorePage
from app.ui.kindle_page import KindlePage
from app.ui.connectivity import service as connectivity_service
from app.ui.annotation_conflicts_dialog import show_annotation_conflicts
from app.ui.styles import LIGHT_CONTROLS_QSS


# 页面首次点开时才实例化：一次性建 8 个页面要 200 多毫秒，多数页面启动时用不上。
_PAGE_FACTORIES = {
    'book_page': lambda window: RecordsPage(window.db, 'book', window),
    'kindle_page': lambda window: KindlePage(window.db, window),
    'doulist_page': lambda window: DoulistPage(window.db, window),
    'plan_page': lambda window: PlanPage(window.db, window),
    'report_page': lambda window: ReportPage(window.db, window),
    'explore_page': lambda window: ExplorePage(window.db, window),
    'data_page': lambda window: DataPage(window.db, window),
    'recycle_page': lambda window: RecyclePage(window.db, window),
}


class _ThemeRippleOverlay(QWidget):
    """覆盖在主窗口之上的旧主题快照层，以开关中心为圆心扩散裁切，呈现波纹展开切换效果。"""

    def __init__(self, pixmap, parent: QWidget, origin: QPointF = None,
                 to_light: bool = False):
        super().__init__(parent)
        self._pixmap = pixmap
        self._to_light = bool(to_light)
        self._progress = 0.0
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setGeometry(parent.rect())

        w, h = float(self.width()), float(self.height())
        if origin is None:
            self._origin = QPointF(w * 0.85, h * 0.15)
        else:
            self._origin = QPointF(origin)
        # 计算圆心到窗口四个角的最大距离，确保波纹最终完全覆盖整个窗口
        ox, oy = self._origin.x(), self._origin.y()
        self._max_radius = max(
            (ox ** 2 + oy ** 2) ** 0.5,
            ((w - ox) ** 2 + oy ** 2) ** 0.5,
            (ox ** 2 + (h - oy) ** 2) ** 0.5,
            ((w - ox) ** 2 + (h - oy) ** 2) ** 0.5,
        ) + 12.0

        self.raise_()
        self.show()

        self._anim = QVariantAnimation(self)
        self._anim.setDuration(360)
        self._anim.setStartValue(0.0)
        self._anim.setEndValue(1.0)
        self._anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim.valueChanged.connect(self._on_value)
        self._anim.finished.connect(self.deleteLater)
        self._anim.start()

    def _on_value(self, value) -> None:
        self._progress = float(value)
        self.update()

    def stop_now(self) -> None:
        self._anim.stop()
        self.hide()
        self.deleteLater()

    def paintEvent(self, event) -> None:
        if self._pixmap.isNull() or self._progress >= 1.0:
            return
        radius = self._max_radius * self._progress
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        # 使用 OddEvenFill 替代耗时的布尔路径求差，每帧裁切耗时降低一个量级。
        outer = QPainterPath()
        outer.setFillRule(Qt.OddEvenFill)
        outer.addRect(QRectF(self.rect()))
        outer.addEllipse(self._origin, radius, radius)

        painter.save()
        painter.setClipPath(outer)
        painter.drawPixmap(self.rect(), self._pixmap)
        painter.restore()

        # 波纹前沿加一圈柔和微光环，随扩散逐渐消散
        if 0.02 < self._progress < 0.96:
            fade = (1.0 - self._progress) ** 1.4
            ring_color = (
                QColor(255, 255, 255, int(115 * fade))
                if self._to_light
                else QColor(229, 180, 95, int(125 * fade))
            )
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(ring_color, 3.0))
            painter.drawEllipse(self._origin, radius, radius)
        painter.end()


class _Top250RefreshThread(QThread):
    """后台刷新豆瓣 Top250 榜单缓存，失败静默（下次启动再试）。"""

    def run(self) -> None:
        try:
            refresh_top250(should_stop=self.isInterruptionRequested)
        except Exception:
            pass


class MainWindow(FluentWindow):
    def __init__(self, db: Database = None):
        super().__init__()
        self.db = db or Database()
        # 已解决的冲突只保留一段时间，避免本机表长期膨胀。
        try:
            self.db.prune_resolved_book_annotation_conflicts(days=30)
        except Exception:
            pass
        # 历史数据里计划/豆列条目可能缺封面（尤其从 iOS 快照恢复后），启动时顺手补一次。
        self.db.fill_item_covers_from_records()
        # 豆列条目自带的时长/页数先补进本机元数据，避免重复联网补全。
        seed_from_doulist_items(self.db)
        # 豆瓣评分随快照同步，启动时先把库里的值刷到本机缓存。
        sync_community_ratings(self.db)
        self.setWindowTitle('书影记录')
        # 亮色模式采用温润纸感底色（#f3efe6），暗色模式保持原有深炭底色
        self.setCustomBackgroundColor('#f3efe6', '#202020')
        self._apply_window_controls_theme()
        self.resize(1280, 860)
        # 关闭页面切换时的上滑动画，避免切换后页面先偏下再跳到顶部。
        self.stackedWidget.setAnimationEnabled(False)

        self.movie_page = RecordsPage(self.db, 'movie', self)
        self._pages = {}
        self._factories = {}
        self._placeholders = {}
        self._register_page('movie_page', self.movie_page)
        self.addSubInterface(
            self.movie_page, FluentIcon.MOVIE, '观影记录',
            NavigationItemPosition.TOP, isTransparent=True,
        )

        # 其余页面首次点开时再建：整窗口一次性建 9 个页面要 200 多毫秒，且大多用不上。
        for name, route, icon, text in (
            ('book_page', 'recordsBook', FluentIcon.LIBRARY, '读书记录'),
            ('doulist_page', 'doulistPage', FluentIcon.ALBUM, '我的豆列'),
            ('plan_page', 'planPage', FluentIcon.CALENDAR, '我的计划'),
            ('report_page', 'reportPage', FluentIcon.DOCUMENT, '报告中心'),
            ('explore_page', 'explorePage', FluentIcon.GLOBE, '探索空间'),
            ('kindle_page', 'kindlePage', FluentIcon.SEND, '本地书库'),
            ('data_page', 'dataPage', FluentIcon.SETTING, '应用设置'),
            ('recycle_page', 'recyclePage', FluentIcon.DELETE, '回收站'),
        ):
            self._factories[name] = _PAGE_FACTORIES[name]
            placeholder = QWidget(self)
            placeholder.setObjectName(route)
            placeholder.setProperty('isStackedTransparent', True)
            self.stackedWidget.addWidget(placeholder)
            self._placeholders[name] = placeholder
            self.navigationInterface.addItem(
                routeKey=route, icon=icon, text=text,
                onClick=lambda _=False, key=name: self._open_page(key),
                position=NavigationItemPosition.TOP,
            )

        self._conflict_dialog_open = False
        self._theme_overlay = None
        # 自动同步恢复后可能已经提醒过冲突，避免启动提醒再弹一次。
        self._conflicts_prompted = False
        self.version_label = CaptionLabel(APP_VERSION_TEXT, self)
        self.version_label.setTextColor('#64748b', '#7f8899')
        self.version_label.setContentsMargins(22, 8, 16, 14)
        self.navigationInterface.panel.bottomLayout.addWidget(self.version_label)
        self.navigationInterface.setExpandWidth(200)
        self.navigationInterface.expand(useAni=False)

        qconfig.themeChangedFinished.connect(self._on_theme_changed)

        # 自动备份：数据变动后合并成一次，延迟生成自动快照（手动备份不受影响）。
        self._auto_backup_timer = QTimer(self)
        self._auto_backup_timer.setSingleShot(True)
        self._auto_backup_timer.timeout.connect(self._run_auto_backup)

        screen = QApplication.primaryScreen().availableGeometry()
        self.move(screen.center() - self.rect().center())
        # 启动后稍等界面就绪，再尝试自动同步云端最新快照。
        QTimer.singleShot(1800, self._run_auto_sync)
        # 启动后先刷新一次 Top250 榜单（命中缓存会直接跳过），完成后再串行触发缺失信息补全，
        # 避免启动时两条后台线程同时请求豆瓣接口引发限流。
        QTimer.singleShot(2500, self._refresh_top250)
        # 豆瓣风控会持续一段时间：每 30 分钟在后台轻量重试一次未补齐的信息。
        self._backfill_retry_timer = QTimer(self)
        self._backfill_retry_timer.setInterval(30 * 60 * 1000)
        self._backfill_retry_timer.timeout.connect(self._backfill_after_sync)
        self._backfill_retry_timer.start()
        # Debug 环境启动时不自动探测探索空间，避免开发期间每次启动都发网络请求；
        # 仍可在「探索空间」页手动点「检查连通性」。
        if not is_debug_build():
            QTimer.singleShot(1500, self._check_explore_connectivity)
        connectivity_service().finished.connect(self._on_connectivity_finished)
        # 上次退出前未处理的冲突，启动后再提醒一次。
        QTimer.singleShot(2600, self._show_startup_conflicts)

    def switch_theme(self, light: bool, origin: QPointF = None) -> None:
        """先截取当前主题快照覆盖窗口，再以开关位置为圆心波纹展开新主题。"""
        target = Theme.LIGHT if light else Theme.DARK
        if self._theme_overlay is not None:
            try:
                self._theme_overlay.stop_now()
            except RuntimeError:
                pass
            self._theme_overlay = None
        snapshot = self.grab()
        self.setUpdatesEnabled(False)
        try:
            setTheme(target, lazy=True)
        finally:
            self.setUpdatesEnabled(True)
        self._theme_overlay = _ThemeRippleOverlay(
            snapshot, self, origin=origin, to_light=light,
        )
        self._theme_overlay.destroyed.connect(self._clear_theme_overlay)

    def _clear_theme_overlay(self, *_) -> None:
        self._theme_overlay = None

    def resizeEvent(self, event) -> None:
        if self._theme_overlay is not None:
            try:
                self._theme_overlay.stop_now()
            except RuntimeError:
                pass
            self._theme_overlay = None
        super().resizeEvent(event)

    def _apply_window_controls_theme(self) -> None:
        from qfluentwidgets import isDarkTheme
        self.stackedWidget.setStyleSheet('' if isDarkTheme() else LIGHT_CONTROLS_QSS)

    def _on_theme_changed(self) -> None:
        self._apply_window_controls_theme()
        for name in ('movie_page', 'book_page', 'kindle_page'):
            page = self._pages.get(name)
            if page is not None:
                page.apply_theme()

    def page(self, name: str):
        """取页面；没建过就现在建（导航点击走的是 _open_page）。"""
        return self._open_page(name)

    def _register_page(self, name: str, page) -> None:
        self._pages[name] = page
        setattr(self, name, page)
        if name in ('movie_page', 'book_page'):
            page.record_changed.connect(self._on_records_changed)
            page.synced.connect(self._on_synced)
        elif name == 'doulist_page':
            page.record_changed.connect(self._on_other_pages_records_changed)
            page.synced.connect(self._on_synced)
        elif name == 'plan_page':
            page.record_changed.connect(self._on_other_pages_records_changed)
        elif name == 'data_page':
            page.records_changed.connect(self._on_all_records_changed)
        elif name == 'recycle_page':
            page.changed.connect(self._on_recycle_changed)

    def _ensure_page(self, name: str):
        """按需创建页面但不切换过去（后台刷新/补全用）。"""
        page = self._pages.get(name)
        if page is None:
            page = _PAGE_FACTORIES[name](self)
            page.setProperty('isStackedTransparent', True)
            placeholder = self._placeholders.pop(name, None)
            if placeholder is not None:
                placeholder.hide()
                self.stackedWidget.removeWidget(placeholder)
                placeholder.deleteLater()
            self.stackedWidget.addWidget(page)
            self._register_page(name, page)
        return page

    def _open_page(self, name: str):
        page = self._ensure_page(name)
        self.switchTo(page)
        return page

    def mark_pages_dirty(self, *names: str) -> None:
        """只标记已经建出来的页面，没建的下次显示时本来就会重建。"""
        for name in names:
            page = self._pages.get(name)
            if page is not None:
                page.mark_dirty()

    def refresh_conflict_state(self) -> None:
        """本机导入/解决冲突后，同步刷新设置页已经显示的冲突按钮。"""
        page = self._pages.get('data_page')
        if page is not None:
            page.refresh_conflict_state()

    def _schedule_auto_backup(self, delay: int = 30000) -> None:
        if self.db.get_setting('cloud_sync_auto_backup') != '1':
            return
        self._auto_backup_timer.start(delay)

    def _run_auto_backup(self) -> None:
        result = auto_backup(self.db)
        if result and not result.get('skipped'):
            page = self._pages.get('data_page')
            if page is not None:
                page.refresh_sync()

    def _check_explore_connectivity(self) -> None:
        """启动后自动检测探索空间站点连通性（后台线程，不阻塞首屏）。"""
        try:
            connectivity_service().start(db=self.db)
        except Exception:
            # 检测失败不影响主流程，用户仍可在探索空间里手动重试。
            pass

    def _on_connectivity_finished(self, result: dict) -> None:
        """检测结束后的全局提示：不管当前停在哪个页面都能看到。"""
        if not result:
            return
        total = len(result)
        reachable = sum(1 for value in result.values() if value)
        if reachable == total:
            InfoBar.success('连通性检测完成', f'{total} 个站点全部可访问',
                            parent=self, position=InfoBarPosition.TOP_RIGHT,
                            duration=5000)
        else:
            InfoBar.warning('连通性检测完成', f'{reachable}/{total} 个站点可访问',
                            parent=self, position=InfoBarPosition.TOP_RIGHT,
                            duration=5000)

    def _show_startup_conflicts(self) -> None:
        if self._conflicts_prompted:
            return
        self._show_open_conflicts()

    def _show_open_conflicts(self) -> None:
        if self._conflict_dialog_open:
            return
        self._conflicts_prompted = True
        self._conflict_dialog_open = True
        try:
            show_annotation_conflicts(self.db, self)
        finally:
            self._conflict_dialog_open = False
            page = self._pages.get('data_page')
            if page is not None:
                page.refresh_sync()

    def _run_auto_sync(self) -> None:
        result = auto_restore(self.db)
        if not result:
            return
        counts = result.get('counts') or {}
        self.mark_pages_dirty(
            'movie_page', 'book_page', 'kindle_page', 'doulist_page', 'plan_page', 'report_page', 'data_page',
        )
        data_page = self._pages.get('data_page')
        if data_page is not None:
            data_page.refresh_sync()
            # 恢复后自动补全缺失的封面 / 页数 / 时长（后台线程 + 悬浮进度）。
            data_page.auto_backfill(restored=True, silent=False)
        InfoBar.success(
            '已自动同步云端数据',
            f"启动时检测到更新的快照，已恢复 {counts.get('records', 0)} 条记录。",
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=8000,
        )
        if result.get('notes_error'):
            InfoBar.warning(
                '笔记合并未完成', str(result['notes_error']), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=7000,
            )
        QTimer.singleShot(0, self._show_open_conflicts)

    def closeEvent(self, event) -> None:
        # 后台补全/榜单线程可能正在跑：先请求停止并等待，避免 QThread 运行中被销毁。
        data_page = self._pages.get('data_page')
        if data_page is not None:
            try:
                data_page.stop_backfill()
            except Exception:
                pass
        thread = getattr(self, '_top250_thread', None)
        if thread is not None and thread.isRunning():
            thread.requestInterruption()
            if not thread.wait(8000):
                thread.terminate()
                thread.wait(1500)
        # 退出前落一次自动备份，避免刚改完就退出导致云端落后。
        if self.db.get_setting('cloud_sync_auto_backup') == '1':
            self._auto_backup_timer.stop()
            try:
                auto_backup(self.db)
            except Exception:
                # 退出阶段备份失败不能挡住关闭窗口。
                pass
        super().closeEvent(event)

    def _on_synced(self, result: dict) -> None:
        self._schedule_auto_backup(delay=5000)
        # 豆瓣收藏接口不带条目评分：同步后后台补一轮评分（顺带补页数/时长/封面）。
        QTimer.singleShot(800, lambda: self._backfill_after_sync(force=True))
        self.mark_pages_dirty(
            'movie_page', 'book_page', 'kindle_page', 'doulist_page', 'plan_page', 'data_page', 'report_page',
        )

    def _refresh_top250(self) -> None:
        if getattr(self, '_top250_thread', None) is not None and self._top250_thread.isRunning():
            return
        self._top250_thread = _Top250RefreshThread(self)
        self._top250_thread.finished.connect(self._on_top250_refreshed)
        self._top250_thread.start()

    def _on_top250_refreshed(self) -> None:
        filled = 0
        try:
            from app.media_meta import apply_top250_ratings
            filled = apply_top250_ratings(self.db)
        except Exception:
            filled = 0
        self.mark_pages_dirty('movie_page', 'book_page', 'doulist_page', 'plan_page',
                              'data_page')
        current = self.stackedWidget.currentWidget()
        if current is not None and hasattr(current, 'refresh_if_dirty'):
            current.refresh_if_dirty()
        # 榜单评分回填完后，再启动一轮静默补全，剩余未覆盖条目才需要联网。
        QTimer.singleShot(600, self._backfill_after_sync)

    def _backfill_after_sync(self, force: bool = False) -> None:
        try:
            from app.ui.data_page import missing_metadata_counts
            if not any(missing_metadata_counts(self.db)):
                return
            page = self._ensure_page('data_page')
            page.auto_backfill(silent=not force)
        except Exception:
            # 补全失败不影响同步结果，用户仍可在设置页手动触发。
            pass

    def _on_records_changed(self, media_type: str = '') -> None:
        self._schedule_auto_backup()
        # 记录页在改动后已自行刷新；指定类型时另一类型页面不受影响，无需重建。
        if not media_type:
            self.mark_pages_dirty('movie_page', 'book_page')
        self.mark_pages_dirty('kindle_page', 'doulist_page', 'plan_page', 'report_page', 'data_page')

    def _on_all_records_changed(self) -> None:
        self._on_records_changed()

    def _on_other_pages_records_changed(self, media_type: str = '') -> None:
        """从计划/豆列里改记录时，记录页本身没参与，也要标记为待刷新。"""
        self.mark_pages_dirty('movie_page', 'book_page')
        self._on_records_changed(media_type)

    def _on_recycle_changed(self) -> None:
        self.mark_pages_dirty(
            'movie_page', 'book_page', 'kindle_page', 'doulist_page', 'plan_page', 'report_page', 'data_page',
        )
