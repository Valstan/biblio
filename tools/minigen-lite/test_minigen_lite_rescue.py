# -*- coding: utf-8 -*-
"""Приёмка спасательного восстановителя лайт-версии МиниГена.

Что проверяем (по заказу владельца от 09.12.2026):

1. **Пульс уходит каждые ~5 минут** — и в лайт-версию, и в журнал.
2. **Нет подтверждения 30 минут подряд ⇒ связь потеряна** — ровно на 30-й
   минуте ещё «жива», на 31-м — «потеряна».
3. **Признак заминки**: отказы `50110` идут больше 3–4 минут подряд ⇒
   заминка; идут меньше — не заминка.
4. **Восстановление**: при потере связи восстановитель (а) проверяет связь
   с MiniMax, (б) поднимает/перезапускает лайт-МиниГен. **Нити он не
   поднимает** — правило владельца (18.12.2026): лайт-версия только
   подменяет аккаунт, нити и сессии не продолжает и не завершает.
5. **Границы**: десктоп по умолчанию **не трогаем** (никогда не убиваем его
   процессы), `minimax-autheal.py` **не зовём**.

Запуск:

    python tools\\minigen-lite\\test_minigen_lite_rescue.py
"""

from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import minigen_lite_pulse as pulse  # noqa: E402
import minigen_lite_policy as policy  # noqa: E402
import minigen_lite_rescue as rescue  # noqa: E402


def _restore_policy(before: dict) -> None:
    """Вернуть правило владельца как было (приёмка правит флаги)."""
    policy.ALLOWED.clear()
    policy.ALLOWED.update(before)


class PulseChannelTests(unittest.TestCase):
    """Канал пульса: отправка, подтверждение, правило 30 минут."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="minigen-pulse-test-")
        self.state = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_pulse_reaches_journal(self) -> None:
        """Пульс уходит в журнал лайт-версии (его читает оператор)."""
        res = pulse.send_pulse(state_dir=self.state)
        self.assertTrue(res["ok"])
        log = (self.state / pulse.LITE_LOG_FILE).read_text(encoding="utf-8")
        self.assertIn(pulse.PULSE_MARK, log)
        self.assertIn("всё нормально", log)
        found = pulse.last_pulse_in_log(self.state)
        self.assertTrue(found["found"])
        self.assertIn("всё нормально", found["text"])

    def test_ack_is_written_by_receiver_only(self) -> None:
        """Подтверждение пишет **получатель**; отправитель своего не пишет."""
        pulse.send_pulse(state_dir=self.state)
        self.assertEqual(pulse.read_ack(self.state), {})
        data = pulse.write_ack(state_dir=self.state)
        self.assertIn("at_ms", data)
        self.assertEqual(pulse.read_ack(self.state)["at_ms"], data["at_ms"])

    def test_fresh_ack_means_link_alive(self) -> None:
        """Свежее подтверждение ⇒ связь жива."""
        pulse.write_ack(state_dir=self.state)
        st = pulse.pulse_status(self.state)
        self.assertFalse(st["stale"])
        self.assertLess(st["age_sec"], 60)

    def test_thirty_minutes_without_ack_means_link_lost(self) -> None:
        """Нет подтверждения 30 минут подряд ⇒ связь потеряна."""
        pulse.write_ack(state_dir=self.state)
        path = pulse.pulse_path(self.state)
        data = json.loads(path.read_text(encoding="utf-8"))
        # Ровно 30 минут — ещё жива (порог строго больше).
        data["at_ms"] = pulse.now_ms() - (30 * 60) * 1000
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(pulse.pulse_status(self.state)["stale"])
        # 31 минута — потеряна.
        data["at_ms"] = pulse.now_ms() - (31 * 60) * 1000
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertTrue(pulse.pulse_status(self.state)["stale"])

    def test_no_ack_at_all_means_lost(self) -> None:
        """Подтверждений не было вовсе ⇒ связь потеряна."""
        self.assertTrue(pulse.pulse_status(self.state)["stale"])

    def test_pulse_interval_is_five_minutes(self) -> None:
        """Частота пульса — 5 минут (заказ владельца)."""
        self.assertEqual(pulse.PULSE_INTERVAL_SEC, 300)
        self.assertEqual(pulse.PULSE_STALE_SEC, 1800)


class StallDetectionTests(unittest.TestCase):
    """Признак заминки: отказы 50110 больше 3–4 минут подряд."""

    def _refusal(self, mins_ago: int, code: int = 50110,
                 message: str = "insufficient balance (1008)") -> dict:
        return {"at_ms": pulse.now_ms() - mins_ago * 60 * 1000,
                "code": code, "message": message, "session": "mvs_x"}

    def test_no_refusals_is_not_stall(self) -> None:
        res = rescue.classify_stall([])
        self.assertFalse(res["stalled"])

    def test_short_burst_is_not_stall(self) -> None:
        """Два отказа за минуту — ещё не заминка."""
        res = rescue.classify_stall([self._refusal(1), self._refusal(0)])
        self.assertFalse(res["stalled"])

    def test_four_minutes_of_refusals_is_stall(self) -> None:
        """Отказы 4 минуты подряд ⇒ заминка."""
        res = rescue.classify_stall([self._refusal(4), self._refusal(2),
                                     self._refusal(0)])
        self.assertTrue(res["stalled"])
        self.assertGreaterEqual(res["span_sec"], 210)

    def test_two_minutes_apart_still_count_as_continuous(self) -> None:
        """Отказы через 2 минуты — тоже **подряд** (не «иногда раз в пять»).

        ⚠️ Не каждая нитка падает каждую минуту: между отказами бывают
        паузы до двух минут. Такая серия — непрерывная.

        Три отказа через 2 минуты дают span 4 минуты ⇒ заминка.
        """
        res = rescue.classify_stall([self._refusal(4), self._refusal(2),
                                     self._refusal(0)])
        self.assertTrue(res["stalled"])
        self.assertGreaterEqual(res["span_sec"], 210)

    def test_long_gap_is_not_continuous(self) -> None:
        """Отказы с большим разрывом — не заминка (это разные случаи)."""
        res = rescue.classify_stall([self._refusal(9), self._refusal(1)])
        self.assertFalse(res["stalled"])

    def test_epoch_refusal_is_not_balance_stall(self) -> None:
        """`50112` (смена входа) — не «аккаунт не переключается»."""
        res = rescue.classify_stall([self._refusal(5, code=50112,
                                                   message="Authentication session changed."),
                                     self._refusal(3, code=50112,
                                                   message="Authentication session changed."),
                                     self._refusal(1, code=50112,
                                                   message="Authentication session changed.")])
        self.assertFalse(res["stalled"])
        self.assertEqual(res["epoch_hits"], 3)

    def test_scan_reads_runtime_db(self) -> None:
        """Источник отказов — база рантайма (только чтение)."""
        with tempfile.TemporaryDirectory(prefix="minigen-db-test-") as tmp:
            prof = Path(tmp)
            db_dir = prof / "v2" / "sqlite"
            db_dir.mkdir(parents=True, exist_ok=True)
            import sqlite3
            con = sqlite3.connect(str(db_dir / "runtime-state.sqlite"))
            con.execute("create table local_runtime_sessions ("
                        "session_id text, error_code int, error_message text, "
                        "updated_at_ms int)")
            con.execute("create table local_runtime_turn_ingress ("
                        "session_id text, status text, accepted_at_ms int, "
                        "completed_at_ms int)")
            now = pulse.now_ms()
            con.execute("insert into local_runtime_sessions values (?,?,?,?)",
                        ("mvs_a", 50110, "insufficient balance (1008)", now))
            con.execute("insert into local_runtime_turn_ingress values (?,?,?,?)",
                        ("mvs_a", "failed", now, now))
            con.commit()
            con.close()
            found = rescue.scan_refusals(prof)
            self.assertTrue(found)
            self.assertTrue(any(r["code"] == 50110 for r in found))


class RecoveryLogicTests(unittest.TestCase):
    """Восстановление: связь, подъём лайта, пинок Bunny, границы."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="minigen-rescue-test-")
        self.state = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_recovery_triggers_on_lost_link(self) -> None:
        """Нет подтверждения 30+ минут ⇒ восстановитель срабатывает."""
        calls: list[str] = []
        # ⚠️ Правило владельца (18.12.2026) по умолчанию выключает
        # самовосстановление лайта. Здесь проверяется **порядок** действий
        # восстановителя (связь → лайт), поэтому механику включаем; отдельный
        # тест ниже проверяет, что по умолчанию лайт не поднимается.
        policy_before = dict(policy.ALLOWED)
        policy.ALLOWED["self_rescue"] = True
        self.addCleanup(_restore_policy, policy_before)

        class FakeCore:
            profile_dir = Path(self.state)
            state_dir = self.state

            def read_owner(self) -> dict:
                return {"owner": "lite", "pid": 0}

            def lite_daemon_pids(self) -> list[int]:
                return [4242]

            def lite_gui_pids(self) -> list[int]:
                return []

            def desktop_running(self) -> bool:
                return True

            def desktop_pids(self) -> list[int]:
                return [3316]      # десктоп по умолчанию — не трогаем!

            def acquire_instance_lock(self, name: str):
                return True, "ok"

            def release_instance_lock(self, name: str) -> None:
                pass

        core = FakeCore()
        # Подтверждение — давнее порога.
        pulse.write_ack(state_dir=self.state)
        path = pulse.pulse_path(self.state)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["at_ms"] = pulse.now_ms() - (40 * 60) * 1000
        path.write_text(json.dumps(data), encoding="utf-8")

        orig_check = rescue.check_vendor
        orig_restart = rescue.restart_lite
        orig_nudge = rescue.nudge_bunny
        try:
            rescue.check_vendor = lambda c: (calls.append("vendor"),
                                              {"ok": True, "why": "ок"})[1]
            rescue.restart_lite = lambda c, s=None: (
                calls.append("restart"), {"daemon": "поднят"})[1]
            rescue.nudge_bunny = lambda s=None: (
                calls.append("nudge"), {"ok": True, "why": "ушёл"})[1]
            rep = rescue.one_pass(core, state_dir=self.state)
        finally:
            rescue.check_vendor = orig_check
            rescue.restart_lite = orig_restart
            rescue.nudge_bunny = orig_nudge
        self.assertIsNotNone(rep["trigger"])
        self.assertIn("vendor", calls)
        self.assertIn("restart", calls)
        # ⚠️ Правило владельца (18.12.2026): нити не продолжаем ⇒ пинок
        # Bunny **не отправляется** (даже при потере связи).
        self.assertNotIn("nudge", calls)
        self.assertFalse(rep["nudge"].get("ok"))
        # Порядок замысла владельца: сначала связь, потом лайт.
        self.assertLess(calls.index("vendor"), calls.index("restart"))

    def test_no_trigger_when_link_alive_and_no_stall(self) -> None:
        """Пока пульс подтверждается — восстановитель не дёргает лайт."""

        class FakeCore:
            profile_dir = Path(self.state)
            state_dir = self.state

            def read_owner(self) -> dict:
                return {"owner": "lite", "pid": 4242}

            def lite_daemon_pids(self) -> list[int]:
                return [4242]

            def lite_gui_pids(self) -> list[int]:
                return [1]

            def desktop_running(self) -> bool:
                return True

            def desktop_pids(self) -> list[int]:
                return [3316]

        pulse.write_ack(state_dir=self.state)
        rep = rescue.one_pass(FakeCore(), state_dir=self.state)
        self.assertIsNone(rep["trigger"])
        self.assertEqual(rep["actions"], [])

    def test_desktop_process_is_never_killed(self) -> None:
        """Граница: десктоп по умолчанию (PID 3316) не трогаем.

        `restart_lite()` убивает **только** процессы лайт-версии — те, что
        нашёл `core.lite_daemon_pids()` / `core.lite_gui_pids()`. Процессы
        десктопа в этот список не попадают ⇒ `taskkill` по PID 3316 не
        выполняется.
        """
        killed: list[str] = []

        class FakeCore:
            profile_dir = Path(self.state)
            state_dir = self.state

            def lite_daemon_pids(self) -> list[int]:
                return [777]

            def lite_gui_pids(self) -> list[int]:
                return [888]

            def desktop_pids(self) -> list[int]:
                return [3316]

        orig_run = rescue.subprocess.run
        orig_spawn = rescue.spawn_pythonw
        orig_sleep = rescue.time.sleep
        try:
            rescue.subprocess.run = lambda args, **kw: (
                killed.extend(args), type("R", (), {"returncode": 0})())[1]
            rescue.spawn_pythonw = lambda script, args: 999
            rescue.time.sleep = lambda s: None
            rescue.restart_lite(FakeCore(), state_dir=self.state)
        finally:
            rescue.subprocess.run = orig_run
            rescue.spawn_pythonw = orig_spawn
            rescue.time.sleep = orig_sleep
        self.assertTrue(killed)
        self.assertFalse(any("3316" in " ".join(k) for k in killed),
                         "процесс десктопа по умолчанию не должен убиваться")

    def test_autheal_is_never_called(self) -> None:
        """Граница: `minimax-autheal.py` не зовём никогда.

        Проверяем **исполняемый код**, а не текст: имя лечащего может
        упоминаться в докстринге (там оно и упоминается — как запрет), но
        ни одна **команда** его не запускает.
        """
        import ast
        src = Path(rescue.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src, rescue.__file__)
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                doc = ast.get_docstring(node, clean=False)
                if doc:
                    docstrings.add(doc)
        offenders = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if "autheal" in node.value and node.value not in docstrings:
                    offenders.append(node.value)
        self.assertEqual(offenders, [],
                         "восстановитель не должен ссылаться на лечащего "
                         "полной версии вне документации")

    def test_nudge_targets_bunny_root_only(self) -> None:
        """Пинка **нет**: в исходнике восстановителя нет доставки в сессии.

        ⚠️ Правило владельца (18.12.2026): лайт-версия не продолжает и не
        завершает нитки ⇒ механизма «найти корневую сессию Bunny и отправить
        туда сообщение» в лайте **нет** вовсе.
        """
        src = Path(rescue.__file__).read_text(encoding="utf-8")
        self.assertNotIn("agent_name = 'bunny'", src)
        self.assertNotIn("session_type = 'root'", src)

    def test_rescue_uses_existing_sessionwatch_mechanism(self) -> None:
        """Лайт **не** пользуется механизмом сторожа сессий.

        ⚠️ Раньше восстановитель подключал `minimax-sessionwatch.py` и слал
        «Продолжай» через его `send_to_session()`. Это продолжение ниток ⇒
        по правилу владельца (18.12.2026) в лайте такого механизма **нет**.

        ⚠️ Проверяем **исполняемый код** (разбор дерева), а не текст: в
        докстрингах и комментариях механизм ещё **назван** — как напоминание
        о том, что именно лайт больше не делает.
        """
        tree = ast.parse(Path(rescue.__file__).read_text(encoding="utf-8-sig"))
        calls = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = getattr(func, "attr", None) or getattr(func, "id", None)
                if name and "send_to_session" in name:
                    calls.append("%s (строка %d)" % (name, node.lineno))
        self.assertEqual(calls, [],
                         "восстановитель не должен ничего доставлять в сессии")

    def test_by_default_rescue_raises_nobody(self) -> None:
        """По правилу по умолчанию восстановитель не поднимает ни лайт, ни нитки.

        ⚠️ Правило владельца (18.12.2026) включено по умолчанию: лайт только
        подменяет аккаунт. Значит даже при потере связи восстановитель не
        поднимает лайт-версию и не отправляет «Продолжай» в нитки.
        """
        calls: list[str] = []

        class FakeCore:
            profile_dir = Path(self.state)
            state_dir = self.state

            def read_owner(self) -> dict:
                return {"owner": "lite", "pid": 0}

            def lite_daemon_pids(self) -> list[int]:
                return [4242]

            def lite_gui_pids(self) -> list[int]:
                return []

            def desktop_running(self) -> bool:
                return True

            def desktop_pids(self) -> list[int]:
                return [3316]

        # Подтверждение — давнее порога ⇒ связь «потеряна».
        pulse.write_ack(state_dir=self.state)
        path = pulse.pulse_path(self.state)
        data = json.loads(path.read_text(encoding="utf-8"))
        data["at_ms"] = pulse.now_ms() - (40 * 60) * 1000
        path.write_text(json.dumps(data), encoding="utf-8")

        orig_check = rescue.check_vendor
        orig_restart = rescue.restart_lite
        orig_raise = rescue.raise_lite
        orig_nudge = rescue.nudge_bunny
        try:
            rescue.check_vendor = lambda c: (calls.append("vendor"),
                                              {"ok": True, "why": "ок"})[1]
            rescue.restart_lite = lambda c, s=None: (
                calls.append("restart"), {"daemon": "поднят"})[1]
            rescue.raise_lite = lambda c, s=None: (
                calls.append("raise"), {"daemon": "поднят"})[1]
            rescue.nudge_bunny = lambda s=None: (
                calls.append("nudge"), {"ok": True, "why": "ушёл"})[1]
            rep = rescue.one_pass(FakeCore(), state_dir=self.state)
        finally:
            rescue.check_vendor = orig_check
            rescue.restart_lite = orig_restart
            rescue.raise_lite = orig_raise
            rescue.nudge_bunny = orig_nudge

        self.assertIsNotNone(rep["trigger"], "связь потеряна — восстановитель сработал")
        self.assertIn("vendor", calls)
        self.assertNotIn("restart", calls, "лайт по умолчанию не поднимаем")
        self.assertNotIn("raise", calls, "лайт по умолчанию не поднимаем")
        self.assertNotIn("nudge", calls, "нити по умолчанию не продолжаем")
        self.assertFalse(rep.get("nudge", {}).get("ok"))


class SimulationTests(unittest.TestCase):
    """Прогон сценария сбоя на стенде (боевой десктоп не трогаем)."""

    def test_simulated_failure_triggers_recovery(self) -> None:
        from minigen_lite_core import LiteCore
        with tempfile.TemporaryDirectory(prefix="minigen-sim-test-") as tmp:
            core = LiteCore(profile_dir=Path(tmp) / "p",
                            state_dir=Path(tmp) / "s",
                            log=lambda m: None)
            orig_check = rescue.check_vendor
            orig_nudge = rescue.nudge_bunny
            try:
                rescue.check_vendor = lambda c: {"ok": True, "why": "ок"}
                rescue.nudge_bunny = lambda s=None: {"ok": True, "why": "ушёл"}
                # ⚠️ **Сухой прогон**: стенд не трогает живые процессы
                # (иначе проверка убила бы настоящую лайт-версию машины).
                rep = rescue.simulate(core, dry_run=True)
            finally:
                rescue.check_vendor = orig_check
                rescue.nudge_bunny = orig_nudge
            # Заминка на стенде распознана.
            self.assertTrue(rep["stall_before"]["stalled"])
            # Восстановитель сработал.
            self.assertIsNotNone(rep["report"]["trigger"])
            self.assertTrue(rep["report"]["actions"])
            # Пульс ушёл, но подтверждения нет ⇒ связь потеряна.
            self.assertTrue(rep["pulse_after"]["stale"])
            # Живых процессов не трогали.
            self.assertTrue(rep["report"]["dry_run"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
