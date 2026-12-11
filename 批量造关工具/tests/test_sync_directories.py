from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from batch_store import Store
from repository_paths import completed_folders, confirmed_folder, discover_directories, SUFFIXES


class SyncDirectoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / 'user'
        self.home.mkdir()
        self.workspace = self.root / 'workspace'
        self.template = self.home / SUFFIXES['repo']
        self.tile = self.home / 'work' / 'games' / SUFFIXES['tileRepo']
        self.template.mkdir(parents=True)
        self.tile.mkdir(parents=True)

    def test_discovers_local_checkouts_in_home_and_nested_projects(self):
        self.assertEqual(discover_directories({'repo','tileRepo'}, self.home, self.workspace),
                         {'repo':str(self.template), 'tileRepo':str(self.tile)})
        self.assertEqual(discover_directories({'repo'}, self.root / 'other-user', self.workspace), {'repo':''})

    def test_detects_only_new_preferences_and_preserves_user_paths(self):
        with patch.object(Path, 'home', return_value=self.home), patch('batch_store.ROOT', self.workspace/'tool'):
            profile = self.root / 'profile'
            store = Store(profile)
            try:
                self.assertEqual(store.get_settings()['tileRepo'], str(self.tile))
                self.assertEqual(store.get_settings()['repo'], str(self.template))
                store.update_settings({'repo':''})
                with store.db:
                    store.db.execute("DELETE FROM settings WHERE key='tileRepo'")
            finally:
                store.db.close()
            store = Store(profile)
            try:
                self.assertEqual(store.get_settings()['repo'], '')
                self.assertEqual(store.get_settings()['tileRepo'], str(self.tile))
                checkout = self.root / 'custom'
                assets = checkout / SUFFIXES['tileRepo'].relative_to('tile')
                assets.mkdir(parents=True)
                saved = store.update_settings({'repo':str(self.template.parent), 'tileRepo':str(checkout),
                                               'defaultSyncTargets':['tile']})
                self.assertEqual(saved['repo'], str(self.template))
                self.assertEqual(saved['tileRepo'], str(assets))
                with self.assertRaises(ValueError):
                    store.update_settings({'output':str(assets/'subfolder')})
                with self.assertRaises(ValueError):
                    store.update_settings({'defaultSyncTargets':['other']})
            finally:
                store.db.close()
            store = Store(profile)
            try:
                self.assertEqual(store.get_settings()['tileRepo'], str(assets))
                self.assertEqual(store.get_settings()['defaultSyncTargets'], ['tile'])
            finally:
                store.db.close()

    def test_open_receipt_is_bound_to_completed_target_and_directory(self):
        rows = [dict(target='template',path=str(self.template/'file_m.bytes'),status='skipped'),
                dict(target='tile',path=str(self.tile/'file_m.bytes'),status='created')]
        key = b'temporary-secret'
        settings = {'repo':str(self.template),'tileRepo':str(self.tile)}
        folders = completed_folders(rows, key)
        self.assertEqual(len(folders), 1)
        receipt = folders[0]
        self.assertEqual(confirmed_folder(receipt, settings, key), str(self.tile))
        for bad in ({**receipt, 'target':'template'}, {**receipt,'token':'1.invalid'}):
            with self.assertRaises(ValueError):
                confirmed_folder(bad, settings, key)
        self.tile.rename(self.tile.with_name('old'))
        self.tile.mkdir()
        with self.assertRaises(ValueError):
            confirmed_folder(receipt, settings, key)
