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
