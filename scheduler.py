"""
Свой планировщик: запускает проверки вовремя.

Расписание GitHub (cron) пропускает большинство запусков, а остальные опаздывают на часы. Поэтому задача
telegram.yml, которая и так работает, слушая команды, раз в минуту смотрит на часы и сама запускает нужные
задачи (workflow_dispatch с auto=true). Сделанное видно по файлам cache/, лишний раз задача не считает (--if-new).
Расписание cron в самих задачах остаётся запасным.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

import hammer_slots
import nyse
import smc_slots

CACHE = Path(__file__).resolve().parent / "cache"
ET = ZoneInfo("America/New_York")
RETRY_MIN = 45          # не появился результат — повторить через столько минут
MAX_TRIES = 3
log = logging.getLogger("ob_bot.sched")


def _load(name: str) -> dict:
    try:
        return json.loads((CACHE / name).read_text(encoding="utf-8"))
    except Exception:
        return {}


def due(now: datetime) -> list:
    """Что пора запустить: список (файл задачи, метка окна). now — время Нью-Йорка."""
    d, hm, out = now.date(), now.hour * 60 + now.minute, []
    today = d.isoformat()
    bar = nyse.last_bar(now, delay_min=12)
    if bar and now - bar < timedelta(days=5):
        seen = [datetime.fromisoformat(v) for v in _load("state.json").values()]
        if not seen or max(seen) < bar:
            out.append(("scan.yml", bar.isoformat()))
    if nyse.is_open(d):
        half = nyse.is_half(d)
        slot = "am" if 605 <= hm < 775 else "pm" if 840 <= hm < 950 and not half else None
        if slot and _load("samurai.json").get("slot") != f"{today}-{slot}":
            out.append(("samurai.yml", f"{today}-{slot}"))
        if 600 <= hm < (770 if half else 945):
            e = _load("earnings.json")
            if not (e.get("today") == today and e.get("live")):
                out.append(("earnings.yml", today))
        for wf, name, start in (("ma200.yml", "ma200.json", 995), ("market.yml", "market.json", 1005)):
            if hm >= start:
                r = _load(name)
                if not (r.get("today") == today and r.get("after_close")):
                    out.append((wf, today))
        if d.weekday() in (0, 4) and hm >= 490 and _load("seasonal.json").get("today") != today:
            out.append(("seasonal.yml", today))
    if nyse.is_open(d) and hm >= (900 if nyse.is_half(d) else 1050) and _load("journal.json").get("last_day") != today:
        ma = _load("ma200.json")                      # журнал — после скользящих (но не ждём их вечно)
        if hm >= 1200 or (ma.get("today") == today and ma.get("after_close")):
            out.append(("journal.yml", today))
    if d.weekday() == 5 and hm >= 300 and _load("journal.json").get("sent") != "%d-%02d" % d.isocalendar()[:2]:
        out.append(("journal.yml", today))            # суббота: недельная сводка
    if d.weekday() == 5 and hm >= 190:
        fri = (d - timedelta(days=1)).isoformat()
        if (_load("hammer.json").get("week") or "") < fri:
            out.append(("hammer_scan.yml", fri))
    s = hammer_slots.slot(d, hm)                      # хаммер: предварительный сигнал и цены входа
    if s and _load("hammer_live.json").get("slot") != s[1]:
        h = _load("hammer.json")
        if s[0] == "pre" or (h.get("rows") and h.get("week") and hammer_slots.week_live(h["week"], d)):
            out.append(("hammer_live.yml", s[1]))
    s = smc_slots.slot(d, hm)                         # SMC-ретест: раз в час и после закрытия свечей 4H
    if s and _load("smc.json").get("slot") != s:
        out.append(("smc.yml", s))
    return out


def dispatch(workflow: str, **inputs) -> bool:
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GH_TOKEN")
    if not repo or not token:
        return False
    try:
        r = requests.post(f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches",
                          headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
                          json={"ref": "main", "inputs": inputs}, timeout=30)
    except requests.RequestException as e:
        log.warning("запуск %s: %s", workflow, type(e).__name__)
        return False
    if r.status_code >= 300:
        log.warning("запуск %s: %s %s", workflow, r.status_code, r.text[:200])
        return False
    log.info("запущено: %s", workflow)
    return True


class Scheduler:
    def __init__(self):
        self.tries: dict = {}           # (задача, окно) -> (сколько раз, когда)

    def tick(self, now: datetime | None = None) -> None:
        for key in due(now or datetime.now(ET)):
            n, at = self.tries.get(key, (0, 0.0))
            if n >= MAX_TRIES or (n and time.time() - at < RETRY_MIN * 60):
                continue
            self.tries[key] = (n + 1, time.time())
            dispatch(key[0], auto="true")
