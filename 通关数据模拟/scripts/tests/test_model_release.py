import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from build_release import build


class ModelReleaseTest(unittest.TestCase):
    def test_checkout_detects_missing_model_manifest(self):
        from sources import verify_model_release

        with tempfile.TemporaryDirectory() as work:
            with self.assertRaisesRegex(ValueError, "模型校验清单"):
                verify_model_release(Path(work))

    def test_workspace_models_and_runtime_match(self):
        from sources import verify_model_release

        verify_model_release()

    def test_package_detects_replaced_calibration(self):
        from sources import verify_model_release

        with tempfile.TemporaryDirectory() as work:
            path = Path(work)
            bundle = build(path / "simulator.zip")
            with ZipFile(bundle) as archive:
                archive.extractall(path)
            root = path / "通关数据模拟"
            verify_model_release(root)
            (root / "resources/models/first-attempt-calibration.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "first-attempt-calibration.json"):
                verify_model_release(root)
