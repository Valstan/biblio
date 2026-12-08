# -*- coding: utf-8 -*-
"""Приёмка: главный десктоп не простаивает при отказе по очкам.

Заявка владельца 07.12.2026: «опять закончились очки на основном десктопе,
и МиниГен его не переактивировал». Разбор журнала показал три причины:

1. **Кулдаун 1800 с перекрывал живой отказ.** Отказ по очкам был записан ДО
   нашего последнего лечения ⇒ «свежего» отказа нет ⇒ демон ждал полчаса,
   хотя нить умерла на старом аккаунте (журнал, 09:08–09:11: «пропуск —
   кулдаун … вердикт: ОТКАЗ ПО ОЧКАМ» каждые 10 секунд).
2. **Первым шёл `claim` (дневной бонус), а не свежий аккаунт.** Claim
   идемпотентен по суткам: у аккаунта, который бонус уже собрал, он ничего не
   даёт ⇒ область оставалась мёртвой, а пул Кармана зря не тратился.
3. **Ручная правка владельца совпадала с работой демона** ⇒ демон менял вход
   и перезапускал десктоп поверх правки владельца (09:01).

Проверяем:

1. при полном отказе по очкам **сначала берётся свежий аккаунт** у Кармана,
   а `claim` — только запасной путь;
2. «почти без очков» (аккаунт ещё жив) ⇒ порядок прежний: сначала `claim`;
3. кулдаун 1800 с **не перекрывает живой отказ**: живая проверка аккаунта
   решает — лечим сейчас или отказ устарел;
4. **после ручной правки владельца** демон не меняет вход и не перезапускает
   десктоп;
5. **развод с лайт-версией**: маркер `minigen-account-owner.json` ⇒ полная
   версия не трогает главный десктоп;
6. **тихий простой фиксируется** — и в журнале, и в состоянии лечащего
   (отчёт цикла автопилота читает состояние).

Запуск: python tools/minimax-project-areas/test_autheal_refusal_recovery.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent


def load_healer():
    spec = importlib.util.spec_from_file_location(
        "minimax_autheal_refusal_under_test", str(HERE / "minimax-autheal.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Healer:
    """Лечащий с подменёнными шагами: ни сети, ни пула, ни десктопа."""

    def __init__(self, mod, area_dir: pathlib.Path):
        self.mod = mod
        self.area_dir = area_dir
        self.calls: list[str] = []
        self.logs: list[str] = []
        self.probe_answer = "да"
        self.renew_ok = True
        self.claim_ok = True
        self.manual = (False, 0)
        self._save = {}

    # ── подмены ──────────────────────────────────────────────────────────────
    def _patch(self):
        mod = self.mod
        self._save = {k: getattr(mod, k) for k in (
            "diagnose", "renew", "extend_account", "probe_exhausted", "pull_account",
            "owner_changed_recently", "log", "save_cooldowns", "STATE_FILE",
            "points_installed_at", "current_account", "config", "_core", "OWNER_FILE",
            "claim_bonus", "store_generation", "login_lost", "desktop_running",
            "_state")}
        calls = self.calls
        logs = self.logs

        def fake_diagnose(area):
            return {"slug": area["slug"], "title": area["title"], "verdict": self.verdict,
                    "reason": "тест", "install": 0, "failure": self.failure}

        def fake_renew(switch, area, burst=None):
            calls.append("renew")
            return (self.renew_ok, "аккаунт получен" if self.renew_ok else "пул пуст")

        def fake_extend(switch, area):
            calls.append("claim")
            return self.claim_ok

        def fake_probe(area_dir, folder):
            calls.append("probe")
            return self.probe_answer, "проба"

        def fake_pull(switch, area):
            calls.append("pull")
            return 0, "аккаунт получен"

        def fake_manual(area, window=900):
            return self.manual

        def fake_log(msg):
            logs.append(str(msg))

        mod.diagnose = fake_diagnose
        mod.renew = fake_renew
        mod.extend_account = fake_extend
        mod.probe_exhausted = fake_probe
        mod.pull_account = fake_pull
        mod.claim_bonus = lambda switch, adir: "бонус активирован (тест)"
        mod.store_generation = lambda adir: 7
        mod.login_lost = lambda adir: ""
        mod.desktop_running = lambda slug: False
        mod.owner_changed_recently = fake_manual
        mod.log = fake_log
        mod.save_cooldowns = lambda: None
        mod.STATE_FILE = self.area_dir / "autheal-state.json"
        mod.points_installed_at = lambda area_dir, slug: 0
        mod.current_account = lambda area_dir: ""
        mod.config = lambda: {"projects": []}
        mod._state = {"last_heal": {}, "install": {}, "probe": {}, "pulls": {},
                      "backoff": {}, "activated": {}, "burst": {}, "alarm": {},
                      "pause_notice": {}, "failure": {}, "idle": {}}

    def _restore(self):
        for key, value in self._save.items():
            setattr(self.mod, key, value)

    # ── сценарии ─────────────────────────────────────────────────────────────
    @property
    def verdict(self) -> str:
        return getattr(self, "_verdict", "ОТКАЗ ПО ОЧКАМ")

    @verdict.setter
    def verdict(self, value: str):
        self._verdict = value

    @property
    def failure(self) -> int:
        return getattr(self, "_failure", 0)

    @failure.setter
    def failure(self, value: int):
        self._failure = value

    def area(self) -> dict:
        return {"slug": "test-area", "title": "Тестовая область",
                "dir": self.area_dir, "folder": str(self.area_dir)}

    def run(self, fn, *args, **kwargs):
        self._patch()
        try:
            return fn(*args, **kwargs)
        finally:
            self._restore()


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    mod = load_healer()

    print("1) полный отказ по очкам ⇒ сначала свежий аккаунт, claim — потом")
    with tempfile.TemporaryDirectory() as tmp:
        area_dir = pathlib.Path(tmp) / "p-test"
        area_dir.mkdir(parents=True, exist_ok=True)
        h = Healer(mod, area_dir)
        h.verdict = "ОТКАЗ ПО ОЧКАМ"
        h.failure = int(time.time() * 1000)
        result = h.run(mod.heal, h.area(), object())
        check(result is True, "лечение не состоялось: %s" % result)
        check("renew" in h.calls, "свежий аккаунт не брали: %s" % h.calls)
        check("claim" not in h.calls,
              "claim отработал раньше свежего аккаунта: %s" % h.calls)
        check(h.calls.index("renew") < h.calls.index("claim") if "claim" in h.calls else True,
              "порядок нарушен: %s" % h.calls)

    print("2) нет свежих аккаунтов ⇒ claim как запасной путь")
    with tempfile.TemporaryDirectory() as tmp:
        area_dir = pathlib.Path(tmp) / "p-test"
        area_dir.mkdir(parents=True, exist_ok=True)
        h = Healer(mod, area_dir)
        h.verdict = "ОТКАЗ ПО ОЧКАМ"
        h.failure = int(time.time() * 1000)
        h.renew_ok = False
        h.claim_ok = True
        h.run(mod.heal, h.area(), object())
        check("renew" in h.calls, "свежий аккаунт не пробовали: %s" % h.calls)
        check("claim" in h.calls, "claim не сработал как запасной путь: %s" % h.calls)
        check(h.calls.index("renew") < h.calls.index("claim"),
              "claim пошёл раньше свежего аккаунта: %s" % h.calls)

    print("3) «почти без очков» ⇒ порядок прежний (сначала claim)")
    with tempfile.TemporaryDirectory() as tmp:
        area_dir = pathlib.Path(tmp) / "p-test"
        area_dir.mkdir(parents=True, exist_ok=True)
        h = Healer(mod, area_dir)
        h.verdict = "ПОЧТИ БЕЗ ОЧКОВ"
        h.failure = int(time.time() * 1000)
        h.claim_ok = True
        h.run(mod.heal, h.area(), object())
        check("claim" in h.calls, "claim не сработал: %s" % h.calls)
        check("renew" not in h.calls,
              "свежий аккаунт брали раньше времени: %s" % h.calls)

    print("4) кулдаун 1800 с не перекрывает живой отказ по очкам")
    with tempfile.TemporaryDirectory() as tmp:
        area_dir = pathlib.Path(tmp) / "p-test"
        area_dir.mkdir(parents=True, exist_ok=True)
        h = Healer(mod, area_dir)
        h.verdict = "ОТКАЗ ПО ОЧКАМ"
        # Отказ записан ДО нашего последнего лечения ⇒ «свежего» отказа нет.
        last = time.time() - 100
        h.failure = int(last * 1000) - 60000
        h._patch()
        try:
            mod._state["last_heal"]["test-area"] = last
            h.probe_answer = "да"
            result = mod.heal(h.area(), object())
        finally:
            h._restore()
        check(result is True, "живой отказ не вылечили (ждали кулдаун): %s" % result)
        check("probe" in h.calls, "живую проверку не делали: %s" % h.calls)
        check("renew" in h.calls, "свежий аккаунт не взяли: %s" % h.calls)

    print("5) отказ устарел (очки на месте) ⇒ не лечим и не жжём пул")
    with tempfile.TemporaryDirectory() as tmp:
        area_dir = pathlib.Path(tmp) / "p-test"
        area_dir.mkdir(parents=True, exist_ok=True)
        h = Healer(mod, area_dir)
        h.verdict = "ОТКАЗ ПО ОЧКАМ"
        last = time.time() - 100
        h.failure = int(last * 1000) - 60000
        h._patch()
        try:
            mod._state["last_heal"]["test-area"] = last
            h.probe_answer = "нет"
            result = mod.heal(h.area(), object())
        finally:
            h._restore()
        check(result is False, "устаревший отказ вылечили: %s" % result)
        check("renew" not in h.calls, "аккаунт сожгли зря: %s" % h.calls)

    print("6) ручная правка владельца ⇒ вход и десктоп не трогаем")
    with tempfile.TemporaryDirectory() as tmp:
        area_dir = pathlib.Path(tmp) / "p-test"
        area_dir.mkdir(parents=True, exist_ok=True)
        h = Healer(mod, area_dir)
        h.verdict = "ОТКАЗ ПО ОЧКАМ"
        h.failure = int(time.time() * 1000)
        h.manual = (True, 30)
        result = h.run(mod.heal, h.area(), object())
        check(result is False, "вылечили поверх ручной правки: %s" % result)
        check("renew" not in h.calls, "вход сменили поверх ручной правки: %s" % h.calls)
        check("claim" not in h.calls, "claim сработал поверх ручной правки: %s" % h.calls)
        ok, why = h.run(mod.renew, object(), h.area())
        check(not ok, "renew прошёл поверх ручной правки: %s" % why)
        check("pull" not in h.calls, "аккаунт у Кармана взяли поверх ручной правки: %s" % h.calls)
        # ⚠️ Явная команда владельца («Новый вход (токен)» в панели) — уступки
        # нет: владелец позвал сам ⇒ команду надо выполнить.
        h.calls.clear()
        ok, why = h.run(mod.renew, object(), h.area(), respect_owner=False)
        check(bool(ok), "команда владельца не выполнилась: %s" % why)
        check("pull" in h.calls, "команда владельца не взяла аккаунт: %s" % h.calls)

    print("7) развод с лайт-версией: маркер решает, кто владеет ротацией")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = pathlib.Path(tmp)
        owner_file = tmp_path / "minigen-account-owner.json"
        old_owner = mod.OWNER_FILE
        mod.OWNER_FILE = owner_file
        try:
            owner_file.write_text(json.dumps({"owner": "lite", "pid": os.getpid()}),
                                  encoding="utf-8")
            check(mod.lite_owns_main() is True,
                  "лайт-версия с живым владельцем не узнана как владелец ротацией")
            owner_file.write_text(json.dumps({"owner": "full", "pid": 0}), encoding="utf-8")
            check(mod.lite_owns_main() is False,
                  "полная версия не должна уступать ротацию")
            owner_file.write_text(json.dumps({"owner": "lite", "pid": 999999}),
                                  encoding="utf-8")
            check(mod.lite_owns_main() is False,
                  "мёртвый владелец маркера не должен удерживать ротацию")
        finally:
            mod.OWNER_FILE = old_owner

    print("8) главный десктоп выпадает из списка, когда ротацией владеет лайт")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = pathlib.Path(tmp)
        main_dir = tmp_path / "main"
        main_dir.mkdir(parents=True, exist_ok=True)
        owner_file = tmp_path / "minigen-account-owner.json"
        owner_file.write_text(json.dumps({"owner": "lite", "pid": os.getpid()}),
                              encoding="utf-8")

        class FakeCore:
            @staticmethod
            def main_area():
                return {"slug": "main", "title": "МОЗГ (главный десктоп)",
                        "dir": str(main_dir), "folder": str(main_dir),
                        "karman": "main", "autoheal": True}

        old_core, old_owner, old_config = mod._core, mod.OWNER_FILE, mod.config
        old_log = mod.log
        mod._core = lambda: FakeCore()
        mod.OWNER_FILE = owner_file
        mod.config = lambda: {"projects": []}
        # Журнал живой — тест туда не пишет (строка «обслуживает лайт-версия»
        # в журнале десктопа сбила бы владельца с толку).
        mod.log = lambda msg: None
        try:
            slugs = [a["slug"] for a in mod.all_areas()]
            check("main" not in slugs,
                  "полная версия всё ещё трогает главный десктоп: %s" % slugs)
            owner_file.write_text(json.dumps({"owner": "full", "pid": 0}), encoding="utf-8")
            slugs = [a["slug"] for a in mod.all_areas()]
            check("main" in slugs, "главный десктоп выпал из обслуживания: %s" % slugs)
        finally:
            mod._core, mod.OWNER_FILE, mod.config = old_core, old_owner, old_config
            mod.log = old_log

    print("9) тихий простой фиксируется — в журнале и в состоянии")
    with tempfile.TemporaryDirectory() as tmp:
        area_dir = pathlib.Path(tmp) / "p-test"
        area_dir.mkdir(parents=True, exist_ok=True)
        h = Healer(mod, area_dir)
        h.verdict = "ОТКАЗ ПО ОЧКАМ"
        last = time.time() - 100
        # Отказ свежее нашего лечения ⇒ fresh ⇒ живая проверка не нужна, но
        # кулдаун ещё не вышел ⇒ «пропуск — кулдаун» ⇒ это и есть простой.
        h.failure = int(time.time() * 1000)
        h._patch()
        try:
            mod._state["last_heal"]["test-area"] = last
            mod.heal(h.area(), object())
            idle = (mod._state.get("idle") or {}).get("test-area") or {}
        finally:
            h._restore()
        check(bool(idle), "простой не зафиксирован в состоянии")
        check(idle.get("verdict") == "ОТКАЗ ПО ОЧКАМ",
              "в состоянии простоя не тот вердикт: %s" % idle)
        check(any("ТИХИЙ ПРОСТОЙ" in line for line in h.logs),
              "в журнале нет строки о тихом простое: %s" % h.logs)

    if failures:
        print("❌ приёмка «десктоп не простаивает при отказе по очкам»: FAIL (%d)"
              % len(failures))
        return 1
    print("✅ приёмка «десктоп не простаивает при отказе по очкам»: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
