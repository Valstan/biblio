#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Управляющий флотом: круглосуточный круг проектов (D-267, NIGHT_MODE §16).

Заказ владельца (30.11.2026, ~11:37 МСК): раздать всем проектам по одному
промту из корзины, гонять по кругу, не больше шести живых агентов на машине,
управлять всем самому, круглые сутки; если заданий нет — безопасная работа.

Как устроено:

  * **Круг** — реестр `.claude/fleet/fleet.json` в репозитории Мозга (§16.4;
    единственный источник состава круга, дублировать его нельзя).
  * **Задания** — разделы КАРМАНА, по разделу на проект (§16.1). Управляющий их
    только читает; кладёт в корзину свои задания по обслуживанию, когда заявок
    нет (§16.5).
  * **Место** — общий потолок 6 живых агентов на машине (§16.3). Считаются все
    области: полосы «Матрицы РМЗ», Сарафан, МиниГен, флот и сам Управляющий.
  * **Полоса на проект** — воркер (`project_carousel.py`): одна область, один
    промт за раз. Воркер сам выходит, когда живых промтов нет (§16.5 — тогда
    Управляющий кладёт в корзину задание по обслуживанию).

Порядок прохода:

  1. прочитать корзину всех разделов круга;
  2. посчитать живые сессии машины и свободные места;
  3. наполнить корзину заданиями по обслуживанию (§16.5), если заявок нет;
  4. выбрать следующие проекты круга (§16.2: первым идёт тот, у кого промты
     ждут дольше) и поднять их воркеры, пока есть место;
  5. дождаться, пока воркер закончит, и взять следующего.

Запуск:
    python fleet_carousel.py --status      # отчёт: круг, места, кто занят
    python fleet_carousel.py --once        # один проход
    python fleet_carousel.py               # демон (круглосуточно)
    python fleet_carousel.py --watch       # смотритель: поднимает демон, если он упал
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

FLEET_HOME = Path(os.environ.get("FLEET_HOME", r"C:\Users\valstan\bin\fleet"))
#: Каталог рантайма — там состояние воркера каждого проекта (его файл).
LOCAL = Path(os.environ.get("LOCALAPPDATA", r"C:\Users\valstan\AppData\Local")) / "mcode-web"
STATE_FILE = FLEET_HOME / "fleet-state.json"
LOG_FILE = FLEET_HOME / "fleet-carousel.log"
PROJECTS_DIR = FLEET_HOME / "projects"
#: Файл с pid управляющего: строка запуска у запускалки и у самого управляющего
#: разная (`fleet-carousel.py` против `fleet_carousel.py`), и по ней одного
#: процесса не отличить от воркера проекта.
MANAGER_PID_FILE = FLEET_HOME / "manager.pid"
#: Файл pid смотрителя: без него второй смотритель поднимался рядом
#: (живой случай 30.11 — их поднимал супервизор смены каждые 5 минут).
WATCHER_PID_FILE = FLEET_HOME / "watcher.pid"
WORKER = HERE / "project_carousel.py"

#: Как часто смотрим на корзину и место (сек).
POLL_SEC = 45

#: Пауза между двумя заданиями по обслуживанию одного проекта (сек).
MAINTENANCE_COOLDOWN_SEC = 5400


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


registry_mod = load_module("fleet_registry", HERE / "fleet_registry.py")
karman_mod = load_module("fleet_karman", HERE / "fleet_karman.py")
slots_mod = load_module("fleet_slots", HERE / "fleet_slots.py")
#: Модуль подъёма нитки — **один** на процесс: в нём живёт кэш проверки моста
#: окна (перезагружать модуль каждый проход ⇒ кэш пустой, а проверка моста
#: стоит процессов).
launch_mod = load_module("fleet_launch", HERE / "fleet_launch.py")


# ────────────────────────────────────────────────────────── журнал

def log(msg: str) -> None:
    line = "%s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        FLEET_HOME.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ────────────────────────────────────────────────────────── состояние

def default_state() -> dict:
    return {"started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "workers": {},
            "maintenance": {}, "rounds": 0}


def load_state() -> dict:
    try:
        st = json.loads(STATE_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(st, dict):
            st.setdefault("workers", {})
            st.setdefault("maintenance", {})
            return st
    except (OSError, ValueError):
        pass
    return default_state()


def save_state(st: dict) -> None:
    try:
        FLEET_HOME.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(STATE_FILE))
    except OSError:
        pass


# ────────────────────────────────────────────────────────── процессы

def pid_alive(pid: int) -> bool:
    """Жив ли процесс (Windows — через OpenProcess, без `os.kill`)."""
    if not pid:
        return False
    if os.name == "nt":
        try:
            import ctypes

            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                return True
            return False
        except Exception:  # noqa: BLE001
            return False
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    return True


def _pid_from_file(path: Path) -> int:
    try:
        return int(path.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return 0


def _write_pid(path: Path) -> None:
    try:
        FLEET_HOME.mkdir(parents=True, exist_ok=True)
        path.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def manager_alive() -> bool:
    """Жив ли управляющий флотом (по файлу pid)."""
    pid = _pid_from_file(MANAGER_PID_FILE)
    if pid and pid != os.getpid() and pid_alive(pid):
        return True
    # запасной путь — строка запуска: имя файла у запускалки и у самого
    # управляющего разное (`fleet-carousel.py` против `fleet_carousel.py`),
    # поэтому ищем оба и отсекаем воркеров проектов и смотрителя.
    ps = ("(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Where-Object { $_.CommandLine -like '*fleet*carousel*.py*' -and "
          "$_.CommandLine -notlike '*project_carousel*' -and "
          "$_.CommandLine -notlike '*--watch*' -and "
          "$_.ProcessId -ne %d } | Measure-Object).Count" % os.getpid())
    try:
        # ⚠️ CREATE_NO_WINDOW обязателен: управляющий идёт **без консоли**, а
        # дочерний powershell без этого флага получает свою ⇒ на экране
        # мигает окно, которое тут же закрывается (жалоба владельца 08.12).
        proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                              capture_output=True, text=True, timeout=90,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001
        return True
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line.isdigit():
            return int(line) > 0
    return True


def watcher_alive() -> bool:
    """Жив ли смотритель флота (по файлу pid)."""
    pid = _pid_from_file(WATCHER_PID_FILE)
    return bool(pid and pid != os.getpid() and pid_alive(pid))


# ────────────────────────────────────────────────────────── корзина

def read_basket(registry: dict) -> dict:
    """Живые промты каждого раздела круга: {раздел: {prompts: [...]}}."""
    out = {}
    for section in registry_mod.sections(registry):
        data, err = karman_mod.read_section(section)
        if data is None:
            log("КАРМАН: раздел %s не прочитан (%s)" % (section, err))
            out[section] = {"prompts": [], "error": err}
            continue
        out[section] = data
    return out


def archive_previous(basket: dict, section: str) -> list:
    """Убрать прежние записи раздела в архив — каналом раздела (токен есть).

    ⚠️ Промт КАРМАНА #1369: без этого новое задание по обслуживанию **сливается**
    с прежней записью (правило пары КАРМАНА: два общих слова по стему в
    заголовке + окно 3 часа) ⇒ новая запись не создаётся, id остаётся прежним,
    а прежний id уже в списке «известных» у воркера ⇒ **проект молча не
    получает работу** (живой случай 05.12: 16:10 trener, 16:18 vMalmyzhe).

    Архивируются **все живые записи** раздела: публикация обслуживания
    разрешена только когда незакрытой работы нет, значит живые записи —
    уже сделанные.

    Возвращает список архивированных id; неудачи — в журнал, честно.
    """
    out = []
    for item in registry_mod.pending(basket, section):
        pid = int(item.get("id") or 0)
        if not pid:
            continue
        ok, why = karman_mod.archive_prompt(section, pid)
        if ok:
            out.append(pid)
            log("ФЛОТ: прежняя запись #%d раздела %s отправлена в архив" % (pid, section))
        else:
            log("ФЛОТ: прежняя запись #%d раздела %s не архивирована (%s) — новое "
                "задание может слиться с ней" % (pid, section, why))
    # Архивные записи из живых — убираем: они больше не в работе.
    live = basket.get(section) or {}
    prompts = live.get("prompts") or []
    if out and isinstance(prompts, list):
        live["prompts"] = [p for p in prompts if int(p.get("id") or 0) not in out]
    return out


def fill_maintenance(registry: dict, basket: dict, st: dict, now: float) -> int:
    """Корзина пуста ⇒ кладём в неё задание по обслуживанию (§16.5).

    Задание — обычный промт в корзине: те же правила круга, тот же потолок,
    тот же отчёт. Кладём только в пустой раздел и не чаще, чем раз в
    MAINTENANCE_COOLDOWN_SEC: иначе круг засоряется заданиями, которые никто
    не успевает взять.

    ⚠️ Промт КАРМАНА #1369: порядок здесь — **сначала архив прежней записи,
    потом публикация**. Иначе сервис склеит новое задание со старым (id не
    изменится ⇒ задание не выдано ⇒ проект молчит). И `merged=true` в ответе —
    **отказ**, а не успех: публикация не засчитывается, выпуск не помечается
    сделанным.
    """
    published = 0
    for section in registry_mod.sections(registry):
        if pending_work(basket, section):
            continue                      # у проекта есть незакрытая работа
        rec = (st.get("maintenance") or {}).get(section) or {}
        last = float(rec.get("published_at") or 0)
        if last and (now - last) < MAINTENANCE_COOLDOWN_SEC:
            continue
        proj = registry_mod.project(registry, section)
        seq = int(rec.get("seq") or 0) + 1
        title = karman_mod.maintenance_title(section, seq, now)
        _, body = karman_mod.maintenance_prompt(
            section, title, proj.get("repo") or "", proj.get("clone") or "",
            proj.get("base_branch") or "origin/main")
        # ⚠️ Сначала архив прежней записи — иначе слияние (живой случай 05.12).
        archive_previous(basket, section)
        res = karman_mod.publish(section, title, body)
        if res.get("merged"):
            log("ФЛОТ: обслуживание %s НЕ опубликовано — КАРМАН слил текст в прежнюю "
                "запись #%s (merged=true: новая запись не создана, id прежний ⇒ "
                "задание не выдано). Причина: прежняя запись не архивирована"
                % (section, res.get("id") or "—"))
            continue
        pid = int(res.get("id") or 0)
        if not pid:
            log("ФЛОТ: обслуживание %s не опубликовано (%s)"
                % (section, res.get("error") or "причина неизвестна"))
            continue
        st.setdefault("maintenance", {})[section] = {"published_at": now,
                                                      "prompt_id": pid, "seq": seq}
        basket[section] = {"prompts": [{"id": pid, "title": title,
                                        "createdAt": time.strftime("%Y-%m-%dT%H:%M:%S")}]}
        published += 1
        log("ФЛОТ: заявок нет ⇒ обслуживание %s опубликовано как промт #%d (выпуск №%d)"
            % (section, pid, seq))
    return published


# ────────────────────────────────────────────────────────── воркеры

def worker_state(section: str) -> dict:
    """Состояние воркера проекта (его файл состояния)."""
    path = LOCAL / ("fleet-carousel-%s-state.json" % section)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def worker_done(section: str, state: dict = None) -> set:
    """Промты, которые воркер этого проекта уже сделал."""
    st = worker_state(section) if state is None else state
    done = set()
    for lane in (st.get("lanes") or {}).values():
        if isinstance(lane, dict):
            done |= set(int(x) for x in (lane.get("done") or []))
    done |= set(int(x) for x in (st.get("done_all") or []))
    return done


def pending_work(basket: dict, section: str, done: set = None) -> list:
    """Живые промты раздела, которых ещё не сделал воркер этого проекта.

    ⚠️ Архив промта: канал открыт — токены разделов выпущены 30.11 для всех
    восьми проектов круга ([D-268](DECISIONS.md) в Мозге), `/api/prompts/section`
    отвечает 200. Архив ставит **воркер** сам, когда убедился в выполнении
    (слитый PR) — и круг, когда публикует новое задание по обслуживанию
    (промт КАРМАНА #1369: иначе новое задание сливается со старым и проект
    молчит). Но брать промт второй раз нельзя в любом случае — иначе одно и
    то же задание выполнялось бы по кругу; «работой» считается то, что ещё не
    закрыто (слитый PR), а не пустая корзина.
    """
    done = worker_done(section) if done is None else set(int(x) for x in done)
    return [p for p in registry_mod.pending(basket, section)
            if int(p.get("id") or 0) not in done]


def busy_sections(registry: dict, st: dict, live: dict) -> set:
    """Разделы, у которых агент уже есть: воркер жив ИЛИ в области есть сессия."""
    busy = set()
    # ⚠️ Обход по КОПИИ: мёртвый воркер убирается из словаря, а обход исходного
    # словаря ронял проход на «dictionary changed size during iteration»
    # (живой случай 30.11, грабли G781: управляющий падал в цикл).
    for section, rec in list((st.get("workers") or {}).items()):
        pid = int(rec.get("pid") or 0)
        if pid_alive(pid):
            busy.add(section)
        else:
            st["workers"].pop(section, None)
    for proj in registry.get("projects") or []:
        area = proj.get("area") or ""
        if live.get(area):
            busy.add(proj.get("section") or "")
    return busy


def write_config(registry: dict, section: str) -> str:
    proj = registry_mod.project(registry, section)
    cfg = {
        "section": section,
        "area": proj.get("area") or section,
        "title": proj.get("title") or section,
        "repo": proj.get("repo") or "",
        "clone": proj.get("clone") or "",
        "base_branch": proj.get("base_branch") or "origin/main",
    }
    PROJECTS_DIR.mkdir(parents=True, exist_ok=True)
    path = PROJECTS_DIR / ("%s.json" % section)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(path)


def start_worker(registry: dict, section: str, st: dict) -> bool:
    """Поднять воркера проекта."""
    cfg_path = write_config(registry, section)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        out = open(LOG_FILE, "a", encoding="utf-8")
    except OSError:
        out = subprocess.DEVNULL
    try:
        proc = subprocess.Popen(
            [sys.executable, str(WORKER), "--section", section, "--config", cfg_path],
            stdout=out, stderr=out, creationflags=flags)
    except Exception as exc:  # noqa: BLE001
        log("ФЛОТ: воркер %s не поднялся (%s)" % (section, exc))
        return False
    st.setdefault("workers", {})[section] = {"pid": proc.pid, "since": time.time(),
                                            "config": cfg_path}
    log("ФЛОТ: воркер %s поднят (pid %s)" % (section, proc.pid))
    return True


# ────────────────────────────────────────────────────────── проход

def check_window_bridge(st: dict) -> bool:
    """Мост окна программы жив? Честное предупреждение — в журнал и в панель.

    ⚠️ Промт КАРМАНА #1369: окно «МиниГена» может жить **без моста** — тогда
    очередь заданий (`agent-tasks.json`) не читает никто, и ни одна нитка круга
    не пойдёт вкладкой (живой случай 05.12: сутки без вкладок, круг крутил
    3–4 проекта вместо 8, а потолок 10 был неподъёмен — вкладка стоит около
    1 МБ против ≈380 МБ у нитки без окна).

    «Окна нет?» — догадка; мост проверяется. Починку окна делает владелец
    (перезапуск «МиниГена») ⇒ предупреждение адресное.

    Состояние — по изменению: молчащий каждый проход предупреждение не
    повторяет.
    """
    try:
        alive = bool(launch_mod.window_bridge_alive(max_age=60.0))
    except Exception as exc:  # noqa: BLE001 — не проверили ⇒ молчим
        log("ФЛОТ: мост окна не проверен (%s)" % exc)
        return True
    prev = (st.get("bridge") or {})
    was = prev.get("alive")
    st["bridge"] = {"alive": alive, "since": time.time()}
    if was is None or bool(was) == alive:
        return alive
    if alive:
        log("ФЛОТ: мост окна «МиниГена» снова жив — задания пойдут вкладкой")
    else:
        text = ("мост окна «МиниГена» не запущен (процесс minigen_bridge.py без "
                "--daemon не найден) — очередь заданий не читает никто, нитки пойдут "
                "без окна; починку окна делает владелец (перезапуск «МиниГена»)")
        log("ФЛОТ: %s" % text)
        try:
            launch_mod.report_to_panel(text, area="")
        except Exception:  # noqa: BLE001 — панель не главное
            pass
    return alive


def run_once(registry: dict, st: dict) -> dict:
    """Один проход круга. Возвращает сводку."""
    now = time.time()
    st["rounds"] = int(st.get("rounds") or 0) + 1
    check_window_bridge(st)
    basket = read_basket(registry)
    live = slots_mod.live_by_area()
    live_total = sum(len(v) for v in live.values())
    cap = slots_mod.cap()

    fill_maintenance(registry, basket, st, now)

    # План — по НЕЗАКРЫТОЙ работе: сделанный промт в корзине не берётся снова
    # (архив ставит воркер сам; пока он не поставлен — id всё равно «известен»).
    work = {}
    for section in registry_mod.sections(registry):
        items = pending_work(basket, section)
        if items:
            work[section] = {"prompts": items}
    busy = busy_sections(registry, st, live)
    order = registry_mod.circle_order(registry, work)
    waiting = [s for s in order
               if s not in busy and registry_mod.pending(work, s)]

    # Заявка оператора — вне очереди (§12.2): пока она ждёт, круг не берёт
    # место и не поднимает воркера.
    operator_wait = slots_mod.operator_request_pending()

    # Сколько воркеров круг держит: столько, сколько машина может дать, и не
    # меньше одного (это и есть «ход» круга). Из «ждущих» берём столько,
    # сколько ещё не занято воркерами круга — иначе круг поднимал бы по
    # воркеру каждый проход (живой случай 30.11: восемь процессов на восемь
    # проектов, а место не досталось никому).
    circle_running = sum(1 for rec in (st.get("workers") or {}).values()
                         if pid_alive(int(rec.get("pid") or 0)))
    allowed = max(1, cap - live_total + circle_running)
    take = max(0, allowed - circle_running) if not operator_wait else 0
    plan = waiting[:take]
    turn = waiting[:1]

    # Бронь места за следующим проектом круга: иначе место освобождения забирает
    # карусель со своей очередью, а проекты круга (ждущие с 28.11) не дождались
    # бы очереди никогда. Бронь не поднимает сессию и не считается живым
    # агентом; пока ждёт заявка оператора, круг место уступает.
    old_reserved = set(st.get("reserved") or {})
    reserved = set()
    if not operator_wait and waiting:
        # Бронь — ЗА ТЕКУЩИМ ХОДОМ: первый проект круга, у которого есть
        # незакрытая работа и который ещё не в работе. Как только ход взял
        # слот, область занята живой сессией ⇒ бронь в счёте мест не значится
        # ⇒ старые карусели снова могут брать место.
        turn = waiting[:1]
        proj = registry_mod.project(registry, turn[0])
        if slots_mod.reserve(turn[0], area=proj.get("area") or ""):
            reserved.add(turn[0])
            if turn[0] not in old_reserved:
                log("ФЛОТ: место в очереди за проектом %s" % turn[0])
    # Бронь, которая переехала на другой ход, снимаем.
    for section in old_reserved - reserved:
        slots_mod.release(section)
        log("ФЛОТ: бронь места %s снята" % section)
    st["reserved"] = {s: {"since": now} for s in reserved}

    started = []
    for section in plan:
        if start_worker(registry, section, st):
            started.append(section)
    if started:
        log("ФЛОТ: место выдано: %s (живых сессий %d, потолок %d)"
            % (", ".join(started), live_total, cap))
    elif plan:
        log("ФЛОТ: место есть, но поднять не удалось: %s" % ", ".join(plan))
    return {"basket": basket, "live": live, "live_total": live_total, "cap": cap,
            "busy": busy, "plan": plan, "started": started, "turn": turn,
            "reserved": sorted(reserved)}


def status(registry: dict, st: dict) -> None:
    basket = read_basket(registry)
    live = slots_mod.live_by_area()
    live_total = sum(len(v) for v in live.values())
    cap = slots_mod.cap()
    busy = busy_sections(registry, st, live)
    print("=" * 78)
    print("Флот — круг проектов на %s" % time.strftime("%Y-%m-%d %H:%M"))
    print("=" * 78)
    print("Живых сессий на машине: %d · потолок %d · свободно мест: %d"
          % (live_total, cap, max(0, cap - live_total)))
    print("Управляющий флотом: %s"
          % ("работает" if manager_alive() else "НЕ РАБОТАЕТ"))
    print("Смотритель флота: %s"
          % ("работает" if watcher_alive() else "НЕ РАБОТАЕТ"))
    workers = [(sec, rec) for sec, rec in (st.get("workers") or {}).items()
               if pid_alive(int(rec.get("pid") or 0))]
    print("Воркеров в работе: %d%s"
          % (len(workers),
             (" (" + ", ".join("%s pid %s" % (sec, rec.get("pid"))
                               for sec, rec in workers) + ")") if workers else ""))
    print("-" * 78)
    for section in registry_mod.circle_order(registry, basket):
        proj = registry_mod.project(registry, section)
        items = pending_work(basket, section)
        ids = [int(p.get("id") or 0) for p in items]
        state = "РАБОТАЕТ" if section in busy else ("ждёт" if ids else "—")
        print("  %-18s %-9s промты: %-14s область %-11s %s"
              % (section, state, ids[:4], proj.get("area") or "—",
                 (proj.get("note") or "")[:40]))
    print("-" * 78)
    print("Журнал: %s" % LOG_FILE)


def main() -> int:
    ap = argparse.ArgumentParser(description="Управляющий флотом (D-267)")
    ap.add_argument("--once", action="store_true", help="один проход и выход")
    ap.add_argument("--status", action="store_true", help="только отчёт")
    ap.add_argument("--watch", action="store_true",
                    help="смотритель: поднимает рабочий процесс, если он упал")
    ap.add_argument("--registry", default="", help="путь к реестру круга")
    args = ap.parse_args()

    try:
        registry = registry_mod.load_registry(args.registry)
    except (OSError, ValueError) as exc:
        log("ФЛОТ: реестр круга не прочитан (%s)" % exc)
        return 1

    st = load_state()
    if args.status:
        status(registry, st)
        return 0

    if args.watch:
        if watcher_alive():
            log("смотритель флота уже есть — второй не запускаю")
            return 0
        _write_pid(WATCHER_PID_FILE)
        log("=== смотритель флота запущен ===")
        while True:
            if not manager_alive():
                log("СМОТРИТЕЛЬ: управляющий флотом не найден — поднимаю заново")
                subprocess.Popen([sys.executable, str(Path(__file__).resolve())],
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                time.sleep(90)
            time.sleep(60)
        return 0

    if manager_alive():
        log("управляющий флотом уже работает — второй не запускаю")
        return 0

    _write_pid(MANAGER_PID_FILE)
    log("=== управляющий флотом запущен (круг: %s) ==="
        % ", ".join(registry_mod.sections(registry)))
    while True:
        try:
            run_once(registry, st)
            save_state(st)
        except Exception as exc:  # noqa: BLE001
            log("ОШИБКА прохода: %r" % (exc,))
        if args.once:
            break
        time.sleep(POLL_SEC)
    return 0


if __name__ == "__main__":
    sys.exit(main())
