from __future__ import annotations

import mimetypes
import shutil
import smtplib
import ssl
import subprocess
import tempfile
from dataclasses import dataclass
from email.message import EmailMessage
from pathlib import Path

from app.db import Database
from app.kindle.names import subprocess_kwargs
from app.kindle.secrets import SecretStore
from app.words import find_calibre

EMAIL_NATIVE_FORMATS = {'.epub', '.pdf', '.docx', '.txt', '.rtf', '.html', '.htm'}
MAX_EMAIL_BYTES = 50 * 1024 * 1024


class EmailError(Exception):
    pass


@dataclass
class SmtpSettings:
    host: str = ''
    port: int = 465
    username: str = ''
    password: str = ''
    sender: str = ''
    receiver: str = ''
    use_ssl: bool = True

    @property
    def is_configured(self) -> bool:
        return bool(self.host.strip() and self.sender.strip() and self.receiver.strip())


def load_smtp_settings(db: Database) -> SmtpSettings:
    try:
        port = int(db.get_setting('kindle_smtp_port', '465') or 465)
    except ValueError:
        port = 465
    return SmtpSettings(
        host=db.get_setting('kindle_smtp_host', ''),
        port=port if 1 <= port <= 65535 else 465,
        username=db.get_setting('kindle_smtp_user', ''),
        password=SecretStore(db).load(),
        sender=db.get_setting('kindle_smtp_sender', ''),
        receiver=db.get_setting('kindle_smtp_receiver', ''),
        use_ssl=db.get_setting('kindle_smtp_ssl', '1') != '0',
    )


def save_smtp_settings(db: Database, settings: SmtpSettings) -> None:
    db.set_setting('kindle_smtp_host', settings.host.strip())
    db.set_setting('kindle_smtp_port', str(settings.port))
    db.set_setting('kindle_smtp_user', settings.username.strip())
    db.set_setting('kindle_smtp_sender', settings.sender.strip())
    db.set_setting('kindle_smtp_receiver', settings.receiver.strip())
    db.set_setting('kindle_smtp_ssl', '1' if settings.use_ssl else '0')
    SecretStore(db).save(settings.password)


def _connect(settings: SmtpSettings) -> smtplib.SMTP:
    tls_context = ssl.create_default_context()
    if settings.use_ssl:
        server: smtplib.SMTP = smtplib.SMTP_SSL(
            settings.host, settings.port, timeout=30, context=tls_context,
        )
    else:
        server = smtplib.SMTP(settings.host, settings.port, timeout=30)
    try:
        if not settings.use_ssl:
            server.starttls(context=tls_context)
        if settings.username.strip() and settings.password:
            server.login(settings.username.strip(), settings.password)
    except Exception:
        try:
            server.close()
        except Exception:
            pass
        raise
    return server


def test_smtp(settings: SmtpSettings) -> None:
    server = _connect(settings)
    try:
        server.noop()
    finally:
        try:
            server.quit()
        except Exception:
            pass


def send_book_email(settings: SmtpSettings, file_path: str | Path, title: str) -> None:
    path = Path(file_path)
    if not path.is_file():
        raise EmailError(f'文件不存在：{path}')
    size = path.stat().st_size
    if size > MAX_EMAIL_BYTES:
        raise EmailError('文件超过 50 MB，Kindle 邮箱可能拒收。')
    mime_type, _encoding = mimetypes.guess_type(path.name)
    if mime_type and '/' in mime_type:
        maintype, subtype = mime_type.split('/', 1)
    else:
        maintype, subtype = 'application', 'octet-stream'
    message = EmailMessage()
    message['From'] = settings.sender
    message['To'] = settings.receiver
    message['Subject'] = title or path.stem
    message.set_content('由书影记录发送到 Kindle。')
    message.add_attachment(
        path.read_bytes(), maintype=maintype, subtype=subtype, filename=path.name,
    )
    server = _connect(settings)
    try:
        server.send_message(message)
    finally:
        try:
            server.quit()
        except Exception:
            pass


def convert_to_epub(source: str | Path) -> Path:
    path = Path(source)
    calibre = find_calibre()
    if not calibre:
        raise EmailError('未检测到 Calibre，无法把该格式转换为 EPUB。')
    directory = Path(tempfile.mkdtemp(prefix='shuying_email_'))
    output = directory / f'{path.stem}.epub'
    try:
        completed = subprocess.run(
            [calibre, str(path), str(output)],
            capture_output=True, text=True, encoding='utf-8',
            errors='replace', timeout=600, **subprocess_kwargs(),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        shutil.rmtree(directory, ignore_errors=True)
        raise EmailError(f'转换为 EPUB 失败：{exc}') from exc
    if completed.returncode != 0 or not output.exists():
        shutil.rmtree(directory, ignore_errors=True)
        detail = (completed.stderr or completed.stdout or '').strip()[-400:]
        raise EmailError(f'转换为 EPUB 失败：{detail or completed.returncode}')
    return output
