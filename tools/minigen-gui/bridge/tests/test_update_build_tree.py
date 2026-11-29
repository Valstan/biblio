"""Дерево сборки обновления — на настоящем git (живой случай 29.11).

Заказ владельца: обновление из окна отказывалось работать, когда в исходниках
были чужие правки («в исходниках есть незакоммиченные правки — обновление
чужую работу не трогает; разберись с ними и повтори») или когда исходники
были на ветке агента («переключитесь на master»).

Решение: обновление собирает окно и раскатывает программу в **отдельном
дереве** (`build-src`) на коммите своей ветки. Дерево агента не трогают
**вовсе** — ни ветку, ни файлы.

Проверяем на настоящем git (никаких подмен `_git`):
- дерево сборки заводится отдельным worktree, detached, на своей ветке;
- идёт за своей веткой (новый коммит ⇒ дерево сборки на нём);
- ветка и правки агента остаются целы;
- обновление не ждёт, что дерево агента чистое.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BRIDGE_DIR))

import minigen_update as update  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    """Git без исключений: команда должна отработать."""
    res = subprocess.run(["git", "-C", str(repo)] + list(args),
                         capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=120)
    if res.returncode != 0:
        raise AssertionError("git %s не прошёл: %s"
                             % (" ".join(args), (res.stderr or "").strip()))
    return (res.stdout or "").strip()


class BuildTreeTest(unittest.TestCase):
    """Дерево сборки: отдельное, своё, чужое дерево не трогает."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-b", "master")
        _git(self.repo, "config", "user.email", "test@example.com")
        _git(self.repo, "config", "user.name", "Приёмка")
        (self.repo / "file.txt").write_text("первый", encoding="utf-8")
        _git(self.repo, "add", "file.txt")
        _git(self.repo, "commit", "-m", "первый коммит")
        self._old_local = update.LOCAL
        update.LOCAL = self.root / "local"
        update.LOCAL.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        update.LOCAL = self._old_local
        self.tmp.cleanup()

    # ── дерево сборки ──────────────────────────────────────────────────
    def test_build_tree_is_a_separate_detached_worktree(self) -> None:
        """Дерево сборки — отдельное дерево, detached, на коммите своей ветки."""
        ok, why = update.prepare_build_tree(self.repo, "master")
        self.assertTrue(ok, why)
        build = update.build_dir()
        self.assertTrue(build.is_dir(), "дерево сборки не завелось: %s" % build)
        self.assertEqual(_git(build, "rev-parse", "HEAD"),
                         _git(self.repo, "rev-parse", "master"))
        # detached: не ветка, а конкретный коммит (иначе сборка взяла бы метку
        # ветки агента — та самая беда, что чинится).
        self.assertEqual(_git(build, "rev-parse", "--abbrev-ref", "HEAD"), "HEAD")
        # и оно зарегистрировано деревом этого репозитория
        self.assertTrue(update._worktree_registered(self.repo, build))

    def test_build_tree_follows_own_branch(self) -> None:
        """Новый коммит своей ветки ⇒ дерево сборки переезжает на него."""
        ok, why = update.prepare_build_tree(self.repo, "master")
        self.assertTrue(ok, why)
        build = update.build_dir()
        (self.repo / "second.txt").write_text("второй", encoding="utf-8")
        _git(self.repo, "add", "second.txt")
        _git(self.repo, "commit", "-m", "второй коммит")
        ok, why = update.prepare_build_tree(self.repo, "master")
        self.assertTrue(ok, why)
        self.assertEqual(_git(build, "rev-parse", "HEAD"),
                         _git(self.repo, "rev-parse", "master"))

    def test_agent_tree_is_untouched(self) -> None:
        """Ветка агента и его правки остаются целы."""
        _git(self.repo, "checkout", "-b", "work/agent")
        (self.repo / "file.txt").write_text("правка агента", encoding="utf-8")
        agent_commit = _git(self.repo, "rev-parse", "HEAD")

        ok, why = update.prepare_build_tree(self.repo, "master")
        self.assertTrue(ok, why)

        # ветка агента — на месте, правка — на месте, коммит — тот же
        self.assertEqual(_git(self.repo, "rev-parse", "--abbrev-ref", "HEAD"),
                         "work/agent")
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), agent_commit)
        self.assertEqual((self.repo / "file.txt").read_text(encoding="utf-8"),
                         "правка агента")
        # а дерево сборки — чистое и на своей ветке
        build = update.build_dir()
        self.assertEqual(_git(build, "rev-parse", "HEAD"),
                         _git(self.repo, "rev-parse", "master"))
        self.assertEqual(_git(build, "status", "--porcelain"), "")

    def test_build_tree_is_reused_not_duplicated(self) -> None:
        """Второй раз дерево сборки не заводится заново — оно и обновляется."""
        ok, why = update.prepare_build_tree(self.repo, "master")
        self.assertTrue(ok, why)
        marker = update.build_dir() / "пометка.txt"
        marker.write_text("я тут", encoding="utf-8")
        ok, why = update.prepare_build_tree(self.repo, "master")
        self.assertTrue(ok, why)
        self.assertTrue(marker.is_file(), "дерево сборки пересоздали вместо обновления")

    def test_broken_build_tree_is_recreated(self) -> None:
        """Каталог дерева убрали (или он остался от прошлого) ⇒ заводим заново."""
        ok, why = update.prepare_build_tree(self.repo, "master")
        self.assertTrue(ok, why)
        build = update.build_dir()
        _git(self.repo, "worktree", "remove", "--force", str(build))
        ok, why = update.prepare_build_tree(self.repo, "master")
        self.assertTrue(ok, why)
        self.assertEqual(_git(update.build_dir(), "rev-parse", "HEAD"),
                         _git(self.repo, "rev-parse", "master"))


if __name__ == "__main__":
    unittest.main()
