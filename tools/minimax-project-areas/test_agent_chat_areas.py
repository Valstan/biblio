# -*- coding: utf-8 -*-
"""Приёмка: область агента **без своего десктопа** — под присмотром лечащего.

Запуск: python tools/minimax-project-areas/test_agent_chat_areas.py

Живой случай 29.11: агент «Идеи» работает **внутри** «МиниГена» — своего
десктопа у него нет ⇒ её область не считалась «запущенной» ⇒ лечащий её не
смотрел ⇒ токен протух (8 ч) ⇒ чат отдавал «вендор ответил 401: invalid access
token».

Промт КАРМАНА #283 расширил это на **все** режимы запуска без десктопа:
вкладка в «МиниГене» и вовсе без окна. Правило «работает = идёт работа»
стало частью `core.running_areas()` — **одного** ответа на вопрос «какие
области работают» (механику нельзя дублировать, урок 17.11).

Решение владельца 18.11 («незапущенные области не смотрим») остаётся в силе:
смотрим **те** незапущенные области, где агент **реально работает**.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import minigen_core as core  # noqa: E402


def _module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _now_ms() -> int:
    return int(time.time() * 1000)


class AgentChatAreasTest(unittest.TestCase):
    """Реестр запусков агентов ⇒ области под присмотром."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self._old_file = core.AGENT_CHATS_FILE
        self.chats_file = self.root / "agent-chats.json"
        core.AGENT_CHATS_FILE = self.chats_file
        # кэш «какие области работают» — сбросим, иначе приёмка читала бы
        # ответ предыдущего теста
        self._old_cache = dict(core._RUNNING_CACHE)
        core._RUNNING_CACHE["ts"] = 0.0
        core._RUNNING_CACHE["set"] = set()

    def tearDown(self) -> None:
        core.AGENT_CHATS_FILE = self._old_file
        core._RUNNING_CACHE.update(self._old_cache)
        self.tmp.cleanup()

    def _write(self, payload: dict) -> None:
        self.chats_file.write_text(json.dumps(payload, ensure_ascii=False),
                                   encoding="utf-8")

    def _run(self, **fields) -> dict:
        """Запись реестра живого запуска (пульс — свежий)."""
        item = {"key": "agent:ideas", "slug": "ideas", "area": "ideas",
                "mode": "tab", "seen_at": _now_ms()}
        item.update(fields)
        return item

    def test_no_chats_no_areas(self) -> None:
        self._write({"chats": []})
        self.assertEqual(core.agent_run_areas(), set())

    def test_the_area_of_a_running_agent_is_read(self) -> None:
        self._write({"chats": [self._run(), self._run(key="agent:other",
                                                      slug="other",
                                                      area="other")]})
        self.assertEqual(core.agent_run_areas(), {"ideas", "other"})

    def test_a_broken_registry_is_not_a_crash(self) -> None:
        self.chats_file.write_text("{не json", encoding="utf-8")
        self.assertEqual(core.agent_run_areas(), set())

    def test_a_stale_run_is_not_working(self) -> None:
        """Запись без свежего пульса — не «работает»: программы давно нет."""
        old = _now_ms() - (core.AGENT_RUN_TTL_S + 60) * 1000
        self._write({"chats": [self._run(seen_at=old)]})
        self.assertEqual(core.agent_run_areas(), set())

    def test_a_desktop_run_is_not_counted_twice(self) -> None:
        """Свой десктоп видит перечисление процессов — второй раз не считаем."""
        self._write({"chats": [self._run(mode="desktop")]})
        self.assertEqual(core.agent_run_areas(), set())

    def test_running_areas_includes_the_agent_without_a_desktop(self) -> None:
        """«Работает» = «идёт работа»: область агента — в общем списке."""
        self._write({"chats": [self._run()]})
        self.assertIn("p-ideas", core.running_areas())

    def test_the_healer_watches_the_agents_areas(self) -> None:
        """Область агента попадает в список лечащихся — **без своего десктопа**."""
        self._write({"chats": [self._run()]})
        heal = _module("autheal_under_test", HERE / "minimax-autheal.py")
        area = {"slug": "ideas", "title": "Идеи", "folder": "", "karman": "ideas",
                "autoheal": True, "dir": self.root / "p-ideas"}
        (self.root / "p-ideas").mkdir(parents=True, exist_ok=True)
        heal.all_areas = lambda: [area]
        # Ни одного десктопа не запущено — агент работает внутри «МиниГена».
        heal.load_switch = lambda: type("S", (), {
            "running_areas": staticmethod(lambda: set())})()
        watched = [a["slug"] for a in heal.healable_areas()]
        self.assertIn("ideas", watched,
                      "область агента вне «запущенных» ⇒ её токен протухнет, "
                      "и чат отдаст 401")

    def test_the_healer_uses_one_list_of_running_areas(self) -> None:
        """⚠️ Механика одна: лечащий берёт `core.running_areas()`, а не свой список."""
        heal = _module("autheal_under_test2", HERE / "minimax-autheal.py")
        text = (HERE / "minimax-autheal.py").read_text(encoding="utf-8")
        self.assertIn("core.running_areas()", text)
        # отдельного списка «области агентов» больше нет
        self.assertNotIn("agent_chat_areas", text)
        self.assertTrue(hasattr(heal, "healable_areas"))


if __name__ == "__main__":
    unittest.main()
