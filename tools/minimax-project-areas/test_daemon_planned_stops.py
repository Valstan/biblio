# -*- coding: utf-8 -*-
"""Тест: «демона остановили по плану» и «кто такой надзиратель».

Симптом (живые случаи 05–06.12, промты КАРМАНА #1391, #1409, #1422):
программа **сама** останавливает демонов — перезапуск контура после смены
прокси (`minigen_api.restart_contour`), перезапуск демона из окна, раскатка.
Надзиратель видел это как «демон упал» ⇒ в корзину КАРМАНА уходила задача
«починить программу», хотя **чинить было нечего**: демон поднимался снова
через минуту.

Вторая половина того же дела: демон, заметивший правку своего файла, должен
отдать подъём **надзирателю**. Но надзирателем был старый супервизор на
порту **8098** — а его отключили ещё 23.11 (панель архивирована) ⇒ проверка
всегда отвечала «надзирателя нет», и демон поднимал себя сам **вдвое** с
надзирателем (ровно тот урок 22.11: две копии лечащего брали аккаунты у
Кармана дважды). Теперь надзиратель — это программа: её API на 8097 (или живой
pid из файла-подсказки `supervisor.json`).

Проверяем на настоящем модуле:
  1) отметка «остановили по плану» пишется и читается;
  2) отметка **протухает** (старая отметка — не повод молчать вечно);
  3) знак на диске — общий для всех экземпляров программы;
  4) надзиратель ищется на **8097**, а не на мёртвом 8098;
  5) живой pid из `supervisor.json` — тоже признак надзирателя.

Запуск: python tools/minimax-project-areas/test_daemon_planned_stops.py
"""
import importlib.util
import json
import os
import pathlib
import socket
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent


def load_core():
    spec = importlib.util.spec_from_file_location(
        "core_under_test", str(HERE / "minigen_core.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    core = load_core()
    failures = []

    def check(cond, message):
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    tmp = tempfile.TemporaryDirectory()
    stops = pathlib.Path(tmp.name) / "daemon-stops.json"
    core.DAEMON_STOPS = stops

    print("1) отметка «остановили по плану» пишется и читается")
    core.mark_daemon_planned("minimax-autheal.py", pids=[4242])
    check(stops.is_file(), "отметка не записалась на диск: %s" % stops)
    check(core.daemon_was_planned("minimax-autheal.py", pids=[4242]),
          "свою отметку программа не видит")
    check(not core.daemon_was_planned("minimax-netwatch.py", pids=[4242]),
          "отметка чужого демона засчиталась")

    print("2) отметка протухает")
    data = json.loads(stops.read_text(encoding="utf-8"))
    data["minimax-autheal.py"]["at"] = core.now_ms() - (10 * 60 * 1000)
    stops.write_text(json.dumps(data), encoding="utf-8")
    check(not core.daemon_was_planned("minimax-autheal.py", pids=[4242]),
          "старая отметка засчиталась — сбой молчал бы полчаса")

    print("3) знак общий для экземпляров программы (на диске, а не в памяти)")
    core.mark_daemon_planned("minimax-sessionwatch.py", pids=[77])
    other = load_core()          # «второй экземпляр» — тот же код, свой процесс
    other.DAEMON_STOPS = stops
    check(other.daemon_was_planned("minimax-sessionwatch.py", pids=[77]),
          "второй экземпляр программы не видит отметку первого")

    print("4) знак привязан к pid: чужой pid — это не наша остановка")
    core.mark_daemon_planned("minimax-autheal.py", pids=[4242])
    check(not core.daemon_was_planned("minimax-autheal.py", pids=[9999]),
          "знак чужого pid'а засчитался — настоящий сбой спрятался бы за ним")
    check(not core.daemon_was_planned("minimax-autheal.py", pids=[]),
          "знак засчитан, хотя надзиратель не знает, какой процесс видел живым")

    print("5) знак без pid'ов (останавливал тот, кто демонов не видел) — верим")
    core.mark_daemon_planned("minimax-autheal.py", pids=[])
    check(core.daemon_was_planned("minimax-autheal.py", pids=[4242]),
          "знак без pid'ов не засчитан — окно без прав на WMI остановит демона, "
          "и надзиратель решит, что он упал")

    print("6) старый формат знака (только время) — тоже понимаем")
    data = json.loads(stops.read_text(encoding="utf-8"))
    data["minimax-autheal.py"] = core.now_ms()
    stops.write_text(json.dumps(data), encoding="utf-8")
    check(core.daemon_was_planned("minimax-autheal.py", pids=[4242]),
          "старый формат знака не прочитан — падение снова уйдёт задачей")

    print("7) надзиратель ищется на 8097, а не на мёртвом 8098")
    # порт, который точно никто не слушает: «живого надзирателя» нет
    dead = socket.socket()
    dead.bind(("127.0.0.1", 0))
    dead_port = dead.getsockname()[1]
    dead.close()
    old_local = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = tmp.name
    try:
        check(not core.supervisor_alive(port=dead_port),
              "надзиратель на живом порту не найден — проверка сломалась")
    finally:
        if old_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old_local

    print("8) живой pid из supervisor.json — признак надзирателя")
    info_dir = pathlib.Path(tmp.name) / "minigen-gui"
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / "supervisor.json").write_text(
        json.dumps({"pid": os.getpid(), "path": "bridge"}), encoding="utf-8")
    old_local = os.environ.get("LOCALAPPDATA")
    os.environ["LOCALAPPDATA"] = tmp.name
    try:
        check(core.supervisor_alive(port=8098),
              "живой надзиратель (pid из supervisor.json) не узнан — окно "
              "программы осталось бы без демонов")
    finally:
        if old_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old_local

    print("9) порт по умолчанию — 8097 (API программы), а не 8098 (мёртвый)")
    import inspect
    sig = inspect.signature(core.supervisor_alive)
    check(sig.parameters["port"].default == 8097,
          "порт по умолчанию — %s, а надзиратель теперь на 8097"
          % sig.parameters["port"].default)

    tmp.cleanup()
    if failures:
        print("ПРОВАЛЕНО: %d" % len(failures))
        return 1
    print("OK — все проверки пройдены")
    return 0


if __name__ == "__main__":
    sys.exit(main())
