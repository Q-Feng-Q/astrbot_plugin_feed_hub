'use strict';

function createManager({
  $,
  esc,
  post,
  getState,
  allRows,
  sessions,
  normalize,
  flush,
  go,
  openPicker,
  addFeed,
  removeFeed,
  historyPanel,
  openGroup,
}) {
  const modal = $('manager'),
    title = $('managerTitle'),
    body = $('managerBody'),
    actions = $('managerActions'),
    hint = $('managerHint');
  let generation = 0,
    overviewId = 0,
    totals;
  function current(n) {
    return modal.open && generation === n;
  }
  function status(text = '', warn = false) {
    hint.textContent = text;
    hint.hidden = !text;
    hint.className = warn ? 'warn' : '';
  }
  function show(heading, html = '') {
    title.textContent = heading;
    body.innerHTML = html;
    actions.replaceChildren();
    status();
    if (!modal.open) modal.showModal();
    body.scrollTop = 0;
    return ++generation;
  }
  function action(text, fn, style = 'primary') {
    const button = document.createElement('button');
    button.textContent = text;
    button.className = style;
    button.onclick = fn;
    actions.append(button);
    return button;
  }
  $('closeManager').onclick = () => modal.close();
  function diagnostics() {
    const state = getState(),
      cfg = state.config;
    const issues = [];
    const jump = (msg, label, tab, obj, key) =>
      issues.push({
        msg,
        label,
        run() {
          if (key) openGroup(key);
          go(tab, obj);
          if (key) {
            const block = document.querySelector('[data-fold="' + key + '"]');
            if (block) {
              block.open = true;
              block.scrollIntoView?.({ block: 'center' });
              block
                .querySelector('input[type=password],input,select')
                ?.focus({ preventScroll: true });
            }
          }
        },
      });
    if (!cfg.push_enabled) jump('全局主动推送已暂停', '查看开关', 'settings');
    if (!cfg.rss_enabled && state.feeds.some((f) => f.enabled))
      jump('RSS 轮询已暂停', '查看开关', 'feeds');
    if (
      allRows().some((r) => r.obj.enabled && r.obj.shorten_link) &&
      (!cfg.shortlink_api_base || cfg.shortlink_api_key === '')
    )
      jump(
        '已启用短链，但未配置完整的服务地址和密钥。当前会保留原链接。',
        '设置短链',
        'settings',
        null,
        'short',
      );
    const paused = new Set(cfg.paused_targets.map(normalize));
    for (const { name, s, obj, key } of allRows()) {
      if (!obj.enabled) continue;
      const tab = s ? 'sources' : 'feeds';
      if (s?.key === 'game' && obj.rawg_api_key === '')
        jump(name + ' 缺少 RAWG API Key', '填写密钥', tab, obj, key);
      if (!s && state.feed_status[obj.key]?.failed)
        jump(name + ' 上次抓取失败', '检查订阅', tab, obj);
      const scheduled = s
        ? obj.schedule
          ? obj.schedule !== 'off'
          : s.cadence === 'daily'
            ? cfg.daily_push_time
            : cfg.hot_push_cron
        : cfg.rss_enabled;
      if (scheduled && !obj.targets.length) jump(name + ' 未设置接收会话', '选择会话', tab, obj);
      else if (scheduled && obj.targets.every((id) => paused.has(normalize(id))))
        jump(name + ' 的接收会话均已暂停', '查看会话', 'targets');
    }
    if (totals?.failed || totals?.errors)
      issues.unshift({
        msg: '今天有 ' + totals.errors + ' 次抓取失败，' + totals.failed + ' 次未送达。',
        label: '查看记录',
        run: () => openHistory('issues'),
      });
    return issues;
  }
  function diagnose() {
    const issues = diagnostics();
    show(
      '运行诊断',
      issues.length
        ? issues
            .map(
              ({ msg, label }, i) =>
                `<div class="diagnosis"><span>${esc(msg)}</span><button data-issue="${i}">${esc(label)}</button></div>`,
            )
            .join('')
        : '<p>当前未发现需要处理的配置问题。</p>',
    );
    for (const b of body.querySelectorAll('[data-issue]'))
      b.onclick = () => {
        modal.close();
        issues[b.dataset.issue].run();
      };
    status('未设置接收会话的来源仍可手动获取。');
  }
  function stats() {
    if (!getState()) return;
    const active = sessions.list().filter((s) => s.active && s.group).length;
    const count = diagnostics().length;
    const errors = totals ? totals.failed + totals.errors : null;
    const paused = !getState().config.push_enabled;
    $('overview').innerHTML =
      `<button id="health" class="${count ? 'attention' : 'good'}"><i></i>${paused ? '推送已暂停' : count ? count + ' 项待检查' : '运行正常'}</button>
    <button id="activeGroups"><strong>${active}</strong> 个推送群</button>
    <button id="todaySent"><span>今日推送</span> <strong>${totals?.sent ?? '—'}</strong> 次</button>
    <button id="todayFailed" class="${errors ? 'attention' : ''}" title="今日抓取失败与未送达次数">失败 <strong>${errors ?? '—'}</strong> 次</button>`;
  }
  function openHistory(delivery) {
    historyPanel.open({ period: 'today', status: '', delivery, merge: false });
    go('history');
  }
  $('overview').onclick = ({ target }) => {
    const id = target.closest('button')?.id;
    if (id === 'health') diagnose();
    else if (id === 'activeGroups') {
      sessions.showActive();
      go('targets');
    } else if (id === 'todaySent') openHistory('sent');
    else if (id === 'todayFailed') openHistory('issues');
  };
  function today(id) {
    if (!totals) return '—';
    const counts = totals.by_target?.[id];
    return (
      `<strong>${esc(counts?.sent || 0)}</strong> 次` +
      (counts?.failed ? `<small>失败 ${esc(counts.failed)}</small>` : '')
    );
  }
  async function overview() {
    const n = ++overviewId;
    try {
      const data = await post({ action: 'overview' });
      if (overviewId === n) totals = data;
    } catch {
      if (overviewId === n) totals = null;
    }
    if (overviewId === n) {
      stats();
      for (const cell of document.querySelectorAll('[data-today-umo]'))
        cell.innerHTML = today(cell.dataset.todayUmo);
    }
  }
  async function timetable(id) {
    const n = show(sessions.caption(id) + ' · 今日计划', '<p>正在读取推送计划…</p>');
    try {
      if (!(await flush())) throw new Error('设置未保存，请先修正配置。');
      const { date, now, times, other, enabled, quiet } = await post({
        action: 'timetable',
        target: id,
      });
      if (!current(n)) return;
      body.innerHTML =
        `<p>${esc(date)} · 服务器时间 ${esc(now)} · ${esc(id)}</p>` +
        (enabled ? '' : '<p class="warn">推送已暂停。以下仅展示原计划。</p>') +
        (quiet
          ? `<p>免打扰 ${esc(quiet.start)} – ${esc(quiet.end)} · ${quiet.action === 'delay' ? '延后发送' : '跳过推送'}</p>`
          : '') +
        (times.length
          ? '<div class="agenda">' +
            times
              .map(
                ({ clock, names }) =>
                  `<div class="${clock < now ? 'past' : ''}"><time>${esc(clock)}</time><span>${esc(names.join('、'))}</span></div>`,
              )
              .join('') +
            '</div>'
          : '<p>今天没有定时推送。</p>') +
        other
          .map(
            (r) =>
              `<div class="diagnosis"><span>${esc(r.name)}</span><small>${esc(r.plan)}</small></div>`,
          )
          .join('');
      status('计划时间不代表发送结果，实际送达情况请查看运营记录。');
      action(
        '查看运营记录',
        () => {
          modal.close();
          historyPanel.open({ period: 'today', status: '', target: id, merge: false });
          go('history');
        },
        '',
      );
    } catch (error) {
      if (current(n)) body.textContent = error.message;
    }
  }

  function renderPart(part) {
    if (part.type === 'image_url') {
      try {
        const url = new URL(part.value);
        if (['http:', 'https:'].includes(url.protocol))
          return `<img alt="预览图片加载失败，请检查来源。" referrerpolicy="no-referrer" src="${esc(url.href)}">`;
      } catch {}
      return '<small>图片地址不可用。</small>';
    }
    return `<pre>${esc(part.value)}</pre>`;
  }
  async function preview({ obj, source, uid, target }) {
    const n = show(uid ? '预览补发内容' : '内容预览', '<p>正在准备预览，不会发送消息…</p>');
    try {
      if (!(await flush())) throw new Error('配置尚未保存，请修正设置后再预览。');
      if (!current(n)) return;
      if (obj) source = allRows().find((r) => r.obj === obj)?.key;
      const data = await post(
        uid ? { action: 'preview', uid } : { action: 'preview', source, target },
      );
      overview();
      if (!current(n)) return;
      title.textContent = data.name + (uid ? ' · 补发文字版' : ' · 预览');
      body.innerHTML =
        '<div class="preview">' +
        data.parts.map(renderPart).join('') +
        '</div><div id="sendTarget"></div>';
      const zone = $('sendTarget');
      if (data.target) {
        zone.innerHTML =
          '<p>' + (uid ? '补发到 ' : '测试会话 · ') + esc(sessions.describe(data.target)) + '</p>';
        status(
          uid
            ? '仅保留原记录中的文字，不含原图或链接。尚未发送。'
            : '按已保存的内置资讯生成，不含 RSS。预览不会发送消息。',
        );
      } else status('预览不会发消息。内容在 10 分钟内可向一个会话测试发送一次。');
      if (!getState().config.push_enabled) {
        status('全局主动推送已暂停，仅可预览。');
        return;
      }
      action(uid ? '补发到原会话' : '测试推送', () =>
        data.target ? confirm(data.target) : choose(),
      );
      function choose() {
        actions.replaceChildren();
        status('只发送给选中的一个会话，不改变订阅设置。');
        zone.innerHTML = `<label class="field">选择测试会话<input type="search" id="testFind" placeholder="搜索群名、号码或平台"></label>
          <select aria-label="本次接收会话" id="testRecipient"></select>
          <details id="manualTest"><summary>手动指定会话</summary><input type="text" aria-label="手动测试目标" id="testRaw" placeholder="一个群号或完整会话"></details>`;
        const list = sessions
          .list()
          .filter((s) => !s.paused)
          .sort((a, b) => Number(b.active) - Number(a.active));
        const options = () => {
          const q = $('testFind').value.trim().toLowerCase();
          $('testRecipient').replaceChildren(
            new Option('请选择会话', ''),
            ...list
              .filter((s) => (s.name + ' ' + s.id).toLowerCase().includes(q))
              .map((s) => new Option(sessions.describe(s.id), s.id)),
          );
        };
        options();
        if (target) $('testRecipient').value = target;
        $('testFind').oninput = options;
        $('testRaw').oninput = () => {
          $('testRecipient').value = '';
        };
        $('testRecipient').onchange = () => {
          $('testRaw').value = '';
        };
        action('下一步', () => confirm(normalize($('testRaw').value || $('testRecipient').value)));
        $('testFind').focus();
        zone.scrollIntoView?.({ block: 'nearest' });
      }
      function confirm(id) {
        if (
          !/^[^:\s]+:(GroupMessage|FriendMessage|OtherMessage):\S+$/.test(id) ||
          /[,，]/.test(id)
        ) {
          status('请选择一个接收会话。仅填群号时请先配置唯一的 QQ 平台。', true);
          return;
        }
        if (sessions.list().some((s) => s.id === id && s.paused)) {
          status('这个会话已暂停，请先在推送管理中恢复。', true);
          return;
        }
        actions.replaceChildren();
        zone.innerHTML = `<div class="confirm-target"><small>将实际发送到</small><strong>${esc(sessions.caption(id))}</strong><small>${esc(id)}</small></div>`;
        zone.scrollIntoView?.({ block: 'nearest' });
        status('请核对接收会话。确认后会立即发送上面的内容。', true);
        action('取消', () => modal.close(), '');
        if (!data.target) action('重选会话', choose, '');
        action(uid ? '确认补发' : '确认发送', async () => {
          actions.replaceChildren();
          status('正在发送，请勿重复操作…');
          try {
            const result = await post({
              action: 'send_preview',
              token: data.token,
              confirm: true,
              target: id,
            });
            if (!result.sent) throw new Error('未能确认发送结果，请查看运营记录。');
            if (current(n)) {
              status('已发送到「' + sessions.caption(id) + '」。');
              action('完成', () => modal.close());
            }
          } catch (error) {
            if (current(n)) status(error.message, true);
          } finally {
            overview();
            if ($('historyList')) historyPanel.refresh();
          }
        });
      }
    } catch (error) {
      overview();
      if (current(n)) {
        body.textContent = error.message;
        action('重新预览', () => preview({ obj, source, uid, target }), '');
      }
    }
  }
  function deleteRSS(obj) {
    show(
      '删除 RSS 订阅？',
      '<p>将移除「' +
        esc(obj.name) +
        '」的订阅、过滤设置和待发送内容。已保存方案中也会移除这一项。</p>',
    );
    action('保留', () => modal.close(), '');
    action(
      '确认删除',
      () => {
        modal.close();
        removeFeed(obj);
      },
      'danger',
    );
  }

  function addRSS() {
    const draft = {
      name: '',
      url: '',
      enabled: true,
      targets: [],
      keywords: [],
      exclude: [],
      filters: {},
    };
    const n = show(
      '添加 RSS 订阅',
      `<div class="field"><label for="probeUrl">RSS / Atom 地址</label>
      <div class="url-probe"><input type="url" id="probeUrl" placeholder="粘贴订阅地址，自动试读"><button id="probe">检测</button></div>
      <div id="probeResult" role="status"></div></div>
      <label class="field">订阅名称<input type="text" maxlength="100" id="probeName" placeholder="自动识别，也可手动填写"></label>
      <div class="field"><div class="slot"><strong>接收会话</strong><button id="probePick">＋ 选择会话</button></div>
      <div id="probeTargets" class="recipients"></div>
      <details><summary>手动添加群号或完整会话</summary><input type="text" id="probeManual" aria-label="手动添加订阅会话" placeholder="多个会话用空格分隔"></details></div>`,
    );
    const url = $('probeUrl'),
      name = $('probeName'),
      result = $('probeResult');
    let timer,
      seq = 0,
      autoName = '';
    function draw() {
      $('probeTargets').innerHTML =
        draft.targets
          .map(
            (id, i) =>
              `<span class="recipient"><span>${esc(sessions.describe(id))}</span><button data-remove-draft="${i}" aria-label="移除${esc(sessions.caption(id))}">×</button></span>`,
          )
          .join('') || '<small>可稍后配置会话</small>';
    }
    draw();
    $('probeTargets').onclick = (e) => {
      const i = e.target.closest('[data-remove-draft]')?.dataset.removeDraft;
      if (i !== undefined) {
        draft.targets.splice(+i, 1);
        draw();
      }
    };
    $('probePick').onclick = () => openPicker({ obj: draft, key: 'targets', done: draw });
    function valid() {
      try {
        return ['http:', 'https:'].includes(new URL(url.value.trim()).protocol);
      } catch {
        return false;
      }
    }
    async function probe() {
      clearTimeout(timer);
      if (!current(n)) return;
      const order = ++seq;
      if (!valid()) {
        result.textContent = '请填写 http 或 https 订阅地址。';
        return;
      }
      result.textContent = '正在试读…';
      try {
        const data = await post({ action: 'probe', url: url.value.trim() });
        if (!current(n) || order !== seq) return;
        if (!name.value || name.value === autoName) name.value = autoName = data.name.slice(0, 100);
        result.innerHTML =
          '<small class="success">读取成功 · ' +
          esc(data.name) +
          '</small>' +
          (data.items.length
            ? '<ul>' +
              data.items
                .map((item) => `<li title="${esc(item.summary)}">${esc(item.title)}</li>`)
                .join('') +
              '</ul>'
            : '<p>订阅有效，暂时没有文章。</p>');
      } catch (error) {
        if (current(n) && order === seq)
          result.innerHTML =
            '<small class="warn">' + esc(error.message) + ' 可手动填入名称后添加。</small>';
      }
    }
    url.oninput = () => {
      clearTimeout(timer);
      seq++;
      result.textContent = '';
      if (name.value === autoName) name.value = autoName = '';
      if (url.value.trim()) timer = setTimeout(probe, 550);
    };
    $('probe').onclick = probe;
    status('保存后自动轮询。首次读取只记录现有文章，后续推送新增文章。');
    action('添加订阅', () => {
      if (!valid() || !name.value.trim()) {
        status('请填写有效地址和订阅名称。', true);
        return;
      }
      draft.name = name.value.trim();
      if (getState().feeds.some((f) => f.name.toLowerCase() === draft.name.toLowerCase())) {
        status('已有同名订阅，请修改名称。', true);
        return;
      }
      const manual = $('probeManual')
        .value.split(/[，,\s]+/)
        .filter(Boolean)
        .map(normalize);
      if (
        manual.some((id) => !/^[^:\s]+:(GroupMessage|FriendMessage|OtherMessage):\S+$/.test(id))
      ) {
        status('请检查会话或群号对应的 QQ 平台。', true);
        return;
      }
      draft.targets = [...new Set([...draft.targets, ...manual])];
      draft.url = url.value.trim();
      modal.close();
      addFeed(draft);
    });
    url.focus();
  }
  return { stats, overview, today, preview, timetable, addRSS, deleteRSS };
}
