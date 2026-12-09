# -*- coding: utf-8 -*-
"""Пульс (heartbeat) лайт-версии МиниГена — «всё нормально, не дёргайся».

Заказ владельца (09.12.2026, 23:35, голосовое): *«каждые 5 минут отсылать ему
такое сообщение… если полчаста этот спасательный сторож не получает сообщения о
том, что всё хорошо, тогда он запускается и начинает восстановить…»*.

Что здесь. **Канал пульса** между спасательным восстановителем
(`minigen_lite_rescue.py`) и лайт-версией:

* **отправитель** — восстановитель; он каждые `PULSE_INTERVAL_SEC` (5 минут)
  пишет в журнал лайт-версии строку «пульс: всё нормально, аккаунты работают,
  не дёргайся»;
* **получатель** — лайт-версия; она читает журнал и **подтверждает** получение
  пульса (отдельным файлом-отметкой). Подтверждение и есть «связь жива»;
* **правило 30 минут** — если подтверждения нет 30 минут подряд, связь с
  лайт-версией считается потерянной, и восстановитель поднимает её сам.

⚠️ **Почему подтверждение, а не просто строка в журнале.** Строка в журнале
говорит «пульс ушёл». Подтверждение говорит «пульс **дошёл**» — лайт-версия его
увидела и обработала. Именно «дошёл» и проверяет восстановитель: если лайт
зависла (процесс жив, а код не идёт), пульсы будут уходить в пустоту, и через
30 минут восстановитель это увидит.

⚠️ **Где живёт пульс.** Не в отдельном «чате», а в **общем журнале МиниГена**
(`journal.log` в папке состояния) — том самом, который уже читает панель и
сторож сети. Новый канал не заводим: это тот же журнал, те же правила.

Почему не «отправлять сообщение в чат лайт-МиниГена». У лайт-версии **нет
чата** — это фоновая служба без окна-приёмника (`minigen_lite_daemon.py`).
Единственный канал, который у неё есть и который уже читает оператор, —
журнал. Поэтому «сообщение в лайт-МиниГен» = строка в журнале лайт-версии +
подтверждение получения.

Формат (обе части — в папке состояния `%LOCALAPPDATA%\\mcode-web`):

| файл | кто пишет | что значит |
|---|---|---|
| `minigen-lite.log` | лайт-версия и восстановитель | строка «пульс: …» (сам пульс) |
| `minigen-lite-pulse.json` | лайт-версия | **подтверждение**: «пульс получен в HH:MM» |

Ограничения (железные):

* пульс **не трогает** вход и **не меняет** аккаунт — это только сигнал;
* подтверждение пишет **только** лайт-версия (восстановитель свой файл не
  подделывает — иначе «связь жива» всегда была бы «жива»);
* время — миллисекунды epoch (`int(time.time() * 1000)`), как в остальном
  МиниГене.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

#: Папка состояния — рядом с состоянием остальных сторожей МиниГена.
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web"
#: Журнал лайт-версии (туда же пишется сам пульс).
LITE_LOG_FILE = "minigen-lite.log"
#: Файл-подтверждение: «пульс дошёл до лайт-версии».
PULSE_FILE = "minigen-lite-pulse.json"

#: Как часто восстановитель шлёт пульс (секунды) — 5 минут.
PULSE_INTERVAL_SEC = 300
#: Сколько минут без подтверждения считаем потерей связи — 30 минут.
PULSE_STALE_SEC = 1800

#: Текст пульса — тот самый, что просил владелец.
#:
#: ⚠️ **Без метки «пульс:»**: её добавляет `send_pulse()` ⇒ в журнале строка
#: читается «пульс: всё нормально, …», а не «пульс: пульс: всё нормально, …».
PULSE_TEXT = "всё нормально, аккаунты работают, не дёргайся"
#: Метка строки пульса в журнале (по ней лайт-версия и находит пульс).
PULSE_MARK = "пульс:"
#: Метка подтверждения в журнале (для оператора — видно, что пульс дошёл).
PULSE_ACK_MARK = "пульс принят"

#: Строка пульса в журнале: «[09.12 23:40:01] пульс: всё нормально…».
PULSE_RE = re.compile(r"^\[[^\]]*\]\s*(пульс:.*)$")


def now_ms() -> int:
    """Текущее время в миллисекундах epoch."""
    return int(time.time() * 1000)


def pulse_path(state_dir: Path | None = None) -> Path:
    """Путь к файлу-подтверждению."""
    folder = Path(state_dir) if state_dir else STATE_DIR
    return folder / PULSE_FILE


def log_path(state_dir: Path | None = None) -> Path:
    """Путь к журналу лайт-версии."""
    folder = Path(state_dir) if state_dir else STATE_DIR
    return folder / LITE_LOG_FILE


def fmt_stamp(ms: int | None = None) -> str:
    """Метка времени в формате журнала лайт-версии: «09.12 23:40:01»."""
    stamp = time.localtime((int(ms) if ms else now_ms()) / 1000.0)
    return "%02d.%02d %02d:%02d:%02d" % (stamp.tm_mday, stamp.tm_mon,
                                         stamp.tm_hour, stamp.tm_min,
                                         stamp.tm_sec)


def append_pulse_log(msg: str, state_dir: Path | None = None) -> None:
    """Дописать строку в журнал лайт-версии (пульс уходит туда)."""
    path = log_path(state_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (fmt_stamp(), msg))
    except OSError:
        pass


def send_pulse(text: str = PULSE_TEXT,
               state_dir: Path | None = None) -> dict:
    """Отправить пульс: строка в журнал лайт-версии.

    Это **отправитель** канала. Подтверждения он не пишет — это право
    лайт-версии (иначе «связь жива» была бы всегда «жива»).
    """
    msg = "%s %s" % (PULSE_MARK, text)
    append_pulse_log(msg, state_dir)
    return {"ok": True, "sent_at_ms": now_ms(), "text": msg}


def write_ack(note: str = "", state_dir: Path | None = None,
              pid: int = 0) -> dict:
    """Записать подтверждение: «пульс дошёл» (пишет **лайт-версия**).

    ⚠️ Файл переписывается целиком ⇒ подтверждение всегда соответствует
    **последнему** пульсу, а не первому непрочитанному.
    """
    data = {
        "at_ms": now_ms(),
        "at": fmt_stamp(),
        "note": str(note or PULSE_ACK_MARK),
        "pid": int(pid or os.getpid()),
    }
    path = pulse_path(state_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
    return data


def read_ack(state_dir: Path | None = None) -> dict:
    """Прочитать подтверждение (пусто ⇒ подтверждений не было)."""
    path = pulse_path(state_dir)
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def last_pulse_in_log(state_dir: Path | None = None) -> dict:
    """Найти последний пульс в журнале лайт-версии (если он там есть).

    Читаем **хвост** журнала, а не весь файл: журнал не урезается и растёт
    (живой случай — 11 МБ за несколько дней), а строка пульса всегда в хвосте.
    """
    path = log_path(state_dir)
    try:
        size = path.stat().st_size
    except OSError:
        return {}
    # Хвост в 64 КБ — пульс приходит раз в 5 минут, ему хватает.
    with path.open("rb") as fh:
        try:
            fh.seek(max(0, size - 65536))
        except OSError:
            return {}
        tail = fh.read().decode("utf-8", errors="replace")
    for line in reversed(tail.splitlines()):
        line = line.strip()
        if not line:
            continue
        m = PULSE_RE.match(line)
        if m:
            return {"found": True, "text": m.group(1).strip(),
                    "line": line}
    return {"found": False}


def pulse_status(state_dir: Path | None = None,
                 stale_sec: int = PULSE_STALE_SEC) -> dict:
    """Картина пульса: дошёл ли последний пульс и как давно.

    Возвращает:

    * `ack` — подтверждение (пусто ⇒ никто не подтверждал);
    * `age_sec` — сколько секунд прошло с последнего подтверждения
      (`None` ⇒ подтверждений не было вовсе);
    * `stale` — `True`, если подтверждения нет дольше `stale_sec`
      (**связь потеряна**);
    * `last_log_pulse` — последний пульс в журнале (для оператора).
    """
    ack = read_ack(state_dir)
    at = int(ack.get("at_ms") or 0)
    age = None
    if at:
        age = max(0, (now_ms() - at) // 1000)
    return {
        "ack": ack,
        "age_sec": age,
        "stale": (age is None) or (age > int(stale_sec)),
        "last_log_pulse": last_pulse_in_log(state_dir),
        "stale_sec": int(stale_sec),
    }
