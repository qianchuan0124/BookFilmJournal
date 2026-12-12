from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFileDialog, QFormLayout, QHBoxLayout, QLabel, QVBoxLayout,
)
from qfluentwidgets import (
    CaptionLabel, CheckBox, FluentIcon, InfoBar, InfoBarPosition, LineEdit,
    MessageBoxBase, PushButton, SubtitleLabel, TextEdit,
)

from app.kindle.library import LibraryError, LocalLibrary, book_group_key
from app.ui.styles import cover_placeholder_style


class EditLocalBookDialog(MessageBoxBase):
    def __init__(self, library: LocalLibrary, book, group, parent=None):
        super().__init__(parent)
        self.library = library
        self.book = book
        self.rows = list(group) if group else [book]
        self.selected_cover = ''
        for candidate in [book] + [item for item in self.rows if item is not book]:
            value = str(candidate['cover_path'] or '')
            if value and Path(value).is_file():
                self.selected_cover = value
                break
        self._new_cover_path = ''
        self._cover_cleared = False
        self.result_key = book_group_key(str(book['title'] or ''), str(book['authors'] or ''))
        self.saved_count = 0
        self.widget.setMinimumWidth(640)
        self.yesButton.setText('保存')
        self.cancelButton.setText('取消')

        self.viewLayout.addWidget(SubtitleLabel('编辑书籍信息', self))
        hint = CaptionLabel(
            '只更新书库信息和封面，不改写原书文件；修改后下次发送会重新转换。',
            self,
        )
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(18)
        left = QVBoxLayout()
        left.setSpacing(8)
        self.cover_label = QLabel(self)
        self.cover_label.setFixedSize(150, 210)
        self.cover_label.setAlignment(Qt.AlignCenter)
        self.cover_label.setWordWrap(True)
        self.cover_label.setStyleSheet(cover_placeholder_style())
        left.addWidget(self.cover_label, 0, Qt.AlignHCenter)
        choose_button = PushButton(FluentIcon.PHOTO, '选择封面', self)
        choose_button.clicked.connect(self._choose_cover)
        left.addWidget(choose_button)
        clear_button = PushButton(FluentIcon.DELETE, '清除封面', self)
        clear_button.clicked.connect(self._clear_cover)
        left.addWidget(clear_button)
        left.addStretch(1)
        body.addLayout(left)

        form = QFormLayout()
        form.setSpacing(8)
        self.title_edit = LineEdit(self)
        self.authors_edit = LineEdit(self)
        self.series_edit = LineEdit(self)
        self.tags_edit = LineEdit(self)
        self.publisher_edit = LineEdit(self)
        self.language_edit = LineEdit(self)
        self.description_edit = TextEdit(self)
        self.description_edit.setFixedHeight(110)
        self.title_edit.setText(str(book['title'] or ''))
        self.authors_edit.setText(str(book['authors'] or ''))
        self.series_edit.setText(str(book['series'] or ''))
        self.tags_edit.setText(str(book['tags'] or ''))
        self.publisher_edit.setText(str(book['publisher'] or ''))
        self.language_edit.setText(str(book['language'] or ''))
        self.description_edit.setPlainText(str(book['description'] or ''))
        form.addRow('书名', self.title_edit)
        form.addRow('作者', self.authors_edit)
        form.addRow('系列', self.series_edit)
        form.addRow('标签', self.tags_edit)
        form.addRow('出版社', self.publisher_edit)
        form.addRow('语言', self.language_edit)
        form.addRow('简介', self.description_edit)
        body.addLayout(form, 1)
        self.viewLayout.addLayout(body)

        self.scope_check = None
        if len(self.rows) > 1:
            self.scope_check = CheckBox(f'应用到该书的全部格式（{len(self.rows)} 个）', self)
            self.scope_check.setChecked(True)
            self.viewLayout.addWidget(self.scope_check)
        self._show_cover(self.selected_cover)

    def _show_cover(self, path: str) -> None:
        source = Path(path) if path else None
        if source is None or not source.is_file():
            self.cover_label.clear()
            self.cover_label.setText('无封面')
            return
        pixmap = QPixmap(str(source))
        if pixmap.isNull():
            self.cover_label.clear()
            self.cover_label.setText('无封面')
            return
        self.cover_label.setText('')
        self.cover_label.setPixmap(pixmap.scaled(
            self.cover_label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation,
        ))

    def _choose_cover(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, '选择封面', '',
            '图片 (*.jpg *.jpeg *.png *.gif *.webp)',
        )
        if not path:
            return
        self._new_cover_path = path
        self._cover_cleared = False
        self._show_cover(path)

    def _clear_cover(self) -> None:
        self._new_cover_path = ''
        self._cover_cleared = True
        self._show_cover('')

    def validate(self) -> bool:
        title = self.title_edit.text().strip()
        if not title:
            InfoBar.error(
                '书名不能为空', '请填写书名后再保存。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return False
        cover = self.selected_cover
        if self._new_cover_path:
            try:
                cover = self.library.save_cover_image(self._new_cover_path)
            except (LibraryError, OSError, Exception) as exc:
                InfoBar.error(
                    '封面无效', str(exc),
                    parent=self, position=InfoBarPosition.TOP_RIGHT, duration=5000,
                )
                return False
        elif self._cover_cleared:
            cover = ''
        targets = self.rows if self.scope_check is not None and self.scope_check.isChecked() else [self.book]
        base_fields = {
            'title': title,
            'authors': self.authors_edit.text().strip(),
            'series': self.series_edit.text().strip(),
            'tags': self.tags_edit.text().strip(),
            'publisher': self.publisher_edit.text().strip(),
            'language': self.language_edit.text().strip(),
            'description': self.description_edit.toPlainText().strip(),
            'optimized_path': '',
            'optimized_preset': '',
        }
        try:
            for row in targets:
                row_fields = dict(base_fields)
                if self._new_cover_path or self._cover_cleared:
                    row_fields['cover_path'] = cover
                elif cover and not str(row['cover_path'] or '').strip():
                    row_fields['cover_path'] = cover
                self.library.db.update_local_book(int(row['id']), **row_fields)
        except Exception as exc:
            InfoBar.error(
                '保存失败', str(exc),
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return False
        self.saved_count = len(targets)
        self.result_key = book_group_key(title, base_fields['authors'])
        return True
