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
import queue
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
    LITE_LOG_FILE,
    STATE_DIR,
    _fmt_ms,
)

#: Как часто фоновый работник смотрит на профиль.
CHECK_INTERVAL_SEC = 60
#: Сколько строк журнала держим в окне.
JOURNAL_LINES = 300
#: Ширина окна.
WIN_W = 760
WIN_H = 560


# ─────────────────────────────────────────────────────────── фоновый работник

class LiteService:
    """Фоновый работник: следит за профилем и меняет вход при отказе по очкам.

    Работает в отдельном потоке; в окно отдаёт строки через очередь.
    """

    def __init__(self, core: LiteCore, interval: int = CHECK_INTERVAL_SEC,
                 on_line=None) -> None:
        self.core = core
        self.interval = max(10, int(interval))
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._enabled = False
        self._lock = threading.Lock()
        self._last_error = ""
        self._on_line = on_line

    # ── журнал ──────────────────────────────────────────────────────────────

    def emit(self, msg: str) -> None:
        """Строка в журнал окна и в файл журнала."""
        stamp = _fmt_ms(int(time.time() * 1000))
        line = "[%s] %s" % (stamp, msg)
        try:
            self._queue.put(line)
        except Exception:  # noqa: BLE001
            pass
        if self._on_line:
            try:
                self._on_line(line)
            except Exception:  # noqa: BLE001
                pass
        try:
            path = STATE_DIR / LITE_LOG_FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass

    def drain(self) -> list[str]:
        """Забрать накопившиеся строки (вызывает окно)."""
        out = []
        while True:
            try:
                out.append(self._queue.get_nowait())
            except queue.Empty:
                break
        return out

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

    def stop(self) -> None:
        """Выключить обслуживание."""
        with self._lock:
            if not self._enabled:
                return
            self._enabled = False
        self._stop.set()
        self.core.clear_owner()
        self.emit("обслуживание ВЫКЛЮЧЕНО — вход больше не трогаю")

    # ── проход ──────────────────────────────────────────────────────────────

    def run_once(self, force: bool = False) -> dict:
        """Один проход обслуживания (тот же путь, что у фонового работника)."""
        may, why = self.core.may_act()
        if not may and not force:
            self.emit("уступка: %s" % why)
            return {"ok": True, "action": "уступка", "why": why}
        cool, cool_why = self.core.in_cooldown()
        hit = self.core.detect_exhaustion()
        if hit:
            self.emit("отказ по очкам: %s" % hit["why"])
        if cool and not hit and not force:
            self.emit("кулдаун: %s" % cool_why)
            return {"ok": True, "action": "кулдаун", "why": cool_why}
        try:
            res = self.core.renew(force=force)
        except Exception as exc:  # noqa: BLE001
            self._last_error = "%s: %s" % (type(exc).__name__, exc)
            self.emit("ОШИБКА обслуживания: %s" % self._last_error)
            return {"ok": False, "action": "ошибка", "why": self._last_error}
        self._last_error = "" if res.get("ok") else str(res.get("why") or "")
        self.emit("итог: %s — %s" % (res.get("action"), res.get("why")))
        return res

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
                self._last_error = "%s: %s" % (type(exc).__name__, exc)
                self.emit("ОШИБКА прохода: %s" % self._last_error)
            self._stop.wait(self.interval)

    @property
    def last_error(self) -> str:
        return self._last_error


# ─────────────────────────────────────────────────────────────────── окно

class LiteWindow(tk.Tk):
    """Окно: индикатор, две кнопки, журнал."""

    def __init__(self, core: LiteCore) -> None:
        super().__init__()
        self.core = core
        self.service = LiteService(core, on_line=None)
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
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(150, self._tick)
        self._refresh_info()

    # ── отрисовка ───────────────────────────────────────────────────────────

    def _set_state(self, state: str, text: str = "") -> None:
        colors = {"on": "#3fb950", "off": "#6b7280", "err": "#f85149"}
        self._state = state
        self._dot.itemconfigure(self._dot_id, fill=colors.get(state, "#6b7280"))
        if state == "on":
            self._status.config(text=text or "работает", fg="#3fb950")
        elif state == "err":
            self._status.config(text=text or "ошибка", fg="#f85149")
        else:
            self._status.config(text=text or "выключен", fg="#9aa0aa")
        self.btn_on.config(state="disabled" if state == "on" else "normal")
        self.btn_off.config(state="normal" if state == "on" else "disabled")

    def _log_line(self, line: str) -> None:
        self._log.config(state="normal")
        self._log.insert("end", line + "\n")
        lines = int(self._log.index("end-1c").split(".")[0])
        if lines > JOURNAL_LINES:
            self._log.delete("1.0", "%d.0" % (lines - JOURNAL_LINES))
        self._log.see("end")
        self._log.config(state="disabled")

    def _refresh_info(self) -> None:
        """Прочитать профиль и показать сводку (только чтение)."""
        try:
            st = self.core.read_state()
        except Exception as exc:  # noqa: BLE001
            self._set_state("err", "ошибка")
            self._log_line("не удалось прочитать профиль: %s" % exc)
            return
        self._profile_lbl.config(text=st.get("profile", ""))
        may, why = self.core.may_act()
        owner = self.core.read_owner()
        who = str(owner.get("owner") or "") or "не назначен"
        self._info.config(text=(
            "аккаунт: %-28s состояние входа: %-22s\n"
            "приложение: %-22s поколение: %-6s очки сегодня: %s (забрано: %s)\n"
            "ротацией главного десктопа владеет: %s — %s"
            % (st.get("email") or "—", st.get("state") or "—",
               st.get("app_status") or "—", st.get("generation"),
               st.get("points_today"), st.get("claimed_today"),
               who, "лайт действует" if may else why)))

    # ── кнопки ──────────────────────────────────────────────────────────────

    def on_start(self) -> None:
        self.service.start()
        self._set_state("on", "работает")
        self._refresh_info()

    def on_stop(self) -> None:
        self.service.stop()
        self._set_state("off", "выключен")
        self._refresh_info()

    def on_probe(self) -> None:
        self._log_line("— проба запущена —")
        threading.Thread(target=self.service.probe, daemon=True).start()

    def on_close(self) -> None:
        self._closing = True
        try:
            if self.service.enabled:
                self.service.stop()
        except Exception:  # noqa: BLE001
            pass
        self.destroy()

    # ── такт окна ───────────────────────────────────────────────────────────

    def _tick(self) -> None:
        if self._closing:
            return
        for line in self.service.drain():
            self._log_line(line)
        err = self.service.last_error
        if self.service.enabled:
            self._set_state("err", "ошибка") if err else self._set_state("on", "работает")
        elif err:
            self._set_state("err", "ошибка")
        self.after(250, self._tick)


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Окно лайт-версии МиниГена")
    ap.add_argument("--profile", default="")
    ap.add_argument("--switch", default="")
    ap.add_argument("--state-dir", default="")
    ap.add_argument("--interval", type=int, default=CHECK_INTERVAL_SEC)
    args = ap.parse_args(argv)
    core = LiteCore(profile_dir=args.profile or None,
                    switch_path=args.switch or None,
                    state_dir=args.state_dir or None)
    win = LiteWindow(core)
    win.service.interval = max(10, args.interval)
    win.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
