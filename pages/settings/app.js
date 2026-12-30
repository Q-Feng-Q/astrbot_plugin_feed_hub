'use strict';
if (!document.documentElement.dataset.theme)
  document.documentElement.dataset.theme = window.matchMedia('(prefers-color-scheme: dark)').matches
    ? 'dark'
    : 'light';
const $ = (id) => document.getElementById(id);
const esc = (value) =>
  String(value ?? '').replace(
    /[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
const lines = (text) => [
  ...new Set(
    text
      .split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean),
  ),
];
const copy = (value) => JSON.parse(JSON.stringify(value));
const marks = ['报', 'AI', 'EP', 'IT', '榜', '金', '抖', '书', 'B', '微', '番', '游'];
let api,
  state,
  dirty = false,
  busy = false,
  tab = 'targets',
  query = '',
  filter = '';
let bindings = [],
  expanded = new Set(),
  bulk = { targets: [] },
  chosen = new Set();
let picker,
  directory = [],
  groupCache;
const scheduleModes = new WeakMap();
const storedSecrets = new WeakSet();
function clockTime(plan) {
  const match = /^(\d{1,2}) (\d{1,2}) \* \* \*$/.exec(plan);
  return match && +match[1] < 60 && +match[2] < 24
    ? match[2].padStart(2, '0') + ':' + match[1].padStart(2, '0')
    : '';
}
function scheduleField(obj) {
  const value = obj.schedule;
  const mode =
    scheduleModes.get(obj) ||
    (!value ? 'inherit' : value === 'off' ? 'off' : clockTime(value) ? 'daily' : 'cron');
  const options = [
    ['inherit', '跟随默认计划'],
    ['off', '仅手动获取'],
    ['daily', '每天定时'],
    ['cron', '自定义 Cron'],
  ];
  const ref = bind(obj, 'schedule', 'mode');
  let editor = '';
  if (mode === 'daily') {
    editor = `<input aria-label="每日发送时间" type="time" data-ref="${bind(obj, 'schedule', 'clock')}" value="${clockTime(value)}" required>`;
  } else if (mode === 'cron') {
    editor = `<input aria-label="自定义 Cron" type="text" data-ref="${bind(obj, 'schedule', 'cron')}" value="${esc(value)}" placeholder="0 9 * * *" required>`;
  }
  return `<div class="field wide"><label for="f${ref}">推送计划</label>
    <div class="schedule"><select id="f${ref}" data-ref="${ref}">${options.map(([key, text]) => '<option value="' + key + '" ' + (mode === key ? 'selected' : '') + '>' + text + '</option>').join('')}</select>${editor}</div>
    <small>${mode === 'cron' ? '按分、时、日、月、周填写。例如 0 9,18 * * * 每天 9 点和 18 点发送。' : mode === 'inherit' ? '在通用设置中修改每日源时间和实时源计划。' : mode === 'off' ? '保留订阅名单，停止自动推送。' : '按 AstrBot 服务器时间发送。'}</small></div>`;
}
function notice(message = '', error = false) {
  $('notice').textContent = message;
  $('notice').hidden = !message;
  $('notice').className = error ? 'error' : '';
}
function changed() {
  dirty = true;
  $('save').hidden = false;
  $('save').disabled = false;
  $('save').textContent = '保存更改 •';
  notice();
  summary();
}
function summary() {
  if (tab === 'history') {
    $('summary').textContent = '运营记录 · 最近 72 小时 · 本地时间';
    return;
  }
  if (tab === 'targets' && !dirty) {
    $('summary').textContent = state.config.push_enabled
      ? '首次开启默认全选 · 开关和方案自动保存'
      : '主动推送已暂停 · 会话设置仍会保存';
    return;
  }
  const enabled = state.sources.filter((s) => state.config['src_' + s.key].enabled).length;
  const rss = state.feeds.filter((f) => f.enabled).length;
  $('summary').textContent =
    enabled +
    ' / ' +
    state.sources.length +
    ' 个资讯源已启用 · ' +
    rss +
    ' 个 RSS 已启用' +
    (!state.config.push_enabled ? ' · 主动推送已暂停' : '');
}
function bind(obj, key, type) {
  return bindings.push({ obj, key, type }) - 1;
}
function toggle(obj, key, label, short = false) {
  return `<label class="switch"><input type="checkbox" role="switch" aria-label="${esc(label)}" data-ref="${bind(obj, key, 'bool')}" ${obj[key] ? 'checked' : ''}><span>${short ? (obj[key] ? '已启用' : '已关闭') : esc(label)}</span></label>`;
}
function field(obj, key, label, spec = {}, hint = '', wide = false) {
  if (key === 'schedule') return scheduleField(obj);
  const value = obj[key],
    type = spec.type || 'string';
  if (type === 'bool') return toggle(obj, key, label);
  const id = bind(obj, key, type),
    ref = 'data-ref="' + id + '" id="f' + id + '"';
  const isSecret = key.endsWith('_api_key');
  if (isSecret && value === null) storedSecrets.add(obj);
  let control;
  if (spec.options) {
    control =
      '<select ' +
      ref +
      '>' +
      spec.options
        .map((opt) => `<option ${value === opt ? 'selected' : ''}>${esc(opt)}</option>`)
        .join('') +
      '</select>';
  } else if (type === 'list') {
    control = `<textarea ${ref} rows="3" placeholder="${key === 'targets' ? '群号或完整会话，每行一个' : '每行一项'}">${esc(value.join('\n'))}</textarea>`;
  } else {
    const inputType = isSecret
      ? 'password'
      : type === 'int'
        ? 'number'
        : key === 'daily_push_time'
          ? 'time'
          : 'text';
    const bounds = spec.slider || { min: 1, max: 100 };
    const limit = type === 'int' ? `min="${bounds.min}" max="${bounds.max}" step="1" required` : '';
    const placeholder =
      value === null
        ? '已配置，留空保留原值'
        : key === 'schedule'
          ? '默认计划 · off · 0 9 * * *'
          : '';
    control = `<input ${ref} type="${inputType}" value="${esc(value)}" ${limit} placeholder="${placeholder}" autocomplete="off" ${key === 'group_platform' ? 'list="adapters"' : key === 'llm_provider_id' ? 'list="providers"' : ''}>`;
  }
  if (key === 'group_platform')
    control +=
      '<datalist id="adapters">' +
      state.platforms.map((p) => '<option value="' + esc(p) + '"></option>').join('') +
      '</datalist>';
  if (key === 'llm_provider_id')
    control +=
      '<datalist id="providers">' +
      state.providers.map((id) => '<option value="' + esc(id) + '"></option>').join('') +
      '</datalist>';
  const button =
    key === 'targets'
      ? `<button data-pick="${id}">选择会话</button>`
      : value === null
        ? `<button data-clear="${id}">清除密钥</button>`
        : '';
  return `<div class="field ${wide ? 'wide' : ''}"><div class="slot"><label for="f${id}">${esc(label)}</label>${button}</div>${control}${hint ? '<small>' + esc(hint) + '</small>' : ''}</div>`;
}
function dest(obj) {
  return field(
    obj,
    'targets',
    '推送会话',
    { type: 'list' },
    '完整会话每行一个，多个群号可用逗号分隔。留空时不推送。',
    true,
  );
}
function globalField(key, hint = '', wide = false) {
  const spec = state.schema[key];
  return field(state.config, key, spec.description, spec, hint, wide);
}
function dailyPlan(source) {
  const opts = state.config['src_' + source.key];
  if (!opts.enabled) return '已关闭';
  if (!state.config.push_enabled) return '推送已暂停';
  if (opts.schedule)
    return opts.schedule === 'off'
      ? '仅手动'
      : clockTime(opts.schedule)
        ? '每天 ' + clockTime(opts.schedule)
        : opts.schedule;
  if (source.cadence !== 'daily') return state.config.hot_push_cron || '仅手动';
  const time = state.config.daily_push_time;
  if (!time) return '仅手动';
  const [h, m] = time.split(':').map(Number);
  const offset = state.sources.filter((s) => s.cadence === 'daily').indexOf(source);
  const n = (h * 60 + m + offset) % 1440;
  return '每天 ' + [Math.floor(n / 60), n % 60].map((x) => String(x).padStart(2, '0')).join(':');
}
function sourceDetail(s, opts) {
  const spec = state.schema['src_' + s.key].items;
  const hints = {
    schedule: '留空沿用默认计划，off 仅手动，或填写五段 Cron。',
    llm_provider_id: '留空使用默认模型。',
    rawg_api_key: '查询即将发售的游戏需要此密钥。',
  };
  return (
    Object.entries(spec)
      .filter(([k]) => !['targets', 'enabled'].includes(k))
      .map(([k, v]) => field(opts, k, v.description, v, hints[k]))
      .join('') + dest(opts)
  );
}
function rssDetail(f, i) {
  const overrides = Object.keys(f.filters || {});
  return (
    field(f, 'name', '订阅名称') +
    field(f, 'url', 'RSS / Atom 地址') +
    dest(f) +
    field(f, 'keywords', '包含关键词', { type: 'list' }, '命中任意词即可，留空接收全部。') +
    field(f, 'exclude', '屏蔽词', { type: 'list' }, '优先排除含任一屏蔽词的内容。') +
    `<div class="wide">
      <div class="slot"><button data-rules="${i}">按会话设置过滤词</button>
      <small>${overrides.length ? overrides.length + ' 个会话有单独设置' : '所有会话沿用订阅设置'}</small></div>
      ${overrides.map((umo, j) => `<div class="slot"><small>${esc(umo)}</small><button data-reset="${i},${j}">恢复通用过滤</button></div>`).join('')}
    </div>` +
    `<div class="wide"><button class="danger" data-remove="${i}">删除订阅</button></div>`
  );
}
function allRows() {
  return [
    ...state.sources.map((s) => ({
      key: 'src_' + s.key,
      s,
      obj: state.config['src_' + s.key],
      name: s.name,
    })),
    ...state.feeds.map((obj) => ({ key: 'rss:' + obj.key, obj, name: obj.name || '新订阅' })),
  ];
}
function renderList() {
  const rss = tab === 'feeds',
    cfg = state.config;
  const items = rss ? state.feeds : state.sources;
  $('controls').innerHTML =
    `<div class="tools">
    <input id="search" type="search" placeholder="搜索名称或会话" aria-label="搜索" value="${esc(query)}">
    <select id="filter" aria-label="按状态筛选"><option value="">全部状态</option><option value="on">已启用</option><option value="off">已关闭</option><option value="empty">未设会话</option></select>
    <div class="actions">${rss ? toggle(cfg, 'rss_enabled', 'RSS 轮询') + '<button id="add">＋ 添加订阅</button>' : toggle(cfg, 'push_enabled', '主动推送')}</div>
  </div>` +
    (rss
      ? `<p>每 ${esc(cfg.rss_poll_interval)} 秒检查一次 · 待发送 ${state.pending} 条 · 首次读取只记录已有文章</p><br>`
      : '');
  $('filter').value = filter;
  $('content').innerHTML =
    items
      .map((s, i) => {
        const obj = rss ? s : cfg['src_' + s.key],
          name = s.name || '新订阅';
        const health = rss && s.key && state.feed_status[s.key];
        const last = health?.checked?.replace('T', ' ').slice(5, 16);
        const rssPlan = !obj.enabled
          ? '已关闭'
          : !cfg.rss_enabled || !cfg.push_enabled
            ? '已暂停'
            : !obj.targets.length
              ? '未开始'
              : !last
                ? '等待首次读取'
                : health.failed
                  ? '抓取失败'
                  : '读取成功';
        const plan = rss ? rssPlan : dailyPlan(s);
        const note = rss
          ? s.url.split('/')[2]?.split('@').pop() || '填写订阅地址'
          : s.category + ' · /' + s.command;
        const open = expanded.has(obj);
        return `<article class="${obj.enabled ? '' : 'off'}" data-index="${i}">
      <div class="row"><button class="details" data-expand="${i}" aria-expanded="${open}">
        <span class="identity"><span class="badge tone${rss ? 2 : i % 4}">${rss ? 'RSS' : marks[i] || '讯'}</span>
        <span><strong>${esc(name)}</strong><small>${esc(note)}</small></span></span>
        <span class="plan ${plan === '抓取失败' ? 'warn' : ''}">${esc(plan)}${last ? '<small>' + esc(last) + '</small>' : ''}</span><span class="count ${obj.targets.length ? '' : 'none'}">${obj.targets.length ? obj.targets.length + ' 个会话' : '未设会话'}</span>
        <span class="chevron">⌄</span></button>${toggle(obj, 'enabled', '启用' + name, true)}</div>
      ${open ? '<div class="detail"><div class="grid">' + (rss ? rssDetail(obj, i) : sourceDetail(s, obj)) + '</div></div>' : ''}
    </article>`;
      })
      .join('') +
    `<div id="empty" class="box empty"><h2>${items.length ? '没有匹配的来源' : '还没有 RSS 订阅'}</h2>
    <p>${items.length ? '试试其他名称或筛选条件。' : '点击“添加订阅”，填入订阅地址并指定接收会话。'}</p></div>`;
  filterList();
}
function filterList() {
  let visible = 0;
  const rows =
    tab === 'sources'
      ? allRows().slice(0, state.sources.length)
      : allRows().slice(state.sources.length);
  for (const article of document.querySelectorAll('article')) {
    const { obj, name, s } = rows[article.dataset.index];
    const matches = [name, s?.command, ...obj.targets]
      .join(' ')
      .toLowerCase()
      .includes(query.toLowerCase());
    article.hidden =
      !matches ||
      (filter === 'empty' ? obj.targets.length > 0 : filter && (filter === 'on') !== obj.enabled);
    if (!article.hidden) visible++;
  }
  $('empty').hidden = visible > 0;
}
function settingsPage() {
  const sections = [
    [
      '功能开关',
      ['push_enabled', 'rss_enabled', 'enable_get_commands', 'llm_tool_enabled', 'enable_dedup'],
    ],
    [
      '时间与输出',
      [
        'daily_push_time',
        'hot_push_cron',
        'rss_poll_interval',
        'list_top_n',
        'render_timeout',
        'request_timeout',
      ],
    ],
    ['数据接口', ['api_base_url', 'ai_rss_url', 'api_fallback_hosts']],
    [
      '短链服务',
      [
        'shortlink_api_base',
        'shortlink_api_key',
        'shortlink_domain',
        'shortlink_valid_days',
        'shortlink_timeout',
      ],
    ],
  ];
  const hints = {
    daily_push_time: '使用服务器时间，三个每日源依次错开一分钟。',
    hot_push_cron: '留空仅手动获取，或填五段 Cron。',
    shortlink_valid_days: '设为 0 表示永久有效。',
  };
  $('content').innerHTML =
    sections
      .map(
        ([title, keys]) => `<div class="box"><h2>${title}</h2>
    <div class="grid">${keys.map((k) => globalField(k, hints[k], k === 'api_fallback_hosts')).join('')}</div></div>`,
      )
      .join('') +
    `<details class="box platform-options"><summary>高级设置 · 群号对应的平台</summary>${globalField('group_platform', '仅填写群号时使用。留空自动匹配唯一的 QQ 平台，完整会话无需设置。', true)}</details>`;
}
const historyPanel = createHistoryPanel({ $, esc, request });
const sessions = createSessionPanel({
  $,
  esc,
  config: () => state.config,
  allRows,
  normalize,
  dailyPlan,
  quick,
  notice,
});
let bulkOpen = false;
function targetsPage() {
  const rows = allRows();
  if (dirty) {
    $('content').innerHTML =
      '<div class="box pending-draft"><h2>其他栏目有未保存的更改</h2><p>群聊推送会自动保存。请先保存更改，或刷新放弃草稿，再调整会话。</p><button class="primary" id="saveDraft">保存并继续</button></div>';
    $('saveDraft').onclick = () => sync(true);
    return;
  }
  const newTargets = bind(sessions.entry, 'targets', 'list');
  $('content').innerHTML =
    sessions.page(newTargets, state.platforms) +
    `
    <details id="bulkOptions" class="box" ${bulkOpen ? 'open' : ''}>
    <summary>高级设置 · 批量增减来源</summary>
    <p>仅增减勾选的来源，保留各会话的其他订阅。添加到新会话时会直接开启推送。</p>
    <div class="grid">${dest(bulk)}</div>
    <div class="slot"><h3>选择来源</h3><button id="selectAll">全选 / 取消全选</button></div>
    <div class="checks">${rows.map(({ obj, name }, i) => `<label><input type="checkbox" data-choose="${i}" ${chosen.has(obj) ? 'checked' : ''}> ${esc(name)}</label>`).join('')}</div>
    <div class="actions"><button data-bulk="add">添加到所选来源</button><button class="danger" data-bulk="remove">从所选来源移除</button></div></details>`;
  $('bulkOptions').ontoggle = ({ target }) => {
    if (target.isConnected) bulkOpen = target.open;
  };
  sessions.drawList();
  if (!groupCache)
    readGroups().catch(() => {
      /* 名称不可用时仍显示完整会话。 */
    });
}
function readGroups() {
  if (!groupCache) {
    const pending = request('apiPost', { action: 'groups' })
      .then((result) => {
        if (groupCache === pending) {
          sessions.setDirectory(result);
          if (result.failed) groupCache = null;
        }
        return result;
      })
      .catch((error) => {
        if (groupCache === pending) {
          sessions.setDirectory({ groups: [], recent: [], failed: 1 });
          groupCache = null;
        }
        throw error;
      });
    groupCache = pending;
  }
  return groupCache;
}
function render() {
  bindings = [];
  historyPanel.stop();
  $('save').hidden = ['targets', 'history'].includes(tab) && !dirty;
  $('reload').textContent = tab === 'history' ? '刷新记录' : '刷新';
  summary();
  $('controls').innerHTML = '';
  document
    .querySelectorAll('[data-tab]')
    .forEach((b) => b.setAttribute('aria-pressed', b.dataset.tab === tab));
  if (tab === 'settings') settingsPage();
  else if (tab === 'targets') targetsPage();
  else if (tab === 'history') historyPanel.render();
  else renderList();
}

async function request(method, body = {}) {
  const result = await api[method]('settings', copy(body));
  if (!result || result.status === 'error' || result.ok === false)
    throw new Error(result?.message || result?.error || '无法读取设置，请重新加载。');
  return result.status === 'ok' ? result.data : result;
}
function normalize(t) {
  t = String(t).trim();
  const platform =
    state.config.group_platform.trim() || (state.platforms.length === 1 ? state.platforms[0] : '');
  return platform && /^[1-9]\d*$/.test(t) ? platform + ':GroupMessage:' + t : t;
}
const ruleFields = [
  ['keywords', $('ownKeywords'), $('ruleKeywords')],
  ['exclude', $('ownExclude'), $('ruleExclude')],
];
let ruleDraft;
function showRuleSession() {
  const id = $('ruleSession').value;
  const override = ruleDraft.filters[id] || {};
  for (const [key, enabled, editor] of ruleFields) {
    enabled.checked = Array.isArray(override[key]);
    editor.disabled = !enabled.checked;
    editor.value = (override[key] || ruleDraft.feed[key]).join('\n');
  }
}
function openRules(feed) {
  const ids = [...new Set(feed.targets.map(normalize))];
  if (
    !ids.length ||
    ids.some((id) => !/^[^:\s]+:(GroupMessage|FriendMessage|OtherMessage):\S+$/.test(id))
  ) {
    notice('请先选择接收会话。使用纯群号时，需要能确定对应的 QQ 平台。', true);
    return;
  }
  ruleDraft = { feed, filters: copy(feed.filters || {}) };
  $('ruleSession').replaceChildren(...ids.map((id) => new Option(id, id)));
  showRuleSession();
  $('rules').showModal();
}
for (const [key, enabled, editor] of ruleFields) {
  enabled.onchange = () => {
    const id = $('ruleSession').value;
    const draft = (ruleDraft.filters[id] ||= {});
    if (enabled.checked) draft[key] = [...ruleDraft.feed[key]];
    else delete draft[key];
    if (!Object.keys(draft).length) delete ruleDraft.filters[id];
    showRuleSession();
    if (enabled.checked) editor.focus();
  };
  editor.oninput = () => {
    ruleDraft.filters[$('ruleSession').value][key] = lines(editor.value);
  };
}
$('ruleSession').onchange = showRuleSession;
$('cancelRules').onclick = () => $('rules').close();
$('rules').onclose = () => {
  ruleDraft = null;
};
$('applyRules').onclick = () => {
  ruleDraft.feed.targets = [...new Set(ruleDraft.feed.targets.map(normalize))];
  ruleDraft.feed.filters = ruleDraft.filters;
  $('rules').close();
  changed();
  render();
};
async function quick(change, message, after = sessions.clearPicks) {
  if (busy || dirty) return;
  busy = true;
  const dialog = document.querySelector('dialog[open]');
  if (dialog) dialog.inert = true;
  $('workspace').inert = true;
  $('reload').disabled = true;
  notice('正在保存…');
  try {
    const result = await request('apiPost', {
      action: 'sessions',
      revision: state.revision,
      ...change,
    });
    if (!result?.revision || !result.config || !Array.isArray(result.feeds))
      throw new Error('未收到完整配置，请刷新确认。');
    const previous = allRows();
    const unchanged = result.revision === state.revision;
    state = result;
    const keep = (set) =>
      new Set(
        allRows()
          .filter((r, i) => set.has(previous[i]?.obj))
          .map((r) => r.obj),
      );
    expanded = keep(expanded);
    chosen = keep(chosen);
    after();
    render();
    notice(unchanged ? '当前设置已符合所选方案。' : message);
    if (state.undo_token) {
      const token = state.undo_token;
      const button = document.createElement('button');
      button.id = 'undoSessions';
      button.textContent = '撤销';
      button.onclick = () => quick({ action: 'undo_sessions', token }, '已撤销上一次会话修改。');
      $('notice').appendChild(button);
    }
  } catch (error) {
    const reason = error.message || '保存失败，请刷新后检查。';
    notice(reason, true);
    if ($('sessionEditor').open) {
      $('sessionHint').textContent = reason;
      $('sessionHint').className = 'warn';
    }
    if ($('copyPlan').open) $('copyHint').textContent = reason;
    sessions.drawList();
  } finally {
    if (dialog) dialog.inert = false;
    busy = false;
    $('workspace').inert = false;
    $('reload').disabled = false;
  }
}
function applyBulk(add) {
  if (!bulk.targets.length || !chosen.size) {
    notice('请先填写会话并勾选需要修改的来源。', true);
    return;
  }
  const items = allRows()
    .filter((r) => chosen.has(r.obj))
    .map((r) => r.key);
  quick(
    { mode: add ? 'add' : 'remove', targets: bulk.targets, items },
    '已更新所选会话的 ' + items.length + ' 个来源。',
    () => {
      sessions.clearPicks();
      chosen.clear();
      bulk.targets = [];
    },
  );
}
function showChoices() {
  const search = $('find').value.trim().toLowerCase();
  $('choices').innerHTML =
    directory
      .map(({ name, umo }, i) => {
        const kind = umo.includes(':FriendMessage:')
          ? '私聊'
          : umo.includes(':GroupMessage:')
            ? '群聊'
            : '会话';
        const label = name ? kind + ' · ' + name : kind;
        if (!(label + ' ' + umo).toLowerCase().includes(search)) return '';
        return `<label><input type="checkbox" data-choice="${i}" ${picker.added.has(umo) ? 'checked' : ''}> ${esc(label)}<small>${esc(umo)}</small></label>`;
      })
      .join('') || '<p>没有匹配的会话，可在群聊推送中手动添加群号或完整会话。</p>';
}
async function openPicker(ref) {
  const binding = bindings[ref];
  $('apply').textContent = binding.obj === sessions.entry ? '下一步，选择资讯' : '应用所选会话';
  const current = (picker = { binding, added: new Set(binding.obj.targets.map(normalize)) });
  $('find').value = '';
  $('picker').showModal();
  const choices = new Map();
  for (const value of current.added) choices.set(value, '');
  for (const { obj } of allRows())
    for (const value of obj.targets) choices.set(normalize(value), '');
  for (const id of state.config.paused_targets) choices.set(normalize(id), '');
  directory = Array.from(choices, ([umo, name]) => ({ umo, name }));
  showChoices();
  $('scan').textContent = '正在读取最近会话和 QQ 群…';
  try {
    const result = await readGroups();
    if (picker !== current) return;
    for (const g of [...result.recent, ...result.groups])
      choices.set(g.umo, g.name || choices.get(g.umo) || '');
    directory = Array.from(choices, ([umo, name]) => ({ umo, name }));
    $('scan').textContent =
      '共 ' +
      directory.length +
      ' 个会话，包含最近会话和已连接的 QQ 群。' +
      (result.failed ? '部分平台暂时不可用。' : '');
    showChoices();
  } catch {
    $('scan').textContent = '暂时无法获取群列表，可以选择已配置的会话。';
  }
}
$('find').oninput = showChoices;
$('choices').onchange = ({ target }) => {
  if (target.dataset.choice === undefined) return;
  const id = directory[target.dataset.choice].umo;
  if (target.checked) picker.added.add(id);
  else picker.added.delete(id);
};
$('close').onclick = () => $('picker').close();
$('picker').onclose = () => {
  picker = null;
};
$('apply').onclick = () => {
  const { obj, key } = picker.binding;
  obj[key] = [...picker.added];
  $('picker').close();
  if (obj === sessions.entry) {
    $('sessionInput').value = obj[key].join('，');
    if (obj[key].length) sessions.openNew();
    return;
  }
  if (obj !== bulk) changed();
  render();
};
function item(index) {
  return tab === 'feeds' ? state.feeds[index] : state.config['src_' + state.sources[index].key];
}
function handleInput({ target: el }) {
  if (el.id === 'search') {
    query = el.value;
    filterList();
    return;
  }
  if (el.id === 'filter') {
    filter = el.value;
    filterList();
    return;
  }
  const { choose, ref } = el.dataset;
  if (choose !== undefined) {
    const obj = allRows()[choose].obj;
    if (el.checked) chosen.add(obj);
    else chosen.delete(obj);
    return;
  }
  if (ref === undefined) return;
  const { obj, key, type } = bindings[ref];
  if (type === 'mode') {
    const mode = el.value;
    scheduleModes.set(obj, mode);
    if (mode === 'daily' || mode === 'cron') {
      if (!obj.schedule || obj.schedule === 'off' || (mode === 'daily' && !clockTime(obj.schedule)))
        obj.schedule = '0 9 * * *';
    } else obj.schedule = mode === 'off' ? 'off' : '';
    changed();
    render();
    return;
  }
  if (type === 'clock') {
    const [hour, minute] = el.value.split(':');
    obj[key] = el.value ? Number(minute) + ' ' + Number(hour) + ' * * *' : '';
  } else if (type === 'list') {
    if (obj === sessions.entry) {
      obj[key] = [...new Set(el.value.split(/[，,\s]+/).filter(Boolean))];
      return;
    }
    const values = lines(el.value);
    obj[key] =
      key === 'targets'
        ? [
            ...new Set(
              values.flatMap((v) =>
                /^[\d，,\s]+$/.test(v) ? v.split(/[,，\s]+/).filter(Boolean) : [v],
              ),
            ),
          ]
        : values;
  } else if (type === 'int') obj[key] = el.value === '' ? null : Number(el.value);
  else if (type === 'bool') obj[key] = el.checked;
  else if (key.endsWith('_api_key') && !el.value && storedSecrets.has(obj)) obj[key] = null;
  else obj[key] = el.value;
  if (obj !== bulk) changed();
  const article = el.closest('article');
  if (article) {
    if (key === 'targets') {
      const count = article.querySelector('.count');
      count.textContent = obj.targets.length ? obj.targets.length + ' 个会话' : '未设会话';
      count.classList.toggle('none', !obj.targets.length);
    }
    if (key === 'schedule')
      article.querySelector('.plan').textContent = dailyPlan(state.sources[article.dataset.index]);
    if (key === 'name') article.querySelector('strong').textContent = obj.name || '新订阅';
  }
  if (type === 'bool') {
    render();
    const next = $('workspace').querySelector('[data-ref="' + ref + '"]');
    if (next) next.focus({ preventScroll: true });
  }
}
$('workspace').addEventListener('input', handleInput);
$('workspace').addEventListener('click', (event) => {
  const b = event.target.closest('button');
  if (!b || busy) return;
  const d = b.dataset;
  if (d.tab) {
    if (tab !== d.tab) sessions.clearPicks();
    tab = d.tab;
    query = filter = '';
    render();
  } else if (d.expand !== undefined) {
    const obj = item(d.expand);
    if (expanded.has(obj)) expanded.delete(obj);
    else expanded.add(obj);
    render();
    $('content')
      .querySelector('[data-expand="' + d.expand + '"]')
      .focus({ preventScroll: true });
  } else if (d.pick !== undefined) openPicker(d.pick);
  else if (d.rules !== undefined) openRules(state.feeds[d.rules]);
  else if (d.bulk) applyBulk(d.bulk === 'add');
  else if (d.clear !== undefined) {
    const { obj, key } = bindings[d.clear];
    storedSecrets.delete(obj);
    obj[key] = '';
    changed();
    render();
  } else if (d.reset) {
    const [i, j] = d.reset.split(',');
    const overrides = state.feeds[i].filters;
    delete overrides[Object.keys(overrides)[j]];
    changed();
    render();
  } else if (b.id === 'add') {
    const obj = {
      name: '',
      url: '',
      enabled: true,
      targets: [],
      keywords: [],
      exclude: [],
      filters: {},
    };
    state.feeds.unshift(obj);
    expanded.add(obj);
    query = filter = '';
    changed();
    render();
    $('content').querySelector('.detail input').focus();
  } else if (d.remove !== undefined) {
    const obj = state.feeds[d.remove];
    chosen.delete(obj);
    expanded.delete(obj);
    state.feeds.splice(Number(d.remove), 1);
    changed();
    render();
    notice('已从草稿移除，保存后生效。刷新可撤销所有未保存更改。');
  } else if (b.id === 'selectAll') {
    const rows = allRows();
    chosen = chosen.size === rows.length ? new Set() : new Set(rows.map((r) => r.obj));
    render();
  }
});

async function sync(save = false) {
  if (busy || (save && !dirty)) return;
  if (save) {
    for (const { s, obj, name } of allRows()) {
      if (s && ['daily', 'cron'].includes(scheduleModes.get(obj)) && !obj.schedule.trim()) {
        notice('请为「' + name + '」填写发送时间或计划。', true);
        return;
      }
    }
  }
  if (!save && dirty && !$('discard').open) {
    $('discard').showModal();
    return;
  }
  busy = true;
  $('workspace').inert = true;
  $('reload').disabled = $('save').disabled = true;
  $('save').textContent = save ? '正在保存…' : '正在加载…';
  notice();
  try {
    if (!api) {
      for (let i = 0; i < 60 && !api; i++) {
        api = window.AstrBotPluginView || window.AstrBotPluginPage;
        if (!api) await new Promise((resolve) => setTimeout(resolve, 100));
      }
      if (!api) throw new Error('请在 AstrBot 侧边栏打开「每日资讯」。');
      if (api.ready) await api.ready();
    }
    const openIndexes = state ? allRows().map(({ obj }) => expanded.has(obj)) : [];
    const result = save
      ? await request('apiPost', {
          action: 'save',
          revision: state.revision,
          config: state.config,
          feeds: state.feeds,
        })
      : await request('apiGet');
    if (!result?.schema || !Array.isArray(result.feeds))
      throw new Error('未收到完整配置，请刷新。');
    state = result;
    state.config.paused_targets ??= [];
    sessions.reset();
    expanded = new Set(
      save
        ? allRows()
            .filter((_, i) => openIndexes[i])
            .map((r) => r.obj)
        : [],
    );
    chosen.clear();
    bulk.targets = [];
    groupCache = null;
    dirty = false;
    render();
    $('workspace').hidden = false;
    if (save) notice('更改已保存，新的推送计划已生效。');
  } catch (error) {
    if (!state) $('summary').textContent = '未连接到管理面板';
    notice(error.message || String(error), true);
  } finally {
    busy = false;
    $('workspace').inert = false;
    $('reload').disabled = false;
    $('save').disabled = !dirty;
    $('save').textContent = dirty ? '保存更改 •' : '保存更改';
  }
}
$('cancelReload').onclick = () => $('discard').close();
$('confirmReload').onclick = () => {
  sync(false);
  $('discard').close();
};
$('save').onclick = () => sync(true);
$('reload').onclick = () => (tab === 'history' ? historyPanel.refresh() : sync(false));
window.addEventListener('beforeunload', (event) => {
  if (dirty) {
    event.preventDefault();
    event.returnValue = '';
  }
});
sync();
