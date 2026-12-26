"""Журнал идей: правила сделок, опционы, сбор без повторов."""
import json

import numpy as np
import pandas as pd

import journal as J


def tr(bars, **k):
    o, h, l, c = np.array(bars, float).T
    return J.trade(o, h, l, c, 0, k.pop("hor", 4), **k)


S = [100, 101, 99, 100]


def test_market_entry():
    assert tr([S, [100, 101, 99.5, 100], [100, 103, 100, 103]], stop=99)["res"] > 1.8
    assert tr([S, [100, 101, 98, 100]], stop=99)["res"] < -1
    assert tr([S, [100, 101, 99.5, 100], [97, 98, 96, 97]], stop=99)["res"] < -3        # гэп через стоп — хуже −1R
    assert tr([S, [100, 103, 98, 100]], stop=99)["res"] < -1                            # задело и стоп, и цель → стоп
    assert tr([S], stop=99)["st"] == "wait" and tr([S, [100, 101, 99.5, 100]], stop=99)["st"] == "open"
    assert tr([S, [98, 99, 97, 98]], stop=99)["st"] == "void"


def test_limit_entry():
    up = [103, 105, 102, 104]
    assert tr([up, [104, 105, 99.8, 100.5], [100.5, 101, 100.2, 100.5]], stop=99, edge=100, r=2)["st"] == "open"   # цель до входа
    assert tr([up] + [up] * 4, stop=99, edge=100)["st"] == "nofill"
    assert tr([up, up], stop=99, edge=100)["st"] == "wait"
    assert tr([up, [98, 99, 97, 98]], stop=99, edge=100)["st"] == "nofill"


def daily(px, start="2026-12-01"):
    ix = pd.bdate_range(start, periods=len(px))
    return pd.DataFrame(dict(open=px, high=px, low=px, close=px), index=ix, dtype=float)


def one(x, px, last="2026-12-04", **k):
    x = dict(id="x", t="A", day="2026-12-01", st="open", px=px[0], **x)
    J.settle_daily(x, daily(px), None, last, **k)
    return x


def test_options():
    p = dict(k="samurai", strike=95, prem=1.0, till="2026-12-04")
    assert one(p, [100, 99, 98, 97])["res"] == round(100 / 95, 2)
    assert one(p, [100, 99, 95, 90])["res"] == round(-4 / 95 * 100, 2)
    assert one(p, [100, 99, 98], last="2026-12-03")["st"] == "open"
    f = dict(k="hammer", kl=100, km=105, kh=110, cost=1.0, till="2026-12-04")
    w = one(dict(f, buy=2.0), [100, 101, 103, 105])
    assert w["res0"] == 400 and w["res"] == round(((5 - J.OPT_EXIT) / 2 - 1) * 100, 2)
    assert one(f, [100, 101, 103, 115])["res"] == -100
    e = dict(imp=6.0, base="2026-12-03", till="2026-12-04")
    assert one(dict(e, k="earn_sell"), [100, 100, 100, 104])["res"] == 2 and one(dict(e, k="earn_buy"), [100, 100, 100, 90])["res"] == 4
    r = dict(k="ratio", k1=95, k2=90, prem=0.5, margin=1000, till="2026-12-04", e2="2027-01-15")
    e = one(r, [100, 99, 98, 97])
    assert e["res"] == 5 and e["st"] == "est"                        # бида дальних путов нет — в среднее не идёт
    assert one(r, [100, 99, 98, 97], put_bid=lambda *a: 0.25)["res"] == 15
    assert one(r, [100, 95, 92, 85])["res"] == 5                       # −2·10 + 4·5 + 0,5
    assert one(p, [100, 50, 50, 50])["st"] == "done" and one(dict(p), [100, 99, 98, 97] )["st"] == "done"


def test_split_is_void():
    x = dict(id="x", t="A", day="2026-12-01", st="open", px=400.0, k="samurai", strike=380, prem=1.0, till="2026-12-04")
    J.settle_daily(x, daily([100, 100, 100, 100]), None, "2026-12-04")
    assert x["st"] == "void"


def test_collect_first_touch_and_no_repeats():
    b, base = J.Book([]), dict(ticker="A", side="bull", top=10.0, btm=9.0, close=10.5, ob_time="2026-12-01T09:30:00-05:00", kind="internal")
    lines = [json.dumps(dict(base, type=ty, bar_time=f"2026-12-0{d}T09:30:00-05:00")) for ty, d in (("formed", 2), ("touched", 3), ("touched", 4))]
    lines.append(json.dumps(dict(base, type="formed", side="bear", bar_time="2026-12-02T09:30:00-05:00")))
    J.collect_4h(b, lines)
    J.collect_4h(b, lines)
    assert sorted(x["k"] for x in b.ideas) == ["ob_new", "ob_touch"]
    row = dict(ticker="A", tf="W", new=True, zone=True, atr=2.0, dist_atr=0.5, price=100.0, ma="EMA 100", ma_val=99.0)
    J.collect_ma(b, dict(today="2026-12-01", rows=[row, dict(row, ma="SMA 100", dist_atr=0.1)]))
    J.collect_ma(b, dict(today="2026-12-02", rows=[row]))
    assert [x["ma"] for x in b.ideas if x["k"] == "ma_W"] == ["SMA 100"]


def test_earnings_uses_last_snapshot_before_report():
    b = J.Book([])
    row = dict(ticker="A", react="2026-12-08", ratio=1.5, implied=8.0, price=50.0)
    for day, r in (("2026-12-03", row), ("2026-12-07", dict(row, implied=7.0)), ("2026-12-08", dict(row, implied=1.0))):
        J.collect_earnings(b, dict(today=day, rows=[r]))
    assert len(b.ideas) == 1 and b.ideas[0]["imp"] == 7.0 and b.ideas[0]["base"] == "2026-12-07"


def test_stats_and_message():
    r = np.random.default_rng(1)
    ideas = [dict(id=str(i), k="wolfe", t="A", day=str((pd.Timestamp("2026-11-09") + pd.Timedelta(days=i)).date()), st="done",
                  res=float(1 + r.normal(0, .2)), ex=1.0, end="2026-12-22") for i in range(60)]
    s = J.stats(ideas)
    assert s[0]["n"] == 60 and s[0]["verdict"] == "пока в плюсе"
    m = J.build_message(dict(last_day="2026-12-24", stats=s, ideas=ideas))
    assert "Вульф" in m and len(m) < 4000
    assert J.stats(ideas[:5])[0]["verdict"] == "мало данных"


def test_last_closed_day():
    f = lambda s: J.last_closed_day(pd.Timestamp(s, tz=J.ET))
    assert f("2026-12-24 13:30") == "2026-12-24" and f("2026-12-24 12:00") == "2026-12-23"
    assert f("2026-12-26 05:00") == "2026-12-24"


def fly(**k):
    legs = [dict(ask=2.0, bid=1.8), dict(ask=0.6, bid=0.5), dict(ask=0.3, bid=0.1)]
    return dict(dict(kl=100, km=105, kh=110, cost=1.0, exp="2026-12-24", ok=True, legs=legs), **k)


def test_fly_entry():
    assert J.fly_entry(fly()) == round(2.0 + 0.3 - 1.0 + J.OPT_FEE, 3)                  # крылья по аску, середина по биду
    assert J.fly_entry(fly(legs=[dict(ask=None)] * 3)) == round(1.04 + J.OPT_FEE, 3)
    wide = [dict(ask=9.0), dict(bid=0.0), dict(ask=2.0)]
    assert J.fly_entry(fly(legs=wide)) == round(5 + J.OPT_FEE, 3)                       # не дороже ширины


def test_old_flies_get_costs():
    snap = dict(_day="2026-11-28", rows=[dict(ticker="A", day="2026-11-27", close=100, flies=[fly()])])
    x = dict(id="hammer|A|2026-11-27", k="hammer", t="A", day="2026-11-27", kl=100, km=105, kh=110, cost=1.0,
             till="2026-12-24", st="done", res=300.0)
    assert J.add_fly_costs([x], [snap]) == 1
    assert x["res0"] == 300 and x["res"] == round(((4 - J.OPT_EXIT) / x["buy"] - 1) * 100, 2)
    was = dict(x)
    assert J.add_fly_costs([x], [snap]) == 0 and x == was                               # второй раз не пересчитываем


def test_sector_crowd():
    xs = [dict(k="hammer", t=t, st="open", day="2026-12-18") for t in ("XOM", "CVX", "SHEL", "MET")]
    asked = []
    J.add_sectors(xs, {"XOM": "Energy", "CVX": "Energy", "MET": "Financials"}, lambda t: asked.append(t) or "Energy")
    assert asked == ["SHEL"]
    s = next(s for s in J.stats(xs) if s["k"] == "hammer")
    assert (s["crowd"]["n"], s["crowd"]["of"], s["crowd"]["name"]) == (3, 4, "Энергетика")
    assert "3 из 4 акций" in J.build_message(dict(last_day="2026-12-24", stats=[s], ideas=xs))
    assert J.crowd(xs[1:]) is None                                                      # меньше трёх — не скопление
