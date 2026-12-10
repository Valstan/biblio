# -*- coding: utf-8 -*-
"""Сигнал смены аккаунта → сессия Bunny (маркер `[account-switch]`).

⚠️ **Заказ владельца (10.12.2026, 14:18)**: «после удачной смены аккаунта
(миниген или лайт-миниген) посылать в чат с Bunny сообщение: аккаунт поменян,
очки есть — оживляй нитки, которые были в работе и упали». До этого смена
аккаунта была видна только на ближайшем проходе автопилота (раз в 30 минут,
ночная смена — в :07 и :37) ⇒ работа простаивала, а пул очков расходовался
неравномерно.

**Маркер — ровно `[account-switch]`.** Его читает автопилот: команда «поднять
нитки, упавшие по исчерпанию очков», с очередью по проектам. Идентификатор
менять нельзя.

**Доставка — существующая**: `minimax-sessionwatch.send_to_session()` — тем же
путём, каким спасательный восстановитель лайт-версии подталкивает Bunny
(`minigen_lite_rescue.py`). Свой канал доставки не заводим.

**Ровно одно сообщение на одну смену.** Ключ смены — профиль + аккаунт +
поколение входа + момент смены; отметка «уже уведомил» лежит в общем файле
состояния (`%LOCALAPPDATA%\\mcode-web\\account-switch-notified.json`) ⇒ повтор
той же смены второго сообщения не создаёт. Файл общий для обеих версий
МиниГена: если смену увидели и полная версия, и лайт-версия — сообщение всё
равно одно.

**Сбой отправки не ломает смену.** Любое исключение гасится здесь, вызывающий
получает `{"ok": False, ...}` и продолжает работу — переключение аккаунта
остаётся выполненным.

Модуль **лёгкий**: `minigen_core` он не тянет на старте (лайт-версия тяжёлых
модулей полной версии не берёт). Всё, что нужно от полной версии, берётся из
уже загруженного `minimax-sessionwatch.py` — в момент отправки.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import time
from pathlib import Path
from typing import Any

#: Маркер сигнала. ⚠️ **Идентификатор менять нельзя** — его читает автопилот.
MARKER = "[account-switch]"

#: Файл отметок «уже уведомил» — общий для обеих версий МиниГена.
#: Рядом с остальным состоянием на диске машины (`%LOCALAPPDATA%\\mcode-web`).
NOTIFIED_FILE = "account-switch-notified.json"

#: Сколько последних смен помним (файл не должен расти вечно).
MAX_RECORDS = 200

#: Куда искать `minimax-sessionwatch.py` (тот же порядок, что у спасательного
#: восстановителя лайт-версии: переменная окружения → рядом → боевая папка).
_SESSIONWATCH_ENV = "MINIMAX_SESSIONWATCH_PATH"

#: Тег ситуации для лекарки команд сторожа сессий. Один на все смены:
#: отпечаток команды = тег + хэш текста, а текст у смены **свой** ⇒ каждая
#: новая смена проходит, а повтор той же смены — отсекается.
NOTIFY_TAG = "смена аккаунта"


# ─────────────────────────────────────────────────────────────── где мы лежим

def state_dir() -> Path:
    """Папка общего состояния на диске машины (`%LOCALAPPDATA%\\mcode-web`)."""
    return Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web"


def _now_ms() -> int:
    return int(time.time() * 1000)


def _fmt_ms(ms: int) -> str:
    """Московское время (UTC+3) — как в общем журнале."""
    try:
        from datetime import datetime, timedelta, timezone
        tz = timezone(timedelta(hours=3))
        return datetime.fromtimestamp(int(ms) / 1000.0, tz).strftime("%d.%m.%Y %H:%M:%S")
    except Exception:  # noqa: BLE001 — метка времени не должна ломать сигнал
        return str(ms)


# ─────────────────────────────────────────────────────────────── сам сигнал

def build_message(scope: str, email: str, generation: int = 0,
                  switched_at_ms: int = 0) -> str:
    """Текст сигнала: первая строка — маркер, дальше — что делать.

    ⚠️ **Первая строка — ровно `[account-switch]`**: автопилот ищет маркер
    (он же команда «поднять нитки»). Остальной текст — объяснение для
    агента: какие нитки поднимать.

    ⚠️ Текст **детерминирован для одной смены** (никаких «сейчас»): тот же
    набор данных ⇒ та же строка ⇒ лекарка команд сторожа сессий узнаёт повтор
    по отпечатку и не отправит второе сообщение.
    """
    lines = [
        MARKER,
        "аккаунт поменян, очки есть — оживляй нитки, которые были в работе и упали.",
        "Подними нитки, упавшие по любой из двух причин: "
        "«50110 insufficient balance (1008)» (кончились очки у прежнего аккаунта) "
        "и «LocalModelResolver: managed OAuth bearer is not synced for provider "
        "\"minimax\"» (несинхронизированный OAuth-токен после смены профиля — "
        "баланс тут ни при чём). Соблюдай очередь по проектам.",
        "новый аккаунт: %s" % (email or "—"),
        "профиль: %s" % (scope or "—"),
    ]
    if generation:
        lines.append("поколение входа: %d" % int(generation))
    if switched_at_ms:
        lines.append("время смены: %s" % _fmt_ms(switched_at_ms))
    return "\n".join(lines)


def switch_key(scope: str, email: str, generation: int = 0,
               switched_at_ms: int = 0) -> str:
    """Ключ конкретной смены аккаунта.

    Один ключ — одна смена: тот же профиль, тот же аккаунт, то же поколение
    входа ⇒ повторное уведомление той же смены узнаётся и не отправляется.

    ⚠️ Поколение входа (`generation`) меняется на каждой установке токена
    (`minimax-switch.install_pair` увеличивает его) ⇒ **две разные смены
    одного и того же аккаунта получают разные ключи** (и два сообщения — они
    и правда разные смены), а повтор **той же** смены — один ключ.
    """
    raw = "|".join([str(scope or ""), str(email or ""),
                    str(int(generation or 0)), str(int(switched_at_ms or 0))])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# ──────────────────────────────────────────────── отметки «уже уведомил»

def _records_path(folder: Path | None = None) -> Path:
    return (Path(folder) if folder else state_dir()) / NOTIFIED_FILE


def _read_records(folder: Path | None = None) -> dict:
    try:
        data = json.loads(_records_path(folder).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_records(records: dict, folder: Path | None = None) -> None:
    """Записать отметки. Запись — **атомарная** (через временный файл):
    два писателя (полная версия и лайт-версия) не должны портить файл."""
    path = _records_path(folder)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(records, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def notification_state(key: str, folder: Path | None = None) -> str:
    """Состояние уведомления по ключу смены.

    * `""`    — смену ещё не уведомили;
    * `sent`  — сообщение ушло ⇒ **второго не будет**;
    * `failed`— отправка не удалась ⇒ можно повторить (сообщения ещё не было);
    * `pending`— отправка начата, но результат неизвестен ⇒ считаем, что
      сообщение ушло (лучше недослать, чем продублировать).
    """
    if not key:
        return ""
    rec = _read_records(folder).get(key)
    if not isinstance(rec, dict):
        return ""
    return str(rec.get("status") or "")


def already_notified(key: str, folder: Path | None = None) -> bool:
    """Смена с таким ключом уже отмечена как отправленная (или в полёте)?"""
    return notification_state(key, folder) in ("sent", "pending")


def mark_notified(key: str, scope: str = "", email: str = "",
                  generation: int = 0, switched_at_ms: int = 0,
                  status: str = "pending", folder: Path | None = None) -> None:
    """Отметить смену как отправленную (или как «в процессе»).

    ⚠️ Отметка ставится **до** отправки (состояние `pending`): если два
    писателя вырвутся одновременно, второй увидит отметку и не пошлёт своё
    сообщение ⇒ на одну смену — одно сообщение.
    """
    if not key:
        return
    records = _read_records(folder)
    records[key] = {"status": status, "at_ms": _now_ms(), "scope": scope,
                    "account": email, "generation": int(generation or 0),
                    "switched_at_ms": int(switched_at_ms or 0)}
    # файл не должен расти вечно: держим последние смены
    if len(records) > MAX_RECORDS:
        def stamp(item: Any) -> int:
            return int((item or {}).get("at_ms") or 0) if isinstance(item, dict) else 0
        for old in sorted(records, key=stamp)[:len(records) - MAX_RECORDS]:
            records.pop(old, None)
    _write_records(records, folder)


# ────────────────────────────────────────────────────── доставка (существующая)

def _load_sessionwatch() -> Any:
    """Подключить `minimax-sessionwatch.py` как модуль (тот же путь, что у
    спасательного восстановителя лайт-версии)."""
    here = Path(__file__).resolve().parent
    bin_dir = Path(os.environ.get("MINIGEN_BIN", str(Path.home() / "bin")))
    candidates = [
        os.environ.get(_SESSIONWATCH_ENV),
        str(here / "minimax-sessionwatch.py"),
        str(bin_dir / "minimax-sessionwatch.py"),
    ]
    for cand in candidates:
        if not cand:
            continue
        path = Path(cand)
        if not path.is_file():
            continue
        spec = importlib.util.spec_from_file_location("minimax_sessionwatch",
                                                      str(path))
        if spec is None or spec.loader is None:
            continue
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except Exception:  # noqa: BLE001 — пробуем следующий кандидат
            continue
        return mod
    return None


def bunny_root_session(sw: Any) -> dict:
    """Корневая сессия агента `bunny` — приёмник доставки.

    ⚠️ Это **тот же** способ, что у `minigen_lite_rescue.py` и у
    `bunny-selfheal.py` (`agent_root_session()`): рантайм сам выбирает корневую
    сессию агента (`session_type='root'`).
    """
    try:
        core = sw.core
        con = core.connect(core.area_db(core.MAIN_DIR))
    except Exception:  # noqa: BLE001
        return {}
    if not con:
        return {}
    try:
        rows = con.execute(
            "select session_id, workspace_dir, status, title, error_code "
            "from local_runtime_sessions "
            "where agent_name = 'bunny' and session_type = 'root' "
            "and session_kind = 'conversation' and coalesce(archived,0) = 0 "
            "order by updated_at_ms desc").fetchall()
    except Exception:  # noqa: BLE001
        rows = []
    finally:
        con.close()
    if not rows:
        return {}
    sid, ws, status, title, code = rows[0]
    return {"session_id": str(sid or ""), "workspace_dir": str(ws or ""),
            "status": str(status or ""), "title": str(title or ""),
            "error_code": int(code or 0)}


def delivered(sw: Any, since_ms: int = 0, marker: str = MARKER) -> bool:
    """Легла ли сигнал в переписку сессии агента `bunny`?

    ⚠️ **Проверка по факту, а не по «процесс пошёл»**: `send_to_session` в фоне
    возвращает «ход пошёл» уже через 3 секунды, а `mcode exec` может упасть
    **позже** — например, «Session already has an active Turn» (сессия занята
    ходом). Живой случай 10.12.2026: отправка отчиталась успехом, а сообщения
    в сессии не было ⇒ автопилот маркер не увидел.

    Проверяем ровно то, что читает автопилот (`bunny-lanes.py`):
    сообщение-**пользователь** в сессии агента `bunny`, текст которого
    **начинается** с маркера.
    """
    try:
        core = sw.core
        con = core.connect(core.area_db(core.MAIN_DIR))
    except Exception:  # noqa: BLE001
        return False
    if not con:
        return False
    try:
        rows = con.execute(
            "select m.data_json from local_runtime_message_rows m "
            "join local_runtime_sessions s on s.session_id = m.session_id "
            "where s.agent_name = 'bunny' and m.role = 'user' "
            "and coalesce(m.created_at_ms,0) > ?", (int(since_ms or 0),)).fetchall()
    except Exception:  # noqa: BLE001
        rows = []
    finally:
        con.close()
    for row in rows:
        if _starts_with_marker(row[0] if row else "", marker):
            return True
    return False

def _starts_with_marker(raw: str, marker: str = MARKER) -> bool:
    """Начинается ли сообщение **с** маркера? (та же проверка, что у автопилота)"""
    try:
        data = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return False
    if not isinstance(data, dict):
        return False
    content = data.get("msg_content")
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
            elif isinstance(item, str):
                parts.append(item)
        content = "\n".join(parts)
    return str(content or "").strip().startswith(marker)


def notify_switch(scope: str, email: str = "", generation: int = 0,
                  switched_at_ms: int = 0, sessionwatch: Any = None,
                  folder: Path | None = None, tag: str = NOTIFY_TAG,
                  why: str = "смена аккаунта: очки есть — оживляй упавшие нитки",
                  attempts: int = 4, wait_sec: float = 12.0,
                  verify_sec: float = 18.0) -> dict:
    """Отправить сигнал смены аккаунта в сессию Bunny. **Ровно один раз.**

    Возвращает `{"ok": bool, "sent": bool, "why": str, "key": str}`.
    **Никогда не бросает исключений** — сбой отправки не должен ломать смену
    аккаунта.

    ⚠️ **Доставка проверяется по факту.** «Процесс пошёл» ≠ «сообщение
    доставлено»: если сессия занята ходом, `mcode exec` падает с «Session
    already has an active Turn», а отправка об этом узнаёт только через
    несколько секунд. Поэтому: отправка → проверка по базе рантайма
    (легла ли сообщение в переписку `bunny`) → при неудаче **повтор** (сессия
    могла освободиться) → и только потом отметка «уведомлено».
    """
    key = switch_key(scope, email, generation, switched_at_ms)
    out = {"ok": False, "sent": False, "why": "", "key": key}
    try:
        if already_notified(key, folder):
            out["ok"] = True
            out["why"] = ("уже уведомлено (смена %s) — второго сообщения не будет"
                          % key)
            return out
        sw = sessionwatch if sessionwatch is not None else _load_sessionwatch()
        if sw is None:
            out["why"] = "сторож сессий не найден — сигнал не отправлен"
            return out
        root = bunny_root_session(sw)
        if not root or not root.get("session_id"):
            out["why"] = "корневая сессия агента bunny не найдена"
            return out
        core = sw.core
        area = core.main_area()
        sess = {"session_id": root["session_id"],
                "workspace_dir": root.get("workspace_dir") or area.get("folder", "")}
        text = build_message(scope, email, generation, switched_at_ms)

        # отметка ДО отправки: два писателя не пошлют два сообщения
        mark_notified(key, scope, email, generation, switched_at_ms,
                      status="pending", folder=folder)

        last_why = ""
        for attempt in range(1, max(1, int(attempts or 1)) + 1):
            since = _now_ms()
            try:
                # ⚠️ **Первая попытка** — обычная отправка, но со снятой
                # стражей «сессия закрыта»: корневая сессия агента `bunny`
                # между заходами владельца стоит с **финальным ответом** ⇒
                # рантайм считает её закрытой и обычная отправка отказала бы
                # («сессия уже закрыта»). А сигнал смены аккаунта как раз для
                # такого момента: он обязан лежать в переписке сессии, чтобы
                # автопилот его прочитал (он читает маркер **из сообщений**
                # сессии `bunny`).
                #
                # ⚠️ **Повтор** (после того, как проверка показала: сообщение
                # **не легло**) — с полным снятием стражей (`force_closed`):
                # иначе лекарка команд сторожа сессий откажет по «та же
                # команда уже отправлялась» (текст у смены один и тот же) —
                # а сообщения в сессии нет, повтор нужен.
                #
                # ⚠️ Свою защиту от дублей мы ведём **отдельно** (общий файл
                # отметок, ключ = профиль + аккаунт + поколение + момент
                # смены) ⇒ повтор той же смены второго сообщения не создаст.
                if attempt == 1:
                    res = sw.send_to_session(area, sess, text, background=True,
                                             tag=tag, why=why,
                                             check_closed=False)
                else:
                    res = sw.send_to_session(area, sess, text, background=True,
                                             tag=tag, why=why,
                                             force_closed=True)
                last_why = res.get("why") or ""
            except Exception as exc:  # noqa: BLE001
                last_why = "%s: %s" % (type(exc).__name__, exc)
            if _await_delivery(sw, since, verify_sec):
                mark_notified(key, scope, email, generation, switched_at_ms,
                              status="sent", folder=folder)
                out["ok"] = True
                out["sent"] = True
                out["why"] = last_why or "сообщение доставлено в сессию Bunny"
                return out
            if attempt < max(1, int(attempts or 1)):
                # сессия могла быть занята ходом ⇒ ждём и пробуем ещё раз
                try:
                    time.sleep(max(0.0, float(wait_sec or 0.0)))
                except Exception:  # noqa: BLE001
                    pass

        mark_notified(key, scope, email, generation, switched_at_ms,
                      status="failed", folder=folder)
        out["why"] = ("сообщение не доставлено: %s" % (last_why or "сессия занята")
                      if last_why else "сообщение не доставлено")
        if "active Turn" in (last_why or "") or "закрыта" in (last_why or ""):
            out["why"] += (" (сессия Bunny была занята — рантайм просит "
                           "доставить после текущего хода; повтор будет "
                           "после освобождения сессии)")
        return out
    except Exception as exc:  # noqa: BLE001 — смена аккаунта важнее сигнала
        try:
            mark_notified(key, scope, email, generation, switched_at_ms,
                          status="failed", folder=folder)
        except Exception:  # noqa: BLE001
            pass
        out["why"] = "сигнал не отправлен: %s: %s" % (type(exc).__name__, exc)
        return out


def _await_delivery(sw: Any, since_ms: int, timeout_sec: float) -> bool:
    """Ждать (недолго), пока сообщение реально ляжет в переписку `bunny`."""
    deadline = time.time() + max(0.0, float(timeout_sec or 0.0))
    while True:
        if delivered(sw, since_ms):
            return True
        if time.time() >= deadline:
            return False
        try:
            time.sleep(1.0)
        except Exception:  # noqa: BLE001
            return False
