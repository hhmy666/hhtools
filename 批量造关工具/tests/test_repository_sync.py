"""Verify the reviewed delivery against two independent, disposable repositories."""
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import batch_store
import board_codec
import engine


class RepositorySyncTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.profile = self.root / 'profile'
        self.output = self.root / 'local-export'
        self.repos = {'template': self.root / 'Template', 'tile': self.root / 'Tile'}
        for folder in self.repos.values():
            folder.mkdir()
        self.store = batch_store.Store(self.profile)
        self.addCleanup(self.store.db.close)
        self.store.update_settings({'repo': str(self.repos['template']), 'tileRepo': str(self.repos['tile']),
                                    'output': str(self.output)})
        self.store.create_job({'mode': 'C', 'count': 2})
        for points in ([(7, 9, 0), (9, 9, 0), (8, 9, 1)],
                       [(7, 8, 0), (9, 8, 0), (7, 10, 0), (9, 10, 0), (8, 8, 1), (8, 10, 1)]):
            board = {'width': 17, 'height': 19, 'towers': [],
                     'tiles': [dict(x=x, y=y, z=z, tile_id=-10) for x, y, z in points]}
            self.store.finish(*self.store.reserve(), (board, engine.fingerprint(board), engine.metrics(board)), None)
        self.ids = [c['id'] for c in self.store.state()['jobs'][0]['candidates']]
        self.assertEqual(len(self.ids), 2)
        self.query = {'ids': self.ids, 'namingRule': 'sync{序号}', 'targets': ['template', 'tile']}
        preview = self.store.preview_export(self.query)
        self.names = [Path(p).name for p in preview['files']]
        self.export_preview_token = preview['previewToken']

    def files(self, target):
        return {p.relative_to(self.repos[target]).as_posix(): p.read_bytes()
                for p in self.repos[target].rglob('*') if p.is_file()}

    def download_bytes(self, candidate):
        stream, filename, _ = self.store.download({**self.query, 'itemId':candidate,'previewToken':self.export_preview_token})
        with stream:
            return filename, stream.read()

    def test_rejects_candidate_outside_scoped_delivery(self):
        job = self.store.state()['jobs'][0]['id']
        successor = self.store.create_job({'mode':'C','count':1,'retainedFrom':job})['id']
        selection = {'ids':self.ids,'targets':['template'],'scope':{'mode':'C','jobId':successor}}
        plan = self.store.preview_export(selection)
        preview = self.store.preview_sync(selection)
        self.assertEqual(len(preview['rows']),2)
        other = self.store.create_job({'mode':'C','count':1})['id']
        for scope in ({'mode':'C','jobId':other},{'mode':'B'},{'mode':'D'}):
            for action in (self.store.preview_export,self.store.preview_sync):
                with self.assertRaisesRegex(ValueError,'模式或批次|选择本次导出的批次'):
                    action({**selection,'scope':scope})
        with self.assertRaisesRegex(ValueError,'重新预览'):
            self.store.export({**selection,'scope':{'mode':'C'},'previewToken':plan['previewToken']})

    def test_sync_preview_and_confirmation_ignore_local_output_directory(self):
        query = {**self.query,'targets':['tile'],'output':str(self.repos['tile'])}
        with self.assertRaisesRegex(ValueError,'需要独立'):
            self.store.preview_export(query)
        self.output.mkdir()
        (self.output/self.names[0]).write_bytes(b'unrelated local output')
        preview = self.store.preview_sync(query)
        self.assertEqual([row['name'] for row in preview['rows']],self.names)
        receipt = self.store.confirm_sync({**query,'token':preview['token'],'output':'ignored relative path'})
        self.assertEqual(receipt['created'],2)
        self.assertEqual(set(self.files('tile')),set(self.names))
        self.assertEqual((self.output/self.names[0]).read_bytes(),b'unrelated local output')

    def test_preview_and_confirm_mixed_destinations_match_download_bytes(self):
        expected = dict(self.download_bytes(cid) for cid in self.ids)
        first, second = self.names
        identical = self.repos['template'] / first
        identical.write_bytes(expected[first])
        mtime = identical.stat().st_mtime_ns
        (self.repos['tile'] / first).write_bytes(b'old tile repository version')
        (self.repos['template'] / 'untouched.meta').write_text('external metadata')
        before = {key: self.files(key) for key in self.repos}
        preview = self.store.preview_sync(self.query)
        statuses = {(r['target'], r['name']): r['status'] for r in preview['rows']}
        self.assertEqual(statuses, {('template', first): 'same', ('template', second): 'create',
                                    ('tile', first): 'conflict', ('tile', second): 'create'})
        for row in preview['rows']:
            self.assertEqual(Path(row['path']), self.repos[row['target']] / row['name'])
        self.assertEqual({key: self.files(key) for key in self.repos}, before)
        self.assertFalse(self.output.exists())
        receipt = self.store.confirm_sync({**self.query, 'token': preview['token']})
        self.assertEqual([receipt[k] for k in ('created', 'same', 'skipped', 'replaced')], [2, 1, 1, 0])
        self.assertEqual(self.files('template'), {**expected, 'untouched.meta': b'external metadata'})
        self.assertEqual(self.files('tile'), {**expected, first: b'old tile repository version'})
        self.assertEqual(identical.stat().st_mtime_ns, mtime)
        for filename, raw in expected.items():
            self.assertEqual(board_codec.decode(raw)['template_id'] + '_m.bytes', filename)
        self.assertFalse(self.output.exists())

    def test_explicit_replacement_preserves_old_bytes_and_retry_is_safe(self):
        query = {**self.query, 'targets': ['tile']}
        old = {}
        for name in self.names:
            old[name] = ('original ' + name).encode()
            (self.repos['tile'] / name).write_bytes(old[name])
        preview = self.store.preview_sync(query)
        request = {**query, 'token': preview['token'], 'replace': True}
        receipt = self.store.confirm_sync(request)
        self.assertEqual(receipt['replaced'], 2)
        backups = {}
        for row in receipt['rows']:
            self.assertEqual(row['status'], 'replaced')
            backup = Path(row['backup']).resolve()
            self.assertTrue(backup.is_relative_to(self.profile))
            self.assertEqual(backup.read_bytes(), old[row['name']])
            backups[row['name']] = backup
        self.assertEqual(len(set(backups.values())), 2)
        for cid in self.ids:
            filename, raw = self.download_bytes(cid)
            self.assertEqual((self.repos['tile'] / filename).read_bytes(), raw)
        with self.assertRaises(ValueError):
            self.store.confirm_sync(request)
        fresh = self.store.preview_sync(query)
        self.assertEqual([r['status'] for r in fresh['rows']], ['same', 'same'])
        retry = self.store.confirm_sync({**query, 'token': fresh['token'], 'replace': True})
        self.assertEqual((retry['same'], retry['replaced'], retry['created']), (2, 0, 0))
        revised = self.repos['tile'] / self.names[0]
        revised.write_bytes(b'changed again after first sync')
        next_token = self.store.preview_sync(query)['token']
        repeated = self.store.confirm_sync({**query, 'token': next_token, 'replace': True})
        new_backup, = [Path(row['backup']).resolve() for row in repeated['rows'] if row['status'] == 'replaced']
        self.assertNotIn(new_backup, backups.values())
        self.assertEqual(new_backup.read_bytes(), b'changed again after first sync')
        self.assertEqual({name: p.read_bytes() for name, p in backups.items()}, old)
        self.assertEqual(self.files('template'), {})

    def test_stale_destination_rejects_whole_selection_before_any_writes(self):
        changed = self.repos['tile'] / self.names[-1]
        changed.write_bytes(b'AAAA')
        preview = self.store.preview_sync(self.query)
        changed.write_bytes(b'BBBB')
        with self.assertRaises(ValueError):
            self.store.confirm_sync({**self.query, 'token': preview['token'], 'replace': True})
        self.assertEqual(self.files('template'), {})
        self.assertEqual(self.files('tile'), {changed.name: b'BBBB'})
        fresh = self.store.preview_sync(self.query)
        receipt = self.store.confirm_sync({**self.query, 'token': fresh['token']})
        self.assertEqual((receipt['created'], receipt['skipped']), (3, 1))
        self.assertEqual(changed.read_bytes(), b'BBBB')

    def test_receipt_write_failure_restores_all_destinations_and_allows_retry(self):
        conflict = self.repos['tile'] / self.names[0]
        conflict.write_bytes(b'old directory entry')
        preview = self.store.preview_sync(self.query)
        # Fail after files for both candidates have been staged and published.
        with self.store.db:
            self.store.db.execute("""CREATE TRIGGER fail_second_name BEFORE INSERT ON issued_names
                WHEN (SELECT count(*) FROM issued_names) = 1
                BEGIN SELECT RAISE(ABORT, 'receipt unavailable'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.confirm_sync({**self.query, 'token': preview['token'], 'replace': True})
        self.assertEqual(self.files('template'), {})
        self.assertEqual(self.files('tile'), {conflict.name: b'old directory entry'})
        for table in ('issued_names', 'delivered_content'):
            self.assertEqual(self.store.db.execute('SELECT count(*) FROM ' + table).fetchone()[0], 0)
        with self.store.db:
            self.store.db.execute('DROP TRIGGER fail_second_name')
        current = self.store.preview_sync(self.query)
        receipt = self.store.confirm_sync({**self.query, 'token': current['token'], 'replace': True})
        self.assertEqual((receipt['created'], receipt['replaced']), (3, 1))

    def test_candidate_target_and_export_selection_are_bound_to_confirmation(self):
        preview = self.store.preview_sync(self.query)
        request = {**self.query, 'token': preview['token']}
        for patch in ({'targets': []}, {'targets': ['tile']}, {'ids': [self.ids[1]]},
                      {'namingRule': 'newName'}, {'token': ''}, {'previewToken': '0' * 64}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.store.confirm_sync({**request, **patch})
        for patch in ({'ids': []}, {'ids': ['missing']}, {'targets': []},
                      {'targets': ['elsewhere']}, {'targets': 'tile'}):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.store.preview_sync({**self.query, **patch})
        self.assertEqual({key: self.files(key) for key in self.repos}, {'template': {}, 'tile': {}})

    def test_stale_destination_setting_cannot_redirect_approved_write(self):
        preview = self.store.preview_sync(self.query)
        other = self.root / 'new-tile'
        other.mkdir()
        self.store.update_settings({'tileRepo': str(other)})
        with self.assertRaises(ValueError):
            self.store.confirm_sync({**self.query, 'token': preview['token']})
        self.assertEqual(list(other.iterdir()), [])
        self.assertEqual({key: self.files(key) for key in self.repos}, {'template': {}, 'tile': {}})

    def test_file_replaced_by_symlink_during_preview_keeps_external_bytes(self):
        outside = self.root / 'outside'
        outside.write_bytes(b'outside repository')
        destination = self.repos['tile'] / self.names[-1]
        destination.write_bytes(b'previous conflict')
        token = self.store.preview_sync(self.query)['token']
        destination.unlink()
        destination.symlink_to(outside)
        with self.assertRaises((ValueError, OSError)):
            self.store.confirm_sync({**self.query, 'token': token, 'replace': True})
        self.assertTrue(destination.is_symlink())
        self.assertEqual(outside.read_bytes(), b'outside repository')
        self.assertEqual(self.files('template'), {})
        self.assertEqual(list(self.repos['tile'].iterdir()), [destination])


if __name__ == '__main__':
    unittest.main()
