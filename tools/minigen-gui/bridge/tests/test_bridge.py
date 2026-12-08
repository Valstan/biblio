"""Тесты ядра моста «МиниГена».

⚠️ После рефакторинга (заказ владельца 08.12.2026) из тестов убрано всё,
что относилось к встроенной нейросети и её каталогу инструментов: модулей
`minigen_agent` и `minigen_tools` больше нет, и тесты на них были бы тестами
несуществующего кода.

⚠️ **Реестр ядра остаётся полным.** Раньше здесь стояла страховка «реестр
агентов — всегда временный»: она ловила тест, писавший в настоящий реестр
программы. Реестра в программе больше нет (он жил ради «Агентов» и «Генов»),
поэтому страховка убрана вместе с ним.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BRIDGE_DIR))

# Журнал пишется по Москве (заказ владельца 24.11) — и подставной тоже.
MSK = timezone(timedelta(hours=3), "MSK")

import minigen_accounts as accounts   # noqa: E402
import minigen_bridge as bridge_mod   # noqa: E402
import minigen_state as state         # noqa: E402

#: Команды ядра — ровно этот набор и никаких больше.
#:
#: ⚠️ Это **страховка от разрастания**: реестр команд моста однажды дорос до
#: 135 пунктов, и понять, что в нём нужно, стало невозможно. Тест падает, если
#: команда добавлена без записи в отчёт о рефакторинге.
CORE_COMMANDS = {
    "state.snapshot",
    "program.version",
    "daemons.status",
    "daemons.start",
    "daemons.stop",
    "daemons.restart",
    "areas.list",
    "areas.points",
    "areas.relogin",
    "questions.list",
    "questions.answer",
    "owner.status",
    "owner.switch",
    "journal.read",
    "journal.report",
    "errors.list",
    "settings.get",
    "settings.set",
    "app.open_folder",
}


class FakeCore:
    """Мини-ядро: свои области, свой журнал, свой каталог.

    ⚠️ Подпись `fmt_ms` — **как в боевом ядре**: ОДИН аргумент (формат зашит
    в модуль времени). Раньше подставное ядро принимало два аргумента и
    прятало расхождение: мост звал `fmt_ms(ms, формат)`, боевое ядро — нет,
    и `state.snapshot` падал в бою, а в тестах проходил (живой случай
    24.11: окно показывало «0 областей», «демоны 0/0»).
    """

    def __init__(self, journal: Path, areas: list | None = None) -> None:
        self.JOURNAL = journal
        self._areas = areas or []
        self.CONFIG = journal.parent / "config.json"
        self.NET_STATE = journal.parent / "net-state.json"

    def areas(self) -> list:
        return self._areas

    def running_areas(self) -> set:
        return {"p-brain"}

    def fmt_ms(self, ms: int) -> str:
        """Время — по Москве, как в настоящем ядре (заказ владельца 24.11)."""
        return datetime.fromtimestamp(int(ms or 0) / 1000, MSK).strftime("%d.%m %H:%M:%S")

    def read_state(self, path) -> dict:
        return {}

    def net_config(self) -> dict:
        return {}


class JournalTest(unittest.TestCase):
    def test_split_bracketed(self) -> None:
        ts, text = state.split_journal_line("[2026-11-23 15:03:02] СЕТЬ: путь живой")
        self.assertEqual(ts, "2026-11-23 15:03:02")
        self.assertEqual(text, "СЕТЬ: путь живой")

    def test_split_plain(self) -> None:
        ts, text = state.split_journal_line("2026-11-23 15:22:58 — p-minigen: клетка 7")
        self.assertEqual(ts, "2026-11-23 15:22:58")
        self.assertIn("p-minigen", text)

    def test_split_without_time(self) -> None:
        ts, text = state.split_journal_line("просто строка")
        self.assertEqual(ts, "")
        self.assertEqual(text, "просто строка")


class ReasonTest(unittest.TestCase):
    def test_balance_wins(self) -> None:
        reason = state.classify_reason(
            "отказ провайдера 50110 insufficient balance — перезапускаю область")
        self.assertEqual(reason, "отказ по очкам")

    def test_network(self) -> None:
        self.assertEqual(state.classify_reason("ход упал: fetch failed"),
                         "обрыв сети")

    def test_vendor(self) -> None:
        self.assertEqual(state.classify_reason("The model service is unstable"),
                         "нестабильность вендора")

    def test_unknown(self) -> None:
        self.assertEqual(state.classify_reason("привет"), "прочее")

    def test_event_kind(self) -> None:
        self.assertEqual(state.event_kind("сессия сжата рантаймом, ротирую"), "ротация")
        self.assertEqual(state.event_kind("«Продолжай» без перезагрузки"), "оживление")
        self.assertEqual(state.event_kind("лечу область, беру аккаунт"), "лечение")
        self.assertEqual(state.event_kind("просто строка"), "прочее")


class JournalReportTest(unittest.TestCase):
    """Разбор журнала: что за события и по каким причинам.

    ⚠️ Метки времени считаются от «сейчас»: в бою граница окна — «последние
    сутки» по Москве, и от «вчера 10:00» тест падал сам собой — в
    зависимости от часов, а не от правки.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = Path(self.tmp.name) / "journal.log"
        now = time.time()

        def stamp(offset: float) -> str:
            return datetime.fromtimestamp(now - offset, MSK).strftime("%Y-%m-%d %H:%M:%S")

        self.journal.write_text(
            "\n".join([
                "[%s] СЕССИИ: brain2 — сессия abc сжата рантаймом, ротирую" % stamp(300),
                "[%s] СЕССИИ: p-matricarmz — перезапускаю область: отказ 50110" % stamp(200),
                "[%s] СЕТЬ: страна выхода US вместо NL — путь живой" % stamp(100),
                "[%s] помидоры" % stamp(50),
            ]),
            encoding="utf-8",
        )
        core = FakeCore(self.journal, areas=[
            {"slug": "brain2", "title": "Управляющий", "dir": Path("p-brain2")},
            {"slug": "matricarmz", "title": "Матрица", "dir": Path("p-matricarmz")},
        ])
        self.mods = {"core": core}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_report_counts_events(self) -> None:
        report = state.journal_report(self.mods, days=1)
        self.assertEqual(report["events_total"], 2)
        self.assertEqual(report["by_reason"].get("компактизация контекста"), 1)
        self.assertEqual(report["by_reason"].get("отказ по очкам"), 1)
        self.assertTrue(report["events"])

    def test_network_lines_not_counted_as_restart(self) -> None:
        report = state.journal_report(self.mods, days=1)
        self.assertNotIn("ручной перезапуск", report["by_reason"])

    def test_journal_filter(self) -> None:
        lines = state.read_journal(self.mods, limit=50, contains="ротирую")
        self.assertEqual(len(lines), 1)
        self.assertIn("ротирую", lines[0]["text"])

    def test_report_carries_the_tail(self) -> None:
        report = state.journal_report(self.mods, days=1, limit=10)
        self.assertTrue(report["tail"])
        self.assertTrue(report["path"])


class SnapshotTest(unittest.TestCase):
    """Снимок — то, что показывает окно. Он обязан быть полным.

    ⚠️ Живой случай 24.11: команда `state.snapshot` падала (TypeError в
    `fmt_ms`), мост отдавал «успешный» пустой ответ — и окно показывало
    «0 областей», «демоны 0/0», «надзирателя нет», не сказав ни слова о
    поломке. Поэтому снимок проверяем целиком, на боевой подписи ядра.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.journal = root / "journal.log"
        self.journal.write_text("[2026-11-24 10:00:00] СЕТЬ: путь живой\n",
                                encoding="utf-8")
        core = FakeCore(self.journal, areas=[
            {"slug": "brain2", "title": "Управляющий", "dir": Path("p-brain2")},
            {"slug": "matricarmz", "title": "Матрица", "dir": Path("p-matricarmz")},
        ])
        core.CONFIG.write_text(json.dumps({"projects": []}), encoding="utf-8")
        self.mods = {"core": core}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_snapshot_has_areas_and_daemons(self) -> None:
        snap = state.snapshot(self.mods)
        self.assertEqual(len(snap["areas"]), 2)
        self.assertIsInstance(snap["daemons"], dict)
        self.assertIn("daemons", snap["daemons"])
        self.assertIn("journal_path", snap)

    def test_snapshot_survives_core_signature(self) -> None:
        """Подпись ядра — как в бою: `fmt_ms(ms)`, без второго аргумента."""
        with self.assertRaises(TypeError):
            self.mods["core"].fmt_ms(int(time.time() * 1000), "%Y-%m-%d %H:%M:%S")
        # …и снимок при этом собирается.
        state.snapshot(self.mods)

    def test_area_carries_the_login_state(self) -> None:
        """У области видно состояние входа — критерий «индикация входа»."""
        snap = state.snapshot(self.mods)
        self.assertIn("account", snap["areas"][0])
        self.assertIn("state", snap["areas"][0]["account"])


class MskStampTest(unittest.TestCase):
    """Граница окна разбора — по Москве, в формате журнала."""

    def test_stamp_matches_moscow(self) -> None:
        ms = int(time.time() * 1000)
        stamp = state.msk_stamp(ms)
        self.assertRegex(stamp, r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        # Москва — фиксированное смещение +3, независимо от зоны машины.
        self.assertEqual(stamp, datetime.fromtimestamp(ms / 1000, MSK).strftime(
            "%Y-%m-%d %H:%M:%S"))


class DaemonDirTest(unittest.TestCase):
    """Где мост ищет ядро — и что делает, если живой копии нет.

    ⚠️ 23.11: тут была ошибка (`REPO_TOOLS` считали неверно), и её нашла
    встроенная нейросеть. Первая правка тоже была неверной, а проверки
    проходили — потому что запасной путь не был покрыт тестом. Теперь
    покрыт.
    """

    def test_repo_tools_holds_the_core(self) -> None:
        self.assertTrue((state.REPO_TOOLS / "minigen_core.py").is_file(),
                        "REPO_TOOLS указывает не туда: %s" % state.REPO_TOOLS)
        self.assertTrue((state.REPO_TOOLS / "minimax-sessionwatch.py").is_file(),
                        "в эталонах нет сторожа сессий: %s" % state.REPO_TOOLS)

    def test_fallback_uses_repo_copy(self) -> None:
        old = state.LIVE_BIN
        # подменяем именно константу модуля: она читается при импорте
        state.LIVE_BIN = Path(tempfile.gettempdir()) / "no-such-bin"
        try:
            base = state.daemon_dir()
        finally:
            state.LIVE_BIN = old
        self.assertEqual(base, state.REPO_TOOLS)
        self.assertTrue((base / "minigen_core.py").is_file())


class ProgramVersionTest(unittest.TestCase):
    """Программа должна знать свою версию (урок 23.11: «программа без версии»)."""

    def test_version_from_installed_copy(self) -> None:
        old = state.HERE
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "version.json").write_text(
                json.dumps({"commit": "abc1234", "installed_at": 1700000000,
                            "source": "D:/repo"}), encoding="utf-8")
            bridge_dir = root / "app" / "bridge"
            bridge_dir.mkdir(parents=True)
            state.HERE = bridge_dir
            try:
                version = state.program_version()
            finally:
                state.HERE = old
        self.assertTrue(version["installed"])
        self.assertEqual(version["commit"], "abc1234")
        self.assertEqual(version["source"], "D:/repo")

    def test_version_without_install_file(self) -> None:
        version = state.program_version()
        self.assertIn("commit", version)
        self.assertIn("running_from", version)

    def test_version_in_development_shows_the_commit(self) -> None:
        """Запуск из дерева (разработка): версия — коммит рабочего дерева.

        ⚠️ Живой случай 24.11: в мосте не было константы `REPO`, и
        `program_version()` падал с NameError (его ловили) ⇒ в окне
        разработки было «Версия: неизвестна».
        """
        version = state.program_version()
        self.assertTrue(version["commit"],
                        "коммит рабочего дерева не прочитан: %s" % version)
        self.assertIn("рабочее дерево", version["source"])


class SettingsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._old = state.SETTINGS_FILE
        state.SETTINGS_FILE = Path(self.tmp.name) / "settings.json"

    def tearDown(self) -> None:
        state.SETTINGS_FILE = self._old
        self.tmp.cleanup()

    def test_defaults_and_write(self) -> None:
        cur = state.read_settings()
        self.assertIn("refreshMs", cur)
        state.write_settings({"refreshMs": 9000, "чужак": 1})
        again = state.read_settings()
        self.assertEqual(again["refreshMs"], 9000)
        self.assertNotIn("чужак", again)

    def test_foreign_keys_survive_the_write(self) -> None:
        """⚠️ Чужой ключ в этом же файле **не теряется**.

        В `settings.json` раскатка (`minigen_rollout.py`) держит `codeRepo`, а
        ядро (`minigen_core.model_preferences`) читает `model` и `modelEffort`.
        Если бы запись умела только известные ключи, то первый же ключ,
        добавленный мимо программы, молча пропадал бы.
        """
        state.SETTINGS_FILE.write_text(
            json.dumps({"codeRepo": "D:/repo", "refreshMs": 1000}),
            encoding="utf-8")
        state.write_settings({"refreshMs": 9000})
        raw = json.loads(state.SETTINGS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(raw["codeRepo"], "D:/repo")
        self.assertEqual(raw["refreshMs"], 9000)


class CoreRegistryTest(unittest.TestCase):
    """Реестр команд моста — **ровно** ядро, и никакого разрастания.

    ⚠️ Реестр однажды дорос до 135 пунктов, и понять, что в нём нужно, стало
    невозможно (заказ владельца 08.12.2026). Этот тест — та привязка, которая
    не даёт ядру снова распухнуть молча.
    """

    def setUp(self) -> None:
        self.bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        self.handlers = self.bridge._build_handlers()
        self.bridge.handlers = self.handlers

    def test_registry_is_exactly_the_core(self) -> None:
        self.assertEqual(set(self.handlers), CORE_COMMANDS)

    def test_no_removed_feature_came_back(self) -> None:
        removed = ("chat.", "agents.", "genes.", "code.", "clone.", "copy.",
                   "db.", "tick.", "prompts.", "baskets.", "review.", "fleet.",
                   "day.", "karman.", "council.", "repos.", "files.", "treat.",
                   "sessions.", "network.", "stats.", "machine.", "map.",
                   "lineage.", "model.", "update.", "ingest.", "present.",
                   "reports.", "install.")
        for cmd in self.handlers:
            for prefix in removed:
                self.assertFalse(cmd.startswith(prefix),
                                 "вернулась вырезанная команда: %s" % cmd)

    def test_dispatch_of_unknown_command_is_a_failure(self) -> None:
        res = self.bridge.dispatch("такой.команды.нет", {})
        self.assertTrue(res.get("__failed__"))


class AccountsTest(unittest.TestCase):
    """Аккаунты: область по слягу и честный отказ на несуществующей."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = Path(self.tmp.name) / "journal.log"
        self.journal.write_text("", encoding="utf-8")
        core = FakeCore(self.journal, areas=[
            {"slug": "brain2", "title": "Мозг", "dir": Path("p-brain2"),
             "folder": "D:/brain2"},
        ])
        self.mods = {"core": core}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_area_is_found_by_slug(self) -> None:
        record = accounts.area_record(self.mods, "brain2")
        self.assertEqual(record["slug"], "brain2")
        self.assertEqual(record["key"], "p-brain2")

    def test_unknown_area_is_refused_with_a_reason(self) -> None:
        with self.assertRaises(ValueError):
            accounts.area_record(self.mods, "нет-такой")

    def test_switch_without_switcher_is_refused(self) -> None:
        res = accounts.switch_account(self.mods, "brain2")
        self.assertFalse(res.get("ok"))
        self.assertIn("why", res)


if __name__ == "__main__":
    unittest.main()
