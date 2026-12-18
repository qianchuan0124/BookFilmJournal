from __future__ import annotations

import re

from app.apple_books import kind_label as apple_kind_label
from app.db import Database
from app.kindle.clippings import kind_label as kindle_kind_label
from app.words import title_variants


_VOLUME_RE = re.compile(r'第[0-9一二三四五六七八九十百]+[部册卷]|[上下中]册')
_EDITION_RE = re.compile(
    r'第[0-9一二三四五六七八九十百]+版|修订版|新版|增订版|精装版|平装版|典藏版'
    r'|插图版|纪念版|完整版|畅销版|经典版|收藏版|全[0-9一二三四五六七八九十]+[册部卷]'
    r'|套装|全集|合集|精装|平装|典藏|插图|修订|增订|纪念|完整')
_MARKETING_RE = re.compile(r'[!！?？]|畅销|经典|必读|推荐|圣经|神作|豆瓣')


def _bracket_qualifiers(title: str) -> set[str]:
    """提取区分分册/主题的括注（如（第1部）、（宏观经济学分册）），忽略版次/营销括注。"""
    text = str(title or '').split(' / ')[0]
    result: set[str] = set()
    for match in re.finditer(r'[（(【\[]([^）)】\]]*)[）)】\]]', text):
        content = re.sub(r'[\s]+', '', match.group(1)).lower()
        if not content:
            continue
        if _VOLUME_RE.search(content):
            result.add(content)
        elif not _EDITION_RE.search(content) and not _MARKETING_RE.search(content):
            if len(content) <= 16:
                result.add(content)
    return result


def _has_subtitle(title: str) -> bool:
    text = str(title or '').strip().strip('《》〈〉 ')
    text = text.split(' / ')[0]
    parts = re.split(r'[：:]', text, maxsplit=1)
    return len(parts) == 2 and bool(parts[1].strip())


def _same_book(book_title: str, title: str) -> bool:
    """按书名变体（去括号/版本后缀/副标题回退）判断是否是同一本书。

    「经济学原理（第7版）：宏观经济学分册」与「……：微观经济学分册」的
    冒号前主标题相同，但各自带有不同的副标题，不能因为主标题相同而合并。
    """
    expected = set(title_variants(title))
    if not expected:
        return True
    qual_title = _bracket_qualifiers(title)
    qual_book = _bracket_qualifiers(book_title)
    if qual_title and qual_book and qual_title != qual_book:
        return False
    strict_title = set(title_variants(title, include_prefix=False))
    strict_book = set(title_variants(book_title, include_prefix=False))
    if strict_title & strict_book:
        return True
    if _has_subtitle(title) and _has_subtitle(book_title):
        return False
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
    has_scoped_annotations = bool(annotations)
    seen_ann_ids = {int(row['id']) for row in annotations}
    if title:
        variants = list(dict.fromkeys([title, *title_variants(title)]))
        for variant in variants:
            for row in db.list_book_annotations(
                title=variant, only_text=True, limit=100000,
            ):
                aid = int(row['id'])
                if aid in seen_ann_ids:
                    continue
                is_local = str(row['source'] or '') == 'local'
                # 已有按 asset/local_book 过滤的结果时，只补充本地手动笔记；
                # 仅按书名打开时沿用原有逻辑（合并全部来源再按书名过滤）。
                if has_scoped_annotations and not is_local:
                    continue
                if _same_book(str(row['title'] or ''), title):
                    seen_ann_ids.add(aid)
                    annotations.append(row)
    for row in annotations:
        text = str(row['selected_text'] or '').strip()
        note = str(row['note'] or '').strip()
        if not text and not note:
            continue
        is_local = str(row['source'] or '') == 'local'
        items.append({
            'id': int(row['id']),
            'source_key': 'local' if is_local else 'apple',
            'source': '本地' if is_local else 'Apple Books',
            'kind': '' if is_local else apple_kind_label(str(row['kind'] or '')),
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
    """批量统计多个书名的去重笔记数（避免逐本 N+1 查询）。"""
    unique_titles = {str(t) for t in titles if t}
    if not unique_titles:
        return {}

    entries: list[tuple[str, str, str, str]] = []
    for row in db.list_kindle_clippings(limit=1000000):
        content = str(row['content'] or '').strip()
        if content:
            entries.append(('kindle', str(row['title'] or ''), content, ''))
    for row in db.list_book_annotations(limit=1000000, only_text=True):
        text = str(row['selected_text'] or '').strip()
        note = str(row['note'] or '').strip()
        if not text and not note:
            continue
        source = 'local' if str(row['source'] or '') == 'local' else 'apple'
        entries.append((source, str(row['title'] or ''), text, note))

    by_variant: dict[str, list[int]] = {}
    for index, (_source, entry_title, _text, _note) in enumerate(entries):
        for var in set(title_variants(entry_title)):
            by_variant.setdefault(var, []).append(index)

    result: dict[str, int] = {}
    for title in unique_titles:
        matched: list[tuple[str, str, str]] = []
        seen_indexes: set[int] = set()
        for var in set(title_variants(title)):
            for index in by_variant.get(var, ()):
                if index in seen_indexes:
                    continue
                seen_indexes.add(index)
                _source, entry_title, text, note = entries[index]
                if not _same_book(entry_title, title):
                    continue
                matched.append((_source, text, note))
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
