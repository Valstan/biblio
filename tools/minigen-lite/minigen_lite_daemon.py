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
  * маркера нет ⇒ служба **ждёт** (режим выбирает владелец, не служба);
  * `--take` ⇒ забирает ротацию **всегда** (прямой заказ кнопки в панели
    МиниГена): даже если маркер держит живое окно лайт-версии — окно уступит
    само, увидев в маркере живой чужой pid (общий контракт: маркер решает,
    кто трогает вход).

⚠️ Живой случай 07.12.2026, 17:31:52: окно закрыли — и оно отдало маркер
«полной версии», **которой на машине нет** ⇒ ротацией не владел никто. Теперь
окно при закрытии отдаёт маркер **лайту без живого pid** (если полной версии
нет) ⇒ служба забирает ротацию, и главный десктоп не остаётся без присмотра.

Запуск:  python minigen_lite_daemon.py --daemon
         python minigen_lite_daemon.py --daemon --take   (перехват ротации)
         python minigen_lite_daemon.py --daemon --autostart  (подъём с Windows)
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
    JournalFilter,
    append_journal,
    policy_allows,
    policy_why,
    STATE_DIR,
    _fmt_ms,
    _pid_alive,
)
import minigen_lite_pulse as pulse  # noqa: E402

#: Как часто служба смотрит на профиль.
CHECK_INTERVAL_SEC = 60
#: Как часто служба проверяет десктоп (секунды).
#:
#: ⚠️ Проверка десктопа — это вызов PowerShell (перечисление процессов), а он
#: не самый дешёвый ⇒ отдельный, более редкий такт.
DESKTOP_CHECK_SEC = 120
#: Как часто служба проверяет связь с MiniMax (секунды).
#:
#: Связь — отдельный такт: она нужна не часто, а проверка ходит к вендору
#: (трафик и время). Проверка идёт **только когда лайт владеет обслуживанием**
#: главного десктопа — иначе это работа полной версии.
NET_CHECK_SEC = 180
#: Имя файла-лока экземпляра службы (защита от второго экземпляра).
INSTANCE_LOCK_NAME = "daemon"

#: Фильтр журнала: критическое — в отдельный файл (его читает панель),
#: промежуточное — только в основной журнал (его урезать нельзя).
_JOURNAL = JournalFilter()

#: Отметки «действие отключено правилом владельца» — **один раз** на процесс,
#: а не на каждый такт: иначе журнал засоряется одинаковыми строками.
_NOTED_BLOCKED: set[str] = set()


def _blocked_once(core: LiteCore, action: str) -> bool:
    """Действие отключено правилом владельца? (и сказать об этом один раз).

    ⚠️ Правило владельца (18.12.2026): лайт-версия **только подменяет
    аккаунт**. Всё остальное (подъём десктопа, смена серверов VPN, пульс)
    выключено ⇒ служба молча это не делает, а один раз пишет об этом в
    журнал, чтобы оператор видел причину.
    """
    if policy_allows(action):
        return False
    if action not in _NOTED_BLOCKED:
        _NOTED_BLOCKED.add(action)
        emit("действие отключено правилом владельца: %s" % policy_why(action),
             core.state_dir)
    return True


def emit(msg: str, state_dir: Path | None = None) -> bool:
    """Строка в журнал лайт-версии (тот же файл, что у окна).

    ⚠️ Критические события пишем ещё и в отдельный файл — его читает панель
    окна (оператор видит только важное: списание очков, смену аккаунта,
    ошибки). Основной журнал при этом **не урезаем**.

    ⚠️ Журнал пишем в каталог состояния **ядра**, а не в глобальный: иначе
    служба, запущенная со своим `--state-dir` (стенд, копия профиля), писала
    бы в живой журнал машины.
    """
    folder = Path(state_dir) if state_dir else STATE_DIR
    critical = append_journal(msg, folder, _JOURNAL)
    try:
        print("[%s] %s" % (_fmt_ms(int(time.time() * 1000)), msg), flush=True)
    except Exception:  # noqa: BLE001 — в службе консоли нет
        pass
    return critical


def serve_once(core: LiteCore) -> None:
    """Один проход обслуживания — тот же путь, что у окна."""
    may, why = core.may_act()
    if not may:
        emit("уступка: %s" % why, core.state_dir)
        return
    cool, cool_why = core.in_cooldown()
    try:
        hit = core.detect_exhaustion()
    except Exception as exc:  # noqa: BLE001 — детектор не должен ронять службу
        # ⚠️ Живой случай 07.12.2026, 17:51: детектор (скан базы на 5,6 ГБ)
        # выбросил исключение, и так как он стоял **вне** try, а stderr у
        # службы — в DEVNULL, падение было **молчаливым**: ротацией не владел
        # никто, а в журнале не было ни строчки. Теперь исключение видно.
        emit("ошибка прохода: детектор отказа не отвечает: %s: %s"
             % (type(exc).__name__, exc), core.state_dir)
        hit = None
    # ⚠️ **Досрочная замена по остатку** (решение владельца 15.12.2026).
    # Общая пара профиля тратит ≈132,6 очка/мин ⇒ карточка пула живёт
    # ≈30 минут. Ждать отказа 50110 нельзя — нитка к этому моменту уже упала.
    # Значит остаток проверяем **каждый проход** и меняем карточку заранее,
    # пока очки ещё есть.
    try:
        probe = getattr(core, "balance_margin", None)
        margin = probe() if callable(probe) else {"swap": False, "why": ""}
    except Exception as exc:  # noqa: BLE001 — проверка остатка не роняет службу
        emit("ошибка прохода: остаток не проверился: %s: %s"
             % (type(exc).__name__, exc), core.state_dir)
        margin = {"swap": False, "why": ""}
    proactive = bool(margin.get("swap"))
    if proactive:
        emit("остаток на исходе: %s" % margin.get("why"), core.state_dir)
    if hit:
        emit("отказ по очкам: %s" % hit.get("why"), core.state_dir)
    if cool and not hit and not proactive:
        # ⚠️ **Кулдаун не мешает живому отказу.** Если отказ по очкам есть
        # (`hit`), идём лечить независимо от кулдауна: смена аккаунта по
        # живому отказу — это как раз то, ради чего всё затевалось, а кулдаун
        # защищает от повторного лечения **без причины**.
        #
        # ⚠️ То же и для **досрочной замены** (`proactive`): она обоснована
        # остатком, а не пустым отказом ⇒ кулдаун её тоже не должен блокировать
        # (иначе карточка успеет кончиться и нитка словит 50110).
        emit("кулдаун: %s" % cool_why, core.state_dir)
        return
    try:
        res = core.renew()
    except Exception as exc:  # noqa: BLE001 — служба не должна падать
        emit("ОШИБКА обслуживания: %s" % exc, core.state_dir)
        return
    emit("итог: %s — %s" % (res.get("action"), res.get("why")), core.state_dir)


def confirm_pulse(core: LiteCore) -> None:
    """Подтвердить пульс спасательного восстановителя.

    ⚠️ **Кто пишет подтверждение — только лайт-версия.** Иначе «связь жива»
    была бы «жива» всегда: восстановитель подтверждал бы сам себя.

    Логика: в журнале ищется свежая строка «пульс: …» — если она есть и её
    ещё не подтверждали, пишем отметку подтверждения. Спасатель читает её и
    знает: связь с лайт-версией жива.

    ⚠️ **Правило владельца (18.12.2026)**: пульс — не дело лайт-версии (она
    только подменяет аккаунт) ⇒ если правило его выключило, подтверждения не
    пишем (и один раз говорим об этом в журнал).
    """
    if _blocked_once(core, "pulse"):
        return
    try:
        st = pulse.read_ack(core.state_dir)
        last_ack = int(st.get("at_ms") or 0)
        found = pulse.last_pulse_in_log(core.state_dir)
        if not found.get("found"):
            return
        # Метка времени строки пульса — из префикса журнала «[09.12 23:40:01]».
        stamp = str(found.get("line") or "")[1:].split("]", 1)[0].strip()
        try:
            hh, mm, ss = (int(x) for x in stamp.split()[1].split(":"))
            day, mon = (int(x) for x in stamp.split()[0].split("."))
        except (ValueError, IndexError):
            hh = mm = ss = day = mon = 0
        import datetime
        year = time.localtime().tm_year
        try:
            pulse_ms = int(time.mktime((year, mon, day, hh, mm, ss, 0, 1, -1)) * 1000)
        except (ValueError, OverflowError):
            pulse_ms = 0
        if pulse_ms and pulse_ms <= last_ack:
            return          # этот пульс уже подтверждён
        data = pulse.write_ack(note="%s (%s)" % (pulse.PULSE_ACK_MARK,
                                                 found.get("text") or ""),
                               state_dir=core.state_dir)
        emit("%s: %s" % (pulse.PULSE_ACK_MARK, data.get("at")), core.state_dir)
    except Exception as exc:  # noqa: BLE001 — пульс не должен ронять службу
        emit("ошибка прохода: пульс не подтверждён: %s: %s"
             % (type(exc).__name__, exc), core.state_dir)


def watch_desktop(core: LiteCore) -> None:
    """Поднять главный десктоп MiniMax Code, если он не запущен.

    ⚠️ Правила (заказ владельца 08.12.2026):

    * поднимаем **только если** прошлый раз десктоп был убит или упал
      (метка сессии приложения на месте) — если владелец закрыл десктоп сам,
      метки нет ⇒ **не поднимаем** (не воскрешаем закрытое окно);
    * **один раз**: после подъёма — пауза (`DESKTOP_RAISE_COOLDOWN_SEC`), иначе
      выходит цикл «упал → подняли → упал → подняли»;
    * десктоп **не закрываем и не перезапускаем** — только поднимаем, если его
      нет.

    ⚠️ Если ротацией владеет полная версия — десктоп трогает она, не мы.

    ⚠️ **Правило владельца (18.12.2026)**: подъём десктопа — не дело
    лайт-версии (она только подменяет аккаунт) ⇒ если правило его выключило,
    служба не поднимает десктоп и один раз пишет об этом в журнал.
    """
    if _blocked_once(core, "raise_desktop"):
        return
    may, _why = core.may_act()
    if not may:
        return
    try:
        state = core.desktop_state()
    except Exception as exc:  # noqa: BLE001 — проверка не должна ронять службу
        emit("ошибка прохода: проверка десктопа не ответила: %s: %s"
             % (type(exc).__name__, exc), core.state_dir)
        return
    if state["alive"]:
        core.record_desktop_pid(state["pids"])
        return
    ok, why = core.ensure_desktop()
    if ok:
        emit("десктоп MiniMax Code поднят", core.state_dir)
        try:
            core.record_desktop_pid(core.desktop_pids())
        except Exception:  # noqa: BLE001 — состояние не критично
            pass
    else:
        emit("десктоп: %s" % why, core.state_dir)


def watch_network(core: LiteCore) -> None:
    """Проверить связь с MiniMax и, если она пропала, вернуть её.

    Заказ владельца (08.12.2026, 16:58): *«Иногда связь пропадает с
    MiniMax… всё останавливается… Вот может, это в Lite Minigen тоже добавить
    проверку интернета? То есть, если связи с MiniMax нету, то чтобы он
    заходил в этот Happ и менял сервер на другой…»*.

    Логика (в `minigen_lite_net.py`):
    * сначала — **постоянный путь** (наш тоннель 11081: он не зависит от ноды
      VPN и работает при любом состоянии VPN);
    * если он не отвечает — **смена сервера VPN**: с ожиданием подключения и
      проверкой связи после каждого переключения; негодные серверы в «плохие»;
    * если не помогло — **откат** на прежний сервер.

    ⚠️ Служба трогает сеть **только когда владеет обслуживанием** главного
    десктопа: иначе это работа полной версии, и две сразу не должны.

    ⚠️ **Правило владельца (18.12.2026)**: смена серверов VPN — не дело
    лайт-версии ⇒ если правило её выключило, служба сеть не трогает и один
    раз пишет об этом в журнал.
    """
    if _blocked_once(core, "cycle_network"):
        return
    may, _why = core.may_act()
    if not may:
        return
    try:
        import minigen_lite_net as net
    except Exception as exc:  # noqa: BLE001 — модуль не должен ронять службу
        emit("ошибка прохода: сторож сети не загрузился: %s: %s"
             % (type(exc).__name__, exc), core.state_dir)
        return
    try:
        rep = net.cycle(core)
    except Exception as exc:  # noqa: BLE001 — проверка не должна ронять службу
        emit("ошибка прохода: проверка сети не ответила: %s: %s"
             % (type(exc).__name__, exc), core.state_dir)
        return
    action = str(rep.get("action") or "")
    if action and action != "всё живо":
        emit("СЕТЬ: %s" % action, core.state_dir)
        try:
            core.journal_main("связь с MiniMax: %s" % action)
        except Exception:  # noqa: BLE001 — журнал не критичен
            pass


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


def marker_action(core: LiteCore, take: bool) -> str:
    """Что служба делает с маркером владельца ротации прямо сейчас.

    Возвращает:

    * `take` — забрать ротацию себе (маркер пишем с **нашим** живым pid);
    * `yield` — маркер держит другая живая лайт-версия ⇒ уступаем и ждём;
    * `exit` — маркер отдан полной версии ⇒ выходим;
    * `wait` — маркера нет ⇒ ждём решения владельца.

    ⚠️ `take=True` — это прямой заказ (кнопка в панели МиниГена): служба
    забирает ротацию, **даже если её держит живое окно лайт-версии**. Окно
    уступит само: его `may_act()` увидит живой чужой pid в маркере и перестанет
    трогать вход ⇒ две копии аккаунт из пула не сожгут.
    """
    owner = core.read_owner()
    who = str(owner.get("owner") or "")
    pid = int(owner.get("pid") or 0)
    if not owner:
        return "wait"
    if who == "full":
        return "take" if take else "exit"
    if who == "lite" and pid and pid != os.getpid() and _pid_alive(pid):
        return "take" if take else "yield"
    return "take"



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
    ap.add_argument("--autostart", action="store_true",
                    help="запуск из автозапуска Windows: поднять главный десктоп "
                         "MiniMax Code, если он не запущен")
    ap.add_argument("--once", action="store_true", help="один проход и выход")
    args = ap.parse_args(argv)

    # ⚠️ Каталог состояния — свой (стенд, копия профиля): журнал пишем туда
    # же, а не в глобальный каталог машины.
    state_dir = Path(args.state_dir) if args.state_dir else STATE_DIR
    core = LiteCore(profile_dir=args.profile or None,
                    switch_path=args.switch or None,
                    state_dir=args.state_dir or None,
                    # ⚠️ Ядро пишет свои шаги в тот же журнал («отказ по очкам»,
                    # «получение свежего аккаунта», «применение входа»,
                    # «проверка входа вендором»). Раньше колбэк не был
                    # подключён — эти строки **терялись**, и оператор не видел
                    # ни списания очков, ни факта смены аккаунта.
                    log=lambda msg: append_journal(msg, state_dir, _JOURNAL))
    interval = max(15, int(args.interval))

    # ⚠️ **Второй экземпляр службы не поднимается** (заказ владельца 08.12).
    # Развод по маркеру запретил бы второму *трогать вход*, но процесс всё
    # равно поднялся бы — и две копии обслуживания дестали бы вход по очереди.
    got, lock_why = core.acquire_instance_lock(INSTANCE_LOCK_NAME)
    if not got:
        emit("служба не поднята: %s" % lock_why, state_dir)
        return 0

    emit("служба лайт-версии запущена (pid %d, интервал %d с)" % (os.getpid(), interval),
         state_dir)

    # ⚠️ Десктоп по умолчанию поднимаем **один раз** — на старте службы, если он
    # не запущен. В цикле — только если десктоп **упал** (метка сессии на месте);
    # закрытый владельцем десктоп не воскрешаем.
    if args.autostart:
        # ⚠️ Правило владельца (18.12.2026): подъём десктопа — не дело
        # лайт-версии ⇒ если выключено правилом, десктоп не трогаем.
        if _blocked_once(core, "raise_desktop"):
            pass
        else:
            try:
                ok, why = core.ensure_desktop(force=True)
                emit("десктоп MiniMax Code: %s" % why, state_dir)
            except Exception as exc:  # noqa: BLE001 — автозапуск не должен падать
                emit("ошибка прохода: десктоп не поднят: %s: %s"
                     % (type(exc).__name__, exc), state_dir)

    next_desktop_check = time.time() + DESKTOP_CHECK_SEC
    next_net_check = time.time() + NET_CHECK_SEC
    try:
        while True:
            action = marker_action(core, args.take)
            owner = core.read_owner()
            pid = int(owner.get("pid") or 0)
            if action == "wait":
                # ⚠️ Маркера нет ⇒ режим не выбран. Молчим и ждём решения владельца
                # (иначе служба и полная версия меняли бы вход подряд).
                emit("маркера владельца нет — жду решения владельца", state_dir)
            elif action == "exit":
                emit("маркер вернули полной версии — служба выходит", state_dir)
                return 0
            elif action == "yield":
                # Маркер держит другая живая лайт-версия (окно) ⇒ уступаем, но ждём.
                if args.once:
                    emit("уступка: маркер держит другая лайт-версия (pid %d)" % pid, state_dir)
                    return 0
                if sleep_watching(core, interval):
                    emit("маркер вернули полной версии — служба выходит", state_dir)
                    return 0
                continue
            else:
                # Маркер наш (или его владелец умер) ⇒ забираем ротацию.
                if pid != os.getpid():
                    note = ("обслуживание главного десктопа ведёт служба лайт-версии"
                            + (" (переключение из панели)" if args.take else ""))
                    core.write_owner("lite", note=note)
                    if args.take:
                        emit("забрала ротацию главного десктопа (pid %d) — переключение из панели"
                             % os.getpid(), state_dir)
                    else:
                        emit("забрала ротацию главного десктопа (pid %d)" % os.getpid(), state_dir)
            try:
                serve_once(core)
            except Exception as exc:  # noqa: BLE001 — падение не должно быть молчаливым
                # ⚠️ Живой случай 07.12.2026, 17:51: необработанное исключение
                # убивало службу без единой строки в журнале (stderr — в DEVNULL).
                emit("ОШИБКА прохода: %s: %s" % (type(exc).__name__, exc), state_dir)
            # ⚠️ **Пульс спасательного восстановителя** (заказ владельца
            # 09.12.2026): подтверждаем, что связь с восстановителем жива.
            # Без подтверждения 30 минут подряд восстановитель считает, что
            # связь с лайт-версией потеряна, и поднимает её сам.
            confirm_pulse(core)
            # ⚠️ Десктоп проверяем отдельным, более редким тактом (перечисление
            # процессов — вызов PowerShell).
            if time.time() >= next_desktop_check:
                next_desktop_check = time.time() + DESKTOP_CHECK_SEC
                try:
                    watch_desktop(core)
                except Exception as exc:  # noqa: BLE001 — проверка не должна ронять службу
                    emit("ошибка прохода: проверка десктопа не ответила: %s: %s"
                         % (type(exc).__name__, exc), state_dir)
            # ⚠️ Связь с MiniMax — тоже отдельный такт (ход к вендору).
            if time.time() >= next_net_check:
                next_net_check = time.time() + NET_CHECK_SEC
                try:
                    watch_network(core)
                except Exception as exc:  # noqa: BLE001 — проверка не должна ронять службу
                    emit("ошибка прохода: проверка сети не ответила: %s: %s"
                         % (type(exc).__name__, exc), state_dir)
            if args.once:
                return 0
            # ⚠️ С `--take` служба **не выходит**, даже если маркер отдан полной
            # версии: она забирает ротацию обратно (свой живой pid в маркере).
            # Без этого перехват у окна лайт-версии терялся бы за один проход.
            if sleep_watching(core, interval) and not args.take:
                emit("маркер вернули полной версии — служба выходит", state_dir)
                return 0
    finally:
        core.release_instance_lock(INSTANCE_LOCK_NAME)


if __name__ == "__main__":
    sys.exit(main())
