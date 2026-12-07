"""Тесты переключателя обслуживания главного десктопа (заказ владельца 07.12.2026).

Запуск:  python -m unittest discover -s bridge/tests -t . -v

Что проверяем:

1. **Маркер — общий с лайт-версией**: `minigen-account-owner.json` в папке
   состояния сторожей; его читает и полная версия (`minimax-autheal.py`).
2. **Состояние честно**: `owner=lite` + живой pid ⇒ «лайт-версия»; `owner=full`
   ⇒ «полная версия»; мёртвый pid ⇒ «никто» (маркер пустой).
3. **Переключение «на лайт»** поднимает службу лайт-версии и дожидается
   живого владельца маркера; без установленной лайт-версии — честный отказ.
4. **Переключение «на полную»** возвращает маркер (`owner=full`, pid 0) и
   отпускает службу лайт-версии.
5. **Мост знает эти команды** (`owner.status` / `owner.switch`) — иначе кнопка
   в окне ничего не сделает.

⚠️ Настройки машины не трогаем: путь к маркеру и к лайт-версии подменяются.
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

import minigen_owner as owner   # noqa: E402


class OwnerSwitchTest(unittest.TestCase):
    """Маркер владельца ротации главного десктопа."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.marker = root / "minigen-account-owner.json"
        self.lite_dir = root / "minigen-lite"
        self.lite_dir.mkdir(parents=True, exist_ok=True)
        self._old = (owner.OWNER_FILE, owner.LITE_DIR, owner.LITE_DAEMON,
                     owner.TAKE_TIMEOUT, owner.RELEASE_TIMEOUT)
        owner.OWNER_FILE = self.marker
        owner.LITE_DIR = self.lite_dir
        owner.LITE_DAEMON = self.lite_dir / "minigen_lite_daemon.py"
        owner.TAKE_TIMEOUT = 3
        owner.RELEASE_TIMEOUT = 2

    def tearDown(self) -> None:
        (owner.OWNER_FILE, owner.LITE_DIR, owner.LITE_DAEMON,
         owner.TAKE_TIMEOUT, owner.RELEASE_TIMEOUT) = self._old
        self.tmp.cleanup()

    # ── маркер ───────────────────────────────────────────────────────────────

    def test_marker_roundtrip(self) -> None:
        self.assertTrue(owner.write_owner("lite", "тест", pid=123))
        data = owner.read_owner()
        self.assertEqual(data.get("owner"), "lite")
        self.assertEqual(int(data.get("pid") or 0), 123)
        self.assertTrue((self.marker.name))

    def test_missing_marker_is_empty(self) -> None:
        self.assertEqual(owner.read_owner(), {})

    # ── состояние ────────────────────────────────────────────────────────────

    def test_status_says_full_by_default(self) -> None:
        owner.write_owner("full", "обычное состояние", pid=0)
        status = owner.status()
        self.assertEqual(status["owner"], "full")
        self.assertEqual(status["service"], "полная версия")

    def test_status_says_lite_with_live_owner(self) -> None:
        owner.write_owner("lite", "окно лайт-версии", pid=os.getpid())
        status = owner.status()
        self.assertEqual(status["owner"], "lite")
        self.assertTrue(status["alive"])
        self.assertEqual(status["service"], "лайт-версия")

    def test_status_says_nobody_when_owner_died(self) -> None:
        owner.write_owner("lite", "окно закрыли", pid=999999)
        status = owner.status()
        self.assertEqual(status["owner"], "lite")
        self.assertFalse(status["alive"])
        self.assertIn("никто", status["service"])

    def test_pid_alive(self) -> None:
        self.assertTrue(owner.pid_alive(os.getpid()))
        self.assertFalse(owner.pid_alive(999999))
        self.assertFalse(owner.pid_alive(0))

    # ── переключение ─────────────────────────────────────────────────────────

    def test_switch_to_lite_without_installed_lite_is_honest(self) -> None:
        owner.LITE_DAEMON = self.lite_dir / "нет-такого.py"
        res = owner.switch("lite")
        self.assertFalse(res["ok"])
        self.assertIn("не установлена", res["why"])

    def test_switch_to_lite_waits_for_live_owner(self) -> None:
        owner.LITE_DAEMON.write_text("# заглушка службы\n", encoding="utf-8")
        seen: dict[str, object] = {}

        def fake_start(take: bool = False) -> tuple[bool, str]:
            # Служба взяла маркер на себя (как это делает minigen_lite_daemon.py).
            seen["take"] = take
            owner.write_owner("lite", "служба лайт-версии", pid=os.getpid())
            return True, "служба поднята"

        old_start = owner.start_lite_daemon
        owner.start_lite_daemon = fake_start
        try:
            res = owner.switch("lite")
        finally:
            owner.start_lite_daemon = old_start
        self.assertTrue(res["ok"], res.get("why"))
        self.assertEqual(res["status"]["owner"], "lite")
        self.assertEqual(res["status"]["service"], "лайт-версия")
        # ⚠️ Служба обязана стартовать с `--take`: иначе она увидит в маркере
        #    `owner=full` и выйдет сама — переключение не сработает.
        self.assertTrue(seen.get("take"),
                        "служба должна подниматься с take=True")

    def test_switch_to_lite_keeps_a_live_owner(self) -> None:
        # Уже есть живой владелец маркера ⇒ вторую копию не поднимаем
        # (две копии жегли бы аккаунты из пула подряд).
        owner.LITE_DAEMON.write_text("# заглушка службы\n", encoding="utf-8")
        owner.write_owner("lite", "окно лайт-версии", pid=os.getpid())
        called: list[bool] = []

        def fake_start(take: bool = False) -> tuple[bool, str]:
            called.append(take)
            return True, "не должна вызываться"

        old_start = owner.start_lite_daemon
        owner.start_lite_daemon = fake_start
        try:
            res = owner.switch("lite")
        finally:
            owner.start_lite_daemon = old_start
        self.assertTrue(res["ok"], res.get("why"))
        self.assertEqual(called, [])

    def test_switch_to_full_returns_marker(self) -> None:
        owner.write_owner("lite", "окно лайт-версии", pid=os.getpid())
        old_stop = owner.stop_lite_daemon
        owner.stop_lite_daemon = lambda: (True, "службы не было")
        try:
            res = owner.switch("full")
        finally:
            owner.stop_lite_daemon = old_stop
        self.assertTrue(res["ok"], res.get("why"))
        data = owner.read_owner()
        self.assertEqual(data.get("owner"), "full")
        self.assertEqual(int(data.get("pid") or 0), 0)

    def test_switch_rejects_unknown_target(self) -> None:
        res = owner.switch("что-то")
        self.assertFalse(res["ok"])

    # ── мост ─────────────────────────────────────────────────────────────────

    def test_bridge_registers_the_commands(self) -> None:
        source = (BRIDGE_DIR / "minigen_bridge.py").read_text(encoding="utf-8")
        self.assertIn('"owner.status": self.cmd_owner_status', source)
        self.assertIn('"owner.switch": self.cmd_owner_switch', source)
        self.assertIn("def cmd_owner_status", source)
        self.assertIn("def cmd_owner_switch", source)

    def test_marker_name_is_the_same_as_in_the_lite_version(self) -> None:
        # ⚠️ Расхождение имён ⇒ полная и лайт версии перестанут видеть друг друга.
        self.assertEqual(owner.OWNER_FILE.name, "minigen-account-owner.json")
        self.assertEqual(owner.STATE_DIR.name, "mcode-web")


if __name__ == "__main__":
    unittest.main()
