"""Касание 200-й средней: сигнал, повторы, журнал."""
import numpy as np
import pandas as pd

import journal
import ma200

P = ma200.Params()


def frame(tail, base=100.0, drift=0.0):
    """260 спокойных свечей у base+10 (SMA 200 отстаёт), затем tail = [(o, h, l, c), …]."""
    c = np.full(260, base) + np.linspace(0, drift, 260)
    c[200:] = np.linspace(base, base + 20, 60)
    rows = [(x, x + 1, x - 1, x) for x in c] + list(tail)
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], dtype=float,
                        index=pd.bdate_range("2025-01-02", periods=len(rows)))


def sma(df):
    return df.close.rolling(200).mean().iloc[-1]


def test_touch_from_above_any_close():
    up = ma200.touch200(frame([(118, 119, 100, 115)]), P, "D")
    assert {x["ma"] for x in up["hits"]} == {"SMA 200", "EMA 200"} and all(x["above"] for x in up["hits"])
    dn = ma200.touch200(frame([(118, 119, 98, 99)]), P, "D")
    assert dn and not any(x["above"] for x in dn["hits"])              # закрылась ниже — всё равно касание


def test_no_touch_and_from_below():
    assert ma200.touch200(frame([(118, 119, 112, 115)]), P, "D") is None
    assert ma200.touch200(frame([(118, 119, 90, 91), (91, 104, 90, 103)]), P, "D") is None      # пришла снизу


def test_no_repeat_until_moves_away():
    a = [(118, 119, 100, 108)]
    assert ma200.touch200(frame(a + [(108, 109, 100, 108)]), P, "D") is None
    back = [(108, 125, 108, 124)] + [(124, 126, 122, 124)] * 3
    assert ma200.touch200(frame(a + back + [(124, 124, 100, 110)]), P, "D")


def test_matches_plain_definition():
    r = np.random.default_rng(3)
    seen = 0
    for _ in range(300):
        c = 50 * np.exp(np.cumsum(r.normal(0, 0.02, 330)))
        o = np.r_[50, c[:-1]]
        df = pd.DataFrame(dict(open=o, high=np.maximum(o, c) * 1.005, low=np.minimum(o, c) * 0.995, close=c),
                          index=pd.bdate_range("2025-01-02", periods=330))
        got = ma200.touch200(df, P, "D")
        m = df.close.rolling(200).mean()
        plain = df.low.iloc[-1] <= m.iloc[-1] and df.close.iloc[-2] > m.iloc[-2]
        if got and any(x["ma"] == "SMA 200" for x in got["hits"]):
            seen += 1
            assert plain
    assert seen > 0


def test_prefilter_keeps_dividend_payers():
    """Поправка на дивиденды опускает среднюю — отсев по таким ценам не должен терять настоящие касания."""
    df = frame([(118, 119, 100.5, 115)])
    adj = df.mul(np.exp(np.linspace(-0.04, 0, len(df))), axis=0)         # ~4% дивидендов за период
    assert ma200.touch200(df, P, "D") and ma200.near200(adj, "D")


def test_message_and_journal():
    r = dict(ma200.touch200(frame([(118, 119, 100, 115)]), P, "D"), ticker="BRK-B", etf=False, new=True)
    w = dict(r, tf="W")
    m = ma200.build_message200([r, w])
    assert "⭐" in m and "BRK.B" in m and "SMA 200" in m and "Недели" in m
    b = journal.Book([])
    journal.collect_ma(b, dict(today="2026-12-28", touch200=[r, w, dict(r, ticker="A", new=False)],
                               rows=[dict(ticker="Z", tf="W", new=True, zone=True, atr=1.0, dist_atr=0.1)]))
    assert sorted(x["k"] for x in b.ideas) == ["ma_200D", "ma_200W"]
    assert all(x["stop"] < x["px"] for x in b.ideas)


def mirror(df):
    m = 300 - df
    return m.rename(columns=dict(high="low", low="high"))[["open", "high", "low", "close"]]


def test_resistance_mirrors_support():
    hit = frame([(118, 119, 100, 115)])
    r = ma200.touch200(mirror(hit), P, "D", "res")
    assert r and r["side"] == "res" and not any(x["above"] for x in r["hits"])
    assert ma200.touch200(mirror(hit), P, "D") is None and ma200.touch200(hit, P, "D", "res") is None
    assert ma200.near200(mirror(hit), "D")
    through = mirror(frame([(118, 119, 98, 99)]))                          # пробила вверх — тоже касание
    assert all(x["above"] for x in ma200.touch200(through, P, "D", "res")["hits"])
    rep = mirror(frame([(118, 119, 100, 108), (108, 109, 100, 108)]))
    assert ma200.touch200(rep, P, "D", "res") is None


def test_breakdown_then_return_is_not_instant_resistance():
    """Пробила поддержку и на следующий день вернулась к средней: топтание, а не новый сигнал."""
    assert ma200.touch200(frame([(118, 119, 98, 99), (99, 106, 98, 100)]), P, "D", "res") is None


def test_resistance_message_and_short_journal():
    r = dict(ma200.touch200(mirror(frame([(118, 119, 100, 115)])), P, "D", "res"), ticker="A", etf=False, new=True)
    m = ma200.build_message200([r])
    assert "СОПРОТИВЛЕНИЕ" in m and "ПОДДЕРЖКА" not in m and "снизу" in m and "закрылась <b>ниже</b>" in m
    assert ma200.key200(r).endswith("|res") and not ma200.key200(dict(r, side="sup")).endswith("|res")
    b = journal.Book([])
    journal.collect_ma(b, dict(today="2026-12-01", touch200=[r]))
    x = b.ideas[0]
    assert x["k"] == "ma_R200D" and x["stop"] > x["px"]

    def run(last):
        y = dict(x, px=100.0, stop=105.0)
        px = [100, 100, last, last]
        d = pd.DataFrame(dict(open=px, high=px, low=px, close=px), index=pd.bdate_range("2026-12-01", periods=4), dtype=float)
        journal.settle_daily(y, d, None, "2026-12-04")
        return y
    assert run(85)["res"] > 1.9 and run(112)["res"] < -2                  # падение — плюс, гэп через стоп — хуже −1R
    assert run(98)["st"] == "open" and run(98)["now"] == 0.4


def test_result_text_and_order_blocks():
    hit = lambda n, v, a: dict(ma=n, val=v, above=a, up=True, dist=0.0)
    ob = lambda side: dict(side=side, kind="swing", top=170.4, btm=168.1, t="2026-11-02")
    a = dict(ticker="AAA", tf="D", side="sup", price=171.0, hits=[hit("EMA 200", 169.85, True)], ob=[])
    b = dict(a, ticker="ZZZ", hits=[hit("EMA 200", 169.85, False)], ob=[ob("bull")])
    t = ma200.result_text(b)
    assert "пришла сверху на EMA 200 (169.85↗), закрылась <b>ниже</b>" in t and "бычий ордер-блок (дни) 168.10–170.40, swing" in t
    assert ma200.aligned(b) and not ma200.aligned(a) and not ma200.aligned(dict(b, side="res"))
    assert ma200.aligned(dict(b, side="res", ob=[ob("bear")]))
    m = ma200.build_message200([a, b])
    assert m.index("ZZZ") < m.index("AAA") and m.count("🔥 <a") == 1                    # совпадения — первыми
    mix = ma200.result_text(dict(a, hits=[hit("SMA 200", 170, False), hit("EMA 200", 169, True)]))
    assert "SMA 200 (170.00↗) — закрылась <b>ниже</b>; EMA 200 (169.00↗) — закрылась <b>выше</b>" in mix


def test_ob_at_touch_only_zones_at_price(monkeypatch):
    z = lambda side, b, t, kind="internal": dict(side=side, kind=kind, top=t, btm=b, t="2026-11-02", dist=0.0)
    monkeypatch.setattr(ma200, "ob_list", lambda d, k: [z("bull", 99, 101), z("bull", 98, 102, "swing"), z("bull", 80, 85), z("bear", 130, 140)])
    got = ma200.ob_at_touch(frame([(118, 119, 100, 115)]), dict(hits=[dict(val=104.0)]))
    assert [(o["side"], o["kind"]) for o in got] == [("bull", "swing")]
    assert ma200.ob_at_touch(frame([(118, 119, 116, 117)]), dict(hits=[dict(val=82.0)]))[0]["top"] == 85      # 200-я внутри зоны


def test_both_averages_always_shown():
    """Касание одной средней — в сообщении видны обе, с расстоянием от цены."""
    r = ma200.touch200(frame([(118, 119, 100, 115)]), P, "D")
    assert [x["ma"] for x in r["mas"]] == ["SMA 200", "EMA 200"] and all(h in r["mas"] for h in r["hits"])
    mas = [dict(ma="SMA 200", val=69.4164, above=False, up=False, dist=-0.79), dict(ma="EMA 200", val=65.2, above=True, up=True, dist=5.63)]
    t = ma200.result_text(dict(side="sup", hits=mas[:1], mas=mas, ob=[]))
    assert t == ("пришла сверху на SMA 200, закрылась <b>ниже</b>\n"
                 "   SMA 200: 69.42↘ (цена ниже на 0.8%) · EMA 200: 65.20↗ (цена выше на 5.6%)")


def test_find200_uses_dividend_adjusted_prices(monkeypatch):
    asked = []
    def fetch(tickers, start, adjust=False):
        asked.append(adjust)
        return {"A": frame([(118, 119, 100, 115)])}
    monkeypatch.setattr(journal, "fetch_daily", fetch)
    got = ma200.find200(["A"], P, pd.Timestamp("2026-12-31 17:00", tz="America/New_York"))
    assert asked == [True] and any(r["tf"] == "D" and r["side"] == "sup" for r in got)
    assert "с поправкой на дивиденды" in ma200.build_message200([dict(got[0], new=True)])
