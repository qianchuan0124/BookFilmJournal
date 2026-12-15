from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app import top250
from app.cloud_sync import _capture_intro_rating, _restore_intro_rating
from app.db import Database
from app.ui.formatting import display_title, item_summary


class FormattingTests(unittest.TestCase):
    def test_display_title_keeps_chinese_only(self) -> None:
        self.assertEqual(display_title('美国队长2 / Captain America 2'), '美国队长2')
        self.assertEqual(display_title('  汉阙  '), '汉阙')
        self.assertEqual(display_title(''), '')


class Top250CacheTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / 'top250.json'
        self._old_path = top250.CACHE_PATH
        top250.CACHE_PATH = self.path
        top250._MEMO.clear()

    def tearDown(self) -> None:
        top250.CACHE_PATH = self._old_path
        top250._MEMO.clear()
        self._tmp.cleanup()

    def _write(self, payload: dict) -> None:
        self.path.write_text(json.dumps(payload), encoding='utf-8')
        top250._MEMO.clear()

    def test_rank_and_rating(self) -> None:
        self._write({
            'version': top250.CACHE_VERSION,
            'fetched_at': '2099-01-01 00:00:00',
            'movie': {'1292064': 10},
            'movie_ratings': {'1292064': 9.4},
            'book': {'1007305': 1},
            'book_ratings': {'1007305': 9.7},
        })
        self.assertEqual(top250.rank_of('movie', '1292064'), 10)
        self.assertEqual(top250.rating_of('movie', '1292064'), 9.4)
        self.assertEqual(top250.rating_of('book', 1007305), 9.7)
        self.assertEqual(top250.rank_of('movie', 'missing'), 0)
        self.assertFalse(top250._stale())

    def test_items_list(self) -> None:
        self._write({
            'version': top250.CACHE_VERSION,
            'fetched_at': '2099-01-01 00:00:00',
            'movie': {'1': 1},
            'movie_items': [
                {'rank': 2, 'id': '2', 'title': '乙', 'url': '', 'rating': 9.0},
                {'rank': 1, 'id': '1', 'title': '甲', 'url': 'https://x', 'rating': 9.5},
            ],
        })
        entries = top250.items('movie')
        self.assertEqual([item['rank'] for item in entries], [1, 2])
        self.assertEqual(entries[0]['title'], '甲')
        self.assertAlmostEqual(entries[0]['rating'], 9.5, places=1)

    def test_old_cache_is_stale(self) -> None:
        self._write({'version': 1, 'fetched_at': '2099-01-01 00:00:00',
                     'movie': {}, 'book': {}})
        self.assertTrue(top250._stale())


class SummaryAndOrderTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / 'test.db')
        self.db.upsert_records([
            {'media_type': 'movie', 'subject_id': '1', 'status': 'done',
             'title': '甲', 'comment': ''},
            {'media_type': 'book', 'subject_id': '2', 'status': 'done',
             'title': '乙', 'comment': ''},
        ])

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_summary_prefers_longer_text(self) -> None:
        self.assertEqual(self.db.set_record_summary('movie', '1', '短简介'), 1)
        self.assertEqual(self.db.set_record_summary('movie', '1', '更长的简介文本'), 1)
        self.assertEqual(self.db.set_record_summary('movie', '1', '短'), 0)
        with self.db._connect() as conn:
            summary = conn.execute(
                "SELECT summary FROM records WHERE subject_id='1'").fetchone()[0]
        self.assertEqual(summary, '更长的简介文本')

    def test_reorder_doulists_keeps_other_type(self) -> None:
        for index, (media_type, douban_id, title) in enumerate((
                ('movie', 'm1', '影1'), ('book', 'b1', '书1'),
                ('movie', 'm2', '影2'), ('movie', 'm3', '影3'))):
            self.db.upsert_doulist(media_type, douban_id, title, '',
                                   0, 'created', position=index)
        rows = self.db.list_doulists()
        movies = [int(row['id']) for row in rows if row['media_type'] == 'movie']
        books = [int(row['id']) for row in rows if row['media_type'] == 'book']
        self.db.reorder_doulists(list(reversed(movies)), ('movie', 'mixed'))
        after = [(int(row['id']), row['media_type']) for row in self.db.list_doulists()]
        self.assertEqual([i for i, t in after if t == 'movie'], list(reversed(movies)))
        self.assertEqual([i for i, t in after if t == 'book'], books)

    def test_intro_rating_capture_and_restore(self) -> None:
        self.db.set_record_summary('movie', '1', '本机简介')
        self.db.set_community_rating('movie', '1', 9.1)
        snapshot = _capture_intro_rating(self.db)
        with self.db._connect() as conn:
            conn.execute("UPDATE records SET summary=''")
            conn.execute('UPDATE movie_meta SET community_rating=0')
        _restore_intro_rating(self.db, snapshot)
        with self.db._connect() as conn:
            summary = conn.execute(
                "SELECT summary FROM records WHERE subject_id='1'").fetchone()[0]
            score = conn.execute(
                "SELECT community_rating FROM movie_meta WHERE subject_id='1'").fetchone()[0]
        self.assertEqual(summary, '本机简介')
        self.assertAlmostEqual(float(score), 9.1, places=1)

    def test_doulist_and_plan_items_fallback_to_record_summary(self) -> None:
        self.db.set_record_summary('movie', '1', '来自记录的简介')
        doulist_id = self.db.upsert_doulist('movie', 'd1', '我的豆列', '', 1, 'created')
        self.db.replace_doulist_items(doulist_id, [
            {'media_type': 'movie', 'subject_id': '1', 'title': '示例电影', 'summary': ''},
        ])
        folder_id = self.db.add_plan_folder('movie', '待看')
        self.db.add_plan_item({'subject_id': '1', 'title': '示例电影', 'summary': ''}, folder_id)

        d_items = self.db.doulist_items(doulist_id)
        p_items = self.db.list_plan_items('movie', folder_id)
        self.assertEqual(item_summary(d_items[0]), '来自记录的简介')
        self.assertEqual(item_summary(p_items[0]), '来自记录的简介')

    def test_reconcile_summaries_syncs_across_plan_doulist_and_records(self) -> None:
        doulist_id = self.db.upsert_doulist('movie', 'd2', '我的豆列2', '', 1, 'created')
        self.db.replace_doulist_items(doulist_id, [
            {'media_type': 'movie', 'subject_id': '30167974', 'title': '浪客剑心 最终章 人诛篇', 'summary': ''},
        ])
        folder_id = self.db.add_plan_folder('movie', '待看2')
        self.db.add_plan_item(
            {'subject_id': '30167974', 'title': '浪客剑心 最终章 人诛篇'},
            folder_id,
        )
        with self.db._connect() as conn:
            conn.execute(
                "UPDATE plan_items SET summary='来自计划表的265字完整简介' WHERE subject_id='30167974'"
            )
        updated = self.db.reconcile_summaries()
        self.assertGreaterEqual(updated, 1)
        d_items = self.db.doulist_items(doulist_id)
        self.assertEqual(item_summary(d_items[0]), '来自计划表的265字完整简介')


if __name__ == '__main__':
    unittest.main()
