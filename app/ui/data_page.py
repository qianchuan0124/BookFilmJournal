import json
import random
import time
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import (
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon,
    IconWidget,
    IndeterminateProgressRing,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    ProgressBar,
    PushButton,
    StrongBodyLabel,
    SwitchButton,
    Theme,
    TitleLabel,
    TransparentToolButton,
    isDarkTheme,
    setTheme,
)

from app.cloud_sync import (
    SETTING_AUTO_BACKUP,
    SETTING_AUTO_SYNC,
    SYNC_SUBDIR,
    SyncError,
    auto_restore,
    db_overview,
    base_dir,
    check_sync,
    create_snapshot,
    list_snapshots,
    restore_snapshot,
)
from app.config import APP_VERSION_TEXT, OUTPUT_DIR, ROOT
from app.db import Database
from app.douban import (
    cover_file_ok, fetch_community_rating, fetch_cover, fetch_subject_detail,
    fetch_subject_summary,
)
from app.excel import ExcelError, default_export_name, export_excel, import_excel
from app.media_meta import (
    book_pages, ensure_subject_meta, has_subject_meta, movie_duration,
    seed_from_doulist_items, set_community_rating, sync_book_pages,
)
from app.profile import (
    DEFAULT_NAME,
    avatar_source,
    clear_custom_avatar,
    douban_name,
    effective_avatar,
    effective_name,
    name_source,
    save_custom_avatar,
)
from app.ui.dialogs import CalibreInstallDialog, SnapshotPickerDialog, WordCountDialog
from app.ui.annotation_conflicts_dialog import show_annotation_conflicts
from app.ui.scroll_area import SmoothScrollArea
from app.ui.styles import primary_button
from app.words import find_calibre, format_word_count

AVATAR_SIZE = 64


def _circular_pixmap(path: str, size: int = AVATAR_SIZE) -> QPixmap:
    source = QPixmap()
    if path:
        source.load(str(path))
    if source.isNull():
        return QPixmap()
    scaled = source.scaled(size, size, Qt.KeepAspectRatioByExpanding,
                           Qt.SmoothTransformation)
    canvas = QPixmap(size, size)
    canvas.fill(Qt.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.Antialiasing)
    clip = QPainterPath()
    clip.addEllipse(0, 0, size, size)
    painter.setClipPath(clip)
    painter.drawPixmap((size - scaled.width()) // 2, (size - scaled.height()) // 2, scaled)
    painter.end()
    return canvas


def _initial_pixmap(text: str, size: int = AVATAR_SIZE) -> QPixmap:
    canvas = QPixmap(size, size)
    canvas.fill(Qt.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.Antialiasing)
    clip = QPainterPath()
    clip.addEllipse(0, 0, size, size)
    painter.fillPath(clip, QColor(229, 180, 95, 46))
    painter.setPen(QColor(229, 180, 95, 130))
    painter.drawPath(clip)
    font = QFont('Songti SC')
    font.setPixelSize(int(size * 0.42))
    font.setBold(True)
    painter.setFont(font)
    painter.setPen(QColor('#e5b45f'))
    painter.drawText(canvas.rect(), Qt.AlignCenter, (text or '我')[:1])
    painter.end()
    return canvas


def _missing_cover_rows(db: Database) -> list[tuple[str, object]]:
    """返回封面文件缺失、需要重新下载的记录 / 豆列条目 / 计划条目。"""
    skip = _read_skip(db, COVER_SKIP_KEY)
    rows = [('record', row) for row in db.records_with_cover_url()]
    rows.extend(('doulist', row) for row in db.doulist_items_with_cover_url())
    rows.extend(('plan', row) for row in db.plan_items_with_cover_url())
    todo = []
    for kind, row in rows:
        key = (str(row['media_type'] or ''), str(row['subject_id'] or ''))
        if key in skip:
            continue
        cover_path = row['cover_path'] or ''
        if cover_path:
            path = Path(cover_path)
            if not path.is_absolute():
                path = ROOT / path
            if cover_file_ok(path):
                continue
        todo.append((kind, row))
    return todo


class _ElidedStateToolTip(QFrame):
    """精致悬浮进度胶囊：带平滑滑入/淡出动画，对齐暖纸亮色 / 深灰暗色主题。"""

    MAX_WIDTH = 340
    _SHADOW_PAD = 8

    def __init__(self, title: str, content: str, parent=None):
        super().__init__(parent)
        self.setObjectName('floatingStatusPill')
        self.setFixedWidth(self.MAX_WIDTH + self._SHADOW_PAD * 2)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._done = False
        self._closing = False
        self._ani_group = None

        outer = QHBoxLayout(self)
        outer.setContentsMargins(
            14 + self._SHADOW_PAD, 10 + self._SHADOW_PAD,
            10 + self._SHADOW_PAD, 10 + self._SHADOW_PAD,
        )
        outer.setSpacing(10)

        self.spinner = IndeterminateProgressRing(self)
        self.spinner.setFixedSize(18, 18)
        self.spinner.setStrokeWidth(2.5)
        outer.addWidget(self.spinner, 0, Qt.AlignVCenter)

        self.done_icon = IconWidget(FluentIcon.ACCEPT, self)
        self.done_icon.setFixedSize(16, 16)
        self.done_icon.hide()
        outer.addWidget(self.done_icon, 0, Qt.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        self.titleLabel = StrongBodyLabel(title, self)
        self.contentLabel = CaptionLabel(self)
        text_col.addWidget(self.titleLabel)
        text_col.addWidget(self.contentLabel)
        outer.addLayout(text_col, 1)

        self.closeButton = TransparentToolButton(FluentIcon.CLOSE, self)
        self.closeButton.setFixedSize(24, 24)
        self.closeButton.setIconSize(QSize(11, 11))
        self.closeButton.clicked.connect(self.dismiss)
        outer.addWidget(self.closeButton, 0, Qt.AlignVCenter)

        self._opacity_effect = QGraphicsOpacityEffect(self)
        self._opacity_effect.setOpacity(0.0)
        self.setGraphicsEffect(self._opacity_effect)

        self._apply_style()
        self.setContent(content)
        self.adjustSize()
        if parent is not None:
            parent.installEventFilter(self)

    def _apply_style(self) -> None:
        dark = isDarkTheme()
        title_fg = '#f8fafc' if dark else '#1c1917'
        sub_fg = '#a8a29e' if dark else '#57534e'
        accent = '#e5b45f' if dark else '#c98a22'
        self.setStyleSheet('#floatingStatusPill{background:transparent; border:none;}')
        self.titleLabel.setStyleSheet(f'color:{title_fg}; font-size:13px; background:transparent;')
        self.contentLabel.setStyleSheet(f'color:{sub_fg}; font-size:12px; background:transparent;')
        self.spinner.setCustomBarColor(QColor(accent), QColor(accent))

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        dark = isDarkTheme()
        pad = self._SHADOW_PAD
        card_w = self.width() - pad * 2
        card_h = self.height() - pad * 2

        for step, alpha in ((5, 22), (3, 30)):
            s_rect = QRectF(pad - step * 0.35, pad + 2 + step * 0.5,
                            card_w + step * 0.7, card_h)
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(0, 0, 0, alpha if dark else 14))
            painter.drawRoundedRect(s_rect, 12, 12)

        card_rect = QRectF(pad, pad, card_w, card_h)
        bg = QColor('#26282e') if dark else QColor('#fdfcf9')
        border = QColor(255, 255, 255, 32) if dark else QColor(28, 25, 23, 30)
        painter.setBrush(bg)
        painter.setPen(border)
        painter.drawRoundedRect(card_rect, 12, 12)
        painter.end()

    def setTitle(self, title: str) -> None:  # noqa: N802 - Qt 命名
        self.titleLabel.setText(str(title))

    def setContent(self, content: str) -> None:  # noqa: N802 - Qt 命名
        max_text_w = self.MAX_WIDTH - 86
        metrics = QFontMetrics(self.contentLabel.font())
        text = metrics.elidedText(str(content), Qt.ElideRight, max_text_w)
        self.contentLabel.setText(text)
        self.contentLabel.setToolTip(str(content))

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().showEvent(event)
        if not self._closing:
            self._animate_in()

    def _animate_in(self) -> None:
        if self._ani_group is not None:
            self._ani_group.stop()
        end_pos = self.getSuitablePos()
        start_pos = end_pos + QPoint(28, 0)
        self.move(start_pos)
        group = QParallelAnimationGroup(self)
        pos_ani = QPropertyAnimation(self, b'pos', group)
        pos_ani.setDuration(240)
        pos_ani.setStartValue(start_pos)
        pos_ani.setEndValue(end_pos)
        pos_ani.setEasingCurve(QEasingCurve.OutCubic)
        op_ani = QPropertyAnimation(self._opacity_effect, b'opacity', group)
        op_ani.setDuration(220)
        op_ani.setStartValue(0.0)
        op_ani.setEndValue(1.0)
        op_ani.setEasingCurve(QEasingCurve.OutCubic)
        group.addAnimation(pos_ani)
        group.addAnimation(op_ani)
        self._ani_group = group
        group.start()

    def dismiss(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._ani_group is not None:
            self._ani_group.stop()
        start_pos = self.pos()
        end_pos = start_pos + QPoint(28, 0)
        group = QParallelAnimationGroup(self)
        pos_ani = QPropertyAnimation(self, b'pos', group)
        pos_ani.setDuration(200)
        pos_ani.setStartValue(start_pos)
        pos_ani.setEndValue(end_pos)
        pos_ani.setEasingCurve(QEasingCurve.InCubic)
        op_ani = QPropertyAnimation(self._opacity_effect, b'opacity', group)
        op_ani.setDuration(200)
        op_ani.setStartValue(self._opacity_effect.opacity())
        op_ani.setEndValue(0.0)
        op_ani.setEasingCurve(QEasingCurve.InCubic)
        group.addAnimation(pos_ani)
        group.addAnimation(op_ani)
        group.finished.connect(self._finish_close)
        self._ani_group = group
        group.start()

    def _finish_close(self) -> None:
        try:
            super().close()
            self.deleteLater()
        except RuntimeError:
            pass

    def setState(self, is_done: bool = False) -> None:  # noqa: N802 - Qt 命名
        self._done = bool(is_done)
        if self._done:
            self.spinner.stop()
            self.spinner.hide()
            self.done_icon.show()
            QTimer.singleShot(1200, self.dismiss)

    def getSuitablePos(self) -> QPoint:  # noqa: N802 - 兼容调用
        parent = self.parentWidget()
        pad = self._SHADOW_PAD
        if parent is None:
            return QPoint(24 - pad, 54 - pad)
        x = max(16, parent.width() - self.MAX_WIDTH - 24) - pad
        return QPoint(x, 54 - pad)

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt 命名
        if obj is self.parentWidget() and event.type() == QEvent.Resize and self.isVisible() and not self._closing:
            self.move(self.getSuitablePos())
        return super().eventFilter(obj, event)

SUMMARY_SKIP_KEY = 'summary_skip_ids'
RATING_SKIP_KEY = 'rating_skip_ids'
COVER_SKIP_KEY = 'cover_skip_ids'
PAGE_SKIP_KEY = 'page_skip_ids'
DURATION_SKIP_KEY = 'duration_skip_ids'
FAIL_COUNTS_KEY = 'backfill_fail_counts'
_MAX_FAILS_BEFORE_SKIP = 3
_MAX_ITEMS_PER_ROUND = 40
_COOLDOWN_SECONDS = 20 * 60
# 启动/定时静默补全的冷却：跨重启持久化，避免每次打开应用都为同几条抓不到的数据反复请求。
SILENT_COOLDOWN_KEY = 'backfill_cooldown_until'
SILENT_COOLDOWN_SECONDS = 6 * 3600
_RATE_LIMIT_UNTIL = 0.0


def _set_silent_cooldown(db: Database, seconds: float) -> None:
    db.set_setting(SILENT_COOLDOWN_KEY, str(int(time.time() + seconds)))


def _silent_cooldown_active(db: Database) -> bool:
    try:
        until = float(db.get_setting(SILENT_COOLDOWN_KEY) or 0)
    except (TypeError, ValueError):
        until = 0.0
    return time.time() < until


def _read_skip(db: Database, key: str) -> set:
    try:
        raw = db.get_setting(key) or '[]'
        return {tuple(item) for item in json.loads(raw)
                if isinstance(item, (list, tuple)) and len(item) == 2}
    except (ValueError, TypeError):
        return set()


def _write_skip(db: Database, key: str, keys) -> None:
    skip = _read_skip(db, key)
    skip.update(keys)
    db.set_setting(key, json.dumps([list(k) for k in skip]))


def _record_failures(db: Database, kind: str, skip_key: str,
                     failed_keys, succeeded_keys=()) -> None:
    """连续多次抓不到的条目自动晋升进 skip 名单，避免一直无效重试。"""
    if not failed_keys and not succeeded_keys:
        return
    try:
        counts = json.loads(db.get_setting(FAIL_COUNTS_KEY) or '{}')
        if not isinstance(counts, dict):
            counts = {}
    except (ValueError, TypeError):
        counts = {}
    changed = False
    for mt, sid in succeeded_keys:
        k = f'{kind}:{mt}:{sid}'
        if k in counts:
            counts.pop(k, None)
            changed = True
    promoted = []
    for mt, sid in failed_keys:
        k = f'{kind}:{mt}:{sid}'
        n = int(counts.get(k, 0) or 0) + 1
        if n >= _MAX_FAILS_BEFORE_SKIP:
            counts.pop(k, None)
            promoted.append((mt, sid))
        else:
            counts[k] = n
        changed = True
    if changed:
        db.set_setting(FAIL_COUNTS_KEY, json.dumps(counts))
    if promoted:
        _write_skip(db, skip_key, promoted)


def missing_metadata_counts(db: Database) -> tuple[int, int, int, int, int]:
    """统计缺失的封面、页数、时长、豆瓣评分与简介，用于同步后自动补全。"""
    covers = len(_missing_cover_rows(db))
    page_skip = _read_skip(db, PAGE_SKIP_KEY)
    duration_skip = _read_skip(db, DURATION_SKIP_KEY)
    pages = sum(1 for subject in db.book_subjects_for_meta()
                if ('book', str(subject['subject_id'])) not in page_skip
                and not has_subject_meta('book', subject['subject_id']))
    durations = sum(1 for subject in db.movie_subjects_for_meta()
                    if ('movie', str(subject['subject_id'])) not in duration_skip
                    and not has_subject_meta('movie', subject['subject_id']))
    try:
        rating_skip = {tuple(item) for item in
                       json.loads(db.get_setting(RATING_SKIP_KEY) or '[]')}
    except (ValueError, TypeError):
        rating_skip = set()
    ratings = len([pair for pair in db.subjects_missing_community_rating(records_only=True)
                   if tuple(pair) not in rating_skip])
    try:
        skip = {tuple(item) for item in json.loads(db.get_setting(SUMMARY_SKIP_KEY) or '[]')}
    except (ValueError, TypeError):
        skip = set()
    pending = ({(mt, sid) for mt, sid, _t in db.subjects_missing_summary()}
               | set(db.items_missing_summary())) - skip
    summaries = len(pending)
    return covers, pages, durations, ratings, summaries


class BackfillWorker(QThread):
    progress = Signal(str, int, int)
    done = Signal(int, int, int, int, int, int)

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._stop = False

    def stop(self) -> None:
        """请求尽快结束（退出应用时用）：每轮循环和长等待都会检查。"""
        self._stop = True

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, seconds)
        while not self._stop and time.monotonic() < end:
            time.sleep(0.1)

    def _cover_rows(self) -> list[tuple[str, object]]:
        return _missing_cover_rows(self.db)

    def _backfill_covers(self) -> tuple[int, int]:
        todo = self._cover_rows()
        downloaded = 0
        failed = 0
        dead = []
        ok_keys = []
        retry_failed = []
        for index, (kind, row) in enumerate(todo, 1):
            if self._stop:
                break
            self.progress.emit(f'正在补全封面 {index}/{len(todo)}…', index, len(todo))
            key = (str(row['media_type'] or ''), str(row['subject_id'] or ''))
            cover_url = (row['cover_url'] or '').strip()
            if not cover_url:
                # 快照里没带封面地址（iOS 备份的计划条目常见），先解析条目详情拿封面地址。
                try:
                    detail = fetch_subject_detail(
                        str(row['subject_id']), row['media_type'],
                        self.db.get_setting('douban_cookie') or '',
                    )
                    cover_url = (detail.get('cover_url') or '').strip()
                except Exception:  # noqa: BLE001 - 单条失败不影响整体
                    retry_failed.append(key)
                    failed += 1
                    continue
                if not cover_url:
                    dead.append(key)
                    failed += 1
                    continue
            path = fetch_cover(
                cover_url, row['media_type'], row['subject_id'],
                row['url'] or '',
            )
            if not path:
                dead.append(key)
                failed += 1
                continue
            if kind == 'record':
                self.db.set_record_cover(int(row['id']), path, cover_url)
            elif kind == 'doulist':
                self.db.set_doulist_item_cover(int(row['id']), path, cover_url)
            else:
                self.db.set_plan_item_cover(int(row['id']), path, cover_url)
            ok_keys.append(key)
            downloaded += 1
        if dead:
            _write_skip(self.db, COVER_SKIP_KEY, dead)
        _record_failures(self.db, 'cover', COVER_SKIP_KEY, retry_failed, ok_keys)
        return downloaded, failed

    def _backfill_pages(self) -> tuple[int, int]:
        skip = _read_skip(self.db, PAGE_SKIP_KEY)
        missing = [subject for subject in self.db.book_subjects_for_meta()
                   if ('book', str(subject['subject_id'])) not in skip
                   and book_pages(subject['subject_id']) is None]
        if not missing:
            return 0, 0
        result = ensure_subject_meta(
            'book', missing,
            progress=lambda message, index, total: self.progress.emit(message, index, total),
            db=self.db, should_stop=lambda: self._stop,
        )
        if not self._stop:
            ok_keys, retry_failed = [], []
            for subject in missing:
                sid = str(subject['subject_id'])
                if has_subject_meta('book', sid):
                    ok_keys.append(('book', sid))
                else:
                    retry_failed.append(('book', sid))
            _record_failures(self.db, 'page', PAGE_SKIP_KEY, retry_failed, ok_keys)
        return int(result.get('fetched', 0)), int(result.get('failed', 0))

    def _backfill_durations(self) -> tuple[int, int]:
        skip = _read_skip(self.db, DURATION_SKIP_KEY)
        missing = [subject for subject in self.db.movie_subjects_for_meta()
                   if ('movie', str(subject['subject_id'])) not in skip
                   and movie_duration(subject['subject_id']) is None]
        if not missing:
            return 0, 0
        result = ensure_subject_meta(
            'movie', missing,
            progress=lambda message, index, total: self.progress.emit(message, index, total),
            db=self.db, should_stop=lambda: self._stop,
        )
        if not self._stop:
            ok_keys, retry_failed = [], []
            for subject in missing:
                sid = str(subject['subject_id'])
                if has_subject_meta('movie', sid):
                    ok_keys.append(('movie', sid))
                else:
                    retry_failed.append(('movie', sid))
            _record_failures(self.db, 'duration', DURATION_SKIP_KEY, retry_failed, ok_keys)
        return int(result.get('fetched', 0)), int(result.get('failed', 0))

    def _backfill_ratings(self) -> tuple[int, int]:
        """补豆瓣条目评分：影视走 subject_abstract，书籍走 rexxar，轻量且互不影响。"""
        skip = _read_skip(self.db, RATING_SKIP_KEY)
        missing = [(mt, sid) for mt, sid in
                   self.db.subjects_missing_community_rating(records_only=True)
                   if (mt, sid) not in skip][:_MAX_ITEMS_PER_ROUND]
        total = len(missing)
        if not total:
            return 0, 0
        fetched = failed = 0
        dead = []
        ok_keys = []
        retry_failed = []
        blocked = set()
        for index, (media_type, subject_id) in enumerate(missing, 1):
            if self._stop:
                break
            if media_type in blocked:
                continue
            self.progress.emit(f'补全豆瓣评分 {index}/{total}', index, total)
            cookie = self.db.get_setting('douban_cookie') or ''
            score = fetch_community_rating(media_type, subject_id, cookie=cookie)
            if score is None:
                # 风控：等一会儿再试一次，仍失败才暂停该类型。
                self._sleep(20)
                score = fetch_community_rating(media_type, subject_id, cookie=cookie)
            if score is None:
                blocked.add(media_type)
                retry_failed.append((media_type, subject_id))
                continue
            if score > 0:
                set_community_rating(media_type, subject_id, score, db=self.db)
                ok_keys.append((media_type, subject_id))
                fetched += 1
            else:
                # 未上映/无人评分：记下来别再反复请求。
                dead.append((media_type, subject_id))
                failed += 1
            self._sleep(random.uniform(2.0, 3.0))
        if blocked:
            global _RATE_LIMIT_UNTIL
            _RATE_LIMIT_UNTIL = time.monotonic() + _COOLDOWN_SECONDS
            _set_silent_cooldown(self.db, SILENT_COOLDOWN_SECONDS)
        if dead:
            _write_skip(self.db, RATING_SKIP_KEY, dead)
        _record_failures(self.db, 'rating', RATING_SKIP_KEY, retry_failed, ok_keys)
        return fetched, failed

    def _backfill_summaries(self) -> tuple[int, int]:
        """补豆瓣简介：先修“抓短了”的，再补空槽；风控时按类型暂停。"""
        skip = _read_skip(self.db, SUMMARY_SKIP_KEY)
        seen = set()
        todo = []
        for key in self.db.short_summary_subjects():
            if key not in seen and key not in skip:
                seen.add(key)
                todo.append(key)
        for media_type, subject_id, _title in self.db.subjects_missing_summary():
            key = (media_type, subject_id)
            if key not in seen and key not in skip:
                seen.add(key)
                todo.append(key)
        for key in self.db.items_missing_summary():
            if key not in seen and key not in skip:
                seen.add(key)
                todo.append(key)
        # 每轮最多补全有限条数，优先主记录库，避免大书库或大豆列一次性触发风控。
        todo = todo[:_MAX_ITEMS_PER_ROUND]
        total = len(todo)
        if not total:
            return 0, 0
        fetched = failed = 0
        dead = []
        ok_keys = []
        retry_failed = []
        blocked = set()
        for index, (media_type, subject_id) in enumerate(todo, 1):
            if self._stop:
                break
            if media_type in blocked:
                continue
            self.progress.emit(f'补全豆瓣简介 {index}/{total}', index, total)
            cookie = self.db.get_setting('douban_cookie') or ''
            text = fetch_subject_summary(media_type, subject_id, cookie=cookie)
            if text is None:
                self._sleep(20)
                text = fetch_subject_summary(media_type, subject_id, cookie=cookie)
            if text is None:
                blocked.add(media_type)
                retry_failed.append((media_type, subject_id))
                continue
            changed = 0
            if text:
                changed += self.db.set_record_summary(media_type, subject_id, text)
                changed += self.db.set_item_summary(media_type, subject_id, text)
            if changed:
                ok_keys.append((media_type, subject_id))
                fetched += 1
            else:
                # 豆瓣确实没有更长简介：记住，避免每次启动重抓。
                dead.append((media_type, subject_id))
                failed += 1
            self._sleep(random.uniform(2.0, 3.0))
        if blocked:
            global _RATE_LIMIT_UNTIL
            _RATE_LIMIT_UNTIL = time.monotonic() + _COOLDOWN_SECONDS
            _set_silent_cooldown(self.db, SILENT_COOLDOWN_SECONDS)
        if dead:
            _write_skip(self.db, SUMMARY_SKIP_KEY, dead)
        _record_failures(self.db, 'summary', SUMMARY_SKIP_KEY, retry_failed, ok_keys)
        return fetched, failed

    def run(self) -> None:
        # 豆列条目已带页数/时长时直接补种，避免重复联网抓详情。
        seed_from_doulist_items(self.db)
        covers = pages = durations = ratings = summaries = 0
        cover_failed = page_failed = duration_failed = rating_failed = summary_failed = 0
        if not self._stop:
            covers, cover_failed = self._backfill_covers()
        if not self._stop:
            pages, page_failed = self._backfill_pages()
        if not self._stop:
            durations, duration_failed = self._backfill_durations()
        if not self._stop:
            ratings, rating_failed = self._backfill_ratings()
        if not self._stop:
            summaries, summary_failed = self._backfill_summaries()
        self.done.emit(covers, pages, durations, ratings, summaries,
                       cover_failed + page_failed + duration_failed + rating_failed
                       + summary_failed)


class _RestoreWorker(QThread):
    finished_restore = Signal(object, str)

    def __init__(self, db: Database, manifest: dict, parent=None):
        super().__init__(parent)
        self.db = db
        self.manifest = manifest

    def run(self) -> None:
        try:
            result = restore_snapshot(self.db, self.manifest)
            self.finished_restore.emit(result, '')
        except Exception as exc:
            self.finished_restore.emit(None, str(exc))


class DataPage(QWidget):
    records_changed = Signal()

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self.setObjectName('dataPage')
        self._dirty = False
        self._backfill_worker = None
        self._restore_worker = None
        self._backfill_tip = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(32, 26, 32, 0)
        outer.setSpacing(12)
        outer.addWidget(TitleLabel('应用设置', self))
        subtitle = BodyLabel('外观、Excel 备份与恢复、本地书籍字数统计、登录与本机状态管理。', self)
        subtitle.setTextColor('#5f6b7a', '#8d95a5')
        outer.addWidget(subtitle)

        self.scroll = SmoothScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.enableTransparentBackground()
        self.scroll.setFrameShape(QFrame.NoFrame)
        container = QWidget()
        container.setStyleSheet('background:transparent;')
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 26)
        layout.setSpacing(16)
        self.scroll.setWidget(container)
        outer.addWidget(self.scroll, 1)

        self._build_account_card(layout)

        theme_card = CardWidget(self)
        theme_card.setBorderRadius(14)
        theme_layout = QVBoxLayout(theme_card)
        theme_layout.setContentsMargins(22, 20, 22, 20)
        theme_layout.setSpacing(10)
        theme_layout.addWidget(BodyLabel('外观', theme_card))
        theme_hint = CaptionLabel('在暗色与亮色皮肤之间切换，设置会保存并在下次启动时生效。', theme_card)
        theme_hint.setWordWrap(True)
        theme_hint.setTextColor('#5f6b7a', '#8d95a5')
        theme_layout.addWidget(theme_hint)
        theme_row = QHBoxLayout()
        self.light_switch = SwitchButton(theme_card)
        self.light_switch.setOnText('亮色')
        self.light_switch.setOffText('暗色')
        self.light_switch.setChecked(not isDarkTheme())
        self.light_switch.checkedChanged.connect(self._on_theme_switch)
        theme_row.addWidget(self.light_switch)
        theme_row.addStretch(1)
        theme_layout.addLayout(theme_row)
        layout.addWidget(theme_card)

        excel_card = CardWidget(self)
        excel_card.setBorderRadius(14)
        excel_layout = QVBoxLayout(excel_card)
        excel_layout.setContentsMargins(22, 20, 22, 20)
        excel_layout.setSpacing(10)
        excel_layout.addWidget(BodyLabel('Excel 导入 / 导出', excel_card))
        excel_hint = CaptionLabel(
            '导出全部记录、豆列、计划与回收站；导入按「类型 + 豆瓣ID + 状态」更新或新增，不删除现有数据。',
            excel_card,)
        excel_hint.setWordWrap(False)
        excel_hint.setTextColor('#5f6b7a', '#8d95a5')
        excel_layout.addWidget(excel_hint)
        excel_row = QHBoxLayout()
        excel_row.setSpacing(10)
        self.export_button = primary_button(FluentIcon.SAVE, '导出 Excel', excel_card)
        self.export_button.clicked.connect(self.export_data)
        excel_row.addWidget(self.export_button)
        self.import_button = PushButton(FluentIcon.FOLDER, '从 Excel 导入', excel_card)
        self.import_button.clicked.connect(self.import_data)
        excel_row.addWidget(self.import_button)
        excel_row.addStretch(1)
        excel_layout.addLayout(excel_row)
        self.excel_status = CaptionLabel('导出文件默认保存在 output/exports。', excel_card)
        self.excel_status.setWordWrap(True)
        self.excel_status.setTextColor('#5f6b7a', '#8d95a5')
        excel_layout.addWidget(self.excel_status)
        layout.addWidget(excel_card)

        sync_card = CardWidget(self)
        sync_card.setBorderRadius(14)
        sync_layout = QVBoxLayout(sync_card)
        sync_layout.setContentsMargins(22, 20, 22, 20)
        sync_layout.setSpacing(10)
        sync_layout.addWidget(BodyLabel('云同步（iCloud / OneDrive）', sync_card))
        sync_hint = CaptionLabel(
            '快照经 iCloud 云盘或 OneDrive 同步，不含登录状态与封面图片；图书笔记随备份/恢复自动合并。',
            sync_card,)
        sync_hint.setWordWrap(True)
        sync_hint.setTextColor('#5f6b7a', '#8d95a5')
        sync_layout.addWidget(sync_hint)
        self.sync_status = CaptionLabel('', sync_card)
        self.sync_status.setWordWrap(True)
        self.sync_status.setTextColor('#5f6b7a', '#8d95a5')
        sync_layout.addWidget(self.sync_status)
        # 补全封面/页数时的进度条：放在同步卡片里，避免用户只看到一行容易被刷掉的小字。
        self.backfill_progress = ProgressBar(sync_card)
        self.backfill_progress.setRange(0, 1)
        self.backfill_progress.setValue(0)
        self.backfill_progress.setVisible(False)
        sync_layout.addWidget(self.backfill_progress)

        auto_row = QHBoxLayout()
        auto_row.setSpacing(10)
        self.auto_backup_switch = SwitchButton(sync_card)
        self.auto_backup_switch.setOnText('开')
        self.auto_backup_switch.setOffText('关')
        self.auto_backup_switch.checkedChanged.connect(self._on_auto_backup_changed)
        auto_row.addWidget(self.auto_backup_switch)
        auto_label = CaptionLabel(
            '自动备份：数据改动后自动生成快照，每设备保留 3 份自动 + 2 份手动',
            sync_card)
        auto_label.setWordWrap(True)
        auto_label.setTextColor('#5f6b7a', '#8d95a5')
        auto_row.addWidget(auto_label, 1)
        sync_layout.addLayout(auto_row)

        sync_auto_row = QHBoxLayout()
        sync_auto_row.setSpacing(10)
        self.auto_sync_switch = SwitchButton(sync_card)
        self.auto_sync_switch.setOnText('开')
        self.auto_sync_switch.setOffText('关')
        self.auto_sync_switch.checkedChanged.connect(self._on_auto_sync_changed)
        sync_auto_row.addWidget(self.auto_sync_switch)
        auto_sync_label = CaptionLabel(
            '自动同步：启动时若云端更新、且本机无未备份改动，自动恢复',
            sync_card)
        auto_sync_label.setWordWrap(True)
        auto_sync_label.setTextColor('#5f6b7a', '#8d95a5')
        sync_auto_row.addWidget(auto_sync_label, 1)
        sync_layout.addLayout(sync_auto_row)

        sync_row = QHBoxLayout()
        sync_row.setSpacing(10)
        self.sync_dir_button = PushButton(FluentIcon.FOLDER, '选择同步目录', sync_card)
        self.sync_dir_button.clicked.connect(self.choose_sync_dir)
        sync_row.addWidget(self.sync_dir_button)
        self.sync_backup_button = primary_button(FluentIcon.CLOUD, '立即备份', sync_card)
        self.sync_backup_button.clicked.connect(self.backup_to_sync)
        sync_row.addWidget(self.sync_backup_button)
        self.sync_restore_button = PushButton(FluentIcon.CLOUD_DOWNLOAD, '检查并恢复', sync_card)
        self.sync_restore_button.clicked.connect(self.restore_from_sync)
        sync_row.addWidget(self.sync_restore_button)
        self.conflict_button = PushButton(FluentIcon.EDIT, '笔记冲突', sync_card)
        self.conflict_button.clicked.connect(self._open_conflicts)
        self.conflict_button.setEnabled(False)
        sync_row.addWidget(self.conflict_button)
        sync_row.addStretch(1)
        sync_layout.addLayout(sync_row)

        for switch, key in ((self.auto_backup_switch, SETTING_AUTO_BACKUP),
                            (self.auto_sync_switch, SETTING_AUTO_SYNC)):
            switch.blockSignals(True)
            switch.setChecked(self.db.get_setting(key) == '1')
            switch.blockSignals(False)
        layout.addWidget(sync_card)

        word_card = CardWidget(self)
        word_card.setBorderRadius(14)
        word_layout = QVBoxLayout(word_card)
        word_layout.setContentsMargins(22, 20, 22, 20)
        word_layout.setSpacing(10)
        word_layout.addWidget(BodyLabel('书籍字数统计', word_card))
        self.word_status = CaptionLabel('', word_card)
        self.word_status.setWordWrap(True)
        self.word_status.setTextColor('#5f6b7a', '#8d95a5')
        word_layout.addWidget(self.word_status)
        self.calibre_label = CaptionLabel('', word_card)
        self.calibre_label.setWordWrap(True)
        word_layout.addWidget(self.calibre_label)
        word_row = QHBoxLayout()
        self.word_button = primary_button(FluentIcon.DOCUMENT, '打开字数统计', word_card)
        self.word_button.clicked.connect(self.open_word_count)
        word_row.addWidget(self.word_button)
        self.calibre_download_button = PushButton(FluentIcon.DOWNLOAD, '安装 Calibre', word_card)
        self.calibre_download_button.clicked.connect(self.open_calibre_install)
        word_row.addWidget(self.calibre_download_button)
        word_row.addStretch(1)
        word_layout.addLayout(word_row)
        layout.addWidget(word_card)

        login_card = CardWidget(self)
        login_card.setBorderRadius(14)
        login_layout = QVBoxLayout(login_card)
        login_layout.setContentsMargins(22, 20, 22, 20)
        login_layout.setSpacing(10)
        login_layout.addWidget(BodyLabel('豆瓣登录', login_card))
        self.login_status = CaptionLabel('', login_card)
        self.login_status.setWordWrap(True)
        self.login_status.setTextColor('#5f6b7a', '#8d95a5')
        login_layout.addWidget(self.login_status)
        login_row = QHBoxLayout()
        self.clear_login_button = PushButton('清除已保存的 Cookie', login_card)
        self.clear_login_button.clicked.connect(self.clear_login)
        login_row.addWidget(self.clear_login_button)
        login_row.addStretch(1)
        login_layout.addLayout(login_row)
        layout.addWidget(login_card)

        state_card = CardWidget(self)
        state_card.setBorderRadius(14)
        state_layout = QVBoxLayout(state_card)
        state_layout.setContentsMargins(22, 20, 22, 20)
        state_layout.setSpacing(10)
        state_layout.addWidget(BodyLabel('本地状态', state_card))
        state_hint = CaptionLabel(
            '清除彻底删除标记与换源忽略记录，清除后豆瓣同步可能重新加回被彻底删除的条目。',
            state_card,)
        state_hint.setWordWrap(False)
        state_hint.setTextColor('#5f6b7a', '#8d95a5')
        state_layout.addWidget(state_hint)
        state_row = QHBoxLayout()
        self.clear_state_button = PushButton('清空本地配置', state_card)
        self.clear_state_button.clicked.connect(self.clear_local_state)
        state_row.addWidget(self.clear_state_button)
        state_row.addStretch(1)
        state_layout.addLayout(state_row)
        layout.addWidget(state_card)

        about_card = CardWidget(self)
        about_card.setBorderRadius(14)
        about_layout = QVBoxLayout(about_card)
        about_layout.setContentsMargins(22, 20, 22, 20)
        about_layout.setSpacing(10)
        about_layout.addWidget(BodyLabel('关于', about_card))
        self.about_label = CaptionLabel(
            f'书影记录 {APP_VERSION_TEXT} · 数据目录 {ROOT}', about_card
        )
        self.about_label.setWordWrap(True)
        self.about_label.setTextColor('#5f6b7a', '#8d95a5')
        about_layout.addWidget(self.about_label)
        about_row = QHBoxLayout()
        open_dir_button = PushButton(FluentIcon.FOLDER, '打开数据目录', about_card)
        open_dir_button.clicked.connect(self.open_data_dir)
        about_row.addWidget(open_dir_button)
        about_row.addStretch(1)
        about_layout.addLayout(about_row)
        layout.addWidget(about_card)

        layout.addStretch(1)
        # 首次显示时再读取设置页数据，避免启动阶段无谓查询。
        self._dirty = True

    def _build_account_card(self, layout: QVBoxLayout) -> None:
        card = CardWidget(self)
        card.setBorderRadius(14)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 20, 22, 20)
        card_layout.setSpacing(10)
        card_layout.addWidget(BodyLabel('用户账号', card))
        hint = CaptionLabel(
            '头像与名称会用于生成的报告和计划分享图。留空时优先使用豆瓣资料，没有豆瓣资料则显示「我」。',
            card,
        )
        hint.setWordWrap(True)
        hint.setTextColor('#5f6b7a', '#8d95a5')
        card_layout.addWidget(hint)

        row = QHBoxLayout()
        row.setSpacing(18)
        self.avatar_view = QLabel(card)
        self.avatar_view.setFixedSize(AVATAR_SIZE, AVATAR_SIZE)
        self.avatar_view.setAlignment(Qt.AlignCenter)
        avatar_col = QVBoxLayout()
        avatar_col.setSpacing(4)
        avatar_col.addWidget(self.avatar_view, 0, Qt.AlignHCenter)
        self.avatar_source_label = CaptionLabel('', card)
        self.avatar_source_label.setAlignment(Qt.AlignCenter)
        self.avatar_source_label.setTextColor('#5f6b7a', '#8d95a5')
        avatar_col.addWidget(self.avatar_source_label, 0, Qt.AlignHCenter)
        row.addLayout(avatar_col, 0)
        row.setAlignment(avatar_col, Qt.AlignTop)

        fields = QVBoxLayout()
        fields.setSpacing(6)
        fields.setAlignment(Qt.AlignLeft)
        fields.addWidget(CaptionLabel('显示名称', card), 0, Qt.AlignLeft)
        self.account_name_edit = LineEdit(card)
        self.account_name_edit.setPlaceholderText('留空则使用豆瓣昵称，没有则显示「我」')
        self.account_name_edit.setClearButtonEnabled(True)
        self.account_name_edit.setMaxLength(10)
        self.account_name_edit.setFixedWidth(240)
        self.account_name_edit.setAlignment(Qt.AlignLeft)
        self.account_name_edit.editingFinished.connect(self._on_name_edit_finished)
        self.name_counter = CaptionLabel('还可输入 10 个字', card)
        self.name_counter.setTextColor('#b07c20', '#e5b45f')
        counter_font = self.name_counter.font()
        counter_font.setPixelSize(10)
        self.name_counter.setFont(counter_font)
        self.name_counter.hide()
        self._name_counter_timer = QTimer(self)
        self._name_counter_timer.setSingleShot(True)
        self._name_counter_timer.timeout.connect(self._hide_name_counter)
        self.account_name_edit.textChanged.connect(self._update_name_counter)
        name_row = QHBoxLayout()
        name_row.setContentsMargins(0, 0, 0, 0)
        name_row.setSpacing(12)
        name_row.addWidget(self.account_name_edit, 0, Qt.AlignBottom)
        name_row.addWidget(self.name_counter, 0, Qt.AlignBottom)
        name_row.addStretch(1)
        fields.addLayout(name_row)
        self.account_status = CaptionLabel('', card)
        self.account_status.setWordWrap(True)
        self.account_status.setAlignment(Qt.AlignLeft)
        self.account_status.setTextColor('#5f6b7a', '#8d95a5')
        fields.addWidget(self.account_status, 0, Qt.AlignLeft)
        row.addLayout(fields, 1)
        card_layout.addLayout(row)

        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        self.save_account_button = primary_button(FluentIcon.SAVE, '保存名称', card)
        self.save_account_button.clicked.connect(self.save_account_name)
        buttons.addWidget(self.save_account_button)
        self.avatar_button = PushButton(FluentIcon.PHOTO, '选择头像', card)
        self.avatar_button.clicked.connect(self.choose_avatar)
        buttons.addWidget(self.avatar_button)
        self.reset_account_button = PushButton('恢复默认', card)
        self.reset_account_button.clicked.connect(self.reset_account)
        buttons.addWidget(self.reset_account_button)
        buttons.addStretch(1)
        card_layout.addLayout(buttons)
        layout.addWidget(card)

    def refresh_account(self) -> None:
        self.account_name_edit.blockSignals(True)
        self.account_name_edit.setText(effective_name(self.db))
        self.account_name_edit.blockSignals(False)
        self._hide_name_counter()
        avatar_path = effective_avatar(self.db)
        pixmap = _circular_pixmap(avatar_path) if avatar_path else QPixmap()
        if pixmap.isNull():
            pixmap = _initial_pixmap(effective_name(self.db))
        self.avatar_view.setPixmap(pixmap)
        labels = {'custom': '自定义', 'douban': '豆瓣', 'default': '默认'}
        avatar_labels = {'custom': '自定义头像', 'douban': '豆瓣头像', 'default': '默认头像'}
        name_from = labels.get(name_source(self.db), '默认')
        self.avatar_source_label.setText(
            avatar_labels.get(avatar_source(self.db), '默认头像')
        )
        status = f'名称来源：{name_from}'
        self.account_status.setText(status)

    def _update_name_counter(self) -> None:
        remaining = max(0, 10 - len(self.account_name_edit.text()))
        self.name_counter.setText(
            f'还可输入 {remaining} 个字' if remaining else '已达 10 个字上限'
        )
        self.name_counter.show()
        self._name_counter_timer.start(1500)
        name = self.account_name_edit.text().strip()[:10]
        fallback = douban_name(self.db) or DEFAULT_NAME
        if name and name != fallback:
            source = 'custom'
        elif douban_name(self.db):
            source = 'douban'
        else:
            source = 'default'
        labels = {'custom': '自定义', 'douban': '豆瓣', 'default': '默认'}
        self.account_status.setText(f'名称来源：{labels[source]}')

    def _hide_name_counter(self) -> None:
        self._name_counter_timer.stop()
        self.name_counter.hide()

    def _write_account_name(self, name: str) -> None:
        fallback = douban_name(self.db) or DEFAULT_NAME
        if not name or name == fallback:
            self.db.delete_setting('display_name')
            self.db.delete_setting('display_name_custom')
        else:
            self.db.set_setting('display_name', name)
            self.db.set_setting('display_name_custom', '1')

    def _on_name_edit_finished(self) -> None:
        self._hide_name_counter()
        name = self.account_name_edit.text().strip()[:10]
        fallback = douban_name(self.db) or DEFAULT_NAME
        is_custom = bool(name) and name != fallback
        stored_custom = self.db.get_setting('display_name_custom') == '1'
        stored_name = self.db.get_setting('display_name')
        if is_custom:
            changed = not (stored_custom and stored_name == name)
        else:
            changed = stored_custom or bool(stored_name)
        if changed:
            self._write_account_name(name)
            self.refresh_account()

    def save_account_name(self) -> None:
        name = self.account_name_edit.text().strip()[:10]
        self._write_account_name(name)
        self.refresh_account()
        InfoBar.success('名称已保存', '之后生成的报告会使用新的署名。', parent=self,
                        position=InfoBarPosition.TOP, duration=4000)

    def choose_avatar(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, '选择头像', str(Path.home()),
            '图片文件 (*.png *.jpg *.jpeg *.webp *.bmp)',
        )
        if not path:
            return
        try:
            saved = save_custom_avatar(path)
        except OSError as exc:
            InfoBar.error('头像保存失败', str(exc), parent=self,
                          position=InfoBarPosition.TOP, duration=5000)
            return
        self.db.set_setting('display_avatar', saved)
        self.refresh_account()
        InfoBar.success('头像已更新', '之后生成的报告会使用新的头像。', parent=self,
                        position=InfoBarPosition.TOP, duration=4000)

    def reset_account(self) -> None:
        self.db.delete_setting('display_name')
        self.db.delete_setting('display_name_custom')
        self.db.delete_setting('display_avatar')
        clear_custom_avatar()
        self.refresh_account()
        InfoBar.success('已恢复默认', '将优先使用豆瓣资料，没有豆瓣资料则显示「我」。', parent=self,
                        position=InfoBarPosition.TOP, duration=4000)

    def _on_theme_switch(self, checked: bool) -> None:
        win = self.window()
        if hasattr(win, 'switch_theme'):
            origin = None
            sender = self.sender()
            if sender is not None and hasattr(sender, 'mapTo') and hasattr(sender, 'rect'):
                origin = sender.mapTo(win, sender.rect().center())
            win.switch_theme(bool(checked), origin=origin)
        else:
            setTheme(Theme.LIGHT if checked else Theme.DARK, lazy=True)
        self.db.set_setting('theme', 'light' if checked else 'dark')

    def mark_dirty(self) -> None:
        if self.isVisible():
            self.refresh()
        else:
            self._dirty = True

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if self._dirty:
            self._dirty = False
            self.refresh()

    def refresh(self) -> None:
        self.refresh_account()
        self.refresh_calibre()
        self.refresh_sync()
        books = self.db.list_all_records('book')
        counts = self.db.word_count_map('book')
        subject_ids = {str(row['subject_id']) for row in books} | set(counts)
        with_words = [subject_id for subject_id in subject_ids
                      if counts.get(subject_id, 0) > 0]
        total_words = sum(counts.get(subject_id, 0) for subject_id in with_words)
        if with_words:
            self.word_status.setText(
                f'已统计 {len(with_words)}/{len(subject_ids)} 本书，'
                f'共 {format_word_count(total_words)}。'
            )
        else:
            self.word_status.setText('还没有统计过书籍字数。选择 Calibre 书库或电子书目录后开始统计。')
        cookie = self.db.get_setting('douban_cookie')
        user_id = self.db.get_setting('douban_user_id')
        if cookie:
            self.login_status.setText(f'已保存登录 Cookie（用户 ID：{user_id or "未知"}），同步时可直接复用。')
        else:
            self.login_status.setText('未保存登录 Cookie。可在同步窗口扫码登录，并勾选「记住登录」。')

    def export_data(self) -> None:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        default_path = OUTPUT_DIR / 'exports' / default_export_name()
        default_path.parent.mkdir(parents=True, exist_ok=True)
        path, _ = QFileDialog.getSaveFileName(
            self, '导出 Excel', str(default_path), 'Excel 文件 (*.xlsx)'
        )
        if not path:
            return
        try:
            result = export_excel(self.db, path)
        except Exception as exc:
            InfoBar.error('导出失败', str(exc), parent=self, position=InfoBarPosition.TOP, duration=6000)
            return
        recycle_total = sum(result[key] for key in (
            'recycle_records', 'recycle_doulists', 'recycle_doulist_items',
            'recycle_plan_folders', 'recycle_plan_items',
        ))
        message = (f"记录 {result['records']} 条，书籍字数 {result.get('book_words', 0)} 条，"
                   f"豆列 {result['doulists']} 个，"
                   f"豆列条目 {result['doulist_items']} 条，计划 {result['plans']} 条，"
                   f"回收站 {recycle_total} 项，彻底删除 {result.get('purged_records', 0)} 条，"
                   f"忽略条目 {result['ignored_subjects']} 条。")
        self.excel_status.setText(f'已导出：{result["path"]}')
        InfoBar.success('导出完成', message, parent=self, position=InfoBarPosition.TOP, duration=6000)

    def import_data(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, '选择 Excel 文件', str(OUTPUT_DIR), 'Excel 文件 (*.xlsx *.xlsm)'
        )
        if not path:
            return
        try:
            result = import_excel(self.db, path)
        except ExcelError as exc:
            InfoBar.error('导入失败', str(exc), parent=self, position=InfoBarPosition.TOP, duration=6000)
            return
        except Exception as exc:
            InfoBar.error('导入失败', str(exc), parent=self, position=InfoBarPosition.TOP, duration=6000)
            return
        self.refresh()
        self.records_changed.emit()
        self.backfill_metadata()
        errors = result.get('errors') or []
        recycle_total = sum(result.get(key, 0) for key in (
            'recycle_records', 'recycle_doulists', 'recycle_doulist_items',
            'recycle_plan_folders', 'recycle_plan_items',
        ))
        message = (f"记录新增 {result['records_inserted']}，更新 {result['records_updated']}；"
                   f"书籍字数 {result.get('book_words', 0)} 条；"
                   f"计划文件夹 {result.get('plan_folders_added', 0)} 个，"
                   f"计划条目新增 {result['plans_added']}；豆列 {result['doulists']}，"
                   f"豆列条目 {result['doulist_items']}；回收站 {recycle_total} 项；"
                   f"彻底删除 {result.get('purged_records', 0)} 条；"
                   f"忽略条目 {result.get('ignored_subjects', 0)} 条。")
        if errors:
            message += f" {len(errors)} 条提示：" + '；'.join(errors[:2])
        self.excel_status.setText('导入完成：' + message)
        InfoBar.success('导入完成', message, parent=self, position=InfoBarPosition.TOP, duration=8000)

    def stop_backfill(self) -> None:
        worker = self._backfill_worker
        if worker is not None and worker.isRunning():
            worker.stop()
            # 先给网络请求收尾的时间，超时就强制结束（只在退出应用时走到）。
            if not worker.wait(8000):
                worker.terminate()
                worker.wait(1500)

    def auto_backfill(self, restored: bool = False, silent: bool = True) -> None:
        """同步/恢复后自动检查并补全封面、页数、时长（无需用户确认）。"""
        if self._backfill_worker is not None and self._backfill_worker.isRunning():
            return
        if silent and time.monotonic() < _RATE_LIMIT_UNTIL:
            return
        if silent and _silent_cooldown_active(self.db):
            return
        if not silent:
            try:
                self.db.delete_setting(SILENT_COOLDOWN_KEY)
            except Exception:
                pass
        seed_from_doulist_items(self.db)
        covers, pages, durations, ratings, summaries = missing_metadata_counts(self.db)
        if not (covers or pages or durations or ratings or summaries):
            return
        # 进度统一由右上角悬浮窗展示，这里不再额外弹提示条。
        self.backfill_metadata(reason='restore' if restored else 'auto')

    def backfill_metadata(self, reason: str = 'import') -> None:
        if self._backfill_worker is not None and self._backfill_worker.isRunning():
            return
        self._backfill_reason = reason
        self.backfill_progress.setRange(0, 0)  # 未知总数时先走不确定进度
        self.backfill_progress.setVisible(True)
        if reason in ('restore', 'auto'):
            self.sync_status.setText('正在从豆瓣补全封面与页数…')
        else:
            self.excel_status.setText('正在从豆瓣补全封面与页数…')
        if reason != 'auto':
            self._backfill_tip = _ElidedStateToolTip('正在补全', '正在从豆瓣补全封面与页数…', self.window())
            self._backfill_tip.move(self._backfill_tip.getSuitablePos())
            self._backfill_tip.show()
        self._backfill_worker = BackfillWorker(self.db, self)
        self._backfill_worker.progress.connect(self._on_backfill_progress)
        self._backfill_worker.done.connect(self._on_backfill_done)
        self._backfill_worker.start()

    def _on_backfill_progress(self, message: str, index: int, total: int) -> None:
        if total and f'{index}/{total}' not in message:
            text = f'{message}（{index}/{total}）'
        else:
            text = message
        if total > 0:
            self.backfill_progress.setRange(0, total)
            self.backfill_progress.setValue(min(index, total))
        if self._backfill_tip is not None:
            self._backfill_tip.setContent(text)
        if getattr(self, '_backfill_reason', 'import') in ('restore', 'auto'):
            self.sync_status.setText(text)
        else:
            self.excel_status.setText(text)

    def _on_backfill_done(self, covers: int, pages: int, durations: int = 0,
                          ratings: int = 0, summaries: int = 0,
                          failed: int = 0) -> None:
        reason = getattr(self, '_backfill_reason', 'import')
        restore = reason in ('restore', 'auto')
        # done 是在线程 run() 末尾发出的，这里先清掉引用，避免 refresh_sync 误判“仍在补全”。
        self._backfill_worker = None
        if self._backfill_tip is not None:
            self._backfill_tip.setContent('补全结束，详见提示信息')
            self._backfill_tip.setState(True)
            self._backfill_tip = None
        self.backfill_progress.setVisible(False)
        self.backfill_progress.setRange(0, 1)
        if not restore:
            self.excel_status.setText('导出文件默认保存在 output/exports。')
        if reason == 'auto':
            # 启动/定时补全保持静默：只更新同步卡片，不弹 InfoBar。
            # 有失败或正在限流冷却期内都写入 6 小时冷却；全部成功才清除。
            if failed > 0 or time.monotonic() < _RATE_LIMIT_UNTIL:
                _set_silent_cooldown(self.db, SILENT_COOLDOWN_SECONDS)
            else:
                self.db.delete_setting(SILENT_COOLDOWN_KEY)
            self.refresh()
            self.records_changed.emit()
            return
        if failed > 0:
            _set_silent_cooldown(self.db, SILENT_COOLDOWN_SECONDS)
        self.refresh()
        self.records_changed.emit()
        parts = []
        if covers:
            parts.append(f'封面 {covers} 张')
        if pages:
            parts.append(f'页数 {pages} 条')
        if durations:
            parts.append(f'时长 {durations} 条')
        if ratings:
            parts.append(f'豆瓣评分 {ratings} 条')
        if summaries:
            parts.append(f'豆瓣简介 {summaries} 条')
        done_text = '已从豆瓣补全' + '、'.join(parts) if parts else ''
        if failed:
            if reason == 'auto' and not done_text:
                return
            hint = '可稍后重试。'
            if not (self.db.get_setting('douban_cookie') or '').strip():
                hint = '可登录豆瓣并同步一次，或稍后重试。'
            message = f'{failed} 条信息未取到，可能触发了豆瓣风控，{hint}'
            if done_text:
                message = f'{done_text}；{message}'
            InfoBar.warning('补全完成（部分失败）' if done_text else '部分信息补全失败',
                            message, parent=self, position=InfoBarPosition.TOP, duration=6000)
        elif done_text:
            InfoBar.success('信息已补全', done_text + '。', parent=self,
                            position=InfoBarPosition.TOP, duration=5000)
        elif reason != 'auto':
            # 没有可补的内容时也要给反馈，避免看起来像卡住。
            InfoBar.info('无需补全', '本机封面与页数都是完整的。', parent=self,
                         position=InfoBarPosition.TOP, duration=4000)

    def _refresh_conflict_button(self) -> None:
        conflicts = self.db.count_book_annotation_conflicts()
        self.conflict_button.setText(
            f'笔记冲突 ({conflicts})' if conflicts else '笔记冲突'
        )
        self.conflict_button.setEnabled(bool(conflicts))
        self.conflict_button.setToolTip(
            f'{conflicts} 条待处理冲突' if conflicts else '当前没有笔记冲突'
        )

    def refresh_conflict_state(self) -> None:
        """只刷新冲突按钮，避免导入后为了更新按钮去重读整个同步状态。"""
        self._refresh_conflict_button()

    def _open_conflicts(self) -> None:
        self._show_conflicts()

    def _show_conflicts(self) -> None:
        show_annotation_conflicts(self.db, self.window())
        self._refresh_conflict_button()

    def refresh_sync(self) -> None:
        self._refresh_conflict_button()
        try:
            info = check_sync(self.db)
        except Exception as exc:
            self.sync_status.setText(f'同步状态读取失败：{exc}')
            return
        lines = []
        root = base_dir(self.db)
        if root is None:
            lines.append('未检测到云盘，请选择同步目录')
        elif not root.is_dir():
            lines.append('同步目录不可用，请重新选择')
        local = db_overview(self.db)
        local_counts = local.get('counts') or {}
        manifest = info.get('manifest')
        if manifest:
            if info.get('missing'):
                lines.append('最新快照还在下载，稍后再试')
            else:
                counts = manifest.get('counts') or {}
                movie, book = counts.get('records_movie'), counts.get('records_book')
                if movie is not None and book is not None:
                    records_text = f'影视 {movie} / 读书 {book}'
                    deltas = []
                    for label, value, mine in (('影视', movie, local_counts.get('records_movie', 0)),
                                               ('读书', book, local_counts.get('records_book', 0))):
                        if value != mine:
                            deltas.append(f'{label} {value - mine:+d}')
                    compared = f'（{"、".join(deltas)}）' if deltas else '（与本机一致）'
                else:
                    diff = int(counts.get('records', 0)) - int(local_counts.get('records', 0))
                    compared = f'（{diff:+d} 条）' if diff else '（与本机一致）'
                    records_text = f'记录 {counts.get("records", 0)}'
                created = str(manifest.get('created_at', ''))[:16]
                device_text = str(manifest.get('device', '未知设备')).removesuffix('.local')
                if manifest.get('platform'):
                    device_text += f' · {manifest["platform"]}'
                notes_count = counts.get('book_annotations', 0)
                if notes_count:
                    records_text += f' · 笔记 {notes_count} 条'
                lines.append(f'{created} · {device_text} · {records_text}{compared}')
        elif info['folder'] and Path(info['folder']).is_dir():
            lines.append('还没有备份，点「立即备份」创建第一份')
        if manifest and info.get('dirty'):
            lines.append('本机有未备份的改动')
        if self._backfill_worker is not None and self._backfill_worker.isRunning():
            # 补全进行中，别把进度文字刷新掉
            return
        self.sync_status.setText('\n'.join(lines))

    def choose_sync_dir(self) -> None:
        start = base_dir(self.db) or Path.home()
        folder = QFileDialog.getExistingDirectory(
            self, '选择同步根目录（会自动创建「书影记录」子目录）', str(start)
        )
        if not folder:
            return
        try:
            Path(folder).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            InfoBar.error('无法使用该目录', str(exc), parent=self,
                          position=InfoBarPosition.TOP, duration=6000)
            return
        selected = Path(folder)
        root = selected.parent if selected.name == SYNC_SUBDIR else selected
        self.db.set_setting('cloud_sync_dir', str(root))
        self.refresh_sync()
        InfoBar.success(
            '同步目录已设置', f'{root / SYNC_SUBDIR}',
            parent=self, position=InfoBarPosition.TOP, duration=5000,
        )

    def _on_auto_backup_changed(self, checked: bool) -> None:
        self.db.set_setting(SETTING_AUTO_BACKUP, '1' if checked else '0')
        self.refresh_sync()

    def _on_auto_sync_changed(self, checked: bool) -> None:
        self.db.set_setting(SETTING_AUTO_SYNC, '1' if checked else '0')
        if checked:
            self.try_auto_sync()
        self.refresh_sync()

    def try_auto_sync(self) -> None:
        """立即尝试一次自动同步；只有本机没有未备份改动时才会真正恢复。"""
        try:
            result = auto_restore(self.db)
        except Exception:
            return
        if not result:
            return
        self.refresh()
        self.records_changed.emit()
        counts = result.get('counts') or {}
        InfoBar.success(
            '已自动同步',
            f"已从云端最新快照恢复 {counts.get('records', 0)} 条记录，"
            f"笔记 {result.get('notes', 0)} 条。",
            parent=self, position=InfoBarPosition.TOP, duration=6000,
        )
        if result.get('notes_error'):
            InfoBar.warning(
                '笔记合并未完成', str(result['notes_error']), parent=self,
                position=InfoBarPosition.TOP, duration=7000,
            )
        QTimer.singleShot(0, self._show_conflicts)

    def backup_to_sync(self) -> None:
        try:
            # 备份前把本机缓存里的历史页数补进数据库；只有用户点备份时才做，
            # 避免把本地可能过时的数据悄悄写进库并上传。
            sync_book_pages(self.db, import_local=True)
            result = create_snapshot(self.db, kind='manual')
        except SyncError as exc:
            InfoBar.error('备份失败', str(exc), parent=self,
                          position=InfoBarPosition.TOP, duration=6000)
            return
        except Exception as exc:
            InfoBar.error('备份失败', str(exc), parent=self,
                          position=InfoBarPosition.TOP, duration=6000)
            return
        if result.get('skipped'):
            if result.get('notes_changed'):
                InfoBar.success(
                    '笔记已备份',
                    f"数据库无变化；已更新同步目录中的笔记（{result.get('notes', 0)} 条）。",
                    parent=self, position=InfoBarPosition.TOP, duration=6000,
                )
            elif result.get('notes', 0):
                InfoBar.success(
                    '笔记已是最新',
                    f"数据库无变化；同步目录中的 {result.get('notes', 0)} 条笔记已经是最新。",
                    parent=self, position=InfoBarPosition.TOP, duration=6000,
                )
            else:
                InfoBar.info(
                    '无需备份',
                    '数据库和笔记都没有新的改动，已跳过；同步目录里保留着之前备份的快照。',
                    parent=self, position=InfoBarPosition.TOP, duration=6000,
                )
            if result.get('notes_error'):
                InfoBar.warning(
                    '笔记备份未完成', str(result['notes_error']), parent=self,
                    position=InfoBarPosition.TOP, duration=7000,
                )
            self.refresh_sync()
            return
        counts = result.get('counts') or {}
        InfoBar.success(
            '已备份到同步目录',
            f"快照 {result['snapshot']} · 记录 {counts.get('records', 0)} 条"
            f" · 计划 {counts.get('plan_items', 0)} 条"
            f" · 笔记 {result.get('notes', 0)} 条",
            parent=self, position=InfoBarPosition.TOP, duration=6000,
        )
        if result.get('notes_error'):
            InfoBar.warning(
                '笔记备份未完成', str(result['notes_error']), parent=self,
                position=InfoBarPosition.TOP, duration=7000,
            )
        self.refresh_sync()

    def restore_from_sync(self) -> None:
        try:
            info = check_sync(self.db)
        except Exception as exc:
            InfoBar.error('读取同步目录失败', str(exc), parent=self,
                          position=InfoBarPosition.TOP, duration=6000)
            return
        folder = Path(info['folder']) if info.get('folder') else None
        snapshots = list_snapshots(folder)
        if not snapshots:
            InfoBar.warning(
                '没有可恢复的备份',
                '请确认已设置同步目录，并先在另一台设备上执行「立即备份」。',
                parent=self, position=InfoBarPosition.TOP, duration=7000,
            )
            return
        if info.get('missing'):
            InfoBar.warning(
                '备份尚未就绪', '最新快照还没有完整下载到本机，可以改选较早的版本或稍后再试。',
                parent=self, position=InfoBarPosition.TOP, duration=7000,
            )
        warning = ''
        if info.get('dirty'):
            warning = '注意：本地有尚未备份的改动，恢复后这些改动将丢失。'
        local = db_overview(self.db)
        local['last_snapshot'] = self.db.get_setting('cloud_sync_last_snapshot')
        picker = SnapshotPickerDialog(snapshots, warning, local, self.window())
        if not picker.exec():
            return
        manifest = picker.selected_snapshot()
        if self._restore_worker is not None and self._restore_worker.isRunning():
            return
        self.sync_restore_button.setEnabled(False)
        self.sync_restore_button.setText('恢复中…')
        self.sync_status.setText('正在恢复云端快照，请稍候…')
        self._restore_worker = _RestoreWorker(self.db, manifest, self)
        self._restore_worker.finished_restore.connect(self._on_restore_finished)
        self._restore_worker.start()

    def _on_restore_finished(self, result, error: str) -> None:
        self.sync_restore_button.setEnabled(True)
        self.sync_restore_button.setText('从云端恢复')
        if error or not isinstance(result, dict):
            self.refresh_sync()
            InfoBar.error('恢复失败', error or '未知错误', parent=self,
                          position=InfoBarPosition.TOP, duration=6000)
            return
        self.refresh()
        self.records_changed.emit()
        restored = result.get('counts') or {}
        InfoBar.success(
            '恢复完成',
            f"已恢复 {restored.get('records', 0)} 条记录，本地笔记 {result.get('notes', 0)} 条；"
            f"旧数据库备份在 {result['local_backup']}",
            parent=self, position=InfoBarPosition.TOP, duration=8000,
        )
        if result.get('notes_error'):
            InfoBar.warning(
                '笔记合并未完成', str(result['notes_error']), parent=self,
                position=InfoBarPosition.TOP, duration=7000,
            )
        self.auto_backfill(restored=True, silent=False)
        QTimer.singleShot(0, self._show_conflicts)

    def open_data_dir(self) -> None:
        ROOT.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(ROOT)))

    def refresh_calibre(self) -> None:
        calibre = find_calibre()
        if calibre:
            self.calibre_label.setText(f'calibre：{calibre}')
            self.calibre_label.setTextColor('#4f7d3a', '#7fae68')
            self.calibre_download_button.hide()
        else:
            self.calibre_label.setText(
                'calibre：未检测到，仅能直接统计 EPUB / TXT / DOCX 字数。'
            )
            self.calibre_label.setTextColor('#b4661f', '#d98a4a')
            self.calibre_download_button.show()

    def open_calibre_install(self) -> None:
        dialog = CalibreInstallDialog(self.window())
        if dialog.exec() and dialog.installed_path:
            self.refresh_calibre()
            InfoBar.success('Calibre 安装完成', '现在可以统计更多电子书格式的字数。',
                            parent=self, position=InfoBarPosition.TOP, duration=6000)

    def open_word_count(self) -> None:
        dialog = WordCountDialog(self.db, self.window())
        dialog.words_updated.connect(self._on_words_updated)
        dialog.exec()

    def _on_words_updated(self, stats: dict) -> None:
        self.refresh()
        self.records_changed.emit()

    def clear_local_state(self) -> None:
        purged = len(self.db.list_purged_records())
        ignored = len(self.db.list_ignored_subjects())
        if not purged and not ignored:
            InfoBar.info('无需清理', '本地没有彻底删除标记或换源忽略记录。', parent=self,
                         position=InfoBarPosition.TOP)
            return
        box = MessageBox(
            '清空本地配置',
            f'将清除彻底删除标记 {purged} 条、换源忽略记录 {ignored} 条。\n'
            '清除后豆瓣同步可能重新加回被彻底删除的条目，确定继续吗？',
            self.window(),
        )
        box.yesButton.setText('清空')
        box.cancelButton.setText('取消')
        if not box.exec():
            return
        result = self.db.clear_sync_state()
        self.refresh()
        self.records_changed.emit()
        InfoBar.success(
            '已清空本地配置',
            f'彻底删除标记 {result["purged"]} 条，换源忽略记录 {result["ignored"]} 条。',
            parent=self, position=InfoBarPosition.TOP, duration=6000,
        )

    def clear_login(self) -> None:
        self.db.delete_setting('douban_cookie')
        self.refresh()
        InfoBar.success('已清除登录', '本地保存的豆瓣 Cookie 已删除。', parent=self,
                        position=InfoBarPosition.TOP)
