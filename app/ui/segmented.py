from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRect, Qt, Signal
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QPushButton, QWidget

from qfluentwidgets import isDarkTheme, qconfig


class SegmentedSwitch(QWidget):
    """两段式滑动切换控件（已读/未读、影视/书籍等），带滑块动画并跟随主题换色"""

    changed = Signal(str)

    def __init__(self, first_text: str, second_text: str, first_value: str,
                 second_value: str, width: int = 210, object_name: str = 'segmentedSwitch',
                 parent=None):
        super().__init__(parent)
        self.first_value = first_value
        self.second_value = second_value
        self.setObjectName(object_name)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedWidth(width)
        self.setFixedHeight(36)

        self._indicator = QWidget(self)
        self._indicator.setObjectName('segmentedIndicator')
        self._indicator.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._indicator_anim = QPropertyAnimation(self._indicator, b'geometry', self)
        self._indicator_anim.setDuration(220)
        self._indicator_anim.setEasingCurve(QEasingCurve.OutCubic)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(2)
        self.first_button = QPushButton(first_text, self)
        self.second_button = QPushButton(second_text, self)
        self.movie_button = self.first_button
        self.book_button = self.second_button
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        for index, button in enumerate((self.first_button, self.second_button)):
            button.setObjectName('segmentedButton')
            button.setCheckable(True)
            button.setCursor(Qt.PointingHandCursor)
            self.group.addButton(button, index)
            layout.addWidget(button, 1)
        self.first_button.setChecked(True)
        self._indicator.lower()
        self.group.buttonClicked.connect(self._on_clicked)
        self.apply_theme()
        qconfig.themeChanged.connect(self.apply_theme)
        self.destroyed.connect(self._disconnect_theme)

    def _disconnect_theme(self, *_) -> None:
        try:
            qconfig.themeChanged.disconnect(self.apply_theme)
        except (TypeError, RuntimeError):
            pass

    def _target_rect(self) -> QRect:
        btn = self.first_button if self.first_button.isChecked() else self.second_button
        rect = btn.geometry()
        if rect.width() > 0 and rect.height() > 0:
            return rect
        half = (self.width() - 8) // 2
        x = 3 if self.first_button.isChecked() else 3 + half + 2
        return QRect(x, 3, half, self.height() - 6)

    def _move_indicator(self, animate: bool) -> None:
        target = self._target_rect()
        self._indicator_anim.stop()
        if not animate or not self.isVisible():
            self._indicator.setGeometry(target)
            return
        self._indicator_anim.setStartValue(self._indicator.geometry())
        self._indicator_anim.setEndValue(target)
        self._indicator_anim.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._move_indicator(animate=False)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._move_indicator(animate=False)

    def apply_theme(self, *_) -> None:
        if isDarkTheme():
            background, text = 'rgba(255,255,255,0.06)', '#b9b5aa'
            hover_background, hover_text = 'rgba(255,255,255,0.07)', '#eae7de'
            active_bg, active_text = '#e5b45f', '#171a20'
        else:
            background, text = '#e8e2d5', '#57534e'
            hover_background, hover_text = '#dfd8c8', '#1c1917'
            active_bg, active_text = '#c98a22', '#ffffff'
        self.setStyleSheet(f"""
            #{self.objectName()} {{ background-color: {background}; border-radius: 8px; }}
            #segmentedIndicator {{ background-color: {active_bg}; border-radius: 6px; }}
            QPushButton#segmentedButton {{
                background-color: transparent; border: none; border-radius: 6px;
                padding: 5px 12px; color: {text}; font-size: 13px; font-weight: 600;
            }}
            QPushButton#segmentedButton:hover:!checked {{
                background-color: {hover_background}; color: {hover_text};
            }}
            QPushButton#segmentedButton:checked {{
                background-color: transparent; color: {active_text};
            }}
        """)
        self._move_indicator(animate=False)

    def _on_clicked(self, button) -> None:
        self._move_indicator(animate=True)
        self.changed.emit(self.first_value if button is self.first_button else self.second_value)
