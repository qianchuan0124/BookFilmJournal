from __future__ import annotations

from qfluentwidgets import CaptionLabel, CheckBox, MessageBoxBase, SubtitleLabel

from app.db import Database


class AutoRulesDialog(MessageBoxBase):
    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.widget.setMinimumWidth(520)
        self.yesButton.setText('保存')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(SubtitleLabel('自动规则', self))
        hint = CaptionLabel(
            '这些规则默认关闭。开启后会在导入或连接设备时自动执行，'
            '建议确认书库和 Kindle 空间充足。',
            self,
        )
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)
        self.optimize_check = CheckBox('导入或扫描到新书后自动优化', self)
        self.optimize_check.setChecked(db.get_setting('kindle_auto_optimize_import', '0') == '1')
        self.viewLayout.addWidget(self.optimize_check)
        self.send_check = CheckBox('连接 Kindle 后自动只发送缺失的书', self)
        self.send_check.setChecked(db.get_setting('kindle_auto_send_missing', '0') == '1')
        self.viewLayout.addWidget(self.send_check)

    def validate(self) -> bool:
        self.db.set_setting('kindle_auto_optimize_import', '1' if self.optimize_check.isChecked() else '0')
        self.db.set_setting('kindle_auto_send_missing', '1' if self.send_check.isChecked() else '0')
        return True
