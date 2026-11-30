r"""Приёмка: агенты, запущенные **внутри** «МиниГена» (заказ владельца 28.11).

Запуск:  python -m unittest discover -s bridge/tests -t . -v

Заказ владельца: «пусть при запуске агента создаётся окно в минигене, вкладка с
названием агента и в нем внутри чат с агентом, а десктоп МиниМакса не надо
запускать; чат можно как открыть так и закрыть во время работы агента, на его
работу это никак не влияет, а переписка сохраняется; меню с вопросами от
агента тоже работало; один агент — одна сессия».

Проверяем:

1. **Переписка у каждого чата своя** (файл на чат) — «Управляющий» и агент
   не мешают друг другу.
2. **Ожидающий вопрос — тоже свой**: вопрос агента не путается с вопросом
   «Управляющего», и закрытый чат не прячет вопрос, на который ждут ответа.
3. **Один агент — одна сессия**: повторный запуск того же агента не заводит
   второго чата.
4. **Код агента — в его репозитории**: правка и проверки идут по репозиторию
   агента, а не по программы.
5. **Конституция агента — его системный промпт** (не устройство программы).
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_agent_chats as agent_chats   # noqa: E402
import minigen_chat_store as chat_store     # noqa: E402
import minigen_code as code                  # noqa: E402
import minigen_pending as pending_store      # noqa: E402
import minigen_agent as agent_mod           # noqa: E402
import minigen_bridge as bridge_mod         # noqa: E402
import minigen_state as state                # noqa: E402


class ChatStoresArePerChatTest(unittest.TestCase):
    """У каждого чата — своя переписка и своё ожидающее подтверждение."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old_history = chat_store.HISTORY_FILE
        self._old_pending = pending_store.PENDING_FILE
        chat_store.HISTORY_FILE = root / "chat-history.json"
        pending_store.PENDING_FILE = root / "chat-pending.json"

    def tearDown(self) -> None:
        chat_store.HISTORY_FILE = self._old_history
        pending_store.PENDING_FILE = self._old_pending
        self.tmp.cleanup()

    def test_history_of_two_chats_does_not_mix(self) -> None:
        chat_store.append({"role": "user", "text": "вопрос агенту"}, "agent:ideas")
        chat_store.append({"role": "user", "text": "вопрос управляющему"})
        self.assertEqual([m["text"] for m in chat_store.load("agent:ideas")],
                         ["вопрос агенту"])
        self.assertEqual([m["text"] for m in chat_store.load()],
                         ["вопрос управляющему"])

    def test_history_file_per_chat(self) -> None:
        chat_store.append({"role": "user", "text": "а"}, "agent:ideas")
        path = chat_store.path("agent:ideas")
        self.assertTrue(path.is_file())
        self.assertNotEqual(path, chat_store.path())
        self.assertIn("agent-ideas", path.name)

    def test_pending_of_two_chats_does_not_mix(self) -> None:
        pending_store.save({"tool": "areas.start", "args": {}, "reason": "старт"},
                           "agent:ideas")
        pending_store.save({"tool": "genes.adopt", "args": {}, "reason": "ген"},
                           "")
        self.assertEqual(pending_store.load("agent:ideas")["tool"], "areas.start")
        self.assertEqual(pending_store.load()["tool"], "genes.adopt")
        # закрытие чата не стирает его вопрос
        pending_store.clear("agent:ideas")
        self.assertIsNone(pending_store.load("agent:ideas"))
        self.assertEqual(pending_store.load()["tool"], "genes.adopt")

    def test_clear_of_one_chat_keeps_the_other(self) -> None:
        chat_store.append({"role": "user", "text": "а"}, "agent:ideas")
        chat_store.append({"role": "user", "text": "б"})
        chat_store.clear("agent:ideas")
        self.assertEqual(chat_store.load("agent:ideas"), [])
        self.assertEqual(len(chat_store.load()), 1)


class AgentChatRegistryTest(unittest.TestCase):
    """Реестр агентских чатов: один агент — одна сессия."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._old_file = agent_chats.CHATS_FILE
        agent_chats.CHATS_FILE = Path(self.tmp.name) / "agent-chats.json"

    def tearDown(self) -> None:
        agent_chats.CHATS_FILE = self._old_file
        self.tmp.cleanup()

    def test_open_twice_keeps_one_chat(self) -> None:
        agent_chats.add("ideas", title="Идеи", area="ideas", repo="D:/work/ideas")
        agent_chats.add("ideas", title="Идеи", area="ideas", repo="D:/work/ideas")
        items = agent_chats.load()
        self.assertEqual(len(items), 1, "у агента две сессии — так нельзя")
        self.assertEqual(items[0]["key"], "agent:ideas")

    def test_stop_removes_the_chat(self) -> None:
        agent_chats.add("ideas", title="Идеи")
        self.assertTrue(agent_chats.remove("agent:ideas"))
        self.assertEqual(agent_chats.load(), [])

    def test_key_and_slug(self) -> None:
        self.assertEqual(agent_chats.key_of("ideas"), "agent:ideas")
        self.assertEqual(agent_chats.slug_of("agent:ideas"), "ideas")


class AgentWorkspaceTest(unittest.TestCase):
    """Код агента — в его репозитории."""

    def test_workspace_switches_the_repository_and_restores_it(self) -> None:
        before = code.REPO
        with code.workspace(Path("D:/work/agent-repo")) as repo:
            self.assertEqual(Path(repo), Path("D:/work/agent-repo"))
            self.assertEqual(code.REPO, Path("D:/work/agent-repo"))
        self.assertEqual(code.REPO, before)

    def test_state_file_is_per_repository(self) -> None:
        """⚠️ Два агента рядом не должны делить одну правку."""
        first = code._state_file_for(Path("D:/work/a"))
        second = code._state_file_for(Path("D:/work/b"))
        self.assertNotEqual(first, second)
        self.assertTrue(str(first).endswith(".json"))

    def test_the_program_repository_keeps_its_own_state_file(self) -> None:
        self.assertEqual(code._state_file_for(code.DEFAULT_REPO),
                         code.DEFAULT_STATE_FILE)



class _FakeCore:
    """Ядро-заглушка: мосту в этом тесте нужен только `refresh_env`."""

    def refresh_env(self) -> None:
        pass


class AgentChatHistoryFormatTest(unittest.TestCase):
    """История агентского чата уходит вендору **в формате модели** (живой случай 30.11).

    Живой случай 30.11: чат агента «Идеи» отдавал вендору **видимую** историю
    (`{role, text}`) вместо памяти модели (`{role, content}`). Вендор на реплику без
    `content` отвечает 400 «no sources available, the input json is empty (2013)» — ход
    умирал, и владелец видел только ошибку. Совет при этом отвечал: у него своя,
    чистая история — поэтому «связь есть» выглядело правдой, а ход — нет.

    Проверяем: в модель уходят реплики **с `content`**, роли только «user» и
    «assistant», а служебные реплики («system») в модель **не** идут.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old_history = chat_store.HISTORY_FILE
        self._old_pending = pending_store.PENDING_FILE
        self._old_chats = agent_chats.CHATS_FILE
        self._old_settings = state.read_settings
        chat_store.HISTORY_FILE = root / "chat-history.json"
        pending_store.PENDING_FILE = root / "chat-pending.json"
        agent_chats.CHATS_FILE = root / "agent-chats.json"
        # Совет выключен: проверка — про формат истории, а не про совет.
        state.read_settings = lambda: {"councilEnabled": False,
                                       "modelArea": "minigen"}

        self.seen: list[list[dict]] = []

        def fake_chat(messages, system, tool_payload, cfg, timeout=120):
            self.seen.append(json.loads(json.dumps(messages)))
            return {"content": [{"type": "text", "text": "ок"}]}

        self._orig_chat = agent_mod.chat_completion
        self._orig_prompt = agent_mod.system_prompt
        self._orig_config = agent_mod.provider_config
        agent_mod.chat_completion = fake_chat
        agent_mod.system_prompt = lambda: "системный промпт"
        agent_mod.provider_config = lambda area_slug: {
            "base_url": "http://local", "model": "test", "token": "t",
            "api_key": "", "headers": {},
        }

        agent_chats.add("ideas", title="Идеи", area="ideas", repo="")
        self.bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        self.bridge.mods = {"core": _FakeCore()}
        self.bridge.core = _FakeCore()
        self.bridge.chat_history = []
        self.bridge.chats = {}
        self.bridge._points = {}
        self.bridge._report_call = lambda cmd, result: None
        self.bridge._unread_reports = lambda: ""
        self.bridge._program_tasks = lambda: ""

    def tearDown(self) -> None:
        chat_store.HISTORY_FILE = self._old_history
        pending_store.PENDING_FILE = self._old_pending
        agent_chats.CHATS_FILE = self._old_chats
        state.read_settings = self._old_settings
        agent_mod.chat_completion = self._orig_chat
        agent_mod.system_prompt = self._orig_prompt
        agent_mod.provider_config = self._orig_config
        self.tmp.cleanup()

    def test_the_model_gets_content_and_not_the_visible_text(self) -> None:
        """Видимая переписка — в модель **памятью модели** (content), без system."""
        chat_store.append({"role": "user", "text": "первый вопрос"}, "agent:ideas")
        chat_store.append({"role": "system", "text": "вендор ответил 401: ..."},
                          "agent:ideas")
        self.bridge.cmd_chat_send({"chat": "agent:ideas", "text": "второй вопрос"})
        self.assertTrue(self.seen, "вендору не ушёл ни одного запроса")
        messages = self.seen[-1]
        for message in messages:
            self.assertIn("content", message,
                          "в модель ушла видимая реплика: %r" % (message,))
            self.assertNotIn("text", message,
                             "в модель ушёл видимый текст: %r" % (message,))
            self.assertIn(message.get("role"), ("user", "assistant"),
                          "в модель ушла реплика не той роли: %r" % (message,))
        contents = [str(m.get("content")) for m in messages]
        self.assertIn("первый вопрос", contents)
        self.assertIn("второй вопрос", contents)
        self.assertNotIn("вендор ответил 401: ...", contents)

if __name__ == "__main__":
    unittest.main()
