# -*- coding: utf-8 -*-
r"""Приёмка: лечащий не молотит одну и ту же причину.

Живой случай 05.12: очки кончились в три часа ночи, а у Кармана не было ни
адреса, ни токена. Лечащий записал в журнал **20+ одинаковых** строк «Карман
ответил отказом — причина в строке выше» за десять минут и каждые 15 секунд
бил в Карман снова. Работа стояла, а владелец узнал об этом только из журнала.

Проверяем:

1. **фатальная причина** (нет адреса или токена Кармана, код 5) ⇒ длинная
   пауза и причина, в которой сказано про ключ;
2. **отказ** (код 1) ⇒ короткая пауза (мы не молотим);
3. **пул пуст** (код 2) ⇒ прежняя пауза 10 минут на месте;
4. **пул не выдал живого токена** (код 4) ⇒ тоже пауза (и не путается с «нет
   ключа»);
5. **успех** ⇒ паузы нет, и лечение состоялось.

⚠️ Тест **не трогает машину**: файл состояния — временный, журнал и сеть
подменены, путь к живым файлам — тоже.

Запуск: python3 tools/minimax-project-areas/test_autheal_backoff.py
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent


def load_healer():
    spec = importlib.util.spec_from_file_location(
        "minimax_autheal_backoff_under_test", str(HERE / "minimax-autheal.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeSwitch:
    """Подделка переключателя: отдаёт заранее заданный код ответа."""

    def __init__(self, code: int) -> None:
        self.code = code
        self.calls: list[str] = []

    def cmd_pull(self, args):
        self.calls.append(getattr(args, "area", ""))
        print("Карман ответил 0: нет адреса КАРМАНА или room-токена")
        return self.code

    def read_store(self, area):
        return {"records": {self.store_key(area): {
            "accessToken": "access-token",
            "expiresAtMs": int(time.time() * 1000) + 3600 * 1000,
            "email": "owner@example.com"}}}

    def store_key(self, area):
        return "key"

    def panel(self, token):
        return 200, {"base_resp": {"status_code": 0}, "data": {"days": []}}

    def today_cell(self, payload):
        return {"points": 1000}


def prepare(mod, tmp: str):
    """Лечащий под нагрузкой: временное состояние, без журнала и без пробы."""
    mod.STATE_FILE = pathlib.Path(tmp) / "autheal-state.json"
    mod.log = lambda msg: None
    mod.load_points = lambda: None
    mod.points_probe = lambda area_dir: ("unknown", "проба не нужна")
    mod._state["backoff"] = {}
    mod._state["pulls"] = {}
    return {"slug": "kultura", "title": "Культура", "dir": pathlib.Path(tmp)}


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    mod = load_healer()
    print("=== лечащий не молотит одну и ту же причину ===")

    # ── 1. фатальная причина: нет адреса или токена Кармана ──
    with tempfile.TemporaryDirectory() as tmp:
        area = prepare(mod, tmp)
        rc, why = mod.pull_account(FakeSwitch(5), area)
        check(rc == 5, "код фатальной причины потерялся: %r" % rc)
        bo = mod._state["backoff"].get("kultura") or {}
        left = float(bo.get("until") or 0) - time.time()
        check(left > mod.FATAL_PULL_BACKOFF * 0.9,
              "фатальная причина не поставила длинную паузу: осталось %d с" % left)
        check("ключ" in str(bo.get("why") or ""),
              "в паузе нет причины: %r" % bo.get("why"))

    # ── 2. отказ Кармана (сеть/прочее): короткая пауза ──
    with tempfile.TemporaryDirectory() as tmp:
        area = prepare(mod, tmp)
        rc, why = mod.pull_account(FakeSwitch(1), area)
        check(rc == 1, "код отказа потерялся: %r" % rc)
        bo = mod._state["backoff"].get("kultura") or {}
        left = float(bo.get("until") or 0) - time.time()
        check(0 < left <= mod.PULL_REFUSAL_BACKOFF + 5,
              "отказ не поставил короткую паузу: осталось %d с" % left)
        check(left < mod.FATAL_PULL_BACKOFF,
              "отказ спутан с фатальной причиной — ждать будем слишком долго")

    # ── 3. пул пуст: прежняя пауза 10 минут на месте ──
    with tempfile.TemporaryDirectory() as tmp:
        area = prepare(mod, tmp)
        rc, why = mod.pull_account(FakeSwitch(2), area)
        check(rc == 2, "код «пул пуст» потерялся: %r" % rc)
        bo = mod._state["backoff"].get("kultura") or {}
        left = float(bo.get("until") or 0) - time.time()
        check(0 < left <= mod.POOL_EMPTY_BACKOFF + 5,
              "пустой пул не поставил свою паузу: осталось %d с" % left)

    # ── 4. пул не выдал живого токена: пауза есть, но не «фатальная» ──
    with tempfile.TemporaryDirectory() as tmp:
        area = prepare(mod, tmp)
        rc, why = mod.pull_account(FakeSwitch(4), area)
        check(rc == 4, "код «негодный токен» потерялся: %r" % rc)
        bo = mod._state["backoff"].get("kultura") or {}
        left = float(bo.get("until") or 0) - time.time()
        check(0 < left <= mod.PULL_REFUSAL_BACKOFF + 5,
              "негодный токен не поставил короткую паузу: осталось %d с" % left)
        check("негодный" in str(why) or "пробуем" in str(why),
              "в ответе нет честного объяснения: %r" % why)

    # ── 5. успех: паузы нет ──
    with tempfile.TemporaryDirectory() as tmp:
        area = prepare(mod, tmp)
        rc, why = mod.pull_account(FakeSwitch(0), area)
        check(rc == 0, "успешный ответ Кармана не принят: %r (%s)" % (rc, why))
        check(not mod._state["backoff"].get("kultura"),
              "после успеха осталась пауза — лишнее ожидание")

    if failures:
        print("❌ приёмка пауз лечащего: FAIL (%d)" % len(failures))
        return 1
    print("✅ приёмка пауз лечащего: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
