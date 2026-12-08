"""Exercise the actual browser polling function against incremental API responses."""

import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node.js is required for browser polling tests")
class CalibrationStreamUiTests(unittest.TestCase):
    def test_idle_polling_backs_off_and_progress_resets_delay(self):
        app = Path(__file__).resolve().parents[2] / "frontend/assets/app.js"
        script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('  async function requestConsumptionCalibration(');
const end = source.indexOf('\n  async function runConsumptionCalibration(', start);
const running = { job_id: 'job', status: 'running', progress: { message: 'same' }, completed_row_count: 0 };
const replies = [...Array(5).fill(running), { ...running, progress: { message: 'next Seed' } },
  { ...running, status: 'completed', result: { rows: [] } }];
const delays = [];
const context = { state: {}, api: async () => replies.shift(), calibrationOperationIsCurrent: () => true,
  updateCalibrationCancelAction() {}, renderConsumptionCalibrationProgress() {},
  window: { setTimeout(cb, delay) { delays.push(delay); cb(); } } };
vm.createContext(context);
vm.runInContext(source.slice(start, end) + '\nthis.run = requestConsumptionCalibration;', context);
(async () => { await context.run({}, {}); assert.deepEqual(delays, [700, 1100, 1500, 1900, 2000, 700]); })()
  .catch(error => { console.error(error); process.exitCode = 1; });
"""
        subprocess.run([shutil.which("node"), "-e", script, str(app)], check=True, timeout=15,
                       capture_output=True, text=True)

    def test_stopped_result_shows_retained_exportable_rows_without_false_coverage(self):
        app = Path(__file__).resolve().parents[2] / "frontend/assets/app.js"
        script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('  function renderConsumptionCalibrationResult(');
const end = source.indexOf('    const reviewNotice =', start);
const chips = [], summary = { replaceChildren() { chips.length = 0; }, append(chip) { chips.push(chip); } };
const context = { state: { consumptionCalibrationResult: { cancelled: true, rows: [{}] } },
  $: () => summary, document: { createElement: () => ({ classList: { toggle() {} } }) },
  formatCalibrationNumber: value => String(value), calibrationHasPrediction: () => false };
vm.createContext(context);
vm.runInContext(source.slice(start, end) + '}\nrenderConsumptionCalibrationResult();', context);
assert.equal(chips.length, 1);
assert.equal(chips[0].textContent, '已展示 1 份完整结果 · 模拟已终止，已完成结果可导出');
"""
        subprocess.run([shutil.which("node"), "-e", script, str(app)], check=True, timeout=15,
                       capture_output=True, text=True)

    def test_stop_button_calls_cancel_once_and_waits_for_backend_to_stop(self):
        app = Path(__file__).resolve().parents[2] / "frontend/assets/app.js"
        script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('  function updateCalibrationCancelAction(');
const end = source.indexOf('\n  async function requestConsumptionCalibration(', start);
const calls = [], progress = [], button = { classList: { toggle() {} } };
const context = { state: {}, $: () => button, window: { setTimeout: cb => cb() },
  renderConsumptionCalibrationProgress: record => progress.push(record.status),
  toast: message => { throw new Error(message); },
  api: async (url, options) => {
    calls.push([url, options?.method]);
    return { job_id: 'stop', status: options?.method === 'POST' ? 'cancelling' : 'cancelled' };
  } };
vm.createContext(context);
vm.runInContext(source.slice(start, end) + '\nthis.update = updateCalibrationCancelAction; this.stop = cancelConsumptionCalibration;', context);
(async () => {
  context.update({ job_id: 'stop', status: 'running' });
  assert.equal(button.disabled, false);
  await context.stop();
  assert.equal(calls.filter(([, method]) => method === 'POST').length, 1);
  assert(calls[0][0].endsWith('/stop/cancel'));
  assert.deepEqual(progress, ['cancelling', 'cancelled']);
  assert.equal(button.disabled, true);
  assert.equal(context.state.activeCalibrationJob, null);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        subprocess.run([shutil.which("node"), "-e", script, str(app)], check=True, timeout=15,
                       capture_output=True, text=True)

    def test_rows_append_while_running_without_scroll_reset_or_duplicate_submission(self):
        app = Path(__file__).resolve().parents[2] / "frontend/assets/app.js"
        script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('  async function requestConsumptionCalibration(');
const end = source.indexOf('\n  async function runConsumptionCalibration(', start);
assert(start >= 0 && end > start);
async function exercise(fail) {
  const first = { output_template_id: 'same', history_level_id: 'level1' };
  const second = { output_template_id: 'same', history_level_id: 'level2' };
  const response = (rows, count, status) => ({ job_id: 'job1', status,
    completed_row_count: count, partial_result: { rows, is_partial: true },
    result: status === 'completed' ? { rows: [first, second] } : null,
    error: status === 'failed' ? { message: 'second level failed' } : null });
  const replies = [response([first], 1, 'running'),
    fail ? response([], 1, 'failed') : response([second], 2, 'running'),
    response([first, second], 2, 'completed')]; // fallback/full snapshots must not append duplicates.
  const requests = [], appended = [], state = {};
  let clears = 0;
  const context = { state, window: { setTimeout: cb => cb() },
    $: () => ({ replaceChildren: () => { clears++; } }),
    api: async (url, options) => { requests.push([url, options?.method]); return replies.shift(); },
    calibrationOperationIsCurrent: () => true,
    updateCalibrationCancelAction: () => {},
    renderConsumptionCalibrationProgress: () => {},
    renderConsumptionCalibrationResult: ({ row }) => { if (row) appended.push(row.history_level_id); },
  };
  vm.createContext(context);
  vm.runInContext(source.slice(start, end) + '\nthis.run = requestConsumptionCalibration;', context);
  if (fail) await assert.rejects(() => context.run({}, {}), /second level failed/);
  else assert.equal((await context.run({}, {})).rows.length, 2);
  assert.equal(requests.filter(([, method]) => method === 'POST').length, 1);
  assert.equal(clears, 1);
  assert.deepEqual(appended, fail ? ['level1'] : ['level1', 'level2']);
  assert.equal(state.consumptionCalibrationResult.rows.length, fail ? 1 : 2);
  if (fail) assert.equal(state.consumptionCalibrationResult.partial_status, 'failed');
  assert(requests[1][0].endsWith('?after_row=1'));
  if (!fail) assert(requests[2][0].endsWith('?after_row=2'));
}
(async () => { await exercise(false); await exercise(true); })().catch(error => { console.error(error); process.exitCode = 1; });
"""
        subprocess.run([shutil.which("node"), "-e", script, str(app)], check=True, timeout=15,
                       capture_output=True, text=True)
