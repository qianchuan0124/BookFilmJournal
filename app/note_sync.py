from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path

from app import cloud_sync
from app.apple_books import bind_records
from app.db import Database


class NoteSyncError(Exception):
    pass


NOTES_DIR = 'notes'
NOTES_PREFIX = 'book_notes_'
NOTES_VERSION = 1


def _now_text() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def _digest(value: str) -> str:
    return hashlib.sha256(str(value or '').encode('utf-8')).hexdigest()


def _notes_folder(db: Database, create: bool = False,
                  folder: Path | None = None) -> Path:
    root = Path(folder) if folder is not None else cloud_sync.sync_folder(db, create=create)
    if root is None:
        raise NoteSyncError('没有可用的云同步目录，请先在应用设置中开启 iCloud 云盘或选择目录。')
    notes = root / NOTES_DIR
    if create:
        notes.mkdir(parents=True, exist_ok=True)
    return notes


def _book_entries(db: Database) -> list[dict]:
    entries = []
    # 书签/阅读位置没有可读内容，界面也不展示；不导出可让 notes 条数与
    # 设置页「笔记 N 条」保持一致，并减少同步文件体积。
    for row in db.list_book_annotations(limit=1000000, only_text=True):
        source = 'local' if str(row['source'] or '') == 'local' else 'apple_books'
        entries.append({
            'source': source,
            'source_id': str(row['source_id'] or ''),
            'asset_id': str(row['asset_id'] or ''),
            'title': str(row['title'] or ''),
            'authors': str(row['authors'] or ''),
            'kind': str(row['kind'] or ''),
            'selected_text': str(row['selected_text'] or ''),
            'note': str(row['note'] or ''),
            'location': str(row['location'] or ''),
            'created_at': str(row['created_at'] or ''),
            'modified_at': str(row['modified_at'] or ''),
            'fingerprint': str(row['fingerprint'] or ''),
        })
    return entries


def _kindle_entries(db: Database) -> list[dict]:
    entries = []
    for row in db.list_kindle_clippings(limit=1000000):
        content = str(row['content'] or '')
        if not content.strip():
            # 书签没有正文，界面也不展示，不进入同步文件。
            continue
        fingerprint = str(row['fingerprint'] or '')
        entries.append({
            'source': 'kindle',
            'source_id': fingerprint,
            'title': str(row['title'] or ''),
            'authors': str(row['authors'] or ''),
            'kind': str(row['kind'] or ''),
            'page': str(row['page'] or ''),
            'location': str(row['location'] or ''),
            'added_at': str(row['added_at'] or ''),
            'content': content,
            'fingerprint': fingerprint,
        })
    return entries


def _deleted_local_entries(db: Database) -> list[dict]:
    return [{
        'source': 'local',
        'source_id': str(row['source_id'] or ''),
        'deleted_at': str(row['deleted_at'] or ''),
        'title': str(row['title'] or ''),
        'asset_id': str(row['asset_id'] or ''),
    } for row in db.local_annotation_tombstones() if str(row['source_id'] or '')]


def collect_payload(db: Database) -> dict:
    return {
        'version': NOTES_VERSION,
        'exported_at': _now_text(),
        'device': cloud_sync.device_profile(),
        'notes': _book_entries(db) + _kindle_entries(db),
        'deleted_notes': _deleted_local_entries(db),
    }


def _write_payload(path: Path, payload: dict) -> None:
    temporary = path.with_name(path.name + '.part')
    try:
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8',
        )
        os.replace(temporary, path)
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise NoteSyncError(f'写入笔记同步文件失败：{exc}') from exc


def _read_payloads(folder: Path) -> list[dict]:
    result = []
    if not folder.is_dir():
        return result
    try:
        files = sorted(folder.glob(f'{NOTES_PREFIX}*.json'))
    except OSError:
        return result
    for path in files:
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and isinstance(data.get('notes'), list):
            result.append(data)
    return result


def _exact_key(entry: dict) -> str:
    return _digest('|'.join(str(entry.get(key) or '') for key in (
        'source', 'asset_id', 'kind', 'selected_text', 'note', 'location',
        'created_at', 'modified_at', 'content', 'page', 'added_at',
    )))


def merge_into_db(db: Database, notes: list[dict],
                  keep_existing: bool = False,
                  deleted_notes: list[dict] = None) -> dict:
    """合并笔记。同一 source_id 更新；不同 ID 但内容完全相同才去重。

    keep_existing=True 用于本机自己的 notes 文件：本机数据库才是最新版本，
    只补入数据库里没有的条目，不覆盖已有内容、也不生成自冲突。
    """
    added = 0
    updated = 0
    skipped = 0
    for raw in deleted_notes or []:
        if not isinstance(raw, dict):
            continue
        if str(raw.get('source') or '') != 'local':
            continue
        db.apply_local_annotation_tombstone(
            str(raw.get('source_id') or ''),
            str(raw.get('deleted_at') or ''),
            str(raw.get('title') or ''),
            str(raw.get('asset_id') or ''),
        )
    book_entries = []
    for raw in notes:
        if not isinstance(raw, dict):
            continue
        source = str(raw.get('source') or '')
        if source not in ('apple_books', 'local'):
            continue
        source_id = str(raw.get('source_id') or '')
        if not source_id:
            continue
        # 兼容旧版导出的本地笔记（曾被标成 apple_books）：source_id 前缀为 local-
        if source == 'apple_books' and source_id.startswith('local-'):
            source = 'local'
        entry_asset = str(raw.get('asset_id') or '')
        entry_title = str(raw.get('title') or '')
        if source == 'local' and entry_title:
            entry_asset = f'local:title:{entry_title.strip()}'
        book_entries.append({
            'source': source,
            'source_id': source_id,
            'asset_id': entry_asset,
            'title': entry_title,
            'authors': str(raw.get('authors') or ''),
            'kind': str(raw.get('kind') or ''),
            'selected_text': str(raw.get('selected_text') or ''),
            'note': str(raw.get('note') or ''),
            'location': str(raw.get('location') or ''),
            'created_at': str(raw.get('created_at') or ''),
            'modified_at': str(raw.get('modified_at') or ''),
            'fingerprint': str(raw.get('fingerprint') or ''),
        })
    bind_records(db, book_entries)

    tombstones = db.book_annotation_tombstones()
    existing = {
        (str(row['source'] or ''), str(row['source_id'] or '')): row
        for row in db.list_book_annotations(limit=1000000)
    }
    exact = {
        _exact_key({
            'source': str(row['source'] or ''),
            'asset_id': str(row['asset_id'] or ''),
            'kind': str(row['kind'] or ''),
            'selected_text': str(row['selected_text'] or ''),
            'note': str(row['note'] or ''),
            'location': str(row['location'] or ''),
            'created_at': str(row['created_at'] or ''),
            'modified_at': str(row['modified_at'] or ''),
        })
        for row in existing.values()
    }
    for entry in book_entries:
        key = (entry['source'], entry['source_id'])
        if key in tombstones:
            skipped += 1
            continue
        if key in existing:
            if keep_existing:
                skipped += 1
                continue
            old = existing[key]
            old_text = str(old['selected_text'] or '')
            old_note = str(old['note'] or '')
            if old_text != entry['selected_text'] or old_note != entry['note']:
                if db.book_annotation_conflict_kept_local(
                    int(old['id']), old_text, old_note,
                    entry['selected_text'], entry['note'],
                ):
                    # 用户已经明确选择保留本机，后续同步不再用云端版本覆盖。
                    skipped += 1
                    continue
                db.add_book_annotation_conflict(
                    int(old['id']), entry['source'], entry['source_id'],
                    entry['asset_id'], entry['title'], old_text, old_note,
                    entry['selected_text'], entry['note'],
                )
                # 存在内容冲突时保留本机内容，等待用户在冲突弹窗中决定。
                skipped += 1
                continue
            db.import_book_annotations([entry], source=entry['source'])
            # 同一批 notes 里可能有多台设备写同一个 source_id；更新后再用新值
            # 参与后续冲突判断，避免第二次仍和旧文本比较。
            exact.discard(_exact_key({
                'source': str(old['source'] or ''),
                'asset_id': str(old['asset_id'] or ''),
                'kind': str(old['kind'] or ''),
                'selected_text': str(old['selected_text'] or ''),
                'note': str(old['note'] or ''),
                'location': str(old['location'] or ''),
                'created_at': str(old['created_at'] or ''),
                'modified_at': str(old['modified_at'] or ''),
            }))
            existing[key] = {
                **dict(old),
                'selected_text': entry['selected_text'],
                'note': entry['note'],
                'modified_at': entry['modified_at'],
            }
            exact.add(_exact_key(entry))
            updated += 1
            continue
        exact_key = _exact_key(entry)
        if exact_key in exact:
            skipped += 1
            continue
        db.import_book_annotations([entry], source=entry['source'])
        exact.add(exact_key)
        added += 1

    kindle_existing = {
        str(row['fingerprint'] or '') for row in db.list_kindle_clippings(limit=1000000)
    }
    for raw in notes:
        if not isinstance(raw, dict):
            continue
        if str(raw.get('source') or '') != 'kindle':
            continue
        fingerprint = str(raw.get('fingerprint') or '')
        if not fingerprint:
            fingerprint = _exact_key(raw)
        if fingerprint in kindle_existing:
            skipped += 1
            continue
        result = db.import_kindle_clippings([{
            'fingerprint': fingerprint,
            'title': str(raw.get('title') or ''),
            'authors': str(raw.get('authors') or ''),
            'kind': str(raw.get('kind') or ''),
            'page': str(raw.get('page') or ''),
            'location': str(raw.get('location') or ''),
            'added_at': str(raw.get('added_at') or ''),
            'content': str(raw.get('content') or ''),
        }])
        kindle_existing.add(fingerprint)
        added += int(result.get('added', 0))
        skipped += int(result.get('skipped', 0))
    return {'added': added, 'updated': updated, 'skipped': skipped, 'total': len(notes)}


def export_local_notes(db: Database, folder: Path | None = None) -> dict:
    notes_folder = _notes_folder(db, create=True, folder=folder)
    tag = str(cloud_sync.device_profile().get('tag') or 'device')
    path = notes_folder / f'{NOTES_PREFIX}{tag}.json'
    try:
        previous = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        previous = None
    if isinstance(previous, dict):
        old_notes = previous.get('notes')
        if isinstance(old_notes, list):
            old_notes = [item for item in old_notes if isinstance(item, dict)]
            # 只在数据库一条笔记都没有时（重装/换库）才从文件补回：
            # 数据库仍有笔记时说明这是正常使用，不能把本机删掉的笔记再导回来。
            old_deleted = previous.get('deleted_notes')
            if not isinstance(old_deleted, list):
                old_deleted = []
            if (
                old_notes
                and not db.list_book_annotations(limit=1, only_text=True)
                and not db.count_readable_kindle_clippings()
            ):
                merge_into_db(
                    db, old_notes, keep_existing=True,
                    deleted_notes=[i for i in old_deleted if isinstance(i, dict)])

    payload = collect_payload(db)
    changed = True
    if (
        isinstance(previous, dict)
        and previous.get('notes') == payload['notes']
        and previous.get('deleted_notes') == payload['deleted_notes']
    ):
        changed = False
    if changed:
        _write_payload(path, payload)
    return {'count': len(payload['notes']), 'changed': changed}


def sync_notes(db: Database, folder: Path | None = None) -> dict:
    """读取所有设备的 notes 文件并合并，再写回本机文件。

    本机自己的文件只补缺失条目（本机数据库才是最新版本），其他设备的文件
    按正常冲突规则合并；必须先读完所有文件再写本机文件，否则重装/换库后
    会用空文件覆盖云端保存的本机笔记。
    """
    notes_folder = _notes_folder(db, create=True, folder=folder)
    payloads = _read_payloads(notes_folder)
    own_tag = str(cloud_sync.device_profile().get('tag') or '')
    own_notes: list = []
    other_notes: list = []
    own_deleted: list = []
    other_deleted: list = []
    for payload in payloads:
        device = payload.get('device')
        tag = str(device.get('tag') or '') if isinstance(device, dict) else ''
        is_own = bool(own_tag and tag == own_tag)
        (own_notes if is_own else other_notes).extend(
            item for item in (payload.get('notes') or [])
            if isinstance(item, dict)
        )
        (own_deleted if is_own else other_deleted).extend(
            item for item in (payload.get('deleted_notes') or [])
            if isinstance(item, dict)
        )
    merged = {'added': 0, 'updated': 0, 'skipped': 0, 'total': 0}
    # 数据库里已有笔记时，本机文件只是它的旧快照：不再回灌，避免把本机
    # 删掉的笔记（尤其没有墓碑的 Kindle 笔记）又加回来。只有重装/换库后
    # 数据库为空时，才用本机文件恢复。
    if (
        own_notes
        and not db.list_book_annotations(limit=1, only_text=True)
        and not db.count_readable_kindle_clippings()
    ):
        result = merge_into_db(
            db, own_notes, keep_existing=True, deleted_notes=own_deleted)
        for key in merged:
            merged[key] += int(result.get(key, 0))
    if other_notes or other_deleted:
        result = merge_into_db(
            db, other_notes, deleted_notes=other_deleted)
        for key in merged:
            merged[key] += int(result.get(key, 0))
    local = collect_payload(db)
    tag = str(local['device'].get('tag') or 'device')
    out_path = notes_folder / f'{NOTES_PREFIX}{tag}.json'
    try:
        previous = json.loads(out_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        previous = None
    if not (
        isinstance(previous, dict)
        and previous.get('notes') == local['notes']
        and previous.get('deleted_notes') == local['deleted_notes']
    ):
        _write_payload(out_path, local)
    return {
        'folder': str(notes_folder),
        'files': len(payloads),
        'local_notes': len(local['notes']),
        **merged,
    }
