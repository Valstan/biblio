r"""Приёмка: «того, чего нет» — **отказ**, а не сбой программы.

Запуск:  python -m unittest discover -s bridge/tests -t .

Живой случай 06.12 (промт КАРМАНА #1442, раздел `biblio`): команда спросила
сессию `mvs_c4e88968`, которой уже не было, и подняла `ValueError`. Мост считал
исключение **падением программы** (`__crash__` ⇒ вид `crash`), и в корзину
раздела уходила задача «ошибка программы «МиниГен»: починить код» — про
обычное «сессии нет», которое правкой кода **не** чинится. То же было 04.12
(#1124): «путь вне рабочего дерева».

Канон, который это правит:
- «программа не должна падать на том, чего нет» (промт #1187) — отказ
  приходит исключением `Refusal` (его завели для отказа по существу в
  #1124), а мост отличает его от сбоя;
- «отказ — с подсказкой» (промт #1403): отказ говорит, **куда идти**;
- правило #185 остаётся в силе: **настоящий** сбой моста — вид `crash`.

⚠️ После рефакторинга основной версии (08.12.2026) подсистема сессий в мосте
вырезана ⇒ проверяем тот же канон на **живых командах нового ядра**: демоны и
папка. Смысл правила прежний, предмет — новый.

Что проверяем:
1. «нет такого демона» ⇒ отказ (`__failed__`), **не** сбой (`__crash__` нет,
   вид отчёта — `tool`), и отчёт не уходит в корзину как «починить код»;
2. отказ **называет**, куда идти (живые демоны / какая команда покажет список);
3. «нет такой папки» ⇒ то же;
4. неизвестная команда ⇒ тоже не сбой программы;
5. настоящий сбой остаётся сбоем — различение «отказ / сбой» не размыто.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_bridge as bridge_mod  # noqa: E402
import minigen_errors as errors_mod   # noqa: E402


class _FakeCore:
    """Подделка ядра: отчёты о вызовах (вид отчёта — что и проверяем)."""

    def __init__(self):
        self.reports: list[tuple] = []

    def areas(self):
        return []

    def report(self, level: str, kind: str, text: str, area: str = "",
               source: str = "") -> None:
        self.reports.append((level, kind, text))

    def log(self, text: str) -> None:
        pass


class MissingIsRefusalTest(unittest.TestCase):
    """«Того, чего нет» — отказ; настоящий сбой — сбой."""

    def _bridge(self):
        bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        core = _FakeCore()
        bridge.core = core
        bridge.mods = {"core": core}
        bridge.handlers = bridge._build_handlers()
        return bridge, core

    def test_missing_daemon_is_a_refusal_not_a_crash(self) -> None:
        """«Демона нет» ⇒ отказ, а не «починить код»."""
        bridge, core = self._bridge()

        res = bridge.dispatch("daemons.start", {"name": "выдуманный демон"})

        self.assertNotIn("__crash__", res,
                         "«демона нет» не сбой программы: %s" % res)
        self.assertTrue(res.get("__failed__"), "отказ должен быть помечен: %s" % res)
        self.assertIn("нет такого демона", str(res.get("error") or ""),
                      "отказ должен называть, чего нет: %s" % res)
        kinds = [kind for (_level, kind, _text) in core.reports]
        self.assertNotIn(errors_mod.KIND_CRASH, kinds,
                         "вид отчёта — не crash (иначе уходит задача «починить код»): %s"
                         % kinds)

    def test_refusal_says_where_to_go(self) -> None:
        """Отказ — с подсказкой (#1403): где искать вместо несуществующего."""
        bridge, _core = self._bridge()

        res = bridge.dispatch("daemons.start", {"name": "выдуманный демон"})

        text = str(res.get("error") or "")
        self.assertIn("лечащий", text,
                      "отказ должен назвать живые демоны: %s" % text)
        self.assertIn("daemons.status", text,
                      "отказ должен сказать, какой командой смотреть: %s" % text)

    def test_missing_folder_is_a_refusal_not_a_crash(self) -> None:
        """«Папки нет» ⇒ тоже отказ, не сбой."""
        bridge, core = self._bridge()

        res = bridge.dispatch("app.open_folder", {"path": "C:/нет/такой/папки"})

        self.assertNotIn("__crash__", res,
                         "«папки нет» не сбой программы: %s" % res)
        self.assertTrue(res.get("__failed__"), "отказ должен быть помечен: %s" % res)
        self.assertIn("нет такой папки", str(res.get("error") or ""),
                      "отказ должен называть, чего нет: %s" % res)
        kinds = [kind for (_level, kind, _text) in core.reports]
        self.assertNotIn(errors_mod.KIND_CRASH, kinds,
                         "вид отчёта — не crash: %s" % kinds)

    def test_unknown_command_is_not_a_crash(self) -> None:
        """Неизвестная команда — отказ, а не падение моста."""
        bridge, core = self._bridge()

        res = bridge.dispatch("такой.команды.нет", {})

        self.assertNotIn("__crash__", res, "неизвестная команда — не сбой: %s" % res)
        self.assertTrue(res.get("__failed__"), "отказ должен быть помечен: %s" % res)
        kinds = [kind for (_level, kind, _text) in core.reports]
        self.assertNotIn(errors_mod.KIND_CRASH, kinds,
                         "вид отчёта — не crash: %s" % kinds)

    def test_a_real_crash_is_still_a_crash(self) -> None:
        """Правило #185 живо: настоящий сбой моста — вид `crash`."""
        bridge, core = self._bridge()

        def boom(_args):
            raise RuntimeError("упало по-настоящему")

        bridge.handlers = {"boom": boom}
        res = bridge.dispatch("boom", {})

        self.assertTrue(res.get("__crash__"),
                        "настоящий сбой должен остаться сбоем: %s" % res)
        kinds = [kind for (_level, kind, _text) in core.reports]
        self.assertIn(errors_mod.KIND_CRASH, kinds,
                      "вид отчёта настоящего сбоя — crash: %s" % kinds)


if __name__ == "__main__":
    unittest.main()
