# -*- coding: utf-8 -*-
"""Мост «МиниГена» — ядро основной версии (после рефакторинга 08.12.2026).

⚠️ **Что это за файл.** Мост — единственный канал между окном и боевым кодом.
Раньше здесь был реестр из **135 команд** и 136 обработчиков, а рядом лежало
**43** модуля на 30 063 строки. Заказ владельца (08.12.2026): «выжать из него
все соки и оставить только самый необходимый функционал».

**Оставлено ровно пять дел** (критерии ядра):

| критерий | где в мосте |
|---|---|
| запуск/останов демонов | `daemons.start` / `daemons.stop` / `daemons.restart` / `daemons.status` |
| переключение режима обслуживания (полная ↔ лайт) | `owner.status` / `owner.switch` |
| индикация состояния входа/аккаунта/очков | `state.snapshot` / `areas.list` / `areas.points` |
| журнал обслуживания и разбор ошибок | `journal.read` / `journal.report` / `errors.list` |
| приём решений владельца по аккаунтам | `areas.relogin` / `questions.list` / `questions.answer` |

Плюс служебное: `program.version`, `settings.get`, `settings.set`,
`app.open_folder`.

**Что убрано и почему** — в отчёте рефакторинга (`docs/REFRACTORING.md`).

Протокол — JSON-lines: одна строка JSON на запрос и на ответ. Мост живёт всё
время жизни окна: окно — оболочка, ядро — Python.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import minigen_accounts as accounts   # noqa: E402 — аккаунты: факты, очки, смена входа
import minigen_daemons as daemons      # noqa: E402 — демоны: список, старт/стоп, надзор
import minigen_errors as errors_mod    # noqa: E402 — свои критические ошибки (#185)
import minigen_lock                    # noqa: E402 — ровно один надзиратель демонов
import minigen_owner as owner_mod      # noqa: E402 — переключатель «лайт / полная»
import minigen_proxy as proxy_mod      # noqa: E402 — сверка прокси с реестром машины
import minigen_questions as questions  # noqa: E402 — вопросы владельца и ответ кнопкой
import minigen_refusal as refusal_mod  # noqa: E402 — отказ по существу ≠ сбой (#1187, #1403)
import minigen_state as state          # noqa: E402 — единый сбор состояния


def _run(cmd: list[str], timeout: int = 180) -> dict[str, Any]:
    """Запустить внешнюю команду и вернуть её вывод.

    ⚠️ Набор ключей ВСЕГДА одинаковый: `ok`, `code`, `out`, `err`. Раньше при
    таймауте возвращались `ok`/`error` без `err` — и вызывающий код падал с
    `KeyError: 'err'`.
    """
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                              timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": -1, "out": "",
                "err": "команда не ответила за %d с" % timeout}
    except OSError as exc:
        return {"ok": False, "code": -1, "out": "", "err": str(exc)}
    return {
        "ok": proc.returncode == 0,
        "code": proc.returncode,
        "out": (proc.stdout or "").strip()[-4000:],
        "err": (proc.stderr or "").strip()[-2000:],
    }


def reply(req_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    """Ответ моста по протоколу JSON-lines.

    ⚠️ Команда, которая **упала**, — это ошибка протокола (`ok: false`),
    а не «успешный» ответ с пустым содержимым. Иначе окно получало вместо
    снимка пустоту и молча показывало «0 областей», «демоны 0/0» — а что
    сломалось, не говорило (живой случай 24.11).
    """
    if isinstance(data, dict) and data.pop("__failed__", False):
        return {"id": req_id, "ok": False,
                "error": str(data.get("error") or "команда не сработала")}
    return {"id": req_id, "ok": True, "data": data}


def enforce_autoheal() -> None:
    """Привести области к автомату аккаунтов (промт КАРМАНА #182).

    ⚠️ Ручного режима в «МиниГене» больше нет ⇒ не должна остаться область,
    у которой в сохранённом состоянии автомат выключен.

    Делается **один раз при старте программы** — это и есть «при обновлении»:
    программа перезапускается ⇒ области приводятся к автомату.
    """
    try:
        fixed = state.enforce_autoheal()
    except Exception as exc:  # noqa: BLE001 — приведение не роняет программу
        try:
            state.load_daemons()["core"].log(
                "Панель «МиниГен»: не удалось привести области к автомату: %s" % exc)
        except Exception:  # noqa: BLE001
            pass
        return
    if not fixed:
        return
    try:
        state.load_daemons()["core"].log(
            "Панель «МиниГен»: автомат аккаунтов включён у областей: %s "
            "(ручного режима больше нет)" % ", ".join(fixed))
    except Exception:  # noqa: BLE001
        pass


class Bridge:
    """Ядро основной версии «МиниГена»: команды и состояние.

    ⚠️ **Никакой встроенной нейросети.** Раньше мост держал агента, 80
    инструментов и очередь заданий круга. Это работа с нитками и промтами,
    а не с обслуживанием программы ⇒ убрано. Мост остаётся исполнителем
    команд и сборщиком состояния.
    """

    def __init__(self) -> None:
        self.mods = state.load_daemons()
        self.core = self.mods["core"]
        self._daemon_stop = threading.Event()
        self._daemon_thread: threading.Thread | None = None
        self.handlers = self._build_handlers()
        enforce_autoheal()
        self.heal_areas()
        self.start_daemon_supervision()

    # ────────────────────────────────────────────────────────── реестр команд
    def _build_handlers(self) -> dict[str, Any]:
        return {
            # ── состояние ────────────────────────────────────────────────
            "state.snapshot": self.cmd_snapshot,
            "program.version": self.cmd_program_version,
            # ── демоны (критерий «запуск/останов демонов») ───────────────
            "daemons.status": self.cmd_daemons_status,
            "daemons.start": self.cmd_daemons_start,
            "daemons.stop": self.cmd_daemons_stop,
            "daemons.restart": self.cmd_daemons_restart,
            # ── области и аккаунты (критерий «вход/аккаунт/очки») ───────
            "areas.list": self.cmd_areas_list,
            "areas.points": self.cmd_areas_points,
            # ── решения владельца по аккаунтам ──────────────────────────
            "areas.relogin": self.cmd_areas_relogin,
            "questions.list": self.cmd_questions_list,
            "questions.answer": self.cmd_questions_answer,
            # ── режим обслуживания: полная ↔ лайт ───────────────────────
            "owner.status": self.cmd_owner_status,
            "owner.switch": self.cmd_owner_switch,
            # ── журнал обслуживания и разбор ошибок ─────────────────────
            "journal.read": self.cmd_journal_read,
            "journal.report": self.cmd_journal_report,
            "errors.list": self.cmd_errors_list,
            # ── служебное ────────────────────────────────────────────────
            "settings.get": self.cmd_settings_get,
            "settings.set": self.cmd_settings_set,
            "app.open_folder": self.cmd_open_folder,
        }

    def dispatch(self, cmd: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        handler = self.handlers.get(cmd)
        if handler is None:
            # Неизвестная команда — это **отказ**, а не сбой программы:
            # правкой кода тут нечего чинить.
            return {"error": "неизвестная команда: %s" % cmd, "__failed__": True}
        try:
            result = handler(args or {})
        except refusal_mod.Refusal as exc:
            # ⚠️ Отказ по существу («нет такой области/демона/папки») — это
            # **не** падение программы: правкой кода здесь нечего чинить.
            # Живой случай 06.12 (промт КАРМАНА #1442): «сессии нет» уходило
            # в задачи как «ошибка программы «МиниГен»: починить код».
            #
            # ⚠️ Правило промта #185 остаётся в силе: **настоящий** сбой
            # моста — вид `crash` (см. ниже), отказ — вид `tool`.
            result = {"error": str(exc), "__failed__": True}
            self._report_refusal(cmd, result)
        except Exception as exc:  # noqa: BLE001
            # ⚠️ Честный отчёт о сбое: команда УПАЛА. Протокол обязан сказать
            # об этом (`ok: false`), а не отдать «успешный» пустой ответ —
            # иначе окно показывает нули и молчит о поломке.
            #
            # ⚠️ Промт КАРМАНА #185: **исключение моста** — сбой самой
            # программы (`__crash__` ⇒ вид `crash`), а не «ошибка инструмента»
            # (когда команда отработала и честно вернула отказ).
            result = {"error": "%s: %s" % (type(exc).__name__, exc),
                      "__failed__": True, "__crash__": True}
            self._report_crash(cmd, result)
        return result

    def _report_refusal(self, cmd: str, result: dict[str, Any]) -> None:
        """Отказ — в журнал **видом `tool`**, не `crash`.

        ⚠️ Вид `crash` — это «починить код программы». Отказ сюда попадать не
        должен: его чинит не код, а владелец (правильный вопрос/область).
        """
        try:
            self.core.report("error", "tool", "%s: %s"
                             % (cmd, str((result or {}).get("error") or "")))
        except Exception:  # noqa: BLE001 — отчёт — дополнительный канал
            pass

    def _report_crash(self, cmd: str, result: dict[str, Any]) -> None:
        """Сбой самой программы — видом `crash` (промт #185)."""
        try:
            errors_mod.report_crash(self.core, "%s: %s"
                                    % (cmd, str((result or {}).get("error") or "")))
        except Exception:  # noqa: BLE001 — отчёт — дополнительный канал
            pass

    # ──────────────────────────────────────────────────────────────── запуск
    def heal_areas(self) -> None:
        """Починить список областей, если он потерян (живой случай 28.11).

        ⚠️ Конфиг областей — **локальная вещь машины**: его нет в git, и
        единственная страховка — копия рядом. На живой машине конфиг пропал
        (файл удалили), и программа полдня показывала «0 областей».

        Обычный путь (список на месте) — ничего не пишет.
        """
        try:
            res = state.areas_selfheal()
        except Exception as exc:  # noqa: BLE001 — починка не роняет программу
            try:
                self.core.log("Панель «МиниГен»: не удалось починить список областей: %s"
                              % exc)
            except Exception:  # noqa: BLE001
                pass
            return
        if not res.get("healed"):
            return
        try:
            self.core.log(
                "Панель «МиниГен»: список областей восстановлен — всего %d, "
                "добавлено: %s" % (int(res.get("areas") or 0),
                                   ", ".join(res.get("added") or []) or "нет"))
        except Exception:  # noqa: BLE001
            pass

    def start_daemon_supervision(self) -> None:
        """Надзиратель демонов — в фоне, ровно один.

        ⚠️ Один надзиратель на машину: его держит **системная блокировка**
        (`supervisor.lock`). Иначе открытое окно и фоновый экземпляр стали бы
        двумя надзирателями и поднимали демонов вдвое.
        """
        if not state.read_settings().get("manageDaemons", True):
            return
        if self._daemon_thread is not None:
            return
        self._daemon_thread = threading.Thread(
            target=daemons.supervise_loop,
            args=(self._daemon_stop, minigen_lock.get_lock()), daemon=True)
        self._daemon_thread.start()

    # ─────────────────────────────────────────────────────────── состояние
    def cmd_snapshot(self, args: dict[str, Any]) -> dict[str, Any]:
        """Снимок состояния: области и их вход, демоны, версия, ошибки."""
        snap = state.snapshot(self.mods)
        snap["version"] = state.program_version()
        snap["errors"] = self._error_view()
        snap["owner"] = self._owner_status()
        return state.jsonable(snap)

    def cmd_program_version(self, args: dict[str, Any]) -> dict[str, Any]:
        """Какая версия программы запущена."""
        return state.jsonable(state.program_version())

    # ────────────────────────────────────────────────────────────── демоны
    def cmd_daemons_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Кто из демонов жив и кто надзирает."""
        return state.jsonable(daemons.status())

    def _daemon_spec(self, name: str) -> dict[str, Any]:
        """Найти демона по имени — **с подсказкой, куда идти** (промт #1403).

        ⚠️ «Нет такого демона» — это отказ, а не сбой программы: правкой
        кода тут нечего чинить ⇒ поднимаем `Refusal`, и мост отдаст
        `__failed__` **без** `__crash__`.
        """
        spec = daemons.by_name(name)
        if spec:
            return spec
        names = [str(s.get("name") or "") for s in (daemons.DAEMONS or [])
                 if s.get("name")]
        raise refusal_mod.not_found(
            "такого демона", name, options=names,
            hint="список демонов — командой «daemons.status»")

    def cmd_daemons_start(self, args: dict[str, Any]) -> dict[str, Any]:
        """Поднять демона (или всех)."""
        name = str(args.get("name") or "")
        if name:
            spec = self._daemon_spec(name)
            return state.jsonable(daemons.start(spec))
        return state.jsonable(daemons.start_all())

    def cmd_daemons_stop(self, args: dict[str, Any]) -> dict[str, Any]:
        """Остановить демона (или всех)."""
        name = str(args.get("name") or "")
        if name:
            spec = self._daemon_spec(name)
            return state.jsonable(daemons.stop(spec))
        return state.jsonable(daemons.stop_all())

    def cmd_daemons_restart(self, args: dict[str, Any]) -> dict[str, Any]:
        """Перезапустить демона (или всех)."""
        name = str(args.get("name") or "")
        if name:
            spec = self._daemon_spec(name)
            return state.jsonable(daemons.restart(spec))
        return state.jsonable(daemons.restart_all())

    # ────────────────────────────────────────────────── области и аккаунты
    def cmd_areas_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Области: их вход, состояние и живой ли десктоп."""
        areas = state.areas_state(self.mods)
        for item in areas:
            try:
                item["facts"] = accounts.account_facts(self.mods, item["dir"])
            except Exception:  # noqa: BLE001 — факты не главное
                item["facts"] = {}
        return {"areas": state.jsonable(areas)}

    def cmd_areas_points(self, args: dict[str, Any]) -> dict[str, Any]:
        """Очки и живое состояние входа — по вендору (медленно, поэтому в фоне).

        ⚠️ Очки — это **сеть**: запрос к панели вендора занимает секунды, а
        окно спрашивает состояние по таймеру. Поэтому очки кэшируются на
        `POINTS_TTL_SEC` и обновляются по кнопке владельца.
        """
        slugs = args.get("slugs")
        if not slugs:
            slugs = [a["slug"] for a in self.core.areas()]
        slugs = [str(s) for s in slugs]
        force = bool(args.get("force"))
        values: dict[str, Any] = {}
        pending: list[str] = []
        for slug in slugs:
            data = accounts.points_of(self.mods, slug, force=force)
            if data:
                values[slug] = data
            else:
                pending.append(slug)
        return {"points": values, "pending": pending,
                "at": int(time.time() * 1000),
                "cache": accounts.points_cache_state()}

    def cmd_areas_relogin(self, args: dict[str, Any]) -> dict[str, Any]:
        """Сменить аккаунт области — по решению владельца.

        ⚠️ Это **решение владельца**, а не автоматика: автоматической ротацией
        занимается лайт-версия. Здесь владелец говорит «дай этой области другой
        вход» — и мост зовёт единственную реализацию входа
        (`minimax-switch.py pull --apply`).
        """
        key = str(args.get("slug") or args.get("area") or "")
        if not key:
            return {"error": "не указана область"}
        res = accounts.switch_account(self.mods, key)
        return state.jsonable(res)

    # ────────────────────────────────────────── вопросы владельца (решения)
    def cmd_questions_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Открытые и решённые вопросы владельца."""
        return state.jsonable(questions.questions_list())

    def cmd_questions_answer(self, args: dict[str, Any]) -> dict[str, Any]:
        """Ответить владельцу кнопкой (ответ — ровно один из вариантов)."""
        question_id = str(args.get("id") or "")
        answer = str(args.get("answer") or "")
        res = questions.questions_answer(question_id, answer)
        if res.get("ok"):
            try:
                self.core.log("Панель «МиниГен»: ответ владельца на вопрос %s — %s"
                              % (question_id, answer))
            except Exception:  # noqa: BLE001
                pass
        return state.jsonable(res)

    # ────────────────────────────────── режим обслуживания: полная ↔ лайт
    def _owner_status(self) -> dict[str, Any]:
        try:
            return state.jsonable(owner_mod.status())
        except Exception as exc:  # noqa: BLE001 — маркер не главное
            return {"owner": "full", "service": "полная версия", "error": str(exc)}

    def cmd_owner_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Кто ведёт обслуживание главного десктопа сейчас."""
        return self._owner_status()

    def cmd_owner_switch(self, args: dict[str, Any]) -> dict[str, Any]:
        """Переключить обслуживание главного десктопа: лайт-версия ↔ полная.

        ⚠️ Заказ владельца 07.12.2026: обслуживание главного десктопа
        переведено на лайт-версию, и переключать это вручную (правкой файла) —
        неправильно. Кнопка в панели делает ровно то же, что окно лайт-версии:
        ставит маркер `minigen-account-owner.json` и поднимает/опускает службу
        лайт-версии.
        """
        target = str(args.get("owner") or "").strip().lower()
        if target not in ("lite", "full"):
            return {"ok": False, "error": "надо lite или full, а не «%s»" % target}
        try:
            res = owner_mod.switch(target)
        except Exception as exc:  # noqa: BLE001 — мост не должен падать
            return {"ok": False, "error": str(exc)}
        try:
            self.core.log("Панель «МиниГен»: обслуживание главного десктопа — %s (%s)"
                          % ("лайт-версия" if target == "lite" else "полная версия",
                             res.get("why") or "маркер обновлён"))
        except Exception:  # noqa: BLE001
            pass
        return state.jsonable(res)

    # ──────────────────────────────────── журнал обслуживания и разбор ошибок
    def cmd_journal_read(self, args: dict[str, Any]) -> dict[str, Any]:
        """Хвост журнала обслуживания."""
        limit = int(args.get("limit") or state.read_settings().get("journalTail") or 200)
        contains = str(args.get("contains") or "")
        tag = str(args.get("tag") or "")
        since = str(args.get("since") or "")
        lines = state.read_journal(self.mods, limit=limit, contains=contains,
                                   tag=tag, since=since)
        return {"lines": state.jsonable(lines),
                "path": str(state.journal_path(self.mods))}

    def cmd_journal_report(self, args: dict[str, Any]) -> dict[str, Any]:
        """Разбор журнала: что за события и по каким причинам."""
        days = int(args.get("days") or 1)
        limit = int(args.get("limit") or 200)
        return state.jsonable(state.journal_report(self.mods, days=days, limit=limit))

    def _error_view(self) -> list[dict[str, Any]]:
        """Свои критические ошибки программы — из «ящика отчётов» ядра."""
        try:
            return state.jsonable(errors_mod.view(self.core))
        except Exception:  # noqa: BLE001 — разбор ошибок не должен ронять снимок
            return []

    def cmd_errors_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Свои критические ошибки программы — что чинить."""
        return {"errors": self._error_view()}

    # ─────────────────────────────────────────────────────────── служебное
    def cmd_settings_get(self, args: dict[str, Any]) -> dict[str, Any]:
        """Настройки программы."""
        return state.jsonable(state.read_settings())

    def cmd_settings_set(self, args: dict[str, Any]) -> dict[str, Any]:
        """Записать настройки (только известные ключи)."""
        patch = args.get("settings")
        if not isinstance(patch, dict):
            patch = {k: v for k, v in (args or {}).items()
                     if k not in ("cmd", "args")}
        return state.jsonable(state.write_settings(patch))

    def cmd_open_folder(self, args: dict[str, Any]) -> dict[str, Any]:
        """Открыть папку в проводнике."""
        path = str(args.get("path") or "")
        if not path or not Path(path).exists():
            # «Нет такой папки» — отказ (правкой кода не чинится), а не сбой.
            raise refusal_mod.not_found(
                "такой папки", path or "(пусто)",
                hint="список папок — командой «areas.list»")
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except AttributeError:
            # ⚠️ CREATE_NO_WINDOW обязателен на каждом запуске (живой случай
            # 08.12: окна мигали от дочерних консольных процессов).
            subprocess.Popen(["explorer", path],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            return {"error": str(exc)}
        return {"ok": True, "path": path}


def apply_registry_proxy() -> dict[str, Any]:
    """Сверка прокси с реестром машины при старте окна и фонового режима.

    ⚠️ Промт КАРМАНА #499: окно и фоновый режим **наследуют** переменные
    окружения того, кто их запустил, а в сессии владельца там может лежать
    мёртвый прокси (Happ выключен) ⇒ нитка внутри окна падала с `WinError
    10061`, и смену вытаскивали перезапуском окна с прокси, заданным руками.

    Правило: переменные приводятся к реестру прокси машины
    (`%LOCALAPPDATA%\\mcode-web\\proxy-env.json`), а мёртвый прокси **обнуляется**
    — тогда программа идёт напрямую (вендор доступен без прокси).

    Мост — общий предок окна и фонового режима (окно поднимает мост как
    дочерний процесс) ⇒ правило применяется **один раз и в одном месте**.
    """
    try:
        report = proxy_mod.reconcile()
    except Exception as exc:  # noqa: BLE001 — прокси не должен ронять программу
        return {"ok": False, "error": str(exc)}
    try:
        state.load_daemons()["core"].log("Панель «МиниГен»: прокси — %s"
                                          % report.get("why"))
    except Exception:  # noqa: BLE001 — журнал не главное
        pass
    return report


def main() -> int:
    """Слушать stdin, отвечать в stdout.

    Режим `--daemon`: окна нет и запросов нет — программа только держит
    демонов (фоновый режим). Запускать через `pythonw.exe`, чтобы не было
    окна консоли.

    ⚠️ ⚠️ **Автозапуск основной версии выключен** (заказ владельца
    08.12.2026): ярлык «МиниГен (демоны).lnk» в папке автозагрузки переименован
    в `.lnk.disabled`. Режим `--daemon` остаётся рабочим — его поднимают
    вручную, когда основная версия доработана.
    """
    # ⚠️ Прокси — из реестра машины, а не из окружения того, кто запустил
    # окно (промт КАРМАНА #499).
    apply_registry_proxy()
    if "--daemon" in sys.argv:
        return daemon_mode()
    bridge = Bridge()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip().lstrip("﻿")
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            out.write(json.dumps({"ok": False, "error": "запрос не JSON"},
                                 ensure_ascii=False) + "\n")
            out.flush()
            continue
        req_id = req.get("id")
        cmd = str(req.get("cmd") or "")
        args = req.get("args") or {}
        data = bridge.dispatch(cmd, args)
        out.write(json.dumps(reply(req_id, data),
                             ensure_ascii=False, default=str) + "\n")
        out.flush()
    return 0


def daemon_mode() -> int:
    """Демон-режим: поднять API и следить за демонами, пока не остановят.

    ⚠️ Две роли — **разные** (живой случай 24.11, 08:00):

    - **надзиратель демонов** — ровно один, его держит блокировка
      `supervisor.lock` (кто первый взял — тот и следит);
    - **API** (`:8097`) — порт эксклюзивный, его держит один процесс.

    Раньше они были связаны: фоновый экземпляр, **не сумев взять блокировку**
    (её держало открытое окно владельца), выходил — и вместе с ним умирал
    API. Теперь блокировка не нужна, чтобы поднять API: не получил надзор —
    значит, надзирает тот, кто её взял; а мы всё равно держим API.
    """
    # 1) API уже кто-то слушает? тогда нам делать нечего.
    try:
        import minigen_api
        if minigen_api.another_instance_running():
            print("МиниГен: фоновый режим уже работает — выхожу")
            return 0
    except Exception:  # noqa: BLE001
        pass          # никто не отвечает — значит, мы первые

    # 2) Надзиратель — по блокировке. Её может держать окно владельца: тогда
    #    надзирает оно, а мы поднимаем API (это отдельная роль).
    lock = minigen_lock.get_lock()
    have_lock = lock.acquire()
    if not have_lock:
        print("МиниГен: надзиратель демонов уже есть — API поднимаю, надзор не веду")

    # 3) API: порт эксклюзивный. Не поднялся ⇒ порт занят ⇒ выходим.
    try:
        import minigen_api
        minigen_api.serve()
    except Exception as exc:  # noqa: BLE001
        if have_lock:
            lock.release()
        print("МиниГен: локальный API не поднялся (%s) — выхожу" % exc)
        return 0

    bridge = Bridge()
    try:
        bridge.core.log("ДЕМОНЫ: программа «МиниГен» в фоновом режиме — "
                        "демоны подняты и следятся (API на %s)"
                        % minigen_api.base_url())
    except Exception:  # noqa: BLE001
        pass
    while True:
        time.sleep(3600)


if __name__ == "__main__":
    sys.exit(main())
