"""
Журнал идей: чем закончилась каждая идея, которую прислал бот.

Идеи берутся из сохранённых результатов сканеров (история git файлов cache/*.json и лента signals.jsonl) —
в том виде, в каком бот их выдал, задним числом ничего не пересчитывается. Итог считается по настоящим
ценам и по заранее заданным правилам (RULES). Результат — после издержек там, где это возможно.

  python journal.py            — дополнить журнал, посчитать итоги, cache/journal.json
  python journal.py --weekly   — ещё и разослать сводку (один раз в неделю)
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

import nyse

BASE = Path(__file__).resolve().parent
OUT_FILE = BASE / "cache" / "journal.json"
ET = "America/New_York"
START = "2026-11-05"          # раньше правила сканеров ещё менялись
COST = 0.0005                 # издержки на сторону для сделок с акциями
HOR4 = 20                     # свечей 4H
OPT_FEE = 4 * 0.0065          # комиссия за 4 контракта бабочки, $ на акцию
OPT_EXIT = OPT_FEE + 4 * 0.01  # выход: комиссия и цент проскальзывания на контракт (как в hammer.FRICTION)
SEC_MIN, SEC_SHARE = 3, 0.4   # «скопление»: от 3 идей в работе и от 40% всех идей этого вида — из одного сектора
SEC_LOOKUPS = 60              # запросов сектора к Yahoo за один прогон
MA_DAYS = {"D": 20, "W": 65, "M": 126, "200D": 20, "200W": 65, "R200D": 20, "R200W": 65}
MIN_N = 30                    # меньше — «мало данных»
MIN_WEEKS = 8                 # на меньшем числе недель разброс не оценить: выводы были бы поспешными
KEEP = 20000
log = logging.getLogger("ob_bot.journal")

# порядок, название, единица результата, правило
RULES = {
    "ob_new": ("Новый бычий OB", "R", "лимит у верха зоны (ждём 20 свечей 4H), стоп — низ зоны, цель 2R, держим до 20 свечей"),
    "ob_touch": ("Первое касание бычьего OB", "R", "вход по открытию следующей свечи 4H, стоп — низ зоны, цель 2R, до 20 свечей"),
    "wolfe": ("Вульф, бычий", "R", "вход по открытию следующей свечи, стоп за точкой 5, цель — линия 1–4, до 20 свечей"),
    "rsidiv": ("Дивергенция RSI", "R", "первое подтверждение, вход по открытию следующей свечи, стоп под минимумом B, цель 2R, до 20 свечей"),
    "ma_200W": ("Касание 200-й, недели", "R", "вход на следующий день, стоп — средняя минус 1,5 ATR недели, цель 2R, до 65 дней"),
    "ma_200D": ("Касание 200-й, дни", "R", "то же по дневной ATR, до 20 дней"),
    "ma_R200W": ("Сопротивление 200-й, недели", "R", "продажа (шорт) на следующий день, стоп — средняя плюс 1,5 ATR недели, цель 2R, до 65 дней"),
    "ma_R200D": ("Сопротивление 200-й, дни", "R", "то же по дневной ATR, до 20 дней"),
    "ma_W": ("Скользящая, недели", "R", "вход на следующий день, стоп — средняя минус 1,5 ATR недели, цель 2R, до 65 дней"),
    "ma_M": ("Скользящая, месяцы", "R", "то же по месячной ATR, до 126 дней"),
    "ma_D": ("Скользящая, дни", "R", "то же по дневной ATR, до 20 дней"),
    "season": ("Сезонность", "%", "вход в начале окна, выход при ходе 10% в нужную сторону или в конце окна"),
    "samurai": ("Самурай: продажа пута", "%", "продан по биду, держим до экспирации; % от залога (страйк × 100)"),
    "ratio": ("Пут-ратио под отчёт", "%", "−2 ближних / +4 дальних пута, выход в день ближней экспирации; дальние путы по биду, "
                                          "если бида нет — это «оценка снизу», в среднее не входит; % от залога"),
    "earn_sell": ("Отчёт: опционы дороже истории", "%", "продан стрэддл: заложенный ход минус фактический ход в день реакции, % от цены акции"),
    "earn_buy": ("Отчёт: опционы дешевле истории", "%", "куплен стрэддл: фактический ход минус заложенный, % от цены акции"),
    "hammer": ("Хаммер + бабочка", "%", "первая бабочка из списка, держим до экспирации; покупаем по аску, продаём по биду, "
                                       "плюс комиссии; % от уплаченной цены"),
    "smc": ("SMC: возврат к пробою, цель от 1,5R", "R", "лимит на зоне пробоя 4H, стоп — под пробойным баром, цель — прошлая вершина, срок от 35 дней"),
    "smc_low": ("SMC: цель ближе 1,5R", "R", "то же, но до прошлой вершины меньше 1,5R; в Telegram не приходит"),
    "smc_vol": ("SMC: откат на большом объёме", "R", "то же, но откат шёл на объёме от 0,8 пробойного бара; по правилам не вход"),
}


# ======================================================================== сбор идей
def _git(*a) -> str:
    return subprocess.run(["git", *a], cwd=BASE, capture_output=True, text=True).stdout


def snapshots(name: str, since: str) -> List[dict]:
    """Все сохранённые версии cache/<name>.json после since (по времени коммита), старые первыми."""
    out = []
    for ln in _git("log", "--reverse", "--format=%H %cI", f"--since={since}", "--", f"cache/{name}.json").splitlines():
        sha, when = ln.split(" ", 1)
        try:
            d = json.loads(_git("show", f"{sha}:cache/{name}.json"))
        except Exception:
            continue
        if isinstance(d, dict):
            d["_day"] = str(pd.Timestamp(when).tz_convert(ET).date())
            out.append(d)
    return out


class Book:
    def __init__(self, ideas: List[dict]):
        self.ideas = ideas
        self.by_id = {x["id"]: x for x in ideas}

    def busy(self, prefix: str, day: str) -> bool:
        """Идея по той же акции ещё шла в этот день — новую не заводим."""
        return any(x["id"].startswith(prefix) and x["day"] <= day <= (x.get("end") or x.get("till") or x["day"])
                   for x in self.ideas)

    def add(self, x: dict) -> None:
        if x["id"] not in self.by_id:
            x.setdefault("st", "open")
            self.ideas.append(x)
            self.by_id[x["id"]] = x


def collect_4h(b: Book, lines, oi_ok=lambda t: True) -> None:
    n: Dict[tuple, int] = {}
    for ln in lines:
        try:
            r = json.loads(ln)
        except Exception:
            continue
        t, ty = r.get("ticker"), r.get("type")
        if r.get("side") != "bull":
            continue
        if ty == "touched":
            k = (t, r["ob_time"], r["top"], r.get("kind"))
            n[k] = n.get(k, 0) + 1
            if n[k] > 1:
                continue
        day = r["bar_time"][:10]
        if day < START:
            continue
        x = dict(t=t, day=day, bar=r["bar_time"], px=r["close"])
        if ty in ("formed", "touched") and oi_ok(t):
            kind = "ob_new" if ty == "formed" else "ob_touch"
            b.add(dict(x, id=f"{kind}|{t}|{r['bar_time']}|{r['top']}", k=kind, edge=r["top"], stop=r["btm"]))
        elif ty == "wolfe" and r.get("epa") and r.get("stop"):
            b.add(dict(x, id=f"wolfe|{t}|{r['bar_time']}", k="wolfe", stop=r["stop"], tgt=r["epa"]))
        elif ty == "rsidiv":
            b.add(dict(x, id=f"rsidiv|{t}|{r['b_time']}", k="rsidiv", stop=r["b_low"]))


def _add_days(day: str, n: int) -> str:
    return str(date.fromisoformat(day) + timedelta(days=n))


def collect_ma(b: Book, d: dict) -> None:
    day = d.get("today") or d["_day"]
    if "touch200" in d:                               # с 26.12.2026 в Telegram идут только касания 200-й
        for r in d["touch200"]:
            res = r.get("side") == "res"
            k = ("ma_R200" if res else "ma_200") + r["tf"]
            if not r.get("new") or b.busy(f"{k}|{r['ticker']}|", day):
                continue
            x = (min if res else max)(r["hits"], key=lambda x: x["val"])         # до какой средней цена дошла первой
            b.add(dict(id=f"{k}|{r['ticker']}|{day}", k=k, t=r["ticker"], day=day, px=r["price"], ma=x["ma"],
                       stop=round(x["val"] + (1.5 if res else -1.5) * r["atr"], 4), up=x["up"], above=x["above"],
                       ob=any(o["side"] == ("bear" if res else "bull") for o in r.get("ob", [])),
                       till=_add_days(day, int(MA_DAYS["200" + r["tf"]] * 1.45) + 3)))
        return
    rows = [r for r in d.get("rows", []) if r.get("new") and r.get("zone") and r.get("atr")]
    for r in sorted(rows, key=lambda r: abs(r["dist_atr"])):         # по одной средней на акцию и таймфрейм
        k = "ma_" + r["tf"]
        if b.busy(f"{k}|{r['ticker']}|", day):
            continue
        b.add(dict(id=f"{k}|{r['ticker']}|{day}", k=k, t=r["ticker"], day=day, px=r["price"], ma=r["ma"],
                   stop=round(r["ma_val"] - 1.5 * r["atr"], 4), own=bool(r.get("own", True)),
                   till=_add_days(day, int(MA_DAYS[r["tf"]] * 1.45) + 3)))


def collect_season(b: Book, d: dict) -> None:
    day = d.get("today") or d["_day"]
    for r in d.get("rows", []):
        p = f"season|{r['ticker']}|{r['side']}|"
        if not r.get("start") or not r.get("end") or b.busy(p, max(day, r["start"])):
            continue
        b.add(dict(id=p + r["start"], k="season", t=r["ticker"], side=r["side"], day=max(day, r["start"]),
                   till=r["end"], px=r.get("price"), pxday=day))


def collect_samurai(b: Book, d: dict) -> None:
    day = d["_day"]
    for r in d.get("rows", []):
        p = r.get("best") or {}
        if not p.get("bid") or b.busy(f"samurai|{r['ticker']}|", day):
            continue
        b.add(dict(id=f"samurai|{r['ticker']}|{day}", k="samurai", t=r["ticker"], day=day, px=r["close"],
                   strike=p["strike"], till=p["exp"], prem=p["bid"]))


def collect_ratio(b: Book, d: dict) -> None:
    day = d.get("today") or d["_day"]
    for r in d.get("rows", []):
        c = (r.get("best") or [None])[0]
        if not c or not c.get("margin") or c.get("credit_cons") is None or b.busy(f"ratio|{r['ticker']}|", day):
            continue
        b.add(dict(id=f"ratio|{r['ticker']}|{day}", k="ratio", t=r["ticker"], day=day, px=r["price"], k1=c["k1"], k2=c["k2"],
                   till=c["e1"], e2=c["e2"], prem=c["credit_cons"], margin=c["margin"], earn=r.get("earn")))


def collect_earnings(b: Book, d: dict) -> None:
    """Берём последний замер до отчёта: он перезаписывается, пока отчёт не вышел."""
    day = d.get("today") or d["_day"]
    if not d.get("live", True):
        return
    for r in d.get("rows", []):
        ratio, imp = r.get("ratio"), r.get("implied")
        if not ratio or not imp or not r.get("react"):
            continue
        base = pd.Timestamp(r["react"]).date() - timedelta(days=1)
        while not nyse.is_open(base):
            base -= timedelta(days=1)
        if day > str(base):                                        # замер уже после последнего дня входа
            continue
        idx = f"earn|{r['ticker']}|{r['react']}"
        old = b.by_id.get(idx)
        k = "earn_sell" if ratio > 1.15 else "earn_buy" if ratio < 0.85 else None
        if old:
            b.ideas.remove(old)
            del b.by_id[idx]
        if k:
            b.add(dict(id=idx, k=k, t=r["ticker"], day=day, px=r["price"], imp=imp, base=str(base), till=r["react"]))


def fly_entry(f: dict) -> float:
    """Сколько реально стоит войти в бабочку: крылья по аску, середина по биду, плюс комиссия.
    Нет котировок — цена сканера и цент на контракт. Дороже ширины крыла бабочка стоить не может."""
    lo, mid, hi = (f.get("legs") or [{}] * 3)
    if lo.get("ask") and hi.get("ask") and mid.get("bid") is not None:
        p = lo["ask"] + hi["ask"] - 2 * mid["bid"]
    else:
        p = f["cost"] + 0.04
    return round(min(max(p, 0.01), f["km"] - f["kl"]) + OPT_FEE, 3)


def fly_result(x: dict, pay: float) -> tuple:
    """Итог бабочки, % от цены: (с издержками, без издержек). pay — выплата на экспирации."""
    buy = x.get("buy") or x["cost"] + OPT_EXIT
    net = (max(0.0, pay - OPT_EXIT) / buy - 1) * 100
    return round(net, 2), round(max(-100.0, (pay / x["cost"] - 1) * 100), 2)


def add_fly_costs(ideas: List[dict], snaps: List[dict]) -> int:
    """Бабочкам, записанным до учёта издержек, — цена входа из снимков сканера; итог закрытых пересчитывается."""
    old = {x["id"]: x for x in ideas if x["k"] == "hammer" and "buy" not in x}
    n = 0
    for d in snaps if old else []:
        for r in d.get("rows", []):
            x = old.get(f"hammer|{r['ticker']}|{r.get('day') or d['_day']}")
            f = x and next((f for f in r.get("flies", []) if f.get("exp") == x["till"] and f["kl"] == x["kl"]
                            and f["km"] == x["km"] and f["cost"] == x["cost"]), None)
            if not f or "buy" in x:
                continue
            x["buy"] = fly_entry(f)
            if x["st"] == "done":
                x["res"], x["res0"] = fly_result(x, (x["res"] / 100 + 1) * x["cost"])
            n += 1
    return n


def collect_hammer(b: Book, d: dict) -> None:
    for r in d.get("rows", []):
        f = next((x for x in r.get("flies", []) if x.get("ok") and x.get("cost", 0) > 0), None)
        day = r.get("day") or d["_day"]
        if f:
            b.add(dict(id=f"hammer|{r['ticker']}|{day}", k="hammer", t=r["ticker"], day=day, px=r["close"],
                       kl=f["kl"], km=f["km"], kh=f["kh"], cost=f["cost"], buy=fly_entry(f), till=f["exp"]))


def collect_live(b: Book, d: dict) -> None:
    """Первая проверка при открытом рынке (hammer_live.py): цена входа по живым котировкам вместо субботних."""
    for r in d.get("rows", []) if d.get("kind") == "live" else []:
        x = b.by_id.get(f"hammer|{r['ticker']}|{r['day']}")
        if not x or x.get("live") or x["st"] != "open":
            continue
        f = next((f for f in r["flies"] if f["exp"] == x["till"] and f["kl"] == x["kl"] and f["km"] == x["km"]), None)
        if f and f.get("now") and (f.get("mid") or 0) > 0.01:
            x.update(buy=round(min(f["now"], f["width"]) + OPT_FEE, 3), cost=f["mid"], live=1)


def collect_smc(b: Book, d: dict) -> None:
    """Входы SMC-сканера: записаны и посчитаны в smc.py (cache/smc.json), здесь только переносятся."""
    for r in d.get("entries", []):
        i = f"smc|{r['id']}"
        b.add(dict(id=i, k={"main": "smc", "low": "smc_low"}.get(r["kind"], "smc_vol"), t=r["t"], day=r["day"], px=r["e"],
                   e=r["e"], stop=r["stop"], tgt=r["t1"], ext=1))
        x = b.by_id[i]
        x.pop("now", None)
        x.update({k: r[k] for k in ("st", "res", "end", "now") if r.get(k) is not None})


# ======================================================================== итоги
def trade(o, h, l, c, i: int, hor: int, stop: float, tgt: Optional[float] = None, r: float = 2.0,
          edge: Optional[float] = None) -> dict:
    """Покупка после свечи i. edge — лимит (иначе вход по открытию). st: wait / open / done / nofill / void."""
    n = len(c)
    j0, e = i + 1, None
    if edge is None:
        if j0 >= n:
            return dict(st="wait")
        e = o[j0]
        if e - stop <= 0.002 * abs(e):
            return dict(st="void")
    else:
        for j in range(i + 1, min(n, i + 1 + hor)):
            if l[j] <= edge:
                j0, e = j, min(edge, o[j])
                break
        if e is None:
            return dict(st="nofill" if n > i + hor else "wait")
        if e - stop <= 0.002 * abs(e):
            return dict(st="nofill")
    risk = (edge or e) - stop
    tgt = e + r * risk if tgt is None else tgt
    if tgt <= e:
        return dict(st="void")
    x = None
    for j in range(j0, min(n, j0 + hor)):
        if l[j] <= stop:
            x = min(stop, o[j]) if j > j0 else stop
            break
        if h[j] >= tgt and (edge is None or j > j0):       # в свече лимитного входа максимум мог быть до входа
            x = max(tgt, o[j]) if j > j0 else tgt
            break
    if x is None:
        if n < j0 + hor:
            return dict(st="open", i0=j0, e=float(e), now=round(float((c[-1] - e) / risk), 2))
        j = j0 + hor - 1
        x = c[j]
    return dict(st="done", i0=j0, i1=j, e=float(e), x=float(x),
                res=round(float((x - e - COST * (abs(e) + abs(x))) / risk), 3))


def _arr(df):
    return [df[k].to_numpy(float) for k in ("open", "high", "low", "close")]


def _excess(df, spy, tr: dict) -> Optional[float]:
    """Ход сделки минус ход SPY за те же свечи, %."""
    if spy is None:
        return None
    a, z = df.index[tr["i0"]], df.index[tr["i1"]]
    if a not in spy.index or z not in spy.index:
        return None
    return round(((tr["x"] / tr["e"]) - spy.at[z, "close"] / spy.at[a, "open"]) * 100, 2)


def _split(px, ref) -> bool:
    """Цена в журнале не похожа на цену в истории — был сплит или пересчёт, идею не судим."""
    return px is not None and ref and abs(ref / px - 1) > 0.2


def settle_4h(x: dict, df: pd.DataFrame, spy) -> None:
    ts = pd.Timestamp(x["bar"])
    if ts not in df.index:
        x["st"] = "void" if len(df) and df.index[0] > ts else x["st"]
        return
    i = df.index.get_loc(ts)
    if _split(x["px"], df["close"].iloc[i]):
        x["st"] = "void"
        return
    tr = trade(*_arr(df), i, HOR4, x["stop"], x.get("tgt"), 2.0, x.get("edge") if x["k"] == "ob_new" else None)
    _apply(x, tr, df, spy)


def _apply(x: dict, tr: dict, df, spy) -> None:
    x["st"] = tr["st"]
    x.pop("now", None)
    if tr["st"] == "open":
        x["now"] = tr["now"]
    if tr["st"] == "done":
        x.update(res=tr["res"], end=str(df.index[tr["i1"]].date()), ex=_excess(df, spy, tr))


def _done(x: dict, res: float, end) -> None:
    x.pop("now", None)
    x.update(st="done", res=round(float(res), 2), end=str(end))


def settle_daily(x: dict, df: pd.DataFrame, spy, last_day: str, put_bid=None) -> None:
    """df — дневные свечи без поправки на дивиденды, индекс — даты без времени. last_day — последний закрытый день."""
    df = df[df.index <= pd.Timestamp(last_day)]
    ref = df[df.index <= pd.Timestamp(x.get("pxday") or x["day"])]
    if not len(ref):
        return
    if _split(x["px"], float(ref["close"].iloc[-1])):
        x["st"] = "void"
        return
    k = x["k"]
    if k.startswith("ma_"):
        if k.startswith("ma_R"):                      # шорт: зеркальные цены, сравнение со SPY не считаем
            o, h, l, c = _arr(df)
            _apply(x, trade(-o, -l, -h, -c, len(ref) - 1, MA_DAYS[k[3:]], -x["stop"]), df, None)
            return
        tr = trade(*_arr(df), len(ref) - 1, MA_DAYS[k[3:]], x["stop"])
        _apply(x, tr, df, spy)
        return
    if k == "season":
        sg = 1 if x["side"] == "bull" else -1
        w = df[(df.index > pd.Timestamp(x["pxday"])) & (df.index >= pd.Timestamp(x["day"])) & (df.index <= pd.Timestamp(x["till"]))]
        if not len(w):
            return
        e = float(w["open"].iloc[0])
        for ts, r in w.iterrows():
            best = (r["high"] if sg > 0 else r["low"]) / e - 1
            if sg * best >= 0.10:
                _done(x, 10 - 200 * COST, ts.date())
                return
        now = sg * (float(w["close"].iloc[-1]) / e - 1) * 100
        if last_day >= x["till"]:
            _done(x, now - 200 * COST, w.index[-1].date())
        else:
            x["now"] = round(now, 2)
        return
    if last_day < x["till"]:                                        # опционы: ждём экспирации / дня реакции
        return
    d = df[df.index <= pd.Timestamp(x["till"])]
    if (pd.Timestamp(x["till"]) - d.index[-1]).days > 5:
        x["st"] = "void"
        return
    s, end = float(d["close"].iloc[-1]), d.index[-1].date()
    if k == "samurai":
        _done(x, (x["prem"] - max(0.0, x["strike"] - s)) / x["strike"] * 100, end)
    elif k == "ratio":
        v2 = max(0.0, x["k2"] - s)
        bid = put_bid(x["t"], x["e2"], x["k2"]) if put_bid and last_day == str(end) else None
        x["mark"] = "bid" if bid is not None else "intrinsic"
        v2 = max(v2, bid or 0.0)
        _done(x, (x["prem"] - 2 * max(0.0, x["k1"] - s) + 4 * v2) * 100 / x["margin"] * 100, end)
        if bid is None:                                            # цены дальних путов на день выхода нет
            x["st"] = "est"
    elif k == "hammer":
        v = max(0.0, s - x["kl"]) - 2 * max(0.0, s - x["km"]) + max(0.0, s - x["kh"])
        net, x["res0"] = fly_result(x, v)
        _done(x, net, end)
    elif k in ("earn_sell", "earn_buy"):
        p = df[df.index <= pd.Timestamp(x["base"])]
        if not len(p) or d.index[-1] != pd.Timestamp(x["till"]):
            x["st"] = "void"
            return
        mv = abs(s / float(p["close"].iloc[-1]) - 1) * 100
        x["mv"] = round(mv, 2)
        _done(x, (x["imp"] - mv) if k == "earn_sell" else (mv - x["imp"]), end)


# ======================================================================== секторы
# названия Yahoo → GICS
YAHOO_SEC = {"Technology": "Information Technology", "Financial Services": "Financials", "Healthcare": "Health Care",
             "Consumer Cyclical": "Consumer Discretionary", "Consumer Defensive": "Consumer Staples",
             "Basic Materials": "Materials"}


def yahoo_sector(t: str) -> Optional[str]:
    import yfinance as yf
    try:
        i = yf.Ticker(t.replace(".", "-")).info
        return "ETF" if i.get("quoteType") == "ETF" else i.get("sector")
    except Exception as e:
        log.debug("сектор %s: %s", t, e)
        return None


def add_sectors(ideas: List[dict], gics: Dict[str, str], lookup=yahoo_sector) -> None:
    """Сектор (GICS) каждой идее в работе: S&P 500 — из справочника, остальные — Yahoo, один раз на тикер."""
    known = {x["t"].replace(".", "-"): x["sec"] for x in ideas if x.get("sec")}
    known.update({t.replace(".", "-"): s for t, s in gics.items()})
    left, tried = SEC_LOOKUPS, set()
    for x in sorted((x for x in ideas if x["st"] in ("open", "wait") and not x.get("sec")), key=lambda x: x["k"] != "hammer"):
        t = x["t"].replace(".", "-")
        if t not in known and t not in tried and left > 0:
            left -= 1
            tried.add(t)
            s = lookup(t)
            if s:
                known[t] = YAHOO_SEC.get(s, s)
        if known.get(t):
            x["sec"] = known[t]


def crowd(xs: List[dict]) -> Optional[dict]:
    """Скопление: заметная часть идей в работе — из одного сектора (один и тот же риск). Считаем разные акции."""
    act = {x["t"]: x.get("sec") for x in xs if x["st"] in ("open", "wait")}
    cnt: Dict[str, int] = {}
    for s in act.values():
        if s and s != "ETF":
            cnt[s] = cnt.get(s, 0) + 1
    if not cnt:
        return None
    s = max(cnt, key=cnt.get)
    if cnt[s] < SEC_MIN or cnt[s] < SEC_SHARE * len(act):
        return None
    import market
    ru = {g: name for name, g in market.SECTORS.values()}
    return dict(sec=s, name=ru.get(s, s), n=cnt[s], of=len(act))


# ======================================================================== сводка
def stats(ideas: List[dict]) -> List[dict]:
    out = []
    for k, (name, unit, rule) in RULES.items():
        xs = [x for x in ideas if x["k"] == k]
        if not xs:
            continue
        d = [x for x in xs if x["st"] == "done"]
        s = dict(k=k, name=name, unit=unit, rule=rule, n=len(d), open=sum(x["st"] in ("open", "wait") for x in xs),
                 nofill=sum(x["st"] == "nofill" for x in xs), verdict="мало данных", lean=0)
        c = crowd(xs)
        if c:
            s["crowd"] = c
        if d:
            r = np.array([x["res"] for x in d], float)
            ex = [x["ex"] for x in d if x.get("ex") is not None]
            s.update(win=round(float((r > 0).mean() * 100), 1), avg=round(float(r.mean()), 3), med=round(float(np.median(r)), 3),
                     ex=round(float(np.mean(ex)), 2) if ex else None, worst=round(float(r.min()), 2))
            g: Dict[str, list] = {}
            for x in d:                                      # идеи одной недели зависимы — считаем разброс по неделям
                g.setdefault("%d-%02d" % date.fromisoformat(x["day"]).isocalendar()[:2], []).append(x["res"])
            s["weeks"] = len(g)
            r0 = [x["res0"] for x in d if x.get("res0") is not None]
            if r0:
                s["avg0"] = round(float(np.mean(r0)), 3)          # до издержек, для сравнения
            if len(d) >= MIN_N and len(g) >= MIN_WEEKS:
                a = np.array([[sum(v), len(v)] for v in g.values()], float)
                i = np.random.default_rng(0).integers(0, len(a), (4000, len(a)))
                lo, hi = np.percentile(a[i, 0].sum(1) / a[i, 1].sum(1), [2.5, 97.5])
                s.update(lo=round(float(lo), 3), hi=round(float(hi), 3))
                s["verdict"], s["lean"] = (("пока в плюсе", 1) if lo > 0 else ("пока в минусе", -1) if hi < 0
                                           else ("не доказано", 0))
        out.append(s)
    return out


def _s(v, unit) -> str:
    return "—" if v is None else f"{v:+.2f}{unit}".replace(".", ",")


def _crowd(s: dict) -> str:
    c = s.get("crowd")
    return f"\n   ⚠️ {c['n']} из {c['of']} акций в работе — один сектор: {html.escape(c['name'])}" if c else ""


def build_message(res: dict) -> str:
    icon = {1: "🟢", -1: "🔴", 0: "⚪"}
    week = str(date.fromisoformat(res["last_day"]) - timedelta(days=7))
    lines = ["📒 <b>Журнал идей — чем они закончились</b>",
             f"<i>С {START[8:10]}.{START[5:7]}.{START[:4]} по {res['last_day'][8:10]}.{res['last_day'][5:7]}. R — доля риска на сделку, "
             "% — от залога, цены акции или уплаченной премии (правила — на сайте).</i>", ""]
    for s in res["stats"]:
        if not s["n"]:
            lines.append(f"⚪ {s['name']}: итогов ещё нет, в работе {s['open']}" + _crowd(s))
            continue
        fresh = [x["res"] for x in res["ideas"] if x["k"] == s["k"] and x["st"] == "done" and x["end"] > week]
        lines.append(f"{icon[s['lean']]} <b>{html.escape(s['name'])}</b>: {_s(s['avg'], s['unit'])} в среднем · {s['n']} итогов · "
                     f"в плюсе {s['win']:.0f}%\n   {s['verdict']}"
                     + (f" · за неделю {_s(float(np.mean(fresh)), s['unit'])} ({len(fresh)})" if fresh else "")
                     + (f" · в работе {s['open']}" if s["open"] else "")
                     + (f"\n   без издержек было бы {_s(s['avg0'], s['unit'])}" if s.get("avg0") is not None else "") + _crowd(s))
    lines += ["", "<i>🟢 / 🔴 — плюс или минус статистически заметен, ⚪ — случайность не исключена. Все идеи — вкладка «Журнал» на сайте. "
              "Отключить — /journal. Не инвестиционная рекомендация.</i>"]
    return "\n".join(lines)


# ======================================================================== цены
def fetch_daily(tickers: List[str], start: str, adjust: bool = False) -> Dict[str, pd.DataFrame]:
    """Дневные свечи Yahoo. adjust — прошлые цены с поправкой на дивиденды."""
    import yfinance as yf
    out: Dict[str, pd.DataFrame] = {}
    for part in [tickers[i:i + 100] for i in range(0, len(tickers), 100)]:
        for left in range(2):
            todo = [t for t in part if t not in out]
            if not todo:
                break
            try:
                raw = yf.download(todo, start=start, interval="1d", group_by="ticker", auto_adjust=adjust,
                                  threads=True, progress=False)
            except Exception as e:
                log.warning("цены %s…: %s", todo[:3], e)
                continue
            for t in todo:
                try:
                    d = raw[t] if isinstance(raw.columns, pd.MultiIndex) else raw
                    d = d.rename(columns=str.lower)[["open", "high", "low", "close"]].dropna()
                except KeyError:
                    continue
                if len(d):
                    d.index = pd.DatetimeIndex(d.index).tz_localize(None).normalize()
                    out[t] = d
    return out


def yahoo_put_bid(t: str, exp: str, strike: float) -> Optional[float]:
    import yfinance as yf
    try:
        p = yf.Ticker(t.replace(".", "-")).option_chain(exp).puts
        p = p[np.isclose(p["strike"], strike)]
        v = float(p["bid"].iloc[0])
        return v if v > 0 else None
    except Exception as e:
        log.debug("пут %s %s %s: %s", t, exp, strike, e)
        return None


def last_closed_day(now: pd.Timestamp) -> str:
    d = now.date()
    close = (13, 20) if nyse.is_half(d) else (16, 20)
    if not nyse.is_open(d) or (now.hour, now.minute) < close:
        d -= timedelta(days=1)
        while not nyse.is_open(d):
            d -= timedelta(days=1)
    return str(d)


def load() -> dict:
    try:
        return json.loads(OUT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def collect(b: Book, since: str) -> None:
    import bot
    import options
    oi, s = options.load(), bot.settings()
    try:
        lines = bot.HISTORY_FILE.read_text(encoding="utf-8").splitlines()
    except Exception:
        lines = []
    collect_4h(b, lines, lambda t: options.passes(oi, t, s["oi_min"]))
    for name, fn in (("ma200", collect_ma), ("seasonal", collect_season), ("samurai", collect_samurai),
                     ("ratio", collect_ratio), ("earnings", collect_earnings), ("hammer", collect_hammer), ("hammer_live", collect_live)):
        for d in snapshots(name, since):
            try:
                fn(b, d)
            except Exception as e:
                log.warning("%s %s: %s", name, d.get("_day"), e)


def main():
    import bot
    import data
    import tg
    bot.load_env(BASE / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[logging.StreamHandler(sys.stdout)])
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    ap = argparse.ArgumentParser()
    ap.add_argument("--weekly", action="store_true", help="разослать сводку, если на этой неделе её ещё не было")
    a = ap.parse_args()
    now = pd.Timestamp.now(tz=ET)
    prev = load()
    b = Book(prev.get("ideas", []))
    # с запасом 3 дня: коммиты могли появиться, пока шёл прошлый прогон; повторы отсекаются по id
    since = _add_days(prev["last_day"], -3) if prev.get("last_day") else START
    collect(b, since)
    if any(x["k"] == "hammer" and "buy" not in x for x in b.ideas):
        log.info("издержки бабочек дописаны: %d", add_fly_costs(b.ideas, snapshots("hammer", START)))
    try:
        collect_smc(b, json.loads((BASE / "cache" / "smc.json").read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    last_day = last_closed_day(now)
    for x in b.ideas:
        if x["k"] == "ratio" and x["st"] == "done" and x.get("mark") == "intrinsic":
            x["st"] = "est"
    act = [x for x in b.ideas if x["st"] in ("open", "wait") and not x.get("ext")]
    log.info("идей %d, в работе %d", len(b.ideas), len(act))

    t4 = sorted({x["t"] for x in act if "bar" in x})
    bars = data.update_bars(t4 + ["SPY"]) if t4 else {}
    td = sorted({x["t"] for x in act if "bar" not in x})
    first = min([x.get("pxday") or x["day"] for x in act if "bar" not in x], default=last_day)
    daily = fetch_daily([t.replace(".", "-") for t in td] + ["SPY"], _add_days(first, -10)) if td else {}
    miss = 0
    for x in act:
        try:
            if "bar" in x:
                df = bars.get(x["t"])
                if df is not None:
                    settle_4h(x, df, bars.get("SPY"))
            else:
                df = daily.get(x["t"].replace(".", "-"))
                if df is not None:
                    settle_daily(x, df, daily.get("SPY"), last_day, yahoo_put_bid)
            miss += df is None
        except Exception as e:
            log.warning("%s: %s", x["id"], e)
    if act and miss > 0.5 * len(act):
        raise RuntimeError(f"нет цен по {miss} из {len(act)} идей — журнал не сохраняю")
    try:
        gics = {r["ticker"]: r["sector"] for r in json.loads((BASE / "cache" / "universe_sp500_gics.json").read_text(encoding="utf-8"))}
    except Exception:
        gics = {}
    add_sectors(b.ideas, gics)
    b.ideas.sort(key=lambda x: (x["day"], x["id"]))
    res = dict(updated=now.isoformat(timespec="seconds"), last_day=last_day, start=START, sent=prev.get("sent"),
               stats=stats(b.ideas), ideas=b.ideas[-KEEP:])
    for s in res["stats"]:
        log.info("%s: %s", s["name"], {k: s.get(k) for k in ("n", "open", "nofill", "win", "avg", "lo", "hi", "ex", "verdict")})
    wk = "%d-%02d" % date.fromisoformat(last_day).isocalendar()[:2]
    token = os.environ.get("TELEGRAM_TOKEN", "")
    if a.weekly and token and prev.get("sent") != wk:
        k = tg.broadcast_one(token, tg.load(), build_message(res), key="journal")
        res["sent"] = wk
        log.info("сводка разослана: %d", k)
    OUT_FILE.write_text(json.dumps(res, ensure_ascii=False, separators=(",", ":"), allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    main()
