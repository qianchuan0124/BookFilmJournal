from __future__ import annotations

from PySide6.QtCore import QEvent, QTimer, Qt
from PySide6.QtWidgets import QLabel, QSizePolicy
from qfluentwidgets import StrongBodyLabel


class _ElideMixin:
    _full_text = ''

    def _init_elide(self, text: str) -> None:
        self._full_text = str(text or '')
        self.setWordWrap(False)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setText(self._full_text)

    def setText(self, text: str) -> None:
        self._full_text = str(text or '')
        self.setToolTip(self._full_text)
        self._apply_elide()
        QTimer.singleShot(0, self, self._apply_elide)

    def _apply_elide(self) -> None:
        width = max(0, self.width() - 4)
        if width <= 0:
            super().setText(self._full_text)
            return
        shown = self.fontMetrics().elidedText(self._full_text, Qt.ElideRight, width)
        super().setText(shown)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_elide()

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.FontChange:
            self._apply_elide()


class ElidedTitleLabel(_ElideMixin, StrongBodyLabel):
    def __init__(self, text: str = '', parent=None):
        super().__init__(parent)
        self._init_elide(text)


class ElidedTextLabel(_ElideMixin, QLabel):
    def __init__(self, text: str = '', parent=None):
        super().__init__(parent)
        self._init_elide(text)
