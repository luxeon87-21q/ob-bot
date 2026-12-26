"""Когда запускать hammer_live.py. Только стандартная библиотека: файл читает планировщик scheduler.py."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

import nyse


def last_day_of_week(d: date) -> bool:
    """d — последний торговый день своей недели (пятница или день перед праздничной пятницей)."""
    if not nyse.is_open(d):
        return False
    return not any(nyse.is_open(d + timedelta(days=i)) for i in range(1, 5 - d.weekday()))


def slot(d: date, hm: int) -> Optional[tuple]:
    """Что считать в минуту hm (по Нью-Йорку): ('pre' | 'live', метка окна) или None."""
    if not nyse.is_open(d):
        return None
    half = nyse.is_half(d)
    if last_day_of_week(d):
        a = 725 if half else 905
        return ("pre", f"{d}-pre") if a <= hm < a + 40 else None
    h = (hm - 20) // 60
    return ("live", f"{d}-{h}") if 10 <= h <= (11 if half else 14) or (h == 15 and not half and hm < 945) else None


def week_live(week: str, d: date) -> bool:
    """Сигнал недели week (пятница) ещё годится для входа в день d — только следующая неделя."""
    return 0 < (d - date.fromisoformat(week)).days <= 6
