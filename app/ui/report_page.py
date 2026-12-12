from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDate, QObject, QThread, QTimer, Qt, Signal, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QVBoxLayout, QWidget,
)

from qfluentwidgets import (
    BodyLabel, CalendarPicker, CaptionLabel, CardWidget, CheckBox, ComboBox,
    IndeterminateProgressRing, InfoBar, InfoBarPosition, MessageBox, ProgressBar,
    PushButton, StrongBodyLabel, TitleLabel, qconfig,
)

from app.config import DB_PATH, REPORTS_DIR
from app.db import Database
from app.profile import effective_name
from app.ui.scroll_area import SmoothScrollArea
from app.ui.styles import primary_button, surface_style

SCOPE_MONTH = '指定月份'
SCOPE_YEAR = '指定年份'
SCOPE_RANGE = '自定义时间范围'
SCOPE_ALL = '全部记录'


class ReportWorker(QThread):
    succeeded = Signal(dict)
    failed = Signal(str)

    def __init__(self, media_type: str, scope: str, month: str, name: str,
                 start_date: str = '', end_date: str = '',
                 year_value: str = '', theme: str = 'dark', parent=None):
        super().__init__(parent)
        self.media_type = media_type
        self.scope = scope
        self.month = month
        self.name = name
        self.start_date = start_date
        self.end_date = end_date
        self.year_value = year_value
        self.theme = theme

    def run(self) -> None:
        from app.reports import generate_report

        try:
            db = Database(DB_PATH)
            result = generate_report(
                db, self.media_type, self.scope, self.month, self.name,
                False, self.start_date, self.end_date, self.year_value,
                self.theme,
            )
            self.succeeded.emit(result)
        except Exception as exc:
            self.failed.emit(str(exc))


class BatchReportWorker(QThread):
    progress = Signal(str, int, int)
    succeeded = Signal(list)
    failed = Signal(str)

    def __init__(self, media_type: str, months: list[str], name: str,
                 theme: str = 'dark', parent=None):
        super().__init__(parent)
        self.media_type = media_type
        self.months = months
        self.name = name
        self.theme = theme

    def run(self) -> None:
        from app.reports import generate_report

        try:
            db = Database(DB_PATH)
            results = []
            for index, month in enumerate(self.months, 1):
                self.progress.emit(f'生成 {month} 月报…', index, len(self.months))
                results.append(generate_report(
                    db, self.media_type, 'month', month, self.name, theme=self.theme,
                ))
            self.succeeded.emit(results)
        except Exception as exc:
            self.failed.emit(str(exc))


class _PdfToPngWorker(QThread):
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, pdf_bytes: bytes, png_path: Path, parent=None):
        super().__init__(parent)
        self.pdf_bytes = pdf_bytes
        self.png_path = Path(png_path)

    def run(self) -> None:
        from app.reports import _pdf_bytes_to_png

        try:
            _pdf_bytes_to_png(self.pdf_bytes, self.png_path)
            self.succeeded.emit(str(self.png_path))
        except Exception as exc:
            self.failed.emit(str(exc))


class _BrowserPngWorker(QThread):
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, html_path: Path, png_path: Path, qt_error: str = '', parent=None):
        super().__init__(parent)
        self.html_path = Path(html_path)
        self.png_path = Path(png_path)
        self.qt_error = qt_error

    def run(self) -> None:
        from app.reports import _render_png_browser

        try:
            _render_png_browser(self.html_path, self.png_path, self.qt_error)
            self.succeeded.emit(str(self.png_path))
        except Exception as exc:
            self.failed.emit(str(exc))


class _AsyncPngExporter(QObject):
    """全程异步导出 PNG：无嵌套事件循环、无 WaitCursor，用户可自由切换其他页面。"""
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, html_path: Path, png_path: Path, parent=None):
        super().__init__(parent)
        self.html_path = Path(html_path)
        self.png_path = Path(png_path)
        self._page = None
        self._worker = None
        self._done = False
        self._ready_poll = QTimer(self)
        self._ready_poll.setInterval(80)
        self._ready_poll.timeout.connect(self._poll_ready)
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)

    def start(self) -> None:
        try:
            from PySide6.QtWebEngineCore import QWebEnginePage

            self._page = QWebEnginePage(self)
            self._page.loadFinished.connect(self._on_loaded)
            self._start_timeout(30000, self._on_load_timeout)
            self._page.load(QUrl.fromLocalFile(str(self.html_path.resolve())))
        except Exception as exc:
            self._fallback_browser(str(exc))

    def _start_timeout(self, ms: int, slot) -> None:
        self._timeout.stop()
        try:
            self._timeout.timeout.disconnect()
        except (TypeError, RuntimeError):
            pass
        self._timeout.timeout.connect(slot)
        self._timeout.start(ms)

    def _cleanup_page(self) -> None:
        self._ready_poll.stop()
        self._timeout.stop()
        if self._page is not None:
            self._page.deleteLater()
            self._page = None

    def _on_load_timeout(self) -> None:
        if not self._done:
            self._fallback_browser('页面加载超时')

    def _on_loaded(self, ok: bool) -> None:
        if self._done or self._page is None:
            return
        if not ok:
            self._fallback_browser('页面加载失败')
            return
        from app.reports import _REPORT_READY_JS

        self._page.runJavaScript(_REPORT_READY_JS)
        self._start_timeout(3500, self._measure_height)
        self._ready_poll.start()

    def _poll_ready(self) -> None:
        if self._done or self._page is None:
            self._ready_poll.stop()
            return
        self._page.runJavaScript('Boolean(window.__reportReady)', 0, self._on_ready_flag)

    def _on_ready_flag(self, ready) -> None:
        if ready and not self._done:
            self._measure_height()

    def _measure_height(self) -> None:
        if self._done or self._page is None:
            return
        self._ready_poll.stop()
        from app.reports import _MEASURE_HEIGHT_JS

        self._start_timeout(15000, lambda: self._fallback_browser('页面高度测量超时'))
        self._page.runJavaScript(_MEASURE_HEIGHT_JS, 0, self._on_measured)

    def _on_measured(self, value) -> None:
        if self._done or self._page is None:
            return
        height = int(value or 0)
        if height <= 0:
            self._fallback_browser('无法测量页面高度')
            return
        from PySide6.QtCore import QMarginsF, QSizeF
        from PySide6.QtGui import QPageLayout, QPageSize

        width = 1220
        layout = QPageLayout(
            QPageSize(QSizeF(width * 0.75, height * 0.75), QPageSize.Unit.Point, 'report'),
            QPageLayout.Portrait, QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Point,
        )
        self._start_timeout(60000, lambda: self._fallback_browser('PDF 渲染超时'))
        self._page.printToPdf(self._on_pdf_ready, layout)

    def _on_pdf_ready(self, data) -> None:
        if self._done:
            return
        pdf_bytes = bytes(data) if data else b''
        self._cleanup_page()
        if not pdf_bytes:
            self._fallback_browser('PDF 渲染失败')
            return
        self._worker = _PdfToPngWorker(pdf_bytes, self.png_path, self)
        self._worker.succeeded.connect(self._emit_ok)
        self._worker.failed.connect(self._fallback_browser)
        self._worker.start()

    def _fallback_browser(self, qt_error: str) -> None:
        if self._done:
            return
        self._cleanup_page()
        self._worker = _BrowserPngWorker(self.html_path, self.png_path, qt_error, self)
        self._worker.succeeded.connect(self._emit_ok)
        self._worker.failed.connect(self._emit_fail)
        self._worker.start()

    def _emit_ok(self, path: str) -> None:
        if self._done:
            return
        self._done = True
        self.succeeded.emit(path)

    def _emit_fail(self, error: str) -> None:
        if self._done:
            return
        self._done = True
        self.failed.emit(error)


def _attach_button_spinner(button) -> IndeterminateProgressRing:
    """在按钮内部左侧挂载一个紧凑的环形 loading，默认隐藏。"""
    spinner = IndeterminateProgressRing(button)
    spinner.setFixedSize(14, 14)
    spinner.setStrokeWidth(2)
    spinner.hide()
    return spinner


def _position_button_spinner(button, spinner: IndeterminateProgressRing) -> None:
    y = max(0, (button.height() - spinner.height()) // 2)
    spinner.move(12, y)


class ReportFileRow(QFrame):
    open_requested = Signal(str)
    delete_requested = Signal(list)
    open_dir_requested = Signal(str)

    def __init__(self, title: str, meta: str, html_path: str, png_path: str,
                 wall_path: str = '', files: list[str] = None, parent=None):
        super().__init__(parent)
        self.html_path = html_path
        self.png_path = png_path
        self.wall_path = wall_path
        self.files = files or []
        self.setObjectName('reportFileRow')
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setCursor(Qt.PointingHandCursor)
        self._apply_theme()
        qconfig.themeChanged.connect(self._apply_theme)
        self.destroyed.connect(self._disconnect_theme)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(12)
        badge = CaptionLabel('HTML' if html_path else ('PNG' if png_path else '海报'), self)
        badge_font = badge.font()
        badge_font.setBold(True)
        badge.setFont(badge_font)
        badge.setTextColor('#b07c20', '#e5b45f')
        badge.setFixedWidth(42)
        layout.addWidget(badge)
        info = QVBoxLayout()
        info.setSpacing(2)
        title_label = StrongBodyLabel(title, self)
        title_label.setToolTip(title)
        info.addWidget(title_label)
        meta_label = CaptionLabel(meta, self)
        meta_label.setTextColor('#5f6b7a', '#8d95a5')
        info.addWidget(meta_label)
        layout.addLayout(info, 1)
        if html_path:
            open_html = PushButton('打开 HTML', self)
            open_html.setFixedWidth(96)
            open_html.setToolTip('打开完整 HTML 报告')
            open_html.clicked.connect(lambda: self.open_requested.emit(html_path))
            layout.addWidget(open_html)
        if png_path:
            open_png = PushButton('打开 PNG', self)
            open_png.setFixedWidth(96)
            open_png.setToolTip('打开完整报告 PNG')
            open_png.clicked.connect(lambda: self.open_requested.emit(png_path))
            layout.addWidget(open_png)
        if wall_path:
            open_wall = PushButton('打开海报', self)
            open_wall.setFixedWidth(88)
            open_wall.setToolTip('打开整合海报大图')
            open_wall.clicked.connect(lambda: self.open_requested.emit(wall_path))
            layout.addWidget(open_wall)
        open_dir = PushButton('打开目录', self)
        open_dir.setFixedWidth(96)
        open_dir.clicked.connect(lambda: self.open_dir_requested.emit(png_path or html_path or wall_path))
        layout.addWidget(open_dir)
        delete_button = PushButton('删除', self)
        delete_button.setFixedWidth(58)
        delete_button.clicked.connect(lambda: self.delete_requested.emit(self.files))
        layout.addWidget(delete_button)

    def _apply_theme(self, *_) -> None:
        self.setStyleSheet(surface_style('reportFileRow', 9))

    def _disconnect_theme(self, *_) -> None:
        try:
            qconfig.themeChanged.disconnect(self._apply_theme)
        except (TypeError, RuntimeError):
            pass

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.open_requested.emit(self.html_path or self.png_path or self.wall_path)
        super().mouseReleaseEvent(event)


class ReportPage(QWidget):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setObjectName('reportPage')
        self.worker = None
        self._png_exporter = None
        self._pending_result = None
        self._active_mode = ''
        self.recent_path = ''
        self._dirty = False
        self._initialized = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 26, 32, 26)
        layout.setSpacing(14)

        title = TitleLabel('报告中心', self)
        subtitle = BodyLabel('按月、自定义时间范围或全部记录生成报告；下方清单可直接打开或删除记录。', self)
        subtitle.setTextColor('#5f6b7a', '#8d95a5')
        layout.addWidget(title)
        layout.addWidget(subtitle)

        card = CardWidget(self)
        card.setBorderRadius(14)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 20, 22, 20)
        card_layout.setSpacing(12)

        row1 = QHBoxLayout()
        row1.setSpacing(10)
        row1.addWidget(BodyLabel('类型', card))
        self.type_combo = ComboBox(card)
        self.type_combo.addItems(['观影记录', '读书记录'])
        self.type_combo.setFixedWidth(150)
        self.type_combo.currentIndexChanged.connect(self.refresh_months)
        row1.addWidget(self.type_combo)
        row1.addSpacing(12)
        row1.addWidget(BodyLabel('范围', card))
        self.scope_combo = ComboBox(card)
        self.scope_combo.addItems([SCOPE_MONTH, SCOPE_YEAR, SCOPE_RANGE, SCOPE_ALL])
        self.scope_combo.setFixedWidth(170)
        self.scope_combo.currentIndexChanged.connect(self._on_scope_changed)
        row1.addWidget(self.scope_combo)
        row1.addSpacing(12)
        row1.addWidget(BodyLabel('月份', card))
        self.month_combo = ComboBox(card)
        self.month_combo.setFixedWidth(150)
        row1.addWidget(self.month_combo)
        row1.addSpacing(12)
        row1.addWidget(BodyLabel('年份', card))
        self.year_combo = ComboBox(card)
        self.year_combo.setFixedWidth(120)
        row1.addWidget(self.year_combo)
        row1.addStretch(1)
        card_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        row2.addWidget(BodyLabel('开始', card))
        self.start_picker = CalendarPicker(card)
        row2.addWidget(self.start_picker)
        row2.addWidget(BodyLabel('结束', card))
        self.end_picker = CalendarPicker(card)
        row2.addWidget(self.end_picker)
        row2.addStretch(1)
        card_layout.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(12)
        row3.addWidget(BodyLabel('主题', card))
        self.theme_combo = ComboBox(card)
        self.theme_combo.addItems(['暗色', '亮色'])
        self.theme_combo.setFixedWidth(110)
        saved_theme = self.db.get_setting('report_theme', 'dark')
        self.theme_combo.setCurrentIndex(1 if saved_theme == 'light' else 0)
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        row3.addWidget(self.theme_combo)
        row3.addSpacing(12)
        self.png_checkbox = CheckBox('同时导出 PNG（高清长图）', card)
        row3.addWidget(self.png_checkbox)
        row3.addStretch(1)
        self.generate_button = primary_button('生成报告', card)
        self.generate_button.setMinimumWidth(116)
        self.generate_spinner = _attach_button_spinner(self.generate_button)
        self.generate_button.clicked.connect(self.generate)
        row3.addWidget(self.generate_button)
        self.batch_button = PushButton('生成全部月报', card)
        self.batch_button.setMinimumWidth(132)
        self.batch_spinner = _attach_button_spinner(self.batch_button)
        self.batch_button.clicked.connect(self.generate_all_months)
        row3.addWidget(self.batch_button)
        card_layout.addLayout(row3)

        self.progress = ProgressBar(card)
        self.progress.setRange(0, 100)
        self.progress.hide()
        card_layout.addWidget(self.progress)

        self.status = CaptionLabel('选择类型与范围后生成报告。', card)
        self.status.setTextColor('#5f6b7a', '#8d95a5')
        card_layout.addWidget(self.status)

        recent_row = QHBoxLayout()
        recent_row.addWidget(BodyLabel('最近生成：', card))
        self.recent_label = CaptionLabel('暂无', card)
        self.recent_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        recent_row.addWidget(self.recent_label, 1)
        self.open_button = PushButton('打开报告', card)
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self.open_recent)
        recent_row.addWidget(self.open_button)
        self.open_dir_button = PushButton('打开目录', card)
        self.open_dir_button.clicked.connect(self.open_output_dir)
        recent_row.addWidget(self.open_dir_button)
        card_layout.addLayout(recent_row)
        layout.addWidget(card)

        reports_card = CardWidget(self)
        reports_card.setBorderRadius(14)
        reports_layout = QVBoxLayout(reports_card)
        reports_layout.setContentsMargins(18, 14, 18, 14)
        reports_layout.setSpacing(8)
        reports_header = QHBoxLayout()
        self.reports_title = StrongBodyLabel('已生成报告', reports_card)
        reports_header.addWidget(self.reports_title)
        reports_hint = CaptionLabel('这里列出 output/reports 下的全部报告，文件名相同的 HTML 和 PNG 会合并显示。', reports_card)
        reports_hint.setTextColor('#5f6b7a', '#8d95a5')
        reports_header.addWidget(reports_hint)
        reports_header.addStretch(1)
        refresh_reports_button = PushButton('刷新列表', reports_card)
        refresh_reports_button.clicked.connect(self.refresh_reports)
        reports_header.addWidget(refresh_reports_button)
        reports_layout.addLayout(reports_header)
        self.reports_scroll = SmoothScrollArea(reports_card)
        self.reports_scroll.setWidgetResizable(True)
        self.reports_scroll.enableTransparentBackground()
        self.reports_scroll.setFrameShape(QFrame.NoFrame)
        self.reports_scroll.setMinimumHeight(200)
        self.reports_container = QWidget()
        self.reports_container.setStyleSheet('background:transparent;')
        self.reports_layout = QVBoxLayout(self.reports_container)
        self.reports_layout.setContentsMargins(0, 0, 0, 0)
        self.reports_layout.setSpacing(6)
        self.reports_layout.addStretch(1)
        self.reports_scroll.setWidget(self.reports_container)
        reports_layout.addWidget(self.reports_scroll)
        layout.addWidget(reports_card, 1)

    def _initial_refresh(self) -> None:
        self.refresh_months()
        self._on_scope_changed()
        self._set_default_range()
        self.refresh_reports()

    def current_media_type(self) -> str:
        return 'movie' if self.type_combo.currentIndex() == 0 else 'book'

    def current_scope(self) -> str:
        index = self.scope_combo.currentIndex()
        if index == 0:
            return 'month'
        if index == 1:
            return 'year'
        if index == 2:
            return 'range'
        return 'all'

    def current_month(self) -> str:
        return self.month_combo.currentData() or ''

    def current_year(self) -> str:
        return self.year_combo.currentData() or ''

    def current_range(self) -> tuple[str, str]:
        start = self.start_picker.getDate()
        end = self.end_picker.getDate()
        return start.toString('yyyy-MM-dd'), end.toString('yyyy-MM-dd')

    def current_theme(self) -> str:
        return 'light' if self.theme_combo.currentIndex() == 1 else 'dark'

    def _on_theme_changed(self) -> None:
        self.db.set_setting('report_theme', self.current_theme())

    def refresh_reports(self) -> None:
        while self.reports_layout.count():
            item = self.reports_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        groups: dict[str, dict] = {}
        wall_files = []
        for path in REPORTS_DIR.iterdir():
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix in ('.html', '.png'):
                groups.setdefault(path.stem, {})[suffix.lstrip('.')] = path
            elif suffix in ('.jpg', '.jpeg') and path.stem.endswith('_wall'):
                wall_files.append(path)
        for path in wall_files:
            key = path.stem[:-5]
            if key in groups:
                groups[key]['wall'] = path
        entries = []
        for stem, files in groups.items():
            mtime = max(path.stat().st_mtime for path in files.values())
            entries.append((mtime, stem, files))
        entries.sort(key=lambda item: item[0], reverse=True)
        self.reports_title.setText(f'已生成报告（{len(entries)} 份）')
        if not entries:
            empty = BodyLabel('还没有生成过报告。', self.reports_container)
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet('color:#8d95a5; padding:30px 0;')
            self.reports_layout.addWidget(empty)
            self.reports_layout.addStretch(1)
            return
        for mtime, stem, files in entries:
            html_path = str(files['html']) if 'html' in files else ''
            png_path = str(files['png']) if 'png' in files else ''
            wall_path = str(files['wall']) if 'wall' in files else ''
            sizes = []
            if 'html' in files:
                sizes.append(f"HTML {self._file_size(files['html'])}")
            if 'png' in files:
                sizes.append(f"PNG {self._file_size(files['png'])}")
            if 'wall' in files:
                sizes.append(f"海报 {self._file_size(files['wall'])}")
            meta = (f"{datetime.fromtimestamp(mtime).strftime('%Y-%m-%d %H:%M')} · "
                    + ' · '.join(sizes))
            all_files = [str(path) for path in files.values()]
            row = ReportFileRow(self._report_name(stem), meta, html_path, png_path,
                                wall_path, all_files, self.reports_container)
            row.open_requested.connect(self.open_report_file)
            row.delete_requested.connect(self.delete_report)
            row.open_dir_requested.connect(self.open_report_dir)
            self.reports_layout.addWidget(row)
        self.reports_layout.addStretch(1)

    @staticmethod
    def _file_size(path: Path) -> str:
        size = path.stat().st_size
        if size >= 1024 * 1024:
            return f'{size / 1024 / 1024:.1f} MB'
        return f'{size / 1024:.0f} KB'

    @staticmethod
    def _report_name(stem: str) -> str:
        light = stem.endswith('_light')
        if light:
            stem = stem[:-len('_light')]
        media = '观影' if stem.startswith('movie') else ('读书' if stem.startswith('book') else '')
        if '_month_' in stem:
            name = f'{media}月报 · {stem.split("_month_", 1)[1]}'
        elif '_year_' in stem:
            name = f'{media}年报 · {stem.split("_year_", 1)[1]}'
        elif stem.endswith('_all'):
            name = f'{media}全部报告'
        elif '_range_' in stem:
            name = f'{media}自定义范围 · {stem.split("_range_", 1)[1]}'
        else:
            name = stem
        return f'{name} · 亮色' if light else name

    def open_report_file(self, path: str) -> None:
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(path).resolve())))

    def delete_report(self, files: list) -> None:
        if not files:
            return
        names = '\n'.join(Path(path).name for path in files[:8])
        if len(files) > 8:
            names += f'\n… 共 {len(files)} 个文件'
        box = MessageBox(
            '删除报告',
            f'确定删除这份报告吗？将删除以下文件且不可撤销：\n{names}',
            self.window(),
        )
        box.yesButton.setText('删除')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        failed = []
        for path in files:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                failed.append(Path(path).name)
            if self.recent_path and Path(path).resolve() == Path(self.recent_path).resolve():
                self.recent_path = ''
                self.recent_label.setText('暂无')
                self.open_button.setEnabled(False)
        self.refresh_reports()
        if failed:
            InfoBar.warning('部分文件未能删除', '、'.join(failed), parent=self,
                            position=InfoBarPosition.TOP, duration=5000)

    def open_report_dir(self, path: str) -> None:
        target = Path(path).parent if path else REPORTS_DIR
        if target.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.resolve())))

    def refresh_months(self) -> None:
        media_type = self.current_media_type()
        months = self.db.months(media_type)
        self.month_combo.blockSignals(True)
        self.month_combo.clear()
        if months:
            for month in months:
                year, mon = month.split('-')
                self.month_combo.addItem(f'{year} 年 {int(mon)} 月', userData=month)
        else:
            self.month_combo.addItem('暂无记录')
        self.month_combo.blockSignals(False)
        self.refresh_years()
        self._set_default_range()
        self._on_scope_changed()

    def refresh_years(self) -> None:
        media_type = self.current_media_type()
        years = self.db.years(media_type)
        self.year_combo.blockSignals(True)
        self.year_combo.clear()
        if years:
            for year in years:
                self.year_combo.addItem(f'{year} 年', userData=year)
        else:
            self.year_combo.addItem('暂无记录')
        self.year_combo.blockSignals(False)

    def _set_default_range(self) -> None:
        first, last = self.db.date_bounds(self.current_media_type())
        start = QDate.fromString(first, 'yyyy-MM-dd')
        end = QDate.fromString(last, 'yyyy-MM-dd')
        if not start.isValid():
            start = QDate.currentDate()
            start = QDate(start.year(), start.month(), 1)
        if not end.isValid():
            end = QDate.currentDate()
        self.start_picker.blockSignals(True)
        self.end_picker.blockSignals(True)
        self.start_picker.setDate(start)
        self.end_picker.setDate(end)
        self.start_picker.blockSignals(False)
        self.end_picker.blockSignals(False)

    def _on_scope_changed(self) -> None:
        scope = self.current_scope()
        self.month_combo.setEnabled(scope == 'month')
        self.year_combo.setEnabled(scope == 'year')
        self.start_picker.setEnabled(scope == 'range')
        self.end_picker.setEnabled(scope == 'range')

    def _toast_parent(self):
        return self.window() or self

    def _set_button_loading(self, button, spinner: IndeterminateProgressRing,
                            loading: bool, text: str) -> None:
        button.setText(text)
        if loading:
            _position_button_spinner(button, spinner)
            spinner.start()
            spinner.show()
            spinner.raise_()
        else:
            spinner.stop()
            spinner.hide()

    def _is_busy(self) -> bool:
        return bool(
            (self.worker and self.worker.isRunning())
            or self._png_exporter is not None
        )

    def _set_busy(self, busy: bool, mode: str = '', text: str = '') -> None:
        self._active_mode = mode if busy else ''
        self.generate_button.setEnabled(not busy)
        self.batch_button.setEnabled(not busy)
        self.type_combo.setEnabled(not busy)
        self.scope_combo.setEnabled(not busy)
        self.month_combo.setEnabled(not busy and self.current_scope() == 'month')
        self.year_combo.setEnabled(not busy and self.current_scope() == 'year')
        self.start_picker.setEnabled(not busy and self.current_scope() == 'range')
        self.end_picker.setEnabled(not busy and self.current_scope() == 'range')
        self.png_checkbox.setEnabled(not busy)
        self.theme_combo.setEnabled(not busy)
        self.progress.setVisible(busy and mode == 'batch')
        self._set_button_loading(
            self.generate_button, self.generate_spinner,
            busy and mode == 'single',
            (f'    {text}' if (busy and mode == 'single') else '生成报告'),
        )
        self._set_button_loading(
            self.batch_button, self.batch_spinner,
            busy and mode == 'batch',
            (f'    {text}' if (busy and mode == 'batch') else '生成全部月报'),
        )

    def generate(self) -> None:
        if self._is_busy():
            return
        media_type = self.current_media_type()
        scope = self.current_scope()
        month = self.current_month() if scope == 'month' else ''
        year_value = self.current_year() if scope == 'year' else ''
        start_date = end_date = ''
        if scope == 'month' and not month:
            InfoBar.warning('没有可用月份', '请先同步记录。', parent=self._toast_parent(),
                            position=InfoBarPosition.TOP_RIGHT)
            return
        if scope == 'year' and not year_value:
            InfoBar.warning('没有可用年份', '请先同步记录。', parent=self._toast_parent(),
                            position=InfoBarPosition.TOP_RIGHT)
            return
        if scope == 'range':
            start_date, end_date = self.current_range()
            if start_date > end_date:
                InfoBar.warning('时间范围无效', '开始日期不能晚于结束日期。',
                                parent=self._toast_parent(), position=InfoBarPosition.TOP_RIGHT)
                return
        self._set_busy(True, mode='single', text='生成中…')
        self.status.setText('后台生成报告中，你可以先去其他页面…')
        name = effective_name(self.db)
        self.worker = ReportWorker(
            media_type, scope, month, name,
            start_date, end_date, year_value, self.current_theme(), self,
        )
        self.worker.succeeded.connect(self._on_generated)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def generate_all_months(self) -> None:
        if self._is_busy():
            return
        media_type = self.current_media_type()
        months = self.db.months(media_type)
        if not months:
            InfoBar.warning('没有可用月份', '请先同步记录。', parent=self._toast_parent(),
                            position=InfoBarPosition.TOP_RIGHT)
            return
        self._set_busy(True, mode='batch', text='生成中…')
        self.progress.setRange(0, len(months))
        self.progress.setValue(0)
        self.status.setText('正在后台批量生成月报，你可以先去其他页面…')
        name = effective_name(self.db)
        self.worker = BatchReportWorker(media_type, months, name,
                                        self.current_theme(), self)
        self.worker.progress.connect(self._on_batch_progress)
        self.worker.succeeded.connect(self._on_batch_done)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _on_batch_progress(self, message: str, current: int, total: int) -> None:
        self.status.setText(message)
        self.progress.setRange(0, total)
        self.progress.setValue(current)

    def _on_batch_done(self, results: list) -> None:
        self._set_busy(False)
        suffix = '（批量模式仅导出 HTML，如需 PNG 请单份生成）' if self.png_checkbox.isChecked() else ''
        self.status.setText(f'已生成 {len(results)} 份月报{suffix}。')
        InfoBar.success('批量生成完成', f'共生成 {len(results)} 份月报{suffix}。',
                        parent=self._toast_parent(), position=InfoBarPosition.TOP_RIGHT,
                        duration=5000 if suffix else 4000)
        if results:
            self._set_recent(results[0]['html'])
        self.refresh_reports()

    def _on_generated(self, result: dict) -> None:
        if self.png_checkbox.isChecked() and result.get('html'):
            self._pending_result = result
            self._set_button_loading(
                self.generate_button, self.generate_spinner, True, '    导出 PNG…',
            )
            self.status.setText('HTML 已就绪，后台导出 PNG 中，你可以先去其他页面…')
            html_path = Path(result['html'])
            png_path = html_path.with_suffix('.png')
            self._png_exporter = _AsyncPngExporter(html_path, png_path, self)
            self._png_exporter.succeeded.connect(self._on_png_done)
            self._png_exporter.failed.connect(self._on_png_failed)
            self._png_exporter.start()
            return
        self._finish_single(result)

    def _on_png_done(self, png_path: str) -> None:
        result = self._pending_result or {}
        result['png'] = png_path
        self._cleanup_exporter()
        self._finish_single(result)

    def _on_png_failed(self, error: str) -> None:
        result = self._pending_result or {}
        result['png_error'] = error
        self._cleanup_exporter()
        self._finish_single(result)

    def _cleanup_exporter(self) -> None:
        if self._png_exporter is not None:
            self._png_exporter.deleteLater()
            self._png_exporter = None
        self._pending_result = None

    def _finish_single(self, result: dict) -> None:
        self._set_busy(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(100)
        self.progress.hide()
        if result.get('html'):
            self._set_recent(result['html'])
        self.refresh_reports()
        if result.get('png'):
            message = '报告与 PNG 已生成。'
        elif result.get('png_error'):
            message = f"报告已生成，但 PNG 导出失败：{result['png_error']}"
        else:
            message = '报告已生成。'
        self.status.setText(message)
        if result.get('png_error'):
            InfoBar.warning('PNG 导出失败', result['png_error'],
                            parent=self._toast_parent(), position=InfoBarPosition.TOP_RIGHT,
                            duration=6000)
        else:
            InfoBar.success('生成完成', message, parent=self._toast_parent(),
                            position=InfoBarPosition.TOP_RIGHT, duration=4500)

    def _on_failed(self, error: str) -> None:
        self._cleanup_exporter()
        self._set_busy(False)
        self.progress.hide()
        self.status.setText(f'生成失败：{error}')
        InfoBar.error('生成失败', error, parent=self._toast_parent(),
                      position=InfoBarPosition.TOP_RIGHT, duration=6000)

    def _set_recent(self, path: str) -> None:
        self.recent_path = path
        self.recent_label.setText(Path(path).name)
        self.recent_label.setToolTip(path)
        self.open_button.setEnabled(bool(path))

    def open_recent(self) -> None:
        if self.recent_path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(self.recent_path).resolve())))

    def open_output_dir(self) -> None:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(REPORTS_DIR.resolve())))

    def mark_dirty(self) -> None:
        if self.isVisible():
            self.refresh_all()
        else:
            self._dirty = True

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._initialized:
            self._initialized = True
            self._initial_refresh()
        elif self._dirty:
            self._dirty = False
            self.refresh_all()

    def refresh_all(self) -> None:
        self.refresh_months()
        self.refresh_reports()
