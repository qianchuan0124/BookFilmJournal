from __future__ import annotations

from qfluentwidgets import (
    CaptionLabel, InfoBar, InfoBarPosition, MessageBoxBase, SubtitleLabel,
)

from app.db import Database
from app.ui.styles import input_style
from app.ui.zh_text_edit import ChineseTextEdit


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

        self.text_edit = ChineseTextEdit(self)
        input_style(self.text_edit, 'TextEdit')
        if item.get('source_key') == 'apple':
            self.note_edit = ChineseTextEdit(self)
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


class LocalNoteEditDialog(MessageBoxBase):
    """本地手动添加/编辑笔记：摘录和我的笔记至少填写一项。"""

    def __init__(self, db: Database, item: dict = None, parent=None, *,
                 title: str = '', local_book_id: int = 0, asset_id: str = '',
                 record_id: int = 0):
        super().__init__(parent)
        self.db = db
        self.item = dict(item or {})
        self.title = str(title or self.item.get('title') or '')
        self.local_book_id = int(local_book_id or 0)
        self.asset_id = str(asset_id or '')
        self.record_id = int(record_id or 0)
        self.saved_id = int(self.item.get('id') or 0)
        editing = bool(self.saved_id)
        self.widget.setMinimumWidth(620)
        self.yesButton.setText('保存')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(SubtitleLabel(
            '编辑本地笔记' if editing else '添加本地笔记', self))
        hint = CaptionLabel('本地添加的笔记会随云同步备份，但不会写回 Apple Books 或 Kindle。', self)
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)

        self.text_edit = ChineseTextEdit(self)
        input_style(self.text_edit, 'TextEdit')
        self.text_edit.setFixedHeight(140)
        self.text_edit.setPlaceholderText('可选，摘录一段原文')
        self.note_edit = ChineseTextEdit(self)
        input_style(self.note_edit, 'TextEdit')
        self.note_edit.setFixedHeight(130)
        self.note_edit.setPlaceholderText('写下你的笔记或感想')
        self.viewLayout.addWidget(CaptionLabel('摘录 / 原文（可选）', self))
        self.viewLayout.addWidget(self.text_edit)
        self.viewLayout.addWidget(CaptionLabel('我的笔记', self))
        self.viewLayout.addWidget(self.note_edit)
        self.text_edit.setPlainText(str(self.item.get('text') or ''))
        self.note_edit.setPlainText(str(self.item.get('note') or ''))

    def validate(self) -> bool:
        text = self.text_edit.toPlainText().strip()
        note = self.note_edit.toPlainText().strip()
        if not text and not note:
            InfoBar.warning(
                '内容为空', '请至少填写摘录或笔记内容。', parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=3000,
            )
            return False
        if self.saved_id:
            self.db.update_book_annotation(self.saved_id, text, note)
            return True
        self.saved_id = self.db.add_local_book_annotation(
            self.title, text=text, note=note,
            local_book_id=self.local_book_id, asset_id=self.asset_id,
            record_id=self.record_id,
        )
        return bool(self.saved_id)
