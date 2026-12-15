import re
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QFrame, QHBoxLayout, QLabel, QProgressBar,
    QScrollArea, QStackedWidget, QVBoxLayout, QWidget,
)

from qfluentwidgets import (
    BodyLabel, CaptionLabel, CheckBox, ComboBox, FlowLayout, FluentIcon, InfoBar,
    InfoBarPosition, LineEdit, MessageBox, MessageBoxBase, PushButton,
    StrongBodyLabel, SubtitleLabel, TitleLabel, TransparentToolButton,
    qconfig,
)

from app.config import MEDIA_NOUNS, PLANS_DIR, READ_LABELS
from app.db import Database
from app.top250 import rank_of
from app.ui.badges import BadgeLabel
from app.ui.formatting import display_title, item_summary
from app.media_meta import (
    book_item_stats, book_stats_text_full, community_rating, movie_item_stats, movie_stats_text,
)
from app.profile import effective_name
from app.ui.dialogs import open_item_detail, open_record_detail
from app.ui.drag_sort import DragReorderController
from app.ui.read_stamp import ReadStamp
from app.ui.segmented import SegmentedSwitch
from app.ui.scroll_area import SmoothScrollArea
from app.ui.styles import connect_theme_weak, progress_style, search_edit_style, surface_style, primary_button
from app.ui.record_card import _cover_bg_color, _cover_pixmap, _elide_to_lines, _highlight_html

SOURCE_LABELS = {'wish': '想看/想读', 'doulist': '豆列', 'manual': '手动'}


def _read_text(media_type: str, is_read) -> str:
    return READ_LABELS.get(media_type, ('已读', '未读'))[0 if is_read else 1]


def _count_text(media_type: str, read: int, total: int) -> str:
    if total <= 0:
        return '暂无条目'
    done_text, todo_text = READ_LABELS.get(media_type, ('已读', '未读'))
    noun = MEDIA_NOUNS.get(media_type, '条')
    return f'{done_text} {read}/{total} {noun} · {todo_text} {max(0, total - read)}'


def _folder_placeholder(width: int, height: int) -> QPixmap:
    canvas = QPixmap(width, height)
    canvas.fill(QColor(_cover_bg_color()))
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QColor('#5d6474'))
    font = QFont()
    font.setPointSize(12)
    painter.setFont(font)
    painter.drawText(canvas.rect(), Qt.AlignCenter, '暂无封面')
    painter.end()
    return canvas


def _folder_pixmap(folder, width: int, height: int) -> QPixmap:
    cover = folder['cover_path'] or ''
    if cover:
        return _cover_pixmap(cover, width, height, fill=True)
    return _folder_placeholder(width, height)


def _match_snippet(text: str, keyword: str, radius: int = 30) -> str:
    """截取关键词附近的简介片段，并把命中的词高亮。"""
    if not keyword or not text:
        return ''
    index = text.lower().find(keyword)
    if index < 0:
        return ''
    start = max(0, index - radius)
    end = min(len(text), index + len(keyword) + radius)
    snippet = text[start:end].replace('\n', ' ')
    prefix = '…' if start > 0 else ''
    suffix = '…' if end < len(text) else ''
    return prefix + _highlight_html(snippet, keyword) + suffix


def _search_snippet(title: str, intro: str, keyword: str) -> str:
    if not keyword or keyword in (title or '').lower():
        return ''
    return _match_snippet(intro or '', keyword)


class PlanFolderCard(QFrame):
    open_requested = Signal(int)
    delete_requested = Signal(int)

    def __init__(self, folder, parent=None):
        super().__init__(parent)
        self.folder = folder
        self.setObjectName('planFolderCard')
        self.setFixedWidth(214)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(surface_style('planFolderCard', 12))
        connect_theme_weak(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)
        cover = QLabel(self)
        cover.setFixedSize(190, 266)
        cover.setPixmap(_folder_pixmap(folder, 190, 266))
        cover.setStyleSheet(f'background:{_cover_bg_color()}; border-radius:8px;')
        layout.addWidget(cover)

        title = StrongBodyLabel('', self)
        title.setWordWrap(True)
        title.setFixedHeight(40)
        title.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        title.setText(_elide_to_lines(title, folder['title'] or '', 190, 2))
        title.setToolTip(folder['title'] or '')
        layout.addWidget(title)

        footer = QHBoxLayout()
        footer.setSpacing(4)
        total = int(folder['item_count'] or 0)
        read = min(total, int(folder['read_count'] or 0))
        stats = CaptionLabel(_count_text(folder['media_type'], read, total), self)
        stats.setTextColor('#57534e', '#b9b5aa')
        layout.addWidget(stats)
        progress = QProgressBar(self)
        progress.setFixedHeight(5)
        progress.setRange(0, max(1, total))
        progress.setValue(read)
        progress.setTextVisible(False)
        progress.setStyleSheet(progress_style())
        progress.setVisible(total > 0)
        self.progress_bar = progress
        layout.addWidget(progress)
        if total and read == total:
            done_lbl = CaptionLabel('已完成', self)
            done_lbl.setTextColor('#4f7d3a', '#7fae68')
            footer.addWidget(done_lbl)
        footer.addStretch(1)
        delete_button = TransparentToolButton(FluentIcon.DELETE, self)
        delete_button.setIconSize(QSize(12, 12))
        delete_button.setFixedSize(24, 24)
        delete_button.setToolTip('删除计划')
        delete_button.clicked.connect(
            lambda: self.delete_requested.emit(int(folder['id']))
        )
        footer.addWidget(delete_button)
        layout.addLayout(footer)

    def _apply_theme(self, *_) -> None:
        self.setStyleSheet(surface_style('planFolderCard', 12))
        self.progress_bar.setStyleSheet(progress_style())

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.open_requested.emit(int(self.folder['id']))
        super().mouseReleaseEvent(event)


class PlanFolderDialog(MessageBoxBase):
    def __init__(self, db: Database, media_type: str, folder=None, parent=None):
        super().__init__(parent)
        self.db = db
        self.media_type = media_type
        self.folder = folder
        self.folder_id = int(folder['id']) if folder else 0
        self.widget.setMinimumWidth(520)
        self.yesButton.setText('保存')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(SubtitleLabel(
            '重命名计划' if folder else '新建计划', self
        ))
        hint = CaptionLabel('每个计划是一个文件夹，条目添加后可以单独排序和删除。', self)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)

        self.viewLayout.addWidget(BodyLabel('计划名称', self))
        self.title_edit = LineEdit(self)
        self.title_edit.setPlaceholderText('例如：2026 年想读、科幻补完计划')
        self.title_edit.setClearButtonEnabled(True)
        if folder:
            self.title_edit.setText(folder['title'] or '')
        self.viewLayout.addWidget(self.title_edit)

        self.viewLayout.addWidget(BodyLabel('备注（可选）', self))
        self.note_edit = LineEdit(self)
        self.note_edit.setPlaceholderText('这个计划的说明')
        self.note_edit.setClearButtonEnabled(True)
        if folder:
            self.note_edit.setText(folder['note'] or '')
        self.viewLayout.addWidget(self.note_edit)

    def validate(self) -> bool:
        title = self.title_edit.text().strip()
        if not title:
            InfoBar.error('缺少名称', '请输入计划名称。', parent=self, position=InfoBarPosition.TOP)
            return False
        if self.folder_id:
            ok = self.db.update_plan_folder(self.folder_id, title, self.note_edit.text().strip())
        else:
            self.folder_id = self.db.add_plan_folder(
                self.media_type, title, self.note_edit.text().strip()
            ) or 0
            ok = bool(self.folder_id)
        if not ok:
            if self.db.find_deleted_plan_folder(self.media_type, title):
                InfoBar.warning('计划在回收站', '同名计划已被删除，请先在回收站恢复或彻底删除。',
                                parent=self, position=InfoBarPosition.TOP)
            else:
                InfoBar.warning('名称已存在', '同一类型下已有同名计划，请换一个名称。',
                                parent=self, position=InfoBarPosition.TOP)
            return False
        return True


class PlanRow(QFrame):
    delete_requested = Signal(int)
    open_requested = Signal(object)

    def _open_top250(self) -> None:
        from app.ui.dialogs import open_top250
        open_top250(self.window(), self.item['media_type'],
                    str(self.item['subject_id']),
                    db=getattr(self, '_database', None))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        QTimer.singleShot(0, self._reelide)

    def _reelide(self) -> None:
        try:
            title = getattr(self, '_title_label', None)
            if title is not None:
                # 标题紧贴徽标：先按行宽给标题一个上限，再把文本省略到该宽度。
                limit = int(self.width() * 0.55) if self.width() else 0
                if limit >= 80:
                    title.setMaximumWidth(limit)
                    title.setText(QFontMetrics(title.font()).elidedText(
                        self._title_text, Qt.ElideRight, limit))
            note = getattr(self, '_note_label', None)
            if note is not None and note.width() > 80:
                _elide_to_lines(note, self._note_text, note.width(), 2)
        except RuntimeError:
            pass

    def __init__(self, position: int, item, stats_text: str = '', parent=None):
        super().__init__(parent)
        self.item = item
        self.setObjectName('planRow')
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip('点击查看条目详情')
        self.setStyleSheet(surface_style('planRow', 10))
        connect_theme_weak(self)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 14, 10)
        layout.setSpacing(12)

        index = CaptionLabel(f'{position:02d}', self)
        self.index_label = index
        index.setFixedWidth(28)
        bold = index.font()
        bold.setBold(True)
        index.setFont(bold)
        index.setTextColor('#b07c20', '#e5b45f')
        layout.addWidget(index, 0, Qt.AlignVCenter)

        cover = QLabel(self)
        cover.setFixedSize(66, 94)
        cover.setAlignment(Qt.AlignCenter)
        cover.setPixmap(_cover_pixmap(item['cover_path'] or '', 66, 94, fill=True))
        cover.setStyleSheet(f'background:{_cover_bg_color()}; border-radius:6px;')
        layout.addWidget(cover)

        info = QVBoxLayout()
        info.setSpacing(4)
        title = StrongBodyLabel('', self)
        metrics = QFontMetrics(title.font())
        self._title_label = title
        self._title_text = display_title(item['title'] or '')
        title.setText(metrics.elidedText(self._title_text, Qt.ElideRight, 620))
        title.setToolTip(item['title'] or '')
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        title_row.addWidget(title)
        top_rank = rank_of(item['media_type'], item['subject_id'])
        if top_rank:
            badge = BadgeLabel('TOP250', self)
            badge.setToolTip(f'豆瓣 Top250 第 {top_rank} 名（点击查看榜单）')
            badge.clicked.connect(self._open_top250)
            title_row.addWidget(badge, 0, Qt.AlignVCenter)
        title_row.addStretch(1)
        info.addLayout(title_row)
        source_text = SOURCE_LABELS.get(item['source'], item['source'] or '计划')
        if stats_text:
            meta_label = CaptionLabel(stats_text, self)
            meta_label.setTextColor('#5f6b7a', '#8d95a5')
            info.addWidget(meta_label)
        read_comment = (item['read_comment'] or '').strip() if 'read_comment' in item.keys() else ''
        note_text = item['note'] or read_comment or item_summary(item)
        if note_text:
            note = CaptionLabel('', self)
            note.setWordWrap(True)
            _elide_to_lines(note, note_text, 620, 2)
            note.setTextColor('#7a7466', '#c9c5bb')
            self._note_label = note
            self._note_text = note_text
            info.addWidget(note)
        info.addStretch(1)
        footer = QHBoxLayout()
        footer.setSpacing(4)
        source_lbl = CaptionLabel(source_text, self)
        source_lbl.setTextColor('#b07c20', '#e5b45f')
        footer.addWidget(source_lbl)
        delete_button = TransparentToolButton(FluentIcon.DELETE, self)
        delete_button.setFixedSize(20, 20)
        delete_button.setIconSize(QSize(12, 12))
        delete_button.setToolTip('从计划中移除')
        delete_button.clicked.connect(lambda: self.delete_requested.emit(int(item['id'])))
        footer.addWidget(delete_button)
        footer.addStretch(1)
        info.addLayout(footer)

        info_row = QHBoxLayout()
        info_row.setSpacing(14)
        info_row.addLayout(info, 1)
        if item['is_read']:
            stamp = ReadStamp(
                item['media_type'], item['read_date'] or '', item['read_rating'] or 0, 92, self
            )
            info_row.addWidget(stamp, 0, Qt.AlignVCenter)
        layout.addLayout(info_row, 1)

        QTimer.singleShot(0, self._reelide)

    def set_position(self, position: int) -> None:
        self.index_label.setText(f'{position:02d}')

    def _apply_theme(self, *_) -> None:
        self.setStyleSheet(surface_style('planRow', 10))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.open_requested.emit(self.item)
        super().mouseReleaseEvent(event)


class _SearchEdit(LineEdit):
    """搜索框：回车只结束输入，避免误触发对话框的「添加选中」按钮。"""

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Return, Qt.Key_Enter):
            event.accept()
            return
        super().keyPressEvent(event)


class PlanCandidateRow(QWidget):
    """添加条目弹窗中的一行；已加入计划的条目会被锁定并给出提示。"""

    toggled = Signal(int, bool)

    def __init__(self, item_id: int, title: str, meta_text: str, meta_color: str,
                 hint_text: str, checked: bool, locked: bool, keyword: str = '',
                 snippet: str = '', parent=None):
        super().__init__(parent)
        self.item_id = int(item_id)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        self.checkbox = CheckBox('', self)
        self.checkbox.setFixedWidth(28)
        self.checkbox.setChecked(checked and not locked)
        self.checkbox.setEnabled(not locked)
        self.checkbox.checkStateChanged.connect(self._on_state)
        head.addWidget(self.checkbox, 0, Qt.AlignVCenter)
        self.title_label = BodyLabel(self)
        self.title_label.setWordWrap(False)
        self.title_label.setToolTip(title)
        self.title_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        if keyword:
            self.title_label.setTextFormat(Qt.RichText)
            self.title_label.setText(_highlight_html(title, keyword))
        else:
            self.title_label.setTextFormat(Qt.PlainText)
            self.title_label.setText(title)
        if locked:
            self.title_label.setTextColor('#8d95a5', '#7d8694')
        else:
            self.title_label.setCursor(Qt.PointingHandCursor)
        head.addWidget(self.title_label, 1)
        layout.addLayout(head)

        if meta_text:
            meta = CaptionLabel(meta_text, self)
            meta.setContentsMargins(36, 0, 0, 0)
            meta.setStyleSheet(f'color:{meta_color};')
            layout.addWidget(meta)
        if snippet:
            matched = CaptionLabel(self)
            matched.setTextFormat(Qt.RichText)
            matched.setText('简介：' + snippet)
            matched.setContentsMargins(36, 0, 0, 0)
            matched.setTextColor('#5f6b7a', '#8d95a5')
            layout.addWidget(matched)
        if hint_text:
            hint = CaptionLabel(hint_text, self)
            hint.setContentsMargins(36, 0, 0, 0)
            hint.setTextColor('#8d6a00', '#b98900') if locked else \
                hint.setTextColor('#5f6b7a', '#8d95a5')
            layout.addWidget(hint)

    def _on_state(self, state) -> None:
        self.toggled.emit(self.item_id, state == Qt.CheckState.Checked)

    def set_checked(self, checked: bool) -> None:
        self.checkbox.blockSignals(True)
        self.checkbox.setChecked(checked)
        self.checkbox.blockSignals(False)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self.checkbox.isEnabled():
                self.checkbox.toggle()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class AddWishDialog(MessageBoxBase):
    def __init__(self, db: Database, media_type: str, folder_id: int, parent=None):
        super().__init__(parent)
        self.db = db
        self.media_type = media_type
        self.folder_id = folder_id
        self._checked: set[int] = set()
        self._keyword = ''
        self.widget.setMinimumWidth(720)
        self.yesButton.setText('添加选中')
        self.cancelButton.setText('取消')
        label = '想看' if media_type == 'movie' else '想读'
        self.viewLayout.addWidget(SubtitleLabel(f'从{label}添加到计划', self))
        hint = CaptionLabel('勾选要加入当前计划的条目；已在当前计划中的条目不可重复添加。', self)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)

        self.all_rows = db.list_records(media_type, status='wish')
        self.rows_by_id = {int(row['id']): row for row in self.all_rows}
        self.existing = db.plan_subject_ids(media_type, folder_id)
        self.other_folders = db.plan_subject_folders(media_type)
        self.read_ids = db.done_subject_ids(media_type)

        self.search_edit = _SearchEdit(self)
        self.search_edit.setPlaceholderText('搜索标题 / 简介')
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedHeight(34)
        search_edit_style(self.search_edit)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._rebuild_items)
        self.search_edit.textChanged.connect(self._on_search)
        self.viewLayout.addWidget(self.search_edit)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFixedHeight(360)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet('QScrollArea{background:transparent;border:none;}')
        self.container = QWidget()
        self.container.setStyleSheet('background:transparent;')
        self.items_layout = QVBoxLayout(self.container)
        self.items_layout.setContentsMargins(2, 8, 2, 0)
        self.items_layout.setSpacing(10)
        scroll.setWidget(self.container)
        self.viewLayout.addWidget(scroll)
        self._rebuild_items()

    def _on_search(self, text: str) -> None:
        self._keyword = (text or '').strip().lower()
        if not self._keyword:
            self._search_timer.stop()
            self._rebuild_items()
        else:
            self._search_timer.start()

    def _matches(self, title: str, intro: str = '') -> bool:
        if not self._keyword:
            return True
        return (self._keyword in (title or '').lower()
                or self._keyword in (intro or '').lower())

    def _plan_hint(self, subject_id: str, locked: bool) -> str:
        if locked:
            return '已在当前计划中，不可重复添加'
        titles = self.other_folders.get(subject_id, [])
        if not titles:
            return ''
        if len(titles) > 1:
            return f'已在「{titles[0]}」等 {len(titles)} 个计划中'
        return f'已在「{titles[0]}」计划中'

    def _clear(self) -> None:
        while self.items_layout.count():
            item = self.items_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.hide()
                widget.deleteLater()

    def _rebuild_items(self) -> None:
        self._clear()
        rows = [row for row in self.all_rows
                if self._matches(row['title'], row['intro'])]
        if not self.all_rows:
            self.items_layout.addWidget(
                BodyLabel('没有可添加的想读/想看记录。', self.container)
            )
        elif not rows:
            self.items_layout.addWidget(BodyLabel('没有匹配的条目。', self.container))
        for row in rows:
            record_id = int(row['id'])
            subject_id = str(row['subject_id'])
            locked = subject_id in self.existing
            is_read = subject_id in self.read_ids
            meta_parts = [
                _read_text(row['media_type'], is_read),
                row['effective_date'] or row['marked_date'] or '未设置',
            ]
            if row['media_type'] == 'book':
                meta_parts.append(book_stats_text_full(
                    row['subject_id'], int(row['word_count'] or 0)
                ))
            elif row['media_type'] == 'movie':
                meta_parts.append(movie_stats_text(row['intro'] or '', row['subject_id']))
            widget = PlanCandidateRow(
                record_id, row['title'], ' · '.join(meta_parts),
                '#7fae68' if is_read else '#d98a4a',
                self._plan_hint(subject_id, locked),
                record_id in self._checked, locked,
                keyword=self._keyword,
                snippet=_search_snippet(row['title'], row['intro'], self._keyword),
                parent=self.container,
            )
            widget.toggled.connect(self._on_toggled)
            self.items_layout.addWidget(widget)
        self.items_layout.addStretch(1)

    def _on_toggled(self, item_id: int, checked: bool) -> None:
        if checked:
            self._checked.add(item_id)
        else:
            self._checked.discard(item_id)

    def validate(self) -> bool:
        selected = [self.rows_by_id[item_id] for item_id in self._checked
                    if item_id in self.rows_by_id]
        for row in selected:
            if str(row['subject_id']) in self.existing:
                continue
            self.db.add_plan_item({
                'media_type': self.media_type,
                'subject_id': row['subject_id'],
                'title': row['title'],
                'url': row['url'],
                'cover_url': row['cover_url'],
                'cover_path': row['cover_path'],
                'source': 'wish',
                'source_id': row['id'],
            }, folder_id=self.folder_id)
        return True


class AddDoulistDialog(MessageBoxBase):
    def __init__(self, db: Database, media_type: str, folder_id: int, parent=None):
        super().__init__(parent)
        self.db = db
        self.media_type = media_type
        self.folder_id = folder_id
        self.current_doulist = None
        self._checked: set[int] = set()
        self._widgets: dict[int, PlanCandidateRow] = {}
        self._items_by_id: dict[int, object] = {}
        self._keyword = ''
        self.word_counts = db.word_count_map('book', include_items=True)
        self.movie_intros = db.intro_map('movie')
        self.existing = db.plan_subject_ids(media_type, folder_id)
        self.other_folders = db.plan_subject_folders(media_type)
        self.widget.setMinimumWidth(760)
        self.yesButton.setText('添加选中')
        self.cancelButton.setText('取消')
        self.viewLayout.addWidget(SubtitleLabel('从豆列添加到计划', self))
        hint = CaptionLabel(
            '选择豆列后勾选条目，可一键全选；只显示与当前计划类型一致的条目，'
            '已在当前计划中的条目不可重复添加。', self
        )
        hint.setTextColor('#5f6b7a', '#8d95a5')
        self.viewLayout.addWidget(hint)

        self.doulist_combo = ComboBox(self)
        self._lists = [row for row in db.list_doulists()
                       if row['media_type'] in (media_type, 'mixed')]
        for row in self._lists:
            self.doulist_combo.addItem(row['title'], userData=int(row['id']))
        if not self._lists:
            self.doulist_combo.addItem('暂无可用豆列')
            self.doulist_combo.setEnabled(False)
        self.doulist_combo.currentIndexChanged.connect(self._on_doulist_changed)
        list_row = QHBoxLayout()
        list_row.setSpacing(10)
        list_row.addWidget(self.doulist_combo, 1)
        self.search_edit = _SearchEdit(self)
        self.search_edit.setPlaceholderText('搜索标题 / 简介')
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedWidth(200)
        self.search_edit.setFixedHeight(34)
        search_edit_style(self.search_edit)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._rebuild_items)
        self.search_edit.textChanged.connect(self._on_search)
        list_row.addWidget(self.search_edit)
        self.select_all = CheckBox('全选', self)
        self.select_all.checkStateChanged.connect(self._set_all_checked)
        self.select_all.setEnabled(False)
        list_row.addWidget(self.select_all)
        self.viewLayout.addLayout(list_row)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFixedHeight(360)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet('QScrollArea{background:transparent;border:none;}')
        self.container = QWidget()
        self.container.setStyleSheet('background:transparent;')
        self.items_layout = QVBoxLayout(self.container)
        self.items_layout.setContentsMargins(2, 8, 2, 0)
        self.items_layout.setSpacing(10)
        scroll.setWidget(self.container)
        self.viewLayout.addWidget(scroll)
        self._rebuild_items()

    def _on_search(self, text: str) -> None:
        self._keyword = (text or '').strip().lower()
        if not self._keyword:
            self._search_timer.stop()
            self._rebuild_items()
        else:
            self._search_timer.start()

    def _matches(self, title: str, intro: str = '') -> bool:
        if not self._keyword:
            return True
        return (self._keyword in (title or '').lower()
                or self._keyword in (intro or '').lower())

    def _plan_hint(self, subject_id: str, locked: bool) -> str:
        if locked:
            return '已在当前计划中，不可重复添加'
        titles = self.other_folders.get(subject_id, [])
        if not titles:
            return ''
        if len(titles) > 1:
            return f'已在「{titles[0]}」等 {len(titles)} 个计划中'
        return f'已在「{titles[0]}」计划中'

    def _on_doulist_changed(self) -> None:
        self._checked.clear()
        self._rebuild_items()

    def _clear(self) -> None:
        while self.items_layout.count():
            item = self.items_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.hide()
                widget.deleteLater()
        self._widgets.clear()

    def _rebuild_items(self) -> None:
        self._clear()
        self._items_by_id.clear()
        index = self.doulist_combo.currentIndex()
        if index < 0 or index >= len(self._lists):
            self.current_doulist = None
            return
        self.current_doulist = self._lists[index]
        items = [item for item in self.db.doulist_items(int(self.current_doulist['id']))
                 if item['media_type'] == self.media_type]
        self._items_by_id = {int(item['id']): item for item in items}
        rows = [item for item in items
                if self._matches(item['title'], item['intro'])]
        if not rows:
            text = ('这个豆列没有可添加的条目。' if not items else '没有匹配的条目。')
            self.items_layout.addWidget(BodyLabel(text, self.container))
        for item in rows:
            subject_id = str(item['subject_id'])
            locked = subject_id in self.existing
            meta_parts = [_read_text(item['media_type'], item['is_read'])]
            if item['media_type'] == 'book':
                meta_parts.append(book_stats_text_full(
                    item['subject_id'], self.word_counts.get(subject_id, 0)
                ))
            elif item['media_type'] == 'movie':
                intro = item['intro'] or self.movie_intros.get(subject_id, '')
                meta_parts.append(movie_stats_text(intro, item['subject_id']))
            if item['intro']:
                meta_parts.append(item['intro'][:80])
            widget = PlanCandidateRow(
                int(item['id']), item['title'], ' · '.join(meta_parts),
                '#7fae68' if item['is_read'] else '#d98a4a',
                self._plan_hint(subject_id, locked),
                int(item['id']) in self._checked, locked,
                keyword=self._keyword,
                snippet=_search_snippet(item['title'], item['intro'], self._keyword),
                parent=self.container,
            )
            widget.toggled.connect(self._on_toggled)
            self._widgets[int(item['id'])] = widget
            self.items_layout.addWidget(widget)
        self.items_layout.addStretch(1)
        self._sync_select_all()

    def _on_toggled(self, item_id: int, checked: bool) -> None:
        if checked:
            self._checked.add(item_id)
        else:
            self._checked.discard(item_id)
        self._sync_select_all()

    def _sync_select_all(self) -> None:
        enabled = [widget for widget in self._widgets.values()
                   if widget.checkbox.isEnabled()]
        self.select_all.blockSignals(True)
        self.select_all.setChecked(
            bool(enabled) and all(widget.checkbox.isChecked() for widget in enabled)
        )
        self.select_all.blockSignals(False)
        self.select_all.setEnabled(bool(enabled))

    def _set_all_checked(self, state) -> None:
        checked = state == Qt.CheckState.Checked
        for item_id, widget in self._widgets.items():
            if not widget.checkbox.isEnabled():
                continue
            widget.set_checked(checked)
            if checked:
                self._checked.add(item_id)
            else:
                self._checked.discard(item_id)

    def validate(self) -> bool:
        if not self.current_doulist:
            return True
        selected = [self._items_by_id[item_id] for item_id in self._checked
                    if item_id in self._items_by_id]
        for item in selected:
            if str(item['subject_id']) in self.existing:
                continue
            self.db.add_plan_item({
                'media_type': self.media_type,
                'subject_id': item['subject_id'],
                'title': item['title'],
                'url': item['url'],
                'cover_url': item['cover_url'],
                'cover_path': item['cover_path'],
                'source': 'doulist',
                'source_id': self.current_doulist['douban_id'],
            }, folder_id=self.folder_id)
        return True


class PlanPage(QWidget):
    record_changed = Signal(str)

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setObjectName('planPage')
        self.media_type = 'movie'
        self._folders = []
        self._current_folder_id = 0
        self.rows = []
        self._dirty = False
        # 计划卡片分批创建，避免一次性建完卡住页面切换。
        self._folder_queue: list = []
        self._folder_flow = None
        self._folder_parent = None
        self._folder_generation = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 26, 20, 26)
        root.setSpacing(12)
        header = QHBoxLayout()
        header.setContentsMargins(12, 0, 12, 0)
        title_box = QVBoxLayout()
        title_box.setSpacing(3)
        title_box.addWidget(TitleLabel('计划', self))
        subtitle = BodyLabel('每个计划是一个文件夹，里面放具体的书或影视；可分别排序和删除。', self)
        subtitle.setTextColor('#5f6b7a', '#8d95a5')
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)
        self.count_label = StrongBodyLabel('共 0 个计划', self)
        self.count_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.count_label)
        self.type_switch = SegmentedSwitch(
            '观影计划', '读书计划', 'movie', 'book', 210, 'planTypeSwitch', self
        )
        self.type_switch.changed.connect(self._set_type)
        if not db.list_plan_folders('movie') and db.list_plan_folders('book'):
            self.media_type = 'book'
            self.type_switch.book_button.setChecked(True)
        header.addWidget(self.type_switch)
        self.new_button = primary_button(FluentIcon.ADD, '新建计划', self)
        self.new_button.clicked.connect(self.create_folder)
        header.addWidget(self.new_button)
        root.addLayout(header)

        self.stack = QStackedWidget(self)
        self.outer_page = self._build_outer_page()
        self.detail_page = self._build_detail_page()
        self.stack.addWidget(self.outer_page)
        self.stack.addWidget(self.detail_page)
        root.addWidget(self.stack, 1)
        # 首次显示时再加载计划，避免启动阶段无谓构建。
        self._dirty = True

    def _build_outer_page(self) -> QWidget:
        page = QWidget(self)
        page.setStyleSheet('background:transparent;')
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        self.outer_scroll = SmoothScrollArea(page)
        self.outer_scroll.setWidgetResizable(True)
        self.outer_scroll.enableTransparentBackground()
        self.outer_scroll.setFrameShape(QFrame.NoFrame)
        self.outer_container = QWidget()
        self.outer_container.setStyleSheet('background:transparent;')
        self.outer_layout = QVBoxLayout(self.outer_container)
        self.outer_layout.setContentsMargins(0, 6, 16, 20)
        self.outer_layout.setSpacing(14)
        self.outer_layout.addStretch(1)
        self.outer_scroll.setWidget(self.outer_container)
        layout.addWidget(self.outer_scroll)
        return page

    def _build_detail_page(self) -> QWidget:
        page = QWidget(self)
        page.setStyleSheet('background:transparent;')
        layout = QVBoxLayout(page)
        layout.setContentsMargins(12, 0, 12, 0)
        layout.setSpacing(10)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.back_button = TransparentToolButton(FluentIcon.LEFT_ARROW, page)
        self.back_button.setToolTip('返回计划列表')
        self.back_button.clicked.connect(self._on_back_clicked)
        bar.addWidget(self.back_button)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.detail_title = TitleLabel('计划', page)
        self.detail_meta = CaptionLabel('', page)
        self.detail_meta.setTextColor('#4b5563', '#b9b5aa')
        title_box.addWidget(self.detail_title)
        title_box.addWidget(self.detail_meta)
        self.detail_progress = QProgressBar(page)
        self.detail_progress.setFixedWidth(280)
        self.detail_progress.setFixedHeight(7)
        self.detail_progress.setTextVisible(False)
        self.detail_progress.setStyleSheet(progress_style())
        title_box.addWidget(self.detail_progress)
        bar.addLayout(title_box)
        bar.addStretch(1)
        self.rename_button = PushButton('重命名', page)
        self.rename_button.clicked.connect(self.rename_folder)
        bar.addWidget(self.rename_button)
        self.delete_folder_button = PushButton('删除当前计划', page)
        self.delete_folder_button.clicked.connect(lambda: self.delete_folder())
        bar.addWidget(self.delete_folder_button)
        self.wish_button = PushButton(FluentIcon.ADD, '从想读/想看添加', page)
        self.wish_button.clicked.connect(self.add_from_wish)
        bar.addWidget(self.wish_button)
        self.doulist_button = primary_button(FluentIcon.ALBUM, '从豆列添加', page)
        self.doulist_button.clicked.connect(self.add_from_doulist)
        bar.addWidget(self.doulist_button)
        self.export_button = PushButton(FluentIcon.SAVE, '导出 PNG', page)
        self.export_button.setToolTip('把当前计划整体导出为 PNG 图片')
        self.export_button.clicked.connect(self.export_png)
        bar.addWidget(self.export_button)
        layout.addLayout(bar)

        self.detail_scroll = SmoothScrollArea(page)
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.enableTransparentBackground()
        self.detail_scroll.setFrameShape(QFrame.NoFrame)
        self.detail_container = QWidget()
        self.detail_container.setStyleSheet('background:transparent;')
        self.detail_layout = QVBoxLayout(self.detail_container)
        self.detail_layout.setContentsMargins(0, 6, 16, 20)
        self.detail_layout.setSpacing(8)
        self.detail_layout.addStretch(1)
        self.detail_scroll.setWidget(self.detail_container)
        layout.addWidget(self.detail_scroll, 1)
        self._drag = DragReorderController(
            self.detail_container, self.detail_layout, self._on_items_reordered, self,
            scroll_area=self.detail_scroll)
        return page

    def _clear_layout(self, layout) -> None:
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.hide()
                widget.deleteLater()

    def _current_folder(self):
        return next((folder for folder in self._folders
                     if int(folder['id']) == int(self._current_folder_id)), None)

    def _reload_folders(self) -> None:
        self._folders = self.db.list_plan_folders(self.media_type)
        total_items = sum(int(folder['item_count']) for folder in self._folders)
        total_read = sum(min(int(folder['item_count']), int(folder['read_count'] or 0))
                         for folder in self._folders)
        self.count_label.setText(
            f'共 {len(self._folders)} 个计划 · '
            + _count_text(self.media_type, total_read, total_items)
        )
        self._build_outer_grid()

    def _build_outer_grid(self) -> None:
        if getattr(self, '_folder_drag', None) is not None:
            self._folder_drag.clear()
        self._clear_layout(self.outer_layout)
        self._folder_cards = []
        # 停掉上一轮还在排队建卡的批次。
        self._folder_generation += 1
        self._folder_queue = []
        if self._folders:
            total_items = sum(int(folder['item_count']) for folder in self._folders)
            total_read = sum(min(int(folder['item_count']), int(folder['read_count'] or 0))
                             for folder in self._folders)
            info = CaptionLabel(
                f'{"观影计划" if self.media_type == "movie" else "读书计划"} · '
                f'共 {len(self._folders)} 个计划 · '
                + _count_text(self.media_type, total_read, total_items)
                + ' · 拖拽卡片可调整顺序',
                self.outer_container,
            )
            info.setTextColor('#5f6b7a', '#8d95a5')
            info.setContentsMargins(12, 0, 12, 0)
            self.outer_layout.addWidget(info)
            grid = QWidget(self.outer_container)
            grid.setStyleSheet('background:transparent;')
            flow = FlowLayout(grid, needAni=False, isTight=False)
            flow.setContentsMargins(12, 4, 12, 4)
            flow.setHorizontalSpacing(14)
            flow.setVerticalSpacing(14)
            self._folder_flow = flow
            self._folder_parent = grid
            self._folder_drag = DragReorderController(
                grid, flow, self._on_folders_reordered, self,
                scroll_area=self.outer_scroll, mode='flow')
            # 计划卡片带封面合成，全部同步建完会卡住页面切换，这里分批建。
            self._folder_queue = list(self._folders)
            self._pump_folders()
            self.outer_layout.addWidget(grid)
        else:
            empty = BodyLabel('还没有计划，点击右上角「新建计划」创建一个文件夹。',
                              self.outer_container)
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet('color:#8d95a5; padding:70px 0;')
            self.outer_layout.addWidget(empty)
        self.outer_layout.addStretch(1)
        self.outer_scroll.verticalScrollBar().setValue(0)

    _FOLDER_BATCH = 6

    def _pump_folders(self) -> None:
        """分批创建计划卡片，每批建完让出事件循环，避免切换页面时整帧卡住。"""
        if not self.isVisible():
            return
        generation = self._folder_generation
        budget = self._FOLDER_BATCH
        while budget > 0 and self._folder_queue:
            folder = self._folder_queue.pop(0)
            card = PlanFolderCard(folder, self._folder_parent)
            card.open_requested.connect(self.show_detail)
            card.delete_requested.connect(self.delete_folder)
            self._folder_flow.addWidget(card)
            self._folder_cards.append(card)
            budget -= 1
        if self._folder_queue:
            QTimer.singleShot(
                0, lambda: self._folder_generation == generation and self._pump_folders())
        else:
            drag = getattr(self, '_folder_drag', None)
            if drag is not None:
                drag.set_rows([(card, int(card.folder['id']))
                               for card in self._folder_cards])

    def _build_detail(self) -> None:
        self.rows = []
        folder = self._current_folder()
        if not folder:
            self.show_outer()
            return
        note = folder['note'] or ''
        total = int(folder['item_count'] or 0)
        read = min(total, int(folder['read_count'] or 0))
        meta = (_count_text(self.media_type, read, total)
                + (f' · {note}' if note else '')
                + ' · 拖拽条目可调整顺序')
        self.detail_title.setText(folder['title'])
        self.detail_meta.setText(meta)
        self.detail_progress.setRange(0, max(1, total))
        self.detail_progress.setValue(read)
        self.detail_progress.setVisible(total > 0)
        self._drag.clear()
        self._clear_layout(self.detail_layout)
        items = self.db.list_plan_items(self.media_type, int(folder['id']))
        if not items:
            empty = BodyLabel('这个计划还是空的，从想读/想看或豆列里添加条目。',
                              self.detail_container)
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet('color:#8d95a5; padding:60px 0;')
            self.detail_layout.addWidget(empty)
            self._drag.clear()
        else:
            word_counts = self.db.word_count_map('book', include_items=True)
            movie_intros = self.db.intro_map('movie')
            existing = {(r['media_type'], str(r['subject_id']))
                        for r in self.db.list_all_records()}
            drag_rows = []
            for position, item in enumerate(items, 1):
                stats = ''
                if item['media_type'] == 'book':
                    stats = book_item_stats(
                        item['subject_id'], word_counts.get(str(item['subject_id']), 0)
                    )
                elif item['media_type'] == 'movie':
                    stats = movie_item_stats(
                        movie_intros.get(str(item['subject_id']), ''), item['subject_id'],
                        0, item['release_date'] or '',
                    )
                else:
                    stats = ''
                if not int(item['read_rating'] or 0):
                    douban_score = community_rating(item['media_type'], item['subject_id'])
                    if douban_score > 0:
                        stats = (f'{stats} · 豆瓣 {douban_score:.1f}' if stats
                                 else f'豆瓣 {douban_score:.1f}')
                row = PlanRow(position, item, stats, self.detail_container)
                row._database = self.db
                row.delete_requested.connect(self.delete_item)
                row.open_requested.connect(self.open_item)
                if (item['media_type'], str(item['subject_id'])) in existing:
                    row.setToolTip('点击查看记录详情')
                else:
                    row.setToolTip('点击查看条目详情')
                self.detail_layout.addWidget(row)
                self.rows.append(row)
                drag_rows.append((row, int(item['id'])))
            self._drag.set_rows(drag_rows)
            self._drag.set_enabled(True)
        self.detail_layout.addStretch(1)
        self.detail_scroll.verticalScrollBar().setValue(0)

    def _on_items_reordered(self, keys) -> None:
        self.db.reorder_plan_items(keys)
        mapping = {key: widget for widget, key in self._drag.rows}
        ordered = [(mapping[key], key) for key in keys if key in mapping]
        if not ordered:
            return
        self.detail_container.setUpdatesEnabled(False)
        try:
            for index, (widget, _key) in enumerate(ordered, 1):
                self.detail_layout.insertWidget(index - 1, widget)
                if isinstance(widget, PlanRow):
                    widget.set_position(index)
            self._drag.set_rows(ordered)
        finally:
            self.detail_container.setUpdatesEnabled(True)
            self.detail_container.update()

    def _on_folders_reordered(self, keys) -> None:
        self.db.reorder_plan_folders(keys)
        cards = {int(card.folder['id']): card for card in self._folder_cards}
        ordered = [cards[key] for key in keys if key in cards]
        if not ordered or self._folder_flow is None:
            return
        parent = self._folder_flow.parentWidget()
        if parent is not None:
            parent.setUpdatesEnabled(False)
        try:
            for card in self._folder_cards:
                self._folder_flow.removeWidget(card)
            for card in ordered:
                self._folder_flow.addWidget(card)
            self._folder_cards = ordered
            order = {key: index for index, key in enumerate(keys)}
            self._folders.sort(key=lambda row: order.get(int(row['id']), 1 << 30))
            self._folder_flow.invalidate()
            self._folder_flow.setGeometry(self._folder_flow.geometry())
            self._folder_drag.set_rows(
                [(card, int(card.folder['id'])) for card in ordered])
        finally:
            if parent is not None:
                parent.setUpdatesEnabled(True)
                parent.update()

    def refresh(self) -> None:
        self._dirty = False
        self._reload_folders()
        if self._current_folder_id and self._current_folder():
            self._build_detail()
            self.stack.setCurrentWidget(self.detail_page)
        else:
            self._current_folder_id = 0
            self.show_outer()

    def mark_dirty(self) -> None:
        self._dirty = True

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._dirty:
            self.refresh()
        if self._folder_queue:
            # 上次切走时没建完，这里接着补。
            self._pump_folders()

    def _set_type(self, media_type: str) -> None:
        self.media_type = media_type
        self._current_folder_id = 0
        self.show_outer()
        self.refresh()

    def show_detail(self, folder_id: int) -> None:
        self._current_folder_id = int(folder_id)
        self._build_detail()
        self.stack.setCurrentWidget(self.detail_page)

    def _on_back_clicked(self) -> None:
        self.show_outer()
        self.refresh()

    def show_outer(self) -> None:
        self.stack.setCurrentWidget(self.outer_page)

    def create_folder(self) -> None:
        dialog = PlanFolderDialog(self.db, self.media_type, parent=self.window())
        if dialog.exec() and dialog.folder_id:
            self._current_folder_id = dialog.folder_id
            self.refresh()

    def rename_folder(self) -> None:
        folder = self._current_folder()
        if not folder:
            return
        dialog = PlanFolderDialog(self.db, self.media_type, folder, self.window())
        if dialog.exec():
            self.refresh()

    def delete_folder(self, folder_id=None) -> None:
        if folder_id is None:
            folder = self._current_folder()
        else:
            folder = next((item for item in self._folders if int(item['id']) == int(folder_id)), None)
        if not folder:
            return
        target_id = int(folder['id'])
        box = MessageBox(
            '删除计划',
            f'将「{folder["title"]}」及其中的 {folder["item_count"]} 条条目移到回收站？\n'
            '可在回收站中恢复或彻底删除。',
            self.window(),
        )
        box.yesButton.setText('删除')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        self.db.delete_plan_folder(target_id)
        if int(self._current_folder_id) == target_id:
            self._current_folder_id = 0
        self.refresh()

    def add_from_wish(self) -> None:
        folder = self._current_folder()
        if not folder:
            return
        dialog = AddWishDialog(self.db, self.media_type, int(folder['id']), self.window())
        if dialog.exec():
            self.refresh()

    def add_from_doulist(self) -> None:
        folder = self._current_folder()
        if not folder:
            return
        dialog = AddDoulistDialog(self.db, self.media_type, int(folder['id']), self.window())
        if dialog.exec():
            self.refresh()

    def export_png(self) -> None:
        folder = self._current_folder()
        if not folder:
            return
        PLANS_DIR.mkdir(parents=True, exist_ok=True)
        safe_title = re.sub(r'[\\/:*?"<>|]+', '_', folder['title'] or '').strip() or '计划'
        default_path = PLANS_DIR / f"{safe_title}_{datetime.now().strftime('%Y%m%d_%H%M')}.png"
        path, _ = QFileDialog.getSaveFileName(
            self, '导出计划 PNG', str(default_path), 'PNG 图片 (*.png)'
        )
        if not path:
            return
        if not path.lower().endswith('.png'):
            path += '.png'
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            from app.plan_export import export_plan_png

            result = export_plan_png(
                self.db, folder, self.media_type, Path(path),
                effective_name(self.db),
            )
        except Exception as exc:
            InfoBar.error('导出失败', str(exc), parent=self,
                          position=InfoBarPosition.TOP, duration=6000)
            return
        finally:
            QApplication.restoreOverrideCursor()
        InfoBar.success(
            '导出完成',
            f"已导出「{folder['title']}」共 {result['items']} 条到 {Path(result['path']).name}。",
            parent=self, position=InfoBarPosition.TOP, duration=6000,
        )

    def delete_item(self, item_id: int) -> None:
        box = MessageBox(
            '删除计划条目',
            '将这条记录移到回收站？\n可在回收站中恢复或彻底删除。',
            self.window(),
        )
        box.yesButton.setText('删除')
        box.cancelButton.setText('取消')
        if box.exec():
            scroll_value = self.detail_scroll.verticalScrollBar().value()
            self.db.remove_plan_item(item_id)
            self.refresh()
            # 刷新会重建列表并把滚动条重置到顶部，这里恢复到删除前的位置。
            self.detail_scroll.verticalScrollBar().setValue(scroll_value)

    def open_item(self, item) -> None:
        record = self.db.find_record_any(item['media_type'], str(item['subject_id']))
        if record is None:
            # 只加进了计划、记录里还没有：先看条目详情，别直接跳豆瓣。
            folder = self._current_folder()
            source = f'来自计划「{folder["title"]}」' if folder else '计划'
            open_item_detail(self.db, item, self.window(), source)
            return
        if open_record_detail(self.db, record, self.window()):
            self.refresh()
            self.record_changed.emit(record['media_type'])
