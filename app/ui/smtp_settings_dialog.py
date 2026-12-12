from __future__ import annotations

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import QFormLayout, QHBoxLayout
from qfluentwidgets import (
    CaptionLabel, CheckBox, FluentIcon, InfoBar, InfoBarPosition, LineEdit,
    MessageBoxBase, PasswordLineEdit, PushButton, SubtitleLabel,
)

from app.db import Database
from app.kindle.email import (
    SmtpSettings, load_smtp_settings, save_smtp_settings, test_smtp,
)


def _valid_email(value: str) -> bool:
    if not value or any(ch.isspace() or ch in '\r\n' for ch in value):
        return False
    local, sep, domain = value.partition('@')
    return bool(sep and local and '.' in domain)


class _SmtpTestWorker(QThread):
    succeeded = Signal(bool)
    failed = Signal(str)

    def __init__(self, settings: SmtpSettings, parent=None):
        super().__init__(parent)
        self.settings = settings

    def run(self) -> None:
        try:
            test_smtp(self.settings)
            authenticated = bool(self.settings.username.strip() and self.settings.password)
            self.succeeded.emit(authenticated)
        except Exception as exc:
            self.failed.emit(str(exc))


class SmtpSettingsDialog(MessageBoxBase):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._test_worker: _SmtpTestWorker | None = None
        self.widget.setMinimumWidth(540)
        self.yesButton.setText('保存')
        self.cancelButton.setText('取消')

        self.viewLayout.addWidget(SubtitleLabel('邮件发送设置', self))
        hint = CaptionLabel(
            '用于把书发送到 Kindle 邮箱。SMTP 密码保存在系统钥匙串/凭据保护中；'
            'Kindle 邮箱需在亚马逊账户里允许该发件地址。',
            self,
        )
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(8)
        self.host_edit = LineEdit(self)
        self.host_edit.setPlaceholderText('smtp.qq.com')
        self.port_edit = LineEdit(self)
        self.port_edit.setValidator(QIntValidator(1, 65535, self))
        self.port_edit.setPlaceholderText('465')
        self.user_edit = LineEdit(self)
        self.user_edit.setPlaceholderText('完整邮箱地址')
        self.password_edit = PasswordLineEdit(self)
        self.sender_edit = LineEdit(self)
        self.sender_edit.setPlaceholderText('发件邮箱')
        self.receiver_edit = LineEdit(self)
        self.receiver_edit.setPlaceholderText('Kindle 接收邮箱')
        form.addRow('SMTP 服务器', self.host_edit)
        form.addRow('端口', self.port_edit)
        form.addRow('用户名', self.user_edit)
        form.addRow('密码/授权码', self.password_edit)
        form.addRow('发件邮箱', self.sender_edit)
        form.addRow('Kindle 邮箱', self.receiver_edit)
        self.viewLayout.addLayout(form)

        self.ssl_check = CheckBox('使用 SSL/TLS（465 端口通常开启）', self)
        self.viewLayout.addWidget(self.ssl_check)

        test_row = QHBoxLayout()
        test_row.addStretch(1)
        self.test_button = PushButton(FluentIcon.SYNC, '测试连接', self)
        self.test_button.clicked.connect(self._test)
        test_row.addWidget(self.test_button)
        self.viewLayout.addLayout(test_row)

        settings = load_smtp_settings(db)
        self.host_edit.setText(settings.host)
        self.port_edit.setText(str(settings.port))
        self.user_edit.setText(settings.username)
        self.password_edit.setText(settings.password)
        self.sender_edit.setText(settings.sender)
        self.receiver_edit.setText(settings.receiver)
        self.ssl_check.setChecked(settings.use_ssl)

    def _collect(self) -> SmtpSettings | None:
        host = self.host_edit.text().strip()
        sender = self.sender_edit.text().strip()
        receiver = self.receiver_edit.text().strip()
        if not host or not sender or not receiver:
            InfoBar.error(
                '设置不完整', 'SMTP 服务器、发件邮箱和 Kindle 邮箱不能为空。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return None
        if not _valid_email(sender) or not _valid_email(receiver):
            InfoBar.error(
                '邮箱格式无效', '请填写有效的发件邮箱与 Kindle 接收邮箱地址。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return None
        username = self.user_edit.text().strip()
        password = self.password_edit.text()
        if bool(username) != bool(password):
            InfoBar.error(
                '登录凭据不完整', '用户名和密码/授权码需同时填写，或同时留空。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return None
        try:
            port = int(self.port_edit.text().strip() or '465')
        except ValueError:
            port = 0
        if not 1 <= port <= 65535:
            InfoBar.error(
                '端口无效', 'SMTP 端口必须在 1 到 65535 之间。',
                parent=self, position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return None
        return SmtpSettings(
            host=host,
            port=port,
            username=username,
            password=password,
            sender=sender,
            receiver=receiver,
            use_ssl=self.ssl_check.isChecked(),
        )

    def validate(self) -> bool:
        if self._test_worker is not None and self._test_worker.isRunning():
            return False
        settings = self._collect()
        if settings is None:
            return False
        try:
            save_smtp_settings(self.db, settings)
        except Exception as exc:
            InfoBar.error(
                '保存失败', str(exc), parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=6000,
            )
            return False
        return True

    def _set_testing(self, testing: bool) -> None:
        self.test_button.setEnabled(not testing)
        self.test_button.setText('正在测试…' if testing else '测试连接')
        self.yesButton.setEnabled(not testing)

    def _test(self) -> None:
        if self._test_worker is not None and self._test_worker.isRunning():
            return
        settings = self._collect()
        if settings is None:
            return
        self._set_testing(True)
        worker = _SmtpTestWorker(settings, self)
        worker.succeeded.connect(self._on_test_succeeded)
        worker.failed.connect(self._on_test_failed)
        worker.finished.connect(self._on_test_finished)
        self._test_worker = worker
        worker.start()

    def _on_test_succeeded(self, authenticated: bool) -> None:
        message = (
            'SMTP 服务器可连接，账号验证通过。'
            if authenticated
            else 'SMTP 服务器可连接（未配置登录凭据，未执行认证）。'
        )
        InfoBar.success(
            '连接成功', message, parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=4000,
        )

    def _on_test_failed(self, message: str) -> None:
        InfoBar.error(
            '连接失败', message, parent=self,
            position=InfoBarPosition.TOP_RIGHT, duration=6000,
        )

    def _on_test_finished(self) -> None:
        self._set_testing(False)
        if self._test_worker is not None:
            self._test_worker.deleteLater()
            self._test_worker = None

    def done(self, result: int) -> None:
        if self._test_worker is not None and self._test_worker.isRunning():
            self._test_worker.wait(500)
        self.password_edit.clear()
        super().done(result)
