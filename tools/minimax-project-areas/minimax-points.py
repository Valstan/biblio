#!/usr/bin/env python3
"""Watchdog очков: остаток по панели MiniMax + скорость расхода + проба аккаунта.

Зачем этот модуль. Реактивное лечение (уже есть в `minimax-autheal.py`) ловит
отказ провайдера **после** того, как он случился: `error_code = 50110`
«insufficient balance (1008)». Ход при этом уже упал, и площадка работы теряется.
Этот модуль даёт **опережающий** сигнал — по **настоящему** остатку очков.

## Что такое очки у MiniMax (проверено по панели 10.12.2026)

⚠️ **Очки НЕ сгорают за сутки и НЕ «одноразовые».** Это исходная ошибка, из-за
которой весь прежний учёт был неверным. Правда (панель `credit/details`,
28 грантов по аккаунту, снимки 17:04 → 17:20):

1. **Дневной бонус — ступенька, а не остаток.** 400 или 1000 очков выдаёт
   ежедневный чек-ин; сетка недели — `400/400/400/1000/400/400/1000`
   (`lib/accounts/weekly.ts`, `WEEKLY_ACTIVATION_POINTS`).
2. **Грант живёт ≈ 30 суток** (`expire_at_ms`), а не сутки. Остатки грантов
   **складываются** ⇒ баланс аккаунта — это сумма остатков по всем непросроченным
   грантам.
3. **Траты идут FIFO** — с самых старых грантов. Сегодняшний грант (400) при
   расходе не трогают, пока не вычерпаны старые.
4. **Остаток — настоящий расходный баланс, а не итог истории.** Прямое
   доказательство: за 15 минут панель списала 1820.64 очка **исключительно из
   грантов прошлых дней**.
5. **Бонус надо активировать** (`POST /signin/claim`), иначе недельный цикл
   начинается заново. Активацию в 05:00 МСК делает КАРМАН.

Следствия для этого модуля:

* **Остаток читаем с панели** (`credit/details`) — и он единственный источник
  правды об очках. Переводить расход токенов в очки («837 токенов = 1 очко»)
  **нельзя**: такой перевод выведен из неверной модели суточного номинала и на
  накопленных грантах выжигает пул впустую.
* **Порог «почти без очков» считается из скорости расхода**, снятой с той же
  панели (очки/мин) × запас в минутах. Так порог одинаково работает и на
  аккаунте с 400 очками, и на накопленном с тысячами: «сколько минут работы
  аккаунт ещё переживёт». Абсолютное число очков (было 150) для этого не
  годится: на накопленном аккаунте 150 очков — это 1.5 минуты работы, меньше
  времени реакции лечащего.
* **«Не знаем» ≠ «умер».** Панель могла не ответить (сеть) ⇒ остаток
  неизвестен ⇒ это **не** повод объявлять аккаунт умирающим (живой случай
  10.12.2026, 16:37: панель не ответила из-за перезапуска тоннеля, и живой
  аккаунт с тысячами очков был помечен «почти без очков»). Три состояния
  различаются явно: остаток есть / остатка нет / не знаем.

## Что осталось от прежнего учёта

* **Расход в биллинговых токенах** (`input + output`, кэш не тарифицируется) —
  остаётся как **телеметрия** (сколько токенов проглотил аккаунт). Решений
  по нему больше не принимается.
* **Проба аккаунта** (`POST {baseURL}/messages`, `max_tokens=1`) — ловит
  «мёртвый на входе» аккаунт. Стоит ~10 токенов.
* **Номинал клетки дня** (`signin/status`) — факт активации, не остаток.

Состояние — `%LOCALAPPDATA%\\mcode-web\\points-watchdog.json` (рядом с
состоянием лечащего): помнит, какой аккаунт и когда стоит в каждой области,
и **ряды замеров остатка** (по ним считается скорость расхода).

Запуск:
    python minimax-points.py status            # остаток, скорость, запас по областям
    python minimax-points.py status --json
    python minimax-points.py balance            # остаток с панели (три состояния)
    python minimax-points.py probe p-minigen    # проба аккаунта области
    python minimax-points.py set p-minigen 15   # запас в минутах для области
    python minimax-points.py set-points p-minigen 150  # абсолютный запас в очках
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sqlite3
import ssl
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import minigen_time as mtime  # noqa: E402

LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
STATE_FILE = LOCAL / "mcode-web" / "points-watchdog.json"

#: Остаток известен и больше нуля.
BALANCE_HAS = "has"
#: Остаток известен и равен нулю — очки кончились.
BALANCE_EMPTY = "none"
#: Остаток узнать НЕ удалось (панель не ответила) — «не знаем», а не «ноль».
BALANCE_UNKNOWN = "unknown"

#: Порог по расходу (биллинговые токены) — **больше не решение**.
#:
#: ⚠️ Эти пороги были выведены из модели «очки за сутки сгорают, доступен
#: только сегодняшний номинал 400/1000». Модель неверна (см. шапку модуля):
#: доступен накопленный остаток до 30 суток. На таком аккаунте порог по
#: расходу срабатывает в несколько раз раньше, чем надо ⇒ аккаунт уходит в
#: ротацию, недожив, а пул выжигается впустую.
#:
#: Оставлены как **телеметрия** (сколько токенов проглотил аккаунт) и как
#: **последний рубеж** на случай, когда панель не ответила. Решением о ротации
#: они больше не являются.
#:
#: Точный выбор — за владельцем: `minimax-points.py set-budget <область> <токены>`.
DEFAULT_BUDGET = {1000: 800_000, 400: 600_000}
#: Номинал неизвестен (панель не ответила) — порог по умолчанию.
FALLBACK_BUDGET = 700_000
#: Остаток очков аккаунта — по данным сайта MiniMax. Это тот же эндпоинт,
#: который дёргает веб-консоль MiniMax (`GET /minimax-cloud/api/v1/credit/details`):
#: леджер дневных грантов с выданным / потраченным / остатком. Остаток =
#: сумма `remaining_amount` по **непросроченным** грантам.
#:
#: ⚠️ **`page_size=100` обязателен.** Без него панель отдаёт только 20 строк
#: при `total_count` 28 (проверено 10.12.2026) ⇒ часть грантов не попадает в
#: сумму, и остаток оказывается занижен. Сегодня это не проявляется (прячемые
#: строки — самые старые, уже вычерпанные в ноль), но полагаться на FIFO в
#: этом нельзя: как только у старого гранта появится ненулевой остаток, счёт
#: его потеряет.
BALANCE_URL = ("https://agent.minimax.io/minimax-cloud/api/v1/credit/details"
               "?page_size=100")
#: Кэш остатка: панель отвечает небыстро, а лечащий ходит по областям каждые
#: 10 с. Двух минут кэша хватает: остаток меняется медленно.
BALANCE_TTL_SEC = 120
#: Сколько замеров остатка держим на аккаунт — по ним считается скорость
#: расхода (очки/мин). Достаточно двух замеров, взятых в разное время.
BALANCE_HISTORY = 8
#: Запас перед ротацией — **в минутах работы**.
#:
#: ⚠️ Раньше порог был абсолютным числом (150 очков). На накопленном аккаунте
#: это 1.5–1.7 минуты работы (при наблюдаемой скорости 90–103 очка/мин) —
#: меньше, чем время реакции лечащего, ⇒ отказ 50110 приходил посреди хода.
#: В минутах запас одинаков и для аккаунта с 400 очками, и для накопленного с
#: тысячами: «сколько минут работы аккаунт ещё переживёт».
RESERVE_MINUTES = 15.0
#: Пол запаса в очках — когда скорость посчитать нечем (один замер).
#: Это НЕ «порог 150 очков»: 150 — пол, а не решение.
RESERVE_MIN_POINTS = 150.0
#: Потолок запаса в очках: на быстром аккаунте 15 минут работы — это тысячи
#: очков, и такой запас съел бы половину баланса.
RESERVE_MAX_POINTS = 4000.0
#: Запас не больше этой доли от наблюдавшегося пика остатка. Нужно, чтобы
#: свежий аккаунт (400 очков) не объявлялся исчерпанным мгновенно: запас не
#: может превысить половину того, что у аккаунта было.
RESERVE_PEAK_FRACTION = 0.5
#: Минимальный запас в очках — когда скорость расхода посчитать нечем (один
#: замер остатка). Это НЕ «порог 150 очков»: 150 — пол, а не решение.
#:
#: ⚠️ **Перевод «токены ⇒ очки» удалён 10.12.2026.** Эвристика «837 токенов =
#: 1 очко» была выведена из неверной модели суточного номинала: на накопленных
#: грантах (у аккаунта из разбора — 15 400 очков суммарно, остаток 4353) порог
#: по расходу срабатывал в 3.4 раза раньше нужного ⇒ аккаунт уходил в ротацию
#: недожив, а пул выжигался впустую.
#:
#: Теперь решение о ротации принимает **панельный остаток** (см. `reserve_points`),
#: а расход в биллинговых токенах остаётся **телеметрией** (`burn_since`).
POINTS_THRESHOLD = 150.0
#: Порог не может быть нулевым и не может превышать дефолт класса.
MIN_BUDGET = 50_000
#: Час сброса суточных очков у вендора (MSK). Очки начисляются на сутки,
#: а не «от установки аккаунта»: аккаунт, переживший сброс, начинает сутки
#: заново. Поэтому окно расхода начинается с последнего сброса.
RESET_HOUR = 3

#: Кэш значений панели: номинал очков меняется раз в сутки, ходить за ним
#: на каждый проход лечащего нельзя (панель отвечает небыстро).
POINTS_TTL_SEC = 3600
#: Кэш расхода: пересчитывать агрегат по базе на каждом проходе незачем.
BURN_TTL_SEC = 30
#: Область, к модели которой не обращались дольше этого, считается
#: простаивающей: её аккаунт подменять незачем (очки не растут).
IDLE_GAP_SEC = 600

#: Отказы провайдера, которые означают «очки кончились». Набор взят из рантайма
#: MiniMax Code (функция `isTerminalRateLimitError`): он по такому же списку
#: решает, что лимит исчерпан и повторять запрос бессмысленно.
QUOTA_PATTERNS = re.compile(
    r"insufficient[_ ]balance|FreeUsageLimitError|GoUsageLimitError|"
    r"Monthly usage limit reached|available balance|insufficient_quota|"
    r"out of budget|quota exceeded|usage limit|余额不足|额度不足",
    re.IGNORECASE)

_core_mod = None
_switch_mod = None


# ─────────────────────────────────────────────────────── общие модули

def _core():
    """Ядро «МиниГена» — мягкая зависимость (как в лечащем)."""
    global _core_mod
    if _core_mod is None:
        try:
            import minigen_core as core_mod
            _core_mod = core_mod
        except Exception:  # noqa: BLE001
            _core_mod = False
    return _core_mod or None


def _switch():
    """`minimax-switch.py` — единственная реализация механики стора входа."""
    global _switch_mod
    if _switch_mod is None:
        candidates = [HERE / "minimax-switch.py"]
        core = _core()
        if core is not None:
            candidates.append(Path(core.BIN) / "minimax-switch.py")
        for path in candidates:
            if path.is_file():
                try:
                    spec = importlib.util.spec_from_file_location("minimax_switch", str(path))
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                    _switch_mod = mod
                except Exception:  # noqa: BLE001
                    _switch_mod = False
                break
        else:
            _switch_mod = False
    return _switch_mod or None


def log(msg: str) -> None:
    print("[%s] %s" % (mtime.fmt_now(), msg), flush=True)


# ─────────────────────────────────────────────────────────── состояние

def load_state() -> dict:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("areas", {})
    data.setdefault("deaths", [])
    return data


def save_state(data: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(STATE_FILE)
    except OSError:
        pass


# ──────────────────────────────────────────────────── база рантайма

def runtime_db(area_dir: Path) -> Path:
    core = _core()
    if core is not None:
        try:
            return Path(core.area_db(area_dir))
        except Exception:  # noqa: BLE001
            pass
    return area_dir / "v2" / "sqlite" / "runtime-state.sqlite"


def burn_since(area_dir: Path, since_ms: int) -> dict:
    """Биллинговый расход области с момента `since_ms`.

    Возвращает {"billable": int, "input": int, "output": int, "cache": int,
    "requests": int, "last_ms": int}. Пусто — если базы нет или она недоступна.
    `last_ms` — время последнего запроса к модели: по нему видно, работает ли
    область сейчас (простаивающую область подменять незачем — очки не растут).
    """
    db = runtime_db(area_dir)
    if not db.is_file():
        return {}
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True, timeout=10)
    except sqlite3.Error:
        return {}
    try:
        row = con.execute(
            "SELECT COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0), "
            "COALESCE(SUM(cache_read_tokens),0), COUNT(*), COALESCE(MAX(ts),0) "
            "FROM local_runtime_token_usage WHERE ts >= ?", (int(since_ms),)).fetchone()
    except sqlite3.Error:
        return {}
    finally:
        con.close()
    if not row:
        return {}
    inp, out, cache, reqs, last_ms = row
    return {"billable": int(inp) + int(out), "input": int(inp), "output": int(out),
            "cache": int(cache), "requests": int(reqs), "last_ms": int(last_ms or 0)}


# ──────────────────────────────────────────────────────── аккаунт области

def store_record(area_dir: Path) -> dict:
    """Живая запись входа области из стора (без вывода секретов)."""
    switch = _switch()
    if switch is None:
        return {}
    try:
        store = switch.read_store(area_dir)
        rec = (store.get("records") or {}).get(switch.store_key(area_dir)) or {}
    except Exception:  # noqa: BLE001
        return {}
    return rec if isinstance(rec, dict) else {}


def installed_at(area_dir: Path, slug: str, email: str, generation) -> int:
    """Когда текущий аккаунт встал в область (мс).

    Порядок источников:
      1. наше состояние — если email/поколение совпали с записанными, время
         установки известно точно;
      2. время изменения стора входа — стор переписывается при каждой
         установке, это ближайшая доступная метка времени;
      3. `profile.json` — его переписывает десктоп при входе, поэтому он
         последний в списке.
    """
    state = load_state()
    rec = (state.get("areas") or {}).get(slug) or {}
    if rec and rec.get("email") == email and rec.get("generation") == generation:
        return int(rec.get("installed_at") or 0)
    store_path = area_dir / "auth" / "prod" / "en" / "mcode-public" / "auth.json"
    try:
        return int(store_path.stat().st_mtime * 1000)
    except OSError:
        pass
    try:
        meta = json.loads((area_dir / "profile.json").read_text(encoding="utf-8"))
        ts = str(meta.get("updated_at") or "")
        if ts:
            return int(time.mktime(time.strptime(ts, "%Y-%m-%dT%H:%M:%S")) * 1000)
    except (OSError, ValueError):
        pass
    return 0


def day_start_ms(now: float = None) -> int:
    """Начало текущих «очковых суток» (мс).

    У вендора суточные очки обнуляются в 03:00 (MSK). Значит расход,
    который аккаунт набрал вчера, сегодня очками не оплачивается — и в
    порог он входить не должен.
    """
    now = now if now is not None else time.time()
    local = time.localtime(now)
    start = time.mktime((local.tm_year, local.tm_mon, local.tm_mday, RESET_HOUR, 0, 0,
                          0, 0, -1))
    if now < start:
        # до сегодняшнего сброса ещё не дошли — сутки начались вчера в 03:00
        prev = time.localtime(now - 24 * 3600)
        start = time.mktime((prev.tm_year, prev.tm_mon, prev.tm_mday, RESET_HOUR, 0, 0,
                             0, 0, -1))
    return int(start * 1000)


def account_installed_at(area_dir: Path, slug: str = "") -> int:
    """Когда текущий аккаунт встал в область (мс). 0 — неизвестно."""
    rec = store_record(area_dir)
    email = str(rec.get("email") or "")
    if not email:
        return 0
    return installed_at(area_dir, slug or area_dir.name, email, rec.get("generation"))


def remember_account(slug: str, email: str, generation, installed_ms: int) -> None:
    """Запомнить, какой аккаунт и когда стоит в области."""
    state = load_state()
    areas = state.setdefault("areas", {})
    rec = areas.get(slug) or {}
    if rec.get("email") == email and rec.get("generation") == generation:
        return
    areas[slug] = {"email": email, "generation": generation,
                   "installed_at": int(installed_ms), "seen_at": int(time.time() * 1000)}
    save_state(state)


def points_today(area_dir: Path, email: str, force: bool = False, network: bool = True) -> int:
    """Номинал сегодняшних очков аккаунта (панель вендора).

    ⚠️ Это **дневной грант**, а не остаток: аккаунт, уже израсходовавший
    очки, показывает те же 400/1000. Поэтому значение годится только для
    выбора порога, а не для решения «осталось ли что-то».

    `network=False` — только кэш, без похода в панель. Так режим без сети:
    в горячем пути лечащего (раз в 10 с на область) ходить в панель нельзя —
    панель отвечает небыстро, и один её запрос встанет в очередь всем.
    """
    state = load_state()
    cache = (state.get("areas") or {}).get("points")
    cache = cache if isinstance(cache, dict) else {}
    cached = cache.get(email)
    now = time.time()
    if (not force and isinstance(cached, dict)
            and cached.get("email") == email
            and now - float(cached.get("at") or 0) < POINTS_TTL_SEC):
        return int(cached.get("points") or 0)
    if not network:
        return int(cached.get("points") or 0) if isinstance(cached, dict) else 0
    switch = _switch()
    if switch is None:
        return int(cached.get("points") or 0) if isinstance(cached, dict) else 0
    token = (store_record(area_dir) or {}).get("accessToken") or ""
    if not token:
        return int(cached.get("points") or 0) if isinstance(cached, dict) else 0
    try:
        status, payload = switch.panel(token)
    except Exception:  # noqa: BLE001
        return int(cached.get("points") or 0) if isinstance(cached, dict) else 0
    if status != 200:
        return int(cached.get("points") or 0) if isinstance(cached, dict) else 0
    cell = switch.today_cell(payload) if hasattr(switch, "today_cell") else {}
    points = int(cell.get("points") or 0)
    remember_points(email, points)
    return points


def remember_points(email: str, points: int) -> None:
    """Запомнить номинал очков аккаунта (панель спросила — мы знаем)."""
    if not email:
        return
    state = load_state()
    areas = state.setdefault("areas", {})
    cache = areas.get("points")
    cache = cache if isinstance(cache, dict) else {}
    cache[email] = {"points": int(points or 0), "at": time.time(), "email": email}
    areas["points"] = cache
    save_state(state)


def remaining_points(area_dir: Path, email: str, force: bool = False) -> float:
    """Остаток очков аккаунта по данным сайта MiniMax.

    Возвращает сумму остатков по грантам. `None` — остаток узнать не удалось
    (токен протух, сеть или сайт недоступны): это **«не знаем»**, а НЕ «очки
    кончились» (см. `verdict_for`).

    ⚠️ Очки **накапливаются**: каждый дневной грант (400 или 1000) живёт ~30 суток
    (проверено: `expire_at_ms - granted_at_ms` ≈ 29.8 сут на всех грантах) и
    остатки складываются. Поэтому «сегодняшняя клетка» из `signin/status` — это
    НЕ остаток: у бывшего аккаунта p-orca остаток 4779.70 при дневном гранте 400.
    Тратится остаток по очереди, с самых старых грантов.

    ⚠️ Кэш на `BALANCE_TTL_SEC`: лечащий ходит по областям каждые 10 с, а
    панель отвечает небыстро.
    """
    return read_balance(area_dir, email, force=force)["remaining"]


def balance_state(remaining) -> str:
    """Состояние остатка по его величине — РОВНО ТРИ.

    ⚠️ Путаница «не знаем» и «ноль» стоила живого случая 10.12.2026, 16:37:
    панель не ответила (перезапуск тоннеля), сводка напечатала «?» и объявила
    аккаунт с тысячами очков «почти без очков» (см. `verdict_for`).
    """
    if remaining is None:
        return BALANCE_UNKNOWN
    try:
        return BALANCE_EMPTY if float(remaining) <= 0 else BALANCE_HAS
    except (TypeError, ValueError):
        return BALANCE_UNKNOWN


def balance_expiry(details: list) -> int | None:
    """Когда истекает ближайший непотраченный грант (мс).

    Срок жизни гранта — ~30 суток. Это и есть «хвост», который у аккаунта,
    который месяц не трогали, молча исчезает.
    """
    best = None
    now_ms = int(time.time() * 1000)
    for row in details or []:
        if not isinstance(row, dict):
            continue
        try:
            left = float(row.get("remaining_amount") or 0)
        except (TypeError, ValueError):
            continue
        if left <= 0:
            continue
        exp = int(row.get("expire_at_ms") or 0)
        if exp <= 0 or exp <= now_ms:
            continue
        if best is None or exp < best:
            best = exp
    return best


def balance_total(details: list, field: str) -> float:
    """Сумма одного поля по всем грантам (выдано / потрачено)."""
    total = 0.0
    for row in details or []:
        if not isinstance(row, dict):
            continue
        try:
            total += float(row.get(field) or 0)
        except (TypeError, ValueError):
            continue
    return total


def read_balance(area_dir: Path, email: str, force: bool = False,
                  network: bool = True) -> dict:
    """Прочитать остаток по панели — вместе со сроком жизни гранта и тремя состояниями.

    Возвращает:
      {
        "state": BALANCE_HAS | BALANCE_EMPTY | BALANCE_UNKNOWN,
        "remaining": float | None,       # None только при BALANCE_UNKNOWN
        "grants": int,                   # сколько грантов пришло
        "expires_at_ms": int | None,     # когда истекает ближайший непустой грант
        "total_granted": float,          # всего выдано по панели
        "total_consumed": float,         # всего потрачено по панели
      }

    ⚠️ `page_size=100` в `BALANCE_URL` обязателен: без него панель отдаёт 20
    строк при `total_count` 28, и часть грантов в сумму не попадает.
    """
    empty = {"state": BALANCE_UNKNOWN, "remaining": None, "grants": 0,
             "expires_at_ms": None, "total_granted": 0.0, "total_consumed": 0.0}
    if not email:
        return empty
    state = load_state()
    cache = (state.get("areas") or {}).get("balance")
    cache = cache if isinstance(cache, dict) else {}
    cached = cache.get(email)
    now = time.time()
    if (not force and isinstance(cached, dict)
            and cached.get("email") == email
            and now - float(cached.get("at") or 0) < BALANCE_TTL_SEC):
        value = cached.get("remaining")
        return {"state": balance_state(value),
                "remaining": float(value) if value is not None else None,
                "grants": int(cached.get("grants") or 0),
                "expires_at_ms": cached.get("expires_at_ms"),
                "total_granted": float(cached.get("total_granted") or 0),
                "total_consumed": float(cached.get("total_consumed") or 0)}
    if not network:
        # ⚠️ Горячий путь лечащего (раз в 10 с на область) в панель не ходит:
        # ответ небыстрый, и запрос встал бы в очередь всем областям. Без свежего
        # замера остаток НЕИЗВЕСТЕН — это «не знаем», а не «очки кончились»
        # (см. `verdict_for`).
        return empty
    token = (store_record(area_dir) or {}).get("accessToken") or ""
    if not token:
        return empty
    req = urllib.request.Request(
        BALANCE_URL, method="GET",
        headers={"Accept": "application/json", "Authorization": "Bearer " + token})
    try:
        with _opener().open(req, timeout=20) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return empty
    details = payload.get("details")
    if not isinstance(details, list):
        return empty
    total = 0.0
    for row in details:
        if not isinstance(row, dict):
            continue
        try:
            total += float(row.get("remaining_amount") or 0)
        except (TypeError, ValueError):
            continue
    expiry = balance_expiry(details)
    granted = balance_total(details, "granted_amount")
    consumed = balance_total(details, "consumed_amount")
    areas = state.setdefault("areas", {})
    cache = areas.get("balance")
    cache = cache if isinstance(cache, dict) else {}
    cache[email] = {"remaining": total, "at": now, "email": email,
                    "grants": len(details),
                    "state": balance_state(total),
                    "expires_at_ms": expiry,
                    "total_granted": granted,
                    "total_consumed": consumed}
    areas["balance"] = cache
    save_state(state)
    # Замер остатка — по нему считается скорость расхода (см. `burn_rate`).
    remember_balance(email, total)
    return {"state": balance_state(total), "remaining": total,
            "grants": len(details), "expires_at_ms": expiry,
            "total_granted": granted, "total_consumed": consumed}


def balance_history(email: str) -> list:
    """Ряд замеров остатка по аккаунту: [(ts, remaining), …].

    По нему считается **скорость расхода очков** — панельная, без перевода
    «токены ⇒ очки». Нужен, чтобы перевести запас «в очках» в «в минутах
    работы»: абсолютное число очков не значит ничего (у накопленного аккаунта
    их тысячи, у свежего — 400).
    """
    state = load_state()
    cache = (state.get("areas") or {}).get("balance_history")
    cache = cache if isinstance(cache, dict) else {}
    rows = cache.get(email)
    return rows if isinstance(rows, list) else []


def remember_balance(email: str, remaining: float) -> None:
    """Запомнить замер остатка (для скорости расхода)."""
    if not email or remaining is None:
        return
    state = load_state()
    areas = state.setdefault("areas", {})
    cache = areas.get("balance_history")
    cache = cache if isinstance(cache, dict) else {}
    rows = cache.get(email)
    rows = list(rows) if isinstance(rows, list) else []
    rows.append([time.time(), float(remaining)])
    if len(rows) > BALANCE_HISTORY:
        rows = rows[-BALANCE_HISTORY:]
    cache[email] = rows
    areas["balance_history"] = cache
    save_state(state)


def burn_rate(email: str) -> float | None:
    """Скорость расхода очков (очки/мин) — по ряду замеров остатка.

    ⚠️ Только панельные данные: никакого перевода «токены ⇒ очки». Пока замеров
    мало, скорость неизвестна (`None`) — и это «не знаем», а не «нулевая
    скорость».
    """
    rows = balance_history(email)
    if len(rows) < 2:
        return None
    first, last = rows[0], rows[-1]
    try:
        dt = float(last[0]) - float(first[0])
        drop = float(first[1]) - float(last[1])
    except (TypeError, ValueError, IndexError):
        return None
    if dt <= 0:
        return None
    if drop < 0:
        # Остаток ВЫРОС (набежал новый дневной бонус) ⇒ за окно расхода не
        # видно: скорость неизвестна, а не отрицательная.
        return None
    return drop / (dt / 60.0)


def reserve_points(email: str, remaining=None) -> float:
    """Запас очков, ниже которого аккаунт считаем исчерпанным.

    Считается из **панельного** остатка: скорость расхода (очки/мин, по ряду
    замеров) × RESERVE_MINUTES. Так запас одинаково работает и для свежего
    аккаунта (400 очков), и для накопленного (тысячи): «сколько минут работы
    аккаунт ещё переживёт».

    ⚠️ Запас не может превысить половину наблюдавшегося пика остатка: иначе
    свежий аккаунт (400 очков) объявлялся бы исчерпанным мгновенно.
    """
    rate = burn_rate(email)
    if not rate or rate <= 0:
        return RESERVE_MIN_POINTS
    value = rate * RESERVE_MINUTES
    value = max(RESERVE_MIN_POINTS, min(RESERVE_MAX_POINTS, value))
    if remaining is not None:
        peak = 0.0
        for row in balance_history(email):
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                continue
            try:
                peak = max(peak, float(row[1]))
            except (TypeError, ValueError):
                continue
        if peak > 0:
            value = min(value, max(RESERVE_MIN_POINTS, peak * RESERVE_PEAK_FRACTION))
    return value



# ─────────────────────────────────────────── история отказов (не решение)

def budget_for(points: int, deaths: list = None) -> int:
    """Порог расхода для аккаунта с номиналом `points` очков.

    ⚠️ **Больше не решение.** Оставлено для команды `minimax-points.py learn`
    (история отказов) и для команды `set-budget`. Ротацию определяет
    **панельный остаток** (см. `reserve_points`), а не перевод расхода токенов
    в очки: такой перевод выведен из неверной модели
    суточного номинала и на накопленных грантах выжигает пул впустую.
    """
    base = DEFAULT_BUDGET.get(int(points or 0), FALLBACK_BUDGET)
    rows = [d for d in (deaths or [])
            if int(d.get("points") or 0) == int(points or 0)
            and int(d.get("requests") or 0) >= 20
            and int(d.get("burn") or 0) > 0]
    if rows:
        burns = sorted(int(d["burn"]) for d in rows)
        p25 = burns[max(0, len(burns) // 4)]
        base = min(base, p25)
    return max(MIN_BUDGET, int(base))


def learn_death(email: str, points: int, burn: int, requests: int) -> None:
    """Запомнить расход аккаунта в момент отказа по очкам (история, не решение)."""
    if not email:
        return
    state = load_state()
    deaths = state.setdefault("deaths", [])
    deaths.append({"email": email, "points": int(points or 0), "burn": int(burn or 0),
                   "requests": int(requests or 0), "at": int(time.time() * 1000)})
    # История не растёт вечно: держим последние 200 отказов.
    if len(deaths) > 200:
        del deaths[:-200]
    save_state(state)


def learn_current(area_dir: Path, slug: str = "") -> dict:
    """Запомнить расход ТЕКУЩЕГО аккаунта как «отказ по очкам» (история).

    ⚠️ Повторно за тот же отказ не пишем: диагностика ходит каждые 10 с, и без
    этого накопление ушло бы в тысячу одинаковых записей.
    """
    rec = store_record(area_dir)
    email = str(rec.get("email") or "")
    if not email:
        return {}
    slug = slug or area_dir.name
    since = installed_at(area_dir, slug, email, rec.get("generation"))
    since = max(since, day_start_ms())
    burn = burn_since(area_dir, since)
    points = points_today(area_dir, email, network=False)
    state = load_state()
    for d in (state.get("deaths") or []):
        if str(d.get("email")) == email and int(d.get("requests") or 0) == int(
                burn.get("requests") or 0):
            return {}          # этот отказ уже записан
    learn_death(email, points, int(burn.get("billable") or 0),
                int(burn.get("requests") or 0))
    return {"email": email, "points": points,
            "burn": int(burn.get("billable") or 0),
            "requests": int(burn.get("requests") or 0)}



# ──────────────────────────────────────────────────────────────── проба

def provider_of(area_dir: Path) -> tuple:
    """(baseURL, модель) области по её родному конфигу."""
    try:
        import yaml
        cfg = yaml.safe_load((area_dir / "config.yaml").read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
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


def _opener():
    # Прямое соединение, без системного прокси: вендор доступен напрямую
    # (та же мысль, что в minimax-switch.py — иначе ложные «очки кончились»).
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()))


def classify_response(code: int, body: str) -> str:
    """Как трактовать ответ вендора: ok / exhausted / invalid / unknown.

    ⚠️ Сетевой/неизвестный ответ — это `unknown`, а НЕ «кончились очки»:
    ложный отказ по очкам лечится сменой аккаунта, а это жжёт пул (урок
    21.11: «fetch failed» = мёртвый порт прокси, аккаунт при этом цел).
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
        # 429 без слов о балансе — rate limit, а не кончившиеся очки.
        return "unknown"
    return "unknown"


def probe(area_dir: Path, timeout: int = 30) -> tuple:
    """Проба аккаунта области: один дешёвый запрос к модели.

    Возвращает (статус, пояснение). Статусы:
      * ``ok``        — вендор ответил, аккаунт жив;
      * ``exhausted`` — вендор отказал по лимиту (очки кончились);
      * ``invalid``   — вендор не принимает вход (токен мёртв/отозван);
      * ``unknown``   — сеть/вендор недоступны, отказа по очкам **нет**.
    """
    base, model = provider_of(area_dir)
    rec = store_record(area_dir)
    token = rec.get("accessToken") or ""
    email = str(rec.get("email") or "")
    # Сначала остаток очков: если он виден и равен нулю, аккаунт мёртв —
    # ход к модели не нужен (дешевле и точнее, чем ловить отказ провайдера).
    left = remaining_points(area_dir, email, force=True) if email else None
    if left is not None and left <= 0:
        return "exhausted", "на сайте остаток %s очков" % left
    if not base or not model:
        return "unknown", "у области нет конфига провайдера"
    if not token:
        return "invalid", "в области нет access-токена"
    body = json.dumps({"model": model, "max_tokens": 1,
                       "messages": [{"role": "user", "content": "ping"}]}).encode("utf-8")
    req = urllib.request.Request(
        base + "/messages", data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "anthropic-version": "2023-06-01",
                 "Authorization": "Bearer " + token})
    try:
        with _opener().open(req, timeout=timeout) as resp:
            resp.read()
            return "ok", "вендор ответил %s" % resp.status
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:400]
        except Exception:  # noqa: BLE001
            detail = ""
        status = classify_response(exc.code, detail)
        if status == "exhausted":
            return status, "вендор отказал по лимиту (HTTP %s): %s" % (
                exc.code, detail[:200] or "без тела")
        if status == "invalid":
            return status, "вендор не принимает вход (HTTP %s)" % exc.code
        return "unknown", "вендор вернул HTTP %s: %s" % (exc.code, detail[:200] or "без тела")
    except Exception as exc:  # noqa: BLE001
        return "unknown", "вендор недоступен: %s: %s" % (type(exc).__name__, str(exc)[:120])


# ─────────────────────────────────────────────────────────── сводка

def verdict_for(balance: dict, reserve: float, billable: int = 0,
                idle: bool = False) -> tuple:
    """Вердикт по аккаунту: (вердикт, пояснение).

    ⚠️ **Три состояния остатка различаются явно** (`balance_state`):
    1. **остаток известен** (панель ответила):
       - остаток ≤ запаса ⇒ «почти без очков» ⇒ аккаунт меняем;
       - остаток > запаса ⇒ «жив» (расход токенов тут ни при чём: у аккаунта
         может быть накоплено до 10 000 очков);
    2. **остатка нет** (панель ответила, остаток = 0) ⇒ «почти без очков»;
    3. **остаток НЕИЗВЕСТЕН** (панель не ответила) ⇒ «не знаем» — это **не**
       повод объявлять аккаунт умирающим.

    ⚠️ Живой случай 10.12.2026, 16:37: панель не ответила из-за перезапуска
    тоннеля, сводка упала на эвристику «расход токенов» и объявила живой
    аккаунт с тысячами очков «почти без очков». Теперь «не знаем» ⇒ «не знаем».
    """
    state = str(balance.get("state") or BALANCE_UNKNOWN)
    remaining = balance.get("remaining")
    if state == BALANCE_EMPTY:
        return "почти без очков", "панель: остаток 0 — очки кончились"
    if state == BALANCE_UNKNOWN or remaining is None:
        if idle:
            return "простаивает", "последний запрос давно — расход не растёт"
        return "не знаем", (
            "панель не ответила — остаток неизвестен (это НЕ «умер»); "
            "решает факт отказа 50110")
    try:
        left = float(remaining)
    except (TypeError, ValueError):
        return "не знаем", "остаток нечитаем — панель ответила странно"
    if left <= reserve:
        return "почти без очков", "осталось %s очков (запас %s)" % (left, reserve)
    return "жив", "осталось %s очков, запас %s, расход %s токенов" % (
        left, reserve, billable)



def usage(area_dir: Path, slug: str = "", force: bool = False, network: bool = True) -> dict:
    """Сводка по аккаунту области: кто стоит, с какого момента, расход, порог."""
    rec = store_record(area_dir)
    email = str(rec.get("email") or "")
    generation = rec.get("generation")
    out = {"slug": slug or area_dir.name, "email": email, "generation": generation,
           "installed_at": 0, "billable": 0, "requests": 0, "cache": 0, "last_ms": 0,
           "points": 0, "budget": 0, "remaining": None, "threshold": None,
           "balance_state": BALANCE_UNKNOWN, "expires_at_ms": None,
           "verdict": "нет данных", "why": ""}
    if not email:
        out["why"] = "в области нет записи входа"
        return out
    since = installed_at(area_dir, out["slug"], email, generation)
    out["installed_at"] = since
    remember_account(out["slug"], email, generation, since)
    # Окно расхода — от установки аккаунта, но не раньше суточного сброса
    # очков: вчерашний расход сегодняшними очками не оплачивается.
    since = max(since, day_start_ms())
    burn = burn_since(area_dir, since)
    out["billable"] = int(burn.get("billable") or 0)
    out["requests"] = int(burn.get("requests") or 0)
    out["cache"] = int(burn.get("cache") or 0)
    out["last_ms"] = int(burn.get("last_ms") or 0)
    points = points_today(area_dir, email, force=force, network=network)
    out["points"] = points
    state = load_state()
    manual = int(((state.get("areas") or {}).get(out["slug"]) or {}).get("budget") or 0)
    budget = manual or budget_for(points, state.get("deaths") or [])
    out["budget"] = budget
    # Запас очков: по умолчанию — из скорости расхода (панель) × минуты.
    # Владелец может задать абсолютный запас для области.
    override = ((state.get("areas") or {}).get(out["slug"]) or {}).get("pointsThreshold")
    threshold = float(override) if override else None
    out["threshold"] = threshold
    # ⚠️ Простаивающую область подменять незачем: очки не растут, а аккаунт
    # сгорит зря. Меняем только область, которая сейчас работает.
    last_ms = out["last_ms"]
    idle = bool(last_ms and (time.time() * 1000 - last_ms) > IDLE_GAP_SEC * 1000)
    if not last_ms:
        idle = True
    # Остаток очков — по данным сайта MiniMax: единственный источник правды.
    # `network=False` (горячий путь лечащего) ⇒ берём только кэш: нет свежего
    # замера — остаток неизвестен, а это «не знаем», а не «почти без очков».
    balance = read_balance(area_dir, email, force=force, network=network)
    remaining = balance.get("remaining")
    out["remaining"] = remaining
    out["balance_state"] = balance.get("state")
    # Запас: из скорости расхода (панель) × RESERVE_MINUTES, либо заданный
    # владельцем для области.
    reserve = threshold if threshold else reserve_points(email, remaining)
    out["threshold"] = reserve
    out["expires_at_ms"] = balance.get("expires_at_ms")
    out["verdict"], out["why"] = verdict_for(
        {"state": balance.get("state"), "remaining": remaining},
        reserve, out["billable"], idle)
    return out


def areas_list() -> list:
    """Области из ядра (единый источник правды — конфиг проектов)."""
    core = _core()
    if core is None:
        return []
    try:
        return core.areas() or []
    except Exception:  # noqa: BLE001
        return []


def status(only: str = "", force: bool = False, network: bool = True) -> list:
    """Сводка по всем областям (или по одной)."""
    out = []
    for area in areas_list():
        slug = area.get("slug") or ""
        if only and slug not in (only, "p-" + only):
            continue
        out.append(usage(Path(area.get("dir") or ""), slug, force=force, network=network))
    return out


# ──────────────────────────────────────────────────────────────── CLI

def cmd_status(args) -> int:
    rows = status(args.area, force=bool(getattr(args, "force", False)))
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("областей нет (ядро «МиниГена» недоступно?)")
        return 1
    print("%-14s %-24s %-11s %-11s %-9s %-8s %s" % (
        "область", "аккаунт", "остаток", "расход", "порог", "запросов", "вердикт"))
    for r in rows:
        left = r.get("remaining")
        print("%-14s %-24s %-11s %-11s %-9s %-8s %s" % (
            r["slug"], (r["email"] or "?")[:24],
            ("%.2f" % left) if left is not None else "?",
            r["billable"], r["budget"], r["requests"], r["verdict"]))
    return 0


def cmd_balance(args) -> int:
    """Остаток очков по областям — прямо с сайта MiniMax.

    Это тот же эндпоинт, что и у веб-консоли MiniMax:
    `GET /minimax-cloud/api/v1/credit/details` — леджер дневных грантов.
    """
    rows = status(args.area, force=True)
    if not rows:
        print("областей нет (ядро «МиниГена» недоступно?)")
        return 1
    print("%-14s %-24s %-11s %s" % ("область", "аккаунт", "остаток", "вердикт"))
    for r in rows:
        left = r.get("remaining")
        print("%-14s %-24s %-11s %s" % (
            r["slug"], (r["email"] or "?")[:24],
            ("%.2f" % left) if left is not None else "не узнать", r["verdict"]))
    return 0


def cmd_refresh(args) -> int:
    """Обновить номинал очков по панели (кэш) — для всех областей или одной.

    Номинал нужен лечащему, чтобы выбрать порог расхода, а ходить в панель
    в его горячем пути нельзя. Поэтому панель спрашивает **здесь** (раз в час
    кэш живёт сам), а лечащий берёт значение из кэша.
    """
    rows = status(args.area, force=True, network=True)
    if not rows:
        print("областей нет (ядро «МиниГена» недоступно?)")
        return 1
    for r in rows:
        print("%-14s %-24s очки=%-6s расход=%-10s порог=%-9s %s" % (
            r["slug"], (r["email"] or "?")[:24], r["points"] or "?", r["billable"],
            r["budget"], r["verdict"]))
    return 0


def cmd_probe(args) -> int:
    area_dir = None
    for area in areas_list():
        if area.get("slug") in (args.area, args.area.replace("p-", "")):
            area_dir = Path(area.get("dir") or "")
            break
    if area_dir is None:
        print("область %s не найдена" % args.area)
        return 1
    status_, why = probe(area_dir)
    print("%s: %s — %s" % (args.area, status_, why))
    return 0 if status_ == "ok" else 1


def cmd_learn(args) -> int:
    state = load_state()
    deaths = state.get("deaths") or []
    if args.json:
        print(json.dumps(deaths, ensure_ascii=False, indent=2))
        return 0
    if not deaths:
        print("статистика отказов пуста")
        return 0
    print("%-11s %-6s %-11s %-8s %s" % ("аккаунт", "очки", "расход", "запросов", "когда"))
    for d in deaths[-20:]:
        print("%-11s %-6s %-11s %-8s %s" % (
            str(d.get("email"))[:11], d.get("points"), d.get("burn"),
            d.get("requests"), mtime.fmt_now()))
    for points in sorted({int(d.get("points") or 0) for d in deaths}):
        rows = [d for d in deaths if int(d.get("points") or 0) == points
                and int(d.get("requests") or 0) >= 20]
        burns = sorted(int(d["burn"]) for d in rows)
        if burns:
            print("номинал %s: отказов %d, p25=%s, median=%s, порог=%s" % (
                points, len(burns), burns[max(0, len(burns) // 4)],
                burns[len(burns) // 2], budget_for(points, deaths)))
    return 0


def cmd_set(args) -> int:
    """Порог остатка очков для области (в очках)."""
    state = load_state()
    areas = state.setdefault("areas", {})
    rec = areas.get(args.area) or {}
    rec["pointsThreshold"] = float(args.value)
    areas[args.area] = rec
    save_state(state)
    print("порог области %s = %s очков" % (args.area, args.value))
    return 0


def cmd_set_budget(args) -> int:
    """Порог расхода для области (в биллинговых токенах) — запасной, если
    остаток очков узнать не удалось."""
    state = load_state()
    areas = state.setdefault("areas", {})
    rec = areas.get(args.area) or {}
    rec["budget"] = int(args.value)
    areas[args.area] = rec
    save_state(state)
    print("порог расхода области %s = %s токенов" % (args.area, args.value))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Watchdog очков: расход токенов по аккаунтам и проба аккаунта")
    sub = parser.add_subparsers(dest="cmd")

    p_status = sub.add_parser("status", help="сводка по областям")
    p_status.add_argument("area", nargs="?", default="")
    p_status.add_argument("--json", action="store_true")
    p_status.add_argument("--force", action="store_true",
                          help="обновить номинал очков с панели, не ждать кэш")
    p_status.set_defaults(func=cmd_status)

    p_probe = sub.add_parser("probe", help="проба аккаунта области")
    p_probe.add_argument("area")
    p_probe.set_defaults(func=cmd_probe)

    p_refresh = sub.add_parser("refresh", help="обновить номинал очков по панели (кэш)")
    p_refresh.add_argument("area", nargs="?", default="")
    p_refresh.set_defaults(func=cmd_refresh)

    p_balance = sub.add_parser("balance", help="остаток очков по сайту MiniMax")
    p_balance.add_argument("area", nargs="?", default="")
    p_balance.set_defaults(func=cmd_balance)

    p_learn = sub.add_parser("learn", help="выученная статистика отказов")
    p_learn.add_argument("--json", action="store_true")
    p_learn.set_defaults(func=cmd_learn)

    p_set = sub.add_parser("set", help="порог остатка очков для области (в очках)")
    p_set.add_argument("area")
    p_set.add_argument("value", type=float)
    p_set.set_defaults(func=cmd_set)

    p_setb = sub.add_parser("set-budget",
                             help="порог расхода для области (в токенах, запасной)")
    p_setb.add_argument("area")
    p_setb.add_argument("value", type=int)
    p_setb.set_defaults(func=cmd_set_budget)

    args = parser.parse_args()
    if not getattr(args, "func", None):
        parser.print_help()
        return 1
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
