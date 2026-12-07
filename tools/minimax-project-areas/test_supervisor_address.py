# -*- coding: utf-8 -*-
"""Приёмка: надзиратель демонов — там, где он живёт сейчас.

Симптом (живые случаи 05–06.12, промт КАРМАНА #1391): демон, заметивший
правку своего файла, спрашивал «есть ли надзиратель?» по порту **8098** — это
страница управления **архивированной** панели (23.11, Ф6). С тех пор там не
слушает **никто** ⇒ проверка всегда отвечала «надзирателя нет», и демон
поднимал себя сам (`respawn_self`) — **вдвое** с надзирателем программы (ровно
тот урок 22.11: две копии лечащего брали аккаунты у Кармана дважды).

Теперь надзиратель — это **программа «МиниГен»**: её локальный API на **8097**
(или живой pid из файла-подсказки `supervisor.json`, если API держит другой
экземпляр).

Проверяем на настоящем модуле:
  1) порт по умолчанию — 8097 (API программы), а не 8098 (мёртвый);
  2) на мёртвом порту надзирателя нет (проверка не сломана);
  3) живой pid из `supervisor.json` — тоже признак надзирателя;
  4) «мёртвый» pid в `supervisor.json` — признаком **не** является;
  5) сторожа спрашивают надзирателя **без** порта 8098 (то есть там, где он
     живёт), и сначала у надзирателя, а не у себя.

Запуск: python tools/minimax-project-areas/test_supervisor_address.py
"""
import importlib.util
import inspect
import json
import os
import pathlib
import socket
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
FAILURES: list[str] = []


def check(cond: bool, message: str) -> None:
    if cond:
        print("   [ок] " + message)
    else:
        print("   FAIL: " + message)
        FAILURES.append(message)


def load_core():
    spec = importlib.util.spec_from_file_location(
        "core_under_test", str(HERE / "minigen_core.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    core = load_core()
    tmp = tempfile.TemporaryDirectory()
    info_dir = pathlib.Path(tmp.name) / "minigen-gui"
    info_dir.mkdir(parents=True, exist_ok=True)
    old_local = os.environ.get("LOCALAPPDATA")

    print("=== надзиратель демонов: адрес, а не «как договорились» ===")

    print("1) порт по умолчанию — 8097 (API программы), а не 8098 (мёртвый)")
    sig = inspect.signature(core.supervisor_alive)
    check(sig.parameters["port"].default == 8097,
          "порт по умолчанию — %s, а надзиратель теперь на 8097"
          % sig.parameters["port"].default)

    print("2) на мёртвом порту надзирателя нет")
    dead = socket.socket()
    dead.bind(("127.0.0.1", 0))
    dead_port = dead.getsockname()[1]
    dead.close()
    os.environ["LOCALAPPDATA"] = tmp.name
    try:
        check(not core.supervisor_alive(port=dead_port),
              "надзиратель на живом порту не найден — проверка сломалась")
    finally:
        if old_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old_local

    print("3) живой pid из supervisor.json — признак надзирателя")
    (info_dir / "supervisor.json").write_text(
        json.dumps({"pid": os.getpid(), "path": "bridge"}), encoding="utf-8")
    os.environ["LOCALAPPDATA"] = tmp.name
    try:
        check(core.supervisor_alive(port=dead_port),
              "живой надзиратель (pid из supervisor.json) не узнан — окно "
              "программы осталось бы без демонов")
    finally:
        if old_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old_local

    print("4) мёртвый pid в supervisor.json — признаком не является")
    (info_dir / "supervisor.json").write_text(
        json.dumps({"pid": 999999, "path": "bridge"}), encoding="utf-8")
    os.environ["LOCALAPPDATA"] = tmp.name
    try:
        check(not core.supervisor_alive(port=dead_port),
              "мёртвый pid засчитан как надзиратель — демон решил бы, что "
              "надзор есть, и не поднял бы себя")
    finally:
        if old_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = old_local

    print("5) сторожа спрашивают надзирателя по живому адресу")
    for name in ("minimax-netwatch.py", "minimax-sessionwatch.py"):
        src = (HERE / name).read_text(encoding="utf-8")
        check("supervisor_alive()" in src,
              "%s не спрашивает надзирателя вовсе" % name)
        check("supervisor_alive(8098" not in src and "port=8098" not in src,
              "%s всё ещё спрашивает надзирателя на мёртвом 8098" % name)
        check("respawn_self()" in src and src.index("supervisor_alive()") < src.index("respawn_self()"),
              "%s поднимает себя раньше, чем спросит надзирателя" % name)

    print("6) файл-подсказка пишется программой (его читает демон)")
    lock_src = (HERE.parent / "minigen-gui" / "bridge" / "minigen_lock.py")
    lock_text = lock_src.read_text(encoding="utf-8")
    check("supervisor.json" in lock_text,
          "программа не пишет supervisor.json — спросить будет негде")

    tmp.cleanup()
    if FAILURES:
        print("❌ приёмка адреса надзирателя: FAIL (%d)" % len(FAILURES))
        for item in FAILURES:
            print("   - %s" % item)
        return 1
    print("✅ приёмка адреса надзирателя: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
