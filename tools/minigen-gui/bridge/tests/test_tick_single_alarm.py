"""Тесты «будильник ТИК-ТАК на машине — ровно один».

Запуск:  python -m unittest discover -s bridge/tests -t . -v

Что здесь проверяется (живой случай 01.12, 03:00):

- программа поднимает мост в **двух** экземплярах — окно (stdio) и фоновый
  режим (`--daemon`, автозапуск при входе в Windows); оба создают `Bridge`,
  а значит — оба подняли бы службу ТИК-ТАК ⇒ два будильника и двойные
  посылки в одну нитку;
- блокировку будильника получает **один** процесс: второй молчит и не
  заводит поток службы;
- блокировка **не протухает**: упавший владелец её отпускает (снимает ОС,
  а не файл-флаг) — иначе после падения будильник не поднялся бы вовсе;
- «кто будильник» видно в статусе — чтобы не гадать, от кого пришла посылка.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BRIDGE_DIR))

import minigen_bridge as bridge   # noqa: E402
import minigen_tick as tick       # noqa: E402


class _FakeCore:
    """Журнал программы — собираем строки, а не пишем в живой журнал."""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def log(self, message: str) -> None:
        self.messages.append(str(message))


class _FakeBridge:
    """Минимальный носитель методов `Bridge` (без тяжёлой инициализации)."""

    def __init__(self) -> None:
        self._tick_thread: threading.Thread | None = None
        self._tick_lock = None
        self._tick_stop = threading.Event()
        self.core = _FakeCore()

    def _tick_loop(self, stop: threading.Event) -> None:
        stop.wait(10)


class TickSingleAlarmTest(unittest.TestCase):
    """Будильник один: второй экземпляр программы молчит."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._orig_local = tick.LOCAL
        # ⚠️ Живая папка программы неприкосновенна: блокировка и пульс — туда.
        tick.LOCAL = Path(self.tmp.name)
        self.fakes: list[_FakeBridge] = []

    def tearDown(self) -> None:
        for fake in self.fakes:
            fake._tick_stop.set()
            if fake._tick_lock is not None:
                fake._tick_lock.release()
        tick.LOCAL = self._orig_local
        self.tmp.cleanup()

    def _bridge(self) -> _FakeBridge:
        fake = _FakeBridge()
        self.fakes.append(fake)
        return fake

    def test_first_instance_starts_the_service(self) -> None:
        first = self._bridge()
        bridge.Bridge.start_tick_service(first)
        self.assertIsNotNone(first._tick_thread, "первый экземпляр должен вести будильник")
        self.assertTrue(first._tick_lock.owned, "будильник должен взять блокировку")

    def test_second_instance_does_not_start_the_service(self) -> None:
        first = self._bridge()
        bridge.Bridge.start_tick_service(first)
        second = self._bridge()
        bridge.Bridge.start_tick_service(second)
        self.assertIsNone(second._tick_thread,
                          "второй экземпляр не должен заводить свой будильник")
        self.assertFalse(second._tick_lock.owned if second._tick_lock else False,
                         "второй экземпляр не должен владеть блокировкой")
        self.assertTrue(any("будильник ведёт другой экземпляр" in m
                            for m in second.core.messages),
                        "второй экземпляр должен сказать в журнал, кто будильник: %s"
                        % second.core.messages)

    def test_lock_is_not_left_by_a_dead_process(self) -> None:
        """Упавший будильник не должен оставить блокировку (иначе — тишина)."""
        code = (
            "import sys; sys.path.insert(0, %r); import minigen_tick as t; "
            "t.LOCAL = __import__('pathlib').Path(%r); "
            "print('ok' if t.alarm_lock().acquire() else 'no')"
            % (str(BRIDGE_DIR), str(Path(self.tmp.name)))
        )
        res = subprocess.run([sys.executable, "-c", code],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual((res.stdout or "").strip(), "ok",
                         "дочерний процесс не взял блокировку: %s" % res.stderr[-200:])
        mine = tick.alarm_lock()
        try:
            self.assertTrue(mine.acquire(),
                            "после смерти владельца блокировка должна освободиться")
        finally:
            mine.release()

    def test_alarm_owner_is_visible(self) -> None:
        first = self._bridge()
        bridge.Bridge.start_tick_service(first)
        owner = tick.alarm_owner()
        self.assertEqual(owner.get("pid"), os.getpid(),
                         "в статусе должен быть виден владелец будильника")
        self.assertTrue(owner.get("alive"))


if __name__ == "__main__":
    unittest.main()
