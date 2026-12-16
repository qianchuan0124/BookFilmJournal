import re
from collections import OrderedDict
from functools import lru_cache
from html import escape
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QSize, QTimer, Qt, QThreadPool, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout

from qfluentwidgets import (
    CardWidget, FluentIcon, TransparentToolButton, ToolTipFilter, isDarkTheme, qconfig,
)

from app.top250 import rank_of
from app.ui.badges import BadgeLabel
from app.ui.formatting import display_title
from app.config import CACHE_DIR, MEDIA_LABELS, ROOT
from app.cover_sync import is_custom_cover
from app.media_meta import book_stats_text_full, community_rating, movie_stats_text


def _elide_to_lines(label, text: str, width: int, max_lines: int, wrap=None) -> str:
    """把文本裁到 label 在 width 下最多 max_lines 行，超出部分用省略号收尾。

    行数交给 QLabel 自己算：短评里的 emoji 会走彩色字体回退，QFontMetrics /
    QTextLayout 量出的宽度比实际渲染窄，按预算裁好的行在 QLabel 里会多折一行，
    固定高度下首行与末行各被切掉一半。wrap 用于搜索高亮，保证量的是富文本。
    """
    # 先套用样式表里的字体，否则按默认字体量出来的行数到显示时会变。
    label.ensurePolished()
    limit = QFontMetrics(label.font()).lineSpacing() * max_lines + 2
    label.setFixedHeight(limit)

    def show(chunk: str) -> bool:
        label.setText(wrap(chunk) if wrap else chunk)
        return label.heightForWidth(width) <= limit

    text = re.sub(r'\s+', ' ', text or '').strip()
    if not text:
        show('')
        return ''
    if show(text):
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if show(text[:mid].rstrip() + '…'):
            low = mid
        else:
            high = mid - 1
    elided = text[:low].rstrip() + '…'
    show(elided)
    return elided


_TONES = {
    'title': ('#1c1917', '#f5f5f4'),
    'muted': ('#57534e', '#8d95a5'),
    'gold': ('#a66f14', '#e5b45f'),
}


def _apply_tone(label: QLabel) -> None:
    """按深浅主题给卡片内的文字上色；颜色未变时跳过重复 setStyleSheet 避免切换卡顿。"""
    colors = label.property('cardColors')
    if colors:
        light, dark = colors
    else:
        tone = label.property('cardTone')
        if not tone:
            return
        light, dark = _TONES[tone]
    hex_color = dark if isDarkTheme() else light
    if label.property('appliedToneColor') == hex_color:
        return
    label.setProperty('appliedToneColor', hex_color)
    color = QColor(hex_color)
    palette = label.palette()
    palette.setColor(QPalette.WindowText, color)
    palette.setColor(QPalette.Text, color)
    label.setPalette(palette)
    label.setStyleSheet(f'color:{hex_color}; background:transparent;')


class _ClickableLabel(QLabel):
    clicked = Signal()

    def _emit_clicked(self) -> None:
        self.clicked.emit()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.LeftButton:
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        if event.button() == Qt.LeftButton and self.rect().contains(
                event.position().toPoint()):
            event.accept()
            QTimer.singleShot(0, self, self._emit_clicked)
            return
        super().mouseReleaseEvent(event)


def _text_label(parent, text: str, size: int = 12, weight=QFont.Weight.Normal,
                tone: str = 'muted', colors=None, clickable: bool = False) -> QLabel:
    label = (_ClickableLabel if clickable else QLabel)(text, parent)
    font = QFont(label.font())
    font.setPixelSize(size)
    font.setWeight(weight)
    label.setFont(font)
    if colors:
        label.setProperty('cardColors', tuple(colors))
    else:
        label.setProperty('cardTone', tone)
    _apply_tone(label)
    return label


def _highlight_html(text: str, keyword: str) -> str:
    if not keyword:
        return escape(text).replace('\n', '<br>')
    parts = []
    last = 0
    for match in re.finditer(re.escape(keyword), text, re.IGNORECASE):
        parts.append(escape(text[last:match.start()]))
        parts.append(
            '<span style="background-color:#e5b45f;color:#171a20;border-radius:2px;">'
            + escape(match.group(0)) + '</span>'
        )
        last = match.end()
    parts.append(escape(text[last:]))
    return ''.join(parts).replace('\n', '<br>')


def _cover_pixmap(path: str, width: int, height: int, fill: bool = False) -> QPixmap:
    if not path:
        return _empty_pixmap(width, height)
    full = Path(path)
    if not full.is_absolute():
        full = ROOT / full
    if not full.exists():
        return _empty_pixmap(width, height)
    try:
        stamp = full.stat().st_mtime_ns
    except OSError:
        stamp = 0
    # 同一张封面会被几十张卡片反复取用，读文件加解码要几毫秒，这里按尺寸缓存。
    key = f'{full}|{width}x{height}|{int(bool(fill))}'
    hit = _sync_pixmap_cache.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    thumb = _thumb_path(full, width, height, fill)
    try:
        if thumb.exists() and thumb.stat().st_mtime_ns >= stamp:
            cached = QPixmap(str(thumb))
            if not cached.isNull():
                _remember_pixmap(key, stamp, cached)
                return cached
    except OSError:
        pass
    pixmap = _scaled_cover(str(full), width, height, fill, stamp)
    _remember_pixmap(key, stamp, pixmap)
    return pixmap


_sync_pixmap_cache: dict[str, tuple[int, QPixmap]] = {}
_SYNC_CACHE_LIMIT = 120


def _remember_pixmap(key: str, stamp: int, pixmap: QPixmap) -> None:
    _sync_pixmap_cache[key] = (stamp, pixmap)
    while len(_sync_pixmap_cache) > _SYNC_CACHE_LIMIT:
        _sync_pixmap_cache.pop(next(iter(_sync_pixmap_cache)))


def _cover_bg_color() -> str:
    return '#1c212b' if isDarkTheme() else '#ede9e1'


def _empty_pixmap(width: int, height: int) -> QPixmap:
    canvas = QPixmap(width, height)
    canvas.fill(QColor(_cover_bg_color()))
    return canvas


_THUMB_DIR = CACHE_DIR / 'cover_thumbs'
_PIXMAP_CACHE_LIMIT = 400


def _thumb_path(full: Path, width: int, height: int, fill: bool) -> Path:
    tag = f'{width}x{height}{"f" if fill else ""}'
    return _THUMB_DIR / tag / f'{full.stem}.jpg'


def _render_cover_image(full: Path, width: int, height: int, fill: bool) -> QImage:
    """在工作线程中生成（或读取已缓存的）缩略图。"""
    thumb = _thumb_path(full, width, height, fill)
    try:
        source_stamp = full.stat().st_mtime_ns
    except OSError:
        return QImage()
    try:
        if thumb.exists() and thumb.stat().st_mtime_ns >= source_stamp:
            cached = QImage(str(thumb))
            if not cached.isNull():
                return cached
    except OSError:
        pass
    image = QImage(str(full))
    if image.isNull():
        return image
    mode = Qt.KeepAspectRatioByExpanding if fill else Qt.KeepAspectRatio
    scaled = image.scaled(width, height, mode, Qt.SmoothTransformation)
    canvas = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    canvas.fill(QColor(_cover_bg_color()))
    painter = QPainter(canvas)
    painter.drawImage((width - scaled.width()) // 2, (height - scaled.height()) // 2,
                      scaled)
    painter.end()
    try:
        thumb.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(str(thumb), 'JPEG', 88)
    except OSError:
        pass
    return canvas


class _CoverSignals(QObject):
    ready = Signal(str, int, int, QImage)


class _CoverTask(QRunnable):
    def __init__(self, key: str, full: Path, width: int, height: int, fill: bool,
                 signals: _CoverSignals):
        super().__init__()
        self.key = key
        self.full = full
        self.width = width
        self.height = height
        self.fill = fill
        self.signals = signals

    def run(self) -> None:
        try:
            image = _render_cover_image(self.full, self.width, self.height, self.fill)
            self.signals.ready.emit(self.key, self.width, self.height, image)
        except RuntimeError:
            pass


_cover_signals = None
_cover_pool = None
_pixmap_cache: OrderedDict = OrderedDict()
_pending_requests: dict[str, list] = {}


def _ensure_cover_loader() -> None:
    global _cover_signals, _cover_pool
    if _cover_signals is None:
        _cover_signals = _CoverSignals()
        _cover_signals.ready.connect(_on_cover_ready)
        _cover_pool = QThreadPool.globalInstance()


def _on_cover_ready(key: str, width: int, height: int, image: QImage) -> None:
    callbacks = _pending_requests.pop(key, [])
    pixmap = _empty_pixmap(width, height) if image.isNull() else QPixmap.fromImage(image)
    _pixmap_cache[key] = pixmap
    _pixmap_cache.move_to_end(key)
    while len(_pixmap_cache) > _PIXMAP_CACHE_LIMIT:
        _pixmap_cache.popitem(last=False)
    for callback in callbacks:
        try:
            callback(pixmap)
        except RuntimeError:
            pass


def request_cover(path: str, width: int, height: int, fill, callback,
                  prefer_sync: bool = False) -> None:
    """异步获取封面缩略图；命中内存或磁盘缩略图时同步返回，避免切页首帧闪黑框。"""
    if not path:
        callback(_empty_pixmap(width, height))
        return
    full = Path(path)
    if not full.is_absolute():
        full = ROOT / full
    if not full.exists():
        callback(_empty_pixmap(width, height))
        return
    key = f'{full}|{width}x{height}|{int(bool(fill))}'
    cached = _pixmap_cache.get(key)
    if cached is not None:
        _pixmap_cache.move_to_end(key)
        callback(cached)
        return
    # 磁盘缩略图已存在时同步直读（194x272 JPEG <0.3ms），避免切页首帧先闪黑框再出图。
    thumb = _thumb_path(full, width, height, bool(fill))
    try:
        if thumb.exists() and thumb.stat().st_mtime_ns >= full.stat().st_mtime_ns:
            thumb_pixmap = QPixmap(str(thumb))
            if not thumb_pixmap.isNull():
                _pixmap_cache[key] = thumb_pixmap
                _pixmap_cache.move_to_end(key)
                while len(_pixmap_cache) > _PIXMAP_CACHE_LIMIT:
                    _pixmap_cache.popitem(last=False)
                callback(thumb_pixmap)
                return
    except OSError:
        pass
    if prefer_sync:
        image = _render_cover_image(full, width, height, bool(fill))
        pixmap = _empty_pixmap(width, height) if image.isNull() else QPixmap.fromImage(image)
        _pixmap_cache[key] = pixmap
        _pixmap_cache.move_to_end(key)
        while len(_pixmap_cache) > _PIXMAP_CACHE_LIMIT:
            _pixmap_cache.popitem(last=False)
        callback(pixmap)
        return
    callbacks = _pending_requests.setdefault(key, [])
    callbacks.append(callback)
    if len(callbacks) == 1:
        _ensure_cover_loader()
        _cover_pool.start(_CoverTask(key, full, width, height, fill, _cover_signals))


@lru_cache(maxsize=600)
def _scaled_cover(full_path: str, width: int, height: int, fill: bool,
                  mtime_ns: int) -> QPixmap:
    canvas = _empty_pixmap(width, height)
    pixmap = QPixmap(full_path)
    if pixmap.isNull():
        return canvas
    if fill:
        scaled = pixmap.scaled(width, height, Qt.KeepAspectRatioByExpanding,
                               Qt.SmoothTransformation)
        painter = QPainter(canvas)
        painter.drawPixmap((width - scaled.width()) // 2,
                           (height - scaled.height()) // 2, scaled)
        painter.end()
        return canvas
    scaled = pixmap.scaled(width, height, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    painter = QPainter(canvas)
    painter.drawPixmap((width - scaled.width()) // 2, (height - scaled.height()) // 2, scaled)
    painter.end()
    return canvas


class RecordCard(CardWidget):
    """横向图文手账卡片：左侧封面，右侧标题/日期/评分/元信息/短评/快捷操作。"""
    edit_requested = Signal(int)
    plan_requested = Signal(int)
    detail_requested = Signal(int)
    link_requested = Signal(str)
    delete_requested = Signal(int)
    cover_requested = Signal(int)
    notes_requested = Signal(int)

    COVER_W = 96
    COVER_H = 136
    CARD_H = 160

    def __init__(self, record, parent=None, highlight: str = '',
                 sync_cover: bool = False, note_count: int = 0):
        super().__init__(parent)
        self.record = record
        self.highlight = (highlight or '').strip()
        self.note_count = int(note_count or 0)
        self._notes_action_mode = False
        self.setObjectName('recordCard')
        self.comment = record['comment'] or ''
        self.summary = ''
        # 没有个人短评时，看完/看完的记录同样用豆瓣简介兜底。
        try:
            self.summary = (record['summary'] or '').strip()
        except (IndexError, KeyError):
            self.summary = ''
        self.setMinimumWidth(340)
        self.setFixedHeight(self.CARD_H)
        self.setBorderRadius(12)
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)
        self.setClickEnabled(True)
        self.setCursor(Qt.PointingHandCursor)
        self.clicked.connect(lambda: self.detail_requested.emit(int(self.record['id'])))

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 12, 14, 12)
        root.setSpacing(14)

        cover = QLabel(self)
        cover.setFixedSize(self.COVER_W, self.COVER_H)
        cover.setAlignment(Qt.AlignCenter)
        cover.setPixmap(_empty_pixmap(self.COVER_W, self.COVER_H))
        cover.setStyleSheet(f'background:{_cover_bg_color()}; border-radius:6px;')
        self.cover_label = cover
        # 同步角标只有自定义封面才有，先不建，省下每个卡片一次标签构造。
        self.cover_sync_tag = None
        root.addWidget(cover)
        self._request_cover(record['cover_path'] or '', prefer_sync=sync_cover)
        self._sync_tag(is_custom_cover(
            record['media_type'], record['subject_id'], record['cover_path'] or ''))

        body = QVBoxLayout()
        body.setContentsMargins(0, 1, 0, 0)
        body.setSpacing(5)
        self.box = body

        top = QHBoxLayout()
        top.setSpacing(6)
        title = _text_label(self, '', 15, QFont.Weight.DemiBold, 'title')
        title.setMinimumWidth(40)
        self.title_label = title
        self.title_text = display_title(record['title'] or '')
        title.setToolTip(record['title'] or '')
        top.addWidget(title, 1)
        self._top_row = top

        top_rank = rank_of(record['media_type'], record['subject_id'])
        if top_rank:
            top_badge = BadgeLabel('TOP250', self)
            top_badge.setToolTip(f'豆瓣 Top250 第 {top_rank} 名（点击查看榜单）')
            top_badge.clicked.connect(self._open_top250)
            self.top_badge = top_badge
            top.addWidget(top_badge, 0, Qt.AlignVCenter)
        else:
            self.top_badge = None

        local = _text_label(self, '本地', size=11, tone='gold')
        local.setToolTip('本地修改过的评分/短评/日期，同步时不会覆盖')
        local.setVisible(bool(
            record['date_overridden'] or record['rating_overridden']
            or record['comment_overridden']
        ))
        self.local_label = local
        top.addWidget(local)

        date_text = self._short_date(record['effective_date'] or record['marked_date'])
        date_label = _text_label(self, date_text, size=11)
        date_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.date_label = date_label
        top.addWidget(date_label)
        body.addLayout(top)

        meta = QHBoxLayout()
        meta.setSpacing(8)
        star_label = _text_label(self, self._rating_text(record), size=12, tone='gold')
        self.star_label = star_label
        meta.addWidget(star_label)

        stats_label = _text_label(self, self._stats_text(record), size=12)
        if record['book_file']:
            stats_label.setToolTip(record['book_file'])
        self.stats_label = stats_label
        meta.addWidget(stats_label, 1)

        note_label = _text_label(self, '', size=11, tone='gold', clickable=True)
        note_label.setVisible(self.note_count > 0)
        if self.note_count > 0:
            note_label.setText(f'{self.note_count} 条笔记')
            note_label.setToolTip('打开查看')
            note_label.setCursor(Qt.PointingHandCursor)
        note_label.clicked.connect(
            lambda: self.notes_requested.emit(int(self.record['id'])))
        self.note_label = note_label
        meta.addWidget(note_label)
        body.addLayout(meta)

        comment_label = _text_label(self, '', size=12)
        comment_label.setWordWrap(True)
        comment_label.setAlignment(Qt.AlignLeft | Qt.AlignTop)
        self.comment_text = re.sub(r'\s+', ' ', self.comment).strip()
        self.comment_label = comment_label
        body.addWidget(comment_label, 1)

        actions = QHBoxLayout()
        actions.setSpacing(3)
        if record['status'] == 'wish':
            type_text = '想看' if record['media_type'] == 'movie' else '想读'
        else:
            type_text = MEDIA_LABELS[record['media_type']]
        type_label = _text_label(self, type_text, size=11, tone='gold')
        self.type_label = type_label
        actions.addWidget(type_label)
        actions.addStretch(1)
        cover_button = TransparentToolButton(FluentIcon.PHOTO, self)
        cover_button.setIconSize(QSize(13, 13))
        cover_button.setFixedSize(24, 24)
        cover_button.setToolTip('更换封面')
        cover_button.installEventFilter(ToolTipFilter(cover_button))
        cover_button.clicked.connect(self._on_cover_or_notes_clicked)
        self.cover_button = cover_button
        actions.addWidget(cover_button)
        link_button = TransparentToolButton(FluentIcon.LINK, self)
        link_button.setIconSize(QSize(13, 13))
        link_button.setFixedSize(24, 24)
        link_button.setToolTip('打开豆瓣条目')
        link_button.installEventFilter(ToolTipFilter(link_button))
        link_button.clicked.connect(lambda: self.link_requested.emit(self.record['url'] or ''))
        actions.addWidget(link_button)
        if record['status'] == 'wish':
            plan_button = TransparentToolButton(FluentIcon.CALENDAR, self)
            plan_button.setIconSize(QSize(13, 13))
            plan_button.setFixedSize(24, 24)
            plan_button.setToolTip('添加到计划')
            plan_button.installEventFilter(ToolTipFilter(plan_button))
            plan_button.clicked.connect(lambda: self.plan_requested.emit(int(self.record['id'])))
            actions.addWidget(plan_button)
        else:
            edit_button = TransparentToolButton(FluentIcon.EDIT, self)
            edit_button.setIconSize(QSize(13, 13))
            edit_button.setFixedSize(24, 24)
            edit_button.setToolTip('编辑日期、评分与短评')
            edit_button.installEventFilter(ToolTipFilter(edit_button))
            edit_button.clicked.connect(lambda: self.edit_requested.emit(int(self.record['id'])))
            actions.addWidget(edit_button)
        delete_button = TransparentToolButton(FluentIcon.DELETE, self)
        delete_button.setIconSize(QSize(13, 13))
        delete_button.setFixedSize(24, 24)
        delete_button.setToolTip('删除（移到回收站）')
        delete_button.installEventFilter(ToolTipFilter(delete_button))
        delete_button.clicked.connect(lambda: self.delete_requested.emit(int(self.record['id'])))
        actions.addWidget(delete_button)
        body.addLayout(actions)
        root.addLayout(body, 1)

        self._tone_labels = [
            title, stats_label, star_label, date_label, local,
            note_label, comment_label, type_label,
        ]
        qconfig.themeChanged.connect(self._apply_theme)
        self.destroyed.connect(self._disconnect_theme)
        self._relayout_texts()
        self.set_highlight(self.highlight)

    @staticmethod
    def _short_date(raw: str) -> str:
        text = str(raw or '').strip()
        if len(text) >= 10 and text[4] == '-' and text[7] == '-':
            return text[5:10]
        return text or '未设置'

    def _open_top250(self) -> None:
        from app.ui.dialogs import open_top250
        open_top250(self.window(), self.record['media_type'],
                    str(self.record['subject_id']),
                    db=getattr(self.window(), 'db', None))

    @staticmethod
    def _rating_text(record) -> str:
        stars = int(record['rating'] or 0)
        if stars:
            return '★' * stars + '☆' * (5 - stars)
        score = community_rating(record['media_type'], record['subject_id'])
        if score > 0:
            return f'豆瓣 {score:.1f}'
        return '未评分'

    @staticmethod
    def _stats_text(record) -> str:
        if record['media_type'] == 'book':
            return book_stats_text_full(record['subject_id'], int(record['word_count'] or 0))
        return movie_stats_text(record['intro'] or '', record['subject_id'])

    def _text_width(self) -> int:
        # 左侧封面 96 + 间距 14 + 左右边距 12+14 = 136
        return max(160, self.width() - (self.COVER_W + 40))

    def _relayout_texts(self) -> None:
        w = self._text_width()
        reserved = self.date_label.sizeHint().width() + 8
        if self.local_label.isVisible():
            reserved += 38
        if self.top_badge is not None and self.top_badge.isVisible():
            reserved += self.top_badge.sizeHint().width() + 6
        title_w = max(80, w - reserved)
        self.title_label.ensurePolished()
        fm_title = QFontMetrics(self.title_label.font())
        actual = self.title_label.width()
        if actual > 20:
            title_w = actual
        elided_title = fm_title.elidedText(self.title_text, Qt.ElideRight, max(40, title_w))
        if not self.highlight:
            self.title_label.setTextFormat(Qt.PlainText)
            self.title_label.setText(elided_title)
        else:
            self.title_label.setTextFormat(Qt.RichText)
            self.title_label.setText(_highlight_html(elided_title, self.highlight))
        if self.comment_text:
            self.comment_label.setVisible(True)
            if not self.highlight:
                self.comment_label.setTextFormat(Qt.PlainText)
                _elide_to_lines(self.comment_label, self.comment_text, w, 3)
            else:
                self.comment_label.setTextFormat(Qt.RichText)
                elided = _elide_to_lines(
                    self.comment_label, self.comment_text, w, 3,
                    wrap=lambda chunk: _highlight_html(chunk, self.highlight),
                )
                self.comment_label.setText(_highlight_html(elided, self.highlight))
        elif self.summary:
            # 想读/想看没有个人短评，用豆瓣简介填这一格，便于判断要不要看。
            self.comment_label.setTextFormat(Qt.PlainText)
            _elide_to_lines(self.comment_label, self.summary, w, 3)
            self.comment_label.setVisible(True)
        else:
            self.comment_label.setTextFormat(Qt.PlainText)
            self.comment_label.setText('暂无短评，点击查看详情或补写感想')
            self.comment_label.setVisible(True)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout_texts()

    def _disconnect_theme(self, *_) -> None:
        try:
            qconfig.themeChanged.disconnect(self._apply_theme)
        except (TypeError, RuntimeError):
            pass

    def _apply_theme(self) -> None:
        for label in self._tone_labels:
            _apply_tone(label)
        self.cover_label.setStyleSheet(f'background:{_cover_bg_color()}; border-radius:6px;')
        try:
            self.setBackgroundColor(self._normalBackgroundColor())
        except Exception:
            pass
        if not (self.record['cover_path'] or ''):
            self.cover_label.setPixmap(_empty_pixmap(self.COVER_W, self.COVER_H))
        self.update()

    def _sync_tag(self, visible: bool) -> None:
        """自定义封面角标：需要时才建，避免每张卡都多一个标签。"""
        if visible and self.cover_sync_tag is None:
            tag = QLabel(' 同步 ', self.cover_label)
            tag.setStyleSheet(
                'color:#241804; background:rgba(229,180,95,0.92); border-radius:8px;'
                ' font-size:9px; font-weight:600; padding:0 2px;')
            tag.setToolTip('自定义封面，豆瓣无法重新获取，会随云同步保存')
            tag.adjustSize()
            tag.move(self.COVER_W - tag.width() - 5, 5)
            tag.show()
            self.cover_sync_tag = tag
            return
        if self.cover_sync_tag is not None:
            self.cover_sync_tag.setVisible(visible)

    def _request_cover(self, path: str, prefer_sync: bool = False) -> None:
        request_cover(
            path, self.COVER_W, self.COVER_H, True,
            lambda pixmap, target=path: self._apply_cover(target, pixmap),
            prefer_sync=prefer_sync,
        )

    def _apply_cover(self, path: str, pixmap: QPixmap) -> None:
        if (self.record['cover_path'] or '') != path:
            return
        try:
            self.cover_label.setPixmap(pixmap)
        except RuntimeError:
            pass

    def set_notes_action_mode(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self._notes_action_mode:
            return
        self._notes_action_mode = enabled
        self.cover_button.setIcon(FluentIcon.DOCUMENT if enabled else FluentIcon.PHOTO)
        self.cover_button.setToolTip('查看笔记' if enabled else '更换封面')

    def _on_cover_or_notes_clicked(self) -> None:
        rid = int(self.record['id'])
        if self._notes_action_mode:
            self.notes_requested.emit(rid)
        else:
            self.cover_requested.emit(rid)

    def update_record(self, record, highlight: str = '', force_cover: bool = False,
                      note_count: int = None) -> None:
        old_cover = self.record['cover_path'] or ''
        self.record = record
        self.comment = record['comment'] or ''
        try:
            self.summary = (record['summary'] or '').strip()
        except (IndexError, KeyError):
            self.summary = ''
        if note_count is not None:
            self.note_count = int(note_count or 0)
            self.note_label.setText(f'{self.note_count} 条笔记' if self.note_count > 0 else '')
            self.note_label.setVisible(self.note_count > 0)
            self.note_label.setToolTip('打开查看' if self.note_count > 0 else '')
            self.note_label.setCursor(
                Qt.PointingHandCursor if self.note_count > 0 else Qt.ArrowCursor)
        if force_cover or (record['cover_path'] or '') != old_cover:
            self._request_cover(record['cover_path'] or '')
        self.title_text = display_title(record['title'] or '')
        self.title_label.setToolTip(record['title'] or '')
        self.stats_label.setText(self._stats_text(record))
        self.stats_label.setToolTip(record['book_file'] or '')
        self.star_label.setText(self._rating_text(record))
        top_rank = rank_of(record['media_type'], record['subject_id'])
        if top_rank and self.top_badge is None:
            self.top_badge = BadgeLabel('TOP250', self)
            self.top_badge.clicked.connect(self._open_top250)
            self._top_row.insertWidget(1, self.top_badge, 0, Qt.AlignVCenter)
        if self.top_badge is not None:
            self.top_badge.setVisible(bool(top_rank))
            self.top_badge.setToolTip(
                f'豆瓣 Top250 第 {top_rank} 名（点击查看榜单）' if top_rank else '')
        self.date_label.setText(
            self._short_date(record['effective_date'] or record['marked_date'])
        )
        self.local_label.setVisible(bool(
            record['date_overridden'] or record['rating_overridden']
            or record['comment_overridden']
        ))
        self._sync_tag(is_custom_cover(
            record['media_type'], record['subject_id'], record['cover_path'] or ''))
        if record['status'] == 'wish':
            type_text = '想看' if record['media_type'] == 'movie' else '想读'
        else:
            type_text = MEDIA_LABELS[record['media_type']]
        self.type_label.setText(type_text)
        self.comment_text = re.sub(r'\s+', ' ', self.comment).strip()
        self.set_highlight(highlight)

    def _sync_height(self) -> None:
        if self.height() != self.CARD_H:
            self.setFixedHeight(self.CARD_H)

    def set_highlight(self, keyword: str) -> None:
        self.highlight = (keyword or '').strip()
        self._relayout_texts()

    def _set_label_text(self, label, text: str, max_lines: int) -> None:
        if not self.highlight:
            label.setTextFormat(Qt.PlainText)
            label.setText(text)
            return
        label.setTextFormat(Qt.RichText)
        elided = _elide_to_lines(
            label, text, self._text_width(), max_lines,
            wrap=lambda chunk: _highlight_html(chunk, self.highlight))
        label.setText(_highlight_html(elided, self.highlight))

    def _normalBackgroundColor(self):
        return QColor(255, 255, 255, 13) if isDarkTheme() else QColor('#fdfcf9')

    def _backdrop_color(self) -> QColor:
        """卡片下方（窗口）的底色，用于把半透明卡片压成不透明色。"""
        if not isDarkTheme():
            return QColor('#f3efe6')
        color = getattr(self.window(), 'backgroundColor', None)
        if isinstance(color, QColor):
            return QColor(color)
        return QColor(32, 32, 32)

    @staticmethod
    def _flatten(color: QColor, backdrop: QColor) -> QColor:
        alpha = color.alphaF()
        return QColor(
            round(color.red() * alpha + backdrop.red() * (1 - alpha)),
            round(color.green() * alpha + backdrop.green() * (1 - alpha)),
            round(color.blue() * alpha + backdrop.blue() * (1 - alpha)),
        )

    def paintEvent(self, event) -> None:
        # 卡片背景本身是半透明的，直接绘制会和上一帧像素叠加，在 macOS 上
        # 局部重绘后留下文字残影。先铺一层不透底的颜色再画圆角卡片。
        backdrop = self._backdrop_color()
        painter = QPainter(self)
        painter.setRenderHints(QPainter.Antialiasing)
        painter.fillRect(self.rect(), backdrop)
        rect = self.rect().adjusted(0, 0, -1, -1)
        painter.setPen(Qt.NoPen)
        painter.setBrush(self._flatten(self._normalBackgroundColor(), backdrop))
        painter.drawRoundedRect(rect, self.borderRadius, self.borderRadius)
        painter.setBrush(Qt.NoBrush)
        border = QColor(255, 255, 255, 22) if isDarkTheme() else QColor(28, 25, 23, 20)
        painter.setPen(QPen(border, 1))
        painter.drawRoundedRect(rect, self.borderRadius, self.borderRadius)
