from __future__ import annotations

import shutil
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)
from qfluentwidgets import (
    CaptionLabel, FluentIcon, InfoBar, InfoBarPosition, MessageBox, PushButton,
    StrongBodyLabel,
)

from app.kindle.device import KindleDeviceInfo
from app.kindle.device_books import (
    SUPPORTED_DEVICE_FORMATS, DeviceBook, find_missing_groups,
)
from app.kindle.library import LocalLibrary, format_size, title_key
from app.kindle.thumbnail import write_kindle_thumbnail
from app.ui.styles import apply_dialog_theme, primary_button


class _ExportBookWorker(QThread):
    succeeded = Signal(str, bool)
    failed = Signal(str)

    def __init__(self, library: LocalLibrary, path: Path, title: str, parent=None):
        super().__init__(parent)
        self.library = library
        self.path = path
        self.title = title

    def run(self) -> None:
        try:
            _book_id, created = self.library.import_book(self.path, copy=True)
            self.succeeded.emit(self.title, bool(created))
        except Exception as exc:
            self.failed.emit(str(exc))


class _RefreshCoversWorker(QThread):
    succeeded = Signal(int, int)
    failed = Signal(str)

    def __init__(self, library: LocalLibrary, device_root: str, books: list[DeviceBook],
                 parent=None):
        super().__init__(parent)
        self.library = library
        self.device_root = device_root
        self.books = list(books)
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        try:
            local = self.library.db.list_local_books(limit=100000)
            by_title: dict[str, list] = {}
            for row in local:
                key = title_key(str(row['title'] or ''))
                if key:
                    by_title.setdefault(key, []).append(row)
            generated = 0
            skipped = 0
            for book in self.books:
                if self._cancel.is_set():
                    break
                path = Path(self.device_root) / 'documents' / book.relative_path
                cover = ''
                key = title_key(book.title)
                for row in by_title.get(key, ()):
                    value = str(row['cover_path'] or '')
                    if value and Path(value).is_file():
                        cover = value
                        break
                if write_kindle_thumbnail(self.device_root, path, cover):
                    generated += 1
                else:
                    skipped += 1
            self.succeeded.emit(generated, skipped)
        except Exception as exc:
            self.failed.emit(str(exc))


class DeviceLibraryDialog(QDialog):
    def __init__(self, device: KindleDeviceInfo, books: list[DeviceBook],
                 local_count: int, missing_count: int, parent=None,
                 library: LocalLibrary | None = None,
                 groups: list[list] | None = None):
        super().__init__(parent)
        self.device = device
        self.books = list(books)
        self.library = library
        self._groups = list(groups) if groups is not None else None
        self._local_count = local_count
        self.missing_groups: list[list] = (
            find_missing_groups(self._groups, self.books) if self._groups is not None else []
        )
        self._missing_count = (
            len(self.missing_groups) if self._groups is not None else missing_count
        )
        self.send_missing = False
        self.exported = False
        self.deleted = False
        self._worker: QThread | None = None

        self.setWindowTitle(f'设备书单 · {device.name}')
        self.resize(740, 520)
        self.setMinimumSize(540, 400)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        title = StrongBodyLabel(f'Kindle 设备书单 · {device.name}', self)
        layout.addWidget(title)
        self.summary_label = CaptionLabel('', self)
        self.summary_label.setTextColor('#5f6b7a', '#8d95a5')
        layout.addWidget(self.summary_label)

        self.table = QTableWidget(self)
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(['书名', '格式', '大小'])
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.setRowCount(len(self.books))
        for index, book in enumerate(self.books):
            title_item = QTableWidgetItem(book.title)
            title_item.setToolTip(book.relative_path)
            self.table.setItem(index, 0, title_item)
            self.table.setItem(index, 1, QTableWidgetItem(book.format.upper()))
            size_item = QTableWidgetItem(format_size(book.size))
            size_item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
            self.table.setItem(index, 2, size_item)
        self.table.itemSelectionChanged.connect(self._update_actions)
        layout.addWidget(self.table, 1)

        self.empty_label = CaptionLabel('设备上还没有书籍。', self)
        self.empty_label.setTextColor('#5f6b7a', '#8d95a5')
        self.empty_label.setVisible(not self.books)
        layout.addWidget(self.empty_label)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.export_button = PushButton(FluentIcon.SAVE, '导出到书库', self)
        self.export_button.clicked.connect(self._export)
        bottom.addWidget(self.export_button)
        self.delete_button = PushButton(FluentIcon.DELETE, '删除设备书', self)
        self.delete_button.clicked.connect(self._delete)
        bottom.addWidget(self.delete_button)
        self.refresh_cover_button = PushButton(FluentIcon.PHOTO, '刷新封面', self)
        self.refresh_cover_button.clicked.connect(self._refresh_covers)
        bottom.addWidget(self.refresh_cover_button)
        bottom.addStretch(1)
        close_button = PushButton('关闭', self)
        close_button.clicked.connect(self.reject)
        bottom.addWidget(close_button)
        self.send_button = primary_button(FluentIcon.SEND, '', self)
        self.send_button.clicked.connect(self._send)
        bottom.addWidget(self.send_button)
        layout.addLayout(bottom)

        apply_dialog_theme(self, self.table)
        self._refresh_summary()
        self._update_actions()

    def _is_busy(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def _refresh_summary(self) -> None:
        if self._groups is not None:
            self.missing_groups = find_missing_groups(self._groups, self.books)
            self._missing_count = len(self.missing_groups)
        free_text = ''
        try:
            free_text = f' · 可用 {format_size(shutil.disk_usage(self.device.root).free)}'
        except OSError:
            pass
        self.summary_label.setText(
            f'本地 {self._local_count} 本 · 设备 {len(self.books)} 本 · '
            f'缺失 {self._missing_count} 本{free_text}'
        )
        self.send_button.setText(
            f'只发缺失（{self._missing_count}）' if self._missing_count else '没有缺失书籍'
        )
        self.empty_label.setVisible(not self.books)

    def _selected_book(self):
        row = self.table.currentRow()
        if 0 <= row < len(self.books):
            return self.books[row]
        return None

    def _update_actions(self) -> None:
        busy = self._is_busy()
        has = self._selected_book() is not None
        self.export_button.setEnabled(not busy and has and self.library is not None)
        self.delete_button.setEnabled(not busy and has)
        self.refresh_cover_button.setEnabled(not busy and self.library is not None and bool(self.books))
        self.send_button.setEnabled(not busy and self._missing_count > 0)

    def _finish_worker(self) -> None:
        if self._worker is not None:
            self._worker.deleteLater()
            self._worker = None
        self.refresh_cover_button.setText('刷新封面')
        self.export_button.setText('导出到书库')
        self._update_actions()

    def _export(self) -> None:
        if self._is_busy():
            return
        book = self._selected_book()
        if book is None or self.library is None:
            return
        path = Path(self.device.root) / 'documents' / book.relative_path
        worker = _ExportBookWorker(self.library, path, book.title, self)
        worker.succeeded.connect(self._on_export_succeeded)
        worker.failed.connect(self._on_export_failed)
        worker.finished.connect(self._finish_worker)
        self._worker = worker
        self.export_button.setText('导出中…')
        self._update_actions()
        worker.start()

    def _on_export_succeeded(self, title: str, created: bool) -> None:
        if created:
            self.exported = True
            InfoBar.success(
                '已导出到本地书库', title, parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=3000,
            )
        else:
            InfoBar.info(
                '本地书库已存在', f'《{title}》已在本地书库中，已跳过重复导入。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )

    def _on_export_failed(self, message: str) -> None:
        InfoBar.error(
            '导出失败', message, parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=5000,
        )

    @staticmethod
    def _has_sibling_book(path: Path) -> bool:
        try:
            for item in path.parent.iterdir():
                if item == path or not item.is_file():
                    continue
                if item.stem == path.stem and item.suffix.lower() in SUPPORTED_DEVICE_FORMATS:
                    return True
        except OSError:
            return True
        return False

    def _delete(self) -> None:
        if self._is_busy():
            return
        book = self._selected_book()
        if book is None:
            return
        box = MessageBox(
            '删除设备书籍',
            f'确定从 Kindle 删除《{book.title}》吗？\n'
            '只会删除设备上的文件，本地书库不受影响。',
            self,
        )
        box.yesButton.setText('删除')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        path = Path(self.device.root) / 'documents' / book.relative_path
        try:
            path.unlink()
            state = path.with_suffix('.sdr')
            # 仅在同目录不存在其他同名格式文件时清理 .sdr 笔记/进度目录
            if state.is_dir() and not self._has_sibling_book(path):
                shutil.rmtree(state, ignore_errors=True)
        except OSError as exc:
            InfoBar.error(
                '删除失败', str(exc), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=5000,
            )
            return
        row = self.table.currentRow()
        # 先更新数据列表再删表格行，避免 itemSelectionChanged 读到错位索引
        self.books = [item for item in self.books if item is not book]
        if 0 <= row < self.table.rowCount():
            self.table.removeRow(row)
        self.deleted = True
        self._refresh_summary()
        self._update_actions()
        InfoBar.success(
            '设备书籍已删除', book.title, parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=3000,
        )

    def _refresh_covers(self) -> None:
        if self._is_busy() or self.library is None or not self.books:
            return
        worker = _RefreshCoversWorker(self.library, self.device.root, self.books, self)
        worker.succeeded.connect(self._on_refresh_covers_done)
        worker.failed.connect(self._on_refresh_covers_failed)
        worker.finished.connect(self._finish_worker)
        self._worker = worker
        self.refresh_cover_button.setText('刷新中…')
        self._update_actions()
        worker.start()

    def _on_refresh_covers_done(self, generated: int, skipped: int) -> None:
        InfoBar.success(
            '封面刷新完成',
            f'生成 {generated} 张，跳过 {skipped} 本（无 ASIN 或无可提取封面）。',
            parent=self, position=InfoBarPosition.TOP_RIGHT, duration=6000,
        )

    def _on_refresh_covers_failed(self, message: str) -> None:
        InfoBar.error(
            '刷新封面失败', message, parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=6000,
        )

    def _send(self) -> None:
        self.send_missing = True
        self.accept()

    def done(self, result: int) -> None:
        if self._worker is not None and self._worker.isRunning():
            if hasattr(self._worker, 'cancel'):
                self._worker.cancel()
            self._worker.wait(1500)
        super().done(result)
