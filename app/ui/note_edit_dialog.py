from __future__ import annotations

from qfluentwidgets import (
    CaptionLabel, MessageBoxBase, SubtitleLabel, TextEdit,
)

from app.db import Database
from app.ui.styles import input_style


class NoteEditDialog(MessageBoxBase):
    def __init__(self, db: Database, item: dict, parent=None):
        super().__init__(parent)
        self.db = db
        self.item = item
        self.widget.setMinimumWidth(620)
        self.yesButton.setText('保存')
        self.cancelButton.setText('取消')
        source = 'Apple Books' if item.get('source_key') == 'apple' else 'Kindle'
        self.viewLayout.addWidget(SubtitleLabel(f'编辑 {source} 笔记', self))
        hint = CaptionLabel('保存后只更新本机笔记，不会写回原始阅读器数据库。', self)
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)

        self.text_edit = TextEdit(self)
        input_style(self.text_edit, 'TextEdit')
        if item.get('source_key') == 'apple':
            self.note_edit = TextEdit(self)
            input_style(self.note_edit, 'TextEdit')
            self.text_edit.setFixedHeight(150)
            self.note_edit.setFixedHeight(110)
            self.viewLayout.addWidget(CaptionLabel('划线内容', self))
            self.viewLayout.addWidget(self.text_edit)
            self.viewLayout.addWidget(CaptionLabel('我的笔记', self))
            self.viewLayout.addWidget(self.note_edit)
            self.text_edit.setPlainText(str(item.get('text') or ''))
            self.note_edit.setPlainText(str(item.get('note') or ''))
        else:
            self.note_edit = None
            self.text_edit.setFixedHeight(180)
            self.viewLayout.addWidget(CaptionLabel('笔记内容', self))
            self.viewLayout.addWidget(self.text_edit)
            self.text_edit.setPlainText(str(item.get('text') or ''))

    def validate(self) -> bool:
        if self.item.get('source_key') == 'apple':
            self.db.update_book_annotation(
                int(self.item['id']),
                self.text_edit.toPlainText().strip(),
                self.note_edit.toPlainText().strip() if self.note_edit else '',
            )
        else:
            self.db.update_kindle_clipping(
                int(self.item['id']), self.text_edit.toPlainText().strip(),
            )
        return True
