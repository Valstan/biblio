# -*- coding: utf-8 -*-
r"""Сквозная живая проверка: нитка вкладкой в «МиниГене» (промты #471, #472).

Запуск:
    python tools/minimax-project-areas/minigen_tab_launch_check.py --area kultura
    python tools/minimax-project-areas/minigen_tab_launch_check.py --list
    python tools/minimax-project-areas/minigen_tab_launch_check.py --fallback --area kultura
    python tools/minimax-project-areas/minigen_tab_launch_check.py --cleanup --area kultura

Что проверяет. Механика #471 — **внешний вход** в программу: круг пишет
задание в очередь (`agent-tasks.json`), программа читает его, открывает
вкладку, отдаёт текст агенту и пишет статус назад. Проверка поднимает
мост программы (тот же код, что у окна) и **с другой стороны** — как круг —
пишет задание в очередь и ждёт статуса.

⚠️ Промт КАРМАНА #472 (уточнение #471) добавляет к проверке **правила ключей**:
- программа открывает **своего** агента области — по ключу `agent:<слаг>`;
- запись круга (`agent:fleet-<область>`) — **чужая**: программа её не
  переписывает и не считает своей;
- круг, которому программа не ответила, **откатывается на режим без окна** и
  пишет причину в журнал (режим `--fallback`).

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


def _chat_file(key: str) -> Path:
    """Файл переписки агента (как у программы)."""
    local = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
    raw = "".join(ch if (ch.isalnum() or ch in "-_") else "-" for ch in str(key or ""))
    return local / ("chat-history-%s.json" % (raw.strip("-") or "chat"))


def _registry_rows() -> list[dict]:
    """Записи реестра агентских чатов — как их видит окно."""
    local = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
    try:
        data = json.loads((local / "agent-chats.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("chats") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        key = str(row.get("key") or "")
        row["foreign"] = key.startswith("agent:fleet-")
        row["messages"] = len(_chat_messages(key))
        out.append(row)
    return out


def _chat_messages(key: str) -> list[dict]:
    """Реплики переписки агента (файл на диске — окно читает оттуда же)."""
    try:
        data = json.loads(_chat_file(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("messages") if isinstance(data, dict) else data
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def _answer_of(key: str) -> str:
    """Последняя реплика агента из переписки (окно её показывает)."""
    try:
        data = json.loads(_chat_file(key).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    items = data.get("messages") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return ""
    for item in reversed(items):
        if isinstance(item, dict) and str(item.get("role") or "") == "assistant":
            return str(item.get("text") or "")[:400]
    return ""


def run_bridge(area: str, text: str, wait: float = 90.0,
               queue: tuple[Path, Path] | None = None) -> dict:
    """Поднять мост программы и поднять нитку вкладкой «с другой стороны».

    ⚠️ `queue` — отдельный файл очереди пробы (промт #472): установленная
    программа на этой машине его не видит ⇒ никто не отбирает задание у пробы,
    и проверка идёт ровно по **новому** коду (раскатка — по слову владельца).
    """
    env = dict(os.environ)
    env["MINIGEN_DAEMON_DIR"] = str(HERE)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    if queue is None:
        command = [sys.executable, str(BRIDGE / "minigen_bridge.py")]
    else:
        # мост с **подменённым** файлом очереди (тот же код, другая очередь)
        wrapper = (
            "import sys;from pathlib import Path;"
            "sys.path.insert(0, %r);"
            "import minigen_agent_tasks as t;"
            "t.TASKS_FILE=Path(%r);t.LOCK_FILE=Path(%r);"
            "import minigen_bridge;sys.argv=[sys.argv[0]];"
            "raise SystemExit(minigen_bridge.main())"
        ) % (str(BRIDGE), str(queue[0]), str(queue[1]))
        command = [sys.executable, "-c", wrapper]
    proc = subprocess.Popen(command,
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
    # ⚠️ Промт #472: вкладку открывает **свой** агент области, а запись круга
    #    (`agent:fleet-<область>`) программа не трогает.
    own_key = "agent:%s" % area
    circle_key = "agent:fleet-%s" % area
    saved = None
    if queue is not None:
        saved = (fleet_launch.TASKS_FILE, fleet_launch.LOCK_FILE)
        fleet_launch.TASKS_FILE = queue[0]
        fleet_launch.LOCK_FILE = queue[1]
    try:
        call("state.snapshot", {"sessions": False})
        started = time.time()
        result = fleet_launch.raise_tab(area, "", "проверка #472 — %s" % area, text,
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
        # ⚠️ Реестр читаем **с диска**: он общий для программы и пробы, и это
        #    ровно то, что видит владелец в окне («Агенты внутри «МиниГена»»).
        registry = _registry_rows()
        out["registry"] = next((row for row in registry
                                if str(row.get("key")) == own_key), {})
        out["messages"] = int(out["registry"].get("messages") or 0)
        out["chats_seen"] = [str(row.get("key")) for row in registry]
        # ⚠️ Промт #472: вкладку открывает **свой** агент области, а запись круга
        #    (`agent:fleet-<область>`) программа не трогает.
        out["own_key"] = own_key
        out["own_in_registry"] = any(str(row.get("key")) == own_key
                                     for row in registry)
        out["circle_key"] = circle_key
        out["circle_in_registry"] = any(str(row.get("key")) == circle_key
                                        for row in registry)
        out["tab_key"] = str(result.get("tab_key") or "")
        out["answer"] = _answer_of(str(result.get("tab_key") or own_key))
    finally:
        if saved is not None:
            fleet_launch.TASKS_FILE, fleet_launch.LOCK_FILE = saved
        try:
            proc.stdin.close()
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
    return out


def fallback(area: str, wait: float = 15.0,
             queue: tuple[Path, Path] | None = None) -> dict:
    """Честный откат: программа не взяла задание ⇒ круг откатывается.

    ⚠️ Промт КАРМАНА #472: круг не должен «молча не стартовать» — он пишет
    причину и возвращает задание в файле как **ошибку** (чтобы программа
    потом не подняла лишнюю нитку в дереве круга).

    ⚠️ `queue` — отдельный файл очереди: его **никто не читает** ⇒ это и есть
    случай «программа недоступна» (окна нет или программа не читает очередь).
    """
    out: dict = {"area": area}
    saved = None
    if queue is not None:
        saved = (fleet_launch.TASKS_FILE, fleet_launch.LOCK_FILE)
        fleet_launch.TASKS_FILE = queue[0]
        fleet_launch.LOCK_FILE = queue[1]
    try:
        started = time.time()
        result = fleet_launch.raise_tab(area, "", "проверка отката #472 — %s" % area,
                                        "Ответь одним словом: работа.", wait=wait)
        out["raise"] = result
        out["seconds"] = round(time.time() - started, 1)
        task_id = str(result.get("task_id") or "")
        item = fleet_launch.task_of(task_id) if task_id else {}
        out["task_status"] = str(item.get("status") or "")
        out["task_error"] = str(item.get("error") or "")
        out["pending_left"] = len([
            t for t in fleet_launch.load_tasks()
            if str(t.get("status") or "") == "pending"])
    finally:
        if saved is not None:
            fleet_launch.TASKS_FILE, fleet_launch.LOCK_FILE = saved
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
        # убираем и запись круга, и запись программы (обе — следы пробы)
        keys = ("agent:fleet-%s" % area, "agent:%s" % area)
        rest = [i for i in items if str(i.get("key") or "") not in keys]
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
    parser.add_argument("--fallback", action="store_true",
                        help="проверка честного отката (программа не взяла задание)")
    parser.add_argument("--own-queue", action="store_true",
                        help="очередь пробы — отдельный файл: установленная программа "
                             "её не видит (проверка идёт по новому коду)")
    parser.add_argument("--text", default="Ответь одним словом: работа (проверка #472).",
                        help="текст задания для нитки")
    args = parser.parse_args()

    if args.cleanup:
        print(json.dumps(cleanup(args.area), ensure_ascii=False, indent=2))
        return 0
    if args.list or not args.area:
        print(json.dumps({"free_areas": free_areas()}, ensure_ascii=False, indent=2))
        return 0

    queue = None
    if args.own_queue:
        probe_dir = Path(os.environ.get("TEMP", ".")) / "minigen-probe-queue"
        probe_dir.mkdir(parents=True, exist_ok=True)
        queue = (probe_dir / "agent-tasks.json", probe_dir / "agent-tasks.lock")

    if args.fallback:
        data = fallback(args.area, queue=queue)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        ok = (not data.get("raise", {}).get("ok")
              and not data.get("raise", {}).get("claimed")
              and data.get("task_status") == "failed")
        return 0 if ok else 1

    data = run_bridge(args.area, args.text, queue=queue)
    print(json.dumps(data, ensure_ascii=False, indent=2))
    ok = (bool(data.get("raise", {}).get("ok"))
          and data.get("status") == "done"
          and data.get("own_in_registry")
          and not data.get("circle_in_registry"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
