#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Замок полосы: рабочий процесс карусели поднимается **только один».

Зачем этот модуль (промт КАРМАНА #1190). Полоса «умирает вместе с родителем»:
рабочий процесс карусели поднимают вручную, и когда он падает — полосы больше
нет, а её задания копятся в молчании. Надзиратель нужен ⇒ его кто-то должен
поднять, а он сам тоже должен поднимать полосу **без второй копии**.

Два надзирателя у одной полосы — это ровно та беда, от которой мы бережёмся
везде: два писателя в одном дереве (ADR-0011) ⇒ две нитки на одном проекте,
две правки одного файла, два PR по одному промту.

Поэтому **поднимать рабочий процесс полосы — только здесь и только под замком**:

1. спросить «полоса жива?» — жива ⇒ ничего не делать;
2. взять **замок** полосы (файл `O_EXCL` в каталоге состояния машины);
3. ещё раз спросить «полоса жива?» (пока ждали замок, могли поднять);
4. поднять рабочий процесс (отсоединённо, без окна консоли);
5. дождаться, что он появился, и **отпустить замок**.

Замок — **общий** и для смотрителя полос (`night_watchdog.py`), и для
собственного режима каркаса «--watch»: кто первый взял замок — тот и поднял
рабочий процесс, второй увидит «полоса жива» (или «замок занят») и не
поднимет вторую копию.

⚠️ Зависший замок (процесс убили) снимается по времени: `LOCK_STALE_S`.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

#: Стор программы на машине (состояние полос, журналы круга).
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "mcode-web"

#: Сколько живёт замок, если его взявший процесс умер (сек).
LOCK_STALE_S = 120.0

#: Сколько ждём, пока рабочий процесс появится (сек).
WORKER_WAIT_S = 30.0

#: Как часто проверяем, что процесс появился (сек).
POLL_S = 0.5

#: Поднятые процессы — держим ссылки (иначе Python ругается «процесс ещё
#: жив» при сборке мусора, а мусор тут — норма: полоса живёт долго).
_STARTED: list = []


def lock_path(key: str) -> Path:
    """Файл замка полосы (по ключу полосы)."""
    raw = str(key or "lane").strip().lower()
    name = "".join(ch for ch in raw if ch.isalnum() or ch in "-_") or "lane"
    return LOCAL / ("lane-%s.lock" % name)


def acquire(key: str, stale_s: float = LOCK_STALE_S) -> bool:
    """Взять замок полосы. False — его держит другой (или взять не смогли).

    Зависший замок (взявший процесс убили) снимается по времени: иначе после
    сбоя полоса не поднялась бы никогда — молчаливое полезное дело.
    """
    path = lock_path(key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    for _ in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                if (time.time() - path.stat().st_mtime) > float(stale_s):
                    path.unlink()          # зависший замок — забираем
                    continue
            except OSError:
                pass
            return False
        except OSError:
            return False
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass
        return True
    return False


def release(key: str) -> None:
    """Отпустить замок полосы."""
    try:
        lock_path(key).unlink()
    except OSError:
        pass


def start_worker(key: str, script: Path, alive_check=None, python: str = "",
                 wait_s: float = WORKER_WAIT_S) -> dict:
    """Поднять рабочий процесс полосы — **под замком**.

    `alive_check` — callable «полоса жива?» (без аргументов). Он же проверяется
    после старта: рабочий процесс должен **появиться**, иначе подъём не
    удался (и это видно, а не «полоса жива»).

    Возвращает: `{"ok": bool, "already": bool, "pid": int, "error": str}`.
    """
    script = Path(script)
    if alive_check is not None and alive_check():
        return {"ok": True, "already": True, "note": "полоса жива — вторую не поднимаю"}
    if not script.is_file():
        return {"ok": False, "error": "нет скрипта полосы: %s" % script}
    if not acquire(key):
        return {"ok": False, "error": "замок полосы занят — её поднимает другой"}
    try:
        # Пока ждали замок, полосу могли поднять (другой надзиратель).
        if alive_check is not None and alive_check():
            return {"ok": True, "already": True,
                    "note": "полоса жива — вторую не поднимаю"}
        flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                 | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                 | getattr(subprocess, "CREATE_NO_WINDOW", 0))
        cmd = [python or "python", str(script)]
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    creationflags=flags)
        except OSError as exc:
            return {"ok": False, "error": "не запустился: %s" % exc}
        _STARTED.append(proc)
        deadline = time.time() + float(wait_s)
        while time.time() < deadline:
            # ⚠️ Сначала дешёвая проверка: процесс умер сразу ⇒ подъём не удался
            # (не ждём тогда полминуты впустую). Потом — главная проверка
            # «полоса жива?» (она дорогая: список процессов машины).
            if proc.poll() is not None:
                return {"ok": False, "pid": proc.pid,
                        "error": "рабочий процесс умер сразу (код %s)"
                                 % proc.returncode}
            if alive_check is None or alive_check():
                return {"ok": True, "already": False, "pid": proc.pid}
            time.sleep(POLL_S)
        return {"ok": False, "pid": proc.pid,
                "error": "рабочий процесс не появился за %d с" % int(wait_s)}
    finally:
        release(key)
