# -*- coding: utf-8 -*-
"""Проверки ядра лайт-версии МиниГена — без сети и без живого профиля.

Что проверяем (то, на чём держится сервис):

1. **детектор отказа по очкам** — «insufficient balance (1008)» / `50110`:
   свежий отказ виден, старый (до установки текущего аккаунта) — нет, отказ,
   после которого та же сессия отработала, — тоже нет;
2. **получение аккаунта** — берём ровно у КАРМАНА, короткоживущий токен не
   берём, при отказе вендора пробуем следующий;
3. **применение авторизации** — зовём единственную реализацию входа
   (`minimax-switch.install_pair`) и **не** трогаем профиль при отказе;
4. **проверка результата** — вендор подтвердил токен ⇒ да;
5. **развод с основной версией** — маркер `full` ⇒ лайт уступает; маркер
   `lite` ⇒ лайт действует; два экземпляра не дерутся;
6. **лок смены входа** — критическая секция действительно взаимоисключающая.

Запуск: python tools/minigen-lite/test_minigen_lite_core.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import minigen_lite_core as lite  # noqa: E402
import minigen_lite_policy as policy  # noqa: E402


# ───────────────────────────────────────────── подставной переключатель входа

class FakeSwitch:
    """Подмена `minimax-switch.py`: та же поверхность, без сети и без записи."""

    PANEL_BASE = "https://example.invalid/signin"
    SIGNIN_TZ = "Europe%2FMoscow"

    def __init__(self) -> None:
        self.store: dict = {}
        self.meta: dict = {}
        self.app_state: dict = {"status": "authenticated", "generation": 7}
        self.installed: list = []
        self.store_writes = 0
        self.panel_ok = True
        #: Коды ответа панели по очереди (пусто ⇒ обычное поведение).
        #: Нужно для проверки «сбой вендора — не вердикт о токене».
        self.panel_statuses: list[int] = []
        self.karman_payload: dict = {}
        self.karman_status = 200
        self.karman_calls = 0
        #: Ротировать ли аккаунт на каждый запрос (как настоящий Карман).
        #: Выключается в приёмке «Карман отдаёт тот же аккаунт».
        self.karman_rotate = True
        self.claimed_cell: dict = {"day_no": 1, "points": 400, "status": 3}

    # --- чтение ---
    def store_key(self, area: Path) -> str:
        return "com.minimax.mcode.oauth.prod.en\0fake"

    def read_store(self, area: Path) -> dict:
        return self.store

    def read_meta(self, area: Path) -> dict:
        return self.meta

    def read_app_state(self, area: Path) -> dict:
        return self.app_state

    def account_state(self, area: Path) -> dict:
        return {
            "area": area.name, "slug": "main", "title": "МОЗГ (главный десктоп)",
            "running": True, "has_record": bool(self.store),
            "app_status": self.app_state.get("status", ""),
            "app_generation": self.app_state.get("generation"),
            "state": "жив" if self.panel_ok else "токен не отвечает",
            "live": self.panel_ok, "broken": not self.panel_ok,
            "email": self.meta.get("email", ""),
            "karman_id": self.meta.get("karman_account_id"),
            "points_today": 400, "claimed_today": True, "next_points": 400,
            "day_no": 1,
        }

    def today_cell(self, payload: dict) -> dict:
        return self.claimed_cell

    def claimed(self, cell: dict) -> bool:
        return int(cell.get("status") or 0) in (2, 3)

    # --- сеть ---
    def panel(self, token: str, action: str = "status") -> tuple:
        if self.panel_statuses:
            code = self.panel_statuses.pop(0)
            if code != 200:
                return code, {}
        if not self.panel_ok:
            return 401, {}
        return 200, {"base_resp": {"status_code": 0}, "data": {"days": []}}

    def karman_available(self, project: str = "", area: str = "") -> tuple:
        self.karman_calls += 1
        return self.karman_status, self.karman_payload_now()

    def karman_payload_now(self) -> dict:
        """Ответ Кармана на текущий запрос — с ротацией аккаунтов.

        ⚠️ **Настоящий Карман отдаёт аккаунты по кругу** — каждый запрос
        новый id/почта. Стаб повторял один и тот же аккаунт, и приёмка
        «берём следующего» врёт: на деле следующего не было ⇒ новый дедуп
        («Карман отдаёт тот же аккаунт») ловил повтор и ломал проверку.

        ⚠️ **Первый ответ — ровно как задали** (id и почта из стаба): проверки
        одиночной выдачи смотрят именно на них. Вращение включается со
        второго запроса — там, где на самом деле нужен «следующий».
        """
        payload = self.karman_payload
        if (isinstance(payload, dict) and payload.get("account")
                and self.karman_rotate and self.karman_calls > 1):
            payload = dict(payload)
            account = dict(payload["account"])
            account["id"] = "%s#%d" % (account.get("id", "acc"), self.karman_calls)
            account["email"] = "%s+%d@example.invalid" % (
                str(account.get("email") or "acc").split("@")[0], self.karman_calls)
            payload["account"] = account
        return payload

    def karman_base(self) -> str:
        return "https://karman.invalid"

    def karman_token(self) -> str:
        return "room-token"

    def area_project(self, area: Path) -> str:
        return "brain_matrica"

    # --- запись ---
    def build_record(self, access: str, refresh: str, expires_ms, previous: dict,
                     email: str = "", generation=None) -> dict:
        """Запись токен-стора — как у настоящего `minimax-switch`."""
        return {
            "schemaVersion": 1,
            "accessToken": access,
            "tokenType": "Bearer",
            "refreshToken": refresh or "stub-refresh",
            "expiresAtMs": int(expires_ms or 0),
            "generation": int(generation if generation is not None
                              else ((previous or {}).get("generation") or 1)),
            "loginEpoch": str((previous or {}).get("loginEpoch") or "epoch-1"),
            "email": email,
        }

    def write_store(self, area: Path, store: dict) -> Path:
        self.store = store
        self.store_writes += 1
        return Path(str(area))

    def write_app_state(self, area: Path, generation: int, expires_at_ms: int) -> None:
        self.app_state = {"status": "authenticated", "generation": int(generation)}

    def write_meta(self, area: Path, email: str = "", karman_id=None) -> None:
        self.meta = {"email": email, "karman_account_id": karman_id,
                     "switched_at_ms": int(time.time() * 1000)}

    def install_pair(self, area: Path, access: str, refresh: str, expires_ms,
                     email: str = "", karman_id=None) -> bool:
        self.installed.append({"access": access, "email": email,
                               "karman_id": karman_id, "area": str(area)})
        self.meta = {"email": email, "karman_account_id": karman_id,
                     "switched_at_ms": int(time.time() * 1000)}
        # Настоящий `install_pair` кладёт запись в стор ⇒ подменяем так же,
        # иначе «проверка результата» не найдёт токена.
        self.store = {"records": {self.store_key(area): {
            "accessToken": access, "refreshToken": refresh or "stub",
            "expiresAtMs": int(expires_ms or 0), "generation": 8,
            "loginEpoch": "epoch-1", "email": email}}}
        self.app_state = {"status": "authenticated", "generation": 8}
        return True


# ─────────────────────────────────────────────────────── база рантайма в папке

def make_runtime_db(profile: Path) -> Path:
    """База рантайма с нужными таблицами (минимальная схема)."""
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
    con.commit()
    con.close()
    return path


class CoreCase(unittest.TestCase):
    """Общее: временный профиль, подставной переключатель, чистое состояние."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.profile = root / "profile"
        self.profile.mkdir(parents=True, exist_ok=True)
        self.state_dir = root / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.switch = FakeSwitch()
        # ⚠️ **Источник аккаунтов — КАРМАН** (решение владельца 17.12.2026).
        #    Локальный пул для lite — только источник **подачи** в Карман, а
        #    не источник аккаунтов. Поэтому указываем заведомо несуществующий
        #    каталог: полез бы клиент в локальный пул — тест бы это увидел.
        #    (Живой пул — в `TestLocalPool`.)
        self._old_pool_env = os.environ.get("MINIMAX_LOCAL_POOL")
        os.environ["MINIMAX_LOCAL_POOL"] = str(root / "нет-локального-пула")
        self.core = lite.LiteCore(profile_dir=self.profile, switch=self.switch,
                                  state_dir=self.state_dir)
        # ⚠️ Клиент ходит к вендору и к Карману **своими** устойчивыми
        #    функциями (прямое соединение + перебор адресов) — в тестах их
        #    подменяем заглушкой, чтобы сеть не трогать.
        self.core.vendor_panel = lambda token, action="status": self.switch.panel(token, action)

        def _karman_available(project: str = "", area: str = "") -> tuple:
            self.switch.karman_calls += 1
            # ⚠️ `karman_payload_now()` — с ротацией аккаунтов (как настоящий
            # Карман): иначе стаб отдаёт один и тот же аккаунт и приёмка
            # «берём следующего» проверяет не то.
            return self.switch.karman_status, self.switch.karman_payload_now()

        self.core.karman_available = _karman_available
        self.db = make_runtime_db(self.profile)

    def tearDown(self) -> None:
        if self._old_pool_env is None:
            os.environ.pop("MINIMAX_LOCAL_POOL", None)
        else:
            os.environ["MINIMAX_LOCAL_POOL"] = self._old_pool_env
        self.tmp.cleanup()

    def installed_at(self, ms: int) -> None:
        """Отметка «текущий аккаунт поставлен в <ms>»."""
        self.switch.meta["switched_at_ms"] = ms

    def add_failure(self, session: str, at_ms: int, code: int = 50110,
                    message: str = "insufficient balance (1008)",
                    status: str = "failed") -> None:
        con = sqlite3.connect(str(self.db))
        con.execute("insert into local_runtime_sessions (session_id, error_code, "
                    "error_message) values (?,?,?)", (session, code, message))
        con.execute("insert into local_runtime_turn_ingress (turn_id, session_id, "
                    "status, accepted_at_ms) values (?,?,?,?)",
                    ("turn-" + session, session, status, at_ms))
        con.commit()
        con.close()


# ──────────────────────────────────────────────────────────────── детектор

class TestDetection(CoreCase):

    def test_fresh_failure_is_seen(self) -> None:
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-fresh", now - 10_000)
        hit = self.core.detect_exhaustion()
        self.assertIsNotNone(hit, "свежий отказ по очкам должен быть виден")
        self.assertIn("50110", hit["why"])
        self.assertEqual(hit["session"], "sess-fresh")

    def test_failure_before_install_is_stale(self) -> None:
        now = int(time.time() * 1000)
        self.installed_at(now)
        self.add_failure("sess-old", now - 60_000)
        self.assertIsNone(self.core.detect_exhaustion(),
                          "отказ до установки текущего аккаунта — устаревший")

    def test_failure_followed_by_work_is_stale(self) -> None:
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-worked", now - 30_000)
        con = sqlite3.connect(str(self.db))
        con.execute("insert into local_runtime_turn_ingress (turn_id, session_id, "
                    "status, accepted_at_ms) values (?,?,?,?)",
                    ("turn-ok", "sess-worked", "completed", now - 20_000))
        con.commit()
        con.close()
        self.assertIsNone(self.core.detect_exhaustion(),
                          "сессия после отказа отработала — отказ устарел")

    def test_inner_code_1008_is_seen(self) -> None:
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-1008", now - 5_000, code=1008,
                         message="balance (1008)")
        self.assertIsNotNone(self.core.detect_exhaustion())

    def test_background_task_failure_is_seen(self) -> None:
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        con = sqlite3.connect(str(self.db))
        con.execute("insert into local_runtime_background_tasks (task_id, "
                    "owner_session_id, status, created_at_ms, updated_at_ms, "
                    "ended_at_ms, record_json) values (?,?,?,?,?,?,?)",
                    ("bg1", "sess-bg", "failed", now - 10_000, now - 9_000,
                     now - 8_000,
                     json.dumps({"status": "failed",
                                 "lastError": {"message": "insufficient balance (1008)"}})))
        con.commit()
        con.close()
        hit = self.core.detect_exhaustion()
        self.assertIsNotNone(hit)
        self.assertIn("фоновая задача", hit["why"])

    def test_no_database_no_failure(self) -> None:
        (self.profile / "v2" / "sqlite" / "runtime-state.sqlite").unlink()
        self.assertIsNone(self.core.detect_exhaustion())


# ───────────────────────────────────────────────────────────── получение

class TestAcquire(CoreCase):

    def _good_payload(self) -> dict:
        return {
            "access_token": "acc-1",
            "refresh_token": "ref-1",
            "expires_at_ms": int(time.time() * 1000) + 8 * 3600 * 1000,
            "account": {"id": 91, "email": "user@example.invalid"},
            "tier": "1000",
        }

    def test_takes_account_from_karman(self) -> None:
        self.switch.karman_payload = self._good_payload()
        ok, why, account = self.core.acquire()
        self.assertTrue(ok, why)
        self.assertEqual(account["access"], "acc-1")
        self.assertEqual(account["email"], "user@example.invalid")
        self.assertEqual(self.switch.karman_calls, 1)

    def test_short_lived_token_is_refused(self) -> None:
        payload = self._good_payload()
        payload["expires_at_ms"] = int(time.time() * 1000) + 5 * 60 * 1000
        self.switch.karman_payload = payload
        ok, why, _acc = self.core.acquire()
        self.assertFalse(ok)
        self.assertIn("негодный", why)

    def test_vendor_reject_means_next_account(self) -> None:
        payload = self._good_payload()
        payload["expires_at_ms"] = int(time.time() * 1000) + 5 * 60 * 1000
        self.switch.karman_payload = payload
        self.core.acquire()
        self.assertEqual(self.switch.karman_calls, lite.MAX_PULL_TRIES,
                         "короткоживущий токен — берём следующий, но не больше MAX_PULL_TRIES")

    def test_empty_pool_is_reported(self) -> None:
        self.switch.karman_status = 200
        self.switch.karman_payload = {"reason": "no_free_accounts"}
        ok, why, _acc = self.core.acquire()
        self.assertFalse(ok)
        self.assertIn("пул", why.lower())

    # ── предохранитель КАРМАНА (заказ владельца 18.12.2026, 13:00) ────────
    def _open_breaker(self, minutes: int = 10) -> None:
        """Открыть предохранитель в состоянии (как после серии неудач)."""
        data = self.core.load_state()
        data["karman_off_until_ms"] = int(time.time() * 1000) + minutes * 60_000
        self.core._write_state(data)

    def test_breaker_does_not_block_account_when_it_is_needed(self) -> None:
        """Предохранитель открыт, а аккаунт нужен ⇒ КАРМАН всё равно зовём.

        ⚠️ Живой случай 18.12.2026: сеть легла в 07:54, лайт набил
        предохранитель; сеть ожила в 12:30, аккаунт десктопа был мёртв — а
        лайт 15 минут не ходил в живой КАРМАН. Заказ владельца: «сделай так
        чтобы был доступен всегда для получения аккаунтов».
        """
        self._open_breaker()
        self.switch.karman_payload = self._good_payload()
        ok, why, account = self.core.acquire(force=True)
        self.assertTrue(ok, why)
        self.assertEqual(self.switch.karman_calls, 1,
                         "предохранитель не должен закрывать Карман, когда аккаунт нужен")
        self.assertEqual(account["email"], "user@example.invalid")

    def test_breaker_still_saves_time_when_account_is_not_needed(self) -> None:
        """Обычная попытка (аккаунт не нужен) — предохранитель бережёт время."""
        self._open_breaker()
        ok, why, _acc = self.core.acquire()
        self.assertFalse(ok)
        self.assertEqual(self.switch.karman_calls, 0)
        self.assertIn("предохранитель", why)

    def test_breaker_window_is_short(self) -> None:
        """Пауза предохранителя — короткая (работа не должна стоять)."""
        self.assertLessEqual(lite.KARMAN_BREAKER_MIN, 3,
                             "пауза в предохранителе — это «не тратить время», "
                             "а не «не давать аккаунт»")

    def test_breaker_explains_why_karman_was_unavailable(self) -> None:
        """Журнал отвечает на вопрос «почему карман недоступен»."""
        self.switch.karman_status = 500
        self.switch.karman_payload = {"error": "вендор не ответил"}
        self.core.acquire()
        data = self.core.load_state()
        self.assertIn("вендор не ответил", str(data.get("karman_last_error") or ""))
        self._open_breaker()
        _ok, why, _acc = self.core.acquire()
        self.assertIn("последняя неудача", why)

    def test_same_account_from_karman_is_not_asked_again(self) -> None:
        """Карман повторяет один и тот же аккаунт ⇒ больше не долбим.

        ⚠️ Живой случай 18.12.2026, 13:19: в круге Кармана был один аккаунт
        с нулём очков, и lite спрашивал **25 раз подряд**, получая его же.
        Теперь хватает двух попыток: повтор ⇒ круг пройден целиком.
        """
        payload = self._good_payload()
        self.switch.karman_payload = payload
        self.switch.karman_rotate = False      # Карман повторяет один и тот же
        self.core.points_state = lambda access: {"state": "empty", "why": "остаток 0",
                                                  "remaining": 0.0}
        ok, why, _acc = self.core.acquire(force=True)
        self.assertFalse(ok)
        self.assertIn("тот же аккаунт", why)
        self.assertEqual(self.switch.karman_calls, 2,
                         "повторяющийся аккаунт - второй попытки достаточно")

    def test_renew_reaches_karman_even_with_breaker_open(self) -> None:
        """Путь «нужен свежий аккаунт» идёт в КАРМАН при открытом предохранителе."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-y", now - 5_000)
        self._open_breaker()
        self.switch.karman_payload = {
            "access_token": "acc-new", "refresh_token": "ref-new",
            "expires_at_ms": now + 8 * 3600 * 1000,
            "account": {"id": 78, "email": "new2@example.invalid"},
        }
        res = self.core.renew(extend_first=False)
        self.assertGreaterEqual(self.switch.karman_calls, 1,
                                "Карман должен быть доступен всегда")
        self.assertTrue(res["ok"], res.get("why"))
        self.assertEqual(res["action"], "аккаунт заменён")

    # ── очки проверяем У СЕБЯ (заказ владельца 17.12.2026) ─────────────────
    def test_account_without_points_asks_karman_for_next(self) -> None:
        """Карман отдал аккаунт, а очков нет ⇒ просим у Кармана следующий.

        Карман отдаёт по кругу и ничего не проверяет (вендор с боевого бокса
        режет проверки по IP) ⇒ проверяем мы, у себя. Очков нет — значит
        аккаунт не годится: берём следующий.
        """
        self.switch.karman_payload = self._good_payload()
        self.core.points_state = lambda access: {"state": "empty", "why": "остаток 0",
                                                  "remaining": 0.0}
        ok, why, _acc = self.core.acquire()
        self.assertFalse(ok)
        self.assertEqual(self.switch.karman_calls, lite.MAX_PULL_TRIES,
                         "очков нет — просим следующего, но не больше MAX_PULL_TRIES")

    def test_account_with_points_is_taken(self) -> None:
        """Очки есть ⇒ аккаунт годится (его и подменяем на десктопе)."""
        self.switch.karman_payload = self._good_payload()
        self.core.points_state = lambda access: {"state": "alive", "why": "credit/details 200",
                                                  "remaining": 120.0}
        ok, why, account = self.core.acquire()
        self.assertTrue(ok, why)
        self.assertEqual(account["access"], "acc-1")
        self.assertEqual(self.switch.karman_calls, 1,
                         "с очками аккаунт берём сразу — одного запроса хватает")

    def test_fresh_pair_is_taken_from_local_card(self) -> None:
        """Свежая пара — из своей карточки по почте (у Кармана access протухший)."""
        payload = self._good_payload()
        payload["access_token"] = "access-from-karman"
        payload["account"] = {"id": 91, "email": "0102@example.invalid"}
        self.switch.karman_payload = payload
        card = {"data": {"email": "0102@example.invalid", "access_token": "acc-local",
                         "refresh_token": "ref-local"}}
        self.core.local_card_by_email = lambda email: card
        self.core.points_state = lambda access: {"state": "alive", "why": "credit/details 200",
                                                  "remaining": 10.0}
        ok, why, account = self.core.acquire()
        self.assertTrue(ok, why)
        self.assertEqual(account["access"], "acc-local",
                         "берём свою свежую пару, а не протухшую от Кармана")


# ───────────────────────────────────────────────────────────── применение

class TestApply(CoreCase):

    def test_apply_writes_the_store(self) -> None:
        """Вход пишется в стор профиля (своя установка лайт-версии)."""
        ok, why = self.core.apply({"access": "acc-1", "refresh": "ref-1",
                                   "expires_ms": 1, "email": "u@example.invalid",
                                   "karman_id": 91})
        self.assertTrue(ok, why)
        self.assertEqual(self.switch.store_writes, 1, "запись входа должна быть одна")
        rec = (self.switch.store.get("records") or {}).get(
            self.switch.store_key(self.profile)) or {}
        self.assertEqual(rec.get("accessToken"), "acc-1")
        self.assertEqual(rec.get("email"), "u@example.invalid")
        self.assertEqual(self.switch.meta.get("karman_account_id"), 91)

    def test_apply_without_account_changes_nothing(self) -> None:
        ok, _why = self.core.apply({})
        self.assertFalse(ok)
        self.assertEqual(self.switch.store_writes, 0)

    def test_install_succeeds_when_vendor_panel_is_down(self) -> None:
        """Панель вендора лежит (500), но модель отвечает ⇒ вход СТАВИМ.

        ⚠️ Живой случай 12.12.2026, 00:11–00:35: общий `install_pair`
        отказывался писать вход, потому что панель `signin/status` отдавала
        500 ⇒ **15 аккаунтов подряд взято из пула и ни одного не поставлено**
        (сожжены впустую: Карман считал их занятыми, а работать они не работали).
        """
        self.core.probe_token = lambda token: ("ok", "вендор ответил 200")
        self.switch.panel_statuses = [500, 500]
        ok, why = self.core.apply({"access": "acc-new", "refresh": "ref-new",
                                   "expires_ms": int(time.time() * 1000) + 3600_000,
                                   "email": "new@example.invalid", "karman_id": 77})
        self.assertTrue(ok, why)
        self.assertEqual(self.switch.store_writes, 1, "вход должен быть записан")
        rec = (self.switch.store.get("records") or {}).get(
            self.switch.store_key(self.profile)) or {}
        self.assertEqual(rec.get("accessToken"), "acc-new")

    def test_install_refuses_dead_token(self) -> None:
        """Токен, которому модель не отвечает, в профиль не ставим."""
        self.core.probe_token = lambda token: ("exhausted", "вендор отказал по лимиту")
        ok, why = self.core.apply({"access": "acc-dead", "refresh": "",
                                   "expires_ms": 0, "email": "d@example.invalid",
                                   "karman_id": 78})
        self.assertFalse(ok)
        self.assertIn("негоден", why)
        self.assertEqual(self.switch.store_writes, 0,
                         "мёртвый токен в профиль не пишем")


# ─────────────────────────────────────────────────────────────── проверка

class TestVerify(CoreCase):

    def _put_token(self) -> None:
        self.switch.store = {"records": {self.switch.store_key(self.profile): {
            "accessToken": "acc-1"}}}

    def test_alive(self) -> None:
        self._put_token()
        alive, why = self.core.verify()
        self.assertTrue(alive, why)

    def test_dead(self) -> None:
        self.switch.panel_ok = False
        self._put_token()
        alive, _why = self.core.verify()
        self.assertFalse(alive)

    def test_no_record(self) -> None:
        alive, why = self.core.verify()
        self.assertFalse(alive)
        self.assertIn("нет записи", why)


# ─────────────────────────────────────────────────────────────── развод

class TestArbitration(CoreCase):

    def test_full_owner_wins(self) -> None:
        self.core.write_owner("full", note="тест")
        data = json.loads(self.core.owner_path.read_text(encoding="utf-8"))
        data["pid"] = os.getpid()          # живой процесс
        self.core.owner_path.write_text(json.dumps(data), encoding="utf-8")
        may, why = self.core.may_act()
        self.assertFalse(may, "маркер full ⇒ лайт уступает: " + why)

    def test_lite_owner_acts(self) -> None:
        # Демона полной версии на машине нет — маркер наш ⇒ действовать можно.
        self.core._autheal_processes = lambda: []
        self.core.write_owner("lite", note="тест")
        may, why = self.core.may_act()
        self.assertTrue(may, why)

    def test_another_lite_instance_blocks(self) -> None:
        # Живой посторонний процесс ⇒ его PID принадлежит «другому экземпляру».
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.core.write_owner("lite", note="тест")
            data = json.loads(self.core.owner_path.read_text(encoding="utf-8"))
            data["pid"] = holder.pid
            self.core.owner_path.write_text(json.dumps(data), encoding="utf-8")
            may, why = self.core.may_act()
            self.assertFalse(may, "второй экземпляр лайт-версии не должен трогать вход: " + why)
        finally:
            holder.terminate()
            holder.wait(timeout=10)

    def test_clear_owner_hands_over_to_full(self) -> None:
        self.core.write_owner("lite")
        self.core.clear_owner()
        self.assertEqual(self.core.read_owner().get("owner"), "full")

    def test_clear_owner_on_close_keeps_lite_for_the_service(self) -> None:
        """Окно закрыли ⇒ маркер остаётся лайтом, но без живого pid.

        ⚠️ Живой случай 07.12.2026, 17:31:52: окно отдало маркер «полной
        версии», которой на машине нет ⇒ ротацией не владел никто. Теперь
        маркер отдаётся службе лайт-версии (по общему контракту мёртвый
        владелец ⇒ маркер пуст ⇒ забирает тот, кто реально работает).
        """
        self.core._autheal_processes = lambda: []
        self.core._autheal_pids = lambda: []
        self.core.write_owner("lite")
        res = self.core.clear_owner(reason="closed")
        owner = self.core.read_owner()
        self.assertEqual(owner.get("owner"), "lite")
        self.assertEqual(int(owner.get("pid") or 0), 0)
        self.assertIn("служба лайт-версии", str(owner.get("note")))
        self.assertEqual(res.get("owner"), "lite")

    def test_clear_owner_on_close_hands_to_live_full(self) -> None:
        """Полная версия жива ⇒ маркер отдаём ей (с её pid), а не мёртвому."""
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.core._autheal_pids = lambda: [holder.pid]
            self.core.write_owner("lite")
            self.core.clear_owner(reason="closed")
            owner = self.core.read_owner()
            self.assertEqual(owner.get("owner"), "full")
            self.assertEqual(int(owner.get("pid") or 0), holder.pid)
        finally:
            holder.terminate()
            holder.wait(timeout=10)

    def test_clear_owner_on_close_ignores_dead_full(self) -> None:
        """Мёртвый pid полной версии ⇒ мёртвому владельцу маркер не отдаём."""
        self.core._autheal_pids = lambda: [999999]
        self.core.write_owner("lite")
        self.core.clear_owner(reason="closed")
        self.assertEqual(self.core.read_owner().get("owner"), "lite")

    def test_clear_owner_off_says_nobody(self) -> None:
        """Владелец выключил обслуживание, а полной версии нет ⇒ правда в маркере."""
        self.core._autheal_pids = lambda: []
        self.core.write_owner("lite")
        res = self.core.clear_owner(reason="off")
        owner = self.core.read_owner()
        self.assertEqual(owner.get("owner"), "full")
        self.assertEqual(int(owner.get("pid") or 0), 0)
        self.assertIn("никто", str(owner.get("note")))
        self.assertEqual(res.get("owner"), "full")

    def test_service_facts_report_live_owner(self) -> None:
        """Индикатор считается по фактам: кто владеет маркером и жив ли он."""
        self.core._autheal_processes = lambda: []
        self.core._autheal_pids = lambda: []
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            self.core.write_owner("lite", note="тест")
            data = self.core.owner_path.read_text(encoding="utf-8")
            self.core.owner_path.write_text(
                data.replace('"pid": %d' % os.getpid(), '"pid": %d' % holder.pid),
                encoding="utf-8")
            facts = self.core.service_facts()
            self.assertEqual(facts.get("owner"), "lite")
            self.assertTrue(facts.get("owner_alive"))
            self.assertEqual(int(facts.get("owner_pid") or 0), holder.pid)
        finally:
            holder.terminate()
            holder.wait(timeout=10)

    def test_claim_ownership_refused_while_full_daemon_is_blind(self) -> None:
        """Демон полной версии жив, но маркера не знает ⇒ лайт маркер не ставит."""
        self.core._autheal_processes = lambda: [r"C:\tests\minimax-autheal.py"]
        self.core.full_version_honours_marker = lambda: False
        took, why = self.core.claim_ownership()
        self.assertFalse(took, "маркер ставить нельзя — обе версии сожгли бы аккаунт")
        self.assertIn("раскат", why)
        self.assertFalse(self.core.owner_path.exists(),
                         "маркер не должен появляться, когда он опасен")
        may, _why = self.core.may_act()
        self.assertFalse(may)

    def test_claim_ownership_ok_when_daemon_knows_marker(self) -> None:
        self.core._autheal_processes = lambda: [r"C:\tests\minimax-autheal.py"]
        self.core.full_version_honours_marker = lambda: True
        took, why = self.core.claim_ownership()
        self.assertTrue(took, why)
        self.assertEqual(self.core.read_owner().get("owner"), "lite")
        may, _why = self.core.may_act()
        self.assertTrue(may, "маркер наш — действовать можно")

    def test_claim_ownership_ok_when_full_daemon_is_not_running(self) -> None:
        self.core._autheal_processes = lambda: []
        took, why = self.core.claim_ownership()
        self.assertTrue(took, why)
        self.assertEqual(self.core.read_owner().get("owner"), "lite")


# ─────────────────────────────────────────────────────────────────── лок

class TestLock(CoreCase):

    def test_lock_is_exclusive(self) -> None:
        with self.core.switch_lock() as got:
            self.assertTrue(got, "первый должен взять лок")
            self.assertTrue(self.core.switch_lock_path.exists())
            # Второй экземпляр лок взять не может (ждать не будем — таймаут мал).
            second = lite.LiteCore(profile_dir=self.profile, switch=self.switch,
                                   state_dir=self.state_dir)
            with second.switch_lock(timeout=1.0) as got2:
                self.assertFalse(got2, "лок не должен достаться второму")
        self.assertFalse(self.core.switch_lock_path.exists(),
                         "после выхода лок снимается")

    def test_stale_lock_is_taken_over(self) -> None:
        self.core.switch_lock_path.write_text(json.dumps({"pid": 1, "at": 0}),
                                              encoding="utf-8")
        old = time.time() - (lite.LOCK_STALE_SEC + 60)
        os.utime(self.core.switch_lock_path, (old, old))
        with self.core.switch_lock(timeout=3.0) as got:
            self.assertTrue(got, "зависший лок должен сниматься по времени")


# ────────────────────────────────────────────────────────────── полный цикл

class TestRenew(CoreCase):

    def test_renew_without_failure_changes_nothing(self) -> None:
        res = self.core.renew()
        # ⚠️ «Лечить нечего» — это **успешный** проход, а не сбой: отказа по
        # очкам нет, аккаунт жив. Раньше здесь стояло `ok=False`, и окно
        # считало это ошибкой ⇒ индикатор горел «ошибка» при живом входе
        # (живой случай 07.12.2026, скриншот владельца).
        self.assertTrue(res["ok"], res.get("why"))
        self.assertEqual(res["action"], "лечить нечего")
        self.assertEqual(self.switch.installed, [], "без отказа вход трогать нельзя")

    def test_renew_on_failure_switches(self) -> None:
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-x", now - 5_000)
        self.switch.karman_payload = {
            "access_token": "acc-new", "refresh_token": "ref-new",
            "expires_at_ms": now + 8 * 3600 * 1000,
            "account": {"id": 77, "email": "new@example.invalid"},
        }
        res = self.core.renew(extend_first=False)
        self.assertTrue(res["ok"], res.get("why"))
        self.assertEqual(res["action"], "аккаунт заменён")
        self.assertEqual(self.switch.store_writes, 1, "вход должен быть записан один раз")
        rec = (self.switch.store.get("records") or {}).get(
            self.switch.store_key(self.profile)) or {}
        self.assertEqual(rec.get("accessToken"), "acc-new")


# ────────────────────────────────────────────── статус окна и фильтр журнала

class FakeServiceCore:
    """Подмена ядра для проверки индикатора: без сети, без PowerShell, без БД."""

    def __init__(self, state_dir: Path) -> None:
        self.state_dir = state_dir
        self.profile_dir = state_dir / "profile"
        self.facts = {"login_state": "жив", "app_status": "authenticated",
                      "may_act": True, "why": "можно", "email": "a@example.invalid"}
        self.result = {"ok": True, "action": "лечить нечего",
                       "why": "свежих отказов по очкам нет"}

    # --- развод ---
    def may_act(self) -> tuple[bool, str]:
        return (bool(self.facts.get("may_act")), str(self.facts.get("why") or "можно"))

    def service_facts(self) -> dict:
        return dict(self.facts)

    # --- проход ---
    def in_cooldown(self) -> tuple[bool, str]:
        return (False, "")

    def detect_exhaustion(self):
        return None

    def renew(self, force: bool = False) -> dict:
        return dict(self.result)

    def claim_ownership(self) -> tuple[bool, str]:
        return (True, "маркер поставлен")

    def clear_owner(self, reason: str = "off") -> dict:
        self.owner = {"owner": "full", "pid": 0, "note": reason}
        return dict(self.owner)

    def read_owner(self) -> dict:
        return dict(getattr(self, "owner", {}) or {})

    def read_state(self) -> dict:
        return {"email": "a@example.invalid", "state": "жив",
                "app_status": "authenticated", "profile": str(self.state_dir)}


class TestStatusAndJournal(unittest.TestCase):
    """Индикатор окна и фильтр журнала (заказ владельца 07.12.2026, 17:13)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        from minigen_lite_gui import LiteService  # noqa: PLC0415 — импорт внутри теста
        self.service_cls = LiteService
        self.core = FakeServiceCore(self.state_dir)
        self.service = LiteService(self.core)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # ── индикатор ──────────────────────────────────────────────────────────

    def test_healthy_service_is_green(self) -> None:
        self.service.start()
        self.service.run_once()
        state, text = self.service.status()
        self.assertEqual(state, "on", text)
        self.assertEqual(text, "работает")

    def test_disabled_service_is_grey(self) -> None:
        state, text = self.service.status()
        self.assertEqual(state, "off")
        self.assertEqual(text, "выключен")

    def test_failure_shows_reason_and_time(self) -> None:
        self.service.start()
        self.core.result = {"ok": False, "action": "лечение не удалось",
                            "why": "вендор не подтвердил вход"}
        self.service.run_once()
        state, text = self.service.status()
        self.assertEqual(state, "err", text)
        self.assertIn("вендор не подтвердил вход", text)
        self.assertIn("ошибка:", text)

    def test_success_clears_stuck_error(self) -> None:
        """«Залипшая» ошибка из прошлого не должна гореть вечно."""
        self.service.start()
        self.core.result = {"ok": False, "action": "лечение не удалось", "why": "сбой"}
        self.service.run_once()
        self.assertEqual(self.service.status()[0], "err")
        self.core.result = {"ok": True, "action": "лечить нечего",
                            "why": "свежих отказов по очкам нет"}
        self.service.run_once()
        state, text = self.service.status()
        self.assertEqual(state, "on", "успешный проход должен сбросить прежнюю ошибку")

    def test_nothing_to_heal_is_not_an_error(self) -> None:
        """Главный случай 07.12.2026: всё живо — а индикатор горел «ошибка»."""
        self.service.start()
        self.service.run_once()
        self.assertEqual(self.service.status()[0], "on")

    def test_dead_login_is_an_error(self) -> None:
        self.service.start()
        self.service.run_once()
        self.core.facts["login_state"] = "токен не отвечает"
        self.service.refresh_facts()
        state, text = self.service.status()
        self.assertEqual(state, "err", text)
        self.assertIn("вход не жив", text)

    def test_standing_down_is_not_an_error(self) -> None:
        """Уступка (ротацию ведёт другая версия) — не сбой."""
        self.service.start()
        self.service.run_once()
        self.core.facts["may_act"] = False
        self.core.facts["why"] = "ротацией главного десктопа владеет полная версия"
        self.service.refresh_facts()
        state, text = self.service.status()
        self.assertEqual(state, "wait", text)
        self.assertIn("ждёт", text)

    def test_service_daemon_owner_is_green(self) -> None:
        """Ротацию ведёт служба лайт-версии ⇒ обслуживание идёт ⇒ зелёный.

        ⚠️ Иначе окно врало бы «ждёт», хотя главный десктоп обслуживается.
        """
        self.service.start()
        self.service.run_once()
        self.core.facts.update({"owner": "lite", "owner_pid": 4242, "owner_alive": True})
        self.service.refresh_facts()
        state, text = self.service.status()
        self.assertEqual(state, "on", text)
        self.assertIn("служба лайт-версии", text)

    def test_window_alone_off_but_service_owns_is_green(self) -> None:
        """Окно само не ведёт обслуживание, но его ведёт служба ⇒ зелёный."""
        self.core.facts.update({"owner": "lite", "owner_pid": 4242, "owner_alive": True})
        self.service.refresh_facts()
        state, text = self.service.status()
        self.assertEqual(state, "on", text)
        self.assertIn("служба лайт-версии", text)

    def test_full_version_owner_is_yellow_wait(self) -> None:
        """Ротацию ведёт полная версия ⇒ жёлтый «ждёт», а не красная ошибка."""
        self.service.start()
        self.service.run_once()
        self.core.facts.update({"owner": "full", "owner_pid": 4242, "owner_alive": True})
        self.service.refresh_facts()
        state, text = self.service.status()
        self.assertEqual(state, "wait", text)
        self.assertIn("полная версия", text)

    def test_dead_owner_marker_with_window_on_is_green(self) -> None:
        """Маркер у мёртвого процесса, но окно само ведёт обслуживание ⇒ работает."""
        self.service.start()
        self.service.run_once()
        self.core.facts.update({"owner": "lite", "owner_pid": 999999, "owner_alive": False})
        self.service.refresh_facts()
        state, text = self.service.status()
        self.assertEqual(state, "on", text)

    def test_dead_owner_marker_says_nobody(self) -> None:
        """Окно выключено, а в маркере мёртвый владелец ⇒ «не владеет никто»."""
        self.core.facts.update({"owner": "lite", "owner_pid": 999999, "owner_alive": False})
        self.service.refresh_facts()
        state, text = self.service.status()
        self.assertEqual(state, "wait", text)
        self.assertIn("не владеет никто", text)

    def test_stop_off_writes_truth_in_marker(self) -> None:
        """«Выключить обслуживание» ⇒ маркер отдан полной версии (или никому)."""
        self.service.start()
        self.service.stop(reason="off")
        owner = self.core.read_owner()
        self.assertEqual(owner.get("owner"), "full")
        self.assertEqual(int(owner.get("pid") or 0), 0)

    # ── фильтр журнала ─────────────────────────────────────────────────────

    def test_filter_keeps_only_critical(self) -> None:
        f = lite.JournalFilter()
        self.assertEqual(f.classify("итог: лечить нечего — свежих отказов по очкам нет"),
                         "routine")
        self.assertEqual(f.classify("кулдаун: кулдаун: последняя смена 17:09:02 назад"),
                         "routine")
        self.assertEqual(f.classify("итог: аккаунт заменён — новый аккаунт 199@…"),
                         "critical")
        self.assertEqual(f.classify("отказ по очкам: вендорский отказ 50110"), "critical")
        self.assertEqual(f.classify("ОШИБКА обслуживания: TimeoutError: таймаут"),
                         "critical")
        self.assertEqual(f.classify("лечение не удалось: вендор не подтвердил вход"),
                         "critical")
        self.assertEqual(f.classify("применение входа: записано в .minimax | панель: ок"),
                         "critical")
        self.assertEqual(f.classify("служба лайт-версии запущена (pid 1234, интервал 60 с)"),
                         "critical")
        self.assertEqual(f.classify("забрала ротацию главного десктопа (pid 1234)"),
                         "critical")

    def test_repeated_guard_line_is_shown_once(self) -> None:
        f = lite.JournalFilter()
        line = "уступка: главный десктоп уже обслуживает лайт-версия (pid 1)"
        self.assertEqual(f.classify(line), "critical")
        self.assertEqual(f.classify(line), "routine", "повтор — шум, а не событие")

    def test_journal_files_split(self) -> None:
        """Промежуточное остаётся в файле; в панель попадает только важное."""
        f = lite.JournalFilter()
        lite.append_journal("итог: лечить нечего — свежих отказов по очкам нет",
                            self.state_dir, f)
        lite.append_journal("отказ по очкам: вендорский отказ 50110 (insufficient balance)",
                            self.state_dir, f)
        lite.append_journal("кулдаун: последняя смена 17:09:02 назад", self.state_dir, f)
        main_log = (self.state_dir / lite.LITE_LOG_FILE).read_text(encoding="utf-8")
        crit_log = (self.state_dir / lite.LITE_CRITICAL_LOG_FILE).read_text(encoding="utf-8")
        self.assertIn("лечить нечего", main_log, "основной журнал не урезаем")
        self.assertIn("кулдаун", main_log)
        self.assertNotIn("лечить нечего", crit_log, "промежуточное в панели не видно")
        self.assertNotIn("кулдаун", crit_log)
        self.assertIn("отказ по очкам", crit_log)
        shown = lite.read_critical_journal(self.state_dir, 30)
        self.assertEqual(len(shown), 1)
        self.assertIn("отказ по очкам", shown[0])


# ────────────────────────────────────── живой детектор отказа (чего не видно по базе)

class TestLiveDetection(CoreCase):

    def add_failed_turn(self, session: str, at_ms: int) -> None:
        con = sqlite3.connect(str(self.db))
        con.execute("insert into local_runtime_turn_ingress (turn_id, session_id, "
                    "status, accepted_at_ms, completed_at_ms) values (?,?,?,?,?)",
                    ("turn-" + session, session, "failed", at_ms, at_ms + 1000))
        con.commit()
        con.close()

    def test_live_probe_sees_exhausted_quota(self) -> None:
        """Отказов в базе нет (сессия жива) — но вендор говорит «очки кончились»."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failed_turn("sess-live", now - 30_000)
        self.core.probe_current = lambda: ("exhausted", "вендор отказал по лимиту (HTTP 402)")
        hit = self.core.detect_exhaustion()
        self.assertIsNotNone(hit, "живой отказ по очкам должен быть виден")
        self.assertIn("отказал по очкам", hit["why"])

    def test_live_probe_ok_means_no_refusal(self) -> None:
        """Вендор отвечает — значит, квота есть, даже если ходы падали."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failed_turn("sess-live", now - 30_000)
        self.core.probe_current = lambda: ("ok", "вендор ответил 200")
        self.assertIsNone(self.core.detect_exhaustion())

    def test_network_failure_is_not_a_refusal(self) -> None:
        """`unknown` (сеть/429) — это не «кончились очки»: ложный отказ жжёт пул."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failed_turn("sess-live", now - 30_000)
        self.core.probe_current = lambda: ("unknown", "проба не прошла: таймаут")
        self.assertIsNone(self.core.detect_exhaustion())

    def test_no_failed_turns_means_no_probe(self) -> None:
        """Пробу не зовём без признака (экономим запросы к вендору)."""
        called = []

        def probe() -> tuple[str, str]:
            called.append(1)
            return ("exhausted", "вендор отказал по лимиту (HTTP 402)")

        self.core.probe_current = probe
        self.assertIsNone(self.core.detect_exhaustion())
        self.assertEqual(called, [], "без недавних падений проба не нужна")


# ────────────────────────────────────── что служба делает с маркером (развод)

class FakeMarkerCore:
    """Подмена ядра для `marker_action`: только маркер, без сети и без БД."""

    def __init__(self, owner: dict) -> None:
        self.owner = owner

    def read_owner(self) -> dict:
        return dict(self.owner)


class TestMarkerAction(unittest.TestCase):
    """Решения службы по маркеру (живой случай 07.12.2026, 17:31:52).

    ⚠️ Главное правило: маркер отдаём только **живому** владельцу; служба
    забирает ротацию, если владелец умер, и уступает живой лайт-версии,
    если её не звали перехватывать (`--take`).
    """

    def test_no_marker_means_wait(self) -> None:
        import minigen_lite_daemon as daemon  # noqa: PLC0415 — импорт внутри теста
        self.assertEqual(daemon.marker_action(FakeMarkerCore({}), take=False), "wait")

    def test_full_marker_means_exit(self) -> None:
        import minigen_lite_daemon as daemon  # noqa: PLC0415
        core = FakeMarkerCore({"owner": "full", "pid": 0})
        self.assertEqual(daemon.marker_action(core, take=False), "exit")

    def test_full_marker_with_take_means_take(self) -> None:
        """Кнопка в панели ⇒ служба забирает ротацию, даже если маркер у «full»."""
        import minigen_lite_daemon as daemon  # noqa: PLC0415
        core = FakeMarkerCore({"owner": "full", "pid": 0})
        self.assertEqual(daemon.marker_action(core, take=True), "take")

    def test_live_lite_holder_blocks_without_take(self) -> None:
        """Маркер держит живое окно ⇒ уступаем, но не уходим."""
        import minigen_lite_daemon as daemon  # noqa: PLC0415
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            core = FakeMarkerCore({"owner": "lite", "pid": holder.pid})
            self.assertEqual(daemon.marker_action(core, take=False), "yield")
            self.assertEqual(daemon.marker_action(core, take=True), "take")
        finally:
            holder.terminate()
            holder.wait(timeout=10)

    def test_dead_lite_holder_means_take(self) -> None:
        """Владелец умер ⇒ ротацию забираем (иначе не владеет никто)."""
        import minigen_lite_daemon as daemon  # noqa: PLC0415
        core = FakeMarkerCore({"owner": "lite", "pid": 999999})
        self.assertEqual(daemon.marker_action(core, take=False), "take")

    def test_own_marker_means_take(self) -> None:
        import minigen_lite_daemon as daemon  # noqa: PLC0415
        core = FakeMarkerCore({"owner": "lite", "pid": os.getpid()})
        self.assertEqual(daemon.marker_action(core, take=False), "take")


class TestWatchdog(unittest.TestCase):
    """Сторож окна: служба лайт-версии должна жить всегда (живой случай
    08.12.2026, 01:50: службу убили, окно вело обслуживание само ⇒ по старому
    правилу служба не вернулась).

    ⚠️ Живой случай 07.12.2026, 17:51 и 17:56: службу убивали снаружи, и
    ротацией не владел никто.
    """

    def setUp(self) -> None:
        from minigen_lite_gui import need_service  # noqa: PLC0415
        self.need_service = need_service

    def test_service_is_raised_when_it_is_missing(self) -> None:
        """Службы нет ⇒ поднимаем, даже если окно ведёт обслуживание само."""
        self.assertTrue(self.need_service({"owner": "lite", "owner_alive": False},
                                          False, daemon_alive=False))
        self.assertTrue(self.need_service({"owner": "lite", "owner_alive": True},
                                          True, daemon_alive=False))

    def test_live_service_needs_nothing(self) -> None:
        self.assertFalse(self.need_service({"owner": "lite", "owner_alive": True},
                                           False, daemon_alive=True))

    def test_full_marker_is_respected(self) -> None:
        """Владелец выключил обслуживание (маркер «full») ⇒ не вмешиваемся."""
        self.assertFalse(self.need_service({"owner": "full", "owner_alive": False},
                                            False, daemon_alive=False))

    def test_no_marker_means_no_service(self) -> None:
        self.assertFalse(self.need_service({}, False, daemon_alive=False))


# ────────────────────────────────────── второй экземпляр (лок экземпляра)

class TestInstanceLock(CoreCase):
    """Лок экземпляра: второй процесс (служба/окно/автозапуск) не поднимается.

    ⚠️ Заказ владельца 08.12.2026: «второй экземпляр не поднимается, если
    служба уже жива». Развод по маркеру запрещает второму *трогать вход*, но
    процесс всё равно поднялся бы ⇒ нужен настоящий лок.
    """

    def test_first_takes_lock(self) -> None:
        got, why = self.core.acquire_instance_lock("daemon")
        self.assertTrue(got, why)
        self.assertTrue(self.core.instance_lock_path("daemon").exists())

    def test_second_is_refused_while_owner_alive(self) -> None:
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            path = self.core.instance_lock_path("daemon")
            path.write_text(json.dumps({"pid": holder.pid, "at": time.time()}),
                            encoding="utf-8")
            got, why = self.core.acquire_instance_lock("daemon")
            self.assertFalse(got, "второй экземпляр не должен подниматься")
            self.assertIn(str(holder.pid), why)
        finally:
            holder.terminate()
            holder.wait(timeout=10)

    def test_dead_owner_lock_is_taken_over(self) -> None:
        """Служба умерла без отписки ⇒ её лок забираем, иначе не подняться."""
        path = self.core.instance_lock_path("daemon")
        path.write_text(json.dumps({"pid": 999999, "at": time.time()}), encoding="utf-8")
        got, why = self.core.acquire_instance_lock("daemon")
        self.assertTrue(got, "мёртвый владелец ⇒ лок забирается: " + why)

    def test_release_removes_lock(self) -> None:
        self.core.acquire_instance_lock("daemon")
        self.core.release_instance_lock("daemon")
        self.assertFalse(self.core.instance_lock_path("daemon").exists())


# ───────────────────────────────────── подъём десктопа MiniMax Code

class TestDesktopSupervision(CoreCase):
    """Десктоп по умолчанию: поднимаем, если он упал; не воскрешаем закрытый.

    ⚠️ Заказ владельца 08.12.2026: «запускать мини-макс, если он не запущен»,
    но «не поднимать десктоп, который владелец закрыл намеренно». Различаем
    по **метке сессии** приложения: она удаляется при штатном выходе ⇒ метки
    нет ⇒ закрыл владелец ⇒ не поднимаем.
    """

    def setUp(self) -> None:
        super().setUp()
        self.started: list[int] = []
        # ⚠️ Правило владельца (18.12.2026) по умолчанию **выключает** подъём
        # десктопа (лайт только подменяет аккаунт). Здесь проверяется сама
        # логика подъёма, а не право на него ⇒ включаем флаг на время приёмки
        # и возвращаем как было (`addCleanup`, чтобы не перекрыть `tearDown`
        # базового класса).
        self._policy_before = dict(policy.ALLOWED)
        policy.ALLOWED["raise_desktop"] = True
        self.addCleanup(self._restore_policy)

    def _restore_policy(self) -> None:
        policy.ALLOWED.clear()
        policy.ALLOWED.update(self._policy_before)

    def _fake_core(self, alive: bool, marker: bool) -> "lite.LiteCore":
        """Ядро с подменёнными проверками десктопа (без PowerShell)."""
        core = self.core
        core.desktop_pids = lambda: ([4242] if alive else [])
        core.desktop_unclean_exit = lambda: marker
        core.desktop_running = lambda: alive
        core.start_desktop = lambda: (self.started.append(1), (True, "поднят"))[1]
        return core

    def test_running_desktop_is_not_touched(self) -> None:
        core = self._fake_core(alive=True, marker=True)
        ok, why = core.ensure_desktop()
        self.assertFalse(ok, "живой десктоп не трогаем")
        self.assertIn("уже работает", why)
        self.assertEqual(self.started, [])

    def test_cleanly_closed_desktop_is_not_resurrected(self) -> None:
        """Владелец закрыл сам (метки нет) ⇒ не воскрешаем."""
        core = self._fake_core(alive=False, marker=False)
        ok, why = core.ensure_desktop()
        self.assertFalse(ok)
        self.assertIn("закрыт штатно", why)
        self.assertEqual(self.started, [], "закрытый владельцем десктоп не поднимаем")

    def test_crashed_desktop_is_raised(self) -> None:
        """Десктоп упал (метка на месте) ⇒ поднимаем."""
        core = self._fake_core(alive=False, marker=True)
        ok, why = core.ensure_desktop()
        self.assertTrue(ok, why)
        self.assertEqual(len(self.started), 1)

    def test_raise_happens_only_once(self) -> None:
        """Без паузы вышел бы цикл «упал → подняли → упал → подняли»."""
        core = self._fake_core(alive=False, marker=True)
        core.ensure_desktop()
        ok, why = core.ensure_desktop()
        self.assertFalse(ok, "второй подъём подряд — нельзя")
        self.assertIn("пауза", why)
        self.assertEqual(len(self.started), 1)

    def test_force_raises_even_after_clean_close(self) -> None:
        """Автозапуск Windows: поднимаем десктоп, даже если он был закрыт штатно.

        ⚠️ Это прямой заказ владельца: «запускал мини-макс, если он не запущен».
        """
        core = self._fake_core(alive=False, marker=False)
        ok, why = core.ensure_desktop(force=True)
        self.assertTrue(ok, why)
        self.assertEqual(len(self.started), 1)

    def test_desktop_state_reads_marker(self) -> None:
        core = self._fake_core(alive=False, marker=True)
        state = core.desktop_state()
        self.assertFalse(state["alive"])
        self.assertTrue(state["marker"])
        self.assertFalse(state["closed_cleanly"])


# ────────────────────────────────────────────── автозапуск (точка входа)

class TestAutostart(unittest.TestCase):
    """Автозапуск: второй экземпляр не поднимается; служба и окно — по одному."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.state_dir = root / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.core = lite.LiteCore(profile_dir=root / "profile",
                                  state_dir=self.state_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_autostart_refuses_second_instance(self) -> None:
        import minigen_lite_autostart as auto  # noqa: PLC0415
        holder = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            path = self.core.instance_lock_path(auto.INSTANCE_LOCK_NAME)
            path.write_text(json.dumps({"pid": holder.pid, "at": time.time()}),
                            encoding="utf-8")
            rc = auto.main(["--state-dir", str(self.state_dir)])
            self.assertEqual(rc, 0, "второй автозапуск — тихо выходит")
        finally:
            holder.terminate()
            holder.wait(timeout=10)

    def test_autostart_starts_service_and_window_once(self) -> None:
        """Служба и окно поднимаются, но второй автозапуск их не дублирует."""
        import minigen_lite_autostart as auto  # noqa: PLC0415
        started: list[str] = []
        auto.spawn_pythonw = lambda script, args: (started.append(script), 1111)[1]
        # Подменяем проверки «живых процессов»: первый запуск — пусто.
        alive = {"daemon": False, "gui": False}
        self.core.lite_daemon_pids = lambda: ([2222] if alive["daemon"] else [])
        self.core.lite_gui_pids = lambda: ([3333] if alive["gui"] else [])
        self.core.ensure_desktop = lambda force=False: (True, "поднят")
        # Автозапуск создаёт своё ядро — подменяем на наше (с подменёнными
        # проверками).
        auto.LiteCore = lambda **kwargs: self.core

        auto.main(["--state-dir", str(self.state_dir)])
        self.assertIn("minigen_lite_daemon.py", started)
        self.assertIn("minigen_lite_gui.py", started)

        # Второй запуск: служба и окно уже живы ⇒ ничего не поднимаем.
        alive["daemon"] = True
        alive["gui"] = True
        started.clear()
        auto.main(["--state-dir", str(self.state_dir)])
        self.assertEqual(started, [], "второй автозапуск не должен ничего поднимать")


# ────────────────────────────────────────────── кулдаун не мешает живому отказу

class TestCooldownDoesNotBlockLiveRefusal(unittest.TestCase):
    """Кулдаун не должен мешать реакции на **живой** отказ по очкам.

    ⚠️ Живой случай 08.12.2026: смена 00:49 держала кулдаун до 01:19, а в
    01:06 пришёл живой отказ 50110 ⇒ аккаунт сменился **вопреки** кулдауну
    (строки журнала 01:06:37 → 01:06:45). Кулдаун защищает только от
    повторного лечения **без причины**.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_live_refusal_wins_over_cooldown(self) -> None:
        import minigen_lite_daemon as daemon  # noqa: PLC0415

        core = lite.LiteCore(profile_dir=Path(self.tmp.name) / "profile",
                             state_dir=self.state_dir)
        # ⚠️ Развод **не трогаем**: тест — про кулдаун, а развод зависит от живой
        # машины (демон полной версии может быть запущен) ⇒ без подмены тест
        # зависел бы от того, что происходит на машине в момент прогона.
        core.may_act = lambda: (True, "можно")
        # Кулдаун активен (смена была только что).
        core.load_state = lambda: {"last_switch_ms": int(time.time() * 1000)}
        core.in_cooldown = lambda: (True, "кулдаун: последняя смена только что")
        # Живой отказ по очкам есть.
        core.detect_exhaustion = lambda: {"at_ms": int(time.time() * 1000),
                                          "why": "вендорский отказ 50110", "session": "s"}
        renewed: list[bool] = []
        core.renew = lambda force=False: renewed.append(True) or {"ok": True,
                                                                   "action": "аккаунт заменён",
                                                                   "why": "живой отказ"}
        daemon.serve_once(core)
        self.assertEqual(renewed, [True],
                         "живой отказ по очкам ⇒ лечение идёт, несмотря на кулдаун")

    def test_cooldown_without_reason_stops_renewal(self) -> None:
        """Без отказа по очкам кулдаун действительно мешает (защита от молотьбы)."""
        import minigen_lite_daemon as daemon  # noqa: PLC0415

        core = lite.LiteCore(profile_dir=Path(self.tmp.name) / "profile",
                             state_dir=self.state_dir)
        # Развод подменяем — тест про кулдаун, а не про состояние машины.
        core.may_act = lambda: (True, "можно")
        core.in_cooldown = lambda: (True, "кулдаун: последняя смена только что")
        core.detect_exhaustion = lambda: None
        renewed: list[bool] = []
        core.renew = lambda force=False: renewed.append(True) or {"ok": True,
                                                                   "action": "лечить нечего",
                                                                   "why": ""}
        daemon.serve_once(core)
        self.assertEqual(renewed, [], "кулдаун без отказа ⇒ лечение не запускаем")


# ────────────────────────────────────── живой путь не падает (регресс)

class TestLivePathDoesNotRaise(unittest.TestCase):
    """Путь, который работает на боевой машине, обязан **не падать**.

    ⚠️ Живой случай 08.12.2026, 14:54: в ядро добавили `BIN_DIR` (путь не
    зашит, D-038), но константу **не объявили** ⇒ `NameError` в
    `full_version_honours_marker()` ⇒ `may_act()` падал ⇒ **каждый проход
    службы** кончался ошибкой, а ротация аккаунта встала. Модульные тесты это
    пропускали: развод в них подменён (тест про кулдаун, а не про машину).

    ⇒ Тест ниже зовёт **настоящий** путь развода (файлы и маркер — настоящие,
    сети нет) и требует, чтобы он не бросил исключения.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.core = lite.LiteCore(profile_dir=Path(self.tmp.name) / "profile",
                                  state_dir=self.state_dir)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_may_act_does_not_raise(self) -> None:
        may, why = self.core.may_act()
        self.assertIsInstance(may, bool)
        self.assertIsInstance(why, str)

    def test_full_version_honours_marker_does_not_raise(self) -> None:
        self.assertIsInstance(self.core.full_version_honours_marker(), bool)

    def test_desktop_state_does_not_raise(self) -> None:
        state = self.core.desktop_state()
        self.assertIn("alive", state)
        self.assertIn("closed_cleanly", state)


class TestAccountDiscipline(CoreCase):
    """Дисциплина аккаунтов (заказ владельца 11.12.2026).

    Три правила, которые проверяются здесь:

    1. **Сбой вендора — не вердикт о токене.** Панель `signin/status` отдала
       HTTP 500, клиент на это выбрасывал кандидата и брал следующего: 195
       аккаунтов пула сгорели за два дня, не отработав ни разу (Карман уже
       считал их занятыми). Теперь сбой ⇒ **тот же** кандидат пробуем ещё раз,
       а если вендор не ожил — **подбор прерывается**, пул не трогаем.
    2. **Менять аккаунт — только когда текущий исчерпан (`credit/details`) или
       нерабочий.** Отказ по очкам сам по себе не повод: у аккаунта могут быть
       очки (живой случай: 4543 очка и отвечающая модель).
    3. **Занятость не растёт:** взяли аккаунт — записали; отпустили — записали
       правду (реестр занятости + общий журнал).
    """

    def setUp(self) -> None:
        super().setUp()
        # Паузы в тестах не нужны — ждать нечего.
        self._pause = lite.VENDOR_RETRY_PAUSE_SEC
        lite.VENDOR_RETRY_PAUSE_SEC = 0.0

    def tearDown(self) -> None:
        lite.VENDOR_RETRY_PAUSE_SEC = self._pause
        super().tearDown()

    def _payload(self, acc: str = "acc-1", kid: int = 91) -> dict:
        return {
            "access_token": acc, "refresh_token": "ref-" + acc,
            "expires_at_ms": int(time.time() * 1000) + 8 * 3600 * 1000,
            "account": {"id": kid, "email": "u@example.invalid"},
            "tier": "points_1000",
        }

    # ── 1. сбой вендора не сжигает пул ──────────────────────────────────────
    def test_vendor_outage_does_not_take_more_accounts(self) -> None:
        """Панель вендора отдаёт 500 ⇒ следующий аккаунт НЕ берём."""
        self.switch.karman_payload = self._payload()
        self.switch.panel_statuses = [500] * (lite.VENDOR_RETRY_TRIES + 2)
        ok, why, _acc = self.core.acquire()
        self.assertFalse(ok, "сбой вендора — это не повод брать другой аккаунт")
        self.assertIn("пул не трогаю", why)
        self.assertEqual(self.switch.karman_calls, 1,
                         "из пула взят ровно ОДИН аккаунт, а не MAX_PULL_TRIES")

    def test_vendor_rejects_token_means_next_account(self) -> None:
        """Вендор отверг токен (401) ⇒ кандидат негоден, берём следующего."""
        self.switch.karman_payload = self._payload()
        # Первый кандидат — 401, второй — норма.
        self.switch.panel_statuses = [401, 200]
        ok, why, account = self.core.acquire()
        self.assertTrue(ok, why)
        self.assertEqual(self.switch.karman_calls, 2,
                         "отвергнутый кандидат ⇒ один следующий")

    # ── 2. смена только по факту ───────────────────────────────────────────
    def test_account_with_points_is_not_switched(self) -> None:
        """Отказ по очкам, но очки есть ⇒ аккаунт оставляем, пул не трогаем."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-x", now - 5_000)
        self.core.current_account_verdict = lambda *a, **k: ("alive", "остаток очков 4543.29")
        res = self.core.renew(extend_first=False)
        self.assertTrue(res["ok"], res.get("why"))
        self.assertEqual(res["action"], "аккаунт оставлен")
        self.assertEqual(self.switch.installed, [],
                         "живой аккаунт с очками менять нельзя")
        self.assertEqual(self.switch.karman_calls, 0,
                         "пул Кармана не трогаем")

    def test_unknown_verdict_does_not_switch(self) -> None:
        """Вендор не ответил ⇒ это НЕ «кончились очки» ⇒ не переключаемся."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-x", now - 5_000)
        self.core.current_account_verdict = lambda *a, **k: ("unknown", "вендор не ответил")
        res = self.core.renew(extend_first=False)
        self.assertTrue(res["ok"], res.get("why"))
        self.assertEqual(res["action"], "аккаунт оставлен")
        self.assertEqual(self.switch.karman_calls, 0,
                         "при неизвестном вердикте пул не трогаем")

    def test_exhausted_account_is_switched(self) -> None:
        """Аккаунт исчерпан (остаток 0) ⇒ меняем и берём следующий живой."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-x", now - 5_000)
        self.core.current_account_verdict = lambda *a, **k: ("exhausted", "остаток 0")
        self.switch.karman_payload = self._payload("acc-new", 77)
        res = self.core.renew(extend_first=False)
        self.assertTrue(res["ok"], res.get("why"))
        self.assertEqual(res["action"], "аккаунт заменён")
        self.assertEqual(self.switch.store_writes, 1, "вход нового аккаунта записан")
        rec = (self.switch.store.get("records") or {}).get(
            self.switch.store_key(self.profile)) or {}
        self.assertEqual(rec.get("accessToken"), "acc-new")

    # ── 3. реестр занятости ───────────────────────────────────────────────
    def test_lease_registry_records_take_and_release(self) -> None:
        """Взяли — записали; отпустили (исчерпан) — записали правду."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-x", now - 5_000)
        self.switch.meta = {"email": "old@example.invalid", "karman_account_id": 55,
                            "switched_at_ms": now - 60_000}
        self.core.current_account_verdict = lambda *a, **k: ("exhausted", "остаток 0")
        self.switch.karman_payload = self._payload("acc-new", 77)
        res = self.core.renew(extend_first=False)
        self.assertTrue(res["ok"], res.get("why"))
        leases = self.core.read_leases()
        self.assertIn("77", leases, "новый аккаунт должен быть в реестре")
        self.assertEqual(leases["77"]["status"], "в работе")
        self.assertIn("55", leases, "прежний аккаунт должен быть отпущен")
        self.assertEqual(leases["55"]["status"], "отпущен")
        self.assertIn("exhausted", leases["55"]["reason"])

    def test_release_is_written_to_main_journal(self) -> None:
        """Отпуск аккаунта виден в общем журнале (его читает панель)."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-x", now - 5_000)
        self.switch.meta = {"email": "old@example.invalid", "karman_account_id": 55,
                            "switched_at_ms": now - 60_000}
        self.core.current_account_verdict = lambda *a, **k: ("exhausted", "остаток 0")
        self.switch.karman_payload = self._payload("acc-new", 77)
        self.core.renew(extend_first=False)
        journal = (self.state_dir / lite.MAIN_JOURNAL_FILE)
        text = journal.read_text(encoding="utf-8") if journal.is_file() else ""
        self.assertIn("аккаунт освобождён", text)

    # ── 4. проверка входа при сбое панели ─────────────────────────────────
    def test_verify_falls_back_to_probe_when_panel_is_broken(self) -> None:
        """Панель вендора отдала 500, но модель отвечает ⇒ вход живой."""
        self.switch.store = {"records": {self.switch.store_key(self.profile): {
            "accessToken": "acc-1"}}}
        self.switch.panel_statuses = [500]
        self.core.probe_token = lambda token: ("ok", "вендор ответил 200")
        alive, why = self.core.verify()
        self.assertTrue(alive, why)


class TestSwapMechanism(CoreCase):
    """Механизм подмены пары (живой случай 14.12.2026, 17:19).

    Что проверяется:

    1. **Срок записи входа — в миллисекундах.** `token_expires_in` в карточке
       пула — СЕКУНДЫ (43200 = 12 ч). Раньше это число уезжало в `expiresAtMs`
       ⇒ запись рождалась просроченной с 1970 года ⇒ десктоп новый вход не
       брал и продолжал падать с 50110 по старому аккаунту.
    2. **Код вендора в панели ≠ «вход не подтверждён».** Панель отдаёт HTTP 200
       с `1406010471` («Daily check-in Credits are currently unavailable for
       this account») **каждому** рабочему аккаунту ⇒ вердикт даёт проба модели.
    3. **Отказ проверки ⇒ откат**: профиль возвращается к прежнему входу
       (раньше «не оставляю его» было только строкой в журнале).
    4. **«Десктоп стоит» — обоснование для смены**: упавшие ходы без единого
       завершённого ⇒ вердикт `stuck` ⇒ аккаунт меняем.
    """

    def _seed_store(self, access: str = "acc-old", expires_ms: int | None = None) -> dict:
        now = int(time.time() * 1000)
        rec = {
            "accessToken": access,
            "refreshToken": "ref-old",
            "expiresAtMs": expires_ms if expires_ms is not None else now + 3600_000,
            "generation": 7,
            "loginEpoch": "epoch-1",
        }
        self.switch.store = {"records": {self.switch.store_key(self.profile): rec}}
        return rec

    # ── 1. срок входа ──────────────────────────────────────────────────────
    def test_pair_expiry_is_milliseconds(self) -> None:
        """`token_expires_in` (секунды) ⇒ абсолютный срок в миллисекундах."""
        import minigen_lite_pool as pool
        now = int(time.time() * 1000)
        card = {"data": {"token_expires_in": 43200,
                         "tokens_obtained_at": time.strftime(
                             "%Y-%m-%dT%H:%M:%S+0300",
                             time.localtime(now / 1000))}}
        expiry = pool.pair_expiry_ms(card, now=now)
        self.assertGreater(expiry, now + 11 * 3600_000,
                           "срок пары должен быть в будущем и в миллисекундах")

    def test_apply_never_writes_expired_record(self) -> None:
        """`apply()` не кладёт в стор запись, просроченную с 1970 года."""
        self.core.probe_token = lambda token: ("ok", "вендор ответил 200")
        now = int(time.time() * 1000)
        account = {"access": "acc-new", "refresh": "ref-new",
                   "expires_ms": 43200,           # как приходило из карточки
                   "email": "u@example.invalid", "karman_id": 77}
        ok, why = self.core.apply(account)
        self.assertTrue(ok, why)
        rec = (self.switch.store.get("records") or {}).get(
            self.switch.store_key(self.profile)) or {}
        self.assertGreater(int(rec.get("expiresAtMs") or 0), now,
                           "запись входа обязана быть живой")

    # ── 2. код вендора в панели ───────────────────────────────────────────
    def test_panel_vendor_code_is_not_login_verdict(self) -> None:
        """Панель: 200 + 1406010471 ⇒ это не «вход не подтвердил»."""
        self._seed_store()
        self.core.vendor_panel = lambda token, action="status": (
            200, {"base_resp": {
                "status_code": 1406010471,
                "status_msg": "Daily check-in Credits are currently unavailable "
                              "for this account."}})
        self.core.probe_token = lambda token: ("ok", "вендор ответил 200")
        alive, why = self.core.verify()
        self.assertTrue(alive, why)
        self.assertNotIn("не подтвердил", why)

    def test_panel_rejects_token_still_fails(self) -> None:
        """Панель: 401 ⇒ вход мёртв (это вердикт)."""
        self._seed_store()
        self.core.vendor_panel = lambda token, action="status": (401, {})
        alive, why = self.core.verify()
        self.assertFalse(alive)
        self.assertIn("отверг", why)

    # ── 3. откат ──────────────────────────────────────────────────────────
    def test_failed_verify_rolls_back_store(self) -> None:
        """Новый вход не подтвердился ⇒ профиль возвращается к прежнему."""
        previous = self._seed_store()
        self.core.probe_token = lambda token: ("ok", "вендор ответил 200")
        self.core.vendor_panel = lambda token, action="status": (
            200, {"base_resp": {"status_code": 0}})
        ok, why = self.core.apply({"access": "acc-new", "refresh": "ref-new",
                                   "expires_ms": int(time.time() * 1000) + 3600_000,
                                   "email": "u@example.invalid", "karman_id": 77})
        self.assertTrue(ok, why)
        self.assertEqual((self.switch.store["records"][
            self.switch.store_key(self.profile)])["accessToken"], "acc-new")
        # Проверка вендором падает ⇒ откат.
        self.core.vendor_panel = lambda token, action="status": (401, {})
        alive, _why = self.core.verify()
        self.assertFalse(alive)
        self.core.rollback_store()
        self.assertEqual((self.switch.store["records"][
            self.switch.store_key(self.profile)])["accessToken"],
            previous["accessToken"], "профиль должен вернуться к прежнему входу")

    # ── 4. «десктоп стоит» ⇒ смена обоснована ─────────────────────────────
    def test_stuck_desktop_triggers_switch(self) -> None:
        """Вердикт `stuck` (ходов нет) ⇒ аккаунт меняем, а не оставляем."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-x", now - 5_000)
        self.core.current_account_verdict = lambda *a, **k: (
            "stuck", "после отказа завершённых ходов нет")
        self.switch.karman_payload = {
            "access_token": "acc-new", "refresh_token": "ref-acc-new",
            "expires_at_ms": now + 3600_000,
            "account": {"id": 77, "email": "u@example.invalid"},
            "tier": "points_1000",
        }
        res = self.core.renew(extend_first=False)
        self.assertTrue(res["ok"], res.get("why"))
        self.assertEqual(res["action"], "аккаунт заменён")

    def test_alive_with_progress_keeps_account(self) -> None:
        """Вердикт `alive` (есть прогресс) ⇒ аккаунт оставляем."""
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-x", now - 5_000)
        self.core.current_account_verdict = lambda *a, **k: (
            "alive", "после отказа завершилось ходов: 1")
        res = self.core.renew(extend_first=False)
        self.assertEqual(res["action"], "аккаунт оставлен")
        self.assertEqual(self.switch.store_writes, 0, "живой аккаунт не трогаем")

    # ── 5. вердикт по реальному прогрессу сессии ──────────────────────────
    def test_verdict_is_stuck_without_session_progress(self) -> None:
        """Проба отвечает 200, но ходов после отказа нет ⇒ `stuck`."""
        now = int(time.time() * 1000)
        self._seed_store()
        self.installed_at(now - 60_000)
        self.add_failure("sess-x", now - 5_000)
        self.core.probe_token = lambda token: ("ok", "вендор ответил 200")
        self.core.current_remaining = lambda token="": 6849.92
        verdict, why = self.core.current_account_verdict(since_ms=now - 10_000)
        self.assertEqual(verdict, "stuck", why)


class TestLocalPool(CoreCase):
    """Локальный пул аккаунтов — **источник подачи в КАРМАН**, а не источник
    аккаунтов для lite (решение владельца 17.12.2026).

    КАРМАН — единый пул MiniMax; локальный пул сам в него пополняется
    (`minimax_karman_feed.py`), а забирает из Кармана — lite. Правила отбора
    карточек проверяются ниже (сам модуль пула и резервный метод
    `acquire_local`), а **клиент** (`acquire()`) берёт аккаунты **из КАРМАНА** —
    даже когда локальный пул на машине есть.
    """

    def setUp(self) -> None:
        super().setUp()
        self.tmp_pool = tempfile.TemporaryDirectory()
        self.pool_dir = Path(self.tmp_pool.name)
        self._old_env = os.environ.get("MINIMAX_LOCAL_POOL")
        os.environ["MINIMAX_LOCAL_POOL"] = str(self.pool_dir)
        import minigen_lite_pool as pool
        self.pool = pool
        # Проверка живости пары — по `credit/details` (сеть); на стенде её
        # подменяем, чтобы тесты не ходили к вендору.
        #
        # ⚠️ Подменяем **оба** вызова: `token_state` — новая честная проба
        # (с остатком; её зовёт клиент при отборе кандидата), `token_alive` —
        # старый совместимый вид (остальному коду).
        self._old_token_alive = pool.token_alive
        self._old_token_state = pool.token_state
        pool.token_alive = lambda access: (True, "стенд: credit/details 200")
        pool.token_state = lambda access: {"state": "alive",
                                            "why": "стенд: credit/details 200",
                                            "remaining": 100.0, "status": 200}
        self._old_reauth = pool.reauth
        pool.reauth = lambda card: (False, "стенд: переавторизация не нужна")

    def tearDown(self) -> None:
        self.pool.token_alive = self._old_token_alive
        self.pool.token_state = self._old_token_state
        self.pool.reauth = self._old_reauth
        if self._old_env is None:
            os.environ.pop("MINIMAX_LOCAL_POOL", None)
        else:
            os.environ["MINIMAX_LOCAL_POOL"] = self._old_env
        self.tmp_pool.cleanup()
        super().tearDown()

    def _card(self, name: str, **fields) -> dict:
        data = {
            "account_id": "%s@example.invalid" % name,
            "email": "%s@example.invalid" % name,
            "access_token": "acc-%s" % name,
            "refresh_token": "ref-%s" % name,
            "status": "active",
            "credits_remaining": "100,0",
            "busy": False,
            "busy_until": "",
            "busy_by": "",
            "created_at": "2026-12-14T10:00:00+0300",
        }
        data.update(fields)
        (self.pool_dir / ("%s.json" % name)).write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return data

    # ── отбор ───────────────────────────────────────────────────────────────
    def test_active_account_with_credits_is_selected(self) -> None:
        self._card("0102")
        card, why = self.pool.pick_account()
        self.assertIsNotNone(card, why)
        self.assertEqual(self.pool.card_id(card), "0102@example.invalid")

    def test_dead_account_is_not_selected(self) -> None:
        """`status = dead` ⇒ не выдаём (токен не принимают вовсе)."""
        self._card("0102", status="dead")
        card, why = self.pool.pick_account()
        self.assertIsNone(card)
        self.assertIn("dead", why)

    def test_zero_credits_do_not_disqualify(self) -> None:
        """⚠️ Очки НЕ считаем: нулевой счётчик у рабочего аккаунта — не приговор.

        Правило владельца (14.12.2026): пригодность определяется **фактом
        работы**, а не счётчиком.
        """
        self._card("0102", credits_remaining="0,0")
        card, why = self.pool.pick_account()
        self.assertIsNotNone(card, why)

    def test_exhausted_status_is_still_offered(self) -> None:
        """`status = exhausted` выдаём: счётчик врёт, вендор скажет правду."""
        self._card("0102", status="exhausted", credits_remaining="0,0")
        card, why = self.pool.pick_account()
        self.assertIsNotNone(card, why)

    def test_account_used_today_is_not_selected(self) -> None:
        """Сегодняшний аккаунт повторно сегодня не выдаём."""
        self._card("0102", used_on=[self.pool.today_str()])
        card, why = self.pool.pick_account()
        self.assertIsNone(card)
        self.assertIn("сегодня", why)

    def test_unknown_credits_are_allowed(self) -> None:
        """Остаток неизвестен ⇒ не мешает выдаче (правило владельца: «если известен»)."""
        self._card("0102", credits_remaining="")
        card, why = self.pool.pick_account()
        self.assertIsNotNone(card, why)

    def test_busy_account_is_skipped(self) -> None:
        future = self.pool.iso_at(self.pool.now_ms() + 30 * 60_000)
        self._card("0102", busy=True, busy_until=future, busy_by="minigen-lite")
        card, why = self.pool.pick_account()
        self.assertIsNone(card)
        self.assertIn("занят", why)

    def test_expired_busy_mark_frees_account(self) -> None:
        """Метка занятости истекла (клиент умер) ⇒ аккаунт снова доступен."""
        past = self.pool.iso_at(self.pool.now_ms() - 60_000)
        self._card("0102", busy=True, busy_until=past, busy_by="minigen-lite")
        card, why = self.pool.pick_account()
        self.assertIsNotNone(card, why)

    def test_empty_pool_is_reported(self) -> None:
        card, why = self.pool.pick_account()
        self.assertIsNone(card)
        self.assertIn("пуст", why)

    # ── занятость: помечаем и снимаем ──────────────────────────────────────
    def test_busy_mark_is_written_and_cleared(self) -> None:
        self._card("0102")
        card, _why = self.pool.pick_account()
        self.assertTrue(self.pool.mark_busy(card))
        data = json.loads((self.pool_dir / "0102.json").read_text(encoding="utf-8"))
        self.assertTrue(data["busy"])
        self.assertEqual(data["busy_by"], "minigen-lite")
        self.assertTrue(data["busy_until"])
        # Снятие занятости — счётчик занятых не должен расти.
        self.assertTrue(self.pool.release_busy(card, reason="исчерпан", remaining=0.0))
        data = json.loads((self.pool_dir / "0102.json").read_text(encoding="utf-8"))
        self.assertFalse(data["busy"])
        self.assertEqual(data["busy_until"], "")
        self.assertEqual(data["busy_by"], "")
        self.assertEqual(data["credits_remaining"], "0,0")
        self.assertEqual(data["status"], "active",
                         "по нулевому счётчику статус не меняем — решение вендора")

    def test_index_is_updated_without_clobbering_foreign_fields(self) -> None:
        self._card("0102")
        (self.pool_dir / "pool.json").write_text(json.dumps({
            "summary": {"total": 1, "active": 1},
            "accounts": [{"account_id": "0102@example.invalid", "email": "0102@example.invalid",
                          "status": "active", "credits_remaining": "100,0",
                          "busy": False, "busy_until": "", "busy_by": "",
                          "file": "0102.json", "note": "поле нитки-владельца"}],
            "owner_note": "не трогать",
        }, ensure_ascii=False), encoding="utf-8")
        card, _why = self.pool.pick_account()
        self.pool.mark_busy(card)
        index = json.loads((self.pool_dir / "pool.json").read_text(encoding="utf-8"))
        self.assertEqual(index.get("owner_note"), "не трогать",
                         "чужие поля индекса трогать нельзя")
        self.assertTrue(index["accounts"][0]["busy"])
        self.assertEqual(index["summary"]["busy"], 1)
        self.assertEqual(index["summary"]["total"], 1)

    # ── клиент: КАРМАН — единственный источник аккаунтов ──────────────────
    def test_client_takes_account_from_karman_not_local_pool(self) -> None:
        """⚠️ Живой локальный пул ⇒ клиент всё равно идёт в КАРМАН.

        Решение владельца 17.12.2026: КАРМАН — единый пул MiniMax, а локальный
        пул — источник **подачи** в Карман. Клиент локальный пул не берёт.
        """
        self._card("0102")
        self.switch.karman_payload = {
            "access_token": "acc-karman",
            "refresh_token": "ref-karman",
            "expires_at_ms": int(time.time() * 1000) + 8 * 3600 * 1000,
            "account": {"id": 91, "email": "user@example.invalid"},
        }
        self.core.probe_token = lambda token: ("ok", "вендор ответил 200")
        ok, why, account = self.core.acquire()
        self.assertTrue(ok, why)
        self.assertEqual(account["access"], "acc-karman",
                         "аккаунт берём из Кармана, а не из локального пула")
        self.assertGreaterEqual(self.switch.karman_calls, 1,
                                "клиент обязан спросить Карман")
        self.assertFalse(account.get("local_pool"),
                         "локальный пул источником аккаунтов быть не может")
        card = json.loads((self.pool_dir / "0102.json").read_text(encoding="utf-8"))
        self.assertFalse(card.get("busy"),
                         "карточка локального пула lite не занимает")
        self.assertNotIn(self.pool.today_str(), card.get("used_on") or [],
                         "карточка локального пула сегодня не выдаётся")

    # ── кандидат: пустая карточка в стор не ставится (15.12.2026) ──────────
    def test_empty_candidate_is_not_installed_and_next_is_taken(self) -> None:
        """⚠️ Остаток 0 ⇒ кандидат в стор **не** устанавливается.

        Решение владельца 15.12.2026: карточка с остатком 0 / 402 / 1008
        помечается `exhausted`, и берётся **следующая**.
        """
        # Порядок отбора — по убыванию остатка ⇒ первой идёт «пустая».
        self._card("0001", credits_remaining="900,0")
        self._card("0002", credits_remaining="100,0")
        states = {
            "acc-0001": {"state": "empty", "why": "credit/details: 200, остаток 0",
                         "remaining": 0.0, "status": 200},
            "acc-0002": {"state": "alive", "why": "credit/details: 200, остаток 100.00",
                         "remaining": 100.0, "status": 200},
        }
        self.pool.token_state = lambda access: states[access]
        ok, why, account = self.core.acquire_local(self.pool)
        self.assertTrue(ok, why)
        self.assertEqual(account["access"], "acc-0002",
                         "поставить надо следующую карточку, а не пустую")
        empty = json.loads((self.pool_dir / "0001.json").read_text(encoding="utf-8"))
        self.assertEqual(empty.get("status"), "exhausted",
                         "пустая карточка помечается exhausted")
        self.assertFalse(empty.get("busy"), "занятость с пустой карточки снимается")
        self.assertIn(self.pool.today_str(), empty.get("used_on") or [],
                      "пустая карточка помечается выданной сегодня")

    def test_candidate_without_access_token_is_skipped(self) -> None:
        """Нет access-токена ⇒ в стор ставить нечего ⇒ берём следующего."""
        self._card("0001", access_token="", credits_remaining="900,0")
        self._card("0002", credits_remaining="100,0")
        ok, why, account = self.core.acquire_local(self.pool)
        self.assertTrue(ok, why)
        self.assertEqual(account["access"], "acc-0002")

    def test_network_is_not_death_and_card_is_kept(self) -> None:
        """⚠️ Сеть (таймаут/обрыв) ⇒ это **не** «мёртвый аккаунт».

        Карточку не выбрасываем и статус не меняем — но и в стор непроверенный
        вход не кладём: берём следующего кандидата.
        """
        self._card("0001", credits_remaining="900,0")
        self._card("0002", credits_remaining="100,0")
        states = {
            "acc-0001": {"state": "network", "why": "сеть: таймаут",
                         "remaining": None, "status": 0},
            "acc-0002": {"state": "alive", "why": "credit/details: 200, остаток 100.00",
                         "remaining": 100.0, "status": 200},
        }
        self.pool.token_state = lambda access: states[access]
        ok, why, account = self.core.acquire_local(self.pool)
        self.assertTrue(ok, why)
        self.assertEqual(account["access"], "acc-0002")
        kept = json.loads((self.pool_dir / "0001.json").read_text(encoding="utf-8"))
        self.assertEqual(kept.get("status"), "active",
                         "по сетевому сбою статус карточки НЕ меняется")
        self.assertNotIn(self.pool.today_str(), kept.get("used_on") or [],
                         "по сетевому сбою карточка не выбрасывается из выдачи")

    # ── досрочная замена по остатку (15.12.2026) ───────────────────────────
    def _store_token(self) -> None:
        """Кладём токен в стор профиля — иначе проверке остатка нечего мерить."""
        self.switch.store = {"records": {
            self.switch.store_key(self.core.profile_dir): {
                "accessToken": "tok-profile", "email": "0102@example.invalid"}}}

    def test_balance_margin_asks_swap_when_balance_is_low(self) -> None:
        """Остаток у конца ⇒ сторож просит смену **до** отказа 50110."""
        self._store_token()
        import minigen_lite_core as _core
        old = _core._vendor_remaining
        _core._vendor_remaining = lambda sw, token: 50.0
        try:
            margin = self.core.balance_margin()
        finally:
            _core._vendor_remaining = old
        self.assertTrue(margin.get("swap"), margin.get("why"))
        self.assertLess(margin.get("remaining"), margin.get("reserve"))

    def test_balance_margin_is_quiet_when_balance_is_plenty(self) -> None:
        """Остатка хватает ⇒ смены не просим (пул зря не жжём)."""
        self._store_token()
        import minigen_lite_core as _core
        old = _core._vendor_remaining
        _core._vendor_remaining = lambda sw, token: 3500.0
        try:
            margin = self.core.balance_margin()
        finally:
            _core._vendor_remaining = old
        self.assertFalse(margin.get("swap"), margin.get("why"))

    def test_balance_margin_does_not_guess_on_network(self) -> None:
        """Остаток не узнали (сеть) ⇒ это не вердикт: ничего не трогаем."""
        self._store_token()
        import minigen_lite_core as _core
        old = _core._vendor_remaining
        _core._vendor_remaining = lambda sw, token: None
        try:
            margin = self.core.balance_margin()
        finally:
            _core._vendor_remaining = old
        self.assertFalse(margin.get("swap"), margin.get("why"))

    def test_client_does_not_fall_back_to_local_pool_when_karman_is_empty(self) -> None:
        """Карман не дал аккаунт ⇒ в локальный пул **не идём**.

        ⚠️ Решение владельца 17.12.2026: единственный источник аккаунтов —
        Карман. Раньше было наоборот: пул исчерпан ⇒ в Карман не идём.
        """
        self._card("0102")
        self.switch.karman_status = 200
        self.switch.karman_payload = {"reason": "no_tokens_ready"}
        ok, why, _account = self.core.acquire()
        self.assertFalse(ok)
        self.assertIn("токен", why.lower())
        self.assertEqual(self.switch.karman_calls, 1,
                         "источник один — Карман")
        card = json.loads((self.pool_dir / "0102.json").read_text(encoding="utf-8"))
        self.assertFalse(card.get("busy"),
                         "карточка локального пула не берётся и не занимается")
        self.assertNotIn(self.pool.today_str(), card.get("used_on") or [],
                         "карточка локального пула сегодня не выдаётся")

    def test_client_releases_local_account_when_exhausted(self) -> None:
        self._card("0102")
        now = int(time.time() * 1000)
        self.installed_at(now - 60_000)
        self.add_failure("sess-x", now - 5_000)
        self.switch.meta = {"email": "0102@example.invalid",
                            "karman_account_id": "0102@example.invalid",
                            "switched_at_ms": now - 60_000}
        self.core.current_account_verdict = lambda *a, **k: ("exhausted", "остаток 0")
        self.core.current_remaining = lambda token="": 0.0
        res = self.core.renew(extend_first=False)
        data = json.loads((self.pool_dir / "0102.json").read_text(encoding="utf-8"))
        self.assertFalse(data["busy"], "занятость должна быть снята")
        # Отметка «использован сегодня» — и карточка, и дневной файл.
        self.assertIn(self.pool.today_str(), data.get("used_on") or [])
        self.assertTrue(data.get("last_used_at"))
        daily = self.pool.daily_used_file()
        self.assertTrue(daily.is_file(), "должен быть pool/used-YYYY-MM-DD.json")
        self.assertIn("0102@example.invalid",
                      (daily.read_text(encoding="utf-8")))
        # Дальше идти некуда: источник один — Карман ⇒ честная неудача.
        self.assertFalse(res["ok"])
        self.assertEqual(self.switch.karman_calls, 1,
                         "источник аккаунтов — Карман, локальный пул не берём")


if __name__ == "__main__":
    unittest.main(verbosity=2)
