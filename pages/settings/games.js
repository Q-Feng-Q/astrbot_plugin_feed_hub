'use strict';

// 榜单、查价都只读。只有在确认关注时才把所选游戏和条件写入指定会话。
function createGamesPanel({
  $,
  esc,
  sessions,
  quick,
  flush,
  normalize,
  openPicker,
  readGroups,
  go,
  getState,
  post,
}) {
  const modes = { hot: '热门折扣', low: '史低', new: '新史低', watch: '我的关注' };
  const tags = { new: '新史低', equal: '平史低', low: '史低', regular: '原价', free: '免费' };
  const rules = { sale: '打折提醒', low: '史低提醒', new: '新史低提醒', manual: '仅收藏' };
  const money = (fen) =>
    fen == null ? '暂无售价' : '¥' + (fen / 100).toFixed(2).replace(/\.?0+$/, '');
  const rule = (w) =>
    w.condition === 'budget' ? '≤ ' + money(w.limit) + ' 提醒' : rules[w.condition];
  const dialog = $('watchEditor');
  let target = '',
    mode = 'hot',
    search = '',
    submitted = '',
    requestId = 0,
    draft;
  const config = () => getState().config.src_steam;
  const saved = (id = target) => getState().ui.watches?.[id] || [];
  const watching = (id) => saved().find((w) => w.id === id);
  const paused = (id) =>
    !getState().config.push_enabled || getState().config.paused_targets.map(normalize).includes(id);

  function targets() {
    const select = $('gameTarget');
    if (!select) return;
    const sessionsWithWatches = sessions.list().filter((s) => !/^\d+$/.test(s.id));
    sessionsWithWatches.sort((a, b) => Number(!!saved(b.id).length) - Number(!!saved(a.id).length));
    const options = sessionsWithWatches.map(({ id }) => {
      const count = saved(id).length;
      return new Option(sessions.describe(id) + (count ? ' · 已关注 ' + count + ' 款' : ''), id);
    });
    if (target && !options.some((o) => o.value === target))
      options.unshift(new Option(sessions.describe(target), target));
    select.replaceChildren(new Option('选择群聊或私聊', ''), ...options);
    select.value = target;
  }

  function render() {
    if (!config().enabled) mode = 'watch';
    $('content').innerHTML = `
    <section class="game-tools box" aria-label="Steam 游戏折扣">
      <div class="heading"><h2>Steam 国区</h2><button id="gameSettings">折扣与提醒设置</button></div>
      <div class="game-queries">
        <form id="gameLookup" role="search">
          <input id="gameQuery" type="search" aria-label="搜索 Steam 游戏" placeholder="游戏名、AppID 或 Steam 商店链接" maxlength="512" value="${esc(search)}" required>
          <button class="primary">查价</button>
        </form>
        <div class="game-recipient"><label for="gameTarget">关注会话</label><select id="gameTarget"></select></div>
      </div>
      <div class="game-modes" role="group" aria-label="游戏榜单">
        ${Object.entries(modes)
          .map(([key, title]) => `<button data-board="${key}">${title}</button>`)
          .join('')}
      </div>
      <p id="gameState" class="warn" hidden></p>
    </section>
    <div class="game-summary"><p role="status" id="gameInfo"></p><button id="gameRefresh">重新查询</button></div>
    <div id="gameResults"></div>
    <p class="game-reference">现价来自 Steam 国区，历史价格参考小黑盒。史低榜含平史低和新史低，历史数据不足的游戏仅列入热门折扣。促销期间显示当前国区热销优惠，结算价以商店为准。</p>`;
    targets();
    readGroups()
      .then(targets)
      .catch(() => {});
    $('gameTarget').onchange = () => {
      target = $('gameTarget').value;
      update();
    };
    $('gameSettings').onclick = () => go('sources', config());
    $('gameQuery').oninput = () => {
      search = $('gameQuery').value;
    };
    $('gameLookup').onsubmit = (event) => {
      event.preventDefault();
      const query = $('gameQuery').value.trim();
      if (query) lookup(query);
    };
    $('gameRefresh').onclick = () => update();
    $('gameResults').onclick = (e) => {
      const b = e.target.closest('button');
      if (!b) return;
      if (b.dataset.sessionGame) {
        target = b.dataset.sessionGame;
        targets();
        update();
      } else if (b.dataset.quote) lookup(b.dataset.quote);
      else if (b.dataset.price != null) edit(rows[0].id, Number(b.dataset.price));
      else if (b.dataset.follow) edit(+b.dataset.follow);
      else if (b.dataset.backResults) choose(b.dataset.backResults);
    };
    for (const b of $('content').querySelectorAll('[data-board]'))
      b.onclick = () => choose(b.dataset.board);
    update();
  }
  let previous = 'hot';
  function lookup(value) {
    if (mode !== 'search') previous = mode;
    $('gameQuery').value = search = submitted = String(value);
    mode = 'search';
    update();
  }
  function choose(next) {
    mode = next;
    $('gameQuery').value = search = '';
    update();
  }
  function showCollections() {
    const watches = Object.entries(getState().ui.watches || {});
    $('gameInfo').textContent = watches.length
      ? '选择一个会话，查看已关注游戏的当前价格。'
      : '查找游戏后点「关注」，即可为一个或多个会话设置提醒。';
    $('gameResults').innerHTML =
      `<div class="game-collections">${watches.map(([id, rows]) => `<button data-session-game="${esc(id)}"><strong>${esc(sessions.describe(id))}</strong><small>关注 ${rows.length} 款${paused(id) ? ' · 已暂停' : ''}</small></button>`).join('')}</div>`;
  }
  function message(text, warning = false) {
    $('gameInfo').textContent = text;
    $('gameInfo').classList.toggle('warn', warning);
  }
  let rows = [];
  function show(list, choices = false) {
    rows = list;
    $('gameResults').innerHTML =
      (mode === 'search'
        ? `<button data-back-results="${previous}">← 返回${modes[previous]}</button>`
        : '') +
      (rows.length
        ? `<div class="game-list box">${rows.map((game, i) => card(game, i, choices)).join('')}</div>`
        : '');
  }
  function recent(game) {
    const list = game?.changes || [];
    if (!list.length) return '';
    const max = Math.max(1, ...list.map(([, value]) => value));
    return `<section class="box recent-prices" aria-labelledby="recentHeading">
      <div class="heading">
        <h3 id="recentHeading">近期价格记录</h3>
        <small>点选一行，用该价格设置提醒</small>
      </div>
      ${list
        .map(
          ([
            date,
            value,
          ]) => `<button data-price="${Number(value)}" aria-label="按 ${esc(date)} 的价格 ${money(value)} 设置到价提醒">
        <time>${esc(date)}</time>
        <span class="price-track" aria-hidden="true"><span style="width:${(100 * value) / max}%"></span></span>
        <strong>${money(value)}</strong>
        <span>设提醒</span>
      </button>`,
        )
        .join('')}
    </section>`;
  }
  function card(game, index, choices) {
    const { id, name, price, tag, base, discount, low, prior, low_date: day } = game;
    const watch = watching(id);
    const details = mode === 'search' && !choices;
    const missing = game.unavailable || tag === undefined;
    const note = missing
      ? game.unavailable
        ? '暂时查不到价格'
        : '已保存关注'
      : choices
        ? '选择版本查看史低'
        : tag === 'free'
          ? '免费游戏'
          : tag === 'none'
            ? '国区暂无售价'
            : low == null
              ? '史低待核实'
              : (tag === 'new' && prior != null
                  ? '上次最低 ' + money(prior)
                  : '国区史低 ' + money(low)) + (details && day ? ' · 史低日期 ' + day : '');
    const disabled = !config().enabled;
    return `<div class="game-row">
      <div class="game-identity">
        ${!['search', 'watch'].includes(mode) ? `<span class="game-rank">${index + 1}</span>` : ''}
        <div>
          <a href="https://store.steampowered.com/app/${Number(id)}/" target="_blank" rel="noopener noreferrer" title="在 Steam 商店打开">${esc(name)} <span aria-hidden="true">↗</span></a>
          <small>AppID ${Number(id)}${watch ? `<span class="game-rule">${esc(rule(watch))}</span>` : ''}</small>
        </div>
      </div>
      <div class="game-price">
        <div>${missing ? '' : `<strong>${money(price)}</strong>${discount ? `<del>${money(base)}</del><span class="game-cut">-${Number(discount)}%</span>` : ''}${tags[tag] && !choices ? `<span class="game-tag ${tag === 'new' ? 'record' : ''}">${tags[tag]}</span>` : ''}`}</div>
        <small>${esc(note)}</small>
      </div>
      <div class="actions">
        ${details || disabled ? '' : `<button data-quote="${Number(id)}">${choices ? '查这个版本' : '详情'}</button>`}
        ${disabled && !watch ? '' : `<button class="${watch ? '' : 'game-follow'}" data-follow="${Number(id)}">${watch ? '已关注 · 修改' : '＋ 关注'}</button>`}
      </div>
    </div>`;
  }
  async function update() {
    const generation = ++requestId;
    const disabled = !config().enabled,
      watches = saved();
    const mine = mode === 'watch';
    for (const b of $('content').querySelectorAll('[data-board]')) {
      const key = b.dataset.board;
      b.setAttribute('aria-pressed', String(key === mode));
      b.disabled = disabled && key !== 'watch';
      if (key === 'watch') b.textContent = modes.watch + (target ? ' · ' + watches.length : '');
    }
    const warn = $('gameState');
    warn.textContent = disabled
      ? 'Steam 国区折扣已关闭。可在「折扣与提醒设置」重新启用。'
      : paused(target)
        ? '推送已暂停。仍可查价、收藏和修改关注。'
        : '';
    warn.hidden = !warn.textContent;
    for (const node of $('gameLookup').elements) node.disabled = disabled;
    $('gameRefresh').hidden = disabled || (mine && !watches.length);
    $('gameRefresh').disabled = true;
    $('gameResults').innerHTML = '';
    rows = [];
    message('');
    if (mine && !target) return showCollections();
    if (mine && !watches.length) {
      message('这个会话还没有关注游戏。可以输入游戏名查价，或从折扣榜点「关注」。');
      return;
    }
    if (mine) show(watches);
    if (disabled) {
      message('已保存 ' + watches.length + ' 款游戏，价格提醒已暂停。');
      return;
    }
    message(
      mine
        ? '正在查价…'
        : mode === 'search'
          ? '正在搜索 Steam 国区…'
          : '正在核对热销折扣和历史价格…',
    );
    try {
      if (!(await flush())) throw new Error('请先保存已有设置。');
      if (generation !== requestId) return;
      const response = await post(
        mode === 'search'
          ? { action: 'steam_query', query: submitted }
          : mine
            ? { action: 'steam_watched', target }
            : { action: 'steam_board', mode },
      );
      if (generation !== requestId) return;
      if (mode === 'search') {
        message(
          response.choices
            ? '找到多个版本，选择正确的 AppID 查看价格。'
            : '单款查价 · 仅在此处展示，不会发送到会话。',
        );
        show(response.choices || [response.game], !!response.choices);
        if (response.game) $('gameResults').insertAdjacentHTML('beforeend', recent(response.game));
      } else if (mine) {
        message(
          '已关注 ' +
            watches.length +
            ' 款 · ' +
            watches.filter((w) => w.condition !== 'manual').length +
            ' 款已设提醒 · 每 ' +
            config().watch_minutes +
            ' 分钟检查',
        );
        show(response.items);
      } else {
        let info =
          (response.fallback ? '国区精选优惠 ' : '国区热销优惠前 ') + response.scanned + ' 款';
        if (mode !== 'hot')
          info +=
            ' · ' +
            (response.items.length
              ? modes[mode] + ' ' + response.items.length + ' 款'
              : '暂无可确认的' + modes[mode]);
        if (response.missing) info += ' · ' + response.missing + ' 款史低待核实';
        message(info);
        show(response.items);
      }
    } catch (err) {
      if (generation !== requestId) return;
      message(err.message || '游戏价格暂时不可用。', true);
      if (!mine) show([]);
    } finally {
      if (generation === requestId) $('gameRefresh').disabled = false;
    }
  }

  const recipients = () => [
    ...new Set(
      $('watchTo')
        .value.split(/[，,\s]+/)
        .filter(Boolean)
        .map(normalize),
    ),
  ];
  function explain() {
    const ids = recipients(),
      condition = $('watchCondition').value;
    $('watchAmount').hidden = condition !== 'budget';
    $('watchWho').textContent = ids.length
      ? ids
          .slice(0, 3)
          .map((id) => sessions.describe(id))
          .join('、') + (ids.length > 3 ? ' 等 ' + ids.length + ' 个会话' : '')
      : '选择一个或多个接收会话。';
    $('watchRule').textContent =
      condition === 'manual'
        ? '仅加入「我的关注」，不会自动推送。'
        : '每 ' +
          config().watch_minutes +
          ' 分钟检查。首次满足、进一步降价或优惠结束后再次满足时提醒。';
    const old = ids.filter((id) => saved(id).some((w) => w.id === draft.id));
    const canRemove = !!watching(draft.id) && ids.length === 1 && ids[0] === target;
    $('watchDelete').hidden = !canRemove;
    $('watchSave').disabled = !config().enabled;
    $('watchHint').className = 'warn';
    $('watchHint').textContent = !config().enabled
      ? '来源已关闭，当前仅可取消关注。'
      : (ids.some(paused) && condition !== 'manual' ? '已暂停的会话只保存设置，恢复后提醒。' : '') +
        (old.length && !canRemove
          ? '已有 ' + old.length + ' 个会话关注该游戏，保存将更新其条件。'
          : '');
  }
  function edit(id, price) {
    const game = rows.find((g) => g.id === id);
    const prev = watching(id);
    draft = { id };
    $('watchTitle').textContent = prev ? '修改关注' : '关注游戏';
    $('watchGame').innerHTML =
      `<strong>${esc(game.name)}</strong><p>AppID ${id}${game.price != null ? ' · 现价 ' + money(game.price) : ''}${game.low != null ? ' · 史低 ' + money(game.low) : ''}</p>`;
    $('watchTo').value = target;
    const limit = price ?? prev?.limit;
    $('watchCondition').value = price != null ? 'budget' : prev?.condition || 'sale';
    $('watchLimit').value = limit != null ? String(limit / 100) : '';
    explain();
    dialog.showModal();
    dialog.querySelector('.panel-scroll').scrollTop = 0;
    if (!target) $('watchTo').focus();
  }
  $('watchClose').onclick = () => dialog.close();
  $('watchTo').oninput = explain;
  $('watchCondition').onchange = () => {
    explain();
    if (!$('watchAmount').hidden) $('watchLimit').focus();
  };
  $('watchPick').onclick = () => {
    const obj = { targets: recipients() };
    openPicker({
      obj,
      key: 'targets',
      done: () => {
        $('watchTo').value = obj.targets.join('，');
        explain();
      },
    });
  };
  function save(remove) {
    const ids = recipients();
    const condition = $('watchCondition').value;
    function fail(note) {
      $('watchHint').textContent = note;
      $('watchHint').className = 'warn';
    }
    if (
      !ids.length ||
      ids.some((id) => !/^[^:\s]+:(GroupMessage|FriendMessage|OtherMessage):\S+$/.test(id))
    )
      return fail('请选择会话或输入群号。多个 QQ 平台请填写完整会话。');
    if (remove && (ids.length !== 1 || ids[0] !== target)) return;
    const payload = { action: 'watch', id: draft.id, targets: ids, remove, condition };
    if (!remove && condition === 'budget') {
      const input = $('watchLimit');
      if (!input.checkValidity() || !/^\d+(?:\.\d{1,2})?$/.test(input.value))
        return fail('请输入有效的人民币目标价，最多两位小数。');
      payload.limit = Math.round(input.valueAsNumber * 100);
    }
    quick(
      payload,
      remove ? '已取消该会话的游戏关注。' : '已为 ' + ids.length + ' 个会话保存关注。',
      () => {
        if (!ids.includes(target)) target = ids[0];
        dialog.close();
      },
    );
  }
  $('watchSave').onclick = () => save(false);
  $('watchDelete').onclick = () => save(true);
  return {
    render,
    stop() {
      requestId++;
    },
    openFor(id) {
      target = id;
      mode = 'watch';
      search = '';
      go('games');
    },
  };
}
