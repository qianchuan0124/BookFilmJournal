from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.db import Database
from app.words import title_variants


class AppleBooksError(Exception):
    pass


_APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
_IBOOKS_DATA = Path.home() / 'Library' / 'Containers' / 'com.apple.iBooksX' / 'Data' / 'Documents'
_ANNOTATION_DIR = _IBOOKS_DATA / 'AEAnnotation'
_LIBRARY_DIR = _IBOOKS_DATA / 'BKLibrary'


def _newest(directory: Path, patterns: tuple[str, ...]) -> str:
    try:
        if not directory.is_dir():
            return ''
        found = []
        for pattern in patterns:
            found.extend(directory.glob(pattern))
        found = [path for path in found if path.is_file()]
        if not found:
            return ''
        return str(max(found, key=lambda path: path.stat().st_mtime))
    except OSError:
        return ''


def default_database_paths() -> tuple[str, str]:
    """返回本机 Apple Books 的 AEAnnotation/BKLibrary 数据库路径。

    没有「完全磁盘访问权限」时，macOS 会拒绝读取容器目录，这里返回空字符串，
    由界面引导用户去系统设置授权。
    """
    annotation = _newest(_ANNOTATION_DIR, ('AEAnnotation*.sqlite', '*.sqlite'))
    library = _newest(_LIBRARY_DIR, ('BKLibrary*.sqlite', '*.sqlite'))
    return annotation, library

_KIND_LABELS = {
    'highlight': '划线',
    'bookmark': '书签',
    'note': '笔记',
    'position': '阅读位置',
    'annotation': '标注',
}


def kind_label(kind: str) -> str:
    return _KIND_LABELS.get(str(kind or ''), '标注')


def _connect(path: str | Path) -> sqlite3.Connection:
    source = Path(path).expanduser()
    if not source.is_file():
        raise AppleBooksError(f'数据库不存在：{source}')
    try:
        conn = sqlite3.connect(str(source))
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA query_only=ON')
        return conn
    except sqlite3.Error as exc:
        raise AppleBooksError(f'无法打开数据库：{exc}') from exc


def _quote(value: str) -> str:
    return '`' + value.replace('`', '``') + '`'


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(row[1]) for row in conn.execute(f'PRAGMA table_info({_quote(table)})')]


def _time_text(value) -> str:
    if value in (None, ''):
        return ''
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    try:
        moment = _APPLE_EPOCH + timedelta(seconds=number)
        return moment.astimezone().strftime('%Y-%m-%d %H:%M:%S')
    except (OverflowError, OSError, ValueError):
        return ''


def read_library(path: str | Path) -> dict[str, dict]:
    conn = _connect(path)
    try:
        tables = {
            str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        table = 'ZBKLIBRARYASSET' if 'ZBKLIBRARYASSET' in tables else (
            'ZBOOK' if 'ZBOOK' in tables else ''
        )
        if not table:
            raise AppleBooksError('没有找到 BKLibrary 的书籍表。')
        columns = _columns(conn, table)
        asset_col = next((name for name in ('ZASSETID', 'ZASSETGUID', 'ZASSETID') if name in columns), '')
        title_col = next((name for name in ('ZTITLE', 'ZTITLEFORVOICE') if name in columns), '')
        author_col = next((name for name in ('ZAUTHOR', 'ZAUTHORS') if name in columns), '')
        if not asset_col or not title_col:
            raise AppleBooksError('BKLibrary 表缺少 asset ID 或书名字段。')
        selected = [asset_col, title_col]
        if author_col:
            selected.append(author_col)
        for optional in ('ZPATH', 'ZREADINGPROGRESS', 'ZISFINISHED', 'ZLASTOPENDATE'):
            if optional in columns:
                selected.append(optional)
        rows = conn.execute(
            f'SELECT {", ".join(_quote(name) for name in selected)} FROM {_quote(table)}'
        ).fetchall()
    except sqlite3.Error as exc:
        raise AppleBooksError(f'读取 BKLibrary 失败：{exc}') from exc
    finally:
        conn.close()
    result: dict[str, dict] = {}
    for row in rows:
        asset_id = str(row[asset_col] or '').strip()
        if not asset_id:
            continue
        result[asset_id] = {
            'title': str(row[title_col] or '').strip(),
            'authors': str(row[author_col] or '').strip() if author_col else '',
            'path': str(row['ZPATH'] or '') if 'ZPATH' in selected else '',
            'progress': float(row['ZREADINGPROGRESS'] or 0) if 'ZREADINGPROGRESS' in selected else 0.0,
            'finished': bool(row['ZISFINISHED']) if 'ZISFINISHED' in selected else False,
        }
    return result


def read_annotations(annotation_path: str | Path,
                     library_path: str | Path = '') -> list[dict]:
    library = read_library(library_path) if library_path else {}
    conn = _connect(annotation_path)
    try:
        columns = _columns(conn, 'ZAEANNOTATION')
        if not columns:
            raise AppleBooksError('没有找到 Apple Books 标注表。')
        wanted = [
            'ZANNOTATIONUUID', 'ZANNOTATIONASSETID', 'ZANNOTATIONTYPE',
            'ZANNOTATIONSELECTEDTEXT', 'ZANNOTATIONNOTE', 'ZANNOTATIONLOCATION',
            'ZANNOTATIONCREATIONDATE', 'ZANNOTATIONMODIFICATIONDATE',
            'ZANNOTATIONDELETED',
        ]
        selected = [name for name in wanted if name in columns]
        rows = conn.execute(
            f'SELECT {", ".join(_quote(name) for name in selected)}'
            ' FROM ZAEANNOTATION'
        ).fetchall()
    except sqlite3.Error as exc:
        raise AppleBooksError(f'读取标注失败：{exc}') from exc
    finally:
        conn.close()
    result = []
    for row in rows:
        if 'ZANNOTATIONDELETED' in selected and row['ZANNOTATIONDELETED']:
            continue
        asset_id = str(row['ZANNOTATIONASSETID'] or '').strip() if 'ZANNOTATIONASSETID' in selected else ''
        meta = library.get(asset_id, {})
        selected_text = str(row['ZANNOTATIONSELECTEDTEXT'] or '').strip() if 'ZANNOTATIONSELECTEDTEXT' in selected else ''
        note = str(row['ZANNOTATIONNOTE'] or '').strip() if 'ZANNOTATIONNOTE' in selected else ''
        try:
            annotation_type = (
                int(row['ZANNOTATIONTYPE'] or 0)
                if 'ZANNOTATIONTYPE' in selected else 0
            )
        except (TypeError, ValueError):
            annotation_type = 0
        if note:
            kind = 'note'
        elif annotation_type == 2:
            kind = 'highlight'
        elif annotation_type == 1:
            kind = 'bookmark'
        elif annotation_type == 3:
            kind = 'position'
        else:
            kind = 'annotation'
        location = str(row['ZANNOTATIONLOCATION'] or '').strip() if 'ZANNOTATIONLOCATION' in selected else ''
        created = _time_text(row['ZANNOTATIONCREATIONDATE']) if 'ZANNOTATIONCREATIONDATE' in selected else ''
        modified = _time_text(row['ZANNOTATIONMODIFICATIONDATE']) if 'ZANNOTATIONMODIFICATIONDATE' in selected else ''
        source_id = str(row['ZANNOTATIONUUID'] or '').strip() if 'ZANNOTATIONUUID' in selected else ''
        fingerprint = hashlib.sha256(
            '|'.join([asset_id, source_id, kind, location, selected_text, note, created]).encode('utf-8')
        ).hexdigest()
        if not source_id:
            source_id = fingerprint
        result.append({
            'source_id': source_id,
            'asset_id': asset_id,
            'title': str(meta.get('title') or ''),
            'authors': str(meta.get('authors') or ''),
            'kind': kind,
            'selected_text': selected_text,
            'note': note,
            'location': location,
            'created_at': created,
            'modified_at': modified,
            'fingerprint': fingerprint,
        })
    return result


def bind_records(db: Database, annotations: list[dict]) -> dict:
    """按书名把 Apple asset 绑定到读书记录和本地书籍。"""
    index = db.build_book_record_index()
    local_books = db.list_local_books(limit=100000)
    local_by_title: dict[str, list] = {}
    for book in local_books:
        for key in title_variants(str(book['title'] or '')):
            local_by_title.setdefault(key, []).append(book)
    matched = 0
    for entry in annotations:
        title = str(entry.get('title') or '')
        if not title:
            continue
        record_id = db.find_book_record_id(title, index)
        local_id = 0
        candidates: list = []
        for key in title_variants(title):
            candidates = local_by_title.get(key, [])
            if candidates:
                break
        if candidates:
            preferred = next(
                (book for book in candidates if int(book['record_id'] or 0) == record_id
                 and record_id),
                candidates[0],
            )
            local_id = int(preferred['id'])
            if not record_id:
                record_id = int(preferred['record_id'] or 0)
        entry['record_id'] = record_id
        entry['local_book_id'] = local_id
        if record_id or local_id:
            matched += 1
    return {'matched': matched, 'total': len(annotations)}


def import_annotations(db: Database, annotation_path: str | Path,
                       library_path: str | Path = '') -> dict:
    annotations = read_annotations(annotation_path, library_path)
    binding = bind_records(db, annotations)
    result = db.import_book_annotations(
        annotations, source='apple_books',
        # Apple 重新导入不能覆盖本机编辑，也不能复活本机已删除的笔记；
        # 内容不同的条目会生成冲突，由冲突页统一处理。
        preserve_existing=True, make_conflicts=True,
    )
    return {
        'total': len(annotations),
        'matched': binding['matched'],
        'added': result['added'],
        'updated': result['updated'],
        'skipped': result.get('skipped', 0),
    }
