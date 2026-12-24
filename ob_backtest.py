"""
Проверка фильтров для сигналов ордер-блоков на истории (разовая, рассылку не трогает).

Вход: открытие свечи ПОСЛЕ сигнала (раньше подписчик войти не может) + издержки 0,05% на сторону.
Стоп — дальний край OB, цель 2R, горизонт 20 свечей. Гэп через стоп исполняется по открытию;
если свеча задела и стоп, и цель — считаем стоп. Все признаки известны на свече сигнала.
Контроль: случайная свеча той же акции в том же месяце, та же сторона, та же ширина стопа и тот же тренд.
"""
import sys
from pathlib import Path
import numpy as np, pandas as pd
import data
from order_blocks import detect, _atr

R, HOR, COST = 2.0, 20, 0.0005

def load():
    out = {}
    for f in sorted((Path("cache/bars")).glob("*.csv")):
        d = pd.read_csv(f, index_col=0); d.index = pd.to_datetime(d.index, utc=True).tz_convert(data.ET)
        if len(d) > 300: out[f.stem] = d
    return out

def trade(o, h, l, c, i, long, stop):
    """Возвращает R сделки с входом на открытии i+1."""
    e = o[i + 1]; risk = (e - stop) if long else (stop - e)
    if not risk > 0.002 * e: return None
    tgt = e + R * risk if long else e - R * risk
    sg = 1 if long else -1; x = None; why = "time"
    for j in range(i + 1, i + 1 + HOR):
        if (l[j] <= stop) if long else (h[j] >= stop):
            gap = (o[j] < stop) if long else (o[j] > stop)
            x, why = (o[j] if gap and j > i + 1 else stop), "stop"; break
        if (h[j] >= tgt) if long else (l[j] <= tgt): x, why = tgt, "target"; break
    if x is None: x = c[i + HOR]
    return (sg * (x - e) - COST * (e + x)) / risk, why, risk / e, j

def ema(x, n): return pd.Series(x).ewm(span=n, adjust=False, min_periods=n).mean().to_numpy()

def main():
    bars = load(); print("акций", len(bars), file=sys.stderr)
    from rsidiv import ETFS
    spy = bars.get("SPY"); mk = None
    if spy is not None:
        s = spy["close"]; mk = pd.DataFrame({"m": np.sign(s - s.rolling(100).mean())}, index=spy.index)["m"]
    rng = np.random.default_rng(1); rows = []
    for t, d in bars.items():
        o, h, l, c = (d[k].to_numpy(float) for k in ("open", "high", "low", "close")); n = len(d)
        ev, _, _ = detect(d, 5, "Wick", 5)
        atr = _atr(h, l, c, 14); e100, e200 = ema(c, 100), ema(c, 200)
        m = mk.reindex(d.index).to_numpy() if mk is not None else np.full(n, np.nan)
        month = d.index.year * 12 + d.index.month
        up100 = np.where(np.isnan(e100), 0, np.sign(c - e100)); up200 = np.where(np.isnan(e200), 0, np.sign(c - e200))
        sl = np.zeros(n); sl[20:] = np.sign(e100[20:] - e100[:-20]); sl = np.nan_to_num(sl)
        nt, last_form, sw_dir, struct = {}, {}, 0, {}
        for x in ev:
            i, ob = x.bar_idx, x.ob
            if x.type == "formed":
                struct[id(ob)] = ("BOS" if last_form.get(ob.kind) == ob.side else "CHoCH"); last_form[ob.kind] = ob.side
                if ob.kind == "swing": sw_dir = 1 if ob.side == "bull" else -1
            if x.type == "mitigated": continue
            if x.type == "touched": nt[id(ob)] = nt.get(id(ob), 0) + 1
            if i < 200 or i + HOR + 1 >= n: continue
            lg = ob.side == "bull"; stop = ob.btm if lg else ob.top; sg = 1 if lg else -1
            r = trade(o, h, l, c, i, lg, stop)
            if r is None: continue
            # контроль: до 3 случайных свечей того же месяца с тем же трендом и той же шириной стопа
            cand = np.flatnonzero((month == month[i]) & (up100 == up100[i]) & (np.arange(n) >= 200) & (np.arange(n) + HOR + 1 < n))
            ctl = []
            for q in rng.choice(cand, min(3, len(cand)), replace=False) if len(cand) else []:
                en = o[q + 1]; z = trade(o, h, l, c, q, lg, en * (1 - sg * r[2]))
                if z: ctl.append(z[0])
            out = (c[i] > ob.top) if lg else (c[i] < ob.btm)
            rows.append((t, d.index[i].isoformat(), x.type, ob.side, ob.kind, struct.get(id(ob), ""), nt.get(id(ob), 0),
                         i - ob.detected_idx, sg * up100[i], sg * up200[i], sg * sl[i], sg * sw_dir, sg * (m[i] if m[i] == m[i] else 0),
                         int(out), int((c[i] - o[i]) * sg > 0), r[2] * c[i] / atr[i], r[2], r[0], r[1],
                         np.mean(ctl) if ctl else np.nan, int(t in ETFS)))
    df = pd.DataFrame(rows, columns="t time type side kind struct ntouch age tr100 tr200 slope swing mkt out body risk_atr risk R why ctl etf".split())
    df.to_csv("ob_trades.csv.gz", index=False); print(len(df))
    report(df)

def report(df):
    df = df.copy(); df["ts"] = pd.to_datetime(df.time, utc=True); df["wk"] = df.ts.dt.strftime("%G-%V")
    a, b = df.ts.min(), df.ts.max(); cut = a + (b - a) * 0.6
    print("период", a, b, "граница", cut)
    tr, te = df[df.ts < cut - pd.Timedelta(days=16)], df[df.ts >= cut]
    def line(x):
        if len(x) < 50: return f"n={len(x):6d}  мало"
        g = x.groupby("wk").R.agg(["sum", "count"]).to_numpy(); r = np.random.default_rng(0)
        k = r.integers(0, len(g), (1000, len(g))); bs = g[k, 0].sum(1) / g[k, 1].sum(1); lo, hi = np.percentile(bs, [2.5, 97.5])
        w = x[x.why != "time"]
        return f"n={len(x):6d} R={x.R.mean():+.3f} [{lo:+.3f};{hi:+.3f}] контроль={x.ctl.mean():+.3f} цель1={100*(w.why=='target').mean():.1f}%"
    S = {
        "как сейчас": lambda d: d.R == d.R,
        "первое касание": lambda d: d.ntouch == 1,
        "касание+тренд100": lambda d: d.tr100 > 0,
        "1е кас+тренд100": lambda d: (d.ntouch == 1) & (d.tr100 > 0),
        "1е+тр100+тр200": lambda d: (d.ntouch == 1) & (d.tr100 > 0) & (d.tr200 > 0),
        "1е+тр100+наклон": lambda d: (d.ntouch == 1) & (d.tr100 > 0) & (d.slope > 0),
        "1е+тр100+рынок": lambda d: (d.ntouch == 1) & (d.tr100 > 0) & (d.mkt > 0),
        "1е+swing-тренд": lambda d: (d.ntouch == 1) & (d.swing > 0),
        "1е+BOS": lambda d: (d.ntouch == 1) & (d.struct == "BOS"),
        "1е+CHoCH": lambda d: (d.ntouch == 1) & (d.struct == "CHoCH"),
        "1е+закр. вне зоны": lambda d: (d.ntouch == 1) & (d.out > 0),
        "1е+тр100+вне+тело": lambda d: (d.ntouch == 1) & (d.tr100 > 0) & (d.out > 0) & (d.body > 0),
        "1е+тр100+риск>=1ATR": lambda d: (d.ntouch == 1) & (d.tr100 > 0) & (d.risk_atr >= 1),
        "1е+против тренда": lambda d: (d.ntouch == 1) & (d.tr100 < 0),
        "swing 1е": lambda d: (d.ntouch == 1) & (d.kind == "swing"),
    }
    for side in ("bull", "bear"):
        for typ in ("touched", "formed"):
            print(f"\n===== {side} {typ}")
            for nm, f in S.items():
                if typ == "formed" and nm not in ("как сейчас", "касание+тренд100"): continue
                for lab, p in (("обуч", tr), ("тест", te)):
                    q = p[(p.side == side) & (p.type == typ)]; print(f"{nm:22s} {lab} {line(q[f(q)])}")

if __name__ == "__main__":
    main()
