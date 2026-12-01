r"""Приёмка: внешний вход в программу «МиниГен» — очередь заданий (#471, #472).

Запуск:  python -m unittest discover -s bridge/tests -t . -v

Промт КАРМАНА #471: круг флота поднимает нитку **вкладкой в «МиниГене»**.
Мост программы говорит через stdin/stdout (write-end трубы держит
родитель-электрон) ⇒ внешний процесс не может вызвать `agents.chat.open`.
Поэтому вход — **файл-очередь** (`agent-tasks.json`): круг пишет задание,
программа открывает вкладку, отдаёт текст агенту и пишет статус назад.

Промт КАРМАНА #472 (уточнение #471): **ключи `fleet-*` — чужие**. Запись
`agent:fleet-<область>` пишет круг; программа её не переписывает, своими
агентами не считает и своими не управляет. Свои агенты программа открывает
по `agent:<слаг>` — и нитку круга поднимает **своим** агентом области.

Проверяем:

1. **очередь**: задание пишется, читается, берётся один раз, статус доезжает;
2. **нитка реально поднимается**: открывается вкладка, агенту уходит текст;
3. **одна область — одна нитка** (ADR-0011): где нитка уже идёт, вторую не
   поднимают, а в статусе пишут причину;
4. **`agent:fleet-*` — чужие агенты**: свой реестр программы их не переписывает,
   программа ими не управляет, а нитку круга поднимает по своему ключу.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_agent_chats as agent_chats   # noqa: E402
import minigen_agent_tasks as agent_tasks   # noqa: E402
import minigen_bridge as bridge_mod         # noqa: E402
import minigen_chat_store as chat_store     # noqa: E402


class AgentTasksQueueTest(unittest.TestCase):
    """Очередь заданий: круг пишет — программа читает и отвечает."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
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

    def test_a_task_is_written_and_read(self) -> None:
        task = agent_tasks.enqueue("fleet-trener", "trener", "D:/trener",
                                   "trener — промт #464", "текст задания")
        self.assertTrue(task.get("id"))
        pending = agent_tasks.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["slug"], "fleet-trener")
        self.assertEqual(pending[0]["area"], "trener")
        self.assertEqual(pending[0]["text"], "текст задания")

    def test_a_task_is_taken_once(self) -> None:
        task = agent_tasks.enqueue("fleet-trener", "trener", "D:/trener", "t", "x")
        self.assertTrue(agent_tasks.claim(task["id"]))
        self.assertFalse(agent_tasks.claim(task["id"]))
        self.assertEqual(agent_tasks.status_of(task["id"]), agent_tasks.STATUS_CLAIMED)
        self.assertEqual(agent_tasks.pending(), [])

    def test_the_status_travels_back(self) -> None:
        task = agent_tasks.enqueue("fleet-trener", "trener", "D:/trener", "t", "x")
        agent_tasks.claim(task["id"])
        agent_tasks.set_status(task["id"], agent_tasks.STATUS_RUNNING)
        self.assertEqual(agent_tasks.status_of(task["id"]), agent_tasks.STATUS_RUNNING)
        agent_tasks.set_status(task["id"], agent_tasks.STATUS_FAILED,
                               error="в области уже идёт нитка")
        item = agent_tasks.find(task["id"])
        self.assertEqual(item["status"], agent_tasks.STATUS_FAILED)
        self.assertIn("уже идёт нитка", item["error"])


class ForeignAgentsTest(unittest.TestCase):
    """`agent:fleet-*` — записи круга: программа их не переписывает."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._old = agent_chats.CHATS_FILE
        agent_chats.CHATS_FILE = Path(self.tmp.name) / "agent-chats.json"

    def tearDown(self) -> None:
        agent_chats.CHATS_FILE = self._old
        self.tmp.cleanup()

    def test_a_foreign_key_is_recognised(self) -> None:
        self.assertTrue(agent_chats.is_foreign("agent:fleet-trener"))
        self.assertFalse(agent_chats.is_foreign("agent:ideas"))

    def test_the_programs_registry_does_not_rewrite_a_foreign_entry(self) -> None:
        agent_chats.add_foreign("trener", title="trener — промт #464",
                                area="trener", repo="D:/trener", mode="headless")
        agent_chats.add("trener", title="Идеи", area="ideas", mode="tab")
        entry = agent_chats.get(agent_chats.key_of("fleet-trener"))
        self.assertIsNotNone(entry)
        self.assertEqual(entry["title"], "trener — промт #464")
        self.assertEqual(entry["mode"], "headless")
        self.assertEqual(entry["area"], "trener")

    def test_add_any_picks_the_right_writer(self) -> None:
        agent_chats.add_any("fleet-trener", title="круг", area="trener", mode="tab")
        agent_chats.add_any("ideas", title="Идеи", area="ideas", mode="tab")
        keys = sorted(str(item.get("key")) for item in agent_chats.load())
        self.assertEqual(keys, ["agent:fleet-trener", "agent:ideas"])


class _FakeCore:
    """Ядро для приёмки: журнал и правило живости."""

    def __init__(self) -> None:
        self.messages: list[str] = []
        #: Ключи, которые считаем **мёртвыми** (умерший агент круга — запись
        #: осталась, а нитки уже нет ⇒ область свободна).
        self.dead: set[str] = set()

    def log(self, message: str) -> None:
        self.messages.append(message)

    def agent_run_live(self, item: dict, now: float = 0.0) -> bool:
        key = str(item.get("key") or "")
        if key in self.dead:
            return False
        return str(item.get("mode") or "") != "desktop"


class BridgeTaskProcessingTest(unittest.TestCase):
    """Программа берёт задание из очереди и поднимает нитку."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old_tasks = agent_tasks.TASKS_FILE
        self._old_lock = agent_tasks.LOCK_FILE
        self._old_chats = agent_chats.CHATS_FILE
        self._old_history = chat_store.HISTORY_FILE
        agent_tasks.TASKS_FILE = root / "agent-tasks.json"
        agent_tasks.LOCK_FILE = root / "agent-tasks.lock"
        agent_chats.CHATS_FILE = root / "agent-chats.json"
        # ⚠️ Переписка — тоже машинный файл: приёмка не должна читать её у
        # живой машины (живой случай 01.12 — приёмка падала из-за настроек).
        chat_store.HISTORY_FILE = root / "chat-history.json"
        self.bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        self.bridge.core = _FakeCore()
        self.bridge.chats = {}
        self.sent: list[dict] = []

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
        return {"key": key, "agent": None, "history": [], "area": "trener",
                "repo": "D:/trener", "pending_from_disk": False}

    def test_the_task_raises_a_tab_and_the_text_goes_to_the_agent(self) -> None:
        task = agent_tasks.enqueue("fleet-trener", "trener", "D:/trener",
                                   "trener — промт #464", "текст задания")
        self.bridge.cmd_chat_send = self._fake_send
        self.bridge._chat_state = self._fake_state
        results = self.bridge.process_agent_tasks(background=False)
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["ok"], results)
        # ⚠️ Промт #472: вкладку открывает **свой** агент программы — по ключу
        # `agent:<слаг>`; ключ `agent:fleet-*` — чужой (агент круга).
        entry = agent_chats.get("agent:trener")
        self.assertIsNotNone(entry, "вкладка агента должна быть в реестре")
        self.assertEqual(entry["area"], "trener")
        self.assertEqual(entry["mode"], agent_chats.MODE_TAB)
        # текст задания ушёл агенту — в его вкладку
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0].get("text"), "текст задания")
        self.assertEqual(self.sent[0].get("chat"), "agent:trener")
        # статус доехал обратно кругу
        self.assertEqual(agent_tasks.status_of(task["id"]), agent_tasks.STATUS_DONE)

    def test_the_programs_registry_does_not_rewrite_the_circle_entry(self) -> None:
        """⚠️ Промт #472: запись круга (`agent:fleet-*`) — чужая, её не трогаем."""
        agent_chats.add_foreign("trener", title="trener — промт #463",
                                area="trener", repo="D:/trener", mode="headless")
        # умерший агент круга: запись осталась, а нитки уже нет ⇒ область свободна
        self.bridge.core.dead.add("agent:fleet-trener")
        before = agent_chats.get("agent:fleet-trener")
        self.assertIsNotNone(before)
        self.assertEqual(before.get("mode"), "headless")
        task = agent_tasks.enqueue("fleet-trener", "trener", "D:/trener",
                                   "trener — промт #464", "текст задания")
        self.bridge.cmd_chat_send = self._fake_send
        self.bridge._chat_state = self._fake_state
        self.bridge.process_agent_tasks(background=False)
        after = agent_chats.get("agent:fleet-trener")
        self.assertIsNotNone(after, "запись круга должна остаться на месте")
        self.assertEqual(after.get("title"), "trener — промт #463")
        self.assertEqual(after.get("mode"), "headless", "режим записи круга — его")
        self.assertEqual(after.get("area"), "trener")
        # а нитка поднята — **своим** агентом программы
        own = agent_chats.get("agent:trener")
        self.assertIsNotNone(own)
        self.assertEqual(own.get("mode"), agent_chats.MODE_TAB)
        self.assertEqual(agent_tasks.status_of(task["id"]), agent_tasks.STATUS_DONE)

    def test_the_status_running_means_the_tab_is_actually_open(self) -> None:
        """⚠️ Промт #472: «в работе» — вкладка открыта; иначе — ошибка с причиной."""
        task = agent_tasks.enqueue("fleet-trener", "trener", "D:/trener",
                                   "trener — промт #464", "текст задания")
        self.bridge.cmd_chat_send = self._fake_send
        # вкладка не открылась (у области нет своего агента)
        self.bridge._own_agent_for_area = lambda area: {"slug": "", "key": ""}
        self.bridge._chat_state = self._fake_state
        results = self.bridge.process_agent_tasks(background=False)
        self.assertFalse(results[0]["ok"], results)
        self.assertEqual(self.sent, [], "текст без вкладки уходить не должен")
        self.assertEqual(agent_tasks.status_of(task["id"]),
                         agent_tasks.STATUS_FAILED)
        item = agent_tasks.find(task["id"])
        self.assertIn("своего агента", str(item.get("error") or ""))

    def test_the_result_carries_the_tab_key(self) -> None:
        """⚠️ Круг должен знать, в какой вкладке идёт нитка (её видит владелец)."""
        task = agent_tasks.enqueue("fleet-trener", "trener", "D:/trener",
                                   "trener — промт #464", "текст задания")
        self.bridge.cmd_chat_send = self._fake_send
        self.bridge._chat_state = self._fake_state
        self.bridge.process_agent_tasks(background=False)
        item = agent_tasks.find(task["id"])
        result = item.get("result") or {}
        self.assertEqual(result.get("key"), "agent:trener")
        self.assertEqual(result.get("circle_slug"), "fleet-trener")

    def test_the_program_does_not_manage_a_foreign_agent(self) -> None:
        """⚠️ Промт #472: чужим агентом программа не управляет (снимать = стереть)."""
        agent_chats.add_foreign("trener", title="trener — промт #464",
                                area="trener", repo="D:/trener", mode="headless")
        answer = self.bridge.cmd_agents_chat_stop({"key": "agent:fleet-trener"})
        self.assertTrue(str(answer.get("error") or ""), answer)
        self.assertIn("круга флота", str(answer.get("error") or ""))
        self.assertIsNotNone(agent_chats.get("agent:fleet-trener"),
                             "запись круга должна остаться на месте")

    def test_the_agents_view_marks_a_foreign_agent(self) -> None:
        """⚠️ Окно должно отличать чужого агента от своего."""
        agent_chats.add_foreign("trener", title="trener — промт #464",
                                area="trener", repo="D:/trener", mode="headless")
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        view = self.bridge._agent_chats_view()
        by_key = {str(item.get("key")): item for item in view}
        self.assertTrue(by_key["agent:fleet-trener"].get("foreign"))
        self.assertFalse(by_key["agent:ideas"].get("foreign"))

    def test_a_second_thread_in_the_same_area_is_refused(self) -> None:
        """⚠️ ADR-0011: одна область — одна нитка."""
        agent_chats.add_foreign("trener", title="trener — промт #463",
                                area="trener", repo="D:/trener", mode="tab")
        task = agent_tasks.enqueue("fleet-trener", "trener", "D:/trener",
                                   "trener — промт #464", "текст задания")
        self.bridge.cmd_chat_send = self._fake_send
        self.bridge._chat_state = self._fake_state
        results = self.bridge.process_agent_tasks(background=False)
        self.assertFalse(results[0]["ok"], results)
        self.assertIn("уже идёт нитка", results[0]["error"])
        self.assertEqual(self.sent, [], "второй ход запускать нельзя")
        self.assertEqual(agent_tasks.status_of(task["id"]),
                         agent_tasks.STATUS_FAILED)


if __name__ == "__main__":
    unittest.main()
