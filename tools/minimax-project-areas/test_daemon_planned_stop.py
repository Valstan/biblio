# -*- coding: utf-8 -*-
"""Приёмка: падение демона — **правдивая** задача, а не ложная тревога.

Что было (живая машина, ночь 05→06.12.2026): демоны «сетевой сторож» и «сторож
сессий» упали (запись КАРМАНА **#1409**), а программа отправила в корзину
задачу «починить код программы» со словами «программа осталась без этой
функции». Проверили по журналу машины — это была **неправда**:

    [2026-12-06 00:04:35] ДЕМОНЫ: сетевой сторож не жил — поднял (pid 25856)
    [2026-12-06 00:04:56] ДЕМОНЫ: сторож сессий не жил — поднял (pid 9668)

Надзиратель поднял обоих через минуту ⇒ программа **не** осталась без функции.
А причины падения не знал никто: stderr демона уходил в `DEVNULL` ⇒ след был
нулевой, и задача уходила без единого слова о причине.

Три дефекта, которые чинит этот промт:

1. **Ложный текст.** Отчёт уходил ДО подъёма и всегда говорил «программа
   осталась без этой функции». Теперь отчёт уходит **после** подъёма и говорит
   правду: демон снова жив (чинить надо его код) или остался лежать (вот тогда
   программа без функции).
2. **Плановые остановки — не сбой.** Программа сама останавливает демонов
   (перезапуск контура после смены прокси, перезапуск из окна, раскатка).
   Надзиратель не отличал это от падения ⇒ ложные задачи «починить программу»
   (промты #1391, #1409, #1422). Теперь остановка **по плану** помечается
   (отметка — в файле программы: останавливает один экземпляр, замечает
   другой), и такой останов отчётом не считается.
3. **Следа не было.** stderr демона уходил в `DEVNULL` ⇒ упавший демон не
   оставлял следа. Теперь stderr демона пишется в файл, а его хвост едет
   **отдельным** отчётом рядом с отчётом о сбое: причина видна сразу, но
   текст задачи остаётся стабильным (окно повторов, промт #185).

Запуск: python3 tools/minimax-project-areas/test_daemon_planned_stop.py
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import re
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
BRIDGE = HERE.parent / "minigen-gui" / "bridge" / "minigen_daemons.py"
FAILURES: list[str] = []


def check(cond: bool, message: str) -> None:
    if cond:
        print("   [ок] " + message)
    else:
        FAILURES.append(message)
        print("   FAIL: " + message)


def load_core():
    """Подключить ядро из этого каталога (как делает программа)."""
    if str(HERE) not in sys.path:
        sys.path.insert(0, str(HERE))
    spec = importlib.util.spec_from_file_location(
        "core_under_test", str(HERE / "minigen_core.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    print("=== падение демона: правдивый отчёт, плановые остановки, след ===")

    print("1) отметка «остановили по плану» — общая для всех процессов")
    core = load_core()
    check(callable(getattr(core, "mark_daemon_planned", None)),
          "в ядре есть mark_daemon_planned")
    check(callable(getattr(core, "daemon_was_planned", None)),
          "в ядре есть daemon_was_planned")
    with tempfile.TemporaryDirectory() as tmp:
        marker = pathlib.Path(tmp) / "daemon-planned.json"
        saved_file = core.PLANNED_STOPS_FILE
        core.PLANNED_STOPS_FILE = marker
        try:
            core.mark_daemon_planned("minimax-netwatch.py")
            check(marker.is_file(), "отметка записана на диск (её читает другой процесс)")
            check(core.daemon_was_planned("minimax-netwatch.py"),
                  "свежая отметка видна как «остановили по плану»")
            check(not core.daemon_was_planned("minimax-sessionwatch.py"),
                  "чужой демон отмеченным не считается")
            # отметка **за окном** — не свежая (пишем её возрастом больше окна,
            # чтобы проверка не зависела от того, какая миллисекунда досталась)
            marks = json.loads(marker.read_text(encoding="utf-8"))
            marks["minimax-netwatch.py"] = int(
                core.now_ms() - (core.PLANNED_WINDOW + 10) * 1000)
            marker.write_text(json.dumps(marks), encoding="utf-8")
            check(not core.daemon_was_planned("minimax-netwatch.py"),
                  "отметка за окном не считается свежей")
        finally:
            core.PLANNED_STOPS_FILE = saved_file

    print("2) раскатка помечает демонов до остановки")
    rollout_src = (HERE / "minigen_rollout.py").read_text(encoding="utf-8-sig")
    stop_src = re.search(r"def stop_daemons\(.*?(?=\ndef )", rollout_src, re.S)
    stop_src = stop_src.group(0) if stop_src else ""
    check("mark_daemons_planned()" in stop_src,
          "stop_daemons помечает демонов «по плану»")
    check(stop_src.find("mark_daemons_planned()") < stop_src.find("terminate_pid("),
          "отметка ставится ДО остановки (надзиратель её увидит)")
    mark_src = re.search(r"def mark_daemons_planned\(.*?(?=\ndef )", rollout_src, re.S)
    mark_src = mark_src.group(0) if mark_src else ""
    check("mark_daemon_planned" in mark_src,
          "раскатка пользуется отметкой ядра")
    check("CLASSIC_DAEMONS" in mark_src,
          "раскатка помечает всех классических демонов")
    classic_src = re.search(r"CLASSIC_DAEMONS\s*=\s*\(.*?\)", rollout_src, re.S)
    classic_src = classic_src.group(0) if classic_src else ""
    for script in ("minimax-netwatch.py", "minimax-sessionwatch.py",
                   "minimax-autheal.py"):
        check(script in classic_src, "раскатка помечает %s" % script)

    print("3) отчёт программы — правдивый")
    bridge_src = BRIDGE.read_text(encoding="utf-8-sig")
    check("программа осталась без этой функции" in bridge_src,
          "правда про «осталась без функции» — в коде есть")
    check("снова жив" in bridge_src,
          "правда про «демон снова жив» — в коде есть")
    check('_report_crash("демон' not in bridge_src,
          "отчёту больше не передают готовый текст (текст зависит от исхода)")
    text_src = re.search(r"def _crash_text\(.*?(?=\ndef )", bridge_src, re.S)
    text_src = text_src.group(0) if text_src else ""
    check(bool(text_src), "в программе есть правдивый текст сбоя (_crash_text)")
    check("tail" not in text_src,
          "причина падения в текст задачи не входит (текст должен быть стабилен)")
    death_src = re.search(r"def _report_daemon_death\(.*?(?=\ndef )", bridge_src, re.S)
    death_src = death_src.group(0) if death_src else ""
    check("_crash_text" in death_src,
          "отчёт берёт текст из _crash_text (текст зависит от исхода)")
    check("daemon_log_tail" in death_src,
          "причина падения едет в отчёт (хвост журнала демона)")
    pass_src = re.search(r"def _supervise_pass\(.*?(?=\ndef )", bridge_src, re.S)
    pass_src = pass_src.group(0) if pass_src else ""
    check(pass_src.find("start(spec, grace=GRACE)") < pass_src.find("_report_daemon_death("),
          "отчёт уходит ПОСЛЕ подъёма демона (иначе текст врёт)")
    check("was_planned(spec)" in pass_src,
          "надзиратель спрашивает: остановка была по плану?")
    check("clear_planned(spec)" in pass_src,
          "отметка «по плану» используется (живёт одну смерть)")
    check("daemon_log_tail(spec)" in pass_src,
          "след падения читается и едет с отчётом")

    print("4) след падения остаётся на диске")
    start_src = re.search(r"def start\(.*?(?=\ndef )", bridge_src, re.S)
    start_src = start_src.group(0) if start_src else ""
    check("stderr=subprocess.DEVNULL" not in start_src,
          "stderr демона больше не уходит в DEVNULL")
    check("daemon_log_path(spec)" in start_src,
          "stderr демона пишется в файл")
    tail_src = re.search(r"def daemon_log_tail\(.*?(?=\ndef )", bridge_src, re.S)
    tail_src = tail_src.group(0) if tail_src else ""
    check(bool(tail_src), "в программе есть хвост журнала демона")
    check('"minigen-gui"' in bridge_src and "daemon-logs" in bridge_src,
          "след демона лежит в папке программы (вне репозитория)")

    if FAILURES:
        print("❌ приёмка падения демона: FAIL (%d)" % len(FAILURES))
        for item in FAILURES:
            print("   - %s" % item)
        return 1
    print("✅ приёмка падения демона: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
