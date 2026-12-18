# -*- coding: utf-8 -*-
"""Приёмка сигнала смены аккаунта `[account-switch]`.

Заказ владельца (10.12.2026, 14:18): после **успешной** смены аккаунта в
сессию Bunny уходит ровно одно сообщение с маркером `[account-switch]`
(«аккаунт поменян, очки есть — оживляй нитки, которые были в работе и упали»).

Что проверяем:

1. **Маркер в тексте.** Первая строка сообщения — **ровно** `[account-switch]`
   (его читает автопилот; идентификатор менять нельзя). В тексте есть и
   понятная просьба поднять нитки, и новый аккаунт, и время смены.
2. **Одно сообщение на одну смену.** Повторное уведомление той же смены
   (ретрай переключения) **не** создаёт второго сообщения.
3. **Сбой отправки не ломает смену.** Если доставка падает — смена аккаунта
   всё равно считается выполненной (в лайт-версии — `renew()` возвращает
   «аккаунт заменён»), а причина пишется в журнал.
4. **Подъём по обеим причинам.** Нитка после смены профиля может упасть и по
   50110 («insufficient balance»), и по «managed OAuth bearer is not synced» —
   в тексте сигнала названы обе.
5. **Обе версии шлют сигнал.** Лайт-версия (`LiteCore.renew`) и полная
   (`minimax-autheal.py renew`) вызывают отправку после успешной смены.

Запуск: python tools/minimax-project-areas/test_account_switch_signal.py
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sqlite3
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
LITE_DIR = HERE.parent / "minigen-lite"


def load_signal():
    """Подключить общий модуль сигнала."""
    spec = importlib.util.spec_from_file_location(
        "minigen_account_signal_under_test", str(HERE / "minigen_account_signal.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_lite():
    """Подключить ядро лайт-версии (тесты лежат рядом с ним)."""
    if str(LITE_DIR) not in sys.path:
        sys.path.insert(0, str(LITE_DIR))
    import minigen_lite_core as lite  # noqa: E402
    return lite


def load_autheal():
    """Подключить лечащего полной версии."""
    spec = importlib.util.spec_from_file_location(
        "minimax_autheal_under_test", str(HERE / "minimax-autheal.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ───────────────────────────────────────────── подделки (без сети и без боевых мест)

class FakeCore:
    """Подделка `minigen_core` — нужна только `main_area()`."""

    def __init__(self, folder: str = "/tmp/bunny") -> None:
        self.folder = folder

    def main_area(self) -> dict:
        return {"slug": "main", "title": "МОЗГ (главный десктоп)",
                "folder": self.folder, "dir": pathlib.Path(self.folder)}


class FakeSessionWatch:
    """Подделка сторожа сессий: считает отправленные сообщения.

    ⚠️ `send_to_session` — **тот же** вызывающий, что и у спасательного
    восстановителя: доставка идёт существующим путём, свой не заводим.
    """

    def __init__(self, fail: bool = False, boom: bool = False,
                 lands: bool = True) -> None:
        self.core = FakeCore()
        self.sent: list = []
        self.fail = fail
        self.boom = boom
        #: доходит ли сообщение до переписки сессии (живой случай 10.12.2026:
        #: `mcode exec` падает с «Session already has an active Turn», а
        #: отправка отчитывается успехом ⇒ проверка по факту обязательна).
        self.lands = lands

    def send_to_session(self, area: dict, sess: dict, text: str,
                        background: bool = True, force: bool = False,
                        tag: str = "", why: str = "", **kw) -> dict:
        if self.boom:
            raise RuntimeError("доставка упала")
        if self.fail:
            return {"ok": False, "why": "сессия закрыта"}
        self.sent.append({"area": area, "sess": sess, "text": text,
                           "tag": tag, "why": why, "background": background,
                           "check_closed": kw.get("check_closed", True),
                           "force_closed": kw.get("force_closed", False)})
        return {"ok": True, "why": "ход пошёл (pid 1)"}


class FakeSessionWatchWithDb(FakeSessionWatch):
    """Подделка сторожа с базой рантайма — чтобы проверка доставки работала."""

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.rows: list = []

    def send_to_session(self, area: dict, sess: dict, text: str, **kw) -> dict:
        res = super().send_to_session(area, sess, text, **kw)
        if self.lands:
            self.rows.append({"data_json": json.dumps(
                {"msg_content": text, "role": "user"}, ensure_ascii=False)})
        return res


def fake_bunny_root(sw) -> dict:
    """Ответ «сторожа» на поиск корневой сессии агента bunny."""
    return {"session_id": "sess-bunny-1", "workspace_dir": "/tmp/bunny",
            "status": "active", "title": "Bunny", "error_code": 0}


class FakeLiteSwitch:
    """Подделка `minimax-switch.py` для лайт-версии — без сети."""

    PANEL_BASE = "https://example.invalid/signin"
    SIGNIN_TZ = "Europe%2FMoscow"

    def __init__(self) -> None:
        self.store: dict = {}
        self.meta: dict = {}
        self.app_state: dict = {"status": "authenticated", "generation": 7}
        self.installed: list = []
        self.claimed_cell: dict = {"day_no": 1, "points": 400, "status": 3}

    def store_key(self, area) -> str:
        return "com.minimax.mcode.oauth.prod.en\0fake"

    def read_store(self, area) -> dict:
        return self.store

    def read_meta(self, area) -> dict:
        return self.meta

    def read_app_state(self, area) -> dict:
        return self.app_state

    def account_state(self, area) -> dict:
        return {"area": "p", "slug": "main", "title": "МОЗГ (главный десктоп)",
                "running": True, "has_record": bool(self.store),
                "app_status": self.app_state.get("status", ""),
                "app_generation": self.app_state.get("generation"),
                "state": "жив", "live": True, "broken": False,
                "email": self.meta.get("email", ""),
                "karman_id": self.meta.get("karman_account_id"),
                "points_today": 400, "claimed_today": True, "next_points": 400,
                "day_no": 1}

    def today_cell(self, payload: dict) -> dict:
        return self.claimed_cell

    def claimed(self, cell: dict) -> bool:
        return int(cell.get("status") or 0) in (2, 3)

    def panel(self, token: str, action: str = "status") -> tuple:
        return 200, {"base_resp": {"status_code": 0}, "data": {"days": []}}

    def karman_available(self, project: str = "", area: str = "") -> tuple:
        now = int(time.time() * 1000)
        return 200, {"access_token": "acc-new", "refresh_token": "ref-new",
                     "expires_at_ms": now + 8 * 3600 * 1000,
                     "account": {"id": 77, "email": "new@example.invalid"}}

    # ⚠️ Живая линия (18.12.2026) сама ходит в Карман: адрес и токен комнаты берёт
    # у переключателя. В приёмке сеть не нужна — метод ядра подменяется, а эти два
    # адреса нужны, чтобы подделка выглядела полной.
    def karman_base(self) -> str:
        return "https://karman.invalid"

    def karman_token(self) -> str:
        return "room-token"

    def area_project(self, area) -> str:
        return "brain_matrica"

    def install_pair(self, area, access: str, refresh: str, expires_ms,
                     email: str = "", karman_id=None) -> bool:
        self.installed.append({"access": access, "email": email})
        self.meta = {"email": email, "karman_account_id": karman_id,
                     "switched_at_ms": int(time.time() * 1000)}
        self.store = {"records": {self.store_key(area): {
            "accessToken": access, "refreshToken": refresh or "stub",
            "expiresAtMs": int(expires_ms or 0), "generation": 8,
            "loginEpoch": "epoch-1", "email": email}}}
        self.app_state = {"status": "authenticated", "generation": 8}
        return True


def make_runtime_db(profile: pathlib.Path) -> pathlib.Path:
    """База рантайма с отказом по очкам (минимальный набор таблиц)."""
    path = profile / "v2" / "sqlite" / "runtime-state.sqlite"
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    con.execute("create table if not exists local_runtime_sessions "
                "(session_id text, error_code integer, error_message text)")
    con.execute("create table if not exists local_runtime_turn_ingress "
                "(turn_id text, session_id text, status text, accepted_at_ms integer, "
                "completed_at_ms integer)")
    con.execute("create table if not exists local_runtime_background_tasks "
                "(task_id text, owner_session_id text, status text, "
                "created_at_ms integer, updated_at_ms integer, ended_at_ms integer, "
                "record_json text)")
    now = int(time.time() * 1000)
    con.execute("insert into local_runtime_sessions (session_id, error_code, "
                "error_message) values (?,?,?)",
                ("sess-x", 50110, "insufficient balance (1008)"))
    con.execute("insert into local_runtime_turn_ingress (turn_id, session_id, "
                "status, accepted_at_ms, completed_at_ms) values (?,?,?,?,?)",
                ("t1", "sess-x", "failed", now - 5000, now - 5000))
    con.commit()
    con.close()
    return path


class RecordingSignal:
    """Подделка общего модуля сигнала: считает вызовы и умеет падать."""

    def __init__(self, boom: bool = False) -> None:
        self.calls: list = []
        self.boom = boom

    def notify_switch(self, scope: str = "", email: str = "", generation: int = 0,
                      switched_at_ms: int = 0, **kw) -> dict:
        if self.boom:
            raise RuntimeError("сигнал упал")
        self.calls.append({"scope": scope, "email": email,
                           "generation": generation,
                           "switched_at_ms": switched_at_ms})
        return {"ok": True, "sent": True, "why": "ход пошёл", "key": "k"}


# ─────────────────────────────────────────────────────────────── проверки

def test_marker_in_message(sig) -> list[str]:
    """Маркер `[account-switch]` — ровно в первой строке, и он единственный."""
    failures: list[str] = []
    text = sig.build_message("main", "user@example.com", 42, 1768000000000)
    lines = text.splitlines()
    if not lines or lines[0] != "[account-switch]":
        failures.append("первая строка — не маркер: %r" % (lines[:1],))
    if text.count("[account-switch]") != 1:
        failures.append("маркер должен быть один: %r" % text)
    if "аккаунт поменян" not in text:
        failures.append("нет понятной просьбы поднять нитки")
    if "user@example.com" not in text:
        failures.append("нет имени нового аккаунта")
    if "время смены" not in text:
        failures.append("нет времени смены")
    if "50110" not in text:
        failures.append("не назван отказ по очкам (50110)")
    if "managed OAuth bearer is not synced" not in text:
        failures.append("не назван несинхронизированный OAuth-токен")
    return failures


def test_one_message_per_switch(sig) -> list[str]:
    """Повторное уведомление той же смены не создаёт второго сообщения."""
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        sw = FakeSessionWatchWithDb()
        orig = sig.bunny_root_session
        orig_delivered = sig.delivered
        sig.bunny_root_session = lambda s: fake_bunny_root(s)
        sig.delivered = lambda s, since=0, marker=None: bool(s.rows)
        try:
            first = sig.notify_switch("main", "user@example.com", 42,
                                      1768000000000, sessionwatch=sw,
                                      folder=folder)
            second = sig.notify_switch("main", "user@example.com", 42,
                                       1768000000000, sessionwatch=sw,
                                       folder=folder)
        finally:
            sig.bunny_root_session = orig
            sig.delivered = orig_delivered
        if not first.get("sent"):
            failures.append("первая отправка не ушла: %s" % first.get("why"))
        if len(sw.sent) != 1:
            failures.append("сообщений после повтора: %d (ожидался 1)" % len(sw.sent))
        if second.get("sent"):
            failures.append("повторное уведомление отправило сообщение")
        if "уже уведомлено" not in (second.get("why") or ""):
            failures.append("повтор не объяснён: %r" % second.get("why"))
    return failures


def test_other_switch_is_not_blocked(sig) -> list[str]:
    """Другая смена (новое поколение входа) — другое сообщение."""
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        sw = FakeSessionWatchWithDb()
        orig = sig.bunny_root_session
        orig_delivered = sig.delivered
        sig.bunny_root_session = lambda s: fake_bunny_root(s)
        sig.delivered = lambda s, since=0, marker=None: bool(s.rows)
        try:
            sig.notify_switch("main", "user@example.com", 42, 1768000000000,
                              sessionwatch=sw, folder=folder)
            sig.notify_switch("main", "user@example.com", 43, 1768000060000,
                              sessionwatch=sw, folder=folder)
        finally:
            sig.bunny_root_session = orig
            sig.delivered = orig_delivered
        if len(sw.sent) != 2:
            failures.append("две разные смены дали %d сообщений (ожидалось 2)"
                            % len(sw.sent))
    return failures


def test_silent_failure_is_not_mistaken_for_success(sig) -> list[str]:
    """Отправка отчиталась успехом, но сообщение не легло ⇒ это не успех.

    ⚠️ Живой случай 10.12.2026: `mcode exec` упал с «Session already has an
    active Turn», а отправка отчиталась «ход пошёл» ⇒ автопилот маркер не
    увидел. Значит, успех проверяется **по факту** (по базе рантайма), а не
    по возврату отправки.
    """
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        # сообщение НЕ доходит до переписки (сессия занята)
        sw = FakeSessionWatchWithDb(lands=False)
        orig = sig.bunny_root_session
        orig_delivered = sig.delivered
        sig.bunny_root_session = lambda s: fake_bunny_root(s)
        sig.delivered = lambda s, since=0, marker=None: bool(s.rows)
        try:
            res = sig.notify_switch("main", "user@example.com", 42,
                                    1768000000000, sessionwatch=sw,
                                    folder=folder, attempts=2, wait_sec=0.0,
                                    verify_sec=0.0)
        finally:
            sig.bunny_root_session = orig
            sig.delivered = orig_delivered
        if res.get("sent"):
            failures.append("доставка не состоялась, а отмечена как отправленная")
        if "не доставлено" not in (res.get("why") or ""):
            failures.append("недоставка не объяснена: %r" % res.get("why"))
        # ⚠️ и повтор возможен: отметка «failed» ⇒ можно послать ещё раз
        if sig.notification_state(res["key"], folder) != "failed":
            failures.append("после недоставки отметка должна быть failed, "
                             "а не %r" % sig.notification_state(res["key"], folder))
    return failures


def test_send_failure_does_not_break_switch(sig) -> list[str]:
    """Сбой отправки сигнала не ломает саму смену аккаунта."""
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        sw = FakeSessionWatch(fail=True)
        orig_root = sig.bunny_root_session
        orig_delivered = sig.delivered
        sig.bunny_root_session = lambda s: fake_bunny_root(s)
        sig.delivered = lambda s, since=0, marker=None: False
        try:
            res = sig.notify_switch("main", "user@example.com", 42,
                                    1768000000000, sessionwatch=sw,
                                    folder=folder, attempts=1, wait_sec=0.0,
                                    verify_sec=0.0)
        finally:
            sig.bunny_root_session = orig_root
            sig.delivered = orig_delivered
        if res.get("ok"):
            failures.append("сбой доставки не должен выглядеть как успех")
        if res.get("sent"):
            failures.append("сбой доставки: сообщение помечено как отправленное")
        if not (res.get("why") or ""):
            failures.append("сбой доставки без объяснения")

        # 💥 авария внутри доставки — тоже не должна вылететь наружу
        sw2 = FakeSessionWatch(boom=True)
        orig_root = sig.bunny_root_session
        orig_delivered = sig.delivered
        sig.bunny_root_session = lambda s: fake_bunny_root(s)
        sig.delivered = lambda s, since=0, marker=None: False
        try:
            res2 = sig.notify_switch("main", "user@example.com", 42,
                                     1768000000000, sessionwatch=sw2,
                                     folder=folder, attempts=1, wait_sec=0.0,
                                     verify_sec=0.0)
        finally:
            sig.bunny_root_session = orig_root
            sig.delivered = orig_delivered
        if res2.get("sent"):
            failures.append("авария доставки: сообщение помечено как отправленное")
    return failures


def test_closed_session_guard_is_lifted(sig) -> list[str]:
    """Стража «сессия закрыта» снята — иначе сигнал не уйдёт никогда.

    ⚠️ Живой случай 10.12.2026: корневая сессия агента `bunny` между заходами
    владельца стоит с финальным ответом ⇒ рантайм считает её закрытой ⇒
    обычная отправка отказала бы. Но сигнал обязан лежать в переписке сессии.
    """
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        sw = FakeSessionWatchWithDb()
        orig = sig.bunny_root_session
        orig_delivered = sig.delivered
        sig.bunny_root_session = lambda s: fake_bunny_root(s)
        sig.delivered = lambda s, since=0, marker=None: bool(s.rows)
        try:
            sig.notify_switch("main", "user@example.com", 42, 1768000000000,
                              sessionwatch=sw, folder=folder)
        finally:
            sig.bunny_root_session = orig
            sig.delivered = orig_delivered
        if not sw.sent:
            failures.append("сообщение не отправлялось вовсе")
        elif sw.sent[0].get("check_closed") is not False:
            failures.append("стража «сессия закрыта» не снята — сигнал в бою "
                             "не уйдёт")
    return failures


def _lite_core(lite, root, switch):
    """Ядро лайт-версии с подменённой сетью — без Кармана и без вендора.

    ⚠️ Живая линия (18.12.2026): аккаунт берём **у Кармана** (по кругу, без
    проверок с его стороны), свежую пару — из своей карточки, а очки проверяем
    **у себя** (`credit/details`). В приёмке сети нет ⇒ подменяем ровно эти
    четыре места.
    """
    profile = root / "profile"
    profile.mkdir(parents=True, exist_ok=True)
    state_dir = root / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    make_runtime_db(profile)
    core = lite.LiteCore(profile_dir=profile, switch=switch,
                         state_dir=state_dir, log=lambda m: None)
    core.karman_available = lambda project="", area="": switch.karman_available(project, area)
    core.local_card_by_email = lambda email: None
    core.points_state = lambda access: {"state": "alive", "why": "стенд: очки есть",
                                        "remaining": 500.0}
    core.probe_token = lambda access: ("ok", "стенд: модель отвечает")
    core.vendor_panel = lambda token, action="status": switch.panel(token, action)
    return core


def test_lite_renew_sends_no_signal(lite) -> list[str]:
    """Лайт-версия: успешная смена — и **никакого** сообщения в Bunny.

    ⚠️ Заказ владельца 18.12.2026: «пусть этого не делает больше, я вручную
    продлеваю сессии». Значит, лайт-версия сигнал `[account-switch]` НЕ шлёт
    (модуль остаётся ради полной версии МиниГена).
    """
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        switch = FakeLiteSwitch()
        signal = RecordingSignal()
        core = _lite_core(lite, root, switch)
        orig = lite.load_account_signal
        lite.load_account_signal = lambda *a, **kw: signal
        try:
            res = core.renew(extend_first=False)
        finally:
            lite.load_account_signal = orig
        if res.get("action") != "аккаунт заменён":
            failures.append("смена не состоялась: %r" % res)
            return failures
        if len(signal.calls) != 0:
            failures.append("сообщений после смены: %d (ожидался 0 — сигнал отключён)"
                            % len(signal.calls))
        if len(switch.installed) != 1:
            failures.append("вход не поставился: %r" % switch.installed)
    return failures


def test_lite_renew_takes_account_from_karman(lite) -> list[str]:
    """Лайт-версия берёт аккаунт **у Кармана** и подменяет десктоп.

    ⚠️ Заказ владельца 17.12.2026: «карман отдает, а минигенлайт проверяет» —
    проверка очков у себя (`credit/details`), и если очков нет — просим у Кармана
    следующий аккаунт.
    """
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        switch = FakeLiteSwitch()
        core = _lite_core(lite, root, switch)
        res = core.renew(extend_first=False)
        if res.get("action") != "аккаунт заменён":
            failures.append("смена не состоялась: %r" % res)
            return failures
        if len(switch.installed) != 1:
            failures.append("вход не поставился: %r" % switch.installed)
            return failures
        if switch.installed[0].get("email") != "new@example.invalid":
            failures.append("поставлен не тот аккаунт: %r" % switch.installed[0])
    return failures


def test_lite_renew_asks_next_when_no_points(lite) -> list[str]:
    """Очков у аккаунта нет ⇒ lite просит у Кармана **следующий**.

    ⚠️ Проверка очков — у нас, на машине потребителя (на боевом боксе вендор
    режет проверки по IP, поэтому проверять на стороне Кармана бессмысленно).
    """
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        switch = FakeLiteSwitch()
        core = _lite_core(lite, root, switch)
        calls = {"n": 0}

        def _karman(project: str = "", area: str = "") -> tuple:
            calls["n"] += 1
            now = int(time.time() * 1000)
            return 200, {"access_token": "acc-new", "refresh_token": "ref-new",
                         "expires_at_ms": now + 8 * 3600 * 1000,
                         "account": {"id": 77, "email": "new@example.invalid"}}

        core.karman_available = _karman
        core.points_state = lambda access: {"state": "empty", "why": "остаток 0",
                                            "remaining": 0.0}
        ok, why, _acc = core.acquire()
        if ok:
            failures.append("аккаунт без очков взят: %r" % why)
        if calls["n"] < 2:
            failures.append("у Кармана спросили %d раз(а) — а должны были спросить "
                            "следующий аккаунт (очков нет)" % calls["n"])
    return failures



def test_full_version_sends_signal(autheal) -> list[str]:
    """Полная версия: успешная смена ⇒ сигнал в сессию Bunny."""
    failures: list[str] = []
    calls: list = []
    logs: list = []

    area = {"slug": "test-area", "title": "Тестовая область",
            "dir": pathlib.Path("/tmp/p-test-area"), "folder": "",
            "karman": "test-area", "autoheal": True}

    # ── подмены: ни сети, ни пула, ни десктопа ──────────────────────────────
    save = {k: getattr(autheal, k) for k in (
        "pull_account", "rotate_local", "claim_bonus", "store_generation",
        "current_account", "login_lost", "desktop_running", "owner_changed_recently",
        "account_switch_lock", "save_cooldowns", "log", "_state", "load_switch")}

    class FakeLock:
        def __enter__(self):
            return True

        def __exit__(self, *exc):
            return False

    try:
        autheal.pull_account = lambda switch, a: (0, "аккаунт получен")
        autheal.rotate_local = lambda switch, a: (False, "не нужно")
        autheal.claim_bonus = lambda switch, adir: "бонус активирован (тест)"
        autheal.store_generation = lambda adir: 7
        autheal.current_account = lambda adir: "new@example.invalid"
        autheal.login_lost = lambda adir: ""
        autheal.desktop_running = lambda slug: False
        autheal.owner_changed_recently = lambda area, window=900: (False, 0)
        autheal.account_switch_lock = lambda *a, **kw: FakeLock()
        autheal.save_cooldowns = lambda: None
        autheal.log = lambda m: logs.append(str(m))
        autheal._state = {"last_heal": {}, "install": {}, "probe": {}, "pulls": {},
                          "backoff": {}, "activated": {}, "burst": {}, "alarm": {},
                          "pause_notice": {}, "failure": {}, "idle": {}}
        autheal.notify_account_switch = (
            lambda a, generation=0, switched_at_ms=0, account="": calls.append({
                "area": a, "generation": generation,
                "switched_at_ms": switched_at_ms, "account": account}) or
            {"ok": True, "sent": True, "why": "ход пошёл", "key": "k"})

        ok, why = autheal.renew(object(), area)
    finally:
        for key, value in save.items():
            setattr(autheal, key, value)

    if not ok:
        failures.append("смена не состоялась: %s" % why)
    if len(calls) != 1:
        failures.append("вызовов сигнала: %d (ожидался 1)" % len(calls))
    elif calls[0].get("account") != "new@example.invalid":
        failures.append("в сигнале не тот аккаунт: %r" % calls[0])

    # ⚠️ вызов стоит в `renew()` — сразу после записи `_state["install"][slug]`
    src = pathlib.Path(autheal.__file__).read_text(encoding="utf-8")
    if "notify_account_switch(area," not in src:
        failures.append("в renew() нет вызова notify_account_switch")
    elif src.index("notify_account_switch(area,") < src.index('_state["install"][slug] = {'):
        failures.append("сигнал уходит ДО записи состояния смены — слишком рано")
    return failures


def test_retry_after_miss_is_allowed(sig) -> list[str]:
    """Повтор после недоставки **разрешён** (лекарка команд не должна мешать).

    ⚠️ Живой случай 10.12.2026: первая отправка отчиталась успехом, но
    сообщение не легло (сессия занята ходом). Повтор упирался в «та же команда
    уже отправлялась» — а сообщения-то не было ⇒ повтор обязан пройти.
    """
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        sw = FakeSessionWatchWithDb(lands=False)
        orig = sig.bunny_root_session
        orig_delivered = sig.delivered
        sig.bunny_root_session = lambda s: fake_bunny_root(s)
        # ⚠️ проверка доставки: первая попытка — нет, вторая — да
        state = {"calls": 0}

        def fake_delivered(s, since=0, marker=None):
            state["calls"] += 1
            return state["calls"] > 1

        sig.delivered = fake_delivered
        try:
            res = sig.notify_switch("main", "user@example.com", 42,
                                    1768000000000, sessionwatch=sw,
                                    folder=folder, attempts=2, wait_sec=0.0,
                                    verify_sec=0.0)
        finally:
            sig.bunny_root_session = orig
            sig.delivered = orig_delivered
        if not res.get("sent"):
            failures.append("повтор после недоставки не сработал: %r" % res.get("why"))
        if len(sw.sent) != 2:
            failures.append("попыток отправки: %d (ожидалось 2)" % len(sw.sent))
        elif sw.sent[1].get("check_closed") is not False and \
                not sw.sent[1].get("force_closed"):
            failures.append("повтор не снял стражу «та же команда уже уходила»")
    return failures


def test_uses_existing_delivery_path(sig) -> list[str]:
    """Доставка — существующий путь сторожа сессий, свой не заводим."""
    failures: list[str] = []
    src = (HERE / "minigen_account_signal.py").read_text(encoding="utf-8")
    if "send_to_session" not in src:
        failures.append("нет вызова send_to_session — доставка не та")
    if "minimax-sessionwatch.py" not in src:
        failures.append("нет ссылки на minimax-sessionwatch.py")
    if "agent_name = 'bunny'" not in src:
        failures.append("приёмник не корневая сессия агента bunny")
    return failures


def test_shared_ledger_between_versions(sig) -> list[str]:
    """Файл отметок «уже уведомил» — один на обе версии."""
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = pathlib.Path(tmp)
        sig.mark_notified("key-1", "main", "user@example.com", 42, 1768000000000,
                          status="sent", folder=folder)
        path = folder / sig.NOTIFIED_FILE
        if not path.is_file():
            failures.append("файл отметок не создан")
            return failures
        data = json.loads(path.read_text(encoding="utf-8"))
        if "key-1" not in data:
            failures.append("отметка не записана: %r" % data)
        if not sig.already_notified("key-1", folder):
            failures.append("отметка не читается обратно")
    return failures


def main() -> int:
    failures: list[str] = []
    sig = load_signal()
    lite = load_lite()
    autheal = load_autheal()

    checks = [
        ("маркер [account-switch] в первой строке текста",
         lambda: test_marker_in_message(sig)),
        ("одно сообщение на одну смену (повтор не дублирует)",
         lambda: test_one_message_per_switch(sig)),
        ("другая смена — другое сообщение",
         lambda: test_other_switch_is_not_blocked(sig)),
        ("недоставка не выдаётся за успех (живой случай 10.12)",
         lambda: test_silent_failure_is_not_mistaken_for_success(sig)),
        ("стража «сессия закрыта» снята (иначе сигнал не уйдёт)",
         lambda: test_closed_session_guard_is_lifted(sig)),
        ("повтор после недоставки разрешён (живой случай 10.12)",
         lambda: test_retry_after_miss_is_allowed(sig)),
        ("сбой отправки не ломает смену",
         lambda: test_send_failure_does_not_break_switch(sig)),
        ("лайт-версия НЕ шлёт сигнал в Bunny (заказ владельца 18.12.2026)",
         lambda: test_lite_renew_sends_no_signal(lite)),
        ("лайт-версия берёт аккаунт у Кармана и подменяет десктоп",
         lambda: test_lite_renew_takes_account_from_karman(lite)),
        ("очков у аккаунта нет — lite просит у Кармана следующий",
         lambda: test_lite_renew_asks_next_when_no_points(lite)),
        ("полная версия шлёт сигнал после смены",
         lambda: test_full_version_sends_signal(autheal)),
        ("доставка — существующий путь сторожа сессий",
         lambda: test_uses_existing_delivery_path(sig)),
        ("отметки «уже уведомил» — общий файл на двоих",
         lambda: test_shared_ledger_between_versions(sig)),
    ]
    for title, run in checks:
        try:
            got = run()
        except Exception as exc:  # noqa: BLE001 — падение теста = провал
            got = ["тест упал: %s: %s" % (type(exc).__name__, exc)]
        if got:
            failures.extend(got)
            print("   FAIL: %s" % title)
            for line in got:
                print("         — %s" % line)
        else:
            print("   ok: %s" % title)

    if failures:
        print("❌ приёмка «сигнал смены аккаунта»: FAIL (%d)" % len(failures))
        return 1
    print("✅ приёмка «сигнал смены аккаунта»: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
