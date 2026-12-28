#!/usr/bin/env python3
"""MiniGen: статус сторожа TokenHarbor в DeepSeek Harness (DSH).

Сам сторож живёт внутри DSH как плагин @local/minigen-tokenharbor-watch:
он ловит turn/end с ошибкой лимита TokenHarbor, берёт у КАРМАНа свободный
аккаунт с неисчерпанным лимитом, меняет ключ в том провайдере, который
работал в упавшем ходе, и шлёт «продолжай» в сессию.
Этот скрипт — только чтение состояния и хвоста лога (без секретов).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

STATE = Path.home() / ".minigen" / "dsh-tokenharbor-watch.json"
LOG = Path.home() / ".minigen" / "dsh-tokenharbor-watch.log"


def _iso(ms: int | None) -> str:
    if not ms:
        return "—"
    return dt.datetime.fromtimestamp(ms / 1000).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")


def main() -> int:
    ap = argparse.ArgumentParser(description="Статус сторожа TokenHarbor в DSH")
    ap.add_argument("--log", type=int, default=12, help="сколько последних строк лога показать")
    args = ap.parse_args()
    if not STATE.exists():
        print(f"Состояние не найдено: {STATE}")
        print("Плагин ещё не запускался или DSH не перезапущен после установки.")
        return 1
    data = json.loads(STATE.read_text(encoding="utf-8"))
    providers = data.get("providers") or {}
    print("== Сторож TokenHarbor в DSH ==")
    print(f"Состояние: {STATE}")
    print(f"Провайдеров под управлением: {len(providers)}")
    if providers:
        for pid, p in sorted(providers.items()):
            print(
                f"  {pid}: аккаунт #{p.get('accountId', '—')} "
                f"({p.get('accountName') or '—'}), "
                f"подмена {_iso(p.get('lastSwapAt'))}, "
                f"причина {p.get('lastOutcome') or '—'}"
            )
    else:
        print("  (пока ни один провайдер не переключался)")
    print(f"Обработано остановок: {len(data.get('handled') or {})}")
    print(f"Последняя ошибка: {data.get('lastError') or '—'}")
    print(f"Лог: {LOG}")
    if args.log > 0 and LOG.exists():
        lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-args.log:]
        print("--- хвост лога ---")
        for line in lines:
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
