# -*- coding: utf-8 -*-
"""Приёмка: область агента внутри «МиниГена» — под присмотром лечащего.

Запуск: python tools/minimax-project-areas/test_agent_chat_areas.py

Живой случай 29.11: агент «Идеи» работает **внутри** «МиниГена» — своего
десктопа у него нет ⇒ её область не считалась «запущенной» ⇒ лечащий её не
смотрел ⇒ токен протух (8 ч) ⇒ чат отдавал «вендор ответил 401: invalid access
token».

Решение владельца 18.11 («незапущенные области не смотрим») остаётся в силе:
смотрим **те** незапущенные области, где агент **реально работает** — они
перечислены в реестре агентских чатов программы.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import minigen_core as core  # noqa: E402


def _module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class AgentChatAreasTest(unittest.TestCase):
    """Реестр агентских чатов ⇒ области под присмотром."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self._old_file = core.AGENT_CHATS_FILE
        self.chats_file = self.root / "agent-chats.json"
        core.AGENT_CHATS_FILE = self.chats_file

    def tearDown(self) -> None:
        core.AGENT_CHATS_FILE = self._old_file
        self.tmp.cleanup()

    def _write(self, payload: dict) -> None:
        self.chats_file.write_text(json.dumps(payload, ensure_ascii=False),
                                   encoding="utf-8")

    def test_no_chats_no_areas(self) -> None:
        self._write({"chats": []})
        self.assertEqual(core.agent_chat_areas(), set())

    def test_the_area_of_a_running_agent_is_read(self) -> None:
        self._write({"chats": [
            {"key": "agent:ideas", "slug": "ideas", "area": "ideas"},
            {"key": "agent:other", "slug": "other", "area": "other"},
        ]})
        self.assertEqual(core.agent_chat_areas(), {"ideas", "other"})

    def test_a_broken_registry_is_not_a_crash(self) -> None:
        self.chats_file.write_text("{не json", encoding="utf-8")
        self.assertEqual(core.agent_chat_areas(), set())

    def test_the_healer_watches_the_agents_areas(self) -> None:
        """Область агента попадает в список лечащихся — **без своего десктопа**."""
        self._write({"chats": [{"key": "agent:ideas", "area": "ideas"}]})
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


if __name__ == "__main__":
    unittest.main()
