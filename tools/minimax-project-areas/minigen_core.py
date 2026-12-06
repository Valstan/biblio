"""minigen-core — общие куски «МиниГена» (панель + лечащий + сторожа).

Зачем отдельный файл. В «МиниГене» теперь три демона: лечащий аккаунты
(`minimax-autheal.py`), сетевой сторож (`minimax-netwatch.py`) и сторож
сессий (`minimax-sessionwatch.py`). Общее у них — пути, журнал, файл
состояния, чтение конфига областей, разбор базы рантайма и запуск `mcode`.
Здесь оно живёт один раз; каждый демон подключает модуль и не дублирует
механику (тот же принцип, что с `minimax-switch.py` — «единственная
реализация»).

Файлы, которые пишутся сюда (живут на машине, копия долговременная — в
`biblio/tools/minimax-project-areas/`, D-048):

| Что | Где |
|---|---|
| этот модуль | `C:\\Users\\valstan\\bin\\minigen-core.py` |
| сетевой сторож | `C:\\Users\\valstan\\bin\\minimax-netwatch.py` |
| сторож сессий | `C:\\Users\\valstan\\bin\\minimax-sessionwatch.py` |
| журнал (общий) | `%LOCALAPPDATA%\\mcode-web\\journal.log` |
| состояние сети | `%LOCALAPPDATA%\\mcode-web\\netwatch-state.json` |
| состояние сессий | `%LOCALAPPDATA%\\mcode-web\\sessionwatch-state.json` |
| конфиг путей/порогов | `C:\\Users\\valstan\\bin\\minigen-net.json` |

Правила, которые этот модуль соблюдает:
- **ничего не чинит «на всякий случай»**: каждый шаг восстановления сначала
  проверяется пробой и только потом считается успешным;
- **журнал — общий с панелью**: панель читает его с диска, поэтому все
  сообщения сюда пишем в том же формате, что и лечащий;
- **состояние — на диске, не в памяти**: перезапуск демона не должен
  обнулить «уже сделано» (иначе ночной цикл будет повторять действия).
"""

import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

# Каталог ядра — в путь импорта: ядро грузят и как скрипт, и по пути
# (importlib в тестах и в мосте), а `minigen_time` лежит рядом.
_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import minigen_time as mtime

# Время программы — везде Москва, Россия (UTC+3) (заказ владельца 24.11).
# Одна реализация на всех: ядро, демоны и мост берут её отсюда.
MSK = mtime.MSK
TZ_NAME = mtime.TZ_NAME
TZ_LABEL = mtime.TZ_LABEL
now = mtime.now
now_ms = mtime.now_ms

BIN = Path(r"C:\Users\valstan\bin")
AREAS_ROOT = Path(os.environ.get("MINIMAX_AREAS_ROOT", r"C:\Users\valstan\.minimax-areas"))
#: **Главный десктоп** — окно, в котором владелец работает сам (заказ владельца
#: 05.12.2026: «пусть МиниГен обслуживает этот десктоп автоматически — продлевает
#: аккаунты, меняет на новые, переавторизовывает»). Он **не область**: у него
#: свой каталог данных и он запускается БЕЗ `--user-data-dir` (иначе single-
#: instance lock схватит основной экземпляр). Но обслуживать его надо так же,
#: как области, ⇒ он описан здесь тем же словарём, что и область, и добавлен
#: в `areas()`. Переопределяется переменной окружения — на другой машине путь
#: главного десктопа другой.
MAIN_DIR = Path(os.environ.get("MINIMAX_MAIN_DIR") or (Path.home() / ".minimax"))
MAIN_SLUG = "main"
MAIN_TITLE = "МОЗГ (главный десктоп)"
#: Рабочая папка главного десктопа (её открывает приложение при старте).
MAIN_FOLDER = os.environ.get("MINIMAX_MAIN_FOLDER", r"D:\valstan\REPO\brain_matrica")
CONFIG = BIN / "mcode-project-areas.json"
NET_CONFIG = BIN / "minigen-net.json"
MCODE = Path(os.environ.get("APPDATA", "")) / "npm" / "mcode.cmd"
LOCAL = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web"
JOURNAL = LOCAL / "journal.log"
NET_STATE = LOCAL / "netwatch-state.json"
SESSION_STATE = LOCAL / "sessionwatch-state.json"
# «Ящик отчётов» (заказ владельца 24.11): сторожи и инструменты отчитываются
# сюда, а встроенная нейросеть «Управляющий» читает эти отчёты.
REPORTS = LOCAL / "reports.jsonl"
REPORTS_MAX_BYTES = 512 * 1024      # больше — подрезаем хвост
REPORTS_KEEP_LINES = 800

# ── свои критические ошибки (промт КАРМАНА #185)
#
# Отчёт о сбое **самой программы** и отчёт об ошибке инструмента — разные
# вещи: «мост вызвал инструмент, тот вернул ошибку» (обычный отчёт) и
# «упал поток демона, не поднялся мост, сломался разбор ответа» (сбой
# программы — это уже задача на правку кода). Различать их будем **явным
# видом** отчёта:
#
# | вид | что значит | уровень |
# |---|---|---|
# | `crash` | сбой самой программы «МиниГен» | `error` |
# | `tool` | ошибка вызова инструмента | `error` |
# | `network` / `heal` | сеть или вендор | `error`/`warn` |
# | `session` | вывод сессии другого агента | по ситуации |
# | `log` | просто журнал | `info` |
#
# ⚠️ Порог «критической» ошибки (промт #185, п. 6): в задачу попадает ТОЛЬКО
# вид `crash`. Сбои сети, отказ вендора и чужие машины остаются отчётами.
KIND_CRASH = "crash"
#: Вид отчёта, который несёт **вывод сессии другого агента** (сторож сессий).
KIND_SESSION = "session"
#: ⚠️ ПРОМТ КАРМАНА #186: вид отчёта «**работа встроенной нейросети
#: программы**» — решение «Управляющего» (встроенной нейросети «МиниГена»).
#:
#: Без него в «ящике отчётов» не сказано, что говорит **встроенная нейросеть
#: программы**: виды были только `tool` / `heal` / `session` / `crash` / `log` —
#: все они от механизмов программы, а решение нейросети выглядело как обычная
#: запись. Теперь вид `model` ⇒ «это решение встроенной нейросети».
KIND_MODEL = "model"
#: Источник сообщения: сбой самой программы «МиниГен».
SOURCE_PROGRAM = "minigen"
#: Источник сообщения: вывод сессии другого агента.
SOURCE_AGENT = "agent"
#: Сколько одинаковых сбоев подряд не пишем в «ящик отчётов» (секунды).
#: ⚠️ Иначе один и тот же сбой (например, упавший мост) забил бы ящик
#: тысячами одинаковых записей — ровно та же причина, по которой опрос
#: статуса не отчитывается вовсе.
CRASH_REPEAT_GAP_MS = 60_000
#: Последние сбои (чтобы не писать один и тот же текст подряд).
_CRASH_RECENT: dict[str, int] = {}
#: Состояние автомата аккаунтов (лечащего). Сторож сессий читает его,
#: чтобы узнать, что аккаунт уже обновлён (промт КАРМАНА #174: аккаунты и
#: сессии — разные автоматы; «Продолжай» после смены аккаунта отдаёт
#: сторож сессий, а не лечащий).
AUTHEAL_STATE = LOCAL / "autheal-state.json"
#: ⚠️ ПРОМТ КАРМАНА #184: **лекарка команд** — какие команды в какие сессии
#: уже уходили. Живёт отдельным файлом (а не в состоянии сторожа), потому что
#: пишет и читает его не только сторож сессий: той же функцией
#: `send_to_session()` пользуется карусель полос (машина) и панель «МиниГена» —
#: и «повтор одной и той же команды в одной сессии» должен быть невозможен
#: для ВСЕХ, кто в неё пишет.
SESSION_SENDS_STATE = LOCAL / "session-sends-state.json"
#: Автомат аккаунтов **всегда включён** (промт КАРМАНА #182, зачитка владельца
#: 27.11): ручного режима в «МиниГене» больше нет. Переключатель «Автомат /
#: Вручную» убран из окна вместе с колонкой «Режим», и выключить автомат
#: нечем. Поле `autoheal` в конфиге остаётся — но только чтобы привести
#: области к автомату (см. `minigen_state.enforce_autoheal`).
AUTOHEAL_ALWAYS = True

# ────────────────────────────────────────────────────────── журнал и состояние

def log(msg: str) -> None:
    """Строка в общий журнал «МиниГена» (его же читает панель).

    Заодно строка попадает в «ящик отчётов» — чтобы нейросеть видела работу
    сторожей, не выспрашивая журнал по частям.
    """
    line = "[%s] %s" % (mtime.fmt_now(), msg)
    print(line, flush=True)
    try:
        JOURNAL.parent.mkdir(parents=True, exist_ok=True)
        with JOURNAL.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass
    report("info", "log", msg)


def default_source(kind: str) -> str:
    """Источник сообщения по умолчанию — его определяет вид отчёта.

    ⚠️ Промт КАРМАНА #185, п. 2: «Управляющий» должен знать, откуда пришло
    сообщение. Отчёт сторожа сессий несёт **вывод сессии другого агента** —
    это не сбой программы; всё остальное (журнал, инструмент, сеть, лечащий)
    говорит сама программа.
    """
    return SOURCE_AGENT if (kind or "") == KIND_SESSION else SOURCE_PROGRAM


def report(level: str, kind: str, text: str, area: str = "",
           source: str = "") -> None:
    """Отчёт о работе программы — в «ящик отчётов».

    Отчёт — это **не** журнал: он короткий, с уровнем (info/warn/error) и
    видом (log/tool/network/heal/session/crash). Их читает встроенная нейросеть
    (инструмент `reports.recent` и автоподача в чат).

    `source` — откуда сообщение: сбой самой программы (`minigen`) или вывод
    сессии другого агента (`agent`). Если не указан — берётся по виду отчёта
    (см. `default_source`).

    Никогда не бросает: отчёт — дополнительный канал, его поломка не должна
    ломать саму работу.
    """
    kind = (kind or "log")[:24]
    record = {"ts": now_ms(), "level": (level or "info")[:16],
              "kind": kind, "area": (area or "")[:64],
              "source": (source or default_source(kind))[:24],
              "text": (text or "")[:900]}
    try:
        REPORTS.parent.mkdir(parents=True, exist_ok=True)
        with REPORTS.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        return
    _trim_reports()


def report_crash(text: str, area: str = "", source: str = SOURCE_PROGRAM,
                 min_gap_ms: int = CRASH_REPEAT_GAP_MS) -> None:
    """Сбой программы — в «ящик отчётов» явным видом `crash` и уровнем `error`.

    ⚠️ Промт КАРМАНА #185, п. 2: отчёт о сбое программы отличается от отчёта
    об ошибке инструмента — по виду и по источнику. Именно вид `crash` делает
    сообщение задачей «починить код программы» (для источника `agent` —
    «ответить агенту или управлять им»).

    Один и тот же текст подряд не пишется (`min_gap_ms`): иначе один сбой,
    повторяющийся каждую секунду, забил бы «ящик отчётов» (проверка на
    повтор — у получателя задачи, см. `minigen_errors.py`).
    """
    text = str(text or "")
    key = "%s|%s|%s" % (source or "", area or "", text)
    now = now_ms()
    last = int(_CRASH_RECENT.get(key) or 0)
    if last and min_gap_ms and (now - last) < int(min_gap_ms):
        return
    _CRASH_RECENT[key] = now
    report("error", KIND_CRASH, text, area=area, source=source)


def reports(limit: int = 50, level: str = "", since_ms: int = 0) -> list:
    """Последние отчёты, **новые — первыми** (как `tail`). Только чтение."""
    try:
        if not REPORTS.is_file():
            return []
        lines = REPORTS.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    broken = 0
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            # ⚠️ Нечитаемая запись — это сбой самой программы (промт #185,
            # п. 1: «нечитаемый отчёт» — признак критической ошибки). Такое
            # само по себе чинится правкой кода, а не повтором сети.
            broken += 1
            continue
        if not isinstance(rec, dict):
            broken += 1
            continue
        if level and str(rec.get("level") or "") != level:
            continue
        if since_ms and int(rec.get("ts") or 0) <= int(since_ms):
            continue
        out.append(rec)
        if len(out) >= max(int(limit or 0), 1):
            break
    if broken:
        report_crash("в «ящике отчётов» нечитаемых записей: %d (файл %s)"
                     % (broken, REPORTS.name))
    return out


def _trim_reports() -> None:
    """Не дать «ящику отчётов» расти бесконечно.

    Дешёвая проверка — по размеру файла (чтение целиком на каждой записи
    было бы лишней работой на каждый вызов `log`).
    """
    try:
        if not REPORTS.is_file():
            return
        if REPORTS.stat().st_size < REPORTS_MAX_BYTES:
            return
        lines = REPORTS.read_text(encoding="utf-8", errors="replace").splitlines()
        if len(lines) <= REPORTS_KEEP_LINES:
            return
        keep = lines[-REPORTS_KEEP_LINES:]
        tmp = REPORTS.with_suffix(".tmp")
        tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
        os.replace(str(tmp), str(REPORTS))
    except OSError:
        pass


def read_state(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def write_state(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


#: Реестр агентских чатов программы: кто запущен **внутри** «МиниГена» (заказ
#: владельца 28.11 — чат с агентом в отдельной вкладке).
#:
#: ⚠️ Живой случай 29.11: у агента «Идеи» **нет своего десктопа** ⇒ его область
#: не попадала в «запущенные» ⇒ лечащий её не смотрел ⇒ токен протух (8 ч) ⇒
#: чат отдавал «вендор ответил 401: invalid access token». Агент внутри
#: «МиниГена» — тоже работающая область, её вход нужен каждый день.
#:
#: ⚠️ Промт КАРМАНА #283: реестр стал **общим** — в нём ещё и **режим
#: запуска** (свой десктоп / вкладка внутри «МиниГена» / вовсе без окна) и
#: пульс программы (`seen_at`). Формат записи пишет программа
#: (`minigen_agent_chats.py`), читаем мы — **одна правда на всех**.
AGENT_CHATS_FILE = (Path(os.environ.get("LOCALAPPDATA", "")) / "minigen-gui"
                    / "agent-chats.json")

#: Сколько секунд запись реестра считается живой, если её не обновляют
#: (программа обновляет пульс каждые несколько секунд).
AGENT_RUN_TTL_S = 180


def pid_alive(pid: int) -> bool:
    """Жив ли процесс (без PowerShell — иначе окна мигали бы, урок 23.11).

    ⚠️ `os.kill(pid, 0)` на Windows не работает, а `tasklist` порождает
    процесс. Поэтому — прямой вызов ядра через ctypes.
    """
    try:
        pid = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle,
                                                             ctypes.byref(code)):
                return False
            return code.value == 259        # STILL_ACTIVE
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 — не Windows или нет прав: «не знаю»
        return False


def agent_runs() -> list:
    """Записи реестра запусков агентов (пусто — никого нет)."""
    try:
        data = json.loads(AGENT_CHATS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    items = data.get("chats") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def agent_run_live(item: dict, now: float = 0.0) -> bool:
    """Живой ли запуск агента (правило одно — здесь).

    ⚠️ **«Работает» = «идёт работа», а не «есть свой десктоп»** (промт
    КАРМАНА #283):

    - **вкладка в «МиниГене»** — агент живёт в памяти программы, поэтому
      запись жива, пока программа обновляет пульс (`seen_at`);
    - **без окна** (`mcode exec`) — процесс живёт сам по себе ⇒ запись жива,
      пока жив **процесс** (`pid`), даже если программа закрыта;
    - **свой десктоп** — его видит перечисление процессов (`running_areas`),
      поэтому в этот список он не входит: иначе одна и та же область
      считалась бы дважды, а умерший десктоп — вечно.
    """
    mode = str(item.get("mode") or "tab").strip().lower()
    if mode == "desktop":
        return False
    now = now or time.time()
    seen = float(item.get("seen_at") or 0) / 1000.0
    if seen and (now - seen) <= AGENT_RUN_TTL_S:
        return True
    if mode == "headless" and pid_alive(item.get("pid") or 0):
        return True
    return False


def agent_run_areas() -> set:
    """Области агентов, которые **реально работают** (без своего десктопа).

    ⚠️ Живой случай 29.11: у агента «Идеи» не было своего десктопа ⇒ его
    область не считалась «запущенной» ⇒ лечащий её не смотрел ⇒ токен
    протух за 8 часов ⇒ чат отдавал «вендор ответил 401: invalid access
    token».
    """
    out: set = set()
    for item in agent_runs():
        if not agent_run_live(item):
            continue
        area = str(item.get("area") or "").strip()
        if area:
            out.add(area)
    return out


# ──────────────────────────────────────── откуда машина берёт свой код

def git_out(args: list[str], cwd: Path, timeout: int = 60) -> str:
    """Вывод git-команды.

    ⚠️ **Только при успешном выходе** (код 0): иначе пусто. Иначе
    `rev-parse --verify` на несуществующей ветке печатает её **имя** в stdout
    (и падает) — и «ветка есть» получалось бы у несуществующей (живой случай
    28.11: раскатка брала `origin/master`, которого у копии нет).
    """
    try:
        proc = subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return (proc.stdout or "").strip()


def own_source(repo: Path) -> dict[str, str]:
    """Откуда эта машина берёт свой код: `ref`, `remote`, `branch`, `kind`.

    ⚠️ **Живой случай 28.11: раскатка на копии падала.** Копия программы —
    отдельный репозиторий (`Valstan/minigen-<идентификатор>`), и ветки
    `master` в нём **не заводится**: прямой пуш в `master` запрещён
    глобальным хуком, поэтому код копии лежит в ветке `base`. Раскатка
    читала эталон из `origin/master` ⇒ на копии: «не знаю, какой коммит
    раскатываю» ⇒ **раскатка останавливалась**, и копия не обновлялась
    вовсе (в журнале обновления 28.11 — так и было).

    Живой случай 29.11 (заказ владельца): **копии живут отдельно.** Копия —
    не копия родителя «на автомате»: её код не должен сливаться с кодом
    программы без решения человека. Обмен — генами (как у бактерий: свой ген
    можно передать, чужой — принять, решение всегда за человеком).

    ⚠️ Правило **одно на всю программу**: и раскатка, и кнопка «Обновить
    программу» зовут эту функцию. Вторая правда тут же разошлась бы
    (как с «Режимом» и «Автоматом»).

    Порядок (по **фактам на машине**, а не по предположению «у всех есть
    master»):
    1. рабочая ветка `copies/<идентификатор>` ⇒ это **копия** в «общем»
       режиме: её код — эта ветка (она лежит в репозитории программы), а **не**
       мастер программы;
    2. `origin/master` есть ⇒ это репозиторий **программы** (оригинал);
    3. иначе `origin/base` есть ⇒ это репозиторий **копии** ⇒ своя ветка;
    4. иначе — ветка, за которой следит текущая (`@{upstream}`);
    5. иначе — `origin/master` (как раньше: пусть скажет git, что не вышло).

    `remote` и `branch` — откуда забирать свежее (кнопка «Обновить
    программу» тянет ими), `ref` — что именно ставится на место.
    """
    try:
        repo = Path(repo)
    except TypeError:
        repo = Path(str(repo))
    fallback = {"ref": "origin/master", "remote": "origin", "branch": "master",
                "kind": "программа"}
    if not repo.is_dir():
        return fallback
    # 1. копия в «общем» режиме: её рабочая ветка — `copies/<идентификатор>`
    #    ⚠️ Ищем **все** локальные ветки `copies/*`, а не только текущую:
    #    отдельное дерево сборки (`build-src`) — detached, и по текущей ветке
    #    копию было бы не узнать (а сборка поехала бы из кода родителя).
    current = git_out(["rev-parse", "--abbrev-ref", "HEAD"], repo)
    copies = [line.strip() for line in
              (git_out(["for-each-ref", "--format=%(refname:short)",
                        "refs/heads/copies/"], repo) or "").splitlines()
              if line.strip()]
    if copies:
        branch = current if current in copies else copies[0]
        tracked = git_out(["rev-parse", "--abbrev-ref", "--symbolic-full-name",
                            "%s@{u}" % branch], repo)
        remote, _, tracked_branch = tracked.partition("/") if tracked else ("", "", "")
        if not remote:
            remote, tracked_branch = "upstream", branch
        return {"ref": branch, "remote": remote, "branch": tracked_branch,
                "kind": "копия"}
    # 2-3. программа или копия со своим репозиторием
    for ref, remote, branch, kind in (("origin/master", "origin", "master",
                                       "программа"),
                                      ("origin/base", "origin", "base", "копия")):
        if git_out(["rev-parse", "--verify", "--quiet", ref], repo):
            return {"ref": ref, "remote": remote, "branch": branch, "kind": kind}
    # 4. ветка, за которой следит текущая
    tracked = git_out(["rev-parse", "--abbrev-ref", "--symbolic-full-name",
                        "@{upstream}"], repo)
    if tracked and "/" in tracked:
        remote, _, branch = tracked.partition("/")
        return {"ref": tracked, "remote": remote, "branch": branch,
                "kind": "копия"}
    return fallback


def own_ref(repo: Path) -> str:
    """Ветка-источник, из которой берёт код **эта** машина.

    Тонкая обёртка над `own_source` — правило **одно** (живой случай 28.11 и
    заказ владельца 29.11 про независимые копии).
    """
    return own_source(repo)["ref"]


# ────────────────────────────────────────────────────────── конфиги

def net_config() -> dict:
    """Конфиг путей и порогов сети. Нет файла ⇒ дефолты (работать должны)."""
    data = read_state(NET_CONFIG)
    if data:
        return data
    return {
        "paths": [
            # ⚠️ `expect_country` для Happ — пусто: страна выхода **не
            # обязательна** (решение владельца 23.11). Happ отдаёт разные
            # серверы (NL/DE/AT/PL/US/CA…), и ожидание одной страны превращало
            # нормальную работу в ругань «страна выхода US вместо ожидаемой
            # NL» на каждом проходе. Пустое значение означает «страна не
            # важна»: сторож тогда проверяет **живость пути** (вендор
            # отвечает ⇒ путь живой) и не запускает каскад. Страна в отчёте
            # остаётся — как информация, не как ожидание.
            {"name": "happ", "proxy": "http://127.0.0.1:10808",
             "role": "основной", "expect_country": ""},
            {"name": "reserve", "proxy": "http://127.0.0.1:11081",
             "role": "резерв", "expect_country": "RU"},
        ],
        "probe_url": "https://agent.minimax.io/minimax-cloud/api/v1/signin/status",
        "geo_url": "https://ipinfo.io/json",
        "stable_probes": 3,
        "stable_gap_sec": 8,
        "interval_sec": 180,
    }


def _int_or(value, default: int) -> int:
    """Значение конфига — целое число (битое значение ⇒ дефолт)."""
    try:
        if value is None or value == "":
            return int(default)
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def main_area() -> dict:
    """Главный десктоп как единица обслуживания.

    ⚠️ Заказ владельца 05.12.2026: «пусть МиниГен меняет здесь в этом десктопе
    аккаунты автоматически и бесшовно… обслуживал этот десктоп автоматически,
    продлевая аккаунты, меняя их на новые неиспользованные… переавторизовывать
    десктопы, чтобы программировать на них бесконечно».

    Отличие от области: у него **свой** каталог данных (`~/.minimax`), он
    запускается без `--user-data-dir`, и его нельзя «остановить и поднять
    заново скриптом области» — перезапуск главного десктоп�� закрывает окно
    владельца (см. `restart_main_desktop`).

    Водитель — «Управление МиниГеном»: сторож сессий в нём смотрит, но
    **действует только после смены аккаунта** («Продолжай» в сессии, упавшей
    по очкам). Личные сессии владельца сторож не закрывает, не ротирует и не
    оживляет — это личное окно, а не полоса флота.
    """
    return {
        "slug": MAIN_SLUG,
        "title": MAIN_TITLE,
        "folder": MAIN_FOLDER,
        # Раздел КАРМАНА, у которого МиниГен просит аккаунт для этого десктопа
        # (заголовок X-MiniMax-Project) ⇒ расход идёт по проекту «Мозг».
        "karman": "brain_matrica",
        "autoheal": AUTOHEAL_ALWAYS,
        "driver": DRIVER_AUTOMATON,
        "launch": "tab",
        "dir": MAIN_DIR,
        "is_main": True,
        #: Имя цели для `minimax-switch.py` (`pull main --apply`) — главный
        #: десктоп лежит вне AREAS_ROOT, и каталога `p-main` там нет.
        "area_arg": MAIN_SLUG,
    }


def areas() -> list:
    """Области из конфига проектов: slug, каталог данных, рабочая папка."""
    data = read_state(CONFIG)
    out = []
    for p in (data.get("projects") or []):
        slug = p.get("slug")
        if not slug:
            continue
        out.append({
            "slug": slug,
            "title": p.get("title", slug),
            "folder": p.get("folder", ""),
            "karman": p.get("karman", slug),
            # ⚠️ Промт КАРМАНА #182 (зачитка владельца 27.11): автомат
            # аккаунтов **всегда включён** — ручного режима в «МиниГене» больше
            # нет (колонка «Режим» убрана из окна вместе с переключателем).
            # Поле `autoheal` в сохранённом состоянии — тоже всегда `true`
            # (области приводятся к автомату при обновлении), но читать его
            # как «можно выключить» уже нельзя: автомат включён безусловно.
            "autoheal": AUTOHEAL_ALWAYS,
            # водитель сессий проекта (промт КАРМАНА #174): "" ⇒ по правилу
            "driver": str(p.get("driver") or "").strip().lower(),
            # ⚠️ Порог числа сжатий контекста, после которого сессию
            # переносят в новую (заказ владельца 01.12.2026). Значение —
            # **конфигурация** (поле `compactLimit` в конфиге проектов), а не
            # константа в коде: 0 ⇒ выключено, пусто ⇒ дефолт ядра (2).
            "compact_limit": _int_or(p.get("compactLimit"), COMPACT_ROTATE_LIMIT),
            # ⚠️ Режим запуска агента (промт КАРМАНА #283): "" ⇒ режим по
            # умолчанию (настройка машины). Поле — **машинное**: конфиг областей
            # живёт только на этой машине (канон владельца 27.11).
            "launch": str(p.get("launch") or "").strip().lower(),
            "dir": AREAS_ROOT / ("p-" + slug),
        })
    # ⚠️ Главный десктоп — **после** областей: он тоже обслуживается, но его
    # каталог данных не под `AREAS_ROOT`, и он запускается иначе (см.
    # `main_area`). В списке он последний, чтобы порядок областей не менялся.
    if MAIN_DIR.is_dir():
        out.append(main_area())
    return out


# ───────────────────────────────────── водитель сессий (промт КАРМАНА #174, #177)
#
# Правило «один водитель на проект» (G679 + зачитка владельца 26.11, 19:00):
# в каждый момент у проекта ОДИН водитель сессий.
# Автомат аккаунтов (лечащий) водителем НЕ бывает: он меняет аккаунты, а в
# сессии не пишет ни одного сообщения (промт #174, п. 1).
#
# ⚠️ ПРОМТ КАРМАНА #177 (зачитка владельца 27.11): в переключателе водителя
# **ровно три** варианта, и называются они по-новому — словами владельца:
#
#   «Внешнее управление»   — сессиями управляет внешний агент (созданный
#                            владельцем): он сам посылает команды и завершает
#                            их, а МиниГен только автоматически поставляет
#                            аккаунты с очками;
#   «Управление МиниГеном» — встроенная в МиниГен нейросеть смотрит на вывод
#                            сессии и определяет, завершена ли работа; если
#                            завершена — посылает команду завершения, проверяет,
#                            что сессия закрылась, архивирует её и поднимает
#                            новую с продолжением нитки;
#   «Оператор»             — никто не вмешивается, оператор сам ведёт сессии.
#
# СУДЬБА «ПО ПРАВИЛУ» (решение владельца, зафиксировано здесь): «по правилу»
# **уходит из переключателя** — четвёртого пункта там нет (владелец просил
# три). В ядре он остаётся **правилом по умолчанию** для области, где водитель
# ещё не выбран явно: «если в области работает Управляющий, водит он, иначе
# автомат». То есть водитель выбирается явно всегда, а «по правилу» — это
# честное правило для необъявленного выбора, а не пункт меню.
#
# Переключатель — поле `driver` проекта в конфиге областей:
#   "" / «auto»      — по правилу (см. выше): НЕ пункт переключателя;
#   «manager»        — Внешнее управление (автомат в области не действует);
#   «automaton»      — Управление МиниГеном;
#   «none»           — Оператор (наблюдение без действий).
#
# ⚠️ ЗАКАЗ ВЛАДЕЛЬЦА 27.11: переключатель предлагает **два** положения —
# «Миниген» и «Оператор» (две небольшие кнопки, как у «Режима»).
# «Внешнее управление» и «Оператор» — **одно и то же**: управление внешнее,
# а оператор или другой агент — без разницы. Значение `manager` в ядре осталось:
# это ответ **правила** («если в области работает Управляющий — водит он»), и
# правило обязано уметь его назвать.

DRIVER_AUTO = "auto"             # по умолчанию: решает наличие живого Управляющего
DRIVER_MANAGER = "manager"       # Внешнее управление
DRIVER_AUTOMATON = "automaton"   # Управление МиниГеном
DRIVER_NONE = "none"             # Оператор
DRIVERS = (DRIVER_AUTO, DRIVER_MANAGER, DRIVER_AUTOMATON, DRIVER_NONE)
#: Значения, которые **переключатель в окне** предлагает владельцу: ровно
#: два — «Миниген» и «Оператор» (заказ владельца 27.11). «По правилу» среди
#: них нет — это правило ядра для необъявленного выбора, а не вариант водителя.
DRIVER_SWITCH_VALUES = (DRIVER_AUTOMATON, DRIVER_NONE)
#: Человеческие имена водителей — **те же слова в окне, в журнале и в
#: отчёте**. Окно берёт их из своего словаря (`driver-view.ts`), и сторож
#: проверяет, что слова совпали.
DRIVER_TITLES = {
    DRIVER_AUTO: "по правилу",
    DRIVER_MANAGER: "Внешнее управление",
    DRIVER_AUTOMATON: "Управление МиниГеном",
    DRIVER_NONE: "Оператор",
}
#: Маркер сессии «Управляющего» в заголовке (заказ владельца 26.11):
#: такую сессию автомат не оживляет, не сбрасывает и не ротирует — как
#: служебные пробы.
#:
#: ⚠️ НЕ путать с водителем «Внешнее управление»: сессия Управляющего — это
#: заголовок «ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — …» (внешний агент, созданный
#: владельцем), а водитель — это **кто водит сессиями** области.
MANAGER_MARKERS = ("ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО",)
#: Сессия **планировщика Мозга** (`purpose = cron:mavis:…`) — тоже Управляющий.
#:
#: ⚠️ Живой случай 01.12.2026: сессия Управляющего Мозга («Ночная смена —
#: супервизор») в базе рантайма лежит как `session_kind='cron'`,
#: `purpose='cron:mavis:…'`, и маркера «ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО» в её
#: заголовке нет ⇒ раньше она выпадала из разбора сторожа **дважды** (по виду
#: сессии и по заголовку), и её сжатия не считал никто.
MANAGER_PURPOSE_PREFIX = "cron:mavis:"
#: Агент Мозга («Управляющий») — по имени агента в сессии.
MANAGER_AGENT_NAMES = ("mavis",)
#: Признаки **нитки полосы флота**: заголовок агента — «ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО —
#: промт КАРМАНА #NNN, полоса N «Проект». Полоса» ⇒ он начинается **тем же**
#: маркером, что и заголовок meta-сессии Управляющего ⇒ различать надо **по
#: существу**, а не по первому слову.
#:
#: ⚠️ И одного «промт КАРМАНА» **мало**: сессия Управляющего тоже может
#: выполнять промт из КАРМАНА (её заголовок — «ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт
#: КАРМАНА N», приёмка водителя сессий) ⇒ отсекать надо **по обоим** признакам.
#:
#: ⚠️ Живой случай 02.12.2026 (область «Матрица РМЗ», 10:59): нитки флота судились
#: как «сессия Управляющего» ⇒ «автомат её не трогает» ⇒ нитка флота, упавшая с
#: 50112 после смены входа, осталась мёртвой, а карусель ждала, пока её поднимет
#: сторож сессий (тупик: лечащий ждёт сторож, сторож ждёт).
FLEET_PROMPT_MARK = "ПРОМТ КАРМАНА"
FLEET_LANE_MARK = "ПОЛОСА"


def is_fleet_lane_title(title: str) -> bool:
    """Заголовок нитки **полосы флота** (а не meta-сессии Управляющего)?"""
    blob = (title or "").strip().upper()
    return FLEET_PROMPT_MARK in blob and FLEET_LANE_MARK in blob


def is_manager_session(sess: dict) -> bool:
    """Сессия «Управляющего» — и по заголовку, и по планировщику Мозга.

    ⚠️ Не путать с водителем «Внешнее управление»: сессия Управляющего —
    это **чья-то сессия** (заголовок «ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — …» либо
    сессия планировщика Мозга), а водитель — это «кто водит сессиями
    области». Разные вещи (см. `driver_of`).

    ⚠️ **Нитка полосы флота — не Управляющий** (живой случай 02.12.2026): у
    неё тот же маркер в заголовке и тот же агент `mavis`, ⇒ прежний код
    считал её сессией Управляющего, а значит «автомат её не трогает» — и
    упавшая нитка флота оставалась мёртвой. Теперь флот отсекается **до**
    проверки агента.
    """
    blob = sess or {}
    title = str(blob.get("title") or "")
    if blob.get("is_manager"):
        return True
    if is_fleet_lane_title(title):
        return False
    if is_manager_title(title):
        return True
    if str(blob.get("purpose") or "").startswith(MANAGER_PURPOSE_PREFIX):
        return True
    agent = str(blob.get("agent_name") or "").strip().lower()
    return bool(agent) and agent in MANAGER_AGENT_NAMES


def is_manager_title(title: str) -> bool:
    """Заголовок сессии Управляющего? («ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — …»).

    ⚠️ Нитка полосы флота («… — промт КАРМАНА #NNN, полоса N …») — **не**
    Управляющий: это нитка агента (живой случай 02.12.2026).
    """
    blob = (title or "").strip().upper()
    if is_fleet_lane_title(blob):
        return False
    return any(marker in blob for marker in MANAGER_MARKERS)


def driver_title(driver: str) -> str:
    """Человеческое имя водителя («Внешнее управление» / «Управление МиниГеном» / «Оператор»)."""
    return DRIVER_TITLES.get(driver or "", DRIVER_TITLES[DRIVER_AUTO])


def area_sessions(area_dir: Path) -> list:
    """Неархивные сессии области — для правила водителя и запрета второй."""
    con = connect(area_db(area_dir))
    if not con:
        return []
    out = []
    try:
        for r in rows(con, "select session_id, status, session_kind, title, "
                          "workspace_dir, updated_at_ms from local_runtime_sessions "
                          "where coalesce(archived, 0) = 0"):
            out.append({"session_id": r[0] or "", "status": r[1] or "",
                        "kind": r[2] or "", "title": r[3] or "",
                        "workspace_dir": r[4] or "", "updated_at_ms": r[5] or 0})
    finally:
        con.close()
    return out


def live_sessions(area: dict) -> list:
    """Живые сессии области: рантайм считает их занятыми.

    «Живая» = идёт ход (`accepted` без завершения) **или** сессия в состоянии
    «started». Просто неархивная сессия (ход закончился) живой НЕ считается:
    иначе простой на минутах замораживал бы проект навсегда (D-249 ⑤:
    реально законченную работу продолжать не надо принудительно, а архивировать
    её — не дело автомата).

    Это и есть «порог живой сессии» из промта #174 («уточни, что считать
    живой»): **рантайм занят**, а не «сессия не архивирована».
    """
    area_dir = Path((area or {}).get("dir") or "")
    if not area_dir:
        return []
    busy = set()
    con = connect(area_db(area_dir))
    if con:
        try:
            busy = {str(r[0]) for r in rows(
                con, "select distinct session_id from local_runtime_turn_ingress "
                     "where status = 'accepted' and completed_at_ms is null")}
        finally:
            con.close()
    out = []
    for sess in area_sessions(area_dir):
        if sess["kind"] and sess["kind"] != "conversation":
            continue
        if sess["session_id"] in busy or sess["status"] == "started":
            out.append(sess)
    return out


def live_manager_session(area: dict) -> str:
    """Живая сессия «Управляющего» в области (id или пусто)."""
    for sess in live_sessions(area):
        if is_manager_title(sess["title"]):
            return sess["session_id"]
    return ""


def driver_of(area: dict) -> dict:
    """Кто водит сессиями в области сейчас.

    Возвращает `{"driver": …, "title": …, "why": …, "source": …}`:
    - `driver` — «manager» / «automaton» / «none»;
    - `why` — почему так (словами, для отчёта и окна);
    - `source` — «переключатель» (значение проекта) или «правило» (по умолчанию).

    ⚠️ ПРОМТ КАРМАНА #177: значение проекта важнее правила; «по правилу»
    (пустое значение или «auto») — **не пункт переключателя**, а правило для
    необъявленного выбора: если в области работает сессия Управляющего, водит
    он, иначе — МиниГен.
    """
    want = str((area or {}).get("driver") or "").strip().lower()
    if want == DRIVER_MANAGER:
        return {"driver": DRIVER_MANAGER, "title": driver_title(DRIVER_MANAGER),
                "why": "переключатель проекта: %s" % driver_title(DRIVER_MANAGER),
                "source": "переключатель"}
    if want == DRIVER_AUTOMATON:
        return {"driver": DRIVER_AUTOMATON, "title": driver_title(DRIVER_AUTOMATON),
                "why": "переключатель проекта: %s" % driver_title(DRIVER_AUTOMATON),
                "source": "переключатель"}
    if want == DRIVER_NONE:
        return {"driver": DRIVER_NONE, "title": driver_title(DRIVER_NONE),
                "why": "переключатель проекта: %s" % driver_title(DRIVER_NONE),
                "source": "переключатель"}
    mgr = live_manager_session(area)
    if mgr:
        return {"driver": DRIVER_MANAGER, "title": driver_title(DRIVER_MANAGER),
                "why": "по правилу: в области работает сессия Управляющего (%s)" % mgr[:12],
                "source": "правило"}
    return {"driver": DRIVER_AUTOMATON, "title": driver_title(DRIVER_AUTOMATON),
            "why": "по правилу: сессии Управляющего в области нет",
            "source": "правило"}


_RUNNING_CACHE = {"ts": 0.0, "set": set(), "mod": None}
RUNNING_TTL = 20.0          # сек: столько живёт ответ «какие области запущены»


def running_areas() -> set:
    """Какие области сейчас **работают** (живой список).

    Механика одна — `minimax-switch.py` **плюс** реестр запусков агентов;
    дублировать её нельзя (17.11: две реализации разъехались и лечащий
    «чинил» несуществующие области).

    ⚠️ Промт КАРМАНА #283: «работает» — это **«идёт работа»**, а не «есть
    свой десктоп». Агент, работающий **вкладкой внутри «МиниГена»** или
    **вовсе без окна**, — тоже работающая область: её вход надо обновлять,
    иначе токен протухнет и чат отдаст «вендор ответил 401» (живой случай
    29.11). Поэтому список — это объединение: десктопы (по процессам) ∪
    агенты без своего десктопа (по реестру запусков).

    ⚠️ Кэш и модуль держим **здесь**, а не внутри `minimax-switch.py`: модуль
    каждый раз грузится заново (`spec_from_file_location` + `exec_module`),
    и его собственный кэш (5 с) обнулялся бы на каждом вызове. Без этого
    кэша сторож сессий (проход каждые ~10 с) порождал новый PowerShell на
    каждый вызов — то есть «слишком много запросов» и мигающие окна (23.11).
    """
    import importlib.util
    now = time.time()
    if now - _RUNNING_CACHE["ts"] < RUNNING_TTL:
        return set(_RUNNING_CACHE["set"])
    result: set = set()
    try:
        mod = _RUNNING_CACHE["mod"]
        if mod is None:
            spec = importlib.util.spec_from_file_location(
                "minimax_switch", str(BIN / "minimax-switch.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _RUNNING_CACHE["mod"] = mod
        result = set(mod.running_areas() or set())
    except Exception:  # noqa: BLE001 — перечисление процессов не вышло
        result = set()
    # ⚠️ Агенты, у которых нет своего десктопа (вкладка в «МиниГене» или
    # вовсе без окна), — тоже работающие области. Этот список **не зависит**
    # от перечисления процессов: он должен работать и там, где его нет.
    for slug in agent_run_areas():
        result.add("p-" + slug)
    # ⚠️ Главный десктоп — **не область**: он запускается без
    # `--user-data-dir`, поэтому в списке областей его нет. Но обслуживать его
    # надо так же ⇒ в «работающих» он попадает под своим именем каталога
    # данных (`.minimax`), иначе лечащий и сторож сессий его не видят.
    if main_desktop_running():
        result.add(MAIN_DIR.name)
    _RUNNING_CACHE["ts"] = now
    _RUNNING_CACHE["set"] = set(result)
    return set(result)


# ───────────────────────────────────── главный десктоп (обслуживание)

_MAIN_PROC_CACHE = {"ts": 0.0, "ids": [], "main_pid": 0}
MAIN_PROC_TTL = 20.0
#: Программа MiniMax Code (тот же .exe, что и у областей).
MAIN_EXE = Path(os.environ.get(
    "MINIMAX_MAIN_EXE",
    r"C:\Users\valstan\AppData\Local\Programs\MiniMax Code\MiniMax Code.exe"))


def main_desktop_processes() -> list:
    """PID'ы процессов главного десктопа.

    ⚠️ Отличие от области: у главного десктопа **нет** `--user-data-dir` в
    `.minimax-areas` ⇒ отсекаем по этой подстроке, а не ищем свою. В списке
    попадают и дочерние процессы (renderer/gpu/crashpad) — это нужно для
    добивания дерева при перезапуске.
    """
    now = time.time()
    if now - _MAIN_PROC_CACHE["ts"] < MAIN_PROC_TTL:
        return list(_MAIN_PROC_CACHE["ids"])
    # ⚠️ ОДИН вызов PowerShell на проверку: сторож сессий ходит каждые ~10 с,
    # а лишние PowerShell-процессы — это и мигающие окна, и нагрузка
    # (урок 23.11). Поэтому в одном запросе собираем и PID'ы, и признак
    # «главный процесс» (`--type=` ⇒ дочерний).
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='MiniMax Code.exe'\" | "
        "Where-Object { $_.CommandLine -and $_.CommandLine -notmatch 'minimax-areas' } | "
        "ForEach-Object { if ($_.CommandLine -match '--type=') { \"$($_.ProcessId)`tchild\" } "
        "else { \"$($_.ProcessId)`tmain\" } }"
    )
    ids: list = []
    main_pid = 0
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=25,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for line in (out.stdout or "").splitlines():
            line = line.strip()
            if not line:
                continue
            parts = line.split("\t")
            if parts[0].strip().isdigit():
                pid = int(parts[0].strip())
                ids.append(pid)
                if len(parts) > 1 and parts[1].strip() == "main" and not main_pid:
                    main_pid = pid
    except Exception:  # noqa: BLE001 — перечисление процессов не вышло
        ids = []
    _MAIN_PROC_CACHE["ts"] = now
    _MAIN_PROC_CACHE["ids"] = ids
    _MAIN_PROC_CACHE["main_pid"] = main_pid
    return list(ids)


def main_desktop_running() -> bool:
    """Жив ли главный десктоп (окно владельца)."""
    return bool(main_desktop_processes())


def kill_main_desktop() -> int:
    """Добить дерево процессов главного десктопа (главный + дети)."""
    ids = main_desktop_processes()
    for pid in ids:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, text=True, errors="replace", timeout=90,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return len(ids)


def wait_main_desktop_stopped(timeout: int = 40) -> bool:
    """Ушёл ли главный десктоп на самом деле."""
    deadline = time.time() + timeout
    while True:
        _MAIN_PROC_CACHE["ts"] = 0.0
        if not main_desktop_processes():
            return True
        if time.time() >= deadline:
            return False
        time.sleep(2)


def start_main_desktop() -> bool:
    """Поднять главный десктоп (если он уже жив — ничего не делаем)."""
    if main_desktop_running():
        return True
    if not MAIN_EXE.exists():
        return False
    args = [str(MAIN_EXE)]
    if MAIN_FOLDER and Path(MAIN_FOLDER).is_dir():
        args.append(MAIN_FOLDER)
    try:
        subprocess.Popen(args, creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
    except Exception:  # noqa: BLE001
        return False
    deadline = time.time() + 60
    while time.time() < deadline:
        _MAIN_PROC_CACHE["ts"] = 0.0
        if main_desktop_running():
            return True
        time.sleep(2)
    return False


def restart_main_desktop() -> bool:
    """Перезапуск главного десктопа: закрыть окно → поднять заново.

    ⚠️ Это **окно владельца**: перезапуск закрывает то, в котором он работает.
    Поэтому его делают только когда иначе нельзя — вход в десктоп потерян,
    а новый токен ему некуда положить (иначе рантайм подхватывает новый токен
    сам, без перезапуска — «бесшовная» подмена).

    Возвращает True, если окно поднялось.
    """
    if not main_desktop_running():
        return False
    kill_main_desktop()
    if not wait_main_desktop_stopped(40):
        return False
    time.sleep(3)
    return start_main_desktop()


# ────────────────────────────────────────────────────────── база рантайма

def area_db(area_dir: Path) -> Path:
    return area_dir / "v2" / "sqlite" / "runtime-state.sqlite"


def connect(db: Path):
    """Открыть базу рантайма **только на чтение**.

    ⚠️ База живёт под живым рантаймом: писать в неё нельзя (риск конкуренции
    и порчи состояния). Единственное исключение — архивирование сессии,
    и это делается точечным UPDATE с проверкой, см. `archive_session`.
    """
    if not db.is_file():
        return None
    try:
        return sqlite3.connect("file:%s?mode=ro" % db.as_posix(), uri=True, timeout=10)
    except sqlite3.Error:
        return None


def rows(con, sql, args=()) -> list:
    try:
        return con.execute(sql, args).fetchall()
    except sqlite3.Error:
        return []


# ────────────────────────────────────────────────────────── запуск mcode

def area_env(area_dir: Path) -> dict:
    """Окружение для CLI, чтобы он работал с сессиями ИМЕННО этой области.

    Без `MINIMAX_DATA_DIR`/`MAVIS_DATA_DIR` CLI смотрит в общий каталог
    данных и не видит ни сессий, ни авторизации области.
    """
    env = dict(os.environ)
    env["MINIMAX_DATA_DIR"] = str(area_dir)
    env["MAVIS_DATA_DIR"] = str(area_dir)
    return env


def model_preferences() -> dict:
    """Модель и эффорт, выбранные оператором в программе «МиниГен».

    Читаются из её настроек (`%LOCALAPPDATA%\\minigen-gui\\settings.json`).
    Файла нет — пусто: тогда действуют **родные** дефолты области (те, что
    в её `config.yaml`), то есть выбор оператора ничего не ломает.
    """
    out = {"model": "", "effort": ""}
    path = (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
            / "minigen-gui" / "settings.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return out
    if isinstance(data, dict):
        out["model"] = str(data.get("model") or "")
        out["effort"] = str(data.get("modelEffort") or "")
    return out


def provider_of_area(area_dir: Path) -> str:
    """Провайдер области по её родному конфигу (`defaultModel: minimax/...`)."""
    try:
        text = (area_dir / "config.yaml").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "minimax"
    match = re.search(r"(?m)^defaultModel:\s*([A-Za-z0-9_.-]+)/", text)
    return match.group(1) if match else "minimax"


def model_flags(area_dir: Path, model: str = "", effort: str = "") -> list:
    """Флаги `--model/--effort` для запуска рантайма — родными словами.

    Рантайм умеет `--model <провайдер/модель>` и `--effort <уровень>`
    («override ... for this Run only»), поэтому выбор оператора действует и
    на уже открытые сессии, а не только на новые.
    """
    prefs = model_preferences()
    model = model or prefs["model"]
    effort = effort or prefs["effort"]
    out: list = []
    if model:
        out += ["--model", "%s/%s" % (provider_of_area(area_dir), model)]
    if effort:
        out += ["--effort", effort]
    return out


def set_compaction_trigger(area_dir: Path, fraction: float) -> dict:
    """Порог компактизации контекста рантайма — нативно.

    Рантайм сам сжимает контекст сессии, когда он близок к пределу
    (`contextManagement.compactionTriggerAt` в `config.yaml`; по умолчанию
    ~95 % окна). Порог — доля окна, и сжатие случается **внутри** сессии:
    контекст очищается, а сама сессия (её id и нитка) остаётся прежней —
    ровно то «очистить и начать заново, не начиная новую сессию».

    ⚠️ Решение владельца 24.11 (промт #96 в разделе MiniGen): в области
    `minigen` порог — **постоянные 0.9**, а НЕ «опустить на время сброса».
    Сброс сессии на месте лишь приводит конфиг области к этому значению
    (обычно он уже такой ⇒ `changed: false`, «уже так»); очистку делает сам
    рантайм — он сожмёт контекст на 90 % окна.

    Значение — доля окна (0.5 = 50 %) или абсолютное число токенов.

    ⚠️ Правка текстом: в конфиге есть YAML-якоря, пересборка файла их бы
    развернула. Правится только нужная строка внутри блока
    `contextManagement`. Запись атомарная (tmp + replace).
    """
    path = area_dir / "config.yaml"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "why": "не читается %s: %s" % (path, exc)}
    line = "  compactionTriggerAt: %s" % (fraction if fraction > 1 else float(fraction))
    block = re.compile(r"(?ms)^contextManagement:[^\n]*\n(?:[ \t]+[^\n]*\n)*")
    inner = re.compile(r"(?m)^[ \t]+compactionTriggerAt:.*$")
    if block.search(text):
        if inner.search(text):
            new = block.sub(lambda m: inner.sub(line, m.group(0), count=1), text, count=1)
        else:
            new = block.sub(lambda m: m.group(0).rstrip("\n") + "\n" + line + "\n", text, count=1)
    else:
        new = text.rstrip("\n") + "\ncontextManagement:\n" + line + "\n"
    if new == text:
        return {"ok": True, "changed": False, "why": "уже так"}
    tmp = path.with_suffix(".yaml.tmp")
    try:
        tmp.write_text(new, encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        return {"ok": False, "why": "не записалось: %s" % exc}
    return {"ok": True, "changed": True, "trigger": fraction}


# ──────────────────────────────────────── счётчик сжатий контекста (сессии)

#: Событие рантайма о сжатии контекста сессии (компактизации).
COMPACT_MARK = "context_compaction_checkpoint_generated"
#: Порог числа сжатий, после которого сессию пора переносить в новую
#: (заказ владельца 01.12.2026: «сессия уже пару раз компактизировалась и
#: наверно пора уже эту сессию завершать и открывать новую»).
#:
#: ⚠️ Значение — **конфигурация** области (поле `compactLimit` в конфиге
#: проектов), а не константа в коде: порог меняет владелец, а программа
#: обязана подхватывать его без правки кода. Этот дефолт — только запасное
#: значение, когда поле не задано.
COMPACT_ROTATE_LIMIT = 2
#: Кэш разбора журналов по области: {каталог: {"files": {имя: (size, mtime,
#: события)}}} — перечитываются только изменившиеся файлы (журналы растут).
_COMPACT_CACHE: dict[str, dict] = {}


def compact_limit_of(area: dict) -> int:
    """Порог числа сжатий для области (0 — правило выключено)."""
    try:
        value = int((area or {}).get("compact_limit") or 0)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else COMPACT_ROTATE_LIMIT


def _log_hour_ms(name: str) -> int:
    """`runtime-YYYYMMDDHH.log` → начало часа файла в мс (0 — имя не разобрали)."""
    m = re.match(r"^runtime-(\d{10})\.log$", name or "")
    if not m:
        return 0
    try:
        moment = datetime.strptime(m.group(1), "%Y%m%d%H").replace(tzinfo=mtime.MSK)
    except ValueError:
        return 0
    return int(moment.timestamp() * 1000)


def _compaction_events(data: bytes, hour_ms: int) -> list:
    """События сжатия из байтов журнала: [{session_id, turn_id, at}].

    ⚠️ Ищем по **байтам** (`bytes.find`), а не построчно: журналы области —
    десятки мегабайт, и построчный разбор всего файла на каждый проход
    сторожа — лишняя работа.
    """
    mark = COMPACT_MARK.encode("utf-8")
    out: list = []
    pos = 0
    index = 0
    while True:
        idx = data.find(mark, pos)
        if idx < 0:
            break
        pos = idx + len(mark)
        index += 1
        start = data.rfind(b"\n", 0, idx) + 1
        end = data.find(b"\n", idx)
        if end < 0:
            end = len(data)
        line = data[start:end].decode("utf-8", "replace")
        sid = re.search(r'"session_id"\s*:\s*"([^"]+)"', line)
        if not sid:
            continue
        turn = re.search(r'"turn_id"\s*:\s*"([^"]+)"', line)
        at = 0
        ts = re.search(r"\[(\d\d):(\d\d):(\d\d)", line)
        if ts:
            hh, mm, ss = (int(x) for x in ts.groups())
            if hour_ms:
                base = datetime.fromtimestamp(hour_ms / 1000, mtime.MSK)
                at = int(base.replace(hour=hh, minute=mm, second=ss,
                                     microsecond=0).timestamp() * 1000)
            else:
                # Имя файла не разобрали (нестандартный журнал) ⇒ дата «сегодня»,
                # как это делал прежний разбор.
                now = mtime.now()
                try:
                    at = int(now.replace(hour=hh, minute=mm, second=ss,
                                         microsecond=0).timestamp() * 1000)
                except (ValueError, OverflowError):
                    at = 0
        # ⚠️ Одно сжатие журнал пишет **дважды** (фазы `initial` и `iteration`
        # при одном `turn_id`) ⇒ счётчик — число **разных** `turn_id`.
        # Если `turn_id` в строке нет — считаем событие отдельным (иначе
        # несколько сжатий без `turn_id` слились бы в одно).
        turn_id = turn.group(1) if turn else ""
        if not turn_id:
            turn_id = "#%d@%d" % (index, at)
        out.append({"session_id": sid.group(1), "turn_id": turn_id, "at": at})
    return out


def compaction_counts(area_dir: Path) -> dict:
    """Сколько раз рантайм сжал контекст каждой сессии области.

    Возвращает `{session_id: {"count": N, "turns": [...], "last_at": мс}}`.

    ⚠️ Источник — журналы рантайма `v2/observability/logs/runtime-*.log`
    (**вся** доступная история, а не три последних файла и не окно в 6 часов):
    счётчик сжатий должен переживать длинную историю, иначе «сжимали уже
    много раз» не видно никогда.

    ⚠️ Одно сжатие пишется журналом дважды (фазы `initial` и `iteration` при
    одном `turn_id`) ⇒ счётчик — число **разных** `turn_id`, а не событий.

    Файлы перечитываются только когда изменились (размер/время): журналы
    растут, а area-level history — десятки мегабайт.
    """
    folder = Path(str(area_dir or ""))
    key = str(folder)
    cache = _COMPACT_CACHE.setdefault(key, {"files": {}})
    known = cache["files"]
    log_dir = folder / "v2" / "observability" / "logs"
    files: dict = {}
    try:
        paths = sorted(p for p in log_dir.glob("runtime-*.log") if p.is_file())
    except OSError:
        paths = []
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            continue
        # ⚠️ Метка изменения — **в наносекундах**, не в секундах: журнал могут
        #    перезаписать файлом ТОГО ЖЕ размера в ту же секунду (счётчик сжатий
        #    тогда остался бы старым - живой случай 01.12.2026, CI: сессия
        #    «sess-b» теряла своё сжатие и получала вердикт «брошена»).
        signature = (stat.st_size, getattr(stat, "st_mtime_ns", None) or int(stat.st_mtime * 1e9))
        old = known.get(path.name)
        if old and old[0] == signature:
            files[path.name] = old
            continue
        events: list = []
        try:
            data = path.read_bytes()
        except OSError:
            continue
        events = _compaction_events(data, _log_hour_ms(path.name))
        known[path.name] = (signature, events)
        files[path.name] = known[path.name]
    for name in list(known.keys()):
        if name not in files:
            known.pop(name, None)
    out: dict = {}
    for _name, (_signature, events) in files.items():
        for event in events:
            rec = out.setdefault(event["session_id"],
                                 {"count": 0, "turns": [], "last_at": 0})
            rec["turns"].append(event["turn_id"])
            if event["at"] > rec["last_at"]:
                rec["last_at"] = event["at"]
    for rec in out.values():
        turns: list = []
        for turn in rec["turns"]:
            if turn not in turns:
                turns.append(turn)
        rec["turns"] = turns
        rec["count"] = len(turns)
    return out


def mcode_run(args: list, area_dir: Path, timeout: int = 300,
              background: bool = False, logfile=None, model: str = "",
              effort: str = "", stdin_text: str = ""):
    """Запустить `mcode` в контексте области.

    `background=True` — ход уходит в фоне (как «Продолжай»): ждать его в
    цикле нельзя, цикл должен обходить области по очереди.

    ⚠️ ТЕКСТ ЗАПРОСА — ЧЕРЕЗ **stdin** (`--input -`), а не позиционным
    аргументом. Живой случай 30.11.2026: паспорт нитки (перенос сессии)
    доехал до новой сессии **только заголовком** «ПАСПОРТ НИТКИ (перенос
    сессии):» — тело (репозиторий, ветка, что сделано, что осталось,
    критерии приёмки) пропало, и перенос нитки стал пустым.

    Почему так: `mcode.cmd` — это .cmd-шим (npm), а cmd.exe обрезает
    позиционный аргумент по первому переводу строки. Многострочный текст
    в argv доезжает одной строкой; остальные строки теряются. Через stdin
    (`--input -`) текст доезжает целиком — так уже работает карусель
    (`carousel/matrica-night-carousel.py`).

    `stdin_text` — текст запроса; он уходит в stdin, а в `args` его быть
    **не должно**. Флаги модели/эффорта ставятся перед `--input -`.
    """
    env = area_env(area_dir)
    cmd = [str(MCODE)] + list(args)
    model_flags_list = model_flags(area_dir, model, effort)
    if stdin_text:
        # Текст — в stdin. Позиционного аргумента нет ⇒ флаги модели
        # вставляем перед `--input -` (иначе рантайм может принять флаг
        # за часть запроса).
        if model_flags_list:
            cmd = cmd + model_flags_list
        cmd = cmd + ["--input", "-"]
    elif model_flags_list and len(cmd) > 1:
        cmd = cmd[:1] + cmd[1:-1] + model_flags_list + cmd[-1:]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    payload = stdin_text.encode("utf-8") if stdin_text else b""
    if background:
        out = logfile if logfile is not None else subprocess.DEVNULL
        proc = subprocess.Popen(cmd, env=env, stdout=out, stderr=out,
                                stdin=subprocess.PIPE if payload else subprocess.DEVNULL,
                                creationflags=flags)
        if payload and proc.stdin:
            try:
                proc.stdin.write(payload)
                proc.stdin.close()
            except OSError:
                pass
        return proc
    try:
        if payload:
            # stdin отдаём байтами (UTF-8) — локальная кодировка консоли
            # (cp1251/cp866) исказила бы русский текст. Вывод потом
            # разворачиваем в строки сам, чтобы вызывающий код получал
            # тот же тип, что и раньше (text=True).
            proc = subprocess.run(cmd, env=env, capture_output=True,
                                  timeout=timeout, input=payload,
                                  creationflags=flags)
            for attr in ("stdout", "stderr"):
                val = getattr(proc, attr, None)
                if isinstance(val, (bytes, bytearray)):
                    setattr(proc, attr, bytes(val).decode("utf-8", "replace"))
            return proc
        return subprocess.run(cmd, env=env, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL,
                              creationflags=flags)
    except subprocess.TimeoutExpired:
        return None
    except Exception:  # noqa: BLE001
        return None


def now_ms() -> int:
    return int(time.time() * 1000)


def script_stamp(path: Path) -> float:
    """Время изменения файла скрипта (0 — файла нет).

    Нужен демонам: правка кода на диске не действует, пока процесс не
    перезапущен, а супервизор перезапускает демон только по смерти процесса
    ⇒ демон сам перезапускается, увидев, что его файл изменился (урок 22.11).
    """
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def supervisor_alive(port: int = 8097) -> bool:
    """Жив ли **надзиратель демонов** (программа «МиниГен»).

    ⚠️ Живой случай 05–06.12 (промты КАРМАНА #1391, #1409, #1422): порт
    **8098** — это страница управления **архивированной** панели (23.11, Ф6).
    С тех пор там никто не слушает ⇒ проверка всегда отвечала «надзирателя
    нет», и демон, заметивший правку своего файла, всегда поднимал себя сам
    (`respawn_self`) — **вдвое** с надзирателем программы (ровно тот урок
    22.11: две копии лечащего брали аккаунты у Кармана дважды).

    Теперь надзиратель — это **программа**: её локальный API на 8097. Если
    API не отвечает (программа выключена), смотрим файл-подсказку
    `supervisor.json` — там pid надзирателя; он жив ⇒ надзор есть.

    ⚠️ Проверка «просто порт» тут недостаточна: окно программы тоже надзирает
    (оно держит блокировку), а API держит **фоновый** экземпляр. Поэтому
    смотрим оба признака: API **или** живой pid надзирателя.
    """
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5):
            return True
    except OSError:
        pass
    owner = _supervisor_owner()
    return bool(owner and owner.get("alive"))


def _supervisor_owner() -> dict | None:
    """Кто надзирает демонов — по файлу-подсказке программы (`supervisor.json`)."""
    path = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui" / "supervisor.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    try:
        pid = int(data.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    return {"pid": pid, "alive": pid > 0 and _pid_alive(pid)}


def _pid_alive(pid: int) -> bool:
    """Жив ли процесс с таким pid (безопасно для Windows).

    ⚠️ На Windows `os.kill(pid, 0)` **убивает процесс** (CPython зовёт
    `TerminateProcess`) ⇒ проверка живости своя: `OpenProcess` с
    `PROCESS_QUERY_LIMITED_INFORMATION`. Отказ в доступе (5) — процесс есть,
    он просто привилегированный.
    """
    if pid <= 0:
        return False
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    try:
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if handle:
            ctypes.windll.kernel32.CloseHandle(handle)
            return True
        return ctypes.windll.kernel32.GetLastError() == 5
    except Exception:  # noqa: BLE001
        return False


# ──────────────────────────────────────── «демона остановили по плану» (знак)

#: Отметки «демона остановили **по плану**» — имя скрипта и когда.
#:
#: ⚠️ Живой случай 05–06.12 (промты КАРМАНА #1391, #1409, #1422): программа
#: **сама** останавливает демонов — перезапуск контура после смены прокси
#: (`minigen_api.restart_contour`: лечащему и сторожу сессий нужны свежие
#: прокси-переменные), перезапуск демона из окна владельца, раскатка (она
#: останавливает демонов перед записью нового кода). Надзиратель видел это
#: как «демон упал» ⇒ в корзину КАРМАНА уходила задача «починить программу»,
#: хотя **чинить нечего**: демон поднимался снова через минуту.
#:
#: Знак — **на диске**, потому что останавливает один экземпляр программы
#: (окно), а смотрит другой (фоновый надзиратель).
DAEMON_STOPS = LOCAL / "daemon-stops.json"

#: Окно, в котором отметка «остановлен по плану» считается свежей.
DAEMON_STOP_WINDOW = 300


def mark_daemon_planned(script: str, pids=None) -> None:
    """Отметить: демона `script` остановили **по плану** (он не упал).

    `pids` — процессы, которые остановили (если их знали). Знак **без** pid
    означает «остановили, но демона не видели» (окно без прав читать WMI).
    """
    key = str(script or "")
    if not key:
        return
    data = _read_daemon_stops()
    data[key] = {"at": now_ms(), "pids": clean_pids(pids)}
    try:
        DAEMON_STOPS.parent.mkdir(parents=True, exist_ok=True)
        tmp = DAEMON_STOPS.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(DAEMON_STOPS))
    except OSError:
        pass


def daemon_was_planned(script: str, pids=None,
                       window_ms: int = DAEMON_STOP_WINDOW) -> bool:
    """Останавливали ли этого демона по плану (недавно)?

    ⚠️ **Pid — обязательная часть ответа.** Надзиратель знает, **какой**
    процесс видел живым; если знак называет другой pid — это **не** та
    остановка ⇒ падение настоящее. Без этого правила настоящий сбой
    прятался бы за чужим знаком (знак живёт пять минут) — то же самое
    ложное «всё в порядке», только с другой стороны.

    ⚠️ Если pid'ов нет (надзиратель не знает, какой процесс видел живым) —
    ни одному знаку не верим: вердикт не должен зависеть от чужого файла
    на машине.
    """
    key = str(script or "")
    if not key:
        return False
    seen = clean_pids(pids)
    if not seen:
        return False
    at, marked = planned_entry(_read_daemon_stops().get(key))
    if not at:
        return False
    if (now_ms() - at) >= int(window_ms):
        return False
    if not marked:
        # остановил тот, кто демонов не видел ⇒ верим по имени
        return True
    return bool(set(marked) & set(seen))


def planned_entry(entry) -> tuple[int, list[int]]:
    """Запись знака → (когда остановили, какие процессы остановили).

    Старый формат (только время) — тоже понимаем: pid не знали.
    """
    if isinstance(entry, dict):
        return int(entry.get("at") or 0), clean_pids(entry.get("pids"))
    if isinstance(entry, (int, float)):
        return int(entry), []
    return 0, []


def clean_pids(pids) -> list[int]:
    """Pid'ы — списком целых (пустой список = «не знали»)."""
    if pids is None:
        return []
    if isinstance(pids, (int, float)):
        pids = [pids]
    out: list[int] = []
    try:
        for pid in pids:
            value = int(pid)
            if value > 0:
                out.append(value)
    except (TypeError, ValueError):
        return []
    return out


def _read_daemon_stops() -> dict:
    try:
        data = json.loads(DAEMON_STOPS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def respawn_self() -> None:
    """Перезапустить себя на свежем коде — когда супервизора нет.

    С супервизором демона поднимает он (по смерти процесса); без него —
    поднимаем себя сами, иначе раскатанный код останется мёртвым.
    """
    import sys
    script = sys.argv[0] if sys.argv else ""
    if not script:
        return
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen([sys.executable, script] + sys.argv[1:],
                         cwd=str(Path(script).parent), creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
    except OSError:
        pass


def fmt_ms(ms: int) -> str:
    """Метка времени → по Москве (везде в программе одно правило)."""
    return mtime.fmt_ms(ms)


# ────────────────────────────────────────────────────────── прокси и окружение

def user_proxy_env() -> dict:
    """Переменные прокси пользователя из реестра (`HKCU\\Environment`).

    ⚠️ Именно из реестра, а не из `os.environ`: демон запущен супервизором и
    унаследовал переменные с того момента, как поднялся; после починки прокси
    его собственное окружение устарело — читать надо источник.
    """
    out = {}
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                name, value, _ = winreg.EnumValue(key, i)
                if name.upper() in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
                    out[name.upper()] = str(value)
    except Exception:  # noqa: BLE001
        pass
    return out


def refresh_env() -> dict:
    """Обновить окружение процесса прокси-переменными из реестра.

    Зачем: `mcode exec` наследует прокси из окружения. Если прокси-переменные
    в реестре починили, а демон держит старые — новые ходы снова упадут с
    «Connection error». Поэтому перед каждой отправкой переменные
    перечитываются.
    """
    env = user_proxy_env()
    for name, value in env.items():
        os.environ[name] = value
    return env
