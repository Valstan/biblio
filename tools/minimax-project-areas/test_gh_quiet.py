"""Тихое обращение к GitHub: без окон терминала и без потока запросов.

⚠️ **Живой случай 05.12**: полосы смены спрашивали GitHub на каждый промт и
**без** `CREATE_NO_WINDOW` ⇒ каждое обращение открывало окно терминала, а
список PR меняется редко ⇒ поток запросов без нужды.

Проверяем:

- список PR берётся **из кэша**: два обращения подряд ⇒ **один** вызов `gh`;
- кэш **переживает перезапуск полосы** (полоса живёт одним проходом ⇒ кэш
  лежит на диске, а не в памяти);
- кэш живёт **полчаса** (и настраивается переменной окружения);
- вызов `gh` идёт **без окна** (`CREATE_NO_WINDOW`);
- поиск PR по пометке промта уважает «слитый» и порог номера.

Запуск: python tools/minimax-project-areas/test_gh_quiet.py
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CAROUSEL_DIR = Path(__file__).resolve().parent / "carousel"


def _load():
    spec = importlib.util.spec_from_file_location(
        "gh_quiet", str(CAROUSEL_DIR / "gh_quiet.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ghq = _load()


class QuietGitHubTest(unittest.TestCase):
    """Запросы к GitHub — тихие и редкие."""

    def setUp(self) -> None:
        self.calls: list[dict] = []
        self._orig_run = subprocess.run
        self._orig_ttl = ghq.TTL
        self._orig_dir = ghq.CACHE_DIR
        # ⚠️ Кэш полосы — машинный каталог программы; в приёмке пишем
        # во временную папку, чтобы не трогать живое состояние.
        self._tmp = Path(tempfile.mkdtemp(prefix="gh-quiet-test-"))
        ghq.CACHE_DIR = self._tmp

        def fake_run(cmd, **kwargs):
            self.calls.append({"cmd": cmd, **kwargs})
            payload = ('[{"number": 42, "merged_at": "2026-12-01T00:00:00Z", '
                       '"title": "fix: промт КАРМАНА #7", "body": ""}, '
                       '{"number": 41, "merged_at": null, '
                       '"title": "feat: промт КАРМАНА #8", "body": ""}]')
            return subprocess.CompletedProcess(cmd, 0, payload, "")

        subprocess.run = fake_run
        ghq._cache.clear()

    def tearDown(self) -> None:
        subprocess.run = self._orig_run
        ghq.TTL = self._orig_ttl
        ghq.CACHE_DIR = self._orig_dir
        ghq._cache.clear()
        shutil.rmtree(self._tmp, ignore_errors=True)

    # ── кэш: главное (заказ владельца — не лить запросы)

    def test_two_calls_one_request(self) -> None:
        """Два обращения подряд ⇒ в GitHub ушёл **один** запрос."""
        ghq.pulls("Valstan/biblio", "closed")
        ghq.pulls("Valstan/biblio", "closed")
        self.assertEqual(len(self.calls), 1, "список PR брали из GitHub заново")

    def test_cache_survives_process_restart(self) -> None:
        """Полоса живёт одним проходом ⇒ кэш должен пережить перезапуск.

        ⚠️ Живой случай 05.12: кэш в памяти умирал вместе с процессом
        полосы ⇒ список PR брался заново каждый проход.
        """
        ghq.pulls("Valstan/biblio", "closed")
        ghq._cache.clear()          # simulates a new lane process
        ghq.pulls("Valstan/biblio", "closed")
        self.assertEqual(len(self.calls), 1,
                         "новая полоса снова спросила GitHub — кэш не на диске")

    def test_cache_is_on_disk(self) -> None:
        """Кэш лежит файлом в машинном каталоге программы."""
        ghq.pulls("Valstan/biblio", "closed")
        files = list(ghq.CACHE_DIR.glob("gh-pr-*.json"))
        self.assertTrue(files, "файла кэша нет — кэш держится только в памяти")

    def test_cache_is_half_an_hour(self) -> None:
        """По умолчанию список считается свежим полчаса."""
        self.assertGreaterEqual(ghq.TTL, 30 * 60)

    def test_cache_ttl_from_environment(self) -> None:
        """Интервал настраивается переменной окружения."""
        script = (
            "import importlib.util, os, sys;"
            "os.environ['MINIGEN_GH_CACHE_TTL']='900';"
            "spec=importlib.util.spec_from_file_location('g', r'%s');"
            "m=importlib.util.module_from_spec(spec); spec.loader.exec_module(m);"
            "print(m.TTL)" % (CAROUSEL_DIR / "gh_quiet.py"))
        # ⚠️ Подменённый `subprocess.run` здесь не годится: вложенный запуск
        # пошёл бы через подмену ⇒ берём настоящий.
        subprocess.run = self._orig_run
        out = self._orig_run([sys.executable, "-c", script], capture_output=True,
                             text=True, timeout=60).stdout.strip()
        self.assertEqual(out.splitlines()[-1] if out else "", "900")

    def test_expired_cache_asks_again(self) -> None:
        """Кэш истёк ⇒ список берётся снова."""
        ghq.pulls("Valstan/biblio", "closed")
        ghq.TTL = 0
        ghq._cache.clear()
        ghq.pulls("Valstan/biblio", "closed")
        self.assertEqual(len(self.calls), 2)

    # ── тишина: окна терминала не появляются

    def test_call_is_without_window(self) -> None:
        """Вызов `gh` идёт с флагом «без окна»."""
        ghq.pulls("Valstan/biblio", "closed")
        flags = self.calls[0].get("creationflags") or 0
        expected = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.assertEqual(flags, expected,
                         "вызов gh без CREATE_NO_WINDOW ⇒ окно терминала")

    def test_git_status_is_without_window(self) -> None:
        """Проверка «грязного» дерева — тоже без окна."""
        ghq.status("C:/tmp")
        flags = self.calls[0].get("creationflags") or 0
        expected = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        self.assertEqual(flags, expected)

    # ── смысл не изменился

    def test_find_pr_by_prompt_mark(self) -> None:
        """PR находится по пометке промта в заголовке."""
        self.assertEqual(ghq.find_pr("Valstan/biblio", 7, "closed"), 42)

    def test_find_pr_requires_merged(self) -> None:
        """Открытый PR не считается слитым."""
        self.assertEqual(
            ghq.find_pr("Valstan/biblio", 8, "closed", require_merged=True), 0)

    def test_find_pr_respects_min_number(self) -> None:
        """Старый PR ниже порога не считается."""
        self.assertEqual(
            ghq.find_pr("Valstan/biblio", 7, "closed", min_number=42), 0)

    def test_find_pr_after_restart(self) -> None:
        """После «перезапуска полосы» ответ тот же — из кэша на диске."""
        self.assertEqual(ghq.find_pr("Valstan/biblio", 7, "closed"), 42)
        ghq._cache.clear()
        self.assertEqual(ghq.find_pr("Valstan/biblio", 7, "closed"), 42)
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
