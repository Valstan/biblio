# -*- coding: utf-8 -*-
r"""Сквозная живая проверка: нитка вкладкой в «МиниГене» (промт КАРМАНА #471).

Запуск:
    python tools/minimax-project-areas/minigen_tab_launch_check.py --area kultura
    python tools/minimax-project-areas/minigen_tab_launch_check.py --list

Что проверяет. Механика #471 — **внешний вход** в программу: круг пишет
задание в очередь (`agent-tasks.json`), программа читает его, открывает
вкладку, отдаёт текст агенту и пишвает статус назад. Проверка поднимает
мост программы (тот же код, что у окна) и **с другой стороны** — как круг —
пишет задание в очередь и ждёт статуса.

⚠️ Мост программы поднимается **из репозитория**: установленная программа на
этой машине ещё не раскатана (раскатка — по слову владельца), а проверка
должна идти по **новому** коду.

⚠️ Проверка **чистая**: запись реестра и задание снимаются в конце, переписка
остаётся (её видно в окне — это и есть «переписка видна в чате»).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
BRIDGE = REPO / "tools" / "minigen-gui" / "bridge"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "carousel"))

import fleet_launch  # noqa: E402  — так поднимает нитку круг


def free_areas() -> list[str]:
    """Области, где никто не работает (по факту: сессии + реестр)."""
    import minigen_core as core
    busy: set = set()
    try:
        for name in (core.running_areas() or set()):
            busy.add(str(name)[2:] if str(name).startswith("p-") else str(name))
    except Exception:  # noqa: BLE001
        pass
    try:
        for area in core.areas():
            if core.live_sessions(area):
                busy.add(str(area.get("slug") or ""))
    except Exception:  # noqa: BLE001
        pass
    return [str(a.get("slug") or "") for a in core.areas()
            if str(a.get("slug") or "") and str(a.get("slug") or "") not in busy]


def run_bridge(area: str, text: str, wait: float = 90.0) -> dict:
    """Поднять мост программы и поднять нитку вкладкой «с другой стороны»."""
    env = dict(os.environ)
    env["MINIGEN_DAEMON_DIR"] = str(HERE)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    proc = subprocess.Popen([sys.executable, str(BRIDGE / "minigen_bridge.py")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                            env=env, cwd=str(BRIDGE))
    counter = {"n": 0}

    def call(cmd: str, args: dict | None = None) -> dict:
        counter["n"] += 1
        proc.stdin.write(json.dumps({"id": str(counter["n"]), "cmd": cmd,
                                     "args": args or {}}, ensure_ascii=False) + "\n")
        proc.stdin.flush()
        line = proc.stdout.readline()
        try:
            envelope = json.loads(line)
        except ValueError:
            return {"ok": False, "error": "мост не ответил: %s" % line[:200]}
        # ⚠️ Мост отвечает **конвертом**: `{"id":…, "ok":…, "data": {…}}`.
        # Дальше работаем с содержимым (`data`), а не с конвертом.
        if isinstance(envelope, dict) and "data" in envelope:
            data = envelope.get("data")
            return data if isinstance(data, dict) else {"ok": False, "error": "пустой ответ"}
        return envelope if isinstance(envelope, dict) else {"ok": False}

    out: dict = {"area": area}
    try:
        call("state.snapshot", {"sessions": False})
        started = time.time()
        result = fleet_launch.raise_tab(area, "", "проверка #471 — %s" % area, text,
                                       wait=wait)
        out["raise"] = result
        out["raise_seconds"] = round(time.time() - started, 1)
        task_id = str(result.get("task_id") or "")
        deadline = time.time() + 240
        status = ""
        while time.time() < deadline:
            tasks = call("agents.tasks.list").get("tasks") or []
            mine = [t for t in tasks if str(t.get("id")) == task_id]
            status = str((mine[0] if mine else {}).get("status") or "")
            if status in ("done", "failed"):
                break
            time.sleep(5)
        out["status"] = status
        task = [t for t in (call("agents.tasks.list").get("tasks") or [])
                if str(t.get("id")) == task_id]
        out["task"] = task[0] if task else {}
        chats = call("agents.chats").get("chats") or []
        mine = [c for c in chats if str(c.get("key")) == str(result.get("key"))]
        out["registry"] = mine[0] if mine else {}
        out["messages"] = int((mine[0] if mine else {}).get("messages") or 0)
        out["chats_seen"] = [str(c.get("key")) for c in chats]
    finally:
        try:
            proc.stdin.close()
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
    return out


def cleanup(area: str) -> dict:
    """Убрать следы пробы: задание из очереди и запись агента из реестра.

    ⚠️ Без этого окно показывало бы умершего агента как живого, а очередь
    копила бы задания. Переписка (файл чата) остаётся — её видно в окне.
    """
    import json as _json
    import os as _os
    from pathlib import Path as _Path

    local = _Path(_os.environ.get("LOCALAPPDATA", str(_Path.home()))) / "minigen-gui"
    out: dict = {"area": area, "task_removed": False, "entry_removed": False}
    queue = local / "agent-tasks.json"
    try:
        data = _json.loads(queue.read_text(encoding="utf-8"))
        items = [i for i in (data.get("tasks") or []) if isinstance(i, dict)]
        rest = [i for i in items
                if str(i.get("area") or "") != str(area or "")
                and str(i.get("slug") or "") != "fleet-%s" % area]
        if len(rest) != len(items):
            data["tasks"] = rest
            tmp = queue.with_suffix(".cleanup.tmp")
            tmp.write_text(_json.dumps(data, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(str(tmp), str(queue))
            out["task_removed"] = True
    except (OSError, ValueError):
        pass
    registry = local / "agent-chats.json"
    try:
        data = _json.loads(registry.read_text(encoding="utf-8"))
        items = [i for i in (data.get("chats") or []) if isinstance(i, dict)]
        key = "agent:fleet-%s" % area
        rest = [i for i in items if str(i.get("key") or "") != key]
        if len(rest) != len(items):
            data["chats"] = rest
            tmp = registry.with_suffix(".cleanup.tmp")
            tmp.write_text(_json.dumps(data, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            os.replace(str(tmp), str(registry))
            out["entry_removed"] = True
    except (OSError, ValueError):
        pass
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--area", default="", help="область для проверки")
    parser.add_argument("--list", action="store_true", help="свободные области")
    parser.add_argument("--cleanup", action="store_true",
                        help="убрать следы пробы (задание и запись агента)")
    parser.add_argument("--text", default="Ответь одним словом: работа (проверка #471).",
                        help="текст задания для нитки")
    args = parser.parse_args()

    if args.cleanup:
        print(json.dumps(cleanup(args.area), ensure_ascii=False, indent=2))
        return 0
    if args.list or not args.area:
        print(json.dumps({"free_areas": free_areas()}, ensure_ascii=False, indent=2))
        return 0

    data = run_bridge(args.area, args.text)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    ok = bool(data.get("raise", {}).get("ok")) and data.get("status") == "done"
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
