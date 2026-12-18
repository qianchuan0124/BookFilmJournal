from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QSize, Qt
from PySide6.QtWidgets import QDialog, QFrame
from qfluentwidgets import (
    FluentIcon, TransparentToolButton, isDarkTheme,
)


class DragHeader(QFrame):
    """无边框弹窗标题栏：按住空白/标题区域可拖动窗口。"""

    def __init__(self, dialog: QDialog, parent=None):
        super().__init__(parent)
        self._drag_offset = None
        self.setObjectName('dialogHeader')
        self.setCursor(Qt.OpenHandCursor)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_offset = (
                event.globalPosition().toPoint()
                - self.window().frameGeometry().topLeft()
            )
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.window().move(
                event.globalPosition().toPoint() - self._drag_offset
            )
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_offset = None
        self.setCursor(Qt.OpenHandCursor)
        super().mouseReleaseEvent(event)


class _ResizeFilter(QObject):
    """无边框弹窗的鼠标缩放：命中边缘 6px 时拖动调整窗口大小。"""

    MARGIN = 6

    def __init__(self, dialog: QDialog):
        super().__init__(dialog)
        self._edges = None
        self._start_geometry = None
        self._start_pos = None

    @property
    def dialog(self) -> QDialog | None:
        return self.parent()

    def _hit_edges(self, pos):
        dialog = self.dialog
        if dialog is None:
            return (False, False, False, False)
        rect = dialog.rect()
        margin = self.MARGIN
        return (
            pos.x() <= margin,
            pos.x() >= rect.width() - margin,
            pos.y() <= margin,
            pos.y() >= rect.height() - margin,
        )

    def _cursor_for(self, edges):
        left, right, top, bottom = edges
        if (left and top) or (right and bottom):
            return Qt.SizeFDiagCursor
        if (right and top) or (left and bottom):
            return Qt.SizeBDiagCursor
        if left or right:
            return Qt.SizeHorCursor
        if top or bottom:
            return Qt.SizeVerCursor
        return None

    def eventFilter(self, obj, event) -> bool:
        dialog = self.dialog
        if dialog is None or obj is not dialog:
            return super().eventFilter(obj, event)
        event_type = event.type()
        if event_type == QEvent.MouseMove:
            if self._edges is not None and event.buttons() & Qt.LeftButton:
                self._resize_to(event.globalPosition().toPoint())
                return True
            cursor = self._cursor_for(self._hit_edges(event.position().toPoint()))
            if cursor is None:
                dialog.unsetCursor()
            else:
                dialog.setCursor(cursor)
            return False
        if event_type == QEvent.MouseButtonPress:
            if event.button() != Qt.LeftButton:
                return False
            edges = self._hit_edges(event.position().toPoint())
            if not any(edges):
                return False
            self._edges = edges
            self._start_geometry = dialog.geometry()
            self._start_pos = event.globalPosition().toPoint()
            return True
        if event_type == QEvent.MouseButtonRelease:
            if self._edges is None:
                return False
            self._edges = None
            self._start_geometry = None
            self._start_pos = None
            dialog.unsetCursor()
            return True
        if event_type == QEvent.Leave:
            if self._edges is None:
                dialog.unsetCursor()
            return False
        return super().eventFilter(obj, event)

    def _resize_to(self, global_pos) -> None:
        dialog = self.dialog
        if dialog is None or self._start_geometry is None or self._start_pos is None:
            return
        geometry = self._start_geometry
        delta = global_pos - self._start_pos
        left, right, top, bottom = self._edges
        min_width = max(dialog.minimumWidth(), 1)
        min_height = max(dialog.minimumHeight(), 1)
        if left:
            geometry.setLeft(min(geometry.left() + delta.x(),
                                 geometry.right() - min_width + 1))
        elif right:
            geometry.setRight(max(geometry.right() + delta.x(),
                                  geometry.left() + min_width - 1))
        if top:
            geometry.setTop(min(geometry.top() + delta.y(),
                                geometry.bottom() - min_height + 1))
        elif bottom:
            geometry.setBottom(max(geometry.bottom() + delta.y(),
                                   geometry.top() + min_height - 1))
        dialog.setGeometry(geometry)


def make_frameless(dialog: QDialog) -> None:
    dialog.setWindowFlags(dialog.windowFlags() | Qt.FramelessWindowHint)
    dialog.setMouseTracking(True)
    dialog._frameless_resize_filter = _ResizeFilter(dialog)
    dialog.installEventFilter(dialog._frameless_resize_filter)


def header_style() -> str:
    return (
        'QFrame#dialogHeader{background:transparent;border-bottom:1px solid %s;}'
        % ('rgba(255,255,255,0.08)' if isDarkTheme() else 'rgba(28,25,23,0.10)')
    )


def close_button(header: DragHeader, dialog: QDialog):
    button = TransparentToolButton(FluentIcon.CLOSE, header)
    button.setFixedSize(28, 28)
    button.setIconSize(QSize(12, 12))
    button.setToolTip('关闭')
    button.clicked.connect(dialog.reject)
    return button
