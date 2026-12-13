from __future__ import annotations

import hashlib
import os
import posixpath
from io import BytesIO
import re
import shutil
import subprocess
import tempfile
import unicodedata
import zipfile
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import unquote
from xml.etree import ElementTree

from bs4 import BeautifulSoup
from PIL import Image, ImageOps

from app.config import BOOK_COVERS_DIR, BOOK_OPTIMIZED_DIR, BOOKS_DIR
from app.db import Database
from app.kindle.names import find_ebook_meta, read_zip_entry, safe_file_name, subprocess_kwargs
from app.words import EBOOK_EXTENSIONS, find_calibre

Progress = Callable[[str, int, int], None]

_IMAGE_TYPES = {'image/jpeg': '.jpg', 'image/jpg': '.jpg', 'image/png': '.png', 'image/gif': '.gif'}
_MAX_ZIP_ENTRY_BYTES = 20 * 1024 * 1024


def render_jpeg_cover(source_path: str | Path, max_size: tuple[int, int] = (900, 1200)) -> bytes:
    """读取图片并转成白底 RGB JPEG（兼容 RGBA/LA/P 透明通道与 EXIF 旋转）。"""
    with Image.open(source_path) as original:
        image = ImageOps.exif_transpose(original)
        if image.mode in ('RGBA', 'LA', 'PA') or (
            image.mode == 'P' and 'transparency' in image.info
        ):
            rgba = image.convert('RGBA')
            background = Image.new('RGB', rgba.size, 'white')
            background.paste(rgba, mask=rgba.getchannel('A'))
            image = background
        else:
            image = image.convert('RGB')
        image.thumbnail(max_size, Image.Resampling.LANCZOS)
        buffer = BytesIO()
        image.save(buffer, 'JPEG', quality=90, optimize=True)
    return buffer.getvalue()


class LibraryError(Exception):
    pass


def format_size(size: int) -> str:
    value = float(size or 0)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if value < 1024 or unit == 'TB':
            return f'{value:.0f} {unit}' if unit == 'B' else f'{value:.1f} {unit}'
        value /= 1024
    return f'{value:.1f} TB'


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _local(tag: str) -> str:
    return tag.rsplit('}', 1)[-1]


def _clean_text(value: str) -> str:
    text = str(value or '').strip()
    if not text:
        return ''
    if '<' in text and '>' in text:
        return BeautifulSoup(text, 'html.parser').get_text(' ', strip=True)
    return re.sub(r'\s+', ' ', text).strip()


def _text_key(value: str) -> str:
    text = unicodedata.normalize('NFKC', str(value or '')).lower()
    return re.sub(r'[\W_]+', '', text, flags=re.UNICODE)


def title_key(title: str) -> str:
    return _text_key(title)


def book_group_key(title: str, authors: str) -> tuple[str, str]:
    return (_text_key(title), _text_key(authors))


def _epub_metadata(path: Path) -> tuple[dict, Optional[bytes], str]:
    result: dict = {}
    cover_data: Optional[bytes] = None
    cover_ext = '.jpg'
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            if 'META-INF/container.xml' not in names:
                return result, None, cover_ext
            container = ElementTree.fromstring(
                read_zip_entry(archive, 'META-INF/container.xml', max_bytes=2 * 1024 * 1024)
            )
            opf_path = ''
            for element in container.iter():
                if _local(element.tag) == 'rootfile':
                    opf_path = unquote(element.attrib.get('full-path', ''))
                    break
            if not opf_path or opf_path not in names:
                return result, None, cover_ext
            opf = ElementTree.fromstring(
                read_zip_entry(archive, opf_path, max_bytes=5 * 1024 * 1024)
            )
            metadata = next((item for item in opf if _local(item.tag) == 'metadata'), None)
            manifest = next((item for item in opf if _local(item.tag) == 'manifest'), None)
            cover_id = ''
            if metadata is not None:
                creators = []
                subjects = []
                for child in metadata:
                    name = _local(child.tag)
                    text = _clean_text(child.text or '')
                    if name == 'title' and not result.get('title'):
                        result['title'] = text
                    elif name == 'creator' and text:
                        creators.append(text)
                    elif name == 'language' and not result.get('language'):
                        result['language'] = text
                    elif name == 'publisher' and not result.get('publisher'):
                        result['publisher'] = text
                    elif name == 'description' and not result.get('description'):
                        result['description'] = text
                    elif name == 'subject' and text:
                        subjects.append(text)
                    elif name == 'meta' and child.attrib.get('name') == 'cover':
                        cover_id = child.attrib.get('content', '')
                result['authors'] = ', '.join(dict.fromkeys(creators))
                result['tags'] = ', '.join(dict.fromkeys(subjects))
            items = []
            if manifest is not None:
                items = [item for item in manifest if _local(item.tag) == 'item']
            cover_href = ''
            if cover_id:
                for item in items:
                    if item.attrib.get('id') == cover_id:
                        cover_href = item.attrib.get('href', '')
                        break
            if not cover_href:
                for item in items:
                    properties = item.attrib.get('properties', '')
                    media_type = item.attrib.get('media-type', '')
                    href = item.attrib.get('href', '')
                    if 'cover-image' in properties.split():
                        cover_href = href
                        break
                    if media_type in _IMAGE_TYPES and 'cover' in href.lower():
                        cover_href = href
                        break
            if cover_href:
                decoded = unquote(cover_href.split('#')[0])
                relative = posixpath.normpath(posixpath.join(posixpath.dirname(opf_path), decoded))
                if relative in names:
                    data = read_zip_entry(archive, relative, max_bytes=_MAX_ZIP_ENTRY_BYTES)
                    if data:
                        cover_data = data
                        suffix = Path(relative).suffix.lower()
                        cover_ext = suffix if suffix in {'.jpg', '.jpeg', '.png', '.gif'} else '.jpg'
            if cover_ext == '.jpeg':
                cover_ext = '.jpg'
    except (KeyError, OSError, ValueError, ElementTree.ParseError, zipfile.BadZipFile):
        return result, None, cover_ext
    return result, cover_data, cover_ext


def _calibre_metadata(path: Path, calibre: str) -> dict:
    meta_path = find_ebook_meta(calibre)
    if not meta_path:
        return {}
    try:
        completed = subprocess.run(
            [meta_path, str(path)],
            capture_output=True, text=True, encoding='utf-8',
            timeout=30, errors='replace', **subprocess_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    result: dict = {}
    for line in completed.stdout.splitlines():
        if ':' not in line:
            continue
        key, value = line.split(':', 1)
        key = key.strip()
        value = value.strip()
        if not value:
            continue
        if key == 'Title':
            result['title'] = value
        elif key in {'Author(s)', 'Authors'}:
            result['authors'] = re.sub(r'\s*\[[^\]]*\]\s*$', '', value).strip()
        elif key == 'Publisher':
            result['publisher'] = value
        elif key in {'Languages', 'Language'}:
            result['language'] = value
        elif key == 'Tags':
            result['tags'] = value
        elif key == 'Comments':
            result['description'] = _clean_text(value)
        elif key == 'Series':
            result['series'] = value
    return result


def _calibre_cover(path: Path, calibre: str) -> tuple[Optional[bytes], str]:
    meta_path = find_ebook_meta(calibre)
    if not meta_path:
        return None, '.jpg'
    with tempfile.TemporaryDirectory(prefix='shuying_cover_') as tmp:
        target = Path(tmp) / 'cover.jpg'
        try:
            subprocess.run(
                [meta_path, str(path), '--get-cover', str(target)],
                capture_output=True, text=True, encoding='utf-8',
                timeout=30, errors='replace', **subprocess_kwargs(),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None, '.jpg'
        if not target.exists() or target.stat().st_size <= 0:
            return None, '.jpg'
        data = target.read_bytes()
    if data.startswith(b'\x89PNG'):
        return data, '.png'
    if data.startswith(b'GIF8'):
        return data, '.gif'
    return data, '.jpg'


def read_metadata(path: Path, calibre: str = '') -> dict:
    path = Path(path)
    suffix = path.suffix.lower()
    meta: dict = {}
    cover_data: Optional[bytes] = None
    cover_ext = '.jpg'
    if suffix == '.epub':
        meta, cover_data, cover_ext = _epub_metadata(path)
    calibre = calibre or find_calibre()
    if calibre and (not meta.get('title') or not meta.get('authors') or cover_data is None):
        external = _calibre_metadata(path, calibre)
        for key, value in external.items():
            if value and not meta.get(key):
                meta[key] = value
        if cover_data is None:
            cover_data, cover_ext = _calibre_cover(path, calibre)
    meta.setdefault('title', path.stem)
    meta.setdefault('authors', '未知作者')
    meta.setdefault('language', '')
    meta.setdefault('publisher', '')
    meta.setdefault('description', '')
    meta.setdefault('series', '')
    meta.setdefault('tags', '')
    meta['cover_data'] = cover_data
    meta['cover_ext'] = cover_ext
    return meta


def iter_ebook_files(root: Path):
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            name for name in dirnames
            if not name.startswith('.') and name not in {'__MACOSX', '@eaDir'}
        ]
        for filename in filenames:
            if filename.startswith('.'):
                continue
            path = Path(dirpath) / filename
            if path.suffix.lower() in EBOOK_EXTENSIONS:
                yield path


class LocalLibrary:
    def __init__(self, db: Database, books_dir: Path = BOOKS_DIR,
                 covers_dir: Path = BOOK_COVERS_DIR,
                 optimized_dir: Path = BOOK_OPTIMIZED_DIR):
        self.db = db
        self.books_dir = Path(books_dir)
        self.covers_dir = Path(covers_dir)
        self.optimized_dir = Path(optimized_dir)
        for path in (self.books_dir, self.covers_dir, self.optimized_dir):
            path.mkdir(parents=True, exist_ok=True)

    def _save_cover(self, digest: str, data: Optional[bytes], extension: str) -> str:
        if not data:
            return ''
        ext = extension if extension in {'.jpg', '.png', '.gif'} else '.jpg'
        target = self.covers_dir / f'{digest[:16]}{ext}'
        if not target.exists():
            temporary = target.with_name(target.name + '.part')
            temporary.write_bytes(data)
            os.replace(temporary, target)
        return str(target)

    def save_cover_image(self, source_path: str | Path) -> str:
        source = Path(source_path).expanduser()
        if not source.is_file():
            raise LibraryError(f'封面文件不存在：{source}')
        try:
            data = render_jpeg_cover(source, max_size=(900, 1200))
        except Exception as exc:
            raise LibraryError(f'无法读取封面图片：{exc}') from exc
        digest = hashlib.sha256(data).hexdigest()
        try:
            return self._save_cover(digest, data, '.jpg')
        except OSError as exc:
            raise LibraryError(f'保存封面图片失败：{exc}') from exc

    def _build_dedup_index(self) -> dict[tuple[str, str], list[tuple[str, int]]]:
        index: dict[tuple[str, str], list[tuple[str, int]]] = {}
        for row in self.db.list_local_books(limit=100000):
            key = (str(row['format'] or '').lower(), _text_key(row['title'] or ''))
            if not key[1]:
                continue
            index.setdefault(key, []).append((_text_key(row['authors'] or ''), int(row['id'])))
        return index

    def _find_duplicate_id(self, title: str, authors: str, book_format: str,
                           dedup_index: Optional[dict[tuple[str, str], list[tuple[str, int]]]] = None) -> int:
        t_key = _text_key(title)
        if not t_key:
            return 0
        a_key = _text_key(authors)
        index = dedup_index if dedup_index is not None else self._build_dedup_index()
        for row_author, row_id in index.get((book_format, t_key), ()):
            if a_key and row_author and a_key != row_author:
                continue
            return row_id
        return 0

    def import_book(self, source: str | Path, copy: bool = True,
                    calibre: str = '',
                    _dedup_index: Optional[dict[tuple[str, str], list[tuple[str, int]]]] = None,
                    _record_index: Optional[dict[str, int]] = None) -> tuple[int, bool]:
        source = Path(source).expanduser().resolve()
        if not source.is_file():
            raise LibraryError(f'文件不存在：{source}')
        suffix = source.suffix.lower()
        if suffix not in EBOOK_EXTENSIONS:
            raise LibraryError(f'不支持的格式：{suffix or "未知"}')
        digest = sha256_file(source)
        existing = self.db.find_local_book_by_hash(digest)
        if existing:
            return int(existing['id']), False
        calibre = calibre or find_calibre()
        meta = read_metadata(source, calibre)
        title = str(meta.get('title') or source.stem).strip() or source.stem
        authors = str(meta.get('authors') or '未知作者')
        fmt = suffix.lstrip('.')
        duplicate_id = self._find_duplicate_id(title, authors, fmt, _dedup_index)
        if duplicate_id:
            return duplicate_id, False
        target = source
        managed = 0
        if copy:
            filename = safe_file_name(title, suffix, suffix=f'_{digest[:8]}')
            target = self.books_dir / filename
            if not target.exists():
                temporary = target.with_name(target.name + '.part')
                try:
                    shutil.copy2(source, temporary)
                    os.replace(temporary, target)
                except Exception:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise
            managed = 1
        existing_path = self.db.find_local_book_by_path(str(target))
        if existing_path:
            self.db.update_local_book(
                int(existing_path['id']),
                title=title,
                authors=authors,
                format=fmt,
                size=target.stat().st_size,
                sha256=digest,
                publisher=str(meta.get('publisher') or ''),
                language=str(meta.get('language') or ''),
                description=str(meta.get('description') or ''),
                series=str(meta.get('series') or ''),
                tags=str(meta.get('tags') or ''),
                record_id=self.db.find_book_record_id(title, _record_index),
                managed=max(int(existing_path['managed'] or 0), managed),
            )
            return int(existing_path['id']), False
        cover_path = self._save_cover(digest, meta.get('cover_data'), str(meta.get('cover_ext') or '.jpg'))
        book_id = self.db.add_local_book({
            'title': title,
            'authors': authors,
            'format': fmt,
            'path': str(target),
            'size': target.stat().st_size,
            'sha256': digest,
            'cover_path': cover_path,
            'publisher': str(meta.get('publisher') or ''),
            'language': str(meta.get('language') or ''),
            'description': str(meta.get('description') or ''),
            'series': str(meta.get('series') or ''),
            'tags': str(meta.get('tags') or ''),
            'record_id': self.db.find_book_record_id(title, _record_index),
            'managed': managed,
        })
        if _dedup_index is not None:
            t_key = _text_key(title)
            if t_key:
                _dedup_index.setdefault((fmt, t_key), []).append((_text_key(authors), book_id))
        return book_id, True

    def _collect_files(self, paths) -> list[Path]:
        files: list[Path] = []
        for item in paths:
            path = Path(item).expanduser()
            if path.is_dir():
                for found in iter_ebook_files(path):
                    try:
                        found.relative_to(self.optimized_dir)
                        continue
                    except ValueError:
                        pass
                    files.append(found)
            elif path.is_file() and path.suffix.lower() in EBOOK_EXTENSIONS:
                files.append(path)
        return files

    def import_paths(self, paths, copy: bool = True,
                     progress: Optional[Progress] = None,
                     cancel=None, group_id: int = 0) -> dict:
        raw_paths = [Path(item).expanduser().resolve() for item in paths]
        files = self._collect_files(raw_paths)
        # 通过单个非空文件夹导入时，自动以文件夹名创建一个分组并归入本次导入的书籍。
        if not group_id and files and len(raw_paths) == 1 and raw_paths[0].is_dir():
            folder_name = raw_paths[0].name.strip()
            if folder_name:
                group_id = self.db.create_local_book_group(folder_name)
        return self.import_many(
            files, copy=copy, progress=progress, cancel=cancel, group_id=group_id,
        )

    def import_many(self, paths, copy: bool = True, progress: Optional[Progress] = None,
                    calibre: str = '', cancel=None, group_id: int = 0) -> dict:
        items = list(paths)
        summary = {
            'found': len(items), 'imported': 0, 'skipped': 0, 'failed': 0,
            'errors': [], 'ids': [], 'group_id': int(group_id or 0),
        }
        calibre = calibre or find_calibre()
        dedup_index = self._build_dedup_index()
        record_index = self.db.build_book_record_index()
        for index, path in enumerate(items, 1):
            if cancel is not None and cancel.is_set():
                break
            if progress:
                progress(f'导入 {Path(path).name}', index - 1, len(items))
            try:
                book_id, created = self.import_book(
                    path, copy=copy, calibre=calibre,
                    _dedup_index=dedup_index, _record_index=record_index,
                )
                if group_id and book_id and created:
                    self.db.move_local_books_to_group([int(book_id)], int(group_id))
                if created:
                    summary['imported'] += 1
                    summary['ids'].append(int(book_id))
                else:
                    summary['skipped'] += 1
            except Exception as exc:
                summary['failed'] += 1
                summary['errors'].append(f'{Path(path).name}：{exc}')
        if progress:
            progress('导入完成', len(items), len(items))
        return summary

    def scan_directory(self, root: str | Path, progress: Optional[Progress] = None,
                       copy: bool = False, cancel=None) -> dict:
        root = Path(root).expanduser().resolve()
        if not root.is_dir():
            raise LibraryError(f'目录不存在：{root}')
        summary = self.import_paths([root], copy=copy, progress=progress, cancel=cancel)
        summary['root'] = str(root)
        return summary

    def delete_book(self, book_id: int) -> None:
        self.db.delete_local_book(book_id)

    def _safe_unlink(self, value: str, allowed_dir: Path, exclude_id: int) -> None:
        if not value or self.db.local_book_path_in_use(value, exclude_id):
            return
        try:
            target = Path(value).resolve()
            root = allowed_dir.resolve()
            if not target.is_relative_to(root):
                return
            target.unlink(missing_ok=True)
        except OSError:
            pass

    def purge_book(self, book_id: int) -> None:
        row = self.db.get_local_book_any(book_id)
        if not row:
            return
        if int(row['managed'] or 0):
            self._safe_unlink(str(row['path'] or ''), self.books_dir, book_id)
        self._safe_unlink(str(row['cover_path'] or ''), self.covers_dir, book_id)
        self._safe_unlink(str(row['optimized_path'] or ''), self.optimized_dir, book_id)
        self.db.purge_local_book(book_id)
