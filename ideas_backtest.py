"""
Разовая проверка идей бота: Вульф, дивергенция RSI, «своя скользящая». Правила заданы до прогона.
Вход — открытие следующей свечи, издержки 0,05% на сторону. Две меры:
  R   — сделка со стопом и целью; EX — ход за горизонт минус средний ход ВСЕХ акций за те же даты
        (убирает рост рынка и то, что в списке сегодняшние «выжившие» компании).
Своя скользящая: пригодность средней на дату считается только по касаниям, завершённым ДО этой даты.
"""
import sys
from pathlib import Path
import numpy as np, pandas as pd
import wolfe, rsidiv, ma200
from order_blocks import detect
from ob_backtest import load, COST

def rtrade(o, h, l, c, i, lg, stop, tgt, hor, R=None):
    if not lg: o, h, l, c, stop = -o, -l, -h, -c, -stop; tgt = None if tgt is None else -tgt
    n = len(c); e = o[i + 1]; risk = e - stop
    if risk <= 0.002 * abs(e): return np.nan
    if tgt is None: tgt = e + R * risk
    if tgt <= e: return np.nan
    x = c[min(i + hor, n - 1)]
    for j in range(i + 1, i + hor + 1):
        if l[j] <= stop: x = min(stop, o[j]) if j > i + 1 else stop; break
        if h[j] >= tgt: x = max(tgt, o[j]) if j > i + 1 else tgt; break
    return (x - e - COST * (abs(e) + abs(x))) / risk

def boot(x, col, by):
    x = x.dropna(subset=[col])
    if len(x) < 40: return f"n={len(x)} мало"
    g = x.groupby(by)[col].agg(["sum", "count"]).to_numpy(); r = np.random.default_rng(0)
    k = r.integers(0, len(g), (1000, len(g))); lo, hi = np.percentile(g[k, 0].sum(1) / g[k, 1].sum(1), [2.5, 97.5])
    return f"n={len(x):5d} {x[col].mean():+.3f} [{lo:+.3f};{hi:+.3f}]"

def show(title, f, by, cut, gap):
    for lab, p in (("обуч", f[f.ts < cut - gap]), ("тест", f[f.ts >= cut])):
        print(f"ИТОГ {title:34s} {lab} R: {boot(p, 'R', by)} | EX%: {boot(p, 'EX', by)}")

def intraday():
    H = 20; bars = load(); etf = set(rsidiv.ETFS)
    fwd = {t: pd.Series(d.close.shift(-H) / d.open.shift(-1) - 1, index=d.index) for t, d in bars.items()}
    mean = pd.DataFrame({t: s for t, s in fwd.items() if t not in etf}).mean(axis=1)
    rows = []
    for t, d in bars.items():
        o, h, l, c = (d[k].to_numpy(float) for k in ("open", "high", "low", "close")); n = len(d)
        ev, _, _ = detect(d, 5, "Wick", 5)
        tb = {s: np.array([e.bar_idx for e in ev if e.type == "touched" and e.ob.side == s]) for s in ("bull", "bear")}
        def add(name, i, side, stop, tgt):
            if i < 60 or i + H + 1 >= n: return
            sg = 1 if side == "bull" else -1; ex = sg * (fwd[t].iloc[i] - mean.get(d.index[i], np.nan)) * 100
            near = bool(len(tb[side]) and ((tb[side] <= i) & (tb[side] >= i - 5)).any())
            rows.append((name, side, t, d.index[i], t in etf, near, rtrade(o, h, l, c, i, sg > 0, stop, tgt, H, 2.0), ex))
        for e in wolfe.detect(d, 4): add("вульф", e.bar_idx, e.w.side, e.w.stop, e.w.epa)
        seen = set()
        for e in rsidiv.detect(d):
            add("rsi_" + e.variant, e.bar_idx, "bull", e.b_low, None)
            if e.b_idx not in seen: seen.add(e.b_idx); add("rsi_любой первый", e.bar_idx, "bull", e.b_low, None)
    f = pd.DataFrame(rows, columns="name side t ts etf near R EX".split()); f["ts"] = pd.to_datetime(f.ts, utc=True); f["wk"] = f.ts.dt.strftime("%G-%V")
    a, b = min(d.index[200] for d in bars.values()), max(d.index[-22] for d in bars.values()); a, b = a.tz_convert("UTC"), b.tz_convert("UTC"); cut = a + (b - a) * .6
    print("ИТОГ 4H", len(bars), a.date(), b.date(), "граница", cut.date()); gap = pd.Timedelta(days=16)
    for nm in ("вульф",):
        for s in ("bull", "bear"):
            q = f[(f.name == nm) & (f.side == s)] if False else f[(f["name"] == nm) & (f.side == s)]
            show(f"{nm} {s}", q, "wk", cut, gap); show(f"{nm} {s} + касание OB", q[q.near], "wk", cut, gap)
    for nm in ("rsi_tv", "rsi_rev", "rsi_break", "rsi_любой первый"):
        q = f[f["name"] == nm]; show(nm + " акции", q[~q.etf], "wk", cut, gap)
        if nm.endswith("первый"): show(nm + " ETF", q[q.etf], "wk", cut, gap); show(nm + " акции + касание OB", q[~q.etf & q.near], "wk", cut, gap)

def own_ma():
    P = ma200.Params(); now = pd.Timestamp.now(tz="America/New_York"); HOR = {"D": 20, "W": 13, "M": 6}; rows, fw = [], {k: {} for k in HOR}
    files = sorted(Path("cache/daily").glob("*.pkl.gz")); print("дневок", len(files), file=sys.stderr)
    for fn in files:
        t = fn.name[:-7]
        try: d = pd.read_pickle(fn, compression="gzip").astype(float)
        except Exception: continue
        d = d[(d.open > 0) & (d.low > 0)]
        if len(d) < 300 or not isinstance(d.index, pd.DatetimeIndex): continue
        if d.index.tz is not None: d.index = d.index.tz_localize(None)
        dv = (d.close * d.volume).rolling(60).mean()
        for tf, (f, closed) in (("W", ma200.weekly(d, now)), ("D", ma200.daily(d, now)), ("M", ma200.monthly(d, now))):
            f = f.iloc[:closed]; H = HOR[tf]
            if closed < ma200.MIN_BARS[tf]: continue
            o, h, l, c = (f[k].to_numpy(float) for k in ("open", "high", "low", "close")); n = len(c); T = ma200.TFP[tf]
            s = pd.Series(c, index=f.index).shift(-H) / pd.Series(o, index=f.index).shift(-1) - 1
            liq = (dv.reindex(f.index, method="ffill").to_numpy() >= P.min_dvol) & (c >= P.min_price)
            fw[tf][t] = s.where(liq).clip(-.9, 3)
            at = ma200.atr(h, l, c, P.atr_len); mt = {"W": P.min_touch_w, "D": P.min_touch_d, "M": P.min_touch_m}[tf]
            for kind, ln in ma200.MAS_TF[tf]:
                ma = ma200.moving(f.close, kind, ln); ts = [x for x in ma200.touches(f, ma, at, P, tf, closed) if x["ok"] is not None]
                known = np.array([x["i"] + (x["bars"] if x["ok"] else (0 if x.get("brk") else T["hold"])) for x in ts]); ok = np.array([bool(x["ok"]) for x in ts])
                with np.errstate(all="ignore"): dist = (c - ma) / at
                share = pd.Series(np.where(np.isnan(ma), np.nan, (c > ma) * 1.0)).rolling(T["recent"]).mean().to_numpy(); armed = False
                for i in range(ma200.MIN_BARS[tf] - 1, n - H - 1):
                    if not np.isfinite(dist[i]): continue
                    if dist[i] > P.rearm_sent: armed = True; continue
                    if not armed or not (-P.below_atr <= dist[i] <= P.zone_atr): continue
                    armed = False
                    if not liq[i] or not ma[i] > ma[i - T["slope"]] or share[i] < P.min_above or not len(ts): continue
                    m = known < i; k = int(m.sum())
                    if k < mt: continue
                    rows.append((tf, t, f.index[i], f"{kind}{ln}", ok[m].mean() >= P.min_win, rtrade(o, h, l, c, i, True, ma[i] - 1.5 * at[i], None, H, 2.0), s.iloc[i]))
    f = pd.DataFrame(rows, columns="tf t ts ma own R fwd".split())
    for tf in HOR:
        mean = pd.DataFrame(fw[tf]).mean(axis=1); q = f[f.tf == tf].copy(); q["EX"] = (q.fwd.clip(-.9, 3) - q.ts.map(mean)) * 100
        q = q.sort_values("own", ascending=False).drop_duplicates(["t", "ts"]); q["mo"] = q.ts.dt.strftime("%Y-%m"); cut = pd.Timestamp("2019-01-01"); gap = pd.Timedelta(days={"D": 30, "W": 95, "M": 190}[tf])
        print("ИТОГ MA", tf, q.ts.min(), q.ts.max(), "акций", q.t.nunique())
        show(f"своя MA {tf}", q[q.own], "mo", cut, gap); show(f"НЕ своя MA {tf} (контроль)", q[~q.own], "mo", cut, gap)

if __name__ == "__main__":
    intraday(); own_ma()
