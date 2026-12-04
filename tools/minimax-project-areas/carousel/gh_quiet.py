"""Тихое обращение к GitHub: без окон терминала и без потока запросов.

⚠️ **Живой случай 05.12**: полосы смены спрашивали GitHub **на каждой
проверке** промта (`gh api repos/.../pulls`), причём вызов шёл **без**
`CREATE_NO_WINDOW`. Полоса запущена **без окна** (смотритель поднимает её
через `CREATE_NO_WINDOW`), а `gh` — консольная программа ⇒ Windows создавал
для каждого запроса **новое окно терминала** (владелец: «много окон
терминала открывается с gh»). Второе: список PR меняется редко, а полоса
брала его по разу на каждый промт ⇒ поток запросов в GitHub без нужды.

Здесь — **одно место** для обоих:

- `pulls(repo, state, limit)` — список PR с кэшем на `TTL` секунд;
- `find_pr(...)` — поиск PR по пометке промта (общий для полос);
- `status(folder)` — «грязное» рабочее дерево, тоже без окна.

Модуль **мягкий**: если его нет рядом — вызывающий код работает как раньше
(как и с остальными модулями карусели).
"""

from __future__ import annotations

import json
import os
import subprocess
import time

#: Сколько секунд список PR считается свежим.
#:
#: ⚠️ Живой случай 05.12 (заказ владельца): полоса брала список PR из
#: GitHub на каждый промт ⇒ поток запросов и окна терминала. Список слитых
#: PR меняется редко ⇒ держим его **полчаса**.
#:
#: ⚠️ Что теряется: только что слитый PR будет замечен не сразу, а через
#: TTL (по умолчанию 30 минут). На выполнение промта это не влияет: первым
#: делом проверяется **архив в КАРМАНЕ** (он локальный), GitHub — запасной
#: признак выполнения.
#:
#: Переопределяется переменной окружения `MINIGEN_GH_CACHE_TTL` (секунды) —
#: чтобы полчаса поменять можно было без новой сборки программы.
try:
    TTL = max(60, int(os.environ.get("MINIGEN_GH_CACHE_TTL", "1800")))
except (TypeError, ValueError):
    TTL = 1800

#: Кэш: ключ ⇒ (когда взяли, список).
_cache: dict[str, tuple[float, list]] = {}


def _no_window() -> int:
    """Флаг «без окна консоли» (Windows). В других ОС — 0."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _fetch(repo: str, state: str, limit: int,
           sort: str = "updated", direction: str = "desc") -> list:
    """Список PR из GitHub — **без окна терминала**."""
    url = ("repos/%s/pulls?state=%s&per_page=%d&sort=%s&direction=%s"
           % (repo, state, limit, sort, direction))
    try:
        proc = subprocess.run(
            ["gh", "api", url],
            capture_output=True, encoding="utf-8", errors="replace",
            timeout=90, creationflags=_no_window())
    except Exception:  # noqa: BLE001 — GitHub недоступен ⇒ пусто
        return []
    if proc.returncode != 0:
        return []
    try:
        data = json.loads(proc.stdout or "[]")
    except ValueError:
        return []
    return data if isinstance(data, list) else []


def pulls(repo: str, state: str = "closed", limit: int = 100,
          sort: str = "updated", direction: str = "desc") -> list:
    """Список PR репозитория — из кэша, если его брали недавно.

    ⚠️ Кэш живёт в процессе полосы: полоса перезапускается ⇒ кэш пуст ⇒
    первый вопрос идёт в GitHub, дальше — из кэша (десять минут).
    """
    if not repo:
        return []
    key = "%s|%s|%d|%s|%s" % (repo, state, limit, sort, direction)
    hit = _cache.get(key)
    now = time.time()
    if hit is not None and now - hit[0] < TTL:
        return hit[1]
    prs = _fetch(repo, state, limit, sort, direction)
    _cache[key] = (now, prs)
    return prs


def find_pr(repo: str, prompt_id: int, state: str = "closed",
            min_number: int = 0, require_merged: bool = False) -> int:
    """Номер PR, где в теле или заголовке есть «промт кармана #<id>»."""
    if not repo:
        return 0
    needle = ("промт кармана #%d" % prompt_id)
    for pr in pulls(repo, state):
        if require_merged and not pr.get("merged_at"):
            continue
        number = int(pr.get("number") or 0)
        if number <= min_number:
            continue
        body = ((pr.get("body") or "") + " " + (pr.get("title") or "")).lower()
        if needle in body:
            return number
    return 0


def latest_pr_number(repo: str) -> int:
    """Максимальный номер PR репозитория (новые — первыми)."""
    prs = pulls(repo, "all", 1, sort="created", direction="desc")
    if not prs:
        return 0
    try:
        return int(prs[0].get("number") or 0)
    except (AttributeError, IndexError, TypeError, ValueError):
        return 0


def status(folder: str) -> list:
    """Незакоммиченные изменения в рабочей папке — **без окна терминала**."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(folder), "status", "--porcelain"],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60, creationflags=_no_window())
    except Exception:  # noqa: BLE001
        return []
    if proc.returncode != 0:
        return []
    return [line for line in (proc.stdout or "").splitlines() if line.strip()]
