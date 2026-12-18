# -*- coding: utf-8 -*-
"""Окно лайт-версии МиниГена — «обслуживание входа десктопа по умолчанию».

Заказ владельца (07.12.2026): «какой-то простенький интерфейс, окно с
кнопочкой „Включить обслуживание“, „Выключить обслуживание“… чтоб было понятно,
что он работает».

В окне ровно три вещи:

* **индикатор** — работает / выключен / ошибка (цветной кружок + подпись);
* **две кнопки** — «Включить обслуживание» и «Выключить обслуживание»
  (плюс «Проба» — безопасная диагностика: прочитать профиль, спросить вендора
  про токен, ничего не меняя и не беря аккаунт из пула);
* **короткий журнал** — что сервис делает, последние строки.

У окна **нет** других функций: ни тик-таков, ни промтов, ни рефакторинга, ни
архивирования ниток. Это делает Bunny в MiniMax Code.

Запуск:  python minigen_lite_gui.py        (или «Запустить.cmd» в папке)
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import font as tkfont
from tkinter import scrolledtext

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from minigen_lite_core import (  # noqa: E402
    LiteCore,
    JournalFilter,
    append_journal,
    policy_allows,
    policy_why,
    read_critical_journal,
    LITE_CRITICAL_LOG_FILE,
    STATE_DIR,
    STATE_ALIVE,
    STATE_NO_NETWORK,
    _fmt_ms,
    _pid_alive,
)

#: Как часто фоновый работник смотрит на профиль.
CHECK_INTERVAL_SEC = 60
#: Сколько **критических** записей держим в окне.
#:
#: ⚠️ Заказ владельца (07.12.2026, 17:13): «в журнале, который видит оператор,
#: оставить только критические события». Промежуточные состояния («итог:
#: лечить нечего…», «кулдаун: …») в окно не попадают; в файле на диске
#: (`minigen-lite.log`) они остаются — его не урезаем.
JOURNAL_CRITICAL_LINES = 30
#: Как часто пересчитывать факты для индикатора (секунды).
#:
#: ⚠️ Факты читают состояние профиля, а это ходит к вендору ⇒ чаще нельзя.
FACTS_REFRESH_SEC = 10
#: Как часто сторож проверяет, не умер ли владелец маркера (секунды).
WATCHDOG_SEC = 15
#: Минимальная пауза между попытками поднять службу (чтобы не ловить цикл).
#:
#: ⚠️ Пауза короткая: пока службы нет, ротацией не владеет никто, и минута
#: простоя — это минута без присмотра за главным десктопом.
WATCHDOG_RETRY_SEC = 60
#: Ширина окна.
WIN_W = 760
WIN_H = 560
#: Имя файла-лока экземпляра окна (защита от второго окна).
INSTANCE_LOCK_NAME = "gui"


def need_service(facts: dict, window_enabled: bool, daemon_alive: bool = False) -> bool:
    """Нужно ли окну поднять службу лайт-версии?

    ⚠️ Чистое решение сторожа (вынесено отдельно, чтобы покрыть тестом):
    поднимаем службу, когда режим выбран «лайт» и **службы нет**.

    ⚠️ Почему «службы нет», а не «владелец маркера умер» (живой случай
    08.12.2026, 01:50): службу убили, а окно обслуживало вход само ⇒ по старому
    правилу («окно ведёт обслуживание ⇒ второй экземпляр не поднимаем») служба
    **не вернулась** ⇒ её роль (пережить закрытие окна) потеряна. Значит
    правило должно быть про **службу**, а не про маркер.

    ⚠️ Две копии не сожгут аккаунты: маркер решает, кто трогает вход. Служба
    поднимается с `--take` ⇒ забирает маркер себе, а окно уступает ему
    («уступка: …» в журнале). Это и есть штатное состояние машины.

    Не вмешиваемся, если: режим не «лайт» (маркера нет ⇒ режим не выбран) или
    маркер отдан полной версии (`owner=full` ⇒ владелец выключил обслуживание).
    """
    if str((facts or {}).get("owner") or "") != "lite":
        return False
    return not daemon_alive


# ─────────────────────────────────────────────────────────── фоновый работник

class LiteService:
    """Фоновый работник: следит за профилем и меняет вход при отказе по очкам.

    Работает в отдельном потоке; в окно отдаёт строки через очередь.
    """

    def __init__(self, core: LiteCore, interval: int = CHECK_INTERVAL_SEC,
                 on_line=None, journal_filter: JournalFilter | None = None) -> None:
        self.core = core
        self.interval = max(10, int(interval))
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._enabled = False
        self._lock = threading.Lock()
        #: Текущая ошибка: `{"text": ..., "at_ms": ...}`. Пусто — ошибок нет.
        #:
        #: ⚠️ Ошибка **текущая**: её ставит неуспешный проход и **сбрасывает**
        #: следующий успешный. Раньше здесь был просто `_last_error`, который
        #: никто не сбрасывал, а «лечить нечего» (нормальное состояние) в нём
        #: выглядело как ошибка ⇒ индикатор горел «ошибка» часами при живом
        #: входе (живой случай 07.12.2026, скриншот владельца).
        self._error: dict = {}
        #: Фильтр журнала: что показывать оператору, а что — промежуточное.
        #:
        #: ⚠️ Один фильтр на окно и на ядро: иначе «показывать один раз»
        #: («уступка: …») считалось бы в двух местах по-разному.
        self._journal = journal_filter or JournalFilter()
        #: Факты о входе/ротации — последние прочитанные (для индикатора).
        self._facts: dict = {}
        #: Лок на пересчёт фактов (чтение состояния ходит к вендору).
        self._facts_lock = threading.Lock()
        self._on_line = on_line

    # ── журнал ──────────────────────────────────────────────────────────────

    def emit(self, msg: str) -> bool:
        """Строка в журнал: в файл — всегда, критические — ещё и для панели.

        ⚠️ Файл `minigen-lite.log` **не урезаем**: в нём остаётся всё. Панель
        читает отдельный файл критических событий (см. `read_critical_journal`).
        """
        critical = append_journal(msg, self.core.state_dir, self._journal)
        if self._on_line:
            try:
                self._on_line(msg)
            except Exception:  # noqa: BLE001
                pass
        return critical

    # ── включение / выключение ─────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._enabled

    def start(self) -> None:
        """Включить обслуживание."""
        with self._lock:
            if self._enabled:
                return
            self._enabled = True
            self._stop.clear()
        self.emit("обслуживание ВКЛЮЧЕНО — слежу за профилем %s" % self.core.profile_dir)
        # ⚠️ Ротацию главного десктопа забираем **только если это безопасно**:
        # если демон полной версии работает и ещё не знает про маркер, обе
        # версии меняли бы вход подряд и сожгли бы два аккаунта из пула.
        took, why = self.core.claim_ownership()
        self.emit("маркер владельца ротации: %s" % why)
        st = self.core.read_state()
        self.emit("профиль: %s | аккаунт: %s | состояние входа: %s"
                  % (st.get("profile"), st.get("email") or "—", st.get("state")))
        may, why2 = self.core.may_act()
        if not may:
            self.emit("уступка: %s" % why2)
        self._thread = threading.Thread(target=self._loop, name="minigen-lite", daemon=True)
        self._thread.start()

    def stop(self, reason: str = "off") -> None:
        """Выключить обслуживание.

        `reason="off"` — владелец нажал «Выключить обслуживание»: маркер
        отдаётся полной версии (если она жива), иначе пишем правду — ротацией
        не владеет никто.

        `reason="closed"` — окно закрыли (это **не** решение владельца): если
        полной версии нет, маркер остаётся лайтом без живого pid ⇒ служба
        лайт-версии заберёт ротацию на себя (живой случай 07.12.2026,
        17:31:52: окно отдало маркер «полной версии», которой нет, и главный
        десктоп остался без присмотра).
        """
        with self._lock:
            self._enabled = False
        self._stop.set()
        owner = self.core.read_owner()
        who = str(owner.get("owner") or "")
        owner_pid = int(owner.get("pid") or 0)
        if reason == "closed":
            if who == "full":
                # Маркер отдан полной версии — не наш, не трогаем.
                self.emit("обслуживание ВЫКЛЮЧЕНО — вход больше не трогаю")
                return
            if owner_pid and owner_pid != os.getpid() and _pid_alive(owner_pid):
                # Маркер держит живая служба лайт-версии ⇒ стирать его нельзя:
                # служба продолжит обслуживать главный десктоп.
                self.emit("обслуживание ВЫКЛЮЧЕНО — вход больше не трогаю; маркер держит "
                          "служба лайт-версии (pid %d) — обслуживание продолжит она"
                          % owner_pid)
                return
        res = self.core.clear_owner(reason=reason)
        self.emit("обслуживание ВЫКЛЮЧЕНО — вход больше не трогаю; %s"
                  % res.get("note"))

    # ── проход ──────────────────────────────────────────────────────────────

    def run_once(self, force: bool = False) -> dict:
        """Один проход обслуживания (тот же путь, что у фонового работника)."""
        may, why = self.core.may_act()
        if not may and not force:
            self.emit("уступка: %s" % why)
            self._clear_error()
            return {"ok": True, "action": "уступка", "why": why}
        cool, cool_why = self.core.in_cooldown()
        hit = self.core.detect_exhaustion()
        # ⚠️ **Досрочная замена по остатку** (решение владельца 15.12.2026):
        # карточка пула в общей паре живёт ≈30 минут (расход ≈132,6 очка/мин),
        # и ждать отказа 50110 нельзя — нитка к тому моменту уже упала.
        # Проверяем остаток и меняем карточку заранее.
        try:
            probe = getattr(self.core, "balance_margin", None)
            margin = probe() if callable(probe) else {"swap": False, "why": ""}
        except Exception:  # noqa: BLE001 — проверка остатка не роняет окно
            margin = {"swap": False, "why": ""}
        proactive = bool(margin.get("swap"))
        if proactive:
            self.emit("остаток на исходе: %s" % margin.get("why"))
        if hit:
            self.emit("отказ по очкам: %s" % hit["why"])
        if cool and not hit and not proactive and not force:
            self.emit("кулдаун: %s" % cool_why)
            self._clear_error()
            return {"ok": True, "action": "кулдаун", "why": cool_why}
        try:
            res = self.core.renew(force=force)
        except Exception as exc:  # noqa: BLE001
            self._set_error("%s: %s" % (type(exc).__name__, exc))
            self.emit("ОШИБКА обслуживания: %s" % self._error["text"])
            return {"ok": False, "action": "ошибка", "why": self._error["text"]}
        # ⚠️ Ошибка **текущая**: успешный проход её сбрасывает (живой случай
        # 07.12.2026 — «залипшая» ошибка в индикаторе при живом входе).
        if res.get("ok"):
            self._clear_error()
        else:
            self._set_error(str(res.get("why") or "лечение не удалось"))
        self.emit("итог: %s — %s" % (res.get("action"), res.get("why")))
        return res

    # ── состояние (индикатор) ───────────────────────────────────────────────

    def _set_error(self, text: str) -> None:
        """Запомнить текущую ошибку (с временем)."""
        self._error = {"text": str(text or ""), "at_ms": int(time.time() * 1000)}

    def _clear_error(self) -> None:
        """Ошибки нет — состояние снова нормальное."""
        self._error = {}

    def refresh_facts(self) -> None:
        """Пересчитать факты о входе/ротации (для индикатора).

        ⚠️ Зовём **из фонового потока**: чтение состояния ходит к вендору и на
        главном потоке Tk заморозило бы окно.

        ⚠️ Лок: вендор отвечает не мгновенно ⇒ два потока (окно и служба) не
        должны стучаться к вендору одновременно.
        """
        if not self._facts_lock.acquire(timeout=20):
            return
        try:
            self._facts = self.core.service_facts()
        except Exception as exc:  # noqa: BLE001
            self._facts = {"error": "%s: %s" % (type(exc).__name__, exc)}
        finally:
            self._facts_lock.release()

    def facts(self) -> dict:
        """Последние прочитанные факты (без обращения к вендору)."""
        return dict(self._facts or {})

    def status(self) -> tuple[str, str]:
        """Индикатор: `(состояние, подпись)`.

        ⚠️ Состояние **пересчитывается** по текущим фактам, а не запоминает
        последнюю ошибку:
        * `on`  — «работает»: вход жив, приложение аутентифицировано, и
          ротацию ведёт живая лайт-версия (это окно или служба);
        * `err` — «ошибка»: сбой **текущий** (с причиной и временем);
        * `wait`— «ждёт»: ротацию ведёт **полная** версия (сработала защита) —
          это не сбой;
        * `off`— «выключен»: обслуживание не включено.
        """
        if self._error:
            text = self._error.get("text") or "неизвестно"
            at = _fmt_ms(int(self._error.get("at_ms") or 0))
            return ("err", "ошибка: %s (%s)" % (text, at))
        facts = self._facts or {}
        if facts.get("error"):
            return ("err", "ошибка: %s" % facts["error"])
        login_state = str(facts.get("login_state") or "")
        if login_state and login_state != STATE_ALIVE:
            # ⚠️ **Обрыв связи ≠ поломка входа** (живой случай 10.12.2026,
            # 10:20): токен был живым, но «до вендора не дошли» — это жёлтое
            # «ждёт», а не красная кнопка. Красное — только настоящий отказ.
            if login_state == STATE_NO_NETWORK:
                why = str(facts.get("state_why") or "до вендора не дошли")
                return ("wait", "ждёт: %s (%s)" % (login_state, why))
            return ("err", "вход не жив: %s" % login_state)
        app_status = str(facts.get("app_status") or "")
        if app_status and app_status != "authenticated":
            return ("err", "приложение не аутентифицировано: %s" % app_status)
        owner = str(facts.get("owner") or "")
        owner_pid = int(facts.get("owner_pid") or 0)
        owner_alive = bool(facts.get("owner_alive"))
        if owner == "lite" and owner_alive:
            # Лайт-версия обслуживает главный десктоп. Если это не наш
            # процесс, а служба — обслуживание всё равно идёт ⇒ зелёный.
            if owner_pid and owner_pid != os.getpid():
                return ("on", "работает: обслуживает служба лайт-версии (pid %d)" % owner_pid)
            return ("on", "работает")
        if owner == "full" and owner_alive:
            # Ротацию ведёт полная версия ⇒ лайт уступает (защита), но это не
            # сбой: обслуживание идёт, просто не нами.
            return ("wait", "ждёт: ротацию ведёт полная версия (pid %d)" % owner_pid)
        if owner == "lite" and not owner_alive:
            # Маркер остался от умершего процесса ⇒ по общему контракту
            # владельца нет: обслуживание должен взять тот, кто реально работает.
            if self.enabled:
                return ("on", "работает")
            return ("wait", "ждёт: владелец маркера (pid %s) не жив — ротацией "
                            "не владеет никто" % owner_pid)
        if not self.enabled:
            return ("off", "выключен")
        if facts.get("may_act") is False:
            return ("wait", "ждёт: %s" % (facts.get("why") or "ротацию ведёт другая версия"))
        return ("on", "работает")

    def probe(self) -> None:
        """Безопасная проба: читаем и спрашиваем, ничего не меняя."""
        st = self.core.read_state()
        self.emit("ПРОБА: профиль %s — %s" % (st.get("profile"),
                                             "виден" if st.get("exists") else "НЕТ"))
        self.emit("ПРОБА: аккаунт %s, состояние входа «%s», приложение «%s»"
                  % (st.get("email") or "—", st.get("state"), st.get("app_status")))
        alive, why = self.core.verify()
        self.emit("ПРОБА: вендор — %s" % ("токен жив (" + why + ")" if alive else why))
        hit = self.core.detect_exhaustion()
        self.emit("ПРОБА: отказ по очкам — %s" % (hit["why"] if hit else "свежих нет"))
        may, why2 = self.core.may_act()
        self.emit("ПРОБА: развод с полной версией — %s" % why2)

    # ── цикл ────────────────────────────────────────────────────────────────

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception as exc:  # noqa: BLE001 — работник не должен умирать
                self._set_error("%s: %s" % (type(exc).__name__, exc))
                self.emit("ОШИБКА прохода: %s" % self._error["text"])
            try:
                self.refresh_facts()
            except Exception:  # noqa: BLE001 — факты не обязаны
                pass
            self._stop.wait(self.interval)

    @property
    def last_error(self) -> str:
        """Текущая ошибка (пусто — ошибок нет)."""
        return str(self._error.get("text") or "")


# ─────────────────────────────────────────────────────────────────── окно

class LiteWindow(tk.Tk):
    """Окно: индикатор, две кнопки, журнал."""

    def __init__(self, core: LiteCore, journal: JournalFilter | None = None) -> None:
        super().__init__()
        self.core = core
        self.service = LiteService(core, on_line=None, journal_filter=journal)
        self.title("МиниГен — лайт-версия (обслуживание входа)")
        self.configure(bg="#1e1f24")
        self.resizable(True, True)
        self.geometry("%dx%d" % (WIN_W, WIN_H))
        try:
            self.iconname("МиниГен-лайт")
        except Exception:  # noqa: BLE001
            pass

        fg = "#e6e6e6"
        dim = "#9aa0aa"
        self._font_b = tkfont.Font(family="Segoe UI", size=11, weight="bold")
        self._font = tkfont.Font(family="Segoe UI", size=10)
        self._font_mono = tkfont.Font(family="Consolas", size=9)

        # ── шапка: индикатор состояния ────────────────────────────────────
        head = tk.Frame(self, bg="#1e1f24")
        head.pack(fill="x", padx=14, pady=(12, 6))
        self._dot = tk.Canvas(head, width=22, height=22, bg="#1e1f24",
                              highlightthickness=0, bd=0)
        self._dot.pack(side="left")
        self._dot_id = self._dot.create_oval(3, 3, 19, 19, fill="#6b7280", outline="")
        self._status = tk.Label(head, text="выключен", bg="#1e1f24", fg=dim,
                                font=self._font_b, anchor="w")
        self._status.pack(side="left", padx=(8, 0))
        self._profile_lbl = tk.Label(head, text="", bg="#1e1f24", fg=dim,
                                     font=self._font, anchor="e")
        self._profile_lbl.pack(side="right")

        # ── кнопки ─────────────────────────────────────────────────────────
        bar = tk.Frame(self, bg="#1e1f24")
        bar.pack(fill="x", padx=14, pady=(2, 8))
        self.btn_on = tk.Button(bar, text="Включить обслуживание", command=self.on_start,
                                font=self._font, padx=12, pady=5, bg="#2f6f4f", fg="#ffffff",
                                activebackground="#3a855f", relief="flat", cursor="hand2",
                                bd=0)
        self.btn_on.pack(side="left")
        self.btn_off = tk.Button(bar, text="Выключить обслуживание", command=self.on_stop,
                                 font=self._font, padx=12, pady=5, bg="#3a3d46", fg="#e6e6e6",
                                 activebackground="#464a55", relief="flat", cursor="hand2",
                                 bd=0, state="disabled")
        self.btn_off.pack(side="left", padx=(8, 0))
        self.btn_probe = tk.Button(bar, text="Проба (диагностика)", command=self.on_probe,
                                   font=self._font, padx=12, pady=5, bg="#3a3d46", fg="#e6e6e6",
                                   activebackground="#464a55", relief="flat", cursor="hand2",
                                   bd=0)
        self.btn_probe.pack(side="left", padx=(8, 0))

        # ── сводка по профилю ──────────────────────────────────────────────
        info = tk.Frame(self, bg="#25262c", bd=0, padx=10, pady=8)
        info.pack(fill="x", padx=14, pady=(0, 8))
        self._info = tk.Label(info, text="профиль не прочитан", bg="#25262c", fg=fg,
                              font=self._font, anchor="w", justify="left",
                              wraplength=WIN_W - 60)
        self._info.pack(fill="x")

        # ── журнал ─────────────────────────────────────────────────────────
        lbl = tk.Label(self, text="Журнал обслуживания", bg="#1e1f24", fg=dim,
                       font=self._font, anchor="w")
        lbl.pack(fill="x", padx=14)
        self._log = scrolledtext.ScrolledText(self, font=self._font_mono, bg="#15161a",
                                               fg="#cfd3da", insertbackground="#cfd3da",
                                               relief="flat", bd=0, height=14,
                                               wrap="word", state="disabled")
        self._log.pack(fill="both", expand=True, padx=14, pady=(4, 12))

        self._state = "off"
        self._closing = False
        #: Что сейчас нарисовано в карточке (перерисовываем только при смене).
        self._info_text = ""
        #: Когда сторож последний раз пробовал поднять службу.
        self._watchdog_at = 0.0
        #: Отметка «сторож окна не поднимает службу (правило владельца)» —
        #: пишем в журнал **один раз**, а не на каждом такте.
        self._watchdog_blocked = False
        #: Смещение в файле критических событий — с чего читать новые записи.
        self._journal_offset = 0
        self._journal_seeded = False
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        # ⚠️ Факты пересчитывает **окно**, а не нитка обслуживания: нитка может
        # быть выключена (обслуживание ведёт служба), а индикатор обязан
        # показывать правду. Фоновый поток ⇒ вендор не блокирует окно.
        self._facts_thread = threading.Thread(target=self._facts_loop,
                                              name="minigen-lite-facts", daemon=True)
        self._facts_thread.start()
        self.after(150, self._tick)
        self._refresh_info()

    # ── фоновый пересчёт фактов ──────────────────────────────────────────────

    def _facts_loop(self) -> None:
        """Пересчитывать факты, пока окно открыто (ход к вендору — здесь)."""
        while not self._closing:
            try:
                self.service.refresh_facts()
            except Exception:  # noqa: BLE001 — факты не обязаны
                pass
            try:
                self._watchdog()
            except Exception:  # noqa: BLE001 — сторож не должен мешать окну
                pass
            for _ in range(int(FACTS_REFRESH_SEC * 10)):
                if self._closing:
                    return
                time.sleep(0.1)

    def _watchdog(self) -> None:
        """Сторож: режим выбран «лайт», а владелец маркера умер ⇒ поднять службу.

        ⚠️ Живой случай 07.12.2026, 17:51 и 17:56: службу лайт-версии убивали
        **снаружи** (в журнале — ни строчки, stderr у службы — в DEVNULL), и
        ротацией не владел **никто**: главный десктоп остался без присмотра.
        Окно — единственный, кто всегда на месте ⇒ оно и поднимает службу
        заново (тем же способом, что и кнопка в панели МиниГена).

        ⚠️ Не вмешиваемся, если: режим не «лайт» (маркер отсутствует или отдан
        полной версии — это выбор владельца), владелец жив, обслуживание ведёт
        само окно, либо служба жива (маркер заберёт она).

        ⚠️ **Правило владельца (18.12.2026)**: лайт-версия только подменяет
        аккаунт ⇒ самовосстановление (подъём службы) спрашивает то же правило,
        что и восстановитель. Иначе окно было бы вторым путём, обходящим
        словарь `ALLOWED`.
        """
        if not policy_allows("self_rescue"):
            if not self._watchdog_blocked:
                self._watchdog_blocked = True
                self.service.emit("службу не поднимаю: %s" % policy_why("self_rescue"))
            return
        facts = self.service.facts()
        # ⚠️ Служба — долговременный держатель ротации (переживает закрытие
        # окна). Поэтому поднимаем её, когда её **нет**, а не когда «окно
        # ведёт обслуживание само».
        daemons = self.core.lite_daemon_pids()
        if not need_service(facts, self.service.enabled, bool(daemons)):
            return
        now = time.time()
        if now - self._watchdog_at < WATCHDOG_RETRY_SEC:
            return
        daemon = _HERE / "minigen_lite_daemon.py"
        if not daemon.is_file():
            return
        self._watchdog_at = now
        try:
            if daemons:
                return                      # служба жива — маркер заберёт она
            flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
                     | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                     | getattr(subprocess, "CREATE_NO_WINDOW", 0))
            proc = subprocess.Popen(
                [sys.executable, str(daemon), "--daemon", "--take"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=flags)
        except Exception as exc:  # noqa: BLE001
            self.service.emit("ошибка обслуживания: службу не поднять: %s" % exc)
            return
        self.service.emit("служба лайт-версии запущена окном (pid %d) — владелец "
                          "маркера умер, обслуживание возвращено" % proc.pid)

    # ── отрисовка ───────────────────────────────────────────────────────────

    def _set_state(self, state: str, text: str = "") -> None:
        colors = {"on": "#3fb950", "off": "#6b7280", "err": "#f85149",
                  "wait": "#d29922"}
        self._state = state
        self._dot.itemconfigure(self._dot_id, fill=colors.get(state, "#6b7280"))
        if state == "on":
            self._status.config(text=text or "работает", fg="#3fb950")
        elif state == "err":
            self._status.config(text=text or "ошибка", fg="#f85149")
        elif state == "wait":
            self._status.config(text=text or "ждёт", fg="#d29922")
        else:
            self._status.config(text=text or "выключен", fg="#9aa0aa")
        self.btn_on.config(state="disabled" if state == "on" else "normal")
        self.btn_off.config(state="normal" if state == "on" else "disabled")

    # ── журнал окна: только критические события ────────────────────────────

    def _refresh_journal(self) -> None:
        """Показать новые **критические** записи журнала.

        ⚠️ Панель читает отдельный файл критических событий
        (`minigen-lite-critical.log`). Поэтому в окно попадают и события
        службы (она пишет в тот же файл), а не только то, что сделало окно.

        ⚠️ Основной журнал (`minigen-lite.log`) при этом **не урезается**:
        промежуточные состояния («итог: лечить нечего…», «кулдаун: …») остаются
        в файле и в общей истории — их просто не видно в панели.
        """
        path = self.core.state_dir / LITE_CRITICAL_LOG_FILE
        try:
            size = path.stat().st_size
        except OSError:
            return
        if size < self._journal_offset:      # файл переписали — начинаем заново
            self._journal_offset = 0
            self._journal_seeded = False
        if self._journal_offset == 0 and not self._journal_seeded:
            # при первом открытии — последние N записей, а не вся история
            lines = read_critical_journal(self.core.state_dir, JOURNAL_CRITICAL_LINES)
            self._log_lines(lines)
            try:
                self._journal_offset = path.stat().st_size
            except OSError:
                self._journal_offset = 0
            self._journal_seeded = True
            return
        if size == self._journal_offset:
            return
        try:
            with path.open("r", encoding="utf-8") as fh:
                fh.seek(self._journal_offset)
                chunk = fh.read()
                self._journal_offset = fh.tell()
        except OSError:
            return
        new_lines = [ln for ln in chunk.splitlines() if ln.strip()]
        if new_lines:
            self._log_lines(new_lines)

    def _log_lines(self, lines: list[str]) -> None:
        """Дописать строки в журнал окна (держим последние JOURNAL_CRITICAL_LINES)."""
        if not lines:
            return
        self._log.config(state="normal")
        for line in lines:
            self._log.insert("end", line + "\n")
        total = int(self._log.index("end-1c").split(".")[0])
        if total > JOURNAL_CRITICAL_LINES:
            self._log.delete("1.0", "%d.0" % (total - JOURNAL_CRITICAL_LINES))
        self._log.see("end")
        self._log.config(state="disabled")

    def _refresh_info(self) -> None:
        """Сводка по профилю и ротации — из последних прочитанных фактов.

        ⚠️ Только из кэша: чтение состояния ходит к вендору, а это главный
        поток Tk ⇒ нельзя (окно замрёт). Факты пересчитывает фоновой поток
        окна — он работает, даже когда нитка обслуживания выключена.
        """
        facts = self.service.facts()
        if facts.get("error"):
            self._set_state("err", "ошибка: %s" % facts["error"])
            return
        if not facts:
            text = "профиль не прочитан"
            if text != self._info_text:
                self._info.config(text=text)
                self._info_text = text
            return
        self._profile_lbl.config(text=facts.get("profile", ""))
        owner = str(facts.get("owner") or "")
        owner_pid = int(facts.get("owner_pid") or 0)
        owner_alive = bool(facts.get("owner_alive"))
        may = facts.get("may_act")
        why = str(facts.get("why") or "")
        if owner == "lite":
            who = "лайт-версия (pid %s)" % owner_pid
            tail = ("обслуживание идёт" if owner_alive
                    else "владелец не жив — ротацией не владеет никто")
        elif owner == "full":
            who = "полная версия (pid %s)" % owner_pid if owner_alive else "полная версия"
            tail = ("обслуживание ведёт полная версия" if owner_alive
                    else "её демон не запущен — ротацией не владеет никто")
        else:
            who = "не назначен"
            tail = "лайт действует" if may else (why or "режим не выбран")
        text = (
            "аккаунт: %-28s состояние входа: %-22s\n"
            "приложение: %-22s поколение: %-6s очки сегодня: %s (забрано: %s)\n"
            "ротацией главного десктопа владеет: %s — %s"
            % (facts.get("email") or "—", facts.get("login_state") or "—",
               facts.get("app_status") or "—", facts.get("generation"),
               facts.get("points_today"), facts.get("claimed_today"),
               who, tail))
        if text != self._info_text:
            self._info.config(text=text)
            self._info_text = text

    # ── кнопки ──────────────────────────────────────────────────────────────

    def on_start(self) -> None:
        self.service.start()
        self._refresh_info()

    def on_stop(self) -> None:
        self.service.stop()
        self._refresh_info()

    def on_probe(self) -> None:
        # ⚠️ Проба сама пишет в журнал («ПРОБА: …») — эти строки критические,
        # поэтому окно покажет их из файла. Отдельной строки-заглушки не нужно.
        threading.Thread(target=self.service.probe, daemon=True).start()

    def on_close(self) -> None:
        self._closing = True
        try:
            if self.service.enabled:
                # ⚠️ Окно закрыли — это **не** «выключить обслуживание»:
                # обслуживание должен продолжить тот, кто ещё жив (служба
                # лайт-версии), а не отданный «полной версии», которой нет.
                self.service.stop(reason="closed")
        except Exception:  # noqa: BLE001
            pass
        self.destroy()

    # ── такт окна ───────────────────────────────────────────────────────────

    def _tick(self) -> None:
        if self._closing:
            return
        self._refresh_journal()
        self._refresh_info()
        state, text = self.service.status()
        self._set_state(state, text)
        self.after(250, self._tick)


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Окно лайт-версии МиниГена")
    ap.add_argument("--profile", default="")
    ap.add_argument("--switch", default="")
    ap.add_argument("--state-dir", default="")
    ap.add_argument("--interval", type=int, default=CHECK_INTERVAL_SEC)
    args = ap.parse_args(argv)
    # ⚠️ **Журнал — общий для окна и ядра.** Ядро пишет сюда свои шаги
    # («отказ по очкам: …», «получение свежего аккаунта: …», «применение
    # входа: …», «проверка входа вендором: …»). Раньше эти строки **терялись**:
    # колбэк журнала не был подключён, и оператор не видел ни отказа по
    # очкам, ни факта смены аккаунта — только «итог: лечить нечего…».
    state_dir = Path(args.state_dir) if args.state_dir else STATE_DIR
    journal = JournalFilter()
    core = LiteCore(profile_dir=args.profile or None,
                    switch_path=args.switch or None,
                    state_dir=args.state_dir or None,
                    log=lambda msg: append_journal(msg, state_dir, journal))

    # ⚠️ **Второе окно не поднимается** (заказ владельца 08.12: «второй
    # экземпляр не поднимается, если служба уже жива»). Развод по маркеру
    # запретил бы второму окну *трогать вход*, но окно всё равно открылось бы
    # (два окна у владельца, и одно из них уступает другому). Лок закрывает и
    # окно: второе честно уходит.
    got, lock_why = core.acquire_instance_lock(INSTANCE_LOCK_NAME)
    if not got:
        append_journal("окно не поднято: %s" % lock_why, state_dir, journal)
        return 0

    win = LiteWindow(core, journal=journal)
    win.service.interval = max(10, args.interval)
    try:
        win.mainloop()
    finally:
        core.release_instance_lock(INSTANCE_LOCK_NAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
