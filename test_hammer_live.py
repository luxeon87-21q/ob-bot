"""Хаммер: окна запуска, цена входа, сообщения."""
from datetime import date

import hammer
import hammer_live as HL
import hammer_slots as S
import journal as J


def test_slots():
    assert S.last_day_of_week(date(2026, 12, 31)) and S.last_day_of_week(date(2026, 12, 24))      # пятница — праздник
    assert S.last_day_of_week(date(2027, 1, 8)) and not S.last_day_of_week(date(2026, 12, 30))
    assert S.slot(date(2026, 12, 31), 906) == ("pre", "2026-12-31-pre") and S.slot(date(2026, 12, 31), 620) is None
    assert S.slot(date(2026, 12, 24), 726)[0] == "pre" and S.slot(date(2026, 12, 24), 906) is None
    d = date(2027, 1, 4)
    assert S.slot(d, 619) is None and S.slot(d, 620) == ("live", "2027-01-04-10") and S.slot(d, 679)[1].endswith("-10")
    assert S.slot(d, 940)[1].endswith("-15") and S.slot(d, 950) is None and S.slot(date(2027, 1, 1), 700) is None
    assert S.week_live("2027-01-01", d) and not S.week_live("2026-12-25", d)


def f(l, m, h, w=10):
    return dict(exp="2027-01-29", kl=200, km=200 + w, kh=200 + 2 * w, q=[l, m, h])


def test_price():
    p = HL.price_fly(f((5.5, 6.0), (1.73, 2.02), (0.43, 0.54)))                # CVX: mid 2,485, сразу 3,08
    assert (p["mid"], p["now"], p["cap"], p["st"], p["limit"], p["upto"]) == (2.485, 3.08, 2.5, "enter", 2.48, 2.5)
    assert HL.price_fly(f((2.45, 3.6), (0.35, 1.45), (0.05, 0.95), 5))["st"] == "dear"             # SHEL
    assert HL.price_fly(f((4.0, 4.2), (0.9, 1.0), (0.0, 0.2)))["st"] == "credit"
    assert HL.price_fly(f((4.0, 4.2), (None, 1.0), (0.0, 0.2)))["st"] == "noquote"
    assert HL.price_fly(f((2.0, 2.1), (1.4, 1.5), (0.5, 0.6)))["st"] == "badquote"
    assert HL.price_fly(f((4.9, 5.1), (1.7, 1.8), (0.0, 0.4)))["st"] == "enter"                    # нулевой бид дальнего крыла


C = dict(ticker="CVX", day="2027-01-08", low=190, high=201, close=200, target=212, earnings=None, flies=[])
OK, DEAR = f((5.5, 6.0), (1.73, 2.02), (0.43, 0.54)), f((7.5, 8.0), (2.1, 2.3), (0.43, 0.54))


def test_state_and_messages():
    assert HL.advise(C, [DEAR, OK], 200, 199)["flies"][0]["st"] == "enter"
    assert HL.advise(C, [OK], 200, 189.9)["st"] == "broken" and HL.advise(C, [OK], 213, 200)["st"] == "target"
    assert HL.advise(C, [OK], 200, 199, was_broken=True)["st"] == "broken"
    sent = {}
    dear, ok, bad = HL.advise(C, [f((7.5, 8.0), (2.5, 2.7), (0.43, 0.54))], 200, 199), HL.advise(C, [OK], 200, 199), HL.advise(C, [OK], 180, 180)
    assert dear["st"] == "dear"
    assert "Не входить" in HL.message("live", [dear], True, sent)
    assert HL.message("live", [dear], False, sent) == ""
    m = HL.message("live", [ok], False, dict(sent))
    assert "лимит 2,48" in m and "Купить 1 колл, страйк 200\n" in m and "Продать 2 колла, страйк 210\n" in m and "Купить 1 колл, страйк 220\n" in m and "29.01.2027" in m
    assert "Продать" not in HL.card(dear) and "200 / 210 / 220" in HL.card(dear)
    assert HL.message("live", [ok], False, sent) and HL.message("live", [ok], False, sent) == ""
    assert "отменён" in HL.message("live", [bad], False, sent) and HL.message("live", [bad], False, sent) == ""


def test_yahoo_down(monkeypatch):
    def boom(c, today):
        raise RuntimeError("x")
    r = HL.check([C], "2027-01-11", {}, fetch=boom, pause=0)
    assert r[0]["st"] == "noquote" and "Нет свежих" in HL.card(r[0])


def test_unconfirmed(tmp_path, monkeypatch):
    monkeypatch.setattr(hammer, "BASE", tmp_path)
    (tmp_path / "cache").mkdir()
    (tmp_path / "cache" / "hammer_live.json").write_text('{"kind":"pre","week":"2027-01-08","rows":[{"ticker":"A"},{"ticker":"B"}]}')
    res = dict(week="2027-01-08", rows=[dict(ticker="B")])
    assert hammer.unconfirmed(res) == ["A"] and hammer.unconfirmed(dict(res, week="2027-01-15")) == []


def test_journal_takes_live_price():
    x = dict(id="hammer|CVX|2027-01-08", k="hammer", t="CVX", day="2027-01-08", kl=200, km=210, kh=220, cost=9, buy=9, till="2027-01-29", st="open")
    J.collect_live(J.Book([x]), dict(kind="live", rows=[HL.advise(C, [OK], 200, 199)]))
    assert x["cost"] == 2.485 and x["buy"] == round(3.08 + J.OPT_FEE, 3) and x["live"] == 1


def test_risk_sizes_order():
    import tg
    ok = HL.advise(C, [OK], 200, 199)
    assert HL.count(ok["flies"][0], 500) == 2 and HL.count(ok["flies"][0], 499) == 1
    m = HL.card(ok, 500)
    assert "Купить 2 колла, страйк 200\n" in m and "Продать 4 колла, страйк 210\n" in m and "не больше $500" in m
    assert "Пропустить" in HL.card(ok, 200) and "Купить" not in HL.card(ok, 200)
    assert "риск до $1000" in HL.message("live", [ok, dict(ok, ticker="X")], True, {}, 500) and "/risk" in HL.message("live", [ok], True, {})
    assert [hammer.calls(n) for n in (1, 2, 5, 11, 21, 22)] == ["1 колл", "2 колла", "5 коллов", "11 коллов", "21 колл", "22 колла"]
    s = {}
    assert "500" in tg.set_risk(s, "$500") and s == {"risk": 500} and "500" in tg.mode_text(dict(s, only_new=True))
    for bad in ("abc", "-5", "99999999", "1.5"):
        assert "Не понял" in tg.set_risk(s, bad) and s["risk"] == 500
    tg.set_risk(s, "0")
    assert s == {}


def test_broadcast_personal(monkeypatch):
    import tg
    got = {}
    monkeypatch.setattr(tg, "send_parts", lambda tok, cid, sub, parts: got.update({cid: parts[0]}) or True)
    st = dict(subs={"1": {"risk": 500}, "2": {}, "3": {"hammer": False}})
    ok = HL.advise(C, [OK], 200, 199)
    assert tg.broadcast_one("t", st, lambda s: HL.message("live", [ok], False, {}, s.get("risk")), "hammer") == 2
    assert "Купить 2 колла" in got["1"] and "Купить 1 колл," in got["2"]
    assert tg.broadcast_one("t", st, "x", "hammer") == 2 and tg.broadcast_one("t", st, "", "hammer") == 0
