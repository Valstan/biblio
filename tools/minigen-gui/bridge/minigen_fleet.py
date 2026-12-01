"""Флот на этой машине: живые агенты, круг проектов и свободные места.

Заказ владельца (30.11.2026): «где мне смотреть сколько и какие агенты
запущены и работают? гдето бы в интерфейсе каком то, например в МиниГене
показывать». Отвечает вкладка «Флот» окна «МиниГена».

Модуль **только читает**: ни одной записи на диск и ни одного сетевого
вызова. Правила счёта — те же, что у круга флота
(`tools/minimax-project-areas/carousel/fleet_slots.py` и
`tools/minimax-project-areas/minigen_core.py`), иначе окно показывало бы
одни числа, а флот считал бы другие.

Почему потолок **общий на машину** (D-266, D-267):

- место на агента выдаётся всем каруселям машины (полосы «Матрицы РМЗ»,
  Сарафан, МиниГен, сам флот) и самому Управляющему ⇒ «сколько мест занято»
  — вопрос ко всей машине, а не к одному проекту;
- потолок задаёт владелец и меняет его решением: значение берётся из
  `slots.json`, а если там его нет — из реестра круга, и только потом
  дефолт 6.

Почему «живая сессия» = «рантайм занят» (D-249 ⑤):

- `minigen_core.live_sessions` считает живой сессию, у которой идёт ход
  (`accepted` без завершения) **или** состояние `started`;
- просто неархивная сессия с законченным ходом живой **не** считается:
  иначе простой на минутах замораживал бы проект навсегда;
- считаются **все** области машины, а не только проекты круга: агент «Матрицы
  РМЗ» тоже занимает место.

Состав круга берётся из **реестра** (`fleet.json` в репозитории Мозга) —
это единственный источник (§16.4): свой список проектов здесь заводить
нельзя. Реестра нет — круг пуст, остальное (живые агенты, места) работает.

Ядро (`core`) приходит снаружи: его загружает мост (`state.load_daemons`),
а в тестах подставляется подделка. Поэтому здесь нет ни сети, ни файлов:
модуль — чистый сборщик фактов.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

#: Каталог рантайма флота: слоты, состояние воркеров, pid-файлы.
DEFAULT_FLEET_DIR = Path.home() / "bin" / "fleet"

#: Реестр круга — **канон** в репозитории Мозга (единственный источник состава
#: круга, §16.4). Путь перекрывается переменной окружения
#: `MINIGEN_FLEET_REGISTRY`; дальше — типовые места на этой машине.
REGISTRY_CANDIDATES = (
    Path.home() / "REPO" / "brain_matrica" / ".claude" / "fleet" / "fleet.json",
    Path(r"D:\valstan\REPO\brain_matrica\.claude\fleet\fleet.json"),
)

#: Потолок живых агентов на машине (D-266, D-267). Меняет его владелец.
CAP_DEFAULT = 6

#: Сколько живёт заявка на слот (как в `fleet_slots`): сессия не поднялась —
#: место вернулось.
CLAIM_TTL_SEC = 900

# ── состояния проекта круга (словами; значения стабильны — их читает окно)

#: Воркер жив и держит заявку на слот — проект работает.
STATE_WORKING = "работает"
#: ⚠️ Воркер на месте, но **живой сессии в области нет**: сессия закрыта (и
#: обычно уже архивирована). Писать тут «работает» нельзя — так владелец и
#: увидел враньё (30.11): воркер жив, а работа давно кончилась.
STATE_IDLE_WORKER = "воркер жив, сессия закрыта"
#: Воркер жив, но места на машине нет — проект ждёт.
STATE_WAITING = "ждёт"
#: Активного воркера нет — проект готов взять работу, когда дойдёт черёд.
STATE_READY = "готов"
#: Место за проектом забронировано (бронь в очереди круга).
STATE_RESERVED = "место забронировано"
#: Место взято, а воркер ещё не поднялся (управляющий его ставит).
STATE_STARTING = "начинает"
#: Воркер был, но процесса нет — агент упал, круг его поднимет заново.
STATE_DEAD = "воркер упал"


def fleet_dir() -> Path:
    """Каталог рантайма флота (`MINIGEN_FLEET_DIR` перекрывает)."""
    env = (os.environ.get("MINIGEN_FLEET_DIR") or "").strip()
    return Path(env) if env else DEFAULT_FLEET_DIR


def registry_path() -> Path:
    """Путь к реестру круга (`MINIGEN_FLEET_REGISTRY` перекрывает).

    Без перекрытия идут типовые места: сначала репозиторий Мозга рядом с
    машиной, потом канонический путь. Первый **существующий** и есть ответ.
    """
    env = (os.environ.get("MINIGEN_FLEET_REGISTRY") or "").strip()
    if env:
        return Path(env)
    for candidate in REGISTRY_CANDIDATES:
        if candidate.is_file():
            return candidate
    return REGISTRY_CANDIDATES[0]


def read_json(path: Path, notes: list[str] | None = None, label: str = "") -> dict:
    """Прочитать JSON-файл рантайма.

    Битый или отсутствующий файл **не роняет** команду: возвращаются
    значения по умолчанию, а в `notes` — человеческое пояснение, что именно
    не прочиталось.
    """
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        _note(notes, "%s: файла нет (%s) — взяты значения по умолчанию"
              % (label or path.name, path))
        return {}
    except OSError as exc:
        _note(notes, "%s: не прочитан (%s) — взяты значения по умолчанию"
              % (label or path.name, exc))
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        _note(notes, "%s: битый JSON (%s) — взяты значения по умолчанию"
              % (label or path.name, path))
        return {}
    if not isinstance(data, dict):
        _note(notes, "%s: ожидался объект (%s) — взяты значения по умолчанию"
              % (label or path.name, path))
        return {}
    return data


def _note(notes: list[str] | None, text: str) -> None:
    """Дописать пояснение в список (заметки не повторяются)."""
    if notes is None:
        return
    if text not in notes:
        notes.append(text)


def pid_alive(pid: int) -> bool:
    """Жив ли процесс.

    ⚠️ `os.kill(pid, 0)` на Windows **завершает** процесс — поэтому здесь
    только `ctypes`: `OpenProcess` + `GetExitCodeProcess`, а признак живого
    процесса — 259 (STILL_ACTIVE). На POSIX — обычный `os.kill(pid, 0)`.
    """
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not ctypes.windll.kernel32.GetExitCodeProcess(
                        handle, ctypes.byref(code)):
                    return False
                return code.value == 259        # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 — «не знаю» ⇒ считаем мёртвым
            return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def live_sessions(core: Any) -> list[dict]:
    """Живые сессии машины — ровно по правилу `minigen_core.live_sessions`.

    Для каждой области из `core.areas()` берём `core.live_sessions(area)`.
    Область, которая не читается, **пропускается**: чужой сбой не должен
    ронять всю вкладку.
    """
    out: list[dict] = []
    if core is None:
        return out
    try:
        areas = core.areas() or []
    except Exception:  # noqa: BLE001 — область не прочиталась
        return out
    for area in areas:
        area = area or {}
        try:
            sessions = core.live_sessions(area) or []
        except Exception:  # noqa: BLE001 — область не прочиталась
            continue
        slug = str(area.get("slug") or "")
        for session in sessions:
            session = session or {}
            # ⚠️ Промт КАРМАНА #477: у нитки видно **рабочее дерево и ветку** —
            # две нитки одного репозитория в разных деревьях не конфликтуют.
            worktree = str(session.get("workspace_dir") or "")
            out.append({
                "area": slug,
                "title": str(session.get("title") or ""),
                "session_id": str(session.get("session_id") or ""),
                "status": str(session.get("status") or ""),
                "since": _session_since(session),
                "kind": str(session.get("kind") or ""),
                "worktree": worktree,
                "branch": branch_of(worktree),
            })
    return out


def _session_since(session: dict) -> float:
    """С какого времени сессия (секунды). 0 — времени нет."""
    try:
        ms = float(session.get("updated_at_ms") or 0)
    except (TypeError, ValueError):
        return 0.0
    return ms / 1000.0 if ms > 0 else 0.0


def branch_of(folder: str | os.PathLike[str] | None) -> str:
    """Ветка рабочего дерева — **по файлу `.git/HEAD`**, без запуска git.

    ⚠️ Промт КАРМАНА #477: в списке ниток видно «рабочее дерево и ветку», чтобы
    две нитки одного репозитория в разных деревьях не выглядели конфликтом.
    Читать `.git/HEAD` — дёшево и безопасно; запускать git на каждый проект
    моста нельзя (это сотни миллисекунд на ветку).

    ⚠️ `.git` в worktree — **файл** («gitdir: …»), а не папка: ветку читаем
    из указателя. Ветки нет (отделённый HEAD) — короткий коммит.
    """
    path = str(folder or "").strip()
    if not path:
        return ""
    root = Path(path)
    dotgit = root / ".git"
    head = dotgit / "HEAD"
    try:
        if dotgit.is_file():
            # worktree: «gitdir: C:/repo/.git/worktrees/<имя>»
            raw = dotgit.read_text(encoding="utf-8", errors="ignore")
            for line in raw.splitlines():
                if line.lower().startswith("gitdir:"):
                    head = Path(line.split(":", 1)[1].strip()) / "HEAD"
                    break
        text = head.read_text(encoding="utf-8", errors="ignore").strip()
    except OSError:
        return ""
    if not text:
        return ""
    if text.startswith("ref:"):
        return text.split("refs/heads/", 1)[-1].strip() or text.split("/", 2)[-1]
    return text[:8]


def claims(slots: dict, now: float | None = None) -> dict:
    """Живые заявки на слот: `{раздел: заявка}`.

    Просроченная заявка (сессия так и не поднялась) — мёртвая: место
    вернулось. Срок жизни — как у круга (`fleet_slots.CLAIM_TTL_SEC`).
    """
    now = time.time() if now is None else now
    out: dict[str, dict] = {}
    for section, record in (slots.get("claims") or {}).items():
        if not isinstance(record, dict):
            continue
        try:
            ts = float(record.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if not ts or (now - ts) > CLAIM_TTL_SEC:
            continue
        out[str(section)] = record
    return out


def workers(state: dict) -> list[dict]:
    """Воркеры проектов: кто поднят, жив ли процесс и с какого времени."""
    out: list[dict] = []
    for section, record in (state.get("workers") or {}).items():
        if not isinstance(record, dict):
            continue
        try:
            pid = int(record.get("pid") or 0)
        except (TypeError, ValueError):
            pid = 0
        try:
            since = float(record.get("since") or 0)
        except (TypeError, ValueError):
            since = 0.0
        out.append({"section": str(section), "pid": pid,
                    "alive": pid_alive(pid), "since": since})
    return out


def cap_of(slots: dict, registry: dict) -> int:
    """Потолок живых агентов на машине.

    Порядок: `slots.json` (его пишет круг) → реестр круга → дефолт 6.
    """
    for source in (slots, registry):
        try:
            value = int(source.get("cap") or 0)
        except (TypeError, ValueError):
            continue
        if value > 0:
            return value
    return CAP_DEFAULT


def free_places(limit: int, live: list[dict], claim_map: dict,
                live_areas: set[str]) -> int:
    """Сколько мест свободно — **по правилу круга** (`fleet_slots`).

    Место занимает и живая сессия, и заявка, у которой сессия ещё не
    появилась (иначе между «взял место» и «поднялась сессия» место считалось
    бы дважды). Заявка в очередь (резерв) место **тоже** занимает: иначе
    проект, за которым бронь, не дождался бы очереди никогда.
    """
    total = len(live)
    for record in claim_map.values():
        area = str(record.get("area") or "")
        if area not in live_areas:
            total += 1
    return max(0, int(limit) - total)


def project_state(section: str, area: str, worker: dict | None, claim: dict | None,
                  live_areas: set[str]) -> tuple[str, int]:
    """Состояние проекта круга (словами) и pid его воркера.

    Значения стабильны — их читает окно:

    - «работает» — **в области идёт живая сессия** (живой ход);
    - «воркер жив, сессия закрыта» — воркер на месте и держит заявку на
      слот, но живой сессии в области нет: работа кончилась (сессия
      закрыта и архивирована);
    - «ждёт» — воркер жив, а заявки на слот нет;
    - «место забронировано» — бронь круга в очереди;
    - «начинает» — место взято, а воркер ещё не поднялся;
    - «воркер упал» — воркер был, но процесса нет;
    - «готов» — активного воркера нет: проект ждёт своей очереди.

    ⚠️ **Живой случай 30.11: состояние было неправдивым.** Прежде «работает»
    значило «воркер жив **или** есть живая сессия»: воркер жив, а его сессия
    давно закрыта и архивирована — таблица писала «работает», и владелец
    видел неправду. Теперь «работает» — это **только** живая сессия в
    области; воркер без живой сессии говорит «воркер жив, сессия закрыта».
    """
    alive = bool(worker and worker.get("alive"))
    pid = int((worker or {}).get("pid") or 0)
    if area and area in live_areas:
        return STATE_WORKING, pid
    if alive:
        if claim is not None:
            if claim.get("reserved"):
                return STATE_RESERVED, pid
            return STATE_IDLE_WORKER, pid
        return STATE_WAITING, pid
    if claim is not None and not claim.get("reserved"):
        return STATE_STARTING, pid      # место взято, воркер ещё не поднялся
    if worker is not None:
        return STATE_DEAD, pid
    return STATE_READY, 0


def circle(registry: dict, worker_list: list[dict], claim_map: dict,
           live_areas: set[str], basket: dict | None = None,
           verdicts: dict | None = None) -> list[dict]:
    """Круг флота: состав (из реестра) и состояние каждого проекта.

    Порядок — по приоритету владельца: проекты с приоритетом идут первыми
    (меньший приоритет — раньше), остальные — в порядке реестра. Это тот же
    порядок, что у круга (`fleet_registry.circle_order`), только без корзины
    КАРМАНА: она читается по сети, а окно сеть не дёргает.

    `basket` — живые промты разделов (`{раздел: {prompts, error}}`), `verdicts`
    — вердикт сторожа по последней сессии области (`{область: вердикт}`).
    """
    workers_by_section = {item["section"]: item for item in worker_list}
    projects = [p for p in (registry.get("projects") or []) if isinstance(p, dict)]
    ordered = sorted(enumerate(projects), key=lambda pair: _circle_key(pair[1],
                                                                     pair[0]))
    out: list[dict] = []
    for _, project in ordered:
        section = str(project.get("section") or "")
        if not section:
            continue
        worker = workers_by_section.get(section)
        claim = claim_map.get(section)
        area = str(project.get("area") or section)
        state, pid = project_state(section, area, worker, claim, live_areas)
        item: dict[str, Any] = {
            "section": section,
            "area": area,
            "priority": _priority(project),
            "repo": str(project.get("repo") or ""),
            "base_branch": str(project.get("base_branch") or ""),
            # ⚠️ Промт КАРМАНА #477: рабочая папка проекта — по ней видно,
            # где работает нитка (две нитки одного репозитория в разных
            # деревьях не мешают друг другу).
            "clone": str(project.get("clone") or ""),
            "auto_merge": bool(project.get("auto_merge")),
            "state": state,
            "worker_pid": pid,
            "note": str(project.get("note") or ""),
            # Вердикт сторожа по последней сессии области — **словами
            # сторожа** («готова», «управляющий», …). Нет вердикта — пусто:
            # выдумывать классификацию нельзя (окно покажет «—»).
            "session_verdict": str((verdicts or {}).get(area) or ""),
        }
        prompts, titles = _prompts_of(basket, section)
        if prompts is not None:
            item["prompts"] = prompts
            item["prompts_titles"] = titles
        out.append(item)
    return out


def _circle_key(project: dict, index: int) -> tuple:
    """Ключ порядка круга: приоритет, потом порядок реестра."""
    return (0 if _priority(project) else 1, _priority(project), index)


def _priority(project: dict) -> int:
    """Приоритет проекта (его задаёт владелец в реестре). 0 — нет."""
    try:
        return int(project.get("priority") or 0)
    except (TypeError, ValueError):
        return 0


def _prompts_of(basket: dict | None, section: str) -> tuple[list[int] | None,
                                                             list[str] | None]:
    """Номера и заголовки живых промтов раздела из корзины КАРМАНА.

    Корзина читается **по сети**, поэтому без неё полей `prompts` у проекта
    просто нет: выдумывать номера промтов нельзя.
    """
    if basket is None:
        return None, None
    data = basket.get(section) or {}
    prompts = data.get("prompts") if isinstance(data, dict) else None
    if not isinstance(prompts, list):
        return [], []
    ids: list[int] = []
    titles: list[str] = []
    for prompt in prompts:
        if not isinstance(prompt, dict):
            continue
        try:
            pid = int(prompt.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if not pid:
            continue
        ids.append(pid)
        titles.append(str(prompt.get("title") or ""))
    return ids, titles


def current_turn(circle_items: list[dict]) -> str:
    """Текущий ход круга: на ком он сейчас.

    Ход — это проект, который **работает** (место взято, агент пошёл). Если
    работающих нет, ходом считается проект с бронью — он следующий в
    очереди. Порядок — как в круге: по приоритету владельца.
    """
    for item in circle_items:
        if item.get("state") == STATE_WORKING:
            return str(item.get("section") or "")
    for item in circle_items:
        if item.get("state") == STATE_RESERVED:
            return str(item.get("section") or "")
    return ""


def _pid_from_file(path: Path) -> int:
    """Pid из файла (0 — файла нет или он битый)."""
    try:
        return int(path.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError, TypeError):
        return 0


def process_view(path: Path) -> dict:
    """Управляющий или смотритель: pid и жив ли процесс."""
    pid = _pid_from_file(path)
    return {"pid": pid, "alive": pid_alive(pid)}


def sections_of(registry: dict) -> list[str]:
    """Разделы круга из реестра (без повторов)."""
    out: list[str] = []
    for project in (registry.get("projects") or []):
        if not isinstance(project, dict):
            continue
        section = str(project.get("section") or "").strip()
        if section and section not in out:
            out.append(section)
    return out


def areas_of(registry: dict) -> list[str]:
    """Области круга из реестра (без повторов)."""
    out: list[str] = []
    for project in (registry.get("projects") or []):
        if not isinstance(project, dict):
            continue
        area = str(project.get("area") or project.get("section") or "").strip()
        if area and area not in out:
            out.append(area)
    return out


def snapshot(core: Any = None, basket: dict | None = None,
             verdicts: dict | None = None, registry: dict | None = None,
             ready: int | None = None) -> dict:
    """Снимок флота для окна «МиниГен».

    Все значения JSON-совместимы: ни `Path`, ни `datetime`. Отсутствующий или
    битый файл не роняет команду — в `notes` объясняется, что не прочиталось.

    `basket` — живые промты разделов (корзина КАРМАНА), `verdicts` — вердикты
    сторожа по последним сессиям областей, `ready` — сколько PR круга готовы
    к мержу (None ⇒ очередь ещё не считали — и в сводке её не будет).
    """
    notes: list[str] = []
    home = fleet_dir()
    slots = read_json(home / "slots.json", notes, "Слоты флота")
    state = read_json(home / "fleet-state.json", notes, "Состояние флота")
    if registry is None:
        registry = read_json(registry_path(), notes, "Реестр круга")

    live = live_sessions(core)
    live_areas = {item["area"] for item in live}
    claim_map = claims(slots)
    worker_list = workers(state)
    limit = cap_of(slots, registry)
    free = free_places(limit, live, claim_map, live_areas)

    if not registry.get("projects"):
        _note(notes, "Реестр круга пуст — состав круга не показан")
    if live and len(live) > limit:
        _note(notes, "Живых сессий %d при потолке %d — мест нет"
              % (len(live), limit))
    if not live:
        _note(notes, "Живых сессий на машине нет")
    for section, data in (basket or {}).items():
        error = str((data or {}).get("error") or "") if isinstance(data, dict) else ""
        if error:
            _note(notes, "Раздел %s: %s" % (section, error))

    manager = process_view(home / "manager.pid")
    watcher = process_view(home / "watcher.pid")
    if not manager["alive"]:
        _note(notes, "Управляющий флотом не жив")
    if not watcher["alive"]:
        _note(notes, "Смотритель флота не жив")

    circle_items = circle(registry, worker_list, claim_map, live_areas, basket,
                          verdicts)
    out = {
        "cap": limit,
        "live": len(live),
        "free": free,
        "sessions": live,
        "circle": circle_items,
        "workers": worker_list,
        "manager": manager,
        "watcher": watcher,
        "notes": notes,
        "turn": current_turn(circle_items),
    }
    if ready is not None:
        out["ready_to_merge"] = int(ready)
    return out
