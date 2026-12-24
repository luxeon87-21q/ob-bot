"""Календарь NYSE: выходные и сокращённые дни (закрытие в 13:00). Только стандартная библиотека."""
from __future__ import annotations

from datetime import date, datetime, timedelta

HOLIDAYS = {date.fromisoformat(x) for x in (
    "2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25 "
    "2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24 "
    "2028-01-17 2028-02-21 2028-04-14 2028-05-29 2028-06-19 2028-07-04 2028-09-04 2028-11-23 2028-12-25").split()}
HALF_DAYS = {date.fromisoformat(x) for x in "2026-11-27 2026-12-24 2027-11-26 2028-07-03 2028-11-24".split()}


def is_open(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def is_half(d: date) -> bool:
    return d in HALF_DAYS


def bars(d: date) -> list:
    """4H свечи дня: (начало, минута закрытия) — часы и минуты по Нью-Йорку. В сокращённый день свеча одна."""
    if not is_open(d):
        return []
    return [((9, 30), (13, 30))] + ([] if is_half(d) else [((13, 30), (16, 0))])


def last_bar(now: datetime, delay_min: int = 10) -> datetime | None:
    """Начало последней закрытой 4H свечи (now — время Нью-Йорка), с запасом delay_min на задержку Yahoo."""
    for back in range(0, 12):
        d = now.date() - timedelta(days=back)
        for (h, m), (ch, cm) in reversed(bars(d)):
            close = datetime(d.year, d.month, d.day, ch, cm, tzinfo=now.tzinfo)
            if close + timedelta(minutes=delay_min) <= now:
                return datetime(d.year, d.month, d.day, h, m, tzinfo=now.tzinfo)
    return None
