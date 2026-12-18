from __future__ import annotations

import json
import sqlite3
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from app.cloud_sync import (
    LOCAL_ONLY_TABLES, LOCAL_SETTING_KEYS, PRESERVE_ON_RESTORE,
    _device_tag, _load_devices, _restore_local_only_tables, _sidecar_notes_count,
    create_snapshot, list_snapshots, load_manifest, restore_snapshot, state_id,
)
from app.apple_books import import_annotations, read_annotations
from app.book_notes import count_book_notes, count_notes_by_title, load_book_notes
from app.db import Database
from app.kindle.apnx import apnx_path_for, read_mobi_info, write_kindle_apnx
from app.kindle.calibre_meta import find_local_matches, read_calibre_books
from app.kindle.clippings import parse_clippings
from app.kindle.device import KindleDeviceInfo
from app.kindle.device_books import DeviceBook, find_missing_groups, scan_device_books
from app.kindle.library import LocalLibrary, _epub_metadata
from app.kindle.names import safe_file_name
from app.kindle.preview import _epub_body
from app.kindle.thumbnail import _safe_identifier, ensure_asin, read_identifiers
from app.kindle.transfer import TransferError, copy_to_device
from app.note_sync import export_local_notes, merge_into_db


class KindleBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = Database(self.root / 'test.db')
        self.library = LocalLibrary(
            self.db,
            books_dir=self.root / 'books',
            covers_dir=self.root / 'covers',
            optimized_dir=self.root / 'optimized',
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_clippings_chinese_and_english_and_nested_parens(self) -> None:
        sample = (
            '百年孤独 (加西亚·马尔克斯 (范晔 译))\n'
            '- 您在第 12 页（位置 #123-125）的标注 | 添加于 2026年12月10日星期四 下午8:30:00\n\n'
            '多年以后，面对行刑队。\n'
            '==========\n'
            '三体 (刘慈欣)\n'
            '- 您在位置 #456 的笔记 | 添加于 2026年12月11日星期五 上午9:00:00\n\n'
            '黑暗森林法则\n'
            '==========\n'
            '三体 (刘慈欣)\n'
            '- 您在第 8 页的书签 | 添加于 2026年12月11日星期五 上午9:05:00\n\n'
            '==========\n'
            'Dune (Frank Herbert)\n'
            '- Your Highlight on page 42 | Location 500-510 | Added on Monday, December 1, 2026 10:00:00 AM\n\n'
            'Fear is the mind-killer.\n'
            '==========\n'
        )
        clippings_file = self.root / 'My Clippings.txt'
        clippings_file.write_text(sample, encoding='utf-8-sig')

        entries = parse_clippings(clippings_file)
        self.assertEqual(len(entries), 4)

        first = entries[0]
        self.assertEqual(first['title'], '百年孤独')
        self.assertEqual(first['authors'], '加西亚·马尔克斯 (范晔 译)')
        self.assertEqual(first['kind'], 'highlight')
        self.assertEqual(first['page'], '12')
        self.assertEqual(first['location'], '123-125')
        self.assertIn('2026年12月10日', first['added_at'])

        self.assertEqual(entries[1]['kind'], 'note')
        self.assertEqual(entries[1]['location'], '456')

        self.assertEqual(entries[2]['kind'], 'bookmark')
        self.assertEqual(entries[2]['page'], '8')
        self.assertEqual(entries[2]['content'], '')

        self.assertEqual(entries[3]['kind'], 'highlight')
        self.assertEqual(entries[3]['page'], '42')
        self.assertEqual(entries[3]['location'], '500-510')

    def test_epub_without_metadata_does_not_crash(self) -> None:
        epub = self.root / 'minimal.epub'
        with zipfile.ZipFile(epub, 'w') as zf:
            zf.writestr(
                'META-INF/container.xml',
                '<?xml version="1.0"?><container version="1.0">'
                '<rootfiles><rootfile full-path="content.opf"/></rootfiles></container>',
            )
            zf.writestr(
                'content.opf',
                '<?xml version="1.0"?><package><manifest/></package>',
            )
        meta, cover_data, _ext = _epub_metadata(epub)
        self.assertEqual(meta, {})
        self.assertIsNone(cover_data)

    def test_purge_book_keeps_shared_cover_in_recycle_and_guards_outside_files(self) -> None:
        outside_file = self.root / 'external.epub'
        outside_file.write_bytes(b'external')
        shared_cover = self.library.covers_dir / 'shared.jpg'
        shared_cover.write_bytes(b'jpg')
        book_a = self.library.books_dir / 'a.epub'
        book_a.write_bytes(b'aaa')
        book_b = self.library.books_dir / 'b.epub'
        book_b.write_bytes(b'bbb')

        id_a = self.db.add_local_book({
            'title': 'Book A', 'format': 'epub', 'path': str(book_a),
            'cover_path': str(shared_cover), 'managed': 1,
        })
        id_b = self.db.add_local_book({
            'title': 'Book B', 'format': 'epub', 'path': str(book_b),
            'cover_path': str(shared_cover), 'managed': 1,
        })
        id_ext = self.db.add_local_book({
            'title': 'External', 'format': 'epub', 'path': str(outside_file),
            'cover_path': str(outside_file), 'managed': 1,
        })

        # Soft-delete both A and B, then purge A: shared_cover must remain for B in recycle bin
        self.library.delete_book(id_a)
        self.library.delete_book(id_b)
        self.library.purge_book(id_a)
        self.assertFalse(book_a.exists())
        self.assertTrue(shared_cover.exists())

        # Now purge B: shared_cover has no remaining references and should be removed
        self.library.purge_book(id_b)
        self.assertFalse(shared_cover.exists())

        # External file outside managed dirs must NOT be deleted even if managed=1
        self.library.purge_book(id_ext)
        self.assertTrue(outside_file.exists())

    def test_save_cover_image_handles_palette_transparency(self) -> None:
        img = Image.new('RGBA', (20, 20), (0, 0, 0, 0))
        pal = img.convert('P')
        src = self.root / 'pal.png'
        pal.save(src, transparency=0)
        saved = self.library.save_cover_image(src)
        self.assertTrue(Path(saved).is_file())

    def test_calibre_metadata_special_path_unknown_author_and_traversal(self) -> None:
        lib_dir = self.root / 'C# Books %20'
        (lib_dir / 'Author' / 'Book1').mkdir(parents=True)
        cover_ok = lib_dir / 'Author' / 'Book1' / 'cover.jpg'
        cover_ok.write_bytes(b'cover')
        outside_cover = self.root / 'cover.jpg'
        outside_cover.write_bytes(b'secret')

        conn = sqlite3.connect(lib_dir / 'metadata.db')
        conn.executescript('''
            CREATE TABLE books (id INTEGER PRIMARY KEY, title TEXT, path TEXT);
            CREATE TABLE authors (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE books_authors_link (book INTEGER, author INTEGER);
            CREATE TABLE series (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE books_series_link (book INTEGER, series INTEGER);
            CREATE TABLE publishers (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE books_publishers_link (book INTEGER, publisher INTEGER);
            CREATE TABLE comments (book INTEGER, text TEXT);
            CREATE TABLE tags (id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE books_tags_link (book INTEGER, tag INTEGER);
            INSERT INTO books VALUES (1, '百年孤独', 'Author/Book1');
            INSERT INTO books VALUES (2, '越界测试', '..');
            INSERT INTO authors VALUES (1, '加西亚·马尔克斯');
            INSERT INTO books_authors_link VALUES (1, 1);
            INSERT INTO comments VALUES (1, '<p>Tom &amp; Jerry</p>');
        ''')
        conn.commit()
        conn.close()

        entries = read_calibre_books(lib_dir)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]['description'], 'Tom & Jerry')
        self.assertEqual(entries[0]['cover_path'], str(cover_ok.resolve()))
        self.assertEqual(entries[1]['cover_path'], '')

        book_id = self.db.add_local_book({
            'title': '百年孤独', 'authors': '未知作者', 'format': 'txt', 'path': '/tmp/x.txt',
        })
        books = self.db.list_local_books()
        matches = find_local_matches(books, entries)
        self.assertIn(0, matches)
        self.assertEqual([int(b['id']) for b in matches[0]], [book_id])

    def test_safe_file_name_and_transfer_path_guard(self) -> None:
        self.assertEqual(safe_file_name('Test', '', suffix='_1'), 'Test_1')
        self.assertFalse(_safe_identifier('isbn:12345'))
        self.assertTrue(_safe_identifier('B00ABC_123-X'))

        dev_root = self.root / 'Kindle'
        (dev_root / 'documents').mkdir(parents=True)
        src = self.root / 'book.mobi'
        src.write_bytes(b'hello kindle')
        device = KindleDeviceInfo(name='Kindle', root=str(dev_root))

        with self.assertRaises(TransferError):
            copy_to_device(device, src, '../escape.mobi')

        dest = copy_to_device(device, src, 'book_1.mobi')
        self.assertTrue(dest.is_file())
        self.assertEqual(dest.read_bytes(), b'hello kindle')

    def test_device_books_prunes_sdr_and_ignores_empty_title_key(self) -> None:
        dev_root = self.root / 'KindleDev'
        (dev_root / 'documents' / 'Sample.sdr').mkdir(parents=True)
        (dev_root / 'documents' / 'Sample.sdr' / 'inside.txt').write_text('ignore', encoding='utf-8')
        (dev_root / 'documents' / 'RealBook.azw3').write_bytes(b'book')
        device = KindleDeviceInfo(name='Kindle', root=str(dev_root))

        scanned = scan_device_books(device)
        self.assertEqual([b.name for b in scanned], ['RealBook.azw3'])

        # Empty title_key on device must not falsely match empty title_key locally
        device_books = [DeviceBook(name='---.txt', title='---', format='txt', size=1, relative_path='---.txt')]
        local_group = [{'id': 9, 'title': '...', 'format': 'epub', 'optimized_path': ''}]
        missing = find_missing_groups([local_group], device_books)
        self.assertEqual(len(missing), 1)

    def test_preview_epub_skips_nested_p_in_blockquote(self) -> None:
        epub = self.root / 'quote.epub'
        with zipfile.ZipFile(epub, 'w') as zf:
            zf.writestr(
                'OEBPS/ch1.xhtml',
                '<html><body><blockquote><p>引用内容</p></blockquote>'
                '<ul><li><p>列表项</p></li></ul><p>正文段落</p></body></html>',
            )
        html_body = _epub_body(epub, max_chars=2000)
        self.assertEqual(html_body.count('引用内容'), 1)
        self.assertEqual(html_body.count('列表项'), 1)
        self.assertEqual(html_body.count('正文段落'), 1)

    def test_cloud_sync_local_only_isolation_and_restore(self) -> None:
        before = state_id(self.db.path)
        self.db.add_local_book({
            'title': 'Local Only', 'format': 'epub', 'path': '/tmp/local.epub',
        })
        self.db.import_kindle_clippings([{
            'fingerprint': 'fp1', 'title': 'Local Only', 'kind': 'highlight', 'content': 'note',
        }])
        for key in ('kindle_auto_optimize_import', 'kindle_auto_send_missing', 'kindle_preset'):
            self.assertIn(key, LOCAL_SETTING_KEYS)
            self.assertIn(key, PRESERVE_ON_RESTORE)
            self.db.set_setting(key, '1')
        after = state_id(self.db.path)
        self.assertEqual(before, after)

        # Simulate cloud restore overwriting main DB with empty local_only tables
        backup = self.root / 'backup.db'
        backup.write_bytes(self.db.path.read_bytes())
        with self.db._connect() as conn:
            for table in LOCAL_ONLY_TABLES:
                conn.execute(f'DELETE FROM "{table}"')
        self.assertEqual(len(self.db.list_local_books()), 0)

        _restore_local_only_tables(self.db, backup)
        self.assertEqual(len(self.db.list_local_books()), 1)
        self.assertEqual(self.db.count_kindle_clippings_for_title('Local Only'), 1)

    def _book_with_notes(self):
        book_id = self.db.add_local_book({
            'title': 'Book Notes', 'authors': 'Author', 'format': 'epub',
            'path': '/tmp/book-notes.epub',
        })
        self.db.import_book_annotations([
            {
                'local_book_id': book_id, 'source_id': 'source-1',
                'asset_id': 'asset', 'title': 'Book Notes', 'authors': 'Author',
                'kind': 'highlight', 'selected_text': 'same', 'note': '',
                'created_at': '2026-12-13 10:00:00',
                'modified_at': '2026-12-13 10:00:00', 'fingerprint': 'fp-a',
            },
            {
                'local_book_id': book_id, 'source_id': 'source-2',
                'asset_id': 'asset', 'title': 'Book Notes', 'authors': 'Author',
                'kind': 'highlight', 'selected_text': 'same', 'note': '',
                'created_at': '2026-12-13 11:00:00',
                'modified_at': '2026-12-13 11:00:00', 'fingerprint': 'fp-b',
            },
        ])
        self.db.import_kindle_clippings([
            {
                'fingerprint': 'kindle-same', 'title': 'Book Notes',
                'authors': 'Author', 'kind': 'highlight', 'content': 'same',
                'added_at': '2026-12-13 12:00:00',
            },
            {
                'fingerprint': 'kindle-only', 'title': 'Book Notes',
                'authors': 'Author', 'kind': 'highlight', 'content': 'kindle-only',
                'added_at': '2026-12-13 13:00:00',
            },
        ])
        return book_id

    def test_book_notes_cross_source_dedupe_keeps_same_source_duplicates(self) -> None:
        book_id = self._book_with_notes()
        items = load_book_notes(self.db, book_id, 'Book Notes')
        self.assertEqual(len(items), 3)
        self.assertEqual(sum(1 for item in items if item['source_key'] == 'apple'), 2)
        self.assertEqual(sum(1 for item in items if item['source_key'] == 'kindle'), 1)

    def test_note_sync_conflict_and_local_resolution(self) -> None:
        book_id = self._book_with_notes()
        result = merge_into_db(self.db, [{
            'source': 'apple_books', 'source_id': 'source-1',
            'asset_id': 'asset', 'title': 'Book Notes', 'authors': 'Author',
            'kind': 'highlight', 'selected_text': 'remote', 'note': '',
            'created_at': '2026-12-13 10:00:00',
            'modified_at': '2026-12-13 14:00:00', 'fingerprint': 'fp-a',
        }])
        self.assertEqual(result['skipped'], 1)
        self.assertEqual(self.db.count_book_annotation_conflicts(), 1)
        before_resolve = self.db.list_book_annotations(local_book_id=book_id)
        self.assertTrue(any(row['selected_text'] == 'same' for row in before_resolve))
        conflict = self.db.list_book_annotation_conflicts()[0]
        self.assertTrue(self.db.resolve_book_annotation_conflict(
            int(conflict['id']), keep_local=True,
        ))
        rows = self.db.list_book_annotations(local_book_id=book_id)
        self.assertTrue(any(row['selected_text'] == 'same' for row in rows))
        self.assertEqual(self.db.count_book_annotation_conflicts(), 0)

    def test_apple_books_path_is_local_only(self) -> None:
        for key in ('apple_annotations_path', 'apple_library_path'):
            self.assertIn(key, LOCAL_SETTING_KEYS)
            self.assertIn(key, PRESERVE_ON_RESTORE)

    def test_reimport_preserves_local_edit_and_records_conflict(self) -> None:
        book_id = self._book_with_notes()
        row = next(
            item for item in self.db.list_book_annotations(local_book_id=book_id)
            if item['source_id'] == 'source-1'
        )
        self.db.update_book_annotation(int(row['id']), '本地编辑', '本地笔记')
        result = self.db.import_book_annotations([{
            'local_book_id': book_id, 'source_id': 'source-1',
            'asset_id': 'asset', 'title': 'Book Notes', 'authors': 'Author',
            'kind': 'highlight', 'selected_text': 'apple 新内容', 'note': '',
            'created_at': '2026-12-13 10:00:00',
            'modified_at': '2026-12-13 14:00:00', 'fingerprint': 'fp-a',
        }], preserve_existing=True, make_conflicts=True)
        self.assertEqual(result['skipped'], 1)
        row = next(
            item for item in self.db.list_book_annotations(local_book_id=book_id)
            if item['source_id'] == 'source-1'
        )
        self.assertEqual((row['selected_text'], row['note']), ('本地编辑', '本地笔记'))
        self.assertEqual(self.db.count_book_annotation_conflicts(), 1)
        conflict = self.db.list_book_annotation_conflicts()[0]
        self.assertTrue(self.db.resolve_book_annotation_conflict(
            int(conflict['id']), keep_local=False,
        ))
        row = next(
            item for item in self.db.list_book_annotations(local_book_id=book_id)
            if item['source_id'] == 'source-1'
        )
        self.assertEqual(row['selected_text'], 'apple 新内容')

    def test_prune_resolved_conflict_rows(self) -> None:
        self._book_with_notes()
        merge_into_db(self.db, [{
            'source': 'apple_books', 'source_id': 'source-1',
            'asset_id': 'asset', 'title': 'Book Notes', 'authors': 'Author',
            'kind': 'highlight', 'selected_text': 'remote', 'note': '',
            'created_at': '2026-12-13 10:00:00',
            'modified_at': '2026-12-13 14:00:00', 'fingerprint': 'fp-a',
        }])
        conflict = self.db.list_book_annotation_conflicts()[0]
        self.assertTrue(self.db.resolve_book_annotation_conflict(
            int(conflict['id']), keep_local=True,
        ))
        with self.db._connect() as conn:
            conn.execute(
                "UPDATE book_annotation_conflicts SET resolved_at='2000-01-01 00:00:00'"
                ' WHERE id=?', (int(conflict['id']),),
            )
        self.assertEqual(self.db.prune_resolved_book_annotation_conflicts(days=30), 1)

    def test_kindle_title_lookup_does_not_match_content_or_similar_titles(self) -> None:
        self.db.import_kindle_clippings([
            {'fingerprint': 'fp-a', 'title': 'Book A', 'kind': 'highlight',
             'location': '1-2', 'content': 'mentions Book B in passing'},
            {'fingerprint': 'fp-b', 'title': 'Book B', 'kind': 'highlight',
             'location': '3-4', 'content': 'real note'},
            {'fingerprint': 'fp-c', 'title': '三体Ⅱ·黑暗森林', 'kind': 'highlight',
             'location': '5-6', 'content': 'sequel note'},
        ])
        items = load_book_notes(self.db, 0, 'Book B')
        self.assertEqual([item['text'] for item in items], ['real note'])
        self.assertEqual(load_book_notes(self.db, 0, '三体'), [])

    def test_annotation_empty_asset_group_does_not_include_other_assets(self) -> None:
        book_id = self.db.add_local_book({
            'title': 'No Asset', 'authors': '', 'format': 'epub',
            'path': '/tmp/no-asset.epub',
        })
        self.db.import_book_annotations([
            {'local_book_id': book_id, 'source_id': 'no-asset',
             'asset_id': '', 'title': 'No Asset', 'selected_text': 'a', 'note': ''},
            {'local_book_id': book_id, 'source_id': 'with-asset',
             'asset_id': 'A1', 'title': 'With Asset', 'selected_text': 'b', 'note': ''},
        ])
        empty_rows = self.db.list_book_annotations(asset_id='', empty_asset=True)
        self.assertEqual({row['source_id'] for row in empty_rows}, {'no-asset'})
        assets = self.db.list_annotation_assets()
        self.assertEqual({row['asset_id'] for row in assets}, {'', 'A1'})

    def test_kindle_reimport_after_edit_keeps_single_row(self) -> None:
        original = {
            'fingerprint': 'fp-edit', 'title': 'Dune', 'authors': 'Frank Herbert',
            'kind': 'highlight', 'page': '', 'location': '100-101',
            'added_at': '2026-12-13', 'content': 'original text',
        }
        self.db.import_kindle_clippings([original])
        row = self.db.list_kindle_clippings_for_title('Dune')[0]
        self.db.update_kindle_clipping(int(row['id']), 'edited text')
        result = self.db.import_kindle_clippings([original])
        self.assertEqual(result['added'], 0)
        self.assertEqual(result['skipped'], 1)
        rows = self.db.list_kindle_clippings_for_title('Dune')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['content'], 'edited text')

    def test_restore_keeps_local_notes_without_self_conflict(self) -> None:
        self._book_with_notes()
        folder = self.root / '书影记录'
        folder.mkdir()
        self.db.set_setting('cloud_sync_dir', str(folder))
        self.assertFalse(create_snapshot(self.db, kind='manual').get('skipped'))
        note = next(
            row for row in self.db.list_book_annotations(limit=1000)
            if row['source_id'] == 'source-1'
        )
        self.db.update_book_annotation(int(note['id']), '本地新编辑', '')
        notes_dir = folder / 'notes'
        notes_dir.mkdir(exist_ok=True)
        (notes_dir / 'book_notes_other.json').write_text(json.dumps({
            'version': 1,
            'notes': [{
                'source': 'apple_books', 'source_id': 'remote-1',
                'asset_id': 'asset', 'title': 'Book Notes',
                'selected_text': 'remote note', 'note': '',
            }],
        }, ensure_ascii=False), encoding='utf-8')

        restored = restore_snapshot(self.db)

        self.assertEqual(self.db.count_book_annotation_conflicts(), 0)
        rows = self.db.list_book_annotations(limit=1000)
        local = next(row for row in rows if row['source_id'] == 'source-1')
        self.assertEqual(local['selected_text'], '本地新编辑')
        self.assertTrue(any(row['source_id'] == 'remote-1' for row in rows))
        self.assertGreaterEqual(int(restored.get('notes') or 0), 1)


    def test_resolve_conflict_keep_both_keeps_local_copy(self) -> None:
        book_id = self._book_with_notes()
        merge_into_db(self.db, [{
            'source': 'apple_books', 'source_id': 'source-1',
            'asset_id': 'asset', 'title': 'Book Notes', 'authors': 'Author',
            'kind': 'highlight', 'selected_text': 'remote', 'note': '',
            'created_at': '2026-12-13 10:00:00',
            'modified_at': '2026-12-13 14:00:00', 'fingerprint': 'fp-a',
        }])
        conflict = self.db.list_book_annotation_conflicts()[0]
        self.assertTrue(self.db.resolve_book_annotation_conflict(
            int(conflict['id']), keep_local=False, keep_both=True,
        ))
        rows = self.db.list_book_annotations(local_book_id=book_id)
        main = next(row for row in rows if row['source_id'] == 'source-1')
        self.assertEqual(main['selected_text'], 'remote')
        copies = [row for row in rows if '#conflict-' in row['source_id']]
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0]['selected_text'], 'same')


    def test_resolved_conflict_does_not_reappear_on_next_import(self) -> None:
        book_id = self._book_with_notes()
        remote = {
            'source': 'apple_books', 'source_id': 'source-1',
            'asset_id': 'asset', 'title': 'Book Notes', 'authors': 'Author',
            'kind': 'highlight', 'selected_text': 'remote', 'note': '',
            'created_at': '2026-12-13 10:00:00',
            'modified_at': '2026-12-13 14:00:00', 'fingerprint': 'fp-a',
        }
        merge_into_db(self.db, [remote])
        conflict = self.db.list_book_annotation_conflicts()[0]
        self.assertTrue(self.db.resolve_book_annotation_conflict(
            int(conflict['id']), keep_local=True,
        ))
        merge_into_db(self.db, [remote])
        self.assertEqual(self.db.count_book_annotation_conflicts(), 0)
        rows = self.db.list_book_annotations(local_book_id=book_id)
        main = next(row for row in rows if row['source_id'] == 'source-1')
        self.assertEqual(main['selected_text'], 'same')


    def test_apple_reimport_after_keep_local_does_not_recreate_conflict(self) -> None:
        book_id = self._book_with_notes()
        row = next(
            item for item in self.db.list_book_annotations(local_book_id=book_id)
            if item['source_id'] == 'source-1'
        )
        self.db.update_book_annotation(int(row['id']), '本地编辑', '')
        entry = {
            'local_book_id': book_id, 'source_id': 'source-1',
            'asset_id': 'asset', 'title': 'Book Notes', 'authors': 'Author',
            'kind': 'highlight', 'selected_text': 'apple 新内容', 'note': '',
            'created_at': '2026-12-13 10:00:00',
            'modified_at': '2026-12-13 14:00:00', 'fingerprint': 'fp-a',
        }
        self.db.import_book_annotations(
            [entry], preserve_existing=True, make_conflicts=True,
        )
        conflict = self.db.list_book_annotation_conflicts()[0]
        self.assertTrue(self.db.resolve_book_annotation_conflict(
            int(conflict['id']), keep_local=True,
        ))
        self.db.import_book_annotations(
            [entry], preserve_existing=True, make_conflicts=True,
        )
        self.assertEqual(self.db.count_book_annotation_conflicts(), 0)
        rows = self.db.list_book_annotations(local_book_id=book_id)
        main = next(item for item in rows if item['source_id'] == 'source-1')
        self.assertEqual(main['selected_text'], '本地编辑')


    def test_backup_with_foreign_latest_snapshot_only_exports_notes(self) -> None:
        self._book_with_notes()
        folder = self.root / '书影记录'
        folder.mkdir()
        self.db.set_setting('cloud_sync_dir', str(folder))
        tag = '0000' if _device_tag() != '0000' else '1111'
        name = f'douban_trace_20261213_120000_{tag}_auto.db'
        foreign = folder / name
        foreign.write_bytes(self.db.path.read_bytes())
        manifest = {
            'snapshot': name, 'tag': tag, 'kind': 'auto',
            'created_at': '2026-12-13 12:00:00',
            'counts': {'records': 0},
        }
        (folder / 'latest.json').write_text(
            json.dumps(manifest, ensure_ascii=False), encoding='utf-8',
        )
        self.db.set_setting('cloud_sync_last_state', state_id(self.db.path))

        result = create_snapshot(self.db, kind='manual')

        self.assertTrue(result.get('skipped'))
        self.assertTrue(result.get('notes_changed'))
        self.assertEqual(len(list(folder.glob('douban_trace_*.db'))), 1)
        self.assertEqual(json.loads((folder / 'latest.json').read_text(
            encoding='utf-8')), manifest)
        notes_file = folder / 'notes' / f'book_notes_{_device_tag()}.json'
        self.assertTrue(notes_file.is_file())

    def test_backup_creates_snapshot_for_own_latest_when_notes_change(self) -> None:
        book_id = self._book_with_notes()
        folder = self.root / '书影记录'
        folder.mkdir()
        self.db.set_setting('cloud_sync_dir', str(folder))
        first = create_snapshot(self.db, kind='manual')
        self.assertFalse(first.get('skipped'))
        note = next(
            row for row in self.db.list_book_annotations(local_book_id=book_id)
            if row['source_id'] == 'source-1'
        )
        self.db.update_book_annotation(int(note['id']), '只改笔记', '')
        second = create_snapshot(self.db, kind='manual')
        self.assertFalse(second.get('skipped'))
        self.assertNotEqual(second.get('snapshot'), first.get('snapshot'))


    def test_ensure_asin_fills_empty_exth_record_stably(self) -> None:
        path = self.root / 'book.azw3'
        record = (113).to_bytes(4, 'big') + (18).to_bytes(4, 'big') + b'\x00' * 10
        header = (
            b'EXTH' + (12 + len(record)).to_bytes(4, 'big')
            + (1).to_bytes(4, 'big') + record
        )
        path.write_bytes(b'PADDING' * 100 + header)
        self.assertEqual(read_identifiers(path)[0], '')
        first = ensure_asin(path)
        self.assertEqual(len(first), 10)
        self.assertTrue(first.startswith('B0'))
        self.assertEqual(read_identifiers(path)[0], first)
        self.assertEqual(ensure_asin(path), first)
        self.assertEqual(read_identifiers(path)[0], first)


    def test_apple_books_import_and_schema_variant(self) -> None:
        lib = self.root / 'BKLibrary.sqlite'
        conn = sqlite3.connect(lib)
        conn.execute(
            'CREATE TABLE ZBKLIBRARYASSET (ZASSETID TEXT, ZTITLE TEXT, ZAUTHOR TEXT,'
            ' ZPATH TEXT, ZREADINGPROGRESS REAL, ZISFINISHED INT)'
        )
        conn.execute(
            "INSERT INTO ZBKLIBRARYASSET VALUES ('A1', '测试书', '作者', '/x.epub', 0.5, 1)"
        )
        conn.commit()
        conn.close()
        ann = self.root / 'AEAnnotation.sqlite'
        conn = sqlite3.connect(ann)
        conn.execute(
            'CREATE TABLE ZAEANNOTATION (ZANNOTATIONUUID TEXT, ZANNOTATIONASSETID TEXT,'
            ' ZANNOTATIONTYPE INT, ZANNOTATIONSELECTEDTEXT TEXT, ZANNOTATIONNOTE TEXT,'
            ' ZANNOTATIONLOCATION TEXT, ZANNOTATIONCREATIONDATE REAL,'
            ' ZANNOTATIONMODIFICATIONDATE REAL, ZANNOTATIONDELETED INT)'
        )
        conn.executemany(
            'INSERT INTO ZAEANNOTATION VALUES (?,?,?,?,?,?,?,?,?)',
            [
                ('u1', 'A1', 2, '划线内容', '', 'loc1', 788000000.0, 788000001.0, 0),
                ('u2', 'A1', 2, '', '我的笔记', 'loc2', 788000100.0, 788000100.0, 0),
                ('u3', 'A1', 2, '已删除', '', 'loc3', 788000200.0, 788000200.0, 1),
            ],
        )
        conn.commit()
        conn.close()
        book_id = self.db.add_local_book({
            'title': '测试书', 'authors': '作者', 'format': 'epub',
            'path': '/x.epub',
        })
        result = import_annotations(self.db, ann, lib)
        self.assertEqual(result['total'], 2)
        self.assertEqual(result['added'], 2)
        rows = self.db.list_book_annotations(local_book_id=book_id)
        self.assertEqual({row['source_id'] for row in rows}, {'u1', 'u2'})
        self.assertEqual(
            {row['source_id']: row['kind'] for row in rows},
            {'u1': 'highlight', 'u2': 'note'},
        )

        variant = self.root / 'AEAnnotation2.sqlite'
        conn = sqlite3.connect(variant)
        conn.execute(
            'CREATE TABLE ZAEANNOTATION (ZANNOTATIONTYPE INT,'
            ' ZANNOTATIONSELECTEDTEXT TEXT, ZANNOTATIONNOTE TEXT,'
            ' ZANNOTATIONCREATIONDATE REAL)'
        )
        conn.execute("INSERT INTO ZAEANNOTATION VALUES (2, '变体划线', '', 788000300.0)")
        conn.commit()
        conn.close()
        entries = read_annotations(variant, lib)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['selected_text'], '变体划线')
        self.assertEqual(entries[0]['asset_id'], '')
        self.assertEqual(entries[0]['source_id'], entries[0]['fingerprint'])


    def test_restore_keeps_own_notes_after_db_loss(self) -> None:
        self._book_with_notes()
        folder = self.root / '书影记录'
        folder.mkdir()
        self.db.set_setting('cloud_sync_dir', str(folder))
        self.assertFalse(create_snapshot(self.db, kind='manual').get('skipped'))

        # 模拟重装/换库：新数据库 + 同一同步目录（同设备标记）
        fresh = Database(self.root / 'fresh.db')
        fresh.set_setting('cloud_sync_dir', str(folder))
        restore_snapshot(fresh)

        rows = fresh.list_book_annotations(limit=100)
        self.assertIn('source-1', {row['source_id'] for row in rows})
        self.assertIn('source-2', {row['source_id'] for row in rows})
        self.assertEqual(fresh.count_kindle_clippings_for_title('Book Notes'), 2)
        tags = {json.loads(path.read_text(encoding='utf-8')).get('device', {}).get('tag')
                for path in (folder / 'notes').glob('book_notes_*.json')}
        self.assertTrue(tags)


    def test_export_recovers_own_notes_file_into_empty_db(self) -> None:
        self._book_with_notes()
        folder = self.root / '书影记录'
        folder.mkdir()
        self.db.set_setting('cloud_sync_dir', str(folder))
        export_local_notes(self.db, folder)

        fresh = Database(self.root / 'reinstalled.db')
        fresh.set_setting('cloud_sync_dir', str(folder))
        result = export_local_notes(fresh, folder)

        self.assertGreater(result['count'], 0)
        rows = fresh.list_book_annotations(limit=100)
        self.assertIn('source-1', {row['source_id'] for row in rows})
        self.assertGreaterEqual(
            fresh.count_kindle_clippings_for_title('Book Notes'), 1,
        )


    def test_export_does_not_resurrect_deleted_kindle_clipping(self) -> None:
        self._book_with_notes()
        folder = self.root / '书影记录'
        folder.mkdir()
        self.db.set_setting('cloud_sync_dir', str(folder))
        export_local_notes(self.db, folder)
        row = next(
            item for item in self.db.list_kindle_clippings(limit=100)
            if item['fingerprint'] == 'kindle-only'
        )
        self.db.delete_kindle_clipping(int(row['id']))
        export_local_notes(self.db, folder)
        remaining = {
            item['fingerprint'] for item in self.db.list_kindle_clippings(limit=100)
        }
        self.assertNotIn('kindle-only', remaining)
        self.assertIn('kindle-same', remaining)


    def test_restore_does_not_resurrect_deleted_kindle_clipping(self) -> None:
        self._book_with_notes()
        folder = self.root / '书影记录'
        folder.mkdir()
        self.db.set_setting('cloud_sync_dir', str(folder))
        create_snapshot(self.db, kind='manual')
        row = next(
            item for item in self.db.list_kindle_clippings(limit=100)
            if item['fingerprint'] == 'kindle-only'
        )
        self.db.delete_kindle_clipping(int(row['id']))
        restore_snapshot(self.db)
        remaining = {
            item['fingerprint'] for item in self.db.list_kindle_clippings(limit=100)
        }
        self.assertNotIn('kindle-only', remaining)
        self.assertIn('kindle-same', remaining)


    def test_snapshot_counts_include_recovered_notes(self) -> None:
        self._book_with_notes()
        folder = self.root / '书影记录'
        folder.mkdir()
        self.db.set_setting('cloud_sync_dir', str(folder))
        export_local_notes(self.db, folder)

        fresh = Database(self.root / 'counts.db')
        fresh.set_setting('cloud_sync_dir', str(folder))
        result = create_snapshot(fresh, kind='manual')
        self.assertGreater(result.get('notes', 0), 0)
        manifest = load_manifest(folder)
        self.assertEqual(
            manifest['counts']['book_annotations'], result['notes'],
        )


    def test_sidecar_notes_count_reads_tail_and_head(self) -> None:
        padding = b'A' * (100 * 1024)
        tail = self.root / 'tail.ios.json'
        tail.write_bytes(b'{"coverData":"' + padding + b'","bookAnnotations": 12}')
        self.assertEqual(_sidecar_notes_count(tail), 12)
        head = self.root / 'head.ios.json'
        head.write_bytes(b'{"bookAnnotations": 7,"coverData":"' + padding + b'"}')
        self.assertEqual(_sidecar_notes_count(head), 7)
        missing = self.root / 'none.ios.json'
        missing.write_text('{"records": []}', encoding='utf-8')
        self.assertIsNone(_sidecar_notes_count(missing))

    def test_local_book_groups_crud_reorder_and_clear(self) -> None:
        self.assertIn('local_book_groups', LOCAL_ONLY_TABLES)
        g1 = self.db.create_local_book_group('科幻')
        g2 = self.db.create_local_book_group('历史')
        self.assertEqual([g['name'] for g in self.db.list_local_book_groups()], ['科幻', '历史'])

        self.db.rename_local_book_group(g1, '经典科幻')
        self.assertTrue(self.db.swap_local_book_group_order(g2, -1))
        self.assertEqual([g['name'] for g in self.db.list_local_book_groups()], ['历史', '经典科幻'])

        b1 = self.db.add_local_book({'title': 'Book 1', 'format': 'epub', 'path': '/tmp/b1.epub'})
        b2 = self.db.add_local_book({'title': 'Book 2', 'format': 'epub', 'path': '/tmp/b2.epub'})
        b3 = self.db.add_local_book({'title': 'Book 3', 'format': 'epub', 'path': '/tmp/b3.epub'})

        self.db.move_local_books_to_group([b1, b2], g1)
        self.assertEqual(
            {int(b['id']) for b in self.db.list_local_books(group_id=g1)}, {b1, b2},
        )
        self.assertEqual(
            {int(b['id']) for b in self.db.list_local_books(group_id=0)}, {b3},
        )

        # 自定义排序
        self.db.reorder_local_books([b2, b1, b3])
        self.assertEqual(
            [int(b['id']) for b in self.db.list_local_books()], [b2, b1, b3],
        )

        # 删除分组后书籍回到未分组 (group_id=0)
        self.db.delete_local_book_group(g1)
        self.assertEqual(
            {int(b['id']) for b in self.db.list_local_books(group_id=0)}, {b1, b2, b3},
        )

        # 一键清空走软删除，可在回收站恢复
        removed = self.db.clear_local_books()
        self.assertEqual(removed, 3)
        self.assertEqual(len(self.db.list_local_books()), 0)
        self.assertEqual(len(self.db.list_deleted_local_books()), 3)

    def test_folder_import_and_scan_auto_create_group(self) -> None:
        folder = self.root / '我的书架'
        folder.mkdir()
        (folder / 'alpha.txt').write_text('hello alpha', encoding='utf-8')
        (folder / 'beta.txt').write_text('hello beta', encoding='utf-8')

        summary = self.library.import_paths([folder])
        gid = summary.get('group_id', 0)
        self.assertGreater(gid, 0)
        groups = {int(g['id']): g['name'] for g in self.db.list_local_book_groups()}
        self.assertEqual(groups[gid], '我的书架')
        in_group = self.db.list_local_books(group_id=gid)
        self.assertEqual(len(in_group), 2)

        scan_dir = self.root / '扫描目录'
        scan_dir.mkdir()
        (scan_dir / 'gamma.txt').write_text('hello gamma', encoding='utf-8')
        scan_summary = self.library.scan_directory(scan_dir)
        scan_gid = scan_summary.get('group_id', 0)
        self.assertGreater(scan_gid, 0)
        groups = {int(g['id']): g['name'] for g in self.db.list_local_book_groups()}
        self.assertEqual(groups[scan_gid], '扫描目录')
        self.assertEqual(len(self.db.list_local_books(group_id=scan_gid)), 1)

        # 空文件夹不应创建空分组
        empty_dir = self.root / '空文件夹'
        empty_dir.mkdir()
        empty_summary = self.library.import_paths([empty_dir])
        self.assertEqual(empty_summary.get('group_id', 0), 0)
        self.assertNotIn('空文件夹', {g['name'] for g in self.db.list_local_book_groups()})

        # 重复导入已存在文件不应将原书从原分组挪走
        dup_dir = self.root / '重复目录'
        dup_dir.mkdir()
        (dup_dir / 'alpha.txt').write_text('hello alpha', encoding='utf-8')
        dup_summary = self.library.import_paths([dup_dir])
        dup_gid = dup_summary.get('group_id', 0)
        self.assertEqual(len(self.db.list_local_books(group_id=dup_gid)), 0)
        self.assertEqual(len(self.db.list_local_books(group_id=gid)), 2)

    def test_count_notes_by_title_matches_single_lookup(self) -> None:
        self._book_with_notes()
        self.db.import_kindle_clippings([
            {'fingerprint': 'fp-seq', 'title': '三体Ⅱ·黑暗森林', 'kind': 'highlight', 'content': 'sequel note'},
            {'fingerprint': 'fp-ed', 'title': '货币金融学', 'kind': 'highlight', 'content': 'edition note'},
        ])
        titles = ['Book Notes', '三体', '三体Ⅱ·黑暗森林', '货币金融学（第十三版）', 'No Notes']
        bulk = count_notes_by_title(self.db, titles)
        for title in titles:
            self.assertEqual(bulk[title], count_book_notes(self.db, title=title), title)
        self.assertEqual(bulk['货币金融学（第十三版）'], 1)
        self.assertEqual(len(load_book_notes(self.db, title='货币金融学（第十三版）')), 1)

    @staticmethod
    def _build_fake_mobi_record(text_len: int, mobi_version: int,
                                exth_entries: list[tuple[int, bytes]]) -> bytes:
        palmdoc = struct.pack('>HHIHH', 2, 0, text_len, 1, 4096) + b'\x00' * 4
        mobi_hdr_len = 232
        mobi_header = bytearray(mobi_hdr_len)
        mobi_header[0:4] = b'MOBI'
        struct.pack_into('>IIIII', mobi_header, 4, mobi_hdr_len, 2, 65001, 1, mobi_version)
        struct.pack_into('>I', mobi_header, 112, 0x40 if exth_entries else 0)
        exth_body = b''.join(
            struct.pack('>II', rec_type, 8 + len(val)) + val
            for rec_type, val in exth_entries
        )
        exth = b''
        if exth_entries:
            exth = b'EXTH' + struct.pack('>II', 12 + len(exth_body), len(exth_entries)) + exth_body
        return palmdoc + bytes(mobi_header) + exth

    @staticmethod
    def _build_fake_pdb(pdb_name: str, records: list[bytes]) -> bytes:
        name_bytes = pdb_name.encode('utf-8')[:31]
        header = bytearray(78)
        header[:len(name_bytes)] = name_bytes
        struct.pack_into('>H', header, 76, len(records))
        data_offset = 78 + len(records) * 8
        table = bytearray()
        cursor = data_offset
        for idx, rec in enumerate(records):
            table += struct.pack('>I', cursor) + struct.pack('>I', idx)
            cursor += len(rec)
        return bytes(header) + bytes(table) + b''.join(records)

    def test_apnx_generation_kf8_mobi7_dual_and_copy_to_device(self) -> None:
        # 1. Pure KF8 (AZW3) via copy_to_device + linked Douban page count
        kf8_rec = self._build_fake_mobi_record(
            text_len=18400, mobi_version=8,
            exth_entries=[(113, b'B0TESTKF81'), (501, b'EBOK')],
        )
        azw3_src = self.root / 'sample.azw3'
        azw3_src.write_bytes(self._build_fake_pdb('Bai_Nian_Gu_Du', [kf8_rec, b'BODY']))

        dev_root = self.root / 'KindleApnx'
        (dev_root / 'documents').mkdir(parents=True)
        device = KindleDeviceInfo(name='Kindle', root=str(dev_root))

        dest = copy_to_device(device, azw3_src, '百年孤独_1.azw3', page_count=10)
        apnx_file = apnx_path_for(dest)
        self.assertEqual(apnx_file, dest.parent / '百年孤独_1.sdr' / '百年孤独_1.apnx')
        self.assertTrue(apnx_file.is_file())

        raw = apnx_file.read_bytes()
        v1, v2, hdr_len, ch_len = struct.unpack('>HHII', raw[:12])
        self.assertEqual((v1, v2), (1, 1))
        self.assertEqual(hdr_len, 12 + ch_len)
        ch = json.loads(raw[12:12 + ch_len].decode('utf-8'))
        self.assertEqual(ch['asin'], 'B0TESTKF81')
        self.assertEqual(ch['cdeType'], 'EBOK')
        self.assertEqual(ch['format'], 'MOBI_8')
        self.assertEqual(ch['acr'], 'Bai_Nian_Gu_Du')
        n_ph, ph_len, n_pages, bits = struct.unpack('>HHHH', raw[hdr_len:hdr_len + 8])
        self.assertEqual((n_ph, n_pages, bits), (1, 10, 32))
        ph = json.loads(raw[hdr_len + 8:hdr_len + 8 + ph_len].decode('utf-8'))
        self.assertEqual(ph, {'asin': 'B0TESTKF81', 'pageMap': '(1,a,1)'})
        offsets = struct.unpack(f'>{n_pages}I', raw[hdr_len + 8 + ph_len:])
        self.assertEqual(offsets, tuple(i * 1840 for i in range(10)))

        # 2. Pure MOBI_7 omits format/acr and uses default 2300 bytes/page
        mobi_rec = self._build_fake_mobi_record(
            text_len=7000, mobi_version=6,
            exth_entries=[(113, b'B0TESTMOBI'), (501, b'EBOK')],
        )
        mobi_path = self.root / 'legacy.mobi'
        mobi_path.write_bytes(self._build_fake_pdb('Legacy_Book', [mobi_rec]))
        mobi_apnx = write_kindle_apnx(mobi_path)
        self.assertIsNotNone(mobi_apnx)
        mraw = mobi_apnx.read_bytes()
        _, _, mhdr, mch_len = struct.unpack('>HHII', mraw[:12])
        mch = json.loads(mraw[12:12 + mch_len].decode('utf-8'))
        self.assertNotIn('format', mch)
        self.assertNotIn('acr', mch)
        _, mph_len, m_pages, _ = struct.unpack('>HHHH', mraw[mhdr:mhdr + 8])
        self.assertEqual(m_pages, 4)  # 0, 2300, 4600, 6900
        self.assertEqual(
            struct.unpack(f'>{m_pages}I', mraw[mhdr + 8 + mph_len:]),
            (0, 2300, 4600, 6900),
        )

        # 3. Dual-MOBI follows EXTH 121 (including BOUNDARY marker) and skips unsafe ASIN to EXTH 504
        dual_rec0 = self._build_fake_mobi_record(
            text_len=5000, mobi_version=6,
            exth_entries=[
                (113, b'isbn:9780000000000'),
                (504, b'B0DUALBOOK'),
                (121, struct.pack('>I', 1)),
            ],
        )
        dual_kf8 = self._build_fake_mobi_record(
            text_len=12000, mobi_version=8,
            exth_entries=[(501, b'EBOK')],
        )
        dual_path = self.root / 'dual.mobi'
        dual_path.write_bytes(self._build_fake_pdb('Dual_Book', [dual_rec0, b'BOUNDARY', dual_kf8]))
        dual_info = read_mobi_info(dual_path)
        self.assertIsNotNone(dual_info)
        self.assertTrue(dual_info.is_kf8)
        self.assertEqual(dual_info.text_len, 12000)
        self.assertEqual(dual_info.asin, 'B0DUALBOOK')

        # 4. DB lookup of book pages via linked Douban record
        rec_id = self.db.add_manual_record({
            'media_type': 'book', 'subject_id': 'subj-apnx-1',
            'title': '百年孤独', 'status': 'done',
        })
        self.db.set_book_pages('subj-apnx-1', 360, manual=True)
        self.assertEqual(self.db.get_book_pages_for_record(rec_id), 360)
        self.assertEqual(self.db.get_book_pages_for_record(0), 0)

    def test_cloud_sync_reads_icloud_windows_conflict_copies(self) -> None:
        sync_dir = self.root / 'iCloudSync'
        sync_dir.mkdir()
        snap_name = 'douban_trace_20261218_173612_ece5_manual.db'
        snap_path = sync_dir / snap_name
        snap_path.write_bytes(self.db.path.read_bytes())
        # 模拟 iCloud for Windows 冲突重命名：没有原文件名，只有 (1) 后缀文件
        (sync_dir / f'{snap_name}.ios(1).json').write_text(
            json.dumps({'version': 1, 'bookAnnotations': 77}),
            encoding='utf-8',
        )
        (sync_dir / 'devices(1).json').write_text(
            json.dumps({
                'ece5': {
                    'name': 'Office-MacBook', 'platform': 'macOS',
                    'arch': 'arm64', 'last_seen': '2026-12-18 17:36:12',
                },
            }),
            encoding='utf-8',
        )
        (sync_dir / 'latest(1).json').write_text(
            json.dumps({
                'snapshot': snap_name, 'created_at': '2026-12-18 17:36:12',
                'created_ts': 1797586572, 'tag': 'ece5', 'platform': 'macOS',
                'device': 'Office-MacBook', 'app_version': '0.1.2', 'kind': 'manual',
            }),
            encoding='utf-8',
        )
        manifest = load_manifest(sync_dir)
        self.assertIsNotNone(manifest)
        self.assertEqual(manifest['snapshot'], snap_name)
        devices = _load_devices(sync_dir)
        self.assertEqual(devices['ece5']['name'], 'Office-MacBook')
        snaps = list_snapshots(sync_dir)
        self.assertEqual(len(snaps), 1)
        self.assertTrue(snaps[0]['is_latest'])
        self.assertEqual(snaps[0]['device'], 'Office-MacBook · macOS')
        self.assertEqual(snaps[0]['app_version'], '0.1.2')
        self.assertEqual(snaps[0]['counts']['book_annotations'], 77)


if __name__ == '__main__':
    unittest.main()
