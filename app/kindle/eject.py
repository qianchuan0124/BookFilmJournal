from __future__ import annotations

import ctypes
import platform
import subprocess
from pathlib import Path


class EjectError(Exception):
    pass


def eject_device(root: str | Path) -> None:
    path = Path(root).expanduser()
    if not path.exists():
        raise EjectError(f'设备目录不存在：{path}')
    system = platform.system()
    if system == 'Darwin':
        _eject_macos(path)
        return
    if system == 'Windows':
        _eject_windows(path)
        return
    raise EjectError('当前系统暂不支持自动安全弹出，请使用系统托盘安全移除设备。')


def _eject_macos(path: Path) -> None:
    try:
        result = subprocess.run(
            ['diskutil', 'eject', str(path)],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise EjectError(f'安全弹出失败：{exc}') from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or '').strip()[-400:]
        raise EjectError(f'安全弹出失败：{detail or result.returncode}')


def _eject_windows(path: Path) -> None:
    resolved = path.resolve()
    drive = resolved.drive
    if not drive or len(drive) != 2 or drive[1] != ':' or not drive[0].isalpha():
        raise EjectError('无法识别 Kindle 所在本地磁盘盘符。')
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    drive_type = int(kernel32.GetDriveTypeW(ctypes.c_wchar_p(f'{drive}\\')))
    if drive_type != 2:
        raise EjectError(f'磁盘 {drive} 不是可移动设备，已阻止弹出。')
    volume = f'\\\\.\\{drive}'
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
    ]
    create_file.restype = ctypes.c_void_p
    device_io = kernel32.DeviceIoControl
    device_io.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
        ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32),
        ctypes.c_void_p,
    ]
    device_io.restype = ctypes.c_bool
    close_handle = kernel32.CloseHandle
    close_handle.argtypes = [ctypes.c_void_p]
    close_handle.restype = ctypes.c_bool

    generic_read = 0x80000000
    generic_write = 0x40000000
    share_read = 0x00000001
    share_write = 0x00000002
    open_existing = 3
    invalid_handle = ctypes.c_void_p(-1).value
    handle = create_file(
        volume, generic_read | generic_write, share_read | share_write,
        None, open_existing, 0, None,
    )
    if handle == invalid_handle:
        raise EjectError(f'无法打开可移动磁盘（可能需要关闭占用文件）：{ctypes.WinError(ctypes.get_last_error())}')
    try:
        returned = ctypes.c_uint32(0)
        for control, label in (
            (0x00090018, '锁定卷'),
            (0x00090020, '卸载卷'),
        ):
            if not device_io(handle, control, None, 0, None, 0, ctypes.byref(returned), None):
                raise EjectError(
                    f'{label}失败：{ctypes.WinError(ctypes.get_last_error())}'
                )
        # 先解除介质防移除锁（IOCTL_STORAGE_MEDIA_REMOVAL = 0x002D4804），再弹出
        prevent = ctypes.c_byte(0)
        device_io(
            handle, 0x002D4804, ctypes.byref(prevent), ctypes.sizeof(prevent),
            None, 0, ctypes.byref(returned), None,
        )
        if not device_io(handle, 0x002D4808, None, 0, None, 0, ctypes.byref(returned), None):
            raise EjectError(f'弹出设备失败：{ctypes.WinError(ctypes.get_last_error())}')
    finally:
        close_handle(handle)
