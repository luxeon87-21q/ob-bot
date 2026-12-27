/* Вкладка «Журнал»: чем закончились идеи бота. Данные — data/journal.json (journal.py).
   Использует общие помощники страницы: $, $$, api, esc, fmt, store, chipGroup. */
(() => {
  const root = $('#v-journal');
  if (!root) return;
  let J = null;
  root.innerHTML = `
    <style>
      #v-journal .jr-rule{color:var(--muted);font-size:12px;margin-top:2px;max-width:46ch;white-space:normal}
      #v-journal tr.pick{cursor:pointer} #v-journal tr.pick.on td{background:var(--panel2)}
      #v-journal .jr-warn{color:var(--muted);font-size:12px;margin-top:2px;white-space:normal}
      #v-journal h3{font-size:15px;margin:22px 0 10px}
      #v-journal select{font:inherit;padding:6px 8px;border-radius:8px;border:1px solid var(--line);background:var(--panel);color:var(--fg)}
      @media (max-width:700px){#v-journal .jr-rule{display:none} #v-journal td,#v-journal th{padding-left:8px;padding-right:8px} #v-journal td:not(.r):not(.mono){white-space:normal}}
    </style>
    <div class="toolbar"><b>Чем закончились идеи бота</b><span class="count" id="jrUpd"></span></div>
    <div class="card tbl-wrap"><table>
      <thead><tr><th>Идея</th><th class="r">Итогов</th><th class="r">Среднее</th><th class="r hide-sm" title="С вероятностью 95% среднее лежит в этих пределах">Разброс 95%</th>
        <th class="r hide-sm">В плюсе</th><th class="r hide-sm" title="На сколько ход сделки лучше SPY за то же время">Лучше SPY</th><th class="r hide-sm">В работе</th><th>Вывод</th></tr></thead>
      <tbody id="jrSum"><tr><td colspan="8" class="empty">Загрузка…</td></tr></tbody></table></div>
    <div class="hint">R — результат в долях риска: −1R — сработал стоп, +2R — цель. «Не доказано» — плюс или минус может быть случайным; «мало данных» — меньше 30 итогов или 8 недель.
      Быстрее всего завершаются сделки со стопом, поэтому в первые недели среднее у долгих идей (скользящие, сезонность) занижено. Не инвестиционная рекомендация.</div>
    <h3>Все идеи</h3>
    <div class="toolbar">
      <select id="jrKind" aria-label="Вид идеи"></select>
      <div class="chips" id="jrSt"><button class="chip on" data-f="all">Все</button><button class="chip" data-f="done">Завершены</button><button class="chip" data-f="live">В работе</button></div>
      <input type="search" id="jrQ" placeholder="Тикер…" style="width:120px"><span class="count" id="jrCnt"></span>
    </div>
    <div class="card tbl-wrap"><table>
      <thead><tr><th>Дата</th><th>Тикер</th><th>Идея</th><th class="hide-sm">План</th><th>Статус</th><th class="r">Итог</th></tr></thead>
      <tbody id="jrBody"></tbody></table></div>`;
  const st = chipGroup('#jrSt', list), kind = $('#jrKind');
  kind.onchange = () => { mark(); list(); };
  $('#jrQ').oninput = list;
  const num = (v, d = 2) => v == null ? '—' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toFixed(d).replace('.', ',');
  const day = s => s ? s.slice(8, 10) + '.' + s.slice(5, 7) + '.' + s.slice(2, 4) : '—';
  const col = v => v > 0 ? 'up' : v < 0 ? 'down' : '';
  const ST = {done: 'завершена', open: 'в работе', wait: 'ждёт входа', nofill: 'не вошли', void: 'не считается', est: 'оценка снизу'};
  function plan(x) {
    const f = v => fmt(v);
    if (x.k === 'ob_new') return `лимит ${f(x.edge)}, стоп ${f(x.stop)}`;
    if (x.k.startsWith('smc')) return `вход ${f(x.e)}, стоп ${f(x.stop)}, цель ${f(x.tgt)}`;
    if (x.k === 'wolfe') return `стоп ${f(x.stop)}, цель ${f(x.tgt)}`;
    if (x.k.startsWith('ma_')) return `${esc(x.ma)}, стоп ${f(x.stop)}`;
    if (x.stop) return `стоп ${f(x.stop)}`;
    if (x.k === 'samurai') return `пут ${f(x.strike)} до ${day(x.till)}, премия ${f(x.prem)}`;
    if (x.k === 'ratio') return `−2×${f(x.k1)} / +4×${f(x.k2)}, выход ${day(x.till)}`;
    if (x.k === 'hammer') return `${f(x.kl)} / ${f(x.km)} / ${f(x.kh)} до ${day(x.till)}, цена ${f(x.cost)}` + (x.buy ? `, с издержками ${f(x.buy)}` : '');
    if (x.imp) return `заложено ${num(x.imp, 1).slice(1)}%` + (x.mv != null ? `, прошла ${num(x.mv, 1).replace('+', '')}%` : `, реакция ${day(x.till)}`);
    if (x.k === 'season') return `${x.side === 'bull' ? 'рост' : 'падение'} до ${day(x.till)}`;
    return '';
  }
  function mark() { $$('#jrSum tr.pick').forEach(r => r.classList.toggle('on', r.dataset.k === kind.value)); }
  function sum() {
    $('#jrUpd').textContent = `с ${day(J.start)} · итоги по ${day(J.last_day)}`;
    $('#jrSum').innerHTML = J.stats.map(s => `<tr class="pick" data-k="${s.k}">
      <td><b>${esc(s.name)}</b><div class="jr-rule">${esc(s.rule)}</div>${s.crowd ? `<div class="jr-warn">⚠️ ${s.crowd.n} из ${s.crowd.of} акций в работе — один сектор: ${esc(s.crowd.name)}</div>` : ''}</td><td class="r mono">${s.n}</td>
      <td class="r mono ${col(s.avg)}"><b>${s.n ? num(s.avg) + s.unit : '—'}</b>${s.avg0 != null ? `<div class="jr-warn">без издержек ${num(s.avg0) + s.unit}</div>` : ''}</td>
      <td class="r mono hide-sm">${s.lo == null ? '—' : num(s.lo) + ' … ' + num(s.hi)}</td>
      <td class="r mono hide-sm">${s.win == null ? '—' : Math.round(s.win) + '%'}</td>
      <td class="r mono hide-sm">${s.ex == null ? '—' : num(s.ex) + '%'}</td><td class="r mono hide-sm">${s.open}</td>
      <td><span class="badge ${s.lean > 0 ? 'bull' : s.lean < 0 ? 'bear' : 'gray'}">${esc(s.verdict)}</span></td></tr>`).join('')
      || '<tr><td colspan="8" class="empty">Идей ещё нет</td></tr>';
    $$('#jrSum tr.pick').forEach(r => r.onclick = () => { kind.value = kind.value === r.dataset.k ? 'all' : r.dataset.k; mark(); list(); });
    kind.innerHTML = '<option value="all">Все виды идей</option>' + J.stats.map(s => `<option value="${s.k}">${esc(s.name)}</option>`).join('');
  }
  function list() {
    if (!J || !J.ideas) return;
    const q = $('#jrQ').value.trim().toUpperCase(), f = st(), k = kind.value || 'all', S = Object.fromEntries(J.stats.map(s => [s.k, s]));
    const rows = J.ideas.filter(x => (k === 'all' || x.k === k) && (!q || x.t.startsWith(q))
      && (f === 'all' || (f === 'done' ? x.st === 'done' : x.st === 'open' || x.st === 'wait'))).reverse();
    $('#jrCnt').textContent = rows.length > 500 ? `показано 500 из ${rows.length}` : `${rows.length}`;
    $('#jrBody').innerHTML = rows.slice(0, 500).map(x => { const u = (S[x.k] || {}).unit || '';
      return `<tr><td class="mono">${day(x.day)}</td><td><a href="https://www.tradingview.com/chart/?symbol=${encodeURIComponent(x.t.replace(/-/g, '.'))}" target="_blank" rel="noopener"><b>${esc(x.t)}</b></a></td>
        <td>${esc((S[x.k] || {}).name || x.k)}</td><td class="mono hide-sm">${plan(x)}</td><td>${ST[x.st] || x.st}${x.st === 'done' ? ` <span class="time">${day(x.end)}</span>` : ''}</td>
        <td class="r mono ${x.st === 'done' ? col(x.res) : ''}">${x.st === 'done' ? `<b>${num(x.res) + u}</b>` : x.st === 'est' ? `<span class="time">≥ ${num(x.res) + u}</span>` : x.now != null ? `<span class="time">сейчас ${num(x.now) + u}</span>` : '—'}</td></tr>`; }).join('')
      || '<tr><td colspan="6" class="empty">Под фильтр ничего не попало</td></tr>';
  }
  window.jrShow = async () => {
    try { J = await api('/api/journal'); } catch (e) { J = null; }
    if (!J || !J.stats) { $('#jrSum').innerHTML = '<tr><td colspan="8" class="empty">Журнал ещё не посчитан</td></tr>'; return; }
    const keep = kind.value; sum(); if (keep) kind.value = keep; mark(); list();
  };
  if ($('#v-journal').classList.contains('on')) window.jrShow();
})();
