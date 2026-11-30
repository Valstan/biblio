# -*- coding: utf-8 -*-
"""Приёмка: перенос нитки переживает обрезку текста запроса (живой случай 30.11).

Что случилось (живой случай 30.11.2026 — повторялось **четырежды за сутки**:
10:16 → 15:01 → 15:23 → 16:00): перенос сессии доставляет текст запроса
**через командную строку**, а `mcode.cmd` — .cmd-шим ⇒ cmd.exe режет
**позиционный** аргумент по первому переводу строки. Новая сессия получала
первой репликой ровно «ПАСПОРТ НИТКИ (перенос сессии):» — 31 знак: нитька
переносилась **в пустоту**, тело паспорта (репозиторий, ветка, что сделано,
что осталось, критерии приёмки) не доезжало.

Починка через `stdin_text` (PR #302) — правильная, но живёт **в
репозитории**: раскатка на боевую машину — по слову владельца (постулат 3).
Значит, пока машина не раскатана, обрезка повторится. Поэтому перенос должен
перестать зависеть от способа доставки текста:

- **тело паспорта** лежит **файлом** на диске машины (вне репозитория —
  D-038) — новая сессия читает его сама;
- **первая строка** промта — **адрес** этого файла (ровно одна строка ⇒
  cmd.exe её не срежет): имя нитки, где тело, где работать, что делать.

Проверяем на живом коде:
- адрес — ровно одна строка и содержит нитку, файл и работу;
- тело паспорта действительно записано файлом;
- **симуляция обрезки**: то, что доедет при обрезке, само по себе достаточно
  (нить не теряется);
- запасной путь (файл не записался) — адрес живой базы и команда восстановления;
- сторож пишет тело **до** открытия новой сессии и собирает текст с адресом;
- инструмент `thread_passport.py` восстанавливает паспорт из живой базы — и
  работает **из дерева репозитория**, без раскатки (это то, что чинит боль
  прямо сейчас).

Запуск: python3 tools/minimax-project-areas/test_passport_delivery_robust.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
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


SAMPLE = {
    "thread_id": "biblio::feat/rollout-live-check",
    "repo": "D:\\valstan\\REPO\\biblio",
    "branch": "feat/rollout-live-check",
    "worktree": "D:/valstan/REPO/biblio-minigen",
    "merged": False,
    "branch_exists": True,
    "files": ["tools/minimax-project-areas/minigen_thread.py"],
    "commits": ["a46d447 docs(session): сверка"],
    "prs": [],
    "done": "Сверка боевого места добавлена, гейт зелёный.",
    "left": "Раскатка — за владельцем.",
    "criteria": "test_rollout_check.py — PASS.",
    "task": "ПАСПОРТ НИТКИ (перенос сессии):",
}


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = pathlib.Path(tmp)
        os.environ["MINIGEN_PASSPORT_DIR"] = str(tmp_dir / "passports")
        thread = load_module("thread_robust", HERE / "minigen_thread.py")

        # ── 1) адрес тела паспорта — ровно одна строка ───────────────────────
        print("1) адрес тела паспорта — одна строка (обрезка её не съест)")
        body_path = thread.write_passport_file(SAMPLE)
        check(bool(body_path), "тело паспорта не записалось файлом")
        pointer = thread.passport_pointer(SAMPLE, body_path)
        check("\n" not in pointer and "\r" not in pointer,
              "адрес паспорта не одна строка — cmd.exe срежет его: %r" % pointer)
        check(SAMPLE["thread_id"] in pointer,
              "адрес не назвал нитку: %s" % pointer)
        check(body_path and body_path in pointer,
              "адрес не назвал файл с телом паспорта: %s" % pointer)
        check("продолж" in pointer.lower(),
              "адрес не сказал, что делать дальше: %s" % pointer)
        check(SAMPLE["worktree"] in pointer,
              "адрес не назвал, где работать: %s" % pointer)

        # ── 2) тело паспорта лежит файлом ───────────────────────────────────
        print("2) тело паспорта записано файлом")
        path = pathlib.Path(body_path) if body_path else tmp_dir / "нет"
        check(path.is_file(), "файл тела паспорта не создан: %s" % path)
        if path.is_file():
            body = path.read_text(encoding="utf-8")
            check(SAMPLE["done"] in body,
                  "в файле тела нет «что сделано»: %s" % body[:200])
            check(SAMPLE["left"] in body,
                  "в файле тела нет «что осталось»: %s" % body[:200])
            check(SAMPLE["criteria"] in body,
                  "в файле тела нет критериев приёмки: %s" % body[:200])

        # ── 3) первая строка промта — адрес ─────────────────────────────────
        print("3) первая строка промта — адрес тела")
        text = thread.passport_text(SAMPLE, pointer=pointer)
        first = text.split("\n")[0]
        check(first == pointer,
              "первая строка промта не адрес: %r" % first)
        check("Репозиторий:" in text, "тело паспорта пропало из промта")

        # ── 4) симуляция обрезки cmd.exe ────────────────────────────────────
        print("4) обрезка по первому переводу строки не теряет нитку")
        cut = text.split("\n")[0]          # что доедет при обрезке
        check(SAMPLE["thread_id"] in cut,
              "после обрезки не осталось имени нитки: %r" % cut)
        check(body_path and body_path in cut,
              "после обрезки не осталось адреса тела: %r" % cut)
        check(len(cut) > 31,
              "после обрезки не осталось ничего, кроме заголовка: %r" % cut)

        # ── 5) запасной путь: файл не записался ─────────────────────────────
        print("5) запасной путь (файл не записался) — адрес живой базы")
        fallback = thread.passport_pointer(SAMPLE, "")
        check("\n" not in fallback,
              "запасной адрес не одна строка: %r" % fallback)
        check("thread-passports.json" in fallback or "thread_passport.py" in fallback,
              "запасной адрес не сказал, где тело паспорта: %s" % fallback)
        check("thread_passport.py" in fallback,
              "запасной адрес не назвал команду восстановления: %s" % fallback)

        # ── 6) сторож: тело пишется ДО новой сессии, текст — с адресом ─────
        print("6) сторож пишет тело до открытия новой сессии")
        watch_src = (HERE / "minimax-sessionwatch.py").read_text(encoding="utf-8")
        body = function_body(watch_src, "apply_decision")
        check(bool(body), "в minimax-sessionwatch.py нет функции apply_decision")
        if body:
            i_write = body.find("write_passport_file")
            i_new = body.find("new_session(")
            check(i_write >= 0,
                  "сторож не пишет тело паспорта файлом (write_passport_file)")
            check(i_new >= 0, "в apply_decision нет открытия новой сессии")
            if i_write >= 0 and i_new >= 0:
                check(i_write < i_new,
                      "сторож пишет тело паспорта ПОСЛЕ открытия новой сессии "
                      "⇒ новая сессия не найдёт файл")
            check("passport_pointer" in body,
                  "сторож не собирает первую строку-адрес (passport_pointer)")
            check("pointer=pointer" in body,
                  "сторож не передаёт адрес в текст паспорта")

    # ── 7) инструмент восстановления (работает без раскатки) ───────────────
    print("7) инструмент восстановления паспорта")
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = pathlib.Path(tmp)
        db = tmp_dir / "thread-passports.json"
        db.write_text(json.dumps({"version": 1, "updated_at": 1, "threads": {
            SAMPLE["thread_id"]: dict(SAMPLE, updated_at=1700000000000),
        }}, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ)
        env["MINIGEN_PASSPORTS_FILE"] = str(db)
        env.pop("MINIGEN_PASSPORT_DIR", None)
        proc = subprocess.run(
            [sys.executable, str(HERE / "thread_passport.py"), "--latest"],
            capture_output=True, text=True, timeout=120, env=env,
            encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL)
        out = proc.stdout or ""
        check(proc.returncode == 0,
              "инструмент восстановления вернул код %s: %s"
              % (proc.returncode, proc.stderr))
        check(SAMPLE["thread_id"] in out,
              "инструмент не показал нитку: %s" % out[:300])
        check(SAMPLE["done"] in out,
              "инструмент не показал тело паспорта: %s" % out[:300])
        check("thread-passports.json" in out,
              "инструмент не назвал файл живой базы: %s" % out[:300])

        proc2 = subprocess.run(
            [sys.executable, str(HERE / "thread_passport.py"), "--list"],
            capture_output=True, text=True, timeout=120, env=env,
            encoding="utf-8", errors="replace",
            stdin=subprocess.DEVNULL)
        check(proc2.returncode == 0 and SAMPLE["thread_id"] in (proc2.stdout or ""),
              "--list не показал нитки: %s" % (proc2.stdout or "")[:300])

    if failures:
        print("❌ приёмка устойчивости переноса: FAIL (%d)" % len(failures))
        return 1
    print("✅ приёмка устойчивости переноса: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
