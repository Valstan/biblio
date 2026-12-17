# -*- coding: utf-8 -*-
r"""Приёмка: своя ротация аккаунта — «бесшовно» и по правилам.

Заказ владельца (05.12): «пусть миниген … подхватывал бы все открытые десктопы
… и проверял бы там сессии на окончание очков и бесшовную замену токена, тоесть
авторизовал сессии бесшовно незаметно, чтобы программирование плавным было».

Когда пул КАРМАНА недоступен (живой случай 05.12: ночью очки кончились, а у
Кармана не было ни адреса, ни токена — 20+ попыток за 10 минут с одной причиной,
и работа встала намертво), единственный способ продолжить — взять живой аккаунт
из **своих** областей. Проверяем здесь ровно четыре вещи:

1. **бесшовность**: `loginEpoch` целевой области **сохраняется** (иначе
   приложение сочтёт, что вход сменился, и оборвёт идущий ход — 50112), а
   поколение растёт;
2. **одна копия авторизации** ([G623]): refresh-токен одноразовый ⇒ при
   настоящем refresh донор **теряет** запись (это перенос), при заглушке
   (`stub-…`) — делить можно;
3. **донор не трогают**, если там работает владелец (десктоп запущен или
   нитка жила недавно);
4. **нет донора ⇒ честный отказ**, а не тишина.

⚠️ Тест **не трогает машину**: каталоги — временные, сеть — подменена, путь к
живому состоянию — тоже.

Запуск: python3 tools/minimax-project-areas/test_switch_rotate.py
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import pathlib
import shutil
import sqlite3
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
SWITCH = HERE / "minimax-switch.py"


@contextlib.contextmanager
def temp_root():
    """Временный каталог областей — с **терпеливой** уборкой.

    ⚠️ Windows держит только что записанный файл ещё секунду (Defender,
    индексер), и `rmtree` тогда падает с «папка не пуста». Помешала бы сама
    приёмка из-за чужого антивируса ⇒ уборка с повторами.
    """
    tmp = tempfile.mkdtemp(prefix="minigen-rotate-")
    try:
        yield pathlib.Path(tmp)
    finally:
        for _ in range(6):
            try:
                shutil.rmtree(tmp)
                break
            except OSError:
                time.sleep(0.4)
        else:
            shutil.rmtree(tmp, ignore_errors=True)

#: Ответ панели вендора: аккаунт живой, очки есть.
OK_PAYLOAD = {
    "base_resp": {"status_code": 0},
    "data": {"days": [{"day_no": 1, "points": 1000, "status": 0, "is_today": True}]},
}


def load_switch():
    """Подключить переключатель как модуль (имя файла ≠ имя модуля)."""
    spec = importlib.util.spec_from_file_location("minimax_switch_rotate_test", str(SWITCH))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def make_area(root: pathlib.Path, name: str) -> pathlib.Path:
    """Область с пустым стором входа (как папка на машине)."""
    area = root / name
    (area / "auth" / "prod" / "en" / "mcode-public").mkdir(parents=True, exist_ok=True)
    return area


def put_record(mod, area: pathlib.Path, access: str, refresh: str,
               epoch: str = "epoch-1", generation: int = 5) -> None:
    """Записать запись входа области (как это делает рантайм)."""
    key = mod.store_key(area)
    store = {"schemaVersion": 1, "records": {key: {
        "accessToken": access, "refreshToken": refresh, "loginEpoch": epoch,
        "generation": generation,
        "expiresAtMs": int(time.time() * 1000) + 8 * 3600 * 1000,
        "tokenType": "Bearer", "clientId": "mcode-public",
        "scopes": ["agent.default"], "audience": "agent-backend",
        "schemaVersion": 1}}}
    path = mod.store_path(area)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")


def get_record(mod, area: pathlib.Path) -> dict:
    """Запись входа области из стора (пусто — записи нет)."""
    try:
        store = json.loads(mod.store_path(area).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return (store.get("records") or {}).get(mod.store_key(area)) or {}


def mark_busy(area: pathlib.Path, minutes: int = 5) -> None:
    """Пометить область: здесь недавно шла работа."""
    db = area / "v2" / "sqlite" / "runtime-state.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db))
    try:
        con.execute("create table if not exists local_runtime_sessions "
                    "(session_id text, archived integer, updated_at_ms integer)")
        con.execute("insert into local_runtime_sessions values (?,0,?)",
                    ("mvs_busy", int(time.time() * 1000) - minutes * 60 * 1000))
        con.commit()
    finally:
        con.close()


def mark_unreadable(area: pathlib.Path) -> None:
    """Область, у которой рантайм прочитать **нельзя** (таблицы нет)."""
    db = area / "v2" / "sqlite" / "runtime-state.sqlite"
    db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db))
    try:
        con.execute("create table if not exists something_else (a integer)")
        con.commit()
    finally:
        con.close()


def prepare(mod, root: pathlib.Path):
    """Модуль под нагрузкой: временные области, сеть подменена."""
    mod.AREAS_ROOT = root
    mod.panel = lambda token: (200, OK_PAYLOAD)
    mod.running_areas = lambda: set()
    # ⚠️ Главный десктоп — **тоже временный**: иначе приёмка видит живой
    # каталог машины (`~\.minimax`) и ведёт себя как на боевой машине, а не
    # как в приёмке (живой случай 06.12.2026: «аккаунт взят из .minimax» —
    # донором оказался настоящий главный десктоп владельца).
    mod.MAIN_DIR = root / ".minimax"


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    mod = load_switch()
    print("=== своя ротация аккаунта: бесшовно и по правилам ===")

    # ── 1. заглушка refresh: копия безопасна, донор остаётся в своём входе ──
    with temp_root() as tmp:
        root = pathlib.Path(tmp)
        prepare(mod, root)
        target = make_area(root, "p-target")
        donor = make_area(root, "p-donor")
        put_record(mod, target, "access-target", "stub-refresh", epoch="epoch-target")
        put_record(mod, donor, "access-donor", "stub-donor-refresh", epoch="epoch-donor")
        ok, why = mod.rotate_from_donor(target)
        check(ok, "ротация с заглушкой не удалась: %s" % why)
        rec = get_record(mod, target)
        check(rec.get("accessToken") == "access-donor",
              "в целевой области не оказался аккаунт донора: %r" % rec.get("accessToken"))
        check(rec.get("loginEpoch") == "epoch-target",
              "эпоха входа целевой области сменилась — смена будет НЕ бесшовной: %r"
              % rec.get("loginEpoch"))
        check(int(rec.get("generation") or 0) > 5,
              "поколение не выросло — приложение может счесть запись устаревшей")
        donor_rec = get_record(mod, donor)
        check(donor_rec.get("accessToken") == "access-donor",
              "донор потерял свой вход, хотя refresh — заглушка: копия безопасна")

    # ── 2. настоящий refresh: это перенос — у донора запись убирается ──
    with temp_root() as tmp:
        root = pathlib.Path(tmp)
        prepare(mod, root)
        target = make_area(root, "p-target")
        donor = make_area(root, "p-donor")
        put_record(mod, target, "access-target", "stub-refresh", epoch="epoch-target")
        put_record(mod, donor, "access-donor", "real-refresh", epoch="epoch-donor")
        ok, why = mod.rotate_from_donor(target)
        check(ok, "ротация с настоящим refresh не удалась: %s" % why)
        rec = get_record(mod, target)
        check(rec.get("accessToken") == "access-donor",
              "в целевой области не оказался аккаунт донора")
        check(rec.get("loginEpoch") == "epoch-target",
              "эпоха входа целевой области сменилась — смена будет НЕ бесшовной")
        check(not get_record(mod, donor).get("accessToken"),
              "настоящий refresh остался в обоих местах — две копии делят "
              "одноразовый refresh и ломают друг друга ([G623])")

    # ── 3. донор занят: его вход не трогаем ──
    with temp_root() as tmp:
        root = pathlib.Path(tmp)
        prepare(mod, root)
        target = make_area(root, "p-target")
        donor = make_area(root, "p-donor")
        put_record(mod, target, "access-target", "stub-refresh", epoch="epoch-target")
        put_record(mod, donor, "access-donor", "stub-donor-refresh")
        mark_busy(donor)
        ok, why = mod.rotate_from_donor(target)
        check(not ok, "взяли аккаунт у области, где шла работа: %s" % why)
        check(get_record(mod, donor).get("accessToken") == "access-donor",
              "донор с недавней работой потерял вход")

    # ── 4. донор запущен (десктоп открыт): его вход не трогаем ──
    with temp_root() as tmp:
        root = pathlib.Path(tmp)
        prepare(mod, root)
        mod.running_areas = lambda: {"p-donor"}
        target = make_area(root, "p-target")
        donor = make_area(root, "p-donor")
        put_record(mod, target, "access-target", "stub-refresh", epoch="epoch-target")
        put_record(mod, donor, "access-donor", "stub-donor-refresh")
        ok, why = mod.rotate_from_donor(target)
        check(not ok, "взяли аккаунт у области с открытым десктопом: %s" % why)

    # ── 4-а. рантайм донора не читается ⇒ считаем его занятым ──
    with temp_root() as tmp:
        root = pathlib.Path(tmp)
        prepare(mod, root)
        target = make_area(root, "p-target")
        donor = make_area(root, "p-donor")
        put_record(mod, target, "access-target", "stub-refresh", epoch="epoch-target")
        put_record(mod, donor, "access-donor", "stub-donor-refresh")
        mark_unreadable(donor)
        ok, why = mod.rotate_from_donor(target)
        check(not ok,
              "взяли аккаунт у области, чей рантайм не прочитался: %s" % why)
        check(get_record(mod, donor).get("accessToken") == "access-donor",
              "донор с нечитаемым рантаймом потерял вход")

    # ── 4-б. главный десктоп (окно владельца) донором не бывает ──
    with temp_root() as tmp:
        root = pathlib.Path(tmp)
        prepare(mod, root)
        target = make_area(root, "p-target")
        main_dir = make_area(root, ".minimax")
        put_record(mod, target, "access-target", "stub-refresh", epoch="epoch-target")
        put_record(mod, main_dir, "access-main", "stub-main-refresh")
        ok, why = mod.rotate_from_donor(target)
        check(not ok, "взяли аккаунт у главного десктопа (окно владельца): %s" % why)
        check(get_record(mod, main_dir).get("accessToken") == "access-main",
              "главный десктоп потерял свой вход")

    # ── 5. донора нет ⇒ честный отказ ──
    with temp_root() as tmp:
        root = pathlib.Path(tmp)
        prepare(mod, root)
        target = make_area(root, "p-target")
        put_record(mod, target, "access-target", "stub-refresh", epoch="epoch-target")
        ok, why = mod.rotate_from_donor(target)
        check(not ok, "ротация «прошла» без единого донора")
        check(bool(why), "отказ без причины — владельцу нечего читать")

    if failures:
        print("❌ приёмка своей ротации: FAIL (%d)" % len(failures))
        return 1
    print("✅ приёмка своей ротации: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
