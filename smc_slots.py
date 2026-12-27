"""Когда запускать smc.py. Только стандартная библиотека: файл читает планировщик scheduler.py."""
from __future__ import annotations

from datetime import date
from typing import Optional

import nyse

# минуты Нью-Йорка: раз в час во время торгов и сразу после закрытия каждой свечи 4H (13:30 и 16:00)
FULL = (605, 665, 725, 822, 875, 920, 972)
HALF = (605, 665, 725, 792)


def slot(d: date, hm: int) -> Optional[str]:
    """Метка последнего наступившего окна или None. После закрытия окно ждёт до конца дня."""
    if not nyse.is_open(d):
        return None
    ts = [t for t in (HALF if nyse.is_half(d) else FULL) if t <= hm]
    return f"{d}-{ts[-1] // 60:02d}{ts[-1] % 60:02d}" if ts else None
