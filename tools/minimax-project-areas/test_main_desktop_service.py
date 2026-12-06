"""Проверка: главный десктоп — обслуживаемая единица «МиниГена».

Заказ владельца 05.12.2026: «пусть МиниГен обслуживает этот десктоп
автоматически и бесшовно — продлевает аккаунты, меняет их на новые
неиспользованные, переавторизовывает десктопы, чтобы программировать на них
бесконечно».

Что тут проверяется (и почему это важно):
- главный десктоп **виден** всем троим: ядру (список единиц), переключателю
  входа (единственная реализация механики) и лечащему;
- его аккаунт считается **нашим** ⇒ при отказе по очкам или потере входа
  МиниГен берёт новый аккаунт у Кармана и переавторизовывает десктоп;
- сторож сессий в главном десктопе **не вмешивается** в личные сессии
  владельца (не закрывает, не ротирует, не оживляет) — единственное
  разрешённое действие: «Продолжай» после смены аккаунта.

Запуск:  python test_main_desktop_service.py
"""

import importlib.util
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

#: Каталог данных главного десктопа — **временный**: проверка не должна зависеть
#: от машины (на CI этого каталога нет) и не должна трогать живое состояние.
_TMP_MAIN = tempfile.mkdtemp(prefix="minigen-main-test-")
os.environ["MINIMAX_MAIN_DIR"] = _TMP_MAIN


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, str(HERE / file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core = _load("minigen_core", "minigen_core.py")
switch = _load("minimax_switch", "minimax-switch.py")
autheal = _load("minimax_autheal", "minimax-autheal.py")
watcher = _load("minimax_sessionwatch", "minimax-sessionwatch.py")

#: Живые функции журнала и состояния — на время проверок подменяем: проверка
#: не должна писать в живой журнал машины и в живое состояние лечащего.
_real_log = autheal.log
_real_save = autheal.save_cooldowns


def _mute():
    """Заглушить запись в журнал и сохранение состояния."""
    autheal.log = lambda msg: None
    autheal.save_cooldowns = lambda: None


def _unmute():
    autheal.log = _real_log
    autheal.save_cooldowns = _real_save


def test_main_area_shape():
    """Главный десктоп описан теми же словами, что и область."""
    main = core.main_area()
    assert main["slug"] == "main", main
    assert main["is_main"] is True, main
    assert main["karman"] == "brain_matrica", main
    assert main["autoheal"] is True, main
    assert main["dir"] == core.MAIN_DIR, main
    # Для переключателя входа цель называется `main` (каталога `p-main` нет).
    assert main["area_arg"] == "main", main


def test_main_is_in_area_list():
    """Ядро отдаёт главный десктоп в общем списке единиц обслуживания."""
    slugs = [a["slug"] for a in core.areas()]
    assert "main" in slugs, slugs
    assert slugs[-1] == "main", "главный десктоп — последний, порядок областей не меняем"


def test_switch_resolves_main():
    """`minimax-switch.py` понимает `main` и абсолютный путь."""
    assert switch.resolve_area("main") == core.MAIN_DIR
    assert switch.resolve_area(str(core.MAIN_DIR)) == core.MAIN_DIR
    assert switch.is_main_area(core.MAIN_DIR) is True
    assert switch.is_main_area(core.AREAS_ROOT / "p-brain2") is False
    # Проект для Кармана у главного десктопа — «Мозг», а не «main».
    assert switch.area_project(core.MAIN_DIR) == "brain_matrica"


def test_main_dir_is_configurable():
    """Каталог главного десктопа задаётся переменной окружения (машина — одна, но путь — её)."""
    assert str(core.MAIN_DIR) == _TMP_MAIN
    assert os.environ["MINIMAX_MAIN_DIR"] == _TMP_MAIN


def test_healer_watches_main():
    """Лечащий берёт главный десктоп под присмотр и считает аккаунт нашим."""
    slugs = [a["slug"] for a in autheal.all_areas()]
    assert "main" in slugs, slugs
    # Аккаунт главного десктопа — «наш» ⇒ при отказе МиниГен возьмёт новый
    # у Кармана и переавторизует десктоп (а не будет ждать входа владельца).
    assert autheal.our_account(core.MAIN_DIR) is True


def test_watcher_does_not_touch_owner_sessions():
    """Сторож сессий в главном десктопе только смотрит (и «продолжает» после смены аккаунта)."""
    area = {"slug": "main", "title": core.MAIN_TITLE, "dir": core.MAIN_DIR,
            "folder": core.MAIN_FOLDER, "karman": "brain_matrica", "driver": "automaton",
            "autoheal": True, "is_main": True}
    verdicts = [
        {"session_id": "mvs_test_ready", "verdict": "готова", "title": "личная сессия",
         "kind": "", "purpose": "", "agent_name": "mavis", "is_manager": False,
         "workspace_dir": core.MAIN_FOLDER, "updated_at_ms": 0, "fill": 10},
        {"session_id": "mvs_test_abandoned", "verdict": "брошена", "title": "брошенная",
         "kind": "", "purpose": "", "agent_name": "mavis", "is_manager": False,
         "workspace_dir": core.MAIN_FOLDER, "updated_at_ms": 0, "fill": 10},
    ]
    actions = watcher.act(area, verdicts, {"balance_seen": {}, "revived": {}},
                           dry_run=True)
    assert actions == [], actions


class _FakeResp:
    def __init__(self, text):
        self._text = text

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._text.encode("utf-8")


class _FakeSwitch:
    """Подмена механики входа: панель отвечает про сегодняшнюю клетку.

    ⚠️ `status_before` — состояние клетки «сегодня» ДО claim. Именно по нему
    решается, состоялось ли продление: claim идемпотентен по суткам, и если
    клетка уже забрана — бонус сегодня не начислится (живой случай
    06.12.2026: панель показывала «очки 1000», а провайдер отвечал
    «insufficient balance» — новый аккаунт не брался никогда).
    """

    PANEL_BASE = "https://example.invalid/signin"
    SIGNIN_TZ = "Europe%2FMoscow"

    def __init__(self, status_before=1, status_after=3, points=1000, claim_body=None):
        self.status_before = status_before
        self.status_after = status_after
        self.points = points
        self.claim_body = claim_body or '{"data":{"claim_result":1,"day_no":7,"points":1000}}'
        self.panel_calls = 0

    def read_store(self, area):
        return {"records": {"k": {"accessToken": "tok"}}}

    def store_key(self, area):
        return "k"

    def _open_direct_then_proxy(self, req, timeout=20):
        return _FakeResp(self.claim_body)

    def panel(self, token):
        self.panel_calls += 1
        st = self.status_before if self.panel_calls == 1 else self.status_after
        return 200, {"data": {"days": [{"is_today": True, "status": st, "points": self.points}]}}

    def today_cell(self, payload):
        return (payload.get("data") or {}).get("days", [{}])[0]

    def claimed(self, cell):
        return int(cell.get("status") or 0) in (2, 3)


def _quiet():
    """Отключить запись в живой журнал и в живое состояние машины."""
    _mute()


def test_claim_response_parsed_from_data():
    """Ответ claim лежит в `data` ⇒ результат виден (раньше было всегда «?»)."""
    sw = _FakeSwitch(status_before=1, status_after=3)
    res = autheal.claim_bonus(sw, core.MAIN_DIR)
    assert res["result"] == 1, res
    assert res["granted"] is True, res


def test_claim_already_taken_is_not_extension():
    """Клетка забрана (бонус уже получен) ⇒ продления нет."""
    sw = _FakeSwitch(status_before=3, status_after=3)
    res = autheal.claim_bonus(sw, core.MAIN_DIR)
    assert res["granted"] is False, res


def test_account_extended_before_rotation():
    """Продление аккаунта (claim) — раньше, чем новый аккаунт из пула."""
    sw = _FakeSwitch(status_before=1, status_after=3)
    area = {"slug": "main", "title": core.MAIN_TITLE, "dir": core.MAIN_DIR}
    _quiet()
    try:
        # Продление обязано быть чистой функцией состояния: отказ снимается.
        autheal._state.setdefault("failure", {})["main"] = {"at": 1, "why": "отказ по очкам"}
        ok = autheal.extend_account(sw, area)
    finally:
        _unmute()
        autheal._state.setdefault("failure", {}).pop("main", None)
    assert ok is True, "аккаунт, которому начислен бонус, должен продлеваться"
    assert "main" not in (autheal._state.get("failure") or {}), "отказ снят"


def test_exhausted_account_takes_new_one():
    """Продления нет ⇒ новый аккаунт из пула (живой случай 06.12.2026)."""
    sw = _FakeSwitch(status_before=3, status_after=3)
    area = {"slug": "main", "title": core.MAIN_TITLE, "dir": core.MAIN_DIR}
    _quiet()
    old_diagnose, old_renew = autheal.diagnose, autheal.renew
    taken = []
    try:
        assert autheal.extend_account(sw, area) is False, \
            "продления нет — надо брать новый аккаунт"
        autheal.diagnose = lambda area: {"verdict": "ОТКАЗ ПО ОЧКАМ",
                                         "reason": "insufficient balance (1008)",
                                         "install": 0, "failure": 0, "tier": "T1"}
        autheal.renew = lambda switch, area, burst=False: (taken.append(area["slug"]),
                                                           (True, "аккаунт получен"))[1]
        autheal.heal(area, sw, force=True)
    finally:
        autheal.diagnose, autheal.renew = old_diagnose, old_renew
        _unmute()
    assert taken == ["main"], "новый аккаунт из пула не взяли: %r" % taken


def test_install_anchor_uses_slug():
    """Якорь установки ищется по слагу области (у главного десктопа — `main`)."""
    old_install = autheal._state.get("install")
    old_gen = autheal.store_generation
    try:
        autheal.store_generation = lambda area_dir: 7
        autheal._state["install"] = {"main": {"generation": 7, "at": 1234567890000}}
        ts = autheal.last_install_ts(core.MAIN_DIR, "main")
    finally:
        autheal._state["install"] = old_install or {}
        autheal.store_generation = old_gen
    assert ts == 1234567890000, ts


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if not name.startswith("test_") or not callable(fn):
            continue
        try:
            fn()
            print("OK   %s" % name)
        except AssertionError as exc:
            failed += 1
            print("FAIL %s: %s" % (name, exc))
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print("ОШИБКА %s: %s" % (name, exc))
    print("\n%s" % ("все проверки зелёные" if not failed else "провалено: %d" % failed))
    sys.exit(1 if failed else 0)
