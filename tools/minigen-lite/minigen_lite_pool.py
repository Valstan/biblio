# -*- coding: utf-8 -*-
r"""Локальный пул аккаунтов MiniMax — чтение карточек и учёт занятости.

**Зачем** (решение владельца от 14.12.2026, ~09:19): сайт КАРМАНА недоступен,
поэтому аккаунты берём **из локального пула на этом компьютере**, а не из
КАРМАНА. Сам пул наполняет параллельная нитка «Пул аккаунтов MiniMax на этом
компьютере»; здесь — только клиентская часть: **прочитать карточки, выбрать
пригодный аккаунт, пометить занятость и снять её**.

## Контракт (фактический, с диска)

Каталог пула: `~/minimax-accounts/pool`
(переопределяется переменной `MINIMAX_LOCAL_POOL`).

**Карточка аккаунта** — отдельный JSON на аккаунт (`0102.json`):

| Поле | Что это | Кто пишет |
|---|---|---|
| `account_id` | идентификатор аккаунта (у нас — почта) | пул |
| `email` | почта входа | пул |
| `access_token` / `refresh_token` | пара токенов | пул |
| `token_expires_in` / `tokens_obtained_at` | жизнь пары | пул |
| `status` | `active` / `exhausted` / `dead` | пул; **клиент** ставит `exhausted`, если сам увидел остаток 0 |
| `dead_reason` | почему пара мёртвая (ответ вендора) | пул; **клиент** — при пометке `dead` |
| `dead_checked_at` | когда пара проверена (`ISO`) | пул; **клиент** — при пометке `dead` |
| `credits_remaining` | остаток очков (`credit/details`) | пул; **клиент** обновляет после своей проверки |
| `credits_checked_at` | когда считали остаток | пул; **клиент** |
| `busy` | `true`/`false` — занятость | **клиент** |
| `busy_until` | ISO-время, до какого аккаунт занят (пусто ⇒ свободен) | **клиент** |
| `busy_by` | кто занял (`minigen-lite`) | **клиент** |
| `created_at` / `updated_at` | ISO-время создания/правки | пул; **клиент** правит `updated_at` |

**Индекс** `pool.json` в том же каталоге: `summary` (`total`, `active`,
`exhausted`, `dead`, `with_token_pair`, `busy`, `credits_remaining_total`) и
`accounts[]` (у каждой записи `account_id`, `email`, `status`,
`credits_remaining`, `busy`/`busy_until`/`busy_by`, `file` — путь к карточке).

⚠️ **Клиент читает каталог целиком (карточки), а не только индекс:** файл
может появиться позже, чем запущен клиент, и индекс может отставать. Каталог
перечитывается при каждом подборе — перезапуск клиента не нужен.

⚠️ **`credits_remaining` приходит строкой с запятой** (`"0,0"`, `"1234,5"`) —
разбираем оба варианта (запятая и точка), пустое/нечисло ⇒ «остаток неизвестен».
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

#: Каталог локального пула.
#:
#: ⚠️ Путь машинный ⇒ в публичном репозитории хранить его нельзя (D-038):
#: по умолчанию — домашний каталог пользователя, переопределяется через
#: `MINIMAX_LOCAL_POOL`.
POOL_DIR = Path(os.environ.get("MINIMAX_LOCAL_POOL",
                               str(Path.home() / "minimax-accounts" / "pool")))
#: Имя индекса пула.
INDEX_NAME = "pool.json"
#: Кто занимает аккаунт в карточке.
BUSY_BY = "minigen-lite"
#: На сколько минут помечаем аккаунт занятым.
#:
#: ⚠️ Это «потолок» жизни сессии, а не её конец: точный срок знает только
#: вендор. Время выбрано с запасом (наблюдаемая жизнь аккаунта — 13–30 мин),
#: чтобы случайно не отдать аккаунт, который ещё работает. Отпускаем занятость
#: сами, как только аккаунт исчерпан или нерабочий (см. `release_busy`).
BUSY_MINUTES = 60

# ─────────────────────────────────────────────────────── правила пула (конфиг)
#:
#: Конфиг правил выбора карточки — отдельный файл рядом с состоянием клиента
#: (`%LOCALAPPDATA%\mcode-web\`), как и остальные настройки лайт-клиента
#: (`minigen-lite-net.json`). Переопределяется переменной окружения
#: `MINIMAX_LITE_POOL_CONFIG`.
POOL_CONFIG_PATH = Path(os.environ.get(
    "MINIMAX_LITE_POOL_CONFIG",
    str(Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
        / "mcode-web" / "minigen-lite-pool.json")))

#: Аккаунты-резервы: общие с десктопом, поэтому клиент берёт их **последними**
#: (решение владельца 15.12.2026: рабочий профиль `080@pochtaminimax.ru`
#: делим с лайт-клиентом — сначала карточка из пула, `080@` только когда пул
#: пуст или карточки не отвечают).
DEFAULT_RESERVED_LAST = ("080@pochtaminimax.ru",)

#: Поле карточки: пара уже отдана КАРМАНУ ⇒ автообновлять её нельзя.
KARMAN_DELIVERED_FIELD = "karman_delivered_at"


#: Поля карточки, в которых живёт пометка «пара мёртвая» (причина + дата
#: проверки). Отдельными полями, а не в общем `pool_note`: их читает и
#: человек, и автоматика (сторож, сводки, отчёты).
DEAD_REASON_FIELD = "dead_reason"
DEAD_CHECKED_FIELD = "dead_checked_at"

#: Честная проба живости: остаток очков (`credit/details`).
CREDIT_URL = "https://agent.minimax.io/minimax-cloud/api/v1/credit/details"
#: ⚠️ **`page_size=100`** — решение владельца 15.12.2026: остаток читаем
#: **только** так. Вендор отдаёт гранты постранично (в теле есть `total_count`),
#: и без параметра список неполный ⇒ остаток выходит заниженным ⇒ «ранняя»
#: замена карточки срабатывает **позже** нужного, а карточка успевает
#: кончиться (живой случай 15.12.2026: остаток 0.00 при непустом гранте).
CREDIT_URL_FULL = CREDIT_URL + "?page_size=100"

#: Устойчивый клиент вендора (`minimax_failover.py`): перебор edge-IP,
#: привязка к физическому Ethernet в обход TUN `happ-xray`, короткие таймауты.
#:
#: ⚠️ **Зачем он здесь** (живой случай 15.12.2026, 12:36–13:24): обычный
#: `urllib` цепляется за **один** адрес; когда вендор рвёт соединение
#: (`WinError 10054`) или TLS-хендшейк виснет, вся подборка кандидатов разом
#: становится «сеть» ⇒ **подмена не происходит** ⇒ профиль остаётся без живой
#: карточки, и нитки падают с 50110. С перебором адресов тот же запрос доходит
#: до вендора (проверено 13:24:55 — сеть ожила, и карточка встала за 2 секунды).
FAILOVER_HINTS = (
    str(Path.home() / "bin" / "minimax_failover.py"),
)


def _load_failover():
    """Загрузить устойчивый клиент вендора (если он есть) — по пути, как модуль.

    ⚠️ Лайт-версия лежит в каталоге программы, а клиент — в `bin` ⇒ обычный
    `import` его не найдёт; берём по явному пути (переменная окружения
    `MINIMAX_FAILOVER_MODULE` → боевой `bin` → `bin` рядом с пользователем).
    """
    env = os.environ.get("MINIMAX_FAILOVER_MODULE")
    candidates = [Path(env)] if env else []
    candidates += [Path(h) for h in FAILOVER_HINTS]
    for path in candidates:
        try:
            if not path.is_file():
                continue
            spec = importlib.util.spec_from_file_location("minimax_failover", str(path))
            if spec is None or spec.loader is None:
                continue
            module = importlib.util.module_from_spec(spec)
            sys.modules["minimax_failover"] = module
            spec.loader.exec_module(module)
            return module
        except Exception:  # noqa: BLE001 — клиент не загрузился ⇒ работаем без него
            continue
    return None


#: Устойчивый клиент вендора (может быть `None` — тогда работаем на urllib).
failover = _load_failover()


# ─────────────────────────────────────────────────────────── мелкие помощники

def now_ms() -> int:
    """Текущее время в миллисекундах."""
    return int(time.time() * 1000)


# ───────────────────────────────────────────────────────── правила (конфиг)

def load_config() -> dict:
    """Правила выбора карточки из конфига клиента.

    Файла нет ⇒ дефолты (встроенные). Файл битый ⇒ тоже дефолты: клиент
    обязан работать, а не падать из-за конфига.
    """
    try:
        data = json.loads(POOL_CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def reserved_last_emails() -> set:
    """Почты аккаунтов-резеров: их клиент берёт **последними**."""
    raw = load_config().get("reserved_last")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raw = list(DEFAULT_RESERVED_LAST)
    out = {str(x).strip().lower() for x in raw if str(x).strip()}
    return out or {x.lower() for x in DEFAULT_RESERVED_LAST}


def is_reserved_last(card: dict) -> bool:
    """Карточка-резерв (общая с десктопом) ⇒ только последний выбор."""
    data = card.get("data") or {}
    email = str(data.get("email") or card_id(card) or "").strip().lower()
    return email in reserved_last_emails()


def delivered_to_karman(card: dict) -> bool:
    """Пара уже отдана КАРМАНУ ⇒ автообновлять её нельзя.

    ⚠️ Правило владельца 15.12.2026: карточки с непустым
    `karman_delivered_at` автообновлять нельзя — свежую пару привозит
    **подача в КАРМАН**. Иначе два потребителя будут драться за один
    refresh (refresh одноразовый).
    """
    data = card.get("data") or {}
    return bool(str(data.get(KARMAN_DELIVERED_FIELD) or "").strip())


def pair_refreshed_by_other(card: dict, known_access: str) -> tuple[bool, str]:
    """Обновил ли токен **второй потребитель** (десктоп)?

    ⚠️ Пара access/refresh у десктопа и лайт-клиента общая, а refresh
    одноразовый ⇒ обновить пару может ровно один владелец карточки. Поэтому
    при 401 первым делом смотрим карточку на диске: если там уже **другой**
    access-токен — значит обновил второй потребитель, и нам надо просто взять
    его, а не искать вендора и не переавторизовываться.

    Возвращает `(обновил_другой, свежий_access)`.
    """
    path = Path(card.get("path") or "")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, ""
    if not isinstance(data, dict):
        return False, ""
    fresh = str(data.get("access_token") or "").strip()
    if fresh and fresh != str(known_access or "").strip():
        return True, fresh
    return False, ""


def pool_dir() -> Path:
    """Каталог пула (может появиться позже — читаем каждый раз)."""
    return Path(os.environ.get("MINIMAX_LOCAL_POOL", str(POOL_DIR)))


def pool_exists() -> bool:
    """Есть ли каталог локального пула.

    ⚠️ Это переключатель источника: **если каталог есть — в КАРМАН не ходим**
    (решение владельца от 14.12.2026: КАРМАН пока не используем).
    """
    try:
        return pool_dir().is_dir()
    except OSError:
        return False


def parse_number(value: Any) -> float | None:
    """Число из строки/числа; «0,0» и «1234,5» — тоже числа. None ⇒ неизвестно."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace(" ", "").replace(",", ".")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def parse_time(value: Any) -> int:
    """ISO-время (или «» ) ⇒ миллисекунды. 0 ⇒ времени нет."""
    if value in (None, "", 0):
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip()
    if not text:
        return 0
    try:
        from datetime import datetime
        return int(datetime.fromisoformat(text).timestamp() * 1000)
    except Exception:  # noqa: BLE001 — не разобрали ⇒ времени нет
        return 0


def iso_now() -> str:
    """Текущее время строкой ISO (как в карточках пула)."""
    from datetime import datetime, timedelta, timezone
    tz = timezone(timedelta(hours=3))
    return datetime.now(tz).isoformat(timespec="seconds")


def iso_at(ms: int) -> str:
    """Время (мс) строкой ISO."""
    from datetime import datetime, timedelta, timezone
    tz = timezone(timedelta(hours=3))
    return datetime.fromtimestamp(ms / 1000.0, tz).isoformat(timespec="seconds")


# ────────────────────────────────────────────────────────────────── чтение

def read_index() -> dict:
    """Индекс пула (`pool.json`) — как есть; `{}` ⇒ индекса нет/битый."""
    try:
        data = json.loads((pool_dir() / INDEX_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_cards() -> list[dict]:
    """Все карточки пула — читаем **каталог целиком**, а не только индекс.

    Каждая карточка: `{"path": Path, "data": {...}}`.
    """
    out: list[dict] = []
    try:
        files = sorted(p for p in pool_dir().glob("*.json") if p.name != INDEX_NAME)
    except OSError:
        return out
    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        if not (data.get("access_token") or data.get("email")):
            continue
        out.append({"path": path, "data": data})
    return out


def card_id(card: dict) -> str:
    """Идентификатор аккаунта из карточки."""
    data = card.get("data") or {}
    return str(data.get("account_id") or data.get("email") or card.get("path"))


def is_busy(card: dict, now: int | None = None) -> bool:
    """Занят ли аккаунт прямо сейчас.

    Занятость — по полю `busy`; срок (`busy_until`) истёк ⇒ аккаунт свободен
    (даже если метка не снята: клиент мог умереть).
    """
    data = card.get("data") or {}
    if not bool(data.get("busy")):
        return False
    until = parse_time(data.get("busy_until"))
    if not until:
        return True
    return until > (now if now is not None else now_ms())


#: Каталог помощника переавторизации: **штатный**, рядом с `refresh_pairs.py`
#: (каталог `minimax_pool_refresh` в `~/bin`): `restore_run.process()` входит
#: по паролю и сам обновляет карточку пула.
#:
#: ⚠️ Раньше дефолтом был **артефакт другой нитки** (каталог
#: `80423d27-Восстановление токенов старых аккаунтов`) — там лежит
#: `restore.py` с обменом `refresh_token`, и этот путь был
#: **исполняемым** при `reauth()`. Решение владельца 15.12.2026: обмен
#: `refresh_token` убран совсем, а путь к помощнику не должен зависеть от
#: чужих артефактов (их могут убрать чисткой). Переопределяется
#: переменной окружения `MINIMAX_REAUTH_HELPER`.
REAUTH_HELPER_DIR = os.environ.get(
    "MINIMAX_REAUTH_HELPER",
    str(Path.home() / "bin" / "minimax_pool_refresh"))



def reauth(card: dict) -> tuple[bool, str]:
    """Переавторизовать аккаунт, у которого refresh недействителен.

    ⚠️ **Refresh-токен одноразовый**: второй вызов даёт `invalid_grant` ⇒ пара
    мертва, аккаунт надо входить заново (у старых jino-ящиков пароль аккаунта
    MiniMax и пароль почты — `Metro@2000`; карточка хранит и то и другое).

    Используем **готового** помощника из нитки «Восстановление токенов старых
    аккаунтов» (`restore_run.process`): он входит по паролю и **сам обновляет
        карточку** пула. Своего дубля не пишем.

    Возвращает `(ok, причина)`.
    """
    # ⚠️ **Карточку, отданную КАРМАНУ, клиент НЕ переавторизовывает**
    # (правило владельца 15.12.2026): все 151 карточка помечены
    # `karman_delivered_at`, свежую пару привозит подача в КАРМАН. Иначе
    # десктоп и клиент будут драться за один одноразовый refresh.
    if delivered_to_karman(card):
        return False, ("карточка передана в КАРМАН (%s) — свежую пару привозит "
                       "подача КАРМАНА; автообновлять нельзя"
                       % KARMAN_DELIVERED_FIELD)
    # ⚠️ **Резервный аккаунт — общий с десктопом**: переавторизацию делает его
    # владелец, не клиент (иначе пара разъедется между двумя потребителями).
    if is_reserved_last(card):
        return False, ("аккаунт-резерв (общий с десктопом) — переавторизацию "
                       "делает его владелец, не клиент")
    helper_dir = Path(os.environ.get("MINIMAX_REAUTH_HELPER", str(REAUTH_HELPER_DIR)))
    if not helper_dir.is_dir():
        return False, ("помощник переавторизации не найден (%s) — задайте "
                       "MINIMAX_REAUTH_HELPER" % helper_dir)
    if str(helper_dir) not in sys.path:
        sys.path.insert(0, str(helper_dir))
    try:
        import restore_run  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return False, "помощник не импортируется: %s: %s" % (type(exc).__name__, exc)
    data = card.get("data") or {}
    target = {
        "email": data.get("email") or "",
        "mailbox_password": data.get("mailbox_password") or "Metro@2000",
        "minimax_password": data.get("minimax_password") or "Metro@2000",
    }
    try:
        state = restore_run.load_state() if hasattr(restore_run, "load_state") else {}
        result = restore_run.process(state, target, use_refresh=False)
    except Exception as exc:  # noqa: BLE001
        return False, "переавторизация не удалась: %s: %s" % (type(exc).__name__, exc)
    ok = str(result or "").lower().startswith(("ok", "готов", "готово", "done"))
    return ok, "переавторизация: %s" % (result or "—")


#: Сколько живёт пара токенов, если карточка не сказала (12 ч — как у вендора:
#: `token_expires_in` в карточках пула = 43200 с).
DEFAULT_PAIR_TTL_MS = 12 * 60 * 60 * 1000
#: Минимальный срок, который мы даём свежей записи входа: десктоп должен успеть
#: обновить access-токен по refresh-токену (он одноразовый, но рабочий).
MIN_PAIR_LIFETIME_MS = 5 * 60 * 1000


def token_expired(card: dict, now: int | None = None) -> tuple[bool, str]:
    """Истёк ли токен карточки — считаем **локально**, по данным карточки.

    ⚠️ Решение владельца 15.12.2026, 17:30: у аккаунта **ОДИН** токен; срок его
    жизни — `token_expires_in` (у нас 43200 с = **12 часов**, не сутки) от
    момента получения `tokens_obtained_at`. Обращения к вендору для
    предпроверки **не делаются**: карточка с истёкшим токеном просто не
    выдаётся потребителю.

    Возвращает `(истёк, причина)`.
    """
    data = card.get("data") or {}
    moment = now if now is not None else now_ms()
    obtained = parse_time(data.get("tokens_obtained_at"))
    ttl = parse_number(data.get("token_expires_in"))
    if not obtained:
        return False, "время получения токена неизвестно — считаем живым"
    if not ttl:
        return False, "срок жизни токена неизвестен — считаем живым"
    expiry = int(obtained + float(ttl) * 1000)
    if expiry <= moment:
        return True, ("токен истёк %s (получен %s, срок %d с)"
                      % (iso_at(expiry), str(data.get("tokens_obtained_at") or "?"),
                         int(float(ttl))))
    return False, "токен жив до %s" % iso_at(expiry)


def pair_expiry_ms(card: dict, now: int | None = None) -> int:
    """**Абсолютный срок жизни access-токена карточки (мс).**

    ⚠️ **Почему этот помощник нужен (живой случай 14.12.2026, 17:19)**:
    `token_expires_in` в карточках пула — это **СЕКУНДЫ** (43200 = 12 ч).
    Раньше lite-клиент отдавал это значение в `expiresAtMs` записи входа
    (а там единицы — **миллисекунды**) ⇒ в стор профиля попадала запись с
    `expiresAtMs = 43200`, то есть **просроченная с 1 января 1970 года**.
    Десктоп такой вход не берёт ⇒ подмена «вроде состоялась», а десктоп
    продолжал работать на прежнем (исчерпанном) аккаунте и снова падал с 50110.

    Правило: `expiresAtMs` = «когда пара получена» + её срок жизни, но **не
    меньше** `now + MIN_PAIR_LIFETIME_MS` (иначе десктоп сразу сочтёт запись
    мёртвой и не успеет обновить токен).

    Возвращает 0, если срок вычислить не из чего (тогда клиент ставит свой).
    """
    data = card.get("data") or {}
    moment = now if now is not None else now_ms()
    ttl_ms = DEFAULT_PAIR_TTL_MS
    raw_ttl = parse_number(data.get("token_expires_in"))
    if raw_ttl:
        try:
            ttl_ms = int(float(raw_ttl) * 1000)
        except (TypeError, ValueError):
            ttl_ms = DEFAULT_PAIR_TTL_MS
    if ttl_ms <= 0:
        ttl_ms = DEFAULT_PAIR_TTL_MS
    obtained = parse_time(data.get("tokens_obtained_at"))
    base = obtained or moment
    expiry = base + ttl_ms
    if expiry <= moment:
        # Access-токен старше своего срока: оставляем десктопу окно на обновление
        # по refresh-токену (он одноразовый, но рабочий).
        expiry = moment + min(ttl_ms, MIN_PAIR_LIFETIME_MS)
    return int(expiry)


def token_alive(access: str) -> tuple[bool, str]:
    """Живость токена по `GET credit/details` (единственный честный признак).

    ⚠️ Панель `signin/status` сейчас отдаёт HTTP 500 **всем**, включая рабочий
    токен ⇒ «панель не отвечает» ≠ «токен мёртв». `credit/details` отвечает
    честно: HTTP 200 — живой, 401/`invalid_grant` — мёртвый.

    Остаток при этом может быть нулевым — это нормально (очки не считаем).

    ⚠️ Для **отбора кандидата** этого мало: `credit/details` отвечает HTTP 200
    и на **пустом** аккаунте (остаток 0 в теле) ⇒ «живой» по коду ответа ≠
    «есть чем платить». Поэтому для отбора есть `token_state` — он смотрит и
    остаток (см. решение владельца 15.12.2026).
    """
    state = token_state(access)
    return state["state"] == "alive", state["why"]


def token_state(access: str) -> dict:
    """Честная проба пары: `state` / `why` / `remaining` / `status`.

    ⚠️ **Остаток берём из ЖИВОГО ответа вендора**, а не из счётчика в карточке:
    счётчик в карточке устаревает (его обновляет отдельный проход пула), а
    вендор отвечает мгновенно. Решение владельца 15.12.2026: карточка с
    остатком 0 в стор **не устанавливается** ⇒ помечается `exhausted`, и
    берётся следующая.

    Состояния:

    * `alive` — вендор ответил 200 и остаток больше нуля (пара работает);
    * `empty` — 200, но остаток 0 ⇒ **аккаунт пуст**; либо 402/1008;
    * `dead` — 401/403 ⇒ пара **не принимается** (протухла). **Аккаунт не
      мёртв** — нужна переавторизация по паролю;
    * `network` — ответа нет (таймаут/обрыв/TLS) ⇒ это **сеть**, а **не**
      вердикт о токене: карточку выбрасывать нельзя;
    * `unknown` — иной код ⇒ «не знаю», но **не** «мёртв».

    ⚠️ Панель `signin/status` признаком жизни **не является**: вендор отдаёт
    ей HTTP 200 с `base_resp.status_code=1406010471` («Daily check-in Credits
    are currently unavailable for this account») **всем**, включая живых
    (проверено 15.12.2026 на трёх боевых областях).
    """
    if not access:
        return {"state": "dead", "why": "нет access-токена", "remaining": None,
                "status": 0}
    headers = {"Accept": "application/json", "Authorization": "Bearer " + access}
    # ⚠️ **Устойчивый клиент** (перебор edge-IP, Ethernet в обход TUN): обычный
    # urllib при обрыве вендора роняет всю подборку кандидатов разом (живой
    # случай 15.12.2026, 12:36–13:24: подмена не шла почти час из-за
    # `WinError 10054`).
    if failover is not None:
        result = failover.request(CREDIT_URL_FULL, headers=headers, method="GET")
        if result.network_error:
            return {"state": "network", "why": "сеть: %s" % result.error,
                    "remaining": None, "status": 0}
        return _parse_credit_body(int(result.status or 0), result.text)
    # Запасной путь — обычный urllib (клиента нет).
    try:
        req = urllib.request.Request(CREDIT_URL_FULL, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
            status = int(resp.status or 0)
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")[:160]
        except Exception:  # noqa: BLE001
            detail = ""
        return _parse_credit_body(int(exc.code or 0), detail)
    except Exception as exc:  # noqa: BLE001 — сеть/таймаут ⇒ «не знаем»
        return {"state": "network",
                "why": "credit/details: %s: %s" % (type(exc).__name__, str(exc)[:80]),
                "remaining": None, "status": 0}
    return _parse_credit_body(status, raw)


def _parse_credit_body(status: int, raw: str) -> dict:
    """Разобрать ответ `credit/details` ⇒ `state` / `why` / `remaining`.

    Общая часть для обоих путей (устойчивый клиент и обычный urllib):
    `200` + остаток > 0 ⇒ `alive`; `200` + остаток 0 ⇒ `empty`;
    `402/1008` ⇒ `empty`; `401/403` ⇒ `dead`; прочее ⇒ `unknown`.
    """
    if status == 200:
        try:
            payload = json.loads(raw)
        except ValueError:
            payload = {}
        details = payload.get("details") if isinstance(payload, dict) else None
        if not isinstance(details, list):
            # ⚠️ **Аккаунт без единого начисления** отдаёт `{"total_count": 0}` —
            # ключа `details` нет вовсе (живой замер 16.12.2026). Это **не**
            # «не знаю», а «кредитов нет» ⇒ остаток 0. «Неизвестным»
            # остаётся только неполный леджер. Иначе карточка с нулём
            # начислений читалась как «остаток неизвестен» ⇒ решение
            # «пусто / живо» уходило от живого ответа вендора.
            try:
                total_count = int(payload.get("total_count"))  # type: ignore[union-attr]
            except (AttributeError, TypeError, ValueError):
                total_count = None
            if total_count == 0:
                return {"state": "empty",
                        "why": "credit/details: 200, начислений нет (total_count=0)",
                        "remaining": 0.0, "status": status}
            return {"state": "unknown", "why": "credit/details: 200, но без остатка",
                    "remaining": None, "status": status}
        # ⚠️ **Полнота леджера** (правило владельца 16.12.2026): остаток читается
        # **только до `total_count`**. Панель отдаёт гранты постранично; если
        # пришло меньше строк, чем показывает счётчик, — остаток **неизвестен**,
        # а не ноль. «Не знаю» — это не «пусто».
        try:
            total_count = int(payload.get("total_count"))  # type: ignore[union-attr]
        except (AttributeError, TypeError, ValueError):
            total_count = None
        if total_count is not None and len(details) < total_count:
            return {"state": "unknown",
                    "why": "credit/details: 200, неполный леджер (%d из %d грантов)"
                           % (len(details), total_count),
                    "remaining": None, "status": status, "total_count": total_count,
                    "nearest_expire_ms": None}
        remaining = 0.0
        nearest_expire = None
        for row in details:
            if not isinstance(row, dict):
                continue
            try:
                left = float(row.get("remaining_amount") or 0)
            except (TypeError, ValueError):
                continue
            remaining += left
            if left > 0:
                # ⚠️ **FIFO по ближайшему к сгоранию гранту**: из ЖИВОГО леджера
                # берём срок ближайшего гранта с ненулевым остатком.
                try:
                    exp = int(row.get("expire_at_ms") or 0)
                except (TypeError, ValueError):
                    exp = 0
                if exp and (nearest_expire is None or exp < nearest_expire):
                    nearest_expire = exp
        remaining = round(remaining, 2)
        if remaining <= 0:
            # ⚠️ Ответ 200, а очек нет ⇒ аккаунт пуст. Именно этот случай раньше
            # проскакивал как «живой» (HTTP 200 = живой) ⇒ в стор вставала пустая
            # карточка ⇒ нитка ловила 50110.
            return {"state": "empty", "why": "credit/details: 200, остаток 0 — аккаунт пуст",
                    "remaining": 0.0, "status": status, "total_count": total_count,
                    "nearest_expire_ms": None}
        return {"state": "alive", "why": "credit/details: 200, остаток %.2f" % remaining,
                "remaining": remaining, "status": status, "total_count": total_count,
                "nearest_expire_ms": nearest_expire}
    low = (raw or "").lower()
    if status in (401, 403) or "invalid_grant" in low:
        return {"state": "dead",
                "why": "credit/details: HTTP %s %s" % (status, (raw or "")[:120].replace("\n", " ")),
                "remaining": None, "status": status}
    if status == 402 or "1008" in low or "insufficient" in low:
        return {"state": "empty",
                "why": "credit/details: HTTP %s %s" % (status, (raw or "")[:120].replace("\n", " ")),
                "remaining": 0.0, "status": status}
    return {"state": "unknown",
            "why": "credit/details: HTTP %s %s" % (status, (raw or "")[:120].replace("\n", " ")),
            "remaining": None, "status": status}


def vendor_remaining(access: str) -> float | None:
    """Настоящий остаток очков аккаунта — `credit/details?page_size=100`.

    ⚠️ Идёт **устойчивым клиентом** (перебор edge-IP, Ethernet в обход TUN):
    обычный urllib цепляется за один адрес, и когда вендор рвёт соединение,
    остаток не читается вовсе ⇒ «остаток не узнали» ⇒ досрочная замена не
    срабатывает (живой случай 15.12.2026, 12:36–13:24: подмены не было
    почти час).

    `None` — остаток **не узнали** (сеть/вендор недоступен). Это **не** вердикт:
    карточку выбрасывать нельзя.
    """
    if not access:
        return None
    headers = {"Accept": "application/json", "Authorization": "Bearer " + access}
    if failover is not None:
        result = failover.request(CREDIT_URL_FULL, headers=headers, method="GET")
        if result.network_error:
            return None
        parsed = _parse_credit_body(int(result.status or 0), result.text)
    else:
        try:
            req = urllib.request.Request(CREDIT_URL_FULL, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8", "replace")
                status = int(resp.status or 0)
        except Exception:  # noqa: BLE001 — сеть ⇒ остаток не узнали
            return None
        parsed = _parse_credit_body(status, raw)
    value = parsed.get("remaining")
    return float(value) if value is not None else None


def today_str(at_ms: int | None = None) -> str:
    """Сегодняшняя дата по Москве (`YYYY-MM-DD`) — ключ дневного учёта."""
    from datetime import datetime, timedelta, timezone
    tz = timezone(timedelta(hours=3))
    moment = datetime.fromtimestamp((at_ms if at_ms is not None
                                     else now_ms()) / 1000.0, tz)
    return moment.strftime("%Y-%m-%d")


def daily_used_file(day: str | None = None) -> Path:
    """Файл дневного учёта: `pool/used-YYYY-MM-DD.json`."""
    return pool_dir() / ("used-%s.json" % (day or today_str()))


def read_daily_used(day: str | None = None) -> set:
    """Аккаунты, выданные сегодня (из файла дневного учёта)."""
    path = daily_used_file(day)
    out: set = set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    rows = data.get("used") if isinstance(data, dict) else None
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, dict):
                ident = row.get("account_id") or row.get("email")
                if ident:
                    out.add(str(ident))
    return out


def write_daily_used(day: str | None = None) -> bool:
    """Пересчитать `pool/used-YYYY-MM-DD.json` по карточкам."""
    day = day or today_str()
    rows = []
    for card in read_cards():
        data = card.get("data") or {}
        if day in _used_days(data):
            rows.append({
                "account_id": card_id(card),
                "email": data.get("email") or "",
                "at": data.get("last_used_at") or "",
                "file": Path(card.get("path") or "").name,
            })
    payload = {"date": day, "used": rows, "updated_at": iso_now()}
    try:
        path = daily_used_file(day)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(path)
        return True
    except OSError:
        return False


def _used_days(data: dict) -> set:
    """Даты использования аккаунта из карточки (`used_on` — список или строка)."""
    raw = data.get("used_on")
    out: set = set()
    if isinstance(raw, str):
        if raw.strip():
            out.add(raw.strip())
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and item.strip():
                out.add(item.strip())
    return out


def used_today(card: dict, now: int | None = None) -> bool:
    """Использован ли аккаунт **сегодня**.

    ⚠️ Правило владельца (14.12.2026): сегодняшний аккаунт повторно сегодня
    не выдаём; на следующий день он снова доступен. Учитываем и карточку
    (`used_on`), и дневной файл `used-YYYY-MM-DD.json`.
    """
    day = today_str(now)
    data = card.get("data") or {}
    if day in _used_days(data):
        return True
    return card_id(card) in read_daily_used(day)


def mark_used(card: dict, reason: str = "") -> bool:
    """Отметить аккаунт использованным сегодня (`used_on` + `last_used_at`).

    Плюс дневной файл `pool/used-YYYY-MM-DD.json` — по нему видно, что сегодня
    уже выдавали.
    """
    day = today_str()
    data = dict(card.get("data") or {})
    days = sorted(_used_days(data) | {day})
    data["used_on"] = days
    data["last_used_at"] = iso_now()
    if reason:
        data["last_used_reason"] = reason
    card["data"] = data
    ok = _write_json(Path(card.get("path") or ""), data)
    if ok:
        write_daily_used(day)
        refresh_index()
    return ok


def used_count_today(now: int | None = None) -> int:
    """Сколько аккаунтов сегодня уже использовано."""
    return len(read_daily_used(today_str(now)))


def is_usable(card: dict, now: int | None = None) -> tuple[bool, str]:
    """Пригоден ли аккаунт к выдаче — и почему нет, если не пригоден.

    ⚠️ **Правила владельца от 14.12.2026 (обновлённые):**

    * **очки не считаем** — `credits_remaining` может показывать ноль у
      рабочего аккаунта ⇒ **не фильтруем** по нему и **не ставим** аккаунт
      «исчерпанным» только из-за нулевого счётчика. Пригодность определяется
      **фактом работы** (ответ вендора), а не счётчиком;
    * **токен истёк — не выдаём** (решение владельца 15.12.2026, 17:30): срок
      считаем **локально** по карточке (`tokens_obtained_at + token_expires_in`,
      у нас 43200 с = 12 ч), к вендору за предпроверкой не ходим;
    * `status = dead` ⇒ не выдаём (токен не принимают вовсе);
    * `status = exhausted` ⇒ **выдаём** (счётчик врёт; если аккаунт окажется
      пустым — вендор скажет, и мы его отпустим);
    * сегодня уже использованный ⇒ не выдаём;
    * занятый ⇒ не выдаём (срок истёк ⇒ свободен).
    """
    data = card.get("data") or {}
    status = str(data.get("status") or "").strip().lower()
    if status == "dead":
        reason = str(data.get(DEAD_REASON_FIELD) or "").strip()
        checked = str(data.get(DEAD_CHECKED_FIELD) or "").strip()
        return False, ("статус dead (токен не принимают)%s%s" % (
            (" — " + reason) if reason else "",
            (" [проверено %s]" % checked) if checked else ""))
    expired, why_expired = token_expired(card, now)
    if expired:
        return False, why_expired
    if is_busy(card, now):
        return False, "занят до %s" % (data.get("busy_until") or "?")
    if used_today(card, now):
        return False, "использован сегодня"
    if not (data.get("access_token") or "").strip():
        return False, "нет access-токена"
    return True, "пригоден"


# ── живой остаток (источник истины по «пусто / живо») ───────────────────────
#
# ⚠️ **Почему не поле карточки.** `credits_remaining` в карточках — снимок
# прошлой проверки (живой замер 16.12.2026: у карточки `10.json` в 11:10
# записано `0,0`, а живой остаток аккаунта — сотни очков). Истина — леджер
# начислений `credit/details`; `None` означает «не знаю» (сеть/401), а **не**
# «ноль».

#: Кэш «токен → живой остаток» на процесс (120 с).
_LIVE_REMAINING_CACHE: dict = {}
_LIVE_REMAINING_TTL_S = 120
#: Сколько кандидатов максимум опрашиваем живьём за один выбор (ограничение
#: нагрузки на вендор: карточек в пуле много).
LIVE_PROBE_LIMIT = 8


def live_state(access: str, force: bool = False) -> dict:
    """Живой леджер аккаунта: остаток + срок ближайшего к сгоранию гранта.

    `remaining` — None означает «не знаю» (сеть/неполный леджер/мёртвая пара),
    это **не** «ноль». `nearest_expire_ms` — срок ближайшего гранта с ненулевым
    остатком (нужен для FIFO-выбора).
    """
    if not access:
        return {"remaining": None, "nearest_expire_ms": None, "why": "нет access-токена"}
    now = time.time()
    cached = _LIVE_REMAINING_CACHE.get(access)
    if (not force and isinstance(cached, tuple)
            and now - cached[0] < _LIVE_REMAINING_TTL_S):
        return cached[1]
    out = {"remaining": None, "nearest_expire_ms": None, "why": ""}
    try:
        state = token_state(access)
        remaining = state.get("remaining")
        out["remaining"] = float(remaining) if remaining is not None else None
        out["nearest_expire_ms"] = state.get("nearest_expire_ms")
        out["why"] = str(state.get("why") or "")
    except Exception as exc:  # noqa: BLE001 — сеть/вендор ⇒ «не знаю», а не «ноль»
        out["why"] = "%s: %s" % (type(exc).__name__, str(exc)[:100])
    _LIVE_REMAINING_CACHE[access] = (now, out)
    return out


def live_remaining(access: str, force: bool = False) -> float | None:
    """Живой остаток аккаунта (`credit/details`) — либо None («не знаю»)."""
    if not access:
        return None
    return live_state(access, force=force).get("remaining")


def _pick_by_live_remaining(rows: list) -> tuple:
    """Выбрать карточку по **живому** остатку (ограниченное число проб).

    Возвращает `(карточка, пояснение)` либо `(None, "")`.

    Правила (решение владельца 16.12.2026):
    * остаток > 0 ⇒ карточка годится. Среди таких берём **FIFO по ближайшему
      к сгоранию гранту**: чей грант сгорает раньше — тот раньше и уходит в
      работу (иначе грант сгорит зря);
    * остаток **0 ⇒ карточка пуста, её НЕ выдаём** (второй раз пробовать
      бессмысленно; `signin/claim` клиент не зовёт никогда);
    * остаток неизвестен («не знаю») ⇒ это **не** «пусто»: карточка не
      отвергается, но и не выигрывает у карточки с живыми кредитами.
    """
    probes = 0
    unknown = None
    alive: list = []
    for _known, _rem, _path, card in rows:
        if probes >= LIVE_PROBE_LIMIT:
            break
        probes += 1
        data = card.get("data") or {}
        access = str(data.get("access_token") or "")
        state = live_state(access)
        value = state.get("remaining")
        if value is None:
            if unknown is None:
                unknown = card
            continue
        if value <= 0:
            # ⚠️ Живой остаток 0 ⇒ карточку **не выдаём**. Возвращаем её
            # вызывающему: он пометит её `exhausted` (занятость снимется,
            # «выдана сегодня» поставится) и возьмёт следующую карточку.
            return card, "живой остаток 0,00"
        alive.append((state.get("nearest_expire_ms"), value, card))
    if alive:
        # FIFO: ближайший к сгоранию грант — первым; без известного срока — в конец.
        def _key(row):
            exp = row[0]
            try:
                exp = int(exp) if exp else 0
            except (TypeError, ValueError):
                exp = 0
            return (0 if exp else 1, exp or 0, -row[1])
        alive.sort(key=_key)
        exp, value, card = alive[0]
        note = "живой остаток %.2f" % value
        if exp:
            try:
                note += ", ближайший грант сгорает %s" % time.strftime(
                    "%d.%m %H:%M", time.localtime(int(exp) / 1000))
            except Exception:  # noqa: BLE001
                pass
        return card, note
    if unknown is not None:
        return unknown, "живой остаток неизвестен"
    return None, ""


def pick_account(now: int | None = None,
                 skip_ids: set | None = None) -> tuple[dict | None, str]:
    """Выбрать аккаунт из локального пула: первый пригодный.

    ⚠️ **Порядок — по ЖИВОМУ остатку, а не по записанному в карточке полю.**
    Записанное `credits_remaining` — снимок прошлой проверки: у карточки
    `10.json` в 11:10 записано `0,0`, а живой остаток аккаунта — сотни очков
    (живой замер 16.12.2026). По записанному полю такая карточка
    опускалась в конец выдачи, а карточка с записанным «+400», у которой живой
    остаток 0, шла **первой** ⇒ потребителю уходил заведомо пустой аккаунт
    (⇒ 50110). Источник истины — `credit/details` (`token_state`).

    Записанное поле осталось подсказкой порядка **опроса** (чтобы не стучать
    к вендору по всем 161 карточке) и запасным вариантом, когда живой леджер
    недоступен (сеть/401 — это «не знаю», а не «ноль»).

    ⚠️ **Два уровня (решение владельца 15.12.2026).** Рабочий профиль
    `080@pochtaminimax.ru` общий с десктопом ⇒ клиент берёт его **последним
    резервом**: сначала обычные карточки, и только если обычных не осталось
    (пул пуст или они не отвечают) — резервную. Поэтому кандидаты делятся на
    два яруса, и резервный ярус рассматривается только при пустом первом.
    """
    now = now if now is not None else now_ms()
    skip = {str(s) for s in (skip_ids or set())}
    cards = read_cards()
    if not cards:
        return None, "локальный пул пуст (карточек нет)"
    reasons: list[str] = []
    normal: list = []
    reserved: list = []
    for card in cards:
        ok, why = is_usable(card, now)
        if not ok:
            reasons.append("%s: %s" % (card_id(card), why))
            continue
        if card_id(card) in skip:
            reasons.append("%s: помечен клиентом как нерабочий" % card_id(card))
            continue
        recorded = parse_number((card.get("data") or {}).get("credits_remaining"))
        row = (0 if recorded is None else 1, recorded or 0.0,
               str(card.get("path")), card)
        (reserved if is_reserved_last(card) else normal).append(row)
    normal.sort(key=lambda row: (-row[0], -row[1], row[2]))
    reserved.sort(key=lambda row: (-row[0], -row[1], row[2]))
    for tier, rows in (("обычные", normal), ("РЕЗЕРВ", reserved)):
        picked = _pick_by_live_remaining(rows)
        # ⚠️ Помощник возвращает `(None, "")`, когда пригодных нет — раньше это
        # падало в `card_id(None)` (сегодня так и случилось: все токены пула
        # истекли, пригодных карточек нет).
        if not picked or picked[0] is None:
            continue
        card, note = picked
        if tier == "РЕЗЕРВ":
            # ⚠️ Резерв: обычных карточек не осталось — берём аккаунт, общий с
            # десктопом. Это осознанный последний выбор, а не ошибка.
            return card, ("локальный пул: %s — РЕЗЕРВ (общий с десктопом; обычных "
                          "карточек не осталось), %s" % (card_id(card), note))
        return card, "локальный пул: %s (%s)" % (card_id(card), note)
    return None, ("локальный пул исчерпан — пригодных нет: " + "; ".join(reasons[:6]))


# ─────────────────────────────────────────────────────────────────── запись

def _write_json(path: Path, data: dict) -> bool:
    """Записать JSON атомарно (через .tmp) — файл читает и пул, и клиент."""
    try:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return True
    except OSError:
        return False


def _update_card(card: dict, changes: dict) -> bool:
    """Внести правку в карточку (файл целиком переписывается)."""
    path = Path(card.get("path") or "")
    data = dict(card.get("data") or {})
    data.update(changes)
    data["updated_at"] = iso_now()
    card["data"] = data
    return _write_json(path, data)


def mark_busy(card: dict, minutes: int = BUSY_MINUTES,
               by: str = BUSY_BY) -> bool:
    """Пометить аккаунт занятым (мы его взяли)."""
    ok = _update_card(card, {
        "busy": True,
        "busy_until": iso_at(now_ms() + int(minutes) * 60_000),
        "busy_by": by,
    })
    if ok:
        refresh_index()
    return ok


def release_busy(card: dict, reason: str = "", remaining: float | None = None,
                 status: str = "") -> bool:
    """Снять занятость (аккаунт исчерпан / нерабочий / сессия оборвалась).

    `remaining` — свежий остаток (`credit/details`): пишем его в карточку.

    ⚠️ **Остаток НЕ решает, исчерпан ли аккаунт** (правило владельца от
    14.12.2026): счётчик может показывать ноль у рабочего аккаунта ⇒
    `status = exhausted` по нему **не ставим**. Статус меняет только вендор
    своим ответом (смену статуса делает наполняющая пул нитка).
    """
    changes: dict[str, Any] = {
        "busy": False,
        "busy_until": "",
        "busy_by": "",
    }
    if remaining is not None:
        changes["credits_remaining"] = ("%.1f" % float(remaining)).replace(".", ",")
        changes["credits_checked_at"] = iso_now()
    if status:
        changes["status"] = status
    ok = _update_card(card, changes)
    if ok:
        refresh_index()
    return ok


def mark_dead(card: dict, reason: str = "", checked_at: str = "") -> bool:
    """Пометить пару мёртвой: карточка перестаёт выдаваться.

    ⚠️ **Правило владельца (14.12.2026):** пара, которую вендор не принимает
    (`credit/details` → 401), в выдачу не уходит. Поэтому `status` становится
    `dead` — `is_usable` такой статус не выдаёт (см. `is_usable`).

    Причину и дату проверки кладём **отдельными полями** (`dead_reason`,
    `dead_checked_at`), а не в общий `pool_note`: их читает и человек, и
    автоматика (сторож, сводки, отчёты). **Карточка не удаляется** — пару можно
    восстановить входом по паролю (`reauth`, см. `clear_dead`).
    """
    changes: dict[str, Any] = {
        "status": "dead",
        DEAD_REASON_FIELD: reason or "пара не принимается вендором (credit/details: 401)",
        DEAD_CHECKED_FIELD: checked_at or iso_now(),
    }
    ok = _update_card(card, changes)
    if ok:
        refresh_index()
    return ok


def clear_dead(card: dict, status: str = "") -> bool:
    """Снять пометку «пара мёртвая» (после успешной переавторизации).

    `status` задаётся явно, когда он известен. Если не задан — остаётся текущий
    статус карточки, а «dead» (если он был) снимается в `active`: пара, которую
    только что переавторизовали, мёртвой больше не является.
    """
    data = card.get("data") or {}
    changes: dict[str, Any] = {
        DEAD_REASON_FIELD: "",
        DEAD_CHECKED_FIELD: "",
    }
    if status:
        changes["status"] = status
    elif str(data.get("status") or "").strip().lower() == "dead":
        changes["status"] = "active"
    ok = _update_card(card, changes)
    if ok:
        refresh_index()
    return ok


def dead_pairs() -> list[dict]:
    """Все карточки с пометкой «мёртвая пара» — для сводок и отчётов."""
    out: list[dict] = []
    for card in read_cards():
        data = card.get("data") or {}
        if str(data.get("status") or "").strip().lower() != "dead":
            continue
        out.append({
            "account_id": card_id(card),
            "file": Path(card.get("path") or "").name,
            "reason": str(data.get(DEAD_REASON_FIELD) or ""),
            "checked_at": str(data.get(DEAD_CHECKED_FIELD) or ""),
            "busy": bool(data.get("busy")),
            "busy_by": str(data.get("busy_by") or ""),
            "used_on": sorted(_used_days(data)),
        })
    return out


def refresh_index(cards: list[dict] | None = None) -> bool:
    """Обновить индекс `pool.json` под текущее состояние карточек.

    ⚠️ Индекс переписывается **с сохранением чужих полей**: читаем текущий,
    меняем только свои (`status`, `credits_remaining`, `busy*`) и сводку.
    Иначе можно затереть работу нитки, наполняющей пул.
    """
    path = pool_dir() / INDEX_NAME
    cards = cards if cards is not None else read_cards()
    index = read_index()
    if not isinstance(index, dict):
        index = {}
    accounts = index.get("accounts")
    if not isinstance(accounts, list):
        accounts = []
    by_id = {}
    for card in cards:
        by_id[card_id(card)] = card
    total = active = exhausted = dead = busy = with_pair = 0
    used_today_count = 0
    credits_total = 0.0
    day = today_str()
    for entry in accounts:
        if not isinstance(entry, dict):
            continue
        card = by_id.get(str(entry.get("account_id") or entry.get("email") or ""))
        if card is None:
            continue
        data = card.get("data") or {}
        entry["status"] = data.get("status") or entry.get("status")
        entry["credits_remaining"] = data.get("credits_remaining")
        entry["busy"] = bool(data.get("busy"))
        entry["busy_until"] = data.get("busy_until") or ""
        entry["busy_by"] = data.get("busy_by") or ""
        # ⚠️ Дневной учёт — тоже в индексе (14.12.2026): по карточке видно,
        # что аккаунт уже выдавали сегодня; по индексу — то же самое, не
        # открывая карточки.
        days = sorted(_used_days(data))
        entry["used_on"] = days
        entry["last_used_at"] = data.get("last_used_at") or ""
        if day in days:
            used_today_count += 1
        total += 1
        status = str(entry.get("status") or "").lower()
        if status == "active":
            active += 1
        elif status == "exhausted":
            exhausted += 1
        elif status == "dead":
            dead += 1
        if entry["busy"]:
            busy += 1
        if data.get("access_token"):
            with_pair += 1
        value = parse_number(data.get("credits_remaining"))
        if value:
            credits_total += value
    index["accounts"] = accounts
    summary = index.get("summary")
    if not isinstance(summary, dict):
        summary = {}
    summary.update({
        "total": total,
        "active": active,
        "exhausted": exhausted,
        "dead": dead,
        "with_token_pair": with_pair,
        "busy": busy,
        "used_today": used_today_count,
        "credits_remaining_total": ("%.1f" % credits_total).replace(".", ","),
    })
    index["summary"] = summary
    return _write_json(path, index)


def summary_text() -> str:
    """Короткая сводка по пулу — для журнала."""
    index = read_index()
    summary = index.get("summary") or {}
    cards = read_cards()
    usable = sum(1 for c in cards if is_usable(c)[0])
    return ("всего %s, живых %s, пригодных к выдаче %d, занято %s"
            % (summary.get("total", len(cards)), summary.get("active", "?"),
               usable, summary.get("busy", "?")))
