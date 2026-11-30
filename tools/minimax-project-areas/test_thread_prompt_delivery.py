# -*- coding: utf-8 -*-
"""Приёмка: паспорт нитки доезжает до новой сессии **целиком** (живой случай 30.11).

Что случилось (живой случай 30.11.2026, перенос сессии нитки):

1. **Паспорт обрезался до заголовка.** Новая сессия получила первой репликой
   ровно «ПАСПОРТ НИТКИ (перенос сессии):» — и всё. Тело паспорта
   (репозиторий, ветка, что сделано, что осталось, критерии приёмки) не
   доехало ⇒ перенос нитки получился **пустым**: новая сессия не знала, что
   продолжать.
   Причина: `mcode.cmd` — это .cmd-шим (npm), а cmd.exe обрезает
   **позиционный** аргумент по первому переводу строки. Многострочный
   текст в argv доезжает одной строкой.
   Лечение: текст запроса — через stdin (`--input -`), как уже работает
   карусель (`carousel/matrica-night-carousel.py`).

2. **«Ветка слита» определялось неверно.** `git merge-base --is-ancestor`
   печатает пусто и при успехе, и при отказе — различается только код
   возврата. Старая проверка смотрела на вывод и потому всегда говорила
   «не слита». Живой случай: ветка нитки `chore/agent-tree-at-origin-master`
   была **слита** в `origin/master` (HEAD == origin/master), а паспорт об
   этом молчал и предлагал продолжать в ней — вместо того чтобы сказать
   «начни новую ветку от свежего origin/master».

Проверяем на живом коде:
- `core.mcode_run` с многострочным текстом — текст уходит в stdin, а не в
  argv (иначе cmd.exe его срежет);
- `git_state` — «слита» определяется по коду возврата git.

Запуск: python3 tools/minimax-project-areas/test_thread_prompt_delivery.py
"""
from __future__ import annotations

import importlib.util
import pathlib
import re
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent


def load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    return mod


def function_body(src: str, fname: str) -> str:
    """Тело функции по имени (до следующей функции верхнего уровня)."""
    start = src.find("def %s(" % fname)
    if start < 0:
        return ""
    nxt = src.find("\ndef ", start)
    return src[start:] if nxt < 0 else src[start:nxt]


def find_calls(src: str, name: str) -> list[str]:
    """Тексты вызовов `name(...)` со сбалансированными скобками."""
    out: list[str] = []
    needle = name + "("
    idx = 0
    while True:
        pos = src.find(needle, idx)
        if pos < 0:
            break
        idx = pos + len(needle)
        depth = 1
        i = idx
        while i < len(src) and depth:
            if src[i] == "(":
                depth += 1
            elif src[i] == ")":
                depth -= 1
            i += 1
        out.append(src[idx:i - 1])
    return out


def positional_args(call: str) -> list[str]:
    """Позиционные аргументы вызова (без именованных)."""
    args: list[str] = []
    depth = 0
    cur = ""
    for ch in call:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            args.append(cur.strip())
            cur = ""
            continue
        cur += ch
    if cur.strip():
        args.append(cur.strip())
    named = [a for a in args if re.match(r"^[A-Za-z_]\w*\s*=", a)]
    return [a for a in args if a not in named]


def git(folder: pathlib.Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(folder)] + list(args),
                          capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL)
    return (proc.stdout or "").strip() if proc.returncode == 0 else ""


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    core = load_module("core_prompt_delivery", HERE / "minigen_core.py")
    thread = load_module("thread_prompt_delivery", HERE / "minigen_thread.py")

    # ── 1) текст запроса уходит в stdin, а не в argv ──────────────────────
    print("1) многострочный текст запроса — в stdin, не в argv")
    captured: dict = {}

    class FakeProc:
        stdin = None
        returncode = 0

        def poll(self):
            return None

    def fake_popen(cmd, env=None, stdout=None, stderr=None, stdin=None,
                   creationflags=0):
        captured["cmd"] = list(cmd)
        captured["stdin_mode"] = stdin
        return FakeProc()

    old_popen = core.subprocess.Popen
    core.subprocess.Popen = fake_popen
    try:
        payload = "ПАСПОРТ НИТКИ (перенос сессии):\n\nРепозиторий: D:\\repo\nВетка: feat"
        try:
            core.mcode_run(["exec", "--cwd", str(HERE)], HERE,
                           background=True, stdin_text=payload)
        except TypeError as exc:
            # Ядро не умеет отдавать текст запроса через stdin ⇒ дефект
            # на месте (текст пойдёт позиционным аргументом, cmd.exe его
            # срежет). Сообщаем об этом явно, а не падаем с трассировкой.
            check(False,
                  "ядро не умеет отдавать текст запроса через stdin: %s" % exc)
    finally:
        core.subprocess.Popen = old_popen

    cmd = captured.get("cmd") or []
    if cmd:
        check("--input" in cmd and "-" in cmd,
              "текст запроса не уходит через stdin (`--input -`): %s" % cmd)
        check(payload not in " ".join(cmd),
              "текст запроса остался в argv — cmd.exe срежет его по строке: %s" % cmd)
        check(captured.get("stdin_mode") is not None,
              "процесс запущен без stdin — текст запроса некуда деть")

    # Источник вызовов: текст не должен уходить позиционным аргументом.
    watch_src = (HERE / "minimax-sessionwatch.py").read_text(encoding="utf-8")
    for fname in ("send_to_session", "new_session"):
        body = function_body(watch_src, fname)
        check(bool(body), "в minimax-sessionwatch.py нет функции %s" % fname)
        if not body:
            continue
        calls = find_calls(body, "core.mcode_run")
        check(bool(calls), "%s не зовёт core.mcode_run" % fname)
        for call in calls:
            check("stdin_text=" in call,
                  "%s не передаёт текст запроса через stdin_text — cmd.exe "
                  "срежет его по строке: %s" % (fname, " ".join(call.split())))
            positional = positional_args(call)
            check(not any(a in ("text", "prompt") for a in positional),
                  "%s передаёт текст запроса позиционным аргументом — cmd.exe "
                  "срежет его по строке: %s" % (fname, positional))

    # ── 2) cmd.exe режет позиционный аргумент (причина дефекта) ───────────
    print("2) причина дефекта: cmd.exe режет позиционный аргумент")
    if sys.platform == "win32":
        with tempfile.TemporaryDirectory() as tmp:
            shim = pathlib.Path(tmp) / "echo.cmd"
            shim.write_text("@echo off\r\necho [%*]\r\n", encoding="ascii")
            proc = subprocess.run([str(shim), "exec", "первая\r\nвторая\r\nтретья"],
                                  capture_output=True, timeout=60)
            out = (proc.stdout or b"").decode("utf-8", "replace")
            check("вторая" not in out,
                  "cmd.exe не срезал многострочный аргумент (проверка не состоялась): %s"
                  % out)
            check("первая" in out,
                  "cmd.exe срезал и первую строку — вывод не разобран: %s" % out)
    else:
        print("   (проверка только для Windows — здесь cmd.exe нет)")

    # ── 3) «ветка слита» — по коду возврата git ───────────────────────────
    print("3) «ветка слита» определяется по коду возврата git")
    with tempfile.TemporaryDirectory() as tmp:
        repo = pathlib.Path(tmp) / "repo"
        repo.mkdir()
        git(repo, "init", "-b", "master")
        git(repo, "config", "user.email", "test@example.invalid")
        git(repo, "config", "user.name", "test")
        (repo / "a.txt").write_text("основа\n", encoding="utf-8")
        git(repo, "add", "a.txt")
        git(repo, "commit", "-m", "основа")
        # Нитка слита в master: origin/master — коммит с её работой.
        git(repo, "checkout", "-b", "feat")
        (repo / "b.txt").write_text("работа\n", encoding="utf-8")
        git(repo, "add", "b.txt")
        git(repo, "commit", "-m", "работа")
        git(repo, "checkout", "master")
        git(repo, "merge", "--ff-only", "feat")
        git(repo, "branch", "-f", "origin/master", "master")
        git(repo, "checkout", "feat")

        state = thread.git_state(str(repo))
        check(state.get("merged") is True,
              "слитая в origin/master ветка не помечена слитой: %s" % state.get("merged"))

        # Нитка НЕ слита: предупреждение в паспорте не должно появляться.
        git(repo, "checkout", "-b", "feat2")
        (repo / "c.txt").write_text("ещё\n", encoding="utf-8")
        git(repo, "add", "c.txt")
        git(repo, "commit", "-m", "ещё")
        state2 = thread.git_state(str(repo))
        check(state2.get("merged") is False,
              "неслитая ветка помечена слитой: %s" % state2.get("merged"))

    # ── 4) паспорт говорит о слитой ветке прямо ───────────────────────────
    print("4) паспорт предупреждает о слитой ветке")
    passport = {"repo": "r", "branch": "feat", "worktree": "w",
                "merged": True, "branch_exists": True,
                "files": [], "commits": [], "prs": [], "done": "", "left": "",
                "criteria": "", "task": ""}
    text = thread.passport_text(passport)
    check("УЖЕ СЛИТА" in text,
          "паспорт не предупредил, что ветка слита в origin/master: %s" % text)
    passport["merged"] = False
    text2 = thread.passport_text(passport)
    check("УЖЕ СЛИТА" not in text2,
          "паспорт предупредил о слитой ветке зря: %s" % text2)

    if failures:
        print("❌ приёмка доставки паспорта: FAIL (%d)" % len(failures))
        return 1
    print("✅ приёмка доставки паспорта: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
