"""Source clones and saved edit metadata remain independently verifiable."""
import unittest

from scripts.tests import test_translation
from scripts.tests.test_increase_engine import source
from scripts.tower_reducer.storage import InputSnapshot, JobRepository
from scripts.tower_reducer.template_reader import decode_template


class EditMetadataTests(unittest.TestCase):
    setUp = test_translation.TranslationTests.setUp
    prepare = test_translation.TranslationTests.prepare

    def public_row(self, job, key):
        return self.app.job_payload(job.job_id)['templates'][key]

    def test_cancelled_parameter_advice_cannot_be_relabelled_as_processing_failure(self):
        from scripts.tower_reducer.cancellation import SearchCancelled, cancellation_scope
        from scripts.tower_reducer.storage import _unpack
        job, key, artifact, _ = self.prepare()
        plan = _unpack(artifact['plan'])
        with cancellation_scope(lambda: True), self.assertRaises(SearchCancelled):
            self.app._add_parameter_advice(job, key, job.read_source(key),
                plan.distribution_options, plan.placement_options, 'new', {})

    def test_center_only_is_not_manual_edit_and_undo_restores_flags(self):
        job, key, artifact, _ = self.prepare()
        centered = self.app.center_template(job.job_id, key, {'artifact_id': artifact['id']})
        row = self.public_row(job, key)
        self.assertFalse(row['edited'])
        self.assertTrue(row['centered'])
        edited = self.app.edit_template(job.job_id, key, {'artifact_id': centered['artifact_id'],
            'deleted_indices': [], 'additions': [dict(x=x,y=14,z=0,tile_id=-11) for x in (4,8,12)]})
        row = self.public_row(job, key)
        self.assertTrue(row['edited'])
        self.assertTrue(row['centered'])
        again = self.app.center_template(job.job_id, key, {'artifact_id': edited['artifact_id']})
        self.assertTrue(self.public_row(job, key)['edited'])
        self.app.undo_template(job.job_id, key, {'artifact_id': again['artifact_id']})
        self.assertTrue(self.public_row(job, key)['edited'])

    def test_legacy_translation_without_provenance_is_not_labelled_manual(self):
        job, key, artifact, _ = self.prepare()
        self.app.translate_template(job.job_id, key, {'artifact_id': artifact['id'], 'dx': 1, 'dy': 1})
        summary=job.snapshot()['templates'][key]['plan_summary']
        summary.pop('edited'); summary.pop('centered')
        job.update_template(key, plan_summary=summary)
        self.assertFalse(self.public_row(job, key)['edited'])

    def test_legacy_manual_rotation_is_proven_by_the_persisted_plan(self):
        job, key, artifact, _ = self.prepare()
        self.app.rotate_template(job.job_id,key,{'artifact_id':artifact['id'],'direction':'cw'})
        summary=job.snapshot()['templates'][key]['plan_summary']
        summary.pop('edited'); summary.pop('centered')
        job.update_template(key,plan_summary=summary)
        self.assertTrue(self.public_row(job,key)['edited'])

    def test_noop_preview_can_save_an_edited_source_clone_without_touching_source(self):
        raw = source(total=3, points=[(4,4),(8,4),(12,4)])
        job = self.repo.create([InputSnapshot(raw, 'input_m.bytes')])
        key = next(iter(job.snapshot()['templates']))
        self.app._run_job(job, (key,))
        self.assertEqual(job.snapshot()['templates'][key]['status'], 'no_op')
        preview = self.app.template_preview(job.job_id, key)
        self.assertTrue(preview['source_edit'])
        self.assertTrue(preview['manual_recovery'])
        self.assertEqual(len(preview['output']['tiles']), 3)
        self.assertIsNone(preview['artifact_id'])
        saved = self.app.manual_recovery(job.job_id, key, {'recovery_token': preview['recovery_token'],
            'deleted_indices': [], 'additions': [dict(x=x,y=10,z=0,tile_id=-11) for x in (4,8,12)]})
        self.assertEqual(len(saved['output']['tiles']), 6)
        self.assertEqual(job.read_source(key), raw)
        output = job.read_artifact(saved['artifact_id'])
        self.assertNotEqual(decode_template(output).template_id, decode_template(raw).template_id)
        self.assertEqual(JobRepository(self.root/'jobs').get(job.job_id).read_artifact(saved['artifact_id']), output)
        row = self.public_row(job, key)
        self.assertTrue(row['edited'])
        self.assertFalse(row['centered'])
        self.assertEqual(row['source_total_tiles'], 3)
        self.assertEqual(row['source_non_tower_layers'], 1)

    def test_increase_noop_clone_preserves_existing_towers_when_saved(self):
        from scripts.tower_reducer.api import DEFAULT_OPTIONS
        from scripts.tower_reducer.increase import normalise_increase_options
        raw=source(total=6,towers=((8,10,3,0),),points=[(4,4),(8,4),(12,4)])
        options={**DEFAULT_OPTIONS,'mode':'increase','naming_rule':'moreT{原模板ID}',
            'increase':normalise_increase_options({'target_mode':'count','added_tiles':0,'operation':'existing'})}
        job=self.repo.create([InputSnapshot(raw,'original_m.bytes')],parameters=options)
        key=next(iter(job.snapshot()['templates']))
        self.app._run_job(job,(key,))
        self.assertEqual(job.snapshot()['templates'][key]['status'],'no_op')
        preview=self.app.template_preview(job.job_id,key)
        self.assertTrue(preview['source_edit'])
        saved=self.app.manual_recovery(job.job_id,key,{'recovery_token':preview['recovery_token'],
            'deleted_indices':[],'additions':[dict(x=x,y=14,z=0,tile_id=-11) for x in (4,8,12)]})
        output=decode_template(job.read_artifact(saved['artifact_id']))
        self.assertEqual(output.stacks,decode_template(raw).stacks)
        self.assertEqual(len(output.tiles),9)
        self.assertEqual(job.read_source(key),raw)
        public=self.public_row(job,key)
        self.assertEqual(public['plan_summary']['result_tower_tile_count'],3)
        self.assertAlmostEqual(public['new_ratio'],1/3)
        self.assertTrue(public['edited'])
