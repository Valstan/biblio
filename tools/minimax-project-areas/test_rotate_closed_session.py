# -*- coding: utf-8 -*-
"""Приёмка: перенос нитки не роняется, когда сессия уже закрыта (ночная смена 01.12).

Живой случай (01.12.2026, 23:37, журнал `journal.log`): сессия Управляющего Мозга
`mvs_2d3f6c5…` сжата **19 раз** (порог 2). Сторож принял решение «новая_сессия»
(правило порога сжатий) и исполнил его так:

    СЕССИИ: лечение mvs_2d3f6c5d — новая_сессия: решение принял «Управляющий»,
    исполнил «сторож сессий», водитель — Управление МиниГеном: команду закрытия
    не приняли: сессия уже закрыта — команда не отправлялась (ход завершён, на
    него есть финальный ответ)

Команда закрытия **и не могла** уйти: сессия уже закрыта, а стража «сессия уже
закрыта» в закрытую сессию команду не отправляет (промт КАРМАНА #184, п. 3).
Прежний код считал такой ответ **отказом** и ронял весь перенос: ни архива, ни
новой сессии ⇒ «пора перезапустить» не исполнялось никогда. А будильник ТИК-ТАК
сессию Управляющего не будит (в его списке вердиктов только «управляющий»)
⇒ ночью смена осталась без Управляющего.

Что проверяем:

- **(а)** вердикт: сессия Управляющего, сжатая много раз, с завершённым ходом ⇒
  «скомпактилась» (не «работает», не «управляющий», не «готова»);
- **(б)** правило порога сжатий переносит нитку **принудительно** (даже если
  модель сказала «продолжать») — и это единственное разрешение на вторую сессию;
- **(в)** на починенном коде перенос **состоялся**: старая сессия архивирована,
  новая открыта, её команда начинается с маркера «ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО» —
  без маркера новая сессия перестала бы быть Управляющим (её нечем было бы
  перезапустить в следующий раз);
- **(г)** порядок обязателен: **сначала архив старой, потом новая**;
- **(д)** приёмка **падает на непочиненном коде**: там переноса нет, а в отчёте —
  «команду закрытия не приняли» (как в живой ночной смене).

Запуск: python tools/minimax-project-areas/test_rotate_closed_session.py
"""
from __future__ import annotations

import importlib.util
import os
import pathlib
import sqlite3
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

SCHEMA = """
create table if not exists local_runtime_sessions (
  session_id text primary key, status text, archived integer default 0,
  session_kind text, title text, workspace_dir text, created_at_ms integer,
  updated_at_ms integer, error_code integer, error_message text,
  extra_data_json text, purpose text, agent_name text, record_json text);
create table if not exists local_runtime_turn_ingress (
  turn_id text, session_id text, status text, accepted_at_ms integer,
  completed_at_ms integer, input_json text);
create table if not exists local_runtime_message_rows (
  id integer primary key autoincrement, session_id text, role text,
  created_at_ms integer, data_json text);
create table if not exists local_runtime_session_agent_state (
  session_id text, terminal_outcome text, updated_at_ms integer);
create table if not exists local_runtime_token_usage (
  session_id text, ts integer, input_tokens integer, output_tokens integer,
  cache_read_tokens integer, reasoning_tokens integer);
create table if not exists local_runtime_background_tasks (
  record_json text, created_at_ms integer, kind text, status text,
  owner_session_id text);
"""

#: Марка сжатия в журнале рантайма (та же, что в `minigen_core.COMPACT_MARK`).
MARK = "context_compaction_checkpoint_generated"

#: Сессия Управляющего Мозга — как она лежит в базе рантайма 01.12:
#: `session_kind='cron'`, `purpose='cron:mavis:…'`, агент `mavis`.
SID = "mvs_2d3f6c5dee41429aab3d36c5999e2684"
TURN = "turn-mgr-1"

#: Блок кода **после** правки (живой случай 01.12) — эталон.
FIXED_BLOCK = '''        closed = False
        if already_done:
            report["steps"].append({"close_command": "не нужна: работа уже завершена"})
            closed = wait_closed(area, sess["session_id"])
            report["steps"].append({"closed": closed})
        else:
            res = send_to_session(area, sess, CLOSE_COMMAND, background=True,
                                  tag="закрытие:%s" % situation_token(verdict),
                                  why="команда закрытия перед переносом нитки",
                                  is_close=True)
            report["steps"].append({"close_command": res})
            # ⚠️ Живой случай 01.12.2026 (ночная смена): сессия Управляющего
            # сжата 19 раз, её ход завершился — и стража «сессия уже закрыта»
            # не отправила команду закрытия. Прежний код на этом ответе
            # **ронял весь перенос**: ни архива, ни новой сессии ⇒ «пора
            # перезапустить» не исполнялось никогда, а будильник ТИК-ТАК её
            # не будит (в его списке вердиктов только «управляющий»).
            # Сессия уже закрыта — это ровно то состояние, к которому перенос
            # ведёт ⇒ продолжаем: архив → новая сессия с паспортом.
            if res.get("closed"):
                report["steps"].append({"closed": "уже закрыта"})
                closed = True
            elif not res.get("ok"):
                report["why"] = "команду закрытия не приняли: %s" % res.get("why")
                return report
            else:
                closed = wait_closed(area, sess["session_id"])
                report["steps"].append({"closed": closed})
        if not closed:
            report["why"] = "сессия не закрылась за отведённое время"
            return report
'''

#: Тот же блок **до** правки (живой случай 01.12, 23:37) — на нём перенос
#: роняется, и приёмка обязана это видеть.
BROKEN_BLOCK = '''        if already_done:
            report["steps"].append({"close_command": "не нужна: работа уже завершена"})
        else:
            res = send_to_session(area, sess, CLOSE_COMMAND, background=True,
                                  tag="закрытие:%s" % situation_token(verdict),
                                  why="команда закрытия перед переносом нитки",
                                  is_close=True)
            report["steps"].append({"close_command": res})
            if not res.get("ok"):
                report["why"] = "команду закрытия не приняли: %s" % res.get("why")
                return report
        closed = wait_closed(area, sess["session_id"])
        report["steps"].append({"closed": closed})
        if not closed:
            report["why"] = "сессия не закрылась за отведённое время"
            return report
'''


def make_area(root: pathlib.Path) -> tuple:
    """Область «МОЗГ» с базой рантайма: сессия Управляющего, ход завершён."""
    area = root / "p-brain2"
    (area / "v2" / "sqlite").mkdir(parents=True, exist_ok=True)
    (area / "v2" / "observability" / "logs").mkdir(parents=True, exist_ok=True)
    folder = root / "brain_matrica"          # рабочая папка области
    folder.mkdir(parents=True, exist_ok=True)
    db = area / "v2" / "sqlite" / "runtime-state.sqlite"
    now = int(time.time() * 1000)
    con = sqlite3.connect(str(db))
    try:
        con.executescript(SCHEMA)
        con.execute(
            "insert into local_runtime_sessions (session_id, status, archived, "
            "session_kind, title, workspace_dir, created_at_ms, updated_at_ms, "
            "error_code, error_message, extra_data_json, purpose, agent_name, "
            "record_json) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (SID, "idle", 0, "cron", "Ночная смена — супервизор", str(folder),
             now - 3600000, now - 600000, None, "",
             '{"effectiveModelContextWindow":1000000}',
             "cron:mavis:Ночная смена — супервизор", "mavis", "{}"))
        con.execute("insert into local_runtime_turn_ingress values (?,?,?,?,?,?)",
                    (TURN, SID, "completed", now - 900000, now - 600000, "{}"))
        con.execute("insert into local_runtime_session_agent_state values (?,?,?)",
                    (SID, "completed", now - 600000))
        con.execute("insert into local_runtime_token_usage values (?,?,?,?,?,?)",
                    (SID, now - 600000, 500000, 1000, 10000, 0))
        con.execute("insert into local_runtime_message_rows "
                    "(session_id, role, created_at_ms, data_json) values (?,?,?,?)",
                    (SID, "user", now - 3600000,
                     '{"msg_content":"Продолжай ночную смену"}'))
        # ⚠️ Финальный ответ хода (`msg_type=1`) — **без пробела** после
        # двоеточия: рантайм ищет его именно такой строкой.
        con.execute("insert into local_runtime_message_rows "
                    "(session_id, role, created_at_ms, data_json) values (?,?,?,?)",
                    (SID, "assistant", now - 600000,
                     '{"msg_content":"Смена идёт, жду заданий","msg_type":1,'
                     '"turnId":"%s"}' % TURN))
        con.commit()
    finally:
        con.close()
    return area, folder, db


def add_compactions(area: pathlib.Path, count: int = 3) -> None:
    """События сжатия контекста (разные `turn_id` — одно сжатие пишется дважды)."""
    log = area / "v2" / "observability" / "logs" / "runtime-2026120123.log"
    lines = []
    for i in range(count):
        lines.append(
            "[23:%02d:10.624] INFO: [proto.js:234] [local-runtime-v2] %s\n"
            '{"event":"%s","session_id":"%s","turn_id":"turn-compact-%d",'
            '"turn_sequence":75,"phase":"iteration","stop_reason":"stop"}\n'
            % (i, MARK, MARK, SID, i))
    log.write_text("".join(lines), encoding="utf-8")


def load_watcher(source: pathlib.Path, passports: pathlib.Path, bodies: pathlib.Path):
    """Сторож из указанного файла (обычный или временная «непочиненная» копия)."""
    os.environ["MINIGEN_PASSPORTS_FILE"] = str(passports)
    os.environ["MINIGEN_PASSPORT_DIR"] = str(bodies)
    spec = importlib.util.spec_from_file_location(
        "watcher_rotate_closed_%s" % source.stem, str(source))
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    return mod


class Probe:
    """Что сторож сделал с сессией — без запуска настоящих процессов."""

    def __init__(self) -> None:
        self.order: list = []
        self.opened: list = []
        self.opened_in: list = []
        self.by_decision: list = []
        self.reports: list = []

    def install(self, watcher, answer: dict) -> None:
        probe = self
        real_archive = watcher.archive_session

        def fake_archive(area_dir, session_id):
            probe.order.append("archive")
            return real_archive(area_dir, session_id)

        def fake_new(area, prompt, force=False, folder="", by_decision=False):
            probe.opened.append(prompt)
            probe.opened_in.append(folder)
            probe.by_decision.append(bool(by_decision))
            probe.order.append("new")
            return {"ok": True, "why": "новая сессия пошла"}

        watcher.archive_session = fake_archive
        watcher.new_session = fake_new
        watcher.core.log = lambda *a, **k: None
        watcher.core.report = lambda level, kind, text, area="": probe.reports.append(
            (level, kind, text))
        # Модель «Управляющего» отвечает «продолжать» — как в живой ночной
        # смене; перенос всё равно обязан состояться (правило порога сжатий).
        watcher.thread.ask_manager = lambda facts, area="", timeout=120: dict(answer)


def run_case(source: pathlib.Path, root: pathlib.Path) -> dict:
    """Прогон сторожа по живому случаю: что он сделал с сессией Управляющего."""
    area, folder, db = make_area(root)
    add_compactions(area, 3)
    area_info = {"slug": "brain2", "dir": area, "folder": str(folder), "title": "МОЗГ"}
    watcher = load_watcher(source, root / "passports.json", root / "bodies")
    probe = Probe()
    probe.install(watcher, {"ok": True, "action": "продолжать",
                            "instruction": "Продолжай смену.",
                            "reason": "смена идёт"})
    verdicts = watcher.survey(area_info, {})
    actions = watcher.act(area_info, verdicts, {})
    act = next((x for x in actions if x.get("session") == SID), {})
    con = sqlite3.connect(str(db))
    try:
        row = con.execute("select archived from local_runtime_sessions "
                          "where session_id=?", (SID,)).fetchone()
        archived = int((row or [0])[0] or 0)
    finally:
        con.close()
    verdict = next((v for v in verdicts if v.get("session_id") == SID), {})
    return {"verdict": verdict, "report": act.get("report") or {},
            "probe": probe, "archived": archived}


def main() -> int:
    failures: list = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    # ── (а–г) починенный код: перенос состоялся ─────────────────────────────
    print("1) починенный код: перенос сессии Управляющего")
    with tempfile.TemporaryDirectory() as td:
        result = run_case(HERE / "minimax-sessionwatch.py", pathlib.Path(td))
    verdict = result["verdict"]
    report = result["report"]
    probe = result["probe"]
    check(verdict.get("verdict") == "скомпактилась",
          "вердикт по скомпактированной сессии Управляющего не «скомпактилась»: %s"
          % verdict.get("verdict"))
    check(int(verdict.get("compaction_count") or 0) == 3,
          "счётчик сжатий: ожидалось 3, получено %s"
          % verdict.get("compaction_count"))
    check(report.get("action") == "новая_сессия",
          "решение о лечении не «новая_сессия»: %s" % report.get("action"))
    check(bool((report.get("decision") or {}).get("forced")),
          "перенос по порогу сжатий должен быть принудительным: %r"
          % (report.get("decision") or {}))
    check(result["archived"] == 1,
          "старая сессия Управляющего не архивирована (archived=%s)"
          % result["archived"])
    check(len(probe.opened) == 1,
          "новая сессия Управляющего не открыта: %s" % probe.order)
    check(probe.order == ["archive", "new"],
          "порядок нарушен (сначала архив старой, потом новая): %s" % probe.order)
    check(probe.by_decision == [True],
          "перенос без права на исключение из запрета второй сессии: %s"
          % probe.by_decision)
    if probe.opened:
        check("ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО" in probe.opened[0],
              "в команде новой сессии нет маркера Управляющего — новая сессия "
              "перестала бы быть Управляющим")
        check("brain2" in probe.opened[0],
              "в команде новой сессии не названа область надзора")

    # ── (д) непочиненный код: переноса нет (приёмка обязана это ловить) ────
    print("2) непочиненный код: перенос роняется (как в живой ночной смене)")
    source = (HERE / "minimax-sessionwatch.py").read_text(encoding="utf-8-sig")
    source = source.replace("\r\n", "\n")
    if FIXED_BLOCK not in source:
        print("   FAIL: блок правки в коде не найден — приёмку надо поправить")
        failures.append("блок правки в коде не найден")
        broken_src = None
    else:
        broken_src = source.replace(FIXED_BLOCK, BROKEN_BLOCK)
    if broken_src is not None:
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            broken_file = root / "minimax-sessionwatch_broken.py"
            broken_file.write_text(broken_src, encoding="utf-8")
            broken = run_case(broken_file, root / "run")
        bprobe = broken["probe"]
        check(len(bprobe.opened) == 0,
              "на непочиненном коде новая сессия не должна открываться: %s"
              % bprobe.order)
        check(broken["archived"] == 0,
              "на непочиненном коде старая сессия не должна архивироваться")
        why = str((broken["report"] or {}).get("why") or "")
        check("команду закрытия не приняли" in why,
              "на непочиненном коде в отчёте должно быть «команду закрытия не "
              "приняли» (живой случай 01.12), получено: %r" % why)

    if failures:
        print("❌ приёмка «перенос при уже закрытой сессии»: FAIL (%d)" % len(failures))
        return 1
    print("✅ приёмка «перенос при уже закрытой сессии» (ночная смена 01.12): PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
