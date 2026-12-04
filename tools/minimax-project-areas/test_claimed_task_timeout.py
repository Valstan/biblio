# -*- coding: utf-8 -*-
"""Приёмка: задание, взятое программой без нитки, не должно висеть вечно.

Промт КАРМАНА #1189. Живой случай (04.12.2026, ночь): программа взяла задание из
очереди и поставила ему статус `claimed`, а нитку (вкладку) не подняла — статус
`running` ставит именно открытие вкладки. Таймаута не было ни у программы, ни у
круга ⇒ задание оставалось `claimed` **навсегда**: круг считал промт «в работе»,
повторно взять его было нельзя, а место в круге было занято. Два промта висели
так с утра (один — около шести часов), в корзинах проектов они выглядели как
«занятые».

Что проверяем (пункты «Что сделать» и «Приёмка» промта):

- **(а)** программа: задание в статусе `claimed`, которому нитка так и не
  досталась, переходит в `failed` с понятной причиной («нитка не поднялась») ⇒
  круг видит, что промт не выполнен, и берёт его снова;
- **(б)** программа: живая нитка (`running`) и свежее `claimed` **не трогаются**;
- **(в)** круг: полоса, у которой промт висит «в работе», но нитки нет дольше
  таймаута, снимает такой промт с «в работы» и возвращает его в очередь;
- **(г)** круг: живая нитка (`running`) **не трогается**;
- **(д)** мост: задание, которое сняли (таймаут программы или круга), пока к
  нему шли, ⇒ нитку **не поднимаем** (иначе второй писатель в дереве, где
  промт уже вернули в очередь, — ADR-0011);
- **(е)** обычный путь не сломан: взятое задание по-прежнему поднимает нитку.

⚠️ Проверка идёт по **живому коду** (программа, мост и каркас круга берутся из
этого репозитория); машинные файлы (очередь заданий, переписка, журнал,
состояние полосы) подменены временными — живая машина не должна узнать про пробу.

Запуск: python tools/minimax-project-areas/test_claimed_task_timeout.py
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import sys
import tempfile
import threading
import time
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

import minigen_agent_chats as agent_chats        # noqa: E402
import minigen_agent_tasks as agent_tasks        # noqa: E402
import minigen_bridge as bridge_mod              # noqa: E402
import minigen_chat_store as chat_store          # noqa: E402

#: Промт из живого случая 04.12 (область biblio, полоса 1).
PROMPT_ID = 1189


def load_module(name: str, path: pathlib.Path):
    """Модуль по пути (имя файла ≠ имя модуля)."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeCore:
    """Ядро для приёмки: журнал и правило живости."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def log(self, message: str) -> None:
        self.messages.append(message)

    def agent_run_live(self, item: dict, now: float = 0.0) -> bool:
        return False


# ─────────────────────────────────────────── (а, б) программа: таймаут claimed

class ProgramReapTest(unittest.TestCase):
    """Программа: взятое без нитки задание перестаёт висеть."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.tmp.name)
        self._old_tasks = agent_tasks.TASKS_FILE
        self._old_lock = agent_tasks.LOCK_FILE
        self._old_chats = agent_chats.CHATS_FILE
        agent_tasks.TASKS_FILE = root / "agent-tasks.json"
        agent_tasks.LOCK_FILE = root / "agent-tasks.lock"
        agent_chats.CHATS_FILE = root / "agent-chats.json"

    def tearDown(self) -> None:
        agent_tasks.TASKS_FILE = self._old_tasks
        agent_tasks.LOCK_FILE = self._old_lock
        agent_chats.CHATS_FILE = self._old_chats
        self.tmp.cleanup()

    def _claimed(self) -> dict:
        """Задание, взятое программой (вкладка не открылась ⇒ нитки нет)."""
        task = agent_tasks.enqueue("fleet-biblio", "biblio", "D:/biblio",
                                   "biblio — промт #%d" % PROMPT_ID, "текст")
        self.assertTrue(agent_tasks.claim(task["id"]))
        return agent_tasks.find(task["id"])

    def test_a_claimed_task_without_a_thread_stops_hanging(self) -> None:
        """⚠️ Задание без нитки перестаёт висеть и освобождает место."""
        task = self._claimed()
        # ждём дольше таймаута программы
        reaped = agent_tasks.reap_claimed(timeout_s=agent_tasks.CLAIM_TIMEOUT_S,
                                          now=time.time() + agent_tasks.CLAIM_TIMEOUT_S + 60)
        self.assertIn(task["id"], reaped, "задание без нитки должно быть снято")
        item = agent_tasks.find(task["id"])
        self.assertEqual(item.get("status"), agent_tasks.STATUS_FAILED,
                         "снятое задание должно стать «ошибкой», а не висеть")
        self.assertIn("нитка не поднялась", str(item.get("error") or ""),
                      "причина обязана быть названа: %s" % item.get("error"))
        # ⚠️ место освобождено: круг берёт этот промт снова (новое задание)
        self.assertEqual(agent_tasks.pending(), [],
                         "снятое задание не должно ждать в очереди повторно")

    def test_a_fresh_claimed_task_is_not_touched(self) -> None:
        """⚠️ Только что взятое задание — не трогаем (нитька ещё поднимается)."""
        task = self._claimed()
        reaped = agent_tasks.reap_claimed(timeout_s=agent_tasks.CLAIM_TIMEOUT_S,
                                          now=time.time() + 60)
        self.assertEqual(reaped, [], "свежее задание снимать нельзя")
        self.assertEqual(agent_tasks.status_of(task["id"]),
                         agent_tasks.STATUS_CLAIMED)

    def test_a_live_thread_is_not_touched(self) -> None:
        """⚠️ Приёмка промта: задание с живой ниткой трогать нельзя."""
        task = self._claimed()
        agent_tasks.set_status(task["id"], agent_tasks.STATUS_RUNNING)
        reaped = agent_tasks.reap_claimed(timeout_s=agent_tasks.CLAIM_TIMEOUT_S,
                                          now=time.time() + 6 * 3600)
        self.assertEqual(reaped, [], "живая нитка (`running`) не трогается")
        self.assertEqual(agent_tasks.status_of(task["id"]),
                         agent_tasks.STATUS_RUNNING)

    def test_a_finished_task_is_not_touched(self) -> None:
        """⚠️ Законченные задания (`done`/`failed`) — не трогаем."""
        for status in (agent_tasks.STATUS_DONE, agent_tasks.STATUS_FAILED):
            task = self._claimed()
            agent_tasks.set_status(task["id"], status)
            reaped = agent_tasks.reap_claimed(timeout_s=agent_tasks.CLAIM_TIMEOUT_S,
                                              now=time.time() + 6 * 3600)
            self.assertEqual(reaped, [], "статус %s не трогаем" % status)
            self.assertEqual(agent_tasks.status_of(task["id"]), status)

    def test_the_queue_loop_reaps_claimed_tasks(self) -> None:
        """⚠️ Таймаут работает в живом цикле программы, а не только по вызову."""
        bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        bridge.core = _FakeCore()
        calls: list[float] = []
        old_reap = agent_tasks.reap_claimed

        def spy(*args, **kwargs):
            calls.append(time.time())
            return []

        agent_tasks.reap_claimed = spy
        stop = threading.Event()
        thread = threading.Thread(target=bridge._agent_task_loop, args=(stop, 1.0))
        thread.daemon = True
        thread.start()
        try:
            deadline = time.time() + 15.0
            while not calls and time.time() < deadline:
                time.sleep(0.1)
        finally:
            stop.set()
            thread.join(timeout=5.0)
            agent_tasks.reap_claimed = old_reap
        self.assertTrue(calls, "цикл очереди должен снимать задания без нитки")


# ───────────────────────────────────────────── (д, е) мост: нитку не поднимаем

class BridgeGuardTest(unittest.TestCase):
    """Мост: снятое задание ⇒ нитку не поднимаем; взятое — поднимаем."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.tmp.name)
        self._old_tasks = agent_tasks.TASKS_FILE
        self._old_lock = agent_tasks.LOCK_FILE
        self._old_chats = agent_chats.CHATS_FILE
        self._old_history = chat_store.HISTORY_FILE
        agent_tasks.TASKS_FILE = root / "agent-tasks.json"
        agent_tasks.LOCK_FILE = root / "agent-tasks.lock"
        agent_chats.CHATS_FILE = root / "agent-chats.json"
        chat_store.HISTORY_FILE = root / "chat-history.json"
        self.bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        self.bridge.core = _FakeCore()
        self.bridge.chats = {}
        self.sent: list[dict] = []
        self.raised: list[str] = []

    def tearDown(self) -> None:
        agent_tasks.TASKS_FILE = self._old_tasks
        agent_tasks.LOCK_FILE = self._old_lock
        agent_chats.CHATS_FILE = self._old_chats
        chat_store.HISTORY_FILE = self._old_history
        self.tmp.cleanup()

    def _fake_send(self, args: dict) -> dict:
        self.sent.append(dict(args or {}))
        return {"status": "done", "text": "сделано"}

    def _fake_state(self, key: str = "") -> dict:
        return {"key": key, "agent": None, "history": [], "area": "biblio",
                "repo": "D:/biblio", "pending_from_disk": False}

    def test_a_task_removed_on_the_way_is_not_raised(self) -> None:
        """⚠️ Задание сняли (таймаут), пока к нему шли ⇒ нитку не поднимаем.

        Иначе нитка работала бы в дереве, где промт уже вернули в очередь ⇒
        два писателя на одно дерево (ADR-0011).
        """
        task = agent_tasks.enqueue("fleet-biblio", "biblio", "D:/biblio",
                                   "biblio — промт #%d" % PROMPT_ID, "текст")
        self.assertTrue(agent_tasks.claim(task["id"]))
        # задание сняли, пока мост к нему шёл
        agent_tasks.reap_claimed(timeout_s=agent_tasks.CLAIM_TIMEOUT_S,
                                 now=time.time() + agent_tasks.CLAIM_TIMEOUT_S + 60)
        self.assertEqual(agent_tasks.status_of(task["id"]),
                         agent_tasks.STATUS_FAILED)
        self.bridge.cmd_chat_send = self._fake_send
        self.bridge._chat_state = self._fake_state

        def _no_thread(task_):
            self.raised.append(str(task_.get("id") or ""))
            raise AssertionError("нитку поднимать нельзя — задание уже снято")

        self.bridge._raise_tab_thread = _no_thread
        result = self.bridge._run_agent_task(agent_tasks.find(task["id"]))
        self.assertFalse(result.get("ok"), result)
        self.assertEqual(self.raised, [], "нитка не должна подниматься")
        self.assertEqual(self.sent, [], "текст уходить не должен")
        self.assertTrue(str(result.get("error") or ""), "причина обязана быть названа")

    def test_a_claimed_task_is_still_raised(self) -> None:
        """⚠️ Обычный путь не сломан: взятое задание поднимает нитку."""
        task = agent_tasks.enqueue("fleet-biblio", "biblio", "D:/biblio",
                                   "biblio — промт #%d" % PROMPT_ID, "текст")
        self.assertTrue(agent_tasks.claim(task["id"]))
        self.bridge.cmd_chat_send = self._fake_send
        self.bridge._chat_state = self._fake_state
        result = self.bridge._run_agent_task(agent_tasks.find(task["id"]))
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(len(self.sent), 1, "текст задания должен уйти агенту")
        self.assertEqual(self.sent[0].get("text"), "текст")
        self.assertEqual(agent_tasks.status_of(task["id"]), agent_tasks.STATUS_DONE)


# ──────────────────────────────────────── (в, г) круг: место освобождается

class _FakeLaunch:
    """Очередь программы: задание нитки-вкладкой и его статус."""

    def __init__(self, status: str = "claimed", age: float = 3600.0,
                 error: str = "") -> None:
        self.status = status
        self.age = age
        self.error = error
        self.failed: list[tuple[str, str]] = []
        self.unregistered: list[str] = []

    def status_of(self, task_id: str) -> str:
        return self.status

    def task_of(self, task_id: str) -> dict:
        stamp = time.time() - self.age
        return {"id": task_id, "status": self.status, "error": self.error,
                "created_at": stamp, "updated_at": stamp}

    def fail_task(self, task_id: str, error: str) -> bool:
        self.failed.append((task_id, error))
        self.status = "failed"
        return True

    def unregister(self, area: str) -> None:
        self.unregistered.append(area)


class CircleReapTest(unittest.TestCase):
    """Круг: полоса с «мёртвой» ниткой освобождается, живая — не трогается."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.car = load_module("carousel_claimed_timeout",
                                CAROUSEL / "matrica-night-carousel.py")
        self.lines: list[str] = []
        self.car.log = self.lines.append
        self.car.LOCAL = self.root
        self.car.LOG = self.root / "carousel.log"
        self.car.STATE = self.root / "carousel-state.json"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _prepare(self, status: str, age: float):
        """Полоса с ниткой вкладкой + подменённый источник правды."""
        lane = {"n": 1, "slug": "biblio", "title": "biblio",
                "folder": str(self.root), "queue": []}
        ls: dict = {"n": 1, "slug": "biblio", "title": "biblio",
                    "queue": [], "done": [], "failed": [], "tries": {},
                    "pending": PROMPT_ID, "pending_since": time.time() - age,
                    "not_before": 0, "cur": None, "dead_turn": "",
                    "tab": {"task_id": "t-1", "key": "agent:fleet-biblio",
                            "tab_key": "agent:biblio", "since": time.time() - age,
                            "mode": "tab"}}
        st = {"lanes": {"biblio": ls}, "reserve": [], "rework": {},
              "inflight": {str(PROMPT_ID): "biblio"}}
        fake = _FakeLaunch(status=status, age=age)
        self.car.fleet_launch = fake
        # промт не выполнен (PR не слит) ⇒ он возвращается в очередь
        self.car.verify_prompt = lambda pid, min_number=0, rework=False: (
            False, "не выполнен")
        self.car.save_state = lambda state: None
        return lane, ls, st, fake

    def test_the_stuck_lane_is_freed_and_the_prompt_returns_to_the_queue(self) -> None:
        """⚠️ Полоса, у которой нитки нет дольше таймаута, освобождается."""
        lane, ls, st, fake = self._prepare(status="claimed", age=3600.0)
        self.assertGreater(3600.0, self.car.CLAIMED_STUCK_S,
                           "порог круга должен быть меньше часа для этой пробы")
        tab = ls["tab"]
        # 1) круг снимает задание, висящее без нитки
        self.car._reap_tab_lane(lane, ls, tab, PROMPT_ID, time.time())
        self.assertEqual(len(fake.failed), 1,
                         "задание без нитки должно быть снято кругом: %s" % fake.failed)
        self.assertIn("нитка не поднялась", fake.failed[0][1],
                      "причина обязана быть названа: %s" % (fake.failed[0],))
        # 2) следующий проход: полоса освобождается, промт возвращается в очередь
        state = self.car._handle_tab_lane(lane, ls, tab, time.time(), st)
        self.assertEqual(state, "free", "полоса должна освободиться")
        self.assertEqual(int(ls.get("pending") or 0), 0,
                         "промт не должен остаться «в работе»")
        self.assertIn(PROMPT_ID, [int(x) for x in (ls.get("queue") or [])],
                      "промт должен вернуться в очередь")
        self.assertTrue(any("не поднялась" in line for line in self.lines),
                        "в журнале должна быть названа причина: %s" % self.lines)

    def test_a_live_thread_is_not_disturbed_by_the_circle(self) -> None:
        """⚠️ Приёмка промта: задание с живой ниткой круг не трогает."""
        lane, ls, st, fake = self._prepare(status="running", age=3600.0)
        tab = ls["tab"]
        self.car._reap_tab_lane(lane, ls, tab, PROMPT_ID, time.time())
        self.assertEqual(fake.failed, [],
                         "живая нитка (`running`) не трогается: %s" % fake.failed)
        state = self.car._handle_tab_lane(lane, ls, tab, time.time(), st)
        self.assertEqual(state, "busy", "полоса с живой ниткой занята")
        self.assertEqual(int(ls.get("pending") or 0), PROMPT_ID,
                         "промт остаётся «в работе»")
        self.assertFalse(ls.get("queue"), "промт не должен вернуться в очередь")

    def test_a_fresh_claimed_task_is_not_disturbed_by_the_circle(self) -> None:
        """⚠️ Только что взятое задание круг не трогает (нитька поднимается)."""
        lane, ls, st, fake = self._prepare(status="claimed", age=10.0)
        tab = ls["tab"]
        self.car._reap_tab_lane(lane, ls, tab, PROMPT_ID, time.time())
        self.assertEqual(fake.failed, [],
                         "свежее задание снимать нельзя: %s" % fake.failed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
