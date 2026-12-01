r"""Приёмка: внешний вход в программу «МиниГен» — очередь заданий (#471).

Запуск:  python -m unittest discover -s bridge/tests -t . -v

Промт КАРМАНА #471: круг флота поднимает нитку **вкладкой в «МиниГене»**.
Мост программы говорит через stdin/stdout (write-end трубы держит
родитель-электрон) ⇒ внешний процесс не может вызвать `agents.chat.open`.
Поэтому вход — **файл-очередь** (`agent-tasks.json`): круг пишет задание,
программа открывает вкладку, отдаёт текст агенту и пишет статус назад.

Проверяем:

1. **очередь**: задание пишется, читается, берётся один раз, статус доезжает;
2. **нитка реально поднимается**: открывается вкладка, агенту уходит текст;
3. **одна область — одна нитка** (ADR-0011): где нитка уже идёт, вторую не
   поднимают, а в статусе пишут причину;
4. **`agent:fleet-*` — чужие агенты**: свой реестр программы их не переписывает.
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

    def log(self, message: str) -> None:
        self.messages.append(message)

    @staticmethod
    def agent_run_live(item: dict, now: float = 0.0) -> bool:
        return str(item.get("mode") or "") != "desktop"


class BridgeTaskProcessingTest(unittest.TestCase):
    """Программа берёт задание из очереди и поднимает нитку."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old_tasks = agent_tasks.TASKS_FILE
        self._old_lock = agent_tasks.LOCK_FILE
        self._old_chats = agent_chats.CHATS_FILE
        agent_tasks.TASKS_FILE = root / "agent-tasks.json"
        agent_tasks.LOCK_FILE = root / "agent-tasks.lock"
        agent_chats.CHATS_FILE = root / "agent-chats.json"
        self.bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        self.bridge.core = _FakeCore()
        self.bridge.chats = {}
        self.sent: list[dict] = []

    def tearDown(self) -> None:
        agent_tasks.TASKS_FILE = self._old_tasks
        agent_tasks.LOCK_FILE = self._old_lock
        agent_chats.CHATS_FILE = self._old_chats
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
        # вкладка открыта: ключ переписки — по агенту круга
        entry = agent_chats.get(agent_chats.key_of("fleet-trener"))
        self.assertIsNotNone(entry, "вкладка агента должна быть в реестре")
        self.assertEqual(entry["area"], "trener")
        self.assertEqual(entry["mode"], agent_chats.MODE_TAB)
        # текст задания ушёл агенту
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0].get("text"), "текст задания")
        self.assertEqual(self.sent[0].get("chat"), "agent:fleet-trener")
        # статус доехал обратно кругу
        self.assertEqual(agent_tasks.status_of(task["id"]), agent_tasks.STATUS_DONE)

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
