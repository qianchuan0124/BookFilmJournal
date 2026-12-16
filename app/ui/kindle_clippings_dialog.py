from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from qfluentwidgets import (
    CaptionLabel, FluentIcon, InfoBar, InfoBarPosition, LineEdit, PushButton,
    StrongBodyLabel,
)

from app.db import Database
from app.kindle.clippings import kind_label
from app.ui.frameless import (
    DragHeader, close_button as make_close_button, header_style, make_frameless,
)
from app.ui.formatting import display_title, export_markdown_name
from app.ui.styles import apply_dialog_theme, search_edit_style


class KindleClippingsDialog(QDialog):
    def __init__(self, db: Database, parent=None, title_filter: str = ''):
        super().__init__(parent)
        make_frameless(self)
        self.db = db
        self.setWindowTitle(f'Kindle 笔记 · {title_filter}' if title_filter else 'Kindle 笔记')
        self.resize(860, 560)
        self.setMinimumSize(600, 420)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.refresh)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        self.header = DragHeader(self, self)
        self.header.setStyleSheet(header_style())
        header = QHBoxLayout(self.header)
        header.setContentsMargins(0, 0, 0, 8)
        header.setSpacing(8)
        title_label = StrongBodyLabel('Kindle 笔记', self.header)
        title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        header.addWidget(title_label)
        header.addStretch(1)
        header.addWidget(make_close_button(self.header, self))
        layout.addWidget(self.header)
        self.summary_label = CaptionLabel('', self)
        self.summary_label.setTextColor('#5f6b7a', '#8d95a5')
        layout.addWidget(self.summary_label)

        search_row = QHBoxLayout()
        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText('搜索书名、作者或内容')
        self.search_edit.setClearButtonEnabled(True)
        search_edit_style(self.search_edit)
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start(220))
        search_row.addWidget(self.search_edit, 1)
        layout.addLayout(search_row)

        self.table = QTableWidget(self)
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(['书名', '类型', '位置', '日期', '内容'])
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(36)
        layout.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        self.export_button = PushButton(FluentIcon.SAVE, '导出 Markdown', self)
        self.export_button.clicked.connect(self._export_markdown)
        bottom.addWidget(self.export_button)
        bottom.addStretch(1)
        close_button = PushButton('关闭', self)
        close_button.clicked.connect(self.accept)
        bottom.addWidget(close_button)
        layout.addLayout(bottom)

        apply_dialog_theme(self, self.table)
        if title_filter:
            self.search_edit.blockSignals(True)
            self.search_edit.setText(title_filter)
            self.search_edit.blockSignals(False)
        self.refresh()

    def refresh(self, *_args) -> None:
        query = self.search_edit.text().strip()
        total = self.db.count_kindle_clippings(query)
        rows = self.db.list_kindle_clippings(query)
        if total > len(rows):
            self.summary_label.setText(f'共 {total} 条笔记（当前显示最近 {len(rows)} 条）')
        else:
            self.summary_label.setText(f'共 {total} 条笔记')
        self.export_button.setEnabled(total > 0)
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(rows))
            for index, row in enumerate(rows):
                title = QTableWidgetItem(str(row['title'] or ''))
                title.setToolTip(str(row['title'] or ''))
                self.table.setItem(index, 0, title)
                self.table.setItem(index, 1, QTableWidgetItem(kind_label(str(row['kind'] or ''))))
                parts = []
                if row['page']:
                    parts.append(f'第 {row["page"]} 页')
                if row['location']:
                    parts.append(f'位置 {row["location"]}')
                self.table.setItem(index, 2, QTableWidgetItem(' · '.join(parts)))
                self.table.setItem(index, 3, QTableWidgetItem(str(row['added_at'] or '')))
                content = QTableWidgetItem(str(row['content'] or '').replace('\n', ' '))
                content.setToolTip(str(row['content'] or ''))
                self.table.setItem(index, 4, content)
        finally:
            self.table.setUpdatesEnabled(True)

    def _export_markdown(self) -> None:
        rows = self.db.list_kindle_clippings(self.search_edit.text().strip(), limit=100000)
        if not rows:
            InfoBar.info(
                '暂无可导出内容', '当前筛选结果为空。', parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=3000,
            )
            return
        grouped: dict[str, list] = {}
        for row in rows:
            grouped.setdefault(str(row['title'] or '未命名'), []).append(row)
        book_title = ''
        if len(grouped) == 1:
            only_title = next(iter(grouped))
            book_title = display_title(only_title if only_title != '未命名' else '')
        path, _ = QFileDialog.getSaveFileName(
            self, '导出 Kindle 笔记',
            export_markdown_name(book_title, 'kindle-notes'),
            'Markdown (*.md)',
        )
        if not path:
            return
        heading = f'# {book_title} 笔记' if book_title else '# Kindle 笔记'
        lines = [heading, '', f'导出时间：{datetime.now().strftime("%Y-%m-%d %H:%M")}', '']
        for title, entries in grouped.items():
            authors = next((str(row['authors'] or '') for row in entries if row['authors']), '')
            lines.extend([f'## {title}', ''])
            if authors:
                lines.extend([f'**作者：** {authors}', ''])
            for row in entries:
                position = []
                if row['page']:
                    position.append(f'第 {row["page"]} 页')
                if row['location']:
                    position.append(f'位置 {row["location"]}')
                meta = [kind_label(str(row['kind'] or ''))]
                if position:
                    meta.append(' · '.join(position))
                if row['added_at']:
                    meta.append(str(row['added_at']))
                lines.append(f'- {" · ".join(meta)}')
                content = str(row['content'] or '').strip()
                if content:
                    lines.extend([''] + [f'> {line}' for line in content.splitlines()])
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
            '导出完成', f'已导出 {len(rows)} 条笔记。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=3000,
        )
