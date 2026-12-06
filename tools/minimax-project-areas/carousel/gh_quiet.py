"""Тихое обращение к GitHub: без окон терминала и без потока запросов.

⚠️ **Живой случай 05.12**: полосы смены спрашивали GitHub **на каждой
проверке** промта (`gh api repos/.../pulls`), причём вызов шёл **без**
`CREATE_NO_WINDOW`. Полоса запущена **без окна** (смотритель поднимает её
через `CREATE_NO_WINDOW`), а `gh` — консольная программа ⇒ Windows создавал
для каждого запроса **новое окно терминала** (владелец: «много окон
терминала открывается с gh»). Второе: список PR меняется редко, а полоса
брала его по разу на каждый промт ⇒ поток запросов в GitHub без нужды.

Здесь — **одно место** для обоих:

- `pulls(repo, state, limit)` — список PR с кэшем;
- `find_pr(...)` — поиск PR по пометке промта (общий для полос);
- `status(folder)` — «грязное» рабочее дерево, тоже без окна.

⚠️ **Кэш лежит на диске, а не в памяти.** Полоса работает **по проходу**:
смотритель поднимает её, она делает один проход и выходит ⇒ кэш в памяти
процесса умирал вместе с ним, и список PR брался заново **каждый проход**
(замерено на живой машине: два вызова `gh` за две минуты — по одному на
репозиторий).

Модуль **мягкий**: если его нет рядом — вызывающий код работает как раньше
(как и с остальными модулями карусели).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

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

#: Пометка промта в теле PR — та же, что ищут полосы.
NEEDLE_RE = re.compile(r"промт\s+кармана\s*#\s*(\d+)", re.IGNORECASE)

#: Где лежит кэш на диске (машинный каталог программы).
CACHE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui" / "cache"

#: Кэш в памяти — быстрый путь внутри одного процесса.
_cache: dict[str, tuple[float, list]] = {}


def _no_window() -> int:
    """Флаг «без окна консоли» (Windows). В других ОС — 0."""
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _cache_file(key: str) -> Path:
    """Файл кэша для ключа (имя безопасно для файловой системы)."""
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", key)
    return CACHE_DIR / ("gh-pr-%s.json" % safe)


def _slim(prs: list, want_latest: bool) -> list:
    """Только то, что нужно полосам: номер, «слит ли», номера промтов.

    ⚠️ Тело PR целиком в кэш не кладём: нужен лишь факт «в теле есть пометка
    промта #N» ⇒ храним **номера промтов**. Файл кэша остаётся маленьким.
    """
    out: list[dict] = []
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        body = ((pr.get("body") or "") + " " + (pr.get("title") or ""))
        prompts = sorted({int(m) for m in NEEDLE_RE.findall(body)})
        if not prompts and not want_latest:
            continue
        out.append({
            "number": int(pr.get("number") or 0),
            "merged_at": pr.get("merged_at") or "",
            "prompts": prompts,
        })
    return out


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


def _disk_read(key: str) -> list | None:
    """Список PR из файла кэша (если он свежий)."""
    path = _cache_file(key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    at = float(data.get("at") or 0)
    if time.time() - at >= TTL:
        return None
    prs = data.get("prs")
    return prs if isinstance(prs, list) else None


def _disk_write(key: str, prs: list) -> None:
    """Записать список PR в кэш (атомарно: временный файл ⇒ замена)."""
    path = _cache_file(key)
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp-%d" % os.getpid())
        tmp.write_text(json.dumps({"at": time.time(), "prs": prs},
                                  ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        pass


def pulls(repo: str, state: str = "closed", limit: int = 100,
          sort: str = "updated", direction: str = "desc") -> list:
    """Список PR репозитория — из кэша, если его брали недавно.

    Кэш **на диске**: полоса живёт одним проходом, кэш в памяти умирал бы
    вместе с ней (живой случай 05.12).
    """
    if not repo:
        return []
    key = "%s|%s|%d|%s|%s" % (repo, state, limit, sort, direction)
    hit = _cache.get(key)
    now = time.time()
    if hit is not None and now - hit[0] < TTL:
        return hit[1]
    disk = _disk_read(key)
    if disk is not None:
        _cache[key] = (now, disk)
        return disk
    raw = _fetch(repo, state, limit, sort, direction)
    prs = _slim(raw, want_latest=(sort == "created"))
    _cache[key] = (now, prs)
    _disk_write(key, prs)
    return prs


def find_pr(repo: str, prompt_id: int, state: str = "closed",
            min_number: int = 0, require_merged: bool = False) -> int:
    """Номер PR, где в теле или заголовке есть «промт кармана #<id>»."""
    if not repo:
        return 0
    for pr in pulls(repo, state):
        if require_merged and not pr.get("merged_at"):
            continue
        number = int(pr.get("number") or 0)
        if number <= min_number:
            continue
        if int(prompt_id) in (pr.get("prompts") or []):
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
