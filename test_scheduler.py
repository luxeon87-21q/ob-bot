"""Планировщик и календарь биржи."""
import json
from datetime import date, datetime

import pandas as pd
import pytest

import bot
import build_site
import nyse
import samurai
import scheduler

ET = scheduler.ET


def at(s):
    return datetime.fromisoformat(s).replace(tzinfo=ET)


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "CACHE", tmp_path)
    monkeypatch.setattr(scheduler.smc_slots, "slot", lambda d, hm: None)      # у SMC своя проверка ниже

    def put(name, **d):
        (tmp_path / name).write_text(json.dumps(d))
    # всё сделано за среду 23.12
    put("state.json", AAPL="2026-12-23T13:30:00-05:00", OLD="2026-10-05T13:30:00-04:00")
    put("samurai.json", slot="2026-12-23-pm")
    put("earnings.json", today="2026-12-23", live=True)
    put("ma200.json", today="2026-12-23", after_close=True)
    put("market.json", today="2026-12-23", after_close=True)
    put("seasonal.json", today="2026-12-21")
    put("hammer.json", week="2026-12-18")
    put("journal.json", last_day="2026-12-23", sent="2026-51")
    return put


def names(s):
    return {w for w, _ in scheduler.due(at(s))}


def test_calendar():
    assert nyse.last_bar(at("2026-12-24T18:00")) == at("2026-12-24T09:30")     # сокращённый день — одна свеча
    assert nyse.last_bar(at("2026-12-25T18:00")) == at("2026-12-24T09:30")     # Рождество
    assert nyse.last_bar(at("2026-12-28T13:35")) == at("2026-12-24T09:30")
    assert nyse.last_bar(at("2026-12-28T13:41")) == at("2026-12-28T09:30")
    assert nyse.last_bar(at("2026-12-28T16:11")) == at("2026-12-28T13:30")
    for d in nyse.HOLIDAYS | nyse.HALF_DAYS:
        assert d.weekday() < 5


def test_done_day_is_quiet(cache):
    assert names("2026-12-23T18:00") == set()
    assert names("2026-12-24T09:00") == set()


def test_half_day(cache):
    assert names("2026-12-24T10:06") == {"samurai.yml", "earnings.yml"}
    assert names("2026-12-24T13:43") == {"scan.yml"}
    assert "samurai.yml" not in names("2026-12-24T14:30")
    assert samurai.slot_now(pd.Timestamp("2026-12-24 14:30", tz="America/New_York")) is None
    assert samurai.slot_now(pd.Timestamp("2026-12-24 10:30", tz="America/New_York")) == "am"


def test_holiday_and_full_day(cache):
    cache("state.json", AAPL="2026-12-24T09:30:00-05:00")
    assert names("2026-12-25T17:30") == set()
    assert "scan.yml" not in names("2026-12-28T13:41")
    assert "scan.yml" in names("2026-12-28T13:43")
    cache("state.json", AAPL="2026-12-28T09:30:00-05:00")
    assert "scan.yml" not in names("2026-12-28T15:59")
    assert {"scan.yml", "ma200.yml", "market.yml", "seasonal.yml"} <= names("2026-12-28T16:50")
    assert "hammer_scan.yml" in names("2026-12-26T04:00")


def test_site_uses_calendar():
    now = pd.Timestamp("2026-12-24 18:00", tz="America/New_York")
    assert build_site.expected_last_bar(now) == pd.Timestamp("2026-12-24 09:30", tz="America/New_York")
    assert bot.next_run(now, 10) == pd.Timestamp("2026-12-28 13:40", tz="America/New_York")


def test_retry_limit(cache, monkeypatch):
    calls, clock = [], [1e9]
    monkeypatch.setattr(scheduler, "dispatch", lambda w, **k: calls.append(w) or True)
    monkeypatch.setattr(scheduler.time, "time", lambda: clock[0])
    s = scheduler.Scheduler()
    for _ in range(300):                       # 5 часов без результата
        s.tick(at("2026-12-24T13:50"))
        clock[0] += 60
    assert calls == ["scan.yml"] * scheduler.MAX_TRIES


def test_journal_after_ma_and_weekly(cache):
    assert "journal.yml" not in names("2026-12-24T17:00")                 # скользящие ещё не посчитаны
    cache("ma200.json", today="2026-12-24", after_close=True)
    assert "journal.yml" in names("2026-12-24T17:00")
    cache("journal.json", last_day="2026-12-24", sent="2026-51")
    assert "journal.yml" not in names("2026-12-24T17:00") and "journal.yml" in names("2026-12-26T05:30")
    cache("journal.json", last_day="2026-12-24", sent="2026-52")
    assert "journal.yml" not in names("2026-12-26T05:30")


def test_smc_hourly(tmp_path, monkeypatch):
    monkeypatch.setattr(scheduler, "CACHE", tmp_path)
    assert ("smc.yml", "2026-12-28-1005") in scheduler.due(at("2026-12-28T10:06"))
    (tmp_path / "smc.json").write_text(json.dumps(dict(slot="2026-12-28-1005")))
    assert "smc.yml" not in names("2026-12-28T11:00") and "smc.yml" in names("2026-12-28T11:06")
    assert "smc.yml" not in names("2027-01-01T11:06")
