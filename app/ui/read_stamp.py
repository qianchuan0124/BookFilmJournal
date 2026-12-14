import math
import random

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QWidget
from qfluentwidgets import isDarkTheme

from app.config import READ_LABELS

_STAMP_FONT_CACHE: dict[str, str] = {}


def _pick_font(key: str, candidates: tuple[str, ...]) -> str:
    if key in _STAMP_FONT_CACHE:
        return _STAMP_FONT_CACHE[key]
    available = set(QFontDatabase.families())
    chosen = next((name for name in candidates if name in available), '')
    _STAMP_FONT_CACHE[key] = chosen
    return chosen


class ReadStamp(QWidget):
    def __init__(self, media_type: str, date_str: str = '', rating: int = 0,
                 size: int = 96, parent=None):
        super().__init__(parent)
        self.media_type = media_type
        self.date_str = date_str or ''
        self.rating = max(0, min(5, int(rating or 0)))
        seed = f'{media_type}|{self.date_str}|{self.rating}'
        rng = random.Random(seed)
        self.seed = seed
        self.angle = -14 + rng.uniform(-3.0, 3.0)
        self.ink_alpha = 195 + rng.randint(0, 20)
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

    def _palette(self):
        if isDarkTheme():
            ink = QColor(229, 174, 92, self.ink_alpha)
            star = QColor(245, 208, 138, min(235, self.ink_alpha + 18))
        else:
            # 亮色使用经典朱砂红印泥，做旧后更有盖章质感
            ink = QColor(178, 56, 42, self.ink_alpha)
            star = QColor(196, 72, 48, min(235, self.ink_alpha + 18))
        return ink, star

    def paintEvent(self, event) -> None:
        dpr = max(1.0, float(self.devicePixelRatioF()))
        buf = QPixmap(int(self.width() * dpr), int(self.height() * dpr))
        buf.setDevicePixelRatio(dpr)
        buf.fill(Qt.transparent)

        painter = QPainter(buf)
        painter.setRenderHint(QPainter.Antialiasing)
        scale = self.width() / 100
        painter.scale(scale, scale)
        painter.translate(50, 50)
        painter.rotate(self.angle)
        painter.translate(-50, -50)

        ink_color, star_color = self._palette()
        rng = random.Random(self.seed)
        painter.setBrush(Qt.NoBrush)
        self._draw_ring(painter, QRectF(3, 3, 94, 94), rng, ink_color, base_w=1.6)
        self._draw_ring(painter, QRectF(8, 8, 84, 84), rng, ink_color, base_w=1.25)
        painter.setPen(QPen(ink_color, 1.35))
        painter.drawRoundedRect(QRectF(12, 33, 76, 26), 4.5, 4.5)

        year = self.date_str[:4] if len(self.date_str) >= 4 else ''
        month_day = ''
        if len(self.date_str) >= 10:
            month_day = f'{self.date_str[5:7]}.{self.date_str[8:10]}'
        done_text = READ_LABELS.get(self.media_type, ('已读', '未读'))[0]
        stars = '★' * self.rating + '☆' * (5 - self.rating)

        year_font = QFont(self.font())
        date_family = _pick_font('date', ('Songti SC', 'STSong', 'SimSun', 'Georgia'))
        if date_family:
            year_font.setFamily(date_family)
        year_font.setPixelSize(11)
        year_font.setLetterSpacing(QFont.AbsoluteSpacing, 0.8)
        painter.setFont(year_font)
        painter.setPen(ink_color)
        painter.drawText(QRectF(0, 14, 100, 14), Qt.AlignCenter, year)

        stamp_font = QFont(self.font())
        seal_family = _pick_font(
            'seal',
            ('Libian SC', 'Baoli SC', 'Weibei SC', 'Kaiti SC', 'STKaiti', 'KaiTi',
             'STFangsong', 'FangSong', 'Songti SC', 'SimSun'),
        )
        if seal_family:
            stamp_font.setFamily(seal_family)
        stamp_font.setPixelSize(18)
        stamp_font.setBold(True)
        stamp_font.setLetterSpacing(QFont.AbsoluteSpacing, 3.0)
        painter.setFont(stamp_font)
        painter.drawText(QRectF(2, 33, 100, 26), Qt.AlignCenter, done_text)

        star_font = QFont(self.font())
        star_font.setPixelSize(12)
        star_font.setBold(False)
        painter.setFont(star_font)
        painter.setPen(star_color)
        painter.drawText(QRectF(0, 62, 100, 14), Qt.AlignCenter, stars)

        painter.setFont(year_font)
        painter.setPen(ink_color)
        painter.drawText(QRectF(0, 77, 100, 13), Qt.AlignCenter, month_day)

        # 用 DestinationOut 在印泥上镂空出纸张纹理与干涸缺墨斑驳感
        painter.setCompositionMode(QPainter.CompositionMode_DestinationOut)
        painter.setPen(Qt.NoPen)
        for _ in range(95):
            angle = rng.uniform(0, math.tau)
            radius = rng.uniform(4, 48)
            x = 50 + math.cos(angle) * radius
            y = 50 + math.sin(angle) * radius
            rx = rng.uniform(0.5, 1.8)
            ry = rng.uniform(0.4, 1.4)
            painter.setBrush(QColor(0, 0, 0, rng.randint(45, 165)))
            painter.drawEllipse(QRectF(x, y, rx, ry))
        # 几道极细的纸纤维划痕，增强做旧印章质感
        for _ in range(6):
            angle = rng.uniform(0, math.tau)
            radius = rng.uniform(14, 44)
            cx = 50 + math.cos(angle) * radius
            cy = 50 + math.sin(angle) * radius
            dx = rng.uniform(-6, 6)
            dy = rng.uniform(-6, 6)
            painter.setPen(QPen(QColor(0, 0, 0, rng.randint(60, 130)), rng.uniform(0.4, 0.8)))
            painter.drawLine(QRectF(cx, cy, dx, dy).topLeft(), QRectF(cx, cy, dx, dy).bottomRight())
        painter.end()

        out = QPainter(self)
        out.drawPixmap(0, 0, buf)
        out.end()

    def _draw_ring(self, painter: QPainter, rect: QRectF, rng: random.Random,
                   ink_color: QColor, base_w: float = 1.4) -> None:
        r, g, b, _ = ink_color.getRgb()
        segments = 24
        step = 360.0 / segments
        for index in range(segments):
            if rng.random() < 0.08:
                continue  # 偶发微小断墨缺口
            start = index * step + rng.uniform(0, 1.4)
            span = step - rng.uniform(0.6, 3.2)
            jitter = rng.uniform(-0.45, 0.45)
            alpha = int(self.ink_alpha * rng.uniform(0.55, 1.0))
            width = max(0.8, base_w + rng.uniform(-0.35, 0.35))
            painter.setPen(QPen(QColor(r, g, b, alpha), width))
            painter.drawArc(rect.adjusted(jitter, jitter, -jitter, -jitter),
                            int(start * 16), int(span * 16))
