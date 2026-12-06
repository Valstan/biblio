"""Управление демонами «МиниГена» из самой программы.

Зачем этот модуль. Раньше демонов держал супервизор старой панели
(`mcode-panel-supervisor.js`): он поднимал веб-панель `:8099` и страницу
управления `:8098`, а вместе с ними — лечащего и двух сторожей. Старая
панель архивирована (23.11, фаза Ф6), и демонов держит сама программа
«МиниГен»: окно владельца и headless-режим при входе в Windows — это одна и
та же программа, просто в двух режимах.

Правила:

- **демон — отдельный процесс**, у каждого своя кулдаун-логика; смешивать
  их в один цикл нельзя (лечащий лечит АККАУНТЫ, сетевой сторож — СЕТЬ,
  сторож сессий — СЕССИИ);
- **второй экземпляр не поднимаем**: перед стартом проверяем, не жив ли уже
  такой процесс (правило «один писатель на область» и «демоны не должны
  дублироваться» — урок 22.11: две копии лечащего брали аккаунты у Кармана
  дважды);
- **надзиратель — один**: следить за демонами имеет право только владелец
  системной блокировки (`minigen_lock`). Надзор нужен и фоновой копии, и
  окну программы — но получают его по очереди, а не вдвоём; иначе два
  надзирателя поднимают демона в один и тот же момент (живой случай 23.11:
  демоны перезапустились дважды за две минуты);
- **процесс переживает окно**: демоны запускаются отсоединёнными
  (DETACHED_PROCESS), поэтому закрытие окна программы их не убивает;
- **страховка без программы**: если демон упал, а супервизора нет, он
  поднимает себя сам (`minigen_core.respawn_self`);
- **прокси-переменные — из реестра**: окружение демонов обновляется перед
  каждым стартом (иначе после починки прокси процессы не наследуют новые
  значения).
"""

from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import minigen_lock
import minigen_proxy as proxy_mod

# Три демона: имя — для журнала и окна, скрипт — что запускать.
DAEMONS = (
    {"name": "лечащий", "script": "minimax-autheal.py", "role": "аккаунты"},
    {"name": "сетевой сторож", "script": "minimax-netwatch.py", "role": "сеть"},
    {"name": "сторож сессий", "script": "minimax-sessionwatch.py", "role": "сессии"},
    # ⚠️ Промт КАРМАНА #1190: смотритель ночных полос. Полоса «умирала вместе
    #    с родителем»: рабочий процесс карусели поднимали руками, и когда он
    #    падал, полосы больше не было (задания копились в молчании). Смотритель
    #    поднимает упавшую полосу и не даёт поднять вторую копию.
    #
    #    Почему он здесь, а не «просто скрипт»: программа поднимается при
    #    входе в Windows (фоновый режим) ⇒ смотритель переживает перезагрузку
    #    машины, а его самого поднимает и сторожит надзиратель демонов.
    {"name": "смотритель ночных полос", "script": "carousel/night_watchdog.py",
     "role": "полосы"},
)

#: Демоны, падение которых — **не** сбой самой программы (промт #1190).
#:
#: Смотритель ночных полос — служба машины (поднимает полосы смены), а не
#: часть программы. Отчёт «программа осталась без этой функции» тут был бы
#: шумом в корзине КАРМАНА: чинить в программе нечего.
NO_CRASH_REPORT = ("carousel/night_watchdog.py",)

RESPAWN_EVERY = 60          # как часто проверять, что демоны живы
GRACE = 20                  # пауза перед подъёмом: демон мог подняться сам
START_TIMEOUT = 20          # сколько ждём появления процесса

#: Сколько секунд отметка «остановили по плану» считается свежей.
#:
#: ⚠️ Живые случаи 05–06.12 (промты КАРМАНА #1391, #1409, #1422): программа
#: останавливает демонов **сама** (перезапуск контура после смены прокси,
#: перезапуск из окна, раскатка) ⇒ надзиратель видел плановый останов как
#: «демон упал» и слал в корзину КАРМАНА задачу «починить программу», хотя
#: чинить было нечего. Отметка живёт одну смерть (см. `clear_planned`).
PLANNED_WINDOW = 300

#: Отметки «остановили по плану» **в памяти** процесса. Файл — общий для всех
#: экземпляров программы (см. `_planned_file`): останавливает один, замечает
#: другой.
_PLANNED_STOPS: dict[str, float] = {}

#: Журналы демонов: их stdout/stderr (вместо `DEVNULL`).
#:
#: ⚠️ Живой случай 06.12 (промт КАРМАНА #1403, раздел `biblio`): демон «лечащий»
#: упал — программа осталась без этой функции, а **почему** он упал, не знал
#: никто: вывод демона уходил в `DEVNULL`, и traceback исчезал. Задача
#: «починить код программы» без причины — тупик: править нечего.
#:
#: Теперь вывод демона лежит в файле рядом с состоянием программы, и при
#: падении надзиратель говорит **почему** (последние строки журнала).
DAEMON_LOGS = (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
               / "minigen-gui" / "daemon-logs")

#: Сколько строк из журнала демона показываем в отчёте о падении.
DAEMON_LOG_TAIL = 8

#: Журнал демона не растёт бесконечно: подрезаем хвост.
DAEMON_LOG_MAX_BYTES = 256 * 1024
DAEMON_LOG_KEEP_LINES = 2000

#: Демон опознаётся по командной строке, которая **ЗАКАНЧИВАЕТСЯ** именем
#: скрипта: демон запускается без аргументов, а разовые вызовы (`--send`,
#: `--list`, `--status`) идут с аргументами и демоном не являются — иначе
#: «демон жив» окажется правдой, пока самого демона нет.
#:
#: ⚠️ Кавычка в конце допустима: путь с пробелом Windows оборачивает в
#: кавычки (`"C:\...\minimax-autheal.py"`), и без этого демон выглядел бы
#: мёртвым ⇒ надзиратель поднял бы второго (урок 22.11).
DAEMON_CMD_RE = re.compile(
    r"((?:carousel/)?(?:night_watchdog|minimax-(?:netwatch|sessionwatch|autheal))\.py)"
    r"\"?\s*$", re.IGNORECASE)

#: Сколько живёт ответ «кто из демонов жив» (сек).
#:
#: ⚠️ 26.11 (живой замер на установленной программе): окно спрашивает снимок
#: состояния каждые 5 с, а снимок стоил **12,6–28,2 с** — из-за трёх вызовов
#: PowerShell (WMI) по одному на демона. Ответы копились, мост отвечал по
#: очереди, и окно голодало («мост не ответил»).
#:
#: Кэш — **только здесь** (путь отображения). `start`/`stop`/`supervise_loop`
#: спрашивают процессы напрямую (`daemon_pids`) и должны видеть их СВЕЖИМИ:
#: устаревший ответ ⇒ «уже работает» ⇒ демон не поднимется, либо наоборот
#: поднимется второй (урок 22.11: две копии лечащего брали аккаунты дважды).
STATUS_TTL = 10.0        # ≈ два интервала опроса окна по умолчанию

_STATUS_CACHE: dict[str, Any] = {"at": 0.0, "value": None}


def _bin() -> Path:
    return Path(os.environ.get("MINIGEN_BIN", r"C:\Users\valstan\bin"))


def script_path(spec: dict[str, str]) -> Path:
    return _bin() / spec["script"]


def daemon_log_path(spec: dict[str, str]) -> Path:
    """Файл журнала демона (его stdout/stderr)."""
    name = str(spec.get("script") or "daemon").replace("\\", "/").replace("/", "-")
    return DAEMON_LOGS / (name + ".log")


def daemon_log_tail(spec: dict[str, str],
                    lines: int = DAEMON_LOG_TAIL) -> list[str]:
    """Последние строки журнала демона — **почему** он упал.

    ⚠️ Пустой список — тоже ответ: значит, демон умер молча ( убили извне) и
    следа не оставил. Молчание нельзя выдавать за «причину».
    """
    try:
        raw = daemon_log_path(spec).read_text(encoding="utf-8",
                                               errors="replace").splitlines()
    except OSError:
        return []
    tail = [line.strip() for line in raw if line.strip()]
    return tail[-max(1, int(lines)):]


def script_stamp(spec: dict[str, str]) -> tuple[int, int]:
    """Отпечаток файла демона: (время изменения, размер).

    Нужен, чтобы отличить **плановую замену кода** от сбоя: если файл
    демона поменяли, пока он был жив, то умер он не сам (см.
    `supervise_loop`).
    """
    try:
        info = script_path(spec).stat()
        return (int(info.st_mtime), int(info.st_size))
    except OSError:
        return (0, 0)


def _trim_daemon_log(path: Path) -> None:
    """Подрезать журнал демона, чтобы он не рос бесконечно."""
    try:
        if not path.is_file() or path.stat().st_size < DAEMON_LOG_MAX_BYTES:
            return
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        keep = lines[-DAEMON_LOG_KEEP_LINES:]
        tmp = path.with_suffix(".tmp")
        tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        pass


def _ps(cmd: str, timeout: int = 30) -> str:
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                              capture_output=True, text=True, errors="replace",
                              timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return proc.stdout or ""
    except Exception:  # noqa: BLE001
        return ""


def daemon_pids_all() -> dict[str, list[int]]:
    """PID'ы всех демонов — ОДНИМ вызовом PowerShell.

    ⚠️ 26.11: раньше на каждого демона уходил свой вызов
    (`Get-CimInstance Win32_Process` — 0,7–1,3 с каждый, живой замер), а на
    один снимок состояния окна — три: **2,8 с**, и под нагрузкой — десятки
    секунд. Теперь список процессов читается **один раз**, а разбор делает
    Python.

    ⚠️ Кэша тут нет намеренно: этот ответ решает, поднимать ли второго
    демона (урок 22.11). Свежесть важнее скорости — скорость обеспечивает
    кэш в `status()` (см. `STATUS_TTL`).
    """
    out = _ps(
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }")
    found: dict[str, list[int]] = {}
    for line in (out or "").splitlines():
        pid_text, _, command = line.partition("|")
        pid_text = pid_text.strip()
        if not pid_text.isdigit():
            continue
        # ⚠️ Скрипт смотрителя ночных полос лежит в подкаталоге (`carousel/…`),
        #    а машина пишет путь обратными слэшами ⇒ приводим к прямым, иначе
        #    регулярка не узнает своего демона («демон мёртв» ⇒ надзиратель
        #    поднял бы вторую копию).
        command = (command or "").replace("\\", "/")
        match = DAEMON_CMD_RE.search(command)
        if not match:
            continue
        found.setdefault(match.group(1), []).append(int(pid_text))
    return found


def daemon_pids(spec: dict[str, str]) -> list[int]:
    """PID'ы процессов демона (по имени скрипта в командной строке).

    ⚠️ Условие — «командная строка ЗАКАНЧИВАЕТСЯ именем скрипта»: демон
    запускается без аргументов, а разовые вызовы (`--send`, `--list`) идут
    с аргументами и не должны считаться «живым демоном» — иначе «демон жив»
    окажется правдой, пока самого демона нет.
    """
    return list(daemon_pids_all().get(str(spec.get("script") or ""), []))


def _supervisor_info() -> dict[str, Any] | None:
    """Кто надзирает за демонами — и надзирает ли ЭТОТ процесс.

    `is_self` нужно окну, чтобы сказать владельцу человеческим языком:
    «надзиратель — это окно» или «надзиратель — фоновый режим». Без этого
    непонятно, кто держит демонов (23.11, вопрос владельца).
    """
    owner = minigen_lock.read_owner()
    if owner is None:
        return None
    owner["is_self"] = int(owner.get("pid") or 0) == os.getpid()
    return owner


def supervisor_view() -> dict[str, Any] | None:
    """Демоны глазами надзирателя (фоновый режим) — или `None`, если его нет.

    ⚠️ Живой случай 24.11: окно запущено обычным пользователем, а демоны
    подняты с повышенными правами ⇒ WMI не отдаёт их командные строки ⇒
    окно показывало «демоны 0/3», хотя демоны живы (надзиратель их видел).
    Надзиратель смотрит их своими правами — спрашиваем его.

    Ничего не спрашиваем, если порт держим **мы** (мы и есть надзиратель).
    """
    try:
        import minigen_api
        if getattr(minigen_api, "SERVING", False):
            return None
        data = minigen_api.status()
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict) or "daemons" not in data:
        return None
    return data


def _ask_supervisor(path: str, timeout: int = 90) -> dict[str, Any] | None:
    """Попросить надзирателя сделать что-то с демонами (None — не смог)."""
    try:
        import minigen_api
        if getattr(minigen_api, "SERVING", False):
            return None
        data = minigen_api.call_or_none(path, timeout=timeout)
    except Exception:  # noqa: BLE001
        return None
    if not data:
        return None
    if data.get("error"):
        return {"ok": False, "error": str(data["error"])}
    return data


def status() -> dict[str, Any]:
    """Состояние демонов: кто жив, чем занят, где лежит скрипт.

    С 23.11 (Ф6) старая панель и её супервизор архивированы — демонов держит
    сама программа «МиниГен». Поэтому смотрим на процессы демонов, а не на
    порт 8098.

    ⚠️ Сначала спрашиваем надзирателя (фоновый режим): он смотрит демонов
    своими правами. Окно, запущенное обычным пользователем, командные строки
    демонов, поднятых с повышенными правами, не читает (WMI отдаёт пустоту)
    ⇒ окно показывало «демоны 0/3» при живых демонах (живой случай 24.11).
    """
    now = time.time()
    cached = _STATUS_CACHE.get("value")
    if cached is not None and now - float(_STATUS_CACHE.get("at") or 0.0) < STATUS_TTL:
        # Ответ свежий — отдаём его и не идём в WMI (см. `STATUS_TTL`).
        return copy.deepcopy(cached)
    result = _status_fresh()
    _STATUS_CACHE["at"] = now
    _STATUS_CACHE["value"] = result
    return copy.deepcopy(result)


def _status_fresh() -> dict[str, Any]:
    """Статус демонов — без кэша (кэш — в `status()`)."""
    remote = supervisor_view()
    if remote:
        out = dict(remote)
        supervisor = out.get("supervisor")
        if isinstance(supervisor, dict):
            supervisor = dict(supervisor)
            # «это окно» — по своему pid: ответ надзирателя говорил «это я».
            supervisor["is_self"] = int(supervisor.get("pid") or 0) == os.getpid()
            out["supervisor"] = supervisor
        return out
    found = daemon_pids_all()          # ОДИН вызов PowerShell на всех демонов
    out = []
    for spec in DAEMONS:
        pids = list(found.get(str(spec.get("script") or ""), []))
        path = script_path(spec)
        out.append({
            "name": spec["name"],
            "role": spec["role"],
            "script": str(path),
            "exists": path.is_file(),
            "alive": bool(pids),
            "pids": pids,
        })
    return {
        "daemons": out,
        "alive_count": len([d for d in out if d["alive"]]),
        "total": len(out),
        "checked_at": int(time.time() * 1000),
        # кто надзирает (по блокировке) — чтобы видеть дубль, а не гадать
        "supervisor": _supervisor_info(),
    }


def _child_env() -> dict[str, str]:
    """Окружение для демона: прокси-переменные из реестра (свежие).

    ⚠️ Два правила, оба нужны (промт КАРМАНА #499):
    1. `core.refresh_env()` — переменные пользователя из `HKCU\\Environment`
       (его правило для режимов «без окна» и «вкладка» — не трогаем);
    2. сверка с **реестром прокси машины** (`proxy-env.json`) — это источник
       правды о том, какой прокси сейчас жив. Реестр пользователя может
       отстать (Happ выключен ⇒ мёртвый порт), а демон пойдёт по нему.
    """
    try:
        from minigen_state import load_daemons
        core = load_daemons()["core"]
        core.refresh_env()
    except Exception:  # noqa: BLE001
        pass
    try:
        proxy_mod.reconcile()
    except Exception:  # noqa: BLE001 — окружение и так годится
        pass
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _supervisor_path(path: str, name: str = "") -> str:
    """Путь для надзирателя (имя демона — в адресе, экранируем)."""
    import urllib.parse
    if not name:
        return path
    return "%s?name=%s" % (path, urllib.parse.quote(name))


def start(spec: dict[str, str], grace: float = 0.0) -> dict[str, Any]:
    """Поднять демона, если он не жив. Отсоединённо — переживёт окно.

    `grace` — пауза перед проверкой. Нужна, когда демон только что умер:
    он умеет поднимать себя сам (при изменении файла), и без паузы программа
    подняла бы вторую копию (урок 22.11: две копии лечащего брали аккаунты
    у Кармана дважды).

    ⚠️ Живой случай 24.11: демоны, поднятые с повышенными правами, окно
    не видит (WMI не отдаёт их командные строки) ⇒ «не нашёл» ≠ «не
    работает» ⇒ поднялся бы второй экземпляр. Поэтому сначала спрашиваем
    надзирателя — он смотрит демонов своими правами.
    """
    if grace:
        time.sleep(grace)
    remote = _ask_supervisor(_supervisor_path("/start", spec.get("script") or ""))
    if remote is not None:
        return remote
    existing = daemon_pids(spec)
    if existing:
        return {"ok": True, "already": True, "pids": existing,
                "note": "уже работает — второй не поднимаю"}
    path = script_path(spec)
    if not path.is_file():
        return {"ok": False, "error": "нет скрипта: %s" % path}
    # ⚠️ Демон должен быть БЕЗ консоли. Проверено на этой машине (23.11):
    # `DETACHED_PROCESS` даёт демону консоли нет вовсе (`GetConsoleWindow()`
    # = 0) — окно мигает не он, а его ДЕТИ: дочерний `powershell`/`cmd`
    # без `CREATE_NO_WINDOW` получает свою консоль. Поэтому флаг обязателен
    # на каждом дочернем запуске (см. `minimax-netwatch.py`, `minimax-switch.py`,
    # `minimax-autheal.py`), а не только здесь.
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
             | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # ⚠️ Вывод демона — **в файл**, а не в `DEVNULL` (живой случай 06.12,
    # промт КАРМАНА #1403): демон упал, а след его traceback'а исчез — и
    # задача «программа осталась без этой функции» ушла в КАРМАН без причины.
    # Теперь след есть: последние строки журнала попадают в отчёт о сбое.
    log_path = daemon_log_path(spec)
    handle = None
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(log_path, "a", encoding="utf-8", errors="replace")
        handle.write("=== %s: запуск %s ===\n"
                     % (spec.get("name"), time.strftime("%Y-%m-%d %H:%M:%S")))
        handle.flush()
    except OSError:
        handle = None
    try:
        proc = subprocess.Popen(["python", str(path)], cwd=str(_bin()), env=_child_env(),
                                stdin=subprocess.DEVNULL,
                                stdout=handle if handle is not None else subprocess.DEVNULL,
                                stderr=handle if handle is not None else subprocess.DEVNULL,
                                creationflags=flags)
    except OSError as exc:
        return {"ok": False, "error": "не запустился: %s" % exc}
    finally:
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
    _trim_daemon_log(log_path)
    deadline = time.time() + START_TIMEOUT
    while time.time() < deadline:
        pids = daemon_pids(spec)
        if pids:
            return {"ok": True, "already": False, "pids": pids, "pid": proc.pid}
        time.sleep(1)
    return {"ok": False, "error": "процесс не появился за %d с" % START_TIMEOUT}


def stop(spec: dict[str, str]) -> dict[str, Any]:
    """Остановить демона (вместе с деревом процессов).

    ⚠️ Как и в `start`: не видимый окном демон (повышенные права) мы
    останавливаем через надзирателя — иначе он бы и не остановился.

    ⚠️ Здесь же — **отметка «остановлен по плану»** (до остановки, а не
    после): иначе надзиратель успевает увидеть «демон упал» и отправить
    задачу «починить программу» про остановку, которую заказала сама
    программа (промты КАРМАНА #1391, #1409, #1422).

    ⚠️ Если останавливать было **нечего** (демон не работал) — отметку снимаем:
    её не съест никакая смерть, а висящая отметка проглотила бы настоящее
    падение в окне `PLANNED_WINDOW`.
    """
    mark_planned(spec)
    remote = _ask_supervisor(_supervisor_path("/stop", spec.get("script") or ""))
    if remote is not None:
        if str(remote.get("note") or "") == "не работал":
            clear_planned(spec)
        return remote
    pids = daemon_pids(spec)
    if not pids:
        clear_planned(spec)
        return {"ok": True, "note": "не работал"}
    for pid in pids:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, text=True, timeout=90,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    deadline = time.time() + 30
    while time.time() < deadline:
        if not daemon_pids(spec):
            return {"ok": True, "pids": pids}
        time.sleep(1)
    return {"ok": False, "pids": pids, "error": "процесс не ушёл"}


def restart(spec: dict[str, str]) -> dict[str, Any]:
    """Перезапустить демона — целиком через надзирателя, если он есть.

    ⚠️ Остановка и запуск по отдельности проходят через надзирателя (см.
    `start` и `stop`), поэтому и перезапуск — через него: демоны с
    повышенными правами окно не видит и не смогло бы перезапустить.

    ⚠️ Отметка «остановили по плану» после перезапуска **снимается**: демон
    умер и снова жив — надзиратель (опрос раз в минуту) этой смерти может
    вообще не увидеть, и висящая отметка проглотила бы настоящее падение.
    Если перезапуск **не удался** — отметка тоже снята: демон остался лежать,
    вот это уже сбой программы, и надзиратель должен его сообщить.
    """
    remote = _ask_supervisor(_supervisor_path("/restart", spec.get("script") or ""))
    if remote is not None:
        clear_planned(spec)
        return remote
    stopped = stop(spec)
    time.sleep(2)
    started = start(spec)
    clear_planned(spec)
    return {"ok": bool(stopped.get("ok") and started.get("ok")),
            "stopped": stopped, "started": started}


def by_name(name: str) -> dict[str, str]:
    for spec in DAEMONS:
        if spec["name"] == name or spec["script"] == name:
            return spec
    return {}


def start_all() -> dict[str, Any]:
    """Поднять всех — через надзирателя, если он есть (см. `start`)."""
    remote = _ask_supervisor("/start-all")
    if remote is not None:
        return remote
    return {"results": [dict(start(spec), name=spec["name"]) for spec in DAEMONS]}


def stop_all() -> dict[str, Any]:
    """Остановить всех — через надзирателя, если он есть (см. `stop`)."""
    remote = _ask_supervisor("/stop-all")
    if remote is not None:
        return remote
    return {"results": [dict(stop(spec), name=spec["name"]) for spec in DAEMONS]}


def restart_all() -> dict[str, Any]:
    """Перезапустить всех — через надзирателя, если он есть (см. `restart`)."""
    remote = _ask_supervisor("/restart-all")
    if remote is not None:
        return remote
    return {"results": [dict(restart(spec), name=spec["name"]) for spec in DAEMONS]}


def _core() -> Any | None:
    """Ядро демонов (`minigen_core`) — если оно доступно на машине."""
    try:
        from minigen_state import load_daemons
        return load_daemons()["core"]
    except Exception:  # noqa: BLE001 — ядра может не быть (старая раскатка)
        return None


def _planned_file() -> Path:
    """Файл отметок «остановили по плану» (общий для всех процессов)."""
    return (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
            / "minigen-gui" / "daemon-planned.json")


def _read_planned_marks() -> dict[str, float]:
    """Отметки «остановили по плану» — из файла (битый файл ⇒ пусто).

    Формат — тот же, что у ядра (`minigen_core`): `{скрипт: миллисекунды}`.
    """
    try:
        raw = _planned_file().read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, float] = {}
    for key, value in data.items():
        try:
            out[str(key)] = float(value)
        except (TypeError, ValueError):
            continue
    return out


def _write_planned_marks(data: dict[str, float]) -> None:
    """Записать отметки — атомарно (читают их разные процессы)."""
    try:
        path = _planned_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def mark_planned(spec: dict[str, str]) -> None:
    """Отметить: этого демона программа остановила **сама** (по плану).

    ⚠️ Живой случай 05–06.12 (промты КАРМАНА #1391, #1409, #1422): программа
    сама останавливает демонов — перезапуск контура после смены прокси
    (`minigen_api.restart_contour`), перезапуск демона из окна, раскатка.
    Надзиратель видел это как «демон упал» ⇒ в корзину КАРМАНА уходила задача
    «починить программу», хотя чинить было нечего: демон поднимался снова.

    ⚠️ Ядро на машине может быть **старше** программы (раскатка ещё не
    прошла) ⇒ отметку пишем и сами, в тот же файл (см. `minigen_core`).
    """
    key = str(spec.get("script") or "")
    if not key:
        return
    core = _core()
    marker = getattr(core, "mark_daemon_planned", None) if core else None
    if callable(marker):
        try:
            marker(key)
        except Exception:  # noqa: BLE001 — отметка не должна ломать остановку
            pass
    else:
        marks = _read_planned_marks()
        marks[key] = int(time.time() * 1000)
        _write_planned_marks(marks)
    _PLANNED_STOPS[key] = time.time()


def was_planned(spec: dict[str, str], window: float = PLANNED_WINDOW) -> bool:
    """Останавливали ли этого демона по плану (программа, окно, раскатка)?"""
    key = str(spec.get("script") or "")
    if not key:
        return False
    core = _core()
    checker = getattr(core, "daemon_was_planned", None) if core else None
    if callable(checker):
        try:
            if checker(key):
                return True
        except Exception:  # noqa: BLE001
            pass
    else:
        # ядро на машине ещё старое ⇒ читаем файл сами (тот же формат).
        at = _read_planned_marks().get(key)
        if isinstance(at, (int, float)) and (time.time() * 1000 - at) <= window * 1000:
            return True
    at = _PLANNED_STOPS.get(key)
    if not at:
        return False
    if (time.time() - at) > window:
        _PLANNED_STOPS.pop(key, None)
        return False
    return True


def clear_planned(spec: dict[str, str]) -> None:
    """Снять отметку «остановили по плану» — она **использована**.

    ⚠️ Отметка живёт одна смерть: демона остановили по плану, надзиратель
    увидел смерть и не отправил ложную задачу ⇒ отметка больше не нужна.
    Без этого она висела бы ещё минут пять, и **настоящее** падение в этом
    окне осталось бы без отчёта.
    """
    key = str(spec.get("script") or "")
    if not key:
        return
    _PLANNED_STOPS.pop(key, None)
    marks = _read_planned_marks()
    if key in marks:
        marks.pop(key, None)
        _write_planned_marks(marks)


def _crash_text(spec: dict[str, str], raised: bool = True) -> str:
    """Честный текст сбоя: что **на самом деле** случилось с демоном.

    ⚠️ Промт КАРМАНА #1409: прежний текст («программа осталась без этой
    функции») был неправдой: надзиратель поднимает демона через минуту ⇒
    программа **не** оставалась без функции (живой случай 05–06.12: журнал
    машины — «ДЕМОНЫ: сетевой сторож не жил — поднял (pid 25856)»).
    Правда — в двух случаях: демон снова жив (чинить надо его код) либо он
    остался лежать (вот тогда программа осталась без этой функции).

    ⚠️ Причина падения в текст **не** входит: она меняется от падения к
    падению, а текст задачи должен оставаться прежним (окно повторов, промт
    #185). Причина — отдельным отчётом (см. `_report_death_reason`).
    """
    name = str(spec.get("name") or spec.get("script") or "")
    role = str(spec.get("role") or "")
    if raised:
        return ("демон «%s» (%s) упал — но он снова жив "
                "(чинить надо его код)" % (name, role))
    return ("демон «%s» (%s) упал и не поднялся — программа осталась без "
            "этой функции" % (name, role))


def _report_crash(text: str) -> None:
    """Сбой программы — в «ящик отчётов» (промт КАРМАНА #185).

    Отчёт с видом `crash` доходит до «Управляющего» как **задача**: починить
    код и выпустить обновление. Падение демона — это не «ошибка инструмента»:
    за демоном стоит целая функция программы (аккаунты, сеть, сессии).

    ⚠️ Промт КАРМАНА #1409: отчёт уходит **после** подъёма демона и говорит,
    чем кончилось: демон снова жив (чинить надо его код) или остался лежать
    (вот тогда программа осталась без этой функции).
    """
    try:
        from minigen_state import load_daemons
        import minigen_errors as errors_mod
        errors_mod.report_crash(load_daemons()["core"], text)
    except Exception:  # noqa: BLE001 — отчёт не должен ронять надзирателя
        pass


def _report_detail(text: str) -> None:
    """Подробность сбоя — **отдельным** отчётом (задачей не станет).

    ⚠️ Живой случай 06.12 (промт КАРМАНА #1403): «демон «лечащий» упал —
    программа осталась без этой функции» — а **почему** он упал, в отчёте не
    было. Задача «починить код» без причины — тупик.

    Отдельный отчёт (вид `daemon`, уровень `warn`) лежит **рядом** с отчётом
    о сбое в ленте отчётов, поэтому причина видна сразу, но **не** ломает
    отпечаток сбоя: текст задачи остаётся тем же — иначе одно и то же
    падение уходило бы Управляющему каждый раз отдельной задачей (петля из
    промта #185).
    """
    try:
        from minigen_state import load_daemons
        load_daemons()["core"].report("warn", "daemon", text)
    except Exception:  # noqa: BLE001
        pass


def _log_daemon(text: str) -> None:
    """Строка в журнал программы (её читает и человек, и нейросеть)."""
    try:
        from minigen_state import load_daemons
        load_daemons()["core"].log(text)
    except Exception:  # noqa: BLE001
        pass


def _report_daemon_death(spec: dict[str, str], raised: bool = True,
                         tail: list[str] | None = None) -> None:
    """Демон упал — сказать **чем кончилось** и **почему** он упал.

    ⚠️ Живой случай 06.12 (промт КАРМАНА #1403): демон «лечащий» (аккаунты)
    упал, программа осталась без этой функции — и задача ушла в КАРМАН с
    текстом без причины. Править нечего ⇒ задача мертва. Отсюда **два**
    отчёта: отчёт о сбое (задача) и отдельный отчёт с причиной (виден
    рядом, но задачей не становится).

    ⚠️ Промт КАРМАНА #1409: текст отчёта о сбое говорит **правду** — демон
    снова жив (чинить надо его код) или остался лежать (вот тогда программа
    осталась без этой функции). Текст **стабилен** для одного исхода ⇒
    окно повторов (промт #185) работает: одно и то же падение не плодит
    задачи. Причина в текст **не** входит — она меняется от падения к
    падению и живёт в отдельном отчёте.

    ⚠️ `tail` — хвост журнала демона, снятый **до** подъёма (см.
    `_supervise_pass`): подъём пишет в журнал «=== запуск ===» и затирает
    след с причиной. Если хвост не передан — читаем сами.
    """
    _report_crash(_crash_text(spec, raised=raised))
    if tail is None:
        tail = daemon_log_tail(spec)
    _report_death_reason(spec, tail)


def _report_death_reason(spec: dict[str, str], tail: list[str]) -> None:
    """Причина падения — отдельным отчётом и строкой в журнал."""
    name = str(spec.get("name") or "")
    role = str(spec.get("role") or "")
    if not tail:
        # Следа нет — демона убили извне (или он умер молча). Молчание не
        # выдаём за причину: говорим, что следа не осталось.
        _report_detail("демон «%s» (%s): в журнале демона нет ни строки — "
                       "убит извне (журнал: %s)"
                       % (name, role, daemon_log_path(spec)))
        _log_daemon("ДЕМОНЫ: %s упал — в журнале демона нет ни строки "
                    "(убит извне?)" % name)
        return
    reason = " / ".join(tail)
    _report_detail("демон «%s» (%s): %s" % (name, role, reason))
    _log_daemon("ДЕМОНЫ: %s упал — причина: %s" % (name, reason))


def classify_death(spec: dict[str, str], was_alive: bool, alive: bool,
                   stamp: tuple[int, int],
                   seen_stamp: tuple[int, int] | None) -> str:
    """Что случилось с демоном: `alive` / `planned` / `crash` / `none`.

    - `alive` — демон жив;
    - `planned` — демон умер, **но файл скрипта заменили** ⇒ это плановая
      замена кода (раскатка), а не сбой программы;
    - `crash` — демон умер сам ⇒ это сбой программы (задача «починить код»);
    - `none` — демон и не жил, и не умер (первый проход надзирателя) либо
      падение, которое программа не считает своим (промт #1190).

    ⚠️ Живой случай 06.12 (промт КАРМАНА #1403): раньше плановую замену
    отличали только по «файл моложе пяти минут» — а надзиратель замечает
    смерть демона **через минуты** (файл демона в это время уже старый) ⇒
    раскатка рождала ложную задачу «программа осталась без этой функции».
    Теперь сравниваем отпечаток файла, каким он был, **пока демон был жив**.
    """
    if alive:
        return "alive"
    if not was_alive:
        return "none"
    if seen_stamp and stamp != seen_stamp:
        return "planned"
    if _just_replaced(spec):
        return "planned"
    if str(spec.get("script") or "") in NO_CRASH_REPORT:
        return "none"
    return "crash"


def _just_replaced(spec: dict[str, str]) -> bool:
    """Скрипт демона только что положили на место (раскатка) — не сбой.

    ⚠️ Раскатка **останавливает** демонов и поднимает их заново. Если
    надзиратель увидит их мёртвыми в этот момент — это не падение программы,
    а плановая операция. Признак — свежий файл скрипта (раскатка его только
    что скопировала). Без этой проверки раскатка рождала бы ложную задачу
    «починить программу» (риск петли из промта #185).
    """
    try:
        path = script_path(spec)
        if not path.is_file():
            return False
        return (time.time() - path.stat().st_mtime) < 300
    except OSError:
        return False


def _supervise_pass(alive_seen: dict[str, bool],
                    stamps: dict[str, tuple[int, int]] | None = None) -> None:
    """Один проход надзора: проверить демонов, поднять упавшего, отметить сбой.

    ⚠️ Промт КАРМАНА #185: демон, который **был жив и упал**, — это сбой самой
    программы ⇒ отчёт с видом `crash` ⇒ задача «Управляющему» (починить код
    и выпустить обновление). Отчёт идёт только по переходу «жив → мёртв»:
    при старте программы демоны ещё не подняты — это не сбой.

    ⚠️ Промт КАРМАНА #1409: сбой **не** значит «программа осталась без
    функции»: демона поднимают сразу же (GRACE + старт). Поэтому отчёт
    уходит **после** подъёма и говорит, что вышло: демон снова жив (чинить
    надо его код) или остался лежать (вот тогда программа осталась без этой
    функции).

    ⚠️ Промт КАРМАНА #1403: отпечаток файла демона, каким он был, пока демон
    был жив, — плановую замену кода (раскатка) от падения отличает.

    ⚠️ Промт КАРМАНА #1409: остановка **по плану** — не сбой: программа сама
    останавливает демонов (перезапуск контура после смены прокси, перезапуск
    из окна, раскатка). Такие остановки помечены заранее (`mark_planned`).
    """
    if stamps is None:
        stamps = {}
    for spec in DAEMONS:
        try:
            key = str(spec.get("script") or "")
            alive = bool(daemon_pids(spec))
            was_alive = bool(alive_seen.get(key))
            alive_seen[key] = alive
            stamp = script_stamp(spec)
            if alive:
                # Живой демон ⇒ запоминаем отпечаток его файла: если файл
                # поменяют, а демон потом умрёт — это плановая замена кода.
                stamps[key] = stamp
                continue
            verdict = classify_death(spec, was_alive, alive, stamp, stamps.get(key))
            planned = bool(verdict == "planned" or was_planned(spec))
            if planned:
                # Отметка использована: падение, которое мы сейчас увидели, —
                # это и есть плановый останов. Настоящее падение (если будет)
                # отчёт получит.
                clear_planned(spec)
            crash = bool(verdict == "crash" and not planned)
            # След читаем **до** подъёма: подъём пишет в журнал демона
            # «=== запуск ===» и затирает хвост с причиной.
            tail = daemon_log_tail(spec) if crash else []
            res = start(spec, grace=GRACE)
            if res.get("ok"):
                # ⚠️ Честно в журнале: демон мог подняться **сам** (умеет
                # перезапускаться сам) — тогда мы его не поднимали, а нашли.
                how = "нашёл живым" if res.get("already") else "поднял"
                _log_daemon("ДЕМОНЫ: %s не жил — %s (pid %s)"
                            % (spec["name"], how, (res.get("pids") or ["—"])[0]))
            if planned:
                _log_daemon("ДЕМОНЫ: %s упал — остановлен по плану (программа "
                            "останавливала его сама), это не сбой" % spec["name"])
            elif crash:
                _report_daemon_death(spec, raised=bool(res.get("ok")),
                                     tail=tail)
        except Exception:  # noqa: BLE001
            pass


def supervise_loop(stop_flag: threading.Event | None = None,
                    lock: minigen_lock.SupervisorLock | None = None) -> None:
    """Следить за демонами: поднимать упавшего (пока программа жива).

    Вызывается из фонового потока моста. Остановка — через `stop_flag`.

    ⚠️ Пауза перед подъёмом (GRACE) — обязательна: демон умеет поднимать
    себя сам, когда его файл изменился (раскатка). Без паузы программа
    подняла бы вторую копию, а две копии лечащего брали аккаунты у КАРМАНА
    дважды (урок 22.11).

    ⚠️ Надзиратель — **один**. Блокировка (`minigen_lock`) достаётся тому
    процессу, кто первый её взял; остальные молча ждут своей очереди (и
    подхватят надзор, если владелец умрёт — блокировку снимет ОС). Поэтому
    окно программы и фоновая копия не мешают друг другу.

    ⚠️ Промт КАРМАНА #185: демон, который **был жив и упал**, — это сбой самой
    программы ⇒ отчёт с видом `crash` ⇒ задача «Управляющему» (починить код
    и выпустить обновление). Отчёт идёт только по переходу «жив → мёртв»:
    при старте программы демоны ещё не подняты — это не сбой.
    """
    stop_flag = stop_flag or threading.Event()
    lock = lock if lock is not None else minigen_lock.get_lock()
    alive_seen: dict[str, bool] = {}
    # Отпечаток файла демона, каким он был, пока демон был жив: если файл
    # поменяли, а демон после этого умер — это **плановая замена кода**, а не
    # сбой (живой случай 06.12, промт КАРМАНА #1403).
    stamps: dict[str, tuple[int, int]] = {}
    while not stop_flag.is_set():
        if not lock.acquire():
            # надзиратель есть — второй не нужен (две копии лечащего брали
            # аккаунты у КАРМАНА дважды)
            stop_flag.wait(RESPAWN_EVERY)
            continue
        _supervise_pass(alive_seen, stamps)
        stop_flag.wait(RESPAWN_EVERY)
