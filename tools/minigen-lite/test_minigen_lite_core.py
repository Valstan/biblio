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
                "(turn_id text, session_id text, status text, accepted_at_ms integer)")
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
        self.assertFalse(res["ok"])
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


if __name__ == "__main__":
    unittest.main(verbosity=2)
