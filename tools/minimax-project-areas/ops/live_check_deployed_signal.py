# -*- coding: utf-8 -*-
"""Живая проверка **развёрнутого** кода: сигнал смены аккаунта в чат Bunny.

Проверяется ровно тот путь, который теперь работает на боевой машине:

    живой LiteCore.notify_account_switch()
        → живой minigen_account_signal.py (из %LOCALAPPDATA%\\Programs\\minigen-lite)
        → живой minimax-sessionwatch.py (из C:\\Users\\valstan\\bin)
        → mcode exec --session <Bunny> (живой рантайм)
        → проверка по живой базе рантайма: легла ли метка в переписку `bunny`

Плюс: повтор той же смены второго сообщения создавать не должен.

Запуск: python .work/live_check_deployed_signal.py
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import time

LITE = pathlib.Path(r"C:\Users\valstan\AppData\Local\Programs\minigen-lite")
BIN = pathlib.Path(r"C:\Users\valstan\bin")
ARTIFACTS = (pathlib.Path.home() / ".minimax" / "bunny" / "spaces" /
              "Единый-десктоп-MiniMax-Code-9fdb8be6-5719-4c79-901c-51033477de15" /
              "artifacts")


def load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    sys.path.insert(0, str(LITE))
    import minigen_lite_core as lite  # noqa: E402  — живая копия

    sig = load("live_signal_under_test", LITE / "minigen_account_signal.py")
    core = lite.LiteCore(profile_dir=pathlib.Path.home() / ".minimax",
                         state_dir=pathlib.Path.home() / "AppData" / "Local" / "mcode-web",
                         log=lambda m: print("   [лайт] " + str(m)))

    print("=== живой развёрнутый код ===")
    print("   ядро лайт-версии: %s" % (LITE / "minigen_lite_core.py"))
    print("   модуль сигнала : %s" % (LITE / "minigen_account_signal.py"))

    # ��вой вызов — как это делает renew() после успешной смены
    scope = "live-deployed-check"
    email = "deployed-check@localhost"
    generation = int(time.time())
    switched_at_ms = int(time.time() * 1000)

    print("--- вызов notify_account_switch() (живая версия) ---")
    started = time.time()
    res = core.notify_account_switch({"email": email})
    elapsed = time.time() - started
    print("   итог: ok=%s sent=%s why=%s (%.1f с)"
          % (res.get("ok"), res.get("sent"), res.get("why"), elapsed))

    print("--- повтор той же смены (дубль быть не должно) ---")
    res2 = core.notify_account_switch({"email": email})
    print("   итог: ok=%s sent=%s why=%s" % (res2.get("ok"), res2.get("sent"),
                                             res2.get("why")))

    # проверка по живой базе рантайма — тем же парсером, что у автопилота
    print("--- проверка по живой базе рантайма ---")
    sw = sig._load_sessionwatch()
    if sw is None:
        print("   ОШИБКА: живой сторож сессий не найден")
        return 1
    found = False
    row_id = ""
    con = sw.core.connect(sw.core.area_db(sw.core.MAIN_DIR))
    try:
        rows = con.execute(
            "select m.id, m.created_at_ms, m.data_json from local_runtime_message_rows m "
            "join local_runtime_sessions s on s.session_id = m.session_id "
            "where s.agent_name = 'bunny' and m.role = 'user' "
            "and coalesce(m.created_at_ms,0) > ? order by m.created_at_ms desc limit 10",
            (int(time.time() * 1000) - 600000,)).fetchall()
        for mid, at, raw in rows:
            if sig._starts_with_marker(raw):
                found = True
                row_id = str(mid)
                break
    finally:
        con.close()
    print("   метка в переписке bunny: %s (строка %s)" % (found, row_id or "—"))

    out = {
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "core": str(LITE / "minigen_lite_core.py"),
        "signal_module": str(LITE / "minigen_account_signal.py"),
        "sessionwatch": str(BIN / "minimax-sessionwatch.py"),
        "first_ok": res.get("ok"),
        "first_sent": res.get("sent"),
        "first_why": res.get("why"),
        "first_seconds": round(elapsed, 1),
        "second_ok": res2.get("ok"),
        "second_sent": res2.get("sent"),
        "second_why": res2.get("why"),
        "marker_in_bunny_chat": found,
        "runtime_row_id": row_id,
    }
    path = ARTIFACTS / "live-check-deployed-signal.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("--- записано: %s" % path)
    print("=== ИТОГ: %s ===" % json.dumps(out, ensure_ascii=False, indent=2))

    if not res.get("sent"):
        return 1
    if res2.get("sent"):
        print("ОШИБКА: повтор создал второе сообщение")
        return 1
    if not found:
        print("ОШИБКА: метка не легла в переписку bunny")
        return 1
    print("OK: одно сообщение ушло, повтор второго не создал, метка в переписке bunny")
    return 0


if __name__ == "__main__":
    sys.exit(main())
