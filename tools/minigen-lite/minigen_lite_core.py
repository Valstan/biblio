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

# ───────────────────────────────────────────────────── правило владельца

#: Каталог лайт-версии — в `sys.path` нужен всегда: правило лежит рядом с
#: ядром, а ядро запускают и из раскатки, и из репозитория, и из другого
#: рабочего каталога.
_LITE_DIR = Path(__file__).resolve().parent
if str(_LITE_DIR) not in sys.path:
    sys.path.insert(0, str(_LITE_DIR))

try:
    import minigen_lite_policy as policy  # noqa: E402
except ImportError:  # pragma: no cover — правило не загрузилось
    policy = None  # type: ignore[assignment]


def policy_allows(action: str) -> bool:
    """Разрешено ли действие по правилу владельца (18.12.2026).

    ⚠️ **Fail-closed.** Если модуль правила не загрузился или он отвечает
    ошибкой — действие считается **запрещённым**: лучше молча не сделать,
    чем сделать лишнее (правило запрещает трогать нити и сессии).

    ⚠️ Правило читают **все** точки входа: ядро, служба, восстановитель,
    окно. Поэтому «отключить» нельзя забыть в одном модуле.
    """
    if policy is None:
        return False
    try:
        return bool(policy.allowed(action))
    except Exception:  # noqa: BLE001 — правило не должно ронять лайт
        return False


def policy_why(action: str) -> str:
    """Пояснение для журнала: действие отключено правилом."""
    if policy is None:
        return ("«%s» отключено: модуль правила владельца не загрузился "
                "(fail-closed)" % action)
    try:
        return str(policy.why_blocked(action))
    except Exception:  # noqa: BLE001 — правило не должно ронять лайт
        return "«%s» отключено правилом владельца" % action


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
#: Отдельный журнал **критических** событий — его читает панель.
#:
#: ⚠️ Файл основного журнала урезать нельзя (в нём вся история), поэтому
#: оператору показываем отдельный список важного, а промежуточные состояния
#: («лечить нечего», «кулдаун»…) остаются только в основном файле.
LITE_CRITICAL_LOG_FILE = "minigen-lite-critical.log"
#: **Общий** журнал «МиниГена» (`journal.log` в папке состояния) — его читает
#: панель. Лайт-версия пишет туда только то, что оператор обязан видеть (заказ
#: владельца 08.12.2026): в том числе — продление аккаунта.
#:
#: ⚠️ Живой случай 08.12.2026: лайт писал только в `minigen-lite.log`, поэтому
#: после 15:44 в общем журнале не было ни одной записи о продлении, а вместо
#: неё оператор видел ложные «claim=ok» из прогона проверки
#: `test_main_desktop_service.py` (проверка писала в боевой журнал).
MAIN_JOURNAL_FILE = "journal.log"
#: Название главного десктопа — как в общем журнале (`minigen_core.MAIN_TITLE`).
MAIN_AREA_TITLE = "МОЗГ (главный десктоп)"
#: Окно «недавно упавшие ходы», за которым идём к вендору (миллисекунды).
#:
#: ⚠️ Живой случай 07.12.2026: с 16:44 до 17:08 квота M3.1-Flash была
#: исчерпана, задачи падали с 50110, а лайт писал «свежих отказов по очкам
#: нет» — потому что в базе рантайма отказ провайдера попадает в
#: `local_runtime_sessions.error_code` только когда сессия **закончилась**
#: ошибкой. Живая сессия держит error_code пустым.
FAILED_TURN_WINDOW_MS = 15 * 60 * 1000

#: Сколько секунд лок считается живым (зависший — снимается по времени).
LOCK_STALE_SEC = 180
#: Сколько ждём лок, прежде чем сдаться.
LOCK_WAIT_SEC = 30
#: Кулдаун между сменами аккаунта (как у основной версии).
COOLDOWN_SEC = 1800
#: Минимальный остаток жизни access-токена, который мы вообще ставим.
MIN_TOKEN_LIFE_MIN = 30
#: Сколько аккаунтов пробуем взять подряд, пока не найдём живой токен.
MAX_PULL_TRIES = 25
#: ⚠️ **Сколько кандидатов из локального пула перебираем подряд.**
#:
#: Решение владельца 15.12.2026: кандидат с остатком 0 / ответом 402-1008 /
#: без access-токена в стор **не устанавливается** — помечается `exhausted`
#: и берётся **следующий**. Значит перебор должен уметь пройти несколько
#: пустых карточек подряд, а не сдаваться на первой.
MAX_LOCAL_CANDIDATES = 6
#: ⚠️ **Досрочная замена карточки: за сколько минут до конца очков меняем.**
#:
#: Замерено владельцем 15.12.2026: общая пара профиля тратит ≈132,6 очка/мин
#: ⇒ карточка пула (максимум ≈4000 очков) живёт ≈30 минут. Ждать отказа
#: 50110 нельзя — нитка к этому моменту уже упала. Значит меняем карточку
#: **заранее**, оставляя запас в `BALANCE_LEAD_MIN` минут на саму смену
#: (взять + поставить + проверить) и на то, чтобы нитка успела начать ход.
BALANCE_LEAD_MIN = 6
#: ⚠️ Скорость расхода очков (в минуту), если измерить не удалось.
#:
#: Ориентир владельца (15.12.2026): ≈132,6 очка/мин ⇒ карточка в ≈4000
#: очков живёт ≈30 минут. Берём с запасом (140), чтобы не сменить слишком
#: рано из-за заниженной оценки.
DEFAULT_BURN_PER_MIN = 140.0
#: ⚠️ Минимальный запас очков (в очках), даже если скорость не измерена.
#:
#: ≈132,6 очка/мин × 6 минут запаса ≈ 800 ⇒ округляем до 900: на смену
#: карточки хватит, и нитка не словит 50110 на полпути.
MIN_BALANCE_RESERVE = 900.0
#: Отказы провайдера, которые означают «очки кончились». Набор — как в
#: `minimax-points.py` основной версии (там же — разбор ответа вендора).
QUOTA_PATTERNS = re.compile(
    r"insufficient[_ ]balance|FreeUsageLimitError|GoUsageLimitError|"
    r"Monthly usage limit reached|available balance|insufficient_quota|"
    r"out of budget|quota exceeded|usage limit|余额不足|额度不足",
    re.IGNORECASE)
#: Таймаут живой проверки аккаунта (секунды).
PROBE_TIMEOUT = 30

#: Сколько раз повторяем запрос на **прямом** соединении (решение владельца
#: 11.12.2026: работаем НАПРЯМУЮ — без системного прокси и без VPN).
#:
#: ⚠️ Раньше здесь был «запасной путь»: если напрямую не вышло — пробовали
#: прокси-пути (наш тоннель, VPN-путь). Это и было «лечение сети через
#: прокси/VPN», чего владелец больше не хочет. Теперь: честный ретрай на
#: прямом соединении и понятная ошибка.
DIRECT_RETRIES = 1
#: Пауза между попытками прямого соединения (секунды).
DIRECT_RETRY_PAUSE_SEC = 1.5
#: Сколько раз пробим **один и тот же** токен, если панель вендора ответила
#: сбоем (HTTP 5xx или сеть).
#:
#: ⚠️ **Сбой вендора — не вердикт о токене.** 10–11.12.2026 клиент выбросил
#: 195 аккаунтов пула только из-за `HTTP 500` панели `signin/status`: Карман
#: уже считал их занятыми, а клиент их не использовал ⇒ пул выехал, и
#: десктопу стало нечего брать (`no_handable_accounts`).
VENDOR_RETRY_TRIES = 3
#: Пауза между попытками панели вендора (секунды).
VENDOR_RETRY_PAUSE_SEC = 2.0
#: Остаток очков, при котором аккаунт считаем исчерпанным (`credit/details`).
EXHAUSTED_REMAINING_EPS = 0.01
#: Срок жизни записи входа, если карточка/клиент не сказали своего (12 ч).
#:
#: ⚠️ В единицах **миллисекунд** (живой случай 14.12.2026, 17:19:28: в стор
#: уехало `expiresAtMs = 43200` — секунды вместо миллисекунд ⇒ запись входа
#: рождалась просроченной, и десктоп новый вход не брал).
DEFAULT_TOKEN_TTL_MS = 12 * 60 * 60 * 1000
#: Запас до конца срока, ниже которого запись входа считается «вот-вот истечёт».
TOKEN_EXPIRY_MARGIN_MS = 2 * 60 * 1000
#: Файл реестра занятости: какой аккаунт мы держим и когда отпустили.
LEASES_FILE = "minigen-lite-leases.json"
#: Сколько минут не ходим в КАРМАН после серии неудачных обращений.
#:
#: ⚠️ КАРМАН бывает недоступен (живой случай 14.12.2026: хост вендора не
#: отвечает на 443). Без предохранителя клиент тратил бы на каждую попытку
#: полминуты таймаута. Пока КАРМАН жив, этот путь вообще не используется:
#: аккаунты берём из Кармана по кругу (правило владельца 17.12.2026).
#:
#: ⚠️ **Было 15 минут — стало 3** (заказ владельца 18.12.2026, 13:00:
#: «почему карман недоступен, зачем эти паузы, сделай так чтобы был доступен
#: всегда для получения аккаунтов»). Живой случай того же дня: сеть легла
#: в 07:54, лайт набил предохранитель — и когда сеть ожила в 12:30, лайт
#: **не ходил** в живой КАРМАН ещё 15 минут, пока аккаунт десктопа был мёртв.
#: Пауза в предохранителе — это «не тратить время», а не «не давать аккаунт».
KARMAN_BREAKER_MIN = 3
#: Сколько неудач подряд включает предохранитель.
KARMAN_FAILS_TO_TRIP = 2

#: Таймаут одного запроса к панели вендора (секунды).
#:
#: ⚠️ Короткий: панель спрашивается **часто** (раз в 10 с в окне), и медленный
#: ответ подвешивает индикатор. Запасной путь (прокси) мы всё равно успеваем.
PANEL_TIMEOUT = 12

#: Таймаут попытки «напрямую» (секунды).
#:
#: ⚠️ Короткий намеренно: замер 10.12 после 16:00 — DIRECT висел 12 с и
#: падал, а наш тоннель отвечал за 0,5 с. С полным таймаутом запасной путь
#: не успевал ⇒ панель «слепла» на всё время ожидания.
DIRECT_TIMEOUT = 4

#: Состояния входа — как их видит оператор.
#:
#: ⚠️ **Разные состояния — разный цвет индикатора** (живой случай
#: 10.12.2026, 10:20): окно показывало «вход не жив: токен не отвечает» и
#: **красную** кнопку при **живом** токене — просто потому, что до вендора
#: не дошли по сети. Теперь обрыв связи — жёлтое «ждёт», а красное бывает
#: только при настоящем отказе вендора.
STATE_ALIVE = "жив"
STATE_REJECTED = "вход отвергнут вендором"
STATE_NO_NETWORK = "вендор недоступен (сеть)"
STATE_NO_TOKEN = "нет входа"

#: Прокси-пути, которые мы пробуем после неудачи «напрямую».
#:
#: ⚠️ **Пусто — и это осознанно** (решение владельца 11.12.2026): работаем
#: НАПРЯМУЮ, без системного прокси и без VPN. Запасных путей больше нет:
#: если сеть отвалилась — честный ретрай на прямом соединении и понятная
#: ошибка, а НЕ попытка починить сеть через прокси или VPN.
def _fallback_proxies() -> list[str]:
    """Запасные прокси-пути: **их нет** (работаем напрямую)."""
    return []


def _direct_opener():
    """Открывалка для ПРЯМОГО соединения (без прокси и без VPN).

    ⚠️ **Проблема DNS (живой случай 11.12.2026)**: DNS провайдера отдавал для
    MiniMax недоступные ноды Akamai ⇒ прямые запросы падали по таймауту, и
    клиент не мог достучаться до КАРМАНА (`Карман ответил 0: прямое соединение
    не отвечает (92.51.22.114 …)`). Общий модуль `net_direct.py` (дом
    «Скрипты без прокси и VPN») это решает: DoH-резолв + перебор всех адресов
    хоста. Пользуемся им; если модуля нет — обычная urllib-открывалка (тоже
    прямое соединение, без прокси).
    """
    try:
        import net_direct
        return net_direct.direct_opener()
    except Exception:  # noqa: BLE001 — модуля нет ⇒ обычная открывалка
        pass
    try:
        if str(BIN_DIR) not in sys.path:
            sys.path.insert(0, str(BIN_DIR))
        import net_direct
        return net_direct.direct_opener()
    except Exception:  # noqa: BLE001 — модуля нет ⇒ обычная открывалка
        ctx = ssl.create_default_context()
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=ctx))


def _open_with_fallback(req, timeout: int) -> tuple[Any, str]:
    """Открыть соединение — **только напрямую**, с честным ретраем.

    Возвращает `(ответ, чем соединились)`. Бросает последнюю ошибку, если
    прямое соединение не вышло.

    ⚠️ **Постоянное решение владельца (11.12.2026): работаем НАПРЯМУЮ** — без
    системного прокси и без VPN. Запасных прокси-путей больше нет: раньше
    здесь был обход «напрямую → наш тоннель → VPN-путь», и он был починкой
    сети через прокси, чего владелец больше не хочет.

    Что осталось: **честный ретрай на прямом соединении**. Первая попытка —
    короткая (DIRECT_TIMEOUT: «нет связи» должно выясняться быстро), вторая
    — с полным бюджетом времени. Дальше — честная ошибка, которую читает
    проба аккаунта как «unknown» (вендор не ответил), а НЕ как «кончились
    очки».

    ⚠️ Ответ сервера (`HTTPError`: 401/403/429/500) — **не** повод для
    ретрая: это ответ вендора, а не обрыв связи.
    """
    problems: list[str] = []
    opener = _direct_opener()
    attempts = max(1, int(DIRECT_RETRIES) + 1)
    for attempt in range(1, attempts + 1):
        try:
            budget = min(timeout, DIRECT_TIMEOUT) if attempt == 1 else timeout
            return opener.open(req, timeout=budget), "напрямую"
        except urllib.error.HTTPError:
            raise          # ответ сервера (401/403/429/500) — это не «нет связи»
        except Exception as exc:  # noqa: BLE001 — сеть отвалилась: честный ретрай
            problems.append("попытка %d: %s: %s"
                            % (attempt, type(exc).__name__, str(exc)[:100]))
            if attempt < attempts:
                time.sleep(DIRECT_RETRY_PAUSE_SEC)
    raise urllib.error.URLError("; ".join(problems) or "нет связи (прямое подключение)")

# ─────────────────────────────────────────── главный десктоп MiniMax Code

#: Программа десктопа MiniMax Code (профиль по умолчанию).
#:
#: ⚠️ Путь — тот же, что у ярлыков владельца («MiniMax Code» на рабочем столе
#: и в «Пуск»): `%LOCALAPPDATA%\Programs\MiniMax Code\MiniMax Code.exe`
#: **без аргументов**, рабочий каталог — каталог программы. Запуск с аргументом
#: открыл бы чужую рабочую папку, поэтому лайт-версия запускает ровно то, что
#: запускает владелец.
#:
#: ⚠️ Путь **не зашит**: он собирается из `%LOCALAPPDATA%` (у каждого
#: пользователя свой каталог), а переопределяется переменной `MINIGEN_DESKTOP_EXE`
#: (в публичном репозитории машинные пути не хранятся — D-038).
DESKTOP_EXE = Path(os.environ.get(
    "MINIGEN_DESKTOP_EXE",
    str(Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs"
        / "MiniMax Code" / "MiniMax Code.exe")))
#: Каталог данных приложения (где лежит «метка сессии» — см. ниже).
DESKTOP_USER_DATA = Path(os.environ.get("APPDATA", "")) / "MiniMax Agent"
#: Каталог «моста программы» (`bin`) — там лежит `minimax-autheal.py` (демон
#: полной версии, с которым лайт-версия разводится по маркеру).
#:
#: ⚠️ Путь **не зашит**: берётся из `MINIGEN_BIN`, по умолчанию —
#: `%USERPROFILE%\bin` (в публичном репозитории машинные пути не хранятся,
#: D-038).
BIN_DIR = Path(os.environ.get("MINIGEN_BIN", str(Path.home() / "bin")))
#: **Метка сессии** приложения: `crash-evidence-session.json`.
#:
#: ⚠️ Приложение пишет её при старте и **удаляет**, когда начинается штатный
#: выход (см. `CrashEvidence.recordQuitStarted` в `app.asar`). Значит:
#:
#:   * метки **нет**, процесса нет ⇒ выход был **штатным** ⇒ владелец закрыл
#:     десктоп сам ⇒ поднимать его нельзя (иначе лайт воскрешает закрытое
#:     окно — ровно то, за что владелец ругал полную версию 18.11);
#:   * метка **есть**, процесса нет ⇒ прошлый раз десктоп **упал или его убили**
#:     ⇒ поднять можно.
DESKTOP_SESSION_MARKER = DESKTOP_USER_DATA / "crash-evidence-session.json"
#: Сколько ждём готовности десктопа после запуска (секунды).
DESKTOP_READY_TIMEOUT_SEC = 120
#: Пауза между попытками поднять десктоп (секунды) — без неё был бы цикл.
DESKTOP_RAISE_COOLDOWN_SEC = 600

#: Файл-лок службы лайт-версии: **один** экземпляр на машину.
DAEMON_LOCK_FILE = "minigen-lite-daemon.lock"

#: Куда искать `minimax-switch.py` — единственную реализацию механики входа.
#:
#: ⚠️ Путь машинный ⇒ в публичном репозитории хранить его нельзя (D-038):
#: берём от домашнего каталога пользователя, а переопределить можно через
#: `MINIMAX_SWITCH_PATH`.
_SWITCH_HINTS = (
    str(Path(os.environ.get("MINIMAX_SWITCH_PATH")
             or (Path.home() / "bin" / "minimax-switch.py"))),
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


def _account_signal_candidates() -> list[Path]:
    """Где лежит `minigen_account_signal.py` — общий модуль сигнала смены.

    Порядок: боевая папка (`~/bin` — туда раскатывается) → эталон в
    репозитории → рядом с этим модулем (если установлен вместе с лайт-версией).
    """
    here = Path(__file__).resolve().parent
    bin_dir = Path(os.environ.get("MINIGEN_BIN", str(Path.home() / "bin")))
    return [
        bin_dir / "minigen_account_signal.py",
        here.parent / "minimax-project-areas" / "minigen_account_signal.py",
        here.parent.parent / "minimax-project-areas" / "minigen_account_signal.py",
        here / "minigen_account_signal.py",
    ]


def load_account_signal(path: Path | str | None = None) -> Any:
    """Подключить общий модуль сигнала смены аккаунта.

    ⚠️ **Мягкая зависимость**: модуль лежит рядом с полной версией (и в её
    боевой папке). Если его нет (например, на машине до раскатки) — смена
    аккаунта всё равно идёт, а сигнал просто не уходит. Ничего не ломаем.
    """
    if path is None:
        env = os.environ.get("MINIGEN_ACCOUNT_SIGNAL_PATH")
        if env:
            cand = Path(env)
            if cand.is_file():
                path = cand
    if path is None:
        for cand in _account_signal_candidates():
            if cand.is_file():
                path = cand
                break
    if path is None:
        return None
    try:
        spec = importlib.util.spec_from_file_location(
            "minigen_account_signal", str(path))
        if spec is None or spec.loader is None:
            return None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception:  # noqa: BLE001 — сигнал не должен ломать смену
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


# ───────────────────────────────────────────────────────── журнал: что видит оператор

class JournalFilter:
    """Решает, что показывать оператору, а что — промежуточное состояние.

    Заказ владельца (07.12.2026, 17:13): «в журнале, который видит оператор,
    оставить только критические события» — списание очков, смена аккаунта,
    серьёзные ошибки и значимые действия. Промежуточные состояния («итог:
    лечить нечего…», «кулдаун: …», повторы «состояние жив») в панели **не**
    показываются.

    ⚠️ Файл основного журнала при этом **не урезается**: промежуточные строки
    остаются в `minigen-lite.log` и в общей истории — фильтр работает только
    на пути к панели.

    Повтор одного и того же «устойчивого» сообщения (например, «уступка: …»
    каждую минуту) в панели показывается **один раз**: дальше это шум.
    """

    #: События, которые оператор обязан видеть.
    CRITICAL = (
        "отказ по очкам",          # списали очки
        "очки кончились",
        "аккаунт заменён",         # активировали новый аккаунт
        "новый аккаунт",
        "получение свежего аккаунта",
        "применение входа",
        "проверка входа вендором",
        "бонусные очки",
        "продлён текущий аккаунт",
        "текущий аккаунт жив",
        "лечение не удалось",
        "ошибка обслуживания",
        "ошибка прохода",
        "вход не поставился",
        "не подтверждён вендором",
        "вход не жив",
        "нет входа",
        "состояние входа: нет",
        "обслуживание включено",
        "обслуживание выключено",
        "служба лайт-версии запущена",
        "маркер владельца ротации",
        "забрала ротацию",
        "маркер вернули",
        "уступка",                  # сработала защита (развод с полной версией)
        "проба",                    # ручная диагностика
        "живая проверка",
        "сработала защита",
    )
    #: Устойчивые сообщения: показываем **первый** раз, дальше — шум.
    ONCE = (
        "уступка",
        "маркер вернули",
        "маркер владельца ротации",
        "служба лайт-версии запущена",
    )

    def __init__(self) -> None:
        self._seen: set[str] = set()

    @staticmethod
    def key(msg: str) -> str:
        """Ключ повтора: текст без метки времени, обрезанный."""
        text = str(msg or "")
        if text.startswith("["):
            text = text.split("]", 1)[-1].strip()
        return text[:160]

    def classify(self, msg: str) -> str:
        """`critical` — показывать оператору; `routine` — промежуточное."""
        low = str(msg or "").lower()
        if not any(mark in low for mark in self.CRITICAL):
            return "routine"
        if any(mark in low for mark in self.ONCE):
            k = self.key(msg)
            if k in self._seen:
                return "routine"
            self._seen.add(k)
        return "critical"


def append_journal(msg: str, state_dir: Path | None = None,
                   journal_filter: JournalFilter | None = None) -> bool:
    """Записать строку в журнал лайт-версии.

    Пишем **всегда** в основной файл (`minigen-lite.log` — он не урезается),
    а критические события — ещё и в отдельный файл `minigen-lite-critical.log`,
    который читает панель.

    Возвращает `True`, если строка критическая.
    """
    stamp = _fmt_ms(int(time.time() * 1000))
    line = "[%s] %s" % (stamp, msg)
    folder = Path(state_dir) if state_dir else STATE_DIR
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / LITE_LOG_FILE).open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    critical = journal_filter.classify(msg) == "critical" if journal_filter else False
    if critical:
        try:
            with (folder / LITE_CRITICAL_LOG_FILE).open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
    return critical


#: Значения `claim_result` вендора (Карман, `lib/minimax/claim.ts`):
#: 1 — «забрали сегодня» (очки начислены), 2 — «уже получено сегодня» (очки
#: НЕ начисляются: claim идемпотентен по суткам).
CLAIM_CLAIMED = 1
CLAIM_ALREADY = 2


def _claim_code(body: Any) -> int | None:
    """Код результата claim из ответа вендора (или None).

    ⚠️ Вендор кладёт `claim_result` в **`data`**, а не в корень ответа (живая
    проверка 08.12.2026): `{"base_resp":{...},"data":{...,"claim_result":2}}`.
    Раньше код читался из корня ⇒ всегда «?» ⇒ по коду нельзя было понять,
    начислились очки или нет.
    """
    if not isinstance(body, dict):
        return None
    data = body.get("data")
    raw = data.get("claim_result") if isinstance(data, dict) else None
    if raw is None:
        raw = body.get("claim_result")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _claim_text(code: int | None) -> str:
    """Текст результата claim для журнала: «ok» (ответ разобран) или «?»."""
    return "ok" if code in (CLAIM_CLAIMED, CLAIM_ALREADY) else "?"


def _claim_note(code: int | None) -> str:
    """Пояснение к коду claim — чтобы «claim=ok» не читалось как «очки есть»."""
    if code == CLAIM_CLAIMED:
        return " (код 1: забрали сегодня)"
    if code == CLAIM_ALREADY:
        return " (код 2: уже получено сегодня)"
    return ""


def _fmt_amount(value: float | None) -> str:
    """Остаток очков — строкой («—», если узнать не удалось)."""
    return "—" if value is None else ("%.2f" % float(value))


def _vendor_remaining(sw: Any, token: str) -> float | None:
    """Настоящий остаток очков аккаунта (`credit/details?page_size=100`).

    ⚠️ Панель `signin/status` показывает **номинал** дневного гранта (400 или
    1000), а не остаток ⇒ по ней нельзя судить о продлении (именно на номинале
    была построена неверная проверка «продлён»). Остаток — сумма
    `remaining_amount` по грантам; очки **накапливаются** (грант живёт ~30 суток).

    ⚠️ Замер идёт **устойчивым клиентом** (`minigen_lite_pool.vendor_remaining`:
    перебор edge-IP, Ethernet в обход TUN). Обычный urllib цепляется за один
    адрес, и когда вендор рвёт соединение, остаток не читается вовсе ⇒
    «остаток не узнали» ⇒ **досрочная замена не срабатывает** (живой случай
    15.12.2026, 12:36–13:24: подмены не было почти час, нитки падали с 50110).
    """
    if not token:
        return None
    try:
        import minigen_lite_pool as _pool
    except Exception:  # noqa: BLE001 — канонического модуля нет
        _pool = None
    if _pool is not None:
        value = _pool.vendor_remaining(token)
        if value is not None:
            return value
    # Запасной путь — обычный urllib (канонического модуля нет).
    url = "%s?page_size=100" % "https://agent.minimax.io/minimax-cloud/api/v1/credit/details"
    req = sw.urllib.request.Request(
        url, headers={"Accept": "application/json", "Authorization": "Bearer " + token},
        method="GET")
    try:
        with _open_with_fallback(req, 20)[0] as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 — остаток не узнали ⇒ None
        return None
    details = payload.get("details") if isinstance(payload, dict) else None
    if not isinstance(details, list):
        return None
    total = 0.0
    for row in details:
        if not isinstance(row, dict):
            continue
        try:
            total += float(row.get("remaining_amount") or 0)
        except (TypeError, ValueError):
            continue
    return round(total, 2)


def append_main_journal(msg: str, folder: Path | None = None) -> bool:
    """Строка в **общий** журнал «МиниГена» (`journal.log`) — его читает панель.

    Заказ владельца 08.12.2026: в общем журнале должна быть видна запись о
    продлении аккаунта главного десктопа («продление аккаунта (claim) — …»).
    Лайт-версия раньше писала только в `minigen-lite.log` ⇒ оператор этих
    записей не видел вовсе.

    `folder` — папка журнала. По умолчанию папка состояния (там же боевой
    `journal.log`); в проверках — временная папка ⇒ боевой журнал не трогается.

    Метка времени — как в общем журнале (`minigen_core.log` → `mtime.fmt_now()`).
    """
    stamp = _fmt_now_full()
    line = "[%s] %s: %s" % (stamp, MAIN_AREA_TITLE, msg)
    try:
        target = Path(folder) if folder else STATE_DIR
        target.mkdir(parents=True, exist_ok=True)
        with (target / MAIN_JOURNAL_FILE).open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return True
    except OSError:
        return False

def read_critical_journal(state_dir: Path | None = None, limit: int = 30) -> list[str]:
    """Последние `limit` критических записей — для панели."""
    folder = Path(state_dir) if state_dir else STATE_DIR
    path = folder / LITE_CRITICAL_LOG_FILE
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-max(1, int(limit)):]


# ────────────────────────────────────────────────────────── мелкие помощники

def _fmt_now_full() -> str:
    """Метка времени по Москве в формате общего журнала (`%Y-%m-%d %H:%M:%S`)."""
    try:
        from datetime import datetime, timedelta, timezone
        tz = timezone(timedelta(hours=3))
        return datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:  # noqa: BLE001
        return str(int(time.time()))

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
        #: Прежняя запись входа — для отката, если новый вход не подтвердился.
        self._rollback_record: dict | None = None

    # ── служебное ────────────────────────────────────────────────────────────

    def log(self, msg: str) -> None:

        """Строка в журнал (в окно и в файл журнала)."""
        try:
            self._log_cb(msg)
        except Exception:  # noqa: BLE001 — журнал не должен ронять работу
            pass

    def journal_main(self, msg: str) -> None:
        """Строка в **общий** журнал «МиниГена» (его читает панель).

        Заказ владельца 08.12.2026: запись о продлении аккаунта главного
        десктопа должна быть видна в общем журнале. Папка журнала — папка
        состояния (`state_dir`): в бою это mcode-web рядом с журналом, в
        проверках — временная папка (боевой журнал не трогается).
        """
        try:
            append_main_journal(msg, self.state_dir)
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

    def _open_vendor(self, req, timeout: int) -> tuple[Any, str]:
        """Пробить вендора: сначала напрямую, потом по прокси-пути.

        ⚠️ Отдельный метод — **точка подмены для тестов** (живой машины в
        тестах быть не должно: сеть ненадёжна, и тест мигал бы).
        """
        return _open_with_fallback(req, timeout)

    def live_token_state(self) -> tuple[str, str, dict]:
        """Честный вердикт о входе: жив / отказ вендора / нет связи.

        ⚠️ **Зачем свой, а не `account_state()`**: тот путает «до вендора не
        дошли по сети» и «вендор отверг токен» — оба случая выглядят как
        «токен не отвечает» (живой случай 10.12.2026, 10:20: токен был живой,
        а окно горело красной кнопкой). Развод принципиален: **красная
        кнопка — только настоящий отказ**, обрыв связи — жёлтое «ждёт».

        Возвращает `(состояние, пояснение, панель)`. Панель — ответ вендора
        (нужен для очков); пустой ⇒ вендор не ответил.
        """
        try:
            sw = self.switch
            rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
        except Exception as exc:  # noqa: BLE001
            return STATE_NO_NETWORK, "стор профиля не прочитан: %s" % exc, {}
        token = str(rec.get("accessToken") or "")
        if not token:
            return STATE_NO_TOKEN, "в сторе профиля нет access-токена", {}
        try:
            url = "%s/status?timezone_id=%s" % (sw.PANEL_BASE, sw.SIGNIN_TZ)
            req = urllib.request.Request(
                url, headers={"Authorization": "Bearer " + token,
                              "Accept": "application/json"})
            resp, how = self._open_vendor(req, PANEL_TIMEOUT)
        except urllib.error.HTTPError as exc:
            if int(exc.code) in (401, 403):
                return STATE_REJECTED, "вендор не принимает токен (HTTP %s)" % exc.code, {}
            return STATE_NO_NETWORK, "вендор вернул HTTP %s" % exc.code, {}
        except Exception as exc:  # noqa: BLE001 — сеть/вендор недоступны
            return STATE_NO_NETWORK, ("до вендора не дошли: %s: %s"
                                      % (type(exc).__name__, str(exc)[:140])), {}
        try:
            with resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:  # noqa: BLE001
            return STATE_NO_NETWORK, "ответ вендора не разобран: %s" % exc, {}
        code = (payload.get("base_resp") or {}).get("status_code")
        if code == 0:
            return STATE_ALIVE, "вендор подтвердил вход (%s)" % how, payload
        # ⚠️ **Код вендора в панели ≠ «вход отвергнут»** (живой случай
        # 14.12.2026): панель отдаёт HTTP 200 с `1406010471` «Daily check-in
        # Credits are currently unavailable for this account.» — про **дневные
        # бонусные очки**, а не про токен (такой ответ даёт любому рабочему
        # аккаунту). Раньше это читалось как «вход отвергнут вендором», и окно
        # показывало красный индикатор при живой работе. Теперь ⇒ «жив» +
        # пояснение про код.
        msg = str((payload.get("base_resp") or {}).get("status_msg") or "").strip()
        return STATE_ALIVE, ("вендор ответил кодом %s%s — это про дневные бонусные "
                             "очки, не про вход" % (code, " (%s)" % msg if msg else "")), payload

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
        # ⚠️ **Один запрос к вендору на весь снимок состояния** (живой случай
        # 10.12.2026, 10:20): раньше здесь стоял `sw.account_state()` (он сам
        # ходит на панель) **плюс** наш вердикт ⇒ два обращения к вендору на
        # каждый пересчёт фактов (раз в 10 с). Панель отвечает не всегда, и
        # два хода подряд удваивали шанс нарваться на обрыв ⇒ индикатор
        # «мигал» красным. Теперь: один ответ панели ⇒ и вердикт, и очки.
        verdict, why, payload = self.live_token_state()
        out["state"] = verdict
        out["state_why"] = why
        out["token_alive"] = (verdict == STATE_ALIVE)
        try:
            meta = sw.read_meta(self.profile_dir) or {}
            out["email"] = meta.get("email") or ""
            out["karman_id"] = meta.get("karman_account_id")
            # Локальный пул: идентификатор аккаунта — почта (не число Кармана).
            out["local_account_id"] = meta.get("local_account_id") or ""
            out["account_source"] = meta.get("account_source") or ""
        except Exception:  # noqa: BLE001
            pass
        try:
            app = sw.read_app_state(self.profile_dir) or {}
            out["app_status"] = app.get("status") or "нет файла"
        except Exception:  # noqa: BLE001
            pass
        if payload:
            try:
                cell = sw.today_cell(payload) or {}
                out["points_today"] = cell.get("points")
                out["claimed_today"] = bool(sw.claimed(cell))
                out["next_points"] = sw.next_points(payload)
                out["day_no"] = cell.get("day_no")
            except Exception:  # noqa: BLE001
                pass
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

    def store_record_usable(self) -> tuple[bool, str]:
        """**Пригодна ли запись входа в профиле** (то, что читает десктоп).

        ⚠️ **Почему это отдельная проверка** (живой случай 14.12.2026, 17:19):
        запись входа может быть **формально живой** (токен есть, остаток очков
        есть), но **просроченной** ⇒ десктоп её не берёт и продолжает работать
        на прежнем аккаунте. Тогда проба модели (по токену из стора) отвечает
        200, а десктоп — падает с 50110 по старому, исчерпанному аккаунту.
        Раньше этого не проверяли вообще ⇒ «аккаунт жив» означало «жив токен в
        сторе», а не «жив десктоп».
        """
        try:
            sw = self.switch
            store = sw.read_store(self.profile_dir) or {}
            rec = (store.get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
        except Exception as exc:  # noqa: BLE001 — стор не прочитан
            return False, "стор профиля не прочитан: %s" % exc
        if not rec:
            return False, "в сторе профиля нет записи входа"
        token = str(rec.get("accessToken") or "")
        if not token:
            return False, "в записи входа нет access-токена"
        expires_at = int(rec.get("expiresAtMs") or 0)
        now = int(time.time() * 1000)
        if expires_at and expires_at <= now + TOKEN_EXPIRY_MARGIN_MS:
            return False, ("срок записи входа истёк (expiresAtMs=%s, это %s — "
                           "раньше 1970 года ⇒ единицы перепутаны: секунды вместо "
                           "миллисекунд)" % (expires_at, _fmt_ms(expires_at)))
        if not rec.get("refreshToken"):
            return False, "в записи входа нет refresh-токена"
        return True, ("запись входа живая (generation %s, срок до %s)"
                      % (rec.get("generation"), _fmt_ms(expires_at) if expires_at else "—"))

    def session_progress(self, since_ms: int) -> tuple[bool, str]:
        """**Есть ли прогресс сессии после `since_ms`** — честный признак
        «десктоп работает».

        ⚠️ **Заказ владельца (14.12.2026, 17:25)**: «неправильно определяет,
        работает десктоп или застрял на лимите». Ответ одного API тут не
        годится: после отказа 50110 в 17:19:28 вход в профиле уже стоял от
        нового аккаунта, но сессия продолжала падать (17:20:27, 17:21:05,
        17:21:29) ⇒ «десктоп работает» = **после отказа в той же сессии есть
        завершённый ход**, а не «вендор ответил 200 на пробу».
        """
        db = self._runtime_db()
        if not db.is_file():
            return False, "рантайм-базы нет"
        try:
            con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=10)
        except sqlite3.Error as exc:
            return False, "рантайм-база не открылась: %s" % exc
        try:
            row = con.execute(
                "select count(*) from local_runtime_turn_ingress "
                "where status = 'completed' and completed_at_ms > ?",
                (int(since_ms),)).fetchone()
            done = int(row[0] or 0) if row else 0
            row = con.execute(
                "select count(*) from local_runtime_turn_ingress "
                "where status = 'failed' and completed_at_ms > ?",
                (int(since_ms),)).fetchone()
            failed = int(row[0] or 0) if row else 0
        except sqlite3.Error:
            return False, "рантайм-база не читается"
        finally:
            con.close()
        if done:
            return True, ("после отказа завершилось ходов: %d (упавших: %d)"
                          % (done, failed))
        return False, ("после отказа завершённых ходов нет (упавших: %d) — "
                       "десктоп не идёт" % failed)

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
                return self._detect_live_exhaustion()
            cands.sort(reverse=True)
            at, why, sid = cands[0]
            return {"at_ms": at, "why": why, "session": sid}
        except sqlite3.Error:
            return None
        finally:
            con.close()

    # ── живой детектор отказа (то, чего не видно по базе) ─────────────────

    def _recent_failed_turns(self, since_ms: int) -> int:
        """Сколько ходов упало с момента `since_ms` — дешёвый признак «что-то сломалось»."""
        db = self._runtime_db()
        if not db.is_file():
            return 0
        try:
            con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=10)
        except sqlite3.Error:
            return 0
        try:
            row = con.execute(
                "select count(*) from local_runtime_turn_ingress "
                "where status = 'failed' and coalesce(completed_at_ms, accepted_at_ms) >= ?",
                (int(since_ms),)).fetchone()
            return int(row[0] or 0) if row else 0
        except sqlite3.Error:
            return 0
        finally:
            con.close()

    def _detect_live_exhaustion(self) -> dict | None:
        """Отказ по очкам, который виден **прямо сейчас**.

        ⚠️ **Почему это нужно** (живой случай 07.12.2026, 16:44–17:08): в базе
        рантайма отказ провайдера попадает в `local_runtime_sessions.error_code`
        только когда сессия **закончилась** ошибкой. Живая сессия, чей ход упал
        по очкам, держит `error_code` пустым ⇒ по базе «свежих отказов» не видно,
        хотя квота кончилась (задачи падали с 50110, а лайт писал «свежих
        отказов по очкам нет»).

        Поэтому: **дешёвый признак** (недавно упавшие ходы в
        `local_runtime_turn_ingress`) + **живая проба вендора**
        (`probe_current()`: один запрос `POST /messages`, `max_tokens=1`).
        Ответ вендора — единственный честный источник «очки кончились сейчас»:
        панель вендора показывает дневной **грант**, а не остаток.

        ⚠️ `unknown` (сеть/429) и `invalid` (401/403) — это **не** «кончились
        очки»: ложный отказ лечится сменой аккаунта, а это жжёт пул.
        """
        since = int(time.time() * 1000) - FAILED_TURN_WINDOW_MS
        if not self._recent_failed_turns(since):
            return None
        verdict, why = self.probe_current()
        if verdict != "exhausted":
            return None
        return {"at_ms": int(time.time() * 1000),
                "why": "вендор отказал по очкам сейчас: %s" % why,
                "session": ""}

    # ── проверка ─────────────────────────────────────────────────────────────

    def verify(self) -> tuple[bool, str]:
        """Токен текущего аккаунта жив? (вопрос к панели вендора, без записи).

        ⚠️ **Панель вендора — не единственный источник правды** (живой случай
        11.12.2026): `signin/status` отдавал HTTP 500, и клиент считал, что вход
        мёртв — а модель с тем же токеном отвечала. Из-за этого каждая смена
        аккаунта считалась «неподтверждённой», клиент брал следующий аккаунт
        и так выжигал пул. Поэтому:

        * 200 + `status_code = 0` ⇒ вендор подтвердил вход;
        * 401/403 ⇒ вендор **отверг** токен — вход мёртв;
        * 5xx / сеть ⇒ панель просто не ответила ⇒ решает **живая проба
          модели** (`probe_token`): модель ответила ⇒ вход живой.

        ⚠️ **Код вендора в ответе панели ≠ «вход не подтверждён»** (живой случай
        14.12.2026, 17:19:28). Панель отдаёт HTTP 200 с
        `base_resp.status_code = 1406010471` и `status_msg` «Daily check-in
        Credits are currently unavailable for this account.» — это про
        **дневные бонусные очки**, а не про токен: такой ответ вендор даёт
        **каждому** рабочему аккаунту (проверено живьём на токене профиля и на
        карточке пула 080@). Старый код читал это как «вход не подтвердил» и
        **отвергал рабочую пару** ⇒ подмена не состоялась. Теперь такой ответ —
        не вердикт: решает живая проба модели.
        """
        try:
            sw = self.switch
            rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
            token = rec.get("accessToken") or ""
            if not token:
                return False, "в сторе профиля нет записи входа"
            status, payload = self.vendor_panel(token)
            if status in (401, 403):
                return False, "вендор отверг вход (HTTP %s)" % status
            panel_code = 0
            panel_msg = ""
            if status == 200:
                base_resp = payload.get("base_resp") or {}
                panel_code = int(base_resp.get("status_code") or 0)
                panel_msg = str(base_resp.get("status_msg") or "").strip()
                if panel_code == 0:
                    cell = sw.today_cell(payload) or {}
                    return True, "вендор подтвердил вход (клетка %s, очки %s, забрано %s)" % (
                        cell.get("day_no"), cell.get("points"),
                        "да" if sw.claimed(cell) else "нет")
            # Панель не ответила (5xx/сеть) или ответила «не про токен» —
            # вердикт даёт живая проба модели.
            probe, why_probe = self.probe_token(token)
            if probe == "ok":
                if status == 200:
                    return True, ("панель вендора ответила кодом %s%s, но модель "
                                  "отвечает — вход живой"
                                  % (panel_code,
                                     " (%s)" % panel_msg if panel_msg else ""))
                return True, ("панель вендора не ответила (HTTP %s), но модель "
                              "отвечает — вход живой" % status)
            if probe in ("exhausted", "invalid"):
                return False, ("панель вендора не ответила (HTTP %s); живая проба: %s"
                               % (status, why_probe))
            return False, ("панель вендора не ответила (HTTP %s) и живая проба "
                           "неясна (%s) — связи нет" % (status, why_probe))
        except Exception as exc:  # noqa: BLE001
            return False, "проверка не прошла: %s: %s" % (type(exc).__name__, exc)

    # ── получение аккаунта ──────────────────────────────────────────────────

    def vendor_panel(self, token: str, action: str = "status") -> tuple:
        """Панель вендора (`signin/status`) — **прямым соединением**.

        ⚠️ Своя копия запроса вместо `minimax-switch.panel`: общий модуль ходит
        обычной urllib-открывалкой, а на машине DNS провайдера отдавал для
        MiniMax недоступные ноды ⇒ панель падала по таймауту (живой случай
        11.12.2026). Здесь — та же устойчивая открывалка (`net_direct`).

        Возвращает `(HTTP-код, тело)`. Код 0 — связи нет.
        """
        if not token:
            return 0, {}
        try:
            sw = self.switch
            url = "%s/%s?timezone_id=%s" % (sw.PANEL_BASE, action, sw.SIGNIN_TZ)
        except Exception as exc:  # noqa: BLE001
            return 0, {"error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}
        req = urllib.request.Request(
            url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
        try:
            with _open_with_fallback(req, 20)[0] as resp:
                return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8", "replace"))
            except Exception:  # noqa: BLE001
                return exc.code, {}
        except Exception as exc:  # noqa: BLE001
            return 0, {"error": "%s: %s" % (type(exc).__name__, str(exc)[:120])}

    def karman_available(self, project: str = "", area: str = "") -> tuple:
        """`GET /api/minimax/accounts/available` — **прямым соединением**.

        ⚠️ Своя копия запроса вместо `minimax-switch.karman_available`: та же
        причина — DNS провайдера ронял обычный urllib, и клиент не мог взять
        аккаунт («Карман ответил 0: прямое соединение не отвечает …»).
        Заголовки и адрес — те же, что у общего модуля.
        """
        try:
            sw = self.switch
            base = str(sw.karman_base() or "").rstrip("/")
            token = str(sw.karman_token() or "")
        except Exception as exc:  # noqa: BLE001
            return 0, {"error": "механика Кармана недоступна: %s" % exc}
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
            with _open_with_fallback(req, 30)[0] as resp:
                return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read().decode("utf-8", "replace"))
            except Exception:  # noqa: BLE001
                return exc.code, {}
        except Exception as exc:  # noqa: BLE001
            return 0, {"error": "%s: %s" % (type(exc).__name__, str(exc)[:160])}

    def local_card_by_email(self, email: str):
        """Своя карточка локального пула по почте (или None).

        ⚠️ Зачем (заказ владельца 17.12.2026): Карман отдаёт аккаунты по кругу
        и без проверок, а свежая пара (входом по паролю) лежит у нас — в
        карточке локального пула. Карман говорит «какой аккаунт», мы берём его
        свежую пару и проверяем очки у себя.
        """
        if not email:
            return None
        try:
            import minigen_lite_pool as pool
        except Exception:  # noqa: BLE001 — модуля нет ⇒ карточек нет
            return None
        try:
            if not pool.pool_exists():
                return None
            want = email.strip().lower()
            for card in pool.read_cards():
                data = card.get("data") or {}
                mail = str(data.get("email") or "").strip().lower()
                if mail and mail == want:
                    return card
        except Exception:  # noqa: BLE001 — пул читаем мягко: нет карточки — нет пары
            return None
        return None

    def points_state(self, access: str) -> dict:
        """Очки аккаунта — честная проба `credit/details` (у нас, на машине).

        Возвращает `{'state': ..., 'why': ..., 'remaining': ...}`:
        `alive` — очки есть, `empty` — очков нет (пусто), `dead`/`network`/
        `unknown` — вердикта нет (это НЕ «очков нет»: такое не отбрасываем).
        """
        try:
            import minigen_lite_pool as pool
            state = pool.token_state(access)
        except Exception as exc:  # noqa: BLE001 — сеть/вендор: это не вердикт
            return {"state": "unknown", "why": "проба не прошла: %s" % exc,
                    "remaining": None}
        if not isinstance(state, dict):
            return {"state": "unknown", "why": "проба вернула неразборчивое",
                    "remaining": None}
        return state

    def acquire_local(self, pool) -> tuple[bool, str, dict]:
        """Взять аккаунт из **локального пула** — резервный путь (не используется).

        ⚠️ **С 17.12.2026 источник аккаунтов для lite — КАРМАН** (единый пул
        MiniMax), а локальный пул остаётся только **источником подачи** в Карман
        (`minimax_karman_feed.py`). Основной поток `acquire()` этот метод
        **не зовёт** — он сохранён как запасной механизм отбора карточек и как
        основа приёмок отбора (см. `test_minigen_lite_core.py`).

        ⚠️ **Проверка кандидата — честная** (решение владельца 15.12.2026):
        в стор кандидат попадает **только** если живая проба вендора говорит
        «alive» — то есть `credit/details` отвечает 200 **и остаток больше
        нуля**. Карточка с остатком 0, ответом 402/1008 или без
        access-токена в стор **не устанавливается**: помечается `exhausted`
        и выданной сегодня, и берётся **следующая**.

        ⚠️ **Почему это важно.** `credit/details` отвечает HTTP 200 и на
        **пустом** аккаунте (остаток 0 в теле) ⇒ старый признак «200 = живой»
        пустую карточку пропускал, и нитка ловила 50110 уже в работе.

        ⚠️ **Сеть ≠ «мёртв»**: таймаут/обрыв ⇒ карточку мы **не** выбрасываем
        и статус не меняем — её просто **не ставим** (непроверенный вход в
        стор не кладём) и берём следующего.

        ⚠️ **Пробу модели здесь НЕ делаем**: проба стоит очки (десятки за
        вызов). Пригодность аккаунта проверена живой пробой `credit/details`
        (остаток виден ⇒ платить есть чем), а окончательная проверка — после
        установки (`verify()`), один раз на смену.

        ⚠️ Правила отбора (владелец, 14.12.2026): только `status = active`,
        срок занятости не истёк, остаток больше нуля (если остаток известен).
        Каталог перечитывается **каждый раз** — пул может наполниться позже,
        перезапуск клиента не нужен.
        """
        now = pool.now_ms()
        skip = set(self.dead_account_ids())
        tried: list[str] = []
        why_all: list[str] = []
        # ⚠️ **FIFO по ближайшему к сгоранию гранту** (правило владельца
        # 16.12.2026): живых кандидатов копим и выбираем того, чей ближайший
        # грант (из ЖИВОГО леджера) сгорает раньше всего. Кандидаты без
        # известного срока — в конец.
        alive: list[dict] = []
        for _attempt in range(MAX_LOCAL_CANDIDATES):
            card, why_pick = pool.pick_account(now, skip_ids=skip)
            if card is None:
                why_all.append(why_pick)
                break
            ident = pool.card_id(card)
            skip.add(ident)
            tried.append(ident)
            data = card.get("data") or {}
            access = str(data.get("access_token") or "")
            if not access:
                # ⚠️ Без access-токена в стор ставить нечего ⇒ помечаем
                # карточку и берём **следующую** (раньше на этом стопе мы
                # выходили, оставляя область без входа).
                pool.mark_used(card, reason="нет access-токена")
                pool.release_busy(card, reason="нет access-токена",
                                   status="exhausted")
                why_all.append("%s: нет access-токена" % ident)
                continue
            # ⚠️ Живость пары — по `credit/details` (бесплатно): панель
            # `signin/status` отдаёт 200 + `1406010471` ВСЕМ ⇒ по ней судить
            # нельзя. Смотрим и код ответа, **и остаток**.
            probe = pool.token_state(access)
            state = str(probe.get("state") or "unknown")
            why_alive = str(probe.get("why") or "")
            if state == "empty":
                # ⚠️ **Аккаунт пуст** (остаток 0 либо 402/1008) ⇒ в стор НЕ
                # ставим: иначе нитка сразу ловит 50110. Помечаем карточку
                # `exhausted` + выданной сегодня и берём следующую.
                pool.mark_used(card, reason="аккаунт пуст: %s" % why_alive)
                pool.release_busy(card, reason="аккаунт пуст: %s" % why_alive,
                                   remaining=0.0, status="exhausted")
                why_all.append("%s: аккаунт пуст (%s)" % (ident, why_alive))
                self.log("локальный пул: %s — аккаунт пуст (%s); в стор не ставлю, "
                         "беру следующего" % (ident, why_alive))
                continue
            if state == "dead":
                # ⚠️ **ПЕРВЫМ ДЕЛОМ — не обновил ли токен второй потребитель?**
                # Пара access/refresh общая с десктопом, а refresh одноразовый ⇒
                # обновить пару может ровно один владелец карточки. Если в
                # карточке на диске уже **другой** access-токен — обновил второй
                # потребитель (десктоп): берём его и проверяем снова, а не ищем
                # вендора и не переавторизовываемся.
                changed, fresh_access = pool.pair_refreshed_by_other(card, access)
                if changed:
                    self.log("локальный пул: %s — мой access не принимают, но в "
                             "карточке уже другой токен (обновил второй потребитель) "
                             "— беру свежий и проверяю снова" % ident)
                    access = fresh_access
                    probe = pool.token_state(access)
                    state = str(probe.get("state") or "unknown")
                    why_alive = str(probe.get("why") or "")
                if state == "dead":
                    # ⚠️ **ПЕРВЫМ ДЕЛОМ — не обновил ли токен второй потребитель?**
                    # Пара access/refresh общая с десктопом, а refresh одноразовый ⇒
                    # обновить пару может ровно один владелец карточки. Если в
                    # карточке на диске уже **другой** access-токен — обновил второй
                    # потребитель (десктоп): берём его и проверяем снова, а не ищем
                    # вендора и не переавторизовываемся.
                    changed, fresh_access = pool.pair_refreshed_by_other(card, access)
                    if changed:
                        self.log("локальный пул: %s — мой access не принимают, но в "
                                 "карточке уже другой токен (обновил второй потребитель) "
                                 "— беру свежий и проверяю снова" % ident)
                        access = fresh_access
                        probe = pool.token_state(access)
                        state = str(probe.get("state") or "unknown")
                        why_alive = str(probe.get("why") or "")
                if state == "dead":
                    # ⚠️ **Токен не чиним** (решение владельца 15.12.2026, 17:30):
                    # у аккаунта ОДИН токен — он используется, и до следующего дня
                    # аккаунт уходит в конец очереди. Ни refresh, ни вход по паролю.
                    # Просто берём следующую карточку.
                    pool.mark_used(card, reason="токен не принимается: %s" % why_alive)
                    pool.release_busy(card, reason="токен не принимается")
                    why_all.append("%s: токен не принимается (%s) — беру следующую карточку"
                                   % (ident, why_alive))
                    self.log("локальный пул: %s — токен не принимается (%s); не чиним "
                             "(один токен на аккаунт) — беру следующую карточку"
                             % (ident, why_alive))
                    continue
                if state == "alive":
                    pass                    # ↓ идём ставить
                elif state == "empty":
                    pool.mark_used(card, reason="аккаунт пуст: %s" % why_alive)
                    pool.release_busy(card, reason="аккаунт пуст: %s" % why_alive,
                                       remaining=0.0, status="exhausted")
                    why_all.append("%s: аккаунт пуст (%s)" % (ident, why_alive))
                    continue
                elif state == "network":
                    why_all.append("%s: сеть при проверке (%s) — карточку не трогаю"
                                   % (ident, why_alive))
                    continue
                else:
                    pool.mark_used(card, reason="токен не принимается: %s" % why_alive)
                    pool.release_busy(card, reason="токен не принимается")
                    why_all.append("%s: пара не принимается (%s)" % (ident, why_alive))
                    continue
            elif state == "network":
                # ⚠️ Сеть — это **не** вердикт о токене: карточку не выбрасываем
                # и статус не меняем. Но ставить непроверенный вход нельзя ⇒
                # берём следующего кандидата.
                why_all.append("%s: сеть (%s) — карточку не трогаю, беру следующего"
                               % (ident, why_alive))
                continue
            elif state != "alive":
                why_all.append("%s: непонятный ответ вендора (%s)" % (ident, why_alive))
                continue
            # ── кандидат живой ⇒ в очередь FIFO (выбор ниже) ─────────────────
            alive.append({
                "card": card, "data": data, "access": access, "ident": ident,
                "remaining": probe.get("remaining"),
                "nearest_expire_ms": probe.get("nearest_expire_ms"),
            })
            continue
            # ── кандидат живой и платить есть чем ⇒ ставим ──────────────────
            expires_ms = 0
            try:
                # ⚠️ **Срок жизни пары — в МИЛЛИСЕКУНДАХ.** `token_expires_in` в
                # карточке пула — это **СЕКУНДЫ** (43200 = 12 ч). Раньше сюда шли
                # секунды ⇒ `build_record` писал `expiresAtMs = 43200`, то есть
                # запись входа рождалась **просроченной с 1 января 1970 года** ⇒
                # десктоп новый вход не брал и продолжал работать на прежнем
                # (исчерпанном) аккаунте (живой случай 14.12.2026, 17:19:28:
                # «применение входа: записано», а сессия продолжала падать с 50110).
                expires_ms = int(pool.pair_expiry_ms(card))
            except Exception:  # noqa: BLE001 — срок не вычислили ⇒ клиент поставит свой
                expires_ms = 0
            # Занятость — наша: помечаем в карточке (пул её видит и не отдаст
            # аккаунт второй раз).
            pool.mark_busy(card)
            info = {
                "access": access,
                "refresh": str(data.get("refresh_token") or ""),
                "expires_ms": expires_ms,
                "email": str(data.get("email") or ""),
                "karman_id": ident,
                "tier": None,
                "why": "локальный пул",
                "attempt": 1,
                "probe": "credit/details: остаток %s" % (probe.get("remaining")),
                "local_card": card,
                "local_pool": True,
            }
            return True, ("локальный пул: аккаунт %s (%s); остаток %s"
                          % (ident, data.get("email") or "—",
                             probe.get("remaining"))), info
        if alive:
            # ⚠️ **FIFO**: из живых — тот, чей ближайший грант сгорает раньше.
            def _fifo_key(row: dict):
                exp = row.get("nearest_expire_ms")
                try:
                    exp = int(exp) if exp else 0
                except (TypeError, ValueError):
                    exp = 0
                return (0 if exp else 1, exp or 0, -(row.get("remaining") or 0))
            alive.sort(key=_fifo_key)
            chosen = alive[0]
            card = chosen["card"]
            data = chosen["data"]
            access = chosen["access"]
            ident = chosen["ident"]
            expires_ms = 0
            try:
                expires_ms = int(pool.pair_expiry_ms(card))
            except Exception:  # noqa: BLE001 — срок не вычислили ⇒ клиент поставит свой
                expires_ms = 0
            pool.mark_busy(card)
            near = chosen.get("nearest_expire_ms")
            near_txt = ""
            if near:
                try:
                    near_txt = " ближайший грант сгорает %s" % time.strftime(
                        "%d.%m %H:%M", time.localtime(int(near) / 1000))
                except Exception:  # noqa: BLE001
                    near_txt = ""
            info = {
                "access": access,
                "refresh": str(data.get("refresh_token") or ""),
                "expires_ms": expires_ms,
                "email": str(data.get("email") or ""),
                "karman_id": ident,
                "tier": None,
                "why": "локальный пул",
                "attempt": 1,
                "probe": "credit/details: остаток %s%s" % (chosen.get("remaining"), near_txt),
                "local_card": card,
                "local_pool": True,
            }
            self.log("локальный пул: FIFO — выбрана %s (живых кандидатов %d, "
                     "ближайший к сгоранию грант%s); остаток %s"
                     % (ident, len(alive),
                        (" до %s" % time.strftime("%d.%m %H:%M",
                                                 time.localtime(int(near) / 1000))) if near else " неизвестен",
                        chosen.get("remaining")))
            return True, ("локальный пул: аккаунт %s (%s); остаток %s%s"
                          % (ident, data.get("email") or "—",
                             chosen.get("remaining"), near_txt)), info
        return False, ("локальный пул: подходящего кандидата нет (%s)"
                       % "; ".join(why_all[-4:]) or "пул пуст"), {}

    def dead_account_ids(self) -> set:
        """Аккаунты, у которых клиент видел отказ вендора (401/403).

        Их пара токенов не работает; сам аккаунт может быть живым (пул
        переполучит токены), поэтому **статус пула мы не трогаем** — просто
        пока не берём этот аккаунт.
        """
        out: set = set()
        for kid, row in self.read_leases().items():
            if not isinstance(row, dict):
                continue
            if str(row.get("status") or "") == "нерабочий":
                out.add(str(kid))
        return out

    # ── предохранитель КАРМАНА ──────────────────────────────────────────────

    def karman_breaker_until(self) -> int:
        """До какого момента в КАРМАН не ходим (мс; 0 ⇒ можно идти)."""
        return int(self.load_state().get("karman_off_until_ms") or 0)

    def karman_breaker_open(self) -> bool:
        """Открыт ли предохранитель (КАРМАН не отвечал подряд)."""
        until = self.karman_breaker_until()
        return bool(until) and until > int(time.time() * 1000)

    def note_karman_failure(self, why: str = "") -> None:
        """КАРМАН не ответил — считаем неудачу и, возможно, включаем предохранитель.

        ⚠️ `why` — **причина** неудачи: она пишется в состояние, чтобы журнал
        отвечал на вопрос «почему карман недоступен» (а не просто «предохранитель
        до 13:09»).
        """
        data = self.load_state()
        fails = int(data.get("karman_fails") or 0) + 1
        data["karman_fails"] = fails
        if why:
            data["karman_last_error"] = str(why)[:200]
            data["karman_last_error_ms"] = int(time.time() * 1000)
        if fails >= KARMAN_FAILS_TO_TRIP:
            data["karman_off_until_ms"] = int(time.time() * 1000) + KARMAN_BREAKER_MIN * 60_000
            data["karman_fails"] = 0
        self._write_state(data)

    def _karman_breaker_reason_text(self) -> str:
        """Почему предохранитель открыт — коротко, для журнала."""
        data = self.load_state()
        why = str(data.get("karman_last_error") or "").strip()
        if not why:
            return ""
        at = int(data.get("karman_last_error_ms") or 0)
        stamp = _fmt_ms(at) if at else "неизвестно"
        return "; последняя неудача в %s: %s" % (stamp, why)

    def note_karman_ok(self) -> None:
        """КАРМАН ответил — предохранитель снимаем."""
        data = self.load_state()
        if data.get("karman_fails") or data.get("karman_off_until_ms"):
            data["karman_fails"] = 0
            data["karman_off_until_ms"] = 0
            data.pop("karman_last_error", None)
            data.pop("karman_last_error_ms", None)
            self._write_state(data)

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

    def acquire(self, force: bool = False) -> tuple[bool, str, dict]:
        """Взять свежий аккаунт у КАРМАНА. **Ничего не пишем** в профиль.

        Возвращает `(ok, описание, аккаунт)`.

        ⚠️ Проверки те же, что и в `minimax-switch.cmd_pull`: остаток жизни
        access-токена ≥ 30 мин (иначе десктоп отвергнет запись и сотрёт вход)
        и ответ панели вендора. Дублирование намеренное: `cmd_pull` не разбит
        на шаги, а ядру нужны шаги по отдельности — их же потом встроит
        основная версия переключателем.

        ⚠️ `force=True` — **идём в КАРМАН даже при открытом предохранителе**.
        Заказ владельца (18.12.2026, 13:00): *«почему карман недоступен, зачем
        эти паузы, сделай так чтобы был доступен всегда для получения
        аккаунтов»*. Живой случай того же дня: сеть легла в 07:54, лайт
        набил предохранитель, а когда сеть ожила в 12:30, аккаунт десктопа
        уже был мёртв (0 очков) — и лайт **15 минут не ходил** в живой
        КАРМАН, потому что предохранитель был открыт. Работа стояла.
        Теперь предохранитель — это только «не тратить время», а «аккаунт
        нужен сейчас» ⇒ идём.
        """
        try:
            sw = self.switch
        except Exception as exc:  # noqa: BLE001
            return False, "механика входа недоступна: %s" % exc, {}

        # ── КАРМАН — единственный источник аккаунтов ───────────────────────
        # ⚠️ **Решение владельца (17.12.2026):** аккаунты берём **из КАРМАНА** —
        # это единый пул MiniMax. Локальный пул на этой машине — **не** источник
        # для lite: он сам наполняет Карман (подача карточек через
        # `POST /api/minimax/accounts/intake`, скрипт `minimax_karman_feed.py`),
        # а забирает из Кармана — lite. Прежнее правило «локальный пул — первый
        # и главный источник» (14.12.2026) отменено: тогда сайт Кармана был
        # недоступен. Сейчас в локальный пул lite **не ходит** — даже если
        # каталог пула есть и в нём есть живые карточки: единственный источник
        # аккаунтов — Карман, а локальный пул остаётся источником подачи.
        #
        # ⚠️ Карман может быть недоступен (сеть). Чтобы не висеть по минутам,
        # после серии неудач включается **предохранитель**: в Карман не ходим
        # KARMAN_BREAKER_MIN минут.
        #
        # ⚠️ **Но аккаунт нужен сейчас** (`force=True`) ⇒ идём в любом случае:
        # ждать хуже, чем потратить один таймаут (заказ владельца 18.12.2026,
        # 13:00: «сделай так чтобы был доступен всегда для получения
        # аккаунтов»).
        if self.karman_breaker_open() and not force:
            return False, ("Карман недоступен (предохранитель до %s%s) — жду"
                           % (_fmt_ms(self.karman_breaker_until()),
                              self._karman_breaker_reason_text())), {}
        if force and self.karman_breaker_open():
            self.log("предохранитель Кармана открыт, но аккаунт нужен сейчас — "
                     "иду в Карман")
        project, target = self.karman_target()
        # ⚠️ **Не долбим один и тот же аккаунт** (живой случай 18.12.2026,
        # 13:19): Карман отдаёт по кругу, а в кругу сейчас один аккаунт с нулём
        # очков ⇒ lite спрашивал 25 раз подряд и получал его же. Хватит двух:
        # если Карман **повторил** аккаунт — все, что он может дать, мы уже
        # видели ⇒ ждём следующего прохода (или подачи в Карман).
        seen_ids: set[str] = set()
        for attempt in range(1, MAX_PULL_TRIES + 1):
            status, payload = self.karman_available(project, target)
            if status != 200:
                why = payload.get("error") if isinstance(payload, dict) else None
                self.note_karman_failure("Карман ответил %s: %s"
                                         % (status, why or "без пояснения"))
                return False, "Карман ответил %s: %s" % (status, why or ""), {}
            account = payload.get("account") or {}
            access = str(payload.get("access_token") or "")
            if not access:
                reason = str(payload.get("reason") or "")
                if reason == "no_free_accounts":
                    self.note_karman_ok()
                    return False, ("свободных аккаунтов в пуле Кармана нет — "
                                   "аккаунты вернутся на ночном сбросе (00:00 / 03:00 МСК)"), {}
                if reason == "no_handable_accounts":
                    self.note_karman_ok()
                    return False, ("пул Кармана полон, но выдавать некому "
                                   "(no_handable_accounts) — аккаунты заняты сессиями"), {}
                if reason == "vendor_unavailable":
                    # Карман ответил, но вендор ему не ответил ⇒ это не отказ
                    # Кармана: предохранитель не включаем.
                    self.note_karman_ok()
                    return False, ("вендор не ответил Карману (vendor_unavailable) — "
                                   "пул не трогаю, жду вендора"), {}
                self.note_karman_ok()
                return False, "готовых токенов нет (reason=%s)" % reason, {}
            karman_id = account.get("id")
            email_hint = str(account.get("email") or "")
            seen_key = str(karman_id or email_hint or "")
            if seen_key and seen_key in seen_ids:
                # ⚠️ Карман **повторил** аккаунт ⇒ дальше круга идти некуда.
                self.log("Карман отдаёт тот же аккаунт (%s) — прошу следующий позже"
                         % (email_hint or seen_key))
                return False, ("Карман отдаёт тот же аккаунт (%s) — беру следующий "
                               "позже" % (email_hint or seen_key)), {}
            if seen_key:
                seen_ids.add(seen_key)
            try:
                expires = int(payload.get("expires_at_ms") or 0)
            except (TypeError, ValueError):
                expires = 0
            # ── ПРОВЕРКА ОЧКОВ — У СЕБЯ (заказ владельца 17.12.2026) ────────
            # Карман отдаёт аккаунты **по кругу и без проверок**: с боевого
            # бокса вендор режет проверки по IP, поэтому проверять работо­
            # способность там бессмысленно. Проверяем **мы**, на этой машине,
            # где вендор проходит.
            #
            # 1) **Свежая пара — из своей карточки по почте.** Access у Кармана
            #    может быть протухшим (у Кармана пары не обновляют), а у нас
            #    та же пара лежит в карточке локального пула, которую обновляет
            #    `refresh_pairs.py` (входом по паролю).
            # 2) **Очки — `credit/details`.** Есть ⇒ аккаунт годится (ставим его
            #    на десктоп). Нет ⇒ очков у аккаунта нет ⇒ **просим у Кармана
            #    следующий** (следующий запрос = следующий аккаунт по кругу).
            email = str(account.get("email") or "")
            card = self.local_card_by_email(email)
            if card is not None:
                local_access = str((card.get("data") or {}).get("access_token") or "")
                if local_access:
                    access = local_access
                    try:
                        import minigen_lite_pool as pool
                        expires = int(pool.pair_expiry_ms(card))
                    except Exception:  # noqa: BLE001 — срок не вычислили ⇒ клиент поставит свой
                        pass
                    self.log("взял свежую пару из своей карточки (%s)" % email)
            if not access:
                self.log("Карман отдал аккаунт %s, а входа нет (ни у Кармана, ни в "
                         "моей карточке) — прошу следующий" % (email or "-"))
                continue
            points = self.points_state(access)
            if points.get("state") == "empty":
                self.log("Карман отдал аккаунт %s, а очков нет (%s) — прошу у Кармана "
                         "следующий" % (email or "-", points.get("why") or "остаток 0"))
                continue
            if expires:
                life = (expires - time.time() * 1000) / 60000.0
                if life < MIN_TOKEN_LIFE_MIN:
                    # ⚠️ Протухший вход — это НЕ «плохой аккаунт», это «нечем
                    # войти». Продлевать цепочку у Кармана больше нельзя: с
                    # 17.12.2026 Карман отдаёт аккаунты по кругу и продление не
                    # делает (ручка `renew` отвечает 409 «аккаунт выдан другой
                    # комнате»). Свежую пару привозит подача: `refresh_pairs.py`
                    # (вход по паролю) → `intake` в Карман → новая пара в моей
                    # карточке. Пока её нет — берём следующий аккаунт по кругу.
                    self.log("вход кандидата протух (живёт %.0f мин) — беру следующий "
                             "у Кармана" % life)
                    continue
            # (2) ПАНЕЛЬ ВЕНДОРА — это СОВЕТ, а не приговор.
            #     ⚠️ Живой случай 10–11.12.2026: панель `signin/status` отдавала
            #     HTTP 500 (сбой вендора), и клиент на это **выбрасывал**
            #     кандидата и брал следующего — 195 аккаунтов пула за два дня
            #     сгорели, не отработав ни разу. Сбой вендора — не вердикт о
            #     токене: того же кандидата пробуем ещё раз, и если вендор не
            #     ожил — **подбор прерываем** (пул не трогаем).
            http = 0
            for retry in range(1, VENDOR_RETRY_TRIES + 1):
                http, _ = self.vendor_panel(access)
                if http == 200 or http in (401, 403):
                    break
                if retry < VENDOR_RETRY_TRIES:
                    self.log("панель вендора ответила HTTP %s (сбой, не вердикт о "
                             "токене) — пробую тот же токен (%d/%d)"
                             % (http, retry, VENDOR_RETRY_TRIES))
                    time.sleep(VENDOR_RETRY_PAUSE_SEC)
            if http in (401, 403):
                self.log("вендор отверг токен кандидата (HTTP %s) — беру следующий" % http)
                continue
            panel_silent = http != 200
            if panel_silent:
                self.log("панель вендора молчит (HTTP %s) — вердикт о кандидате даёт "
                         "живая проба модели" % http)
            # ⚠️ **Живая проверка кандидата** (07.12.2026): пул Кармана содержит
            # аккаунты, у которых «клетку забрали раньше — очки уже потрачены»
            # (это пишет сам Карман). Панель вендора показывает дневной грант,
            # а не остаток ⇒ мёртвый аккаунт выглядит как «1000 очков». Ставить
            # его в профиль нельзя: десктоп будет биться в отказ по очкам.
            #
            # ⚠️ Когда панель молчит (сбой вендора) — вердикт даёт именно проба:
            # модель отвечает ⇒ кандидат годен.
            probe, why_probe = self.probe_token(access)
            if probe in ("exhausted", "invalid"):
                self.log("Карман отдал мёртвый аккаунт (%s: %s) — беру следующий"
                         % (probe, why_probe))
                continue
            if probe == "unknown":
                if panel_silent:
                    # И панель, и проба молчат ⇒ вендор недоступен. Подбор
                    # прерываем: **пул не трогаем** (иначе сожжём аккаунты).
                    return False, ("вендор не отвечает (панель HTTP %s, проба: %s) — "
                                   "пул не трогаю, жду вендора" % (http, why_probe)), {}
                self.log("проба кандидата неясна (%s) — беру его: сеть ≠ смерть аккаунта"
                         % why_probe)
            info = {
                "access": access,
                "refresh": str(payload.get("refresh_token") or ""),
                "expires_ms": expires,
                "email": str(account.get("email") or ""),
                "karman_id": karman_id,
                "tier": payload.get("tier"),
                "why": payload.get("why"),
                "attempt": attempt,
                "probe": probe,
            }
            return True, ("Карман отдал аккаунт (id=%s, email=%s, tier=%s; проба: %s)"
                          % (karman_id, account.get("email"),
                             payload.get("tier"), probe)), info
        self.note_karman_failure("Карман %d раз подряд отдал негодный токен" % MAX_PULL_TRIES)
        return False, "Карман %d раз подряд отдал негодный токен — беру следующий позже" % MAX_PULL_TRIES, {}

    # ── продление цепочки токенов у Кармана ─────────────────────────────────

    def karman_renew(self, account_id) -> tuple[bool, str, int, str]:
        """Продлить цепочку токенов у Кармана (`POST /api/minimax/renew`).

        Зачем это клиенту: короткий access-токен (осталось меньше 30 минут) —
        это **не «плохой аккаунт»**. Раньше клиент в этом месте выбрасывал
        кандидата, а Карман уже считал его занятым ⇒ аккаунт выпадал из пула
        на сутки. Теперь мы **продлеваем цепочку у Кармана**: тот же аккаунт,
        свежий access, аккаунт остаётся в работе.

        Возвращает `(ok, access, expires_at_ms, причина)`.
        """
        if account_id is None:
            return False, "", 0, "у аккаунта нет id Кармана"
        try:
            sw = self.switch
            base = str(sw.karman_base() or "").rstrip("/")
            token = str(sw.karman_token() or "")
        except Exception as exc:  # noqa: BLE001 — нет связи с Карманом
            return False, "", 0, "механика Кармана недоступна: %s" % exc
        if not base or not token:
            return False, "", 0, "нет адреса КАРМАНА или room-токена"
        project, area = self.karman_target()
        body = json.dumps({"account_id": int(account_id)}).encode("utf-8")
        headers = {"Authorization": "Bearer " + token,
                   "Content-Type": "application/json", "Accept": "application/json"}
        if project:
            headers["X-MiniMax-Project"] = project
        if area:
            headers["X-MiniMax-Area"] = area
        req = urllib.request.Request("%s/api/minimax/renew" % base, data=body,
                                     method="POST", headers=headers)
        try:
            with _open_with_fallback(req, 30)[0] as resp:
                payload = json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            try:
                err = json.loads(exc.read().decode("utf-8", "replace"))
            except Exception:  # noqa: BLE001
                err = {}
            why = err.get("error") if isinstance(err, dict) else None
            return False, "", 0, "Карман отказал (HTTP %s): %s" % (exc.code, why or "")
        except Exception as exc:  # noqa: BLE001 — сеть/вендор
            return False, "", 0, "продление не прошло: %s: %s" % (type(exc).__name__, exc)
        access = str((payload or {}).get("access_token") or "")
        if not access:
            return False, "", 0, "Карман не вернул access-токен"
        try:
            expires = int((payload or {}).get("expires_at_ms") or 0)
        except (TypeError, ValueError):
            expires = 0
        return True, access, expires, "продлено Карманом"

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

        ⚠️ **Запасной путь обязателен** (живой случай 10.12.2026, 07:32):
        запрос шёл только «напрямую», а на этой машине вендор напрямую
        недостижим ⇒ живая проверка молчала ⇒ детектор отказа по очкам
        ждал **окончания** сессии (13 минут вместо 1–2). Теперь путь тот же,
        что у панели вендора: сначала напрямую, потом через прокси.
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
            resp, how = _open_with_fallback(req, PROBE_TIMEOUT)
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
            return "unknown", "проба не прошла: %s: %s" % (type(exc).__name__, str(exc)[:160])
        try:
            with resp:
                resp.read()
                return "ok", "вендор ответил %s (%s)" % (resp.status, how)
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
        except Exception as exc:  # noqa: BLE001
            return "unknown", "проба не прошла: %s: %s" % (type(exc).__name__, str(exc)[:160])

    def probe_current(self) -> tuple:
        """Живая проверка ТЕКУЩЕГО входа профиля (токен из стора)."""
        try:
            sw = self.switch
            rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
        except Exception as exc:  # noqa: BLE001
            return "unknown", "стор профиля не прочитан: %s" % exc
        return self.probe_token(str(rec.get("accessToken") or ""))

    # ── вердикт по текущему аккаунту ─────────────────────────────────────────

    def current_remaining(self, token: str = "") -> float | None:
        """Настоящий остаток очков ТЕКУЩЕГО аккаунта (`credit/details`).

        Остаток — единственный честный признак «аккаунт исчерпан»: панель
        вендора показывает **номинал** дневного гранта (400/1000), а не то,
        что осталось.
        """
        try:
            sw = self.switch
            if not token:
                rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                    sw.store_key(self.profile_dir)) or {}
                token = str(rec.get("accessToken") or "")
        except Exception:  # noqa: BLE001 — стор не прочитан ⇒ остаток неизвестен
            return None
        if not token:
            return None
        try:
            return _vendor_remaining(sw, token)
        except Exception:  # noqa: BLE001
            return None

    def current_account_verdict(self, since_ms: int = 0) -> tuple[str, str]:
        """Вердикт по ТЕКУЩЕМУ аккаунту: exhausted / broken / stuck / alive / unknown.

        ⚠️ **Это правило, по которому решается смена аккаунта** (заказ
        владельца 11.12.2026): «переключать аккаунт только когда текущий
        действительно исчерпан (остаток читать через `credit/details`) или
        нерабочий, а не по таймеру и не часто».

        * `exhausted` — очки кончились: `credit/details` показал остаток 0
          либо проба вендора сказала «insufficient balance (1008)»;
        * `broken` — вендор не принимает вход (401/403) **или запись входа в
          профиле непригодна** (просрочена ⇒ десктоп её не берёт);
        * `stuck` — **десктоп застрял**: после отказа в сессии есть упавшие
          ходы и ни одного завершённого ⇒ работа стоит, даже если проба
          отвечает 200 (живой случай 14.12.2026, 17:19–17:21: «модель
          отвечает, остаток 6849.92», а сессия падала с 50110 трижды подряд);
        * `alive` — есть прогресс сессии после отказа ⇒ **менять аккаунт
          нельзя**;
        * `unknown` — вендор не ответил и непонятно, идёт ли работа ⇒ это **НЕ**
          «кончились очки» ⇒ пул не трогаем.

        Живой случай 11.12.2026: панель вендора отдавала HTTP 500, сессия
        падала с 50110, а у аккаунта было **4543 очка** и модель отвечала. Старый
        код видел «отказ по очкам» и менял аккаунт — то есть сжигал пул впустую.
        """
        try:
            sw = self.switch
            rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
        except Exception as exc:  # noqa: BLE001
            return "unknown", "стор профиля не прочитан: %s" % exc
        token = str(rec.get("accessToken") or "")
        if not token:
            return "broken", "в сторе профиля нет access-токена"
        # ⚠️ **Запись входа должна быть живой**: просроченная запись ⇒ десктоп
        # работает на прежнем аккаунте, а проба по токену из стора отвечает 200.
        store_ok, store_why = self.store_record_usable()
        if not store_ok:
            return "broken", ("запись входа в профиле непригодна (%s) ⇒ десктоп "
                              "работает не на этом аккаунте" % store_why)
        remaining = self.current_remaining(token)
        probe, why_probe = self.probe_token(token)
        progress_ok, progress_why = self.session_progress(int(since_ms or 0))
        if probe == "invalid":
            return "broken", "вендор не принимает вход (401/403): %s" % why_probe
        if probe == "exhausted":
            return "exhausted", "вендор отказал по лимиту: %s" % why_probe
        if probe == "ok":
            if remaining is not None and remaining <= EXHAUSTED_REMAINING_EPS:
                return "exhausted", ("остаток очков исчерпан (credit/details: %s)"
                                     % _fmt_amount(remaining))
            if progress_ok:
                return "alive", ("аккаунт жив: модель отвечает, остаток очков %s; %s"
                                 % (_fmt_amount(remaining), progress_why))
            # Модель отвечает, но ходов после отказа нет ⇒ десктоп стоит.
            return "stuck", ("модель отвечает, остаток очков %s, но %s ⇒ десктоп "
                             "не идёт, работать на этом аккаунте нельзя"
                             % (_fmt_amount(remaining), progress_why))
        # Проба неясна (сеть/сбой вендора) — но остаток очков мы, может быть, знаем.
        if remaining is not None and remaining <= EXHAUSTED_REMAINING_EPS:
            return "exhausted", ("остаток очков исчерпан (credit/details: %s), "
                                 "вендор не ответил" % _fmt_amount(remaining))
        if not progress_ok and "упавших: 0" not in progress_why:
            return "stuck", ("вендор не ответил (%s); %s ⇒ работа стоит"
                             % (why_probe, progress_why))
        return "unknown", ("вендор не ответил: %s; остаток очков %s"
                           % (why_probe, _fmt_amount(remaining)))

    # ── применение авторизации ──────────────────────────────────────────────

    @staticmethod
    def _meta_account_id(value) -> int | None:
        """Идентификатор для `write_meta(karman_id=...)` — только целый.

        ⚠️ У **локального пула** идентификатор аккаунта — это почта
        (`9999@example.invalid`), а `minimax-switch.write_meta` приводит
        `karman_id` к `int()` ⇒ с почтой он падает с ValueError. Поэтому
        нечисловой идентификатор в `karman_account_id` не пишем, а кладём
        отдельно (`local_account_id`).
        """
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _patch_meta(self, extra: dict) -> None:
        """Дописать поля в метаданные профиля (после `write_meta`)."""
        try:
            sw = self.switch
            path = self.profile_dir / sw.META_NAME
            data = sw.read_meta(self.profile_dir) or {}
            data.update(extra)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        except Exception:  # noqa: BLE001 — метаданные не критичны
            pass

    def apply(self, account: dict) -> tuple[bool, str]:
        """Поставить авторизацию в профиль по умолчанию.

        Бесшовно и с бэкапом:
        * токен кладётся в стор профиля **с сохранением `loginEpoch`** ⇒ десктоп
          не считает вход сменившимся, идущие ходы не умирают;
        * перед записью делается **бэкап** `auth.json.bak-<дата>` (дело общего
          модуля `minimax-switch.write_store`);
        * состояние приложения (`auth-state.json`) тоже обновляется — иначе
          перезапущенный десктоп продолжит считать себя вышедшим из аккаунта.

        Десктоп при этом **не закрывается и не перезапускается**.

        ⚠️ **Проверка токена — живой пробой модели, а НЕ панелью вендора**
        (живой случай 12.12.2026, 00:11–00:35): панель `signin/status` отдавала
        HTTP 500, а общий `minimax-switch.install_pair` на это **отказывался
        записывать вход** («токен не отвечает панели») ⇒ аккаунт, который Карман
        уже отдал и который **отвечает модели**, уходил в пул сгоревшим: 15
        аккаунтов подряд взято и ни одного не поставлено. Теперь вход ставится,
        если токен **отвечает модели**; панель нужна только для клетки и
        номинала в журнале.

        Общий модуль `minimax-switch.py` при этом **не меняем** — он общий с
        основной версией МиниГена; лайт-версия просто делает установку сама
        (теми же его помощниками: `build_record`/`write_store`/`write_app_state`/
        `write_meta`).
        """
        if not account or not account.get("access"):
            return False, "нет полученного аккаунта — ставить нечего"
        try:
            sw = self.switch
        except Exception as exc:  # noqa: BLE001
            return False, "механика входа недоступна: %s" % exc
        if not all(hasattr(sw, name) for name in
                   ("build_record", "write_store", "write_app_state", "write_meta")):
            # Старый/урезанный модуль — откатываемся на его путь установки.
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
            detail = " | ".join(line.strip() for line in
                                buf.getvalue().strip().splitlines() if line.strip())
            if not ok:
                return False, detail or "вендор не подтвердил выданный токен — вход не тронут"
            return True, detail or "вход записан"

        access = str(account.get("access") or "")
        # 0) ⚠️ **Настоящий остаток — ДО записи.** `credit/details` отвечает
        # HTTP 200 и на **пустом** аккаунте (остаток 0 в теле) ⇒ «модель
        # ответила» ещё не значит «есть чем платить». Проверяем остаток
        # живой пробой: 0 ⇒ вход в стор **не** ставим (решение владельца
        # 15.12.2026: карточка с остатком 0 ⇒ `exhausted`, берём следующую).
        try:
            remaining_now = _vendor_remaining(sw, access)
        except Exception:  # noqa: BLE001 — остаток не узнали ⇒ не вердикт
            remaining_now = None
        if remaining_now is not None and remaining_now <= 0:
            return False, ("остаток 0 (credit/details) — вход не тронут, "
                           "карточка пустая")
        # 1) Живая проверка токена (единственный честный признак «жив»).
        verdict, why_probe = self.probe_token(access)
        cell: dict = {}
        panel_status = 0
        try:
            panel_status, payload = self.vendor_panel(access)
            if panel_status == 200:
                cell = sw.today_cell(payload) or {}
        except Exception:  # noqa: BLE001 — панель не обязана отвечать
            payload = {}
        panel_ok = panel_status == 200 and \
            (payload.get("base_resp") or {}).get("status_code") == 0
        if verdict in ("exhausted", "invalid"):
            return False, ("токен негоден (%s: %s) — вход не тронут"
                           % (verdict, why_probe))
        if verdict == "unknown" and not panel_ok:
            # ⚠️ Код вендора в панели (например 1406010471 «Daily check-in Credits
            # are currently unavailable») — это НЕ подтверждение токена ⇒ панель
            # ничего не сказала о паре ⇒ ставить непроверенный вход нельзя.
            return False, ("токен не подтверждён ни пробой (%s), ни панелью (HTTP %s) — "
                           "вход не тронут" % (why_probe, panel_status))
        try:
            store = sw.read_store(self.profile_dir)
            previous = (store.get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
            app = sw.read_app_state(self.profile_dir) or {}
            gen = max(int(previous.get("generation") or 0),
                      int(app.get("generation") or 0)) + 1
            record = sw.build_record(access, account.get("refresh") or "",
                                     account.get("expires_ms"), previous,
                                     account.get("email") or "", generation=gen)
            # ⚠️ **Запись входа обязана быть живой на момент записи.** Раньше сюда
            # попадали СЕКУНДЫ (`token_expires_in`) вместо миллисекунд ⇒ запись
            # рождалась просроченной с 1970 года ⇒ десктоп новый вход не брал
            # (живой случай 14.12.2026, 17:19:28: «применение входа: записано»,
            # а сессия продолжала падать с 50110 по старому аккаунту).
            expires_at = int(record.get("expiresAtMs") or 0)
            if expires_at <= int(time.time() * 1000):
                record["expiresAtMs"] = int(time.time() * 1000) + DEFAULT_TOKEN_TTL_MS
                expires_at = int(record["expiresAtMs"])
            # Бэкап прежней записи — на случай, если проверка вендором новый
            # вход не подтвердит (тогда откатываемся, а не оставляем в профиле
            # негодный вход: раньше «не оставляю его» означало только строку в
            # журнале, а запись оставалась).
            self._rollback_record = dict(previous) if previous else None
            sw.write_store(self.profile_dir, {
                "schemaVersion": 1,
                "records": {sw.store_key(self.profile_dir): record},
            })
            sw.write_app_state(self.profile_dir, record["generation"],
                               record["expiresAtMs"])
            meta_id = self._meta_account_id(account.get("karman_id"))
            if account.get("email") or meta_id is not None:
                sw.write_meta(self.profile_dir, email=account.get("email") or "",
                              karman_id=meta_id)
            if account.get("local_pool") and account.get("karman_id"):
                # Локальный пул: идентификатор аккаунта — не число Кармана,
                # поэтому лежит отдельным полем.
                self._patch_meta({"local_account_id": str(account.get("karman_id")),
                                  "account_source": "local-pool"})
        except Exception as exc:  # noqa: BLE001
            return False, "запись входа сорвалась: %s: %s" % (type(exc).__name__, exc)
        detail = ("записано в %s | проверка: %s | клетка=%s очки=%s"
                  % (self.profile_dir.name, why_probe,
                     cell.get("day_no"), cell.get("points")))
        return True, detail

        detail = " | ".join(line.strip() for line in buf.getvalue().strip().splitlines() if line.strip())
        if not ok:
            return False, detail or "вендор не подтвердил выданный токен — вход не тронут"
        return True, detail or "вход записан"

    # ── продление (бесплатно, пул не тратится) ──────────────────────────────

    def extend(self) -> tuple[bool, str]:
        """Продлить текущий аккаунт дневным бонусом (claim).

        ⚠️ **Продление ВЫКЛЮЧЕНО** (решение владельца от 11.12.2026: «156
        вызовов, ни одного успеха»). Вендор на `POST /signin/claim` отдаёт
        HTTP 500 (код `1406011050`), очки не начисляются; оборачивать это как
        пополнение нельзя. Поэтому функция **ничего не зовёт** и честно
        говорит, почему.

        Сам путь оставлен в коде: когда вендор починят — вернёмся к нему.

        Claim идемпотентен по суткам: если дневная клетка уже забрана, очки
        **не добавятся**. Поэтому «продление успешно» — это не «панель ответила
        200» и не «у клетки есть очки», а «очки **реально** прибавились»:
        сравниваем настоящий остаток (`credit/details`) ДО и ПОСЛЕ.

        ⚠️ Живой случай 08.12.2026: проверка «продлён» опиралась на **номинал**
        клетки (`points` = 400/1000 — это дневной грант, а не остаток) ⇒
        аккаунт с нулевым остатком считался продлённым, а настоящее продление
        (смена аккаунта) в общий журнал не попадало вовсе.

        ⚠️ Лайт-версия не тянет тяжёлый модуль лечащего основной версии:
        запросы сделаны теми же средствами, что и там (панель и леджер вендора).
        """
        # ⚠️ **Продлений через `signin/claim` НЕ ДЕЛАЕМ НИКОГДА** (решение
        # владельца 15.12.2026). Раньше здесь стоял запрет от 11.12.2026
        # («156 вызовов, ни одного успеха» — вендор отдаёт HTTP 500), а сам
        # путь `POST /signin/claim` оставался в модуле мёртвым кодом после
        # `return` — и его наличие провоцировало «включить обратно». Теперь его
        # **нет вовсе**: продлевать карточку незачем — вместо продления её
        # **заменяют досрочно, по остатку** (`balance_margin`). Вендор к тому
        # же троттлит claim (HTTP 429, код 1400011431, 15.12.2026).
        return False, ("claim=?, продление выключено (решение владельца "
                       "15.12.2026): продлений через signin/claim не делаем "
                       "никогда — карточку меняем досрочно, по остатку")

    def probe_extend(self) -> tuple[bool, str]:
        """Пробное продление текущего аккаунта — с честной записью в журнал.

        Тот же путь, что и при ротации: `extend()` + строка в **общий** журнал
        «МиниГена». Ничего не меняет: ни вход, ни аккаунт, ни пул Кармана.

        ⚠️ Нужен, чтобы увидеть в общем журнале запись о продлении, не дожидаясь
        очередной смены аккаунта (заказ владельца 08.12.2026).
        """
        ok, why = self.extend()
        self.log("пробное продление аккаунта: %s (%s)" % ("ок" if ok else "нет", why))
        self.journal_main("продление аккаунта (claim) — %s ⇒ %s" % (
            why, "продлён" if ok else "не продлён"))
        return ok, why

    # ── полный цикл ─────────────────────────────────────────────────────────

    def balance_margin(self) -> dict:
        """Досрочный контроль остатка: пора ли менять карточку **ДО** 50110.

        ⚠️ **Зачем это нужно.** Общая пара профиля тратит очки быстро:
        замерено владельцем 15.12.2026 — ≈132,6 очка/мин ⇒ карточка пула
        (максимум ≈4000 очков) живёт ≈30 минут. Если ждать отказа 50110,
        нитка к этому моменту **уже упала** (так упала и нитка дела
        15.12.2026, 11:28). Значит менять надо **заранее**: остаток читаем
        живой пробой `credit/details`, скорость расхода измеряем по двум
        последним замерам, и когда до конца остаётся меньше
        `BALANCE_LEAD_MIN` минут — меняем карточку, пока очки ещё есть.

        ⚠️ **Смена бесшовна**: `loginEpoch` прежней записи сохраняется ⇒
        открытый десктоп подхватывает новый вход сам, идущий ход не умирает.

        ⚠️ **Сеть ≠ «мёртв»**: остаток не узнали ⇒ ничего не решаем (`swap:
        False`) и карточку не трогаем.

        Возвращает: `{"swap", "why", "remaining", "rate_per_min",
        "minutes_left", "reserve"}`.
        """
        out = {"swap": False, "why": "", "remaining": None, "rate_per_min": 0.0,
               "minutes_left": None, "reserve": 0.0}
        try:
            sw = self.switch
            rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
            token = str(rec.get("accessToken") or "")
        except Exception as exc:  # noqa: BLE001 — стор профиля не прочитали
            out["why"] = "стор профиля не прочитан: %s" % exc
            return out
        if not token:
            out["why"] = "в сторе профиля нет access-токена"
            return out
        remaining = _vendor_remaining(sw, token)
        if remaining is None:
            out["why"] = "остаток не узнали (сеть/вендор) — не вердикт, карточку не трогаю"
            return out
        out["remaining"] = remaining

        # ── скорость расхода: измеряем по двум последним замерам ──────────
        now = int(time.time() * 1000)
        state = self.load_state()
        samples = state.get("balance_samples")
        if not isinstance(samples, list):
            samples = []
        samples = [s for s in samples if isinstance(s, dict)][-8:]
        rate = 0.0
        if len(samples) >= 1:
            prev = samples[-1]
            try:
                prev_rem = float(prev.get("remaining"))
                prev_at = int(prev.get("at_ms") or 0)
                dt_min = (now - prev_at) / 60000.0
                if dt_min >= 0.5 and prev_rem >= remaining:
                    # Остаток уменьшился ⇒ это расход, а не смена аккаунта.
                    rate = (prev_rem - remaining) / dt_min
            except (TypeError, ValueError):
                rate = 0.0
        if rate <= 0:
            rate = DEFAULT_BURN_PER_MIN
        out["rate_per_min"] = round(rate, 1)

        reserve = max(MIN_BALANCE_RESERVE, rate * BALANCE_LEAD_MIN)
        out["reserve"] = round(reserve, 1)
        minutes_left = (remaining / rate) if rate > 0 else None
        out["minutes_left"] = (round(minutes_left, 1)
                               if minutes_left is not None else None)

        # Новый замер — и в состояние (чтобы в следующем проходе знать скорость).
        samples.append({"at_ms": now, "remaining": round(float(remaining), 2)})
        self._save_balance_samples(samples[-8:])

        if remaining <= 0:
            out["swap"] = True
            # ⚠️ Очки **кончились** — это и есть момент смены (заказ владельца
            # 18.12.2026: «подменять аккаунты в десктопе после того как на
            # аккаунте текущем кончатся очки»).
            out["exhausted"] = True
            out["why"] = ("остаток 0 — очки кончились, меняю аккаунт")
            return out
        if remaining <= reserve:
            out["swap"] = True
            # ⚠️ Остаток низкий, но **не ноль**: заранее НЕ меняем (заказ
            # владельца 18.12.2026) — ждём, пока очки кончатся по-настоящему.
            out["why"] = ("остаток %.2f при расходе %.1f очков/мин ⇒ до конца ≈%.0f мин "
                          "(запас %.0f) — жду конца очков, заранее не меняю"
                          % (remaining, rate, minutes_left or 0.0, reserve))
            return out
        out["why"] = ("остаток %.2f, расход %.1f очков/мин ⇒ до конца ≈%.0f мин — "
                      "запас есть" % (remaining, rate, minutes_left or 0.0))
        return out

    def _save_balance_samples(self, samples: list) -> None:
        """Записать замеры остатка в состояние — по ним считается скорость расхода.

        ⚠️ **Отдельная запись, а не `_save_state()`**: тот перечитывает файл
        состояния **заново** (`load_state()`) и потому забыл бы наши замеры ⇒
        скорость расхода всегда была бы «по умолчанию», а не измеренной
        (живой случай 15.12.2026, 12:10: замеры не сохранялись вовсе).
        """
        try:
            data = self.load_state()
            data["balance_samples"] = list(samples)
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
        except OSError:
            pass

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
            # ⚠️ **Досрочная замена по остатку** (решение владельца 15.12.2026).
            # Ждать отказа 50110 нельзя: к этому моменту нитка **уже упала**
            # (живой случай 15.12.2026, 11:28). Общая пара профиля тратит
            # ≈132,6 очка/мин ⇒ карточка пула живёт ≈30 минут. Значит
            # меняем карточку **заранее**, пока очки ещё есть.
            margin = self.balance_margin()
            proactive = bool(margin.get("swap"))
            if proactive:
                if margin.get("exhausted"):
                    # ⚠️ **Очки кончились** — меняем аккаунт сейчас (заказ
                    # владельца 18.12.2026: «подменять аккаунты в десктопе после
                    # того как на аккаунте текущем кончатся очки»).
                    result["why"] = str(margin.get("why") or "очки кончились")
                    self.release_current_account(state, "exhausted", result["why"])
                else:
                    # Остаток низкий, но не ноль: заранее **не** меняем — ждём
                    # конца очков (правило владельца 18.12.2026 отменяет досрочную
                    # замену 15.12.2026).
                    self.log("остаток на исходе (%s) — жду конца очков, заранее не меняю"
                             % margin.get("why"))
            if not force and not hit:
                # ⚠️ «Лечить нечего» — это **успешный** проход, а не сбой: отказа
                #    по очкам нет, аккаунт жив. Раньше здесь стояло `ok=False`, и
                #    окно (GUI) считало это ошибкой — индикатор горел «ошибка»
                #    часами, пока всё было живо (живой случай 07.12.2026).
                result.update({"ok": True, "action": "лечить нечего",
                               "why": ("свежих отказов по очкам нет; аккаунт %s, состояние %s"
                                       % (state.get("email") or "—", state.get("state")))})
                return result
            if proactive:
                # ⚠️ Отказа по очкам ещё нет — смена обоснована **остатком**.
                # Текущий аккаунт отпускаем (очки почти кончились ⇒ пара сгорает),
                # и идём за свежим.
                result["why"] = str(margin.get("why") or "остаток подходит к концу")
                self.release_current_account(state, "exhausted", result["why"])
            if hit:
                result["why"] = "%s (%s)" % (hit["why"], _fmt_ms(hit["at_ms"]))
                self.log("отказ по очкам: %s" % result["why"])
                # ⚠️ **Отказ по очкам ≠ «аккаунт исчерпан»** (заказ владельца
                # 11.12.2026): менять аккаунт только когда текущий действительно
                # исчерпан (остаток читаем через `credit/details`) или нерабочий.
                # Живой случай 11.12: сессия упала с 50110, а у аккаунта было
                # 4543 очка и модель отвечала ⇒ менять было нечего, только пул
                # жечь.
                #
                # ⚠️ **Живой случай 14.12.2026, 17:19–17:21**: модель отвечала и
                # остаток был 6849.92, а сессия продолжала падать с 50110 — то
                # есть **десктоп стоял**. Старый код видел «alive» (проба 200) и
                # оставлял аккаунт ⇒ подмены не было, работа стояла. Теперь
                # «alive» = есть **прогресс сессии** (завершённые ходы после
                # отказа), а «stuck» (упавшие ходы без единого завершённого) —
                # это обоснование для смены.
                if not force:
                    verdict, why_verdict = self.current_account_verdict(
                        since_ms=int(hit.get("at_ms") or 0))
                    if verdict in ("alive", "unknown"):
                        self.log("отказ по очкам не подтвердился (%s: %s) — аккаунт "
                                 "оставляю, пул не трогаю" % (verdict, why_verdict))
                        self.journal_main(
                            "аккаунт %s оставлен (смена не обоснована): %s"
                            % (state.get("email") or "—", why_verdict))
                        result.update({"ok": True, "action": "аккаунт оставлен",
                                       "why": why_verdict})
                        self._save_state(switched=False)
                        return result
                    # verdict == exhausted/broken/stuck ⇒ смена обоснована.
                    self.release_current_account(state, verdict, why_verdict)

            # 1) СВЕЖИЙ АККАУНТ — основной путь (пул Кармана не жалеем:
            #    старый аккаунт с потраченными очками уже не спасти).
            fresh_why = ""
            if not extend_first:
                # ⚠️ `force=True`: здесь аккаунт **нужен сейчас** (текущий мёртв
                # или кончились очки) ⇒ предохранитель не должен закрывать
                # КАРМАН (заказ владельца 18.12.2026, 13:00: «сделай так чтобы
                # был доступен всегда для получения аккаунтов»).
                ok, fresh_why, account = self.acquire(force=True)
                self.log("получение свежего аккаунта: %s" % fresh_why)
                if ok:
                    ok2, why2 = self.apply(account)
                    self.log("применение входа: %s" % why2)
                    if ok2:
                        alive, why3 = self.verify()
                        self.log("проверка входа вендором: %s" % why3)
                        if alive:
                            # ⚠️ Продление (claim) выключено решением владельца
                            #    (11.12.2026) ⇒ не зовём: вендор всё равно 500.
                            self.log("бонусные очки нового аккаунта: продление "
                                     "выключено (продлений через signin/claim "
                                     "не делаем никогда)")
                            self._save_state(switched=True)
                            # Реестр занятости: новый аккаунт — наш, прежний
                            # отпущен (см. `release_current_account`).
                            self.lease_take(account)
                            # ⚠️ **Пара из пула сгорает** (refresh-токен
                            # одноразовый): установленную пару надо пометить
                            # выданной сегодня, иначе пул отдаст её снова и
                            # отдаст мёртвую (живой случай 14.12.2026: карточка
                            # 081@ осталась с пустым `used_on` и после подмены
                            # её пара отвечала 401 «invalid access token»).
                            self.mark_pool_card_used(account)
                            # ⚠️ **Сигнал смены аккаунта в Bunny ОТКЛЮЧЁН**
                            # (заказ владельца 18.12.2026): «пусть этого не делает
                            # больше, я вручную продлеваю сессии». Нитки
                            # поднимает владелец сам ⇒ сообщение
                            # `[account-switch]` не отправляем.
                            #
                            # Заказ владельца 10.12.2026 (14:18), который просил
                            # слать сигнал сразу после смены, отменён этим.
                            # Модуль сигнала (`minigen_account_signal.py`) в
                            # репозитории остаётся: он нужен основной версии
                            # МиниГена; лайт-версия его не зовёт.
                            self.log("сигнал смены аккаунта не отправляю: владелец "
                                     "продлевает сессии вручную (заказ 18.12.2026)")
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
                        # ⚠️ **Откат.** Раньше тут была только строка в журнале:
                        # запись входа в профиле оставалась новой (негодной), и
                        # клиент рапортовал «не оставляю его», хотя оставлял
                        # (живой случай 14.12.2026, 17:19:28). Теперь
                        # возвращаем прежнюю запись — профиль остаётся в том
                        # состоянии, в котором был до подмены.
                        self.rollback_store()
                    else:
                        self.log("вход не поставился (%s)" % why2)
                        # ⚠️ Аккаунт из локального пула мы **пометили занятым**
                        #    при выборе, а поставить не смогли ⇒ снимаем занятость,
                        #    иначе счётчик занятых в пуле рос бы.
                        if account.get("local_pool"):
                            self.release_local_card(account.get("karman_id"),
                                                    "вход не поставился: %s" % why2,
                                                    self.current_remaining())
                elif extend_first:
                    pass

            # 2) ЗАПАСНОЙ ПУТЬ — свежий аккаунт не взяли ⇒ проверяем текущий.
            #    ⚠️ Продление (claim) выключено решением владельца от 11.12.2026
            #    ⇒ не зовём его: вендор на signin/claim отдаёт HTTP 500, очки
            #    не начисляются (156 вызовов — ни одного успеха).
            probe, why_probe = self.probe_current()
            self.log("живая проверка текущего аккаунта: %s (%s)" % (probe, why_probe))
            if probe == "ok":
                result.update({"ok": True,
                               "action": "текущий аккаунт жив",
                               "why": why_probe})
                self._save_state(switched=False)
                return result
            result.update({
                "ok": False, "action": "лечение не удалось",
                "why": ("свежий аккаунт: %s; проверка текущего: %s"
                        % (fresh_why or "не получили", why_probe)),
            })
            return result

    # ── сигнал смены аккаунта ───────────────────────────────────────────────

    def notify_account_switch(self, account: dict) -> dict:
        """Сообщить Bunny: аккаунт поменян, очки есть — оживляй упавшие нитки.

        ⚠️ **ОТКЛЮЧЕНО правилом владельца (18.12.2026)**: *«пусть лайтминиген
        не продолжает и не завершает сессии, только подменяет аккаунт,
        больше никаких действий, отключи ему всё остальное»*.

        Сигнал `[account-switch]` — это ровно **продолжение ниток**: по нему
        автопилот поднимает упавшие сессии. Значит лайт-версия его **не
        отправляет**: владелец продлевает сессии вручную.

        ⚠️ Метод **оставлен** (его знают и полная версия, и прежние вызовы),
        но теперь он **ничего не отправляет** — иначе правило можно было бы
        обойти одним вызовом из любого нового пути. Право «отправлять» есть
        только у полной версии МиниГена.

        ⚠️ Раньше смена аккаунта тоже шла через сюда (заказ 10.12.2026) — он
        отменён этим правилом.
        """
        if not policy_allows("bunny_signal"):
            why = policy_why("bunny_signal")
            self.log("сигнал смены аккаунта не отправляю: %s" % why)
            return {"ok": False, "sent": False, "why": why}
        mod = load_account_signal()
        if mod is None:
            self.log("сигнал смены аккаунта: общий модуль не найден — молчу")
            return {"ok": False, "sent": False, "why": "модуль сигнала не найден"}
        email = str((account or {}).get("email") or "")
        generation = 0
        switched_at_ms = 0
        try:
            facts = self.read_state()
            generation = int(facts.get("generation") or 0)
            switched_at_ms = int(facts.get("installed_at_ms") or 0)
        except Exception:  # noqa: BLE001 — факты не обязательны для сигнала
            pass
        if not switched_at_ms:
            try:
                switched_at_ms = int(self.account_installed_at_ms() or 0)
            except Exception:  # noqa: BLE001
                pass
        res = mod.notify_switch(scope="main", email=email,
                                generation=generation,
                                switched_at_ms=switched_at_ms)
        self.log("сигнал смены аккаунта: %s" % (res.get("why") or ""))
        self.journal_main("смена аккаунта — сигнал в сессию Bunny: %s"
                          % (res.get("why") or ""))
        return res

    # ── состояние лайт-версии ───────────────────────────────────────────────

    def load_state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_state(self, data: dict) -> None:
        """Записать состояние лайт-версии (как есть, без добавок)."""
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
        except OSError:
            pass

    # ── лок экземпляра: один процесс — один файл-лок ─────────────────────

    def instance_lock_path(self, name: str) -> Path:
        """Путь файла-лока экземпляра (служба / окно)."""
        return self.state_dir / ("minigen-lite-%s.lock" % name)

    def acquire_instance_lock(self, name: str) -> tuple[bool, str]:
        """Взять лок экземпляра. Возвращает `(взяли, пояснение)`.

        ⚠️ **Защита от второго экземпляра** (заказ владельца 08.12: «второй
        экземпляр не поднимается, если служба уже жива»). Развод по маркеру
        (`may_act`) не мешает **процессу** подняться — только запрещает ему
        трогать вход. Лок закрывает и процесс: второй экземпляр честно уходит.

        ⚠️ Мёртвый владелец (пал без отписки) ⇒ лок **забирается**: иначе после
        падения службы её нельзя было бы поднять снова.
        """
        path = self.instance_lock_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, json.dumps({"pid": os.getpid(),
                                             "at": time.time()}).encode("utf-8"))
                finally:
                    os.close(fd)
                return True, "лок взят"
            except FileExistsError:
                holder = 0
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    holder = int(data.get("pid") or 0)
                except (OSError, ValueError):
                    holder = 0
                if holder and holder != os.getpid() and _pid_alive(holder):
                    return False, ("экземпляр уже работает (pid %d) — второй не "
                                   "поднимаю" % holder)
                try:
                    path.unlink()
                except OSError:
                    pass
        return False, "лок занят"

    def release_instance_lock(self, name: str) -> None:
        """Отпустить лок экземпляра (при выходе)."""
        try:
            self.instance_lock_path(name).unlink(missing_ok=True)
        except OSError:
            pass

    def record_desktop_pid(self, pids: list[int]) -> None:
        """Запомнить pid главного десктопа (для состояния и отчёта)."""
        data = self.load_state()
        if not pids:
            data.pop("desktop_pid", None)
        else:
            data["desktop_pid"] = pids[0]
        data["desktop_seen_at_ms"] = int(time.time() * 1000)
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
        except OSError:
            pass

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

    # ── реестр занятости: кто какой аккаунт держит ───────────────────────────
    #
    # ⚠️ **Зачем он нужен** (живой случай 11.12.2026). У КАРМАНА аккаунт
    # помечается занятым **в момент выдачи** (`accounts_account.used_at`), и
    # снимается эта отметка только ночным сбросом: ручки «вернуть аккаунт» у
    # Кармана нет (сторож возврата снят 20.11, когда карусель заменила возврат
    # в оборот). Значит **одна выдача = аккаунт занят до ночи**, и единственный
    # способ не выжигать пул — **не брать аккаунты попусту**.
    #
    # Реестр отвечает на вопрос «кто и зачем держит аккаунт» на нашей стороне:
    # взяли — записали; исчерпан или сломан — освободили и записали правду.

    def leases_path(self) -> Path:
        """Файл реестра занятости (в папке состояния)."""
        return self.state_dir / LEASES_FILE

    def read_leases(self) -> dict:
        """Реестр занятости целиком (`{}` — файла нет или он битый)."""
        try:
            data = json.loads(self.leases_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def write_leases(self, data: dict) -> None:
        """Записать реестр занятости."""
        try:
            self.leases_path().parent.mkdir(parents=True, exist_ok=True)
            self.leases_path().write_text(
                json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass

    def lease_take(self, account: dict) -> None:
        """Отметить: аккаунт взят у Кармана и держится нами."""
        kid = account.get("karman_id")
        if kid is None:
            return
        leases = self.read_leases()
        leases[str(kid)] = {
            "email": account.get("email") or "",
            "taken_at_ms": int(time.time() * 1000),
            "status": "в работе",
            "remaining": None,
            "released_at_ms": None,
            "reason": "",
        }
        self.write_leases(leases)

    def release_current_account(self, state: dict, verdict: str, why: str) -> None:
        """Отпустить текущий аккаунт: мы уходим с него (исчерпан или нерабочий).

        Остаток очков читаем **до** ухода (`credit/details`) — это и есть факт
        «сколько аккаунт стоил», который нужен учёту очков в Кармане.

        Для **локального пула** снимаем и занятость в карточке (пул её видит и
        не отдаст аккаунт второй раз) ⇒ счётчик занятых не растёт.

        ⚠️ **Ключ — `local_account_id` ПЕРВЫМ** (15.12.2026): `karman_account_id`
        в `profile.json` остался от эпохи КАРМАНА (число `18`), и при освобождении
        он побеждал ⇒ отпускалась **не та** карточка (в реестре оставалась
        запись «43@», а стоял «099@»), и занятость настоящей карточки не
        снималась до истечения её `busy_until`.
        """
        kid = state.get("local_account_id") or state.get("karman_id")
        if kid is None:
            return
        remaining = self.current_remaining()
        self.lease_release({"karman_id": kid, "email": state.get("email") or ""},
                           "%s: %s" % (verdict, why), remaining)
        self.release_local_card(kid, verdict, remaining)

    def release_local_card(self, account_id, verdict: str,
                           remaining: float | None = None) -> bool:
        """Отпустить аккаунт **локального пула**: снять занятость и отметить
        использованным сегодня.

        ⚠️ Правило владельца (14.12.2026): при ответе вендора «аккаунт
        пустой»/нехватка/разрыв сессии — освободить карточку, **отметить её
        использованной сегодня** (`used_on`/`last_used_at` в карточке +
        `pool/used-YYYY-MM-DD.json`), взять следующий из пула. Сегодняшний
        аккаунт повторно сегодня не выдаём; на следующий день он снова
        доступен.

        ⚠️ **Остаток очков не решает** — счётчик может показывать ноль у
        рабочего аккаунта ⇒ статус по нему не меняем.
        """
        try:
            import minigen_lite_pool as pool
        except Exception:  # noqa: BLE001 — модуля нет ⇒ нечего отпускать
            return False
        if not pool.pool_exists():
            return False
        for card in pool.read_cards():
            if pool.card_id(card) != str(account_id):
                continue
            pool.mark_used(card, reason=verdict)
            ok = pool.release_busy(card, reason=verdict, remaining=remaining)
            if ok:
                self.log("локальный пул: аккаунт %s освобождён и отмечен "
                         "использованным сегодня (%s)" % (account_id, verdict))
            return ok
        return False

    def mark_pool_card_used(self, account: dict) -> bool:
        """Пометить карточку локального пула **выданной сегодня**.

        ⚠️ **Зачем** (живой случай 14.12.2026, 17:19): пара из пула, установленная
        в профиль, **сгорает** — refresh-токен у вендора одноразовый, и после
        первого обновления access-токена пара отвечает 401 «invalid access token».
        Раньше карточка после подмены оставалась лишь «занятой» (`used_on` пуст),
        то есть пул мог выдать её снова — и отдал бы заведомо мёртвую пару
        (факт: карточки 081@ и 54@ сегодня отвечают 401). Теперь установленная
        пара помечается выданной сегодня (правило владельца: сегодняшний аккаунт
        повторно сегодня не выдаём).
        """
        if not account or not account.get("local_pool"):
            return False
        ident = str(account.get("karman_id") or "")
        if not ident:
            return False
        try:
            import minigen_lite_pool as pool
        except Exception:  # noqa: BLE001 — модуля нет ⇒ нечего помечать
            return False
        if not pool.pool_exists():
            return False
        for card in pool.read_cards():
            if pool.card_id(card) != ident:
                continue
            ok = pool.mark_used(card, reason="установлен в профиль десктопа")
            if ok:
                self.log("локальный пул: аккаунт %s помечен выданным сегодня "
                         "(пара сгорает: refresh-токен одноразовый)" % ident)
            return ok
        return False

    def rollback_store(self) -> tuple[bool, str]:
        """**Откатить запись входа**: вернуть прежнюю (снимок до подмены).

        ⚠️ Раньше клиент писал «не оставляю его», но запись в профиле оставалась
        новой ⇒ профиль оставался с негодным входом (живой случай
        14.12.2026, 17:19:28). Теперь отказ ⇒ откат.
        """
        previous = self._rollback_record
        self._rollback_record = None
        if previous is None:
            return False, "откатывать нечего (прежней записи не было)"
        try:
            sw = self.switch
            sw.write_store(self.profile_dir, {
                "schemaVersion": 1,
                "records": {sw.store_key(self.profile_dir): previous},
            })
            sw.write_app_state(self.profile_dir, int(previous.get("generation") or 0),
                               int(previous.get("expiresAtMs") or 0))
        except Exception as exc:  # noqa: BLE001
            return False, "откат не удался: %s: %s" % (type(exc).__name__, exc)
        self.log("запись входа откачена к прежней (generation %s)"
                 % previous.get("generation"))
        return True, "прежняя запись входа восстановлена"

    def lease_release(self, account: dict, reason: str,
                      remaining: float | None = None) -> None:
        """Освободить аккаунт: снять с себя «держу» и записать правду.

        ⚠️ У Кармана ручки возврата нет ⇒ «освобождение» на нашей стороне
        означает: перестать считать аккаунт своим, записать в реестр и в общий
        журнал — кто, когда и почему отпустил аккаунт и сколько на нём очков
        осталось (остаток читается через `credit/details`). Правду об этом
        читает нитка «Учёт очков MiniMax: перепись и план» — это её зона.

        Главное, что зависит от нас: **не занимать аккаунты попусту**. Занятость
        в базе Кармана растёт от числа **выданных** аккаунтов, а не от числа
        использованных.
        """
        kid = account.get("karman_id")
        email = account.get("email") or ""
        if kid is None:
            return
        leases = self.read_leases()
        row = leases.get(str(kid)) if isinstance(leases.get(str(kid)), dict) else {}
        row.update({
            "email": email or row.get("email") or "",
            "status": "отпущен",
            "released_at_ms": int(time.time() * 1000),
            "reason": reason,
            "remaining": remaining,
        })
        row.setdefault("taken_at_ms", None)
        leases[str(kid)] = row
        self.write_leases(leases)
        self.log("аккаунт %s (id=%s) освобождён: %s; остаток очков %s"
                 % (email or "—", kid, reason, _fmt_amount(remaining)))
        self.journal_main("аккаунт освобождён (id=%s, %s): %s; остаток очков %s"
                           % (kid, email or "—", reason, _fmt_amount(remaining)))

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

    def clear_owner(self, reason: str = "off") -> dict:
        """Отпустить маркер ротации — **не мёртвому владельцу**.

        ⚠️ Живой случай 07.12.2026, 17:31:52: окно лайт-версии закрыли, и оно
        отдало маркер «полной версии» (`owner=full`, pid=0) — а демона полной
        версии на машине нет ⇒ ротацией не владел **никто**: главный десктоп
        остался без присмотра, и при списании очков никто не подменил бы
        аккаунт. Поэтому маркер отпускаем по-разному:

        * `reason="closed"` — окно закрыли (это **не** решение владельца): если
          полной версии нет, маркер остаётся **лайтом без живого pid** ⇒ по
          общему контракту («мёртвый владелец ⇒ маркер считается пустым»)
          ротацию заберёт служба лайт-версии, если она жива;
        * `reason="off"` — владелец нажал «Выключить обслуживание»: маркер
          отдаётся полной версии (с её живым pid, если она жива), иначе пишем
          правду — «ротацией не владеет никто».

        Возвращает, что именно записали: `{"owner", "pid", "note"}`.
        """
        full_pid = self._full_owner_pid()
        if full_pid:
            owner, pid = "full", full_pid
            note = "обслуживание вернули полной версии (pid %d)" % full_pid
        elif str(reason) == "closed":
            owner, pid = "lite", 0
            note = ("окно лайт-версии закрыто; полная версия не запущена — "
                    "ротацию заберёт служба лайт-версии")
        else:
            owner, pid = "full", 0
            note = ("обслуживание лайт-версии выключено; полная версия не "
                    "запущена — ротацией не владеет никто")
        data = {
            "owner": owner,
            "pid": int(pid),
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
        return {"owner": owner, "pid": int(pid), "note": note}

    def _full_owner_pid(self) -> int:
        """pid **живого** демона авто-лечения полной версии (0 — его нет).

        ⚠️ Нужен, чтобы отдавать маркер только живым владельцам: маркер с
        мёртвым владельцем («full», pid=0) — это ровно тот случай, из-за
        которого 07.12.2026 ротацией не владел никто.
        """
        for pid in self._autheal_pids():
            if _pid_alive(pid):
                return int(pid)
        return 0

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

    def _autheal_pids(self) -> list[int]:
        """pid живых демонов авто-лечения полной версии.

        ⚠️ Нужны, чтобы отдавать маркер **живому** владельцу: по одному пути
        к скрипту («minimax-autheal.py») живого процесса не отличить.
        """
        ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
              "Where-Object { $_.CommandLine -match 'minimax-autheal' } | "
              "ForEach-Object { $_.ProcessId }")
        return self._pids_by_command(ps)

    def lite_daemon_pids(self) -> list[int]:
        """pid живых служб лайт-версии (`minigen_lite_daemon.py`).

        ⚠️ Сторож окна пользуется этим: если служба жива, а в маркере pid
        умершего процесса, значит служба вот-вот заберёт маркер сама ⇒
        второй экземпляр поднимать нельзя (две копии сожгли бы два аккаунта
        из пула).
        """
        ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
              "Where-Object { $_.CommandLine -match 'minigen_lite_daemon' } | "
              "ForEach-Object { $_.ProcessId }")
        return self._pids_by_command(ps)

    def lite_gui_pids(self) -> list[int]:
        """pid живых **окон** лайт-версии (`minigen_lite_gui`).

        ⚠️ Нужно автозапуску: если окно уже открыто, второй экземпляр не
        поднимаем (иначе у владельца будет два окна, а развод по маркеру
        заставит одно из них уступать второму).
        """
        ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
              "Where-Object { $_.CommandLine -match 'minigen_lite_gui' } | "
              "ForEach-Object { $_.ProcessId }")
        return self._pids_by_command(ps)

    # ── главный десктоп MiniMax Code ───────────────────────────────────────

    def desktop_pids(self) -> list[int]:
        """pid живых процессов **главного** десктопа MiniMax Code.

        ⚠️ Главный десктоп отличается от «областей» тем, что запускается **без**
        `--user-data-dir` в `.minimax-areas` (области запускаются с ним). Поэтому
        отсекаем области — иначе «подъём десктопа» поднял бы чужую область.

        Дети десктопа (renderer/gpu/crashpad) — тоже его процессы; для решения
        «жив ли десктоп» они не мешают.
        """
        ps = ("Get-CimInstance Win32_Process -Filter \"Name='MiniMax Code.exe'\" | "
              "Where-Object { $_.CommandLine -and $_.CommandLine -notmatch 'minimax-areas' } | "
              "ForEach-Object { $_.ProcessId }")
        return self._pids_by_command(ps)

    def desktop_running(self) -> bool:
        """Жив ли главный десктоп MiniMax Code."""
        return bool(self.desktop_pids())

    def desktop_unclean_exit(self) -> bool:
        """Был ли прошлый выход десктопа **нештатным** (упал или его убили)?

        ⚠️ Приложение пишет метку сессии при старте и **удаляет** её, когда
        начинается штатный выход (см. `CrashEvidence.recordQuitStarted` в
        `app.asar`). Значит:

        * метка **есть**, процесса нет ⇒ прошлый раз десктоп **упал или его
          убили** ⇒ его можно поднять;
        * метки **нет**, процесса нет ⇒ владелец закрыл десктоп **сам** ⇒
          поднимать его нельзя (не воскрешаем закрытое окно).

        ⚠️ На живом случае 08.12.2026 метка лежала при живом десктопе (00:35:52
        — момент старта приложения) ⇒ наличие метки при **живом** процессе
        ничего не значит; важна она только вместе с фактом «процесса нет».
        """
        try:
            return DESKTOP_SESSION_MARKER.is_file()
        except OSError:
            return False

    def desktop_state(self) -> dict:
        """Сводка по десктопу: жив ли, закрыт ли штатно."""
        pids = self.desktop_pids()
        marker = self.desktop_unclean_exit()
        alive = bool(pids)
        return {
            "alive": alive,
            "pids": pids,
            "marker": marker,
            "exe": str(DESKTOP_EXE),
            "closed_cleanly": (not alive) and (not marker),
        }

    def desktop_ready(self) -> bool:
        """Готов ли десктоп к работе (процесс жив и профиль аутентифицирован).

        ⚠️ «Процесс появился» ≠ «десктоп готов»: приложение поднимает рантайм
        десятки секунд (живой случай 08.12: `sqlite-ready` — 28 с). Готовность
        читаем из `auth-state.json` — это локальный файл, без запроса к вендору.
        """
        if not self.desktop_running():
            return False
        try:
            app = self.switch.read_app_state(self.profile_dir)
        except Exception:  # noqa: BLE001 — не готов ⇒ подождём
            return False
        return str(app.get("status") or "") == "authenticated"

    def start_desktop(self) -> tuple[bool, str]:
        """Запустить главный десктоп MiniMax Code — **штатным способом**.

        Возвращает `(запущен, пояснение)`.

        ⚠️ Запускаем ровно то, что запускает владелец (ярлык «MiniMax Code»):
        сам `.exe` **без аргументов**, рабочий каталог — каталог программы. Никаких
        `--user-data-dir`: это подняло бы область вместо главного десктопа.

        ⚠️ Ждём **готовности**: приложение поднимает рантайм десятки секунд
        (живой случай 08.12: `sqlite-ready` — 28 с), поэтому «процесс появился»
        ещё не значит «десктоп готов».

        ⚠️ **Правило владельца (18.12.2026)**: подъём десктопа отключён ⇒
        гейт стоит здесь, у самого запуска процесса: иначе вызов
        `start_desktop()` в обход `ensure_desktop()` обошёл бы правило.
        """
        if not policy_allows("raise_desktop"):
            return False, policy_why("raise_desktop")
        if self.desktop_running():
            return True, "десктоп уже работает"
        if not DESKTOP_EXE.is_file():
            return False, "не найден %s" % DESKTOP_EXE
        try:
            subprocess.Popen(
                [str(DESKTOP_EXE)],
                cwd=str(DESKTOP_EXE.parent),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=(getattr(subprocess, "DETACHED_PROCESS", 0)
                               | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)),
            )
        except Exception as exc:  # noqa: BLE001 — не удалось, работаем дальше
            return False, "запуск десктопа не удался: %s: %s" % (type(exc).__name__, exc)
        deadline = time.time() + DESKTOP_READY_TIMEOUT_SEC
        while time.time() < deadline:
            if self.desktop_ready():
                return True, "десктоп запущен и готов"
            time.sleep(2)
        if self.desktop_running():
            return True, "десктоп запущен (готовность не подтвердилась)"
        return False, "десктоп не поднялся за %d с" % DESKTOP_READY_TIMEOUT_SEC

    def ensure_desktop(self, force: bool = False) -> tuple[bool, str]:
        """Поднять десктоп, если он не запущен — **один раз и не в цикле**.

        Возвращает `(поднят/нечего делать, пояснение)`.

        ⚠️ **Правило «не воскрешать закрытое окно»** (заказ владельца 08.12):
        десктоп поднимается, только если прошлый раз он был убит или упал
        (метка сессии на месте). Если владелец закрыл его сам (метки нет) — не
        поднимаем.

        ⚠️ **Один раз**: после подъёма пишем метку времени в состояние и не
        пробуем снова, пока не пройдёт `DESKTOP_RAISE_COOLDOWN_SEC` — иначе
        выходит цикл «упал → подняли → упал → подняли».

        `force=True` — поднять безусловно (так поднимает владелец вручную).

        ⚠️ **Правило владельца (18.12.2026)**: лайт-версия **только подменяет
        аккаунт** ⇒ подъём десктопа отключён. Гейт стоит **здесь**, в ядре, а
        не в вызывающих модулях: иначе правило обходилось бы любым новым
        вызовом (`--autostart`, окно, служба).
        """
        if not policy_allows("raise_desktop"):
            return False, policy_why("raise_desktop")
        state = self.load_state()
        last = int(state.get("desktop_raised_ms") or 0)
        now_ms = int(time.time() * 1000)
        if self.desktop_running():
            return False, "десктоп уже работает"
        if last and (now_ms - last) < DESKTOP_RAISE_COOLDOWN_SEC * 1000:
            return False, ("десктоп не поднимаю: прошлый подъём был %s назад "
                           "(пауза %d с)" % (_fmt_ms(last), DESKTOP_RAISE_COOLDOWN_SEC))
        if not force and not self.desktop_unclean_exit():
            return False, ("десктоп закрыт штатно (владелец закрыл сам) — "
                           "не поднимаю")
        ok, why = self.start_desktop()
        if ok:
            data = self.load_state()
            data["desktop_raised_ms"] = now_ms
            try:
                self.state_path.parent.mkdir(parents=True, exist_ok=True)
                self.state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
            except OSError:
                pass
        return ok, why

    def _pids_by_command(self, ps: str) -> list[int]:
        """pid живых python-процессов по запросу PowerShell."""
        try:
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, text=True, timeout=25,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except Exception:  # noqa: BLE001
            return []
        pids: list[int] = []
        for line in (out.stdout or "").splitlines():
            line = line.strip()
            if not line.isdigit():
                continue
            pid = int(line)
            if _pid_alive(pid):
                pids.append(pid)
        return pids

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
        # ⚠️ Запасной путь — «как на машине», но **не зашит**: каталог `bin`
        # берётся из переменной `MINIGEN_BIN` (как в мосте программы), а по
        # умолчанию — `%USERPROFILE%\bin`. В публичном репозитории машинные
        # пути не хранятся (D-038).
        paths.append(BIN_DIR / "minimax-autheal.py")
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
            # ⚠️ **Формулировка — для владельца** (заказ 10.12.2026, голосовое):
            # «А где, какой второй экземпляр?» Прежняя надпись читалась как
            # «лайт-версию встроили в основной МиниГен». Теперь прямо: это
            # **окно** лайт-версии, а ротацией главного десктопа владеет
            # **служба** лайт-версии (другой её экземпляр) — лайт-версия
            # остаётся отдельной программой и в основной МиниГен не встроена.
            return False, ("обслуживание главного десктопа ведёт служба лайт-версии "
                           "(pid %s) — это окно лайт-версии, второй её экземпляр: "
                           "вход не трогает" % owner_pid)
        if self.full_version_running():
            if not self.full_version_honours_marker():
                return False, ("демон авто-лечения полной версии работает и НЕ знает про "
                               "маркер (правка не раскатана) — лайт уступает, чтобы не сжечь "
                               "два аккаунта из пула; раскатай правку или останови полную версию")
            if who != "lite":
                return False, ("работает демон авто-лечения полной версии — лайт уступает; "
                               "чтобы включить лайт, выключи полную (или переключи режим)")
        return True, "можно"

    def service_facts(self) -> dict:
        """Текущие факты об обслуживании — из них окно считает индикатор.

        ⚠️ Индикатор должен показывать **правду**, а не «последнюю ошибку»:
        поэтому здесь только чтение состояния (ничего не меняем) и сбор фактов:
        вход жив ли, аутентифицировано ли приложение, обслуживается ли ротация.

        ⚠️ `read_state()` ходит к вендору (панель аккаунта) ⇒ звать его часто
        нельзя; окно пересчитывает факты по такту (раз в несколько секунд),
        а не на каждом перерисовывании.
        """
        try:
            st = self.read_state()
        except Exception as exc:  # noqa: BLE001 — читаем, а не чиним
            return {"error": "%s: %s" % (type(exc).__name__, exc)}
        may, why = self.may_act()
        owner = self.read_owner()
        owner_pid = int(owner.get("pid") or 0)
        return {
            "profile": str(self.profile_dir),
            "email": st.get("email") or "",
            "login_state": st.get("state") or "",
            "state_why": st.get("state_why") or "",
            "app_status": st.get("app_status") or "",
            "generation": st.get("generation"),
            "points_today": st.get("points_today"),
            "claimed_today": st.get("claimed_today"),
            "next_points": st.get("next_points"),
            "day_no": st.get("day_no"),
            "may_act": may,
            "why": why,
            "owner": str(owner.get("owner") or ""),
            "owner_pid": owner_pid,
            #: Жив ли владелец маркера. ⚠️ Мёртвый владелец ⇒ маркер считается
            #: пустым (общий контракт с полной версией) ⇒ ротацию забирает тот,
            #: кто реально работает.
            "owner_alive": bool(owner_pid and _pid_alive(owner_pid)),
            "owner_note": str(owner.get("note") or ""),
        }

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
