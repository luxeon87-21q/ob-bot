"""
Хаммер + бабочка: своевременный сигнал и цена входа.

  --mode pre   последний торговый день недели, ≈15:05 по Нью-Йорку: поиск хаммеров по ещё не закрытой неделе,
               чтобы успеть войти до закрытия. Окончательный список — субботний hammer.py.
  --mode live  следующая неделя, раз в час с 10:20: свежие котировки по сигналам субботнего списка.
               Первый раз за неделю сообщение идёт по всем сигналам, дальше — только когда цена стала подходящей
               или сигнал отменился.

Цена входа: лимит — середина спреда бабочки; поднимать можно на четверть расстояния до «купить сразу»
(крылья по аску, середина по биду), но не выше потолка — прибыль не меньше MIN_RR цен бабочки.
Котировки Yahoo опаздывают примерно на 15 минут. Результат — cache/hammer_live.json.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional

import pandas as pd

import hammer
from hammer_slots import slot, week_live

BASE = Path(__file__).resolve().parent
OUT_FILE = BASE / "cache" / "hammer_live.json"
ET = "America/New_York"
MIN_RR = 3.0            # прибыль / цена бабочки, не меньше → цена не выше ширины / 4
MIN_CREDIT = 0.5        # кредит двух проданных ≥ 50% дебета двух купленных
STEP_UP = 0.25          # насколько поднимать лимит от середины к «купить сразу»
WIDE = 0.30             # «купить сразу» дороже середины больше чем на 30% — спред широкий
SUSPECT_RR = 15
log = logging.getLogger("ob_bot.hammer_live")


# ------------------------------------------------------------------ цена входа
def _cents(x: float) -> float:
    return math.floor(x * 100 + 1e-6) / 100


def price_fly(f: dict) -> dict:
    """Цена бабочки по котировкам: mid — середина, now — купить сразу, limit / upto — лимит и до скольких поднимать."""
    w = f["km"] - f["kl"]
    cap = _cents(w / (MIN_RR + 1))
    r = dict(exp=f["exp"], kl=f["kl"], km=f["km"], kh=f["kh"], width=w, cap=cap, st="noquote")
    (lb, la), (mb, ma), (hb, ha) = f["q"]
    # у дальнего крыла бид часто нулевой — это нормально; без остальных котировок цену не определить
    if not (lb and la and mb and ma and ha) or la < lb or ma < mb or ha < (hb or 0):
        return r
    L, M, H = (lb + la) / 2, (mb + ma) / 2, ((hb or 0) + ha) / 2
    mid, now = L + H - 2 * M, la + ha - 2 * mb
    r.update(mid=round(mid, 3), now=round(now, 2), ratio=round(2 * M / (L + H), 3))
    if mid <= 0.01:
        r["st"] = "badquote"
        return r
    r["rr"] = round((w - mid) / mid, 1)
    r["wide"] = now - mid > WIDE * mid
    r["suspect"] = r["rr"] > SUSPECT_RR
    if r["ratio"] < MIN_CREDIT:
        r["st"] = "credit"
    elif _cents(mid) > cap or _cents(mid) < 0.01:
        r["st"] = "dear"
    else:
        r["st"] = "enter"
        r["limit"] = _cents(mid)
        r["upto"] = max(r["limit"], min(cap, _cents(mid + STEP_UP * (now - mid))))
    return r


ORDER = {"enter": 0, "dear": 1, "credit": 2, "badquote": 3, "noquote": 4}


def advise(c: dict, flies: List[dict], px: Optional[float], low: Optional[float], was_broken: bool = False) -> dict:
    """Совет по тикеру: лучшая из экспираций и состояние самого сигнала."""
    ps = sorted((price_fly(f) for f in flies), key=lambda p: (ORDER[p["st"]], bool(p.get("suspect")), -p.get("rr", 0)))
    r = dict(ticker=c["ticker"], day=c["day"], low=c["low"], high=c["high"], close=c["close"], target=c["target"],
             earnings=c.get("earnings"), px=px, flies=ps, st=ps[0]["st"] if ps else "noquote")
    if was_broken or (low is not None and low < c["low"]) or (px is not None and px < c["low"]):
        r["st"] = "broken"
    elif px is not None and px >= c["target"]:
        r["st"] = "target"
    return r


# ------------------------------------------------------------------ котировки
def quote(c: dict, today: Optional[str]) -> tuple:
    """Свежие котировки ног тех же бабочек: (flies с q, цена, минимум дня). today — отбросить не сегодняшние цены."""
    import yfinance as yf
    tk, flies, u = yf.Ticker(c["ticker"].replace(".", "-")), [], {}
    for f in c["flies"]:
        ch = tk.option_chain(f["exp"])
        u = getattr(ch, "underlying", None) or u
        k = pd.to_numeric(ch.calls["strike"], errors="coerce")
        q = []
        for s in (f["kl"], f["km"], f["kh"]):
            m = ch.calls[(k - s).abs() < 1e-6]
            q.append((hammer._num(m["bid"].iloc[0]), hammer._num(m["ask"].iloc[0])) if len(m) else (None, None))
        flies.append(dict(exp=f["exp"], kl=f["kl"], km=f["km"], kh=f["kh"], q=q))
    if today:
        ts = u.get("regularMarketTime")
        if not ts or str(pd.Timestamp(ts, unit="s", tz="UTC").tz_convert(ET).date()) != today:
            raise RuntimeError("котировки не сегодняшние")
    return flies, hammer._num(u.get("regularMarketPrice")), hammer._num(u.get("regularMarketDayLow"))


def check(rows: List[dict], today: Optional[str], old: dict, fetch: Callable = quote, pause: float = 2.0) -> List[dict]:
    out = []
    for c in rows:
        prev = old.get(c["ticker"], {})
        res = None
        for attempt in range(3):
            try:
                fl, px, low = fetch(c, today)
                res = advise(c, fl, px, low, prev.get("st") == "broken")
                break
            except Exception as e:
                log.warning("%s (попытка %d): %s: %s", c["ticker"], attempt + 1, type(e).__name__, str(e)[:150])
                time.sleep(pause * (attempt + 1))
        if res is None:                  # Yahoo не ответил: совета нет, отмену сигнала помним
            res = advise(c, [], None, None, prev.get("st") == "broken")
        out.append(res)
    return sorted(out, key=lambda r: ({"enter": 0, "dear": 1}.get(r["st"], 2), r["ticker"]))


# ------------------------------------------------------------------ сообщения
def _n(x, d=2):
    return "—" if x is None else f"{x:.{d}f}".replace(".", ",")


def _k(x):
    return f"{x:g}".replace(".", ",")


def _d(iso):
    return f"{iso[8:10]}.{iso[5:7]}"


def count(p: dict, risk: float) -> int:
    """Сколько бабочек можно взять, чтобы потерять не больше risk $, даже если лимит поднят до предела."""
    return int(risk / (p["upto"] * 100) + 1e-6)


def card(r: dict, risk: Optional[float] = None) -> str:
    p = r["flies"][0] if r["flies"] else None
    icon = {"enter": "✅", "dear": "⏳", "broken": "⛔", "target": "⛔"}.get(r["st"], "⚪")
    s = f"\n{icon} <b>{r['ticker']}</b>  акция {_n(r['px'] or r['close'])}  🎯 {_n(r['target'])}"
    if r["st"] == "broken":
        return s + f"\n  Сигнал отменён: цена ниже минимума свечи {_n(r['low'])}"
    if r["st"] == "target":
        return s + "\n  Поздно: акция уже дошла до цели"
    if not p:
        return s + "\n  Нет свежих котировок — цену входа не определить"
    if p["st"] != "enter":
        s += f"\n  Бабочка {_d(p['exp'])}: коллы {_k(p['kl'])} / {_k(p['km'])} / {_k(p['kh'])}"
    else:
        n = count(p, risk) if risk else 1
        if not n:
            return s + (f"\n  Пропустить: 1 бабочка {_d(p['exp'])} ({_k(p['kl'])} / {_k(p['km'])} / {_k(p['kh'])}) стоит до "
                        f"${p['upto'] * 100:.0f} — больше вашего риска ${risk:.0f}")
        s += (f"\n{hammer.order_lines(p, n)}\n  Одной заявкой (Butterfly), <b>лимит {_n(p['limit'])}</b>" + (f", можно поднять до {_n(p['upto'])}" if p["upto"] > p["limit"] else "")
              + f"; дороже {_n(p['cap'])} не входить\n  " + (f"Всего бабочек: {n}, цена ≈ ${p['limit'] * 100 * n:.0f} (не больше ${p['upto'] * 100 * n:.0f} при риске ${risk:.0f})" if risk
                   else f"Цена 1 бабочки (4 контракта) ≈ ${p['limit'] * 100:.0f}")
              + f" — это и максимальный убыток, без комиссий; макс. прибыль ×{_n((p['width'] - p['limit']) / p['limit'], 1)}")
        if p["wide"]:
            s += f"\n  ⚠️ широкий спред (сразу купить — {_n(p['now'])}): проверьте цену в терминале"
        if p["suspect"]:
            s += "\n  ⚠️ подозрительно дёшево: проверьте цены в терминале"
    if p["st"] == "dear":
        s += f"\n  Не входить: сейчас ≈{_n(p['mid'])}, нужно не дороже {_n(p['cap'])}"
        if p["wide"]:
            s += "\n  ⚠️ широкий спред, цена приблизительная"
    elif p["st"] == "credit":
        s += f"\n  Не входить: кредит {p['ratio'] * 100:.0f}% дебета, нужно от 50%"
    elif p["st"] != "enter":
        s += "\n  Цену входа не определить: нет нормальных котировок по страйкам"
    if r.get("earnings") and r["earnings"] <= p["exp"]:
        s += f"\n  ⚠️ отчёт {_d(r['earnings'])} — до экспирации"
    return s


FOOT = f"\n\n🌐 {hammer.SITE_URL}\nКотировки с задержкой около 15 минут. Не инвестиционная рекомендация."


def total(rows: List[dict], risk: Optional[float]) -> str:
    """Несколько входов сразу — общий риск; без заданной суммы — подсказка про /risk."""
    go = [r["flies"][0] for r in rows if r["st"] == "enter"]
    if not go:
        return ""
    if not risk:
        return "\n\nКоличество — на 1 бабочку. Свой риск на сделку: <code>/risk 500</code>"
    n = [count(p, risk) for p in go]
    if sum(x > 0 for x in n) < 2:
        return ""
    return f"\n\n💰 Если взять все: риск до ${sum(x * p['upto'] * 100 for x, p in zip(n, go)):.0f}"


def message(kind: str, rows: List[dict], first: bool, sent: dict, risk: Optional[float] = None) -> str:
    """Текст рассылки ('' — слать нечего). sent (тикер → что уже сообщили) обновляется на месте."""
    if kind == "live" and not first:
        new = [r for r in rows if r["st"] == "enter" and sent.get(r["ticker"]) != "enter"]
        off = [r for r in rows if r["st"] in ("broken", "target") and sent.get(r["ticker"]) != "off"]
        show = new + off
        head = "🔨 <b>Хаммер + бабочка</b> — " + ("можно входить" if new else "сигнал отменён")
    else:
        show = rows
        head = ("🔨 <b>Хаммер + бабочка</b> — предварительно, неделя ещё не закрыта\nСвеча может измениться до закрытия; итог — в субботу."
                if kind == "pre" else "🔨 <b>Хаммер + бабочка</b> — цены входа сейчас")
    if not show:
        return ""
    for r in show:
        if r["st"] == "enter":
            sent[r["ticker"]] = "enter"
        elif r["st"] in ("broken", "target"):
            sent[r["ticker"]] = "off"
    return head + "\n" + "\n".join(card(r, risk) for r in show) + total(show, risk) + FOOT


# ------------------------------------------------------------------ запуск
def _load(f: Path) -> dict:
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return {}


def run_pre(today: Optional[str], tickers: Optional[List[str]] = None) -> tuple:
    import seasonal
    tickers = tickers or seasonal.prefilter(seasonal.all_us_stocks(), seasonal.Params()) + hammer.ETFS
    res = hammer.scan(tickers, live=True)
    cand = [c for c in res["rows"] if not today or c["day"] == today]
    rows = []
    for c in cand:
        fl = [dict(exp=f["exp"], kl=f["kl"], km=f["km"], kh=f["kh"], q=[(x["bid"], x["ask"]) for x in f["legs"]])
              for f in c["flies"]]
        rows.append(advise(c, fl, c["close"], None))
    rows.sort(key=lambda r: ({"enter": 0, "dear": 1}.get(r["st"], 2), r["ticker"]))
    return res["week"], rows


def _output(**kv) -> None:
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as fh:
            for k, v in kv.items():
                fh.write(f"{k}={v}\n")


def main():
    import bot
    import tg
    bot.load_env(BASE / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[logging.StreamHandler(sys.stdout)])
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("auto", "pre", "live"), default="auto")
    ap.add_argument("--test", action="store_true", help="в любое время, без рассылки и записи; для live — --tickers не нужен")
    ap.add_argument("--risk", type=float, help="только для --test: риск на сделку, $")
    ap.add_argument("--tickers", help="только для --test --mode pre")
    a = ap.parse_args()
    now = pd.Timestamp.now(tz=ET)
    d, today = now.date(), str(now.date())
    ham, st = _load(hammer.SCAN_FILE), _load(OUT_FILE)
    if a.test:
        if a.mode == "pre":
            wk, rows = run_pre(None, [t.strip().upper() for t in a.tickers.split(",")] if a.tickers else None)
        else:
            wk, rows = ham.get("week"), check(ham.get("rows", []), None, {})
        print(wk, message("pre" if a.mode == "pre" else "live", rows, True, {}, a.risk) or "сигналов нет")
        return
    s = slot(d, now.hour * 60 + now.minute)
    if not s or st.get("slot") == s[1] or (a.mode != "auto" and a.mode != s[0]):
        log.info("сейчас считать нечего: %s", s)
        return
    kind, key = s
    if kind == "pre":
        week, rows = run_pre(today)
        first, sent = True, {}
    else:
        week = ham.get("week") or ""
        if not ham.get("rows") or not week or not week_live(week, d):
            log.info("сигналов прошлой недели нет")
            return
        same = st.get("kind") == "live" and st.get("week") == week
        sent = st.get("sent", {}) if same else {}
        first = not same
        rows = check(ham["rows"], today, {r["ticker"]: r for r in st.get("rows", [])} if same else {})
        if all(r["st"] == "noquote" and not r["flies"] for r in rows):
            raise RuntimeError("Yahoo не отдал сегодняшние котировки — повторю")   # планировщик запустит ещё раз
    before = {r["ticker"]: r["st"] for r in st.get("rows", [])}
    was = dict(sent)
    msg = message(kind, rows, first, sent)
    for r in rows:
        log.info("%s: %s %s", r["ticker"], r["st"], {k: r["flies"][0].get(k) for k in ("mid", "now", "limit", "upto", "cap")} if r["flies"] else "")
    token = os.environ.get("TELEGRAM_TOKEN", "")
    if msg and token:
        # количество у каждого своё — по его /risk
        log.info("разослано подписчикам: %d", tg.broadcast_one(
            token, tg.load(), lambda sub: message(kind, rows, first, dict(was), sub.get("risk")), key="hammer"))
    OUT_FILE.write_text(json.dumps(dict(week=week, kind=kind, slot=key, made=now.isoformat(timespec="seconds"), rows=rows, sent=sent),
                                   ensure_ascii=False, separators=(",", ":"), default=str), encoding="utf-8")
    # сайт обновляем, когда есть что показать: сообщение, смена статуса или первая проверка дня
    changed = before != {r["ticker"]: r["st"] for r in rows} or str(st.get("made", ""))[:10] != today
    _output(saved="true", deploy="true" if msg or (changed and (rows or before)) else "false")


if __name__ == "__main__":
    main()
