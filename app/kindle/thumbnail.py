from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from app.kindle.library import render_jpeg_cover
from app.kindle.names import find_ebook_meta, subprocess_kwargs

_MAX_HEADER = 2 * 1024 * 1024
_ASIN_RECORD = 113
_CDE_TYPE_RECORD = 501
_THUMBNAIL_FORMATS = {'.azw3', '.mobi', '.azw', '.prc'}


def _safe_identifier(value: str) -> bool:
    return (
        bool(value)
        and len(value) <= 128
        and all(ch.isascii() and (ch.isalnum() or ch in '-_') for ch in value)
    )


def read_identifiers(book_path: str | Path) -> tuple[str, str]:
    path = Path(book_path)
    if path.suffix.lower() not in _THUMBNAIL_FORMATS or not path.is_file():
        return '', ''
    try:
        with path.open('rb') as stream:
            data = stream.read(_MAX_HEADER)
    except OSError:
        return '', ''
    offset = 0
    while True:
        offset = data.find(b'EXTH', offset)
        if offset < 0 or offset + 12 > len(data):
            return '', ''
        header_length = int.from_bytes(data[offset + 4:offset + 8], 'big')
        count = int.from_bytes(data[offset + 8:offset + 12], 'big')
        if header_length < 12 or header_length > len(data) - offset or count > 4096:
            offset += 4
            continue
        record_offset = offset + 12
        header_end = offset + header_length
        asin = ''
        cde_type = ''
        for _ in range(count):
            if record_offset > header_end - 8:
                break
            record_type = int.from_bytes(data[record_offset:record_offset + 4], 'big')
            record_length = int.from_bytes(data[record_offset + 4:record_offset + 8], 'big')
            if record_length < 8 or record_length > header_end - record_offset:
                break
            value = data[record_offset + 8:record_offset + record_length]
            text = value.decode('utf-8', errors='replace').strip('\x00 ')
            if record_type == _ASIN_RECORD:
                asin = text
            elif record_type == _CDE_TYPE_RECORD:
                cde_type = text
            record_offset += record_length
        if _safe_identifier(asin):
            return asin, cde_type if _safe_identifier(cde_type) else 'EBOK'
        offset += 4


def _content_asin(book_path: Path) -> str:
    digest = hashlib.sha256()
    with book_path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return 'B0' + digest.hexdigest()[:8].upper()


def ensure_asin(book_path: str | Path) -> str:
    """为空 ASIN 记录补一个稳定标识；不改变 EXTH 记录长度。"""
    path = Path(book_path)
    if path.suffix.lower() not in _THUMBNAIL_FORMATS or not path.is_file():
        return ''
    asin, _ = read_identifiers(path)
    if asin:
        return asin
    try:
        with path.open('rb') as stream:
            data = stream.read(_MAX_HEADER)
    except OSError:
        return ''
    offset = 0
    while True:
        offset = data.find(b'EXTH', offset)
        if offset < 0 or offset + 12 > len(data):
            return ''
        header_length = int.from_bytes(data[offset + 4:offset + 8], 'big')
        count = int.from_bytes(data[offset + 8:offset + 12], 'big')
        if header_length < 12 or header_length > len(data) - offset or count > 4096:
            offset += 4
            continue
        record_offset = offset + 12
        header_end = offset + header_length
        for _ in range(count):
            if record_offset > header_end - 8:
                break
            record_type = int.from_bytes(data[record_offset:record_offset + 4], 'big')
            record_length = int.from_bytes(data[record_offset + 4:record_offset + 8], 'big')
            if record_length < 8 or record_length > header_end - record_offset:
                break
            if record_type == _ASIN_RECORD:
                if record_length - 8 < 10:
                    return ''
                try:
                    value = _content_asin(path).encode('ascii')
                except OSError:
                    return ''
                if len(value) > record_length - 8:
                    return ''
                padded = value + b'\x00' * (record_length - 8 - len(value))
                try:
                    with path.open('r+b') as stream:
                        stream.seek(record_offset + 8)
                        stream.write(padded)
                except OSError:
                    return ''
                return value.decode('ascii')
            record_offset += record_length
        offset += 4


def thumbnail_file_name(book_path: str | Path) -> str:
    asin, cde_type = read_identifiers(book_path)
    if not asin:
        return ''
    return f'thumbnail_{asin}_{cde_type}_portrait.jpg'


def _extract_embedded_cover(book_path: Path, calibre: str) -> Optional[Path]:
    executable = find_ebook_meta(calibre)
    if not executable:
        return None
    handle, name = tempfile.mkstemp(prefix='kindle-cover-', suffix='.jpg')
    os.close(handle)
    target = Path(name)
    target.unlink(missing_ok=True)
    try:
        result = subprocess.run(
            [executable, str(book_path), '--get-cover', str(target)],
            capture_output=True, text=True, encoding='utf-8',
            errors='replace', timeout=90, **subprocess_kwargs(),
        )
        if result.returncode == 0 and target.is_file() and target.stat().st_size > 0:
            return target
    except (OSError, subprocess.SubprocessError):
        pass
    target.unlink(missing_ok=True)
    return None


def write_kindle_thumbnail(device_root: str | Path, book_path: str | Path,
                           cover_path: str = '', calibre: str = '') -> str:
    source = Path(book_path)
    image_source: Optional[Path] = None
    temporary_cover = False
    if cover_path and Path(cover_path).is_file():
        image_source = Path(cover_path)
    else:
        image_source = _extract_embedded_cover(source, calibre)
        temporary_cover = image_source is not None
    if image_source is None:
        return ''
    ensure_asin(source)
    name = thumbnail_file_name(source)
    if not name:
        return ''
    target_dir = Path(device_root) / 'system' / 'thumbnails'
    target = target_dir / name
    temporary = target.with_name(target.name + '.part')
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        temporary.write_bytes(render_jpeg_cover(image_source, max_size=(600, 800)))
        temporary.replace(target)
        return name
    except Exception:
        temporary.unlink(missing_ok=True)
        return ''
    finally:
        if temporary_cover and image_source is not None:
            image_source.unlink(missing_ok=True)
