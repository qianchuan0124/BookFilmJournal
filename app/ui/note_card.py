from __future__ import annotations

import html
from typing import Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QVBoxLayout
from qfluentwidgets import (
    Action, CaptionLabel, FluentIcon, InfoBar, InfoBarPosition, RoundMenu,
    isDarkTheme,
)

from app.ui.formatting import format_note_time


def highlight_html(text: str, query: str, dark: bool) -> str:
    plain = str(text or '')
    query = str(query or '').strip()
    if not query:
        return html.escape(plain).replace('\n', '<br>')
    lower = plain.lower()
    needle = query.lower()
    pieces: list[str] = []
    position = 0
    while True:
        index = lower.find(needle, position)
        if index < 0:
            pieces.append(html.escape(plain[position:]))
            break
        pieces.append(html.escape(plain[position:index]))
        matched = plain[index:index + len(needle)]
        background = '#8a6d1f' if dark else '#ffe58a'
        foreground = '#fff7d6' if dark else '#1f2937'
        pieces.append(
            f'<span style="background:{background};color:{foreground};'
            f'border-radius:2px;">{html.escape(matched)}</span>'
        )
        position = index + len(needle)
    return ''.join(pieces).replace('\n', '<br>')


class NoteTextLabel(QLabel):
    def __init__(self, rich_text: str, raw_text: str,
                 on_search: Optional[Callable[[str], None]] = None,
                 on_edit: Optional[Callable[[dict], None]] = None,
                 on_delete: Optional[Callable[[dict], None]] = None,
                 parent=None, item: Optional[dict] = None):
        super().__init__(parent)
        self._raw_text = str(raw_text or '')
        self._on_search = on_search
        self._on_edit = on_edit
        self._on_delete = on_delete
        self._item = item or {}
        self.setTextFormat(Qt.RichText)
        self.setText(rich_text)

    def contextMenuEvent(self, event) -> None:
        menu = RoundMenu(parent=self)
        selected = self.selectedText().strip()
        if selected:
            copy_selected = Action(FluentIcon.COPY, '复制选中内容', menu)
            copy_selected.triggered.connect(
                lambda _checked=False, value=selected: self._copy(value)
            )
            menu.addAction(copy_selected)
        copy_all = Action(FluentIcon.COPY, '复制整条', menu)
        copy_all.triggered.connect(
            lambda _checked=False, value=self._raw_text: self._copy(value)
        )
        menu.addAction(copy_all)
        if self._on_search is not None:
            query = selected or self._raw_text.strip()
            if query:
                search = Action(FluentIcon.SEARCH, '搜索此内容', menu)
                search.triggered.connect(
                    lambda _checked=False, value=query: self._on_search(value)
                )
                menu.addAction(search)
        if self._on_edit is not None:
            menu.addSeparator()
            edit = Action(FluentIcon.EDIT, '编辑', menu)
            edit.triggered.connect(
                lambda _checked=False, value=self._item: self._on_edit(value)
            )
            menu.addAction(edit)
        if self._on_delete is not None:
            delete = Action(FluentIcon.DELETE, '删除', menu)
            delete.triggered.connect(
                lambda _checked=False, value=self._item: self._on_delete(value)
            )
            menu.addAction(delete)
        menu.exec(event.globalPos())

    def _copy(self, text: str) -> None:
        QApplication.clipboard().setText(text)
        InfoBar.success(
            '已复制', '内容已复制到剪贴板', parent=self.window(),
            position=InfoBarPosition.TOP_RIGHT, duration=1800,
        )


def make_note_card(item: dict, query: str, parent,
                   on_search: Optional[Callable[[str], None]] = None,
                   on_edit: Optional[Callable[[dict], None]] = None,
                   on_delete: Optional[Callable[[dict], None]] = None) -> QFrame:
    dark = isDarkTheme()
    card = QFrame(parent)
    card.setObjectName('noteCard')
    card.setStyleSheet(
        'QFrame#noteCard{background:%s;border:1px solid %s;border-radius:9px;}'
        % ('rgba(255,255,255,0.055)' if dark else '#ffffff',
           'rgba(255,255,255,0.10)' if dark else 'rgba(15,23,42,0.10)')
    )
    box = QVBoxLayout(card)
    box.setContentsMargins(16, 13, 16, 11)
    box.setSpacing(7)
    text = str(item.get('text') or '').strip()
    note = str(item.get('note') or '').strip()
    if text:
        label = NoteTextLabel(
            highlight_html(text, query, dark), text, on_search,
            on_edit, on_delete, card, item,
        )
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setStyleSheet(
            'font-size:15px; color:%s; background:transparent;'
            % ('#e8eaed' if dark else '#1f2937')
        )
        box.addWidget(label)
    if note:
        note_label = NoteTextLabel(
            highlight_html(f'笔记：{note}', query, dark), note, on_search,
            on_edit, on_delete, card, item,
        )
        note_label.setWordWrap(True)
        note_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        note_label.setStyleSheet(
            'font-size:14px; color:%s; background:transparent;'
            % ('#c7cbd2' if dark else '#4b5563')
        )
        box.addWidget(note_label)
    meta = CaptionLabel(
        ' · '.join(part for part in (
            str(item.get('source') or ''), str(item.get('kind') or ''),
            format_note_time(str(item.get('date') or '')),
        ) if part),
        card,
    )
    meta.setTextColor('#8d95a5', '#7f8899')
    box.addWidget(meta)
    return card
