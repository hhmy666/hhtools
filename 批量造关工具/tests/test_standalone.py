"""Regression for a copy with no sibling tools, user site or template checkout."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


class StandaloneTests(unittest.TestCase):
    def test_batch_cover_repair_in_isolation(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / '单独分享' / root.name
            shutil.copytree(root / 'scripts', copy / 'scripts', ignore=shutil.ignore_patterns('__pycache__'))
            (copy / 'tests').mkdir()
            for name in ('test_crop_store.py', 'crop_plan_fixtures.py'):
                shutil.copyfile(root / 'tests' / name, copy / 'tests' / name)
            run = subprocess.run([
                sys.executable, '-I', '-S', '-B', '-c',
                "import sys, unittest; sys.path.insert(0, 'tests'); unittest.main(module=None)",
                'test_crop_store.CropStoreTests.test_repair_crop_preserves_source_record_indices'
            ], cwd=copy, env=dict(os.environ, HOME=tmp, PYTHONPATH=''),
                capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
