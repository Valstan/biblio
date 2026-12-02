# -*- coding: utf-8 -*-
"""Приёмка: нитка агента (флот-промт) — не сессия Управляющего (живой случай 02.12.2026).

Живой случай (02.12.2026, 10:25–13:20, область «Матрица РМЗ», PC79):

- нитка флота `mvs_f5f7a0e9…` (промт КАРМАНА #637, полоса 1) работала с 10:26;
  в 10:59 лечащий **сменил вход** области (новый токен на 361 мин) — и ход,
  начатый со **старым** токеном, упал: `50112 invalid access token`;
- лечащий отписался: «аккаунт обновлён — в сессии ничего не писали
  (**продолжит сторож сессий**)»; карусель отписалась: «ход сессии упал …
  **жду, пока поднимет сторож сессий**» (07:09);
- а сторож сессий её **не поднимал**: заголовок нитки флота начинается с
  «ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #637…» ⇒ тот же маркер, что и у
  meta-сессии Управляющего ⇒ вердикт «управляющий» ⇒ «автомат её не трогает»;
  ⇒ **тупик**: лечащий ждёт сторож, сторож ждёт, карусель ждёт. Полосы 1 и 2
  стояли с 10:59, за #637 в очереди ждали #677 и #687.

Что проверяем:

- **(а)** флот-промт — **не** сессия Управляющего (и по заголовку, и по агенту);
- **(б)** meta-сессия Управляющего — **по-прежнему** Управляющий (правка не должна
  сломать защиту «автомат её не трогает»);
- **(в)** живой случай: вердикт сторожа по нитке флота, упавшей с 50112 после
  смены входа, — «смена аккаунта» (а не «управляющий») ⇒ сторож её продолжит
  («Продолжай»), как и ждут лечащий и карусель;
- **(г)** приёмка **падает на непочиненном коде**: правка вырезается из
  исходников — и дефект возвращается (вердикт снова «управляющий»).

Запуск: python tools/minimax-project-areas/test_fleet_prompt_not_manager.py
"""
from __future__ import annotations

import importlib.util
import pathlib
import sqlite3
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

SCHEMA = """
create table if not exists local_runtime_sessions (
  session_id text primary key, status text, archived integer default 0,
  session_kind text, title text, workspace_dir text, created_at_ms integer,
  updated_at_ms integer, error_code integer, error_message text,
  extra_data_json text, purpose text, agent_name text, record_json text);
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

#: Заголовок нитки **флота** (живой случай 02.12.2026).
FLEET_TITLE = ("ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #637, полоса 1 "
                "«Матрица РМЗ». Полоса 1: «Матрица РМЗ».")
#: Заголовок **meta-сессии Управляющего** (её работа — надзор за областью).
META_TITLE = ("ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — надзор за областью brain2 "
              "(перенос сессии после сжатий контекста) — тело паспорта в файле")
#: Сессия планировщика Мозга (`purpose=cron:mavis:…`) — тоже Управляющий.
CRON_PURPOSE = "cron:mavis:brain2:night"

SID = "mvs_f5f7a0e9f17847748ac35fa4c9dce00d"


def _load(name: str, path: pathlib.Path):
    """Модуль из файла (у сторожа имя с дефисом — обычный импорт не годится)."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _core_without_fix():
    """Ядро с **вырезанной** правкой — как было до 02.12.2026."""
    text = (HERE / "minigen_core.py").read_text(encoding="utf-8")
    for cut in ("    if is_fleet_lane_title(title):\n        return False\n",
                "    if is_fleet_lane_title(blob):\n        return False\n"):
        assert cut in text, "якорь правки не найден"
        text = text.replace(cut, "")
    path = pathlib.Path(tempfile.mkdtemp(prefix="fleet-unfixed-")) / "minigen_core.py"
    path.write_text(text, encoding="utf-8")
    return _load("minigen_core_unfixed", path)


def _make_area(root: pathlib.Path) -> tuple[dict, sqlite3.Connection]:
    """Область с базой рантайма: нитка флота, упавшая с 50112 (живой случай)."""
    area_dir = root / "area"
    area_dir.mkdir(parents=True, exist_ok=True)
    db_path = area_dir / "runtime.sqlite"
    con = sqlite3.connect(str(db_path))
    con.executescript(SCHEMA)
    now = 1796195952000
    con.execute(
        "insert into local_runtime_sessions (session_id, status, archived, session_kind,"
        " title, workspace_dir, created_at_ms, updated_at_ms, error_code, error_message,"
        " purpose, agent_name) values (?,?,?,?,?,?,?,?,?,?,?,?)",
        (SID, "error", 0, "conversation", FLEET_TITLE, "", now, now, 50112,
         "invalid access token", None, "mavis"))
    con.execute(
        "insert into local_runtime_turn_ingress (turn_id, session_id, status,"
        " accepted_at_ms, completed_at_ms, input_json) values (?,?,?,?,?,?)",
        ("turn-fleet-1", SID, "failed", now, now + 1000, ""))
    con.execute(
        "insert into local_runtime_message_rows (session_id, role, created_at_ms, data_json)"
        " values (?,?,?,?)",
        (SID, "user", now, '{"text": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #637"}'))
    con.commit()
    area = {"slug": "matricarmz", "dir": str(area_dir), "folder": str(area_dir),
            "name": "Матрица РМЗ", "compact_limit": 0}
    return area, con


def _session(area: dict, con) -> dict:
    """Сессия из базы — как её собирает сторож."""
    row = con.execute(
        "select session_id, status, archived, session_kind, title, workspace_dir,"
        " created_at_ms, updated_at_ms, error_code, error_message, purpose, agent_name"
        " from local_runtime_sessions where session_id = ?", (SID,)).fetchone()
    keys = ("session_id", "status", "archived", "kind", "title", "workspace_dir",
            "created_at_ms", "updated_at_ms", "error_code", "error_message",
            "purpose", "agent_name")
    sess = dict(zip(keys, row))
    sess["extra"] = {}
    return sess


def _watcher_with(core_module):
    """Сторож, работающий на указанном ядре (для прогона «без правки»)."""
    saved = sys.modules.get("minigen_core")
    sys.modules["minigen_core"] = core_module
    try:
        return _load("watcher_fleet_under_test", HERE / "minimax-sessionwatch.py")
    finally:
        if saved is not None:
            sys.modules["minigen_core"] = saved


class FleetPromptNotManagerTest(unittest.TestCase):
    """Нитка агента — обычная сессия, а не «сессия Управляющего»."""

    def test_fleet_prompt_is_not_manager(self) -> None:
        """(а) Флот-промт — не Управляющий (ни по заголовку, ни по агенту)."""
        core = _load("minigen_core", HERE / "minigen_core.py")
        sess = {"session_id": SID, "title": FLEET_TITLE, "agent_name": "mavis",
                "purpose": None}
        self.assertFalse(core.is_manager_title(FLEET_TITLE),
                         "флот-промт не должен считаться заголовком Управляющего")
        self.assertFalse(core.is_manager_session(sess),
                         "нитка агента не должна считаться сессией Управляющего")

    def test_manager_session_is_still_protected(self) -> None:
        """(б) Meta-сессия Управляющего — по-прежнему Управляющий."""
        core = _load("minigen_core", HERE / "minigen_core.py")
        meta = {"session_id": "mvs_meta00001", "title": META_TITLE,
                "agent_name": "mavis", "purpose": None}
        self.assertTrue(core.is_manager_title(META_TITLE),
                        "meta-сессия Управляющего должна остаться под защитой")
        self.assertTrue(core.is_manager_session(meta),
                        "meta-сессия Управляющего должна остаться под защитой")
        cron = {"session_id": "mvs_cron000001", "title": "Ночная смена — супервизор",
                "agent_name": "", "purpose": CRON_PURPOSE}
        self.assertTrue(core.is_manager_session(cron),
                        "сессия планировщика Мозга должна остаться Управляющим")
        # ⚠️ Одного «промт КАРМАНА» мало: сессия Управляющего тоже выполняет
        # промты из КАРМАНА (приёмка водителя сессий) ⇒ отсекать надо по обоим
        # признакам (промт + полоса).
        karman = {"session_id": "mvs_mgr17200001",
                  "title": "ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА 172",
                  "agent_name": "mavis", "purpose": None}
        self.assertTrue(core.is_manager_title(karman["title"]),
                        "сессия Управляющего с промтом из КАРМАНА — не флот")
        self.assertTrue(core.is_manager_session(karman),
                        "сессия Управляющего с промтом из КАРМАНА — не флот")

    def test_live_case_verdict_is_auth_switch(self) -> None:
        """(в) Живой случай: вердикт нитки флота с 50112 — «смена аккаунта»."""
        core = _load("minigen_core", HERE / "minigen_core.py")
        with tempfile.TemporaryDirectory() as tmp:
            area, con = _make_area(pathlib.Path(tmp))
            try:
                watcher = _watcher_with(core)
                sess = _session(area, con)
                verdict = watcher.classify(area, sess, con, {})
                self.assertNotEqual(verdict.get("verdict"), "управляющий",
                                     "нитка флота не должна прятаться от автомата")
                self.assertEqual(verdict.get("verdict"), "смена аккаунта",
                                 "ожидался вердикт «смена аккаунта», а не %r"
                                 % verdict.get("verdict"))
            finally:
                con.close()

    def test_unfixed_code_hides_the_fleet_session(self) -> None:
        """(г) На непочиненном коде дефект возвращается."""
        unfixed = _core_without_fix()
        sess = {"session_id": SID, "title": FLEET_TITLE, "agent_name": "mavis",
                "purpose": None}
        self.assertTrue(unfixed.is_manager_session(sess),
                        "без правки нитка флота снова считается Управляющим")
        with tempfile.TemporaryDirectory() as tmp:
            area, con = _make_area(pathlib.Path(tmp))
            try:
                watcher = _watcher_with(unfixed)
                sess = _session(area, con)
                verdict = watcher.classify(area, sess, con, {})
                self.assertEqual(verdict.get("verdict"), "управляющий",
                                 "без правки вердикт снова «управляющий» — "
                                 "дефект вернулся")
            finally:
                con.close()


if __name__ == "__main__":
    unittest.main()
