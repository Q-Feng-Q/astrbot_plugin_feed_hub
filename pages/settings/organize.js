'use strict';

// 除了显式保存，面板里的选择只保存在当前对话框。批量设置只发送有意改动的字段。
function createOrganizer({
  $,
  esc,
  sessions,
  setup,
  allRows,
  quick,
  openPicker,
  manager,
  flush,
  getState,
  post,
}) {
  const drawer = $('sessionDrawer'),
    groupModal = $('groupManager'),
    archive = $('archive');
  const selected = (id) => Array.from($(id).querySelectorAll('input:checked'), (el) => el.value);
  const option = (value, label) => `<option value="${esc(value)}">${esc(label)}</option>`;
  function hint(id, text = '', warning = false) {
    $(id).textContent = text;
    $(id).className = warning ? 'warn' : '';
  }
  $('closeDrawer').onclick = () => drawer.close();
  $('closeGroups').onclick = () => groupModal.close();
  $('closeArchive').onclick = () => archive.close();
  function settings(ids, session) {
    const single = !!session,
      { ui, config } = getState(),
      id = ids[0];
    const opts = single ? ui.rules?.[id] || {} : {},
      q = opts.quiet;
    const groups = ui.groups || [],
      plans = sessions.getPlans(),
      rows = allRows();
    const checked = rows
      .filter((r) => (!session?.selected.size && !session?.watched) || session.selected.has(r.obj))
      .map((r) => r.key);
    const match = opts.plan
      ? plans.find((p) => p.key.startsWith('mine:') && p.name === opts.plan)
      : [...plans]
          .reverse()
          .find(
            (p) => p.items.length === checked.length && p.items.every((k) => checked.includes(k)),
          );
    $('drawerTitle').textContent = single ? sessions.caption(id) : '批量设置时间';
    $('drawerDetail').textContent = single
      ? id
      : '已选 ' + ids.length + ' 个会话，保留各自的订阅和开关。';
    $('drawerBody').innerHTML = `
      ${!config.push_enabled ? '<p class="warn">主动推送已全局暂停。设置将在恢复后生效。</p>' : ''}
      ${
        single
          ? `<section class="drawer-summary"><label class="switch"><input role="switch" type="checkbox" id="drawerEnabled" ${(session.selected.size || session.watched) && !session.paused ? 'checked' : ''}>开启该会话推送</label>
      <div class="slot"><label for="drawerPlan">推送方案</label><select id="drawerPlan">
        <option value="">自选资讯</option>
        ${plans
          .filter((p) => !p.key.startsWith('mine:'))
          .map((p) => option(p.key, p.name))
          .join('')}
        ${
          ui.plans.length
            ? '<optgroup label="我的方案">' +
              plans
                .filter((p) => p.key.startsWith('mine:'))
                .map((p) => option(p.key, p.name))
                .join('') +
              '</optgroup>'
            : ''
        }
      </select></div>
      <label class="checkbox-line" id="syncLine"><input type="checkbox" id="drawerSync" ${opts.plan ? 'checked' : ''}>跟随方案同步来源</label>
      <details class="drawer-choices" ${match ? '' : 'open'}><summary id="drawerChoiceCount"></summary><div class="slot"><button id="drawerAll">全选</button><button id="drawerClear">清空</button></div>
      <div id="drawerChoices" class="chip-grid">${rows.map((r) => `<label title="${esc(r.name)}"><input type="checkbox" value="${esc(r.key)}" ${checked.includes(r.key) ? 'checked' : ''}>${esc(r.name)}${!r.obj.enabled ? '<small>已关</small>' : ''}</label>`).join('')}</div></details><div id="drawerSetup" class="selection-setup" hidden></div></section>`
          : ''
      }
      <section id="steamLine">
        <div class="slot"><label for="drawerSteam">Steam 折扣榜</label><select id="drawerSteam">
        ${single ? '' : '<option value="keep">保留各自榜单</option>'}
        <option value="hot">热门折扣</option><option value="low">史低（含新史低）</option><option value="new">仅新史低</option></select></div>
        <p>只影响已订阅的 Steam 折扣榜。关注的游戏会按各自条件单独提醒。</p>
      </section>
      <section>
        <h3>推送时间</h3>
        <div class="slot"><label for="drawerMode">发送方式</label>
          <select id="drawerMode">${single ? '' : '<option value="keep">保留各自时间</option>'}<option value="default">跟随来源</option><option value="fixed">固定时间逐条发</option><option value="digest">合并早报</option></select>
        </div>
        <div class="slot" id="timeLine"><label for="drawerTime">每天发送</label><input type="time" id="drawerTime" value="${esc(opts.time || '08:00')}"></div>
        <p id="modeNote"></p>
      </section>
      <section>
        <div class="slot"><label for="quietMode">免打扰</label>
          <select id="quietMode">${single ? '' : '<option value="keep">保留各自设置</option>'}<option value="off">关闭</option><option value="delay">结束后延发</option><option value="skip">直接跳过</option></select>
        </div>
        <div id="quietFields">
          <div class="quiet-times"><label>开始<input type="time" id="quietStart" value="${esc(q?.start || '23:00')}"></label><label>结束<input type="time" id="quietEnd" value="${esc(q?.end || '07:00')}"></label></div>
          <p>按服务器时间，可跨午夜。免打扰时段内也会阻止手动推送和测试发送。</p>
        </div>
      </section>
      ${single && groups.length ? `<section><h3>会话分组</h3><div id="drawerGroups" class="chip-grid">${groups.map((g) => `<label><input type="checkbox" value="${esc(g.name)}" ${g.targets.includes(id) ? 'checked' : ''}>${esc(g.name)}</label>`).join('')}</div></section>` : ''}
    `;
    const plan = $('drawerPlan'),
      sync = $('drawerSync'),
      mode = $('drawerMode'),
      quiet = $('quietMode');
    const board = $('drawerSteam');
    board.value = single ? opts.steam || 'hot' : 'keep';
    mode.value = single ? opts.mode || 'default' : 'keep';
    quiet.value = single ? q?.action || 'off' : 'keep';
    const current = () => plans.find((p) => p.key === plan?.value);
    const linked = () => single && plan.value.startsWith('mine:') && sync.checked;
    function draw() {
      const timed = ['fixed', 'digest'].includes(mode.value),
        muted = ['delay', 'skip'].includes(quiet.value);
      $('timeLine').hidden = !timed;
      $('quietFields').hidden = !muted;
      $('modeNote').textContent = timed
        ? (mode.value === 'digest'
            ? '已开启的内置来源合成一条文字早报。'
            : '已开启的内置来源在同一时间分别推送。') +
          '按服务器时间，替代原计划。已选择「仅手动获取」的来源除外，RSS 仍按更新发送。'
        : mode.value === 'keep'
          ? '保留原有推送方式和时间。'
          : '各来源按原有定时发送，RSS 有更新时发送。';
      $('previewDigest').hidden = !(single && mode.value === 'digest' && session.selected.size);
      let warning = '',
        message = '';
      if (single) {
        const keys = selected('drawerChoices');
        const count = keys.length;
        setup.selection(
          $('drawerSetup'),
          rows.filter((r) => keys.includes(r.key)),
          draw,
        );
        $('syncLine').hidden = !plan.value.startsWith('mine:');
        $('drawerChoiceCount').textContent = '选择资讯 · ' + count + ' / ' + rows.length;
        $('steamLine').hidden = !keys.includes('src_steam');
        if (!count && session.watched) message = '仅保留已关注的 ' + session.watched + ' 款游戏。';
        else if (!count) warning = '请至少选一个资讯来源。';
        else if (linked()) message = '方案更新时，仅同步资讯来源，保留该会话的时间和开关。';
        else if (opts.plan) message = '保存后将解除与「' + opts.plan + '」的同步。';
        else if (!$('drawerEnabled').checked) message = '会话保持关闭，设置会保留。';
        else if (plan.value.startsWith('mine:'))
          message = '仅复制一次。开启同步后才会跟随方案更新。';
      } else if (mode.value === 'keep' && quiet.value === 'keep' && board.value === 'keep')
        message = '可批量更改时间、免打扰或 Steam 榜单。';
      if (timed && !$('drawerTime').value) warning = '请选择推送时间。';
      if (
        muted &&
        (!$('quietStart').value ||
          !$('quietEnd').value ||
          $('quietStart').value === $('quietEnd').value)
      )
        warning = '请选择不同的免打扰开始和结束时间。';
      $('saveDrawer').disabled =
        !!warning ||
        (!single && mode.value === 'keep' && quiet.value === 'keep' && board.value === 'keep');
      hint('drawerHint', warning || message, !!warning);
    }
    if (single) {
      plan.value = match?.key || '';
      const mark = (items) => {
        for (const input of $('drawerChoices').querySelectorAll('input'))
          input.checked = items.includes(input.value);
        draw();
      };
      plan.onchange = () => {
        sync.checked = false;
        if (current()) mark(current().items);
        else $('drawerChoices').closest('details').open = true;
        draw();
      };
      $('drawerChoices').onchange = () => {
        plan.value = '';
        sync.checked = false;
        draw();
      };
      $('drawerAll').onclick = () => {
        plan.value = 'all';
        sync.checked = false;
        mark(current().items);
      };
      $('drawerClear').onclick = () => {
        plan.value = '';
        sync.checked = false;
        mark([]);
      };
      $('previewDigest').onclick = () => manager.preview({ source: 'digest', target: id });
    }
    $('drawerBody').onchange = draw;
    for (const el of $('drawerBody').querySelectorAll('input[type=time]')) el.oninput = draw;
    $('saveDrawer').onclick = () => {
      const options = {};
      if (board.value !== 'keep' && !$('steamLine').hidden) options.steam = board.value;
      if (mode.value !== 'keep') {
        options.mode = mode.value;
        if (mode.value !== 'default') options.time = $('drawerTime').value;
      }
      if (quiet.value !== 'keep')
        options.quiet =
          quiet.value === 'off'
            ? null
            : { start: $('quietStart').value, end: $('quietEnd').value, action: quiet.value };
      const payload = { targets: ids, mode: single ? 'replace' : 'settings', options };
      if (single) {
        options.plan = linked() ? current().name : '';
        payload.items = selected('drawerChoices');
        payload.enabled = $('drawerEnabled').checked;
        // 给尚未订阅的会话只改分组或时间，保留未订阅状态和首次开启时默认全选的行为。
        if (
          !session.selected.size &&
          !session.watched &&
          !payload.enabled &&
          !options.plan &&
          payload.items.length === rows.length
        ) {
          payload.mode = 'settings';
          delete payload.enabled;
          delete payload.items;
        }
        if (groups.length) payload.memberships = selected('drawerGroups');
      }
      quick(
        payload,
        single
          ? '已保存「' + sessions.caption(id) + '」的推送设置。'
          : '已更新 ' + ids.length + ' 个会话的推送设置。',
        () => {
          sessions.clearPicks();
          drawer.close();
        },
      );
    };
    draw();
    drawer.showModal();
    $('drawerBody').scrollTop = 0;
  }

  function groups(ids) {
    const all = getState().ui.groups || [],
      batch = ids.length > 0;
    const main = $('groupBody'),
      actions = $('groupActions');
    function save(next, text) {
      return quick({ action: 'preferences', groups: next }, text, () => {
        sessions.clearPicks();
        groupModal.close();
      });
    }
    function list() {
      $('groupTitle').textContent = batch ? '加入分组' : '管理分组';
      main.innerHTML = `<p>${batch ? '已选 ' + ids.length + ' 个会话，可同时加入多个分组。' : '分组用于筛选和批量操作，加入分组不会自动开启推送。'}</p>
        <div class="group-list">${all
          .map(({ name, targets }, i) =>
            batch
              ? `<label><input type="checkbox" value="${i}"><span>${esc(name)}</span><small>${targets.length} 个会话</small></label>`
              : `<button data-edit-group="${i}"><strong>${esc(name)}</strong><small>${targets.length} 个会话 · 编辑</small></button>`,
          )
          .join('')}</div>`;
      hint('groupHint', all.length ? '' : '还没有分组，可以先新建一个。');
      actions.innerHTML = `<button id="newGroup" class="${all.length ? '' : 'primary'}">＋ 新建分组</button>${batch && all.length ? '<button class="primary" id="joinGroups" disabled>加入所选</button>' : ''}`;
      $('newGroup').onclick = () => edit(-1);
      for (const b of main.querySelectorAll('[data-edit-group]'))
        b.onclick = () => edit(+b.dataset.editGroup);
      if ($('joinGroups')) {
        main.onchange = () => ($('joinGroups').disabled = !selected('groupBody').length);
        $('joinGroups').onclick = () => {
          const chosen = selected('groupBody').map(Number);
          save(
            all.map((g, i) =>
              chosen.includes(i)
                ? { name: g.name, targets: [...new Set([...g.targets, ...ids])] }
                : g,
            ),
            '已加入 ' + chosen.length + ' 个分组。',
          );
        };
      }
    }
    function edit(i) {
      const draft = { targets: [...(all[i]?.targets || ids)] };
      let removing = false;
      main.onchange = null;
      $('groupTitle').textContent = i < 0 ? '新建分组' : '编辑分组';
      main.innerHTML = `<label class="stack">分组名称<input type="text" id="groupName" maxlength="40" placeholder="例如 工作群、游戏群" value="${esc(all[i]?.name || '')}"></label>
        <div class="slot"><strong id="memberTotal"></strong><button id="groupPick">选择会话</button></div>
        <div class="group-list" id="memberList"></div>`;
      actions.innerHTML = `<button id="backGroups">返回</button>${i >= 0 ? '<button id="removeGroup" class="danger">删除分组</button>' : ''}<button class="primary" id="saveGroup">保存分组</button>`;
      const name = $('groupName');
      function changed() {
        removing = false;
        if (i >= 0) $('removeGroup').textContent = '删除分组';
        const duplicate = all.some(
          (g, n) => n !== i && g.name.toLowerCase() === name.value.trim().toLowerCase(),
        );
        $('saveGroup').disabled = !name.value.trim() || duplicate;
        hint('groupHint', duplicate ? '分组名已存在。' : '移出分组不会停止推送。', duplicate);
      }
      function members() {
        $('memberTotal').textContent = '已选 ' + draft.targets.length + ' 个会话';
        $('memberList').innerHTML = draft.targets
          .map(
            (id, n) =>
              `<div><span>${esc(sessions.describe(id))}</span><button data-remove-member="${n}" aria-label="移出${esc(sessions.describe(id))}">移出</button></div>`,
          )
          .join('');
        changed();
      }
      $('backGroups').onclick = list;
      $('groupPick').onclick = () => openPicker({ obj: draft, key: 'targets', done: members });
      $('memberList').onclick = (e) => {
        const n = e.target.closest('button')?.dataset.removeMember;
        if (n !== undefined) {
          draft.targets.splice(+n, 1);
          members();
        }
      };
      name.oninput = changed;
      $('saveGroup').onclick = () => {
        const next = [...all];
        next[i < 0 ? all.length : i] = { name: name.value.trim(), targets: draft.targets };
        save(next, '分组已保存，共 ' + draft.targets.length + ' 个会话。');
      };
      if (i >= 0)
        $('removeGroup').onclick = () => {
          if (removing)
            return save(
              all.filter((_, n) => n !== i),
              '分组已删除，推送设置已保留。',
            );
          removing = true;
          $('removeGroup').textContent = '确认删除';
          hint('groupHint', '删除此分组后，成员的订阅和推送开关将保留。', true);
        };
      members();
      name.focus();
    }
    list();
    groupModal.showModal();
    if (!all.length) edit(-1);
  }

  // 只有明确确认后才提交恢复，若配置版本变化则要求重新检查。
  const archiveBody = $('archiveBody'),
    archiveActions = $('archiveActions');
  let generation = 0;
  function openArchive(title, text) {
    $('archiveTitle').textContent = title;
    archiveBody.replaceChildren();
    archiveActions.replaceChildren();
    hint('archiveHint', text);
    archive.showModal();
    return ++generation;
  }
  const current = (n) => archive.open && n === generation;
  async function exportFile() {
    const n = openArchive('导出配置', '正在读取配置…');
    try {
      if (!(await flush())) throw new Error('设置尚未保存，请先修正配置。');
      if (!current(n)) return;
      const data = await post({ action: 'export', revision: getState().revision });
      if (!current(n)) return;
      const file = JSON.stringify(data);
      archiveBody.innerHTML = `<p>备份含会话 ID、游戏关注、订阅地址、分组和推送规则，请妥善保存。</p>
        <p>不包含 API 密钥、历史记录、已发送标记或待发送队列。已识别的私密订阅地址将在恢复时沿用当前同名订阅。</p>
        <details class="archive-copy"><summary>下载受限时，展开复制 JSON</summary><textarea readonly rows="7" aria-label="备份内容" id="backupJSON"></textarea><button id="copyBackup">选中并复制</button></details>`;
      $('backupJSON').value = file;
      $('copyBackup').onclick = async () => {
        $('backupJSON').select();
        try {
          await navigator.clipboard.writeText(file);
          if (current(n)) hint('archiveHint', '已复制，请保存为本地 JSON 文件。');
        } catch {
          if (current(n)) hint('archiveHint', '已选中内容，请使用系统复制操作。');
        }
      };
      archiveActions.innerHTML =
        '<button class="primary" id="downloadBackup">下载 JSON 文件</button>';
      const filename = 'astrbot_plugin_feed_hub-' + new Date().toISOString().slice(0, 10) + '.json';
      hint('archiveHint', filename);
      $('downloadBackup').onclick = () => {
        try {
          const a = document.createElement('a'),
            url = URL.createObjectURL(new Blob([file], { type: 'application/json' }));
          a.href = url;
          a.download = filename;
          archiveBody.append(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 30000);
          hint('archiveHint', '如果浏览器没有开始下载，可展开复制 JSON。');
        } catch {
          hint('archiveHint', '当前环境不支持直接下载，可展开复制 JSON。', true);
        }
      };
    } catch (e) {
      if (current(n)) hint('archiveHint', e.message, true);
    }
  }
  function importFile() {
    const n = openArchive('恢复配置', '只导入可信备份。检查内容不会修改配置。');
    archiveBody.innerHTML = `<label class="stack">选择 JSON 文件（最大 4 MB）<input type="file" id="backupFile" accept=".json,application/json"></label>
      <label class="stack">或粘贴备份内容<textarea rows="5" id="backupPaste" placeholder="粘贴每日资讯导出的 JSON"></textarea></label>
      <div id="backupReport" aria-live="polite"></div>`;
    archiveActions.innerHTML =
      '<button id="checkBackup" class="primary" disabled>检查备份</button><button class="danger" id="restoreBackup" hidden>确认覆盖当前配置</button>';
    const paste = $('backupPaste'),
      input = $('backupFile'),
      check = $('checkBackup'),
      restore = $('restoreBackup');
    let checkId = 0,
      checked = null;
    function reset() {
      ++checkId;
      checked = null;
      restore.hidden = true;
      check.disabled = !paste.value.trim();
      $('backupReport').replaceChildren();
      hint('archiveHint', '检查通过后需要再次确认。');
    }
    paste.oninput = () => {
      input.value = '';
      reset();
    };
    input.onchange = async () => {
      paste.value = '';
      reset();
      const file = input.files?.[0],
        i = checkId;
      if (!file) return;
      if (file.size > 4 * 1024 * 1024) return hint('archiveHint', '备份文件不能超过 4 MB。', true);
      try {
        const value = await file.text();
        if (current(n) && checkId === i) {
          paste.value = value;
          reset();
        }
      } catch {
        if (current(n) && checkId === i)
          hint('archiveHint', '读取失败，请重新选择或粘贴内容。', true);
      }
    };

    check.onclick = async () => {
      reset();
      const i = checkId;
      check.disabled = true;
      hint('archiveHint', '正在检查备份…');
      try {
        if (new Blob([paste.value]).size > 4 * 1024 * 1024)
          throw new Error('备份文件不能超过 4 MB。');
        const backup = JSON.parse(paste.value);
        if (!backup || typeof backup !== 'object' || Array.isArray(backup))
          throw new Error('请选择每日资讯导出的备份。');
        if (!(await flush())) throw new Error('设置尚未保存，请先修正配置。');
        if (!current(n) || checkId !== i) return;
        const { revision, ui, feeds, config } = getState();
        const report = await post({ action: 'inspect_backup', revision, backup });
        if (!current(n) || checkId !== i) return;
        const count = sessions.list().filter((s) => s.active).length;
        const status = (value) => (value ? '开启' : '暂停');
        $('backupReport').innerHTML = `<h3>从当前配置恢复到备份</h3>${[
          ['主动推送', status(config.push_enabled), status(report.push)],
          ['已开启会话', count, report.active],
          ['RSS 订阅', feeds.length, report.feeds],
          ['游戏关注', Object.values(ui.watches || {}).flat().length, report.watches],
          ['分组', ui.groups?.length || 0, report.groups],
          ['我的方案', ui.plans.length, report.plans],
        ]
          .map(
            ([key, from, to]) =>
              `<div class="slot"><span>${key}</span><strong>${esc(from)} → ${esc(to)}</strong></div>`,
          )
          .join('')}`;
        checked = { revision, backup };
        restore.hidden = false;
        hint(
          'archiveHint',
          (report.removed ? '将移除 ' + report.removed + ' 个现有 RSS 订阅。' : '') +
            '恢复会覆盖当前设置，保留本机 API 密钥及已绑定密钥的短链服务地址。请核对会话 ID 和平台。',
          true,
        );
      } catch (e) {
        if (current(n) && checkId === i)
          hint(
            'archiveHint',
            e instanceof SyntaxError ? 'JSON 格式不正确，请检查备份内容。' : e.message,
            true,
          );
      } finally {
        if (current(n) && checkId === i) check.disabled = false;
      }
    };
    restore.onclick = () => {
      if (!checked || checked.revision !== getState().revision) {
        reset();
        return hint('archiveHint', '当前配置已更新，请重新检查备份。', true);
      }
      quick(
        { action: 'restore', ...checked, confirm: true },
        '配置已恢复。可使用撤销恢复到导入前的设置。',
        () => {
          sessions.clearPicks();
          archive.close();
        },
      );
    };
  }
  archive.onclose = () => {
    if (!archive.open) {
      ++generation;
      archiveBody.replaceChildren();
      archiveActions.replaceChildren();
    }
  };
  return { settings, groups, exportFile, importFile };
}
