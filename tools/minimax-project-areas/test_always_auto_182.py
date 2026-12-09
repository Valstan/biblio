# -*- coding: utf-8 -*-
r"""Приёмка: «Всегда автомат» — автомат аккаунтов нельзя выключить (промт
КАРМАНА #182).

Зачитка владельца (27.11): ручного режима в «МиниГене» больше не нужно —
МиниГен всегда сам перелогинивает аккаунты.

⚠️ **Переписано 08.12.2026** (рефакторинг основной версии). Прежняя приёмка
проверяла ещё и то, что колонки «Режим» в списке областей нет, и что в окне
нет кнопки переключателя. Экрана «Агенты» больше нет (работа с нитками
вырезана), и переключателя автомата в новом окне нет тоже — **поэтому
проверять нечего**. Само **правило** живёт: области всегда в автомате.

Проверяем на живом коде (мост + ядро), а не глазами:

1. **сохранённое состояние приводится к автомату**: `state.enforce_autoheal()`
   переключает область с выключенным автоматом на включённый и пишет конфиг;
2. **мост приводит области к автомату при старте** (обновление ⇒ приведение);
3. **в реестре команд нет ни одной, что выключает автомат** — и в коде нет
   ни одного места, пишущего `autoheal = False`;
4. **в списке областей автомат всегда включён**, даже если в конфиге он был
   выключен.

⚠️ Конфиг областей — **локальная вещь компьютера** (`C:\Users\valstan\bin`),
поэтому приёмка работает на **временном** конфиге и никогда не трогает боевой.

Запуск: python3 tools/minimax-project-areas/test_always_auto_182.py
"""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
GUI = HERE.parent / "minigen-gui"
BRIDGE = GUI / "bridge"

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(BRIDGE))


def read(path: pathlib.Path) -> str:
    return path.read_text(encoding="utf-8")


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    import minigen_state as state

    print("1) сохранённое состояние приводится к автомату")
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        core = state.load_daemons()["core"]
        old_config = core.CONFIG
        core.CONFIG = root / "mcode-project-areas.json"
        try:
            core.CONFIG.write_text(json.dumps({"projects": [
                {"slug": "выключен", "autoheal": False},
                {"slug": "включён", "autoheal": True},
            ]}, ensure_ascii=False), encoding="utf-8")
            fixed = state.enforce_autoheal()
            check("выключен" in fixed, "выключенный автомат не включился: %s" % fixed)
            check("включён" not in fixed, "уже включённый автомат тронут: %s" % fixed)
            saved = json.loads(core.CONFIG.read_text(encoding="utf-8"))
            for project in saved.get("projects") or []:
                check(bool(project.get("autoheal")),
                      "в сохранённом состоянии автомат выключен: %s" % project)
            check(not state.enforce_autoheal(), "повторный проход что-то тронул")
        finally:
            core.CONFIG = old_config

    print("2) мост приводит области к автомату при старте")
    bridge_src = read(BRIDGE / "minigen_bridge.py")
    check("enforce_autoheal()" in bridge_src,
          "мост не приводит области к автомату при старте")

    print("3) выключить автомат нечем")
    import minigen_bridge as bridge_mod

    handlers = bridge_mod.Bridge.__new__(bridge_mod.Bridge)._build_handlers()
    for cmd in handlers:
        check("autoheal" not in cmd,
              "в реестре есть команда про автомат: %s" % cmd)
    for path in sorted(BRIDGE.glob("*.py")):
        text = read(path)
        check('"autoheal": False' not in text.replace("'", '"'),
              "кто-то пишет autoheal=False: %s" % path.name)
        check("autoheal = False" not in text,
              "кто-то пишет autoheal = False: %s" % path.name)

    print("4) в списке областей автомат всегда включён")
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        core = state.load_daemons()["core"]
        old_config = core.CONFIG
        core.CONFIG = root / "mcode-project-areas.json"
        try:
            core.CONFIG.write_text(json.dumps({"projects": [
                {"slug": "выключен", "autoheal": False},
            ]}, ensure_ascii=False), encoding="utf-8")
            areas = state.areas_state({"core": core})
            check(bool(areas) and all(item.get("autoheal") for item in areas),
                  "в списке областей автомат выключен: %s" % areas)
        finally:
            core.CONFIG = old_config

    if failures:
        print("❌ приёмка «всегда автомат» (#182): FAIL (%d)" % len(failures))
        for item in failures:
            print("   - " + item)
        return 1
    print("✅ приёмка «всегда автомат» (#182): PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
