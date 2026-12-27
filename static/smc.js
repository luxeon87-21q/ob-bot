/* Вкладка «SMC»: пробой 4H и возврат в зону. Данные — data/smc.json (smc.py).
   Использует общие помощники страницы: $, $$, api, esc, fmt, chipGroup. */
(() => {
  const root = $('#v-smc');
  if (!root) return;
  let S = null;
  root.innerHTML = `
    <style>
      #v-smc h3{font-size:15px;margin:22px 0 10px} #v-smc .sub{color:var(--muted);font-size:12px;white-space:normal}
      @media (max-width:700px){#v-smc td,#v-smc th{padding-left:8px;padding-right:8px}}
    </style>
    <div class="toolbar"><b>Пробой 4H и возврат в зону</b><span class="count" id="smUpd"></span></div>
    <div class="hint">Слом нисходящей структуры, сильный пробойный бар, вход на возврате к уровню пробоя. Стоп под минимумом бара, цель — прошлая вершина.
      Проверка на истории (январь 2024 — декабрь 2026, 4 151 вход с целью от 1,5R): 31% в плюсе, +0,16R в среднем, у случайного входа −0,01R. Порог 1,5R подобран на этих же данных,
      поэтому преимущество не доказано. Не инвестиционная рекомендация.</div>
    <h3>Ждём возврата</h3>
    <div class="toolbar"><div class="chips" id="smW"><button class="chip on" data-f="main">Цель от 1,5R</button><button class="chip" data-f="all">Все</button></div>
      <input type="search" id="smQ" placeholder="Тикер…" style="width:120px"><span class="count" id="smWc"></span></div>
    <div class="card tbl-wrap"><table><thead><tr><th>Тикер</th><th class="r" title="На сколько цена выше лимита">До входа</th><th class="r">Лимит</th><th class="r">Стоп</th><th class="r">Цель</th>
      <th class="r" title="Прибыль к риску до цели">R</th><th class="r hide-sm" title="Вход плюс высота всей волны">Дальняя цель</th><th class="hide-sm">Пробойный бар</th><th class="r hide-sm" title="Объём бара к медиане 20 баров">Объём</th></tr></thead><tbody id="smWb"></tbody></table></div>
    <h3>Записанные входы</h3>
    <div class="toolbar"><div class="chips" id="smE"><button class="chip on" data-f="main">Цель от 1,5R</button><button class="chip" data-f="low">Цель ближе</button><button class="chip" data-f="vol">Откат на объёме</button><button class="chip" data-f="all">Все</button></div>
      <span class="count" id="smEc"></span></div>
    <div class="card tbl-wrap"><table><thead><tr><th>Дата</th><th>Тикер</th><th class="r">Вход</th><th class="r">Стоп</th><th class="r">Цель</th><th class="r hide-sm">R до цели</th>
      <th class="hide-sm">Колл-спред 60–90 дней</th><th>Статус</th><th class="r">Итог</th></tr></thead><tbody id="smEb"></tbody></table></div>`;
  const fw = chipGroup('#smW', draw, 'main'), fe = chipGroup('#smE', draw, 'main');
  $('#smQ').oninput = draw;
  const num = (v, d = 2) => v == null ? '—' : (v > 0 ? '+' : v < 0 ? '−' : '') + Math.abs(v).toFixed(d).replace('.', ',');
  const day = s => s ? s.slice(8, 10) + '.' + s.slice(5, 7) + '.' + s.slice(2, 4) : '—';
  const col = v => v > 0 ? 'up' : v < 0 ? 'down' : '';
  const tk = x => `<a href="https://www.tradingview.com/chart/?symbol=${encodeURIComponent(x.t.replace(/-/g, '.'))}&interval=240" target="_blank" rel="noopener"><b>${esc(x.t)}</b></a>`
    + (x.lev ? ' <span title="ETF с плечом">⚠️</span>' : '') + (x.g === 'A' ? ' <span class="badge gray" title="Второй ретест после новой вершины">2-й</span>' : '');
  const spread = x => { const s = x.spread; if (!s) return `<span class="sub">${esc(x.nospread || '—')}</span>`;
    return `${day(s.exp)}: +${fmt(s.k1)} / −${fmt(s.k2)}${s.mid > 0 ? ` ≈ ${fmt(s.mid)}` : ''}${s.why.length ? `<div class="sub">⚠️ ${esc(s.why.join(', '))}</div>` : ''}`; };
  function draw() {
    if (!S) return;
    const q = $('#smQ').value.trim().toUpperCase(), ok = x => !q || x.t.startsWith(q);
    const w = S.wait.filter(x => ok(x) && (fw() === 'all' || x.r1 >= 1.5));
    $('#smWc').textContent = w.length;
    $('#smWb').innerHTML = w.map(x => `<tr><td>${tk(x)}</td><td class="r mono">${num(x.dist, 1)}%</td><td class="r mono"><b>${fmt(x.top)}</b></td><td class="r mono">${fmt(x.stop)}</td>
      <td class="r mono">${fmt(x.t1)}</td><td class="r mono">${num(x.r1, 1)}</td><td class="r mono hide-sm">${fmt(x.t2)}</td><td class="mono hide-sm">${day(x.k)} · уровень ${fmt(x.L)}</td>
      <td class="r mono hide-sm">${x.vr == null ? '—' : '×' + x.vr.toFixed(1).replace('.', ',')}</td></tr>`).join('') || '<tr><td colspan="9" class="empty">Сетапов нет</td></tr>';
    const e = S.entries.filter(x => ok(x) && (fe() === 'all' || x.kind === fe())).slice().reverse(), d = e.filter(x => x.st === 'done');
    const avg = d.length ? d.reduce((a, x) => a + x.res, 0) / d.length : null;
    $('#smEc').textContent = `${e.length} с ${day(S.start)}` + (d.length ? ` · закрыто ${d.length}, в среднем ${num(avg)}R` : '');
    $('#smEb').innerHTML = e.slice(0, 500).map(x => `<tr><td class="mono">${day(x.bar)}</td><td>${tk(x)}</td><td class="r mono"><b>${fmt(x.e)}</b></td><td class="r mono">${fmt(x.stop)}</td>
      <td class="r mono">${fmt(x.t1)}</td><td class="r mono hide-sm">${num(x.r1, 1)}</td><td class="mono hide-sm">${spread(x)}</td>
      <td>${x.st === 'done' ? esc(x.why) + ` <span class="time">${day(x.end)}</span>` : x.st === 'void' ? 'не считается' : 'в работе'}</td>
      <td class="r mono ${x.st === 'done' ? col(x.res) : ''}">${x.st === 'done' ? `<b>${num(x.res)}R</b>` : x.now != null ? `<span class="time">сейчас ${num(x.now)}R</span>` : '—'}</td></tr>`).join('')
      || '<tr><td colspan="9" class="empty">Входов ещё не было: запись начата с этого дня, прошлые сделки не добавляем</td></tr>';
  }
  window.smShow = async () => {
    try { S = await api('/api/smc'); } catch (e) { S = null; }
    if (!S || !S.wait) { S = null; $('#smWb').innerHTML = '<tr><td colspan="9" class="empty">Сканер ещё не запускался</td></tr>'; return; }
    $('#smUpd').textContent = `обновлено ${day(S.updated)} ${S.updated.slice(11, 16)} NY · проверено ${S.n}` + (S.confirm.length ? ` · ждут подтверждения пробоя: ${S.confirm.length}` : '');
    draw();
  };
  if ($('#v-smc').classList.contains('on')) window.smShow();
})();
