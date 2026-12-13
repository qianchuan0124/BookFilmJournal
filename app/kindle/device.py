from __future__ import annotations

import ctypes
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

try:
    from PySide6.QtCore import QObject, QTimer, Signal
except ImportError:  # 无 GUI 的轻量测试环境不依赖 PySide6
    QObject = None  # type: ignore[assignment]
    QTimer = None  # type: ignore[assignment]
    Signal = None  # type: ignore[assignment]


@dataclass(frozen=True)
class KindleDeviceInfo:
    name: str
    root: str


def auto_detection_supported() -> bool:
    return sys.platform == 'win32'


def _windows_volume_label(root: str) -> str:
    try:
        volume = ctypes.create_unicode_buffer(261)
        filesystem = ctypes.create_unicode_buffer(261)
        ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root), volume, 261, None, None, None, filesystem, 261,
        )
        return volume.value.strip()
    except Exception:
        return ''


def _windows_drive_roots() -> list[tuple[str, int]]:
    roots: list[tuple[str, int]] = []
    system_drive = os.environ.get('SystemDrive', 'C:').rstrip('\\').upper()
    try:
        mask = int(ctypes.windll.kernel32.GetLogicalDrives())
    except Exception:
        return roots
    for index in range(26):
        if not mask & (1 << index):
            continue
        letter = f'{chr(65 + index)}:'
        root = f'{letter}\\'
        try:
            drive_type = int(ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)))
        except Exception:
            drive_type = 0
        # 仅扫描可移动磁盘(2)；固定磁盘(3)跳过系统盘且后续要求更严格的 Kindle 特征
        if drive_type == 2 or (drive_type == 3 and letter != system_drive):
            if os.path.exists(root):
                roots.append((root, drive_type))
    return roots


def validate_device_root(root: str | Path, *, strict_fixed: bool = False) -> Optional[KindleDeviceInfo]:
    path = Path(root).expanduser()
    try:
        if not path.is_dir():
            return None
        documents = path / 'documents'
        if not documents.is_dir():
            return None
        has_version = (path / 'system' / 'version.txt').is_file()
        has_system = (path / 'system').is_dir() or has_version
    except OSError:
        return None
    label = _windows_volume_label(str(path)) if sys.platform == 'win32' else ''
    looks_like_kindle = 'kindle' in label.lower() or 'kindle' in path.name.lower()
    if strict_fixed:
        # 固定盘必须有明确 Kindle 卷标或 system/version.txt，避免把普通数据盘误认成 Kindle
        if not (looks_like_kindle or has_version):
            return None
    elif not has_system and not looks_like_kindle:
        return None
    name = label or path.name or 'Kindle'
    return KindleDeviceInfo(name=name, root=str(path))


def detect_devices() -> list[KindleDeviceInfo]:
    if sys.platform != 'win32':
        return []
    devices: list[KindleDeviceInfo] = []
    for root, drive_type in _windows_drive_roots():
        info = validate_device_root(root, strict_fixed=(drive_type != 2))
        if info is not None:
            devices.append(info)
    return devices


if QObject is not None:
    class KindleDeviceWatcher(QObject):
        device_changed = Signal(object)

        def __init__(self, parent=None, interval_ms: int = 2000):
            super().__init__(parent)
            self._timer = QTimer(self)
            self._timer.setInterval(interval_ms)
            self._timer.timeout.connect(self.poll)
            self._current: Optional[KindleDeviceInfo] = None
            self._manual = False

        @property
        def current(self) -> Optional[KindleDeviceInfo]:
            return self._current

        def start(self) -> None:
            if not auto_detection_supported():
                return
            self._timer.start()
            self.poll()

        def stop(self) -> None:
            self._timer.stop()

        def poll(self) -> None:
            if self._manual:
                return
            try:
                devices = detect_devices()
            except Exception:
                devices = []
            self._set(devices[0] if devices else None)

        def set_manual_device(self, root: str | Path) -> bool:
            info = validate_device_root(root)
            if info is None:
                return False
            self._manual = True
            self._timer.stop()
            self._set(info)
            return True

        def clear_manual(self) -> None:
            self._manual = False
            if auto_detection_supported():
                self._timer.start()
                self.poll()
            else:
                self._set(None)

        def _set(self, info: Optional[KindleDeviceInfo]) -> None:
            if info == self._current:
                return
            self._current = info
            self.device_changed.emit(info)
else:
    class KindleDeviceWatcher:  # type: ignore[no-redef]
        def __init__(self, *args, **kwargs):
            raise RuntimeError('KindleDeviceWatcher 需要安装 PySide6。')
