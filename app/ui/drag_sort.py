"""纵向行列表的自定义拖拽排序。

不用 QDrag / 拖放事件（在普通 QWidget + QVBoxLayout 的页面里经常收不到
Drop，位置也对不准），改成自己接管鼠标：按住任意子控件拖动超过阈值后
抓取鼠标，浮层显示整行截图，容器里画金色插入线，松开时按当前指针位置
计算目标下标并回调页面写库。
"""
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QGraphicsOpacityEffect, QLabel, QVBoxLayout,
    QWidget,
)
from qfluentwidgets import isDarkTheme

from app.ui.formatting import display_title


class _InsertMarker(QWidget):
    """金色插入线：干净的细实线 + 端点小圆点，不加发光。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.vertical = False
        self.flush_start = False
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        accent = QColor('#e5b45f') if isDarkTheme() else QColor('#c98a22')
        fill = QColor('#fdfcf9') if not isDarkTheme() else QColor('#1e1e1e')
        painter.setPen(QPen(accent, 2.8, Qt.SolidLine, Qt.RoundCap))
        if self.vertical:
            cx = 4.0 if self.flush_start else self.width() / 2.0
            top, bottom = 6.0, float(self.height()) - 4.0
            painter.drawLine(QPointF(cx, top), QPointF(cx, bottom))
            painter.setPen(QPen(accent, 2.2))
            painter.setBrush(fill)
            painter.drawEllipse(QPointF(cx, top), 4.0, 4.0)
        else:
            cy = 4.0 if self.flush_start else self.height() / 2.0
            left, right = 12.0, float(self.width()) - 6.0
            painter.drawLine(QPointF(left, cy), QPointF(right, cy))
            painter.setPen(QPen(accent, 2.2))
            painter.setBrush(fill)
            painter.drawEllipse(QPointF(left, cy), 4.0, 4.0)


class DragReorderController(QObject):
    def __init__(self, container: QWidget, layout, on_reorder,
                 parent=None, scroll_area=None, mode: str = 'vertical'):
        super().__init__(parent)
        self.container = container
        container.installEventFilter(self)
        self.layout = layout
        self.on_reorder = on_reorder
        self.scroll_area = scroll_area
        self.mode = mode
        self.rows: list[tuple[QWidget, object]] = []
        self.enabled = True
        self._widget_row: dict[QWidget, QWidget] = {}
        self._press_row = None
        self._lifted_row = None
        self._press_pos = QPoint()
        self._dragging = False
        self._drag_row = -1
        self._insert_at = -1
        self._hotspot = QPoint()
        self._marker = _InsertMarker(container)
        self._marker.hide()
        self._overlay = QLabel()
        self._overlay.setWindowFlags(
            Qt.ToolTip | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
        )
        self._overlay.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._overlay.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self._overlay.setAttribute(Qt.WA_TranslucentBackground, True)
        self._overlay.setStyleSheet('background:transparent; border:none;')
        self._overlay.hide()

    # ---- 页面接口 ---------------------------------------------------
    def set_rows(self, rows) -> None:
        for widget in list(self._widget_row):
            try:
                widget.removeEventFilter(self)
            except RuntimeError:
                pass
        self._widget_row.clear()
        self.rows = list(rows)
        for widget, _key in self.rows:
            self._set_cursor(widget)
            self._attach(widget)

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)
        for widget, _key in self.rows:
            self._set_cursor(widget)

    def clear(self) -> None:
        self._abort_drag()
        self.set_rows([])

    def _set_cursor(self, widget: QWidget) -> None:
        try:
            widget.setCursor(Qt.OpenHandCursor if self.enabled else Qt.PointingHandCursor)
        except RuntimeError:
            pass

    def _attach(self, row: QWidget) -> None:
        targets = [row] + [child for child in row.findChildren(QWidget)
                           if not isinstance(child, QAbstractButton)]
        for widget in targets:
            try:
                widget.installEventFilter(self)
                self._widget_row[widget] = row
            except RuntimeError:
                continue

    # ---- 位置计算 ---------------------------------------------------
    def _calc_insert_at(self, pos: QPoint) -> int:
        if self.mode == 'flow':
            # 网格卡片：指针落在某张卡上时，按左右半边决定插它前面还是后面；
            # 落在空白处再按「第一张中心在指针之后的卡片」兜底。
            for index, (widget, _key) in enumerate(self.rows):
                geo = widget.geometry()
                if geo.contains(pos):
                    return index if pos.x() < geo.center().x() else index + 1
            for index, (widget, _key) in enumerate(self.rows):
                geo = widget.geometry()
                if pos.y() < geo.center().y():
                    return index
            return len(self.rows)
        for index, (widget, _key) in enumerate(self.rows):
            geo = widget.geometry()
            if pos.y() < geo.center().y():
                return index
        return len(self.rows)

    def _show_marker(self, insert_at: int) -> None:
        if not self.rows:
            return
        effective_dst = insert_at - (1 if 0 <= self._drag_row < insert_at else 0)
        if effective_dst == self._drag_row:
            self._hide_marker()
            return
        if self.mode == 'flow':
            self._marker.vertical = True
            self._marker.flush_start = False
            self._marker.setMinimumHeight(0)
            self._marker.setMaximumHeight(10000)
            if insert_at >= len(self.rows):
                prev_geo = self.rows[-1][0].geometry()
                gap = 12
                if len(self.rows) >= 2 and self.rows[-2][0].geometry().y() == prev_geo.y():
                    gap = max(6, prev_geo.left() - self.rows[-2][0].geometry().right())
                x = prev_geo.right() + gap // 2
                geo = prev_geo
                left = max(0, x - 5)
            else:
                geo = self.rows[max(0, insert_at)][0].geometry()
                if insert_at > 0 and self.rows[insert_at - 1][0].geometry().y() == geo.y():
                    prev_geo = self.rows[insert_at - 1][0].geometry()
                    x = (prev_geo.right() + geo.left()) // 2
                    left = max(0, x - 5)
                elif geo.left() < 6:
                    # 容器确实没有左留白时兜底贴边
                    self._marker.flush_start = True
                    left = 0
                else:
                    gap = 12
                    if insert_at + 1 < len(self.rows) and self.rows[insert_at + 1][0].geometry().y() == geo.y():
                        gap = max(6, self.rows[insert_at + 1][0].geometry().left() - geo.right())
                    x = max(5, geo.left() - min(gap // 2, geo.left() - 5))
                    left = max(0, x - 5)
            self._marker.setGeometry(left, max(0, geo.top() - 6), 10, geo.height() + 10)
            self._marker.show()
            self._marker.raise_()
            return
        self._marker.vertical = False
        self._marker.flush_start = False
        self._marker.setMinimumHeight(12)
        self._marker.setMaximumHeight(12)
        if insert_at >= len(self.rows):
            prev_geo = self.rows[-1][0].geometry()
            gap = 10
            if len(self.rows) >= 2:
                gap = max(4, prev_geo.top() - self.rows[-2][0].geometry().bottom())
            top = prev_geo.bottom() + gap // 2 - 6
        elif insert_at > 0:
            prev_geo = self.rows[insert_at - 1][0].geometry()
            curr_geo = self.rows[insert_at][0].geometry()
            top = (prev_geo.bottom() + curr_geo.top()) // 2 - 6
        else:
            curr_geo = self.rows[0][0].geometry()
            if curr_geo.top() < 6:
                self._marker.flush_start = True
                top = 0
            else:
                gap = 10
                if len(self.rows) >= 2:
                    gap = max(4, self.rows[1][0].geometry().top() - curr_geo.bottom())
                top = curr_geo.top() - gap // 2 - 6
        ref_geo = self.rows[min(insert_at, len(self.rows) - 1)][0].geometry()
        self._marker.setGeometry(ref_geo.left(), max(0, top), max(60, ref_geo.width()), 12)
        self._marker.show()
        self._marker.raise_()

    def _hide_marker(self) -> None:
        self._marker.hide()

    def _auto_scroll(self, global_pos: QPoint) -> None:
        if self.scroll_area is None:
            return
        viewport = self.scroll_area.viewport()
        rect = viewport.rect()
        local = viewport.mapFromGlobal(global_pos)
        bar = self.scroll_area.verticalScrollBar()
        if local.y() < 36:
            bar.setValue(bar.value() - 14)
        elif local.y() > rect.height() - 36:
            bar.setValue(bar.value() + 14)

    # ---- 拖拽开始/结束 ---------------------------------------------
    def _begin_drag(self, row: QWidget, hotspot: QPoint) -> None:
        index = next((i for i, (w, _k) in enumerate(self.rows) if w is row), -1)
        if index < 0:
            return
        self._dragging = True
        self._drag_row = index
        self._insert_at = index
        scale = 0.88 if self.mode == 'flow' else 0.96
        pad = 12
        self._hotspot = QPoint(
            int(hotspot.x() * scale) + pad,
            int(hotspot.y() * scale) + pad,
        )
        pixmap = self._build_lift_pixmap(row, scale=scale, pad=pad)
        self._overlay.setPixmap(pixmap)
        self._overlay.resize(pixmap.deviceIndependentSize().toSize())
        self._move_overlay()
        self._overlay.show()
        # 源卡片/行半透明柔化，营造“已被拎起”的层次感
        self._lifted_row = row
        try:
            eff = QGraphicsOpacityEffect(row)
            eff.setOpacity(0.50)
            row.setGraphicsEffect(eff)
        except RuntimeError:
            self._lifted_row = None
        self._show_marker(index)
        self.container.setCursor(Qt.ClosedHandCursor)
        self.container.grabMouse()

    @staticmethod
    def _build_lift_pixmap(row: QWidget, scale: float = 0.96, pad: int = 12) -> QPixmap:
        """拖拽浮层：直接截取真实卡片/行画面，微缩并加柔和阴影与圆角裁切。"""
        snap = row.grab()
        dpr = max(1.0, float(row.devicePixelRatioF()))
        w = max(120, int(row.width() * scale))
        h = max(36, int(row.height() * scale))

        pixmap = QPixmap(int((w + pad * 2) * dpr), int((h + pad * 2) * dpr))
        pixmap.setDevicePixelRatio(dpr)
        pixmap.fill(Qt.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        dark = isDarkTheme()
        shadow_steps = ((8, 12), (5, 18), (3, 26)) if dark else ((8, 6), (5, 10), (3, 15))
        for step, alpha in shadow_steps:
            shadow = QRectF(pad - step * 0.45, pad + 2 + step * 0.5,
                            w + step * 0.9, h)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, alpha))
            painter.drawRoundedRect(shadow, 12 + step * 0.3, 12 + step * 0.3)

        card_rect = QRectF(pad, pad, w, h)
        clip = QPainterPath()
        clip.addRoundedRect(card_rect, 12, 12)
        painter.save()
        painter.setClipPath(clip)
        painter.fillRect(card_rect, QColor(42, 44, 50, 205) if dark else QColor(255, 254, 250, 195))
        painter.setOpacity(0.88 if dark else 0.82)
        painter.drawPixmap(card_rect.toRect(), snap)
        painter.restore()

        border = QColor(229, 180, 95, 110) if dark else QColor(196, 138, 40, 120)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(border, 1.0))
        painter.drawRoundedRect(card_rect.adjusted(0.5, 0.5, -0.5, -0.5), 11.5, 11.5)
        painter.end()
        return pixmap

    def _move_overlay(self) -> None:
        from PySide6.QtGui import QCursor
        self._overlay.move(QCursor.pos() - self._hotspot)

    def _finish_drag(self, pos: QPoint, commit: bool) -> None:
        src = self._drag_row
        insert_at = self._insert_at if self._insert_at >= 0 else self._calc_insert_at(pos)
        self._abort_drag()
        if not commit or src < 0:
            return
        insert_at = max(0, min(insert_at, len(self.rows)))
        if src < insert_at:
            insert_at -= 1
        if insert_at == src:
            return
        keys = [key for _w, key in self.rows]
        moved = keys.pop(src)
        keys.insert(insert_at, moved)
        QTimer.singleShot(0, lambda: self.on_reorder(keys))

    def _abort_drag(self) -> None:
        if self._dragging:
            self.container.releaseMouse()
        if self._lifted_row is not None:
            try:
                self._lifted_row.setGraphicsEffect(None)
            except RuntimeError:
                pass
            self._lifted_row = None
        self._dragging = False
        self._drag_row = -1
        self._insert_at = -1
        self._press_row = None
        self._overlay.hide()
        self._hide_marker()
        try:
            self.container.unsetCursor()
        except RuntimeError:
            pass

    # ---- 事件 -------------------------------------------------------
    _HANDLED = {QEvent.MouseButtonPress, QEvent.MouseButtonRelease,
                QEvent.MouseMove, QEvent.KeyPress, QEvent.WindowDeactivate}

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 命名
        et = event.type()
        if et not in self._HANDLED:
            return False
        if self._dragging:
            if et == QEvent.WindowDeactivate:
                self._abort_drag()
                return False
            if obj is self.container:
                if et == QEvent.MouseMove:
                    pos = event.position().toPoint()
                    self._auto_scroll(event.globalPosition().toPoint())
                    self._move_overlay()
                    insert_at = self._calc_insert_at(pos)
                    if insert_at != self._insert_at:
                        self._insert_at = insert_at
                        self._show_marker(insert_at)
                    return True
                if et == QEvent.MouseButtonRelease:
                    self._finish_drag(event.position().toPoint(), commit=True)
                    return True
                if et == QEvent.KeyPress and event.key() == Qt.Key_Escape:
                    self._abort_drag()
                    return True
            return False

        row = self._widget_row.get(obj)
        if row is None:
            return False
        if et == QEvent.MouseButtonPress:
            if event.button() == Qt.LeftButton and self.enabled:
                self._press_row = row
                self._press_pos = obj.mapTo(row, event.position().toPoint())
            return False
        if et == QEvent.MouseMove:
            if self.enabled and self._press_row is row and event.buttons() & Qt.LeftButton:
                pos = obj.mapTo(row, event.position().toPoint())
                if (pos - self._press_pos).manhattanLength() >= QApplication.startDragDistance():
                    self._begin_drag(row, self._press_pos)
                    return True
            return False
        if et == QEvent.MouseButtonRelease:
            self._press_row = None
        return False
