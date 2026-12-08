"""Exercise the actual UI handler and its API payload without starting a model."""
import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node.js is required for the UI handler test")
class RecalculationUiTests(unittest.TestCase):
    def test_single_whole_validation_and_failed_rerun_preserve_results(self):
        app = Path(__file__).resolve().parents[2] / "frontend/assets/app.js"
        script = r"""
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const source = fs.readFileSync(process.argv[2], 'utf8');
const handler = source.slice(source.indexOf('  async function recalculateConsumptionTemplate('), source.indexOf('  function calibrationDeliveryOptions('));
async function exercise(duplicate, fails = false, value = 11) {
  const row = { output_template_id: 'new', history_level_id: 'level365', calibration_context_id: 'bound-context', duplicates: [{duplicate_index: 1}] };
  const other = { output_template_id: 'new', history_level_id: 'other365' };
  const previous = { rows: [row, other], warnings: [] };
  const replacement = { ...row, calibration_context_id: 'updated-context', duplicates: [{duplicate_index: duplicate || 1, search_evidence: { player_simulated_seeds: ['15'] }}] };
  const input = { value: String(value), min: '4', max: '12', focus() {} }, runButton = { dataset: {} };
  const section = {querySelector() {return input;}}, calls = [], notices = [];
  const trigger = {dataset: {historyLevelId:'level365', ...(duplicate ? {duplicateIndex:String(duplicate)} : {})}, closest(selector) { return selector === '.calibration-template-result' ? section : {querySelector() {return input;}}; }};
  const state = {consumptionCalibrationResult:previous, consumptionCalibrationFingerprint:'unchanged', consumptionCalibrationToken:0, calibrationSelectionId:'selection'};
  const context = {
    state, CSS:{escape: value => value}, $:()=>runButton,
    toast:(message)=>notices.push(message), consumptionCalibrationFingerprint:()=> 'unchanged',
    calibrationOperationIsCurrent:()=>true, invalidateConsumptionCalibration:()=>assert.fail('Inputs did not change'),
    setBusy:(button,busy)=>{button.dataset.isBusy=String(busy);}, updateConsumptionCalibrationActionState(){},
    consumptionCalibrationRequestBody:async body => body,
    requestConsumptionCalibration:async body=> {calls.push(body);if(fails) throw new Error('Seed exhausted');return {rows:[replacement],warnings:[]};},
    renderConsumptionCalibrationResult:({row})=>assert.equal(row,replacement),
  };
  vm.createContext(context);vm.runInContext(handler+'\nglobalThis.rerun = recalculateConsumptionTemplate;',context);
  await context.rerun('new',trigger);
  assert.equal(runButton.dataset.isBusy === 'true',false);
  assert.equal(state.consumptionCalibrationFingerprint,'unchanged');
  assert.equal(state.consumptionCalibrationResult.rows[1],other,'Other level using same template must remain intact');
  if(value > 12) {assert.equal(calls.length,0); assert.equal(state.consumptionCalibrationResult,previous);return;}
  assert.equal(calls[0].recalculation_context_id,'bound-context');
  assert.equal(calls[0].focus_history_level_id,'level365');
  if(duplicate) {
    assert.equal(calls[0].focus_duplicate_index,duplicate);assert.equal(calls[0].duplicate_max,11);
    assert.equal('first_duplicate_max' in calls[0],false);
  } else assert.equal(calls[0].first_duplicate_max,11);
  assert.equal(state.consumptionCalibrationResult === previous,fails);
}
(async()=>{await exercise(4);await exercise(null);await exercise(4,true);await exercise(4,false,13);})().catch(error=>{console.error(error);process.exitCode=1;});
"""
        result = subprocess.run([shutil.which("node"), "-", str(app)], input=script, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
