from __future__ import annotations

import hashlib
import re
from pathlib import Path

_SEPARATOR = re.compile(r'^={5,}\s*$', re.MULTILINE)
_KIND_LABELS = {
    'highlight': '划线',
    'note': '笔记',
    'bookmark': '书签',
}


def kind_label(kind: str) -> str:
    return _KIND_LABELS.get(kind, kind or '未知')


def _split_title(value: str) -> tuple[str, str]:
    text = value.strip()
    if text.endswith(')') and '(' in text:
        # 从末尾按括号配对回溯，兼容如「书名 (作者 (译者))」
        depth = 0
        start = -1
        for idx in range(len(text) - 1, -1, -1):
            ch = text[idx]
            if ch == ')':
                depth += 1
            elif ch == '(':
                depth -= 1
                if depth == 0:
                    start = idx
                    break
        if start > 0:
            title = text[:start].strip()
            authors = text[start + 1:-1].strip()
            if title:
                return title, authors
    return text, ''


def _kind(meta: str) -> str:
    lower = meta.lower()
    if 'highlight' in lower or '标注' in meta or '划线' in meta:
        return 'highlight'
    if 'note' in lower or '笔记' in meta:
        return 'note'
    if 'bookmark' in lower or '书签' in meta:
        return 'bookmark'
    return 'unknown'


def parse_clippings(path: str | Path) -> list[dict]:
    source = Path(path)
    try:
        text = source.read_text(encoding='utf-8-sig', errors='replace')
    except OSError:
        return []
    entries: list[dict] = []
    for block in _SEPARATOR.split(text):
        block = block.strip('\ufeff\r\n ')
        if not block:
            continue
        lines = [line.rstrip('\r') for line in block.splitlines()]
        if len(lines) < 2:
            continue
        title, authors = _split_title(lines[0])
        meta = lines[1].strip()
        if (
            not meta.startswith('-')
            and 'Location' not in meta
            and 'page' not in meta
            and '位置' not in meta
            and '添加于' not in meta
        ):
            continue
        kind = _kind(meta)
        page_match = (
            re.search(r'on page (\d+)', meta, re.IGNORECASE)
            or re.search(r'第\s*(\d+)\s*页', meta)
        )
        location_match = (
            re.search(r'(?:Location|Loc\.)\s*#?(\d+(?:-\d+)?)', meta, re.IGNORECASE)
            or re.search(r'位置\s*#?(\d+(?:-\d+)?)', meta)
        )
        added_match = (
            re.search(r'Added on\s+(.+)$', meta, re.IGNORECASE)
            or re.search(r'添加于\s*(.+)$', meta)
        )
        content = '\n'.join(line for line in lines[2:]).strip()
        if kind == 'bookmark':
            content = ''
        if not title or (kind in {'highlight', 'note'} and not content):
            continue
        page = page_match.group(1) if page_match else ''
        location = location_match.group(1) if location_match else ''
        added_at = added_match.group(1).strip() if added_match else ''
        fingerprint = hashlib.sha256(
            '|'.join([title, authors, kind, page, location, added_at, content]).encode('utf-8')
        ).hexdigest()
        entries.append({
            'fingerprint': fingerprint,
            'title': title,
            'authors': authors,
            'kind': kind,
            'page': page,
            'location': location,
            'added_at': added_at,
            'content': content,
        })
    return entries
