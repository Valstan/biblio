"""Свои критические ошибки «МиниГена» — то, что чинить.

Заказ владельца (промт КАРМАНА #185, 28.11): программа должна ловить **свои**
критические ошибки. После рефакторинга (08.12.2026) они не уходят задачей
встроенной нейросети (её вырезали), а **показываются владельцу** во вкладке
«Журнал» → «Свои ошибки программы». Это и есть критерий ядра «разбор ошибок».

**Что здесь и почему так**

- **отпечаток ошибки** (`fingerprint`) — не дословный текст, а его нормализованная
  тень: регистр, пробелы и **меняющиеся числа** («попытка 3», «через 42 с»)
  сглаживаются. Иначе одна и та же ошибка в двадцати вариантах прошла бы как
  двадцать разных, и владелец увидел бы двадцать одинаковых строк;
- **порог «критической» ошибки** (промт #185, п. 6): сбои сети, отказ вендора и
  чужие машины остаются обычными отчётами и в список **не** попадают — там
  только вид `crash`;
- **где лежат ошибки** — «ящик отчётов» ядра
  (`%LOCALAPPDATA%\\minigen-gui\\reports.jsonl`), а не отдельный файл модуля:
  отчёт пишет ядро (`core.report_crash`), и второй источник правды разошёлся бы
  с ним.

⚠️ Словарь видов и источников — **один на программу**: он живёт в ядре
(`minigen_core.KIND_CRASH`), а здесь продублирован для моста.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

#: Словарь видов и источников — тот же, что в ядре (`minigen_core`).
KIND_CRASH = "crash"
SOURCE_PROGRAM = "minigen"
SOURCE_AGENT = "agent"

#: Предел длины текста ошибки в списке: большой стектрейс съедает экран.
TEXT_LIMIT = 1200


def report_crash(core: Any, text: str, area: str = "",
                 source: str = SOURCE_PROGRAM) -> None:
    """Отчёт о сбое программы — в «ящик отчётов» (через ядро).

    ⚠️ Ядро на машине может быть **старше** программы (раскатка ещё не
    прошла) — тогда `report_crash` в нём ещё нет, и отчёт пишется обычным
    `report` с видом `crash`. Отчёт — дополнительный канал: его поломка не
    должна ломать саму работу.
    """
    try:
        writer = getattr(core, "report_crash", None)
        if callable(writer):
            writer(text, area=area, source=source)
            return
        core.report("error", KIND_CRASH, text, area=area)
    except Exception:  # noqa: BLE001
        pass


def source_of(record: Any) -> str:
    """Источник сообщения: сбой программы или вывод сессии агента."""
    if not isinstance(record, dict):
        return SOURCE_PROGRAM
    return str(record.get("source") or "") or SOURCE_PROGRAM


def is_crash(record: Any) -> bool:
    """Отчёт — критический сбой программы (вид `crash` и уровень `error`)?"""
    if not isinstance(record, dict):
        return False
    return (str(record.get("kind") or "") == KIND_CRASH
            and str(record.get("level") or "") == "error")


def fingerprint(record: Any) -> str:
    """Отпечаток ошибки: тот же дефект — тот же отпечаток.

    ⚠️ Нормализация: регистр и пробелы сглаживаются, **числа заменяются на
    «#»** — иначе «нет ответа, попытка 3» и «нет ответа, попытка 4»
    считались бы разными ошибками, и владелец увидел бы двадцать одинаковых
    строк вместо одной.
    """
    if not isinstance(record, dict):
        record = {"text": str(record or "")}
    text = str(record.get("text") or "")
    norm = re.sub(r"\d+", "#", text.lower())
    norm = re.sub(r"\s+", " ", norm).strip()[:400]
    raw = "|".join([str(record.get("kind") or ""),
                    source_of(record),
                    str(record.get("area") or ""),
                    norm])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def view(core: Any, limit: int = 50) -> list[dict[str, Any]]:
    """Свои критические ошибки программы — из «ящика отчётов» ядра.

    Возвращает список словарей: `text`, `at`, `kind`, `source`, `fingerprint`.
    """
    try:
        records = core.reports(limit=limit * 4, level="error")
    except Exception:  # noqa: BLE001 — ящик отчётов не главное
        return []
    out: list[dict[str, Any]] = []
    for record in records or []:
        if not is_crash(record):
            continue
        item = dict(record) if isinstance(record, dict) else {}
        item["text"] = str(item.get("text") or "")[:TEXT_LIMIT]
        item["fingerprint"] = fingerprint(item)
        item["source"] = source_of(item)
        out.append(item)
        if len(out) >= limit:
            break
    return out
