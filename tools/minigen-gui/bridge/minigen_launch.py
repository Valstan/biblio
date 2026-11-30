"""Переключатель режима запуска агента (промт КАРМАНА #283, полоса 1).

Заказ владельца (30.11, голосом): «один десктоп и много сессий — переключатель,
замер памяти, круговорот». Три способа запустить агента в экосистеме **уже
есть** — их надо было свести в один переключатель и измерить, а не изобретать
заново:

1. **свой десктоп** — `mcode-project-start.ps1 -Project <slug>`: свой рабочий
   каталог, свои сессии, свой ярлык, в панели задач видно имя проекта. Цена
   режима — **целый экземпляр приложения** на агента;
2. **сессия-вкладка внутри «МиниГена»** — чат с агентом в окне программы, без
   десктопа Минимакса (заказ владельца 28.11, уже исполнен);
3. **вовсе без окна** — `mcode exec` из командной строки (служебные сессии-пробы
   лечащего, ночные карусели, проба «откликнулся ли провайдер»).

Что здесь и почему:

- **словарь режимов** — в `minigen_agent_chats` (там же формат записи
  реестра, где режим и живёт): один список на окно, журнал и отчёт;
- **где хранится выбор**:
  - режим **области** — в **машинном** конфиге областей
    (`mcode-project-areas.json`, рядом с `driver` и `autoheal`);
  - режим **по умолчанию** — в настройках программы (`settings.json`);
  - оба файла — **только на машине**: на другом компьютере у владельца должны
    быть свои локальные области (канон 27.11) ⇒ в публичный репозиторий едет
    только код и правила;
- **порядок смены режима — всегда один**: **остановить старое → поднять
  новое → сохранить переписку и ожидание**. Иначе агент останется без входа,
  а токен протухнет («вендор ответил 401», живой случай 29.11);
- **«работает» = «идёт работа»**: агент без своего десктопа (вкладка в
  «МиниГене» или вовсе без окна) — тоже работающая область, её вход обновляет
  лечащий (см. `minigen_core.agent_run_areas`).
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path
from typing import Any

import minigen_agent_chats as agent_chats
from minigen_agent_chats import (DEFAULT_MODE, MODE_DESKTOP,  # noqa: F401
                                  MODE_HEADLESS, MODE_TAB, MODES, MODE_TITLES,
                                  normalize_mode, mode_title)

#: Ключ настройки программы: режим запуска **по умолчанию**.
DEFAULT_SETTING = "agentLaunchMode"

#: Куда пишется вывод агентов без окна (журнал на машине, не в репозитории).
RUNS_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui" / "agent-runs"

#: Сколько ждём, прежде чем признать процесс умершим.
START_TIMEOUT_S = 4.0


# ─────────────────────────────────────────────────── где хранится выбор

def default_mode() -> str:
    """Режим запуска по умолчанию (настройка машины)."""
    import minigen_state as state
    return normalize_mode(state.read_settings().get(DEFAULT_SETTING))


def set_default_mode(mode: str) -> dict[str, Any]:
    """Записать режим по умолчанию (машинная настройка)."""
    import minigen_state as state
    want = normalize_mode(mode)
    state.write_settings({DEFAULT_SETTING: want})
    return {"ok": True, "mode": want, "title": mode_title(want)}


def area_mode(slug: str) -> str:
    """Режим, объявленный **областью** ("" — область своего режима не объявила)."""
    import minigen_state as state
    cfg = state.read_projects()
    for project in (cfg.get("projects") or []):
        if str(project.get("slug") or "") == str(slug or ""):
            raw = str(project.get("launch") or "").strip().lower()
            return raw if raw in MODES else ""
    return ""


def effective_mode(slug: str) -> str:
    """Действующий режим области: её собственный, иначе общий."""
    own = area_mode(slug)
    return own if own else default_mode()


def set_area_mode(slug: str, mode: str) -> dict[str, Any]:
    """Записать режим области в **машинный** конфиг областей.

    ⚠️ Пустая строка — «режим по умолчанию» (область своего режима не
    объявляет). Конфиг областей — чисто локальная вещь машины: он и в git не
    едет, и в публичный репозиторий ему не место (канон 27.11).
    """
    import minigen_state as state
    slug = str(slug or "").strip()
    if not slug:
        return {"error": "не указана область"}
    want = str(mode or "").strip().lower()
    if want and want not in MODES:
        return {"error": "неизвестный режим: %s" % want}
    cfg = state.read_projects()
    projects = cfg.get("projects") or []
    target = next((p for p in projects if p.get("slug") == slug), None)
    if target is None:
        return {"error": "нет такой области: %s" % slug}
    current = str(target.get("launch") or "").strip().lower()
    if current == want:
        return {"ok": True, "launch": want, "note": "уже так"}
    if want:
        target["launch"] = want
    else:
        target.pop("launch", None)
    ok, err = state.write_projects(cfg)
    if not ok:
        return {"error": "конфиг не записан: %s" % err}
    return {"ok": True, "launch": want,
            "title": mode_title(want) if want else mode_title(default_mode())}


def modes_view(slug: str = "") -> dict[str, Any]:
    """Вид режимов для окна: список, умолчание, режим области."""
    own = area_mode(slug) if slug else ""
    return {
        "modes": [{"value": value, "title": MODE_TITLES[value]} for value in MODES],
        "default": default_mode(),
        "default_title": mode_title(default_mode()),
        "area": own,
        "area_title": mode_title(own) if own else mode_title(default_mode()),
        "effective": effective_mode(slug) if slug else default_mode(),
    }


# ────────────────────────────────────────────────────────── запуск режимов

def _run(cmd: list[str], timeout: int = 240) -> dict[str, Any]:
    """Запустить команду (без окна консоли — окна мигали бы, урок 23.11)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL,
                              creationflags=flags)
        return {"ok": proc.returncode == 0, "out": (proc.stdout or "").strip(),
                "err": (proc.stderr or "").strip()}
    except subprocess.TimeoutExpired:
        return {"ok": False, "out": "", "err": "не ответил за %d с" % timeout}
    except OSError as exc:
        return {"ok": False, "out": "", "err": str(exc)}


def area_dir(core: Any, slug: str) -> Path:
    for area in (core.areas() or []):
        if str(area.get("slug") or "") == str(slug or ""):
            return Path(area.get("dir"))
    return Path(getattr(core, "AREAS_ROOT", "")) / ("p-" + str(slug or ""))


def area_folder(core: Any, slug: str) -> str:
    for area in (core.areas() or []):
        if str(area.get("slug") or "") == str(slug or ""):
            return str(area.get("folder") or "")
    return ""


def desktop_running(core: Any, mods: dict[str, Any], slug: str) -> bool:
    """Жив ли десктоп области (по процессам — как это делает лечащий)."""
    autheal = mods.get("autheal")
    if autheal is None:
        return False
    try:
        return bool(autheal.area_process_ids(slug))
    except Exception:  # noqa: BLE001 — не смогли проверить ⇒ считаем, что нет
        return False


def start_desktop(core: Any, mods: dict[str, Any], slug: str) -> dict[str, Any]:
    """Поднять **свой десктоп** агента (как у внешних областей)."""
    script = Path(core.BIN) / "mcode-project-start.ps1"
    if not script.is_file():
        return {"ok": False, "error": "нет скрипта запуска: %s" % script}
    res = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-WindowStyle", "Hidden", "-File", str(script), "-Project", slug])
    started = desktop_running(core, mods, slug)
    return {"ok": bool(res["ok"] and started), "started": started,
            "out": res["out"], "err": res["err"]}


def stop_desktop(core: Any, mods: dict[str, Any], slug: str) -> dict[str, Any]:
    """Остановить десктоп агента (иначе он живёт в фоне и ест память)."""
    script = Path(core.BIN) / "mcode-project-stop.ps1"
    if not script.is_file():
        return {"ok": False, "error": "нет скрипта остановки: %s" % script}
    res = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-WindowStyle", "Hidden", "-File", str(script), "-Project", slug])
    stopped = True
    killed = 0
    autheal = mods.get("autheal")
    if autheal is not None:
        try:
            stopped = bool(autheal.wait_area_stopped(slug, 30))
            if not stopped:
                killed = int(autheal.kill_area_processes(slug) or 0)
                stopped = bool(autheal.wait_area_stopped(slug, 20))
        except Exception:  # noqa: BLE001 — не смогли дождаться ⇒ считаем, что нет
            stopped = False
    return {"ok": stopped, "killed": killed, "out": res["out"], "err": res["err"]}


def start_tab(core: Any, mods: dict[str, Any], slug: str,
              title: str = "", repo: str = "", area: str = "") -> dict[str, Any]:
    """Запустить агента **вкладкой внутри «МиниГена»** (без десктопа).

    ⚠️ Один агент — одна сессия: повторный запуск открывает **ту же**
    переписку, а не заводит вторую.
    """
    entry = agent_chats.add(slug, title=title, area=str(area or slug), repo=repo,
                            mode=MODE_TAB)
    return {"ok": True, "key": entry.get("key"), "slug": slug,
            "title": entry.get("title") or slug, "mode": MODE_TAB,
            "why": "агент внутри «МиниГена»: своя вкладка с чатом, десктоп "
                   "Минимакса не нужен"}


def stop_tab(core: Any, mods: dict[str, Any], slug: str) -> dict[str, Any]:
    """Остановить вкладку агента (переписка и ожидание остаются на диске)."""
    key = agent_chats.key_of(slug)
    removed = agent_chats.remove(key)
    return {"ok": True, "removed": bool(removed), "key": key}


def start_headless(core: Any, mods: dict[str, Any], slug: str,
                   text: str = "", area: str = "") -> dict[str, Any]:
    """Запустить агента **без окна**: `mcode exec` из командной строки.

    ⚠️ Известные грабли (их закрываем заранее, иначе агент молча не стартует):
    «Sign in to MiniMax» вместо сессии — значит у области нет входа; прокси
    из окружения — `mcode exec` наследует переменные окружения, поэтому перед
    запуском они перечитываются из реестра (`core.refresh_env`); **текст
    запроса — через stdin** (`--input -`), а не позиционным аргументом:
    `mcode.cmd` — .cmd-шим, и cmd.exe режет позиционный аргумент по первому
    переводу строки (живой случай 30.11 — доехал только заголовок).
    """
    data_dir = area_dir(core, slug)
    folder = area_folder(core, slug)
    if not folder:
        return {"ok": False, "error": "у области нет рабочей папки"}
    try:
        core.refresh_env()
    except Exception:  # noqa: BLE001 — окружение и так годится
        pass
    prompt = str(text or "").strip() or "Работай. Опиши, что ты делаешь и с чего начать."
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    logfile = RUNS_DIR / ("%s.log" % str(slug or "agent"))
    try:
        handle = open(logfile, "a", encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": "не открыть журнал: %s" % exc}
    try:
        proc = core.mcode_run(["exec", "--cwd", folder], data_dir,
                              background=True, logfile=handle,
                              stdin_text=prompt)
    except Exception as exc:  # noqa: BLE001 — рантайм не поднялся
        handle.close()
        return {"ok": False, "error": "не запустился: %s" % exc}
    time.sleep(min(START_TIMEOUT_S, 2.0))
    alive = proc.poll() is None
    tail = ""
    try:
        handle.flush()
        tail = logfile.read_text(encoding="utf-8", errors="replace")[-400:]
    except OSError:
        pass
    handle.close()
    if not alive:
        return {"ok": False, "pid": proc.pid, "error": "процесс умер сразу",
                "out": tail, "log": str(logfile)}
    entry = agent_chats.add(slug, title="", area=str(area or slug),
                            mode=MODE_HEADLESS)
    agent_chats.set_runtime(slug, pid=proc.pid)
    return {"ok": True, "pid": proc.pid, "key": entry.get("key"), "mode": MODE_HEADLESS,
            "log": str(logfile), "out": tail}


def stop_headless(core: Any, mods: dict[str, Any], slug: str) -> dict[str, Any]:
    """Остановить агента без окна (процесс)."""
    entry = agent_chats.get(agent_chats.key_of(slug)) or {}
    pid = int(entry.get("pid") or 0)
    killed = False
    if pid:
        try:
            os.kill(pid, 15)
            killed = True
        except (OSError, ProcessLookupError):
            killed = False
    agent_chats.remove(agent_chats.key_of(slug))
    return {"ok": True, "killed": killed, "pid": pid}


# ────────────────────────────────────────────────────── смена режима целиком

def apply_mode(core: Any, mods: dict[str, Any], slug: str, mode: str,
               text: str = "", title: str = "", repo: str = "",
               area: str = "") -> dict[str, Any]:
    """Сменить режим запуска агента — **всегда одним порядком**.

    Порядок (промт КАРМАНА #283): **остановить старое → поднять новое →
    сохранить переписку и ожидание**. Поэтому:

    - прежний **десктоп** останавливается (иначе он живёт в фоне и ест
      память — «не плодить лишние процессы»);
    - прежняя **вкладка/процесс без окна** снимаются с реестра;
    - переписка (`chat-history-agent-<слаг>.json`) и ожидающее подтверждение
      (`chat-pending-agent-<слаг>.json`) **не трогаются** — агент, открытый
      заново, продолжает с того же места.
    """
    slug = str(slug or "").strip()
    want = normalize_mode(mode)
    if not slug:
        return {"error": "не указана область"}
    steps: list[dict[str, Any]] = []
    previous = effective_mode(slug)

    # 1) останавливаем прежнее
    if previous == MODE_DESKTOP:
        stopped = stop_desktop(core, mods, slug)
        steps.append({"what": "десктоп остановлен", **stopped})
    else:
        agent_chats.remove(agent_chats.key_of(slug))
        steps.append({"what": "прежний режим снят", "mode": previous})

    # 2) поднимаем новое
    if want == MODE_DESKTOP:
        started = start_desktop(core, mods, slug)
        steps.append({"what": "десктоп поднят", **started})
    elif want == MODE_TAB:
        started = start_tab(core, mods, slug, title=title, repo=repo, area=area)
        steps.append({"what": "вкладка открыта", **started})
    else:
        started = start_headless(core, mods, slug, text=text, area=area)
        steps.append({"what": "процесс без окна запущен", **started})

    ok = bool(started.get("ok"))
    try:
        core.log("Панель «МиниГен»: агент %s — режим запуска: %s → %s%s"
                 % (slug, mode_title(previous), mode_title(want),
                    "" if ok else " (не поднялся)"))
    except Exception:  # noqa: BLE001 — журнал не главное
        pass
    return {"ok": ok, "slug": slug, "mode": want, "title": mode_title(want),
            "previous": previous, "previous_title": mode_title(previous),
            "steps": steps, "detail": started}
