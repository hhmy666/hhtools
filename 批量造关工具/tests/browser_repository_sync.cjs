// Real HTTP service, generated candidates, and disposable repository directories.
const assert = require('node:assert/strict');
const { spawn, execFileSync } = require('node:child_process');
const { once } = require('node:events');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_PATH || 'playwright');

async function run() {
  const root = path.resolve(__dirname, '..');
  const temp = await fs.realpath(await fs.mkdtemp(path.join(os.tmpdir(), 'levelmaker-repo-sync-')));
  const template = path.join(temp, 'Template');
  const tile = path.join(temp, 'Tile');
  const profile = path.join(temp, 'profile');
  const server = spawn(process.env.PYTHON || 'python3', ['-Bu', 'scripts/server.py', '--data', profile], {
    cwd: root, stdio: ['ignore', 'pipe', 'inherit']
  });
  let browser;
  try {
    const base = await new Promise((resolve, reject) => {
      server.stdout.once('data', chunk => resolve(String(chunk).trim()));
      server.once('error', reject);
      server.once('exit', code => reject(new Error('测试服务退出 ' + code)));
    });
    await Promise.all([fs.mkdir(template), fs.mkdir(tile)]);
    browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true });
    const page = await browser.newPage({ viewport: { width: 1370, height: 920 } });
    page.setDefaultTimeout(20000);
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    const getState = async () => (await page.request.get(base + 'api/state')).json();
    const post = async (endpoint, data) => {
      const response = await page.request.post(base + 'api/' + endpoint, { data });
      assert.ok(response.ok(), await response.text());
      return response.json();
    };
    const clickRequest = async (button, endpoint) => {
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url() === base + 'api/' + endpoint && r.request().method() === 'POST'),
        button.click()
      ]);
      assert.ok(response.ok(), await response.text());
      return response.json();
    };
    const config=path.join(temp,'csv');
    await fs.cp(path.join(root,'scripts/predictor/defaults'),config,{recursive:true});
    const keys=['LevelId','Des','TemplateId','RandomType',...Array.from({length:10},(_,i)=>'DupPara'+(i+1)),'StrategyGroupId','randomSeed_groupID'];
    const levels=['source1','source2','source1v2'].map((id,i)=>[id,'','syncCrop','0',...Array(10).fill('1|'+i+'|100|0'),'',''].join(','));
    await fs.writeFile(path.join(config,'config_level.csv'),[keys.join(','),'string','说明',...levels].join('\n'));
    await page.goto(base + '#settings');
    await page.locator('[name=csv]').fill(config);
    await page.locator('[name=repo]').fill(template);
    await page.locator('[name=tileRepo]').fill(tile);
    const defaultTarget = key => page.locator('[name=defaultSyncTargets][value=' + key + ']');
    await defaultTarget('template').uncheck();
    await defaultTarget('tile').check();
    await clickRequest(page.getByRole('button', { name: '保存设置', exact: true }), 'settings');
    await page.reload();
    await defaultTarget('tile').waitFor();
    assert.ok(await defaultTarget('tile').isChecked());
    assert.equal(await defaultTarget('template').isChecked(), false);
    assert.equal(await page.locator('[name=repo]').inputValue(), template);
    assert.equal(await page.locator('[name=tileRepo]').inputValue(), tile);

    const job = await post('jobs', {
      mode: 'C', params: { a: 0, b: 24, towerCount: 4, towerTiles: 24, layers: 0 }, seed: 41, count: 2
    });
    await page.goto(base + '#progress/' + job.id);
    await page.waitForURL('**/#review/' + job.id);
    const state = await getState();
    const candidates = state.jobs.find(j => j.id === job.id).candidates;
    assert.equal(candidates.length, 2);
    for (const c of candidates) await page.locator('[data-export-pick="' + c.id + '"]').click();
    await page.locator('[data-action=export-preview]').click();
    const panel = page.locator('#sync-panel');
    const target = key => panel.locator('[data-sync-target="' + key + '"]');
    const preview = panel.locator('[data-action=sync-preview]');
    const confirm = panel.locator('[data-action=sync-confirm]');
    const cancel=panel.locator('[data-action=cancel-sync]');
    assert.equal(await panel.getByText('预览同步',{exact:true}).count(),0);
    const selected = page.locator('[data-export-check="' + candidates[1].id + '"]');
    await panel.waitFor();
    const syncHeading = panel.locator('summary');
    assert.equal(await syncHeading.innerText(), '同步到模板库');
    assert.ok(await panel.evaluate(el => el.open));
    assert.equal(await target('template').locator('..').locator('strong').innerText(), '模板仓');
    assert.equal(await target('tile').locator('..').locator('strong').innerText(), 'Tile 仓（关卡编辑器）');
    assert.equal(await target('template').isChecked(), false);
    assert.ok(await target('tile').isChecked());
    await target('tile').uncheck();
    assert.ok(await preview.isDisabled());
    await target('template').check();
    await target('tile').check();
    await selected.uncheck();
    const first = await clickRequest(preview, 'sync-preview');
    assert.equal(first.rows.length, 2);
    assert.ok(first.rows.every(r => r.status === 'create'));
    await panel.locator('[data-sync-status=create]').first().waitFor();
    assert.ok(await panel.locator('#sync-dialog').isVisible());
    await cancel.click();
    assert.equal(await confirm.isVisible(),false);
    await syncHeading.click();await syncHeading.click();
    assert.ok(await target('tile').isChecked());
    await selected.check();
    const updated = await clickRequest(preview, 'sync-preview');
    assert.equal(updated.rows.length, 4);
    assert.deepEqual(await fs.readdir(template), []);
    assert.deepEqual(await fs.readdir(tile), []);

    const conflict = updated.rows.find(r => r.target === 'tile');
    const original = Buffer.from('file from another checkout');
    await cancel.click();
    await fs.writeFile(conflict.path, original);
    await clickRequest(preview, 'sync-preview');
    await panel.locator('[data-sync-status=conflict]').first().waitFor();
    const replace = panel.locator('#sync-replace');
    assert.equal(await replace.isChecked(), false);
    const receipt = await clickRequest(confirm, 'sync-confirm');
    assert.deepEqual([receipt.created, receipt.skipped, receipt.replaced], [3, 1, 0]);
    await panel.locator('[data-sync-status=skipped]').first().waitFor();
    assert.deepEqual(await fs.readFile(conflict.path), original);
    assert.deepEqual(receipt.folders.map(f => f.target).sort(), ['template', 'tile']);
    for (const folder of receipt.folders) {
      assert.equal(folder.path, folder.target === 'tile' ? tile : template);
      assert.ok(folder.token);
      await panel.locator('[data-action=open-sync-directory][data-target="' + folder.target + '"]').waitFor();
    }
    const invalid = await page.request.post(base + 'api/open-sync-directory', {
      data: { target: 'tile', token: 'invalid' }
    });
    assert.ok(invalid.status() >= 400 && invalid.status() < 500);

    await clickRequest(preview, 'sync-preview');
    await replace.check();
    const replaced = await clickRequest(confirm, 'sync-confirm');
    await panel.locator('[data-sync-status=replaced]').first().waitFor();
    assert.deepEqual([replaced.created, replaced.same, replaced.replaced], [0, 3, 1]);
    const backup = replaced.rows.find(r => r.status === 'replaced').backup;
    assert.ok(backup.startsWith(profile + path.sep));
    assert.deepEqual(await fs.readFile(backup), original);
    const names = [...new Set(updated.rows.map(r => r.name))].sort();
    assert.deepEqual((await fs.readdir(template)).sort(), names);
    assert.deepEqual((await fs.readdir(tile)).sort(), names);
    for (const name of names) {
      assert.deepEqual(await fs.readFile(path.join(template, name)), await fs.readFile(path.join(tile, name)));
    }

    // Crop results use a separate delivery view. Publishing updates its name registry
    // and triggers a new export preview during the next state poll.
    const raw = execFileSync(process.env.PYTHON || 'python3', ['-Bc', [
      'from board_codec import encode',
      'import sys',
      "board = {'towers': [], 'tiles': [dict(x=x, y=5, z=0, tile_id=-10) for x in (2, 8, 12)]}",
      "sys.stdout.buffer.write(encode(board, 'syncCrop'))"
    ].join('\n')], { cwd: path.join(root, 'scripts') });
    const imported = await post('import', { files: [{ name: 'syncCrop_m.bytes', data: raw.toString('base64') }] });
    const crop = await post('jobs', { mode: 'D', sourceIds: [imported.sources[0].id] });
    await page.goto(base + '#progress/' + crop.id);
    await page.waitForURL('**/#review/' + crop.id);
    await page.locator('.crop-results [data-export-check]').check();
    await page.locator('.crop-results [data-sim]').first().click();
    await page.locator('#original-search').waitFor();
    const levelSelect=page.locator('#original');
    await page.waitForFunction(()=>document.querySelector('#original')?.options.length===4);
    assert.equal(await levelSelect.inputValue(),'');
    const search=page.getByRole('searchbox',{name:'搜索原 LevelId'});
    await search.fill(' SOURCE1 ');
    assert.equal(await levelSelect.inputValue(),'source1');
    assert.equal(await levelSelect.locator('option').count(),3);
    await search.fill(' SOURCE ');
    assert.equal(await levelSelect.inputValue(),'');
    assert.ok(await page.locator('#inherit').isDisabled());
    await search.press('Enter');
    assert.ok(await levelSelect.evaluate(el=>document.activeElement===el));
    await levelSelect.selectOption('source1');
    await search.fill('no-such-id');
    assert.equal(await levelSelect.inputValue(),'');
    assert.ok(await levelSelect.isDisabled());
    assert.ok(await page.locator('#inherit').isDisabled());
    await search.fill('RCE2');
    assert.equal(await levelSelect.inputValue(),'source2');
    assert.equal(await levelSelect.locator('option').count(),1);
    await search.fill('');
    assert.equal(await levelSelect.locator('option').count(),4);
    assert.equal(await levelSelect.inputValue(),'source2');
    for(const width of [390,1370]){
      await page.setViewportSize({width,height:920});
      assert.ok(await page.locator('.lab').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    }
    await clickRequest(page.locator('#inherit'),'level-read');
    await page.locator('.original-picker').filter({hasText:'source2'}).waitFor();
    assert.equal(await page.locator('.copy-table [data-cell=code]').inputValue(),'1|1|100|0');
    await page.locator('#trials').fill('2');
    await clickRequest(page.locator('#run-sim'),'lab-start');
    await page.locator('.lab [role=status]').filter({hasText:'已完成'}).waitFor();
    assert.equal(await levelSelect.inputValue(),'source2');
    await page.locator('.workshop [data-action=close-board]').click();
    assert.ok(await target('tile').isChecked());
    assert.equal(await target('template').isChecked(), false);
    await page.locator('#export-dir').fill(tile);
    await page.locator('#export-files').getByText(/需要独立/).waitFor();
    assert.ok(await page.locator('[data-action=confirm-export]').isDisabled());
    await clickRequest(preview, 'sync-preview');
    await cancel.click();
    await page.locator('#export-dir').fill(path.join(tile,'another-local-folder'));
    await clickRequest(preview, 'sync-preview');
    assert.ok(await confirm.isEnabled());
    const cropReceipt = await clickRequest(confirm, 'sync-confirm');
    assert.equal(cropReceipt.created, 1);
    await page.waitForResponse(r => r.url().startsWith(base + 'api/state?since='));
    await panel.locator('[data-sync-status=created]').first().waitFor();
    assert.deepEqual(await fs.readdir(template).then(names => names.sort()), names);
    await page.goto(base+'#settings');
    await page.locator('#history-paths').fill(template);
    await page.locator('[name=namingC]').fill('pending');
    const panelBounds=()=>page.locator('.settings-grid').boundingBox();
    const before=await panelBounds();
    const scan=page.locator('#history-form button[type=submit]');
    const dialog=page.getByRole('dialog',{name:'扫描完成'});
    const report=await clickRequest(scan,'history');
    await dialog.waitFor();
    assert.ok(report.scanned>0);
    assert.equal(await dialog.locator('.history-summary strong').first().innerText(),String(report.scanned));
    await page.keyboard.press('Escape');
    await dialog.waitFor({state:'hidden'});
    assert.deepEqual(await panelBounds(),before);
    assert.equal(await page.locator('[name=namingC]').inputValue(),'pending');
    await page.locator('[data-action=show-history]').click();
    await dialog.getByRole('button',{name:'关闭'}).click();
    await fs.writeFile(path.join(template,'broken_m.bytes'),'invalid');
    await clickRequest(scan,'history');
    await dialog.getByText('无法读取 · 1 项').click();
    await dialog.getByText(/broken_m/).waitFor();
    await page.keyboard.press('Escape');
    assert.deepEqual(await panelBounds(),before);
    assert.deepEqual(errors, []);
    console.log('仓库设置、候选选取、双目标预览、跳过与备份替换、裁剪模式回执均已验证。');
  } finally {
    try {
      if (browser) await browser.close();
    } finally {
      if (server.exitCode === null && server.signalCode === null) {
        const stopped = once(server, 'exit');
        server.kill('SIGTERM');
        await stopped;
      }
      await fs.rm(temp, { recursive: true, force: true });
    }
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
