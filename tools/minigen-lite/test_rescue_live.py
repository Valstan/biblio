# -*- coding: utf-8 -*-
"""Живая проверка восстановителя: сторож упал ⇒ восстановитель его поднял.

Заказ владельца (09.12.2026, 23:35): *«Надо тебе какой-то запасной вариант
иметь, который мог бы… чтобы аккаунты начали дальше сменяться… чтобы кто-то
мог всё восстановить и запустить тебя по новой»*.

Что делает эта проверка (по шагам):

1. запоминает pid живой службы лайт-версии;
2. **убивает только службу** лайт-версии (`minigen_lite_daemon.py`) — так же,
   как она падает в бою; десктоп по умолчанию и окно лайт-версии **не трогаем**;
3. запускает восстановитель (`--once`) — он видит: пульс не подтверждён,
   службы нет ⇒ заминка ⇒ **поднимает лайт-МиниГен**;
4. проверяет, что служба **снова жива**, и что десктоп по умолчанию **тот же
   самый** (его не перезапускали).

⚠️ **Границы проверки.** Убивается и поднимается **только** лайт-версия.
Десктоп по умолчанию (в т.ч. PID 3316) не закрывается и не перезапускается —
проверка это **контролирует** (сверяет pid до и после).

Запуск:

    python tools\\minigen-lite\\test_rescue_live.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

from minigen_lite_core import LiteCore  # noqa: E402
import minigen_lite_rescue as rescue  # noqa: E402


def _pids_by_match(pattern: str) -> list[int]:
    """pid живых процессов по строке в командной строке (без консоли)."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
          "Where-Object { $_.CommandLine -match '%s' } | "
          "ForEach-Object { $_.ProcessId }" % pattern)
    out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, text=True, timeout=30,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    pids: list[int] = []
    for line in (out.stdout or "").splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def _desktop_main() -> tuple[int, object]:
    """Главный процесс десктопа по умолчанию и время его старта.

    ⚠️ У десктопа **много** процессов (renderer/gpu/crashpad) — они
    появляются и исчезают сами ⇒ сравнивать их *наборы* бессмысленно.
    Главный процесс — тот, что стартовал **раньше всех** (он и переживает
    остальных). Именно его нельзя трогать.
    """
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Get-Process -Name 'MiniMax Code' -ErrorAction SilentlyContinue | "
         "Select-Object Id, StartTime | Sort-Object StartTime | "
         "ConvertTo-Json -Compress"],
        capture_output=True, text=True, timeout=30,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        data = json.loads(out.stdout or "[]")
    except ValueError:
        return 0, None
    if isinstance(data, dict):
        data = [data]
    if not data:
        return 0, None
    first = data[0]
    return int(first.get("Id") or 0), first.get("StartTime")


def _age_pulse_ack(minutes: int) -> bool:
    """Сделать вид, что подтверждения пульса нет уже `minutes` минут.

    ⚠️ Это **подделка молчания канала**: ровно то, что будет в бою, если
    лайт-версия зависла и перестала подтверждать пульс. Файл подтверждения —
    **наш собственный** (`minigen-lite-pulse.json`), не состояние программы
    MiniMax Code ⇒ трогать его безопасно.
    """
    import minigen_lite_pulse as pulse
    path = pulse.pulse_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    data["at_ms"] = int(time.time() * 1000) - minutes * 60 * 1000
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return True


def main() -> int:
    core = LiteCore()
    report: dict = {"steps": []}

    def step(name: str, ok: bool, detail: str = "") -> None:
        report["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
        print("[%s] %s — %s" % ("OK " if ok else "СБОЙ", name, detail),
              flush=True)

    # ── 1. исходное состояние ───────────────────────────────────────────────
    daemon_before = core.lite_daemon_pids()
    gui_before = core.lite_gui_pids()
    main_pid_before, main_start_before = _desktop_main()
    step("исходное состояние", bool(daemon_before),
         "служба=%s окно=%s главный процесс десктопа=%s (с %s)"
         % (daemon_before, gui_before, main_pid_before, main_start_before))
    if not daemon_before:
        print("службы лайт-версии нет — проверять нечего", flush=True)
        return 1

    # ── 2. сбой: служба лайт-версии остановлена + канал пульса молчит ──────
    for pid in daemon_before:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                       capture_output=True, timeout=20,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    time.sleep(3)
    daemon_after_kill = core.lite_daemon_pids()
    step("служба лайт-версии остановлена (сбой смоделирован)",
         not daemon_after_kill,
         "служба после остановки: %s" % (daemon_after_kill or "нет"))
    aged = _age_pulse_ack(31)
    step("канал пульса молчит 31 минуту (как в бою при зависшей лайт-версии)",
         aged, "подтверждение пульса отодвинуто на 31 минуту назад")
    main_pid_mid, main_start_mid = _desktop_main()
    step("главный процесс десктопа не тронут (тот же pid и то же время старта)",
         main_pid_mid == main_pid_before and main_start_mid == main_start_before,
         "десктоп: pid %s (был %s), старт %s (был %s)"
         % (main_pid_mid, main_pid_before, main_start_mid, main_start_before))

    # ── 3. восстановитель ──────────────────────────────────────────────────
    started = time.time()
    # ⚠️ `--no-nudge`: восстановление идёт полностью, но **пинка в чат
    # главного агента не уходит** — не мешаем текущей работе в его чате
    # (сам пинок проверяется приёмкой на стенде).
    proc = subprocess.run(
        [sys.executable, "-m", "minigen_lite_rescue", "--once", "--no-nudge"],
        cwd=str(_HERE), capture_output=True, text=True, timeout=180,
        encoding="utf-8", errors="replace")
    elapsed = time.time() - started
    step("восстановитель отработал", proc.returncode == 0,
         "rc=%s за %.1f с" % (proc.returncode, elapsed))
    try:
        rep = json.loads(proc.stdout or "{}")
    except ValueError:
        rep = {}
    report["rescuer_report"] = rep
    step("восстановитель увидел потерю связи", bool(rep.get("trigger")),
         str(rep.get("trigger") or "триггер не сработал"))
    step("восстановитель проверил связь с MiniMax",
         bool((rep.get("vendor") or {}).get("ok")),
         str((rep.get("vendor") or {}).get("why") or ""))
    step("восстановитель поднял лайт-МиниГен",
         any("лайт" in a for a in (rep.get("actions") or [])),
         "; ".join(rep.get("actions") or []))

    # ── 4. служба снова жива? ───────────────────────────────────────────────
    time.sleep(5)
    daemon_after = core.lite_daemon_pids()
    step("служба лайт-версии поднята", bool(daemon_after),
         "служба после восстановления: %s (была %s)"
         % (daemon_after or "нет", daemon_before))

    # ── 5. десктоп по умолчанию — тот же самый, окно — живое ───────────────
    main_pid_after, main_start_after = _desktop_main()
    step("главный процесс десктопа НЕ перезапущен",
         main_pid_after == main_pid_before and main_start_after == main_start_before,
         "десктоп: pid %s, старт %s" % (main_pid_after, main_start_after))
    gui_after = core.lite_gui_pids()
    step("окно лайт-версии живое", bool(gui_after),
         "окно: %s" % (gui_after or "нет"))

    # ── 6. пульс снова ходит: канал восстановлен ────────────────────────────
    time.sleep(70)
    import minigen_lite_pulse as pulse
    pstat = pulse.pulse_status()
    step("пульс снова подтверждается (канал связи восстановлен)",
         not pstat.get("stale"),
         "возраст подтверждения: %s с" % pstat.get("age_sec"))

    print("")
    print("=" * 68)
    print("ИТОГ: %s" % ("все шаги прошли" if all(s["ok"] for s in report["steps"])
                       else "есть проваленные шаги"))
    print("=" * 68)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if all(s["ok"] for s in report["steps"]) else 1


if __name__ == "__main__":
    sys.exit(main())
