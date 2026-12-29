'use strict';

// 名单只用于发现会话，实际订阅始终由来源的 targets 和 paused_targets 决定。
function createSessionPanel({ $, esc, config, allRows, normalize, dailyPlan, quick, notice }) {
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
    return result;
  }
  function currentPlan(session) {
    if (!session.selected.size) return 'all';
    for (const [key, plan] of presets) {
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
    for (const [key, preset] of presets) result += option(key, preset.name);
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
      <button id="manualToggle" aria-expanded="${manual}" aria-controls="manualEntry">手动添加</button>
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
    ${config().push_enabled ? '' : '<div class="box warn">主动推送已全局暂停。会话设置会保留，可在「通用设置」恢复推送。</div>'}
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
        <button id="batchStop">暂停</button><button id="batchCancel">取消</button></div>
      </div>
      <div class="session-legend"><span>暂停会保留原方案。仅自动推送的来源按计划发送，点击方案旁的说明可查看详情。</span>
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
    const initials = Array.from(name.trim())[0] || '群';
    const marked = picked.has(id);
    const description = sources.map((r) => r.name).join('、');
    const check = esc(name + ' ' + label(id));
    const recent = !discovered.has(id) && !selected.size && names.has(id);
    const unresolved = /^\d+$/.test(id);
    return `<div class="session-line session-item ${marked ? 'marked' : ''}">
      <label class="tick"><input type="checkbox" data-pick-row="${pos}" aria-label="选择${check}" ${marked ? 'checked' : ''} ${unresolved ? 'disabled' : ''}></label>
      <div class="identity"><span class="badge tone${(name.codePointAt(0) || 0) % 4}" aria-hidden="true">${esc(initials)}</span>
        <span><strong title="${esc(name)}">${esc(name)}</strong><small title="${esc(id)}">${esc(label(id))}${recent ? ' · 最近会话' : ''}</small></span>
      </div>
      <div class="session-plan">
        <select aria-label="${check}的推送方案" data-plan="${pos}" title="${esc(description)}" ${unresolved ? 'disabled' : ''}>${planOptions(session)}</select>
        <button data-edit-session="${pos}" title="${esc(description)}" aria-label="查看或修改${check}的资讯" ${unresolved ? 'disabled' : ''}>${unresolved ? '请在通用设置指定平台' : esc(planDetail(sources))}</button>
      </div>
      <label class="switch"><input type="checkbox" role="switch" aria-label="${check}的推送" data-switch="${pos}" ${enabled ? 'checked' : ''} ${unresolved ? 'disabled' : ''}><span>${enabled ? '已开' : session.paused ? '暂停' : '未开'}</span></label>
    </div>`;
  }
  function drawList() {
    if (!$('sessionRows')) return;
    const rows = allRows();
    index = indexSessions(rows);
    presets = buildPresets(rows);
    const all = [...index.values()];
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
  function showEditor(ids, existing, context = 'single', skipped = 0) {
    const rows = allRows();
    const selected = existing?.selected.size
      ? new Set(existing.selected)
      : new Set(rows.map((r) => r.obj));
    draft = { ids, rows, selected, existing, context };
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
    $('deleteSession').hidden = !existing;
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
    editor.showModal();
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
    $('deleteSession').textContent = '移除会话';
    $('selectionTotal').textContent =
      (selected.size === rows.length ? '全部推送' : '已选择') +
      ' · ' +
      selected.size +
      ' / ' +
      rows.length;
    $('applySession').disabled = !selected.size;
    $('allSessionSources').disabled = selected.size === rows.length;
    $('clearSessionSources').disabled = !selected.size;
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
    const payload = { targets: ids, mode: remove ? 'forget' : 'replace' };
    const start = context === 'batch' || (context === 'manual' && !existing);
    if (!remove) {
      payload.items = rows.filter((r) => selected.has(r.obj)).map((r) => r.key);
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
    if (data.scope) {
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
