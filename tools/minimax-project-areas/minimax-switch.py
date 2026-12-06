#!/usr/bin/env python3
"""minimax-switch — автосмена аккаунта MiniMax в областях PC79.

Зачем. Ручная смена аккаунта в запущенном MiniMax Code — это logout → login →
браузер → кнопки. А рантайм MiniMax Code берёт токен **из стора области**, и
ключ записи выводится из **абсолютного пути** каталога `auth`:

    com.minimax.mcode.oauth.prod.en\\0<base64url(sha256(<area>/auth + "\\0" + "mcode-public"))>

Значит «сменить аккаунт» = положить в стор области запись с токеном нужного
аккаунта, пересчитав ключ под путь этой области. Путь области не меняется →
сессии, настройки и контекст CLI остаются прежними, меняется только вход.

Рецепт взят у проектов (Сарафан, ADR-0017 + `modules/minimax_engine.py`,
`materialize_leased_profile`): рантайм требует в записи поля `generation` и
`loginEpoch` — без них CLI отвергает запись («stored OAuth credential record is
invalid»).

Правила, которые скрипт соблюдает сам:
  * **одна копия авторизации** — refresh-токен у MiniMax одноразовый, две копии
    одной авторизации делят его и ломают друг друга ([G623]);
  * **бэкап стора** перед любой записью;
  * **никаких секретов в выводе** — только метаданные;
  * **панель — источник истины** по очкам: `signin/status?timezone_id=Europe/Moscow`;
  * **тихий ремонт — только незапущенные области**: у работающей области вход
    трогать нельзя (владелец сказал: «тихо, но только незапущенные»).

Запуск:
    python minimax-switch.py areas
    python minimax-switch.py areas --json
    python minimax-switch.py best
    python minimax-switch.py accounts --json
    python minimax-switch.py move p-gonba p-brain --apply
    python minimax-switch.py install p-brain --pair pair.json --apply
    python minimax-switch.py pull  p-brain --apply          # access-токен от КАРМАНА (одна отдача, ничего не возвращаем)
    python minimax-switch.py repair --apply                  # тихий ремонт незапущенных
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sqlite3
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Время программы — везде Москва, Россия (UTC+3) (заказ владельца 24.11).
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import minigen_time as mtime  # noqa: E402

AREAS_ROOT = Path(os.environ.get("MINIMAX_AREAS_ROOT", r"C:\Users\valstan\.minimax-areas"))
#: **Главный десктоп** — окно владельца (не область: свой каталог данных, запуск
#: без `--user-data-dir`). Заказ владельца 05.12.2026: МиниГен обслуживает и его
#: — берёт аккаунт у КАРМАНА, ставит вход, переавторизовывает. Имя «main»
#: принимается в командах (`pull main --apply`) рядом с именами областей.
MAIN_DIR = Path(os.environ.get("MINIMAX_MAIN_DIR") or (Path.home() / ".minimax"))
MAIN_SLUG = "main"
MAIN_PROJECT = "brain_matrica"
PROJECTS_JSON = Path(os.environ.get("MINIMAX_PROJECTS_JSON", r"C:\Users\valstan\bin\mcode-project-areas.json"))
SECRETS_ENV = Path(os.environ.get("MINIMAX_SECRETS_ENV", str(Path.home() / ".brain_matrica" / "secrets.env")))

# Вывод — всегда UTF-8 (G632). Иначе Windows отдаёт в трубу cp1251: панель читает
# вывод как UTF-8 → кракозябры в статусах, а на символе «⚠» печать падает с
# UnicodeEncodeError и команда не отрабатывает (тихий ремонт без нового входа).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — старый Python без reconfigure
        pass

STORE_REL = Path("auth") / "prod" / "en" / "mcode-public" / "auth.json"
META_NAME = "profile.json"
KEY_PREFIX = "com.minimax.mcode.oauth.prod.en"
CLIENT_ID = "mcode-public"
SCOPES = ["agent.default"]
AUDIENCE = "agent-backend"
PANEL_BASE = "https://agent.minimax.io/minimax-cloud/api/v1/signin"
SIGNIN_TZ = "Europe%2FMoscow"
DEFAULT_TTL_MS = 8 * 60 * 60 * 1000
# Минимальный остаток жизни access-токена, который мы вообще ставим в область.
# 17.11 КАРМАН отдал аккаунт, у которого access жил 9 минут: десктоп его
# отверг и стёр запись входа, область осталась незалогиненной. Такой не ставим.
MIN_TOKEN_LIFE_MIN = 30

SSL_CTX = ssl.create_default_context()


# ────────────────────────────── хранилище ──────────────────────────────

APP_STATE_REL = Path("auth") / "prod" / "en" / "mcode-public" / "auth-state.json"


def read_app_state(area: Path) -> dict:
    """Состояние авторизации по мнению САМОГО приложения MiniMax Code.

    Это единственный источник про «вышел из аккаунта»: после выхода приложение
    пишет сюда `status: "logout_pending"` (или "none"), хотя access-токен в сторе
    ещё живой и на панель MiniMax отвечает. Поэтому «жив» = приложение считает
    себя вошедшим **И** токен отвечает.
    """
    p = area / APP_STATE_REL
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_app_state(area: Path, generation: int, expires_at_ms: int) -> None:
    """Перевести состояние приложения в «вошёл» — иначе перезапущенный десктоп
    продолжит считать себя вышедшим из аккаунта, даже с новым токеном в сторе."""
    p = area / APP_STATE_REL
    data = read_app_state(area) or {}
    data.update({
        "schemaVersion": 2,
        "status": "authenticated",
        "storeKind": "file",
        "clientId": CLIENT_ID,
        "scopes": list(SCOPES),
        "audience": AUDIENCE,
        "buildEnv": "prod",
        "region": "en",
        "generation": int(generation),
        "expiresAtMs": int(expires_at_ms),
    })
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


def store_path(area: Path) -> Path:
    return area / STORE_REL


def auth_home(area: Path) -> Path:
    return (area / "auth").resolve()


def store_key(area: Path) -> str:
    digest = hashlib.sha256(("%s\0%s" % (str(auth_home(area)), CLIENT_ID)).encode("utf-8")).digest()
    suffix = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return "%s\0%s" % (KEY_PREFIX, suffix)


def read_store(area: Path) -> dict:
    p = store_path(area)
    if not p.exists():
        return {"schemaVersion": 1, "records": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schemaVersion": 1, "records": {}}
    if not isinstance(data.get("records"), dict):
        data["records"] = {}
    return data


def write_store(area: Path, store: dict) -> Path:
    p = store_path(area)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        shutil.copy2(p, p.with_suffix(p.suffix + ".bak-%s" % time.strftime("%Y%m%d-%H%M%S")))
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return p


def read_meta(area: Path) -> dict:
    p = area / META_NAME
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_meta(area: Path, email: str = "", karman_id=None) -> None:
    p = area / META_NAME
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    if email:
        data["email"] = email
    if karman_id is not None:
        data["karman_account_id"] = int(karman_id)
    data["project"] = area_project(area)
    # ⚠️ **Время смены входа** (29.11, разбор чужого опыта про «бесшовную
    # смену аккаунта»): сторож сессий по нему отличает смерть, случившуюся
    # из-за **этой** смены, от смерти, пришедшей после **следующей** подмены
    # (у каждой смерти своё временное окно).
    data["switched_at_ms"] = int(time.time() * 1000)
    data["updated_at"] = mtime.fmt_now("%Y-%m-%dT%H:%M:%S")
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# ────────────────────────────── панель MiniMax ──────────────────────────────

def panel(token: str, action: str = "status") -> tuple:
    url = "%s/%s?timezone_id=%s" % (PANEL_BASE, action, SIGNIN_TZ)
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
    try:
        # 8 с, а не 25: вендор обычно отвечает за секунду, а «не отвечает» в
        # панели нам и так означает «токен мёртв» — ждать дольше бессмысленно,
        # из-за этих ожиданий страница панели висела по минуте (15.11).
        with _open_direct_then_proxy(req, timeout=8) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, {}
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}


def today_cell(payload: dict) -> dict:
    days = ((payload.get("data") or {}).get("days")) or []
    for d in days:
        if d.get("is_today"):
            return d
    return {}


def next_points(payload: dict) -> int:
    """Очки ближайшей активации (по панели): сегодняшняя клетка, если не забрана."""
    today = today_cell(payload)
    if today and not claimed(today):
        return int(today.get("points") or 400)
    days = ((payload.get("data") or {}).get("days")) or []
    no = int(today.get("day_no") or 1)
    future = [d for d in days if int(d.get("day_no") or 0) > no and d.get("status") != 3]
    if not future:
        return 0
    return int(min(future, key=lambda d: int(d.get("day_no") or 0)).get("points") or 400)


def claimed(cell: dict) -> bool:
    return int(cell.get("status") or 0) in (2, 3)


# ────────────────────────────── области ──────────────────────────────

def area_titles() -> dict:
    try:
        data = json.loads(PROJECTS_JSON.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    titles = {p["slug"]: p.get("title", p["slug"]) for p in data.get("projects", [])}
    titles.setdefault(MAIN_SLUG, "МОЗГ (главный десктоп)")
    return titles


def resolve_area(name: str) -> Path:
    """Имя области → её каталог данных.

    ⚠️ Принимаются: `p-<slug>` (область), `main` (главный десктоп) и
    **абсолютный путь** (главный десктоп лежит вне `AREAS_ROOT`, и его нельзя
    назвать `p-...`: такого каталога в `AREAS_ROOT` нет).
    """
    raw = str(name or "").strip()
    if not raw:
        return AREAS_ROOT / raw
    if raw == MAIN_SLUG:
        return MAIN_DIR
    cand = Path(raw)
    if cand.is_absolute():
        return cand
    return AREAS_ROOT / raw


def is_main_area(area: Path) -> bool:
    """Это главный десктоп, а не область?"""
    try:
        return Path(area).resolve() == MAIN_DIR.resolve()
    except OSError:
        return Path(area).name == MAIN_DIR.name


def list_areas() -> list:
    out = []
    if AREAS_ROOT.exists():
        for area in sorted(AREAS_ROOT.iterdir()):
            if area.is_dir() and store_path(area).exists():
                out.append(area)
    # ⚠️ Главный десктоп — не область (лежит вне AREAS_ROOT), но он тоже
    # обслуживается ⇒ в инвентаре он должен быть, иначе «кто занял этот
    # токен» его не увидит.
    if MAIN_DIR.is_dir() and store_path(MAIN_DIR).exists() and MAIN_DIR not in out:
        out.append(MAIN_DIR)
    return out


_RUNNING_CACHE = {"ts": 0.0, "set": set()}


def running_areas() -> set:
    """Области, в которых сейчас запущен MiniMax Code (по --user-data-dir)."""
    now = time.time()
    if now - _RUNNING_CACHE["ts"] < 5:
        return _RUNNING_CACHE["set"]
    ps = (
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'minimax-areas' } | "
        "ForEach-Object { if ($_.CommandLine -match 'minimax-areas\\\\([A-Za-z0-9_-]+)') { $matches[1] } } | "
        "Sort-Object -Unique"
    )
    found = set()
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=25,
            # ⚠️ CREATE_NO_WINDOW обязателен: вызывающий демон идёт
            # отсоединённо (консоли у него нет), а дочерний powershell без
            # этого флага получает свою консоль — на экране мигает окно (23.11).
            # Эту проверку зовёт сторож сессий каждые ~10 с — то есть окно
            # мигало постоянно.
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in (out.stdout or "").splitlines():
            line = line.strip()
            if line:
                found.add(line)
    except Exception:  # noqa: BLE001
        pass
    # ⚠️ Главный десктоп: у него нет `--user-data-dir` с `minimax-areas`, он
    # запускается обычным способом ⇒ в список областей по процессам он не
    # попадает. Добавляем по имени его каталога данных (`.minimax`), чтобы
    # «работает» означало и его.
    if _main_desktop_alive():
        found.add(MAIN_DIR.name)
    _RUNNING_CACHE["ts"] = now
    _RUNNING_CACHE["set"] = found
    return found


def _main_desktop_alive() -> bool:
    """Жив ли главный десктоп (окно владельца) — без импорта ядра МиниГена."""
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='MiniMax Code.exe'\" | "
        "Where-Object { $_.CommandLine -and $_.CommandLine -notmatch 'minimax-areas' } | "
        "ForEach-Object { $_.ProcessId }"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:  # noqa: BLE001
        return False
    for line in (out.stdout or "").splitlines():
        if line.strip().isdigit():
            return True
    return False


def live_record(area: Path):
    """Живая запись области: та, чей accessToken отвечает панели."""
    store = read_store(area)
    records = store.get("records") or {}
    if not records:
        return None, None
    own = records.get(store_key(area))
    candidates = [own] if own else []
    candidates += [r for k, r in records.items() if k != store_key(area)]
    # Больше трёх записей не перебираем: каждая — запрос к вендору с таймаутом,
    # и площадь «истёкших» записей делала опрос области в разы дольше.
    candidates = candidates[:3]
    for rec in candidates:
        if not isinstance(rec, dict):
            continue
        tok = rec.get("accessToken") or ""
        if not tok:
            continue
        status, payload = panel(tok)
        if status == 200 and (payload.get("base_resp") or {}).get("status_code") == 0:
            return rec, payload
    return (own or next(iter(records.values()))), None


def account_state(area: Path, running: set = None) -> dict:
    running = running if running is not None else running_areas()
    rec, payload = live_record(area)
    meta = read_meta(area)
    app = read_app_state(area)
    app_status = app.get("status") or ""
    # ⚠️ Главный десктоп: имя каталога данных у него `.minimax`, а не `p-...`
    # ⇒ для отчётов и панели у него своё имя — `main`.
    slug = MAIN_SLUG if is_main_area(area) else area.name.replace("p-", "")
    st = {
        "area": area.name,
        "slug": slug,
        "title": area_titles().get(slug, slug),
        "running": area.name in running,
        "has_record": rec is not None,
        "app_status": app_status or "нет файла",
        "app_generation": app.get("generation"),
    }
    if rec:
        st["has_refresh"] = bool(rec.get("refreshToken"))
        st["expires_at"] = rec.get("expiresAtMs")
    st["email"] = meta.get("email") or (rec or {}).get("email") or ""
    st["karman_id"] = meta.get("karman_account_id")

    # «Жив» = приложение считает себя вошедшим И токен отвечает.
    # Приложение — источник истины про выход из аккаунта: после logout оно
    # пишет status=logout_pending, хотя access ещё отвечает.
    if app_status and app_status != "authenticated":
        if app_status == "authorizing":
            st["state"] = "вход в процессе"
        elif app_status == "lease-expired":
            st["state"] = "код входа протух"
        else:
            st["state"] = "вышел из аккаунта"
    elif payload is None:
        st["state"] = "нет входа" if rec is None else "токен не отвечает"
    else:
        st["state"] = "жив"

    st["live"] = st["state"] == "жив"
    st["authorizing"] = app_status == "authorizing"
    if payload is not None:
        cell = today_cell(payload)
        st["day_no"] = cell.get("day_no")
        st["points_today"] = cell.get("points")
        st["claimed_today"] = claimed(cell)
        st["next_points"] = next_points(payload)
    # «Сломан» = нужен новый вход. Во время входа по коду (authorizing) — не ломаем.
    st["broken"] = (not st["live"]) and (not st["authorizing"])
    st["orphan"] = st["broken"] and (not st["running"])
    return st


def find_areas_with_token(token: str) -> list:
    hits = []
    if not token:
        return hits
    for area in list_areas():
        for rec in (read_store(area).get("records") or {}).values():
            if isinstance(rec, dict) and rec.get("accessToken") == token:
                hits.append(area.name)
                break
    return hits


# ──────────────────────── ротация по своим областям (для своих областей) ────────────────────────

#: Сколько минут область считается «занятой» (в ней шла работа).
DONOR_BUSY_MIN = 15


def area_busy(area: Path, minutes: int = DONOR_BUSY_MIN) -> bool:
    """Шла ли в области работа **недавно**.

    ⚠️ Аккаунт нельзя забирать из области, где владелец **сейчас работает**:
    подмена входа там оборвала бы чужую работу на полуслове.

    ⚠️ **Базу прочитать не удалось ⇒ считаем область занятой.** Иначе область с
    повреждённой (или занятой) базой выглядела бы «свободной», и её вход
    забрали бы — хозяин узнал бы об этом уже по оборванной нитке.
    """
    db = area / "v2" / "sqlite" / "runtime-state.sqlite"
    if not db.is_file():
        # Базы нет ⇒ нить в области не запускалась ⇒ область свободна.
        return False
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=5)
    except sqlite3.Error:
        return True
    try:
        row = con.execute(
            "select max(updated_at_ms) from local_runtime_sessions "
            "where coalesce(archived,0)=0").fetchone()
    except sqlite3.Error:
        return True
    finally:
        con.close()
    last = int((row[0] if row else 0) or 0)
    if not last:
        return False
    return (time.time() * 1000 - last) < minutes * 60 * 1000


def donor_areas(target: Path, running: set = None) -> list:
    """Области-доноры: где есть **живой аккаунт**, который можно отдать.

    ⚠️ Правила донора (строгие — аккаунт это вход владельца):
    - это **не** целевая область;
    - в области **не запущен** десктоп (владелец там не работает);
    - в области **недавно не было работы** (не забираем вход из-под нитки);
    - аккаунт **живой** — отвечает панели вендора.

    ⚠️ Это **последний довод**, а не первый: свой аккаунт — вход владельца.
    Сначала — пул КАРМАНА; сюда доходим, только когда пул недоступен.
    """
    running = running if running is not None else running_areas()
    out = []
    for area in list_areas():
        if area.name == target.name:
            continue
        # ⚠️ Главный десктоп — **окно владельца**: его вход не отдают **никогда**.
        # Он запускается без `--user-data-dir` в `.minimax-areas`, поэтому
        # `running_areas()` его не видит — а без этой проверки «своя ротация»
        # забрала бы вход у окна, где владелец работает (живой случай
        # 06.12.2026: приёмка `test_switch_rotate.py` — «аккаунт взят из
        # .minimax»).
        if is_main_area(area):
            continue
        if area.name in running:
            continue
        if area_busy(area):
            continue
        rec, payload = live_record(area)
        if not rec or not rec.get("accessToken"):
            continue
        out.append((area, rec, payload))
    return out


def remove_record(area: Path, access: str) -> None:
    """Убрать запись аккаунта из области (после переноса)."""
    store = read_store(area)
    records = store.get("records") or {}
    store["records"] = {k: v for k, v in records.items()
                        if not (isinstance(v, dict) and v.get("accessToken") == access)}
    write_store(area, store)


def rotate_from_donor(target: Path, donor: Path = None, running: set = None) -> tuple:
    """Переставить живой аккаунт из области-донора в целевую область.

    ⚠️ **Бесшовно**: `install_pair` сохраняет `loginEpoch` целевой области
    (29.11, разбор чужого опыта «бесшовной смены аккаунта», подтверждён по
    бандлу нашего же приложения) ⇒ уже открытый десктоп подхватывает новый
    вход **на следующем запросе** — перезапускать окно не нужно.

    ⚠️ **Одна копия авторизации** ([G623]): refresh-токен одноразовый, две
    копии делят его и ломают друг друга. Поэтому:
    - refresh **настоящий** ⇒ это **перенос**: запись донора убираем;
    - refresh — **заглушка** (`stub-…`, а у Кармана он и такой) ⇒ делить
      можно: продлевать вход нечем, конфликта не будет.

    Возвращает (ok, описание).
    """
    if donor is not None:
        rec, payload = live_record(donor)
        donors = [(donor, rec, payload)] if rec else []
    else:
        donors = donor_areas(target, running)
    if not donors:
        return False, "нет свободного аккаунта в своих областях"
    for area, rec, _payload in donors:
        access = str(rec.get("accessToken") or "")
        refresh = str(rec.get("refreshToken") or "")
        if not access:
            continue
        stub = refresh.startswith("stub-")
        meta = read_meta(area)
        email = str(rec.get("email") or meta.get("email") or "")
        karman_id = meta.get("karman_account_id")
        ok = install_pair(target, access, "" if stub else refresh,
                          rec.get("expiresAtMs"), email, karman_id)
        if not ok:
            continue
        if stub:
            return True, ("аккаунт взят из %s (refresh — заглушка, копия безопасна)"
                          % area.name)
        remove_record(area, access)
        return True, ("аккаунт перенесён из %s (refresh одноразовый — копия у "
                      "донора убрана)" % area.name)
    return False, "ни один донор не подошёл"


# ────────────────────────────── Карман ──────────────────────────────

def secrets() -> dict:
    out = {}
    try:
        for line in SECRETS_ENV.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip().strip('"').strip("'")
    except (OSError, ValueError):
        pass
    return out


def karman_base() -> str:
    return (os.environ.get("KARMAN_VAULT_URL") or os.environ.get("VAULT_URL")
            or secrets().get("PROMPTS_URL") or "").rstrip("/")


def karman_token() -> str:
    return os.environ.get("KARMAN_ROOM_TOKEN") or secrets().get("SECRETS_TOKEN") or ""


# ────────────────────────── соединение мимо прокси ──────────────────────────
#
# На машине владельца стоит локальный прокси (FlyFrogHapp/xray: SOCKS 10808,
# HTTP 10809), и весь python-код по умолчанию идёт в него через переменные
# окружения (HTTPS_PROXY=http://127.0.0.1:10809).
#
# ЧТО БЫЛО 21.11, 19:26–20:11 МСК: HTTP-порт прокси (10809) перестал слушать
# (SOCKS 10808 — слушал). Весь python-код получал «connection refused» — и НИ
# ОДИН запрос ни до КАРМАНА, ни до вендора не доходил. Лечащий писал в журнал
# «аккаунт не получен (пул Кармана пуст или отказ)»: витрина врала — пул был
# ни при чём, запрос не уходил вообще. И area-сессии падали с «insufficient
# balance» не потому, что очек нет, а потому, что новый аккаунт не доехал.
#
# Проверено 21.11: и КАРМАН (свой бокс), и панель вендора (agent.minimax.io)
# ДОСТУПНЫ НАПРЯМУЮ — прокси им не нужен. Поэтому: сначала напрямую
# (ProxyHandler({})), и только если прямо не вышло — через прокси (на случай,
# если прямой маршрут когда-нибудь перекроют).
def _direct_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=SSL_CTX),
    )


def _proxy_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=SSL_CTX))


def _open_direct_then_proxy(req, timeout: int = 30):
    """Открыть соединение: сначала напрямую, при сетевой ошибке — через прокси."""
    problems = []
    for opener in (_direct_opener(), _proxy_opener()):
        try:
            return opener.open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise  # ответ сервера (401/403/429) — это не сеть, показываем как есть
        except Exception as exc:  # noqa: BLE001
            problems.append("%s: %s" % (type(exc).__name__, str(exc)[:120]))
    raise urllib.error.URLError("; ".join(problems))


def karman_available(project: str = "", area: str = "") -> tuple:
    """GET /api/minimax/accounts/available — отдаёт аккаунт вместе с парой (разово).

    Проект передаём ЗАГОЛОВКОМ (X-MiniMax-Project / X-MiniMax-Area): заголовок не
    проходит через валидацию тела, а значит не может обернуться 400 — а 400 на
    выдаче токена стоит нам нового входа в браузере.

    **Класс очков мы не задаём** (ответ Кармана, 15.11): выбор делает он сам, по
    комнате потребителя — наша комната `brain` получает тысячные первыми,
    `setka` — четырёхсоткие; нужного класса не осталось — отдаёт оставшиеся.
    Параметра `?tier=` в его живом роуте нет, и лишний вопрос в запросе только
    рискует 400 на выдаче токена. Заголовки оставляем — они идут в его аудит.
    """
    base, token = karman_base(), karman_token()
    if not base or not token:
        return 0, {"error": "нет адреса КАРМАНА или room-токена"}
    url = "%s/api/minimax/accounts/available" % base
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    if project:
        headers["X-MiniMax-Project"] = project
    if area:
        headers["X-MiniMax-Area"] = area
    req = urllib.request.Request(url, headers=headers)
    try:
        with _open_direct_then_proxy(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            body = {}
        return exc.code, body
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}


def karman_note_activation(email: str, account_id=None, activation_index=None,
                           project: str = "", area: str = "", points=None) -> tuple:
    """Сообщить Карману, какой аккаунт мы активировали — БЕЗ токенов.

    Граница ответственности (решение владельца 15.11): панель только **просит**
    токен, **получает** его и **использует** для активации десктопа. Учёт,
    статистика, ротация и выдача — зона Кармана; токены туда не возвращаются
    (Карман ответил: «никаких refresh, работаем на access до отказа»).

    `activation_index` и `points` — **показание с панели MiniMax** (клетка дня и
    её номинальные очки), а не наша оценка: остаток очков MiniMax не отдаёт,
    но клетку и её номинал видно в его же `signin/status`. Это и есть второе,
    независимое показание для прогноза Кармана.

    Возвращает **(ok, причина)**. Причина нужна с 18.11: Карман отвечает 404
    «Активация за сегодня не найдена — мы его не выдавали» на аккаунты,
    выданные НЕ сегодня. Это не сбой, а «докладывать нечего» — такой отказ
    не должен повторяться каждую минуту и засорять журнал.
    """
    base, token = karman_base(), karman_token()
    if not base or not token or not email:
        return False, "нет адреса КАРМАНА, room-токена или почты"
    body = {"email": email}
    if account_id is not None:
        body["account_id"] = account_id
    if activation_index:
        body["activation_index"] = activation_index
    if points:
        body["points"] = points
    data = json.dumps(body).encode("utf-8")
    headers = {"Authorization": "Bearer " + token, "Content-Type": "application/json",
               "Accept": "application/json"}
    if project:
        headers["X-MiniMax-Project"] = project
    if area:
        headers["X-MiniMax-Area"] = area
    req = urllib.request.Request("%s/api/minimax/activations" % base, data=data, method="POST",
                                 headers=headers)
    try:
        with _open_direct_then_proxy(req, timeout=30) as resp:
            return (200 <= resp.status < 300), "HTTP %s" % resp.status
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
        except Exception:  # noqa: BLE001
            payload = {}
        why = payload.get("error") if isinstance(payload, dict) else None
        return False, "HTTP %s: %s" % (exc.code, why or "")
    except Exception as exc:  # noqa: BLE001
        return False, "%s: %s" % (type(exc).__name__, str(exc)[:160])


_KARMAN_PROJECT_CACHE = {"ts": 0.0, "map": {}}


def karman_projects() -> dict:
    """Область → имя раздела проекта в КАРМАНе (из mcode-project-areas.json).

    Канон имён разделов — `brain_matrica/docs/PROJECT_NAMES.md`. Имя едет в
    Карман заголовком `X-MiniMax-Project`, и по нему идёт статистика расхода
    по проектам, а не «всё на brain».
    """
    now = time.time()
    if now - _KARMAN_PROJECT_CACHE["ts"] < 30:
        return _KARMAN_PROJECT_CACHE["map"]
    out = {}
    try:
        data = json.loads(PROJECTS_JSON.read_text(encoding="utf-8"))
        for p in data.get("projects", []):
            slug = p.get("slug")
            if slug:
                out[slug] = p.get("karman") or slug
    except (OSError, ValueError):
        out = {}
    _KARMAN_PROJECT_CACHE["ts"] = now
    _KARMAN_PROJECT_CACHE["map"] = out
    return out


def area_project(area: Path) -> str:
    """Имя проекта (раздел в КАРМАНе) по области: p-vmalmyzhe → vMalmyzhe.

    Раньше здесь было отрезание префикса `p-` (p-brain → brain) — из-за
    этого Карман видел все расходы под одним проектом. Теперь имя раздела
    берётся из конфига областей, и у каждого проекта оно своё.

    ⚠️ Главный десктоп — не область: его раздел в КАРМАНе (`brain_matrica`,
    «Мозг»), иначе расход по главному окну шёл бы в чужой проект.
    """
    if is_main_area(area):
        return MAIN_PROJECT
    slug = area.name[2:] if area.name.startswith("p-") else area.name
    return karman_projects().get(slug, slug)


# ────────────────────────────── команды ──────────────────────────────

def build_record(access: str, refresh: str, expires_ms, previous: dict, email: str = "",
                 generation=None) -> dict:
    """Запись токен-стора для рантайма MiniMax Code.

    ВАЖНО: рантайм **требует** непустой `refresh_token` в записи — без него он
    считает запись битой и отказывается работать вовсе («The stored OAuth
    credential record is invalid»). Если Карман настоящий refresh не прислал
    (он говорит, что ему хватает access), кладём **заглушку**: работает access,
    продлить вход ею нельзя — по истечении срока берём следующий аккаунт
    (так же поступает Сарафан, см. «Телефон» от 14.11).
    """
    rec = {
        "schemaVersion": 1,
        "accessToken": access,
        "tokenType": "Bearer",
        "clientId": CLIENT_ID,
        "scopes": list(SCOPES),
        "audience": AUDIENCE,
        "expiresAtMs": int(expires_ms or (time.time() * 1000 + DEFAULT_TTL_MS)),
        "generation": int(generation if generation is not None
                           else ((previous or {}).get("generation") or 1)),
        # ⚠️ **`loginEpoch` при подмене СОХРАНЯЕТСЯ** (29.11, разбор чужого
        # опыта «бесшовной смены аккаунта» — и подтверждён по бандлу нашего
        # же приложения: `hasLoginChanged(auth, loginEpoch)` сверяет эпоху на
        # **каждом** запросе и при расхождении отдаёт локальный 401
        # «Authentication session changed.» (десктоп: 50112) ⇒ умирают идущий
        # turn, субагенты и всё, что поднято после подмены. А токен
        # подставляется на каждый запрос (`tokenForLogin`) ⇒ при прежней эпохе
        # следующий запрос просто несёт токен **нового** аккаунта, и работа
        # продолжается.
        # Раньше здесь был новый `uuid4()` ⇒ подмена = перелогин ⇒ работа
        # вставала, и её поднимал сторож сессий. Теперь подмена **живая**.
        # Новую эпоху заводим только когда прежней нет (первая установка).
        "loginEpoch": str((previous or {}).get("loginEpoch") or uuid.uuid4()),
    }
    if refresh:
        rec["refreshToken"] = refresh
    else:
        # заглушка: рантайму нужно непустое значение, чтобы принять запись
        rec["refreshToken"] = "stub-" + uuid.uuid4().hex + uuid.uuid4().hex
    if email:
        rec["email"] = email
    return rec


def install_pair(area: Path, access: str, refresh: str, expires_ms, email: str = "",
                 karman_id=None) -> bool:
    store = read_store(area)
    previous = (store.get("records") or {}).get(store_key(area)) or {}
    app = read_app_state(area)
    # ⚠️ **Сначала проверить токен, потом записывать** (29.11, чужой опыт
    # «бесшовной смены аккаунта»): подменить заведомо мёртвый токен нельзя —
    # область останется без живого входа, и лечить придётся отдельно. Раньше
    # проверка шла **после** записи ⇒ мёртвый токен успевал встать.
    status, payload = panel(access)
    alive = status == 200 and (payload.get("base_resp") or {}).get("status_code") == 0
    if not alive:
        print("  токен не отвечает панели (%s) — не записываю: область остаётся "
              "на прежнем входе" % status, file=sys.stderr)
        return False
    # Новая авторизация = новый вход: поколение выше всего, что видели и стор,
    # и приложение (иначе оно может считать запись устаревшей).
    gen = max(int(previous.get("generation") or 0), int(app.get("generation") or 0)) + 1
    record = build_record(access, refresh, expires_ms, previous, email, generation=gen)
    write_store(area, {"schemaVersion": 1, "records": {store_key(area): record}})
    # Состояние приложения тоже — иначе перезапущенный десктоп продолжит
    # считать себя вышедшим из аккаунта, даже с новым токеном в сторе.
    write_app_state(area, record["generation"], record["expiresAtMs"])
    if email or karman_id is not None:
        write_meta(area, email=email, karman_id=karman_id)
    cell = today_cell(payload) if alive else {}
    ok = alive
    print("  записано в %s | панель: %s | клетка=%s очки=%s" % (
        area.name, "ок" if ok else "не отвечает (%s)" % status, cell.get("day_no"), cell.get("points")))
    return ok


def states_all(running: set = None) -> list:
    """Состояния всех областей — ОПРОС ПАРАЛЛЕЛЬНО.

    Панель MiniMax отвечает небыстро, и по очереди 7 областей давали больше
    минуты: страница панели висела, владелец думал, что всё зависло (15.11).
    Потоки не мешают друг другу — это сетевые запросы, а не CPU.
    """
    areas = list_areas()
    if not areas:
        return []
    running = running if running is not None else running_areas()
    with ThreadPoolExecutor(max_workers=min(8, len(areas))) as pool:
        return list(pool.map(lambda a: account_state(a, running), areas))


def cmd_areas(args) -> int:
    running = running_areas()
    states = states_all(running)
    if args.json:
        print(json.dumps(states, ensure_ascii=False, indent=2))
        return 0
    print("Области: %s\n" % AREAS_ROOT)
    print("%-14s %-18s %-9s %-7s %-8s %-9s %s" % ("область", "состояние", "запущена", "клетка", "очки", "забрано", "следующая"))
    for st in states:
        print("%-14s %-18s %-9s %-7s %-8s %-9s %s" % (
            st["area"], st.get("state", "-"), "да" if st.get("running") else "нет",
            st.get("day_no", "-"), st.get("points_today", "-"),
            ("да" if st.get("claimed_today") else ("нет" if st.get("claimed_today") is False else "-")),
            st.get("next_points", "-")))
    return 0


def cmd_accounts(args) -> int:
    running = running_areas()
    live = []
    for st in states_all(running):
        if st.get("live"):
            st["source"] = st["area"]
            live.append(st)
    if args.json:
        print(json.dumps(live, ensure_ascii=False, indent=2))
        return 0
    print("Живые аккаунты (откуда можно взять):\n")
    for st in live:
        print("  %-14s %-20s очки след.=%-6s забран=%-5s" % (
            st["area"], st.get("email") or "(почта неизвестна)", st.get("next_points"), st.get("claimed_today")))
    return 0


def cmd_best(args) -> int:
    rows = [s for s in states_all(running_areas()) if s.get("live")]
    rows.sort(key=lambda s: (-(s.get("next_points") or 0), s.get("claimed_today") is True, s["area"]))
    print("Живые аккаунты по порядку «сколько очков на следующую активацию»:\n")
    for st in rows:
        print("  %-14s очки след.=%-6s сегодня забран=%-5s клетка=%s" % (
            st["area"], st.get("next_points"), st.get("claimed_today"), st.get("day_no")))
    if not rows:
        print("  (живых аккаунтов нет)")
    return 0


def cmd_install(args) -> int:
    area = resolve_area(args.area)
    if not area.exists():
        print("нет области %s" % area, file=sys.stderr)
        return 1
    data = json.loads(Path(args.pair).read_text(encoding="utf-8"))
    access = str(data.get("access_token") or data.get("accessToken") or "")
    refresh = str(data.get("refresh_token") or data.get("refreshToken") or "")
    expires = data.get("expires_at_ms") or data.get("expiresAtMs")
    if not access:
        print("в файле нет access_token", file=sys.stderr)
        return 1
    dupes = find_areas_with_token(access)
    if dupes and not args.apply:
        print("ВНИМАНИЕ: эта авторизация уже стоит в: %s" % ", ".join(dupes))
        print("          две копии делят одноразовый refresh и ломают друг друга ([G623])")
        print("          если это перенос — используй: move <src> <dst>")
        return 2
    print("Установка авторизации в %s%s" % (area.name, "" if args.apply else " (проба, без записи)"))
    if not args.apply:
        print("  перезапусти с --apply, чтобы записать")
        return 0
    install_pair(area, access, refresh, expires, data.get("email") or "", data.get("karman_account_id"))
    return 0


def cmd_move(args) -> int:
    src = resolve_area(args.src)
    dst = resolve_area(args.dst)
    for a in (src, dst):
        if not a.exists():
            print("нет области %s" % a, file=sys.stderr)
            return 1
    rec, payload = live_record(src)
    if not rec or not rec.get("accessToken"):
        print("в %s нет живого токена" % src.name, file=sys.stderr)
        return 1
    other = find_areas_with_token(rec["accessToken"])
    if any(o != src.name for o in other):
        print("этот же аккаунт уже стоит в %s — сначала убери оттуда (одна копия!)" %
              ", ".join(o for o in other if o != src.name), file=sys.stderr)
        return 2
    print("Перенос: %s → %s" % (src.name, dst.name))
    print("  аккаунт: access-токен из %s, refresh %s" % (src.name, "есть" if rec.get("refreshToken") else "нет"))
    if not args.apply:
        print("  (проба — перезапусти с --apply)")
        return 0
    install_pair(dst, rec["accessToken"], rec.get("refreshToken") or "", rec.get("expiresAtMs"),
                 rec.get("email") or "", read_meta(src).get("karman_account_id"))
    store = read_store(src)
    records = store.get("records") or {}
    store["records"] = {k: v for k, v in records.items()
                        if not (isinstance(v, dict) and v.get("accessToken") == rec["accessToken"])}
    write_store(src, store)
    print("  из %s запись убрана (одна копия авторизации)" % src.name)
    return 0


def cmd_rotate(args) -> int:
    """Переставить живой аккаунт из области-донора в целевую область.

    ⚠️ Это **запасной** путь: сначала — пул КАРМАНА (`pull`). Сюда доходят,
    когда пул недоступен, а работать надо **сейчас** (живой случай 05.12:
    очки кончились ночью, пул был недоступен — и работа встала).

    ⚠️ Смена **бесшовна**: `loginEpoch` целевой области сохраняется, а токен
    подставляется на каждый запрос ⇒ открытый десктоп подхватывает новый вход
    сам, перезапускать окно не нужно.
    """
    target = AREAS_ROOT / args.area
    if not target.exists():
        print("нет области %s" % args.area, file=sys.stderr)
        return 1
    donor = AREAS_ROOT / args.donor if getattr(args, "donor", "") else None
    if donor is not None and not donor.exists():
        print("нет области-донора %s" % args.donor, file=sys.stderr)
        return 1
    if not args.apply:
        print("Ротация в %s (проба, без записи)" % target.name)
        if donor is not None:
            rec, _payload = live_record(donor)
            print("  донор %s: %s" % (donor.name,
                                      "живой аккаунт" if rec else "нет живого аккаунта"))
        else:
            found = donor_areas(target)
            print("  доноры: %s" % (", ".join(area.name for area, _rec, _pl in found)
                                     or "нет (все области заняты или без входа)"))
        print("  перезапусти с --apply, чтобы переставить аккаунт")
        return 0
    ok, why = rotate_from_donor(target, donor)
    print(why)
    return 0 if ok else 1


def cmd_pull(args) -> int:
    """Взять ОДИН токен у КАРМАНА и поставить его в область.

    Граница ответственности (решение владельца 15.11): панель только **просит**
    токен, **получает** и **использует** для активации десктопа. Пару не просим
    (Карман отдаёт её только по отдельному заголовку `X-MiniMax-Refresh: 1`, а
    ответил: «никаких refresh, работаем на access до отказа»), токены обратно не
    возвращаем — учёт, статистика и ротация в зоне Кармана.
    """
    area = resolve_area(args.area)
    if not area.exists():
        print("нет области %s" % area, file=sys.stderr)
        return 1
    if not args.apply:
        # Проба НЕ ходит в Карман: токен отдаётся один раз, и «посмотреть» —
        # это уже забрать. Проба показывает только местное состояние.
        st = account_state(area)
        print("Область %s: %s | запущена=%s | аккаунт=%s" % (
            area.name, st.get("state"), "да" if st.get("running") else "нет", st.get("email") or "—"))
        print("  Проба ничего не берёт. Реальный запрос к Карману отдаёт access-токен ОДИН раз —")
        print("  это цена проверки, поэтому её платим только при --apply.")
        return 0
    status, payload = karman_available(area_project(area), area.name)
    if status != 200:
        # В stdout, а не в stderr: лечащий перехватывает stdout и пишет его в
        # журнал — иначе причина отказа видна только в консоли, а в журнале
        # остаётся невнятное «аккаунт не получен» (21.11: так и вышло — сеть
        # была убита прокси, а в журнале читалось «пул пуст»).
        print("Карман ответил %s: %s" % (status, payload.get("error") or payload))
        # ⚠️ Код 5 — **фатальная причина**: адреса или токена Кармана нет.
        # Повторять бессмысленно (живой случай 05.12: 20+ попыток за 10 минут
        # с одной и той же причиной) ⇒ лечащий ставит длинную паузу и
        # говорит владельцу, что нужен ключ.
        #
        # ⚠️ Код 4 **уже занят** («Карман N раз подряд отдал негодный токен») —
        # путать их нельзя: у первого причина фатальная, у второго пул просто
        # не выдал живого.
        if "нет адреса КАРМАНА" in str(payload.get("error") or ""):
            return 5
        return 1
    account = payload.get("account") or {}
    access = str(payload.get("access_token") or "")
    refresh = str(payload.get("refresh_token") or "")
    expires = payload.get("expires_at_ms")
    print("Карман отдал: id=%s email=%s tier=%s why=%s (проект %s)" % (
        account.get("id"), account.get("email"), payload.get("tier"), payload.get("why"),
        area_project(area)))
    if not access:
        reason = str(payload.get("reason") or "")
        if reason == "no_free_accounts":
            # Пул исчерпан — это НЕ «нужен вход владельца»: аккаунты вернутся
            # на ночном сбросе у Кармана (00:00 / 03:00 МСК). Раньше здесь
            # печаталось «нужен вход владельца в браузере» — и владелец, и
            # лечащий искали несуществующий вход в браузере (18.11).
            print("  свободных аккаунтов в пуле Кармана нет (no_free_accounts) — "
                  "аккаунты вернутся на ночном сбросе (00:00 / 03:00 МСК)")
        else:
            print("  готовых токенов нет (reason=%s) — нужен вход владельца в браузере" % reason)
        return 2
    print("  Карман отдал access-токен. Refresh не присылаем и токен обратно НЕ возвращаем:")
    print("  учёт, статистика и ротация — в зоне Кармана (решение владельца 15.11).")
    # Страховка ДО установки (17.11): Карман отдал access с остатком 9 минут —
    # десктоп его отверг и стёр запись входа, область осталась незалогиненной.
    # Такой токен не ставим: сообщаем и выходим с кодом 3 (негодный аккаунт).
    try:
        exp = int(expires or 0)
    except (TypeError, ValueError):
        exp = 0
    if exp:
        life = (exp - time.time() * 1000) / 60000.0
        if life < MIN_TOKEN_LIFE_MIN:
            print("  ВНИМАНИЕ: у выданного access осталось %.0f мин — НЕ ставлю его в область." % life)
            print("  Такой токен десктоп отвергнет и сотрёт вход. Нужен другой аккаунт.")
            return 3
    status, _payload = panel(access)
    if status != 200:
        print("  ВНИМАНИЕ: вендор не принимает выданный токен (HTTP %s) — НЕ ставлю его." % status)
        return 3
    if not args.apply:
        print("  (проба — перезапусти с --apply, чтобы поставить в %s)" % area.name)
        return 0
    install_pair(area, access, refresh, expires, account.get("email") or "", account.get("id"))
    if args.note:
        ok, _why = karman_note_activation(account.get("email") or "", account.get("id"), None,
                                          area_project(area), area.name)
        print("  отметка активации у Кармана (без токенов): %s" % ("да" if ok else "нет"))
    return 0


def cmd_repair(args) -> int:
    """Ремонт: незапущенные области без входа получают access-токен из Кармана."""
    running = running_areas()
    states = [account_state(a, running) for a in list_areas()]
    orphans = [s for s in states if s.get("orphan")]
    if args.json:
        print(json.dumps({"orphans": orphans}, ensure_ascii=False, indent=2))
        return 0
    if not orphans:
        print("Ремонт не нужен: незапущенных областей без входа нет")
        return 0
    print("Осиротевшие и незапущенные области: %s" % ", ".join(s["area"] for s in orphans))
    if not args.apply:
        print("  (проба — перезапусти с --apply)")
        return 0
    repaired = []
    for st in orphans:
        area = AREAS_ROOT / st["area"]
        print("→ %s (проект %s)" % (st["area"], area_project(area)))
        status, payload = karman_available(area_project(area), area.name)
        if status != 200:
            print("  Карман ответил %s: %s" % (status, payload.get("error") or payload))
            break
        account = payload.get("account") or {}
        access = str(payload.get("access_token") or "")
        if not access:
            print("  готовых пар нет (reason=%s) — нужен вход владельца в браузере" % payload.get("reason"))
            break
        install_pair(area, access, str(payload.get("refresh_token") or ""), payload.get("expires_at_ms"),
                     account.get("email") or "", account.get("id"))
        if args.note:
            ok, _why = karman_note_activation(account.get("email") or "", account.get("id"), None,
                                              area_project(area), area.name)
            print("  отметка активации у Кармана (без токенов): %s" % ("да" if ok else "нет"))
        repaired.append(st["area"])
    print("Починено: %s" % (", ".join(repaired) if repaired else "—"))
    return 0


def meta_update(area: Path, extra: dict) -> None:
    p = area / META_NAME
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            data = {}
    except (OSError, ValueError):
        data = {}
    data.update(extra)
    data["updated_at"] = mtime.fmt_now("%Y-%m-%dT%H:%M:%S")
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def cmd_report(args) -> int:
    """Доложить Карману про активации, которые мы **увидели** на панели MiniMax.

    Идёт только то, что прочитано у вендора его же `signin/status`: клетка дня
    и её номинальные очки. Остаток очков MiniMax не отдаёт — его мы не знаем и
    не выдумываем. Один раз на (аккаунт, день): повтор не шлём.
    """
    running = running_areas()
    sent = []
    skipped = []
    failed = []
    for st in states_all(running):
        if not st.get("live") or not st.get("claimed_today"):
            continue
        area = AREAS_ROOT / st["area"]
        email = st.get("email")
        day = st.get("day_no")
        points = st.get("points_today")
        if not email or not day:
            continue
        done = (read_meta(area) or {}).get("reported_activation") or {}
        if done.get("day_no") == day and done.get("email") == email:
            continue
        ok, why = karman_note_activation(email, None, day, area_project(area), area.name, points)
        if ok:
            meta_update(area, {"reported_activation": {
                "day_no": day, "email": email, "points": points,
                "at": mtime.fmt_now("%Y-%m-%dT%H:%M:%S")}})
            print("  %s: клетка %s, %s очков → Карману: да" % (area.name, day, points))
            sent.append(area.name)
        elif "не выдавали" in why or "не найдена" in why:
            # Карман не выдавал этот аккаунт сегодня — суточный доклад по нему
            # невозможен (его роутер ищет СЕГОДНЯШНЮЮ выдачу). Это не сбой:
            # отметку пишем, иначе панель повторяет попытку каждую минуту
            # и заваливает журнал (18.11).
            meta_update(area, {"reported_activation": {
                "day_no": day, "email": email, "points": points,
                "skipped": "карман не выдавал сегодня",
                "at": mtime.fmt_now("%Y-%m-%dT%H:%M:%S")}})
            print("  %s: клетка %s, %s очков → Карману: нечего докладывать "
                  "(аккаунт выдан не сегодня)" % (area.name, day, points))
            skipped.append(area.name)
        else:
            # Отметку НЕ пишем: иначе неудача считается выполненной и до конца
            # суток не повторится — доклад молча пропадёт (G631).
            failed.append(area.name)
            print("  %s: клетка %s, %s очков → Карману: НЕТ — повторим позже (%s)" % (
                area.name, day, points, why or "без причины"))
    print("Доложено: %s" % (", ".join(sent) if sent else "—"))
    if skipped:
        print("Нечего докладывать (Карман не выдавал сегодня): %s" % ", ".join(skipped))
    if failed:
        print("Не доложено (повторим в следующий прогон): %s" % ", ".join(failed))
    return 0


def cmd_verify(args) -> int:
    for name in args.areas:
        area = AREAS_ROOT / name
        if not area.exists():
            print("%s: нет области" % name)
            continue
        st = account_state(area)
        print("%s: %s | клетка=%s очки=%s забран=%s | запущена=%s" % (
            name, st.get("state"), st.get("day_no"), st.get("points_today"),
            st.get("claimed_today"), "да" if st.get("running") else "нет"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Автосмена аккаунта MiniMax в областях PC79")
    ap.add_argument("--json", action="store_true", help="машиночитаемый вывод")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("areas", help="инвентарь областей")
    p.set_defaults(func=cmd_areas)

    p = sub.add_parser("accounts", help="живые аккаунты (откуда можно взять)")
    p.set_defaults(func=cmd_accounts)

    p = sub.add_parser("best", help="рейтинг живых аккаунтов по очкам")
    p.set_defaults(func=cmd_best)

    p = sub.add_parser("install", help="поставить пару токенов в область")
    p.add_argument("area")
    p.add_argument("--pair", required=True, help="JSON с access_token/refresh_token/expires_at_ms")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("move", help="перенести аккаунт из области в область")
    p.add_argument("src")
    p.add_argument("dst")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_move)

    p = sub.add_parser("pull", help="взять ОДИН токен у КАРМАНА и поставить в область")
    p.add_argument("area")
    p.add_argument("--note", action="store_true",
                   help="сообщить Карману, какой аккаунт активирован (без токенов)")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_pull)

    p = sub.add_parser("rotate", help="переставить живой аккаунт из области-донора в целевую")
    p.add_argument("area")
    p.add_argument("--from", dest="donor", default="",
                   help="область-донор (по умолчанию — любая своя свободная)")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_rotate)

    p = sub.add_parser("repair", help="тихий ремонт незапущенных областей")
    p.add_argument("--note", action="store_true", help="отметить активации у Кармана (без токенов)")
    p.add_argument("--apply", action="store_true")
    p.set_defaults(func=cmd_repair)

    p = sub.add_parser("report", help="доложить Карману про увиденные активации (без токенов)")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("verify", help="проверить область")
    p.add_argument("areas", nargs="+")
    p.set_defaults(func=cmd_verify)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
