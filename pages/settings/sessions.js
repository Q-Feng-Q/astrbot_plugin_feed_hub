'use strict';

// 名单只用于发现会话，实际订阅始终由来源的 targets 和 paused_targets 决定。
function createSessionPanel({
  $,
  esc,
  config,
  allRows,
  normalize,
  dailyPlan,
  quick,
  notice,
  preferences,
  timetable,
}) {
  const entry = { targets: [] };
  const editor = $('sessionEditor');
  const names = new Map();
  const discovered = new Set();
  const picked = new Set();
  const pageSize = 40;
  let draft,
    search = '',
    scope = 'group',
    status = '',
    pageNumber = 0,
    loaded = false,
    failed = 0;
  let manual = false,
    adapter = '',
    batchPlan = '',
    copyTo;
  let index, visible, presets, peers;
  const definitions = [
    ['news-ai', '新闻 + AI', ['news60s', 'ai']],
    ['news', '仅每日新闻', ['news60s']],
    ['ai', '仅 AI 日报', ['ai']],
    ['epic', '仅 Epic', ['epic']],
    ['daily', '每日三项', ['news60s', 'ai', 'epic']],
    ['tech', '科技资讯', ['ai', 'itnews', 'ithome']],
    ['games', '游戏资讯', ['epic', 'game']],
  ];
  function kind(id) {
    if (id.split(':')[1] === 'GroupMessage' || /^\d+$/.test(id)) return '群聊';
    return id.split(':')[1] === 'FriendMessage' ? '私聊' : '会话';
  }
  function number(id) {
    return id.split(':').slice(2).join(':') || id;
  }
  function caption(id) {
    return names.get(id) || kind(id) + ' ' + number(id);
  }
  function label(id) {
    const platform = id.split(':')[0];
    return (names.get(id) ? number(id) + ' · ' : '') + (platform === id ? '平台未指定' : platform);
  }
  function automaticCount(rows) {
    if (!config().push_enabled) return 0;
    return rows.filter(
      (row) => row.obj.enabled && (row.s ? dailyPlan(row.s) !== '仅手动' : config().rss_enabled),
    ).length;
  }
  function indexSessions(rows) {
    const map = new Map();
    const ensure = (value) => {
      const id = normalize(value);
      if (!map.has(id)) map.set(id, { id, selected: new Set(), paused: false });
      return map.get(id);
    };
    for (const id of names.keys()) ensure(id);
    for (const id of preferences().pinned) ensure(id);
    for (const { obj } of rows) for (const id of obj.targets) ensure(id).selected.add(obj);
    for (const id of config().paused_targets) ensure(id).paused = true;
    return map;
  }
  function buildPresets(rows) {
    const result = new Map([['all', { name: '全部资讯', rows }]]);
    for (const [key, name, keys] of definitions) {
      const matches = rows.filter((r) => r.s && keys.includes(r.s.key));
      if (matches.length === keys.length) result.set(key, { name, rows: matches });
    }
    preferences().plans.forEach(({ name, items }, i) => {
      const matches = rows.filter((r) => items.includes(r.key));
      if (matches.length) result.set('mine:' + i, { name, rows: matches });
    });
    return result;
  }
  function currentPlan(session) {
    if (!session.selected.size) return 'all';
    for (const [key, plan] of [...presets].reverse()) {
      if (
        plan.rows.length === session.selected.size &&
        plan.rows.every((r) => session.selected.has(r.obj))
      )
        return key;
    }
    return 'custom';
  }
  function planOptions(session) {
    const plan = session ? currentPlan(session) : batchPlan;
    const option = (key, name) =>
      `<option value="${esc(key)}" ${key === plan ? 'selected' : ''}>${esc(name)}</option>`;
    let result = session ? '' : option('', '保留各自方案');
    if (plan === 'custom') result += '<option value="custom" selected disabled>自选资讯</option>';
    let mine = '';
    for (const [key, preset] of presets) {
      if (key.startsWith('mine:')) mine += option(key, preset.name);
      else result += option(key, preset.name);
    }
    if (mine) result += '<optgroup label="我的方案">' + mine + '</optgroup>';
    result += option('edit', '自选资讯…');
    if (peers.length > 12) return result + option('copy', '复制其他群方案…');
    const choices = peers
      .map(({ id }) =>
        id === session?.id ? '' : option('peer:' + id, '同「' + caption(id) + '」 · ' + label(id)),
      )
      .join('');
    return choices
      ? result + '<optgroup label="复制现有群方案">' + choices + '</optgroup>'
      : result;
  }
  function planDetail(rows) {
    const auto = automaticCount(rows);
    const count = rows.length + ' 项';
    if (!config().push_enabled) return count + ' · 全局已暂停';
    if (!auto) return count + ' · 暂无自动推送';
    if (rows.length === 1) {
      const detail = rows[0].s ? dailyPlan(rows[0].s) : 'RSS 更新时';
      if (detail.startsWith('每天 ') || !rows[0].s) return detail;
    }
    return count + ' · 自动 ' + auto + ' 项';
  }
  function page(ref, platforms) {
    const selected =
      adapter || config().group_platform || (platforms.length === 1 ? platforms[0] : '');
    return `<div class="session-tools">
      <div class="scope" role="group" aria-label="会话类型">
        <button data-scope="group" aria-pressed="${scope === 'group'}">群聊 <span id="groupTotal"></span></button>
        <button data-scope="other" aria-pressed="${scope === 'other'}">私聊与其他 <span id="otherTotal"></span></button>
      </div>
      <input id="sessionSearch" type="search" placeholder="搜索名称、号码或平台" aria-label="搜索推送会话" value="${esc(search)}">
      <select id="sessionStatus" aria-label="推送状态">
        ${[
          ['', '全部状态'],
          ['on', '已开启'],
          ['off', '未开启'],
          ['paused', '已暂停'],
        ]
          .map(
            ([id, title]) =>
              `<option value="${id}" ${id === status ? 'selected' : ''}>${title}</option>`,
          )
          .join('')}
      </select>
      <div class="actions"><button id="managePlans">我的方案</button><button id="manualToggle" aria-expanded="${manual}" aria-controls="manualEntry">手动添加</button></div>
    </div>
    <div class="box new-session" id="manualEntry" ${manual ? '' : 'hidden'}>
      <h3>输入群号或完整会话</h3>
      <p>支持多个群号，用逗号或空格分隔。私聊和其他平台可粘贴 /sid 返回的完整会话。</p>
      <div class="session-entry">
        <input id="sessionInput" aria-label="群号或完整会话" data-ref="${ref}" value="${esc(entry.targets.join('，'))}" placeholder="群号或完整会话">
        <button data-pick="${ref}">选择会话</button>
        <button class="primary" id="addSession">选择资讯</button>
      </div>
      <details class="platform-options" ${!selected ? 'open' : ''}>
        <summary>群号对应的平台</summary>
        <div class="field"><label for="sessionAdapter">本次添加使用的平台 ID</label>
        <input id="sessionAdapter" list="adapters" value="${esc(selected)}" placeholder="选择或输入 QQ 平台 ID"></div>
        <datalist id="adapters">${platforms.map((p) => '<option value="' + esc(p) + '"></option>').join('')}</datalist>
      </details>
    </div>
    ${config().push_enabled ? '' : '<div class="box warn">主动推送已全局暂停。会话设置会保留，可在「系统设置」恢复推送。</div>'}
    <div id="directoryHint" role="status"></div>
    <div class="box session-table">
      <div class="session-line session-head">
        <label class="tick"><input id="pickAll" type="checkbox" aria-label="选择全部匹配会话"></label>
        <span id="sessionCount"></span><span>推送方案</span><span>推送</span>
      </div>
      <div id="sessionRows"></div>
      <div id="batchBar" class="batch-bar" hidden>
        <strong id="pickedCount"></strong><select id="batchPlan" aria-label="所选会话的推送方案"></select>
        <div class="actions"><button class="primary" id="batchStart"></button>
        <button id="batchIncrement">增减来源</button><button id="batchStop">暂停</button><button id="batchCancel">取消</button></div>
      </div>
      <div class="session-legend"><span>点会话名查看今日计划，点星标置顶。暂停会保留方案。</span>
      <div class="actions" id="sessionPages" hidden><button id="prevPage">上一页</button><span id="pageLabel"></span><button id="nextPage">下一页</button></div></div>
    </div>`;
  }
  function active(session) {
    return Boolean(session.selected.size && !session.paused);
  }
  function rowHTML(session, rows, pos) {
    const { id, selected } = session;
    const enabled = active(session);
    const sources = selected.size ? rows.filter((row) => selected.has(row.obj)) : rows;
    const name = caption(id);
    const pinned = preferences().pinned.includes(id);
    const marked = picked.has(id);
    const description = sources.map((r) => r.name).join('、');
    const check = esc(name + ' ' + label(id));
    const recent = !discovered.has(id) && !selected.size && names.has(id);
    const unresolved = /^\d+$/.test(id);
    return `<div class="session-line session-item ${marked ? 'marked' : ''}">
      <label class="tick"><input type="checkbox" data-pick-row="${pos}" aria-label="选择${check}" ${marked ? 'checked' : ''} ${unresolved ? 'disabled' : ''}></label>
      <div class="identity">
      <button class="pin" data-pin="${pos}" aria-pressed="${pinned}" aria-label="${pinned ? '取消置顶' : '置顶'}${check}" title="${pinned ? '取消置顶' : '置顶会话'}" ${unresolved ? 'disabled' : ''}>${pinned ? '★' : '☆'}</button>
      <button class="time-link" data-timetable="${pos}" title="查看今日计划" aria-label="${check}的今日计划" ${unresolved ? 'disabled' : ''}><strong>${esc(name)}</strong><small title="${esc(id)}">${esc(label(id))}${recent ? ' · 最近会话' : ''}</small></button>
      </div>
      <div class="session-plan">
        <select aria-label="${check}的推送方案" data-plan="${pos}" title="${esc(description)}" ${unresolved ? 'disabled' : ''}>${planOptions(session)}</select>
        <button data-edit-session="${pos}" title="${esc(description)}" aria-label="查看或修改${check}的资讯" ${unresolved ? 'disabled' : ''}>${unresolved ? '请在系统设置指定平台' : esc(planDetail(sources))}</button>
      </div>
      <label class="switch"><input type="checkbox" role="switch" aria-label="${check}的推送" data-switch="${pos}" ${enabled ? 'checked' : ''} ${unresolved ? 'disabled' : ''}><span>${enabled ? '已开' : session.paused ? '暂停' : '未开'}</span></label>
    </div>`;
  }
  function drawList() {
    if (!$('sessionRows')) return;
    const rows = allRows();
    index = indexSessions(rows);
    presets = buildPresets(rows);
    const pinned = new Set(preferences().pinned);
    const all = [...index.values()].sort(
      (a, b) =>
        Number(pinned.has(b.id)) - Number(pinned.has(a.id)) ||
        Number(active(b)) - Number(active(a)),
    );
    const groups = all.filter(({ id }) => kind(id) === '群聊');
    peers = groups.filter(({ id, selected }) => selected.size && !/^\d+$/.test(id));
    $('groupTotal').textContent = groups.length;
    $('otherTotal').textContent = all.length - groups.length;
    const pool = scope === 'group' ? groups : all.filter(({ id }) => kind(id) !== '群聊');
    const needle = search.trim().toLowerCase();
    visible = pool.filter((s) => {
      if (
        (status === 'on' && !active(s)) ||
        (status === 'off' && active(s)) ||
        (status === 'paused' && !s.paused)
      )
        return false;
      return !needle || (caption(s.id) + ' ' + s.id).toLowerCase().includes(needle);
    });
    $('sessionCount').textContent =
      (scope === 'group' ? '群聊' : '会话') +
      ' · ' +
      visible.filter(active).length +
      ' / ' +
      visible.length +
      ' 已开';
    $('directoryHint').textContent = !loaded
      ? '正在读取群聊和最近会话…'
      : failed
        ? '部分群列表读取失败。可刷新重试，或手动添加会话。'
        : '';
    $('directoryHint').className = failed ? 'warn' : '';
    const matching = new Set(visible.map((s) => s.id));
    for (const id of picked) if (!matching.has(id)) picked.delete(id);
    const pages = Math.max(1, Math.ceil(visible.length / pageSize));
    pageNumber = Math.min(pageNumber, pages - 1);
    const start = pageNumber * pageSize;
    $('sessionPages').hidden = pages === 1;
    $('pageLabel').textContent = pageNumber + 1 + ' / ' + pages;
    $('prevPage').disabled = pageNumber === 0;
    $('nextPage').disabled = pageNumber === pages - 1;
    $('sessionRows').innerHTML =
      visible
        .slice(start, start + pageSize)
        .map((s, i) => rowHTML(s, rows, start + i))
        .join('') ||
      `<div class="session-empty">${needle || status ? '没有匹配的会话，请调整搜索或筛选条件。' : !loaded ? '正在加载…' : '还没有可显示的' + (scope === 'group' ? '群聊' : '私聊或其他会话') + '，可通过「手动添加」录入。'}</div>`;
    drawBatch();
  }
  function setDirectory(result) {
    loaded = true;
    failed = result.failed;
    names.clear();
    discovered.clear();
    for (const { umo, name } of result.groups) {
      names.set(umo, name);
      discovered.add(umo);
    }
    for (const { umo, name } of result.recent) if (!names.get(umo)) names.set(umo, name);
    drawList();
    if ($('copyPlan').open) showCopies();
  }
  function pickable() {
    return visible.filter(({ id }) => !/^\d+$/.test(id));
  }
  function drawBatch() {
    const count = pickable().length;
    $('pickAll').checked = count > 0 && picked.size === count;
    $('pickAll').indeterminate = picked.size > 0 && picked.size < count;
    $('pickAll').disabled = !count;
    $('pickAll').title = '全选匹配的 ' + count + ' 个会话（含全部页）';
    $('batchBar').hidden = !picked.size;
    if (!picked.size) {
      batchPlan = '';
      return;
    }
    $('pickedCount').textContent =
      '已选 ' + picked.size + (scope === 'group' ? ' 个群' : ' 个会话');
    $('batchPlan').innerHTML = planOptions();
    $('batchStart').textContent = batchPlan ? '套用并开启' : '开启所选';
  }
  function clearPicks() {
    picked.clear();
    batchPlan = '';
  }
  function filterChanged() {
    clearPicks();
    pageNumber = 0;
    drawList();
  }
  function optionDetail(row) {
    if (!row.obj.enabled) return '来源已关闭';
    if (row.s) return dailyPlan(row.s);
    if (!config().push_enabled || !config().rss_enabled) return '轮询已暂停';
    return 'RSS · 有更新时发送';
  }
  function showEditor(
    ids,
    existing,
    context = 'single',
    skipped = 0,
    planIndex = -1,
    initial = null,
  ) {
    const rows = allRows();
    const selected = existing?.selected.size
      ? new Set(existing.selected)
      : new Set(rows.map((r) => r.obj));
    const profile = context === 'profile',
      incremental = context === 'increment';
    const plan = preferences().plans[planIndex];
    if (profile || incremental) {
      selected.clear();
      if (plan || initial)
        for (const row of rows)
          if (initial ? initial.has(row.obj) : plan.items.includes(row.key)) selected.add(row.obj);
    }
    draft = { ids, rows, selected, existing, context, planIndex };
    $('planNameWrap').hidden = !profile;
    $('planName').value = plan?.name || '';
    $('saveAsPlan').hidden = profile || incremental;
    $('incrementWrap').hidden = !incremental;
    $('incrementMode').value = 'add';
    $('sessionTitle').textContent =
      context === 'batch'
        ? '批量自选资讯'
        : context === 'manual' && !existing
          ? '添加推送会话'
          : '自选资讯';
    $('applySession').textContent =
      context === 'batch' || (context === 'manual' && !existing) ? '保存并开启' : '保存方案';
    $('sessionTarget').textContent =
      (ids.length > 3 ? '已选 ' + ids.length + ' 个会话，' : '') +
      ids
        .slice(0, 3)
        .map((id) => caption(id) + ' · ' + label(id))
        .join('、') +
      (ids.length > 3 ? ' 等' : '') +
      (skipped ? '（已跳过 ' + skipped + ' 个已有会话）' : '');
    if (profile) {
      $('sessionTitle').textContent = plan ? '编辑推送方案' : '新建推送方案';
      $('sessionTarget').textContent = '保存后可在任一会话或批量操作中套用。';
      $('applySession').textContent = '保存方案';
    } else if (incremental) {
      $('sessionTitle').textContent = '批量增减来源';
      $('applySession').textContent = '应用更改';
    }
    $('deleteSession').hidden = !existing && !plan;
    $('deleteSession').textContent = '移除会话';
    $('sessionOptions').innerHTML = [
      ['内置资讯', true],
      ['RSS 订阅', false],
    ]
      .map(([label, builtIn]) => {
        const options = rows
          .map((row, index) => {
            if (Boolean(row.s) !== builtIn) return '';
            return `<label class="source-option">
          <input type="checkbox" data-source-choice="${index}" ${selected.has(row.obj) ? 'checked' : ''}>
          <span><strong>${esc(row.name)}</strong><small>${esc(optionDetail(row))}</small></span>
        </label>`;
          })
          .join('');
        return options
          ? `<fieldset><legend>${label}</legend><div class="session-grid">${options}</div></fieldset>`
          : '';
      })
      .join('');
    showCount();
    if (!editor.open) editor.showModal();
    if (profile) $('planName').focus();
    $('sessionOptions').scrollTop = 0;
  }
  function openNew() {
    const platform = $('sessionAdapter').value.trim();
    const ids = [
      ...new Set(
        entry.targets.map((id) =>
          platform && /^[1-9]\d*$/.test(id) ? platform + ':GroupMessage:' + id : id,
        ),
      ),
    ];
    if (!ids.length) {
      notice('请先输入群号、完整会话，或点击「选择会话」。', true);
      $('sessionInput').focus();
      return;
    }
    if (ids.some((id) => /^\d+$/.test(id))) {
      notice('请检查群号，并指定对应的 QQ 平台 ID。也可以直接填写完整会话。', true);
      document.querySelector('.platform-options').open = true;
      return;
    }
    if (ids.some((id) => !/^[^:\s]+:(GroupMessage|FriendMessage|OtherMessage):\S+$/.test(id))) {
      notice('会话格式有误，请输入群号或 /sid 返回的完整会话。', true);
      return;
    }
    const known = new Map(
      [...indexSessions(allRows())].filter(([, s]) => s.selected.size || s.paused),
    );
    const fresh = ids.filter((id) => !known.has(id));
    if (ids.length === 1 && known.has(ids[0])) {
      showEditor(ids, known.get(ids[0]), 'manual');
      return;
    }
    if (!fresh.length) {
      notice('所选会话均已添加。请在列表中勾选会话批量修改。', true);
      return;
    }
    showEditor(fresh, null, 'manual', ids.length - fresh.length);
  }
  function showCount() {
    const { selected, rows, existing } = draft;
    const auto = automaticCount(rows.filter(({ obj }) => selected.has(obj)));
    draft.confirmDelete = false;
    $('sessionHint').className = '';
    $('deleteSession').textContent = draft.context === 'profile' ? '删除方案' : '移除会话';
    $('saveAsPlan').disabled = !selected.size;
    $('selectionTotal').textContent =
      (selected.size === rows.length ? '全部推送' : '已选择') +
      ' · ' +
      selected.size +
      ' / ' +
      rows.length;
    $('applySession').disabled = !selected.size;
    $('allSessionSources').disabled = selected.size === rows.length;
    $('clearSessionSources').disabled = !selected.size;
    if (draft.context === 'profile') {
      $('sessionHint').textContent = '选择至少一项，方案名称不能重复。已套用的会话保持原设置。';
      $('applySession').disabled = !selected.size || !$('planName').value.trim();
      return;
    }
    if (draft.context === 'increment') {
      const add = $('incrementMode').value === 'add';
      $('applySession').textContent =
        (add ? '添加到 ' : '从 ') + draft.ids.length + ' 个会话' + (add ? '' : '移除');
      $('sessionHint').textContent = add
        ? '保留原订阅。新会话会开启，已暂停的会话仍暂停。'
        : '只移除勾选项。移除最后一项会停止该会话的推送。';
      return;
    }
    $('sessionHint').textContent = !selected.size
      ? '请至少选择一个来源。如需暂时停发，可关闭会话开关。'
      : draft.context === 'single' && !existing
        ? '只保存方案，当前会话仍保持关闭。需要开始推送时打开右侧开关。'
        : existing?.paused
          ? '该会话已暂停。修改来源不会自动恢复推送。'
          : !config().push_enabled
            ? '主动推送已全局暂停。开启后按各来源的计划发送。'
            : auto === selected.size
              ? '所选来源均已安排自动推送。'
              : '其中 ' + auto + ' 项可自动推送。仅手动或已关闭的来源可在对应栏目调整。';
  }
  $('planName').oninput = showCount;
  $('incrementMode').onchange = showCount;
  $('saveAsPlan').onclick = () => showEditor([], null, 'profile', 0, -1, draft.selected);
  function openPlans() {
    $('planList').innerHTML =
      preferences()
        .plans.map(
          ({ name, items }, i) =>
            `<button data-my-plan="${i}"><strong>${esc(name)}</strong><small>${items.length} 项 · 编辑</small></button>`,
        )
        .join('') || '<p>还没有自建方案。可新建或从自选资讯中另存。</p>';
    $('plans').showModal();
  }
  $('newPlan').onclick = () => showEditor([], null, 'profile');
  $('closePlans').onclick = () => $('plans').close();
  $('planList').onclick = (e) => {
    const b = e.target.closest('[data-my-plan]');
    if (b) showEditor([], null, 'profile', 0, Number(b.dataset.myPlan));
  };
  $('sessionOptions').onchange = ({ target }) => {
    const value = target.dataset.sourceChoice;
    if (value === undefined) return;
    const obj = draft.rows[value].obj;
    if (target.checked) draft.selected.add(obj);
    else draft.selected.delete(obj);
    showCount();
  };
  function selectAll(check) {
    for (const input of $('sessionOptions').querySelectorAll('input')) input.checked = check;
    draft.selected = check ? new Set(draft.rows.map((r) => r.obj)) : new Set();
    showCount();
  }
  $('allSessionSources').onclick = () => selectAll(true);
  $('clearSessionSources').onclick = () => selectAll(false);
  $('closeSession').onclick = () => editor.close();
  editor.onclose = () => {
    if (!editor.open) draft = null;
  };
  function saved() {
    clearPicks();
    if (editor.open) editor.close();
    if ($('copyPlan').open) $('copyPlan').close();
  }
  function apply(remove = false) {
    const { ids, selected, rows, existing, context } = draft;
    if (!remove && !selected.size) return;
    const items = rows.filter((r) => selected.has(r.obj)).map((r) => r.key);
    if (context === 'profile') {
      const plans = [...preferences().plans],
        i = draft.planIndex;
      if (remove) plans.splice(i, 1);
      else plans[i < 0 ? plans.length : i] = { name: $('planName').value.trim(), items };
      return quick(
        { action: 'preferences', plans },
        remove ? '方案已删除，现有推送不变。' : '方案已保存，可在推送方案中选择。',
        () => {
          editor.close();
          if ($('plans').open) $('plans').close();
          batchPlan = '';
        },
      );
    }
    if (context === 'increment') {
      const mode = $('incrementMode').value;
      return quick(
        { targets: ids, items, mode },
        '已为 ' + ids.length + ' 个会话' + (mode === 'add' ? '添加' : '移除') + '所选来源。',
        saved,
      );
    }
    const payload = { targets: ids, mode: remove ? 'forget' : 'replace' };
    const start = context === 'batch' || (context === 'manual' && !existing);
    if (!remove) {
      payload.items = items;
      if (start) payload.enabled = true;
    }
    const message = remove
      ? '已移除该会话的订阅。'
      : start
        ? '已为 ' + ids.length + ' 个会话保存方案并开启推送。'
        : '方案已保存。' + (!existing || existing.paused ? '会话保持关闭。' : '');
    quick(payload, message, () => {
      if (context === 'manual') {
        entry.targets = [];
        manual = false;
        scope = kind(ids[0]) === '群聊' ? 'group' : 'other';
        search = status = '';
        pageNumber = 0;
      }
      saved();
    });
  }
  $('applySession').onclick = () => apply();
  $('deleteSession').onclick = () => {
    if (draft.context === 'profile' && draft.planIndex >= 0) {
      if (draft.confirmDelete) return apply(true);
      draft.confirmDelete = true;
      $('deleteSession').textContent = '确认删除方案';
      $('sessionHint').textContent = '删除方案后，已套用的会话仍保留现有订阅。';
      return;
    }
    if (!draft.existing) return;
    if (draft.confirmDelete) return apply(true);
    draft.confirmDelete = true;
    $('deleteSession').textContent = '确认移除会话';
    $('sessionHint').textContent =
      '移除后将清空该会话的订阅、专属过滤词和待补发记录。机器人所在的群仍会显示在列表中。';
  };

  function changePlan(ids, key, batch) {
    const peer = key.startsWith('peer:') ? index.get(key.slice(5)) : null;
    const rows = peer ? allRows().filter((r) => peer.selected.has(r.obj)) : presets.get(key).rows;
    const payload = { mode: 'replace', targets: ids, items: rows.map((r) => r.key) };
    if (batch) payload.enabled = true;
    const message =
      (peer
        ? '已复制「' + caption(peer.id) + '」的方案'
        : '已保存「' + presets.get(key).name + '」') +
      (batch
        ? '，已开启 ' + ids.length + ' 个会话。'
        : active(index.get(ids[0]))
          ? '。'
          : '，当前会话仍关闭。');
    quick(payload, message, saved);
  }
  function showCopies() {
    const needle = $('copySearch').value.toLowerCase().trim();
    $('copyRows').innerHTML =
      peers
        .map((s) => {
          if (
            (!copyTo.batch && s.id === copyTo.ids[0]) ||
            !(caption(s.id) + ' ' + s.id).toLowerCase().includes(needle)
          )
            return '';
          return `<button data-copy="${esc(s.id)}"><strong>${esc(caption(s.id))}</strong><small>${esc(label(s.id))} · ${s.selected.size} 项</small></button>`;
        })
        .join('') || '<p>没有找到匹配的群聊。</p>';
  }
  function choosePlan(key, session) {
    const batch = !session;
    const ids = batch ? [...picked] : [session.id];
    if (key === 'edit') {
      showEditor(
        ids,
        session?.selected.size || session?.paused ? session : null,
        batch ? 'batch' : 'single',
      );
    } else if (key === 'copy') {
      copyTo = { ids, batch };
      $('copySearch').value = '';
      $('copyHint').textContent = batch
        ? '选择后复制来源并开启所选 ' + ids.length + ' 个会话。'
        : '选择后立即复制来源，保留当前开关状态。';
      showCopies();
      $('copyPlan').showModal();
    } else if (batch) {
      batchPlan = key;
      drawBatch();
    } else changePlan(ids, key, false);
  }
  $('copySearch').oninput = showCopies;
  $('closeCopy').onclick = () => $('copyPlan').close();
  $('copyRows').onclick = (event) => {
    const b = event.target.closest('[data-copy]');
    if (b) changePlan(copyTo.ids, 'peer:' + b.dataset.copy, copyTo.batch);
  };
  function switchTargets(ids, enabled) {
    const name = ids.length === 1 ? '「' + caption(ids[0]) + '」' : ids.length + ' 个会话';
    quick({ targets: ids, enabled }, name + (enabled ? '已开启。' : '已暂停，方案已保留。'), saved);
  }
  $('content').addEventListener('input', ({ target }) => {
    if (target.id === 'sessionSearch') {
      search = target.value;
      filterChanged();
    } else if (target.id === 'sessionAdapter') adapter = target.value;
  });
  $('content').addEventListener('change', ({ target }) => {
    const { pickRow, plan, switch: toggle } = target.dataset;
    if (target.id === 'sessionStatus') {
      status = target.value;
      filterChanged();
    } else if (target.id === 'pickAll') {
      clearPicks();
      if (target.checked) for (const { id } of pickable()) picked.add(id);
      drawList();
    } else if (pickRow !== undefined) {
      const { id } = visible[pickRow];
      if (target.checked) picked.add(id);
      else picked.delete(id);
      target.closest('.session-item').classList.toggle('marked', target.checked);
      drawBatch();
    } else if (plan !== undefined || target.id === 'batchPlan') {
      const value = target.value;
      const session = visible[plan];
      target.selectedIndex = [...target.options].findIndex((o) => o.defaultSelected);
      choosePlan(value, session);
    } else if (toggle !== undefined) switchTargets([visible[toggle].id], target.checked);
  });
  $('content').addEventListener('keydown', (event) => {
    if (event.target.id === 'sessionInput' && event.key === 'Enter' && !event.isComposing) {
      event.preventDefault();
      openNew();
    }
  });
  $('content').addEventListener('click', (event) => {
    const button = event.target.closest('button');
    if (!button) return;
    const data = button.dataset;
    if (button.id === 'managePlans') openPlans();
    else if (button.id === 'batchIncrement') showEditor([...picked], null, 'increment');
    else if (data.timetable !== undefined) timetable(visible[data.timetable].id);
    else if (data.pin !== undefined) {
      const id = visible[data.pin].id;
      const pinned = new Set(preferences().pinned);
      const remove = pinned.delete(id);
      if (!remove) pinned.add(id);
      quick(
        { action: 'preferences', pinned: [...pinned] },
        remove ? '已取消置顶。' : '会话已置顶。',
        () => {},
      );
    } else if (data.scope) {
      scope = data.scope;
      for (const b of document.querySelectorAll('[data-scope]'))
        b.setAttribute('aria-pressed', b.dataset.scope === scope);
      $('sessionSearch').value = search = '';
      $('sessionStatus').value = status = '';
      filterChanged();
    } else if (data.editSession !== undefined) choosePlan('edit', visible[data.editSession]);
    else if (button.id === 'addSession') openNew();
    else if (button.id === 'manualToggle') {
      manual = !manual;
      $('manualEntry').hidden = !manual;
      button.setAttribute('aria-expanded', manual);
      if (manual) $('sessionInput').focus();
    } else if (button.id === 'batchCancel') {
      clearPicks();
      drawList();
    } else if (button.id === 'batchStart') {
      if (batchPlan) changePlan([...picked], batchPlan, true);
      else switchTargets([...picked], true);
    } else if (button.id === 'batchStop') switchTargets([...picked], false);
    else if (button.id === 'prevPage' || button.id === 'nextPage') {
      pageNumber += button.id === 'prevPage' ? -1 : 1;
      drawList();
      $('sessionSearch').scrollIntoView?.({ block: 'center' });
    }
  });
  return {
    entry,
    page,
    openNew,
    drawList,
    setDirectory,
    clearPicks,
    caption,
    describe(id) {
      return caption(id) + ' · ' + label(id);
    },
    list() {
      return [...indexSessions(allRows()).values()].map((s) => ({
        id: s.id,
        name: caption(s.id),
        active: active(s),
        paused: s.paused,
        group: kind(s.id) === '群聊',
      }));
    },
    showActive() {
      clearPicks();
      scope = 'group';
      status = 'on';
      pageNumber = 0;
      search = '';
    },
    reset() {
      entry.targets = [];
      search = status = adapter = '';
      pageNumber = 0;
      loaded = manual = false;
      failed = 0;
      names.clear();
      discovered.clear();
      clearPicks();
    },
  };
}
