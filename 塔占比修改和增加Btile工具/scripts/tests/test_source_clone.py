"""No-op manual drafts retain all source records until an explicit edit."""
import importlib
import unittest
from hashlib import sha256
from unittest.mock import patch

from scripts.tests.test_ordinary_add_engine import source
from scripts.tower_reducer.rewrite import rewrite_template
from scripts.tower_reducer.template_reader import decode_template
from scripts.tower_reducer.verification import verify_output


class SourceCloneTests(unittest.TestCase):
    def clone(self, raw):
        module = importlib.import_module('scripts.tower_reducer.manual_edit')
        self.assertTrue(hasattr(module, 'SourceClonePlan'), 'no-op drafts need a source-preserving seed')
        return module.SourceClonePlan(sha256(raw).hexdigest())

    def towered_source(self):
        return source([(4,4,0),(8,4,0),(12,4,0)], [(12,12,3,0)])

    def test_seed_only_renames_template_and_preserves_every_tower_record(self):
        raw = self.towered_source()
        seed = self.clone(raw)
        output = rewrite_template(raw, seed, 'new')
        before, after = decode_template(raw), decode_template(output)
        self.assertEqual(after.template_id, 'new')
        self.assertEqual([t.fields for t in after.tiles], [t.fields for t in before.tiles])
        self.assertEqual([s.fields for s in after.stacks], [s.fields for s in before.stacks])
        self.assertEqual([f.raw for i,f in enumerate(after.fields) if i!=after.template_id_field_index],
                         [f.raw for i,f in enumerate(before.fields) if i!=before.template_id_field_index])
        self.assertFalse(verify_output(raw, output, seed, 'new').ok,
                         'a preview seed alone is not a deliverable')

    def test_unchanged_towered_source_can_save_through_verified_manual_wrapper(self):
        from scripts.tower_reducer.manual_edit import revise_manual, source_indices, initial_plan
        raw = self.towered_source()
        seed = self.clone(raw)
        plan = revise_manual(raw, seed, 'new', (), ())
        output = rewrite_template(raw, plan, 'new')
        report = verify_output(raw, output, plan, 'new')
        self.assertTrue(report.ok, report.errors)
        self.assertIs(initial_plan(plan), seed)
        self.assertEqual(source_indices(raw, plan, 'new'), [0,1,2,3,4,5])
        self.assertEqual(len(decode_template(output).stacks), 1)

    def test_manual_addition_and_translation_preserve_original_tower_lineage(self):
        from scripts.tower_reducer.manual_edit import revise_manual, source_indices
        from scripts.tower_reducer.translation import TranslationPlan
        raw = self.towered_source()
        seed = self.clone(raw)
        additions = [dict(x=x,y=8,z=0,tile_id=-11) for x in (4,8,12)]
        manual = revise_manual(raw, seed, 'new', (), additions)
        plan = TranslationPlan(manual, sha256(raw).hexdigest(), 1, 0)
        output = rewrite_template(raw, plan, 'new')
        report = verify_output(raw, output, plan, 'new')
        self.assertTrue(report.ok, report.errors)
        self.assertEqual(source_indices(raw, plan, 'new'), [0,1,2,3,4,5,None,None,None])
        self.assertEqual([(s.x,s.y,s.direction) for s in decode_template(output).stacks], [(13,12,0)])

    def test_independent_seed_check_rejects_rewriter_that_drops_towers(self):
        from scripts.tower_reducer.manual_edit import revise_manual, tower_removal_fields, TowerRemovalPlan
        raw = self.towered_source()
        seed = self.clone(raw)
        plan = revise_manual(raw, seed, 'new', (), ())
        removal = TowerRemovalPlan(sha256(raw).hexdigest())
        bad_fields = tower_removal_fields(raw, removal, 'new')
        with patch('scripts.tower_reducer.manual_edit.source_clone_fields', return_value=bad_fields):
            output = rewrite_template(raw, plan, 'new')
            self.assertFalse(verify_output(raw, output, plan, 'new').ok)

    def test_clone_lineage_preserves_original_full_cover_warning(self):
        from scripts.tower_reducer.manual_edit import revise_manual
        raw = source([(4,4,0),(4,4,1),(8,4,0)], [(12,12,3,0)])
        plan = revise_manual(raw, self.clone(raw), 'new', (), ())
        output = rewrite_template(raw, plan, 'new')
        report = verify_output(raw, output, plan, 'new')
        self.assertTrue(report.ok, report.errors)
        self.assertEqual([(w['x'],w['y'],w['lower_z'],w['upper_z'])
                          for w in report.facts['source_geometry_warnings']], [(4,4,0,1)])

    def test_clone_is_bound_to_source_and_new_template_id(self):
        raw = self.towered_source()
        seed = self.clone(raw)
        for invalid_id in ('', 'original', None):
            with self.subTest(template_id=invalid_id), self.assertRaises(ValueError):
                rewrite_template(raw, seed, invalid_id)
        with self.assertRaises(ValueError):
            rewrite_template(raw+b'\x98\x06\x01', seed, 'new')


class SourceCloneParameterFlowTests(unittest.TestCase):
    def setUp(self):
        from scripts.tests.test_translation import TranslationTests
        TranslationTests.setUp(self)

    def test_saved_noop_edit_retains_manual_parameter_provenance_after_restart(self):
        from scripts.tower_reducer.manual_edit import SourceClonePlan, revise_manual
        from scripts.tower_reducer.parameter_flow import ParameterFlow
        from scripts.tower_reducer.storage import InputSnapshot, JobRepository
        from scripts.tower_reducer.translation import TranslationPlan
        raw = source([(4,4,0),(8,4,0),(12,4,0)], [(12,12,3,0)])
        job = self.repo.create([InputSnapshot(raw, 'original_m.bytes')])
        key = next(iter(job.snapshot()['templates']))
        seed = SourceClonePlan(sha256(raw).hexdigest())
        manual = revise_manual(raw, seed, 'new', (), [dict(x=x,y=8,z=0,tile_id=-11) for x in (4,8,12)])
        plan = TranslationPlan(manual, sha256(raw).hexdigest(), 1, 0)
        output = rewrite_template(raw, plan, 'new')
        artifact = job.register_output(key, output, plan, 'new')
        job.set_status('succeeded')
        reopened = JobRepository(self.root/'jobs').get(job.job_id)
        self.app.recent_jobs.append(reopened)
        flow = ParameterFlow(self.app)
        selection = flow.resolve({'mode':'job','job_id':job.job_id})
        self.assertEqual(selection['entries'][0]['status'], 'verified', selection)
        self.assertEqual(selection['entries'][0]['operation'], 'manual')
        entry, proof = flow._entry(reopened, artifact)
        self.assertEqual(entry['operation'], 'manual')
        self.assertEqual(entry['template_mode'], 'ordinary_add')
        self.assertEqual(entry['source_tile_counts'], {'A':6,'B':0})
        self.assertEqual(entry['result_tile_counts'], {'A':6,'B':3})
        self.assertEqual(proof['artifact_sha256'], sha256(output).hexdigest())
        self.assertEqual(reopened.read_source(key), raw)
