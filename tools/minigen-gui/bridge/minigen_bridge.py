"""Мост «МиниГена»: JSON-lines канал между окном программы и боевым ядром.

Протокол — одна строка JSON на сообщение, в обе стороны:

    → {"id": "7", "cmd": "areas.list", "args": {}}
    ← {"id": "7", "ok": true, "data": {...}}
    ← {"id": "7", "ok": false, "error": "неизвестная команда: xxx"}

Почему мост на Python, а не на TypeScript: **логика сторожей не переписывается**
(заказ владельца, границы решения от 23.11). Демоны живут на Python, держат
базу рантайма SQLite и знают про грабли `G678`–`G681`. Окно спрашивает ядро —
и получает правду, а не свою копию.

Правила моста:

- **одна реализация**: чтение состояния — импорт боевых модулей, действия —
  вызов их же функций (`send_to_session`, `rotate_session`, `restart_area`),
  а не переписывание логики;
- **ничего не чинит «на всякий случай»**: команда делает ровно то, о чём
  её попросили, и возвращает факт;
- **безопасные действия — сразу, опасные — с подтверждением** (это уже
  сделано на стороне агента: `minigen_tools.py`);
- **секреты не ходят по каналу**: ключ провайдера читается на машине, в
  репозиторий не попадает.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import minigen_state as state          # noqa: E402
import minigen_tools as tools          # noqa: E402
import minigen_db                      # noqa: E402 — локальная база «МиниГена»
import minigen_code as code            # noqa: E402
import minigen_clone as clone_mod      # noqa: E402
import minigen_genes as genes_mod      # noqa: E402
import minigen_copy as copy_mod        # noqa: E402
import minigen_token as token_mod      # noqa: E402
import minigen_chat_store as chat_store  # noqa: E402
import minigen_pending as pending_store  # noqa: E402 — ожидающее подтверждение на диске
import minigen_files as files_mod      # noqa: E402
import minigen_map as map_mod          # noqa: E402
import minigen_update as update_mod    # noqa: E402
import minigen_daemons as daemons      # noqa: E402
import minigen_delete as delete_mod    # noqa: E402 — удаление агента целиком (#208)
import minigen_lock as minigen_lock    # noqa: E402
import minigen_lineage as lineage      # noqa: E402
import minigen_provider as provider_mod  # noqa: E402
import minigen_agents as agents_mod    # noqa: E402
import minigen_agent_chats as agent_chats  # noqa: E402 — агенты, запущенные внутри «МиниГена»
import minigen_agent_tasks as agent_tasks  # noqa: E402 — внешний вход: очередь заданий (#471)
import minigen_launch as launch_mod       # noqa: E402 — режим запуска агента (#283)
import minigen_ingest as ingest        # noqa: E402
import minigen_karman as karman_mod    # noqa: E402
import minigen_baskets as baskets_mod  # noqa: E402 — корзины разделов: что пришло (02.12)
import minigen_prompts as prompts_mod  # noqa: E402
import minigen_council as council_mod  # noqa: E402
import minigen_install as install_mod  # noqa: E402
import minigen_owner as owner_mod    # noqa: E402 — переключатель «лайт / полная»
import minigen_repos as repos_mod      # noqa: E402
import minigen_errors as errors_mod     # noqa: E402 — свои критические ошибки (#185)
import minigen_fleet as fleet_mod       # noqa: E402 — флот: живые агенты и круг (30.11)
import minigen_fleet_prompts as fleet_prompts_mod  # noqa: E402 — живые промты разделов (D-268)
import minigen_review as review_mod     # noqa: E402 — очередь готовых PR круга (30.11)
import minigen_questions as questions_mod  # noqa: E402 — вопросы владельца (30.11)
import minigen_machine as machine_mod   # noqa: E402 — нагрузка машины и стек Сарафана (30.11)
import minigen_desktop as desktop_mod   # noqa: E402 — живой десктоп владельца (#511)
import minigen_day as day_mod            # noqa: E402 — «Сутки»: кто работал и обслуживался (#432)
import minigen_tick as tick_mod          # noqa: E402 — ТИК-ТАК: планировщик работы агентов (D-274)
import minigen_proxy as proxy_mod        # noqa: E402 — прокси из реестра машины (#499)
from minigen_agent import Agent, ModelUnavailable  # noqa: E402
import minigen_agent as agent_mod  # noqa: E402 — системный промпт по умолчанию

POINTS_TTL_MS = 60_000
#: Сколько символов содержимого приложенного файла показывается **совету**
#: специалистов: хватает, чтобы обсудить задачу, и не раздувает каждый вызов.
COUNCIL_FILE_CHARS = 20_000
#: Как часто программа проверяет хранилище промтов (секунды).
#: Раздача без живого оператора — неспешная: минут хватает, а лишних
#: запросов к внешнему ресурсу не делается.
PROMPT_DISPATCH_EVERY = 60

#: Как часто повторять в журнале одну и ту же причину отказа раздачи
#: (секунды). Цикл автораздачи ходит раз в минуту — без этого журнал забивался
#: бы одной и той же строкой. Первое появление причины пишется сразу.
PROMPT_NOTE_EVERY = 6 * 3600

#: Как часто программа смотрит очередь заданий от круга флота (секунды).
#: Промт КАРМАНА #471: круг поднимает нитку вкладкой через файл-очередь.
#: Раз в пять секунд — нитка встаёт в окно быстро, а файл читается мелочь.
AGENT_TASK_POLL_S = 5.0

#: Как часто программа проверяет «ящик отчётов» на новые **сбои программы**
#: и относит их в корзину промтов КАРМАНА (заказ владельца 02.12.2026).
#: Раз в минуту: сбой — это не секундное дело, а канал может не настроиться
#: (тогда повтор идёт сам, без участия окна).
BASKET_SWEEP_S = 60.0

#: Кулдаун обновления входа области (секунды).
#:
#: ⚠️ Вход области протухает раз в 8 часов, и чат, получивший 401, берёт
#: новый вход сам (живой случай 04.12: у шести чатов последняя реплика —
#: «вендор ответил 401: invalid access token»). Без кулдауна шесть чатов
#: подряд выжгли бы у Кармана шесть аккаунтов на один и тот же протухший
#: вход ⇒ десять минут на область.
ENTRY_REFRESH_COOLDOWN_S = 600.0

#: Как часто программа смотрит корзины разделов машины и объявляет владельцу
#: о новых записях (заказ владельца 02.12.2026: «я ничего этого не вижу»).
BASKET_WATCH_S = 60.0

#: Сколько живёт снимок очереди PR в памяти моста (секунды). Снимок — это
#: два вызова `gh` на проект круга, а вкладка спрашивает очередь по таймеру.
#:
#: ⚠️ Держать минуту — значит показывать владельцу устаревшую очередь
#: (промт КАРМАНА #392: слитый PR ещё висел «сливается»). Двадцать секунд —
#: компромисс между свежестью и нагрузкой на сеть.
REVIEW_CACHE_TTL = 20

#: Сколько живёт снимок сводки «суток» в памяти моста (секунды).
#:
#: ⚠️ Сбор читает журнал демонов, базы рантайма областей и — по сети —
#: канал промтов КАРМАНА. Полминуты — компромисс между свежестью и
#: нагрузкой на сеть (как у очереди PR).
DAY_CACHE_TTL = 30

#: Сколько живут прочитанные промты разделов (секунды). Они не зависят от
#: окна, поэтому переиспользуются при его смене.
DAY_PROMPTS_TTL = 60

#: Как часто перемерять нагрузку машины для адаптации ТИК-ТАК (секунды).
#: ⚠️ Замер стоит секунды (PowerShell), а тик бывает каждые пол-минуты —
#: без кэша служба сама себе мешала бы.
TICK_LOAD_TTL = 60

#: Как часто пересчитывать свободные места флота для адаптации (секунды).
TICK_FREE_TTL = 30

# ──────────────────────────────────── водитель сессий проекта (промт #174, #177)
#: Значения переключателя «водитель проекта» — **как в ядре**
#: (`minigen_core.DRIVERS`). Пустое значение («auto») — «по правилу»: если в
#: области работает Управляющий, водит он, иначе — МиниГен.
#:
#: ⚠️ Промт КАРМАНА #177: словарь водителя **не дублируется** — мост берёт его
#: из ядра (`self.core.DRIVERS` / `self.core.DRIVER_TITLES`), чтобы окно, журнал
#: и отчёт говорили об одном и том же. Эти константы — запасной вариант для
#: старого ядра на машине (у него нет правила водителя).
DRIVER_VALUES = ("", "auto", "manager", "automaton", "none")
DRIVER_TITLES = {"": "по правилу", "auto": "по правилу",
                 "manager": "Внешнее управление",
                 "automaton": "Управление МиниГеном",
                 "none": "Оператор"}


def _title_from(text: str) -> str:
    """Заголовок заявки из зачитки: первая строка, обрезанная до 90 знаков.

    Зачитка — голос, и первая фраза обычно и есть суть. Обрезаем, чтобы
    заголовок не уехал в простыню.
    """
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped:
            return stripped[:90].rstrip()
    return "Без названия"

# «Ящик отчётов»: пометка «до какого отчёта нейросеть уже в курсе».
REPORTS_SEEN = (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
                / "minigen-gui" / "reports-seen.json")


def _run(cmd: list[str], timeout: int = 180) -> dict[str, Any]:
    """Запустить внешнюю команду и вернуть её вывод.

    ⚠️ Набор ключей ВСЕГДА одинаковый: `ok`, `code`, `out`, `err`. Раньше при
    таймауте возвращались `ok`/`error` без `err` — и вызывающий код падал с
    `KeyError: 'err'` (ловится в CI: там нет powershell, и ветка таймаута
    срабатывала).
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


def _copy_area_template(source: Path, target: Path) -> tuple[int, list[str]]:
    """Скопировать шаблон области, пережив занятые файлы.

    Шаблон авторизации — **живая область**: часть её файлов (Cookies
    электрона и подобное) может быть занята процессом. Раньше это роняло
    создание области целиком (`shutil.copytree` → `WinError 32`), а теперь мы
    копируем всё, что читается, а занятое — пропускаем и называем в отчёте.

    Возвращает (скопировано, пропущено).
    """
    copied = 0
    skipped: list[str] = []
    for root, _dirs, files in os.walk(str(source)):
        rel = Path(root).relative_to(source)
        (target / rel).mkdir(parents=True, exist_ok=True)
        for name in files:
            src = Path(root) / name
            dst = target / rel / name
            try:
                shutil.copyfile(str(src), str(dst))
                copied += 1
            except OSError:
                skipped.append(str(rel / name).replace("\\", "/"))
    return copied, skipped


def _published_prompt_id(project: str, title: str, text: str) -> Any:
    """id уже опубликованной заявки в разделе (пусто — такой ещё нет).

    Публикация должна быть **идемпотентной**: повторный заход той же
    заявкой не должен плодить копии в разделе (владелец увидит их как
    дубли и не поймёт, что делать).
    """
    code, payload = karman_mod.call("GET", "/api/prompts?project=%s"
                                    % urllib.parse.quote(project))
    if code != 200:
        return ""
    for item in payload.get("prompts") or []:
        if not isinstance(item, dict):
            continue
        same_title = str(item.get("title") or "").strip() == str(title or "").strip()
        same_body = str(item.get("body") or "").strip() == str(text or "").strip()
        if same_title and same_body:
            return item.get("id")
    return ""


def enforce_autoheal() -> None:
    """Привести области к автомату аккаунтов (промт КАРМАНА #182).

    ⚠️ Ручного режима в «МиниГене» больше нет: переключатель «Автомат /
    Вручную» убран из окна вместе с колонкой «Режим», и **выключить автомат
    нечем**. Значит не должна остаться область, у которой в сохранённом
    состоянии автомат выключен (решение владельца: при обновлении автомат
    включается у всех областей принудительно).

    Делается **один раз при старте программы** — это и есть «при обновлении»:
    программа перезапускается ⇒ области приводятся к автомату. Ошибка здесь
    не должна ронять программу.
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


def tick_manager_thread(core: Any, title: str, passport_sid: str,
                        session_id: str) -> bool:
    """Сессия — **meta-сессия Управляющего** области (а не просто беседа агента)?

    ⚠️ Живой случай 02.12.2026 (11:00): сторой помечает «управляющий» **любую**
    беседу агента `mavis` в области (`is_manager_session` смотрит и `agent_name`),
    поэтому будильник кормил то чужую беседу, то meta-сессию — вместо Управляющего
    области. Различаем по **двум** признакам:

    - **канон**: паспорт области `manager::<область>` указывает на эту сессию;
    - **заголовок**: маркер Управляющего, но **не** флот-промт («промт КАРМАНА
      #NNN») — флот-промт это нитка агента, а не Управляющий.

    ⚠️ Только *флот-промт* отсекается: у meta-сессии Управляющего заголовок
    начинается с того же маркера («ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — надзор за областью …»).
    """
    sid = str(session_id or "")
    if sid and sid == str(passport_sid or ""):
        return True
    blob = str(title or "")
    if "промт кармана" in blob.lower():
        return False
    try:
        return bool(core.is_manager_title(blob))
    except Exception:  # noqa: BLE001 — правила не знаем — считаем не Управляющим
        return False


class Bridge:
    """Программа «МиниГен» без окна: команды, состояние, чат."""

    def __init__(self) -> None:
        self.mods = state.load_daemons()
        self.core = self.mods["core"]
        self.tools = tools.TOOLS
        self.agent = Agent(self.dispatch, self.tools,
                           token_provider=self._area_token,
                           settings_provider=state.read_settings)
        self.chat_history: list[dict[str, Any]] = []
        # Видимая история чата живёт на диске (промт #129): после перезапуска
        # окна переписка на месте. В память агента возвращаем **текст** реплик:
        # подробности вызовов модель узнаёт через свои инструменты.
        try:
            self.chat_history = chat_store.agent_history(chat_store.load())
        except Exception:  # noqa: BLE001
            self.chat_history = []
        # ⚠️ Ожидающее подтверждение опасного действия — тоже на диске
        # (промт #129): иначе перезапуск окна **молча съедает** вопрос
        # владельцу («подтвердите действие»), а действие не выполняется.
        self._pending_from_disk = self.agent.restore_pending(pending_store.load())
        # ⚠️ **Агентские чаты**: у каждого агента, запущенного внутри
        # «МиниГена», свой агент, своя переписка и своё ожидающее
        # подтверждение (заказ владельца 28.11: «чаты с агентами организуй
        # в МиниГене»). Ключ — `agent:<слаг>`.
        self.chats: dict[str, dict[str, Any]] = {}
        # ⚠️ **Когда область обновляла вход**: кулдаун на область, чтобы
        # протухший вход не выжигал у Кармана по аккаунту на каждый чат
        # (см. `ENTRY_REFRESH_COOLDOWN_S`).
        self._entry_refreshed: dict[str, float] = {}
        self._points: dict[str, dict[str, Any]] = {}
        self._points_at: dict[str, int] = {}
        self._points_lock = threading.Lock()
        # ⚠️ Очередь PR круга — **снимок в памяти**: одна проверка — это
        # два вызова `gh` на проект круга, а вкладка «На проверку» спрашивает
        # очередь по таймеру. Снимок в памяти: на диск мост ничего не пишет.
        # Обновление снимка идёт **в фоне** (мост не должен висеть на сети).
        self._review_cache: dict[str, Any] = {"at": 0.0, "data": {}}
        self._review_refreshing = False
        # ⚠️ Сводка «суток» (промт КАРМАНА #432) — **снимок в памяти**: сбор
        # читает журнал демонов и базы рантайма областей, а канал промтов
        # КАРМАНА — это сеть. Окно получает последний снимок сразу, а сбор
        # идёт в фоне: мост обслуживает окно построчно и зависать не должен.
        self._day_cache: dict[str, Any] = {"at": 0.0, "hours": 0, "data": {}}
        self._day_refreshing = False
        self._day_hours = day_mod.WINDOW_HOURS_DEFAULT
        # ⚠️ Живые промты разделов — **отдельно** от снимка: они не зависят
        # от окна, поэтому при смене окна переиспользуются (переключение
        # остаётся мгновенным, и названия заданий не пропадают).
        self._day_prompts_cache: dict[str, Any] = {"at": 0.0, "prompts": {}}
        self._daemon_stop = threading.Event()
        self._daemon_thread: threading.Thread | None = None
        self._prompt_stop = threading.Event()
        self._prompt_thread: threading.Thread | None = None
        # ⚠️ Промт КАРМАНА #471: очередь заданий от круга флота (внешний вход).
        self._task_stop = threading.Event()
        self._task_thread: threading.Thread | None = None
        # ⚠️ Живой десктоп (#511): отправки команд в живые сессии идут **в
        # фоне**, а окно спрашивает итог по токену (`desktop.send_result`).
        self._desktop_sends: dict[str, dict[str, Any]] = {}
        # ⚠️ ТИК-ТАК (решение D-274): служба планировщика работы агентов.
        # Пока выключена (настройка `tickEnabled`) — поток спит и ничего не
        # трогает. Нагрузка машины и число свободных мест **кэшируются**:
        # замер стоит секунды, а тик бывает чаще.
        self._tick_stop = threading.Event()
        self._tick_thread: threading.Thread | None = None
        self._tick_lock: Any = None
        self._tick_load_cache: dict[str, Any] = {"at": 0.0, "load": {}}
        self._tick_free_cache: dict[str, Any] = {"at": 0.0, "free": 0}
        # ⚠️ Сбои программы → корзина промтов КАРМАНА (заказ 02.12.2026):
        # отдельный фоновой проход, чтобы запись уходила **без** окна.
        self._basket_stop = threading.Event()
        self._basket_thread: threading.Thread | None = None
        self._basket_lock: Any = None
        # ⚠️ Корзины разделов машины: что в них лежит и что пришло нового
        # (заказ владельца 02.12.2026: «я ничего этого не вижу»).
        self._basket_watch_stop = threading.Event()
        self._basket_watch_thread: threading.Thread | None = None
        self.handlers = self._build_handlers()
        self.migrate_legacy_prompts()
        enforce_autoheal()
        self.heal_areas()
        self.start_daemon_supervision()
        self.start_prompt_dispatch()
        self.start_tick_service()
        self.start_basket_sweep()
        self.start_baskets_watch()

    def heal_areas(self) -> None:
        """Починить список областей, если он потерян (живой случай 28.11).

        ⚠️ Конфиг областей — **локальная вещь машины**: его нет в git, и
        единственная страховка — копия рядом. На живой машине конфиг
        пропал (файл удалили), и программа полдня показывала «0 областей»,
        а создание агента область не заводило (дефект `or []` в
        `cmd_create`). Теперь список собирается заново из того, что
        машина знает: копии конфига, локальных каталогов и реестра агентов.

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

    def migrate_legacy_prompts(self) -> None:
        """Перенести старую базу хранилища промтов в универсальную базу.

        ⚠️ Перенос — **одноразовый** (отметка в `schema_meta`), а старый файл
        остаётся на месте запасной копией. Делается тут, при старте программы:
        хранилище само по себе диском не трогает — иначе любая проверка,
        собрав его, задела бы настоящую базу на машине владельца.
        """
        try:
            res = prompts_mod.migrate_legacy_store()
        except Exception as exc:  # noqa: BLE001 — перенос не роняет программу
            try:
                self.core.log("БАЗА: перенос из старой базы не прошёл: %s" % exc)
            except Exception:  # noqa: BLE001
                pass
            return
        if res.get("migrated"):
            try:
                self.core.log("БАЗА: перенесено записей из старой базы: %d"
                              % int(res["migrated"]))
            except Exception:  # noqa: BLE001
                pass

    def start_prompt_dispatch(self) -> None:
        """Раздавать промты рабочим областям без живого оператора.

        Заказ владельца (24.11, промт #94): «чтобы отсылать рабочим областям
        проектов эти промты прямо из хранилища автоматически, если есть такое
        задание на самостоятельное автоматическое программирование без участия
        живого оператора».

        ⚠️ Раздаётся **только** то, что владелец сам пометил как
        «автоматическое», и только в область своего проекта. Пока выключено
        (по умолчанию) — поток спит и ничего не трогает.
        """
        if self._prompt_thread is not None:
            return
        self._prompt_thread = threading.Thread(
            target=self._prompt_dispatch_loop, args=(self._prompt_stop,),
            daemon=True)
        self._prompt_thread.start()

    def _prompt_dispatch_loop(self, stop: threading.Event) -> None:
        """Цикл автораздачи: раз в PROMPT_DISPATCH_EVERY секунд."""
        while not stop.wait(PROMPT_DISPATCH_EVERY):
            try:
                settings = state.read_settings()
                if not settings.get("promptAutoDispatch"):
                    continue
                store = prompts_mod.store_for(settings)
                results = prompts_mod.auto_dispatch_scan(self.mods, store, settings)
                for item in results:
                    if item.get("ok"):
                        self.core.log("ПРОМТЫ: промт %s отдан в область %s "
                                      "автоматически" % (item.get("id"),
                                                         item.get("area")))
                    elif item.get("note"):
                        self._log_prompt_note(item)
            except Exception as exc:  # noqa: BLE001
                # Автораздача не должна ронять программу: сбой — в журнал.
                #
                # ⚠️ Промт КАРМАНА #185: сбой фоновой функции программы —
                # это сбой **самой программы** (вид `crash`), а не ошибка
                # инструмента: автораздача промтов молча перестала работать.
                # Повтор той же ошибки не полезет к «Управляющему» — окно
                # полчаса.
                try:
                    self.core.log("ПРОМТЫ: автораздача не прошла: %s" % exc)
                except Exception:  # noqa: BLE001
                    pass
                errors_mod.report_crash(self.core,
                                        "автораздача промтов не прошла: %s" % exc)

    def _log_prompt_note(self, item: dict[str, Any]) -> None:
        """Причина отказа раздачи — в журнал, но **без повторов**.

        ⚠️ Цикл ходит раз в минуту: одно и то же сообщение каждую минуту
        забило бы журнал. Пишем, когда причина изменилась или её не писали
        давно (`PROMPT_NOTE_EVERY`).
        """
        text = str(item.get("why") or "").strip()
        if not text:
            return
        now = time.time()
        seen = getattr(self, "_prompt_notes", None)
        if seen is None:
            seen = {}
            self._prompt_notes = seen
        last = float(seen.get(text) or 0.0)
        if now - last < PROMPT_NOTE_EVERY:
            return
        seen[text] = now
        try:
            self.core.log("ПРОМТЫ: %s (%s)" % (text, item.get("area") or "—"))
        except Exception:  # noqa: BLE001
            pass

    def start_daemon_supervision(self) -> None:
        """Следить за демонами: поднимать упавшего.

        Старая панель архивирована (23.11) — сторожей держит программа. Пока
        программа жива, упавший демон поднимается в течение минуты; если
        программа закрыта, демон поднимает себя сам (`respawn_self`).

        ⚠️ Надзиратель — **один** (`minigen_lock`): и фоновая копия, и окно
        программы начинают следить, но блокировку получает только один — тот
        и надзирает. Если её держит другой (например, жива фоновая копия, а
        владелец открыл окно), окно просто показывает состояние, не мешая
        надзирателю.
        """
        if not state.read_settings().get("manageDaemons", True):
            return
        if self._daemon_thread is not None:
            return
        self._daemon_thread = threading.Thread(
            target=daemons.supervise_loop,
            args=(self._daemon_stop, minigen_lock.get_lock()), daemon=True)
        self._daemon_thread.start()

    # ───────────────────────────────────────────────────────── реестр команд
    def _build_handlers(self) -> dict[str, Any]:
        return {
            "state.snapshot": self.cmd_snapshot,
            "areas.list": self.cmd_areas_list,
            "areas.state": self.cmd_areas_state,
            "areas.points": self.cmd_areas_points,
            "areas.set_autoheal": self.cmd_set_autoheal,
            "areas.set_driver": self.cmd_set_driver,
            "areas.start": self.cmd_start,
            "areas.stop": self.cmd_stop,
            "areas.restart": self.cmd_restart,
            "areas.relogin": self.cmd_relogin,
            "areas.create": self.cmd_create,
            "areas.delete_agent": self.cmd_delete_agent,
            "areas.rebuild": self.cmd_areas_rebuild,
            "sessions.list": self.cmd_sessions_list,
            "sessions.read": self.cmd_sessions_read,
            "sessions.send": self.cmd_sessions_send,
            "sessions.rotate": self.cmd_sessions_rotate,
            "sessions.close": self.cmd_sessions_close,
            # ⚠️ Живой десктоп владельца (промт КАРМАНА #511): найти уже
            # запущенный MiniMax Code, послать в его сессию команду и сменить
            # аккаунт области — из одного окна.
            "desktop.discover": self.cmd_desktop_discover,
            "desktop.read": self.cmd_desktop_read,
            "desktop.send": self.cmd_desktop_send,
            "desktop.send_result": self.cmd_desktop_send_result,
            "desktop.switch_account": self.cmd_desktop_switch_account,
            "network.check": self.cmd_network_check,
            "journal.read": self.cmd_journal_read,
            "stats.summary": self.cmd_stats_summary,
            "settings.get": self.cmd_settings_get,
            "settings.set": self.cmd_settings_set,
            # локальная база «МиниГена»: выгрузка в один файл и импорт без
            # потерь (заказ владельца 24.11, промт #92)
            "db.status": self.cmd_db_status,
            "db.records": self.cmd_db_records,
            "db.export": self.cmd_db_export,
            "db.inspect": self.cmd_db_inspect,
            "db.import": self.cmd_db_import,
            "daemons.status": self.cmd_daemons_status,
            "chat.send": self.cmd_chat_send,
            "chat.confirm": self.cmd_chat_confirm,
            "chat.reset": self.cmd_chat_reset,
            # видимая история чата с диска (промт #129): переписка не теряется
            # при перезапуске окна
            "chat.history": self.cmd_chat_history,
            # ожидающее подтверждение опасного действия (промт #129): переживает
            # перезапуск окна, иначе вопрос владельцу исчезает молча
            "chat.pending": self.cmd_chat_pending,
            # файлы оператора: чтение файла, приложенного к чату (промт #90)
            "files.read": self.cmd_files_read,
            "app.open_folder": self.cmd_open_folder,
            # инструкция по установке на другой компьютер (заказ владельца 26.11)
            "install.guide": self.cmd_install_guide,
            # самообновление программы
            "code.list": self.cmd_code_list,
            "code.read": self.cmd_code_read,
            "code.search": self.cmd_code_search,
            "code.branch": self.cmd_code_branch,
            "code.patch": self.cmd_code_patch,
            "code.tests": self.cmd_code_tests,
            "code.diff": self.cmd_code_diff,
            "code.commit": self.cmd_code_commit,
            "code.pr": self.cmd_code_pr,
            "code.discard": self.cmd_code_discard,
            # демоны «МиниГена» (старая панель архивирована — держит программа)
            "daemons.status": self.cmd_daemons_status,
            "daemons.start": self.cmd_daemons_start,
            "daemons.stop": self.cmd_daemons_stop,
            "daemons.restart": self.cmd_daemons_restart,
            # кто ведёт обслуживание главного десктопа: полная версия или лайт
            # (заказ владельца 07.12.2026 — переключение в один клик)
            "owner.status": self.cmd_owner_status,
            "owner.switch": self.cmd_owner_switch,
            # версия программы
            "program.version": self.cmd_program_version,
            # модель нейросети: каталог (родные настройки платформы) и
            # применение выбора к рабочим областям
            "model.catalog": self.cmd_model_catalog,
            "model.apply": self.cmd_model_apply,
            # сброс сессии на месте (заказ владельца 24.11)
            "sessions.reset": self.cmd_sessions_reset,
            # решение о лечении сессии — встроенная нейросеть «Управляющего»
            # (промт #172): на вход факты, на выход одно из трёх действий
            "treat.decision": self.cmd_treat_decision,
            # «ящик отчётов»: сторожи и инструменты отчитываются туда,
            # нейросеть читает (заказ владельца 24.11)
            "reports.list": self.cmd_reports_list,
            # родословная копии: кто эта копия и от какой версии форк
            "lineage.show": self.cmd_lineage_show,
            # карта паутины копий и генов (заказ владельца 24.11)
            "map.show": self.cmd_map_show,
            # свой клон копии на GitHub (заказ владельца 24.11)
            "clone.status": self.cmd_clone_status,
            "clone.setup": self.cmd_clone_setup,
            "clone.sync": self.cmd_clone_sync,
            # пул генов: обмен наработками между копиями
            "genes.list": self.cmd_genes_list,
            "genes.read": self.cmd_genes_read,
            "genes.publish": self.cmd_genes_publish,
    "genes.publish_update": self.cmd_genes_publish_update,
            "genes.adopt": self.cmd_genes_adopt,
            # подсказки наработок и ручной обмен (25.11, промт #131)
            "genes.suggest": self.cmd_genes_suggest,
            "genes.export": self.cmd_genes_export,
            "genes.import": self.cmd_genes_import,
            # откат гена, оценки и пометка «не ставить» (промт КАРМАНА #187)
            "genes.rollback": self.cmd_genes_rollback,
            "genes.rate": self.cmd_genes_rate,
            "genes.dismiss": self.cmd_genes_dismiss,
            # режимы копии и первый запуск (25.11, промт #131)
            "copy.first_run": self.cmd_copy_first_run,
            "copy.answer": self.cmd_copy_answer,
            "copy.mode": self.cmd_copy_mode,
            # токен копии: заявка, выпуск, привязка к папке (25.11, промт #130)
            "copy.token_status": self.cmd_copy_token_status,
            "copy.token_request": self.cmd_copy_token_request,
            "copy.token_requests": self.cmd_copy_token_requests,
            "copy.token_issue": self.cmd_copy_token_issue,
            "copy.token_set": self.cmd_copy_token_set,
            "copy.token_check": self.cmd_copy_token_check,
            "copy.token_trust": self.cmd_copy_token_trust,
            # обновление программы из окна (заказ владельца 24.11)
            "update.status": self.cmd_update_status,
            "update.check": self.cmd_update_check,
            "update.start": self.cmd_update_start,
            # агенты «МиниГена»: реестр, создание, восстановление (24.11)
            "agents.list": self.cmd_agents_list,
            "agents.state": self.cmd_agents_state,
            # агенты, запущенные **внутри** «МиниГена» (заказ владельца 28.11)
            "agents.chats": self.cmd_agents_chats,
            "agents.chat.open": self.cmd_agents_chat_open,
            "agents.chat.stop": self.cmd_agents_chat_stop,
            # ⚠️ Промт КАРМАНА #471: внешний вход в программу — круг флота
            # поднимает нитку **вкладкой в «МиниГене»** через очередь заданий
            # (`agent-tasks.json`): мост говорит через stdin/stdout, и внешний
            # процесс иначе не может вызвать `agents.chat.open`.
            "agents.tasks.run": self.cmd_agents_tasks_run,
            "agents.tasks.list": self.cmd_agents_tasks_list,
            # ⚠️ Промт КАРМАНА #283: режим запуска агента (свой десктоп /
            # вкладка в «МиниГене» / вовсе без окна) и круговорот сессий.
            "agents.launch.modes": self.cmd_agents_launch_modes,
            "agents.launch.set_mode": self.cmd_agents_launch_set_mode,
            "agents.launch.set_default": self.cmd_agents_launch_set_default,
            "agents.launch.apply": self.cmd_agents_launch_apply,
            "agents.chat.restart": self.cmd_agents_chat_restart,
            "agents.chat.archive": self.cmd_agents_chat_archive,
            "agents.create": self.cmd_agents_create,
            "agents.apply": self.cmd_agents_apply,
            "agents.registry_restore": self.cmd_agents_registry_restore,
            # канал промтов КАРМАНА: живой ли он и куда уходят заявки
            # (вкладка «Агенты» в окне, заявка от 24.11)
            "karman.status": self.cmd_karman_status,
            # «Хранилище промтов»: где лежат промты и планы (заказ владельца
            # 24.11, промт #94) — база «МиниГена» или внешний ресурс
            "prompts.list": self.cmd_prompts_list,
            # ⚠️ Корзины разделов машины: что в них лежит и что пришло (02.12).
            "baskets.snapshot": self.cmd_baskets_snapshot,
            "prompts.save": self.cmd_prompts_save,
            "prompts.archive": self.cmd_prompts_archive,
            "prompts.mark": self.cmd_prompts_mark,
            "prompts.dispatch": self.cmd_prompts_dispatch,
            # совет специалистов: роли, новый специалист, артефакт итога
            "council.read": self.cmd_council_read,
            "council.add_role": self.cmd_council_add_role,
            "present.save": self.cmd_present_save,
            # заявки: зачитка владельца → заявка для другой нейросети (24.11)
            "ingest.draft": self.cmd_ingest_draft,
            "ingest.save": self.cmd_ingest_save,
            # чужие репозитории — только чтение (24.11)
            "repos.list": self.cmd_repos_list,
            "repos.read": self.cmd_repos_read,
            "repos.profile": self.cmd_repos_profile,
            # свои критические ошибки: что ушло Управляющему и когда окно
            # откроется снова (промт КАРМАНА #185)
            "errors.list": self.cmd_errors_list,
            # флот: сколько агентов живо, круг проектов и свободные места
            # (заказ владельца 30.11: «где мне смотреть, какие агенты
            # запущены и работают?»)
            "fleet.status": self.cmd_fleet_status,
            # очередь готовых PR круга (вкладка «На проверку»): `gh pr list`,
            # без мержа и без закрытия
            "review.queue": self.cmd_review_queue,
            # слияние PR круга — **по кнопке владельца** (вкладка «На
            # проверку»): squash, без `--admin` и без `--delete-branch`
            "review.merge": self.cmd_review_merge,
            # вопросы владельца (вкладка «Вопросы»): список и ответ кнопкой
            "questions.list": self.cmd_questions_list,
            "questions.answer": self.cmd_questions_answer,
            # нагрузка машины, кто чем грузит, стек Сарафана и все живые
            # агенты (заказ владельца 30.11: «в МиниГене бардак… где искать
            # правду непонятно… кто чем грузит комп»)
            "machine.status": self.cmd_machine_status,
            # «Сутки»: кто работал и обслуживался за прошедшие сутки, а кто
            # молчал (промт КАРМАНА #432) — только чтение
            "day.summary": self.cmd_day_summary,
            # ⚠️ ТИК-ТАК (решение D-274): круглосуточный планировщик работы
            # агентов. Цели и промты — в настройках программы; журнал тиков —
            # в базе программы новым видом (`kind`).
            "tick.get": self.cmd_tick_get,
            "tick.set": self.cmd_tick_set,
            "tick.enable": self.cmd_tick_enable,
            "tick.run": self.cmd_tick_run,
            "tick.status": self.cmd_tick_status,
            "tick.experience": self.cmd_tick_experience,
        }

    # Команды, чей вызов **не** отчитывается в «ящик отчётов»: иначе
    # нейросеть получала бы отчёты о собственных вопросах и о чтении
    # отчётов (шум вместо пользы).
    # ⚠️ `update.status` тоже: окно опрашивает его раз в секунду — в ящике
    # отчётов было бы тысячи одинаковых записей.
    # ⚠️ `agents.list` и `karman.status`: их тоже спрашивает окно (вкладка
    # «Агенты» обновляется сама) — это чтение, а не действие.
    # ⚠️ `prompts.list` — то же самое (вкладка «Промты» обновляется сама).
    # ⚠️ `fleet.status` — вкладка «Флот» спрашивает состояние флота по
    # таймеру (заказ владельца 30.11): это чтение, а отчёт о нём в «ящике
    # отчётов» только забил бы его шумом.
    # ⚠️ `review.queue` — то же самое: вкладка «На проверку» спрашивает
    # очередь PR по таймеру.
    # ⚠️ `questions.list` и `questions.answer` — вкладка «Вопросы» спрашивает
    # вопросы по таймеру, а ответ — кнопкой: в «ящике отчётов» они были бы
    # шумом (то же, что у `fleet.status`).
    # ⚠️ `review.merge` в список **не** входит: мёрж — действие, и его надо
    # видеть в отчётах.
    NO_REPORT_CMDS = ("chat.", "reports.", "update.status",
                     "agents.list", "karman.status", "prompts.list",
                     "fleet.status", "review.queue", "machine.status",
                     "questions.list", "questions.answer", "day.summary",
                     "tick.get", "tick.status")

    def dispatch(self, cmd: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        handler = self.handlers.get(cmd)
        if handler is None:
            return {"error": "неизвестная команда: %s" % cmd, "__failed__": True}
        try:
            result = handler(args or {})
        except code.Refusal as exc:
            # ⚠️ Отказ инструмента по существу (путь вне рабочего дерева,
            # репозиторий вне рабочего пространства, «нет такого репозитория»)
            # — это **не** падение программы: правкой кода здесь нечего
            # чинить. Живой случай 04.12 (промт КАРМАНА #1124): «code.list:
            # PermissionError: путь вне рабочего дерева» мост считал сбоем
            # программы, и в КАРМАН уходила задача «ошибка программы «МиниГен»:
            # починить код» — про обычный отказ.
            #
            # ⚠️ Правило промта #185 остаётся в силе: **настоящий** сбой
            # (исключение моста) — вид `crash`, задача «починить код».
            result = {"error": str(exc), "__failed__": True}
        except Exception as exc:  # noqa: BLE001
            # Помечаем: команда УПАЛА. Протокол обязан сказать об этом
            # честно (`ok: false`), а не отдать «успешный» пустой ответ —
            # иначе окно показывает нули и молчит о поломке (живой случай
            # 24.11: `fmt_ms()` — TypeError, а в шапке «0 областей»).
            #
            # ⚠️ Промт КАРМАНА #185: **исключение моста** — это сбой самой
            # программы (`__crash__`), а не «ошибка инструмента» (когда
            # команда отработала и честно вернула отказ). По этому признаку
            # сбой уходит «Управляющему» как задача на правку кода.
            result = {"error": "%s: %s" % (type(exc).__name__, exc),
                      "__failed__": True, "__crash__": True}
        self._report_call(cmd, result)
        return result

    def _report_call(self, cmd: str, result: dict[str, Any]) -> None:
        """Отчёт о работе инструмента — в «ящик отчётов» (заказ 24.11).

        Инструменты сами рассказывают нейросети, что сделали и где ошиблись.

        ⚠️ Промт КАРМАНА #185: сбой **самой программы** (мост упал) и ошибка
        **инструмента** (инструмент отработал и вернул отказ) — разные вещи.
        Первый — вид `crash` (задача «починить код программы»), второй — вид
        `tool` (обычный отчёт).
        """
        if cmd.startswith(self.NO_REPORT_CMDS):
            return
        try:
            error = str((result or {}).get("error") or "")
            crash = bool((result or {}).get("__crash__"))
            if crash:
                text = "%s: %s" % (cmd, error)
                level = "error"
                kind = errors_mod.KIND_CRASH
            elif error:
                text = "%s: %s" % (cmd, error)
                level = "error"
                kind = "tool"
            else:
                ok = (result or {}).get("ok")
                text = "%s: %s" % (cmd, "ок" if ok is not False else "сделано")
                level = "info"
                kind = "tool"
            self.core.report(level, kind, text)
        except Exception:  # noqa: BLE001
            pass        # отчёт — дополнительный канал, его поломка не важна

    # ────────────────────────────────────────────────────────────── состояние
    def _area_token(self, slug: str) -> str:
        """Рабочий токен области (из стора авторизации).

        Именно он ходит к вендору за моделью: ключ из `config.yaml` — заглушка.
        Токен протухает (8 ч), его обновляет лечащий; протух ⇒ модель
        недоступна, и чат честно об этом говорит.
        """
        switch = self.mods.get("switch")
        if switch is None:
            return ""
        area = state.area_by_slug(self.mods, slug)
        if not area:
            return ""
        try:
            store = switch.read_store(area["dir"])
            records = store.get("records") or {}
            own = records.get(switch.store_key(area["dir"]))
            candidates = [own] if isinstance(own, dict) else []
            candidates += [rec for rec in records.values() if isinstance(rec, dict)]
            alive = [rec for rec in candidates if rec.get("accessToken")]
            if not alive:
                return ""
            alive.sort(key=lambda rec: int(rec.get("expiresAtMs") or 0), reverse=True)
            return str(alive[0].get("accessToken") or "")
        except Exception:  # noqa: BLE001
            return ""

    def cmd_snapshot(self, args: dict[str, Any]) -> dict[str, Any]:
        snap = state.snapshot(self.mods,
                              include_sessions=bool(args.get("sessions", True)))
        # Очки — из кэша моста (его наполняет кнопка «Обновить очки»).
        # ⚠️ 24.11: без этого столбец «Очки» в окне всегда был «—», и
        # сортировать по нему было нечего.
        for area in snap.get("areas") or []:
            area["points"] = self._points.get(area["slug"])
        # ⚠️ Агенты внутри «МиниГена» — **в снимке**, а не отдельным
        # запросом: мост обслуживает команды по очереди, а снимок и так
        # идёт каждые 5 секунд. Лишний запрос в очередь ⇒ вкладка
        # «Настройки» не успевала показать данные (живая флейка 28.11).
        snap["agent_chats"] = self._agent_chats_view()
        return snap

    def cmd_areas_list(self, args: dict[str, Any]) -> dict[str, Any]:
        areas = state.areas_state(self.mods,
                                  include_sessions=bool(args.get("sessions", True)))
        for area in areas:
            area["points"] = self._points.get(area["slug"])
        return {"areas": areas}

    def cmd_areas_state(self, args: dict[str, Any]) -> dict[str, Any]:
        slug = str(args.get("slug") or "")
        area = state.area_by_slug(self.mods, slug)
        if not area:
            return {"error": "нет такой области: %s" % slug}
        item = {
            "slug": area["slug"],
            "title": area["title"],
            "folder": area.get("folder") or "",
            # ⚠️ Промт КАРМАНА #182: автомат аккаунтов всегда включён (см.
            # `state.areas_state`) — и выключить его нечем.
            "autoheal": bool(getattr(self.core, "AUTOHEAL_ALWAYS", True)),
            "running": area["dir"].name in (self.core.running_areas() or set()),
            "account": state.local_account(self.mods, area["dir"]),
            "sessions": state.session_verdicts(self.mods, area),
            # водитель сессий проекта (промт КАРМАНА #174)
            "driver": str(area.get("driver") or ""),
            "driverNow": state.driver_of_area(self.mods, area),
        }
        if self.mods.get("autheal"):
            try:
                item["diagnosis"] = state.jsonable(self.mods["autheal"].diagnose(area))
            except Exception:  # noqa: BLE001
                item["diagnosis"] = {}
        return item

    def cmd_areas_points(self, args: dict[str, Any]) -> dict[str, Any]:
        """Очки и живое состояние входа — по вендору (медленно, поэтому в фоне)."""
        slugs = args.get("slugs")
        if not slugs:
            slugs = [a["slug"] for a in self.core.areas()]
        slugs = [str(s) for s in slugs]
        now = int(time.time() * 1000)
        fresh = [s for s in slugs
                 if now - int(self._points_at.get(s, 0)) < POINTS_TTL_MS]
        stale = [s for s in slugs if s not in fresh]
        if stale:
            threading.Thread(target=self._refresh_points, args=(stale,),
                             daemon=True).start()
        return {
            "points": {s: self._points.get(s) for s in slugs},
            "pending": stale,
            "at": now,
        }

    def _refresh_points(self, slugs: list[str]) -> None:
        switch = self.mods.get("switch")
        if switch is None:
            return
        for slug in slugs:
            area = state.area_by_slug(self.mods, slug)
            if not area:
                continue
            with self._points_lock:
                if slug in self._points:
                    continue
            try:
                st = switch.account_state(area["dir"])
            except Exception:  # noqa: BLE001
                continue
            with self._points_lock:
                self._points[slug] = state.jsonable(st)
                self._points_at[slug] = int(time.time() * 1000)

    # ────────────────────────────────────────────────────────── обслуживание
    def cmd_set_autoheal(self, args: dict[str, Any]) -> dict[str, Any]:
        """Автомат аккаунтов области — **всегда включён** (промт КАРМАНА #182).

        Ручного режима в «МиниГене» больше нет: колонка «Режим» убрана из
        окна вместе с переключателем («Автомат / Вручную»), и **выключить
        автомат нечем**. Команда осталась как «включить автомат» (ею пользуется
        встроенная нейросеть) и заодно приводит область к автомату — как и
        все остальные (решение владельца: при обновлении автомат включается
        у всех областей принудительно).

        ⚠️ Пишем всегда `autoheal: true`: пути «выключить автомат» в коде
        нет, и сторож (приёмка `test_always_auto_182.py`) это проверяет.
        """
        slug = str(args.get("slug") or "")
        want = bool(args.get("autoheal"))
        cfg = state.read_projects()
        projects = cfg.get("projects") or []
        target = next((p for p in projects if p.get("slug") == slug), None)
        if target is None:
            return {"error": "нет такой области: %s" % slug}
        changed = not bool(target.get("autoheal"))
        target["autoheal"] = True
        if changed:
            ok, err = state.write_projects(cfg)
            if not ok:
                return {"error": "конфиг не записан: %s" % err}
            self.core.log("Панель «МиниГен»: %s — автомат аккаунтов включён "
                          "(ручного режима больше нет)" % slug)
        if not want:
            return {"error": "ручного режима больше нет: автомат аккаунтов "
                             "всегда включён",
                    "autoheal": True}
        return {"ok": True, "autoheal": True}

    def cmd_set_driver(self, args: dict[str, Any]) -> dict[str, Any]:
        """Переключатель «водитель проекта»: кто водит сессиями области.

        Промт КАРМАНА #174: в каждый момент у проекта один водитель сессий.
        Промт КАРМАНА #177: вариантов **ровно три** — «Внешнее управление»,
        «Управление МиниГеном», «Оператор». Значение «Внешнее управление» ⇒
        автомат в этой области **наблюдает, но не действует**: не продлевает,
        не завершает, не архивирует, не поднимает новых сессий.

        ⚠️ Словарь берём из **ядра** (`core.DRIVERS` / `core.DRIVER_TITLES`),
        а не из своего списка: так окно, журнал и отчёт говорят об одном и том
        же водителе. Старое ядро без правила водителя — запасные значения.
        """
        slug = str(args.get("slug") or "")
        want = str(args.get("driver") or "").strip().lower()
        core_drivers = getattr(self.core, "DRIVERS", None) or DRIVER_VALUES
        core_titles = getattr(self.core, "DRIVER_TITLES", None) or DRIVER_TITLES
        if want not in ("",) + tuple(core_drivers):
            return {"error": "неизвестный водитель: %s" % want}
        cfg = state.read_projects()
        projects = cfg.get("projects") or []
        target = next((p for p in projects if p.get("slug") == slug), None)
        if target is None:
            return {"error": "нет такой области: %s" % slug}
        current = str(target.get("driver") or "").strip().lower()
        if current == want:
            return {"ok": True, "driver": want, "note": "уже так"}
        if want:
            target["driver"] = want
        else:
            target.pop("driver", None)
        ok, err = state.write_projects(cfg)
        if not ok:
            return {"error": "конфиг не записан: %s" % err}
        title = core_titles.get(want) or DRIVER_TITLES.get(want, "по правилу")
        self.core.log("Панель «МиниГен»: %s — водитель сессий: %s" % (slug, title))
        return {"ok": True, "driver": want, "title": title}

    def _ps_script(self, name: str) -> Path:
        return self.core.BIN / name

    def _is_main(self, slug: str) -> bool:
        """Главный десктоп (`main`) — не область: свой запуск, свой каталог."""
        return str(slug or "").strip().lower() == str(getattr(self.core, "MAIN_SLUG", "main"))

    def cmd_start(self, args: dict[str, Any]) -> dict[str, Any]:
        slug = str(args.get("slug") or "")
        if not slug:
            return {"error": "не указана область"}
        # ⚠️ Главный десктоп запускается НЕ скриптом области (у него нет
        # `--user-data-dir` в `.minimax-areas`), а как обычное окно программы.
        if self._is_main(slug):
            started = bool(self.core.start_main_desktop())
            self.core.log("Панель «МиниГен»: главный десктоп — старт%s" % (
                " (окно поднялось)" if started else " (окно не поднялось)"))
            return {"ok": started, "started": started, "out": "", "err": ""}
        script = self._ps_script("mcode-project-start.ps1")
        if not script.is_file():
            return {"error": "нет скрипта запуска: %s" % script}
        res = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-WindowStyle", "Hidden", "-File", str(script), "-Project", slug],
                   timeout=240)
        started = False
        if self.mods.get("autheal"):
            started = bool(self.mods["autheal"].area_process_ids(slug))
        self.core.log("Панель «МиниГен»: десктоп %s — старт%s" % (
            slug, " (окно поднялось)" if started else " (процесс не виден)"))
        return {"ok": res["ok"] and started, "started": started,
                "out": res["out"], "err": res["err"]}

    def cmd_stop(self, args: dict[str, Any]) -> dict[str, Any]:
        slug = str(args.get("slug") or "")
        if not slug:
            return {"error": "не указана область"}
        # ⚠️ Главный десктоп: стоп-скрипт области его не трогает (нет
        # `--user-data-dir` с `p-<slug>`) ⇒ останавливаем его сами.
        if self._is_main(slug):
            killed = int(self.core.kill_main_desktop())
            stopped = bool(self.core.wait_main_desktop_stopped(30))
            self.core.log("Панель «МиниГен»: главный десктоп — стоп%s" % (
                "" if stopped else " (НЕ ушёл!)"))
            return {"ok": stopped, "killed": killed, "out": "", "err": ""}
        script = self._ps_script("mcode-project-stop.ps1")
        if not script.is_file():
            return {"error": "нет скрипта остановки: %s" % script}
        res = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-WindowStyle", "Hidden", "-File", str(script), "-Project", slug],
                   timeout=240)
        stopped = True
        killed = 0
        if self.mods.get("autheal"):
            stopped = self.mods["autheal"].wait_area_stopped(slug, 30)
            if not stopped:
                killed = self.mods["autheal"].kill_area_processes(slug)
                stopped = self.mods["autheal"].wait_area_stopped(slug, 20)
        self.core.log("Панель «МиниГен»: десктоп %s — стоп%s" % (
            slug, "" if stopped else " (НЕ ушёл!)"))
        return {"ok": stopped, "killed": killed, "out": res["out"], "err": res["err"]}

    def cmd_restart(self, args: dict[str, Any]) -> dict[str, Any]:
        slug = str(args.get("slug") or "")
        if not slug or not self.mods.get("autheal"):
            return {"error": "нечем перезапускать"}
        if self._is_main(slug):
            running = bool(self.core.restart_main_desktop())
            self.core.log("Панель «МиниГен»: главный десктоп — перезапуск%s" % (
                "" if running else " (не поднялся)"))
            return {"ok": running, "running": running}
        self.mods["autheal"].restart_area(slug)
        running = bool(self.mods["autheal"].area_process_ids(slug))
        self.core.log("Панель «МиниГен»: десктоп %s — перезапуск%s" % (
            slug, "" if running else " (не поднялся)"))
        return {"ok": running, "running": running}

    def cmd_relogin(self, args: dict[str, Any]) -> dict[str, Any]:
        slug = str(args.get("slug") or "")
        switch = self.core.BIN / "minimax-switch.py"
        if not switch.is_file():
            return {"error": "нет %s" % switch}
        # ⚠️ Цель для `pull`: у области это `p-<slug>`, у главного десктопа —
        # `main` (он лежит вне каталога областей).
        target = "main" if self._is_main(slug) else "p-" + slug
        res = _run([sys.executable, str(switch), "pull", target, "--apply"],
                   timeout=300)
        self.core.log("Панель «МиниГен»: область %s — новый вход (токен)" % slug)
        return {"ok": res["ok"], "out": res["out"], "err": res["err"]}

    def cmd_create(self, args: dict[str, Any]) -> dict[str, Any]:
        """Новая область: каталог данных + авторизация + запись в конфиг.

        `resume=True` — каталог области уже есть, но проект в конфиге не
        заведён (область недоделана: копирование шаблона упало на занятом
        файле). Тогда шаблон **доносится** в существующий каталог, а проект
        регистрируется.

        ⚠️ **Живой случай 28.11: область не появлялась в списке.**
        Здесь было `projects = cfg.get("projects") or []` — при **пустом**
        списке `or` даёт **новый** список, и `projects.append(...)` уходил
        в этот временный список, а в конфиг писался пустой. Список от
        этого оставался пустым, и **ни одна** область не заводилась
        (живой случай: агент создан, а в «Рабочих областях» пусто).

        Теперь:
        - список берётся **объединением** известного (`merged_projects`):
          конфиг, его копия, локальные каталоги и реестр агентов ⇒ потеря
          конфига больше не стирает области;
        - `cfg["projects"]` пересобирается перед записью — append не теряется;
        - каталог области есть, а в списке её нет ⇒ область **доделывается**
          (дожимаем шаблон и регистрируем), а не отвергаемся.
        """
        slug = str(args.get("slug") or "").strip().lower()
        title = str(args.get("title") or slug).strip()
        folder = str(args.get("folder") or "").strip()
        karman = str(args.get("karman") or slug).strip()
        if not slug or not all(ch.isalnum() or ch in "-_" for ch in slug):
            return {"error": "slug: только латиница, цифры, дефис и подчёркивание"}
        cfg = state.read_projects()
        if any(str((p or {}).get("slug") or "") == slug
               for p in (cfg.get("projects") or [])):
            return {"error": "область %s уже есть" % slug}
        # Всё, что машина знает об областях, — плюс новая. Ничего не теряем.
        projects = state.merged_projects()
        area_dir = state.AREAS_ROOT / ("p-" + slug)
        resume = bool(args.get("resume"))
        if area_dir.exists() and not resume:
            # Каталог есть, а области в списке нет ⇒ область недоделана
            # (список потерялся, а каталог остался). Доделываем её, а не
            # отказываем: иначе потерянная область не вернётся никогда.
            resume = True
        template = state.auth_template()
        copied = ""
        skipped: list[str] = []
        if template and Path(template).is_dir():
            count, skipped = _copy_area_template(Path(template), area_dir)
            copied = template
        else:
            area_dir.mkdir(parents=True, exist_ok=True)
        entry = {
            "slug": slug, "title": title, "folder": folder,
            "karman": karman,
            # ⚠️ Промт КАРМАНА #182: новая область стартует **в автомате** —
            # автомат аккаунтов всегда включён, ручного режима нет.
            "autoheal": True,
        }
        known = next((p for p in projects
                      if str(p.get("slug") or "") == slug), None)
        if known is None:
            projects.append(entry)
        else:
            # область уже известна (каталог на диске или реестр агентов) —
            # дополняем её сведениями, а не заводим вторую
            known.update({key: value for key, value in entry.items() if value})
        cfg["projects"] = projects
        ok, err = state.write_projects(cfg)
        if not ok:
            return {"error": "конфиг не записан: %s" % err}
        # Ярлык на рабочем столе — той же командой, что и для остальных
        # областей (своя реализация = вторая правда).
        shortcut_note = ""
        maker = self.core.BIN / "make-mcode-project-shortcuts.ps1"
        if maker.is_file():
            res = _run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-WindowStyle", "Hidden", "-File", str(maker)], timeout=180)
            shortcut_note = ("ярлыки пересозданы" if res["ok"]
                             else "ярлыки не пересозданы: %s" % (res["err"] or "")[:120])
        else:
            shortcut_note = "нет скрипта ярлыков: %s" % maker
        folder_note = ""
        if folder and not Path(folder).is_dir():
            folder_note = ("рабочая папка не найдена: %s — создай её (или git worktree) "
                           "до запуска области" % folder)
        self.core.log("Панель «МиниГен»: создана область %s (%s) — %s" % (
            slug, title, shortcut_note or "без ярлыков"))
        return {"ok": True, "slug": slug, "dir": str(area_dir),
                "auth_from": copied, "folder": folder,
                "shortcut": shortcut_note, "folder_note": folder_note,
                "skipped": skipped}

    def cmd_delete_agent(self, args: dict[str, Any]) -> dict[str, Any]:
        """Удалить агента целиком (промт КАРМАНА #208).

        Удаление **необратимо**, поэтому оно в два шага:

        - **без `confirm`** — план: что именно исчезнет (папки, запись в
          настройке, паспорта, ярлыки) и что с синхронизацией с GitHub.
          Ничего не удаляется;
        - **с `confirm: true`** — удаление. Проверка GitHub повторяется: если
          что-то не отправлено — удаление **не проходит**, и в ответе видно,
          что именно осталось неотправленным.

        ⚠️ Раздел КАРМАНА агента не трогаем: там история заявок, её удаление —
        отдельное решение владельца (риск для данных).
        """
        slug = str(args.get("slug") or "").strip()
        if not slug:
            return {"error": "не указан агент"}
        area = state.area_by_slug(self.mods, slug)
        if not area:
            return {"error": "нет такой области: %s" % slug}
        title = str(area.get("title") or slug)
        folder = str(area.get("folder") or "")
        area_dir = str(area.get("dir") or "")
        sync = delete_mod.git_sync_state(Path(folder)) if folder else {
            "is_repo": False, "branch": "", "remote": "", "upstream": "",
            "dirty": [], "unpushed": [], "ok": True,
            "why": "у агента нет своей рабочей папки — проверять нечего"}
        plan = delete_mod.collect(slug, title, folder, area_dir)
        if not bool(args.get("confirm")):
            return {"ok": True, "planned": True, "slug": slug, "title": title,
                    "folder": folder, "targets": plan["targets"], "git": sync,
                    "can_delete": bool(sync.get("ok")),
                    "why": str(sync.get("why") or ""),
                    "note": "раздел КАРМАНА не трогаем — это отдельное "
                            "решение владельца"}
        result = delete_mod.delete_agent(self.core, self.mods, slug, title,
                                         folder, area_dir)
        if not result.get("ok"):
            self.core.log("Панель «МиниГен»: удаление агента %s НЕ прошло — %s" % (
                slug, result.get("error") or "не удалено"))
        return result
    def cmd_areas_rebuild(self, args: dict[str, Any]) -> dict[str, Any]:
        """Пересобрать список областей по машине (кнопка «Починить список»).

        ⚠️ После потери конфига области возвращаются из того, что машина
        знает: локальной копии конфига, каталогов данных (`p-<имя>`) и
        реестра агентов (живой случай 28.11 — конфиг пропал, окно показало
        «0 областей», и агент создан, а область не появилась).
        """
        res = state.areas_selfheal(force=True)
        if not res.get("ok"):
            return {"error": res.get("error") or "список областей не собран"}
        added = res.get("added") or []
        try:
            self.core.log("Панель «МиниГен»: список областей пересобран — всего %d, "
                          "добавлено: %s" % (int(res.get("areas") or 0),
                                             ", ".join(added) or "нет"))
        except Exception:  # noqa: BLE001
            pass
        return res

    # ────────────────────────────────────────────────────────────── сессии
    def _area_names(self) -> str:
        """Слаги живых областей — подсказка для отказа («ищи здесь»).

        ⚠️ Отказ должен говорить, **куда идти** (промт КАРМАНА #1403: «отказ —
        с подсказкой»), иначе агент упирается в него по кругу.
        """
        try:
            names = [str(a.get("slug") or "") for a in self.mods["core"].areas()]
        except Exception:  # noqa: BLE001 — подсказка не должна ломать отказ
            names = []
        return ", ".join(n for n in names if n) or "нет"

    def _area(self, slug: str) -> dict[str, Any]:
        area = state.area_by_slug(self.mods, slug)
        if not area:
            # ⚠️ Отказ, а **не** сбой программы: «нет такой области» — это того,
            # чего нет, а не поломка (канон промта КАРМАНА #1187: «программа не
            # должна падать на том, чего нет»; тот же приём — `Refusal`, что
            # завели для отказа по существу в #1124).
            #
            # Живой случай 06.12 (промт КАРМАНА #1442): области свели в общий
            # десктоп, список `projects` пуст ⇒ `sessions.read` падал
            # `ValueError`, мост считал это падением программы (`__crash__`),
            # и в КАРМАН уходила задача «ошибка программы «МиниГен»: починить
            # код» — про обычный «области нет». Правкой кода это не чинится.
            raise code.Refusal("нет такой области: %s. Живые области: %s. "
                               "Список — agents.list." % (slug, self._area_names()))
        return area

    def _session(self, area: dict[str, Any], session_id: str) -> dict[str, Any]:
        watcher = self.mods.get("sessionwatch")
        if watcher is None:
            raise ValueError("сторож сессий недоступен")
        live: list[dict[str, Any]] = []
        for sess in watcher.sessions_of(area["dir"]):
            live.append(sess)
            if sess["session_id"] == session_id or sess["session_id"].startswith(session_id):
                return sess
        # ⚠️ Отказ, а не сбой (промт КАРМАНА #1442): сессии, которой нет,
        # правкой кода не починить — она закрыта, повёрнута или архивирована.
        # Отказ **с подсказкой** (#1403): где искать вместо неё.
        live_ids = [str(s.get("session_id") or "") for s in live]
        if not live_ids:
            where = "нет"
        elif len(live_ids) <= 5:
            where = ", ".join(live_ids)
        else:
            # ⚠️ После сведения областей (07.12) в общем десктопе **тысячи**
            # живых сессий ⇒ перечислять их бессмысленно, говорим число.
            where = "%d (список — sessions.list)" % len(live_ids)
        raise code.Refusal(
            "сессия не найдена: %s — её уже нет в живых (закрыта, повёрнута или "
            "архивирована). Живые сессии области %s: %s. Полный список — "
            "sessions.list (id сессии берётся и по началу — проверь, что он полный)."
            % (session_id, area.get("slug") or "?", where))

    def cmd_sessions_list(self, args: dict[str, Any]) -> dict[str, Any]:
        area = self._area(str(args.get("slug") or ""))
        return {"slug": area["slug"],
                "sessions": state.session_verdicts(self.mods, area)}

    def cmd_sessions_read(self, args: dict[str, Any]) -> dict[str, Any]:
        area = self._area(str(args.get("slug") or ""))
        watcher = self.mods.get("sessionwatch")
        session_id = str(args.get("session_id") or "")
        if watcher is None:
            return {"error": "сторож сессий недоступен"}
        con = self.core.connect(self.core.area_db(area["dir"]))
        if not con:
            return {"error": "нет базы области"}
        try:
            sess = self._session(area, session_id)
            rows = self.core.rows(
                con, "select role, created_at_ms, data_json from local_runtime_message_rows "
                     "where session_id=? order by id desc limit ?",
                (sess["session_id"], int(args.get("last") or 20)))
            out = []
            for role, at, data in reversed(rows):
                try:
                    payload = json.loads(data or "{}")
                except ValueError:
                    continue
                text = (payload.get("msg_content") or "").strip()
                if not text:
                    continue
                out.append({"role": role, "at": at, "text": text[:2000]})
            return {"session_id": sess["session_id"], "title": sess["title"],
                    "messages": out}
        finally:
            con.close()

    def cmd_sessions_send(self, args: dict[str, Any]) -> dict[str, Any]:
        area = self._area(str(args.get("slug") or ""))
        watcher = self.mods.get("sessionwatch")
        if watcher is None:
            return {"error": "сторож сессий недоступен"}
        text = str(args.get("text") or "").strip()
        if not text:
            return {"error": "пустое сообщение"}
        sess = self._session(area, str(args.get("session_id") or ""))
        res = watcher.send_to_session(area, sess, text, background=False)
        self.core.log("Панель «МиниГен»: %s — сообщение в сессию %s" % (
            area["slug"], sess["session_id"][:12]))
        return state.jsonable(res)

    def cmd_sessions_close(self, args: dict[str, Any]) -> dict[str, Any]:
        area = self._area(str(args.get("slug") or ""))
        watcher = self.mods.get("sessionwatch")
        if watcher is None:
            return {"error": "сторож сессий недоступен"}
        sess = self._session(area, str(args.get("session_id") or ""))
        # ⚠️ Промт КАРМАНА #186: команда закрытия в одну сессию уходит ОДИН раз —
        # кто бы её ни послал (панель, сторож, карусель полос). `is_close=True` —
        # отметка в общей лекарке команд.
        res = watcher.send_to_session(area, sess, watcher.CLOSE_COMMAND, background=True,
                                      is_close=True)
        self.core.log("Панель «МиниГен»: %s — закрытие сессии %s" % (
            area["slug"], sess["session_id"][:12]))
        return state.jsonable(res)

    def cmd_sessions_rotate(self, args: dict[str, Any]) -> dict[str, Any]:
        area = self._area(str(args.get("slug") or ""))
        watcher = self.mods.get("sessionwatch")
        if watcher is None:
            return {"error": "сторож сессий недоступен"}
        sess = self._session(area, str(args.get("session_id") or ""))
        rep = watcher.rotate_session(area, sess)
        self.core.log("Панель «МиниГен»: %s — ротация сессии %s" % (
            area["slug"], sess["session_id"][:12]))
        return state.jsonable(rep)

    # ──────────────────────────────────────────── живой десктоп (#511)
    def cmd_desktop_discover(self, args: dict[str, Any]) -> dict[str, Any]:
        """Найти уже запущенный MiniMax Code: области, десктопы, сессии.

        ⚠️ Никакой настройки со стороны владельца: программа сама смотрит
        каталоги данных областей (`%USERPROFILE%\\.minimax-areas\\*`) и
        процессы MiniMax Code.
        """
        try:
            snap = desktop_mod.discover(self.mods,
                                        with_sessions=bool(args.get("sessions", True)))
        except Exception as exc:  # noqa: BLE001 — снимок не должен ронять окно
            return {"error": "живой десктоп не прочитан: %s" % exc}
        return state.jsonable(snap)

    def cmd_desktop_send(self, args: dict[str, Any]) -> dict[str, Any]:
        """Послать команду в живую сессию (десктопа владельца или свою).

        ⚠️ Отправка идёт **в фоне**: ждать её нельзя — мост обслуживает окно,
        а команда может уйти в рантайм на минуты. Окно спрашивает итог по
        `desktop.send_result`.
        """
        key = str(args.get("area") or args.get("slug") or "")
        session_id = str(args.get("session_id") or "")
        text = str(args.get("text") or "")
        force_closed = bool(args.get("force_closed"))
        token = uuid.uuid4().hex[:12]
        item: dict[str, Any] = {
            "token": token, "done": False, "ok": False,
            "why": "команда уходит в сессию…",
            "area": key, "session_id": session_id,
        }
        self._desktop_sends[token] = item

        def work() -> None:
            try:
                result = desktop_mod.send_command(self.mods, key, session_id, text,
                                                  force_closed=force_closed)
            except Exception as exc:  # noqa: BLE001 — сбой не должен ронять мост
                result = {"ok": False, "why": "команда не вышла: %s" % exc}
            item.update(result or {})
            item["done"] = True

        threading.Thread(target=work, daemon=True).start()
        return {"started": True, "token": token, "area": key,
                "session_id": session_id, "channel": desktop_mod.SEND_CHANNEL}

    def cmd_desktop_send_result(self, args: dict[str, Any]) -> dict[str, Any]:
        """Итог отправки в живую сессию (окно спрашивает по токену)."""
        token = str(args.get("token") or "")
        item = self._desktop_sends.get(token)
        if not item:
            return {"error": "не знаю такой отправки: %s" % token}
        return state.jsonable(item)

    def cmd_desktop_read(self, args: dict[str, Any]) -> dict[str, Any]:
        """Переписка живой сессии — по ключу области (и для области вне реестра)."""
        key = str(args.get("area") or args.get("slug") or "")
        session_id = str(args.get("session_id") or "")
        result = desktop_mod.read_messages(self.mods, key, session_id,
                                           int(args.get("last") or 50))
        return state.jsonable(result)

    def cmd_desktop_switch_account(self, args: dict[str, Any]) -> dict[str, Any]:
        """Сменить аккаунт MiniMax для области (пул токенов КАРМАНА)."""
        key = str(args.get("area") or args.get("slug") or "")
        result = desktop_mod.switch_account(self.mods, key)
        return state.jsonable(result)

    # ──────────────────────────────────────── решение о лечении сессии (#172)
    def cmd_treat_decision(self, args: dict[str, Any]) -> dict[str, Any]:
        """Решение о лечении сессии принимает **встроенная нейросеть** (промт #172).

        На вход — факты о ситуации (их собрал сторож сессий: вердикт, отчёт о
        выполнении, сжатие контекста, репозиторий/ветка/worktree нитки,
        параллельные сессии). На выход — **ровно одно** из трёх действий
        (`продолжать` / `завершать` / `новая_сессия`), текст инструкции
        обслуживаемому агенту и причина.

        ⚠️ Модель недоступна ⇒ честный отказ (`ok: false`): решение тогда
        принимает **правило-фолбэк** на стороне демона, и оно не требует
        завершать сессию без отчёта о выполнении.

        ⚠️ ПРОМТ КАРМАНА #184 (живая проверка 28.11): решателя зовут в двух
        формах — конверт `{"facts": …, "area": …}` (так шлёт демон и так ждёт
        локальный API) и сами факты. Раньше форма не совпадала с той, что
        ждал мост, и решение молча уходило в «нужны факты о ситуации» ⇒
        сторож всегда работал по правилу-фолбэку. Принимаем **обе** формы.
        """
        payload = args if isinstance(args, dict) else {}
        facts = payload.get("facts")
        if not isinstance(facts, dict) or not facts:
            # Форма «факты напрямую»: узнаём её по содержимому.
            if payload.get("verdict") or payload.get("has_report") is not None:
                facts = payload
            else:
                return {"ok": False, "why": "нужны факты о ситуации"}
        settings = state.read_settings()
        area_slug = str(payload.get("area") or settings.get("modelArea") or "minigen")
        model = str(payload.get("model") or settings.get("model") or "")
        self.core.refresh_env()
        try:
            result = self.agent.decide_treatment(facts, area_slug, model)
        except Exception as exc:  # noqa: BLE001 — модель/сеть не роняют программу
            return {"ok": False, "why": "решение не вышло: %s" % exc}
        return state.jsonable(result)

    def cmd_sessions_reset(self, args: dict[str, Any]) -> dict[str, Any]:
        """Сбросить сессию НА МЕСТЕ: правильно завершить → очистить → продолжить.

        Заказ владельца (24.11): не открывать новую сессию, а в этой же —
        сессия сама доходит до конца и печатает сводку, рантайм сжимает
        контекст, и та же сессия продолжает нитку.
        """
        area = self._area(str(args.get("slug") or ""))
        watcher = self.mods.get("sessionwatch")
        if watcher is None:
            return {"error": "сторож сессий недоступен"}
        sess = self._session(area, str(args.get("session_id") or ""))
        reset = getattr(watcher, "reset_session", None)
        if reset is None:
            return {"error": "сброс на месте в этой версии сторожа нет"}
        rep = reset(area, sess)
        if not rep.get("ok"):
            # откат на прежнее поведение — ротацию
            rep = watcher.rotate_session(area, sess)
            rep["fallback"] = "ротация"
        self.core.log("Панель «МиниГен»: %s — сброс сессии %s на месте: %s" % (
            area["slug"], sess["session_id"][:12], rep.get("why")))
        return state.jsonable(rep)

    # ──────────────────────────────────────────────────────────────── сеть
    def cmd_network_check(self, args: dict[str, Any]) -> dict[str, Any]:
        self.core.refresh_env()
        return state.jsonable(state.network_state(self.mods, probe=True))

    # ───────────────────────────────────────────────────────────── журнал
    def cmd_journal_read(self, args: dict[str, Any]) -> dict[str, Any]:
        lines = state.read_journal(
            self.mods,
            limit=int(args.get("limit") or 200),
            contains=str(args.get("contains") or ""),
            tag=str(args.get("tag") or ""),
            since=str(args.get("since") or ""))
        return {"lines": lines, "path": str(state.journal_path(self.mods))}

    def cmd_stats_summary(self, args: dict[str, Any]) -> dict[str, Any]:
        return state.jsonable(state.stats_summary(self.mods,
                                                  days=int(args.get("days") or 7)))

    # ──────────────────────────────────────────────────────── ящик отчётов
    def cmd_genes_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Гены пула: какие наработки есть у копий."""
        return {"genes": state.jsonable(genes_mod.list_genes())}

    def cmd_genes_read(self, args: dict[str, Any]) -> dict[str, Any]:
        """Один ген: манифест, заметка и diff."""
        return state.jsonable(genes_mod.read_gene(str(args.get("gene") or "")))

    def cmd_genes_publish(self, args: dict[str, Any]) -> dict[str, Any]:
        """Опубликовать свою наработку в пул (уходит в общий репозиторий)."""
        return state.jsonable(genes_mod.publish(
            title=str(args.get("title") or ""),
            summary=str(args.get("summary") or ""),
            notes=str(args.get("notes") or "")))

    def cmd_genes_publish_update(self, args: dict[str, Any]) -> dict[str, Any]:
        """Опубликовать **обновление программы** как ген (обмен по модели бактерий).

        ⚠️ Заказ владельца 29.11: копии живут отдельно, а обновления приходят
        **генами** — как бактерии берут друг у друга плазмиды. Ген несёт цель
        (коммит программы), а берущая копия пересчитывает патч под свою базу.
        """
        return state.jsonable(genes_mod.publish_update(
            title=str(args.get("title") or ""),
            notes=str(args.get("notes") or ""),
            from_commit=str(args.get("from_commit") or "")))

    def cmd_genes_adopt(self, args: dict[str, Any]) -> dict[str, Any]:
        """Внедрить чужой ген: ветка → проверки → PR (решение за владельцем).

        ⚠️ Ген, трогающий внешний вид, без `allow_appearance` не внедряется
        (промт КАРМАНА #187): вид программы по умолчанию не меняется.
        """
        allow = args.get("allow_appearance")
        return state.jsonable(genes_mod.adopt(
            gene=str(args.get("gene") or ""),
            title=str(args.get("title") or ""),
            allow_appearance=bool(allow)))

    def cmd_genes_suggest(self, args: dict[str, Any]) -> dict[str, Any]:
        """Чужие наработки, которые стоит посмотреть (с причиной совпадения)."""
        return state.jsonable(genes_mod.suggestions())

    def cmd_genes_export(self, args: dict[str, Any]) -> dict[str, Any]:
        """Выгрузить наработки в папку (обмен вручную, без сети)."""
        return state.jsonable(genes_mod.export_pool(str(args.get("path") or "")))

    def cmd_genes_import(self, args: dict[str, Any]) -> dict[str, Any]:
        """Внести наработки из выгруженной папки (обмен вручную, без сети)."""
        return state.jsonable(genes_mod.import_pool(str(args.get("path") or "")))

    def cmd_genes_rollback(self, args: dict[str, Any]) -> dict[str, Any]:
        """Откатить внедрённый ген: вернуть состояние «как было» (#187).

        ⚠️ Откат меняет код программы ⇒ только после подтверждения владельца
        (окно спрашивает само).
        """
        return state.jsonable(genes_mod.rollback(str(args.get("gene") or "")))

    def cmd_genes_rate(self, args: dict[str, Any]) -> dict[str, Any]:
        """Оценка гену от 1 до 10 (звёздочки) — от любой копии (#187)."""
        score = args.get("score")
        try:
            value = int(score)
        except (TypeError, ValueError):
            value = 0
        return state.jsonable(genes_mod.rate(str(args.get("gene") or ""), value))

    def cmd_genes_dismiss(self, args: dict[str, Any]) -> dict[str, Any]:
        """Пометить ген «не ставить» (или снять пометку) — #187."""
        on = args.get("on")
        return state.jsonable(genes_mod.dismiss(
            str(args.get("gene") or ""),
            on=True if on is None else bool(on),
            reason=str(args.get("reason") or "")))

    def cmd_copy_first_run(self, args: dict[str, Any]) -> dict[str, Any]:
        """Первый запуск: спрашивали ли про регистрацию папки копии."""
        return state.jsonable({"first_run": copy_mod.first_run_state(),
                               "offer": copy_mod.offer(),
                               "mode": copy_mod.mode(),
                               "mode_label": copy_mod.mode_label(),
                               "exchange": copy_mod.exchange_state()})

    def cmd_copy_answer(self, args: dict[str, Any]) -> dict[str, Any]:
        """Ответ на вопрос первого запуска (согласиться или отказаться).

        Опасное действие: согласие означает запись в репозиторий программы —
        только после подтверждения владельца.
        """
        return state.jsonable(copy_mod.answer_first_run(
            agree=bool(args.get("agree")),
            wanted_mode=str(args.get("mode") or "")))

    def cmd_copy_mode(self, args: dict[str, Any]) -> dict[str, Any]:
        """Сменить режим копии (свой репозиторий / общий репозиторий / локально)."""
        return state.jsonable(copy_mod.set_mode(str(args.get("mode") or "")))

    # ──────────────────────────────────────────────────────── токен копии

    def cmd_copy_token_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Токен копии: есть ли, где лежит, отпечаток, привязка к папке."""
        return state.jsonable(token_mod.status())

    def cmd_copy_token_request(self, args: dict[str, Any]) -> dict[str, Any]:
        """Заявка на токен — в раздел КАРМАНА (владелец её увидит)."""
        return state.jsonable(token_mod.publish_request(
            section=str(args.get("section") or token_mod.REQUESTS_SECTION),
            name=str(args.get("name") or "")))

    def cmd_copy_token_requests(self, args: dict[str, Any]) -> dict[str, Any]:
        """Заявки на токен, которые пришли в раздел (с пометкой «свой/чужой»)."""
        return {"requests": state.jsonable(token_mod.requests(
            section=str(args.get("section") or token_mod.REQUESTS_SECTION)))}

    def cmd_copy_token_issue(self, args: dict[str, Any]) -> dict[str, Any]:
        """Выпустить токен копии (действие владельца).

        ⚠️ Значение токена возвращается **один раз** — владелец отдаёт его
        копии. В отчёты и журнал значение не попадает: отчёт пишет только
        «команда: ок».
        """
        return state.jsonable(token_mod.issue(
            instance_id=str(args.get("instance_id") or ""),
            folder=str(args.get("folder") or ""),
            name=str(args.get("name") or "")))

    def cmd_copy_token_set(self, args: dict[str, Any]) -> dict[str, Any]:
        """Сохранить токен, полученный от владельца, и проверить привязку.

        ⚠️ Вставляется **код из выпуска**: `секрет.доказательство`. Доказательство
        едет вместе с секретом, иначе копия не сможет подтвердить свою папку.
        Значение в отчёт и в журнал не попадает: отчёт пишет только «ок».
        """
        return state.jsonable(token_mod.set_token(
            value=str(args.get("token") or ""),
            instance_id=str(args.get("instance_id") or ""),
            folder=str(args.get("folder") or ""),
            proof=str(args.get("proof") or ""),
            issued_at=int(args.get("issued_at") or 0)))

    def cmd_copy_token_check(self, args: dict[str, Any]) -> dict[str, Any]:
        """Проверить доступ: токен выдан под эту папку (или нет)."""
        return state.jsonable(token_mod.verify(
            folder=str(args.get("folder") or ""),
            instance_id=str(args.get("instance_id") or "")))

    def cmd_copy_token_trust(self, args: dict[str, Any]) -> dict[str, Any]:
        """Закрепить копию (TOFU): её отпечаток подписи запоминается."""
        return state.jsonable(token_mod.trust(
            instance_id=str(args.get("instance_id") or ""),
            key_id=str(args.get("key_id") or "")))

    def cmd_clone_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Свой клон копии: где он, какие репозитории, что в родословной."""
        return state.jsonable(clone_mod.status())

    def cmd_clone_setup(self, args: dict[str, Any]) -> dict[str, Any]:
        """Завести копию: папку в общем репозитории (дефолт) или свой репозиторий.

        Опасное действие: создаёт репозитории в аккаунте владельца — только
        после подтверждения.
        """
        mode = str(args.get("mode") or "shared").strip() or "shared"
        if mode not in copy_mod.MODES:
            return {"ok": False, "error": "неизвестный режим: %s" % mode}
        return state.jsonable(clone_mod.setup(
            upstream=str(args.get("upstream") or clone_mod.DEFAULT_UPSTREAM),
            pool=str(args.get("pool") or clone_mod.DEFAULT_POOL),
            private=bool(args.get("private", True)),
            mode=mode))

    def cmd_clone_sync(self, args: dict[str, Any]) -> dict[str, Any]:
        """Обновить клон и пул (fast-forward, локальные правки не трогаем)."""
        return state.jsonable(clone_mod.sync())

    def cmd_lineage_show(self, args: dict[str, Any]) -> dict[str, Any]:
        """Родословная этой копии: кто она, от какой версии форк, что приняла."""
        return {"lineage": lineage.genealogy()}

    def cmd_map_show(self, args: dict[str, Any]) -> dict[str, Any]:
        """Карта паутины: копии, гены и связи между ними (из пула)."""
        return state.jsonable(map_mod.build())

    # ─────────────────────────────────────────────────────── обновление
    def cmd_update_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Состояние обновления: что установлено, что в репозитории, идёт ли."""
        return state.jsonable(update_mod.status())

    def cmd_update_check(self, args: dict[str, Any]) -> dict[str, Any]:
        """Проверить, есть ли новая версия (с походом на сервер)."""
        return state.jsonable(update_mod.check())

    def cmd_update_start(self, args: dict[str, Any]) -> dict[str, Any]:
        """Обновить программу: исходники → сборка → раскатка (в фоне)."""
        return state.jsonable(update_mod.start())

    def cmd_reports_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Отчёты сторожей и инструментов: что сделали и где ошиблись."""
        items = self._reports(
            limit=int(args.get("limit") or 50),
            level=str(args.get("level") or ""),
            since_ms=int(args.get("since") or 0))
        path = str(getattr(self.core, "REPORTS", ""))
        return {"reports": items, "path": path}

    def cmd_errors_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Свои критические ошибки: по отпечатку — когда уходила, в работе ли.

        ⚠️ Промт КАРМАНА #185, п. 4: «по отпечатку ошибки видно, когда она
        последний раз уходила и что она в работе; через полчаса окно открывается
        снова». Здесь — ровно это.
        """
        try:
            items = errors_mod.view()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        out = []
        for item in items:
            row = dict(item)
            row["last_sent"] = self._fmt_ms(int(item.get("last_sent_ms") or 0))
            row["unblock_at"] = self._fmt_ms(int(item.get("unblock_ms") or 0))
            out.append(row)
        return {"ok": True, "errors": out, "window_min": 30}

    def _reports(self, limit: int = 50, level: str = "",
                 since_ms: int = 0) -> list[dict[str, Any]]:
        """Прочитать отчёты (ядро на машине может быть старее программы)."""
        reader = getattr(self.core, "reports", None)
        if reader is None:
            return []
        try:
            return list(reader(limit=limit, level=level, since_ms=since_ms) or [])
        except Exception:  # noqa: BLE001
            return []

    def _unread_reports(self, limit: int = 25) -> str:
        """Свежие отчёты — подклас в чат (заказ владельца 24.11).

        Нейросеть «Управляющий» сама узнаёт, что сторож и инструменты
        сделали, пока её не спрашивали.

        ⚠️ Промт КАРМАНА #185: сбои самой программы в эту ленту **не попадают**
        — они уходят отдельной задачей (`_program_tasks`). Иначе ошибка была бы
        «просто строчкой в ленте отчётов», а не задачей на правку кода.
        """
        seen = 0
        try:
            if REPORTS_SEEN.is_file():
                seen = int(json.loads(REPORTS_SEEN.read_text(encoding="utf-8"))
                           .get("ts") or 0)
        except (OSError, ValueError, AttributeError):
            seen = 0
        items = self._reports(limit=limit, since_ms=seen)
        if not items:
            return ""
        newest = max(int(i.get("ts") or 0) for i in items)
        try:
            REPORTS_SEEN.parent.mkdir(parents=True, exist_ok=True)
            REPORTS_SEEN.write_text(json.dumps({"ts": newest}), encoding="utf-8")
        except OSError:
            pass
        lines = []
        for item in reversed(items):       # от старых к новым — как в журнале
            if errors_mod.is_crash(item):
                continue                   # сбой программы — это задача
            # Время — по Москве (заказ владельца 24.11): одна зона на всю
            # программу, а не зона машины.
            stamp = self.core.fmt_ms(int(item.get("ts") or 0))
            kind = str(item.get("kind") or "log")
            level = str(item.get("level") or "info")
            lines.append("[%s] %s/%s: %s" % (stamp, kind, level,
                                             str(item.get("text") or "")))
        if not lines:
            return ""
        return ("Отчёты программы с прошлого раза (сторож и инструменты):\n"
                + "\n".join(lines))

    def _fmt_ms(self, ms: int) -> str:
        """Время по Москве (у ядра `fmt_ms`) — для задач и состояния ошибок."""
        try:
            return self.core.fmt_ms(int(ms or 0))
        except Exception:  # noqa: BLE001
            return str(int(ms or 0))

    def _program_tasks(self, limit: int = 200) -> str:
        """Свои критические ошибки — **задача** в чат «Управляющего» (#185).

        Что тут происходит:

        - берём из «ящика отчётов» только сбои (вид `crash`, уровень `error`) —
          сетевые сбои, отказ вендора и чужие машины сюда не попадают
          (порог «критической» ошибки, п. 6 промта);
        - по отпечатку решаем, уходит ли ошибка **сейчас**: та же ошибка в
          полчасовом окне не уходит второй раз, другая — уходит сразу;
        - задача называет **источник**: «ошибка программы МиниГен» (чинить код
          и обновлять программу) либо «вывод сессии агента» (ответить агенту
          или управлять им).

        ⚠️ Смотрим **глубже**, чем лента отчётов (25 записей): сбой мог
        оттеснить обычные отчёты, а задачу пропустить нельзя. Старые записи
        отсекаются по отпечатку (уже уходили) — файл состояния при этом не
        переписывается.
        """
        try:
            records = [rec for rec in self._reports(limit=limit)
                       if errors_mod.is_crash(rec)]
        except Exception:  # noqa: BLE001
            return ""
        tasks: list[dict[str, Any]] = []
        blocked: list[dict[str, Any]] = []
        for rec in records:
            try:
                res = errors_mod.claim(rec)
            except Exception:  # noqa: BLE001
                continue
            if res.get("allowed"):
                tasks.append(res)
            elif res.get("repeat"):
                blocked.append(res)
        if not tasks and not blocked:
            return ""
        try:
            return errors_mod.render(tasks, blocked, self._fmt_ms)
        except Exception:  # noqa: BLE001
            return ""

    # ────────────────────────── сбои программы → корзина промтов КАРМАНА
    #
    # Заказ владельца (02.12.2026): «сбои минигена тоже пусть в его раздел
    # промтов уходит в корзину промтов в кармане». Механика — та же, что у
    # проекта «Матрица РМЗ»: программа **сама** кладёт запись в раздел
    # промтов КАРМАНА (`POST /api/prompts`), а секрет канала читает из своей
    # комнаты — владелец ничего руками не копирует.
    #
    # ⚠️ Раздел — **области программы** из реестра (`biblio`), а не «на глаз»:
    # запись в чужой раздел (или вовсе без раздела) ушла бы мимо.

    def _basket_section(self) -> str:
        """Раздел КАРМАНА для сбоев программы: раздел её области."""
        slug = ""
        try:
            slug = str((state.read_settings() or {}).get("modelArea") or "").strip()
        except Exception:  # noqa: BLE001 — настройки не прочитались — запасной путь
            slug = ""
        try:
            areas = self.core.areas() or []
        except Exception:  # noqa: BLE001
            areas = []
        for area in areas:
            item = area or {}
            if str(item.get("slug") or "") == slug:
                name = str(item.get("karman") or "").strip()
                if name:
                    return name
        return errors_mod.DEFAULT_BASKET_SECTION

    def start_basket_sweep(self, every: float = BASKET_SWEEP_S) -> None:
        """Фоновый проход: новые сбои программы → корзина промтов КАРМАНА.

        ⚠️ Проход **один** на машину: кто взял блокировку — тот и относит
        сбои (окно или фоновый режим), второй молчит — иначе одно событие
        ушло бы в корзину дважды.

        ⚠️ Канал не настроен — это **не** сбой программы: проход ждёт и
        пробует снова (пауза между неудачами — в `minigen_errors`).
        """
        if self._basket_thread is not None:
            return
        try:
            lock = errors_mod.basket_lock()
        except Exception:  # noqa: BLE001 — без блокировки лучше молчать, чем дублить
            lock = None
        if lock is not None and not lock.acquire():
            try:
                self.core.log("Панель «МиниГен»: сбои в корзину относит другой "
                              "экземпляр программы — этот молчит")
            except Exception:  # noqa: BLE001
                pass
            return
        self._basket_lock = lock
        self._basket_thread = threading.Thread(
            target=self._basket_loop, args=(self._basket_stop, every), daemon=True)
        self._basket_thread.start()

    def _basket_loop(self, stop: threading.Event, every: float) -> None:
        """Цикл проходов корзины: раз в `every` секунд."""
        while not stop.wait(max(5.0, float(every))):
            try:
                self.sweep_basket_once()
            except Exception as exc:  # noqa: BLE001 — проход не должен ронять программу
                try:
                    self.core.log("Панель «МиниГен»: корзина промтов не прочитана: %s"
                                  % exc)
                except Exception:  # noqa: BLE001
                    pass

    def sweep_basket_once(self) -> dict[str, Any]:
        """Один проход: сбои программы → корзина промтов КАРМАНА."""
        section = self._basket_section()
        records = self._reports(limit=200)
        res = errors_mod.sweep_basket(karman_mod, section, records, self._fmt_ms)
        if res.get("published") or res.get("errors"):
            try:
                self.core.log("Панель «МиниГен»: сбои в корзину промтов (%s): ушло %d, "
                              "ошибок %d" % (section, int(res.get("published") or 0),
                                             int(res.get("errors") or 0)))
            except Exception:  # noqa: BLE001
                pass
        return res

    # ─────────────────────── корзины разделов машины: что пришло (видимость)
    #
    # Заказ владельца (02.12.2026): «я ничего этого не вижу и не в курне, что
    # это работает» — после того, как критические события клиентов «Матрицы
    # РМЗ» пошли в корзину промтов раздела, а полосы взяли их в работу.
    #
    # ⚠️ Разделы — **машины**, а не круга: «Матрица РМЗ» в круге флота не
    # значит (живой случай 02.12: корзина жила и наполнялась, а программа её
    # не читала — владелец не видел ничего).

    def _basket_sections(self) -> list[str]:
        """Разделы промтов, которые есть на машине."""
        try:
            areas = self.core.areas() or []
        except Exception:  # noqa: BLE001 — реестр не прочитан — покажем пустоту
            areas = []
        return baskets_mod.sections_of_machine(areas)

    def _read_baskets(self, sections: list[str]) -> dict[str, Any]:
        """Прочитать корзины разделов (канал промтов КАРМАНА)."""
        return fleet_prompts_mod.read_basket(sections)

    def cmd_baskets_snapshot(self, args: dict[str, Any]) -> dict[str, Any]:
        """Корзины разделов машины: что в них лежит и что нового."""
        sections = self._basket_sections()
        try:
            res = baskets_mod.watch(self._read_baskets, sections)
        except Exception as exc:  # noqa: BLE001 — мост отвечает фактом
            return {"ok": False, "error": str(exc), "sections": [],
                    "new_total": 0}
        return {"ok": True, "sections": res.get("sections") or [],
                "new_total": int(res.get("new_total") or 0),
                "sections_count": len(sections)}

    def start_baskets_watch(self, every: float = BASKET_WATCH_S) -> None:
        """Фоновый проход: новые записи в корзинах → в журнал программы.

        ⚠️ Без этого владелец узнавал бы о приходе записи только если сам
        откроет вкладку (живой случай 02.12: «я ничего не вижу»).
        """
        if self._basket_watch_thread is not None:
            return
        self._basket_watch_thread = threading.Thread(
            target=self._basket_watch_loop,
            args=(self._basket_watch_stop, every), daemon=True)
        self._basket_watch_thread.start()

    def _basket_watch_loop(self, stop: threading.Event, every: float) -> None:
        """Цикл наблюдения за корзинами: раз в `every` секунд."""
        while not stop.wait(max(5.0, float(every))):
            try:
                self.baskets_watch_once()
            except Exception as exc:  # noqa: BLE001 — проход не должен ронять программу
                try:
                    self.core.log("Панель «МиниГен»: корзины не прочитаны: %s" % exc)
                except Exception:  # noqa: BLE001
                    pass

    def baskets_watch_once(self) -> dict[str, Any]:
        """Один проход наблюдения: объявить владельцу о новых записях."""
        sections = self._basket_sections()
        res = baskets_mod.watch(self._read_baskets, sections)
        text = baskets_mod.render_alerts(res.get("new") or [])
        if text:
            try:
                self.core.log("Панель «МиниГен»: %s" % text)
                self.core.report("info", "prompts", text)
            except Exception:  # noqa: BLE001 — журнал не главное
                pass
        return res

    # ─────────────────────────────────────────────────────────── настройки
    def cmd_settings_get(self, args: dict[str, Any]) -> dict[str, Any]:
        return state.read_settings()

    def cmd_settings_set(self, args: dict[str, Any]) -> dict[str, Any]:
        return state.write_settings(args or {})

    # ───────────────────────────────── локальная база «МиниГена» (промт #92)
    def cmd_db_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Где лежит локальная база, какая в ней схема и сколько записей."""
        try:
            return state.jsonable(minigen_db.status())
        except Exception as exc:  # noqa: BLE001 — мост отвечает фактом
            return {"ok": False, "error": str(exc)}

    def cmd_db_records(self, args: dict[str, Any]) -> dict[str, Any]:
        """Записи базы (по виду или все) — для отчёта и проверок."""
        kind = str(args.get("kind") or "")
        try:
            limit = int(args.get("limit") or 200)
        except (TypeError, ValueError):
            limit = 200
        con = minigen_db.connect()
        try:
            records = minigen_db.list_records(con, kind=kind or None, limit=limit)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        finally:
            con.close()
        return {"ok": True, "records": state.jsonable(records),
                "count": len(records)}

    def cmd_db_export(self, args: dict[str, Any]) -> dict[str, Any]:
        """Выгрузить базу в один файл — его можно унести на другой компьютер."""
        path = str(args.get("path") or "")
        try:
            return state.jsonable(minigen_db.export_db(path or None))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    def cmd_db_inspect(self, args: dict[str, Any]) -> dict[str, Any]:
        """Разбор файла выгрузки: что перенесётся, что спросить у оператора.

        Ничего не меняет — только план и вопросы. Это и есть «помощник
        импорта»: он спрашивает, **куда и как** переносить спорные данные.
        """
        path = str(args.get("path") or "")
        if not path:
            return {"ok": False, "error": "не указан файл выгрузки"}
        try:
            plan = minigen_db.plan_import(path)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        plan.pop("_body", None)          # тело файла наружу не отдаём
        return state.jsonable(plan)

    def cmd_db_import(self, args: dict[str, Any]) -> dict[str, Any]:
        """Импортировать базу из файла (решения оператора — по конфликтам).

        ⚠️ Конфликт без решения оператора **не трогается**: молчаливых
        перезаписей нет.
        """
        path = str(args.get("path") or "")
        if not path:
            return {"ok": False, "error": "не указан файл выгрузки"}
        decisions = args.get("decisions")
        if not isinstance(decisions, dict):
            decisions = {}
        try:
            report = minigen_db.apply_import(path, decisions)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        report.pop("_body", None)
        return state.jsonable(report)

    def cmd_daemons_status(self, args: dict[str, Any]) -> dict[str, Any]:
        return state.jsonable(state.daemons_status(self.mods))

    # ──────────────────────────────────────────────────────────────── чат
    # ──────────────────────────────────────────── чаты: и «Управляющий», и агентские
    #
    # ⚠️ **Ключ чата**: пустой — «Управляющий» (как было); `agent:<слаг>` —
    # агент, запущенный **внутри** «МиниГена» (заказ владельца 28.11:
    # «пусть при запуске агента создаётся окно в МиниГене, вкладка с
    # названием агента и в ней чат с агентом»).
    #
    # У каждого агента — своя переписка, своё ожидающее подтверждение и своя
    # сессия: **один агент — одна сессия** (параллельная работа — ещё один
    # агент, заказ владельца).

    def _chat_state(self, key: str = "") -> dict[str, Any]:
        """Состояние чата по ключу (агентский создаётся на лету)."""
        if not key:
            return {"key": "", "agent": self.agent, "history": self.chat_history,
                    "area": str(state.read_settings().get("modelArea") or "minigen"),
                    "repo": "",
                    "pending_from_disk": getattr(self, "_pending_from_disk", False)}
        chats = getattr(self, "chats", None)
        if chats is None:
            chats = {}
            self.chats = chats
        chat = chats.get(key)
        if chat is None:
            chat = self._new_chat(key)
            chats[key] = chat
        return chat

    def _new_chat(self, key: str) -> dict[str, Any]:
        """Новый агентский чат: свой агент, своя переписка, свой промпт."""
        meta = agent_chats.get(key) or {}
        area = self._agent_area(str(meta.get("area") or ""))
        repo = str(meta.get("repo") or "")
        # ⚠️ Запись реестра могла быть **вычищена** (мёртвая нитка — её
        # убирает `prune`). Тогда область и репозиторий агента берём **из
        # реестра агентов**: иначе чат пошёл бы в область программы и получил
        # чужой вход ⇒ «вендор ответил 401» (живой случай 04.12).
        if not meta and not agent_chats.is_foreign(key):
            slug = agent_chats.slug_of(key)
            for item in agents_mod.list_agents():
                if str(item.get("slug") or "") != slug:
                    continue
                repo_slug = str(item.get("repo") or "")
                repo = repo or (str(agents_mod.work_repo_path(repo_slug))
                                if repo_slug else "")
                area = self._agent_area(agents_mod.area_slug(item) or slug)
                # Запись возвращаем: без неё область выпадает из-под лечащего,
                # и вход протухает (лечащий лечит то, что видно по реестру).
                agent_chats.add(slug, title=str(item.get("title") or slug),
                                area=area, repo=repo, mode=agent_chats.MODE_TAB)
                meta = agent_chats.get(key) or {}
                break
        # ⚠️ Состояние чата — **словарь**: флаг остановки живёт в нём, а не в
        # мосте. Так перезапуск нитки (новый чат) не «оживляет» ход старого,
        # который ещё не успел заметить остановку (живой случай 04.12).
        chat: dict[str, Any] = {
            "key": key, "stopped": False,
            # ⚠️ `busy` — **идёт ли сейчас ход**: область занята агентом, пока
            # ход идёт. Открытая, но отработавшая вкладка область не занимает
            # (живой случай 04.12: круг не мог поднять нитку ни в одной области
            # — «в области X уже идёт нитка», 23 задания из 24 упали).
            "busy": False,
            # ⚠️ История агента — **память модели** (`{role, content}`), а не
            # видимая переписка (`{role, text}`): вендор на реплику без
            # `content` отвечает 400 «no sources available, the input json
            # is empty (2013)» ⇒ ход умирал, а владелец видел только ошибку
            # (живой случай 30.11, чат агента «Идеи»). Служебные реплики
            # («system») в модель не идут — их видит владелец, не модель.
            "history": chat_store.agent_history(chat_store.load(key)),
            "area": area, "repo": repo,
            "pending_from_disk": False,
        }
        chat["agent"] = Agent(
            self._chat_dispatch(key), tools.TOOLS,
            token_provider=self._area_token,
            settings_provider=state.read_settings,
            # ⚠️ Конституция агента — **в момент вызова**, а не при
            # создании чата: чат мог быть заведён раньше, чем агента
            # запустили (тогда репозиторий был неизвестен ⇒ чат
            # отвечал голосом Управляющего «МиниГена»).
            system_provider=lambda: self._agent_system(
                str((agent_chats.get(key) or {}).get("repo") or "")),
            # ⚠️ Закрыл владелец нитку — ход обрывается (живой случай 04.12:
            # закрытая нитка продолжала жечь очки десятки секунд).
            stop_check=lambda: bool(chat.get("stopped")),
            # ⚠️ Протухший вход области — обновляем и повторяем запрос (живой
            # случай 04.12: шесть чатов закончились «вендор ответил 401:
            # invalid access token» и висели на полпути).
            refresh_provider=lambda: self._refresh_area_entry(
                str(chat.get("area") or "")))
        return chat

    def _refresh_area_entry(self, area_slug: str) -> bool:
        """Вход области протух — взять новый (механика одна: переключатель).

        ⚠️ Новый вход берёт **тот же** переключатель, что и лечащий
        (`minimax-switch.py pull`), — агент не изобретает свой путь.

        ⚠️ Кулдаун на область: без него шесть чатов подряд (живой случай
        04.12) выжгли бы у Кармана шесть аккаунтов на один и тот же
        протухший вход.
        """
        slug = str(area_slug or "").strip()
        if not slug:
            return False
        now = time.time()
        last = float(self._entry_refreshed.get(slug) or 0)
        if now - last < ENTRY_REFRESH_COOLDOWN_S:
            return False
        self._entry_refreshed[slug] = now
        try:
            result = desktop_mod.switch_account(self.mods, slug)
        except Exception as exc:  # noqa: BLE001 — вход не обновился
            try:
                self.core.log("Панель «МиниГен»: вход области %s не обновился: %s"
                              % (slug, exc))
            except Exception:  # noqa: BLE001 — журнал не главное
                pass
            return False
        ok = bool((result or {}).get("ok"))
        if ok:
            try:
                self.core.log("Панель «МиниГен»: вход области %s обновлён — "
                              "чат продолжает работу" % slug)
            except Exception:  # noqa: BLE001 — журнал не главное
                pass
        return ok

    def _agent_area(self, area: str) -> str:
        """Область агента — его; нет своей на этой машине — область программы.

        ⚠️ Честно: у агента должен быть **свой** вход (его аккаунт и его
        очки). Если своей области на этой машине нет — работа идёт на
        аккаунте программы, и окно это показывает.
        """
        if area:
            try:
                if state.area_by_slug(self.mods, area):
                    return area
            except Exception:  # noqa: BLE001 — область не нашлась ⇒ программная
                pass
        return str(state.read_settings().get("modelArea") or "minigen")

    def _agent_system(self, repo: str) -> str:
        """Системный промпт агента — его **конституция** (`AGENTS.md`).

        ⚠️ Заказ владельца 28.11: «чат с агентом» — значит с его
        собственным характером и правилами, а не с характером программы.
        """
        text = ""
        if repo:
            try:
                text = (Path(repo) / "AGENTS.md").read_text(encoding="utf-8")
            except OSError:
                text = ""
        if not text.strip():
            return agent_mod.system_prompt()
        return ("Ты — агент программы «МиниГен». Твоя конституция — ниже; "
                "она главнее описания устройства программы.\n\n"
                "Твоё рабочее место: %s\n\n%s" % (repo or "не указано", text))

    def _chat_dispatch(self, key: str):
        """Команды агента: код — в его репозитории."""
        def dispatch(cmd: str, args: dict[str, Any]) -> Any:
            return self._dispatch_chat(key, cmd, args)
        return dispatch

    def _dispatch_chat(self, key: str, cmd: str,
                       args: dict[str, Any]) -> Any:
        """Исполнение команды от имени агента.

        ⚠️ Команды `code.*` идут **в репозиторий агента**: агент правит
        свой проект, а не программу (заказ владельца 28.11: каждый
        работает со своим).
        """
        if not cmd.startswith("code."):
            return self.dispatch(cmd, args)
        chat = self.chats.get(key) or {}
        repo = str(chat.get("repo") or "")
        if not repo:
            return self.dispatch(cmd, args)
        try:
            with code.workspace(Path(repo)):
                return self.dispatch(cmd, args)
        except Exception:  # noqa: BLE001 — чужой репозиторий не должен ронять ход
            return self.dispatch(cmd, args)

    def cmd_chat_send(self, args: dict[str, Any]) -> dict[str, Any]:
        text = str(args.get("text") or "").strip()
        attachments = [item for item in (args.get("attachments") or [])
                       if isinstance(item, dict)]
        if not text and not attachments:
            return {"status": "error", "error": "пустой запрос"}
        key = str(args.get("chat") or "")
        chat = self._chat_state(key)
        settings = state.read_settings()
        area_slug = str(args.get("area") or chat.get("area")
                        or settings.get("modelArea") or "minigen")
        model = str(args.get("model") or settings.get("model") or "")
        # Прокси-переменные живут в реестре, а процесс мог устареть ⇒ перечитываем
        # их перед запросом (иначе модель «недоступна» при живом интернете).
        self.core.refresh_env()
        # Файлы оператора читает мост (окно на диск не ходит). Содержимое уходит
        # в контекст хода **блоками** — документ текстом, картинка картинкой
        # (промт #90).
        blocks, notes, council_note = self._read_attachments(attachments)
        # ⚠️ Промт КАРМАНА #185: свои критические ошибки — это **задача**, а не
        # строчка в ленте отчётов. Она видна в чате (реплика «system» перед
        # репликой владельца) и уходит в ход отдельным блоком.
        tasks = self._program_tasks()
        if tasks:
            chat_store.append({"role": "system", "text": tasks}, key)
        # Реплика владельца — в историю сразу: даже если модель недоступна,
        # вопрос остаётся в переписке (промт #129).
        chat_store.append({"role": "user", "text": text, "attachments": notes}, key)
        # Свежие отчёты программы — в контекст хода (заказ владельца 24.11):
        # нейросеть знает, что сторож и инструменты сделали, пока её не
        # спрашивали. ⚠️ Это **подсказка хода**, а не реплика: отчёты сторожей
        # в историю переписки не попадают (промт #129).
        feed = self._unread_reports()
        # Задача по сбою программы идёт **первой** — она важнее ленты отчётов.
        note = "\n\n".join([part for part in (tasks, feed) if part]).strip()
        # Если оператор приложил файлы, но ничего не написал, модели надо
        # сказать, что делать: без текста задача пустая.
        task = text or self._attachment_task(notes)
        agent = chat["agent"]
        # ⚠️ Пока идёт ход — область **занята** этим агентом (круг в неё
        # вторую нитку не поднимает). Ход кончился — область освободилась:
        # отработавшая вкладка не должна держать область (живой случай 04.12).
        # «confirm» — агент ждёт владельца: дерево он не трогает ⇒ тоже
        # свободно.
        chat["busy"] = True
        try:
            result = agent.ask(list(chat["history"]), task, area_slug,
                               model, note=note, blocks=blocks,
                               council_note=council_note)
        except ModelUnavailable as exc:
            chat_store.append({"role": "system", "text": str(exc)}, key)
            return {"status": "unavailable", "error": str(exc),
                    "text": "", "calls": []}
        finally:
            chat["busy"] = False
        # ⚠️ Итог хода помним: окно показывает «не закончено» (ход упился в
        # лимит шагов), а не «сделано» (живой случай 04.12 — работа висела
        # на полпути, а выглядела завершённой).
        chat["last_status"] = str(result.get("status") or "")
        if result.get("status") == "done":
            chat["history"] = self._trim_history(result.get("history") or [])
            if not key:
                # ⚠️ Память «Управляющего» — **та же история**:
                # `_chat_state("")` отдаёт временный словарь, поэтому без этой
                # строки модель в своей сессии не видела собственных прежних
                # ходов (видимая переписка при этом полная — найдено при разборе
                # чата агента, живой случай 30.11).
                self.chat_history = chat["history"]
        self._save_pending(key)
        return state.jsonable(self._remember_reply(result, key))

    def _save_pending(self, key: str = "") -> None:
        """Ожидающее подтверждение — на диск (переживает перезапуск окна).

        ⚠️ Пишем после **каждого** хода чата: подтверждение может появиться,
        исчезнуть или смениться (опасных вызовов в ходе может быть несколько —
        они подтверждаются по одному). Пустое ожидание ⇒ файл стирается.

        ⚠️ У каждого чата **свой** файл (заказ владельца 28.11): вопрос
        агента не должен путаться с вопросом «Управляющего» — и вопрос
        закрытого чата должен дождаться ответа.
        """
        chat = self._chat_state(key)
        agent = chat["agent"]
        snapshot = agent.pending_snapshot()
        chat["pending_from_disk"] = False
        if key:
            self._pending_from_disk = False
        if snapshot is None:
            pending_store.clear(key)
            return
        if not pending_store.save(snapshot, key):
            # Честно: подтверждение не переживёт перезапуск — говорим в журнал.
            self.core.log("ЧАТ: ожидающее подтверждение не сохранено на диск "
                          "(ход велик) — после перезапуска окна его не будет")

    @staticmethod
    def _attachment_task(notes: list[dict[str, Any]]) -> str:
        """Что сказать модели, когда оператор приложил файлы, но не написал."""
        names = ", ".join(str(note.get("name") or "") for note in notes
                          if note.get("name"))
        return ("Оператор приложил файл(ы) к чату: %s. "
                "Посмотри их и ответь по делу." % names) if names else \
            "Оператор приложил файл(ы) к чату. Посмотри их и ответь по делу."

    @staticmethod
    def _read_attachments(attachments: list[dict[str, Any]]
                          ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        """Файлы оператора → блоки контекста модели + список для видимой реплики.

        Возвращает `(blocks, notes, council_note)`:
        - `blocks` — что уходит вендору в основном ходе (текст документа /
          картинка);
        - `notes` — что видит владелец в переписке (имя, вид, размер);
        - `council_note` — то же содержимое **словом** для совета специалистов:
          роли совета живут в своём контексте и без этого бросались искать
          файл по диску (живая проба 25.11).
        """
        blocks: list[dict[str, Any]] = []
        notes: list[dict[str, Any]] = []
        council_lines: list[str] = []
        for item in attachments:
            path = str(item.get("path") or "").strip()
            if not path:
                continue
            name = str(item.get("name") or Path(path).name)
            read = files_mod.read_for_context(path)
            kind = str(read.get("kind") or "")
            size = int(read.get("size") or 0)
            # Файл запоминаем: нейросеть сможет перечитать именно его и не
            # сможет залезть в чужие файлы на диске.
            files_mod.register_attached(path, name=name, kind=kind, size=size)
            notes.append({"name": name, "kind": kind, "size": size,
                          "ok": bool(read.get("ok")), "path": path})
            if not read.get("ok"):
                # ⚠️ С **полным путём**: оператор должен видеть, какой именно
                # файл не прочитан (приёмка #6 промта #90).
                message = ("Файл «%s» не прочитан: %s\nПуть: %s"
                           % (name, read.get("error") or "неизвестная причина",
                              path))
                blocks.append({"type": "text", "text": message})
                council_lines.append(message)
                continue
            if kind == "image":
                blocks.append({
                    "type": "image",
                    "source": {"type": "base64",
                               "media_type": str(read.get("media_type")
                                                or "image/png"),
                               "data": str(read.get("image") or "")},
                })
                council_lines.append(
                    "Картинка «%s» (%s, %s) приложена к сообщению: её "
                    "содержимое модель видит как изображение в основном ходе."
                    % (name, kind, files_mod.human_size(size)))
                continue
            warnings = [str(item) for item in (read.get("warnings") or [])]
            header = "Файл «%s» (%s, %s):" % (name, kind,
                                             files_mod.human_size(size))
            tail = ("\n[предупреждения при чтении: %s]" % "; ".join(warnings)
                    if warnings else "")
            body = str(read.get("text") or "")
            blocks.append({"type": "text", "text": "%s\n%s%s" % (header, body,
                                                                tail)})
            # Совету — начало содержимого: хватает, чтобы обсудить задачу, и
            # не раздувает каждый вызов совета.
            shown = body[:COUNCIL_FILE_CHARS]
            council_lines.append(
                "%s\n%s%s%s" % (header, shown,
                                "\n… (файл показан частично)" if len(body) > len(shown) else "",
                                tail))
        council_note = "\n\n".join(council_lines)
        return blocks, notes, council_note

    def cmd_files_read(self, args: dict[str, Any]) -> dict[str, Any]:
        """Прочитать файл, приложенный оператором (инструмент нейросети).

        ⚠️ Только то, что оператор приложил к чату: произвольные файлы с
        диска нейросеть не читает (иначе она могла бы утянуть в переписку
        ключи — D-038).
        """
        path = str(args.get("path") or "").strip()
        if not path:
            return {"ok": False, "error": "путь к файлу не указан"}
        if not files_mod.is_attached(path) and not self._attached_before(path):
            return {"ok": False, "path": path,
                    "error": "этот файл оператор не прикладывал — читать "
                             "произвольные файлы с диска нейросети нельзя"}
        out = dict(files_mod.read_for_context(path))
        if out.get("image"):
            # ⚠️ Картинка уже в контексте хода: в ответе инструмента её
            # повторять не надо (это мегабайты base64 в переписке).
            out["image"] = ""
            out["warnings"] = list(out.get("warnings") or []) + [
                "картинка уже в контексте хода — полные данные не повторяются"]
        return state.jsonable(out)

    @staticmethod
    def _attached_before(path: str) -> bool:
        """Прикладывал ли оператор этот файл раньше (по видимой истории).

        ⚠️ Реестр приложенных файлов живёт в памяти моста и после перезапуска
        программы пуст. Но в видимой переписке вложения остались — значит,
        файл оператор приложил, и модель может его перечитать.
        """
        try:
            target = str(Path(path).expanduser().resolve())
        except OSError:
            target = str(path)
        for message in chat_store.load():
            for item in message.get("attachments") or []:
                if not isinstance(item, dict):
                    continue
                value = str(item.get("path") or "")
                if not value:
                    continue
                try:
                    same = str(Path(value).expanduser().resolve()) == target
                except OSError:
                    same = value == str(path)
                if same:
                    return True
        return False

    def _remember_reply(self, result: dict[str, Any],
                        key: str = "") -> dict[str, Any]:
        """Ответ модели — в видимую историю (на диске) и в ответ окну.

        ⚠️ Промежуточный ответ (`status: confirm`) в историю пишется **без**
        вызовов: полный список вызовов хода придёт в следующем сообщении
        (после подтверждения) — иначе одни и те же вызовы были бы видны дважды.
        """
        status = str(result.get("status") or "")
        calls = list(result.get("calls") or [])
        if status == "confirm":
            calls = []
        text = str(result.get("text") or "")
        # ⚠️ «limit» и «stopped» — ход **не закончен**, но его виден владелец:
        # ответ пишется в историю (иначе нитка выглядит молчавшей), а круг
        # узнаёт, что работа не доведена до конца (живой случай 04.12: ответ
        # заканчивался «достигнут лимит шагов», а задание считалось сделанным).
        if status in ("done", "confirm", "limit", "stopped"):
            # ⚠️ Итог хода пишем **в реплику**: по нему окно видёт, что ход
            # упился в лимит шагов и работа не закончена (живой случай 04.12).
            chat_store.append({"role": "assistant", "text": text, "calls": calls,
                               "status": status}, key)
        elif status in ("unavailable", "error"):
            error = str(result.get("error") or "")
            chat_store.append({"role": "system", "text": error or text}, key)
        out = dict(result)
        out["calls"] = calls
        return out

    def cmd_chat_confirm(self, args: dict[str, Any]) -> dict[str, Any]:
        approved = bool(args.get("approved"))
        key = str(args.get("chat") or "")
        chat = self._chat_state(key)
        settings = state.read_settings()
        area_slug = str(chat.get("area") or settings.get("modelArea") or "minigen")
        model = str(settings.get("model") or "")
        self.core.refresh_env()
        chat["busy"] = True
        try:
            result = chat["agent"].confirm(approved, chat["history"], area_slug, model)
        finally:
            chat["busy"] = False
        chat["last_status"] = str(result.get("status") or "")
        if result.get("status") == "done":
            chat["history"] = self._trim_history(result.get("history") or [])
            if not key:
                # ⚠️ Память «Управляющего» — **та же история**:
                # `_chat_state("")` отдаёт временный словарь, поэтому без этой
                # строки модель в своей сессии не видела собственных прежних
                # ходов (видимая переписка при этом полная — найдено при разборе
                # чата агента, живой случай 30.11).
                self.chat_history = chat["history"]
        self._save_pending(key)
        return state.jsonable(self._remember_reply(result, key))

    def cmd_chat_pending(self, args: dict[str, Any]) -> dict[str, Any]:
        """Ожидающее подтверждение после перезапуска окна (или пусто).

        ⚠️ Окно спрашивает это **один раз** при старте: если действие ждало
        подтверждения и мост перезапустился, владелец снова увидит вопрос
        (промт #129). `restored` — честная пометка: это действие ждало ответа
        **до** перезапуска окна.

        ⚠️ У каждого чата **свой** вопрос (заказ владельца 28.11): вопрос
        агента не путается с вопросом «Управляющего», и вопрос закрытого
        чата дожидается ответа.
        """
        key = str(args.get("chat") or "")
        chat = self._chat_state(key)
        view = chat["agent"].pending_view()
        if not view:
            return {"pending": None, "restored": False}
        return {"pending": state.jsonable(view),
                "restored": bool(chat.get("pending_from_disk"))}

    def cmd_chat_reset(self, args: dict[str, Any]) -> dict[str, Any]:
        """Очистить переписку: и в памяти, и в файле на диске.

        ⚠️ Для агента это — **завершить сессию и открыть новую** (заказ
        владельца 28.11): переписка чиста, ожидание снято, а сам агент и его
        чат остаются (параллельная работа — завести ещё одного агента).
        """
        key = str(args.get("chat") or "")
        chat = self._chat_state(key)
        chat["history"] = []
        chat["agent"].pending = None
        chat["pending_from_disk"] = False
        if not key:
            self.chat_history = []
            self.agent.pending = None
            self._pending_from_disk = False
        chat_store.clear(key)
        pending_store.clear(key)
        return {"ok": True}

    def cmd_chat_history(self, args: dict[str, Any]) -> dict[str, Any]:
        """Видимая история чата с диска (окно восстанавливает её при старте)."""
        key = str(args.get("chat") or "")
        return {"messages": state.jsonable(chat_store.load(key)),
                "path": str(chat_store.path(key)),
                "limit": chat_store.MAX_MESSAGES}

    @staticmethod
    def _trim_history(history: list[dict[str, Any]],
                      limit: int = 40) -> list[dict[str, Any]]:
        """История без системного промпта и без хвоста: не пухнет."""
        out = [m for m in history if m.get("role") != "system"]
        return out[-limit:]

    # ──────────────────────────────────────────────────── самообновление
    def cmd_code_list(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"files": code.list_files(str(args.get("path") or ""))}

    def cmd_code_read(self, args: dict[str, Any]) -> dict[str, Any]:
        return code.read_file(str(args.get("path") or ""),
                              int(args.get("start_line") or 0),
                              int(args.get("end_line") or 0))

    def cmd_code_search(self, args: dict[str, Any]) -> dict[str, Any]:
        return {"hits": code.search(str(args.get("query") or ""),
                                    str(args.get("path") or ""))}

    def cmd_code_branch(self, args: dict[str, Any]) -> dict[str, Any]:
        return code.create_worktree(str(args.get("title") or ""))

    def cmd_code_patch(self, args: dict[str, Any]) -> dict[str, Any]:
        return code.apply_patch(str(args.get("path") or ""),
                                str(args.get("find") or ""),
                                str(args.get("replace") or ""))

    def cmd_code_tests(self, args: dict[str, Any]) -> dict[str, Any]:
        return code.run_tests(str(args.get("target") or "all"))

    def cmd_code_diff(self, args: dict[str, Any]) -> dict[str, Any]:
        return code.diff()

    def cmd_code_commit(self, args: dict[str, Any]) -> dict[str, Any]:
        return code.commit(str(args.get("message") or ""))

    def cmd_code_pr(self, args: dict[str, Any]) -> dict[str, Any]:
        return code.open_pr(str(args.get("title") or ""), str(args.get("body") or ""))

    def cmd_code_discard(self, args: dict[str, Any]) -> dict[str, Any]:
        return code.discard_worktree()

    # ──────────────────────────────────── агенты, заявки и чужие репозитории
    def cmd_agents_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Агенты реестра: манифесты, репозитории, области, их заявки."""
        snapshot = agents_mod.agent_state()
        snapshot["digest"] = agents_mod.agents_digest()
        for agent in snapshot.get("agents") or []:
            slug = str(agent.get("slug") or "")
            agent["requests"] = agents_mod.list_requests(slug)
        return snapshot

    def cmd_agents_state(self, args: dict[str, Any]) -> dict[str, Any]:
        """Состояние реестра агентов (что заведено, где лежит, что есть)."""
        return agents_mod.agent_state()

    # ─────────────────────────────── агенты, запущенные внутри «МиниГена»
    def _agent_ram_mb(self, mode: str, item: dict[str, Any]) -> int:
        """Сколько памяти ест агент (МБ) — по его режиму запуска.

        ⚠️ Промт КАРМАНА #511: владелец жаловался, что «не видит, где они
        выполняются» и сколько едят. Отсюда и замер:
        - **свой десктоп** — память его дерева процессов MiniMax Code
          (в разы больше всего остального);
        - **без окна** — память его процесса `mcode`;
        - **вкладка в «МиниГене»** — своей памяти нет: вкладка живёт **в
          окне программы**, и её стоимость — общая на всех вкладок.
        """
        if mode == agent_chats.MODE_TAB:
            return 0
        try:
            procs = machine_mod.process_snapshot().get("procs") or []
        except Exception:  # noqa: BLE001 — замер не главное
            return 0
        if mode == agent_chats.MODE_HEADLESS:
            return machine_mod.ram_of_pid(procs, int(item.get("pid") or 0))
        # Свой десктоп: ищем область агента среди живых десктопов.
        area = str(item.get("area") or "").strip()
        for desk in desktop_mod.live_desktops(procs):
            if desk.get("slug") == area or desk.get("area") == area:
                return int(desk.get("ram_mb") or 0)
        return 0

    def _live_agent_keys(self) -> set[str]:
        """Ключи записей реестра, за которыми **есть агент** (пульс).

        ⚠️ **Одно правило на программу** — иначе реестр и ядро разъедутся:
        то, что мост считает живым, должен считать живым и лечащий
        (`core.agent_run_live`), и круг (`_area_has_live_agent`).

        ⚠️ Что считается живым:
        - **вкладка в «МиниГене»** — агент живёт в памяти программы, поэтому
          запись жива, пока **в программе есть его чат** (`self.chats`): чата
          нет ⇒ агент не работает (мост перезапущен или нитку закрыли);
        - **без окна** (`mcode exec`) — запись жива, пока **жив процесс**:
          процесс сам по себе переживает перезапуск программы;
        - **свой десктоп** — запись **остаётся**: жизнь десктопа видит ядро по
          процессам (`core.agent_run_live` про десктоп говорит False), а
          проверять процессы в пульсе дорого (PowerShell на каждый). Поэтому
          такую запись мы не выкидываем: её убирает владелец кнопкой «Завершить
          сессию» — вместе с остановкой десктопа.

        ⚠️ Живой случай 04.12: мёртвые записи пульсировались, и круг не мог
        поднять нитку ни в одной области («в области X уже идёт нитка») — 23
        задания из 24 упали, а работа стояла на полпути.
        """
        live: set[str] = set()
        chats = getattr(self, "chats", None) or {}
        for item in agent_chats.load():
            key = str(item.get("key") or "")
            if not key:
                continue
            mode = agent_chats.mode_of(item)
            if mode == agent_chats.MODE_HEADLESS:
                if self._pid_alive(item.get("pid") or 0):
                    live.add(key)
                continue
            if mode == agent_chats.MODE_DESKTOP:
                # десктоп видит ядро по процессам — запись просто не выкидываем
                live.add(key)
                continue
            if key in chats:
                live.add(key)
        return live

    def _busy_agent_keys(self) -> set[str]:
        """Ключи записей реестра, за которыми **идёт работа** (занятие области).

        ⚠️ **Два правила, и оба нужны** (живой случай 04.12 — 23 задания из
        24 упали с «в области X уже идёт нитка», а работа стояла):
        - **есть агент** (`_live_agent_keys`) ⇒ область под присмотром
          лечащего, её вход обновляется ⇒ чат не отдаёт «вендор ответил
          401» (живой случай 29.11);
        - **идёт работа** (этот список) ⇒ область **занята**: второй нитке
          в неё нельзя.

        ⚠️ Открытая, но **отработавшая** вкладка область не занимает: ход
        закончен, дерево никто не трогает. Иначе круг не мог бы поднять
        нитку ни в одной области, пока у владельца открыт хоть один чат.

        ⚠️ Один писатель — одно дерево (ADR-0011) проверяется **в момент
        работы**: нитка круга и своя вкладка в одной области — см.
        `_area_has_live_agent` (там же — занятость по «идёт работа»).
        """
        busy: set[str] = set()
        chats = getattr(self, "chats", None) or {}
        for item in agent_chats.load():
            key = str(item.get("key") or "")
            if not key:
                continue
            mode = agent_chats.mode_of(item)
            if mode == agent_chats.MODE_HEADLESS:
                # безоконный агент работает сам по себе — пока жив процесс
                if self._pid_alive(item.get("pid") or 0):
                    busy.add(key)
                continue
            if mode == agent_chats.MODE_DESKTOP:
                # свой десктоп — по процессам (правило ядра), запись его не
                # считает живым
                continue
            chat = chats.get(key)
            if isinstance(chat, dict) and chat.get("busy"):
                busy.add(key)
        return busy

    def _pid_alive(self, pid: int) -> bool:
        """Жив ли процесс (правило ядра — одна правда на всех)."""
        try:
            alive = getattr(self.core, "pid_alive", None)
            if alive is not None:
                return bool(alive(int(pid or 0)))
        except Exception:  # noqa: BLE001 — правило не главное
            pass
        return False

    def _agent_chats_view(self) -> list[dict[str, Any]]:
        """Кто запущен внутри «МиниГена»: агенты, их чаты и их вопросы.

        ⚠️ Чат можно закрыть — агент от этого не останавливается, а его
        вопрос («подтвердите действие») виден здесь: закрытый чат не
        должен прятать вопрос, на который ждут ответа.

        ⚠️ `chats` может не быть (мост, собранный без `__init__` — так
        делает приёмка снимка): тогда смотрим в пустой словарь, а не падаем.
        Иначе приёмка падала **только на живой машине** (где реестр
        агентских чатов не пуст), а на CI проходила (реестр пуст).
        """
        chats = getattr(self, "chats", None) or {}
        out: list[dict[str, Any]] = []
        # ⚠️ Промт КАРМАНА #283: пульс программы. Пока программа жива, запись
        # реестра считается **работающей** — демоны (сторож и лечащий) видят
        # агента без своего десктопа и обновляют его вход. Без пульса область
        # выпадает из-под лечащего ⇒ токен протухает ⇒ «вендор ответил 401».
        #
        # ⚠️ **Пульсируются только живые** (живой случай 04.12: в реестре
        # лежало 18 записей, из них 4 — с мёртвым pid; пульс обновлял их всех,
        # и круг не мог поднять нитку ни в одной области — «в области X уже
        # идёт нитка», 23 задания из 24 упали, а работа стояла).
        try:
            agent_chats.touch(live_keys=self._live_agent_keys())
        except Exception:  # noqa: BLE001 — пульс не главное
            pass
        # ⚠️ **Мёртвые записи — вон из реестра** (живой случай 04.12: в
        # реестре лежало 18 записей, из них 4 — с мёртвым pid; круг не мог
        # поднять нитку ни в одной области — «в области X уже идёт нитка», 23
        # задания из 24 упали, а работа стояла на полпути).
        #
        # ⚠️ Переписка не теряется: она лежит в хранилище чатов на диске, а
        # открыть её можно снова.
        try:
            dead = agent_chats.prune(self._live_agent_keys())
            for key in dead:
                try:
                    self.core.log("Панель «МиниГен»: убрана мёртвая запись агента %s"
                                  % key)
                except Exception:  # noqa: BLE001 — журнал не главное
                    pass
        except Exception:  # noqa: BLE001 — чистка не главное
            pass
        for item in agent_chats.load():
            key = str(item.get("key") or "")
            chat = chats.get(key)
            pending = chat["agent"].pending_view() if chat else None
            slug = str(item.get("slug") or agent_chats.slug_of(key))
            mode = agent_chats.mode_of(item)
            out.append({
                "key": key,
                "slug": slug,
                "title": str(item.get("title") or slug),
                "area": str(item.get("area") or ""),
                "repo": str(item.get("repo") or ""),
                # ⚠️ Промт КАРМАНА #472: чужой агент (круг флота, `agent:fleet-*`)
                # — **не наш**: окно показывает его, но помечает, что это агент
                # круга (управляет им круг, а не программа).
                "foreign": agent_chats.is_foreign(key),
                # ⚠️ Режим запуска агента (#283): свой десктоп / вкладка в
                # «МиниГене» / вовсе без окна.
                "mode": mode,
                "mode_title": agent_chats.mode_title(mode),
                # ⚠️ Промт КАРМАНА #511: сколько памяти ест агент. Вкладка
                # живёт **в окне программы** ⇒ своей памяти у неё нет (0) —
                # честно «не измерено», а не «ноль».
                "ram_mb": self._agent_ram_mb(mode, item),
                # ⚠️ Промт КАРМАНА #477: у нитки видно **рабочее дерево и
                # ветку** — две нитки одного репозитория в разных деревьях
                # не конфликтуют (дерево нитки уточняется по живой сессии).
                "worktree": str(item.get("repo") or ""),
                "branch": fleet_mod.branch_of(item.get("repo")),
                "session_id": str(item.get("session_id") or ""),
                "pid": int(item.get("pid") or 0),
                "started_at": int(item.get("started_at") or 0),
                "pending": state.jsonable(pending) if pending else None,
                "messages": len(chat_store.load(key)),
                "open": bool(chat),
                # ⚠️ **Идёт ли ход** — окно пишет «работает», а не «молчит»
                # (живой случай 04.12: отработавшая вкладка выглядела так же,
                # как идущая работа).
                "busy": bool(isinstance(chat, dict) and chat.get("busy")),
                # ⚠️ Итог последнего хода: «limit» ⇒ работа **не закончена**
                # (окно показывает «не закончено» и кнопку «Продолжай»).
                "last_status": str(chat.get("last_status") or "")
                if isinstance(chat, dict) else "",
            })
        return out

    def cmd_agents_chats(self, args: dict[str, Any]) -> dict[str, Any]:
        """Агенты, запущенные **внутри** окна (заказ владельца 28.11)."""
        return {"chats": self._agent_chats_view()}

    def cmd_agents_chat_open(self, args: dict[str, Any]) -> dict[str, Any]:
        """Запустить агента **внутри** «МиниГена»: чат с ним — в своей вкладке.

        ⚠️ **Один агент — одна сессия** (заказ владельца 28.11): повторный
        запуск открывает ту же переписку, а не заводит вторую. Параллельная
        работа — **ещё один агент**.
        """
        slug = str(args.get("slug") or "").strip().lower()
        if not slug:
            return {"error": "нужен слаг агента"}
        manifest: dict[str, Any] = {}
        for item in agents_mod.list_agents():
            if str(item.get("slug") or "") == slug:
                manifest = item
                break
        if not manifest:
            return {"error": "агент %s не заведён в реестре" % slug}
        area = agents_mod.area_slug(manifest) or slug
        repo = ""
        repo_slug = str(manifest.get("repo") or "")
        if repo_slug:
            repo = str(agents_mod.work_repo_path(repo_slug))
        entry = agent_chats.add(slug, title=str(manifest.get("title") or slug),
                                area=area, repo=repo, mode=agent_chats.MODE_TAB)
        chat = self._chat_state(entry["key"])
        return {"ok": True, "key": entry["key"], "slug": slug,
                "title": entry.get("title") or slug,
                "area": str(chat.get("area") or area),
                "repo": repo,
                "mode": agent_chats.MODE_TAB,
                "mode_title": agent_chats.mode_title(agent_chats.MODE_TAB),
                "why": "агент запущен внутри «МиниГена»: чат с ним — в своей "
                       "вкладке, десктоп Минимакса не нужен"}

    def cmd_agents_chat_stop(self, args: dict[str, Any]) -> dict[str, Any]:
        """Остановить агента (переписка остаётся на диске).

        ⚠️ Промт КАРМАНА #283: остановка **по режиму** — вкладка закрывается,
        процесс без окна убивается, десктоп останавливается скриптом. Иначе
        прежний десктоп остался бы жить в фоне и есть память.

        ⚠️ Промт КАРМАНА #472: **чужой** агент (круг флота, ключ `agent:fleet-*`)
        — не наш: своей записью мы не управляем (снимать её — значит стереть
        видимость чужой работы). Им управляет круг.
        """
        key = str(args.get("key") or "") or agent_chats.key_of(
            str(args.get("slug") or ""))
        if not key:
            return {"error": "нужен ключ чата"}
        if agent_chats.is_foreign(key):
            return {"error": "это агент круга флота (%s) — им управляет круг" % key}
        entry = agent_chats.get(key) or {}
        mode = agent_chats.mode_of(entry)
        slug = str(entry.get("slug") or agent_chats.slug_of(key))
        # ⚠️ **Идущий ход обрывается**: закрытая нитка не должна жечь очки
        # (живой случай 04.12: ход шёл десятки секунд, а владелец уже закрыл
        # нитку и думал, что она остановлена).
        #
        # Флаг остановки живёт **в чате**, а не в мосте: перезапуск нитки
        # заводит новый чат, и старый ход не должен «ожить» вместе с ним.
        chat = self.chats.get(key)
        if isinstance(chat, dict):
            chat["stopped"] = True
        self.chats.pop(key, None)
        if mode == agent_chats.MODE_HEADLESS:
            stopped = launch_mod.stop_headless(self.core, self.mods, slug)
            return {"ok": True, "removed": True, "key": key, "mode": mode,
                    "stopped": stopped}
        if mode == agent_chats.MODE_DESKTOP:
            stopped = launch_mod.stop_desktop(self.core, self.mods, slug)
            agent_chats.remove(key)
            return {"ok": True, "removed": True, "key": key, "mode": mode,
                    "stopped": stopped}
        removed = agent_chats.remove(key)
        return {"ok": True, "removed": bool(removed), "key": key, "mode": mode}

    # ─────────────────────────────────────── внешний вход: очередь заданий
    #
    # ⚠️ Промт КАРМАНА #471: круг флота поднимает нитку **вкладкой внутри
    # «МиниГена»**. Мост говорит через stdin/stdout (write-end трубы держит
    # родитель-электрон) ⇒ внешний процесс не может вызвать `agents.chat.open`.
    # Поэтому вход — **файл-очередь**: круг пишет задание, программа читает
    # его, открывает вкладку, отдаёт текст агенту и пишет статус назад.
    #
    # ⚠️ Нитка круга **реально работает в программе**: ход агента идёт её
    # инструментами, в его области и его репозитории, а переписка видна в чате.

    def cmd_agents_tasks_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Очередь заданий: что ждёт, что в работе, что закончилось."""
        return {"tasks": agent_tasks.load()}

    def cmd_agents_tasks_run(self, args: dict[str, Any]) -> dict[str, Any]:
        """Взять задания из очереди и поднять по ним нитки (вкладки)."""
        return {"ok": True, "results": self.process_agent_tasks()}

    def _thread_idle(self, key: str) -> bool:
        """Нитка в памяти программы, которая **сейчас ничего не делает**.

        ⚠️ Область держит **тот, кто пишет**:
        - **ход идёт** — область занята (вторую нитку в неё не поднимают);
        - **нитка ждёт ответа владельца** — область занята: ответ продолжит ход,
          и тогда в дереве будут два писателя (ADR-0011: один писатель — одно
          дерево);
        - **ход закончен или ещё не начался** — область **свободна**: дерево
          никто не трогает, и круг может поднять там нитку.

        ⚠️ Живой случай 04.12: открытые, давно отработавшие вкладки держали
        области, и круг не мог поднять нитку **ни в одной** («в области X уже
        идёт нитка») — 23 задания из 24 упали, работа стояла на полпути.

        ⚠️ «Не знаю» — **значит занимает**: чата нет в памяти программы (мост
        перезапустили) ⇒ осторожность ADR-0011 важнее лишней нитки. Запись
        без чата протухает и уходит из реестра сама (см. `prune`).
        """
        chats = getattr(self, "chats", None) or {}
        chat = chats.get(str(key))
        if not isinstance(chat, dict):
            return False
        if chat.get("busy"):
            return False
        try:
            pending = chat["agent"].pending_view()
        except Exception:  # noqa: BLE001 — вопрос не узнали ⇒ считаем, что ждёт
            return False
        return not pending

    def _area_has_live_session(self, area: str) -> str:
        """Живая сессия в области — значит, там **кто-то пишет**.

        ⚠️ Реестр запусков знает pid записи, а он может протухнуть: воркер
        круга перезапустился, а запись осталась со старым pid ⇒ по реестру
        область кажется свободной, а писатель в ней живой. Правду о живых
        сессиях знает **рантайм области**: `core.live_sessions(area)` — «идёт
        ход или сессия started» (живой случай 04.12: безоконные воркеры круга
        живы в pozvoni и ideas, а записи реестра — с мёртвыми pid).

        ⚠️ Один писатель — одно дерево (ADR-0011): область с живой сессией
        **занята**, второй нитке в неё нельзя.
        """
        live_sessions = getattr(self.core, "live_sessions", None)
        if live_sessions is None:
            return ""
        try:
            areas = self.core.areas() or []
        except Exception:  # noqa: BLE001 — список областей не прочитался
            return ""
        for item in areas:
            if str(item.get("slug") or "") != str(area or ""):
                continue
            try:
                sessions = live_sessions(item) or []
            except Exception:  # noqa: BLE001 — область не прочиталась
                return ""
            for session in sessions:
                return str(session.get("session_id") or "сессия области")
            return ""
        return ""

    def _area_has_live_agent(self, area: str, exclude_key: str = "") -> str:
        """Ключ агента, который **держит область** (пусто — там никого).

        ⚠️ Правило одно — **у ядра** (`core.agent_run_live`): «есть агент» —
        это то, что знают и демоны, и круг. Исключение одно: нитка, которая
        **ничего не делает** (ход закончен, ответа владельца не ждёт), область
        отпускает — её больше некому ждать (см. `_thread_idle`).

        ⚠️ Занятость — это **«идёт работа»**, а не «есть запись»: открытая, но
        отработавшая вкладка область не держит. Иначе круг не мог бы поднять
        нитку ни в одной области, пока у владельца открыт хоть один чат
        (живой случай 04.12: 23 задания из 24 упали с «в области X уже идёт
        нитка», а работа стояла на полпути).

        ⚠️ Свой десктоп агента — тоже писатель в этом дереве (ADR-0011: один
        писатель — одно дерево). Реестр его не считает живым (`agent_run_live`
        про десктоп говорит False — десктоп видно по процессам), поэтому
        смотрим процессы сами.
        """
        live = getattr(self.core, "agent_run_live", None)
        busy = self._busy_agent_keys()
        for item in agent_chats.load():
            key = str(item.get("key") or "")
            if exclude_key and key == exclude_key:
                continue
            if str(item.get("area") or "") != str(area or ""):
                continue
            if key in busy:
                return key
            if self._thread_idle(key):
                continue
            if live is None:
                return key
            try:
                if live(item):
                    return key
            except Exception:  # noqa: BLE001 — не смогли проверить ⇒ считаем живым
                return key
            if agent_chats.mode_of(item) == agent_chats.MODE_DESKTOP \
                    and self._desktop_in_area(area):
                return key
        # ⚠️ Живая **сессия** в области — там пишет рантайм (воркер круга или
        # десктоп владельца). Реестр про неё не знает (pid записи мог
        # протухнуть), а писатель — живой ⇒ область занята (ADR-0011).
        return self._area_has_live_session(area)

    def _desktop_in_area(self, area: str) -> bool:
        """Жив ли свой десктоп агента в области (два писателя в дереве — нельзя)."""
        try:
            mods = getattr(self, "mods", None) or {}
            return bool(launch_mod.desktop_running(self.core, mods, str(area or "")))
        except Exception:  # noqa: BLE001 — не смогли проверить ⇒ считаем, что нет
            return False

    def process_agent_tasks(self, background: bool = True) -> list[dict[str, Any]]:
        """Поднять нитки по заданиям очереди. Возвращает разбор по заданиям.

        ⚠️ **Одна область — одна нитка** (ADR-0011): если в области уже идёт
        нитка (своя вкладка или чужой агент круга) — вторую не поднимаем, а
        пишем честную причину в статус задания.

        ⚠️ `background=True` — ход идёт **в своём потоке**: ход агента — это
        десятки секунд (совет специалистов + модель), и по очереди десяток
        ниток вставал бы на десять минут. Потоков — по одному на нитку, ключи
        у них разные ⇒ переписки разные.
        """
        out: list[dict[str, Any]] = []
        for task in agent_tasks.pending():
            task_id = str(task.get("id") or "")
            slug = str(task.get("slug") or "").strip()
            area = str(task.get("area") or slug).strip()
            if not slug or not area:
                agent_tasks.set_status(task_id, agent_tasks.STATUS_FAILED,
                                       error="в задании нет слага или области")
                out.append({"id": task_id, "ok": False, "error": "нет слага/области"})
                continue
            if not agent_tasks.claim(task_id):
                continue          # задание уже взяли (другой процесс)
            if background:
                thread = threading.Thread(target=self._run_agent_task,
                                          args=(task,), daemon=True)
                thread.start()
                out.append({"id": task_id, "ok": True, "started": True,
                            "area": area, "slug": slug})
                continue
            out.append(self._run_agent_task(task))
        return out

    def _run_agent_task(self, task: dict[str, Any]) -> dict[str, Any]:
        """Выполнить одно задание: поднять нитку и записать статус."""
        task_id = str(task.get("id") or "")
        slug = str(task.get("slug") or "").strip()
        area = str(task.get("area") or slug).strip()
        busy = self._area_has_live_agent(area)
        if busy:
            why = ("в области %s уже идёт нитка (%s) — вторую не поднимаем"
                   % (area, busy))
            agent_tasks.set_status(task_id, agent_tasks.STATUS_FAILED, error=why)
            try:
                self.core.log("Панель «МиниГен»: круг попросил нитку в %s — %s"
                              % (area, why))
            except Exception:  # noqa: BLE001 — журнал не главное
                pass
            return {"id": task_id, "ok": False, "error": why}
        # ⚠️ Промт КАРМАНА #1189: задание могли снять (таймаут в программе или
        #    разблокировка в круге), пока мы к нему шли ⇒ нитку **не поднимаем**:
        #    иначе она работала бы в дереве, где промт уже вернули в очередь ⇒
        #    два писателя на одно дерево (ADR-0011).
        status = agent_tasks.status_of(task_id)
        if status != agent_tasks.STATUS_CLAIMED:
            why = ("задание уже не «claimed» (статус: %s) — нитку не поднимаем"
                   % (status or "задания нет в очереди"))
            try:
                self.core.log("Панель «МиниГен»: нитка в %s не поднята — %s"
                              % (area, why))
            except Exception:  # noqa: BLE001 — журнал не главное
                pass
            return {"id": task_id, "ok": False, "error": why}
        # ⚠️ Статус «в работе» ставит **открытие вкладки** (см.
        # `_raise_tab_thread`): пока вкладка не открыта — задание «принято», и
        # круг ждёт. Иначе круг счёл бы нитку поднятой там, где программа её
        # отказалась поднимать (живой случай 01.12 — молчаливый провал).
        try:
            result = self._raise_tab_thread(task)
        except Exception as exc:  # noqa: BLE001 — сбой хода — в статус
            agent_tasks.set_status(task_id, agent_tasks.STATUS_FAILED,
                                   error=str(exc))
            return {"id": task_id, "ok": False, "error": str(exc)}
        ok = bool(result.get("ok"))
        agent_tasks.set_status(task_id,
                               agent_tasks.STATUS_DONE if ok
                               else agent_tasks.STATUS_FAILED,
                               error=str(result.get("error") or ""),
                               result=result)
        return {"id": task_id, "ok": ok, "key": result.get("key"),
                "area": area, "slug": slug}

    def _own_agent_for_area(self, area: str) -> dict[str, Any]:
        """Свой агент программы для области: слаг и ключ его переписки.

        ⚠️ Промт КАРМАНА #472: ключи `agent:fleet-*` — **чужие** (запись
        агента круга флота). Программа открывает **своего** агента области —
        по ключу `agent:<слаг>` — а запись круга не переписывает и не считает
        своей (ADR-0011: один ключ — одна переписка, а два писателя в одном
        дереве — нельзя).

        Свой агент области — тот, что заведён в реестре программы; если такого
        нет — область отвечает сама за себя (ключ по её имени).
        """
        slug = agents_mod.slug_for_area(area) or str(area or "").strip()
        key = agent_chats.own_key_of(slug)
        return {"slug": slug, "key": key}

    def _raise_tab_thread(self, task: dict[str, Any]) -> dict[str, Any]:
        """Открыть вкладку агента и отдать ему текст задания."""
        task_id = str(task.get("id") or "")
        slug = str(task.get("slug") or "").strip()      # слаг агента круга
        area = str(task.get("area") or slug).strip()
        repo = str(task.get("repo") or "")
        title = str(task.get("title") or slug)
        text = str(task.get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "в задании нет текста"}
        # ⚠️ Ключ чата — `agent:<слаг>` **своего** агента программы (промт
        #    КАРМАНА #472). У агента круга слаг свой (`fleet-<область>`) ⇒ его
        #    запись для программы **чужая**: свой реестр её не переписывает, а
        #    свои агенты открываются по `agent:<слаг>` (ADR-0011: один ключ —
        #    одна переписка, а два агента в одной области — два писателя в
        #    одном дереве).
        own = self._own_agent_for_area(area)
        own_slug = str(own.get("slug") or "")
        key = str(own.get("key") or "")
        if not own_slug or not key:
            return {"ok": False,
                    "error": "у области %s нет своего агента (нечем открыть нитку)"
                             % (area or slug)}
        agent_chats.add(own_slug, title=title, area=area, repo=repo,
                        mode=agent_chats.MODE_TAB)
        chat = self._chat_state(key)
        try:
            self.core.log("Панель «МиниГен»: нитка круга поднята вкладкой — "
                          "область %s, агент %s" % (area, own_slug))
        except Exception:  # noqa: BLE001 — журнал не главное
            pass
        # ⚠️ Нитка поднята ⇒ статус `running`: круг по нему узнаёт, что вкладка
        #    открыта и агент живой. До этого момента задание «claimed» — круг
        #    ждёт (иначе он счёл бы нитку поднятой там, где её нет).
        agent_tasks.set_status(task_id, agent_tasks.STATUS_RUNNING,
                               result={"key": key, "slug": own_slug,
                                       "area": area, "repo": repo,
                                       "circle_slug": slug})
        sent = self.cmd_chat_send({"chat": key, "text": text, "area": area})
        if str(sent.get("status") or "") == "unavailable":
            return {"ok": False, "key": key, "error": str(sent.get("error") or
                                                         "модель недоступна"),
                    "chat": sent}
        return {"ok": True, "key": key, "area": area, "slug": own_slug,
                "circle_slug": slug, "repo": repo, "title": title, "chat": sent}

    def start_agent_task_poll(self, every: float = AGENT_TASK_POLL_S) -> None:
        """Следить за очередью заданий — внешний вход круга флота (#471).

        ⚠️ Только в **окне**: в фоновом режиме (демон) нитки не нужны — там
        нет вкладки, в которой владелец их увидит. И без окна круг честно
        откатывается на режим без окна (см. `carousel/fleet_launch.py`).
        """
        if self._task_thread is not None:
            return
        self._task_thread = threading.Thread(
            target=self._agent_task_loop, args=(self._task_stop, every), daemon=True)
        self._task_thread.start()

    def _agent_task_loop(self, stop: threading.Event, every: float) -> None:
        """Цикл очереди заданий: раз в `every` секунд."""
        while not stop.wait(max(1.0, float(every))):
            try:
                # ⚠️ Промт КАРМАНА #1189: задание, взятое без нитки, не должно
                #    держать место вечно. Проверка идёт **до** проверки очереди:
                #    «взятых без нитки» в очереди как раз нет (они `claimed`).
                for task_id in agent_tasks.reap_claimed():
                    try:
                        self.core.log("Панель «МиниГен»: задание %s взято, но нитка не "
                                      "поднялась — снято (таймаут)" % task_id[:12])
                    except Exception:  # noqa: BLE001 — журнал не главное
                        pass
                if not agent_tasks.pending():
                    continue
                self.process_agent_tasks(background=True)
            except Exception as exc:  # noqa: BLE001 — очередь не должна ронять программу
                try:
                    self.core.log("Панель «МиниГен»: очередь заданий не прочитана: %s"
                                  % exc)
                except Exception:  # noqa: BLE001
                    pass

    # ──────────────────────────────────────── режим запуска агента (#283)
    #
    # ⚠️ Переключатель — **на область и общий режим по умолчанию**. Оба
    # живут на машине (конфиг областей и настройки программы), в публичный
    # репозиторий едет только код и правила (канон владельца 27.11).

    def cmd_agents_launch_modes(self, args: dict[str, Any]) -> dict[str, Any]:
        """Режимы запуска: список, режим по умолчанию, режим области."""
        slug = str(args.get("slug") or "").strip()
        return launch_mod.modes_view(slug)

    def cmd_agents_launch_set_mode(self, args: dict[str, Any]) -> dict[str, Any]:
        """Записать режим запуска **области** (в машинный конфиг областей)."""
        slug = str(args.get("slug") or "").strip()
        mode = str(args.get("mode") or "").strip().lower()
        if not slug:
            return {"error": "нужна область"}
        if mode and mode not in agent_chats.MODES:
            return {"error": "неизвестный режим: %s" % mode}
        result = launch_mod.set_area_mode(slug, mode)
        if result.get("error"):
            return result
        try:
            self.core.log("Панель «МиниГен»: %s — режим запуска: %s"
                          % (slug, agent_chats.mode_title(mode)
                             if mode else "по умолчанию"))
        except Exception:  # noqa: BLE001 — журнал не главное
            pass
        return result

    def cmd_agents_launch_set_default(self, args: dict[str, Any]) -> dict[str, Any]:
        """Записать режим запуска **по умолчанию** (машинная настройка)."""
        mode = str(args.get("mode") or "").strip().lower()
        if mode and mode not in agent_chats.MODES:
            return {"error": "неизвестный режим: %s" % mode}
        return launch_mod.set_default_mode(mode)

    def cmd_agents_launch_apply(self, args: dict[str, Any]) -> dict[str, Any]:
        """Перевести агента в другой режим и **запустить** в нём.

        ⚠️ Порядок один и тот же (промт КАРМАНА #283): остановить прежнее →
        поднять новое → переписка и ожидание остаются. Поэтому прежний
        десктоп останавливается, а лишних процессов не остаётся.
        """
        slug = str(args.get("slug") or "").strip().lower()
        mode = str(args.get("mode") or "").strip().lower()
        if not slug:
            return {"error": "нужен слаг агента"}
        if mode not in agent_chats.MODES:
            return {"error": "неизвестный режим: %s" % mode}
        title = str(args.get("title") or "")
        repo = str(args.get("repo") or "")
        area = str(args.get("area") or "")
        text = str(args.get("text") or "")
        if not title or not repo or not area:
            for item in agents_mod.list_agents():
                if str(item.get("slug") or "") == slug:
                    title = title or str(item.get("title") or slug)
                    repo_slug = str(item.get("repo") or "")
                    if repo_slug:
                        repo = repo or str(agents_mod.work_repo_path(repo_slug))
                    area = area or (agents_mod.area_slug(item) or slug)
                    break
        result = launch_mod.apply_mode(self.core, self.mods, slug, mode,
                                       text=text, title=title, repo=repo,
                                       area=area)
        if result.get("ok") and mode == agent_chats.MODE_TAB:
            key = agent_chats.key_of(slug)
            self._chat_state(key)
            result["key"] = key
        return result

    # ───────────────────────────────────── круговорот сессий в одном окне
    def cmd_agents_chat_restart(self, args: dict[str, Any]) -> dict[str, Any]:
        """Перезапустить сессию агента — **с того же места**.

        ⚠️ Переписка (`chat-history-agent-<слаг>.json`) и ожидающее
        подтверждение (`chat-pending-agent-<слаг>.json`) **не теряются**: агент,
        остановленный и открытый заново, продолжает с того же места.
        """
        slug = str(args.get("slug") or "").strip().lower()
        key = str(args.get("key") or "") or agent_chats.key_of(slug)
        if not key:
            return {"error": "нужен ключ чата"}
        entry = agent_chats.get(key) or {}
        mode = agent_chats.mode_of(entry)
        if not entry:
            entry = {"slug": slug or agent_chats.slug_of(key)}
        slug = str(entry.get("slug") or agent_chats.slug_of(key))
        # 1) останавливаем прежнее (по режиму), 2) поднимаем заново.
        stopped = self.cmd_agents_chat_stop({"key": key, "slug": slug})
        started: dict[str, Any] = {}
        if mode == agent_chats.MODE_TAB:
            started = self.cmd_agents_chat_open({"slug": slug})
        elif mode == agent_chats.MODE_HEADLESS:
            started = launch_mod.start_headless(self.core, self.mods, slug,
                                                 text=str(args.get("text") or ""))
        elif mode == agent_chats.MODE_DESKTOP:
            started = launch_mod.start_desktop(self.core, self.mods, slug)
        return {"ok": bool(started.get("ok", True)), "key": key, "slug": slug,
                "mode": mode, "stopped": stopped, "started": started,
                "messages": len(chat_store.load(key))}

    def cmd_agents_chat_archive(self, args: dict[str, Any]) -> dict[str, Any]:
        """Архивировать сессию агента (сворачивает контекст, запись остаётся).

        ⚠️ Архивирует **сессию рантайма** области, а не переписку: переписка
        и ожидающее подтверждение остаются на диске — их терять нельзя.
        """
        slug = str(args.get("slug") or "").strip().lower()
        key = str(args.get("key") or "") or agent_chats.key_of(slug)
        entry = agent_chats.get(key) or {}
        slug = str(entry.get("slug") or agent_chats.slug_of(key))
        session_id = str(args.get("session_id") or entry.get("session_id") or "")
        if not session_id:
            return {"error": "у сессии нет id — нечего архивировать"}
        watcher = self.mods.get("sessionwatch")
        if watcher is None:
            return {"error": "нет сторожа сессий — нечем архивировать"}
        area_dir = launch_mod.area_dir(self.core, slug)
        result = watcher.archive_session(area_dir, session_id)
        return {"ok": bool(result.get("ok")), "slug": slug,
                "session_id": session_id, "why": result.get("why") or "",
                "detail": state.jsonable(result)}

    def cmd_agents_create(self, args: dict[str, Any]) -> dict[str, Any]:
        """Создать агента: репозиторий, конституция, скиллы, область.

        ⚠️ Меняет внешний мир (создаёт репозиторий на GitHub, пишет в
        реестр, заводит область) — поэтому инструмент помечен опасным и
        спрашивает подтверждения.
        """
        slug = str(args.get("slug") or "").strip().lower()
        title = str(args.get("title") or "").strip()
        role = str(args.get("role") or "").strip()
        repo = str(args.get("repo") or "").strip()
        template = str(args.get("template") or "").strip()
        area_slug = str(args.get("area") or slug).strip().lower()
        make_area = not bool(args.get("no_area"))
        model = str(args.get("model") or "").strip()

        created = agents_mod.create_agent(slug, title, role, repo_slug=repo,
                                          template=template, area=area_slug,
                                          model=model)
        if created.get("error"):
            return created
        result = dict(created)
        if make_area:
            # ⚠️ Область заводим **по списку**, а не по каталогу: каталог
            # мог остаться, а область из списка выпасть (живой случай 28.11 —
            # потерялся конфиг, и агент создан, а в «Рабочих областях» пусто).
            cfg = state.read_projects()
            registered = any(str((p or {}).get("slug") or "") == area_slug
                             for p in (cfg.get("projects") or []))
            if registered:
                result["area_note"] = "область %s уже есть" % area_slug
            else:
                area = self.cmd_create({
                    "slug": area_slug,
                    "title": title or area_slug,
                    "folder": str(created.get("repo_path") or ""),
                    "karman": slug,
                })
                if area.get("error"):
                    result["area_note"] = "область не заведена: %s" % area.get("error")
                else:
                    result["area_dir"] = area.get("dir")
            installed = agents_mod.install_skills(area_slug, Path(created["repo_path"]))
            result["skills_installed"] = installed.get("installed") or []
            if installed.get("error"):
                result["area_note"] = ((result.get("area_note") or "") + "; " +
                                       installed["error"]).strip("; ")
        return result

    def cmd_agents_apply(self, args: dict[str, Any]) -> dict[str, Any]:
        """Восстановить агента на этой машине (из реестра на GitHub)."""
        slug = str(args.get("slug") or "").strip().lower()
        if not slug:
            return {"error": "нужен slug агента"}
        area = str(args.get("area") or "").strip()
        applied = agents_mod.apply_agent(slug, area)
        if applied.get("error"):
            return applied
        result = dict(applied)
        area_name = str(result.get("area") or "")
        # ⚠️ Как и при создании: область заводим **по списку**, а не по
        # каталогу — «Восстановить» должно возвращать агента вместе с его
        # областью, а не только файлы (живой случай 28.11).
        cfg = state.read_projects()
        registered = any(str((p or {}).get("slug") or "") == area_name
                         for p in (cfg.get("projects") or []))
        if area_name and not registered:
            created = self.cmd_create({
                "slug": area_name,
                "title": slug,
                "folder": str(result.get("repo_path") or ""),
                "karman": slug,
            })
            if created.get("error"):
                result["area_note"] = "область не заведена: %s" % created.get("error")
            else:
                result["area_dir"] = created.get("dir")
                again = agents_mod.install_skills(area_name, Path(result["repo_path"]))
                result["skills_installed"] = again.get("installed") or []
        return result

    def cmd_agents_registry_restore(self, args: dict[str, Any]) -> dict[str, Any]:
        """Вернуть локальный клон реестра к состоянию GitHub.

        ⚠️ Локальные правки клона при этом теряются — поэтому действие
        опасное (спрашивает подтверждения). Источник правды — реестр на
        GitHub: локальная копия, разошедшаяся с ним, показывает не то
        (живой случай 24.11: манифест агента «Идеи» обрезался — окно
        показало агента без названия и области).
        """
        restored = agents_mod.restore_registry()
        if restored.get("error"):
            return restored
        state = agents_mod.agent_state()
        restored["agents"] = state.get("agents") or []
        return restored

    # ──────────────────────────────────────────────────────── канал КАРМАНА
    def cmd_karman_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Состояние канала промтов КАРМАНА — для вкладки «Агенты».

        Отдаёт только **состояние**: жив ли канал, откуда взят секрет и
        сколько разделов. Значение секрета в ответе нет (в отчёте — только
        источник: `file` / `env` / `vault`) — иначе окно показывало бы
        секрет на экране.

        Ничего не меняет: это чтение, а не действие.
        """
        status = karman_mod.status()
        # Значение секрета наружу не пускаем — даже если кто-то добавит его
        # в отчёт сервиса (страховка от утечки в снимок окна).
        status.pop("secret", None)
        status.pop("value", None)
        return status

    # ────────────────────────────────────────────────────────────────── флот
    def cmd_machine_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Машина: нагрузка, кто чем грузит, стек Сарафана, все живые агенты.

        Заказ владельца (30.11): «в МиниГене бардак… где искать правду
        непонятно… нагрузку на комп бы где-то показывать, кто чем грузит комп,
        какие агенты грузят и на сколько… сарафан можно показать насколько грузит
        … реально крутятся и работают там у него агенты или так просто на бумажке
        написано что есть».

        ⚠️ **Только чтение**: ни один процесс не останавливается и не
        запускается. Сбор идёт на штатных средствах Windows (psutil на машине
        нет) — если сбор не отработал, в ответе будет `known: false`, а не нули.
        """
        try:
            return machine_mod.snapshot(self.core)
        except Exception as exc:  # noqa: BLE001
            return {"error": "машину не спросили: %s" % exc}

    def cmd_fleet_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Флот: сколько агентов живо, кто это и где свободные места.

        Заказ владельца (30.11): «где мне смотреть сколько и какие агенты
        запущены и работают? гдето бы в интерфейсе каком то, например в
        МиниГене показывать».

        ⚠️ Это **чтение**: мост ничего не пишет на диск и ничего не
        запускает. Файл рантайма флота или реестр круга могут быть
        отсутствующими или битыми — тогда команда отдаёт значения по
        умолчанию, а в `notes` — человеческое пояснение (вкладка «Флот»
        показывает эти пояснения, а не молчит).

        ⚠️ Живые промты разделов читаются **по токену раздела** (D-268):
        колонка «Промты» была пустой, потому что корзину никто не приносил.
        Значения токенов наружу не уходят — только номера промтов.
        """
        registry = fleet_mod.read_json(fleet_mod.registry_path(), None,
                                       "Реестр круга")
        basket = self._fleet_basket(registry)
        verdicts = self._fleet_verdicts(registry)
        return fleet_mod.snapshot(self.core, basket, verdicts, registry,
                                  self._review_ready())

    def _fleet_basket(self, registry: dict[str, Any]) -> dict[str, Any]:
        """Живые промты разделов круга — по токену раздела (D-268).

        ⚠️ Канал может не ответить (нет токена, сеть, сервис) — тогда у
        раздела пустой список промтов и человеческое пояснение в `notes`.
        """
        sections = fleet_mod.sections_of(registry)
        if not sections:
            return {}
        try:
            return fleet_prompts_mod.read_basket(sections)
        except Exception as exc:  # noqa: BLE001 — канал не ответил
            return {section: {"prompts": [],
                              "error": "канал промтов не ответил (%s)" % exc}
                    for section in sections}

    def _fleet_verdicts(self, registry: dict[str, Any]) -> dict[str, str]:
        """Вердикт сторожа по последней сессии каждой области круга.

        ⚠️ Классификация **готовая** — сторожа (`minimax-sessionwatch.py`),
        а не придуманная здесь: слов «работает»/«готова»/«управляющий» в
        программе уже есть, и второй словарь разошёлся бы с ним.
        """
        out: dict[str, str] = {}
        try:
            known = {str(area.get("slug") or ""): area
                     for area in (self.core.areas() or [])}
        except Exception:  # noqa: BLE001 — области не прочитались
            return out
        for area in fleet_mod.areas_of(registry):
            item = known.get(area)
            if not item:
                continue
            verdicts = state.session_verdicts(self.mods, item)
            if not verdicts:
                continue
            last = max(verdicts,
                       key=lambda v: int(v.get("updated_at_ms") or 0))
            out[area] = str(last.get("verdict") or "")
        return out

    # ─────────────────────────────────────────────────────────── сутки
    def cmd_day_summary(self, args: dict[str, Any]) -> dict[str, Any]:
        """Сводка «за прошедшие сутки»: кто работал, а кто молчал.

        Заказ владельца (промт КАРМАНА #432): «какие агенты запускались и
        обслуживались за прошедшие сутки, с какого по какое время они
        работали, что примерно делали, а какие агенты не работали и какие
        проекты не обслуживались».

        ⚠️ **Только чтение**: ни один демон отсюда не перезапускается и не
        лечится — вкладка читает их состояние и журналы.

        ⚠️ Мост обслуживает окно **построчно**: сбор (а канал промтов
        КАРМАНА — это сеть) заморозил бы всё окно. Поэтому окно получает
        последний снимок сразу, а обновление идёт в фоне — как у очереди PR.
        """
        try:
            span = int(args.get("hours") or 0)
        except (TypeError, ValueError):
            span = day_mod.WINDOW_HOURS_DEFAULT
        if span not in day_mod.WINDOW_HOURS_CHOICES:
            span = day_mod.WINDOW_HOURS_DEFAULT
        force = bool(args.get("force"))
        now = time.time()
        cached = self._day_cache or {}
        data = cached.get("data") or {}
        at = float(cached.get("at") or 0.0)
        if day_mod.rebuild_now(cached, span):
            # Первая сборка **или смена окна**: местная часть (быстро, без
            # сети) считается сейчас — иначе вкладка показывала бы чужое
            # окно, а смена окна выглядела бы как «не сработала». Канал
            # КАРМАНА — в фоне.
            try:
                data = self._day_snapshot(span, with_prompts=False)
            except Exception as exc:  # noqa: BLE001 — сбор не роняет мост
                data = {"error": "сводку не собрали: %s" % exc}
            at = now
            self._day_cache = {"at": at, "hours": span, "data": data}
            self._start_day_refresh(span)
        elif (force or (now - at) >= DAY_CACHE_TTL) and not self._day_refreshing:
            self._start_day_refresh(span)
        out = dict(data)
        out["hours"] = span
        out["ageSeconds"] = int(now - at) if at else 0
        out["refreshing"] = bool(self._day_refreshing)
        return out

    def _start_day_refresh(self, hours: int) -> None:
        """Запустить фоновый сбор сводки (мост не должен висеть на сети)."""
        if self._day_refreshing:
            return
        self._day_refreshing = True
        threading.Thread(target=self._refresh_day, args=(hours,),
                         daemon=True).start()

    def _refresh_day(self, hours: int) -> None:
        """Фоновый сбор сводки «суток» (с каналом КАРМАНА)."""
        try:
            data = self._day_snapshot(hours, with_prompts=True)
        except Exception as exc:  # noqa: BLE001 — сбор не роняет мост
            try:
                self.core.log("СУТКИ: сводку не собрали: %s" % exc)
            except Exception:  # noqa: BLE001
                pass
            data = None
        finally:
            self._day_refreshing = False
        if data:
            self._day_cache = {"at": time.time(), "data": data}

    def _day_snapshot(self, hours: int, with_prompts: bool = False
                      ) -> dict[str, Any]:
        """Собрать сводку «суток» из существующих механизмов.

        ⚠️ Разделы областей — **канонические имена разделов КАРМАНА**
        (`MiniGen`, а не слаг `minigen`): по слагу сервис отвечает «пусто»,
        а это молчание вместо правды (живой случай 26.11).
        """
        settings = state.read_settings()
        try:
            store = prompts_mod.store_for(settings)
        except Exception:  # noqa: BLE001 — канал недоступен
            store = None
        try:
            areas = list(self.core.areas() or [])
        except Exception:  # noqa: BLE001 — области не прочитались
            areas = []
        sections: dict[str, str] = {}
        for area in areas:
            slug = str(area.get("slug") or "")
            # ⚠️ Главный десктоп (окно владельца) — не полоса: его раздел
            # КАРМАНА совпадает с разделом области «МОЗГ», и в списке разделов
            # он показался бы дважды.
            if area.get("is_main"):
                continue
            name = self._day_section(area, store)
            if slug and name:
                sections[slug] = name
        registry = fleet_mod.read_json(fleet_mod.registry_path(), None,
                                       "Реестр круга")
        prompts: dict[str, Any] = {}
        if with_prompts:
            prompts = self._day_prompts(store, sections, registry)
            self._day_prompts_cache = {"at": time.time(), "prompts": prompts}
        else:
            # ⚠️ Живые промты разделов **не зависят от окна** ⇒ при смене окна
            # они переиспользуются, а не читаются заново: переключение окна
            # остаётся мгновенным, и названия заданий не пропадают.
            cached = self._day_prompts_cache or {}
            if time.time() - float(cached.get("at") or 0) < DAY_PROMPTS_TTL:
                prompts = cached.get("prompts") or {}
        return day_mod.snapshot(self.core, hours=hours, prompts=prompts,
                                registry=registry, sections=sections)

    def _day_section(self, area: dict[str, Any], store: Any) -> str:
        """Раздел КАРМАНА для области — **каноническим именем**.

        ⚠️ Имя раздела в библиотеке каноническое (`MatricaRMZ`), а у области —
        слаг (`matricarmz2`). По слагу сервис отвечает «раздела нет» — а это
        молчание вместо правды (живой случай 26.11: по «minigen» приходило 0
        записей, по «MiniGen» — 11).

        ⚠️ У области бывает несколько кандидатов (слаг и поле `karman`):
        берём **первый, который есть в библиотеке**.
        """
        try:
            candidates = prompts_mod.area_sections(area, store)
        except Exception:  # noqa: BLE001 — канал недоступен
            candidates = []
        for name in candidates:
            clean = str(name or "").strip()
            if not clean:
                continue
            if store is None:
                return clean
            try:
                canonical = str(store.canonical_section(clean) or "")
            except Exception:  # noqa: BLE001 — список разделов недоступен
                canonical = ""
            if canonical:
                return canonical
        return ""

    def _day_prompts(self, store: Any, sections: dict[str, str],
                     registry: dict[str, Any]) -> dict[str, Any]:
        """Живые промты разделов — из канала КАРМАНА.

        ⚠️ Канал может не ответить (нет токена, нет сети, раздел неизвестен)
        — тогда у раздела пустой список и **человеческое пояснение**: молчать
        тут нельзя, иначе «не обслуживался» выглядел бы как правда.
        """
        names: list[str] = []
        for project in (registry.get("projects") or []):
            if isinstance(project, dict):
                name = str(project.get("section") or "").strip()
                if name and name not in names:
                    names.append(name)
        for name in sections.values():
            if name and name not in names:
                names.append(name)
        out: dict[str, Any] = {}
        for name in names:
            try:
                items = store.list_prompts(name)
            except Exception as exc:  # noqa: BLE001 — канал не ответил
                out[name] = {"prompts": [], "error": str(exc)}
                continue
            prompts: list[dict[str, Any]] = []
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                try:
                    pid = int(item.get("id") or 0)
                except (TypeError, ValueError):
                    continue
                if pid:
                    prompts.append({"id": pid,
                                    "title": str(item.get("title") or "")})
            out[name] = {"prompts": prompts, "error": ""}
        return out

    # ───────────────────────────────────────────────────────── ТИК-ТАК (D-274)
    #
    # Круглосуточный планировщик работы агентов. Логика — в `minigen_tick.py`
    # (перенесена из внешнего будильника без изменения поведения); мост даёт
    # службе источники (вердикты сторожа, области) и пишет журнал в базу
    # программы новым видом (`kind`) — по канону репозитория (промт #92).

    def start_tick_service(self) -> None:
        """Поток службы ТИК-ТАК.

        ⚠️ Служба **выключена по умолчанию** (настройка `tickEnabled`): решение
        владельца D-274 — сначала заработать, потом включить. Пока выключено,
        поток спит и ничего не трогает.

        ⚠️ Будильник на машине — **один**. Программа поднимает мост в двух
        экземплярах: окно (stdio) и фоновый режим (`--daemon`, автозапуск при
        входе в Windows). Без блокировки оба вели бы свой будильник ⇒ двойные
        посылки в одну нитку и два будильника одновременно (заказ владельца
        01.12: «давай уже с нового тиктака запустимся» — вместо двух будильников
        один). Кто взял блокировку — тот и будит; второй молчит, а в статусе
        видно, кто будильник.
        """
        if self._tick_thread is not None:
            return
        lock = tick_mod.alarm_lock()
        if not lock.acquire():
            try:
                self.core.log("ТИК-ТАК: будильник ведёт другой экземпляр программы — "
                              "этот молчит")
            except Exception:  # noqa: BLE001 — журнал программы не главное
                pass
            return
        self._tick_lock = lock
        self._tick_thread = threading.Thread(target=self._tick_loop,
                                             args=(self._tick_stop,), daemon=True)
        self._tick_thread.start()

    def _tick_loop(self, stop: threading.Event) -> None:
        """Цикл службы: раз в `tickIntervalSec` — проход планировщика."""
        last = 0.0
        while not stop.wait(1.0):
            try:
                settings = state.read_settings()
                if not settings.get(tick_mod.SETTING_ENABLED):
                    last = 0.0
                    continue
                try:
                    every = max(5, int(settings.get(tick_mod.SETTING_INTERVAL) or 30))
                except (TypeError, ValueError):
                    every = 30
                now = time.time()
                if last and (now - last) < every:
                    continue
                last = now
                self.run_tick(settings)
            except Exception as exc:  # noqa: BLE001 — служба не должна ронять программу
                try:
                    self.core.log("ТИК-ТАК: проход не удался: %s" % exc)
                except Exception:  # noqa: BLE001
                    pass

    def run_tick(self, settings: dict[str, Any] | None = None,
                 dry_run: bool = False) -> dict[str, Any]:
        """Один проход планировщика: обойти цели, разбудить готовых.

        Возвращает разбор прохода: `sent`, `skipped`, `errors`, `plan` и
        `entries` (подробности по каждой цели — из них пишется журнал).
        """
        settings = settings if settings is not None else state.read_settings()
        try:
            config = tick_mod.Config.from_settings(settings)
        except Exception as exc:  # noqa: BLE001 — цель задана неверно
            return {"ok": False, "error": "цели не прочитаны: %s" % exc}
        plan = self._tick_plan(settings)
        tick_state = tick_mod.State(tick_mod.STATE_FILE)
        # ⚠️ Журнал — **тихим**: stdout моста — это канал протокола (JSON-lines),
        # туда писать нельзя (окно разобрало бы строку как ответ).
        log = tick_mod.Log(tick_mod.LOG_FILE, quiet=True)
        sched = tick_mod.Scheduler(config, tick_state, log, dry_run=dry_run,
                                   sessions_provider=self._tick_sessions,
                                   watcher=self.mods.get("sessionwatch"),
                                   areas=self._tick_areas(), plan=plan)
        try:
            summary = sched.tick()
        except Exception as exc:  # noqa: BLE001 — проход не должен ронять службу
            log.error("проход не удался: %s" % exc)
            return {"ok": False, "error": str(exc)}
        sched.heartbeat(tick_mod.HEARTBEAT_FILE)
        self._tick_write_journal(summary.get("entries") or [], plan)
        why = str(plan.get("why") or "")
        try:
            self.core.log("ТИК-ТАК: проход — разбужено %d, пропущено %d, ошибок %d%s"
                          % (len(summary.get("sent") or []),
                             len(summary.get("skipped") or []),
                             int(summary.get("errors") or 0),
                             (" · " + why) if why else ""))
        except Exception:  # noqa: BLE001 — журнал программы не главное
            pass
        out = {"ok": True, "sent": list(summary.get("sent") or []),
               "skipped": [list(item) for item in (summary.get("skipped") or [])],
               "errors": int(summary.get("errors") or 0),
               "entries": list(summary.get("entries") or []),
               "plan": plan, "why": why}
        return out

    def _tick_write_journal(self, entries: list[dict[str, Any]],
                            plan: dict[str, Any]) -> None:
        """Журнал тика — в базу программы (новый вид `tick`)."""
        if not entries:
            return
        try:
            con = minigen_db.connect()
            try:
                tick_mod.write_journal(con, entries, plan)
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001 — журнал не главное
            try:
                self.core.log("ТИК-ТАК: журнал тиков не записан: %s" % exc)
            except Exception:  # noqa: BLE001
                pass

    def _tick_sessions(self) -> list[dict[str, Any]]:
        """Сессии машины с вердиктами сторожа — по ним выбираем «кого будить».

        ⚠️ Источник — **тот же** сторож, что у программы (`state.session_verdicts`),
        а не отдельный процесс: одна реализация правил.
        """
        rows: list[dict[str, Any]] = []
        try:
            areas = list(self.core.areas() or [])
        except Exception:  # noqa: BLE001 — области не прочитались
            return rows
        passports = self._tick_passport_sessions()
        for area in areas:
            slug = str((area or {}).get("slug") or "")
            if not slug:
                continue
            try:
                verdicts = state.session_verdicts(self.mods, area) or []
            except Exception:  # noqa: BLE001 — сторож молчит — молчим и мы
                continue
            for item in verdicts:
                if not isinstance(item, dict):
                    continue
                sid = str(item.get("session_id") or "")
                if not sid:
                    continue
                rows.append({"area": slug, "session_id": sid,
                             "verdict": str(item.get("verdict") or ""),
                             "reason": str(item.get("reason") or "")[:200],
                             "manager_thread": tick_manager_thread(
                                 self.core, str(item.get("title") or ""),
                                 passports.get(slug, ""), sid),
                             "session": item})
        return rows

    def _tick_passport_sessions(self) -> dict[str, str]:
        """Область → session_id Управляющего из паспорта (`manager::<область>`).

        ⚠️ Паспорт — канон указания на сессию Управляющего области; после правки
        от 02.12.2026 он сам перепривязывается на новую сессию при переносе нитки
        (`biblio` PR #353) ⇒ будильник бьёт в актуальную сессию, а не в архивную.
        """
        out: dict[str, str] = {}
        thread = self.mods.get("thread")
        if thread is None:
            return out
        try:
            areas = list(self.core.areas() or [])
        except Exception:  # noqa: BLE001 — области не прочитались
            return out
        for area in areas:
            slug = str((area or {}).get("slug") or "")
            if not slug:
                continue
            try:
                passport = thread.load_passport("manager::%s" % slug) or {}
            except Exception:  # noqa: BLE001 — паспорт недоступен — не помеха
                passport = {}
            sid = str(passport.get("session_id") or "")
            if sid:
                out[slug] = sid
        return out

    def _tick_areas(self) -> dict[str, Any]:
        """Области по слагу — сторожу нужна область, а не только слаг."""
        out: dict[str, Any] = {}
        try:
            for area in self.core.areas() or []:
                slug = str((area or {}).get("slug") or "")
                if slug:
                    out[slug] = area
        except Exception:  # noqa: BLE001
            pass
        return out

    def _tick_machine_load(self) -> dict[str, Any]:
        """Нагрузка машины (CPU, свободная память) — с кэшем."""
        cached = self._tick_load_cache or {}
        now = time.time()
        if now - float(cached.get("at") or 0) < TICK_LOAD_TTL:
            return dict(cached.get("load") or {})
        load: dict[str, Any] = {}
        try:
            snap = machine_mod.snapshot(self.core)
            load = dict(snap.get("load") or {})
        except Exception:  # noqa: BLE001 — замер не удался ⇒ считаем, что нагрузки нет
            load = {}
        self._tick_load_cache = {"at": now, "load": load}
        return load

    def _tick_free_places(self) -> int:
        """Сколько мест свободно на машине — по данным флота (с кэшем)."""
        cached = self._tick_free_cache or {}
        now = time.time()
        if now - float(cached.get("at") or 0) < TICK_FREE_TTL:
            return int(cached.get("free") or 0)
        free = 0
        try:
            snap = fleet_mod.snapshot(self.core)
            free = int(snap.get("free") or 0)
        except Exception:  # noqa: BLE001 — флот не прочитан ⇒ мест не знаем
            free = 0
        self._tick_free_cache = {"at": now, "free": free}
        return free

    def _tick_plan(self, settings: dict[str, Any]) -> dict[str, Any]:
        """План адаптации: частота и число целей — по нагрузке и местам."""
        if not settings.get(tick_mod.SETTING_ADAPTIVE, True):
            return {"mode": "обычный", "factor": 1, "maxTargets": 0, "why": "",
                    "cpu": 0, "ramFreeMb": 0, "free": 0}
        return tick_mod.adaptive_plan(self._tick_machine_load(),
                                      self._tick_free_places(), settings)

    # ── команды окна и инструментов нейросети ──────────────────────────────

    def cmd_tick_get(self, args: dict[str, Any]) -> dict[str, Any]:
        """Настройки ТИК-ТАК: цели, режим адаптации, пороги."""
        settings = state.read_settings()
        try:
            config = tick_mod.Config.from_settings(settings)
        except Exception as exc:  # noqa: BLE001 — цель задана неверно
            return {"ok": False, "error": "цели не прочитаны: %s" % exc}
        return {
            "ok": True,
            "enabled": bool(settings.get(tick_mod.SETTING_ENABLED)),
            "adaptive": bool(settings.get(tick_mod.SETTING_ADAPTIVE, True)),
            "intervalSec": int(settings.get(tick_mod.SETTING_INTERVAL) or 30),
            "targets": [target.view() for target in config.targets],
            "thresholds": {
                "cpuHigh": int(settings.get(tick_mod.SETTING_CPU_HIGH)
                               or tick_mod.DEFAULT_CPU_HIGH),
                "ramLowMb": int(settings.get(tick_mod.SETTING_RAM_LOW)
                                or tick_mod.DEFAULT_RAM_LOW_MB),
                "minFreePlaces": int(settings.get(tick_mod.SETTING_MIN_FREE)
                                     or tick_mod.DEFAULT_MIN_FREE_PLACES),
            },
        }

    def cmd_tick_set(self, args: dict[str, Any]) -> dict[str, Any]:
        """Записать настройки ТИК-ТАК — в том числе **промт цели**.

        ⚠️ Цели проверяются **до** записи: плохой интервал или цель без
        области ⇒ отказ с причиной, а не тихая поломка службы.

        ⚠️ Правка одной цели (`target` + поля) — обычное дело: так управляющий
        агент меняет работу планировщика в течение суток (заказ владельца).
        """
        args = args or {}
        patch: dict[str, Any] = {}
        if "enabled" in args:
            # ⚠️ Главный переключатель службы — **решение владельца** (D-274):
            # включать и выключать круглосуточный будильник может только он
            # (кнопка во вкладке «ТИК-ТАК»), а управляющий агент — нет.
            return {"ok": False,
                    "error": "включение и выключение самой службы — решение "
                             "владельца (во вкладке «ТИК-ТАК»)"}
        if "adaptive" in args:
            patch[tick_mod.SETTING_ADAPTIVE] = bool(args.get("adaptive"))
        if "intervalSec" in args:
            try:
                every = int(args.get("intervalSec") or 0)
            except (TypeError, ValueError):
                return {"ok": False, "error": "интервал прохода должен быть числом"}
            if every < 5 or every > 3600:
                return {"ok": False, "error": "интервал прохода — от 5 с до 1 ч"}
            patch[tick_mod.SETTING_INTERVAL] = every
        for key, setting, low, high in (
                ("cpuHigh", tick_mod.SETTING_CPU_HIGH, 1, 100),
                ("ramLowMb", tick_mod.SETTING_RAM_LOW, 0, 1024 * 1024),
                ("minFreePlaces", tick_mod.SETTING_MIN_FREE, 0, 100)):
            if key not in args:
                continue
            try:
                value = int(args.get(key) or 0)
            except (TypeError, ValueError):
                return {"ok": False, "error": "%s должен быть числом" % key}
            if not (low <= value <= high):
                return {"ok": False, "error": "%s — от %d до %d" % (key, low, high)}
            patch[setting] = value
        if args.get("targets") is not None:
            raw_targets = args.get("targets")
            if not isinstance(raw_targets, list):
                return {"ok": False, "error": "цели должны быть списком"}
            try:
                for item in raw_targets:
                    tick_mod.Target.from_dict(item)
            except (ValueError, TypeError) as exc:
                return {"ok": False, "error": str(exc)}
            patch[tick_mod.SETTING_TARGETS] = raw_targets
        elif args.get("target") is not None:
            patched, err = self._tick_patch_target(args)
            if err:
                return {"ok": False, "error": err}
            patch[tick_mod.SETTING_TARGETS] = patched
        if not patch:
            return {"ok": False, "error": "нечего менять"}
        state.write_settings(patch)
        return self.cmd_tick_get({})

    def _tick_patch_target(self, args: dict[str, Any]) -> tuple[list[Any], str]:
        """Правка одной цели (чаще всего — промта). Возвращает (цели, ошибка)."""
        name = str(args.get("target") or "").strip()
        if not name:
            return [], "не указана цель"
        settings = state.read_settings()
        current = [dict(item) for item in (settings.get(tick_mod.SETTING_TARGETS) or [])
                   if isinstance(item, dict)]
        found = None
        for item in current:
            if str(item.get("name") or "") == name:
                found = item
                break
        if found is None:
            return [], "нет такой цели: %s" % name
        for arg, field in (("message", "message"), ("interval", "interval"),
                           ("targetEnabled", "enabled"),
                           ("quiet_hours", "quiet_hours"),
                           ("max_per_hour", "max_per_hour"),
                           ("jitter_sec", "jitter_sec"), ("area", "area"),
                           ("session", "session"), ("force", "force"),
                           ("check_verdict", "check_verdict"),
                           ("wake_verdicts", "wake_verdicts")):
            if arg in args:
                found[field] = args.get(arg)
        try:
            target = tick_mod.Target.from_dict(found)
        except (ValueError, TypeError) as exc:
            return [], str(exc)
        return [target.to_dict() if str(item.get("name") or "") == name else item
                for item in current], ""

    def cmd_tick_enable(self, args: dict[str, Any]) -> dict[str, Any]:
        """Включить или выключить **саму службу** ТИК-ТАК.

        ⚠️ Это решение **владельца** (решение D-274): поэтому команда живёт
        отдельно от `tick.set` — управляющий агент настроек целей и промтов
        меняет сам, а круглосуточный будильник включает хозяин (кнопка во
        вкладке «ТИК-ТАК»).
        """
        args = args or {}
        if "on" not in args:
            return {"ok": False, "error": "нужно on: true или on: false"}
        on = bool(args.get("on"))
        state.write_settings({tick_mod.SETTING_ENABLED: on})
        try:
            self.core.log("ТИК-ТАК: служба %s (решение владельца)"
                          % ("включена" if on else "выключена"))
        except Exception:  # noqa: BLE001 — журнал программы не главное
            pass
        return self.cmd_tick_get({})

    def cmd_tick_run(self, args: dict[str, Any]) -> dict[str, Any]:
        """Проход планировщика **сейчас** (кнопка «Проход сейчас»).

        ⚠️ Проход идёт **даже если служба выключена**: это явное действие
        владельца (или управляющего агента), а не работа фонового потока.
        """
        args = args or {}
        result = self.run_tick(dry_run=bool(args.get("dry_run")))
        if not result.get("ok"):
            return result
        return {"ok": True, "sent": result.get("sent") or [],
                "skipped": result.get("skipped") or [],
                "errors": result.get("errors") or 0,
                "entries": result.get("entries") or [],
                "plan": result.get("plan") or {},
                "why": result.get("why") or ""}

    def cmd_tick_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Состояние службы: жив или молчит, последний пульс, последние тики."""
        args = args or {}
        try:
            limit = int(args.get("limit") or 40)
        except (TypeError, ValueError):
            limit = 40
        settings = state.read_settings()
        service = tick_mod.heartbeat_state()
        journal: list[dict[str, Any]] = []
        experience: list[dict[str, Any]] = []
        try:
            con = minigen_db.connect()
            try:
                journal = tick_mod.journal_tail(con, limit)
                experience = tick_mod.experience_list(con, limit)
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001 — базы может не быть
            journal = []
            experience = []
        plan = self._tick_plan(settings)
        return {"ok": True,
                "enabled": bool(settings.get(tick_mod.SETTING_ENABLED)),
                "adaptive": bool(settings.get(tick_mod.SETTING_ADAPTIVE, True)),
                "service": service, "plan": plan,
                "alarm": tick_mod.alarm_owner(),
                "journal": journal, "experience": experience}

    def cmd_tick_experience(self, args: dict[str, Any]) -> dict[str, Any]:
        """Накопленный опыт планировщика: прочитать или записать заметку.

        ⚠️ Это **место, где опыт копится**, а не отдельная подсистема памяти:
        запись в базе программы новым видом (`tick-experience`). Опыт читает
        управляющий агент и решает по нему, кого будить и что писать в промт.
        """
        args = args or {}
        action = str(args.get("action") or "list").strip().lower()
        try:
            con = minigen_db.connect()
            try:
                if action == "add":
                    text = str(args.get("text") or "").strip()
                    if not text:
                        return {"ok": False, "error": "пустая заметка"}
                    return tick_mod.add_experience(con, text,
                                                   str(args.get("target") or ""),
                                                   str(args.get("outcome") or ""))
                try:
                    limit = int(args.get("limit") or 50)
                except (TypeError, ValueError):
                    limit = 50
                return {"ok": True, "experience": tick_mod.experience_list(con, limit)}
            finally:
                con.close()
        except Exception as exc:  # noqa: BLE001 — базы может не быть
            return {"ok": False, "error": str(exc)}

    def _review_ready(self) -> int | None:
        """Сколько PR круга готовы к мержу — **если очередь уже посчитана**.

        ⚠️ Очередь PR — это восемь вызовов `gh`, а вкладка «Флот» обновляется
        каждые десять секунд: считать её там было бы дорого. Поэтому число
        берётся из уже посчитанной очереди, а если её ещё нет — поля в
        сводке не будет вовсе (лучше не показать, чем показать пустое).
        """
        cached = self._review_cache or {}
        data = cached.get("data") or {}
        if not data:
            return None
        if time.time() - float(cached.get("at") or 0) >= REVIEW_CACHE_TTL:
            return None
        try:
            return int(data.get("ready") or 0)
        except (TypeError, ValueError):
            return None

    # ──────────────────────────────────────── очередь готовых PR круга
    def _review_queue(self, force: bool = False) -> dict[str, Any]:
        """Очередь PR круга — снимок в памяти, обновление **в фоне**.

        ⚠️ **Мост не должен висеть на сети** (промт КАРМАНА #392): очередь —
        это десятки вызовов `gh` (по два на проект круга), а мост обслуживает
        окно построчно: зависший `gh` заморозил бы всё окно. Поэтому окно
        получает **последний снимок сразу**, а обновление идёт в фоне.

        ⚠️ Снимок протухает за `REVIEW_CACHE_TTL` секунд; окно показывает его
        возраст («обновлено N с назад»), чтобы владелец видел свежесть данных.
        """
        now = time.time()
        cached = self._review_cache or {}
        data = cached.get("data") or {}
        at = float(cached.get("at") or 0.0)
        fresh = bool(data) and (now - at) < REVIEW_CACHE_TTL
        if not data:
            # Первый снимок: считаем на месте — окно ждёт первую картинку, а
            # пустая очередь выглядела бы как «у круга нет PR».
            self._refresh_review_queue()
            cached = self._review_cache or {}
            data = cached.get("data") or {}
            at = float(cached.get("at") or 0.0)
        elif (force or not fresh) and not self._review_refreshing:
            self._review_refreshing = True
            threading.Thread(target=self._refresh_review_queue, daemon=True).start()
        out = dict(data)
        out["at"] = at
        out["age"] = max(0, int(now - at))
        out["refreshing"] = bool(self._review_refreshing)
        return out

    def _refresh_review_queue(self) -> None:
        """Пересчитать очередь PR круга (в фоне) и положить в кэш."""
        try:
            registry = fleet_mod.read_json(fleet_mod.registry_path(), None,
                                           "Реестр круга")
            data = review_mod.queue(registry)
            self._review_cache = {"at": time.time(), "data": data}
        except Exception as exc:  # noqa: BLE001 — сеть отвалилась — снимок прежний
            # ⚠️ Пустая очередь без причины — это ложь («у круга нет PR»).
            # Поэтому при сбое снимок помечается словами.
            self._review_cache = {"at": time.time(), "data": {
                "items": [], "merged": [], "unreadable": [],
                "total": 0, "ready": 0,
                "notes": ["очередь PR круга не посчитана: %s" % (exc or "причина неизвестна")],
            }}
        finally:
            self._review_refreshing = False

    def _invalidate_review_queue(self) -> None:
        """Сбросить снимок очереди — следующий вопрос посчитает заново.

        ⚠️ После мержа старый снимок врал: слитый PR ещё минуту висел в
        очереди как «сливается» (промт КАРМАНА #392).
        """
        self._review_cache = {"at": 0.0, "data": {}}

    def cmd_review_queue(self, args: dict[str, Any]) -> dict[str, Any]:
        """Очередь PR круга — **только чтение**.

        Заказ владельца (30.11): вкладка «На проверку» — «сколько готовых PR
        ждут решения». ⚠️ **Мерж и выкладка — решение владельца**: команда
        ничего не сливает и не закрывает, она только читает.

        ⚠️ `{"force": true}` — пересчитать снимок сейчас (кнопка «Обновить»).
        """
        force = bool(args.get("force"))
        return self._review_queue(force=force)

    def _queue_has_pr(self, repo: str, number: int) -> bool | None:
        """Есть ли такой PR в снимке очереди (`None` — снимка нет, не знаем).

        ⚠️ Промт КАРМАНА #511: кнопка «Слить» должна отказывать и с причиной
        «это не тот PR». Проверка идёт **по тому снимку, который владелец видел**
        ⇒ мёржится ровно то, что показано.
        """
        data = (self._review_cache or {}).get("data") or {}
        items = data.get("items") or []
        if not items:
            return None
        target = str(repo or "").strip().lower()
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                item_number = int(item.get("number") or 0)
            except (TypeError, ValueError):
                item_number = 0
            if item_number != number:
                continue
            item_repo = str(item.get("repo") or "").strip().lower()
            if not target or not item_repo or item_repo == target:
                return True
        return False

    def cmd_review_merge(self, args: dict[str, Any]) -> dict[str, Any]:
        """Слить PR круга — **по кнопке владельца** (вкладка «На проверку»).

        ⚠️ Решение остаётся за человеком: мёржит он сам, кнопкой в окне.
        Программа проверяет перед мержем и отказывает с причиной: PR не из
        круга, PR не открыт, проверки CI не зелёные, это не тот PR.

        ⚠️ Мерж — **только squash**, без `--admin` и без `--delete-branch`:
        ветку сносит человек руками (канон проекта).

        ⚠️ После мержа снимок очереди **сбрасывается**: старый снимок врал —
        слитый PR ещё минуту висел в очереди как «сливается» (промт КАРМАНА
        #392).
        """
        repo = str(args.get("repo") or "")
        try:
            number = int(args.get("number") or 0)
        except (TypeError, ValueError):
            number = 0
        # ⚠️ Сначала — «это не тот PR»: в очереди, которую видел владелец, его
        # нет. Мержить то, чего не показывали, нельзя.
        if self._queue_has_pr(repo, number) is False:
            return {"ok": False, "merged": False,
                    "error": "это не тот PR: №%d в %s нет в очереди круга "
                             "(возможно, его уже слили или он не открыт)"
                             % (number, repo),
                    "pr": {}}
        registry = fleet_mod.read_json(fleet_mod.registry_path(), None,
                                       "Реестр круга")
        out = review_mod.merge(repo, number, registry)
        if out.get("merged"):
            self._invalidate_review_queue()
        return out

    # ──────────────────────────────────────────────────── вопросы владельца
    def cmd_questions_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Вопросы владельца: открытые и решённые (файл на машине).

        ⚠️ Файла нет или он битый — честный пустой список и причина в
        `note`: выдуманных вопросов не бывает.
        """
        try:
            return questions_mod.questions_list()
        except Exception as exc:  # noqa: BLE001
            return {"questions": [], "error": "вопросы не прочитаны: %s" % exc}

    def cmd_questions_answer(self, args: dict[str, Any]) -> dict[str, Any]:
        """Ответить на вопрос владельца (кнопка во вкладке «Вопросы»).

        ⚠️ Ответ обязан быть **ровно одним** из вариантов вопроса: иначе —
        отказ с понятной причиной, а файл не трогаем.
        """
        try:
            return questions_mod.questions_answer(
                str(args.get("id") or ""), str(args.get("answer") or ""))
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "question": {},
                    "error": "ответ не записан: %s" % exc}

    # ────────────────────────────────────────────── «Хранилище промтов»
    def _prompt_store(self) -> Any:
        """Провайдер хранилища по настройке окна (база или внешний ресурс)."""
        return prompts_mod.store_for(state.read_settings())

    def _prompt_targets(self) -> list[dict[str, Any]]:
        """Области, куда можно отдать промт (раздел промта = проект области)."""
        out: list[dict[str, Any]] = []
        try:
            areas = self.core.areas()
        except Exception:  # noqa: BLE001
            return out
        for area in areas:
            # ⚠️ Главный десктоп — личное окно владельца: промты флота в него
            # не отдаём (у него свой раздел «Мозг» и живые личные сессии).
            if area.get("is_main"):
                continue
            busy = False
            try:
                for verdict in state.session_verdicts(self.mods, area) or []:
                    if str(verdict.get("verdict") or "") in ("работает", "ход завис"):
                        busy = True
                        break
            except Exception:  # noqa: BLE001
                busy = False
            out.append({
                "slug": area.get("slug") or "",
                "title": area.get("title") or area.get("slug") or "",
                "section": area.get("karman") or area.get("slug") or "",
                "busy": busy,
            })
        return out

    def _prompt_records(self, store: Any, project: str = "",
                        include_archived: bool = False,
                        only_archived: bool = False
                        ) -> list[dict[str, Any]]:
        """Промты выбранного хранилища с пометками владельца."""
        try:
            records = store.list_prompts(project, include_archived=include_archived,
                                         only_archived=only_archived)
        except prompts_mod.KarmanUnavailable as exc:
            raise ValueError("внешний ресурс не отдал промты: %s" % exc)
        except prompts_mod.UnknownSection as exc:
            raise ValueError("внешний ресурс: %s" % exc)
        for record in records:
            record["auto"] = prompts_mod.get_mark(
                record.get("source", ""), record.get("project", ""),
                record.get("id", ""))
        return records

    def cmd_prompts_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Снимок хранилища: место, разделы, промты и области-получатели.

        Ничего не меняет: это чтение, а не действие.
        """
        settings = state.read_settings()
        store = self._prompt_store()
        project = str(args.get("project") or "").strip()
        # Вид: `live` (живые), `archived` (архив) или `all` (и те и другие).
        view = str(args.get("view") or "live").strip().lower()
        if view not in ("live", "archived", "all"):
            view = "live"
        include_archived = view in ("archived", "all")
        only_archived = view == "archived"
        info: dict[str, Any] = {
            "kind": store.kind,
            "label": store.label,
            "location": store.location(),
            "ok": True,
            "reason": "",
            "sections": [],
        }
        prompts: list[dict[str, Any]] = []
        try:
            status = store.status()
            info["ok"] = bool(status.get("ok"))
            info["reason"] = str(status.get("reason") or "")
            info["sections"] = list(status.get("sections") or [])
            prompts = self._prompt_records(store, project,
                                           include_archived=include_archived,
                                           only_archived=only_archived)
        except prompts_mod.KarmanUnavailable as exc:
            info["ok"] = False
            info["reason"] = "внешний ресурс недоступен: %s" % exc
        except prompts_mod.UnknownSection as exc:
            info["ok"] = False
            info["reason"] = "внешний ресурс: %s" % exc
        except ValueError as exc:
            info["ok"] = False
            info["reason"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            info["ok"] = False
            info["reason"] = "хранилище не отдало промты: %s" % exc
        return {
            "store": info,
            "prompts": prompts,
            "targets": self._prompt_targets(),
            "auto_dispatch": bool(settings.get("promptAutoDispatch")),
            "view": view,
        }

    def cmd_prompts_save(self, args: dict[str, Any]) -> dict[str, Any]:
        """Положить промт в хранилище (локальная база или внешний ресурс)."""
        store = self._prompt_store()
        res = store.save(str(args.get("project") or ""),
                         str(args.get("title") or ""),
                         str(args.get("body") or ""))
        if res.get("ok"):
            self.core.log("ПРОМТЫ: промт сохранён (%s)" % res.get("project"))
        return res

    def cmd_prompts_archive(self, args: dict[str, Any]) -> dict[str, Any]:
        """Архивировать выполненный промт (архив = сделано).

        `archived: false` — вернуть из архива (архив не удаление: заданный
        по ошибке промт должен вернуться в оборот).
        """
        store = self._prompt_store()
        archived = bool(args.get("archived", True))
        res = store.archive(str(args.get("id") or ""),
                            str(args.get("project") or ""), archived=archived)
        if res.get("ok"):
            self.core.log("ПРОМТЫ: промт %s %s"
                          % (args.get("id") or "",
                             "архивирован" if archived else "возвращён из архива"))
        return res

    def cmd_prompts_mark(self, args: dict[str, Any]) -> dict[str, Any]:
        """Пометить промт как «раздавать автоматически» (или снять пометку).

        Помечает только владелец: без пометки автораздача не трогает промт.
        """
        prompt_id = str(args.get("id") or "")
        project = str(args.get("project") or "")
        auto = bool(args.get("auto"))
        if not prompt_id:
            return {"ok": False, "error": "не указан промт"}
        res = prompts_mod.set_mark(self._prompt_store().kind, project,
                                   prompt_id, auto)
        if res.get("ok"):
            self.core.log("ПРОМТЫ: промт %s помечен как %s"
                          % (prompt_id, "автоматический" if auto else "обычный"))
        return res

    def cmd_prompts_dispatch(self, args: dict[str, Any]) -> dict[str, Any]:
        """Отдать промт в рабочую область проекта.

        Опасное действие: тратит очки аккаунта области и открывает работу.
        Проверка раздела — обязательная: раздел промта должен совпадать с
        проектом области, иначе задание уедет не туда.
        """
        store = self._prompt_store()
        prompt_id = str(args.get("id") or "")
        area_slug = str(args.get("area") or "")
        if not prompt_id or not area_slug:
            return {"ok": False, "error": "нужен промт и область"}
        area = self._area(area_slug)
        records = self._prompt_records(store)
        record = next((item for item in records if item.get("id") == prompt_id), None)
        if record is None:
            return {"ok": False, "error": "такого промта в хранилище нет"}
        plan = prompts_mod.find_plan(records, record)
        res = prompts_mod.dispatch_to_area(self.mods, area, record, plan, store)
        if res.get("ok"):
            prompts_mod.mark_dispatched(record.get("source", ""),
                                        record.get("project", ""), prompt_id,
                                        area_slug)
            self.core.log("ПРОМТЫ: промт %s отдан в область %s"
                          % (prompt_id, area_slug))
        return res

    # ───────────────────────────────────────────── совет специалистов
    def cmd_council_read(self, args: dict[str, Any]) -> dict[str, Any]:
        """Совет специалистов: кто в нём есть и что каждый оценивает.

        Только чтение: реестр ролей лежит в репозитории программы, а
        одобренные владельцем — в состоянии программы.
        """
        registry = council_mod.registry()
        roles = []
        for item in council_mod.roles():
            roles.append({
                "slug": item.get("slug"),
                "title": item.get("title"),
                "kind": item.get("kind"),
                "tools": list(item.get("tools") or []),
                "mandatory_when": item.get("mandatory_when") or "",
                "brief": (council_mod.brief_of(item) or "")[:1500],
            })
        return {"title": registry.get("title") or "Совет специалистов",
                "count": len(roles), "roles": roles}

    def cmd_council_add_role(self, args: dict[str, Any]) -> dict[str, Any]:
        """Добавить роль в совет — только после решения владельца.

        Роль попадает в состояние программы (не в репозиторий: правки кода —
        только веткой и PR).
        """
        res = council_mod.add_role(str(args.get("slug") or ""),
                                   str(args.get("title") or ""),
                                   str(args.get("role") or ""),
                                   str(args.get("why") or ""))
        if res.get("ok"):
            self.core.log("СОВЕТ: владелец добавил специалиста «%s»"
                          % res.get("title"))
        return res

    def cmd_present_save(self, args: dict[str, Any]) -> dict[str, Any]:
        """Сохранить итог для владельца отдельным файлом (артефакт)."""
        title = str(args.get("title") or "итог").strip()
        text = str(args.get("text") or "").strip()
        if not text:
            return {"ok": False, "error": "пустой текст"}
        folder = state.GUI_HOME / "presentations"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^A-Za-z0-9._-]+", "-", title)[:60].strip("-") or "itog"
            path = folder / ("%s-%s.md" % (time.strftime("%Y-%m-%d-%H%M%S"), safe))
            path.write_text(text, encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "error": "не сохранилось: %s" % exc}
        self.core.log("СОВЕТ: итог сохранён (%s)" % path.name)
        return {"ok": True, "path": str(path)}

    # ──────────────────────────────────────────────────────────── заявки
    def _known_projects(self) -> list[dict[str, Any]]:
        """Проекты, которые зачитка может относиться к.

        Три источника: области «МиниГена», локальные репозитории и разделы
        КАРМАНА. Порядок не важен — важно, что список полный: по нему
        решается, «подходит существующий проект или нужен новый».
        """
        projects: list[dict[str, Any]] = []
        seen: set[str] = set()

        def add(slug: str, title: str, keywords: Any = ()) -> None:
            name = (slug or "").strip()
            if not name or name.lower() in seen:
                return
            seen.add(name.lower())
            words = [str(word) for word in (keywords or []) if str(word).strip()]
            projects.append({"slug": name, "title": (title or name).strip(),
                             "keywords": words})

        try:
            for item in state.read_projects().get("projects") or []:
                add(str(item.get("slug") or ""), str(item.get("title") or ""),
                    [str(item.get("karman") or ""), str(item.get("folder") or "")])
        except Exception:  # noqa: BLE001
            pass
        try:
            for repo in repos_mod.list_repos(detail=False):
                add(repo["name"], repo["name"])
        except Exception:  # noqa: BLE001
            pass
        try:
            code, sections = karman_mod.list_sections()
            if code == 200:
                for name in sections:
                    add(name, name)
        except Exception:  # noqa: BLE001
            pass
        return projects

    def cmd_ingest_draft(self, args: dict[str, Any]) -> dict[str, Any]:
        """Черновик заявки по зачитке: проект, разделы, чего не хватает.

        Саму зачитку превращает в текст нейросеть — мост даёт ей каркас
        (разделы канона) и подсказку, в каком проекте это, вероятно, живёт.
        """
        text = str(args.get("text") or "").strip()
        if not text:
            return {"error": "пустая зачитка"}
        projects = self._known_projects()
        guess = ingest.guess_project(text, projects)
        title = str(args.get("title") or "").strip() or _title_from(text)
        wanted = str(args.get("project") or "").strip()
        if wanted:
            known = next((p for p in projects
                          if p["slug"].lower() == wanted.lower()), None)
            guess = {"slug": wanted, "title": known["title"] if known else wanted,
                     "confidence": 1.0, "known": known is not None,
                     "evidence": ["задан владельцем"]}
        skeleton = ingest.render_request({
            "title": title,
            "project": guess["slug"],
            "summary": "<одна фраза: что должно измениться>",
            "Что сделать": "<пронумерованные пункты: что именно сделать — проверяемыми действиями>",
            "Контекст": "<что уже есть в проекте (файлы, модули); чего не хватает>",
            "План": "<3–7 шагов, у каждого — проверяемый результат>",
            "Критерии приёмки": "<- [ ] проверяемый пункт (тест, команда, сценарий)>",
            "Риски и открытые вопросы": "<что может помешать; что не сказано; чьё решение нужно>",
            "Источник": "<зачитка владельца, дата>",
        })
        return {
            "ok": True,
            "title": title,
            "project": guess,
            "projects": [{"slug": p["slug"], "title": p["title"]} for p in projects],
            "sections": list(ingest.SECTIONS),
            "skeleton": skeleton,
            "missing": ingest.missing_sections({
                "Что сделать": "<пункт>", "План": "<шаг>",
                "Критерии приёмки": "<пункт>"}),
            "hint": ("Заполни разделы и сохрани через ingest.save. Проект: %s%s. "
                     "Если ни один проект не подошёл — придумай новый (латиница, "
                     "коротко) и напиши его в поле project."
                     % (guess["slug"] or "<новый>",
                        " (уверенность %.2f)" % guess["confidence"]
                        if guess["confidence"] else "")),
        }

    def cmd_ingest_save(self, args: dict[str, Any]) -> dict[str, Any]:
        """Сохранить заявку: в репозиторий агента и в раздел КАРМАНА."""
        agent = str(args.get("agent") or "ideas").strip() or "ideas"
        body = str(args.get("body") or "")
        title = str(args.get("title") or "").strip()
        project = str(args.get("project") or "").strip()
        summary = str(args.get("summary") or "").strip()

        parsed = ingest.parse_request(body) if body else {}
        draft: dict[str, Any] = {
            "title": title or str(parsed.get("title") or ""),
            "project": project or str(parsed.get("проект") or ""),
            "summary": summary or str(parsed.get("суть") or ""),
        }
        sections = parsed.get("sections") or {}
        given = args.get("sections")
        if isinstance(given, dict):
            sections = {**sections, **{str(k): str(v) for k, v in given.items()}}
        for name in ingest.SECTIONS:
            value = str(given.get(name) if isinstance(given, dict) and name in given
                        else sections.get(name) or "").strip()
            if value:
                draft[name] = value
        if not draft.get("Что сделать"):
            return {"error": "заявка без раздела «Что сделать» — нечего сохранять"}
        missing = ingest.missing_sections(draft)
        text = ingest.render_request(draft)
        folder = (draft.get("project") or "без-проекта").strip()
        filename = ingest.request_filename(draft, time.strftime("%Y-%m-%d"))
        saved = agents_mod.save_request(agent, folder, filename, text)
        if saved.get("error"):
            return saved
        published = self._publish_to_karman(draft.get("project") or folder,
                                            draft.get("title") or "", text)
        return {
            "ok": True,
            "agent": agent,
            "project": draft.get("project") or "",
            "path": saved.get("path"),
            "repo": saved.get("repo"),
            "committed": saved.get("committed"),
            "missing": missing,
            "karman": published,
            "text": text,
        }

    def _publish_to_karman(self, project: str, title: str, text: str) -> dict[str, Any]:
        """Положить заявку в раздел КАРМАНА (раздел заводится, если его нет)."""
        name = (project or "").strip()
        if not name:
            return {"published": False, "reason": "проект не указан — раздел неизвестен"}
        status = karman_mod.status()
        if not status.get("has_secret"):
            return {"published": False,
                    "reason": status.get("reason") or "канал КАРМАНА не настроен"}
        existing = _published_prompt_id(name, title, text)
        if existing:
            return {"published": True, "http": 200, "project": name,
                    "id": existing, "duplicate": True}
        code, payload = karman_mod.ensure_project(name)
        if code != 200:
            return {"published": False, "http": code, "project": name,
                    "reason": "раздел не заведён: %s" % karman_mod.explain(code)}
        code, payload = karman_mod.publish(name, title, text)
        if code not in (200, 201):
            return {"published": False, "http": code, "project": name,
                    "reason": "промт не записан: %s" % karman_mod.explain(code)}
        return {"published": True, "http": code, "project": name,
                "id": payload.get("id"), "added": payload.get("added")}

    # ────────────────────────────────────────────── чужие репозитории (чтение)
    def cmd_repos_list(self, args: dict[str, Any]) -> dict[str, Any]:
        """Репозитории рабочего пространства — читать можно, менять нельзя."""
        return {"repos": repos_mod.list_repos()}

    def cmd_repos_read(self, args: dict[str, Any]) -> dict[str, Any]:
        """Прочитать файл чужого репозитория (секреты закрыты)."""
        return repos_mod.read_file(str(args.get("repo") or ""),
                                   str(args.get("path") or ""),
                                   int(args.get("start_line") or 0),
                                   int(args.get("end_line") or 0))

    def cmd_repos_profile(self, args: dict[str, Any]) -> dict[str, Any]:
        """«Почерк» проекта: README, конституция, языки — чтобы попасть в стиль."""
        return repos_mod.profile(str(args.get("repo") or ""))

    # ──────────────────────────────────────────────────────────── демоны
    def cmd_program_version(self, args: dict[str, Any]) -> dict[str, Any]:
        return state.jsonable(state.program_version())

    # ─────────────────────────────────────────────────── модель нейросети
    def cmd_model_catalog(self, args: dict[str, Any]) -> dict[str, Any]:
        """Каталог моделей области — с **родными** настройками платформы.

        Оператор выбирает в интерфейсе ровно то, что платформа объявляет:
        окна контекста (`contextWindowOptions`), уровни эффорта
        (`thinking.effortOptions`), варианты мышления. Ничего не выдумано —
        поэтому список будет верным и для другой платформы, когда появится.
        """
        settings = state.read_settings()
        area = str(args.get("area") or settings.get("modelArea") or "minigen")
        try:
            cat = provider_mod.catalog(area)
        except provider_mod.ProviderUnavailable as exc:
            return {"error": str(exc)}
        try:
            eff = provider_mod.effective(area, settings)
        except provider_mod.ProviderUnavailable:
            eff = {}
        out = state.jsonable(cat)
        out["effective"] = state.jsonable(eff)
        out["area"] = area
        return out

    def cmd_model_apply(self, args: dict[str, Any]) -> dict[str, Any]:
        """Разложить выбранные модель/контекст/эффорт по рабочим областям.

        Пишем **нативными** ключами (`defaultModel`,
        `defaultModelContextWindow`, `defaultModelThinking.effort`) — так, как
        это объявляет сама платформа, чтобы рантайм принял без возражений.
        """
        settings = state.read_settings()
        area = str(args.get("area") or settings.get("modelArea") or "minigen")
        try:
            eff = provider_mod.effective(area, {**settings, **{
                k: v for k, v in (args or {}).items()
                if k in ("model", "modelContext", "modelEffort")}})
        except provider_mod.ProviderUnavailable as exc:
            return {"error": str(exc)}
        slugs = [str(s) for s in (args.get("areas") or []) if str(s).strip()]
        if not slugs:
            slugs = [a["slug"] for a in self.mods["core"].areas()]
        res = provider_mod.apply_to_areas(
            slugs, eff["model"], int(eff.get("context") or 0),
            str(eff.get("effort") or ""), str(eff.get("variant") or ""))
        res["effective"] = state.jsonable(eff)
        self.core.log("Панель «МиниГен»: настройки модели %s (контекст %s, эффорт %s) "
                      "применены к областям: %d" % (eff["model"], eff.get("context"),
                                                   eff.get("effort"),
                                                   res.get("changed") or 0))
        return state.jsonable(res)

    def cmd_daemons_status(self, args: dict[str, Any]) -> dict[str, Any]:
        return state.jsonable(daemons.status())

    # ─────────────────────────────── обслуживание главного десктопа
    #
    # ⚠️ Заказ владельца 07.12.2026: обслуживание главного десктопа переведено
    # на лайт-версию, и переключать это вручную (правкой файла) — неправильно.
    # Кнопка в панели делает ровно то же, что окно лайт-версии: ставит маркер
    # `minigen-account-owner.json` и поднимает/опускает службу лайт-версии.

    def cmd_owner_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """Кто ведёт обслуживание главного десктопа сейчас."""
        return state.jsonable(owner_mod.status())

    def cmd_owner_switch(self, args: dict[str, Any]) -> dict[str, Any]:
        """Переключить обслуживание главного десктопа: лайт-версия ↔ полная."""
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

    def cmd_daemons_start(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name") or "")
        if name:
            spec = daemons.by_name(name)
            if not spec:
                return {"error": "нет такого демона: %s" % name}
            return state.jsonable(daemons.start(spec))
        return state.jsonable(daemons.start_all())

    def cmd_daemons_stop(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name") or "")
        if name:
            spec = daemons.by_name(name)
            if not spec:
                return {"error": "нет такого демона: %s" % name}
            return state.jsonable(daemons.stop(spec))
        return state.jsonable(daemons.stop_all())

    def cmd_daemons_restart(self, args: dict[str, Any]) -> dict[str, Any]:
        name = str(args.get("name") or "")
        if name:
            spec = daemons.by_name(name)
            if not spec:
                return {"error": "нет такого демона: %s" % name}
            return state.jsonable(daemons.restart(spec))
        return state.jsonable(daemons.restart_all())

    # ────────────────────────────────────────────────────────────── прочее
    def cmd_install_guide(self, args: dict[str, Any]) -> dict[str, Any]:
        """Инструкция по установке «МиниГена» на другой компьютер.

        ⚠️ Заказ владельца (26.11): «не могу понять что мне отправить
        знакомому». Отдаём окну **текст инструкции**, путь к файлу и путь к
        установщику — чтобы отправлять было что, а не искать по диску.
        """
        return install_mod.read_guide()

    def cmd_open_folder(self, args: dict[str, Any]) -> dict[str, Any]:
        path = str(args.get("path") or "")
        if not path or not Path(path).exists():
            return {"error": "нет такой папки: %s" % path}
        try:
            os.startfile(path)  # type: ignore[attr-defined]
        except AttributeError:
            subprocess.Popen(["explorer", path])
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
    дочерний процесс) ⇒ правило применяется **один раз и в одном месте**: в
    лаунчерах дублировать нельзя, иначе правило разъедется.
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
    демонов (автозапуск при входе в Windows). Запускать через `pythonw.exe`,
    чтобы не было окна консоли.
    """
    # ⚠️ Прокси — из реестра машины, а не из окружения того, кто запустил
    # окно (промт КАРМАНА #499). Раньше окно наследовало мёртвый прокси сессии
    # и нитка внутри вкладки падала с `WinError 10061`.
    apply_registry_proxy()
    if "--daemon" in sys.argv:
        return daemon_mode()
    bridge = Bridge()
    # ⚠️ Промт КАРМАНА #471: окно — единственное место, где нитка круга видна
    # владельцу (вкладка с чатом). Поэтому очередь заданий читает **окно**,
    # а не фоновый демон: без окна круг честно откатывается на режим без окна.
    bridge.start_agent_task_poll()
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
    API. Итог: демоны под присмотром окна, но API мёртв, и сетевой сторож не
    может перезапустить контур. Теперь блокировка не нужна, чтобы поднять
    API: не получил надзор — значит, надзирает тот, кто её взял; а мы всё
    равно держим API.
    """
    # 1) API уже кто-то служит? тогда нам делать нечего.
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

    # 3) API: порт эксклюзивен. Не поднялся ⇒ порт занят ⇒ выходим.
    try:
        import minigen_api
        minigen_api.serve()
    except Exception as exc:  # noqa: BLE001
        # Порт занят (или иная причина) — API не наш, а демонами без API
        # надзирать бессмысленно. Раньше ошибка проглатывалась, и лишний
        # менеджер оставался жить (живой случай 23.11).
        if have_lock:
            lock.release()
        print("МиниГен: локальный API не поднялся (%s) — выхожу" % exc)
        return 0

    bridge = Bridge()
    try:
        # Решатель лечения сессий — встроенная нейросеть «Управляющего»
        # (промт #172). Ставится **после** поднятия API: сервер живёт в этом
        # же процессе, и запросы решения приходят уже сюда.
        import minigen_api
        minigen_api.set_decider(bridge.cmd_treat_decision)
    except Exception:  # noqa: BLE001 — без решателя работает правило-фолбэк
        pass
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
