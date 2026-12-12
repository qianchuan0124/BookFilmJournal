from __future__ import annotations

import base64
import ctypes
import os
import subprocess
import sys

from app.db import Database

SERVICE = 'com.shuyingjilu.kindle.smtp'
ACCOUNT = 'shuyingjilu'
WINDOWS_KEY = 'kindle_smtp_password_dpapi'


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ('cbData', ctypes.c_uint),
        ('pbData', ctypes.POINTER(ctypes.c_char)),
    ]


def _windows_crypt(data: bytes, protect: bool) -> bytes:
    buffer = ctypes.create_string_buffer(data)
    source = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    result = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if not function(ctypes.byref(source), None, None, None, None, 0, ctypes.byref(result)):
        raise OSError('Windows DPAPI 调用失败')
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        kernel32.LocalFree(result.pbData)


class SecretStore:
    def __init__(self, db: Database):
        self.db = db

    def load(self) -> str:
        if sys.platform == 'darwin':
            try:
                completed = subprocess.run(
                    ['security', 'find-generic-password', '-a', ACCOUNT, '-s', SERVICE, '-w'],
                    capture_output=True, text=True, timeout=10,
                )
            except (OSError, subprocess.TimeoutExpired):
                return ''
            return completed.stdout.rstrip('\r\n') if completed.returncode == 0 else ''
        if os.name == 'nt':
            encoded = self.db.get_setting(WINDOWS_KEY)
            if not encoded:
                return ''
            try:
                return _windows_crypt(base64.b64decode(encoded), False).decode('utf-8')
            except Exception:
                return ''
        return ''

    def save(self, password: str) -> None:
        value = str(password or '')
        if sys.platform == 'darwin':
            if value:
                # 通过 security -i 经标准输入传入，避免明文密码出现在命令行 argv 中
                hex_secret = value.encode('utf-8').hex()
                script = (
                    f'add-generic-password -a "{ACCOUNT}" -s "{SERVICE}" -X "{hex_secret}" -U\n'
                )
                try:
                    completed = subprocess.run(
                        ['security', '-i'],
                        input=script, capture_output=True, text=True, timeout=10,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise RuntimeError(f'保存密码到系统钥匙串失败：{exc}') from exc
                if completed.returncode != 0:
                    detail = (completed.stderr or completed.stdout or '').strip()
                    raise RuntimeError(f'保存密码到系统钥匙串失败：{detail or completed.returncode}')
            else:
                try:
                    subprocess.run(
                        ['security', 'delete-generic-password', '-a', ACCOUNT, '-s', SERVICE],
                        capture_output=True, text=True, timeout=10,
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    raise RuntimeError(f'清除钥匙串密码失败：{exc}') from exc
            return
        if os.name == 'nt':
            if not value:
                self.db.delete_setting(WINDOWS_KEY)
                return
            try:
                encrypted = _windows_crypt(value.encode('utf-8'), True)
                self.db.set_setting(WINDOWS_KEY, base64.b64encode(encrypted).decode('ascii'))
            except Exception as exc:
                raise RuntimeError(f'保存加密密码失败：{exc}') from exc
            return
        if value:
            raise RuntimeError('当前系统暂不支持安全保存 SMTP 密码。')
