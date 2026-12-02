# -*- coding: utf-8 -*-
"""ТИК-ТАК — круглосуточный планировщик работы агентов (решение D-274).

Заказ владельца (01.12.2026): отдельная служба в программе «МиниГен», которая
будит агентов по расписанию (у каждой цели свой интервал: 5 мин, 10 мин, час,
сутки) и сама следит за собой.

Откуда взято. Источник истины — внешний планировщик смены
`brain_matrica/.claude/scripts/wake_scheduler.py`. Поведение перенесено
**дословно**: кого будить (по вердикту сторожа сессий), тихие часы, лимит
вызовов в час, джиттер, состояние-файл, пульс-heartbeat, журнал с ротацией и
самопроверка (перенесена вместе с кодом и остаётся зелёной).

Что поменялось **по существу** (и почему это не ломает поведение):

- **доставка** — не отдельный процесс сторожа, а **тот же модуль**, что уже
  работает в программе (`minimax-sessionwatch.py`): одна реализация (правило
  репозитория), а не две копии правил;
- **цели и настройки** — в настройках программы (`settings.json`), а не в
  отдельном JSON-файле рядом со скриптом;
- **журнал тиков** — в локальной базе программы (`minigen.db`) **новым видом**
  (`kind`), а не новой таблицей: так требует канон репозитория (промт #92);
- **адаптация к нагрузке** — добавлена сверху: служба смотрит загрузку машины
  и остаток свободных мест и снижает частоту и число целей, когда машина
  занята. Пороги — в настройках.

⚠️ **Встроенный шидуллер MiniMax не трогаем** (решение D-274): его снимают
только после того, как ТИК-ТАК заработает и владелец его включит.

Зависимостей нет — только стандартная библиотека (как и было).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

__version__ = "1.0.0"

#: Вердикты сторожа, при которых агента БУДИМ (свободен и ждёт).
WAKE_VERDICTS = (
    "готова",
    "ход завис",
    "брошена",
    "есть оборванные субагентов",
    "управляющий",
)

#: Вердикты, при которых НЕ будим (и почему) — для отчёта.
SKIP_VERDICTS = {
    "работает": "ход идёт — трогать нельзя",
    "ждёт владельца": "последнее сообщение — вопрос владельцу",
    "ошибка": "ход упал — это работа лечащего",
    "вендор недоступен": "вендор недоступен — ждём восстановления",
    "смена аккаунта": "ход прерван сменой входа — ждём лечащего",
    "кончились очки": "отказ провайдера по очкам — это лечащий",
    "проба": "служебная сессия-проба",
    "скомпактилась": "рантайм сжал контекст — нужна ротация, не будильник",
    "контекст заполнен": "контекст полон — нужна ротация, не будильник",
}

INTERVAL_RE = re.compile(r"^\s*(\d+)\s*([smhd])\s*$", re.IGNORECASE)
INTERVAL_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}

#: Через сколько повторить, если разбудить не вышло (или пора, но пора рано).
RETRY_SEC = 300

# ─────────────────────────────────────────────────────────── настройки программы
#
#: Ключи в настройках программы (`settings.json`). Всё, что здесь перечислено,
#: обязано быть в `DEFAULT_SETTINGS` (`minigen_state.py`) — иначе `write_settings`
#: эти ключи отбросит (правило: настройки пишутся только известными ключами).
SETTING_ENABLED = "tickEnabled"
SETTING_INTERVAL = "tickIntervalSec"
SETTING_TARGETS = "tickTargets"
SETTING_ADAPTIVE = "tickAdaptive"
SETTING_CPU_HIGH = "tickCpuHigh"
SETTING_RAM_LOW = "tickRamLowMb"
SETTING_MIN_FREE = "tickMinFreePlaces"

#: Настройки, которые можно править из окна и из инструментов нейросети.
SETTING_KEYS = (
    SETTING_ENABLED, SETTING_INTERVAL, SETTING_TARGETS, SETTING_ADAPTIVE,
    SETTING_CPU_HIGH, SETTING_RAM_LOW, SETTING_MIN_FREE,
)

# ──────────────────────────────────────────────────────────────── файлы службы
#
#: Дом программы на машине: `%LOCALAPPDATA%\\minigen-gui`.
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
#: Состояние: когда последний раз будили, сколько раз, что вышло.
STATE_FILE = LOCAL / "tick-state.json"
#: Журнал службы (с ротацией).
LOG_FILE = LOCAL / "tick.log"
#: Пульс (heartbeat): служба жива — если пульс свежий.
HEARTBEAT_FILE = LOCAL / "tick-heartbeat.json"

#: Блокировка будильника: **один** будильник на машину.
#:
#: ⚠️ Зачем (живой случай 01.12, 03:00): программа поднимает мост в двух
#: экземплярах — **окно** (stdio) и **фоновый режим** (`--daemon`, автозапуск
#: при входе в Windows). Оба создают `Bridge`, а значит — оба поднимают службу
#: ТИК-ТАК. Без блокировки на машине оказывается **два будильника**: двойные
#: посылки в одну нитку (агент получает «Продолжай» дважды) и два независимых
#: расписания. Заказ владельца 01.12: «давай уже с нового тиктака запустимся» —
#: то есть один будильник вместо двух.
#:
#: Механизм — тот же, что у надзирателя демонов (`minigen_lock`): системная
#: блокировка файла, а не файл-флаг (флаг протухает после падения процесса, а
#: блокировку снимает ОС вместе с процессом).
LOCK_NAME = "tick.lock"
INFO_NAME = "tick.json"

#: Как часто считать «пульс живым» (секунды).
HEARTBEAT_ALIVE_SEC = 300

# ──────────────────────────────────────────────────────────────── адаптация
#
#: Пороги по умолчанию (правятся в настройках программы).
DEFAULT_CPU_HIGH = 85          # % CPU — выше считаем нагрузку высокой
DEFAULT_RAM_LOW_MB = 2048       # свободно меньше — считаем, что памяти мало
DEFAULT_MIN_FREE_PLACES = 1     # свободных мест не больше — флот заполнен

#: Во сколько раз реже будим при одной сработавшей причине.
SLOW_FACTOR = 3
#: Во сколько раз реже будим, когда сработали несколько причин.
QUIET_FACTOR = 6
#: Сколько целей будим за один проход под нагрузкой.
SLOW_MAX_TARGETS = 1

#: Виды данных в базе программы (журнал тиков и накопленный опыт).
KIND_TICK = "tick"
KIND_EXPERIENCE = "tick-experience"


# ─────────────────────────────────────────────────────────────── утилиты

def parse_interval(text: str) -> int:
    """«5m» → 300; «90s», «2h», «1d». Только целые единицы."""
    m = INTERVAL_RE.match(str(text or ""))
    if not m:
        raise ValueError("не понимаю интервал %r (нужно «5m», «2h», «1d»)" % text)
    value, unit = int(m.group(1)), m.group(2).lower()
    if value <= 0:
        raise ValueError("интервал должен быть больше нуля: %r" % text)
    return value * INTERVAL_UNITS[unit]


def parse_quiet_hours(text: str) -> Optional[Tuple[int, int]]:
    """«02:00-06:00» → (120, 360) в минутах от полуночи. None — тихих часов нет.

    Диапазон может переходить через полночь («23:00-07:00»).
    """
    raw = str(text or "").strip()
    if not raw:
        return None
    m = re.match(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$", raw)
    if not m:
        raise ValueError("не понимаю тихие часы %r (нужно «02:00-06:00»)" % text)
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    start = h1 * 60 + m1
    end = h2 * 60 + m2
    if not (0 <= start < 24 * 60 and 0 <= end < 24 * 60):
        raise ValueError("тихие часы вне суток: %r" % text)
    return (start, end)


def in_quiet_hours(window: Optional[Tuple[int, int]], now: Optional[datetime] = None) -> bool:
    """Сейчас «тихие часы»?"""
    if not window:
        return False
    now = now or datetime.now()
    minute = now.hour * 60 + now.minute
    start, end = window
    if start == end:
        return False
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def now_ts() -> float:
    return time.time()


# ────────────────────────────────────────────────────────── блокировка будильника

def lock_path() -> Path:
    """Файл блокировки будильника."""
    return LOCAL / LOCK_NAME


def info_path() -> Path:
    """Подсказка «кто будильник» (pid и откуда запущен)."""
    return LOCAL / INFO_NAME


def alarm_lock():
    """Блокировка «я — будильник на этой машине».

    Её берёт **один** процесс: кто взял — тот и будит агентов. Второй
    экземпляр программы (окно или фоновый режим) её не получает и молчит.

    ⚠️ Блокировку не отпускают до конца жизни процесса: она должна
    пережить и падение, и перезапуск — иначе на секунду появятся два
    будильника.
    """
    import minigen_lock

    return minigen_lock.SupervisorLock(path=lock_path(), info=info_path())


def alarm_owner() -> Dict[str, Any]:
    """Кто сейчас будильник (пусто — будильника нет)."""
    try:
        import minigen_lock

        owner = minigen_lock.read_owner(info_path())
    except Exception:  # noqa: BLE001 — подсказка не главное
        owner = None
    if not owner:
        return {}
    return {"pid": owner.get("pid"), "path": owner.get("path"),
            "alive": bool(owner.get("alive")), "since": owner.get("since")}


def ts_to_local(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%d.%m %H:%M:%S")


def human_interval(sec: int) -> str:
    if sec % 86400 == 0:
        return "%dd" % (sec // 86400)
    if sec % 3600 == 0:
        return "%dh" % (sec // 3600)
    if sec % 60 == 0:
        return "%dm" % (sec // 60)
    return "%ds" % sec


def render_message(template: str, ctx: Dict[str, Any]) -> str:
    """Подставить {имя}, {область}, {сессия}, {вердикт}, {причина}, {время}."""
    safe = {k: str(v) for k, v in ctx.items()}

    def repl(match: "re.Match[str]") -> str:
        key = match.group(1)
        return safe.get(key, match.group(0))

    return re.sub(r"\{([a-zA-Z_а-яА-Я]+)\}", repl, str(template or ""))


# ─────────────────────────────────────────────────────────────── модель

@dataclass
class Target:
    """Одна цель будильника: область + интервал + сообщение."""

    name: str
    area: str
    interval_sec: int
    message: str
    session: str = "auto"
    transport: str = "sessionwatch"
    enabled: bool = True
    quiet_hours: Optional[Tuple[int, int]] = None
    max_per_hour: int = 6
    jitter_sec: int = 20
    force: bool = True
    wake_verdicts: Tuple[str, ...] = WAKE_VERDICTS
    check_verdict: bool = True
    extra: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "Target":
        name = str(raw.get("name") or raw.get("area") or "").strip()
        area = str(raw.get("area") or "").strip()
        if not name:
            raise ValueError("у цели нет имени")
        if not area:
            raise ValueError("у цели %r нет области" % name)
        transport = str(raw.get("transport") or "sessionwatch").strip()
        if transport not in ("sessionwatch", "http", "dryrun"):
            raise ValueError("у цели %r неизвестный транспорт %r" % (name, transport))
        verdicts = raw.get("wake_verdicts")
        if verdicts is None:
            verdicts = list(WAKE_VERDICTS)
        target = cls(
            name=name,
            area=area,
            interval_sec=parse_interval(raw.get("interval") or "10m"),
            message=str(raw.get("message") or "Продолжай: закончи начатое и напиши итоговую сводку."),
            session=str(raw.get("session") or "auto"),
            transport=transport,
            enabled=bool(raw.get("enabled", True)),
            quiet_hours=parse_quiet_hours(raw.get("quiet_hours") or ""),
            max_per_hour=int(raw.get("max_per_hour") or 6),
            jitter_sec=max(0, int(raw.get("jitter_sec") if raw.get("jitter_sec") is not None else 20)),
            force=bool(raw.get("force", True)),
            wake_verdicts=tuple(str(v) for v in verdicts),
            check_verdict=bool(raw.get("check_verdict", True)),
            extra={k: v for k, v in raw.items()
                   if k not in ("name", "area", "interval", "message", "session", "transport",
                                "enabled", "quiet_hours", "max_per_hour", "jitter_sec", "force",
                                "wake_verdicts", "check_verdict")},
        )
        if target.max_per_hour < 1:
            raise ValueError("у цели %r max_per_hour должен быть ≥ 1" % name)
        return target

    def to_dict(self) -> Dict[str, Any]:
        """Цель обратно в словарь (как её хранят настройки программы)."""
        out: Dict[str, Any] = {
            "name": self.name,
            "area": self.area,
            "interval": human_interval(self.interval_sec),
            "message": self.message,
            "session": self.session,
            "transport": self.transport,
            "enabled": self.enabled,
            "max_per_hour": self.max_per_hour,
            "jitter_sec": self.jitter_sec,
            "force": self.force,
            "wake_verdicts": list(self.wake_verdicts),
            "check_verdict": self.check_verdict,
        }
        if self.quiet_hours:
            out["quiet_hours"] = "%02d:%02d-%02d:%02d" % (
                self.quiet_hours[0] // 60, self.quiet_hours[0] % 60,
                self.quiet_hours[1] // 60, self.quiet_hours[1] % 60)
        out.update(self.extra)
        return out

    def view(self) -> Dict[str, Any]:
        """Вид цели для окна и для инструментов нейросети."""
        out = self.to_dict()
        out["intervalSec"] = self.interval_sec
        out["intervalLabel"] = human_interval(self.interval_sec)
        out["quietHours"] = ("%02d:%02d-%02d:%02d" % (
            self.quiet_hours[0] // 60, self.quiet_hours[0] % 60,
            self.quiet_hours[1] // 60, self.quiet_hours[1] % 60)) if self.quiet_hours else ""
        return out


@dataclass
class Config:
    targets: List[Target]
    settings: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_settings(cls, settings: Dict[str, Any]) -> "Config":
        """Цели — из настроек программы (`tickTargets`).

        Пустой список — не ошибка: служба просто ничего не будит, пока цели
        не заведены (в отличие от файлового конфига, где цели обязательны).
        """
        raw_targets = (settings or {}).get(SETTING_TARGETS) or []
        if not isinstance(raw_targets, list):
            raise ValueError("«%s» должен быть списком целей" % SETTING_TARGETS)
        targets = [Target.from_dict(item) for item in raw_targets
                   if isinstance(item, dict)]
        return cls(targets=targets, settings=dict(settings or {}))

    @classmethod
    def load(cls, path: Path) -> "Config":
        """Цели — из файла JSON (как было в исходном планировщике)."""
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError("конфиг должен быть объектом JSON")
        settings = dict(raw.get("settings") or {})
        targets_raw = raw.get("targets")
        if not isinstance(targets_raw, list) or not targets_raw:
            raise ValueError("в конфиге нет ни одной цели (targets)")
        targets = [Target.from_dict(t) for t in targets_raw]
        return cls(targets=targets, settings=settings)

    def setting(self, key: str, default: Any = None) -> Any:
        return self.settings.get(key, default)


# ─────────────────────────────────────────────────────────────── состояние

class State:
    """Файл состояния: когда последний раз будили, сколько раз, что вышло."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data: Dict[str, Any] = {"targets": {}}
        if self.path.is_file():
            try:
                self.data = json.loads(self.path.read_text(encoding="utf-8-sig"))
            except Exception:
                self.data = {"targets": {}}
        self.data.setdefault("targets", {})

    def target(self, name: str) -> Dict[str, Any]:
        return self.data["targets"].setdefault(name, {"sends": [], "next_due": 0.0})

    def due(self, name: str, now: float) -> bool:
        return float(self.target(name).get("next_due") or 0.0) <= now

    def mark_sent(self, name: str, when: float) -> None:
        rec = self.target(name)
        sends = list(rec.get("sends") or [])
        sends.append(when)
        rec["sends"] = [s for s in sends if when - s <= 3600]
        rec["last_send"] = when
        # ⚠️ `next_due` здесь НЕ обнуляем: обнуление означало бы «пора немедленно»
        # ⇒ цель будили бы на каждом проходе (проверка самопроверки это ловила).
        # Следующий срок ставит планировщик (schedule_next) — с интервалом или
        # с короткой повторной попыткой.

    def mark_skipped(self, name: str, when: float, why: str) -> None:
        rec = self.target(name)
        rec["last_skip"] = when
        rec["last_skip_why"] = why

    def schedule_next(self, name: str, when: float, interval: int, jitter: int) -> None:
        rec = self.target(name)
        rec["next_due"] = when + interval + (random.randint(0, jitter) if jitter else 0)

    def sends_last_hour(self, name: str, now: float) -> int:
        sends = self.target(name).get("sends") or []
        return len([s for s in sends if now - s <= 3600])

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(self.path))


# ─────────────────────────────────────────────────────────────── журнал

class Log:
    """Журнал службы: в файл с ротацией.

    ⚠️ В программе stdout — это **канал протокола** моста (JSON-lines), туда
    писать нельзя: окно разобрало бы строку журнала как ответ. Поэтому
    программа всегда создаёт журнал **тихим** (`quiet=True`) — только файл.
    """

    def __init__(self, path: Optional[Path], quiet: bool = False):
        self.quiet = quiet
        import logging
        self._log = logging.getLogger("minigen_tick")
        self._log.setLevel(logging.INFO)
        self._log.handlers = []
        self._log.propagate = False
        fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        if not quiet:
            sh = logging.StreamHandler(sys.stdout)
            sh.setFormatter(fmt)
            self._log.addHandler(sh)
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            fh = RotatingFileHandler(str(path), maxBytes=2 * 1024 * 1024, backupCount=3,
                                    encoding="utf-8")
            fh.setFormatter(fmt)
            self._log.addHandler(fh)

    def info(self, msg: str) -> None:
        self._log.info(msg)

    def warn(self, msg: str) -> None:
        self._log.warning(msg)

    def error(self, msg: str) -> None:
        self._log.error(msg)


# ─────────────────────────────────────────────────────────────── транспорты

class Transport:
    name = "base"

    def send(self, target: Target, session_id: str, text: str,
             session: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        raise NotImplementedError


class DryRunTransport(Transport):
    """Проба: ничего не отправляем, только журнал."""

    name = "dryrun"

    def send(self, target: Target, session_id: str, text: str,
             session: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        return True, "проба: сообщение не отправлялось"


def attempt_tag(target: "Target") -> str:
    """«Ситуация» попытки будильника — чтобы честный повтор проходил.

    ⚠️ Живой случай 02.12.2026 (11:00): будильник отправил команду **один
    раз** — и больше никогда: отпечаток команды (текст + тег ситуации) не
    менялся, а правило промта #184 («повтор одной и той же команды в одной
    сессии невозможен») глушил все следующие попытки («ситуация не
    изменилась»). Каждая попытка будильника — **новая ситуация** ⇒ свой тег:
    по замыслу #184 «другая попытка — другой отпечаток и проходит», а слепой
    повтор по-прежнему блокируется.

    ⚠️ Гранулярность — **минута**: две попытки в одну минуту — это одна и та же
    ситуация (слепой повтор), а попытка в следующую минуту — уже другая.
    """
    stamp = datetime.fromtimestamp(now_ts()).strftime("%d.%m %H:%M")
    return "будильник:%s:%s" % (target.name, stamp)


class SessionwatchTransport(Transport):
    """Доставка через **живого** сторожа сессий — того же модуля, что у программы.

    ⚠️ Раньше (в исходном планировщике) это был отдельный процесс
    `minimax-sessionwatch.py --send`. В программе сторож уже загружен — значит
    одна реализация правил, а не две копии (правило репозитория).
    """

    name = "sessionwatch"

    def __init__(self, watcher: Any, areas: Optional[Dict[str, Any]] = None,
                 timeout: int = 180):
        self.watcher = watcher
        self.areas = areas or {}
        self.timeout = timeout

    def send(self, target: Target, session_id: str, text: str,
             session: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        if self.watcher is None:
            return False, "сторож сессий недоступен"
        area = self.areas.get(target.area) or {}
        sess = dict(session or {})
        sess.setdefault("session_id", session_id)
        try:
            res = self.watcher.send_to_session(area, sess, text, background=True,
                                               force=bool(target.force),
                                               tag=attempt_tag(target))
        except Exception as exc:  # noqa: BLE001 — сеть/рантайм может отвалиться
            return False, "не смог позвать сторож: %s" % exc
        if not isinstance(res, dict):
            return False, "сторож ответил непонятно"
        ok = bool(res.get("ok"))
        why = str(res.get("why") or res.get("error") or "")
        return ok, why[-400:]


class HttpTransport(Transport):
    """Доставка по HTTP — для планировщика, который живёт не на этой машине."""

    name = "http"

    def __init__(self, url: str, token: str = "", timeout: int = 30):
        self.url = url
        self.token = token
        self.timeout = timeout

    def send(self, target: Target, session_id: str, text: str,
             session: Optional[Dict[str, Any]] = None) -> Tuple[bool, str]:
        import urllib.error
        import urllib.request
        payload = json.dumps({
            "area": target.area,
            "session_id": session_id,
            "text": text,
            "target": target.name,
        }, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url, data=payload, method="POST")
        req.add_header("Content-Type", "application/json; charset=utf-8")
        if self.token:
            req.add_header("Authorization", "Bearer %s" % self.token)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = (resp.read() or b"").decode("utf-8", "replace")
                return 200 <= resp.status < 300, body[-400:]
        except urllib.error.HTTPError as exc:
            return False, "HTTP %s: %s" % (exc.code, (exc.read() or b"").decode("utf-8", "replace")[-200:])
        except Exception as exc:  # noqa: BLE001 — сеть может отвалиться как угодно
            return False, "сеть не ответила: %s" % exc


# ─────────────────────────────────────────────────────────────── адаптация

def adaptive_plan(load: Optional[Dict[str, Any]], free_places: int,
                  settings: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Что делать с частотой и числом целей — по нагрузке машины и местам.

    ⚠️ Пороги — **в настройках программы** (их правит владелец), а решения
    (во сколько раз реже, сколько целей за проход) — здесь, как константы:
    они должны быть одинаковыми у всех копий программы.

    Возвращает: `mode`, `factor` (во сколько раз реже), `maxTargets`
    (сколько целей за проход; 0 — без ограничения) и `why` — **словами**,
    чтобы решение было видно в журнале и в окне.
    """
    settings = settings or {}
    cpu_high = int(settings.get(SETTING_CPU_HIGH) or DEFAULT_CPU_HIGH)
    ram_low = int(settings.get(SETTING_RAM_LOW) or DEFAULT_RAM_LOW_MB)
    min_free = int(settings.get(SETTING_MIN_FREE) or DEFAULT_MIN_FREE_PLACES)
    load = load or {}
    cpu = int(load.get("cpu_percent") or 0)
    ram_free = int(load.get("ram_free_mb") or 0)
    free = int(free_places or 0)
    reasons: List[str] = []
    if cpu >= cpu_high:
        reasons.append("высокая загрузка CPU (%d%%)" % cpu)
    if ram_free and ram_free < ram_low:
        reasons.append("мало памяти (свободно %d МБ)" % ram_free)
    if free <= min_free:
        reasons.append("нет свободных мест (%d)" % free)
    base = {"cpu": cpu, "ramFreeMb": ram_free, "free": free,
            "cpuHigh": cpu_high, "ramLowMb": ram_low, "minFreePlaces": min_free}
    if not reasons:
        out = dict(base)
        out.update({"mode": "обычный", "factor": 1, "maxTargets": 0, "why": ""})
        return out
    factor = SLOW_FACTOR if len(reasons) == 1 else QUIET_FACTOR
    out = dict(base)
    out.update({"mode": "осторожный", "factor": factor,
                "maxTargets": SLOW_MAX_TARGETS,
                "why": "частота снижена: %s" % "; ".join(reasons)})
    return out


# ─────────────────────────────────────────────────────────────── планировщик

class Scheduler:
    """Планировщик будильника: обходит цели и будит готовых."""

    def __init__(self, config: Config, state: State, log: Log, dry_run: bool = False,
                 sessions_provider: Optional[Callable[[], List[Dict[str, Any]]]] = None,
                 watcher: Any = None, areas: Optional[Dict[str, Any]] = None,
                 plan: Optional[Dict[str, Any]] = None):
        self.config = config
        self.state = state
        self.log = log
        self.dry_run = dry_run
        self.watch_script = watcher
        self.areas = areas or {}
        self.plan = plan or {"mode": "обычный", "factor": 1, "maxTargets": 0, "why": ""}
        self._sessions_provider = sessions_provider
        self._session_cache: List[Dict[str, Any]] = []
        self._session_cache_at = 0.0

    # ── сессии ──────────────────────────────────────────────────
    def list_sessions(self) -> List[Dict[str, Any]]:
        """Сессии машины: область, сессия, вердикт, причина.

        Источник — **тот же сторож**, что у программы (вердикты читаются его
        модулем), а не отдельный процесс: одна реализация правил.
        """
        if self._sessions_provider is None:
            return []
        if self._session_cache and now_ts() - self._session_cache_at < 30:
            return self._session_cache
        try:
            rows = list(self._sessions_provider() or [])
        except Exception:  # noqa: BLE001 — молчание источника не должно ронять цикл
            return self._session_cache
        self._session_cache = rows
        self._session_cache_at = now_ts()
        return rows

    def session_closed(self, target: Target, session_id: str) -> bool:
        """Закрыта ли сессия «прямо сейчас» — тем же правилом, что и у сторожа (#184).

        ⚠️ Живой случай 02.12.2026 (14:07): meta-сессия Управляющего бывает
        **закрыта** (ход завершён, на неё есть финальный ответ) ⇒ команду в неё
        не отправить, а будильник цеплялся именно за неё ⇒ молчание. Закрытость
        спрашиваем у того же сторожа, который решает, можно ли слать команду.
        """
        watcher = self.watch_script
        area = self.areas.get(target.area) or {}
        if watcher is None or not hasattr(watcher, "session_state"):
            return False
        try:
            state = watcher.session_state(area, session_id)
        except Exception:  # noqa: BLE001 — база рантайма может быть занята
            return False
        return bool((state or {}).get("closed"))

    def resolve_session(self, target: Target) -> Tuple[str, str, str]:
        """Кого будить: (session_id, вердикт, причина). Пустая session_id — будить некого."""
        if target.session and target.session != "auto":
            for row in self.list_sessions():
                if row["session_id"].startswith(target.session):
                    return row["session_id"], row["verdict"], row["reason"]
            return target.session, "", "сессия из конфига не найдена в списке"
        rows = [r for r in self.list_sessions() if r["area"] == target.area]
        if not rows:
            return "", "", "в области %s нет живых сессий" % target.area
        # ⚠️ Живой случай 02.12.2026 (11:00): будильник кормил **не ту** сессию.
        # «Управляющий» в области — это любая беседа агента `mavis` (сторой судит
        # и по `agent_name`), поэтому «первая подходящая» — иногда чужая беседа
        # владельца, а не meta-сессия Управляющего. Теперь — сначала сессия
        # Управляющего области (её помечает мост: `manager_thread`), и только
        # потом — как раньше.
        #
        # ⚠️ Живой случай 02.12.2026 (14:07): такая meta-сессия может быть
        # **закрыта** — тогда команда в неё не уходит (промт #184), а будильник
        # молчал каждые 15 минут и не выбирал живую сессию области. Поэтому
        # **закрытые пропускаем** — берём следующую живую.
        manager_rows = [r for r in rows if r.get("manager_thread")]
        if manager_rows:
            for row in manager_rows:
                if not self.session_closed(target, row["session_id"]):
                    return row["session_id"], row["verdict"], row["reason"]
        # запасной путь — как раньше
        # Сначала — те, кого положено будить; иначе — самая свежая (чтобы понять, что занято).
        for row in rows:
            if row["verdict"] in target.wake_verdicts \
                    and not self.session_closed(target, row["session_id"]):
                return row["session_id"], row["verdict"], row["reason"]
        for row in rows:
            if not self.session_closed(target, row["session_id"]):
                return row["session_id"], row["verdict"], row["reason"]
        return "", "", ("в области %s все сессии закрыты" % target.area)

    # ── отправка ────────────────────────────────────────────────
    def transport_for(self, target: Target) -> Transport:
        if self.dry_run:
            return DryRunTransport()
        if target.transport == "dryrun":
            return DryRunTransport()
        if target.transport == "http":
            url = str(target.extra.get("url") or self.config.setting("http_url") or "")
            token = str(target.extra.get("token") or self.config.setting("http_token") or "")
            if not url:
                return DryRunTransport()
            return HttpTransport(url, token)
        if self.watch_script is None:
            return DryRunTransport()
        return SessionwatchTransport(self.watch_script, self.areas)

    def interval_of(self, target: Target) -> int:
        """Интервал цели с учётом адаптации (при factor=1 — как в исходнике)."""
        factor = max(1, int(self.plan.get("factor") or 1))
        return max(1, int(target.interval_sec) * factor)

    def wake(self, target: Target) -> Tuple[bool, str]:
        now = now_ts()
        if not target.enabled:
            return False, "цель выключена"
        if in_quiet_hours(target.quiet_hours):
            self.retry_soon(target, now, "тихие часы")
            return False, "тихие часы"
        if self.state.sends_last_hour(target.name, now) >= target.max_per_hour:
            self.retry_soon(target, now, "лимит %d/час" % target.max_per_hour)
            return False, "лимит %d/час" % target.max_per_hour
        if not self.state.due(target.name, now):
            return False, "не пора"

        session_id, verdict, reason = self.resolve_session(target)
        if not session_id:
            self.retry_soon(target, now, reason or "некого будить")
            return False, reason or "некого будить"
        if target.check_verdict and verdict and verdict not in target.wake_verdicts:
            why = SKIP_VERDICTS.get(verdict, "вердикт %s" % verdict)
            self.retry_soon(target, now, why)
            return False, why

        text = render_message(target.message, {
            "имя": target.name,
            "область": target.area,
            "сессия": session_id,
            "вердикт": verdict,
            "причина": reason,
            "время": ts_to_local(now),
        })
        session = None
        for row in self.list_sessions():
            if row.get("session_id") == session_id:
                session = row.get("session")
                break
        ok, why = self.transport_for(target).send(target, session_id, text, session)
        if ok:
            self.state.mark_sent(target.name, now)
            self.state.schedule_next(target.name, now, self.interval_of(target),
                                     target.jitter_sec)
            self.log.info("цель %s: разбудил %s (%s) — %s"
                          % (target.name, session_id[:12], verdict, why[:120]))
        else:
            self.state.mark_skipped(target.name, now, why)
            self.retry_soon(target, now, why)
            self.log.warn("цель %s: не разбудил %s — %s" % (target.name, session_id[:12], why[:160]))
        return ok, why

    def retry_soon(self, target: Target, now: float, why: str) -> None:
        """Не получилось — повторить скоро, но не сразу (иначе будет жужжать)."""
        self.state.mark_skipped(target.name, now, why)
        self.state.schedule_next(target.name, now, RETRY_SEC, 0)

    def tick(self) -> Dict[str, Any]:
        """Один проход: обойти цели, разбудить готовых."""
        now = now_ts()
        summary: Dict[str, Any] = {"sent": [], "skipped": [], "errors": 0, "entries": []}
        max_targets = int(self.plan.get("maxTargets") or 0)
        sent_count = 0
        for target in self.config.targets:
            if max_targets and sent_count >= max_targets:
                summary["entries"].append({
                    "at": now, "target": target.name, "area": target.area,
                    "action": "skipped", "why": "ограничение нагрузки: за проход не больше %d целей"
                              % max_targets, "sent": False})
                continue
            try:
                ok, why = self.wake(target)
            except Exception as exc:  # noqa: BLE001 — одна цель не должна ронять цикл
                summary["errors"] += 1
                self.log.error("цель %s: сбой — %s" % (target.name, exc))
                summary["entries"].append({
                    "at": now, "target": target.name, "area": target.area,
                    "action": "error", "why": str(exc), "sent": False})
                continue
            if ok:
                summary["sent"].append(target.name)
                sent_count += 1
                self.state.schedule_next(target.name, now, self.interval_of(target),
                                         target.jitter_sec)
                summary["entries"].append({
                    "at": now, "target": target.name, "area": target.area,
                    "action": "sent", "why": why, "sent": True})
            elif why not in ("не пора", "цель выключена", "тихие часы"):
                summary["skipped"].append((target.name, why))
                summary["entries"].append({
                    "at": now, "target": target.name, "area": target.area,
                    "action": "skipped", "why": why, "sent": False})
            elif why == "не пора":
                pass
        # Цели, которые не пора — тоже планируем (чтобы не «пора» зависло).
        for target in self.config.targets:
            rec = self.state.target(target.name)
            if not rec.get("next_due"):
                self.state.schedule_next(target.name, now, self.interval_of(target),
                                         target.jitter_sec)
        self.state.save()
        summary["plan"] = dict(self.plan)
        return summary

    # ── пульс ───────────────────────────────────────────────────
    def heartbeat(self, path: Optional[Path]) -> None:
        if not path:
            return
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(json.dumps({
                "ts": now_ts(),
                "at": ts_to_local(now_ts()),
                "pid": os.getpid(),
                "version": __version__,
                "targets": [t.name for t in self.config.targets],
            }, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass

    def status(self) -> str:
        now = now_ts()
        lines = ["Планировщик будильника %s — %s" % (__version__, ts_to_local(now)), ""]
        for target in self.config.targets:
            rec = self.state.target(target.name)
            next_due = float(rec.get("next_due") or 0)
            in_s = max(0, int(next_due - now))
            last = rec.get("last_send")
            lines.append(
                "цель %-22s область %-12s интервал %-6s %s"
                % (target.name, target.area, human_interval(target.interval_sec),
                   "выключена" if not target.enabled else "ждёт %d с" % in_s))
            lines.append("    посылок за час: %d/%d · последняя: %s"
                         % (self.state.sends_last_hour(target.name, now), target.max_per_hour,
                            ts_to_local(last) if last else "не было"))
            if rec.get("last_skip_why"):
                lines.append("    последняя пропущенная отправка: %s" % rec["last_skip_why"][:120])
            if target.quiet_hours:
                lines.append("    тихие часы: %02d:%02d-%02d:%02d"
                             % (target.quiet_hours[0] // 60, target.quiet_hours[0] % 60,
                                target.quiet_hours[1] // 60, target.quiet_hours[1] % 60))
        return "\n".join(lines)


# ────────────────────────────────────────────────────── журнал в базе программы

def _db():
    """Модуль базы программы (импорт ленивый — модуль живёт и без базы)."""
    import minigen_db
    return minigen_db


def write_journal(con: Any, entries: List[Dict[str, Any]],
                  plan: Optional[Dict[str, Any]] = None) -> int:
    """Записать проход тика в базу программы — **новым видом** (`kind`).

    ⚠️ Канон репозитория (промт #92): новая возможность программы — новый
    `kind` в общем контейнере, а **не** новая таблица. Старая копия
    программы такой вид не поймёт — но и не потеряет.
    """
    db = _db()
    stamp = int(now_ts() * 1000)
    written = 0
    for index, entry in enumerate(entries or []):
        payload = dict(entry or {})
        if plan:
            payload["plan"] = plan.get("mode")
            if plan.get("why"):
                payload["planWhy"] = plan.get("why")
        try:
            db.put_record(con, KIND_TICK, "%d-%03d" % (stamp, index), payload)
            written += 1
        except Exception:  # noqa: BLE001 — журнал не должен ронять службу
            continue
    return written


def journal_tail(con: Any, limit: int = 40) -> List[Dict[str, Any]]:
    """Последние записи журнала тиков (новые — сверху)."""
    db = _db()
    try:
        records = db.list_records(con, kind=KIND_TICK)
    except Exception:  # noqa: BLE001 — базы может не быть
        return []
    out: List[Dict[str, Any]] = []
    for rec in records[-max(1, int(limit or 40)):]:
        payload = rec.get("payload") or {}
        out.append({
            "key": str(rec.get("key") or ""),
            "at": str(rec.get("updated_at") or rec.get("created_at") or ""),
            "target": str(payload.get("target") or ""),
            "area": str(payload.get("area") or ""),
            "action": str(payload.get("action") or ""),
            "why": str(payload.get("why") or ""),
            "sent": bool(payload.get("sent")),
            "plan": str(payload.get("plan") or ""),
            "planWhy": str(payload.get("planWhy") or ""),
        })
    out.reverse()
    return out


def add_experience(con: Any, text: str, target: str = "", outcome: str = "",
                   at: Optional[float] = None) -> Dict[str, Any]:
    """Запомнить **опыт**: что сработало, а что нет.

    ⚠️ Это не отдельная подсистема памяти, а **место, где опыт копится**:
    запись в базе программы новым видом (`kind`). Накопленный опыт читает
    управляющий агент (инструмент `tick.experience`) и решает по нему, кого
    будить и что писать в промт цели.
    """
    db = _db()
    body = str(text or "").strip()
    if not body:
        return {"ok": False, "error": "пустая заметка"}
    when = float(at if at is not None else now_ts())
    key = "exp-%d-%s" % (int(when * 1000), uuid.uuid4().hex[:6])
    payload = {"text": body[:4000], "target": str(target or ""),
               "outcome": str(outcome or ""), "at": when, "atLabel": ts_to_local(when)}
    db.put_record(con, KIND_EXPERIENCE, key, payload)
    return {"ok": True, "key": key, "at": payload["atLabel"]}


def experience_list(con: Any, limit: int = 50) -> List[Dict[str, Any]]:
    """Накопленный опыт — новые сверху."""
    db = _db()
    try:
        records = db.list_records(con, kind=KIND_EXPERIENCE)
    except Exception:  # noqa: BLE001 — базы может не быть
        return []
    out: List[Dict[str, Any]] = []
    for rec in records[-max(1, int(limit or 50)):]:
        payload = rec.get("payload") or {}
        out.append({
            "key": str(rec.get("key") or ""),
            "at": str(payload.get("atLabel") or rec.get("updated_at") or ""),
            "text": str(payload.get("text") or ""),
            "target": str(payload.get("target") or ""),
            "outcome": str(payload.get("outcome") or ""),
        })
    out.reverse()
    return out


# ──────────────────────────────────────────────────────── состояние службы

def read_heartbeat(path: Optional[Path] = None) -> Dict[str, Any]:
    """Пульс службы (пусто — служба ещё не работала)."""
    path = Path(path or HEARTBEAT_FILE)
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:  # noqa: BLE001 — битый пульс — это «нет пульса»
        return {}


def heartbeat_state(path: Optional[Path] = None,
                    alive_sec: int = HEARTBEAT_ALIVE_SEC) -> Dict[str, Any]:
    """Жив ли планировщик: «жив» / «молчит» / «не работал» — словами."""
    hb = read_heartbeat(path)
    if not hb:
        return {"state": "не работал", "alive": False, "at": "", "ageSeconds": 0,
                "pid": 0, "targets": []}
    try:
        age = now_ts() - float(hb.get("ts") or 0)
    except (TypeError, ValueError):
        age = 0.0
    return {
        "state": "жив" if age < alive_sec else "молчит",
        "alive": age < alive_sec,
        "at": str(hb.get("at") or ""),
        "ageSeconds": int(age),
        "pid": int(hb.get("pid") or 0),
        "targets": list(hb.get("targets") or []),
    }


# ─────────────────────────────────────────────────────────────── самопроверка

def _run_checks() -> List[Tuple[str, bool, str]]:
    """Проверки без живой машины: интервалы, тихие часы, лимит, шаблон, разбор.

    Возвращает список `(имя, прошла ли, подробность)`.
    """
    checks: List[Tuple[str, bool, str]] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))

    check("интервал 5m", parse_interval("5m") == 300)
    check("интервал 2h", parse_interval("2h") == 7200)
    check("интервал 1d", parse_interval("1d") == 86400)
    check("интервал 90s", parse_interval("90s") == 90)
    try:
        parse_interval("пять минут")
        check("интервал мусор отвергнут", False)
    except ValueError:
        check("интервал мусор отвергнут", True)

    check("тихие часы разобраны", parse_quiet_hours("02:00-06:00") == (120, 360))
    check("тихие часы через полночь", parse_quiet_hours("23:00-07:00") == (1380, 420))
    check("в тихих часах", in_quiet_hours((120, 360), datetime(2026, 12, 1, 3, 0)))
    check("вне тихих часов", not in_quiet_hours((120, 360), datetime(2026, 12, 1, 8, 0)))
    check("через полночь — тихо", in_quiet_hours((1380, 420), datetime(2026, 12, 1, 2, 0)))
    check("через полночь — днём не тихо",
          not in_quiet_hours((1380, 420), datetime(2026, 12, 1, 12, 0)))

    msg = render_message("Продолжай: {область}/{сессия} — {вердикт}", {
        "область": "matricarmz", "сессия": "mvs_abc", "вердикт": "готова"})
    check("шаблон подставлен", msg == "Продолжай: matricarmz/mvs_abc — готова", msg)

    t = Target.from_dict({"name": "тест", "area": "matricarmz", "interval": "10m",
                          "message": "Продолжай", "max_per_hour": 2})
    check("цель разобрана", t.interval_sec == 600 and t.enabled and t.force)
    try:
        Target.from_dict({"name": "x", "area": "", "interval": "10m"})
        check("цель без области отвергнута", False)
    except ValueError:
        check("цель без области отвергнута", True)

    st = State(Path(os.environ.get("TEMP", "/tmp")) / "minigen_tick_selftest.json")
    st.data = {"targets": {}}
    now = now_ts()
    st.mark_sent("тест", now)
    check("счётчик посылок за час", st.sends_last_hour("тест", now) == 1)
    st.mark_sent("тест", now - 4000)
    check("старые посылки не считаются", st.sends_last_hour("тест", now) == 1)
    st.schedule_next("тест", now, 600, 0)
    check("после планирования пора только к сроку", not st.due("тест", now))
    check("к сроку пора", st.due("тест", now + 601))
    st.mark_sent("тест", now)
    check("посылка не обнуляет срок", float(st.target("тест").get("next_due") or 0) > now)
    try:
        st.path.unlink()
    except OSError:
        pass
    return checks


def self_test(verbose: bool = True) -> int:
    """Самопроверка планировщика (перенесена из исходного будильника).

    Возвращает 0 — все проверки зелёные, 1 — есть сбои.
    """
    checks = _run_checks()
    fails = [name for name, ok, _ in checks if not ok]
    if verbose:
        print("Самопроверка будильника %s" % __version__)
        for name, ok, detail in checks:
            if ok:
                print("  ок   %s" % name)
            else:
                print("  СБОЙ %s %s" % (name, detail))
        print("проверок: %d, сбоев: %d" % (len(checks), len(fails)))
        print("итог: %s" % ("все проверки зелёные" if not fails
                            else "СБОЕЙ: %s" % ", ".join(fails)))
    return 0 if not fails else 1


def self_test_failures() -> List[str]:
    """Провалившиеся проверки самопроверки (пустой список — всё зелёное)."""
    return [name for name, ok, _ in _run_checks() if not ok]


# ─────────────────────────────────────────────────────────────── main

def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="ТИК-ТАК — планировщик работы агентов")
    ap.add_argument("--self-test", action="store_true", help="самопроверка без машины")
    ap.add_argument("--status", action="store_true", help="отчёт: что запланировано")
    args = ap.parse_args(argv)

    if args.self_test:
        return self_test()

    try:
        import minigen_state as state
    except Exception:  # noqa: BLE001 — модуль живёт и без программы
        state = None
    settings: Dict[str, Any] = {}
    if state is not None:
        try:
            settings = state.read_settings()
        except Exception:  # noqa: BLE001
            settings = {}
    try:
        config = Config.from_settings(settings)
    except Exception as exc:  # noqa: BLE001
        print("цели не прочитаны: %s" % exc)
        return 2
    st = State(STATE_FILE)
    sched = Scheduler(config, st, Log(None, quiet=False))
    if args.status:
        print(sched.status())
        print("\n%s" % heartbeat_state()["state"])
        return 0
    print("ТИК-ТАК: целей %d, включён %s"
          % (len(config.targets), "да" if settings.get(SETTING_ENABLED) else "нет"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
