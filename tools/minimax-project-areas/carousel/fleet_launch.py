#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Подъём нитки агента: **один** способ на круг флота и карусели смены.

Заказ владельца (01.12.2026, 13:20): «давай останови потихоньку всех агентов и
перезапусти их работу **тут в этом десктопе** в новой сессии, чтобы я видел
где что работает…». Промт КАРМАНА #471: круг и карусели смены умеют поднимать
нитку **в режиме вкладки** («вкладка в «МиниГене»»), а если режим недоступен —
честно пишут об этом в журнал и откатываются на режим без окна.

Почему нужен отдельный вход. Мост программы «МиниГен» говорит через
stdin/stdout: write-end трубы держит родитель-электрон, поэтому внешний
процесс **не может** вызвать `agents.chat.open` или `chat.send` (живой случай
01.12.2026). Значит «поднять нитку вкладкой» без нового входа в программу
нерешаема. Вход — **файл-очередь** (`%LOCALAPPDATA%\\minigen-gui\\agent-tasks.json`):
круг пишет задание, программа читает его, открывает вкладку, отдаёт текст
агенту и пишет статус назад.

⚠️ **Формат файла — формат программы** (`bridge/minigen_agent_tasks.py`): там
же читает и пишет сам «МиниГен». Здесь — только запись задания и чтение
статуса; приёмка (`test_tab_launch_for_circle.py`) сверяет обе стороны, чтобы
форматы не разъехались.

⚠️ **Ключ агента круга — свой**: `agent:fleet-<область>`. У программы есть
свои агенты, и область «ideas» общая (встроенный агент «Идеи» и проект круга
«ideas»). Один ключ — одна переписка, а два агента в одной области — два
писателя в одном дереве (ADR-0011). Поэтому у круга ключ свой, а `area`
остаётся настоящим: лечащий тогда видит область как рабочую.

⚠️ **Режим — переключателем, а не правкой кода**: режим области лежит в
машинном конфиге областей (`mcode-project-areas.json`, поле `launch`), и его
меняют в окне. Старый режим («свой десктоп») и режим «без окна» остаются на
месте — круг просто их уважает.

⚠️ **Промт КАРМАНА #1369 — мост окна и причина отказа**:

- **Очередь читает мост окна**, а не оболочка окна: процесс
  `minigen_bridge.py` **без** `--daemon` (фоновый демон очередь не читает).
  Живой случай 05.12: окно «МиниГена» жило с 04.12 17:11, а моста не было ⇒
  очередь заданий не читал никто, ни одна нитка круга за сутки не пошла
  вкладкой. Поэтому «окна нет?» — **догадка**, а мост проверяется: правдивая
  причина называется прямо, а починку окна делает владелец (перезапуск
  «МиниГена»).
- **Причина программы не затирается**: программа честно пишет в задание
  «в области X уже идёт нитка — вторую не поднимаем», а круг переписывал это
  на своё «программа не взяла задание» ⇒ разбор в журнале был бесполезен.
  Теперь причина программы сохраняется в статусе задания.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

#: Стор программы «МиниГен» на машине (реестр агентов, очередь заданий).
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
#: Файл очереди заданий — **тот же**, что читает программа.
TASKS_FILE = LOCAL / "agent-tasks.json"
#: Файл блокировки (круг и программа пишут в один файл).
LOCK_FILE = LOCAL / "agent-tasks.lock"

#: Режимы запуска нитки — те же значения, что знает программа.
MODE_DESKTOP = "desktop"
MODE_TAB = "tab"
MODE_HEADLESS = "headless"
MODES = (MODE_DESKTOP, MODE_TAB, MODE_HEADLESS)

#: Префикс слага агента круга (см. ADR-0011 в шапке модуля).
FOREIGN_PREFIX = "fleet-"

#: Статусы задания — те же, что у программы.
STATUS_PENDING = "pending"
STATUS_CLAIMED = "claimed"
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_FAILED = "failed"

#: Сколько ждём, пока программа возьмёт задание (секунды).
CLAIM_WAIT_S = 25.0
#: Как часто смотрим статус задания (секунды).
CLAIM_POLL_S = 0.4
#: Зависшая блокировка (процесс убили) — забираем через столько.
LOCK_STALE_S = 30.0


# ──────────────────────────────────────────────────────── где живёт программа

#: Ядро «МиниГена» — загружается один раз (как и в остальных модулях круга).
_CORE = None


def core():
    """Ядро «МиниГена» — из этого же дерева (источник истины)."""
    global _CORE
    if _CORE is not None:
        return _CORE
    import importlib.util
    tools = Path(__file__).resolve().parent.parent
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    spec = importlib.util.spec_from_file_location(
        "minigen_core_fleet_launch", str(tools / "minigen_core.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _CORE = mod
    return mod


# ──────────────────────────────────────────────────────────── режим нитки

def mode_for_area(area: str, default: str = MODE_HEADLESS) -> str:
    """Режим запуска нитки в области: её собственный, иначе заданный.

    ⚠️ Переключатель — **машинный** (поле `launch` в конфиге областей): его
    меняют в окне, а не правкой кода. Если область своего режима не объявила —
    берётся `default` (круг по умолчанию поднимает нитку **вкладкой**,
    карусели смены — по-прежнему без окна, пока владелец не переключит).
    """
    slug = str(area or "").strip()
    if not slug:
        return default
    try:
        for item in core().areas():
            if str(item.get("slug") or "") != slug:
                continue
            own = str(item.get("launch") or "").strip().lower()
            return own if own in MODES else default
    except Exception:  # noqa: BLE001 — конфиг не прочитан ⇒ режим по умолчанию
        return default
    return default


def agent_slug(area: str) -> str:
    """Слаг агента круга в области (`fleet-<область>`)."""
    slug = str(area or "").strip()
    if not slug:
        return ""
    return slug if slug.startswith(FOREIGN_PREFIX) else FOREIGN_PREFIX + slug


def chat_key(area: str) -> str:
    """Ключ переписки агента круга в области."""
    slug = agent_slug(area)
    return ("agent:%s" % slug) if slug else ""


def prompt_id(text: str) -> str:
    """Номер промта из текста задания («Промт КАРМАНА #464» → «464»)."""
    import re
    match = re.search(r"(?i)промт\s+кармана\s*#(\d{2,4})", str(text or ""))
    return match.group(1) if match else ""


# ────────────────────────────────────── реестр агентов программы (видимость)

#: Реестр агентских чатов программы «МиниГен» (на машине, не в репозитории).
AGENT_CHATS_FILE = LOCAL / "agent-chats.json"


def _agent_chats_module():
    """Модуль реестра программы (если программа установлена на машине)."""
    import importlib.util
    app = (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
           / "Programs" / "МиниГен" / "app" / "bridge" / "minigen_agent_chats.py")
    if not app.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("minigen_agent_chats_fleet",
                                                      str(app))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:  # noqa: BLE001 — нет модуля ⇒ пишем сами, формат тот же
        return None


def _write_agent_entry(slug: str, title: str, area: str, repo: str,
                       pid: int, mode: str) -> dict[str, Any]:
    """Запасной путь: запись в реестр напрямую (тот же формат записи)."""
    key = "agent:%s" % slug
    items: list[dict[str, Any]] = []
    try:
        data = json.loads(AGENT_CHATS_FILE.read_text(encoding="utf-8"))
        raw = data.get("chats") if isinstance(data, dict) else data
        items = [i for i in (raw or []) if isinstance(i, dict)]
    except (OSError, ValueError, TypeError):
        items = []
    entry = next((i for i in items if str(i.get("key") or "") == key), None)
    if entry is None:
        entry = {"key": key, "slug": slug, "started_at": int(time.time() * 1000)}
        items.append(entry)
    entry["title"] = title
    entry["area"] = area
    entry["repo"] = repo
    entry["mode"] = mode
    entry["pid"] = int(pid or 0)
    entry["seen_at"] = int(time.time() * 1000)
    try:
        AGENT_CHATS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = AGENT_CHATS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, "updated_at": int(time.time() * 1000),
                                   "chats": items}, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(str(tmp), str(AGENT_CHATS_FILE))
    except OSError:
        return {}
    return entry


def register(area: str, title: str = "", repo: str = "",
             mode: str = MODE_HEADLESS, pid: int = 0) -> dict[str, Any]:
    """Записать внешнего агента в реестр программы — его увидит владелец.

    ⚠️ Ключ — `agent:fleet-<область>`: для программы такая запись **чужая**,
    и её не переписывает никто, кроме круга (см. `minigen_agent_chats.py`).
    """
    slug = agent_slug(area)
    if not slug:
        return {}
    mod = _agent_chats_module()
    if mod is not None:
        try:
            if hasattr(mod, "add_foreign"):
                entry = mod.add_foreign(slug, title=title, area=area, repo=repo,
                                        mode=mode)
            else:
                entry = mod.add(slug, title=title, area=area, repo=repo, mode=mode)
            if pid:
                mod.set_runtime(slug, pid=pid)
            return entry
        except Exception:  # noqa: BLE001 — пишем сами, формат тот же
            pass
    return _write_agent_entry(slug, title, area, repo, pid, mode)


def unregister(area: str) -> None:
    """Убрать внешнего агента из реестра (работа закончилась)."""
    slug = agent_slug(area)
    if not slug:
        return
    mod = _agent_chats_module()
    if mod is not None:
        try:
            mod.remove(mod.key_of(slug))
            return
        except Exception:  # noqa: BLE001 — убираем сами
            pass
    try:
        data = json.loads(AGENT_CHATS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    raw = data.get("chats") if isinstance(data, dict) else data
    items = [i for i in (raw or []) if isinstance(i, dict)
             and str(i.get("key") or "") != "agent:%s" % slug]
    try:
        AGENT_CHATS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = AGENT_CHATS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, "updated_at": int(time.time() * 1000),
                                   "chats": items}, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(str(tmp), str(AGENT_CHATS_FILE))
    except OSError:
        pass


# ────────────────────────────────────────────────────── очередь заданий

def _lock_acquire(timeout: float = 5.0) -> bool:
    """Взять блокировку файлом (O_EXCL) — как в программе."""
    deadline = time.time() + max(0.0, timeout)
    while True:
        try:
            LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        try:
            if LOCK_FILE.exists() and (time.time() - LOCK_FILE.stat().st_mtime) > LOCK_STALE_S:
                LOCK_FILE.unlink()
        except OSError:
            pass
        try:
            fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            if time.time() >= deadline:
                return False
            time.sleep(0.05)
            continue
        try:
            os.write(fd, str(os.getpid()).encode("ascii"))
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass
        return True


def _lock_release() -> None:
    try:
        LOCK_FILE.unlink()
    except OSError:
        pass


def load_tasks() -> list[dict[str, Any]]:
    """Задания из очереди (пусто — файла нет или он битый)."""
    try:
        data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("tasks") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)
            and str(item.get("id") or "")]


def save_tasks(items: list[dict[str, Any]]) -> bool:
    """Записать задания (атомарно)."""
    payload = {"version": 1, "updated_at": int(time.time()), "tasks": list(items or [])}
    tmp = TASKS_FILE.with_suffix(".tmp")
    try:
        TASKS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(TASKS_FILE))
        return True
    except OSError:
        try:
            if tmp.is_file():
                tmp.unlink()
        except OSError:
            pass
        return False


def enqueue(slug: str, area: str, repo: str, title: str, text: str,
            key: str = "") -> dict[str, Any]:
    """Положить задание в очередь программы (нитка вкладкой)."""
    now = int(time.time())
    task = {
        "id": "%d-%s" % (now, uuid.uuid4().hex[:8]),
        "slug": str(slug or "").strip(),
        "area": str(area or slug or "").strip(),
        "repo": str(repo or ""),
        "title": str(title or slug or ""),
        "text": str(text or ""),
        "key": str(key or ""),
        "mode": MODE_TAB,
        "status": STATUS_PENDING,
        "error": "",
        "result": {},
        "created_at": now,
        "updated_at": now,
    }
    if not _lock_acquire():
        return dict(task, status=STATUS_FAILED,
                    error="очередь занята (запись занята другим процессом)")
    try:
        items = load_tasks()
        items.append(task)
        if not save_tasks(items[-40:]):
            return dict(task, status=STATUS_FAILED, error="очередь не записана")
    finally:
        _lock_release()
    return task


def task_of(task_id: str) -> dict[str, Any]:
    """Задание по id (пусто — нет)."""
    for item in load_tasks():
        if str(item.get("id") or "") == str(task_id or ""):
            return item
    return {}


def status_of(task_id: str) -> str:
    """Статус задания (пусто — задания нет)."""
    item = task_of(task_id)
    return str(item.get("status") or "").strip().lower()


def fail_task(task_id: str, error: str, keep_reason: bool = True) -> bool:
    """Пометить задание **ошибкой** (круг отказался от нитки).

    ⚠️ Промт КАРМАНА #472: задание, которое круг бросил, не должно потом
    поднять программа: «принято» — значит круг ждёт, а «ошибка с причиной» —
    значит нитка не поднята и поднимать её не надо (иначе программа поднимет
    лишнюю нитку в дереве, где уже работает круг ⇒ два писателя, ADR-0011).

    ⚠️ Промт КАРМАНА #1369: **причину программы не затираем**. Программа
    пишет в задание честное «в области X уже идёт нитка — вторую не
    поднимаем»; если круг перепишет это на своё «программа не взяла задание»,
    разбор в журнале бесполезен (живой случай 05.12). Поэтому своя причина
    подставляется только когда в задании ещё **никто** ничего не написал.
    """
    if not task_id:
        return False
    if not _lock_acquire():
        return False
    try:
        items = load_tasks()
        changed = False
        for item in items:
            if str(item.get("id") or "") != str(task_id or ""):
                continue
            item["status"] = STATUS_FAILED
            existing = str(item.get("error") or "").strip()
            item["error"] = existing if (keep_reason and existing) else str(error or "")
            item["updated_at"] = int(time.time())
            changed = True
            break
        if not changed:
            return False
        return save_tasks(items[-40:])
    finally:
        _lock_release()


# ────────────────────────────────────────────── мост окна программы

#: Мост программы — по имени файла в командной строке.
BRIDGE_MARK = "minigen_bridge.py"

#: Кэш проверки моста: проверка — это процессы, она не мгновенная.
_BRIDGE_CACHE: dict[str, Any] = {"at": 0.0, "alive": False}


def _bridge_processes() -> list[dict[str, Any]]:
    """Процессы моста программы: pid и командная строка (пусто — не прочитано)."""
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like "
          "'*%s*' } | Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress"
          % BRIDGE_MARK)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                              capture_output=True, encoding="utf-8",
                              errors="replace", timeout=60,
                              stdin=subprocess.DEVNULL, creationflags=flags)
    except Exception:  # noqa: BLE001 — нет PowerShell ⇒ мост не виден
        return []
    raw = (proc.stdout or "").strip()
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except ValueError:
        return []
    if isinstance(data, dict):
        data = [data]
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        cmd = str(item.get("CommandLine") or "")
        if BRIDGE_MARK not in cmd:
            continue
        out.append({"pid": int(item.get("ProcessId") or 0), "cmd": cmd})
    return out


def window_bridge_alive(max_age: float = 20.0) -> bool:
    """Жив ли **мост окна** программы (тот, что читает очередь заданий).

    ⚠️ Мост окна — процесс `minigen_bridge.py` **без** `--daemon`: фоновый
    демон держит API и демонов, но очередь заданий читает **окно** (промт
    #471). Живой случай 05.12: окно «МиниГена» жило с 04.12 17:11, а моста
    окна не было ⇒ очередь не читал никто, ни одна нитка круга за сутки не
    пошла вкладкой (все шли без окна — около 380 МБ каждая).

    Проверка кэшируется на `max_age` секунд: она стоит процессов, а круг
    спрашивает её часто.
    """
    now = time.time()
    if now - float(_BRIDGE_CACHE.get("at") or 0) < max_age:
        return bool(_BRIDGE_CACHE.get("alive"))
    alive = False
    for item in _bridge_processes():
        if "--daemon" in item["cmd"]:
            continue          # фоновый демон: очередь он не читает
        alive = True
        break
    _BRIDGE_CACHE["at"] = now
    _BRIDGE_CACHE["alive"] = alive
    return alive


def report_to_panel(text: str, area: str = "") -> None:
    """Честное предупреждение — в «ящик отчётов» программы (его видит панель).

    ⚠️ Промт КАРМАНА #1369: предупреждение должно быть **видно владельцу**, а
    не только в журнале полосы: ящик отчётов читает и панель, и встроенная
    нейросеть программы. Вид `fleet` и уровень `warn` — не сбой программы,
    поэтому в корзину заданий отчёт не превращается.
    """
    try:
        core().report("warn", "fleet", str(text or ""), area=str(area or ""),
                      source="minigen")
    except Exception:  # noqa: BLE001 — ящик отчётов не главное
        pass


def not_taken_reason(area: str = "") -> str:
    """Честная причина, почему программа не взяла задание.

    ⚠️ Промт КАРМАНА #1369: «окна нет?» — **догадка**, а мост окна проверяем:
    очередь читает процесс `minigen_bridge.py` без `--daemon`. Если моста нет
    — называем это прямо (починку окна делает владелец), а не прячем за
    вопросительным знаком.
    """
    # ⚠️ Фраза «не взяла» — **обязательная** часть причины: по ней видно, что
    #    нитка не поднята и круг откатывается (контракт приёмки
    #    `test_agent_task_queue.py`). Причина моста — **добавка** к ней, а
    #    не замена: иначе разбор в журнале снова теряет, что именно случилось.
    where = (" в области %s" % area) if area else ""
    if not window_bridge_alive():
        return ("программа «МиниГен» не взяла задание%s: мост окна не запущен "
                "(процесс %s без --daemon не найден) — очередь заданий никто не "
                "читает; починку окна делает владелец (перезапуск «МиниГена»)"
                % (where, BRIDGE_MARK))
    return ("программа «МиниГен» не взяла задание%s (мост окна жив, но задание не "
            "прочитано — причина у программы)" % where)


# ──────────────────────────────────────────────────────── подъём нитки

def raise_tab(area: str, repo: str, title: str, text: str,
              wait: float = CLAIM_WAIT_S) -> dict[str, Any]:
    """Поднять нитку **вкладкой в «МиниГене»** (через очередь программы).

    ⚠️ Возвращает `ok=True`, когда **нитка поднята** (программа взяла задание
    и открыла вкладку), а не когда ход закончился: ход идёт в программе и
    длится десятки секунд (совет специалистов + модель), а круг должен взять
    следующий проект, не ожидая конца хода.

    ⚠️ **Честный откат** (промт КАРМАНА #472). Ответ тут — **три** случая, а
    не два:

    - `ok=True` — нитка поднята, программа работает;
    - `ok=False, claimed=False` — программа **не взяла** задание (её нет или
      она не читает очередь): кругу можно откатываться на режим без окна;
    - `ok=False, claimed=True` — программа задание **взяла**, но нитку ещё не
      подняла: второй писатель в дереве не поднимаем (ADR-0011) ⇒ ждём её.

    ⚠️ Отказ круг **записывает в очередь** (`fail_task`): поднятая программой
    лишняя нитка в дереве круга — это два писателя на одно дерево.
    """
    slug = agent_slug(area)
    if not slug:
        return {"ok": False, "error": "не указана область"}
    if not str(text or "").strip():
        return {"ok": False, "error": "в нитке нет текста задания"}
    task = enqueue(slug, str(area or slug), str(repo or ""), str(title or slug),
                   str(text), key=chat_key(area))
    task_id = str(task.get("id") or "")
    if not task_id:
        return {"ok": False, "error": "задание не записано"}
    deadline = time.time() + max(1.0, float(wait))
    while time.time() < deadline:
        status = status_of(task_id)
        if status == STATUS_RUNNING:
            return {"ok": True, "task_id": task_id, "key": chat_key(area),
                    "tab_key": _tab_key_of(task_id), "slug": slug, "area": area,
                    "mode": MODE_TAB}
        if status == STATUS_DONE:
            return {"ok": True, "task_id": task_id, "key": chat_key(area),
                    "tab_key": _tab_key_of(task_id), "slug": slug, "area": area,
                    "mode": MODE_TAB, "done": True}
        if status == STATUS_FAILED:
            item = task_of(task_id)
            why = str((item or {}).get("error") or "программа не подняла нитку")
            # ⚠️ Причина программы — в журнал и в панель как есть: она
            #    конкретнее любой догадки круга («в области X уже идёт нитка»).
            report_to_panel("задание %s в области %s отклонено программой: %s"
                            % (task_id[:12], area, why), area=area)
            return {"ok": False, "task_id": task_id, "area": area, "error": why}
        time.sleep(CLAIM_POLL_S)
    # ⚠️ Честно: программа не взяла задание — окна нет (или программа занята
    # другим делом и не читает очередь). Нитка не поднята ⇒ откат.
    # ⚠️ Промт КАРМАНА #1369: причину программы **не затираем** — если она уже
    #    написана в задании, берём её; иначе называем правдивую причину
    #    (мост окна жив или мёртв), а не «окна нет?».
    status = status_of(task_id)
    claimed = status == STATUS_CLAIMED
    item = task_of(task_id)
    program_why = str((item or {}).get("error") or "").strip()
    if program_why:
        why = program_why
    elif claimed:
        why = "программа взяла задание, но нитку не подняла"
    else:
        why = not_taken_reason(area)
    if not claimed:
        # Задание круг бросил ⇒ помечаем ошибкой: программа не должна поднять
        # его позже (в дереве уже работает круг ⇒ два писателя, ADR-0011).
        # Причина программы при этом **остаётся** (см. `fail_task`).
        fail_task(task_id, why)
        report_to_panel("задание %s в области %s не взято программой: %s"
                        % (task_id[:12], area, why), area=area)
    return {"ok": False, "task_id": task_id, "area": area, "claimed": claimed,
            "error": why}


def _tab_key_of(task_id: str) -> str:
    """Ключ вкладки, которую открыла программа (свой агент области).

    ⚠️ Промт КАРМАНА #472: программа открывает **своего** агента области —
    по ключу `agent:<слаг>`; ключ `agent:fleet-<область>` — чужой (круг).
    """
    item = task_of(task_id)
    result = item.get("result") if isinstance(item.get("result"), dict) else {}
    return str(result.get("key") or "")
