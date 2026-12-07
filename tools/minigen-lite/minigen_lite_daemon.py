# -*- coding: utf-8 -*-
"""Лайт-версия МиниГена — режим **службы** (без окна).

Зачем (заказ владельца 07.12.2026): окно лайт-версии держит ротацию главного
десктопа, пока оно открыто. Закроют окно — ротация останется без хозяина:
главный десктоп перестанет менять вход (а его аккаунт живёт 20–25 минут).
Служба делает то же самое без окна ⇒ закрытие окна ничего не ломает.

Правила (маркер — общий с полной версией и с окном):
  * `owner=full` ⇒ обслуживание вернули основной версии ⇒ **служба выходит**;
  * `owner=lite` + живой чужой pid (обычно окно) ⇒ служба **уступает** и ждёт
    (две копии не должны жечь аккаунты из пула подряд), но не уходит: когда
    окно закроется, служба заберёт ротацию;
  * `owner=lite` + мёртвый pid ⇒ служба забирает ротацию на себя;
  * маркера нет ⇒ служба **ждёт** (режим выбирает владелец, не служба).

Запуск:  python minigen_lite_daemon.py --daemon
         python minigen_lite_daemon.py --daemon --take   (перехват ротации)
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from minigen_lite_core import (  # noqa: E402
    LiteCore,
    LITE_LOG_FILE,
    STATE_DIR,
    _fmt_ms,
    _pid_alive,
)

#: Как часто служба смотрит на профиль.
CHECK_INTERVAL_SEC = 60


def emit(msg: str) -> None:
    """Строка в журнал лайт-версии (тот же файл, что у окна)."""
    line = "[%s] %s" % (_fmt_ms(int(time.time() * 1000)), msg)
    try:
        path = STATE_DIR / LITE_LOG_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    try:
        print(line, flush=True)
    except Exception:  # noqa: BLE001 — в службе консоли нет
        pass


def serve_once(core: LiteCore) -> None:
    """Один проход обслуживания — тот же путь, что у окна."""
    may, why = core.may_act()
    if not may:
        emit("уступка: %s" % why)
        return
    cool, cool_why = core.in_cooldown()
    hit = core.detect_exhaustion()
    if hit:
        emit("отказ по очкам: %s" % hit.get("why"))
    if cool and not hit:
        emit("кулдаун: %s" % cool_why)
        return
    try:
        res = core.renew()
    except Exception as exc:  # noqa: BLE001 — служба не должна падать
        emit("ОШИБКА обслуживания: %s" % exc)
        return
    emit("итог: %s — %s" % (res.get("action"), res.get("why")))


def sleep_watching(core: LiteCore, seconds: float) -> bool:
    """Спать, но просыпаться раньше, если маркер вернули полной версии.

    Возвращает True, если маркер стал `full` ⇒ пора выходить.
    """
    deadline = time.time() + seconds
    while time.time() < deadline:
        owner = core.read_owner()
        if str(owner.get("owner") or "") == "full":
            return True
        time.sleep(min(2.0, max(0.0, deadline - time.time())))
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Лайт-версия МиниГена — служба")
    ap.add_argument("--profile", default="")
    ap.add_argument("--switch", default="")
    ap.add_argument("--state-dir", default="")
    ap.add_argument("--interval", type=int, default=CHECK_INTERVAL_SEC)
    ap.add_argument("--daemon", action="store_true",
                    help="служба: держит маркер владельца ротации")
    ap.add_argument("--take", action="store_true",
                    help="перехватить ротацию, даже если маркер отдан полной версии "
                         "(так кнопка в панели МиниГена переводит обслуживание на лайт)")
    ap.add_argument("--once", action="store_true", help="один проход и выход")
    args = ap.parse_args(argv)

    core = LiteCore(profile_dir=args.profile or None,
                    switch_path=args.switch or None,
                    state_dir=args.state_dir or None)
    interval = max(15, int(args.interval))
    emit("служба лайт-версии запущена (pid %d, интервал %d с)" % (os.getpid(), interval))

    while True:
        owner = core.read_owner()
        who = str(owner.get("owner") or "")
        pid = int(owner.get("pid") or 0)
        if not owner:
            # ⚠️ Маркера нет ⇒ режим не выбран. Молчим и ждём решения владельца
            # (иначе служба и полная версия меняли бы вход подряд).
            emit("маркера владельца нет — жду решения владельца")
        elif who == "full":
            if args.take:
                # ⚠️ Перехват по прямому заказу (кнопка в панели МиниГена):
                #    маркер ещё отдан полной версии — забираем ротацию себе.
                core.write_owner("lite", note="обслуживание главного десктопа ведёт "
                                              "служба лайт-версии (переключение из панели)")
                emit("забрала ротацию главного десктопа (pid %d) — переключение из панели"
                     % os.getpid())
            else:
                emit("маркер вернули полной версии — служба выходит")
                return 0
        elif who == "lite" and pid and pid != os.getpid() and _pid_alive(pid):
            # Маркер держит другая живая лайт-версия (окно) ⇒ уступаем, но ждём.
            if args.once:
                emit("уступка: маркер держит другая лайт-версия (pid %d)" % pid)
                return 0
            if sleep_watching(core, interval):
                emit("маркер вернули полной версии — служба выходит")
                return 0
            continue
        else:
            # Маркер наш (или его владелец умер) ⇒ забираем ротацию.
            if pid != os.getpid():
                core.write_owner("lite", note="обслуживание главного десктопа ведёт "
                                              "служба лайт-версии")
                emit("забрала ротацию главного десктопа (pid %d)" % os.getpid())
        serve_once(core)
        if args.once:
            return 0
        if sleep_watching(core, interval):
            emit("маркер вернули полной версии — служба выходит")
            return 0


if __name__ == "__main__":
    sys.exit(main())
