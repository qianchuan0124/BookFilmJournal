"""小徽标（如 TOP250）。"""
import weakref

from PySide6.QtCore import QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QLabel, QSizePolicy
from qfluentwidgets import isDarkTheme, qconfig


class BadgeLabel(QLabel):
    """圆角胶囊徽标。

    不用样式表画圆角（QSS 的 border-radius 在透明背景上会有锯齿），
    改成 QPainter 抗锯齿绘制，边缘更干净。
    """

    TONES = {
        'gold': (('#a06613', (255, 176, 60, 60)),
                 ('#f2c477', (255, 198, 96, 56))),
        'blue': (('#2b6cb0', (80, 150, 240, 46)),
                 ('#8fc2ff', (90, 160, 250, 56))),
    }

    def __init__(self, text: str, parent=None, tone: str = 'gold'):
        super().__init__(text, parent)
        self._tone = tone
        font = self.font()
        font.setPointSizeF(9.0)
        font.setBold(True)
        self.setFont(font)
        self.setFixedHeight(19)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        ref = weakref.ref(self)

        def _on_theme(*_):
            widget = ref()
            if widget is None:
                try:
                    qconfig.themeChanged.disconnect(_on_theme)
                except (RuntimeError, TypeError):
                    pass
                return
            try:
                widget.update()
            except RuntimeError:
                pass

        self._theme_slot = _on_theme
        qconfig.themeChanged.connect(_on_theme)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        metrics = QFontMetrics(self.font())
        return QSize(metrics.horizontalAdvance(self.text()) + 16, 19)

    def _colors(self):
        light, dark = self.TONES.get(self._tone, self.TONES['gold'])
        fg, fill = dark if isDarkTheme() else light
        return fg, fill

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        fg, fill = self._colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        radius = rect.height() / 2
        background = QColor(*fill)
        painter.setBrush(background)
        painter.setPen(QPen(QColor(fg), 1))
        painter.drawRoundedRect(rect, radius, radius)
        painter.setPen(QColor(fg))
        painter.setFont(self.font())
        painter.drawText(self.rect(), Qt.AlignCenter, self.text())
        painter.end()
