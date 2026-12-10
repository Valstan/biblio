# -*- coding: utf-8 -*-
"""Разложить правку сигнала смены аккаунта на боевую машину.

⚠️ **Точечная раскатка, а не общая.** Общая (`minigen_rollout.py`) тронула бы
прод SARAFAN (`carousel/sarafan-night-carousel.py`) и пересобрала бы окно
программы — а это запрещено («прод SARAFAN и общий десктоп не трогать»).
Поэтому кладём **ровно те файлы**, что нужны сигналу, и **только демонов**:

| куда | файл | зачем |
|---|---|---|
| `C:\\Users\\valstan\\bin\\` | `minigen_account_signal.py` | общий модуль сигнала (новый) |
| `C:\\Users\\valstan\\bin\\` | `minimax-autheal.py` | хук в полной версии (лечащий) |
| `%LOCALAPPDATA%\\Programs\\minigen-lite\\` | `minigen_lite_core.py` | хук в лайт-версии |
| `%LOCALAPPDATA%\\Programs\\minigen-lite\\` | `minigen_account_signal.py` | модуль рядом с ядром (ищет его и тут) |

Каждый файл перед заменой копируется в `<имя>.bak-<ГГГГММДД-ЧЧММСС>` — откат
одной командой.

⚠️ **Общий десктоп (PID 3316) не трогаем.** Перезапускаются только демоны
лейт-версии и лечащий — без них новая правка не подхватится, но окно и SARAFAN
остаются нетронутыми.

Запуск: python .work/deploy_account_signal.py [--dry]
"""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
GIT = ROOT

BIN = pathlib.Path(r"C:\Users\valstan\bin")
LITE = pathlib.Path(r"C:\Users\valstan\AppData\Local\Programs\minigen-lite")

#: куда кладём и откуда берём (эталон — слитая ветка в этом дереве)
PLAN = [
    (BIN / "minigen_account_signal.py",
     ROOT / "tools/minimax-project-areas/minigen_account_signal.py"),
    (BIN / "minimax-autheal.py",
     ROOT / "tools/minimax-project-areas/minimax-autheal.py"),
    (LITE / "minigen_lite_core.py",
     ROOT / "tools/minigen-lite/minigen_lite_core.py"),
    (LITE / "minigen_account_signal.py",
     ROOT / "tools/minimax-project-areas/minigen_account_signal.py"),
]


def stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S")


def backup(path: pathlib.Path, tag: str) -> pathlib.Path | None:
    """Копия файла рядом с ним: `<имя>.bak-<метка>`."""
    if not path.is_file():
        return None
    bak = path.with_name(path.name + ".bak-" + tag)
    shutil.copy2(str(path), str(bak))
    return bak


def copy(src: pathlib.Path, dst: pathlib.Path, tag: str, dry: bool) -> str:
    if not src.is_file():
        return "НЕТ ИСТОЧНИКА: %s" % src
    made = backup(dst, tag)
    note = " (бэкап: %s)" % made.name if made else " (бэкапа не было — файла не существовало)"
    if dry:
        return "было бы записано: %s ← %s%s" % (dst, src.name, note)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(src), str(dst))
    return "записано: %s ← %s%s" % (dst, src.name, note)


def compile_check(paths: list[pathlib.Path]) -> bool:
    ok = True
    for path in paths:
        if not path.is_file():
            continue
        proc = subprocess.run([sys.executable, "-m", "py_compile", str(path)],
                              capture_output=True, text=True)
        if proc.returncode != 0:
            ok = False
            print("   ОШИБКА компиляции %s: %s" % (path, proc.stderr[-300:]))
        else:
            print("   компилируется: %s" % path)
    return ok


def restart_daemons(dry: bool) -> None:
    """Перезапустить только демонов лайт-версии и лечащего.

    ⚠️ Общий десктоп (PID 3316) и прод SARAFAN не трогаем.
    """
    if dry:
        print("   (сухо: перезапуск демонов пропущен)")
        return
    print("--- перезапуск демонов (только лайт-версия и лечащий) ---")
    # лечащий: PID по командной строке
    for proc in subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
             "Where-Object { $_.CommandLine -match 'minimax-autheal' } | "
             "ForEach-Object { $_.ProcessId }"],
            capture_output=True, text=True).stdout.split():
        print("   останавливаю лечащего (pid %s)" % proc)
        subprocess.run(["taskkill", "/PID", proc, "/F"], capture_output=True)
    # демон лайт-версии
    for proc in subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | "
             "Where-Object { $_.CommandLine -match 'minigen_lite_daemon' } | "
             "ForEach-Object { $_.ProcessId }"],
            capture_output=True, text=True).stdout.split():
        print("   останавливаю демона лайт-версии (pid %s)" % proc)
        subprocess.run(["taskkill", "/PID", proc, "/F"], capture_output=True)
    # надзиратель демонов программы поднимет их сам; но если он не поднял -
    # поднимаем демона лайт-версии напрямую (тот же путь, что в install.ps1)
    time.sleep(3)
    launcher = LITE / "minigen_lite_daemon.py"
    pythonw = pathlib.Path(
        r"C:\Users\valstan\AppData\Local\Programs\Python\Python312\pythonw.exe")
    if launcher.is_file() and pythonw.is_file():
        subprocess.Popen([str(pythonw), str(launcher), "--daemon", "--take",
                           "--autostart"], creationflags=0x08000000)
        print("   поднял демона лайт-версии: %s" % launcher)
    else:
        print("   ⚠️ не поднял демона лайт-версии (нет %s)" % launcher)


def main() -> int:
    dry = "--dry" in sys.argv
    tag = stamp()
    print("=== раскатка сигнала смены аккаунта на боевую машину (%s) ===" % tag)
    print("   эталон: %s" % ROOT)
    print("   %s" % ("СУХОЙ ПРОГОН — ничего не пишем" if dry else "пишем"))

    print("--- кладём файлы ---")
    for dst, src in PLAN:
        print("   " + copy(src, dst, tag, dry))

    print("--- проверка компиляции ---")
    targets = [dst for dst, _ in PLAN] if not dry else []
    if targets and not compile_check(targets):
        print("   ⚠️ компиляция не прошла - демонов не поднимаем")
        return 1

    if not dry:
        print("--- содержимое на месте ---")
        for dst, _ in PLAN:
            if dst.is_file():
                txt = dst.read_text(encoding="utf-8", errors="replace")
                marks = []
                if "notify_account_switch" in txt:
                    marks.append("хук")
                if "[account-switch]" in txt:
                    marks.append("маркер")
                print("   %s: %s" % (dst, ", ".join(marks) if marks else "—"))

    restart_daemons(dry)
    print("=== готово ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
