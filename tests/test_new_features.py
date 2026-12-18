from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app import top250
from app.cloud_sync import _capture_intro_rating, _restore_intro_rating
from app.db import Database
from app.ui.formatting import display_title, format_note_time, item_summary
from app.reports import (
    ReportItem, _display_text, _render_featured, _render_highlights, _render_quotes,
)


class FormattingTests(unittest.TestCase):
    def test_note_time_normalized(self) -> None:
        self.assertEqual(
            format_note_time('2026-12-18T15:20:05+08:00'), '2026-12-18 15:20')
        self.assertEqual(format_note_time('2022-03-27 15:09:00'), '2022-03-27 15:09')
        self.assertEqual(format_note_time(''), '')
        self.assertEqual(format_note_time('未知时间'), '未知时间')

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


class LocalNoteTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / 'test.db')

    def tearDown(self):
        self._tmp.cleanup()

    def test_add_edit_delete_local_note(self):
        from app.book_notes import count_book_notes, count_notes_by_title, load_book_notes
        note_id = self.db.add_local_book_annotation(
            '我与地坛', text='园子荒芜但并不衰败', note='读书笔记')
        self.assertGreater(note_id, 0)
        # 空内容不创建
        self.assertEqual(self.db.add_local_book_annotation('我与地坛', '', ' '), 0)
        items = load_book_notes(self.db, title='我与地坛')
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['source_key'], 'local')
        self.assertEqual(items[0]['source'], '本地')
        self.assertEqual(items[0]['text'], '园子荒芜但并不衰败')
        self.assertEqual(items[0]['note'], '读书笔记')
        self.assertEqual(count_book_notes(self.db, title='我与地坛'), 1)
        self.assertEqual(count_notes_by_title(self.db, ['我与地坛'])['我与地坛'], 1)

        # 编辑与软删除
        self.db.update_book_annotation(note_id, '新的摘录', '新的笔记')
        items = load_book_notes(self.db, title='我与地坛')
        self.assertEqual((items[0]['text'], items[0]['note']), ('新的摘录', '新的笔记'))
        self.db.delete_book_annotation(note_id)
        self.assertEqual(load_book_notes(self.db, title='我与地坛'), [])
        self.assertEqual(count_book_notes(self.db, title='我与地坛'), 0)

    def test_local_note_merged_through_cloud_notes_payload(self):
        from app.book_notes import load_book_notes
        from app.note_sync import collect_payload, merge_into_db
        note_id = self.db.add_local_book_annotation(
            '我与地坛', text='园子荒芜但并不衰败', note='读书笔记')
        payload = collect_payload(self.db)
        local_entries = [e for e in payload['notes'] if e.get('source') == 'local']
        self.assertEqual(len(local_entries), 1)
        self.assertEqual(local_entries[0]['source_id'].startswith('local-'), True)

        other = Database(Path(self._tmp.name) / 'other.db')
        merge_into_db(other, payload['notes'])
        items = load_book_notes(other, title='我与地坛')
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['source_key'], 'local')
        self.assertEqual(items[0]['text'], '园子荒芜但并不衰败')
        # 重复合并不产生副本
        merge_into_db(other, payload['notes'])
        self.assertEqual(len(load_book_notes(other, title='我与地坛')), 1)

        # 本机编辑后再次合并：同一 source_id 内容不同按既有协议生成冲突，不重复建条
        self.db.update_book_annotation(note_id, '新的摘录', '新的笔记')
        merge_into_db(other, collect_payload(self.db)['notes'])
        self.assertEqual(other.count_book_annotation_conflicts(), 1)
        items = load_book_notes(other, title='我与地坛')
        self.assertEqual(len(items), 1)
        conflicts = other.list_book_annotation_conflicts()
        other.resolve_book_annotation_conflict(int(conflicts[0]['id']), keep_local=False)
        items = load_book_notes(other, title='我与地坛')
        self.assertEqual((items[0]['text'], items[0]['note']), ('新的摘录', '新的笔记'))

    def test_local_note_asset_grouping_and_deletion_sync(self):
        from app.book_notes import load_book_notes
        from app.note_sync import collect_payload, merge_into_db
        note_id = self.db.add_local_book_annotation(
            '我与地坛', text='摘录', note='笔记', record_id=5)
        payload = collect_payload(self.db)
        local = [e for e in payload['notes'] if e.get('source') == 'local'][0]
        # 不再使用本机自增 id，按书名统一归组
        self.assertEqual(local['asset_id'], 'local:title:我与地坛')

        other = Database(Path(self._tmp.name) / 'group.db')
        other.add_local_book_annotation('我与地坛', text='其他设备', record_id=9)
        merge_into_db(other, payload['notes'], deleted_notes=payload.get('deleted_notes'))
        assets = other.list_annotation_assets()
        self.assertEqual([a['asset_id'] for a in assets], ['local:title:我与地坛'])
        self.assertEqual(int(assets[0]['note_count']), 2)
        self.assertEqual(
            sorted(i['text'] for i in load_book_notes(other, title='我与地坛')),
            ['其他设备', '摘录'])

        # 删除本地笔记 -> deleted_notes 传播到另一设备
        self.db.delete_book_annotation(note_id)
        payload2 = collect_payload(self.db)
        self.assertEqual(len(payload2['deleted_notes']), 1)
        self.assertEqual(payload2['deleted_notes'][0]['source_id'], local['source_id'])
        merge_into_db(other, payload2['notes'], deleted_notes=payload2['deleted_notes'])
        self.assertEqual(
            [i['text'] for i in load_book_notes(other, title='我与地坛')],
            ['其他设备'])
        # 旧 notes 文件里的条目不会复活已删除的笔记
        merge_into_db(other, payload['notes'])
        self.assertEqual(
            [i['text'] for i in load_book_notes(other, title='我与地坛')],
            ['其他设备'])

    def test_legacy_local_note_payload_label_remapped(self):
        from app.book_notes import load_book_notes
        from app.note_sync import merge_into_db
        other = Database(Path(self._tmp.name) / 'legacy.db')
        merge_into_db(other, [{
            'source': 'apple_books', 'source_id': 'local-legacy1',
            'asset_id': 'local:title:我与地坛', 'title': '我与地坛',
            'kind': '', 'selected_text': '旧格式', 'note': '',
            'created_at': '2026-12-16 10:00:00', 'modified_at': '2026-12-16 10:00:00',
        }])
        items = load_book_notes(other, title='我与地坛')
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]['source_key'], 'local')
        self.assertEqual(items[0]['text'], '旧格式')


class BookNotesTitleMatchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self._tmp.name) / 'notes.db')

    def tearDown(self):
        self._tmp.cleanup()

    def test_subtitle_volumes_are_not_merged(self):
        from app.book_notes import count_book_notes, count_notes_by_title, load_book_notes
        macro = '经济学原理（第7版）：宏观经济学分册'
        micro = '经济学原理（第7版）：微观经济学分册'
        self.db.add_local_book_annotation(macro, text='宏观摘录', note='宏观笔记')
        self.db.add_local_book_annotation(micro, text='微观摘录', note='微观笔记')
        macro_items = load_book_notes(self.db, title=macro)
        micro_items = load_book_notes(self.db, title=micro)
        self.assertEqual([i['text'] for i in macro_items], ['宏观摘录'])
        self.assertEqual([i['text'] for i in micro_items], ['微观摘录'])
        counts = count_notes_by_title(self.db, [macro, micro])
        self.assertEqual(counts[macro], 1)
        self.assertEqual(counts[micro], 1)
        self.assertEqual(count_book_notes(self.db, title=macro), 1)
        self.assertEqual(count_book_notes(self.db, title=micro), 1)

    def test_prefix_and_edition_variants_still_match(self):
        from app.book_notes import _same_book, load_book_notes
        self.assertTrue(_same_book('叫魂', '叫魂：1768年中国妖术大恐慌'))
        self.assertTrue(_same_book('三体全集', '三体：“地球往事”三部曲之一'))
        self.assertTrue(_same_book('平凡的世界（全三部）', '平凡的世界（全三册）'))
        self.assertFalse(_same_book('经济学原理（第7版）：宏观经济学分册',
                                    '经济学原理（第7版）：微观经济学分册'))
        self.assertFalse(_same_book('三体', '三体Ⅱ：黑暗森林'))
        self.assertFalse(_same_book('明朝那些事儿（第1部）', '明朝那些事儿（第2部）'))
        self.assertFalse(_same_book('经济学原理（宏观）', '经济学原理（微观）'))
        self.assertFalse(_same_book('经济学原理（宏观版）', '经济学原理（微观版）'))
        self.assertFalse(_same_book(
            '经济学原理（宏观经济学分册）', '经济学原理（微观经济学分册）'))
        self.assertTrue(_same_book(
            '经济学原理（第7版）：宏观经济学分册',
            '经济学原理（第8版）：宏观经济学分册'))
        self.assertTrue(_same_book(
            '证券分析：原书第6版(经典畅销版全两册)',
            '证券分析：原书第6版(经典畅销版全两册)(投资者的圣经)'))
        self.db.add_local_book_annotation(
            '叫魂：1768年中国妖术大恐慌', text='叫魂摘录')
        self.assertEqual(
            [i['text'] for i in load_book_notes(self.db, title='叫魂')],
            ['叫魂摘录'])


class NoteSyncRestoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_export_restore_respects_local_note_tombstones(self):
        from app import cloud_sync
        from app.book_notes import load_book_notes
        from app.note_sync import export_local_notes
        tag = str(cloud_sync.device_profile().get('tag') or 'device')
        folder = self.root / 'sync'
        notes_dir = folder / 'notes'
        notes_dir.mkdir(parents=True)
        payload = {
            'version': 1,
            'device': {'tag': tag},
            'notes': [
                {
                    'source': 'local', 'source_id': 'local-live',
                    'asset_id': 'local:title:我与地坛', 'title': '我与地坛',
                    'selected_text': '保留的笔记', 'note': '',
                    'created_at': '2026-12-18 10:00:00',
                    'modified_at': '2026-12-18 10:00:00',
                },
                {
                    'source': 'local', 'source_id': 'local-dead',
                    'asset_id': 'local:title:我与地坛', 'title': '我与地坛',
                    'selected_text': '已删除的旧笔记', 'note': '',
                    'created_at': '2026-12-18 09:00:00',
                    'modified_at': '2026-12-18 09:00:00',
                },
            ],
            'deleted_notes': [{
                'source': 'local', 'source_id': 'local-dead',
                'deleted_at': '2026-12-18 11:00:00',
                'title': '我与地坛', 'asset_id': 'local:title:我与地坛',
            }],
        }
        (notes_dir / f'book_notes_{tag}.json').write_text(
            json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        db = Database(self.root / 'restored.db')
        export_local_notes(db, folder=folder)
        texts = [item['text'] for item in load_book_notes(db, title='我与地坛')]
        self.assertEqual(texts, ['保留的笔记'])
        # 墓碑也被恢复，后续旧文件不会复活被删除的笔记
        self.assertEqual(len(db.local_annotation_tombstones()), 1)


class Top250TitleMatchTests(unittest.TestCase):
    def test_title_keys_cover_edition_variants(self):
        from app.ui.dialogs import Top250Dialog
        same = [
            ('三体全集', '三体：“地球往事”三部曲之一'),
            ('平凡的世界（全三部）', '平凡的世界（全三册）'),
            ('叫魂', '叫魂：1768年中国妖术大恐慌'),
        ]
        for left, right in same:
            self.assertTrue(
                set(Top250Dialog._title_keys(left)) & set(Top250Dialog._title_keys(right)),
                f'{left} should match {right}')
        differ = [('三体', '三体Ⅱ：黑暗森林'), ('沙丘（第一部）', '沙丘（第二部）')]
        for left, right in differ:
            self.assertFalse(
                set(Top250Dialog._title_keys(left)) & set(Top250Dialog._title_keys(right)),
                f'{left} should not match {right}')


class ExportNameTests(unittest.TestCase):
    def test_note_export_file_name_and_heading(self):
        from app.ui.formatting import export_markdown_name
        self.assertEqual(
            export_markdown_name('我与地坛 / Wo Yu Di Tan', date='2026-12-16'),
            '我与地坛 - 2026-12-16.md')
        self.assertEqual(
            export_markdown_name('A/B:测试?', date='2026-12-16'),
            'A B 测试 - 2026-12-16.md')
        self.assertEqual(
            export_markdown_name('', 'book-notes', date='2026-12-16'),
            'book-notes - 2026-12-16.md')


class ReportTextTests(unittest.TestCase):
    def test_summary_fallback_and_no_duplicate_sections(self) -> None:
        items = [
            ReportItem(1, '1', '甲', '', 5, '2026-01-01', '', '', ''),
            ReportItem(2, '2', '乙', '', 4, '2026-01-02', '短评乙', '', ''),
            ReportItem(3, '3', '丙', '', 4, '2026-01-03', '', '', ''),
            ReportItem(4, '4', '丁', '', 3, '2026-01-04', '短评丁', '', ''),
        ]
        items[0].summary = '豆瓣简介甲'
        items[2].summary = '豆瓣简介丙'
        self.assertEqual(_display_text(items[0]), '豆瓣简介甲')
        featured_html = _render_featured(items[0], 'movie', Path('.'))
        self.assertIn('豆瓣简介甲', featured_html)

        highlights_html, used_ids, used_texts = _render_highlights(
            items, 'month', 'movie', Path('.'))
        self.assertIn(1, used_ids)
        # 本期最佳、首看、收官、最长短评之间按记录去重
        self.assertEqual(len(used_ids), len(set(used_ids)))
        self.assertNotIn('甲', highlights_html)

        quotes_html = _render_quotes(
            items, exclude_ids={1} | used_ids,
            exclude_texts=used_texts | {'豆瓣简介甲'})
        self.assertNotIn('短评乙', quotes_html)
        self.assertNotIn('短评丁', quotes_html)

        longest_items = [
            ReportItem(11, '11', '甲', '', 5, '2026-02-01', '', '', ''),
            ReportItem(12, '12', '乙', '', 4, '2026-02-02', '', '', ''),
            ReportItem(13, '13', '丙', '', 4, '2026-02-03', '短评丙', '', ''),
            ReportItem(14, '14', '丁', '', 4, '2026-02-04', '这是最长的一条真实个人短评内容', '', ''),
        ]
        longest_items[0].summary = '简介甲'
        longest_items[1].summary = '超长简介乙超长简介乙超长简介乙'
        longest_html, _, _ = _render_highlights(
            longest_items, 'month', 'movie', Path('.'))
        longest_part = longest_html.split('最长短评', 1)[1]
        self.assertNotIn('超长简介乙', longest_part)
        self.assertNotIn('简介甲', longest_part)
        self.assertIn('短评', longest_part)
        # 只有简介没有短评的记录不参与精选短评 / 最长短评
        self.assertNotIn('豆瓣简介丙', quotes_html)
        all_quotes = _render_quotes(items)
        self.assertNotIn('豆瓣简介甲', all_quotes)
        self.assertNotIn('豆瓣简介丙', all_quotes)
        self.assertIn('短评乙', all_quotes)

        # 重复短评先按质量排序再去重，保留评分更高的记录
        dup = [
            ReportItem(21, '21', '低分', '', 2, '2026-03-01', '同一段话', '', ''),
            ReportItem(22, '22', '高分', '', 5, '2026-03-02', '同一段话', '', ''),
        ]
        dup_html = _render_quotes(dup)
        self.assertEqual(dup_html.count('quote-card'), 1)
        self.assertIn('高分', dup_html)
        self.assertNotIn('低分', dup_html)
        # exclude_texts 传入未归一化文本（含空白/大小写）也能去重
        spaced = [ReportItem(23, '23', '丙', '', 4, '2026-03-03', 'Note  Text', '', '')]
        self.assertNotIn('Note  Text', _render_quotes(spaced, exclude_texts={'note text'}))

if __name__ == '__main__':
    unittest.main()
