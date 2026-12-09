# -*- coding: utf-8 -*-
"""Переключатель обслуживания главного десктопа: полная версия ↔ лайт-версия.

Маркер — **тот же файл**, что и у лайт-версии:
`%LOCALAPPDATA%\\mcode-web\\minigen-account-owner.json`

```json
{"owner": "lite" | "full", "pid": 0, "since_ms": 0, "profile": "", "note": ""}
```

* `owner=lite` + **живой** `pid` ⇒ ротацию главного десктопа ведёт лайт-версия,
  а полная версия (`minimax-autheal.py`) главный десктоп не трогает вовсе;
* `owner=full` ⇒ ведёт полная версия (обычное состояние).

⚠️ Правило «живой pid» — не украшение: мёртвый владелец ⇒ маркер считается
пустым, и ротацию забирает та версия, которая реально работает. Поэтому
кнопка в панели ставит маркер **вместе с живым процессом-владельцем**, а
служба лайт-версии (`minigen_lite_daemon.py`) держит маркер, пока жива.

Зачем кнопка в основной версии (заказ владельца 07.12.2026): обслуживание
главного десктопа переведено на лайт-версию, и переключать режим вручную
(правкой файла) — неправильно. Кнопка делает то же, что окно лайт-версии,
но из основной панели.

⚠️ Ничего не удаляем: маркер переписывается (файл остаётся на месте).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

#: Папка состояния сторожей МиниГена — там же лежит маркер владельца.
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "mcode-web"
#: Маркер владельца ротации (общий с лайт-версией).
OWNER_FILE = STATE_DIR / "minigen-account-owner.json"
#: Куда стоит лайт-версия (её ставит `tools/minigen-lite/install.ps1`).
LITE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "minigen-lite"
#: Служба лайт-версии (без окна).
LITE_DAEMON = LITE_DIR / "minigen_lite_daemon.py"
#: Профиль по умолчанию — тот, чей вход обслуживает лайт-версия.
MAIN_PROFILE = Path(os.environ.get("MINIMAX_MAIN_DIR") or (Path.home() / ".minimax"))

#: Сколько ждём, пока служба лайт-версии возьмёт маркер на себя.
TAKE_TIMEOUT = 25
#: Сколько ждём, пока служба лайт-версии сама выйдет (маркер вернули полной).
RELEASE_TIMEOUT = 20


# ────────────────────────────────────────────────────────── маркер

def read_owner() -> dict:
    """Маркер владельца ротации (пусто — если его нет или он битый)."""
    try:
        data = json.loads(OWNER_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_owner(owner: str, note: str = "", pid: int = 0) -> bool:
    """Записать маркер владельца ротации.

    `pid=0` — «живого владельца нет» (обычное состояние полной версии).
    """
    data = {
        "owner": owner,
        "pid": int(pid or 0),
        "since_ms": int(time.time() * 1000),
        "profile": str(MAIN_PROFILE),
        "note": note,
    }
    try:
        OWNER_FILE.parent.mkdir(parents=True, exist_ok=True)
        OWNER_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                               encoding="utf-8")
    except OSError:
        return False
    return True


# ────────────────────────────────────────────────────────── процессы

def pid_alive(pid: int) -> bool:
    """Жив ли процесс с таким pid.

    ⚠️ На Windows `os.kill(pid, 0)` **убивает** процесс ⇒ тут только WinAPI
    (`OpenProcess`/`GetExitCodeProcess`). На других системах — обычная проверка.
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, pid)  # QUERY_LIMITED
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return code.value == 259  # STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 — не смогли проверить ⇒ считаем живым
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def lite_processes() -> list[dict]:
    """Живые процессы лайт-версии: `{"pid", "daemon", "cmd"}`.

    `daemon=True` — это служба (`--daemon`), а не окно.
    """
    ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
          "Where-Object { $_.CommandLine -match 'minigen_lite' } | "
          "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }")
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001 — не смогли посмотреть ⇒ пусто
        return []
    res: list[dict] = []
    for line in (out.stdout or "").splitlines():
        line = line.strip()
        if not line or "|" not in line:
            continue
        pid_text, _, cmd = line.partition("|")
        try:
            pid = int(pid_text.strip())
        except ValueError:
            continue
        if not pid_alive(pid):
            continue
        res.append({"pid": pid, "daemon": "--daemon" in cmd, "cmd": cmd.strip()})
    return res


def _pythonw() -> str:
    """Интерпретатор без окна консоли (для службы)."""
    exe = str(sys.executable or "")
    if exe.lower().endswith("pythonw.exe"):
        return exe
    candidate = Path(exe).with_name("pythonw.exe")
    if candidate.is_file():
        return str(candidate)
    return exe


def start_lite_daemon(take: bool = False) -> tuple[bool, str]:
    """Поднять службу лайт-версии (без окна). Возвращает `(ок, пояснение)`.

    `take=True` — служба **перехватывает** ротацию, даже если маркер сейчас
    отдан полной версии (иначе она бы вышла, увидев `owner=full`).
    """
    if not LITE_DAEMON.is_file():
        return False, ("служба лайт-версии не установлена (%s нет) — "
                       "поставь лайт-версию (tools/minigen-lite/install.ps1)" % LITE_DAEMON)
    running = [p for p in lite_processes() if p.get("daemon")]
    if running and not take:
        return True, "служба лайт-версии уже работает (pid %s)" % running[0]["pid"]
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0)
             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
             | getattr(subprocess, "CREATE_NO_WINDOW", 0))
    argv = [_pythonw(), str(LITE_DAEMON), "--daemon"]
    if take:
        argv.append("--take")
    try:
        proc = subprocess.Popen(argv,
                                cwd=str(LITE_DAEMON.parent),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=flags)
    except OSError as exc:
        return False, "службу лайт-версии не поднять: %s" % exc
    return True, "служба лайт-версии поднята (pid %s)" % proc.pid


def stop_lite_daemon() -> tuple[bool, str]:
    """Остановить службу лайт-версии (её же маркер должен отпустить сам)."""
    running = [p for p in lite_processes() if p.get("daemon")]
    if not running:
        return True, "службы лайт-версии не было"
    pids = [int(p["pid"]) for p in running]
    deadline = time.time() + RELEASE_TIMEOUT
    while time.time() < deadline:
        alive = [pid for pid in pids if pid_alive(pid)]
        if not alive:
            return True, "служба лайт-версии вышла сама (маркер вернули полной версии)"
        time.sleep(1.0)
    # Служба не вышла — останавливаем процесс (он наш, его мы и подняли).
    for pid in pids:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    return True, "служба лайт-версии остановлена"


# ────────────────────────────────────────────────────────── состояние и переключение

def status() -> dict:
    """Кто ведёт обслуживание главного десктопа сейчас."""
    owner = read_owner()
    pid = int(owner.get("pid") or 0)
    alive = pid_alive(pid)
    who = str(owner.get("owner") or "")
    procs = lite_processes()
    daemon = [p for p in procs if p.get("daemon")]
    window = [p for p in procs if not p.get("daemon")]
    if who == "lite" and alive:
        service = "лайт-версия"
    elif who == "lite" and not alive:
        service = "никто (маркер лайта указывает на умерший процесс)"
    else:
        service = "полная версия"
    return {
        "owner": who or "full",
        "pid": pid,
        "alive": alive,
        "since_ms": int(owner.get("since_ms") or 0),
        "note": str(owner.get("note") or ""),
        "profile": str(owner.get("profile") or ""),
        "service": service,
        "lite_installed": LITE_DAEMON.is_file(),
        "lite_daemon_running": bool(daemon),
        "lite_window_running": bool(window),
        "lite_processes": procs,
    }


def switch(target: str) -> dict:
    """Переключить обслуживание главного десктопа.

    `target="lite"` ⇒ ротацию ведёт лайт-версия (поднимаем её службу, если её
    нет, и ждём живого владельца маркера).
    `target="full"` ⇒ ротацию ведёт полная версия (маркер возвращается, служба
    лайт-версии выходит сама).

    Возвращает `{"ok", "why", "status"}`.
    """
    if target not in ("lite", "full"):
        return {"ok": False, "why": "надо lite или full, а не «%s»" % target, "status": status()}
    if target == "lite":
        if not LITE_DAEMON.is_file():
            return {"ok": False,
                    "why": ("лайт-версия не установлена (%s нет) — поставь её "
                            "(tools/minigen-lite/install.ps1)" % LITE_DAEMON),
                    "status": status()}
        # ⚠️ Порядок важен. Маркер ставит **сама служба** (`--take`): она
        #    пишет `owner=lite` вместе со своим живым pid одной записью ⇒
        #    полная версия видит «лайт» и отдаёт главный десктоп сразу.
        #    Если бы маркер поставили заранее (pid=0), полная версия ещё
        #    секунду-другую считала бы десктоп своим ⇒ две смены подряд.
        #    ⚠️ В первой версии кнопки маркер вообще не ставился: служба
        #    стартовала, видела `owner=full` и выходила сама — переключение
        #    не срабатывало.
        running = [p for p in lite_processes() if p.get("daemon")]
        cur = read_owner()
        if (str(cur.get("owner") or "") == "lite"
                and pid_alive(int(cur.get("pid") or 0))):
            # Уже есть живой владелец маркера — второй экземпляр не поднимаем
            # (две копии жегли бы аккаунты из пула подряд).
            return {"ok": True,
                    "why": "ротацию главного десктопа уже ведёт лайт-версия (pid %s)"
                           % cur.get("pid"),
                    "status": status()}
        if running:
            # Служба жива, но маркер не её ⇒ она вот-вот выйдет (увидит
            # `owner=full`). Останавливаем её и поднимаем заново с `--take` —
            # иначе переключение упирается в ожидание.
            stop_lite_daemon()
            time.sleep(1.0)
        ok, why = start_lite_daemon(take=True)
        if not ok:
            return {"ok": False, "why": why, "status": status()}
        # Ждём, пока маркер укажет на живого владельца (служба или окно).
        deadline = time.time() + TAKE_TIMEOUT
        while time.time() < deadline:
            owner = read_owner()
            if (str(owner.get("owner") or "") == "lite"
                    and pid_alive(int(owner.get("pid") or 0))):
                return {"ok": True, "why": "ротацию главного десктопа ведёт лайт-версия (%s)"
                        % why,
                        "status": status()}
            time.sleep(1.0)
        return {"ok": False,
                "why": ("служба лайт-версии не взяла маркер за %d с (%s) — смотри "
                        "%%LOCALAPPDATA%%\\mcode-web\\minigen-lite.log"
                        % (TAKE_TIMEOUT, why)),
                "status": status()}
    # ── возврат полной версии
    if not write_owner("full", "обслуживание вернули основной версии", pid=0):
        return {"ok": False, "why": "маркер не записался", "status": status()}
    stopped, why2 = stop_lite_daemon()
    return {"ok": True,
            "why": "ротацию главного десктопа ведёт полная версия (%s)" % why2,
            "status": status()}


def main(argv: list[str] | None = None) -> int:
    """Служебный запуск: `python minigen_owner.py status|switch lite|full`."""
    import argparse
    ap = argparse.ArgumentParser(description="Переключатель обслуживания главного десктопа")
    ap.add_argument("action", nargs="?", default="status",
                    help="status | switch lite | switch full")
    args = ap.parse_args(argv)
    action = str(args.action or "status").strip()
    if action == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return 0
    if action.startswith("switch"):
        parts = action.split()
        target = parts[1] if len(parts) > 1 else ""
        res = switch(target)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("ok") else 1
    print("не понимаю: %s" % action)
    return 2


if __name__ == "__main__":
    sys.exit(main())
