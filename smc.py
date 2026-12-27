"""
SMC-ретест: слом структуры (CHoCH) → сильный пробойный бар 4H → возврат цены в зону пробоя.

Правила — «ТЗ SMC сканер v2». Именно они проверены на истории (963 тикера, январь 2024 — декабрь 2026),
поэтому пороги ниже без новой проверки не меняем. Вход — лимит на верхней границе зоны, стоп — под минимумом
пробойного бара, цель T1 — прошлая вершина. В Telegram идут только сетапы, где до T1 не меньше 1,5R;
в журнал записываются все входы.

  python smc.py                    — по расписанию: новые сообщения, cache/smc.json
  python smc.py --test [--tickers] — в любое время, без рассылки и записи
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

import data
import smc_slots

BASE = Path(__file__).resolve().parent
OUT_FILE = BASE / "cache" / "smc.json"
ET = "America/New_York"
SITE = "https://luxeon87-21q.github.io/ob-bot/#smc"

N = 3                  # баров слева и справа у экстремума
MIN_PRICE, MIN_DVOL = 5.0, 1e7
CHOCH_BARS = 60        # сколько баров ждём пробойный бар
RETEST_BARS = 80       # сколько баров ждём ретест
TREND_BARS = 120
MIN_R = 1.5            # до T1 не меньше — порог для Telegram
COST = 0.0005          # издержки на сторону
VOL_STRONG = 1.5
KEEP = 4000
DTE = (60, 90)
OI_LEG, SPREAD_MAX, DEBIT_MAX = 500, 0.10, 0.40
LEVERAGED = {"TQQQ", "SQQQ", "SOXL", "SOXS", "TNA", "TZA", "LABU", "LABD", "UPRO", "SPXU", "SPXL", "SPXS", "APPX",
             "TSLL", "NVDL", "FAS", "FAZ", "UVXY", "SVXY", "QLD", "SSO", "SDS", "QID", "NUGT", "JNUG", "BOIL", "KOLD"}
log = logging.getLogger("ob_bot.smc")


# ------------------------------------------------------------------ правила
def scan(h1: pd.DataFrame, d: pd.DataFrame, live: Optional[tuple] = None) -> List[dict]:
    """Все пробойные бары тикера и что было дальше. h1 — часовые свечи, d — закрытые 4H,
    live = (время, open, high, low) ещё не закрытой 4H: она может дать только касание зоны.
    У каждого сетапа: entries — входы (B, A), st — confirm / wait / between / done / off."""
    o, h, l, c, v = (d[k].to_numpy(float) for k in ("open", "high", "low", "close", "volume"))
    n, ix = len(c), d.index
    if n < 60:
        return []
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h, pc) - np.minimum(l, pc)
    atr = pd.Series(tr).rolling(14).mean().to_numpy()
    med = pd.Series(v).rolling(20).median().shift(1).to_numpy()
    dv = (pd.Series(c * v).rolling(40).median() * 2).to_numpy()
    SH: List[int] = []
    SL: List[int] = []
    arm, ch, out = None, None, []
    i = 25
    while i < n:
        p = i - N                                      # экстремум известен только через N баров
        if h[p] > max(h[p - N:p].max(), h[p + 1:i + 1].max()):
            SH.append(p)
        if l[p] < min(l[p - N:p].min(), l[p + 1:i + 1].min()):
            SL.append(p)
        if arm is None and len(SH) > 1 and len(SL) > 1:
            a, b = SL[-2:]
            x, y = SH[-2:]
            if l[b] < l[a] and h[y] < h[x] and (c[a + 1:i + 1] < l[a]).any() and i - x <= TREND_BARS:
                m = min(x, a)
                lo = m + int(np.argmin(l[m:i + 1]))
                q = [s for s in SH if s < lo]
                if q:
                    arm, ch = dict(wl=lo, lh=q[-1], pk=None), None
        if arm:
            if l[i] < l[arm["wl"]]:                    # новый минимум — волна начинается заново
                q = [s for s in SH if s < i]
                arm, ch = dict(wl=i, lh=q[-1] if q else arm["lh"], pk=None), None
            elif ch is None and c[i] > h[arm["lh"]]:
                ch = i
            elif ch is None and i - arm["wl"] > TREND_BARS:
                arm = None
            if arm and ch is not None:
                pk = arm["pk"]
                if i - max(ch, pk or 0) > CHOCH_BARS:
                    arm = None
                else:
                    ps = [s for s in SH if s > arm["wl"]]
                    L = max([h[arm["lh"]]] + [h[s] for s in ps[-1:]])
                    rg = h[i] - l[i]
                    if ((pk is None or (ps and ps[-1] >= pk)) and c[i] > L and rg > 0 and c[i] - L >= 0.3 * tr[i]
                            and tr[i] >= 1.2 * atr[i - 1] and c[i] - o[i] >= 0.6 * rg and h[i] - c[i] <= 0.2 * rg
                            and c[i] >= MIN_PRICE and dv[i] >= MIN_DVOL):
                        after = range(i + 1, min(n, i + 3))
                        held = all(c[j] >= L and l[j] >= l[i] for j in after)
                        if held:
                            out.append(_setup(h1, o, h, l, c, v, atr, med, ix, i, L, arm["wl"], pk is not None, live))
                        if held and len(after) == 2:
                            arm["pk"] = i
                        elif len(after) == 2:          # ложный пробой
                            if pk is None:
                                arm = None
                            else:
                                arm["pk"] = i
                        else:
                            break                      # ждём закрытия k+1 и k+2
        i += 1
    return out


def _setup(h1, o, h, l, c, v, atr, med, ix, k, L, wl, cont, live) -> dict:
    n = len(c)
    m = h1[(h1.index >= ix[k]) & (h1.index < ix[k] + pd.Timedelta(hours=4))]
    poc = L
    if len(m):
        poc = float(((m["high"] + m["low"] + m["close"]) / 3).iloc[int(np.argmax(m["volume"].to_numpy()))])
    top, bot = max(L, poc) + 0.15 * atr[k], min(L, poc) - 0.15 * atr[k]
    stop = l[k] - max(0.02 * atr[k], 0.01)
    s = dict(k=str(ix[k]), L=float(L), poc=poc, top=float(top), bot=float(bot), stop=float(stop), wl=float(l[wl]), wd=str(ix[wl]),
             ty="C" if cont else "F", vr=round(float(v[k] / med[k]), 2) if med[k] > 0 else None, bar=[float(x[k]) for x in (o, h, l, c)],
             entries=[])
    if k + 2 >= n:
        s.update(st="confirm", ih=float(h[k:].max()), ihd=str(ix[k + int(np.argmax(h[k:]))]))
        return s
    mx, away, tests, base, st = k, False, 0, 0.0, "wait"
    J = n + (live is not None)
    for j in range(k + 1, k + RETEST_BARS + 1):
        if j >= J:
            break
        cl = j < n
        lj, oj = (l[j], o[j]) if cl else (live[3], live[1])
        if j > k + 2 and away and lj <= top:
            tests += 1
            r = v[mx + 1:min(j, n)]
            e = float(min(oj, top))
            if e > stop:
                days = (ix[mx] - ix[wl]).days
                s["entries"].append(dict(g="B" if tests == 1 else "A", d=str(ix[j] if cl else live[0]), e=e, ih=float(h[mx]),
                                         days=int(days), hz=max(35, int(1.5 * days)),
                                         vol=bool(r.mean() < 0.8 * v[k]) if len(r) else True))
            away, base = False, h[mx]
            if tests >= 2:
                st = "done"
                break
        if not cl:
            break
        if c[j] < l[k]:
            st = "off"
            break
        if h[j] > h[mx]:
            mx = j
        if not away and ((tests == 0 and h[k + 1:j + 1].max() > top + 0.25 * atr[k]) or (tests == 1 and h[j] > base)):
            away = True
    else:
        st = "off"
    if st == "wait" and not away:
        st = "between"                                 # после первого входа ждём новую вершину
    s.update(st=st, ih=float(h[mx]), ihd=str(ix[mx]), left=max(0, k + RETEST_BARS - n + 1))
    return s


def outcome(d: pd.DataFrame, bar: str, e: float, stop: float, tgt: float, hz: int, live: Optional[tuple] = None) -> Optional[dict]:
    """Итог входа внутри свечи bar: всё закрываем на tgt, по стопу или по сроку. None — свечи ещё нет."""
    o, h, l, c = (d[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    ts = pd.Timestamp(bar)
    if ts not in d.index:
        return None
    i, risk = d.index.get_loc(ts), e - stop
    end = ts + pd.Timedelta(days=hz)
    for j in range(i, len(c)):
        x = why = None
        if d.index[j] > end:
            x, why = o[j], "срок"
        elif l[j] <= stop:
            x, why = (min(stop, o[j]) if j > i else stop), "стоп"
        elif j > i and h[j] >= tgt:                    # в свече входа максимум мог быть до входа
            x, why = max(tgt, o[j]), "цель"
        if x is not None:
            return dict(st="done", res=round(float((x - e - COST * (e + x)) / risk), 3), end=str(d.index[j].date()), why=why)
    px = live[4] if live is not None else c[-1]
    return dict(st="open", now=round(float((px - e) / risk), 2))


# ------------------------------------------------------------------ данные
def universe() -> List[str]:
    """Тот же список, на котором проверены правила: акции и ETF с живыми опционами."""
    import hammer
    ld = lambda f: json.loads((BASE / "cache" / f).read_text(encoding="utf-8"))
    oi = ld("options.json")
    return sorted({t for t, x in oi.items() if (x or {}).get("oi", 0) >= 5000} | set(ld("opt_universe.json")["tickers"]) | set(hammer.ETFS))


def fetch(tickers: List[str], pause: float = 1.0) -> Dict[str, pd.DataFrame]:
    out: Dict[str, pd.DataFrame] = {}
    for rnd in range(2):
        todo = [t for t in tickers if t not in out]
        for i in range(0, len(todo), 60):
            part = todo[i:i + 60]
            try:
                got = data._download([t.replace(".", "-") for t in part], "729d")
            except Exception as e:
                log.warning("загрузка %s…: %s", part[:3], e)
                continue
            for t in part:
                x = got.get(t.replace(".", "-"))
                if x is not None and len(x) >= 300:
                    x = x.dropna(subset=["open", "high", "low", "close"])
                    x.index = x.index.tz_convert(ET)
                    out[t] = x
            time.sleep(pause)
        if len(out) > 0.95 * len(tickers):
            break
    return out


def split_live(h1: pd.DataFrame, now: pd.Timestamp) -> tuple:
    """(закрытые 4H, незакрытая свеча: время, open, high, low, last)."""
    d = data.to_4h(h1, now)
    d = d[d["volume"] > 0]
    day, noon = now.normalize(), now.normalize() + pd.Timedelta(minutes=810)
    for start, stop in ((day + pd.Timedelta(minutes=570), noon), (noon, day + pd.Timedelta(minutes=960))):
        x = h1[(h1.index >= start) & (h1.index < stop)]
        if len(x) and (not len(d) or d.index[-1] < start):
            return d, (start, float(x["open"].iloc[0]), float(x["high"].max()), float(x["low"].min()), float(x["close"].iloc[-1]))
    return d, None


# ------------------------------------------------------------------ колл-спред
def _q(ch, k):
    r = ch.iloc[(ch["strike"] - k).abs().argsort().iloc[0]]
    f = lambda x: float(x) if x == x and x is not None else 0.0
    return dict(k=float(r["strike"]), bid=f(r["bid"]), ask=f(r["ask"]), oi=int(f(r["openInterest"])))


def price_spread(ch: pd.DataFrame, exp: str, e: float, t1: float) -> Optional[dict]:
    """Купить колл у цены входа, продать колл у цели. why — чем спред не подходит."""
    a, b = _q(ch, e), _q(ch[ch["strike"] > e], t1) if (ch["strike"] > e).any() else None
    if not b or b["k"] <= a["k"]:
        return None
    r = dict(exp=exp, k1=a["k"], k2=b["k"], w=round(b["k"] - a["k"], 2), why=[])
    if not (a["bid"] and a["ask"] and b["bid"] and b["ask"]):
        r["why"].append("нет котировок")
        return r
    mid = (a["bid"] + a["ask"] - b["bid"] - b["ask"]) / 2
    r.update(mid=round(mid, 2), now=round(a["ask"] - b["bid"], 2))
    if mid <= 0:
        r["why"].append("котировки не сходятся")
        return r
    if min(a["oi"], b["oi"]) < OI_LEG:
        r["why"].append(f"мало OI ({min(a['oi'], b['oi'])})")
    if max((x["ask"] - x["bid"]) / ((x["ask"] + x["bid"]) / 2) for x in (a, b)) > SPREAD_MAX:
        r["why"].append("широкий спред котировок")
    if mid > DEBIT_MAX * r["w"]:
        r["why"].append(f"дорого: {mid / r['w'] * 100:.0f}% ширины")
    return r


def call_spread(t: str, e: float, t1: float, day: str) -> dict:
    """Лучший колл-спред на 60–90 дней и дата отчёта."""
    import yfinance as yf
    out: dict = {}
    try:
        tk = yf.Ticker(t.replace(".", "-"))
        exps = [x for x in tk.options or () if DTE[0] <= (pd.Timestamp(x) - pd.Timestamp(day)).days <= DTE[1]]
        got = []
        for x in exps:
            ch = tk.option_chain(x).calls
            for k in ("strike", "bid", "ask", "openInterest"):
                ch[k] = pd.to_numeric(ch[k], errors="coerce")
            s = price_spread(ch.dropna(subset=["strike"]).reset_index(drop=True), x, e, t1)
            if s:
                got.append(s)
        if got:
            out["spread"] = min(got, key=lambda s: (len(s["why"]), s.get("mid", 1e9) / s["w"]))
        else:
            out["nospread"] = "нет подходящих страйков" if exps else "нет экспирации на 60–90 дней"
    except Exception as ex:
        log.warning("опционы %s: %s", t, ex)
        out["nospread"] = "Yahoo не отдал опционы"
    try:
        import seasonal
        ed = seasonal.next_earnings(t)
        till = (out.get("spread") or {}).get("exp") or str((pd.Timestamp(day) + pd.Timedelta(days=DTE[1])).date())
        out["earn"] = ed.isoformat() if ed and str(ed)[:10] <= till else None      # после экспирации отчёт не важен
    except Exception:
        out["earn"] = None
    return out


# ------------------------------------------------------------------ сборка
def rr(e: float, stop: float, tgt: float) -> float:
    return round((tgt - e) / (e - stop), 2)


def build(hist: Dict[str, pd.DataFrame], now: pd.Timestamp, prev: dict) -> tuple:
    """Новый smc.json (dict), новые входы, новые ожидания. Записанные входы задним числом не меняются."""
    first = not prev.get("start")
    start = prev.get("start") or str(now)[:19]
    t0 = pd.Timestamp(start, tz=ET) if pd.Timestamp(start).tzinfo is None else pd.Timestamp(start)
    ent = {x["id"]: x for x in prev.get("entries", [])}
    seen = set(prev.get("seen", []))
    wait, fresh, alerts, conf, alive = [], [], [], [], set()
    for t, h1 in hist.items():
        try:
            d, live = split_live(h1, now)
            ss = scan(h1, d, live)
        except Exception as ex:
            log.warning("%s: %s: %s", t, type(ex).__name__, ex)
            continue
        px = live[4] if live else float(d["close"].iloc[-1])
        for x in (x for x in ent.values() if x["t"] == t and x["st"] == "open"):
            ref = d["close"][d.index == pd.Timestamp(x["k"])]
            if len(ref) and abs(float(ref.iloc[0]) / x["kc"] - 1) > 0.2:     # сплит: старые уровни больше не годятся
                x["st"] = "void"
                x.pop("now", None)
                continue
            r = outcome(d, x["bar"], x["e"], x["stop"], x["t1"], x["hz"], live)
            if r:
                x.pop("now", None)
                x.update(r)
        for s in ss:
            sid = f"{t}|{s['k'][:16]}"
            kc = s["bar"][3]
            common = dict(t=t, k=s["k"], ty=s["ty"], L=round(s["L"], 4), poc=round(s["poc"], 4), top=round(s["top"], 4), bot=round(s["bot"], 4),
                          stop=round(s["stop"], 4), wl=round(s["wl"], 4), wd=s["wd"], vr=s["vr"], kc=round(kc, 4), lev=t in LEVERAGED)
            for x in s["entries"]:
                eid = f"{sid}|{x['g']}"
                if eid in ent or pd.Timestamp(x["d"]) + pd.Timedelta(hours=4) <= t0:
                    continue
                y = dict(common, id=eid, g=x["g"], bar=x["d"], day=x["d"][:10], e=round(x["e"], 4), t1=round(x["ih"], 4),
                         t2=round(x["e"] + x["ih"] - s["wl"], 4), hz=x["hz"], days=x["days"], vol=x["vol"], at=now.isoformat(timespec="minutes"),
                         r1=rr(x["e"], s["stop"], x["ih"]), st="open")
                y["kind"] = "vol" if not x["vol"] else "main" if y["r1"] >= MIN_R else "low"
                r = outcome(d, y["bar"], y["e"], y["stop"], y["t1"], y["hz"], live)
                if r:
                    y.update(r)
                ent[eid] = y
                if not first:
                    y["late"] = bool(now - pd.Timestamp(x["d"]) > pd.Timedelta(hours=20))      # сканер стоял: не рассылаем
                    fresh.append(y)
            if s["st"] in ("wait", "confirm"):
                g = "A" if s["entries"] else "B"
                y = dict(common, id=f"{sid}|{g}", g=g, st=s["st"], px=round(px, 4), t1=round(s["ih"], 4), t2=round(s["top"] + s["ih"] - s["wl"], 4),
                         left=s.get("left"), r1=rr(s["top"], s["stop"], s["ih"]), dist=round((px / s["top"] - 1) * 100, 2))
                (wait if s["st"] == "wait" else conf).append(y)
                if s["st"] == "wait":
                    alive.add(y["id"])
                    if y["r1"] >= MIN_R and y["id"] not in seen:
                        seen.add(y["id"])
                        if not first:
                            alerts.append(y)
    rows = sorted(ent.values(), key=lambda x: (x["bar"], x["id"]))[-KEEP:]
    wait.sort(key=lambda x: x["dist"])
    res = dict(updated=now.isoformat(timespec="seconds"), start=start, n=len(hist), wait=wait, confirm=conf, entries=rows,
               seen=sorted(i for i in seen if i in alive))
    told = set(prev.get("seen", []))
    fresh = [x for x in fresh if not x.get("late") and (x["kind"] == "main" or x["id"] in told)]
    return res, fresh, alerts


# ------------------------------------------------------------------ сообщение
def _n(x, d=2):
    return "—" if x is None else f"{x:.{d}f}".replace(".", ",")


def _d(iso):
    return f"{iso[8:10]}.{iso[5:7]}"


def spread_line(x: dict) -> str:
    s = x.get("spread")
    if not s:
        return f"\n  Колл-спред: {x['nospread']}" if x.get("nospread") else ""
    k = lambda v: f"{v:g}".replace(".", ",")
    r = f"\n  Колл-спред {_d(s['exp'])}.{s['exp'][:4]}: купить {k(s['k1'])}, продать {k(s['k2'])}"
    if s.get("mid") and s["mid"] > 0:
        r += f" ≈ {_n(s['mid'])} (${s['mid'] * 100:.0f} — весь риск)"
    return r + ("\n  ⚠️ спред не подходит: " + ", ".join(s["why"]) if s["why"] else "")


def message(fresh: List[dict], alerts: List[dict]) -> str:
    if not fresh and not alerts:
        return ""
    out = ["🎯 <b>SMC: ретест пробоя 4H</b>"]
    good, bad = [x for x in fresh if x["kind"] == "main"], [x for x in fresh if x["kind"] != "main"]
    link = lambda t: f"<b>{html.escape(t)}</b>"
    if good:
        out.append("\n✅ <b>Вход: цена в зоне</b>")
        for x in good:
            out.append(f"{link(x['t'])}{' ⚠️ ETF с плечом' if x['lev'] else ''}{' · второй ретест' if x['g'] == 'A' else ''}\n"
                       f"  Вход {_n(x['e'])} · стоп {_n(x['stop'])} (−{_n((1 - x['stop'] / x['e']) * 100, 1)}%)\n"
                       f"  Цель {_n(x['t1'])} (+{_n(x['r1'], 1)}R), дальняя {_n(x['t2'])}" + spread_line(x)
                       + (f"\n  ⚠️ отчёт {_d(x['earn'])}" if x.get("earn") else "")
                       + ("\n  ⛔ уже сработал стоп" if x.get("why") == "стоп" else ""))
    if alerts:
        out.append("\n⏳ <b>Ждём возврата</b> (пробой удержан, лимит можно поставить заранее)")
        for x in sorted(alerts, key=lambda x: x["dist"]):
            out.append(f"{link(x['t'])}{' ⚠️ плечо' if x['lev'] else ''}: лимит {_n(x['top'])}, стоп {_n(x['stop'])}, цель {_n(x['t1'])} "
                       f"(+{_n(x['r1'], 1)}R) · сейчас {_n(x['px'])}, +{_n(max(0, x['dist']), 1)}%")
    if bad:
        out.append("\n⚪ <b>Коснулись зоны, но вход не подтверждён</b>")
        for x in bad:
            out.append(f"{link(x['t'])}: " + ("откат на большом объёме" if x["kind"] == "vol" else f"до цели только {_n(x['r1'], 1)}R"))
    out.append(f"\n🌐 {SITE}\n<i>На истории около 70% таких сделок закрывались по стопу, преимущество не доказано. "
               "Цены Yahoo, могут опаздывать. Отключить — /smc. Не инвестиционная рекомендация.</i>")
    return "\n".join(out)


# ------------------------------------------------------------------ запуск
def _output(**kv) -> None:
    f = os.environ.get("GITHUB_OUTPUT")
    if f:
        with open(f, "a") as fh:
            fh.writelines(f"{k}={v}\n" for k, v in kv.items())


def load() -> dict:
    try:
        return json.loads(OUT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def main():
    import bot
    import tg
    bot.load_env(BASE / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[logging.StreamHandler(sys.stdout)])
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true", help="в любое время, без рассылки и записи")
    ap.add_argument("--seed", action="store_true", help="первый запуск: записать список ожидания без рассылки")
    ap.add_argument("--tickers")
    a = ap.parse_args()
    now = pd.Timestamp.now(tz=ET)
    prev, key = load(), smc_slots.slot(now.date(), now.hour * 60 + now.minute)
    if not a.test and not a.seed and (not key or prev.get("slot") == key):
        log.info("сейчас считать нечего: %s", key)
        return
    tk = [t.strip().upper() for t in a.tickers.split(",")] if a.tickers else universe()
    tk = sorted(set(tk) | {x["t"] for x in prev.get("entries", []) if x["st"] == "open"}) if not a.tickers else tk
    hist = fetch(tk)
    log.info("свечи: %d из %d", len(hist), len(tk))
    if len(hist) < 0.7 * len(tk):
        raise RuntimeError("Yahoo отдал слишком мало тикеров — не сохраняю")
    if a.test:                                         # как выглядело бы сообщение за последние 3 дня
        p = dict(start=str(now - pd.Timedelta(days=5))[:19])
        res, fresh, alerts = build(hist, now, p)
        fresh = [x for x in res["entries"] if x["kind"] == "main"][-6:]
        for x in fresh:
            x.update(call_spread(x["t"], x["e"], x["t1"], str(now.date())))
        print(message(fresh, alerts[:8]))
        log.info("ждут %d (от %.1fR: %d), подтверждение %d, входов за 5 дней %d", len(res["wait"]), MIN_R, sum(x["r1"] >= MIN_R for x in res["wait"]),
                 len(res["confirm"]), len(res["entries"]))
        return
    last = max(x.index[-1] for x in hist.values())
    if key and not a.seed and last.date() != now.date():
        raise RuntimeError(f"котировки не сегодняшние ({last}) — повторю")
    res, fresh, alerts = build(hist, now, prev)
    for x in fresh:
        if x["kind"] == "main":
            x.update(call_spread(x["t"], x["e"], x["t1"], x["day"]))
    res["slot"] = key or prev.get("slot")
    msg = message(fresh, alerts)
    log.info("ждут %d, новых ожиданий %d, новых входов %d, записано входов %d", len(res["wait"]), len(alerts), len(fresh), len(res["entries"]))
    token = os.environ.get("TELEGRAM_TOKEN", "")
    if msg and token and not a.seed:
        log.info("разослано подписчикам: %d", tg.broadcast_one(token, tg.load(), msg, key="smc"))
    OUT_FILE.write_text(json.dumps(res, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    _output(saved="true", deploy="true" if msg or a.seed or str(prev.get("updated"))[:10] != str(now.date()) or (key or "").endswith(("1612", "1312")) else "false")


if __name__ == "__main__":
    main()
