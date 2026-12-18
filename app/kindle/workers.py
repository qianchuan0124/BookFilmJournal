from __future__ import annotations

import shutil
import threading
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from app.db import Database
from app.kindle.calibre_meta import find_local_matches, read_calibre_books
from app.kindle.device import KindleDeviceInfo
from app.kindle.email import (
    EMAIL_NATIVE_FORMATS, SmtpSettings, convert_to_epub, send_book_email,
)
from app.kindle.library import LocalLibrary
from app.kindle.optimize import optimize_book
from app.kindle.transfer import KINDLE_NATIVE_FORMATS, copy_to_device, transfer_target_name


def _cleanup_old_optimized(library: LocalLibrary, old_path: str, new_path: Path,
                           book_id: int) -> None:
    """更换预设重新优化后清理旧的 .azw3 缓存，避免残留占盘。"""
    if not old_path:
        return
    try:
        old = Path(old_path).resolve()
        new = new_path.resolve()
        if old == new or not old.is_relative_to(library.optimized_dir.resolve()):
            return
        if not library.db.local_book_path_in_use(str(old), book_id):
            old.unlink(missing_ok=True)
    except OSError:
        pass


class _CancelableWorker(QThread):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()


class ImportWorker(_CancelableWorker):
    progress = Signal(str, int, int)
    finished_ok = Signal(dict)
    failed = Signal(str)

    def __init__(self, library: LocalLibrary, paths: list[str], parent=None):
        super().__init__(parent)
        self.library = library
        self.paths = paths

    def run(self) -> None:
        try:
            summary = self.library.import_paths(
                self.paths, copy=True,
                progress=lambda message, done, total: self.progress.emit(message, done, total),
                cancel=self._cancel,
            )
            self.finished_ok.emit(summary)
        except Exception as exc:
            self.failed.emit(str(exc))


class ScanWorker(_CancelableWorker):
    progress = Signal(str, int, int)
    finished_ok = Signal(dict)
    failed = Signal(str)

    def __init__(self, library: LocalLibrary, root: str, parent=None):
        super().__init__(parent)
        self.library = library
        self.root = root

    def run(self) -> None:
        try:
            summary = self.library.scan_directory(
                self.root,
                progress=lambda message, done, total: self.progress.emit(message, done, total),
                cancel=self._cancel,
            )
            self.finished_ok.emit(summary)
        except Exception as exc:
            self.failed.emit(str(exc))


class OptimizeWorker(_CancelableWorker):
    progress = Signal(int, str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, db: Database, book_id: int, source: str, output: str,
                 preset: str, parent=None):
        super().__init__(parent)
        self.db = db
        self.book_id = book_id
        self.source = source
        self.output = output
        self.preset = preset

    def run(self) -> None:
        try:
            book = self.db.get_local_book(self.book_id)
            path = optimize_book(
                self.source, self.output, self.preset,
                progress=lambda percent, message: self.progress.emit(percent, message),
                title=str(book['title'] or '') if book else '',
                authors=str(book['authors'] or '') if book else '',
                cover_path=str(book['cover_path'] or '') if book else '',
                cancel=self._cancel,
            )
            self.db.update_local_book(
                self.book_id,
                optimized_path=str(path),
                optimized_preset=self.preset,
            )
            self.finished_ok.emit(str(path))
        except Exception as exc:
            self.failed.emit(str(exc))


class CalibreMetadataWorker(_CancelableWorker):
    progress = Signal(str, int, int)
    finished_ok = Signal(dict)
    failed = Signal(str)

    def __init__(self, db: Database, library: LocalLibrary, root: str,
                 overwrite: bool = False, parent=None):
        super().__init__(parent)
        self.db = db
        self.library = library
        self.root = root
        self.overwrite = overwrite

    def run(self) -> None:
        try:
            entries = read_calibre_books(self.root)
            books = self.db.list_local_books(limit=100000)
            matches = find_local_matches(books, entries)
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        # 维护内存态最新字段，避免同书多次命中时读到旧快照重复覆盖/计数
        current_state: dict[int, dict[str, str]] = {
            int(book['id']): {
                field: str(book[field] or '').strip()
                for field in ('series', 'tags', 'publisher', 'description', 'language', 'cover_path')
            }
            for book in books
        }
        summary = {
            'matched': 0, 'updated': 0, 'covers': 0,
            'skipped': 0, 'failed': 0, 'errors': [],
        }
        total = len(entries)
        for index, entry in enumerate(entries, 1):
            if self._cancel.is_set():
                break
            self.progress.emit(f'匹配 {entry.get("title") or ""}', index - 1, total)
            rows = matches.get(index - 1, [])
            if not rows:
                summary['skipped'] += 1
                continue
            summary['matched'] += 1
            for book in rows:
                book_id = int(book['id'])
                state = current_state.setdefault(book_id, {})
                fields = {}
                for field in ('series', 'tags', 'publisher', 'description', 'language'):
                    value = str(entry.get(field) or '').strip()
                    if value and (self.overwrite or not state.get(field)):
                        fields[field] = value
                cover = str(entry.get('cover_path') or '')
                if cover and (self.overwrite or not state.get('cover_path')):
                    try:
                        fields['cover_path'] = self.library.save_cover_image(cover)
                        summary['covers'] += 1
                    except Exception as exc:
                        summary['errors'].append(f'{entry.get("title")}：封面 {exc}')
                if not fields:
                    continue
                try:
                    self.db.update_local_book(book_id, **fields)
                    state.update(fields)
                    summary['updated'] += 1
                except Exception as exc:
                    summary['failed'] += 1
                    summary['errors'].append(f'{entry.get("title")}：{exc}')
        self.progress.emit('Calibre 元数据补全完成', total, total)
        self.finished_ok.emit(summary)


class BatchOptimizeWorker(_CancelableWorker):
    progress = Signal(str, int, int)
    finished_ok = Signal(dict)
    failed = Signal(str)

    OPTIMIZABLE_FORMATS = {
        'epub', 'azw', 'azw3', 'mobi', 'prc', 'txt', 'fb2', 'docx', 'rtf',
        'html', 'htm',
    }

    def __init__(self, db: Database, library: LocalLibrary, books: list,
                 preset: str, parent=None):
        super().__init__(parent)
        self.db = db
        self.library = library
        self.books = books
        self.preset = preset

    def run(self) -> None:
        summary = {'optimized': 0, 'skipped': 0, 'failed': 0, 'errors': []}
        total = len(self.books)
        for index, book in enumerate(self.books, 1):
            if self._cancel.is_set():
                break
            title = str(book['title'] or '未命名')
            self.progress.emit(f'转换《{title}》', index - 1, total)
            book_format = str(book['format'] or '').lower()
            source = Path(str(book['path'] or ''))
            if book_format not in self.OPTIMIZABLE_FORMATS:
                summary['skipped'] += 1
                continue
            if not source.is_file():
                summary['failed'] += 1
                summary['errors'].append(f'{title}：源文件不存在')
                continue
            book_id = int(book['id'])
            old_opt = str(book['optimized_path'] or '')
            output = self.library.optimized_dir / f'{book_id}_{self.preset}.azw3'
            try:
                optimize_book(
                    source, output, self.preset,
                    title=title,
                    authors=str(book['authors'] or ''),
                    cover_path=str(book['cover_path'] or ''),
                    cancel=self._cancel,
                )
                self.db.update_local_book(
                    book_id,
                    optimized_path=str(output),
                    optimized_preset=self.preset,
                )
                _cleanup_old_optimized(self.library, old_opt, output, book_id)
                summary['optimized'] += 1
            except Exception as exc:
                summary['failed'] += 1
                summary['errors'].append(f'{title}：{exc}')
        self.finished_ok.emit(summary)


class BatchSendWorker(_CancelableWorker):
    progress = Signal(str, int, int)
    finished_ok = Signal(dict)
    failed = Signal(str)

    def __init__(self, db: Database, library: LocalLibrary, device: KindleDeviceInfo,
                 books: list, preset: str, parent=None):
        super().__init__(parent)
        self.db = db
        self.library = library
        self.device = device
        self.books = books
        self.preset = preset

    def run(self) -> None:
        summary = {'sent': 0, 'failed': 0, 'errors': []}
        total = len(self.books)
        try:
            for index, book in enumerate(self.books, 1):
                if self._cancel.is_set():
                    break
                title = str(book['title'] or '未命名')
                book_id = int(book['id'])
                self.progress.emit(f'发送《{title}》', index - 1, total)
                try:
                    optimized = str(book['optimized_path'] or '')
                    source = (
                        Path(optimized)
                        if optimized and Path(optimized).is_file()
                        else Path(str(book['path'] or ''))
                    )
                    if not source.is_file():
                        raise FileNotFoundError(str(source))
                    if source.suffix.lower() not in KINDLE_NATIVE_FORMATS:
                        output = self.library.optimized_dir / f'{book_id}_{self.preset}.azw3'
                        optimize_book(
                            source, output, self.preset,
                            title=title,
                            authors=str(book['authors'] or ''),
                            cover_path=str(book['cover_path'] or ''),
                            cancel=self._cancel,
                        )
                        self.db.update_local_book(
                            book_id,
                            optimized_path=str(output),
                            optimized_preset=self.preset,
                        )
                        _cleanup_old_optimized(self.library, optimized, output, book_id)
                        source = output
                    target_name = transfer_target_name(title, source.suffix, book_id)
                    page_count = self.db.get_book_pages_for_record(int(book['record_id'] or 0))
                    target = copy_to_device(
                        self.device, source, target_name,
                        cancel=self._cancel,
                        cover_path=str(book['cover_path'] or ''),
                        page_count=page_count,
                    )
                    try:
                        self.db.record_transfer(
                            book_id, self.device.name, self.device.root,
                            str(target), 'success',
                        )
                    except Exception:
                        pass
                    summary['sent'] += 1
                except Exception as exc:
                    summary['failed'] += 1
                    summary['errors'].append(f'{title}：{exc}')
                    try:
                        self.db.record_transfer(
                            book_id, self.device.name, self.device.root,
                            '', 'failed', str(exc),
                        )
                    except Exception:
                        pass
            self.finished_ok.emit(summary)
        except Exception as exc:
            self.failed.emit(str(exc))


class BatchEmailWorker(_CancelableWorker):
    progress = Signal(str, int, int)
    finished_ok = Signal(dict)
    failed = Signal(str)

    def __init__(self, db: Database, settings: SmtpSettings, items: list[dict], parent=None):
        super().__init__(parent)
        self.db = db
        self.settings = settings
        self.items = items

    def run(self) -> None:
        summary = {'sent': 0, 'failed': 0, 'errors': []}
        total = len(self.items)
        for index, item in enumerate(self.items, 1):
            if self._cancel.is_set():
                break
            title = str(item.get('title') or '未命名')
            self.progress.emit(f'发送《{title}》', index - 1, total)
            temporary = None
            path = Path(str(item.get('source') or ''))
            try:
                if not path.is_file():
                    raise FileNotFoundError(str(path))
                if path.suffix.lower() not in EMAIL_NATIVE_FORMATS:
                    temporary = convert_to_epub(path)
                    path = temporary
                send_book_email(self.settings, path, title)
                summary['sent'] += 1
                try:
                    self.db.record_transfer(
                        int(item.get('book_id') or 0), '邮件',
                        self.settings.receiver, path.name, 'success',
                    )
                except Exception:
                    pass
            except Exception as exc:
                summary['failed'] += 1
                summary['errors'].append(f'{title}：{exc}')
                try:
                    self.db.record_transfer(
                        int(item.get('book_id') or 0), '邮件', '',
                        '', 'failed', str(exc),
                    )
                except Exception:
                    pass
            finally:
                if temporary is not None:
                    shutil.rmtree(temporary.parent, ignore_errors=True)
        self.finished_ok.emit(summary)


class EmailWorker(_CancelableWorker):
    progress = Signal(str)
    finished_ok = Signal(str)
    failed = Signal(str)

    def __init__(self, settings: SmtpSettings, source: str, title: str, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.source = source
        self.title = title

    def run(self) -> None:
        temporary = None
        try:
            path = Path(self.source)
            if not path.is_file():
                raise FileNotFoundError(f'文件不存在：{path}')
            if path.suffix.lower() not in EMAIL_NATIVE_FORMATS:
                self.progress.emit('正在转换为 EPUB…')
                temporary = convert_to_epub(path)
                path = temporary
            self.progress.emit('正在发送到 Kindle 邮箱…')
            send_book_email(self.settings, path, self.title)
            self.finished_ok.emit(path.name)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if temporary is not None:
                shutil.rmtree(temporary.parent, ignore_errors=True)


class PreviewWorker(_CancelableWorker):
    finished_ok = Signal(str, str)

    def __init__(self, path: str, title: str, authors: str, parent=None):
        super().__init__(parent)
        self.path = path
        self.title = title
        self.authors = authors

    def run(self) -> None:
        from app.kindle.preview import extract_preview_body

        try:
            body = extract_preview_body(self.path, self.title, self.authors)
        except Exception:
            body = extract_preview_body('', self.title, self.authors)
        if not self._cancel.is_set():
            self.finished_ok.emit(body, self.title)
