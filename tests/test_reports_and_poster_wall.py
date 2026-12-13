from __future__ import annotations

import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import reports
from app.db import Database
from app.poster_wall import (
    CELL_GAP,
    _mosaic_layout,
    _render_tile,
    generate_poster_wall,
)

try:
    from PySide6.QtGui import QColor, QImage
    HAS_PYSIDE6 = True
except ImportError:
    HAS_PYSIDE6 = False


@dataclass
class _StubItem:
    title: str
    rating: int = 5
    cover: str = ''
    cover_url: str = ''
    media_type: str = 'book'
    subject_id: str = ''


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int]) -> bool:
    return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]


class PosterWallAndReportsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = Database(self.root / 'test.db')

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_mosaic_layout_has_no_overlap_and_no_truncation_across_sizes(self) -> None:
        for count in (5, 6, 7, 8, 10, 15, 16, 25, 60, 220, 420):
            items = [_StubItem(title=f'作品 {i}', rating=5 - (i % 5)) for i in range(count)]
            layout, (width, height) = _mosaic_layout(items)

            # Every single input item must appear in the wall (zero silent truncation)
            placed_ids = {id(item) for _, item, _ in layout}
            self.assertEqual(len(placed_ids), count, f'truncated items at count={count}')

            # Bounds & pairwise non-overlap check
            rects = [rect for rect, _, _ in layout]
            for x0, y0, x1, y1 in rects:
                self.assertGreaterEqual(x0, 0)
                self.assertGreaterEqual(y0, 0)
                self.assertLessEqual(x1, width)
                self.assertLessEqual(y1, height)
                self.assertGreater(x1, x0)
                self.assertGreater(y1, y0)

            # Check non-overlap (also check gap on smaller counts to verify CELL_GAP is preserved)
            for i in range(len(rects)):
                for j in range(i + 1, len(rects)):
                    self.assertFalse(
                        _rects_overlap(rects[i], rects[j]),
                        f'overlap at count={count}: {rects[i]} vs {rects[j]}',
                    )
                    if count <= 30:
                        a, b = rects[i], rects[j]
                        sep_x = max(b[0] - a[2], a[0] - b[2])
                        sep_y = max(b[1] - a[3], a[1] - b[3])
                        self.assertGreaterEqual(max(sep_x, sep_y), CELL_GAP)

            if 7 <= count <= 15:
                hero_rects = [rect for rect, _, role in layout if role == 'hero']
                small_rects = [rect for rect, _, role in layout if role == 'small']
                self.assertEqual(len(hero_rects), 1)
                small_w = small_rects[0][2] - small_rects[0][0]
                hero_w = hero_rects[0][2] - hero_rects[0][0]
                self.assertEqual(hero_w, small_w * 2 + CELL_GAP)

    def test_generate_poster_wall_direct_fit_blur_placeholder_and_unique_used_count(self) -> None:
        portrait = self.root / 'portrait.jpg'
        Image.new('RGB', (200, 300), (40, 90, 160)).save(portrait)
        wide = self.root / 'wide.jpg'
        Image.new('RGB', (600, 200), (180, 70, 50)).save(wide)

        # Verify direct-fit vs blur-backdrop branches both produce exact target size
        with Image.open(portrait) as im_p, Image.open(wide) as im_w:
            t_p = _render_tile(im_p, 200, 300, 'dark')
            t_w = _render_tile(im_w, 200, 300, 'light')
            self.assertEqual(t_p.size, (200, 300))
            self.assertEqual(t_w.size, (200, 300))
            # Direct-fit uniform color image keeps exact source color at top edge (no blur blend)
            self.assertEqual(t_p.getpixel((100, 2)), im_p.getpixel((100, 2)))
            # Wide image gets light backdrop blended at top margin
            self.assertGreater(t_w.getpixel((100, 2))[0], 180)

        items = [
            _StubItem(title='置身事内', rating=5, cover=str(portrait)),
            _StubItem(title='宽图封面测试', rating=4, cover=str(wide)),
            _StubItem(title='缺失封面的长标题作品名称测试', rating=4, cover=''),
        ] + [
            _StubItem(title=f'书籍 {i}', rating=3, cover=str(portrait)) for i in range(5)
        ]

        for theme in ('dark', 'light'):
            out = self.root / f'wall_{theme}.jpg'
            info = generate_poster_wall(items, out, theme=theme)
            self.assertTrue(out.is_file())
            self.assertEqual(info['total'], len(items))
            # Only 7 of the 8 unique items have covers; duplicate filler slots must not inflate used
            self.assertEqual(info['used'], 7)
            with Image.open(out) as saved:
                self.assertEqual(saved.size, (info['width'], info['height']))

    def test_load_items_prefers_sqlite_meta_and_populates_media_type(self) -> None:
        self.db.add_manual_record({
            'media_type': 'book', 'subject_id': 'b1001', 'title': '三体',
            'rating': 5, 'effective_date': '2026-05-01', 'status': 'done',
        })
        self.db.set_book_pages('b1001', 512, manual=True)
        self.db.add_manual_record({
            'media_type': 'movie', 'subject_id': 'm2001', 'title': '星际穿越',
            'rating': 5, 'effective_date': '2026-05-02', 'status': 'done',
            'intro': '科幻 / 剧情 / 2014',
        })
        self.db.set_movie_duration('m2001', 169, manual=True)

        with patch.object(reports, 'load_book_meta', return_value={}), \
                patch.object(reports, 'manual_movie_duration', return_value=None), \
                patch.object(reports, 'movie_duration', return_value=None):
            books = reports._load_items(self.db, 'book')
            movies = reports._load_items(self.db, 'movie')

        self.assertEqual(len(books), 1)
        self.assertEqual(books[0].pages, 512)
        self.assertEqual(books[0].media_type, 'book')

        self.assertEqual(len(movies), 1)
        self.assertEqual(movies[0].duration, 169)
        self.assertEqual(movies[0].media_type, 'movie')

    def test_generate_report_book_labels_and_poster_wall_end_to_end(self) -> None:
        cover = self.root / 'book_cover.jpg'
        Image.new('RGB', (200, 300), (60, 110, 150)).save(cover)
        for i in range(7):
            self.db.add_manual_record({
                'media_type': 'book',
                'subject_id': f'bk{i}',
                'title': f'测试书籍 {i}',
                'rating': 5 if i == 0 else 4,
                'effective_date': f'2026-06-{i + 1:02d}',
                'status': 'done',
                'comment': f'这是一条短评 {i}',
                'cover_path': str(cover),
            })

        out_dir = self.root / 'reports_out'
        with patch.object(reports, 'REPORTS_DIR', out_dir), \
                patch.object(reports, 'load_book_meta', return_value={}):
            res = reports.generate_report(
                self.db, 'book', 'year', None, name='测试用户',
                year_value='2026', theme='light',
            )

        html_path = Path(res['html'])
        wall_path = Path(res['wall'])
        self.assertTrue(html_path.is_file())
        self.assertTrue(wall_path.is_file())
        html_text = html_path.read_text(encoding='utf-8')
        self.assertIn('年度首读', html_text)
        self.assertNotIn('年度首看', html_text)
        self.assertIn(f'{wall_path.name}?v=', html_text)

    @unittest.skipUnless(HAS_PYSIDE6, 'PySide6 not installed')
    def test_trim_report_image_preserves_narrow_centered_footer(self) -> None:
        img = QImage(1200, 1000, QImage.Format_RGB32)
        img.fill(QColor(15, 19, 27))
        # Place a narrow 4px footer mark at x=547 (intentionally off 12-column sample grid)
        for y in range(700, 706):
            for x in range(545, 550):
                img.setPixelColor(x, y, QColor(229, 180, 95))

        trimmed = reports._trim_report_image(img)
        self.assertGreaterEqual(trimmed.height(), 706)
        self.assertLessEqual(trimmed.height(), 740)

    def test_parse_genres_supports_space_and_slash_separators(self) -> None:
        from app.media_meta import parse_genres

        self.assertEqual(
            parse_genres('2008 / 美国 / 动作 科幻 惊悚 冒险 / 乔恩·费儒'),
            ['动作', '科幻', '惊悚', '冒险'],
        )
        self.assertEqual(
            parse_genres('剧情 / 爱情 / 1994 / 美国'),
            ['剧情', '爱情'],
        )

    def test_poster_wall_top5_are_larger_and_duplicates_stay_far_apart(self) -> None:
        import math
        from app.poster_wall import _slot_center

        items = [
            _StubItem(title=f'电影 {i}', rating=(1 if i == 46 else 5 - (i // 10)))
            for i in range(47)
        ]
        layout, (w, h) = _mosaic_layout(items)
        roles = [role for _, _, role in layout[:5]]
        self.assertEqual(roles, ['hero', 'large', 'large', 'large', 'large'])
        self.assertEqual(layout[5][2], 'small')

        by_id: dict[int, list[tuple[int, int, int, int]]] = {}
        for rect, item, _ in layout:
            by_id.setdefault(id(item), []).append(rect)
        for rects in by_id.values():
            if len(rects) > 1:
                c1, c2 = _slot_center(rects[0]), _slot_center(rects[1])
                dist = math.hypot(c1[0] - c2[0], c1[1] - c2[1])
                self.assertGreater(dist, min(w, h) * 0.5)

    def test_rank_score_and_quotes_align_with_ios_v31(self) -> None:
        from app.reports import ReportItem, _rank_key, _rank_score, _render_quotes

        star5_empty = ReportItem(1, '1', '五星无评', '', 5, '2026-01-01', '', '', '')
        star4_long = ReportItem(2, '2', '四星长评', '', 4, '2026-12-31', '评' * 2500, '', '')
        star5_short = ReportItem(3, '3', '五星短评', '', 5, '2026-01-02', '  很 棒  ', '', '')
        star5_cap_a = ReportItem(4, '4', '五星满额A', '', 5, '2026-02-01', '字' * 2000, '', '')
        star5_cap_b = ReportItem(5, '5', '五星满额B', '', 5, '2026-03-01', '字' * 3000, '', '')
        blank_comment = ReportItem(6, '6', '空白评论', '', 5, '2026-05-01', '   \n\t  ', '', '')
        mid_comment = ReportItem(7, '7', '中等短评', '', 3, '2026-04-01', '不错' * 50, '', '')
        tiny_comment = ReportItem(8, '8', '极短评论', '', 5, '2026-04-02', '好', '', '')

        self.assertGreater(_rank_score(star5_empty), _rank_score(star4_long))
        self.assertAlmostEqual(_rank_score(star4_long), 400.0 + (2000 ** 0.5) * 2.0, places=5)
        self.assertEqual(_rank_score(star5_cap_a), _rank_score(star5_cap_b))

        ranked = sorted(
            [star5_empty, star4_long, star5_short, star5_cap_a, star5_cap_b],
            key=_rank_key,
            reverse=True,
        )
        self.assertEqual([x.title for x in ranked], ['五星满额B', '五星满额A', '五星短评', '五星无评', '四星长评'])

        quotes_html = _render_quotes([
            star5_empty, star4_long, star5_short, star5_cap_a,
            star5_cap_b, blank_comment, mid_comment, tiny_comment,
        ])
        self.assertEqual(quotes_html.count('<article class="quote-card">'), 5)
        self.assertNotIn('空白评论', quotes_html)
        self.assertNotIn('五星无评', quotes_html)
        self.assertNotIn('极短评论', quotes_html)


if __name__ == '__main__':
    unittest.main()
