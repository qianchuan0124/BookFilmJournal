from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QFileDialog, QHBoxLayout
from qfluentwidgets import (
    CaptionLabel, CheckBox, FluentIcon, LineEdit, MessageBoxBase, PushButton,
    SubtitleLabel,
)


class CalibreImportDialog(MessageBoxBase):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.library_root = ''
        self.overwrite = False
        self.widget.setMinimumWidth(560)
        self.yesButton.setText('开始补全')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(SubtitleLabel('从 Calibre 补全书库', self))
        hint = CaptionLabel(
            '选择 Calibre 书库目录（包含 metadata.db）。会按书名和作者匹配，'
            '默认只补全空字段；封面会复制到本地封面缓存。',
            self,
        )
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)
        row = QHBoxLayout()
        self.path_edit = LineEdit(self)
        self.path_edit.setPlaceholderText('例如 ~/Calibre Library')
        self.path_edit.textChanged.connect(lambda _text: self._update_hint())
        row.addWidget(self.path_edit, 1)
        browse = PushButton(FluentIcon.FOLDER, '浏览', self)
        browse.clicked.connect(self._choose)
        row.addWidget(browse)
        self.viewLayout.addLayout(row)
        self.overwrite_check = CheckBox('覆盖已有的简介、标签、系列、出版社和封面', self)
        self.viewLayout.addWidget(self.overwrite_check)
        self.summary_label = CaptionLabel('', self)
        self.summary_label.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(self.summary_label)

    def _choose(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, '选择 Calibre 书库目录', str(Path.home()))
        if folder:
            self.path_edit.setText(folder)

    def _update_hint(self) -> None:
        raw = self.path_edit.text().strip()
        if not raw:
            self.summary_label.setText('')
            return
        path = Path(raw).expanduser()
        self.summary_label.setText(
            'metadata.db 已找到' if (path / 'metadata.db').is_file()
            else '该目录下没有 metadata.db'
        )

    def validate(self) -> bool:
        raw = self.path_edit.text().strip()
        if not raw:
            self.summary_label.setText('请选择包含 metadata.db 的 Calibre 书库目录。')
            return False
        path = Path(raw).expanduser()
        if not (path / 'metadata.db').is_file():
            self.summary_label.setText('请选择包含 metadata.db 的 Calibre 书库目录。')
            return False
        self.library_root = str(path)
        self.overwrite = self.overwrite_check.isChecked()
        return True
