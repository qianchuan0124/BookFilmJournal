from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.kindle.device import KindleDeviceInfo
from app.kindle.library import title_key
from app.kindle.transfer import KINDLE_NATIVE_FORMATS, transfer_target_name

SUPPORTED_DEVICE_FORMATS = KINDLE_NATIVE_FORMATS | {'.azw', '.prc', '.kfx'}


@dataclass(frozen=True)
class DeviceBook:
    name: str
    title: str
    format: str
    size: int
    relative_path: str


def _display_title(path: Path) -> str:
    value = path.stem
    value = re.sub(r'_\d{1,6}$', '', value)
    value = re.sub(r'\s*\(\d+\)$', '', value)
    return value.strip() or path.stem


def scan_device_books(device: KindleDeviceInfo) -> list[DeviceBook]:
    documents = Path(device.root) / 'documents'
    if not documents.is_dir():
        return []
    books: list[DeviceBook] = []
    for dirpath, dirnames, filenames in os.walk(documents):
        # 跳过 .sdr 侧车目录与隐藏目录，避免无效遍历大量文件
        dirnames[:] = [
            name for name in dirnames
            if not name.startswith('.') and not name.lower().endswith('.sdr')
        ]
        for filename in filenames:
            if filename.startswith('.'):
                continue
            path = Path(dirpath) / filename
            suffix = path.suffix.lower()
            if suffix not in SUPPORTED_DEVICE_FORMATS:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            books.append(DeviceBook(
                name=path.name,
                title=_display_title(path),
                format=suffix.lstrip('.'),
                size=int(stat.st_size),
                relative_path=str(path.relative_to(documents)),
            ))
    books.sort(key=lambda item: (item.title.lower(), item.name.lower()))
    return books


def _candidate_names(group) -> set[str]:
    names: set[str] = set()
    for row in group:
        title = str(row['title'] or '')
        book_format = str(row['format'] or '').lower()
        optimized = str(row['optimized_path'] or '')
        if optimized:
            extension = '.azw3'
        elif book_format in {value.lstrip('.') for value in KINDLE_NATIVE_FORMATS}:
            extension = f'.{book_format}'
        else:
            extension = '.azw3'
        names.add(transfer_target_name(title, extension, int(row['id'])).lower())
    return names


def find_missing_groups(groups: list[list], device_books: list[DeviceBook]) -> list[list]:
    names = {book.name.lower() for book in device_books}
    titles = {key for book in device_books if (key := title_key(book.title))}
    missing: list[list] = []
    for group in groups:
        if not group:
            continue
        if _candidate_names(group) & names:
            continue
        primary = group[0]
        primary_key = title_key(str(primary['title'] or ''))
        if primary_key and primary_key in titles:
            continue
        missing.append(group)
    return missing
