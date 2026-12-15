"""小徽标（如 TOP250）。"""
import weakref

from PySide6.QtCore import QRectF, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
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
        'green': (('#2f7a4f', (76, 165, 106, 52)),
                  ('#86d6a4', (90, 200, 130, 58))),
    }

    clicked = Signal()

    def __init__(self, text: str, parent=None, tone: str = 'gold'):
        super().__init__(text, parent)
        self._tone = tone
        self.setCursor(Qt.PointingHandCursor)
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

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def _emit_clicked(self) -> None:
        self.clicked.emit()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.LeftButton and self.rect().contains(
                event.position().toPoint()):
            event.accept()
            # 延后到事件循环下一轮再发信号，避免在 mouseReleaseEvent 内同步 exec() 模态弹窗引发 macOS Qt 崩溃。
            QTimer.singleShot(0, self, self._emit_clicked)
            return
        super().mouseReleaseEvent(event)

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


class TagLabel(QLabel):
    """轻量状态标签（榜单名称后的「已看 / 已标记」）：柔和底色 + 小圆点，无描边。"""

    TONES = {
        'green': (('#2f7a4f', (47, 122, 79, 30)),
                  ('#8fe0ad', (134, 214, 164, 42))),
        'gold': (('#a06613', (201, 138, 34, 36)),
                 ('#efc47c', (229, 180, 95, 44))),
    }

    def __init__(self, text: str, parent=None, tone: str = 'green'):
        super().__init__(text, parent)
        self._tone = tone
        font = self.font()
        font.setPixelSize(10)
        font.setWeight(QFont.Medium)
        self.setFont(font)
        self.setFixedHeight(18)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt 命名
        metrics = QFontMetrics(self.font())
        return QSize(metrics.horizontalAdvance(self.text()) + 24, 18)

    def _colors(self):
        light, dark = self.TONES.get(self._tone, self.TONES['green'])
        fg, fill = dark if isDarkTheme() else light
        return fg, fill

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        fg, fill = self._colors()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(*fill))
        painter.drawRoundedRect(rect, 4.5, 4.5)
        # 左侧小圆点
        dot_y = rect.center().y()
        painter.setBrush(QColor(fg))
        painter.drawEllipse(QRectF(6.0, dot_y - 2.0, 4.0, 4.0))
        painter.setPen(QColor(fg))
        painter.setFont(self.font())
        text_rect = rect.adjusted(13.0, 0.0, -5.0, 0.0)
        painter.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, self.text())
        painter.end()
