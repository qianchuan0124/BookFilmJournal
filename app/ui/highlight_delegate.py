from __future__ import annotations

import re

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QApplication, QStyle, QStyleOptionViewItem, QStyledItemDelegate,
)
from qfluentwidgets import isDarkTheme


class HighlightDelegate(QStyledItemDelegate):
    """统一绘制表格单元格、自定义多选复选框与搜索高亮，与表头共用固定水平内边距保证像素级对齐。"""

    PAD_X = 12
    ROW_HEIGHT = 44
    CHECK_SIZE = 18
    CHECK_GAP = 10
    CHECK_OFFSET = CHECK_SIZE + CHECK_GAP
    _HIGHLIGHT_BG = QColor('#f6d365')
    _HIGHLIGHT_FG = QColor('#1f2937')

    def __init__(self, parent=None, highlight_column: int = 0):
        super().__init__(parent)
        self.search_text = ''
        self.highlight_column = highlight_column
        self.select_mode = False

    def sizeHint(self, option, index) -> QSize:
        text = str(index.data(Qt.DisplayRole) or '')
        fm = QFontMetrics(option.font)
        extra = self.CHECK_OFFSET if (self.select_mode and index.column() == 0) else 0
        width = fm.horizontalAdvance(text) + self.PAD_X * 2 + extra + 6
        return QSize(max(width, 48), self.ROW_HEIGHT)

    def _draw_checkbox(self, painter: QPainter, rect: QRectF,
                       checked: bool, hovered: bool, dark: bool) -> None:
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        if checked:
            if dark:
                fill = QColor('#ecc172' if hovered else '#e5b45f')
                tick_color = QColor('#1c1917')
            else:
                fill = QColor('#b87b1a' if hovered else '#c98a22')
                tick_color = QColor('#ffffff')
            painter.setPen(Qt.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(rect, 5.0, 5.0)

            path = QPainterPath()
            x, y, s = rect.x(), rect.y(), rect.width()
            path.moveTo(x + s * 0.24, y + s * 0.52)
            path.lineTo(x + s * 0.43, y + s * 0.71)
            path.lineTo(x + s * 0.77, y + s * 0.32)
            pen = QPen(tick_color, 2.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawPath(path)
        else:
            if dark:
                fill = QColor(255, 255, 255, 16 if hovered else 8)
                border = QColor('#e5b45f') if hovered else QColor(255, 255, 255, 76)
            else:
                fill = QColor('#ffffff' if hovered else '#fdfcf9')
                border = QColor('#c98a22') if hovered else QColor(28, 25, 23, 72)
            painter.setBrush(fill)
            painter.setPen(QPen(border, 1.4))
            painter.drawRoundedRect(rect.adjusted(0.7, 0.7, -0.7, -0.7), 5.0, 5.0)
        painter.restore()

    def paint(self, painter, option, index) -> None:
        style_option = QStyleOptionViewItem(option)
        self.initStyleOption(style_option, index)
        style_option.text = ''
        style_option.features &= ~QStyleOptionViewItem.HasCheckIndicator

        first_col = index.siblingAtColumn(0)
        check_data = first_col.data(Qt.CheckStateRole)
        in_select_mode = self.select_mode or (check_data is not None)
        row_checked = check_data == Qt.Checked
        hovered = bool(option.state & QStyle.State_MouseOver)
        dark = isDarkTheme()

        if in_select_mode:
            # 多选态自绘行底色、分隔线与左侧选中指示条，避免 Windows 原生丑陋白底方框与误导性单行高亮
            painter.save()
            if row_checked:
                bg = (
                    QColor(229, 180, 95, 46 if hovered else 32)
                    if dark else QColor(201, 138, 34, 42 if hovered else 28)
                )
                painter.fillRect(option.rect, bg)
            elif hovered:
                bg = QColor(255, 255, 255, 11) if dark else QColor(28, 25, 23, 10)
                painter.fillRect(option.rect, bg)

            sep = QColor(255, 255, 255, 10) if dark else QColor(15, 23, 42, 13)
            painter.fillRect(option.rect.x(), option.rect.bottom(), option.rect.width(), 1, sep)

            if index.column() == 0:
                if row_checked:
                    painter.setRenderHint(QPainter.Antialiasing, True)
                    accent = QColor('#e5b45f' if dark else '#c98a22')
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(accent)
                    bar = QRectF(
                        option.rect.x() + 1.5,
                        option.rect.y() + 8.0,
                        3.0,
                        max(8.0, option.rect.height() - 16.0),
                    )
                    painter.drawRoundedRect(bar, 1.5, 1.5)

                cx = float(option.rect.x() + self.PAD_X)
                cy = option.rect.y() + (option.rect.height() - self.CHECK_SIZE) / 2.0
                self._draw_checkbox(
                    painter, QRectF(cx, cy, self.CHECK_SIZE, self.CHECK_SIZE),
                    checked=row_checked, hovered=hovered, dark=dark,
                )
            painter.restore()
        else:
            style = style_option.widget.style() if style_option.widget else QApplication.style()
            style.drawControl(QStyle.CE_ItemViewItem, style_option, painter, style_option.widget)

        text = str(index.data(Qt.DisplayRole) or '')
        if not text:
            return

        if in_select_mode and index.column() == 0:
            text_rect = option.rect.adjusted(self.PAD_X + self.CHECK_OFFSET, 0, -self.PAD_X, 0)
        else:
            text_rect = option.rect.adjusted(self.PAD_X, 0, -self.PAD_X, 0)
        if text_rect.width() <= 0:
            return

        alignment = index.data(Qt.TextAlignmentRole)
        if alignment is None:
            alignment = Qt.AlignLeft | Qt.AlignVCenter
        else:
            alignment = Qt.AlignmentFlag(int(alignment))

        active = row_checked if in_select_mode else bool(option.state & QStyle.State_Selected)
        fg = index.data(Qt.ForegroundRole)
        if isinstance(fg, QBrush):
            color = fg.color()
        elif isinstance(fg, QColor):
            color = fg
        elif dark:
            color = QColor('#f8fafc' if active else '#e8eaed')
        else:
            color = QColor('#111827' if active else '#1f2937')

        font = style_option.font
        fm = style_option.fontMetrics
        elided = fm.elidedText(text, Qt.ElideRight, text_rect.width())
        query = self.search_text.strip()

        painter.save()
        painter.setFont(font)
        painter.setClipRect(text_rect)

        if index.column() == self.highlight_column and query:
            matches = list(re.finditer(re.escape(query), elided, re.IGNORECASE))
            if matches:
                x = float(text_rect.x())
                line_h = float(fm.height())
                top_y = text_rect.y() + (text_rect.height() - line_h) / 2.0
                cursor = 0
                for match in matches:
                    if match.start() > cursor:
                        prefix = elided[cursor:match.start()]
                        w = float(fm.horizontalAdvance(prefix))
                        painter.setPen(color)
                        painter.drawText(
                            QRectF(x, text_rect.y(), w + 1, text_rect.height()),
                            Qt.AlignLeft | Qt.AlignVCenter, prefix,
                        )
                        x += w
                    hit = elided[match.start():match.end()]
                    w = float(fm.horizontalAdvance(hit))
                    painter.fillRect(QRectF(x - 1, top_y, w + 2, line_h), self._HIGHLIGHT_BG)
                    painter.setPen(self._HIGHLIGHT_FG)
                    painter.drawText(
                        QRectF(x, text_rect.y(), w + 1, text_rect.height()),
                        Qt.AlignLeft | Qt.AlignVCenter, hit,
                    )
                    x += w
                    cursor = match.end()
                if cursor < len(elided):
                    tail = elided[cursor:]
                    w = float(fm.horizontalAdvance(tail))
                    painter.setPen(color)
                    painter.drawText(
                        QRectF(x, text_rect.y(), w + 1, text_rect.height()),
                        Qt.AlignLeft | Qt.AlignVCenter, tail,
                    )
                painter.restore()
                return

        painter.setPen(color)
        painter.drawText(text_rect, alignment, elided)
        painter.restore()
