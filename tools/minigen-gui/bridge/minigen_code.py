"""Самообновление программы: нейросеть правит модули «МиниГена» сама.

Задача (заказ владельца, 23.11): «нейросеть, встроенная в МиниГена, должна
понимать работу программы, анализировать и могла сама переписывать свои
модули. Находила баги, нестыковки, расширяла функционал. Если это нужно,
переписывала свои модули и обновляла программу минигена сама же».

Как это устроено и почему так:

- **правка идёт в отдельном git-worktree**, а не в дерево, где работает
  сессия. Правило репозитория: один писатель на область — «МиниГен»
  (область `p-minigen`) уже занят этой сессией, второй писатель в том же
  дереве ломал бы чужую работу. Отдельный worktree — это отдельное рабочее
  дерево того же репозитория;
- **только ветка, только PR.** Прямой пуш в `master` запрещён (канон
  репозитория). Нейросеть не «обновляет программу на машине» — она
  предлагает правку веткой и PR, а решение принимает человек;
- **секреты не читаются.** Файлы с ключами и авторизацией закрыты списком
  (см. `is_secret_path`): правка программы не требует читать ключи;
- **правка точная.** Замена применяется, только если искомый фрагмент
  встретился ровно один раз: «приблизительная» правка по смыслу — это
  порча кода, а не его починка;
- **проверка обязательна.** `code.tests` гоняет проверки репозитория в том
  же worktree — правка без зелёных проверок не идёт в PR.

Всё, что здесь есть, — обёртки над `git`, `gh` и файловой системой внутри
одного репозитория. Никаких правок вне него.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

#: Замок подмены репозитория (см. `workspace`).
#:
#: ⚠️ Реентрантный: команда агента может вызвать другую команду `code.*`.
_WORKSPACE_LOCK = threading.RLock()


# ─────────────────────────────────────────────────────── отказ инструмента

class Refusal(PermissionError):
    """Отказ инструмента по существу — **не** поломка программы.

    ⚠️ Живой случай 04.12 (промт КАРМАНА #1124, раздел `biblio` — та же
    авария, что #1187): «путь вне рабочего дерева» — это **отказ**, а не сбой.
    Но отказ приходил исключением, исключение доходило до общего обработчика
    моста, мост считал его **падением программы** (`__crash__`), и в КАРМАН
    уходила задача «ошибка программы «МиниГен»: починить код» — про отказ,
    который правкой кода не чинится.

    Правило: «программа не должна падать на том, чего нет» (#1187) — и отказ
    не должен выглядеть как поломка. Наследует `PermissionError` (смысл тот
    же — «доступ запрещён»), но мост отличает его и **не** считает сбоем.
    """


# ─────────────────────────────────────────────────────────── репозиторий

def repo_root() -> Path:
    """Корень репозитория с исходниками программы (для правок и PR).

    Порядок поиска:

    1. **режим копии «только локально»** — правки идут в локальный
       git-репозиторий на машине (заказ владельца 25.11, промт #131): сети
       нет, PR не открывается, но история, откат и diff — работают;
    2. `MINIGEN_CODE_REPO` — явное указание;
    3. **клон копии** (`<Programs>\\МиниГен\\clone`) — если он есть, то это
       рабочее дерево копии: заказ владельца (24.11) — каждая копия правит
       программу в **своём** клоне, а не в чужом дереве;
    4. настройка `codeRepo` (её пишет установщик): программа может стоять
       в своём месте (`%LOCALAPPDATA%\\Programs\\МиниГен`), а исходники —
       в репозитории; правки и PR делаются по исходникам;
    5. вверх по дереву до каталога с `.git` — когда программа запущена из
       самого репозитория (разработка);
    6. иначе — каталог программы (правки работать не смогут, и команда
       это скажет).
    """
    try:
        import minigen_copy
        if minigen_copy.is_local():
            local = minigen_copy.local_repo()
            if (local / ".git").is_dir():
                return local.resolve()
    except Exception:  # noqa: BLE001
        pass
    env = os.environ.get("MINIGEN_CODE_REPO")
    if env:
        return Path(env).resolve()
    try:
        import minigen_clone
        clone = minigen_clone.CLONE_DIR
        if (clone / ".git").is_dir():
            return clone.resolve()
    except Exception:  # noqa: BLE001
        pass
    try:
        import json
        settings = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) \
            / "minigen-gui" / "settings.json"
        data = json.loads(settings.read_text(encoding="utf-8"))
        configured = str(data.get("codeRepo") or "").strip()
        if configured:
            return Path(configured).resolve()
    except (OSError, ValueError, AttributeError):
        pass
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".git").exists():
            return parent
    return here.parents[2]


REPO = repo_root()


def _own_base() -> str:
    """От какой ветки растёт правка — **своей** машины.

    ⚠️ Заказ владельца 29.11: правка копии должна расти из **её** кода, а не
    из мастера программы — иначе копия сама тянет чужие изменения (копия не
    «копия родителя на автомате», новая версия приходит геном).

    Правило **одно** на программу: `core.own_source` (его же зовёт раскатка и
    кнопка «Обновить программу»). Старое ядро — работает как раньше.

    ⚠️ Ref берётся только **существующий**: в чужом репозитории (тесты,
    временное дерево) `origin/master` может отсутствовать, и `git worktree add`
    с таким основанием падает («invalid reference»). Тогда — `master`, а если и
    его нет — `HEAD` (текущий коммит).
    """
    candidates: list[str] = []
    try:
        import minigen_state as state
        core = state.load_daemons()["core"]
        fn = getattr(core, "own_source", None)
        if fn is not None:
            ref = str((fn(REPO) or {}).get("ref") or "")
            if ref:
                candidates.append(ref)
    except Exception:  # noqa: BLE001 — правило из ядра, а не из моста
        pass
    candidates.extend(["master", "HEAD"])
    for ref in candidates:
        if git(["rev-parse", "--verify", "--quiet", ref], REPO).get("ok"):
            return ref
    return "HEAD"


def refresh_repo() -> Path:
    """Пересчитать корень репозитория (после смены режима копии).

    ⚠️ Живой случай 25.11: режим копии меняется на ходу («только локально» —
    правки идут в локальный репозиторий), а `REPO` был посчитан один раз при
    импорте модуля ⇒ программа продолжала править старый каталог, и режим
    не значил ничего. Теперь после смены режима корень пересчитывается.
    """
    global REPO, WORKTREES
    REPO = repo_root()
    WORKTREES = _worktrees_dir()
    return REPO


def _worktrees_dir() -> Path:
    """Каталог worktree'ов.

    Если репозиторий — клон копии, worktree'и лежат **вне** клона: иначе
    клон виделся бы «грязным» (untracked-каталог) и правки в нём путались бы
    с чужими. Для локального репозитория — то же самое.
    """
    try:
        import minigen_clone
        if REPO == minigen_clone.CLONE_DIR.resolve():
            return (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
                    / "minigen-gui" / "worktrees")
    except Exception:  # noqa: BLE001
        pass
    try:
        import minigen_copy
        if REPO == minigen_copy.local_repo().resolve():
            return (Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
                    / "minigen-gui" / "worktrees")
    except Exception:  # noqa: BLE001
        pass
    return REPO / ".claude" / "worktrees"


WORKTREES = _worktrees_dir()
STATE_FILE = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui" / "fix-worktree.json"

#: Репозиторий программы (по умолчанию) — для сравнения при подмене.
DEFAULT_REPO = REPO
#: Файл состояния правки программы (как раньше).
DEFAULT_STATE_FILE = STATE_FILE
#: Папка файлов состояния по репозиториям (у каждого агента — свой).
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui" / "worktrees"


def _state_file_for(repo: Path) -> Path:
    """Файл состояния правки — **свой на репозиторий**.

    ⚠️ Два агента, работающие рядом, не должны делить одну правку: у каждого
    свой файл состояния (и своя папка worktree'ов).
    """
    try:
        same = Path(repo).resolve() == DEFAULT_REPO.resolve()
    except OSError:
        same = False
    if same:
        return DEFAULT_STATE_FILE
    digest = hashlib.sha256(str(Path(repo)).encode("utf-8")).hexdigest()[:12]
    return STATE_DIR / ("%s.json" % digest)


@contextlib.contextmanager
def workspace(repo: Path):
    """Работать в другом репозитории — агент в своём (заказ владельца 28.11).

    ⚠️ `REPO`, `WORKTREES` и `STATE_FILE` — модульные: отдельная правда тут же
    разошлась бы с «правкой программы» (как «Режим» с «Автоматом»).

    ⚠️ **Живой случай 04.12: правило «команды идут по очереди» перестало быть
    правдой.** Команды **главного цикла** моста идут по очереди, а ходы
    агентов — **в своих потоках** (промт КАРМАНА #471: ход агента — это
    десятки секунд, и нитки круга идут параллельно), а подмена `REPO` —
    модульная. Два агента в двух репозиториях наезжали друг на друга: агент
    проекта «ideas» искал не в своём `D:\\valstan\\REPO\\ideas`, а в
    снапшотах `.tmp/` репозитория МиниГена — и говорил об этом прямо в чате
    («живая папка мне не видна»). Значит, подмена обязана быть **под
    замком**: пока идёт команда агента, репозиторий не переключит никто.

    ⚠️ Замок — **реентрантный**: команда агента может вызвать другую команду
    `code.*` (вложенный `workspace`) — иначе она ждала бы сама себя.
    """
    global REPO, WORKTREES, STATE_FILE
    with _WORKSPACE_LOCK:
        old = (REPO, WORKTREES, STATE_FILE)
        REPO = Path(repo)
        WORKTREES = _worktrees_dir()
        STATE_FILE = _state_file_for(REPO)
        try:
            yield REPO
        finally:
            REPO, WORKTREES, STATE_FILE = old

MAX_READ = 60_000
MAX_FILES_LISTED = 400

# Каталоги, которые не читаем и не ищем (тяжёлые, чужие, временные).
SKIP_DIRS = {".git", "node_modules", "out", "release", "__pycache__", ".venv",
             "dist", ".pytest_cache", "worktrees"}

# ─────────────────────────────────────────────────────────────── секреты

# Закрытые файлы: ключи, авторизация, личные данные. Нейросети они не нужны,
# а в журнале и в чате секреты утекают.
SECRET_NAMES = {
    "config.yaml", "config.yml", ".env", ".env.local", "auth.json",
    "credentials.json", "secrets.json", "id_rsa", "id_ed25519",
    "accounts.json", "store.json",
}
SECRET_PATTERNS = (
    re.compile(r"(^|[\\/])\.env(\..+)?$", re.I),
    re.compile(r"(secret|token|password|passwd|apikey|api_key|private_key)", re.I),
    re.compile(r"\.(pem|key|p12|pfx)$", re.I),
)


def is_secret_path(path: Path) -> bool:
    """Файл с секретами или личными данными?"""
    name = path.name.lower()
    if name in SECRET_NAMES:
        return True
    for part in path.parts:
        if part.lower() in SECRET_NAMES:
            return True
    return any(pattern.search(str(path)) for pattern in SECRET_PATTERNS)


def resolve_in_repo(raw: str, base: Path | None = None) -> Path:
    """Путь внутри репозитория (или его worktree). Вне — отказ.

    ⚠️ Отказ — это `Refusal`, а не падение: мост отличает его от сбоя
    программы (живой случай 04.12, промт КАРМАНА #1124). Раньше здесь был
    обычный `PermissionError`, и мост считал его поломкой программы — в
    КАРМАН уходила задача «ошибка программы «МиниГен»: починить код» про
    обычный отказ по пути.

    ⚠️ Живой случай 05–06.12 (промт КАРМАНА #1403): отказ «путь вне рабочего
    дерева» приходил **без подсказки** — «code.list:
    PermissionError: путь вне рабочего дерева: ..\\brain_matrica\\mailboxes\\
    trener\\from-brain». Отказать — правильно, но сказать **что делать
    дальше** — тоже правило программы (причина и подсказка — два отдельных
    предложения, как в промте #100): агент должен знать, где ему можно, а
    не упираться в отказ по кругу.
    """
    base = base or REPO
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = base / candidate
    resolved = candidate.resolve()
    root = base.resolve()
    try:
        resolved.relative_to(root)
    except ValueError:
        raise Refusal("путь вне рабочего дерева: %s. Рабочее дерево: %s. "
                      "Другой репозиторий — repos.list (список) и "
                      "repos.read (чтение)."
                      % (raw, root))
    return resolved


# ──────────────────────────────────────────────────────────────── git

def git(args: list[str], cwd: Path, timeout: int = 120) -> dict[str, Any]:
    """Запустить git и вернуть результат (без исключений — с текстом ошибки)."""
    try:
        proc = subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": -1, "out": "", "err": "git не ответил за %d с" % timeout}
    except OSError as exc:
        return {"ok": False, "code": -1, "out": "", "err": str(exc)}
    return {"ok": proc.returncode == 0, "code": proc.returncode,
            "out": (proc.stdout or "").strip(), "err": (proc.stderr or "").strip()}


def current_branch(cwd: Path) -> str:
    res = git(["rev-parse", "--abbrev-ref", "HEAD"], cwd)
    return res["out"] if res["ok"] else ""


# Кириллица → латиница: название правки нейросеть пишет по-русски, а имя
# ветки и папки worktree должно быть латинским (путь, PR, git на Windows).
CYRILLIC = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "i", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def translit(text: str) -> str:
    """Кириллица → латиница (буква в букву)."""
    return "".join(CYRILLIC.get(char, char) for char in (text or "").lower())


def slugify(text: str) -> str:
    """Короткое латинское имя из названия правки.

    ⚠️ Живой случай 24.11: название правки нейросеть пишет по-русски, а
    `[^a-zA-Z0-9]` выбрасывал кириллицу целиком ⇒ slug пустовал ⇒ **все** ветки
    назывались `agent/minigen-fix-fix`, а worktree'ы — `fix`. Вторая правка
    упиралась в «worktree уже есть» — встроенная нейросеть не могла работать
    с программой, для которой и написана. Теперь кириллица транслитерируется,
    а если после этого ничего не осталось — берём короткий хеш названия:
    имя всегда есть и всегда разное.
    """
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", translit(text)).strip("-")
    if slug:
        return slug[:40]
    digest = hashlib.sha1((text or "").strip().encode("utf-8")).hexdigest()[:8]
    return "fix-%s" % digest


# ─────────────────────────────────────────────────────────── состояние

def read_state() -> dict[str, Any]:
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(data: dict[str, Any]) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(STATE_FILE))
    except OSError:
        pass


def current_worktree() -> Path | None:
    """Worktree текущей правки (если он есть и жив)."""
    state = read_state()
    path = state.get("worktree")
    if not path:
        return None
    candidate = Path(path)
    if not (candidate / ".git").exists():
        return None
    return candidate


def worktree_info() -> dict[str, Any]:
    state = read_state()
    path = current_worktree()
    return {
        "worktree": str(path) if path else "",
        "branch": state.get("branch", ""),
        "title": state.get("title", ""),
        "alive": bool(path),
    }


# ────────────────────────────────────────────────────── чтение и поиск

def list_files(rel: str = "", limit: int = MAX_FILES_LISTED) -> list[str]:
    """Файлы репозитория (без тяжёлых и служебных каталогов)."""
    base = resolve_in_repo(rel) if rel else REPO
    out: list[str] = []
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for name in sorted(files):
            if name.startswith("."):
                continue
            path = Path(root) / name
            try:
                rel_path = path.relative_to(REPO)
            except ValueError:
                continue
            out.append(str(rel_path).replace("\\", "/"))
            if len(out) >= limit:
                return sorted(out)
    return sorted(out)


def read_file(rel: str, start: int = 0, end: int = 0) -> dict[str, Any]:
    """Прочитать файл репозитория. Секреты — отказ.

    `start`/`end` — строки (1-based, включительно) для чтения куска.
    """
    path = resolve_in_repo(rel)
    if not path.is_file():
        return {"error": "нет такого файла: %s" % rel}
    if is_secret_path(path):
        return {"error": "файл закрыт (ключи/авторизация): %s" % rel}
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return {"error": "не читается: %s" % exc}
    lines = raw.splitlines()
    total = len(lines)
    if start or end:
        first = max(int(start or 1) - 1, 0)
        last = int(end or total)
        chunk = "\n".join(lines[first:last])
        return {"path": rel, "lines": total, "from": first + 1, "to": last,
                "truncated": False, "content": chunk}
    truncated = len(raw) > MAX_READ
    try:
        rel_path = str(path.relative_to(REPO)).replace("\\", "/")
    except ValueError:
        rel_path = str(path)
    return {"path": rel_path, "lines": total,
            "truncated": truncated, "content": raw[:MAX_READ]}


def search(query: str, rel: str = "", limit: int = 120) -> list[dict[str, Any]]:
    """Поиск по репозиторию (строки с совпадением)."""
    query = (query or "").strip()
    if len(query) < 2:
        return []
    needle = query.lower()
    base = resolve_in_repo(rel) if rel else REPO
    hits: list[dict[str, Any]] = []
    for name in list_files(str(base.relative_to(REPO)) if base != REPO else ""):
        path = REPO / name
        if is_secret_path(path):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if needle in line.lower():
                hits.append({"path": name, "line": number, "text": line.strip()[:220]})
                if len(hits) >= limit:
                    return hits
    return hits


# ──────────────────────────────────────────────────── работа с правкой

#: Где в репозитории **программы** лежат её проверки.
#:
#: ⚠️ Проверки — часть программы, поэтому в **чужом** репозитории их нет
#: вовсе: заказ владельца 28.11 — «каждый агент работает со своим проектом»,
#: и команда `code.*` для такого агента идёт в его репозиторий
#: (`workspace()`). Отсюда и был сбой 03.12 (промт КАРМАНА #1187):
#: `code.tests` адресовал папку `tools/minigen-gui`, которой в чужом
#: репозитории нет, и Windows отвечала `NotADirectoryError: [WinError 267]`.
CHECKS_GUI = Path("tools") / "minigen-gui"
CHECKS_BRIDGE = Path("tools") / "minigen-gui" / "bridge" / "tests"
CHECKS_PANEL = Path("tools") / "minimax-project-areas" / "archive" / "check_panel.py"
CHECKS_RACE = Path("tools") / "minimax-project-areas" / "test_config_write_race.py"


def _program_repo(worktree: Path) -> bool:
    """Репозиторий под проверкой — репозиторий **программы** «МиниГен»?

    Ответ важен для честности вердикта: в репозитории программы отсутствие
    проверки — **дефект** (шаг красный), а в чужом репозитории проверок
    программы нет вовсе — это «здесь проверять нечего», а не «сломано».
    """
    return ((worktree / CHECKS_GUI / "bridge" / "minigen_code.py").is_file()
            or (worktree / CHECKS_PANEL).is_file()
            or (worktree / CHECKS_RACE).is_file())


def _absent(name: str, what: str, path: Path, program: bool) -> dict[str, Any]:
    """Шаг, которому нечем исполняться: нужной папки или файла нет.

    ⚠️ Ловушка Windows (живой случай 03.12, промт КАРМАНА #1187):
    `subprocess.run(cwd=<папки нет>)` роняет **программу** исключением
    `NotADirectoryError: [WinError 267]`, а мост считает исключение падением
    программы ⇒ задача «ошибка программы «МиниГен»: починить код». Поэтому
    папка **проверяется до обращения**, а отсутствие — честный шаг с причиной.
    """
    if program:
        return {"name": name, "ok": False,
                "out": "нет %s: %s" % (what, path)}
    return {"name": name, "ok": True, "skipped": True,
            "out": "пропущено: %s в этом репозитории нет (%s)" % (what, path)}


def _run_check(args: list[str], cwd: Path, timeout: int,
               stderr_first: bool = False) -> tuple[bool, str]:
    """Запустить проверку. Никогда не роняет ход.

    Отсутствующая папка, ненайденный python и молчание процесса — это
    **результат шага с причиной**, а не исключение моста.
    """
    if not cwd.is_dir():
        return False, "нет папки для запуска проверки: %s" % cwd
    try:
        proc = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return False, "проверка не ответила за %d с" % timeout
    except OSError as exc:
        return False, "проверка не запустилась: %s" % exc
    out = (proc.stderr or proc.stdout) if stderr_first else (proc.stdout or proc.stderr)
    return proc.returncode == 0, (out or "")[-1200:]


def create_worktree(title: str) -> dict[str, Any]:
    """Создать worktree и ветку под правку.

    Отдельное рабочее дерево — чтобы второй писатель (нейросеть) не лез в
    дерево сессии. Имя ветки: `agent/minigen-fix-<slug>`.
    """
    title = (title or "").strip()
    if not title:
        return {"error": "нужно название правки"}
    WORKTREES.mkdir(parents=True, exist_ok=True)
    base_slug = slugify(title)
    slug = base_slug
    target = WORKTREES / slug
    branch = "agent/minigen-fix-%s" % slug
    # ⚠️ Живой случай 24.11: название правки может повториться (тот же дефект
    # или та же задумка) — раньше вторая попытка падала «worktree уже есть» и
    # правка вставала. Теперь к имени добавляется номер: правка не должна
    # вставать из-за занятой папки.
    attempt = 1
    while target.exists() and attempt < 50:
        attempt += 1
        slug = "%s-%d" % (base_slug, attempt)
        target = WORKTREES / slug
        branch = "agent/minigen-fix-%s" % slug
    res = git(["worktree", "add", "-b", branch, str(target), _own_base()],
              REPO, timeout=180)
    if not res["ok"]:
        # ветка могла остаться от прошлой попытки — пробуем без -b
        res2 = git(["worktree", "add", str(target), branch], REPO, timeout=180)
        if not res2["ok"]:
            return {"error": "worktree не создан: %s %s" % (res["err"], res2["err"])}
    write_state({"worktree": str(target), "branch": branch, "title": title,
                 "created_at": int(time.time() * 1000)})
    return {"ok": True, "worktree": str(target), "branch": branch, "title": title}


def apply_patch(rel: str, find: str, replace: str) -> dict[str, Any]:
    """Точная замена фрагмента в файле (ровно одно вхождение)."""
    worktree = current_worktree()
    if worktree is None:
        return {"error": "нет worktree под правку — сначала code.branch"}
    if not find:
        return {"error": "пустой фрагмент для замены"}
    path = resolve_in_repo(rel, base=worktree)
    if not path.is_file():
        return {"error": "нет такого файла: %s" % rel}
    if is_secret_path(path):
        return {"error": "файл закрыт (ключи/авторизация): %s" % rel}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return {"error": "не читается: %s" % exc}
    count = text.count(find)
    if count == 0:
        return {"error": "фрагмент не найден в файле"}
    if count > 1:
        return {"error": "фрагмент встречается %d раз — замена неоднозначна" % count}
    new_text = text.replace(find, replace, 1)
    try:
        path.write_text(new_text, encoding="utf-8")
    except OSError as exc:
        return {"error": "не записать: %s" % exc}
    diff = git(["diff", "--stat", "--", str(path.relative_to(worktree))], worktree)
    return {"ok": True, "path": rel, "diff": diff["out"] or diff["err"]}


def run_tests(target: str = "all", worktree: Path | None = None) -> dict[str, Any]:
    """Прогнать проверки репозитория в worktree правки.

    ⚠️ Живой случай 03.12 (промт КАРМАНА #1187): `code.tests` в репозитории
    агента (заказ владельца 28.11 — «каждый работает со своим проектом») лез
    в папку `tools/minigen-gui`, которой в чужом репозитории нет, ⇒ Windows
    отвечала `NotADirectoryError: [WinError 267]`, мост считал это падением
    программы, и задача уходила в КАРМАН («ошибка программы «МиниГен»:
    починить код»). Теперь папка **проверяется до обращения**: отсутствие —
    честный шаг с причиной, а не исключение.

    Вердикт тоже честный: пропущенный шаг не делает прогон «зелёным», и
    когда не выполнено ничего, общий ответ — «зелёного сигнала нет», а не
    «всё прошло».
    """
    worktree = worktree or current_worktree()
    if worktree is None:
        worktree = REPO
    if not worktree.is_dir():
        # ⚠️ Папки правки нет — гонять проверки негде. Проверяем **до**
        # обращения: иначе Windows отвечает «Неверно задано имя папки»
        # (WinError 267), а мост считает это падением программы.
        return {"ok": False,
                "steps": [{"name": "проверки", "ok": False,
                           "out": "нет папки правки: %s" % worktree}],
                "why": "папки правки нет — проверки гонять негде"}
    target = (target or "all").lower()
    steps: list[dict[str, Any]] = []
    program = _program_repo(worktree)
    gui = worktree / CHECKS_GUI

    if target in ("all", "python", "bridge"):
        tests_dir = worktree / CHECKS_BRIDGE
        if not tests_dir.is_dir():
            steps.append(_absent("тесты моста", "папки тестов моста",
                                 tests_dir, program))
        else:
            ok, out = _run_check(
                [os.environ.get("PYTHON", "python"), "-m", "unittest",
                 "discover", "-s", "bridge/tests", "-t", "."],
                gui, timeout=600, stderr_first=True)
            steps.append({"name": "тесты моста", "ok": ok, "out": out})

    if target in ("all", "panel"):
        # ⚠️ 24.11: путь был `minimax-project-areas/check_panel.py`, но приёмка
        # лежит в `archive/` (старая панель архивирована). Файла не было ⇒ шаг
        # всегда красный ⇒ нейросеть не могла открыть PR (у нас правило:
        # красные проверки — не PR). Живой случай: правка в копии прошла
        # проверки моста и окна, а «приёмка панели» ругалась на путь.
        panel = worktree / CHECKS_PANEL
        if not panel.is_file():
            steps.append(_absent("приёмка панели", "файла приёмки",
                                 panel, program))
        else:
            ok, out = _run_check(
                [os.environ.get("PYTHON", "python"), str(panel), "--source-only"],
                worktree, timeout=300)
            steps.append({"name": "приёмка панели", "ok": ok, "out": out})

    if target in ("all", "race"):
        race = worktree / CHECKS_RACE
        if not race.is_file():
            steps.append(_absent("приёмка записи конфига", "файла приёмки",
                                 race, program))
        else:
            ok, out = _run_check(
                [os.environ.get("PYTHON", "python"), str(race)],
                worktree, timeout=900)
            steps.append({"name": "приёмка записи конфига", "ok": ok, "out": out})

    if target in ("all", "js"):
        if not gui.is_dir():
            steps.append(_absent("тесты окна", "папки программы", gui, program))
        elif (gui / "node_modules").exists():
            ok, out = _run_check(["npm", "test"], gui, timeout=900)
            steps.append({"name": "тесты окна", "ok": ok, "out": out})
        else:
            steps.append({"name": "тесты окна", "ok": True,
                          "out": "пропущены: нет node_modules в worktree "
                                 "(нужны один раз вручную)"})

    skipped = [step for step in steps if step.get("skipped")]
    ran_nothing = bool(skipped) and len(skipped) == len(steps)
    ok = all(step["ok"] for step in steps) and not ran_nothing
    why = ""
    if ran_nothing:
        why = ("в этом репозитории нет проверок программы «МиниГен» "
               "(они лежат в её репозитории) — прогонай проверки своего проекта")
    return {"ok": ok, "steps": steps, "why": why}


def changed_files(worktree: Path) -> list[str]:
    """Файлы, изменённые в worktree (против HEAD), включая новые.

    Именно `git status`, а не `git diff`: новый файл (например, только что
    написанный регрессионный тест) в diff не попадает, а он важен.
    """
    res = git(["status", "--porcelain"], worktree)
    if not res["ok"]:
        return []
    out: list[str] = []
    for line in res["out"].splitlines():
        if len(line) < 3:
            continue
        # В формате porcelain колонки статуса — две буквы, потом пробел и путь.
        # Берём с третьего символа: у первой строки ведущий пробел срезает
        # helper() (strip), а у остальных он есть — отсюда разбор с [:2].
        name = line[2:].strip().strip('"')
        if " -> " in name:
            name = name.split(" -> ")[-1].strip()
        if name:
            out.append(name)
    return out


def looks_like_test(path: str) -> bool:
    """Похоже ли имя файла на тест."""
    name = path.lower()
    return ("test" in name or name.endswith("_test.py") or name.endswith("test.py")
            or "/tests/" in name or "\\tests\\" in name
            or ".test." in name or ".spec." in name)


def diff(worktree: Path | None = None) -> dict[str, Any]:
    """Текущий diff правки (для проверки глазами и для самой модели)."""
    worktree = worktree or current_worktree()
    if worktree is None:
        return {"error": "нет worktree под правку — сначала code.branch"}
    res = git(["diff", "HEAD"], worktree, timeout=120)
    text = res["out"] or ""
    if len(text) > 40_000:
        text = text[:40_000] + "\n… (обрезано)"
    return {"worktree": str(worktree), "branch": current_branch(worktree),
            "files": changed_files(worktree), "diff": text}


def commit(message: str) -> dict[str, Any]:
    """Закоммитить правку в ветку worktree."""
    worktree = current_worktree()
    if worktree is None:
        return {"error": "нет worktree под правку — сначала code.branch"}
    message = (message or "").strip()
    if not message:
        return {"error": "пустое сообщение коммита"}
    branch = current_branch(worktree)
    if branch in ("", "master"):
        return {"error": "правка должна быть в ветке, а не в master"}
    files = changed_files(worktree)
    note = ""
    if files and not any(looks_like_test(name) for name in files):
        # Урок 23.11: правка без регрессионного теста проходит зелёные
        # проверки и может быть неверной (так сломалось с REPO_TOOLS).
        note = ("изменения не затронули тесты — добавь регрессионный тест "
                "(сначала падающий, потом зелёный) или объясни в описании PR, "
                "почему тест не нужен")
    git(["add", "-A"], worktree)
    res = git(["commit", "-m", message], worktree, timeout=180)
    if not res["ok"]:
        err = res["err"] or res["out"]
        low = err.lower()
        if "identity" in low or "tell me who you are" in low:
            err = ("не задана identity git в этом репозитории "
                   "(git config user.name / user.email)")
        return {"error": "коммит не прошёл: %s" % err}
    # ⚠️ Свой коммит нужен не только для истории: по нему ген потом
    # **откатывается** (промт КАРМАНА #187) — revert отменяет конкретный
    # коммит, а не «что-то похожее».
    sha = git(["rev-parse", "HEAD"], worktree).get("out") or ""
    return {"ok": True, "branch": branch, "files": files, "note": note,
            "commit": sha, "out": res["out"]}



def _remote_url(name: str, cwd: Path) -> str:
    res = git(["remote", "get-url", name], cwd)
    return res.get("out") or ""


def _repo_slug(url: str) -> str:
    """`https://github.com/Valstan/biblio.git` → `Valstan/biblio`."""
    match = re.search(r"github\.com[:/]+([^/]+)/([^/\s]+?)(?:\.git)?\s*$", url or "")
    return "%s/%s" % (match.group(1), match.group(2)) if match else ""


def upstream_slug(cwd: Path) -> str:
    """Куда идёт PR: репозиторий программы (`upstream`), иначе `origin`."""
    for name in ("upstream", "origin"):
        slug = _repo_slug(_remote_url(name, cwd))
        if slug:
            return slug
    return ""


def gh(args: list[str], cwd: Path | None = None, timeout: int = 300) -> dict[str, Any]:
    """GitHub CLI без исключений (как `git` выше)."""
    try:
        proc = subprocess.run(["gh"] + args, cwd=str(cwd) if cwd else None,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        return {"ok": False, "code": -1, "out": "", "err": "нет gh (GitHub CLI)"}
    except subprocess.TimeoutExpired:
        return {"ok": False, "code": -1, "out": "", "err": "gh не ответил за %d с" % timeout}
    except OSError as exc:
        return {"ok": False, "code": -1, "out": "", "err": str(exc)}
    return {"ok": proc.returncode == 0, "code": proc.returncode,
            "out": (proc.stdout or "").strip(), "err": (proc.stderr or "").strip()}


def fork_parent(repo: str) -> str:
    """Родительский репозиторий, если `repo` — форк; иначе пусто.

    ⚠️ Живой случай 24.11: GitHub **не даёт** завести форк своего же
    репозитория в своём же аккаунте («A single user account cannot own both a
    parent and fork»), поэтому копия держит **свой** репозиторий, а не форк.
    И вот тут GitHub не умеет PR из не-форка: «Head sha can't be blank …
    Head ref must be a branch» — ветку он ищет только среди форков сети.
    Поэтому копия знает, форк ли её репозиторий, и поступает соответственно.
    """
    if not repo:
        return ""
    res = gh(["api", "repos/%s" % repo])
    if not res.get("ok"):
        return ""
    try:
        data = json.loads(res.get("out") or "{}")
    except ValueError:
        return ""
    parent = data.get("parent") or {}
    return str(parent.get("full_name") or "")


def upstream_branch(branch: str, instance_id: str = "") -> str:
    """Имя ветки в репозитории программы: `agent/<копия>/<слаг>`.

    ⚠️ Зачем идентификатор копии: ветки в репозитории программы общие, а
    слаг строится из названия правки — две копии с одинаковым названием дали
    бы одинаковую ветку, и вторая не смогла бы предложить свою правку (пуш
    отклонялся бы: «non-fast-forward»). Идентификатор копии наружу разрешён
    (D-038: только он и хеши коммитов).
    """
    slug = branch.split("/")[-1] if branch else "fix"
    owner = (instance_id or "").strip()
    return "agent/%s/%s" % (owner, slug) if owner else branch


def pr_head(branch: str, head_repo: str, target: str,
            instance_id: str = "") -> tuple[str, bool]:
    """Голова PR и надо ли отправлять ветку ещё и в репозиторий программы.

    ⚠️ Живой случай 24.11: GitHub не открывает PR из репозитория, который не
    форк («Head ref must be a branch» — ветку он ищет только среди форков
    сети). Ответы:

    - **тот же репозиторий** → ``--head <ветка>``, ничего доотправлять не надо;
    - **форк** → ``--head <владелец>:<ветка>``, доотправлять не надо;
    - **не форк** → ``--head agent/<копия>/<слаг>``, и ветку надо отправить
      ещё и в репозиторий программы — иначе GitHub её не увидит.
    """
    if not target or not head_repo or head_repo == target:
        return branch, False
    if fork_parent(head_repo) == target:
        return "%s:%s" % (head_repo.split("/")[0], branch), False
    return upstream_branch(branch, instance_id), True


def open_pr(title: str, body: str = "") -> dict[str, Any]:
    """Отправить ветку и открыть PR (по правилам репозитория).

    Ветка уходит в **свой** репозиторий копии (`origin`), а PR открывается в
    репозиторий программы (`upstream`).

    ⚠️ Живой случай 24.11: PR из репозитория, который **не форк**, GitHub не
    открывает («Head ref must be a branch» — ветку он ищет только среди форков
    сети). Поэтому, если репозиторий копии не форк программного, ветка
    отправляется ещё и в репозиторий программы (под именем
    `agent/<копия>/<слаг>`), и PR открывается оттуда. Канон репозитория
    программы при этом не нарушается: ветка → коммит → push → PR → зелёный
    гейт → слияние; прямой пуш в master по-прежнему невозможен (хук машины).
    """
    worktree = current_worktree()
    if worktree is None:
        return {"error": "нет worktree под правку — сначала code.branch"}
    branch = current_branch(worktree)
    if not branch or branch == "master":
        return {"error": "PR только из ветки, не из master"}
    # ⚠️ Режим «только локально» (заказ владельца 25.11): GitHub недоступен,
    # PR не открыть. Говорим это прямо — молчаливый пустой ответ выглядел бы
    # как «PR есть, но ничего не видно».
    try:
        import minigen_copy
        if minigen_copy.is_local():
            return {"error": "локальный режим: PR не открывается — GitHub "
                             "недоступен. Правка осталась в ветке «%s»: "
                             "история, откат и diff — в локальном репозитории"
                             % branch,
                    "local": True, "branch": branch,
                    "why": "PR без GitHub не открывается"}
    except Exception:  # noqa: BLE001
        pass
    title = (title or "").strip()
    if not title:
        title = "fix(minigen): правка модуля программы"
    body_text = (body or "").strip()
    if not body_text:
        body_text = ("Правка предложена встроенной нейросетью «МиниГена».\n\n"
                     "Проверки запускались в worktree правки; решение — за владельцем.")
    target = upstream_slug(worktree)
    head_repo = _repo_slug(_remote_url("origin", worktree))
    # ⚠️ Режим копии решает, **куда уходит ветка** (заказ владельца 25.11):
    # - `own` — ветка живёт в своём репозитории копии (и копия — в общем);
    # - `shared` — ветка уходит прямо в репозиторий программы.
    # Репозитории клона при этом не переставляются: живой клон не трогаем.
    mode = "own"
    try:
        import minigen_copy
        mode = minigen_copy.mode()
    except Exception:  # noqa: BLE001
        mode = "own"
    head = branch
    push_to_upstream = False
    if mode == "shared":
        push_remote = ""
        for name in ("upstream", "origin"):
            if target and _repo_slug(_remote_url(name, worktree)) == target:
                push_remote = name
                break
        if not push_remote:
            return {"error": "в режиме «папка в общем репозитории» не найден "
                             "remote на репозиторий программы (%s)" % (target or "—")}
        push = git(["push", "-u", push_remote, branch], worktree, timeout=300)
        if not push["ok"]:
            return {"error": "push не прошёл: %s" % (push["err"] or push["out"])}
    else:
        push = git(["push", "-u", "origin", branch], worktree, timeout=300)
        if not push["ok"]:
            return {"error": "push не прошёл: %s" % (push["err"] or push["out"])}
    args = ["gh", "pr", "create", "--base", "master"]
    if target:
        args += ["--repo", target]
    try:
        import minigen_lineage as lineage
        instance = str(lineage.instance().get("instance_id") or "")
    except Exception:  # noqa: BLE001
        instance = ""
    if mode != "shared":
        head, push_to_upstream = pr_head(branch, head_repo, target, instance)
    if push_to_upstream:
        # репозиторий копии — не форк ⇒ GitHub ветку в нём не увидит:
        # отправляем её ещё и в репозиторий программы (под своим именем).
        push_up = git(["push", "upstream",
                       "%s:refs/heads/%s" % (branch, head)], worktree, timeout=300)
        if not push_up["ok"]:
            return {"error": "ветка не ушла в репозиторий программы: %s"
                             % (push_up.get("err") or push_up.get("out"))}
    args += ["--head", head]
    args += ["--title", title, "--body", body_text]
    if not worktree.is_dir():
        # ⚠️ Тот же класс сбоя, что и в `code.tests` (промт КАРМАНА #1187):
        # папка worktree исчезла ⇒ Windows отвечает «Неверно задано имя
        # папки», а мост счёл бы это падением программы. Проверяем до
        # обращения и говорим причину.
        return {"error": "нет папки правки: %s" % worktree}
    try:
        proc = subprocess.run(
            args,
            cwd=str(worktree), capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=300,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        return {"error": "нет gh (GitHub CLI) — PR придётся открыть вручную"}
    except subprocess.TimeoutExpired:
        return {"error": "gh не ответил за 300 с"}
    except OSError as exc:
        return {"error": "PR не открыт: %s" % exc}
    if proc.returncode != 0:
        return {"error": "PR не открыт: %s" % ((proc.stderr or proc.stdout or "")[-400:])}
    return {"ok": True, "branch": branch, "repo": target,
            "pr": (proc.stdout or "").strip()}


def discard_worktree() -> dict[str, Any]:
    """Убрать worktree правки (владелец передумал)."""
    worktree = current_worktree()
    if worktree is None:
        return {"ok": True, "note": "worktree и не было"}
    state = read_state()
    branch = state.get("branch") or ""
    git(["worktree", "remove", "--force", str(worktree)], REPO, timeout=180)
    if branch:
        git(["branch", "-D", branch], REPO, timeout=60)
    write_state({})
    return {"ok": True, "removed": str(worktree)}


# ──────────────────────────────────────────────────────────────── откат

def branch_locations(repo: Path | None = None) -> dict[str, str]:
    """Где открыта каждая ветка: `ветка → путь дерева`."""
    repo = repo or REPO
    out: dict[str, str] = {}
    res = git(["worktree", "list", "--porcelain"], repo)
    if not res["ok"]:
        return out
    path = ""
    for line in (res["out"] or "").splitlines():
        line = line.strip()
        if line.startswith("worktree "):
            path = line[len("worktree "):].strip()
        elif line.startswith("branch ") and path:
            name = line[len("branch "):].strip()
            short = name[len("refs/heads/"):] if name.startswith("refs/heads/") else name
            out[short] = path
    return out


def branch_exists(repo: Path | None = None, branch: str = "") -> bool:
    """Есть ли такая ветка в репозитории?"""
    if not branch:
        return False
    repo = repo or REPO
    res = git(["branch", "--list", branch], repo)
    return bool(res["ok"] and (res["out"] or "").strip())


def commit_exists(repo: Path | None = None, commit: str = "") -> bool:
    """Есть ли такой коммит в репозитории?"""
    if not commit:
        return False
    repo = repo or REPO
    res = git(["cat-file", "-e", "%s^{commit}" % commit], repo)
    return bool(res["ok"])


def branch_contains(repo: Path | None = None, branch: str = "",
                    commit: str = "") -> bool:
    """Ветка содержит этот коммит (коммит — её предок)?"""
    repo = repo or REPO
    if not branch or not commit:
        return False
    res = git(["merge-base", "--is-ancestor", commit, branch], repo)
    return bool(res["ok"])


def find_commit_by_gene(gene: str, repo: Path | None = None) -> str:
    """Найти коммит гена по слову в сообщении (для генов, взятых раньше).

    ⚠️ Комит гена теперь пишется с идентификатором гена («… (ген gene-…-001)»),
    поэтому ген, взятый до этого, находится поиском по сообщению.
    """
    repo = repo or REPO
    if not gene:
        return ""
    res = git(["log", "--all", "--grep", gene, "--pretty=format:%H"], repo,
              timeout=120)
    if not res["ok"]:
        return ""
    lines = [line.strip() for line in (res["out"] or "").splitlines() if line.strip()]
    return lines[0] if lines else ""


def rollback_commit(commit: str, branch: str = "") -> dict[str, Any]:
    """Отменить коммит гена: вернуть состояние «как было».

    ⚠️ Откат — это обычный `git revert`: история не выбрасывается, а
    добавляется коммит, который отменяет коммит гена. После отката дерево
    совпадает с состоянием до внедрения гена (если ген был единственной
    правкой) — это и есть проверяемый результат: «тот же список изменённых
    файлов и тот же diff».

    Куда откатываем: в ту ветку, где ген стоит (её помнит родословная), а
    если её уже нет — в текущую ветку, если коммит гена в ней есть.
    """
    commit = str(commit or "").strip()
    if not commit:
        return {"error": "не указан коммит гена"}
    repo = REPO
    if not commit_exists(repo, commit):
        return {"error": "коммита гена нет в этой копии: %s" % commit}

    target = ""
    if branch and branch_exists(repo, branch) and branch_contains(repo, branch, commit):
        target = branch
    if not target:
        current = current_branch(repo)
        if current and current != "HEAD" and branch_contains(repo, current, commit):
            target = current
    if not target:
        return {"error": "ветку с геном не нашли (ген уже слит и ветка удалена?) "
                         "— откатывать нечем"}

    # где эта ветка открыта: там и откатываем (иначе — во временном worktree)
    location = branch_locations(repo).get(target)
    temporary = False
    worktree: Path | None = None
    if location:
        worktree = Path(location)
    else:
        WORKTREES.mkdir(parents=True, exist_ok=True)
        worktree = WORKTREES / ("rollback-%s" % slugify(target))
        if worktree.exists():
            git(["worktree", "remove", "--force", str(worktree)], repo, timeout=180)
        res = git(["worktree", "add", str(worktree), target], repo, timeout=180)
        if not res["ok"]:
            return {"error": "не открыть ветку гена для отката: %s"
                             % (res["err"] or res["out"])}
        temporary = True

    try:
        # ⚠️ Незакоммиченные правки владельца не трогаем: revert их не
        # тронет, но дерево останется «грязным» — говорим честно.
        dirty = changed_files(worktree)
        rev = git(["revert", "--no-edit", commit], worktree, timeout=180)
        if not rev["ok"]:
            git(["revert", "--abort"], worktree)
            return {"error": "откат не прошёл: коммит гена не отменяется "
                             "чисто (правки пересеклись с другими) — %s"
                             % ((rev["err"] or rev["out"]) or "")[:300],
                    "conflict": True}
        head = git(["rev-parse", "HEAD"], worktree).get("out") or ""
        files = changed_files(worktree)
        diff = git(["diff", "HEAD"], worktree, timeout=120).get("out") or ""
        return {"ok": True, "commit": head, "reverted": commit, "branch": target,
                "files": files, "dirty_before": dirty, "diff": diff[:40_000],
                "worktree": str(worktree)}
    finally:
        if temporary and worktree is not None:
            git(["worktree", "remove", "--force", str(worktree)], repo, timeout=180)
