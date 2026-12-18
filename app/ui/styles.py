from qfluentwidgets import isDarkTheme, setCustomStyleSheet


def connect_theme_weak(widget, method_name: str = '_apply_theme') -> None:
    """弱引用连接主题切换信号，避免销毁后的卡片/行被全局 qconfig 长期持有或报错。"""
    import weakref
    from qfluentwidgets import qconfig

    ref = weakref.ref(widget)

    def _on_theme(*_):
        obj = ref()
        if obj is None:
            try:
                qconfig.themeChanged.disconnect(_on_theme)
            except (RuntimeError, TypeError):
                pass
            return
        try:
            getattr(obj, method_name)()
        except RuntimeError:
            pass

    widget._theme_weak_slot = _on_theme
    qconfig.themeChanged.connect(_on_theme)


def surface_style(name: str, radius: int) -> str:
    """卡片/行容器样式：暗色用极淡白色，亮色用暖纸白卡 + 细边框区分层次"""
    if isDarkTheme():
        return (
            f'#{name} {{ background-color: rgba(255,255,255,0.035); border-radius: {radius}px; }}'
            f'#{name}:hover {{ background-color: rgba(255,255,255,0.06); }}'
        )
    return (
        f'#{name} {{ background-color: #fdfcf9; border: 1px solid rgba(28,25,23,0.10);'
        f' border-radius: {radius}px; }}'
        f'#{name}:hover {{ background-color: #ffffff; border: 1px solid rgba(166,111,20,0.38); }}'
    )


def scrollbar_style(dark=None) -> str:
    """统一的细圆角透明轨道滚动条样式（兼容 Windows / macOS 深浅双主题）。"""
    is_dark = isDarkTheme() if dark is None else bool(dark)
    if is_dark:
        handle = 'rgba(255,255,255,0.20)'
        hover = 'rgba(255,255,255,0.34)'
        pressed = 'rgba(255,255,255,0.46)'
    else:
        handle = 'rgba(28,25,23,0.20)'
        hover = 'rgba(28,25,23,0.34)'
        pressed = 'rgba(28,25,23,0.46)'
    return (
        'QScrollBar:vertical{'
        '  background:transparent; width:8px; margin:2px 1px 2px 1px; border:none;'
        '}'
        f'QScrollBar::handle:vertical{{background:{handle}; border-radius:3px; min-height:28px;}}'
        f'QScrollBar::handle:vertical:hover{{background:{hover};}}'
        f'QScrollBar::handle:vertical:pressed{{background:{pressed};}}'
        'QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical{'
        '  width:0px; height:0px; border:none; background:transparent;'
        '}'
        'QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical{background:transparent;}'
        'QScrollBar:horizontal{'
        '  background:transparent; height:8px; margin:1px 2px 1px 2px; border:none;'
        '}'
        f'QScrollBar::handle:horizontal{{background:{handle}; border-radius:3px; min-width:28px;}}'
        f'QScrollBar::handle:horizontal:hover{{background:{hover};}}'
        f'QScrollBar::handle:horizontal:pressed{{background:{pressed};}}'
        'QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal{'
        '  width:0px; height:0px; border:none; background:transparent;'
        '}'
        'QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal{background:transparent;}'
        'QAbstractScrollArea::corner{background:transparent; border:none;}'
    )


def scroll_area_style(dark=None) -> str:
    """透明无边框 QScrollArea + 细圆角滚动条。"""
    return (
        'QScrollArea{background:transparent; border:none;}'
        'QScrollArea > QWidget > QWidget{background:transparent;}'
        + scrollbar_style(dark)
    )


def install_global_scrollbar_style(app) -> None:
    """为应用内所有原生 QScrollBar 提供兜底细滚动条样式，避免 Windows 出现厚重灰白箭头滚动条。"""
    from qfluentwidgets import qconfig

    def _apply(*_) -> None:
        app.setStyleSheet(scrollbar_style())

    _apply()
    if not getattr(app, '_shuying_scrollbar_installed', False):
        app._shuying_scrollbar_slot = _apply
        qconfig.themeChangedFinished.connect(_apply)
        app._shuying_scrollbar_installed = True


def progress_style() -> str:
    """进度条样式：亮色下用温润浅米灰轨道，避免冷深灰过于抢眼"""
    track = '#4a5563' if isDarkTheme() else '#e7e2d8'
    return (
        f'QProgressBar{{border:none;border-radius:3px;background:{track};}}'
        'QProgressBar::chunk{border-radius:3px;background:#55b7a5;}'
    )


def flatten_button_bottom(button, selector: str) -> None:
    """去掉按钮底部的深色描边（亮色下看起来像黑边）"""
    qss = f'{selector}{{border-bottom: 1px solid transparent;}}'
    setCustomStyleSheet(button, qss, qss)


PRIMARY_LIGHT_QSS = (
    'PrimaryPushButton{'
    ' background-color:#c98a22; color:#ffffff;'
    ' border:1px solid #b57a19; border-bottom:1px solid #a66d14;'
    ' border-radius:7px; font-weight:600;'
    '}'
    'PrimaryPushButton:hover{'
    ' background-color:#b87b1a; border:1px solid #a66d14; border-bottom:1px solid #966111;'
    '}'
    'PrimaryPushButton:pressed{'
    ' background-color:#a66d14; border:1px solid #8f5c0f;'
    '}'
    'PrimaryPushButton:disabled{'
    ' background-color:#dfd6c5; color:#9c9488; border:1px solid #d5ccbc;'
    '}'
)
PRIMARY_DARK_QSS = (
    'PrimaryPushButton{border:1px solid transparent; border-bottom:1px solid transparent;}'
)


def style_primary_button(button) -> None:
    """黄色主要按钮：亮色下加一圈略深的描边，避免和浅色背景糊在一起"""
    setCustomStyleSheet(button, PRIMARY_LIGHT_QSS, PRIMARY_DARK_QSS)


def search_edit_style(edit) -> None:
    """搜索框：亮色下暖白底 + 细边框，聚焦时描边暖金"""
    setCustomStyleSheet(
        edit,
        'LineEdit{background:#ffffff; border:1px solid rgba(28,25,23,0.12);'
        ' border-radius:8px; padding:5px 10px; color:#1c1917;}'
        'LineEdit:hover{border:1px solid rgba(28,25,23,0.22);}'
        'LineEdit:focus{border:1px solid #c48a28;}',
        'LineEdit{background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.14);'
        ' border-radius:8px; padding:5px 10px;}'
        'LineEdit:hover{border:1px solid rgba(255,255,255,0.24);}'
        'LineEdit:focus{border:1px solid #e5b45f;}',
    )


def primary_button(*args, **kwargs):
    """主要按钮：去掉底部深色描边"""
    from qfluentwidgets import PrimaryPushButton
    button = PrimaryPushButton(*args, **kwargs)
    style_primary_button(button)
    return button


LIGHT_CONTROLS_QSS = (
    'PushButton, ComboBox, CalendarPicker, DropDownPushButton{'
    ' background-color:#fdfcf9; color:#2c2722;'
    ' border:1px solid rgba(28,25,23,0.13); border-bottom:1px solid rgba(28,25,23,0.15);'
    ' border-radius:7px;'
    '}'
    'PushButton:hover, ComboBox:hover, CalendarPicker:hover, DropDownPushButton:hover{'
    ' background-color:#f6f1e6; border:1px solid rgba(166,111,20,0.34);'
    '}'
    'PushButton:pressed, ComboBox:pressed, CalendarPicker:pressed, DropDownPushButton:pressed{'
    ' background-color:#efe7d6; border:1px solid rgba(166,111,20,0.42);'
    '}'
    'PushButton:disabled, ComboBox:disabled, CalendarPicker:disabled{'
    ' background-color:#f1ede4; color:#a39b90; border:1px solid rgba(28,25,23,0.08);'
    '}'
    'TransparentToolButton:hover{ background-color:rgba(28,25,23,0.06); border-radius:6px; }'
    'TransparentToolButton:pressed{ background-color:rgba(28,25,23,0.10); border-radius:6px; }'
)


def install_flat_buttons() -> None:
    """对话框底部按钮同样去掉深色描边（亮色皮肤下像一道黑边）"""
    from qfluentwidgets.components.dialog_box.message_box_base import MessageBoxBase

    if getattr(MessageBoxBase, '_shuying_flat', False):
        return

    original = MessageBoxBase.__init__

    def patched(self, *args, **kwargs):
        original(self, *args, **kwargs)
        flatten_button_bottom(self.cancelButton, '#cancelButton')
        style_primary_button(self.yesButton)

    MessageBoxBase.__init__ = patched
    MessageBoxBase._shuying_flat = True

    original_exec = MessageBoxBase.exec

    def exec_patched(self, *args, **kwargs):
        style_dialog_inputs(self)
        return original_exec(self, *args, **kwargs)

    MessageBoxBase.exec = exec_patched

    from qfluentwidgets import InfoBar
    if not getattr(InfoBar, '_shuying_styled', False):
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QPainter, QPen
        from PySide6.QtWidgets import QFrame

        orig_infobar_init = InfoBar.__init__

        def infobar_patched(self, *args, **kwargs):
            orig_infobar_init(self, *args, **kwargs)
            self.setCustomBackgroundColor(QColor('#fdfcf9'), QColor('#26282e'))
            setCustomStyleSheet(
                self,
                'InfoBar{border:none; background:transparent;}',
                'InfoBar{border:none; background:transparent;}',
            )

        def infobar_paint_patched(self, event):
            QFrame.paintEvent(self, event)
            if self.lightBackgroundColor is None:
                return
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing, True)
            dark = isDarkTheme()
            bg = self.darkBackgroundColor if dark else self.lightBackgroundColor
            border = QColor(255, 255, 255, 30) if dark else QColor(28, 25, 23, 30)
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setBrush(bg)
            painter.setPen(QPen(border, 1))
            painter.drawRoundedRect(rect, 10, 10)

        InfoBar.__init__ = infobar_patched
        InfoBar.paintEvent = infobar_paint_patched
        InfoBar._shuying_styled = True


def input_style(widget, selector: str = 'LineEdit') -> None:
    """输入框：亮色暖白底 + 暖石细边，暗色保持原有深色透明底"""
    setCustomStyleSheet(
        widget,
        f'{selector}{{background:#fdfcf9; border:1px solid rgba(28,25,23,0.12);'
        ' border-radius:8px; padding:6px 10px; color:#1c1917;}'
        f'{selector}:hover{{border:1px solid rgba(28,25,23,0.22);}}'
        f'{selector}:focus{{border:1px solid #c48a28;}}',
        f'{selector}{{background:rgba(255,255,255,0.06); border:1px solid rgba(255,255,255,0.14);'
        ' border-radius:8px; padding:6px 10px;}'
        f'{selector}:hover{{border:1px solid rgba(255,255,255,0.24);}}'
        f'{selector}:focus{{border:1px solid #e5b45f;}}',
    )


def divider_style() -> str:
    color = 'rgba(255,255,255,0.07)' if isDarkTheme() else 'rgba(28,25,23,0.10)'
    return f'background: {color}; border: none;'


def cover_placeholder_style() -> str:
    if isDarkTheme():
        return ('background:#0f131b; border:1px dashed rgba(255,255,255,0.18);'
                ' border-radius:8px; color:#5d6474; font-size:11px;')
    return ('background:#ede9e1; border:1px dashed rgba(28,25,23,0.18);'
            ' border-radius:8px; color:#6b645c; font-size:11px;')


def style_dialog_inputs(root) -> None:
    """给对话框内所有输入框套用统一风格（同步/统计等对话框内容较简单，需要单独适配）"""
    from qfluentwidgets import LineEdit, TextEdit

    for edit in root.findChildren(LineEdit):
        input_style(edit, 'LineEdit')
    for edit in root.findChildren(TextEdit):
        input_style(edit, 'TextEdit')


def apply_dialog_theme(dialog, table=None) -> None:
    """为原生 QDialog 与内嵌 QTableWidget 应用深/浅双主题样式，避免跨主题白底白字。"""
    from PySide6.QtGui import QColor, QPalette

    dark = isDarkTheme()
    if dark:
        dlg_bg = '#202020'
        card_bg = '#2a2a2a'
        text_color = '#e8eaed'
        header_bg = '#303030'
        header_fg = '#8d95a5'
        border = 'rgba(255,255,255,0.08)'
        row_sep = 'rgba(255,255,255,0.05)'
        hover_bg = '#343434'
        sel_bg = '#3c3528'
        sel_fg = '#f8fafc'
    else:
        dlg_bg = '#f3f6fa'
        card_bg = '#ffffff'
        text_color = '#1f2937'
        header_bg = '#eef2f7'
        header_fg = '#5f6b7a'
        border = 'rgba(15,23,42,0.10)'
        row_sep = 'rgba(15,23,42,0.06)'
        hover_bg = '#f5f7fa'
        sel_bg = '#f6eedc'
        sel_fg = '#111827'

    dialog.setStyleSheet(f'QDialog{{background:{dlg_bg}; color:{text_color};}}')
    if table is not None:
        palette = table.palette()
        palette.setColor(QPalette.Highlight, QColor(sel_bg))
        palette.setColor(QPalette.HighlightedText, QColor(sel_fg))
        table.setPalette(palette)
        table.setStyleSheet(
            'QTableWidget{'
            f'  background:{card_bg}; color:{text_color}; border:1px solid {border};'
            f'  border-radius:8px; selection-background-color:{sel_bg};'
            f'  selection-color:{sel_fg}; outline:none; font-size:13px;'
            '}'
            f'QTableWidget::item{{padding:4px 8px; border-bottom:1px solid {row_sep};}}'
            f'QTableWidget::item:hover{{background:{hover_bg};}}'
            f'QTableWidget::item:selected{{background:{sel_bg}; color:{sel_fg};}}'
            f'QHeaderView{{background:{header_bg}; border:none;}}'
            'QHeaderView::section{'
            f'  background:{header_bg}; color:{header_fg}; border:none;'
            f'  border-bottom:1px solid {border}; padding:6px 8px;'
            '  font-size:12px; font-weight:600;'
            '}'
            + scrollbar_style(dark)
        )
