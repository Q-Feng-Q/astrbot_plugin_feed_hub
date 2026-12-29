'use strict';

// 同一份 targets 同时驱动来源页和会话页，避免维护两套订阅数据。
function createSessionPanel({
  $,
  esc,
  config,
  allRows,
  normalize,
  dailyPlan,
  changed,
  render,
  notice,
}) {
  const entry = { targets: [] };
  const editor = $('sessionEditor');
  const names = new Map();
  let draft,
    search = '';

  function kind(id) {
    return id.includes(':GroupMessage:')
      ? '群聊'
      : id.includes(':FriendMessage:')
        ? '私聊'
        : '会话';
  }
  function caption(id) {
    return names.get(id) || kind(id) + ' ' + (id.split(':').slice(2).join(':') || id);
  }
  function automaticCount(rows) {
    if (!config().push_enabled) return 0;
    return rows.filter(
      (row) => row.obj.enabled && (row.s ? dailyPlan(row.s) !== '仅手动' : config().rss_enabled),
    ).length;
  }
  function indexSessions() {
    const map = new Map();
    const ensure = (value) => {
      const id = normalize(value);
      if (!map.has(id)) map.set(id, { id, selected: new Set(), paused: false });
      return map.get(id);
    };
    for (const { obj } of allRows()) {
      for (const id of obj.targets) ensure(id).selected.add(obj);
    }
    for (const id of config().paused_targets) ensure(id).paused = true;
    return map;
  }
  function drawList() {
    if (!$('sessionRows')) return;
    const rows = allRows();
    const sessions = indexSessions();
    const needle = search.trim().toLowerCase();
    const visible = [...sessions.values()].filter(({ id, selected }) =>
      [id, caption(id), kind(id), ...rows.filter((r) => selected.has(r.obj)).map((r) => r.name)]
        .join(' ')
        .toLowerCase()
        .includes(needle),
    );
    $('sessionCount').textContent = '推送会话 · ' + sessions.size;
    $('sessionRows').innerHTML =
      visible
        .map(({ id, selected, paused }) => {
          const active = rows.filter((row) => selected.has(row.obj));
          const all = selected.size === rows.length;
          const preview = active.map((r) => r.name).join('、') || '尚未选择来源';
          const delivery = paused
            ? '会话已暂停'
            : !config().push_enabled
              ? '全局已暂停'
              : '自动推送 ' + automaticCount(active) + ' 项';
          const group = kind(id) === '群聊';
          return `<article class="session-card ${paused ? 'off' : ''}">
        <div class="identity">
          <span class="badge ${group ? '' : 'tone1'}">${group ? '群' : kind(id) === '私聊' ? '私' : '聊'}</span>
          <span><strong>${esc(caption(id))}</strong><small>${esc(id)}</small></span>
        </div>
        <div class="session-overview">
          <strong class="count">${all ? '全部推送' : '自定义'} · ${selected.size}/${rows.length} · ${delivery}</strong>
          <small title="${esc(preview)}">${esc(preview)}</small>
        </div>
        <div class="actions">
          <label class="switch"><input type="checkbox" role="switch" aria-label="${esc(caption(id))} 的推送" data-pause-session="${esc(id)}" ${paused ? '' : 'checked'}><span>${paused ? '已暂停' : '已开启'}</span></label>
          <button data-edit-session="${esc(id)}">设置资讯</button>
        </div>
      </article>`;
        })
        .join('') ||
      `<div class="box empty"><h2>${sessions.size ? '没有匹配的会话' : '尚未添加推送会话'}</h2><p>${sessions.size ? '可按群名、会话标识或资讯名称搜索。' : '选择会话或填入群号，即可为每个群聊和私聊分别指定资讯。'}</p></div>`;
  }
  function setNames(list) {
    for (const { umo, name } of list) if (name) names.set(umo, name);
    drawList();
  }
  function page(ref, platformField, platforms) {
    return `<div class="box new-session">
      <h2>按会话设置推送</h2>
      <p>新增会话默认全选当前内置源和 RSS。已添加的会话保留原有选择，暂停后可随时恢复。</p>
      <div class="session-entry">
        <input id="sessionInput" aria-label="群号或完整会话" data-ref="${ref}" value="${esc(entry.targets.join('，'))}" placeholder="输入群号或 /sid 返回的完整会话">
        <button data-pick="${ref}">选择会话</button>
        <button class="primary" id="addSession">添加会话</button>
      </div>
      <details class="platform-options" ${platforms.length !== 1 || config().group_platform ? 'open' : ''}>
        <summary>群号对应的平台 · <span id="platformCaption">${esc(config().group_platform || (platforms.length === 1 ? platforms[0] : '请指定平台 ID'))}</span></summary>
        ${platformField}
        <datalist id="adapters">${platforms.map((p) => '<option value="' + esc(p) + '"></option>').join('')}</datalist>
      </details>
    </div>
    <div class="tools session-tools"><h2 id="sessionCount">推送会话</h2><input id="sessionSearch" type="search" placeholder="搜索群名、会话或资讯" aria-label="搜索推送会话" value="${esc(search)}"></div>
    <div id="sessionRows"></div>`;
  }

  function optionDetail(row) {
    if (!row.obj.enabled) return '来源已关闭';
    if (row.s) return dailyPlan(row.s);
    if (!config().push_enabled || !config().rss_enabled) return '轮询已暂停';
    return 'RSS · 有更新时发送';
  }
  function showEditor(ids, existing, skipped = 0) {
    const rows = allRows();
    const selected = existing ? new Set(existing.selected) : new Set(rows.map((r) => r.obj));
    draft = { ids, rows, selected, existing };
    $('sessionTitle').textContent = existing ? '设置推送资讯' : '添加推送会话';
    $('sessionTarget').textContent =
      ids.map((id) => (names.has(id) ? caption(id) + ' · ' + id : id)).join('、') +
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
    const ids = [...new Set(entry.targets.map(normalize))];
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
    const known = indexSessions();
    const fresh = ids.filter((id) => !known.has(id));
    if (ids.length === 1 && known.has(ids[0])) {
      showEditor(ids, known.get(ids[0]));
      draft.fromEntry = true;
      return;
    }
    if (!fresh.length) {
      notice('所选会话均已添加，请点击各会话的「设置资讯」单独调整。', true);
      return;
    }
    showEditor(fresh, null, ids.length - fresh.length);
  }
  function showCount() {
    const { selected, rows, existing } = draft;
    const auto = automaticCount(rows.filter(({ obj }) => selected.has(obj)));
    draft.confirmDelete = false;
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
  function setPaused(id, paused) {
    const values = config().paused_targets.filter((v) => normalize(v) !== id);
    if (paused) values.push(id);
    config().paused_targets = values;
  }
  function apply(remove = false) {
    const { ids, selected, rows, existing, fromEntry } = draft;
    if (!remove && !selected.size) return;
    const affected = new Set(ids);
    for (const { obj } of rows) {
      const keep = obj.targets.filter((value) => !affected.has(normalize(value)));
      if (!remove && selected.has(obj)) {
        if (existing && existing.selected.has(obj)) continue;
        keep.push(...ids);
      }
      obj.targets = keep;
    }
    if (remove) setPaused(ids[0], false);
    if (!existing || fromEntry) {
      entry.targets = [];
      search = '';
    }
    editor.close();
    changed();
    render();
    notice(
      remove
        ? '已从草稿移除该会话，保存后将取消它的推送和待补发记录。'
        : '已为 ' + ids.length + ' 个会话选择 ' + selected.size + ' 个来源。点击「保存更改」生效。',
    );
  }
  $('applySession').onclick = () => apply();
  $('deleteSession').onclick = () => {
    if (!draft.existing) return;
    if (draft.confirmDelete) return apply(true);
    draft.confirmDelete = true;
    $('deleteSession').textContent = '确认移除会话';
    $('sessionHint').textContent = '移除后，此会话将退出所有资讯和 RSS 订阅。其他会话不受影响。';
  };
  $('content').addEventListener('input', ({ target }) => {
    if (target.id === 'sessionSearch') {
      search = target.value;
      drawList();
    } else if (target.dataset.pauseSession !== undefined) {
      const id = target.dataset.pauseSession;
      setPaused(id, !target.checked);
      drawList();
      Array.from($('sessionRows').querySelectorAll('[data-pause-session]'))
        .find((input) => input.dataset.pauseSession === id)
        ?.focus({ preventScroll: true });
      changed();
    }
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
    if (button.id === 'addSession') openNew();
    const id = button.dataset.editSession;
    if (id) showEditor([id], indexSessions().get(id));
  });
  return {
    entry,
    page,
    openNew,
    drawList,
    setNames,
    reset() {
      entry.targets = [];
      search = '';
      names.clear();
    },
  };
}
