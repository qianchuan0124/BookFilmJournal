from __future__ import annotations

from PySide6.QtWidgets import QApplication
from qfluentwidgets import Action, FluentIcon, RoundMenu, TextEdit


class ChineseTextEdit(TextEdit):
    """右键菜单中文化的多行输入框。"""

    def build_context_menu(self) -> RoundMenu:
        menu = RoundMenu(parent=self)
        cursor = self.textCursor()
        has_selection = cursor.hasSelection()
        clipboard = QApplication.clipboard()
        has_text = bool(clipboard and clipboard.text())

        def add(icon, text: str, slot, enabled: bool = True) -> None:
            action = Action(icon, text, menu)
            action.setEnabled(bool(enabled))
            action.triggered.connect(slot)
            menu.addAction(action)

        add(FluentIcon.HISTORY, '撤销', self.undo, self.document().isUndoAvailable())
        add(FluentIcon.SYNC, '重做', self.redo, self.document().isRedoAvailable())
        menu.addSeparator()
        add(FluentIcon.CUT, '剪切', self.cut, has_selection)
        add(FluentIcon.COPY, '复制', self.copy, has_selection)
        add(FluentIcon.PASTE, '粘贴', self.paste, has_text)
        add(FluentIcon.DELETE, '删除', self._delete_selection, has_selection)
        menu.addSeparator()
        add(FluentIcon.CHECKBOX, '全选', self.selectAll, bool(self.toPlainText()))
        return menu

    def _delete_selection(self) -> None:
        cursor = self.textCursor()
        if cursor.hasSelection():
            cursor.removeSelectedText()
            self.setTextCursor(cursor)

    def contextMenuEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        menu = self.build_context_menu()
        menu.exec(event.globalPos())
