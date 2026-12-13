from __future__ import annotations

from app.apple_books import kind_label as apple_kind_label
from app.db import Database
from app.kindle.clippings import kind_label as kindle_kind_label
from app.words import title_variants


def _same_book(book_title: str, title: str) -> bool:
    """按书名变体（去括号/副标题/版本后缀）判断是否是同一本书。"""
    expected = set(title_variants(title))
    if not expected:
        return True
    return bool(expected & set(title_variants(book_title)))


def load_book_notes(db: Database, local_book_id: int = 0,
                    title: str = '', asset_id: str = '') -> list[dict]:
    """合并一本书的 Kindle 与 Apple Books 笔记，按时间倒序。"""
    items: list[dict] = []
    if title:
        seen_clipping_ids: set[int] = set()
        variants = list(dict.fromkeys([title, *title_variants(title)]))
        for variant in variants:
            for row in db.list_kindle_clippings_for_title(variant, limit=100000):
                cid = int(row['id'])
                if cid in seen_clipping_ids:
                    continue
                # 书名只做包含匹配，再按变体过滤掉「三体 → 三体Ⅱ」这类误命中。
                if not _same_book(str(row['title'] or ''), title):
                    continue
                content = str(row['content'] or '').strip()
                if not content:
                    continue
                seen_clipping_ids.add(cid)
                items.append({
                    'id': cid,
                    'source_key': 'kindle',
                    'source': 'Kindle',
                    'kind': kindle_kind_label(str(row['kind'] or '')),
                    'text': content,
                    'note': '',
                    'date': str(row['added_at'] or ''),
                })
    annotations = []
    if asset_id:
        annotations = db.list_book_annotations(
            asset_id=asset_id, only_text=True, limit=100000,
        )
    elif int(local_book_id or 0):
        annotations = db.list_book_annotations(
            local_book_id=int(local_book_id), only_text=True, limit=100000,
        )
    if not annotations and title:
        seen_ann_ids: set[int] = set()
        variants = list(dict.fromkeys([title, *title_variants(title)]))
        for variant in variants:
            for row in db.list_book_annotations(
                title=variant, only_text=True, limit=100000,
            ):
                aid = int(row['id'])
                if aid in seen_ann_ids:
                    continue
                if _same_book(str(row['title'] or ''), title):
                    seen_ann_ids.add(aid)
                    annotations.append(row)
    for row in annotations:
        text = str(row['selected_text'] or '').strip()
        note = str(row['note'] or '').strip()
        if not text and not note:
            continue
        items.append({
            'id': int(row['id']),
            'source_key': 'apple',
            'source': 'Apple Books',
            'kind': apple_kind_label(str(row['kind'] or '')),
            'text': text,
            'note': note,
            'date': str(row['created_at'] or ''),
        })
    # 跨来源只合并正文和笔记都完全相同的条目；同一来源内的重复划线仍然保留。
    grouped: dict[tuple[str, str], list[dict]] = {}
    for item in items:
        key = (item['text'].strip(), item['note'].strip())
        grouped.setdefault(key, []).append(item)
    deduped: list[dict] = []
    for group in grouped.values():
        apple = [item for item in group if item.get('source_key') == 'apple']
        deduped.extend(apple if apple else group)
    deduped.sort(key=lambda item: item.get('date') or '', reverse=True)
    return deduped


def count_book_notes(db: Database, local_book_id: int = 0, title: str = '') -> int:
    # 复用合并/去重后的结果，避免 Apple 与 Kindle 的完全相同划线重复计数。
    return len(load_book_notes(db, local_book_id, title))


def count_notes_by_title(db: Database, titles) -> dict[str, int]:
    """批量统计多个书名的去重笔记数（仅 2 次 SQL 查询，避免 N+1）。"""
    unique_titles = {str(t) for t in titles if t}
    if not unique_titles:
        return {}
    by_variant: dict[str, list[tuple[str, str, str]]] = {}
    with db._connect() as conn:
        for row in conn.execute(
            "SELECT title, content FROM kindle_clippings WHERE TRIM(content) <> ''"
        ).fetchall():
            content = str(row['content'] or '').strip()
            if not content:
                continue
            entry = ('kindle', content, '')
            for var in set(title_variants(str(row['title'] or ''))):
                by_variant.setdefault(var, []).append(entry)
        for row in conn.execute(
            "SELECT title, selected_text, note FROM book_annotations"
            " WHERE deleted_at='' AND (TRIM(selected_text) <> '' OR TRIM(note) <> '')"
        ).fetchall():
            text = str(row['selected_text'] or '').strip()
            note = str(row['note'] or '').strip()
            if not text and not note:
                continue
            entry = ('apple', text, note)
            for var in set(title_variants(str(row['title'] or ''))):
                by_variant.setdefault(var, []).append(entry)

    result: dict[str, int] = {}
    for title in unique_titles:
        matched: list[tuple[str, str, str]] = []
        seen_entry_ids: set[int] = set()
        for var in set(title_variants(title)):
            for item in by_variant.get(var, ()):
                oid = id(item)
                if oid not in seen_entry_ids:
                    seen_entry_ids.add(oid)
                    matched.append(item)
        if not matched:
            result[title] = 0
            continue
        grouped: dict[tuple[str, str], list[str]] = {}
        for source_key, text, note in matched:
            grouped.setdefault((text, note), []).append(source_key)
        total = 0
        for sources in grouped.values():
            apple_count = sources.count('apple')
            total += apple_count if apple_count else len(sources)
        result[title] = total
    return result
