# -*- coding: utf-8 -*-
"""Приёмка: внешний вход в программу — очередь заданий файлом (промт #472).

Запуск: python tools/minimax-project-areas/test_agent_task_queue.py

Промт КАРМАНА #472 (уточнение #471): **внешний вход в программу — файловая
очередь**, а не команда по API, и **ключи `fleet-*` — чужие**.

Что проверяем (пункты «Что сделать» промта):

- **(а) честный откат**: программа не взяла задание ⇒ круг пишет причину в
  журнал и откатывается на режим без окна; задание в файле помечается ошибкой
  (иначе программа потом поднимет лишнюю нитку в дереве круга — два писателя
  на одно дерево, ADR-0011);
- **(б) программа взяла, но нитку не подняла** ⇒ второй нитки круг **не**
  поднимает (жадёт программу): тот же ADR-0011;
- **(в) полоса освобождается**: нитка вкладкой закончилась ⇒ промт проверяется
  (сделан — зачтён, не сделан — вернулся в очередь), а полоса не остаётся
  «занятой» навсегда;
- **(г) ключи `fleet-*` — чужие**: программа открывает **своего** агента
  области (`agent:<слаг>`), запись круга не переписывает и своими агентами её
  не считает; область такой записи лечится лечащим;
- **(д) старый режим** («свой десктоп») на месте и работает.

⚠️ Проверка **живого кода** (не копии): модули берутся из этого репозитория,
машинные файлы подменяются временными (живая машина не должна узнать про
пробу).
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
BRIDGE = REPO / "tools" / "minigen-gui" / "bridge"
CAROUSEL = HERE / "carousel"
for path in (str(HERE), str(BRIDGE), str(CAROUSEL)):
    if path not in sys.path:
        sys.path.insert(0, path)

#: демоны берём из репозитория, а не с машины (приёмка должна быть честной)
os.environ["MINIGEN_DAEMON_DIR"] = str(HERE)

import minigen_agent_chats as agent_chats  # noqa: E402
import minigen_agent_tasks as agent_tasks  # noqa: E402
import minigen_launch as launch  # noqa: E402
import minigen_state as state  # noqa: E402
import minigen_core as core  # noqa: E402

import fleet_launch  # noqa: E402  — из `carousel/` (в sys.path ниже)


def load_module(name: str, path: pathlib.Path):
    """Модуль по пути (имя файла ≠ имя модуля)."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeLaunch:
    """Подмена модуля подъёма нитки (программа недоступна / взяла и не подняла)."""

    def __init__(self, ok: bool = False, error: str = "", claimed: bool = False,
                 task_id: str = "", key: str = "", tab_key: str = "") -> None:
        self.ok = ok
        self.error = error
        self.claimed = claimed
        self.task_id = task_id
        self.key = key
        self.tab_key = tab_key

    def raise_tab(self, area: str = "", repo: str = "", title: str = "",
                  text: str = "", wait: float = 0.0) -> dict:
        if self.ok:
            return {"ok": True, "task_id": self.task_id, "key": self.key,
                    "tab_key": self.tab_key}
        return {"ok": False, "error": self.error, "claimed": self.claimed,
                "task_id": self.task_id}

    def status_of(self, task_id: str) -> str:
        return "done"

    def task_of(self, task_id: str) -> dict:
        return {"id": task_id, "status": "done", "error": ""}

    def unregister(self, area: str) -> None:
        return None


class AgentTaskQueueTest(unittest.TestCase):
    """Внешний вход через файл: подъём нитки, честный откат, чужие ключи."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self._saved: list[tuple] = []

        def patch(obj, name, value):
            self._saved.append((obj, name, getattr(obj, name)))
            setattr(obj, name, value)

        # машинные файлы — во временный каталог
        patch(agent_tasks, "TASKS_FILE", self.root / "agent-tasks.json")
        patch(agent_tasks, "LOCK_FILE", self.root / "agent-tasks.lock")
        patch(fleet_launch, "TASKS_FILE", self.root / "agent-tasks.json")
        patch(fleet_launch, "LOCK_FILE", self.root / "agent-tasks.lock")
        patch(fleet_launch, "AGENT_CHATS_FILE", self.root / "agent-chats.json")
        patch(agent_chats, "CHATS_FILE", self.root / "agent-chats.json")
        patch(core, "AGENT_CHATS_FILE", self.root / "agent-chats.json")
        patch(state, "SETTINGS_FILE", self.root / "settings.json")
        self._patch = patch

        # конфиг областей — во временный каталог
        self.config = self.root / "mcode-project-areas.json"
        self.config.write_text(json.dumps({
            "projects": [{"slug": "ideas", "title": "Идеи", "folder": "D:/ideas"},
                         {"slug": "trener", "title": "Тренер", "folder": "D:/trener"}]
        }, ensure_ascii=False), encoding="utf-8")
        for instance in _core_instances():
            patch(instance, "CONFIG", self.config)
        core._RUNNING_CACHE["ts"] = 0.0

    def tearDown(self) -> None:
        for obj, name, value in self._saved:
            setattr(obj, name, value)
        self._saved = []
        self.tmp.cleanup()

    # ───────────────────────────────────────────── (а) честный откат круга

    def test_the_circle_falls_back_when_the_program_does_not_take_the_task(self) -> None:
        """⚠️ Программы нет ⇒ честный отказ (а не «нитка есть»)."""
        result = fleet_launch.raise_tab("trener", "D:/trener", "t", "текст", wait=1.0)
        self.assertFalse(result.get("ok"), result)
        self.assertTrue(result.get("error"), "причина отказа обязана быть названа")
        self.assertFalse(result.get("claimed"),
                         "программа не взяла задание — откатываться можно")

    def test_the_task_the_circle_dropped_is_marked_failed(self) -> None:
        """⚠️ Задание, которое круг бросил, программа потом не поднимет.

        Иначе в дереве круга окажется вторая нитка — два писателя на одно
        дерево (ADR-0011).
        """
        result = fleet_launch.raise_tab("trener", "D:/trener", "t", "текст", wait=1.0)
        self.assertFalse(result.get("ok"), result)
        tasks = fleet_launch.load_tasks()
        self.assertEqual(len(tasks), 1, "задание должно остаться в файле")
        self.assertEqual(tasks[0].get("status"), "failed")
        self.assertIn("не взяла", str(tasks[0].get("error") or ""))
        self.assertEqual(agent_tasks.pending(), [],
                         "программа не должна взять брошенное задание")

    def test_the_carousel_writes_the_fallback_reason_to_its_log(self) -> None:
        """⚠️ Откат — **не молча**: в журнале сказано, почему."""
        core_mod = load_module("carousel_core_queue_test",
                               CAROUSEL / "matrica-night-carousel.py")
        lines: list[str] = []
        core_mod.log = lines.append
        core_mod.SLOT_GATE = lambda lane: True
        core_mod.fleet_launch = _FakeLaunch(ok=False, error="окна программы нет")
        core_mod.LOG = self.root / "carousel-probe.log"
        core_mod.LOCAL = self.root
        core_mod.launch_mode_of = lambda area: "tab"

        started: dict = {}

        class _FakeProc:
            pid = 4242

            def poll(self):
                return None

        def fake_popen(cmd, **kwargs):
            started["cmd"] = cmd
            return _FakeProc()

        old_popen = core_mod.subprocess.Popen
        core_mod.subprocess.Popen = fake_popen
        try:
            lane = {"n": 1, "slug": "trener", "title": "Тренер",
                    "folder": "D:/trener", "queue": []}
            ls: dict = {}
            ok = core_mod.start_session(lane, "текст задания", ls)
        finally:
            core_mod.subprocess.Popen = old_popen
        self.assertTrue(ok, "нитка должна быть поднята — хоть и без окна")
        self.assertIn("exec", " ".join(started.get("cmd") or []))
        self.assertTrue(any("откатываюсь" in line for line in lines),
                        "в журнале должно быть сказано про откат: %s" % lines)
        self.assertTrue(any("окна программы нет" in line for line in lines),
                        "в журнале должна быть названа причина: %s" % lines)

    # ──────────────────────────── (б) программа взяла, нитку не подняла

    def test_the_circle_does_not_raise_a_second_thread_when_the_program_took_it(self) -> None:
        """⚠️ Вторую нитку в дереве не поднимаем — ждём программу (ADR-0011)."""
        core_mod = load_module("carousel_core_queue_test2",
                               CAROUSEL / "matrica-night-carousel.py")
        lines: list[str] = []
        core_mod.log = lines.append
        core_mod.SLOT_GATE = lambda lane: True
        core_mod.fleet_launch = _FakeLaunch(ok=False, claimed=True,
                                            task_id="t-1",
                                            error="программа взяла задание, "
                                                  "но нитку не подняла")
        core_mod.LOG = self.root / "carousel-probe2.log"
        core_mod.LOCAL = self.root
        core_mod.launch_mode_of = lambda area: "tab"

        def fake_popen(cmd, **kwargs):
            raise AssertionError("вторую нитку поднимать нельзя (ADR-0011)")

        old_popen = core_mod.subprocess.Popen
        core_mod.subprocess.Popen = fake_popen
        try:
            lane = {"n": 1, "slug": "trener", "title": "Тренер",
                    "folder": "D:/trener", "queue": []}
            ls: dict = {}
            ok = core_mod.start_session(lane, "текст задания", ls)
        finally:
            core_mod.subprocess.Popen = old_popen
        self.assertTrue(ok, "полоса занята: задание у программы")
        self.assertEqual((ls.get("tab") or {}).get("task_id"), "t-1",
                         "задание надо помнить — по нему видно, что нитка идёт")
        self.assertTrue(any("жду" in line for line in lines),
                        "в журнале должно быть сказано, что ждём программу: %s" % lines)

    # ──────────────────────────────────────────── (в) полоса освобождается

    def test_the_lane_is_freed_and_the_prompt_is_checked_after_the_thread(self) -> None:
        """⚠️ Нитка вкладкой кончилась ⇒ промт проверяется, полоса свободна.

        Без проверки полоса оставалась бы «занятой» навсегда: у вкладки нет
        сессии в базе области, и обычный разбор полосы её не видел.
        """
        core_mod = load_module("carousel_core_queue_test3",
                               CAROUSEL / "matrica-night-carousel.py")
        lines: list[str] = []
        core_mod.log = lines.append
        core_mod.fleet_launch = _FakeLaunch(ok=True, task_id="t-1",
                                            key="agent:fleet-trener",
                                            tab_key="agent:trener")
        core_mod.LOG = self.root / "carousel-probe3.log"
        core_mod.LOCAL = self.root
        # промт не выполнен (PR не слит) ⇒ он возвращается в очередь
        core_mod.verify_prompt = lambda prompt_id, min_number=0, rework=False: (
            False, "не выполнен")

        lane = {"n": 1, "slug": "trener", "title": "Тренер",
                "folder": "D:/trener", "queue": []}
        ls: dict = {"tab": {"task_id": "t-1", "key": "agent:fleet-trener",
                            "tab_key": "agent:trener", "since": 0, "mode": "tab"},
                    "pending": 464, "queue": [], "done": [], "tries": {}}
        state = core_mod._handle_tab_lane(lane, ls, ls["tab"], 1000.0)
        self.assertEqual(state, "free", "полоса должна освободиться")
        self.assertIsNone(ls.get("tab"), "нитка вкладкой закончилась")
        self.assertEqual(int(ls.get("pending") or 0), 0,
                         "промт не должен остаться «в работе»")
        self.assertIn(464, [int(x) for x in (ls.get("queue") or [])],
                      "невыполненный промт возвращается в очередь")

    # ───────────────────────────────────────── (г) ключи `fleet-*` — чужие

    def test_the_program_opens_its_own_agent_and_leaves_the_circle_entry_alone(self) -> None:
        """⚠️ Свои агенты — по `agent:<слаг>`, запись круга — не трогаем."""
        agent_chats.add_foreign("trener", title="trener — промт #463",
                                area="trener", repo="D:/trener", mode="headless")
        before = agent_chats.get("agent:fleet-trener")
        self.assertIsNotNone(before)
        # программа открывает **своего** агента области
        own = agent_chats.own_key_of("trener")
        self.assertEqual(own, "agent:trener")
        self.assertEqual(agent_chats.own_key_of("fleet-trener"), "",
                         "чужой слаг своим ключом не оборачивается")
        agent_chats.add("trener", title="trener — промт #464", area="trener",
                        repo="D:/trener", mode="tab")
        after = agent_chats.get("agent:fleet-trener")
        self.assertEqual(after.get("title"), "trener — промт #463")
        self.assertEqual(after.get("mode"), "headless",
                         "режим записи круга — его; программа её не переписывает")
        self.assertIsNotNone(agent_chats.get("agent:trener"),
                             "вкладка программы — по своему ключу")

    def test_the_healer_sees_the_area_of_a_circle_entry(self) -> None:
        """⚠️ Область чужой записи — настоящая ⇒ лечащий её лечит."""
        agent_chats.add_foreign("trener", title="trener — промт #464",
                                area="trener", repo="D:/trener", mode="headless")
        self.assertIn("trener", core.agent_run_areas())
        self.assertIn("p-trener", core.running_areas())

    # ───────────────────────────────────────────── (д) старый режим на месте

    def test_the_old_mode_stays_and_works(self) -> None:
        """⚠️ Старый режим («свой десктоп») не снимается: он на месте и выбирается."""
        self.assertIn("desktop", agent_chats.MODES)
        self.assertEqual(agent_chats.mode_title("desktop"), "свой десктоп")
        launch.set_area_mode("trener", "desktop")
        self.assertEqual(launch.area_mode("trener"), "desktop")
        self.assertEqual(launch.effective_mode("trener"), "desktop")
        view = launch.modes_view("trener")
        self.assertEqual([item["value"] for item in view["modes"]],
                         ["desktop", "tab", "headless"])


def _core_instances() -> list:
    """Все живые экземпляры `minigen_core` (модуль грузится несколько раз)."""
    out = [core]
    try:
        out.append(state.load_daemons()["core"])
    except Exception:  # noqa: BLE001 — ядро может не загрузиться
        pass
    try:
        out.append(fleet_launch.core())
    except Exception:  # noqa: BLE001
        pass
    return out


if __name__ == "__main__":
    unittest.main(verbosity=2)
