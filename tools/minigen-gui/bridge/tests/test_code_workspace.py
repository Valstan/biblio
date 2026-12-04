r"""Приёмка: два агента в двух репозиториях не наезжают друг на друга.

Запуск:  python -m unittest discover -s bridge/tests -t . -v

Живой случай 04.12: ходы агентов идут **в своих потоках** (промт КАРМАНА
#471: ход агента — это десятки секунд, и нитки круга идут параллельно), а
`minigen_code.REPO` — модульная переменная. Два агента в двух репозиториях
наезжали друг на друга: агент проекта «ideas» искал не в своём
`D:\valstan\REPO\ideas`, а в снапшотах `.tmp/` репозитория МиниГена — и
говорил об этом прямо в чате («живая папка мне не видна»).

Значит, подмена репозитория обязана быть **под замком**: пока идёт команда
агента, репозиторий не переключит никто. Замок — реентрантный: команда
агента может вызвать другую команду `code.*` (вложенный `workspace`).
"""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_code as code  # noqa: E402


class WorkspaceRaceTest(unittest.TestCase):
    """Подмена репозитория — под замком."""

    def test_two_agents_do_not_mix_repositories(self) -> None:
        """Пока идёт команда одного агента, репозиторий не переключит другой."""
        first_inside = threading.Event()
        may_check = threading.Event()
        seen: list[str] = []

        def first_agent() -> None:
            with code.workspace(Path("D:/repo/ideas")):
                first_inside.set()
                may_check.wait(5)
                seen.append(str(code.REPO))

        def second_agent() -> None:
            first_inside.wait(5)
            with code.workspace(Path("D:/repo/trener")):
                seen.append(str(code.REPO))

        one = threading.Thread(target=first_agent)
        two = threading.Thread(target=second_agent)
        one.start()
        two.start()
        time.sleep(0.3)          # второй агент упёрся в замок
        may_check.set()
        one.join(10)
        two.join(10)

        self.assertEqual(seen[0], str(Path("D:/repo/ideas")),
                         "первый агент должен видеть свой репозиторий")
        self.assertEqual(len(seen), 2, "оба агента должны закончить работу")

    def test_nested_workspace_does_not_deadlock(self) -> None:
        """Вложенный `workspace` (команда агента зовёт другую) — не тупик."""
        with code.workspace(Path("D:/repo/ideas")):
            with code.workspace(Path("D:/repo/ideas/sub")):
                inner = str(code.REPO)
            outer = str(code.REPO)
        self.assertEqual(inner, str(Path("D:/repo/ideas/sub")))
        self.assertEqual(outer, str(Path("D:/repo/ideas")))
        self.assertEqual(str(code.REPO), str(code.DEFAULT_REPO),
                         "после выхода репозиторий возвращается прежний")


if __name__ == "__main__":
    unittest.main()
