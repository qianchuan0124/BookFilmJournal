"""数据库快照同步到网盘目录（iCloud 云盘 / OneDrive / 自定义目录）。

不依赖任何云服务 SDK，也不需要在应用内登录：系统登录并开启 iCloud 云盘
（Windows 为 iCloud for Windows）后，网盘目录就是普通文件夹，应用把
SQLite 一致性快照写进去，另一端读取最新快照恢复即可。

正在使用的数据库不会直接放到同步目录里，避免多设备并发写、iCloud 异步上传
和占位文件导致数据库损坏。
"""
import hashlib
import json
import os
import platform
import re
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from app import explore
from app.config import APP_VERSION, COVERS_DIR, DB_PATH, ROOT
from app.cover_sync import is_custom_cover, read_cover_base64, save_cover_base64
from app.media_meta import (
    import_movie_durations, movie_duration, parse_duration, persist_movie_durations,
    seed_from_doulist_items, sync_book_pages, sync_community_ratings,
    sync_movie_durations,
)

SYNC_SUBDIR = '书影记录'
DEVICES_NAME = 'devices.json'
SNAPSHOT_PREFIX = 'douban_trace_'
SNAPSHOT_SUFFIX = '.db'
ICLOUD_STUB_SUFFIX = f'{SNAPSHOT_SUFFIX}.icloud'
MANIFEST_NAME = 'latest.json'
# 每台设备分别保留：自动备份最近 3 份、手动备份最近 2 份，互不影响。
SNAPSHOT_KEEP_AUTO = 3
SNAPSHOT_KEEP_MANUAL = 2
KIND_AUTO = 'auto'
KIND_MANUAL = 'manual'
SNAPSHOT_NAME_RE = re.compile(
    rf'^{re.escape(SNAPSHOT_PREFIX)}(\d{{8}}_\d{{6}})_([0-9a-f]{{4}})'
    rf'(?:_({KIND_AUTO}|{KIND_MANUAL}))?(?:_(\d+))?{re.escape(SNAPSHOT_SUFFIX)}$'
)
LOCAL_BACKUP_KEEP = 5

COUNT_TABLES = (
    'records', 'doulists', 'doulist_items', 'plan_folders', 'plan_items',
    'book_words', 'book_meta', 'movie_meta', 'ignored_subjects', 'purged_records',
)
LOCAL_ONLY_TABLES = (
    'local_book_groups', 'local_books', 'kindle_transfers', 'kindle_clippings',
    'book_annotations', 'book_annotation_conflicts',
)

# 只属于当前设备的设置：不写进快照，恢复时保留本机值。
LOCAL_SETTING_KEYS = (
    'douban_cookie',
    'book_library_dir',
    'cloud_sync_dir',
    'cloud_sync_last_state',
    'cloud_sync_last_time',
    'cloud_sync_last_snapshot',
    'cloud_sync_auto_backup',
    'cloud_sync_auto_sync',
    'sync_mode',
    'theme',
    'report_theme',
    'display_avatar',
    'kindle_preset',
    'kindle_last_import_dir',
    'kindle_auto_optimize_import',
    'kindle_auto_send_missing',
    'kindle_smtp_host',
    'kindle_smtp_port',
    'kindle_smtp_user',
    'kindle_smtp_sender',
    'kindle_smtp_receiver',
    'kindle_smtp_ssl',
    'kindle_smtp_password_dpapi',
    'apple_annotations_path',
    'apple_library_path',
    # 豆瓣补全的「已知抓不到」名单：只对本机 IP/缓存有意义，别同步到其他设备。
    'summary_skip_ids',
    'rating_skip_ids',
    'cover_skip_ids',
    'page_skip_ids',
    'duration_skip_ids',
    'backfill_fail_counts',
    'backfill_cooldown_until',
)
# 恢复时会用本机值覆盖回去：这些一旦丢了两端都不好恢复，或纯属本机偏好。
PRESERVE_ON_RESTORE = (
    'douban_cookie', 'book_library_dir', 'cloud_sync_dir',
    'sync_mode', 'theme', 'report_theme', 'display_avatar',
    'kindle_preset', 'kindle_last_import_dir', 'kindle_auto_optimize_import', 'kindle_auto_send_missing',
    'kindle_smtp_host', 'kindle_smtp_port', 'kindle_smtp_user',
    'kindle_smtp_sender', 'kindle_smtp_receiver', 'kindle_smtp_ssl',
    'kindle_smtp_password_dpapi',
    'apple_annotations_path', 'apple_library_path',
    'summary_skip_ids', 'rating_skip_ids', 'cover_skip_ids',
    'page_skip_ids', 'duration_skip_ids', 'backfill_fail_counts',
    'backfill_cooldown_until',
)

SETTING_DIR = 'cloud_sync_dir'
SETTING_LAST_STATE = 'cloud_sync_last_state'
SETTING_LAST_TIME = 'cloud_sync_last_time'
SETTING_LAST_SNAPSHOT = 'cloud_sync_last_snapshot'
SETTING_AUTO_BACKUP = 'cloud_sync_auto_backup'
SETTING_AUTO_SYNC = 'cloud_sync_auto_sync'
# 快照里声明「ignored_subjects / purged_records 由写入方维护」的标记；
# 老快照没有这个键，恢复时按 iOS 旧版本保守处理。
SETTING_MARKS_VERSION = 'snapshot_marks_version'
MARKS_VERSION = '1'


class SyncError(Exception):
    """同步失败，消息可直接展示给用户。"""


def _now_text() -> str:
    return datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def detected_dirs() -> list[tuple[str, Path]]:
    """按优先级返回可用的同步根目录（iCloud > OneDrive > Dropbox）。"""
    found: list[tuple[str, Path]] = []
    override = os.environ.get('SHUYINGJILU_SYNC_DIR', '').strip()
    if override:
        found.append(('自定义目录', Path(override).expanduser()))

    home = Path.home()
    icloud_root = None
    if sys.platform == 'darwin':
        icloud_root = home / 'Library' / 'Mobile Documents' / 'com~apple~CloudDocs'
    elif os.name == 'nt':
        for name in ('iCloudDrive', 'iCloud Drive'):
            candidate = home / name
            if candidate.is_dir():
                icloud_root = candidate
                break
    if icloud_root and icloud_root.is_dir():
        found.append(('iCloud 云盘', icloud_root))

    for key in ('OneDrive', 'OneDriveConsumer'):
        value = os.environ.get(key, '').strip()
        if value:
            path = Path(value)
            if path.is_dir() and all(path != item for _, item in found):
                found.append(('OneDrive', path))
    for name, label in (('OneDrive', 'OneDrive'), ('Dropbox', 'Dropbox')):
        path = home / name
        if path.is_dir() and all(path != item for _, item in found):
            found.append((label, path))
    return found


def base_dir(db) -> Optional[Path]:
    manual = (db.get_setting(SETTING_DIR) or '').strip()
    if manual:
        return Path(manual).expanduser()
    candidates = detected_dirs()
    return candidates[0][1] if candidates else None


def _safe_mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _conflict_variants(folder: Optional[Path], filename: str) -> list[Path]:
    """查找目标文件及其云盘冲突副本（如 iCloud for Windows / OneDrive 的 name(1).json）。"""
    if folder is None or not folder.is_dir():
        return []
    stem, suffix = os.path.splitext(filename)
    pattern = re.compile(
        rf'^{re.escape(stem)}(?:\s*\(\d+\)|\s+\d+)?{re.escape(suffix)}$',
        re.IGNORECASE,
    )
    matches: list[Path] = []
    try:
        for path in folder.iterdir():
            if pattern.match(path.name) and path.is_file():
                matches.append(path)
    except OSError:
        return []
    # 原文件名优先，其余按修改时间从新到旧排列
    matches.sort(
        key=lambda p: (
            1 if p.name.lower() == filename.lower() else 0,
            _safe_mtime(p),
        ),
        reverse=True,
    )
    return matches


def _find_sidecar(snapshot_path: Path) -> Optional[Path]:
    """定位快照对应的 .ios.json 侧车文件（兼容云盘冲突副本 .ios(1).json）。"""
    exact = snapshot_path.with_name(snapshot_path.name + '.ios.json')
    if exact.is_file():
        return exact
    variants = _conflict_variants(snapshot_path.parent, snapshot_path.name + '.ios.json')
    return variants[0] if variants else None


def _has_snapshot_data(folder: Path) -> bool:
    """目录里是否已经有快照、清单或设备登记（兼容云盘冲突后缀）。"""
    if not folder.is_dir():
        return False
    if _conflict_variants(folder, MANIFEST_NAME) or _conflict_variants(folder, DEVICES_NAME):
        return True
    try:
        for path in folder.iterdir():
            if path.name.startswith(SNAPSHOT_PREFIX):
                return True
    except OSError:
        return False
    return False


def sync_folder(db, create: bool = False) -> Optional[Path]:
    """定位实际读写快照的目录。

    与 iOS 一致：用户选的就是「书影记录」文件夹时直接用它；否则在所选根目录下
    创建 `书影记录/`。早前版本会在「书影记录」里再套一层，已有数据时继续用那一层。
    """
    root = base_dir(db)
    if root is None:
        return None
    folder = root
    if root.name != SYNC_SUBDIR:
        folder = root / SYNC_SUBDIR
    elif not _has_snapshot_data(root) and _has_snapshot_data(root / SYNC_SUBDIR):
        folder = root / SYNC_SUBDIR
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def state_id(db_path: Optional[Path] = None, conn: Optional[sqlite3.Connection] = None) -> str:
    """数据库逻辑内容指纹：用于判断本地是否有未备份的改动。

    本机专属设置（Cookie、书库路径、同步簿记）不参与计算，否则每次写完
    同步状态都会把自己算成一次新改动。
    """
    own = conn is None
    if conn is None:
        conn = sqlite3.connect(str(db_path or DB_PATH))
    try:
        digest = hashlib.sha256()
        tables = [
            row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
            if row[0] not in LOCAL_ONLY_TABLES
        ]
        placeholders = ','.join('?' for _ in LOCAL_SETTING_KEYS)
        for table in tables:
            digest.update(table.encode('utf-8'))
            if table == 'settings':
                rows = conn.execute(
                    f'SELECT key, value FROM settings'
                    f' WHERE key NOT IN ({placeholders}) ORDER BY key',
                    LOCAL_SETTING_KEYS,
                ).fetchall()
            else:
                rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
            for row in rows:
                digest.update(repr(tuple(row)).encode('utf-8'))
        return digest.hexdigest()[:16]
    finally:
        if own:
            conn.close()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _counts(conn: sqlite3.Connection) -> dict[str, int]:
    result: dict[str, int] = {}
    for table in COUNT_TABLES:
        try:
            result[table] = int(conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0])
        except sqlite3.Error:
            result[table] = 0
    return result


def _summaries_count(conn: sqlite3.Connection) -> int:
    try:
        return int(conn.execute(
            "SELECT COUNT(*) FROM records WHERE COALESCE(deleted_at, '')=''"
            " AND TRIM(COALESCE(summary, ''))<>''"
        ).fetchone()[0])
    except sqlite3.Error:
        return 0


def _media_counts(conn: sqlite3.Connection) -> dict[str, int]:
    """记录按影视/书籍拆分，便于对比快照与本机的数据构成。"""
    result = {'movie': 0, 'book': 0}
    try:
        for media_type, value in conn.execute(
                "SELECT media_type, COUNT(*) FROM records GROUP BY media_type"):
            if media_type in result:
                result[media_type] = int(value or 0)
    except sqlite3.Error:
        pass
    return result


def _notes_count(conn: sqlite3.Connection) -> int:
    """可读笔记总数：Apple 有正文/笔记的标注 + Kindle 有正文的标注。"""
    total = 0
    try:
        total += int(conn.execute(
            "SELECT COUNT(*) FROM book_annotations"
            " WHERE deleted_at='' AND (selected_text<>'' OR note<>'')"
        ).fetchone()[0])
    except sqlite3.Error:
        pass
    try:
        total += int(conn.execute(
            "SELECT COUNT(*) FROM kindle_clippings WHERE content<>''"
        ).fetchone()[0])
    except sqlite3.Error:
        pass
    return total


def _records_updated(conn: sqlite3.Connection) -> str:
    try:
        return str(conn.execute(
            "SELECT COALESCE(MAX(updated_at), '') FROM records"
        ).fetchone()[0] or '')
    except sqlite3.Error:
        return ''


def load_manifest(folder: Path) -> Optional[dict]:
    """读取同步目录最新的 latest.json（兼容 iCloud for Windows 生成的 latest(1).json 等冲突副本）。"""
    candidates = _conflict_variants(folder, MANIFEST_NAME)
    best: Optional[dict] = None
    best_key: tuple = (-1, '', -1)
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not data.get('snapshot'):
            continue
        try:
            created_ts = int(data.get('created_ts') or 0)
        except (TypeError, ValueError):
            created_ts = 0
        key = (
            created_ts,
            str(data.get('created_at') or ''),
            1 if path.name == MANIFEST_NAME else 0,
        )
        if key > best_key:
            best = data
            best_key = key
    return best


def _write_manifest(folder: Path, manifest: dict) -> None:
    temp = folder / f'.{MANIFEST_NAME}.part'
    temp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temp, folder / MANIFEST_NAME)


def _snapshot_info(name: str) -> Optional[dict]:
    """从快照文件名解析时间与设备标记，格式不符时返回 None。"""
    match = SNAPSHOT_NAME_RE.match(name)
    if not match:
        return None
    stamp, tag = match.group(1), match.group(2)
    kind = match.group(3) or KIND_MANUAL  # 旧版快照没有类型标记，按手动备份处理
    try:
        created = datetime.strptime(stamp, '%Y%m%d_%H%M%S')
    except ValueError:
        return None
    # 同一秒内基础名可能被复用，用序号区分先后（基础名为 1）。
    seq = int(match.group(4) or 1)
    return {'snapshot': name, 'tag': tag, 'kind': kind,
            'created': created, 'seq': seq}


def _iter_snapshot_files(folder: Path):
    """遍历快照文件，同时识别 iCloud 尚未下载的占位文件，产出（真实文件名, 路径, 是否占位）。

    下载过程中可能同时存在真实文件与 `.icloud` 占位文件；同一份快照只产出一次，
    真实文件优先，避免列表出现重复项或清理时误删。
    """
    real: dict[str, Path] = {}
    stubs: dict[str, Path] = {}
    for path in folder.iterdir():
        name = path.name
        if name.startswith('.') and name.endswith(ICLOUD_STUB_SUFFIX):
            real_name = name[1:-len(ICLOUD_STUB_SUFFIX)] + SNAPSHOT_SUFFIX
            stubs[real_name] = path
        elif name.startswith(SNAPSHOT_PREFIX) and name.endswith(SNAPSHOT_SUFFIX):
            real[name] = path
    for name, path in real.items():
        yield name, path, False
    for name, path in stubs.items():
        if name not in real:
            yield name, path, True


def _prune_snapshots(folder: Path) -> None:
    """每台设备的自动/手动快照分别只保留最近几份，避免同步目录无限增长。"""
    groups: dict[tuple, list[tuple]] = {}
    for name, _path, _stub in _iter_snapshot_files(folder):
        info = _snapshot_info(name)
        if info:
            groups.setdefault((info['tag'], info['kind']), []).append(
                (info['created'], info['seq'], name))
    for (tag, kind), entries in groups.items():
        keep = SNAPSHOT_KEEP_AUTO if kind == KIND_AUTO else SNAPSHOT_KEEP_MANUAL
        # 按「时间 + 同秒序号」排序，避免基础名在清理后被复用导致误删最新的快照。
        entries.sort(reverse=True)
        for _created, _seq, name in entries[keep:]:
            # 快照本体、iOS 侧车文件（含云盘冲突副本 .ios(1).json）以及未下载占位一起清理。
            sidecars = _conflict_variants(folder, f'{name}.ios.json')
            for path in (folder / name, folder / f'{name}.ios.json', *sidecars):
                try:
                    path.unlink()
                except OSError:
                    pass
            try:
                (folder / f'.{name}.icloud').unlink()
            except OSError:
                pass


def _device_tag() -> str:
    name = platform.node() or 'device'
    return hashlib.sha1(name.encode('utf-8')).hexdigest()[:4]


def device_profile() -> dict:
    """当前设备的可读信息：名称、系统、架构。"""
    system = platform.system()
    if system == 'Darwin':
        label = 'macOS'
    elif system == 'Windows':
        label = 'Windows'
    elif system == 'Linux':
        label = 'Linux'
    else:
        label = system or '未知系统'
    return {
        'tag': _device_tag(),
        'name': platform.node() or '未知设备',
        'platform': label,
        'arch': platform.machine() or '',
    }


def _load_devices(folder: Optional[Path]) -> dict:
    """合并读取 devices.json 及其云盘冲突副本（如 devices(1).json），按 last_seen 保留最新设备信息。"""
    if folder is None:
        return {}
    merged: dict = {}
    for path in _conflict_variants(folder, DEVICES_NAME):
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for tag, info in data.items():
            if not isinstance(info, dict):
                continue
            existing = merged.get(tag)
            if not isinstance(existing, dict):
                merged[tag] = dict(info)
                continue
            new_seen = str(info.get('last_seen') or '')
            old_seen = str(existing.get('last_seen') or '')
            if new_seen > old_seen or (not existing.get('name') and info.get('name')):
                merged[tag] = dict(info)
    return merged


def _remember_device(folder: Path) -> None:
    """把本机名称/系统登记到 devices.json，供历史快照显示可读设备名。"""
    profile = device_profile()
    devices = _load_devices(folder)
    devices[profile['tag']] = {
        'name': profile['name'],
        'platform': profile['platform'],
        'arch': profile['arch'],
        'last_seen': _now_text(),
    }
    temp = folder / f'.{DEVICES_NAME}.part'
    try:
        temp.write_text(json.dumps(devices, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(temp, folder / DEVICES_NAME)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _sidecar_notes_count(path: Path) -> Optional[int]:
    """只取侧车里的笔记数量，避免为一个大 JSON（含封面 base64）做完整解析。"""
    pattern = re.compile(rb'"bookAnnotations"\s*:\s*(\d+)')
    try:
        size = path.stat().st_size
        with open(path, 'rb') as handle:
            handle.seek(max(0, size - 64 * 1024))
            tail = handle.read()
    except OSError:
        return None
    match = pattern.search(tail)
    if match is None:
        # 键不在尾部（旧格式/其他写入方）时再扫整个文件，但仍不解析 JSON。
        try:
            tail = path.read_bytes()
        except OSError:
            return None
        match = pattern.search(tail)
    if match is None:
        return None
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return None


def list_snapshots(folder: Optional[Path]) -> list[dict]:
    """列出同步目录里的全部快照，按时间从新到旧，供用户选择恢复哪一份。"""
    if folder is None or not folder.is_dir():
        return []
    manifest = load_manifest(folder)
    latest_name = (manifest or {}).get('snapshot', '')
    own_tag = _device_tag()
    devices = _load_devices(folder)
    items = []
    for name, path, stub in _iter_snapshot_files(folder):
        info = _snapshot_info(name)
        if not info:
            continue
        created_at = info['created'].strftime('%Y-%m-%d %H:%M:%S')
        device = '本机' if info['tag'] == own_tag else f'其他设备（{info["tag"]}）'
        known = devices.get(info['tag']) or {}
        if info['tag'] != own_tag and known.get('name'):
            device = str(known['name'])
        if manifest and name == latest_name:
            created_at = manifest.get('created_at') or created_at
            device = manifest.get('device') or device
        platform_label = ((manifest or {}).get('platform') if name == latest_name else '') \
            or known.get('platform') \
            or (device_profile()['platform'] if info['tag'] == own_tag else '')
        if platform_label:
            device = f'{device} · {platform_label}'
        size = 0
        counts: Optional[dict] = None
        records_updated = ''
        if not stub:
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            # 尝试读取快照内的数据统计，供恢复选择界面展示。
            try:
                conn = _open_snapshot(path)
                try:
                    counts = _counts(conn)
                    media = _media_counts(conn)
                    counts['records_movie'] = media['movie']
                    counts['records_book'] = media['book']
                    counts['summaries'] = _summaries_count(conn)
                    records_updated = _records_updated(conn)
                finally:
                    conn.close()
            except sqlite3.Error:
                counts = None
            sidecar = _find_sidecar(path)
            if counts is not None and sidecar is not None:
                notes = _sidecar_notes_count(sidecar)
                if notes is not None:
                    counts['book_annotations'] = notes
            if counts is not None and 'book_annotations' not in counts and manifest and name == latest_name:
                m_counts = manifest.get('counts') or {}
                if isinstance(m_counts, dict) and m_counts.get('book_annotations') is not None:
                    counts['book_annotations'] = int(m_counts['book_annotations'])
        items.append({
            'snapshot': name,
            'tag': info['tag'],
            'kind': info['kind'],
            'created_at': created_at,
            'created_ts': int(info['created'].timestamp()),
            'seq': info['seq'],
            'device': device,
            'is_mine': info['tag'] == own_tag,
            'is_latest': name == latest_name,
            'downloaded': not stub,
            'size': size,
            'counts': counts,
            'records_updated': records_updated,
            'app_version': (manifest or {}).get('app_version', '')
            if name == latest_name else '',
            'sha256': (manifest or {}).get('sha256', '') if name == latest_name else '',
        })
    items.sort(key=lambda item: (item['created_ts'], item['seq']), reverse=True)
    return items


def _snapshot_present(folder: Path, name: str) -> bool:
    """快照是否已经存在（本机文件或 iCloud 占位文件都算）。"""
    if not name:
        return False
    return ((folder / name).is_file()
            or (folder / f'.{name}.icloud').is_file())


def _unique_snapshot_name(folder: Path, kind: str = KIND_MANUAL) -> str:
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    tag = _device_tag()
    prefix = f'{SNAPSHOT_PREFIX}{stamp}_{tag}_{kind}'
    # 同一秒内不复用基础名：已有同秒快照时顺延序号，否则清理后重建会用回
    # `_auto.db`，按文件名排序时会被误认为最早的一份。
    max_seq = 0
    for name, _path, _stub in _iter_snapshot_files(folder):
        info = _snapshot_info(name)
        if not info or info['tag'] != tag or info['kind'] != kind:
            continue
        if info['snapshot'].startswith(prefix):
            max_seq = max(max_seq, info['seq'])
    index = max_seq + 1
    if index <= 1:
        return f'{prefix}{SNAPSHOT_SUFFIX}'
    return f'{prefix}_{index}{SNAPSHOT_SUFFIX}'


def _write_movie_meta(conn: sqlite3.Connection) -> None:
    """把本机缓存里的影片时长写进快照（数据库表 movie_meta 随快照跨设备同步）。"""
    try:
        import app.media_meta as media_meta
        entries = {entry['subject_id']: entry
                   for entry in media_meta.cached_movie_duration_entries()}
    except Exception:  # noqa: BLE001 - 元数据缓存异常不影响快照
        return
    # 缓存里没有、但记录简介能解析出片长的（如「片长: 122分钟」）也一并写进快照，
    # 这样即使没跑过豆瓣补全，换设备恢复后也不会再逐条重拉。
    try:
        rows = conn.execute(
            "SELECT subject_id, intro FROM records WHERE media_type='movie'"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    for row in rows:
        subject_id = str(row[0])
        if subject_id in entries:
            continue
        minutes = parse_duration(str(row[1] or ''))
        if minutes:
            entries[subject_id] = {'subject_id': subject_id,
                                   'duration_minutes': int(minutes),
                                   'duration_manual': False}
    if not entries:
        return
    try:
        conn.executemany(
            'INSERT INTO movie_meta'
            ' (subject_id, duration_minutes, duration_manual, updated_at)'
            ' VALUES (?, ?, ?, ?)'
            ' ON CONFLICT(subject_id) DO UPDATE SET'
            '   duration_minutes=CASE WHEN movie_meta.duration_manual=1'
            '     AND excluded.duration_manual=0 THEN movie_meta.duration_minutes'
            '     ELSE excluded.duration_minutes END,'
            '   duration_manual=CASE WHEN movie_meta.duration_manual=1'
            '     THEN 1 ELSE excluded.duration_manual END,'
            '   updated_at=excluded.updated_at',
            [(entry['subject_id'], entry['duration_minutes'],
              1 if entry['duration_manual'] else 0, _now_text())
             for entry in entries.values()],
        )
        conn.commit()
    except sqlite3.Error:
        pass


def _embed_ios_explore_sites(conn: sqlite3.Connection) -> None:
    """把桌面探索空间站点同时写成 iOS 可识别的 ios_explore_sites。"""
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key='explore_sites'"
        ).fetchone()
        if not row or not row[0]:
            return
        payload = explore.to_ios_payload(json.loads(row[0]))
        conn.execute(
            "INSERT INTO settings(key, value) VALUES('ios_explore_sites', ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (payload,),
        )
    except (sqlite3.Error, ValueError):
        pass


def _mark_marks_authoritative(conn: sqlite3.Connection) -> None:
    """标记这份快照完整维护换源忽略与彻底删除墓碑。

    桌面端与 iOS v1.3+ 都会把两张表写进快照；标记用于区分「表为空是用户
    真的清空了」和「老 iOS 快照根本不写这两张表」，避免恢复时误保留旧标记。
    """
    try:
        conn.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (SETTING_MARKS_VERSION, MARKS_VERSION),
        )
    except sqlite3.Error:
        pass


def _strip_snapshot_meta(db) -> None:
    """清除只属于快照的元数据，避免落到本机设置里。"""
    try:
        db.delete_setting(SETTING_MARKS_VERSION)
    except sqlite3.Error:
        pass


def _restore_ios_compatibility(db, snapshot_path: Path) -> None:
    """兼容 iOS 快照：回填探索空间站点，并从 sidecar 导入影片时长。"""
    try:
        conn = sqlite3.connect(str(db.path))
        try:
            if not conn.execute(
                    "SELECT 1 FROM settings WHERE key='explore_sites'").fetchone():
                row = conn.execute(
                    "SELECT value FROM settings WHERE key='ios_explore_sites'"
                ).fetchone()
                sites = explore.from_ios_payload(row[0]) if row and row[0] else []
                if sites:
                    state = {'version': 3, 'last_source': 'iOS 快照',
                             'pulled_at': '', 'sites': sites}
                    conn.execute(
                        "INSERT INTO settings(key, value) VALUES('explore_sites', ?)"
                        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (json.dumps(state, ensure_ascii=False),),
                    )
                    conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        pass

    sidecar = _find_sidecar(snapshot_path)
    if sidecar is None:
        return
    try:
        data = json.loads(sidecar.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    durations = []
    covers = []
    pages = []
    for record in data.get('records') or []:
        if not isinstance(record, dict):
            continue
        media_type = record.get('mediaType')
        subject_id = record.get('subjectID')
        if media_type not in ('movie', 'book') or not subject_id:
            continue
        subject_id = str(subject_id)
        minutes = record.get('durationMinutes')
        if media_type == 'movie' and minutes:
            durations.append((subject_id, minutes))
        cover_url = str(record.get('coverURL') or '').strip()
        if cover_url:
            covers.append((media_type, subject_id, cover_url))
        page_count = record.get('pages')
        if media_type == 'book' and page_count:
            pages.append((subject_id, int(page_count)))
    if durations:
        import_movie_durations(durations)
    if covers:
        _apply_sidecar_cover_urls(db, covers)
    if pages:
        _apply_sidecar_pages(db, pages)


def _apply_sidecar_cover_urls(db, covers) -> int:
    """iOS 快照的 records.cover_url 为空，但侧车带原始封面地址：补回库里。

    有地址之后补全逻辑就能直接下载封面，不必再逐条解析豆瓣详情页。
    """
    updated = 0
    try:
        conn = sqlite3.connect(str(db.path))
        try:
            for media_type, subject_id, cover_url in covers:
                cursor = conn.execute(
                    "UPDATE records SET cover_url=? WHERE media_type=? AND subject_id=?"
                    " AND cover_url=''",
                    (cover_url, media_type, subject_id),
                )
                updated += int(cursor.rowcount or 0)
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return 0
    return updated


def _apply_sidecar_pages(db, pages) -> int:
    """老 iOS 快照的 book_meta 可能为空；侧车里有页数时补一条非手动值。"""
    updated = 0
    try:
        conn = sqlite3.connect(str(db.path))
        try:
            for subject_id, page_count in pages:
                row = conn.execute(
                    'SELECT pages, pages_manual FROM book_meta WHERE subject_id=?',
                    (str(subject_id),),
                ).fetchone()
                if row and (int(row[0] or 0) > 0 or row[1]):
                    continue
                conn.execute(
                    'INSERT INTO book_meta(subject_id, pages, pages_manual, updated_at)'
                    ' VALUES (?, ?, 0, ?)'
                    ' ON CONFLICT(subject_id) DO UPDATE SET'
                    ' pages=CASE WHEN book_meta.pages_manual=1 THEN book_meta.pages'
                    '   ELSE excluded.pages END',
                    (str(subject_id), int(page_count), _now_text()),
                )
                updated += 1
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return 0
    if updated:
        sync_book_pages(db)
    return updated


def _collect_sidecar(conn: sqlite3.Connection) -> dict:
    """收集 iOS 侧车需要的数据：影视时长、书籍页数、自定义封面。"""
    pages = {str(row[0]): int(row[1] or 0)
             for row in conn.execute('SELECT subject_id, pages FROM book_meta')}
    entries = []
    try:
        rows = conn.execute(
            "SELECT media_type, subject_id, status, cover_path, cover_url"
            " FROM records WHERE deleted_at='' ORDER BY id"
        ).fetchall()
    except sqlite3.Error:
        rows = []
    for record in rows:
        media_type, subject_id, status, cover_path, cover_url = record
        media_type = str(media_type)
        subject_id = str(subject_id)
        cover_path = cover_path or ''
        cover_url = cover_url or ''
        entry = {
            'mediaType': media_type,
            'subjectID': subject_id,
            'status': status or 'done',
        }
        if media_type == 'movie':
            minutes = movie_duration(subject_id)
            if minutes:
                entry['durationMinutes'] = int(minutes)
        elif pages.get(subject_id):
            entry['pages'] = pages[subject_id]
        if cover_url:
            entry['coverURL'] = cover_url
        if is_custom_cover(media_type, subject_id, cover_path):
            data = read_cover_base64(media_type, subject_id, cover_path)
            if data:
                entry['coverSource'] = 'link'
                entry['coverData'] = data
        elif cover_url:
            entry['coverSource'] = 'douban'
        entries.append(entry)
    return {'version': 1, 'records': entries,
            'doulistItems': _collect_sidecar_doulist_items(conn)}


# iOS 侧车用「2001-01-01 UTC 起的秒数」表示时间（Swift Date 默认编码）。
SIDECAR_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)


UUID_RE = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}'
                      r'-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')


def _is_local_doulist_id(douban_id: str) -> bool:
    """iOS 把 `ios-local-<UUID>`、裸 UUID 和空值都当成「本地豆列」。"""
    value = (douban_id or '').strip()
    return (not value) or value.startswith('ios-local-') or bool(UUID_RE.match(value))


def _sidecar_list_key(media_type: str, douban_id: str, title: str) -> str:
    """与 iOS `sidecarListKey` 保持一致：真实豆瓣 ID 用 `douban:`，本地豆列按类型+标题。"""
    if not _is_local_doulist_id(douban_id):
        return f'douban:{(douban_id or "").strip()}'
    normalized = ' '.join((title or '').split())
    return f'local:{media_type}:{normalized}'


def _to_sidecar_date(text: str) -> Optional[float]:
    try:
        moment = datetime.strptime((text or '').strip(), '%Y-%m-%d %H:%M:%S')
    except ValueError:
        return None
    return (moment.astimezone() - SIDECAR_EPOCH).total_seconds()


def _from_sidecar_date(value) -> str:
    """iOS 当前用 Swift Date 默认编码（2001 起秒数）；也兼容文档里的 ISO 字符串。"""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ''
        try:
            moment = datetime.fromisoformat(text.replace('Z', '+00:00'))
        except ValueError:
            return ''
        return moment.astimezone().strftime('%Y-%m-%d %H:%M:%S')
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return ''
    return (SIDECAR_EPOCH + timedelta(seconds=seconds)).astimezone().strftime('%Y-%m-%d %H:%M:%S')


def _collect_sidecar_doulist_items(conn: sqlite3.Connection) -> list[dict]:
    """豆列条目的展示字段不在桌面 schema 里时也能跨端保留（与 iOS 侧车同名）。"""
    keys = {}
    for row in conn.execute('SELECT id, media_type, douban_id, title FROM doulists'):
        keys[int(row[0])] = _sidecar_list_key(str(row[1]), str(row[2] or ''), str(row[3] or ''))
    if not keys:
        return []
    items = []
    for row in conn.execute(
        'SELECT doulist_id, media_type, subject_id, duration_minutes, pages,'
        ' word_count, year, release_date, rating, comment, intro, create_time'
        ' FROM doulist_items ORDER BY doulist_id, position, id'
    ):
        list_key = keys.get(int(row[0]))
        if not list_key:
            continue
        entry = {'listKey': list_key, 'mediaType': str(row[1]),
                 'subjectID': str(row[2])}
        for index, name in ((3, 'durationMinutes'), (4, 'pages'), (5, 'wordCount')):
            value = int(row[index] or 0)
            if value:
                entry[name] = value
        for index, name in ((6, 'year'), (7, 'releaseDate')):
            value = str(row[index] or '').strip()
            if value:
                entry[name] = value
        rating = int(row[8] or 0)
        if rating:
            entry['rating'] = rating
        for index, name in ((9, 'comment'), (10, 'intro')):
            value = str(row[index] or '')
            if value:
                entry[name] = value
        created = _to_sidecar_date(str(row[11] or ''))
        if created:
            entry['createdAt'] = created
        items.append(entry)
    return items


def _write_sidecar(snapshot_path: Path, payload: dict) -> None:
    sidecar = snapshot_path.with_name(snapshot_path.name + '.ios.json')
    temp = sidecar.with_name(f'.{sidecar.name}.part')
    try:
        temp.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        os.replace(temp, sidecar)
    except OSError:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass


def _apply_sidecar_covers(db, snapshot_path: Path) -> int:
    """用 sidecar 里的自定义封面覆盖本地封面文件与记录路径。"""
    sidecar = _find_sidecar(snapshot_path)
    if sidecar is None:
        return 0
    try:
        data = json.loads(sidecar.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 0
    covers = {}
    for record in data.get('records') or []:
        if not isinstance(record, dict) or record.get('coverSource') != 'link':
            continue
        media_type = record.get('mediaType')
        subject_id = record.get('subjectID')
        payload = record.get('coverData')
        if media_type not in ('movie', 'book') or not subject_id or not payload:
            continue
        path = save_cover_base64(media_type, subject_id, payload)
        if path:
            covers[(media_type, str(subject_id))] = path
    if not covers:
        return 0
    try:
        conn = sqlite3.connect(str(db.path))
        try:
            for (media_type, subject_id), path in covers.items():
                conn.execute(
                    "UPDATE records SET cover_path=? WHERE media_type=? AND subject_id=?",
                    (path, media_type, subject_id))
                conn.execute(
                    "UPDATE doulist_items SET cover_path=? WHERE media_type=? AND subject_id=?",
                    (path, media_type, subject_id))
                conn.execute(
                    "UPDATE plan_items SET cover_path=? WHERE media_type=? AND subject_id=?",
                    (path, media_type, subject_id))
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return 0
    return len(covers)


COVER_TABLES = ('records', 'doulist_items', 'plan_items')


def _cover_file_ok(path_text: str) -> bool:
    text = (path_text or '').strip()
    if not text:
        return False
    path = Path(text)
    if not path.is_absolute():
        path = ROOT / path
    try:
        return path.is_file() and path.stat().st_size > 500
    except OSError:
        return False


def _merge_local_covers(db, local_backup: Path) -> int:
    """快照不带本机封面缓存；恢复后把本机原有的封面路径/URL 补回仍为空的条目。

    iOS 快照里 `cover_path` / `cover_url` 都是空值，直接整库覆盖会让本机已经下载好
    的豆瓣封面和自定义封面「消失」，直到重新补全。这里从恢复前的本机备份里回填：
    - 封面 URL 为空时补 URL（供后续补全下载用）；
    - 封面路径为空或文件已不存在时，用本机仍存在的旧路径。
    """
    old: dict[tuple[str, str, str], tuple[str, str]] = {}
    try:
        source = sqlite3.connect(str(local_backup))
        try:
            source.row_factory = sqlite3.Row
            for table in COVER_TABLES:
                try:
                    rows = source.execute(
                        f'SELECT media_type, subject_id, cover_url, cover_path FROM {table}'
                    ).fetchall()
                except sqlite3.Error:
                    continue
                for row in rows:
                    key = (table, str(row['media_type']), str(row['subject_id']))
                    old.setdefault(key, (row['cover_url'] or '', row['cover_path'] or ''))
        finally:
            source.close()
    except sqlite3.Error:
        return 0
    if not old:
        return 0

    updated = 0
    try:
        conn = sqlite3.connect(str(db.path))
        try:
            conn.row_factory = sqlite3.Row
            for table in COVER_TABLES:
                try:
                    rows = conn.execute(
                        f'SELECT id, media_type, subject_id, cover_url, cover_path FROM {table}'
                    ).fetchall()
                except sqlite3.Error:
                    continue
                for row in rows:
                    key = (table, str(row['media_type']), str(row['subject_id']))
                    old_url, old_path = old.get(key, ('', ''))
                    if not old_url and not old_path:
                        continue
                    new_url = row['cover_url'] or ''
                    new_path = row['cover_path'] or ''
                    changed = False
                    if not new_url and old_url:
                        new_url = old_url
                        changed = True
                    if not _cover_file_ok(new_path) and _cover_file_ok(old_path):
                        new_path = old_path
                        changed = True
                    if not _cover_file_ok(new_path):
                        # 最后兜底：本机缓存目录里已有标准命名的豆瓣封面。
                        fallback = COVERS_DIR / f"{row['media_type']}_{row['subject_id']}.jpg"
                        if _cover_file_ok(str(fallback)):
                            try:
                                new_path = str(fallback.relative_to(ROOT))
                            except ValueError:
                                new_path = str(fallback)
                            changed = True
                    if not changed:
                        continue
                    conn.execute(
                        f'UPDATE {table} SET cover_url=?, cover_path=? WHERE id=?',
                        (new_url, new_path, row['id']),
                    )
                    updated += 1
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return 0
    return updated


def _snapshot_marks_authoritative(conn: sqlite3.Connection) -> bool:
    """快照是否声明自己完整维护 ignored_subjects / purged_records。"""
    try:
        row = conn.execute(
            'SELECT value FROM settings WHERE key=?', (SETTING_MARKS_VERSION,)
        ).fetchone()
    except sqlite3.Error:
        return False
    return bool(row and str(row[0]).strip() == MARKS_VERSION)


SIDECAR_ITEM_FIELDS = (
    ('durationMinutes', 'duration_minutes', int),
    ('pages', 'pages', int),
    ('wordCount', 'word_count', int),
    ('year', 'year', str),
    ('releaseDate', 'release_date', str),
    ('rating', 'rating', int),
    ('comment', 'comment', str),
    ('intro', 'intro', str),
)


def _apply_sidecar_doulist_items(db, snapshot_path: Path) -> int:
    """把 iOS 侧车里的豆列条目展示字段写回本机（桌面 schema 不全都有这些列）。"""
    sidecar = _find_sidecar(snapshot_path)
    if sidecar is None:
        return 0
    try:
        data = json.loads(sidecar.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 0
    items = data.get('doulistItems')
    if not isinstance(items, list) or not items:
        return 0
    updated = 0
    try:
        conn = sqlite3.connect(str(db.path))
        try:
            keys = {}
            for row in conn.execute('SELECT id, media_type, douban_id, title FROM doulists'):
                raw_id = str(row[2] or '')
                canonical = _sidecar_list_key(str(row[1]), raw_id, str(row[3] or ''))
                keys[canonical] = int(row[0])
                # 兼容早期桌面端写出的 `douban:ios-local-…` / `douban:<UUID>` 写法。
                legacy = f'douban:{raw_id.strip()}'
                if raw_id.strip() and legacy != canonical:
                    keys.setdefault(legacy, int(row[0]))
            for item in items:
                if not isinstance(item, dict):
                    continue
                doulist_id = keys.get(str(item.get('listKey') or ''))
                media_type = str(item.get('mediaType') or '')
                subject_id = str(item.get('subjectID') or '')
                if not doulist_id or not media_type or not subject_id:
                    continue
                assignments, values = [], []
                for source, column, cast in SIDECAR_ITEM_FIELDS:
                    if item.get(source) is None:
                        continue
                    try:
                        values.append(cast(item[source]))
                    except (TypeError, ValueError):
                        continue
                    assignments.append(f'{column}=?')
                if item.get('createdAt') is not None:
                    created = _from_sidecar_date(item.get('createdAt'))
                    if created:
                        assignments.append('create_time=?')
                        values.append(created)
                if not assignments:
                    continue
                cursor = conn.execute(
                    f'UPDATE doulist_items SET {", ".join(assignments)}'
                    ' WHERE doulist_id=? AND media_type=? AND subject_id=?',
                    (*values, doulist_id, media_type, subject_id),
                )
                updated += int(cursor.rowcount or 0)
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return 0
    return updated


PLAN_SIDECAR_FIELDS = (
    ('releaseDate', 'release_date'),
    ('note', 'note'),
    ('source', 'source'),
    ('sourceID', 'source_id'),
)


def _apply_sidecar_plan_items(db, snapshot_path: Path) -> int:
    """把 iOS 侧车里的计划条目字段补回本机（仅填空，不覆盖已有值）。

    `statsText` 是 iOS 的展示文本，不写进 `plan_items.note`（note 只存用户备注）。
    """
    sidecar = _find_sidecar(snapshot_path)
    if sidecar is None:
        return 0
    try:
        data = json.loads(sidecar.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return 0
    items = data.get('planItems')
    if not isinstance(items, list) or not items:
        return 0

    def norm(title: str) -> str:
        return ' '.join(str(title or '').split()).strip()

    updated = 0
    try:
        conn = sqlite3.connect(str(db.path))
        try:
            folders = {}
            for row in conn.execute('SELECT id, media_type, title FROM plan_folders'):
                folders[(str(row[1]), norm(row[2]))] = int(row[0])
            for item in items:
                if not isinstance(item, dict):
                    continue
                key = str(item.get('folderKey') or '')
                parts = key.split(':', 2)
                if len(parts) == 3 and parts[0] == 'local':
                    media_type, title = parts[1], norm(parts[2])
                else:
                    media_type, title = str(item.get('mediaType') or ''), ''
                folder_id = folders.get((media_type, title))
                subject_id = str(item.get('subjectID') or '')
                if folder_id is None or not subject_id:
                    continue
                row = conn.execute(
                    'SELECT id, status, ' + ', '.join(col for _, col in PLAN_SIDECAR_FIELDS)
                    + ' FROM plan_items WHERE folder_id=? AND media_type=? AND subject_id=?',
                    (folder_id, media_type, subject_id),
                ).fetchone()
                if row is None:
                    continue
                assignments, values = [], []
                for index, (source, column) in enumerate(PLAN_SIDECAR_FIELDS, start=2):
                    value = item.get(source)
                    if value is None or str(row[index] or '').strip():
                        continue
                    assignments.append(f'{column}=?')
                    values.append(str(value))
                if item.get('isRead') is False and str(row[1] or '') == 'done':
                    assignments.append("status='wish'")
                if not assignments:
                    continue
                cursor = conn.execute(
                    f'UPDATE plan_items SET {", ".join(assignments)} WHERE id=?',
                    (*values, int(row[0])),
                )
                updated += int(cursor.rowcount or 0)
            conn.commit()
        finally:
            conn.close()
    except sqlite3.Error:
        return 0
    return updated


def _preserve_ios_markers(db, snapshot_path: Path, local_backup: Path) -> None:
    """老 iOS 快照不维护 ignored_subjects / purged_records。

    这类快照里两张表为空，并不代表用户主动清空了标记；恢复时保留本机原有的
    换源忽略与彻底删除墓碑，避免豆瓣同步把旧条目/已删条目重新加回来。

    带 `snapshot_marks_version` 标记的快照（桌面端与 iOS v1.3+）写全了两张表，
    空表就是真的清空，按快照覆盖即可。
    """
    try:
        conn = sqlite3.connect(str(db.path))
        try:
            if _snapshot_marks_authoritative(conn):
                return
            ios_like = _find_sidecar(snapshot_path) is not None
            if not ios_like:
                row = conn.execute(
                    "SELECT 1 FROM settings WHERE key='ios_explore_sites'").fetchone()
                ios_like = bool(row)
            if not ios_like:
                return
            counts = [conn.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                      for table in ('ignored_subjects', 'purged_records')]
            if any(counts):
                return
            conn.execute('ATTACH DATABASE ? AS olddb', (str(local_backup),))
            try:
                conn.execute(
                    'INSERT OR IGNORE INTO ignored_subjects'
                    ' SELECT media_type, subject_id, created_at FROM olddb.ignored_subjects')
                conn.execute(
                    'INSERT OR IGNORE INTO purged_records'
                    ' SELECT media_type, subject_id, status, title, purged_at'
                    ' FROM olddb.purged_records')
                conn.commit()
            finally:
                try:
                    conn.execute('DETACH DATABASE olddb')
                except sqlite3.Error:
                    pass
        finally:
            conn.close()
    except sqlite3.Error:
        pass


def create_snapshot(db, force: bool = False, kind: str = KIND_MANUAL) -> dict:
    """把当前数据库写成一致性快照。内容没变且已有快照时直接跳过。

    kind 区分「自动备份」（auto）与用户点击生成的手动备份（manual），
    两者各自计数、各自保留，互不覆盖。
    """
    kind = kind if kind in (KIND_AUTO, KIND_MANUAL) else KIND_MANUAL
    folder = sync_folder(db, create=True)
    if folder is None:
        raise SyncError('没有可用的同步目录，请先在设置中开启 iCloud 云盘或选择目录。')

    # 先导出本机 notes：必要时会从本机旧文件补回丢失的笔记，这样后面统计
    # 的笔记数量与清单/侧车保持一致，也不会在生成快照后才发现笔记变了。
    notes = 0
    notes_changed = False
    notes_error = ''
    try:
        from app import note_sync
        notes_info = note_sync.export_local_notes(db, folder)
        notes = int(notes_info.get('count', 0))
        notes_changed = bool(notes_info.get('changed'))
    except Exception as exc:
        notes_error = str(exc)

    current_state = state_id(db.path)
    if not force and db.get_setting(SETTING_LAST_STATE) == current_state:
        latest = load_manifest(folder)
        # 最新快照被 iCloud 驱逐、只剩占位文件时也算已备份：这里若重做一份会把
        # 清单指向本机旧数据，其他设备下次同步就会把这份旧的当成「最新」。
        if latest and _snapshot_present(folder, latest.get('snapshot') or ''):
            # 最新快照不一定来自本机：不能拿本机可能较旧的库覆盖其他设备的
            # 新快照，否则对方下次自动恢复会退回到旧数据。
            own_snapshot = str(latest.get('tag') or '') == _device_tag()
            if not notes_changed:
                current_counts = latest.get('counts') if latest else {}
                old_notes = current_counts.get('book_annotations') if isinstance(current_counts, dict) else None
                if own_snapshot and notes_error == '' and latest and old_notes != notes:
                    try:
                        counts = latest.get('counts')
                        if not isinstance(counts, dict):
                            counts = {}
                            latest['counts'] = counts
                        counts['book_annotations'] = notes
                        _write_manifest(folder, latest)
                        snapshot_name = str(latest.get('snapshot') or '')
                        sidecar = _find_sidecar(folder / snapshot_name) if snapshot_name else None
                        if snapshot_name and sidecar is not None:
                            data = json.loads(sidecar.read_text(encoding='utf-8'))
                            if isinstance(data, dict):
                                data['bookAnnotations'] = notes
                                _write_sidecar(folder / snapshot_name, data)
                    except (OSError, ValueError, TypeError):
                        pass
                return {
                    'skipped': True,
                    'folder': str(folder),
                    'snapshot': latest.get('snapshot', ''),
                    'created_at': latest.get('created_at', ''),
                    'counts': latest.get('counts', {}),
                    'notes': notes,
                    'notes_changed': notes_changed,
                    'notes_error': notes_error,
                }
            if not own_snapshot:
                # 只有笔记变了、且云端最新快照来自其他设备：本机数据没有变化，
                # 只同步 notes 文件即可，不生成会覆盖别人快照的旧库备份。
                return {
                    'skipped': True,
                    'folder': str(folder),
                    'snapshot': latest.get('snapshot', ''),
                    'created_at': latest.get('created_at', ''),
                    'counts': latest.get('counts', {}),
                    'notes': notes,
                    'notes_changed': notes_changed,
                    'notes_error': notes_error,
                }
            # 笔记内容有变化且最新快照是本机的：生成一份本机快照，
            # 让「最新快照」也带着这次的笔记时间，避免用户误以为没有备份。

    name = _unique_snapshot_name(folder, kind)
    final = folder / name
    temp = folder / f'.{name}.part'
    source = sqlite3.connect(str(db.path))
    target = sqlite3.connect(str(temp))
    try:
        source.backup(target)
        placeholders = ','.join('?' for _ in LOCAL_SETTING_KEYS)
        target.execute(
            f'DELETE FROM settings WHERE key IN ({placeholders})', LOCAL_SETTING_KEYS
        )
        for table in LOCAL_ONLY_TABLES:
            try:
                target.execute(f'DELETE FROM "{table}"')
            except sqlite3.Error:
                pass
        _embed_ios_explore_sites(target)
        _mark_marks_authoritative(target)
        _write_movie_meta(target)
        target.commit()
        counts = _counts(target)
        media = _media_counts(target)
        counts['records_movie'] = media['movie']
        counts['records_book'] = media['book']
        counts['book_annotations'] = _notes_count(source)
        counts['summaries'] = _summaries_count(target)
        last_updated = _records_updated(target)
        sidecar = _collect_sidecar(target)
        sidecar['bookAnnotations'] = counts.get('book_annotations', 0)
    finally:
        target.close()
        source.close()

    try:
        sha256 = _sha256_file(temp)
        os.replace(temp, final)
        _write_sidecar(final, sidecar)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        raise SyncError(f'写入快照失败：{exc}') from exc

    profile = device_profile()
    manifest = {
        'snapshot': name,
        'created_at': _now_text(),
        'tag': profile['tag'],
        'platform': profile['platform'],
        'arch': profile['arch'],
        'created_ts': int(time.time()),
        'device': platform.node() or '未知设备',
        'app_version': APP_VERSION,
        'sha256': sha256,
        'size': final.stat().st_size,
        'counts': counts,
        'records_updated': last_updated,
        'kind': kind,
    }
    _write_manifest(folder, manifest)
    _remember_device(folder)
    _prune_snapshots(folder)

    db.set_setting(SETTING_LAST_STATE, current_state)
    db.set_setting(SETTING_LAST_TIME, manifest['created_at'])
    db.set_setting(SETTING_LAST_SNAPSHOT, name)
    return {
        'skipped': False, 'folder': str(folder), **manifest,
        'notes': notes, 'notes_changed': notes_changed,
        'notes_error': notes_error,
    }


def check_sync(db) -> dict:
    """检查同步目录与本地状态，供设置页判断是否可备份/恢复。"""
    folder = sync_folder(db)
    local_state = state_id(db.path)
    last_state = db.get_setting(SETTING_LAST_STATE)
    result = {
        'folder': str(folder) if folder else '',
        'configured': bool((db.get_setting(SETTING_DIR) or '').strip()),
        'manifest': None,
        'local_state': local_state,
        'dirty': local_state != (last_state or ''),
        'new': False,
        'missing': False,
    }
    if folder is None or not folder.is_dir():
        return result
    manifest = load_manifest(folder)
    result['manifest'] = manifest
    if not manifest:
        return result
    result['missing'] = not (folder / manifest['snapshot']).is_file()
    result['new'] = manifest.get('snapshot') != db.get_setting(SETTING_LAST_SNAPSHOT)
    return result


def _open_snapshot(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f'{path.resolve().as_uri()}?mode=ro', uri=True)


def validate_snapshot(path: Path) -> dict:
    if not path.is_file():
        if (path.parent / f'.{path.name}.icloud').is_file():
            raise SyncError('这份快照还没有下载到本机，请稍候或先在同步目录中打开一次再恢复。')
        raise SyncError('快照文件不存在，可能还在同步中，请稍后再试。')
    try:
        conn = _open_snapshot(path)
    except sqlite3.Error as exc:
        raise SyncError(f'无法读取快照：{exc}') from exc
    try:
        try:
            status = conn.execute('PRAGMA integrity_check').fetchone()[0]
        except sqlite3.Error as exc:
            raise SyncError(f'快照校验失败：{exc}') from exc
        if status != 'ok':
            raise SyncError('快照文件已损坏，无法恢复。')
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        if not {'records', 'settings', 'doulists', 'plan_folders'} <= tables:
            raise SyncError('不是书影记录数据库快照。')
        return {'counts': _counts(conn), 'records_updated': _records_updated(conn)}
    finally:
        conn.close()


def _backup_local_before_restore(db) -> Path:
    backups = Path(db.path).parent / 'backups'
    backups.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    target = backups / f'douban_trace_before_restore_{stamp}.db'
    index = 2
    while target.exists():
        target = backups / f'douban_trace_before_restore_{stamp}_{index}.db'
        index += 1
    source = sqlite3.connect(str(db.path))
    dest = sqlite3.connect(str(target))
    try:
        source.backup(dest)
    finally:
        dest.close()
        source.close()
    old = sorted(backups.glob('douban_trace_before_restore_*.db'),
                 key=lambda path: path.name, reverse=True)
    for path in old[LOCAL_BACKUP_KEEP:]:
        try:
            path.unlink()
        except OSError:
            pass
    return target


def _restore_local_only_tables(db, backup_path: Path) -> None:
    source = sqlite3.connect(str(backup_path))
    dest = sqlite3.connect(str(db.path))
    try:
        for table in LOCAL_ONLY_TABLES:
            try:
                cursor = source.execute(f'SELECT * FROM "{table}"')
                columns = [item[0] for item in cursor.description or []]
                rows = cursor.fetchall()
            except sqlite3.Error:
                continue
            if not columns:
                continue
            placeholders = ','.join('?' for _ in columns)
            dest.execute(f'DELETE FROM "{table}"')
            if rows:
                dest.executemany(
                    f'INSERT INTO "{table}" ({",".join(columns)}) VALUES ({placeholders})',
                    rows,
                )
        dest.commit()
    finally:
        dest.close()
        source.close()


def _capture_intro_rating(db) -> dict:
    """恢复前抓一份本机简介/豆瓣评分，供 iOS 空快照回填时使用（协议 v1.7+）。"""
    data = {'records': {}, 'doulist_items': {}, 'plan_items': {},
            'movie_ratings': {}, 'book_ratings': {}}
    try:
        conn = sqlite3.connect(str(db.path))
    except sqlite3.Error:
        return data
    try:
        for table in ('records', 'doulist_items', 'plan_items'):
            where = "WHERE TRIM(summary)<>''"
            if table != 'doulist_items':
                where += " AND deleted_at=''"
            try:
                rows = conn.execute(
                    f'SELECT media_type, subject_id, summary FROM {table} {where}'
                ).fetchall()
            except sqlite3.Error:
                continue
            bucket = data[table]
            for media_type, subject_id, summary in rows:
                key = (str(media_type), str(subject_id))
                text = str(summary or '').strip()
                if text and len(text) > len(bucket.get(key, '')):
                    bucket[key] = text
        for table, key_name in (('movie_meta', 'movie_ratings'),
                                ('book_meta', 'book_ratings')):
            try:
                rows = conn.execute(
                    f'SELECT subject_id, community_rating FROM {table}'
                    ' WHERE community_rating>0'
                ).fetchall()
            except sqlite3.Error:
                continue
            data[key_name] = {str(subject_id): float(value or 0)
                              for subject_id, value in rows if float(value or 0) > 0}
    finally:
        conn.close()
    return data


def _restore_intro_rating(db, data: dict) -> int:
    """把恢复前本机的简介/评分补回快照中的空值（iOS 快照不写这两项）。"""
    if not data:
        return 0
    filled = 0
    try:
        conn = sqlite3.connect(str(db.path))
    except sqlite3.Error:
        return 0
    try:
        for table in ('records', 'doulist_items', 'plan_items'):
            for (media_type, subject_id), summary in data.get(table, {}).items():
                try:
                    cursor = conn.execute(
                        f"UPDATE {table} SET summary=? WHERE media_type=? AND subject_id=?"
                        " AND TRIM(summary)=''",
                        (summary, media_type, subject_id),
                    )
                    filled += cursor.rowcount
                except sqlite3.Error:
                    continue
        for table, key_name in (('movie_meta', 'movie_ratings'),
                                ('book_meta', 'book_ratings')):
            for subject_id, value in data.get(key_name, {}).items():
                conn.execute(
                    f'INSERT INTO {table}(subject_id, community_rating) VALUES (?, ?)'
                    ' ON CONFLICT(subject_id) DO UPDATE SET community_rating=excluded.community_rating'
                    ' WHERE community_rating=0',
                    (subject_id, value),
                )
        conn.commit()
    finally:
        conn.close()
    return filled


def restore_snapshot(db, manifest: Optional[dict] = None) -> dict:
    """用同步目录中的快照覆盖本地数据库；覆盖前自动备份本地库。"""
    folder = sync_folder(db)
    if folder is None or not folder.is_dir():
        raise SyncError('没有可用的同步目录。')
    manifest = manifest or load_manifest(folder)
    if not manifest:
        raise SyncError('同步目录里还没有备份。')
    path = folder / manifest['snapshot']
    info = validate_snapshot(path)
    expected = manifest.get('sha256')
    if expected and _sha256_file(path) != expected:
        raise SyncError('快照校验失败，可能还在同步中，请稍后再试。')

    preserved = {key: db.get_setting(key) for key in PRESERVE_ON_RESTORE}
    # iOS v1.7+ 快照可能不带简介/豆瓣评分（回写时空值也会覆盖），先记下本机值。
    local_intro_rating = _capture_intro_rating(db)
    local_backup = _backup_local_before_restore(db)

    source = sqlite3.connect(str(path))
    dest = sqlite3.connect(str(db.path))
    try:
        source.backup(dest)
    finally:
        dest.close()
        source.close()

    db._init_schema()
    _restore_intro_rating(db, local_intro_rating)
    db.reconcile_summaries()
    _restore_local_only_tables(db, local_backup)
    for key, value in preserved.items():
        if value:
            db.set_setting(key, value)
    # 旧快照可能尚未过滤 Apple Books 的绝对路径；本机没有值时不要接收其他设备的路径。
    for key in ('apple_annotations_path', 'apple_library_path'):
        if not preserved.get(key):
            db.delete_setting(key)
    sync_book_pages(db, force=True)
    sync_movie_durations(db, force=True)
    sync_community_ratings(db, force=True)
    _restore_ios_compatibility(db, path)
    persist_movie_durations(db)
    _apply_sidecar_covers(db, path)
    _apply_sidecar_doulist_items(db, path)
    _apply_sidecar_plan_items(db, path)
    # 侧车里的豆列条目可能自带时长/页数，先补进本机元数据，减少后续联网补全。
    seed_from_doulist_items(db)
    _merge_local_covers(db, local_backup)
    db.fill_item_covers_from_records()
    _preserve_ios_markers(db, path, local_backup)
    _strip_snapshot_meta(db)
    notes = 0
    notes_error = ''
    try:
        from app import note_sync
    except Exception as exc:  # 导入失败时仍要完成主数据恢复
        note_sync = None
        notes_error = str(exc)
    if note_sync is not None:
        # sync_notes 会先读完所有设备文件再写本机文件：不能先导出本机文件，
        # 否则重装/换库后会拿空文件覆盖同设备之前的 notes。
        try:
            notes_result = note_sync.sync_notes(db, folder)
            notes = int(notes_result.get('local_notes', 0))
        except Exception as exc:
            notes_error = str(exc)
    state = state_id(db.path)
    db.set_setting(SETTING_LAST_STATE, state)
    db.set_setting(SETTING_LAST_TIME, _now_text())
    db.set_setting(SETTING_LAST_SNAPSHOT, manifest['snapshot'])
    return {
        'manifest': manifest,
        'counts': info['counts'],
        'local_backup': str(local_backup),
        'notes': notes,
        'notes_error': notes_error,
    }


def db_overview(db) -> dict:
    """本机当前库的概览，用于和快照做对比展示。"""
    try:
        conn = sqlite3.connect(str(db.path))
        try:
            counts = _counts(conn)
            media = _media_counts(conn)
            counts['records_movie'] = media['movie']
            counts['records_book'] = media['book']
            counts['book_annotations'] = _notes_count(conn)
            counts['summaries'] = _summaries_count(conn)
            return {'counts': counts, 'records_updated': _records_updated(conn)}
        finally:
            conn.close()
    except sqlite3.Error:
        return {'counts': {}, 'records_updated': ''}


def _db_empty(db) -> bool:
    """本地库是否还没有任何业务数据（新设备首次启动）。"""
    try:
        conn = sqlite3.connect(str(db.path))
        try:
            for table in ('records', 'doulists', 'plan_items'):
                if conn.execute(f'SELECT 1 FROM {table} LIMIT 1').fetchone():
                    return False
        finally:
            conn.close()
    except sqlite3.Error:
        return False
    return True


def auto_backup(db) -> Optional[dict]:
    """勾选「自动备份」时生成自动快照；未开启、内容没变或目录不可用时静默跳过。"""
    if db.get_setting(SETTING_AUTO_BACKUP) != '1':
        return None
    try:
        return create_snapshot(db, kind=KIND_AUTO)
    except SyncError:
        return None


def auto_restore(db) -> Optional[dict]:
    """勾选「自动同步」时从最新快照恢复。

    只有本机没有未备份的改动（或本地还是空库）时才自动恢复，避免覆盖本地编辑。
    """
    if db.get_setting(SETTING_AUTO_SYNC) != '1':
        return None
    folder = sync_folder(db)
    if folder is None or not folder.is_dir():
        return None
    manifest = load_manifest(folder)
    if not manifest:
        return None
    if not (folder / manifest['snapshot']).is_file():
        return None
    if manifest.get('snapshot') == db.get_setting(SETTING_LAST_SNAPSHOT):
        return None
    local_state = state_id(db.path)
    if local_state != (db.get_setting(SETTING_LAST_STATE) or '') and not _db_empty(db):
        return None
    try:
        return restore_snapshot(db, manifest)
    except SyncError:
        return None
