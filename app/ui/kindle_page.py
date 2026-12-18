from __future__ import annotations

import sys
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QMimeData, QPoint, QPointF, QRectF, QSize, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QBrush, QColor, QDesktopServices, QDrag, QFont, QFontMetrics, QPainter, QPainterPath, QPalette, QPen, QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QFileDialog, QFrame, QGridLayout, QHBoxLayout,
    QHeaderView, QLabel, QSizePolicy, QSplitter, QStackedWidget, QTableWidget,
    QTableWidgetItem, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    Action, BodyLabel, CaptionLabel, CardWidget, ComboBox, DropDownPushButton,
    DropDownToolButton, FluentIcon, InfoBar, InfoBarPosition, LineEdit,
    MessageBox, MessageBoxBase, ProgressBar, PushButton, RoundMenu,
    SmoothScrollArea, StrongBodyLabel, SubtitleLabel, TitleLabel,
    TogglePushButton, TransparentToolButton, isDarkTheme, setCustomStyleSheet,
)

from app.apple_books import default_database_paths, import_annotations
from app.book_notes import count_book_notes
from app.db import Database
from app.kindle.device import (
    KindleDeviceInfo, KindleDeviceWatcher, auto_detection_supported,
)
from app.kindle.clippings import parse_clippings
from app.kindle.device_books import find_missing_groups, scan_device_books
from app.kindle.eject import EjectError, eject_device
from app.kindle.email import EMAIL_NATIVE_FORMATS, load_smtp_settings
from app.kindle.library import LocalLibrary, book_group_key, format_size
from app.kindle.optimize import default_preset, preset_items
from app.kindle.transfer import KINDLE_NATIVE_FORMATS, TransferWorker, transfer_target_name
from app.kindle.workers import (
    BatchEmailWorker, BatchOptimizeWorker, BatchSendWorker, CalibreMetadataWorker,
    EmailWorker, ImportWorker, OptimizeWorker, PreviewWorker, ScanWorker,
)
from app.ui.annotation_conflicts_dialog import show_annotation_conflicts
from app.ui.apple_books_import_dialog import AppleBooksImportDialog
from app.ui.all_book_notes_dialog import AllBookNotesDialog
from app.ui.auto_rules_dialog import AutoRulesDialog
from app.ui.book_notes_dialog import BookNotesDialog
from app.ui.batch_edit_dialog import BatchEditBooksDialog
from app.ui.calibre_import_dialog import CalibreImportDialog
from app.ui.device_library_dialog import DeviceLibraryDialog
from app.ui.edit_book_dialog import EditLocalBookDialog
from app.ui.elided_label import ElidedTextLabel, ElidedTitleLabel
from app.ui.highlight_delegate import HighlightDelegate
from app.ui.kindle_clippings_dialog import KindleClippingsDialog
from app.ui.preview_dialog import PreviewDialog
from app.ui.smtp_settings_dialog import SmtpSettingsDialog
from app.ui.styles import (
    cover_placeholder_style, divider_style, primary_button, progress_style,
    search_edit_style,
)
from app.ui.transfer_history_dialog import TransferHistoryDialog
from app.words import find_calibre

CONVERTIBLE_FORMATS = {
    'epub', 'azw', 'azw3', 'mobi', 'prc', 'txt', 'fb2', 'docx', 'rtf', 'html', 'htm',
}
FORMAT_ORDER = {'epub': 0, 'azw3': 1, 'mobi': 2, 'pdf': 3, 'txt': 4, 'azw': 5, 'prc': 6}
FILE_FILTER = (
    '电子书 (*.epub *.pdf *.mobi *.azw *.azw3 *.txt *.fb2 *.docx *.rtf '
    '*.lit *.djvu *.chm *.html *.htm);;所有文件 (*)'
)
COVER_WIDTH = 86
COVER_HEIGHT = 122


def _rounded_cover(path: str, width: int = COVER_WIDTH, height: int = COVER_HEIGHT,
                   radius: int = 7) -> QPixmap:
    """加载封面并做居中平滑缩放与圆角裁切。"""
    source = QPixmap(path) if path else QPixmap()
    if source.isNull():
        return QPixmap()
    scaled = source.scaled(width, height, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    canvas = QPixmap(width, height)
    canvas.fill(Qt.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    clip = QPainterPath()
    clip.addRoundedRect(QRectF(0, 0, width, height), radius, radius)
    painter.setClipPath(clip)
    x = (width - scaled.width()) // 2
    y = (height - scaled.height()) // 2
    painter.drawPixmap(x, y, scaled)
    painter.end()
    return canvas


class _DeviceStatusDot(QWidget):
    """抗锯齿设备连接指示点，替代字符圆点，保证视觉居中与层次感。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(18, 18)
        self._connected = False

    def set_connected(self, connected: bool) -> None:
        state = bool(connected)
        if state != self._connected:
            self._connected = state
            self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        if self._connected:
            halo = QColor(42, 168, 137, 48)
            core = QColor('#2aa889')
        else:
            halo = QColor(200, 122, 40, 42)
            core = QColor('#c87a28')
        center = QPointF(9.0, 9.0)
        painter.setBrush(halo)
        painter.drawEllipse(center, 8.0, 8.0)
        painter.setBrush(core)
        painter.drawEllipse(center, 4.0, 4.0)


class _BadgeLabel(QLabel):
    """紧凑语义标签，支持深浅双主题自动适配。"""

    def __init__(self, text: str = '', tone: str = 'neutral', parent=None):
        super().__init__(text, parent)
        self._tone = tone
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.apply_theme()

    def set_badge(self, text: str, tone: str = 'neutral') -> None:
        self.setText(text)
        self._tone = tone
        self.apply_theme()

    def apply_theme(self) -> None:
        dark = isDarkTheme()
        palettes = {
            'neutral': (
                'rgba(255,255,255,0.08)', '#cbd5e1', 'rgba(255,255,255,0.10)',
            ) if dark else (
                'rgba(15,23,42,0.06)', '#475569', 'rgba(15,23,42,0.08)',
            ),
            'accent': (
                'rgba(229,180,95,0.18)', '#f2cb7e', 'rgba(229,180,95,0.32)',
            ) if dark else (
                'rgba(229,180,95,0.22)', '#946212', 'rgba(180,126,32,0.28)',
            ),
            'success': (
                'rgba(42,168,137,0.18)', '#56d1b2', 'rgba(42,168,137,0.32)',
            ) if dark else (
                'rgba(42,168,137,0.14)', '#197962', 'rgba(42,168,137,0.28)',
            ),
            'info': (
                'rgba(96,165,250,0.16)', '#93c5fd', 'rgba(96,165,250,0.30)',
            ) if dark else (
                'rgba(59,130,246,0.11)', '#1d4ed8', 'rgba(59,130,246,0.22)',
            ),
        }
        bg, fg, border = palettes.get(self._tone, palettes['neutral'])
        self.setStyleSheet(
            f'QLabel{{background:{bg}; color:{fg}; border:1px solid {border};'
            ' border-radius:5px; padding:2px 7px; font-size:11px; font-weight:500;}'
        )


class _AlignedHeaderView(QHeaderView):
    """自绘表头：与 HighlightDelegate 共用 PAD_X，彻底消除原生表头与单元格文字偏移。"""

    PAD_X = HighlightDelegate.PAD_X

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self._select_mode = False
        self.setHighlightSections(False)
        self.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setFixedHeight(38)

    def set_select_mode(self, enabled: bool) -> None:
        state = bool(enabled)
        if state != self._select_mode:
            self._select_mode = state
            self.viewport().update()

    def _header_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(12)
        font.setWeight(QFont.DemiBold)
        return font

    def sectionSizeFromContents(self, logicalIndex: int) -> QSize:
        model = self.model()
        text = str(model.headerData(logicalIndex, Qt.Horizontal, Qt.DisplayRole) or '') if model else ''
        fm = QFontMetrics(self._header_font())
        return QSize(fm.horizontalAdvance(text) + self.PAD_X * 2 + 6, 38)

    def paintSection(self, painter: QPainter, rect, logicalIndex: int) -> None:
        if not rect.isValid():
            return
        dark = isDarkTheme()
        bg = QColor('#2c2c2c' if dark else '#f3f6fa')
        fg = QColor('#8d95a5' if dark else '#5f6b7a')
        border = QColor(255, 255, 255, 18) if dark else QColor(15, 23, 42, 23)

        painter.save()
        painter.fillRect(rect, bg)
        painter.fillRect(rect.x(), rect.bottom(), rect.width(), 1, border)

        model = self.model()
        if model is not None:
            text = str(model.headerData(logicalIndex, Qt.Horizontal, Qt.DisplayRole) or '')
            align = model.headerData(logicalIndex, Qt.Horizontal, Qt.TextAlignmentRole)
            if align is None:
                align = Qt.AlignLeft | Qt.AlignVCenter
            else:
                align = Qt.AlignmentFlag(int(align))
            painter.setFont(self._header_font())
            painter.setPen(fg)
            left_pad = (
                self.PAD_X + HighlightDelegate.CHECK_OFFSET
                if (self._select_mode and logicalIndex == 0) else self.PAD_X
            )
            painter.drawText(rect.adjusted(left_pad, 0, -self.PAD_X, 0), align, text)
        painter.restore()


def _status_color(status: str) -> QColor:
    dark = isDarkTheme()
    mapping = {
        '已优化': '#4fd1b0' if dark else '#187c64',
        '已关联': '#e5b45f' if dark else '#a06a14',
        '多格式': '#7cb2f4' if dark else '#2563eb',
        '重复': '#f59e0b' if dark else '#b45309',
        '外部': '#8d95a5' if dark else '#64748b',
    }
    return QColor(mapping.get(status, '#8d95a5' if dark else '#5f6b7a'))


class _GroupNameDialog(MessageBoxBase):
    """新建或重命名本地书库分组的轻量输入弹窗。"""

    def __init__(self, title: str, initial: str = '', parent=None):
        super().__init__(parent)
        self.widget.setMinimumWidth(420)
        self.yesButton.setText('确定')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(SubtitleLabel(title, self))
        self.name_edit = LineEdit(self)
        self.name_edit.setPlaceholderText('输入分组名称')
        self.name_edit.setText(initial)
        self.name_edit.selectAll()
        search_edit_style(self.name_edit)
        self.viewLayout.addWidget(self.name_edit)

    def group_name(self) -> str:
        return self.name_edit.text().strip()

    def validate(self) -> bool:
        if not self.group_name():
            self.name_edit.setFocus()
            return False
        return True


class _ReorderableBookTable(QTableWidget):
    """仿苹果风格行拖拽排序表格：悬浮圆角预览卡片 + 源行柔化 + 金色圆点插入线 + 边缘自动滚动。"""

    row_reordered = Signal(int, int)
    _MIME_TYPE = 'application/x-bookfilmjournal-row'

    def __init__(self, parent=None):
        super().__init__(parent)
        self._reorder_enabled = False
        self._drag_row = -1
        self._drop_insert_at = -1
        self.setDragDropOverwriteMode(False)
        self.setDropIndicatorShown(False)
        self.setDefaultDropAction(Qt.MoveAction)

    def set_reorder_enabled(self, enabled: bool) -> None:
        self._reorder_enabled = bool(enabled)
        self.setDragEnabled(self._reorder_enabled)
        self.setAcceptDrops(self._reorder_enabled)
        self.viewport().setAcceptDrops(self._reorder_enabled)
        self.setDragDropMode(
            QAbstractItemView.DragDrop if self._reorder_enabled else QAbstractItemView.NoDragDrop
        )
        if not self._reorder_enabled and (self._drag_row >= 0 or self._drop_insert_at >= 0):
            self._drag_row = -1
            self._drop_insert_at = -1
            self.viewport().update()

    def _calc_insert_at(self, pos: QPoint) -> int:
        if self.rowCount() <= 0:
            return 0
        target_index = self.indexAt(pos)
        if not target_index.isValid():
            return 0 if pos.y() < 0 else self.rowCount()
        row = target_index.row()
        rect = self.visualRect(target_index)
        return row if pos.y() < rect.center().y() else row + 1

    def _build_drag_pixmap(self, row: int) -> QPixmap:
        title_item = self.item(row, 0)
        fmt_item = self.item(row, 1)
        title = title_item.text().strip() if title_item else ''
        fmt = fmt_item.text().strip() if fmt_item else ''

        dark = isDarkTheme()
        card_w = max(240, min(self.viewport().width() - 24, 420))
        card_h = 44
        pad = 10  # 阴影留白
        w, h = card_w + pad * 2, card_h + pad * 2
        dpr = max(1.0, float(self.devicePixelRatioF()))

        pix = QPixmap(int(w * dpr), int(h * dpr))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.transparent)

        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)

        # 柔和悬浮阴影
        for step, alpha in ((6, 18), (4, 24), (2, 32)):
            s_rect = QRectF(pad - step * 0.35, pad + step * 0.5, card_w + step * 0.7, card_h)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, alpha if dark else alpha // 2 + 6))
            painter.drawRoundedRect(s_rect, 10, 10)

        # 圆角卡片底面 + 主题金色描边
        card_rect = QRectF(pad, pad, card_w, card_h)
        bg = QColor(44, 46, 52, 242) if dark else QColor(253, 252, 249, 246)
        border = QColor('#e5b45f') if dark else QColor('#c98a22')
        painter.setBrush(bg)
        painter.setPen(QPen(border, 1.25))
        painter.drawRoundedRect(card_rect, 10, 10)

        # 左侧三横线拖拽手柄
        handle_color = QColor(180, 186, 198, 190) if dark else QColor(120, 113, 108, 180)
        painter.setPen(QPen(handle_color, 1.6, Qt.SolidLine, Qt.RoundCap))
        hx = pad + 14
        cy = pad + card_h / 2
        for dy in (-4.5, 0.0, 4.5):
            painter.drawLine(QPointF(hx, cy + dy), QPointF(hx + 10, cy + dy))

        # 右侧格式胶囊
        fmt_w = 0
        if fmt:
            fmt_font = QFont(self.font())
            fmt_font.setPixelSize(11)
            fmt_font.setWeight(QFont.DemiBold)
            painter.setFont(fmt_font)
            fm_f = QFontMetrics(fmt_font)
            fmt_w = fm_f.horizontalAdvance(fmt) + 14
            pill_rect = QRectF(pad + card_w - fmt_w - 12, pad + 12, fmt_w, 20)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(229, 180, 95, 42) if dark else QColor(201, 138, 34, 28))
            painter.drawRoundedRect(pill_rect, 6, 6)
            painter.setPen(QColor('#f5d28e') if dark else QColor('#8a5a0d'))
            painter.drawText(pill_rect, Qt.AlignCenter, fmt)

        # 书名文本
        title_font = QFont(self.font())
        title_font.setPixelSize(13)
        title_font.setWeight(QFont.DemiBold)
        painter.setFont(title_font)
        fm_t = QFontMetrics(title_font)
        text_left = pad + 34
        text_right = pad + card_w - (fmt_w + 22 if fmt_w else 14)
        text_rect = QRectF(text_left, pad, max(40, text_right - text_left), card_h)
        elided = fm_t.elidedText(title, Qt.ElideRight, int(text_rect.width()))
        painter.setPen(QColor('#f8fafc') if dark else QColor('#1c1917'))
        painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter, elided)

        painter.end()
        return pix

    def mousePressEvent(self, event) -> None:
        if self._reorder_enabled and event.button() == Qt.LeftButton:
            pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
            idx = self.indexAt(pos)
            self._drag_row = idx.row() if idx.isValid() else -1
        else:
            self._drag_row = -1
        super().mousePressEvent(event)

    def startDrag(self, _supportedActions) -> None:
        if not self._reorder_enabled:
            return
        if self._drag_row < 0:
            self._drag_row = self.currentRow()
        if not (0 <= self._drag_row < self.rowCount()):
            return
        src = self._drag_row
        self._drop_insert_at = src
        self.viewport().update()

        mime = QMimeData()
        mime.setData(self._MIME_TYPE, str(src).encode('utf-8'))
        drag = QDrag(self)
        drag.setMimeData(mime)
        pix = self._build_drag_pixmap(src)
        drag.setPixmap(pix)
        drag.setHotSpot(QPoint(44, 32))
        try:
            drag.exec(Qt.MoveAction)
        finally:
            self._drag_row = -1
            self._drop_insert_at = -1
            self.viewport().update()

    def dragEnterEvent(self, event) -> None:
        if (
            self._reorder_enabled
            and event.source() is self
            and event.mimeData().hasFormat(self._MIME_TYPE)
            and self._drag_row >= 0
        ):
            event.setDropAction(Qt.MoveAction)
            event.accept()
            return
        event.ignore()

    def dragMoveEvent(self, event) -> None:
        if not (
            self._reorder_enabled
            and event.source() is self
            and event.mimeData().hasFormat(self._MIME_TYPE)
            and self._drag_row >= 0
        ):
            event.ignore()
            return
        pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
        # 靠近表格上下边缘时平滑自动滚动
        vp_h = self.viewport().height()
        vbar = self.verticalScrollBar()
        if pos.y() < 32 and vbar.value() > vbar.minimum():
            vbar.setValue(max(vbar.minimum(), vbar.value() - 12))
        elif pos.y() > vp_h - 32 and vbar.value() < vbar.maximum():
            vbar.setValue(min(vbar.maximum(), vbar.value() + 12))

        insert_at = self._calc_insert_at(pos)
        if insert_at != self._drop_insert_at:
            self._drop_insert_at = insert_at
            self.viewport().update()
        event.setDropAction(Qt.MoveAction)
        event.accept()

    def dragLeaveEvent(self, event) -> None:
        if self._drop_insert_at != -1:
            self._drop_insert_at = -1
            self.viewport().update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event) -> None:
        if not (
            self._reorder_enabled
            and event.source() is self
            and event.mimeData().hasFormat(self._MIME_TYPE)
            and self._drag_row >= 0
        ):
            event.ignore()
            return
        src = self._drag_row
        insert_at = self._drop_insert_at
        if insert_at < 0:
            pos = event.position().toPoint() if hasattr(event, 'position') else event.pos()
            insert_at = self._calc_insert_at(pos)
        self._drag_row = -1
        self._drop_insert_at = -1
        self.viewport().update()

        event.setDropAction(Qt.IgnoreAction)
        event.accept()
        if not (0 <= src < self.rowCount()):
            return
        insert_at = max(0, min(insert_at, self.rowCount()))
        if src < insert_at:
            insert_at -= 1
        if insert_at != src:
            self.row_reordered.emit(src, insert_at)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if self._drag_row < 0 or self._drop_insert_at < 0 or self.rowCount() <= 0:
            return
        painter = QPainter(self.viewport())
        painter.setRenderHint(QPainter.Antialiasing)
        dark = isDarkTheme()
        vp_w = self.viewport().width()

        # 源行柔化遮罩，营造“已被拎起”的层次感
        src_index = self.model().index(self._drag_row, 0)
        if src_index.isValid():
            src_y = self.visualRect(src_index).y()
            src_h = self.rowHeight(self._drag_row)
            veil = QColor(24, 24, 28, 130) if dark else QColor(243, 239, 230, 155)
            painter.fillRect(QRectF(0, src_y, vp_w, src_h), veil)

        # 仅当目标位置与源位置不同时绘制金色圆点插入线
        effective_dst = self._drop_insert_at - (1 if self._drag_row < self._drop_insert_at else 0)
        if effective_dst == self._drag_row:
            painter.end()
            return

        if self._drop_insert_at >= self.rowCount():
            last_idx = self.model().index(self.rowCount() - 1, 0)
            y = float(self.visualRect(last_idx).bottom()) + 1.0
        else:
            idx = self.model().index(self._drop_insert_at, 0)
            y = float(self.visualRect(idx).top())
        y = max(2.0, min(y, float(self.viewport().height()) - 2.0))

        accent = QColor('#e5b45f') if dark else QColor('#c98a22')
        painter.setPen(QPen(accent, 2.5, Qt.SolidLine, Qt.RoundCap))
        painter.drawLine(QPointF(14, y), QPointF(vp_w - 10, y))
        painter.setBrush(QColor('#1e1e1e') if dark else QColor('#fdfcf9'))
        painter.setPen(QPen(accent, 2.2))
        painter.drawEllipse(QPointF(12, y), 4.0, 4.0)
        painter.end()


class KindlePage(QWidget):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.library = LocalLibrary(db)
        self.books: list = []
        self.groups: list[list] = []
        self.book_groups: list = []
        self._active_group_id: Optional[int] = None  # None=全部, 0=未分组, >0=自定义组
        self._total_book_count = 0
        self._select_mode = False
        self._checked_keys: set[tuple[str, str]] = set()
        self.selected_id = 0
        self.selected_group = -1
        self.selected_format = ''
        self.device: Optional[KindleDeviceInfo] = None
        self._busy = False
        self._dirty = False
        self._workers: list[QThread] = []
        self._pending_send = False
        self._pending_send_book_id = 0
        self._pending_auto_optimize_ids: list[int] = []
        self._auto_send_root = ''
        self.setObjectName('kindlePage')
        self.setAcceptDrops(True)
        self._watcher = KindleDeviceWatcher(self)
        self._watcher.device_changed.connect(self._on_device_changed)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self._stop_workers)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._refresh_books)
        self._build_ui()
        self._refresh_books()
        self._on_device_changed(self._watcher.current)

    def _make_divider(self, parent=None) -> QFrame:
        line = QFrame(parent or self)
        line.setFixedHeight(1)
        line.setStyleSheet(divider_style())
        self._dividers.append(line)
        return line

    def _make_vdivider(self, parent=None, height: int = 20) -> QFrame:
        line = QFrame(parent or self)
        line.setFixedSize(1, height)
        line.setStyleSheet(divider_style())
        self._dividers.append(line)
        return line

    def _make_icon_button(self, icon, tooltip: str, slot, parent=None) -> TransparentToolButton:
        button = TransparentToolButton(icon, parent or self)
        button.setFixedSize(32, 32)
        button.setIconSize(QSize(15, 15))
        button.setToolTip(tooltip)
        button.clicked.connect(slot)
        return button

    def _build_ui(self) -> None:
        self._dividers: list[QFrame] = []
        self._badges: list[_BadgeLabel] = []
        self._section_labels: list[CaptionLabel] = []
        self._meta_key_labels: list[CaptionLabel] = []
        self._meta_val_labels: list[CaptionLabel] = []
        self._detail_status_ready = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 26, 32, 18)
        layout.setSpacing(14)

        # ---- 1. 顶部标题与核心导入操作 ----
        header = QHBoxLayout()
        header.setSpacing(8)
        title_box = QVBoxLayout()
        title_box.setSpacing(3)
        self.title_label = TitleLabel('本地书库', self)
        self.subtitle_label = BodyLabel('管理本地电子书，优化排版后通过 USB 或邮件发送到 Kindle', self)
        self.subtitle_label.setTextColor('#5f6b7a', '#8d95a5')
        title_box.addWidget(self.title_label)
        title_box.addWidget(self.subtitle_label)
        header.addLayout(title_box)
        header.addStretch(1)

        self.import_button = primary_button(FluentIcon.ADD, '导入书籍', self)
        self.import_button.setToolTip('选择一个或多个电子书文件，复制到书库')
        self.import_button.clicked.connect(self._import_books)
        header.addWidget(self.import_button)

        self.import_folder_button = PushButton(FluentIcon.FOLDER_ADD, '导入文件夹', self)
        self.import_folder_button.setToolTip('递归扫描文件夹并复制到书库')
        self.import_folder_button.clicked.connect(self._import_folder)
        header.addWidget(self.import_folder_button)

        self.more_import_button = DropDownPushButton(FluentIcon.MORE, '更多', self)
        self.more_import_button.setToolTip('扫描外部目录、补全 Calibre 元数据或打开书库')
        self.more_import_menu = RoundMenu(parent=self.more_import_button)
        self.scan_action = Action(FluentIcon.FOLDER, '扫描外部目录（不复制）', self)
        self.scan_action.triggered.connect(self._scan_directory)
        self.calibre_action = Action(FluentIcon.LIBRARY, '从 Calibre 补全元数据', self)
        self.calibre_action.triggered.connect(self._import_calibre_metadata)
        self.apple_notes_action = Action(FluentIcon.DOCUMENT, '导入 Apple Books 笔记', self)
        self.apple_notes_action.triggered.connect(self._import_apple_notes)
        self.all_notes_action = Action(FluentIcon.DOCUMENT, '全部图书笔记', self)
        self.all_notes_action.triggered.connect(self._open_all_book_notes)
        self.open_library_action = Action(FluentIcon.VIEW, '打开书库文件夹', self)
        self.open_library_action.triggered.connect(self._open_library)
        self.more_import_menu.addAction(self.scan_action)
        self.more_import_menu.addAction(self.calibre_action)
        self.more_import_menu.addAction(self.apple_notes_action)
        self.more_import_menu.addAction(self.all_notes_action)
        self.more_import_menu.addSeparator()
        self.more_import_menu.addAction(self.open_library_action)
        self.more_import_button.setMenu(self.more_import_menu)
        header.addWidget(self.more_import_button)
        layout.addLayout(header)

        # ---- 2. 搜索、分组筛选与多选入口（精简单行，无跳变） ----
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText('搜索书名、作者、出版社或标签')
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumWidth(220)
        self.search_edit.setFixedHeight(36)
        search_edit_style(self.search_edit)
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start(220))
        search_row.addWidget(self.search_edit, 1)

        self.group_combo = ComboBox(self)
        self.group_combo.setMinimumWidth(160)
        self.group_combo.setMaximumWidth(230)
        self.group_combo.setFixedHeight(36)
        self.group_combo.setToolTip('按分组筛选书籍')
        self.group_combo.currentIndexChanged.connect(self._on_group_filter_changed)
        search_row.addWidget(self.group_combo)

        self.group_menu_button = DropDownToolButton(FluentIcon.FOLDER_ADD, self)
        self.group_menu_button.setFixedSize(60, 36)
        self.group_menu_button.setToolTip('管理分组（新建、重命名、排序、删除）')
        self.group_menu = RoundMenu(parent=self.group_menu_button)
        self.new_group_action = Action(FluentIcon.ADD, '新建分组…', self)
        self.new_group_action.triggered.connect(self._create_group)
        self.rename_group_action = Action(FluentIcon.EDIT, '重命名当前分组…', self)
        self.rename_group_action.triggered.connect(self._rename_group)
        self.group_up_action = Action(FluentIcon.UP, '当前分组上移', self)
        self.group_up_action.triggered.connect(lambda: self._move_group_order(-1))
        self.group_down_action = Action(FluentIcon.DOWN, '当前分组下移', self)
        self.group_down_action.triggered.connect(lambda: self._move_group_order(1))
        self.delete_group_action = Action(FluentIcon.DELETE, '删除当前分组', self)
        self.delete_group_action.triggered.connect(self._delete_group)
        self.group_menu.addAction(self.new_group_action)
        self.group_menu.addAction(self.rename_group_action)
        self.group_menu.addSeparator()
        self.group_menu.addAction(self.group_up_action)
        self.group_menu.addAction(self.group_down_action)
        self.group_menu.addSeparator()
        self.group_menu.addAction(self.delete_group_action)
        self.group_menu_button.setMenu(self.group_menu)
        search_row.addWidget(self.group_menu_button)

        search_row.addWidget(self._make_vdivider(self, 18))

        self.select_mode_button = TogglePushButton(FluentIcon.CHECKBOX, '多选', self)
        self.select_mode_button.setObjectName('kindleSelectModeBtn')
        self.select_mode_button.setFixedHeight(36)
        self.select_mode_button.setToolTip('进入/退出多选模式，点击行即可勾选')
        self.select_mode_button.toggled.connect(self._set_select_mode)
        setCustomStyleSheet(
            self.select_mode_button,
            'ToggleButton#kindleSelectModeBtn{border-radius:7px;}'
            'ToggleButton#kindleSelectModeBtn:checked{'
            ' background-color:#c98a22; color:#ffffff;'
            ' border:1px solid #b57a19; border-bottom:1px solid #a66d14;'
            '}'
            'ToggleButton#kindleSelectModeBtn:checked:hover{'
            ' background-color:#b87b1a; border:1px solid #a66d14;'
            '}'
            'ToggleButton#kindleSelectModeBtn:checked:pressed{background-color:#a66d14;}',
            'ToggleButton#kindleSelectModeBtn{border-radius:7px;}'
            'ToggleButton#kindleSelectModeBtn:checked{'
            ' background-color:#e5b45f; color:#1c1917;'
            ' border:1px solid #e5b45f;'
            '}'
            'ToggleButton#kindleSelectModeBtn:checked:hover{'
            ' background-color:#ecc172; border:1px solid #ecc172;'
            '}'
            'ToggleButton#kindleSelectModeBtn:checked:pressed{background-color:#d4a34c;}',
        )
        search_row.addWidget(self.select_mode_button)

        self.refresh_books_button = self._make_icon_button(
            FluentIcon.SYNC, '刷新书库列表', self._refresh_books, self,
        )
        self.refresh_books_button.setFixedSize(36, 36)
        search_row.addWidget(self.refresh_books_button)

        self.lib_more_button = DropDownToolButton(FluentIcon.MORE, self)
        self.lib_more_button.setFixedSize(60, 36)
        self.lib_more_button.setToolTip('更多书库操作（清理重复、一键清空）')
        self.lib_more_menu = RoundMenu(parent=self.lib_more_button)
        self.cleanup_action = Action(FluentIcon.BRUSH, '清理重复书籍', self)
        self.cleanup_action.triggered.connect(self._cleanup_duplicates)
        self.clear_all_action = Action(FluentIcon.DELETE, '一键清空全部书库…', self)
        self.clear_all_action.triggered.connect(self._clear_all_books)
        self.lib_more_menu.addAction(self.cleanup_action)
        self.lib_more_menu.addSeparator()
        self.lib_more_menu.addAction(self.clear_all_action)
        self.lib_more_button.setMenu(self.lib_more_menu)
        search_row.addWidget(self.lib_more_button)
        layout.addLayout(search_row)

        # ---- 3. 主工作区：左侧书目卡片 + 右侧详情卡片 ----
        self.splitter = QSplitter(Qt.Horizontal, self)
        self.splitter.setChildrenCollapsible(False)
        self.splitter.setHandleWidth(12)

        # 左侧书目列表卡片
        self.list_card = CardWidget(self.splitter)
        self.list_card.setBorderRadius(12)
        list_card_layout = QVBoxLayout(self.list_card)
        list_card_layout.setContentsMargins(1, 1, 1, 1)
        list_card_layout.setSpacing(0)

        # 固定高度 44px 的上下文操作条：普通态 <-> 多选态原位切换，零高度/宽度跳变
        self.list_toolbar_stack = QStackedWidget(self.list_card)
        self.list_toolbar_stack.setFixedHeight(44)

        self.normal_bar = QFrame(self.list_toolbar_stack)
        self.normal_bar.setObjectName('kindleNormalBar')
        normal_layout = QHBoxLayout(self.normal_bar)
        normal_layout.setContentsMargins(14, 0, 10, 0)
        normal_layout.setSpacing(6)
        self.count_label = CaptionLabel('共 0 本', self.normal_bar)
        self.count_label.setTextColor('#5f6b7a', '#8d95a5')
        normal_layout.addWidget(self.count_label)
        self.reorder_hint_label = CaptionLabel('· 拖拽行可排序', self.normal_bar)
        self.reorder_hint_label.setTextColor('#64748b', '#7c8596')
        normal_layout.addWidget(self.reorder_hint_label)
        normal_layout.addStretch(1)
        self.move_book_group_button = PushButton(FluentIcon.FOLDER_ADD, '移至分组', self.normal_bar)
        self.move_book_group_button.setFixedHeight(28)
        self.move_book_group_button.setIconSize(QSize(13, 13))
        self.move_book_group_button.setToolTip('将当前选中书籍移动到指定分组')
        self.move_book_group_button.clicked.connect(self._batch_move_to_group)
        normal_layout.addWidget(self.move_book_group_button)
        self.list_toolbar_stack.addWidget(self.normal_bar)

        self.batch_bar = QFrame(self.list_toolbar_stack)
        self.batch_bar.setObjectName('kindleBatchBar')
        batch_layout = QHBoxLayout(self.batch_bar)
        batch_layout.setContentsMargins(12, 0, 10, 0)
        batch_layout.setSpacing(5)
        self.batch_count_label = QLabel('已选 0 本', self.batch_bar)
        self.batch_count_label.setAlignment(Qt.AlignCenter)
        self.batch_count_label.setFixedHeight(24)
        batch_layout.addWidget(self.batch_count_label)
        self.select_all_button = PushButton('全选', self.batch_bar)
        self.select_all_button.setFixedHeight(26)
        self.select_all_button.clicked.connect(self._select_all_checked)
        self.select_none_button = PushButton('反选', self.batch_bar)
        self.select_none_button.setFixedHeight(26)
        self.select_none_button.clicked.connect(self._invert_checked)
        batch_layout.addWidget(self.select_all_button)
        batch_layout.addWidget(self.select_none_button)
        batch_layout.addStretch(1)
        self.bar_move_button = PushButton(FluentIcon.FOLDER_ADD, '分组', self.batch_bar)
        self.bar_move_button.setFixedHeight(28)
        self.bar_move_button.setIconSize(QSize(13, 13))
        self.bar_move_button.clicked.connect(self._batch_move_to_group)
        self.bar_send_button = PushButton(FluentIcon.SEND, '发送', self.batch_bar)
        self.bar_send_button.setFixedHeight(28)
        self.bar_send_button.setIconSize(QSize(13, 13))
        self.bar_send_button.clicked.connect(self._batch_send)
        self.bar_delete_button = PushButton(FluentIcon.DELETE, '删除', self.batch_bar)
        self.bar_delete_button.setFixedHeight(28)
        self.bar_delete_button.setIconSize(QSize(13, 13))
        self.bar_delete_button.clicked.connect(self._batch_delete)
        self.bar_more_button = DropDownToolButton(FluentIcon.MORE, self.batch_bar)
        self.bar_more_button.setFixedSize(44, 28)
        self.bar_more_button.setIconSize(QSize(13, 13))
        self.bar_more_button.setToolTip('更多批量操作（优化排版、邮件发送、编辑信息、关联记录）')
        self.batch_menu = RoundMenu(parent=self.bar_more_button)
        self.batch_optimize_action = Action(FluentIcon.SYNC, '批量优化排版', self)
        self.batch_optimize_action.triggered.connect(self._batch_optimize)
        self.batch_email_action = Action(FluentIcon.MAIL, '批量邮件发送', self)
        self.batch_email_action.triggered.connect(self._batch_email)
        self.batch_edit_action = Action(FluentIcon.EDIT, '批量编辑信息', self)
        self.batch_edit_action.triggered.connect(self._batch_edit_metadata)
        self.batch_link_action = Action(FluentIcon.LINK, '批量关联读书记录', self)
        self.batch_link_action.triggered.connect(self._batch_link_records)
        self.batch_menu.addAction(self.batch_optimize_action)
        self.batch_menu.addAction(self.batch_email_action)
        self.batch_menu.addSeparator()
        self.batch_menu.addAction(self.batch_edit_action)
        self.batch_menu.addAction(self.batch_link_action)
        self.bar_more_button.setMenu(self.batch_menu)
        self.bar_done_button = PushButton('完成', self.batch_bar)
        self.bar_done_button.setFixedHeight(28)
        self.bar_done_button.clicked.connect(lambda: self.select_mode_button.setChecked(False))
        self._style_batch_controls()
        for btn in (
            self.bar_move_button, self.bar_send_button,
            self.bar_delete_button, self.bar_more_button, self.bar_done_button,
        ):
            batch_layout.addWidget(btn)
        self.list_toolbar_stack.addWidget(self.batch_bar)
        self.list_toolbar_stack.setCurrentIndex(0)
        list_card_layout.addWidget(self.list_toolbar_stack)

        self.list_stack = QStackedWidget(self.list_card)
        list_card_layout.addWidget(self.list_stack)

        self.table = _ReorderableBookTable(self.list_stack)
        self.table.setHorizontalHeader(_AlignedHeaderView(self.table))
        self.table.setColumnCount(4)
        self.table.setHorizontalHeaderLabels(['书名', '格式', '大小', '状态'])
        for col in (0, 1):
            hdr = self.table.horizontalHeaderItem(col)
            if hdr is not None:
                hdr.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        for col in (2, 3):
            hdr = self.table.horizontalHeaderItem(col)
            if hdr is not None:
                hdr.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.table.setFrameShape(QFrame.NoFrame)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(HighlightDelegate.ROW_HEIGHT)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.cellClicked.connect(self._on_table_cell_clicked)
        self.table.row_reordered.connect(self._on_row_reordered)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.set_reorder_enabled(False)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        header_view = self.table.horizontalHeader()
        header_view.setStretchLastSection(False)
        header_view.setSectionResizeMode(0, QHeaderView.Stretch)
        header_view.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header_view.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header_view.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header_view.setMinimumSectionSize(64)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.title_delegate = HighlightDelegate(self.table, highlight_column=0)
        self.table.setItemDelegate(self.title_delegate)
        self.list_stack.addWidget(self.table)

        # 空状态面板（书库为空或无搜索命中时居中展示）
        empty_page = QWidget(self.list_stack)
        empty_layout = QVBoxLayout(empty_page)
        empty_layout.setContentsMargins(48, 32, 48, 32)
        empty_layout.setSpacing(10)
        empty_layout.addStretch(1)
        self.empty_title = StrongBodyLabel('本地书库还是空的', empty_page)
        self.empty_title.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(self.empty_title)
        self.empty_label = QLabel(
            '拖入电子书文件到窗口，或点击下方按钮导入 / 扫描本地电子书。', empty_page,
        )
        self.empty_label.setAlignment(Qt.AlignCenter)
        self.empty_label.setWordWrap(True)
        self.empty_label.setMinimumHeight(38)
        empty_layout.addWidget(self.empty_label)
        empty_layout.addSpacing(4)
        self.empty_action_button = primary_button(FluentIcon.ADD, '导入书籍', empty_page)
        self.empty_action_button.clicked.connect(self._on_empty_action)
        empty_layout.addWidget(self.empty_action_button, 0, Qt.AlignHCenter)
        empty_layout.addStretch(1)
        self.list_stack.addWidget(empty_page)

        self.splitter.addWidget(self.list_card)

        # 右侧书籍详情卡片
        self.detail_card = CardWidget(self.splitter)
        self.detail_card.setBorderRadius(12)
        self.detail_card.setMinimumWidth(410)
        self.detail_card.setMaximumWidth(520)
        card_layout = QVBoxLayout(self.detail_card)
        card_layout.setContentsMargins(0, 0, 0, 0)
        card_layout.setSpacing(0)

        self.detail_stack = QStackedWidget(self.detail_card)
        card_layout.addWidget(self.detail_stack)

        # 详情空状态
        detail_empty = QWidget(self.detail_stack)
        detail_empty_layout = QVBoxLayout(detail_empty)
        detail_empty_layout.setContentsMargins(40, 28, 40, 28)
        detail_empty_layout.setSpacing(8)
        detail_empty_layout.addStretch(1)
        empty_detail_title = StrongBodyLabel('选择一本书查看详情', detail_empty)
        empty_detail_title.setAlignment(Qt.AlignCenter)
        detail_empty_layout.addWidget(empty_detail_title)
        self.empty_detail_hint = QLabel(
            '在左侧选中书目后，可切换格式、预览 Kindle 排版效果并直接发送。', detail_empty,
        )
        self.empty_detail_hint.setAlignment(Qt.AlignCenter)
        self.empty_detail_hint.setWordWrap(True)
        self.empty_detail_hint.setMinimumHeight(38)
        detail_empty_layout.addWidget(self.empty_detail_hint)
        detail_empty_layout.addStretch(1)
        self.detail_stack.addWidget(detail_empty)

        # 详情主内容（SmoothScrollArea，常规窗口高度下无需滚动即可完整展示）
        self.detail_scroll = SmoothScrollArea(self.detail_stack)
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.enableTransparentBackground()
        self.detail_scroll.setFrameShape(QFrame.NoFrame)
        self.detail_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        detail_content = QWidget()
        detail_content.setStyleSheet('background:transparent;')
        detail_layout = QVBoxLayout(detail_content)
        detail_layout.setContentsMargins(20, 16, 20, 16)
        detail_layout.setSpacing(11)
        self.detail_scroll.setWidget(detail_content)
        self.detail_stack.addWidget(self.detail_scroll)

        # 3.1 书籍头部（封面 + 标题/作者/状态标签横向排布，节省纵向空间）
        hero_row = QHBoxLayout()
        hero_row.setSpacing(14)
        self.cover_label = QLabel(detail_content)
        self.cover_label.setFixedSize(COVER_WIDTH, COVER_HEIGHT)
        self.cover_label.setAlignment(Qt.AlignCenter)
        self.cover_label.setWordWrap(True)
        self.cover_label.setText('无封面')
        self.cover_label.setStyleSheet(cover_placeholder_style())
        hero_row.addWidget(self.cover_label, 0, Qt.AlignTop)

        hero_info = QVBoxLayout()
        hero_info.setSpacing(5)
        self.detail_title = ElidedTitleLabel('选择一本书', detail_content)
        self.detail_title.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        title_font = QFont(self.detail_title.font())
        title_font.setPixelSize(16)
        title_font.setWeight(QFont.DemiBold)
        self.detail_title.setFont(title_font)
        hero_info.addWidget(self.detail_title)

        self.detail_author = CaptionLabel('', detail_content)
        self.detail_author.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.detail_author.setTextColor('#5f6b7a', '#8d95a5')
        hero_info.addWidget(self.detail_author)

        hero_info.addSpacing(2)
        badges_row = QHBoxLayout()
        badges_row.setSpacing(6)
        self.badge_format = _BadgeLabel('', 'info', detail_content)
        self.badge_size = _BadgeLabel('', 'neutral', detail_content)
        self.badge_source = _BadgeLabel('', 'neutral', detail_content)
        self.badge_linked = _BadgeLabel('已关联记录', 'accent', detail_content)
        for badge in (self.badge_format, self.badge_size, self.badge_source, self.badge_linked):
            self._badges.append(badge)
            badges_row.addWidget(badge)
        badges_row.addStretch(1)
        hero_info.addLayout(badges_row)

        hero_info.addSpacing(4)
        self.detail_status = CaptionLabel('', detail_content)
        self.detail_status.setWordWrap(True)
        hero_info.addWidget(self.detail_status)
        hero_info.addStretch(1)
        hero_row.addLayout(hero_info, 1)
        detail_layout.addLayout(hero_row)

        # 3.2 扩展元数据区（按非空字段动态重排，避免左上/右上出现空洞）
        self.meta_container = QWidget(detail_content)
        meta_vbox = QVBoxLayout(self.meta_container)
        meta_vbox.setContentsMargins(0, 0, 0, 0)
        meta_vbox.setSpacing(8)

        self.meta_grid_widget = QWidget(self.meta_container)
        self.meta_grid = QGridLayout(self.meta_grid_widget)
        self.meta_grid.setContentsMargins(0, 0, 0, 0)
        self.meta_grid.setHorizontalSpacing(10)
        self.meta_grid.setVerticalSpacing(6)
        self.meta_grid.setColumnStretch(1, 1)
        self.meta_grid.setColumnStretch(3, 1)
        self._meta_fields: dict[str, tuple[CaptionLabel, ElidedTextLabel]] = {}
        for field_key, field_label in (
            ('series', '系列'), ('publisher', '出版社'), ('language', '语言'), ('tags', '标签')
        ):
            k_lbl = CaptionLabel(field_label, self.meta_grid_widget)
            k_lbl.setTextColor('#64748b', '#7f8899')
            k_lbl.setFixedWidth(40)
            k_lbl.setVisible(False)
            v_lbl = ElidedTextLabel('', self.meta_grid_widget)
            v_lbl.setVisible(False)
            self._meta_key_labels.append(k_lbl)
            self._meta_val_labels.append(v_lbl)
            self._meta_fields[field_key] = (k_lbl, v_lbl)
        meta_vbox.addWidget(self.meta_grid_widget)

        self.detail_desc = QLabel('', self.meta_container)
        self.detail_desc.setWordWrap(True)
        self.detail_desc.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        meta_vbox.addWidget(self.detail_desc)
        detail_layout.addWidget(self.meta_container)

        detail_layout.addWidget(self._make_divider(detail_content))

        # 3.3 排版优化区（格式、预设、预览与转换严格归属同一流程）
        optimize_section = QVBoxLayout()
        optimize_section.setSpacing(8)
        optimize_title = CaptionLabel('排版优化', detail_content)
        self._section_labels.append(optimize_title)
        optimize_section.addWidget(optimize_title)

        self.format_row_widget = QWidget(detail_content)
        format_row = QHBoxLayout(self.format_row_widget)
        format_row.setContentsMargins(0, 0, 0, 0)
        format_row.setSpacing(10)
        fmt_lbl = CaptionLabel('格式', self.format_row_widget)
        fmt_lbl.setFixedWidth(34)
        fmt_lbl.setTextColor('#5f6b7a', '#8d95a5')
        format_row.addWidget(fmt_lbl)
        self.format_combo = ComboBox(self.format_row_widget)
        self.format_combo.currentIndexChanged.connect(lambda _index: self._on_format_changed())
        format_row.addWidget(self.format_combo, 1)
        optimize_section.addWidget(self.format_row_widget)

        preset_row = QHBoxLayout()
        preset_row.setSpacing(10)
        preset_lbl = CaptionLabel('预设', detail_content)
        preset_lbl.setFixedWidth(34)
        preset_lbl.setTextColor('#5f6b7a', '#8d95a5')
        preset_row.addWidget(preset_lbl)
        self.preset_combo = ComboBox(detail_content)
        for key, name in preset_items():
            self.preset_combo.addItem(name, userData=key)
        preset_row.addWidget(self.preset_combo, 1)
        optimize_section.addLayout(preset_row)

        optimize_actions = QHBoxLayout()
        optimize_actions.setSpacing(8)
        self.preview_button = PushButton(FluentIcon.VIEW, '预览排版', detail_content)
        self.preview_button.setToolTip('预览当前排版预设在 Kindle 上的效果')
        self.preview_button.clicked.connect(self._open_preview)
        optimize_actions.addWidget(self.preview_button, 1)
        self.optimize_button = PushButton(FluentIcon.SYNC, '转换 / 优化', detail_content)
        self.optimize_button.clicked.connect(self._optimize_current)
        optimize_actions.addWidget(self.optimize_button, 1)
        optimize_section.addLayout(optimize_actions)
        detail_layout.addLayout(optimize_section)

        detail_layout.addWidget(self._make_divider(detail_content))

        # 3.4 发送到 Kindle 区（USB 与邮件两种发送方式并列，齿轮紧贴邮件）
        send_section = QVBoxLayout()
        send_section.setSpacing(8)
        send_title = CaptionLabel('发送到 Kindle', detail_content)
        self._section_labels.append(send_title)
        send_section.addWidget(send_title)

        send_row = QHBoxLayout()
        send_row.setSpacing(8)
        self.send_button = primary_button(FluentIcon.SEND, 'USB 发送', detail_content)
        self.send_button.setToolTip('通过 USB 发送到已连接的 Kindle（必要时自动转换格式）')
        self.send_button.clicked.connect(self._send_current)
        send_row.addWidget(self.send_button, 1)
        self.email_button = PushButton(FluentIcon.MAIL, '邮件发送', detail_content)
        self.email_button.setToolTip('通过邮箱发送到 Kindle（MTP 设备兜底）')
        self.email_button.clicked.connect(self._email_current)
        send_row.addWidget(self.email_button, 1)
        self.smtp_settings_button = self._make_icon_button(
            FluentIcon.SETTING, '邮件发送设置', self._open_smtp_settings, detail_content,
        )
        send_row.addWidget(self.smtp_settings_button)
        send_section.addLayout(send_row)
        detail_layout.addLayout(send_section)

        detail_layout.addWidget(self._make_divider(detail_content))

        # 3.5 书籍管理区（日常查看/编辑与右侧独立的移除操作清晰隔离）
        manage_section = QVBoxLayout()
        manage_section.setSpacing(8)
        manage_title = CaptionLabel('书籍管理', detail_content)
        self._section_labels.append(manage_title)
        manage_section.addWidget(manage_title)

        manage_row = QHBoxLayout()
        manage_row.setSpacing(8)
        self.edit_button = PushButton(FluentIcon.EDIT, '编辑', detail_content)
        self.edit_button.setToolTip('编辑书名、作者、系列、标签、封面与关联记录')
        self.edit_button.clicked.connect(self._edit_current)
        manage_row.addWidget(self.edit_button, 1)
        self.open_button = PushButton(FluentIcon.VIEW, '打开文件', detail_content)
        self.open_button.setToolTip('用系统默认阅读器打开本地电子书文件')
        self.open_button.clicked.connect(self._open_book)
        manage_row.addWidget(self.open_button, 1)
        self.notes_button = PushButton(FluentIcon.DOCUMENT, '笔记', detail_content)
        self.notes_button.setToolTip('查看本书的 Kindle 和 Apple Books 笔记')
        self.notes_button.clicked.connect(self._open_book_clippings)
        manage_row.addWidget(self.notes_button, 1)
        self.delete_button = self._make_icon_button(
            FluentIcon.DELETE, '移除当前格式（可从回收站恢复）', self._delete_current, detail_content,
        )
        manage_row.addWidget(self.delete_button)
        manage_section.addLayout(manage_row)
        detail_layout.addLayout(manage_section)

        detail_layout.addStretch(1)
        self.splitter.addWidget(self.detail_card)
        self.splitter.setStretchFactor(0, 1)
        self.splitter.setStretchFactor(1, 0)
        self.splitter.setSizes([610, 440])
        layout.addWidget(self.splitter, 1)

        # ---- 4. 底部 Kindle 设备连接栏 ----
        self.device_card = CardWidget(self)
        self.device_card.setBorderRadius(12)
        device_layout = QHBoxLayout(self.device_card)
        device_layout.setContentsMargins(16, 11, 14, 11)
        device_layout.setSpacing(10)

        self.device_dot = _DeviceStatusDot(self.device_card)
        device_layout.addWidget(self.device_dot, 0, Qt.AlignVCenter)

        device_text = QVBoxLayout()
        device_text.setSpacing(2)
        self.device_label = StrongBodyLabel('未连接 Kindle', self.device_card)
        self.device_hint = CaptionLabel(
            'Windows 下插入 Kindle 后自动识别（大容量存储模式）；MTP 模式暂不支持。'
            if auto_detection_supported()
            else '当前仅 Windows 自动检测；可手动选择 Kindle 磁盘目录。',
            self.device_card,
        )
        self.device_hint.setTextColor('#5f6b7a', '#8d95a5')
        device_text.addWidget(self.device_label)
        device_text.addWidget(self.device_hint)
        device_layout.addLayout(device_text, 1)

        self.manual_button = PushButton(FluentIcon.FOLDER, '选择文件夹', self.device_card)
        self.manual_button.clicked.connect(self._choose_device_folder)
        device_layout.addWidget(self.manual_button)
        self.device_books_button = PushButton(FluentIcon.LIBRARY, '设备书单', self.device_card)
        self.device_books_button.clicked.connect(self._open_device_library)
        device_layout.addWidget(self.device_books_button)
        self.clippings_button = PushButton(FluentIcon.DOCUMENT, '导入笔记', self.device_card)
        self.clippings_button.setToolTip('导入 Kindle 的 My Clippings.txt')
        self.clippings_button.clicked.connect(self._open_clippings)
        device_layout.addWidget(self.clippings_button)
        self.open_device_button = PushButton(FluentIcon.VIEW, '打开设备', self.device_card)
        self.open_device_button.clicked.connect(self._open_device)
        device_layout.addWidget(self.open_device_button)

        device_layout.addWidget(self._make_vdivider(self.device_card, 20))

        self.history_button = self._make_icon_button(
            FluentIcon.HISTORY, '传输记录', self._open_transfer_history, self.device_card,
        )
        device_layout.addWidget(self.history_button)
        self.rules_button = self._make_icon_button(
            FluentIcon.SETTING, '自动规则', self._open_auto_rules, self.device_card,
        )
        device_layout.addWidget(self.rules_button)
        self.eject_button = self._make_icon_button(
            FluentIcon.POWER_BUTTON, '安全弹出设备', self._eject_device, self.device_card,
        )
        device_layout.addWidget(self.eject_button)
        self.refresh_device_button = self._make_icon_button(
            FluentIcon.SYNC, '重新检测 Kindle 设备', self._refresh_device, self.device_card,
        )
        device_layout.addWidget(self.refresh_device_button)
        layout.addWidget(self.device_card)

        # ---- 5. 任务进度条（空闲时完全隐藏，避免底部留白） ----
        self.progress_container = QWidget(self)
        progress_layout = QVBoxLayout(self.progress_container)
        progress_layout.setContentsMargins(2, 0, 2, 0)
        progress_layout.setSpacing(4)
        self.progress = ProgressBar(self.progress_container)
        self.progress.setFixedHeight(6)
        progress_layout.addWidget(self.progress)
        self.progress_label = CaptionLabel('', self.progress_container)
        self.progress_label.setWordWrap(True)
        self.progress_label.setTextColor('#5f6b7a', '#8d95a5')
        progress_layout.addWidget(self.progress_label)
        self.progress_container.setVisible(False)
        layout.addWidget(self.progress_container)

        self.apply_theme()

    def _on_empty_action(self) -> None:
        if self.search_edit.text().strip():
            self.search_edit.clear()
        else:
            self._import_books()

    @staticmethod
    def _group_key(group) -> tuple[str, str]:
        if not group:
            return ('', '')
        first = group[0]
        return book_group_key(first['title'] or '', first['authors'] or '')

    @staticmethod
    def _primary_row(group):
        for row in group:
            if str(row['optimized_path'] or ''):
                return row
        for row in group:
            if str(row['cover_path'] or ''):
                return row
        return group[0]

    @staticmethod
    def _row_for_format(group, book_format: str):
        target = str(book_format or '').lower()
        for row in group:
            if str(row['format'] or '').lower() == target:
                return row
        return KindlePage._primary_row(group)

    def _current_group(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.groups):
            return self.groups[row]
        if 0 <= self.selected_group < len(self.groups):
            return self.groups[self.selected_group]
        return None

    def _selected_groups(self) -> list[list]:
        if self._select_mode:
            return [
                group for group in self.groups
                if self._group_key(group) in self._checked_keys
            ]
        current = self._current_group()
        return [current] if current is not None else []

    def _set_select_mode(self, enabled: bool) -> None:
        self._select_mode = bool(enabled)
        if not self._select_mode:
            self._checked_keys.clear()
        self.title_delegate.select_mode = self._select_mode
        header = self.table.horizontalHeader()
        if isinstance(header, _AlignedHeaderView):
            header.set_select_mode(self._select_mode)
        self.table.setCursor(Qt.PointingHandCursor if self._select_mode else Qt.ArrowCursor)
        self.table.setSelectionMode(
            QAbstractItemView.NoSelection if self._select_mode else QAbstractItemView.SingleSelection
        )
        self.list_toolbar_stack.setCurrentIndex(1 if self._select_mode else 0)
        if self._select_mode:
            self.table.clearSelection()
        self._refresh_books()

    def _on_table_cell_clicked(self, row: int, _col: int) -> None:
        if not self._select_mode or not (0 <= row < len(self.groups)):
            return
        group = self.groups[row]
        key = self._group_key(group)
        if key in self._checked_keys:
            self._checked_keys.discard(key)
            checked = False
        else:
            self._checked_keys.add(key)
            checked = True
        item = self.table.item(row, 0)
        if item is not None:
            self.table.blockSignals(True)
            item.setData(Qt.CheckStateRole, Qt.Checked if checked else Qt.Unchecked)
            self.table.blockSignals(False)
            self.table.viewport().update()
        self.selected_group = row
        formats = {str(entry['format'] or '').lower() for entry in group}
        if self.selected_format not in formats:
            self.selected_format = str(self._primary_row(group)['format'] or '')
        self._show_group(group)
        self._update_selection_actions()

    def _select_all_checked(self) -> None:
        self._checked_keys = {self._group_key(g) for g in self.groups}
        self._sync_table_check_states()
        self._update_selection_actions()

    def _invert_checked(self) -> None:
        all_keys = {self._group_key(g) for g in self.groups}
        self._checked_keys = all_keys - self._checked_keys
        self._sync_table_check_states()
        self._update_selection_actions()

    def _sync_table_check_states(self) -> None:
        self.table.blockSignals(True)
        for index, group in enumerate(self.groups):
            item = self.table.item(index, 0)
            if item is not None:
                item.setData(
                    Qt.CheckStateRole,
                    Qt.Checked if self._group_key(group) in self._checked_keys else Qt.Unchecked,
                )
        self.table.blockSignals(False)
        self.table.viewport().update()

    def _refresh_group_combo(self) -> None:
        self.book_groups = self.db.list_local_book_groups()
        all_rows = self.db.list_local_books('')
        self._total_book_count = len(all_rows)
        counts: dict[int, int] = {}
        for row in all_rows:
            gid = int(row['group_id'] or 0)
            counts[gid] = counts.get(gid, 0) + 1
        valid_ids = {int(g['id']) for g in self.book_groups}
        if self._active_group_id is not None and self._active_group_id > 0:
            if self._active_group_id not in valid_ids:
                self._active_group_id = None
        self.group_combo.blockSignals(True)
        self.group_combo.clear()
        self.group_combo.addItem(f'全部书籍 ({len(all_rows)})', userData=None)
        self.group_combo.addItem(f'未分组 ({counts.get(0, 0)})', userData=0)
        selected_idx = 0 if self._active_group_id is None else (1 if self._active_group_id == 0 else 0)
        for pos, g in enumerate(self.book_groups, start=2):
            gid = int(g['id'])
            self.group_combo.addItem(f'{g["name"]} ({counts.get(gid, 0)})', userData=gid)
            if self._active_group_id == gid:
                selected_idx = pos
        self.group_combo.setCurrentIndex(selected_idx)
        self.group_combo.blockSignals(False)
        is_custom = self._active_group_id is not None and self._active_group_id > 0
        self.rename_group_action.setEnabled(not self._busy and is_custom)
        self.delete_group_action.setEnabled(not self._busy and is_custom)
        idx = next(
            (i for i, g in enumerate(self.book_groups) if int(g['id']) == self._active_group_id),
            -1,
        )
        self.group_up_action.setEnabled(not self._busy and is_custom and idx > 0)
        self.group_down_action.setEnabled(
            not self._busy and is_custom and 0 <= idx < len(self.book_groups) - 1
        )

    def _on_group_filter_changed(self) -> None:
        self._active_group_id = self.group_combo.currentData()
        self._checked_keys.clear()
        self._refresh_books()

    def _create_group(self) -> None:
        dialog = _GroupNameDialog('新建分组', '', self.window())
        if not dialog.exec():
            return
        try:
            gid = self.db.create_local_book_group(dialog.group_name())
        except ValueError as exc:
            InfoBar.warning('无法创建', str(exc), parent=self, position=InfoBarPosition.TOP_RIGHT)
            return
        self._active_group_id = gid
        self._refresh_books()
        InfoBar.success('已创建分组', f'已创建「{dialog.group_name()}」。',
                        parent=self, position=InfoBarPosition.TOP_RIGHT, duration=3000)

    def _rename_group(self) -> None:
        if not self._active_group_id or self._active_group_id <= 0:
            return
        current = next(
            (g for g in self.book_groups if int(g['id']) == self._active_group_id), None,
        )
        if current is None:
            return
        dialog = _GroupNameDialog('重命名分组', str(current['name'] or ''), self.window())
        if not dialog.exec():
            return
        try:
            self.db.rename_local_book_group(int(current['id']), dialog.group_name())
        except ValueError as exc:
            InfoBar.warning('无法重命名', str(exc), parent=self, position=InfoBarPosition.TOP_RIGHT)
            return
        self._refresh_books()
        InfoBar.success('已重命名', f'分组已改为「{dialog.group_name()}」。',
                        parent=self, position=InfoBarPosition.TOP_RIGHT, duration=3000)

    def _delete_group(self) -> None:
        if not self._active_group_id or self._active_group_id <= 0:
            return
        current = next(
            (g for g in self.book_groups if int(g['id']) == self._active_group_id), None,
        )
        if current is None:
            return
        box = MessageBox(
            '删除分组',
            f'确定删除分组「{current["name"]}」吗？\n组内书籍不会被删除，会自动移回「未分组」。',
            self.window(),
        )
        box.yesButton.setText('删除分组')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        self.db.delete_local_book_group(int(current['id']))
        self._active_group_id = None
        self._refresh_books()
        InfoBar.success('已删除分组', '组内书籍已移回「未分组」。',
                        parent=self, position=InfoBarPosition.TOP_RIGHT, duration=3000)

    def _move_group_order(self, direction: int) -> None:
        if not self._active_group_id or self._active_group_id <= 0:
            return
        if self.db.swap_local_book_group_order(int(self._active_group_id), direction):
            self._refresh_group_combo()

    def _batch_move_to_group(self) -> None:
        selected = self._selected_groups()
        if not selected:
            InfoBar.info('请先选择书籍', '先选中要移动的书籍再操作。',
                         parent=self, position=InfoBarPosition.TOP_RIGHT)
            return
        menu = RoundMenu(parent=self)
        ungroup = Action(FluentIcon.REMOVE, '未分组', self)
        ungroup.triggered.connect(lambda _c=False: self._apply_move_to_group(selected, 0, '未分组'))
        menu.addAction(ungroup)
        groups = self.db.list_local_book_groups()
        if groups:
            menu.addSeparator()
        for g in groups:
            gid = int(g['id'])
            name = str(g['name'] or '')
            act = Action(FluentIcon.FOLDER, name, self)
            act.triggered.connect(
                lambda _c=False, target=gid, label=name: self._apply_move_to_group(selected, target, label)
            )
            menu.addAction(act)
        menu.addSeparator()
        create_act = Action(FluentIcon.ADD, '新建分组并移入…', self)
        create_act.triggered.connect(lambda _c=False: self._create_group_and_move(selected))
        menu.addAction(create_act)
        anchor = self.bar_move_button if self._select_mode else self.move_book_group_button
        menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))

    def _create_group_and_move(self, selected: list[list]) -> None:
        dialog = _GroupNameDialog('新建分组并移入', '', self.window())
        if not dialog.exec():
            return
        try:
            gid = self.db.create_local_book_group(dialog.group_name())
        except ValueError as exc:
            InfoBar.warning('无法创建', str(exc), parent=self, position=InfoBarPosition.TOP_RIGHT)
            return
        self._apply_move_to_group(selected, gid, dialog.group_name())

    def _apply_move_to_group(self, selected: list[list], group_id: int, label: str) -> None:
        book_ids = [int(row['id']) for group in selected for row in group]
        self.db.move_local_books_to_group(book_ids, group_id)
        self._refresh_books()
        InfoBar.success('已移至分组', f'已将 {len(selected)} 本书移至「{label}」。',
                        parent=self, position=InfoBarPosition.TOP_RIGHT, duration=3000)

    def _on_row_reordered(self, src: int, dst: int) -> None:
        if self._busy or self._select_mode or self.search_edit.text().strip():
            return
        if not (0 <= src < len(self.groups) and 0 <= dst < len(self.groups)) or src == dst:
            return
        key = self._group_key(self.groups[src])
        moved = self.groups.pop(src)
        self.groups.insert(dst, moved)
        visible_ordered_ids = [int(item['id']) for group in self.groups for item in group]
        if self._active_group_id is None:
            self.db.reorder_local_books(visible_ordered_ids)
        else:
            # 在分组视图内拖拽时，只重排该分组书籍在全局列表中的槽位，绝不扰乱其他分组的顺序。
            all_ids = [int(row['id']) for row in self.db.list_local_books('')]
            visible_set = set(visible_ordered_ids)
            it = iter(visible_ordered_ids)
            merged_ids = [next(it) if bid in visible_set else bid for bid in all_ids]
            self.db.reorder_local_books(merged_ids)
        self._refresh_books(select_key=key)

    def _clear_all_books(self) -> None:
        all_rows = self.db.list_local_books('')
        if not all_rows:
            InfoBar.info('书库已为空', '没有可清空的书籍。',
                         parent=self, position=InfoBarPosition.TOP_RIGHT)
            return
        box = MessageBox(
            '一键清空本地书库',
            f'将清空本地书库中的全部 {len(all_rows)} 条记录。\n'
            '所有记录会移到回收站，可随时恢复；外部原文件不会被删除。确定继续吗？',
            self.window(),
        )
        box.yesButton.setText('清空书库')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        count = self.db.clear_local_books()
        self._checked_keys.clear()
        self._refresh_books()
        InfoBar.success(
            '已清空书库', f'已将 {count} 条书籍记录移至回收站。',
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
        )

    def _update_selection_actions(self) -> None:
        selected = self._selected_groups()
        count = len(self.groups)
        has_sel = len(selected) >= 1
        self.count_label.setText(f'共 {count} 本')
        self.batch_count_label.setText(f'已选 {len(selected)} 本')
        self.batch_optimize_action.setEnabled(not self._busy and has_sel)
        self.batch_email_action.setEnabled(not self._busy and has_sel)
        self.batch_edit_action.setEnabled(not self._busy and has_sel)
        self.batch_link_action.setEnabled(not self._busy and has_sel)
        self.bar_move_button.setEnabled(not self._busy and has_sel)
        self.bar_send_button.setEnabled(not self._busy and self.device is not None and has_sel)
        self.bar_delete_button.setEnabled(not self._busy and has_sel)
        self.bar_more_button.setEnabled(not self._busy and has_sel)
        self.move_book_group_button.setEnabled(not self._busy and has_sel)
        searching = bool(self.search_edit.text().strip())
        can_reorder = not self._busy and not self._select_mode and not searching and len(self.groups) > 1
        self.table.set_reorder_enabled(can_reorder)
        if searching:
            self.reorder_hint_label.setText('· 清空搜索后可拖拽排序')
            self.reorder_hint_label.setVisible(bool(self.groups))
        else:
            self.reorder_hint_label.setText('· 拖拽行可排序')
            self.reorder_hint_label.setVisible(len(self.groups) > 1)
        self.cleanup_action.setEnabled(not self._busy and bool(self.groups))
        self.clear_all_action.setEnabled(not self._busy and self._total_book_count > 0)

    def _refresh_books(self, *_args, select_key=None) -> None:
        self._refresh_group_combo()
        search = self.search_edit.text().strip()
        self.title_delegate.search_text = search
        previous_group = self._current_group()
        previous_key = select_key or (self._group_key(previous_group) if previous_group else ('', ''))
        rows = self.db.list_local_books(search, group_id=self._active_group_id)
        grouped: dict[tuple[str, str], list] = {}
        for row in rows:
            key = book_group_key(row['title'] or '', row['authors'] or '')
            grouped.setdefault(key, []).append(row)
        self.books = rows
        self.groups = list(grouped.values())
        if self.groups:
            self.list_stack.setCurrentIndex(0)
        else:
            if search:
                self.empty_title.setText('没有找到匹配的书籍')
                self.empty_label.setText(f'没有包含「{search}」的书目，可以换个关键词试试。')
                self.empty_action_button.setText('清空搜索')
            else:
                self.empty_title.setText('本地书库还是空的')
                self.empty_label.setText('拖入电子书文件到窗口，或点击下方按钮导入 / 扫描本地电子书。')
                self.empty_action_button.setText('导入书籍')
            self.list_stack.setCurrentIndex(1)
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        selected_row = -1
        muted_brush = QBrush(QColor('#8d95a5' if isDarkTheme() else '#5f6b7a'))
        for index, group in enumerate(self.groups):
            primary = self._primary_row(group)
            self.table.insertRow(index)
            self.table.setRowHeight(index, 44)
            title_text = str(primary['title'] or '')
            authors_text = str(primary['authors'] or '').strip()
            title_item = QTableWidgetItem(title_text)
            title_item.setToolTip(f'{title_text} — {authors_text}' if authors_text else title_text)
            if self._select_mode:
                title_item.setData(
                    Qt.CheckStateRole,
                    Qt.Checked if self._group_key(group) in self._checked_keys else Qt.Unchecked,
                )
            self.table.setItem(index, 0, title_item)
            formats = sorted(
                {str(row['format'] or '').lower() for row in group if row['format']},
                key=lambda value: FORMAT_ORDER.get(value, 99),
            )
            fmt_item = QTableWidgetItem(' / '.join(value.upper() for value in formats))
            fmt_item.setForeground(muted_brush)
            self.table.setItem(index, 1, fmt_item)
            total_size = sum(int(row['size'] or 0) for row in group)
            size_item = QTableWidgetItem(format_size(total_size))
            size_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            size_item.setForeground(muted_brush)
            self.table.setItem(index, 2, size_item)
            if any(str(row['optimized_path'] or '') for row in group):
                status = '已优化'
            elif len(formats) > 1:
                status = '多格式'
            elif len(group) > 1:
                status = '重复'
            elif any(int(row['record_id'] or 0) for row in group):
                status = '已关联'
            elif all(not int(row['managed'] or 0) for row in group):
                status = '外部'
            else:
                status = ''
            status_item = QTableWidgetItem(status)
            status_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            if status:
                status_item.setForeground(QBrush(_status_color(status)))
            self.table.setItem(index, 3, status_item)
            if self._group_key(group) == previous_key:
                selected_row = index
        self.table.blockSignals(False)
        self.table.horizontalHeader().viewport().update()
        self.table.viewport().update()
        if self.groups:
            if selected_row < 0:
                selected_row = 0
            if not self._select_mode:
                self.table.selectRow(selected_row)
            group = self.groups[selected_row]
            self.selected_group = selected_row
            formats = {str(row['format'] or '').lower() for row in group}
            if self.selected_format not in formats:
                self.selected_format = str(self._primary_row(group)['format'] or '')
            self._show_group(group)
        else:
            self.selected_id = 0
            self.selected_group = -1
            self.selected_format = ''
            self._show_empty_detail()
        self._update_selection_actions()

    def _on_selection_changed(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self.groups):
            group = self.groups[row]
            self.selected_group = row
            formats = {str(item['format'] or '').lower() for item in group}
            if self.selected_format not in formats:
                self.selected_format = str(self._primary_row(group)['format'] or '')
            self._show_group(group)
        self._update_selection_actions()

    def _on_format_changed(self) -> None:
        group = self._current_group()
        if group is None:
            return
        value = str(self.format_combo.currentData() or '')
        if value:
            self.selected_format = value
            self._show_group(group)

    def _current_book(self):
        group = self._current_group()
        if group is not None:
            return self._row_for_format(group, self.selected_format)
        if self.selected_id:
            for book in self.books:
                if int(book['id']) == self.selected_id:
                    return book
        return None

    def _book_optimizable(self, book) -> bool:
        return str(book['format'] or '').lower() in CONVERTIBLE_FORMATS

    def _show_group(self, group) -> None:
        self.detail_stack.setCurrentIndex(1)
        active = self._row_for_format(group, self.selected_format)
        self.selected_format = str(active['format'] or '').lower()
        self.selected_id = int(active['id'])
        title = str(active['title'] or '未命名')
        authors = str(active['authors'] or '未知作者')
        self.detail_title.setText(title)
        self.detail_author.setText(authors)

        formats: list[str] = []
        for row in group:
            value = str(row['format'] or '').lower()
            if value and value not in formats:
                formats.append(value)
        formats.sort(key=lambda value: FORMAT_ORDER.get(value, 99))
        self.format_combo.blockSignals(True)
        self.format_combo.clear()
        for value in formats:
            self.format_combo.addItem(value.upper(), userData=value)
        index = self.format_combo.findData(str(active['format'] or '').lower())
        if index >= 0:
            self.format_combo.setCurrentIndex(index)
        self.format_combo.setEnabled(not self._busy and len(formats) > 1)
        self.format_row_widget.setVisible(len(formats) > 1)
        self.format_combo.blockSignals(False)

        # 语义标签徽章
        fmt_upper = str(active['format'] or '').upper() or '未知'
        self.badge_format.set_badge(fmt_upper, 'info')
        self.badge_size.set_badge(format_size(active['size'] or 0), 'neutral')
        self.badge_source.set_badge(
            '书库' if int(active['managed'] or 0) else '外部文件', 'neutral',
        )
        record_linked = any(int(row['record_id'] or 0) for row in group)
        self.badge_linked.setVisible(record_linked)

        # 扩展元数据（仅排布非空字段：1 项或第 3 项通栏，2/4 项双列对齐，彻底消除空洞）
        while self.meta_grid.count():
            self.meta_grid.takeAt(0)
        visible_meta: list[tuple[CaptionLabel, ElidedTextLabel, str]] = []
        for field_key in ('series', 'publisher', 'language', 'tags'):
            k_lbl, v_lbl = self._meta_fields[field_key]
            val = str(active[field_key] or '').strip()
            if val:
                visible_meta.append((k_lbl, v_lbl, val))
            else:
                k_lbl.setVisible(False)
                v_lbl.setVisible(False)
        total_meta = len(visible_meta)
        for idx, (k_lbl, v_lbl, val) in enumerate(visible_meta):
            v_lbl.setText(val)
            k_lbl.setVisible(True)
            v_lbl.setVisible(True)
            row_idx, col_idx = divmod(idx, 2)
            # 只有 1 项，或奇数项的最后一项，横向通栏排布，不留右侧空白
            is_last_orphan = (total_meta % 2 == 1) and (idx == total_meta - 1)
            if is_last_orphan:
                self.meta_grid.addWidget(k_lbl, row_idx, 0, Qt.AlignVCenter | Qt.AlignLeft)
                self.meta_grid.addWidget(v_lbl, row_idx, 1, 1, 3, Qt.AlignVCenter)
            else:
                self.meta_grid.addWidget(k_lbl, row_idx, col_idx * 2, Qt.AlignVCenter | Qt.AlignLeft)
                self.meta_grid.addWidget(v_lbl, row_idx, col_idx * 2 + 1, Qt.AlignVCenter)
        self.meta_grid_widget.setVisible(bool(visible_meta))

        description = str(active['description'] or '').strip()
        if description:
            shown_desc = description[:96] + '…' if len(description) > 96 else description
            self.detail_desc.setText(shown_desc)
            self.detail_desc.setVisible(True)
        else:
            self.detail_desc.setVisible(False)
        self.meta_container.setVisible(bool(visible_meta or description))

        note_count = count_book_notes(self.db, int(active['id']), title)
        self.notes_button.setText(f'笔记 ({note_count})' if note_count else '笔记')

        cover_path = ''
        for row in [active] + [item for item in group if item is not active]:
            value = str(row['cover_path'] or '')
            if value and Path(value).exists():
                cover_path = value
                break
        pixmap = _rounded_cover(cover_path, COVER_WIDTH, COVER_HEIGHT, radius=7) if cover_path else QPixmap()
        if pixmap.isNull():
            self.cover_label.setPixmap(QPixmap())
            self.cover_label.setText('无封面')
            self.cover_label.setStyleSheet(cover_placeholder_style())
        else:
            self.cover_label.setText('')
            self.cover_label.setStyleSheet('background:transparent; border:none;')
            self.cover_label.setPixmap(pixmap)

        preset = str(active['optimized_preset'] or '')
        if not preset:
            preset = self.db.get_setting('kindle_preset', default_preset())
        index = self.preset_combo.findData(preset)
        if index < 0:
            index = self.preset_combo.findData(default_preset())
        if index >= 0:
            self.preset_combo.setCurrentIndex(index)

        optimized = str(active['optimized_path'] or '')
        if optimized and Path(optimized).exists():
            self._detail_status_ready = True
            self.detail_status.setText(f'已优化：{Path(optimized).name}')
        elif any(str(row['optimized_path'] or '') for row in group):
            self._detail_status_ready = False
            self.detail_status.setText('当前格式尚未优化，其他格式已有 Kindle 版本')
        else:
            self._detail_status_ready = False
            self.detail_status.setText(
                '尚未生成 Kindle 优化版本' if self._book_optimizable(active) else '固定版式，将直接发送原文件'
            )
        self._apply_detail_status_color()
        self._update_busy_state()

    def _show_empty_detail(self) -> None:
        self.detail_stack.setCurrentIndex(0)
        self.detail_title.setText('选择一本书')
        self.detail_author.setText('')
        self.cover_label.setPixmap(QPixmap())
        self.cover_label.setText('无封面')
        self.cover_label.setStyleSheet(cover_placeholder_style())
        self.detail_status.setText('')
        self.format_combo.blockSignals(True)
        self.format_combo.clear()
        self.format_combo.blockSignals(False)
        self._update_busy_state()

    def _update_busy_state(self) -> None:
        book = self._current_book()
        has_book = book is not None
        optimizable = has_book and self._book_optimizable(book)
        self.import_button.setEnabled(not self._busy)
        self.import_folder_button.setEnabled(not self._busy)
        self.more_import_button.setEnabled(not self._busy)
        self.scan_action.setEnabled(not self._busy)
        self.calibre_action.setEnabled(not self._busy)
        self.apple_notes_action.setEnabled(not self._busy)
        self.all_notes_action.setEnabled(not self._busy)
        self.open_library_action.setEnabled(not self._busy)
        self.refresh_books_button.setEnabled(not self._busy)
        self.select_mode_button.setEnabled(not self._busy)
        self.group_combo.setEnabled(not self._busy)
        self.group_menu_button.setEnabled(not self._busy)
        self.lib_more_button.setEnabled(not self._busy)
        self.new_group_action.setEnabled(not self._busy)
        is_custom_group = self._active_group_id is not None and self._active_group_id > 0
        group_idx = next(
            (i for i, g in enumerate(self.book_groups) if int(g['id']) == self._active_group_id),
            -1,
        )
        self.rename_group_action.setEnabled(not self._busy and is_custom_group)
        self.delete_group_action.setEnabled(not self._busy and is_custom_group)
        self.group_up_action.setEnabled(not self._busy and is_custom_group and group_idx > 0)
        self.group_down_action.setEnabled(
            not self._busy and is_custom_group and 0 <= group_idx < len(self.book_groups) - 1
        )
        self.select_all_button.setEnabled(not self._busy and bool(self.groups))
        self.select_none_button.setEnabled(not self._busy and bool(self.groups))
        self.bar_done_button.setEnabled(not self._busy)
        self.optimize_button.setEnabled(not self._busy and optimizable)
        self.optimize_button.setToolTip(
            '' if optimizable else 'PDF 等固定版式格式请直接发送原文件。'
        )
        self.preview_button.setEnabled(not self._busy and has_book)
        self.edit_button.setEnabled(not self._busy and has_book)
        self.notes_button.setEnabled(not self._busy and has_book)
        self.preset_combo.setEnabled(not self._busy and optimizable)
        self.format_combo.setEnabled(not self._busy and self.format_combo.count() > 1)
        self.send_button.setEnabled(not self._busy and has_book and self.device is not None)
        self.open_button.setEnabled(has_book)
        self.delete_button.setEnabled(not self._busy and has_book)
        self.email_button.setEnabled(not self._busy and has_book)
        self.smtp_settings_button.setEnabled(not self._busy)
        self.manual_button.setEnabled(not self._busy)
        self.open_device_button.setEnabled(not self._busy and self.device is not None)
        self.device_books_button.setEnabled(not self._busy and self.device is not None)
        self.clippings_button.setEnabled(not self._busy and self.device is not None)
        self.history_button.setEnabled(not self._busy)
        self.rules_button.setEnabled(not self._busy)
        self.eject_button.setEnabled(not self._busy and self.device is not None)
        self._update_selection_actions()

    def _start_worker(self, worker: QThread) -> None:
        self._busy = True
        self._workers.append(worker)
        worker.finished.connect(lambda current=worker: self._finish_worker(current))
        self.progress_container.setVisible(True)
        self.progress.setVisible(True)
        self.progress.setRange(0, 0)
        self.progress_label.setText('准备中…')
        self._update_busy_state()
        worker.start()

    def _finish_worker(self, worker: QThread) -> None:
        try:
            self._workers.remove(worker)
        except ValueError:
            pass
        self._busy = False
        self.progress.setVisible(False)
        if not self.progress_label.text().strip():
            self.progress_container.setVisible(False)
        if self._dirty:
            self._dirty = False
            self._refresh_books()
        if self._pending_auto_optimize_ids and not self._busy:
            ids = self._pending_auto_optimize_ids
            self._pending_auto_optimize_ids = []
            QTimer.singleShot(0, lambda current=ids: self._start_auto_optimize(current))
        self._update_busy_state()
        if self._pending_send:
            self._pending_send = False
            book_id = self._pending_send_book_id
            self._pending_send_book_id = 0
            book = next((item for item in self.books if int(item['id']) == book_id), None)
            if book is None:
                book = self.db.get_local_book(book_id)
            if book is not None:
                QTimer.singleShot(0, lambda target=book: self._send_book(target))

    def _on_worker_failed(self, message: str) -> None:
        self._pending_send = False
        self._pending_send_book_id = 0
        self.progress_label.setText(message)
        InfoBar.error(
            '操作失败', message, parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=6000,
        )

    def _on_import_progress(self, message: str, done: int, total: int) -> None:
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(done)
        else:
            self.progress.setRange(0, 0)
        self.progress_label.setText(message)

    def _on_import_done(self, summary: dict) -> None:
        gid = int(summary.get('group_id') or 0)
        if gid > 0:
            self._active_group_id = gid
        self._refresh_books()
        if self.db.get_setting('kindle_auto_optimize_import', '0') == '1' and summary.get('ids'):
            self._pending_auto_optimize_ids.extend(int(value) for value in summary['ids'])
        if not summary.get('found'):
            self.progress_label.setText('没有找到可导入的电子书')
            InfoBar.warning(
                '没有找到电子书', '所选文件夹或文件中没有支持的电子书格式。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return
        parts = [f'导入 {summary.get("imported", 0)} 本']
        if summary.get('skipped'):
            parts.append(f'跳过 {summary["skipped"]} 本')
        if summary.get('failed'):
            parts.append(f'失败 {summary["failed"]} 本')
        text = '，'.join(parts)
        self.progress_label.setText(text)
        if summary.get('errors'):
            InfoBar.warning(
                '部分书籍未导入',
                '；'.join(summary['errors'][:3]),
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=8000,
            )
        else:
            InfoBar.success(
                '导入完成', text, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )

    def _on_scan_done(self, summary: dict) -> None:
        gid = int(summary.get('group_id') or 0)
        if gid > 0:
            self._active_group_id = gid
        self._refresh_books()
        if self.db.get_setting('kindle_auto_optimize_import', '0') == '1' and summary.get('ids'):
            self._pending_auto_optimize_ids.extend(int(value) for value in summary['ids'])
        text = f'扫描到 {summary.get("found", 0)} 个文件，新增 {summary.get("imported", 0)} 本'
        self.progress_label.setText(text)
        if summary.get('errors'):
            InfoBar.warning(
                '部分书籍未导入',
                '；'.join(summary['errors'][:3]),
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=8000,
            )
        else:
            InfoBar.success(
                '扫描完成', text, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )

    def _last_import_dir(self) -> str:
        """返回上次导入/扫描电子书的目录；若目录已不存在则逐级回退到最近存在的父目录。"""
        for key in ('kindle_last_import_dir', 'book_library_dir'):
            raw = (self.db.get_setting(key, '') or '').strip()
            if not raw:
                continue
            candidate = Path(raw).expanduser()
            while True:
                if candidate.is_dir():
                    return str(candidate)
                parent = candidate.parent
                if parent == candidate:
                    break
                candidate = parent
        return str(Path.home())

    def _remember_import_dir(self, path: str | Path, *, use_parent: bool = False) -> None:
        target = Path(path).expanduser()
        if use_parent or target.is_file():
            parent = target.parent
            target = parent if parent != target else target
        if target.is_dir():
            self.db.set_setting('kindle_last_import_dir', str(target))

    def _import_books(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, '导入电子书', self._last_import_dir(), FILE_FILTER,
        )
        if not paths:
            return
        self._remember_import_dir(paths[0], use_parent=True)
        worker = ImportWorker(self.library, paths, self)
        worker.progress.connect(self._on_import_progress)
        worker.finished_ok.connect(self._on_import_done)
        worker.failed.connect(self._on_worker_failed)
        self._start_worker(worker)

    def _import_folder(self) -> None:
        root = QFileDialog.getExistingDirectory(
            self, '选择要导入的电子书文件夹', self._last_import_dir(),
        )
        if not root:
            return
        # 记住其父目录，连续按文件夹导入多个同级分组时一步直达
        self._remember_import_dir(root, use_parent=True)
        worker = ImportWorker(self.library, [root], self)
        worker.progress.connect(self._on_import_progress)
        worker.finished_ok.connect(self._on_import_done)
        worker.failed.connect(self._on_worker_failed)
        self._start_worker(worker)

    def _scan_directory(self) -> None:
        root = QFileDialog.getExistingDirectory(
            self, '选择电子书目录', self._last_import_dir(),
        )
        if not root:
            return
        self._remember_import_dir(root)
        worker = ScanWorker(self.library, root, self)
        worker.progress.connect(self._on_import_progress)
        worker.finished_ok.connect(self._on_scan_done)
        worker.failed.connect(self._on_worker_failed)
        self._start_worker(worker)

    def _open_all_book_notes(self) -> None:
        dialog = AllBookNotesDialog(self.db, self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
        group = self._current_group()
        if group:
            # 全部笔记里可能编辑/删除/绑定过本书笔记，回来刷新计数。
            self._show_group(group)

    def _import_apple_notes(self) -> None:
        annotation, library = default_database_paths()
        if not annotation or not library:
            dialog = AppleBooksImportDialog(
                self.db, self.window(), permission_hint=(sys.platform == 'darwin'),
            )
            try:
                if not dialog.exec():
                    return
                annotation, library = dialog.annotation_path, dialog.library_path
            finally:
                dialog.deleteLater()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            result = import_annotations(self.db, annotation, library)
        except Exception as exc:
            InfoBar.error(
                '图书笔记导入失败', str(exc), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=7000,
            )
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._refresh_books()
        window = self.window()
        if hasattr(window, 'mark_pages_dirty'):
            window.mark_pages_dirty('book_page')
        if hasattr(window, 'refresh_conflict_state'):
            window.refresh_conflict_state()
        text = (
            f'共 {result.get("total", 0)} 条，绑定 {result.get("matched", 0)} 条，'
            f'新增 {result.get("added", 0)} 条'
        )
        if result.get('updated'):
            text += f'，更新 {result["updated"]} 条'
        if result.get('skipped'):
            text += f'，保留本机 {result["skipped"]} 条（未覆盖/已删除）'
        unbound = len(self.db.list_annotation_assets(only_unbound=True))
        if unbound:
            text += f'；还有 {unbound} 本未绑定'
        if result.get('matched'):
            InfoBar.success(
                '图书笔记已导入', text, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
        else:
            InfoBar.warning(
                '笔记已读取，但没有匹配到读书记录',
                text + '。请确认读书记录书名与 Apple Books 一致。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=7000,
            )
        if self.db.count_book_annotation_conflicts():
            QTimer.singleShot(
                0,
                lambda: show_annotation_conflicts(self.db, self.window()),
            )

    def _import_calibre_metadata(self) -> None:
        dialog = CalibreImportDialog(self.window())
        try:
            if not dialog.exec():
                return
            library_root = dialog.library_root
            overwrite = dialog.overwrite
        finally:
            dialog.deleteLater()
        worker = CalibreMetadataWorker(
            self.db, self.library, library_root, overwrite, self,
        )
        worker.progress.connect(self._on_import_progress)
        worker.finished_ok.connect(self._on_calibre_done)
        worker.failed.connect(self._on_worker_failed)
        self._start_worker(worker)

    def _on_calibre_done(self, summary: dict) -> None:
        self._refresh_books()
        text = (
            f'匹配 {summary.get("matched", 0)} 本，更新 {summary.get("updated", 0)} 本，'
            f'封面 {summary.get("covers", 0)} 张'
        )
        if summary.get('skipped'):
            text += f'，未匹配 {summary["skipped"]} 本'
        self.progress_label.setText(text)
        if summary.get('failed') or summary.get('errors'):
            InfoBar.warning(
                'Calibre 元数据部分失败',
                '；'.join((summary.get('errors') or [])[:3]),
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=8000,
            )
        elif not summary.get('updated') and not summary.get('covers'):
            InfoBar.info(
                '没有可补全的内容', text, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
        else:
            InfoBar.success(
                'Calibre 元数据已补全', text, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )

    def _open_preview(self) -> None:
        book = self._current_book()
        if book is None or self._busy:
            return
        worker = PreviewWorker(
            str(book['path'] or ''), str(book['title'] or ''),
            str(book['authors'] or ''), self,
        )
        worker.finished_ok.connect(self._show_preview_dialog)
        self._start_worker(worker)
        self.progress_label.setText('正在提取预览内容…')

    def _show_preview_dialog(self, body: str, title: str) -> None:
        self.progress_label.setText('')
        self.progress_container.setVisible(False)
        preset = str(self.preset_combo.currentData() or default_preset())
        dialog = PreviewDialog(body, preset, title, self)
        try:
            if dialog.exec():
                selected = dialog.selected_preset
                index = self.preset_combo.findData(selected)
                if index >= 0:
                    self.preset_combo.setCurrentIndex(index)
                self.db.set_setting('kindle_preset', selected)
                name = dict(preset_items()).get(selected, selected)
                self.detail_status.setText(f'当前预览预设：{name}')
        finally:
            dialog.deleteLater()

    def _optimize_current(self) -> bool:
        book = self._current_book()
        if book is None:
            return False
        return self._optimize_book(book)

    def _optimize_book(self, book) -> bool:
        fmt = str(book['format'] or '').lower()
        if fmt == 'pdf':
            InfoBar.warning(
                'PDF 不支持重排', 'PDF 是固定版式，请直接发送原文件。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return False
        if fmt not in CONVERTIBLE_FORMATS:
            InfoBar.warning(
                '暂不支持该格式', f'{fmt.upper() or "未知格式"} 暂不支持转换。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return False
        if not find_calibre():
            InfoBar.error(
                '未检测到 Calibre', '请先在「应用设置」中安装 Calibre，再转换排版。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=6000,
            )
            return False
        source = Path(str(book['path'] or ''))
        if not source.exists():
            InfoBar.error(
                '源文件不存在', str(source), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return False
        preset = str(self.preset_combo.currentData() or default_preset())
        self.db.set_setting('kindle_preset', preset)
        output = self.library.optimized_dir / f'{int(book["id"])}_{preset}.azw3'
        worker = OptimizeWorker(self.db, int(book['id']), str(source), str(output), preset, self)
        worker.progress.connect(self._on_optimize_progress)
        worker.finished_ok.connect(self._on_optimize_done)
        worker.failed.connect(self._on_worker_failed)
        self._start_worker(worker)
        return True

    def _on_optimize_progress(self, percent: int, message: str) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(max(0, min(100, percent)))
        self.progress_label.setText(message)

    def _on_optimize_done(self, path: str) -> None:
        current = Path(path)
        prefix = current.stem.split('_', 1)[0]
        for old in self.library.optimized_dir.glob(f'{prefix}_*.azw3'):
            if old != current:
                try:
                    old.unlink()
                except OSError:
                    pass
        self.progress_label.setText(f'已生成：{current.name}')
        self._refresh_books()
        InfoBar.success(
            '转换完成', f'已生成 Kindle 版本：{Path(path).name}',
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
        )

    def _send_source(self, book) -> Path:
        optimized = str(book['optimized_path'] or '')
        if optimized and Path(optimized).exists():
            return Path(optimized)
        return Path(str(book['path'] or ''))

    def _send_row_for_group(self, group):
        for row in group:
            value = str(row['optimized_path'] or '')
            if value and Path(value).exists():
                return row
        for book_format in ('azw3', 'mobi', 'epub', 'pdf', 'txt'):
            for row in group:
                if str(row['format'] or '').lower() == book_format:
                    return row
        return self._primary_row(group)

    def _send_current(self) -> None:
        book = self._current_book()
        if book is not None:
            self._send_book(book)

    def _send_book(self, book) -> None:
        if self.device is None:
            InfoBar.warning(
                '未连接 Kindle', '请插入 Kindle，或手动选择 Kindle 磁盘目录。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return
        source = self._send_source(book)
        if not source.exists():
            InfoBar.error(
                '文件不存在', str(source), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return
        if source.suffix.lower() not in KINDLE_NATIVE_FORMATS:
            self._pending_send = True
            self._pending_send_book_id = int(book['id'])
            if not self._optimize_book(book):
                self._pending_send = False
                self._pending_send_book_id = 0
            return
        target_name = transfer_target_name(str(book['title'] or source.stem), source.suffix, int(book['id']))
        target = Path(self.device.root) / 'documents' / target_name
        if target.exists():
            box = MessageBox(
                '覆盖确认',
                f'Kindle 上已存在同名文件：\n{target_name}\n\n是否覆盖？',
                self.window(),
            )
            box.yesButton.setText('覆盖')
            box.cancelButton.setText('取消')
            if not box.exec():
                return
        page_count = self.db.get_book_pages_for_record(int(book['record_id'] or 0))
        worker = TransferWorker(
            self.device, str(source), target_name, self,
            cover_path=str(book['cover_path'] or ''),
            page_count=page_count,
        )
        worker.progress.connect(self._on_transfer_progress)
        worker.finished_ok.connect(lambda path: self._on_transfer_done(book, path))
        worker.failed.connect(lambda message: self._on_transfer_failed(book, message))
        self._start_worker(worker)

    def _on_transfer_progress(self, done: int, total: int) -> None:
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(done)
            self.progress_label.setText(f'正在发送：{format_size(done)} / {format_size(total)}')
        else:
            self.progress.setRange(0, 0)

    def _on_transfer_done(self, book, path: str) -> None:
        self.db.record_transfer(
            int(book['id']), self.device.name if self.device else '',
            self.device.root if self.device else '', path, 'success',
        )
        self.progress_label.setText(f'已发送：{Path(path).name}')
        InfoBar.success(
            '发送完成', f'{Path(path).name}\n可以直接在 Kindle 中打开。',
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=5000,
        )

    def _on_transfer_failed(self, book, message: str) -> None:
        self.db.record_transfer(
            int(book['id']), self.device.name if self.device else '',
            self.device.root if self.device else '', '', 'failed', message,
        )
        self.progress_label.setText(message)
        InfoBar.error(
            '发送失败', message, parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=7000,
        )

    def _on_device_changed(self, device) -> None:
        self.device = device
        if device is None:
            self.device_dot.set_connected(False)
            self.device_label.setText('未连接 Kindle')
            self.device_hint.setText(
                'Windows 下插入 Kindle 后自动识别（大容量存储模式）；MTP 模式暂不支持。'
                if auto_detection_supported()
                else '当前仅 Windows 自动检测；可手动选择 Kindle 磁盘目录。'
            )
        else:
            self.device_dot.set_connected(True)
            self.device_label.setText(f'已连接：{device.name}')
            self.device_hint.setText(device.root)
        self._update_busy_state()
        if device is None:
            self._auto_send_root = ''
        elif (
            self.db.get_setting('kindle_auto_send_missing', '0') == '1'
            and self._auto_send_root != device.root
            and not self._busy
            and self.groups
        ):
            self._auto_send_root = device.root
            QTimer.singleShot(1000, self._auto_send_missing)

    def _auto_send_missing(self) -> None:
        if self.device is None or self._busy:
            return
        if self.db.get_setting('kindle_auto_send_missing', '0') != '1':
            return
        try:
            books = scan_device_books(self.device)
            grouped: dict[tuple[str, str], list] = {}
            for row in self.db.list_local_books(limit=10000):
                key = book_group_key(row['title'] or '', row['authors'] or '')
                grouped.setdefault(key, []).append(row)
            missing = find_missing_groups(list(grouped.values()), books)
        except Exception:
            return
        if not missing:
            return
        InfoBar.info(
            '自动发送缺失书籍', f'检测到 {len(missing)} 本缺失，开始发送。',
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
        )
        self._start_batch_send(missing)

    def _choose_device_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, '选择 Kindle 磁盘根目录', str(Path.home()))
        if not folder:
            return
        if self._watcher.set_manual_device(folder):
            InfoBar.success(
                '已选择设备', folder, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=3000,
            )
        else:
            InfoBar.error(
                '不是有效的 Kindle 目录', '请选择包含 documents 文件夹的 Kindle 磁盘根目录。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )

    def _refresh_device(self) -> None:
        self._watcher.clear_manual()
        InfoBar.info(
            '正在检测', '已重新开始检测 Kindle 设备。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=2000,
        )

    def _open_library(self) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.library.books_dir)))

    def _open_device(self) -> None:
        if self.device is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.device.root))

    def _open_device_library(self) -> None:
        if self.device is None:
            InfoBar.warning(
                '未连接 Kindle', '请插入 Kindle，或手动选择 Kindle 磁盘目录。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            books = scan_device_books(self.device)
            missing = find_missing_groups(self.groups, books)
        finally:
            QApplication.restoreOverrideCursor()
        dialog = DeviceLibraryDialog(
            self.device, books, len(self.groups), len(missing), self,
            library=self.library, groups=self.groups,
        )
        try:
            accepted = dialog.exec()
            exported = dialog.exported
            send_missing = dialog.send_missing
            latest_missing = dialog.missing_groups
        finally:
            dialog.deleteLater()
        if exported:
            self._refresh_books()
        if accepted and send_missing and latest_missing:
            self._start_batch_send(latest_missing)

    def _open_transfer_history(self) -> None:
        dialog = TransferHistoryDialog(self.db, self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _open_auto_rules(self) -> None:
        dialog = AutoRulesDialog(self.db, self.window())
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _eject_device(self) -> None:
        if self.device is None:
            return
        box = MessageBox(
            '安全弹出',
            f'确定安全弹出「{self.device.name}」吗？\n'
            '请确认没有正在传输或打开的文件，弹出后再拔下数据线。',
            self.window(),
        )
        box.yesButton.setText('安全弹出')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            eject_device(self.device.root)
        except EjectError as exc:
            QApplication.restoreOverrideCursor()
            InfoBar.error(
                '安全弹出失败', str(exc), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=7000,
            )
            return
        except Exception as exc:
            QApplication.restoreOverrideCursor()
            InfoBar.error(
                '安全弹出失败', str(exc), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=7000,
            )
            return
        QApplication.restoreOverrideCursor()
        self._watcher.clear_manual()
        self._on_device_changed(None)
        InfoBar.success(
            '可以拔下设备', 'Kindle 已安全弹出。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=5000,
        )

    def _open_clippings(self) -> None:
        if self.device is None:
            InfoBar.warning(
                '未连接 Kindle', '请插入 Kindle，或手动选择 Kindle 磁盘目录。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return
        path = Path(self.device.root) / 'documents' / 'My Clippings.txt'
        if not path.is_file():
            InfoBar.warning(
                '没有找到 My Clippings.txt',
                '请先在 Kindle 上打开并退出几本书，或确认设备已正确连接。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return
        entries = parse_clippings(path)
        result = self.db.import_kindle_clippings(entries) if entries else {'added': 0, 'skipped': 0}
        if entries:
            InfoBar.success(
                'Kindle 笔记已导入',
                f'新增 {result["added"]} 条，已存在 {result["skipped"]} 条。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
        else:
            InfoBar.info(
                '没有可导入的笔记', 'My Clippings.txt 中没有识别到划线、笔记或书签。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
        dialog = KindleClippingsDialog(self.db, self)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _open_smtp_settings(self) -> bool:
        dialog = SmtpSettingsDialog(self.db, self.window())
        try:
            accepted = bool(dialog.exec())
        finally:
            dialog.deleteLater()
        if accepted:
            InfoBar.success(
                '已保存', 'SMTP 设置已保存。', parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=3000,
            )
            return True
        return False

    def _email_source_for_group(self, group, book) -> str:
        path = str(book['path'] or '')
        if Path(path).suffix.lower() in EMAIL_NATIVE_FORMATS:
            return path
        for row in group:
            candidate = str(row['path'] or '')
            if Path(candidate).suffix.lower() in EMAIL_NATIVE_FORMATS:
                return candidate
        return path

    def _email_current(self) -> None:
        book = self._current_book()
        if book is None:
            return
        group = self._current_group() or [book]
        settings = load_smtp_settings(self.db)
        if not settings.is_configured:
            if not self._open_smtp_settings():
                return
            settings = load_smtp_settings(self.db)
            if not settings.is_configured:
                return
        source = self._email_source_for_group(group, book)
        if not Path(source).exists():
            InfoBar.error(
                '文件不存在', source, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return
        title = str(book['title'] or Path(source).stem)
        worker = EmailWorker(settings, source, title, self)
        worker.progress.connect(self._on_email_progress)
        worker.finished_ok.connect(lambda name, current=settings: self._on_email_done(book, current, name))
        worker.failed.connect(lambda message: self._on_email_failed(book, message))
        self._start_worker(worker)

    def _on_email_progress(self, message: str) -> None:
        self.progress.setRange(0, 0)
        self.progress_label.setText(message)

    def _on_email_done(self, book, settings, name: str) -> None:
        self.db.record_transfer(
            int(book['id']), '邮件', settings.receiver, name, 'success',
        )
        self.progress_label.setText(f'已发送邮件：{name}')
        InfoBar.success(
            '邮件已发送', f'已发送到 {settings.receiver}。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=5000,
        )

    def _on_email_failed(self, book, message: str) -> None:
        self.db.record_transfer(
            int(book['id']), '邮件', '', '', 'failed', message,
        )
        self.progress_label.setText(message)
        InfoBar.error(
            '邮件发送失败', message, parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=7000,
        )

    def _edit_current(self) -> None:
        book = self._current_book()
        if book is None:
            return
        group = self._current_group() or [book]
        dialog = EditLocalBookDialog(self.library, book, group, self.window())
        try:
            if not dialog.exec():
                return
            saved_count = dialog.saved_count
            result_key = dialog.result_key
        finally:
            dialog.deleteLater()
        InfoBar.success(
            '书籍信息已更新',
            f'已更新 {saved_count} 个格式。',
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
        )
        self._refresh_books(select_key=result_key)

    def _open_book_clippings(self) -> None:
        book = self._current_book()
        if book is None:
            return
        dialog = BookNotesDialog(
            self.db, local_book_id=int(book['id']),
            title=str(book['title'] or ''), parent=self,
            record_id=int(book['record_id'] or 0) if 'record_id' in book.keys() else 0,
        )
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
        group = self._current_group()
        if group:
            # 弹窗里可能编辑/删除了笔记，回到详情时刷新计数。
            self._show_group(group)

    def _open_book(self) -> None:
        book = self._current_book()
        if book is None:
            return
        path = Path(str(book['path'] or ''))
        if path.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        else:
            InfoBar.warning(
                '文件不存在', str(path), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )

    def _delete_current(self) -> None:
        book = self._current_book()
        if book is None:
            return
        box = MessageBox(
            '移除书籍',
            '确定从书库移除这本书吗？\n会移到本地书库回收站，可恢复或彻底删除；外部文件不会被删除。',
            self.window(),
        )
        box.yesButton.setText('移除')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        title = str(book['title'] or '未命名')
        book_format = str(book['format'] or '').upper()
        group = self._current_group()
        remaining = max(0, len(group) - 1) if group else 0
        self.library.delete_book(int(book['id']))
        self._refresh_books()
        detail = '可在回收站恢复。'
        if remaining:
            detail += f'其余 {remaining} 个格式保留。'
        InfoBar.success(
            '已移到回收站', f'「{title}」的 {book_format} 已移除，{detail}',
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
        )

    def _batch_delete(self) -> None:
        groups = self._selected_groups()
        if not groups:
            return
        formats = sum(len(group) for group in groups)
        box = MessageBox(
            '批量移除',
            f'将移除 {len(groups)} 本书（共 {formats} 个格式）。\n'
            '会移到本地书库回收站，可恢复或彻底删除；外部文件不会被删除。确定继续吗？',
            self.window(),
        )
        box.yesButton.setText('批量移除')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        for group in groups:
            for row in group:
                self.library.delete_book(int(row['id']))
        self._refresh_books()
        InfoBar.success(
            '已移到回收站', f'已移除 {len(groups)} 本书。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=4000,
        )

    def _batch_send(self) -> None:
        self._start_batch_send(self._selected_groups())

    def _cleanup_duplicates(self) -> None:
        removals = []
        for group in self.groups:
            by_format: dict[str, list] = {}
            for row in group:
                key = str(row['format'] or '').lower()
                by_format.setdefault(key, []).append(row)
            for rows in by_format.values():
                if len(rows) < 2:
                    continue
                keeper = max(rows, key=self._duplicate_score)
                removals.extend(row for row in rows if int(row['id']) != int(keeper['id']))
        if not removals:
            InfoBar.info(
                '没有重复书籍', '当前书库没有同格式的重复记录。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return
        box = MessageBox(
            '清理重复书籍',
            f'发现 {len(removals)} 条同格式重复记录。\n'
            '将保留信息最完整的一份，其余移到回收站（文件不会立即删除）。确定继续吗？',
            self.window(),
        )
        box.yesButton.setText('清理重复')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        for row in removals:
            self.library.delete_book(int(row['id']))
        self._refresh_books()
        InfoBar.success(
            '已清理重复', f'已移除 {len(removals)} 条重复记录，可在回收站恢复。',
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=5000,
        )

    def _start_auto_optimize(self, ids: list[int]) -> None:
        if self._busy:
            self._pending_auto_optimize_ids.extend(ids)
            return
        if not find_calibre():
            InfoBar.warning(
                '已跳过自动优化', '未检测到 Calibre。', parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return
        books = []
        for book_id in ids:
            row = self.db.get_local_book(int(book_id))
            if row is None:
                continue
            if str(row['format'] or '').lower() in CONVERTIBLE_FORMATS:
                books.append(row)
        if not books:
            return
        preset = str(self.preset_combo.currentData() or default_preset())
        worker = BatchOptimizeWorker(self.db, self.library, books, preset, self)
        worker.progress.connect(self._on_batch_progress)
        worker.finished_ok.connect(self._on_batch_optimize_done)
        worker.failed.connect(self._on_worker_failed)
        self._start_worker(worker)

    def _batch_edit_metadata(self) -> None:
        groups = self._selected_groups()
        if not groups:
            return
        dialog = BatchEditBooksDialog(len(groups), self.window())
        try:
            if not dialog.exec():
                return
            edit_fields = dict(dialog.fields)
            overwrite = dialog.overwrite
        finally:
            dialog.deleteLater()
        changed = set()
        for group in groups:
            for book in group:
                fields = {}
                for key, value in edit_fields.items():
                    if overwrite or not str(book[key] or '').strip():
                        fields[key] = value
                if not fields:
                    continue
                try:
                    self.db.update_local_book(int(book['id']), **fields)
                    changed.add(int(book['id']))
                except Exception:
                    continue
        self._refresh_books()
        InfoBar.success(
            '批量编辑完成', f'已更新 {len(changed)} 个格式。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=4000,
        )

    def _batch_link_records(self) -> None:
        groups = self._selected_groups()
        if not groups:
            return
        record_index = self.db.build_book_record_index()
        linked = 0
        for group in groups:
            for book in group:
                if int(book['record_id'] or 0):
                    continue
                record_id = self.db.find_book_record_id(str(book['title'] or ''), record_index)
                if record_id:
                    self.db.update_local_book(int(book['id']), record_id=record_id)
                    linked += 1
        self._refresh_books()
        InfoBar.success(
            '批量关联完成', f'新增关联 {linked} 个格式。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=4000,
        )

    @staticmethod
    def _duplicate_score(book) -> tuple:
        optimized = bool(str(book['optimized_path'] or '')) and Path(str(book['optimized_path'])).exists()
        cover = bool(str(book['cover_path'] or '')) and Path(str(book['cover_path'])).exists()
        return (
            int(book['managed'] or 0),
            1 if optimized else 0,
            1 if cover else 0,
            int(book['size'] or 0),
            -int(book['id']),
        )

    def _batch_optimize(self) -> None:
        groups = self._selected_groups()
        if not groups:
            return
        books = []
        for group in groups:
            for book_format in ('epub', 'azw3', 'mobi', 'txt', 'azw', 'prc', 'fb2', 'docx', 'rtf', 'html', 'htm'):
                match = next(
                    (row for row in group if str(row['format'] or '').lower() == book_format),
                    None,
                )
                if match is not None:
                    books.append(match)
                    break
        if not books:
            InfoBar.warning(
                '没有可优化的书', '所选书籍只有 PDF 等固定版式格式，请直接发送原文件。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return
        if not find_calibre():
            InfoBar.error(
                '未检测到 Calibre', '请先在「应用设置」中安装 Calibre，再批量转换排版。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=6000,
            )
            return
        preset = str(self.preset_combo.currentData() or default_preset())
        box = MessageBox(
            '批量优化',
            f'将用「{self.preset_combo.currentText()}」转换 {len(books)} 本书。\n'
            '只更新 Kindle 缓存，不改原文件；已有同名缓存会被覆盖。确定继续吗？',
            self.window(),
        )
        box.yesButton.setText('开始转换')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        self.db.set_setting('kindle_preset', preset)
        worker = BatchOptimizeWorker(self.db, self.library, books, preset, self)
        worker.progress.connect(self._on_batch_progress)
        worker.finished_ok.connect(self._on_batch_optimize_done)
        worker.failed.connect(self._on_worker_failed)
        self._start_worker(worker)

    def _batch_email(self) -> None:
        groups = self._selected_groups()
        if not groups:
            return
        settings = load_smtp_settings(self.db)
        if not settings.is_configured:
            if not self._open_smtp_settings():
                return
            settings = load_smtp_settings(self.db)
            if not settings.is_configured:
                return
        items = []
        for group in groups:
            book = self._primary_row(group)
            source = self._email_source_for_group(group, book)
            items.append({
                'book_id': int(book['id']),
                'title': str(book['title'] or Path(source).stem),
                'source': source,
            })
        box = MessageBox(
            '批量发送邮件',
            f'将向 {settings.receiver} 发送 {len(items)} 本书。\n'
            '需要转换的格式会先转成 EPUB，可能需要一些时间。确定继续吗？',
            self.window(),
        )
        box.yesButton.setText('发送')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        worker = BatchEmailWorker(self.db, settings, items, self)
        worker.progress.connect(self._on_batch_progress)
        worker.finished_ok.connect(self._on_batch_email_done)
        worker.failed.connect(self._on_worker_failed)
        self._start_worker(worker)

    def _start_batch_send(self, groups) -> None:
        if not groups:
            return
        if self.device is None:
            InfoBar.warning(
                '未连接 Kindle', '请插入 Kindle，或手动选择 Kindle 磁盘目录。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return
        preset = str(self.preset_combo.currentData() or default_preset())
        self.db.set_setting('kindle_preset', preset)
        books = [self._send_row_for_group(group) for group in groups]
        worker = BatchSendWorker(self.db, self.library, self.device, books, preset, self)
        worker.progress.connect(self._on_batch_progress)
        worker.finished_ok.connect(self._on_batch_done)
        worker.failed.connect(self._on_worker_failed)
        self._start_worker(worker)

    def _on_batch_progress(self, message: str, done: int, total: int) -> None:
        if total > 0:
            self.progress.setRange(0, total)
            self.progress.setValue(done)
        else:
            self.progress.setRange(0, 0)
        self.progress_label.setText(message)

    def _on_batch_done(self, summary: dict) -> None:
        self._refresh_books()
        sent = int(summary.get('sent', 0))
        failed = int(summary.get('failed', 0))
        text = f'已发送 {sent} 本'
        if failed:
            text += f'，失败 {failed} 本'
        self.progress_label.setText(text)
        if failed:
            InfoBar.warning(
                '批量发送部分失败',
                '；'.join((summary.get('errors') or [])[:3]),
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=8000,
            )
        else:
            InfoBar.success(
                '批量发送完成', text, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )

    def _on_batch_email_done(self, summary: dict) -> None:
        sent = int(summary.get('sent', 0))
        failed = int(summary.get('failed', 0))
        text = f'已发送 {sent} 本邮件'
        if failed:
            text += f'，失败 {failed} 本'
        self.progress_label.setText(text)
        if failed:
            InfoBar.warning(
                '批量邮件部分失败',
                '；'.join((summary.get('errors') or [])[:3]),
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=8000,
            )
        else:
            InfoBar.success(
                '批量邮件完成', text, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )

    def _on_batch_optimize_done(self, summary: dict) -> None:
        self._refresh_books()
        optimized = int(summary.get('optimized', 0))
        skipped = int(summary.get('skipped', 0))
        failed = int(summary.get('failed', 0))
        text = f'已优化 {optimized} 本'
        if skipped:
            text += f'，跳过 {skipped} 本'
        if failed:
            text += f'，失败 {failed} 本'
        self.progress_label.setText(text)
        if failed:
            InfoBar.warning(
                '批量优化部分失败',
                '；'.join((summary.get('errors') or [])[:3]),
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=8000,
            )
        else:
            InfoBar.success(
                '批量优化完成', text, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )

    def _style_batch_controls(self) -> None:
        """为多选条内紧凑 28px 按钮提供 Windows 友好的内边距、字号与层次感。"""
        ghost_light = (
            'PushButton{'
            ' background-color:transparent; color:#6b4e16;'
            ' border:1px solid transparent; border-radius:6px;'
            ' padding:0 8px; font-size:12px;'
            '}'
            'PushButton:hover{'
            ' background-color:rgba(166,111,20,0.12); color:#4a340b;'
            ' border:1px solid rgba(166,111,20,0.18);'
            '}'
            'PushButton:pressed{background-color:rgba(166,111,20,0.20);}'
            'PushButton:disabled{color:rgba(107,78,22,0.40); background-color:transparent; border:1px solid transparent;}'
        )
        ghost_dark = (
            'PushButton{'
            ' background-color:transparent; color:#e6c98e;'
            ' border:1px solid transparent; border-radius:6px;'
            ' padding:0 8px; font-size:12px;'
            '}'
            'PushButton:hover{'
            ' background-color:rgba(229,180,95,0.16); color:#f8e2b2;'
            ' border:1px solid rgba(229,180,95,0.24);'
            '}'
            'PushButton:pressed{background-color:rgba(229,180,95,0.26);}'
            'PushButton:disabled{color:rgba(230,201,142,0.35); background-color:transparent; border:1px solid transparent;}'
        )
        for btn in (self.select_all_button, self.select_none_button):
            setCustomStyleSheet(btn, ghost_light, ghost_dark)

        action_light = (
            'PushButton{'
            ' background-color:rgba(255,255,255,0.82); color:#2c2722;'
            ' border:1px solid rgba(28,25,23,0.13); border-radius:6px;'
            ' padding:0 9px; font-size:12px;'
            '}'
            'PushButton:hover{'
            ' background-color:#ffffff; border:1px solid rgba(166,111,20,0.40);'
            '}'
            'PushButton:pressed{background-color:#f5ebd6;}'
            'PushButton:disabled{'
            ' background-color:rgba(255,255,255,0.42); color:#a39b90;'
            ' border:1px solid rgba(28,25,23,0.07);'
            '}'
        )
        action_dark = (
            'PushButton{'
            ' background-color:rgba(255,255,255,0.07); color:#e8eaed;'
            ' border:1px solid rgba(255,255,255,0.11); border-radius:6px;'
            ' padding:0 9px; font-size:12px;'
            '}'
            'PushButton:hover{'
            ' background-color:rgba(255,255,255,0.12); border:1px solid rgba(229,180,95,0.38);'
            '}'
            'PushButton:pressed{background-color:rgba(255,255,255,0.17);}'
            'PushButton:disabled{'
            ' background-color:rgba(255,255,255,0.03); color:rgba(232,234,237,0.35);'
            ' border:1px solid rgba(255,255,255,0.06);'
            '}'
        )
        for btn in (self.bar_move_button, self.bar_send_button, self.move_book_group_button):
            setCustomStyleSheet(btn, action_light, action_dark)

        danger_light = (
            'PushButton{'
            ' background-color:rgba(255,255,255,0.82); color:#c53030;'
            ' border:1px solid rgba(220,38,38,0.20); border-radius:6px;'
            ' padding:0 9px; font-size:12px;'
            '}'
            'PushButton:hover{'
            ' background-color:rgba(220,38,38,0.10); color:#b91c1c;'
            ' border:1px solid rgba(220,38,38,0.36);'
            '}'
            'PushButton:pressed{background-color:rgba(220,38,38,0.18);}'
            'PushButton:disabled{'
            ' background-color:rgba(255,255,255,0.42); color:#a39b90;'
            ' border:1px solid rgba(28,25,23,0.07);'
            '}'
        )
        danger_dark = (
            'PushButton{'
            ' background-color:rgba(255,255,255,0.07); color:#f87171;'
            ' border:1px solid rgba(248,113,113,0.22); border-radius:6px;'
            ' padding:0 9px; font-size:12px;'
            '}'
            'PushButton:hover{'
            ' background-color:rgba(220,38,38,0.20); color:#fca5a5;'
            ' border:1px solid rgba(248,113,113,0.42);'
            '}'
            'PushButton:pressed{background-color:rgba(220,38,38,0.30);}'
            'PushButton:disabled{'
            ' background-color:rgba(255,255,255,0.03); color:rgba(232,234,237,0.35);'
            ' border:1px solid rgba(255,255,255,0.06);'
            '}'
        )
        setCustomStyleSheet(self.bar_delete_button, danger_light, danger_dark)

        more_light = (
            'DropDownToolButton{'
            ' background-color:rgba(255,255,255,0.82);'
            ' border:1px solid rgba(28,25,23,0.13); border-radius:6px;'
            ' padding:0 6px;'
            '}'
            'DropDownToolButton:hover{'
            ' background-color:#ffffff; border:1px solid rgba(166,111,20,0.40);'
            '}'
            'DropDownToolButton:disabled{'
            ' background-color:rgba(255,255,255,0.42);'
            ' border:1px solid rgba(28,25,23,0.07);'
            '}'
        )
        more_dark = (
            'DropDownToolButton{'
            ' background-color:rgba(255,255,255,0.07);'
            ' border:1px solid rgba(255,255,255,0.11); border-radius:6px;'
            ' padding:0 6px;'
            '}'
            'DropDownToolButton:hover{'
            ' background-color:rgba(255,255,255,0.12); border:1px solid rgba(229,180,95,0.38);'
            '}'
            'DropDownToolButton:disabled{'
            ' background-color:rgba(255,255,255,0.03);'
            ' border:1px solid rgba(255,255,255,0.06);'
            '}'
        )
        setCustomStyleSheet(self.bar_more_button, more_light, more_dark)

        done_light = (
            'PushButton{'
            ' background-color:#c98a22; color:#ffffff;'
            ' border:1px solid #b57a19; border-radius:6px;'
            ' padding:0 12px; font-size:12px; font-weight:600;'
            '}'
            'PushButton:hover{background-color:#b87b1a; border:1px solid #a66d14;}'
            'PushButton:pressed{background-color:#a66d14;}'
            'PushButton:disabled{background-color:#dfd6c5; color:#9c9488; border:1px solid #d5ccbc;}'
        )
        done_dark = (
            'PushButton{'
            ' background-color:#e5b45f; color:#1c1917;'
            ' border:1px solid #e5b45f; border-radius:6px;'
            ' padding:0 12px; font-size:12px; font-weight:600;'
            '}'
            'PushButton:hover{background-color:#ecc172; border:1px solid #ecc172;}'
            'PushButton:pressed{background-color:#d4a34c;}'
            'PushButton:disabled{background-color:rgba(229,180,95,0.30); color:rgba(28,25,23,0.45); border:1px solid transparent;}'
        )
        setCustomStyleSheet(self.bar_done_button, done_light, done_dark)

    def _apply_detail_status_color(self) -> None:
        if self._detail_status_ready:
            self.detail_status.setTextColor('#187c64', '#4fd1b0')
        else:
            self.detail_status.setTextColor('#64748b', '#8d95a5')

    def _apply_table_style(self) -> None:
        dark = isDarkTheme()
        if dark:
            text_color = '#e8eaed'
            header_bg = '#2c2c2c'
            row_sep = 'rgba(255,255,255,0.04)'
            hover_bg = '#313131'
            sel_bg = '#3c3528'
            sel_fg = '#f8fafc'
            scroll_handle = 'rgba(255,255,255,0.18)'
            scroll_hover = 'rgba(255,255,255,0.32)'
        else:
            text_color = '#1f2937'
            header_bg = '#f3f6fa'
            row_sep = 'rgba(15,23,42,0.05)'
            hover_bg = '#f5f7fa'
            sel_bg = '#f6eedc'
            sel_fg = '#111827'
            scroll_handle = 'rgba(15,23,42,0.18)'
            scroll_hover = 'rgba(15,23,42,0.32)'
        palette = self.table.palette()
        palette.setColor(QPalette.Highlight, QColor(sel_bg))
        palette.setColor(QPalette.HighlightedText, QColor(sel_fg))
        self.table.setPalette(palette)
        self.table.setStyleSheet(
            'QTableWidget{'
            f'  background:transparent; border:none; color:{text_color};'
            f'  selection-background-color:{sel_bg}; selection-color:{sel_fg};'
            '  outline:none; font-size:13px;'
            '}'
            'QTableWidget::item{'
            f'  padding:0px; border-bottom:1px solid {row_sep};'
            '}'
            f'QTableWidget::item:hover{{background:{hover_bg};}}'
            f'QTableWidget::item:selected{{background:{sel_bg}; color:{sel_fg};}}'
            'QTableWidget::item:selected:active{'
            f'  background:{sel_bg}; color:{sel_fg};'
            '}'
            'QTableWidget::item:selected:!active{'
            f'  background:{sel_bg}; color:{sel_fg};'
            '}'
            f'QHeaderView{{background:{header_bg}; border:none;}}'
            'QScrollBar:vertical{background:transparent; width:8px; margin:4px 2px 4px 0;}'
            f'QScrollBar::handle:vertical{{background:{scroll_handle}; border-radius:4px; min-height:28px;}}'
            f'QScrollBar::handle:vertical:hover{{background:{scroll_hover};}}'
            'QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical{height:0px;}'
            'QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical{background:transparent;}'
        )
        handle_hover = 'rgba(229,180,95,0.45)' if dark else 'rgba(15,23,42,0.18)'
        self.splitter.setStyleSheet(
            'QSplitter::handle{background:transparent;}'
            f'QSplitter::handle:hover{{background:{handle_hover}; border-radius:2px;'
            ' margin:24px 5px;}'
        )

    def mark_dirty(self) -> None:
        if self._busy:
            self._dirty = True
            return
        self._refresh_books()

    def apply_theme(self) -> None:
        dark = isDarkTheme()
        self._apply_table_style()
        div_qss = divider_style()
        for line in self._dividers:
            line.setStyleSheet(div_qss)
        for badge in self._badges:
            badge.apply_theme()
        for lbl in self._section_labels:
            lbl.setTextColor('#475569', '#94a3b8')
        val_color = '#e2e8f0' if dark else '#1f2937'
        for v_lbl in self._meta_val_labels:
            v_lbl.setStyleSheet(f'color:{val_color}; font-size:12px;')
        muted_color = '#8d95a5' if dark else '#5f6b7a'
        muted_qss = f'color:{muted_color}; font-size:12px;'
        self.empty_label.setStyleSheet(muted_qss)
        self.empty_detail_hint.setStyleSheet(muted_qss)
        self.detail_desc.setStyleSheet(muted_qss)
        self._apply_detail_status_color()
        danger_hover = 'rgba(220,38,38,0.18)' if dark else 'rgba(220,38,38,0.10)'
        danger_pressed = 'rgba(220,38,38,0.28)' if dark else 'rgba(220,38,38,0.18)'
        self.delete_button.setStyleSheet(
            'TransparentToolButton{border-radius:6px;}'
            f'TransparentToolButton:hover{{background:{danger_hover};}}'
            f'TransparentToolButton:pressed{{background:{danger_pressed};}}'
        )
        self.progress.setStyleSheet(progress_style())
        norm_border = 'rgba(255,255,255,0.08)' if dark else 'rgba(28,25,23,0.08)'
        self.normal_bar.setStyleSheet(
            f'#kindleNormalBar{{background:transparent;'
            f'border-bottom:1px solid {norm_border};}}'
        )
        bar_bg = 'rgba(229,180,95,0.12)' if dark else 'rgba(201,138,34,0.09)'
        bar_border = 'rgba(229,180,95,0.28)' if dark else 'rgba(166,111,20,0.24)'
        pill_bg = 'rgba(229,180,95,0.20)' if dark else 'rgba(201,138,34,0.16)'
        pill_fg = '#f5d28e' if dark else '#8a5a0d'
        pill_border = 'rgba(229,180,95,0.34)' if dark else 'rgba(166,111,20,0.28)'
        self.batch_bar.setStyleSheet(
            f'#kindleBatchBar{{background:{bar_bg};'
            'border-top-left-radius:11px; border-top-right-radius:11px;'
            f'border-bottom:1px solid {bar_border};}}'
        )
        self.batch_count_label.setStyleSheet(
            f'background:{pill_bg}; color:{pill_fg}; border:1px solid {pill_border};'
            'border-radius:12px; padding:0 10px; font-size:12px; font-weight:600;'
        )
        if self.cover_label.pixmap().isNull():
            self.cover_label.setStyleSheet(cover_placeholder_style())
        # 刷新表格次要列与状态列的主题前景色
        muted_brush = QBrush(QColor(muted_color))
        for row in range(self.table.rowCount()):
            for col in (1, 2):
                item = self.table.item(row, col)
                if item is not None:
                    item.setForeground(muted_brush)
            status_item = self.table.item(row, 3)
            if status_item is not None and status_item.text():
                status_item.setForeground(QBrush(_status_color(status_item.text())))
        self.table.horizontalHeader().viewport().update()
        self.table.viewport().update()

    def dragEnterEvent(self, event) -> None:
        if self._busy or not event.mimeData().hasUrls():
            event.ignore()
            return
        event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        if self._busy:
            event.ignore()
            return
        paths = [
            url.toLocalFile() for url in event.mimeData().urls()
            if url.isLocalFile()
        ]
        if not paths:
            event.ignore()
            return
        worker = ImportWorker(self.library, paths, self)
        worker.progress.connect(self._on_import_progress)
        worker.finished_ok.connect(self._on_import_done)
        worker.failed.connect(self._on_worker_failed)
        self._start_worker(worker)
        event.acceptProposedAction()

    def showEvent(self, event) -> None:
        self._watcher.start()
        self._refresh_books()
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self._watcher.stop()
        super().hideEvent(event)

    def _stop_workers(self) -> None:
        self._watcher.stop()
        for worker in list(self._workers):
            if not worker.isRunning():
                continue
            if hasattr(worker, 'cancel'):
                worker.cancel()
            worker.wait(3000)

    def closeEvent(self, event) -> None:
        self._stop_workers()
        super().closeEvent(event)
