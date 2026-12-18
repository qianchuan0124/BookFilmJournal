from datetime import datetime

from PySide6.QtCore import QPoint, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QFrame, QGraphicsDropShadowEffect, QGridLayout,
    QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget,
)

from qfluentwidgets import (
    BodyLabel, CalendarPicker, CaptionLabel, ComboBox, FluentIcon, InfoBar,
    InfoBarPosition, LineEdit, MessageBox, PushButton, StrongBodyLabel,
    TitleLabel, TransparentToolButton, isDarkTheme,
)

from app.book_notes import count_book_notes, count_notes_by_title
from app.config import MEDIA_LABELS, MEDIA_NOUNS
from app.db import Database
from app.media_meta import load_book_meta, parse_pages
from app.ui.dialogs import (
    AddRecordDialog, CoverChangeDialog, EditRecordDialog, PlanFolderPickerDialog,
    RecordDetailDialog, SyncDialog, WordCountDialog,
)
from app.ui.record_card import RecordCard
from app.ui.scroll_area import SmoothScrollArea
from app.ui.segmented import SegmentedSwitch
from app.ui.styles import primary_button, search_edit_style


def _month_heading(month_str: str) -> str:
    try:
        year, month = month_str.split('-')[:2]
        return f'{int(year)} 年 {int(month)} 月'
    except (TypeError, ValueError):
        return '未设置日期'


def _month_key(date_str: str) -> str:
    text = str(date_str or '').strip()
    if len(text) >= 7 and text[4] == '-':
        return text[:7]
    return '未设置'


class RecordsPage(QWidget):
    synced = Signal(dict)
    record_changed = Signal(str)

    # 首次只加载首屏两列卡片，滚动到底部附近时再按页自动追加，避免一次性创建全部卡片导致卡顿。
    _INITIAL_CARDS = 12
    _PAGE_SIZE = 12
    _MICRO_BATCH = 2
    _LOAD_MORE_MARGIN = 720

    def __init__(self, db: Database, media_type: str, parent=None):
        super().__init__(parent)
        self.db = db
        self.media_type = media_type
        self.setObjectName(f'records{media_type.title()}')
        self.search_text = ''
        self._note_filter = 'all'
        self._saved_scroll = 0
        self._saved_height = 0
        self._had_search = False
        self._restore_scroll = 0
        self._pump_scheduled_for = None
        self._load_more_scheduled_for = None
        self._reflow_scheduled = False
        self.status = 'done'
        self.cards: list[RecordCard] = []
        self._groups = []
        self.empty_label = None
        self.views: dict[str, dict] = {}
        self.current_view = None
        self._dirty = False
        self._note_count_cache: dict[str, int] = {}
        self._restore_cards = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(32, 26, 32, 0)
        layout.setSpacing(12)

        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(3)
        self.title_label = TitleLabel(f'{MEDIA_LABELS[media_type]}记录', self)
        title_box.addWidget(self.title_label)
        header.addLayout(title_box)
        header.addStretch(1)
        done_text = '看过' if media_type == 'movie' else '读过'
        wish_text = '想看' if media_type == 'movie' else '想读'
        self.count_label = StrongBodyLabel('共 0 条', self)
        self.count_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.count_label)
        self.segment = SegmentedSwitch(done_text, wish_text, 'done', 'wish', 180, 'statusSwitch', self)
        self.segment.changed.connect(self._set_status)
        header.addWidget(self.segment)
        self.add_button = PushButton(FluentIcon.ADD, '新增', self)
        self.add_button.clicked.connect(self.add_record)
        header.addWidget(self.add_button)
        if media_type == 'book':
            self.words_button = PushButton(FluentIcon.DOCUMENT, '统计字数', self)
            self.words_button.clicked.connect(self.open_word_count)
            header.addWidget(self.words_button)
        self.sync_button = primary_button(FluentIcon.SYNC, '同步豆瓣', self)
        self.sync_button.clicked.connect(self.open_sync_dialog)
        header.addWidget(self.sync_button)
        layout.addLayout(header)

        search_row = QHBoxLayout()
        self.search_edit = LineEdit(self)
        self.search_edit.setPlaceholderText('搜索标题 / 短评')
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedWidth(300)
        self.search_edit.setFixedHeight(36)
        search_edit_style(self.search_edit)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._apply_search)
        self.search_edit.textChanged.connect(self._on_search)
        search_row.addWidget(self.search_edit)
        self.date_jump = CalendarPicker(self)
        self.date_jump.setFixedWidth(150)
        self.date_jump.setFixedHeight(36)
        self.date_jump.setText('跳转到日期')
        self.date_jump.setToolTip('选择日期后滚动到对应的时间分组')
        self.date_jump.dateChanged.connect(self._jump_to_date)
        search_row.addWidget(self.date_jump)
        self.note_filter_combo = None
        if media_type == 'book':
            self.note_filter_combo = ComboBox(self)
            self.note_filter_combo.setFixedWidth(148)
            self.note_filter_combo.setFixedHeight(36)
            self.note_filter_combo.setToolTip('按是否有读书笔记筛选')
            self.note_filter_combo.addItem('全部记录', userData='all')
            self.note_filter_combo.addItem('有笔记', userData='has_notes')
            self.note_filter_combo.addItem('无笔记', userData='no_notes')
            self.note_filter_combo.currentIndexChanged.connect(self._on_note_filter_changed)
            search_row.addWidget(self.note_filter_combo)
        search_row.addStretch(1)
        hint = CaptionLabel('点击卡片查看详情与感想；详情内可编辑日期、评分和短评，同步不会覆盖本地修改', self)
        hint.setTextColor('#4b5563', '#5d6474')
        search_row.addWidget(hint)
        layout.addLayout(search_row)

        self.scroll = SmoothScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.enableTransparentBackground()
        self.scroll.setFrameShape(QFrame.NoFrame)
        self.container = QWidget()
        self.container.setStyleSheet('background:transparent;')
        self.content_layout = QVBoxLayout(self.container)
        self.content_layout.setContentsMargins(0, 8, 16, 28)
        self.content_layout.setSpacing(18)
        self.content_layout.addStretch(1)
        self.scroll.setWidget(self.container)
        layout.addWidget(self.scroll, 1)

        # 右下角悬浮的「回到顶部」按钮，只在向下滚动后出现。
        self.back_to_top = TransparentToolButton(FluentIcon.UP, self)
        self.back_to_top.setObjectName('backToTop')
        self.back_to_top.setFixedSize(40, 40)
        self.back_to_top.setIconSize(QSize(16, 16))
        self.back_to_top.setCursor(Qt.PointingHandCursor)
        self.back_to_top.setToolTip('回到顶部')
        self.back_to_top.clicked.connect(self.scroll_to_top)
        shadow = QGraphicsDropShadowEffect(self.back_to_top)
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 3)
        shadow.setColor(QColor(0, 0, 0, 90))
        self.back_to_top.setGraphicsEffect(shadow)
        self.back_to_top.setStyleSheet(self._back_to_top_style())
        self.back_to_top.hide()
        self.scroll.verticalScrollBar().valueChanged.connect(self._update_back_to_top)
        self.scroll.verticalScrollBar().valueChanged.connect(self._maybe_load_more)

        # 首次显示时再加载记录，避免启动阶段构建全部卡片。
        self._dirty = True

    def _on_search(self, text: str) -> None:
        self.search_text = (text or '').strip().lower()
        if not self.search_text:
            self._search_timer.stop()
            self._apply_search()
        else:
            self._search_timer.start()

    def _is_filtering(self) -> bool:
        return bool(self.search_text) or (
            self.media_type == 'book' and self._note_filter != 'all'
        )

    def _matches_filter(self, row) -> bool:
        keyword = self.search_text
        if keyword and keyword not in f"{row['title']} {row['comment']}".lower():
            return False
        if self.media_type == 'book' and self._note_filter != 'all':
            has_notes = self._card_note_count(row) > 0
            return has_notes if self._note_filter == 'has_notes' else not has_notes
        return True

    def _on_note_filter_changed(self) -> None:
        if self.note_filter_combo is None:
            return
        self._note_filter = str(self.note_filter_combo.currentData() or 'all')
        self._apply_search(reset_scroll=True)

    def _set_status(self, status: str) -> None:
        if status == self.status and self.current_view is not None:
            return
        self.status = status
        self._show_status(status, reset_scroll=True)

    def _clear(self) -> None:
        self.cards = []
        self._groups = []
        self.empty_label = None
        self.current_view = None
        self.views.clear()
        while self.content_layout.count():
            item = self.content_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.hide()
                widget.deleteLater()

    def _ensure_note_counts(self, rows) -> None:
        if self.media_type != 'book' or not rows:
            return
        missing = [
            str(row['title'] or '') for row in rows
            if row['title'] and str(row['title']) not in self._note_count_cache
        ]
        if not missing:
            return
        try:
            counts = count_notes_by_title(self.db, missing)
        except Exception:
            counts = {}
        for title in missing:
            self._note_count_cache[title] = int(counts.get(title, 0))

    def _update_note_filter_counts(self, rows=None) -> None:
        if self.note_filter_combo is None:
            return
        if rows is None:
            rows = self.db.list_records(self.media_type, status=self.status)
        self._ensure_note_counts(rows)
        total = len(rows)
        with_notes = sum(
            1 for row in rows
            if self._note_count_cache.get(str(row['title'] or ''), 0) > 0
        )
        without_notes = total - with_notes
        self.note_filter_combo.blockSignals(True)
        self.note_filter_combo.setItemText(0, f'全部记录 ({total})')
        self.note_filter_combo.setItemText(1, f'有笔记 ({with_notes})')
        self.note_filter_combo.setItemText(2, f'无笔记 ({without_notes})')
        self.note_filter_combo.blockSignals(False)

    def _card_note_count(self, row, force: bool = False) -> int:
        if self.media_type != 'book':
            return 0
        title = str(row['title'] or '')
        if not title:
            return 0
        if not force and title in self._note_count_cache:
            return self._note_count_cache[title]
        try:
            value = count_book_notes(self.db, title=title)
        except Exception:
            value = 0
        self._note_count_cache[title] = value
        return value

    def _make_card(self, row, parent, sync_cover: bool = False) -> RecordCard:
        card = RecordCard(
            row, parent, self.search_text,
            sync_cover=sync_cover,
            note_count=self._card_note_count(row),
        )
        card.edit_requested.connect(self.edit_record)
        card.plan_requested.connect(self.add_to_plan)
        card.detail_requested.connect(self.open_record_detail)
        card.link_requested.connect(self.open_record_link)
        card.delete_requested.connect(self.delete_record)
        card.cover_requested.connect(self.change_cover)
        card.notes_requested.connect(self.open_record_notes)
        if self.media_type == 'book':
            card.set_notes_action_mode(self._note_filter == 'has_notes')
        return card

    def _month_pages_summary(self, rows: list) -> str:
        if self.media_type != 'book' or not rows:
            return ''
        cache = load_book_meta()
        total_pages = 0
        for row in rows:
            sid = str(row['subject_id'] or '')
            pages = parse_pages((cache.get(sid) or {}).get('pages')) or 0
            total_pages += int(pages)
        return f'共 {total_pages:,} 页' if total_pages > 0 else ''

    def _grid_cols(self) -> int:
        width = self.scroll.viewport().width() or self.width()
        return 1 if width and width < 760 else 2

    def _build_view(self, status: str, initial_cards: int = None) -> dict:
        widget = QWidget(self.container)
        widget.setStyleSheet('background:transparent;')
        box = QVBoxLayout(widget)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(18)
        cards: list[RecordCard] = []
        groups = []
        lines = []
        pending = []
        total_rows = 0
        # 改为按月聚合展示，双栏横向卡片铺满整行，告别单日单卡右侧大面积留白。
        all_rows = list(self.db.list_records(self.media_type, status=status))
        if self.media_type == 'book':
            self._ensure_note_counts(all_rows)
        by_month: dict[str, list] = {}
        for row in all_rows:
            total_rows += 1
            by_month.setdefault(_month_key(row['effective_date'] or row['marked_date']), []).append(row)
        for month_str, rows in by_month.items():
            pending.append({
                'rows': list(rows), 'total': len(rows),
                'pages_text': self._month_pages_summary(rows),
                'cards': [], 'group': None,
                'header': None, 'grid': None, 'date': month_str,
            })

        empty_label = BodyLabel('', widget)
        empty_label.setAlignment(Qt.AlignCenter)
        empty_label.setStyleSheet('color:#8d95a5; padding:80px 0;')
        box.addWidget(empty_label)
        box.addStretch(1)
        self.content_layout.addWidget(widget)
        view = {
            'widget': widget, 'cards': cards, 'groups': groups, 'empty': empty_label,
            'lines': lines, 'pending': pending, 'box': box, 'totalRows': total_rows,
            'cols': self._grid_cols(),
        }
        budget = max(
            self._INITIAL_CARDS if initial_cards is None else initial_cards,
            self._restore_cards,
        )
        self._restore_cards = 0
        self._add_cards(view, budget, sync_cover=True)
        return view

    def _create_group(self, view: dict, entry: dict) -> None:
        """创建某个月份分组的标题和双栏网格容器，按需调用。"""
        widget = view['widget']
        box = view['box']
        media_noun = MEDIA_NOUNS[self.media_type]
        header = QWidget(widget)
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(0, 4, 0, 0)
        header_layout.setSpacing(10)
        date_label = StrongBodyLabel(_month_heading(entry['date']), header)
        header_layout.addWidget(date_label)
        summary = f'{entry["total"]} {media_noun}'
        if entry.get('pages_text'):
            summary += f' · {entry["pages_text"]}'
        count = CaptionLabel(summary, header)
        count.setTextColor('#5f6b7a', '#8d95a5')
        header_layout.addWidget(count)
        line = QFrame(header)
        line.setFixedHeight(1)
        line.setStyleSheet(f'background: {self._divider_color()};')
        header_layout.addWidget(line, 1)
        header.setVisible(False)

        group_widget = QWidget(widget)
        group_widget.setStyleSheet('background:transparent;')
        group_widget.setProperty('totalRows', entry['total'])
        group_widget.setProperty('pagesText', entry.get('pages_text') or '')
        group_widget.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        group_widget.setVisible(False)
        grid = QGridLayout(group_widget)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(14)
        cols = view.get('cols') or 2
        for col in range(cols):
            grid.setColumnStretch(col, 1)

        # 插到空状态提示与末尾弹簧之前，保持月份倒序排列。
        box.insertWidget(box.count() - 2, header)
        box.insertWidget(box.count() - 2, group_widget)
        entry.update(header=header, group=group_widget, grid=grid)
        view['groups'].append((header, count, group_widget, entry['cards'], entry['date']))
        view['lines'].append(line)

    @staticmethod
    def _reflow_group_grid(group_widget: QWidget, cards: list, cols: int,
                           only_visible: bool = False) -> int:
        grid = group_widget.layout()
        if not isinstance(grid, QGridLayout):
            return 0
        while grid.count():
            grid.takeAt(0)
        for col in range(2):
            grid.setColumnStretch(col, 1 if col < cols else 0)
        idx = 0
        for card, _row in cards:
            if only_visible and card.isHidden():
                card.setVisible(False)
                continue
            r, c = divmod(idx, cols)
            grid.addWidget(card, r, c)
            idx += 1
        rows = (idx + cols - 1) // cols if idx > 0 else 0
        return rows

    def _add_cards(self, view: dict, budget: int, sync_cover: bool = False) -> int:
        """按预算补充卡片，返回仍未创建的条目数。"""
        pending = view['pending']
        keyword = self.search_text
        filtering = self._is_filtering()
        cols = view.get('cols') or 2
        built = 0
        touched_groups = []
        while pending and built < budget:
            entry = pending[0]
            if entry['group'] is None:
                self._create_group(view, entry)
            row = entry['rows'].pop(0)
            card = self._make_card(row, entry['group'], sync_cover=sync_cover)
            entry['cards'].append((card, row))
            view['cards'].append(card)
            if entry not in touched_groups:
                touched_groups.append(entry)
            if len(entry['cards']) == 1 and not filtering:
                self._set_visible(entry['header'], True)
                self._set_visible(entry['group'], True)
            if filtering:
                matched = self._matches_filter(row)
                card.setVisible(matched)
                if matched and keyword:
                    card.set_highlight(keyword)
            if not entry['rows']:
                pending.pop(0)
            built += 1
        for entry in touched_groups:
            rows = self._reflow_group_grid(
                entry['group'], entry['cards'], cols, only_visible=filtering,
            )
            self._set_group_rows_height(entry['group'], rows)
        return len(pending)

    def _maybe_load_more(self, *_) -> None:
        view = self.current_view
        if view is None or not view['pending'] or self._is_filtering():
            return
        bar = self.scroll.verticalScrollBar()
        if bar.maximum() > 0 and bar.value() < bar.maximum() - self._LOAD_MORE_MARGIN:
            return
        self._schedule_load_more(view)

    def _schedule_load_more(self, view: dict, delay: int = 0) -> None:
        if view is not self.current_view or not view['pending']:
            return
        if self._load_more_scheduled_for is view:
            return
        self._load_more_scheduled_for = view
        QTimer.singleShot(delay, lambda: self._load_more_step(view))

    def _load_more_step(self, view: dict) -> None:
        if self._load_more_scheduled_for is view:
            self._load_more_scheduled_for = None
        if view is not self.current_view or not view['pending'] or self._is_filtering():
            return
        bar = self.scroll.verticalScrollBar()
        prev_val = bar.value()
        self._add_cards(view, self._MICRO_BATCH, sync_cover=True)
        self._reflow_now()
        if bar.value() != prev_val and not self._restore_scroll:
            bar.blockSignals(True)
            bar.setValue(min(prev_val, bar.maximum()))
            bar.blockSignals(False)
        self._restore_scroll_if_needed()
        if view['pending'] and (
            bar.maximum() == 0 or bar.value() >= bar.maximum() - self._LOAD_MORE_MARGIN
        ):
            self._schedule_load_more(view, delay=16)

    def _pump(self, view: dict) -> None:
        if self._pump_scheduled_for is view:
            self._pump_scheduled_for = None
        if view is not self.current_view or not self.isVisible():
            return
        self._reflow_now()
        self._restore_scroll_if_needed()
        # 如果首屏高分辨率窗口尚未填满，只补到出现滚动条或无剩余条目为止
        bar = self.scroll.verticalScrollBar()
        if view['pending'] and bar.maximum() == 0:
            self._add_cards(view, self._PAGE_SIZE)
            self._reflow_now()
            self._schedule_pump(view, delay=16)

    def _schedule_pump(self, view: dict, delay: int = 0) -> None:
        if view is not self.current_view or self._pump_scheduled_for is view:
            return
        self._pump_scheduled_for = view
        QTimer.singleShot(delay, lambda: self._pump(view))

    def _flush_pending(self) -> None:
        view = self.current_view
        if view is None:
            return
        while view['pending']:
            self._add_cards(view, self._PAGE_SIZE * 4)

    def _restore_scroll_if_needed(self) -> None:
        target = self._restore_scroll
        self._restore_scroll = 0
        if not target:
            return
        bar = self.scroll.verticalScrollBar()
        if bar.value() == 0:
            self._set_scroll(min(target, bar.maximum()))

    @staticmethod
    def _divider_color() -> str:
        return 'rgba(255,255,255,0.08)' if isDarkTheme() else 'rgba(28,25,23,0.09)'

    def apply_theme(self) -> None:
        color = self._divider_color()
        for view in self.views.values():
            for line in view['lines']:
                line.setStyleSheet(f'background: {color};')
        self.back_to_top.setStyleSheet(self._back_to_top_style())

    @staticmethod
    def _back_to_top_style() -> str:
        if isDarkTheme():
            return ('#backToTop { background-color: #323232;'
                    ' border: 1px solid rgba(255,255,255,0.10); border-radius: 20px; }'
                    '#backToTop:hover { background-color: #3c3c3c;'
                    ' border: 1px solid rgba(255,255,255,0.18); }')
        return ('#backToTop { background-color: #ffffff;'
                ' border: 1px solid rgba(15,23,42,0.22); border-radius: 20px; }'
                '#backToTop:hover { background-color: #ffffff;'
                ' border: 1px solid rgba(15,23,42,0.40); }')

    @staticmethod
    def _set_group_rows_height(group_widget: QWidget, rows: int) -> None:
        if rows <= 0 or group_widget.isHidden():
            group_widget.setMinimumHeight(0)
            group_widget.setMaximumHeight(16777215)
            return
        # 只给下限，不给固定高度：网格需要更高时能自然撑开，不会被压出重叠。
        grid = group_widget.layout()
        hint = grid.sizeHint().height() if grid is not None else 0
        formula = rows * RecordCard.CARD_H + max(0, rows - 1) * 14
        h = max(hint, formula)
        if group_widget.minimumHeight() != h:
            group_widget.setMinimumHeight(h)
        if group_widget.maximumHeight() != 16777215:
            group_widget.setMaximumHeight(16777215)

    def _sync_group_height(self, group_widget: QWidget) -> None:
        grid = group_widget.layout()
        if not isinstance(grid, QGridLayout) or group_widget.isHidden():
            group_widget.setMinimumHeight(0)
            group_widget.setMaximumHeight(16777215)
            return
        cols = self._grid_cols()
        count = sum(1 for i in range(grid.count())
                    if (w := grid.itemAt(i).widget()) is not None and not w.isHidden())
        rows = (count + cols - 1) // cols if count > 0 else 0
        self._set_group_rows_height(group_widget, rows)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_back_to_top()
        if self.current_view is not None:
            self._reflow()

    def _place_back_to_top(self) -> None:
        button = self.back_to_top
        button.move(self.width() - button.width() - 32,
                    self.height() - button.height() - 24)
        button.raise_()

    def _update_back_to_top(self) -> None:
        shown = self.scroll.verticalScrollBar().value() > 240
        if not shown:
            self.back_to_top.hide()
            return
        self._place_back_to_top()
        self.back_to_top.show()

    def scroll_to_top(self) -> None:
        delegate = getattr(self.scroll, 'delegate', None)
        smooth = getattr(delegate, 'vScrollBar', None)
        if smooth is not None:
            smooth.scrollTo(0)
        else:
            self.scroll.verticalScrollBar().setValue(0)

    def _show_status(self, status: str, reset_scroll: bool = False) -> None:
        view = self.views.get(status)
        if view is None:
            view = self._build_view(status)
            self.views[status] = view
        for key, other in self.views.items():
            other['widget'].setVisible(key == status)
        self.current_view = view
        self.cards = view['cards']
        self._groups = view['groups']
        self.empty_label = view['empty']
        self._apply_search(reset_scroll=reset_scroll)
        self._schedule_pump(view, delay=24)

    def _schedule_warmup(self) -> None:
        # 改为按滚动分页加载，切换状态本身已足够快，不再后台预热全部另一状态卡片。
        return

    def _warm_up(self) -> None:
        return

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._dirty:
            self._dirty = False
            self.refresh()
        self._reflow()
        if self.current_view is not None:
            self._schedule_pump(self.current_view)
        self._schedule_warmup()

    def mark_dirty(self) -> None:
        # 不可见时只记脏，等切到这一页再重建：后台重建要几百毫秒，会把别的页面卡住。
        if not self.isVisible():
            self._dirty = True
            return
        self._dirty = False
        self.refresh()

    def refresh(self) -> None:
        bar = self.scroll.verticalScrollBar()
        scroll = bar.value()
        prev_loaded = len(self.current_view['cards']) if self.current_view is not None else 0
        self._note_count_cache.clear()
        self._clear()
        self._restore_scroll = scroll
        self._restore_cards = prev_loaded if scroll > 0 else 0
        self._show_status(self.status, reset_scroll=False)
        if self.current_view is not None:
            self._reflow_now()
            self._restore_scroll_if_needed()

    def update_record(self, record_id: int, force_cover: bool = False) -> None:
        row = self.db.get_record(record_id)
        view = self.views.get(self.status)
        if (row is None or view is None or row['status'] != self.status
                or row['media_type'] != self.media_type or row['deleted_at']):
            self.refresh()
            return
        for _, _, group_widget, cards, _ in view['groups']:
            for index, (card, old_row) in enumerate(cards):
                if int(old_row['id']) != int(record_id):
                    continue
                if (row['effective_date'] or '未设置')[:7] != (old_row['effective_date'] or '未设置')[:7]:
                    self.refresh()
                    return
                card.update_record(
                    row, self.search_text, force_cover=force_cover,
                    note_count=self._card_note_count(row, force=True),
                )
                cards[index] = (card, row)
                self._update_note_filter_counts()
                self._apply_search()
                return
        self.refresh()

    @staticmethod
    def _set_visible(widget, visible: bool) -> None:
        if widget.isHidden() == visible:
            widget.setVisible(visible)

    def _apply_search(self, reset_scroll: bool = False) -> None:
        keyword = self.search_text
        note_filter = self._note_filter if self.media_type == 'book' else 'all'
        filtering = bool(keyword) or note_filter != 'all'
        was_search = self._had_search
        clearing = not filtering and was_search
        if filtering or clearing:
            # 搜索/筛选或清空条件需要完整卡片集合，先把分批加载补齐。
            self._restore_scroll = 0
            self._flush_pending()
        if filtering and not was_search:
            self._saved_scroll = self.scroll.verticalScrollBar().value()
            self._saved_height = self.container.height()
        total = 0
        view = self.current_view
        if not filtering and view is not None:
            # 未创建的日期分组不在 self._groups 中，总数直接取视图的完整记录数。
            total = int(view.get('totalRows') or 0)
        cols = self._grid_cols()
        if view is not None:
            view['cols'] = cols
        for header, count_label, group_widget, cards, _ in self._groups:
            if self.media_type == 'book':
                for card, _row in cards:
                    card.set_notes_action_mode(note_filter == 'has_notes')
            if filtering:
                visible = 0
                for card, row in cards:
                    matched = (
                        not keyword
                        or keyword in f"{row['title']} {row['comment']}".lower()
                    )
                    if matched and note_filter != 'all':
                        has_notes = self._card_note_count(row) > 0
                        matched = has_notes if note_filter == 'has_notes' else not has_notes
                    self._set_visible(card, matched)
                    if matched and keyword:
                        card.set_highlight(keyword)
                    elif card.highlight:
                        card.set_highlight('')
                    if matched:
                        visible += 1
            else:
                visible = int(group_widget.property('totalRows') or 0)
                for card, _row in cards:
                    self._set_visible(card, True)
                    if card.highlight:
                        card.set_highlight('')
            summary = f'{visible} {MEDIA_NOUNS[self.media_type]}'
            pages_text = '' if filtering else str(group_widget.property('pagesText') or '')
            if pages_text:
                summary += f' · {pages_text}'
            count_label.setText(summary)
            # 卡片尚未建好的分组先不显示，避免只剩标题和条数的空分组。
            show = visible > 0 and bool(cards)
            self._set_visible(header, show)
            self._set_visible(group_widget, show)
            if show:
                rows = self._reflow_group_grid(
                    group_widget, cards, cols, only_visible=filtering,
                )
                self._set_group_rows_height(group_widget, rows)
            else:
                self._set_group_rows_height(group_widget, 0)
            if filtering:
                total += visible
        if not clearing:
            self._reflow()
        self._had_search = filtering
        if self.empty_label is not None:
            if total == 0:
                self.empty_label.setText(
                    '没有匹配的记录。' if filtering
                    else '还没有记录，点击右上角「同步豆瓣」开始。'
                )
            self._set_visible(self.empty_label, total == 0)
        self.count_label.setText(f'共 {total} 条')
        if self.media_type == 'book':
            self._update_note_filter_counts()
        if reset_scroll:
            self._set_scroll(0)
        elif clearing:
            target = self._saved_scroll
            self.scroll.setUpdatesEnabled(False)
            try:
                if self._saved_height:
                    self.container.setMinimumHeight(self._saved_height)
                self._reflow_now()
                view = self.current_view
                if view is not None:
                    view['widget'].layout().activate()
                self.content_layout.activate()
                self.container.adjustSize()
                self._set_scroll(min(target, self.scroll.verticalScrollBar().maximum()))
            finally:
                self.container.setMinimumHeight(0)
                self._saved_height = 0
                self.scroll.setUpdatesEnabled(True)
                self.scroll.viewport().update()

    def _jump_to_date(self, value) -> None:
        target = value.toString('yyyy-MM')
        self._restore_scroll = 0
        self._flush_pending()
        entries = [group for group in self._groups if not group[0].isHidden()]
        if not entries:
            return
        chosen = entries[-1]
        for group in entries:
            month_str = group[4]
            if month_str and month_str <= target:
                chosen = group
                break
        header = chosen[0]
        self._reflow_now()
        y = header.mapTo(self.container, QPoint(0, 0)).y()
        self._set_scroll(max(0, y - 6))

    def _set_scroll(self, value: int) -> None:
        bar = self.scroll.verticalScrollBar()
        delegate = getattr(self.scroll, 'delegate', None)
        smooth = getattr(delegate, 'vScrollBar', None)
        if smooth is not None:
            smooth.ani.stop()
        bar.setValue(max(bar.minimum(), min(int(value), bar.maximum())))
        if smooth is not None:
            smooth.resetValue(bar.value())

    def _reflow(self) -> None:
        # 合并多次请求：补齐卡片时每个新分组都会触发一次，避免排一堆重复的重排。
        if self._reflow_scheduled:
            return
        self._reflow_scheduled = True
        QTimer.singleShot(0, self._reflow_now)

    def _reflow_now(self) -> None:
        self._reflow_scheduled = False
        view = self.current_view
        if view is None:
            return
        try:
            cols = self._grid_cols()
            cols_changed = view.get('cols') != cols
            view['cols'] = cols
            for _, _, group_widget, cards, _ in view['groups']:
                if cols_changed and not group_widget.isHidden():
                    rows = self._reflow_group_grid(
                        group_widget, cards, cols, only_visible=self._is_filtering(),
                    )
                    self._set_group_rows_height(group_widget, rows)
                else:
                    self._sync_group_height(group_widget)
                group_widget.layout().invalidate()
                group_widget.updateGeometry()
            box = view['widget'].layout()
            box.invalidate()
            margins = self.content_layout.contentsMargins()
            # 先按最新内容高度扩充 container，避免 QVBoxLayout 在旧高度里压缩已有分组导致抖动重叠。
            target_h = box.sizeHint().height() + margins.top() + margins.bottom()
            pending = any(entry['total'] > len(entry['cards'])
                          for entry in view['pending'])
            if target_h > 0:
                # 布局过程中先锁住最小高度，避免 QVBoxLayout 在旧高度里压缩分组导致上下重叠；
                # 激活布局后再放开，恢复“建完即归零”，不会留下底部空白。
                self.container.setMinimumHeight(target_h)
                if self.container.height() < target_h:
                    self.container.resize(self.container.width(), target_h)
            view['widget'].updateGeometry()
            self.content_layout.invalidate()
            self.content_layout.activate()
            box.activate()
            if not pending:
                self.container.setMinimumHeight(0)
        except RuntimeError:
            pass

    def add_record(self) -> None:
        dialog = AddRecordDialog(self.db, self.media_type, self.status, self.window())
        if dialog.exec():
            self.refresh()
            self.record_changed.emit(self.media_type)

    def open_word_count(self) -> None:
        dialog = WordCountDialog(self.db, self.window())
        dialog.words_updated.connect(self._on_words_updated)
        dialog.exec()

    def _on_words_updated(self, stats: dict) -> None:
        self.refresh()
        self.record_changed.emit(self.media_type)

    def open_sync_dialog(self) -> None:
        dialog = SyncDialog(self.db, self.window())
        dialog.synced.connect(self._on_synced)
        dialog.exec()

    def _on_synced(self, result: dict) -> None:
        self.refresh()
        self.synced.emit(result)

    def open_record_notes(self, record_id: int) -> None:
        row = self.db.get_record(record_id)
        if row is None:
            return
        from app.ui.book_notes_dialog import BookNotesDialog
        dialog = BookNotesDialog(
            self.db,
            title=str(row['title'] or ''),
            parent=self.window(),
            record_id=record_id,
        )
        old_count = self._card_note_count(row)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
        self._note_count_cache.pop(str(row['title'] or ''), None)
        if self._card_note_count(row) != old_count:
            self.update_record(record_id)

    def open_record_detail(self, record_id: int) -> None:
        row = self.db.get_record(record_id)
        if row is None:
            return
        # 想看/想读的记录也先进详情页，需要改状态再从详情页点「编辑记录」。
        dialog = RecordDetailDialog(self.db, row, self.window())
        dialog.changed.connect(self._on_detail_changed)
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def _on_detail_changed(self, record_id: int) -> None:
        self.update_record(record_id)
        self.record_changed.emit(self.media_type)

    def change_cover(self, record_id: int) -> None:
        row = self.db.get_record(record_id)
        if not row:
            return
        dialog = CoverChangeDialog(self.db, row, self.window())
        if dialog.exec():
            self.update_record(record_id, force_cover=True)
            self.record_changed.emit(self.media_type)

    def edit_record(self, record_id: int) -> None:
        row = self.db.get_record(record_id)
        if not row:
            return
        dialog = EditRecordDialog(self.db, row, self.window())
        if dialog.exec():
            self.update_record(record_id)
            self.record_changed.emit(self.media_type)

    def add_to_plan(self, record_id: int) -> None:
        """想读/想看条目的快捷入口：直接放进计划文件夹。"""
        row = self.db.get_record(record_id)
        if row is None:
            return
        media_type = row['media_type']
        folders = self.db.list_plan_folders(media_type)
        if folders:
            dialog = PlanFolderPickerDialog(self.db, media_type,
                                            row['title'] or '',
                                            str(row['subject_id']), self.window())
            if not dialog.exec():
                return
            folder_id = dialog.folder_id()
        else:
            folder_id = self.db.add_plan_folder(media_type, '默认计划') or 0
        if not folder_id:
            return
        if str(row['subject_id']) in self.db.plan_subject_ids(media_type, folder_id):
            InfoBar.info('已在计划中', f"「{row['title']}」已经在这个计划里了。",
                         parent=self, position=InfoBarPosition.TOP, duration=4000)
            return
        folder_title = next((f['title'] for f in self.db.list_plan_folders(media_type)
                             if int(f['id']) == int(folder_id)), '计划')
        self.db.add_plan_item({
            'media_type': media_type,
            'subject_id': row['subject_id'],
            'title': row['title'],
            'url': row['url'],
            'cover_url': row['cover_url'],
            'cover_path': row['cover_path'],
            'source': 'wish',
            'source_id': record_id,
        }, folder_id=folder_id)
        InfoBar.success('已添加到计划', f"「{row['title']}」已添加到「{folder_title}」。",
                        parent=self, position=InfoBarPosition.TOP, duration=4000)
        self.record_changed.emit(media_type)

    def delete_record(self, record_id: int) -> None:
        row = self.db.get_record(record_id)
        if not row:
            return
        box = MessageBox(
            '删除记录',
            f'将「{row["title"]}」移到回收站？\n可在回收站中恢复或彻底删除。',
            self.window(),
        )
        box.yesButton.setText('删除')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        self.db.soft_delete_record(record_id)
        self.refresh()
        self.record_changed.emit(self.media_type)
        InfoBar.success('已移到回收站', f'「{row["title"]}」已移到回收站。',
                        parent=self, position=InfoBarPosition.TOP)

    def open_record_link(self, url: str) -> None:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices
        if url:
            QDesktopServices.openUrl(QUrl(url))
