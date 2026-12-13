from __future__ import annotations

import re

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFontMetrics
from PySide6.QtWidgets import (
    QApplication, QStyle, QStyleOptionViewItem, QStyledItemDelegate,
)
from qfluentwidgets import isDarkTheme


class HighlightDelegate(QStyledItemDelegate):
    """统一绘制表格单元格与搜索高亮，与表头共用固定水平内边距保证像素级对齐。"""

    PAD_X = 12
    ROW_HEIGHT = 44
    _HIGHLIGHT_BG = QColor('#f6d365')
    _HIGHLIGHT_FG = QColor('#1f2937')

    def __init__(self, parent=None, highlight_column: int = 0):
        super().__init__(parent)
        self.search_text = ''
        self.highlight_column = highlight_column

    def sizeHint(self, option, index) -> QSize:
        text = str(index.data(Qt.DisplayRole) or '')
        fm = QFontMetrics(option.font)
        width = fm.horizontalAdvance(text) + self.PAD_X * 2 + 6
        return QSize(max(width, 48), self.ROW_HEIGHT)

    def paint(self, painter, option, index) -> None:
        style_option = QStyleOptionViewItem(option)
        self.initStyleOption(style_option, index)
        style_option.text = ''
        style = style_option.widget.style() if style_option.widget else QApplication.style()
        style.drawControl(QStyle.CE_ItemViewItem, style_option, painter, style_option.widget)

        text = str(index.data(Qt.DisplayRole) or '')
        if not text:
            return

        if style_option.features & QStyleOptionViewItem.HasCheckIndicator:
            check_rect = style.subElementRect(
                QStyle.SE_ItemViewItemCheckIndicator, style_option, style_option.widget,
            )
            sub_text = style.subElementRect(
                QStyle.SE_ItemViewItemText, style_option, style_option.widget,
            )
            left = max(check_rect.right() + 8, sub_text.left())
            text_rect = option.rect.adjusted(left - option.rect.left(), 0, -self.PAD_X, 0)
        else:
            text_rect = option.rect.adjusted(self.PAD_X, 0, -self.PAD_X, 0)
        if text_rect.width() <= 0:
            return

        alignment = index.data(Qt.TextAlignmentRole)
        if alignment is None:
            alignment = Qt.AlignLeft | Qt.AlignVCenter
        else:
            alignment = Qt.AlignmentFlag(int(alignment))

        selected = bool(option.state & QStyle.State_Selected)
        fg = index.data(Qt.ForegroundRole)
        if isinstance(fg, QBrush):
            color = fg.color()
        elif isinstance(fg, QColor):
            color = fg
        elif isDarkTheme():
            color = QColor('#f8fafc' if selected else '#e8eaed')
        else:
            color = QColor('#111827' if selected else '#1f2937')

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
