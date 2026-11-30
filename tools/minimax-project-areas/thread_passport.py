# -*- coding: utf-8 -*-
"""Восстановить паспорт нитки, когда перенос пришёл только заголовком.

Живой случай 30.11 (повторялось четырежды за сутки: 10:16 → 15:01 → 15:23 →
16:00): перенос сессии доставляет текст запроса **через командную строку**, а
`mcode.cmd` — это .cmd-шим, поэтому cmd.exe режет позиционный аргумент по
первому переводу строки. Новая сессия получала только «ПАСПОРТ НИТКИ (перенос
сессии):» — 31 знак, а тела паспорта не было.

Тело паспорта при этом **не теряется**: оно лежит в живой базе на диске
машины (`%LOCALAPPDATA%\\minigen-gui\\thread-passports.json`, вне репозитория —
D-038). Этот инструмент читает её и печатает паспорт целиком — тем же
текстом, каким его получила бы новая сессия.

⚠️ Зачем отдельный инструмент, если есть `minimax-sessionwatch.py passport`:
сторож на машине может быть старым (правка не раскатана), а этот файл лежит
**в дереве репозитория** и работает сразу, без раскатки. Поэтому он и есть
то, что чинит боль прямо сейчас: нитка восстанавливается тем же часом.

Запуск:
    python tools/minimax-project-areas/thread_passport.py --list
    python tools/minimax-project-areas/thread_passport.py --latest
    python tools/minimax-project-areas/thread_passport.py biblio::feat/rollout-live-check
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import minigen_thread as thread  # noqa: E402


def _stamp(value: object) -> str:
    """Время обновления паспорта — читаемо."""
    try:
        ms = int(value or 0)
    except (TypeError, ValueError):
        return "—"
    if ms <= 0:
        return "—"
    import datetime
    when = datetime.datetime.fromtimestamp(ms / 1000.0)
    return when.strftime("%d.%m %H:%M")


def pick(threads: dict, wanted: str) -> tuple[str, dict]:
    """Найти нитку: по id (можно начало id) либо последняя обновлённая."""
    if wanted:
        if wanted in threads:
            return wanted, threads[wanted]
        for key, value in sorted(threads.items(),
                                 key=lambda kv: int(kv[1].get("updated_at") or 0),
                                 reverse=True):
            if key.startswith(wanted):
                return key, value
        return "", {}
    best_key, best = "", {}
    for key, value in threads.items():
        stamp = int((value or {}).get("updated_at") or 0)
        if stamp >= int((best or {}).get("updated_at") or 0):
            best_key, best = key, value or {}
    return best_key, best


def main(argv: list[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("-")]
    flags = [a for a in argv[1:] if a.startswith("-")]
    threads = thread.load_passports()
    if not threads:
        print("паспортов нет: %s" % thread.passport_path())
        print("бывает: файл ещё не создан — паспорт пишет сторож при переносе нитки.")
        return 2

    if "--list" in flags:
        print("=== паспорта ниток (%s) ===" % thread.passport_path())
        for key, value in sorted(threads.items(),
                                 key=lambda kv: int(kv[1].get("updated_at") or 0),
                                 reverse=True):
            value = value or {}
            print("  %-44s %-12s %s" % (key, _stamp(value.get("updated_at")),
                                        value.get("branch") or "—"))
        return 0

    wanted = args[0] if args else ""
    key, passport = pick(threads, wanted)
    if not passport:
        print("паспорт нитки не найден: %s" % (wanted or "последний"))
        print("список ниток: python tools/minimax-project-areas/thread_passport.py --list")
        return 2

    print(thread.passport_text(passport))
    body = thread.passport_file(key)
    print("\nНита: %s" % key)
    print("Файл паспортов: %s" % thread.passport_path())
    if body.is_file():
        print("Тело паспорта файлом: %s" % body)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
