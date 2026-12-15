from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSize, Qt, QTimer, Signal, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QProgressBar, QStackedWidget,
    QVBoxLayout, QWidget,
)

from qfluentwidgets import (
    BodyLabel, CaptionLabel, FlowLayout, FluentIcon, InfoBar, InfoBarPosition, MessageBox,
    PushButton, StrongBodyLabel, TitleLabel,
    TransparentToolButton, qconfig,
)

from app.config import MEDIA_LABELS, MEDIA_NOUNS, READ_LABELS, ROOT
from app.db import Database
from app.top250 import rank_of
from app.ui.badges import BadgeLabel
from app.ui.formatting import display_title, item_summary
from app.media_meta import book_item_stats, community_rating, movie_item_stats
from app.ui.drag_sort import DragReorderController
from app.ui.dialogs import (
    MediaMetaDialog, PlanFolderPickerDialog, SyncDialog, open_item_detail,
    open_record_detail,
)
from app.ui.read_stamp import ReadStamp
from app.ui.record_card import _apply_tone, _cover_bg_color, _cover_pixmap, _elide_to_lines, _text_label
from app.ui.scroll_area import SmoothScrollArea
from app.ui.segmented import SegmentedSwitch
from app.ui.styles import connect_theme_weak, progress_style, surface_style, primary_button

RELATION_LABELS = {'created': '我创建的', 'followed': '我关注的'}
RELATION_COLORS = {'created': ('#b07c20', '#e5b45f'),
                   'followed': ('#1f8a70', '#55b7a5')}


def _count_text(media_type: str, read: int, total: int) -> str:
    if total <= 0:
        return '暂无条目'
    done_text, todo_text = READ_LABELS.get(media_type, ('已读', '未读'))
    noun = MEDIA_NOUNS.get(media_type, '条')
    return f'{done_text} {read}/{total} {noun} · {todo_text} {max(0, total - read)}'


def _placeholder_pixmap(width: int, height: int) -> QPixmap:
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


def _doulist_cover_pixmap(items, width: int, height: int) -> QPixmap:
    if not items:
        return _placeholder_pixmap(width, height)
    for item in items:
        cover = item['cover_path'] or ''
        if not cover:
            continue
        full = Path(cover)
        if not full.is_absolute():
            full = ROOT / full
        if full.exists():
            return _cover_pixmap(cover, width, height, fill=True)
    return _placeholder_pixmap(width, height)


class DoulistListCard(QFrame):
    open_requested = Signal(int)
    delete_requested = Signal(int)

    def __init__(self, doulist, items, parent=None):
        super().__init__(parent)
        self.doulist = doulist
        self.setObjectName('doulistListCard')
        self.setFixedWidth(214)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(surface_style('doulistListCard', 12))
        connect_theme_weak(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 10)
        layout.setSpacing(8)
        collage = QLabel(self)
        collage.setFixedSize(190, 266)
        collage.setPixmap(_doulist_cover_pixmap(items, 190, 266))
        collage.setStyleSheet(f'background:{_cover_bg_color()}; border-radius:8px;')
        layout.addWidget(collage)
        title = _text_label(self, '', size=14, weight=QFont.Weight.DemiBold, tone='title')
        title.setWordWrap(True)
        title.setFixedHeight(40)
        title.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        title.setText(_elide_to_lines(title, doulist['title'] or '', 190, 2))
        title.setToolTip(doulist['title'] or '')
        layout.addWidget(title)
        footer = QHBoxLayout()
        footer.setSpacing(6)
        relation = _text_label(
            self, RELATION_LABELS.get(doulist['relation'], '豆列'),
            colors=RELATION_COLORS.get(doulist['relation'], ('#5f6b7a', '#8d95a5')))
        footer.addWidget(relation)
        if doulist['media_type'] not in ('movie', 'book'):
            mixed = _text_label(self, '混合')
            footer.addWidget(mixed)
        footer.addStretch(1)
        total = int(doulist['local_count'] or 0)
        read = min(total, int(doulist['read_count'] or 0))
        stats = _text_label(self, _count_text(doulist['media_type'], read, total),
                            colors=('#57534e', '#b9b5aa'))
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
            complete = _text_label(
                self, '已看完' if doulist['media_type'] == 'movie' else '已读完',
                colors=('#4f7d3a', '#7fae68'))
            footer.addWidget(complete)
        delete_button = TransparentToolButton(FluentIcon.DELETE, self)
        delete_button.setIconSize(QSize(12, 12))
        delete_button.setFixedSize(24, 24)
        delete_button.setToolTip('删除豆列（移到回收站）')
        delete_button.clicked.connect(
            lambda: self.delete_requested.emit(int(doulist['id']))
        )
        footer.addWidget(delete_button)
        layout.addLayout(footer)
        self._tone_labels = [
            label for label in self.findChildren(QLabel)
            if label.property('cardTone') or label.property('cardColors')
        ]

    def _apply_theme(self, *_) -> None:
        self.setStyleSheet(surface_style('doulistListCard', 12))
        self.progress_bar.setStyleSheet(progress_style())
        for label in self._tone_labels:
            _apply_tone(label)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.open_requested.emit(int(self.doulist['id']))
        super().mouseReleaseEvent(event)


class DoulistDetailRow(QFrame):
    edit_requested = Signal(int)
    open_requested = Signal(object)
    plan_requested = Signal(object)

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
                limit = int(self.width() * 0.55) if self.width() else 0
                if limit >= 80:
                    title.setMaximumWidth(limit)
                    title.setText(QFontMetrics(title.font()).elidedText(
                        self._title_text, Qt.ElideRight, limit))
            subtitle = getattr(self, '_subtitle_label', None)
            if subtitle is not None and subtitle.width() > 80:
                subtitle.setText(QFontMetrics(subtitle.font()).elidedText(
                    self._subtitle_text, Qt.ElideRight, subtitle.width()))
            comment = getattr(self, '_comment_label', None)
            if comment is not None and comment.width() > 80:
                _elide_to_lines(comment, self._comment_text, comment.width(), 2)
        except RuntimeError:
            pass

    def __init__(self, item, word_counts=None, movie_intros=None, parent=None,
                 record_intros=None):
        super().__init__(parent)
        self.item = item
        word_counts = word_counts or {}
        movie_intros = movie_intros or {}
        record_intros = record_intros or {}
        self.setObjectName('doulistDetailRow')
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip('点击查看条目详情')
        self.setStyleSheet(surface_style('doulistDetailRow', 10))
        connect_theme_weak(self)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 12, 14, 12)
        layout.setSpacing(14)
        cover = QLabel(self)
        cover.setFixedSize(86, 122)
        cover.setAlignment(Qt.AlignCenter)
        cover.setPixmap(_cover_pixmap(item['cover_path'] or '', 86, 122, fill=True))
        cover.setStyleSheet(f'background:{_cover_bg_color()}; border-radius:6px;')
        layout.addWidget(cover)

        info = QVBoxLayout()
        info.setSpacing(5)
        title = StrongBodyLabel('', self)
        metrics = QFontMetrics(title.font())
        self._title_label = title
        self._title_text = display_title(item['title'] or '')
        title.setText(metrics.elidedText(self._title_text, Qt.ElideRight, 760))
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
        subtitle = CaptionLabel('', self)
        intro_text = (item['intro'] or ''
                      or record_intros.get(str(item['subject_id']), '')
                      or '暂无简介')
        self._subtitle_label = subtitle
        self._subtitle_text = intro_text
        subtitle.setText(metrics.elidedText(intro_text, Qt.ElideRight, 760))
        subtitle.setTextColor('#5f6b7a', '#8d95a5')
        info.addWidget(subtitle)
        if item['media_type'] == 'book':
            words = max(int(item['word_count'] or 0),
                        word_counts.get(str(item['subject_id']), 0))
            stats = book_item_stats(item['subject_id'], words, int(item['pages'] or 0))
        elif item['media_type'] == 'movie':
            intro = item['intro'] or movie_intros.get(str(item['subject_id']), '')
            stats = movie_item_stats(intro, item['subject_id'],
                                     int(item['duration_minutes'] or 0),
                                     item['release_date'] or '', item['year'] or '')
        else:
            stats = ''
        if not int(item['read_rating'] or 0):
            douban_score = community_rating(item['media_type'], item['subject_id'])
            if douban_score > 0:
                stats = (f'{stats} · 豆瓣 {douban_score:.1f}' if stats
                         else f'豆瓣 {douban_score:.1f}')
        if stats:
            stats_label = CaptionLabel(stats, self)
            stats_label.setTextColor('#5f6b7a', '#8d95a5')
            info.addWidget(stats_label)
        read_comment = (item['read_comment'] or '').strip() if 'read_comment' in item.keys() else ''
        comment_text = item['comment'] or read_comment or item_summary(item)
        if comment_text:
            comment = CaptionLabel('', self)
            comment.setWordWrap(True)
            _elide_to_lines(comment, comment_text, 760, 2)
            comment.setTextColor('#7a7466', '#c9c5bb')
            self._comment_label = comment
            self._comment_text = comment_text
            info.addWidget(comment)
        info.addStretch(1)
        footer = QHBoxLayout()
        footer.setSpacing(2)
        media = CaptionLabel(MEDIA_LABELS.get(item['media_type'], item['media_type']), self)
        media.setTextColor('#b07c20', '#e5b45f')
        footer.addWidget(media)
        edit_button = TransparentToolButton(FluentIcon.EDIT, self)
        edit_button.setIconSize(QSize(12, 12))
        edit_button.setFixedSize(20, 20)
        edit_button.setToolTip('修改时长 / 页数 / 字数')
        edit_button.clicked.connect(lambda: self.edit_requested.emit(int(item['id'])))
        footer.addWidget(edit_button)
        if not item['is_read']:
            # 已在别的计划里也能继续加到其他计划；具体哪些计划可选由弹窗判断。
            plan_button = TransparentToolButton(FluentIcon.CALENDAR, self)
            plan_button.setIconSize(QSize(12, 12))
            plan_button.setFixedSize(20, 20)
            plan_button.setToolTip('添加到计划')
            plan_button.clicked.connect(
                lambda: self.plan_requested.emit(self.item))
            footer.addWidget(plan_button)
        footer.addStretch(1)
        info.addLayout(footer)
        layout.addLayout(info, 1)

        if item['is_read']:
            stamp = ReadStamp(
                item['media_type'], item['read_date'] or '', item['read_rating'] or 0, 96, self
            )
            layout.addWidget(stamp, 0, Qt.AlignVCenter)

        QTimer.singleShot(0, self._reelide)

    def _apply_theme(self, *_) -> None:
        self.setStyleSheet(surface_style('doulistDetailRow', 10))

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.open_requested.emit(self.item)
        super().mouseReleaseEvent(event)


class DoulistPage(QWidget):
    synced = Signal(dict)
    record_changed = Signal(str)

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setObjectName('doulistPage')
        self._lists = []
        self._selected_type = 'movie'
        self._current_doulist = None
        self._cards = []
        self._flow = None
        self._detail_rows = {}
        self._dirty = False
        # 卡片分批创建：一次性建几十张卡片会让切换页面卡住几百毫秒。
        self._card_queue: list = []
        self._card_items: dict[int, list] = {}
        self._card_parent = None
        self._card_generation = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 26, 20, 26)
        root.setSpacing(12)
        header = QHBoxLayout()
        header.setContentsMargins(12, 0, 12, 0)
        title_box = QVBoxLayout()
        title_box.setSpacing(3)
        title_box.addWidget(TitleLabel('豆列', self))
        subtitle = BodyLabel('自己创建和关注的片单/书单，按影视与书籍拆分。', self)
        subtitle.setTextColor('#5f6b7a', '#8d95a5')
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch(1)
        self.count_label = StrongBodyLabel('共 0 个', self)
        self.count_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        header.addWidget(self.count_label)
        self.type_switch = SegmentedSwitch(
            '影视豆列', '书籍豆列', 'movie', 'book', 210, 'doulistTypeSwitch', self
        )
        self.type_switch.changed.connect(self._set_type)
        header.addWidget(self.type_switch)
        self.sync_button = primary_button(FluentIcon.SYNC, '同步豆瓣', self)
        self.sync_button.clicked.connect(self.open_sync_dialog)
        header.addWidget(self.sync_button)
        root.addLayout(header)

        self.stack = QStackedWidget(self)
        self.outer_page = self._build_outer_page()
        self.detail_page = self._build_detail_page()
        self.stack.addWidget(self.outer_page)
        self.stack.addWidget(self.detail_page)
        root.addWidget(self.stack, 1)

        # 首次显示时再加载豆列，避免启动阶段构建全部卡片。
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
        self.back_button.setToolTip('返回豆列列表')
        self.back_button.clicked.connect(self._on_back_clicked)
        bar.addWidget(self.back_button)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        self.detail_title = TitleLabel('豆列', page)
        self.detail_meta = CaptionLabel('', page)
        self.detail_meta.setTextColor('#5f6b7a', '#b9b5aa')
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
        self.detail_open_button = PushButton('打开豆列', page)
        self.detail_open_button.setToolTip('在豆瓣打开当前豆列')
        self.detail_open_button.clicked.connect(self._open_current_in_douban)
        bar.addWidget(self.detail_open_button)
        self.detail_delete_button = PushButton('删除豆列', page)
        self.detail_delete_button.setToolTip('删除当前豆列（移到回收站）')
        self.detail_delete_button.clicked.connect(lambda: self.delete_doulist())
        bar.addWidget(self.detail_delete_button)
        layout.addLayout(bar)

        self.detail_scroll = SmoothScrollArea(page)
        self.detail_scroll.setWidgetResizable(True)
        self.detail_scroll.enableTransparentBackground()
        self.detail_scroll.setFrameShape(QFrame.NoFrame)
        self.detail_container = QWidget()
        self.detail_container.setStyleSheet('background:transparent;')
        self.detail_layout = QVBoxLayout(self.detail_container)
        self.detail_layout.setContentsMargins(0, 6, 16, 20)
        self.detail_layout.setSpacing(10)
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

    def _set_type(self, media_type: str) -> None:
        self._selected_type = media_type
        self.show_outer()
        self._build_outer_grid()

    def _build_outer_grid(self) -> None:
        if getattr(self, '_flow_drag', None) is not None:
            self._flow_drag.clear()
        self._clear_layout(self.outer_layout)
        self._cards = []
        self._flow = None
        # 停掉上一轮还在排队建卡的批次。
        self._card_generation += 1
        self._card_queue = []
        lists = [row for row in self._lists
                 if row['media_type'] == self._selected_type
                 or row['media_type'] not in ('movie', 'book')]
        created = sum(1 for row in lists if row['relation'] == 'created')
        followed = sum(1 for row in lists if row['relation'] == 'followed')
        total_items = sum(int(row['local_count'] or 0) for row in lists)
        total_read = sum(min(int(row['local_count'] or 0), int(row['read_count'] or 0))
                         for row in lists)
        title = '影视豆列' if self._selected_type == 'movie' else '书籍豆列'
        if lists:
            info = CaptionLabel(
                f'{title} · 共 {len(lists)} 个（我创建 {created} / 我关注 {followed}）'
                f' · {_count_text(self._selected_type, total_read, total_items)}'
                ' · 拖拽卡片可调整顺序',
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
            self._flow = flow
            self._card_parent = grid
            self._flow_drag = DragReorderController(
                grid, flow, self._on_doulists_reordered, self,
                scroll_area=self.outer_scroll, mode='flow')
            # 一次性建完几十张卡会卡住 300ms 以上，这里排队分批建，界面先出来再补卡片。
            self._card_items = {int(row['id']): self.db.doulist_items(int(row['id']))
                                for row in lists}
            self._card_queue = list(lists)
            # 首批少建几张，先把页面显示出来，剩下的交给定时器补。
            self._pump_cards(budget=3)
            self.outer_layout.addWidget(grid)
        else:
            empty = BodyLabel(f'还没有{title}，同步豆瓣时勾选「同步豆列」并填写 Cookie。', self.outer_container)
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet('color:#8d95a5; padding:70px 0;')
            self.outer_layout.addWidget(empty)
        self.outer_layout.addStretch(1)
        self.outer_scroll.verticalScrollBar().setValue(0)

    _CARD_BATCH = 6

    def _pump_cards(self, budget: int | None = None) -> None:
        """分批把排队中的豆列卡片建出来，每批建完就让出事件循环。"""
        if not self.isVisible():
            # 页面已经切走，剩下的卡片留到下次显示时再补，别在后台抢时间。
            return
        generation = self._card_generation
        budget = self._CARD_BATCH if budget is None else budget
        while budget > 0 and self._card_queue:
            doulist = self._card_queue.pop(0)
            items = self._card_items.get(int(doulist['id']), [])
            card = DoulistListCard(doulist, items, self._card_parent)
            card.open_requested.connect(self.show_detail)
            card.delete_requested.connect(self.delete_doulist)
            self._flow.addWidget(card)
            self._cards.append(card)
            budget -= 1
        if self._card_queue:
            QTimer.singleShot(
                0, lambda: self._card_generation == generation and self._pump_cards())
        else:
            drag = getattr(self, '_flow_drag', None)
            if drag is not None:
                drag.set_rows([(card, int(card.doulist['id'])) for card in self._cards])

    def _on_doulists_reordered(self, keys) -> None:
        self.db.reorder_doulists(keys, (self._selected_type, 'mixed'))
        cards = {int(card.doulist['id']): card for card in self._cards}
        ordered = [cards[key] for key in keys if key in cards]
        if not ordered or self._flow is None:
            return
        parent = self._flow.parentWidget()
        if parent is not None:
            parent.setUpdatesEnabled(False)
        try:
            for card in self._cards:
                self._flow.removeWidget(card)
            for card in ordered:
                self._flow.addWidget(card)
            self._cards = ordered
            order = {key: index for index, key in enumerate(keys)}
            positions = {id(row): index for index, row in enumerate(self._lists)}
            self._lists.sort(
                key=lambda row: order.get(int(row['id']), positions[id(row)]))
            self._flow.invalidate()
            self._flow.setGeometry(self._flow.geometry())
            self._flow_drag.set_rows(
                [(card, int(card.doulist['id'])) for card in ordered])
        finally:
            if parent is not None:
                parent.setUpdatesEnabled(True)
                parent.update()

    def refresh(self) -> None:
        self._dirty = False
        self.show_outer()
        self._lists = self.db.list_doulists()
        visible = [row for row in self._lists
                   if row['media_type'] == self._selected_type
                   or row['media_type'] not in ('movie', 'book')]
        self.count_label.setText(f'共 {len(visible)} 个')
        self._build_outer_grid()

    def mark_dirty(self) -> None:
        self._dirty = True

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._dirty:
            self.refresh()
        if self._card_queue:
            # 上次切走时没建完，这里接着补。
            self._pump_cards()

    def show_detail(self, doulist_id: int, keep_scroll: bool = False) -> None:
        doulist = next((row for row in self._lists if int(row['id']) == int(doulist_id)), None)
        if not doulist:
            return
        scroll_value = self.detail_scroll.verticalScrollBar().value() if keep_scroll else 0
        self._current_doulist = doulist
        relation = RELATION_LABELS.get(doulist['relation'], '豆列')
        media = MEDIA_LABELS.get(doulist['media_type'], '混合')
        self.detail_title.setText(doulist['title'])
        total = int(doulist['local_count'] or 0)
        read = min(total, int(doulist['read_count'] or 0))
        self.detail_meta.setText(
            f'{relation} · {media} · {_count_text(doulist["media_type"], read, total)}'
            ' · 拖拽条目可调整顺序'
        )
        self.detail_progress.setRange(0, max(1, total))
        self.detail_progress.setValue(read)
        self.detail_progress.setVisible(total > 0)
        items = self.db.doulist_items(int(doulist_id))
        self._drag.clear()
        self._clear_layout(self.detail_layout)
        self._detail_rows = {}
        if not items:
            empty = BodyLabel('这个豆列没有可展示的影视/图书条目。', self.detail_container)
            empty.setAlignment(Qt.AlignCenter)
            empty.setStyleSheet('color:#8d95a5; padding:60px 0;')
            self.detail_layout.addWidget(empty)
            self._drag.clear()
        else:
            word_counts = self.db.word_count_map('book', include_items=True)
            movie_intros = self.db.intro_map('movie')
            movie_record_intros = movie_intros
            book_record_intros = self.db.intro_map('book')
            existing = {(r['media_type'], str(r['subject_id']))
                        for r in self.db.list_all_records()}
            drag_rows = []
            for item in items:
                record_intros = (movie_record_intros if item['media_type'] == 'movie'
                                 else book_record_intros)
                row = DoulistDetailRow(
                    item, word_counts, movie_intros, self.detail_container,
                    record_intros=record_intros)
                row._database = self.db
                row.edit_requested.connect(self.edit_item_meta)
                row.open_requested.connect(self.open_item)
                row.plan_requested.connect(self.add_item_to_plan)
                if (item['media_type'], str(item['subject_id'])) in existing:
                    row.setToolTip('点击查看记录详情')
                else:
                    row.setToolTip('点击查看条目详情')
                self.detail_layout.addWidget(row)
                self._detail_rows[int(item['id'])] = row
                drag_rows.append((row, int(item['id'])))
            self._drag.set_rows(drag_rows)
        self.detail_layout.addStretch(1)
        self.detail_scroll.verticalScrollBar().setValue(scroll_value)
        self.stack.setCurrentWidget(self.detail_page)

    def _on_items_reordered(self, keys) -> None:
        self.db.reorder_doulist_items(keys)
        mapping = {key: widget for widget, key in self._drag.rows}
        ordered = [(mapping[key], key) for key in keys if key in mapping]
        if not ordered:
            return
        self.detail_container.setUpdatesEnabled(False)
        try:
            for index, (widget, _key) in enumerate(ordered):
                self.detail_layout.insertWidget(index, widget)
            self._drag.set_rows(ordered)
        finally:
            self.detail_container.setUpdatesEnabled(True)
            self.detail_container.update()

    def open_item(self, item) -> None:
        record = self.db.find_record_any(item['media_type'], str(item['subject_id']))
        if record is None:
            # 豆列里有、记录里还没有的条目：先看条目详情，别直接把人扔进浏览器。
            source = (f'来自豆列「{self._current_doulist["title"]}」'
                      if self._current_doulist else '豆列')
            open_item_detail(self.db, item, self.window(), source)
            return
        if open_record_detail(self.db, record, self.window()):
            if self._current_doulist:
                self.show_detail(int(self._current_doulist['id']), keep_scroll=True)
            self.record_changed.emit(record['media_type'])

    def edit_item_meta(self, item_id: int) -> None:
        row = self._detail_rows.get(int(item_id))
        if row is None:
            return
        item = row.item
        dialog = MediaMetaDialog(
            self.db, item['media_type'], str(item['subject_id']), item['title'] or '',
            item['intro'] or '', self.window(),
        )
        if dialog.exec() and self._current_doulist:
            self.show_detail(int(self._current_doulist['id']), keep_scroll=True)

    def add_item_to_plan(self, item) -> None:
        """豆列里未看/未读的条目：直接放进计划文件夹。"""
        media_type = item['media_type']
        folders = self.db.list_plan_folders(media_type)
        if folders:
            dialog = PlanFolderPickerDialog(self.db, media_type,
                                            item['title'] or '',
                                            str(item['subject_id']), self.window())
            if not dialog.exec():
                return
            folder_id = dialog.folder_id()
        else:
            folder_id = self.db.add_plan_folder(media_type, '默认计划') or 0
        if not folder_id:
            return
        if str(item['subject_id']) in self.db.plan_subject_ids(media_type, folder_id):
            InfoBar.info('已在计划中', f"「{item['title']}」已经在这个计划里了。",
                         parent=self, position=InfoBarPosition.TOP, duration=4000)
            return
        folder_title = next((row['title'] for row in folders
                             if int(row['id']) == int(folder_id)), '计划')
        self.db.add_plan_item({
            'media_type': media_type,
            'subject_id': item['subject_id'],
            'title': item['title'],
            'url': item['url'],
            'cover_url': item['cover_url'],
            'cover_path': item['cover_path'],
            'source': 'doulist',
            'source_id': item['id'],
        }, folder_id=folder_id)
        InfoBar.success('已添加到计划', f"「{item['title']}」已添加到「{folder_title}」。",
                        parent=self, position=InfoBarPosition.TOP, duration=4000)
        if self._current_doulist:
            self.show_detail(int(self._current_doulist['id']), keep_scroll=True)
        self.record_changed.emit(media_type)

    def delete_doulist(self, doulist_id=None) -> None:
        if doulist_id is None and self._current_doulist:
            doulist_id = int(self._current_doulist['id'])
        if not doulist_id:
            return
        doulist = next((row for row in self._lists if int(row['id']) == int(doulist_id)), None)
        if not doulist:
            return
        box = MessageBox(
            '删除豆列',
            f'将「{doulist["title"]}」移到回收站？\n可在回收站中恢复或彻底删除。',
            self.window(),
        )
        box.yesButton.setText('删除')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        self.db.soft_delete_doulist(int(doulist_id))
        if self._current_doulist and int(self._current_doulist['id']) == int(doulist_id):
            self._current_doulist = None
        self.refresh()
        InfoBar.success('已移到回收站', f'「{doulist["title"]}」已移到回收站。',
                        parent=self, position=InfoBarPosition.TOP)

    def _on_back_clicked(self) -> None:
        self.show_outer()
        self.refresh()

    def show_outer(self) -> None:
        self.stack.setCurrentWidget(self.outer_page)

    def _open_current_in_douban(self) -> None:
        if self._current_doulist and self._current_doulist['url']:
            QDesktopServices.openUrl(QUrl(self._current_doulist['url']))

    def open_sync_dialog(self) -> None:
        dialog = SyncDialog(self.db, self.window())
        dialog.synced.connect(self._on_synced)
        dialog.exec()

    def _on_synced(self, result: dict) -> None:
        self.refresh()
        self.synced.emit(result)
