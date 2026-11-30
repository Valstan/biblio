# -*- coding: utf-8 -*-
"""Приёмка: сторож сессий знает про смену входа и подтверждает подъём по факту.

Запуск: python tools/minimax-project-areas/test_session_auth_switch.py

Заказ владельца 29.11 (по разбору чужого опыта про «бесшовную смену аккаунта»):

1. **Fingerprint `50112`** («Authentication session changed.») — сторож должен
   называть причину верно: это **прерванный turn** из-за смены входа, а **не**
   потерянный контекст (иначе агент ищет не то).
2. **У каждой смерти своё временное окно**: ошибка, пришедшая уже **после**
   следующей подмены, относится к **предыдущей** — и говорить «это смена
   входа» тогда неверно.
3. **«Отправлено» ≠ «готово»**: продолжение работы подтверждается **ответом
   агента**, а не фактом отправки команды.

Здесь — настоящий sqlite рантайма, как в `test_session_finished_no_repeat.py`.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sqlite3
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import minigen_core as core  # noqa: E402

SCHEMA = """
create table if not exists local_runtime_sessions (
  session_id text primary key, status text, archived integer default 0,
  session_kind text, title text, workspace_dir text, created_at_ms integer,
  updated_at_ms integer, error_code integer, error_message text,
  extra_data_json text);
create table if not exists local_runtime_turn_ingress (
  turn_id text, session_id text, status text, accepted_at_ms integer,
  completed_at_ms integer, input_json text);
create table if not exists local_runtime_message_rows (
  id integer primary key autoincrement, session_id text, role text,
  created_at_ms integer, data_json text);
create table if not exists local_runtime_session_agent_state (
  session_id text, terminal_outcome text, updated_at_ms integer);
create table if not exists local_runtime_token_usage (
  session_id text, ts integer, input_tokens integer, output_tokens integer,
  cache_read_tokens integer, reasoning_tokens integer);
create table if not exists local_runtime_background_tasks (
  record_json text, created_at_ms integer, kind text, status text,
  owner_session_id text);
"""


def _watcher():
    """Сторож сессий как модуль."""
    spec = importlib.util.spec_from_file_location(
        "watcher_auth_switch", str(HERE / "minimax-sessionwatch.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def make_area(root: pathlib.Path, name: str = "p-test") -> pathlib.Path:
    """Область с базой рантайма (сессии добавляем по одной)."""
    area = root / name
    (area / "v2" / "sqlite").mkdir(parents=True, exist_ok=True)
    db = area / "v2" / "sqlite" / "runtime-state.sqlite"
    con = sqlite3.connect(str(db))
    try:
        con.executescript(SCHEMA)
        con.commit()
    finally:
        con.close()
    return area


def add_session(area: pathlib.Path, sid: str, error_code=None,
                error_message: str = "", died_at_ms: int = 0) -> int:
    """Сессия с упавшим ходом (и, по желанию, с кодом/текстом ошибки).

    Возвращает момент смерти хода (мс).
    """
    db = area / "v2" / "sqlite" / "runtime-state.sqlite"
    con = sqlite3.connect(str(db))
    now = int(time.time() * 1000)
    died = int(died_at_ms or now - 600000)
    try:
        con.execute("insert into local_runtime_sessions values (?,?,?,?,?,?,?,?,?,?,?)",
                    (sid, "error", 0, "conversation", "нить", str(area),
                     now - 3600000, died, error_code, error_message,
                     '{"effectiveModelContextWindow": 1000000}'))
        con.execute("insert into local_runtime_turn_ingress values (?,?,?,?,?,?)",
                    ("turn-" + sid, sid, "failed", now - 900000, died, "{}"))
        con.execute("insert into local_runtime_session_agent_state values (?,?,?)",
                    (sid, "failed", died))
        con.execute("insert into local_runtime_token_usage values (?,?,?,?,?,?)",
                    (sid, died, 500000, 1000, 10000, 0))
        con.execute("insert into local_runtime_message_rows "
                    "(session_id, role, created_at_ms, data_json) values (?,?,?,?)",
                    (sid, "user", now - 3600000,
                     json.dumps({"msg_content": "Сделай задачу нитки"},
                                ensure_ascii=False, separators=(",", ":"))))
        con.commit()
    finally:
        con.close()
    return died


def write_switch_time(area: pathlib.Path, at_ms: int) -> None:
    """Метка последней смены входа — как её пишет переключатель."""
    (area / "profile.json").write_text(
        json.dumps({"project": "test", "switched_at_ms": int(at_ms)},
                   ensure_ascii=False),
        encoding="utf-8")


class AuthSwitchTest(unittest.TestCase):
    """Сторож знает смену входа и говорит по факту."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.area = make_area(self.root)
        self.watcher = _watcher()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _verdict(self, sid: str = "sess-1"):
        con = core.connect(core.area_db(self.area))
        try:
            sess = (self.watcher.sessions_of(self.area) or [{}])[0]
            self.assertEqual(sess.get("session_id"), sid, "сессия не прочитана")
            return self.watcher.classify({"dir": str(self.area), "slug": "test"},
                                         sess, con)
        finally:
            if con:
                con.close()

    # ── 1) отпечаток 50112 ───────────────────────────────────────────
    def test_the_50112_fingerprint_is_known(self) -> None:
        """Ход, прерванный сменой входа, — это «смена аккаунта», а не загадка."""
        add_session(self.area, "sess-1", error_code=50112,
                    error_message="Authentication session changed.")
        verdict = self._verdict()
        self.assertEqual(verdict["verdict"], "смена аккаунта")
        reason = verdict["reason"]
        # ⚠️ Причина названа верно: прерван **turn**, а не потерянный контекст.
        self.assertIn("прерванный turn", reason)
        self.assertNotIn("контекст потерян", reason)
        self.assertNotIn("потеря контекста", reason)

    def test_the_fingerprint_is_recognized_by_the_text_too(self) -> None:
        """Код может не прийти — текст «Authentication session changed.» тоже."""
        add_session(self.area, "sess-1", error_message="Authentication session changed.")
        verdict = self._verdict()
        self.assertEqual(verdict["verdict"], "смена аккаунта")

    # ── 2) временное окно смерти ─────────────────────────────────────
    def test_a_death_before_the_last_switch_belongs_to_the_previous_one(self) -> None:
        """Ошибка, пришедшая **после** следующей подмены, относится к прежней."""
        now = int(time.time() * 1000)
        died = now - 600000
        add_session(self.area, "sess-1", error_code=50112, died_at_ms=died)
        write_switch_time(self.area, now)          # смена была ПОСЛЕ смерти
        verdict = self._verdict()
        self.assertEqual(verdict["verdict"], "смена аккаунта")
        self.assertTrue(verdict["auth_switch"]["previous_switch"])
        self.assertIn("смена была раньше", verdict["reason"])

    def test_a_death_after_the_switch_belongs_to_it(self) -> None:
        """Смерть после смены — от этой смены."""
        now = int(time.time() * 1000)
        died = now - 60000
        add_session(self.area, "sess-1", error_code=50112, died_at_ms=died)
        write_switch_time(self.area, now - 600000)   # смена была ДО смерти
        verdict = self._verdict()
        self.assertEqual(verdict["verdict"], "смена аккаунта")
        self.assertFalse(verdict["auth_switch"]["previous_switch"])
        self.assertNotIn("смена была раньше", verdict["reason"])

    # ── 3) «отправлено» ≠ «готово» ───────────────────────────────────
    def test_the_revive_is_confirmed_by_the_answer(self) -> None:
        """Ответ агента пришёл — продолжение состоялось."""
        now = int(time.time())
        note = self.watcher.revive_confirmation(
            {"last_msg_id": 42}, {"msg_id": 41, "at": now})
        self.assertEqual(note, "подтверждено ответом")

    def test_no_answer_in_time_is_reported_honestly(self) -> None:
        """Ответа нет долго — говорим честно, что продолжение не подтверждено."""
        now = int(time.time())
        note = self.watcher.revive_confirmation(
            {"last_msg_id": 41},
            {"msg_id": 41, "at": now - self.watcher.REVIVE_CONFIRM_WAIT - 10})
        self.assertEqual(note, "ответа нет")

    def test_while_waiting_it_says_nothing(self) -> None:
        """Пока ответа нет и срок не вышел — не выдумываем результат."""
        now = int(time.time())
        note = self.watcher.revive_confirmation(
            {"last_msg_id": 41}, {"msg_id": 41, "at": now})
        self.assertEqual(note, "")


class FakeProc:
    """Процесс `mcode exec`, который «пошёл»."""

    pid = 4242

    def poll(self):
        return None


class AuthSwitchRouteTest(unittest.TestCase):
    """Маршрут вердикта «смена аккаунта»: продолжаем, а не считаем падением кода."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.area_dir = make_area(self.root)
        self.watcher = _watcher()
        self.sent: list[str] = []
        self.reports: list[tuple] = []
        self.logs: list[str] = []
        watcher = self.watcher

        def fake_run(args, area_dir, timeout=300, background=False, logfile=None,
                     stdin_text="", **kwargs):
            # Текст запроса уходит через stdin (живой случай 30.11): в argv
            # его больше нет — собираем строку из обоих источников.
            self.sent.append(" ".join([str(a) for a in args]
                                      + ([stdin_text] if stdin_text else [])))
            return FakeProc()

        watcher.core.mcode_run = fake_run
        watcher.core.log = lambda msg, *a, **k: self.logs.append(str(msg))
        watcher.core.report = lambda level, kind, text, area="": self.reports.append(
            (level, kind, text))
        watcher.core.refresh_env = lambda: {}
        # Лекарка команд — во временный каталог: живое состояние машины не трогаем.
        watcher.core.SESSION_SENDS_STATE = self.root / "sends.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_the_session_is_continued_not_reported_as_a_crash(self) -> None:
        """Ход прерван сменой входа ⇒ «Продолжай», и **без** отчёта о падении.

        ⚠️ Иначе «Управляющий» будет чинить код программы, который цел: причина
        (смена входа) понятна.
        """
        add_session(self.area_dir, "sess-1", error_code=50112,
                    error_message="Authentication session changed.")
        area = {"slug": "test", "dir": self.area_dir,
                "folder": str(self.area_dir), "title": "ТЕСТ", "autoheal": True}
        state: dict = {}
        verdicts = self.watcher.survey(area, state)
        by_id = {v["session_id"]: v for v in verdicts}
        self.assertEqual((by_id.get("sess-1") or {}).get("verdict"),
                         "смена аккаунта")
        actions = self.watcher.act(area, verdicts, state)
        self.assertTrue(self.sent, "сессию после смены входа не продолжили")
        self.assertIn("Продолжай", self.sent[-1])
        # и никакого «падения программы»: причина понятна
        crashes = [item for item in self.reports if item[1] == "crash"]
        self.assertEqual(crashes, [], "смена входа не должна выглядеть падением кода")
        # и мы ждём ответа агента («отправлено» ≠ «готово»)
        self.assertIn("sess-1", state.get("revive_pending") or {})


if __name__ == "__main__":
    unittest.main()
