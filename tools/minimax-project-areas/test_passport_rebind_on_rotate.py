# -*- coding: utf-8 -*-
"""Приёмка: перенос нитки перепривязывает паспорт на новую сессию.

Живой случай 02.12.2026 (ротация Управляющего, 00:51): ротация сработала —
журнал, архив старой сессии, новая сессия с брифом, — но в реестре паспортов
(`thread-passports.json`) у надзора остался **старый** `session_id`: паспорт
сохраняется **до** открытия новой сессии, и после переноса его никто не
перезаписывает. Проверка доказательств ротации («новый session_id в паспорте
manager::brain2») на этом спотыкалась, а восстановление нитки
(`thread_passport.py`) указывало на **архивную** сессию.

Что проверяем:

- **(а)** после переноса нитки паспорт в реестре указывает на **новую** сессию;
- **(б)** содержимое паспорта не потеряно: «что сделано» и «что осталось» —
  те же, что до переноса (работа нитки от переноса не меняется);
- **(в)** отпечаток надзора пересчитан — он указывает на ту же новую сессию;
- **(г)** приёмка **падает на непочиненном коде**: с вырезанной перепривязкой
  паспорт остаётся со старой сессией (дефект воспроизводится) — значит
  проверка ловит **этот** дефект, а не что-нибудь сбоку.

Запуск: python3 tools/minimax-project-areas/test_passport_rebind_on_rotate.py
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import minigen_core as core  # noqa: E402
WATCHER = HERE / "minimax-sessionwatch.py"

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

OLD_ID = "mvs_old1111111111111111111111111111"
NEW_ID = "mvs_new2222222222222222222222222222"
MANAGER_TITLE = core.MANAGER_MARKERS[0] + " — надзор за область test"

#: Начало и конец блока перепривязки в коде сторожа — по ним делаем
#: «временную правку» (возврат дефекта) для проверки (г).
REBIND_START = "        # ⚠️ Живой случай 02.12.2026: паспорт в реестре остался со **старой**"
REBIND_END = '                            passport.get("thread_id") or "", new_sid[:12]))'


def make_area(root: pathlib.Path) -> pathlib.Path:
    """Область с базой рантайма: одна сессия Управляющего."""
    area = root / "p-test"
    (area / "v2" / "sqlite").mkdir(parents=True, exist_ok=True)
    db = area / "v2" / "sqlite" / "runtime-state.sqlite"
    con = sqlite3.connect(str(db))
    try:
        con.executescript(SCHEMA)
        now = int(time.time() * 1000)
        con.execute("insert into local_runtime_sessions values (?,?,?,?,?,?,?,?,?,?,?)",
                    (OLD_ID, "idle", 0, "conversation", MANAGER_TITLE,
                     str(root), now - 3600000, now - 600000, None, "",
                     '{"effectiveModelContextWindow": 1000000}'))
        con.commit()
    finally:
        con.close()
    return area


def load_watcher(passport_file: pathlib.Path, source: pathlib.Path | None = None):
    """Сторож с паспортами ниток и телом паспорта — во временном каталоге.

    ⚠️ Живая машина не должна узнать про пробу: и реестр, и файлы тела
    паспорта уводим во временный каталог.
    """
    os.environ["MINIGEN_PASSPORTS_FILE"] = str(passport_file)
    os.environ["MINIGEN_PASSPORT_DIR"] = str(passport_file.parent / "passports")
    spec = importlib.util.spec_from_file_location(
        "watcher_rebind_under_test", str(source or WATCHER))
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    return mod


def broken_source(root: pathlib.Path) -> pathlib.Path:
    """Копия кода сторожа **без** перепривязки (возврат дефекта)."""
    text = WATCHER.read_text(encoding="utf-8-sig")
    start = text.find(REBIND_START)
    end = text.find(REBIND_END)
    assert start != -1 and end != -1 and end > start, "блок перепривязки не найден"
    cut = text[:start] + text[end + len(REBIND_END):]
    path = root / "watcher_broken.py"
    path.write_text(cut, encoding="utf-8")
    return path


def run_rotation(watcher, root: pathlib.Path, area_dir: pathlib.Path) -> dict:
    """Прогнать перенос нитки и отдать паспорт из реестра."""
    area = {"slug": "test", "dir": area_dir, "folder": str(root), "title": "ТЕСТ"}
    sess = {"session_id": OLD_ID, "title": MANAGER_TITLE, "kind": "conversation",
            "status": "idle", "workspace_dir": str(root), "archived": False}
    passport = watcher.thread_passport(area, sess)
    passport["done"] = "сделано: проба переноса"
    passport["left"] = "осталось: доделать нитку"

    opened: dict = {}

    def fake_new_session(area_, prompt, force=False, folder="", by_decision=False):
        opened["prompt"] = prompt
        return {"ok": True, "why": "новая сессия пошла"}

    def fake_sessions_of(area_dir_):
        """Сессии области: старая (архивная) и новая — по заголовку запроса."""
        title = ""
        for line in str(opened.get("prompt") or "").splitlines():
            if line.strip():
                title = line.strip()
                break
        return [{"session_id": NEW_ID, "status": "started", "archived": False,
                 "kind": "conversation", "title": title,
                 "workspace_dir": str(root), "updated_at_ms": 0}]

    watcher.new_session = fake_new_session
    watcher.sessions_of = fake_sessions_of
    watcher.wait_closed = lambda area_, sid, timeout=0: True
    watcher.archive_session = lambda area_dir_, sid: {"ok": True, "why": "архивирована"}
    watcher.send_to_session = lambda *a, **kw: {"ok": True, "why": "ход пошёл"}
    watcher.thread.open_prs = lambda folder, branch: []

    decision = {"action": watcher.thread.NEW_SESSION, "source": "Управляющий",
                "reason": "приёмка перепривязки паспорта"}
    verdict = {"verdict": "работает"}
    report = watcher.apply_decision(area, sess, verdict, decision, passport, {})
    registry = watcher.thread.load_passports().get("manager::test") or {}
    return {"report": report, "passport": passport, "registry": registry}


class PassportRebindTest(unittest.TestCase):
    """Перенос нитки перепривязывает паспорт на новую сессию."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.area = make_area(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_the_passport_points_to_the_new_session(self) -> None:
        """(а) Паспорт в реестре указывает на новую сессию."""
        passport_file = self.root / "thread-passports.json"
        watcher = load_watcher(passport_file)
        out = run_rotation(watcher, self.root, self.area)
        registry = out["registry"]
        self.assertTrue(out["report"].get("ok"), out["report"])
        self.assertEqual(registry.get("session_id"), NEW_ID,
                         "паспорт должен указывать на новую сессию: %s" % registry)
        steps = out["report"].get("steps") or []
        self.assertTrue(any("passport_rebound" in str(s) for s in steps),
                        "в отчёте должно быть видно перепривязку: %s" % steps)

    def test_the_content_of_the_passport_survives(self) -> None:
        """(б) «Что сделано» и «что осталось» — те же, что до переноса."""
        passport_file = self.root / "thread-passports.json"
        watcher = load_watcher(passport_file)
        out = run_rotation(watcher, self.root, self.area)
        registry = out["registry"]
        self.assertEqual(registry.get("done"), "сделано: проба переноса")
        self.assertEqual(registry.get("left"), "осталось: доделать нитку")

    def test_the_fingerprint_points_to_the_new_session(self) -> None:
        """(в) Отпечаток надзора пересчитан под новую сессию."""
        passport_file = self.root / "thread-passports.json"
        watcher = load_watcher(passport_file)
        out = run_rotation(watcher, self.root, self.area)
        fingerprint = str(out["registry"].get("fingerprint") or "")
        self.assertIn(NEW_ID, fingerprint,
                      "отпечаток должен указывать на новую сессию: %s" % fingerprint)

    def test_the_check_fails_on_the_unfixed_code(self) -> None:
        """(г) Без перепривязки дефект воспроизводится — проверка его ловит."""
        passport_file = self.root / "thread-passports.json"
        source = broken_source(self.root)
        watcher = load_watcher(passport_file, source=source)
        out = run_rotation(watcher, self.root, self.area)
        self.assertEqual(out["registry"].get("session_id"), OLD_ID,
                         "на непочиненном коде паспорт остаётся со старой сессией — "
                         "значит проверка ловит именно этот дефект")


if __name__ == "__main__":
    unittest.main(verbosity=2)
