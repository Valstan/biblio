# -*- coding: utf-8 -*-
"""Спасательный восстановитель лайт-версии МиниГена — запасной контур.

Заказ владельца (09.12.2026, 23:35, голосовое):

> «Ну и если кого-то не возвращается, то есть аккаунт меняют или не меняют…
> то ты должен проверить, а работает ли сторож, то есть работает ли
> light-minigen, попытаться его перезапустить… Надо тебе какой-то запасной
> вариант иметь, который мог бы, по прошествии, например, 10 минут, если
> сессии не оживают… чтобы аккаунты начали дальше сменяться… каждые 5 минут
> отсылать ему такое сообщение… если полчаса этот спасательный сторож не
> получает сообщения о том, что всё хорошо, тогда он запускается и начинает
> восстановить… чтобы кто-то мог всё восстановить и запустить тебя по новой».

Что делает этот модуль (три шага, по порядку):

1. **ПУЛЬС** — каждые 5 минут шлёт в лайт-версию сообщение «всё нормально,
   аккаунты работают, не дёргайся» (`minigen_lite_pulse.py`). Лайт-версия
   подтверждает получение. **Нет подтверждения 30 минут подряд ⇒ связь с
   лайт-версией потеряна** ⇒ восстановление.
2. **ПРИЗНАК ЗАМИНКИ** — если нитки более 3–4 минут подряд пишут «insufficient
   balance» / `50110`, это сигнал, что аккаунт **не переключается**. Тогда
   проверяем, жив ли лайт-сторож, а не просто ждём.
3. **ВОССТАНОВЛЕНИЕ** (по логике владельца):
   * проверить связь с MiniMax (доступность API/модели через прокси) —
     `minigen_lite_net.model_ok()`;
   * проверить, работает ли лайт-МиниГен, и если не работает —
     **перезапустить/восстановить/запустить заново**, чтобы он снова начал
     менять аккаунты у десктопа;
   * при необходимости **подтолкнуть главного агента (Bunny)** — послать
     сообщение в его чат, чтобы он продолжил работу с места остановки.

⚠️ **Границы (железные).**

* **десктоп по умолчанию (PID 3316) не трогаем**: не закрываем, не
  перезапускаем, не поднимаем. Восстановитель работает **только** с
  процессами лайт-версии;
* **`minimax-autheal.py` не зовём никогда** — смена аккаунта в лайт-версии
  делается её собственным ядром (`LiteCore.renew()`), а не лечащим полной
  версии;
* **модель заданий MiniMax-M3.1-Flash не меняем**;
* **никаких внешних действий**: ни публикаций, ни сообщений в чужие чаты —
  «пинок» уходит **только** главному агенту (Bunny) и только в его
  корневую сессию;
* **свои ветки, чужие деревья не трогаем**.

⚠️ **Источники отказов 50110 — те же, что у существующих сторожей.** Восстановитель
**не заводит параллельную логику**: он читает базу рантайма главного десктопа
(`~/.minimax/v2/sqlite/runtime-state.sqlite`) — ту же, что читают
`minigen_lite_core.detect_exhaustion()`, `minimax-sessionwatch.classify()` и
`minimax-autheal.vendor_balance_failure()`.

Ключевой класс отказа, который ловит восстановитель: **`50112`
(«Authentication session changed») на свежих нитках** — это признак того, что
десктоп сменил вход, а нитки умерли на старте (живой случай 09.12.2026:
после смены аккаунта нитки падали с «Authentication session changed», а
`minimax-sessionwatch` ждал `healed_at` из `autheal-state.json`, который
лайт-версия **не пишет** ⇒ «Продолжай» не уходил ⇒ работа вставала).

Запуск:

    python minigen_lite_rescue.py --status     # картина (ничего не меняя)
    python minigen_lite_rescue.py --once       # один проход восстановителя
    python minigen_lite_rescue.py --watch      # демон (как служба)
    python minigen_lite_rescue.py --simulate   # прогон сценария сбоя (стенд)
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from minigen_lite_core import (  # noqa: E402
    LiteCore,
    JournalFilter,
    append_journal,
    append_main_journal,
    STATE_DIR,
    _fmt_ms,
    _pid_alive,
)
import minigen_lite_pulse as pulse  # noqa: E402

#: Как часто шлём пульс (секунды) — 5 минут (заказ владельца).
PULSE_INTERVAL_SEC = pulse.PULSE_INTERVAL_SEC
#: Сколько минут без подтверждения считаем потерей связи — 30 (заказ владельца).
PULSE_STALE_SEC = pulse.PULSE_STALE_SEC
#: Как часто проверяем заминку по 50110 (секунды).
CHECK_INTERVAL_SEC = 60
#: «Нитки пишут insufficient balance **более 3–4 минут подряд**» ⇒ заминка.
#:
#: ⚠️ Порог — 3 минуты 30 секунд: он внутри «3–4 минут» из заказа и заведомо
#: меньше 30-минутного правила пульса, чтобы заминка ловилась **быстрее**,
#: чем «потеря связи».
STALL_MIN_SEC = 210
#: Сколько минут назад искать отказы 50110 в базе рантайма.
STALL_LOOKBACK_SEC = 30 * 60
#: Минимальное число отказов за окно, чтобы заминка считалась заминкой.
STALL_MIN_HITS = 2
#: Как часто восстановитель может дёргать лайт-версию (секунды) — кулдаун.
RESTART_COOLDOWN_SEC = 300
#: Как часто можно пинать Bunny (секунды) — кулдаун.
NUDGE_COOLDOWN_SEC = 900

#: Коды отказов в рантайме MiniMax Code.
BALANCE_CODE = 50110
#: «Вход сменился» — нитки умерли на старте после смены аккаунта.
AUTH_EPOCH_CODE = 50112
AUTH_EPOCH_MARKERS = ("authentication session changed", "authentication_error")
BALANCE_MARK = "insufficient balance"

#: Состояние восстановителя — отдельный файл (не мешаем состоянию лайта).
RESCUE_STATE_FILE = "minigen-lite-rescue.json"
#: Журнал восстановителя.
RESCUE_LOG_FILE = "minigen-lite-rescue.log"

#: Имя файла-лока экземпляра восстановителя (один экземпляр на машину).
INSTANCE_LOCK_NAME = "rescue"

_JOURNAL = JournalFilter()


def emit(msg: str, state_dir: Path | None = None) -> None:
    """Строка в журнал лайт-версии (оператор видит её в панели)."""
    folder = Path(state_dir) if state_dir else STATE_DIR
    append_journal(msg, folder, _JOURNAL)
    try:
        path = folder / RESCUE_LOG_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write("[%s] %s\n" % (_fmt_ms(int(time.time() * 1000)), msg))
    except OSError:
        pass


def state_path(state_dir: Path | None = None) -> Path:
    """Путь к состоянию восстановителя."""
    folder = Path(state_dir) if state_dir else STATE_DIR
    return folder / RESCUE_STATE_FILE


def load_state(state_dir: Path | None = None) -> dict:
    """Прочитать состояние восстановителя."""
    try:
        data = json.loads(state_path(state_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_state(data: dict, state_dir: Path | None = None) -> None:
    """Записать состояние восстановителя."""
    path = state_path(state_dir)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    except OSError:
        pass


# ───────────────────────────────────────────────── признак заминки (50110)

def read_runtime_db(profile_dir: Path) -> Path | None:
    """База рантайма главного десктопа (та же, что у всех сторожей)."""
    db = profile_dir / "v2" / "sqlite" / "runtime-state.sqlite"
    return db if db.is_file() else None


def scan_refusals(profile_dir: Path,
                  lookback_sec: int = STALL_LOOKBACK_SEC) -> list[dict]:
    """Свежие отказы по очкам и по смене входа из базы рантайма.

    Возвращает список `{"at_ms", "code", "message", "session"}` — **в том же
    порядке и по тем же правилам**, что их видит остальной МиниГен:

    * `local_runtime_sessions.error_code` / `error_message` — отказ, которым
      **закончилась** сессия (как в `minigen_lite_core.detect_exhaustion()` и
      `minimax-sessionwatch.classify()`);
    * `local_runtime_turn_ingress` — отказ **хода** (`status='failed'`), потому
      что живая сессия держит `error_code` пустым (живой случай 07.12.2026,
      16:44–17:08 — документировано в `minigen_lite_core._detect_live_exhaustion()`).

    ⚠️ База **только на чтение** (`mode=ro`) — как у всех сторожей.
    """
    db = read_runtime_db(profile_dir)
    if db is None:
        return []
    since = int(time.time() * 1000) - int(lookback_sec) * 1000
    out: list[dict] = []
    try:
        con = sqlite3.connect("file:%s?mode=ro" % db, uri=True, timeout=10)
    except sqlite3.Error:
        return []
    try:
        rows = con.execute(
            "select session_id, error_code, error_message, updated_at_ms "
            "from local_runtime_sessions "
            "where error_code in (?, ?) or error_code = ? "
            "or lower(coalesce(error_message,'')) like ? "
            "or lower(coalesce(error_message,'')) like ? "
            "or lower(coalesce(error_message,'')) like ?",
            (BALANCE_CODE, AUTH_EPOCH_CODE, AUTH_EPOCH_CODE,
             "%" + BALANCE_MARK + "%", "%balance (1008)%",
             "%authentication session changed%")).fetchall()
        for sid, code, msg, upd in rows:
            low = str(msg or "").lower()
            at = int(upd or 0)
            if at < since:
                continue
            out.append({"at_ms": at, "code": int(code or 0),
                        "message": str(msg or ""), "session": str(sid or "")})
        # Отказы **ходов** — их в `error_code` сессии нет.
        for sid, at in con.execute(
                "select session_id, max(accepted_at_ms) from local_runtime_turn_ingress "
                "where status = 'failed' and coalesce(completed_at_ms, accepted_at_ms) >= ? "
                "group by session_id", (since,)).fetchall():
            out.append({"at_ms": int(at or 0), "code": 0, "message": "",
                        "session": str(sid or "")})
    except sqlite3.Error:
        return []
    finally:
        con.close()
    out.sort(key=lambda r: r["at_ms"])
    return out


def classify_stall(refusals: list[dict],
                    stall_min_sec: int = STALL_MIN_SEC,
                    min_hits: int = STALL_MIN_HITS,
                    gap_sec: int = 120) -> dict:
    """Есть ли заминка? — «отказы по очкам идут больше 3–4 минут подряд».

    Логика:

    * отказы по очкам (`50110` / «insufficient balance») сортируются по
      времени;
    * **непрерывная серия** — отказы, между которыми не больше `gap_sec`
      (2 минуты: не каждая нитка падает каждую минуту, но отказы идут
      **подряд**, а не «иногда раз в пять минут»);
    * заминка — серия длиной **не меньше `stall_min_sec`** (3 мин 30 с) и
      отказов в ней **не меньше `min_hits`**.

    ⚠️ Отказы по «смене входа» (`50112`) — **признак другого**, они не
    запускают правило «аккаунт не переключается»: смена входа как раз
    означает, что переключение **произошло**. Но они попадают в отчёт (их
    видно оператору) и в список ниток, которые надо поднять.
    """
    balance = [r for r in refusals if r["code"] == BALANCE_CODE
               or BALANCE_MARK in str(r.get("message") or "").lower()]
    epoch = [r for r in refusals if r["code"] == AUTH_EPOCH_CODE
             or any(m in str(r.get("message") or "").lower()
                    for m in AUTH_EPOCH_MARKERS)]
    if not balance:
        return {"stalled": False, "why": "свежих отказов по очкам нет",
                "balance_hits": 0, "epoch_hits": len(epoch),
                "span_sec": 0, "first_ms": 0, "last_ms": 0, "sessions": []}
    balance.sort(key=lambda r: r["at_ms"])
    # Длиннейшая непрерывная серия отказов.
    best: list[int] = []
    run: list[int] = []
    for r in balance:
        at = int(r["at_ms"])
        if run and at - run[-1] > int(gap_sec) * 1000:
            run = []
        run.append(at)
        if len(run) > len(best):
            best = list(run)
    span_sec = (best[-1] - best[0]) // 1000 if len(best) > 1 else 0
    hits = len(balance)
    stalled = len(best) >= int(min_hits) and span_sec >= int(stall_min_sec)
    first_ms = min(r["at_ms"] for r in balance)
    last_ms = max(r["at_ms"] for r in balance)
    return {
        "stalled": bool(stalled),
        "why": ("отказы по очкам %d шт за %.0f с подряд (порог %d с)"
                % (len(best), span_sec, stall_min_sec)) if stalled else
               ("отказов по очкам %d шт, самая длинная серия %.0f с — порог не взят"
                % (hits, span_sec)),
        "balance_hits": hits,
        "epoch_hits": len(epoch),
        "span_sec": span_sec,
        "first_ms": first_ms,
        "last_ms": last_ms,
        "sessions": sorted({str(r.get("session") or "") for r in balance
                             if r.get("session")})[:10],
    }


# ──────────────────────────────────────────────── связь с MiniMax (через прокси)

def check_vendor(core: LiteCore) -> dict:
    """Проверить связь с MiniMax: живой ответ модели через прокси.

    Используем **тот же** код, что и сторож сети лайт-версии
    (`minigen_lite_net.model_ok()`) — не заводим своей проверки: «модель
    ответила» = «связь есть», а «отказ по очкам (50110)» = «сеть жива,
    кончились очки» (это разбирает сам `model_ok`).
    """
    try:
        import minigen_lite_net as net
    except Exception as exc:  # noqa: BLE001 — модуль не должен ронять всё
        return {"ok": False, "why": "сторож сети не загрузился: %s: %s"
                % (type(exc).__name__, exc)}
    try:
        ok, why = net.model_ok(core)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "why": "проверка связи не ответила: %s: %s"
                % (type(exc).__name__, exc)}
    return {"ok": bool(ok), "why": why}


# ────────────────────────────────────────── подъём и перезапуск лайт-МиниГена

def lite_status(core: LiteCore) -> dict:
    """Состояние лайт-версии: служба, окно, владелец ротации.

    ⚠️ Про **главный десктоп** тут только чтение (`desktop_running()`) —
    восстановитель его не трогает.
    """
    owner = core.read_owner()
    return {
        "daemon_pids": core.lite_daemon_pids(),
        "gui_pids": core.lite_gui_pids(),
        "owner": str(owner.get("owner") or ""),
        "owner_pid": int(owner.get("pid") or 0),
        "owner_alive": bool(owner.get("pid")) and _pid_alive(int(owner.get("pid") or 0)),
        "desktop_running": core.desktop_running(),
        "desktop_pids": core.desktop_pids(),
    }


def spawn_pythonw(script: str, args: list[str]) -> int:
    """Запустить python-скрипт **без окна консоли**, отсоединённо."""
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = pythonw if pythonw.is_file() else Path(sys.executable)
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
             | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    proc = subprocess.Popen(
        [str(exe), str(_HERE / script)] + args,
        cwd=str(_HERE),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
    )
    return proc.pid


def raise_lite(core: LiteCore, state_dir: Path | None = None) -> dict:
    """Поднять лайт-МиниГен: службу и (если надо) окно.

    ⚠️ **Десктоп по умолчанию не трогаем.** Служба поднимается **без**
    флага `--autostart`: подъёмом десктопа занимается штатный сторож
    (`watch_desktop` в службе), и он уважает «метку сессии» (закрытый
    владельцем десктоп не воскресает). Здесь мы поднимаем **только обслуживание
    входа** — то, что нам и нужно.
    """
    out: dict[str, Any] = {"daemon": None, "window": None}
    alive = core.lite_daemon_pids()
    if alive:
        out["daemon"] = "служба уже работает (pid %s)" % ", ".join(
            str(p) for p in alive)
    else:
        pid = spawn_pythonw("minigen_lite_daemon.py", ["--daemon", "--take"])
        out["daemon"] = "служба поднята (pid %d)" % pid
        time.sleep(2)
    alive_gui = core.lite_gui_pids()
    if alive_gui:
        out["window"] = "окно уже открыто (pid %s)" % ", ".join(
            str(p) for p in alive_gui)
    else:
        pid = spawn_pythonw("minigen_lite_gui.py", [])
        out["window"] = "окно поднято (pid %d)" % pid
    if state_dir:
        emit("восстановление: %s; %s" % (out["daemon"], out["window"]),
             state_dir)
    return out


def restart_lite(core: LiteCore, state_dir: Path | None = None) -> dict:
    """Перезапустить лайт-МиниГен — **движок** смены аккаунтов.

    Что делаем:

    * **убиваем службу** (`minigen_lite_daemon.py`) и поднимаем новую —
      это и есть «движок», который меняет аккаунты; зависшая служба
      аккаунты не меняет ⇒ её надо перезапустить (заказ владельца:
      «восстановитель обязан именно перезапускать лайт-МиниГен, а не только
      ждать»);
    * **окно** (`minigen_lite_gui.py`) **живое не трогаем** — это панель
      оператора и сторож; закрывать её без нужды незачем. Если окна нет —
      поднимаем (оно само поднимет службу, если та умрёт).

    ⚠️ Убиваем **только** процессы лайт-версии. Процессы **главного
    десктопа MiniMax Code** и демоны полной версии — **не трогаем**.
    """
    killed: list[int] = []
    for pid in core.lite_daemon_pids():
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            killed.append(pid)
        except Exception:  # noqa: BLE001 — не смогли ⇒ разберёмся ниже
            pass
    if state_dir:
        emit("восстановление: перезапускаю службу лайт-версии "
             "(убито процессов: %d)" % len(killed), state_dir)
    time.sleep(2)
    pid = spawn_pythonw("minigen_lite_daemon.py", ["--daemon", "--take"])
    res = {"daemon": "служба поднята (pid %d)" % pid, "killed": killed}
    alive_gui = core.lite_gui_pids()
    if alive_gui:
        res["window"] = "окно живое, не трогаем (pid %s)" % ", ".join(
            str(p) for p in alive_gui)
    else:
        gpid = spawn_pythonw("minigen_lite_gui.py", [])
        res["window"] = "окно поднято (pid %d)" % gpid
    if state_dir:
        emit("восстановление: %s; %s" % (res["daemon"], res["window"]),
             state_dir)
    return res


# ──────────────────────────────────────── подталкивание главного агента (Bunny)

def _load_sessionwatch() -> Any:
    """Подключить `minimax-sessionwatch.py` как модуль.

    ⚠️ Это **тот же** механизм, которым «Продолжай» отправляет сторож сессий
    полной версии — свой не заводим (заказ владельца: «используй существующий
    механизм, не изобретай второй»).
    """
    here = Path(__file__).resolve().parent
    candidates = [
        here.parent / "minimax-project-areas" / "minimax-sessionwatch.py",
        Path(os.environ.get("MINIGEN_BIN", str(Path.home() / "bin")))
        / "minimax-sessionwatch.py",
        here / "minimax-sessionwatch.py",
    ]
    env = os.environ.get("MINIMAX_SESSIONWATCH_PATH")
    if env:
        candidates.insert(0, Path(env))
    for cand in candidates:
        if not cand.is_file():
            continue
        spec = importlib.util.spec_from_file_location("minimax_sessionwatch",
                                                      str(cand))
        if spec is None or spec.loader is None:
            continue
        mod = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(mod)
        except Exception:  # noqa: BLE001 — попробуем следующий кандидат
            continue
        return mod
    return None


def bunny_root_session(sw: Any) -> dict:
    """Корневая сессия агента `bunny` — приёмник доставки расписания.

    ⚠️ Это **тот же** способ, что у `bunny-selfheal.py`
    (`agent_root_session()`): рантайм сам выбирает корневую сессию агента
    (`session_type='root'`), и доставка расписания идёт в неё.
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


#: Текст «пинка» — продолжать работу с места остановки.
NUDGE_TEXT = (
    "Продолжай нитку с места остановки.\n"
    "Порядок:\n"
    "1) Сначала посмотри свой контекст: если работа уже закончена и "
    "напечатана итоговая сводка — не начинай заново, просто подтверди, "
    "что всё закрыто, и жди.\n"
    "2) Если нужен выбор владельца — перечисли варианты и жди, ничего "
    "не решай сам.\n"
    "3) Иначе продолжай работу с места, где остановился.\n"
    "МиниГен (лайт) восстановил обслуживание аккаунта и поднял тебя."
)


def nudge_bunny(state_dir: Path | None = None) -> dict:
    """Подтолкнуть главного агента (Bunny) — через существующий механизм.

    Используем `minimax-sessionwatch.send_to_session()` — тот же самый
    вызывающий, которым сторож сессий отправляет «Продолжай». Свой способ
    доставки не заводим.

    ⚠️ Отправляем **только** в корневую сессию агента `bunny` (приёмник
    доставки расписания) — ни в какие другие чаты.
    """
    sw = _load_sessionwatch()
    if sw is None:
        return {"ok": False, "why": "сторож сессий не найден — пинок не отправлен"}
    try:
        root = bunny_root_session(sw)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "why": "приёмник не найден: %s: %s"
                % (type(exc).__name__, exc)}
    if not root or not root.get("session_id"):
        return {"ok": False, "why": "корневая сессия агента bunny не найдена"}
    core = sw.core
    area = core.main_area()
    sess = {"session_id": root["session_id"],
            "workspace_dir": root.get("workspace_dir") or area.get("folder", "")}
    try:
        res = sw.send_to_session(
            area, sess, NUDGE_TEXT, background=True,
            tag="восстановление лайта",
            why="восстановитель лайт-версии: работа встала на отказе по очкам")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "why": "пинок не ушёл: %s: %s"
                % (type(exc).__name__, exc)}
    ok = bool(res.get("ok"))
    if state_dir:
        emit("восстановление: пинок Bunny — %s" % (res.get("why") or ""),
             state_dir)
    return {"ok": ok, "why": res.get("why") or "", "session": root["session_id"]}


# ──────────────────────────────────────────────────────────── основной проход

def one_pass(core: LiteCore, state_dir: Path | None = None,
             force: bool = False, dry_run: bool = False,
             allow_nudge: bool = True) -> dict:
    """Один проход восстановителя.

    Логика (по заказу владельца):

    1. **пульс** — шлём «всё нормально, не дёргайся» и смотрим, есть ли
       подтверждение от лайт-версии;
    2. **признак заминки** — 3–4 минуты отказов `50110` подряд ⇒ аккаунт не
       переключается;
    3. **восстановление** — если пульс молчит 30 минут **или** подтверждён
       зависший лайт (заминка + лайт не отвечает/не переключает) ⇒
       проверить связь с MiniMax, поднять/перезапустить лайт-версию и
       подтолкнуть Bunny.

    `force=True` — восстановление безусловно (ручная команда).

    ⚠️ `dry_run=True` — **ничего не трогаем**: только считаем, что было бы
    сделано. Этот режим обязателен для стенда: без него проверка убила бы
    **живую** лайт-версию машины (её `taskkill` смотрит на реальные
    процессы, а не на подставные).

    ⚠️ `allow_nudge=False` — восстановление идёт, но **пинка не уходит**
    (для живой проверки: не будем писать в чат главного агента, пока в нём
    идёт работа).
    """
    folder = Path(state_dir) if state_dir else STATE_DIR
    st = load_state(folder)
    now = int(time.time() * 1000)
    report: dict[str, Any] = {
        "at_ms": now, "pulse": None, "stall": None, "lite": None,
        "vendor": None, "actions": [], "trigger": None, "dry_run": bool(dry_run),
    }

    # ── 1. пульс ────────────────────────────────────────────────────────────
    last_pulse = int(st.get("last_pulse_ms") or 0)
    due = force or (not last_pulse) or (now - last_pulse) >= PULSE_INTERVAL_SEC * 1000
    if due:
        pulse.send_pulse(state_dir=folder)
        st["last_pulse_ms"] = now
        report["pulse"] = "отправлен"
    else:
        report["pulse"] = "не пора (%.0f с назад)" % ((now - last_pulse) / 1000.0)
    pstat = pulse.pulse_status(folder)
    report["pulse_status"] = pstat

    # ── 2. признак заминки ─────────────────────────────────────────────────
    refusals = scan_refusals(core.profile_dir)
    stall = classify_stall(refusals)
    report["stall"] = stall

    # ── 3. состояние лайт-версии ───────────────────────────────────────────
    lite = lite_status(core)
    report["lite"] = lite

    # ── когда восстанавливать ──────────────────────────────────────────────
    # ⚠️ **Свежий канал — не потеря связи.** Подтверждений ещё нет, потому
    # что лайт-версия ещё не успела ответить (или канал только что
    # заведён). «Потеря связи» — это когда подтверждение **было** и
    # пропало. Иначе первый же проход после установки рубил бы живую
    # лайт-версию (живой случай 10.12.2026, 00:28: «пульс не подтверждён
    # 0 мин» ⇒ перезапуск живого лайта).
    ack = pstat.get("ack") or {}
    ack_at = int(ack.get("at_ms") or 0)
    link_lost = bool(ack_at) and \
        ((pstat.get("age_sec") or 0) > PULSE_STALE_SEC)
    lite_dead = not lite.get("daemon_pids")
    lite_silent = bool(lite.get("owner") == "lite" and not lite.get("owner_alive"))
    trigger = None
    if force:
        trigger = "ручная команда"
    elif link_lost:
        trigger = "пульс не подтверждён %.0f мин (порог %d мин)" % (
            (pstat.get("age_sec") or 0) / 60.0, PULSE_STALE_SEC // 60)
    elif stall.get("stalled") and (lite_dead or lite_silent):
        trigger = "заминка по 50110: %s; лайт-версия не работает" % stall["why"]
    report["trigger"] = trigger

    if not trigger:
        st["last_pass_ms"] = now
        st["last_stall"] = bool(stall.get("stalled"))
        save_state(st, folder)
        return report

    # ── 4. восстановление ──────────────────────────────────────────────────
    emit("ВОССТАНОВЛЕНИЕ: %s%s" % (trigger, " (сухой прогон)" if dry_run else ""),
         folder)

    # 4a. связь с MiniMax (API/модель через прокси)
    vendor = check_vendor(core)
    report["vendor"] = vendor
    emit("восстановление: связь с MiniMax — %s" % vendor.get("why"), folder)

    # 4b. лайт-МиниГен: поднять, а если жив — перезапустить
    last_restart = int(st.get("last_restart_ms") or 0)
    cooldown_ok = force or (not last_restart) or \
        (now - last_restart) >= RESTART_COOLDOWN_SEC * 1000
    if dry_run:
        report["actions"].append("поднять/перезапустить лайт-МиниГен "
                                 "(сухой прогон — процессы не трогаем)")
        report["lite_restart"] = {"dry_run": True}
    elif cooldown_ok:
        if lite.get("daemon_pids") or lite.get("gui_pids"):
            # Процессы живы, но связи нет ⇒ это зависший лайт: перезапускаем.
            res = restart_lite(core, folder)
            report["actions"].append("перезапущен лайт-МиниГен")
        else:
            res = raise_lite(core, folder)
            report["actions"].append("поднят лайт-МиниГен")
        report["lite_restart"] = res
        st["last_restart_ms"] = now
    else:
        report["actions"].append("кулдаун перезапуска (%.0f с)"
                                 % ((now - last_restart) / 1000.0))

    # 4c. подтолкнуть Bunny (существующий механизм сторожа сессий)
    last_nudge = int(st.get("last_nudge_ms") or 0)
    nudge_ok = force or (not last_nudge) or \
        (now - last_nudge) >= NUDGE_COOLDOWN_SEC * 1000
    if dry_run:
        report["actions"].append("подтолкнуть Bunny (сухой прогон — не отправляем)")
        report["nudge"] = {"ok": False, "why": "сухой прогон"}
    elif not allow_nudge:
        report["actions"].append("пинок Bunny не отправляем (--no-nudge)")
        report["nudge"] = {"ok": False, "why": "пинок отключён флагом"}
    elif nudge_ok:
        res = nudge_bunny(folder)
        report["nudge"] = res
        report["actions"].append("пинок Bunny: %s"
                                 % ("ушёл" if res.get("ok") else res.get("why")))
        if res.get("ok"):
            st["last_nudge_ms"] = now
    else:
        report["actions"].append("кулдаун пинка (%.0f с)"
                                 % ((now - last_nudge) / 1000.0))

    st["last_pass_ms"] = now
    st["last_trigger"] = trigger
    st["last_stall"] = bool(stall.get("stalled"))
    save_state(st, folder)
    try:
        append_main_journal("восстановление лайт-версии: %s (%s)"
                            % (trigger, "; ".join(report["actions"])), folder)
    except Exception:  # noqa: BLE001 — журнал не критичен
        pass
    return report


# ──────────────────────────────────────────────────────────────── режимы запуска

def status(core: LiteCore, state_dir: Path | None = None) -> dict:
    """Картина восстановителя (ничего не меняя)."""
    folder = Path(state_dir) if state_dir else STATE_DIR
    pstat = pulse.pulse_status(folder)
    stall = classify_stall(scan_refusals(core.profile_dir))
    return {
        "pulse": pstat,
        "stall": stall,
        "lite": lite_status(core),
        "state": load_state(folder),
    }


def simulate(core: LiteCore, state_dir: Path | None = None,
             dry_run: bool = True) -> dict:
    """Прогон сценария сбоя **на стенде** (боевой десктоп не трогаем).

    Сценарий: пульс уходит, лайт-версия **не подтверждает** (канал «мёртв»),
    отказы `50110` идут дольше порога ⇒ восстановитель должен сработать:
    увидеть потерю связи, проверить связь с MiniMax и поднять лайт-версию.

    ⚠️ **Стенд**: состояние, база и «живой» отказ — поддельные, в отдельной
    папке. Настоящий десктоп, настоящая база и настоящий лайт **не
    затрагиваются**.

    ⚠️ `dry_run=True` (по умолчанию) — восстановитель **ничего не делает
    живого**: не убивает и не поднимает процессы, не пинает Bunny. Он
    считает и пишет, что было бы сделано. Только с `dry_run=False` (явный
    вызов из кода) сценарий трогает настоящие процессы.
    """
    import tempfile

    with tempfile.TemporaryDirectory(prefix="minigen-rescue-sim-") as tmp:
        stand = Path(tmp)
        # Поддельный профиль: база рантайма лежит **внутри** него — так же,
        # как в настоящем профиле (`<профиль>/v2/sqlite/runtime-state.sqlite`).
        prof = stand / "profile"
        db_dir = prof / "v2" / "sqlite"
        db_dir.mkdir(parents=True, exist_ok=True)
        db = db_dir / "runtime-state.sqlite"
        con = sqlite3.connect(str(db))
        con.execute("create table local_runtime_sessions ("
                    "session_id text, error_code int, error_message text, "
                    "updated_at_ms int)")
        con.execute("create table local_runtime_turn_ingress ("
                    "session_id text, status text, accepted_at_ms int, "
                    "completed_at_ms int)")
        now = int(time.time() * 1000)
        for i, mins in enumerate((6, 4, 2, 0)):
            sid = "mvs_sim%02d" % i
            at = now - mins * 60 * 1000
            con.execute("insert into local_runtime_sessions values (?,?,?,?)",
                        (sid, BALANCE_CODE, "insufficient balance (1008)", at))
            con.execute("insert into local_runtime_turn_ingress values "
                        "(?,?,?,?)", (sid, "failed", at, at))
        con.commit()
        con.close()

        # Поддельный профиль + состояние.
        prof = stand / "profile"
        prof.mkdir(parents=True, exist_ok=True)
        stand_state = stand / "state"
        stand_state.mkdir(parents=True, exist_ok=True)

        # Пульс уходит, но **никто не подтверждает** ⇒ связь потеряна.
        pulse.send_pulse(state_dir=stand_state)
        # Подделываем «молчание» лайт-версии: отметку подтверждения пишем
        # так, чтобы она была старше порога.
        old = pulse.now_ms() - (PULSE_STALE_SEC + 60) * 1000
        pulse.write_ack(note="(стенд: подтверждение давнее порога)",
                        state_dir=stand_state)
        p = pulse.pulse_path(stand_state)
        data = json.loads(p.read_text(encoding="utf-8"))
        data["at_ms"] = old
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

        core2 = LiteCore(profile_dir=prof, state_dir=stand_state,
                         log=lambda m: None)

        before = classify_stall(scan_refusals(prof))
        rep = one_pass(core2, state_dir=stand_state, force=False,
                       dry_run=dry_run)
        after = pulse.pulse_status(stand_state)
        return {"stall_before": before, "report": rep, "pulse_after": after,
                "stand": str(stand), "dry_run": bool(dry_run)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Спасательный восстановитель лайт-версии МиниГена")
    ap.add_argument("--profile", default="")
    ap.add_argument("--switch", default="")
    ap.add_argument("--state-dir", default="")
    ap.add_argument("--status", action="store_true", help="картина, ничего не меняя")
    ap.add_argument("--once", action="store_true", help="один проход восстановления")
    ap.add_argument("--watch", action="store_true", help="демон (как служба)")
    ap.add_argument("--simulate", action="store_true",
                    help="прогон сценария сбоя на стенде (сухой прогон)")
    ap.add_argument("--live", action="store_true",
                    help="в стенде: разрешить трогать живые процессы "
                         "(по умолчанию — только считаем)")
    ap.add_argument("--no-nudge", action="store_true",
                    help="восстанавливать, но НЕ пинать главного агента "
                         "(живая проверка: не мешаем текущей работе в его чате)")
    ap.add_argument("--interval", type=int, default=CHECK_INTERVAL_SEC)
    args = ap.parse_args(argv)

    state_dir = Path(args.state_dir) if args.state_dir else STATE_DIR
    core = LiteCore(profile_dir=args.profile or None,
                    switch_path=args.switch or None,
                    state_dir=args.state_dir or None,
                    log=lambda msg: append_journal(msg, state_dir, _JOURNAL))

    if args.simulate:
        print(json.dumps(simulate(core, state_dir, dry_run=not args.live),
                         ensure_ascii=False, indent=2))
        return 0

    if args.status:
        print(json.dumps(status(core, state_dir), ensure_ascii=False, indent=2))
        return 0

    got, why = core.acquire_instance_lock(INSTANCE_LOCK_NAME)
    if not got:
        emit("восстановитель не поднят: %s" % why, state_dir)
        return 0
    try:
        if args.once:
            rep = one_pass(core, state_dir, allow_nudge=not args.no_nudge)
            print(json.dumps(rep, ensure_ascii=False, indent=2))
            return 0
        # --watch: демон
        emit("восстановитель запущен (pid %d, интервал %d с)"
             % (os.getpid(), max(30, int(args.interval))), state_dir)
        interval = max(30, int(args.interval))
        while True:
            try:
                one_pass(core, state_dir, allow_nudge=not args.no_nudge)
            except Exception as exc:  # noqa: BLE001 — демон не должен падать
                emit("ошибка прохода: %s: %s" % (type(exc).__name__, exc),
                     state_dir)
            time.sleep(interval)
    finally:
        core.release_instance_lock(INSTANCE_LOCK_NAME)


if __name__ == "__main__":
    sys.exit(main())
