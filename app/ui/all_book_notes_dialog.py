from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractButton, QComboBox, QDialog, QFileDialog, QFrame, QHBoxLayout,
    QScrollArea, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    CaptionLabel, CheckBox, FluentIcon, InfoBar, InfoBarPosition, LineEdit,
    MessageBox, MessageBoxBase, PushButton, StrongBodyLabel,
    TransparentToolButton, isDarkTheme,
)

from app.apple_books import kind_label
from app.db import Database
from app.ui.formatting import display_title, export_markdown_name
from app.ui.elided_label import ElidedTitleLabel
from app.ui.frameless import (
    DragHeader, close_button as make_close_button, header_style, make_frameless,
)
from app.ui.note_card import make_note_card
from app.ui.note_edit_dialog import LocalNoteEditDialog, NoteEditDialog
from app.ui.styles import apply_dialog_theme, search_edit_style


class _ClickableHeader(QFrame):
    clicked = Signal()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            child = self.childAt(event.position().toPoint())
            while child is not None and child is not self:
                if isinstance(child, QAbstractButton):
                    return
                child = child.parentWidget()
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class BindAnnotationDialog(MessageBoxBase):
    def __init__(self, db: Database, asset_title: str, parent=None):
        super().__init__(parent)
        self.db = db
        self.record_id = 0
        self.local_book_id = 0
        self.widget.setMinimumWidth(560)
        self.yesButton.setText('绑定')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(StrongBodyLabel('绑定图书笔记', self))
        hint = CaptionLabel(
            f'把「{asset_title or "这本书"}」的笔记绑定到一条本地书或读书记录。',
            self,
        )
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)
        self.combo = QComboBox(self)
        self._options: dict[int, tuple[int, int]] = {}
        local_record_ids = set()
        for book in db.list_local_books(limit=10000):
            record_id = int(book['record_id'] or 0)
            local_id = int(book['id'])
            if record_id:
                local_record_ids.add(record_id)
            self._options[self.combo.count()] = (record_id, local_id)
            self.combo.addItem(
                f"{book['title'] or '未命名'} · {book['authors'] or '未知作者'}（本地书）"
            )
        for record in db.list_all_records('book'):
            record_id = int(record['id'])
            if record_id in local_record_ids:
                continue
            self._options[self.combo.count()] = (record_id, 0)
            self.combo.addItem(f"{record['title'] or '未命名'}（读书记录）")
        if self.combo.count() == 0:
            self.combo.addItem('没有可绑定的本地书或读书记录')
            self.combo.setEnabled(False)
            self.yesButton.setEnabled(False)
        self.viewLayout.addWidget(self.combo)

    def validate(self) -> bool:
        if self.combo.currentIndex() not in self._options:
            return False
        self.record_id, self.local_book_id = self._options[self.combo.currentIndex()]
        return True


class AllBookNotesDialog(QDialog):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        make_frameless(self)
        self.db = db
        self.assets: list[dict] = []
        self._expanded: dict[str, bool] = {}
        self._groups: list[tuple[str, QWidget, TransparentToolButton]] = []
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.refresh)
        self.setWindowTitle('全部图书笔记')
        self.resize(860, 720)
        self.setMinimumSize(620, 460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)
        self.header = DragHeader(self, self)
        self.header.setStyleSheet(header_style())
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 8)
        header.setSpacing(8)
        title_label = StrongBodyLabel('全部图书笔记', self.header)
        title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        header.addWidget(title_label)
        self.count_label = CaptionLabel('', self.header)
        self.count_label.setTextColor('#5f6b7a', '#8d95a5')
        self.count_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        header.addWidget(self.count_label)
        header.addStretch(1)
        self.expand_button = PushButton('全部展开', self.header)
        self.expand_button.clicked.connect(lambda: self._set_all(True))
        header.addWidget(self.expand_button)
        self.collapse_button = PushButton('全部收起', self.header)
        self.collapse_button.clicked.connect(lambda: self._set_all(False))
        header.addWidget(self.collapse_button)
        header.addWidget(make_close_button(self.header, self))
        layout.addWidget(self.header)
        hint = CaptionLabel('按书折叠；展开一组的标题即可阅读这本书的全部划线。', self)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        layout.addWidget(hint)

        search_row = QHBoxLayout()
        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText('搜索书名、作者或笔记内容')
        self.search_edit.setClearButtonEnabled(True)
        search_edit_style(self.search_edit)
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start(200))
        search_row.addWidget(self.search_edit, 1)
        self.unbound_check = CheckBox('只看未绑定', self)
        self.unbound_check.stateChanged.connect(self.refresh)
        search_row.addWidget(self.unbound_check)
        layout.addLayout(search_row)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setStyleSheet(
            'QScrollArea{background:transparent;border:none;}'
            'QScrollArea > QWidget > QWidget{background:transparent;}'
        )
        self.scroll.viewport().setStyleSheet('background:transparent;')
        self._apply_scrollbar_theme()
        self.holder = QWidget()
        self.holder.setStyleSheet('background:transparent;')
        self.groups_layout = QVBoxLayout(self.holder)
        self.groups_layout.setContentsMargins(2, 2, 16, 4)
        self.groups_layout.setSpacing(12)
        self.groups_layout.addStretch(1)
        self.scroll.setWidget(self.holder)
        layout.addWidget(self.scroll, 1)

        self.empty_state = QWidget(self)
        empty_layout = QVBoxLayout(self.empty_state)
        empty_layout.setContentsMargins(24, 24, 24, 24)
        empty_layout.setSpacing(8)
        empty_layout.addStretch(1)
        self.empty_title = StrongBodyLabel('还没有图书笔记', self.empty_state)
        self.empty_title.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(self.empty_title)
        self.empty_hint = CaptionLabel(
            '在本地书库的「更多」里导入 Apple Books 笔记。',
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
        self.export_button = PushButton(FluentIcon.SAVE, '导出当前列表', self)
        self.export_button.clicked.connect(self._export)
        bottom.addWidget(self.export_button)
        bottom.addStretch(1)
        close_button = PushButton('关闭', self)
        close_button.clicked.connect(self.accept)
        bottom.addWidget(close_button)
        layout.addLayout(bottom)
        apply_dialog_theme(self)
        self.refresh()

    def _apply_scrollbar_theme(self) -> None:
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

    def refresh(self, *_args) -> None:
        query = self.search_edit.text().strip().lower()
        assets = self.db.list_annotation_assets(only_unbound=self.unbound_check.isChecked())
        visible: list[dict] = []
        for asset in assets:
            asset_id = str(asset['asset_id'] or '')
            title = str(asset['title'] or '') or (
                '未关联书籍' if not asset_id else '未命名'
            )
            authors = str(asset['authors'] or '')
            notes = self.db.list_book_annotations(
                asset_id=asset_id, only_text=True, empty_asset=not asset_id,
                limit=100000,
            )
            items = []
            for row in notes:
                text = str(row['selected_text'] or '').strip()
                note = str(row['note'] or '').strip()
                if not text and not note:
                    continue
                is_local = str(row['source'] or '') == 'local'
                items.append({
                    'id': int(row['id']),
                    'source_key': 'local' if is_local else 'apple',
                    'source': '本地' if is_local else 'Apple Books',
                    'kind': '' if is_local else kind_label(str(row['kind'] or '')),
                    'text': text,
                    'note': note,
                    'date': str(row['created_at'] or ''),
                })
            title_match = query and (query in title.lower() or query in authors.lower())
            if query and not title_match:
                items = [
                    item for item in items
                    if query in item['text'].lower() or query in item['note'].lower()
                ]
            if not items:
                continue
            visible.append({
                'asset_id': asset_id,
                'title': title,
                'authors': authors,
                'notes': items,
                'bound': bool(asset['record_bound'] or asset['local_bound']),
            })
        self.assets = visible
        total_notes = sum(len(asset['notes']) for asset in visible)
        self.count_label.setText(f'共 {len(visible)} 本 · {total_notes} 条')
        self.empty_state.setVisible(not visible)
        self.scroll.setVisible(bool(visible))
        has_any = bool(assets) or bool(
            self.db.list_annotation_assets() if self.unbound_check.isChecked() else []
        )
        if has_any:
            self.empty_title.setText('没有匹配的笔记')
            self.empty_hint.setText('换个关键词试试，或清空搜索查看全部笔记。')
        else:
            self.empty_title.setText('还没有图书笔记')
            self.empty_hint.setText('在本地书库的「更多」里导入 Apple Books 笔记。')
        self.export_button.setEnabled(bool(visible))
        self.expand_button.setEnabled(bool(visible))
        self.collapse_button.setEnabled(bool(visible))
        while self.groups_layout.count() > 1:
            item = self.groups_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._groups = []
        for asset in visible:
            self.groups_layout.insertWidget(
                self.groups_layout.count() - 1, self._group(asset, query),
            )

    def _group(self, asset: dict, query: str) -> QWidget:
        wrap = QWidget(self.holder)
        layout = QVBoxLayout(wrap)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        dark = isDarkTheme()
        header = _ClickableHeader(wrap)
        header.setObjectName('noteGroupHeader')
        header.setCursor(Qt.PointingHandCursor)
        header.setStyleSheet(
            'QFrame#noteGroupHeader{background:%s;border-radius:8px;}'
            % ('rgba(255,255,255,0.045)' if dark else '#f4f7fb')
        )
        row = QHBoxLayout(header)
        row.setContentsMargins(10, 8, 10, 8)
        row.setSpacing(8)
        toggle = TransparentToolButton(FluentIcon.CHEVRON_RIGHT_MED, header)
        toggle.setFixedSize(22, 22)
        toggle.setIconSize(QSize(14, 14))
        toggle.setToolTip('展开')
        row.addWidget(toggle, 0, Qt.AlignVCenter)
        title = ElidedTitleLabel(asset['title'], header)
        title.setToolTip(asset['title'])
        title.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        row.addWidget(title, 1, Qt.AlignVCenter)
        count = CaptionLabel(f"{len(asset['notes'])} 条", header)
        count.setTextColor('#5f6b7a', '#8d95a5')
        count.setAlignment(Qt.AlignVCenter)
        row.addWidget(count, 0, Qt.AlignVCenter)
        status = CaptionLabel('已绑定' if asset['bound'] else '未绑定', header)
        status.setTextColor('#4f7d3a' if asset['bound'] else '#b4661f',
                             '#8fd18a' if asset['bound'] else '#e5b45f')
        status.setAlignment(Qt.AlignVCenter)
        row.addWidget(status, 0, Qt.AlignVCenter)
        bind = TransparentToolButton(FluentIcon.LINK, header)
        bind.setFixedSize(26, 26)
        bind.setIconSize(QSize(14, 14))
        if asset['asset_id']:
            bind.setToolTip('改绑' if asset['bound'] else '绑定到本地书或读书记录')
        else:
            bind.setEnabled(False)
            bind.setToolTip('缺少 asset ID，无法绑定')
        bind.clicked.connect(lambda _checked=False, current=asset: self._bind(current))
        row.addWidget(bind, 0, Qt.AlignVCenter)
        layout.addWidget(header)

        body = QWidget(wrap)
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(18, 0, 0, 0)
        body_layout.setSpacing(9)
        for note in asset['notes']:
            body_layout.addWidget(make_note_card(
                note, query, body, self._search_from_note,
                self._edit_note, self._delete_note,
            ))
        body_layout.addStretch(1)
        layout.addWidget(body)
        expanded = True if query else self._expanded.get(asset['asset_id'], False)
        body.setVisible(expanded)
        toggle.setIcon(FluentIcon.CHEVRON_DOWN_MED if expanded else FluentIcon.CHEVRON_RIGHT_MED)
        toggle.setToolTip('收起' if expanded else '展开')
        toggle.clicked.connect(
            lambda _checked=False, key=asset['asset_id'], target=body, button=toggle:
            self._toggle(key, target, button)
        )
        header.clicked.connect(
            lambda key=asset['asset_id'], target=body, button=toggle:
            self._toggle(key, target, button)
        )
        self._groups.append((asset['asset_id'], body, toggle))
        return wrap

    def _edit_note(self, item: dict) -> None:
        if not item.get('id'):
            return
        if item.get('source_key') == 'local':
            dialog = LocalNoteEditDialog(self.db, item=item, parent=self)
        else:
            dialog = NoteEditDialog(self.db, item, self)
        try:
            if dialog.exec():
                self.refresh()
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
        self.db.delete_book_annotation(int(item['id']))
        self.refresh()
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

    def _toggle(self, asset_id: str, body: QWidget, toggle: TransparentToolButton) -> None:
        expanded = not body.isVisible()
        body.setVisible(expanded)
        self._expanded[asset_id] = expanded
        toggle.setIcon(FluentIcon.CHEVRON_DOWN_MED if expanded else FluentIcon.CHEVRON_RIGHT_MED)
        toggle.setToolTip('收起' if expanded else '展开')

    def _set_all(self, expanded: bool) -> None:
        for asset_id, body, toggle in self._groups:
            body.setVisible(expanded)
            self._expanded[asset_id] = expanded
            toggle.setIcon(
                FluentIcon.CHEVRON_DOWN_MED if expanded else FluentIcon.CHEVRON_RIGHT_MED
            )
            toggle.setToolTip('收起' if expanded else '展开')

    def _bind(self, asset: dict) -> None:
        dialog = BindAnnotationDialog(self.db, asset['title'], self)
        try:
            if not dialog.exec():
                return
            count = self.db.bind_annotation_asset(
                asset['asset_id'], dialog.record_id, dialog.local_book_id,
            )
        finally:
            dialog.deleteLater()
        self.refresh()
        InfoBar.success(
            '绑定完成', f'已更新 {count} 条笔记。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=4000,
        )

    def _export(self) -> None:
        if not self.assets:
            return
        single_title = ''
        if len(self.assets) == 1:
            single_title = str(self.assets[0].get('title') or '').strip()
            single_title = display_title(single_title)
        path, _ = QFileDialog.getSaveFileName(
            self, '导出图书笔记',
            export_markdown_name(single_title, 'book-notes'),
            'Markdown (*.md)',
        )
        if not path:
            return
        heading = f'# {single_title} 笔记' if single_title else '# 图书笔记'
        lines = [heading, '', f'导出时间：{datetime.now().strftime("%Y-%m-%d %H:%M")}', '']
        for asset in self.assets:
            asset_heading = str(asset.get('title') or '').strip() or '未命名'
            lines.extend([f'## {asset_heading}', ''])
            for note in asset['notes']:
                text = str(note.get('text') or '').strip()
                note_text = str(note.get('note') or '').strip()
                if text:
                    lines.extend([f'> {line}' for line in text.splitlines()] + [''])
                if note_text:
                    lines.extend([f'**笔记：** {note_text}', ''])
            lines.append('')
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
            '导出完成', f'已导出 {len(self.assets)} 本书的笔记。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=3000,
        )
