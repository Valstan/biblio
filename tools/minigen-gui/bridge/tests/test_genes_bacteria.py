"""Обмен обновлениями по модели бактерий (заказ владельца 29.11).

Владелец: «научи миниген обмениваться обновлениями так же как бактерии
обмениваются своими и чужими заимствованными генами».

Бактерия несёт своё ядро и **плазмиду** — маленький кусок чужого кода,
который можно передать другому. Так и копия «МиниГена»:

- своё ядро — её ветка (обновление из родителя не вливается, PR #284);
- чужая плазмида — **ген**: предложение, а решение — за человеком;
- ген-обновление несёт **цель** (коммит программы), а берущая копия
  пересчитывает патч под **свою** базу (своё ядро могло уехать);
- ген, выросший на чужом гене, помнит это (`carries`) — «ген внутри гена».

Здесь — настоящий git, без сети.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BRIDGE_DIR))

import minigen_genes as genes      # noqa: E402
import minigen_lineage as lineage  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise AssertionError("git %s: %s" % (" ".join(args), proc.stderr))
    return (proc.stdout or "").strip()


class BacteriaExchangeTest(unittest.TestCase):
    """Ген-обновление и «ген внутри гена»."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        # пул генов — обычная папка (локальный режим)
        self.pool = root / "pool"
        (self.pool / "genes").mkdir(parents=True)
        self._old_pool = genes.pool_dir
        self._old_instance = lineage.INSTANCE_FILE
        self._old_ledger = lineage.LEDGER_FILE
        self._old_repo_root = genes.code.repo_root
        self._old_local = os.environ.get("LOCALAPPDATA")
        self._old_local_mode = genes._local_mode
        genes.pool_dir = lambda: self.pool
        # локальный режим: пул — обычная папка, наружу не уходит (тест без сети)
        genes._local_mode = lambda: True
        lineage.INSTANCE_FILE = root / "instance.json"
        lineage.LEDGER_FILE = root / "lineage.jsonl"
        os.environ["LOCALAPPDATA"] = str(root / "local")
        lineage._write_json(lineage.INSTANCE_FILE, {
            "instance_id": "mg-abcdef12", "family": "minigen", "generation": 1,
            "birth": 1, "fork_of": {"commit": "abc1234", "installed_at": 1},
            "parent": {}, "genes": [],
        })
        # репозиторий программы: первый коммит + новый
        self.program = root / "program"
        self.program.mkdir()
        _git(self.program, "init", "-q", "-b", "master")
        _git(self.program, "config", "user.email", "probe@example.invalid")
        _git(self.program, "config", "user.name", "probe")
        (self.program / "file.txt").write_text("первая версия\n", encoding="utf-8")
        _git(self.program, "add", "-A")
        _git(self.program, "commit", "-q", "-m", "первый")
        self.base = _git(self.program, "rev-parse", "HEAD")
        (self.program / "new.txt").write_text("новый модуль\n", encoding="utf-8")
        _git(self.program, "add", "-A")
        _git(self.program, "commit", "-q", "-m", "программа: новый модуль")
        self.target = _git(self.program, "rev-parse", "HEAD")
        genes.code.repo_root = lambda: self.program
        genes._own_source = lambda repo: {"ref": "master", "remote": "origin",
                                          "branch": "master", "kind": "программа"}

    def tearDown(self) -> None:
        genes.pool_dir = self._old_pool
        lineage.INSTANCE_FILE = self._old_instance
        lineage.LEDGER_FILE = self._old_ledger
        genes.code.repo_root = self._old_repo_root
        genes._local_mode = self._old_local_mode
        if self._old_local is None:
            os.environ.pop("LOCALAPPDATA", None)
        else:
            os.environ["LOCALAPPDATA"] = self._old_local
        self.tmp.cleanup()

    # ── ген-обновление ─────────────────────────────────────────────────
    def test_update_gene_names_the_target(self) -> None:
        """Ген-обновление несёт цель: коммит программы и список файлов."""
        result = genes.publish_update(title="обновление программы",
                                      from_commit=self.base)
        self.assertTrue(result.get("ok"), result)
        manifest = result["manifest"]
        self.assertEqual(manifest["kind"], genes.UPDATE_GENE_KIND)
        self.assertEqual(manifest["target_commit"], self.target)
        self.assertEqual(manifest["base_commit"], self.base)
        self.assertIn("new.txt", manifest["files"])
        # и он лежит в пуле — как обычный ген
        listed = genes.list_genes()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["kind"], genes.UPDATE_GENE_KIND)

    def test_update_gene_needs_a_starting_point(self) -> None:
        """Без точки отсчёта ген унёс бы всю историю — не публикуем."""
        result = genes.publish_update(title="обновление программы")
        self.assertIn("error", result)

    def test_update_gene_remembers_the_last_publication(self) -> None:
        """Вторая публикация идёт от первой точки — гены не перекрываются."""
        first = genes.publish_update(title="первое", from_commit=self.base)
        self.assertTrue(first.get("ok"), first)
        (self.program / "second.txt").write_text("ещё\n", encoding="utf-8")
        _git(self.program, "add", "-A")
        _git(self.program, "commit", "-q", "-m", "программа: ещё")
        second = genes.publish_update(title="второе")
        self.assertTrue(second.get("ok"), second)
        self.assertEqual(second["manifest"]["base_commit"], self.target)
        self.assertIn("second.txt", second["manifest"]["files"])

    # ── патч пересчитывается под свою базу ──────────────────────────────
    def test_patch_is_recomputed_for_the_borrower(self) -> None:
        """Копия берёт ген обновления: патч — от **общего предка**, а не чужой.

        ⚠️ Так и работает бактерия: плазмиду прикладывают к своему ядру, а не
        к чужому. Чужой патч «с нуля» копии, чьё ядро ушло вперёд, не пришёлся бы.
        """
        copy = Path(self.tmp.name) / "copy"
        _git(Path(self.tmp.name), "clone", "-q", str(self.program), str(copy))
        _git(copy, "config", "user.email", "probe@example.invalid")
        _git(copy, "config", "user.name", "probe")
        # копия — со своей точки (как живая копия: своё ядро, свой форк)
        _git(copy, "checkout", "-q", self.base)
        # своё изменение в копии — её ядро ушло вперёд
        (copy / "mine.txt").write_text("правка копии\n", encoding="utf-8")
        _git(copy, "add", "-A")
        _git(copy, "commit", "-q", "-m", "копия: своя правка")
        manifest = {"kind": genes.UPDATE_GENE_KIND, "target_commit": self.target,
                    "target_repo": "", "target_url": "file:///%s"
                    % str(self.program).replace("\\", "/"),
                    "target_branch": "master"}
        diff, why = genes._update_patch(manifest, copy)
        self.assertTrue(diff.strip(), why)
        text = diff.decode("utf-8", errors="replace")
        self.assertIn("new.txt", text)
        # а своей правки копии в чужом патче нет — это не её код
        self.assertNotIn("mine.txt", text)

    # ── ген внутри гена ─────────────────────────────────────────────────
    def test_a_gene_remembers_the_genes_it_grew_on(self) -> None:
        """Ген, выросший на чужом гене, помнит это (`carries`).

        ⚠️ Бактерия с плазмидой, внутри которой чужая: сосед должен видеть,
        что забирает не только своё, но и заимствованное.
        """
        data = json.loads(lineage.INSTANCE_FILE.read_text(encoding="utf-8"))
        data["genes"] = [{"gene": "gene-mg-99999999-001", "id": "gene-mg-99999999-001",
                          "title": "чужой ген", "author": "mg-99999999",
                          "commit": "aaa", "base_commit": "bbb", "branch": "x",
                          "ts": 1}]
        lineage._write_json(lineage.INSTANCE_FILE, data)
        old_diff = genes._current_diff
        genes._current_diff = lambda: (b"--- a/x.py\n+++ b/x.py\n+stroka\n", ["x.py"])
        try:
            result = genes.publish("Моя наработка", summary="суть")
        finally:
            genes._current_diff = old_diff
        self.assertTrue(result.get("ok"), result)
        self.assertIn("gene-mg-99999999-001", result["manifest"].get("carries", []))


if __name__ == "__main__":
    unittest.main()
