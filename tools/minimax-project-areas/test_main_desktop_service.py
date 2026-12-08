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
import json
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

#: Маркер «кто владеет ротацией главного десктопа» — тоже **временный**.
#:
#: ⚠️ Живой случай 08.12.2026: маркер берётся из `%LOCALAPPDATA%\mcode-web`
#: ⇒ на боевой машине, где ротацией владеет лайт-версия, проверка
#: «лечащий берёт главный десктоп» падала — **не из-за кода**, а из-за
#: состояния машины. Проверка обязана быть про то, что описано в её
#: названии, ⇒ маркер подменяем своим (пустым ⇒ владеет полная версия).
_TMP_OWNER = Path(tempfile.mkdtemp(prefix="minigen-owner-test-")) / "owner.json"


def _load(name, file):
    spec = importlib.util.spec_from_file_location(name, str(HERE / file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


core = _load("minigen_core", "minigen_core.py")
switch = _load("minimax_switch", "minimax-switch.py")
autheal = _load("minimax_autheal", "minimax-autheal.py")
watcher = _load("minimax_sessionwatch", "minimax-sessionwatch.py")

# Маркер владельца ротации — наш временный (см. `_TMP_OWNER`).
autheal.OWNER_FILE = _TMP_OWNER
#: Журнал — **временный**: проверка не должна писать в боевой `journal.log`.
#:
#: ⚠️ Живой случай 08.12.2026: прогон этой проверки оставлял в боевом журнале
#: строки «продление аккаунта (claim) — claim=ok, …» ⇒ оператор видел
#: «продление», которого не было (фикстура проверки отвечала вместо вендора).
_TMP_JOURNAL = Path(tempfile.mkdtemp(prefix="minigen-journal-test-")) / "journal.log"
autheal.JOURNAL = _TMP_JOURNAL
core.JOURNAL = _TMP_JOURNAL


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


def test_healer_leaves_main_to_lite_when_lite_owns_it():
    """Ротацией главного десктопа владеет лайт ⇒ полная версия его не трогает.

    ⚠️ Живой случай 08.12.2026: полная версия и лайт-версия брали аккаунты у
    Кармана **независимо** ⇒ пул выжигался дважды. Развод — маркер владельца
    (`minigen-account-owner.json`): маркер говорит `lite` **и** процесс-владелец
    жив ⇒ главный десктоп полной версии не достаётся.

    Мёртвый маркер (окно лайт-версии закрыли) ⇒ полная версия берёт десктоп
    себе обратно — иначе главный десктоп остался бы без обслуживания.
    """
    import json

    _TMP_OWNER.write_text(json.dumps({"owner": "lite", "pid": os.getpid()}),
                           encoding="utf-8")
    try:
        assert autheal.lite_owns_main() is True, "живой владелец ⇒ развод"
        slugs = [a["slug"] for a in autheal.all_areas()]
        assert "main" not in slugs, "полная версия не трогает главный десктоп: %s" % slugs
    finally:
        _TMP_OWNER.unlink(missing_ok=True)

    # Мёртвый владелец ⇒ главный десктоп снова наш.
    _TMP_OWNER.write_text(json.dumps({"owner": "lite", "pid": 999999}),
                           encoding="utf-8")
    try:
        assert autheal.lite_owns_main() is False, "мёртвый владелец ⇒ развод снят"
        slugs = [a["slug"] for a in autheal.all_areas()]
        assert "main" in slugs, "главный десктоп снова обслуживается: %s" % slugs
    finally:
        _TMP_OWNER.unlink(missing_ok=True)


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


def test_account_extended_before_rotation():
    """Продление аккаунта (claim) — раньше, чем новый аккаунт из пула."""
class _FakeResp:
    """Ответ вендора — как в живой сети, но без неё."""

    def __init__(self, text):
        self._text = text

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._text.encode("utf-8")


class _FakeSwitch:
    """Подмена механики входа: ответы вендора — как живые (08.12.2026).

    ⚠️ Раньше фикстура отдавала `{"claim_result": "ok"}` в **корне** — живого
    вендора так не бывает: `claim_result` лежит в `data` и бывает числом
    (1 — забрали сегодня, 2 — уже получено сегодня). Фикстура с «ok» в корне
    давала ложные строки «claim=ok» и закрепляла неверную проверку
    «продлён = у клетки есть очки».
    """

    PANEL_BASE = "https://example.invalid/signin"
    SIGNIN_TZ = "Europe%2FMoscow"

    def __init__(self, claim_code: int = 1):
        self.claim_code = claim_code

    def read_store(self, area):
        return {"records": {"k": {"accessToken": "tok", "email": "u@example.invalid"}}}

    def store_key(self, area):
        return "k"

    def _open_direct_then_proxy(self, req, timeout=20):
        return _FakeResp(json.dumps({
            "base_resp": {"status_code": 0, "status_msg": "ok"},
            "data": {"day_no": 2, "points": 400, "claim_result": self.claim_code},
        }))

    def panel(self, token):
        return 200, {"data": {"days": [{"is_today": True, "day_no": 2,
                                       "status": 3, "points": 400}]}}

    def today_cell(self, payload):
        return (payload.get("data") or {}).get("days", [{}])[0]

    def claimed(self, cell):
        return int(cell.get("status") or 0) == 3


def test_account_extended_before_rotation():
    """Продление аккаунта (claim) — раньше, чем новый аккаунт из пула."""
    area = {"slug": "main", "title": core.MAIN_TITLE, "dir": core.MAIN_DIR}
    # Продление обязано быть чистой функцией состояния: отказ снимается.
    autheal._state.setdefault("failure", {})["main"] = {"at": 1, "why": "отказ по очкам"}
    ok = autheal.extend_account(_FakeSwitch(claim_code=1), area)
    assert ok is True, "аккаунт с забранным бонусом должен продлеваться"
    assert "main" not in (autheal._state.get("failure") or {}), "отказ снят"
    autheal._state.setdefault("failure", {}).pop("main", None)


def test_not_extended_when_bonus_already_taken():
    """Код 2 («уже получено сегодня») ⇒ очки НЕ начислены ⇒ продления нет.

    ⚠️ Живой случай 08.12.2026: claim идемпотентен по суткам, а проверка
    «продлён» смотрела на номинал клетки (400/1000) ⇒ аккаунт с нулевым
    остатком считался продлённым, и полная версия новый аккаунт не брала.
    """
    area = {"slug": "main", "title": core.MAIN_TITLE, "dir": core.MAIN_DIR}
    ok = autheal.extend_account(_FakeSwitch(claim_code=2), area)
    assert ok is False, "бонус уже забран ⇒ продления нет"


def test_journal_is_temporary():
    """Проверка не пишет в боевой журнал МиниГена."""
    journal = Path(str(autheal.JOURNAL))
    assert journal.name == "journal.log", journal
    web = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web"
    assert web not in journal.parents, \
        "журнал проверки должен быть вне боевого журнала: %s" % journal
    assert str(journal).startswith(str(Path(tempfile.gettempdir()))), \
        "журнал проверки должен быть временным: %s" % journal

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
