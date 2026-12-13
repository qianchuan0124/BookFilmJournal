from __future__ import annotations

from collections import OrderedDict
from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QMainWindow,
    QScrollArea, QVBoxLayout, QWidget,
)
from qfluentwidgets import (
    CaptionLabel, InfoBar, InfoBarPosition, PrimaryPushButton, PushButton,
    StrongBodyLabel, isDarkTheme,
)

from app.db import Database
from app.ui.frameless import (
    DragHeader, close_button as make_close_button, header_style, make_frameless,
)
from app.ui.styles import apply_dialog_theme


def _format_time(value) -> str:
    text = str(value or '').strip()
    if not text:
        return ''
    try:
        return datetime.fromisoformat(text).strftime('%Y-%m-%d %H:%M')
    except ValueError:
        return text


def _text(value: str) -> str:
    return str(value or '').strip()


class _VersionBlock(QFrame):
    def __init__(self, label: str, text: str, note: str, on_click, parent=None):
        super().__init__(parent)
        self.on_click = on_click
        self.selected = False
        self.setObjectName('versionBlock')
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip('点击选中此版本')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(4)
        self.heading = CaptionLabel(label, self)
        self.heading.setTextColor('#5f6b7a', '#98a2b3')
        layout.addWidget(self.heading)
        body = _text(text)
        if body:
            value = QLabel(body, self)
            value.setWordWrap(True)
            value.setTextInteractionFlags(Qt.NoTextInteraction)
            value.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            value.setStyleSheet(
                'color:%s;font-size:13px;line-height:1.45;background:transparent;'
                % ('#e8eaed' if isDarkTheme() else '#1f2937')
            )
            layout.addWidget(value)
        if _text(note):
            note_label = QLabel(f'笔记：{_text(note)}', self)
            note_label.setWordWrap(True)
            note_label.setTextInteractionFlags(Qt.NoTextInteraction)
            note_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            note_label.setStyleSheet(
                'color:%s;font-size:12px;line-height:1.45;background:transparent;'
                % ('#b8c0cc' if isDarkTheme() else '#5f6b7a')
            )
            layout.addWidget(note_label)
        if not body and not _text(note):
            empty = QLabel('（空）', self)
            empty.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            empty.setStyleSheet('color:#8d95a5;font-size:13px;background:transparent;')
            layout.addWidget(empty)
        self._apply_style()

    def _apply_style(self) -> None:
        dark = isDarkTheme()
        if self.selected:
            background = '#243247' if dark else '#eaf2ff'
            border = '#4f8ef7'
        else:
            background = 'rgba(255,255,255,0.045)' if dark else '#f7f9fc'
            border = 'rgba(255,255,255,0.10)' if dark else 'rgba(15,23,42,0.08)'
        self.setStyleSheet(
            'QFrame#versionBlock{background:%s;border:2px solid %s;border-radius:8px;}'
            % (background, border)
        )

    def set_selected(self, selected: bool) -> None:
        self.selected = bool(selected)
        self._apply_style()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self.on_click()
        super().mouseReleaseEvent(event)


class _ConflictCard(QFrame):
    def __init__(self, dialog: 'AnnotationConflictsDialog', row, parent=None):
        super().__init__(parent)
        self.dialog = dialog
        self.row = row
        self.conflict_id = int(row['id'])
        self.choice = dialog.selections.get(self.conflict_id, '')
        dark = isDarkTheme()
        self.setObjectName('conflictCard')
        self.setStyleSheet(
            'QFrame#conflictCard{background:%s;border:1px solid %s;border-radius:10px;}'
            % ('#2a2a2a' if dark else '#ffffff',
               'rgba(255,255,255,0.08)' if dark else 'rgba(15,23,42,0.10)')
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = CaptionLabel(f"冲突 #{row['id']}", self)
        title.setTextColor('#8d95a5', '#98a2b3')
        head.addWidget(title)
        self.state_label = CaptionLabel('未选择', self)
        self.state_label.setTextColor('#8d95a5', '#98a2b3')
        head.addWidget(self.state_label)
        head.addStretch(1)
        when = CaptionLabel(_format_time(row['detected_at']), self)
        when.setTextColor('#8d95a5', '#98a2b3')
        head.addWidget(when)
        layout.addLayout(head)

        versions = QHBoxLayout()
        versions.setSpacing(10)
        self.local_block = _VersionBlock(
            '本机版本', row['local_text'], row['local_note'],
            lambda: self.dialog._choose(self.conflict_id, 'local'), self,
        )
        self.remote_block = _VersionBlock(
            '远端版本', row['incoming_text'], row['incoming_note'],
            lambda: self.dialog._choose(self.conflict_id, 'remote'), self,
        )
        versions.addWidget(self.local_block, 1)
        versions.addWidget(self.remote_block, 1)
        layout.addLayout(versions)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)
        self.local_button = PushButton('保留本机', self)
        self.local_button.clicked.connect(
            lambda: self.dialog._choose(self.conflict_id, 'local')
        )
        actions.addWidget(self.local_button)
        self.remote_button = PushButton('采用远端', self)
        self.remote_button.clicked.connect(
            lambda: self.dialog._choose(self.conflict_id, 'remote')
        )
        actions.addWidget(self.remote_button)
        self.both_button = PushButton('两个都保留', self)
        self.both_button.clicked.connect(
            lambda: self.dialog._choose(self.conflict_id, 'both')
        )
        actions.addWidget(self.both_button)
        layout.addLayout(actions)
        self._update_selection()

    def _update_selection(self) -> None:
        self.local_block.set_selected(self.choice in ('local', 'both'))
        self.remote_block.set_selected(self.choice in ('remote', 'both'))
        if self.choice == 'local':
            self.state_label.setText('已选本机')
        elif self.choice == 'remote':
            self.state_label.setText('已选远端')
        elif self.choice == 'both':
            self.state_label.setText('已选两个都保留')
        else:
            self.state_label.setText('未选择')

    def set_choice(self, choice: str) -> None:
        self.choice = choice
        self._update_selection()


class AnnotationConflictsDialog(QDialog):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        make_frameless(self)
        self.db = db
        self.rows = []
        self.selections: dict[int, str] = {}
        self.cards: dict[int, _ConflictCard] = {}
        self.setWindowTitle('笔记版本冲突')
        self.resize(920, 680)
        self.setMinimumSize(620, 440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(10)

        self.header = DragHeader(self, self)
        self.header.setStyleSheet(header_style())
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 8)
        header.setSpacing(8)
        title_label = StrongBodyLabel('笔记版本冲突', self.header)
        title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        header.addWidget(title_label)
        self.count_label = CaptionLabel('', self.header)
        self.count_label.setTextColor('#5f6b7a', '#8d95a5')
        self.count_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        header.addWidget(self.count_label)
        header.addStretch(1)
        self.all_local_button = PushButton('全部用本地', self.header)
        self.all_local_button.clicked.connect(lambda: self._select_all('local'))
        header.addWidget(self.all_local_button)
        self.all_remote_button = PushButton('全部用远端', self.header)
        self.all_remote_button.clicked.connect(lambda: self._select_all('remote'))
        header.addWidget(self.all_remote_button)
        header.addWidget(make_close_button(self.header, self))
        layout.addWidget(self.header)

        hint = CaptionLabel(
            '按书名分组；点击本机或远端内容选中，底部统一应用。'
            '未选择的内容保持主库当前版本。',
            self,
        )
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        layout.addWidget(hint)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.scroll.setStyleSheet('QScrollArea{background:transparent;border:none;}')
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 固定显示垂直滚动条，避免首次布局时滚动条出现/消失导致整页宽度和文字重排。
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.scroll.verticalScrollBar().setSingleStep(48)
        self.scroll.verticalScrollBar().rangeChanged.connect(
            self._on_scrollbar_range
        )
        self.scroll.verticalScrollBar().setStyleSheet(self._scrollbar_style(False))
        self.body = QWidget()
        self.body.setStyleSheet('background:transparent;')
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 2, 4, 2)
        self.body_layout.setSpacing(12)
        self.scroll.setWidget(self.body)
        layout.addWidget(self.scroll, 1)

        bottom = QHBoxLayout()
        self.selected_label = CaptionLabel('', self)
        self.selected_label.setTextColor('#5f6b7a', '#8d95a5')
        bottom.addWidget(self.selected_label)
        bottom.addStretch(1)
        close_button = PushButton('关闭', self)
        close_button.clicked.connect(self.accept)
        bottom.addWidget(close_button)
        self.apply_button = PrimaryPushButton('应用', self)
        self.apply_button.clicked.connect(self._apply)
        bottom.addWidget(self.apply_button)
        layout.addLayout(bottom)
        apply_dialog_theme(self)
        self.refresh()

    def _on_scrollbar_range(self, _minimum: int, maximum: int) -> None:
        has_scroll = maximum > 0
        if getattr(self, '_scrollbar_has_scroll', None) == has_scroll:
            return
        self._scrollbar_has_scroll = has_scroll
        self.scroll.verticalScrollBar().setStyleSheet(
            self._scrollbar_style(has_scroll)
        )

    def _sync_scrollbar_style(self) -> None:
        try:
            maximum = self.scroll.verticalScrollBar().maximum()
        except RuntimeError:
            return
        self._on_scrollbar_range(0, maximum)

    def _scrollbar_style(self, has_scroll: bool = True) -> str:
        dark = isDarkTheme()
        handle = (
            ('rgba(255,255,255,0.24)' if dark else 'rgba(15,23,42,0.22)')
            if has_scroll else 'transparent'
        )
        hover = (
            ('rgba(255,255,255,0.38)' if dark else 'rgba(15,23,42,0.36)')
            if has_scroll else 'transparent'
        )
        min_height = '36px' if has_scroll else '0px'
        return f'''
            QScrollBar:vertical {{
                background: transparent;
                width: 10px;
                margin: 2px 1px 2px 2px;
            }}
            QScrollBar::handle:vertical {{
                background: {handle};
                min-height: {min_height};
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {hover};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0;
                background: transparent;
                border: none;
            }}
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
        '''

    def _clear(self) -> None:
        while self.body_layout.count():
            item = self.body_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def refresh(self) -> None:
        self.setUpdatesEnabled(False)
        try:
            self._refresh_rows()
        finally:
            self.setUpdatesEnabled(True)
            self.update()

    def _refresh_rows(self) -> None:
        self.rows = self.db.list_book_annotation_conflicts()
        ids = {int(row['id']) for row in self.rows}
        self.selections = {
            key: value for key, value in self.selections.items() if key in ids
        }
        self.cards.clear()
        self.count_label.setText(
            f'共 {self.db.count_book_annotation_conflicts()} 条'
        )
        self._clear()
        if not self.rows:
            empty = QLabel('没有待处理的笔记冲突。', self.body)
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet('color:#8d95a5;font-size:13px;')
            self.body_layout.addStretch(1)
            self.body_layout.addWidget(empty)
            self.body_layout.addStretch(1)
            self._update_bottom()
            QTimer.singleShot(0, self._sync_scrollbar_style)
            return

        groups: OrderedDict[str, list] = OrderedDict()
        for row in self.rows:
            groups.setdefault(_text(row['title']) or '未命名', []).append(row)
        for title, rows in groups.items():
            group = QWidget(self.body)
            group_layout = QVBoxLayout(group)
            group_layout.setContentsMargins(0, 0, 0, 0)
            group_layout.setSpacing(7)
            head = QHBoxLayout()
            head.setSpacing(8)
            title_label = StrongBodyLabel(title, group)
            title_label.setWordWrap(True)
            head.addWidget(title_label, 1)
            count = CaptionLabel(f'{len(rows)} 条冲突', group)
            count.setTextColor('#5f6b7a', '#8d95a5')
            head.addWidget(count, 0, Qt.AlignTop)
            group_layout.addLayout(head)
            for row in rows:
                card = _ConflictCard(self, row, group)
                self.cards[int(row['id'])] = card
                group_layout.addWidget(card)
            self.body_layout.addWidget(group)
        self.body_layout.addStretch(1)
        self._update_bottom()
        QTimer.singleShot(0, self._sync_scrollbar_style)

    def _choose(self, conflict_id: int, choice: str) -> None:
        if choice not in ('local', 'remote', 'both'):
            return
        self.selections[conflict_id] = choice
        card = self.cards.get(conflict_id)
        if card is not None:
            card.set_choice(choice)
        self._update_bottom()

    def _select_all(self, choice: str) -> None:
        for row in self.rows:
            conflict_id = int(row['id'])
            self.selections[conflict_id] = choice
            card = self.cards.get(conflict_id)
            if card is not None:
                card.set_choice(choice)
        self._update_bottom()

    def _update_bottom(self) -> None:
        selected = len(self.selections)
        total = len(self.rows)
        self.selected_label.setText(
            f'已选择 {selected} / {total} 条' if total else ''
        )
        self.apply_button.setEnabled(selected > 0)
        self.all_local_button.setEnabled(total > 0)
        self.all_remote_button.setEnabled(total > 0)

    def _owner_window(self):
        parent = self.parent()
        while parent is not None:
            if isinstance(parent, QMainWindow):
                return parent
            parent = parent.parent()
        return None

    def _refresh_owner_conflict_state(self) -> None:
        owner = self._owner_window()
        if owner is not None and hasattr(owner, 'refresh_conflict_state'):
            owner.refresh_conflict_state()

    def _apply(self) -> None:
        if not self.selections:
            return
        # 同一条笔记可能有链式冲突；按冲突 ID 从旧到新应用，
        # 让最后应用的（更新的）选择决定最终内容。
        selected = sorted(self.selections.items(), key=lambda item: item[0])
        applied = 0
        for conflict_id, choice in selected:
            if self.db.resolve_book_annotation_conflict(
                conflict_id, keep_local=(choice == 'local'),
                keep_both=(choice == 'both'),
            ):
                applied += 1
        self.selections.clear()
        self._refresh_owner_conflict_state()
        remaining = self.db.count_book_annotation_conflicts()
        if remaining:
            self.refresh()
            InfoBar.success(
                '已应用部分冲突',
                f'已处理 {applied} 条，还剩 {remaining} 条未选择。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=3000,
            )
            return
        owner = self._owner_window() or self.parent()
        message = f'已处理 {applied} 条笔记冲突。'
        self.accept()
        if owner is not None:
            QTimer.singleShot(
                0,
                lambda: InfoBar.success(
                    '冲突已应用', message,
                    parent=owner, position=InfoBarPosition.TOP_RIGHT,
                    duration=3000,
                ),
            )


def show_annotation_conflicts(db: Database, parent=None) -> bool:
    """有未处理冲突时直接弹窗；没有则不打扰用户。"""
    if db.count_book_annotation_conflicts() <= 0:
        return False
    app = QApplication.instance()
    if app is not None:
        for widget in app.topLevelWidgets():
            if isinstance(widget, AnnotationConflictsDialog) and widget.isVisible():
                widget.refresh()
                widget.raise_()
                widget.activateWindow()
                return True
    dialog = AnnotationConflictsDialog(db, parent)
    try:
        dialog.exec()
    finally:
        dialog.deleteLater()
    return True
