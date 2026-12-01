"""Тесты вкладки «Сутки»: сбор сводки за окно (мост → окно).

Запуск:  python -m pytest bridge/tests/test_day.py -q

Проверяем то, что владелец увидит во вкладке «Сутки» (промт КАРМАНА #432):

- **заголовок сессии разбирается**: номер промта КАРМАНА, полоса, проект и
  название — и только то, что в заголовке есть (без номера промта задания
  нет, а обрезанный рантаймом заголовок не выдаётся за название);
- **окно считается**: по умолчанию сутки, неизвестная ширина — тоже сутки;
- **собирается из существующих механизмов**: база рантайма области, журнал
  демонов, состояние сторожа — и ни одного собственного списка «кто работал»;
- **молчание видно**: у области без сессий есть причина, а не пустота;
- **где источник молчит — «нет данных» с причиной**: нет журнала, нет
  состояния сторожа, непрочитанный канал КАРМАНА;
- **сеть, демоны и чужие репозитории не трогаются**: ни записи на диск, ни
  сети, ни управления демонами.

⚠️ Тест **не трогает рантайм машины**: подставляются подделка ядра и
временный каталог (`tempfile`, а не фикстура `tmp_path`: на этой машине
pytest не убирает свой временный каталог, и прогон падал бы на уборке).
"""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_day as day  # noqa: E402

#: Москва (UTC+3) — метки времени в тесте.
BASE = 1796097600000          # 01.12.2026 07:20 МСК
HOUR = 3600 * 1000


class FakeCore:
    """Подделка ядра: области, база рантайма, журнал, отчёты, сторож."""

    def __init__(self, areas=None, journal=None, reports=None,
                 session_state=None, live=None, fleet_areas=None, local=None):
        self._areas = areas or []
        self._journal = Path(journal) if journal else None
        self._reports = Path(reports) if reports else None
        self._session_state = Path(session_state) if session_state else None
        self._live = live or {}
        self._fleet_areas = fleet_areas or []
        self.JOURNAL = self._journal or Path("нет-журнала.log")
        self.REPORTS = self._reports or Path("нет-отчётов.jsonl")
        self.SESSION_STATE = self._session_state or Path("нет-сторожа.json")
        self.LOCAL = Path(local) if local else Path("нет-каталога")

    def areas(self):
        return self._areas

    def area_db(self, area_dir):
        return Path(area_dir) / "v2" / "sqlite" / "runtime-state.sqlite"

    def connect(self, db):
        db = Path(db)
        if not db.is_file():
            return None
        try:
            return sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True,
                                   timeout=10)
        except sqlite3.Error:
            return None

    def live_sessions(self, area):
        return self._live.get((area or {}).get("slug"), [])

    def fleet_circle_areas(self):
        """Флотные области — **как у ядра**: имена каталогов с префиксом «p-»."""
        return {"p-%s" % slug for slug in self._fleet_areas}


def _make_area(root: Path, slug: str, title: str, sessions=None) -> dict:
    """Область с базой рантайма (её таблица — по боевой схеме)."""
    area_dir = root / ("p-" + slug)
    db = area_dir / "v2" / "sqlite" / "runtime-state.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db))
    con.execute(
        "create table if not exists local_runtime_sessions ("
        " session_id text primary key, record_json text not null,"
        " updated_at_ms integer not null, archived integer not null default 0,"
        " status text, session_kind text, workspace_dir text,"
        " title text, created_at_ms integer)")
    for item in sessions or []:
        con.execute(
            "insert or replace into local_runtime_sessions (session_id,"
            " record_json, updated_at_ms, archived, status, session_kind,"
            " workspace_dir, title, created_at_ms)"
            " values (?,?,?,?,?,?,?,?,?)",
            (item["session_id"], "{}", item["updated_at_ms"],
             int(item.get("archived", 0)), item.get("status", "idle"),
             item.get("kind", "conversation"), "", item.get("title", ""),
             item.get("created_at_ms", item["updated_at_ms"])))
    con.commit()
    con.close()
    return {"slug": slug, "title": title, "karman": slug, "dir": str(area_dir)}


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, (list, tuple)):
        text = "\n".join(str(line) for line in data) + "\n"
    else:
        text = json.dumps(data, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")


def _journal_line(ts_ms: int, text: str) -> str:
    """Строка журнала — как её пишет ядро («[метка] текст»)."""
    from datetime import datetime, timedelta, timezone
    moment = datetime.fromtimestamp(ts_ms / 1000.0, timezone(timedelta(hours=3)))
    return "[%s] %s" % (moment.strftime("%Y-%m-%d %H:%M:%S"), text)


# ───────────────────────────────────────────── разбор заголовка сессии

def test_task_of_title_reads_prompt_number_lane_and_project():
    """Заголовок задания: номер промта, полоса, проект, название."""
    title = ("ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #429, полоса 1 "
             "«Матрица РМЗ». План и критерии приёмки из библиотеки КАРМАНА.")
    task = day.task_of_title(title, "MatricaRMZ")
    assert task is not None, "задание должно распознаться"
    assert task["prompt_id"] == 429
    assert task["lane"] == 1
    assert task["project"] == "Матрица РМЗ"
    assert task["title"].startswith("План и критерии")


def test_task_of_title_without_number_is_not_a_task():
    """Без номера промта задания нет — домысливать нельзя."""
    assert day.task_of_title("ПАСПОРТ НИТКИ (перенос сессии): нитка brain") is None
    assert day.task_of_title("Ответь одним словом: работа.") is None
    assert day.task_of_title("") is None


def test_truncated_title_is_not_a_name():
    """⚠️ Рантайм режет заголовок до 80 знаков — обрезка не выдаётся за
    название (иначе в окне было бы «Полоса …»)."""
    title = ("ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #429, полоса 1 "
             "«Матрица РМЗ». Полоса ...")
    task = day.task_of_title(title)
    assert task is not None
    assert task["prompt_id"] == 429
    assert task["title"] == "", "обрезанный остаток — не название"


def test_task_of_title_english_form():
    """Английская форма номера («Session start: prompt #188 …») — тоже."""
    task = day.task_of_title("Session start: prompt #188 utilities map layer")
    assert task is not None
    assert task["prompt_id"] == 188
    assert task["title"] == "Session start: prompt #188 utilities map layer"


# ─────────────────────────────────────────────────────── окно сбора

def test_window_bounds_default_and_unknown():
    """По умолчанию — сутки; неизвестная ширина — тоже сутки."""
    from_ms, to_ms = day.window_bounds(24, BASE)
    assert to_ms - from_ms == 24 * HOUR
    from_ms, to_ms = day.window_bounds(999, BASE)
    assert to_ms - from_ms == 24 * HOUR, "неизвестное окно — сутки"
    from_ms, to_ms = day.window_bounds(6, BASE)
    assert to_ms - from_ms == 6 * HOUR


def test_rebuild_now_on_window_change():
    """⚠️ Смена окна обязана быть видна **сразу** (живой случай 01.12:
    переключение окна возвращало прежнее окно — «смена не сработала»)."""
    cached = {"at": BASE, "hours": 24, "data": {"agents": []}}
    assert day.rebuild_now(cached, 24) is False, "то же окно — не пересобираем"
    assert day.rebuild_now(cached, 6) is True, "окно другое — пересобираем"
    assert day.rebuild_now(cached, 168) is True
    assert day.rebuild_now({}, 24) is True, "снимка нет — пересобираем"
    assert day.rebuild_now({"at": BASE, "hours": 24, "data": {}}, 24) is True, \
        "пустой снимок — пересобираем"


# ────────────────────────────────────────────── сбор из существующих механизмов

def test_snapshot_collects_from_runtime_db_and_journal():
    """Сводка собирается из базы рантайма области и журнала демонов."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [
            {"session_id": "mvs_1",
             "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #424, "
                      "полоса 1 «trener». План и критерии приёмки.",
             "created_at_ms": BASE - 5 * HOUR, "updated_at_ms": BASE - 2 * HOUR},
            {"session_id": "mvs_2", "title": "ПАСПОРТ НИТКИ (перенос сессии):",
             "created_at_ms": BASE - 4 * HOUR, "updated_at_ms": BASE - 3 * HOUR},
        ])
        journal = root / "journal.log"
        _write(journal, [
            _journal_line(BASE - HOUR, "Интер (тренер): лечить нечего "
                                       "(отказов по очкам не найдено)"),
            _journal_line(BASE - HOUR, "СЕТЬ: сервер Happ переключён на pl1.test"),
            _journal_line(BASE - HOUR, "СЕССИИ: trener — зависшая сессия: "
                                       "ход идёт, но сообщений нет"),
        ])
        core = FakeCore(areas=[area], journal=journal,
                        live={"trener": [{"session_id": "mvs_1"}]})
        snap = day.snapshot(core, hours=24, now_ms=BASE,
                            sections={"trener": "trener"})

    agents = snap["agents"]
    assert len(agents) == 1
    agent = agents[0]
    assert agent["worked"] is True
    assert agent["sessions"] == 2, "обе сессии за окно считаются"
    assert agent["live"] is True
    assert agent["fromMs"] == BASE - 5 * HOUR
    assert agent["toMs"] == BASE - 2 * HOUR
    assert len(agent["tasks"]) == 1, "задание — одно (второе — перенос нитки)"
    assert agent["tasks"][0]["promptId"] == 424
    assert agent["tasks"][0]["lane"] == 1
    assert agent["tasks"][0]["project"] == "trener"
    assert agent["served"]["login"] is True, "лечащий заходил — вход обслуживался"
    assert agent["served"]["network"] is True, "сеть чинилась, область работала"
    assert agent["served"]["watcher"] is True, "сторож видел сессию области"
    assert agent["source"] == "база рантайма области"


def test_silent_area_has_a_reason():
    """Молчащий агент — с причиной, а не пустота."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [])
        core = FakeCore(areas=[area])
        snap = day.snapshot(core, hours=24, now_ms=BASE,
                            sections={"trener": "trener"})

    agent = snap["agents"][0]
    assert agent["worked"] is False
    assert agent["reason"], "у молчавшего агента должна быть причина"
    assert snap["silent"], "молчавший попадает в отдельный список"
    assert snap["silent"][0]["slug"] == "trener"
    assert snap["silent"][0]["reason"]


def test_area_without_runtime_db_says_so():
    """Область, которую не запускали: «область не запускалась»."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = {"slug": "matrica4", "title": "Матрица 4", "karman": "Matrica4",
                "dir": str(root / "p-matrica4")}
        core = FakeCore(areas=[area])
        snap = day.snapshot(core, hours=24, now_ms=BASE)

    agent = snap["agents"][0]
    assert agent["worked"] is False
    assert "не запускалась" in agent["reason"]


def test_watcher_signal_from_report_inbox():
    """⚠️ Сторож видел сессию области — по «ящику отчётов» (второй источник).

    В журнале записи сторожа может не быть (журнал обнулён на рестарте
    демона), а в «ящике отчётов» отчёт о сессии есть.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [
            {"session_id": "mvs_1",
             "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #424, "
                      "полоса 1 «trener». План.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        reports = root / "reports.jsonl"
        _write(reports, [json.dumps({
            "ts": BASE - HOUR, "level": "info", "kind": "session",
            "area": "trener", "source": "agent",
            "text": "trener: mvs_1 — команда закрытия уже уходила"})])
        core = FakeCore(areas=[area], reports=reports)
        snap = day.snapshot(core, hours=24, now_ms=BASE,
                            sections={"trener": "trener"})

    agent = snap["agents"][0]
    assert agent["served"]["watcher"] is True
    notes = agent["served"]["notes"]
    assert any("ящик отчётов" in note for note in notes), \
        "в заметках видно, откуда подтверждение"


def test_missing_sources_say_no_data():
    """⚠️ Источник молчит — «нет данных» с причиной, а не пустота."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [])
        core = FakeCore(areas=[area])
        snap = day.snapshot(core, hours=24, now_ms=BASE)

    ids = {item["id"]: item for item in snap["sources"]}
    assert ids["journal"]["ok"] is False
    assert ids["journal"]["why"], "у отсутствующего источника должна быть причина"
    assert ids["sessionwatch"]["ok"] is False
    assert ids["sessionwatch"]["why"]
    assert snap["notes"], "в заметках должно быть сказано словами"


def test_journal_does_not_cover_window_says_so():
    """Журнал обнуляется на рестарте демона — об этом сказано прямо."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [])
        journal = root / "journal.log"
        _write(journal, [_journal_line(BASE, "СЕССИИ: сторож запущен")])
        core = FakeCore(areas=[area], journal=journal)
        snap = day.snapshot(core, hours=24, now_ms=BASE)

    ids = {item["id"]: item for item in snap["sources"]}
    assert ids["journal"]["ok"] is False
    assert "обнул" in ids["journal"]["why"] or "покрывает" in ids["journal"]["why"]


def test_unserved_project_has_a_reason():
    """Проект, чьё задание не взяли: причина словами."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [
            {"session_id": "mvs_1",
             "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #424, "
                      "полоса 1 «trener». План.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        core = FakeCore(areas=[area])
        snap = day.snapshot(
            core, hours=24, now_ms=BASE, sections={"trener": "trener"},
            prompts={"trener": {"prompts": [{"id": 424, "title": "взято"},
                                            {"id": 425, "title": "не взято"}],
                                 "error": ""}},
            fleet={"maintenance": {}})

    unserved = snap["unserved"]
    assert len(unserved) == 1, "один проект — одна строка"
    assert unserved[0]["section"] == "trener"
    assert "не взят" in unserved[0]["reason"]
    assert "#425" in unserved[0]["reason"], "причина называет промт"
    assert unserved[0]["source"], "у строки виден источник"


def test_unserved_project_without_prompts_channel_says_no_data():
    """Канал промтов не ответил — «нет данных», а не «всё обслужено»."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [])
        core = FakeCore(areas=[area])
        snap = day.snapshot(
            core, hours=24, now_ms=BASE, sections={"trener": "trener"},
            prompts={"trener": {"prompts": [], "error": "токена раздела нет"}})

    unserved = snap["unserved"]
    assert len(unserved) == 1
    assert unserved[0]["reason"].startswith("нет данных")
    assert "токена раздела нет" in unserved[0]["reason"]


def test_fleet_publication_is_reported():
    """Круг опубликовал промт разделу, а взять его было некому."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [])
        core = FakeCore(areas=[area])
        snap = day.snapshot(
            core, hours=24, now_ms=BASE, sections={"trener": "trener"},
            prompts={"trener": {"prompts": [{"id": 424, "title": "обслуживание"}],
                                 "error": ""}},
            fleet={"maintenance": {"trener": {"prompt_id": 424,
                                              "published_at": (BASE - HOUR) / 1000}}})

    unserved = snap["unserved"]
    assert len(unserved) == 1
    assert "опубликован кругом" in unserved[0]["reason"]
    assert "не взят" in unserved[0]["reason"]


def test_fleet_publication_is_reported_even_when_project_worked():
    """Проект работал, но задание, которое круг ему дал, осталось невзятым."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [
            {"session_id": "mvs_1",
             "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #205, "
                      "полоса 1 «trener». План.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        core = FakeCore(areas=[area])
        snap = day.snapshot(
            core, hours=24, now_ms=BASE, sections={"trener": "trener"},
            prompts={"trener": {"prompts": [{"id": 424, "title": "обслуживание"}],
                                 "error": ""}},
            fleet={"maintenance": {"trener": {"prompt_id": 424,
                                              "published_at": (BASE - HOUR) / 1000}}})

    unserved = snap["unserved"]
    assert len(unserved) == 1
    assert "опубликован кругом" in unserved[0]["reason"]
    assert "#424" in unserved[0]["reason"]


def test_prompt_title_from_karman_replaces_truncated_one():
    """Название задания берётся из КАРМАНА — там оно целое."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [
            {"session_id": "mvs_1",
             "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #424, "
                      "полоса 1 «trener». Полоса ...",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        core = FakeCore(areas=[area])
        snap = day.snapshot(
            core, hours=24, now_ms=BASE, sections={"trener": "trener"},
            prompts={"trener": {"prompts": [
                {"id": 424, "title": "Обслуживание проекта trener: рефакторинг"}],
                "error": ""}})

    task = snap["agents"][0]["tasks"][0]
    assert task["title"] == "Обслуживание проекта trener: рефакторинг"
    assert task["source"] == "промт КАРМАНА #424"


def test_no_writes_and_no_network():
    """Сбор только читает: на диск ничего не пишется, сети не касается."""
    import socket

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [
            {"session_id": "mvs_1", "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — "
                                             "промт КАРМАНА #424.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        journal = root / "journal.log"
        _write(journal, [_journal_line(BASE - HOUR, "СЕТЬ: сторож запущен")])
        core = FakeCore(areas=[area], journal=journal)

        def _no_network(*args, **kwargs):
            raise AssertionError("сеть в тесте недопустима")

        def _tree(base: Path) -> dict:
            out = {}
            for item in sorted(base.rglob("*")):
                if item.is_file():
                    out[str(item.relative_to(base))] = item.stat().st_mtime_ns
            return out

        before = _tree(root)
        with patch.object(socket, "socket", _no_network), \
                patch.object(socket, "create_connection", _no_network):
            snap = day.snapshot(core, hours=24, now_ms=BASE,
                                sections={"trener": "trener"})
        after = _tree(root)

    assert after == before, "сводка не должна ничего писать на диск"
    assert snap["agents"], "сводка собралась"


# ─────────────────────────────────── промт КАРМАНА #444: молчание сторожа

def test_fleet_area_names_why_the_watchdog_is_silent():
    """⚠️ У флотной области молчание сторожа **названо словами**.

    Дыра промта #444: у флотных областей (KARMAN, trener) строка про сторож
    просто отсутствовала, а флаг «сторож» стоял «нет» — как будто сторож
    проглядел область по-настоящему. На деле сторож сессий в флотных областях
    **не действует по правилу** (запрет второй водителя, D-249): нитками круга
    ведёт Управляющий флотом.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "karman", "КАРМАН", [
            {"session_id": "mvs_1",
             "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #427, "
                      "полоса 1 «KARMAN». План.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        core = FakeCore(areas=[area], fleet_areas=["karman"])
        snap = day.snapshot(core, hours=24, now_ms=BASE,
                            sections={"karman": "KARMAN"})

    served = snap["agents"][0]["served"]
    watcher_notes = [n for n in served["notes"] if n.startswith("сторож:")]
    assert watcher_notes, "у флотной области должна быть строка про сторожа"
    note = watcher_notes[0]
    assert "не действует" in note, "причина молчания названа словами: %s" % note
    assert "Управляющий флотом" in note, "названо, кто ведёт нитками: %s" % note
    assert "D-249" in note, "ссылка на решение владельца, а не на промт: %s" % note
    assert "не видел" not in note, "не «сторож не видел»"
    assert served["watcherRule"] is True, "окну сказано флагом, а не словами"


def test_non_fleet_area_keeps_its_previous_reason():
    """⚠️ У прочих областей причина и доказательство **прежние**.

    Сторож там действует: молчание не «по правилу», значит, и называть его
    нечем. Прежнее доказательство (журнал / ящик отчётов / вердикт сторожа)
    остаётся как было.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "trener", "Интер (тренер)", [
            {"session_id": "mvs_1",
             "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #424, "
                      "полоса 1 «trener». План.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        journal = root / "journal.log"
        _write(journal, [_journal_line(BASE - HOUR, "СЕССИИ: trener — зависшая "
                                                     "сессия: ход идёт")])
        core = FakeCore(areas=[area], journal=journal, fleet_areas=["karman"])
        snap = day.snapshot(core, hours=24, now_ms=BASE,
                            sections={"trener": "trener"})

    served = snap["agents"][0]["served"]
    assert served["watcher"] is True, "прежнее доказательство осталось"
    watcher_notes = [n for n in served["notes"] if n.startswith("сторож:")]
    assert len(watcher_notes) == 1, "строка про сторожа прежняя: %s" % watcher_notes
    assert "видел сессию области" in watcher_notes[0]
    assert "не действует" not in watcher_notes[0], "у прочей области правила круга нет"
    assert served.get("watcherRule") is not True


def test_sections_without_supervision_go_to_their_own_list():
    """⚠️ «Не следили» ≠ «не обслужили»: разделы без надзора — в свой список.

    Раздел под надзором (круг флота) остаётся в «не обслуживались», раздел
    без надзора уходит в «не под надзором» — и **ни одна строка не теряется**.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        karman = _make_area(root, "karman", "КАРМАН", [
            {"session_id": "mvs_1",
             "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #427, "
                      "полоса 1 «KARMAN». План.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        p_kompik = _make_area(root, "p-kompik", "Компик", [
            {"session_id": "mvs_2",
             "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #420, "
                      "полоса 1 «Компик». План.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        core = FakeCore(areas=[karman, p_kompik], fleet_areas=["karman"])
        registry = {"projects": [{"section": "KARMAN", "area": "karman"}]}
        prompts = {
            "KARMAN": {"prompts": [{"id": 428, "title": "обслуживание"}],
                       "error": ""},
            "Valentinki": {"prompts": [{"id": 439, "title": "фейерверки"}],
                           "error": ""},
        }
        snap = day.snapshot(core, hours=24, now_ms=BASE, prompts=prompts,
                            registry=registry,
                            sections={"karman": "KARMAN",
                                      "p-kompik": "Valentinki"},
                            fleet={"maintenance": {"KARMAN": {
                                "prompt_id": 428,
                                "published_at": (BASE - HOUR) / 1000}}})

    unserved = snap["unserved"]
    unwatched = snap["unwatched"]
    assert [row["section"] for row in unserved] == ["KARMAN"], \
        "под надзором — в «не обслуживались»"
    assert [row["section"] for row in unwatched] == ["Valentinki"], \
        "без надзора — в свой список"
    assert "не под надзором" in unwatched[0]["reason"], "причина названа словами"
    assert "#439" in unwatched[0]["reason"], "прежняя причина сохранена"


def test_unwatched_split_loses_no_row():
    """Ни одна строка списка «не обслуживались» не пропала при разделении."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        karman = _make_area(root, "karman", "КАРМАН", [
            {"session_id": "mvs_1", "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — "
                                           "промт КАРМАНА #427.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        p_kompik = _make_area(root, "p-kompik", "Компик", [
            {"session_id": "mvs_2", "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — "
                                           "промт КАРМАНА #420.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        brain = _make_area(root, "brain", "МОЗГ", [
            {"session_id": "mvs_3", "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — "
                                           "промт КАРМАНА #150.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        core = FakeCore(areas=[karman, p_kompik, brain], fleet_areas=["karman"])
        registry = {"projects": [{"section": "KARMAN", "area": "karman"}]}
        prompts = {
            "KARMAN": {"prompts": [{"id": 428, "title": "обслуживание"}],
                       "error": ""},
            "Valentinki": {"prompts": [{"id": 439, "title": "фейерверки"}],
                           "error": ""},
            "brain_matrica": {"prompts": [{"id": 299, "title": "диктамки"}],
                              "error": ""},
        }
        snap = day.snapshot(core, hours=24, now_ms=BASE, prompts=prompts,
                            registry=registry,
                            sections={"karman": "KARMAN",
                                      "p-kompik": "Valentinki",
                                      "brain": "brain_matrica"},
                            fleet={"maintenance": {}})

    total = len(snap["unserved"]) + len(snap["unwatched"])
    sections = {row["section"] for row in snap["unserved"]}
    sections |= {row["section"] for row in snap["unwatched"]}
    assert total == 3, "все три раздела на месте: %s" % sections
    assert "KARMAN" in sections and "Valentinki" in sections \
        and "brain_matrica" in sections
    for row in snap["unserved"] + snap["unwatched"]:
        assert row["reason"], "у каждой строки есть причина"


def test_watchdog_rule_falls_back_to_the_circle_registry():
    """Ядро без правила флота ⇒ состав круга берём из канона (fleet.json).

    ⚠️ Свой список флотных областей заводить нельзя (G795): тогда вкладка и
    сторож разойдутся. Канон круга — единственный источник.
    """
    class OldCore(FakeCore):
        """Ядро без `fleet_circle_areas` (старая машина)."""

        fleet_circle_areas = None

        def __getattribute__(self, name):
            if name == "fleet_circle_areas":
                raise AttributeError(name)
            return object.__getattribute__(self, name)

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        area = _make_area(root, "karman", "КАРМАН", [
            {"session_id": "mvs_1", "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — "
                                           "промт КАРМАНА #427.",
             "created_at_ms": BASE - HOUR, "updated_at_ms": BASE - HOUR},
        ])
        core = OldCore(areas=[area])
        registry = {"projects": [{"section": "KARMAN", "area": "karman"}]}
        snap = day.snapshot(core, hours=24, now_ms=BASE, registry=registry,
                            sections={"karman": "KARMAN"})

    served = snap["agents"][0]["served"]
    assert served["watcherRule"] is True, "флотная область узнана по канону"
    assert any("не действует" in n for n in served["notes"])
    assert any("ядро без правила флота" in n for n in snap["notes"]), \
        "причина названа словами: %s" % snap["notes"]
