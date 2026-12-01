# -*- coding: utf-8 -*-
"""Приёмка: переключатель режима запуска агента (промт КАРМАНА #283).

Запуск: python tools/minimax-project-areas/test_launch_modes.py

Заказ владельца (30.11, голосом): «один десктоп и много сессий — переключатель,
замер памяти, круговорот». Три способа запустить агента уже были в экосистеме —
их свели в один переключатель:

1. **свой десктоп** — `mcode-project-start.ps1 -Project <слаг>`;
2. **вкладка внутри «МиниГена»** — чат с агентом в окне программы;
3. **вовсе без окна** — `mcode exec` из командной строки.

Проверяем:

1. **словарь режимов — один** на программу и демонов (иначе окно, мост и
   журнал будут говорить о разном);
2. **выбор живёт на машине**: режим области — в машинном конфиге областей,
   режим по умолчанию — в настройках программы; в публичный репозиторий
   **ни то, ни другое не едет** (канон владельца 27.11);
3. **реестр запусков помнит режим** — иначе не понять, кто работает;
4. **один агент — одна сессия**: новый режим правило не нарушает;
5. **смена режима — один порядок**: сначала остановить прежнее, потом поднять
   новое (иначе прежний десктоп останется жить в фоне и есть память).
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
BRIDGE = REPO / "tools" / "minigen-gui" / "bridge"
for path in (str(HERE), str(BRIDGE)):
    if path not in sys.path:
        sys.path.insert(0, path)

#: демоны берём из репозитория, а не с машины (приёмка должна быть честной)
os.environ["MINIGEN_DAEMON_DIR"] = str(HERE)

import minigen_agent_chats as agent_chats  # noqa: E402
import minigen_launch as launch  # noqa: E402
import minigen_state as state  # noqa: E402


class LaunchModesTest(unittest.TestCase):
    """Переключатель режима запуска агента."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self._old_chats = agent_chats.CHATS_FILE
        self._old_settings = os.environ.get("MINIGEN_TEST_SETTINGS")
        agent_chats.CHATS_FILE = self.root / "agent-chats.json"
        os.environ["MINIGEN_TEST_SETTINGS"] = str(self.root / "settings.json")
        # ⚠️ Настройки программы — **тоже** машинный файл: без подмены приёмка
        # читала бы настройки **живой машины** и зависела от режима по
        # умолчанию, который владелец меняет в окне (живой случай 01.12: на
        # машине режим по умолчанию — «вкладка», и проверка «прежний десктоп
        # останавливается» падала, хотя код был в порядке).
        self._old_settings_file = state.SETTINGS_FILE
        state.SETTINGS_FILE = self.root / "settings.json"
        # ⚠️ И конфиг областей — машинный файл: без подмены приёмка читала бы
        # режимы **живой машины** (там у «Идеи» свой режим) и ждала бы прежнего
        # режима, которого на живой машине уже нет.
        self._old_config = state.load_daemons()["core"].CONFIG
        state.load_daemons()["core"].CONFIG = self.root / "mcode-project-areas.json"
        (self.root / "mcode-project-areas.json").write_text(json.dumps({
            "projects": [{"slug": "ideas", "title": "Идеи", "folder": "D:/ideas"}]
        }, ensure_ascii=False), encoding="utf-8")

    def tearDown(self) -> None:
        agent_chats.CHATS_FILE = self._old_chats
        state.SETTINGS_FILE = self._old_settings_file
        state.load_daemons()["core"].CONFIG = self._old_config
        if self._old_settings is None:
            os.environ.pop("MINIGEN_TEST_SETTINGS", None)
        else:
            os.environ["MINIGEN_TEST_SETTINGS"] = self._old_settings
        self.tmp.cleanup()

    # ────────────────────────────────────────────── 1. словарь один

    def test_three_modes_and_no_more(self) -> None:
        self.assertEqual(tuple(agent_chats.MODES), ("desktop", "tab", "headless"))

    def test_the_switcher_uses_the_same_dictionary(self) -> None:
        self.assertEqual(tuple(launch.MODES), tuple(agent_chats.MODES))
        self.assertEqual(launch.normalize_mode("TAB"), "tab")
        self.assertEqual(launch.normalize_mode(""), launch.DEFAULT_MODE)
        self.assertEqual(launch.mode_title("headless"),
                         agent_chats.mode_title("headless"))

    # ────────────────────────────────────────────── 2. выбор живёт на машине

    def test_the_area_mode_is_written_to_the_machine_config(self) -> None:
        """Режим области — поле `launch` в машинном конфиге областей."""
        import minigen_state as state
        config = self.root / "mcode-project-areas.json"
        config.write_text(json.dumps({
            "projects": [{"slug": "ideas", "title": "Идеи", "folder": "D:/ideas"}]
        }, ensure_ascii=False), encoding="utf-8")
        old = state.load_daemons()["core"].CONFIG
        state.load_daemons()["core"].CONFIG = config
        try:
            result = launch.set_area_mode("ideas", "tab")
            self.assertTrue(result.get("ok"), result)
            saved = json.loads(config.read_text(encoding="utf-8"))
            self.assertEqual(saved["projects"][0]["launch"], "tab")
            # пустой режим — «по умолчанию»: поле убирается
            launch.set_area_mode("ideas", "")
            saved = json.loads(config.read_text(encoding="utf-8"))
            self.assertNotIn("launch", saved["projects"][0])
            # неизвестный режим — отказ, а не «как получится»
            self.assertIn("error", launch.set_area_mode("ideas", "телепат"))
        finally:
            state.load_daemons()["core"].CONFIG = old

    def test_the_machine_config_is_not_in_the_repository(self) -> None:
        """⚠️ Области — настройка машины: в публичный репозиторий она не едет."""
        tracked = subprocess.run(
            ["git", "-C", str(REPO), "ls-files", "--cached"],
            capture_output=True, text=True, timeout=60)
        names = {line.strip().rsplit("/", 1)[-1]
                 for line in (tracked.stdout or "").splitlines()}
        self.assertNotIn("mcode-project-areas.json", names)
        self.assertNotIn("agent-chats.json", names)

    def test_the_default_mode_is_a_machine_setting(self) -> None:
        """Режим по умолчанию — в настройках программы (то же: только машина)."""
        import minigen_state as state
        old_file = state.SETTINGS_FILE
        state.SETTINGS_FILE = self.root / "settings.json"
        try:
            result = launch.set_default_mode("headless")
            self.assertTrue(result.get("ok"), result)
            saved = json.loads(state.SETTINGS_FILE.read_text(encoding="utf-8"))
            self.assertEqual(saved["agentLaunchMode"], "headless")
            self.assertEqual(launch.default_mode(), "headless")
        finally:
            state.SETTINGS_FILE = old_file

    # ────────────────────────────────────────────── 3. реестр помнит режим

    def test_the_registry_remembers_the_mode(self) -> None:
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="headless")
        items = agent_chats.load()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["mode"], "headless")
        self.assertEqual(agent_chats.mode_of(items[0]), "headless")

    def test_an_old_record_is_a_tab(self) -> None:
        """Записи до переключателя — это вкладки в «МиниГене»."""
        agent_chats.CHATS_FILE.write_text(json.dumps({
            "chats": [{"key": "agent:ideas", "slug": "ideas", "area": "ideas"}]
        }, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(agent_chats.mode_of(agent_chats.load()[0]), "tab")

    def test_the_registry_survives_a_restart(self) -> None:
        """Реестр на диске: программу перезапустили — режим и область на месте."""
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        agent_chats.set_runtime("ideas", session_id="sess-1")
        again = agent_chats.get(agent_chats.key_of("ideas"))
        self.assertIsNotNone(again)
        self.assertEqual(again.get("mode"), "tab")
        self.assertEqual(again.get("session_id"), "sess-1")

    # ────────────────────────────────────────────── 4. один агент — одна сессия

    def test_one_agent_one_session(self) -> None:
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        self.assertEqual(len(agent_chats.load()), 1)

    def test_a_new_mode_does_not_break_the_rule(self) -> None:
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="desktop")
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="headless")
        items = agent_chats.load()
        self.assertEqual(len(items), 1, "у агента две сессии — так нельзя")
        self.assertEqual(items[0]["mode"], "headless")

    # ────────────────────────────────────────────── 5. порядок смены режима

    def test_the_previous_desktop_is_stopped_before_the_new_one_starts(self) -> None:
        """⚠️ «Не плодить лишние процессы»: прежний десктоп — остановить."""
        order: list[str] = []

        def fake_stop(core, mods, slug):
            order.append("stop")
            return {"ok": True}

        def fake_start(core, mods, slug):
            order.append("start")
            return {"ok": True}

        old_stop, old_start = launch.stop_desktop, launch.start_desktop
        launch.stop_desktop = fake_stop
        launch.start_desktop = fake_start
        try:
            result = launch.apply_mode(_FakeCore(), {}, "ideas", "desktop")
        finally:
            launch.stop_desktop, launch.start_desktop = old_stop, old_start
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(order, ["stop", "start"])

    def test_switching_away_from_a_desktop_stops_it(self) -> None:
        """Десктоп → вкладка: десктоп закрывается, вкладка открывается."""
        order: list[str] = []
        old_stop = launch.stop_desktop
        old_start = launch.start_tab
        launch.stop_desktop = lambda core, mods, slug: order.append("stop") or {"ok": True}
        launch.start_tab = lambda core, mods, slug, **kwargs: (
            order.append("start") or {"ok": True, "key": "agent:ideas"})
        try:
            launch.apply_mode(_FakeCore(), {}, "ideas", "tab")
        finally:
            launch.stop_desktop, launch.start_tab = old_stop, old_start
        self.assertEqual(order, ["stop", "start"])

    def test_the_history_of_the_agent_is_not_touched(self) -> None:
        """Переписка и ожидание при смене режима остаются на диске."""
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        old_stop = launch.stop_desktop
        old_start = launch.start_tab
        launch.stop_desktop = lambda core, mods, slug: {"ok": True}
        launch.start_tab = lambda core, mods, slug, **kwargs: {"ok": True}
        try:
            launch.apply_mode(_FakeCore(), {}, "ideas", "desktop")
        finally:
            launch.stop_desktop, launch.start_tab = old_stop, old_start
        items = agent_chats.load()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["area"], "ideas")


class _FakeCore:
    """Ядро для приёмки: ничего не делает, только пишет в журнал."""

    BIN = pathlib.Path("C:/nowhere")
    AREAS_ROOT = pathlib.Path("C:/nowhere")
    MCODE = "mcode"

    def areas(self) -> list:
        return [{"slug": "ideas", "title": "Идеи", "folder": "D:/ideas",
                 "dir": pathlib.Path("C:/nowhere/p-ideas")}]

    def log(self, message: str) -> None:
        self.messages.append(message)

    def refresh_env(self) -> dict:
        return {}

    def area_env(self, area_dir) -> dict:
        return {}


if __name__ == "__main__":
    unittest.main()
