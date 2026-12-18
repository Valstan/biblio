# -*- coding: utf-8 -*-
"""Приёмка правила владельца: лайт-версия **только подменяет аккаунт**.

Заказ владельца (18.12.2026): *«пусть лайтминиген не продолжает и не
завершает сессии, только подменяет аккаунт, больше никаких действий,
отключи ему всё остальное»*.

Что проверяем:

1. **Подмена аккаунта — разрешена**, всё остальное — выключено (словарь
   правила — единственная точка правды).
2. **Сигнал `[account-switch]` не уходит**: `LiteCore.notify_account_switch()`
   ничего не отправляет, даже если общий модуль сигнала подставлен.
3. **«Продолжай нитку» не уходит**: `nudge_bunny()` ничего не отправляет, а
   механизма доставки в сессии в лайте **нет вовсе** (нет
   `send_to_session`, нет подключения сторожа сессий).
4. **Подъём десктопа выключен**: `LiteCore.ensure_desktop()` отказывает.
5. **Статическая проверка**: в `tools/minigen-lite/` нет ни одного вызова
   `send_to_session` (кроме общего модуля сигнала — он нужен полной версии).

Запуск: python tools/minigen-lite/test_minigen_lite_policy.py
"""

from __future__ import annotations

import ast
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import minigen_lite_core as lite  # noqa: E402
import minigen_lite_policy as policy  # noqa: E402
import minigen_lite_rescue as rescue  # noqa: E402

#: Модули лайт-версии — все, что лежат рядом.
LITE_DIR = HERE


def _delivery_calls(path: Path) -> list[str]:
    """Имена **вызовов** доставки в сессии в модуле (по дереву, не по тексту).

    ⚠️ Текстовый поиск ловил бы упоминания в комментариях и докстрингах ⇒
    разбираем дерево: доставка в сессии — это вызов `send_to_session`
    (или обращение к атрибуту с таким именем).
    """
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = getattr(func, "attr", None) or getattr(func, "id", None)
            if name and "send_to_session" in name:
                found.append("%s (строка %d)" % (name, node.lineno))
    return found


class FakeSignalModule:
    """Подделка общего модуля сигнала: считает вызовы."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def notify_switch(self, **kwargs) -> dict:
        self.calls.append(dict(kwargs))
        return {"ok": True, "sent": True, "why": "ушло"}


class PolicyDefaultsTests(unittest.TestCase):
    """Словарь правила — то, что реально разрешено лайт-версии."""

    def test_only_account_swap_is_allowed(self) -> None:
        """Разрешено одно — подмена аккаунта."""
        self.assertTrue(policy.allowed("swap_account"))
        for action in ("sessions", "bunny_signal", "raise_desktop",
                       "cycle_network", "pulse", "self_rescue"):
            self.assertFalse(policy.allowed(action),
                             "действие %s должно быть выключено" % action)

    def test_unknown_action_is_forbidden(self) -> None:
        """Неизвестное действие — запрещено (fail-closed)."""
        self.assertFalse(policy.allowed("что-то-новое"))

    def test_core_uses_the_same_rule(self) -> None:
        """Ядро спрашивает то же правило, а не свой флаг."""
        self.assertFalse(lite.policy_allows("sessions"))
        self.assertFalse(lite.policy_allows("bunny_signal"))
        self.assertTrue(lite.policy_allows("swap_account"))
        self.assertIn("правило владельца", lite.policy_why("sessions"))


class NoSignalTests(unittest.TestCase):
    """Сигнал `[account-switch]` не отправляется — ни откуда."""

    def test_notify_account_switch_sends_nothing(self) -> None:
        """Даже с подставленным модулем сигнала сообщения не уходит."""
        fake = FakeSignalModule()
        orig = lite.load_account_signal
        try:
            lite.load_account_signal = lambda *a, **kw: fake
            core = lite.LiteCore(log=lambda m: None)
            res = core.notify_account_switch({"email": "x@example.invalid"})
        finally:
            lite.load_account_signal = orig
        self.assertFalse(res.get("sent"), "сигнал отправлен — правило нарушено")
        self.assertFalse(res.get("ok"))
        self.assertEqual(fake.calls, [], "общий модуль сигнала позвали — нельзя")


class NoSessionTouchTests(unittest.TestCase):
    """Нити и сессии владельца не трогаем."""

    def test_nudge_bunny_sends_nothing(self) -> None:
        """`nudge_bunny()` ничего не отправляет и честно говорит почему."""
        res = rescue.nudge_bunny()
        self.assertFalse(res.get("ok"))
        self.assertFalse(res.get("sent"))
        self.assertIn("правило владельца", res.get("why") or "")

    def test_rescue_has_no_session_delivery(self) -> None:
        """В восстановителе нет механизма доставки в сессии."""
        self.assertEqual(_delivery_calls(Path(rescue.__file__)), [],
                         "восстановитель не должен ничего доставлять в сессии")

    def test_no_send_to_session_in_lite_except_shared_signal_module(self) -> None:
        """Статическая проверка всего каталога лайта.

        ⚠️ `minigen_account_signal.py` — **общий** модуль (его читает полная
        версия МиниГена), поэтому в нём `send_to_session` остаётся. Всё
        остальное в каталоге лайта не должно доставлять ничего в сессии.

        ⚠️ Проверяем **исполняемый код** (разбор дерева), а не текст: упоминание
        в комментарии или докстринге — не доставка.
        """
        allowed = {"minigen_account_signal.py"}
        offenders: list[str] = []
        for path in sorted(LITE_DIR.glob("*.py")):
            if path.name in allowed:
                continue
            if path.name.startswith("test_"):
                continue
            calls = _delivery_calls(path)
            if calls:
                offenders.append("%s: %s" % (path.name, ", ".join(calls)))
        self.assertEqual(offenders, [],
                         "лайт-версия не должна доставлять ничего в сессии: %s"
                         % "; ".join(offenders))


class DesktopGateTests(unittest.TestCase):
    """Подъём десктопа выключен правилом."""

    def test_ensure_desktop_refuses_when_rule_disables_it(self) -> None:
        before = dict(policy.ALLOWED)
        policy.ALLOWED["raise_desktop"] = False
        try:
            core = lite.LiteCore(log=lambda m: None)
            ok, why = core.ensure_desktop(force=True)
        finally:
            policy.ALLOWED.clear()
            policy.ALLOWED.update(before)
        self.assertFalse(ok, "десктоп поднят — правило нарушено")
        self.assertIn("правило владельца", why)


if __name__ == "__main__":
    unittest.main(verbosity=2)
