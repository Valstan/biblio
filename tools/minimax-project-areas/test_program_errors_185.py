# -*- coding: utf-8 -*-
"""Приёмка: свои критические ошибки программы видны владельцу (промт КАРМАНА #185).

Заказ владельца (промт #185, 28.11): программа должна ловить **свои**
критические ошибки и показывать их — в ящике отчётов, а владельцу — в окне.

⚠️ **Переписано 08.12.2026** (рефакторинг основной версии). Прежняя приёмка
проверяла, что ошибка уходит **задачей встроенной нейросети** «Управляющий», и
перебирала шаги «правка кода → ветка → PR → обновление». Встроенной нейросети
больше нет (работа с нитками вырезана), и этих шагов нет тоже.

⚠️ Осталось **правило, а не канал доставки**:

1. **критический сбой попадает в ящик отчётов** видом `crash`;
2. **в списке ошибок — только критические**: отказ сети, отказ вендора и чужие
   сессии остаются обычными отчётами и в список не попадают;
3. **отпечаток нормализован**: «попытка 3» и «попытка 4» — одна и та же ошибка
   (иначе владелец увидел бы двадцать одинаковых строк);
4. **источник назван прямо**: «ошибка программы МиниГен» — это чинить код
   программы; «вывод сессии агента» — это не ошибка программы;
5. **словарь видов и источников один**: ядро и мост (приёмка сверяет).

Запуск: python3 tools/minimax-project-areas/test_program_errors_185.py
"""
from __future__ import annotations

import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
GUI = HERE.parent / "minigen-gui"
BRIDGE = GUI / "bridge"

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(BRIDGE))


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    import minigen_core as core_mod
    import minigen_errors as errors_mod

    class FakeCore:
        """Ядро, которое пишет отчёты в список (как настоящее — в jsonl)."""

        def __init__(self) -> None:
            self.written: list[tuple] = []

        def report(self, level: str, kind: str, text: str, area: str = "",
                   source: str = "") -> None:
            self.written.append((level, kind, text, area, source))

        def report_crash(self, text: str, area: str = "",
                         source: str = errors_mod.SOURCE_PROGRAM) -> None:
            self.written.append(("error", errors_mod.KIND_CRASH, text, area, source))

        def reports(self, limit: int = 50, level: str = "",
                    since_ms: int = 0) -> list:
            out = []
            for level_, kind, text, area, source in reversed(self.written):
                if level and level_ != level:
                    continue
                out.append({"level": level_, "kind": kind, "text": text,
                            "area": area, "source": source})
            return out[:limit]

    print("1) критический сбой попадает в ящик отчётов видом crash")
    core = FakeCore()
    errors_mod.report_crash(core, "TypeError: не знаю, что делать")
    check(len(core.written) == 1, "отчёт не записан: %s" % core.written)
    check(core.written and core.written[0][1] == errors_mod.KIND_CRASH,
          "вид отчёта не crash: %s" % (core.written[:1],))

    print("2) в списке ошибок — только критические")
    core = FakeCore()
    core.report("error", "net", "сеть недоступна")
    core.report("warning", "info", "вендор ответил медленно")
    core.report("info", "agent", "вывод чужой сессии")
    errors_mod.report_crash(core, "TypeError: сбой программы")
    listed = errors_mod.view(core)
    check(len(listed) == 1, "в списке не только сбои: %s" % listed)
    check(listed and "сбой программы" in str(listed[0].get("text")),
          "в списке не тот отчёт: %s" % (listed[:1],))

    print("3) отпечаток нормализован: числа не делают ошибку новой")
    one = errors_mod.fingerprint({"kind": "crash", "text": "нет ответа, попытка 3"})
    two = errors_mod.fingerprint({"kind": "crash", "text": "нет ответа, попытка 4"})
    three = errors_mod.fingerprint({"kind": "crash", "text": "совсем другая ошибка"})
    check(one == two, "числа не сглажены: %s != %s" % (one, two))
    check(one != three, "разные ошибки с одинаковым отпечатком")

    print("4) источник назван прямо")
    check(errors_mod.source_of({"source": "minigen"}) == "minigen",
          "источник программы не назван")
    check(errors_mod.source_of({"source": "agent"}) == "agent",
          "источник чужой сессии не назван")
    check(errors_mod.source_of({}) == errors_mod.SOURCE_PROGRAM,
          "пустой источник не подставляется")

    print("5) словарь видов и источников один: ядро и мост")
    check(errors_mod.KIND_CRASH == core_mod.KIND_CRASH,
          "вид crash в ядре и мосте разошёлся: %s != %s"
          % (core_mod.KIND_CRASH, errors_mod.KIND_CRASH))
    check(errors_mod.SOURCE_PROGRAM == core_mod.SOURCE_PROGRAM,
          "источник программы в ядре и мосте разошёлся")

    print("6) окно получает список ошибок (команда errors.list)")
    import minigen_bridge as bridge_mod

    bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
    bridge.core = FakeCore()
    bridge.core.report_crash("TypeError: сбой программы")
    result = bridge.cmd_errors_list({})
    check(isinstance(result.get("errors"), list), "команда не отдала список: %s" % result)
    check(len(result.get("errors") or []) == 1,
          "в списке ошибок пусто: %s" % result)

    if failures:
        print("❌ приёмка «свои критические ошибки» (#185): FAIL (%d)" % len(failures))
        for item in failures:
            print("   - " + item)
        return 1
    print("✅ приёмка «свои критические ошибки» (#185): PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
