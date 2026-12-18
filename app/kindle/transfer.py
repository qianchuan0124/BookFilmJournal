from __future__ import annotations

import hashlib
import os
import shutil
import threading
from pathlib import Path
from typing import Callable, Optional

try:
    from PySide6.QtCore import QThread, Signal
except ImportError:  # 无 GUI 的轻量测试环境不依赖 PySide6
    QThread = None  # type: ignore[assignment]
    Signal = None  # type: ignore[assignment]

from app.kindle.apnx import write_kindle_apnx
from app.kindle.device import KindleDeviceInfo
from app.kindle.names import safe_file_name
from app.kindle.thumbnail import write_kindle_thumbnail

Progress = Callable[[int, int], None]
KINDLE_NATIVE_FORMATS = {'.azw3', '.mobi', '.pdf', '.txt'}


class TransferError(Exception):
    pass


def copy_to_device(device: KindleDeviceInfo, source_path: str | Path, target_name: str,
                   progress: Optional[Progress] = None,
                   cancel: Optional[threading.Event] = None,
                   cover_path: str = '',
                   page_count: int = 0) -> Path:
    source = Path(source_path).expanduser().resolve()
    if not source.is_file():
        raise TransferError(f'源文件不存在：{source}')
    documents = (Path(device.root) / 'documents').resolve()
    if not documents.is_dir():
        raise TransferError('Kindle 的 documents 目录不存在，请确认设备已连接。')
    if not target_name or Path(target_name).name != target_name:
        raise TransferError(f'非法目标文件名：{target_name}')
    target = (documents / target_name).resolve()
    if not target.is_relative_to(documents):
        raise TransferError(f'非法目标路径：{target_name}')
    temporary = target.with_name(target.name + '.part')
    total = source.stat().st_size
    free = shutil.disk_usage(documents).free
    # 写入期间 .part 与旧文件同时存在，不能扣减旧文件大小
    if free < total + 10 * 1024 * 1024:
        raise TransferError('Kindle 剩余空间不足，请清理设备后再发送。')
    copied = 0
    digest = hashlib.sha256()
    try:
        with source.open('rb') as reader, temporary.open('wb') as writer:
            while True:
                if cancel is not None and cancel.is_set():
                    raise TransferError('传输已取消。')
                chunk = reader.read(1024 * 1024)
                if not chunk:
                    break
                writer.write(chunk)
                digest.update(chunk)
                copied += len(chunk)
                if progress:
                    progress(copied, total)
        if copied != total:
            raise TransferError('传输未完成，文件大小不一致。')
        verify_digest = hashlib.sha256()
        with temporary.open('rb') as verifier:
            while True:
                if cancel is not None and cancel.is_set():
                    raise TransferError('传输已取消。')
                chunk = verifier.read(1024 * 1024)
                if not chunk:
                    break
                verify_digest.update(chunk)
        if verify_digest.hexdigest() != digest.hexdigest():
            raise TransferError('传输校验失败，文件内容不一致。')
        os.replace(temporary, target)
    except Exception:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    try:
        write_kindle_thumbnail(device.root, target, cover_path)
    except Exception:
        pass
    try:
        write_kindle_apnx(target, page_count=page_count)
    except Exception:
        pass
    if progress:
        progress(total, total)
    return target


if QThread is not None:
    class TransferWorker(QThread):
        progress = Signal(int, int)
        finished_ok = Signal(str)
        failed = Signal(str)

        def __init__(self, device: KindleDeviceInfo, source_path: str, target_name: str,
                     parent=None, cover_path: str = '', page_count: int = 0):
            super().__init__(parent)
            self.device = device
            self.source_path = source_path
            self.target_name = target_name
            self.cover_path = cover_path
            self.page_count = int(page_count or 0)
            self._cancel = threading.Event()

        def cancel(self) -> None:
            self._cancel.set()

        def run(self) -> None:
            try:
                target = copy_to_device(
                    self.device, self.source_path, self.target_name,
                    progress=lambda done, total: self.progress.emit(done, total),
                    cancel=self._cancel, cover_path=self.cover_path,
                    page_count=self.page_count,
                )
                self.finished_ok.emit(str(target))
            except Exception as exc:
                self.failed.emit(str(exc))
else:
    class TransferWorker:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            raise RuntimeError('TransferWorker 需要安装 PySide6。')


def transfer_target_name(title: str, extension: str, book_id: int) -> str:
    return safe_file_name(title, extension, suffix=f'_{book_id}')
