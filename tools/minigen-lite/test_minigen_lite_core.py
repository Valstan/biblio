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
        self.panel_ok = True
        self.karman_payload: dict = {}
        self.karman_status = 200
        self.karman_calls = 0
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
        if not self.panel_ok:
            return 401, {}
        return 200, {"base_resp": {"status_code": 0}, "data": {"days": []}}

    def karman_available(self, project: str = "", area: str = "") -> tuple:
        self.karman_calls += 1
        return self.karman_status, self.karman_payload

    def area_project(self, area: Path) -> str:
        return "brain_matrica"

    # --- запись ---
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
        self.core = lite.LiteCore(profile_dir=self.profile, switch=self.switch,
                                  state_dir=self.state_dir)
        self.db = make_runtime_db(self.profile)

    def tearDown(self) -> None:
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


# ─────────────────────────────────────────────────── честный вердикт о входе

class TestLiveTokenState(CoreCase):
    """Вердикт о входе: жив / отказ вендора / нет связи.

    ⚠️ Живой случай 10.12.2026, 10:20: панель вендора не ответила ⇒
    `account_state()` отдал «токен не отвечает» ⇒ окно показало **красную**
    кнопку при **живом** токене. Развод: обрыв связи ≠ поломка входа.
    """

    def _put_token(self) -> None:
        self.switch.store = {"records": {self.switch.store_key(self.profile): {
            "accessToken": "acc-1"}}}

    def _stub_vendor(self, mode: str) -> None:
        """Подменить обращение к вендору (сети в тестах быть не должно)."""
        import urllib.error  # noqa: PLC0415 — импорт внутри теста
        import urllib.request  # noqa: PLC0415

        class Resp:
            status = 200

            def read(self) -> bytes:
                return json.dumps({"base_resp": {"status_code": 0},
                                   "data": {"days": []}}).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        def opener(req, timeout):
            if mode == "alive":
                return Resp(), "тест"
            if mode == "reject":
                raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)
            raise urllib.error.URLError("сеть недоступна")

        self.core._open_vendor = opener  # noqa: SLF001 — подмена в тесте

    def test_alive_when_panel_confirms(self) -> None:
        self._put_token()
        self._stub_vendor("alive")
        state, why, payload = self.core.live_token_state()
        self.assertEqual(state, lite.STATE_ALIVE, why)

    def test_network_outage_is_not_a_rejection(self) -> None:
        """До вендора не дошли ⇒ это «нет связи», а НЕ «вход отвергнут»."""
        self._put_token()
        self._stub_vendor("network")
        state, why, _payload = self.core.live_token_state()
        self.assertNotEqual(state, lite.STATE_REJECTED)
        self.assertEqual(state, lite.STATE_NO_NETWORK, why)

    def test_real_rejection_is_reported(self) -> None:
        """Вендор ответил 401 ⇒ настоящий отказ (красная кнопка)."""
        self._put_token()
        self._stub_vendor("reject")
        state, why, _payload = self.core.live_token_state()
        self.assertEqual(state, lite.STATE_REJECTED, why)

    def test_no_token_is_reported_honestly(self) -> None:
        state, why, _payload = self.core.live_token_state()
        self.assertEqual(state, lite.STATE_NO_TOKEN, why)

    def test_read_state_uses_one_verdict(self) -> None:
        """Снимок состояния должен брать вердикт из ответа панели, а не из
        `account_state()` (иначе — два хода к вендору на каждый пересчёт)."""
        self._put_token()
        self._stub_vendor("alive")
        st = self.core.read_state()
        self.assertEqual(st.get("state"), lite.STATE_ALIVE)
        self.assertTrue(st.get("token_alive"))
        self.assertTrue(st.get("state_why"))

    def test_read_state_reports_network_outage(self) -> None:
        self._put_token()
        self._stub_vendor("network")
        st = self.core.read_state()
        self.assertEqual(st.get("state"), lite.STATE_NO_NETWORK)
        self.assertFalse(st.get("token_alive"))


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

    def test_account_source_is_karman_not_local_pool(self) -> None:
        """⚠️ Источник аккаунтов lite — **КАРМАН**, а не локальный пул.

        Решение владельца 17.12.2026: КАРМАН — единый пул MiniMax, локальный
        пул — источник **подачи** в Карман (`minimax_karman_feed.py`), а
        забирает из Кармана — lite. Заводим «живой» локальный пул и проверяем,
        что клиент его игнорирует: если в ядре снова появится «локальный пул —
        первый источник», приёмка это поймает.
        """
        pool_dir = Path(self.tmp.name) / "локальный-пул"
        pool_dir.mkdir()
        card = pool_dir / "0102.json"
        card.write_text(json.dumps({
            "account_id": "0102@example.invalid", "email": "0102@example.invalid",
            "access_token": "acc-local", "refresh_token": "ref-local",
            "status": "active", "credits_remaining": "100,0",
            "busy": False, "busy_until": "", "busy_by": "",
        }, ensure_ascii=False), encoding="utf-8")
        old = os.environ.get("MINIMAX_LOCAL_POOL")
        os.environ["MINIMAX_LOCAL_POOL"] = str(pool_dir)
        try:
            self.switch.karman_payload = self._good_payload()
            ok, why, account = self.core.acquire()
        finally:
            if old is None:
                os.environ.pop("MINIMAX_LOCAL_POOL", None)
            else:
                os.environ["MINIMAX_LOCAL_POOL"] = old
        self.assertTrue(ok, why)
        self.assertEqual(account["access"], "acc-1",
                         "аккаунт берём из Кармана, а не из локального пула")
        self.assertGreaterEqual(self.switch.karman_calls, 1,
                                "клиент обязан спросить Карман")
        data = json.loads(card.read_text(encoding="utf-8"))
        self.assertFalse(data.get("busy"),
                         "карточка локального пула lite не занимает")


# ───────────────────────────────────────────────────────────── применение

class TestApply(CoreCase):

    def test_apply_uses_the_single_implementation(self) -> None:
        ok, why = self.core.apply({"access": "acc-1", "refresh": "ref-1",
                                   "expires_ms": 1, "email": "u@example.invalid",
                                   "karman_id": 91})
        self.assertTrue(ok, why)
        self.assertEqual(len(self.switch.installed), 1)
        self.assertEqual(self.switch.installed[0]["email"], "u@example.invalid")
        self.assertEqual(self.switch.installed[0]["area"], str(self.profile))

    def test_apply_without_account_changes_nothing(self) -> None:
        ok, _why = self.core.apply({})
        self.assertFalse(ok)
        self.assertEqual(self.switch.installed, [])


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
        self.core._autheal_processes = lambda: [r"C:\Users\valstan\bin\minimax-autheal.py"]
        self.core.full_version_honours_marker = lambda: False
        took, why = self.core.claim_ownership()
        self.assertFalse(took, "маркер ставить нельзя — обе версии сожгли бы аккаунт")
        self.assertIn("раскат", why)
        self.assertFalse(self.core.owner_path.exists(),
                         "маркер не должен появляться, когда он опасен")
        may, _why = self.core.may_act()
        self.assertFalse(may)

    def test_claim_ownership_ok_when_daemon_knows_marker(self) -> None:
        self.core._autheal_processes = lambda: [r"C:\Users\valstan\bin\minimax-autheal.py"]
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
        self.assertEqual(len(self.switch.installed), 1)
        self.assertEqual(self.switch.installed[0]["access"], "acc-new")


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

    def test_network_outage_is_not_a_red_button(self) -> None:
        """⚠️ Живой случай 10.12.2026, 10:20: токен **живой**, но до вендора не
        дошли по сети ⇒ окно горело **красной** кнопкой «вход не жив».

        Теперь обрыв связи — жёлтое «ждёт», а красное бывает только при
        настоящем отказе вендора."""
        self.service.start()
        self.service.run_once()
        self.core.facts["login_state"] = lite.STATE_NO_NETWORK
        self.core.facts["state_why"] = "до вендора не дошли: URLError: timeout"
        self.service.refresh_facts()
        state, text = self.service.status()
        self.assertEqual(state, "wait", text)
        self.assertNotEqual(state, "err", "обрыв связи не должен гореть красным")
        self.assertIn("ждёт", text)

    def test_vendor_rejects_token_is_red(self) -> None:
        """Настоящий отказ вендора (401/403) — красная кнопка."""
        self.service.start()
        self.service.run_once()
        self.core.facts["login_state"] = lite.STATE_REJECTED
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
