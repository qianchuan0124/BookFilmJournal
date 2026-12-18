"""豆瓣 Top250（影视 / 图书）榜单抓取与缓存。

榜单本身不适合每次打开界面都联网：抓一次落盘到 cache/top250.json，
默认 7 天有效，页面/卡片只读缓存判断条目是否在榜。
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Dict

from app.config import CACHE_DIR
from app.ui.formatting import display_title

CACHE_PATH = CACHE_DIR / 'top250.json'
MAX_AGE_SECONDS = 7 * 24 * 3600
CACHE_VERSION = 3

_MEMO: Dict[str, object] = {}


def _load_raw() -> dict:
    if 'raw' in _MEMO:
        return _MEMO['raw']  # type: ignore[return-value]
    data = {}
    try:
        data = json.loads(CACHE_PATH.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    _MEMO['raw'] = data
    return data


def _ranks(media_type: str) -> Dict[str, int]:
    key = 'movie' if media_type == 'movie' else 'book'
    raw = _load_raw().get(key) or {}
    if not isinstance(raw, dict):
        return {}
    return {str(k): int(v) for k, v in raw.items()}


def _ratings(media_type: str) -> Dict[str, float]:
    key = 'movie_ratings' if media_type == 'movie' else 'book_ratings'
    raw = _load_raw().get(key) or {}
    if not isinstance(raw, dict):
        return {}
    result = {}
    for subject_id, value in raw.items():
        try:
            result[str(subject_id)] = round(float(value), 1)
        except (TypeError, ValueError):
            continue
    return result


def items(media_type: str) -> list[dict]:
    """榜单条目（按名次排序）：名次、标题、评分、豆瓣链接、封面地址。"""
    key = 'movie_items' if media_type == 'movie' else 'book_items'
    raw = _load_raw().get(key) or []
    if not isinstance(raw, list):
        return []
    result = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        try:
            rank = int(entry.get('rank') or 0)
        except (TypeError, ValueError):
            continue
        if rank <= 0:
            continue
        result.append({
            'rank': rank,
            'id': str(entry.get('id') or ''),
            'title': str(entry.get('title') or ''),
            'url': str(entry.get('url') or ''),
            'cover': str(entry.get('cover') or ''),
            'rating': round(float(entry.get('rating') or 0), 1),
        })
    result.sort(key=lambda item: item['rank'])
    return result


def rating_of(media_type: str, subject_id) -> float:
    """榜单自带的豆瓣评分；不在榜或没缓存时返回 0。"""
    return _ratings(media_type).get(str(subject_id or ''), 0.0)


def rank_of(media_type: str, subject_id) -> int:
    """条目在 Top250 里的名次；不在榜或没缓存时返回 0。"""
    return _ranks(media_type).get(str(subject_id or ''), 0)


def is_top250(media_type: str, subject_id) -> bool:
    return rank_of(media_type, subject_id) > 0


def title_keys(title: str) -> list[str]:
    """同书不同版本/合集的标题归一化键：全名、去掉版次括注、去掉「全集」等后缀、冒号前主标题。"""
    text = display_title(title or '')
    keys: list[str] = []

    def add(value: str) -> None:
        key = re.sub(r'\s+', '', value or '').lower()
        if key and key not in keys:
            keys.append(key)

    add(text)
    no_brackets = re.sub(
        r'[（(【\[]\s*(?:全[一二三四五六七八九十\d]+[册部卷]|上下册|上中下册?'
        r'|全集|套装|合集|精装|平装|典藏|插图|修订|纪念|完整|增订)[^）)】\]]*[）)】\]]',
        '', text)
    add(no_brackets)
    no_suffix = re.sub(
        r'\s*(?:全集|套装|合集|全[一二三四五六七八九十\d]+[册部卷]|上下册|上中下册?)\s*$',
        '', no_brackets)
    add(no_suffix)
    add(re.split(r'[:：]', no_suffix, maxsplit=1)[0])
    return keys


def _stale() -> bool:
    raw = _load_raw()
    try:
        version = int(raw.get('version') or 0)
    except (TypeError, ValueError):
        version = 0
    if version < CACHE_VERSION:
        return True
    stamp = raw.get('fetched_at') or ''
    try:
        fetched = datetime.strptime(stamp, '%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError):
        return True
    return (datetime.now() - fetched).total_seconds() > MAX_AGE_SECONDS


def _fetch_collection(media_type: str, should_stop=None):
    import requests

    host = 'book' if media_type == 'book' else 'movie'
    headers = {
        'User-Agent': ('Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) '
                       'AppleWebKit/605.1.15 (KHTML, like Gecko) '
                       'Version/17.0 Mobile/15E148 Safari/604.1'),
        'Referer': f'https://m.douban.com/subject_collection/{host}_top250',
        'Accept': 'application/json',
    }
    ranks: Dict[str, int] = {}
    ratings: Dict[str, float] = {}
    entries: list[dict] = []
    for start in range(0, 250, 50):
        if should_stop is not None and should_stop():
            break
        url = (f'https://m.douban.com/rexxar/api/v2/subject_collection/'
               f'{host}_top250/items?start={start}&count=50&for_mobile=1')
        response = requests.get(url, headers=headers, timeout=15)
        if response.status_code != 200:
            break
        items = (response.json() or {}).get('subject_collection_items') or []
        if not items:
            break
        for offset, item in enumerate(items):
            subject_id = str(item.get('id') or '').strip()
            if subject_id.isdigit():
                ranks[subject_id] = start + offset + 1
                rating = item.get('rating') or {}
                try:
                    value = float(rating.get('value') or 0)
                except (TypeError, ValueError):
                    value = 0.0
                if value > 0:
                    ratings[subject_id] = round(value, 1)
                entries.append({
                    'rank': start + offset + 1,
                    'id': subject_id,
                    'title': str(item.get('title') or ''),
                    'url': str(item.get('url') or item.get('uri') or ''),
                    'cover': str(item.get('cover_url') or ''),
                    'rating': round(value, 1) if value > 0 else 0,
                })
        time.sleep(0.6)
    return ranks, ratings, entries


def refresh_top250(force: bool = False, should_stop=None) -> bool:
    """拉榜单并落盘；缓存新鲜且未强制时直接复用。返回是否发生了更新。"""
    if not force and not _stale():
        return False
    raw = dict(_load_raw())
    changed = False
    for media_type in ('movie', 'book'):
        if should_stop is not None and should_stop():
            break
        ranks, ratings, entries = _fetch_collection(media_type, should_stop=should_stop)
        # 半途被限流时只拿到前几十条：别用残缺榜单覆盖完整缓存。
        if len(ranks) < 200:
            continue
        if ranks:
            raw[media_type] = ranks
            raw['movie_ratings' if media_type == 'movie' else 'book_ratings'] = ratings
            raw['movie_items' if media_type == 'movie' else 'book_items'] = entries
            changed = True
    if changed:
        raw['fetched_at'] = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        raw['version'] = CACHE_VERSION
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(raw, ensure_ascii=False), encoding='utf-8')
        _MEMO['raw'] = raw
    return changed
