"""Вопросы владельца: файл на диске и ответ кнопкой (вкладка «Вопросы»).

Смысл (заказ владельца): владелец открывает панель, видит открытые вопросы и
отвечает **кнопкой** — без чата с агентом. Поэтому здесь нет ни нейросети,
ни сети: только чтение файла и честная запись ответа в него.

Где лежат вопросы:

- `C:\\Users\\valstan\\bin\\owner-questions.json` (путь перекрывается
  переменной окружения `OWNER_QUESTIONS_FILE`);
- формат: `{"version": 1, "questions": [{"id", "title", "text", "options",
  "state", "answer", "answered_at"}]}`.

Что модуль делает:

- `questions_list()` — отдаёт вопросы как есть; если файла нет или он битый —
  **честный пустой список** и причина в `note` (не исключение и не выдуманные
  вопросы);
- `questions_answer(id, answer)` — записывает ответ: ответ обязан быть **ровно
  одним** из вариантов вопроса, иначе — отказ с понятной причиной; при
  успехе `state` → `answered`, `answer` → выбранный текст, `answered_at` →
  московское время ISO.

⚠️ **Запись атомарна** (tmp + `os.replace`): сбой посреди записи не оставляет
файл битым — владелец не потеряет список вопросов.

⚠️ **Повторный ответ перезаписывает** прежний, а не плодит дубли: вопрос —
один, ответ один, история ответов не ведётся.

⚠️ **Никаких выдумок.** Чего в файле нет — того на экране нет: пустой файл —
пустая страница, а не «придуманные» вопросы.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

#: Файл вопросов на машине владельца (перекрывается `OWNER_QUESTIONS_FILE`).
DEFAULT_QUESTIONS_FILE = Path.home() / "bin" / "owner-questions.json"

#: Имя переменной окружения с путём к файлу вопросов.
ENV_QUESTIONS_FILE = "OWNER_QUESTIONS_FILE"

#: Состояния вопроса (словами — значения стабильны, их читает окно).
STATE_OPEN = "open"
STATE_ANSWERED = "answered"


def questions_path() -> Path:
    """Путь к файлу вопросов (`OWNER_QUESTIONS_FILE` перекрывает)."""
    env = (os.environ.get(ENV_QUESTIONS_FILE) or "").strip()
    return Path(env) if env else DEFAULT_QUESTIONS_FILE


def _now_iso() -> str:
    """Метка времени по Москве — ISO.

    ⚠️ Время программы везде московское (UTC+3, без перехода на летнее) —
    берём общий модуль времени, а если он недоступен — тот же сдвиг
    собственными силами.
    """
    try:
        import minigen_time as mtime

        return mtime.now().isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001 — модуль времени не подключился
        msk = timezone(timedelta(hours=3), "MSK")
        return datetime.now(msk).isoformat(timespec="seconds")


def _clean(item: Any) -> dict[str, Any]:
    """Вопрос — в виде, который читает окно (поля всегда есть)."""
    data = item if isinstance(item, dict) else {}
    options = [str(value) for value in (data.get("options") or [])
               if isinstance(value, str)]
    state = str(data.get("state") or "").strip() or STATE_OPEN
    return {
        "id": str(data.get("id") or ""),
        "title": str(data.get("title") or ""),
        "text": str(data.get("text") or ""),
        "options": options,
        "state": state,
        "answer": str(data.get("answer") or ""),
        "answered_at": str(data.get("answered_at") or ""),
    }


def _load(path: Path) -> tuple[dict[str, Any] | None, str]:
    """Прочитать файл вопросов: (данные, причина отказа).

    ⚠️ Отсутствующий или битый файл — это **причина словами**, а не
    исключение: окно должно показать пустую страницу с пояснением, а не
    упасть.
    """
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return None, "файла вопросов нет (%s)" % path
    except OSError as exc:
        return None, "файл вопросов не прочитан (%s)" % exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        return None, "файл вопросов битый (%s)" % exc
    if not isinstance(data, dict):
        return None, "файл вопросов — не объект (%s)" % path
    return data, ""


def _write(path: Path, data: dict[str, Any]) -> str:
    """Записать файл атомарно (tmp + `os.replace`): пусто — записали.

    ⚠️ Атомарность — чтобы сбой посреди записи не оставил файл битым:
    читатель (окно) либо видит прежний файл, либо новый.
    """
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        if path.parent and not path.parent.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError as exc:
        try:
            if tmp.is_file():
                tmp.unlink()
        except OSError:
            pass
        return "файл вопросов не записан (%s)" % exc
    return ""


def questions_list() -> dict[str, Any]:
    """Вопросы владельца: все (открытые и решённые).

    Возвращает `{"questions": [...]}`; если файл не прочитан — пустой список и
    причина в `note`. Выдуманных вопросов не бывает: в файле их нет — значит,
    и на экране их нет.
    """
    path = questions_path()
    data, reason = _load(path)
    if data is None:
        return {"questions": [], "note": reason}
    items = data.get("questions")
    questions = [_clean(item) for item in (items or [])
                 if isinstance(item, dict)]
    out: dict[str, Any] = {"questions": questions}
    if reason:
        out["note"] = reason
    return out


def questions_answer(question_id: str, answer: str) -> dict[str, Any]:
    """Записать ответ владельца на вопрос.

    Возвращает `{"ok": bool, "question": {...}, "error": str}`.

    ⚠️ Ответ обязан быть **ровно одним** из вариантов вопроса: иначе —
    отказ с понятной причиной (записать чужой вариант нельзя).
    ⚠️ Повторный ответ **перезаписывает** прежний, а не плодит дубли.
    """
    path = questions_path()
    data, reason = _load(path)
    if data is None:
        return {"ok": False, "question": {}, "error": reason}

    wanted = str(question_id or "").strip()
    if not wanted:
        return {"ok": False, "question": {}, "error": "не указан вопрос"}

    items = data.get("questions")
    target: dict[str, Any] | None = None
    for item in (items or []):
        if isinstance(item, dict) and str(item.get("id") or "") == wanted:
            target = item
            break
    if target is None:
        return {"ok": False, "question": {},
                "error": "вопрос не найден: %s" % wanted}

    options = [str(value) for value in (target.get("options") or [])
               if isinstance(value, str)]
    chosen = str(answer or "").strip()
    if not chosen:
        return {"ok": False, "question": _clean(target),
                "error": "ответ не выбран"}
    matched = ""
    for option in options:
        if option.strip() == chosen:
            matched = option
            break
    if not matched:
        return {"ok": False, "question": _clean(target),
                "error": "ответ «%s» — не один из вариантов вопроса" % chosen}

    stamp = _now_iso()
    target["state"] = STATE_ANSWERED
    target["answer"] = matched
    target["answered_at"] = stamp
    problem = _write(path, data)
    if problem:
        return {"ok": False, "question": _clean(target), "error": problem}
    return {"ok": True, "question": _clean(target), "error": ""}
