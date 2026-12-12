from __future__ import annotations

import csv
import os

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QHeaderView,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from qfluentwidgets import (
    CaptionLabel, ComboBox, FluentIcon, InfoBar, InfoBarPosition, LineEdit,
    MessageBox, PushButton, StrongBodyLabel, TransparentToolButton, isDarkTheme,
)

from app.db import Database
from app.ui.styles import apply_dialog_theme, search_edit_style


def _safe_csv_cell(value) -> str:
    text = str(value or '')
    if text and text[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + text
    return text


class TransferHistoryDialog(QDialog):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle('传输记录')
        self.resize(900, 560)
        self.setMinimumSize(620, 420)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self.refresh)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        layout.addWidget(StrongBodyLabel('Kindle 传输记录', self))
        self.summary_label = CaptionLabel('', self)
        self.summary_label.setTextColor('#5f6b7a', '#8d95a5')
        layout.addWidget(self.summary_label)

        search_row = QHBoxLayout()
        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText('搜索书名、设备或错误信息')
        self.search_edit.setClearButtonEnabled(True)
        search_edit_style(self.search_edit)
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start(220))
        search_row.addWidget(self.search_edit, 1)
        self.status_combo = ComboBox(self)
        self.status_combo.addItem('全部状态', userData='')
        self.status_combo.addItem('成功', userData='success')
        self.status_combo.addItem('失败', userData='failed')
        self.status_combo.currentIndexChanged.connect(self.refresh)
        search_row.addWidget(self.status_combo)
        refresh_button = TransparentToolButton(FluentIcon.SYNC, self)
        refresh_button.setToolTip('刷新')
        refresh_button.clicked.connect(self.refresh)
        search_row.addWidget(refresh_button)
        layout.addLayout(search_row)

        self.table = QTableWidget(self)
        self.table.setColumnCount(6)
        self.table.setHorizontalHeaderLabels(['时间', '书名', '格式', '设备/方式', '状态', '详情'])
        self.table.verticalHeader().setVisible(False)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        self.table.verticalHeader().setDefaultSectionSize(36)
        layout.addWidget(self.table, 1)

        bottom = QHBoxLayout()
        self.export_button = PushButton(FluentIcon.SAVE, '导出 CSV', self)
        self.export_button.clicked.connect(self._export)
        bottom.addWidget(self.export_button)
        self.clear_button = PushButton(FluentIcon.DELETE, '清空记录', self)
        self.clear_button.clicked.connect(self._clear)
        bottom.addWidget(self.clear_button)
        bottom.addStretch(1)
        close_button = PushButton('关闭', self)
        close_button.clicked.connect(self.accept)
        bottom.addWidget(close_button)
        layout.addLayout(bottom)

        apply_dialog_theme(self, self.table)
        self.refresh()

    def refresh(self, *_args) -> None:
        query = self.search_edit.text().strip()
        status_filter = str(self.status_combo.currentData() or '')
        total = self.db.count_kindle_transfers(status=status_filter, search=query)
        rows = self.db.list_kindle_transfers(query, status=status_filter)
        if total > len(rows):
            self.summary_label.setText(f'共 {total} 条记录（当前显示最近 {len(rows)} 条）')
        else:
            self.summary_label.setText(f'共 {total} 条记录')
        self.export_button.setEnabled(total > 0)
        self.clear_button.setEnabled(total > 0)
        failed_color = QColor('#ff8a80' if isDarkTheme() else '#c0392b')
        self.table.setUpdatesEnabled(False)
        try:
            self.table.setRowCount(len(rows))
            for index, row in enumerate(rows):
                status = str(row['status'] or '')
                success = status == 'success'
                self.table.setItem(index, 0, QTableWidgetItem(str(row['created_at'] or '')))
                title = QTableWidgetItem(str(row['title'] or '已删除的书籍'))
                title.setToolTip(str(row['title'] or ''))
                self.table.setItem(index, 1, title)
                self.table.setItem(index, 2, QTableWidgetItem(str(row['format'] or '').upper()))
                self.table.setItem(index, 3, QTableWidgetItem(str(row['device_name'] or '')))
                status_item = QTableWidgetItem('成功' if success else '失败')
                if not success:
                    status_item.setForeground(failed_color)
                self.table.setItem(index, 4, status_item)
                detail = str(row['error'] or row['target_path'] or '')
                if success and detail:
                    detail = os.path.basename(detail)
                detail_item = QTableWidgetItem(detail)
                detail_item.setToolTip(str(row['error'] or row['target_path'] or ''))
                self.table.setItem(index, 5, detail_item)
        finally:
            self.table.setUpdatesEnabled(True)

    def _export(self) -> None:
        rows = self.db.list_kindle_transfers(
            self.search_edit.text().strip(), limit=100000,
            status=str(self.status_combo.currentData() or ''),
        )
        if not rows:
            InfoBar.info(
                '暂无可导出记录', '当前筛选结果为空。', parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=3000,
            )
            return
        path, _ = QFileDialog.getSaveFileName(
            self, '导出传输记录', 'kindle-transfers.csv', 'CSV (*.csv)',
        )
        if not path:
            return
        try:
            with open(path, 'w', encoding='utf-8-sig', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow(['时间', '书名', '格式', '设备/方式', '状态', '目标/错误'])
                for row in rows:
                    writer.writerow([
                        _safe_csv_cell(row['created_at']),
                        _safe_csv_cell(row['title']),
                        _safe_csv_cell(row['format']),
                        _safe_csv_cell(row['device_name']),
                        '成功' if row['status'] == 'success' else '失败',
                        _safe_csv_cell(row['error'] or row['target_path']),
                    ])
        except OSError as exc:
            InfoBar.error(
                '导出失败', str(exc), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return
        InfoBar.success(
            '导出完成', f'已导出 {len(rows)} 条记录。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=3000,
        )

    def _clear(self) -> None:
        status = str(self.status_combo.currentData() or '')
        query = self.search_edit.text().strip()
        total = self.db.count_kindle_transfers(status=status, search=query)
        if not total:
            return
        box = MessageBox(
            '清空记录',
            f'将删除当前筛选的 {total} 条传输记录，此操作不可撤销。确定继续吗？',
            self,
        )
        box.yesButton.setText('清空')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        removed = self.db.clear_kindle_transfers(status, query)
        self.refresh()
        InfoBar.success(
            '已清空', f'已删除 {removed} 条记录。', parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=3000,
        )
