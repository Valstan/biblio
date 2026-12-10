# -*- coding: utf-8 -*-
"""Живая проверка доставки сигнала `[account-switch]` в сессию Bunny.

⚠️ Проверка **без смены аккаунта**: десктоп по умолчанию трогать нельзя
(в нём идёт текущий разговор), а лимит аккаунта расходуется каждые 5–7 минут.

Что проверяется на живой машине:

1. общий модуль сигнала находит **живую** корневую сессию агента `bunny`
   в рантайме MiniMax Code (`~/.minimax/v2/sqlite/runtime-state.sqlite`);
2. сообщение уходит **существующим** путём (`minimax-sessionwatch.send_to_session`
   → `mcode exec --session …`) — тем же, каким спасательный восстановитель
   лайт-версии подталкивает Bunny;
3. **повтор** той же смены второго сообщения **не** создаёт;
4. факт доставки виден в живой базе рантайма (текст с маркером).

Запуск: python tools/minimax-project-areas/live_check_account_switch.py
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent


def load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    sig = load("minigen_account_signal_live", HERE / "minigen_account_signal.py")

    # ⚠️ Сторож сессий — **живая** копия с машины (как в бою), а не из дерева.
    sw_path = None
    for cand in (pathlib.Path.home() / "bin" / "minimax-sessionwatch.py",
                 HERE / "minimax-sessionwatch.py"):
        if cand.is_file():
            sw_path = cand
            break
    if sw_path is None:
        print("ОШИБКА: сторож сессий не найден — проверять нечем")
        return 1
    print("сторож сессий: %s" % sw_path)
    sw = load("minimax_sessionwatch_live", sw_path)

    core = sw.core
    print("профиль по умолчанию: %s" % core.MAIN_DIR)

    # 1) живая корневая сессия агента bunny
    root = sig.bunny_root_session(sw)
    if not root or not root.get("session_id"):
        print("ОШИБКА: корневая сессия агента bunny не найдена в живом рантайме")
        return 1
    print("сессия Bunny: %s (статус %s, заголовок %r)"
          % (root["session_id"], root.get("status"), root.get("title")))

    # 2) живая отправка — ровно тем же путём, каким в бою
    scope = "live-check-account-switch"
    email = "live-check@localhost"
    generation = int(time.time())
    switched_at_ms = int(time.time() * 1000)

    sent_first = sig.notify_switch(scope, email, generation, switched_at_ms,
                                   sessionwatch=sw)
    print("первая отправка: ok=%s sent=%s why=%s"
          % (sent_first.get("ok"), sent_first.get("sent"), sent_first.get("why")))

    # 3) повтор той же смены — второго сообщения быть не должно
    sent_second = sig.notify_switch(scope, email, generation, switched_at_ms,
                                    sessionwatch=sw)
    print("повтор: ok=%s sent=%s why=%s"
          % (sent_second.get("ok"), sent_second.get("sent"), sent_second.get("why")))

    # 4) факт доставки — в живой базе рантайма (та же проверка, что у автопилота)
    found = sig.delivered(sw, 0)
    row_text = ""
    con = core.connect(core.area_db(core.MAIN_DIR))
    if con:
        try:
            rows = con.execute(
                "select m.id, m.created_at_ms, m.data_json from local_runtime_message_rows m "
                "join local_runtime_sessions s on s.session_id = m.session_id "
                "where s.agent_name = 'bunny' and m.role = 'user' "
                "and coalesce(m.created_at_ms,0) > ? order by m.created_at_ms desc limit 8",
                (int(time.time() * 1000) - 900000,)).fetchall()
            for mid, at, raw in rows:
                if sig._starts_with_marker(raw):
                    found = True
                    row_text = str(mid)
                    break
        except Exception as exc:  # noqa: BLE001
            print("читаем сообщения: %s: %s" % (type(exc).__name__, exc))
        finally:
            con.close()

    out = {
        "session": root["session_id"],
        "first_ok": sent_first.get("ok"),
        "first_sent": sent_first.get("sent"),
        "first_why": sent_first.get("why"),
        "second_ok": sent_second.get("ok"),
        "second_sent": sent_second.get("sent"),
        "second_why": sent_second.get("why"),
        "marker_found_in_runtime_db": bool(found),
        "runtime_row_id": row_text,
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "note": ("сессия Bunny может быть занята ходом автопилота - тогда рантайм "
                 "отказывает в доставке и просит повторить после освобождения"),
    }
    # 📄 доказательство — в папку matter (вне репозитория: это не код программы)
    out_dir = pathlib.Path.home() / ".minimax" / "bunny" / "spaces" / \
        "Единый-десктоп-MiniMax-Code-9fdb8be6-5719-4c79-901c-51033477de15" / "artifacts"
    path = out_dir / "live-check-account-switch.json"
    print("ИТОГ: %s" % json.dumps(out, ensure_ascii=False, indent=2))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(out, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        print("записано: %s" % path)
    except OSError as exc:
        print("не записалось: %s" % exc)

    if not sent_first.get("sent"):
        return 1
    if sent_second.get("sent"):
        print("ОШИБКА: повтор создал второе сообщение")
        return 1
    print("OK: первое сообщение ушло, повтор второго не создал")
    return 0


if __name__ == "__main__":
    sys.exit(main())
