'use strict';

// 只读页使用独立请求，不触发重新抓取，也不更改其他栏目的配置草稿。
function createHistoryPanel({ $, esc, request }) {
  const origins = {
    scheduled: '定时推送',
    push: '手动推送',
    command: '指令查询',
    tool: 'AI 工具',
    rss: 'RSS 轮询',
  };
  const results = { '': '全部', ok: '有内容', unchanged: '无更新', empty: '空结果', error: '失败' };
  const filter = { name: '', query: '', origin: '', status: '', page: 1 };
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
  function timeAt(stamp) {
    const date = new Date(stamp * 1000);
    const pad = (n) => String(n).padStart(2, '0');
    const today = new Date();
    const yesterday = new Date();
    yesterday.setDate(today.getDate() - 1);
    const day =
      date.toDateString() === today.toDateString()
        ? '今天'
        : date.toDateString() === yesterday.toDateString()
          ? '昨天'
          : date.getMonth() + 1 + ' 月 ' + date.getDate() + ' 日';
    return {
      day,
      iso: date.toISOString(),
      clock: [date.getHours(), date.getMinutes(), date.getSeconds()].map(pad).join(':'),
    };
  }
  function eventRow(row, time) {
    const preview = title(row);
    const description = `<time datetime="${time.iso}">${time.clock}</time>
      <span class="log-source"><strong>${mark(row.name)}</strong><small>${esc(origins[row.origin] || row.origin)}</small></span>
      <span class="log-preview">${mark(preview)}</span>
      <span class="log-tag ${esc(row.status)}">${esc(results[row.status])}</span>`;
    if (!row.body) return `<div class="log-line simple">${description}</div>`;
    return `<details class="log-entry">
      <summary class="log-line">${description}<span class="log-expand" aria-hidden="true">⌄</span></summary>
      <div class="log-detail">${row.note ? `<p>${mark(row.note)}</p>` : ''}
        <div class="log-text">${mark(row.body)}</div>
      </div>
    </details>`;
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
    $('historyMessage').textContent = '共 ' + data.total + ' 条';
    const limited = !!(filter.query || filter.name || filter.origin || filter.status);
    $('resetHistory').hidden = !limited;
    let day = '';
    $('historyList').innerHTML =
      data.rows
        .map((row) => {
          const time = timeAt(row.stamp);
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
      const data = await request('apiPost', { action: 'history', ...filter });
      if (id !== serial) return;
      show(data);
      if (scroll) $('historyForm').scrollIntoView?.({ block: 'start' });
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
      <form id="historyForm">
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
        <div id="historyCounts" role="group" aria-label="按抓取结果筛选"></div>
        <div class="actions"><button id="resetHistory" hidden>清除筛选</button><small id="historyMessage" role="status"></small></div>
      </div>
      <div id="historyList" class="box"></div>
      <div id="historyPages" class="actions" hidden><button id="historyPrevious">上一页</button><span id="historyPage"></span><button id="historyNext">下一页</button></div>
      <p class="log-footnote">仅保留最近 72 小时的抓取结果。展开记录可看内容，推送和入队情况见详情。</p>
    </section>`;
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
      filter.name = filter.query = filter.origin = filter.status = '';
      filter.page = 1;
      render();
    };
    $('historyPrevious').onclick = () => load(filter.page - 1, true);
    $('historyNext').onclick = () => load(filter.page + 1, true);
    load(filter.page);
  }
  return { render, stop, refresh: () => load() };
}
