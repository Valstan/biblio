#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Смотритель ночных полос: полоса не должна умирать вместе с родителем.

Промт КАРМАНА #1190. Живой случай (04.12): полоса «МиниГена» молчала с 01.12 —
её задание не взяли, и по сигналу от владельца («их никто не запускает»)
пришлось поднимать её вручную. Причина простая: полосу поднимали **руками**,
и когда её процесс падал, никто её не поднимал снова.

Что делает этот смотритель:

1. **Следит** за рабочими процессами ночных полос (каруселей смены);
2. **Поднимает** упавшую полосу — с тем же состоянием и тем же разделом
   (состояние лежит в общем файле полосы, раздел берётся из конфига областей —
   смотрителю знать ничего не нужно: он поднимает **тот же** скрипт);
3. **Не поднимает вторую копию**: полоса жива ⇒ ничего; полоса умерла ⇒ подъём
   **под замком** (`lane_lock.py`), чтобы два надзирателя (например, этот и
   режим «--watch» каркаса) не подняли две полосы ⇒ два писателя в одном
   дереве (ADR-0011).

Кто поднимает сам смотритель: надзиратель демонов программы «МиниГен»
(`bridge/minigen_daemons.py`) — демон «смотритель ночных полос». Программа
поднимается при входе в Windows (фоновый режим `--daemon`) ⇒ смотритель
переживает перезагрузку машины, а полоса — падение.

Запуск:
    python C:\\Users\\valstan\\bin\\carousel\\night_watchdog.py            # демон
    python C:\\Users\\valstan\\bin\\carousel\\night_watchdog.py --status   # отчёт
    python C:\\Users\\valstan\\bin\\carousel\\night_watchdog.py --once     # один проход
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

#: Каталог боевого места (`bin`). Тот же, что у надзирателя демонов программы
#: (`MINIGEN_BIN`) — иначе смотритель искал бы полосы не там, где их подняли.
BIN = Path(os.environ.get("MINIGEN_BIN", r"C:\Users\valstan\bin"))
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "mcode-web"
LOG = LOCAL / "night-watchdog.log"
PID_FILE = LOCAL / "night-watchdog.pid"

#: Как часто смотрим на полосы (сек). Приёмка промта: «в течение нескольких
#: минут» ⇒ минута с запасом.
CHECK_EVERY_S = 60.0

#: Пауза после неудачного подъёма, чтобы не ловить «полосу не поднялась» в
#: цикл (например, нет файла скрипта).
RETRY_COOLDOWN_S = 300.0

#: Полосы под присмотром.
#:
#: ⚠️ Ключ (`slug`) — это **имя полосы** для замка: он должен совпадать с тем,
#: что считает каркас (`Path(SCRIPT_PATH).stem` ⇒ `minigen-night-carousel`),
#: иначе замок смотрителя и замок режима «--watch» — разные файлы, и две
#: копии полосы пройдут мимо друг друга.
LANES = (
    {"slug": "minigen-night-carousel",
     "name": "полоса «МиниГена»",
     "script": "minigen-night-carousel.py",
     "match": "minigen-night-carousel"},
    {"slug": "sarafan-night-carousel",
     "name": "полоса «Сарафана»",
     "script": "sarafan-night-carousel.py",
     "match": "sarafan-night-carousel"},
    {"slug": "matrica-night-carousel",
     "name": "полоса «Матрицы РМЗ»",
     "script": "matrica-night-carousel.py",
     "match": "matrica-night-carousel"},
)


# ─────────────────────────────────────────────────────────────── журнал

def log(msg: str) -> None:
    """Запись в журнал смотрителя (и в консоль — её видно при ручном пуске)."""
    line = "%s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        LOCAL.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ──────────────────────────────────────────────────────────────── процессы

def list_python_processes() -> list[tuple[int, str]]:
    """Все процессы python: (pid, командная строка).

    ⚠️ Один вызов PowerShell на **все** процессы (живой замер 26.11: вызов на
    каждого демона стоил 0,7–1,3 с ⇒ окно голодало). Список разбирает Python.
    """
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }")
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                              capture_output=True, text=True, timeout=90,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001 — не смогли посмотреть ⇒ не судим
        return []
    out: list[tuple[int, str]] = []
    for line in (proc.stdout or "").splitlines():
        pid_text, _, command = line.partition("|")
        pid_text = pid_text.strip()
        if pid_text.isdigit():
            out.append((int(pid_text), command or ""))
    return out


def lane_pids(procs: list[tuple[int, str]], match: str) -> list[int]:
    """PID'ы **рабочего** процесса полосы (её смотритель — не рабочий процесс).

    ⚠️ Процесс с `--watch` — это надзиратель полосы, а не она сама: считать его
    рабочим ⇒ полосу никогда не поднимут (она «жива» только в надзирателе).
    """
    needle = str(match or "").lower()
    out: list[int] = []
    for pid, command in procs:
        low = str(command or "").lower()
        if needle and needle in low and "--watch" not in low:
            out.append(pid)
    return out


def watchdog_alive(procs: list[tuple[int, str]] | None = None) -> bool:
    """Жив ли уже смотритель.

    ⚠️ **По списку процессов, а не по файлу pid.** Файл pid пишется один раз
    (при старте) ⇒ через пять минут он «протух», и проверка по нему объявила бы
    живого смотрителя мёртвым ⇒ поднялся бы **второй** (приёмка промта: «две
    копии полосы не поднимаются одновременно»). Истина — сам процесс: его
    командная строка содержит имя смотрителя.
    """
    procs = list_python_processes() if procs is None else procs
    for pid, command in procs:
        low = str(command or "").lower()
        if "night_watchdog" in low and pid != os.getpid():
            return True
    return False


def _write_pid() -> None:
    """Записать свой pid (диагностика: где смотритель и кто он)."""
    try:
        LOCAL.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _clear_pid() -> None:
    try:
        if PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            PID_FILE.unlink()
    except (OSError, ValueError):
        pass


# ──────────────────────────────────────────────────────────────── полосы

def _lane_lock():
    """Модуль замка (`lane_lock.py`) — рядом с этим файлом."""
    path = Path(__file__).resolve().parent / "lane_lock.py"
    spec = importlib.util.spec_from_file_location("lane_lock", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def lane_script(lane: dict) -> Path:
    """Скрипт полосы на машине (раскатанная копия в `bin\\carousel`)."""
    return BIN / "carousel" / str(lane.get("script") or "")


def lane_alive(lane: dict, procs: list[tuple[int, str]]) -> list[int]:
    """Жива ли полоса (PID'ы рабочего процесса)."""
    return lane_pids(procs, str(lane.get("match") or ""))


def check_once(procs: list[tuple[int, str]] | None = None,
               cooldown: dict | None = None) -> dict:
    """Один проход: мёртвые полосы — поднять (под замком).

    `procs` — список процессов (для проверки); None ⇒ снять его сейчас.
    `cooldown` — словарь «полоса → время последней неудачной попытки»: после
    неудачи полосу не ловим в цикл (минута раздражения вместо тишины).
    """
    cooldown = cooldown if cooldown is not None else {}
    procs = list_python_processes() if procs is None else procs
    lock = _lane_lock()
    out: dict[str, dict] = {}
    for lane in LANES:
        slug = str(lane.get("slug") or "")
        script = lane_script(lane)
        alive = lane_alive(lane, procs)
        if alive:
            out[slug] = {"ok": True, "alive": alive, "note": "полоса жива"}
            continue
        last = float(cooldown.get(slug) or 0.0)
        if last and (time.time() - last) < RETRY_COOLDOWN_S:
            out[slug] = {"ok": False, "error": "недавняя неудача — ждём %d с"
                         % int(RETRY_COOLDOWN_S - (time.time() - last))}
            continue
        if not script.is_file():
            cooldown[slug] = time.time()
            out[slug] = {"ok": False, "error": "нет скрипта полосы: %s" % script}
            log("СМОТРИТЕЛЬ: %s — нет скрипта (%s)" % (lane.get("name"), script))
            continue
        res = lock.start_worker(slug, script,
                                alive_check=lambda lane=lane: bool(
                                    lane_alive(lane, list_python_processes())),
                                python=sys.executable)
        out[slug] = dict(res, name=lane.get("name"))
        if res.get("ok") and not res.get("already"):
            log("СМОТРИТЕЛЬ: %s упала — поднял (pid %s)"
                % (lane.get("name"), res.get("pid")))
        elif res.get("ok"):
            log("СМОТРИТЕЛЬ: %s — вторую копию не поднимаю" % lane.get("name"))
        else:
            cooldown[slug] = time.time()
            log("СМОТРИТЕЛЬ: %s — поднять не смог (%s)"
                % (lane.get("name"), res.get("error") or "причина неизвестна"))
    return out


def status(procs: list[tuple[int, str]] | None = None) -> int:
    """Отчёт: какие полосы живы и кто смотрит."""
    procs = list_python_processes() if procs is None else procs
    # ⚠️ Сам отчёт (`--status`) — процесс с именем смотрителя в командной строке.
    # Без исключения отчёт называл бы смотрителем самого себя.
    watchers = [pid for pid, command in procs
                if "night_watchdog" in str(command or "").lower()
                and pid != os.getpid()]
    print("=" * 78)
    print("Смотритель ночных полос: %s"
          % ("жив (pid %s)" % ", ".join(str(p) for p in watchers)
             if watchers else "НЕ запущен"))
    for lane in LANES:
        alive = lane_alive(lane, procs)
        script = lane_script(lane)
        print("  %-26s %-10s %s"
              % (lane.get("name"), "ЖИВА" if alive else "МЕРТВА",
                 script if script.is_file() else "(нет скрипта: %s)" % script))
    print("Журнал: %s" % LOG)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Смотритель ночных полос (#1190)")
    ap.add_argument("--once", action="store_true", help="один проход и выход")
    ap.add_argument("--status", action="store_true", help="только отчёт")
    args = ap.parse_args()

    if args.status:
        return status()

    if args.once:
        # Один проход и выход — для проверки руками (и для приёмки): полосы
        # мёртвые поднимаются, живые — не трогаются.
        check_once(cooldown={})
        return 0

    if watchdog_alive():
        log("СМОТРИТЕЛЬ: надзиратель уже есть — второй не поднимаю")
        return 0
    _write_pid()
    log("=== смотритель ночных полос запущен (pid %s) ===" % os.getpid())
    cooldown: dict = {}
    try:
        while True:
            try:
                _write_pid()       # файл pid — свежий (диагностика: кто смотрит)
                check_once(cooldown=cooldown)
            except Exception as exc:  # noqa: BLE001 — смотритель не должен падать
                log("СМОТРИТЕЛЬ: проход не удался (%s)" % exc)
            time.sleep(CHECK_EVERY_S)
    except KeyboardInterrupt:
        log("СМОТРИТЕЛЬ: остановлен")
    finally:
        _clear_pid()
    return 0


if __name__ == "__main__":
    sys.exit(main())
