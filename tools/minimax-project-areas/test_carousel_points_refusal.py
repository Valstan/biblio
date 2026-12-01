# -*- coding: utf-8 -*-
"""Приёмка: карусель отличает отказ провайдера **по очкам** от обрыва нитки.

Живой случай 01.12.2026, вечер: нитки ночных карусель умирали с
`error_code = 50110`, `error_message = "insufficient balance (1008)"` — очки
аккаунта области кончились. Карусель читала это как «агент оборвался», ждала
`DEAD_TURN_WAIT_SEC` (900 с), отдавала промт в очередь и поднимала нитку
заново — с тем же исчерпанным аккаунтом. Нитки #511 (МиниГен) и #512 (Матрица
РМЗ) так и не начали работать: велосипед по 15 минут.

Что проверяем:

- **(а)** отказ по очкам опознаётся по базе рантайма области (код 50110 или
  фраза «insufficient balance»);
- **(б)** обычный обрыв нитки (без отказа по очкам) остаётся прежним: нитку не
  закрываем, ждём сторож сессий;
- **(в)** при отказе по очкам полоса освобождается **сразу** (не ждём 900 с) и
  в журнале стоит честная причина, а не «агент оборвался»;
- **(г)** промт ждёт очков: попытка **не засчитывается** (иначе промт выпадет
  из круга, ни разу не начав работать), пауза до следующей попытки — длиннее
  обычной;
- **(д)** приёмка **падает на непочиненном коде**: временная правка возвращает
  прежнее поведение (отказ по очкам не виден ⇒ нитка ждёт 900 с).

⚠️ Проверка идёт по **настоящему коду каркаса** (`carousel/matrica-night-carousel.py`
из репозитория); внешние источники правды (база рантайма, `gh`, КАРМАН,
архивирование) подменены. Живая машина не должна узнать про пробу ⇒ журнал и
состояние — во временном каталоге.

Запуск: python tools/minimax-project-areas/test_carousel_points_refusal.py
"""
from __future__ import annotations

import importlib.util
import pathlib
import sqlite3
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
CAROUSEL = HERE / "carousel" / "matrica-night-carousel.py"

#: Момент «сейчас» в проверке (фиксированный ⇒ проверка детерминирована).
NOW = 1796148000.0
#: Номер промта из живого случая.
PROMPT_ID = 512
#: Сессия нитки.
SID = "mvs_5ec0299f0f1e2d3c4b5a69788796a5b4"

#: Временная правка для проверки (д): отказ по очкам не виден — как на живой
#: машине до правки.
BROKEN_REFUSAL = '        refusal = balance_refusal(lane, cur.get("sid"))'


def load_carousel(tmp: pathlib.Path, broken: bool = False):
    """Каркас карусели — из репозитория (источник истины), с временным каталогом."""
    source = CAROUSEL.read_text(encoding="utf-8-sig")
    if broken:
        source = source.replace(
            BROKEN_REFUSAL,
            '        refusal = ""   # временная правка приёмки: отказ по очкам не виден')
        if 'refusal = ""' not in source:
            raise SystemExit("временная правка не применилась — код поменялся, "
                             "приёмку надо поправить")
    path = CAROUSEL
    if broken:
        path = pathlib.Path(tempfile.gettempdir()) / "carousel-points-broken.py"
        path.write_text(source, encoding="utf-8")
        # Сломанная копия лежит во временном каталоге ⇒ путь к каталогу
        # инструментов репозитория указываем явно.
        source = source.replace(
            "REPO_TOOLS = Path(__file__).resolve().parent.parent",
            "REPO_TOOLS = Path(%r)" % str(HERE))
        path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(
        "carousel_points%s" % ("_broken" if broken else ""), str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.LOCAL = tmp
    mod.LOG = tmp / "carousel.log"
    mod.STATE = tmp / "carousel-state.json"
    return mod


def make_db(tmp: pathlib.Path, *, code, message) -> pathlib.Path:
    """База рантайма области с одной сессией и её кодом ошибки."""
    db = tmp / "runtime-state.sqlite"
    con = sqlite3.connect(str(db))
    con.execute("create table local_runtime_sessions ("
                "session_id text, error_code integer, error_message text)")
    con.execute("insert into local_runtime_sessions values (?,?,?)",
                (SID, code, message))
    con.commit()
    con.close()
    return db


def prepare(car, tmp: pathlib.Path, *, code, message, prompt_id: int = PROMPT_ID):
    """Полоса с упавшим ходом + подменённые источники правды."""
    # Журнал — свой на каждую проверку (иначе строки соседних проверок
    # выглядели бы как «осталось вводящее в заблуждение сообщение»).
    car.LOG = tmp / "carousel.log"
    db = make_db(tmp, code=code, message=message)
    car.core.area_db = lambda adir: db
    car.core.connect = lambda path: sqlite3.connect(str(path))
    car.sw.last_turn = lambda con, sid: {
        "status": "failed", "turn_id": "t-1",
        "completed_at_ms": int((NOW - 100) * 1000)}
    car.sw.looks_finished = lambda text: False
    car.sw.sessions_of = lambda adir: []
    archived: list[str] = []
    car.archive_session = lambda lane, sid: archived.append(sid)
    car.verify_prompt = lambda pid, min_number=0, rework=False: (False, "нет слитого PR")
    car.prompt_archived = lambda pid: False
    car.save_state = lambda state: None
    lane = {"n": 1, "slug": "matricarmz3", "title": "Матрица РМЗ 3",
            "folder": str(tmp), "queue": []}
    car.LANES = [lane]
    ls: dict = {"n": 1, "slug": "matricarmz3", "title": "Матрица РМЗ 3",
                "queue": [], "done": [], "failed": [], "tries": {},
                "pending": prompt_id, "pending_since": NOW - 100,
                "not_before": 0, "cur": None, "dead_turn": ""}
    st = {"lanes": {"matricarmz3": ls}, "reserve": [],
          "inflight": {str(prompt_id): "matricarmz3"}}
    snap = {"status": "free", "sessions": [
        {"session_id": SID, "archived": False, "kind": "conversation",
         "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #%d, полоса 3" % prompt_id}]}
    return lane, ls, st, snap, archived


def journal(car) -> str:
    if not car.LOG.exists():
        return ""
    return car.LOG.read_text(encoding="utf-8")


# ───────────────────────────────────────────── (а) отказ по очкам опознаётся

def check_a_refusal_detected(car, tmp: pathlib.Path) -> tuple:
    lane, ls, st, snap, _ = prepare(
        car, tmp, code=50110, message="insufficient balance (1008)")
    why = car.balance_refusal(lane, SID)
    problems = []
    if not why:
        problems.append("отказ по очкам не опознан")
    elif "insufficient balance" not in why:
        problems.append("в ответе нет текста отказа: %r" % why)
    return problems


def check_a2_no_refusal(car, tmp: pathlib.Path) -> tuple:
    """Без отказа по очкам ⇒ пусто (обычный обрыв — не путаем)."""
    lane, ls, st, snap, _ = prepare(car, tmp, code=0, message="")
    why = car.balance_refusal(lane, SID)
    return [] if not why else ["обычный ход принят за отказ по очкам: %r" % why]


# ───────────────────────────────────────────── (б) обычный обрыв не ломаем

def check_b_plain_dead_turn_unchanged(car, tmp: pathlib.Path) -> tuple:
    """Без отказа по очкам карусель ждёт сторож сессий, как прежде."""
    lane, ls, st, snap, archived = prepare(car, tmp, code=0, message="")
    ls["cur"] = {"sid": SID, "prompt_id": PROMPT_ID, "phase": "run",
                 "since": NOW - 100, "turn_at_close": ""}
    result = car.handle_lane(lane, ls, snap, NOW, st)
    problems = []
    if result != "busy":
        problems.append("обычный обрыв: полоса должна остаться занятой, а не %r" % result)
    if ls.get("points_blocked"):
        problems.append("обычный обрыв помечен как отказ по очкам")
    if archived:
        problems.append("обычный обрыв: сессия архивирована — её нельзя закрывать")
    return problems


# ───────────────────────────────────────────── (в) отказ по очкам — сразу

def check_c_points_refusal_frees_lane(car, tmp: pathlib.Path) -> tuple:
    lane, ls, st, snap, archived = prepare(
        car, tmp, code=50110, message="insufficient balance (1008)")
    ls["cur"] = {"sid": SID, "prompt_id": PROMPT_ID, "phase": "run",
                 "since": NOW - 100, "turn_at_close": ""}
    result = car.handle_lane(lane, ls, snap, NOW, st)
    problems = []
    if result != "free":
        problems.append("отказ по очкам: полоса должна освободиться сразу, а не %r" % result)
    blocked = ls.get("points_blocked") or {}
    if not blocked:
        problems.append("отказ по очкам не помечен (points_blocked пуст)")
    elif "insufficient balance" not in str(blocked.get("why") or ""):
        problems.append("в пометке нет причины: %r" % blocked)
    text = journal(car)
    if "отклонён провайдером по очкам" not in text:
        problems.append("в журнале нет честной причины отказа")
    if "агент оборвался" in text:
        problems.append("в журнале осталось вводящее в заблуждение «агент оборвался»")
    return problems


def check_c2_no_wait_900(car, tmp: pathlib.Path) -> tuple:
    """Отказ по очкам ⇒ нитка НЕ ждёт 900 с (иначе велосипед 15 минут)."""
    lane, ls, st, snap, _ = prepare(
        car, tmp, code=50110, message="insufficient balance (1008)")
    ls["cur"] = {"sid": SID, "prompt_id": PROMPT_ID, "phase": "run",
                 "since": NOW - 100, "turn_at_close": ""}
    started = time.time()
    car.handle_lane(lane, ls, snap, NOW, st)
    spent = time.time() - started
    problems = []
    if spent > 5:
        problems.append("разбор полосы шёл %.1f с — ждём чего-то" % spent)
    if ls.get("cur") is not None:
        problems.append("нить осталась «в работе» после отказа по очкам")
    return problems


# ───────────────────────────────────────────── (г) промт ждёт очков

def check_d_prompt_waits_without_spending_try(car, tmp: pathlib.Path) -> tuple:
    lane, ls, st, snap, _ = prepare(
        car, tmp, code=50110, message="insufficient balance (1008)")
    ls["points_blocked"] = {"sid": SID, "why": "insufficient balance (1008)", "at": NOW}
    car.finish_prompt(lane, ls, PROMPT_ID, NOW, st)
    problems = []
    tries = ls.get("tries") or {}
    if str(PROMPT_ID) in tries:
        problems.append("попытка засчитана при отказе по очкам: %r" % tries)
    if PROMPT_ID not in [int(x) for x in (ls.get("queue") or [])]:
        problems.append("промт не вернулся в очередь: %r" % (ls.get("queue") or []))
    want = NOW + car.POINTS_WAIT_SEC
    if abs(float(ls.get("not_before") or 0) - want) > 1:
        problems.append("пауза до следующей попытки %r, а ждали %r"
                        % (ls.get("not_before"), want))
    if ls.get("points_blocked"):
        problems.append("пометка отказа не снята после возврата промта")
    if PROMPT_ID in [int(x) for x in (ls.get("failed") or [])]:
        problems.append("промт выпал из круга как «попытки исчерпаны»")
    text = journal(car)
    if "ждёт очков" not in text:
        problems.append("в журнале нет строки «ждёт очков»")
    return problems


# ───────────────────────────────────────────── (д) приёмка падает без правки

def check_e_broken_code_fails(car_broken, tmp: pathlib.Path) -> tuple:
    """На непочиненном коде дефект на месте: нитка ждёт 900 с (busy).

    Если полоса освободилась — значит правка всё-таки применилась и приёмка
    не ловит дефект ⇒ это и есть провал приёмки.
    """
    lane, ls, st, snap, _ = prepare(
        car_broken, tmp, code=50110, message="insufficient balance (1008)")
    ls["cur"] = {"sid": SID, "prompt_id": PROMPT_ID, "phase": "run",
                 "since": NOW - 100, "turn_at_close": ""}
    result = car_broken.handle_lane(lane, ls, snap, NOW, st)
    problems = []
    if result != "busy":
        problems.append("на непочиненном коде полоса освободилась (%r) — приёмка "
                        "не ловит дефект" % result)
    if ls.get("points_blocked"):
        problems.append("на непочиненном коде отказ по очкам помечен — правка применилась")
    return problems


CHECKS = [
    ("(а) отказ по очкам опознаётся по базе рантайма", check_a_refusal_detected),
    ("(а2) обычный ход не путается с отказом по очкам", check_a2_no_refusal),
    ("(б) обычный обрыв нитки не сломан", check_b_plain_dead_turn_unchanged),
    ("(в) отказ по очкам освобождает полосу сразу", check_c_points_refusal_frees_lane),
    ("(в2) отказ по очкам не ждёт 900 с", check_c2_no_wait_900),
    ("(г) промт ждёт очков, попытка не тратится", check_d_prompt_waits_without_spending_try),
]


def main() -> int:
    failures = 0
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        car = load_carousel(tmp)
        for name, fn in CHECKS:
            sub = tmp / name.replace(" ", "_").replace("(", "").replace(")", "")
            sub.mkdir(parents=True, exist_ok=True)
            try:
                problems = fn(car, sub)
            except Exception as exc:  # noqa: BLE001
                problems = ["проверка упала: %s: %s" % (type(exc).__name__, exc)]
            if problems:
                failures += 1
                print("✗ %s" % name)
                for p in problems:
                    print("    — %s" % p)
            else:
                print("✓ %s" % name)
        # (д) приёмка обязана падать без правки
        sub = tmp / "broken"
        sub.mkdir(parents=True, exist_ok=True)
        try:
            car_broken = load_carousel(sub, broken=True)
            problems = check_e_broken_code_fails(car_broken, sub)
        except SystemExit as exc:
            problems = [str(exc)]
        except Exception as exc:  # noqa: BLE001
            problems = ["проверка упала: %s: %s" % (type(exc).__name__, exc)]
        if problems:
            failures += 1
            print("✗ (д) приёмка падает на непочиненном коде")
            for p in problems:
                print("    — %s" % p)
        else:
            print("✓ (д) приёмка падает на непочиненном коде")
    total = len(CHECKS) + 1
    print("\nитог: %d из %d проверок зелёные" % (total - failures, total))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
