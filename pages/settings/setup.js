'use strict';

// 概览、来源卡片、会话选择和诊断共用检查条件。只检查本地配置，不试用密钥或调用外部接口。
function createSetupGuide({
  $,
  esc,
  getState,
  allRows,
  normalize,
  schedules,
  navigate,
  saveSettings,
}) {
  let items = [],
    byRow = new Map();

  // 后端用 null 表示已保存且不回传的密钥。正在编辑的密钥只检查是否为空。
  const missingKey = (value) => value !== null && !String(value ?? '').trim();
  function validAddress(value) {
    const text = (value || '').trim();
    if (!/^https?:\/\/[^/?#]/i.test(text) || /[\\\s]/.test(text)) return false;
    try {
      const url = new URL(text);
      return !!url.hostname && !url.username && !url.password && url.port !== '0';
    } catch {
      return false;
    }
  }
  function scheduled(row, cfg) {
    if (!cfg.push_enabled) return false;
    if (!row.s) return cfg.rss_enabled;
    const plan = (row.obj.schedule || '').trim();
    if (plan) return schedules.describe(plan) !== '仅手动';
    return !!(row.s.cadence === 'daily' ? cfg.daily_push_time : cfg.hot_push_cron);
  }
  function collect() {
    const state = getState(),
      cfg = state.config;
    const rows = allRows().filter((r) => r.obj.enabled);
    items = [];
    byRow = new Map();
    function add(rows, obj, field, title, label, detail, kind = 'required', extra = []) {
      const entry = {
        index: items.length,
        rows,
        obj,
        field,
        title,
        label,
        detail,
        kind,
        fields: [field, ...extra],
      };
      items.push(entry);
      for (const r of rows) {
        if (!byRow.has(r.obj)) byRow.set(r.obj, []);
        byRow.get(r.obj).push(entry);
      }
    }
    const game = rows.find((r) => r.s?.key === 'game');
    if (game && missingKey(game.obj.rawg_api_key))
      add(
        [game],
        game.obj,
        'rawg_api_key',
        game.name + ' · 缺少 RAWG API Key',
        '填写密钥',
        '无法获取发售日历，Steam 折扣和查价不受影响。',
      );

    const ai = rows.find((r) => r.s?.key === 'ai');
    if (ai?.obj.enable_summary) {
      const id = (ai.obj.llm_provider_id || '').trim();
      const model = state.provider_status;
      if (id ? model?.listed && !state.providers.includes(id) : model?.default === false) {
        const title = id ? 'AI 日报指定的模型不可用' : 'AI 日报未配置默认模型';
        add(
          [ai],
          ai.obj,
          'llm_provider_id',
          title,
          '设置模型',
          '当前保留原文摘要。' +
            (state.providers.length
              ? '请选择可用模型，或关闭「附带 LLM 总结」。'
              : '请在 AstrBot 添加对话模型后刷新，或关闭「附带 LLM 总结」。'),
          'fallback',
        );
      }
    }
    const links = rows.filter((r) => r.obj.shorten_link && ['文字', '图文'].includes(r.obj.output));
    if (links.length) {
      const base = !validAddress(cfg.shortlink_api_base),
        key = missingKey(cfg.shortlink_api_key);
      if (base || key) {
        const problem = base
          ? (cfg.shortlink_api_base || '').trim()
            ? '服务地址有误' + (key ? '，缺少 API Key' : '')
            : key
              ? '缺少地址和 API Key'
              : '缺少服务地址'
          : '缺少 API Key';
        add(
          links,
          cfg,
          base ? 'shortlink_api_base' : 'shortlink_api_key',
          'Shlink 短链 · ' + problem,
          '设置短链',
          links.map((r) => r.name).join('、') + '将保留原链接。',
          'fallback',
          base && key ? ['shortlink_api_key'] : [],
        );
      }
    }
    const unidentified = rows.filter((r) =>
      r.obj.targets.some((id) => /^\d+$/.test(normalize(id))),
    );
    if (unidentified.length)
      add(
        unidentified,
        cfg,
        'group_platform',
        '群号未关联 QQ 平台',
        '选择平台',
        '请选择默认平台，或改用 /sid 获取的完整会话。',
        'routing',
      );

    // 60s 和 AI 日报留空会使用内置地址。只有显式填写了无效地址才需要处理。
    const apiRows = rows.filter((r) => r.s?.uses_60s);
    if (apiRows.length && (cfg.api_base_url || '').trim() && !validAddress(cfg.api_base_url))
      add(
        apiRows,
        cfg,
        'api_base_url',
        '60s 资讯接口地址有误',
        '修改地址',
        '请检查服务地址，或清空后使用备用源或默认地址。',
        'routing',
      );
    if (
      apiRows.length &&
      (cfg.api_fallback_hosts || []).some((value) => value?.trim() && !validAddress(value))
    )
      add(
        apiRows,
        cfg,
        'api_fallback_hosts',
        '备用接口地址有误',
        '检查地址',
        '请每行填写一个 HTTP 或 HTTPS 地址。',
        'routing',
      );
    if (ai && (cfg.ai_rss_url || '').trim() && !validAddress(cfg.ai_rss_url))
      add(
        [ai],
        cfg,
        'ai_rss_url',
        'AI 日报 RSS 地址有误',
        '修改地址',
        '请使用有效地址，或清空后沿用默认订阅。',
      );

    for (const row of rows) {
      const { s, obj, name } = row;
      if (!s) {
        if (!obj.name.trim())
          add([row], obj, 'name', 'RSS 缺少订阅名称', '填写名称', '请为订阅填写名称。');
        if (!validAddress(obj.url))
          add(
            [row],
            obj,
            'url',
            name + (obj.url.trim() ? '的订阅地址有误' : '缺少订阅地址'),
            '填写地址',
            '请填写有效的 RSS 或 Atom 地址。',
          );
      } else if (schedules.missing(obj, 'schedule')) {
        add(
          [row],
          obj,
          'schedule',
          name + '的推送计划未填完整',
          '补全计划',
          '请选择发送时间或填写 Cron 表达式。',
          'routing',
        );
      }
    }
    if (schedules.missing(cfg, 'hot_push_cron'))
      add(
        rows.filter((r) => r.s && r.s.cadence !== 'daily' && !r.obj.schedule),
        cfg,
        'hot_push_cron',
        '实时资讯默认计划未填完整',
        '补全计划',
        '请选择时间或填写 Cron 表达式。',
        'routing',
      );

    for (const row of rows)
      if (scheduled(row, cfg) && !row.obj.targets.length)
        add(
          [row],
          row.obj,
          'targets',
          row.name + '未设置接收会话',
          '选择会话',
          '仍可手动获取。',
          'delivery',
        );
  }

  function forRow(obj) {
    return byRow.get(obj) || [];
  }
  const blocked = (obj) => forRow(obj).find((i) => i.kind === 'required');
  function button(i, compact = false) {
    const title = esc(i.title),
      description = esc(i.detail);
    const parts = title.split(' · ');
    const caption =
      parts.length === 2
        ? `<span class="setup-caption"><span>${parts[0]}</span> <span>${parts[1]}</span></span>`
        : title;
    return `<button type="button" data-configure="${i.index}" data-setup-key="${i.field}" class="setup-jump ${i.kind}" title="${description}" aria-label="${title}，${esc(i.label)}">
        <span>${caption}${compact ? '' : `<small>${description}</small>`}</span>
        <strong>${esc(i.label)}<span aria-hidden="true"> →</span></strong>
      </button>`;
  }
  const rendered = new WeakMap();
  function renderLinks(node, issues, compact = false) {
    const html = issues.map((i) => button(i, compact)).join('');
    // 输入期间尽量保留当前键盘焦点。
    if (rendered.get(node) !== html) {
      node.innerHTML = html;
      rendered.set(node, html);
    }
    node.hidden = !issues.length;
  }
  function refresh() {
    collect();
    const visible = items.filter((i) => i.kind !== 'delivery');
    renderLinks($('setupLinks'), visible, true);
    $('setupAlerts').hidden = !visible.length;
  }
  function paintRows(rows) {
    const cards = $('content').querySelectorAll('article[data-index]');
    let count = 0;
    for (const card of cards) {
      const row = rows[card.dataset.index];
      const issues = forRow(row.obj);
      renderLinks(card.querySelector('[data-row-setup]'), issues);
      if (issues.length) count++;
    }
    const option = $('filter')?.querySelector('option[value="setup"]');
    if (option) option.textContent = '待配置' + (count ? ' · ' + count : '');
  }

  const rawgLink =
    '<a class="setup-external" href="https://rawg.io/apidocs" target="_blank" rel="noopener noreferrer">前往 RAWG 获取 API Key ↗</a>';
  // 从会话编辑器补齐依赖时只提交这里的字段，原来的会话草稿仍留在下层。
  const quickKeys = new Set([
    'rawg_api_key',
    'shortlink_api_key',
    'shortlink_api_base',
    'llm_provider_id',
  ]);
  function selection(node, rows, update) {
    const chosen = new Set(rows.map((r) => r.obj));
    const deps = items.filter(
      (i) => quickKeys.has(i.field) && i.rows.some((r) => chosen.has(r.obj)),
    );
    renderLinks(node, deps, true);
    node.onclick = (event) => {
      const button = event.target.closest('[data-configure]');
      if (button)
        openEditor(
          deps.find((i) => i.index === Number(button.dataset.configure)),
          update,
        );
    };
  }
  function openEditor(issue, update) {
    if (!issue) return;
    const state = getState();
    const section = issue.obj === state.config ? '' : issue.rows[0].key;
    const spec = section ? state.schema[section].items : state.schema;
    const dialog = $('setupEditor'),
      form = $('setupForm'),
      error = $('setupError');
    $('setupTitle').textContent = issue.title;
    error.hidden = true;
    $('setupFields').innerHTML = issue.fields
      .map((key) => {
        const label = esc(spec[key].description);
        if (key === 'llm_provider_id') {
          const choices = state.providers.map(
            (id) => `<option value="${esc(id)}">${esc(id)}</option>`,
          );
          if (state.provider_status?.default !== false)
            choices.unshift('<option value="">使用 AstrBot 默认模型</option>');
          const noModels = !choices.length;
          if (noModels)
            choices.push('<option value="" disabled selected>暂无可用模型，请选择操作</option>');
          return `<label class="field">${label}<select name="${key}" ${noModels ? 'required' : ''}>${choices.join('')}<option data-disable>关闭附带 LLM 总结</option></select></label>
          <small>${esc(issue.detail)}</small>`;
        }
        const secret = key.endsWith('_api_key');
        const note =
          key === 'rawg_api_key'
            ? rawgLink
            : key === 'shortlink_api_base' && issue.obj.shortlink_api_key === null
              ? '<small>将使用已保存的 API Key，请确认地址属于同一短链服务。</small>'
              : '';
        return `<label class="field">${label}<input name="${key}" type="${secret ? 'password' : 'url'}" required autocomplete="off" value="${secret ? '' : esc(issue.obj[key])}"></label>${note}`;
      })
      .join('');
    const save = $('setupSave');
    $('setupCancel').onclick = () => dialog.close();
    dialog.oncancel = (e) => {
      if (save.disabled) e.preventDefault();
    };
    dialog.onclose = () => {
      $('setupFields').replaceChildren();
      form.onsubmit = null;
    };
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (save.disabled) return;
      const patch = {};
      for (const key of issue.fields) {
        const input = form.elements.namedItem(key),
          value = input.value.trim();
        if (key === 'llm_provider_id' && input.selectedOptions[0].hasAttribute('data-disable')) {
          patch.enable_summary = false;
          continue;
        }
        if ((input.required && !value) || (key === 'shortlink_api_base' && !validAddress(value))) {
          error.textContent = !value
            ? '请填写' + spec[key].description + '。'
            : '请填写有效的 HTTP 或 HTTPS 地址。';
          error.hidden = false;
          input.focus();
          return;
        }
        patch[key] = value;
      }
      error.hidden = true;
      save.disabled = $('setupCancel').disabled = true;
      try {
        await saveSettings(section, patch);
        dialog.close();
        update();
      } catch (err) {
        error.textContent = err.message || '配置未保存，请重试。';
        error.hidden = false;
      } finally {
        save.disabled = $('setupCancel').disabled = false;
      }
    };
    dialog.showModal();
    $('setupFields').querySelector('input,select').focus();
  }

  function go(entry) {
    if (entry) navigate(entry);
  }
  $('workspace').addEventListener('click', (e) => {
    const b = e.target.closest('[data-configure]');
    if (b) go(items[b.dataset.configure]);
  });
  return {
    refresh,
    paintRows,
    rawgLink,
    selection,
    forRow,
    blocked,
    scheduled,
    go,
    get items() {
      return items;
    },
    issueFor(obj, field) {
      return items.find((i) => i.obj === obj && i.fields.includes(field));
    },
  };
}
