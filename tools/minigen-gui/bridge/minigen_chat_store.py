"""История чата «Управляющего» на диске машины (промт #129, заказ 25.11).

Заказ владельца: «Чат «Управляющий» должен помнить историю, не терять её при
смене вкладки и перезапуске окна».

**Что здесь и почему так**

- история лежит **на машине**, в `%LOCALAPPDATA%\\minigen-gui\\chat-history.json` —
  **вне репозитория** (D-038): в переписке могут быть имена хостов, пути и
  ответы инструментов, в репозиторий такое не выкладывается;
- формат — список реплик `{role, text, calls, at}`: `role` (`user` /
  `assistant` / `system`), `text` (текст реплики), `calls` (вызовы
  инструментов — подробности, которые окно показывает по требованию) и `at`
  (время, мс);
- **предел**: 200 реплик или 1 МБ — что наступит первым. Старые реплики
  уходят первыми; без предела файл рос бы без остановки;
- запись **атомарная**: сначала временный файл, потом замена — оборванная
  запись не портит историю;
- **отчёты сторожей сюда не попадают** (см. `minigen_bridge.py`): сводка
  отчётов — это подсказка на один ход, а не реплика в переписке.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

#: Стор программы на машине (настройки, родословная, пул генов).
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
#: Файл видимой истории чата.
HISTORY_FILE = LOCAL / "chat-history.json"
#: Предел числа реплик в файле.
MAX_MESSAGES = 200
#: Предел размера файла (байт).
MAX_BYTES = 1024 * 1024
#: Роли, которые могут быть в истории.
ROLES = ("user", "assistant", "system")


def _now() -> int:
    return int(time.time() * 1000)


def path(key: str = "") -> Path:
    """Где лежит история (путь — наружу можно: секретов в файле нет).

    ⚠️ **Свой файл на чат** (заказ владельца 28.11: «чаты с агентами
    организуй в МиниГене»): у каждого агента своя переписка — её можно
    закрыть и открыть позже, и работа агента от этого не страдает. Чат
    «Управляющего» (ключ пустой) живёт в старом файле — как было.
    """
    if not key:
        return HISTORY_FILE
    return HISTORY_FILE.parent / ("chat-history-%s.json" % _file_key(key))


def _file_key(key: str) -> str:
    """Ключ чата → безопасное имя файла (только буквы, цифры, «-», «_»)."""
    raw = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in str(key or ""))
    return raw.strip("-") or "chat"


def _clean(message: Any) -> dict[str, Any] | None:
    """Привести реплику к виду файла; пустое — выбросить."""
    if not isinstance(message, dict):
        return None
    role = str(message.get("role") or "")
    if role not in ROLES:
        return None
    text = str(message.get("text") or "").strip()
    calls = message.get("calls")
    clean_calls = []
    if isinstance(calls, list):
        for call in calls:
            if not isinstance(call, dict):
                continue
            clean_calls.append({"tool": str(call.get("tool") or ""),
                                "args": call.get("args") or {},
                                "result": call.get("result"),
                                "approved": bool(call.get("approved"))})
    # Вложения оператора (промт #90): имя, вид и размер — чтобы в переписке
    # было видно, что приложено.
    attachments = message.get("attachments")
    clean_attachments = []
    if isinstance(attachments, list):
        for item in attachments:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            clean_attachments.append({"name": name,
                                      "kind": str(item.get("kind") or ""),
                                      "size": int(item.get("size") or 0),
                                      "ok": bool(item.get("ok", True)),
                                      "path": str(item.get("path") or "")})
    if not text and not clean_calls and not clean_attachments:
        return None            # пустая реплика — не место в истории
    out: dict[str, Any] = {"role": role, "text": text}
    if clean_calls:
        out["calls"] = clean_calls
    if clean_attachments:
        out["attachments"] = clean_attachments
    # ⚠️ Итог хода (`done` / `limit` / `stopped` / …) — **пометка в истории**:
    # по ней окно видит, что ход уперся в лимит шагов и работа **не
    # закончена** (живой случай 04.12: ответ заканчивался «достигнут лимит
    # шагов», а нитка выглядела сделанной).
    status = str(message.get("status") or "").strip()
    if status:
        out["status"] = status
    at = message.get("at")
    out["at"] = int(at) if isinstance(at, (int, float)) else _now()
    return out


def load(key: str = "") -> list[dict[str, Any]]:
    """История с диска (пустая — если файла нет или он битый)."""
    target = path(key)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("messages") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        clean = _clean(item)
        if clean is not None:
            out.append(clean)
    return out


def save(messages: list[dict[str, Any]], key: str = "") -> bool:
    """Записать историю (атомарно, с пределами). Успех — True."""
    target = path(key)
    clean: list[dict[str, Any]] = []
    for message in messages or []:
        item = _clean(message)
        if item is not None:
            clean.append(item)
    clean = clean[-MAX_MESSAGES:]
    payload = {"version": 1, "updated_at": _now(), "messages": clean}
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    # предел по размеру: отрезаем самые старые реплики, пока файл не влез
    while len(text.encode("utf-8")) > MAX_BYTES and len(clean) > 1:
        clean = clean[1:]
        payload = {"version": 1, "updated_at": _now(), "messages": clean}
        text = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp = target.with_suffix(".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        os.replace(str(tmp), str(target))
        return True
    except OSError:
        try:
            if tmp.is_file():
                tmp.unlink()
        except OSError:
            pass
        return False


def append(message: dict[str, Any], key: str = "") -> list[dict[str, Any]]:
    """Дописать реплику в историю и вернуть её целиком."""
    clean = _clean(message)
    if clean is None:
        return load(key)
    items = load(key)
    items.append(clean)
    save(items, key)
    return items


def clear(key: str = "") -> bool:
    """Стереть историю (файл и его содержимое)."""
    target = path(key)
    try:
        if target.is_file():
            target.unlink()
    except OSError:
        return False
    return True


def agent_history(messages: list[dict[str, Any]],
                  limit: int = 40) -> list[dict[str, Any]]:
    """Видимая история → память агента (в формате сообщений модели).

    ⚠️ Восстанавливается **текст** реплик: подробности вызовов в память
    модели не возвращаются — она узнаёт состояние программы через свои
    инструменты, а не через чужой JSON (знания программы так и требуют).

    ⚠️ Приложенные файлы (промт #90) в памяти отмечаются словами: модель
    должна помнить, какие файлы оператор ей прислал.
    """
    out: list[dict[str, Any]] = []
    for message in messages or []:
        role = str(message.get("role") or "")
        text = str(message.get("text") or "").strip()
        attachments = message.get("attachments") or []
        if not text and not attachments:
            continue
        if role == "user":
            names = [str(item.get("name") or "") for item in attachments
                     if isinstance(item, dict) and item.get("name")]
            if names:
                text = ("%s\n[оператор приложил: %s]" % (text, ", ".join(names))
                        if text else "[оператор приложил: %s]" % ", ".join(names))
            out.append({"role": "user", "content": text})
        elif role == "assistant":
            if not text:
                continue
            out.append({"role": "assistant", "content": text})
    return out[-limit:]
