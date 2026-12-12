from __future__ import annotations

import re
import subprocess
import sys
import zipfile
from pathlib import Path

from app.words import find_calibre

_INVALID = set('<>:"/\\|?*')
_RESERVED = {
    'CON', 'PRN', 'AUX', 'NUL',
    'COM1', 'COM2', 'COM3', 'COM4', 'COM5', 'COM6', 'COM7', 'COM8', 'COM9',
    'LPT1', 'LPT2', 'LPT3', 'LPT4', 'LPT5', 'LPT6', 'LPT7', 'LPT8', 'LPT9',
}


def sanitize_stem(text: str, max_length: int = 80) -> str:
    value = str(text or '').strip()
    value = ''.join('_' if (ch in _INVALID or ord(ch) < 32) else ch for ch in value)
    value = re.sub(r'\s+', ' ', value).strip(' .')
    if not value:
        value = 'book'
    if value.split('.')[0].upper() in _RESERVED:
        value = f'_{value}'
    value = value[:max_length].rstrip(' .')
    return value or 'book'


def safe_file_name(title: str, extension: str, suffix: str = '') -> str:
    clean_suffix = ''.join(
        '_' if (ch in _INVALID or ord(ch) < 32) else ch
        for ch in str(suffix or '')
    ).rstrip(' .')
    raw_ext = str(extension or '').strip().lstrip('.')
    clean_ext = ''.join(ch for ch in raw_ext if ch.isalnum())
    ext = f'.{clean_ext.lower()}' if clean_ext else ''
    return f'{sanitize_stem(title)}{clean_suffix}{ext}'


def subprocess_kwargs() -> dict:
    """Windows 下隐藏子进程控制台黑框。"""
    if sys.platform == 'win32':
        return {'creationflags': getattr(subprocess, 'CREATE_NO_WINDOW', 0)}
    return {}


def find_ebook_meta(calibre: str = '') -> str:
    executable = Path(calibre or find_calibre())
    if not executable.name:
        return ''
    candidates = [executable.with_name('ebook-meta' + executable.suffix)]
    if executable.suffix:
        candidates.append(executable.with_name('ebook-meta'))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return ''


def read_zip_entry(archive: zipfile.ZipFile, name: str, max_bytes: int = 20 * 1024 * 1024) -> bytes:
    """带体积上限读取 ZIP 条目，防止畸形或压缩炸弹耗尽内存。"""
    info = archive.getinfo(name)
    if info.file_size > max_bytes:
        raise ValueError(f'ZIP 条目过大：{name}')
    with archive.open(info, 'r') as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f'ZIP 条目解压后超过上限：{name}')
    return data
