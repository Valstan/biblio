# -*- coding: utf-8 -*-
"""Живой десктоп: находим уже запущенный MiniMax Code и обслуживаем его сессии.

Заказ владельца (01.12.2026, промт КАРМАНА #511): «…я просто мини макс, с
ярлыка, вот установленный мини макс есть, я его запускаю, и установленный мини
ген есть, чтобы он автоматически находил эту мою сессию, ну, как бы
перехватывал… и обслуживал бы этот десктоп, не создавая новых десктопов или
терминальных сессий… чтобы я их видел, мог между ними ходить, перещелкивать,
смотреть, что там происходит… а миниген вовремя просто меняет у этого
приложения аккаунт, чтобы программирование шло непрерывно… ну и следил бы за
сессиями, если они там тормознулись на паузу, вдруг что-то встали, ну, чтоб
посылал команду продолжить автоматически».

Суть: программа и круг живут **рядом** с десктопом владельца, но не могут им
управлять. Этот модуль — та часть моста, которая:

- **находит** уже запущенный MiniMax Code (без всякой настройки со стороны
  владельца) и показывает его области и открытые в них сессии;
- **посылает команду** в живую сессию («Продолжай: …»);
- **меняет аккаунт** области тем же путём, каким это умеет Мозг
  (`minimax-switch.py pull <область> --apply --note`).

Откуда программа берёт список (важно для отчёта):

1. **Каталоги данных** `%USERPROFILE%\\.minimax-areas\\*` — у каждой области
   свой каталог (`sessions/`, `v2/`, `run/`, `auth/`, `logs/`). Это **источник
   правды** о том, какие области на машине есть вообще: он не зависит от
   реестра программы и не требует настройки со стороны владельца;
2. **Реестр областей программы** `C:\\Users\\valstan\\bin\\mcode-project-areas.json`
   (`slug`, название, папка проекта, режим запуска) — он даёт **названия и
   папки**, а список областей — не он;
3. **Процессы** — `MiniMax Code.exe --user-data-dir=…\\.minimax-areas\\<область>`
   ⇒ в этой области сейчас открыт **живой десктоп**: у него есть pid, память и
   папка проекта, которую он открыл.

⚠️ **Управлять сессией чужого запущенного приложения — не то же самое, что
своей вкладкой.** Канал здесь один и он общий: `mcode exec --session <id>` с
`MINIMAX_DATA_DIR=<каталог области>`. CLI работает с **рантаймом области**,
а рантайм общий для окна и для десктопа ⇒ команда доходит до сессии, открытой
у владельца в его окне. Обход — не IPC внутрь чужого процесса (окно MiniMax
Code не отдаёт такой канал), а вход в тот же рантайм с другой стороны.

⚠️ **Данные чужих сессий — только чтение** (кроме самой команды): история
читается, команда отправляется; `auth/`, токены и учётные данные программа не
трогает — смену аккаунта делает `minimax-switch.py` (единственная реализация
механики входа).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

#: Имя образа десктопа MiniMax Code (в WMI — имя файла).
DESKTOP_EXE = "MiniMax Code.exe"

#: `--user-data-dir="…\\.minimax-areas\\<область>\\electron"`.
_USER_DATA_DIR = re.compile(r"--user-data-dir[=\s]+\"?([^\"\s]+)", re.I)

#: `--app-user-model-id=MiniMaxCode.<слаг>` — слаг области от самого десктопа.
_AUMID = re.compile(r"--app-user-model-id[=\s]+MiniMaxCode\.([A-Za-z0-9_-]+)", re.I)

#: Значение каталога данных областей (то же, что у ядра).
DEFAULT_AREAS_ROOT = Path.home() / ".minimax-areas"

#: Канал команд в живую сессию — словами для отчёта и для окна.
SEND_CHANNEL = ("mcode exec --session <id> --cwd <папка> "
                "(MINIMAX_DATA_DIR=<каталог области>, текст через stdin)")

#: Сколько строк хвоста журнала отправок показывать при отказе.
LOG_TAIL_LINES = 12

#: Сколько секунд ждём подтверждения, что сессия приняла реплику.
DELIVERY_WAIT_SEC = 20


# ──────────────────────────────────────────────────────────────── где живут области

def areas_root(core: Any = None) -> Path:
    """Каталог данных областей: `%USERPROFILE%\\.minimax-areas`.

    ⚠️ Порядок: переменная машины `MINIMAX_AREAS_ROOT` → каталог из ядра →
    умолчание. Ядро — источник правды: у него тот же путь, что у сторожа
    сессий и у переключателя аккаунтов.
    """
    env = os.environ.get("MINIMAX_AREAS_ROOT")
    if env:
        return Path(env)
    root = getattr(core, "AREAS_ROOT", None) if core is not None else None
    if root:
        return Path(root)
    return DEFAULT_AREAS_ROOT


def area_dirs(root: Path | None = None) -> list[Path]:
    """Каталоги областей, которые есть на машине.

    ⚠️ Это **не** реестр программы: тут и те области, которых программа не
    знает (владелец открыл десктоп, а область в реестр не заведена). Именно
    поэтому «перехват» и работает без настройки со стороны владельца.
    """
    base = Path(root or areas_root())
    try:
        return sorted(p for p in base.iterdir() if p.is_dir())
    except OSError:
        return []


def registered_areas(core: Any) -> dict[str, dict[str, Any]]:
    """Области реестра программы — по **имени каталога**.

    ⚠️ Ключ — имя каталога (`p-brain2`), а не слаг (`brain2`): раздел
    «живой десктоп» говорит и о слагах, и об областях вне реестра, и ключ
    должен быть один.
    """
    out: dict[str, dict[str, Any]] = {}
    if core is None:
        return out
    try:
        areas = core.areas() or []
    except Exception:  # noqa: BLE001 — реестр не прочитан ⇒ пусто
        return out
    for area in areas:
        if not isinstance(area, dict):
            continue
        name = Path(str(area.get("dir") or "")).name
        if name:
            out[name] = area
    return out


# ───────────────────────────────────────────────────────────────── разбор процессов

def parse_desktop_cmd(cmd: str) -> dict[str, str]:
    """Разобрать командную строку процесса десктопа.

    Возвращает: `area` — имя каталога области, `slug` — слаг из AUMID,
    `workspace` — папка проекта, которую десктоп открыл, `data_dir` — каталог
    данных десктопа. Пустая строка — там, чего в строке нет.

    ⚠️ `data_dir` — каталог данных десктопа: он и опознаёт окно, у которого
    области нет (запущено **вне** `.minimax-areas`) — без него такое окно
    терялось бы молча (живой случай 05.12). Основной ключ десктопа — область
    (одна область ⇒ один десктоп), а `data_dir` — запасной ключ для окон без
    области.
    """
    text = cmd or ""
    out = {"area": "", "slug": "", "workspace": "", "data_dir": ""}

    match = _USER_DATA_DIR.search(text)
    if match:
        out["data_dir"] = match.group(1)
        # ⚠️ Путь режем **сами** по обоим разделителям: `pathlib.Path` на
        # POSIX не знает обратного слэша ⇒ на CI (Linux) область не находилась
        # никогда (живой случай 01.12, гейт был красным).
        parts = [part for part in re.split(r"[\\/]+", match.group(1)) if part]
        # ⚠️ Каталог данных называется `.minimax-areas` — **с точкой**: сравниваем
        # без неё, иначе область не находилась никогда.
        for index, part in enumerate(parts):
            if part.lower().lstrip(".") == "minimax-areas":
                if index + 1 < len(parts):
                    out["area"] = parts[index + 1]
                break

    aumid = _AUMID.search(text)
    if aumid:
        out["slug"] = aumid.group(1)

    # ⚠️ Значения опций (`--user-data-dir="…"`) — не позиционные аргументы:
    # убираем их, иначе папкой проекта посчитался бы каталог данных области.
    stripped = re.sub(r"--[A-Za-z0-9-]+[=\s]+\"[^\"]*\"", " ", text)
    stripped = re.sub(r"--[A-Za-z0-9-]+[=\s]+\S+", " ", stripped)
    candidates = re.findall(r"\"([^\"]+)\"|(\S+)", stripped)
    fallback = ""
    for quoted, plain in candidates:
        token = quoted or plain
        if not token or token.lower().endswith(".exe"):
            continue
        if not re.match(r"^[A-Za-z]:[\\/]", token):
            continue
        if not fallback:
            fallback = token
        try:
            if Path(token).is_dir():
                out["workspace"] = token
                break
        except OSError:
            continue
    # ⚠️ Папки может не быть на этой машине (например, в приёмке на CI) ⇒
    # берём первый подходящий путь: иначе проект был бы «неизвестен».
    if not out["workspace"]:
        out["workspace"] = fallback
    return out


#: Сколько секунд живёт снимок десктопов (окно спрашивает по таймеру).
SCAN_TTL_SEC = 8.0

#: Сколько секунд ждём точечный запрос процессов.
SCAN_TIMEOUT_SEC = 25

_SCAN_LOCK = threading.Lock()
_SCAN_CACHE: dict[str, Any] = {
    "ts": 0.0, "procs": [], "ok": False, "why": "", "took_ms": 0, "scanning": False,
}


def _scan_now() -> tuple[list[dict[str, Any]], str, int]:
    """Точечный запрос процессов MiniMax Code — **без снимка всей машины**."""
    import minigen_machine as machine
    started = time.time()
    try:
        procs, err = machine.processes_by_name([DESKTOP_EXE],
                                               timeout=SCAN_TIMEOUT_SEC)
    except Exception as exc:  # noqa: BLE001 — сбой скана не должен ронять окно
        return [], "%s: %s" % (type(exc).__name__, str(exc)[:120]), 0
    took = int((time.time() - started) * 1000)
    if err:
        return [], err, took
    return list(procs), "", took


def _scan_worker() -> None:
    """Фоновый запрос: обновляет кэш, окно ждёт **не блокируя**."""
    procs, why, took = _scan_now()
    with _SCAN_LOCK:
        if why:
            # ⚠️ Неудачный запрос **не выбрасывает** прошлый список: десктоп
            # мог и не закрыться. Ответ при этом честный: `ok` — нет, `why` —
            # причина, а список помечен устаревшим.
            _SCAN_CACHE["ok"] = False
            _SCAN_CACHE["why"] = why
            _SCAN_CACHE["took_ms"] = took
            _SCAN_CACHE["ts"] = time.time()
        else:
            _SCAN_CACHE.update({"procs": procs, "ok": True, "why": "",
                                "took_ms": took, "ts": time.time()})
        _SCAN_CACHE["scanning"] = False


def scan_desktops(fresh: bool = False) -> dict[str, Any]:
    """Живые десктопы — **точечным** запросом, в фоне и с честным ответом.

    Возвращает:
    - `procs` — процессы MiniMax Code (прошлый удачный список, если свежий
      запрос не удался);
    - `ok` — удалось ли узнать **сейчас**;
    - `why` — причина неудачи (пусто — всё в порядке);
    - `stale` — список прошлый (запрос не удался, десктоп мог и не закрыться);
    - `scanning` — идёт ли запрос прямо сейчас.

    ⚠️ Живой случай 05.12: десктоп опирался на общий снимок машины (10+ с,
    вся машина; при неудаче — пусто **молча**), и владелец видел «открытых
    десктопов нет», хотя его окно было на экране. Теперь запрос точечный,
    идёт **в фоне** и **отвечает честно**.
    """
    now = time.time()
    age = now - float(_SCAN_CACHE.get("ts") or 0)
    if fresh or age > SCAN_TTL_SEC:
        with _SCAN_LOCK:
            start = not _SCAN_CACHE.get("scanning")
            if start:
                _SCAN_CACHE["scanning"] = True
        if start:
            threading.Thread(target=_scan_worker, daemon=True).start()
    ok = bool(_SCAN_CACHE.get("ok"))
    return {
        "procs": list(_SCAN_CACHE.get("procs") or []),
        "ok": ok,
        "why": str(_SCAN_CACHE.get("why") or ""),
        "stale": bool(_SCAN_CACHE.get("procs")) and not ok,
        "scanning": bool(_SCAN_CACHE.get("scanning")),
        "took_ms": int(_SCAN_CACHE.get("took_ms") or 0),
        "age_ms": int(age * 1000),
        "source": "точечный запрос процессов MiniMax Code",
    }


def live_desktops(procs: list[dict[str, Any]] | None = None,
                  scan: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Живые десктопы: какие окна MiniMax Code сейчас открыты.

    ⚠️ Считаем **все** процессы десктопа (главный, gpu, renderer, node) — они
    и есть память десктопа. Считать только главный процесс ⇒ «память» в
    списке была бы в разы меньше настоящей.

    ⚠️ Ключ десктопа — **область**, а не имя окна: для программы десктоп — это
    область (одна область ⇒ один десктоп, как и было). А десктоп **вне**
    `.minimax-areas` (область неизвестна) виден всё равно — по своему каталогу
    данных: раньше он просто терялся (живой случай 05.12: «открытых десктопов
    нет», хотя окно владельца было на экране).
    """
    if procs is None:
        if scan is None:
            scan = scan_desktops()
        procs = (scan or {}).get("procs") or []
    by_key: dict[str, dict[str, Any]] = {}
    # ⚠️ Помощники MiniMax Code (`--input-type=module`) запускаются **без**
    # `--user-data-dir` ⇒ по каталогу данных они не относятся ни к одному
    # десктопу. Их привязываем по **родителю**: он и есть главный процесс
    # десктопа.
    orphans: list[dict[str, Any]] = []
    for proc in procs or []:
        if not isinstance(proc, dict):
            continue
        name = str(proc.get("name") or "")
        cmd = str(proc.get("cmd") or "")
        if DESKTOP_EXE.lower() not in (name or cmd).lower():
            continue
        parsed = parse_desktop_cmd(cmd)
        area = parsed["area"]
        data_dir = parsed["data_dir"]
        if not data_dir:
            orphans.append(proc)
            continue
        key = ("area:%s" % area) if area else ("data:%s" % data_dir.lower())
        item = by_key.setdefault(key, {
            "key": key, "area": area, "slug": "", "workspace": "",
            "data_dir": data_dir, "pids": [], "ram_mb": 0, "procs": 0,
            "known_area": bool(area), "main_pid": 0,
        })
        try:
            item["pids"].append(int(proc.get("pid") or 0))
        except (TypeError, ValueError):
            pass
        try:
            item["ram_mb"] += int(proc.get("ram") or 0)
        except (TypeError, ValueError):
            pass
        item["procs"] += 1
        if parsed["slug"] and not item["slug"]:
            item["slug"] = parsed["slug"]
        if parsed["workspace"] and not item["workspace"]:
            item["workspace"] = parsed["workspace"]
        # Главный процесс десктопа — тот, у которого нет `--type=` (окно).
        if not item["main_pid"] and "--type=" not in cmd:
            try:
                item["main_pid"] = int(proc.get("pid") or 0)
            except (TypeError, ValueError):
                item["main_pid"] = 0
    # Помощники — к своему десктопу (по главному процессу).
    for proc in orphans:
        try:
            ppid = int(proc.get("ppid") or 0)
        except (TypeError, ValueError):
            ppid = 0
        for item in by_key.values():
            if ppid and item.get("main_pid") == ppid:
                try:
                    item["pids"].append(int(proc.get("pid") or 0))
                except (TypeError, ValueError):
                    pass
                try:
                    item["ram_mb"] += int(proc.get("ram") or 0)
                except (TypeError, ValueError):
                    pass
                item["procs"] += 1
                break
    return list(by_key.values())


# ──────────────────────────────────────────────────────────────────────── снимок

def _session_list(mods: dict[str, Any], record: dict[str, Any]) -> list[dict[str, Any]]:
    """Сессии области — те же вердикты, что у сторожа сессий."""
    import minigen_state as state
    watcher = mods.get("sessionwatch")
    if watcher is None:
        return []
    area = {"slug": record.get("slug") or record.get("key") or "",
            "dir": Path(str(record.get("dir") or "")),
            "folder": record.get("folder") or ""}
    try:
        return [dict(item) for item in state.session_verdicts(mods, area)]
    except Exception:  # noqa: BLE001 — чужая область не должна ронять снимок
        return []


def account_facts(mods: dict[str, Any], area_dir: Path) -> dict[str, Any]:
    """Вход области — **по локальным файлам**, без сети.

    ⚠️ Панель вендора мы здесь **не зовём**: снимок смотрит окно по таймеру
    (раз в 5 с), а запрос к панели — это сеть и секунды. Здесь только то, что
    лежит на диске: есть ли токен, когда он протухнет, считает ли приложение
    себя вошедшим и есть ли эпоха входа (то есть вход меняется «на ходу»).
    """
    out: dict[str, Any] = {
        "known": False, "has_token": False, "expires_at": 0, "expires_in_min": 0,
        "app_status": "", "generation": 0, "epoch": False, "email": "",
        "stub_refresh": False,
    }
    switch = mods.get("switch")
    if switch is None or not area_dir:
        return out
    path = Path(area_dir)
    try:
        store = switch.read_store(path)
        rec = (store.get("records") or {}).get(switch.store_key(path)) or {}
        app = switch.read_app_state(path)
        meta = switch.read_meta(path)
    except Exception:  # noqa: BLE001 — чужая область не должна ронять снимок
        return out
    out["known"] = True
    out["has_token"] = bool(rec.get("accessToken"))
    try:
        out["expires_at"] = int(rec.get("expiresAtMs") or 0)
    except (TypeError, ValueError):
        out["expires_at"] = 0
    if out["expires_at"]:
        out["expires_in_min"] = int((out["expires_at"] - time.time() * 1000) / 60000)
    out["app_status"] = str(app.get("status") or "")
    try:
        out["generation"] = int(rec.get("generation") or 0)
    except (TypeError, ValueError):
        out["generation"] = 0
    out["epoch"] = bool(rec.get("loginEpoch"))
    out["email"] = str(meta.get("email") or rec.get("email") or "")
    out["stub_refresh"] = str(rec.get("refreshToken") or "").startswith("stub-")
    return out


def _epoch_of(switch: Any, area_dir: Path) -> str:
    """`loginEpoch` области — как в сторе (пусто — записи входа нет)."""
    if switch is None:
        return ""
    path = Path(area_dir)
    try:
        store = switch.read_store(path)
        rec = (store.get("records") or {}).get(switch.store_key(path)) or {}
    except Exception:  # noqa: BLE001 — чужая область не должна ронять снимок
        return ""
    return str(rec.get("loginEpoch") or "")


def discover(mods: dict[str, Any], with_sessions: bool = True) -> dict[str, Any]:
    """Снимок «живого десктопа»: области машины, их состояние и сессии.

    Возвращает:
    - `desktops` — **все** открытые окна MiniMax Code (pid, память, папка
      проекта, область, сессии, состояние входа);
    - `areas` — все области машины (из реестра и те, которых в реестре нет);
    - `scan` — как прошёл поиск десктопов: «ок» **или причина**, почему не
      вышло (молчаливого «десктопов нет» больше нет — живой случай 05.12);
    - `source` — откуда взялся список (для отчёта и для окна).
    """
    core = mods.get("core")
    root = areas_root(core)
    reg = registered_areas(core)
    scan = scan_desktops()
    desks = live_desktops(scan=scan)
    by_area: dict[str, dict[str, Any]] = {}
    for desk in desks:
        if desk.get("area"):
            by_area.setdefault(desk["area"], desk)

    names = {path.name for path in area_dirs(root)}
    names.update(reg.keys())
    names.update(by_area.keys())

    areas: list[dict[str, Any]] = []
    for name in sorted(names):
        record = reg.get(name) or {}
        desk = by_area.get(name) or {}
        path = Path(root) / name
        slug = str(record.get("slug") or desk.get("slug") or "")
        item: dict[str, Any] = {
            # ключ области во всём мире моста — имя каталога (`p-brain2`)
            "key": name,
            "slug": slug,
            "title": str(record.get("title") or (slug or name)),
            "folder": str(record.get("folder") or desk.get("workspace") or ""),
            "dir": str(path),
            "registered": bool(record),
            "live": bool(desk),
            "pids": list(desk.get("pids") or []),
            "ram_mb": int(desk.get("ram_mb") or 0),
            "procs": int(desk.get("procs") or 0),
            "workspace": str(desk.get("workspace") or ""),
            "exists": path.is_dir(),
            "sessions": [],
            # ⚠️ Вход области — по локальным файлам (без сети): окно должно
            # видеть, что вход протух, **не дожидаясь** ответа вендора.
            "account": account_facts(mods, path),
        }
        # ⚠️ Сессии читаем **только у живых десктопов**: это то, о чём
        # спрашивал владелец («видит его сессии»), а читать рантайм всех
        # областей — это работа сторожа, а не окна.
        if with_sessions and desk:
            item["sessions"] = _session_list(mods, item)
        areas.append(item)

    # ⚠️ Десктопы — **все окна**, а не только те, чья область есть в реестре:
    # окно, открытое вне `.minimax-areas`, тоже должно быть видно.
    desktops: list[dict[str, Any]] = []
    for desk in desks:
        item = dict(desk)
        area = str(desk.get("area") or "")
        row = next((a for a in areas if a["key"] == area), None) if area else None
        if row is not None:
            item["title"] = row["title"]
            item["folder"] = row["folder"]
            item["sessions"] = row.get("sessions") or []
            item["account"] = row.get("account") or {}
        else:
            item["title"] = "десктоп (область не опознана)"
            item["folder"] = str(desk.get("workspace") or "")
            item["sessions"] = []
            item["account"] = {}
        desktops.append(item)

    return {
        "areas": areas,
        "desktops": desktops,
        "scan": {key: value for key, value in scan.items() if key != "procs"},
        "root": str(root),
        "source": ("каталоги данных %s + реестр областей + %s"
                   % (root, scan.get("source") or "процессы MiniMax Code")),
        "known": bool(areas),
    }


def area_record(mods: dict[str, Any], key: str) -> dict[str, Any]:
    """Область по ключу: имя каталога (`p-brain2`) **или** слаг (`brain2`).

    ⚠️ Слаг удобен владельцу, имя каталога — единственное, что знает и
    переключатель аккаунтов. Принимаем оба.
    """
    wanted = str(key or "").strip()
    if not wanted:
        raise ValueError("не указана область")
    core = mods.get("core")
    root = areas_root(core)
    reg = registered_areas(core)
    desks = {item["area"]: item for item in live_desktops()}

    name = ""
    if wanted in reg:
        name = wanted
    elif wanted in desks:
        name = wanted
    else:
        for area_name, area in reg.items():
            if str(area.get("slug") or "") == wanted:
                name = area_name
                break
        if not name:
            candidate = root / wanted
            if candidate.is_dir():
                name = wanted
    if not name:
        raise ValueError("нет такой области: %s" % wanted)

    record = reg.get(name) or {}
    desk = desks.get(name) or {}
    slug = str(record.get("slug") or desk.get("slug") or "")
    return {
        "key": name,
        "slug": slug,
        "title": str(record.get("title") or (slug or name)),
        "folder": str(record.get("folder") or desk.get("workspace") or ""),
        "dir": Path(root) / name,
        "registered": bool(record),
        "live": bool(desk),
        "ram_mb": int(desk.get("ram_mb") or 0),
        "pids": list(desk.get("pids") or []),
    }


def find_session(watcher: Any, area: dict[str, Any], session_id: str) -> dict[str, Any]:
    """Сессия области по id (полное совпадение или начало id)."""
    wanted = str(session_id or "").strip()
    if not wanted:
        return {}
    for sess in watcher.sessions_of(area["dir"]) or []:
        if not isinstance(sess, dict):
            continue
        sid = str(sess.get("session_id") or "")
        if sid == wanted or sid.startswith(wanted):
            return sess
    return {}


# ──────────────────────────────────────────────────────────────── команда в сессию

def _log_tail(path: Path, lines: int = LOG_TAIL_LINES) -> str:
    """Хвост журнала отправок — там остаётся причина отказа CLI."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    tail = [line.strip() for line in text.splitlines() if line.strip()]
    return " | ".join(tail[-lines:])


def _log_since(path: Path, offset: int) -> str:
    """Что **дописано** в журнал отправок после `offset` байт.

    ⚠️ Журнал общий для всех отправок ⇒ «хвост» мог бы показать чужую
    ошибку. Поэтому читаем только то, что появилось после нашего старта.
    """
    try:
        with path.open("rb") as handle:
            handle.seek(int(offset))
            raw = handle.read()
    except OSError:
        return ""
    return raw.decode("utf-8", "replace")


def _user_replies(core: Any, area_dir: Path, session_id: str) -> list[str]:
    """Реплики пользователя в сессии (только чтение рантайма)."""
    con = core.connect(core.area_db(area_dir))
    if not con:
        return []
    try:
        rows = core.rows(
            con, "select role, data_json from local_runtime_message_rows "
                 "where session_id=? order by id desc limit 50", (session_id,))
    finally:
        con.close()
    out: list[str] = []
    for role, data in rows:
        if str(role or "") != "user":
            continue
        try:
            payload = json.loads(data or "{}")
        except ValueError:
            continue
        text = str(payload.get("msg_content") or "")
        if text:
            out.append(text)
    return out


def _delivered(core: Any, area_dir: Path, session_id: str, text: str) -> bool:
    """Приняла ли сессия нашу реплику.

    ⚠️ Проверка по **тексту в рантайме**, а не по «процесс пошёл»: CLI может
    умереть сразу после старта, и тогда «ход пошёл» — враньё (живой случай
    01.12: сессия была занята, а отчёт обещал успех).
    """
    needle = str(text or "").strip()
    if not needle:
        return False
    needle = needle[:60]
    for reply in _user_replies(core, area_dir, session_id):
        if needle in reply:
            return True
    return False


def send_command(mods: dict[str, Any], key: str, session_id: str, text: str,
                 force_closed: bool = False,
                 wait: int = DELIVERY_WAIT_SEC) -> dict[str, Any]:
    """Послать команду в **живую** сессию (десктопа владельца или свою).

    Канал: `mcode exec --session <id>` в контексте области (`MINIMAX_DATA_DIR`).
    Он работает и для чужого запущенного приложения: рантайм области общий, а
    CLI входит в него с другой стороны — в окно десктопа IPC-канала нет.

    ⚠️ `force_closed` — ручная команда владельца: снимает запреты «сессия уже
    закрыта» и «та же команда уже уходила». Без него стражи сторожа работают
    как обычно, и отказ приходит **с причиной**, а не молча.

    ⚠️ Проверка доставки — **две**: журнал CLI (если он упал с ошибкой —
    честная причина) и реплика в рантайме (если сессия её приняла).
    """
    watcher = mods.get("sessionwatch")
    if watcher is None:
        return {"ok": False, "why": "сторож сессий недоступен"}
    body = str(text or "").strip()
    if not body:
        return {"ok": False, "why": "пустое сообщение"}
    try:
        area = area_record(mods, key)
    except ValueError as exc:
        return {"ok": False, "why": str(exc)}

    sess = find_session(watcher, area, session_id)
    if not sess:
        return {"ok": False, "why": "сессия не найдена: %s" % session_id}

    core = mods.get("core")
    logs = Path(getattr(core, "LOCAL", Path(os.environ.get("LOCALAPPDATA", "")))) \
        / "sessionwatch-sends.log"
    try:
        offset = logs.stat().st_size if logs.is_file() else 0
    except OSError:
        offset = 0

    res = watcher.send_to_session(area, sess, body, background=True,
                                  force=True, force_closed=bool(force_closed))
    reason = str(res.get("why") or "")
    # ⚠️ Отказ сторожа приносит **всю сводку сессии** (иногда это километр
    # текста). В окно идёт короткая причина, подробность — отдельно.
    detail = ""
    if len(reason) > 200:
        detail = reason[200:].strip()
        reason = reason[:200].rstrip()
    result: dict[str, Any] = {
        "ok": bool(res.get("ok")),
        "why": reason,
        "detail": detail,
        "session_id": str(sess.get("session_id") or ""),
        "area": area["key"],
        "slug": area["slug"],
        "channel": SEND_CHANNEL,
    }

    # ⚠️ CLI мог умереть сразу после старта — тогда в журнале есть его причина.
    fresh = _log_since(logs, offset)
    failed = ""
    for line in fresh.splitlines():
        line = line.strip()
        if line.startswith("mcode exec failed"):
            failed = line
    if failed:
        # ⚠️ Причина от CLI — **свежая** (только то, что дописали мы).
        result["ok"] = False
        result["why"] = failed
    elif not result["ok"]:
        # Причина от стражи сторожа уже в `why`; хвост журнала сюда **не**
        # приставляем: он общий, и в нём может лежать чужая (старая) ошибка.
        pass
    elif wait > 0:
        # Ждём, пока сессия примет реплику: «ход пошёл» ≠ «реплика принята».
        deadline = time.time() + int(wait)
        got = False
        while time.time() < deadline:
            if _delivered(core, area["dir"], result["session_id"], body):
                got = True
                break
            time.sleep(1.0)
        result["delivered"] = got
        if got:
            result["why"] = "реплика принята сессией"
        else:
            result["why"] = ("ход пошёл, но сессия ещё не приняла реплику "
                             "(она занята — команда встанет в очередь)")

    try:
        core.log("Панель «МиниГен»: %s — команда в живую сессию %s: %s"
                 % (area["key"], str(sess.get("session_id") or "")[:12],
                    result["why"]))
    except Exception:  # noqa: BLE001 — журнал не главное
        pass
    return result


# ──────────────────────────────────────────────────────────────── история сессии

def read_messages(mods: dict[str, Any], key: str, session_id: str,
                  last: int = 50) -> dict[str, Any]:
    """Переписка сессии — **только чтение** рантайма области.

    ⚠️ Отдельная команда, а не `sessions.read`: та ищет область **по слагу в
    реестре**, а тут нужен ключ каталога — тогда историю видно и у области,
    которой в реестре нет (перехват живого десктопа).
    """
    import json as _json

    core = mods.get("core")
    watcher = mods.get("sessionwatch")
    if core is None or watcher is None:
        return {"error": "сторож сессий недоступен"}
    try:
        area = area_record(mods, key)
    except ValueError as exc:
        return {"error": str(exc)}
    sess = find_session(watcher, area, session_id)
    if not sess:
        return {"error": "сессия не найдена: %s" % session_id}
    con = core.connect(core.area_db(area["dir"]))
    if not con:
        return {"error": "нет базы области"}
    try:
        rows = core.rows(
            con, "select role, created_at_ms, data_json from local_runtime_message_rows "
                 "where session_id=? order by id desc limit ?",
            (sess["session_id"], int(last or 50)))
    finally:
        con.close()
    out = []
    for role, at, data in reversed(rows):
        try:
            payload = _json.loads(data or "{}")
        except ValueError:
            continue
        text = str(payload.get("msg_content") or "").strip()
        if not text:
            continue
        out.append({"role": role, "at": at, "text": text[:2000]})
    return {"session_id": sess["session_id"], "title": sess.get("title") or "",
            "messages": out, "area": area["key"], "slug": area["slug"]}


# ──────────────────────────────────────────────────────────────── смена аккаунта

def _rotate_local(switch: Any, area: dict[str, Any]) -> tuple[bool, str]:
    """Своя ротация: живой аккаунт из области, где владелец **не работает**.

    ⚠️ Механика входа — **одна** (`minimax-switch.py`); мост её только зовёт.
    """
    rotate = getattr(switch, "rotate_from_donor", None)
    if rotate is None:
        return False, ""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            ok, why = rotate(Path(area["dir"]))
    except Exception as exc:  # noqa: BLE001 — чужой сбой — не наш отказ
        return False, "своя ротация не вышла: %s" % exc
    return bool(ok), str(why or "")


def switch_account(mods: dict[str, Any], key: str) -> dict[str, Any]:
    """Сменить аккаунт MiniMax для области — тем же путём, каким умеет Мозг.

    Механика одна: `minimax-switch.py pull <область> --apply --note`. Мы **не
    переписываем** её — мы вызываем её (единственная реализация входа).

    Что делает программа сама: берёт у КАРМАНА один access-токен, проверяет
    его на вендоре и ставит в область. Что остаётся за владельцем: если в пуле
    нет свободных аккаунтов — нужен его вход в браузере (и тогда токен вводит
    он сам).

    ⚠️ **Смена БЕСШОВНАЯ** (подтверждено по бандлу нашего же приложения,
    29.11: `loginEpoch` при подмене **сохраняется**, а токен подставляется
    **на каждый запрос** — `tokenForLogin`): уже открытый десктоп подхватывает
    новый вход **на следующем запросе**, и перезапускать окно **не нужно**.
    Раньше здесь стояло обратное («смена видна в следующей сессии или после
    перезапуска окна») — это было неверно и пугало владельца.

    ⚠️ Если пул КАРМАНА недоступен, программа пробует **свою ротацию**: взять
    живой аккаунт из области, где владелец **не работает** (живой случай
    05.12: очки кончились ночью, пул был недоступен — и работа встала).
    """
    switch = mods.get("switch")
    if switch is None:
        return {"ok": False, "why": "переключатель аккаунтов недоступен"}
    try:
        area = area_record(mods, key)
    except ValueError as exc:
        return {"ok": False, "why": str(exc)}
    if not Path(area["dir"]).is_dir():
        return {"ok": False, "why": "каталога области нет: %s" % area["dir"]}

    epoch_before = _epoch_of(switch, area["dir"])
    args = argparse.Namespace(area=Path(area["dir"]).name, apply=True, note=True)
    buf = io.StringIO()
    code = 0
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = int(switch.cmd_pull(args))
    except Exception as exc:  # noqa: BLE001 — чужой сбой — не наш отказ
        return {"ok": False, "why": "смена аккаунта не вышла: %s" % exc,
                "log": buf.getvalue().strip(), "area": area["key"]}
    log = buf.getvalue().strip()
    tail = log.splitlines()[-1].strip() if log else ""
    ok = code == 0
    why = tail
    source = "пул КАРМАНА"

    if not ok:
        # ⚠️ Пул не дал ⇒ **своя ротация**: аккаунт из области, где владелец
        # не работает. Последний довод, но он **спасает работу**, когда пула
        # нет (живой случай 05.12).
        rot_ok, rot_why = _rotate_local(switch, area)
        if rot_ok:
            ok, why, source = True, rot_why, "своя ротация"
            log = (log + "\n" if log else "") + rot_why

    epoch_after = _epoch_of(switch, area["dir"])
    # ⚠️ Бесшовность — **доказуемо**: эпоха входа осталась прежней. Иначе
    # приложение сочтёт, что вход сменился, и оборвёт идущий ход (50112).
    # ⚠️ Прежней эпохи могло не быть (область вообще без входа) — тогда
    # обрывать нечего: десктоп просто войдёт.
    seamless = bool(epoch_after) and epoch_before == epoch_after
    try:
        core = mods.get("core")
        core.log("Панель «МиниГен»: %s — смена аккаунта (%s): %s"
                 % (area["key"], source, "сделана" if ok else why))
    except Exception:  # noqa: BLE001 — журнал не главное
        pass
    return {"ok": ok, "code": code, "why": why, "log": log,
            "area": area["key"], "slug": area["slug"],
            "source": source, "seamless": seamless, "restart_needed": False,
            "epoch_kept": seamless}
