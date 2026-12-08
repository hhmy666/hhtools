'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const VM = require('../../frontend/assets/view-model.js');
const INCREASE = require('../../frontend/assets/increase-ui.js');
const ORDINARY = require('../../frontend/assets/ordinary-add-ui.js');
const source = fs.readFileSync(path.join(__dirname, '../../frontend/assets/app.js'), 'utf8');

// Execute the real application declarations, excluding only its DOM bootstrap.
// Rendering unrelated to these state transitions is replaced below; import,
// job creation/loading, workbench switching and tower controls remain real.
const declarations = source.slice(0, source.indexOf('\nif (window.TowerReducerParameters)'));
const plain = value => JSON.parse(JSON.stringify(value));

function imported(id, stacks = []) {
  return {import_id: `import-${id}`, files: [{file_id: `file-${id}`,
    original_name: `${id}_m.bytes`, status: 'ready', inspection: {
      template_id: id, total_tiles: 60, a_count: 60, b_count: 0,
      tower_count: stacks.length, tower_tile_count: stacks.reduce((a, b) => a + b, 0),
      stacks: stacks.map(count => ({count})), issues: [],
    }}]};
}

function job(id, mode) {
  return {job_id: id, status: 'succeeded', revision: 1, templates: {
    [`tpl-${id}`]: {key: `tpl-${id}`, source_template_id: 'source', status: 'verified',
      parameters: {mode, naming_rule: mode === 'ordinary_add' ? 'moreB{原模板ID}' : 'lessT{原模板ID}'},
      plan_summary: {operation: mode}, artifacts: []},
  }, artifacts: []};
}

function setup(request = async () => ({})) {
  const nodes = new Map();
  let towerInputs = [];
  let step = '2';
  function makeNode(id) {
    let markup = '';
    const node = {id, value: '', dataset: {}, hidden: false, disabled: false,
      textContent: '', className: '', classList: {add() {}, remove() {}, toggle() {}},
      setAttribute() {}, removeAttribute() {}, toggleAttribute() {}, focus() {},
      querySelector() { return null; }, querySelectorAll() { return []; }};
    Object.defineProperty(node, 'innerHTML', {
      get: () => markup,
      set(value) {
        markup = value;
        if (id !== 'tower-fields') return;
        for (const input of towerInputs) nodes.delete(input.id);
        towerInputs = [];
        for (const match of value.matchAll(/<input\b[^>]*>/g)) {
          const attrs = Object.fromEntries([...match[0].matchAll(/([\w-]+)="([^"]*)"/g)]
            .map(attribute => [attribute[1], attribute[2]]));
          if (!attrs['data-tower-file']) continue;
          const input = makeNode(attrs.id);
          input.value = attrs.value || '';
          input.max = attrs.max;
          input.dataset.towerFile = attrs['data-tower-file'];
          input.dataset.towerIndex = attrs['data-tower-index'];
          nodes.set(input.id, input);
          towerInputs.push(input);
        }
      },
    });
    return node;
  }
  const node = id => {
    if (!nodes.has(id)) nodes.set(id, makeNode(id));
    return nodes.get(id);
  };
  const storage = new Map();
  const batchImport = {createSession: options => ({...options}), run: async () => imported('ordinary')};
  const context = {
    AbortController, structuredClone, clearTimeout() {}, setTimeout() {},
    document: {getElementById: node,
      querySelector: selector => selector === '[data-flow]:not([hidden])' ? {dataset: {flow: step}} : null,
      querySelectorAll: selector => selector === '[data-tower-file]' ? towerInputs : []},
    window: {TowerReducerViewModel: VM, TowerIncrease: INCREASE, TowerOrdinaryAdd: ORDINARY,
      TowerReducerBatchImport: batchImport, clearTimeout() {}, setTimeout() {},
      localStorage: {getItem: key => storage.get(key) || '',
        setItem: (key, value) => storage.set(key, value), removeItem: key => storage.delete(key)}},
  };
  vm.createContext(context);
  vm.runInContext(declarations + '\nglobalThis.testState = state;', context);
  context.apiRequest = request;
  context.showToast = () => {};
  context.showFeedback = () => {};
  context.clearFeedback = () => {};
  context.clearInvalid = () => {};
  context.renderImportResponse = () => {};
  context.renderJob = () => {};
  context.showBatchEditor = () => { context.testState.activeOverride = ''; };
  context.updateParameterSummaries = () => {};
  context.updateImportControls = () => {};
  context.validateConfiguration = () => true;
  context.schedulePoll = () => {};
  context.routeTo = () => {};
  context.showStep = value => { step = String(value); };
  node('source-repository').value = 'tile';
  node('source-repository').options = [{value:'template', defaultSelected:true}, {value:'tile', defaultSelected:false}];
  node('export-naming-rule').value = 'lessT{原模板ID}';
  node('tower-mode').value = 'auto';
  node('placement-strategy').value = 'top_first';
  node('target-ratio').value = '25';
  node('min-target-ratio').value = '0';
  node('layer-limit').value = '20';
  node('max-new-layers').value = '2';
  return {context, state: context.testState, node, batchImport};
}

function seedTower(harness, stacks = []) {
  const {context, state, node} = harness;
  const files = VM.normalizeImported(imported('tower', stacks));
  state.importId = files.importId;
  state.importedFiles = files.files;
  state.mode = 'reduce';
  state.workbenchGroup = 'tower';
  node('template-ids').value = 'tower';
  context.renderConfigurationList(files.files);
}

async function importFile(harness, id) {
  const {context, state, batchImport} = harness;
  state.importMode = 'files';
  state.selectedFiles = [{name: `${id}_m.bytes`, size: 1}];
  batchImport.run = async () => imported(id);
  await context.importTemplates({preventDefault() {}, currentTarget: {}});
  assert.equal(state.importId, `import-${id}`, 'the new import must complete before checking preserved state');
}

test('configuration summary counts occupied non-tower layers, including when layer numbers have gaps', () => {
  const {context, node} = setup();
  const response = imported('sample', [9, 9, 9, 9, 9]);
  Object.assign(response.files[0].inspection, {
    total_tiles: 99, a_count: 99, non_tower_layers: [0, 1, 3, 5, 6],
  });
  context.renderConfigurationList(VM.normalizeImported(response).files);
  assert.match(node('template-config-list').innerHTML, /99 张 · A 99 \/ B 0 · 5 堆塔 · 非塔5层<\/span>/);
});

test('single-template retention overrides the batch setting in the generation request', async () => {
  let submitted;
  const harness = setup(async (_url, request) => {
    submitted = request.json;
    return {job_id: 'accepted'};
  });
  const {context, state, node} = harness;
  seedTower(harness, [6, 9]);
  const other = VM.normalizeImported(imported('other', [12])).files[0];
  state.importedFiles.push(other);
  context.renderConfigurationList(state.importedFiles);
  state.overrides['file-tower'] = {};
  state.activeOverride = 'file-tower';
  node('override-retained-counts').querySelectorAll = () => [{valueAsNumber: 3}, {valueAsNumber: 6}];
  node('override-tower-mode').value = 'advanced';
  context.updateOverrideTowerRetention();
  assert.equal(node('override-retained-counts').hidden, false);
  assert.deepEqual(plain(context.collectOverrides()['file-tower'].retained_counts), [3, 6]);
  assert.equal(context.collectOverrides()['file-other'], undefined);

  node('tower-mode').value = 'advanced';
  node('override-tower-mode').value = 'automatic';
  context.updateOverrideTowerRetention();
  assert.equal(node('override-retained-counts').hidden, true);
  await context.createJob({preventDefault() {}, currentTarget: {}});
  assert.equal(submitted.overrides['file-tower'].retained_counts, null);
  assert.deepEqual(plain(submitted.overrides['file-other'].retained_counts), [12]);
});

test('a fresh workbench uses the template repository and a returning workbench restores the chosen source', () => {
  const {context, node} = setup();
  assert.equal(context.switchWorkbench('ordinary'), true);
  assert.equal(node('source-repository').value, 'template');
  assert.equal(context.switchWorkbench('tower'), true);
  assert.equal(node('source-repository').value, 'tile');
});

test('opening cross-workbench history never saves a mixed job identity in the previous workbench', async () => {
  const harness = setup(async () => job('ordinary-job', 'ordinary_add'));
  const {context, state} = harness;
  seedTower(harness);
  state.currentJobId = 'tower-job';
  state.currentJob = VM.normalizeJob(job('tower-job', 'reduce'));
  await context.loadJob('ordinary-job');
  assert.equal(state.currentJob.id, 'ordinary-job');
  assert.equal(context.switchWorkbench('tower'), true);
  assert.equal(state.currentJob.id, 'tower-job');
  assert.equal(state.currentJobId, 'tower-job', 'the visible payload and the ID used by API requests must belong to the same job');
});

test('a delayed job-creation response cannot overwrite the other workbench', async () => {
  let finish;
  const harness = setup(() => new Promise(resolve => { finish = resolve; }));
  const {context, state} = harness;
  seedTower(harness);
  const pending = context.createJob({preventDefault() {}, currentTarget: {}});
  assert.equal(typeof finish, 'function');
  const switched = context.switchWorkbench('ordinary');
  const activeImport = state.importId;
  finish({job_id: 'tower-created', status: 'queued'});
  await pending;
  if (!switched) {
    // Blocking the switch while the submission is pending is also safe.
    assert.equal(state.workbenchGroup, 'tower');
    assert.equal(state.currentJobId, 'tower-created');
    return;
  }
  assert.equal(state.workbenchGroup, 'ordinary');
  assert.equal(state.mode, 'ordinary_add');
  assert.equal(state.importId, activeImport);
  assert.equal(state.currentJob, null, 'a tower response must not populate the ordinary workbench');
  assert.equal(state.currentJobId, '');
});

test('importing in either workbench preserves the other workbench single-template overrides', async () => {
  const harness = setup();
  const {context, state} = harness;
  seedTower(harness);
  state.overrides = {'file-tower': {ratio: 0.1}};
  state.increaseOverrides = {'file-tower': {...INCREASE.defaults(), added_tiles: 12}};
  context.switchWorkbench('ordinary');
  await importFile(harness, 'ordinary');
  context.switchWorkbench('tower');
  assert.equal(state.overrides['file-tower']?.ratio, 0.1);
  assert.equal(state.increaseOverrides['file-tower']?.added_tiles, 12);

  context.switchWorkbench('ordinary');
  state.ordinaryOverrides = {'file-ordinary': {...ORDINARY.defaults(), added_tiles: 21}};
  context.switchWorkbench('tower');
  await importFile(harness, 'tower-replacement');
  context.switchWorkbench('ordinary');
  assert.equal(state.ordinaryOverrides['file-ordinary']?.added_tiles, 21);
});

test('switching workbenches preserves edited advanced retained counts in controls and submitted options', () => {
  const harness = setup();
  const {context, state, node} = harness;
  seedTower(harness, [6, 9]);
  node('tower-mode').value = 'advanced';
  node('tower-file-tower-0').value = '3';
  node('tower-file-tower-1').value = '6';
  assert.deepEqual(plain(context.collectRetainedCounts()), {'file-tower': [3, 6]});
  assert.equal(context.switchWorkbench('ordinary'), true);
  assert.equal(context.switchWorkbench('tower'), true);
  assert.equal(state.mode, 'reduce');
  assert.equal(node('tower-file-tower-0').value, '3');
  assert.equal(node('tower-file-tower-1').value, '6');
  assert.deepEqual(plain(context.collectOverrides()['file-tower'].retained_counts), [3, 6]);
});

test('job creation sends the configured minimum even when it is zero', async () => {
  for (const minimum of [0, 1]) {
    let submitted;
    const harness = setup(async (url, request) => {
      assert.equal(url, '/api/jobs');
      submitted = request.json;
      return {job_id: 'accepted'};
    });
    seedTower(harness);
    harness.node('min-new-layers').value = String(minimum);
    await harness.context.createJob({preventDefault() {}, currentTarget: {}});
    assert.equal(submitted.defaults.min_added_layers, minimum);
    assert.equal(submitted.defaults.max_added_layers, 2);
  }
});

test('opening a running history job resumes polling after disconnection', async () => {
  const running = {...job('active', 'reduce'), status: 'running'};
  const {context, state} = setup(async () => running);
  let polls = 0;
  context.schedulePoll = () => { polls++; };
  context.setServiceStatus = () => {};
  state.pollFailures = 6;
  assert.equal(await context.loadJob('active'), true);
  assert.equal(polls, 1);
  assert.equal(state.pollFailures, 0);
});

test('opening a history row supersedes an in-flight poll without leaving the row loading', async () => {
  const pending = new Map();
  const {context, state, node} = setup((url, options) => new Promise(resolve => pending.set(url, {resolve, options})));
  state.currentJobId = 'running';
  state.currentJob = VM.normalizeJob({...job('running', 'reduce'), status: 'running'});
  state.bootstrap = {recent_jobs: [{job_id: 'chosen', status: 'succeeded'}]};
  context.setServiceStatus = () => {};
  state.pollController = new AbortController();
  const poll = context.loadJob('running', false, true);
  const opened = context.loadJob('chosen');
  assert.equal(pending.get('/api/jobs/running').options.signal.aborted, true);
  assert.match(node('history-table-body').innerHTML, /正在打开…/);
  pending.get('/api/jobs/running').resolve(job('running', 'reduce'));
  assert.equal(await poll, false);
  pending.get('/api/jobs/chosen').resolve(job('chosen', 'reduce'));
  assert.equal(await opened, true);
  assert.equal(state.currentJobId, 'chosen');
  assert.equal(state.pendingJobId, '');
});

test('a blocked workbench switch makes the history row available again', async () => {
  const {context, state, node} = setup(async () => job('ordinary', 'ordinary_add'));
  state.bootstrap = {recent_jobs: [{job_id: 'ordinary', status: 'succeeded'}]};
  state.importBusy = true;
  assert.equal(await context.loadJob('ordinary'), false);
  assert.equal(state.pendingJobId, '');
  assert.match(node('history-table-body').innerHTML, /查看任务/);
  assert.doesNotMatch(node('history-table-body').innerHTML, /正在打开…/);
});

test('rerun progress accumulates accepted submissions for different rows', () => {
  const {context, state} = setup();
  context.trackRerunSubmission('same-job', 'first', 2);
  context.trackRerunSubmission('same-job', 'second', 3);
  assert.deepEqual([...state.rerunProgress.targets.keys()], ['first', 'second']);
  assert.equal(state.rerunProgress.targets.get('first').attempt, 2);
  context.trackRerunSubmission('same-job', 'first', 4);
  assert.equal(state.rerunProgress.targets.size, 2);
  assert.equal(state.rerunProgress.targets.get('first').attempt, 4);
});

test('configuration rollback restores values and per-template overrides together', () => {
  const {context, state, node} = setup();
  node('target-ratio').value = '20';
  state.overrides = {one: {ratio: .1, retained_counts: [3]}};
  context.document.querySelectorAll = selector => selector === '#configuration-form input, #configuration-form select' ? [node('target-ratio')] : [];
  const saved = context.captureConfiguration();
  node('target-ratio').value = '0';
  state.overrides.one.ratio = 0;
  context.restoreConfiguration(saved);
  assert.equal(node('target-ratio').value, '20');
  assert.equal(state.overrides.one.ratio, .1);
  assert.deepEqual(plain(state.overrides.one.retained_counts), [3]);
});

test('returning to configuration leaves uniform rows controlled by batch defaults', async () => {
  const harness=setup(async()=>imported('tower',[3]));
  const {context,state,node}=harness;
  seedTower(harness,[3]);
  state.currentJobId='old';
  state.currentJob={id:'old',templates:[{key:'one',templateId:'tower',parameters:{ratio:0,min_ratio:0,replenish_type:'auto',strategy:'top_first',max_tiles_per_layer:20,max_added_layers:3,min_added_layers:0,seed:1,retained_counts:null}}]};
  await context.returnToConfiguration();
  assert.deepEqual(plain(state.overrides),{});
  node('target-ratio').value='10';
  assert.equal(context.collectDefaults().ratio,.1);
  assert.deepEqual(plain(context.collectOverrides()),{});
});

test('late return-configuration response cannot overwrite a switched job', async () => {
  let finish;
  const {context,state}=setup(()=>new Promise(resolve=>{finish=resolve;}));
  state.currentJobId='old';state.currentJob={id:'old',templates:[]};
  const pending=context.returnToConfiguration();
  state.currentJobId='new';state.requestGeneration++;
  finish(imported('stale'));
  await pending;
  assert.equal(state.importId,'');
  assert.equal(state.configurationReturn,null);
});

test('immediate return after submission loads the job and restores its actual batch default', async () => {
  const full=job('new','reduce');
  full.parameters={ratio:.2,min_ratio:0,replenish_type:'auto',strategy:'top_first',max_tiles_per_layer:20,max_added_layers:3,min_added_layers:0,seed:1,retained_counts:null};
  const row=full.templates['tpl-new'];row.source_template_id='tower';row.parameters={...full.parameters,ratio:.15};
  const requests=[];
  const {context,state,node}=setup(async url=>{requests.push(url);return url.endsWith('/import')?imported('tower',[3]):full;});
  state.currentJobId='new';state.currentJob={id:'new',templates:[]};
  await context.returnToConfiguration();
  assert.deepEqual(requests,['/api/jobs/new','/api/jobs/new/import']);
  assert.equal(node('target-ratio').value,'20');
  assert.deepEqual(plain(state.overrides['file-tower']),{ratio:.15});
});

test('returning to configuration reads the original snapshots without stopping generation or cancelling polling',async()=>{
  const calls=[];
  const h=setup(async(url,options)=>{calls.push([url,options]);return imported('tower');});
  seedTower(h,[5,5]);
  h.state.currentJob=h.context.normalizeJob(job('current','reduce'));
  h.state.currentJob.status='running';h.state.currentJobId='current';h.state.pollTimer=43;
  h.context.renderConfigurationList=()=>{};
  await h.context.returnToConfiguration();
  assert.deepEqual(calls.map(row=>row[0]),['/api/jobs/current/import']);
  assert.equal(h.state.currentJob.status,'running');
  assert.equal(h.state.pollTimer,43);
  assert.equal(h.node('return-generation-button').hidden,false);
});
