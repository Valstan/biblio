# -*- coding: utf-8 -*-
"""Приёмка: подмена входа **не рвёт** работающую сессию (живой случай 29.11).

Запуск: python tools/minimax-project-areas/test_switch_login_epoch.py

**Что было.** Переключатель входа (`minimax-switch.py`) при каждой подмене
записывал **новый** `loginEpoch`. Рантайм MiniMax Code сверяет эпоху на каждом
запросе (`hasLoginChanged(auth, loginEpoch)` — подтверждено по бандлу
приложения) и при расхождении отдаёт локальный 401 «Authentication session
changed.» ⇒ умирают идущий turn, субагенты и всё, что поднято после подмены.
То есть наша «живая смена аккаунта» (заказ владельца: «без перезапуска
десктопа») на деле была перелогином с последующим подъёмом сессии сторожем.

**Что стало.** `loginEpoch` при подмене **сохраняется**: токен подставляется на
каждый запрос (`tokenForLogin`), поэтому следующий запрос просто несёт токен
**нового** аккаунта, и работа продолжается.

Проверяем здесь правило записи (остальные красные линии — generation в обоих
файлах, атомарность, сохранение полей — уже соблюдались и проверяются рядом).
"""

import importlib.util
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SWITCH = HERE / "minimax-switch.py"

spec = importlib.util.spec_from_file_location("minimax_switch_probe", SWITCH)
switch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(switch)


class LoginEpochTest(unittest.TestCase):
    """Подмена входа не должна менять эпоху логина."""

    def test_the_epoch_survives_the_substitution(self):
        """⚠️ Главное: эпоха прежняя — иначе рантайм убьёт turn (50112)."""
        previous = {"loginEpoch": "epoch-старая", "generation": 7}
        record = switch.build_record("access-новый", "refresh-новый", 111,
                                    previous)
        self.assertEqual(record["loginEpoch"], "epoch-старая",
                         "эпоха сменилась — работа встанет (50112)")

    def test_a_fresh_area_gets_a_new_epoch(self):
        """Прежней эпохи нет — заводим новую (первая установка входа)."""
        record = switch.build_record("access", "refresh", 111, {})
        self.assertTrue(record["loginEpoch"])
        self.assertNotEqual(record["loginEpoch"], "")

    def test_the_record_keeps_the_remaining_contract(self):
        """Остальные поля записи — по контракту рантайма."""
        previous = {"loginEpoch": "epoch-старая", "generation": 7}
        record = switch.build_record("access-новый", "", 111, previous,
                                     email="a@b.c", generation=8)
        self.assertEqual(record["tokenType"], "Bearer")
        self.assertEqual(record["clientId"], switch.CLIENT_ID)
        self.assertEqual(list(record["scopes"]), list(switch.SCOPES))
        self.assertEqual(record["audience"], switch.AUDIENCE)
        self.assertEqual(record["schemaVersion"], 1)
        self.assertEqual(record["generation"], 8)
        self.assertEqual(record["email"], "a@b.c")
        # refresh обязателен для рантайма, даже если Карман его не прислал
        self.assertTrue(record["refreshToken"])


if __name__ == "__main__":
    unittest.main()
