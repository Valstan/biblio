# -*- coding: utf-8 -*-
"""Тест: демоны и карусели не открывают окон консоли (23.11; жалоба владельца 08.12).

Симптом, о котором жаловался владелец: «окна терминала или повершела
постоянно появляются на экране и закрываются тут же», и «слишком много
запросов выполняется каждую секунду».

⚠️ Живой случай **08.12**: окна мигали, и виновником оказались **карусели**
(`carousel/*-night-carousel.py`, `project_carousel.py`, `fleet_carousel.py`):
их проверка «жив ли воркер» звала PowerShell **без** `CREATE_NO_WINDOW` ⇒
каждый вызов открывал окно консоли, которое тут же закрывалось. Проверка
каждую минуту — оттого и «мигает время от времени». Их файлы **есть** в
списке раскатки ⇒ правка едет на машину, но приёмка молчала: она смотрела
только шесть файлонов демонов.

Механизм (проверен на этой машине, а не по памяти):

- демон запущен **отсоединённо** — у него НЕТ консоли (`GetConsoleWindow()`
  возвращает 0 при любых флагах: и `DETACHED_PROCESS`, и `CREATE_NO_WINDOW`);
- поэтому любой его дочерний **консольный** процесс (`powershell`, `cmd`)
  получает **свою** консоль — и на экране появляется окно, которое тут же
  закрывается. Тот же замер: `powershell` без `CREATE_NO_WINDOW` ⇒ окно есть
  (дескриптор ненулевой), с флагом ⇒ окна нет;
- `CREATE_NO_WINDOW` действует только на консольные приложения и
  игнорируется рядом с `DETACHED_PROCESS`/`CREATE_NEW_CONSOLE` — то есть
  флаг надо ставить на **дочерние** запуски;
- ⚠️ **`CREATE_NEW_PROCESS_GROUP` окно не убирает** (живой случай 08.12):
  флаг есть, а окно мигает ⇒ «есть `creationflags`» ≠ «окна нет».

Отдельно: проверка «слушает ли порт» жила в PowerShell
(`Get-NetTCPConnection`) и вызывалась десятки раз за проход сетевого
сторожа — это и было основным источником мигания (плюс лишняя нагрузка).
Теперь она чистая, на сокетах, и процессов не порождает вовсе.

Проверяем:
 1. **каждый** запуск процесса в боевых модулях несёт флаги, которые
    **реально** убирают окно (а не просто «есть `creationflags`»);
 2. список боевых модулей берётся **из списка раскатки** + мост программы
    ⇒ новый модуль в бою не пройдёт мимо приёмки;
 3. проверка порта не запускает ни одного процесса и отвечает верно.

Запуск: python3 tools/minimax-project-areas/test_no_console_windows.py
"""
from __future__ import annotations

import ast
import importlib.util
import pathlib
import socket
import subprocess
import sys
from pathlib import Path

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[1]

#: Флаги, которые действительно убирают окно консоли.
NO_WINDOW_NAMES = ("CREATE_NO_WINDOW", "DETACHED_PROCESS")

#: Модули моста программы: они едут вместе с программой (`_copy_tree`).
BRIDGE_DIR = REPO / "tools" / "minigen-gui" / "bridge"

SPAWN_METHODS = ("run", "Popen", "call", "check_call", "check_output")


def rollout_files() -> list[str]:
    """Файлы раскатки — **из самого списка раскатки** (иначе приёмка отстаёт).

    ⚠️ Живой случай 08.12: карусели были в списке раскатки, а приёмка смотрела
    только свой (зашитый) список ⇒ окна мигали, а гейт был зелёный.
    """
    path = HERE / "minigen_rollout.py"
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "FILES":
                return [e.value for e in node.value.elts
                        if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


def runtime_modules() -> list[pathlib.Path]:
    """Боевые модули: демоны и карусели (из списка раскатки) + мост программы."""
    out: list[pathlib.Path] = []
    for name in rollout_files():
        if name.endswith(".py"):
            out.append(HERE / name)
    if BRIDGE_DIR.is_dir():
        out += sorted(p for p in BRIDGE_DIR.glob("*.py") if p.is_file())
    return out


def _hide_window_helpers(tree: ast.AST, source: str) -> set[str]:
    """Функции-модули, возвращающие флаг «без окна» (например `_no_window`)."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef):
            continue
        for ret in ast.walk(node):
            if isinstance(ret, ast.Return) and ret.value is not None:
                seg = ast.get_source_segment(source, ret.value) or ""
                if any(name in seg for name in NO_WINDOW_NAMES):
                    names.add(node.name)
    return names


def _flags_hide_window(source: str, tree: ast.AST, node: ast.Call,
                       helpers: set[str]) -> bool:
    """Убирают ли флаги этого запуска окно консоли?"""
    for keyword in node.keywords:
        if keyword.arg != "creationflags":
            continue
        seg = ast.get_source_segment(source, keyword.value) or ""
        if any(name in seg for name in NO_WINDOW_NAMES):
            return True
        # флаг спрятан в переменной модуля (`hidden = getattr(subprocess, ...)`)
        if isinstance(keyword.value, ast.Name):
            for assign in ast.walk(tree):
                targets = getattr(assign, "targets", [])
                if not any(isinstance(t, ast.Name) and t.id == keyword.value.id
                           for t in targets):
                    continue
                vseg = ast.get_source_segment(source, assign.value) or ""
                if any(name in vseg for name in NO_WINDOW_NAMES):
                    return True
        # флаг вернёт функция-модуль (`_no_window()`)
        if isinstance(keyword.value, ast.Call) \
                and isinstance(keyword.value.func, ast.Name) \
                and keyword.value.func.id in helpers:
            return True
        return False
    return False


def spawns_without_flag(path: pathlib.Path) -> list[tuple[int, str]]:
    """Запуски процессов, у которых окно **не** подавлено.

    ⚠️ Проверять надо не «есть ли `creationflags`», а **убирают ли они окно**:
    `CREATE_NEW_PROCESS_GROUP` окно не убирает (живой случай 08.12) — а
    приёмка на это смотрела в упор и молчала.
    """
    # «utf-8-sig»: часть боевых файлов лежит с BOM — парсеру он мешает.
    source = path.read_text(encoding="utf-8-sig")
    tree = ast.parse(source)
    helpers = _hide_window_helpers(tree, source)
    bad: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if not (isinstance(func, ast.Attribute) and func.attr in SPAWN_METHODS):
            continue
        base = func.value
        if not (isinstance(base, ast.Name) and base.id == "subprocess"):
            continue
        if _flags_hide_window(source, tree, node, helpers):
            continue
        if any(keyword.arg == "creationflags" for keyword in node.keywords):
            bad.append((node.lineno, "subprocess.%s — флаги не убирают окно"
                        % func.attr))
        else:
            bad.append((node.lineno, "subprocess.%s — запуска без creationflags"
                        % func.attr))
    return bad


def load_netwatch():
    spec = importlib.util.spec_from_file_location(
        "nw_windows_under_test", str(HERE / "minimax-netwatch.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    return mod


def visible_console_window(flags: int) -> int | None:
    """Есть ли **видимое** окно у дочернего powershell с такими флагами.

    ⚠️ Проверять надо именно окно, а не процесс `conhost.exe`: с флагом
    `CREATE_NO_WINDOW` консоль у процесса **всё равно создаётся** (conhost
    появляется!), но без окна — `GetConsoleWindow()` = 0. Поэтому «появился
    conhost» ≠ «мигнуло окно» (на этом обманулся первый наблюдатель).

    Возвращает дескриптор окна (0 — окна нет) или None, если проверить не
    вышло.
    """
    import os
    import tempfile

    if os.name != "nt":
        return None
    script = (
        "Add-Type -Namespace W -Name K -MemberDefinition "
        "'[DllImport(\"kernel32.dll\")] public static extern IntPtr GetConsoleWindow();';"
        "[W.K]::GetConsoleWindow().ToInt64() | Set-Content -Path $env:MG_WIN_PROBE"
    )
    with tempfile.TemporaryDirectory() as tmp:
        probe = Path(tmp) / "win.txt"
        env = dict(os.environ)
        env["MG_WIN_PROBE"] = str(probe)
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", script],
                capture_output=True, text=True, timeout=60, env=env,
                creationflags=flags)
        except Exception:  # noqa: BLE001
            return None
        if proc.returncode != 0 or not probe.is_file():
            return None
        try:
            return int(probe.read_text(encoding="utf-8").strip() or 0)
        except ValueError:
            return None


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    print("1) боевые модули берутся из списка раскатки + мост программы")
    modules = runtime_modules()
    check(bool(modules), "список боевых модулей пуст — приёмка ничего не проверяет")
    names = {p.name for p in modules}
    for needed in ("minigen_core.py", "minimax-autheal.py", "minimax-netwatch.py",
                   "minimax-sessionwatch.py", "minimax-switch.py"):
        check(needed in names,
              "боевой модуль %s вне проверки (забытый модуль = мигающие окна)" % needed)
    for needed in ("minigen-night-carousel.py", "sarafan-night-carousel.py",
                   "matrica-night-carousel.py", "project_carousel.py",
                   "fleet_carousel.py"):
        check(needed in names,
              "карусель %s вне проверки — живой случай 08.12: окна мигали, "
              "а гейт был зелёный" % needed)
    print("   модулей в проверке: %d" % len(modules))

    print("2) ни одного запуска, чьи флаги не убирают окно")
    for path in modules:
        if not path.is_file():
            print("   пропущен (нет файла): %s" % path)
            continue
        bad = spawns_without_flag(path)
        check(not bad, "%s: запуск без окна — %s (окно может мигать)"
              % (path.name, bad))

    print("3) проверка порта не порождает процессов и отвечает верно")
    netwatch = load_netwatch()

    def boom(*_args, **_kwargs):
        raise AssertionError("проверка порта не должна запускать процессы")

    original_run = netwatch.subprocess.run
    netwatch.subprocess.run = boom
    try:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        try:
            check(netwatch.port_listening(port) is True,
                  "слушающий порт должен считаться живым")
            server.close()
            check(netwatch.port_listening(port) is False,
                  "закрытый порт не должен считаться живым")
        finally:
            try:
                server.close()
            except OSError:
                pass
    finally:
        netwatch.subprocess.run = original_run

    print("4) на Windows: с флагом окна нет, без флага — есть")
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with_flag = visible_console_window(flag)
    without_flag = visible_console_window(0)
    if with_flag is None:
        print("   пропущено (проверка только для Windows)")
    elif not without_flag:
        # ⚠️ В окружении нет консоли (агентская сессия, служба, терминал без
        # окна): окно появиться не может НИ с флагом, НИ без него ⇒ сравнивать
        # нечего, и требование «без флага окно должно появиться» ложное красное
        # (живой случай 24.11: приёмка падала сама в агентской сессии).
        print("   пропущено (в окружении нет консоли — сравнивать нечего)")
    else:
        check(with_flag == 0,
              "с CREATE_NO_WINDOW окно должно быть скрыто, а GetConsoleWindow=%s"
              % with_flag)
        check(without_flag != 0,
              "без флага окно должно появляться (иначе проверка бессмысленна), "
              "а GetConsoleWindow=%s" % without_flag)

    if failures:
        print("❌ окна консоли: FAIL (%d)" % len(failures))
        return 1
    print("✅ окна консоли: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
