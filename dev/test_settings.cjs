'use strict';
const { JSDOM, VirtualConsole } = require('jsdom'),
  assert = require('node:assert/strict'),
  fs = require('node:fs'),
  readline = require('node:readline'),
  cp = require('node:child_process');
const read = (f) => fs.readFileSync('pages/settings/' + f, 'utf8');
const errors = [],
  v = new VirtualConsole().on('jsdomError', (e) => {
    errors.push(e);
    console.error(e);
  });
const dom = new JSDOM(read('index.html'), {
  url: 'https://example.invalid/',
  runScripts: 'outside-only',
  virtualConsole: v,
});
const w = dom.window,
  d = w.document;
w.matchMedia = () => ({ matches: false });
w.HTMLDialogElement.prototype.showModal = function () {
  this.open = true;
};
w.HTMLDialogElement.prototype.close = function () {
  this.open = false;
  this.dispatchEvent(new w.Event('close'));
};
const proc = cp.spawn('python', ['-X', 'utf8', '-u', '-m', 'dev.ui_fixture'], {
  stdio: ['pipe', 'pipe', 'inherit'],
  windowsHide: true,
});
const pending = [],
  log = [];
let state;
proc.on('exit', (code) => {
  if (code !== 0) process.exitCode = 1;
});
proc.on('error', (error) => {
  console.error(error);
  process.exitCode = 1;
});
readline.createInterface({ input: proc.stdout }).on('line', (line) => {
  let r = JSON.parse(line);
  if (r.data?.revision) state = r.data;
  pending.shift()(r);
});
function ask(body) {
  log.push(body);
  return new Promise((resolve) => {
    pending.push(resolve);
    proc.stdin.write(JSON.stringify(body) + '\n');
  });
}
w.AstrBotPluginView = {
  ready: async () => {},
  apiGet: () => ask({}),
  apiPost: (url, body) => ask(body),
};
const $ = (s) => d.querySelector(s),
  all = (s) => [...d.querySelectorAll(s)],
  click = (s) => {
    const el = $(s);
    assert.ok(el, 'missing ' + s);
    assert.ok(!el.disabled, 'disabled ' + s);
    el.click();
  },
  change = (s, value, event = 'change') => {
    const el = $(s);
    assert.ok(el, 'missing ' + s);
    el.value = value;
    assert.equal(el.value, value, s);
    el.dispatchEvent(new w.Event(event, { bubbles: true }));
  };
const settle = async () => {
  for (let i = 0; i < 1000; i++) {
    await new Promise((r) => setTimeout(r, 5));
    if (!pending.length && !$('#workspace').inert) break;
  }
  assert.equal(pending.length, 0);
  assert.equal(errors.length, 0);
  if ($('#notice').classList.contains('error')) throw Error($('#notice').textContent);
};
const groupId = (n) => 'qq:GroupMessage:' + n,
  sourcesFor = (n) =>
    state.sources
      .filter((s) => state.config['src_' + s.key].targets.includes(groupId(n)))
      .map((s) => s.key),
  paused = (n) => state.config.paused_targets.includes(groupId(n)),
  feed = (n) => state.feeds[0].targets.includes(groupId(n));

const input = (s, x) => change(s, x, 'input');
const clickText = (s, x) => {
  const e = all(s).find((b) => b.textContent.trim() === x);
  assert.ok(e, 'Missing ' + x + ' in ' + s + ' actual ' + $(s)?.parentElement.textContent);
  assert.ok(!e.disabled);
  e.click();
};
const go = async (tab) => {
  click('[data-tab=' + tab + ']');
  await settle();
};
const count = async () => (await ask({ action: 'sends' })).data.count;
async function run() {
  w.eval(
    all('script[src]')
      .map((el) => read(el.getAttribute('src').slice(2)))
      .join('\n'),
  );
  await settle();
  assert.equal($('#groupTotal').textContent, '62');
  assert.equal($('#otherTotal').textContent, '1');
  assert.equal(all('.session-item').length, 40);
  assert.equal($('#sessionRows strong').textContent, '读报 <群>');
  assert.equal($('[data-switch="0"]').checked, true);
  assert.equal($('[data-plan="0"]').value, 'news-ai');
  assert.equal($('[data-plan="1"]').value, 'all');
  console.log('initial ok');
  // 仅改时间不应给未订阅的群创建暂停的订阅项。
  click('[data-settings="2"]');
  change('#drawerMode', 'fixed');
  change('#drawerTime', '07:15');
  click('#saveDrawer');
  await settle();
  assert.deepEqual(sourcesFor(102), []);
  assert.ok(!paused(102));
  assert.equal(state.ui.rules[groupId(102)].time, '07:15');
  click('#undo');
  await settle();

  const draw = (n) => click('[data-settings="' + n + '"]'),
    pick = (n) => click('[data-pick-row="' + n + '"]');
  const rule = (n) => state.ui.rules?.[groupId(n)] || {};
  pick(0);
  pick(1);
  click('#batchGroup');
  input('#groupName', '技术 <组>');
  click('#saveGroup');
  await settle();
  assert.deepEqual(state.ui.groups, [{ name: '技术 <组>', targets: [groupId(100), groupId(101)] }]);
  assert.deepEqual(sourcesFor(101), []);
  click('#manageGroups');
  click('#newGroup');
  input('#groupName', '读者');
  click('#groupPick');
  await settle();
  assert.ok($('#picker').open);
  input('#find', '技术讨论组');
  assert.equal(all('#choices label').length, 1);
  click('#choices input');
  click('#apply');
  click('#saveGroup');
  await settle();
  assert.deepEqual(state.ui.groups[1].targets, [groupId(103)]);
  change('#groupFilter', 'g0');
  assert.equal(all('.session-item').length, 2);
  click('#pickAll');
  click('#batchGroup');
  click('#groupBody input[value="1"]');
  click('#joinGroups');
  await settle();
  assert.deepEqual(state.ui.groups[1].targets, [groupId(103), groupId(100), groupId(101)]);
  assert.equal(all('.session-item').length, 2);
  click('#manageGroups');
  click('[data-edit-group="1"]');
  click('[data-remove-member="0"]');
  input('#groupName', '技术 <组>');
  assert.ok($('#saveGroup').disabled);
  input('#groupName', '读者群');
  click('#saveGroup');
  await settle();
  assert.deepEqual(state.ui.groups[1].targets, [groupId(100), groupId(101)]);
  click('#manageGroups');
  click('[data-edit-group="1"]');
  click('#removeGroup');
  click('#removeGroup');
  await settle();
  assert.equal(state.ui.groups.length, 1);
  click('#undo');
  await settle();
  assert.equal(state.ui.groups.length, 2);
  change('#groupFilter', '*');
  assert.equal($('#sessionCount').textContent.includes('60'), true);
  change('#groupFilter', 'g0');
  console.log('groups, search, picker, rename, multi-assign, remove, revert ok');
  click('#managePlans');
  click('#newPlan');
  input('#planName', '方案1');
  click('[data-source-choice="0"]');
  click('[data-source-choice="1"]');
  click('#applySession');
  await settle();
  draw(0);
  assert.ok($('#sessionDrawer').open);
  assert.equal($('#drawerEnabled').checked, true);
  change('#drawerPlan', 'mine:0');
  click('#drawerSync');
  change('#drawerMode', 'digest');
  change('#drawerTime', '08:35');
  change('#quietMode', 'delay');
  change('#quietStart', '07:00');
  assert.ok($('#saveDrawer').disabled);
  change('#quietStart', '23:00');
  click('#drawerGroups input[value="读者群"]');
  click('#saveDrawer');
  await settle();
  assert.deepEqual(rule(100), {
    plan: '方案1',
    mode: 'digest',
    time: '08:35',
    quiet: { start: '23:00', end: '07:00', action: 'delay' },
  });
  assert.deepEqual(state.ui.groups[1].targets, [groupId(101)]);
  assert.equal($('[data-plan="0"]').value, 'sync:0');
  assert.match($('.row-clock').textContent, /早报 08:35/);
  click('.row-clock');
  await settle();
  assert.match($('#managerBody').textContent, /合并早报/);
  assert.match($('#managerBody').textContent, /延后发送/);
  click('#closeManager');
  draw(0);
  click('#previewDigest');
  await settle();
  assert.match($('#managerTitle').textContent, /每日早报/);
  assert.match($('#managerBody').textContent, /读报/);
  clickText('#managerActions button', '测试推送');
  assert.match($('#managerBody').textContent, /qq:GroupMessage:100/);
  assert.equal(await count(), 0);
  click('#closeManager');
  click('#closeDrawer');
  draw(1);
  assert.equal($('#drawerEnabled').checked, false);
  change('#drawerPlan', 'mine:0');
  click('#saveDrawer');
  await settle();
  assert.ok(paused(101));
  assert.deepEqual(sourcesFor(101), ['news60s', 'ai']);
  assert.equal(rule(101).plan, undefined);
  click('#managePlans');
  click('[data-my-plan="0"]');
  assert.match($('#sessionHint').textContent, /同步至 1/);
  input('#planName', '方案2');
  click('[data-source-choice="2"]');
  click('#applySession');
  await settle();
  assert.equal(rule(100).plan, '方案2');
  assert.deepEqual(sourcesFor(100), ['news60s', 'ai', 'epic']);
  assert.deepEqual(sourcesFor(101), ['news60s', 'ai']);
  assert.equal(rule(100).time, '08:35');
  change('[data-plan="1"]', 'sync:0');
  await settle();
  assert.ok(paused(101));
  assert.equal(rule(101).plan, '方案2');
  click('#pickAll');
  click('#batchSettings');
  assert.ok($('#saveDrawer').disabled);
  change('#quietMode', 'skip');
  click('#saveDrawer');
  await settle();
  assert.equal(rule(100).time, '08:35');
  assert.equal(rule(101).time, undefined);
  assert.equal(rule(101).quiet.action, 'skip');
  assert.ok(paused(101));
  click('#pickAll');
  click('#batchSettings');
  change('#drawerMode', 'fixed');
  change('#drawerTime', '11:05');
  click('#saveDrawer');
  await settle();
  assert.ok(paused(101));
  assert.equal(rule(101).plan, '方案2');
  assert.equal(rule(100).time, '11:05');
  assert.equal(rule(101).time, '11:05');
  assert.equal(rule(101).quiet.action, 'skip');
  click('#undo');
  await settle();
  assert.equal(rule(101).time, undefined);
  draw(1);
  click('#drawerChoices input[value="src_epic"]');
  assert.ok($('#syncLine').hidden);
  click('#saveDrawer');
  await settle();
  assert.equal(rule(101).plan, undefined);
  assert.ok(paused(101));
  draw(1);
  click('#drawerEnabled');
  click('#drawerAll');
  click('#saveDrawer');
  await settle();
  assert.equal(sourcesFor(101).length, 12);
  assert.ok(feed(101));
  assert.ok(!paused(101));
  click('.today-count');
  await settle();
  assert.ok($('#historyDelivery'));
  await go('targets');
  assert.equal(await count(), 0);
  console.log('drawer, link/copy sync, paused state, time, quiet, preview, counts ok');

  await go('settings');
  click('#exportBackup');
  await settle();
  assert.ok($('#backupJSON'));
  const out = $('#backupJSON').value,
    dump = JSON.parse(out);
  assert.equal(dump.plugin, 'astrbot_plugin_feed_hub');
  assert.equal(dump.config.shortlink_api_key, undefined);
  assert.equal(dump.config.src_game.rawg_api_key, undefined);
  assert.deepEqual(dump.ui, state.ui);
  click('#closeArchive');
  await go('targets');
  click('[data-switch="0"]');
  await settle();
  assert.ok(paused(100));
  const before = state.revision;
  await go('settings');
  click('#importBackup');
  input('#backupPaste', 'bad');
  click('#checkBackup');
  await settle();
  assert.match($('#archiveHint').textContent, /JSON/);
  assert.ok($('#restoreBackup').hidden);
  input('#backupPaste', out);
  click('#checkBackup');
  await settle();
  assert.match($('#backupReport').textContent, /分组2 → 2/);
  assert.equal(state.revision, before);
  input('#backupPaste', out + ' ');
  assert.ok($('#restoreBackup').hidden);
  click('#checkBackup');
  await settle();
  click('#restoreBackup');
  await settle();
  assert.ok(!paused(100));
  assert.equal(rule(100).plan, '方案2');
  assert.deepEqual(state.ui, dump.ui);
  click('#undo');
  await settle();
  assert.ok(paused(100));
  assert.equal(state.revision, before);
  console.log('JSON backup, validation, preview, invalidate, restore & undo ok');
  console.log('Passed UI workflow. Requests', log.length, 'errors', errors.length);
}
run()
  .catch((e) => {
    console.error(e);
    console.error(
      'last',
      log.slice(-3).map((x) => x.action),
      $('#notice')?.textContent,
      $('#managerHint')?.textContent,
      $('#sessionHint')?.textContent,
    );
    process.exitCode = 1;
  })
  .finally(() => {
    proc.stdin.end();
    dom.window.close();
  });
