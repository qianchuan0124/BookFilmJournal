from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QHBoxLayout
from qfluentwidgets import (
    CaptionLabel, FluentIcon, InfoBar, InfoBarPosition, LineEdit,
    MessageBoxBase, PushButton, SubtitleLabel,
)

from app.apple_books import default_database_paths
from app.db import Database
from app.ui.styles import input_style


class AppleBooksImportDialog(MessageBoxBase):
    def __init__(self, db: Database, parent=None, permission_hint: bool = False):
        super().__init__(parent)
        self.db = db
        self.permission_hint = permission_hint
        self.annotation_path = ''
        self.library_path = ''
        self.widget.setMinimumWidth(640)
        self.yesButton.setText('导入笔记')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(SubtitleLabel('导入 Apple Books 笔记', self))
        hint = CaptionLabel(
            '只读读取 AEAnnotation 和 BKLibrary 数据库，按书名绑定到已有读书记录。'
            '如果终端没有完全磁盘访问权限，可以先把数据库复制到下载目录再选择。',
            self,
        )
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)

        default_annotation, default_library = default_database_paths()
        self.annotation_edit = LineEdit(self)
        self.annotation_edit.setPlaceholderText('AEAnnotation...sqlite')
        self.annotation_edit.setText(
            db.get_setting('apple_annotations_path', '') or default_annotation
        )
        input_style(self.annotation_edit)
        self.library_edit = LineEdit(self)
        self.library_edit.setPlaceholderText('BKLibrary...sqlite')
        self.library_edit.setText(
            db.get_setting('apple_library_path', '') or default_library
        )
        input_style(self.library_edit)
        self.viewLayout.addLayout(self._row('标注数据库', self.annotation_edit, self._choose_annotation))
        self.viewLayout.addLayout(self._row('书库数据库', self.library_edit, self._choose_library))
        self.status_label = CaptionLabel('', self)
        self.status_label.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(self.status_label)
        if permission_hint:
            permission = CaptionLabel(
                'macOS 会保护「图书」的数据目录。若路径为空或提示无权限，'
                '请把书影记录/终端加入「完全磁盘访问权限」，授权后重启应用再试。',
                self,
            )
            permission.setWordWrap(True)
            permission.setTextColor('#b4661f', '#e5b45f')
            self.viewLayout.addWidget(permission)
            self.settings_button = PushButton(FluentIcon.SETTING, '打开系统设置授权', self)
            self.settings_button.clicked.connect(self._open_privacy_settings)
            self.viewLayout.addWidget(self.settings_button)

    def _open_privacy_settings(self) -> None:
        urls = (
            'x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_AllFiles',
            'x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles',
        )
        for url in urls:
            if QDesktopServices.openUrl(QUrl(url)):
                InfoBar.success(
                    '已打开系统设置', '请把书影记录/终端加入完全磁盘访问权限，然后重启应用。',
                    parent=self, position=InfoBarPosition.TOP_RIGHT, duration=6000,
                )
                return
        InfoBar.warning(
            '请手动打开系统设置',
            '系统设置 → 隐私与安全性 → 完全磁盘访问权限，添加书影记录/终端。',
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=7000,
        )

    def _row(self, label: str, edit: LineEdit, handler) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(CaptionLabel(label, self))
        row.addWidget(edit, 1)
        button = PushButton(FluentIcon.FOLDER, '选择', self)
        button.clicked.connect(handler)
        row.addWidget(button)
        return row

    def _choose_annotation(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, '选择 AEAnnotation 数据库', str(Path.home()),
            'SQLite (*.sqlite *.db);;所有文件 (*)',
        )
        if path:
            self.annotation_edit.setText(path)

    def _choose_library(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, '选择 BKLibrary 数据库', str(Path.home()),
            'SQLite (*.sqlite *.db);;所有文件 (*)',
        )
        if path:
            self.library_edit.setText(path)

    def validate(self) -> bool:
        annotation = Path(self.annotation_edit.text().strip()).expanduser()
        library = Path(self.library_edit.text().strip()).expanduser()
        if not annotation.is_file():
            InfoBar.error(
                '标注数据库不存在', str(annotation), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return False
        if not library.is_file():
            InfoBar.error(
                '书库数据库不存在', str(library), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return False
        self.annotation_path = str(annotation)
        self.library_path = str(library)
        self.db.set_setting('apple_annotations_path', str(annotation))
        self.db.set_setting('apple_library_path', str(library))
        return True
