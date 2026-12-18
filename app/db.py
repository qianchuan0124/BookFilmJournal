import sqlite3
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

from app.config import DB_PATH, ensure_dirs
from app.cover_sync import cover_is_valid, is_custom_cover


def parse_time_text(value) -> Optional[datetime]:
    """把 ISO / 空格分隔 / 秒数等时间写法解析成 datetime，失败返回 None。"""
    text = str(value or '').strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        pass
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def is_newer_or_unknown(incoming, current) -> bool:
    """新时间比旧时间新（或无法比较）时返回 True，用于「按最新时间保存」。"""
    new_time = parse_time_text(incoming)
    old_time = parse_time_text(current)
    if new_time is None or old_time is None:
        return True
    try:
        return new_time >= old_time
    except TypeError:
        return True

def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec='seconds')


SCHEMA = '''
CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    cover_url TEXT NOT NULL DEFAULT '',
    cover_path TEXT NOT NULL DEFAULT '',
    rating INTEGER NOT NULL DEFAULT 0,
    marked_date TEXT NOT NULL DEFAULT '',
    effective_date TEXT NOT NULL DEFAULT '',
    date_overridden INTEGER NOT NULL DEFAULT 0,
    rating_overridden INTEGER NOT NULL DEFAULT 0,
    comment_overridden INTEGER NOT NULL DEFAULT 0,
    comment TEXT NOT NULL DEFAULT '',
    intro TEXT NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',
    word_count INTEGER NOT NULL DEFAULT 0,
    book_file TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'douban',
    status TEXT NOT NULL DEFAULT 'done',
    synced_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL DEFAULT '',
    deleted_by TEXT NOT NULL DEFAULT '',
    UNIQUE(media_type, subject_id, status)
);
CREATE TABLE IF NOT EXISTS doulists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_type TEXT NOT NULL DEFAULT 'movie',
    douban_id TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    item_count INTEGER NOT NULL DEFAULT 0,
    relation TEXT NOT NULL DEFAULT 'created',
    position INTEGER NOT NULL DEFAULT 0,
    synced_at TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS doulist_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    doulist_id INTEGER NOT NULL REFERENCES doulists(id) ON DELETE CASCADE,
    media_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    cover_url TEXT NOT NULL DEFAULT '',
    cover_path TEXT NOT NULL DEFAULT '',
    rating INTEGER NOT NULL DEFAULT 0,
    comment TEXT NOT NULL DEFAULT '',
    intro TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    create_time TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'done',
    duration_minutes INTEGER NOT NULL DEFAULT 0,
    pages INTEGER NOT NULL DEFAULT 0,
    word_count INTEGER NOT NULL DEFAULT 0,
    year TEXT NOT NULL DEFAULT '',
    release_date TEXT NOT NULL DEFAULT '',
    UNIQUE(doulist_id, media_type, subject_id)
);
CREATE TABLE IF NOT EXISTS plan_folders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_type TEXT NOT NULL,
    title TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL DEFAULT '',
    UNIQUE(media_type, title)
);
CREATE TABLE IF NOT EXISTS plan_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id INTEGER NOT NULL DEFAULT 0,
    media_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    cover_url TEXT NOT NULL DEFAULT '',
    cover_path TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'done',
    release_date TEXT NOT NULL DEFAULT '',
    UNIQUE(folder_id, media_type, subject_id)
);
CREATE TABLE IF NOT EXISTS book_words (
    subject_id TEXT PRIMARY KEY,
    word_count INTEGER NOT NULL DEFAULT 0,
    book_file TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS book_meta (
    subject_id TEXT PRIMARY KEY,
    pages INTEGER NOT NULL DEFAULT 0,
    pages_manual INTEGER NOT NULL DEFAULT 0,
    community_rating REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS movie_meta (
    subject_id TEXT PRIMARY KEY,
    duration_minutes INTEGER NOT NULL DEFAULT 0,
    duration_manual INTEGER NOT NULL DEFAULT 0,
    community_rating REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ignored_subjects (
    media_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(media_type, subject_id)
);
CREATE TABLE IF NOT EXISTS purged_records (
    media_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'done',
    title TEXT NOT NULL DEFAULT '',
    purged_at TEXT NOT NULL DEFAULT '',
    PRIMARY KEY(media_type, subject_id, status)
);
CREATE TABLE IF NOT EXISTS local_book_groups (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS local_books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    authors TEXT NOT NULL DEFAULT '',
    format TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    cover_path TEXT NOT NULL DEFAULT '',
    publisher TEXT NOT NULL DEFAULT '',
    language TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    series TEXT NOT NULL DEFAULT '',
    tags TEXT NOT NULL DEFAULT '',
    record_id INTEGER NOT NULL DEFAULT 0,
    managed INTEGER NOT NULL DEFAULT 0,
    optimized_path TEXT NOT NULL DEFAULT '',
    optimized_preset TEXT NOT NULL DEFAULT '',
    group_id INTEGER NOT NULL DEFAULT 0,
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS kindle_transfers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL,
    device_name TEXT NOT NULL DEFAULT '',
    device_root TEXT NOT NULL DEFAULT '',
    target_path TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    finished_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS kindle_clippings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL UNIQUE,
    title TEXT NOT NULL,
    authors TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    page TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    added_at TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS book_annotation_conflicts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    annotation_id INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    asset_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    local_text TEXT NOT NULL DEFAULT '',
    local_note TEXT NOT NULL DEFAULT '',
    incoming_text TEXT NOT NULL DEFAULT '',
    incoming_note TEXT NOT NULL DEFAULT '',
    detected_at TEXT NOT NULL DEFAULT '',
    resolved_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS book_annotations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT 'apple_books',
    source_id TEXT NOT NULL,
    asset_id TEXT NOT NULL DEFAULT '',
    record_id INTEGER NOT NULL DEFAULT 0,
    local_book_id INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    authors TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT '',
    selected_text TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    location TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    modified_at TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL DEFAULT '',
    imported_at TEXT NOT NULL DEFAULT '',
    deleted_at TEXT NOT NULL DEFAULT '',
    UNIQUE(source, source_id)
);
'''

INDEXES = '''
CREATE INDEX IF NOT EXISTS idx_records_type_date
    ON records(media_type, effective_date DESC);
CREATE INDEX IF NOT EXISTS idx_records_type_status_date
    ON records(media_type, status, effective_date DESC);
CREATE INDEX IF NOT EXISTS idx_doulist_items_list
    ON doulist_items(doulist_id, position);
CREATE INDEX IF NOT EXISTS idx_plan_items_type_position
    ON plan_items(media_type, position);
CREATE INDEX IF NOT EXISTS idx_plan_items_folder_position
    ON plan_items(folder_id, position);
CREATE INDEX IF NOT EXISTS idx_plan_folders_type_position
    ON plan_folders(media_type, position);
CREATE INDEX IF NOT EXISTS idx_local_books_deleted
    ON local_books(deleted_at);
CREATE INDEX IF NOT EXISTS idx_local_books_group_position
    ON local_books(group_id, position, id DESC);
CREATE INDEX IF NOT EXISTS idx_local_books_sha
    ON local_books(sha256);
CREATE INDEX IF NOT EXISTS idx_local_books_path
    ON local_books(path);
CREATE INDEX IF NOT EXISTS idx_kindle_transfers_book
    ON kindle_transfers(book_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_kindle_clippings_title
    ON kindle_clippings(title);
CREATE INDEX IF NOT EXISTS idx_kindle_clippings_kind
    ON kindle_clippings(kind);
CREATE INDEX IF NOT EXISTS idx_book_annotations_record
    ON book_annotations(record_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_book_annotations_local
    ON book_annotations(local_book_id);
CREATE INDEX IF NOT EXISTS idx_book_annotations_asset
    ON book_annotations(asset_id);
CREATE INDEX IF NOT EXISTS idx_book_annotation_conflicts_open
    ON book_annotation_conflicts(resolved_at, id DESC);
'''

PLAN_MIGRATE = '''
ALTER TABLE plan_items RENAME TO plan_items_old;
CREATE TABLE plan_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    folder_id INTEGER NOT NULL DEFAULT 0,
    media_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    cover_url TEXT NOT NULL DEFAULT '',
    cover_path TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT '',
    source_id TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT '',
    UNIQUE(folder_id, media_type, subject_id)
);
INSERT INTO plan_folders (media_type, title, note, position, created_at)
SELECT DISTINCT o.media_type, '默认计划', '', 0, ''
FROM plan_items_old o
WHERE NOT EXISTS (
    SELECT 1 FROM plan_folders f
    WHERE f.media_type = o.media_type AND f.title = '默认计划'
);
INSERT INTO plan_items (
    folder_id, media_type, subject_id, title, url, cover_url, cover_path,
    source, source_id, note, position, created_at
)
SELECT
    f.id, o.media_type, o.subject_id, o.title, o.url, o.cover_url, o.cover_path,
    o.source, o.source_id, o.note, o.position, o.created_at
FROM plan_items_old o
JOIN plan_folders f ON f.media_type = o.media_type AND f.title = '默认计划';
DROP TABLE plan_items_old;
'''

MIGRATE = '''
ALTER TABLE records RENAME TO records_old;
CREATE TABLE records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_type TEXT NOT NULL,
    subject_id TEXT NOT NULL,
    title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    cover_url TEXT NOT NULL DEFAULT '',
    cover_path TEXT NOT NULL DEFAULT '',
    rating INTEGER NOT NULL DEFAULT 0,
    marked_date TEXT NOT NULL DEFAULT '',
    effective_date TEXT NOT NULL DEFAULT '',
    date_overridden INTEGER NOT NULL DEFAULT 0,
    rating_overridden INTEGER NOT NULL DEFAULT 0,
    comment_overridden INTEGER NOT NULL DEFAULT 0,
    comment TEXT NOT NULL DEFAULT '',
    intro TEXT NOT NULL DEFAULT '',
    word_count INTEGER NOT NULL DEFAULT 0,
    book_file TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'douban',
    status TEXT NOT NULL DEFAULT 'done',
    synced_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT '',
    UNIQUE(media_type, subject_id, status)
);
INSERT INTO records (
    id, media_type, subject_id, title, url, cover_url, cover_path,
    rating, marked_date, effective_date, date_overridden,
    comment, intro, status, synced_at, created_at, updated_at
)
SELECT
    id, media_type, subject_id, title, url, cover_url, cover_path,
    rating, marked_date, effective_date, date_overridden,
    comment, intro, 'done', synced_at, created_at, updated_at
FROM records_old;
DROP TABLE records_old;
'''


class Database:
    def __init__(self, path: Path = DB_PATH):
        self.path = Path(path)
        ensure_dirs()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA)
            columns = [row[1] for row in conn.execute('PRAGMA table_info(records)')]
            if 'status' not in columns:
                conn.executescript(MIGRATE)
                columns = [row[1] for row in conn.execute('PRAGMA table_info(records)')]
            for column, definition in (
                ('word_count', "INTEGER NOT NULL DEFAULT 0"),
                ('book_file', "TEXT NOT NULL DEFAULT ''"),
                ('source', "TEXT NOT NULL DEFAULT 'douban'"),
                ('deleted_at', "TEXT NOT NULL DEFAULT ''"),
                ('deleted_by', "TEXT NOT NULL DEFAULT ''"),
                ('rating_overridden', 'INTEGER NOT NULL DEFAULT 0'),
                ('comment_overridden', 'INTEGER NOT NULL DEFAULT 0'),
                ('summary', "TEXT NOT NULL DEFAULT ''"),
            ):
                if column not in columns:
                    conn.execute(f'ALTER TABLE records ADD COLUMN {column} {definition}')
            conn.execute(
                "UPDATE book_annotations SET asset_id='local:title:' || title"
                " WHERE source='local' AND title<>'' AND asset_id<>'local:title:' || title"
            )
            doulist_columns = [row[1] for row in conn.execute('PRAGMA table_info(doulists)')]
            if 'relation' not in doulist_columns:
                conn.execute("ALTER TABLE doulists ADD COLUMN relation TEXT NOT NULL DEFAULT 'created'")
            if 'position' not in doulist_columns:
                conn.execute('ALTER TABLE doulists ADD COLUMN position INTEGER NOT NULL DEFAULT 0')
            if 'deleted_at' not in doulist_columns:
                conn.execute("ALTER TABLE doulists ADD COLUMN deleted_at TEXT NOT NULL DEFAULT ''")
            # iOS 侧条目带状态/时长/页数/字数/年份/上映日期，补齐列以便 Excel 双向无损。
            for table, extra in (
                ('doulist_items', (
                    ('summary', "TEXT NOT NULL DEFAULT ''"),
                    ('status', "TEXT NOT NULL DEFAULT 'done'"),
                    ('duration_minutes', 'INTEGER NOT NULL DEFAULT 0'),
                    ('pages', 'INTEGER NOT NULL DEFAULT 0'),
                    ('word_count', 'INTEGER NOT NULL DEFAULT 0'),
                    ('year', "TEXT NOT NULL DEFAULT ''"),
                    ('release_date', "TEXT NOT NULL DEFAULT ''"),
                )),
                ('plan_items', (
                    ('summary', "TEXT NOT NULL DEFAULT ''"),
                    ('status', "TEXT NOT NULL DEFAULT 'done'"),
                    ('release_date', "TEXT NOT NULL DEFAULT ''"),
                )),
                ('book_meta', (
                    ('community_rating', 'REAL NOT NULL DEFAULT 0'),
                )),
                ('movie_meta', (
                    ('community_rating', 'REAL NOT NULL DEFAULT 0'),
                )),
            ):
                present = [row[1] for row in conn.execute(f'PRAGMA table_info({table})')]
                for column, definition in extra:
                    if column not in present:
                        conn.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')
            order_marker = conn.execute(
                "SELECT value FROM settings WHERE key='doulist_order_global'"
            ).fetchone()
            if not order_marker:
                rows = conn.execute('''
                    SELECT id FROM doulists
                    ORDER BY position, relation, synced_at DESC, id
                ''').fetchall()
                for index, row in enumerate(rows):
                    conn.execute('UPDATE doulists SET position=? WHERE id=?',
                                 (index, row['id']))
                conn.execute('''
                    INSERT INTO settings(key, value) VALUES('doulist_order_global', '1')
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value
                ''')
            plan_columns = [row[1] for row in conn.execute('PRAGMA table_info(plan_items)')]
            if 'folder_id' not in plan_columns:
                conn.executescript(PLAN_MIGRATE)
            plan_columns = [row[1] for row in conn.execute('PRAGMA table_info(plan_items)')]
            if 'deleted_at' not in plan_columns:
                conn.execute("ALTER TABLE plan_items ADD COLUMN deleted_at TEXT NOT NULL DEFAULT ''")
            folder_columns = [row[1] for row in conn.execute('PRAGMA table_info(plan_folders)')]
            if 'deleted_at' not in folder_columns:
                conn.execute("ALTER TABLE plan_folders ADD COLUMN deleted_at TEXT NOT NULL DEFAULT ''")
            local_book_columns = [row[1] for row in conn.execute('PRAGMA table_info(local_books)')]
            if 'group_id' not in local_book_columns:
                conn.execute('ALTER TABLE local_books ADD COLUMN group_id INTEGER NOT NULL DEFAULT 0')
            if 'position' not in local_book_columns:
                conn.execute('ALTER TABLE local_books ADD COLUMN position INTEGER NOT NULL DEFAULT 0')
            orphans = conn.execute('''
                SELECT DISTINCT media_type FROM plan_items WHERE folder_id=0
            ''').fetchall()
            for row in orphans:
                folder = conn.execute(
                    'SELECT id FROM plan_folders WHERE media_type=? AND title=?',
                    (row['media_type'], '默认计划'),
                ).fetchone()
                if folder:
                    folder_id = int(folder['id'])
                else:
                    cursor = conn.execute('''
                        INSERT INTO plan_folders (media_type, title, note, position, created_at)
                        VALUES (?, '默认计划', '', 0, ?)
                    ''', (row['media_type'], _now()))
                    folder_id = int(cursor.lastrowid or 0)
                conn.execute('UPDATE plan_items SET folder_id=? WHERE media_type=? AND folder_id=0',
                             (folder_id, row['media_type']))
            conn.executescript(INDEXES)
            self.reconcile_summaries(conn)

    def upsert_records(self, records: Iterable[dict], mode: str = 'full') -> dict:
        if mode not in ('full', 'incremental_add', 'incremental_sync'):
            raise ValueError(f'unknown sync mode: {mode}')
        now = _now()
        inserted = 0
        updated = 0
        skipped = 0
        ignored = self.ignored_subjects()
        purged = self.purged_subjects()
        touched: set[tuple[str, str]] = set()
        with self._connect() as conn:
            for record in records:
                media_type = record['media_type']
                subject_id = str(record['subject_id'])
                status = record.get('status') or 'done'
                touched.add((media_type, subject_id))
                if (media_type, subject_id) in ignored:
                    skipped += 1
                    continue
                if (media_type, subject_id, status) in purged:
                    skipped += 1
                    continue
                existing = conn.execute(
                    'SELECT id, date_overridden, rating_overridden, comment_overridden,'
                    ' deleted_at, deleted_by, title, cover_url, cover_path FROM records'
                    ' WHERE media_type=? AND subject_id=? AND status=?',
                    (media_type, subject_id, status),
                ).fetchone()
                # 用户自选的封面（本地上传 / 其他条目链接）同步时不能被豆瓣封面顶掉。
                keep_cover = bool(existing) and is_custom_cover(
                    media_type, subject_id, existing['cover_path'] or '')
                restored = False
                if existing and existing['deleted_at']:
                    if existing['deleted_by'] != 'sync':
                        # 用户自己删除的记录，同步不再恢复
                        skipped += 1
                        continue
                    conn.execute(
                        "UPDATE records SET deleted_at='', deleted_by='', updated_at=? WHERE id=?",
                        (now, existing['id']),
                    )
                    restored = True
                if existing:
                    if mode != 'full' and not restored:
                        skipped += 1
                        # 增量同步不更新已存在的记录，但本地缺封面时补上本次下载到的封面，
                        # 否则封面文件下好了、库里路径还是空，界面永远显示不出来。
                        incoming_cover = record.get('cover_path') or ''
                        if (incoming_cover and not cover_is_valid(existing['cover_path'] or '')
                                and not is_custom_cover(media_type, subject_id,
                                                        existing['cover_path'] or '')):
                            conn.execute(
                                'UPDATE records SET cover_path=? WHERE id=?',
                                (incoming_cover, existing['id']),
                            )
                            if not existing['cover_url'] and record.get('cover_url'):
                                conn.execute(
                                    'UPDATE records SET cover_url=? WHERE id=?',
                                    (record.get('cover_url') or '', existing['id']),
                                )
                        continue
                    new_title = record.get('title', '')
                    old_title = existing['title'] or ''
                    if old_title and new_title and old_title.startswith(new_title):
                        # 保留本地更完整的标题（例如带副标题的版本）
                        new_title = old_title
                    conn.execute('''
                        UPDATE records SET
                            title=?, url=?, cover_url=?,
                            cover_path=CASE WHEN ?=1 THEN cover_path
                                            WHEN ?<>'' THEN ? ELSE cover_path END,
                            rating=CASE WHEN rating_overridden=1 THEN rating ELSE ? END,
                            marked_date=?,
                            effective_date=CASE WHEN date_overridden=1 THEN effective_date ELSE ? END,
                            comment=CASE WHEN comment_overridden=1 THEN comment ELSE ? END,
                            intro=?,
                            source=CASE WHEN source='manual' THEN source ELSE 'douban' END,
                            synced_at=?, updated_at=?
                        WHERE id=?
                    ''', (
                        new_title, record.get('url', ''), record.get('cover_url', ''),
                        int(keep_cover), record.get('cover_path', ''), record.get('cover_path', ''),
                        int(record.get('rating') or 0), record.get('marked_date', ''),
                        record.get('marked_date', ''),
                        record.get('comment', ''), record.get('intro', ''), now, now,
                        existing['id'],
                    ))
                    updated += 1
                else:
                    conn.execute('''
                        INSERT INTO records (
                            media_type, subject_id, title, url, cover_url, cover_path,
                            rating, marked_date, effective_date, date_overridden,
                            comment, intro, word_count, book_file, source, status,
                            synced_at, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        media_type, subject_id, record.get('title', ''), record.get('url', ''),
                        record.get('cover_url', ''), record.get('cover_path', ''),
                        int(record.get('rating') or 0), record.get('marked_date', ''),
                        record.get('marked_date', ''), record.get('comment', ''),
                        record.get('intro', ''), int(record.get('word_count') or 0),
                        record.get('book_file', ''), record.get('source', 'douban'),
                        status, now, now, now,
                    ))
                    inserted += 1
        self.refresh_item_fields_many(touched)
        return {'inserted': inserted, 'updated': updated, 'skipped': skipped}

    def delete_records_not_in(self, media_type: str, status: str,
                              subject_ids: Iterable[str]) -> int:
        ids = [str(subject_id) for subject_id in subject_ids]
        if not ids:
            return 0
        with self._connect() as conn:
            conn.execute('CREATE TEMP TABLE IF NOT EXISTS _sync_keep (subject_id TEXT PRIMARY KEY)')
            conn.execute('DELETE FROM _sync_keep')
            conn.executemany('INSERT OR IGNORE INTO _sync_keep(subject_id) VALUES (?)',
                             [(subject_id,) for subject_id in ids])
            now = _now()
            cursor = conn.execute('''
                UPDATE records SET deleted_at=?, deleted_by='sync', updated_at=?
                WHERE media_type=? AND status=? AND source<>'manual'
                  AND deleted_at=''
                  AND subject_id NOT IN (SELECT subject_id FROM _sync_keep)
            ''', (now, now, media_type, status))
            deleted = int(cursor.rowcount or 0)
            conn.execute('DELETE FROM _sync_keep')
        return deleted

    def add_manual_record(self, record: dict) -> int:
        now = _now()
        with self._connect() as conn:
            cursor = conn.execute('''
                INSERT INTO records (
                    media_type, subject_id, title, url, cover_url, cover_path,
                    rating, marked_date, effective_date, date_overridden,
                    comment, intro, word_count, book_file, source, status,
                    synced_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                record['media_type'], str(record['subject_id']), record.get('title', ''),
                record.get('url', ''), record.get('cover_url', ''), record.get('cover_path', ''),
                int(record.get('rating') or 0), record.get('marked_date', ''),
                record.get('effective_date') or record.get('marked_date', ''),
                int(record.get('date_overridden') or 0), record.get('comment', ''),
                record.get('intro', ''), int(record.get('word_count') or 0),
                record.get('book_file', ''), record.get('source', 'manual'),
                record.get('status') or 'done', now, now, now,
            ))
            conn.execute(
                'DELETE FROM ignored_subjects WHERE media_type=? AND subject_id=?',
                (record['media_type'], str(record['subject_id'])),
            )
            conn.execute(
                'DELETE FROM purged_records WHERE media_type=? AND subject_id=? AND status=?',
                (record['media_type'], str(record['subject_id']),
                 record.get('status') or 'done'),
            )
            record_id = int(cursor.lastrowid or 0)
        self.refresh_item_fields(record['media_type'], str(record['subject_id']))
        return record_id

    def import_records(self, records: Iterable[dict]) -> dict:
        now = _now()
        inserted = 0
        updated = 0
        skipped = 0
        ignored = self.ignored_subjects()
        purged = self.purged_subjects()
        touched: set[tuple[str, str]] = set()
        with self._connect() as conn:
            for record in records:
                media_type = record['media_type']
                subject_id = str(record['subject_id'])
                status = record.get('status') or 'done'
                # 换源忽略的旧条目、彻底删除的墓碑都不再从 Excel 导入回来。
                if (media_type, subject_id) in ignored:
                    skipped += 1
                    continue
                if (media_type, subject_id, status) in purged:
                    skipped += 1
                    continue
                existing = conn.execute(
                    'SELECT id, rating_overridden, comment_overridden FROM records'
                    ' WHERE media_type=? AND subject_id=? AND status=?',
                    (media_type, subject_id, status),
                ).fetchone()
                rating_overridden = record.get('rating_overridden')
                if rating_overridden is None:
                    rating_overridden = existing['rating_overridden'] if existing else 0
                comment_overridden = record.get('comment_overridden')
                if comment_overridden is None:
                    comment_overridden = existing['comment_overridden'] if existing else 0
                values = (
                    record.get('title', ''), record.get('url', ''),
                    record.get('cover_url', ''), record.get('cover_path', ''),
                    int(record.get('rating') or 0), record.get('marked_date', ''),
                    record.get('effective_date') or record.get('marked_date', ''),
                    int(record.get('date_overridden') or 0),
                    int(rating_overridden or 0),
                    int(comment_overridden or 0),
                    record.get('comment', ''),
                    record.get('intro', ''), int(record.get('word_count') or 0),
                    record.get('book_file', ''), record.get('source', 'excel'),
                )
                if existing:
                    conn.execute('''
                        UPDATE records SET
                            title=?, url=?, cover_url=?, cover_path=?, rating=?,
                            marked_date=?, effective_date=?, date_overridden=?,
                            rating_overridden=?, comment_overridden=?,
                            comment=?, intro=?, word_count=?, book_file=?, source=?,
                            deleted_at='', synced_at=?, updated_at=?
                        WHERE id=?
                    ''', (*values, now, now, existing['id']))
                    updated += 1
                else:
                    conn.execute('''
                        INSERT INTO records (
                            media_type, subject_id, title, url, cover_url, cover_path,
                            rating, marked_date, effective_date, date_overridden,
                            rating_overridden, comment_overridden,
                            comment, intro, word_count, book_file, source, status,
                            synced_at, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        media_type, subject_id, *values, status, now, now, now,
                    ))
                    inserted += 1
        self.refresh_item_fields_many(touched)
        return {'inserted': inserted, 'updated': updated, 'skipped': skipped}

    def import_deleted_records(self, records: Iterable[dict]) -> dict:
        now = _now()
        inserted = 0
        updated = 0
        skipped = 0
        touched: set[tuple[str, str]] = set()
        with self._connect() as conn:
            for record in records:
                media_type = record['media_type']
                subject_id = str(record['subject_id'])
                status = record.get('status') or 'done'
                touched.add((media_type, subject_id))
                existing = conn.execute(
                    'SELECT id, deleted_at, rating_overridden, comment_overridden FROM records'
                    ' WHERE media_type=? AND subject_id=? AND status=?',
                    (media_type, subject_id, status),
                ).fetchone()
                if existing and not existing['deleted_at']:
                    skipped += 1
                    continue
                rating_overridden = record.get('rating_overridden')
                if rating_overridden is None:
                    rating_overridden = existing['rating_overridden'] if existing else 0
                comment_overridden = record.get('comment_overridden')
                if comment_overridden is None:
                    comment_overridden = existing['comment_overridden'] if existing else 0
                deleted_at = record.get('deleted_at') or now
                deleted_by = record.get('deleted_by') or 'user'
                values = (
                    record.get('title', ''), record.get('url', ''),
                    record.get('cover_url', ''), record.get('cover_path', ''),
                    int(record.get('rating') or 0), record.get('marked_date', ''),
                    record.get('effective_date') or record.get('marked_date', ''),
                    int(record.get('date_overridden') or 0),
                    int(rating_overridden or 0),
                    int(comment_overridden or 0),
                    record.get('comment', ''),
                    record.get('intro', ''), int(record.get('word_count') or 0),
                    record.get('book_file', ''), record.get('source', 'excel'),
                )
                if existing:
                    conn.execute('''
                        UPDATE records SET
                            title=?, url=?, cover_url=?, cover_path=?, rating=?,
                            marked_date=?, effective_date=?, date_overridden=?,
                            rating_overridden=?, comment_overridden=?,
                            comment=?, intro=?, word_count=?, book_file=?, source=?,
                            deleted_at=?, deleted_by=?, synced_at=?, updated_at=?
                        WHERE id=?
                    ''', (*values, deleted_at, deleted_by, now, now, existing['id']))
                    updated += 1
                else:
                    conn.execute('''
                        INSERT INTO records (
                            media_type, subject_id, title, url, cover_url, cover_path,
                            rating, marked_date, effective_date, date_overridden,
                            rating_overridden, comment_overridden,
                            comment, intro, word_count, book_file, source, status,
                            deleted_at, deleted_by, synced_at, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        media_type, subject_id, *values, status, deleted_at, deleted_by,
                        now, now, now,
                    ))
                    inserted += 1
        self.refresh_item_fields_many(touched)
        return {'inserted': inserted, 'updated': updated, 'skipped': skipped}

    def records_with_cover_url(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('''
                SELECT id, media_type, subject_id, title, url, cover_url, cover_path
                FROM records
                WHERE deleted_at='' AND (cover_url<>'' OR cover_path='')
            ''').fetchall()

    def set_record_cover(self, record_id: int, cover_path: str,
                         cover_url: Optional[str] = None) -> None:
        with self._connect() as conn:
            if cover_url:
                conn.execute(
                    "UPDATE records SET cover_path=?, cover_url=CASE WHEN cover_url=''"
                    ' THEN ? ELSE cover_url END, updated_at=? WHERE id=?',
                    (cover_path, cover_url, _now(), record_id),
                )
            else:
                conn.execute(
                    'UPDATE records SET cover_path=?, updated_at=? WHERE id=?',
                    (cover_path, _now(), record_id),
                )
            # 豆列/计划里还没有自己封面的同条目，跟着记录一起换封面。
            row = conn.execute(
                'SELECT media_type, subject_id FROM records WHERE id=?', (record_id,)
            ).fetchone()
            if row is not None and cover_path:
                for table in ('doulist_items', 'plan_items'):
                    conn.execute(
                        f"UPDATE {table} SET cover_path=?"
                        ' WHERE media_type=? AND subject_id=? AND cover_path=\'\'',
                        (cover_path, row['media_type'], str(row['subject_id'])),
                    )
                    if cover_url:
                        conn.execute(
                            f"UPDATE {table} SET cover_url=?"
                            ' WHERE media_type=? AND subject_id=? AND cover_url=\'\'',
                            (cover_url, row['media_type'], str(row['subject_id'])),
                        )

    def subject_release_date(self, media_type: str, subject_id: str) -> str:
        """条目在豆列/计划里记录的首映（出版）日期，没有就返回空串。"""
        sid = str(subject_id)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT MAX(release_date) AS value FROM doulist_items"
                " WHERE media_type=? AND subject_id=? AND release_date<>''",
                (media_type, sid),
            ).fetchone()
            if row and (row['value'] or ''):
                return str(row['value'])
            row = conn.execute(
                "SELECT MAX(release_date) AS value FROM plan_items"
                " WHERE media_type=? AND subject_id=? AND release_date<>''",
                (media_type, sid),
            ).fetchone()
        return str(row['value']) if row and (row['value'] or '') else ''

    def doulist_items_with_cover_url(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('''
                SELECT i.id, i.media_type, i.subject_id, i.title, i.url,
                       i.cover_url, i.cover_path
                FROM doulist_items i
                JOIN doulists d ON d.id=i.doulist_id AND d.deleted_at=''
                WHERE i.cover_url<>'' OR i.cover_path=''
            ''').fetchall()

    def plan_items_with_cover_url(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('''
                SELECT id, media_type, subject_id, title, url, cover_url, cover_path
                FROM plan_items
                WHERE deleted_at='' AND (cover_url<>'' OR cover_path='')
            ''').fetchall()

    def fill_item_covers_from_records(self) -> int:
        """豆列/计划条目缺封面时，从同豆瓣条目的记录里借一份（恢复 iOS 快照后常见）。

        iOS 快照的计划条目不带封面地址；如果本机有对应记录且已有封面文件，直接复用，
        不必再走一次豆瓣补全。
        """
        updated = 0
        with self._connect() as conn:
            covers = {}
            for row in conn.execute(
                "SELECT media_type, subject_id, cover_url, cover_path FROM records"
                " WHERE deleted_at='' AND (cover_url<>'' OR cover_path<>'')"
            ):
                covers.setdefault((row['media_type'], str(row['subject_id'])),
                                  (row['cover_url'] or '', row['cover_path'] or ''))
            if not covers:
                return 0
            for table in ('doulist_items', 'plan_items'):
                rows = conn.execute(
                    f'SELECT id, media_type, subject_id, cover_url, cover_path FROM {table}'
                ).fetchall()
                for row in rows:
                    url, path = covers.get((row['media_type'], str(row['subject_id'])), ('', ''))
                    if not url and not path:
                        continue
                    new_url = row['cover_url'] or url
                    new_path = row['cover_path'] or path
                    if new_url == (row['cover_url'] or '') and new_path == (row['cover_path'] or ''):
                        continue
                    conn.execute(
                        f'UPDATE {table} SET cover_url=?, cover_path=? WHERE id=?',
                        (new_url, new_path, row['id']),
                    )
                    updated += 1
        return updated

    def set_doulist_item_cover(self, item_id: int, cover_path: str,
                               cover_url: Optional[str] = None) -> None:
        with self._connect() as conn:
            if cover_url:
                conn.execute(
                    "UPDATE doulist_items SET cover_path=?, cover_url=CASE WHEN cover_url=''"
                    ' THEN ? ELSE cover_url END WHERE id=?',
                    (cover_path, cover_url, int(item_id)),
                )
                return
            conn.execute('UPDATE doulist_items SET cover_path=? WHERE id=?',
                         (cover_path, int(item_id)))

    def set_plan_item_cover(self, item_id: int, cover_path: str,
                            cover_url: Optional[str] = None) -> None:
        with self._connect() as conn:
            if cover_url:
                conn.execute(
                    "UPDATE plan_items SET cover_path=?, cover_url=CASE WHEN cover_url=''"
                    ' THEN ? ELSE cover_url END WHERE id=?',
                    (cover_path, cover_url, int(item_id)),
                )
                return
            conn.execute('UPDATE plan_items SET cover_path=? WHERE id=?',
                         (cover_path, int(item_id)))

    def book_subjects_for_meta(self) -> list[dict]:
        """记录、豆列、计划中出现过的全部书籍（去重），用于补全页数等信息。"""
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT subject_id, MAX(title) AS title FROM (
                    SELECT subject_id, title FROM records
                    WHERE media_type='book' AND deleted_at=''
                    UNION ALL
                    SELECT i.subject_id, i.title FROM doulist_items i
                    JOIN doulists d ON d.id=i.doulist_id AND d.deleted_at=''
                    WHERE i.media_type='book'
                    UNION ALL
                    SELECT subject_id, title FROM plan_items
                    WHERE media_type='book' AND deleted_at=''
                )
                GROUP BY subject_id
                ORDER BY title
            ''').fetchall()
        return [{'subject_id': str(row['subject_id']), 'title': row['title'] or ''}
                for row in rows]

    def movie_subjects_for_meta(self) -> list[dict]:
        """记录、豆列、计划中出现过的全部影视（去重），用于补全时长。"""
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT subject_id, MAX(title) AS title, MAX(intro) AS intro FROM (
                    SELECT subject_id, title, intro FROM records
                    WHERE media_type='movie' AND deleted_at=''
                    UNION ALL
                    SELECT i.subject_id, i.title, i.intro FROM doulist_items i
                    JOIN doulists d ON d.id=i.doulist_id AND d.deleted_at=''
                    WHERE i.media_type='movie'
                    UNION ALL
                    SELECT subject_id, title, '' AS intro FROM plan_items
                    WHERE media_type='movie' AND deleted_at=''
                )
                GROUP BY subject_id
                ORDER BY title
            """).fetchall()
        return [{'subject_id': str(row['subject_id']), 'title': row['title'] or '',
                 'intro': row['intro'] or ''} for row in rows]

    def set_word_count(self, record_id: int, word_count: int, book_file: str = '') -> None:
        with self._connect() as conn:
            row = conn.execute(
                'SELECT media_type, subject_id FROM records WHERE id=?', (record_id,)
            ).fetchone()
            conn.execute('''
                UPDATE records SET word_count=?, book_file=?, updated_at=? WHERE id=?
            ''', (int(word_count or 0), book_file, _now(), record_id))
        if row:
            self.refresh_item_fields(row['media_type'], row['subject_id'])

    def update_record_fields(self, record_id: int, rating: Optional[int] = None,
                             comment: Optional[str] = None,
                             word_count: Optional[int] = None) -> None:
        updates = ['updated_at=?']
        params: list = [_now()]
        if rating is not None:
            value = max(0, min(5, int(rating)))
            updates.append('rating=?')
            updates.append('rating_overridden=CASE WHEN rating<>? THEN 1 ELSE rating_overridden END')
            params.extend((value, value))
        if comment is not None:
            updates.append('comment=?')
            updates.append('comment_overridden=CASE WHEN comment<>? THEN 1 ELSE comment_overridden END')
            params.extend((comment, comment))
        if word_count is not None:
            updates.append('word_count=?')
            params.append(max(0, int(word_count)))
        params.append(record_id)
        with self._connect() as conn:
            conn.execute(f"UPDATE records SET {', '.join(updates)} WHERE id=?", params)
            row = conn.execute(
                'SELECT media_type, subject_id FROM records WHERE id=?', (record_id,)
            ).fetchone()
        if row:
            self.refresh_item_fields(row['media_type'], row['subject_id'])

    def list_records(self, media_type: str, month: Optional[str] = None,
                     status: str = 'done', start_date: str = '',
                     end_date: str = '') -> list[sqlite3.Row]:
        query = "SELECT * FROM records WHERE media_type=? AND status=? AND deleted_at=''"
        params: list = [media_type, status]
        if month:
            query += " AND substr(effective_date, 1, 7)=?"
            params.append(month)
        if start_date:
            query += ' AND effective_date>=?'
            params.append(start_date)
        if end_date:
            query += ' AND effective_date<=?'
            params.append(end_date)
        query += ' ORDER BY effective_date DESC, rating DESC, title'
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def list_all_records(self, media_type: Optional[str] = None,
                         status: Optional[str] = None) -> list[sqlite3.Row]:
        query = 'SELECT * FROM records'
        conditions = ["deleted_at=''"]
        params = []
        if media_type:
            conditions.append('media_type=?')
            params.append(media_type)
        if status:
            conditions.append('status=?')
            params.append(status)
        if conditions:
            query += ' WHERE ' + ' AND '.join(conditions)
        query += ' ORDER BY media_type, status, effective_date DESC, title'
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def date_bounds(self, media_type: str, status: str = 'done') -> tuple[str, str]:
        with self._connect() as conn:
            row = conn.execute('''
                SELECT MIN(effective_date) AS first, MAX(effective_date) AS last
                FROM records
                WHERE media_type=? AND status=? AND effective_date<>'' AND deleted_at=''
            ''', (media_type, status)).fetchone()
        return (row['first'] or '', row['last'] or '') if row else ('', '')

    def grouped_records(self, media_type: str, status: str = 'done') -> list[tuple[str, list[sqlite3.Row]]]:
        rows = self.list_records(media_type, status=status)
        groups: dict[str, list[sqlite3.Row]] = {}
        for row in rows:
            groups.setdefault(row['effective_date'] or '未设置', []).append(row)
        return list(groups.items())

    def get_record(self, record_id: int) -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('SELECT * FROM records WHERE id=?', (record_id,)).fetchone()

    def find_record(self, media_type: str, subject_id: str,
                    status: str = 'done') -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('''
                SELECT * FROM records
                WHERE media_type=? AND subject_id=? AND status=? AND deleted_at=''
            ''', (media_type, str(subject_id), status)).fetchone()

    def find_record_any(self, media_type: str, subject_id: str) -> Optional[sqlite3.Row]:
        """按条目找记录，不限定状态；已看/已读优先于想看/想读。"""
        with self._connect() as conn:
            return conn.execute('''
                SELECT * FROM records
                WHERE media_type=? AND subject_id=? AND deleted_at=''
                ORDER BY CASE status WHEN 'done' THEN 0 ELSE 1 END, id
                LIMIT 1
            ''', (media_type, str(subject_id))).fetchone()

    def find_deleted_record(self, media_type: str, subject_id: str,
                            status: str = 'done') -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('''
                SELECT * FROM records
                WHERE media_type=? AND subject_id=? AND status=? AND deleted_at<>''
            ''', (media_type, str(subject_id), status)).fetchone()

    def set_effective_date(self, record_id: int, date_str: str) -> None:
        with self._connect() as conn:
            conn.execute(
                'UPDATE records SET effective_date=?, date_overridden=1, updated_at=? WHERE id=?',
                (date_str, _now(), record_id),
            )

    def reset_effective_date(self, record_id: int) -> None:
        with self._connect() as conn:
            conn.execute('''
                UPDATE records SET effective_date=marked_date, date_overridden=0, updated_at=?
                WHERE id=?
            ''', (_now(), record_id))

    def change_record_status(self, record_id: int, status: str) -> bool:
        if status not in ('done', 'wish'):
            return False
        with self._connect() as conn:
            row = conn.execute(
                'SELECT media_type, subject_id, status FROM records WHERE id=?',
                (record_id,),
            ).fetchone()
            if not row:
                return False
            if row['status'] == status:
                return True
            duplicate = conn.execute('''
                SELECT id FROM records
                WHERE media_type=? AND subject_id=? AND status=? AND id<>?
            ''', (row['media_type'], row['subject_id'], status, record_id)).fetchone()
            if duplicate:
                return False
            conn.execute('UPDATE records SET status=?, updated_at=? WHERE id=?',
                         (status, _now(), record_id))
        self.refresh_item_fields(row['media_type'], row['subject_id'])
        return True

    def soft_delete_record(self, record_id: int) -> None:
        now = _now()
        with self._connect() as conn:
            row = conn.execute(
                'SELECT media_type, subject_id FROM records WHERE id=?', (record_id,)
            ).fetchone()
            conn.execute(
                "UPDATE records SET deleted_at=?, deleted_by='user', updated_at=? WHERE id=?",
                (now, now, record_id),
            )
        if row:
            self.refresh_item_fields(row['media_type'], row['subject_id'])

    def ignored_subjects(self, media_type: Optional[str] = None) -> set[tuple[str, str]]:
        query = 'SELECT media_type, subject_id FROM ignored_subjects'
        params: list = []
        if media_type:
            query += ' WHERE media_type=?'
            params.append(media_type)
        with self._connect() as conn:
            return {(row['media_type'], row['subject_id'])
                    for row in conn.execute(query, params)}

    def list_ignored_subjects(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                'SELECT media_type, subject_id, created_at FROM ignored_subjects'
                ' ORDER BY media_type, subject_id'
            ).fetchall()

    def ignore_subject(self, media_type: str, subject_id: str,
                       created_at: str = '') -> None:
        with self._connect() as conn:
            conn.execute(
                'INSERT OR IGNORE INTO ignored_subjects(media_type, subject_id, created_at)'
                ' VALUES (?, ?, ?)',
                (media_type, str(subject_id), created_at or _now()),
            )

    def unignore_subject(self, media_type: str, subject_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                'DELETE FROM ignored_subjects WHERE media_type=? AND subject_id=?',
                (media_type, str(subject_id)),
            )

    def change_record_source(self, record_id: int, detail: dict) -> bool:
        """把记录换成另一个豆瓣条目（保留本地日期、短评与本地评分）"""
        subject_id = str(detail['subject_id'])
        now = _now()
        with self._connect() as conn:
            row = conn.execute(
                'SELECT media_type, status, rating_overridden FROM records WHERE id=?',
                (record_id,),
            ).fetchone()
            if not row:
                return False
            conflict = conn.execute(
                'SELECT id FROM records'
                ' WHERE media_type=? AND subject_id=? AND status=? AND id<>?',
                (row['media_type'], subject_id, row['status'], record_id),
            ).fetchone()
            if conflict:
                return False
            cover_path = detail.get('cover_path') or ''
            old_subject_id = conn.execute(
                'SELECT subject_id FROM records WHERE id=?', (record_id,)
            ).fetchone()['subject_id']
            conn.execute('''
                UPDATE records SET
                    subject_id=?, title=?, url=?, cover_url=?,
                    cover_path=CASE WHEN ?<>'' THEN ? ELSE cover_path END,
                    intro=?,
                    rating=CASE WHEN ?=1 THEN rating ELSE ? END,
                    source='manual',
                    synced_at=?, updated_at=?
                WHERE id=?
            ''', (
                subject_id, detail.get('title', ''), detail.get('url', ''),
                detail.get('cover_url', ''), cover_path, cover_path,
                detail.get('intro', ''), int(row['rating_overridden'] or 0),
                int(detail.get('rating') or 0), now, now, record_id,
            ))
            # 换源后旧条目不再参与同步，避免同步时又冒出一条；新条目解除忽略
            if old_subject_id and str(old_subject_id) != subject_id:
                conn.execute(
                    'INSERT OR IGNORE INTO ignored_subjects(media_type, subject_id, created_at)'
                    ' VALUES (?, ?, ?)',
                    (row['media_type'], str(old_subject_id), now),
                )
            conn.execute(
                'DELETE FROM ignored_subjects WHERE media_type=? AND subject_id=?',
                (row['media_type'], subject_id),
            )
        return True

    def clear_field_overrides(self, record_id: int) -> None:
        """允许后续同步覆盖本地评分与短评"""
        with self._connect() as conn:
            conn.execute(
                'UPDATE records SET rating_overridden=0, comment_overridden=0, updated_at=?'
                ' WHERE id=?',
                (_now(), record_id),
            )

    def restore_record(self, record_id: int) -> None:
        with self._connect() as conn:
            row = conn.execute(
                'SELECT media_type, subject_id FROM records WHERE id=?', (record_id,)
            ).fetchone()
            conn.execute(
                "UPDATE records SET deleted_at='', deleted_by='', updated_at=? WHERE id=?",
                (_now(), record_id),
            )
        if row:
            self.refresh_item_fields(row['media_type'], row['subject_id'])

    def hard_delete_record(self, record_id: int) -> None:
        now = _now()
        with self._connect() as conn:
            row = conn.execute(
                'SELECT media_type, subject_id, status, title FROM records WHERE id=?',
                (record_id,),
            ).fetchone()
            if row is not None:
                conn.execute('''
                    INSERT OR REPLACE INTO purged_records
                        (media_type, subject_id, status, title, purged_at)
                    VALUES (?, ?, ?, ?, ?)
                ''', (row['media_type'], row['subject_id'], row['status'],
                      row['title'], now))
            conn.execute('DELETE FROM records WHERE id=?', (record_id,))
        if row is not None:
            self.refresh_item_fields(row['media_type'], row['subject_id'])

    def purged_subjects(self) -> set[tuple[str, str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                'SELECT media_type, subject_id, status FROM purged_records'
            ).fetchall()
        return {(row['media_type'], row['subject_id'], row['status']) for row in rows}

    def list_purged_records(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                'SELECT * FROM purged_records ORDER BY purged_at DESC, title'
            ).fetchall()

    def clear_sync_state(self) -> dict:
        with self._connect() as conn:
            purged = conn.execute('SELECT COUNT(*) FROM purged_records').fetchone()[0]
            ignored = conn.execute('SELECT COUNT(*) FROM ignored_subjects').fetchone()[0]
            conn.execute('DELETE FROM purged_records')
            conn.execute('DELETE FROM ignored_subjects')
        return {'purged': int(purged or 0), 'ignored': int(ignored or 0)}

    def import_purged_records(self, records: Iterable[dict]) -> dict:
        now = _now()
        saved = 0
        deleted = 0
        with self._connect() as conn:
            for record in records:
                media_type = record['media_type']
                subject_id = str(record['subject_id'])
                status = record.get('status') or 'done'
                conn.execute('''
                    INSERT OR REPLACE INTO purged_records
                        (media_type, subject_id, status, title, purged_at)
                    VALUES (?, ?, ?, ?, ?)
                ''', (media_type, subject_id, status,
                      record.get('title', ''), record.get('purged_at') or now))
                cursor = conn.execute(
                    'DELETE FROM records WHERE media_type=? AND subject_id=? AND status=?',
                    (media_type, subject_id, status),
                )
                deleted += int(cursor.rowcount or 0)
                saved += 1
        return {'saved': saved, 'deleted': deleted}

    def purge_all_recycle(self) -> dict:
        now = _now()
        counts = {'records': 0, 'doulists': 0, 'plan_folders': 0, 'plan_items': 0}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, media_type, subject_id, status, title FROM records"
                " WHERE deleted_at<>''"
            ).fetchall()
            for row in rows:
                conn.execute('''
                    INSERT OR REPLACE INTO purged_records
                        (media_type, subject_id, status, title, purged_at)
                    VALUES (?, ?, ?, ?, ?)
                ''', (row['media_type'], row['subject_id'], row['status'],
                      row['title'], now))
                conn.execute('DELETE FROM records WHERE id=?', (row['id'],))
            counts['records'] = len(rows)

            doulists = conn.execute(
                "SELECT id FROM doulists WHERE deleted_at<>''"
            ).fetchall()
            for row in doulists:
                conn.execute('DELETE FROM doulist_items WHERE doulist_id=?', (row['id'],))
                conn.execute('DELETE FROM doulists WHERE id=?', (row['id'],))
            counts['doulists'] = len(doulists)

            folders = conn.execute(
                "SELECT id FROM plan_folders WHERE deleted_at<>''"
            ).fetchall()
            for row in folders:
                conn.execute('DELETE FROM plan_items WHERE folder_id=?', (row['id'],))
                conn.execute('DELETE FROM plan_folders WHERE id=?', (row['id'],))
            counts['plan_folders'] = len(folders)

            cursor = conn.execute("DELETE FROM plan_items WHERE deleted_at<>''")
            counts['plan_items'] = int(cursor.rowcount or 0)
        return counts

    def list_deleted_records(self, media_type: str,
                             status: Optional[str] = None) -> list[sqlite3.Row]:
        query = "SELECT * FROM records WHERE media_type=? AND deleted_at<>''"
        params: list = [media_type]
        if status:
            query += ' AND status=?'
            params.append(status)
        query += ' ORDER BY deleted_at DESC, id DESC'
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def list_deleted_doulists(self, media_type: Optional[str] = None) -> list[sqlite3.Row]:
        query = '''
            SELECT d.*,
                (SELECT COUNT(*) FROM doulist_items i
                 WHERE i.doulist_id=d.id) AS local_count,
                (SELECT i.cover_path FROM doulist_items i
                 WHERE i.doulist_id=d.id AND i.cover_path<>''
                 ORDER BY i.position, i.id LIMIT 1) AS cover_path
            FROM doulists d
            WHERE d.deleted_at<>''
        '''
        params: list = []
        if media_type:
            query += ' AND d.media_type=?'
            params.append(media_type)
        query += ' ORDER BY d.deleted_at DESC, d.id DESC'
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def soft_delete_doulist(self, doulist_id: int) -> None:
        with self._connect() as conn:
            conn.execute('UPDATE doulists SET deleted_at=? WHERE id=?', (_now(), doulist_id))

    def restore_doulist(self, doulist_id: int) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE doulists SET deleted_at='', position=-1 WHERE id=?",
                         (doulist_id,))
            rows = conn.execute('''
                SELECT id FROM doulists WHERE deleted_at='' ORDER BY position, id
            ''').fetchall()
            for position, row in enumerate(rows):
                conn.execute('UPDATE doulists SET position=? WHERE id=?',
                             (position, row['id']))

    def hard_delete_doulist(self, doulist_id: int) -> None:
        with self._connect() as conn:
            conn.execute('DELETE FROM doulist_items WHERE doulist_id=?', (doulist_id,))
            conn.execute('DELETE FROM doulists WHERE id=?', (doulist_id,))

    def months(self, media_type: str, status: str = 'done') -> list[str]:
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT DISTINCT substr(effective_date, 1, 7) AS month
                FROM records
                WHERE media_type=? AND status=? AND effective_date<>'' AND deleted_at=''
                ORDER BY month DESC
            ''', (media_type, status)).fetchall()
        return [row['month'] for row in rows]

    def years(self, media_type: str, status: str = 'done') -> list[str]:
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT DISTINCT substr(effective_date, 1, 4) AS year
                FROM records
                WHERE media_type=? AND status=? AND effective_date<>'' AND deleted_at=''
                ORDER BY year DESC
            ''', (media_type, status)).fetchall()
        return [row['year'] for row in rows]

    def done_subject_ids(self, media_type: str) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT subject_id FROM records
                WHERE media_type=? AND status='done' AND deleted_at=''
            ''', (media_type,)).fetchall()
        return {str(row['subject_id']) for row in rows}

    def intro_map(self, media_type: str) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT subject_id, MAX(intro) AS intro
                FROM records WHERE media_type=? AND deleted_at=''
                GROUP BY subject_id
            ''', (media_type,)).fetchall()
        return {str(row['subject_id']): row['intro'] or '' for row in rows}

    def word_count_map(self, media_type: str = 'book',
                       include_items: bool = False) -> dict[str, int]:
        """subject_id → 字数。include_items=True 时把豆列条目自带的字数也算上。

        iOS 只在「已读」记录的 book_words 里写字数，豆列/计划里独有的书字数
        只存在 doulist_items.word_count；展示与导出用 include_items=True，
        统计本机书籍文件时仍用默认值，避免把外来字数算进本地统计。
        """
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT subject_id, MAX(word_count) AS word_count
                FROM records WHERE media_type=? AND deleted_at=''
                GROUP BY subject_id
            ''', (media_type,)).fetchall()
            result = {str(row['subject_id']): int(row['word_count'] or 0) for row in rows}
            if media_type == 'book':
                for row in conn.execute('SELECT subject_id, word_count FROM book_words'):
                    subject_id = str(row['subject_id'])
                    result[subject_id] = max(result.get(subject_id, 0),
                                             int(row['word_count'] or 0))
                if include_items:
                    for row in conn.execute(
                            "SELECT subject_id, MAX(word_count) AS word_count"
                            " FROM doulist_items WHERE media_type='book' AND word_count>0"
                            " GROUP BY subject_id"):
                        subject_id = str(row['subject_id'])
                        result[subject_id] = max(result.get(subject_id, 0),
                                                 int(row['word_count'] or 0))
        return result

    def set_book_word(self, subject_id: str, word_count: int, book_file: str = '') -> None:
        with self._connect() as conn:
            conn.execute('''
                INSERT INTO book_words(subject_id, word_count, book_file, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(subject_id) DO UPDATE SET
                    word_count=excluded.word_count,
                    book_file=excluded.book_file,
                    updated_at=excluded.updated_at
            ''', (str(subject_id), int(word_count or 0), book_file, _now()))

    def book_word_entries(self) -> list[dict]:
        """所有书籍的字数（记录表 + 豆列/计划统计结果），按 subject_id 合并。"""
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT subject_id, MAX(word_count) AS word_count,
                       MAX(book_file) AS book_file
                FROM (
                    SELECT subject_id, word_count, book_file FROM records
                    WHERE media_type='book' AND deleted_at='' AND word_count>0
                    UNION ALL
                    SELECT subject_id, word_count, book_file FROM book_words
                    WHERE word_count>0
                )
                GROUP BY subject_id
                ORDER BY subject_id
            ''').fetchall()
        return [{'subject_id': str(row['subject_id']),
                 'word_count': int(row['word_count'] or 0),
                 'book_file': row['book_file'] or ''} for row in rows]

    def set_word_count_for_subject(self, subject_id: str, word_count: int,
                                   book_file: str = '') -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute('''
                UPDATE records SET word_count=?, updated_at=?
                WHERE media_type='book' AND subject_id=? AND deleted_at=''
            ''', (int(word_count or 0), now, str(subject_id)))
        self.set_book_word(subject_id, word_count, book_file)
        self.refresh_item_fields('book', subject_id)

    def book_page_entries(self) -> list[dict]:
        """已固化的书籍页数，随数据库快照一起同步。"""
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT subject_id, pages, pages_manual, updated_at FROM book_meta
                WHERE pages>0 OR pages_manual=1
                ORDER BY subject_id
            ''').fetchall()
        return [{'subject_id': str(row['subject_id']),
                 'pages': int(row['pages'] or 0),
                 'pages_manual': bool(row['pages_manual']),
                 'updated_at': row['updated_at'] or ''} for row in rows]

    def get_book_pages_for_record(self, record_id: int) -> int:
        """按关联的豆瓣记录 ID 查该书已知页数（未关联或无页数返回 0）。"""
        rid = int(record_id or 0)
        if rid <= 0:
            return 0
        with self._connect() as conn:
            row = conn.execute('''
                SELECT bm.pages
                FROM records r
                JOIN book_meta bm ON bm.subject_id = r.subject_id
                WHERE r.id = ? AND r.media_type = 'book' AND r.deleted_at = ''
                  AND bm.pages > 0
                LIMIT 1
            ''', (rid,)).fetchone()
        return int(row[0] or 0) if row else 0

    def set_book_pages(self, subject_id: str, pages: Optional[int],
                       manual: bool = False, updated_at: str = '') -> None:
        pages = max(0, int(pages or 0))
        stamp = updated_at or _now()
        with self._connect() as conn:
            existing = conn.execute(
                'SELECT pages, pages_manual, updated_at FROM book_meta WHERE subject_id=?',
                (str(subject_id),),
            ).fetchone()
            if existing and int(existing[0]) == pages and bool(existing[1]) == bool(manual):
                return
            if existing and not is_newer_or_unknown(stamp, existing['updated_at']):
                return
            if manual:
                conn.execute('''
                    INSERT INTO book_meta(subject_id, pages, pages_manual, updated_at)
                    VALUES (?, ?, 1, ?)
                    ON CONFLICT(subject_id) DO UPDATE SET
                        pages=excluded.pages,
                        pages_manual=1,
                        updated_at=excluded.updated_at
                ''', (str(subject_id), pages, stamp))
            else:
                # 抓取到的页数不覆盖手动值。
                conn.execute('''
                    INSERT INTO book_meta(subject_id, pages, pages_manual, updated_at)
                    VALUES (?, ?, 0, ?)
                    ON CONFLICT(subject_id) DO UPDATE SET
                        pages=CASE WHEN book_meta.pages_manual=1
                            THEN book_meta.pages ELSE excluded.pages END,
                        updated_at=excluded.updated_at
                ''', (str(subject_id), pages, stamp))
        self.refresh_item_fields('book', subject_id)

    # ---------- 记录 → 豆列条目回写 ----------

    def _refresh_items_conn(self, conn: sqlite3.Connection, media_type: str,
                            subject_id: str) -> None:
        """把已读记录的评分/短评/字数、元数据的页数/时长写回豆列条目。"""
        sid = str(subject_id)
        rec = conn.execute(
            "SELECT rating, comment, word_count FROM records"
            " WHERE media_type=? AND subject_id=? AND status='done' AND deleted_at=''"
            " ORDER BY updated_at DESC, id DESC LIMIT 1",
            (media_type, sid),
        ).fetchone()
        sets = ["status=CASE WHEN ?=1 THEN 'done' ELSE 'wish' END"]
        params: list = [1 if rec else 0]
        if rec is not None:
            if int(rec['rating'] or 0) > 0:
                sets.append('rating=?')
                params.append(int(rec['rating']))
            if (rec['comment'] or '').strip():
                sets.append('comment=?')
                params.append(rec['comment'])
            if int(rec['word_count'] or 0) > 0:
                sets.append('word_count=?')
                params.append(int(rec['word_count']))
        if rec is None or not int(rec['word_count'] or 0):
            # 没有记录或记录没字数时，用本机统计的书籍字数兜底。
            words = conn.execute(
                'SELECT word_count FROM book_words WHERE subject_id=?', (sid,)
            ).fetchone()
            if words and int(words['word_count'] or 0) > 0:
                sets.append('word_count=?')
                params.append(int(words['word_count']))
        if media_type == 'book':
            row = conn.execute(
                'SELECT pages FROM book_meta WHERE subject_id=?', (sid,)
            ).fetchone()
            if row and int(row['pages'] or 0) > 0:
                sets.append('pages=?')
                params.append(int(row['pages']))
        else:
            row = conn.execute(
                'SELECT duration_minutes FROM movie_meta WHERE subject_id=?', (sid,)
            ).fetchone()
            if row and int(row['duration_minutes'] or 0) > 0:
                sets.append('duration_minutes=?')
                params.append(int(row['duration_minutes']))
        conn.execute(
            f"UPDATE doulist_items SET {', '.join(sets)}"
            ' WHERE media_type=? AND subject_id=?',
            (*params, media_type, sid),
        )

    def refresh_item_fields(self, media_type: str, subject_id: str) -> None:
        if not subject_id:
            return
        with self._connect() as conn:
            self._refresh_items_conn(conn, media_type, str(subject_id))

    def refresh_item_fields_many(self, pairs: Iterable[tuple[str, str]]) -> None:
        unique = {(str(media_type), str(subject_id)) for media_type, subject_id in pairs
                  if subject_id}
        if not unique:
            return
        with self._connect() as conn:
            for media_type, subject_id in unique:
                self._refresh_items_conn(conn, media_type, subject_id)

    def set_community_rating(self, media_type: str, subject_id: str, rating: float,
                             updated_at: str = '') -> None:
        """写入豆瓣条目评分（0-10 分制，0 表示未知）。"""
        table = 'book_meta' if media_type == 'book' else 'movie_meta'
        value = round(float(rating or 0), 1)
        if value < 0:
            value = 0.0
        stamp = updated_at or _now()
        with self._connect() as conn:
            row = conn.execute(
                f'SELECT community_rating, updated_at FROM {table} WHERE subject_id=?',
                (str(subject_id),),
            ).fetchone()
            if row and float(row['community_rating'] or 0) == value:
                return
            if row and not is_newer_or_unknown(stamp, row['updated_at']):
                return
            if media_type == 'book':
                conn.execute('''
                    INSERT INTO book_meta(subject_id, pages, pages_manual, community_rating, updated_at)
                    VALUES (?, 0, 0, ?, ?)
                    ON CONFLICT(subject_id) DO UPDATE SET
                        community_rating=excluded.community_rating,
                        updated_at=excluded.updated_at
                ''', (str(subject_id), value, stamp))
            else:
                conn.execute('''
                    INSERT INTO movie_meta(subject_id, duration_minutes, duration_manual,
                                           community_rating, updated_at)
                    VALUES (?, 0, 0, ?, ?)
                    ON CONFLICT(subject_id) DO UPDATE SET
                        community_rating=excluded.community_rating,
                        updated_at=excluded.updated_at
                ''', (str(subject_id), value, stamp))

    def community_rating_entries(self, media_type: str) -> list[dict]:
        table = 'book_meta' if media_type == 'book' else 'movie_meta'
        with self._connect() as conn:
            rows = conn.execute(
                f'SELECT subject_id, community_rating, updated_at FROM {table}'
                ' WHERE community_rating>0 ORDER BY subject_id'
            ).fetchall()
        return [{'subject_id': str(row['subject_id']),
                 'rating': float(row['community_rating'] or 0),
                 'updated_at': row['updated_at'] or ''} for row in rows]

    def subjects_missing_community_rating(self, records_only: bool = False
                                          ) -> list[tuple[str, str]]:
        """还没有豆瓣评分的条目（记录、豆列、计划任一处出现都算）。

        records_only=True 时只看记录表：联网补评分只针对记录，避免为豆列/计划
        里的整库条目集中请求豆瓣触发风控；豆列/计划评分由 Top250 缓存离线补。
        """
        scope = ("SELECT media_type, subject_id FROM records WHERE deleted_at=''"
                 if records_only else """
                    SELECT media_type, subject_id FROM records WHERE deleted_at=''
                    UNION
                    SELECT media_type, subject_id FROM doulist_items
                    UNION
                    SELECT media_type, subject_id FROM plan_items WHERE deleted_at=''
                 """)
        with self._connect() as conn:
            rows = conn.execute(f"""
                SELECT DISTINCT s.media_type, s.subject_id FROM ({scope}) s
                WHERE NOT EXISTS (
                    SELECT 1 FROM movie_meta m
                    WHERE s.media_type='movie' AND m.subject_id=s.subject_id
                      AND m.community_rating>0)
                  AND NOT EXISTS (
                    SELECT 1 FROM book_meta b
                    WHERE s.media_type='book' AND b.subject_id=s.subject_id
                      AND b.community_rating>0)
            """).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def set_record_summary(self, media_type: str, subject_id: str, summary: str) -> int:
        """把豆瓣简介写进该条目的记录：空值直接填，已有更短的才用更长的替换。"""
        text = (summary or '').strip()
        if not text:
            return 0
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE records SET summary=? WHERE media_type=? AND subject_id=? "
                "AND (TRIM(summary)='' OR LENGTH(summary)<LENGTH(?))",
                (text, str(media_type), str(subject_id), text),
            )
            return cur.rowcount

    def set_item_summary(self, media_type: str, subject_id: str, summary: str) -> int:
        """把豆瓣简介写进豆列/计划条目：空值直接填，已有更短的才替换。"""
        text = (summary or '').strip()
        if not text:
            return 0
        updated = 0
        with self._connect() as conn:
            for table in ('doulist_items', 'plan_items'):
                cur = conn.execute(
                    f"UPDATE {table} SET summary=? WHERE media_type=? AND subject_id=? "
                    "AND (TRIM(summary)='' OR LENGTH(summary)<LENGTH(?))",
                    (text, str(media_type), str(subject_id), text),
                )
                updated += cur.rowcount
        return updated

    def reconcile_summaries(self, conn: Optional[sqlite3.Connection] = None) -> int:
        """按 (media_type, subject_id) 在记录/豆列/计划三张表之间互相补齐最长的简介。"""
        if conn is None:
            with self._connect() as own_conn:
                return self.reconcile_summaries(own_conn)
        specs = (
            ('records', "deleted_at=''"),
            ('doulist_items', ''),
            ('plan_items', "deleted_at=''"),
        )
        best: dict[tuple[str, str], str] = {}
        for table, extra in specs:
            where = "TRIM(summary)<>''" + (f' AND {extra}' if extra else '')
            for row in conn.execute(f'SELECT media_type, subject_id, summary FROM {table} WHERE {where}'):
                key = (str(row[0]), str(row[1]))
                text = str(row[2] or '').strip()
                if len(text) > len(best.get(key, '')):
                    best[key] = text
        if not best:
            return 0
        updated = 0
        for table, extra in specs:
            where = "(TRIM(summary)='' OR LENGTH(TRIM(summary))<?)"
            if extra:
                where += f' AND {extra}'
            cur = conn.executemany(
                f'UPDATE {table} SET summary=? WHERE media_type=? AND subject_id=? AND {where}',
                [(text, mt, sid, len(text)) for (mt, sid), text in best.items()],
            )
            updated += max(0, int(cur.rowcount or 0))
        return updated

    def short_summary_subjects(self, max_len: int = 120) -> list[tuple[str, str]]:
        """已有简介但明显偏短的条目（多为上次抓到页面摘要截断），需要重抓补全。"""
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT media_type, subject_id FROM records
                WHERE TRIM(summary)<>'' AND LENGTH(summary)<? AND deleted_at=''
                UNION
                SELECT media_type, subject_id FROM doulist_items
                WHERE TRIM(summary)<>'' AND LENGTH(summary)<?
                UNION
                SELECT media_type, subject_id FROM plan_items
                WHERE TRIM(summary)<>'' AND LENGTH(summary)<? AND deleted_at=''
            """, (max_len, max_len, max_len)).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def items_missing_summary(self) -> list[tuple[str, str]]:
        """豆列（无短评）/计划（无说明）里还没有豆瓣简介的条目。"""
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT media_type, subject_id FROM doulist_items
                WHERE TRIM(summary)='' AND TRIM(comment)=''
                UNION
                SELECT media_type, subject_id FROM plan_items
                WHERE TRIM(summary)='' AND TRIM(note)='' AND deleted_at=''
            """).fetchall()
        return [(str(row[0]), str(row[1])) for row in rows]

    def subjects_missing_summary(self) -> list[tuple[str, str, str]]:
        """还没有豆瓣简介的记录（想读/想看/已看/已读都算）。"""
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT media_type, subject_id, MAX(title) FROM records
                WHERE deleted_at='' AND TRIM(summary)=''
                GROUP BY media_type, subject_id
                ORDER BY media_type, subject_id
            """).fetchall()
        return [(str(row[0]), str(row[1]), row[2] or '') for row in rows]

    def doulist_item_meta_entries(self) -> list[dict]:
        """豆列条目自带页数/时长时，可作为书籍页数、影片时长的来源。"""
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT i.media_type, i.subject_id,
                       MAX(i.duration_minutes) AS duration_minutes, MAX(i.pages) AS pages
                FROM doulist_items i
                JOIN doulists d ON d.id=i.doulist_id AND d.deleted_at=''
                WHERE i.duration_minutes>0 OR i.pages>0
                GROUP BY i.media_type, i.subject_id
            ''').fetchall()
        return [{'media_type': str(row['media_type']),
                 'subject_id': str(row['subject_id']),
                 'duration_minutes': int(row['duration_minutes'] or 0),
                 'pages': int(row['pages'] or 0)} for row in rows]

    def import_book_pages(self, entries: Iterable[dict]) -> int:
        """把本机缓存里的历史页数首次写进数据库；已有记录不覆盖。"""
        now = _now()
        saved = 0
        with self._connect() as conn:
            for entry in entries:
                pages = max(0, int(entry.get('pages') or 0))
                if pages <= 0 and not entry.get('pages_manual'):
                    continue
                cursor = conn.execute('''
                    INSERT INTO book_meta(subject_id, pages, pages_manual, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(subject_id) DO NOTHING
                ''', (str(entry['subject_id']), pages,
                      1 if entry.get('pages_manual') else 0, now))
                saved += max(0, cursor.rowcount)
        return saved

    def movie_duration_entries(self) -> list[dict]:
        """已固化的影片时长，随数据库快照一起同步（与书籍页数同一套思路）。"""
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT subject_id, duration_minutes, duration_manual, updated_at FROM movie_meta
                WHERE duration_minutes>0 OR duration_manual=1
                ORDER BY subject_id
            ''').fetchall()
        return [{'subject_id': str(row['subject_id']),
                 'duration_minutes': int(row['duration_minutes'] or 0),
                 'duration_manual': bool(row['duration_manual']),
                 'updated_at': row['updated_at'] or ''} for row in rows]

    def set_movie_duration(self, subject_id: str, minutes: Optional[int],
                           manual: bool = False, updated_at: str = '') -> None:
        minutes = max(0, int(minutes or 0))
        stamp = updated_at or _now()
        with self._connect() as conn:
            existing = conn.execute(
                'SELECT duration_minutes, duration_manual, updated_at FROM movie_meta'
                ' WHERE subject_id=?',
                (str(subject_id),),
            ).fetchone()
            # 值没变化就不写：避免每次备份/恢复都把状态指纹改掉。
            if existing and int(existing[0]) == minutes and bool(existing[1]) == bool(manual):
                return
            if existing and not is_newer_or_unknown(stamp, existing['updated_at']):
                return
            if manual:
                conn.execute('''
                    INSERT INTO movie_meta(subject_id, duration_minutes, duration_manual, updated_at)
                    VALUES (?, ?, 1, ?)
                    ON CONFLICT(subject_id) DO UPDATE SET
                        duration_minutes=excluded.duration_minutes,
                        duration_manual=1,
                        updated_at=excluded.updated_at
                ''', (str(subject_id), minutes, stamp))
            else:
                # 抓取到的时长不覆盖手动值。
                conn.execute('''
                    INSERT INTO movie_meta(subject_id, duration_minutes, duration_manual, updated_at)
                    VALUES (?, ?, 0, ?)
                    ON CONFLICT(subject_id) DO UPDATE SET
                        duration_minutes=CASE WHEN movie_meta.duration_manual=1
                            THEN movie_meta.duration_minutes ELSE excluded.duration_minutes END,
                        updated_at=excluded.updated_at
                ''', (str(subject_id), minutes, stamp))
        self.refresh_item_fields('movie', subject_id)

    def doulist_book_entries(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('''
                SELECT i.subject_id, MAX(i.title) AS title
                FROM doulist_items i
                JOIN doulists d ON d.id=i.doulist_id AND d.deleted_at=''
                WHERE i.media_type='book'
                GROUP BY i.subject_id
                ORDER BY title
            ''').fetchall()

    def upsert_doulist(self, media_type: str, douban_id: str, title: str, url: str,
                       item_count: int, relation: str = 'created',
                       position: Optional[int] = None, synced_at: str = '') -> int:
        now = synced_at or _now()
        with self._connect() as conn:
            row = conn.execute('SELECT id FROM doulists WHERE douban_id=?', (douban_id,)).fetchone()
            if row:
                conn.execute('''
                    UPDATE doulists SET media_type=?, title=?, url=?, item_count=?, relation=?, synced_at=?
                    WHERE id=?
                ''', (media_type, title, url, item_count, relation, now, row['id']))
                return int(row['id'])
            if position is not None:
                next_row = {'next': int(position)}
            else:
                next_row = conn.execute(
                    'SELECT COALESCE(MAX(position), -1) + 1 AS next FROM doulists'
                    ' WHERE media_type=?',
                    (media_type,),
                ).fetchone()
            cursor = conn.execute('''
                INSERT INTO doulists (
                    media_type, douban_id, title, url, item_count, relation, position, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (media_type, douban_id, title, url, item_count, relation,
                  int(next_row['next']), now))
            return int(cursor.lastrowid or 0)

    def import_deleted_doulist(self, media_type: str, douban_id: str, title: str,
                               url: str, item_count: int, relation: str = 'created',
                               position: Optional[int] = None, synced_at: str = '',
                               deleted_at: str = '') -> bool:
        now = _now()
        deleted = deleted_at or now
        synced = synced_at or now
        with self._connect() as conn:
            row = conn.execute(
                'SELECT id, deleted_at FROM doulists WHERE douban_id=?', (str(douban_id),)
            ).fetchone()
            if row and not row['deleted_at']:
                return False
            if row:
                conn.execute('''
                    UPDATE doulists SET
                        media_type=?, title=?, url=?, item_count=?, relation=?,
                        position=COALESCE(?, position), synced_at=?, deleted_at=?
                    WHERE id=?
                ''', (media_type, title, url, item_count, relation,
                      position, synced, deleted, row['id']))
                return True
            if position is None:
                next_position = int(conn.execute(
                    'SELECT COALESCE(MAX(position), -1) + 1 AS next FROM doulists'
                    ' WHERE media_type=?',
                    (media_type,),
                ).fetchone()['next'])
            else:
                next_position = int(position)
            conn.execute('''
                INSERT INTO doulists (
                    media_type, douban_id, title, url, item_count, relation,
                    position, synced_at, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (media_type, str(douban_id), title, url, item_count, relation,
                  next_position, synced, deleted))
            return True

    def _insert_doulist_items(self, conn: sqlite3.Connection, doulist_id: int,
                              items: list[dict], replace: bool = True) -> None:
        verb = 'INSERT OR REPLACE' if replace else 'INSERT OR IGNORE'
        conn.executemany(f'''
            {verb} INTO doulist_items (
                doulist_id, media_type, subject_id, title, url, cover_url, cover_path,
                rating, comment, intro, position, create_time,
                status, duration_minutes, pages, word_count, year, release_date
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', [(
            doulist_id, item['media_type'], item['subject_id'], item['title'],
            item.get('url', ''), item.get('cover_url', ''), item.get('cover_path', ''),
            int(item.get('rating') or 0), item.get('comment', ''), item.get('intro', ''),
            item.get('position', 0), item.get('create_time', ''),
            item.get('status') or 'done', int(item.get('duration_minutes') or 0),
            int(item.get('pages') or 0), int(item.get('word_count') or 0),
            item.get('year') or '', item.get('release_date') or '',
        ) for item in items])

    def replace_doulist_items(self, doulist_id: int, items: list[dict]) -> None:
        """全量替换豆列条目，但保留本地已有的评分/短评/页数/字数/时长/封面等。

        豆瓣豆列页只提供标题、链接和封面，直接覆盖会把从 iOS 同步来或手动填的
        页数、字数、时长、已读状态、短评抹掉，这里按条目把本地值补回去。
        """
        with self._connect() as conn:
            rows = conn.execute(
                'SELECT * FROM doulist_items WHERE doulist_id=?', (doulist_id,)
            ).fetchall()
            local = {(row['media_type'], str(row['subject_id'])): row for row in rows}
            for item in items:
                old = local.get((item.get('media_type'), str(item.get('subject_id'))))
                if old is None:
                    continue
                for column in ('word_count', 'pages', 'duration_minutes', 'rating'):
                    if not int(item.get(column) or 0) and int(old[column] or 0):
                        item[column] = int(old[column])
                for column in ('status', 'comment', 'cover_path', 'create_time',
                               'year', 'release_date'):
                    if not (item.get(column) or '') and (old[column] or ''):
                        item[column] = old[column]
            conn.execute('DELETE FROM doulist_items WHERE doulist_id=?', (doulist_id,))
            self._insert_doulist_items(conn, doulist_id, items)

    def merge_doulist_items(self, doulist_id: int, items: list[dict], mode: str = 'full') -> int:
        if mode == 'full':
            self.replace_doulist_items(doulist_id, items)
            return 0
        with self._connect() as conn:
            self._insert_doulist_items(conn, doulist_id, items, replace=False)
            deleted = 0
            if mode == 'incremental_sync':
                keep = {str(item['subject_id']) for item in items}
                if keep:
                    conn.execute('CREATE TEMP TABLE IF NOT EXISTS _doulist_keep (subject_id TEXT PRIMARY KEY)')
                    conn.execute('DELETE FROM _doulist_keep')
                    conn.executemany('INSERT OR IGNORE INTO _doulist_keep(subject_id) VALUES (?)',
                                     [(subject_id,) for subject_id in keep])
                    cursor = conn.execute('''
                        DELETE FROM doulist_items
                        WHERE doulist_id=? AND subject_id NOT IN (SELECT subject_id FROM _doulist_keep)
                    ''', (doulist_id,))
                    deleted = int(cursor.rowcount or 0)
                    conn.execute('DELETE FROM _doulist_keep')
            return deleted

    def get_doulist_by_douban_id(self, douban_id: str) -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                'SELECT * FROM doulists WHERE douban_id=?', (str(douban_id),)
            ).fetchone()

    def list_doulists(self, media_type: Optional[str] = None,
                      relation: Optional[str] = None) -> list[sqlite3.Row]:
        query = '''
            SELECT d.*,
                (SELECT COUNT(*) FROM doulist_items i
                 WHERE i.doulist_id=d.id) AS local_count,
                (SELECT COUNT(*) FROM doulist_items i
                 WHERE i.doulist_id=d.id AND EXISTS (
                     SELECT 1 FROM records r
                     WHERE r.media_type=i.media_type
                         AND r.subject_id=i.subject_id AND r.status='done'
                         AND r.deleted_at=''
                 )) AS read_count
            FROM doulists d
        '''
        conditions = ["d.deleted_at=''"]
        params = []
        if media_type:
            conditions.append('d.media_type=?')
            params.append(media_type)
        if relation:
            conditions.append('d.relation=?')
            params.append(relation)
        if conditions:
            query += ' WHERE ' + ' AND '.join(conditions)
        query += ' ORDER BY d.position, d.id'
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def reorder_doulists(self, ordered_ids, visible_types=None) -> None:
        """拖拽排序后按给定顺序重排豆列（只调整可见类型的槽位，其他类型原位不动）。"""
        ids = [int(value) for value in ordered_ids]
        if not ids:
            return
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT id, media_type FROM doulists WHERE deleted_at=''
                ORDER BY position, id
            """).fetchall()
            all_ids = [int(item['id']) for item in rows]
            if not all_ids:
                return
            visible = {str(value) for value in visible_types} if visible_types else None
            visible_ids = [int(item['id']) for item in rows
                           if visible is None or item['media_type'] in visible]
            visible_set = set(visible_ids)
            ordered = [value for value in ids if value in visible_set]
            ordered += [value for value in visible_ids if value not in set(ordered)]
            slots = iter(ordered)
            new_order = [next(slots) if value in visible_set else value
                         for value in all_ids]
            for position, value in enumerate(new_order):
                conn.execute('UPDATE doulists SET position=? WHERE id=?',
                             (position, value))

    def doulist_items(self, doulist_id: int) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('''
                SELECT i.*,
                    CASE WHEN r.id IS NULL THEN 0 ELSE 1 END AS is_read,
                    COALESCE(NULLIF(r.effective_date, ''), r.marked_date) AS read_date,
                    r.rating AS read_rating,
                    COALESCE(r.comment, '') AS read_comment,
                    COALESCE(
                        NULLIF(TRIM(r.summary), ''),
                        (SELECT r2.summary FROM records r2
                         WHERE r2.media_type=i.media_type AND r2.subject_id=i.subject_id
                           AND r2.deleted_at='' AND TRIM(r2.summary)<>''
                         ORDER BY r2.id DESC LIMIT 1),
                        ''
                    ) AS read_summary
                FROM doulist_items i
                LEFT JOIN records r ON r.media_type=i.media_type
                    AND r.subject_id=i.subject_id AND r.status='done'
                    AND r.deleted_at=''
                WHERE i.doulist_id=?
                ORDER BY i.position, i.id
            ''', (doulist_id,)).fetchall()

    def reorder_doulist_items(self, ordered_ids) -> None:
        """按给定顺序重排豆列条目（拖拽排序后调用）。"""
        ids = [int(value) for value in ordered_ids]
        if not ids:
            return
        with self._connect() as conn:
            for position, item_id in enumerate(ids):
                conn.execute('UPDATE doulist_items SET position=? WHERE id=?',
                             (position, item_id))

    def add_plan_folder(self, media_type: str, title: str, note: str = '',
                        position: Optional[int] = None) -> Optional[int]:
        title = (title or '').strip()
        if not title:
            return None
        now = _now()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM plan_folders WHERE media_type=? AND title=? AND deleted_at=''",
                (media_type, title),
            ).fetchone()
            if existing:
                return None
            if position is not None:
                row = {'next': int(position)}
            else:
                row = conn.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 AS next"
                    " FROM plan_folders WHERE media_type=? AND deleted_at=''",
                    (media_type,),
                ).fetchone()
            cursor = conn.execute('''
                INSERT INTO plan_folders (media_type, title, note, position, created_at)
                VALUES (?, ?, ?, ?, ?)
            ''', (media_type, title, note or '', int(row['next']), now))
            return int(cursor.lastrowid or 0)

    def import_deleted_plan_folder(self, media_type: str, title: str, note: str = '',
                                   position: Optional[int] = None,
                                   deleted_at: str = '') -> Optional[int]:
        title = (title or '').strip()
        if not title:
            return None
        now = _now()
        deleted = deleted_at or now
        with self._connect() as conn:
            existing = conn.execute(
                'SELECT id, deleted_at FROM plan_folders WHERE media_type=? AND title=?',
                (media_type, title),
            ).fetchone()
            if existing:
                if existing['deleted_at']:
                    conn.execute('''
                        UPDATE plan_folders SET
                            note=?, position=COALESCE(?, position), deleted_at=?
                        WHERE id=?
                    ''', (note or '', position, deleted, existing['id']))
                return int(existing['id'])
            if position is None:
                next_position = int(conn.execute(
                    "SELECT COALESCE(MAX(position), -1) + 1 AS next"
                    " FROM plan_folders WHERE media_type=? AND deleted_at=''",
                    (media_type,),
                ).fetchone()['next'])
            else:
                next_position = int(position)
            cursor = conn.execute('''
                INSERT INTO plan_folders (
                    media_type, title, note, position, created_at, deleted_at
                ) VALUES (?, ?, ?, ?, ?, ?)
            ''', (media_type, title, note or '', next_position, now, deleted))
            return int(cursor.lastrowid or 0)

    def import_deleted_plan_item(self, item: dict, folder_id: int,
                                 deleted_at: Optional[str] = None) -> Optional[int]:
        now = _now()
        deleted = now if deleted_at is None else deleted_at
        subject_id = str(item['subject_id'])
        with self._connect() as conn:
            folder = conn.execute('SELECT media_type FROM plan_folders WHERE id=?',
                                  (folder_id,)).fetchone()
            if not folder:
                return None
            media_type = folder['media_type']
            existing = conn.execute('''
                SELECT id, deleted_at FROM plan_items
                WHERE folder_id=? AND media_type=? AND subject_id=?
            ''', (folder_id, media_type, subject_id)).fetchone()
            if existing and not existing['deleted_at']:
                return None
            position = item.get('position')
            if position is None:
                position = int(conn.execute('''
                    SELECT COALESCE(MAX(position), -1) + 1 AS next
                    FROM plan_items WHERE folder_id=? AND deleted_at=''
                ''', (folder_id,)).fetchone()['next'])
            if existing:
                conn.execute('''
                    UPDATE plan_items SET
                        title=?, url=?, cover_url=?, cover_path=?, source=?, source_id=?,
                        note=?, position=?, deleted_at=?, status=?, release_date=?
                    WHERE id=?
                ''', (
                    item.get('title', ''), item.get('url', ''), item.get('cover_url', ''),
                    item.get('cover_path', ''), item.get('source', ''),
                    str(item.get('source_id', '')), item.get('note', ''), int(position),
                    deleted, item.get('status') or 'done', item.get('release_date') or '',
                    existing['id'],
                ))
                return int(existing['id'])
            cursor = conn.execute('''
                INSERT INTO plan_items (
                    folder_id, media_type, subject_id, title, url, cover_url, cover_path,
                    source, source_id, note, position, created_at, deleted_at,
                    status, release_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                folder_id, media_type, subject_id, item.get('title', ''),
                item.get('url', ''), item.get('cover_url', ''), item.get('cover_path', ''),
                item.get('source', ''), str(item.get('source_id', '')), item.get('note', ''),
                int(position), now, deleted, item.get('status') or 'done',
                item.get('release_date') or '',
            ))
            return int(cursor.lastrowid or 0)

    def list_recycle_plan_items(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('''
                SELECT i.*, f.title AS folder_title
                FROM plan_items i
                LEFT JOIN plan_folders f ON f.id=i.folder_id
                WHERE i.deleted_at<>''
                   OR (f.id IS NOT NULL AND f.deleted_at<>'')
                ORDER BY i.deleted_at DESC, i.id DESC
            ''').fetchall()

    def list_plan_folders(self, media_type: str) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('''
                SELECT f.*,
                    (SELECT COUNT(*) FROM plan_items i
                     WHERE i.folder_id=f.id AND i.media_type=f.media_type AND i.deleted_at='') AS item_count,
                    (SELECT COUNT(*) FROM plan_items i
                     WHERE i.folder_id=f.id AND i.media_type=f.media_type AND i.deleted_at=''
                       AND EXISTS (
                           SELECT 1 FROM records r
                           WHERE r.media_type=i.media_type
                               AND r.subject_id=i.subject_id AND r.status='done'
                               AND r.deleted_at=''
                       )) AS read_count,
                    (SELECT i.cover_path FROM plan_items i
                     WHERE i.folder_id=f.id AND i.media_type=f.media_type
                       AND i.cover_path<>'' AND i.deleted_at=''
                     ORDER BY i.position, i.id LIMIT 1) AS cover_path
                FROM plan_folders f
                WHERE f.media_type=? AND f.deleted_at=''
                ORDER BY f.position, f.id
            ''', (media_type,)).fetchall()

    def get_plan_folder_by_title(self, media_type: str, title: str) -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute('''
                SELECT * FROM plan_folders WHERE media_type=? AND title=?
            ''', (media_type, (title or '').strip())).fetchone()

    def update_plan_folder(self, folder_id: int, title: str, note: str = '') -> bool:
        title = (title or '').strip()
        if not title:
            return False
        with self._connect() as conn:
            folder = conn.execute('SELECT media_type FROM plan_folders WHERE id=?',
                                  (folder_id,)).fetchone()
            if not folder:
                return False
            duplicate = conn.execute('''
                SELECT id FROM plan_folders
                WHERE media_type=? AND title=? AND id<>? AND deleted_at=''
            ''', (folder['media_type'], title, folder_id)).fetchone()
            if duplicate:
                return False
            conn.execute('UPDATE plan_folders SET title=?, note=? WHERE id=?',
                         (title, note or '', folder_id))
            return True

    def delete_plan_folder(self, folder_id: int) -> None:
        with self._connect() as conn:
            row = conn.execute('SELECT media_type FROM plan_folders WHERE id=?',
                               (folder_id,)).fetchone()
            if not row:
                return
            conn.execute('UPDATE plan_folders SET deleted_at=? WHERE id=?',
                         (_now(), folder_id))
            self._renumber_plan_folders(conn, row['media_type'])

    def restore_plan_folder(self, folder_id: int) -> None:
        with self._connect() as conn:
            row = conn.execute('SELECT media_type FROM plan_folders WHERE id=?',
                               (folder_id,)).fetchone()
            if not row:
                return
            conn.execute("UPDATE plan_folders SET deleted_at='', position=-1 WHERE id=?",
                         (folder_id,))
            self._renumber_plan_folders(conn, row['media_type'])

    def hard_delete_plan_folder(self, folder_id: int) -> None:
        with self._connect() as conn:
            conn.execute('DELETE FROM plan_items WHERE folder_id=?', (folder_id,))
            conn.execute('DELETE FROM plan_folders WHERE id=?', (folder_id,))

    def find_deleted_plan_folder(self, media_type: str, title: str) -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM plan_folders"
                " WHERE media_type=? AND title=? AND deleted_at<>''",
                (media_type, (title or '').strip()),
            ).fetchone()

    def list_deleted_plan_folders(self, media_type: Optional[str] = None) -> list[sqlite3.Row]:
        query = '''
            SELECT f.*,
                (SELECT COUNT(*) FROM plan_items i
                 WHERE i.folder_id=f.id AND i.deleted_at='') AS item_count,
                (SELECT i.cover_path FROM plan_items i
                 WHERE i.folder_id=f.id AND i.cover_path<>'' AND i.deleted_at=''
                 ORDER BY i.position, i.id LIMIT 1) AS cover_path
            FROM plan_folders f
            WHERE f.deleted_at<>''
        '''
        params: list = []
        if media_type:
            query += ' AND f.media_type=?'
            params.append(media_type)
        query += ' ORDER BY f.deleted_at DESC, f.id DESC'
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def list_deleted_plan_items(self, media_type: Optional[str] = None) -> list[sqlite3.Row]:
        query = '''
            SELECT i.*, f.title AS folder_title
            FROM plan_items i
            LEFT JOIN plan_folders f ON f.id=i.folder_id
            WHERE i.deleted_at<>''
        '''
        params: list = []
        if media_type:
            query += ' AND i.media_type=?'
            params.append(media_type)
        query += ' ORDER BY i.deleted_at DESC, i.id DESC'
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def reorder_plan_folders(self, ordered_ids) -> None:
        """拖拽排序后按给定顺序重排计划文件夹。"""
        ids = [int(value) for value in ordered_ids]
        if not ids:
            return
        with self._connect() as conn:
            row = conn.execute('SELECT media_type FROM plan_folders WHERE id=?',
                               (ids[0],)).fetchone()
            if not row:
                return
            media_type = row['media_type']
            existing = [int(item['id']) for item in conn.execute("""
                SELECT id FROM plan_folders WHERE media_type=? AND deleted_at=''
                ORDER BY position, id
            """, (media_type,)).fetchall()]
            existing_set = set(existing)
            order = [value for value in ids if value in existing_set]
            order += [value for value in existing if value not in set(order)]
            for position, value in enumerate(order):
                conn.execute('UPDATE plan_folders SET position=? WHERE id=?',
                             (position, value))

    def _renumber_plan_folders(self, conn: sqlite3.Connection, media_type: str) -> None:
        rows = conn.execute('''
            SELECT id FROM plan_folders WHERE media_type=? AND deleted_at=''
            ORDER BY position, id
        ''', (media_type,)).fetchall()
        for position, row in enumerate(rows):
            conn.execute('UPDATE plan_folders SET position=? WHERE id=?', (position, row['id']))

    def _default_plan_folder(self, conn: sqlite3.Connection, media_type: str) -> int:
        folder = conn.execute(
            'SELECT id, deleted_at FROM plan_folders WHERE media_type=? AND title=?',
            (media_type, '默认计划'),
        ).fetchone()
        if folder:
            if folder['deleted_at']:
                conn.execute("UPDATE plan_folders SET deleted_at='' WHERE id=?",
                             (folder['id'],))
            return int(folder['id'])
        row = conn.execute(
            "SELECT COALESCE(MAX(position), -1) + 1 AS next"
            " FROM plan_folders WHERE media_type=? AND deleted_at=''",
            (media_type,),
        ).fetchone()
        cursor = conn.execute('''
            INSERT INTO plan_folders (media_type, title, note, position, created_at)
            VALUES (?, '默认计划', '', ?, ?)
        ''', (media_type, int(row['next']), _now()))
        return int(cursor.lastrowid or 0)

    def add_plan_item(self, item: dict, folder_id: Optional[int] = None,
                      position: Optional[int] = None) -> Optional[int]:
        subject_id = str(item['subject_id'])
        now = _now()
        with self._connect() as conn:
            if folder_id is None:
                folder_id = self._default_plan_folder(conn, item['media_type'])
            folder = conn.execute('SELECT media_type FROM plan_folders WHERE id=?',
                                  (folder_id,)).fetchone()
            if not folder:
                return None
            media_type = folder['media_type']
            existing = conn.execute('''
                SELECT id, deleted_at FROM plan_items
                WHERE folder_id=? AND media_type=? AND subject_id=?
            ''', (folder_id, media_type, subject_id)).fetchone()
            if existing and not existing['deleted_at']:
                return None
            if position is None:
                row = conn.execute('''
                    SELECT COALESCE(MAX(position), -1) + 1 AS next
                    FROM plan_items WHERE folder_id=? AND deleted_at=''
                ''', (folder_id,)).fetchone()
                position = int(row['next'])
            if existing:
                conn.execute('''
                    UPDATE plan_items SET
                        title=?, url=?, cover_url=?, cover_path=?, source=?, source_id=?,
                        note=?, position=?, created_at=?, deleted_at='', status=?, release_date=?
                    WHERE id=?
                ''', (
                    item.get('title', ''), item.get('url', ''), item.get('cover_url', ''),
                    item.get('cover_path', ''), item.get('source', ''),
                    str(item.get('source_id', '')), item.get('note', ''), int(position),
                    now, item.get('status') or 'done', item.get('release_date') or '',
                    existing['id'],
                ))
                return int(existing['id'])
            cursor = conn.execute('''
                INSERT INTO plan_items (
                    folder_id, media_type, subject_id, title, url, cover_url, cover_path,
                    source, source_id, note, position, created_at, status, release_date
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                folder_id, media_type, subject_id, item.get('title', ''), item.get('url', ''),
                item.get('cover_url', ''), item.get('cover_path', ''),
                item.get('source', ''), str(item.get('source_id', '')), item.get('note', ''),
                int(position), now, item.get('status') or 'done',
                item.get('release_date') or '',
            ))
            return int(cursor.lastrowid or 0)

    def list_plan_items(self, media_type: str,
                        folder_id: Optional[int] = None) -> list[sqlite3.Row]:
        base = '''
            SELECT i.*,
                CASE WHEN r.id IS NULL THEN 0 ELSE 1 END AS is_read,
                COALESCE(NULLIF(r.effective_date, ''), r.marked_date) AS read_date,
                r.rating AS read_rating,
                COALESCE(r.comment, '') AS read_comment,
                COALESCE(
                    NULLIF(TRIM(r.summary), ''),
                    (SELECT r2.summary FROM records r2
                     WHERE r2.media_type=i.media_type AND r2.subject_id=i.subject_id
                       AND r2.deleted_at='' AND TRIM(r2.summary)<>''
                     ORDER BY r2.id DESC LIMIT 1),
                    ''
                ) AS read_summary
            FROM plan_items i
            JOIN plan_folders f ON f.id=i.folder_id AND f.deleted_at=''
            LEFT JOIN records r ON r.media_type=i.media_type
                AND r.subject_id=i.subject_id AND r.status='done'
                AND r.deleted_at=''
        '''
        with self._connect() as conn:
            if folder_id is None:
                return conn.execute(
                    base + " WHERE i.media_type=? AND i.deleted_at=''"
                    ' ORDER BY i.position, i.id',
                    (media_type,),
                ).fetchall()
            return conn.execute(
                base + " WHERE i.folder_id=? AND i.media_type=? AND i.deleted_at=''"
                ' ORDER BY i.position, i.id',
                (folder_id, media_type),
            ).fetchall()

    def plan_subject_ids(self, media_type: str,
                         folder_id: Optional[int] = None) -> set[str]:
        with self._connect() as conn:
            if folder_id is None:
                rows = conn.execute('''
                    SELECT i.subject_id FROM plan_items i
                    JOIN plan_folders f ON f.id=i.folder_id AND f.deleted_at=''
                    WHERE i.media_type=? AND i.deleted_at=''
                ''', (media_type,)).fetchall()
            else:
                rows = conn.execute('''
                    SELECT i.subject_id FROM plan_items i
                    JOIN plan_folders f ON f.id=i.folder_id AND f.deleted_at=''
                    WHERE i.folder_id=? AND i.media_type=? AND i.deleted_at=''
                ''', (folder_id, media_type)).fetchall()
        return {str(row['subject_id']) for row in rows}

    def plan_subject_folders(self, media_type: str) -> dict[str, list[str]]:
        with self._connect() as conn:
            rows = conn.execute('''
                SELECT i.subject_id, f.title FROM plan_items i
                JOIN plan_folders f ON f.id=i.folder_id AND f.deleted_at=''
                WHERE i.media_type=? AND i.deleted_at=''
                ORDER BY f.position, f.id
            ''', (media_type,)).fetchall()
        result: dict[str, list[str]] = {}
        for row in rows:
            result.setdefault(str(row['subject_id']), []).append(row['title'] or '未命名计划')
        return result

    def remove_plan_item(self, item_id: int) -> None:
        with self._connect() as conn:
            row = conn.execute('SELECT folder_id FROM plan_items WHERE id=?',
                               (item_id,)).fetchone()
            if not row:
                return
            conn.execute('UPDATE plan_items SET deleted_at=? WHERE id=?',
                         (_now(), item_id))
            self._renumber_plan_items(conn, int(row['folder_id']))

    def restore_plan_item(self, item_id: int) -> None:
        with self._connect() as conn:
            row = conn.execute('SELECT folder_id, media_type FROM plan_items WHERE id=?',
                               (item_id,)).fetchone()
            if not row:
                return
            folder_id = int(row['folder_id'])
            folder = conn.execute('SELECT deleted_at FROM plan_folders WHERE id=?',
                                  (folder_id,)).fetchone()
            if folder and folder['deleted_at']:
                self.restore_plan_folder(folder_id)
            conn.execute("UPDATE plan_items SET deleted_at='', position=-1 WHERE id=?",
                         (item_id,))
            self._renumber_plan_items(conn, folder_id)

    def hard_delete_plan_item(self, item_id: int) -> None:
        with self._connect() as conn:
            conn.execute('DELETE FROM plan_items WHERE id=?', (item_id,))

    def reorder_plan_items(self, ordered_ids) -> None:
        """按给定顺序重排计划条目（拖拽排序后调用）。"""
        ids = [int(value) for value in ordered_ids]
        if not ids:
            return
        with self._connect() as conn:
            for position, item_id in enumerate(ids):
                conn.execute('UPDATE plan_items SET position=? WHERE id=?',
                             (position, item_id))

    def _renumber_plan_items(self, conn: sqlite3.Connection, folder_id: int) -> None:
        rows = conn.execute('''
            SELECT id FROM plan_items WHERE folder_id=? AND deleted_at=''
            ORDER BY position, id
        ''', (folder_id,)).fetchall()
        for position, row in enumerate(rows):
            conn.execute('UPDATE plan_items SET position=? WHERE id=?', (position, row['id']))

    def delete_setting(self, key: str) -> None:
        with self._connect() as conn:
            conn.execute('DELETE FROM settings WHERE key=?', (key,))

    def get_setting(self, key: str, default: str = '') -> str:
        with self._connect() as conn:
            row = conn.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return row['value'] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute('''
                INSERT INTO settings(key, value) VALUES(?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value
            ''', (key, value))

    def list_local_book_groups(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                'SELECT * FROM local_book_groups ORDER BY position ASC, id ASC'
            ).fetchall()

    def create_local_book_group(self, name: str) -> int:
        clean = str(name or '').strip()
        if not clean:
            raise ValueError('分组名称不能为空')
        now = _now()
        with self._connect() as conn:
            existing = conn.execute(
                'SELECT id FROM local_book_groups WHERE name=?', (clean,)
            ).fetchone()
            if existing:
                return int(existing['id'])
            max_pos = conn.execute(
                'SELECT COALESCE(MAX(position), -1) FROM local_book_groups'
            ).fetchone()[0]
            cursor = conn.execute(
                'INSERT INTO local_book_groups (name, position, created_at) VALUES (?, ?, ?)',
                (clean, int(max_pos) + 1, now),
            )
            return int(cursor.lastrowid or 0)

    def rename_local_book_group(self, group_id: int, name: str) -> None:
        clean = str(name or '').strip()
        if not clean:
            raise ValueError('分组名称不能为空')
        with self._connect() as conn:
            duplicate = conn.execute(
                'SELECT id FROM local_book_groups WHERE name=? AND id<>?',
                (clean, int(group_id)),
            ).fetchone()
            if duplicate:
                raise ValueError(f'已存在同名分组「{clean}」')
            conn.execute(
                'UPDATE local_book_groups SET name=? WHERE id=?',
                (clean, int(group_id)),
            )

    def delete_local_book_group(self, group_id: int) -> None:
        """删除分组但保留书籍：组内书籍自动移回「未分组」。"""
        now = _now()
        with self._connect() as conn:
            conn.execute(
                'UPDATE local_books SET group_id=0, updated_at=? WHERE group_id=?',
                (now, int(group_id)),
            )
            conn.execute(
                'DELETE FROM local_book_groups WHERE id=?', (int(group_id),)
            )

    def move_local_books_to_group(self, book_ids: Iterable[int], group_id: int) -> None:
        ids = [int(value) for value in book_ids if int(value) > 0]
        if not ids:
            return
        now = _now()
        placeholders = ','.join('?' for _ in ids)
        with self._connect() as conn:
            conn.execute(
                f'UPDATE local_books SET group_id=?, updated_at=? WHERE id IN ({placeholders})',
                (int(group_id), now, *ids),
            )

    def swap_local_book_group_order(self, group_id: int, direction: int) -> bool:
        """按 direction (-1 上移 / +1 下移) 调整分组顺序。"""
        with self._connect() as conn:
            rows = conn.execute(
                'SELECT id FROM local_book_groups ORDER BY position ASC, id ASC'
            ).fetchall()
            ordered = [int(row['id']) for row in rows]
            if int(group_id) not in ordered:
                return False
            idx = ordered.index(int(group_id))
            target = idx + (-1 if direction < 0 else 1)
            if target < 0 or target >= len(ordered):
                return False
            ordered[idx], ordered[target] = ordered[target], ordered[idx]
            for pos, gid in enumerate(ordered):
                conn.execute(
                    'UPDATE local_book_groups SET position=? WHERE id=?', (pos, gid)
                )
            return True

    def reorder_local_books(self, ordered_ids: Iterable[int]) -> None:
        """按给定顺序写入连续 position（不修改 updated_at，避免扰乱其他记录的次序兜底）。"""
        ids = [int(value) for value in ordered_ids if int(value) > 0]
        if not ids:
            return
        with self._connect() as conn:
            for pos, bid in enumerate(ids):
                conn.execute(
                    'UPDATE local_books SET position=? WHERE id=?',
                    (pos, bid),
                )

    def clear_local_books(self) -> int:
        """一键清空活跃本地书库（软删除到回收站，可随时恢复）。"""
        now = _now()
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE local_books SET deleted_at=?, updated_at=? WHERE deleted_at=''",
                (now, now),
            )
            return int(cursor.rowcount or 0)

    def list_local_books(self, search: str = '', limit: int = 2000,
                         group_id: Optional[int] = None) -> list[sqlite3.Row]:
        query = "SELECT * FROM local_books WHERE deleted_at=''"
        params: list = []
        if group_id is not None:
            query += ' AND group_id=?'
            params.append(int(group_id))
        text = str(search or '').strip()
        if text:
            like = f'%{text}%'
            query += ' AND (title LIKE ? OR authors LIKE ? OR publisher LIKE ? OR tags LIKE ?)'
            params.extend([like, like, like, like])
        query += ' ORDER BY position ASC, updated_at DESC, id DESC LIMIT ?'
        params.append(int(limit))
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def get_local_book_by_record_id(self, record_id: int) -> Optional[sqlite3.Row]:
        rid = int(record_id or 0)
        if not rid:
            return None
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM local_books WHERE record_id=? AND deleted_at='' LIMIT 1",
                (rid,),
            ).fetchone()

    def get_local_book(self, book_id: int) -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM local_books WHERE id=? AND deleted_at=''",
                (int(book_id),),
            ).fetchone()

    def find_local_book_by_hash(self, sha256: str) -> Optional[sqlite3.Row]:
        value = str(sha256 or '').strip()
        if not value:
            return None
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM local_books WHERE sha256=? AND deleted_at='' ORDER BY id LIMIT 1",
                (value,),
            ).fetchone()

    def find_local_book_by_path(self, path: str) -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM local_books WHERE path=? AND deleted_at='' ORDER BY id LIMIT 1",
                (str(path),),
            ).fetchone()

    def add_local_book(self, book: dict) -> int:
        now = _now()
        path = str(book.get('path') or '')
        sha = str(book.get('sha256') or '')
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM local_books WHERE deleted_at=''"
                " AND (path=? OR (sha256<>'' AND sha256=?)) ORDER BY id LIMIT 1",
                (path, sha),
            ).fetchone()
            if existing:
                return int(existing['id'])
            cursor = conn.execute('''
                INSERT INTO local_books (
                    title, authors, format, path, size, sha256, cover_path,
                    publisher, language, description, series, tags, record_id, managed,
                    optimized_path, optimized_preset, group_id, position, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                str(book.get('title') or ''), str(book.get('authors') or ''),
                str(book.get('format') or ''), path, int(book.get('size') or 0), sha,
                str(book.get('cover_path') or ''), str(book.get('publisher') or ''),
                str(book.get('language') or ''), str(book.get('description') or ''),
                str(book.get('series') or ''), str(book.get('tags') or ''),
                int(book.get('record_id') or 0), int(book.get('managed') or 0),
                '', '', int(book.get('group_id') or 0), int(book.get('position') or 0),
                now, now,
            ))
            return int(cursor.lastrowid or 0)

    def update_local_book(self, book_id: int, **fields) -> None:
        allowed = {
            'title', 'authors', 'format', 'path', 'size', 'sha256', 'cover_path',
            'publisher', 'language', 'description', 'series', 'tags', 'record_id',
            'managed', 'optimized_path', 'optimized_preset', 'group_id', 'position',
            'deleted_at',
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return
        updates['updated_at'] = _now()
        assignments = ', '.join(f'{key}=?' for key in updates)
        with self._connect() as conn:
            conn.execute(
                f'UPDATE local_books SET {assignments} WHERE id=?',
                (*updates.values(), int(book_id)),
            )

    def delete_local_book(self, book_id: int) -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                'UPDATE local_books SET deleted_at=?, updated_at=? WHERE id=?',
                (now, now, int(book_id)),
            )

    def record_transfer(self, book_id: int, device_name: str, device_root: str,
                        target_path: str, status: str, error: str = '') -> int:
        now = _now()
        with self._connect() as conn:
            cursor = conn.execute('''
                INSERT INTO kindle_transfers (
                    book_id, device_name, device_root, target_path, status, error,
                    created_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                int(book_id), str(device_name), str(device_root), str(target_path),
                str(status), str(error), now, now,
            ))
            return int(cursor.lastrowid or 0)

    def list_kindle_transfers(self, search: str = '', limit: int = 500,
                              status: str = '') -> list[sqlite3.Row]:
        query = '''
            SELECT t.*, COALESCE(b.title, '') AS title, COALESCE(b.format, '') AS format
            FROM kindle_transfers t
            LEFT JOIN local_books b ON b.id = t.book_id
        '''
        params: list = []
        clauses = []
        text = str(search or '').strip()
        if text:
            like = f'%{text}%'
            clauses.append('''(
                b.title LIKE ? OR t.device_name LIKE ? OR t.status LIKE ?
                OR t.target_path LIKE ? OR t.error LIKE ?
            )''')
            params.extend([like, like, like, like, like])
        if status:
            clauses.append('t.status = ?')
            params.append(str(status))
        if clauses:
            query += ' WHERE ' + ' AND '.join(clauses)
        query += ' ORDER BY t.id DESC LIMIT ?'
        params.append(int(limit))
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def clear_kindle_transfers(self, status: str = '', search: str = '') -> int:
        clauses, params = self._kindle_transfer_filters(status, search, joined=False)
        where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
        with self._connect() as conn:
            cursor = conn.execute('DELETE FROM kindle_transfers' + where, params)
            return int(cursor.rowcount or 0)

    def _kindle_transfer_filters(self, status: str = '', search: str = '',
                                 joined: bool = True) -> tuple[list[str], list]:
        clauses: list[str] = []
        params: list = []
        text = str(search or '').strip()
        if text:
            like = f'%{text}%'
            if joined:
                clauses.append('''(
                    b.title LIKE ? OR t.device_name LIKE ? OR t.status LIKE ?
                    OR t.target_path LIKE ? OR t.error LIKE ?
                )''')
            else:
                clauses.append('''(
                    device_name LIKE ? OR status LIKE ? OR target_path LIKE ?
                    OR error LIKE ? OR book_id IN (
                        SELECT id FROM local_books WHERE title LIKE ?
                    )
                )''')
            params.extend([like, like, like, like, like])
        if status:
            col = 't.status' if joined else 'status'
            clauses.append(f'{col} = ?')
            params.append(str(status))
        return clauses, params

    def count_kindle_transfers(self, status: str = '', search: str = '') -> int:
        clauses, params = self._kindle_transfer_filters(status, search, joined=False)
        where = (' WHERE ' + ' AND '.join(clauses)) if clauses else ''
        with self._connect() as conn:
            row = conn.execute('SELECT COUNT(*) FROM kindle_transfers' + where, params).fetchone()
        return int(row[0] if row else 0)

    def build_book_record_index(self) -> dict[str, int]:
        from app.words import title_variants

        index: dict[str, int] = {}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, title FROM records WHERE media_type='book' AND deleted_at=''"
            ).fetchall()
        for row in rows:
            rec_id = int(row['id'])
            for variant in title_variants(row['title'] or ''):
                index.setdefault(variant, rec_id)
        return index

    def find_book_record_id(self, title: str,
                            record_index: Optional[dict[str, int]] = None) -> int:
        from app.words import title_variants

        variants = title_variants(title)
        if not variants:
            return 0
        lookup = record_index if record_index is not None else self.build_book_record_index()
        for variant in variants:
            found = lookup.get(variant)
            if found:
                return int(found)
        return 0

    def local_book_path_in_use(self, path: str, exclude_id: int) -> bool:
        value = str(path or '')
        if not value:
            return False
        with self._connect() as conn:
            row = conn.execute(
                'SELECT 1 FROM local_books WHERE id<>?'
                ' AND (path=? OR cover_path=? OR optimized_path=?) LIMIT 1',
                (int(exclude_id), value, value, value),
            ).fetchone()
        return row is not None

    def list_deleted_local_books(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM local_books WHERE deleted_at<>'' ORDER BY deleted_at DESC, id DESC"
            ).fetchall()

    def get_local_book_any(self, book_id: int) -> Optional[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                'SELECT * FROM local_books WHERE id=?', (int(book_id),)
            ).fetchone()

    def restore_local_book(self, book_id: int) -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                'UPDATE local_books SET deleted_at=?, updated_at=? WHERE id=?',
                ('', now, int(book_id)),
            )

    def purge_local_book(self, book_id: int) -> None:
        with self._connect() as conn:
            conn.execute('DELETE FROM local_books WHERE id=?', (int(book_id),))

    def import_kindle_clippings(self, entries) -> dict:
        now = _now()
        added = 0
        skipped = 0
        with self._connect() as conn:
            for entry in entries:
                fingerprint = str(entry.get('fingerprint') or '')
                title = str(entry.get('title') or '')
                kind = str(entry.get('kind') or '')
                location = str(entry.get('location') or '')
                if fingerprint:
                    known = conn.execute(
                        'SELECT 1 FROM kindle_clippings WHERE fingerprint=? LIMIT 1',
                        (fingerprint,),
                    ).fetchone()
                    if known is not None:
                        skipped += 1
                        continue
                # 笔记被本机编辑后 fingerprint 会变，但位置仍指向同一条划线；
                # 重新导入 My Clippings 时按位置认领，避免生成本地重复条目。
                if location:
                    existing = conn.execute(
                        'SELECT 1 FROM kindle_clippings'
                        ' WHERE title=? AND kind=? AND location=? LIMIT 1',
                        (title, kind, location),
                    ).fetchone()
                    if existing is not None:
                        skipped += 1
                        continue
                cursor = conn.execute('''
                    INSERT OR IGNORE INTO kindle_clippings (
                        fingerprint, title, authors, kind, page, location,
                        added_at, content, imported_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ''', (
                    fingerprint,
                    title,
                    str(entry.get('authors') or ''),
                    kind,
                    str(entry.get('page') or ''),
                    location,
                    str(entry.get('added_at') or ''),
                    str(entry.get('content') or ''),
                    now,
                ))
                if int(cursor.rowcount or 0):
                    added += 1
                else:
                    skipped += 1
        return {'added': added, 'skipped': skipped}

    def list_kindle_clippings(self, search: str = '', limit: int = 1000) -> list[sqlite3.Row]:
        query = 'SELECT * FROM kindle_clippings'
        params: list = []
        text = str(search or '').strip()
        if text:
            like = f'%{text}%'
            query += ' WHERE title LIKE ? OR authors LIKE ? OR content LIKE ?'
            params.extend([like, like, like])
        query += ' ORDER BY id DESC LIMIT ?'
        params.append(int(limit))
        with self._connect() as conn:
            return conn.execute(query, params).fetchall()

    def count_kindle_clippings(self, search: str = '') -> int:
        query = 'SELECT COUNT(*) FROM kindle_clippings'
        params: list = []
        text = str(search or '').strip()
        if text:
            like = f'%{text}%'
            query += ' WHERE title LIKE ? OR authors LIKE ? OR content LIKE ?'
            params.extend([like, like, like])
        with self._connect() as conn:
            row = conn.execute(query, params).fetchone()
        return int(row[0] if row else 0)

    def count_kindle_clippings_for_title(self, title: str) -> int:
        text = str(title or '').strip()
        if not text:
            return 0
        with self._connect() as conn:
            row = conn.execute(
                'SELECT COUNT(*) FROM kindle_clippings WHERE title LIKE ?',
                (f'%{text}%',),
            ).fetchone()
        return int(row[0] if row else 0)

    def count_readable_kindle_clippings(self) -> int:
        """有正文的 Kindle 标注/笔记数量（书签正文为空，不计入）。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM kindle_clippings WHERE content<>''"
            ).fetchone()
        return int(row[0] if row else 0)

    def list_kindle_clippings_for_title(self, title: str,
                                        limit: int = 1000) -> list[sqlite3.Row]:
        """按书名取 Kindle 笔记：只匹配书名，不能像全文搜索那样命中正文。"""
        text = str(title or '').strip()
        if not text:
            return []
        with self._connect() as conn:
            return conn.execute(
                'SELECT * FROM kindle_clippings WHERE title LIKE ?'
                ' ORDER BY id DESC LIMIT ?',
                (f'%{text}%', int(limit)),
            ).fetchall()

    def import_book_annotations(self, entries, source: str = 'apple_books',
                                preserve_existing: bool = False,
                                make_conflicts: bool = False) -> dict:
        now = _now()
        added = 0
        updated = 0
        skipped = 0
        conflicts = []
        with self._connect() as conn:
            for entry in entries:
                source_id = str(entry.get('source_id') or '')
                if not source_id:
                    continue
                existing = conn.execute(
                    'SELECT id, record_id, local_book_id, deleted_at,'
                    ' selected_text, note FROM book_annotations'
                    ' WHERE source=? AND source_id=?',
                    (str(source), source_id),
                ).fetchone()
                record_id = int(entry.get('record_id') or 0)
                local_book_id = int(entry.get('local_book_id') or 0)
                incoming_text = str(entry.get('selected_text') or '')
                incoming_note = str(entry.get('note') or '')
                if existing is not None and preserve_existing:
                    if str(existing['deleted_at'] or ''):
                        skipped += 1
                        continue
                    if (
                        str(existing['selected_text'] or '') != incoming_text
                        or str(existing['note'] or '') != incoming_note
                    ):
                        if make_conflicts:
                            conflicts.append((
                                int(existing['id']), str(source), source_id,
                                str(entry.get('asset_id') or ''),
                                str(entry.get('title') or ''),
                                str(existing['selected_text'] or ''),
                                str(existing['note'] or ''),
                                incoming_text, incoming_note,
                            ))
                        skipped += 1
                        continue
                fields = (
                    str(entry.get('asset_id') or ''),
                    record_id, local_book_id,
                    str(entry.get('title') or ''),
                    str(entry.get('authors') or ''),
                    str(entry.get('kind') or ''),
                    incoming_text,
                    incoming_note,
                    str(entry.get('location') or ''),
                    str(entry.get('created_at') or ''),
                    str(entry.get('modified_at') or ''),
                    str(entry.get('fingerprint') or ''),
                    now,
                )
                if existing is None:
                    conn.execute('''
                        INSERT INTO book_annotations (
                            source, source_id, asset_id, record_id, local_book_id,
                            title, authors, kind, selected_text, note, location,
                            created_at, modified_at, fingerprint, imported_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (str(source), source_id, *fields))
                    added += 1
                else:
                    if not record_id:
                        record_id = int(existing['record_id'] or 0)
                    if not local_book_id:
                        local_book_id = int(existing['local_book_id'] or 0)
                    conn.execute('''
                        UPDATE book_annotations SET
                            asset_id=?, record_id=?, local_book_id=?, title=?,
                            authors=?, kind=?, selected_text=?, note=?, location=?,
                            created_at=?, modified_at=?, fingerprint=?,
                            imported_at=?, deleted_at=''
                        WHERE id=?
                    ''', (*fields[:1], record_id, local_book_id, *fields[3:], int(existing['id'])))
                    updated += 1
        for args in conflicts:
            self.add_book_annotation_conflict(*args)
        return {'added': added, 'updated': updated, 'skipped': skipped}

    @staticmethod
    def _annotation_where(record_id: int = 0, local_book_id: int = 0,
                          title: str = '', asset_id: str = '',
                          empty_asset: bool = False) -> tuple[str, list]:
        clauses = ["deleted_at=''"]
        params: list = []
        if int(record_id or 0):
            clauses.append('record_id=?')
            params.append(int(record_id))
        if int(local_book_id or 0):
            clauses.append('local_book_id=?')
            params.append(int(local_book_id))
        text = str(title or '').strip()
        if text:
            clauses.append('title LIKE ?')
            params.append(f'%{text}%')
        asset = str(asset_id or '').strip()
        if asset:
            clauses.append('asset_id=?')
            params.append(asset)
        elif empty_asset:
            # asset_id 为空表示"没有 asset ID 的笔记"，不能退化成不过滤。
            clauses.append("asset_id=''")
        return ' AND '.join(clauses), params

    def book_annotation_tombstones(self) -> set[tuple[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT source, source_id FROM book_annotations WHERE deleted_at<>''"
            ).fetchall()
        return {
            (str(row['source'] or ''), str(row['source_id'] or ''))
            for row in rows
        }

    def count_book_annotations(self, record_id: int = 0, local_book_id: int = 0,
                               title: str = '', only_text: bool = False,
                               asset_id: str = '', empty_asset: bool = False) -> int:
        where, params = self._annotation_where(
            record_id, local_book_id, title, asset_id, empty_asset,
        )
        if only_text:
            where += " AND (selected_text<>'' OR note<>'')"
        with self._connect() as conn:
            row = conn.execute(
                f'SELECT COUNT(*) FROM book_annotations WHERE {where}', params
            ).fetchone()
        return int(row[0] if row else 0)

    def list_book_annotations(self, record_id: int = 0, local_book_id: int = 0,
                              title: str = '', search: str = '',
                              limit: int = 2000, only_text: bool = False,
                              asset_id: str = '',
                              empty_asset: bool = False) -> list[sqlite3.Row]:
        where, params = self._annotation_where(
            record_id, local_book_id, title, asset_id, empty_asset,
        )
        if only_text:
            where += " AND (selected_text<>'' OR note<>'')"
        text = str(search or '').strip()
        if text:
            like = f'%{text}%'
            where += ' AND (title LIKE ? OR authors LIKE ? OR selected_text LIKE ? OR note LIKE ?)'
            params.extend([like, like, like, like])
        params.append(int(limit))
        with self._connect() as conn:
            return conn.execute(
                f'SELECT * FROM book_annotations WHERE {where}'
                ' ORDER BY created_at DESC, id DESC LIMIT ?', params
            ).fetchall()

    def list_annotation_assets(self, only_unbound: bool = False,
                               search: str = '') -> list[sqlite3.Row]:
        clauses = ["deleted_at=''", "(selected_text<>'' OR note<>'')"]
        params: list = []
        if only_unbound:
            clauses.append('record_id=0 AND local_book_id=0')
        text = str(search or '').strip()
        if text:
            clauses.append('(title LIKE ? OR authors LIKE ? OR asset_id LIKE ?)')
            like = f'%{text}%'
            params.extend([like, like, like])
        with self._connect() as conn:
            return conn.execute(f'''
                SELECT asset_id,
                    MAX(title) AS title,
                    MAX(authors) AS authors,
                    COUNT(*) AS note_count,
                    SUM(CASE WHEN record_id>0 THEN 1 ELSE 0 END) AS record_bound,
                    SUM(CASE WHEN local_book_id>0 THEN 1 ELSE 0 END) AS local_bound
                FROM book_annotations
                WHERE {' AND '.join(clauses)}
                GROUP BY asset_id
                ORDER BY title COLLATE NOCASE, asset_id
            ''', params).fetchall()

    def update_book_annotation(self, annotation_id: int,
                               selected_text: str = '', note: str = '') -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                'UPDATE book_annotations SET selected_text=?, note=?, modified_at=?'
                ' WHERE id=? AND deleted_at=?',
                (str(selected_text or ''), str(note or ''), now, int(annotation_id), ''),
            )

    def delete_book_annotation(self, annotation_id: int) -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                'UPDATE book_annotations SET deleted_at=?, modified_at=?'
                ' WHERE id=?',
                (now, now, int(annotation_id)),
            )

    def add_local_book_annotation(self, title: str, text: str = '', note: str = '',
                                  local_book_id: int = 0, asset_id: str = '',
                                  record_id: int = 0, authors: str = '') -> int:
        """新增一条本地手动笔记（存 book_annotations，source=local）。"""
        selected = str(text or '').strip()
        note_text = str(note or '').strip()
        if not selected and not note_text:
            return 0
        now = _now()
        book_title = str(title or '').strip()
        # 跨设备统一按书名归组，不能依赖本机自增 id（record_id/local_book_id 各设备不同）
        asset = f'local:title:{book_title}'
        with self._connect() as conn:
            cursor = conn.execute(
                '''INSERT INTO book_annotations (
                    source, source_id, asset_id, record_id, local_book_id,
                    title, authors, kind, selected_text, note, location,
                    created_at, modified_at, fingerprint, imported_at, deleted_at
                ) VALUES ('local', ?, ?, ?, ?, ?, ?, '', ?, ?, '', ?, ?, '', ?, '')''',
                (
                    f'local-{uuid.uuid4().hex}', asset,
                    int(record_id or 0), int(local_book_id or 0),
                    book_title, str(authors or ''), selected, note_text,
                    now, now, now,
                ),
            )
            return int(cursor.lastrowid or 0)

    def local_annotation_tombstones(self) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT source_id, deleted_at, title, asset_id FROM book_annotations"
                " WHERE source='local' AND deleted_at<>'' ORDER BY deleted_at DESC"
            ).fetchall()

    def apply_local_annotation_tombstone(self, source_id: str,
                                         deleted_at: str = '',
                                         title: str = '', asset_id: str = '') -> bool:
        """应用其他设备的本地笔记删除标记；本机有更晚编辑时保留本机。"""
        source_id = str(source_id or '').strip()
        if not source_id:
            return False
        stamp = str(deleted_at or '').strip() or _now()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, modified_at, deleted_at FROM book_annotations"
                " WHERE source='local' AND source_id=?",
                (source_id,),
            ).fetchone()
            if row is not None:
                if str(row['deleted_at'] or ''):
                    return False
                modified = str(row['modified_at'] or '')
                if modified and modified > stamp:
                    return False
                conn.execute(
                    "UPDATE book_annotations SET deleted_at=?, modified_at=?"
                    " WHERE id=?",
                    (stamp, stamp, int(row['id'])),
                )
                return True
            book_title = str(title or '').strip()
            asset = str(asset_id or '').strip() or f'local:title:{book_title}'
            conn.execute(
                '''INSERT INTO book_annotations (
                    source, source_id, asset_id, record_id, local_book_id,
                    title, authors, kind, selected_text, note, location,
                    created_at, modified_at, fingerprint, imported_at, deleted_at
                ) VALUES ('local', ?, ?, 0, 0, ?, '', '', '', '', '', ?, ?, '', ?, ?)''',
                (source_id, asset, book_title, stamp, stamp, stamp, stamp),
            )
            return True

    def add_book_annotation_conflict(self, annotation_id: int, source: str,
                                     source_id: str, asset_id: str, title: str,
                                     local_text: str, local_note: str,
                                     incoming_text: str, incoming_note: str) -> int:
        with self._connect() as conn:
            # 同一条本机/远端内容组合只提示一次：未处理时复用原冲突，
            # 已经处理过（例如用户选了「保留本机」）则不再重复弹窗，
            # 否则每次重新导入/同步都会把同一个分歧再报一遍。
            existing = conn.execute('''
                SELECT id, resolved_at FROM book_annotation_conflicts
                WHERE annotation_id=? AND local_text=? AND local_note=?
                  AND incoming_text=? AND incoming_note=?
                ORDER BY id DESC LIMIT 1
            ''', (
                int(annotation_id), str(local_text or ''), str(local_note or ''),
                str(incoming_text or ''), str(incoming_note or ''),
            )).fetchone()
            if existing:
                return 0 if str(existing['resolved_at'] or '') else int(existing['id'])
            cursor = conn.execute('''
                INSERT INTO book_annotation_conflicts (
                    annotation_id, source, source_id, asset_id, title,
                    local_text, local_note, incoming_text, incoming_note, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                int(annotation_id), str(source or ''), str(source_id or ''),
                str(asset_id or ''), str(title or ''), str(local_text or ''),
                str(local_note or ''), str(incoming_text or ''),
                str(incoming_note or ''), _now(),
            ))
            return int(cursor.lastrowid or 0)

    def book_annotation_conflict_kept_local(self, annotation_id: int,
                                             local_text: str, local_note: str,
                                             incoming_text: str,
                                             incoming_note: str) -> bool:
        """这条分歧是否已经由用户选择「保留本机」，后续同步不应再覆盖。"""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT resolved_at FROM book_annotation_conflicts"
                " WHERE annotation_id=? AND local_text=? AND local_note=?"
                " AND incoming_text=? AND incoming_note=?"
                " ORDER BY id DESC LIMIT 1",
                (
                    int(annotation_id), str(local_text or ''),
                    str(local_note or ''), str(incoming_text or ''),
                    str(incoming_note or ''),
                ),
            ).fetchone()
            if row is None or not str(row['resolved_at'] or ''):
                return False
            current = conn.execute(
                'SELECT selected_text, note FROM book_annotations WHERE id=?',
                (int(annotation_id),),
            ).fetchone()
            return (
                current is not None
                and str(current['selected_text'] or '') == str(local_text or '')
                and str(current['note'] or '') == str(local_note or '')
            )

    def count_book_annotation_conflicts(self) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM book_annotation_conflicts WHERE resolved_at=''"
            ).fetchone()
        return int(row[0] if row else 0)

    def list_book_annotation_conflicts(self, limit: int = 200) -> list[sqlite3.Row]:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM book_annotation_conflicts WHERE resolved_at=''"
                ' ORDER BY id DESC LIMIT ?', (int(limit),),
            ).fetchall()

    def resolve_book_annotation_conflict(self, conflict_id: int,
                                         keep_local: bool,
                                         keep_both: bool = False) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                'SELECT * FROM book_annotation_conflicts WHERE id=?',
                (int(conflict_id),),
            ).fetchone()
            if row is None or row['resolved_at']:
                return False
            annotation_id = int(row['annotation_id'])
            if keep_both:
                current = conn.execute(
                    'SELECT * FROM book_annotations WHERE id=?',
                    (annotation_id,),
                ).fetchone()
                if current is not None:
                    # 冲突 ID 只在本机自增，多台设备很可能重号；副本用随机后缀，
                    # 避免合并到其他设备时与已有副本撞 UNIQUE(source, source_id)。
                    suffix = uuid.uuid4().hex[:12]
                    source_id = f"{current['source_id']}#conflict-{suffix}"
                    fingerprint = f"{current['fingerprint']}#conflict-{suffix}"
                    conn.execute('''
                        INSERT INTO book_annotations (
                            source, source_id, asset_id, record_id, local_book_id,
                            title, authors, kind, selected_text, note, location,
                            created_at, modified_at, fingerprint, imported_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (
                        str(current['source'] or ''), source_id,
                        str(current['asset_id'] or ''), int(current['record_id'] or 0),
                        int(current['local_book_id'] or 0),
                        str(current['title'] or ''), str(current['authors'] or ''),
                        str(current['kind'] or ''), str(row['local_text'] or ''),
                        str(row['local_note'] or ''), str(current['location'] or ''),
                        str(current['created_at'] or ''), _now(), fingerprint, _now(),
                    ))
            elif keep_local:
                conn.execute(
                    'UPDATE book_annotations SET selected_text=?, note=?, modified_at=?'
                    ' WHERE id=?',
                    (str(row['local_text'] or ''), str(row['local_note'] or ''),
                     _now(), annotation_id),
                )
            else:
                # Apple 重新导入会保留本机版本并记录冲突，此时“采用远端”必须把
                # 远端内容真正写回，不能假设同步流程已经提前覆盖过。
                conn.execute(
                    'UPDATE book_annotations SET selected_text=?, note=?, modified_at=?'
                    ' WHERE id=?',
                    (str(row['incoming_text'] or ''), str(row['incoming_note'] or ''),
                     _now(), annotation_id),
                )
            if keep_both:
                # 两个都保留时当前行统一落到远端，本机旧版本作为副本留下。
                conn.execute(
                    'UPDATE book_annotations SET selected_text=?, note=?, modified_at=?'
                    ' WHERE id=?',
                    (str(row['incoming_text'] or ''), str(row['incoming_note'] or ''),
                     _now(), annotation_id),
                )
            conn.execute(
                'UPDATE book_annotation_conflicts SET resolved_at=? WHERE id=?',
                (_now(), int(conflict_id)),
            )
        return True

    def prune_resolved_book_annotation_conflicts(self, days: int = 30) -> int:
        cutoff = (
            datetime.now().astimezone() - timedelta(days=max(1, int(days)))
        ).isoformat(timespec='seconds')
        with self._connect() as conn:
            cursor = conn.execute(
                "DELETE FROM book_annotation_conflicts"
                " WHERE resolved_at<>'' AND resolved_at<?",
                (cutoff,),
            )
            return int(cursor.rowcount or 0)

    def update_kindle_clipping(self, clipping_id: int, content: str) -> None:
        with self._connect() as conn:
            conn.execute(
                'UPDATE kindle_clippings SET content=?, fingerprint=? WHERE id=?',
                (str(content or ''), f'edited-{uuid.uuid4().hex}', int(clipping_id)),
            )

    def delete_kindle_clipping(self, clipping_id: int) -> None:
        with self._connect() as conn:
            conn.execute('DELETE FROM kindle_clippings WHERE id=?', (int(clipping_id),))

    def bind_annotation_asset(self, asset_id: str, record_id: int = 0,
                              local_book_id: int = 0) -> int:
        if not str(asset_id or '').strip():
            return 0
        with self._connect() as conn:
            cursor = conn.execute(
                'UPDATE book_annotations SET record_id=?, local_book_id=?'
                ' WHERE asset_id=? AND deleted_at=?',
                (int(record_id or 0), int(local_book_id or 0), str(asset_id), ''),
            )
            return int(cursor.rowcount or 0)
