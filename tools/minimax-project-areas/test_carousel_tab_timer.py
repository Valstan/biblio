# -*- coding: utf-8 -*-
"""Приёмка: таймер «сессия не появилась» не трогает живую нитку вкладкой.

Промт КАРМАНА #508. Живой случай (01.12.2026, вечер, 18:00–20:00 МСК): нитка
вкладкой в «МиниГене» работала — агент отвечал, история переписки вкладки
росла, — а через 420 с карусель объявляла её брошенной, **возвращала промт в
очередь и поднимала нитку заново**: то же самое задание приходило агенту
второй раз. За вечер 01.12.2026 один и тот же промт GONBA был поднят 5 раз,
memory — 8, trener — 4. Никакой PR при этом не появлялся: круг считал, что
нитка не работала. Побочный вред — второй писатель в одном дереве (ADR-0011).

Механика дефекта: `reap_stale_pending()` судил полосу по наличию **сессии в
базе области** (`lane_has_session_for`). У нитки вкладкой сессии в базе области
нет и быть не может (ход агента идёт в окне программы) ⇒ таймер всегда считал
живую нитку брошенной. Источник правды о нитке вкладкой — **статус задания в
очереди программы** (`agent-tasks.json`).

Что проверяем (пункты «Что сделать» промта):

- **(а)** нитка вкладкой жива дольше таймаута подтверждения ⇒ промт остаётся
  в работе, в очередь не возвращается;
- **(б)** нитка вкладкой завершилась ⇒ промт зачтён по слитому PR (или
  возвращён в очередь **один раз**, с причиной в журнале), полоса свободна;
- **(в)** нитка вкладкой упала ⇒ промт возвращается в очередь **один раз**,
  полоса свободна;
- **(г)** обычный режим без окна не сломан: сессия появилась в базе области ⇒
  подтверждение по-старому; залипший промт (нитки вкладкой нет, сессии в базе
  области нет) по-прежнему снимается — правка 28.11 не сломана.

⚠️ Проверка идёт по **настоящему коду каркаса** (`matrica-night-carousel.py` из
репозитория); внешние источники правды (очередь программы, `gh`, КАРМАН)
подменены. Живая машина не должна узнать про пробу ⇒ журнал и состояние — во
временном каталоге.

⚠️ Отдельно проверяется, что приёмка **падает на непочиненном коде**: две
«временные правки» возвращают дефект (таймер судит нитку вкладкой; нитка
вкладкой не зачитывает промт — как на живой машине 01.12).

Запуск: python tools/minimax-project-areas/test_carousel_tab_timer.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
CAROUSEL = HERE / "carousel" / "matrica-night-carousel.py"

#: Промт из живого случая 01.12.2026 (область GONBA, полоса 1).
PROMPT_ID = 486
#: Момент «сейчас» в проверке (фиксированный ⇒ проверка детерминирована).
NOW = 1796148000.0
#: Сколько секунд прошло с момента, когда полоса отдала промт.
PENDING_AGE = 900

# ─────────────────────────────── временные правки («сломанная» копия кода)

#: Правка каркаса, которая чинит таймер: нитку вкладкой таймер не судит.
FIXED_REAPER = (
    '        # ⚠️ Нитка вкладкой: таймер «сессия не появилась» её не судит — живость\n'
    '        #    нитки определяется статусом задания в очереди программы.\n'
    '        tab = ls.get("tab") or {}\n'
    '        if tab:\n'
    '            _reap_tab_lane(lane, ls, tab, pending, now)\n'
    '            continue\n')

#: Возврат дефекта: таймер судит нитку вкладкой по сессии в базе области.
BROKEN_REAPER = (
    '        # (дефект промта #508: нитку вкладкой таймер не смотрит)\n')

#: Правка каркаса, которая зачитывает промт по завершившейся нитке вкладкой.
FIXED_TAB_FINISH = '    finish_prompt(lane, ls, int(ls.get("pending") or 0), now, st)\n'

#: Возврат дефекта (как на живой машине 01.12): нитка вкладкой промт не зачитывает.
BROKEN_TAB_FINISH = (
    '    pass   # (дефект промта #508: нитка вкладкой промт не зачитывала)\n')


class _FakeLaunch:
    """Очередь программы: задание нитки-вкладкой и его статус."""

    def __init__(self, status: str = "running", error: str = "") -> None:
        self.status = status
        self.error = error
        self.unregistered: list[str] = []

    def status_of(self, task_id: str) -> str:
        return self.status

    def task_of(self, task_id: str) -> dict:
        return {"id": task_id, "status": self.status, "error": self.error}

    def unregister(self, area: str) -> None:
        self.unregistered.append(area)


def load_carousel(tmp: pathlib.Path, broken: str = ""):
    """Каркас карусели — из репозитория (источник истины), с временным каталогом.

    `broken` — «временная правка»: что вернуть в прежний вид, чтобы проверить,
    что приёмка **падает** без этой защиты.
    """
    source = CAROUSEL.read_text(encoding="utf-8-sig")
    original = source
    if broken in ("reaper", "all"):
        source = source.replace(FIXED_REAPER, BROKEN_REAPER)
    if broken == "all":
        source = source.replace(FIXED_TAB_FINISH, BROKEN_TAB_FINISH)
    if broken and source == original:
        raise SystemExit("временная правка «%s» не применилась — код поменялся, "
                         "приёмку надо поправить" % broken)
    if broken:
        # Сломанная копия лежит во временном каталоге ⇒ путь к каталогу
        # инструментов репозитория указываем явно (иначе каркас не найдёт
        # сторожа рядом с собой).
        source = source.replace(
            "REPO_TOOLS = Path(__file__).resolve().parent.parent",
            "REPO_TOOLS = Path(%r)" % str(HERE))
    path = CAROUSEL
    if broken:
        path = pathlib.Path(tempfile.gettempdir()) / ("carousel-tab-timer-broken-%s.py" % broken)
        path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(
        "carousel_tab_timer%s" % (("_" + broken) if broken else ""), str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.LOCAL = tmp
    mod.LOG = tmp / "carousel.log"
    mod.STATE = tmp / "carousel-state.json"
    return mod


def prepare(car, tmp: pathlib.Path, *, status: str, error: str = "",
            prompt_id: int = PROMPT_ID, with_tab: bool = True):
    """Полоса с ниткой вкладкой + подменённые источники правды."""
    lane = {"n": 1, "slug": "gonba", "title": "GONBA",
            "folder": str(tmp), "queue": []}
    car.LANES = [lane]
    ls: dict = {"n": 1, "slug": "gonba", "title": "GONBA",
                "queue": [], "done": [], "failed": [], "tries": {},
                "pending": prompt_id, "pending_since": NOW - PENDING_AGE,
                "not_before": 0, "cur": None, "dead_turn": ""}
    if with_tab:
        ls["tab"] = {"task_id": "t-1", "key": "agent:fleet-gonba",
                     "tab_key": "agent:gonba", "since": NOW - PENDING_AGE,
                     "mode": "tab"}
    st = {"lanes": {"gonba": ls}, "reserve": [],
          "inflight": {str(prompt_id): "gonba"}}
    car.fleet_launch = _FakeLaunch(status=status, error=error)
    # «слитый PR» — источник правды о выполнении (подменён).
    car.verify_prompt = lambda pid, min_number=0, rework=False: (
        bool(car.__dict__.get("_pr_merged")), "слитый PR")
    car.prompt_archived = lambda pid: False
    car.merged_pr_for = lambda pid, min_number=0: 0
    car.lane_has_session_for = lambda lane_, pid: False
    car.save_state = lambda state: None
    car.core.refresh_env = lambda: {}
    return lane, ls, st


def journal(car) -> str:
    """Журнал каркаса (из временного каталога)."""
    if not car.LOG.exists():
        return ""
    return car.LOG.read_text(encoding="utf-8")


# ─────────────────────────────────────────────────────────── (а) живая нитка

def check_a_live_tab_keeps_the_prompt(car, tmp: pathlib.Path) -> tuple:
    """Нитка вкладкой жива дольше таймаута ⇒ промт остаётся в работе."""
    lane, ls, st = prepare(car, tmp, status="running")
    car.reap_stale_pending(st, NOW)
    problems = []
    if int(ls.get("pending") or 0) != PROMPT_ID:
        problems.append("таймер снял «в работе»: pending=%s" % ls.get("pending"))
    if ls.get("queue"):
        problems.append("промт вернулся в очередь: %s" % ls.get("queue"))
    if not (st.get("inflight") or {}).get(str(PROMPT_ID)):
        problems.append("промт выпал из «в работе»: %s" % st.get("inflight"))
    # разбор полосы: нитка идёт ⇒ полоса занята
    state = car.handle_lane(lane, ls, {"status": "ok", "sessions": []}, NOW)
    if state != "busy":
        problems.append("полоса не занята, а свободна: %s" % state)
    if int(ls.get("pending") or 0) != PROMPT_ID:
        problems.append("разбор полосы снял «в работе»")
    text = journal(car)
    if "таймер полосу не трогает" not in text:
        problems.append("в журнале нет честной записи, что таймер не тронул полосу")
    return (not problems), "; ".join(problems)


# ───────────────────────────────────────────── (б) завершившаяся нитка вкладкой

def check_b_finished_tab_counts_the_prompt(car, tmp: pathlib.Path) -> tuple:
    """Нитка вкладкой отработала ⇒ промт зачтён по слитому PR, полоса свободна."""
    lane, ls, st = prepare(car, tmp, status="done")
    car.__dict__["_pr_merged"] = True
    state = car.handle_lane(lane, ls, {"status": "ok", "sessions": []}, NOW)
    problems = []
    if state != "free":
        problems.append("полоса не освободилась: %s" % state)
    if int(ls.get("pending") or 0) != 0:
        problems.append("промт остался «в работе»: %s" % ls.get("pending"))
    if PROMPT_ID not in [int(x) for x in (ls.get("done") or [])]:
        problems.append("промт не зачтён по слитому PR: %s" % (ls.get("done") or []))
    if ls.get("queue"):
        problems.append("зачтённый промт попал в очередь: %s" % ls.get("queue"))
    text = journal(car)
    if "нитка вкладкой отработала" not in text:
        problems.append("в журнале нет «нитка вкладкой отработала»")
    return (not problems), "; ".join(problems)


def check_b2_finished_tab_returns_the_prompt_once(car, tmp: pathlib.Path) -> tuple:
    """Нитка вкладкой отработала, но PR не слит ⇒ промт возвращается ОДИН раз."""
    lane, ls, st = prepare(car, tmp, status="done")
    car.__dict__["_pr_merged"] = False
    state = car.handle_lane(lane, ls, {"status": "ok", "sessions": []}, NOW)
    problems = []
    if state != "free":
        problems.append("полоса не освободилась: %s" % state)
    if int(ls.get("pending") or 0) != 0:
        problems.append("промт остался «в работе»: %s" % ls.get("pending"))
    queue = [int(x) for x in (ls.get("queue") or [])]
    if queue.count(PROMPT_ID) != 1:
        problems.append("промт в очереди не один раз: %s" % queue)
    text = journal(car)
    if "не выполнен" not in text or "возвращаю в очередь" not in text:
        problems.append("в журнале нет честной причины возврата: %s" % text[-200:])
    return (not problems), "; ".join(problems)


# ───────────────────────────────────────────────── (в) нитка вкладкой упала

def check_c_failed_tab_returns_the_prompt_once(car, tmp: pathlib.Path) -> tuple:
    """Нитка вкладкой упала ⇒ промт возвращается в очередь ОДИН раз."""
    lane, ls, st = prepare(car, tmp, status="failed",
                           error="сеть/вендор недоступен")
    car.__dict__["_pr_merged"] = False
    state = car.handle_lane(lane, ls, {"status": "ok", "sessions": []}, NOW)
    problems = []
    if state != "free":
        problems.append("полоса не освободилась: %s" % state)
    if int(ls.get("pending") or 0) != 0:
        problems.append("промт остался «в работе»: %s" % ls.get("pending"))
    queue = [int(x) for x in (ls.get("queue") or [])]
    if queue.count(PROMPT_ID) != 1:
        problems.append("промт в очереди не один раз: %s" % queue)
    text = journal(car)
    if "нитка вкладкой упала" not in text:
        problems.append("в журнале нет «нитка вкладкой упала»")
    if "сеть/вендор недоступен" not in text:
        problems.append("в журнале нет причины падения")
    return (not problems), "; ".join(problems)


# ─────────────────────────────────────────── (г) обычный режим (без окна)

def check_d_headless_mode_is_not_broken(car, tmp: pathlib.Path) -> tuple:
    """Режим без окна: подтверждение по-старому (сессия в базе области)."""
    problems = []

    # 1) сессия появилась в базе области ⇒ промт остаётся в работе (по-старому)
    lane, ls, st = prepare(car, tmp, status="running", with_tab=False)
    car.lane_has_session_for = lambda lane_, pid: True
    car.reap_stale_pending(st, NOW)
    if int(ls.get("pending") or 0) != PROMPT_ID:
        problems.append("живая сессия в базе области: промт снят «в работе»")
    if ls.get("queue"):
        problems.append("живая сессия в базе области: промт вернулся в очередь")

    # 2) сессии нет и нитки вкладкой нет ⇒ залипший промт снимается (правка
    #    28.11 не сломана: полоса не должна встать навсегда)
    lane, ls, st = prepare(car, tmp, status="running", with_tab=False)
    car.lane_has_session_for = lambda lane_, pid: False
    car.reap_stale_pending(st, NOW)
    if int(ls.get("pending") or 0) != 0:
        problems.append("залипший промт без сессии остался «в работе»: %s"
                        % ls.get("pending"))
    if [int(x) for x in (ls.get("queue") or [])] != [PROMPT_ID]:
        problems.append("залипший промт без сессии не вернулся в очередь: %s"
                        % (ls.get("queue") or []))

    # 3) своя сессия полосы (cur) ⇒ таймер полосу не трогает (по-старому)
    lane, ls, st = prepare(car, tmp, status="running", with_tab=False)
    ls["cur"] = {"sid": "mvs_1", "prompt_id": PROMPT_ID, "phase": "run",
                 "since": NOW - PENDING_AGE, "turn_at_close": ""}
    car.reap_stale_pending(st, NOW)
    if int(ls.get("pending") or 0) != PROMPT_ID:
        problems.append("своя сессия полосы: промт снят «в работе»")

    return (not problems), "; ".join(problems)


CHECKS = [
    ("(а) живая нитка вкладкой: промт остаётся в работе", check_a_live_tab_keeps_the_prompt),
    ("(б) нитка вкладкой отработала: промт зачтён по слитому PR",
     check_b_finished_tab_counts_the_prompt),
    ("(б) нитка вкладкой отработала без PR: промт возвращён один раз",
     check_b2_finished_tab_returns_the_prompt_once),
    ("(в) нитка вкладкой упала: промт возвращён один раз",
     check_c_failed_tab_returns_the_prompt_once),
    ("(г) обычный режим без окна не сломан",
     check_d_headless_mode_is_not_broken),
]


def run_checks(car, tmp: pathlib.Path) -> list:
    """Прогон всех проверок на одной копии каркаса."""
    results = []
    for title, check in CHECKS:
        ok, why = check(car, tmp)
        results.append((title, ok, why))
    return results


# ───────────────────────────────────────────────────────────── живая проверка

class _ReadOnlyLaunch:
    """Очередь программы — **только на чтение** (живая машина не узнает про пробу)."""

    def __init__(self, mod) -> None:
        self._mod = mod

    def status_of(self, task_id: str) -> str:
        return self._mod.status_of(task_id)

    def task_of(self, task_id: str) -> dict:
        return self._mod.task_of(task_id)

    def unregister(self, area: str) -> None:
        return None      # живой реестр агентов не трогаем


def _live_paths() -> tuple:
    """Машинные пути: состояния полос круга, очередь программы, каталог круга."""
    local_app = os.environ.get("LOCALAPPDATA") or str(pathlib.Path.home())
    local = pathlib.Path(local_app) / "mcode-web"
    queue = pathlib.Path(local_app) / "minigen-gui" / "agent-tasks.json"
    fleet = pathlib.Path(os.environ.get("FLEET_HOME", r"C:\Users\valstan\bin\fleet"))
    return local, queue, fleet


def _live_tasks(queue: pathlib.Path) -> dict:
    """Живая очередь программы: id задания → задание."""
    try:
        data = json.loads(queue.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    items = data.get("tasks") if isinstance(data, dict) else data
    return {str(i.get("id")): i for i in (items or []) if isinstance(i, dict)}


def _load_module_by_path(name: str, path: pathlib.Path):
    """Модуль по пути (имя файла ≠ имя модуля)."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _lane_of_state(state: dict) -> tuple:
    """Единственная полоса состояния круга: (слаг, состояние полосы)."""
    lanes = state.get("lanes") or {}
    for slug, ls in lanes.items():
        return slug, ls
    return "", {}


def _journal_facts(local: pathlib.Path) -> list:
    """Что живой журнал говорит про сегодня: сколько раз поднимали нитку вкладкой
    и сколько раз таймер возвращал промт в очередь."""
    facts = []
    for path in sorted(local.glob("fleet-carousel-*.log")):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        today = time.strftime("%Y-%m-%d")
        raised = sum(1 for l in lines
                     if l.startswith(today) and "нитка поднята вкладкой" in l)
        reaped = sum(1 for l in lines
                     if l.startswith(today) and "сессия не появилась за 420 с" in l)
        if raised or reaped:
            facts.append((path.stem.replace("fleet-carousel-", ""), raised, reaped))
    return facts


def _latest_task_by_area(tasks: dict) -> dict:
    """Живая очередь: последнее задание нитки вкладкой по каждой области."""
    latest: dict = {}
    for task in tasks.values():
        area = str(task.get("area") or "")
        if not area or str(task.get("mode") or "") != "tab":
            continue
        key = int(task.get("updated_at") or task.get("created_at") or 0)
        if area not in latest or key > latest[area][0]:
            latest[area] = (key, task)
    return {area: item[1] for area, item in latest.items()}


def _prompt_id_of_task(task: dict) -> int:
    """Номер промта из заголовка задания («GONBA — промт #486»)."""
    text = str(task.get("title") or "") + " " + str(task.get("text") or "")[:400]
    for chunk in text.replace("#", " #").split():
        if chunk.startswith("#") and chunk[1:].isdigit():
            return int(chunk[1:])
    return 0


def live_check() -> int:
    """Живая проверка на машине: реальные состояния полос и реальная очередь.

    ⚠️ Машинные файлы **читаются**, а правка идёт по их копиям во временном
    каталоге ⇒ живая машина не должна узнать про пробу. Копия каркаса, которая
    реально работает на машине (после раскатки), сравнивается с кодом из
    репозитория — «до» и «после» на одних и тех же живых данных.
    """
    local, queue_path, fleet = _live_paths()
    print("=== живая проверка: таймер «сессия не появилась» и нитка вкладкой")
    print("    состояния полос: %s" % local)
    print("    очередь программы: %s (%s)"
          % (queue_path, "есть" if queue_path.exists() else "нет файла"))
    print("    каталог круга: %s" % fleet)

    # ── 1) что в живой очереди программы сейчас ──
    tasks = _live_tasks(queue_path)
    print("\n1) живая очередь программы: %d заданий" % len(tasks))

    # ── 2) полосы круга: живое состояние → «до» (код машины) и «после» (репозиторий) ──
    car = load_carousel(pathlib.Path(tempfile.mkdtemp()))
    installed = pathlib.Path(str(car.BIN)) / "carousel" / "matrica-night-carousel.py"
    old_car = None
    if installed.exists():
        old_car = _load_module_by_path("carousel_live_old", installed)
    print("\n2) код, который реально работает на машине: %s"
          % (installed if installed.exists() else "НЕТ (используем копию с дефектом)"))

    problems: list[str] = []
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = pathlib.Path(tmpdir)
        for state_path in sorted(local.glob("fleet-carousel-*-state.json")):
            try:
                state = json.loads(state_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            slug, ls = _lane_of_state(state)
            if not slug:
                continue
            tab = ls.get("tab") or {}
            pending = int(ls.get("pending") or 0)
            task = tasks.get(str(tab.get("task_id") or "")) or {}
            status = str(task.get("status") or "—")
            # Момент, когда таймер срабатывает: 420 с после того, как полоса отдала
            # промт (живые данные ⇒ тот самый момент гонки из промта #508).
            since = float(ls.get("pending_since") or 0)
            now_fire = (since + 421.0) if since else time.time()
            print("\n   полоса %s: промт #%s, нитка вкладкой: %s (статус в живой очереди: %s)"
                  % (slug, pending or "—", "да" if tab else "нет", status))
            if not tab:
                continue

            # «до»: код, который работает на машине
            if old_car is not None:
                old_car.LOCAL = tmp
                old_car.LOG = tmp / "old.log"
                old_car.STATE = tmp / "old-state.json"
                old_car.LANES = [{"n": 1, "slug": slug, "title": slug,
                                  "folder": str(tmp), "queue": []}]
                before = json.loads(json.dumps(state))
                try:
                    old_car.reap_stale_pending(before, now_fire)
                except Exception as exc:  # noqa: BLE001 — проба не должна падать
                    print("      (код машины: %r)" % (exc,))
                    before = state
                old_pending = int((before["lanes"][slug]).get("pending") or 0)
                old_queue = [int(x) for x in ((before["lanes"][slug]).get("queue") or [])]
                print("      ДО   (код машины, момент таймера = отдача + 421 с): "
                      "pending=%s, в очереди: %s%s"
                      % (old_pending, old_queue,
                         "  ⇒ промт вернулся в очередь (дефект)" if old_pending == 0 else ""))

            # «после»: код из репозитория
            car.LOCAL = tmp
            car.LOG = tmp / "new.log"
            car.STATE = tmp / "new-state.json"
            car.LANES = [{"n": 1, "slug": slug, "title": slug,
                          "folder": str(tmp), "queue": []}]
            car.fleet_launch = _ReadOnlyLaunch(car._fleet_launch())
            after = json.loads(json.dumps(state))
            car.reap_stale_pending(after, now_fire)
            new_pending = int((after["lanes"][slug]).get("pending") or 0)
            new_queue = [int(x) for x in ((after["lanes"][slug]).get("queue") or [])]
            print("      ПОСЛЕ (репозиторий): pending=%s, в очереди: %s"
                  % (new_pending, new_queue))
            if new_pending != pending:
                problems.append("полоса %s: код из репозитория снял «в работе» "
                                "(pending=%s ⇒ %s)" % (slug, pending, new_pending))
            if pending and pending in new_queue:
                problems.append("полоса %s: промт #%d вернулся в очередь"
                                % (slug, pending))
            text = (tmp / "new.log").read_text(encoding="utf-8") if (tmp / "new.log").exists() else ""
            if pending and "таймер полосу не трогает" not in text:
                print("      (в журнале нет записи о пропуске таймера — нитка ещё "
                      "не дожила до таймаута)")

    # ── 3) завершившаяся нитка вкладкой: что делает код из репозитория ──
    print("\n3) завершившаяся нитка вкладкой (живые задания из очереди программы):")
    projects = {}
    for cfg_path in sorted((fleet / "projects").glob("*.json")):
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        projects[str(cfg.get("area") or "")] = cfg
    for area, task in sorted(_latest_task_by_area(tasks).items()):
        status = str(task.get("status") or "")
        if status not in ("done", "failed"):
            continue
        pid = _prompt_id_of_task(task)
        cfg = projects.get(area) or {}
        car.REPO = str(cfg.get("repo") or car.REPO)
        car.PROJECT = str(cfg.get("section") or area)
        car.LANES = [{"n": 1, "slug": area, "title": area,
                      "folder": str(tmp), "queue": []}]
        car.LOCAL = tmp
        car.LOG = tmp / ("done-%s.log" % area)
        car.fleet_launch = _ReadOnlyLaunch(car._fleet_launch())
        # ⚠️ Проба **не архивирует** промты в КАРМАНе: архив — это запись во
        # внешний канал, а проверка читает. Зачёт подтверждаем слитым PR.
        car.karman_archive = lambda pid: False
        ls = {"pending": pid, "queue": [], "done": [], "failed": [], "tries": {},
              "cur": None, "dead_turn": "",
              "tab": {"task_id": str(task.get("id") or ""), "key": "",
                      "tab_key": "", "since": 0, "mode": "tab"}}
        state = car.handle_lane(car.LANES[0], ls,
                                {"status": "ok", "sessions": []}, time.time())
        queue = [int(x) for x in (ls.get("queue") or [])]
        done = [int(x) for x in (ls.get("done") or [])]
        print("   %-10s задание %s, статус «%s», промт #%s ⇒ полоса: %s; "
              "промт: %s; в очереди: %s"
              % (area, str(task.get("id") or "")[:12], status, pid, state,
                 "зачтён" if pid in done else "не зачтён", queue))
        text = (tmp / ("done-%s.log" % area)).read_text(encoding="utf-8") \
            if (tmp / ("done-%s.log" % area)).exists() else ""
        why = [l for l in text.splitlines() if "не выполнен" in l or "выполнен" in l]
        for line in why[-1:]:
            print("      журнал: %s" % line.split("  ", 1)[-1])
        if pid and queue.count(pid) > 1:
            problems.append("область %s: промт #%d в очереди %d раз"
                            % (area, pid, queue.count(pid)))

    # ── 4) что живой журнал уже записал сегодня ──
    print("\n4) живой журнал за сегодня (нитка поднята вкладкой / промт возвращён "
          "таймером):")
    for name, raised, reaped in _journal_facts(local):
        print("   %-16s поднято: %2d, возвращено таймером: %2d" % (name, raised, reaped))

    if problems:
        print("\n❌ живая проверка: FAIL (%d)" % len(problems))
        for item in problems:
            print("   FAIL: " + item)
        return 1
    print("\n✅ живая проверка: PASS")
    return 0


def main() -> int:
    if "--live" in sys.argv:
        return live_check()
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = pathlib.Path(tmpdir)

        # ── 1) починенный код: все проверки зелёные ──
        print("1) починенный код: нитка вкладкой не трогается таймером")
        car = load_carousel(tmp)
        for title, ok, why in run_checks(car, tmp):
            print("   %s %s%s" % ("OK  " if ok else "FAIL", title,
                                  "" if ok else " — " + why))
            check(ok, "%s: %s" % (title, why))

        # ── 2) непочиненный код (таймер судит нитку вкладкой): (а) падает ──
        print("2) непочиненный код (таймер судит нитку вкладкой): приёмка падает")
        tmp2 = pathlib.Path(tempfile.mkdtemp(dir=tmpdir))
        broken = load_carousel(tmp2, broken="reaper")
        results = dict((title, ok) for title, ok, _ in run_checks(broken, tmp2))
        title_a = CHECKS[0][0]
        check(not results[title_a],
              "непочиненный код прошёл проверку «%s» — приёмка нечувствительна "
              "к дефекту" % title_a)
        print("   %s (а) на непочиненном коде" % ("FAIL (ожидаемо)" if not results[title_a] else "OK (ПЛОХО)"))

        # ── 3) непочиненный код (как на живой машине 01.12): (а),(б),(в) падают ──
        print("3) непочиненный код (как на живой машине 01.12): приёмка падает")
        tmp3 = pathlib.Path(tempfile.mkdtemp(dir=tmpdir))
        broken2 = load_carousel(tmp3, broken="all")
        results2 = dict((title, ok) for title, ok, _ in run_checks(broken2, tmp3))
        for title in (CHECKS[0][0], CHECKS[1][0], CHECKS[2][0], CHECKS[3][0]):
            check(not results2[title],
                  "непочиненный код (живая машина) прошёл проверку «%s» — "
                  "приёмка нечувствительна к дефекту" % title)
        # режим без окна на непочиненном коде остаётся зелёным — дефект не в нём
        check(results2[CHECKS[4][0]],
              "режим без окна сломан даже на непочиненном коде — проверка "
              "настроена неверно")
        for title in (CHECKS[0][0], CHECKS[1][0], CHECKS[3][0]):
            print("   %s %s" % ("FAIL (ожидаемо)" if not results2[title] else "OK (ПЛОХО)", title))

    if failures:
        print("❌ приёмка «таймер не трогает живую нитку вкладкой» (промт #508): FAIL (%d)"
              % len(failures))
        return 1
    print("✅ приёмка «таймер не трогает живую нитку вкладкой» (промт #508): PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
