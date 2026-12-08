#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Воркер флота: одна полоса — один проект (D-267, NIGHT_MODE §16).

Воркер НЕ переписывает карусель: он берёт готовый каркас
(`matrica-night-carousel.py`) и задаёт ему проектные величины — раздел
КАРМАНА, репозиторий, клон, базовую ветку, свою область и своё состояние.
Каркас уже умеет всё тяжёлое: сессию, промт, проверку выполнения, закрытие,
архив, возврат невыполненного в очередь.

Что добавляет воркер поверх каркаса:

  * **потолок машины** (§16.3): перед стартом сессии место берётся в общем
    реестре слотов (`fleet_slots.py`) — на этой машине не больше 6 живых агентов,
    и старые карусели («Матрица РМЗ», Сарафан, МиниГен) считаются в том же
    счётчике;
  * **канал библиотеки**: корзину раздела читает библиотечный канал
    (`fleet_karman.read_section`) — он работает для любого раздела, а токены
    разделов выданы не у всех проектов;
  * **готовность по PR**: выполнение подтверждается слитым PR (основной
    признак), а открытый PR с пометкой промта — тоже зачёт («работа сделана,
    мёрж за владельцем»). Архив в КАРМАНе — необязательный признак: токена
    раздела может не быть;
  * **простой без заданий**: если раздел пуст, воркер не крутится вхолостую —
    он выходит, а Управляющий (§16.5) кладёт в корзину задание по обслуживанию.

Запуск (Управляющий флота запускает сам, руками — только для проверки):
    python project_carousel.py --section trener --config <путь к конфигу>
    python project_carousel.py --section trener --status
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

#: Модуль тихих обращений к GitHub (грузим один раз).
#:
#: ⚠️ Живой случай 05.12: `gh` звался без `CREATE_NO_WINDOW` ⇒ каждое
#: обращение открывало окно терминала, а список PR брался по разу на
#: каждый промт ⇒ поток запросов без нужды. Модуль рядом: если его нет —
#: работаем как раньше (см. `_gh_quiet`).
_GH_QUIET = None
LOCAL = Path(os.environ.get("LOCALAPPDATA", r"C:\Users\valstan\AppData\Local")) / "mcode-web"

#: Сколько холостых проходов подряд ⇒ воркер выходит (Управляющий его поднимет снова).
IDLE_EXIT_ROUNDS = 2

#: Правила флота. `{BASE}`/`{BASE_SHORT}` подставляет воркер, четыре `%s` —
#: каркас (папка полосы, горячие файлы, незакоммиченные изменения, номер промта).
FLEET_RULES = """Обязательные правила работы (канон репозитория: ADR-0011, ADR-0002, AGENTS.md):

1. ГРАНИЦЫ. Пишешь ТОЛЬКО в своей рабочей папке: %s
   В другие деревья репозитория не ходи, чужие правки не трогай, чужую ветку не переключай.
   Файлы этого промта (твоя территория):
%s%s
2. ВЕТКА И PR (один PR — одна задача). Начало: `git fetch origin`, затем
   `git checkout -b <type>/<slug> {BASE}` (<type> — feat/fix/chore/docs/refactor).
   Прямой push в {BASE} запрещён. В теле PR обязательно напиши строку
   «Промт КАРМАНА #%d» и границы (файлы/задача) — по ней Управляющий ищет выполнение.
3. ГЕЙТ. `git push -u origin <ветка>` → `gh pr create` → дождись, пока проверка именно
   твоего PR зарегистрирована (`gh pr checks` показывает её, а не «no checks reported») →
   `gh pr checks --watch` → читай ВЫВОД, а не код выхода. Красный — чинить, не мержить.
   Зелёный — `gh pr merge --squash` (БЕЗ `--delete-branch`: в связке с `--squash` он
   сносит рабочий worktree полосы — грабля M237, твою папку перестанет видеть git).
   Ветку сноси сам после мержа: `git branch -d <ветка>` (или `git push origin --delete`).
   После мержа: `git fetch origin`, следующий промт начинай от свежего {BASE}.
4. ТЫ В КРУГЕ ФЛОТА. На этом проекте ты один: другие полосы круга ведут ДРУГИЕ
   проекты, в этот репозиторий не лезь. Тяжёлые общие файлы не правь «на всякий
   случай»: сначала `git fetch origin`; если чужая ветка с правкой ещё не слита —
   этот файл не трогай, запиши потребность в PR и двигайся дальше по промту.
   Правило репо: «границы пересеклись — второй ждёт merge первого и ребейзит свою
   ветку до начала правок».
5. СТЕНД — общий ресурс машины. Перед подъёмом проверь порты; чужой стенд не
   сноси, убирай только свой.
6. ПРАВКИ ФАЙЛОВ — файловыми инструментами (write/edit), НЕ через PowerShell-конвейер
   (`Get-Content | Set-Content` портит UTF-8 и кириллицу).
7. ДЕЛЕГИРОВАНИЕ субагентам не рассчитывай (пул MiniMax может быть исчерпан —
   «not enough credits»): разведку и проверки делай сам.
8. ПРОД не трогай: деплой и релиз — только по слову владельца.
9. АРХИВ ПРОМТА в КАРМАНе может не открыться (токена раздела может не быть) —
   тогда не архивируй, просто скажи об этом в сводке. Выполнение подтверждается
   слитым PR: пометка промта в теле PR (пункт 2).
10. ДОКУМЕНТЫ репозитория: по правилам репо обнови то, что относится к твоей задаче
    (SESSION_HANDOFF / COMPLETED / PENDING). Чужие записи не выпиливай.
11. ФИНАЛ. Напечатай ИТОГОВУЮ СВОДКУ: что сделано (с номерами PR), что не сделано и почему,
    что дальше. После сводки остановись — сессию закроют, работу продолжит новая сессия.
12. ЯЗЫК. Все финальные сообщения, сводки и объяснения — на РУССКОМ (канон репозитория:
    «All final messages, summaries, explanations, and recommendations to the user must be
    in Russian»). Идентификаторы, имена файлов и команды — как есть.
"""


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_config(section: str, path: str = "") -> dict:
    """Конфигурация проекта: её пишет Управляющий флота."""
    if path:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    target = FLEET_HOME / "projects" / ("%s.json" % section)
    return json.loads(target.read_text(encoding="utf-8-sig"))


def base_short(base_branch: str) -> str:
    return base_branch.split("/")[-1] if base_branch else "main"


def prepare(cfg: dict):
    """Каркас + проектные величины этого проекта."""
    section = cfg["section"]
    core = load_module("carousel_core_" + section, HERE / "matrica-night-carousel.py")
    fleet_slots = load_module("fleet_slots", HERE / "fleet_slots.py")
    fleet_karman = load_module("fleet_karman", HERE / "fleet_karman.py")

    base_branch = cfg.get("base_branch") or "origin/main"
    core.PROJECT = section
    core.REPO = cfg.get("repo") or ""
    core.KEYS = Path.home() / ".fleet-keys" / section
    core.STATE = LOCAL / ("fleet-carousel-%s-state.json" % section)
    core.LOG = LOCAL / ("fleet-carousel-%s.log" % section)
    # ⚠️ Промт КАРМАНА #471: круг поднимает нитку **вкладкой в «МиниГене»** по
    # умолчанию для своих областей — это дешёвый режим (1,06 МБ на агента
    # против ≈378 МБ у нитки без окна). Режим переключается машинным
    # переключателем (поле `launch` в конфиге областей), а не правкой кода.
    core.LAUNCH_MODE_DEFAULT = "tab"
    core.LANES = [{
        "n": 1,
        # Живой случай 04.12: без «section» каркас брал место под ОБЛАСТЬЮ
        # («karman»), а воркер - под РАЗДЕЛОМ («KARMAN») => одно место в
        # реестре занималось дважды (см. fleet_slots.key). Полоса называет себя
        # разделом: одна запись, одно место.
        "section": section,
        "slug": cfg.get("area") or section,
        "title": cfg.get("title") or section,
        "folder": cfg.get("clone") or "",
        "queue": [],
    }]
    core.RESERVE = []
    core.CONFLICT_PAIRS = set()
    core.HOT_FILES = {}
    core.PROMPT_NOTES = {}
    core.BASE_BRANCH = base_branch
    core.BASE_BRANCH_SHORT = base_short(base_branch)
    core.SCRIPT_PATH = Path(__file__).resolve()
    core.RULES_OVERRIDE = (FLEET_RULES
                            .replace("{BASE}", base_branch)
                            .replace("{BASE_SHORT}", base_short(base_branch)))
    core.ARCHIVE_HINT = (
        "9. АРХИВ ПРОМТА — по факту выполнения (архив = «сделано»). Токена раздела `"
        + section + "` может не быть ⇒ канал архива ответит 403, и это не ошибка: "
        "выполнение подтверждается слитым PR (пометка промта в теле PR).")

    # ── корзина раздела через библиотечный канал (читает любой раздел)
    def karman_section(archived: bool = False):
        data, err = fleet_karman.read_section(section, archived=archived)
        if data is None:
            core.log("КАРМАН: раздел %s не прочитан (%s)" % (section, err))
            return None
        return data

    core.karman_section = karman_section

    # ── потолок машины: место берём под блокировкой (fleet_slots)
    def start_session(lane: dict, prompt_text: str, ls: dict = None) -> bool:
        area = lane.get("slug") or section
        # ⚠️ Заявка оператора — вне очереди (§12.2): пока она ждёт, место
        #    освобождения достаётся ей, а круг ждёт.
        if fleet_slots.operator_request_pending():
            core.log("ПОЛОСА 1: ждёт заявка оператора (§12.2) — место уступаю")
            return False
        # `circle=True`: бронь круга не блокирует сам круг (см. fleet_slots).
        if not fleet_slots.claim(section, area=area, circle=True):
            core.log("ПОЛОСА 1: место не выдано (потолок %d живых агентов на машине) — жду"
                     % fleet_slots.cap())
            return False
        ok = _core_start_session(lane, prompt_text, ls)
        if not ok:
            fleet_slots.release(section)
        return ok

    _core_start_session = core.start_session
    core.start_session = start_session

    # ── готовность: слитый PR (основной) либо открытый PR с пометкой промта
    _core_verify = core.verify_prompt

    def verify_prompt(prompt_id: int, min_number: int = 0, rework: bool = False):
        ok, why = _core_verify(prompt_id, min_number=min_number, rework=rework)
        if ok:
            return ok, why
        pr = _pr_for(core, cfg.get("repo") or "", prompt_id, min_number, state="open")
        if pr:
            return True, "открытый PR #%d (работа сделана, мёрж за владельцем)" % pr
        return ok, why

    core.verify_prompt = verify_prompt

    # ── «жив ли воркер этого проекта»
    def worker_alive() -> bool:
        # ⚠️ Имя файла в строке запуска — `project_carousel.py` (подчёркивание).
        # Ищем оба написания: по одному воркер не видел воркера и второй
        # поднимался рядом (живой случай 30.11).
        ps = ("(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
              "Where-Object { $_.CommandLine -like '*project*carousel*.py*' -and "
              "$_.CommandLine -like '*%s*' -and "
              "$_.ProcessId -ne %d } | Measure-Object).Count"
              % (section, os.getpid()))
        try:
            # ⚠️ CREATE_NO_WINDOW обязателен: карусель идёт **без консоли**, а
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

    core.worker_alive = worker_alive
    return core


def _gh_quiet():
    """Модуль тихих обращений к GitHub рядом с каракасом (может отсутствовать — не беда)."""
    global _GH_QUIET
    if _GH_QUIET is None:
        spec = importlib.util.spec_from_file_location(
            "gh_quiet", str(Path(__file__).resolve().parent / "gh_quiet.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _GH_QUIET = mod
    return _GH_QUIET


def _pr_for(core, repo: str, prompt_id: int, min_number: int, state: str = "open") -> int:
    """Номер PR с пометкой промта (merged или open).

    ⚠️ Живой случай 05.12: список PR брался из GitHub на каждый вызов ⇒
    поток запросов и окна терминала. Теперь — тихо и из кэша
    (`gh_quiet.find_pr`).
    """
    if not repo:
        return 0
    try:
        return int(_gh_quiet().find_pr(repo, prompt_id, state,
                                       min_number=min_number) or 0)
    except Exception:  # noqa: BLE001 — модуля нет ⇒ работаем как раньше
        pass
    try:
        proc = subprocess.run(
            ["gh", "api", "repos/%s/pulls?state=%s&per_page=100&sort=updated&direction=desc"
             % (repo, state)],
            capture_output=True, encoding="utf-8", errors="replace", timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001
        return 0
    if proc.returncode != 0:
        return 0
    try:
        prs = json.loads(proc.stdout or "[]")
    except ValueError:
        return 0
    needle = ("промт кармана #%d" % prompt_id)
    for pr in prs:
        number = int(pr.get("number") or 0)
        if number <= min_number:
            continue
        body = ((pr.get("body") or "") + " " + (pr.get("title") or "")).lower()
        if needle in body:
            return number
    return 0


def lane_idle(core, st: dict) -> bool:
    """Полоса ничего не делает: ни сессии, ни промта в работе, очередь пуста."""
    for lane in core.LANES:
        ls = (st.get("lanes") or {}).get(lane["slug"]) or {}
        if ls.get("cur") or ls.get("pending") or ls.get("queue"):
            return False
    return True


def main() -> int:
    ap = argparse.ArgumentParser(description="Воркер флота: одна полоса — один проект")
    ap.add_argument("--section", required=True, help="раздел КАРМАНА (проект)")
    ap.add_argument("--config", default="", help="путь к конфигурации проекта")
    ap.add_argument("--once", action="store_true", help="один проход и выход")
    ap.add_argument("--status", action="store_true", help="только отчёт")
    args = ap.parse_args()

    cfg = load_config(args.section, args.config)
    core = prepare(cfg)
    st = core.load_state()
    if args.status:
        for lane in core.LANES:
            ls = (st.get("lanes") or {}).get(lane["slug"]) or {}
            print("Полоса «%s» [%s]: промт %s · фаза %s · очередь %s · выполнено %s"
                  % (lane["title"], lane["slug"], ls.get("pending") or "—",
                     (ls.get("cur") or {}).get("phase") or "—",
                     ls.get("queue") or "[]", ls.get("done") or "[]"))
        print("Журнал: %s" % core.LOG)
        return 0

    if core.worker_alive():
        core.log("воркер проекта %s уже есть — второй не запускаю" % args.section)
        return 0

    core.log("=== воркер флота: проект %s (%s) ===" % (args.section, cfg.get("repo") or ""))
    idle_rounds = 0
    try:
        while True:
            try:
                st = core.load_state()
                core.tick(st)
            except Exception as exc:  # noqa: BLE001
                core.log("ОШИБКА прохода: %r" % (exc,))
                st = core.load_state()
            if lane_idle(core, st):
                idle_rounds += 1
                if idle_rounds >= IDLE_EXIT_ROUNDS:
                    core.log("проект %s: живых промтов нет — воркер выходит" % args.section)
                    break
            else:
                idle_rounds = 0
            if args.once:
                break
            time.sleep(int(core.POLL_SEC))
    finally:
        # ⚠️ Видимость честная: умерший агент не должен висеть в окне «живым».
        # Запись реестра снимаем, когда воркер выходит (заказ владельца 01.12).
        try:
            core._fleet_launch().unregister(cfg.get("area") or args.section)
        except Exception:  # noqa: BLE001 — реестр не главное
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
