"""Разослать инструкцию (docs_tg/guide.html, части разделены строкой =====) всем подписчикам бота.
Запуск только вручную: .github/workflows/send_guide.yml. Без --send — только проверка: части и число подписчиков."""
import argparse
import os
import sys
from pathlib import Path

import tg


def parts() -> list:
    t = (Path(__file__).resolve().parent / "docs_tg" / "guide.html").read_text(encoding="utf-8")
    return [p.strip() for p in t.split("=====\n")]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--send", action="store_true")
    a = ap.parse_args()
    ps = parts()
    assert all(len(p) < 4000 for p in ps)
    subs = tg.load()["subs"]
    print(f"частей {len(ps)}, подписчиков {len(subs)}")
    if a.send:
        ok = sum(bool(tg.send_parts(os.environ["TELEGRAM_TOKEN"], cid, sub, ps)) for cid, sub in subs.items())
        print(f"дошло полностью: {ok} из {len(subs)}")
        sys.exit(ok != len(subs))
