"""Корзины промтов разделов — что в них лежит и что пришло нового.

Заказ владельца (02.12.2026): «я ничего этого не вижу и не в курсе, что это
работает» — после того, как критические события клиентов «Матрицы РМЗ» пошли
в корзину промтов раздела и полосы взяли их в работу. Значит: программа должна
**видеть корзины разделов машины** и **говорить владельцу**, когда в корзине
что-то появилось.

Что здесь:

- `sections_of_machine(areas)` — разделы, которые есть на машине (по полю
  `karman` у областей): «Матрица РМЗ», «biblio» и прочие. **Не только разделы
  круга флота**: «Матрица РМЗ» в круге не значит (живой случай 02.12: корзина
  раздела «Матрица РМЗ» жила и наполнялась, а программа её вообще не читала —
  владелец не видел ничего);
- `watch(...)` — читает корзины и отмечает **новые** записи (по номеру) в
  файле состояния: отпечаток записи — её номер, а не текст (текст у разных
  проектов один и тот же);
- `render_alerts(...)` — текст для журнала программы и для отчёта.

⚠️ Канал может быть недоступен (нет токена раздела, сеть отвалилась) — это
**не** сбой программы: проход говорит словами, что раздел не прочитан, и идёт
дальше по остальным.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

#: Где лежит состояние наблюдения за корзинами.
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
STATE_FILE = LOCAL / "baskets-watch.json"

#: Признак автозаписи сервера проекта («Критическое событие: …»). Такая запись —
#: не диктовка владельца: её взял в работу кто-то из полос.
CRITICAL_MARK = "критическое событие"

#: Сколько номеров держим на раздел (свежие — важнее старых).
SEEN_LIMIT = 100

#: Сколько последних записей раздела отдаём в окно.
SHOW_LIMIT = 12


def state_path(path: Path | None = None) -> Path:
    """Файл состояния наблюдения за корзинами."""
    return Path(path) if path is not None else STATE_FILE


def load_state(path: Path | None = None) -> dict[str, Any]:
    """Состояние: битый или отсутствующий файл — пустое состояние, не ошибка."""
    try:
        data = json.loads(state_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(data: dict[str, Any], path: Path | None = None) -> None:
    """Записать состояние (атомарно)."""
    target = state_path(path)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(str(tmp), str(target))
    except OSError:
        pass


def is_critical(title: Any) -> bool:
    """Запись — автозапись сервера проекта («Критическое событие: …»)."""
    return CRITICAL_MARK in str(title or "").strip().lower()


def sections_of_machine(areas: Any) -> list[str]:
    """Разделы промтов, которые есть на машине (по полю `karman` у областей).

    ⚠️ Именно **машины**, а не круга: раздел «Матрица РМЗ» есть у трёх областей
    RMZ, а в круге флота его нет — и корзина с критическими событиями была
    «невидимой» именно поэтому.
    """
    out: list[str] = []
    for area in areas or []:
        item = area or {}
        name = str(item.get("karman") or "").strip()
        if name and name not in out:
            out.append(name)
    return sorted(out)


def read_baskets(read_basket: Callable[[list[str]], dict[str, Any]],
                 sections: list[str]) -> dict[str, Any]:
    """Прочитать корзины разделов: `{раздел: {entries, error}}`."""
    out: dict[str, Any] = {}
    try:
        raw = read_basket(list(sections or [])) or {}
    except Exception as exc:  # noqa: BLE001 — канал не должен ронять проход
        return {name: {"entries": [], "error": str(exc)} for name in sections or []}
    for name in sections or []:
        item = raw.get(name) or {}
        entries = []
        for prompt in item.get("prompts") or []:
            if not isinstance(prompt, dict):
                continue
            try:
                pid = int(prompt.get("id") or 0)
            except (TypeError, ValueError):
                continue
            if not pid:
                continue
            entries.append({"id": pid,
                            "title": str(prompt.get("title") or ""),
                            "created_at": str(prompt.get("created_at") or "")})
        entries.sort(key=lambda row: int(row["id"]), reverse=True)
        out[name] = {"entries": entries[:SHOW_LIMIT],
                     "error": str(item.get("error") or "")}
    return out


def watch(read_basket: Callable[[list[str]], dict[str, Any]],
          sections: list[str], path: Path | None = None) -> dict[str, Any]:
    """Проход по корзинам: что в них лежит и что **нового**.

    «Новое» — запись, номер которой программа ещё не объявляла владельцу.
    Объявленные номера помнятся в файле состояния ⇒ повторов в журнале нет.
    """
    baskets = read_baskets(read_basket, sections)
    data = load_state(path)
    state = data.get("sections") or {}
    out: list[dict[str, Any]] = []
    fresh: list[dict[str, Any]] = []
    for name in sections or []:
        item = baskets.get(name) or {}
        entries = list(item.get("entries") or [])
        rec = dict(state.get(name) or {})
        seen = [int(value) for value in (rec.get("seen") or []) if str(value).isdigit()]
        seen_set = set(seen)
        new_rows = []
        for row in entries:
            pid = int(row.get("id") or 0)
            is_new = bool(pid) and pid not in seen_set
            # ⚠️ Метки — **на самих записях**: окно показывает их, а не только
            # новые (иначе вкладка «Корзины» была бы пустой после прохода).
            row["new"] = is_new
            row["critical"] = is_critical(row.get("title"))
            if is_new:
                new_rows.append(dict(row))
        new_rows.sort(key=lambda row: int(row["id"]))
        for row in new_rows:
            seen.append(int(row["id"]))
        seen = sorted(set(seen))[-SEEN_LIMIT:]
        rec["seen"] = seen
        state[name] = rec
        out.append({"section": name,
                    "entries": entries,
                    "error": str(item.get("error") or ""),
                    "new_count": len(new_rows)})
        for row in new_rows:
            fresh.append({"section": name, **row})
    data["sections"] = state
    data["at"] = int(time.time())
    save_state(data, path)
    return {"sections": out, "new": fresh, "new_total": len(fresh)}


def render_alerts(fresh: list[dict[str, Any]]) -> str:
    """Текст объявления: что пришло в корзину и откуда.

    ⚠️ Это **не** диктовка владельца: запись пришла от сервера проекта, её
    взяла в работу полоса. Владелец должен видеть это без подсказки.
    """
    if not fresh:
        return ""
    lines = []
    for row in fresh:
        if row.get("critical"):
            lines.append("В корзину раздела «%s» пришло критическое событие #%s: %s"
                         % (row.get("section") or "—", row.get("id") or "—",
                            str(row.get("title") or "").strip() or "без названия"))
        else:
            lines.append("В корзину раздела «%s» пришла запись #%s: %s"
                         % (row.get("section") or "—", row.get("id") or "—",
                            str(row.get("title") or "").strip() or "без названия"))
    return "\n".join(lines)
