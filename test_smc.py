"""SMC-ретест: правила, запись входов, сообщения, расписание."""
from datetime import date

import numpy as np
import pandas as pd

import data
import journal as J
import smc
import smc_slots as S
import tg

ET = "America/New_York"


def walk(seed, days=650, end="2026-06-30"):
    rng = np.random.default_rng(seed)
    ds = pd.bdate_range(end=end, periods=days)
    ix = pd.DatetimeIndex([d + pd.Timedelta(minutes=570 + 60 * k) for d in ds for k in range(7)]).tz_localize(ET)
    n = len(ix)
    z = rng.normal(0, 1, n) * rng.uniform(.004, .009) * np.exp(rng.normal(0, .5, n))
    c = 60 * np.exp(np.cumsum(z))
    o = np.r_[60, c[:-1]] * np.exp(rng.normal(0, .0008, n))
    w = np.abs(rng.normal(0, .0015, (2, n)))
    return pd.DataFrame(dict(open=o, high=np.maximum(o, c) * (1 + w[0]), low=np.minimum(o, c) * (1 - w[1]), close=c,
                             volume=np.exp(rng.normal(14, .5, n)) * (1 + 60 * np.abs(z))), index=ix)


def test_slots():
    d = date(2026, 12, 28)
    assert S.slot(d, 600) is None and S.slot(d, 605) == "2026-12-28-1005" and S.slot(d, 830) == "2026-12-28-1342"
    assert S.slot(d, 1300) == "2026-12-28-1612" and S.slot(date(2026, 12, 24), 1000) == "2026-12-24-1312"
    assert S.slot(date(2027, 1, 1), 700) is None


def test_step_by_step_equals_full_history():
    """Бот, который смотрит каждый час, записывает те же входы, что и прогон по готовой истории."""
    n = 0
    for seed in range(6):
        h1 = walk(seed)
        cut = h1.index[-7 * 60]
        prev = dict(start=str(cut)[:19])
        for ts in h1.index[h1.index >= cut]:
            now = ts + pd.Timedelta(minutes=59)
            prev, fresh, alerts = smc.build({"X": h1[h1.index <= ts]}, now, prev)
            for x in alerts:
                assert x["r1"] >= smc.MIN_R and x["px"] >= x["stop"]
        d = data.to_4h(h1, h1.index[-1] + pd.Timedelta(days=5))
        full = {(s["k"], e["g"], e["d"], round(e["e"], 4)) for s in smc.scan(h1, d) for e in s["entries"] if pd.Timestamp(e["d"]) + pd.Timedelta(hours=4) > cut}
        assert {(x["k"], x["g"], x["bar"], x["e"]) for x in prev["entries"]} == full
        n += len(full)
        for x in prev["entries"]:                       # записанный итог = итог по готовой истории
            r = smc.outcome(d, x["bar"], x["e"], x["stop"], x["t1"], x["hz"])
            assert x["st"] == r["st"] and x.get("res") == r.get("res")
    assert n > 10


def test_seed_is_silent_then_no_repeats():
    h1, seeds = None, 0
    hist = {str(s): walk(s) for s in range(12)}
    now = max(h.index[-1] for h in hist.values()) + pd.Timedelta(hours=1)
    res, fresh, alerts = smc.build(hist, now, {})
    assert not fresh and not alerts and res["wait"]
    r2, fresh, alerts = smc.build(hist, now, res)
    assert not fresh and not alerts and r2["entries"] == res["entries"]


E = dict(t="CVX", id="CVX|k|B", g="B", lev=False, kind="main", e=200.0, stop=195.0, t1=212.5, t2=240.0, r1=2.5, day="2026-12-28", bar="2026-12-28 09:30:00-05:00", st="open")
W = dict(t="APP", id="APP|k|B", g="B", lev=False, top=463.0, stop=447.4, t1=508.0, r1=2.9, px=505.0, dist=9.1)


def chain(**kw):
    r = [dict(strike=k, bid=b, ask=a, openInterest=oi) for k, b, a, oi in ((195, 13, 13.6, 900), (200, 10, 10.6, 900), (210, 5.8, 6.2, 900), (215, 4.2, 4.6, kw.get("oi", 900)))]
    return pd.DataFrame(r)


def test_spread_and_message():
    s = smc.price_spread(chain(), "2027-03-19", 200, 214)
    assert (s["k1"], s["k2"], s["mid"], s["now"]) == (200, 215, 5.9, 6.4) and s["why"] == []
    assert "OI" in smc.price_spread(chain(oi=10), "2027-03-19", 200, 214)["why"][0]
    assert smc.price_spread(chain(), "2027-03-19", 216, 230) is None
    m = smc.message([dict(E, spread=s)], [W])
    assert "купить 200, продать 215" in m and "Вход 200,00" in m and "лимит 463,00" in m and "+2,5R" in m
    assert "не подтверждён" in smc.message([dict(E, kind="vol")], []) and smc.message([], []) == ""


def test_journal_and_command():
    b = J.Book([])
    J.collect_smc(b, dict(entries=[dict(E, now=0.4), dict(E, id="2", kind="low", r1=1.0)]))
    assert [x["k"] for x in b.ideas] == ["smc", "smc_low"] and b.ideas[0]["now"] == 0.4
    J.collect_smc(b, dict(entries=[dict(E, st="done", res=2.4, end="2027-01-10")]))
    s = next(s for s in J.stats(b.ideas) if s["k"] == "smc")
    assert s["n"] == 1 and s["avg"] == 2.4 and "now" not in b.ideas[0]
    assert "SMC" in tg.mode_text(dict(only_new=True)) and "❌ 🎯 <b>SMC" in tg.mode_text(dict(only_new=True, smc=False))
