# -*- coding: utf-8 -*-
"""Правда о машине: нагрузка, кто чем грузит, стек Сарафана, живые агенты.

Зачем (заказ владельца 30.11): «в МиниГене бардак… где искать правду
непонятно… нагрузку на комп бы где-то показывать, кто чем грузит комп… сарафан
можно показать насколько грузит… реально крутятся и работают там у него агенты
или так просто на бумажке написано».

Здесь — только чтение. Ничего не останавливается, не запускается и не пишется.

Windows без psutil ⇒ один запрос PowerShell отдаёт всё нужное разом:
процессы (pid, имя, командная строка, CPU%, RAM), загрузку процессора, память и
слушающие порты. На других системах модуль честно отдаёт «неизвестно» — панель
покажет это, а не выдумает числа.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

#: Каталог с реестром круга — тот же, что у круга флота (D-267, §16.4).
REGISTRY_CANDIDATES = (
    Path(r"D:\valstan\REPO\brain_matrica\.claude\fleet\fleet.json"),
    Path.home() / "REPO" / "brain_matrica" / ".claude" / "fleet" / "fleet.json",
)

#: Юниты стека Сарафана — по признаку в командной строке процесса.
#: Значение — подстрока, по которой процесс узнаётся; имя — как показываем;
#: порт — если юнит опознаётся лучше по слушающему порту (у веба и redis
#: командная строка не содержит имени юнита).
SARAFAN_UNITS = (
    ("веб (8000)", "app.main", 8000),
    ("celery beat", "celery_app beat", 0),
    ("celery worker", "--queues=celery", 0),
    ("волна/дайджест", "--queues=wave", 0),
    ("радар (intake)", "radar_intake_daemon", 0),
    ("вк-бот", "vk_bot_daemon", 0),
    ("redis", "redis-server", 6379),
    ("postgres (локальный)", "sarafan\\downloads\\pgsql", 0),
)

#: Кто заведует областью: подпись для списка живых агентов.
AREA_OWNERS = {
    "sarafan": "смена Сарафана",
    "matricarmz": "смена «Матрицы РМЗ»",
    "matricarmz2": "смена «Матрицы РМЗ»",
    "matricarmz3": "смена «Матрицы РМЗ»",
    "minigen": "программа «МиниГен»",
    "brain2": "Управляющий Мозга",
}

_PS_SNAPSHOT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$os = Get-CimInstance Win32_OperatingSystem
$cpu = (Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average
$perf = @{}
Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | ForEach-Object {
  if ($_.IDProcess -gt 0 -and $_.Name -ne 'Idle' -and $_.Name -ne '_Total') {
    $perf[[int]$_.IDProcess] = $_.PercentProcessorTime
  }
}
$procs = @()
Get-CimInstance Win32_Process | ForEach-Object {
  $procs += [pscustomobject]@{
    pid = [int]$_.ProcessId
    name = $_.Name
    cmd = [string]$_.CommandLine
    cpu = [int]($perf[[int]$_.ProcessId])
    ram = [int]($_.WorkingSetSize / 1MB)
  }
}
$ports = @()
Get-NetTCPConnection -State Listen | ForEach-Object {
  $ports += [pscustomobject]@{ port = [int]$_.LocalPort; pid = [int]$_.OwningProcess }
}
[pscustomobject]@{
  cpu = [int]$cpu
  ram_total = [int]($os.TotalVisibleMemorySize / 1KB)
  ram_free = [int]($os.FreePhysicalMemory / 1KB)
  procs = $procs
  ports = $ports
} | ConvertTo-Json -Depth 4 -Compress
"""


def _run_powershell(script: str, timeout: int = 30) -> dict:
    """Один вызов PowerShell → JSON. Пусто на любой неудаче (панель не падает)."""
    if os.name != "nt":
        return {}
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001
        return {}
    raw = (proc.stdout or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _short(cmd: str, limit: int = 120) -> str:
    cmd = " ".join((cmd or "").split())
    return cmd if len(cmd) <= limit else cmd[:limit] + "…"


def _area_of(cmd: str) -> str:
    """Область из командной строки (`--user-data-dir=...\\p-<область>`)."""
    import re
    match = re.search(r"[\\/](p-[a-z0-9\-]+)", cmd or "")
    return match.group(1) if match else ""


_SNAPSHOT_CACHE: dict = {"ts": 0.0, "data": {}, "fn": None}

#: Сколько секунд живёт снимок процессов (запрос к PowerShell не из дешёвых).
SNAPSHOT_TTL_SEC = 10.0


def process_snapshot(fresh: bool = False) -> dict:
    """Срез процессов машины: pid, имя, командная строка, CPU, RAM.

    ⚠️ Общая точка для всех, кому нужны процессы: и «живой десктоп»
    (промт КАРМАНА #511), и нагрузка машины, и замер памяти агентов. Один
    запрос PowerShell вместо трёх — а запрос этот не из дешёвых.

    ⚠️ Снимок **кэшируется** на `SNAPSHOT_TTL_SEC`: окно спрашивает состояние
    по таймеру, а каждый запрос — это новый PowerShell (и мигающее окно без
    `CREATE_NO_WINDOW`).

    ⚠️ Кэш **не переживает подмену сборщика**: приёмка подменяет
    `_run_powershell`, и подмена обязана быть видна сразу (иначе тест взял бы
    чужой снимок и «прошёл» бы не по существу).
    """
    now = time.time()
    if (not fresh and _SNAPSHOT_CACHE["data"]
            and _SNAPSHOT_CACHE["fn"] is _run_powershell
            and now - _SNAPSHOT_CACHE["ts"] < SNAPSHOT_TTL_SEC):
        return _SNAPSHOT_CACHE["data"]
    data = _run_powershell(_PS_SNAPSHOT)
    procs = data.get("procs") or []
    if isinstance(procs, dict):
        procs = [procs]
    ports = data.get("ports") or []
    if isinstance(ports, dict):
        ports = [ports]
    out = {
        "cpu": int(data.get("cpu") or 0),
        "ram_total": int(data.get("ram_total") or 0),
        "ram_free": int(data.get("ram_free") or 0),
        "procs": procs,
        "ports": ports,
        # ⚠️ «Данные есть» — это про **сам ответ** PowerShell: пустой ответ
        # значит «не знаю», а не «ноль» (приёмка `test_machine.py`).
        "known": bool(data),
    }
    _SNAPSHOT_CACHE["ts"] = now
    _SNAPSHOT_CACHE["data"] = out
    _SNAPSHOT_CACHE["fn"] = _run_powershell
    return out


#: Точечный запрос процессов по именам — **быстро**: не вся машина, а только
#: нужные имена.
#:
#: ⚠️ Живой случай 05.12: «живой десктоп» (промт КАРМАНА #511) опирался на
#: общий снимок машины (`process_snapshot`) — тот берёт **все** процессы и
#: перф-счётчики, отвечает 10+ секунд, а при неудаче возвращает пусто. Десктоп
#: при этом **пропадал из снимка молча**: владелец видел «открытых десктопов
#: нет», хотя его окно было на экране. Отдельный запрос по имени — это
#: «сразу», и он не тянет за собой весь снимок машины.
_PS_BY_NAME = r"""
$ErrorActionPreference = 'SilentlyContinue'
$procs = @()
foreach ($n in @(%s)) {
  Get-CimInstance Win32_Process -Filter "Name='$n'" | ForEach-Object {
    $procs += [pscustomobject]@{
      pid = [int]$_.ProcessId
      ppid = [int]$_.ParentProcessId
      name = $_.Name
      cmd = [string]$_.CommandLine
      ram = [int]($_.WorkingSetSize / 1MB)
    }
  }
}
[pscustomobject]@{ procs = @($procs) } | ConvertTo-Json -Depth 3 -Compress
"""


def processes_by_name(names, timeout: int = 20) -> tuple:
    """Процессы по именам — **точечный** запрос (быстро, без всей машины).

    Возвращает `(процессы, ошибка)`.

    ⚠️ Ошибка — это **не пустой список молча**: «таких процессов нет» и
    «спросить не удалось» — разные вещи, и путать их нельзя. Иначе сломанный
    запрос выглядит как «десктопов нет» (живой случай 05.12).
    """
    wanted = [str(name or "").replace("'", "''") for name in (names or [])]
    wanted = [name for name in wanted if name]
    if not wanted:
        return [], "не названы процессы"
    script = _PS_BY_NAME % ", ".join("'%s'" % name for name in wanted)
    data = _run_powershell(script, timeout=timeout)
    if not data:
        return [], "PowerShell не ответил (или ответ пустой)"
    procs = data.get("procs") or []
    if isinstance(procs, dict):
        procs = [procs]
    return [proc for proc in procs if isinstance(proc, dict)], ""


def ram_of_pid(procs: list, pid: int) -> int:
    """Сколько памяти ест процесс (МБ); 0 — процесса нет или он не найден."""
    try:
        wanted = int(pid or 0)
    except (TypeError, ValueError):
        return 0
    if wanted <= 0:
        return 0
    for proc in procs or []:
        if not isinstance(proc, dict):
            continue
        try:
            if int(proc.get("pid") or 0) == wanted:
                return int(proc.get("ram") or 0)
        except (TypeError, ValueError):
            continue
    return 0


def snapshot(core=None) -> dict:
    """Срез «машины»: нагрузка, кто чем грузит, стек Сарафана, живые агенты.

    ⚠️ Сбор **общий и кэшированный** (10 с): окно спрашивает нагрузку, живой
    десктоп и память агентов по одному таймеру — три запроса PowerShell на
    цикл это слишком. Свежесть важна тут не больше, чем период опроса окна.
    """
    data = process_snapshot()
    procs = data.get("procs") or []
    ports = data.get("ports") or []

    by_area: dict[str, dict] = {}
    for proc in procs:
        area = _area_of(str(proc.get("cmd") or ""))
        if not area:
            continue
        item = by_area.setdefault(area, {"area": area, "procs": 0, "ram_mb": 0, "cpu": 0})
        item["procs"] += 1
        item["ram_mb"] += int(proc.get("ram") or 0)
        item["cpu"] += int(proc.get("cpu") or 0)

    top = sorted(procs, key=lambda p: (int(p.get("cpu") or 0), int(p.get("ram") or 0)),
                 reverse=True)[:12]

    sarafan_units = []
    by_pid = {int(p.get("pid") or 0): p for p in procs}
    port_pid = {}
    for entry in ports:
        port_pid.setdefault(int(entry.get("port") or 0), int(entry.get("pid") or 0))
    for title, needle, port in SARAFAN_UNITS:
        # Слэши в пути бывают и обратные, и прямые ⇒ сравниваем нормализованно.
        alive = [p for p in procs
                 if needle.replace("/", "\\") in str(p.get("cmd") or "").replace("/", "\\")]
        real = [p for p in alive if "venv\\Scripts\\python.exe" not in str(p.get("cmd") or "")]
        best = (real or alive)
        detail = _short(str(best[0]["cmd"]), 90) if best else "процесса нет"
        # Порт — надёжнее командной строки: веб и redis так и опознаются.
        if port and port_pid.get(port):
            listener = by_pid.get(port_pid[port])
            if listener is not None:
                best = [listener]
                detail = "слушает %d" % port
        sarafan_units.append({
            "name": title,
            "alive": bool(best),
            "pid": int(best[0]["pid"]) if best else 0,
            "ram_mb": int(best[0]["ram"]) if best else 0,
            "cpu": int(best[0]["cpu"]) if best else 0,
            "detail": detail,
        })

    web_port = any(int(p.get("port") or 0) == 8000 for p in ports)
    if web_port:
        for unit in sarafan_units:
            if unit["name"].startswith("веб"):
                unit["alive"] = True
                unit["detail"] = "слушает 8000"

    load = {
        "cpu_percent": int(data.get("cpu") or 0),
        "ram_total_mb": int(data.get("ram_total") or 0),
        "ram_free_mb": int(data.get("ram_free") or 0),
        "top": [{"name": str(p.get("name") or ""), "pid": int(p.get("pid") or 0),
                 "cpu": int(p.get("cpu") or 0), "ram_mb": int(p.get("ram") or 0),
                 "cmd": _short(str(p.get("cmd") or ""))} for p in top],
        "by_area": sorted(by_area.values(), key=lambda a: -a["ram_mb"]),
        "known": bool(data.get("known")),
    }

    circle = _circle_areas()
    agents = _live_agents(core, circle)

    return {
        "load": load,
        "sarafan": {"units": sarafan_units, "agents": agents.get("sarafan", [])},
        "agents": agents.get("all", []),
        "circle_areas": circle,
    }


def _circle_areas() -> dict:
    """Область → проект круга (из реестра)."""
    for path in REGISTRY_CANDIDATES:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out = {}
        for project in data.get("projects") or []:
            if isinstance(project, dict) and project.get("area"):
                out[str(project["area"])] = str(project.get("section") or project["area"])
        return out
    return {}


def _live_agents(core, circle: dict) -> dict:
    """Все живые сессии машины: кто это и что он делает."""
    all_rows = []
    per_area = {}
    if core is None:
        return {"all": all_rows, "sarafan": []}
    try:
        areas = core.areas()
    except Exception:  # noqa: BLE001
        return {"all": all_rows, "sarafan": []}
    for area in areas:
        slug = str(area.get("slug") or "")
        try:
            sessions = core.live_sessions(area)
        except Exception:  # noqa: BLE001
            continue
        for session in sessions or []:
            session = session or {}
            try:
                since = float(session.get("updated_at_ms") or 0) / 1000.0
            except (TypeError, ValueError):
                since = 0.0
            row = {
                "area": slug,
                "title": str(session.get("title") or ""),
                "status": str(session.get("status") or ""),
                "session_id": str(session.get("session_id") or ""),
                "since": since,
                "owner": AREA_OWNERS.get(slug) or ("круг флота: %s" % circle[slug]
                                                   if slug in circle else "область %s" % slug),
                "circle": slug in circle,
            }
            all_rows.append(row)
            per_area.setdefault(slug, []).append(row)
    return {"all": all_rows, "sarafan": per_area.get("sarafan", [])}
