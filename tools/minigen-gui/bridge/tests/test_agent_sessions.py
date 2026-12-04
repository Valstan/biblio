r"""Приёмка: жизнь ниток — заказ владельца 04.12 (2026).

Запуск:  python -m unittest discover -s bridge/tests -t . -v

Заказ владельца (через агента программы): «столько много открытых вкладок,
всё перепроверить, всё, что не работает, закрыть, отработавшие сессии убирать,
чтобы они не платили; вкладки под каждую сессию не нужны — есть вкладка
„Агенты“; нужно закрытие вкладки = завершение сессии; и проверить, работают ли
чаты — все они на полпути брошены».

Живой случай 04.12 (данные живой машины, `%LOCALAPPDATA%\minigen-gui`):

- в реестре лежало 18 записей, из них 4 — с мёртвым pid; **пульс обновлял их
  всех**, поэтому круг не мог поднять нитку ни в одной области («в области X
  уже идёт нитка») — 23 задания из 24 упали, работа стояла на полпути;
- у шести чатов последняя реплика — «вендор ответил 401: {"error":"invalid
  access token"}»: вход области протух, а чат не повторил запрос;
- у остальных ход обрывался текстом «достигнут лимит шагов (24)», но статус
  был «done» — нитка выглядела сделанной.

Что проверяем:

1. **реестр**: пульсируются только живые записи; мёртвые — вон из реестра,
   переписка при этом остаётся на диске;
2. **закрытие = остановка**: закрытая сессия обрывает **идущий** ход (иначе
   закрытая нитка продолжает жечь очки);
3. **отработавшая нитка область отпускает**: круг снова может поднять нитку;
4. **лимит шагов — не «сделано»**: статус «limit», а не «done»;
5. **протухший вход лечится**: 401 ⇒ новый вход ⇒ повтор запроса.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_agent as agent_mod      # noqa: E402
import minigen_agent_chats as agent_chats   # noqa: E402
import minigen_bridge as bridge_mod    # noqa: E402
import minigen_chat_store as chat_store    # noqa: E402


class _FakeCore:
    """Ядро для приёмки: журнал и правило живости (как в тестах очереди)."""

    def __init__(self) -> None:
        self.messages: list[str] = []
        self.dead: set[str] = set()

    def log(self, message: str) -> None:
        self.messages.append(message)

    def agent_run_live(self, item: dict, now: float = 0.0) -> bool:
        key = str(item.get("key") or "")
        if key in self.dead:
            return False
        return str(item.get("mode") or "") != "desktop"


class _NoPending:
    """Агент, у которого нет ожидающего вопроса."""

    def pending_view(self):
        return None


class _Pending:
    """Агент, который ждёт ответа владельца."""

    def pending_view(self):
        return {"tool": "code.write", "args": {}, "reason": "нужно подтверждение"}


class RegistryPulseAndPruneTest(unittest.TestCase):
    """Реестр: пульс — только живым, мёртвые записи — вон."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._old = agent_chats.CHATS_FILE
        agent_chats.CHATS_FILE = Path(self.tmp.name) / "agent-chats.json"

    def tearDown(self) -> None:
        agent_chats.CHATS_FILE = self._old
        self.tmp.cleanup()

    def test_only_live_entries_get_a_fresh_pulse(self) -> None:
        """⚠️ Мёртвая запись, которой продолжают обновлять «свежесть», вечно
        выглядит работающей — и занимает область (живой случай 04.12)."""
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        agent_chats.add("trener", title="тренер", area="trener", mode="headless")
        # обе записи «протухшие» — пульс обновит только живую
        items = agent_chats.load()
        for item in items:
            item["seen_at"] = 1
        agent_chats.save(items)

        agent_chats.touch(min_gap_ms=0, live_keys={"agent:ideas"})

        fresh = {str(item.get("key")): int(item.get("seen_at") or 0)
                 for item in agent_chats.load()}
        self.assertGreater(fresh["agent:ideas"], 1, "живая запись должна пульсировать")
        self.assertEqual(fresh["agent:trener"], 1,
                         "мёртвая запись не должна выглядеть живой")

    def test_dead_entry_is_pruned(self) -> None:
        """Мёртвая запись уходит из реестра — иначе круг не поднимет нитку."""
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        items = agent_chats.load()
        for item in items:
            item["seen_at"] = 1
        agent_chats.save(items)

        dead = agent_chats.prune(live_keys=set(), ttl_ms=1000)

        self.assertEqual(dead, ["agent:ideas"])
        self.assertEqual(agent_chats.load(), [], "мёртвая запись обязана уйти")

    def test_live_and_fresh_entries_stay(self) -> None:
        """Живая запись остаётся; свежая мёртвая — ещё не протухла."""
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        agent_chats.add("trener", title="тренер", area="trener", mode="tab")

        dead = agent_chats.prune(live_keys={"agent:ideas"}, ttl_ms=10 ** 9)

        self.assertEqual(dead, [], "протухшая — только Really старая запись")
        self.assertEqual(len(agent_chats.load()), 2)


class PrunedRecordFindsItsAreaTest(unittest.TestCase):
    """Запись реестра вычищена — чат берёт область и репозиторий у агента."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = agent_chats.CHATS_FILE
        self._old_history = chat_store.HISTORY_FILE
        agent_chats.CHATS_FILE = root / "agent-chats.json"
        chat_store.HISTORY_FILE = root / "chat-history.json"
        self.bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        self.bridge.core = _FakeCore()
        self.bridge.chats = {}
        self.bridge.mods = {}

    def tearDown(self) -> None:
        agent_chats.CHATS_FILE = self._old
        chat_store.HISTORY_FILE = self._old_history
        self.tmp.cleanup()

    def test_the_area_comes_from_the_agent_registry(self) -> None:
        """⚠️ Живой случай 04.12: запись вычищена ⇒ без запасного пути чат пошёл бы
        в область **программы** и получил чужой вход ⇒ «вендор ответил 401»."""
        original = bridge_mod.agents_mod.list_agents
        original_area = bridge_mod.state.area_by_slug
        bridge_mod.agents_mod.list_agents = lambda: [
            {"slug": "ideas", "title": "Идеи", "area": "ideas",
             "repo": "Valstan/ideas"}
        ]
        # ⚠️ Область должна быть **известна машине** — иначе программа честно
        # берёт область программы (свой вход), а это ровно тот случай, из
        # которого рождался «вендор ответил 401».
        bridge_mod.state.area_by_slug = lambda mods, slug: slug
        try:
            chat = self.bridge._new_chat("agent:ideas")
        finally:
            bridge_mod.agents_mod.list_agents = original
            bridge_mod.state.area_by_slug = original_area

        self.assertEqual(chat["area"], "ideas",
                         "область агента, а не область программы")
        entry = agent_chats.get("agent:ideas")
        self.assertIsNotNone(entry, "запись реестра должна вернуться")
        self.assertEqual(entry.get("area"), "ideas")


class LiveAndDeadForeignTest(unittest.TestCase):
    """Чужая запись (круг флота): живая — остаётся, мёртвая — вон."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = agent_chats.CHATS_FILE
        agent_chats.CHATS_FILE = root / "agent-chats.json"
        self.bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        self.bridge.core = _FakeCore()
        self.bridge.chats = {}
        self.alive_pids: set[int] = set()

    def tearDown(self) -> None:
        agent_chats.CHATS_FILE = self._old
        self.tmp.cleanup()

    def _pid_alive(self, pid: int) -> bool:
        return int(pid) in self.alive_pids

    def test_a_dead_foreign_record_is_pruned(self) -> None:
        """⚠️ Мёртвый воркер круга не должен висеть в списке вечно."""
        agent_chats.add_foreign("trener", title="тренер", area="trener",
                                mode="headless")
        items = agent_chats.load()
        for item in items:
            item["pid"] = 4242
        agent_chats.save(items)
        self.bridge._pid_alive = self._pid_alive

        dead = agent_chats.prune(self.bridge._live_agent_keys(), ttl_ms=0)

        self.assertEqual(dead, ["agent:fleet-trener"])
        self.assertEqual(agent_chats.get("agent:fleet-trener"), None)

    def test_a_live_foreign_record_stays(self) -> None:
        """Живой воркер круга — его запись не трогаем (ADR-0011)."""
        agent_chats.add_foreign("trener", title="тренер", area="trener",
                                mode="headless")
        items = agent_chats.load()
        for item in items:
            item["pid"] = 4242
        agent_chats.save(items)
        self.alive_pids.add(4242)
        self.bridge._pid_alive = self._pid_alive

        dead = agent_chats.prune(self.bridge._live_agent_keys(), ttl_ms=0)

        self.assertEqual(dead, [], "живую чужую запись не выкидываем")
        self.assertIsNotNone(agent_chats.get("agent:fleet-trener"))


class LiveSessionHoldsTheAreaTest(unittest.TestCase):
    """Живая сессия в области — область занята (даже если запись протухла)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = agent_chats.CHATS_FILE
        agent_chats.CHATS_FILE = root / "agent-chats.json"
        self.bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        self.bridge.core = _FakeCore()
        self.bridge.chats = {}

    def tearDown(self) -> None:
        agent_chats.CHATS_FILE = self._old
        self.tmp.cleanup()

    def test_a_live_session_holds_the_area(self) -> None:
        """⚠️ Живой случай 04.12: воркер круга в pozvoni/ideas жив, а запись
        реестра — с мёртвым pid ⇒ по реестру область свободна, а писатель
        живой (ADR-0011: один писатель — одно дерево)."""
        agent_chats.add("pozvoni", title="Позвоню", area="pozvoni", mode="tab")
        # запись реестра мертва (пид погас) ⇒ по реестру область свободна
        self.bridge.core.dead.add("agent:pozvoni")
        self.bridge.core.areas = lambda: [{"slug": "pozvoni"}]
        self.bridge.core.live_sessions = lambda area: [
            {"session_id": "mvs_dbde30a3", "title": "задание"}]

        held = self.bridge._area_has_live_agent("pozvoni")

        self.assertEqual(held, "mvs_dbde30a3",
                         "живая сессия в области держит область")

    def test_without_a_live_session_the_area_is_free(self) -> None:
        agent_chats.add("trener", title="тренер", area="trener", mode="tab")
        self.bridge.core.dead.add("agent:trener")
        self.bridge.core.areas = lambda: [{"slug": "trener"}]
        self.bridge.core.live_sessions = lambda area: []

        self.assertEqual(self.bridge._area_has_live_agent("trener"), "")


class ClosingStopsTheTurnTest(unittest.TestCase):
    """Закрытие сессии = остановка идущего хода (иначе нитка жжёт очки)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = agent_chats.CHATS_FILE
        agent_chats.CHATS_FILE = root / "agent-chats.json"
        self.bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        self.bridge.core = _FakeCore()
        self.bridge.chats = {}

    def tearDown(self) -> None:
        agent_chats.CHATS_FILE = self._old
        self.tmp.cleanup()

    def _chat_with_agent(self, key: str) -> tuple[dict, agent_mod.Agent]:
        """Чат программы с настоящим агентом: флаг остановки — в чате."""
        chat: dict = {"key": key, "stopped": False, "busy": False, "history": []}
        cli = agent_mod.Agent(lambda cmd, args: {"ok": True}, [],
                              stop_check=lambda: bool(chat.get("stopped")))
        chat["agent"] = cli
        self.bridge.chats[key] = chat
        return chat, cli

    def test_closing_marks_the_chat_and_the_agent_stops(self) -> None:
        chat, cli = self._chat_with_agent("agent:ideas")
        self.assertFalse(cli.stopped())

        self.bridge.cmd_agents_chat_stop({"key": "agent:ideas"})

        self.assertTrue(chat.get("stopped"), "закрытый чат должен быть помечен")
        self.assertTrue(cli.stopped(), "идущий ход должен оборваться")

    def test_the_running_turn_ends_with_stopped(self) -> None:
        """⚠️ Ход, идущий в вендор, останавливается **между** шагами."""
        chat, cli = self._chat_with_agent("agent:ideas")
        calls: list[int] = []

        def fake_chat(messages, system, tool_payload, cfg, timeout=120):
            calls.append(1)
            return {"content": [{"type": "text", "text": "ещё"}]}

        orig_chat = agent_mod.chat_completion
        orig_config = agent_mod.provider_config
        orig_prompt = agent_mod.system_prompt
        agent_mod.chat_completion = fake_chat
        agent_mod.provider_config = lambda area: {
            "base_url": "http://local", "model": "test", "token": "t",
            "api_key": "", "headers": {},
        }
        agent_mod.system_prompt = lambda: "промпт"
        try:
            chat["stopped"] = True
            result = cli._loop([{"role": "user", "content": "сделай"}],
                               {"base_url": "http://local"}, [])
        finally:
            agent_mod.chat_completion = orig_chat
            agent_mod.provider_config = orig_config
            agent_mod.system_prompt = orig_prompt

        self.assertEqual(result["status"], "stopped")
        self.assertEqual(calls, [], "после остановки в вендор не ходим")


class FinishedThreadFreesTheAreaTest(unittest.TestCase):
    """Отработавшая нитка область отпускает — круг снова может работать."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self._old = agent_chats.CHATS_FILE
        agent_chats.CHATS_FILE = root / "agent-chats.json"
        self.bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        self.bridge.core = _FakeCore()
        self.bridge.chats = {}

    def tearDown(self) -> None:
        agent_chats.CHATS_FILE = self._old
        self.tmp.cleanup()

    def _chat(self, key: str, **fields) -> dict:
        chat: dict = {"key": key, "stopped": False, "busy": False,
                      "history": [], "agent": _NoPending()}
        chat.update(fields)
        self.bridge.chats[key] = chat
        return chat

    def test_a_finished_thread_does_not_hold_the_area(self) -> None:
        """⚠️ Живой случай 04.12: отработавшая вкладка держала область, и круг
        не мог поднять нитку нигде (23 задания из 24 упали)."""
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        self._chat("agent:ideas", busy=False, last_status="done")

        self.assertEqual(self.bridge._area_has_live_agent("ideas"), "",
                         "отработавшая нитка область не держит")

    def test_a_thread_that_waited_for_the_owner_keeps_the_area(self) -> None:
        """Ответ владельца продолжит ход ⇒ область занята (ADR-0011)."""
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        chat = self._chat("agent:ideas", busy=False)
        chat["agent"] = _Pending()

        self.assertEqual(self.bridge._area_has_live_agent("ideas"), "agent:ideas",
                         "нитка, ждущая ответа, область держит")

    def test_a_working_thread_holds_the_area(self) -> None:
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")
        self._chat("agent:ideas", busy=True)

        self.assertEqual(self.bridge._area_has_live_agent("ideas"), "agent:ideas",
                         "идущий ход область держит")

    def test_an_unknown_thread_holds_the_area(self) -> None:
        """«Не знаю» — значит держит: осторожность важнее лишней нитки."""
        agent_chats.add("ideas", title="Идеи", area="ideas", mode="tab")

        self.assertEqual(self.bridge._area_has_live_agent("ideas"), "agent:ideas")


class StepLimitIsNotDoneTest(unittest.TestCase):
    """Лимит шагов — работа не закончена (статус «limit», а не «done»)."""

    def setUp(self) -> None:
        self._orig_config = agent_mod.provider_config
        self._orig_prompt = agent_mod.system_prompt
        agent_mod.provider_config = lambda area: {
            "base_url": "http://local", "model": "test", "token": "t",
            "api_key": "", "headers": {},
        }
        agent_mod.system_prompt = lambda: "промпт"

    def tearDown(self) -> None:
        agent_mod.provider_config = self._orig_config
        agent_mod.system_prompt = self._orig_prompt

    def test_the_budget_gives_limit_not_done(self) -> None:
        cli = agent_mod.Agent(lambda cmd, args: {"ok": True}, [])
        result = cli._loop([{"role": "user", "content": "сделай"}],
                           {"base_url": "http://local"}, [],
                           budget={"left": 0})
        self.assertEqual(result["status"], "limit")
        self.assertIn("лимит шагов", result["text"])


class ExpiredEntryIsRefreshedTest(unittest.TestCase):
    """Протухший вход: 401 ⇒ новый вход ⇒ повтор запроса (живой случай 04.12)."""

    def setUp(self) -> None:
        self._orig_chat = agent_mod.chat_completion
        self._orig_config = agent_mod.provider_config
        self._orig_prompt = agent_mod.system_prompt
        agent_mod.provider_config = lambda area: {
            "base_url": "http://local", "model": "test", "token": "старый",
            "api_key": "", "headers": {},
        }
        agent_mod.system_prompt = lambda: "промпт"

    def tearDown(self) -> None:
        agent_mod.chat_completion = self._orig_chat
        agent_mod.provider_config = self._orig_config
        agent_mod.system_prompt = self._orig_prompt

    def test_401_refreshes_the_entry_and_retries(self) -> None:
        answers: list[dict] = []
        tokens: list[str] = []
        state = {"fresh": False}

        def fake_chat(messages, system, tool_payload, cfg, timeout=120):
            tokens.append(str(cfg.get("token") or ""))
            if len(tokens) == 1:
                raise agent_mod.ModelUnavailable(
                    'вендор ответил 401: {"error":"invalid access token"}')
            return {"content": [{"type": "text", "text": "продолжил"}]}

        agent_mod.chat_completion = fake_chat
        refreshed: list[int] = []

        def refresh() -> bool:
            refreshed.append(1)
            state["fresh"] = True
            return True

        cli = agent_mod.Agent(
            lambda cmd, args: {"ok": True}, [],
            token_provider=lambda area: "свежий" if state["fresh"] else "протухший",
            refresh_provider=refresh)

        result = cli.ask([], "продолжай", "ideas")

        self.assertEqual(result["status"], "done", result)
        self.assertEqual(len(refreshed), 1, "вход обновляем один раз")
        self.assertEqual(tokens, ["протухший", "свежий"],
                         "повтор должен уйти со **свежим** входом")

    def test_401_without_a_refresh_fails_honestly(self) -> None:
        def fake_chat(messages, system, tool_payload, cfg, timeout=120):
            raise agent_mod.ModelUnavailable(
                'вендор ответил 401: {"error":"invalid access token"}')

        agent_mod.chat_completion = fake_chat
        cli = agent_mod.Agent(lambda cmd, args: {"ok": True}, [],
                              token_provider=lambda area: "старый")
        result = cli.ask([], "продолжай", "ideas")

        self.assertEqual(result["status"], "unavailable")
        self.assertIn("401", result["error"])


if __name__ == "__main__":
    unittest.main()
