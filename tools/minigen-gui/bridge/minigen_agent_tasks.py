"""Внешний вход в программу «МиниГен»: очередь заданий на агента (промт #471).

Заказ владельца (01.12.2026, 13:20): «перезапусти их работу **тут в этом
десктопе** в новой сессии, чтобы я видел где что работает, а то так вроде
гдето что-то работает какие-то агенты вроде как работают, но я не понимаю и
не вижу кто где работает и что делает».

Почему именно файл. Мост программы говорит через stdin/stdout: write-end
трубы держит родитель-электрон, поэтому внешний процесс **не может** вызвать
`agents.chat.open` или `chat.send` (живой случай 01.12.2026). Значит «круг
поднимает нитку вкладкой» без нового входа нерешаема. Вариантов было два:

- **(А) команда через локальный API** (`:8097`, тот же токен) — новая сетевая
  поверхность, кругу нужен токен;
- **(Б) файл-очередь** — программа читает файл, открывает вкладку, отдаёт
  текст агенту и пишет статус назад.

Выбран **(Б)**: новой сетевой поверхности не появляется, токен кругу не нужен,
а «программа не запущена» читается **честно** — статус задания не меняется, и
круг это видит (и откатывается на режим без окна). Решение за владельцем; если
он выберет (А), этот модуль останется совместимым: формат задания — тот же.

Формат файла (`%LOCALAPPDATA%\\minigen-gui\\agent-tasks.json`):

```json
{"version": 1, "tasks": [
  {"id": "…", "slug": "trener", "area": "trener", "repo": "D:\\…\\trener",
   "title": "trener — промт #464", "text": "…", "key": "agent:trener",
   "mode": "tab", "status": "pending", "error": "", "result": {},
   "created_at": 1764600000, "updated_at": 1764600000}]}
```

⚠️ **Пишут двое** (круг — задание, программа — статус), поэтому запись идёт
**под блокировкой файлом** (`agent-tasks.lock`, `O_EXCL`) и **атомарно**
(временный файл + переименование). Без блокировки один мог бы затереть чужую
правку: «статус есть, а задания нет» или наоборот.

⚠️ Файл — **на машине**, в публичный репозиторий не едет (канон владельца
27.11: локальные области и состояние машины наружу не выходят).
"""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

#: Стор программы на машине (настройки, история чата, реестр агентов).
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
#: Файл очереди заданий.
TASKS_FILE = LOCAL / "agent-tasks.json"
#: Файл блокировки (круг и программа пишут в один файл).
LOCK_FILE = LOCAL / "agent-tasks.lock"

#: Задание ждёт — его ещё не взяли.
STATUS_PENDING = "pending"
#: Задание взяли, но нитку ещё не подняли (проверка «одна область — одна нитка»).
STATUS_CLAIMED = "claimed"
#: Задание взяли: программа открыла вкладку и отдала текст.
STATUS_RUNNING = "running"
#: Ход агента закончился.
STATUS_DONE = "done"
#: Ход агента упал (или взять не удалось).
STATUS_FAILED = "failed"

#: Статусы, при которых задание ещё ждёт ответа (кругу — «не готово»).
STATUS_WAITING = (STATUS_PENDING, STATUS_CLAIMED)

#: Сколько ждать нитку после «взяли» (сек). Промт КАРМАНА #1189.
#:
#: ⚠️ Живой случай 04.12: программа взяла задание (`claimed`), нитку не подняла
#: (вкладка не открылась) — и задание осталось `claimed` **навсегда**: круг считал
#: промт «в работе» и больше его не брал, а место в круге было занято (живой
#: случай: два промта висели так с утра, один — около шести часов).
#:
#: Значение — как в заказе: «10–15 минут». Берём 15: нитка поднимается за секунды,
#: а модель может думать минутами.
CLAIM_TIMEOUT_S = 15 * 60

#: Сколько заданий держим в файле (старые уходят).
MAX_TASKS = 40
#: Сколько секунд задание может ждать в очереди, прежде чем протухнуть.
TASK_TTL_S = 6 * 3600
#: Сколько ждём блокировку (сек).
LOCK_WAIT_S = 5.0
#: Зависшая блокировка (процесс убили) — забираем через столько.
LOCK_STALE_S = 30.0


# ───────────────────────────────────────────────────────────── где лежит файл

def path() -> Path:
    """Файл очереди (путь наружу можно: секретов в нём нет)."""
    return TASKS_FILE


def lock_path() -> Path:
    """Файл блокировки."""
    return LOCK_FILE


# ─────────────────────────────────────────────────────────────── блокировка

def _lock_acquire(timeout: float = LOCK_WAIT_S) -> bool:
    """Взять блокировку файлом (O_EXCL). False — держит другой процесс."""
    deadline = time.time() + max(0.0, timeout)
    while True:
        try:
            LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return False
        try:
            if LOCK_FILE.exists() and (time.time() - LOCK_FILE.stat().st_mtime) > LOCK_STALE_S:
                LOCK_FILE.unlink()          # зависшая блокировка — забираем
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


# ──────────────────────────────────────────────────────────────── хранилище

def load() -> list[dict[str, Any]]:
    """Задания из файла (пусто — файла нет или он битый)."""
    try:
        data = json.loads(TASKS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("tasks") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        task_id = str(item.get("id") or "")
        if not task_id:
            continue
        out.append(item)
    return out


def save(items: list[dict[str, Any]]) -> bool:
    """Записать задания (атомарно). Успех — True."""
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


def _prune(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Убрать старые задания (файл не должен расти без предела).

    ⚠️ Возраст — по **любому** статусу: задание, оставшееся в «running» после
    падения программы, иначе жило бы вечно (живой случай 01.12: программа
    убили посреди хода — задание так и осталось «running»).
    """
    now = time.time()
    alive = [item for item in items
             if (now - float(item.get("updated_at") or 0)) < TASK_TTL_S]
    return alive[-MAX_TASKS:]


def _status_of(item: dict[str, Any]) -> str:
    return str((item or {}).get("status") or STATUS_PENDING).strip().lower()


# ────────────────────────────────────────────────────────────── операции

def enqueue(slug: str, area: str = "", repo: str = "", title: str = "",
            text: str = "", key: str = "", mode: str = "tab") -> dict[str, Any]:
    """Положить задание в очередь (круг так поднимает нитку вкладкой).

    Возвращает задание (с `id`) — по нему circle ждёт статуса.
    """
    now = int(time.time())
    task = {
        "id": "%d-%s" % (now, uuid.uuid4().hex[:8]),
        "slug": str(slug or "").strip(),
        "area": str(area or slug or "").strip(),
        "repo": str(repo or ""),
        "title": str(title or slug or ""),
        "text": str(text or ""),
        "key": str(key or ""),
        "mode": str(mode or "tab"),
        "status": STATUS_PENDING,
        "error": "",
        "result": {},
        "created_at": now,
        "updated_at": now,
    }
    if not _lock_acquire():
        # Блокировку держит другой — ждать негде: задание не принято.
        return dict(task, status=STATUS_FAILED,
                    error="очередь занята (запись занята другим процессом)")
    try:
        items = _prune(load())
        items.append(task)
        if not save(items):
            return dict(task, status=STATUS_FAILED, error="очередь не записана")
    finally:
        _lock_release()
    return task


def find(task_id: str) -> dict[str, Any] | None:
    """Задание по id (нет — None)."""
    for item in load():
        if str(item.get("id") or "") == str(task_id or ""):
            return item
    return None


def status_of(task_id: str) -> str:
    """Статус задания (пусто — задания нет)."""
    item = find(task_id)
    return _status_of(item) if item else ""


def pending() -> list[dict[str, Any]]:
    """Задания, которые ещё не взяты."""
    now = time.time()
    out = []
    for item in load():
        if _status_of(item) != STATUS_PENDING:
            continue
        if (now - float(item.get("created_at") or 0)) > TASK_TTL_S:
            continue
        out.append(item)
    return out


def set_status(task_id: str, status: str, error: str = "",
               result: dict[str, Any] | None = None) -> bool:
    """Записать статус задания (программа так отвечает кругу)."""
    if not _lock_acquire():
        return False
    try:
        items = load()
        changed = False
        for item in items:
            if str(item.get("id") or "") != str(task_id or ""):
                continue
            item["status"] = str(status or STATUS_PENDING)
            item["error"] = str(error or "")
            if result is not None:
                item["result"] = result
            item["updated_at"] = int(time.time())
            changed = True
            break
        if not changed:
            return False
        return save(_prune(items))
    finally:
        _lock_release()


def claim(task_id: str) -> bool:
    """Взять задание (pending → claimed). False — его уже взяли.

    ⚠️ Отдельное состояние `claimed` — не «running»: между «взяли» и «нитка
    поднята» программа проверяет «одна область — одна нитка». Круг ждёт
    **не** `claimed`, а `running`/`done`/`failed` — иначе он счёл бы нитку
    поднятой там, где программа её отказалась поднимать.
    """
    if not _lock_acquire():
        return False
    try:
        items = load()
        changed = False
        for item in items:
            if str(item.get("id") or "") != str(task_id or ""):
                continue
            if _status_of(item) != STATUS_PENDING:
                return False
            item["status"] = STATUS_CLAIMED
            item["updated_at"] = int(time.time())
            changed = True
            break
        if not changed:
            return False
        return save(items)
    finally:
        _lock_release()


def reap_claimed(timeout_s: float = CLAIM_TIMEOUT_S,
                 now: float | None = None) -> list[str]:
    """Задания, взятые, но без нитки, — в `failed`: место освобождается.

    Промт КАРМАНА #1189. Живой случай 04.12: программа взяла задание, нитку не
    подняла (вкладка не открылась), и задание осталось `claimed` **навсегда** ⇒
    круг считал промт «в работе» и больше его не брал, а место в круге было занято.

    ⚠️ Трогаем **только** `claimed`. У задания с живой ниткой статус `running` —
    его не трогаем (промт #1189: «задание, у которого нитка есть и работает,
    `claimed`/`running` трогать нельзя»).

    Возвращает id снятых заданий (пусто — снимать нечего).
    """
    moment = time.time() if now is None else float(now)
    if not _lock_acquire():
        return []
    try:
        items = load()
        out: list[str] = []
        changed = False
        for item in items:
            if _status_of(item) != STATUS_CLAIMED:
                continue
            since = float(item.get("updated_at") or item.get("created_at") or 0)
            if not since or (moment - since) < float(timeout_s):
                continue
            item["status"] = STATUS_FAILED
            item["error"] = ("нитка не поднялась за %d минут — задание снято"
                             % int(float(timeout_s) // 60))
            item["updated_at"] = int(moment)
            changed = True
            out.append(str(item.get("id") or ""))
        if changed:
            save(_prune(items))
        return out
    finally:
        _lock_release()
