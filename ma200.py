"""
«Своя» скользящая: у каждой акции ищем среднюю, от которой цена исторически отскакивает,
и показываем, насколько цена сейчас к ней близко (в ATR и %).

Перебор: EMA и SMA 100 / 150 / 200 на неделях (W) и днях (D), EMA и SMA 20 / 40 на месяцах (M).

Касание (по истории):
  • цена подходит сверху — предыдущие APPROACH свечей закрывались выше средней;
  • средняя растёт (MA сейчас выше, чем SLOPE свечей назад);
  • минимум свечи дошёл до средней: Low ≤ MA + 0,25 ATR.
  Следующее касание считается только после того, как цена снова ушла от средней дальше 1,5 ATR.
Отскок — после касания за HOLD свечей цена поднялась на 2 ATR от минимума свечи касания
  раньше, чем закрылась ниже MA − 1 ATR. Иначе — пробой (не отскок).
«Своя» средняя — с лучшей долей отскоков (сглаженно: (отскоки+1)/(касания+2)), при минимуме касаний
  MIN_TOUCH и доле отскоков ≥ MIN_WIN.

Сигнал — цена (закрытие) сейчас не дальше 1,5 ATR над своей средней (или под ней не глубже 1 ATR).
ATR(14) — как в TradingView (RMA), считается на том же таймфрейме. Неделя — пятничные недели из дневок,
текущая незакрытая неделя участвует только в расчёте расстояния «сейчас».

Отбор: все акции США (цена ≥ $5, оборот ≥ $5 млн в день) + крупные ETF, OI опционов ≥ 1000.

Запуск (по будням после закрытия, .github/workflows/ma200.yml):
  python ma200.py                    — полный прогон, Telegram (только новые подходы), cache/ma200.json
  python ma200.py --no-tg            — без Telegram
  python ma200.py --tickers CAT,FTNT,ABBV --no-tg --out cache/ma200_test.json
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import sys
from dataclasses import dataclass, asdict
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent
OUT_FILE = BASE / "cache" / "ma200.json"
SENT_FILE = BASE / "cache" / "ma200_sent.json"
ET = "America/New_York"
WEEK_ALL = "_week_all"
TFS = ("W", "D", "M")
MAS = [(k, n) for n in (100, 150, 200) for k in ("EMA", "SMA")]
MAS_TF = {"W": MAS, "D": MAS, "M": [(k, n) for n in (20, 40) for k in ("EMA", "SMA")]}
MIN_BARS = {"W": 260, "D": 260, "M": 100}
ETFS = ["SPY", "QQQ", "IWM", "DIA", "RSP", "SMH", "SOXX", "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "XLP",
        "XLU", "XLB", "XLRE", "XLC", "XBI", "IBB", "KRE", "XHB", "ITB", "GLD", "SLV", "GDX", "TLT", "EEM",
        "EFA", "FXI", "KWEB", "ARKK", "IGV", "XOP", "XME", "TAN", "URA", "IYR", "VNQ", "MDY"]
FUND_RE = r"\bFunds?\b|Municipal|\bMuni\b|Closed[- ]End|Income Trust|Opportunit(?:y|ies) Trust|Investment Trust"
log = logging.getLogger("ob_bot.ma200")


def _env(name, default, cast=float):
    v = os.environ.get(name)
    return default if v in (None, "") else cast(v)


@dataclass
class Params:
    atr_len: int = 14
    touch_atr: float = 0.25    # касание: Low ≤ MA + 0,25 ATR
    rearm_atr: float = 1.5     # новое касание — после ухода от средней дальше 1,5 ATR
    bounce_atr: float = 2.0    # отскок: рост на 2 ATR от минимума свечи касания
    break_atr: float = 1.0     # пробой: закрытие ниже MA − 1 ATR
    zone_atr: float = 1.5      # сигнал: цена не дальше 1,5 ATR над средней
    below_atr: float = 1.0     # … или под ней не глубже 1 ATR
    rearm_sent: float = 3.0    # повторный сигнал в Telegram — после ухода дальше 3 ATR
    min_touch_w: int = 4
    min_touch_d: int = 5
    min_touch_m: int = 4
    debug: int = 0            # 1 — вернуть и отвергнутые (для проверки тикеров)
    min_win: float = 0.6       # «своя» средняя: доля отскоков (на неделях — только справка, см. evaluate)
    min_above: float = 0.7    # сейчас: доля закрытий над средней за последние 26 недель / 60 дней
    years: int = 21
    min_price: float = 5.0
    min_dvol: float = 5e6
    oi_min: int = 1000
    top: int = 40

    @classmethod
    def from_env(cls) -> "Params":
        p = cls()
        for k, v in asdict(p).items():
            setattr(p, k, _env("MA200_" + k.upper(), v, type(v)))
        return p


# свечей на таймфрейм: подход сверху, наклон средней, сколько ждать отскока
TFP = {"W": dict(approach=4, slope=8, hold=13, recent=26), "D": dict(approach=10, slope=20, hold=40, recent=60),
       "M": dict(approach=2, slope=4, hold=6, recent=12)}


# ======================================================================== индикаторы
def rma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    out[n - 1] = np.mean(x[:n])
    for i in range(n, len(x)):
        out[i] = (out[i - 1] * (n - 1) + x[i]) / n
    return out


def atr(h, l, c, n: int) -> np.ndarray:
    tr = np.empty(len(h))
    if len(h):
        tr[0] = h[0] - l[0]
        pc = c[:-1]
        tr[1:] = np.maximum(h[1:] - l[1:], np.maximum(np.abs(h[1:] - pc), np.abs(l[1:] - pc)))
    return rma(tr, n)


def moving(c: pd.Series, kind: str, n: int) -> np.ndarray:
    if kind == "EMA":
        m = c.ewm(span=n, adjust=False).mean().to_numpy().copy()
        m[:n - 1] = np.nan
        return m
    return c.rolling(n).mean().to_numpy().copy()


def touches(df: pd.DataFrame, ma: np.ndarray, at: np.ndarray, P: Params, tf: str, closed: int) -> List[dict]:
    """Касания средней сверху и их исход. closed — сколько свечей закрыто (последняя может быть незакрытой)."""
    T = TFP[tf]
    h, l, c = (df[k].to_numpy(float) for k in ("high", "low", "close"))
    n = len(c)
    ap, sl = T["approach"], T["slope"]
    with np.errstate(invalid="ignore"):
        above = np.nan_to_num(c > ma).astype(np.int64)
        far = np.nan_to_num(c > ma + P.rearm_atr * at).astype(np.int64)
        near = l <= ma + P.touch_atr * at
        rising = np.zeros(n, bool)
        rising[sl:] = ma[sl:] > ma[:-sl]
    ca = np.concatenate([[0], np.cumsum(above)])
    cf = np.concatenate([[0], np.cumsum(far)])
    idx = np.arange(n)
    came = np.zeros(n, bool)
    came[ap:] = (ca[idx[ap:]] - ca[idx[ap:] - ap]) == ap          # предыдущие ap свечей закрылись выше MA
    cand = np.nonzero(near & came & rising & (at > 0))[0]
    cand = cand[cand < closed]
    out = []
    last = -1
    for i in cand:
        if last >= 0 and cf[i] - cf[last + 1] == 0:                  # после прошлого касания не уходила далеко
            continue
        last = i
        m, a = ma[i], at[i]
        end = min(closed, i + T["hold"] + 1)
        res, bars = None, None
        for j in range(i, end):
            if j > i and c[j] < ma[j] - P.break_atr * at[j]:
                res = False
                break
            if h[j] >= l[i] + P.bounce_atr * a:
                res, bars = True, int(j - i)
                break
        if res is None and i + T["hold"] < closed:
            res = False
        out.append(dict(i=int(i), date=str(df.index[i].date()), ok=res, bars=bars,
                        depth=round(float((m - l[i]) / a), 2),
                        rise=round(float(h[i:end].max() / l[i] - 1) * 100, 1)))
    # Пробои, которые не попали в касания (гэп вниз, медленное сползание, повторный тест без ухода вверх):
    # закрытие ниже MA − 1 ATR, хотя недавно (2·APPROACH свечей) цена закрывалась выше средней.
    with np.errstate(invalid="ignore"):
        brk = c < ma - P.break_atr * at
    covered = [(t["i"], t["i"] + T["hold"]) for t in out if t["ok"] is False]
    for j in np.nonzero(brk)[0]:
        if j >= closed or j < 2 * ap or brk[j - 1] or np.isnan(ma[j]):
            continue
        if ca[j] - ca[j - 2 * ap] == 0:                                # выше средней давно не была
            continue
        if any(a0 <= j <= b0 for a0, b0 in covered):
            continue
        out.append(dict(i=int(j), date=str(df.index[j].date()), ok=False, bars=None, brk=True,
                        depth=round(float((ma[j] - l[j]) / at[j]), 2), rise=0.0))
    out.sort(key=lambda t: t["i"])
    return out


def evaluate(df: pd.DataFrame, P: Params, tf: str, closed: Optional[int] = None) -> List[dict]:
    """Средние, которые акция «уважает» на таймфрейме: для каждой длины — лучшая из EMA/SMA,
    если отскоков ≥ MIN_WIN при ≥ MIN_TOUCH касаниях и закономерность действует сейчас.
    Самая сильная помечена best=True. В режиме проверки тикеров (P.debug) — и отвергнутые."""
    closed = len(df) if closed is None else closed
    if closed < MIN_BARS[tf]:
        return []
    h, l, c = (df[k].to_numpy(float) for k in ("high", "low", "close"))
    at = atr(h, l, c, P.atr_len)
    a, cl = at[-1], c[-1]
    if np.isnan(a) or a <= 0:
        return []
    min_touch = {"W": P.min_touch_w, "D": P.min_touch_d, "M": P.min_touch_m}[tf]
    by_len: Dict[int, dict] = {}
    cands = []
    for kind, n in MAS_TF[tf]:
        ma = moving(df["close"], kind, n)
        ts = touches(df, ma, at, P, tf, closed)
        done = [t for t in ts if t["ok"] is not None]
        wins = sum(t["ok"] for t in done)
        cands.append(f"{kind}{n} {wins}/{len(done)}")
        if len(done) < min_touch:
            continue
        win = wins / len(done)
        score = (wins + 1) / (len(done) + 2)
        cur = by_len.get(n)
        if cur is None or score > cur["score"] or (score == cur["score"] and len(done) > cur["n"]):
            by_len[n] = dict(kind=kind, len=n, ma=ma, touches=ts, n=len(done), wins=wins, win=win, score=score)
    out, rej = [], []
    L, S = TFP[tf]["recent"], TFP[tf]["slope"]
    for n, b in sorted(by_len.items()):
        m = b["ma"]
        # Проверка на истории: на неделях доля прошлых отскоков результат не улучшает,
        # поэтому там показываем все откаты к растущей средней, а долю — справкой (own).
        own = b["win"] >= P.min_win
        if not own and tf != "W":
            rej.append(f"{b['kind']}{n}: отскоков {b['win']:.0%}")
            continue
        with np.errstate(invalid="ignore"):
            above_share = float(np.mean(c[-L:] > m[-L:]))
        rising_now = bool(m[-1] > m[-1 - S])
        if np.isnan(m[-1]) or not rising_now or above_share < P.min_above:
            rej.append(f"{b['kind']}{n}: не действует сейчас (растёт={rising_now}, над ней {above_share:.0%})")
            continue
        done = [t for t in b["touches"] if t["ok"] is not None]
        ok = [t for t in done if t["ok"]]
        out.append(dict(ma=f"{b['kind']} {n}", ma_val=round(float(m[-1]), 4), price=round(float(cl), 4),
                        atr=round(float(a), 4), atr_pct=round(float(a / cl * 100), 2),
                        dist_atr=round(float((cl - m[-1]) / a), 2), dist_pct=round(float((cl / m[-1] - 1) * 100), 2),
                        low_atr=round(float((l[-1] - m[-1]) / a), 2),
                        slope=round(float((m[-1] / m[-1 - S] - 1) * 100), 2),
                        n=b["n"], wins=b["wins"], win=round(b["win"], 3), score=round(b["score"], 3),
                        rise_avg=round(float(np.mean([t["rise"] for t in ok])), 1) if ok else None,
                        bars_avg=round(float(np.mean([t["bars"] for t in ok])), 1) if ok else None,
                        depth_med=round(float(np.median([t["depth"] for t in done])), 2),
                        last=[[t["date"], t["ok"], t["rise"]] for t in b["touches"][-6:]],
                        above=round(above_share, 2), own=own, others=cands, bar=str(df.index[-1].date()), best=False))
    if out:
        mine = [r for r in out if r["own"]]
        if mine:
            max(mine, key=lambda r: (r["score"], r["n"]))["best"] = True
    elif P.debug:
        return [dict(rejected="; ".join(rej) or "мало касаний", others=cands)]
    return out


# ======================================================================== свечи
OHLCV = dict(open="first", high="max", low="min", close="last", volume="sum")


def _left(bucket_end: date, now: pd.Timestamp) -> bool:
    today = now.date()
    if bucket_end < today:
        return False
    if today.weekday() < 5 and (now.hour, now.minute) < (16, 15):
        return True
    d = today + timedelta(days=1)
    while d <= bucket_end:
        if d.weekday() < 5:
            return True
        d += timedelta(days=1)
    return False


def weekly(df: pd.DataFrame, now: pd.Timestamp):
    """Недели (пт) и число закрытых недель."""
    w = df.resample("W-FRI").agg(OHLCV).dropna(subset=["open", "close"])
    closed = len(w) - (1 if len(w) and _left(w.index[-1].date(), now) else 0)
    return w, closed


def monthly(df: pd.DataFrame, now: pd.Timestamp):
    m = df.resample("MS").agg(OHLCV).dropna(subset=["open", "close"])
    closed = len(m)
    if len(m) and _left((m.index[-1] + pd.offsets.MonthEnd(0)).date(), now):
        closed -= 1
    return m, closed


def daily(df: pd.DataFrame, now: pd.Timestamp):
    closed = len(df) - (1 if len(df) and _left(df.index[-1].date(), now) else 0)
    return df, closed


def ob_list(df: pd.DataFrame, k: int = 6) -> List[dict]:
    """Действующие ордер-блоки Smart Money Concepts (internal и swing) на этом же таймфрейме, ближние к цене."""
    try:
        from order_blocks import detect
        _, bulls, bears = detect(df, 5, "Wick", 5)
    except Exception as e:
        log.debug("OB: %s", e)
        return []
    px = float(df["close"].iloc[-1])
    out = []
    for o in bulls + bears:
        edge = o.top if o.side == "bull" else o.btm
        inside = o.btm <= px <= o.top
        out.append(dict(side=o.side, kind=o.kind, top=round(float(o.top), 4), btm=round(float(o.btm), 4),
                        t=str(o.ob_time.date()), dist=0.0 if inside else round((edge / px - 1) * 100, 2)))
    out.sort(key=lambda x: abs(x["dist"]))
    return out[:k]


# ======================================================================== касание 200-й (рассылка в Telegram)
T200 = ("SMA", "EMA")
T200_KEY = "_t200"
T200_FAR = {"W": 1.30, "D": 1.06}      # предварительный отбор с запасом: кэш свечей может чуть отличаться от свежих цен


def near200(df: pd.DataFrame, tf: str) -> bool:
    """Грубый отсев: может ли свеча касаться 200-й (с запасом)."""
    if len(df) < 202:
        return False
    for kind in T200:
        m = moving(df["close"], kind, 200)
        up = m[-1] * T200_FAR[tf]
        if df["low"].iloc[-1] <= up and df["close"].iloc[-2] > m[-2] * 0.99:                     # поддержка
            return True
        if df["high"].iloc[-1] >= m[-1] * 0.99 and df["close"].iloc[-2] < m[-2] * T200_FAR[tf]:   # сопротивление
            return True
    return False


def touch200(df: pd.DataFrame, P: Params, tf: str, side: str = "sup") -> Optional[dict]:
    """Последняя свеча дошла до SMA 200 и/или EMA 200. side="sup" — сверху, средняя как поддержка: Low ≤ MA,
    прошлая закрылась выше MA; side="res" — снизу, как сопротивление (зеркально: High ≥ MA, прошлая ниже).
    Где закрылась сама — не важно. Касание новое, если после прошлого касания цена закрывалась
    дальше 1,5 ATR от MA (на своей стороне): иначе топтание у средней давало бы сигнал каждый день."""
    n = len(df)
    if n < 202:
        return None
    h, l, c = (df[k].to_numpy(float) for k in ("high", "low", "close"))
    at = atr(h, l, c, P.atr_len)
    if not at[-1] > 0:
        return None
    sg = 1 if side == "sup" else -1
    tip = l if side == "sup" else h                 # край свечи, обращённый к средней
    hit, both = [], []
    s = TFP[tf]["slope"]
    for kind in T200:
        m = moving(df["close"], kind, 200)
        x = dict(ma=f"{kind} 200", val=round(float(m[-1]), 4), above=bool(c[-1] >= m[-1]),
                 dist=round(float(c[-1] / m[-1] - 1) * 100, 2), up=bool(n > 200 + s and m[-1] > m[-1 - s]))
        both.append(x)
        if not (sg * (tip[-1] - m[-1]) <= 0 and sg * (c[-2] - m[-2]) > 0):
            continue
        fresh = True
        for j in range(n - 2, 198, -1):
            if sg * (tip[j] - m[j]) <= 0:
                fresh = False
                break
            if sg * (c[j] - m[j]) > P.rearm_atr * at[j]:
                break
        if fresh:
            hit.append(x)
    if not hit:
        return None
    return dict(tf=tf, side=side, bar=str(df.index[-1].date()), price=round(float(c[-1]), 4), low=round(float(l[-1]), 4),
                atr=round(float(at[-1]), 4), hits=hit, mas=both)


def key200(r: dict) -> str:
    return f"{T200_KEY}|{r['ticker']}|{r['tf']}|{r['bar']}" + ("|res" if side_of(r) == "res" else "")


def find200(cand: List[str], P: Params, now: pd.Timestamp) -> List[dict]:
    """Точная проверка кандидатов на свежих ценах с поправкой на дивиденды — как на графике приложения Denis
    (moomoo). На графике TradingView без «Adj» средние у дивидендных акций чуть выше."""
    import journal
    px = journal.fetch_daily([t.replace(".", "-") for t in cand], f"{now.year - P.years}-01-01", adjust=True) if cand else {}
    if len(px) < 0.7 * len(cand):
        raise RuntimeError(f"цены для касаний 200-й: только {len(px)} из {len(cand)}")
    out = []
    for t in cand:
        d = px.get(t.replace(".", "-"))
        if d is None:
            continue
        d = d[(d["open"] > 0) & (d["low"] > 0)].assign(volume=0.0)
        if len(cand) <= 10 and len(d) >= 200:       # проверка отдельных тикеров: сверить цифры с графиком
            log.info("%s: закрытие %.2f, SMA 200 %.2f, EMA 200 %.2f", t, d["close"].iloc[-1],
                     *(moving(d["close"], k, 200)[-1] for k in T200))
        for tf, f in (("W", weekly(d, now)[0]), ("D", d)):
            for side in ("sup", "res"):
                r = touch200(f, P, tf, side)
                if r:
                    out.append(dict(r, ticker=t, etf=t in ETFS, ob=ob_at_touch(d, r)))
    log.info("касания 200-й: кандидатов %d, цены по %d, касаний %d, с ордер-блоком в ту же сторону %d", len(cand), len(px), len(out),
             sum(aligned(r) for r in out))
    return out


def side_of(r: dict) -> str:
    return r.get("side", "sup")


def ob_at_touch(d: pd.DataFrame, r: dict) -> List[dict]:
    """Дневные ордер-блоки (Smart Money Concepts, те же, что видны на графике), в которых сейчас акция:
    последняя дневная свеча зашла в зону или сама 200-я проходит через зону. Не больше одного на сторону."""
    h, l = float(d["high"].iloc[-1]), float(d["low"].iloc[-1])
    vals = [x["val"] for x in r["hits"]]
    got = [o for o in ob_list(d.iloc[-2500:], 100)
           if (l <= o["top"] and h >= o["btm"]) or any(o["btm"] <= v <= o["top"] for v in vals)]
    got.sort(key=lambda o: (o["kind"] != "swing", abs(o["dist"])))
    out = []
    for o in got:
        if o["side"] not in {x["side"] for x in out}:
            out.append({k: o[k] for k in ("side", "kind", "top", "btm", "t")})
    return out


def aligned(r: dict) -> bool:
    """Ордер-блок работает в ту же сторону: бычий у поддержки, медвежий у сопротивления."""
    want = "bull" if side_of(r) == "sup" else "bear"
    return any(o["side"] == want for o in r.get("ob", []))


def result_text(r: dict) -> str:
    """Что произошло, словами: «пришла сверху на EMA 200, закрылась выше» и строкой ниже — обе средние:
    SMA и EMA часто расходятся, и без второй непонятно, почему на своём графике касания не видно."""
    num = lambda x: f"{x['val']:.2f}{'↗' if x['up'] else '↘'}"
    both = r.get("mas") or []                       # в старых сохранённых касаниях второй средней нет
    ma = lambda x: x["ma"] if both else f"{x['ma']} ({num(x)})"
    end = lambda x: f"закрылась <b>{'выше' if x['above'] else 'ниже'}</b>"
    hs = r["hits"]
    came = "сверху" if side_of(r) == "sup" else "снизу"
    if len({x["above"] for x in hs}) == 1:
        t = f"пришла {came} на {' и '.join(ma(x) for x in hs)}, {end(hs[0])}"
    else:
        t = f"пришла {came}: " + "; ".join(f"{ma(x)} — {end(x)}" for x in hs)
    if both:
        t += "\n   " + " · ".join(f"{x['ma']}: {num(x)} (цена {'выше' if x['above'] else 'ниже'} на {abs(x['dist']):.1f}%)" for x in both)
    for o in r.get("ob", []):
        t += (f"\n   + {'🟩 бычий' if o['side'] == 'bull' else '🟥 медвежий'} ордер-блок (дни) "
              f"{o['btm']:.2f}–{o['top']:.2f}" + (", swing" if o["kind"] == "swing" else ""))
    return t


def build_message200(rows: List[dict], top: int = 40) -> str:
    lines = ["📍 <b>Касание 200-й средней</b>",
             "<i>SMA/EMA 200, дни и недели, цены с поправкой на дивиденды. 🔥 — у цены ещё и дневной ордер-блок в ту же сторону (бычий у поддержки, "
             "медвежий у сопротивления), такие идут первыми. ⭐ — касание на обоих графиках. ↗ / ↘ — куда идёт средняя.</i>"]
    for side, title in (("sup", "🟢 ПОДДЕРЖКА — цена пришла сверху"), ("res", "🔴 СОПРОТИВЛЕНИЕ — цена пришла снизу")):
        part = [r for r in rows if side_of(r) == side]
        if not part:
            continue
        lines += ["", f"<b>{title}</b>"]
        both = {r["ticker"] for r in part if r["tf"] == "W"} & {r["ticker"] for r in part if r["tf"] == "D"}
        for tf in ("W", "D"):
            rs = sorted([r for r in part if r["tf"] == tf], key=lambda r: (
                not aligned(r), r["ticker"] not in both, r["hits"][0]["above"] != (side == "sup"),
                r["hits"][0]["up"] != (side == "sup"), r["ticker"]))
            if not rs:
                continue
            lines += ["", f"<b>{TF_NAME[tf]}</b> — {len(rs)}"]
            for r in rs[:top]:
                tv = html.escape(r["ticker"].replace("-", "."))
                lines.append(f"• {'🔥 ' if aligned(r) else ''}{'⭐ ' if r['ticker'] in both else ''}"
                             f'<a href="https://www.tradingview.com/chart/?symbol={tv}&amp;interval={tf}"><b>{tv}</b></a> '
                             f"{r['price']:.2f} — {result_text(r)}")
            if len(rs) > top:
                lines.append(f"   … и ещё {len(rs) - top}: " + ", ".join(html.escape(r["ticker"]) for r in rs[top:top + 60]))
    lines += ["", "<i>Касание — повод открыть график, а не готовый вход. Выключить — /ma200. Не инвестиционная рекомендация.</i>"]
    return "\n".join(lines)


# ======================================================================== прогон
def run(P: Params, tickers: Optional[List[str]] = None, now: Optional[pd.Timestamp] = None,
        batch: int = 80) -> dict:
    import options
    import seasonal
    now = now or pd.Timestamp.now(tz=ET)
    explicit = tickers is not None
    SP = seasonal.Params(min_price=P.min_price, min_dvol=P.min_dvol)
    if tickers is None:
        u = seasonal.all_us_stocks()
        # закрытые фонды (муниципальные, облигационные и т.п.) — не акции, их выплаты искажают картину
        u = u[~u["name"].astype(str).str.contains(FUND_RE, case=False, regex=True)]
        tickers = sorted(set(seasonal.prefilter(u, SP)) | set(ETFS))
        log.info("акций США: %d, после отсева по цене/обороту (+ETF): %d", len(u), len(tickers))
    rows: List[dict] = []
    checked = {tf: 0 for tf in TFS}
    rejected: List[dict] = []
    cand: List[str] = []
    loaded = 0
    for b in range(0, len(tickers), batch):
        part = tickers[b:b + batch]
        hist = seasonal.download(part, P.years)
        loaded += len(hist)
        for t, d in hist.items():
            if not explicit and t not in ETFS and not seasonal.liquid(d, SP):
                continue
            d = d[(d["open"] > 0) & (d["low"] > 0)]
            if explicit or near200(d, "D") or near200(weekly(d, now)[0], "W"):
                cand.append(t)
            for tf, (f, closed) in (("W", weekly(d, now)), ("D", daily(d, now)), ("M", monthly(d, now))):
                try:
                    found = evaluate(f, P, tf, closed)
                except Exception as e:
                    log.debug("%s %s: %s", t, tf, e)
                    found = []
                if closed >= MIN_BARS[tf]:
                    checked[tf] += 1
                obs = ob_list(f.iloc[:closed]) if any("rejected" not in r for r in found) else []
                for r in found:
                    if "rejected" in r:
                        rejected.append(dict(r, ticker=t, tf=tf))
                    else:
                        rows.append(dict(r, ticker=t, tf=tf, etf=t in ETFS, obs=obs))
        log.info("MA: %d/%d, закономерностей %d", min(b + batch, len(tickers)), len(tickers), len(rows))
    if not explicit and loaded < 0.5 * len(tickers):
        raise RuntimeError(f"история загрузилась только по {loaded} из {len(tickers)} акций")
    for r in rows:
        r["zone"] = -P.below_atr <= r["dist_atr"] <= P.zone_atr

    t200 = find200(cand, P, now)
    oi_dropped = []
    if P.oi_min and (rows or t200):
        # касания первыми: на опрос опционов отведено ограниченное время
        first = sorted({r["ticker"] for r in t200})
        found = first + sorted({r["ticker"] for r in rows if r["zone"]} - set(first))
        try:
            oi = options.refresh(found, budget_s=600)
        except Exception as e:
            log.warning("OI: %s", e)
            oi = options.load()
        keep = []
        for r in rows:
            r["oi"] = options.oi_of(oi, r["ticker"])
            if not r["zone"] or options.passes(oi, r["ticker"], P.oi_min):
                keep.append(r)
            elif r["ticker"] not in oi_dropped:
                oi_dropped.append(r["ticker"])
        rows = keep
        if not explicit:
            t200 = [r for r in t200 if options.passes(oi, r["ticker"], P.oi_min)]
    rows.sort(key=lambda r: (not r["zone"], r["dist_atr"]))
    return dict(updated=pd.Timestamp.now(tz="UTC").isoformat(), today=now.date().isoformat(),
                params=asdict(P), mas=[f"{k} {n}" for k, n in MAS], checked=checked, rows=rows, touch200=t200,
                oi_dropped=oi_dropped, rejected=rejected)


# ======================================================================== Telegram
TF_NAME = {"W": "Недели", "D": "Дни", "M": "Месяцы"}


def key_of(r: dict) -> str:
    return f"{r['ticker']}|{r['tf']}|{r['ma']}"


def build_message(res: dict, rows: List[dict], top: int = 40) -> str:
    P = res["params"]
    lines = ["📈 <b>Откат к растущей средней</b>",
             f"<i>Цена подошла ближе {P['zone_atr']:g} ATR. На неделях — любая растущая EMA/SMA 100–200, на днях и "
             f"месяцах — только «своя» (отскоков ≥ {P['min_win']:.0%}). «Отскоки» — сколько касаний из скольких "
             f"закончились ростом на {P['bounce_atr']:g} ATR; это справка, а не вероятность.</i>"]
    for tf in TFS:
        rs = sorted([r for r in rows if r["tf"] == tf], key=lambda r: abs(r["dist_atr"]))
        seen = set()                                # по одной, ближайшей к цене, средней на акцию
        rs = [r for r in rs if not (r["ticker"] in seen or seen.add(r["ticker"]))]
        if not rs:
            continue
        lines += ["", f"<b>{TF_NAME[tf]}</b>"]
        for r in rs[:top]:
            tv = r["ticker"].replace("-", ".")
            link = (f'<a href="https://www.tradingview.com/chart/?symbol={html.escape(tv)}&amp;interval={tf}">'
                    f'<b>{html.escape(r["ticker"])}</b></a>')
            past = ", ".join(f"{d[8:10]}.{d[5:7]}.{d[2:4]}" for d, ok, _ in r["last"][-3:] if ok)
            lines.append(f"• {link} {r['price']:.2f} · <b>{r['ma']}</b> {r['ma_val']:.2f} · "
                         f"{r['dist_atr']:+.1f} ATR ({r['dist_pct']:+.1f}%)\n"
                         f"   отскоков {r['wins']}/{r['n']} · ср. рост {r['rise_avg'] or 0:.0f}% · "
                         f"ATR {r['atr_pct']:.1f}%" + (f" · были: {past}" if past else ""))
        if len(rs) > top:
            lines.append(f"   … и ещё {len(rs) - top} — на сайте")
    lines += ["", "<i>Полный список — вкладка «Скользящие» на сайте. Не инвестиционная рекомендация.</i>"]
    return "\n".join(lines)


def load_sent() -> Dict[str, str]:
    try:
        return json.loads(SENT_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_sent(sent: Dict[str, str]) -> None:
    SENT_FILE.parent.mkdir(exist_ok=True)
    SENT_FILE.write_text(json.dumps(sent, separators=(",", ":")), encoding="utf-8")


def main():
    import bot
    import tg
    bot.load_env(BASE / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-tg", action="store_true")
    ap.add_argument("--tickers")
    ap.add_argument("--out")
    ap.add_argument("--if-new", action="store_true", help="пропустить, если сегодня после закрытия уже считали")
    a = ap.parse_args()
    now = pd.Timestamp.now(tz=ET)
    if a.if_new:
        try:
            prev = json.loads(OUT_FILE.read_text(encoding="utf-8"))
        except Exception:
            prev = {}
        if prev.get("today") == now.date().isoformat() and prev.get("after_close"):
            log.info("за сегодня уже посчитано — пропускаю")
            out = os.environ.get("GITHUB_OUTPUT")
            if out:
                with open(out, "a") as f:
                    f.write("skip=true\n")
            return
    P = Params.from_env()
    tickers = [x.strip().upper() for x in a.tickers.split(",")] if a.tickers else None
    if tickers:
        P.debug = 1
    res = run(P, tickers, now)
    res["after_close"] = (now.hour, now.minute) >= (16, 15)
    sent = {} if a.tickers else load_sent()
    if not a.tickers and T200_KEY not in sent:      # первый прогон касаний 200-й: прошедшие свечи не рассылаем
        for r in res["touch200"]:
            sent[key200(r)] = res["today"]
        sent[T200_KEY] = res["today"]
    if not a.tickers and T200_KEY + "_res" not in sent:      # то же для касаний снизу
        for r in res["touch200"]:
            if side_of(r) == "res":
                sent[key200(r)] = res["today"]
        sent[T200_KEY + "_res"] = res["today"]
    for r in res["touch200"]:
        r["new"] = key200(r) not in sent
    if not a.tickers and WEEK_ALL not in sent:      # первый прогон «все недельные откаты»: уже идущие не рассылаем
        for r in res["rows"]:
            if r["zone"] and not r["own"]:
                sent.setdefault(key_of(r), res["today"])
        sent[WEEK_ALL] = res["today"]
    for r in res["rows"]:
        r["new"] = r["zone"] and key_of(r) not in sent
    out = BASE / a.out if a.out else OUT_FILE
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    zone = [r for r in res["rows"] if r["zone"]]
    log.info("закономерностей %d, у средней сейчас %d, новых %d", len(res["rows"]), len(zone),
             sum(r["new"] for r in res["rows"]))
    if a.tickers:
        print(build_message(res, zone, P.top))
        print(build_message200(res["touch200"], P.top))
        return
    # В Telegram — только касания 200-й; подходы к остальным средним — на сайте
    fresh = [r for r in res["touch200"] if r["new"]]
    log.info("новых касаний 200-й: %d", len(fresh))
    token = os.environ.get("TELEGRAM_TOKEN", "")
    if fresh and not a.no_tg and token:
        k = tg.broadcast_one(token, tg.load(), build_message200(fresh, P.top), key="ma200")
        log.info("разослано подписчикам: %d", k)
    else:
        print(build_message200(fresh, P.top) if fresh else "новых касаний 200-й нет")
    # кто ушёл от средней дальше 3 ATR — снова может прислать сигнал при следующем подходе
    for r in res["rows"]:
        k = key_of(r)
        if r["zone"]:
            sent.setdefault(k, res["today"])
        elif r["dist_atr"] > P.rearm_sent or r["dist_atr"] < -P.below_atr - 1:
            sent.pop(k, None)
    old = str(now.date() - timedelta(days=21))
    for k in [k for k, v in sent.items() if k.startswith(T200_KEY + "|") and v < old]:
        del sent[k]
    if not a.no_tg:                                 # без рассылки касания отправленными не считаем
        for r in res["touch200"]:
            sent[key200(r)] = res["today"]
    save_sent(sent)


if __name__ == "__main__":
    main()
