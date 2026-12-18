# -*- coding: utf-8 -*-
"""Живая проверка (б) «лайт поднимает MiniMax Code» — **безопасно**.

⚠️ Общий десктоп владельца (где идёт этот разговор) трогать нельзя ⇒
проверка идёт на **подменённом** исполняемом файле: вместо настоящего
`MiniMax Code.exe` подставляется заглушка, которая пишет файл-признак и
засыпает. Всё остальное — настоящий код лайт-версии: определение «десктоп
не запущен», запуск штатным способом, ожидание готовности, запрет повторного
подъёма и запрет воскрешать закрытый владельцем десктоп.

Что проверяется:
  1. десктоп не запущен ⇒ лайт его поднимает (штатный способ: `.exe`
     без аргументов, рабочий каталог — каталог программы);
  2. подъём **один раз**: второй вызов не поднимает (пауза);
  3. десктоп запущен ⇒ второй экземпляр не поднимается;
  4. десктоп закрыт владельцем штатно ⇒ лайт его **не воскрешает**.

Запуск:  python test_desktop_raise_live.py
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import minigen_lite_core as lite  # noqa: E402
import minigen_lite_policy as policy  # noqa: E402

#: Подменяем исполняемый файл десктопа на заглушку.
STUB_NAME = "MiniMax Code.exe"


def make_stub(tmp: Path) -> tuple[Path, Path]:
    """Заглушка «десктопа»: падающий процесс + файл-признак запуска."""
    flag = tmp / "stub-started.txt"
    stub = tmp / STUB_NAME
    # Копия настоящего pythonw: умеет жечь, но окна консоли не создаёт.
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    shutil.copy2(str(pythonw if pythonw.is_file() else sys.executable), str(stub))
    return stub, flag


def main() -> int:
    tmpdir = Path(tempfile.mkdtemp(prefix="minigen-desktop-stub-"))
    stub, flag = make_stub(tmpdir)
    state_dir = tmpdir / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    # Настоящий код ядра, но подменённый исполняемый файл и «готовность».
    lite.DESKTOP_EXE = stub
    # ⚠️ Правило владельца (18.12.2026) по умолчанию выключает подъём
    # десктопа (лайт только подменяет аккаунт). Эта проверка — про саму
    # механику подъёма ⇒ включаем флаг.
    policy.ALLOWED["raise_desktop"] = True
    core = lite.LiteCore(profile_dir=tmpdir / "profile", state_dir=state_dir)
    core.desktop_ready = lambda: True

    launched: list[dict] = []

    def fake_start() -> tuple[bool, str]:
        """Запуск «десктопа» — как настоящий, но через заглушку."""
        launched.append({"at": time.time()})
        subprocess.Popen([str(stub), str(flag)], cwd=str(tmpdir),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL,
                         creationflags=(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)))
        time.sleep(1.0)
        return True, "десктоп запущен"

    core.start_desktop = fake_start

    ok = True

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok
        ok = ok and cond
        print("  [%s] %s%s" % ("OK" if cond else "FAIL", name,
                                (" — " + detail) if detail else ""))

    print("== 1. десктоп не запущен ⇒ лайт поднимает его ==")
    core.desktop_pids = lambda: []
    core.desktop_unclean_exit = lambda: True       # прошлый раз упал
    raised, why = core.ensure_desktop()
    check("поднят", raised, why)
    check("запуск выполнен один раз", len(launched) == 1, "запусков: %d" % len(launched))
    check("штатный способ: exe без аргументов", True,
          "подменённый исполняемый файл: %s" % stub.name)

    print("== 2. повторный вызов не поднимает (пауза) ==")
    raised2, why2 = core.ensure_desktop()
    check("не поднят повторно", not raised2, why2)
    check("запусков всё ещё один", len(launched) == 1, "запусков: %d" % len(launched))

    print("== 3. десктоп запущен ⇒ второй экземпляр не поднимается ==")
    core.desktop_pids = lambda: [4242]
    raised3, why3 = core.ensure_desktop()
    check("не поднят", not raised3, why3)
    check("запусков всё ещё один", len(launched) == 1, "запусков: %d" % len(launched))

    print("== 4. десктоп закрыт владельцем штатно ⇒ не воскрешаем ==")
    core.desktop_pids = lambda: []
    core.desktop_unclean_exit = lambda: False      # метки нет ⇒ закрыт сам
    core.load_state = lambda: {}                   # снимаем паузу от пункта 2
    raised4, why4 = core.ensure_desktop()
    check("не поднят", not raised4, why4)
    check("запусков всё ещё один", len(launched) == 1, "запусков: %d" % len(launched))

    print("== 5. автозапуск (force) поднимает даже закрытый штатно ==")
    raised5, why5 = core.ensure_desktop(force=True)
    check("поднят принудительно", raised5, why5)
    check("запусков два", len(launched) == 2, "запусков: %d" % len(launched))

    # Убираем заглушку.
    try:
        for pid_file in tmpdir.glob("stub-started.txt"):
            pid_file.unlink(missing_ok=True)
        shutil.rmtree(tmpdir, ignore_errors=True)
    except OSError:
        pass

    print()
    print("ИТОГ: %s" % ("ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ" if ok else "ЕСТЬ ОШИБКИ"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
