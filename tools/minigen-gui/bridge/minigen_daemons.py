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

#: Сколько секунд отметка «демона остановили по плану» считается свежей.
#:
#: ⚠️ Промт КАРМАНА #1409: программа останавливает демонов **сама** (перезапуск
#: контура после смены прокси, перезапуск из окна, раскатка). Надзиратель видел
#: такой останов как «демон упал» ⇒ в корзину КАРМАНА уходила задача «починить
#: программу» про остановку, которую заказала сама программа (живые случаи
#: 05–06.12: промты #1391, #1409).
PLANNED_WINDOW = 300

#: Отметки «остановили по плану» — **в памяти** процесса (запасной путь, если
#: ядро на машине ещё старше программы и в нём этих функций нет). Основной
#: путь — файл на диске (см. `minigen_core.mark_daemon_planned`): останавливает
#: один экземпляр программы (окно), а замечает другой (фоновый надзиратель).
_PLANNED_STOPS: dict[str, float] = {}

#: Потолок файла ошибок демона (больше — подрезаем хвост).
DAEMON_LOG_MAX = 256 * 1024
DAEMON_LOG_KEEP = 64 * 1024


#: Папка с ошибками демонов (туда пишем их stderr — там traceback).
def _logs_dir() -> Path:
    return (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
            / "minigen-gui" / "daemon-logs")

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
    # ⚠️ stderr демона уходит **в файл**, а не в `DEVNULL`: упавший демон
    # оставлял после себя нулевой след, и задача «починить программу» уходила
    # в корзину КАРМАНА без единого слова о причине (живые случаи 05–06.12:
    # промты #1391, #1409). stdout оставляем в `DEVNULL` — демон пишет в
    # общий журнал сам (`core.log`), второй раз это писать незачем.
    err_path = daemon_log_path(spec)
    err_file = None
    try:
        err_path.parent.mkdir(parents=True, exist_ok=True)
        _rotate_daemon_log(err_path)
        err_file = open(err_path, "ab")
    except OSError:
        err_file = None
    try:
        proc = subprocess.Popen(["python", str(path)], cwd=str(_bin()), env=_child_env(),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=err_file if err_file is not None else subprocess.DEVNULL,
                                creationflags=flags)
    except OSError as exc:
        return {"ok": False, "error": "не запустился: %s" % exc}
    finally:
        if err_file is not None:
            try:
                err_file.close()      # ребёнок держит свой дескриптор
            except OSError:
                pass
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
    """
    mark_planned(spec)
    remote = _ask_supervisor(_supervisor_path("/stop", spec.get("script") or ""))
    if remote is not None:
        return remote
    pids = daemon_pids(spec)
    if not pids:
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
    """
    remote = _ask_supervisor(_supervisor_path("/restart", spec.get("script") or ""))
    if remote is not None:
        return remote
    stopped = stop(spec)
    time.sleep(2)
    started = start(spec)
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


def daemon_log_path(spec: dict[str, str]) -> Path:
    """Файл ошибок демона — туда пишем его stderr (там traceback)."""
    name = Path(str(spec.get("script") or "")).name or "daemon"
    return _logs_dir() / ("%s.err.log" % name)


def _rotate_daemon_log(path: Path) -> None:
    """Убрать прошлый след демона: свежий запуск — свежий файл.

    ⚠️ Старый файл не выбрасываем, а переименовываем: он и есть след падения,
    и читать его надо **до** подъёма демона (см. `_supervise_pass`).
    """
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return
        prev = path.with_name(path.stem + ".prev.log")
        path.replace(prev)
        _trim_daemon_log(prev)
    except OSError:
        pass


def _trim_daemon_log(path: Path) -> None:
    """Не дать файлу ошибок демона расти бесконечно (оставляем хвост)."""
    try:
        if not path.is_file() or path.stat().st_size < DAEMON_LOG_MAX:
            return
        data = path.read_bytes()
        path.write_bytes(data[-DAEMON_LOG_KEEP:])
    except OSError:
        pass


def daemon_error_tail(spec: dict[str, str], lines: int = 6) -> str:
    """Хвост ошибок демона (последние строки stderr) — короткой строкой.

    ⚠️ Раньше stderr демона уходил в `DEVNULL` ⇒ упавший демон не оставлял
    **никакого** следа: в корзину КАРМАНА уходила задача «починить программу»
    без единого слова о причине (живые случаи 05–06.12: промты #1391, #1409).
    Теперь след есть — и он едет вместе с задачей.
    """
    path = daemon_log_path(spec)
    try:
        if not path.is_file():
            return ""
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    tail = [line.strip() for line in text.splitlines() if line.strip()]
    if not tail:
        return ""
    return " / ".join(tail[-lines:])[:300]


def _crash_text(spec: dict[str, str], res: dict[str, Any], tail: str = "") -> str:
    """Честный текст сбоя: что **на самом деле** случилось с демоном.

    ⚠️ Раньше текст всегда был один: «демон упал — программа осталась без этой
    функции». Это было неправдой: надзиратель поднимает демона через минуту
    ⇒ программа **не** оставалась без функции. Правда — в двух случаях:
    демон упал и его подняли снова (чинить надо его код) либо демон упал и
    остался лежать (вот тогда программа без этой функции).
    """
    name = str(spec.get("name") or spec.get("script") or "")
    role = str(spec.get("role") or "")
    if res.get("ok") and res.get("already"):
        # демон поднялся сам (умеет перезапускаться сам) — программа лишь
        # убедилась, что он жив.
        text = ("демон «%s» (%s) упал — поднялся сам, сейчас жив "
                "(чинить надо его код)" % (name, role))
    elif res.get("ok"):
        text = ("демон «%s» (%s) упал — программа подняла его снова "
                "(чинить надо его код)" % (name, role))
    else:
        text = ("демон «%s» (%s) упал и не поднялся — программа осталась без "
                "этой функции" % (name, role))
    if tail:
        text += " | след в логе демона: %s" % tail
    return text


def _report_crash(spec: dict[str, str], res: dict[str, Any], tail: str = "") -> None:
    """Сбой программы — в «ящик отчётов» (промт КАРМАНА #185).

    Отчёт с видом `crash` доходит до «Управляющего» как **задача**: починить
    код и выпустить обновление. Падение демона — это не «ошибка инструмента»:
    программа осталась без половины своих функций.

    ⚠️ Промт КАРМАНА #1409: отчёт уходит **после** подъёма демона и говорит,
    чем кончилось: подняли снова (чинить надо код демона) или не подняли
    (вот тогда программа без этой функции).
    """
    text = _crash_text(spec, res, tail)
    try:
        from minigen_state import load_daemons
        import minigen_errors as errors_mod
        errors_mod.report_crash(load_daemons()["core"], text)
    except Exception:  # noqa: BLE001 — отчёт не должен ронять надзирателя
        pass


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


def _supervise_pass(alive_seen: dict[str, bool]) -> None:
    """Один проход надзора: проверить демонов, поднять упавшего, отметить сбой.

    ⚠️ Промт КАРМАНА #185: демон, который **был жив и упал**, — это сбой самой
    программы ⇒ отчёт с видом `crash` ⇒ задача «Управляющему» (починить код
    и выпустить обновление). Отчёт идёт только по переходу «жив → мёртв»:
    при старте программы демоны ещё не подняты — это не сбой.

    ⚠️ Сбой **не** значит «программа осталась без функции»: демона поднимают
    сразу же (GRACE + старт). Поэтому отправляем отчёт **после** подъёма и
    говорим, что вышло: подняли снова (чинить надо код демона) или не
    подняли (вот тогда программа без этой функции).

    ⚠️ Остановка **по плану** — не сбой: программа сама останавливает
    демонов (перезапуск контура после смены прокси, перезапуск из окна,
    раскатка). Такие остановки помечены заранее (`mark_planned`).
    """
    for spec in DAEMONS:
        try:
            key = str(spec.get("script") or "")
            alive = bool(daemon_pids(spec))
            was_alive = bool(alive_seen.get(key))
            alive_seen[key] = alive
            if alive:
                continue
            planned = was_planned(spec)
            crash = (was_alive and key not in NO_CRASH_REPORT
                     and not _just_replaced(spec) and not planned)
            if planned:
                # Отметка использована: падение, которое мы сейчас увидели, —
                # это и есть плановый останов. Настоящее падение (если будет)
                # отчёт получит.
                clear_planned(spec)
            # След читаем **до** подъёма: подъём уводит прошлый файл в сторону.
            tail = daemon_error_tail(spec) if crash else ""
            res = start(spec, grace=GRACE)
            if res.get("ok"):
                # ⚠️ Честно в журнале: демон мог подняться **сам** (умеет
                # перезапускаться сам) — тогда мы его не поднимали, а нашли.
                how = "нашёл живым" if res.get("already") else "поднял"
                try:
                    from minigen_state import load_daemons
                    load_daemons()["core"].log(
                        "ДЕМОНЫ: %s не жил — %s (pid %s)"
                        % (spec["name"], how, (res.get("pids") or ["—"])[0]))
                except Exception:  # noqa: BLE001
                    pass
            if crash:
                _report_crash(spec, res, tail)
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
    while not stop_flag.is_set():
        if not lock.acquire():
            # надзиратель есть — второй не нужен (две копии лечащего брали
            # аккаунты у КАРМАНА дважды)
            stop_flag.wait(RESPAWN_EVERY)
            continue
        _supervise_pass(alive_seen)
        stop_flag.wait(RESPAWN_EVERY)
