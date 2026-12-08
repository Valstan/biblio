# -*- coding: utf-8 -*-
"""Лайт-версия МиниГена — **автозапуск** (точка входа для Windows).

Заказ владельца (08.12.2026): «этот мини-ген-лайт версии автоматически
загружался вместе с Windows при загрузке Windows. Запускал мини-макс, если он
не запущен, и проверял аккаунт и менял его бесшовно».

Что делает этот скрипт (и почему он отдельный):

1. **Второй экземпляр не поднимается.** Развод по маркеру (`may_act`) запрещает
   второму экземпляру *трогать вход*, но не мешает ему *подняться*. Здесь стоит
   настоящий лок экземпляра (`minigen-lite-autostart.lock`) + проверка живых
   процессов: если служба или окно уже живы — скрипт молча выходит.

2. **Поднимает службу и окно.** Служба (`--daemon --take`) держит ротацию
   главного десктопа; окно — панель со состоянием и кнопками + сторож, который
   поднимает службу, если она умрёт.

3. **Поднимает MiniMax Code**, если тот не запущен (десктоп по умолчанию).
   Отдельной кнопки не нужно: это делает служба (флаг `--autostart`).

⚠️ Запускается **без окна консоли** (`pythonw.exe`): путь автозапуска не должен
показывать чёрное окно терминала (заказ владельца 07.12.2026).

Запуск (вручную — так же, как это делает задача планировщика):

    pythonw.exe minigen_lite_autostart.py
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from minigen_lite_core import (  # noqa: E402
    LiteCore,
    JournalFilter,
    append_journal,
    STATE_DIR,
    _fmt_ms,
)

#: Имя файла-лока экземпляра автозапуска.
INSTANCE_LOCK_NAME = "autostart"
#: Сколько ждём готовности окна/службы после запуска (секунды).
READY_TIMEOUT_SEC = 30


def emit(msg: str, state_dir: Path | None = None) -> None:
    """Строка в журнал лайт-версии (тот же файл, что у окна и службы)."""
    append_journal(msg, state_dir or STATE_DIR, JournalFilter())


def spawn_pythonw(script: str, args: list[str]) -> int:
    """Запустить python-скрипт **без окна консоли**, отсоединённо.

    ⚠️ `pythonw.exe` — без консольного окна (заказ владельца 07.12.2026);
    `DETACHED_PROCESS` — чтобы процесс не умер вместе с окном, из которого
    запущен (иначе после входа в Windows он бы закрылся).
    """
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = pythonw if pythonw.is_file() else Path(sys.executable)
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
             | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    proc = subprocess.Popen(
        [str(exe), str(_HERE / script)] + args,
        cwd=str(_HERE),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )
    return proc.pid


def ensure_daemon(core: LiteCore) -> tuple[bool, str]:
    """Поднять службу лайт-версии, если её нет.

    ⚠️ Служба запускается с `--take`: по заказу владельца (08.12.2026) за
    аккаунты MiniMax отвечает **лайт-версия**, а полная версия убирается из
    автозапуска отдельной задачей.
    """
    alive = core.lite_daemon_pids()
    if alive:
        return False, "служба уже работает (pid %s)" % ", ".join(str(p) for p in alive)
    pid = spawn_pythonw("minigen_lite_daemon.py",
                        ["--daemon", "--take", "--autostart"])
    return True, "служба запущена (pid %d)" % pid


def ensure_window(core: LiteCore) -> tuple[bool, str]:
    """Поднять окно лайт-версии (панель со состоянием и кнопками), если его нет."""
    alive = core.lite_gui_pids()
    if alive:
        return False, "окно уже открыто (pid %s)" % ", ".join(str(p) for p in alive)
    pid = spawn_pythonw("minigen_lite_gui.py", [])
    return True, "окно запущено (pid %d)" % pid


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Лайт-версия МиниГена — автозапуск")
    ap.add_argument("--profile", default="")
    ap.add_argument("--switch", default="")
    ap.add_argument("--state-dir", default="")
    ap.add_argument("--no-window", action="store_true",
                    help="не поднимать окно (только службу)")
    args = ap.parse_args(argv)

    state_dir = Path(args.state_dir) if args.state_dir else STATE_DIR
    core = LiteCore(profile_dir=args.profile or None,
                    switch_path=args.switch or None,
                    state_dir=args.state_dir or None,
                    log=lambda msg: append_journal(msg, state_dir, JournalFilter()))

    # ⚠️ **Второй экземпляр автозапуска не поднимается.** Лок — тот же
    # механизм, что у службы и окна; мёртвый владелец ⇒ лок забирается.
    got, why = core.acquire_instance_lock(INSTANCE_LOCK_NAME)
    if not got:
        emit("автозапуск: %s" % why, state_dir)
        return 0
    try:
        emit("автозапуск: старт (pid %d)" % os.getpid(), state_dir)

        started_daemon, daemon_why = ensure_daemon(core)
        emit("автозапуск: служба — %s" % daemon_why, state_dir)

        if not args.no_window:
            _started_gui, gui_why = ensure_window(core)
            emit("автозапуск: окно — %s" % gui_why, state_dir)

        # ⚠️ Десктоп поднимает **служба** (у неё флаг `--autostart`): там же
        # и решение «десктоп закрыт владельцем — не поднимаем».
        if not started_daemon:
            # Служба уже была — она сама следит за десктопом. Но если служба
            # жива, а десктоп нет и поднимать его некому — поднимем сами.
            try:
                ok, why2 = core.ensure_desktop(force=True)
                if ok:
                    emit("автозапуск: десктоп MiniMax Code поднят", state_dir)
                else:
                    emit("автозапуск: десктоп — %s" % why2, state_dir)
            except Exception as exc:  # noqa: BLE001 — автозапуск не должен падать
                emit("автозапуск: десктоп не поднят: %s: %s"
                     % (type(exc).__name__, exc), state_dir)

        # Даём подняться процессам и отпускаем лок.
        time.sleep(2)
        emit("автозапуск: готов (%s)" % _fmt_ms(int(time.time() * 1000)), state_dir)
        return 0
    finally:
        core.release_instance_lock(INSTANCE_LOCK_NAME)


if __name__ == "__main__":
    sys.exit(main())
