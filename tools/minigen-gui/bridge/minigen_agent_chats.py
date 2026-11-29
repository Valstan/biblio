"""Агентские чаты «МиниГена»: агенты, запущенные **внутри** окна.

Заказ владельца (28.11): «пусть при запуске агента создаётся окно в
МиниГене, вкладка с названием агента и внутри чат с агентом; десктоп
Минимакса запускать не надо; чат можно открыть и закрыть во время работы
агента — на его работу это никак не влияет, а переписка сохраняется».

Что здесь и почему:

- **реестр чатов** — файл `%LOCALAPPDATA%\\minigen-gui\\agent-chats.json`:
  кто запущен в «МиниГене», его область (где его вход), его репозиторий
  (где он работает) и когда запущен;
- **один агент — одна сессия**: у агента один ключ чата (`agent:<слаг>`) ⇒
  одна переписка и одна сессия. Параллельная работа — **ещё один агент**
  (заказ владельца: «нельзя в одном агенте несколько сессий открывать»);
- **закрытый чат — не мёртвый агент**: закрытие вкладки ничего не
  останавливает; вопрос агента («подтвердите действие») лежит на диске и
  виден в списке агентов, пока чат закрыт;
- **вне репозитория** (D-038): в файле — слаг, название, область и путь
  рабочего места агента; секретов здесь нет, но пути машины наружу не
  выходят (в окно отдаётся только то, что нужно).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

#: Стор программы на машине (настройки, история чата, родословная).
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
#: Файл реестра агентских чатов.
CHATS_FILE = LOCAL / "agent-chats.json"
#: Префикс ключа чата агента.
PREFIX = "agent:"


def key_of(slug: str) -> str:
    """Ключ чата агента по его слагу."""
    return "%s%s" % (PREFIX, str(slug or "").strip())


def slug_of(key: str) -> str:
    """Слаг агента по ключу его чата."""
    text = str(key or "").strip()
    return text[len(PREFIX):] if text.startswith(PREFIX) else text


def path() -> Path:
    """Где лежит реестр (путь наружу можно: секретов нет)."""
    return CHATS_FILE


def load() -> list[dict[str, Any]]:
    """Реестр: список запущенных агентских чатов."""
    try:
        data = json.loads(CHATS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("chats") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        if not key:
            continue
        out.append(item)
    return out


def save(items: list[dict[str, Any]]) -> bool:
    """Записать реестр (атомарно)."""
    payload = {"version": 1, "updated_at": int(time.time() * 1000),
               "chats": list(items or [])}
    tmp = CHATS_FILE.with_suffix(".tmp")
    try:
        CHATS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(str(tmp), str(CHATS_FILE))
        return True
    except OSError:
        try:
            if tmp.is_file():
                tmp.unlink()
        except OSError:
            pass
        return False


def get(key: str) -> dict[str, Any] | None:
    """Запись реестра по ключу чата (нет — None)."""
    for item in load():
        if str(item.get("key") or "") == str(key or ""):
            return item
    return None


def add(slug: str, title: str = "", area: str = "", repo: str = "") -> dict[str, Any]:
    """Завести (или обновить) чат агента.

    ⚠️ **Один агент — одна сессия**: повторный запуск того же агента не
    заводит второго чата — обновляется существующий (и переписка та же).
    """
    key = key_of(slug)
    items = load()
    entry = next((item for item in items
                  if str(item.get("key") or "") == key), None)
    if entry is None:
        entry = {"key": key, "slug": str(slug or "").strip(),
                 "started_at": int(time.time() * 1000)}
        items.append(entry)
    if title:
        entry["title"] = str(title)
    if area:
        entry["area"] = str(area)
    if repo:
        entry["repo"] = str(repo)
    entry["seen_at"] = int(time.time() * 1000)
    save(items)
    return entry


def remove(key: str) -> bool:
    """Убрать чат агента из реестра (агент остановлен)."""
    items = load()
    rest = [item for item in items if str(item.get("key") or "") != str(key or "")]
    if len(rest) == len(items):
        return False
    return save(rest)
