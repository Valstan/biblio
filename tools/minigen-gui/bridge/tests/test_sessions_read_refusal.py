r"""Приёмка: «сессии нет» и «области нет» — **отказ**, а не сбой программы.

Запуск:  python -m unittest discover -s bridge/tests -t . -v

Живой случай 06.12 (промт КАРМАНА #1442, раздел `biblio`): `sessions.read`
спросил сессию `mvs_c4e88968`, которой уже не было (области свели в общий
десктоп, нитки перенесли), и поднял `ValueError`. Мост считал исключение
**падением программы** (`__crash__` ⇒ вид `crash`), и в корзину раздела уходила
задача «ошибка программы «МиниГен»: починить код» — про обычное «сессии нет»,
которое правкой кода **не** чинится.

Канон, который это правит:
- «программа не должна падать на том, чего нет» (промт КАРМАНА #1187) —
  отказ приходит исключением `Refusal` (его завели для отказа по существу в
  #1124), а мост отличает его от сбоя;
- «отказ — с подсказкой» (промт КАРМАНА #1403): отказ говорит, **куда идти**;
- правило #185 остаётся в силе: **настоящий** сбой моста — вид `crash`.

Что проверяем:
1. «сессии нет» ⇒ отказ (`__failed__`), **не** сбой (`__crash__` нет, вид отчёта
   — `tool`), и отчёт не уходит в корзину как «починить код»;
2. «области нет» ⇒ то же;
3. отказ **называет**, куда идти (живые сессии / живые области);
4. живая сессия читается как прежде (правка не сломала обычный путь);
5. настоящий сбой остаётся сбоем — различение «отказ / сбой» не размыто.
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_bridge as bridge_mod  # noqa: E402
import minigen_errors as errors_mod  # noqa: E402


class _FakeCon:
    """Подделка соединения с базой рантайма."""

    def close(self) -> None:
        pass


class _FakeCore:
    """Подделка ядра: области, база и отчёты о вызовах."""

    def __init__(self, areas=None, rows=None):
        self._areas = areas or []
        self._rows = rows or []
        self.reports: list[tuple] = []
        self.LOCAL = Path(".")

    def areas(self):
        return list(self._areas)

    def area_db(self, area_dir: Path) -> Path:
        return Path(area_dir) / "v2" / "sqlite" / "runtime-state.sqlite"

    def connect(self, db: Path):
        return _FakeCon()

    def rows(self, con, sql, args=()):
        return list(self._rows)

    def report(self, level: str, kind: str, text: str) -> None:
        self.reports.append((level, kind, text))

    def log(self, text: str) -> None:
        pass


class _FakeWatcher:
    """Подделка сторожа сессий: видны только живые сессии."""

    def __init__(self, sessions=None):
        self._sessions = sessions or []

    def sessions_of(self, area_dir: Path):
        return list(self._sessions)


class MissingIsRefusalTest(unittest.TestCase):
    """«Того, чего нет» — отказ; настоящий сбой — сбой."""

    def _bridge(self, areas=None, sessions=None, rows=None):
        bridge = bridge_mod.Bridge.__new__(bridge_mod.Bridge)
        core = _FakeCore(areas, rows)
        bridge.core = core
        bridge.mods = {"core": core,
                       "sessionwatch": _FakeWatcher(sessions)}
        bridge.handlers = bridge._build_handlers()
        return bridge, core

    def _areas(self):
        return [{"slug": "main", "title": "Main", "dir": Path("C:/areas/main")}]

    def _live(self):
        return [{"session_id": "mvs_live_001", "title": "Живая нитка"}]

    def test_missing_session_is_a_refusal_not_a_crash(self) -> None:
        """Живой случай 06.12 (#1442): сессии нет ⇒ отказ, а не «починить код»."""
        bridge, core = self._bridge(self._areas(), self._live())

        res = bridge.dispatch("sessions.read",
                              {"slug": "main", "session_id": "mvs_c4e88968"})

        self.assertNotIn("__crash__", res,
                         "«сессии нет» не сбой программы: %s" % res)
        self.assertTrue(res.get("__failed__"), "отказ должен быть помечен: %s" % res)
        self.assertIn("сессия не найдена", str(res.get("error") or ""),
                      "отказ должен называть, чего нет: %s" % res)
        kinds = [kind for (_level, kind, _text) in core.reports]
        self.assertNotIn(errors_mod.KIND_CRASH, kinds,
                          "вид отчёта — не crash (иначе уходит задача «починить код»): %s"
                          % kinds)

    def test_refusal_says_where_to_go(self) -> None:
        """Отказ — с подсказкой (#1403): где искать вместо несуществующей сессии."""
        bridge, _core = self._bridge(self._areas(), self._live())

        res = bridge.dispatch("sessions.read",
                              {"slug": "main", "session_id": "mvs_c4e88968"})

        text = str(res.get("error") or "")
        self.assertIn("mvs_live_001", text,
                      "отказ должен назвать живые сессии области: %s" % text)
        self.assertIn("sessions.list", text,
                      "отказ должен сказать, каким инструментом смотреть: %s" % text)

    def test_many_live_sessions_are_counted_not_listed(self) -> None:
        """После сведения областей живых сессий тысячи ⇒ отказ говорит их число.

        ⚠️ Живой замер 08.12: в общем десктопе `main` — **1397** живых сессий;
        перечислять шесть случайных id — шум, а не подсказка.
        """
        many = [{"session_id": "mvs_%04d" % i, "title": "Нитка"} for i in range(40)]
        bridge, _core = self._bridge(self._areas(), many)

        res = bridge.dispatch("sessions.read",
                              {"slug": "main", "session_id": "mvs_c4e88968"})

        text = str(res.get("error") or "")
        self.assertIn("40", text, "отказ должен назвать число живых сессий: %s" % text)
        self.assertIn("sessions.list", text,
                      "отказ должен сказать, каким инструментом смотреть: %s" % text)
        self.assertNotIn("mvs_0007", text,
                         "отказ не должен перечислять сессии тысячами: %s" % text)

    def test_missing_area_is_a_refusal_not_a_crash(self) -> None:
        """Области нет (после сведения областей) ⇒ тоже отказ, не сбой."""
        bridge, core = self._bridge(self._areas(), self._live())

        res = bridge.dispatch("sessions.read",
                              {"slug": "trener", "session_id": "mvs_live_001"})

        self.assertNotIn("__crash__", res,
                         "«области нет» не сбой программы: %s" % res)
        self.assertIn("нет такой области", str(res.get("error") or ""),
                      "отказ должен называть, чего нет: %s" % res)
        text = str(res.get("error") or "")
        self.assertIn("main", text,
                      "отказ должен назвать живые области: %s" % text)
        kinds = [kind for (_level, kind, _text) in core.reports]
        self.assertNotIn(errors_mod.KIND_CRASH, kinds,
                          "вид отчёта — не crash: %s" % kinds)

    def test_live_session_still_reads(self) -> None:
        """Живая сессия читается как прежде — правка не сломала обычный путь."""
        # ⚠️ Строки идут как `order by id desc` (свежие первыми), а команда
        # разворачивает их — потому в ответе сообщения идут по-старому.
        rows = [("assistant", 1700000001000, json.dumps({"msg_content": "ответ"})),
                ("user", 1700000000000, json.dumps({"msg_content": "привет"}))]
        bridge, _core = self._bridge(self._areas(), self._live(), rows)

        res = bridge.dispatch("sessions.read",
                              {"slug": "main", "session_id": "mvs_live_001"})

        self.assertNotIn("__crash__", res, "живая сессия — не сбой: %s" % res)
        self.assertNotIn("error", res, "живая сессия читается без отказа: %s" % res)
        self.assertEqual([m["text"] for m in res.get("messages") or []],
                         ["привет", "ответ"])

    def test_a_real_crash_is_still_a_crash(self) -> None:
        """Правило #185 живо: настоящий сбой моста — вид `crash`."""
        bridge, core = self._bridge(self._areas(), self._live())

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
