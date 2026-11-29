"""Тесты обновления программы из окна (заказ владельца 24.11).

Заказ: «как мне запустить процесс обновления из графического интерфейса
программы? Сделай процесс обновления наглядным».

Проверяем то, что может навредить:

- **обновление не затирает чужую работу**: незакоммиченные правки в
  исходниках ⇒ обновление останавливается и говорит почему; а *новые*
  файлы (которых обновление не трогает) — не повод останавливаться
  (живой случай 25.11: служебные файлы агента блокировали кнопку
  «Обновить программу»);
- **версии сравниваются честно**: что стоит на диске, что есть в
  репозитории, сколько коммитов новых;
- **исходники берутся правильные**: тот репозиторий, который записан в
  настройках (а не «где попало»);
- **журнал шагов** — по нему окно показывает процесс.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BRIDGE_DIR))

import minigen_update as update  # noqa: E402


class UpdateTest(unittest.TestCase):
    """Обновление программы: путь, версии, отказ при чужой работе."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        (self.repo / ".git").mkdir(parents=True)
        self._old_local = update.LOCAL
        self._old_git = update._git
        self._old_stream = update._stream
        self._old_cache = dict(update._cache)
        self._old_log = update.LOG_FILE
        update.LOCAL = Path(self.tmp.name)
        # ⚠️ Живой случай 24.11: `LOG_FILE` — константа модуля, и тесты писали
        # в **настоящий** журнал программы: владелец видел в шагах обновления
        # «исходники: C:\...\Temp\tmpXXXX\repo» и ошибки тестов. Свой файл.
        update.LOG_FILE = Path(self.tmp.name) / "update.log"
        update._cache = {"at": 0.0, "value": {}}
        with update._lock:
            update._steps.clear()
            update._last.clear()
            update._running = False
        (update.LOCAL / "settings.json").write_text(
            json.dumps({"codeRepo": str(self.repo)}), encoding="utf-8")

    def tearDown(self) -> None:
        update.LOCAL = self._old_local
        update._git = self._old_git
        update._stream = self._old_stream
        update._cache = self._old_cache
        update.LOG_FILE = self._old_log
        self.tmp.cleanup()

    # ── исходники ──────────────────────────────────────────────────────
    def test_repo_taken_from_settings(self) -> None:
        self.assertEqual(update.repo_dir(), self.repo)

    def test_repo_falls_back_to_clone(self) -> None:
        (update.LOCAL / "settings.json").unlink()
        clone = Path(self.tmp.name) / "clone"
        (clone / ".git").mkdir(parents=True)
        import minigen_clone
        old = minigen_clone.CLONE_DIR
        minigen_clone.CLONE_DIR = clone
        try:
            self.assertEqual(update.repo_dir(), clone)
        finally:
            minigen_clone.CLONE_DIR = old

    # ── версии ─────────────────────────────────────────────────────────
    def test_available_reads_commit_and_distance(self) -> None:
        def fake_git(args, cwd, timeout=120):
            if args[:2] == ["rev-parse", "--short"]:
                return 0, "ccccccc", ""
            if args[:2] == ["rev-list", "--count"]:
                return 0, "4", ""
            if args and args[0] == "remote":
                return 0, "origin", ""
            return 0, "", ""
        update._git = fake_git
        info = update.available()
        self.assertEqual(info["commit"], "ccccccc")
        self.assertEqual(info["behind"], 4)
        self.assertEqual(info["remote"], "origin")

    def test_check_says_up_to_date(self) -> None:
        def fake_git(args, cwd, timeout=120):
            if args[:2] == ["rev-parse", "--short"]:
                return 0, "aaaaaaa", ""
            if args[:2] == ["rev-list", "--count"]:
                return 0, "0", ""
            if args and args[0] == "remote":
                return 0, "origin", ""
            return 0, "", ""
        update._git = fake_git
        import minigen_state as state
        old = state.program_version
        state.program_version = lambda: {"commit": "aaaaaaa", "installed_at": 1,
                                         "source": "C:/repo", "installed": True,
                                         "running_from": "C:/МиниГен"}
        try:
            result = update.check()
        finally:
            state.program_version = old
        self.assertTrue(result["ok"])
        self.assertTrue(result["up_to_date"])

    # ── чужая работа обновлению не помеша ─────────────────────────────
    def test_update_does_not_stop_on_dirty_sources(self) -> None:
        """Незакоммиченные правки в дереве агента ⇒ обновление НЕ останавливается.

        Живой случай 29.11: владелец нажал «Обновить программу», а программа
        ответила «в исходниках есть незакоммиченные правки — обновление чужую
        работу не трогает; разберись с ними и повтори». Правки были не у
        программы, а у агента в своём дереве — и обновление из-за них
        отказывалось работать. Теперь обновление идёт в **отдельное дерево
        сборки**, а дерево агента не трогает.
        """
        def fake_git(args, cwd, timeout=120):
            if args and args[0] == "status":
                return 0, " M tools/minigen-gui/src/main/index.ts", ""
            if args and args[0] == "remote":
                return 0, "origin", ""
            return 0, "", ""

        update._git = fake_git
        update._stream = lambda args, cwd, step: 0
        update._run()
        with update._lock:
            last = dict(update._last)
            steps = list(update._steps)
        self.assertNotIn("незакоммиченные", last.get("why", ""))
        # Обновление дошло до сборки окна — значит, чужая правка его не убила.
        self.assertTrue(any("окно собрано" in step.get("text", "") for step in steps),
                        "обновление остановилось раньше сборки: %s" % last.get("why"))

    def test_update_ignores_untracked_files(self) -> None:
        """Новые незакоммиченные файлы ⇒ обновление НЕ останавливается.

        Живой случай 25.11: в корне исходников лежали служебные файлы агента
        (тела PR и тексты коммитов). `git status --porcelain` показывает их как
        `??`, и обновление из окна останавливалось с «в исходниках есть
        незакоммиченные правки» — владелец не мог обновить программу одной
        кнопкой из-за файлов, которых обновление не трогает.
        """
        seen: list[list[str]] = []

        def fake_git(args, cwd, timeout=120):
            if args and args[0] == "status":
                seen.append(list(args))
                # Так ведёт себя настоящий git: с `--untracked-files=no` новых
                # файлов в ответе нет, без флага — есть.
                if "--untracked-files=no" in args:
                    return 0, "", ""
                return 0, "?? .pr-body.md", ""
            if args and args[0] == "remote":
                return 0, "origin", ""
            return 0, "", ""

        update._git = fake_git
        update._stream = lambda args, cwd, step: 0
        update._run()
        self.assertTrue(seen, "обновление не спросило состояние исходников")
        self.assertIn("--untracked-files=no", seen[0])
        with update._lock:
            last = dict(update._last)
        # Чужие новые файлы — не повод останавливаться.
        self.assertNotIn("незакоммиченные", last.get("why", ""))

    def test_update_does_not_stop_on_a_branch(self) -> None:
        """Ветка агента обновлению не помеха — и обновление её не проверяет.

        Живой случай 28.11: обновление отказывалось на ветке агента («переключитесь
        на master»), а `master` на машине занят другим деревом — переключаться
        некуда, и чужую ветку трогать нельзя.
        """
        seen: list[list[str]] = []

        def fake_git(args, cwd, timeout=120):
            seen.append(list(args))
            if args and args[0] == "status":
                return 0, "", ""
            if args and args[0] == "remote":
                return 0, "origin", ""
            return 0, "", ""

        update._git = fake_git
        update._stream = lambda args, cwd, step: 0
        update._run()
        self.assertFalse(
            any(args[:3] == ["rev-parse", "--abbrev-ref", "HEAD"] for args in seen),
            "обновление проверяло ветку агента — а оно теперь не должно")
        with update._lock:
            steps = list(update._steps)
        self.assertTrue(any("окно собрано" in step.get("text", "") for step in steps))

    def test_update_builds_in_its_own_tree(self) -> None:
        """Сборка и раскатка идут в дереве сборки, а не в дереве агента."""
        calls: list[tuple[list[str], str]] = []

        def fake_git(args, cwd, timeout=120):
            if args and args[0] == "status":
                return 0, "", ""
            if args and args[0] == "remote":
                return 0, "origin", ""
            if args[:2] == ["worktree", "add"]:
                # Настоящий git завёл бы дерево — делаем так же.
                path = Path(args[3])
                rollout = path.joinpath(*update.ROLLOUT_REL)
                rollout.parent.mkdir(parents=True, exist_ok=True)
                rollout.write_text("# заглушка\n", encoding="utf-8")
                return 0, "", ""
            return 0, "", ""

        def fake_stream(args, cwd, step):
            calls.append((list(args), str(cwd)))
            return 0

        update._git = fake_git
        update._stream = fake_stream
        update._run()
        build = update.build_dir()
        build_commands = [cwd for args, cwd in calls
                          if any(part in ("build", "install") for part in args)]
        self.assertTrue(build_commands, "сборка не запускалась")
        for cwd in build_commands:
            self.assertTrue(str(cwd).startswith(str(build)),
                            "сборка шла не в дереве сборки: %s" % cwd)
        rollout_calls = [args for args, _ in calls
                         if any("rollout" in part for part in args)]
        self.assertTrue(rollout_calls, "раскатка не запускалась")
        self.assertTrue(str(rollout_calls[0][1]).startswith(str(build)),
                        "раскатка шла не из дерева сборки: %s" % rollout_calls[0][1])

    # ── зависимости окна в дереве сборки ───────────────────────────────
    def test_prepare_deps_links_existing_dependencies(self) -> None:
        """Зависимости уже есть и манифесты совпали ⇒ связываем, а не ставим."""
        src = Path(self.tmp.name) / "src"
        gui = src.joinpath(*update.GUI_REL)
        gui.mkdir(parents=True)
        (gui / "node_modules").mkdir()
        (gui / "package.json").write_text("{}", encoding="utf-8")
        (gui / "package-lock.json").write_text("{}", encoding="utf-8")
        build = Path(self.tmp.name) / "build"
        build_gui = build.joinpath(*update.GUI_REL)
        build_gui.mkdir(parents=True)
        (build_gui / "package.json").write_text("{}", encoding="utf-8")
        (build_gui / "package-lock.json").write_text("{}", encoding="utf-8")

        ran: list[list[str]] = []
        update._stream = lambda args, cwd, step: ran.append(list(args)) or 0
        ok, why = update.prepare_deps(build, src)
        self.assertTrue(ok, why)
        self.assertFalse(ran, "зависимости ставили заново вместо связи: %s" % ran)
        self.assertTrue(build_gui.joinpath("node_modules").is_dir())

    def test_prepare_deps_installs_when_manifests_differ(self) -> None:
        """Манифесты разные ⇒ зависимости ставятся по-настоящему."""
        src = Path(self.tmp.name) / "src"
        gui = src.joinpath(*update.GUI_REL)
        gui.mkdir(parents=True)
        (gui / "node_modules").mkdir()
        (gui / "package.json").write_text('{"name": "старое"}', encoding="utf-8")
        (gui / "package-lock.json").write_text("{}", encoding="utf-8")
        build = Path(self.tmp.name) / "build"
        build_gui = build.joinpath(*update.GUI_REL)
        build_gui.mkdir(parents=True)
        (build_gui / "package.json").write_text('{"name": "новое"}', encoding="utf-8")
        (build_gui / "package-lock.json").write_text("{}", encoding="utf-8")

        ran: list[list[str]] = []
        update._stream = lambda args, cwd, step: ran.append(list(args)) or 0
        ok, why = update.prepare_deps(build, src)
        self.assertTrue(ok, why)
        self.assertTrue(ran, "зависимости не поставили — а манифесты разные")
        self.assertTrue(any("install" in part for part in ran[0]), ran[0])

    # ── журнал и статус ────────────────────────────────────────────────
    def test_log_records_steps(self) -> None:
        update._log("build", "собираю окно")
        update._log("build", "окно собрано", "ok")
        with update._lock:
            steps = list(update._steps)
        self.assertEqual(len(steps), 2)
        self.assertEqual(steps[0]["status"], "info")
        self.assertEqual(steps[1]["status"], "ok")
        self.assertTrue(update.LOG_FILE.is_file())

    def test_status_has_shape_for_the_window(self) -> None:
        update._log("repo", "исходники")
        result = update.status()
        for key in ("running", "steps", "installed", "available", "repo"):
            self.assertIn(key, result)
        self.assertFalse(result["running"])

    def test_steps_survive_a_window_restart(self) -> None:
        """После перезапуска окна шаги берутся из журнала на диске.

        Живой случай 24.11: окно перезапустили, а во вкладке было «обновление
        ещё не запускали — журнал пуст», хотя обновление шло и журнал лежал.
        """
        update._log("build", "собираю окно")
        update._log("build", "окно собрано", "ok")
        with update._lock:
            update._steps.clear()
        result = update.status()
        texts = [step.get("text") for step in result["steps"]]
        self.assertIn("окно собрано", texts)

    def test_npm_command_goes_through_cmd_on_windows(self) -> None:
        """npm на Windows — это .cmd: его надо звать через cmd.exe."""
        command = update._npm(["run", "build"])
        if os.name == "nt":
            self.assertIn("/c", command)
            self.assertTrue(any("npm" in part.lower() for part in command))
        else:
            self.assertTrue(any("npm" in part.lower() for part in command))


if __name__ == "__main__":
    unittest.main()
