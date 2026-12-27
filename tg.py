"""
Telegram-бот: подписчики, их команды и рассылка сигналов.

Бот открыт для всех. Команды (в личку боту):
  /start, /stop — подписаться и отписаться
  /settings     — кнопки: что присылать и риск на сделку
  /earnings     — отчёты, которые играются сегодняшними опционами (earnings.py)
  /fund TICKER  — карточка компании: выручка, маржа, EPS по кварталам (fundamentals.py)
  /risk 500     — своя сумма риска для «Хаммера»
Команды отдельных функций (/smc, /hammer, /wolfe… — список FEATURES) переключают их и отвечают одной строкой;
/only_new и /all — ордер-блоки без первого касания и с ним.

Подписчики хранятся в cache/tg_settings.enc — зашифрованно (Fernet, ключ в переменной
TG_STATE_KEY = секрет GitHub). Внутри тот же JSON:
  {"offset": 123, "owner": "<chat_id владельца>",
   "subs": {"<chat_id>": {"only_new": true, "ob": true, "wolfe": true, "name": "Denis", "since": "2026-09-25"}}}
Репозиторий публичный, поэтому открытый cache/tg_settings.json в git больше не попадает
(.gitignore). Без ключа (локальный запуск) используется открытый файл; в GitHub Actions
без ключа сохранение запрещено, чтобы не потерять подписчиков.

Файл пишет только задача telegram.yml (раз в 10 минут); проверка акций его лишь читает.
"""
from __future__ import annotations

import json
import re
import logging
import os
import sys
import time
from datetime import date
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
SETTINGS_FILE = BASE / "cache" / "tg_settings.json"      # открытый: только локально / для миграции
ENC_FILE = BASE / "cache" / "tg_settings.enc"           # зашифрованный: хранится в git
LEGACY_CHAT_FILE = BASE / "cache" / "chat_id"
SITE_URL = "https://luxeon87-21q.github.io/ob-bot/"
log = logging.getLogger("ob_bot.tg")

# что бот присылает: ключ настройки, значок, короткое имя (кнопка), «включён / включена…», пояснение, команды
FEATURES = [
    ("ob", "📦", "Ордер-блоки", "ы", "новые бычьи зоны на 4H", ("/ob",)),
    ("smc", "🎯", "SMC", "", "вход на возврате к пробою 4H", ("/smc",)),
    ("wolfe", "🌊", "Волны Вульфа", "ы", "бычьи, на 4H", ("/wolfe", "/вульф")),
    ("rsidiv", "📈", "Дивергенция RSI", "а", "разворот вверх на 4H", ("/rsi", "/дивергенция")),
    ("ma200", "📍", "Касание 200-й", "о", "цена у средней за 200 дней или недель", ("/ma200",)),
    ("hammer", "🔨", "Хаммер", "", "бабочка: сигнал и цена входа", ("/hammer", "/хаммер")),
    ("samurai", "🗡", "Самурай", "", "продажа путов, 2 раза в день", ("/samurai", "/самурай")),
    ("season", "📅", "Сезонность", "а", "по понедельникам и пятницам", ("/season", "/сезон")),
    ("earnings", "📊", "Отчёты", "ы", "опционы под отчёты, раз в день", ("/earnings_daily",)),
    ("market", "🧭", "Рынок", "", "общая картина, раз в день", ("/market", "/рынок")),
    ("journal", "📒", "Журнал", "", "итоги всех идей, по субботам", ("/journal", "/журнал")),
]
BY_KEY = {f[0]: f for f in FEATURES}
BY_CMD = {c: f[0] for f in FEATURES for c in f[5]}
RISKS = (100, 250, 500, 1000)

# меню Telegram — только главное; команды отдельных функций (/smc, /hammer…) тоже работают
COMMANDS = [
    {"command": "settings", "description": "Настройки: что присылать, риск на сделку"},
    {"command": "earnings", "description": "Отчёты сегодня: заложенный ход против истории"},
    {"command": "fund", "description": "Компания: выручка, маржа, EPS — /fund AMD"},
    {"command": "stop", "description": "Отписаться от всего"},
]


# ---------------------------------------------------------------- хранение
def _fernet():
    key = os.environ.get("TG_STATE_KEY", "").strip()
    if not key:
        return None
    from cryptography.fernet import Fernet
    return Fernet(key.encode())


def _read_raw() -> str | None:
    """Текст настроек: из зашифрованного файла (если есть ключ), иначе из открытого."""
    if ENC_FILE.exists():
        f = _fernet()
        if f is None:
            if SETTINGS_FILE.exists():
                return SETTINGS_FILE.read_text(encoding="utf-8")
            # без ключа зашифрованное не прочитать; пустой список подписчиков молча не возвращаем
            raise RuntimeError("cache/tg_settings.enc есть, но TG_STATE_KEY не задан")
        return f.decrypt(ENC_FILE.read_bytes().strip()).decode("utf-8")
    if SETTINGS_FILE.exists():
        return SETTINGS_FILE.read_text(encoding="utf-8")
    return None


def needs_migration() -> bool:
    """Открытый файл ещё лежит, а ключ уже есть — пора зашифровать и убрать открытый."""
    return _fernet() is not None and (SETTINGS_FILE.exists() or LEGACY_CHAT_FILE.exists())


def load() -> dict:
    raw = _read_raw()
    try:
        st = json.loads(raw) if raw else {}
    except Exception:
        st = {}
    st.setdefault("offset", 0)
    st.setdefault("subs", {})
    # миграция со старого формата (один чат: chat_id + only_new) — только один раз
    old = st.pop("chat_id", None)
    if not old and "owner" not in st and LEGACY_CHAT_FILE.exists():
        old = LEGACY_CHAT_FILE.read_text().strip()
    if old and "owner" not in st:
        old = str(old)
        st["owner"] = old
        st["subs"].setdefault(old, {"only_new": bool(st.get("only_new", True)), "name": "",
                                    "since": str(date.today())})
    st.pop("only_new", None)
    return st


def save(st: dict) -> None:
    SETTINGS_FILE.parent.mkdir(exist_ok=True)
    data = json.dumps(st, ensure_ascii=False, indent=1)
    f = _fernet()
    if f is None:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            raise RuntimeError("TG_STATE_KEY не задан в секретах GitHub — настройки не сохранены")
        SETTINGS_FILE.write_text(data, encoding="utf-8")   # локальный запуск без ключа
        return
    tmp = ENC_FILE.with_suffix(".tmp")
    tmp.write_bytes(f.encrypt(data.encode("utf-8")) + b"\n")
    tmp.replace(ENC_FILE)
    for p in (SETTINGS_FILE, LEGACY_CHAT_FILE):     # открытые копии больше не нужны
        p.unlink(missing_ok=True)


def api(token: str, method: str, **params):
    r = requests.post(f"https://api.telegram.org/bot{token}/{method}", json=params,
                      timeout=30 + int(params.get("timeout") or 0))
    j = r.json()
    if not j.get("ok"):
        raise RuntimeError(f"Telegram {method}: {j.get('description')}")
    return j["result"]


# ---------------------------------------------------------------- тексты
RISK_MAX = 1_000_000


def set_risk(sub: dict, arg: str) -> str:
    """/risk 500 — риск на одну сделку в $; /risk 0 — убрать; без числа — показать."""
    v = re.sub(r"[\s$]", "", arg)
    if not v:
        return (f"Риск на сделку: <b>${sub['risk']}</b>. Изменить — <code>/risk 300</code>, убрать — <code>/risk 0</code>" if sub.get("risk")
                else "Риск на сделку не задан. Например: <code>/risk 500</code>")
    if not re.fullmatch(r"[0-9]{1,7}", v) or int(v) > RISK_MAX:
        return "Не понял сумму. Напишите целое число долларов: <code>/risk 500</code>"
    if int(v) == 0:
        sub.pop("risk", None)
        return "✅ Риск убран: количество буду писать на 1 бабочку."
    sub["risk"] = int(v)
    return f"✅ Риск на сделку: <b>${int(v)}</b>. В сигналах «Хаммер + бабочка» количество будет под эту сумму."


def is_on(sub: dict, key: str) -> bool:
    return bool(sub.get(key, True))


def mode_text(sub: dict) -> str:
    """Настройки: одна строка на функцию."""
    out = ["⚙️ <b>Что присылает бот</b>", ""]
    for key, icon, name, _, note, _ in FEATURES:
        if key == "ob" and is_on(sub, "ob") and not sub.get("only_new", True):
            note += " и первое касание"
        out.append(f"{'✅' if is_on(sub, key) else '❌'} {icon} <b>{name}</b> — {note}")
    risk = f"<b>${sub['risk']}</b>" if sub.get("risk") else "не задан, количество — на 1 бабочку"
    return "\n".join(out + ["", f"💵 Риск на сделку (для хаммера): {risk}", "", "Нажмите кнопку, чтобы включить или выключить."])


def _btn(text: str, data: str) -> dict:
    return {"text": text, "callback_data": data}


def settings_kb(sub: dict) -> dict:
    """Кнопки настроек. В кнопке записано, что получится после нажатия, поэтому двойное нажатие
    и старое сообщение с настройками ничего не переключат наоборот."""
    b = [_btn(f"{'✅' if is_on(sub, k) else '❌'} {name}", f"set:{k}:{0 if is_on(sub, k) else 1}") for k, _, name, *_ in FEATURES]
    rows = [b[i:i + 2] for i in range(0, len(b), 2)]
    if is_on(sub, "ob"):
        touch = not sub.get("only_new", True)
        rows.append([_btn(f"{'✅' if touch else '❌'} Первое касание ордер-блока", f"touch:{0 if touch else 1}")])
    rows.append([_btn(f"💵 Риск на сделку: {'$' + str(sub['risk']) if sub.get('risk') else 'не задан'}", "risk")])
    return {"inline_keyboard": rows}


def risk_kb(sub: dict) -> dict:
    b = [_btn(("• " if sub.get("risk") == v else "") + f"${v}", f"risk:{v}") for v in RISKS]
    return {"inline_keyboard": [b[:2], b[2:], [_btn("Убрать", "risk:0"), _btn("← Назад", "menu")]]}


RISK_TEXT = ("💵 <b>Риск на сделку</b>\nСколько вы готовы потерять на одной бабочке. Бот посчитает количество под эту сумму.\n\n"
             "Выберите сумму или напишите свою: <code>/risk 300</code>")


def set_feature(sub: dict, key: str, on: bool) -> str:
    """Включить или выключить функцию; короткий ответ."""
    sub[key] = on
    _, icon, name, end, _, _ = BY_KEY[key]
    word = ("включён" if not end else "включен" + end) if on else "выключен" + end
    return f"{'✅' if on else '❌'} {icon} {name}: {word}"


def feature_kb(sub: dict, key: str) -> dict:
    on = is_on(sub, key)
    return {"inline_keyboard": [[_btn("Выключить" if on else "Включить", f"cmd:{key}:{0 if on else 1}"), _btn("⚙️ Все настройки", "menu")]]}


def touch_text(sub: dict) -> str:
    return "✅ 📦 Ордер-блоки: " + ("только новые" if sub.get("only_new", True) else "новые и первое касание")


def press(sub: dict, data: str) -> tuple:
    """Нажатие кнопки: (короткая подсказка, новый текст сообщения, новые кнопки)."""
    w = data.split(":")
    if w[0] in ("set", "cmd") and len(w) == 3 and w[1] in BY_KEY:
        tip = set_feature(sub, w[1], w[2] == "1")
        return (tip, f"<b>{tip}</b>", feature_kb(sub, w[1])) if w[0] == "cmd" else (tip, mode_text(sub), settings_kb(sub))
    if w[0] == "touch" and len(w) == 2:
        sub["only_new"] = w[1] != "1"
        return touch_text(sub), mode_text(sub), settings_kb(sub)
    if w[0] == "risk" and len(w) == 2 and w[1].isdigit():
        tip = re.sub(r"<[^>]+>", "", set_risk(sub, w[1]))
        return tip, mode_text(sub), settings_kb(sub)
    if w[0] == "risk":
        return "", RISK_TEXT, risk_kb(sub)
    return "", mode_text(sub), settings_kb(sub)


HELP = ("\n\n/settings — что присылать и риск на сделку\n/earnings — отчёты сегодня\n/fund AMD — карточка компании\n/stop — отписаться"
        "\n\n🌐 Сайт: " + SITE_URL)

WELCOME = ("✅ <b>Вы подписаны</b>\nБот ищет идеи по акциям США и присылает их после проверки рынка. "
           "Сигналы 4H приходят после закрытия свечей: ≈20:40 и 23:10 по Кишинёву, пн–пт.\n"
           "⚠️ Это не инвестиционная рекомендация.\n\n")


def earnings_text() -> str:
    """Готовый текст из последнего прогона earnings.py (без pandas — эта задача ставит только requests)."""
    try:
        res = json.loads((BASE / "cache" / "earnings.json").read_text(encoding="utf-8"))
    except Exception:
        return "📊 Данных по отчётам ещё нет — сканер считает по будням после открытия рынка.\n🌐 " + SITE_URL + "#earnings"
    msg = res.get("msg") or ("📊 Сегодня после закрытия и завтра до открытия крупных отчётов нет.\n"
                             "Вся неделя: " + SITE_URL + "#earnings")
    upd = str(res.get("updated", ""))[:16].replace("T", " ")
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        if res.get("today") != datetime.now(ZoneInfo("America/New_York")).date().isoformat():
            msg = "⚠️ <b>Сегодня сканер ещё не считал — это список прошлого прогона.</b>\n\n" + msg
    except Exception:
        pass
    return msg + (f"\n\n🕒 Данные на {upd} ET" if upd else "")


def _big(v) -> str:
    if v is None:
        return "—"
    a, s = abs(v), "−" if v < 0 else ""
    return s + (f"${a / 1e9:.2f} млрд" if a >= 1e9 else f"${a / 1e6:.1f} млн" if a >= 1e6 else f"${a / 1e3:.0f} тыс." if a >= 1e3 else f"${a:.0f}")


def _pc(x) -> str:
    return "—" if x is None else f"{x:+.1f}%".replace(".", ",")


def _cache(name: str):
    try:
        return json.loads((BASE / "cache" / name).read_text(encoding="utf-8"))
    except Exception:
        return None


def fund_text(t: str) -> str:
    """Карточка компании из cache/fund.json (без pandas)."""
    d = _cache("fund.json")
    f = (d or {}).get("tickers", {}).get(t)
    link = f"{SITE_URL}#fund/{t}"
    if not f or not f.get("q"):
        return (f"По {t} нет данных: тикера нет в списках сайта или компания не отчитывается в SEC по US GAAP."
                if d else "Данных ещё нет — сканер считает по будням после закрытия.")
    q, ttm = f["q"], f.get("ttm") or {}
    c = q[0]
    lines = [f"🏢 <b>{t}</b> — {f.get('name') or ''}",
             f"Квартал до {c['e'][8:10]}.{c['e'][5:7]}.{c['e'][:4]} ({c.get('fp') or ''}{', вычислен' if c.get('d') else ''}):",
             f"• Выручка {_big(c.get('rev'))} ({_pc(c.get('rev_yoy'))} к году назад)",
             f"• Чистая прибыль {_big(c.get('ni'))} ({_pc(c.get('ni_yoy'))}), EPS {c.get('eps') if c.get('eps') is not None else '—'} ({_pc(c.get('eps_yoy'))})",
             "• Маржа: валовая " + (f"{c['gm']:.1f}%" if c.get("gm") is not None else "—")
             + ", операционная " + (f"{c['om']:.1f}%" if c.get("om") is not None else "—")
             + ", чистая " + (f"{c['nm']:.1f}%" if c.get("nm") is not None else "—"),
             f"• За 4 квартала: выручка {_big(ttm.get('rev'))}, EPS {ttm.get('eps', '—')}"]
    hist = [f"{r['e'][5:7]}.{r['e'][2:4]}: {_big(r.get('rev'))} {_pc(r.get('rev_yoy'))}" for r in q[1:5]]
    if hist:
        lines.append("Выручка раньше: " + " · ".join(hist))
    fl = f.get("flags") or []
    if "one_off" in fl:
        lines.append("⚠️ Чистая прибыль больше операционной — внутри разовые доходы.")
    if "lag" in fl:
        lines.append("⏳ Свежий 10-Q уже подан, а чисел в базе SEC ещё нет — откройте отчёт.")
    docs = f.get("docs") or {}
    if docs.get("report"):
        lines.append(f'📄 <a href="{docs["report"]["url"]}">{docs["report"]["form"]}</a>'
                     + (f' · <a href="{docs["press"]["url"]}">пресс-релиз {docs["press"]["filed"][8:10]}.{docs["press"]["filed"][5:7]}</a>' if docs.get("press") else ""))
    lines.append(f"🌐 {link}")
    return "\n".join(lines)



# ---------------------------------------------------------------- команды
LAST_UPDATES = 0


def _on_button(token: str, subs: dict, q: dict) -> None:
    """Нажатие кнопки под сообщением: меняем настройку и само сообщение."""
    m = q.get("message") or {}
    cid = str((m.get("chat") or {}).get("id"))
    sub = subs.get(cid)
    tip, text, kb = press(sub, str(q.get("data") or "")) if sub else ("Сначала подпишитесь — /start", None, None)
    try:
        api(token, "answerCallbackQuery", callback_query_id=q["id"], text=tip[:190])
    except Exception as e:                               # старое нажатие Telegram уже не ждёт — не страшно
        log.info("answerCallbackQuery: %s", str(e).replace(token, "***"))
    if text and m.get("message_id"):
        try:
            api(token, "editMessageText", chat_id=cid, message_id=m["message_id"], text=text, parse_mode="HTML",
                disable_web_page_preview=True, reply_markup=kb)
        except Exception as e:
            if "not modified" not in str(e):
                log.warning("editMessageText …%s: %s", cid[-3:], str(e).replace(token, "***"))


def process_updates(token: str, poll: int = 0) -> dict:
    """Читает новые сообщения боту и выполняет команды подписчиков. Возвращает настройки.
    poll — сколько секунд ждать новых сообщений (long polling Telegram), 0 — забрать то, что есть."""
    global LAST_UPDATES
    LAST_UPDATES = 0
    st = load()
    if not token:
        return st
    try:
        ups = api(token, "getUpdates", offset=st["offset"] + 1 if st["offset"] else None, timeout=poll,
                  allowed_updates=["message", "my_chat_member", "callback_query"])
        LAST_UPDATES = len(ups)
    except Exception as e:
        log.warning("getUpdates: %s", e)
        return st
    subs = st["subs"]
    for u in ups:
        st["offset"] = max(st["offset"], u["update_id"])

        # пользователь заблокировал бота — убираем из рассылки
        mcm = u.get("my_chat_member")
        if mcm:
            cid = str(mcm.get("chat", {}).get("id"))
            if mcm.get("new_chat_member", {}).get("status") in ("kicked", "left"):
                subs.pop(cid, None)
            continue

        if u.get("callback_query"):
            _on_button(token, subs, u["callback_query"])
            continue

        m = u.get("message") or {}
        ch = m.get("chat") or {}
        if ch.get("type") != "private":
            continue
        cid = str(ch["id"])
        words = (m.get("text") or "").strip().split()
        cmd = words[0].split("@")[0].lower() if words else ""
        sub = subs.get(cid)
        kb = None

        arg = re.sub(r"[^A-Z0-9-]", "", words[1].upper().replace(".", "-"))[:10] if len(words) > 1 else ""
        if cmd in ("/fund", "/компания"):
            reply = fund_text(arg) if arg else "Напишите тикер: <code>/fund AMD</code>"
        elif cmd in ("/risk", "/риск"):
            if sub and len(words) == 1:
                reply, kb = RISK_TEXT, risk_kb(sub)
            else:
                reply = set_risk(sub, " ".join(words[1:])) if sub else "Сначала подпишитесь — /start"
        elif cmd == "/start":
            if not sub:
                sub = subs[cid] = {"only_new": True, "name": ch.get("first_name", ""),
                                   "since": str(date.today())}
                st.setdefault("owner", cid)
            reply, kb = WELCOME + mode_text(sub) + HELP, settings_kb(sub)
        elif cmd == "/stop":
            if sub:
                subs.pop(cid, None)
                reply = "🔕 Вы отписаны. Чтобы снова получать сигналы — /start"
            else:
                reply = "Вы и так не подписаны. Подписаться — /start"
        elif cmd in ("/earnings", "/отчёты", "/отчеты"):
            reply = earnings_text() if sub else "Сначала подпишитесь — /start"
        elif cmd in ("/only_new", "/onlynew", "/new", "/all", "/все", "/settings", "/status", "/help") or cmd in BY_CMD:
            if not sub:
                reply = "Сначала подпишитесь — /start"
            elif cmd in ("/settings", "/status", "/help"):
                reply, kb = mode_text(sub), settings_kb(sub)
            elif cmd in BY_CMD:                              # команда функции переключает её
                k = BY_CMD[cmd]
                reply, kb = f"<b>{set_feature(sub, k, not is_on(sub, k))}</b>", feature_kb(sub, k)
            else:
                sub["only_new"] = cmd not in ("/all", "/все")
                sub["ob"] = True
                reply = f"<b>{touch_text(sub)}</b>"
        elif not sub:
            reply = "Чтобы получать сигналы ордер-блоков — /start"
        else:
            reply = None                                     # обычный текст подписчика — молчим
        if reply:
            parts = chunks(reply)                            # длинный ответ (/earnings) — несколькими сообщениями
            for n, part in enumerate(parts):
                extra = {"reply_markup": kb} if kb and n == len(parts) - 1 else {}
                try:
                    api(token, "sendMessage", chat_id=cid, text=part, parse_mode="HTML",
                        disable_web_page_preview=True, **extra)
                except Exception as e:
                    log.warning("sendMessage …%s: %s", cid[-3:], str(e).replace(token, "***"))
    if ENC_FILE.exists() and _fernet() is not None:
        old_format = False
    else:
        old_format = not SETTINGS_FILE.exists() or '"subs"' not in SETTINGS_FILE.read_text(encoding="utf-8")
    if ups or old_format or needs_migration():
        save(st)
    return st


# ---------------------------------------------------------------- рассылка
def chunks(text: str, limit: int = 3900):
    out, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit:
            out.append(cur)
            cur = ""
        cur += line + "\n"
    if cur.strip():
        out.append(cur)
    return out


def broadcast(token: str, st: dict, msg_all: str, msg_new: str, msg_wolfe: str = "", msg_div: str = "") -> int:
    """Рассылает сигналы: ордер-блоки (only_new — msg_new, иначе msg_all) и отдельным
    сообщением волны Вульфа (кто их не выключил). Возвращает число подписчиков, кому всё дошло."""
    sent = 0
    for cid, sub in list(st["subs"].items()):
        texts = []
        if sub.get("ob", True):
            texts.append(msg_new if sub.get("only_new", True) else msg_all)
        if sub.get("wolfe", True):
            texts.append(msg_wolfe)
        if sub.get("rsidiv", True):
            texts.append(msg_div)
        parts = [p for t in texts if t for p in chunks(t)]
        if parts and send_parts(token, cid, sub, parts):
            sent += 1
    return sent


def broadcast_one(token: str, st: dict, text, key: str) -> int:
    """Одно сообщение всем подписчикам, у кого включена функция key (по умолчанию включена).
    text — строка или функция(подписчик) → строка, если текст у каждого свой."""
    sent = 0
    for cid, sub in list(st["subs"].items()):
        t = text(sub) if callable(text) else text
        parts = chunks(t) if t else []
        if parts and sub.get(key, True) and send_parts(token, cid, sub, parts):
            sent += 1
    return sent


def send_parts(token: str, cid: str, sub: dict, parts) -> bool:
    ok = True
    for part in parts:
        delivered = False
        for attempt in range(3):
            try:
                r = api(token, "sendMessage", chat_id=cid, text=part, parse_mode="HTML",
                        disable_web_page_preview=True)
                delivered = True
                log.info("→ подписчик …%s: сообщение %s", cid[-3:], r.get("message_id"))   # журнал публичный
                break
            except Exception as e:
                msg = str(e)
                if "blocked" in msg or "deactivated" in msg or "chat not found" in msg:
                    log.info("подписчик …%s недоступен: %s", cid[-3:], msg)
                    break
                if "Too Many Requests" in msg:
                    time.sleep(5 * (attempt + 1))
                else:
                    log.warning("sendMessage …%s: %s", cid[-3:], msg.replace(token, "***"))
                    time.sleep(1)
        ok = ok and delivered
        time.sleep(0.05)          # лимит Telegram ~30 сообщений/сек
    return ok


def set_commands(token: str) -> None:
    try:
        api(token, "setMyCommands", commands=COMMANDS)
        api(token, "setMyDescription", description=(
            "Сигналы ордер-блоков 4H по акциям США (S&P 500 и Nasdaq-100) по индикатору "
            "LuxAlgo Smart Money Concepts. Нажмите «Запустить», чтобы подписаться."))
        api(token, "setMyShortDescription",
            short_description="Сигналы ордер-блоков 4H по акциям США")
    except Exception as e:
        log.warning("setMyCommands: %s", e)


def _git(*args) -> bool:
    import subprocess
    return subprocess.run(["git", *args], cwd=BASE, capture_output=True, text=True).returncode == 0


def commit_settings() -> None:
    """Сохранить настройки подписчиков в репозиторий сразу (режим --loop)."""
    import subprocess
    _git("add", "cache/tg_settings.enc")
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=BASE).returncode == 0:
        return
    _git("commit", "-q", "-m", "Настройки Telegram [skip ci]")
    for _ in range(3):
        if _git("pull", "-q", "--rebase", "--autostash", "-X", "theirs") and _git("push", "-q"):
            return
        time.sleep(5)
    log.warning("настройки не отправлены в репозиторий — повторю при следующем изменении")


def _code() -> str:
    """Отпечаток кода, который держит в памяти эта смена."""
    import hashlib
    h = hashlib.sha256()
    for n in ("tg.py", "scheduler.py", "nyse.py", "hammer_slots.py", "smc_slots.py"):
        f = BASE / n
        h.update(f.read_bytes() if f.exists() else b"")
    return h.hexdigest()


def loop(token: str, minutes: float) -> None:
    """Бот отвечает на команды почти сразу: long polling Telegram в течение minutes минут.
    Раньше команды обрабатывались только при запуске по расписанию, а GitHub запускал его раз в несколько часов."""
    import scheduler
    sched = scheduler.Scheduler()
    end = time.time() + minutes * 60
    last_pull, code = 0.0, _code()
    while time.time() < end - 60:
        if time.time() - last_pull > 300:           # свежие данные для /earnings, /fund и т.п.
            _git("pull", "-q", "--rebase", "--autostash", "-X", "theirs")
            last_pull = time.time()
            if _code() != code:                      # вышла новая версия — заканчиваем, следующая смена стартует с ней
                log.info("код бота обновлён — перезапуск")
                return
        try:
            sched.tick()
        except Exception as e:                       # планировщик не должен мешать командам
            log.warning("планировщик: %s", e)
        try:
            process_updates(token, poll=50)
        except Exception as e:
            log.warning("обработка команд: %s", e)
            time.sleep(10)
            continue
        if LAST_UPDATES:
            commit_settings()


if __name__ == "__main__":
    import argparse
    import os
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", type=float, default=0, help="минут слушать команды без перерыва")
    a = ap.parse_args()
    tok = os.environ.get("TELEGRAM_TOKEN", "")
    set_commands(tok)
    if a.loop and tok:
        loop(tok, a.loop)
    s = process_updates(tok)
    log.info("подписчиков: %d, offset=%s", len(s["subs"]), s["offset"])
