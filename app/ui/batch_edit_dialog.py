from __future__ import annotations

from PySide6.QtWidgets import QFormLayout
from qfluentwidgets import (
    CaptionLabel, CheckBox, InfoBar, InfoBarPosition, LineEdit, MessageBoxBase,
    SubtitleLabel,
)


class BatchEditBooksDialog(MessageBoxBase):
    def __init__(self, count: int, parent=None):
        super().__init__(parent)
        self.fields: dict[str, str] = {}
        self.overwrite = False
        self.widget.setMinimumWidth(540)
        self.yesButton.setText('应用到所选')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(SubtitleLabel(f'批量编辑 {count} 本书', self))
        hint = CaptionLabel(
            '留空的字段不会修改；默认只补充空字段，勾选后可覆盖已有值。',
            self,
        )
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)
        form = QFormLayout()
        form.setSpacing(8)
        self.series_edit = LineEdit(self)
        self.tags_edit = LineEdit(self)
        self.publisher_edit = LineEdit(self)
        self.language_edit = LineEdit(self)
        form.addRow('系列', self.series_edit)
        form.addRow('标签', self.tags_edit)
        form.addRow('出版社', self.publisher_edit)
        form.addRow('语言', self.language_edit)
        self.viewLayout.addLayout(form)
        self.overwrite_check = CheckBox('覆盖已有值', self)
        self.viewLayout.addWidget(self.overwrite_check)

    def validate(self) -> bool:
        fields = {
            'series': self.series_edit.text().strip(),
            'tags': self.tags_edit.text().strip(),
            'publisher': self.publisher_edit.text().strip(),
            'language': self.language_edit.text().strip(),
        }
        self.fields = {key: value for key, value in fields.items() if value}
        if not self.fields:
            InfoBar.warning(
                '没有要修改的内容', '请至少填写一个字段。', parent=self,
                position=InfoBarPosition.TOP_RIGHT, duration=4000,
            )
            return False
        self.overwrite = self.overwrite_check.isChecked()
        return True
