# -*- coding: utf-8 -*-
"""Ядро лайт-версии МиниГена — бесшовная переавторизация профиля по умолчанию.

Заказ владельца (07.12.2026): «лайт-версия — это… чисто для переавторизации
автоматической минимакса… брать из кармана запрашивать свежие аккаунты и
авторизовывать десктоп основной… бесшовная смена всех аккаунтов».

Что здесь. Три шага и ничего лишнего:

1. **получить** свежий аккаунт — из КАРМАНА (тот же источник, что и у основной
   версии: `GET {PROMPTS_URL}/api/minimax/accounts/available`, заголовок
   `X-MiniMax-Project`);
2. **применить** авторизацию — положить токен в стор профиля (с бэкапом),
   **сохранив `loginEpoch`** (это и делает смену бесшовной — см. ниже);
3. **проверить** результат — вендор подтвердил токен.

⚠️ **Ядро не дублирует механику входа.** Её единственная реализация —
`minimax-switch.py`; здесь он подключается как модуль (`load_switch()`).
Лайт-версия приносит только недостающее: профиль по умолчанию (`~/.minimax`)
и **развод с основной версией** (лок + маркер, см. «Развод» ниже).

Почему смена бесшовна. Рантайм MiniMax Code сверяет `loginEpoch` на **каждом**
запросе и при расхождении отдаёт локальный 401 «Authentication session
changed» (десктоп: 50112) — умирают идущий ход и всё, что поднято после
подмены. `minimax-switch.build_record()` при подмене **сохраняет** прежнюю
эпоху ⇒ десктоп не считает, что вход сменился, а токен подставляется на
каждый запрос ⇒ идущая работа продолжается. Перезапуск десктопа при этом НЕ
нужен и НЕ делается.

Правила, которые ядро соблюдает само:

* **одна копия авторизации** — refresh-токен у MiniMax одноразовый, две копии
  одной авторизации делят его и ломают друг друга ([G623]);
* **бэкап стора перед любой записью** (делает `minimax-switch.write_store`);
* **никаких секретов в выводе** — только метаданные;
* **смена только по факту отказа по очкам** (50110 / «insufficient balance
  (1008)») **и только свежего** (после установки текущего аккаунта);
* **десктоп по умолчанию не закрывается** — ни при смене аккаунта, ни при
  ошибке.

Развод с основной версией. Демон `minimax-autheal.py` основной версии тоже
обслуживает главный десктоп. Чтобы две версии не дрались за один вход:

* **маркер** `minigen-account-owner.json` — кто владеет ротацией аккаунта
  главного десктопа сейчас: `lite` (лайт-версия) или `full` (основная);
* **лок** `minimax-account-switch.lock` — короткоживущий, снимается по
  времени: обе версии берут его на время критической секции «взяли аккаунт →
  поставили», поэтому две записи в стор не накладываются;
* **правило уступки**: лайт-версия уступает, если маркер говорит `full`
  (владелец не выбрал лайт) либо если маркера нет, но демон основной версии
  жив. Основная версия, в свою очередь, уступает главный десктоп, если
  маркер говорит `lite` (правка в `minimax-autheal.py` — минимальный дифф).

Запуск (как модуль):

    from minigen_lite_core import LiteCore
    core = LiteCore()
    core.renew()          # полный цикл: получить → применить → проверить
    core.read_state()     # что сейчас в профиле
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterator

# Вывод — всегда UTF-8 (G632): иначе Windows отдаёт в трубу cp1251, а на
# символе «⚠» печать падает с UnicodeEncodeError.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — старый Python без reconfigure
        pass

# ───────────────────────────────────────────────────────────────── константы

#: Вендорский код отказа «кончились очки» в рантайме MiniMax Code.
BALANCE_CODE = 50110
#: Внутренний код провайдера в тексте отказа.
BALANCE_INNER = 1008
#: Маркеры отказа по очкам в тексте.
BALANCE_MARK = "insufficient balance"
BALANCE_RE = re.compile(r"insufficient\s*balance|balance\s*\(\s*1008\s*\)|"
                        r"free\s*usage\s*limit|quota\s*exceeded", re.I)

#: Профиль десктопа по умолчанию (`~/.minimax`) — единственная цель лайт-версии.
DEFAULT_PROFILE = Path(os.environ.get("MINIMAX_MAIN_DIR") or (Path.home() / ".minimax"))

#: Папка состояния — рядом с состоянием остальных сторожей МиниГена.
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web"
#: Маркер владельца ротации аккаунта главного десктопа.
OWNER_FILE = "minigen-account-owner.json"
#: Лок критической секции «взяли аккаунт → поставили».
SWITCH_LOCK_FILE = "minimax-account-switch.lock"
#: Состояние самой лайт-версии (кулдаун, последняя смена).
LITE_STATE_FILE = "minigen-lite-state.json"
#: Журнал лайт-версии.
LITE_LOG_FILE = "minigen-lite.log"

#: Сколько секунд лок считается живым (зависший — снимается по времени).
LOCK_STALE_SEC = 180
#: Сколько ждём лок, прежде чем сдаться.
LOCK_WAIT_SEC = 30
#: Кулдаун между сменами аккаунта (как у основной версии).
COOLDOWN_SEC = 1800
#: Минимальный остаток жизни access-токена, который мы вообще ставим.
MIN_TOKEN_LIFE_MIN = 30
#: Сколько аккаунтов пробуем взять подряд, пока не найдём живой токен.
MAX_PULL_TRIES = 3
#: Отказы провайдера, которые означают «очки кончились». Набор — как в
#: `minimax-points.py` основной версии (там же — разбор ответа вендора).
QUOTA_PATTERNS = re.compile(
    r"insufficient[_ ]balance|FreeUsageLimitError|GoUsageLimitError|"
    r"Monthly usage limit reached|available balance|insufficient_quota|"
    r"out of budget|quota exceeded|usage limit|余额不足|额度不足",
    re.IGNORECASE)
#: Таймаут живой проверки аккаунта (секунды).
PROBE_TIMEOUT = 30

#: Куда искать `minimax-switch.py` — единственную реализацию механики входа.
_SWITCH_HINTS = (
    r"C:\Users\valstan\bin\minimax-switch.py",
)


def _repo_switch_candidates() -> list[Path]:
    """Копии `minimax-switch.py` рядом с этим модулем (эталон в репозитории)."""
    here = Path(__file__).resolve().parent
    return [
        here.parent / "minimax-project-areas" / "minimax-switch.py",
        here / "minimax-switch.py",
        here.parent.parent / "minimax-project-areas" / "minimax-switch.py",
    ]


def find_switch_path() -> Path | None:
    """Где лежит `minimax-switch.py` — единственная реализация механики входа.

    Порядок: переменная окружения → боевая папка (`C:\\Users\\valstan\\bin`) →
    эталон в репозитории. Боевая копия важнее эталона: на живой машине
    именно она работает, и в ней может быть правка новее.
    """
    env = os.environ.get("MINIMAX_SWITCH_PATH")
    if env:
        cand = Path(env)
        if cand.is_file():
            return cand
    for hint in _SWITCH_HINTS:
        cand = Path(hint)
        if cand.is_file():
            return cand
    for cand in _repo_switch_candidates():
        if cand.is_file():
            return cand
    return None


def load_switch(path: Path | str | None = None) -> Any:
    """Подключить `minimax-switch.py` как модуль.

    ⚠️ Имя файла с дефисом ⇒ обычным импортом не берётся. Файл сам добавляет
    свой каталог в `sys.path` (ему нужен `minigen_time`), так что отдельной
    возни с путями не требуется.

    ⚠️ Перед загрузкой выставляем `MINIMAX_MAIN_DIR` — иначе модуль возьмёт
    профиль по умолчанию из своего окружения, а мы хотим управлять тем
    каталогом, который передан в ядро.
    """
    target = Path(path) if path else find_switch_path()
    if target is None or not target.is_file():
        raise FileNotFoundError(
            "не найден minimax-switch.py (механика входа); укажи путь в "
            "MINIMAX_SWITCH_PATH")
    spec = importlib.util.spec_from_file_location("minimax_switch", str(target))
    if spec is None or spec.loader is None:
        raise ImportError("не удалось подключить %s" % target)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ────────────────────────────────────────────────────────── мелкие помощники

def _pid_alive(pid: int) -> bool:
    """Жив ли процесс с таким pid."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "(Get-Process -Id %d -ErrorAction SilentlyContinue) -ne $null" % pid],
            capture_output=True, text=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return "True" in (out.stdout or "")
    except Exception:  # noqa: BLE001 — не смогли проверить ⇒ считаем живым
        return True


def _fmt_ms(ms: int) -> str:
    """Метка времени по Москве (просто, без внешних зависимостей)."""
    try:
        from datetime import datetime, timedelta, timezone
        tz = timezone(timedelta(hours=3))
        return datetime.fromtimestamp(ms / 1000.0, tz).strftime("%d.%m %H:%M:%S")
    except Exception:  # noqa: BLE001
        return str(ms)


# ──────────────────────────────────────────────────────────────────── ядро

class LiteCore:
    """Ядро лайт-версии: получить аккаунт → применить авторизацию → проверить.

    Чистый интерфейс (его же потом встроит основная версия переключателем
    «лайт / полная»):

    * `read_state()` — что сейчас в профиле (аккаунт, вход, очки);
    * `detect_exhaustion()` — есть ли **свежий** отказ по очкам;
    * `acquire()` — взять свежий аккаунт у КАРМАНА (ничего не пишем);
    * `apply(account)` — поставить авторизацию (с бэкапом, бесшовно);
    * `verify()` — подтвердить вендором, что вход живой;
    * `renew()` — весь цикл целиком.
    """

    def __init__(self,
                 profile_dir: Path | str | None = None,
                 switch: Any = None,
                 state_dir: Path | str | None = None,
                 log: Callable[[str], None] | None = None,
                 switch_path: Path | str | None = None) -> None:
        self.profile_dir = Path(profile_dir) if profile_dir else DEFAULT_PROFILE
        self.state_dir = Path(state_dir) if state_dir else STATE_DIR
        self._log_cb = log or (lambda msg: None)
        self._switch = switch
        self._switch_path = Path(switch_path) if switch_path else None

    # ── служебное ────────────────────────────────────────────────────────────

    def log(self, msg: str) -> None:
        """Строка в журнал (в окно и в файл журнала)."""
        try:
            self._log_cb(msg)
        except Exception:  # noqa: BLE001 — журнал не должен ронять работу
            pass

    @property
    def switch(self) -> Any:
        """`minimax-switch.py` как модуль — единственная реализация входа."""
        if self._switch is None:
            os.environ.setdefault("MINIMAX_MAIN_DIR", str(self.profile_dir))
            if str(self.profile_dir) not in os.environ.get("MINIMAX_MAIN_DIR", ""):
                os.environ["MINIMAX_MAIN_DIR"] = str(self.profile_dir)
            self._switch = load_switch(self._switch_path)
        return self._switch

    @property
    def owner_path(self) -> Path:
        return self.state_dir / OWNER_FILE

    @property
    def switch_lock_path(self) -> Path:
        return self.state_dir / SWITCH_LOCK_FILE

    @property
    def state_path(self) -> Path:
        return self.state_dir / LITE_STATE_FILE

    # ── чтение ──────────────────────────────────────────────────────────────

    def read_state(self) -> dict:
        """Что сейчас в профиле по умолчанию: аккаунт, вход, очки.

        Ничего не меняет: только чтение стора, состояния приложения и панели
        вендора. Токены наружу не выходят — только метаданные.
        """
        out: dict[str, Any] = {
            "profile": str(self.profile_dir),
            "exists": self.profile_dir.is_dir(),
            "email": "",
            "karman_id": None,
            "app_status": "нет файла",
            "generation": 0,
            "expires_at_ms": 0,
            "installed_at_ms": 0,
            "token_alive": False,
            "state": "нет профиля",
            "points_today": None,
            "claimed_today": None,
            "next_points": None,
            "day_no": None,
            "has_refresh": False,
            "login_epoch_kept": False,
        }
        if not self.profile_dir.is_dir():
            return out
        try:
            sw = self.switch
        except Exception as exc:  # noqa: BLE001
            out["state"] = "механика входа недоступна: %s" % exc
            return out
        try:
            st = sw.account_state(self.profile_dir)
        except Exception as exc:  # noqa: BLE001
            out["state"] = "не удалось прочитать состояние: %s" % exc
            return out
        out.update({
            "state": st.get("state") or "—",
            "email": st.get("email") or "",
            "karman_id": st.get("karman_id"),
            "app_status": st.get("app_status") or "нет файла",
            "token_alive": bool(st.get("live")),
            "points_today": st.get("points_today"),
            "claimed_today": st.get("claimed_today"),
            "next_points": st.get("next_points"),
            "day_no": st.get("day_no"),
        })
        try:
            rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
            out["generation"] = int(rec.get("generation") or 0)
            out["expires_at_ms"] = int(rec.get("expiresAtMs") or 0)
            out["has_refresh"] = bool(rec.get("refreshToken"))
            out["login_epoch_kept"] = bool(rec.get("loginEpoch"))
        except Exception:  # noqa: BLE001
            pass
        out["installed_at_ms"] = self.account_installed_at_ms()
        return out

    def account_installed_at_ms(self) -> int:
        """Когда в профиль поставили **текущий** аккаунт (мс).

        Это якорь «свежести» отказа: отказ, случившийся до этой отметки,
        относится к прежнему аккаунту и переавторизацию не вызывает.

        Источник — `profile.json` (`switched_at_ms`, его пишет смена входа);
        запасной вариант — время правки токен-стора.
        """
        try:
            meta = self.switch.read_meta(self.profile_dir) or {}
            at = int(meta.get("switched_at_ms") or 0)
            if at:
                return at
        except Exception:  # noqa: BLE001
            pass
        try:
            store = self.profile_dir / "auth" / "prod" / "en" / "mcode-public" / "auth.json"
            if store.is_file():
                return int(store.stat().st_mtime * 1000)
        except OSError:
            pass
        return 0

    # ── детектор отказа по очкам ────────────────────────────────────────────

    def _runtime_db(self) -> Path:
        return self.profile_dir / "v2" / "sqlite" / "runtime-state.sqlite"

    def detect_exhaustion(self) -> dict | None:
        """Есть ли **свежий** отказ по очкам (50110 / «insufficient balance (1008)»).

        Возвращает `{"at_ms", "why", "session"}` или `None`.

        ⚠️ Свежесть — обязательное условие. Отказ должен случиться **после**
        установки текущего аккаунта; иначе он относится к прежнему аккаунту
        (в базе их накапливаются сотни за недели) и смена была бы пустой
        тратой аккаунта из пула.

        ⚠️ Отказ считается устаревшим, если **та же сессия** после него
        отработала (`status = 'completed'`): значит аккаунт жив, а отказ был
        разовым.
        """
        db = self._runtime_db()
        if not db.is_file():
            return None
        install = self.account_installed_at_ms()
        try:
            con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=10)
        except sqlite3.Error:
            return None
        try:
            cands: list[tuple[int, str, str]] = []
            rows = con.execute(
                "select session_id, error_code, error_message from local_runtime_sessions "
                "where error_code in (?, ?) or error_code = ? "
                "or lower(coalesce(error_message,'')) like ? "
                "or lower(coalesce(error_message,'')) like ?",
                (BALANCE_CODE, BALANCE_INNER, BALANCE_CODE,
                 "%" + BALANCE_MARK + "%", "%balance (1008)%")).fetchall()
            for sid, code, msg in rows:
                row = con.execute(
                    "select max(accepted_at_ms) from local_runtime_turn_ingress "
                    "where session_id = ? and status = 'failed'", (sid,)).fetchone()
                fail = int(row[0] or 0) if row else 0
                if not fail or fail < install:
                    continue
                row = con.execute(
                    "select max(accepted_at_ms) from local_runtime_turn_ingress "
                    "where session_id = ? and status = 'completed'", (sid,)).fetchone()
                moved = int(row[0] or 0) if row else 0
                if moved and moved > fail:
                    continue          # сессия после отказа отработала — отказ устарел
                cands.append((fail, "вендорский отказ %s (%s) в сессии %s"
                              % (code or BALANCE_CODE,
                                 (msg or "").strip()[:40] or "insufficient balance",
                                 str(sid)[:12]), str(sid)))
            # фоновые задачи: упавшая с тем же отказом
            for _rid, rec, ended in con.execute(
                    "select rowid, record_json, coalesce(ended_at_ms, updated_at_ms) "
                    "from local_runtime_background_tasks where updated_at_ms >= ?",
                    (install,)).fetchall():
                try:
                    task = json.loads(rec or "{}")
                except ValueError:
                    continue
                if str(task.get("status") or "") != "failed":
                    continue
                err = str((task.get("lastError") or {}).get("message") or "")
                if not BALANCE_RE.search(err):
                    continue
                ts = int(ended or 0)
                if ts < install:
                    continue
                cands.append((ts, "фоновая задача упала по очкам (%s)" % err[:40], ""))
            if not cands:
                return None
            cands.sort(reverse=True)
            at, why, sid = cands[0]
            return {"at_ms": at, "why": why, "session": sid}
        except sqlite3.Error:
            return None
        finally:
            con.close()

    # ── проверка ─────────────────────────────────────────────────────────────

    def verify(self) -> tuple[bool, str]:
        """Токен текущего аккаунта жив? (вопрос к панели вендора, без записи)."""
        try:
            sw = self.switch
            rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
            token = rec.get("accessToken") or ""
            if not token:
                return False, "в сторе профиля нет записи входа"
            status, payload = sw.panel(token)
            alive = status == 200 and (payload.get("base_resp") or {}).get("status_code") == 0
            if not alive:
                return False, "вендор не подтвердил токен (HTTP %s)" % status
            cell = sw.today_cell(payload) or {}
            return True, "вендор подтвердил вход (клетка %s, очки %s, забрано %s)" % (
                cell.get("day_no"), cell.get("points"),
                "да" if sw.claimed(cell) else "нет")
        except Exception as exc:  # noqa: BLE001
            return False, "проверка не прошла: %s: %s" % (type(exc).__name__, exc)

    # ── получение аккаунта ──────────────────────────────────────────────────

    def karman_target(self) -> tuple[str, str]:
        """(проект, цель) для КАРМАНА — те же значения, что у рабочего пути.

        Проект — раздел КАРМАНА, у которого берётся аккаунт для главного
        десктопа (`brain_matrica` — «Мозг»); цель — имя каталога профиля.
        """
        try:
            project = self.switch.area_project(self.profile_dir)
        except Exception:  # noqa: BLE001
            project = "brain_matrica"
        return str(project), self.profile_dir.name

    def acquire(self) -> tuple[bool, str, dict]:
        """Взять свежий аккаунт у КАРМАНА. **Ничего не пишем** в профиль.

        Возвращает `(ok, описание, аккаунт)`.

        ⚠️ Проверки те же, что и в `minimax-switch.cmd_pull`: остаток жизни
        access-токена ≥ 30 мин (иначе десктоп отвергнет запись и сотрёт вход)
        и ответ панели вендора. Дублирование намеренное: `cmd_pull` не разбит
        на шаги, а ядру нужны шаги по отдельности — их же потом встроит
        основная версия переключателем.
        """
        try:
            sw = self.switch
        except Exception as exc:  # noqa: BLE001
            return False, "механика входа недоступна: %s" % exc, {}
        project, target = self.karman_target()
        for attempt in range(1, MAX_PULL_TRIES + 1):
            status, payload = sw.karman_available(project, target)
            if status != 200:
                why = payload.get("error") if isinstance(payload, dict) else None
                return False, "Карман ответил %s: %s" % (status, why or ""), {}
            account = payload.get("account") or {}
            access = str(payload.get("access_token") or "")
            if not access:
                reason = str(payload.get("reason") or "")
                if reason == "no_free_accounts":
                    return False, ("свободных аккаунтов в пуле Кармана нет — "
                                   "аккаунты вернутся на ночном сбросе (00:00 / 03:00 МСК)"), {}
                return False, "готовых токенов нет (reason=%s)" % reason, {}
            try:
                expires = int(payload.get("expires_at_ms") or 0)
            except (TypeError, ValueError):
                expires = 0
            if expires:
                life = (expires - time.time() * 1000) / 60000.0
                if life < MIN_TOKEN_LIFE_MIN:
                    self.log("Карман отдал аккаунт с остатком %.0f мин — беру следующий" % life)
                    continue
            http, _ = sw.panel(access)
            if http != 200:
                self.log("вендор не принял выданный токен (HTTP %s) — беру следующий" % http)
                continue
            # ⚠️ **Живая проверка кандидата** (07.12.2026): пул Кармана содержит
            # аккаунты, у которых «клетку забрали раньше — очки уже потрачены»
            # (это пишет сам Карман). Панель вендора показывает дневной грант,
            # а не остаток ⇒ мёртвый аккаунт выглядит как «1000 очков». Ставить
            # его в профиль нельзя: десктоп будет биться в отказ по очкам.
            probe, why_probe = self.probe_token(access)
            if probe in ("exhausted", "invalid"):
                self.log("Карман отдал мёртвый аккаунт (%s: %s) — беру следующий"
                         % (probe, why_probe))
                continue
            if probe == "unknown":
                self.log("проба кандидата неясна (%s) — беру его: сеть ≠ смерть аккаунта"
                         % why_probe)
            info = {
                "access": access,
                "refresh": str(payload.get("refresh_token") or ""),
                "expires_ms": expires,
                "email": str(account.get("email") or ""),
                "karman_id": account.get("id"),
                "tier": payload.get("tier"),
                "why": payload.get("why"),
                "attempt": attempt,
                "probe": probe,
            }
            return True, ("Карман отдал аккаунт (id=%s, email=%s, tier=%s; проба: %s)"
                          % (account.get("id"), account.get("email"),
                             payload.get("tier"), probe)), info
        return False, "Карман %d раз подряд отдал негодный токен — беру следующий позже" % MAX_PULL_TRIES, {}

    # ── живая проверка аккаунта ──────────────────────────────────────────────
    #
    # ⚠️ Зачем: панель вендора показывает **дневной грант** (400/1000), а не
    # остаток очков — аккаунт с потраченными очками выглядит там как «1000
    # очков». Правдиво сказать «очки кончились» может только сам провайдер:
    # один дешёвый запрос к модели (`max_tokens=1`, «ping») различает «жив»,
    # «кончились» и «токен не принимают». Проба стоит ~10 токенов и не трогает
    # сессии профиля.

    def provider_of(self) -> tuple:
        """(baseURL, модель) профиля по его родному конфигу."""
        try:
            import yaml
            cfg = yaml.safe_load(
                (self.profile_dir / "config.yaml").read_text(encoding="utf-8")) or {}
        except Exception:  # noqa: BLE001 — нет yaml/конфига ⇒ проба невозможна
            return "", ""
        providers = cfg.get("provider") or {}
        if not isinstance(providers, dict) or not providers:
            return "", ""
        pid = "minimax" if "minimax" in providers else list(providers)[0]
        pconf = providers.get(pid) or {}
        options = pconf.get("options") or {}
        base = str(options.get("baseURL") or "").rstrip("/")
        models = list((pconf.get("models") or {}).keys())
        ref = str(cfg.get("defaultModel") or "")
        model = ref.split("/", 1)[1] if "/" in ref else ""
        if model not in models:
            model = models[0] if models else ""
        return base, model

    @staticmethod
    def _classify(code: int, body: str) -> str:
        """Как трактовать ответ вендора: ok / exhausted / invalid / unknown.

        ⚠️ Сетевой/неизвестный ответ — это `unknown`, а НЕ «кончились очки»:
        ложный отказ по очкам лечится сменой аккаунта, а это жжёт пул.
        """
        if code == 200:
            return "ok"
        if code in (401, 403):
            return "invalid"
        if code == 402:
            return "exhausted"
        if QUOTA_PATTERNS.search(body or ""):
            return "exhausted"
        if code == 429:
            return "unknown"      # rate limit, а не кончившиеся очки
        return "unknown"

    def probe_token(self, access: str) -> tuple:
        """Живая проверка ТОКЕНА: один дешёвый запрос к модели.

        Возвращает (`ok` / `exhausted` / `invalid` / `unknown`, пояснение).
        """
        base, model = self.provider_of()
        if not access:
            return "invalid", "нет access-токена"
        if not base or not model:
            return "unknown", "у профиля нет конфига провайдера — проба невозможна"
        body = json.dumps({"model": model, "max_tokens": 1,
                           "messages": [{"role": "user", "content": "ping"}]}).encode("utf-8")
        req = urllib.request.Request(
            base + "/messages", data=body, method="POST",
            headers={"Content-Type": "application/json",
                     "anthropic-version": "2023-06-01",
                     "Authorization": "Bearer " + access})
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}),
                urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        except Exception as exc:  # noqa: BLE001
            return "unknown", "проба не собралась: %s" % exc
        try:
            with opener.open(req, timeout=PROBE_TIMEOUT) as resp:
                resp.read()
                return "ok", "вендор ответил %s" % resp.status
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", "replace")[:400]
            except Exception:  # noqa: BLE001
                detail = ""
            status = self._classify(exc.code, detail)
            if status == "exhausted":
                return status, ("вендор отказал по лимиту (HTTP %s): %s"
                                % (exc.code, detail[:200] or "без тела"))
            if status == "invalid":
                return status, "вендор не принимает вход (HTTP %s)" % exc.code
            return "unknown", "вендор вернул HTTP %s: %s" % (exc.code, detail[:200] or "без тела")
        except Exception as exc:  # noqa: BLE001 — сеть/вендор недоступны
            return "unknown", "проба не прошла: %s: %s" % (type(exc).__name__, exc)

    def probe_current(self) -> tuple:
        """Живая проверка ТЕКУЩЕГО входа профиля (токен из стора)."""
        try:
            sw = self.switch
            rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
        except Exception as exc:  # noqa: BLE001
            return "unknown", "стор профиля не прочитан: %s" % exc
        return self.probe_token(str(rec.get("accessToken") or ""))

    # ── применение авторизации ──────────────────────────────────────────────

    def apply(self, account: dict) -> tuple[bool, str]:
        """Поставить авторизацию в профиль по умолчанию.

        Бесшовно и с бэкапом:
        * `minimax-switch.install_pair` кладёт токен в стор профиля, **сохраняя
          `loginEpoch`** ⇒ десктоп не считает вход сменившимся, идущие ходы
          не умирают;
        * перед записью делается **бэкап** `auth.json.bak-<дата>`;
        * состояние приложения (`auth-state.json`) тоже обновляется — иначе
          перезапущенный десктоп продолжит считать себя вышедшим из аккаунта.

        Десктоп при этом **не закрывается и не перезапускается**.
        """
        if not account or not account.get("access"):
            return False, "нет полученного аккаунта — ставить нечего"
        try:
            sw = self.switch
        except Exception as exc:  # noqa: BLE001
            return False, "механика входа недоступна: %s" % exc
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                ok = sw.install_pair(self.profile_dir,
                                     account["access"],
                                     account.get("refresh") or "",
                                     account.get("expires_ms"),
                                     account.get("email") or "",
                                     account.get("karman_id"))
        except Exception as exc:  # noqa: BLE001
            return False, "запись входа сорвалась: %s: %s" % (type(exc).__name__, exc)
        detail = " | ".join(line.strip() for line in buf.getvalue().strip().splitlines() if line.strip())
        if not ok:
            return False, detail or "вендор не подтвердил выданный токен — вход не тронут"
        return True, detail or "вход записан"

    # ── продление (бесплатно, пул не тратится) ──────────────────────────────

    def extend(self) -> tuple[bool, str]:
        """Продлить текущий аккаунт дневным бонусом (claim).

        Claim идемпотентен по суткам: если дневная клетка уже забрана, очки
        **не добавятся**. Поэтому «продление успешно» — это не «панель ответила
        200», а «очки реально прибавились»: сравниваем клетку ДО и ПОСЛЕ.
        Иначе лайт-версия при отказе по очкам вечно продлевала мёртвый аккаунт
        и рапортовала об успехе (живой случай 07.12.2026: «продлён текущий
        аккаунт — клетка 7, очки 1000, забрано да», а очки по-прежнему кончились).

        ⚠️ Лайт-версия не тянет тяжёлый модуль лечащего основной версии:
        запрос сделан теми же средствами, что и там (панель вендора).
        """
        try:
            sw = self.switch
            rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
            token = rec.get("accessToken") or ""
            if not token:
                return False, "в сторе профиля нет access-токена"
            # Клетка ДО продления: отличаем «очки добавились» от «дневной
            # бонус уже был забран, ничего не изменилось».
            _status0, payload0 = sw.panel(token)
            cell0 = sw.today_cell(payload0) if payload0 else {}
            points_before = int(cell0.get("points") or 0)
            claimed_before = bool(sw.claimed(cell0))
            url = "%s/claim?timezone_id=%s" % (sw.PANEL_BASE, sw.SIGNIN_TZ)
            req = sw.urllib.request.Request(
                url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
                method="POST", data=b"")
            try:
                with sw._open_direct_then_proxy(req, timeout=20) as resp:
                    resp.read()
            except Exception as exc:  # noqa: BLE001
                return False, "claim не прошёл: %s" % exc
            status, payload = sw.panel(token)
            cell = sw.today_cell(payload) if payload else {}
            points_after = int(cell.get("points") or 0)
            claimed_after = bool(sw.claimed(cell))
            added = points_after > points_before
            detail = ("клетка %s, очки %s→%s, забрано %s" % (
                cell.get("day_no"), points_before, points_after,
                "да" if claimed_after else "нет"))
            if not added and claimed_before:
                return False, detail + " — дневной бонус уже был забран, очки не добавились"
            ok = bool(status == 200 and claimed_after and points_after > 0)
            return ok, detail
        except Exception as exc:  # noqa: BLE001
            return False, "продление не прошло: %s: %s" % (type(exc).__name__, exc)

    # ── полный цикл ─────────────────────────────────────────────────────────

    def renew(self, force: bool = False, extend_first: bool = False) -> dict:
        """Полный цикл обслуживания: получить → применить → проверить.

        ⚠️ **Порядок (заказ владельца 07.12.2026)**: при отказе по очкам сначала
        берётся **свежий аккаунт** у Кармана, и только если свежих нет (или они
        не годятся) — продление текущего (`claim`). Раньше было наоборот, и
        лайт-версия при отказе 50110 только продлевала тот же аккаунт: `claim`
        идемпотентен по суткам (дневная клетка уже забрана) ⇒ очки не
        возвращались, а лайт рапортовал об успехе и пул не трогал.

        `force=True` — сменить аккаунт, даже если свежего отказа не видно
        (ручная проба владельца).
        """
        result: dict[str, Any] = {"ok": False, "action": "ничего", "why": ""}
        with self.switch_lock():
            state = self.read_state()
            hit = self.detect_exhaustion()
            if not force and not hit:
                result["action"] = "лечить нечего"
                result["why"] = ("свежих отказов по очкам нет; аккаунт %s, состояние %s"
                                 % (state.get("email") or "—", state.get("state")))
                return result
            if hit:
                result["why"] = "%s (%s)" % (hit["why"], _fmt_ms(hit["at_ms"]))
                self.log("отказ по очкам: %s" % result["why"])

            # 1) СВЕЖИЙ АККАУНТ — основной путь (пул Кармана не жалеем:
            #    старый аккаунт с потраченными очками уже не спасти).
            fresh_why = ""
            if not extend_first:
                ok, fresh_why, account = self.acquire()
                self.log("получение свежего аккаунта: %s" % fresh_why)
                if ok:
                    ok2, why2 = self.apply(account)
                    self.log("применение входа: %s" % why2)
                    if ok2:
                        alive, why3 = self.verify()
                        self.log("проверка входа вендором: %s" % why3)
                        if alive:
                            # Бонусные очки нового аккаунта — чтобы сразу поехала работа.
                            try:
                                _ok, why4 = self.extend()
                                self.log("бонусные очки нового аккаунта: %s" % why4)
                            except Exception:  # noqa: BLE001
                                pass
                            self._save_state(switched=True)
                            result.update({
                                "ok": True, "action": "аккаунт заменён",
                                "why": ("новый аккаунт %s (%s); вход подтверждён вендором"
                                        % (account.get("email") or "?",
                                           fresh_why or "")),
                                "email": account.get("email"),
                                "karman_id": account.get("karman_id"),
                            })
                            return result
                        self.log("новый вход не подтверждён вендором (%s) — не оставляю его"
                                 % why3)
                    else:
                        self.log("вход не поставился (%s)" % why2)
                elif extend_first:
                    pass

            # 2) ЗАПАСНОЙ ПУТЬ — продление текущего аккаунта (пул не тратим).
            #    Но честно: claim может ничего не дать (дневной бонус уже забран),
            #    поэтому после него — живая проверка текущего входа.
            ok, why = self.extend()
            self.log("продление текущего аккаунта: %s (%s)" % ("ок" if ok else "нет", why))
            probe, why_probe = self.probe_current()
            self.log("живая проверка текущего аккаунта: %s (%s)" % (probe, why_probe))
            if probe == "ok":
                result.update({"ok": True,
                               "action": "продлён текущий аккаунт" if ok
                               else "текущий аккаунт жив, дневной бонус уже забран",
                               "why": why})
                self._save_state(switched=False)
                return result
            result.update({
                "ok": False, "action": "лечение не удалось",
                "why": ("свежий аккаунт: %s; продление: %s; проверка текущего: %s"
                        % (fresh_why or "не получили", why, why_probe)),
            })
            return result

    # ── состояние лайт-версии ───────────────────────────────────────────────

    def load_state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_state(self, switched: bool = False) -> None:
        data = self.load_state()
        data["pid"] = os.getpid()
        data["updated_at"] = _fmt_ms(int(time.time() * 1000))
        if switched:
            data["last_switch_ms"] = int(time.time() * 1000)
            data["last_switch_email"] = (self.read_state().get("email") or "")
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
        except OSError:
            pass

    def in_cooldown(self) -> tuple[bool, str]:
        """Мы недавно меняли аккаунт? Тогда второй раз подряд не лезем."""
        data = self.load_state()
        last = int(data.get("last_switch_ms") or 0)
        if not last:
            return False, ""
        left = COOLDOWN_SEC - (time.time() * 1000 - last) / 1000.0
        if left > 0:
            return True, "кулдаун: последняя смена %s назад (осталось %d с)" % (
                _fmt_ms(last), int(left))
        return False, ""

    # ── развод с основной версией ──────────────────────────────────────────

    def read_owner(self) -> dict:
        """Кто владеет ротацией аккаунта главного десктопа сейчас."""
        try:
            data = json.loads(self.owner_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def write_owner(self, owner: str, note: str = "") -> None:
        """Записать маркер владельца ротации (`lite` / `full`)."""
        data = {
            "owner": owner,
            "pid": os.getpid(),
            "since_ms": int(time.time() * 1000),
            "profile": str(self.profile_dir),
            "note": note,
        }
        try:
            self.owner_path.parent.mkdir(parents=True, exist_ok=True)
            self.owner_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
        except OSError:
            pass

    def clear_owner(self) -> None:
        """Снять свой маркер (файл не удаляем — «ничего не удаляем»: пишем full).

        ⚠️ PID в маркере **не пишем**: «full» без живого владельца — это обычное
        состояние по умолчанию (ротацией ведёт полная версия). Если бы мы
        оставили свой pid, то выключенная лайт-версия выглядела бы «живым
        владельцем full» и удерживала бы маркер.
        """
        data = {
            "owner": "full",
            "pid": 0,
            "since_ms": int(time.time() * 1000),
            "profile": str(self.profile_dir),
            "note": "лайт-версия выключена — ротацией владеет полная версия",
        }
        try:
            self.owner_path.parent.mkdir(parents=True, exist_ok=True)
            self.owner_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
        except OSError:
            pass

    def full_version_running(self) -> bool:
        """Жив ли демон авто-лечения основной версии.

        ⚠️ Проверка по образу командной строки: демон основной версии —
        `minimax-autheal.py`. Если он жив и маркер не говорит «лайт», то
        ротацией главного десктопа владеет полная версия, и лайт уступает.
        """
        return bool(self._autheal_processes())

    def _autheal_processes(self) -> list[str]:
        """Пути к скриптам живых демонов авто-лечения основной версии."""
        ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
              "Where-Object { $_.CommandLine -match 'minimax-autheal' } | "
              "ForEach-Object { if ($_.CommandLine -match "
              "'(\"[^\"]*minimax-autheal\\.py\"|\\S*minimax-autheal\\.py)') "
              "{ $matches[1].Trim('\"') } }")
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=25,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:  # noqa: BLE001
            return []
        return [line.strip() for line in (out.stdout or "").splitlines() if line.strip()]

    def full_version_honours_marker(self) -> bool:
        """Умеет ли **живой** демон полной версии уступать главный десктоп?

        Признак — маркер в коде демона (`minigen-account-owner.json`).
        Правка в `minimax-autheal.py` вступает в силу только после раскатки
        (`minigen_rollout.py`, по слову владельца) ⇒ на боевой машине демон
        может ещё не знать про маркер.

        ⚠️ Пока демон маркера не понимает, он будет крутить аккаунты сам, а
        лайт-версия — тоже ⇒ две смены подряд и два аккаунта из пула. Поэтому
        лайт-версия в этом случае **уступает** и честно говорит об этом.
        """
        paths: list[Path] = []
        for raw in self._autheal_processes():
            paths.append(Path(raw))
        paths.append(Path(r"C:\Users\valstan\bin\minimax-autheal.py"))
        for path in paths:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "minigen-account-owner.json" in text:
                return True
        return False

    def claim_ownership(self) -> tuple[bool, str]:
        """Взять ротацию главного десктопа на себя (поставить маркер `lite`).

        Возвращает `(взяли, пояснение)`.

        ⚠️ Маркер ставится **только** если демон полной верции либо не жив,
        либо уже умеет уступать по маркеру. Иначе обе версии меняли бы вход
        подряд и сожгли бы два аккаунта из пула — тогда маркер не пишем и
        говорим владельцу правду.
        """
        if self.full_version_running() and not self.full_version_honours_marker():
            return False, ("демон авто-лечения полной версии работает и НЕ знает про маркер "
                           "(правка не раскатана) — маркер не ставлю, чтобы обе версии "
                           "не сожгли по аккаунту из пула; раскатай правку "
                           "(minigen_rollout.py) или останови полную версию")
        self.write_owner("lite", note="обслуживание включено в окне лайт-версии")
        return True, "маркер поставлен: ротацию главного десктопа ведёт лайт-версия"

    def may_act(self) -> tuple[bool, str]:
        """Можно ли лайт-версии трогать вход главного десктопа прямо сейчас?

        Возвращает `(можно, пояснение)`.
        """
        owner = self.read_owner()
        who = str(owner.get("owner") or "")
        owner_pid = int(owner.get("pid") or 0)
        if who == "full" and owner_pid and _pid_alive(owner_pid):
            return False, ("ротацией главного десктопа владеет полная версия "
                           "(маркер, pid %s) — лайт уступает" % owner_pid)
        if who == "lite" and owner_pid and owner_pid != os.getpid() and _pid_alive(owner_pid):
            return False, ("главный десктоп уже обслуживает лайт-версия (pid %s) — "
                           "второй экземпляр не трогает вход" % owner_pid)
        if self.full_version_running():
            if not self.full_version_honours_marker():
                return False, ("демон авто-лечения полной версии работает и НЕ знает про "
                               "маркер (правка не раскатана) — лайт уступает, чтобы не сжечь "
                               "два аккаунта из пула; раскатай правку или останови полную версию")
            if who != "lite":
                return False, ("работает демон авто-лечения полной версии — лайт уступает; "
                               "чтобы включить лайт, выключи полную (или переключи режим)")
        return True, "можно"

    @contextlib.contextmanager
    def switch_lock(self, timeout: float = LOCK_WAIT_SEC,
                    stale: float = LOCK_STALE_SEC) -> Iterator[bool]:
        """Лок критической секции «взяли аккаунт → поставили».

        Лок — обычный файл, взятый эксклюзивно (`O_CREAT|O_EXCL`): две версии
        не могут держать его одновременно. Зависший лок снимается по времени
        (`stale`).

        Внутри — **единственное место**, где меняется вход профиля.
        """
        self.switch_lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + timeout
        got = False
        while time.time() < deadline:
            try:
                fd = os.open(str(self.switch_lock_path),
                             os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, json.dumps(
                        {"pid": os.getpid(), "at": time.time()}).encode("utf-8"))
                finally:
                    os.close(fd)
                got = True
                break
            except FileExistsError:
                # зависший лок — снимаем по времени
                try:
                    age = time.time() - self.switch_lock_path.stat().st_mtime
                    if age > stale:
                        self.switch_lock_path.unlink(missing_ok=True)
                        continue
                except OSError:
                    continue
                time.sleep(1.0)
            except OSError:
                time.sleep(1.0)
        if not got:
            self.log("лок смены занят другим процессом — ждать не буду")
        try:
            yield got
        finally:
            if got:
                try:
                    self.switch_lock_path.unlink(missing_ok=True)
                except OSError:
                    pass


# ────────────────────────────────────────────────────────── готовый экземпляр

def core(profile_dir: Path | str | None = None, **kwargs: Any) -> LiteCore:
    """Готовое ядро для десктопа по умолчанию."""
    return LiteCore(profile_dir=profile_dir, **kwargs)


# ────────────────────────────────────────────────────────────────────── CLI

def _cmd_status(core: LiteCore, args: argparse.Namespace) -> int:
    st = core.read_state()
    print("Профиль по умолчанию: %s (%s)" % (
        st["profile"], "есть" if st["exists"] else "НЕТ КАТАЛОГА"))
    print("  аккаунт      : %s" % (st.get("email") or "—"))
    print("  karman id    : %s" % (st.get("karman_id") or "—"))
    print("  состояние    : %s" % st.get("state"))
    print("  приложение   : %s" % st.get("app_status"))
    print("  поколение    : %s" % st.get("generation"))
    print("  токен до     : %s" % (_fmt_ms(st["expires_at_ms"]) if st.get("expires_at_ms") else "—"))
    print("  установлен   : %s" % (_fmt_ms(st["installed_at_ms"]) if st.get("installed_at_ms") else "—"))
    print("  очки сегодня : %s (забрано: %s)" % (
        st.get("points_today"), st.get("claimed_today")))
    print("  refresh      : %s" % ("есть" if st.get("has_refresh") else "нет"))
    hit = core.detect_exhaustion()
    print("  отказ по очкам: %s" % (hit["why"] if hit else "свежих нет"))
    owner = core.read_owner()
    print("  маркер прав  : %s" % (owner or "нет"))
    may, why = core.may_act()
    print("  лайт может   : %s (%s)" % ("да" if may else "нет", why))
    return 0


def _cmd_probe(core: LiteCore, args: argparse.Namespace) -> int:
    """Безопасная проба: всё читаем, ничего не меняем и не берём из пула."""
    print("Проба (ничего не меняется, аккаунт из пула НЕ берётся)")
    st = core.read_state()
    print("  1. профиль   : %s — %s" % (
        st["profile"], "виден" if st["exists"] else "НЕТ"))
    print("  2. аккаунт   : %s (karman %s), состояние входа: %s" % (
        st.get("email") or "—", st.get("karman_id") or "—", st.get("state")))
    print("  3. приложение: %s, поколение %s, refresh %s" % (
        st.get("app_status"), st.get("generation"),
        "есть" if st.get("has_refresh") else "нет"))
    alive, why = core.verify()
    print("  4. вендор    : %s" % ("токен жив — " + why if alive else "токен не отвечает — " + why))
    hit = core.detect_exhaustion()
    print("  5. отказ     : %s" % (hit["why"] if hit else "свежих отказов по очкам нет"))
    may, why2 = core.may_act()
    print("  6. развод    : %s (%s)" % ("лайт может действовать" if may else "лайт уступает", why2))
    print("  7. план      : %s" % (
        "сейчас менять нечего — ждём отказа по очкам" if not hit
        else "отказ есть ⇒ взять аккаунт у Кармана → поставить вход → проверить"))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="МиниГен — лайт-версия (обслуживание входа)")
    ap.add_argument("--profile", default="", help="профиль десктопа по умолчанию")
    ap.add_argument("--switch", default="", help="путь к minimax-switch.py")
    ap.add_argument("--state-dir", default="", help="папка состояния")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("status", help="показать состояние профиля")
    p.set_defaults(func=_cmd_status)

    p = sub.add_parser("probe", help="безопасная проба (ничего не меняется)")
    p.set_defaults(func=_cmd_probe)

    p = sub.add_parser("renew", help="один проход обслуживания")
    p.add_argument("--force", action="store_true", help="сменить аккаунт даже без отказа")
    p.add_argument("--no-extend", action="store_true", help="не пытаться продлить")
    p.set_defaults(func=_cmd_renew)

    p = sub.add_parser("owner", help="кто владеет ротацией (lite/full)")
    p.add_argument("owner", nargs="?", default="", choices=["", "lite", "full"])
    p.set_defaults(func=_cmd_owner)

    args = ap.parse_args(argv)
    if not getattr(args, "func", None):
        args = ap.parse_args((argv or []) + ["status"])
    core = LiteCore(profile_dir=args.profile or None,
                    state_dir=args.state_dir or None,
                    switch_path=args.switch or None,
                    log=lambda m: print("  · %s" % m))
    return args.func(core, args)


def _cmd_renew(core: LiteCore, args: argparse.Namespace) -> int:
    may, why = core.may_act()
    if not may and not args.force:
        print("Лайт-версия уступает: %s" % why)
        return 0
    res = core.renew(force=args.force, extend_first=not args.no_extend)
    print("Итог: %s — %s" % (res.get("action"), res.get("why")))
    return 0 if res.get("ok") else 1


def _cmd_owner(core: LiteCore, args: argparse.Namespace) -> int:
    if not args.owner:
        print(json.dumps(core.read_owner(), ensure_ascii=False, indent=2))
        return 0
    core.write_owner(args.owner, note="выставлено вручную")
    print("Маркер: %s" % args.owner)
    return 0


if __name__ == "__main__":
    sys.exit(main())
