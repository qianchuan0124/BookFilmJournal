from __future__ import annotations

import html
import re
import sqlite3
from pathlib import Path

from app.kindle.library import title_key
from app.words import title_variants

_UNKNOWN_AUTHORS = {'未知作者', 'unknown', '佚名'}


class CalibreMetadataError(Exception):
    pass


def read_calibre_books(root: str | Path) -> list[dict]:
    library = Path(root).expanduser().resolve()
    database = library / 'metadata.db'
    if not database.is_file():
        raise CalibreMetadataError(f'没有找到 Calibre 数据库：{database}')
    conn = None
    try:
        conn = sqlite3.connect(f'{database.as_uri()}?mode=ro', uri=True)
        conn.row_factory = sqlite3.Row
        tables = {
            str(row[0]) for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if 'books' not in tables:
            raise CalibreMetadataError('metadata.db 不是有效的 Calibre 书库。')
        language_sql = "''"
        if 'books_languages_link' in tables and 'languages' in tables:
            language_sql = '''(
                SELECT group_concat(l.lang_code, ',')
                FROM books_languages_link bll
                JOIN languages l ON l.id = bll.lang_code
                WHERE bll.book = b.id
            )'''
        query = f'''
            SELECT b.id, b.title, b.path,
                COALESCE((
                    SELECT group_concat(a.name, ' & ')
                    FROM books_authors_link bal
                    JOIN authors a ON a.id = bal.author
                    WHERE bal.book = b.id
                ), '') AS authors,
                COALESCE((
                    SELECT s.name
                    FROM books_series_link bsl
                    JOIN series s ON s.id = bsl.series
                    WHERE bsl.book = b.id
                    LIMIT 1
                ), '') AS series_name,
                COALESCE((
                    SELECT p.name
                    FROM books_publishers_link bpl
                    JOIN publishers p ON p.id = bpl.publisher
                    WHERE bpl.book = b.id
                    LIMIT 1
                ), '') AS publisher,
                COALESCE((
                    SELECT c.text FROM comments c WHERE c.book = b.id LIMIT 1
                ), '') AS description,
                COALESCE((
                    SELECT group_concat(t.name, ',')
                    FROM books_tags_link btl
                    JOIN tags t ON t.id = btl.tag
                    WHERE btl.book = b.id
                ), '') AS tags,
                {language_sql} AS language
            FROM books b
        '''
        rows = conn.execute(query).fetchall()
    except sqlite3.Error as exc:
        raise CalibreMetadataError(f'读取 Calibre 数据库失败：{exc}') from exc
    finally:
        try:
            conn.close()
        except Exception:
            pass
    result = []
    for row in rows:
        description = html.unescape(re.sub(r'<[^>]+>', ' ', str(row['description'] or '')))
        description = re.sub(r'\s+', ' ', description).strip()
        cover_path = ''
        rel = str(row['path'] or '').strip()
        if rel:
            try:
                cover = (library / rel / 'cover.jpg').resolve()
                if cover.is_relative_to(library) and cover.is_file():
                    cover_path = str(cover)
            except OSError:
                pass
        result.append({
            'title': str(row['title'] or '').strip(),
            'authors': str(row['authors'] or '').strip(),
            'series': str(row['series_name'] or '').strip(),
            'publisher': str(row['publisher'] or '').strip(),
            'description': description,
            'tags': str(row['tags'] or '').strip(),
            'language': str(row['language'] or '').strip(),
            'cover_path': cover_path,
        })
    return result


def _author_key(value: str) -> str:
    raw = str(value or '').strip()
    if raw.lower() in _UNKNOWN_AUTHORS or raw in _UNKNOWN_AUTHORS:
        return ''
    return title_key(raw)


def find_local_matches(books: list, entries: list[dict]) -> dict[int, list]:
    by_title: dict[str, list] = {}
    for book in books:
        for key in title_variants(str(book['title'] or '')):
            by_title.setdefault(key, []).append(book)
    matches: dict[int, list] = {}
    for index, entry in enumerate(entries):
        author_key = _author_key(entry['authors'])
        seen_ids: set[int] = set()
        narrowed: list = []
        for key in title_variants(entry['title']):
            for book in by_title.get(key, ()):
                book_id = int(book['id'])
                if book_id in seen_ids:
                    continue
                book_author = _author_key(book['authors'] or '')
                if not author_key or not book_author or book_author == author_key:
                    seen_ids.add(book_id)
                    narrowed.append(book)
            if narrowed:
                break
        if narrowed:
            matches[index] = narrowed
    return matches
