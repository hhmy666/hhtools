"""Fast per-change contract checks. Run full discovery and browser suites before release."""
import subprocess
import sys
import unittest
from pathlib import Path

root = Path(__file__).resolve().parents[1]
for script in sorted((root/'frontend').glob('*.js')):
    subprocess.run(['node','--check',script],check=True)
subprocess.run(['node','--test','--test-reporter=dot',*sorted((root/'tests').glob('*.test.mjs'))],check=True)
suite = unittest.defaultTestLoader.loadTestsFromNames([
    'test_standalone','test_cover_repair','test_reference_outputs','test_codec','test_editor_diagnostics','test_presets','test_repository_sync',
    'test_batch_service.BatchServiceTests.test_single_submission_receipt_concurrent_replay_and_restart',
    'test_batch_service.BatchServiceTests.test_edit_restores_existing_versions_across_branches_and_jobs',
    'test_batch_service.BatchServiceTests.test_export_retry_edit_lineage_and_history',
    'test_crop_store.CropStoreTests.test_pure_crop_has_separate_plan_keeps_protected_sources_and_checks_absolute_frame',
    'test_crop_store.CropStoreTests.test_draft_is_visible_and_blocked_from_every_delivery_until_edited',
    'test_crop_store.CropStoreTests.test_repair_crop_preserves_source_record_indices',
    'test_crop_store.CropStoreTests.test_edit_from_original_saves_independent_copy_or_replaces_current_candidate',
    *[p.stem for p in sorted((root/'tests').glob('test_audit*.py'))],
])
sys.exit(not unittest.TextTestRunner().run(suite).wasSuccessful())
