"""
Бот: следит за акциями США на 4H и пишет в Telegram, когда
  • сформировался новый ордер-блок (LuxAlgo Smart Money Concepts: internal и swing)
  • цена коснулась (зашла в зону) действующего ордер-блока
  • ордер-блок пробит (mitigated) — по желанию

Запуск:
  python bot.py              — работает постоянно, проверяет после закрытия каждой 4H свечи
  python bot.py --once       — один прогон сейчас
  python bot.py --once --dry — один прогон, вывод в консоль вместо Telegram
  python bot.py --status AAPL — показать действующие ордер-блоки по тикеру
  python bot.py --chat-id    — узнать свой chat_id (сначала напишите боту /start)
  python bot.py --test       — отправить тестовое сообщение
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Dict, List

import pandas as pd
import requests

import data
import nyse
from order_blocks import Event, detect
import options
import trader
import wolfe
import rsidiv

BASE = Path(__file__).resolve().parent
STATE_FILE = BASE / "cache" / "state.json"
log = logging.getLogger("ob_bot")


# ---------------------------------------------------------------- настройки
def load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.split(" #")[0].split("\t#")[0]
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def cfg(name, default=None, cast=str):
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    if cast is bool:
        return v.lower() in ("1", "true", "yes", "да", "on")
    return cast(v)


def settings():
    return dict(
        token=cfg("TELEGRAM_TOKEN", ""),
        chat_id=cfg("TELEGRAM_CHAT_ID", ""),
        universe=cfg("UNIVERSE", "sp500,nasdaq100,file"),   # file — свои тикеры из tickers.txt
        length=cfg("OB_LENGTH", 5, int),
        mitigation=cfg("OB_MITIGATION", "Wick"),
        track_last=cfg("OB_TRACK_LAST", 5, int),
        notify_formed=cfg("NOTIFY_FORMED", True, bool),
        notify_touched=cfg("NOTIFY_TOUCHED", True, bool),
        notify_mitigated=cfg("NOTIFY_MITIGATED", False, bool),
        only_new=cfg("ONLY_NEW", False, bool),
        delay_min=cfg("CHECK_DELAY_MIN", 10, int),
        wolfe=cfg("WOLFE", True, bool),                 # волны Вульфа — отдельная функция
        wolfe_pivot=cfg("WOLFE_PIVOT", 4, int),
        rsidiv=cfg("RSIDIV", True, bool),               # бычья дивергенция RSI(9) — отдельная функция
        rsidiv_max_bars=cfg("RSIDIV_MAX_BARS", 15, int),
        rsidiv_tickers=cfg("RSIDIV_TICKERS", ""),        # свой список ETF через запятую (пусто — rsidiv.ETFS)
        rsidiv_stocks=cfg("RSIDIV_STOCKS", True, bool),  # плюс акции из основного списка (S&P 500, Nasdaq-100, свои)
        tg_bear=cfg("TG_BEAR", False, bool),            # медвежьи OB и Вульф в Telegram (на сайте есть всегда)
        tg_first_touch=cfg("TG_FIRST_TOUCH", True, bool),  # в Telegram — только первое касание зоны
        oi_min=cfg("OI_MIN", options.OI_MIN, int),    # фильтр OB по открытому интересу опционов (0 — выкл)
    )


# ---------------------------------------------------------------- telegram
def tg(method: str, token: str, **params):
    r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params, timeout=30)
    j = r.json()
    if not j.get("ok"):
        raise RuntimeError(f"Telegram {method}: {j}")
    return j["result"]


def send(text: str, s: dict, dry: bool = False) -> None:
    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3900:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        chunks.append(cur)
    for ch in chunks:
        if dry or not s["token"] or not s["chat_id"]:
            print(ch)
            continue
        for attempt in range(3):
            try:
                tg("sendMessage", s["token"], chat_id=s["chat_id"], text=ch,
                   parse_mode="HTML", disable_web_page_preview=True)
                break
            except Exception as e:
                log.warning("Telegram: %s", e)
                time.sleep(3 * (attempt + 1))
        time.sleep(0.5)


# ---------------------------------------------------------------- сообщения
def fmt(x: float) -> str:
    return f"{x:,.2f}".replace(",", " ")


def link(t: str) -> str:
    tv = t.replace("-", ".")          # BRK-B (Yahoo) -> BRK.B (TradingView)
    return (f'<a href="https://www.tradingview.com/chart/?symbol={html.escape(tv)}&amp;interval=240">'
            f'<b>{html.escape(t)}</b></a>')


SECTIONS = [
    ("formed", "bull", "🆕🟢 НОВЫЙ БЫЧИЙ ОРДЕР-БЛОК"),
    ("formed", "bear", "🆕🔴 НОВЫЙ МЕДВЕЖИЙ ОРДЕР-БЛОК"),
    ("touched", "bull", "👇 Касание бычьего ордер-блока (поддержка)"),
    ("touched", "bear", "👆 Касание медвежьего ордер-блока (сопротивление)"),
    ("mitigated", "bull", "❌ Бычий ордер-блок пробит"),
    ("mitigated", "bear", "❌ Медвежий ордер-блок пробит"),
]


def only_new(found: Dict[str, List[Event]]) -> Dict[str, List[Event]]:
    out = {t: [e for e in evs if e.type == "formed"] for t, evs in found.items()}
    return {t: evs for t, evs in out.items() if evs}


def for_telegram(found: Dict[str, List[Event]], bear: bool = False, first_touch: bool = True) -> Dict[str, List[Event]]:
    """Что из сигналов OB уходит в Telegram (лента и сайт показывают всё): по проверке на истории
    медвежьи OB убыточны, а повторные касания зоны ничего не добавляют — только шум."""
    out = {t: [e for e in evs if (bear or e.ob.side != "bear")
               and not (first_touch and e.type == "touched" and getattr(e, "n_touch", 1) > 1)]
           for t, evs in found.items()}
    return {t: evs for t, evs in out.items() if evs}


def count_touches(events: List[Event]) -> None:
    """Проставляет касаниям номер по счёту для своей зоны (e.n_touch)."""
    n: Dict[int, int] = {}
    for e in events:
        if e.type == "touched":
            n[id(e.ob)] = n.get(id(e.ob), 0) + 1
            e.n_touch = n[id(e.ob)]


LAST_OI: Dict[str, dict] = {}     # OI опционов с последней проверки (для подписей в сообщениях)
LAST_TM: Dict[tuple, dict] = {}   # Time Machine по сигналам этой проверки (trader.py), строка в сообщении
LAST_BARS: Dict[str, pd.DataFrame] = {}   # свечи последней проверки — для trader.py без повторного чтения


def tm_key(t: str, e) -> tuple:
    return (t, e.type, e.ob.side, e.bar_time.isoformat(), e.ob.ob_time.isoformat())


def build_message(found: Dict[str, List[Event]], oi_min: int = 0) -> str:
    if not found:
        return ""
    bars = sorted({e.bar_time for evs in found.values() for e in evs})
    head = ", ".join(b.strftime("%d.%m %H:%M") for b in bars)
    lines = [f"📊 <b>Ордер-блоки 4H</b> — свеча {head} ET"]
    n_new = sum(1 for evs in found.values() for e in evs if e.type == "formed")
    n_touch = sum(1 for evs in found.values() for e in evs if e.type == "touched")
    summary = []
    if n_new:
        summary.append(f"🆕 новых OB: <b>{n_new}</b>")
    if n_touch:
        summary.append(f"касаний: {n_touch}")
    if summary:
        lines.append(" · ".join(summary))
    if oi_min:
        lines.append(f"<i>Только акции с OI опционов ≥ {oi_min:,} контрактов (экспирации ≤ 30 дн.)</i>".replace(",", " "))
    for etype, side, title in SECTIONS:
        rows = []
        for t in sorted(found):
            for e in found[t]:
                if e.type != etype or e.ob.side != side:
                    continue
                ob = e.ob
                zone = f"{fmt(ob.btm)}–{fmt(ob.top)}"
                if etype == "formed":
                    extra = f"свеча OB {ob.ob_time.strftime('%d.%m %H:%M')}, цена {fmt(e.close)}"
                elif etype == "touched":
                    wick = e.low if side == "bull" else e.high
                    dist = (e.close - ob.avg) / ob.avg * 100
                    extra = (f"{'мин' if side == 'bull' else 'макс'} {fmt(wick)}, "
                             f"закрытие {fmt(e.close)} ({dist:+.1f}% от середины)")
                else:
                    extra = f"закрытие {fmt(e.close)}"
                oi_lbl = f"  · {options.fmt_oi(options.oi_of(LAST_OI, t))}" if LAST_OI else ""
                kind = "swing" if getattr(ob, "kind", "") == "swing" else "internal"
                tm = trader.tg_line(LAST_TM.get(tm_key(t, e))) if LAST_TM else ""
                rows.append(f"• {link(t)}  {zone}  <code>{kind}</code>  <i>{extra}</i>{oi_lbl}"
                            + (f"\n    <i>{tm}</i>" if tm else ""))
        if rows:
            lines += ["", f"<b>{title}</b>"] + rows
    return "\n".join(lines)


def build_wolfe_message(found: Dict[str, list]) -> str:
    """Отдельное сообщение по волнам Вульфа: разворот от точки 5 (правила Рашке, «Street Smarts»)."""
    if not found:
        return ""
    bars = sorted({e.bar_time for evs in found.values() for e in evs})
    head = ", ".join(b.strftime("%d.%m %H:%M") for b in bars)
    n = sum(len(v) for v in found.values())
    lines = [f"🌊 <b>Волны Вульфа 4H</b> — свеча {head} ET",
             f"Разворот от точки 5 у линии 1–3: <b>{n}</b>"]
    for side, title in (("bull", "🟢 Бычья волна — разворот вверх"),
                        ("bear", "🔴 Медвежья волна — разворот вниз")):
        rows = []
        for t in sorted(found):
            for e in found[t]:
                if e.w.side != side:
                    continue
                w = e.w
                pct = (w.epa - e.close) / e.close * 100
                risk = abs(e.close - w.stop)
                rr = abs(w.epa - e.close) / risk if risk else 0
                rows.append(f"• {link(t)}  вход {fmt(e.close)} · точка 5 {fmt(w.p5)} · 🛑 стоп {fmt(w.stop)}\n"
                            f"   🎯 EPA (линия 1–4) <b>{fmt(w.epa)}</b> ({pct:+.1f}%, R:R {rr:.1f}) "
                            f"<i>→ {fmt(w.target)} к ≈{max(1, round(w.eta_bars))} св.</i>")
        if rows:
            lines += ["", f"<b>{title}</b>"] + rows
    lines += ["", "<i>По Рашке: стоп сразу за точкой 5, после движения — в безубыток. "
              "Цель — линия 1–4, она наклонная. Не инвестиционная рекомендация.</i>"]
    return "\n".join(lines)


DIV_LABEL = {"tv": "как в TV", "rev": "разворотный бар", "break": "пробой 2 максимумов"}


def build_div_message(found: Dict[str, list]) -> str:
    """Отдельное сообщение: бычья дивергенция RSI(9) с ценой (4H)."""
    if not found:
        return ""
    bars = sorted({e.bar_time for evs in found.values() for e in evs})
    head = ", ".join(b.strftime("%d.%m %H:%M") for b in bars)
    lines = [f"📉📈 <b>Дивергенция RSI(9) 4H</b> — свеча {head} ET",
             "Цена сделала минимум ниже, RSI — выше (оба минимума RSI под 30)"]
    etfs = set(rsidiv.ETFS)
    for title, pick in (("🧺 ETF", lambda t: t in etfs), ("🏢 Акции", lambda t: t not in etfs)):
        rows = []
        for t in sorted(found):
            if not pick(t):
                continue
            evs = found[t]
            e = evs[0]
            vs = ", ".join(DIV_LABEL.get(x.variant, x.variant) for x in evs)
            oi = options.oi_of(LAST_OI, t) if LAST_OI and t not in etfs else None
            oi_lbl = f" · OI {oi:,}".replace(",", " ") if oi else ""
            rows.append(f"• {link(t)}  цена {fmt(e.close)} · RSI {e.a_rsi:.0f} → {e.b_rsi:.0f} · "
                        f"low {fmt(e.a_low)} → {fmt(e.b_low)} · {e.bars} св.{oi_lbl}\n"
                        f"   <i>подтверждение: {vs}</i> · 🛑 стоп под {fmt(e.b_low)}")
        if rows:
            lines += ["", f"<b>{title}</b>"] + rows
    lines += ["", "<i>Не инвестиционная рекомендация.</i>"]
    return "\n".join(lines)


def div_dict(t: str, e) -> dict:
    return dict(ticker=t, type="rsidiv", side="bull", variant=e.variant, bar_time=e.bar_time.isoformat(),
                close=round(e.close, 4), a_time=e.a_time.isoformat(), a_rsi=round(e.a_rsi, 1),
                a_low=round(e.a_low, 4), b_time=e.b_time.isoformat(), b_rsi=round(e.b_rsi, 1),
                b_low=round(e.b_low, 4), rsi=round(e.rsi, 1), bars=e.bars, etf=t in set(rsidiv.ETFS))


def wolfe_dict(t: str, e) -> dict:
    w = e.w
    return dict(ticker=t, type="wolfe", side=w.side, bar_time=e.bar_time.isoformat(),
                top=round(w.target, 4), btm=round(w.line13, 4), target=round(w.target, 4),
                line13=round(w.line13, 4), eta_bars=round(w.eta_bars, 1),
                epa=round(w.epa, 4), stop=round(w.stop, 4), p5=round(w.p5, 4),
                p5_time=w.p5_time.isoformat() if w.p5_time is not None else None,
                pts=[[tm.isoformat(), round(p, 4)] for tm, p in zip(w.times, w.price)],
                close=round(e.close, 4), high=round(e.high, 4), low=round(e.low, 4))


# ---------------------------------------------------------------- проверка
def load_state() -> Dict[str, str]:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def save_state(st: Dict[str, str]) -> None:
    STATE_FILE.parent.mkdir(exist_ok=True)
    STATE_FILE.write_text(json.dumps(st, indent=0))


SNAPSHOT_FILE = BASE / "cache" / "snapshot.json"
HISTORY_FILE = BASE / "cache" / "signals.jsonl"
HISTORY_MAX = 30000         # сколько последних событий хранить в ленте
HISTORY_SEED_BARS = 30      # при первом запуске кладём в ленту сигналы за последние ~15 дней (без отправки)
WOLFE_SEEDED_FILE = BASE / "cache" / "wolfe_seeded.json"
DIV_SEEDED_FILE = BASE / "cache" / "rsidiv_seeded.json"     # лента дивергенций уже заполнена историей   # лента Вульфа уже заполнена историей
SMC_SEEDED_FILE = BASE / "cache" / "smc_seeded.json"       # лента OB пересобрана под Smart Money Concepts


def ob_dict(ob, close: float, fresh: bool = False) -> dict:
    if ob.side == "bull":        # поддержка ниже цены
        dist = 0.0 if close <= ob.top else (close - ob.top) / close * 100
    else:                        # сопротивление выше цены
        dist = 0.0 if close >= ob.btm else (ob.btm - close) / close * 100
    return dict(side=ob.side, top=round(ob.top, 4), btm=round(ob.btm, 4),
                ob_time=ob.ob_time.isoformat(), detected=ob.detected_time.isoformat(),
                dist=round(dist, 3), fresh=fresh, kind=getattr(ob, "kind", "internal"))


def event_dict(t: str, e: Event) -> dict:
    return dict(ticker=t, type=e.type, side=e.ob.side, bar_time=e.bar_time.isoformat(),
                top=round(e.ob.top, 4), btm=round(e.ob.btm, 4), ob_time=e.ob.ob_time.isoformat(),
                close=round(e.close, 4), high=round(e.high, 4), low=round(e.low, 4),
                kind=getattr(e.ob, "kind", "internal"))


def div_tickers(s: dict) -> List[str]:
    own = [x.strip().upper() for x in (s.get("rsidiv_tickers") or "").split(",") if x.strip()]
    return own or list(rsidiv.ETFS)


def scan_div(s: dict, state: Dict[str, str], seed: bool, found_d: Dict[str, list], progress=None,
             stock_bars: Dict[str, pd.DataFrame] = None) -> List[dict]:
    """Бычья дивергенция RSI(9): крупные ETF + (если включено) акции основного списка, свечи которых
    уже загружены. Новые сигналы — в found_d, возвращает записи для ленты."""
    etfs = div_tickers(s)
    if progress:
        progress("дивергенция RSI", 0, len(etfs))
    bars = dict(data.update_bars(etfs))
    n_etf = len(bars)
    if s.get("rsidiv_stocks", True) and stock_bars:
        for t, df in stock_bars.items():
            bars.setdefault(t, df)
    hist: List[dict] = []
    for t, df in bars.items():
        if len(df) < 30:                              # мало истории для RSI
            continue
        key = "rsidiv:" + t                          # своя отметка, чтобы не путать с акциями
        last_seen = state.get(key)
        dev = rsidiv.detect(df, max_bars=s.get("rsidiv_max_bars", 15))
        if last_seen and not seed:
            dnew = [e for e in dev if e.bar_time > pd.Timestamp(last_seen)]
            hist += [div_dict(t, e) for e in dnew]
        else:                                        # первый запуск: история в ленту без отправки
            dnew = []
            seed_from = df.index[max(0, len(df) - HISTORY_SEED_BARS)]
            hist += [div_dict(t, e) for e in dev if e.bar_time >= seed_from]
        if dnew:
            found_d[t] = dnew
        state[key] = df.index[-1].isoformat()
    log.info("дивергенция RSI: ETF %d (с данными %d), акций %d", len(etfs), n_etf, len(bars) - n_etf)
    return hist


def run_once(s: dict, dry: bool = False, progress=None, deliver=None) -> int:
    """deliver(found) — своя доставка сигналов (рассылка подписчикам); иначе отправка в s['chat_id']."""
    tickers = data.load_universe(s["universe"], BASE / "tickers.txt")
    log.info("акций в списке: %d, загружаю свечи…", len(tickers))
    if progress:
        progress("загрузка свечей", 0, len(tickers))
    bars = data.update_bars(tickers)
    global LAST_BARS
    LAST_BARS = bars
    log.info("свечи получены по %d акциям", len(bars))
    if len(bars) < max(1, len(tickers) // 3):
        raise RuntimeError(f"Yahoo отдал данные только по {len(bars)} из {len(tickers)} акций — проверка отменена")

    global LAST_OI
    oi_min = s.get("oi_min", 0)
    if oi_min:
        if progress:
            progress("опционы (OI)", 0, len(bars))
        try:
            LAST_OI = options.refresh(list(bars))
        except Exception as e:                       # фильтр не должен ломать проверку
            log.warning("опционы: %s", e)
            LAST_OI = options.load()

    wanted = {k for k, on in (("formed", s["notify_formed"]), ("touched", s["notify_touched"]),
                              ("mitigated", s["notify_mitigated"])) if on}
    if s.get("only_new"):
        wanted = {"formed"}
    state = load_state()
    found: Dict[str, List[Event]] = {}
    det: Dict[str, list] = {}               # все события OB по акции (история для Time Machine)
    found_w: Dict[str, list] = {}          # волны Вульфа
    found_d: Dict[str, list] = {}          # дивергенции RSI
    div_seed = bool(s.get("rsidiv")) and not DIV_SEEDED_FILE.exists()
    wolfe_seed = bool(s.get("wolfe")) and not WOLFE_SEEDED_FILE.exists()
    smc_seed = not SMC_SEEDED_FILE.exists()
    if smc_seed and HISTORY_FILE.exists():    # сигналы старого индикатора убираем из ленты
        def _not_ob(ln):
            try:
                return json.loads(ln).get("type") not in ("formed", "touched", "mitigated")
            except Exception:
                return True
        keep = [ln for ln in HISTORY_FILE.read_text(encoding="utf-8").splitlines() if ln.strip() and _not_ob(ln)]
        HISTORY_FILE.write_text("\n".join(keep) + ("\n" if keep else ""), encoding="utf-8")
    history: List[dict] = []
    snap_rows = []
    for n, (t, df) in enumerate(bars.items()):
        if progress and n % 25 == 0:
            progress("поиск ордер-блоков", n, len(bars))
        if len(df) < 3 * s["length"]:
            continue
        events, bulls, bears = detect(df, s["length"], s["mitigation"], s["track_last"])
        count_touches(events)
        last_seen = state.get(t)
        if last_seen:
            cut = pd.Timestamp(last_seen)
            new = [e for e in events if e.bar_time > cut]
            if smc_seed:                         # первый запуск SMC: история в ленту без отправки
                seed_from = df.index[max(0, len(df) - HISTORY_SEED_BARS)]
                history += [event_dict(t, e) for e in events if e.bar_time >= seed_from]
            else:
                history += [event_dict(t, e) for e in new]
        else:
            new = [e for e in events if e.bar_time == df.index[-1]]
            seed_from = df.index[max(0, len(df) - HISTORY_SEED_BARS)]
            history += [event_dict(t, e) for e in events if e.bar_time >= seed_from]
        new = [e for e in new if e.type in wanted]
        if new:
            found[t] = new
            det[t] = events

        if s.get("wolfe"):
            wev = wolfe.detect(df, s.get("wolfe_pivot", 4))
            if last_seen:
                wnew = [e for e in wev if e.bar_time > pd.Timestamp(last_seen)]
            else:
                wnew = [e for e in wev if e.bar_time == df.index[-1]]
            if wolfe_seed or not last_seen:      # первый запуск: история в ленту без отправки
                seed_from = df.index[max(0, len(df) - HISTORY_SEED_BARS)]
                history += [wolfe_dict(t, e) for e in wev if e.bar_time >= seed_from]
            else:
                history += [wolfe_dict(t, e) for e in wnew]
            if wnew:
                found_w[t] = wnew
        state[t] = df.index[-1].isoformat()

        close = float(df["close"].iloc[-1])
        prev = float(df["close"].iloc[-3]) if len(df) > 2 else close   # ~1 торговый день назад
        k = s["track_last"] or None
        fresh_from = len(df) - 2          # «новый» = сформировался за последние 2 свечи (≈ торговый день)
        obs = [ob_dict(o, close, o.detected_idx >= fresh_from) for o in bulls + bears]
        snap_rows.append(dict(ticker=t, close=round(close, 4), chg=round((close / prev - 1) * 100, 2),
                              bar_time=df.index[-1].isoformat(), obs=obs, oi=options.oi_of(LAST_OI, t)))

    if s.get("rsidiv"):                               # дивергенция RSI — отдельно, только крупные ETF
        try:
            history += scan_div(s, state, div_seed, found_d, progress, stock_bars=bars)
        except Exception as e:                       # ETF не должны ломать проверку акций
            log.warning("дивергенция RSI: %s", e)

    if oi_min and found:                              # OB — только акции с большим OI опционов
        before = len(found)
        found = {t: evs for t, evs in found.items() if options.passes(LAST_OI, t, oi_min)}
        log.info("фильтр OI ≥ %d: акций с сигналами OB %d → %d", oi_min, before, len(found))
    global LAST_TM
    LAST_TM = {}
    for t, evs in found.items():                       # Time Machine: оценка каждого сигнала (не ломает рассылку)
        for e in evs:
            if e.type not in ("formed", "touched"):
                continue
            try:
                tm = trader.evaluate_signal(bars[t], det.get(t, []), event_dict(t, e))
            except Exception as ex:
                log.warning("Time Machine %s: %s", t, ex)
                tm = None
            if tm:
                LAST_TM[tm_key(t, e)] = tm
    if not found and not found_w and not found_d:
        log.info("новых сигналов нет")
    elif deliver:
        deliver(found, found_w, found_d)
    else:
        if found:
            send(build_message(found, oi_min), s, dry)
        if found_w:
            send(build_wolfe_message(found_w), s, dry)
        if found_d:
            send(build_div_message(found_d), s, dry)
    save_state(state)
    if wolfe_seed:
        WOLFE_SEEDED_FILE.write_text(json.dumps({"seeded": pd.Timestamp.now(tz=data.ET).isoformat()}))
    if div_seed:
        DIV_SEEDED_FILE.write_text(json.dumps({"seeded": pd.Timestamp.now(tz=data.ET).isoformat()}))
    if smc_seed:
        SMC_SEEDED_FILE.write_text(json.dumps({"seeded": pd.Timestamp.now(tz=data.ET).isoformat()}))

    STATE_FILE.parent.mkdir(exist_ok=True)
    SNAPSHOT_FILE.write_text(json.dumps(dict(
        updated=pd.Timestamp.now(tz=data.ET).isoformat(), settings={k: v for k, v in s.items()
                                                                  if k not in ("token", "chat_id")},
        rows=snap_rows), ensure_ascii=False))
    if history:
        history.sort(key=lambda r: r["bar_time"])
        with HISTORY_FILE.open("a", encoding="utf-8") as f:
            for r in history:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        lines = HISTORY_FILE.read_text(encoding="utf-8").splitlines()
        if len(lines) > HISTORY_MAX:                      # не даём файлу расти бесконечно
            HISTORY_FILE.write_text("\n".join(lines[-HISTORY_MAX:]) + "\n", encoding="utf-8")
    log.info("волн Вульфа: %d, дивергенций RSI: %d", sum(len(v) for v in found_w.values()),
             sum(len(v) for v in found_d.values()))
    return sum(len(v) for v in found.values()) + sum(len(v) for v in found_w.values()) + \
        sum(len(v) for v in found_d.values())


def next_run(now: pd.Timestamp, delay_min: int) -> pd.Timestamp:
    """Ближайшее закрытие 4H свечи (13:30 или 16:00 ET, пн–пт) + задержка."""
    day = now.normalize()
    for d in range(0, 8):
        base = day + pd.Timedelta(days=d)
        for _, hm in nyse.bars(base.date()):
            t = base + pd.Timedelta(hours=hm[0], minutes=hm[1] + delay_min)
            if t > now:
                return t
    raise RuntimeError("unreachable")


def loop(s: dict) -> None:
    send("🤖 Бот ордер-блоков запущен. Проверка после закрытия каждой 4H свечи "
         "(13:30 и 16:00 по Нью-Йорку).", s)
    while True:
        now = pd.Timestamp.now(tz=data.ET)
        nxt = next_run(now, s["delay_min"])
        log.info("следующая проверка: %s ET", nxt.strftime("%a %d.%m %H:%M"))
        while pd.Timestamp.now(tz=data.ET) < nxt:     # короткие сны — переживает сон ноутбука
            time.sleep(30)
        try:
            n = run_once(s)
            log.info("сигналов: %d", n)
        except Exception as e:
            log.exception("ошибка проверки: %s", e)
            send(f"⚠️ Ошибка проверки: {html.escape(str(e))[:500]}", s)


def status(ticker: str, s: dict) -> None:
    ticker = ticker.upper()
    df = data.update_bars([ticker])[ticker]
    events, bulls, bears = detect(df, s["length"], s["mitigation"], s["track_last"])
    last = df.iloc[-1]
    print(f"{ticker}: последняя 4H свеча {df.index[-1]:%d.%m %H:%M} ET, закрытие {last.close:.2f}")
    for name, obs in (("Бычьи (поддержка)", bulls), ("Медвежьи (сопротивление)", bears)):
        print(f"\n{name}:")
        for ob in obs[: s["track_last"] or None]:
            print(f"  {ob.btm:.2f} – {ob.top:.2f}   свеча {ob.ob_time:%d.%m.%Y %H:%M}")
    print("\nПоследние события:")
    for e in events[-8:]:
        print(f"  {e.bar_time:%d.%m %H:%M}  {e.type:9} {e.ob.side}  {e.ob.btm:.2f}–{e.ob.top:.2f}")


def main():
    load_env(BASE / ".env")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout),
                                  logging.FileHandler(BASE / "bot.log", encoding="utf-8")])
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    p = argparse.ArgumentParser()
    p.add_argument("--once", action="store_true")
    p.add_argument("--dry", action="store_true")
    p.add_argument("--status")
    p.add_argument("--chat-id", action="store_true")
    p.add_argument("--test", action="store_true")
    a = p.parse_args()
    s = settings()

    if a.chat_id:
        for u in tg("getUpdates", s["token"]):
            m = u.get("message") or u.get("channel_post") or {}
            ch = m.get("chat", {})
            print(ch.get("id"), ch.get("type"), ch.get("title") or ch.get("username") or ch.get("first_name"))
        return
    if a.test:
        send("✅ Тест: бот ордер-блоков на связи.", s)
        return
    if a.status:
        status(a.status, s)
        return
    if a.once:
        run_once(s, a.dry)
        return
    loop(s)


if __name__ == "__main__":
    main()
