# -*- coding: utf-8 -*-
"""Замер памяти по режимам запуска агента (промт КАРМАНА #283, полоса 1).

Зачем этот инструмент. Решение «один десктоп на агента или много сессий в
одном окне» принимается **по числам**, а не по ощущениям: сколько мегабайт
стоит один агент в каждом из трёх режимов (свой десктоп / вкладка внутри
«МиниГена» / вовсе без окна) и сколько агентов держится одновременно.

Запуск:

    python tools/minimax-project-areas/minigen_memprobe.py report
    python tools/minimax-project-areas/minigen_memprobe.py headless --count 10
    python tools/minimax-project-areas/minigen_memprobe.py tab --count 10
    python tools/minimax-project-areas/minigen_memprobe.py desktop --count 2

Что меряем:

- **свой десктоп** — сумма рабочих множеств процессов MiniMax Code области
  (у одного десктопа их несколько: главный, gpu, renderer'ы, служебные);
- **вкладка в «МиниГене»** — сколько стоит программа «МиниГен» с окном и
  мостом, и сколько добавляет одна живая сессия агента (мост держит её
  переписку и ожидающее подтверждение);
- **вовсе без окна** — рабочее множество процессов `mcode exec`, запущенных
  в областях (каждый — отдельный рантайм).

⚠️ Инструмент **ничего не ломает**: режим «без окна» по умолчанию гасит
запущенные процессы после замера (`--keep` — оставить), а режим «свой десктоп»
поднимает и останавливает **свои** десктопы (чужие не трогаем — стенд общий).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))

#: Ядро «МиниГена» (конфиги областей, каталоги данных, `mcode`).
import minigen_core as core  # noqa: E402

#: Ключ запуска, которым живёт окно программы.
PROGRAM_MARK = "МиниГен"
#: Мост программы (чаты агентов живут в нём).
BRIDGE_MARK = "minigen_bridge.py"
#: Сколько ждём, прежде чем мерить (рантайм разгоняется).
SETTLE_S = 25.0
#: Сколько ждём готовности программы.
READY_TIMEOUT_S = 20.0


# ────────────────────────────────────────────────────────────── снимок памяти

def _ps(command: str, timeout: int = 90) -> str:
    """Выполнить команду PowerShell без окна (окна мигали бы — урок 23.11).

    ⚠️ Вывод читаем **как UTF-8**: локальная кодировка консоли (cp1251) на
    русском тексте сыпет UnicodeDecodeError, а в командах процессов есть
    кириллица (пути, заголовки окон).
    """
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    # ⚠️ PowerShell по умолчанию отдаёт вывод в кодировке консоли (cp1251), а
    # читать надо UTF-8 ⇒ кодировку вывода задаём **явно**, иначе русский текст
    # в командах процессов (пути, заголовки окон) едет криво.
    prefix = "$OutputEncoding = [Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-Command",
                               prefix + command],
                              capture_output=True, timeout=timeout,
                              stdin=subprocess.DEVNULL, creationflags=flags)
        return (proc.stdout or b"").decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 — нет PowerShell ⇒ пусто
        return ""


def processes() -> list[dict[str, Any]]:
    """Все процессы машины: pid, имя, мегабайты, командная строка, родитель."""
    out = _ps("Get-CimInstance Win32_Process | Select-Object ProcessId, ParentProcessId, "
              "Name, WorkingSetSize, CommandLine | ConvertTo-Json -Compress")
    if not out.strip():
        return []
    try:
        data = json.loads(out)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    rows: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        rows.append({
            "pid": int(item.get("ProcessId") or 0),
            "parent": int(item.get("ParentProcessId") or 0),
            "name": str(item.get("Name") or ""),
            "mb": round(float(item.get("WorkingSetSize") or 0) / 1048576.0, 1),
            "cmd": str(item.get("CommandLine") or ""),
        })
    return rows


def meminfo() -> dict[str, float]:
    """Сколько памяти у машины и сколько свободно (МБ)."""
    out = _ps("Get-CimInstance Win32_OperatingSystem | Select-Object "
              "TotalVisibleMemorySize, FreePhysicalMemory | ConvertTo-Json -Compress")
    try:
        data = json.loads(out or "{}")
    except ValueError:
        data = {}
    if isinstance(data, list):
        data = data[0] if data else {}
    return {
        "total_mb": round(float(data.get("TotalVisibleMemorySize") or 0) / 1024.0, 1),
        "free_mb": round(float(data.get("FreePhysicalMemory") or 0) / 1024.0, 1),
    }


def _area_of(cmd: str) -> str:
    """Имя области по командной строке процесса (``minimax-areas\\p-<слаг>``)."""
    marker = "minimax-areas\\p-"
    index = cmd.lower().find(marker.lower())
    if index < 0:
        return ""
    tail = cmd[index + len(marker):]
    slug = ""
    for char in tail:
        if char.isalnum() or char in "-_":
            slug += char
        else:
            break
    return slug


def desktop_costs(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Сколько мегабайт стоит каждый **живой десктоп** агента.

    ⚠️ В счёт входит и **переименователь окна** (`mcode-project-title.ps1`):
    он живёт рядом со своим десктопом и без него окно теряет имя проекта в
    панели задач. Переименователь опознаём по его `TargetPid` — это pid
    главного процесса десктопа, а по нему — область.
    """
    out: dict[str, dict[str, Any]] = {}
    by_pid = {row["pid"]: row for row in rows}
    for row in rows:
        slug = _area_of(row["cmd"])
        if not slug or "MiniMax Code" not in row["name"]:
            continue
        item = out.setdefault(slug, {"area": slug, "procs": 0, "mb": 0.0})
        item["procs"] += 1
        item["mb"] = round(item["mb"] + row["mb"], 1)
    for row in rows:
        if "mcode-project-title.ps1" not in row["cmd"]:
            continue
        match = re.search(r"-TargetPid\s+(\d+)", row["cmd"])
        if not match:
            continue
        main = by_pid.get(int(match.group(1)))
        if main is None:
            continue
        slug = _area_of(main["cmd"])
        if not slug:
            continue
        item = out.setdefault(slug, {"area": slug, "procs": 0, "mb": 0.0})
        item["procs"] += 1
        item["mb"] = round(item["mb"] + row["mb"], 1)
    return out


def program_cost(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Сколько мегабайт стоит программа «МиниГен» (окно + мост).

    ⚠️ По имени процесса, а не по пути: путь содержит кириллицу («МиниГен»),
    а вывод PowerShell в этой кодировке доезжает искажённым.
    """
    electron = [row for row in rows if row["name"].lower() == "electron.exe"]
    bridge = [row for row in rows if BRIDGE_MARK in row["cmd"]]
    mb = round(sum(row["mb"] for row in electron + bridge), 1)
    return {"mb": mb, "electron": len(electron), "bridge": len(bridge),
            "bridge_mb": round(sum(row["mb"] for row in bridge), 1),
            "electron_mb": round(sum(row["mb"] for row in electron), 1)}


def headless_procs(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Живые процессы `mcode exec` (агенты без окна).

    ⚠️ Это **node-процессы** рантайма (`mcode.cmd` — обёртка, она весит
    меньше мегабайта). Переименователи окон сюда не попадают: они относятся
    к режиму «свой десктоп».
    """
    out = []
    for row in rows:
        cmd = row["cmd"].lower()
        if row["name"].lower() != "node.exe":
            continue
        if "mcode" not in cmd or " exec" not in cmd:
            continue
        out.append({"pid": row["pid"], "mb": row["mb"], "area": _area_of(row["cmd"])})
    return out


def agent_runs() -> list[dict[str, Any]]:
    """Реестр запусков агентов (кто работает и в каком режиме)."""
    return core.agent_runs()


# ──────────────────────────────────────────────────────────────── снимок

def report() -> dict[str, Any]:
    """Живая картина машины: память, десктопы, программа, агенты без окна."""
    rows = processes()
    desktops = desktop_costs(rows)
    headless = headless_procs(rows)
    runs = agent_runs()
    values = [item["mb"] for item in desktops.values()]
    return {
        "when": core.fmt_ms(int(time.time() * 1000)),
        "memory": meminfo(),
        "desktops": {
            "count": len(desktops),
            "total_mb": round(sum(values), 1),
            "avg_mb": round(sum(values) / len(values), 1) if values else 0.0,
            "min_mb": min(values) if values else 0.0,
            "max_mb": max(values) if values else 0.0,
            "areas": sorted(desktops.values(), key=lambda item: -item["mb"]),
        },
        "program": program_cost(rows),
        "headless": {
            "count": len(headless),
            "total_mb": round(sum(item["mb"] for item in headless), 1),
            "avg_mb": round(sum(item["mb"] for item in headless) / len(headless), 1)
            if headless else 0.0,
            "procs": headless,
        },
        "agent_runs": [
            {"slug": item.get("slug"), "mode": item.get("mode"),
             "area": item.get("area"), "pid": item.get("pid")}
            for item in runs
        ],
    }


# ────────────────────────────────────────────── проба: агенты без окна

def _free_areas(count: int, wanted: list[str] | None = None) -> list[str]:
    """Области, где можно запустить агента без окна (с входом).

    ⚠️ Стенд общий: чужие области не трогаем. Поэтому сперва берём те, что
    назвал владелец пробы (`--areas`), и только потом — любые свободные.
    """
    out: list[str] = []
    areas = core.areas()
    if wanted:
        for slug in wanted:
            area = next((a for a in areas if a.get("slug") == slug), None)
            if area is None:
                continue
            if not _has_auth(area):
                continue
            out.append(slug)
            if len(out) >= count:
                break
        return out
    for area in areas:
        slug = str(area.get("slug") or "")
        if not slug or not _has_auth(area):
            continue
        out.append(slug)
        if len(out) >= count:
            break
    return out


def _has_auth(area: dict[str, Any]) -> bool:
    """Есть ли вход у области (без него агент не стартует: «Sign in to MiniMax»)."""
    auth = Path(area["dir"]) / "auth" / "prod" / "en" / "mcode-public" / "auth.json"
    return auth.is_file()


#: Модуль сторожа (из него берём чтение стора токенов).
_SWITCH = None


def _switch_module():
    """`minimax-switch.py` — из боевого каталога (или из репозитория)."""
    global _SWITCH
    if _SWITCH is not None:
        return _SWITCH
    import importlib.util
    for path in (core.BIN / "minimax-switch.py",
                 HERE / "minimax-switch.py"):
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location("minimax_switch_probe",
                                                          str(path))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _SWITCH = mod
            return _SWITCH
        except Exception:  # noqa: BLE001 — пробуем следующий
            continue
    return None


def _token_live(area: dict[str, Any]) -> bool:
    """Живой ли вход области (токен есть и не протух).

    ⚠️ Токен протухает за 8 часов, и обновляет его лечащий — но только у
    областей, которые **работают**. У спящей области токен может быть мёртв
    ⇒ ход отдаст «вендор ответил 401: invalid access token», и замер посчитал
    бы неудачу вместо памяти.
    """
    switch = _switch_module()
    if switch is None:
        return _has_auth(area)
    try:
        store = switch.read_store(area["dir"])
        records = store.get("records") or {}
        alive = [rec for rec in records.values()
                 if isinstance(rec, dict) and rec.get("accessToken")]
    except Exception:  # noqa: BLE001 — не прочитали ⇒ считаем, что входа нет
        return False
    if not alive:
        return False
    now_ms = int(time.time() * 1000)
    for rec in alive:
        expires = int(rec.get("expiresAtMs") or 0)
        if not expires or expires > now_ms:
            return True
    return False


def _children(rows: list[dict[str, Any]], pid: int) -> list[dict[str, Any]]:
    """Прямые потомки процесса (по родителю)."""
    return [row for row in rows if int(row.get("parent") or 0) == int(pid)]


def _tree_mb(rows: list[dict[str, Any]], pid: int) -> tuple[float, int]:
    """Сколько мегабайт стоит процесс **вместе с потомками** и сколько их."""
    total = 0.0
    count = 0
    stack = [int(pid)]
    seen = set()
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        for row in rows:
            if int(row.get("pid") or 0) != current:
                continue
            total += float(row.get("mb") or 0.0)
            count += 1
            stack.extend(int(child.get("pid") or 0)
                         for child in _children(rows, current))
    return round(total, 1), count


def headless_probe(count: int, keep: bool = False, wanted: list[str] | None = None,
                   prompt: str = "Ответь одним словом: работа.",
                   settle: float = 60.0) -> dict[str, Any]:
    """Запустить N агентов **без окна** (`mcode exec`) и измерить память.

    ⚠️ Процесс живёт недолго (ответ на короткий запрос — секунды), поэтому
    меряем **пик**: опрашиваем процессы каждую секунду и запоминаем
    максимум по каждому агенту, пока он жив.
    """
    areas = _free_areas(count, wanted)
    if len(areas) < count:
        return {"ok": False,
                "error": "областей с входом не хватило: нужно %d, есть %d"
                         % (count, len(areas))}
    before = meminfo()
    started: list[dict[str, Any]] = []
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for index, slug in enumerate(areas):
        area = next((a for a in core.areas() if a.get("slug") == slug), None)
        if area is None:
            continue
        env = core.area_env(Path(area["dir"]))
        env.pop("HTTP_PROXY", None)
        env.pop("HTTPS_PROXY", None)
        env.pop("ALL_PROXY", None)
        cmd = [str(core.MCODE), "exec", "--cwd", str(area.get("folder") or ""),
               "--input", "-"]
        try:
            # ⚠️ Текст запроса — через **stdin**: `mcode.cmd` — .cmd-шим, а
            # cmd.exe режет позиционный аргумент по первому переводу строки
            # (живой случай 30.11).
            proc = subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    stdin=subprocess.PIPE, creationflags=flags)
            if proc.stdin is not None:
                proc.stdin.write(prompt.encode("utf-8"))
                proc.stdin.close()
        except OSError as exc:
            return {"ok": False, "error": "не запустился: %s" % exc}
        started.append({"pid": proc.pid, "area": slug, "proc": proc})
    # меряем пик: опрашиваем каждую секунду, пока процессы живут
    peak: dict[int, float] = {}
    procs: dict[int, int] = {}
    alive_any = 0
    max_alive = 0
    deadline = time.time() + settle
    while time.time() < deadline:
        rows = processes()
        alive_any = 0
        for item in started:
            mb, count = _tree_mb(rows, item["pid"])
            if count:
                alive_any += 1
                peak[item["pid"]] = max(peak.get(item["pid"], 0.0), mb)
                procs[item["pid"]] = count
        max_alive = max(max_alive, alive_any)
        if not alive_any and peak:
            break
        time.sleep(1.0)
    after = meminfo()
    measured = [{"pid": item["pid"], "area": item["area"],
                 "mb": peak.get(item["pid"], 0.0),
                 "procs": procs.get(item["pid"], 0)}
                for item in started]
    result = {
        "ok": True,
        "mode": "headless",
        "count": len(measured),
        "alive_at_once": max_alive,
        "total_mb": round(sum(item["mb"] for item in measured), 1),
        "avg_mb": round(sum(item["mb"] for item in measured) / len(measured), 1)
        if measured else 0.0,
        "free_before_mb": before.get("free_mb"),
        "free_after_mb": after.get("free_mb"),
        "agents": measured,
    }
    if not keep:
        for item in started:
            item["proc"].terminate()
        time.sleep(3)
        for item in started:
            if item["proc"].poll() is None:
                item["proc"].kill()
        result["stopped"] = True
    else:
        result["stopped"] = False
    return result


# ────────────────────────────────────────── проба: вкладки в «МиниГене»

def tab_probe(count: int, history_kb: int = 0) -> dict[str, Any]:
    """Измерить, сколько стоит одна живая сессия агента **в окне**.

    ⚠️ Мост программы держит переписку, ожидающее подтверждение и объект
    агента. Замер идёт **тем же кодом**, что и в живом окне: поднимаем
    мост (`minigen_bridge.py`) отдельным процессом, открываем в нём N сессий
    агентов и смотрим, насколько выросло его рабочее множество.
    """
    bridge = REPO / "tools" / "minigen-gui" / "bridge"
    if not (bridge / "minigen_bridge.py").is_file():
        return {"ok": False, "error": "не найден мост: %s" % bridge}
    script = HERE / "_memprobe_tab.py"
    script.write_text(TAB_PROBE_SCRIPT, encoding="utf-8")
    env = dict(os.environ)
    env["MINIGEN_DAEMON_DIR"] = str(HERE)
    env["MINIMAX_PROBE_COUNT"] = str(count)
    wanted = json.dumps([{"slug": area.get("slug"), "title": area.get("title"),
                          "folder": area.get("folder")}
                         for area in core.areas()], ensure_ascii=False)
    env["MINIMAX_PROBE_AREAS"] = wanted
    env["MINIMAX_PROBE_HISTORY_KB"] = str(history_kb)
    try:
        proc = subprocess.run([sys.executable, str(script)],
                              capture_output=True, text=True, timeout=300,
                              env=env, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "мост не ответил за 300 с"}
    finally:
        try:
            script.unlink()
        except OSError:
            pass
    try:
        data = json.loads((proc.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "error": "мост не ответил: %s"
                % (proc.stderr or "")[-200:]}
    return data


TAB_PROBE_SCRIPT = '''# -*- coding: utf-8 -*-
"""Проба стоимости одной сессии агента в окне «МиниГена» (вспомогательный).

⚠️ Реестр запусков — **временный файл**: живая машина не должна узнать про
пробные сессии (иначе лечащий начнёт смотреть несуществующие области).
"""
import json
import os
import sys
import tempfile
from pathlib import Path

BRIDGE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "..", "minigen-gui", "bridge")
BRIDGE = os.path.abspath(BRIDGE)
sys.path.insert(0, BRIDGE)

import minigen_agent_chats as agent_chats  # noqa: E402
import minigen_bridge as mb  # noqa: E402


def rss_mb():
    """Сколько мегабайт занимает этот процесс (рабочее множество).

    ⚠️ На Windows три разных API, и не все они есть в каждой сборке:
    `psapi.GetProcessMemoryInfo`, `kernel32.K32GetProcessMemoryInfo` и
    `Get-Process` в PowerShell. Пробуем по очереди — иначе проба молча
    возвращала бы нули.

    ⚠️ Структура — **ровно** `PROCESS_MEMORY_COUNTERS` (10 полей): с обрезанным
    набором полей вызов проходит, а счётчик читается не с того места ⇒ проба
    возвращала нули (живой случай 01.12.2026).
    """
    import ctypes
    import os
    from ctypes import wintypes

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t)]

    handle = ctypes.windll.kernel32.GetCurrentProcess()
    counters = PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(counters)
    for source, name in ((ctypes.windll.psapi, "GetProcessMemoryInfo"),
                         (ctypes.windll.kernel32, "K32GetProcessMemoryInfo"),
                         (ctypes.windll.kernel32, "GetProcessMemoryInfo")):
        func = getattr(source, name, None)
        if func is None:
            continue
        try:
            func.restype = wintypes.BOOL
            func.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                             wintypes.DWORD]
            if func(handle, ctypes.byref(counters), counters.cb) and counters.WorkingSetSize:
                return round(counters.WorkingSetSize / 1048576.0, 2)
        except Exception:  # noqa: BLE001 — пробуем следующий API
            continue
    # запасной путь — PowerShell
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-Process -Id %d).WorkingSet64" % os.getpid()],
            capture_output=True, text=True, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return round(float((out.stdout or "0").strip()) / 1048576.0, 2)
    except Exception:  # noqa: BLE001
        return 0.0


count = int(os.environ.get("MINIMAX_PROBE_COUNT") or "10")
areas = json.loads(os.environ.get("MINIMAX_PROBE_AREAS") or "[]")
# сколько килобайт переписки у каждой сессии (пустая сессия почти бесплатна)
history_kb = int(os.environ.get("MINIMAX_PROBE_HISTORY_KB") or "0")

# реестр — во временный файл (живая машина не должна узнать про пробу)
tmp = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp.close()
agent_chats.CHATS_FILE = Path(tmp.name)
records = []
for index, area in enumerate(areas[:count]):
    records.append({
        "key": "agent:probe-%02d" % index,
        "slug": area.get("slug") or ("probe-%02d" % index),
        "title": area.get("title") or ("Проба %d" % index),
        "area": area.get("slug") or "",
        "repo": area.get("folder") or "",
        "mode": "tab",
        "seen_at": 0,
    })
agent_chats.save(records)

# переписка каждой сессии — своего файла (как у настоящего чата агента)
# ⚠️ Файл histories остаётся подменённым **до** создания моста: тогда мост
# читает переписку при открытии сессии — и мы меряем её в памяти.
history_dir = Path(tmp.name).parent
if history_kb:
    import minigen_chat_store as chat_store
    chat_store.HISTORY_FILE = history_dir / "probe-history.json"
    filler = "проверка переписки агента. "
    block = filler * max(1, (history_kb * 1024) // len(filler.encode("utf-8")))
    for record in records:
        messages = []
        for step in range(20):
            messages.append({"role": "user" if step % 2 == 0 else "assistant",
                             "text": block, "at": 0})
        chat_store.save(messages, record["key"])

bridge = mb.Bridge()
before = rss_mb()
for index in range(min(count, len(records))):
    bridge._chat_state(records[index]["key"])
after = rss_mb()
print(json.dumps({
    "ok": True,
    "mode": "tab",
    "count": min(count, len(records)),
    "before_mb": before,
    "after_mb": after,
    "delta_mb": round(after - before, 2),
    "per_chat_mb": round((after - before) / max(1, min(count, len(records))), 3),
    "areas": [item.get("slug") for item in records[:count]],
}, ensure_ascii=False))
'''


# ────────────────────────────────────────────── проба: живые агенты вкладкой

#: Пробная задача для нитки (одна строка — ход короткий, но настоящий).
LIVE_PROBE_PROMPT = "Ответь одним словом: работа."

#: Сколько ждём, пока лечащий поднимёт вход у областей (секунды).
LIVE_PROBE_TOKEN_WAIT_S = 420.0


def _busy_areas() -> set:
    """Области, где уже идёт работа: десктопы + агенты в реестре + сессии.

    ⚠️ Считаем **по факту**, а не по списку: иначе проба залезла бы в область,
    где работает круг или владелец (ADR-0011: один писатель — одно дерево).

    ⚠️ Три источника, и это не одно и то же:
    - `core.running_areas()` — десктопы по процессам ∪ агенты без десктопа по
      реестру (правило #283);
    - `core.live_sessions(area)` — живые сессии в базе области: так видны агенты
      **без окна** каруселей смены (в реестр программы они не пишутся, а
      `running_areas()` их не видит — живой случай 01.12: проба залезла в три
      области смены);
    - `core.agent_runs()` — записи реестра (даже протухшие: там видно, чья это
      область).
    """
    busy: set = set()
    try:
        for name in (core.running_areas() or set()):
            busy.add(str(name)[2:] if str(name).startswith("p-") else str(name))
    except Exception:  # noqa: BLE001 — перечисление не вышло
        pass
    try:
        for area in core.areas():
            slug = str(area.get("slug") or "")
            if core.live_sessions(area):
                busy.add(slug)
    except Exception:  # noqa: BLE001 — базы не прочитались
        pass
    try:
        for item in core.agent_runs():
            area = str(item.get("area") or "").strip()
            if area:
                busy.add(area)
    except Exception:  # noqa: BLE001 — реестр не прочитался
        pass
    return busy


def _free_areas(count: int, wanted: list[str] | None = None,
                exclude: list[str] | None = None) -> list[str]:
    """Области для живой пробы: свободные (в них никого нет)."""
    skip = set(exclude or []) | _busy_areas()
    out: list[str] = []
    areas = core.areas()
    if wanted:
        for slug in wanted:
            if slug in skip:
                continue
            area = next((a for a in areas if a.get("slug") == slug), None)
            if area is None:
                continue
            out.append(slug)
            if len(out) >= count:
                break
        return out
    for area in areas:
        slug = str(area.get("slug") or "")
        if not slug or slug in skip:
            continue
        # ⚠️ Область без каталога данных — не область: там нет ни входа, ни
        # сессий (например, «Матрица 4» и «РМЗ» на этой машине).
        try:
            if not Path(str(area.get("dir") or "")).is_dir():
                continue
        except OSError:
            continue
        out.append(slug)
        if len(out) >= count:
            break
    return out


def _cleanup_probe_entries() -> int:
    """Убрать записи пробы из реестра программы.

    ⚠️ Записи пробы помечены заголовком «проба #471» (и ключом
    `agent:probe-*`) — по ним и убираем: иначе окно показывало бы умерших
    агентов как живых, а лечащий — смотрел бы пустые области.
    """
    path = core.AGENT_CHATS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    items = data.get("chats") if isinstance(data, dict) else data
    items = [i for i in (items or []) if isinstance(i, dict)]

    def is_probe(item) -> bool:
        key = str(item.get("key") or "")
        title = str(item.get("title") or "")
        return key.startswith("agent:probe-") or title.startswith("проба #471")

    rest = [i for i in items if not is_probe(i)]
    if len(rest) == len(items):
        return 0
    tmp = path.with_suffix(".probe.tmp")
    try:
        tmp.write_text(json.dumps({"version": 1, "updated_at": int(time.time() * 1000),
                                   "chats": rest}, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        return 0
    return len(items) - len(rest)


def live_probe(count: int, wanted: list[str] | None = None,
               exclude: list[str] | None = None,
               prompt: str = LIVE_PROBE_PROMPT,
               timeout: int = 900) -> dict[str, Any]:
    """Поднять N **живых** агентов в режиме вкладки и измерить память.

    ⚠️ Это **не** замер сессий моста (как было в #283): здесь агенты **делают
    ход** — зовут модель и отвечают. То есть это настоящие живые агенты, а
    не пустые записи реестра.

    ⚠️ Репозиторий у пробы — **черновой** (пустая папка): агент не должен
    трогать чужие деревья, а память от содержимого репозитория не зависит.
    Область — настоящая (её вход и её токен): ход идёт от её имени.
    """
    areas = _free_areas(count, wanted, exclude)
    if not areas:
        return {"ok": False,
                "error": "свободных областей не нашлось (все заняты работой)",
                "areas": areas}
    note = ""
    if len(areas) < count:
        # ⚠️ Честно: свободных областей меньше, чем просил владелец замера.
        # Память потолком не является (десяток агентов — это десятки мегабайт),
        # а вот **областей с живым входом** на этой машине столько, сколько есть.
        note = ("свободных областей не хватило: нужно %d, есть %d "
                "(остальные заняты работой круга и смены)" % (count, len(areas)))
    scratch = Path(tempfile.mkdtemp(prefix="mgprobe-"))
    before = meminfo()
    started = time.time()
    data = _run_probe_script(LIVE_PROBE_SCRIPT, {
        "MINIMAX_PROBE_AREAS": json.dumps(
            [{"slug": slug,
              "title": next((a.get("title") for a in core.areas()
                             if a.get("slug") == slug), slug),
              "dir": str(next((a.get("dir") for a in core.areas()
                               if a.get("slug") == slug), ""))}
             for slug in areas], ensure_ascii=False),
        "MINIMAX_PROBE_PROMPT": prompt,
        "MINIMAX_PROBE_REPO": str(scratch),
        "MINIMAX_PROBE_TOKEN_WAIT": str(int(LIVE_PROBE_TOKEN_WAIT_S)),
    }, timeout=timeout)
    elapsed = time.time() - started
    after = meminfo()
    # ⚠️ Уборка за собой: записи пробы не должны остаться в реестре программы
    # (иначе окно показывало бы умерших агентов как живых, а лечащий — смотрел
    # бы пустые области).
    _cleanup_probe_entries()
    if not data.get("ok"):
        data.update({"elapsed_s": round(elapsed, 1),
                     "free_before_mb": before.get("free_mb"),
                     "free_after_mb": after.get("free_mb"),
                     "areas": areas})
        return data
    data.update({
        "mode": "tab",
        "elapsed_s": round(elapsed, 1),
        "free_before_mb": before.get("free_mb"),
        "free_after_mb": after.get("free_mb"),
        "free_total_mb": before.get("total_mb"),
        "areas": areas,
    })
    if note:
        data["note"] = note
    return data


def _run_probe_script(script: str, env_extra: dict[str, str],
                       timeout: int = 300) -> dict[str, Any]:
    """Запустить пробный скрипт моста и прочитать его ответ (JSON)."""
    bridge = REPO / "tools" / "minigen-gui" / "bridge"
    if not (bridge / "minigen_bridge.py").is_file():
        return {"ok": False, "error": "не найден мост: %s" % bridge}
    path = HERE / "_memprobe_live.py"
    path.write_text(script, encoding="utf-8")
    env = dict(os.environ)
    env["MINIGEN_DAEMON_DIR"] = str(HERE)
    env.update(env_extra)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run([sys.executable, str(path)], capture_output=True,
                              text=True, timeout=timeout, env=env,
                              stdin=subprocess.DEVNULL, creationflags=flags)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "мост не ответил за %d с" % timeout}
    finally:
        try:
            path.unlink()
        except OSError:
            pass
    try:
        return json.loads((proc.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "error": "мост не ответил: %s"
                % (proc.stderr or "")[-300:]}


LIVE_PROBE_SCRIPT = '''# -*- coding: utf-8 -*-
"""Проба: N живых агентов в режиме вкладки в «МиниГене» (промт #471).

⚠️ Агенты **делают ход** (зовут модель), а не просто висят в реестре: это
замер живых агентов, а не сессий моста (как в #283).

⚠️ Реестр — **настоящий**: иначе лечащий не видел бы область как работающую
и не поднял бы её вход ⇒ ход отдавал бы «вендор ответил 401». Записи пробы
помечены ключом `agent:probe-<область>` и **снимаются** в конце пробы.
"""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

BRIDGE = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                       "..", "minigen-gui", "bridge"))
sys.path.insert(0, BRIDGE)

import minigen_agent_chats as agent_chats  # noqa: E402
import minigen_chat_store as chat_store     # noqa: E402
import minigen_bridge as mb                 # noqa: E402

SWITCH = r"C:\\Users\\valstan\\bin\\minimax-switch.py"


def rss_mb():
    """Сколько мегабайт занимает этот процесс (рабочее множество).

    ⚠️ Структура — **ровно** `PROCESS_MEMORY_COUNTERS` (10 полей): с обрезанным
    набором полей вызов проходит, а счётчик читается не с того места ⇒ проба
    возвращала нули (живой случай 01.12.2026).
    """
    import ctypes
    from ctypes import wintypes

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t)]

    handle = ctypes.windll.kernel32.GetCurrentProcess()
    counters = PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(counters)
    for source, name in ((ctypes.windll.psapi, "GetProcessMemoryInfo"),
                         (ctypes.windll.kernel32, "K32GetProcessMemoryInfo"),
                         (ctypes.windll.kernel32, "GetProcessMemoryInfo")):
        func = getattr(source, name, None)
        if func is None:
            continue
        try:
            func.restype = wintypes.BOOL
            func.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                             wintypes.DWORD]
            if func(handle, ctypes.byref(counters), counters.cb) and counters.WorkingSetSize:
                return round(counters.WorkingSetSize / 1048576.0, 2)
        except Exception:
            continue
    return 0.0


def token_live(area_dir):
    """Живой ли вход области (лечащий его обновляет, раз область работает)."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("sw_probe", SWITCH)
        sw = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sw)
        store = sw.read_store(area_dir)
        records = store.get("records") or {}
        alive = [r for r in records.values()
                 if isinstance(r, dict) and r.get("accessToken")]
        if not alive:
            return False
        now = int(time.time() * 1000)
        alive.sort(key=lambda r: int(r.get("expiresAtMs") or 0), reverse=True)
        best = alive[0]
        expires = int(best.get("expiresAtMs") or 0)
        return (not expires or expires > now)
    except Exception:
        return False


areas = json.loads(os.environ.get("MINIMAX_PROBE_AREAS") or "[]")
prompt = os.environ.get("MINIMAX_PROBE_PROMPT") or "Ответь одним словом: работа."
repo = os.environ.get("MINIMAX_PROBE_REPO") or ""
token_wait = float(os.environ.get("MINIMAX_PROBE_TOKEN_WAIT") or "420")

# переписка — во временный каталог (переписку владельца не мутим),
# а реестр — настоящий: лечащий должен видеть область как работающую.
tmp = tempfile.mkdtemp(prefix="mgprobe-live-")
chat_store.HISTORY_FILE = Path(tmp) / "chat-history.json"

bridge = mb.Bridge()
before = rss_mb()

keys = []
for area in areas:
    slug = "probe-%s" % str(area.get("slug") or "")
    keys.append(slug)
    agent_chats.add(slug, title="проба #471 — %s" % (area.get("title") or slug),
                    area=str(area.get("slug") or ""), repo=repo, mode="tab")


def pulse():
    """Пульс реестра: без него запись пробы протухает, и лечащий перестаёт
    смотреть область (правило живости — 180 с)."""
    while True:
        time.sleep(30)
        try:
            agent_chats.touch()
        except Exception:
            pass


threading.Thread(target=pulse, daemon=True).start()


def cleanup():
    for slug in keys:
        try:
            agent_chats.remove(agent_chats.key_of(slug))
        except Exception:
            pass


lock = threading.Lock()
state = {"live": 0, "max_live": 0}
results = []


def run(index, area):
    slug = "probe-%s" % str(area.get("slug") or "")
    key = agent_chats.key_of(slug)
    started = time.time()
    try:
        res = bridge.cmd_chat_send({"chat": key, "text": prompt,
                                    "area": str(area.get("slug") or "")})
        status = str(res.get("status") or "")
        error = str(res.get("error") or "")
        text = str(res.get("text") or "")[:120]
    except Exception as exc:
        status, error, text = "error", str(exc), ""
    with lock:
        results.append({"slug": slug, "area": area.get("slug"),
                        "status": status, "error": error, "text": text,
                        "seconds": round(time.time() - started, 1)})


try:
    # 1) ждём живого входа: область зарегистрирована ⇒ лечащий её лечит
    deadline = time.time() + token_wait
    ready = {}
    while time.time() < deadline:
        ready = {}
        for area in areas:
            slug = str(area.get("slug") or "")
            ready[slug] = token_live(Path(str(area.get("dir") or "")))
        if all(ready.values()):
            break
        time.sleep(15)

    # 2) поднимаем нитки — **одновременно**
    threads = []
    for index, area in enumerate(areas):
        if not ready.get(str(area.get("slug") or "")):
            continue
        thread = threading.Thread(target=run, args=(index, area), daemon=True)
        threads.append(thread)
    peak = before
    for thread in threads:
        thread.start()
    while any(thread.is_alive() for thread in threads):
        peak = max(peak, rss_mb())
        with lock:
            state["max_live"] = max(state["max_live"], len(threads) - sum(
                1 for t in threads if not t.is_alive()))
        time.sleep(0.5)
    for thread in threads:
        thread.join(timeout=60)
    peak = max(peak, rss_mb())
    after = rss_mb()
finally:
    cleanup()

done = [item for item in results if item.get("status") == "done"]
print(json.dumps({
    "ok": bool(done),
    "count": len(results),
    "done": len(done),
    "max_live": state["max_live"],
    "before_mb": before,
    "peak_mb": peak,
    "after_mb": after,
    "delta_mb": round(peak - before, 2),
    "per_agent_mb": round((peak - before) / max(1, len(results)), 3),
    "agents": results,
}, ensure_ascii=False))
'''


# ──────────────────────────────────────────────── проба: свой десктоп

def desktop_probe(count: int, slugs: list[str] | None = None) -> dict[str, Any]:
    """Поднять N **своих** десктопов, измерить память и остановить их."""
    start = HERE / "mcode-project-start.ps1"
    stop = HERE / "mcode-project-stop.ps1"
    if not start.is_file():
        return {"ok": False, "error": "нет скрипта запуска: %s" % start}
    config = json.loads(core.CONFIG.read_text(encoding="utf-8")
                        if core.CONFIG.is_file() else "{}")
    known = {str(p.get("slug") or "") for p in (config.get("projects") or [])}
    if slugs:
        targets = [slug for slug in slugs if slug in known][:count]
    else:
        busy = set(desktop_costs(processes()).keys())
        targets = [slug for slug in sorted(known) if slug not in busy][:count]
    if len(targets) < count:
        return {"ok": False,
                "error": "не хватило областей для пробы: нужно %d, есть %d"
                         % (count, len(targets))}
    before = meminfo()
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    for slug in targets:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-WindowStyle", "Hidden", "-File", str(start),
                        "-Project", slug],
                       capture_output=True, text=True, timeout=240,
                       stdin=subprocess.DEVNULL, creationflags=flags)
    time.sleep(SETTLE_S)
    rows = processes()
    costs = desktop_costs(rows)
    measured = [costs[slug] for slug in targets if slug in costs]
    after = meminfo()
    result = {
        "ok": True,
        "mode": "desktop",
        "count": len(measured),
        "total_mb": round(sum(item["mb"] for item in measured), 1),
        "avg_mb": round(sum(item["mb"] for item in measured) / len(measured), 1)
        if measured else 0.0,
        "free_before_mb": before.get("free_mb"),
        "free_after_mb": after.get("free_mb"),
        "areas": measured,
    }
    # ⚠️ стоп — **своим** десктопам (чужие не трогаем: стенд общий).
    for slug in targets:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-WindowStyle", "Hidden", "-File", str(stop),
                        "-Project", slug],
                       capture_output=True, text=True, timeout=240,
                       stdin=subprocess.DEVNULL, creationflags=flags)
    result["stopped"] = True
    return result


# ────────────────────────────────────────────────────────────────── вывод

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("report", help="живая картина машины")
    head = sub.add_parser("headless", help="проба: агенты без окна")
    head.add_argument("--count", type=int, default=10)
    head.add_argument("--areas", action="append", default=[],
                      help="область для пробы (можно указать несколько раз)")
    head.add_argument("--keep", action="store_true",
                      help="не гасить запущенные процессы")
    tab = sub.add_parser("tab", help="проба: сессии в окне «МиниГена»")
    tab.add_argument("--count", type=int, default=10)
    tab.add_argument("--history-kb", type=int, default=0,
                     help="сколько килобайт переписки у каждой сессии")
    desk = sub.add_parser("desktop", help="проба: свои десктопы")
    desk.add_argument("--count", type=int, default=2)
    desk.add_argument("--area", action="append", default=[])
    live = sub.add_parser("live", help="проба: живые агенты вкладкой в «МиниГене»")
    live.add_argument("--count", type=int, default=10)
    live.add_argument("--areas", action="append", default=[],
                      help="область для пробы (можно указать несколько раз)")
    live.add_argument("--exclude", action="append", default=[],
                      help="область, которую не трогать")
    live.add_argument("--prompt", default=LIVE_PROBE_PROMPT,
                      help="текст задания для нитки")
    sub.add_parser("cleanup", help="убрать записи пробы из реестра программы")
    args = parser.parse_args()

    command = args.command or "report"
    if command == "report":
        data = report()
    elif command == "headless":
        data = headless_probe(args.count, keep=args.keep, wanted=args.areas or None)
    elif command == "tab":
        data = tab_probe(args.count, args.history_kb)
    elif command == "live":
        data = live_probe(args.count, wanted=args.areas or None,
                          exclude=args.exclude or None, prompt=args.prompt)
    elif command == "cleanup":
        data = {"ok": True, "removed": _cleanup_probe_entries(),
                "busy": sorted(_busy_areas())}
    else:
        data = desktop_probe(args.count, args.area or None)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0 if data.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
