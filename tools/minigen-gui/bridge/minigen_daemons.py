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

#: Окно, в котором отметка «демона остановили по плану» считается свежей.
PLANNED_WINDOW = 300

#: Отметки «остановили по плану» — **в памяти** процесса (запасной путь, если
#: ядро на машине ещё старше программы и в нём этих функций нет). Основной
#: путь — файл на диске (см. `minigen_core.mark_daemon_planned`): останавливает
#: один экземпляр программы (окно), а смотрит другой (фоновый надзиратель).
#:
#: ⚠️ Вместе со временем — **pid'ы остановленных процессов**: надзиратель знает,
#: какой процесс видел живым, и сверяется с ними. Иначе настоящий сбой прятался
#: бы за чужим знаком (знак живёт пять минут) — то же ложное «всё в порядке»,
#: только с другой стороны.
_PLANNED_STOPS: dict[str, dict[str, Any]] = {}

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
    программа (живой случай 06.12, промт КАРМАНА #1422: «СЕТЬ: контур
    перезапущен» в 21:30:24 ⇒ через четыре минуты ложная задача).

    ⚠️ Знак несёт **pid'ы** остановленных процессов: кто останавливает, тот и
    знает, кого остановил. Надзиратель потом сверяется с pid'ами, которые
    видел живыми, — иначе настоящий сбой спрятался бы за чужим знаком.

    ⚠️ Знак ставим, только если pid'ы **знаем**: окно без прав читать WMI
    демонов не видит ⇒ остановит их надзиратель, и он же поставит знак с
    pid'ами. Знак без pid'ов спрятал бы настоящий сбой.
    """
    pids = daemon_pids(spec)
    if pids:
        mark_planned(spec, pids=pids)
    remote = _ask_supervisor(_supervisor_path("/stop", spec.get("script") or ""))
    if remote is not None:
        return remote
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


def mark_planned(spec: dict[str, str], pids=None) -> None:
    """Отметить: этого демона программа остановила **сама** (по плану).

    ⚠️ Живой случай 06.12 (промт КАРМАНА #1422): программа останавливает
    демонов не только при замене кода (это ловит отпечаток файла, промт
    #1403), но и **просто так**: сетевой сторож после смены прокси зовёт
    «перезапуск контура» (`minigen_api.restart_contour`) — лечащему и сторожу
    сессий нужны свежие прокси-переменные; окно владельца жмёт «перезапуск
    демона». Отпечаток файла тут **не поменялся** ⇒ надзиратель видел
    «демон упал» ⇒ в корзину КАРМАНА уходила задача «починить программу»,
    хотя чинить было нечего: демон поднимался снова через минуту.

    Знак — **на диске**: останавливает один экземпляр программы (окно), а
    смотрит другой (фоновый надзиратель).

    ⚠️ `pids` — какие процессы остановили. Кто останавливает, тот и знает
    pid (кого не видно — того и не остановить); сверка pid'ов — обязательная
    часть: иначе знак пятиминутной давности спрятал бы **настоящий** сбой.
    """
    key = str(spec.get("script") or "")
    if not key:
        return
    seen = _clean_pids(pids)
    core = _core()
    marker = getattr(core, "mark_daemon_planned", None) if core else None
    if callable(marker):
        try:
            marker(key, pids=seen)
        except TypeError:
            # ядро на машине старше: знак без pid ⇒ по нему не судим
            pass
        except Exception:  # noqa: BLE001 — отметка не должна ломать остановку
            pass
    _PLANNED_STOPS[key] = {"at": time.time(), "pids": seen}


def was_planned(spec: dict[str, str], pids=None,
                window: float = PLANNED_WINDOW) -> bool:
    """Останавливали ли этого демона по плану (программа, окно, раскатка)?

    ⚠️ `pids` — те процессы, которые надзиратель видел **живыми**. Если знак
    называет другие pid'ы — это не та остановка ⇒ падение настоящее.

    ⚠️ Если надзиратель **не знает**, какой процесс видел живым (а это бывает
    только в первом проходе, когда демона он ещё не видел), ни одному знаку
    не верим: вердикт не должен зависеть от чужого файла на машине.
    """
    key = str(spec.get("script") or "")
    if not key:
        return False
    seen = _clean_pids(pids)
    if not seen:
        return False
    core = _core()
    checker = getattr(core, "daemon_was_planned", None) if core else None
    if callable(checker):
        try:
            if checker(key, pids=seen):
                return True
        except TypeError:
            # ядро на машине старше (знак без pid) ⇒ по нему не судим
            pass
        except Exception:  # noqa: BLE001
            pass
    entry = _PLANNED_STOPS.get(key)
    if not entry:
        return False
    at = float(entry.get("at") or 0.0)
    if not at:
        return False
    if (time.time() - at) > window:
        _PLANNED_STOPS.pop(key, None)
        return False
    marked = _clean_pids(entry.get("pids"))
    if not marked:
        # остановил тот, кто демонов не видел ⇒ верим по имени
        return True
    if not seen:
        # надзиратель не знает, какой процесс видел живым ⇒ не верим
        return False
    return bool(set(marked) & set(seen))


def _clean_pids(pids) -> list[int]:
    """Pid'ы — списком целых (пустой список = «не знали»)."""
    if pids is None:
        return []
    if isinstance(pids, (int, float)):
        pids = [pids]
    out: list[int] = []
    try:
        for pid in pids:
            value = int(pid)
            if value > 0:
                out.append(value)
    except (TypeError, ValueError):
        return []
    return out


def _report_crash(text: str) -> None:
    """Сбой программы — в «ящик отчётов» (промт КАРМАНА #185).

    Отчёт с видом `crash` доходит до «Управляющего» как **задача**: починить
    код и выпустить обновление. Падение демона — это не «ошибка инструмента»:
    программа осталась без половины своих функций.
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


def _report_daemon_death(spec: dict[str, str]) -> None:
    """Демон упал — сказать **почему** он упал.

    ⚠️ Живой случай 06.12 (промт КАРМАНА #1403): демон «лечащий» (аккаунты)
    упал, программа осталась без этой функции — и задача ушла в КАРМАН с
    текстом без причины. Править нечего ⇒ задача мертва.

    Теперь: отчёт о сбое — с прежним **стабильным** текстом (отпечаток тот
    же ⇒ окно повторов работает), а рядом — отдельный отчёт с причиной:
    последние строки журнала демона.
    """
    name = str(spec.get("name") or "")
    role = str(spec.get("role") or "")
    _report_crash("демон «%s» (%s) упал — программа осталась без этой функции"
                  % (name, role))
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


def _report_outcome(spec: dict[str, str], res: dict[str, Any]) -> None:
    """Итог падения — **рядом** с отчётом о сбое (текст задачи не трогаем).

    ⚠️ Живой случай 06.12 (промт КАРМАНА #1391): «программа осталась без этой
    функции» — неправда, если демона подняли снова (надзиратель поднимает его
    через минуту). Правда о последствиях — отдельным отчётом: текст задачи
    остаётся **стабильным** (иначе одно и то же падение уходило бы
    Управляющему каждый раз отдельной задачей — петля из промта #185), а видно,
    что вышло на самом деле.
    """
    name = str(spec.get("name") or "")
    role = str(spec.get("role") or "")
    if res.get("ok"):
        _report_detail("демон «%s» (%s): программа подняла его снова — "
                       "функция на месте" % (name, role))
    else:
        _report_detail("демон «%s» (%s): подняться не удалось — программа "
                       "осталась без этой функции" % (name, role))


def classify_death(spec: dict[str, str], was_alive: bool, alive: bool,
                   stamp: tuple[int, int],
                   seen_stamp: tuple[int, int] | None,
                   seen_pids=None) -> str:
    """Что случилось с демоном: `alive` / `planned` / `crash` / `none`.

    - `alive` — демон жив;
    - `planned` — демон умер, **но его остановили по плану** ⇒ это не сбой
      программы (две причины: заменили файл скрипта — раскатка; или остановку
      заказала сама программа — перезапуск контура, перезапуск из окна);
    - `crash` — демон умер сам ⇒ это сбой программы (задача «починить код»);
    - `none` — демон и не жил, и не умер (первый проход надзирателя) либо
      падение, которое программа не считает своим (промт #1190).

    ⚠️ Живой случай 06.12 (промт КАРМАНА #1403): раньше плановую замену
    отличали только по «файл моложе пяти минут» — а надзиратель замечает
    смерть демона **через минуты** (файл демона в это время уже старый) ⇒
    раскатка рождала ложную задачу «программа осталась без этой функции».
    Теперь сравниваем отпечаток файла, каким он был, **пока демон был жив**.

    ⚠️ Живой случай 06.12 (промт КАРМАНА #1422): отпечаток файла тут **не
    поменялся** — программа остановила демона сама (перезапуск контура после
    смены прокси: «СЕТЬ: контур перезапущен» в 21:30:24 ⇒ ложная задача в
    21:34). Такие остановки помечены заранее (`mark_planned`) ⇒ «planned».

    ⚠️ `seen_pids` — какие процессы надзиратель видел **живыми**. Знак
    «по плану» сверяется с ними: знак чужого pid'а — это **не** наша
    остановка ⇒ падение настоящее (иначе знак пятиминутной давности спрятал
    бы настоящий сбой).
    """
    if alive:
        return "alive"
    if not was_alive:
        return "none"
    if seen_stamp and stamp != seen_stamp:
        return "planned"
    if _just_replaced(spec):
        return "planned"
    if was_planned(spec, pids=seen_pids):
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
    # Pid'ы, какими надзиратель видел демона живым: по ним сверяется знак
    # «остановили по плану» (знак чужого pid'а — настоящий сбой).
    pids_seen: dict[str, list[int]] = {}
    while not stop_flag.is_set():
        if not lock.acquire():
            # надзиратель есть — второй не нужен (две копии лечащего брали
            # аккаунты у КАРМАНА дважды)
            stop_flag.wait(RESPAWN_EVERY)
            continue
        for spec in DAEMONS:
            try:
                key = str(spec.get("script") or "")
                pids = daemon_pids(spec)
                alive = bool(pids)
                was_alive = bool(alive_seen.get(key))
                alive_seen[key] = alive
                stamp = script_stamp(spec)
                verdict = classify_death(spec, was_alive, alive, stamp,
                                         stamps.get(key), pids_seen.get(key))
                if alive:
                    stamps[key] = stamp
                    pids_seen[key] = _clean_pids(pids)
                elif verdict == "planned":
                    _log_daemon("ДЕМОНЫ: %s упал — остановлен по плану "
                                "(замена кода или команда самой программы), "
                                "это не сбой" % spec["name"])
                elif verdict == "crash":
                    _report_daemon_death(spec)
                if not alive:
                    res = start(spec, grace=GRACE)
                    if res.get("ok"):
                        try:
                            from minigen_state import load_daemons
                            load_daemons()["core"].log(
                                "ДЕМОНЫ: %s не жил — поднял (pid %s)"
                                % (spec["name"], (res.get("pids") or ["—"])[0]))
                        except Exception:  # noqa: BLE001
                            pass
                    # ⚠️ Живой случай 06.12 (промт КАРМАНА #1391): «программа
                    # осталась без этой функции» — неправда, если демона
                    # подняли снова (он поднимается через минуту). Итог — **рядом**
                    # с отчётом о сбое, отдельным отчётом: текст задачи остаётся
                    # стабильным (иначе одно и то же падение уходило бы
                    # Управляющему каждый раз отдельной задачей — петля из
                    # промта #185), а правда о последствиях — видна.
                    if verdict == "crash":
                        _report_outcome(spec, res)
                    elif was_alive and not res.get("ok"):
                        # плановый перезапуск **не удался** — функция потеряна
                        _report_daemon_death(spec)
            except Exception:  # noqa: BLE001
                pass
        stop_flag.wait(RESPAWN_EVERY)
