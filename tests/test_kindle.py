from __future__ import annotations

import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image

from app.cloud_sync import (
    LOCAL_ONLY_TABLES, LOCAL_SETTING_KEYS, PRESERVE_ON_RESTORE,
    _restore_local_only_tables, state_id,
)
from app.db import Database
from app.kindle.calibre_meta import find_local_matches, read_calibre_books
from app.kindle.clippings import parse_clippings
from app.kindle.device import KindleDeviceInfo
from app.kindle.device_books import DeviceBook, find_missing_groups, scan_device_books
from app.kindle.library import LocalLibrary, _epub_metadata
from app.kindle.names import safe_file_name
from app.kindle.preview import _epub_body
from app.kindle.thumbnail import _safe_identifier
from app.kindle.transfer import TransferError, copy_to_device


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


if __name__ == '__main__':
    unittest.main()
