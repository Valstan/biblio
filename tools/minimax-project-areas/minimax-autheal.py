"""МиниГен: авто-лечение областей MiniMax Code (решение владельца 16.11.2026).

⚠️ ПРОМТ КАРМАНА #174 (26.11): этот демон — **автомат аккаунтов**. Он меняет
аккаунт (перелогин, свежие очки) и **в сессии не пишет ни одного сообщения**:
не оживляет, не сбрасывает, не ротирует, не архивирует и не открывает новые
сессии. Жизнью сессии занимается отдельный автомат — сторож сессий
(`minimax-sessionwatch.py`): он один продлевает, завершает, архивирует и
поднимает новые сессии с продолжением нитки.

Что делает. Раз в интервал смотрит за областями из `mcode-project-areas.json`
с флагом `autoheal` (и без флага `paused`). Если область **застряла на отказе
по очкам** — то есть аккаунт кончился, — берёт у Кармана следующий аккаунт,
сажает его в область и активирует бонусные очки. Дальше работу в сессии
продолжает **сторож сессий**: он видит, что аккаунт обновлён (состояние лечащего
— `core.AUTHEAL_STATE`), и отдаёт сессии «Продолжай» — ровно один раз на смену
аккаунта.

Детектор (2026-11-17, переписан после трёх остановок подряд). Ключевая правка:
статус хода `failed` **сам по себе ни о чём не говорит** — рантайм помечает
так и отказ провайдера, и прерванный ход (владелец написал «продолжай» в
разгар работы), и compaction. Поэтому признак отказа по очкам — **только
вендорский код**, а не текст:

- **T1 (точный).** В строке сессии рантайма: `error_code = 50110`
  (`error_message = "insufficient balance (1008)"`). Плюс два якоря:
  отказ случился **после установки текущего аккаунта** и **область после него
  не двигалась** (нет ни одного успешного хода). Иначе отказ считается
  устаревшим (аккаунт уже сменили, работа возобновилась).
- **T2 (эвристика + живая проверка).** Ход упал, не дав ни одного ответа
  агента (провайдер отказал сразу), область после него застряла. Такие
  случаи лечатся **только после живой проверки**: в область отправляется
  короткий служебный ход-проба («ping», своя сессия); если провайдер отвечает
  отказом по очкам — лечим, если ход проходит — не лечим (пул Кармана не жжём).

Границы (решение владельца от 16.11, отмена D-222 / G636; уточнение промта #174):
- лечим **только отказ по очкам**, а не «приложение считает себя вышедшим»;
- **в сессии не пишем**: ни «Продолжай», ни команд закрытия, ни новых сессий;
  единственное исключение — собственная служебная **проба аккаунта** («ping»),
  это диагностика аккаунта, а не работа (сторож сессий такие пробы не трогает);
- **кулдаун**: не чаще одного лечения на область за интервал — иначе общий
  пул Кармана выжигается;
- если у Кармана **нет свободного аккаунта** — пишем в журнал и ждём;
- **основной десктоп (без `--user-data-dir`) не трогаем никогда**;
- область, помеченная `paused`, не трогаем (владелец снял её с присмотра);
- перезапуск десктопа делается **только** когда вход потерян (десктоп без
  входа ⇒ новый токен ему некуда положить). Это действие с АККАУНТОМ; живой
  ход ради этого не срываем.

Механика входа — **единственная реализация** `minimax-switch.py` (здесь она
подключается как модуль, а не дублируется). Адрес проекта для Кармана берётся
из поля `karman` конфига — статистика расхода идёт по проектам.

Запуск:  python C:\\Users\\valstan\\bin\\minimax-autheal.py --status  # что видно по областям
         python C:\\Users\\valstan\\bin\\minimax-autheal.py --dry-run --once
         python C:\\Users\\valstan\\bin\\minimax-autheal.py --once     # один проход
         python C:\\Users\\valstan\\bin\\minimax-autheal.py            # демон (по умолчанию)
"""

import argparse
import contextlib
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

# Время программы — везде Москва, Россия (UTC+3) (заказ владельца 24.11).
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
import minigen_time as mtime  # noqa: E402

BIN = Path(r"C:\Users\valstan\bin")
CONFIG = BIN / "mcode-project-areas.json"
AREAS_ROOT = Path(os.environ.get("MINIMAX_AREAS_ROOT", r"C:\Users\valstan\.minimax-areas"))
SWITCH = BIN / "minimax-switch.py"
MCODE = Path(os.environ.get("APPDATA", "")) / "npm" / "mcode.cmd"
JOURNAL = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web" / "journal.log"
# Кулдаун лечения хранится в файле, а не в памяти: перезапуск супервизора не должен
# обнулять «уже лечили» — иначе пул Кармана выжигается повторными лечениями.
STATE_FILE = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web" / "autheal-state.json"

# ── Развод с лайт-версией МиниГена (заказ владельца 07.12.2026) ────────────
#
# Лайт-версия (`tools/minigen-lite/`) обслуживает главный десктоп одной
# функцией: бесшовная переавторизация профиля по умолчанию. Полная версия
# делает то же самое ⇒ без развода они дрались бы за один вход и сожгли бы
# по аккаунту из пула Кармана.
#
# Развод — файловый и двусторонний:
#   * `minigen-account-owner.json` — **маркер**: кто владеет ротацией главного
#     десктопа сейчас (`lite` — лайт-версия, `full` — полная);
#   * `minimax-account-switch.lock` — **лок** критической секции «взяли аккаунт →
#     поставили»: обе версии берут его, поэтому две записи в стор не накладываются.
#
# ⚠️ Маркера нет или он нечитаем ⇒ поведение **прежнее** (владеет полная
# версия). Правка только добавляет — ничего прежнего не меняет.
OWNER_FILE = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web" / "minigen-account-owner.json"
SWITCH_LOCK_FILE = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web" / "minimax-account-switch.lock"
#: Сколько секунд лок считается живым (зависший — снимается по времени).
SWITCH_LOCK_STALE = 180
#: Сколько ждём лок, прежде чем сдаться.
SWITCH_LOCK_WAIT = 30

# ── Ручная правка владельца (заказ владельца 07.12.2026) ────────────────────
#
# Владелец вручную меняет аккаунт главного десктопа. Демон в это время не
# должен ни менять аккаунт, ни перезапускать десктоп: иначе две правки
# накладываются (09.12: демон взял аккаунт у Кармана и перезапустил десктоп
# сразу после ручной смены — работа встала).
#: Сколько секунд после ручной смены аккаунта демон уступает владельцу.
OWNER_GUARD_WINDOW = 900
#: Короткое окно для «вход стёрли» (владелец вышел из аккаунта) — тут уступаем
#: ненадолго, чтобы не драться с ручной правкой.
OWNER_LOGOUT_WINDOW = 60
#: Как часто писать в журнал про тихий простой области (секунды).
IDLE_NOTIFY_GAP = 300

FAST_INTERVAL = 10       # секунд между проверками области, которая жива
HEAL_QUIET = 180         # секунд до следующей проверки области, которую только
                        # что вылечили (сразу после лечения ловить нечего —
                        # ход ещё идёт, очки только что начислены)
INTERVAL = 180          # (обратная совместимость) пауза между проходами по умолчанию
COOLDOWN = 1800         # секунд между лечениями одной области
EARLY_REHEAL_GAP = 300  # минимальный пауз перед ПОВТОРНЫМ лечением, если тот
                        # аккаунт, который мы поставили, уже умер (17.11: Мозг
                        # сдох за 5 минут после лечения — ждать 30 минут нельзя,
                        # область всё это время стоит)
PROBE_COOLDOWN = 600    # секунд между ЖИВЫМИ проверками (T2) одной области:
                        # при паузе 15 с иначе проверка шла бы каждый проход
# ── Ограничители расхода пула (17.11: за день сгорело 77+ аккаунтов)
REJECT_BACKOFF = 900      # (не используется: отклонённый аккаунт ⇒ берём следующий)
FAST_DEATH_GAP = 900      # (не используется: быстрая смерть аккаунта — это норма)
FAST_DEATH_BACKOFF = 7200 # (не используется)
POOL_EMPTY_BACKOFF = 600 # Карман ответил «свободных аккаунтов нет» — ждём 10 минут.
                          # ⚠️ Прежнее «каждые полчаса возвращаются» было НЕВЕРНО:
                          # у Кармана аккаунт, активированный в 03:00–24:00, свободен
                          # с 03:00 следующих суток, а активированный в 00:00–03:00 — с
                          # 00:00 следующих суток (DAILY_RESET_HOURS = [0, 3] в его коде).
                          # Полный пул восстанавливается к 03:00 МСК. Опрос раз в 10 минут
                          # нужен, чтобы поймать момент, когда владелец добавит аккаунты вручную.
BURST_WINDOW = 180         # окно подсчёта «активационной лавины», сек
BURST_LIMIT = 5            # столько аккаунтов на проект за окно ⇒ аларм и стоп
# ⚠️ Паузы на **фатальные** причины (живой случай 05.12: очки кончились ночью,
# у Кармана не было адреса или токена — и лечащий молотил одну и ту же причину
# 20+ раз за 10 минут, а владелец узнал об этом только из журнала).
FATAL_PULL_BACKOFF = 1800  # нет адреса или токена Кармана — ждём полчаса (сам не
                            # починится: нужен ключ владельца).
PULL_REFUSAL_BACKOFF = 300 # отказ Кармана (не «пул пуст») — короткая пауза, чтобы
                            # не молочить одну и ту же причину.
LIVE_SWITCH = True       # смена аккаунта без перезапуска десктопа (заказ владельца)
ACTIVATE_TIMEOUT = 150     # сколько ждём, пока десктоп поднимется и войдёт
ACTIVATION_POLL = 5        # шаг опроса состояния десктопа, сек
ERROR_WINDOW = 86400    # окно отказа по очкам (сутки): сломанный аккаунт сам не
                        # восстановится до ночного сброса, а главная защита от
                        # повторного лечения — время установки ТЕКУЩЕГО аккаунта
BALANCE_MARK = "insufficient balance"
BALANCE_CODE = 50110    # код рантайма на отказ провайдера «insufficient balance (1008)»
PROBE_TIMEOUT = 150     # секунд на живой проверку (T2)
MIN_TOKEN_LIFE_MIN = 30 # минимальный остаток жизни access-токена, который мы ставим
MAX_PULL_TRIES = 3      # сколько аккаунтов пробуем взять, пока не найдём живой токен
LOST_LOGIN_STATES = ("logout_pending", "none", "lease-expired", "logged_out", "signed_out")

_state = {"last_heal": {}, "install": {}, "probe": {}, "pulls": {}, "backoff": {}, "activated": {}, "burst": {}, "alarm": {}, "pause_notice": {}, "failure": {}, "idle": {}}
_last_verdict = {}      # прошлый вердикт по области — чтобы не писать в журнал
                        # одно и то же «лечить нечего» каждые 15 секунд
_next_check = {}        # slug → время следующей проверки области
_lite_notice = {}       # slug → «уже сказали, что область обслуживает лайт»


# ────────────────────────────────────────────────────────── журнал и утилиты

def load_cooldowns() -> None:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            _state["last_heal"] = {str(k): float(v) for k, v in (data.get("last_heal") or {}).items()}
            _state["install"] = {str(k): v for k, v in (data.get("install") or {}).items()
                                 if isinstance(v, dict)}
            _state["probe"] = {str(k): float(v) for k, v in (data.get("probe") or {}).items()}
            _state["pulls"] = {str(k): [float(t) for t in v] for k, v in (data.get("pulls") or {}).items()
                                if isinstance(v, list)}
            _state["backoff"] = {str(k): v for k, v in (data.get("backoff") or {}).items()
                                 if isinstance(v, dict)}
            _state["activated"] = {str(k): float(v) for k, v in (data.get("activated") or {}).items()}
            _state["burst"] = {str(k): [float(t) for t in v] for k, v in (data.get("burst") or {}).items()
                                if isinstance(v, list)}
            _state["alarm"] = data.get("alarm") if isinstance(data.get("alarm"), dict) else {}
            _state["pause_notice"] = {str(k): v for k, v in (data.get("pause_notice") or {}).items()}
            _state["failure"] = {str(k): v for k, v in (data.get("failure") or {}).items()
                                 if isinstance(v, dict)}
            _state["idle"] = {str(k): v for k, v in (data.get("idle") or {}).items()
                              if isinstance(v, dict)}
    except (OSError, ValueError, TypeError):
        _state["last_heal"] = {}
        _state["install"] = {}
        _state["probe"] = {}
        _state["pulls"] = {}
        _state["backoff"] = {}
        _state["activated"] = {}
        _state["burst"] = {}
        _state["alarm"] = {}
        _state["idle"] = {}


def save_cooldowns() -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(_state, ensure_ascii=False, indent=2),
                              encoding="utf-8")
    except OSError:
        pass


_core_mod = None


def _core():
    """Ядро «МиниГена» — для «ящика отчётов» (ленивая загрузка).

    Лечащий намеренно живёт без ядра: ядро поднимает модули, а лечащий
    работает, даже если ядро сломано. Поэтому ядро here — мягкая зависимость:
    отчёт не получился — значит просто нет отчёта.
    """
    global _core_mod
    if _core_mod is None:
        try:
            import minigen_core as core_mod
            _core_mod = core_mod
        except Exception:  # noqa: BLE001
            _core_mod = False
    return _core_mod or None


def log(msg: str) -> None:
    line = "[%s] %s" % (mtime.fmt_now(), msg)
    print(line, flush=True)
    try:
        JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        with JOURNAL.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    # Отчёт о работе лечащего — в «ящик отчётов» (его читает нейросеть).
    core = _core()
    if core is not None:
        try:
            core.report("info", "heal", msg)
        except Exception:  # noqa: BLE001
            pass


_switch_cache = {}


_signal_cache = {}


def load_account_signal():
    """Модуль сигнала смены аккаунта (`minigen_account_signal.py`).

    ⚠️ **Мягкая зависимость**: лечащий должен работать и без него (на машине
    до раскатки модуля ещё нет) ⇒ нет модуля — нет сигнала, но смена аккаунта
    идёт как обычно.
    """
    if "mod" in _signal_cache:
        return _signal_cache["mod"]
    candidates = [_HERE / "minigen_account_signal.py"]
    env = os.environ.get("MINIGEN_ACCOUNT_SIGNAL_PATH")
    if env:
        candidates.insert(0, Path(env))
    for path in candidates:
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location(
                "minigen_account_signal", str(path))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _signal_cache["mod"] = mod
            return mod
        except Exception as exc:  # noqa: BLE001
            log("сигнал смены аккаунта не подключился (%s: %s) — работаю без него"
                % (type(exc).__name__, exc))
    _signal_cache["mod"] = False
    return _signal_cache["mod"]


def notify_account_switch(area: dict, generation: int = 0,
                          switched_at_ms: int = 0, account: str = "") -> dict:
    """Сигнал в сессию Bunny: аккаунт поменян, очки есть — оживляй нитки.

    ⚠️ **Заказ владельца (10.12.2026, 14:18)**: после успешной смены профиля
    сообщение должно уйти **сразу** — иначе упавшие нитки узнают об этом
    только на ближайшем проходе автопилота (раз в 30 минут) и работа простаивает.

    Нитка после смены профиля может упасть по **двум** причинам: 50110
    «insufficient balance (1008)» (кончились очки) и «LocalModelResolver:
    managed OAuth bearer is not synced for provider "minimax"» (несинхронизи-
    рованный OAuth-токен, баланс тут ни при чём). Подъём по маркеру
    `[account-switch]` поднимает нитки, упавшие по обеим.

    ⚠️ **Смена уже состоялась** ⇒ сбой отправки не должен её ломать: всё
    исключение гасится внутри, в журнал пишется причина.

    ⚠️ **Ровно одно сообщение на одну смену**: отметку «уже уведомил» ведёт
    общий модуль в общем файле состояния ⇒ повтор той же смены второго
    сообщения не создаёт (и для лайт-версии тоже — файл один на двоих).
    """
    try:
        mod = load_account_signal()
        if not mod:
            return {"ok": False, "sent": False, "why": "модуль сигнала не найден"}
        account = account or current_account(area["dir"])
        res = mod.notify_switch(scope=area.get("slug") or area.get("title") or "",
                                email=str(account or ""),
                                generation=int(generation or 0),
                                switched_at_ms=int(switched_at_ms or 0))
        log("%s: сигнал смены аккаунта — %s" % (area.get("title") or "?",
                                                res.get("why") or ""))
        return res
    except Exception as exc:  # noqa: BLE001 — смена аккаунта важнее сигнала
        log("%s: сигнал смены аккаунта не отправлен (%s: %s) — смена выполнена"
            % (area.get("title") or "?", type(exc).__name__, exc))
        return {"ok": False, "sent": False, "why": str(exc)}


def load_switch():
    """Подключаем minimax-switch.py как модуль (он — единственная реализация механики).

    ⚠️ Живой случай 08.12.2026: гейт CI (ubuntu) упал — `FileNotFoundError` на
    `C:\\Users\\valstan\\bin/minimax-switch.py`. Путь боевой машины на гейте не
    существует, а новая проверка «владелец менял вход?» позвала `current_account`
    ⇒ `load_switch()` раньше, из `renew()`, не доходила.

    Поэтому: сперва боевая папка, а если там файла нет — **копия рядом** (в
    репозитории она лежит рядом с лечащим, как и `minimax-points.py`).
    """
    if "mod" in _switch_cache:
        return _switch_cache["mod"]
    candidates = [SWITCH, _HERE / "minimax-switch.py"]
    last_error: Exception | None = None
    for path in candidates:
        if not path.is_file():
            continue
        try:
            spec = importlib.util.spec_from_file_location("minimax_switch", str(path))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
        except Exception as exc:  # noqa: BLE001 — следующий кандидат
            last_error = exc
            continue
        _switch_cache["mod"] = mod
        return mod
    if last_error is not None:
        raise last_error
    raise FileNotFoundError("не найден minimax-switch.py (пробовали: %s)"
                             % ", ".join(str(p) for p in candidates))


_points_cache = {}


def load_points():
    """Модуль watchdog'а очков (`minimax-points.py`) — **мягкая зависимость**.

    Без него лечащий работает как раньше (реактивно, по 50110). С ним
    появляется опережающий сигнал «расход близок к порогу» и проба аккаунта
    при установке.

    ⚠️ Модуль лежит рядом с лечащим: и в репозитории, и в боевой папке.
    """
    if "mod" in _points_cache:
        return _points_cache["mod"]
    path = Path(__file__).resolve().parent / "minimax-points.py"
    if path.is_file():
        try:
            spec = importlib.util.spec_from_file_location("minimax_points", str(path))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _points_cache["mod"] = mod
            return mod
        except Exception as exc:  # noqa: BLE001
            log("watchdog очков не подключился (%s: %s) — работаю без него" % (
                type(exc).__name__, exc))
    _points_cache["mod"] = False
    return _points_cache["mod"]


def points_probe(area_dir: Path) -> tuple:
    """Проба аккаунта области: один дешёвый запрос к модели.

    Возвращает (статус, пояснение): ``ok`` / ``exhausted`` / ``invalid`` /
    ``unknown``. Сетевая ошибка — это ``unknown``, а НЕ «кончились очки»
    (урок 21.11: «fetch failed» = мёртвый порт прокси, аккаунт при этом цел).
    """
    mod = load_points()
    if not mod:
        return "unknown", "watchdog очков не установлен"
    try:
        return mod.probe(area_dir)
    except Exception as exc:  # noqa: BLE001
        return "unknown", "проба не прошла: %s: %s" % (type(exc).__name__, exc)


def points_low(area_dir: Path, slug: str) -> str:
    """Расход аккаунта близок к порогу? Пусто — всё в порядке.

    ⚠️ Без сети: в горячем пути (раз в 10 с на область) поход в панель вендора
    встал бы в очередь всем областям. Номинал очков берётся из кэша, который
    заполняется при установке аккаунта.
    """
    mod = load_points()
    if not mod:
        return ""
    try:
        info = mod.usage(area_dir, slug, network=False)
    except Exception:  # noqa: BLE001
        return ""
    if str(info.get("verdict")) == "почти без очков":
        return str(info.get("why") or "расход близок к порогу")
    return ""


def points_learn(area_dir: Path, slug: str) -> None:
    """Запомнить расход аккаунта в момент отказа — порог учится на своих."""
    mod = load_points()
    if not mod:
        return
    try:
        mod.learn_current(area_dir, slug)
    except Exception:  # noqa: BLE001
        pass


def points_installed_at(area_dir: Path, slug: str) -> int:
    """Когда текущий аккаунт встал в область (мс). 0 — неизвестно."""
    mod = load_points()
    if not mod:
        return 0
    try:
        return int(mod.account_installed_at(area_dir, slug) or 0)
    except Exception:  # noqa: BLE001
        return 0


def points_remember(email: str, points: int) -> None:
    """Запомнить номинал очков аккаунта (панель уже ответила)."""
    mod = load_points()
    if not mod:
        return
    try:
        mod.remember_points(email, points)
    except Exception:  # noqa: BLE001
        pass


_cfg_cache = {}


def config() -> dict:
    """Конфиг областей. ⚠️ Если файл битый — НЕ теряем надзор: держим последний
    удачный разбор и пишем в журнал. (17.11: запись конфига из панели на секунду
    сделала файл невалидным — при пустом разборе лечащий молча перестал бы
    следить за всеми областями.)

    ⚠️ **Живой случай 28.11: конфиг областей пропал** (файл удалили — он
    локальный, в git его нет). Демон полдня писал в журнал одно и то же
    «не читается — держу последний рабочий», а **рабочего не было** (демон
    перезапустили): надзор над областями молча стоял. Теперь:

    - **пустой список областей — тоже разбор** (файл есть, областей нет):
      раньше он считался «не разбором», файл не кэшировался, и надзор
      обрывался без единого слова в журнале;
    - сообщение говорит **правду**: есть ли рабочая копия в памяти, а если
      нет — что список областей пуст.
    """
    global _cfg_cache
    try:
        data = json.loads(CONFIG.read_text(encoding="utf-8"))
    except OSError as exc:
        log("конфиг %s не читается (%s) — %s" % (
            CONFIG, exc,
            "держу последний рабочий" if _cfg_cache
            else "рабочего нет: список областей пуст"))
        return _cfg_cache or {}
    except ValueError as exc:
        log("конфиг %s битый (%s) — %s" % (
            CONFIG, exc,
            "держу последний рабочий" if _cfg_cache
            else "рабочего нет: список областей пуст"))
        return _cfg_cache or {}
    if isinstance(data, dict):
        _cfg_cache = data
        return data
    log("конфиг %s — не словарь: список областей пуст" % CONFIG)
    return _cfg_cache or {}


def _fmt(ms) -> str:
    return mtime.fmt_ms(ms)


# ────────────────────────────────────────────────────────── развод с лайт-версией

def _pid_alive(pid: int) -> bool:
    """Жив ли процесс с таким pid (безопасно для Windows).

    ⚠️ На Windows `os.kill(pid, 0)` **убивает процесс** (CPython зовёт
    `TerminateProcess`) ⇒ там проверка своя: `OpenProcess` с
    `PROCESS_QUERY_LIMITED_INFORMATION`. Отказ в доступе (5) — процесс есть,
    он просто привилегированный. На POSIX — `os.kill(pid, 0)`.

    ⚠️ Живой случай 08.12.2026: проверка через PowerShell **ломалась вне
    Windows** — на гейте (ubuntu) `powershell` нет ⇒ проверка падала ⇒ мы
    отвечали «процесс жив» ⇒ мёртвый владелец маркера удерживал ротацию.
    Поэтому: POSIX — свой путь, Windows — `OpenProcess`.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return ctypes.windll.kernel32.GetLastError() == 5
    except Exception:  # noqa: BLE001 — не смогли проверить ⇒ считаем живым
        return True


def lite_owns_main() -> bool:
    """Владеет ли ротацией главного десктопа лайт-версия?

    Да, если маркер говорит `lite` **и** процесс-владелец жив. Мёртвый
    маркер (окно лайт-версии закрыли) ⇒ полная версия берёт главный десктоп
    себе обратно.
    """
    try:
        data = json.loads(OWNER_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(data, dict) or str(data.get("owner") or "") != "lite":
        return False
    try:
        pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        return False
    if not pid:
        return False
    return _pid_alive(pid)


@contextlib.contextmanager
def account_switch_lock(timeout: int = SWITCH_LOCK_WAIT, stale: int = SWITCH_LOCK_STALE):
    """Лок критической секции «взяли аккаунт → поставили» (общий с лайт-версией).

    Файл берётся эксклюзивно (`O_CREAT|O_EXCL`) ⇒ две версии не могут держать
    его одновременно; зависший лок снимается по времени.
    """
    got = False
    deadline = time.time() + timeout
    try:
        SWITCH_LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    while time.time() < deadline:
        try:
            fd = os.open(str(SWITCH_LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            try:
                os.write(fd, json.dumps({"pid": os.getpid(),
                                         "at": time.time()}).encode("utf-8"))
            finally:
                os.close(fd)
            got = True
            break
        except FileExistsError:
            try:
                age = time.time() - SWITCH_LOCK_FILE.stat().st_mtime
                if age > stale:
                    try:
                        SWITCH_LOCK_FILE.unlink()
                    except OSError:
                        pass
                    continue
            except OSError:
                continue
            time.sleep(1.0)
        except OSError:
            time.sleep(1.0)
    try:
        yield got
    finally:
        if got:
            try:
                SWITCH_LOCK_FILE.unlink()
            except OSError:
                pass


# ────────────────────────────────────────── ручная правка владельца

def _profile_meta(area_dir: Path) -> dict:
    """`profile.json` области: e-mail, id Кармана, время последней смены входа."""
    try:
        data = json.loads((area_dir / "profile.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def current_account(area_dir: Path) -> str:
    """Кто сейчас залогинен в области (e-mail аккаунта либо его id у Кармана)."""
    switch = load_switch()
    try:
        rec = (switch.read_store(area_dir).get("records") or {}).get(switch.store_key(area_dir)) or {}
    except Exception:  # noqa: BLE001
        rec = {}
    email = str(rec.get("email") or "").strip()
    if email:
        return email
    meta = _profile_meta(area_dir)
    email = str(meta.get("email") or "").strip()
    if email:
        return email
    karman = meta.get("karman_account_id")
    return ("id:%s" % karman) if karman else ""


def seed_install_accounts() -> None:
    """Запомнить, какой аккаунт сейчас стоит в каждой области.

    ⚠️ Это **база** для owner-guard: без неё демон не отличит ручную смену
    аккаунта владельцем от своей и станет драться с владельцем (09.12).
    Снимок делается один раз — при старте демона, когда мы ещё ничего не
    меняли ⇒ «вот что стояло, когда мы поднялись».
    """
    changed = False
    for area in all_areas():
        slug = area["slug"]
        known = (_state.get("install") or {}).get(slug)
        if isinstance(known, dict) and known.get("account"):
            continue
        account = current_account(area["dir"])
        if not account:
            continue
        rec = dict(known or {})
        rec.setdefault("generation", store_generation(area["dir"]))
        rec.setdefault("at", int(time.time() * 1000))
        rec["account"] = account
        _state.setdefault("install", {})[slug] = rec
        changed = True
    if changed:
        save_cooldowns()


def owner_changed_recently(area: dict, window: int = OWNER_GUARD_WINDOW) -> tuple:
    """Менял ли владелец вход вручную (только что)? Возвращает (да, секунд назад).

    ⚠️ Признак — **аккаунт не тот, что поставили мы**, и правка свежая.
    Один `updated_at` в `profile.json` для этого не годится: профиль
    переписывает сам десктоп при каждом входе. Судим по СМЕНЕ САМОГО АККАУНТА.

    Маркера нет (мы сами ничего не ставили) ⇒ поведение прежнее: уступки нет.
    """
    slug = area["slug"]
    known = (_state.get("install") or {}).get(slug) or {}
    ours = str(known.get("account") or "").strip()
    now_acct = current_account(area["dir"])
    if not ours or not now_acct or ours == now_acct:
        return False, 0
    ts = 0
    meta = _profile_meta(area["dir"])
    try:
        ts = int(meta.get("switched_at_ms") or 0)
    except (TypeError, ValueError):
        ts = 0
    # Файл входа переписало само приложение (ручная правка) — у него своё время.
    try:
        store_mtime = int((area["dir"] / "auth" / "prod" / "en" / "mcode-public"
                           / "auth.json").stat().st_mtime * 1000)
    except OSError:
        store_mtime = 0
    ts = max(ts, store_mtime)
    age = int(time.time() - ts / 1000.0) if ts else 10 ** 9
    if age < 0 or age > window:
        return False, 0
    return True, age


# ────────────────────────────────────────── тихий простой

def note_idle(area: dict, verdict: str, reason: str) -> None:
    """Зафиксировать ТИХИЙ ПРОСТОЙ области — в журнале и в состоянии.

    ⚠️ Простой = область не работает, а лечащий по делу ничего не может
    сделать (ждём кулдаун, ключ или решение владельца). Такое молчание и было
    причиной «десктоп стоит, а в журнале всё спокойно» ⇒ пишем отдельной
    строкой (не чаще раза в IDLE_NOTIFY_GAP секунд) и кладём запись в
    состояние — отчёт цикла автопилота читает её оттуда.
    """
    slug = area["slug"]
    now = int(time.time() * 1000)
    idle = _state.setdefault("idle", {})
    rec = idle.get(slug) or {}
    if not rec.get("since_ms"):
        rec["since_ms"] = now
    rec.update({"area": area["title"], "verdict": verdict, "reason": reason,
                "seen_ms": now})
    idle[slug] = rec
    if now - int(rec.get("notified_ms") or 0) >= IDLE_NOTIFY_GAP:
        rec["notified_ms"] = now
        save_cooldowns()
        log("ТИХИЙ ПРОСТОЙ (%s): %s — %s" % (area["title"], verdict, reason))


# ────────────────────────────────────────────────────────── области

def all_areas() -> list:
    """Все проектные области из конфига с их флагами + главный десктоп."""
    out = []
    for p in config().get("projects", []):
        slug = p["slug"]
        out.append({
            "slug": slug,
            "title": p.get("title", slug),
            "folder": p.get("folder", ""),
            "karman": p.get("karman", slug),
            "autoheal": bool(p.get("autoheal")),
            "dir": AREAS_ROOT / ("p-" + slug),
        })
    # ⚠️ **Главный десктоп** (заказ владельца 05.12.2026): «пусть МиниГен
    # обслуживает этот десктоп автоматически — продлевает аккаунты, меняет на
    # новые неиспользованные, переавторизовывает, чтобы программировать бесконечно».
    # Он не область (свой каталог данных, запуск без `--user-data-dir`), но
    # обслуживается теми же руками ⇒ единица обслуживания со словом «main».
    core = _core()
    if core is not None:
        try:
            main = core.main_area()
            if Path(main["dir"]).is_dir():
                # ⚠️ **Развод с лайт-версией**: если ротацию главного десктопа
                # взяла на себя лайт-версия (маркер `lite` + живой владелец) —
                # полная версия главный десктоп НЕ трогает. Иначе две версии
                # дрались бы за один вход и сожгли бы по аккаунту из пула.
                if lite_owns_main():
                    if not _lite_notice.get("main"):
                        _lite_notice["main"] = True
                        log("главный десктоп обслуживает лайт-версия — полная версия "
                            "его не трогает")
                else:
                    _lite_notice.pop("main", None)
                    out.append(main)
        except Exception:  # noqa: BLE001 — ядро сломано: главный просто не виден
            pass
    return out


def healable_areas() -> list:
    """Области под авто-лечением: **только ЗАПУЩЕННЫЕ**.

    ⚠️ Замечание владельца 18.11: «эти области не запущены и я с ними не работаю
    пока, поэтому ты на них внимание не должен обращать пока я их не запущу и не
    начну там программировать». Значит незапущенные области мы **не смотрим
    вовсе**: ни диагностики, ни лечения, ни строк в журнале — пока владелец их
    не запустит ([D-217](../docs/DECISIONS.md)).

    ⚠️ Конфиг перечитывается **на каждом проходе** — переключатель
    «Автомат / Вручную» в панели меняет поле `autoheal`, и лечащий
    подхватывает это без перезапуска.

    ⚠️ **Агенты без своего десктопа** (заказ владельца 28.11: чат с агентом в
    своей вкладке; промт КАРМАНА #283: ещё и режим «вовсе без окна») тоже под
    присмотром: живой случай 29.11 — у агента «Идеи» токен протух (8 ч), а
    область не считалась «запущенной» ⇒ лечащий её не смотрел ⇒ чат отдавал
    «вендор ответил 401: invalid access token». Решение владельца 18.11
    («незапущенные области не смотрим») остаётся в силе: мы смотрим **те**
    незапущенные области, где агент реально работает ✓.

    ⚠️ Список «работающих» — **один**: `core.running_areas()` (десктопы по
    процессам ∪ агенты без своего десктопа по реестру запусков). Свой
    список здесь заведём — лечащий снова начнёт «чинить несуществующие
    области» (урок 17.11).
    """
    core = _core()
    running = (core.running_areas() if core is not None else set()) or set()
    return [a for a in all_areas()
            if a["autoheal"] and a["dir"].is_dir() and a["dir"].name in running]


def last_install_ts(area_dir: Path) -> int:
    """Когда в область посажен ТЕКУЩИЙ аккаунт (profile.json, updated_at).

    ⚠️ `profile.json` переписывает **сам десктоп** при каждом входе (примерно
    через полминуты после старта) — это время НЕ равно времени установки
    аккаунта. Поэтому для точности опираемся на **поколение записи токена**
    (`generation` в сторе): поколение растёт строго при каждой установке.
    Если мы сами ставили аккаунт (помним поколение и время в файле состояния)
    — берём своё время; если ставил кто-то другой (панель, владелец) — берём
    профиль (чуть позже true-факта, но не раньше).
    """
    try:
        meta = json.loads((area_dir / "profile.json").read_text(encoding="utf-8"))
        ts = str(meta.get("updated_at") or "")
        prof = int(datetime.strptime(ts, "%Y-%m-%dT%H:%M:%S").timestamp() * 1000) if ts else 0
    except (OSError, ValueError, KeyError, TypeError):
        prof = 0
    slug = area_dir.name.replace("p-", "")
    known = (_state.get("install") or {}).get(slug) or {}
    gen = store_generation(area_dir)
    if known and gen and int(known.get("generation") or 0) == int(gen):
        return min(int(known.get("at") or 0) or prof, prof or int(known.get("at") or 0))
    return prof


def store_generation(area_dir: Path) -> int:
    """Поколение текущей записи токена в сторе области (0 — записи нет)."""
    try:
        switch = load_switch()
        rec = (switch.read_store(area_dir).get("records") or {}).get(switch.store_key(area_dir)) or {}
        return int(rec.get("generation") or 0)
    except Exception:  # noqa: BLE001
        return 0


# ────────────────────────────────────────────────────────── детектор

def _rows(con, sql, args=()) -> list:
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


def _area_progress(con) -> int:
    """Когда область последний раз РЕАЛЬНО работала (завершённый ход).

    ⚠️ Только `completed`: ход, который merely НАЧАЛСЯ (`accepted`), — не
    доказательство, что аккаунт жив. Иначе лечащий, послав «Продолжай» после
    отказа, сам собой гасил бы этот отказ (начатый «Продолжай»-ход становился
    «прогрессом» — и область с пустым аккаунтом оставалась стоять, а лечащий
    говорил «жива»; 18.11, Карман: отказ 09:11 → accepted 09:13 → отказ
    потерян).
    """
    row = _rows(con, "select max(accepted_at_ms) from local_runtime_turn_ingress "
                     "where status = 'completed'")
    return int(row[0][0] or 0) if row else 0


def _session_progress(con, session_id: str) -> int:
    """Когда ЭТА сессия последний раз РЕАЛЬНО работала (завершённый ход).

    ⚠️ 18.11: «отказ устарел, потому что область двигалась» надо проверять по
    **своей** сессии, а не по области. Область — это много сессий: если одна
    из них упала по очкам, а другая в это время успела сделать ход, отказ
    первой списывался в «устаревшие» — и область с пустым аккаунтом оставалась
    стоять, а лечащий говорил «жива».
    """
    row = _rows(con, "select max(accepted_at_ms) from local_runtime_turn_ingress "
                     "where session_id = ? and status = 'completed'",
                (session_id,))
    return int(row[0][0] or 0) if row else 0


def _area_progress_db(area_dir: Path) -> int:
    """Когда область последний раз РЕАЛЬНО работала (завершённый ход) — из базы."""
    db = area_dir / "v2" / "sqlite" / "runtime-state.sqlite"
    if not db.is_file():
        return 0
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=10)
    except sqlite3.Error:
        return 0
    try:
        return _area_progress(con)
    finally:
        con.close()


def _session_progress_db(area_dir: Path, session_id: str) -> int:
    """Когда СЕССИЯ последний раз реально работала (завершённый ход) — из базы."""
    if not session_id:
        return 0
    db = area_dir / "v2" / "sqlite" / "runtime-state.sqlite"
    if not db.is_file():
        return 0
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=10)
    except sqlite3.Error:
        return 0
    try:
        return _session_progress(con, session_id)
    finally:
        con.close()


def _remember_failure(slug: str, at: int, why: str, session_id: str = "") -> None:
    """Запомнить увиденный отказ по очкам.

    ⚠️ Зачем: рантайм стирает `error_code` из строки сессии через пару минут
    после отказа. Без памяти отказ пропадал из вида, и область с пустым
    аккаунтом оставалась стоять, а лечащий говорил «жива» (18.11).

    Сессию запоминаем вместе с отказом: отказ в сессии А гасится только
    работой **той же** сессии А. Ход в соседней сессии области (у другого
    чата) — не доказательство, что аккаунт жив.
    """
    if not at:
        return
    _state.setdefault("failure", {})[slug] = {
        "at": int(at), "why": str(why)[:200], "sid": str(session_id or "")}
    save_cooldowns()


def vendor_balance_failure(area_dir: Path, install: int, since: int):
    """T1: точный вендорский отказ по очкам.

    Возвращает (время_отказа, описание) либо None. Условия:
    - рантайм записал отказ провайдера в сессии (`error_code = 50110`,
      `error_message = "insufficient balance (1008)"`);
    - отказ этой сессии случился **после установки текущего аккаунта**;
    - после отказа область **не двигалась** (нет успешных ходов) — иначе
      отказ устарел: аккаунт сменили, работа пошла.
    """
    db = area_dir / "v2" / "sqlite" / "runtime-state.sqlite"
    if not db.is_file():
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=10)
    except sqlite3.Error:
        return None
    try:
        progress = _area_progress(con)
        cands = []
        for sid, code, msg in _rows(
                con,
                "select session_id, error_code, error_message from local_runtime_sessions "
                "where error_code = ? or lower(coalesce(error_message,'')) like ?",
                (BALANCE_CODE, "%" + BALANCE_MARK + "%")):
            row = _rows(con, "select max(accepted_at_ms) from local_runtime_turn_ingress "
                             "where session_id = ? and status = 'failed'", (sid,))
            fail = int(row[0][0] or 0) if row else 0
            if not fail or fail < install or fail < since:
                continue
            if _session_progress(con, sid) > fail:
                continue          # после отказа двигалась ЭТА ЖЕ сессия — отказ устарел
            cands.append((fail, "вендорский отказ в сессии %s (%s)" % (sid[:12], (msg or "").strip()), sid))
        # саб-агенты: фоновая задача, УПАВШАЯ с тем же отказом.
        # Смотрим именно поле lastError задачи, а не весь record_json: в выводе
        # задачи может просто упоминаться фраза (например, наш собственный
        # диагностический скрипт печатает «insufficient balance») — это не отказ.
        for rid, rec, ended in _rows(
                con,
                "select rowid, record_json, coalesce(ended_at_ms, updated_at_ms) "
                "from local_runtime_background_tasks where updated_at_ms >= ?", (install,)):
            try:
                task = json.loads(rec or "{}")
            except ValueError:
                continue
            if str(task.get("status") or "") != "failed":
                continue
            err = (task.get("lastError") or {}).get("message") or ""
            if BALANCE_MARK not in str(err).lower():
                continue
            ts = int(ended or 0)
            if ts < install or ts < since:
                continue
            # Упавшая фоновая задача — тоже «своя» единица: смотрим прогресс её
            # сессии-владельца, а не всей области (иначе ход в другой сессии
            # списывал бы отказ в устаревшие). Владельца не знаем — берём область.
            owner = str(task.get("ownerSessionId") or (task.get("metadata") or {}).get("parentSessionId") or "")
            moved = _session_progress(con, owner) if owner else progress
            if moved and moved > ts:
                continue
            cands.append((ts, "фоновая задача #%s упала по очкам" % rid, owner))
        if cands:
            cands.sort(reverse=True)
            return cands[0]
    finally:
        con.close()
    return None


def silent_failure(area_dir: Path, install: int, since: int):
    """T2: ход упал, не дав ни одного ответа агента, и область застряла.

    Само по себе это ещё не отказ по очкам (так могут выглядеть и другие сбои),
    поэтому требуется **живая проверка** — см. `probe_exhausted`.
    """
    db = area_dir / "v2" / "sqlite" / "runtime-state.sqlite"
    if not db.is_file():
        return None
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=10)
    except sqlite3.Error:
        return None
    try:
        progress = _area_progress(con)
        for turn_id, ts in _rows(
                con,
                "select turn_id, accepted_at_ms from local_runtime_turn_ingress "
                "where status = 'failed' and accepted_at_ms >= ? and accepted_at_ms >= ? "
                "order by accepted_at_ms desc limit 10", (install, since)):
            if progress and progress > ts:
                return None            # область после отказа двигалась — не наш случай
            said = _rows(con, "select count(*) from local_runtime_message_rows "
                              "where turn_id = ? and role = 'assistant'", (turn_id,))
            if said and int(said[0][0] or 0) > 0:
                continue                # агент что-то ответил — это не отказ провайдера
            return int(ts), "ход %s упал без ответа агента" % turn_id[:8]
    finally:
        con.close()
    return None


def token_expiry_ms(area_dir: Path) -> int:
    """Когда протухнет access-токен области (0 = неизвестно).

    ⚠️ `auth-state.json` после истечения токена остаётся со `status =
    authenticated` — его никто не переписывает. Поэтому «живой» статус
    приложения нельзя считать доказательством живого входа: срок токена —
    единственный честный признак (18.11).
    """
    switch = load_switch()
    exp = 0
    try:
        app = switch.read_app_state(area_dir) or {}
        exp = int(app.get("expiresAtMs") or 0)
    except Exception:  # noqa: BLE001
        exp = 0
    if not exp:
        try:
            rec = (switch.read_store(area_dir).get("records") or {}).get(switch.store_key(area_dir)) or {}
            exp = int(rec.get("expiresAtMs") or 0)
        except Exception:  # noqa: BLE001
            exp = 0
    return exp


def is_main_dir(area_dir: Path) -> bool:
    """Это каталог данных главного десктопа (а не области)?"""
    core = _core()
    if core is None:
        return False
    try:
        return Path(area_dir).resolve() == Path(core.MAIN_DIR).resolve()
    except OSError:
        return Path(area_dir).name == Path(core.MAIN_DIR).name


def our_account(area_dir: Path) -> bool:
    """Есть ли у области аккаунт, выданный Карманом (значит, его можно переавторизовать).

    ⚠️ **Главный десктоп — всегда «наш»** (заказ владельца 05.12.2026:
    «пусть МиниГен обслуживает этот десктоп автоматически… меняя их на новые
    неиспользованные… переавторизовывать десктопы, чтобы программировать на них
    бесконечно»). Пока в главном десктопе личный вход владельца, он всё равно
    обслуживается: когда очки кончатся или вход пропадёт, МиниГен берёт
    аккаунт у Кармана и переавторизовывает десктоп.
    """
    if is_main_dir(area_dir):
        return True
    switch = load_switch()
    try:
        meta = switch.read_meta(area_dir) or {}
    except Exception:  # noqa: BLE001
        meta = {}
    return bool(meta.get("email") or meta.get("karman_account_id"))


def login_lost(area_dir: Path) -> str:
    """T3: вход потерян — область висит незалогиненной.

    Случай 17.11: Карман отдал аккаунт, у которого access-токен жил 9 минут;
    в 09:58:27 он протух, десктоп его отверг и **стёр запись входа** — окно
    осталось незалогиненным. Лечится так же, как отказ по очкам: новый
    аккаунт от Кармана.

    ⚠️ Лечим **только потерянный** вход: если аккаунта у области **никогда**
    не было (нет e-mail в профиле) — это не поломка, а «нужен вход владельца
    в браузере» ([D-217](../docs/DECISIONS.md)), и тратить на него аккаунт из
    общего пула нельзя.

    **18.11 — протухший токен тоже потерянный вход.** Раньше область с истёкшим
    access-токеном вечно считалась «жива»: запись в сторе есть, а
    `auth-state.json` всё ещё говорит `authenticated` (никто его не
    переписывает). Так не лечились Гоньба, Казанская, Тренер и «Матрица РМЗ 2»
    — токены протухли ещё 12–17.11.
    """
    switch = load_switch()
    try:
        meta = switch.read_meta(area_dir)
    except Exception:  # noqa: BLE001
        meta = {}
    if not (meta.get("email") or meta.get("karman_account_id")):
        return ""                      # аккаунта здесь никогда не было — не наш случай
    try:
        rec = (switch.read_store(area_dir).get("records") or {}).get(switch.store_key(area_dir)) or {}
    except Exception:  # noqa: BLE001
        rec = {}
    if not rec or not rec.get("accessToken"):
        return "в сторе области нет записи входа (был %s)" % (meta.get("email") or "?")
    try:
        app = switch.read_app_state(area_dir)
    except Exception:  # noqa: BLE001
        app = {}
    status = str(app.get("status") or "")
    if status and status in LOST_LOGIN_STATES:
        return "приложение считает себя вышедшим (%s)" % status
    # Токен протух, а запись в сторе и «authenticated» в app-state остались.
    exp = token_expiry_ms(area_dir)
    if exp and exp < int(time.time() * 1000):
        return "токен входа протух (до %s)" % _fmt(exp)
    return ""


def wait_activation(area: dict) -> tuple:
    """Дождаться, пока десктоп области поднимется и войдёт новым аккаунтом.

    Зачем (17.11, замечание владельца): раньше «Продолжай» уходил через 3 секунды
    после команды запуска, **пока десктоп ещё грузился**. Два рантайма на одной
    области дрались за сессию, ход падал — и лечащий принимал это за «очки
    кончились» и переключал аккаунт по кругу, **не давая очкам израсходоваться**
    (за день сгорело 77+ аккаунтов).

    Теперь шаги **последовательные**: установили аккаунт → дождались входа →
    отправили «Продолжай» → и только потом судим про баланс.

    Возвращает (ok, activated_at_ms, описание).
    """
    switch = load_switch()
    area_dir = area["dir"]
    deadline = time.time() + ACTIVATE_TIMEOUT
    last = "десктоп не отвечает"
    while time.time() < deadline:
        try:
            app = switch.read_app_state(area_dir)
            rec = (switch.read_store(area_dir).get("records") or {}).get(switch.store_key(area_dir)) or {}
        except Exception:  # noqa: BLE001
            app, rec = {}, {}
        status = str(app.get("status") or "")
        tok = rec.get("accessToken") or ""
        if status == "authenticated" and tok:
            http, _payload = switch.panel(tok)
            if http == 200:
                now = int(time.time() * 1000)
                _state["activated"][area["slug"]] = now
                save_cooldowns()
                return True, now, "десктоп вошёл, вендор подтвердил токен"
        last = "состояние приложения: %s" % (status or "нет")
        time.sleep(ACTIVATION_POLL)
    return False, 0, "десктоп не подтвердил вход за %d с (%s)" % (ACTIVATE_TIMEOUT, last)


def account_anchor(area: dict) -> int:
    """Момент, с которого текущий аккаунт области считается «рабочим».

    Это **не** время установки токена, а время, когда десктоп реально поднялся
    и вошёл. Отказы, случившиеся раньше (шум старта: перезапуск, два рантайма на
    одной области), отказом по очкам считаться не должны — иначе лечащий
    переключает аккаунт по кругу, не давая очкам израсходоваться.
    """
    inst = last_install_ts(area["dir"])
    act = int(_state["activated"].get(area["slug"], 0) or 0)
    return max(inst, act)


def next_karman_reset() -> tuple:
    """Когда у Кармана аккаунты снова станут свободными.

    У Кармана сброс суточного бонуса — **в 00:00 и 03:00 МСК**
    (`DAILY_RESET_HOURS = [0, 3]` в его коде): аккаунт, активированный в
    03:00–24:00, свободен с 03:00 следующих суток, а активированный в
    00:00–03:00 — с 00:00 следующих суток. Значит полный пул восстанавливается
    к 03:00, а НЕ «каждые полчаса» — прежнее понимание было неверным, из-за
    него лечащий опрашивал пул ночью зря и области стояли часами.

    Возвращает (ближайший_сброс, полный_пул).
    """
    now = mtime.now()
    cands = []
    for hour in (0, 3):
        t = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        if t <= now:
            t = t + timedelta(days=1)
        cands.append(t)
    return min(cands), max(cands)


def pull_account(switch, area: dict):
    """Взять аккаунт у Кармана и посадить его в область.

    **Отклонённый аккаунт — не приговор:** возможно, выпал именно ошибочный, а
    следующий или третий окажется живым (решение владельца 17.11) — поэтому
    пробуем следующий, но не больше трёх попыток подряд. Если пул пуст — пауза
    30 минут (у Кармана каждые полчаса возвращаются в оборот неизрасходованные
    аккаунты, так что за это время что-то может появиться).

    Возвращает (rc, описание). rc = 0 — аккаунт стоит и годен.
    """
    for attempt in range(1, MAX_PULL_TRIES + 1):
        # ⚠️ Цель для `minimax-switch.py`: у области это `p-<slug>`, у главного
        # десктопа — `main` (он лежит вне AREAS_ROOT, каталога `p-main` нет).
        target = area.get("area_arg") or ("p-" + area["slug"])
        args = argparse.Namespace(area=target, apply=True, note=True)
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = switch.cmd_pull(args)
        except Exception as exc:  # noqa: BLE001
            return 1, "сбой запроса аккаунта: %s" % exc
        for line in buf.getvalue().strip().splitlines():
            log("%s: %s" % (area["title"], line))
        if rc != 0:
            if rc == 5:
                # ⚠️ **Фатальная причина**: у Кармана нет адреса или токена.
                # Повторять бессмысленно (живой случай 05.12: 20+ попыток за
                # 10 минут с одной и той же причиной) ⇒ длинная пауза, и
                # владельцу говорим прямо: нужен ключ.
                #
                # ⚠️ Код 4 **уже занят** («Карман N раз подряд отдал негодный
                # токен»): путать их нельзя — у первого причина фатальная, у
                # второго пул просто не выдал живого.
                _state["backoff"][area["slug"]] = {
                    "until": time.time() + FATAL_PULL_BACKOFF,
                    "why": "у Кармана нет адреса или токена — нужен ключ (вход владельца)"}
                save_cooldowns()
                return rc, ("у Кармана нет адреса или токена — нужен ключ; "
                            "ждём %d мин" % (FATAL_PULL_BACKOFF // 60))
            if rc == 2:
                # Свободных аккаунтов нет. У Кармана аккаунты возвращаются на
                # НОЧНОМ сбросе (00:00 / 03:00 МСК), а не «каждые полчаса»:
                # ждём 10 минут (поймаем, если владелец добавит аккаунты руками)
                # и говорим владельцу, когда пул восстановится сам.
                reset_at, full_at = next_karman_reset()
                _state["backoff"][area["slug"]] = {
                    "until": time.time() + POOL_EMPTY_BACKOFF,
                    "why": "пул Кармана пуст — сброс в %s (полный пул к %s)" % (
                        reset_at.strftime("%d.%m %H:%M"), full_at.strftime("%d.%m %H:%M"))}
                save_cooldowns()
                return rc, ("пул Кармана пуст — аккаунты вернутся к %s, полный пул к %s" % (
                    reset_at.strftime("%d.%m %H:%M"), full_at.strftime("%d.%m %H:%M")))
            if rc == 3:
                # Карман отдал негодный токен — пробуем следующий: возможно, выпал
                # именно ошибочный, а следующий будет живым.
                log("%s: Карман отдал негодный токен — пробую следующий (попытка %s из %s)" % (
                    area["title"], attempt, MAX_PULL_TRIES))
                continue
            # rc == 1 — это отказ или сеть, а НЕ «пул пуст» (пул пуст — это rc == 2
            # с честным текстом выше). Причина отказа напечатана строкой выше:
            # 21.11 сеть была убита прокси, а в журнале читалось «пул пуст».
            # ⚠️ Пауза — короткая: отказ может быть сетевым и пройти сам. Но
            # без паузы лечащий молочил бы одну и ту же причину каждые 15 секунд
            # (живой случай 05.12).
            _state["backoff"][area["slug"]] = {
                "until": time.time() + PULL_REFUSAL_BACKOFF,
                "why": "Карман ответил отказом — ждём %d мин" % (PULL_REFUSAL_BACKOFF // 60)}
            save_cooldowns()
            if rc == 4:
                return rc, ("Карман %d раз подряд отдал негодный токен — ждём и "
                            "пробуем снова" % MAX_PULL_TRIES)
            return rc, "Карман ответил отказом — причина в строке выше"
        rec = (switch.read_store(area["dir"]).get("records") or {}).get(switch.store_key(area["dir"])) or {}
        exp = int(rec.get("expiresAtMs") or 0)
        life = (exp - time.time() * 1000) / 60000.0
        if life < MIN_TOKEN_LIFE_MIN:
            log("%s: токен протухает (%.0f мин) — пробую следующий" % (area["title"], life))
            continue
        # Токен должен ещё и приниматься вендором: если Карман отдал «не тот»
        # токен (или мёртвый), панель вендора ответит 401 — такой не оставляем.
        tok = rec.get("accessToken") or ""
        status, payload = switch.panel(tok)
        if status != 200:
            log("%s: вендор не принимает выданный токен (HTTP %s) — пробую следующий" % (
                area["title"], status))
            continue
        # Номинал очков нового аккаунта — запоминаем: по нему выбирается порог
        # расхода (400 или 1000 очков — разные пороги).
        try:
            cell = switch.today_cell(payload) if hasattr(switch, "today_cell") else {}
            points_remember(str(rec.get("email") or ""), int(cell.get("points") or 0))
        except Exception:  # noqa: BLE001
            pass
        # ⚠️ ПРОБА АККАУНТА. Панель показывает дневной **грант**, а не остаток:
        # аккаунт, у которого очки уже кончились, от панели неотличим (проверено
        # на живых данных 26.11). Один дешёвый запрос к модели отвечает честно.
        # «unknown» (сеть/вендор недоступны) — не повод отвергать аккаунт.
        probe_status, probe_why = points_probe(area["dir"])
        if probe_status in ("exhausted", "invalid"):
            log("%s: аккаунт негодный (проба: %s) — беру следующий" % (
                area["title"], probe_why))
            continue
        return 0, "аккаунт %s, токен жив ещё %.0f мин, вендер отвечает 200, проба: %s" % (
            rec.get("email"), life, probe_status)
    return 4, "Карман %d раз подряд отдал негодный токен — нужен живой аккаунт" % MAX_PULL_TRIES


def probe_exhausted(area_dir: Path, folder: str) -> str:
    """Живая проверка: отправляем в область короткий ход и смотрим ответ.

    Возвращает ("да"/"нет"/"неясно", пояснение). Проверка нужна для T2: без неё
    мы сожгли бы аккаунт из общего пула Кармана на каждый сбой подряд.
    """
    if not folder or not Path(folder).is_dir():
        return "неясно", "папка проекта недоступна"
    env = dict(os.environ)
    env["MINIMAX_DATA_DIR"] = str(area_dir)
    env["MAVIS_DATA_DIR"] = str(area_dir)
    try:
        proc = subprocess.run([str(MCODE), "exec", "--cwd", folder, "ping"],
                              env=env, capture_output=True, text=True,
                              timeout=PROBE_TIMEOUT, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return "неясно", "проверка не ответила за %s с" % PROBE_TIMEOUT
    except Exception as exc:  # noqa: BLE001
        return "неясно", "проверка не прошла: %s" % exc
    out = ((proc.stdout or "") + (proc.stderr or "")).lower()
    if BALANCE_MARK in out:
        return "да", "провайдер ответил отказом по очкам"
    if proc.returncode == 0:
        return "нет", "ход прошёл — аккаунт живой"
    return "нет", "ход упал, но не по очкам (rc=%s)" % proc.returncode


def diagnose(area: dict) -> dict:
    """Разбор области: что видно, нужен ли пропуск лечения."""
    out = {"slug": area["slug"], "title": area["title"], "verdict": "жива", "reason": "",
           "install": 0, "failure": 0}
    if not area["dir"].is_dir():
        out["verdict"] = "нет области"
        out["reason"] = "каталога %s нет" % area["dir"]
        return out
    install = account_anchor(area)
    out["install"] = install
    since = int((time.time() - ERROR_WINDOW) * 1000)

    # 0) ПОМЕЧЕННЫЙ отказ — переживает чистку runtime. ⚠️ 18.11: рантайм
    #    стирает `error_code` из строки сессии через пару минут после отказа
    #    (проверено: отказ Кармана в 09:11:24 к 09:2x из базы исчез). После
    #    этого область снова выглядела «живой» — и оставалась стоять с пустым
    #    аккаунтом. Поэтому увиденный отказ запоминаем в состоянии.
    mem = (_state.get("failure") or {}).get(area["slug"]) or {}
    mem_at = int(mem.get("at") or 0)
    if mem_at and mem_at >= install:
        mem_sid = str(mem.get("sid") or "")
        moved = (_session_progress_db(area["dir"], mem_sid) if mem_sid
                 else _area_progress_db(area["dir"]))
        if moved and moved > mem_at:
            # после отказа ОТКАЗАВШАЯ СЕССИЯ отработала — отказ устарел, забываем
            _state.setdefault("failure", {}).pop(area["slug"], None)
            save_cooldowns()
        else:
            out["verdict"] = "ОТКАЗ ПО ОЧКАМ"
            out["failure"] = mem_at
            out["reason"] = mem.get("why") or "отказ по очкам (помечен ранее)"
            out["tier"] = "T1"
            points_learn(area["dir"], area["slug"])
            return out

    hit = vendor_balance_failure(area["dir"], install, since)
    if hit:
        out["verdict"] = "ОТКАЗ ПО ОЧКАМ"
        out["failure"] = hit[0]
        out["reason"] = hit[1]
        out["tier"] = "T1"
        _remember_failure(area["slug"], hit[0], hit[1], hit[2] if len(hit) > 2 else "")
        points_learn(area["dir"], area["slug"])
        return out
    # ⚠️ ПОРЯДОК ПРОВЕРОК (23.11, разбор «Матрицы РМЗ 2»): «потеря входа»
    # проверяется **ПЕРЕД** «подозрением». «Подозрение» — это про вендора/сеть, и
    # при плохой сети лечащий лечение ОТКЛАДЫВАЕТ; потеря входа — это ФАКТ (в
    # сторе области нет записи входа), и от сети она не зависит.
    #
    # Старый порядок давал «полузависшее»: сеть плохая ⇒ «подозрение» ⇒ лечение
    # отложено ⇒ десктоп тем временем выпал из логина (auth.json с пустыми
    # records, экран «Create an account or log in to continue») ⇒ «ПОТЕРЯН ВХОД»
    # уже не проверялась ⇒ область оставалась мёртвой, и никто её не залогинил.
    lost = login_lost(area["dir"])
    if lost:
        out["verdict"] = "ПОТЕРЯН ВХОД"
        out["reason"] = lost
        out["tier"] = "T3"
        return out
    # T4 (watchdog очков): расход аккаунта близок к порогу ⇒ меняем аккаунт
    # ДО того, как провайдер откажет. Проверка локальная (счёт по базе
    # рантайма), поэтому она идёт до «подозрения» (T2 — это про вендора/сеть)
    # и не зависит от того, видит ли область интернет.
    low = points_low(area["dir"], area["slug"])
    if low:
        out["verdict"] = "ПОЧТИ БЕЗ ОЧКОВ"
        out["reason"] = low
        out["tier"] = "T4"
        return out
    maybe = silent_failure(area["dir"], install, since)
    if maybe:
        out["verdict"] = "подозрение"
        out["failure"] = maybe[0]
        out["reason"] = maybe[1]
        out["tier"] = "T2"
        return out
    # Токен протух, но аккаунт у области НЕ наш (в профиле нет e-mail) ⇒
    # это «нужен вход владельца в браузере», а не поломка: пул не жжём
    # ([D-217]). Показываем это прямо, а не «жива» (18.11).
    exp = token_expiry_ms(area["dir"])
    if exp and exp < int(time.time() * 1000) and not our_account(area["dir"]):
        out["verdict"] = "нужен вход владельца"
        out["reason"] = ("токен входа протух (до %s), аккаунт не наш — войдите в браузере "
                         "(кнопка «Оживить вход (браузер)»)" % _fmt(exp))
        return out
    out["reason"] = "отказов по очкам не найдено"
    return out


#: Значения `claim_result` вендора (Карман, `lib/minimax/claim.ts`):
#: 1 — «забрали сегодня» (очки начислены), 2 — «уже получено сегодня» (очки
#: НЕ начисляются: claim идемпотентен по суткам).
CLAIM_CLAIMED = 1
CLAIM_ALREADY = 2


def _claim_code(body) -> int | None:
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


def _claim_text(code) -> str:
    """Текст результата claim для журнала: «ok» (ответ разобран) или «?»."""
    return "ok" if code in (CLAIM_CLAIMED, CLAIM_ALREADY) else "?"


def _claim_note(code) -> str:
    """Пояснение к коду claim — чтобы «claim=ok» не читалось как «очки есть»."""
    if code == CLAIM_CLAIMED:
        return " (код 1: забрали сегодня)"
    if code == CLAIM_ALREADY:
        return " (код 2: уже получено сегодня)"
    return ""

# ────────────────────────────────────────────────────────── лечение

def _claim_bonus_full(switch, area_dir: Path) -> tuple:
    """Claim дневного бонуса — подробно: (текст для журнала, код ответа).

    Код ответа — `data.claim_result` (см. `_claim_code`): 1 = «забрали сегодня»
    (очки начислены), 2 = «уже получено сегодня» (очки не начислены).
    """
    rec = (switch.read_store(area_dir).get("records") or {}).get(switch.store_key(area_dir)) or {}
    token = rec.get("accessToken") or ""
    if not token:
        return "claim=?, нет access-токена в сторе", None
    url = "%s/claim?timezone_id=%s" % (switch.PANEL_BASE, switch.SIGNIN_TZ)
    req = urllib.request.Request(
        url,
        headers={"Authorization": "Bearer " + token, "Accept": "application/json"},
        method="POST",
        data=b"",
    )
    try:
        # Напрямую, мимо локального прокси (см. пояснение в minimax-switch.py:
        # 21.11 мёртвый HTTP-порт прокси ронял и этот запрос тоже).
        with switch._open_direct_then_proxy(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
        try:
            body = json.loads(raw) if raw.strip() else {}
        except ValueError:
            body = {}
    except Exception as exc:  # noqa: BLE001
        return "claim=?, claim не прошёл: %s" % exc, None
    code = _claim_code(body)
    # проверка по панели: клетка «сегодня» должна стать «забрано» (status 3)
    status, payload = switch.panel(token)
    cell = switch.today_cell(payload)
    return ("claim=%s%s, панель %s, клетка %s (status %s, очки %s)" % (
        _claim_text(code), _claim_note(code), status, cell.get("day_no"),
        cell.get("status"), cell.get("points"))), code


def claim_bonus(switch, area_dir: Path) -> str:
    """Активировать бонусные очки нового аккаунта (claim).

    Важно: **чтение панели очки не начисляет** — начисляет только `claim`
    (`POST …/signin/claim`). Рантайм обычно забирает бонус сам, когда
    начинает работать под аккаунтом, но не всегда (и не успевает при
    мгновенном рестарте) ⇒ делаем claim явно и проверяем результат по панели.
    Claim идемпотентен по суткам: повтор вернёт «уже получено» без очков.
    """
    return _claim_bonus_full(switch, area_dir)[0]

def _main_remaining(switch, area: dict) -> float | None:
    """Настоящий остаток очков аккаунта (`credit/details`) — или None.

    Через watchdog очков (`minimax-points.py`): там уже есть разбор леджера
    вендора и кэш. Кэш обходим (`force=True`) — нас интересует остаток **сейчас**.
    """
    mod = load_points()
    if not mod:
        return None
    try:
        rec = (switch.read_store(area["dir"]).get("records") or {}).get(
            switch.store_key(area["dir"])) or {}
        email = rec.get("email") or ""
        if not email:
            return None
        value = mod.remaining_points(area["dir"], email, force=True)
        return float(value) if value is not None else None
    except Exception:  # noqa: BLE001 — остаток не узнали ⇒ None
        return None


def _main_extended(switch, area: dict, code) -> bool:
    """Продлён ли **главный десктоп** — по факту, а не по номиналу клетки.

    ⚠️ Живой случай 08.12.2026: «продлён» определялось как «у клетки панели есть
    очки» — а это **номинал** дневного гранта (400/1000), а не остаток. Итог:
    аккаунт с нулевым остатком считался продлённым, полная версия писала
    «аккаунт продлён ⇒ новый аккаунт не беру», а квота не возвращалась.

    Продлённым считаем то, что вендор подтвердил начислением: `claim_result` = 1
    («забрали сегодня»). Код 2 («уже получено сегодня») ⇒ очки **не** начислены
    (claim идемпотентен по суткам). Если код неизвестен — пробуем остаток.
    """
    if code == CLAIM_CLAIMED:
        return True
    if code == CLAIM_ALREADY:
        return False
    rem = _main_remaining(switch, area)
    if rem is None:
        return False
    return rem > 0


def extend_account(switch, area: dict) -> bool:
    """Продлить аккаунт дневным бонусом — вместо нового аккаунта из пула.

    ⚠️ Заказ владельца (05.12.2026): «обслуживал этот десктоп автоматически
    **продлевая аккаунты** минимакса, **меняя их на новые, неиспользованные**»
    ⇒ порядок: сначала продлить (это бесплатно — пул Кармана не тратится),
    и только если продление не вышло — брать следующий аккаунт.

    Claim идемпотентен по суткам: повтор вернёт «уже получено» без очков.
    Продлённым считаем только то, что **подтвердило начисление очков**
    (`claim_result` = 1), а не наличие номинала у клетки панели.
    """
    res, code = _claim_bonus_full(switch, area["dir"])
    ok = False
    try:
        rec = (switch.read_store(area["dir"]).get("records") or {}).get(
            switch.store_key(area["dir"])) or {}
        tok = rec.get("accessToken") or ""
        status, payload = switch.panel(tok) if tok else (0, {})
        cell = switch.today_cell(payload) if payload else {}
        ok = bool(status == 200
                  and switch.claimed(cell)
                  and int(cell.get("points") or 0) > 0)
    except Exception:  # noqa: BLE001 — панель не ответила ⇒ продления нет
        ok = False
    if area.get("slug") == "main":
        # ⚠️ Главный десктоп: номинал клетки — не остаток ⇒ по нему судить нельзя.
        ok = _main_extended(switch, area, code)
    log("%s: продление аккаунта (claim) — %s ⇒ %s" % (
        area["title"], res, "продлён" if ok else "не продлён"))
    if ok:
        # Отказ снят: аккаунт снова с очками. Пометку «последнего лечения»
        # двигаем ⇒ сторож сессий отдаст «Продолжай» ровно один раз.
        _state.setdefault("failure", {}).pop(area["slug"], None)
        _state["last_heal"][area["slug"]] = time.time()
        save_cooldowns()
    return ok

def desktop_running(slug: str) -> bool:
    """Запущен ли сейчас десктоп области.

    ⚠️ 18.11: откат (перезапуск области) открывал окно десктопа, который
    владелец закрыл, потому что в этой области он не работает. Перезапуск
    должен чинить ТОЛЬКО то, что сломано, — поднимать закрытое окно нельзя.

    ⚠️ Главный десктоп (`main`) — не область: он запускается без
    `--user-data-dir`, поэтому по `p-<slug>` его не найти. Проверяем его
    собственным способом (процессы главного окна).
    """
    if slug == "main":
        core = _core()
        if core is None:
            return False
        try:
            return bool(core.main_desktop_running())
        except Exception:  # noqa: BLE001
            return False
    try:
        switch = load_switch()
        return ("p-" + slug) in (switch.running_areas() or set())
    except Exception:  # noqa: BLE001
        return True


def area_process_ids(slug: str) -> list:
    """PID'ы процессов десктопа области (главный + дети) — по её каталогу данных."""
    ps = ["powershell", "-NoProfile", "-Command",
          "(Get-CimInstance Win32_Process -Filter \"Name='MiniMax Code.exe'\" | "
          "Where-Object { $_.CommandLine -like '*minimax-areas\\p-%s\\*' }).ProcessId" % slug]
    try:
        out = subprocess.run(ps, capture_output=True, text=True, errors="replace", timeout=40,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001
        return []
    ids = []
    for line in (out.stdout or "").split():
        if line.strip().isdigit():
            ids.append(int(line.strip()))
    return ids


def wait_area_stopped(slug: str, timeout: int = 30) -> bool:
    """Ушёл ли десктоп области на самом деле (а не только по отчёту скрипта)."""
    deadline = time.time() + timeout
    while True:
        if not area_process_ids(slug):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(2)


def kill_area_processes(slug: str) -> int:
    """Добить дерево процессов десктопа области (главный + дети)."""
    ids = area_process_ids(slug)
    for pid in ids:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, text=True, errors="replace", timeout=90,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return len(ids)


def restart_area(slug: str) -> None:
    """Перезапуск области: стоп → проверка → старт → проверка.

    ⚠️ 23.11, разбор «полузависшего» окна: stop-скрипт **не всегда убивает главный
    процесс** десктопа. Тогда «перезапуск» был фикцией: старый экземпляр оставался
    жив (и висел на экране «Create an account or log in to continue»), а новый
    умирал от single-instance lock — владелец видел окно, которое не вернулось в
    строй. Теперь после каждой команды ПРОВЕРЯЕМ результат:
      - после «стоп» — что процесс действительно ушёл (иначе добиваем дерево);
      - после «старт» — что окно поднялось (иначе «Продолжай» уйдёт в никуда).

    ⚠️ **Главный десктоп** (`main`) — отдельный путь: его нельзя остановить
    скриптом области (у него нет `--user-data-dir` в `.minimax-areas`), и он
    закрывает ОКНО ВЛАДЕЛЬЦА. Поэтому перезапускаем его ядром МиниГена
    (`restart_main_desktop`) и только когда иначе нельзя — когда вход потерян.
    """
    if slug == "main":
        core = _core()
        if core is None:
            log("СЕССИИ: главный десктоп — ядро МиниГена недоступно, перезапуск не делаю")
            return
        try:
            ok = core.restart_main_desktop()
        except Exception as exc:  # noqa: BLE001
            log("СЕССИИ: перезапуск главного десктопа не удался (%s)" % exc)
            return
        log("СЕССИИ: главный десктоп перезапущен (%s)" % ("окно поднялось" if ok else "окно не поднялось"))
        return
    ps = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File"]
    # ⚠️ CREATE_NO_WINDOW обязателен: лечащий идёт отсоединённо (консоли у него
    # нет), а дочерний powershell без этого флага получает свою консоль — на
    # экране мигает окно (23.11). `-WindowStyle Hidden` — только для PowerShell,
    # окно самой консоли всё равно создаётся.
    hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.run(ps + [str(BIN / "mcode-project-stop.ps1"), "-Project", slug],
                   capture_output=True, text=True, errors="replace", timeout=120,
                   creationflags=hidden)
    if not wait_area_stopped(slug, 30):
        n = kill_area_processes(slug)
        log("СЕССИИ: десктоп %s не остановился stop-скриптом — добиваю дерево (%d процессов)" % (
            slug, n))
        if not wait_area_stopped(slug, 20):
            log("СЕССИИ: десктоп %s всё ещё жив — перезапуск не удался, старт не делаю" % slug)
            return
    time.sleep(3)
    subprocess.run(ps + [str(BIN / "mcode-project-start.ps1"), "-Project", slug],
                   capture_output=True, text=True, errors="replace", timeout=180,
                   creationflags=hidden)
    deadline = time.time() + 60
    while time.time() < deadline:
        if area_process_ids(slug):
            return
        time.sleep(2)
    log("СЕССИИ: десктоп %s не поднялся после старта" % slug)


# ⚠️ ПРОМТ КАРМАНА #174 (26.11): здесь раньше жили `broken_subagents`,
# `continue_prompt` и `_continue_once` — лечащий САМ отправлял «Продолжай» в
# сессию (и звал `task_append` за оборванных субагентов). Теперь автомат
# аккаунтов в сессии не пишет: жизнью сессии занимается сторож сессий
# (`minimax-sessionwatch.py`), а он один знает про паспорт нитки и решения
# «Управляющего». Оборванных субагентов поднимает «Управляющий» (task_append) —
# это его работа, а не лечащего.


# ── Зависший ход: «Продолжай» ушёл бы в очередь рантайма ─────────────────────
#
# 18.11 (жалоба владельца): «панель Миниген снова разучилась отправлять слово
# „Продолжай“ поверх очереди запросов — два проекта так и не продолжили сессию
# из-за того, что там в очереди сообщений висел запрос».
#
# Урок усвоен, но решение изменилось (промт КАРМАНА #174, 26.11): лечащий —
# автомат АККАУНТОВ, и в сессии он не пишет ни одного сообщения. Поэтому
# «Продолжай», ожидание свободной сессии, срыв зависшего хода перезапуском
# области и разбор пробного хода уехали в сторож сессий
# (`minimax-sessionwatch.py`). Здесь остались только аккаунты: вход, очки,
# бонус, диагностика отказа.


# ⚠️ ПРОМТ КАРМАНА #174: `session_waits_owner`, `turn_is_delivery`, `stuck_turn`,
# `active_turn_failed` и `preempt_stuck` удалены вместе с «Продолжай»: срывать
# зависший ход перезапуском области — это решение о жизни сессии, а лечащий
# теперь занимается только аккаунтами.


# ⚠️ ПРОМТ КАРМАНА #174: `say_continue` удалена. Лечащий больше **не пишет в
# сессии**: ни «Продолжай», ни команд закрытия, ни новых сессий. Продолжить
# нитку после смены аккаунта — работа **сторожа сессий** (он видит, что
# аккаунт обновлён, и отдаёт сессии «Продолжай» ровно один раз на смену).


# ⚠️ ПРОМТ КАРМАНА #174: `latest_turn`, `turn_after` и `probe_pending` удалены
# вместе с «Продолжай» — разбор пробного хода был частью отправки сообщения
# в сессию. Теперь лечащий не отправляет сообщений, поэтому и разбирать их
# нечего: «проба» осталась только как **собственная служебная сессия**
# диагностики аккаунта (`probe_exhausted`, «ping»).


# ⚠️ ПРОМТ КАРМАНА #174: `probe_pending` удалён (см. выше). Разбор пробного
# хода был частью отправки «Продолжай» в сессию; без сообщений разбирать нечего.


def rotate_local(switch, area: dict) -> tuple:
    """Своя ротация: живой аккаунт из области, где владелец **не работает**.

    ⚠️ Механика входа — **одна** (`minimax-switch.py`): мы её зовём, а не
    переписываем. Это **последний довод**: сначала — пул Кармана.

    Возвращает (ok, описание).
    """
    rotate = getattr(switch, "rotate_from_donor", None)
    if rotate is None:
        return False, ""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            ok, why = rotate(Path(area["dir"]))
    except Exception as exc:  # noqa: BLE001 — чужой сбой — не наш отказ
        return False, "своя ротация не вышла: %s" % exc
    for line in buf.getvalue().strip().splitlines():
        log("%s: %s" % (area["title"], line))
    return bool(ok), str(why or "")


def renew(switch, area: dict, burst: list = None, respect_owner: bool = True) -> tuple:
    """Поставить области новый аккаунт.

    ⚠️ ПРОМТ КАРМАНА #174: это **автомат аккаунтов**. Функция меняет вход
    области (новый access-токен в сторе + бонусные очки) и **ничего не пишет в
    сессии**: ни «Продолжай», ни команд закрытия, ни новых сессий. Работу в
    сессии продолжает сторож сессий (`minimax-sessionwatch.py`) — он видит по
    состоянию лечащего, что аккаунт обновлён, и отдаёт сессии «Продолжай».

    **Общий путь** для автоматического лечения и для кнопки «Новый вход
    (токен)» в панели.

    Смена аккаунта = смена логина. Перезагрузка десктопа при этом **НЕ**
    делается (заказ владельца 19.11, ночь: «убери перезагрузку приложения
    минимакса при смене аккаунта — это не помогает для разморозки залипшего
    чата»): новый access и состояние кладутся в токен-стор области (поколение
    выше, чем у приложения), и рантайм подхватывает их на следующем запросе.

    ⚠️ ИСКЛЮЧЕНИЕ (23.11): если десктоп **без входа** (стор пуст, экран «Create
    an account or log in to continue») — новый токен ему некуда положить. Тогда
    перезапуск НУЖЕН, и за ним обязательно идёт проверка входа
    (`wait_activation`): десктоп должен войти новым аккаунтом. Это и есть лечение
    «из логина вышли, а обратно не зашли».

    Возвращает (ok, описание).
    """
    slug = area["slug"]
    last = _state["last_heal"].get(slug, 0)
    gap = time.time() - last
    # ⚠️ Состояние входа запоминаем ДО установки нового токена (23.11): после
    # установки стор непуст и app-state записан «authenticated» ⇒ проверка
    # «десктоп без входа» уже ничего не видит, а десктоп при этом может
    # продолжать показывать экран «Create an account or log in to continue».
    was_logged_out = bool(login_lost(area["dir"]))
    # ⚠️ **Ручная правка владельца** (07.12.2026): владелец сам меняет аккаунт
    # главного десктопа. Тогда демон не меняет вход и не перезапускает десктоп
    # (иначе две правки накладываются и работа встаёт).
    # ⚠️ `respect_owner=False` — команда владельца («Новый вход (токен)» в
    # панели): там уступка не нужна, владелец позвал сам.
    manual, manual_age = (False, 0) if not respect_owner else owner_changed_recently(area)
    if manual:
        log("%s: владелец сменил вход вручную (%d с назад) — вход не трогаю, "
            "десктоп не перезапускаю" % (area["title"], manual_age))
        return False, "владелец сменил вход вручную — уступаю"
    # ⚠️ **Лок смены входа** (развод с лайт-версией): критическая секция «взяли
    # аккаунт → поставили» — общая с лайт-версией. Лок не даёт двум версиям
    # писать в стор одновременно (две копии авторизации делят одноразовый
    # refresh и ломают друг друга).
    with account_switch_lock() as got_lock:
        if not got_lock:
            log("%s: лок смены входа занят (другая версия МиниГена меняет вход) — "
                "пропускаю" % area["title"])
            return False, "лок смены входа занят другой версией МиниГена"
        rc, why = pull_account(switch, area)
    if rc != 0:
        # ⚠️ Пул не дал ⇒ **своя ротация**: живой аккаунт из области, где
        # владелец **не работает**. Это последний довод, но он **спасает
        # работу**, когда пула нет (живой случай 05.12: очки кончились ночью,
        # пул был недоступен — и работа встала намертво).
        rot_ok, rot_why = rotate_local(switch, area)
        if rot_ok:
            rc, why = 0, rot_why
        else:
            log("%s: %s — ждём, повторов не гоним" % (area["title"], why))
            core = _core()
            if core is not None:
                try:
                    core.report("warn", "heal", "%s: %s — ждём, повторов не гоним"
                                % (area["title"], why))
                except Exception:  # noqa: BLE001
                    pass
            return False, why
    log("%s: аккаунт получен (%s)" % (area["title"], why))
    core = _core()
    if core is not None:
        try:
            core.report("info", "heal", "%s: аккаунт получен (%s)" % (area["title"], why))
        except Exception:  # noqa: BLE001
            pass
    _state["pulls"].setdefault(slug, []).append(time.time())
    _state["pulls"][slug] = [t for t in _state["pulls"][slug] if time.time() - t < 86400]
    # Счётчик «активационной лавины»: 5+ аккаунтов на проект за 3 минуты ⇒
    # аларм и остановка (проверка выше).
    now_b = time.time()
    window = [t for t in (_state.get("burst") or {}).get(slug, []) if now_b - t < BURST_WINDOW]
    _state.setdefault("burst", {})[slug] = window + [now_b]

    _state["last_heal"][slug] = time.time()
    # Отказ, ради которого лечили, снят: новый аккаунт поставлен, старый
    # отказ больше не должен висеть в памяти (иначе область «застрянет» на
    # вердикте «ОТКАЗ ПО ОЧКАМ»).
    _state.setdefault("failure", {}).pop(slug, None)
    # Простоя больше нет ⇒ снимаем его запись (в отчёте цикла простоя не будет).
    _state.setdefault("idle", {}).pop(slug, None)
    if last and gap < 900:
        log("%s: прошлый аккаунт прожил всего %d мин — активность тяжёлая, "
            "пул Кармана горит быстро" % (area["title"], int(gap // 60)))
    # Помним, какое поколение токена поставили и когда: это точный якорь
    # «текущего аккаунта» (profile.json переписывает сам десктоп при входе).
    _state["install"][slug] = {"generation": store_generation(area["dir"]),
                                "at": int(time.time() * 1000),
                                "account": current_account(area["dir"])}
    save_cooldowns()

    # ⚠️ **Сигнал смены аккаунта** (заказ владельца 10.12.2026, 14:18): очки
    # есть — нитки, упавшие по 50110 или по «managed OAuth bearer is not
    # synced», надо поднимать **сразу**, а не на ближайшем проходе автопилота
    # (раз в 30 минут) ⇒ иначе работа простаивает, а пул очков расходуется
    # неравномерно.
    #
    # ⚠️ Смена аккаунта **уже состоялась** ⇒ сбой отправки не должен её
    # ломать: ошибка гасится внутри, в журнал пишется причина.
    notify_account_switch(area,
                          generation=int(_state["install"][slug]["generation"] or 0),
                          switched_at_ms=int(_state["install"][slug]["at"] or 0),
                          account=str(_state["install"][slug]["account"] or ""))

    # Бонусные очки нового аккаунта — до «Продолжай», чтобы агент начал
    # работать уже с очками (claim идемпотентен по суткам).
    res = claim_bonus(switch, area["dir"])
    log("%s: бонусные очки — %s" % (area["title"], res))

    # Смена аккаунта = СМЕНА ЛОГИНА. Перезагрузки десктопа НЕТ.
    #
    # Заказ владельца 19.11 (ночь): «убери перезагрузку приложения минимакса при смене
    # аккаунта — это не помогает для разморозки залипшего чата, я нашёл другой способ его
    # разморозки, вручную». Значит — как 18.11: новый access и состояние кладутся в
    # токен-стор области (поколение выше, чем у приложения), и рантайм подхватывает их на
    # следующем запросе. Интерфейс может остаться в старой сессии — залипший чат
    # размораживает владелец, руками; лишний рестарт области тут не помогает.
    #
    # ⚠️ ИСКЛЮЧЕНИЕ (23.11): если десктоп **без входа** (стор пуст, экран «Create an
    # account or log in to continue») — новый токен ему некуда положить, и «Продолжай»
    # уйдёт в пустоту. Вот тут перезапуск НУЖЕН: десктоп должен войти новым
    # аккаунтом. И это ровно тот случай, который владелец видел как «из логина вышли,
    # а обратно не зашли» (область «Матрица РМЗ 2», 23.11 09:40).
    lost = login_lost(area["dir"])
    if was_logged_out or lost:
        why_lost = lost or "десктоп был без входа"
        log("%s: десктоп без входа (%s) — перезапускаю, чтобы он вошёл новым аккаунтом" % (
            area["title"], why_lost))
        if desktop_running(slug):
            restart_area(slug)
            ok, _at, why = wait_activation(area)
            if not ok:
                log("%s: после перезапуска вход НЕ подтверждён — %s (область останется "
                    "на экране входа; нужен вход владельца или новый аккаунт)" % (
                        area["title"], why))
                return False, "вход не подтверждён: %s" % why
            log("%s: вход подтверждён после перезапуска" % area["title"])
        else:
            log("%s: десктоп не запущен — окно не открываем; когда владелец запустит "
                "область, она войдёт новым входом" % area["title"])
    _state["activated"][slug] = int(time.time() * 1000)
    save_cooldowns()
    # ⚠️ ПРОМТ КАРМАНА #174: дальше — **ни одного сообщения в сессию**. Лечащий
    # сменил аккаунт (новый токен в сторе + бонусные очки) — этого достаточно:
    # рантайм подхватывает новый токен на следующем запросе. Продолжить работу
    # в сессии — дело **сторожа сессий**: он видит, что аккаунт обновлён, и
    # отдаёт сессии «Продолжай» ровно один раз на смену аккаунта.
    core = _core()
    if core is not None:
        try:
            core.report("info", "heal", "%s: аккаунт обновлён, сессии не тронуты — "
                        "нитку продолжит сторож сессий" % area["title"])
        except Exception:  # noqa: BLE001
            pass
    log("%s: аккаунт обновлён — в сессии ничего не писали (продолжит сторож сессий)"
        % area["title"])
    return True, "аккаунт обновлён, сессии не тронуты — продолжит сторож сессий"


def network_unhealthy() -> str:
    """Сеть сейчас сломана? Тогда «подозрение» лечить нельзя.

    Замер 21.11.2026: прокси-переменные указывали на мёртвый порт `10809`
    (живой — `10808`), и **все** живые проверки падали с «Connection error».
    Лечащий видел это как «возможно, кончились очки» и лез бы лечить аккаунт,
    хотя аккаунт был цел. Теперь перед живой проверкой спрашиваем сетевого
    сторожа: если сеть/прокси сломаны — проверку не делаем и ждём.

    Возвращает описание поломки (пусто — сеть в порядке).
    """
    try:
        state = json.loads((Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web" /
                            "netwatch-state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return ""
    last = state.get("last_run") or {}
    if last.get("stable") and not (last.get("proxy") or {}).get("broken"):
        return ""
    proxy = last.get("proxy") or {}
    dead = proxy.get("dead") or []
    if dead:
        return "прокси-переменные сломаны: %s" % ", ".join(dead[:3])
    if last.get("action") and last.get("action") not in ("всё живо", "нет"):
        return "сеть: %s" % last.get("action")
    if not last:
        return ""
    return "сеть: устойчивый доступ не подтверждён"


def heal(area: dict, switch, force: bool = False) -> bool:
    slug = area["slug"]
    # ⚠️ **Ручная правка владельца** (07.12.2026): если владелец только что
    # сменил аккаунт сам — не трогаем вход и не перезапускаем десктоп. Иначе
    # демон и владелец меняют вход подряд (09.12: демон взял аккаунт у Кармана
    # и перезапустил десктоп сразу после ручной смены — всё встало).
    manual, manual_age = (False, 0) if force else owner_changed_recently(area)
    if manual:
        note = ("владелец сменил вход вручную (%d с назад) — не трогаю вход "
                "и не перезапускаю десктоп" % manual_age)
        if _state.get("pause_notice", {}).get("owner_%s" % slug) != note:
            _state.setdefault("pause_notice", {})["owner_%s" % slug] = note
            save_cooldowns()
            log("%s: %s" % (area["title"], note))
        return False
    # Сначала — есть ли что лечить. Иначе в журнал идёт «пропуск — кулдаун»
    # даже для исправной области, и это выглядит как «автоматика пропустила».
    diag = diagnose(area)
    if diag["verdict"] not in ("ОТКАЗ ПО ОЧКАМ", "ПОТЕРЯН ВХОД", "ПОЧТИ БЕЗ ОЧКОВ", "подозрение"):
        # Молчим, если ничего не изменилось: при паузе 15 с иначе журнал
        # забьётся одинаковыми строками и спрячет важное.
        prev = _last_verdict.get(slug)
        _last_verdict[slug] = diag["verdict"]
        if force or prev != diag["verdict"]:
            if diag["verdict"] == "нужен вход владельца":
                log("%s: %s" % (area["title"], diag["reason"]))
            else:
                log("%s: лечить нечего (%s)" % (area["title"], diag["reason"]))
        if _state.get("idle", {}).pop(slug, None) is not None:
            save_cooldowns()
        return False
    _last_verdict[slug] = diag["verdict"]

    # ── Аларм на «активационную лавину» ───────────────────────────────────────
    # Решение владельца 17.11: лимитов на выдачу НЕ вводим (нечего ждать
    # столько), но если на один проект за 3 минуты активируются 5+ аккаунтов —
    # это признак, что что-то пошло не так ⇒ активацию останавливаем и
    # предупреждаем оператора (в панели — всплывающее окно).
    now = time.time()
    bo = _state["backoff"].get(slug) or {}
    if not force and float(bo.get("until") or 0) > now:
        # Не спамим: «пауза до …» пишем только когда пауза ИЗМЕНИЛАСЬ (конец
        # сдвинулся или сменилась причина). Иначе журнал забивается одной
        # строкой каждые 10 секунд (18.11 — 1000+ таких строк за ночь).
        until = int(float(bo["until"]) * 1000)
        if _state.get("pause_notice", {}).get(slug) != until:
            _state.setdefault("pause_notice", {})[slug] = until
            save_cooldowns()
            log("%s: пауза до %s (%s)" % (
                area["title"], _fmt(until), bo.get("why", "ожидание")))
        return False
    burst = [t for t in (_state.get("burst") or {}).get(slug, []) if now - t < BURST_WINDOW]
    if len(burst) >= BURST_LIMIT and not force:
        text = ("%s: за %d минут активировано %d аккаунтов — активация ОСТАНОВЛЕНА, "
                "разберись, что происходит" % (area["title"], BURST_WINDOW // 60, len(burst) + 1))
        _state["backoff"][slug] = {"until": now + POOL_EMPTY_BACKOFF,
                                    "why": "аларм: активационная лавина"}
        _state["alarm"] = {"slug": slug, "area": area["title"], "text": text,
                           "at": int(now * 1000)}
        save_cooldowns()
        log("АЛАРМ: %s" % text)
        return False

    last = _state["last_heal"].get(slug, 0)
    gap = time.time() - last
    if not force and gap < COOLDOWN:
        # Отказ **новее** нашего последнего лечения ⇒ тот аккаунт, который мы
        # поставили, уже мёртв, и ждать кулдаун нельзя: область стоит. Именно
        # это случилось 17.11 с Мозгом: в 11:00 мы вылечили его (id=30), тот
        # аккаунт сдох за 5 минут, и ещё 25 минут лечащий молчал «кулдаун».
        fresh = (diag["verdict"] == "ПОТЕРЯН ВХОД") or (diag.get("failure", 0) > last * 1000)
        if diag["verdict"] == "ПОЧТИ БЕЗ ОЧКОВ":
            # ⚠️ T4 (watchdog): «почти без очков» — это про ТЕКУЩИЙ аккаунт.
            # Если его поставили ПОСЛЕ нашего прошлого лечения, кулдаун ждать
            # нельзя: этот аккаунт мы и так уже сожгли, следующий надо брать
            # сейчас. Если аккаунт старый (поставлен до лечения) — расход мог
            # набежать и до него, и кулдаун остаётся в силе.
            inst = points_installed_at(area["dir"], area["slug"])
            fresh = bool(inst and inst > last * 1000)
        if diag["verdict"] == "ОТКАЗ ПО ОЧКАМ" and not fresh:
            # ⚠️ 07.12.2026, жалоба владельца: «опять закончились очки на основном
            # десктопе, и МиниГен его не переактивировал». Отказ по очкам записан
            # ДО нашего последнего лечения ⇒ вердикт может быть УСТАРЕВШИМ (нить
            # умерла на старом аккаунте). Раньше это означало «жди кулдаун 30 минут»
            # — и область всё это время стояла. Теперь: живая проверка текущего
            # аккаунта; очки действительно кончились ⇒ лечим СЕЙЧАС; очки есть ⇒
            # отказ был устаревшим, не лечим и не жжём аккаунт.
            last_probe = _state["probe"].get(slug, 0)
            if time.time() - last_probe < PROBE_COOLDOWN:
                # ⚠️ Не засоряем журнал: одну и ту же причину пишем только раз
                # за окно PROBE_COOLDOWN (иначе — строка каждые 10 секунд).
                note_key = "probe_note_%s" % slug
                note = "отказ по очкам записан до нашего лечения — живая проверка уже шла, жду следующей"
                if _state.get("pause_notice", {}).get(note_key) != note:
                    _state.setdefault("pause_notice", {})[note_key] = note
                    save_cooldowns()
                    log("%s: %s" % (area["title"], note))
                return False
            _state["probe"][slug] = time.time()
            save_cooldowns()
            verdict_live, why_live = probe_exhausted(area["dir"], area.get("folder", ""))
            log("%s: живая проверка после отказа по очкам: %s (%s)" % (
                area["title"], verdict_live, why_live))
            if verdict_live == "да":
                fresh = True
                gap = max(gap, EARLY_REHEAL_GAP)
            elif verdict_live == "нет":
                log("%s: очки на месте — отказ был устаревшим, не лечу" % area["title"])
                return False
            else:
                log("%s: живая проверка неясно (%s) — аккаунт не жгу, жду кулдаун" % (
                    area["title"], why_live))
                return False
        if not (fresh and gap >= EARLY_REHEAL_GAP):
            log("%s: пропуск — кулдаун (лечили %d с назад, осталось %d с; вердикт: %s)" % (
                area["title"], int(gap), int(COOLDOWN - gap), diag["verdict"]))
            # ⚠️ **Тихий простой**: область стоит, а лечащий по делу ничего не
            # может сделать. Фиксируем это отдельной строкой и в состоянии —
            # иначе «десктоп стоит, а в журнале всё спокойно».
            note_idle(area, diag["verdict"], "ждём кулдаун %d с" % int(COOLDOWN - gap))
            return False
        log("%s: лечу РАНЬШЕ СРОКА — аккаунт, который поставили, уже негоден "
            "(прошло %d с), ждать кулдаун значит держать область мёртвой" % (
                area["title"], int(gap)))

    if diag["verdict"] == "подозрение" and not force:
        # ⚠️ Сеть сломана ⇒ «подозрение» может быть не про аккаунт, а про
        # прокси (21.11: все живые проверки падали с «Connection error» из-за
        # мёртвого порта 10809). Спрашиваем сетевого сторожа и ждём.
        net_problem = network_unhealthy()
        if net_problem:
            log("%s: подозрение, но сеть не в порядке (%s) — живую проверку не делаю, "
                "лечение откладываю" % (area["title"], net_problem))
            return False
        # Живая проверка стоит реального хода — при паузе 15 с её нельзя
        # делать каждый проход, иначе сама проверка станет источником нагрузки.
        last_probe = _state["probe"].get(slug, 0)
        if time.time() - last_probe < PROBE_COOLDOWN:
            log("%s: подозрение, но живую проверку делали %d с назад — не повторяю" % (
                area["title"], int(time.time() - last_probe)))
            return False
        _state["probe"][slug] = time.time()
        save_cooldowns()
        verdict, why = probe_exhausted(area["dir"], area.get("folder", ""))
        log("%s: проверка вживую — %s (%s)" % (area["title"], verdict, why))
        if verdict != "да":
            log("%s: подтверждения отказа по очкам нет — не лечу" % area["title"])
            return False
        diag["verdict"] = "ОТКАЗ ПО ОЧКАМ"

    if diag["verdict"] not in ("ОТКАЗ ПО ОЧКАМ", "ПОТЕРЯН ВХОД", "ПОЧТИ БЕЗ ОЧКОВ"):
        log("%s: лечить нечего (%s)" % (area["title"], diag["reason"]))
        return False

    # ⚠️ Сначала **продлить** текущий аккаунт (заказ владельца 05.12.2026:
    # «продлевая аккаунты минимакса, меняя их на новые, неиспользованные»):
    # дневной бонус даёт очки без расхода пула Кармана. Продлилось — новый
    # аккаунт не нужен, нить продолжит сторож сессий.
    # ⚠️ 07.12.2026, жалоба владельца: «очки кончились, а МиниГен не переактивировал;
    # есть живые свежие аккаунты». При ПОЛНОМ отказе по очкам сначала берём СВЕЖИЙ
    # аккаунт у Кармана. Раньше первым шёл claim (дневной бонус) — но он идемпотентен
    # по суткам: у аккаунта, который бонус уже собрал, он НИЧЕГО не даёт, область
    # оставалась мёртвой, а пул Кармана зря не тратился. Продление (claim) теперь —
    # запасной путь, если свежих аккаунтов нет. Для «почти без очков» (аккаунт ещё
    # жив, расход близок к порогу) порядок прежний: сначала claim.
    if diag["verdict"] == "ОТКАЗ ПО ОЧКАМ":
        ok, why = renew(switch, area, burst)
        if ok:
            _state["probe"].pop(slug, None)
            save_cooldowns()
            return True
        log("%s: свежий аккаунт не взят (%s) — пробую продлить текущий (claim)" % (
            area["title"], why))
        if extend_account(switch, area):
            log("%s: аккаунт продлён (claim) — новый аккаунт не беру" % area["title"])
            return False
        return False
    if diag["verdict"] == "ПОЧТИ БЕЗ ОЧКОВ":
        if extend_account(switch, area):
            log("%s: аккаунт продлён (claim) — новый аккаунт не беру" % area["title"])
            return False

    log("%s: %s (%s) — беру следующий аккаунт у Кармана" % (
        area["title"], diag["verdict"], diag["reason"]))
    ok, _why = renew(switch, area, burst)
    return ok

# ────────────────────────────────────────────────────────── режимы

def show_status() -> int:
    areas = all_areas()
    core = _core()
    # ⚠️ Тот же список, что и у лечения (`core.running_areas()`): одна
    # механика — одна правда (промт КАРМАНА #283).
    running = (core.running_areas() if core is not None else set()) or set()
    print("МиниГен — авто-лечение: %s" % mtime.fmt_now("%d.%m.%Y %H:%M:%S"))
    print("%-13s %-9s %-8s %-13s %-13s %s" % (
        "область", "присмотр", "аккаунт", "установлен", "последний отказ", "вердикт"))
    for area in areas:
        watch = "автомат" if area["autoheal"] else "вручную"
        # Незапущенные области лечащий НЕ смотрит (замечание владельца 18.11):
        # вердикт у них был бы враньём — показываем, что они вне присмотра.
        if area["dir"].name not in running:
            print("%-13s %-9s %-8s %-13s %-13s %s" % (
                area["title"], watch,
                "есть" if area["dir"].is_dir() else "—",
                "—", "—", "не запущена — не смотрим"))
            continue
        diag = diagnose(area)
        print("%-13s %-9s %-8s %-13s %-13s %s" % (
            area["title"], watch,
            "есть" if area["dir"].is_dir() else "—",
            _fmt(diag["install"]), _fmt(diag["failure"]),
            diag["verdict"] if diag["verdict"] != "жива" else "жива — отказов нет"))
    print()
    for area in areas:
        last = _state["last_heal"].get(area["slug"], 0)
        if last:
            left = max(0, int(COOLDOWN - (time.time() - last)))
            print("  %s: лечили %s, кулдаун ещё %s с" % (
                area["title"], _fmt(int(last * 1000)), left))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="МиниГен: авто-лечение областей MiniMax")
    ap.add_argument("--once", action="store_true", help="один проход и выход")
    ap.add_argument("--dry-run", action="store_true", help="только диагностика, ничего не лечить")
    ap.add_argument("--status", action="store_true", help="показать состояние областей и выйти")
    ap.add_argument("--force", action="store_true", help="лечить принудительно (для проверки вручную)")
    ap.add_argument("--interval", type=int, default=0,
                    help="пауза между проходами, сек (0 = FAST_INTERVAL)")
    ap.add_argument("--area", default="",
                    help="вылечить ТОЛЬКО эту область по команде владельца "
                         "(кнопка «Новый вход (токен)» в панели): тот же путь, "
                         "что и автоматическое лечение, но без диагностики и кулдауна")
    args = ap.parse_args()

    switch = load_switch()
    load_cooldowns()
    seed_install_accounts()

    if args.status:
        return show_status()

    areas = healable_areas()
    log("МиниГен-автолечение: областей под присмотром %d (%s)" % (
        len(areas), ", ".join(a["slug"] for a in areas) or "—"))

    while True:
        # Конфиг перечитываем на каждом проходе: переключатель
        # «Автомат / Вручную» в панели меняет поле `autoheal` на ходу.
        if args.area:
            # Ручная команда владельца («Новый вход (токен)» в панели):
            # лечим ТОЛЬКО эту область и НЕ по расписанию, даже если её
            # десктоп не запущен (владелец позвал — значит, он в ней работает).
            areas = [a for a in all_areas() if a["slug"] == args.area]
            if not areas:
                log("область %s не найдена в конфиге" % args.area)
                return 1
        else:
            areas = healable_areas()
        now = time.time()
        for area in areas:
            if not area["dir"].is_dir():
                continue
            # Своё расписание у каждой области: живая проверяется каждые
            # FAST_INTERVAL секунд, а только что вылеченная — не раньше чем
            # через HEAL_QUIET (3 минуты): сразу после лечения ловить нечего.
            due = _next_check.get(area["slug"], 0)
            if now < due:
                continue
            _next_check[area["slug"]] = time.time() + FAST_INTERVAL
            if args.dry_run:
                try:
                    diag = diagnose(area)
                    log("%s: %s — %s" % (area["title"], diag["verdict"], diag["reason"]))
                except Exception as exc:  # noqa: BLE001
                    log("%s: диагностика не удалась: %s" % (area["title"], exc))
                continue
            try:
                if args.area:
                    # Ручное лечение: тот же путь, что и автоматическое, но
                    # без диагностики и кулдауна (владелец позвал сам).
                    log("%s: ручное лечение по команде владельца" % area["title"])
                    ok, why = renew(switch, area, respect_owner=False)
                    log("%s: %s" % (area["title"], why))
                    _next_check[area["slug"]] = time.time() + HEAL_QUIET
                    continue
                # diagnose() внутри heal() — второй раз не читаем: проверка
                # локальная, но при короткой паузе лишние чтения не нужны.
                healed = heal(area, switch, force=args.force)
            except Exception as exc:  # noqa: BLE001
                log("%s: лечение сорвалось: %s" % (area["title"], exc))
                continue
            if healed:
                _next_check[area["slug"]] = time.time() + HEAL_QUIET
        if args.once or args.dry_run:
            break
        time.sleep(max(5, args.interval if args.interval else FAST_INTERVAL))
    return 0


if __name__ == "__main__":
    sys.exit(main())
