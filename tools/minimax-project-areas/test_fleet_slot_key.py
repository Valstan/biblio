# -*- coding: utf-8 -*-
"""Приёмка: место в реестре — один ключ на полосу (живой случай 04.12).

Симптом: одна полоса брала место ДВУМЯ ключами - «KARMAN» (имя раздела
КАРМАНА, им берёт воркер) и «karman» (область, им берёт каркас). Две записи
в реестре => место считалось дважды:
  * при 4 живых агентах «свободных мест» показывало 0 (потолок 6, D-266/D-267);
  * при 5 живых второй бросок (каркас) отказывал => ШЕСТОЙ АГЕНТ НЕ ПОДНИМАЛСЯ
    НИКОГДА: потолок 6 работал как 5.

Проверяем на настоящем модуле `fleet_slots`; FLEET_HOME - во временный
каталог (живая машина не страдает), живые сессии - подставные.

Запуск: python3 tools/minimax-project-areas/test_fleet_slot_key.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAROUSEL = HERE / "carousel"

#: Подставные живые сессии: пять агентов на машине.
FAKE_LIVE = {"brain2": ["a", "b", "c"], "trener": ["d", "e"]}


def load_slots(tmp: Path):
    """`fleet_slots` с отдельным FLEET_HOME (живая машина не тронута)."""
    os.environ["FLEET_HOME"] = str(tmp)
    spec = importlib.util.spec_from_file_location(
        "fleet_slots_key_under_test", str(CAROUSEL / "fleet_slots.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.live_by_area = lambda: dict(FAKE_LIVE)
    return mod


def main() -> int:
    failures = []

    def check(cond, message):
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    with tempfile.TemporaryDirectory() as tmp:
        slots = load_slots(Path(tmp))
        slots.set_cap(6)

        # 1) полоса берёт место дважды (раздел и область) - одна запись
        check(slots.claim("KARMAN", area="karman", circle=True),
              "воркер взял место")
        check(slots.claim("karman", area="karman"),
              "каркас взял место (своё место не считается)")
        check(len(slots.claims()) == 1,
              "одна полоса - одна запись в реестре (сейчас %d)" % len(slots.claims()))

        # 2) при 5 живых второй бросок проходит: потолок 6 - это 6, а не 5
        check(slots.claim("KARMAN", area="karman", circle=True),
              "при 5 живых второй бросок той же полосы проходит")
        check(len(slots.claims()) == 1,
              "повторный бросок той же полосы не плодит записи (%d)" % len(slots.claims()))

        # 3) отпуск места не зависит от написания
        slots.release("karman")
        check(len(slots.claims()) == 0,
              "место отпущено по названию области")

        # 4) разные полосы не сливаются
        # (живых - один: иначе потолок 6 занят и вторую полосу взять нельзя)
        slots.live_by_area = lambda: {"brain2": ["a"]}
        slots.claim("KARMAN", area="karman")
        slots.claim("kazan", area="kazanskaya")
        check(len(slots.claims()) == 2,
              "разные полосы - разные записи (%d)" % len(slots.claims()))

        # 5) старая машина: две записи разного написания схлопываются в одну
        now = time.time()
        legacy = {"version": 1, "claims": {
            "KARMAN": {"ts": now, "area": "karman", "pid": 1, "reserved": False},
            "karman": {"ts": now, "area": "karman", "pid": 1, "reserved": False},
        }}
        slots.SLOTS_FILE.write_text(json.dumps(legacy), encoding="utf-8")
        check(len(slots.claims()) == 1,
              "старые записи разного написания схлопываются в одну (%d)"
              % len(slots.claims()))

    if failures:
        print("итог: %d FAIL" % len(failures))
        return 1
    print("итог: все проверки пройдены")
    return 0


if __name__ == "__main__":
    sys.exit(main())
