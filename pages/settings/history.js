'use strict';

// 查记录只访问本地历史库。重新抓取与失败补发需要单独打开预览。
function createHistoryPanel({ $, esc, request, describe, findSource, preview, overview }) {
  const origins = {
    scheduled: '定时推送',
    push: '手动推送',
    command: '指令查询',
    tool: 'AI 工具',
    rss: 'RSS 轮询',
    watch: '游戏关注',
    preview: '面板预览',
    test: '测试推送',
  };
  const results = { '': '全部', ok: '有内容', unchanged: '无更新', empty: '空结果', error: '失败' };
  const deliveries = {
    '': '全部送达状态',
    sent: '已送达',
    failed: '未送达',
    pending: '待发送',
    skipped: '已跳过',
    issues: '失败与异常',
  };
  const defaults = {
    name: '',
    query: '',
    origin: '',
    status: 'ok',
    page: 1,
    period: 'recent',
    delivery: '',
    merge: true,
    target: '',
    repeat_of: 0,
  };
  const filter = { ...defaults };
  let returnFilters;
  function open(values = {}) {
    returnFilters = null;
    Object.assign(filter, defaults, values);
  }
  const periods = { today: '今天', yesterday: '昨天', recent: '近三天' };
  let serial = 0;
  let timer;

  function stop() {
    ++serial;
    clearTimeout(timer);
  }
  function option(value, text, selected) {
    return `<option value="${esc(value)}" ${value === selected ? 'selected' : ''}>${esc(text)}</option>`;
  }
  function mark(text) {
    const keyword = filter.query.trim();
    if (!keyword) return esc(text);
    const term = keyword.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    return text
      .split(new RegExp('(' + term + ')', 'gi'))
      .map((part, i) => (i % 2 ? '<mark>' + esc(part) + '</mark>' : esc(part)))
      .join('');
  }
  function title(row) {
    const lines = row.body
      .split('\n')
      .filter((s) => s && !/^(=+|📋 今日概览|🤖 AI 总结：)$/.test(s));
    const first = lines[0]?.startsWith('🗓') && lines[1] ? lines[1] + ' · ' + lines[0] : lines[0];
    const hit = filter.query.trim().toLowerCase();
    const matched = hit && lines.find((s) => s.toLowerCase().includes(hit));
    return (
      matched || (row.status === 'unchanged' && row.note) || first || row.note || '暂无文字内容'
    );
  }
  function timeAt(iso, today) {
    const date = iso.slice(0, 10);
    const delta = (Date.parse(today) - Date.parse(date)) / 86400000;
    return {
      day: delta === 0 ? '今天' : delta === 1 ? '昨天' : date.slice(5),
      iso,
      clock: iso.slice(11, 19),
    };
  }
  function eventRow(row, time) {
    const source = row.source || findSource(row.name);
    const resultsByTarget = row.deliveries || [];
    const failed = resultsByTarget.filter((item) => item.state === 'failed');
    const repeats = row.repeats > 1 ? '同日相同 ' + row.repeats + ' 次' : '';
    const label = failed.length ? failed.length + ' 次未送达' : results[row.status];
    const description = `<time datetime="${esc(time.iso)}">${esc(time.clock)}</time>
      <span class="log-source"><strong>${mark(row.name)}</strong><small>${esc(origins[row.origin] || row.origin)}${repeats ? ' · ' + repeats : ''}</small></span>
      <span class="log-preview">${mark(title(row))}</span>
      <span class="log-tag ${failed.length ? 'error' : esc(row.status)}">${esc(label)}</span>`;
    const detail = resultsByTarget
      .map((item) => {
        const retry =
          item.state === 'failed' && source
            ? row.origin === 'test'
              ? `<button data-fetch="${esc(source)}" data-test-target="${esc(item.target)}">重新测试</button>`
              : `<button data-retry-delivery="${esc(item.uid)}">预览补发</button>`
            : '';
        return `<div class="delivery-item"><span class="delivery-status ${esc(item.state)}">${esc(deliveries[item.state] || item.state)}</span>
        <span><strong>${esc(describe(item.target))}</strong><small>${esc(item.target)} · ${esc(item.reason || '')} ${esc(item.local_time?.replace('T', ' ') || '')}</small></span>
        ${retry}</div>`;
      })
      .join('');
    return `<details class="log-entry"><summary class="log-line">${description}<span class="log-expand" aria-hidden="true">⌄</span></summary>
      <div class="log-detail">
      ${repeats ? '<div class="slot"><p>以下显示最近一次的详情。</p><button data-unmerge="' + row.id + '">逐条查看</button></div>' : ''}
      ${row.note ? '<p>' + mark(row.note) + '</p>' : ''}
      ${row.body ? '<div class="log-text">' + mark(row.body) + '</div>' : ''}
      ${detail ? '<div class="delivery-list">' + detail + '</div>' : ''}
      ${source && (source !== 'digest' || resultsByTarget.length) ? `<button data-fetch="${esc(source)}" ${source === 'digest' ? `data-test-target="${esc(resultsByTarget[0].target)}"` : ''}>重新抓取并预览</button>` : ''}
      </div></details>`;
  }
  function show(data) {
    filter.page = data.page;
    const names = new Set(data.names);
    if (filter.name) names.add(filter.name);
    $('historyName').innerHTML =
      option('', '全部来源', filter.name) +
      [...names].map((n) => option(n, n, filter.name)).join('');
    const total = Object.values(data.counts).reduce((a, b) => a + b, 0);
    $('historyCounts').innerHTML = Object.entries(results)
      .map(
        ([key, label]) =>
          `<button data-result="${key}" aria-pressed="${filter.status === key}">${label} <strong>${key ? data.counts[key] : total}</strong></button>`,
      )
      .join('');
    $('historyMessage').textContent =
      '共 ' +
      data.total +
      ' 条' +
      (data.groups < data.total ? ' · 合并为 ' + data.groups + ' 条' : '');
    const limited = !!(
      filter.query ||
      filter.name ||
      filter.origin ||
      filter.status ||
      filter.delivery ||
      filter.target ||
      filter.period !== 'recent'
    );
    $('resetHistory').hidden = !limited;
    let day = '';
    $('historyList').innerHTML =
      data.rows
        .map((row) => {
          const time = timeAt(row.local_time, data.today);
          const heading = time.day === day ? '' : `<h3>${time.day}</h3>`;
          day = time.day;
          return heading + eventRow(row, time);
        })
        .join('') ||
      `<div class="empty"><h2>${limited ? '没有匹配的记录' : '最近 72 小时暂无抓取记录'}</h2>
      <p>${limited ? '请调整筛选条件，或清除筛选查看全部记录。' : '下次查询资讯、运行定时推送或轮询 RSS 后，结果会显示在这里。'}</p></div>`;
    $('historyPages').hidden = data.pages <= 1;
    $('historyPage').textContent = data.page + ' / ' + data.pages;
    $('historyPrevious').disabled = data.page <= 1;
    $('historyNext').disabled = data.page >= data.pages;
  }
  async function load(page = 1, scroll = false) {
    stop();
    const id = serial;
    filter.page = page;
    $('historyMessage').textContent = '读取中…';
    $('historyList').setAttribute('aria-busy', 'true');
    try {
      const data = await request('apiPost', {
        action: 'history',
        include_targets: true,
        ...filter,
      });
      if (id !== serial) return;
      show(data);
      if (scroll)
        $(filter.repeat_of ? 'historyList' : 'historyForm').scrollIntoView?.({ block: 'start' });
    } catch (error) {
      if (id !== serial) return;
      $('historyMessage').textContent = '读取失败';
      $('historyCounts').replaceChildren();
      $('historyPages').hidden = true;
      $('historyList').innerHTML =
        `<div class="empty"><p class="warn">${esc(error.message || '无法读取运营记录。')}</p>
      <button id="retryHistory">重新读取</button></div>`;
      $('retryHistory').onclick = () => load(filter.page);
    } finally {
      if (id === serial) $('historyList').removeAttribute('aria-busy');
    }
  }
  function render() {
    $('content').innerHTML = `<section class="history" aria-label="运营记录">
      ${filter.repeat_of ? '<div class="slot target-filter"><strong>同日相同记录</strong><button id="backToGroups">返回合并列表</button></div>' : ''}
      <div class="periods" ${filter.repeat_of ? 'hidden' : ''}>
          <div class="scope" id="historyPeriod" role="group" aria-label="记录日期">${Object.entries(
            periods,
          )
            .map(
              ([id, text]) =>
                `<button data-period="${id}" aria-pressed="${filter.period === id}">${text}</button>`,
            )
            .join('')}</div>
          <select id="historyDelivery" aria-label="按送达状态筛选">${Object.entries(deliveries)
            .map(([id, text]) => option(id, text, filter.delivery))
            .join('')}</select>
          <label><input type="checkbox" id="mergeHistory" ${filter.merge && !filter.delivery ? 'checked' : ''} ${filter.delivery ? 'disabled' : ''}> 合并相同记录</label>
      </div>
      ${filter.target ? '<div class="slot target-filter">仅看 ' + esc(describe(filter.target)) + '<button id="clearHistoryTarget">取消限定</button></div>' : ''}
      <form id="historyForm" ${filter.repeat_of ? 'hidden' : ''}>
        <input type="search" id="historySearch" maxlength="100" placeholder="搜索标题、摘要或来源" aria-label="搜索运营记录" value="${esc(filter.query)}">
        <select id="historyName" aria-label="按来源筛选">${option(filter.name, filter.name || '全部来源', filter.name)}</select>
        <select id="historyOrigin" aria-label="按获取方式筛选">${
          option('', '全部方式', filter.origin) +
          Object.entries(origins)
            .map(([key, label]) => option(key, label, filter.origin))
            .join('')
        }</select>
      </form>
      <div class="log-toolbar">
        <div id="historyCounts" ${filter.repeat_of ? 'hidden' : ''} role="group" aria-label="按抓取结果筛选"></div>
        <div class="actions"><button id="resetHistory" hidden>清除筛选</button><small id="historyMessage" role="status"></small></div>
      </div>
      <div id="historyList" class="box"></div>
      <div id="historyPages" class="actions" hidden><button id="historyPrevious">上一页</button><span id="historyPage"></span><button id="historyNext">下一页</button></div>
      <p class="log-footnote">仅在本地保留近 72 小时的抓取结果和接收会话标识。按送达状态筛选时逐条显示，以发送时间为准。</p>
    </section>`;
    if ($('backToGroups'))
      $('backToGroups').onclick = () => {
        open(returnFilters);
        render();
      };
    if ($('clearHistoryTarget'))
      $('clearHistoryTarget').onclick = () => {
        filter.target = '';
        filter.page = 1;
        render();
      };
    $('historyPeriod').onclick = (e) => {
      const b = e.target.closest('[data-period]');
      if (!b) return;
      filter.period = b.dataset.period;
      for (const item of $('historyPeriod').children) item.setAttribute('aria-pressed', item === b);
      load();
    };
    $('historyDelivery').onchange = ({ target }) => {
      filter.delivery = target.value;
      if (filter.delivery) filter.status = '';
      $('mergeHistory').disabled = !!filter.delivery;
      $('mergeHistory').checked = filter.merge && !filter.delivery;
      load();
    };
    $('mergeHistory').onchange = ({ target }) => {
      filter.merge = target.checked;
      load();
    };
    $('historyList').onclick = (event) => {
      const b = event.target.closest('button');
      if (!b) return;
      if (b.dataset.fetch) preview({ source: b.dataset.fetch, target: b.dataset.testTarget });
      else if (b.dataset.retryDelivery) preview({ uid: b.dataset.retryDelivery });
      else if (b.hasAttribute('data-unmerge')) {
        returnFilters = { ...filter };
        filter.merge = false;
        filter.page = 1;
        filter.repeat_of = Number(b.dataset.unmerge);
        render();
        $('backToGroups').scrollIntoView?.({ block: 'center' });
      }
    };
    $('historyForm').onsubmit = (event) => {
      event.preventDefault();
      load();
    };
    $('historySearch').oninput = (event) => {
      filter.query = event.target.value;
      stop();
      timer = setTimeout(() => load(), 240);
    };
    $('historyName').onchange = (event) => {
      filter.name = event.target.value;
      load();
    };
    $('historyOrigin').onchange = (event) => {
      filter.origin = event.target.value;
      load();
    };
    $('historyCounts').onclick = (event) => {
      const button = event.target.closest('[data-result]');
      if (button) {
        filter.status = button.dataset.result;
        load();
      }
    };
    $('resetHistory').onclick = () => {
      open({ status: '' });
      render();
    };
    $('historyPrevious').onclick = () => load(filter.page - 1, true);
    $('historyNext').onclick = () => load(filter.page + 1, true);
    load(filter.page);
  }
  return {
    render,
    stop,
    open,
    refresh() {
      overview();
      return load(filter.page);
    },
  };
}
