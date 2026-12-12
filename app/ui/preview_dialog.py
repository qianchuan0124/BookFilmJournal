from __future__ import annotations

from PySide6.QtWidgets import QDialog, QHBoxLayout, QTextBrowser, QVBoxLayout

try:
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
    from PySide6.QtWebEngineWidgets import QWebEngineView
except Exception:
    QWebEnginePage = None
    QWebEngineProfile = None
    QWebEngineSettings = None
    QWebEngineView = None

from qfluentwidgets import CaptionLabel, ComboBox, FluentIcon, PushButton

from app.kindle.optimize import default_preset, preset_items, preset_summary
from app.kindle.preview import render_preview_html
from app.ui.styles import apply_dialog_theme, primary_button


class PreviewDialog(QDialog):
    def __init__(self, body_html: str, preset_id: str, title: str, parent=None):
        super().__init__(parent)
        self.body_html = body_html
        self.selected_preset = preset_id or default_preset()
        self.setWindowTitle(f'排版预览 · {title or "本地书籍"}')
        self.resize(720, 540)
        self.setMinimumSize(520, 400)
        apply_dialog_theme(self)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        top = QHBoxLayout()
        top.addWidget(CaptionLabel('排版预设', self))
        self.preset_combo = ComboBox(self)
        for key, name in preset_items():
            self.preset_combo.addItem(name, userData=key)
        index = self.preset_combo.findData(self.selected_preset)
        if index < 0:
            index = self.preset_combo.findData(default_preset())
        if index >= 0:
            self.preset_combo.setCurrentIndex(index)
        self.preset_combo.currentIndexChanged.connect(lambda _index: self._render())
        top.addWidget(self.preset_combo, 1)
        layout.addLayout(top)

        self.summary_label = CaptionLabel('', self)
        self.summary_label.setWordWrap(True)
        self.summary_label.setTextColor('#5f6b7a', '#8d95a5')
        layout.addWidget(self.summary_label)

        self._profile = None
        self._page = None
        if QWebEngineView is not None and QWebEngineProfile is not None and QWebEnginePage is not None:
            self.view = QWebEngineView(self)
            # 非持久化隔离开关，禁用脚本、插件与远程资源访问
            self._profile = QWebEngineProfile(self)
            self._page = QWebEnginePage(self._profile, self.view)
            self.view.setPage(self._page)
            settings = self.view.settings()
            for attr in (
                'JavascriptEnabled',
                'PluginsEnabled',
                'LocalContentCanAccessRemoteUrls',
                'JavascriptCanOpenWindows',
            ):
                flag = getattr(QWebEngineSettings.WebAttribute, attr, None)
                if flag is not None:
                    settings.setAttribute(flag, False)
        else:
            self.view = QTextBrowser(self)
            self.view.setOpenLinks(False)
            self.view.setOpenExternalLinks(False)
        layout.addWidget(self.view, 1)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        close_button = PushButton('关闭', self)
        close_button.clicked.connect(self.reject)
        bottom.addWidget(close_button)
        use_button = primary_button(FluentIcon.SEND, '使用此预设', self)
        use_button.clicked.connect(self.accept)
        bottom.addWidget(use_button)
        layout.addLayout(bottom)

        self._render()

    def _render(self) -> None:
        preset = str(self.preset_combo.currentData() or default_preset())
        self.summary_label.setText(preset_summary(preset))
        self.view.setHtml(render_preview_html(self.body_html, preset))

    def accept(self) -> None:
        self.selected_preset = str(self.preset_combo.currentData() or default_preset())
        super().accept()

    def done(self, result: int) -> None:
        try:
            self.view.setHtml('')
        except Exception:
            pass
        super().done(result)
