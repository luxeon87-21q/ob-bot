"""Команды и кнопки настроек бота."""
import json

import pytest

import tg


@pytest.fixture
def bot(tmp_path, monkeypatch):
    monkeypatch.delenv("TG_STATE_KEY", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.setattr(tg, "SETTINGS_FILE", tmp_path / "tg.json")
    monkeypatch.setattr(tg, "ENC_FILE", tmp_path / "tg.enc")
    monkeypatch.setattr(tg, "LEGACY_CHAT_FILE", tmp_path / "chat_id")
    tg.SETTINGS_FILE.write_text(json.dumps({"offset": 0, "owner": "1", "subs": {"1": {"only_new": True}}}))
    q, calls = [], []

    def api(tok, method, **p):
        if method == "getUpdates":
            assert "callback_query" in p["allowed_updates"]
            return [u for u in q if u["update_id"] >= (p.get("offset") or 0)]
        calls.append((method, p))

    monkeypatch.setattr(tg, "api", api)

    def do(text=None, data=None, cid=1):
        calls.clear()
        n, chat = len(q) + 1, {"id": cid, "type": "private"}
        q.append({"update_id": n, "message": {"chat": chat, "text": text}} if text else
                 {"update_id": n, "callback_query": {"id": "q", "data": data, "message": {"message_id": 9, "chat": chat}}})
        return tg.process_updates("x")["subs"].get(str(cid)), list(calls)
    return do


def buttons(p):
    return [b for row in p["reply_markup"]["inline_keyboard"] for b in row]


def test_command_reply_is_short(bot):
    sub, [(m, p)] = bot("/smc")
    assert sub["smc"] is False and m == "sendMessage"
    assert "SMC: выключен" in p["text"] and len(p["text"]) < 60
    assert [b["text"] for b in buttons(p)] == ["Включить", "⚙️ Все настройки"]
    sub, c = bot(data=buttons(p)[0]["callback_data"])
    assert sub["smc"] is True and [m for m, _ in c] == ["answerCallbackQuery", "editMessageText"]
    assert "SMC: включён" in c[1][1]["text"]


@pytest.mark.parametrize("cmd,key", [(c, k) for c, k in tg.BY_CMD.items()])
def test_every_command_toggles(bot, cmd, key):
    assert bot(cmd)[0][key] is False and bot(cmd)[0][key] is True


def test_settings_buttons(bot):
    _, [(_, p)] = bot("/settings")
    data = [b["callback_data"] for b in buttons(p)]
    assert all(len(d.encode()) <= 64 for d in data) and [f"set:{k}:0" for k in tg.BY_KEY] == data[:len(tg.FEATURES)]
    sub, c = bot(data="set:wolfe:0")
    assert sub["wolfe"] is False and "❌ 🌊" in c[1][1]["text"]
    assert bot(data="set:wolfe:0")[0]["wolfe"] is False            # двойное нажатие не включает обратно
    assert bot(data="touch:1")[0]["only_new"] is False


def test_risk_buttons(bot):
    _, [(_, p)] = bot("/risk")
    assert "risk:500" in [b["callback_data"] for b in buttons(p)]
    sub, c = bot(data="risk:500")
    assert sub["risk"] == 500 and "$500" in c[1][1]["text"] and "<b>" not in c[0][1]["text"]
    assert "risk" not in bot(data="risk:0")[0] and bot("/risk 300")[0]["risk"] == 300


def test_bad_presses(bot):
    before = bot("/settings")[0]
    for d in ("set:offset:1", "set:risk:1", "risk:-5", "risk:99999999", "junk", ""):
        assert bot(data=d)[0] == before
    sub, c = bot(data="set:smc:0", cid=77)                          # не подписан
    assert sub is None and [m for m, _ in c] == ["answerCallbackQuery"]


def test_loop_restarts_on_new_code(bot, monkeypatch):
    codes = iter(["a", "a", "b"])
    t = iter(range(0, 10 ** 6, 400))
    runs = []
    monkeypatch.setattr(tg, "_code", lambda: next(codes))
    monkeypatch.setattr(tg, "_git", lambda *a: True)
    monkeypatch.setattr(tg.time, "time", lambda: next(t))
    monkeypatch.setattr(tg, "process_updates", lambda *a, **k: runs.append(1))
    monkeypatch.setattr(tg, "LAST_UPDATES", 0)
    import scheduler
    monkeypatch.setattr(scheduler.Scheduler, "tick", lambda self: None)
    tg.loop("x", 10 ** 4)
    assert len(runs) == 1
