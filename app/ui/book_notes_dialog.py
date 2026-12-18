from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFrame, QHBoxLayout, QScrollArea,
    QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    CaptionLabel, FluentIcon, InfoBar, InfoBarPosition, LineEdit, MessageBox,
    PushButton, StrongBodyLabel, isDarkTheme,
)

from app.book_notes import load_book_notes
from app.db import Database
from app.ui.frameless import (
    DragHeader, close_button as make_close_button, header_style, make_frameless,
)
from app.ui.formatting import display_title, export_markdown_name, format_note_time
from app.ui.note_card import make_note_card
from app.ui.note_edit_dialog import LocalNoteEditDialog, NoteEditDialog
from app.ui.styles import apply_dialog_theme, search_edit_style


class BookNotesDialog(QDialog):
    def __init__(self, db: Database, local_book_id: int = 0, title: str = '',
                 parent=None, asset_id: str = '', record_id: int = 0):
        super().__init__(parent)
        make_frameless(self)
        self.db = db
        self.record_id = int(record_id or 0)
        self.local_book_id = int(local_book_id or 0)
        if not self.local_book_id and self.record_id:
            local_book = db.get_local_book_by_record_id(self.record_id)
            if local_book is not None:
                self.local_book_id = int(local_book['id'])
        self.title = str(title or '')
        self.asset_id = str(asset_id or '')
        self.items = load_book_notes(db, self.local_book_id, self.title, self.asset_id)
        self.visible_items: list[dict] = []
        self.setWindowTitle('笔记')
        self.resize(820, 680)
        self.setMinimumSize(560, 440)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        self.header = DragHeader(self, self)
        self.header.setStyleSheet(header_style())
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 8)
        header.setSpacing(8)
        title_label = StrongBodyLabel('笔记', self.header)
        title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        header.addWidget(title_label)
        self.count_label = CaptionLabel('', self.header)
        self.count_label.setTextColor('#5f6b7a', '#8d95a5')
        self.count_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        header.addWidget(self.count_label)
        header.addStretch(1)
        header.addWidget(make_close_button(self.header, self))
        layout.addWidget(self.header)

        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText('搜索笔记内容')
        self.search_edit.setClearButtonEnabled(True)
        search_edit_style(self.search_edit)
        self.search_edit.textChanged.connect(self.refresh)
        layout.addWidget(self.search_edit)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.scroll.setStyleSheet(
            'QScrollArea{background:transparent;border:none;}'
            'QScrollArea > QWidget > QWidget{background:transparent;}'
        )
        self.scroll.viewport().setStyleSheet('background:transparent;')
        dark = isDarkTheme()
        self.scroll.verticalScrollBar().setStyleSheet(
            'QScrollBar:vertical{background:transparent;width:10px;margin:3px 2px 3px 0;}'
            'QScrollBar::handle:vertical{background:%s;min-height:42px;border-radius:4px;}'
            'QScrollBar::handle:vertical:hover{background:%s;}'
            'QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}'
            'QScrollBar::add-page:vertical,QScrollBar::sub-page:vertical{background:transparent;}'
            % ('rgba(255,255,255,0.26)' if dark else 'rgba(15,23,42,0.22)',
               'rgba(255,255,255,0.42)' if dark else 'rgba(15,23,42,0.38)')
        )
        self.holder = QWidget()
        self.holder.setStyleSheet('background:transparent;')
        self.notes_layout = QVBoxLayout(self.holder)
        self.notes_layout.setContentsMargins(2, 2, 16, 4)
        self.notes_layout.setSpacing(12)
        self.notes_layout.addStretch(1)
        self.scroll.setWidget(self.holder)
        layout.addWidget(self.scroll, 1)

        self.empty_state = QWidget(self)
        empty_layout = QVBoxLayout(self.empty_state)
        empty_layout.setContentsMargins(24, 24, 24, 24)
        empty_layout.setSpacing(8)
        empty_layout.addStretch(1)
        self.empty_title = StrongBodyLabel('还没有笔记', self.empty_state)
        self.empty_title.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(self.empty_title)
        self.empty_hint = CaptionLabel(
            '在本地书库的「更多」里导入 Apple Books 笔记，'
            '或在 Kindle 中导入 My Clippings。',
            self.empty_state,
        )
        self.empty_hint.setWordWrap(True)
        self.empty_hint.setAlignment(Qt.AlignCenter)
        self.empty_hint.setFixedWidth(420)
        self.empty_hint.setMinimumHeight(52)
        self.empty_hint.setTextColor('#6f7887', '#8d95a5')
        empty_layout.addWidget(self.empty_hint, 0, Qt.AlignHCenter)
        empty_layout.addStretch(1)
        layout.addWidget(self.empty_state, 1)

        bottom = QHBoxLayout()
        self.add_button = PushButton(FluentIcon.ADD, '添加笔记', self)
        self.add_button.setToolTip('手动添加一条本地笔记')
        self.add_button.clicked.connect(self._add_note)
        bottom.addWidget(self.add_button)
        self.export_button = PushButton(FluentIcon.SAVE, '导出 Markdown', self)
        self.export_button.clicked.connect(self._export)
        bottom.addWidget(self.export_button)
        bottom.addStretch(1)
        close_button = PushButton('关闭', self)
        close_button.clicked.connect(self.accept)
        bottom.addWidget(close_button)
        layout.addLayout(bottom)
        apply_dialog_theme(self)
        # 固定预留滚动条宽度（820 - 40 - 10 = 770），避免首帧出现后滚动条弹出把卡片从 780 挤到 770 引起闪动。
        layout.activate()
        target_w = max(770, self.scroll.viewport().width())
        self.scroll.viewport().resize(target_w, 516)
        self.holder.resize(target_w, 516)
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if self.layout() is not None:
            self.layout().activate()
        self.notes_layout.activate()

    def refresh(self, *_args) -> None:
        query = self.search_edit.text().strip().lower()
        self.visible_items = [
            item for item in self.items
            if not query or query in item['text'].lower() or query in item['note'].lower()
        ]
        self.count_label.setText(f'共 {len(self.visible_items)} 条')
        has_items = bool(self.items)
        self.search_edit.setVisible(has_items)
        self.empty_state.setVisible(not self.visible_items)
        self.scroll.setVisible(bool(self.visible_items))
        if has_items:
            self.empty_title.setText('没有匹配的笔记')
            self.empty_hint.setText('换个关键词试试，或清空搜索查看全部笔记。')
        else:
            self.empty_title.setText('还没有笔记')
            self.empty_hint.setText(
                '点击下方「添加笔记」手动记录，或在本地书库的「更多」里'
                '导入 Apple Books / Kindle 笔记。'
            )
        self.add_button.setEnabled(self._can_add_note())
        self.export_button.setEnabled(bool(self.visible_items))
        self.holder.setUpdatesEnabled(False)
        try:
            while self.notes_layout.count() > 1:
                item = self.notes_layout.takeAt(0)
                widget = item.widget()
                if widget is not None:
                    widget.deleteLater()
            for item in self.visible_items:
                self.notes_layout.insertWidget(
                    self.notes_layout.count() - 1, make_note_card(
                        item, query, self.holder, self._search_from_note,
                        self._edit_note, self._delete_note,
                    ),
                )
        finally:
            self.holder.setUpdatesEnabled(True)

    def _can_add_note(self) -> bool:
        return bool(self.title.strip() or self.local_book_id or self.asset_id or self.record_id)

    def _reload(self) -> None:
        self.items = load_book_notes(self.db, self.local_book_id, self.title, self.asset_id)
        self.refresh()

    def _add_note(self) -> None:
        if not self._can_add_note():
            return
        dialog = LocalNoteEditDialog(
            self.db, parent=self, title=self.title,
            local_book_id=self.local_book_id, asset_id=self.asset_id,
            record_id=self.record_id,
        )
        try:
            if dialog.exec():
                self._reload()
                InfoBar.success(
                    '已添加', '本地笔记已保存。', parent=self,
                    position=InfoBarPosition.TOP_RIGHT, duration=2500,
                )
        finally:
            dialog.deleteLater()

    def _edit_note(self, item: dict) -> None:
        if not item.get('id'):
            return
        if item.get('source_key') == 'local':
            dialog = LocalNoteEditDialog(self.db, item=item, parent=self)
        else:
            dialog = NoteEditDialog(self.db, item, self)
        try:
            if dialog.exec():
                self._reload()
        finally:
            dialog.deleteLater()

    def _delete_note(self, item: dict) -> None:
        if not item.get('id'):
            return
        box = MessageBox(
            '删除笔记', '确定删除这条笔记吗？删除后不会写回原始阅读器。', self,
        )
        box.yesButton.setText('删除')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        if item.get('source_key') in ('apple', 'local'):
            self.db.delete_book_annotation(int(item['id']))
        else:
            self.db.delete_kindle_clipping(int(item['id']))
        self._reload()
        InfoBar.success(
            '已删除', '笔记已从本机删除。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=2500,
        )

    def _search_from_note(self, text: str) -> None:
        value = ' '.join(str(text or '').split())
        if not value:
            return
        self.search_edit.setText(value)
        self.search_edit.setFocus()

    def _export(self) -> None:
        if not self.visible_items:
            return
        book_title = display_title(self.title or '').strip()
        path, _ = QFileDialog.getSaveFileName(
            self, '导出笔记', export_markdown_name(book_title, 'book-notes'),
            'Markdown (*.md)',
        )
        if not path:
            return
        heading = f'# {book_title} 笔记' if book_title else '# 笔记'
        lines = [heading, '', f'导出时间：{datetime.now().strftime("%Y-%m-%d %H:%M")}', '']
        for item in self.visible_items:
            text = str(item.get('text') or '').strip()
            note = str(item.get('note') or '').strip()
            if text:
                lines.extend([f'> {line}' for line in text.splitlines()] + [''])
            if note:
                lines.extend([f'**笔记：** {note}', ''])
            meta = ' · '.join(part for part in (
                str(item.get('source') or ''), str(item.get('kind') or ''),
                format_note_time(str(item.get('date') or '')),
            ) if part)
            if meta:
                lines.extend([f'*{meta}*', ''])
        try:
            with open(path, 'w', encoding='utf-8') as stream:
                stream.write('\n'.join(lines).rstrip() + '\n')
        except OSError as exc:
            InfoBar.error(
                '导出失败', str(exc), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return
        InfoBar.success(
            '导出完成', f'已导出 {len(self.visible_items)} 条笔记。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=3000,
        )
