"""Раскатка «МиниГена» из репозитория на боевое место (PC79).

Зачем этот скрипт. Демоны живут в `C:\\Users\\valstan\\bin` (вне репозитория), а
писать туда агент не может: гейт разрешений требует подтверждения, а хост
спросить не может ⇒ раскатку делает владелец **одной командой**:

    python D:\\valstan\\REPO\\biblio\\tools\\minimax-project-areas\\minigen_rollout.py

(каноническое место — `biblio/tools/minimax-project-areas/`, D-048: утилиты
машины живут там; копия в `brain_matrica/.claude/scripts/` — для быстрого
запуска из репо Мозга).

Направление — **из репозитория**: эталон версии живёт в `biblio` (`master`),
и боевое место должно быть его копией. Обратное (боевое место → репозиторий)
приводит к тому, что репозиторий перестаёт быть эталоном, и к двойным демонам:
скрипт сам поднимает процессы, а супервизор поднимает их же после смерти
процессов — в области появляются две копии сторожа (а лечащий берёт аккаунты
у Кармана дважды). Урок 22.11: раскатка — копия файлов + перезапуск, который
делает супервизор.

Что делает:
 1. Копирует файлы сторожей из `biblio` `master` в `C:\\Users\\valstan\\bin`.
 2. Останавливает **устаревших менеджеров фонового режима** — копии из дерева
    репозитория (программа живёт в своём месте, PR #79). Оставшийся такой
    менеджер — второй надзиратель демонов: демоны поднимаются в один и тот
    же момент (живой случай 23.11).
 3. Ставит программу в своё место и поднимает фоновый режим **оттуда**.
 4. Останавливает демонов — поднимает их программа (дублей не будет).
 5. Проверяет: компиляция, живые демоны, вердикты сессий, состояние сети.
"""
import json
import re
import os
import subprocess
import sys
import time
from pathlib import Path

# Ядро — рядом (в этом же каталоге): из него берётся **правило**, откуда
# эта машина берёт код (`own_ref`). Правило одно на программу — раскатка и
# кнопка «Обновить программу» зовут одну и ту же функцию.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from minigen_core import own_ref  # noqa: E402
import minigen_core as core     # noqa: E402 — отметки «остановили по плану»

BIN = Path(r"C:\Users\valstan\bin")
# Репозиторий-эталон — ТОТ ЖЕ, где лежит этот скрипт.
# ⚠️ 23.11: раньше путь был зашит (`D:\valstan\REPO\biblio`), и скрипт,
# запущенный из другой копии (например, из worktree на старой ветке),
# раскатывал по СТАРОМУ списку файлов и без перезапуска панели: правки
# в master доезжали не полностью. Теперь эталон — всегда тот репозиторий,
# из которого запущен скрипт, а список файлов — из его origin/master.
REPO = Path(__file__).resolve().parents[2]
REL = "tools/minimax-project-areas"
# Мост программы — вторая половина боевого места (07.12, промт КАРМАНА #1409).
# ⚠️ Боевое место — это **две** папки: `bin` (ядро и сторожа — едут раскаткой)
# и `bridge/` установленной программы (надзиратель демонов, отчёты, промты —
# едут **пересборкой окна**). Правка в мосте (правдивый отчёт о падении демона,
# пометка плановой остановки) на машину попадает только так.
BRIDGE_REL = "tools/minigen-gui/bridge"
# Панель и её супервизор в списке НЕ БЫЛИ — 23.11 они архивированы (Ф6):
# веб-панель :8099 и страница управления :8098 заменены программой
# «МиниГен» (tools/minigen-gui). Демонов теперь держит сама программа.
FILES = ("minigen_core.py", "minimax-netwatch.py", "minimax-sessionwatch.py",
         "minimax-autheal.py", "minimax-switch.py", "minimax-orphans.py",
         "mcode-project-start.ps1", "mcode-project-stop.ps1",
         "mcode-project-title.ps1", "make-mcode-project-shortcuts.ps1",
         # 24.11: клиент канала промтов раздела — та же история, что и у соседей:
         # утилита проекта лежит рядом с остальными, чтобы её можно было звать
         # отовсюду, а не только из дерева репозитория.
         "karman_prompts.py",
         # 26.11 (D-190, промт #100): у программы «МиниГен» свой раздел промтов
         # (`MiniGen`) и свой токен (`PROMPTS_TOKEN_MINIGEN`) ⇒ свой клиент.
         # Лежит рядом с клиентом дома утилит, чтобы его тоже можно было звать
         # отовсюду.
         "minigen_karman_prompts.py",
         # 24.11: время программы — везде Москва, Россия (UTC+3). Модуль нужен
         # и демонам, и мосту (он грузит ядро из bin).
         "minigen_time.py",
         # 26.11 (промт #172): паспорт нитки и решение о лечении сессии —
         # модуль сторожа сессий. Без него в списке демон на машине не
         # поднимется (сторож грузит его при старте).
         "minigen_thread.py",
         # 27.11 (watchdog очков): модуль остатка очков и порогов. Лечащий
         # грузит его как **мягкую зависимость** (рядом с собой) ⇒ без него в
         # списке раскатка затирала бы свежую правку лечащего старым модулем,
         # а порог «остаток очков» на машине жил бы не из master'а.
         "minimax-points.py",
         # 10.12.2026 (сигнал смены аккаунта): общий модуль сигнала
         # `[account-switch]`. Его грузят **обе** версии — лечащий полной
         # версии (рядом с собой) и ядро лайт-версии (ищет рядом с собой и в
         # боевой папке) ⇒ без него в списке раскатка не довезла бы модуль до
         # машины, и сигнал после смены аккаунта не уходил бы в сессию Bunny.
         "minigen_account_signal.py",
         # 28.11 (источник истины карусели): каркас ночной карусели и обёртки
         # проектов. До этого они жили ТОЛЬКО на машине ⇒ правка дефекта самой
         # карусели не могла попасть в репозиторий (промт КАРМАНА #184). Лежат в
         # подкаталоге `carousel/` ⇒ на машине — тоже подкаталогом: каркас берёт
         # сторожа из каталога уровнем выше, обёртки — каркас рядом с собой.
         "carousel/matrica-night-carousel.py",
         "carousel/minigen-night-carousel.py",
         # 05.12 (живой случай: «много окон терминала открывается с gh»):
         # полосы спрашивали GitHub на каждый промт и **без** `CREATE_NO_WINDOW`
         # ⇒ каждое обращение открывало окно консоли, а список PR брался по
         # разу на каждый промт ⇒ поток запросов. Модуль рядом с полосами:
         # тихий вызов + кэш списка PR на полчаса. Мягкий: без него полосы
         # работают как раньше.
         "carousel/gh_quiet.py",
         # 30.11 (D-267): круглосуточный флот — управляющий кругом,
         # воркер проекта, общий счётчик слотов, реестр круга, клиент КАРМАНА.
         "carousel/fleet_carousel.py",
         "carousel/project_carousel.py",
         "carousel/fleet_slots.py",
         "carousel/fleet_registry.py",
         "carousel/fleet_karman.py",
         # 01.12 (промт КАРМАНА #471): подъём нитки **вкладкой в «МиниГене»** —
         # общий способ для круга и каруселей смены (очередь заданий программы
         # и честный откат на режим без окна). Без этого файла в списке раскатка
         # стёрла бы правку старым модулем, и круг поднял бы нитку без окна.
         "carousel/fleet_launch.py",
         # ⚠️ 30.11 (вкладка «Флот» программы): модуль `minigen_fleet.py`
         # лежит в `tools/minigen-gui/bridge/`, и в этом списке его **нет**
         # по умыслу. Список везёт **демонам** в `bin`, а мостовые модули
         # едут вместе с программой: раскатка копирует дерево моста целиком
         # (`_copy_tree` от `tools/minigen-gui/bridge` в папку программы).
         # Если добавить его сюда, на машине появится лишняя копия файла в
         # `bin`, а каталог демонов в `sys.path` стоит раньше моста ⇒ мост
         # импортировал бы **другую** копию того же модуля.
         "carousel/sarafan-night-carousel.py",
        # 04.12 (промт КАРМАНА #1190): смотритель ночных полос и общий замок
        # полосы. Смотрителя поднимает надзиратель демонов программы ⇒ полоса
        # не умирает вместе с родителем; замок — чтобы два надзирателя не
        # подняли две полосы (два писателя в одном дереве, ADR-0011).
        "carousel/night_watchdog.py",
        "carousel/lane_lock.py",
        # 08.12 (решение владельца): ночные полосы отключены — на машине лежит
        # файл-замок `NIGHT_CAROUSELS_DISABLED`. Он **в списке раскатки**
        # намеренно: раскатка восстанавливает замок из master, иначе полосы
        # вернулись бы к работе после любой раскатки (файл-флаг проверяет
        # каркас `matrica-night-carousel.py` ⇒ одна проверка закрывает все три
        # полосы). Чтобы вернуть полосы — снять файл и вернуть записи `LANES`.
        "carousel/NIGHT_CAROUSELS_DISABLED")
# ⚠️ **Конфиг областей (`mcode-project-areas.json`) в списке раскатки НЕТ — и
# это решение, а не забывчивость** (канон владельца 27.11):
#
# - области — **локальная вещь компьютера**: рабочие папки агентов и их
#   состав живут на машине владельца, а на другом компьютере должны быть
#   **свои** локальные области. Синхронизировать их на GitHub нельзя;
# - поэтому конфиг **не лежит в репозитории** и **не приезжает раскаткой**:
#   раскатка, доставляющая список областей, залила бы чужие локальные
#   области на чужую машину (или стёрла бы свои);
# - конфиг пишет **сама программа** (`minigen_state.write_projects`, атомарно) —
#   он и есть источник правды на машине;
# - приёмка `test_rollout_covers_runtime_files.py` знает про такой класс:
#   файл без запасного пути, но **локальный**, обязан быть и в списке
#   раскатки **отсутствовать**, и в git **отсутствовать**.
# ⚠️ 23.11: `minimax-autheal.py` в списке НЕ БЫЛ — раскатка выкладывала
# сторожей, но не лечащего. Отсюда и расхождение «репозиторий ↔ машина»:
# правки лечащего жили только на машине, а эталон (master) отставал, и
# раскатка откатывала бы свежие правки. Лечащий — самый опасный демон
# (перезапускает десктопы), значит его-то и не выкладывали.
#
# ⚠️ 23.11 (четвёртый раз, ночь): `minimax-switch.py` в списке НЕ БЫЛ — а его
# грузит ядро (`core.running_areas()`) и лечащий. Правка «не мигать окнами»
# (CREATE_NO_WINDOW) жила в репозитории, но на машину не доехала ⇒ окна
# мигали по-прежнему: сторож сессий зовёт эту проверку каждые ~10 с.
# `minimax-orphans.py` — тоже в списке теперь (детектор оборванных
# субагентов; раньше ехал только случайно).
#
# ⚠️ Правило на будущее: список файлов раскатки — это **все** файлы, которые
# демоны грузят в рантайме. Приёмы `test_rollout_covers_runtime_files.py`
# проверяет это автоматически (иначе класс «забыли файл» повторяется).
#
# Плюс проверка журнала на «сбой прохода»: демон может молча падать на каждом
# проходе (процесс жив ⇒ супервизор его не перезапускает ⇒ 9,5 часов никто
# не оживал сессий). Скрипт обязан это видеть и сказать, а не отчитаться
# «готово».
#
# ⚠️ 23.11 (второй раз): `mcode-panel.js` в списке НЕ БЫЛ — правку атомарной
# записи конфига областей раскатка на машину не везла ⇒ гонка жила и после
# мержа в master. Проверено: живая копия панели отличалась от master РОВНО
# этой правкой (1 вставка, 7 удалений), посторонних правок на машине нет.
#
# ⚠️ 23.11 (третий раз, Ф6): с архивированием панели раскатка больше не
# перезапускает её — перезапуск панели заменён перезапуском ДЕМОНОВ:
# их поднимает программа «МиниГен» (мост в режиме `--daemon`).



def master_file(name: str, ref: str = "origin/master") -> bytes:
    r = subprocess.run(["git", "-C", str(REPO), "show", ref + ":" + REL + "/" + name],
                       capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0 or not r.stdout.strip():
        raise SystemExit("не прочитал из " + ref + ": " + name)
    return r.stdout


#: Демон-смотритель ночных полос (промт КАРМАНА #1190). Он **не** входит в
#: тройку «классических» демонов, но раскатка обязана убедиться, что он
#: поднялся: иначе правка молчала бы на боевом месте — ровно тот класс
#: дефекта, который чинит сам промт.
NIGHT_WATCHDOG = "night_watchdog.py"

#: Классические демоны программы (их тройка — в `bridge/minigen_daemons.py`).
CLASSIC_DAEMONS = ("minimax-netwatch.py", "minimax-sessionwatch.py",
                   "minimax-autheal.py")

#: Сколько ждать демонов **готовности** (потолок).
#:
#: ⚠️ Живой случай 05.12: ждали фиксированные 140 с и сразу смотрели ⇒ на
#: загруженной машине раскатка объявляла «2 из 3» и «ЕСТЬ ОШИБКИ», хотя
#: демоны поднимались через минуту. Теперь ждём готовности; потолок — 5 минут
#: (демоны встают по очереди с паузой 20 с, четыре демона ⇒ ~80 с плюс
#: подъём на загруженной машине).
DAEMON_WAIT_MAX = 300

#: Как опознать демона по командной строке (путь машины — с обратными
#: слэшами ⇒ приводим к прямым; смотритель лежит в подкаталоге `carousel/`).
DAEMON_CMD_RE = re.compile(
    r"((?:carousel/)?(?:night_watchdog|minimax-(?:netwatch|sessionwatch|autheal))\.py)\s*$")


def daemons_alive() -> list[str]:
    """Какие демоны живы (без аргументов — сам демон, не разовый вызов)."""
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
         "Where-Object { $_.CommandLine -like '*minimax-netwatch.py' -or "
         "$_.CommandLine -like '*minimax-sessionwatch.py' -or "
         "$_.CommandLine -like '*minimax-autheal.py' -or "
         "$_.CommandLine -like '*%s' } | "
         "ForEach-Object { $_.CommandLine }" % NIGHT_WATCHDOG],
        capture_output=True, text=True, timeout=60)
    alive = []
    for line in (out.stdout or "").splitlines():
        # ⚠️ Путь машины — обратными слэшами ⇒ приводим к прямым, иначе
        # смотритель (`carousel\night_watchdog.py`) не узнается.
        match = DAEMON_CMD_RE.search(line.strip().replace("\\", "/"))
        if match:
            alive.append(match.group(1))
    return alive


# ─────────────────────────────────────────────── установка программы

PROGRAM_SRC = REPO / "tools" / "minigen-gui"
PROGRAM_ROOT = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "МиниГен"
# Локальный API программы: на нём и надзиратель демонов, и статус.
API_PORT = 8097

LAUNCHER_CMD = """@echo off
rem MiniGen launcher (installed copy, ASCII only).
setlocal
cd /d "%~dp0"
if not exist "%~dp0electron\\dist\\electron.exe" (
  echo Electron runtime not found - re-run the rollout.
  pause
  exit /b 1
)
start "" "%~dp0electron\\dist\\electron.exe" "%~dp0app"
"""

#: Ручной запускатель фонового режима.
#:
#: ⚠️ **Не автозапуск** (заказ владельца 08.12.2026): основная версия не
#: должна подниматься при входе в Windows. Этот файл — ручной запуск
#: фонового режима, и раскатка пользуется им, чтобы новая сборка вступила в
#: силу. Нигде не зарегистрирован.
BACKGROUND_CMD = """@echo off
rem MiniGen background mode (MANUAL start, not an autostart entry): the daemons
rem (healer, network watcher, session watcher) stay alive without a window.
rem ASCII only.
setlocal
cd /d "%~dp0"
set "PYTHONW=%LOCALAPPDATA%\\Programs\\Python\\Python312\\pythonw.exe"
if not exist "%PYTHONW%" set "PYTHONW=pythonw.exe"
start "" "%PYTHONW%" "%~dp0app\\bridge\\minigen_bridge.py" --daemon
"""

#: Имя файла ручного запускателя фонового режима.
BACKGROUND_CMD_NAME = "Фоновый режим.cmd"


def _copy_tree(src: Path, dst: Path, skip=()) -> int:
    """Скопировать дерево, **не падая** на занятых файлах.

    ⚠️ Живой случай (23.11, 00:00): открытое окно «МиниГена» держит файлы
    Electron-рантайма (`WinError 32`), и раскатка на этом падала целиком —
    хотя демоны к тому моменту уже были обновлены, а не обновлялся только
    рантайм (он меняется редко). Теперь занятые файлы пропускаем и говорим
    о них: программа подхватит их при следующем запуске.
    """
    import fnmatch
    import shutil

    if not src.is_dir():
        return 0
    copied = 0
    locked: list[str] = []
    for path in src.rglob("*"):
        if any(fnmatch.fnmatch(path.name, pat) for pat in skip):
            continue
        target = dst / path.relative_to(src)
        if path.is_dir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(path, target)
            copied += 1
        except OSError:
            locked.append(path.name)
    if locked:
        print("   ⚠️ %d файлов заняты (открыто окно «МиниГена»?) — пропущены: %s"
              % (len(locked), ", ".join(locked[:4]) + ("…" if len(locked) > 4 else "")))
    return copied


def _clean_stale_bundles(dst: Path) -> int:
    """Убрать старые бандли окна: имя сборки содержит хеш, и каждая раскатка
    оставляла в установленной папке ещё один мёртвый файл.

    Занятый файл (открытое окно программы) не удаляем — переживёт до следующей
    раскатки.
    """
    assets = dst / "out" / "renderer" / "assets"
    if not assets.is_dir():
        return 0
    keep = set()
    try:
        page = (dst / "out" / "renderer" / "index.html").read_text(encoding="utf-8")
        keep = set(re.findall(r"assets/([A-Za-z0-9_.-]+)", page))
    except OSError:
        pass
    removed = 0
    try:
        items = list(assets.iterdir())
    except OSError:
        return 0
    for item in items:
        if item.name in keep:
            continue
        try:
            item.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def _npm(args: list[str]) -> list[str]:
    """Команда npm: на Windows npm — это .cmd, его надо звать через cmd.

    ⚠️ Та же оговорка, что в мосте программы (`bridge/minigen_update.py`):
    `npm` на Windows — это `npm.cmd`, а `CreateProcess` такие файлы не запускает
    ⇒ нужен `cmd.exe /c`.
    """
    import shutil

    npm = shutil.which("npm") or "npm"
    if npm.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c", npm] + args
    return [npm] + args


def _git_out(args: list[str]) -> str:
    """Вывод git-команды (пусто — команда не сработала)."""
    try:
        res = subprocess.run(["git", "-C", str(REPO)] + args,
                             capture_output=True, text=True, timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return ""
    if res.returncode != 0:
        return ""
    return (res.stdout or "").strip()


def _git_ok(args: list[str]) -> bool:
    """True — команда git отработала успешно (код 0)."""
    try:
        res = subprocess.run(["git", "-C", str(REPO)] + args,
                             capture_output=True, text=True, timeout=60,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return res.returncode == 0


def target_hash(ref: str = "origin/master") -> str:
    """**Полный** хеш коммита, который раскатывается.

    ⚠️ Полный, а не короткий: метка сборки в `build-info.json` — короткий хеш,
    а `git rev-parse --short` со временем **удлиняется** (новые объекты могут
    сделать короткий префикс неоднозначным). Сравнение по полному хешу
    (метка — его префикс) от этого не ломается.
    """
    return _git_out(["rev-parse", ref])


def head_hash() -> str:
    """Полный хеш коммита рабочего дерева (то, из чего собирается окно)."""
    return _git_out(["rev-parse", "HEAD"])


def resolve_hash(rev: str) -> str:
    """Полный хеш по любому обозначению (метка сборки — короткий хеш).

    Пусто — коммит неизвестен репозиторию (например, окно собрано в другой
    копии репозитория): тогда свежесть бандла доказать нечем.
    """
    rev = (rev or "").strip()
    if not rev:
        return ""
    return _git_out(["rev-parse", "--verify", "%s^{commit}" % rev])


def is_ancestor(ancestor: str, descendant: str) -> bool:
    """Входит ли коммит `ancestor` в историю `descendant` (или он и есть)."""
    if not ancestor or not descendant:
        return False
    if ancestor == descendant:
        return True
    return _git_ok(["merge-base", "--is-ancestor", ancestor, descendant])


def tracked_dirty() -> bool:
    """Есть ли незакоммиченные правки в **отслеживаемых** файлах.

    ⚠️ Только отслеживаемые: новые (незакоммиченные) файлы сборку не трогают
    (сборка пишет в `out/`, который в игноре) — тот же порядок, что и в
    обновлении из окна (`bridge/minigen_update.py`).
    """
    return bool(_git_out(["status", "--porcelain", "--untracked-files=no"]))


def build_window() -> tuple[bool, str]:
    """Собрать окно (`npm run build`) — вернуть (удалось, хвост вывода)."""
    res = subprocess.run(_npm(["run", "build"]), cwd=str(PROGRAM_SRC),
                         capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=1800,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if res.returncode == 0:
        return True, ""
    tail = ((res.stderr or "") + "\n" + (res.stdout or "")).strip().splitlines()[-8:]
    return False, "\n".join(tail)


def ensure_fresh_bundle(ref: str = "origin/master", rebuild: bool = True) -> tuple[bool, str]:
    """Окно перед раскаткой должно содержать **тот же код**, что и демоны.

    ⚠️ Зачем (живой случай 27.11): раскатка ставит бандл окна из `out/` рабочего
    дерева, а демонов — из `ref` (master). Стоило в master залить правки и **не
    пересобрать** окно — раскатка проходила «успешно», а окно оставалось на
    старой сборке (метка `0d6094f` при master `f8d07b3`). Владелец видел
    «свежую» программу, а в окне не было новой кнопки. Перезапуск окна **не
    помогал**: перезапускался тот же старый бандл.

    Теперь правило **в самой раскатке**: бандл окна должен быть собран из кода,
    в котором есть раскатываемый коммит. Не содержит ⇒ пересобрать; пересобрать
    не из чего ⇒ честно сказать и **не раскатывать** (молчаливый старый бандл —
    ровно тот дефект, который чиним).

    Проверка — по **предку**, а не по точному равенству: бандл, собранный из
    ветки, что содержит master, свежее master'а — и он годится. Старее master'а
    (нет master'а в его истории) — не годится: именно это и было «окно старое».

    Возвращает (готово, почему нет).
    """
    target = target_hash(ref)
    if not target:
        return False, "не знаю, какой коммит раскатываю (%s)" % ref

    label = built_commit()
    label_full = resolve_hash(label)
    if label_full and is_ancestor(target, label_full):
        return True, ""

    head = head_hash()
    if head and not is_ancestor(target, head):
        return False, ("рабочее дерево на %s, а раскатывается %s — в дереве нет "
                       "раскатываемого кода, окно из него не собрать. Поставь "
                       "дерево на нужный коммит (git fetch && git checkout %s) "
                       "и повтори" % (head[:7], target[:7], ref))

    if not rebuild:
        return False, ("окно собрано из %s, а раскатывается %s — пересборка "
                       "выключена" % (label or "без метки", target[:7]))

    if tracked_dirty():
        return False, ("в исходниках есть незакоммиченные правки — сборка впишет "
                       "их в бандл, а метка скажет «это коммит %s». Чужую работу "
                       "не затираем: разберись с правками и повтори" % target[:7])

    if not (PROGRAM_SRC / "node_modules").is_dir():
        return False, ("в исходниках нет node_modules — поставь зависимости "
                       "(npm install в tools/minigen-gui) и повтори")

    print("   окно собрано из %s, а раскатывается %s — пересобираю (npm run build)"
          % (label or "без метки", target[:7]))
    good, why = build_window()
    if not good:
        return False, ("сборка окна не прошла — окно осталось бы старым:\n%s"
                       % why[-800:])
    label = built_commit()
    label_full = resolve_hash(label)
    if not (label_full and is_ancestor(target, label_full)):
        return False, ("после сборки окно из %s, а раскатывается %s — "
                       "окно осталось бы старым" % (label or "без метки", target[:7]))
    return True, ""


def built_commit(program_src: Path | None = None) -> str:
    """Коммит, из которого **собран бандл окна** (файл метки рядом с бандлом).

    ⚠️ Зачем (живой случай 24.11): «версия на месте» должна описывать
    установленный бандл, а не коммит рабочего дерева. Иначе раскатка (например,
    после мержа одних документов, без пересборки) записывала в `version.json`
    коммит master, а окно работало на старой сборке — и владелец вечно видел
    «на диске новее, окно старое», а перезапуск **не помогал**: перезапускался
    тот же бандл. Теперь версия берётся из самого бандла ⇒ расхождение
    невозможно по построению.

    Пусто — сборка без метки (тогда раскатка возьмёт коммит рабочего дерева).
    """
    src = program_src or PROGRAM_SRC
    try:
        data = json.loads((src / "out" / "build-info.json").read_text(encoding="utf-8"))
        commit = str((data or {}).get("commit") or "").strip()
        if commit:
            return commit
    except (OSError, ValueError, TypeError):
        pass
    return ""


def install_program() -> bool:
    """Поставить программу в своё место и переписать ярлыки.

    ⚠️ Зачем отдельно от репозитория (23.11): если программа живёт в
    рабочем дереве, её версия зависит от того, какая ветка там checkout.
    Любой `git checkout` (у нас этим занимаются агенты) молча меняет
    программу, запущенную у владельца, — и ярлыки «указывают на ветку».
    Своё место: версия определена, репозиторий её не трогает.

    Исходники при этом остаются в репозитории: программа знает их
    (настройка `codeRepo`) и правит их через PR.

    Рядом с программой пишется `version.json` — какая версия установлена.
    """
    import json
    import shutil

    if not (PROGRAM_SRC / "out" / "main" / "index.js").is_file():
        print("   ⚠️ программа не собрана (нет out/main/index.js) — "
              "запустите `npm run build` в tools/minigen-gui и повторите")
        return False
    app = PROGRAM_ROOT / "app"
    electron = PROGRAM_ROOT / "electron"
    app.mkdir(parents=True, exist_ok=True)
    electron.mkdir(parents=True, exist_ok=True)

    count = _copy_tree(PROGRAM_SRC / "node_modules" / "electron" / "dist",
                       electron / "dist")
    for name in ("package.json", "path.txt"):
        src = PROGRAM_SRC / "node_modules" / "electron" / name
        if src.is_file():
            shutil.copy2(src, electron / name)
    _copy_tree(PROGRAM_SRC / "out", app / "out")
    _clean_stale_bundles(app)
    _copy_tree(PROGRAM_SRC / "bridge", app / "bridge", skip=("__pycache__", "*.pyc"))
    (app / "docs").mkdir(parents=True, exist_ok=True)
    src = PROGRAM_SRC / "docs" / "knowledge-pack.md"
    if src.is_file():
        shutil.copy2(src, app / "docs" / "knowledge-pack.md")
    shutil.copy2(PROGRAM_SRC / "package.json", app / "package.json")
    (PROGRAM_ROOT / "Запустить.cmd").write_bytes(LAUNCHER_CMD.encode("ascii"))
    (PROGRAM_ROOT / BACKGROUND_CMD_NAME).write_bytes(BACKGROUND_CMD.encode("ascii"))

    # Версия установленной копии: **коммит, из которого собран бандл**, + время
    # установки. Урок 23.11: программа без версии меняется вместе с веткой
    # репозитория; установленная копия версию имеет, и показывает её в окне.
    # ⚠️ 24.11: коммит берётся из метки сборки (`out/build-info.json`), а не из
    # `HEAD` рабочего дерева — иначе «версия на месте» могла уехать вперёд
    # относительно бандла, и окно вечно просило перезапуск, который не помогал.
    import time
    commit = built_commit()
    if not commit:
        # запасной путь: сборка без метки — коммит рабочего дерева
        try:
            res = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                                 capture_output=True, text=True, timeout=15,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            commit = (res.stdout or "").strip()
        except Exception:  # noqa: BLE001
            commit = ""
    version = {"commit": commit, "installed_at": int(time.time()),
               "source": str(REPO)}
    # Родословная копии (заказ владельца 24.11): в версии программы видно,
    # какая это копия, из какого семейства и от какой версии форк.
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "mg_lineage", str(PROGRAM_SRC / "bridge" / "minigen_lineage.py"))
        lineage_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(lineage_mod)
        version = lineage_mod.stamp(version)
    except Exception:  # noqa: BLE001
        pass        # родословная — дополнительный штрих, без неё раскатка идёт
    (PROGRAM_ROOT / "version.json").write_text(
        json.dumps(version, ensure_ascii=False, indent=2), encoding="utf-8")

    # настройки: где исходники (для правок и PR)
    settings_path = (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
                     / "minigen-gui" / "settings.json")
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    data = {}
    if settings_path.is_file():
        try:
            data = json.loads(settings_path.read_text(encoding="utf-8"))
        except ValueError:
            data = {}
    if not data.get("codeRepo"):
        data["codeRepo"] = str(REPO)
        settings_path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    print("   программа поставлена: %s (electron: %d файлов)" % (PROGRAM_ROOT, count))

    # ярлыки: рабочий стол. Автозапуск — ВЫКЛЮЧЕН (заказ владельца
    # 08.12.2026): основная версия не должна подниматься при входе в Windows.
    ps = r'''
$ErrorActionPreference = "SilentlyContinue"
$root = "%s"
$shell = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath("Desktop")
$link = $shell.CreateShortcut((Join-Path $desktop "МиниГен.lnk"))
$link.TargetPath = (Join-Path $root "Запустить.cmd")
$link.Arguments = ""
$link.WorkingDirectory = $root
$link.Description = "МиниГен — единая программа с графическим интерфейсом"
$link.Save()
$old = Join-Path $desktop "МиниГен — панель (управление).lnk"
if (Test-Path $old) { Move-Item $old (Join-Path $root "МиниГен — панель (управление).lnk") -Force }
$startup = [Environment]::GetFolderPath("Startup")
foreach ($stale in @("МиниГен (демоны).lnk", "МиниГен.lnk")) {
  $path = Join-Path $startup $stale
  if (Test-Path $path) { Rename-Item -LiteralPath $path -NewName "$stale.disabled" -Force }
}
''' % str(PROGRAM_ROOT)
    proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        print("   ⚠️ ярлыки: %s" % ((proc.stderr or "").strip()[:200]))
    else:
        print("   ярлыки: рабочий стол (автозапуск выключен) → %s" % PROGRAM_ROOT)
    return True


# ─────────────────────────────────────────────── остановка процессов

def terminate_pid(pid: int) -> bool:
    """Остановить процесс по pid — **даже если он повышенный**.

    ⚠️ Живой случай 24.11: программа, поднятая с повышенными правами, не
    видна ни WMI (командной строки нет — `Win32_Process.CommandLine` пуст),
    ни `taskkill` («доступ запрещён»). Право `PROCESS_TERMINATE` на такой
    процесс у нас есть ⇒ останавливаем через него.

    Проверено на этой машине: `OpenProcess(PROCESS_TERMINATE)` — открылся,
    `OpenProcess(PROCESS_VM_READ)` — «доступ запрещён» (оттого и пустая
    командная строка в WMI).
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x0001, False, int(pid))  # PROCESS_TERMINATE
        if not handle:
            return False
        try:
            return bool(kernel32.TerminateProcess(handle, 1))
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001
        return False


def supervisor_pid() -> int:
    """Pid надзирателя — по файлу-подсказке блокировки (0 — неизвестно).

    ⚠️ Живой случай 24.11: надзиратель, поднятый с повышенными правами,
    WMI не показывает ⇒ раскатка его не видела и оставляла жить: старый
    код держал порт `:8097`, новый выходил («фоновый режим уже работает»),
    и программа жила на старом коде. А надзиратель известен — он записан
    в файле блокировки.
    """
    info = (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
            / "minigen-gui" / "supervisor.json")
    try:
        data = json.loads(info.read_text(encoding="utf-8"))
        return int((data or {}).get("pid") or 0)
    except (OSError, ValueError, TypeError):
        return 0


def daemon_pids_visible() -> list[int]:
    """Pid'ы демонов, которых видит WMI (те, что с обычными правами)."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Where-Object { $_.CommandLine -like '*minimax-netwatch.py' -or "
          "$_.CommandLine -like '*minimax-sessionwatch.py' -or "
          "$_.CommandLine -like '*minimax-autheal.py' -or "
          "$_.CommandLine -like '*%s' } | "
          "ForEach-Object { $_.ProcessId }" % NIGHT_WATCHDOG)
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, text=True, timeout=60,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    pids: list[int] = []
    for token in (res.stdout or "").split():
        if token.strip().isdigit():
            pids.append(int(token.strip()))
    return pids


def daemon_children_of(supervisor_pid: int) -> list[int]:
    """Дети надзирателя — их видно даже без командных строк.

    ⚠️ Живой случай 24.11: демоны, поднятые **повышенным** надзирателем, не
    видны ни WMI (у них пустая командная строка), ни `taskkill`. Но **родитель**
    у них виден всегда ⇒ по нему их и находим. Иначе раскатка оставила бы их
    жить, а новый надзиратель поднял бы **вторые** копии (урок 22.11: два
    лечащих брали аккаунты дважды).
    """
    if not supervisor_pid:
        return []
    ps = ("Get-CimInstance Win32_Process | Where-Object { $_.ParentProcessId -eq %d } | "
          "ForEach-Object { $_.ProcessId }" % int(supervisor_pid))
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, text=True, timeout=60,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    pids: list[int] = []
    for token in (res.stdout or "").split():
        if token.strip().isdigit():
            pids.append(int(token.strip()))
    return pids


def process_started_at(pid: int) -> str:
    """Когда процесс был создан (по данным WMI) — пусто, если его нет."""
    ps = ("Get-CimInstance Win32_Process -Filter \"ProcessId=%d\" | "
          "ForEach-Object { $_.CreationDate.ToString('yyyy-MM-dd HH:mm:ss') }" % int(pid))
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, text=True, timeout=30,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return (res.stdout or "").strip().splitlines()[0] if (res.stdout or "").strip() else ""


def daemon_pids_from_journal() -> list[int]:
    """Pid'ы демонов, которых поднял надзиратель, — по журналу.

    ⚠️ Живой случай 24.11: демоны могут быть не видны ни WMI (нет командной
    строки), ни через API (надзиратель уже мёртв), ни по родителю (файл
    блокировки устарел). Но **надзиратель писал их pid'ы в журнал**
    («ДЕМОНЫ: лечащий не жил — поднял (pid …)») ⇒ это последний способ найти
    их и остановить, чтобы новый надзиратель не поднял вторые копии.

    ⚠️ Pid переиспользуется! Поэтому берём только те, что **живут и созданы
    не позже** записи в журнале: иначе можно убить чужой процесс, которому
    достался этот номер.
    """
    journal = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web" / "journal.log"
    try:
        tail = journal.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]
    except OSError:
        return []
    pids: list[int] = []
    for line in tail:
        match = re.search(r"^\[(?P<ts>[\d\-]+ [\d:]+)\].*поднял\s*\(pid\s+(?P<pid>\d+)\)",
                          line)
        if not match:
            continue
        pid = int(match.group("pid"))
        if pid in pids:
            continue
        born = process_started_at(pid)
        if born and born <= match.group("ts"):
            pids.append(pid)
    return pids


def mark_daemons_planned() -> None:
    """Отметить демонов «остановлены по плану» — раскатка сейчас их снимет.

    ⚠️ Промт КАРМАНА #1409: раскатка останавливает демонов **сама** (и поднимает
    их заново — программа это делает). Надзиратель видел такой останов как
    «демон упал» ⇒ в корзину КАРМАНА уходила задача «починить программу» про
    остановку, которую заказала сама программа (живые случаи 05–06.12: промты
    #1391, #1409). Отметка — в файле программы: останавливает раскатка, а
    замечает надзиратель (другой процесс).
    """
    for script in CLASSIC_DAEMONS + ("carousel/" + NIGHT_WATCHDOG,):
        try:
            core.mark_daemon_planned(script)
        except Exception:  # noqa: BLE001 — отметка не должна сорвать раскатку
            pass


def stop_daemons() -> int:
    """Остановить демонов — и тех, кого WMI не видит.
    ⚠️ Живой случай 24.11: демоны, поднятые с повышенными правами, WMI не
    показывает ⇒ обычная остановка их пропускала, а новый надзиратель (с
    правами пониже) считал, что демонов нет, и поднимал **вторые** копии
    (урок 22.11: два лечащих брали аккаунты дважды). Поэтому pid'ы берём у
    надзирателя (API — он видит демонов своими правами) и останавливаем их
    напрямую.
    """
    mark_daemons_planned()          # ← до остановки: надзиратель увидит отметку
    pids: list[int] = []
    data = api_status()
    for item in (data.get("daemons") or []):
        for pid in item.get("pids") or []:
            try:
                pids.append(int(pid))
            except (TypeError, ValueError):
                continue
    for pid in daemon_pids_visible():
        if pid not in pids:
            pids.append(pid)
    # API мог и не ответить (надзиратель уже мёртв) ⇒ берём демонов по
    # родителю: они — дети надзирателя, и родитель виден даже тогда, когда
    # командная строка процесса не видна (живой случай 24.11).
    for pid in daemon_children_of(supervisor_pid()):
        if pid not in pids:
            pids.append(pid)
    # и последний способ — журнал: надзиратель писал, кого поднял.
    for pid in daemon_pids_from_journal():
        if pid not in pids:
            pids.append(pid)
    stopped = 0
    for pid in pids:
        if terminate_pid(pid):
            stopped += 1
            print("   остановлен демон (pid %d)" % pid)
    return stopped


# ────────────────────────────────────────────── рабочие процессы полос смены

#: Скрипты полос смены (каждая — долгоживущий рабочий процесс).
LANE_SCRIPTS = ("minigen-night-carousel.py", "sarafan-night-carousel.py",
                "matrica-night-carousel.py")


def lane_processes() -> list[tuple[int, str]]:
    """Живые процессы полос смены: (pid, командная строка)."""
    ps = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
          "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Where-Object { $_.CommandLine -like '*night-carousel.py*' } | "
          "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }")
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=60,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    out: list[tuple[int, str]] = []
    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if "|" not in line:
            continue
        pid_text, _, cmd = line.partition("|")
        try:
            pid = int(pid_text.strip())
        except ValueError:
            continue
        out.append((pid, cmd.strip()))
    return out


def lane_workers_to_stop(processes: list[tuple[int, str]]) -> list[int]:
    """Какие процессы полос надо остановить, чтобы правка **доехала**.

    ⚠️ Живой случай 05.12: полоса смены — **долгоживущий** процесс (её
    поднимает смотритель, только если она не жива). Раскатка меняла файлы, но
    полоса продолжала работать на **старом** коде ⇒ правка не действовала:
    окна от `gh` и поток запросов остались, хотя код на диске был новый.

    Одноразовые проходы (`--once`) и отчёты (`--status`) не трогаем: они и
    так короткие.
    """
    pids: list[int] = []
    for pid, cmd in processes:
        if not any(name in cmd for name in LANE_SCRIPTS):
            continue
        if "--once" in cmd or "--status" in cmd:
            continue
        pids.append(pid)
    return pids


def stop_lane_workers() -> int:
    """Остановить рабочие процессы полос смены (их поднимет смотритель)."""
    stopped = 0
    for pid in lane_workers_to_stop(lane_processes()):
        if terminate_pid(pid):
            stopped += 1
            print("   остановлена полоса (pid %d)" % pid)
    return stopped


# ─────────────────────────────────────────────── менеджеры фонового режима

def manager_processes() -> list[tuple[int, str]]:
    """Живые фоновые менеджеры программы: (pid, командная строка).

    ⚠️ Кодировка вывода PowerShell — UTF-8 **явно**: в команде менеджера есть
    кириллица (путь установки «МиниГен»), и при декодировании по умолчанию
    (кодовая страница консоли) она превращалась в мусор ⇒ сравнение с
    `PROGRAM_ROOT` не сходилось, и установленный менеджер в журнале раскатки
    назывался «устаревшим». Раньше это было безобидно (старый код пропускал
    установленного), теперь — нет: всех надо останавливать.
    """
    ps = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
          "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe'\" | "
          "Where-Object { $_.CommandLine -like '*minigen_bridge.py*' } | "
          "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }")
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                         capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=60)
    out: list[tuple[int, str]] = []
    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if "|" not in line:
            continue
        pid_text, _, cmd = line.partition("|")
        try:
            pid = int(pid_text.strip())
        except ValueError:
            continue
        out.append((pid, cmd.strip()))
    return out


def stop_managers() -> int:
    """Остановить **все** фоновые менеджеры программы.

    ⚠️ ВНИМАНИЕ: функция гасит **живого** надзирателя (по файлу блокировки).
    Из приёмок её можно звать только с подменой `supervisor_pid` — иначе
    приёмка гасит фоновый режим на живой машине (живой случай 24.11: так
    программа осталась без API, а окно — без надзирателя).

    ⚠️ Зачем (живой случай 23.11): программа живёт в своём месте (PR #79), а
    копии из дерева репозитория живут до перезагрузки. Каждая такая копия —
    ещё один надзиратель демонов: два надзирателя поднимают демона в один и
    тот же момент (наблюдалось: демоны перезапустились дважды за две минуты),
    а на Windows перехват порта `:8097` ещё и делит вызовы между экземплярами.

    Останавливаем **и установленный** тоже: раскатка ставит новую программу,
    и старый её экземпляр не должен продолжать работать (он держит порт
    `:8097` — новый экземпляр без порта сразу выйдет, и надзирателем снова
    окажется старый код).

    ⚠️ Живой случай 24.11: раньше мы убивали менеджера и **сразу** поднимали
    нового. Порт ещё держал умирающий процесс ⇒ новый мост не мог поднять
    API и выходил («локальный API не поднялся — выхожу») ⇒ надзирателя не
    было, а раскатка рапортовала «готово» (демоны поднимал лечащий). Теперь
    ждём, пока менеджеры реально ушли.

    Страховка, если новый менеджер не поднимется: демоны умеют поднимать себя
    сами при изменении файла (`respawn_self`) — а файлы раскатка только что
    перезаписала.
    """
    stopped = 0
    for pid, cmd in manager_processes():
        kind = ("устаревший (из дерева репозитория)"
                if str(PROGRAM_ROOT).lower() not in cmd.lower()
                else "установленный")
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       capture_output=True, text=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        print("   остановлен менеджер [%s] (pid %d): %s" % (kind, pid, cmd[:90]))
        stopped += 1
    # ⚠️ Живой случай 24.11: менеджер, поднятый с повышенными правами, в
    # списке WMI не виден (нет командной строки) — а он держит порт `:8097` и
    # надзирает за демонами. Новый менеджер из-за него выходит («фоновый
    # режим уже работает»), и программа живёт на старом коде. Его pid
    # известен: он записан в файле блокировки.
    owner = supervisor_pid()
    if owner and all(pid != owner for pid, _ in manager_processes()):
        if terminate_pid(owner):
            print("   остановлен надзиратель (pid %d) — в WMI его не было" % owner)
            stopped += 1
    # ждём ухода процессов: новый надзиратель без свободного порта выйдет
    deadline = time.time() + 30
    while time.time() < deadline:
        alive = manager_processes()
        if not alive:
            break
        time.sleep(1)
    else:
        print("   ⚠️ менеджеры не ушли за 30 с — новый может не поднять API")

    # ⚠️ Живой случай 24.11: **процесс ушёл — порт ещё отвечает.** Убитый
    # менеджер отдаёт API ещё секунду, и новый менеджер, увидев живой ответ,
    # честно уходит («фоновый режим уже работает — выхожу») ⇒ после раскатки
    # программа остаётся **без API**: ни окно, ни демоны его не поднимут.
    # Поэтому ждём не только ухода процессов, но и освобождения порта.
    deadline = time.time() + 30
    while time.time() < deadline:
        if not api_status():
            break
        time.sleep(1)
    else:
        print("   ⚠️ API ещё отвечает — порт не освободился, новый менеджер "
              "может выйти, не подняв API")
    return stopped


def api_status(port: int = API_PORT, token_file: Path | None = None) -> dict:
    """Ответ локального API программы (пусто — не отвечает).

    `token_file` — файл с токеном (по умолчанию токен программы). Если токена
    нет, запрос не делаем: API без токена всё равно не ответит.
    """
    path = token_file or (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
                          / "minigen-gui" / "bridge-token.txt")
    try:
        token = path.read_text(encoding="utf-8").strip()
    except OSError:
        return {}
    if not token:
        return {}
    import urllib.request
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/status?token=%s" % (port, token),
                timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


def wait_api(timeout: int = 60, port: int = API_PORT) -> dict:
    """Дождаться, пока API программы начнёт отвечать."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = api_status(port=port)
        if data:
            return data
        time.sleep(2)
    return {}


def start_installed_manager() -> bool:
    """Поднять фоновый режим из установленного места (**вручную**, не автозапуск).

    ⚠️ Вывод перенаправляем в DEVNULL, а **не перехватываем**: запускатель
    фонового режима запускает менеджера через `start`, и тот наследует
    дескрипторы. При `capture_output=True` труба остаётся открытой, пока жив
    менеджер (а он живёт всегда), ⇒ `subprocess.run` ждёт EOF **вечно** и
    раскатка зависает на последнем шаге. С DEVNULL дескриптор не наследуется по
    трубе — команда возвращается сразу.

    ⚠️ И проверка: «запустили» ≠ «надзиратель жив» (живой случай 24.11 —
    новый мост вышел, не сумев поднять API, а раскатка сказала «готово»).
    Поэтому ждём ответа API и только потом считаем, что надзиратель есть.

    ⚠️ **Это ручной запуск, а не автозапуск**: основная версия не должна
    подниматься при входе в Windows (заказ владельца 08.12.2026). Здесь её
    поднимает раскатка — потому что раскатка и есть действие владельца.
    """
    autostart = PROGRAM_ROOT / BACKGROUND_CMD_NAME
    if not autostart.is_file():
        print("   ⚠️ нет %s — фоновый режим не поднят" % autostart)
        return False
    # ⚠️ Попыток несколько (живой случай 24.11): новый менеджер увидел ответ
    # умирающего старого и ушёл («фоновый режим уже работает — выхожу») ⇒ API
    # не поднялся вовсе. Повтор после освобождения порта — дешёвое лечение.
    data = {}
    for attempt in (1, 2, 3):
        subprocess.run(["cmd", "/c", str(autostart)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        data = wait_api(timeout=60)
        if data:
            break
        print("   API не поднялся (попытка %d) — ждём порт и пробуем снова" % attempt)
        time.sleep(10)
    if not data:
        print("   ⚠️ API программы не отвечает — надзиратель не поднялся")
        print("      (смотри журнал: «локальный API не поднялся — выхожу»)")
        print("      порт мог держать умирающий менеджер: закройте окно "
              "«МиниГен» и повторите раскатку")
        return False
    supervisor = data.get("supervisor") or {}
    print("   надзиратель: pid %s, демонов %s/%s" % (
        supervisor.get("pid"), data.get("alive_count"), data.get("total")))
    return True


# ────────────────────────────────────── сверка боевого места (`--check`)

#: Признак того, что боевое место умеет доставлять **многострочный** текст
#: запроса: ядро принимает `stdin_text`, а сторож передаёт его в `mcode_run`.
DELIVERY_MARKER = "stdin_text"


def live_delivery(bin_dir: Path | None = None) -> tuple[bool, str]:
    """Умеет ли боевое место доставить многострочный текст запроса.

    ⚠️ Живой случай 30.11 (три раза подряд: 10:16 → 15:01 → 15:23): `mcode.cmd`
    — npm-шим, а cmd.exe режет **позиционный** аргумент по первому переводу
    строки ⇒ текст запроса (паспорт нитки, команды сторожа) доезжает только
    первой строкой: «ПАСПОРТ НИТКИ (перенос сессии):» — 31 знак, тела нет.
    Лечение — текст в stdin (`stdin_text=`); оно живёт в репозитории (PR #302),
    но **не на машине**, пока не раскатано.

    Значит эта проверка — не праздное любопытство: она и есть признак
    «фикс слит, а машина не раскатана» — той самой дыры, из-за которой
    дефект повторился, а владелец узнавал о нём через сутки.
    """
    root = Path(bin_dir) if bin_dir else BIN
    core_path = root / "minigen_core.py"
    if not core_path.is_file():
        return False, "на боевом месте нет ядра (%s)" % core_path
    try:
        core_src = core_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return False, "ядро не читается: %s" % exc
    call = re.search(r"def\s+mcode_run\s*\((.*?)\)\s*:", core_src, re.S)
    if not call:
        return False, "в живом ядре нет функции mcode_run"
    if DELIVERY_MARKER not in call.group(1):
        return False, ("живое ядро не умеет отдавать текст запроса через stdin "
                       "(в mcode_run нет параметра %s) ⇒ cmd.exe срежет текст по "
                       "первому переводу строки" % DELIVERY_MARKER)
    watch_path = root / "minimax-sessionwatch.py"
    if not watch_path.is_file():
        return False, "на боевом месте нет сторожа сессий"
    try:
        watch_src = watch_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return False, "сторож не читается: %s" % exc
    calls = [watch_src[pos:pos + 400] for pos in
             [m.start() for m in re.finditer(r"core\.mcode_run\(", watch_src)]]
    if not calls:
        return False, "сторож не зовёт core.mcode_run"
    if not any(DELIVERY_MARKER in call for call in calls):
        return False, ("сторож не передаёт текст запроса через %s ⇒ cmd.exe срежет "
                       "его по первому переводу строки" % DELIVERY_MARKER)
    return True, "доставка многострочного текста — через stdin"


#: Признак того, что перенос нитки **переживает обрезку** текста запроса:
#: тело паспорта пишется файлом, а первая строка промта — адрес этого файла.
TRANSFER_MARKER = "write_passport_file"
TRANSFER_POINTER = "passport_pointer"


def live_transfer(bin_dir: Path | None = None) -> tuple[bool, str]:
    """Переживает ли перенос нитки обрезку текста запроса.

    ⚠️ Живой случай 30.11 (повторялось **четырежды за сутки**): перенос
    доставляет текст запроса через командную строку, а cmd.exe режет
    позиционный аргумент по первому переводу строки ⇒ новая сессия получает
    только заголовок паспорта (31 знак), тело — нет. Починка через stdin
    (`stdin_text`) живёт в репозитории, но **не на машине**.

    Устойчивая форма: тело паспорта лежит **файлом**, а первая строка промта —
    **адрес** файла (одна строка ⇒ обрезка ей не вредит). Работает и на старом
    ядре ⇒ перенос перестаёт зависеть от раскатки.
    """
    root = Path(bin_dir) if bin_dir else BIN
    thread_path = root / "minigen_thread.py"
    watch_path = root / "minimax-sessionwatch.py"
    if not thread_path.is_file():
        return False, "на боевом месте нет модуля паспорта (%s)" % thread_path
    if not watch_path.is_file():
        return False, "на боевом месте нет сторожа сессий"
    try:
        thread_src = thread_path.read_text(encoding="utf-8", errors="replace")
        watch_src = watch_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return False, "файлы не читаются: %s" % exc
    if TRANSFER_POINTER not in thread_src:
        return False, ("живой модуль паспорта не умеет собирать адрес тела "
                       "(%s) ⇒ перенос нитки теряется при обрезке текста запроса"
                       % TRANSFER_POINTER)
    if TRANSFER_MARKER not in watch_src:
        return False, ("живой сторож не пишет тело паспорта файлом (%s) ⇒ "
                       "перенос нитки теряется при обрезке текста запроса"
                       % TRANSFER_MARKER)
    return True, ("перенос переживает обрезку: тело паспорта — файлом, "
                  "первая строка — адрес")


def live_drift(ref: str = "origin/master", bin_dir: Path | None = None,
               reader=None) -> list[dict]:
    """Расхождение боевого места с эталоном — **только чтение**."""
    root = Path(bin_dir) if bin_dir else BIN
    read = reader or master_file
    out: list[dict] = []
    for name in FILES:
        try:
            want = read(name, ref)
        except SystemExit:
            want = None
        target = root / name
        if want is None:
            state = "эталона нет"
        elif not target.is_file():
            state = "нет"
        else:
            try:
                same = target.read_bytes() == want
            except OSError:
                same = False
            state = "такой же" if same else "отстаёт"
        out.append({"name": name, "state": state})
    return out


def bridge_names(ref: str = "origin/master") -> list[str]:
    """Файлы **моста программы** в эталоне (`.py` из `bridge/`)."""
    out = _git_out(["ls-tree", "--name-only", "%s:%s" % (ref, BRIDGE_REL)])
    return sorted(n for n in out.splitlines() if n.endswith(".py"))


def bridge_file(name: str, ref: str = "origin/master") -> bytes:
    """Содержимое файла моста в эталоне (байты — как в мастере)."""
    r = subprocess.run(
        ["git", "-C", str(REPO), "show", "%s:%s/%s" % (ref, BRIDGE_REL, name)],
        capture_output=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode != 0 or not r.stdout.strip():
        raise SystemExit("не прочитал из " + ref + ": " + BRIDGE_REL + "/" + name)
    return r.stdout


def bridge_drift(ref: str = "origin/master", app_root: Path | None = None,
                 names: list[str] | None = None, reader=None) -> list[dict]:
    """Расхождение **моста установленной программы** с эталоном — только чтение.

    ⚠️ Дыра (живой случай 07.12, промт КАРМАНА #1409): сверка боевого места
    смотрела только на папку демонов (`bin`) ⇒ правка, которая лежит в мосте
    программы (надзиратель демонов: правдивый отчёт о падении, пометка
    плановой остановки), на месте **не проверялась вовсе**. Сверка говорила
    «боевое место в порядке — совпадает с эталоном», а правки в машине не
    было ⇒ дыра между «PR слит» и «машина починена» — ровно та, ради которой
    сверка и сделана (живой случай 30.11). Мост виден по файлу, который несёт
    правку: `bridge/minigen_daemons.py` — надзиратель демонов.
    """
    root = Path(app_root) if app_root else (PROGRAM_ROOT / "app" / "bridge")
    read = reader or bridge_file
    out: list[dict] = []
    for name in (names if names is not None else bridge_names(ref)):
        try:
            want = read(name, ref)
        except SystemExit:
            want = None
        target = root / name
        if want is None:
            state = "эталона нет"
        elif not target.is_file():
            state = "нет"
        else:
            try:
                same = target.read_bytes() == want
            except OSError:
                same = False
            state = "такой же" if same else "отстаёт"
        out.append({"name": name, "state": state})
    return out


def check_live(ref: str = "origin/master", bin_dir: Path | None = None,
               app_root: Path | None = None) -> dict:
    """Сверка: что на боевом месте против эталона и чем это грозит.

    Ничего не пишет и ничего не перезапускает — только читает.
    """
    root = Path(bin_dir) if bin_dir else BIN
    files = live_drift(ref, root)
    delivery_ok, why = live_delivery(root)
    transfer_ok, transfer_why = live_transfer(root)
    drifted = [f["name"] for f in files if f["state"] in ("отстаёт", "нет")]
    # ⚠️ Мост программы — тоже боевое место (07.12, промт #1409): папка демонов
    # и мост установленной программы стареют по-разному, и сверка должна
    # видеть обе половины.
    bridge = bridge_drift(ref, app_root)
    bridge_drifted = [b["name"] for b in bridge if b["state"] in ("отстаёт", "нет")]
    # ⚠️ Пустой эталон — это **не** «мост в порядке», а «мост не проверен»
    # (например, shallow-клон без `origin/master` — так в CI). Прибор, который
    # не видит ни одного файла, не имеет права говорить «всё хорошо».
    bridge_unknown = not bridge
    target = target_hash(ref)

    # Версия установленной программы (пишет раскатка) — «что на месте».
    installed = ""
    version_path = PROGRAM_ROOT / "version.json"
    if version_path.is_file():
        try:
            data = json.loads(version_path.read_text(encoding="utf-8")) or {}
            installed = str(data.get("commit") or "").strip()
        except (OSError, ValueError):
            installed = ""

    # Бандл окна в дереве репозитория — из него окно собирается.
    bundle = built_commit()
    bundle_full = resolve_hash(bundle)
    target_full = resolve_hash(target)
    if bundle_full and target_full:
        if is_ancestor(target_full, bundle_full):
            bundle_state = "свежий (из него можно собрать окно)"
        else:
            bundle_state = ("старше раскатываемого кода — окно придётся "
                            "пересобрать (npm run build)")
    else:
        bundle_state = "неизвестен (нет метки сборки)"

    return {"ref": ref, "target": target, "files": files, "drifted": drifted,
            "bridge": bridge, "bridge_drifted": bridge_drifted,
            "bridge_unknown": bridge_unknown,
            "delivery_ok": delivery_ok, "delivery_why": why,
            "transfer_ok": transfer_ok, "transfer_why": transfer_why,
            "installed": installed, "bundle": bundle, "bundle_state": bundle_state,
            "stale": (bool(drifted) or bool(bridge_drifted) or bridge_unknown
                      or not delivery_ok or not transfer_ok)}


def print_live_check(report: dict) -> None:
    """Напечатать сверку боевого места по-человечески."""
    print("=== сверка боевого места (%s %s) ===" % (REPO.name, report["ref"]))
    print("   эталон: %s" % (report.get("target") or "не знаю"))
    print("--- файлы демонов ---")
    for item in report["files"]:
        if item["state"] != "такой же":
            print("   %-26s %s" % (item["name"], item["state"]))
    same = sum(1 for i in report["files"] if i["state"] == "такой же")
    print("   совпадают с эталоном: %d из %d" % (same, len(report["files"])))
    # ⚠️ Мост установленной программы — вторая половина боевого места (07.12,
    # промт #1409). Без этой строки сверка говорила «в порядке», а правка в
    # мосте (правдивый отчёт о падении демона) на машине не была.
    print("--- мост программы (установленная копия) ---")
    if not report.get("bridge"):
        print("   ⚠️ эталон моста недоступен (нет %s в этом дереве?) — мост НЕ проверен"
              % report.get("ref"))
    else:
        for item in report.get("bridge") or []:
            if item["state"] != "такой же":
                print("   %-26s %s" % (item["name"], item["state"]))
        btotal = len(report.get("bridge") or [])
        bsame = sum(1 for i in (report.get("bridge") or [])
                    if i["state"] == "такой же")
        print("   совпадают с эталоном: %d из %d" % (bsame, btotal))
    print("--- доставка текста запроса ---")
    if report["delivery_ok"]:
        print("   ок — %s" % report["delivery_why"])
    else:
        print("   ⚠️ %s" % report["delivery_why"])
    print("--- перенос нитки (паспорт) ---")
    if report.get("transfer_ok"):
        print("   ок — %s" % report["transfer_why"])
    else:
        print("   ⚠️ %s" % report.get("transfer_why"))
    print("--- программа ---")
    print("   установлена: %s" % (report.get("installed") or "версия неизвестна"))
    print("   бандл окна в дереве: %s — %s" % (report.get("bundle") or "без метки",
                                               report.get("bundle_state")))
    if report["stale"]:
        print("--- вывод ---")
        print("   ⚠️ боевое место отстаёт от эталона: правка живёт в репозитории,")
        print("      а машина её не получила ⇒ дефект повторится (живой случай 30.11).")
        if report.get("bridge_drifted"):
            print("      Мост программы отстал (%d файл(ов), напр. %s) ⇒ окно"
                  % (len(report["bridge_drifted"]),
                     report["bridge_drifted"][0]))
            print("      надо пересобрать (npm run build) и поставить раскаткой.")
        print("      Раскатка — по слову владельца (постулат 3):")
        print("      python %s" % (Path(__file__).resolve()))
    else:
        print("   боевое место в порядке — совпадает с эталоном.")


def check_main(ref: str) -> int:
    """Режим `--check`: сверка боевого места с эталоном — **ничего не пишем**."""
    report = check_live(ref)
    print_live_check(report)
    return 0 if not report["stale"] else 1


def main() -> int:
    # Источник кода: **свой** для этой машины (программа — `origin/master`,
    # копия — `origin/base`). ⚠️ Живой случай 28.11: раскатка читала эталон
    # из `origin/master`, а в репозитории копии ветки `master` нет (прямой
    # пуш в master запрещён хуком ⇒ код копии лежит в `base`) ⇒ раскатка
    # останавливалась: «не знаю, какой коммит раскатываю». Правило одно
    # (`core.own_ref`) — его же зовёт кнопка «Обновить программу».
    #
    # `--ref` — раскатать из другой ветки (нужно, когда правка срочная, а
    # слияние PR ещё не прошло): код всё равно едет из репозитория, и PR
    # остаётся открытым.
    ref = own_ref(REPO)
    if "--ref" in sys.argv:
        index = sys.argv.index("--ref")
        if index + 1 < len(sys.argv):
            ref = sys.argv[index + 1]
    # ⚠️ `--check` — **сверка без записи**: что на боевом месте против
    # эталона. Живой случай 30.11 (трижды подряд): правка доставки паспорта
    # слита в master, а машина не раскатана ⇒ cmd.exe режет текст запроса, и
    # новая сессия получает только заголовок. Дыра была между «PR слит» и
    # «машина починена»; эта команда её показывает — читает и ничего не пишет.
    if "--check" in sys.argv:
        return check_main(ref)
    print("=== раскатка «МиниГена» из репозитория (%s %s) на боевое место ==="
          % (REPO.name, ref))

    # ⚠️ **Своя ветка может отставать от программы** — и тогда демоны встанут
    # старше окна. Живой случай 28.11: `base` копии отставал от программы на
    # 153 коммита (последний коммит — 24.11). Молча откатить демоны на неделю
    # старше нельзя — говорим прямо.
    lag = _git_out(["rev-list", "--count", "%s..HEAD" % ref])
    if lag.isdigit() and int(lag) > 0:
        print("   ⚠️ %s отстаёт от кода в этом дереве на %s коммитов:"
              % (ref, lag))
        print("      демоны встанут на состояние этой ветки, а окно будет новее.")
        print("      Чтобы демоны были свежими — принесите нужный код в свою")
        print("      ветку (пуш в свой репозиторий — по слову владельца).")

    # ⚠️ 27.11 (живой случай): раскатка ставит бандл окна из `out/` рабочего
    # дерева, а демонов — из `ref` (master). Стоило в master залить правки и **не
    # пересобрать** окно — раскатка проходила «успешно», а окно оставалось на
    # старой сборке (метка `0d6094f` при master `f8d07b3`). Владелец видел
    # «свежую» программу, а в окне не было новой кнопки. Перезапуск окна **не
    # помогал**: перезапускался тот же старый бандл. Теперь правило **в самой
    # раскатке**: бандл окна должен быть собран из кода, в котором есть
    # раскатываемый коммит; не содержит — пересобрать, а пересобрать не из чего —
    # остановиться, **не раскатывая** (молчаливый старый бандл — ровно тот
    # дефект, который чиним).
    if "--no-program" not in sys.argv:
        print("--- окно: проверка свежести сборки ---")
        ready, why = ensure_fresh_bundle(ref)
        if not ready:
            print("   ⚠️ %s" % why)
            print("   ⚠️ раскатка ОСТАНОВЛЕНА: окно осталось бы на старой сборке,")
            print("      а «версия на месте» говорила бы про новый master. Машину")
            print("      не трогаем. Сначала пересобери окно (npm run build в")
            print("      tools/minigen-gui) — или катай только демонов (--no-program).")
            return 1
        print("   сборка окна свежая (окно собрано из кода с раскатываемым коммитом)")

    print("--- файлы ---")
    for name in FILES:
        data = master_file(name, ref)
        target = BIN / name
        target.parent.mkdir(parents=True, exist_ok=True)   # подкаталоги (carousel/)
        target.write_bytes(data)
        print("   записан %-26s %d байт" % (name, len(data)))

    print("--- остановка демонов (поднимет программа «МиниГен», дублей не будет) ---")
    # ⚠️ Порядок важен: демонов останавливаем **до** менеджеров, пока
    # надзиратель ещё отвечает — он видит их своими правами (живой случай
    # 24.11: демоны с повышенными правами не видны ни WMI, ни окну).
    stopped_daemons = stop_daemons()
    if not stopped_daemons:
        print("   демонов не было (или их не видно)")
    time.sleep(6)

    print("--- остановка полос смены (иначе они продолжат работу на старом коде) ---")
    # ⚠️ Живой случай 05.12: полоса — долгоживущий процесс, и раскатка его не
    # трогала ⇒ правка оставалась на диске, а работа шла на старом коде.
    stopped_lanes = stop_lane_workers()
    if not stopped_lanes:
        print("   полос не было (или их не видно)")

    print("--- фоновые менеджеры программы (старые и установленный) ---")
    # Раскатка ставит новую программу — старый её экземпляр (и копии из дерева
    # репозитория) должны уйти, иначе порт :8097 достанется старому коду.
    stopped = stop_managers()
    if not stopped:
        print("   менеджеров не было")

    print("--- проверка ---")
    ok = True
    for name in ("minigen_core.py", "minigen_thread.py", "minimax-netwatch.py",
                 "minimax-sessionwatch.py", "minimax-autheal.py", "minimax-points.py",
                 "carousel/matrica-night-carousel.py", "carousel/minigen-night-carousel.py",
                 "carousel/fleet_carousel.py",
                 "carousel/project_carousel.py",
                 "carousel/fleet_slots.py",
                 "carousel/fleet_registry.py",
                 "carousel/fleet_karman.py",
                 "carousel/fleet_launch.py",
                 "carousel/sarafan-night-carousel.py",
                 "carousel/night_watchdog.py",
                 "carousel/lane_lock.py"):
        r = subprocess.run([sys.executable, "-m", "py_compile", str(BIN / name)],
                           capture_output=True, text=True)
        good = r.returncode == 0
        ok = ok and good
        print("   компиляция %-26s %s" % (name, "ок" if good else "ОШИБКА " + r.stderr[-200:]))

    print("--- установка программы (Ф6: раскатка ставит новую программу) ---")
    if "--no-program" not in sys.argv:
        try:
            ok = install_program() and ok
        except OSError as exc:
            # ⚠️ Чаще всего: открыто окно «МиниГена» — файлы Electron заняты
            # (WinError 32). Демоны к этому моменту УЖЕ обновлены, поэтому
            # ронять всю раскатку нельзя: говорим и идём дальше.
            print("   ⚠️ программа не обновлена: %s" % (exc,))
            print("      (обычно это открытое окно «МиниГен» — файлы заняты; "
                  "закройте окно и повторите раскатку)")
            ok = False
        print("--- фоновый режим из установленного места ---")
        if start_installed_manager():
            # Демоны поднимаются с паузой (20 с) по очереди — сторож может
            # поднять себя сам, вторая копия не нужна. Демонов теперь **четыре**
            # (промт #1190: смотритель ночных полос).
            #
            # ⚠️ Живой случай 05.12: ждали **фиксированные** 140 с и сразу
            # смотрели — на загруженной машине (только что поднялся API, сеть)
            # последний демон успевал позже ⇒ раскатка честно писала «2 из 3» и
            # «ЕСТЬ ОШИБКИ», хотя демоны поднимались через минуту ⇒ владелец
            # видел «застрявшее» обновление при живой программе.
            # Теперь ждём **готовности**: все демоны на месте — идём дальше;
            # не поднялись за потолок — говорим честно.
            deadline = time.time() + DAEMON_WAIT_MAX
            alive: list[str] = []
            classic: list[str] = []
            watch: list[str] = []
            while time.time() < deadline:
                alive = daemons_alive()
                classic = [a for a in alive
                           if a.rsplit("/", 1)[-1] in CLASSIC_DAEMONS]
                watch = [a for a in alive if a.endswith(NIGHT_WATCHDOG)]
                if len(classic) == 3 and watch:
                    break
                time.sleep(10)
            print("   живых демонов: %d из 3%s" % (
                len(classic), (" (" + ", ".join(classic) + ")") if classic else ""))
            if len(classic) != 3:
                ok = False
                print("   ⚠️ не все демоны поднялись — смотри журнал")
            # ⚠️ Смотритель ночных полос — тоже демон программы: без него полосы
            # смены снова остаются без надзирателя (промт #1190). Молчать об
            # этом нельзя — это ровно тот дефект, который чинит промт.
            if watch:
                print("   смотритель ночных полос: жив (%s)" % ", ".join(watch))
            else:
                ok = False
                print("   ⚠️ смотритель ночных полос не поднялся — полосы смены "
                      "останутся без надзирателя (смотри журнал демонов)")
        else:
            ok = False
    else:
        print("   пропущено (--no-program)")
    r = subprocess.run([sys.executable, str(BIN / "minimax-netwatch.py"), "--status"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=180)
    for line in (r.stdout or "").splitlines()[:8]:
        print("   " + line)
    r = subprocess.run([sys.executable, str(BIN / "minimax-sessionwatch.py"), "--list"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=300)
    interesting = [ln for ln in (r.stdout or "").splitlines()
                   if ln.strip() and ("готова" not in ln and "проба" not in ln)]
    print("   незакрытые дела:")
    for line in interesting:
        print("     " + line)
    live = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
         "Where-Object { $_.CommandLine -like '*minimax-*' }).Count"],
        capture_output=True, text=True, timeout=60)
    print("   живых процессов МиниГена: %s" % (live.stdout or "?").strip())

    # ── проверка журнала: демон может молча падать на каждом проходе ──
    # (процесс жив ⇒ супервизор его не перезапускает ⇒ «всё живо» снаружи,
    #  а внутри журнал полон «сбой прохода»). 22.11 это стоило 9,5 часов.
    journal = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web" / "journal.log"
    fails = []
    try:
        if journal.is_file():
            tail = journal.read_text(encoding="utf-8", errors="replace").splitlines()[-400:]
            fails = [ln for ln in tail if "сбой прохода" in ln]
    except OSError:
        pass
    if fails:
        ok = False
        print("   ⚠️ ЖУРНАЛ: сбой прохода (сторож падает) — %d строк, последние:" % len(fails))
        for line in fails[-3:]:
            print("     " + line.strip())
        print("   ⚠️ раскатка без этого НЕ ЗАВЕРШЕНА: демон молча падает")
    else:
        print("   журнал: «сбой прохода» нет — сторож проходит")

    print("=== готово ===" if ok else "=== ЕСТЬ ОШИБКИ ===")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
