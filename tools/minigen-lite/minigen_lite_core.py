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

#: Прокси, которые пробуем, если «напрямую» не вышло.
#:
#: ⚠️ **Вендор на машине владельца напрямую недостижим** (TLS handshake
#: timeout): нужен прокси. Пути берём из `minigen_lite_net.DEFAULT_PATHS` —
#: там они уже перечислены и правятся в одном месте.
#:
#: ⚠️ **Порядок — сначала постоянный путь** (`permanent: True`, наш тоннель),
#: и только потом VPN-путь. Заказ владельца 10.12.2026: «MiniMax должен
#: работать через свой прокси и НЕ зависеть от VPN» ⇒ проверка через
#: 10808/10809 — это проверка чужого пути, и ставить её первым нельзя.
#:
#: ⚠️ Порт прокси **не зашит** в этот модуль (D-038): машина и её пути —
#: местное знание, а не код программы.
def _fallback_proxies() -> list[str]:
    """Список прокси-путей, которые пробуем после неудачи «напрямую»."""
    out: list[str] = []
    permanent: list[str] = []
    other: list[str] = []
    try:
        import minigen_lite_net as net
        for path in net.DEFAULT_PATHS:
            proxy = str((path or {}).get("proxy") or "").strip()
            if not proxy or proxy in out or proxy in permanent or proxy in other:
                continue
            if (path or {}).get("permanent"):
                permanent.append(proxy)
            else:
                other.append(proxy)
    except Exception:  # noqa: BLE001 — сторож сети мог не загрузиться
        pass
    # Постоянный путь (наш тоннель) — первым; VPN-путь — последним.
    out.extend(permanent)
    # Прокси из окружения — обычно его ставит сам сторож на текущий путь.
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy"):
        proxy = str(os.environ.get(name) or "").strip()
        if proxy and proxy not in out:
            out.append(proxy)
    out.extend(other)
    # Без повторов: один и тот же порт может стоять и в путях, и в окружении.
    seen: set[str] = set()
    unique: list[str] = []
    for proxy in out:
        if proxy not in seen:
            seen.add(proxy)
            unique.append(proxy)
    return unique


def _open_with_fallback(req, timeout: int) -> tuple[Any, str]:
    """Открыть соединение: сначала напрямую, потом по прокси-пути.

    Возвращает `(ответ, чем соединились)`. Бросает последнюю ошибку, если
    не сработал ни один путь.

    ⚠️ **Зачем запасной путь** (живой случай 10.12.2026, 10:20): панель вендора
    отвечала «токен не отвечает» при **живом** токене — просто потому, что
    «напрямую» до вендора на этой машине не доходит (TLS handshake timeout).
    Окно показывало красную кнопку, а токен был в порядке.

    ⚠️ **У «напрямую» — свой короткий таймаут** (замер 10.12 после 16:00:
    DIRECT вис 12 с и падал, а наш тоннель отвечал за 0.5 с). Если ждать
    прямой путь полным `timeout`, то запасной путь не успевает ⇒ панель
    «слепнет» на всё время ожидания. Поэтому: DIRECT — быстрый
    (DIRECT_TIMEOUT), прокси-пути — полный бюджет.
    """
    problems: list[str] = []
    ctx = ssl.create_default_context()
    # 1) напрямую (как раньше) — на машинах без прокси это единственный путь.
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=ctx))
        return opener.open(req, timeout=min(timeout, DIRECT_TIMEOUT)), "напрямую"
    except urllib.error.HTTPError:
        raise          # ответ сервера (401/403/429) — это не «нет связи»
    except Exception as exc:  # noqa: BLE001 — пробуем другой путь
        problems.append("напрямую: %s: %s" % (type(exc).__name__, str(exc)[:100]))
    # 2) прокси-пути: сначала наш тоннель (не зависит от VPN), потом VPN-путь.
    for proxy in _fallback_proxies():
        try:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
                urllib.request.HTTPSHandler(context=ctx))
            return opener.open(req, timeout=timeout), "через прокси %s" % proxy
        except urllib.error.HTTPError:
            raise          # вендор ответил — дальше идти незачем
        except Exception as exc:  # noqa: BLE001 — пробуем следующий путь
            problems.append("прокси %s: %s: %s"
                            % (proxy, type(exc).__name__, str(exc)[:100]))
    raise urllib.error.URLError("; ".join(problems) or "нет доступных путей")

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
    """Настоящий остаток очков аккаунта (`credit/details`).

    ⚠️ Панель `signin/status` показывает **номинал** дневного гранта (400 или
    1000), а не остаток ⇒ по ней нельзя судить о продлении (именно на номинале
    была построена неверная проверка «продлён»). Остаток — сумма
    `remaining_amount` по грантам; очки **накапливаются** (грант живёт ~30 суток).
    """
    if not token:
        return None
    url = "https://agent.minimax.io/minimax-cloud/api/v1/credit/details"
    req = sw.urllib.request.Request(
        url, headers={"Accept": "application/json", "Authorization": "Bearer " + token},
        method="GET")
    try:
        with sw._open_direct_then_proxy(req, timeout=20) as resp:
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
        return STATE_REJECTED, ("вендор ответил, но вход не подтвердил (код %s)" % code), {}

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

        # ── КАРМАН — единственный источник аккаунтов ───────────────────────
        # ⚠️ **Решение владельца (17.12.2026):** аккаунты lite берутся **из
        # КАРМАНА** — это единый пул MiniMax. Локальный пул на машине — **не**
        # источник для lite: он сам наполняет Карман (подача карточек через
        # `POST /api/minimax/accounts/intake`, скрипт `minimax_karman_feed.py`),
        # а забирает из Кармана — lite. Правило «локальный пул — первый
        # источник» (было в живой копии lite с 14.12.2026, пока сайт Кармана
        # был недоступен) отменено.
        #
        # ⚠️ Если Карман недоступен (сеть) — честно говорим об этом; в локальный
        # пул **не ходим**: источник один.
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
        200» и не «у клетки есть очки», а «очки **реально** прибавились»:
        сравниваем настоящий остаток (`credit/details`) ДО и ПОСЛЕ.

        ⚠️ Живой случай 08.12.2026: проверка «продлён» опиралась на **номинал**
        клетки (`points` = 400/1000 — это дневной грант, а не остаток) ⇒
        аккаунт с нулевым остатком считался продлённым, а настоящее продление
        (смена аккаунта) в общий журнал не попадало вовсе.

        ⚠️ Лайт-версия не тянет тяжёлый модуль лечащего основной версии:
        запросы сделаны теми же средствами, что и там (панель и леджер вендора).
        """
        try:
            sw = self.switch
            rec = (sw.read_store(self.profile_dir).get("records") or {}).get(
                sw.store_key(self.profile_dir)) or {}
            token = rec.get("accessToken") or ""
            if not token:
                return False, "claim=?, в сторе профиля нет access-токена"
            # Настоящий остаток ДО: по нему и судим, добавились очки или нет.
            rem_before = _vendor_remaining(sw, token)
            url = "%s/claim?timezone_id=%s" % (sw.PANEL_BASE, sw.SIGNIN_TZ)
            req = sw.urllib.request.Request(
                url, headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
                method="POST", data=b"")
            try:
                with sw._open_direct_then_proxy(req, timeout=20) as resp:
                    raw = resp.read().decode("utf-8", "replace")
            except Exception as exc:  # noqa: BLE001
                return False, "claim=?, claim не прошёл: %s" % exc
            try:
                body = json.loads(raw) if raw.strip() else {}
            except ValueError:
                body = {}
            code = _claim_code(body)
            status, payload = sw.panel(token)
            cell = sw.today_cell(payload) if payload else {}
            claimed_after = bool(sw.claimed(cell))
            rem_after = _vendor_remaining(sw, token)
            known = rem_before is not None and rem_after is not None
            added = bool(known and rem_after > rem_before)
            # Продление = очки реально прибавились. Остаток неизвестен ⇒ верим
            # вендору: claim_result 1 = «забрали сегодня» (очки начислены),
            # 2 = «уже получено сегодня» (очки НЕ начислены).
            ok = added if known else (code == CLAIM_CLAIMED)
            detail = ("claim=%s%s, клетка %s (status %s, очки %s), остаток %s→%s" % (
                _claim_text(code), _claim_note(code), cell.get("day_no"),
                cell.get("status"), cell.get("points"),
                _fmt_amount(rem_before), _fmt_amount(rem_after)))
            if not added and code == CLAIM_ALREADY:
                detail += " — дневной бонус уже был забран, очки не добавились"
            if not added and code == CLAIM_CLAIMED and not known:
                detail += " — остаток узнать не удалось, верим коду ответа"
            return ok, detail
        except Exception as exc:  # noqa: BLE001
            return False, "claim=?, продление не прошло: %s: %s" % (type(exc).__name__, exc)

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
                # ⚠️ «Лечить нечего» — это **успешный** проход, а не сбой: отказа
                #    по очкам нет, аккаунт жив. Раньше здесь стояло `ok=False`, и
                #    окно (GUI) считало это ошибкой — индикатор горел «ошибка»
                #    часами, пока всё было живо (живой случай 07.12.2026).
                result.update({"ok": True, "action": "лечить нечего",
                               "why": ("свежих отказов по очкам нет; аккаунт %s, состояние %s"
                                       % (state.get("email") or "—", state.get("state")))})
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
                                self.journal_main("продление аккаунта (claim) — %s ⇒ %s" % (
                                    why4, "продлён" if _ok else "не продлён"))
                            except Exception:  # noqa: BLE001
                                pass
                            self._save_state(switched=True)
                            # ⚠️ **Сигнал смены аккаунта** (заказ владельца
                            # 10.12.2026, 14:18): очки есть — нитки, упавшие по
                            # 50110 или по «managed OAuth bearer is not synced»,
                            # надо поднимать **сразу**, а не на ближайшем
                            # проходе автопилота (раз в 30 минут).
                            #
                            # ⚠️ Смена аккаунта **уже состоялась** ⇒ сбой
                            # отправки не должен её ломать: ошибка гасится
                            # внутри, в журнал пишется причина.
                            try:
                                self.notify_account_switch(account)
                            except Exception as exc:  # noqa: BLE001
                                self.log("сигнал смены аккаунта не отправлен "
                                         "(%s: %s) — смена выполнена" % (
                                             type(exc).__name__, exc))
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
            self.journal_main("продление аккаунта (claim) — %s ⇒ %s" % (
                why, "продлён" if ok else "не продлён"))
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

    # ── сигнал смены аккаунта ───────────────────────────────────────────────

    def notify_account_switch(self, account: dict) -> dict:
        """Сообщить Bunny: аккаунт поменян, очки есть — оживляй упавшие нитки.

        ⚠️ **Заказ владельца (10.12.2026, 14:18)**: после успешной смены
        аккаунта сигнал должен уходить **сразу**, а не на ближайшем проходе
        автопилота (раз в 30 минут) — иначе работа простаивает, а пул очков
        расходуется неравномерно.

        Нитка может упасть после смены профиля по **двум** разным причинам:
        50110 «insufficient balance (1008)» (кончились очки) и
        «LocalModelResolver: managed OAuth bearer is not synced for provider
        "minimax"» (несинхронизированный OAuth-токен после смены профиля —
        баланс тут ни при чём). Подъём по маркеру `[account-switch]` должен
        поднимать нитки, упавшие по **обеим** причинам.

        ⚠️ **Смена аккаунта уже состоялась** ⇒ сбой отправки не должен её
        ломать: всё исключение гасится здесь, в журнал пишется причина.

        ⚠️ **Ровно одно сообщение на одну смену**: отметка «уже уведомил»
        ведётся общим модулем (`minigen_account_signal.py`) в общем файле
        состояния ⇒ повтор той же смены второго сообщения не создаёт.
        """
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
        """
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
        """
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
