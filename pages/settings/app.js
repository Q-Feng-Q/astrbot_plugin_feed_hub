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
const marks = ['报', 'AI', 'EP', 'IT', '榜', '金', '抖', '书', 'B', '微', '番', '游', '促'];
let api,
  state,
  dirty = false,
  busy = false,
  tab = 'targets',
  query = '',
  filter = '';
let bindings = [],
  expanded = new Set();
let autosaveTimer,
  saving,
  editSequence = 0;
const openedGroups = new Set();
let picker,
  directory = [],
  groupCache;
const storedSecrets = new WeakSet();
const manualInputs = new WeakMap();
let messageTimer;
const schedules = createScheduleEditor({ bind, esc });
const setup = createSetupGuide({
  $,
  esc,
  getState: () => state,
  allRows,
  normalize,
  schedules,
  navigate: (issue) => focusSetting(issue.obj, issue.field),
  saveSettings: saveSetup,
});
function notice(message = '', error = false) {
  clearTimeout(messageTimer);
  if (message && !error) messageTimer = setTimeout(() => notice(), 4200);
  $('notice').textContent = message;
  $('notice').hidden = !message;
  $('notice').className = error ? 'error' : '';
}
function saveStatus(label, retry = false) {
  $('save').textContent = label;
  $('save').disabled = !retry;
  $('save').classList.toggle('warn', retry);
}
function changed({ redrawing = false } = {}) {
  dirty = true;
  editSequence++;
  $('undo').hidden = true;
  clearTimeout(autosaveTimer);
  saveStatus('待自动保存…');
  notice();
  if (!redrawing) {
    summary();
    paintSetup();
  }
  autosaveTimer = setTimeout(flush, 650);
}
function summary() {
  setup.refresh();
  manager.stats();
  if (tab === 'games') {
    $('summary').textContent = 'Steam 国区 · 人民币价格';
    return;
  }
  if (tab === 'history') {
    $('summary').textContent = '最近 72 小时 · 按服务器日期筛选';
    return;
  }
  if (tab === 'targets') {
    $('summary').textContent = state.config.push_enabled
      ? '首次开启默认全选 · 点会话名看今日计划'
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
  if (key === 'schedule' || key === 'hot_push_cron') return schedules.field(obj, key);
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
    const placeholder = value === null ? '已配置，留空保留原值' : '';
    control = `<input ${ref} type="${inputType}" value="${isSecret ? '' : esc(value)}" ${limit} placeholder="${placeholder}" autocomplete="off" ${key === 'group_platform' ? 'list="adapters"' : key === 'llm_provider_id' ? 'list="providers"' : ''}>`;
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
  if (key === 'rawg_api_key') control += setup.rawgLink;
  const button = isSecret
    ? `<button data-clear="${id}" ${value === null ? '' : 'hidden'}>清除密钥</button>`
    : '';
  return `<div class="field ${wide ? 'wide' : ''}"><div class="slot"><label for="f${id}">${esc(label)}</label>${button}</div>${control}${hint ? '<small>' + esc(hint) + '</small>' : ''}</div>`;
}
function targetChips(obj, ref) {
  return (
    obj.targets
      .map((raw, i) => {
        const id = normalize(raw);
        return `<span class="recipient" title="${esc(id)}"><span>${esc(sessions.describe(id))}</span><button data-drop="${ref},${i}" aria-label="移除${esc(sessions.caption(id))}">×</button></span>`;
      })
      .join('') || '<small>还没有接收会话</small>'
  );
}
function dest(obj) {
  const ref = bind(obj, 'targets', 'list');
  return `<div class="field wide destinations"><div class="slot"><strong>推送会话</strong><button data-pick="${ref}">＋ 选择会话</button></div>
  <div class="recipients" data-chips="${ref}">${targetChips(obj, ref)}</div>
  <details ${manualInputs.has(obj) ? 'open' : ''}><summary>手动添加群号或完整会话</summary>
  <div class="manual-dest"><textarea aria-label="手动添加推送会话" rows="2" placeholder="多个群号用逗号分隔，完整会话每行一个" data-manual="${ref}">${esc(manualInputs.get(obj))}</textarea><button data-add-targets="${ref}">添加会话</button></div></details></div>`;
}
function refreshChips() {
  for (const box of document.querySelectorAll('[data-chips]')) {
    const ref = box.dataset.chips;
    if (bindings[ref]) box.innerHTML = targetChips(bindings[ref].obj, ref);
  }
}
function globalField(key, hint = '', wide = false) {
  const spec = state.schema[key];
  return field(state.config, key, spec.description, spec, hint, wide);
}
function dailyPlan(source) {
  const opts = state.config['src_' + source.key];
  if (!opts.enabled) return '已关闭';
  if (!state.config.push_enabled) return '推送已暂停';
  if (opts.schedule) return schedules.describe(opts.schedule);
  if (source.cadence !== 'daily') return schedules.describe(state.config.hot_push_cron);
  const time = state.config.daily_push_time;
  if (!time) return '仅手动';
  const [h, m] = time.split(':').map(Number);
  const offset = state.sources.filter((s) => s.cadence === 'daily').indexOf(source);
  const n = (h * 60 + m + offset) % 1440;
  return '每天 ' + [Math.floor(n / 60), n % 60].map((x) => String(x).padStart(2, '0')).join(':');
}
function sourceDetail(s, opts) {
  const spec = state.schema['src_' + s.key].items;
  const regular = [],
    advanced = [];
  for (const [key, entry] of Object.entries(spec)) {
    if (['targets', 'enabled', 'schedule'].includes(key)) continue;
    const more = key.endsWith('_api_key') || key === 'llm_provider_id';
    (more ? advanced : regular).push(
      field(
        opts,
        key,
        entry.description,
        entry,
        key === 'llm_provider_id'
          ? '留空使用 AstrBot 默认对话模型，也可从列表中另选。'
          : key === 'rawg_api_key'
            ? 'Steam 查价、史低和关注无需密钥，可直接使用「游戏折扣」。'
            : s.key === 'steam'
              ? entry.hint || ''
              : key === 'shorten_link'
                ? '仅在文字或图文模式下生效，未设置短链服务时保留原链接。'
                : '',
      ),
    );
  }
  return (
    (s.key === 'steam'
      ? '<div class="wide"><p>这里设置整张榜单的计划。只收单款游戏提醒时，无需订阅榜单。<button data-tab="games">查价与关注</button></p></div>'
      : '') +
    schedules.field(opts, 'schedule') +
    dest(opts) +
    regular.join('') +
    (advanced.length ? fold('src_' + s.key, '高级设置 · 模型与接口', advanced.join('')) : '')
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
      ${overrides.map((umo, j) => `<div class="slot"><small>${esc(sessions.describe(umo))}</small><button data-reset="${i},${j}">恢复通用过滤</button></div>`).join('')}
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
    <select id="filter" aria-label="按状态筛选"><option value="">全部状态</option><option value="on">已启用</option><option value="off">已关闭</option><option value="setup">待配置</option><option value="empty">未设会话</option></select>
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
        <span class="chevron">⌄</span></button><button data-preview="${i}" class="preview-button" aria-label="预览${esc(name)}">预览</button>${toggle(obj, 'enabled', '启用' + name, true)}</div>
      <div class="setup-inline" data-row-setup hidden></div>
      ${open ? '<div class="detail"><div class="grid">' + (rss ? rssDetail(obj, i) : sourceDetail(s, obj)) + '</div></div>' : ''}
    </article>`;
      })
      .join('') +
    `<div id="empty" class="box empty"><h2>${items.length ? '没有匹配的来源' : '还没有 RSS 订阅'}</h2>
    <p>${items.length ? '试试其他名称或筛选条件。' : '点击“添加订阅”，填入订阅地址并指定接收会话。'}</p></div>`;
}
function filterList() {
  let visible = 0;
  const rows =
    tab === 'sources'
      ? allRows().slice(0, state.sources.length)
      : allRows().slice(state.sources.length);
  setup.paintRows(rows);
  for (const article of $('content').querySelectorAll('article[data-index]')) {
    const { obj, name, s } = rows[article.dataset.index];
    const matches = [
      name,
      s?.command,
      ...setup.forRow(obj).map((i) => i.title),
      s?.key === 'steam' ? '游戏折扣 史低 平史低 新史低 关注游戏 冬促 夏促 Steam查价' : '',
      ...obj.targets,
      ...obj.targets.map((t) => sessions.caption(normalize(t))),
    ]
      .join(' ')
      .toLowerCase()
      .includes(query.toLowerCase());
    // 填写中的字段即使已解除提醒，也等焦点离开后再按筛选条件收起。
    const editing =
      article.contains(document.activeElement) &&
      document.activeElement.matches('input:not([type=checkbox]),textarea');
    article.hidden =
      !editing &&
      (!matches ||
        (filter === 'setup'
          ? !setup.forRow(obj).length
          : filter === 'empty'
            ? obj.targets.length > 0
            : filter && (filter === 'on') !== obj.enabled));
    if (!article.hidden) visible++;
  }
  $('empty').hidden = visible > 0;
}
function fold(key, title, html) {
  return `<details class="box wide advanced" data-fold="${key}" ${openedGroups.has(key) ? 'open' : ''}><summary>${esc(title)}</summary><div class="grid">${html}</div></details>`;
}
$('content').addEventListener(
  'toggle',
  ({ target }) => {
    const key = target.dataset.fold;
    if (key && target.isConnected) target.open ? openedGroups.add(key) : openedGroups.delete(key);
  },
  true,
);
function settingsPage() {
  const form = (keys) =>
    keys
      .map((k) =>
        globalField(
          k,
          {
            daily_push_time: '按服务器时间发送，三个每日源依次错开一分钟。留空仅手动获取。',
            shortlink_valid_days: '设为 0 表示永久有效。',
            group_platform: '只填群号时使用。留空自动匹配唯一的 QQ 平台。',
            shortlink_api_base: '填写 Shlink 服务根地址，例如 https://s.example.com。',
            shortlink_api_key: '使用同一 Shlink 服务的 API Key，只影响已开启短链的来源。',
          }[k],
          k === 'api_fallback_hosts',
        ),
      )
      .join('');
  $('content').innerHTML =
    `<div class="box"><h2>功能开关</h2><div class="grid">${form(['push_enabled', 'rss_enabled', 'enable_get_commands', 'llm_tool_enabled', 'enable_dedup'])}</div></div>
    <div class="box"><h2>时间与输出</h2><div class="grid">${form(['daily_push_time', 'list_top_n', 'hot_push_cron', 'rss_poll_interval'])}</div></div>` +
    fold(
      'api',
      '数据接口与超时',
      form([
        'api_base_url',
        'ai_rss_url',
        'api_fallback_hosts',
        'render_timeout',
        'request_timeout',
      ]),
    ) +
    fold(
      'short',
      '短链服务与密钥',
      form([
        'shortlink_api_base',
        'shortlink_api_key',
        'shortlink_domain',
        'shortlink_valid_days',
        'shortlink_timeout',
      ]),
    ) +
    fold('platform', '群号对应的平台', form(['group_platform'])) +
    `<section class="box backup-box"><div><h2>配置备份</h2><p>保存来源、订阅、游戏关注、会话分组和推送规则。密钥及运营记录不随备份导出。</p></div>
    <div class="actions"><button id="exportBackup">导出配置</button><button id="importBackup">恢复配置</button></div></section>`;
  $('exportBackup').onclick = organizer.exportFile;
  $('importBackup').onclick = organizer.importFile;
}
const historyPanel = createHistoryPanel({
  $,
  esc,
  request,
  describe: (id) => sessions.describe(id),
  findSource: (name) => allRows().find((r) => r.name === name)?.key,
  preview: (data) => manager.preview(data),
  overview: () => manager.overview(),
});
const sessions = createSessionPanel({
  $,
  esc,
  config: () => state.config,
  allRows,
  normalize,
  dailyPlan,
  setup,
  quick,
  notice,
  preferences: () => state.ui,
  timetable: (id) => manager.timetable(id),
  openSettings: (ids, session) => organizer.settings(ids, session),
  openGroups: (ids) => organizer.groups(ids),
  openGames: (id) => games.openFor(id),
  today: (id) => manager.today(id),
  openToday: (id) => {
    historyPanel.open({ period: 'today', status: '', target: id, merge: false });
    go('history');
  },
});
const manager = createManager({
  $,
  esc,
  post: (payload) => request('apiPost', payload),
  getState: () => state,
  allRows,
  sessions,
  normalize,
  flush,
  go,
  openPicker,
  addFeed,
  removeFeed,
  historyPanel,
  setup,
  focusSetting,
});
const games = createGamesPanel({
  $,
  esc,
  sessions,
  quick,
  flush,
  normalize,
  openPicker,
  readGroups,
  go,
  getState: () => state,
  post: (payload) => request('apiPost', payload),
});
const organizer = createOrganizer({
  setup,
  $,
  esc,
  sessions,
  allRows,
  quick,
  openPicker,
  manager,
  flush,
  getState: () => state,
  post: (payload) => request('apiPost', payload),
});
function targetsPage() {
  $('content').innerHTML = sessions.page(bind(sessions.entry, 'targets', 'list'), state.platforms);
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
          refreshChips();
          manager.stats();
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
  games.stop();

  $('reload').textContent = tab === 'history' ? '刷新记录' : '刷新';
  summary();
  $('controls').innerHTML = '';
  document
    .querySelectorAll('[data-tab]')
    .forEach((b) => b.setAttribute('aria-pressed', b.dataset.tab === tab));
  if (tab === 'settings') settingsPage();
  else if (tab === 'targets') targetsPage();
  else if (tab === 'history') historyPanel.render();
  else if (tab === 'games') games.render();
  else renderList();
  for (const input of $('content').querySelectorAll('input[type=password][data-ref]')) {
    const { obj, key } = bindings[input.dataset.ref];
    input.value = obj[key] || '';
  }
  paintSetup();
}
function paintSetup() {
  if (tab === 'sources' || tab === 'feeds') filterList();
  for (const field of $('content').querySelectorAll('.field')) {
    const control =
      field.querySelector('.schedule input[data-ref]') || field.querySelector('[data-ref]');
    if (!control) continue;
    const ref = control.dataset.ref;
    const binding = bindings[ref];
    if (!binding) continue;
    const issue = setup.issueFor(binding.obj, binding.key);
    let help = field.querySelector('.setup-hint');
    field.classList.toggle('needs-config', !!issue);
    if (issue) {
      if (!help) {
        help = document.createElement('small');
        help.className = 'setup-hint';
        help.id = 'setupHint' + ref;
        field.append(help);
      }
      help.textContent =
        binding.key === 'rawg_api_key'
          ? '缺少密钥，暂时无法获取发售日历。'
          : binding.key === 'shortlink_api_key' && issue.fields.length > 1
            ? '还需填写 API Key。'
            : issue.title + '。' + issue.detail;
      control.setAttribute('aria-describedby', help.id);
      if (issue.kind === 'required' || issue.kind === 'routing')
        control.setAttribute('aria-invalid', 'true');
    } else if (help) {
      help.remove();
      control.removeAttribute('aria-describedby');
      control.removeAttribute('aria-invalid');
    }
  }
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
    (state.config.group_platform || '').trim() ||
    (state.platforms.length === 1 ? state.platforms[0] : '');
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
  $('ruleSession').replaceChildren(...ids.map((id) => new Option(sessions.describe(id), id)));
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
  changed({ redrawing: true });
  render();
};
function showUndo(result, session = false) {
  $('undo').hidden = !result.undo_token;
  $('undo').onclick = () =>
    quick(
      { action: session ? 'undo_sessions' : 'undo', token: result.undo_token },
      '已撤销上一次修改。',
    );
}
function checkSnapshot(data) {
  if (!data?.revision || !data.config || !Array.isArray(data.feeds) || !data.schema)
    throw new Error('未收到完整配置，请刷新确认。');
  data.config.paused_targets ??= [];
  data.ui ??= { plans: [], pinned: [] };
}
function adopt(result) {
  const keep = new Set(
    state
      ? allRows()
          .filter((r) => expanded.has(r.obj))
          .map((r) => r.key)
      : [],
  );
  state = result;
  expanded.clear();
  for (const r of allRows()) if (keep.has(r.key)) expanded.add(r.obj);
}
// 输入期间不重建表单。仅将服务器确认过的值写回未再修改的字段，尤其是密钥占位符和订阅键。
function reconcile(data, submitted, refs) {
  function syncValues(obj, old, received) {
    for (const [key, value] of Object.entries(received)) {
      if (key.startsWith('src_')) syncValues(obj[key], old[key], value);
      else if (key === 'key' || JSON.stringify(obj[key]) === JSON.stringify(old[key]))
        obj[key] = value;
      if (key.endsWith('_api_key')) {
        if (value === null) storedSecrets.add(obj);
        else storedSecrets.delete(obj);
      }
    }
  }
  syncValues(state.config, submitted.config, data.config);
  refs.forEach((feed, i) => syncValues(feed, submitted.feeds[i], data.feeds[i]));
  for (const key of [
    'revision',
    'ui',
    'pending',
    'feed_status',
    'providers',
    'provider_status',
    'platforms',
  ])
    state[key] = data[key];
  for (const field of document.querySelectorAll('input[type=password][data-ref]')) {
    const { obj, key } = bindings[field.dataset.ref];
    const clear = field.closest('.field').querySelector('[data-clear]');
    if (clear) clear.hidden = obj[key] !== null;
    if (obj[key] === null && field !== document.activeElement) {
      field.value = '';
      field.placeholder = '已配置，留空保留原值';
    }
  }
  refreshChips();
}
// 单独保存会话弹窗里补填的配置。只在后端接受后更新主界面，保留原有配置对象供会话草稿引用。
async function persistSettings(section, patch) {
  const before = copy({ config: state.config, feeds: state.feeds });
  const refs = [...state.feeds];
  const config = patch ? copy(before.config) : before.config;
  if (patch) Object.assign(section ? config[section] : config, patch);
  const result = await request('apiPost', {
    action: 'save',
    revision: state.revision,
    config,
    feeds: before.feeds,
  });
  checkSnapshot(result);
  reconcile(result, before, refs);
  return result;
}
async function saveSetup(section, patch) {
  if (busy || !(await flush())) throw new Error($('notice').textContent || '请先保存当前修改。');
  const result = await persistSettings(section, patch);
  showUndo(result);
  saveStatus('已保存配置');
  summary();
  paintSetup();
  if (tab === 'targets') sessions.drawList();
  notice('已保存配置。会话内的选择仍需单独应用。');
}
async function saveOnce() {
  const seq = editSequence;
  saveStatus('正在保存…');
  try {
    for (const { s, obj, name } of allRows()) {
      if (s && schedules.missing(obj, 'schedule'))
        throw new Error('请为「' + name + '」填写发送时间或计划。');
    }
    if (schedules.missing(state.config, 'hot_push_cron'))
      throw new Error('请补全实时资讯默认计划。');
    const result = await persistSettings();
    if (editSequence === seq) {
      dirty = false;
      showUndo(result);
      saveStatus('已自动保存');
      notice();
      summary();
      paintSetup();
      if (tab === 'targets') sessions.drawList();
    }
    return true;
  } catch (error) {
    if (editSequence === seq) {
      saveStatus('重试保存', true);
      notice('尚未保存 · ' + (error.message || '请检查配置并重试。'), true);
      return false;
    }
    return true;
  }
}
async function flush() {
  clearTimeout(autosaveTimer);
  while (dirty) {
    if ($('discard').open) return false;
    if (!saving) {
      $('reload').disabled = true;
      saving = saveOnce().finally(() => {
        saving = null;
        $('reload').disabled = busy;
      });
    }
    if (!(await saving)) return false;
  }
  return true;
}
async function quick(change, message, after = sessions.clearPicks) {
  if (busy) return false;
  busy = true;
  const dialog = [...document.querySelectorAll('dialog[open]')].at(-1);
  if (dialog) dialog.inert = true;
  $('workspace').inert = true;
  $('undo').disabled = $('reload').disabled = true;
  try {
    if (!(await flush())) throw new Error($('notice').textContent);
    saveStatus('正在保存…');
    const result = await request('apiPost', {
      action: 'sessions',
      revision: state.revision,
      ...change,
    });
    checkSnapshot(result);
    const unchanged = result.revision === state.revision;
    adopt(result);
    after();
    render();
    showUndo(result, !change.action || change.action === 'sessions');
    saveStatus('已自动保存');
    notice(unchanged ? '已与当前设置一致。' : message);
    return true;
  } catch (error) {
    const reason = error.message || '保存失败，请刷新后检查。';
    notice(reason, true);
    if (!dirty) saveStatus('修改未生效');
    if ($('sessionEditor').open) {
      $('sessionHint').textContent = reason;
      $('sessionHint').className = 'warn';
    }
    if ($('copyPlan').open) $('copyHint').textContent = reason;
    const hint = dialog?.querySelector('[data-save-hint]');
    if (hint) {
      hint.textContent = reason;
      hint.className = 'warn';
    }
    sessions.drawList();
    return false;
  } finally {
    if (dialog) dialog.inert = false;
    busy = false;
    $('workspace').inert = false;
    $('undo').disabled = $('reload').disabled = false;
  }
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
      .join('') || '<p>没有匹配的会话，可在推送管理中手动添加群号或完整会话。</p>';
}
async function openPicker(ref) {
  const binding = typeof ref === 'object' ? ref : bindings[ref];
  $('apply').textContent = binding.obj === sessions.entry ? '下一步，选择资讯' : '应用所选会话';
  const current = (picker = { binding, added: new Set(binding.obj.targets.map(normalize)) });
  $('find').value = '';
  $('picker').showModal();
  $('find').focus();
  const choices = new Map();
  for (const value of current.added) choices.set(value, '');
  for (const item of sessions.list()) if (!/^\d+$/.test(item.id)) choices.set(item.id, '');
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
  const { obj, key, done } = picker.binding;
  obj[key] = [...picker.added];
  $('picker').close();
  if (obj === sessions.entry) {
    $('sessionInput').value = obj[key].join('，');
    if (obj[key].length) sessions.openNew();
    return;
  }
  if (done) return done();
  changed({ redrawing: true });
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
  if (el.dataset.manual !== undefined) {
    const obj = bindings[el.dataset.manual].obj;
    if (el.value) manualInputs.set(obj, el.value);
    else manualInputs.delete(obj);
    return;
  }
  const { ref } = el.dataset;
  if (ref === undefined) return;
  const binding = bindings[ref];
  const { obj, key, type } = binding;
  if (key === 'schedule' || key === 'hot_push_cron') {
    if (!schedules.update(el, binding)) return;
    if (type === 'mode') {
      changed({ redrawing: true });
      render();
      return;
    }
  } else if (type === 'list') {
    if (obj === sessions.entry) {
      obj[key] = [...new Set(el.value.split(/[，,\s]+/).filter(Boolean))];
      return;
    }
    obj[key] = lines(el.value);
  } else if (type === 'int') obj[key] = el.value === '' ? null : Number(el.value);
  else if (type === 'bool') obj[key] = el.checked;
  else if (key.endsWith('_api_key') && !el.value.trim() && storedSecrets.has(obj)) obj[key] = null;
  else obj[key] = el.value;
  changed({ redrawing: type === 'bool' });
  const article = el.closest('article');
  if (article) {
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
$('workspace').addEventListener('focusout', ({ target, relatedTarget }) => {
  if (
    (filter === 'setup' || query) &&
    target.closest('article') &&
    !target.closest('article').contains(relatedTarget)
  ) {
    queueMicrotask(() => {
      if (target.isConnected && (tab === 'sources' || tab === 'feeds')) filterList();
    });
  }
  if (target.type === 'password' && target.dataset.ref !== undefined) {
    const binding = bindings[target.dataset.ref];
    if (binding?.obj[binding.key] === null) {
      target.value = '';
      target.placeholder = '已配置，留空保留原值';
    }
  }
});
// 缺项入口按实际绑定对象定位，避免密钥前的开关或第一个输入框抢走焦点。
function focusSetting(obj, key) {
  if (busy) return;
  const global = obj === state.config;
  const page = global ? 'settings' : state.feeds.includes(obj) ? 'feeds' : 'sources';
  // 定位不会额外提交未填完的表单。同页可见时保留「待配置」筛选和搜索词。
  if (page !== tab) go(page, global ? null : obj);
  else if (!global) {
    const visible = [...$('content').querySelectorAll('article[data-index]:not([hidden])')].some(
      (card) => item(card.dataset.index) === obj,
    );
    if (!visible) go(page, obj);
    else if (!expanded.has(obj)) {
      expanded.add(obj);
      render();
    }
  }
  const matches = (b) => b.obj === obj && b.key === key;
  let ref = bindings.findIndex((b) => matches(b) && ['clock', 'cron'].includes(b.type));
  if (ref < 0) ref = bindings.findIndex(matches);
  if (ref < 0) return;
  const attr = key === 'targets' ? 'data-pick' : 'data-ref';
  const input = $('content').querySelector('[' + attr + '="' + ref + '"]');
  if (!input) return;
  for (let parent = input.parentElement; parent; parent = parent.parentElement) {
    if (parent.tagName === 'DETAILS') {
      parent.open = true;
      if (parent.dataset.fold) openedGroups.add(parent.dataset.fold);
    }
  }
  const area = input.closest('.field,.switch') || input;
  area.scrollIntoView?.({ block: 'center' });
  input.focus({ preventScroll: true });
  if (key === 'targets') openPicker(ref);
}
function go(next, focus) {
  if (tab !== next) sessions.clearPicks();
  tab = next;
  query = filter = '';
  if (focus) expanded.add(focus);
  render();
  if (focus) {
    const list =
      tab === 'feeds' ? state.feeds : state.sources.map((s) => state.config['src_' + s.key]);
    const row = $('content').querySelector('[data-index="' + list.indexOf(focus) + '"]');
    row?.scrollIntoView?.({ block: 'center' });
    row?.querySelector('button')?.focus({ preventScroll: true });
  } else $('workspace').scrollIntoView?.({ block: 'start' });
}
function addFeed(obj) {
  state.feeds.unshift(obj);
  changed({ redrawing: true });
  go('feeds', obj);
  flush();
}
function removeFeed(obj) {
  const index = state.feeds.indexOf(obj);
  if (index < 0) return;
  expanded.delete(obj);
  state.feeds.splice(index, 1);
  changed({ redrawing: true });
  render();
  flush();
}
$('workspace').addEventListener('click', (event) => {
  const b = event.target.closest('button');
  if (!b || busy) return;
  const d = b.dataset;
  if (d.tab) {
    if (dirty) flush();
    go(d.tab);
  } else if (d.preview !== undefined) {
    const obj = item(d.preview);
    manager.preview({ obj });
  } else if (d.addTargets !== undefined) {
    const obj = bindings[d.addTargets].obj;
    const ids = (manualInputs.get(obj) || '')
      .split(/[，,\s]+/)
      .filter(Boolean)
      .map(normalize);
    if (
      !ids.length ||
      ids.some((id) => !/^[^:\s]+:(GroupMessage|FriendMessage|OtherMessage):\S+$/.test(id))
    ) {
      notice('请填写群号或完整会话。多个 QQ 平台时，请先在系统设置中指定默认平台。', true);
      return;
    }
    obj.targets = [...new Set([...obj.targets.map(normalize), ...ids])];
    manualInputs.delete(obj);
    changed({ redrawing: true });
    render();
  } else if (d.drop !== undefined) {
    const [ref, i] = d.drop.split(',');
    const obj = bindings[ref].obj;
    obj.targets.splice(Number(i), 1);
    changed({ redrawing: true });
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
  else if (d.clear !== undefined) {
    const { obj, key } = bindings[d.clear];
    storedSecrets.delete(obj);
    obj[key] = '';
    changed({ redrawing: true });
    render();
  } else if (d.reset) {
    const [i, j] = d.reset.split(',');
    const overrides = state.feeds[i].filters;
    delete overrides[Object.keys(overrides)[j]];
    changed({ redrawing: true });
    render();
  } else if (b.id === 'add') manager.addRSS();
  else if (d.remove !== undefined) manager.deleteRSS(state.feeds[d.remove]);
});

async function sync(discard = false) {
  if (busy) return;
  if (!discard && dirty) {
    clearTimeout(autosaveTimer);
    $('discard').showModal();
    return;
  }
  busy = true;
  $('workspace').inert = true;
  $('reload').disabled = $('save').disabled = true;
  if (discard) clearTimeout(autosaveTimer);
  saveStatus('正在加载…');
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
    if (saving) await saving;
    const result = await request('apiGet');
    checkSnapshot(result);
    expanded.clear();
    state = result;
    sessions.reset();
    groupCache = null;
    dirty = false;
    $('undo').hidden = true;
    render();
    $('workspace').hidden = false;
    if (tab !== 'targets') readGroups().catch(() => {});
    manager.overview();
    saveStatus('自动保存已开启');
  } catch (error) {
    if (!state) $('summary').textContent = '未连接到管理面板';
    else saveStatus('刷新失败');
    notice(error.message || String(error), true);
  } finally {
    busy = false;
    $('workspace').inert = false;
    $('reload').disabled = false;
    if (dirty) saveStatus('重试保存', true);
    else if (!state) saveStatus('未连接');
  }
}
$('discard').onclose = () => {
  if (!busy && dirty) autosaveTimer = setTimeout(flush, 650);
};
$('cancelReload').onclick = () => $('discard').close();
$('confirmReload').onclick = () => {
  sync(true);
  $('discard').close();
};
$('save').onclick = () => flush();
$('reload').onclick = () => (tab === 'history' ? historyPanel.refresh() : sync());
window.addEventListener('beforeunload', (event) => {
  if (dirty) {
    event.preventDefault();
    event.returnValue = '';
  }
});
sync();
