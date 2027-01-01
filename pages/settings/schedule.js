'use strict';

// 只转换可无损表示的五段计划。复杂 Cron 原样显示并保留。
function createScheduleEditor({ bind, esc }) {
  const modes = new WeakMap();
  const intervals = [
    ['*/5 * * * *', '每 5 分钟'],
    ['*/10 * * * *', '每 10 分钟'],
    ['*/15 * * * *', '每 15 分钟'],
    ['*/20 * * * *', '每 20 分钟'],
    ['*/30 * * * *', '每 30 分钟'],
    ['0 * * * *', '每小时'],
    ...[2, 3, 4, 6, 8, 12].map((n) => ['0 */' + n + ' * * *', '每 ' + n + ' 小时']),
  ];
  const days = [
    ['1', '一'],
    ['2', '二'],
    ['3', '三'],
    ['4', '四'],
    ['5', '五'],
    ['6', '六'],
    ['0', '日'],
  ];
  function parse(value, global = false) {
    value = (value || '').trim();
    if (
      !value ||
      ['off', 'none', 'no', '关', '关闭', '禁用', '停', '-', '无'].includes(value.toLowerCase())
    )
      return { mode: !value && !global ? 'inherit' : 'off' };
    const interval = intervals.find(([cron]) => cron === value);
    if (interval) return { mode: 'interval', label: interval[1] };
    const m = /^(\d{1,2}) (\d{1,2}) \* \* (\*|[0-7](?:,[0-7])*)$/.exec(value);
    if (!m || +m[1] > 59 || +m[2] > 23) return { mode: 'cron' };
    const clock = m[2].padStart(2, '0') + ':' + m[1].padStart(2, '0');
    const week = m[3] === '*' ? [] : m[3].replaceAll('7', '0').split(',');
    return { mode: week.length ? 'weekly' : 'daily', clock, week };
  }
  function describe(value) {
    const { mode, label, clock, week } = parse(value, true);
    if (mode === 'weekly')
      return (
        '周' +
        days
          .filter(([d]) => week.includes(d))
          .map(([, n]) => n)
          .join('、') +
        ' ' +
        clock
      );
    if (mode === 'daily') return '每天 ' + clock;
    if (mode === 'interval') return label;
    return mode === 'off' ? '仅手动' : value;
  }
  function field(obj, key) {
    const global = key === 'hot_push_cron',
      value = obj[key],
      info = parse(value, global);
    const mode = modes.get(obj) || info.mode;
    const options = [
      ['off', '仅手动获取'],
      ['daily', '每天定时'],
      ['weekly', '每周定时'],
      ['interval', '固定间隔'],
      ['cron', '高级 · Cron'],
    ];
    if (!global) options.unshift(['inherit', '跟随默认计划']);
    const ref = bind(obj, key, 'mode');
    const choices = (available, current) =>
      available
        .map(
          ([id, title]) =>
            `<option value="${esc(id)}" ${current === id ? 'selected' : ''}>${esc(title)}</option>`,
        )
        .join('');
    let input = '',
      daysInput = '';
    if (['daily', 'weekly'].includes(mode)) {
      input = `<input type="time" aria-label="发送时间" data-ref="${bind(obj, key, 'clock')}" value="${info.clock || ''}" required>`;
      if (mode === 'weekly')
        daysInput =
          '<div class="week-days" role="group" aria-label="推送星期">' +
          days
            .map(
              ([d, n]) =>
                `<label><input type="checkbox" data-ref="${bind(obj, key, 'week')}" value="${d}" ${info.week?.includes(d) ? 'checked' : ''}><span>周${n}</span></label>`,
            )
            .join('') +
          '</div>';
    } else if (mode === 'interval')
      input = `<select aria-label="推送间隔" data-ref="${bind(obj, key, 'interval')}">${choices(intervals, value)}</select>`;
    else if (mode === 'cron')
      input = `<input type="text" aria-label="自定义 Cron" data-ref="${bind(obj, key, 'cron')}" value="${esc(value)}" placeholder="0 9,18 * * *" required>`;
    const hint =
      mode === 'inherit'
        ? '在系统设置中修改默认时间。'
        : mode === 'off'
          ? '保留订阅名单，停止自动推送。'
          : mode === 'cron'
            ? '分、时、日、月、周。例如 0 9,18 * * * 每天 9 点和 18 点发送。'
            : mode === 'interval'
              ? '按服务器整点对齐，首次发送以计划为准。'
              : '按 AstrBot 服务器时间发送。';
    return `<div class="field wide schedule-field"><label for="f${ref}">${global ? '实时资讯默认计划' : '推送计划'}</label><div class="schedule"><select id="f${ref}" data-ref="${ref}">${choices(options, mode)}</select>${input}</div>${daysInput}<small>${hint}</small></div>`;
  }
  function update(el, { obj, key, type }) {
    const prev = parse(obj[key], key === 'hot_push_cron');
    if (type === 'mode') {
      const mode = el.value;
      modes.set(obj, mode);
      if (mode === 'inherit' || mode === 'off')
        obj[key] = mode === 'off' && key !== 'hot_push_cron' ? 'off' : '';
      else if (mode === 'interval') obj[key] = prev.mode === 'interval' ? obj[key] : '0 * * * *';
      else if (mode === 'cron') obj[key] = obj[key] && obj[key] !== 'off' ? obj[key] : '0 9 * * *';
      else {
        const [h, m] = (prev.clock || '09:00').split(':');
        obj[key] = +m + ' ' + Number(h) + ' * * ' + (mode === 'weekly' ? '1,2,3,4,5' : '*');
      }
    } else if (type === 'clock' || type === 'week') {
      const root = el.closest('.schedule-field');
      const clock = root.querySelector('input[type=time]').value;
      const [h, m] = clock.split(':');
      const selected = [...root.querySelectorAll('input[type=checkbox]:checked')].map(
        (i) => i.value,
      );
      if (type === 'week' && !selected.length) {
        el.checked = true;
        return false;
      }
      obj[key] = clock ? Number(m) + ' ' + Number(h) + ' * * ' + (selected.join(',') || '*') : '';
    } else obj[key] = el.value;
    return true;
  }
  function missing(obj, key) {
    return (
      ['daily', 'weekly', 'interval', 'cron'].includes(
        modes.get(obj) || parse(obj[key], key === 'hot_push_cron').mode,
      ) && !(obj[key] || '').trim()
    );
  }
  return { field, describe, update, missing };
}
