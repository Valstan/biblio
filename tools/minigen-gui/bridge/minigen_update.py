"""Обновление программы «МиниГена» из окна (заказ владельца 24.11).

Вопрос владельца: «как мне запустить процесс обновления из графического
интерфейса программы? Сделай процесс обновления наглядным».

**Как обновление устроено на самом деле** (раньше это был ручной шаг владельца):

```
репозиторий → git pull → сборка окна (npm run build) →
раскатка (копирование файлов в своё место + перезапуск демонов) →
перезапуск окна
```

Здесь — тот же путь, но запускаемый из окна и показанный по шагам: видно, что
происходит, и понятно, обновилась программа или нет.

Правила:

- **одна реализация раскатки**: шаг «поставить программу» зовёт тот же
  скрипт, что и вручную (`tools/minimax-project-areas/minigen_rollout.py`),
  а не второй, «упрощённый»;
- **чужая работа не затирается — и не мешает**: обновление идёт в
  **отдельном дереве сборки** (`build-src`) на коммите своей ветки, поэтому
  дерево агента (его ветка, его незакоммиченные правки) обновление не
  трогает **вовсе** (живые случаи 28.11–29.11: «в исходниках есть
  незакоммиченные правки», «исходники на ветке … — переключитесь на master» —
  обновление из-за чужой работы отказывалось);
- **окно перезапускается отдельно**: раскатка меняет файлы на диске, а
  запущенное окно продолжает работать на старом коде. Поэтому программа
  честно показывает «на диске новее, чем в окне» и предлагает перезапуск
  (метка сборки вшивается в окно при сборке — см. `electron.vite.config.ts`).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
LOG_FILE = LOCAL / "update.log"
ROLLOUT_REL = ("tools", "minimax-project-areas", "minigen_rollout.py")
GUI_REL = ("tools", "minigen-gui")
MAX_LOG = 400
CACHE_SECONDS = 5

_lock = threading.Lock()
_steps: list[dict[str, Any]] = []
_running = False
_last: dict[str, Any] = {}
_cache: dict[str, Any] = {"at": 0.0, "value": {}}


# ──────────────────────────────────────────────────────────────── журнал

def _log(step: str, text: str, status: str = "info") -> None:
    """Запись в журнал обновления (и в окно, и на диск)."""
    record = {"ts": int(time.time() * 1000), "step": step,
              "status": status, "text": text[:400]}
    with _lock:
        _steps.append(record)
        del _steps[:-MAX_LOG]
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def _report(text: str, level: str = "info", kind: str = "log",
            core: Any = None) -> None:
    """Отчёт в «ящик отчётов» — чтобы «Управляющий» видел ход обновления.

    ⚠️ Промт КАРМАНА #185: задача по ошибке программы доводится **до
    обновления**, и в отчёте должно быть видно, что обновление вышло. Отчёт
    идёт обычным видом `log` — это не сбой программы, а факт работы.

    `core` — ядро для отчёта (по умолчанию — боевое на машине; приёмка
    подставляет своё, чтобы не трогать живое состояние).
    """
    try:
        if core is None:
            import minigen_state as state
            core = state.load_daemons()["core"]
        core.report(level, kind, text)
    except Exception:  # noqa: BLE001 — отчёт не должен ронять обновление
        pass


# ──────────────────────────────────────────────────────────────── git

def _git(args: list[str], cwd: Path, timeout: int = 120) -> tuple[int, str, str]:
    """Git без исключений: (код, stdout, stderr)."""
    try:
        proc = subprocess.run(["git"] + args, cwd=str(cwd), capture_output=True,
                              text=True, encoding="utf-8", errors="replace",
                              timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return -1, "", "git не ответил за %d с" % timeout
    except OSError as exc:
        return -1, "", str(exc)
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def _stream(args: list[str], cwd: Path, step: str) -> int:
    """Запустить команду и писать её вывод в журнал построчно."""
    try:
        proc = subprocess.Popen(args, cwd=str(cwd), stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", bufsize=1,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, ValueError) as exc:
        _log(step, "не запустилось: %s" % exc, "error")
        return -1
    if proc.stdout is not None:
        for line in proc.stdout:
            text = line.rstrip()
            if text:
                _log(step, text)
    return proc.wait()


def _npm(args: list[str]) -> list[str]:
    """Команда npm: на Windows npm — это .cmd, его надо звать через cmd."""
    npm = shutil.which("npm") or "npm"
    if npm.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC", "cmd.exe"), "/c", npm] + args
    return [npm] + args


# ──────────────────────────────────────────────────────────── исходники

#: Отдельное дерево, из которого собирается окно (машинный каталог программы).
#:
#: ⚠️ **Почему не то дерево, где работает агент** (живые случаи 28.11–29.11):
#: исходники программы лежат в рабочем дереве, где агент ведёт свою ветку и
#: свои незакоммиченные правки. Обновление из окна проверяло «дерево чистое и
#: на master» — и отказывалось: «в исходниках есть незакоммиченные правки»,
#: «исходники на ветке … — переключитесь на master». Переключать **чужую**
#: ветку нельзя (это отняло бы работу у агента), да и `master` на машине
#: занят другим деревом — переключиться некуда.
#:
#: Поэтому окно собирается в **отдельном дереве**: `git worktree add --detach`
#: на коммите своей ветки (`own_ref`: программа — `origin/master`, копия —
#: `origin/base`). Ветка агента не тронута, дерево обновления не мешает
#: работе, и обновление идёт **автоматически**.
BUILD_DIR_NAME = "build-src"


def build_dir() -> Path:
    """Дерево, из которого собирается окно (отдельное, не дерево агента)."""
    return LOCAL / BUILD_DIR_NAME


def _same_path(one: Path, other: Path) -> bool:
    """Один и тот же путь (Windows регистр не различает)."""
    return os.path.normcase(str(one)) == os.path.normcase(str(other))


def _worktree_registered(repo: Path, path: Path) -> bool:
    """Зарегистрировано ли `path` деревом этого репозитория."""
    code, out, _ = _git(["worktree", "list", "--porcelain"], repo)
    if code != 0:
        return False
    for line in out.splitlines():
        if not line.startswith("worktree "):
            continue
        try:
            found = Path(line[len("worktree "):].strip())
        except OSError:
            continue
        if _same_path(found, path):
            return True
    return False


def prepare_build_tree(repo: Path, ref: str) -> tuple[bool, str]:
    """Дерево сборки: отдельное, detached, на своей ветке (`ref`).

    ⚠️ Дерево сборки — **собственность программы**: в нём живут только
    `out/` (сборка) и `node_modules` (зависимости), оба в игноре. Работы
    агента там не бывает, поэтому обновить его можно смело — иначе окно
    собиралось бы из чужой ветки (та самая беда, что чинится).

    Возвращает (готово, почему нет).
    """
    build = build_dir()
    if _worktree_registered(repo, build):
        # Дерево уже есть — переводим его на свежий коммит своей ветки.
        # `--force` здесь безопасен: см. предупреждение выше.
        code, out, err = _git(["checkout", "--detach", "--force", ref], build,
                              timeout=300)
        if code != 0:
            return False, ("дерево сборки %s не переведено на %s: %s"
                           % (build, ref, err or out))
        return True, ""
    # Дерева нет (первый раз или каталог убрали) — заводим.
    if os.path.lexists(str(build)):
        # Каталог программы, а не чужое дерево: убрать можно.
        shutil.rmtree(build, ignore_errors=True)
    build.parent.mkdir(parents=True, exist_ok=True)
    code, out, err = _git(["worktree", "add", "--detach", str(build), ref],
                          repo, timeout=600)
    if code != 0:
        return False, ("не завёл дерево сборки %s: %s" % (build, err or out))
    return True, ""


def _same_manifest(build: Path, repo: Path) -> bool:
    """Совпадают ли манифесты окна в дереве сборки и в дереве агента.

    ⚠️ Связывать зависимости можно только когда манифесты **одинаковые**:
    иначе в дереве агента может не быть нового модуля — и сборка упадёт.
    """
    for name in ("package.json", "package-lock.json"):
        try:
            same = (build.joinpath(*GUI_REL, name).read_bytes()
                    == repo.joinpath(*GUI_REL, name).read_bytes())
        except OSError:
            return False
        if not same:
            return False
    return True


def _link_deps(link: Path, target: Path) -> tuple[bool, str]:
    """Связать зависимости окна с уже поставленными (быстро, без сети)."""
    link.parent.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(str(link)):
        try:
            os.rmdir(link)          # junction (Windows)
        except OSError:
            try:
                os.unlink(link)     # symlink (Linux/macOS)
            except OSError as exc:
                return False, "не убрал старые зависимости: %s" % exc
    try:
        if os.name == "nt":
            # ⚠️ Junction (`mklink /J`) — права администратора не нужны.
            res = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                                 capture_output=True, text=True, timeout=60,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if res.returncode != 0:
                return False, (res.stderr or res.stdout or "").strip()[:200]
        else:
            os.symlink(str(target), str(link), target_is_directory=True)
    except OSError as exc:
        return False, str(exc)
    return True, ""


def prepare_deps(build: Path, repo: Path) -> tuple[bool, str]:
    """Зависимости окна в дереве сборки.

    ⚠️ Ставить их заново — минуты и сеть. Поэтому, если в дереве агента
    зависимости уже есть и манифесты совпадают, мы **связываем** их
    (junction на Windows) — это мгновенно. Не совпали ⇒ ставим по-настоящему.
    """
    gui = build.joinpath(*GUI_REL)
    deps = gui / "node_modules"
    if deps.is_dir():
        return True, ""
    src_deps = repo.joinpath(*GUI_REL, "node_modules")
    if src_deps.is_dir() and _same_manifest(build, repo):
        ok, why = _link_deps(deps, src_deps)
        if ok:
            return True, ""
    code = _stream(_npm(["install"]), gui, "deps")
    if code != 0:
        return False, "не поставились зависимости (npm install) — смотри журнал"
    return True, ""


def repo_dir() -> Path:
    """Репозиторий, из которого ставится программа.

    Порядок:
    1. `settings.json → codeRepo` — его пишет установщик (у владельца это
       рабочее дерево с исходниками и `node_modules`);
    2. клон копии (у него `upstream` на репозиторий программы);
    3. репозиторий, в котором лежит сам мост.
    """
    try:
        data = json.loads((LOCAL / "settings.json").read_text(encoding="utf-8"))
        configured = str(data.get("codeRepo") or "").strip()
        if configured and (Path(configured) / ".git").exists():
            return Path(configured)
    except (OSError, ValueError):
        pass
    try:
        import minigen_clone
        clone = minigen_clone.CLONE_DIR
        if (clone / ".git").is_dir():
            return clone
    except Exception:  # noqa: BLE001
        pass
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / ".git").exists():
            return parent
    return Path(".")


def _remote(repo: Path) -> str:
    """Какой remote смотрит на репозиторий программы."""
    code, out, _ = _git(["remote"], repo)
    if code != 0:
        return ""
    remotes = [line.strip() for line in out.splitlines() if line.strip()]
    for name in ("upstream", "origin"):
        if name in remotes:
            return name
    return remotes[0] if remotes else ""


def own_source(repo: Path) -> dict[str, str]:
    """Откуда эта машина берёт код: `ref`, `remote`, `branch`, `kind`.

    ⚠️ **Правило одно на программу** — его же зовёт раскатка
    (`minigen_rollout.py` → `core.own_source`). Вторая реализация разошлась бы
    (как «Режим» с «Автоматом»).

    ⚠️ Живой случай 28.11: обновление тянуло `upstream/master` — **общий**
    репозиторий программы, — и копия сливалась с ним 1-в-1. Владелец хотел
    наоборот: каждая копия живёт своей жизнью, а чужие наработки приходят
    **генами** (предложение + решение за человеком).

    ⚠️ Живой случай 29.11 (заказ владельца): копия — **не копия родителя на
    автомате**. Поэтому правило различает и её рабочую ветку
    `copies/<идентификатор>`: её код — эта ветка, а не мастер программы.

    Старое ядро (без `own_source`) — работает как раньше.
    """
    try:
        import minigen_state as state
        core = state.load_daemons()["core"]
        fn = getattr(core, "own_source", None)
        if fn is not None:
            source = fn(repo) or {}
            if source.get("ref"):
                return {key: str(source.get(key) or "")
                        for key in ("ref", "remote", "branch", "kind")}
    except Exception:  # noqa: BLE001 — правило из ядра, а не из моста
        pass
    return {"ref": own_ref(repo), "remote": "", "branch": "", "kind": ""}


def own_ref(repo: Path) -> str:
    """Ветка, из которой берёт код **эта** машина (программа или копия).

    Тонкая обёртка над `own_source` — правило **одно**.
    """
    try:
        import minigen_state as state
        core = state.load_daemons()["core"]
        fn = getattr(core, "own_ref", None)
        if fn is not None:
            return str(fn(repo) or "origin/master")
    except Exception:  # noqa: BLE001 — правило из ядра, а не из моста
        pass
    return "origin/master"


def _source_of(repo: Path) -> tuple[str, str, str]:
    """Откуда машина берёт код: `(ref, remote, branch)` — с запасным путём.

    ⚠️ Старое ядро (без `own_source`) знает только `own_ref` ⇒ remote и branch
    неизвестны ⇒ берём их по правилам самого репозитория (иначе окно показало
    бы «версии нет» там, где всё на месте).
    """
    source = own_source(repo)
    ref = str(source.get("ref") or "")
    remote = str(source.get("remote") or "")
    branch = str(source.get("branch") or "")
    if not remote or not branch:
        remote, branch = _remote(repo) or "origin", "master"
        if not ref or "/" not in ref:
            ref = "%s/%s" % (remote, branch)
    return ref, remote, branch


def installed() -> dict[str, Any]:
    """Установленная копия: коммит, время установки, откуда запущена."""
    try:
        import minigen_state as state
        return state.jsonable(state.program_version())
    except Exception:  # noqa: BLE001
        return {"commit": "", "installed_at": 0, "installed": False}


def available() -> dict[str, Any]:
    """Что лежит в репозитории (по последнему fetch).

    ⚠️ Ветка — **своя** у машины (`own_ref`): у копии это `base`, у оригинала
    `master`. Иначе окно показывало бы «доступна версия из общего
    репозитория» — то самое слияние 1-в-1, которого владелец не хочет.
    """
    repo = repo_dir()
    source = own_source(repo)
    ref, remote, branch = _source_of(repo)
    commit = ""
    behind = 0
    if remote and branch:
        code, out, _ = _git(["rev-parse", "--short", ref], repo)
        if code == 0:
            commit = out
            code, out, _ = _git(["rev-list", "--count", "HEAD..%s" % ref], repo)
            if code == 0 and out.isdigit():
                behind = int(out)
    return {"commit": commit, "behind": behind, "repo": str(repo),
            "remote": remote, "ref": ref, "kind": source.get("kind", "")}


def _cached_available() -> dict[str, Any]:
    """То же, но не чаще раза в несколько секунд (окно опрашивает статус)."""
    now = time.time()
    with _lock:
        if now - float(_cache["at"]) < CACHE_SECONDS:
            return dict(_cache["value"])
    value = available()
    with _lock:
        _cache["at"] = now
        _cache["value"] = value
    return value


def _steps_from_log(limit: int = 40) -> list[dict[str, Any]]:
    """Шаги из журнала на диске — окно после перезапуска видит историю.

    ⚠️ Живой случай 24.11: владелец обновил программу, окно перезапустил, а
    во вкладке было «Обновление ещё не запускали — журнал пуст»: шаги лежали
    только в памяти процесса, который перезапустили. На диске они есть — их
    и читаем.
    """
    out: list[dict[str, Any]] = []
    try:
        if not LOG_FILE.is_file():
            return out
        lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]
    except OSError:
        return out
    for line in lines:
        text = line.strip()
        if not text:
            continue
        try:
            record = json.loads(text)
        except ValueError:
            continue
        if isinstance(record, dict) and record.get("step"):
            out.append(record)
    return out


# ──────────────────────────────────────────────────────────────── статусы

def status() -> dict[str, Any]:
    """Состояние обновления — для окна (опрашивается раз в секунду)."""
    with _lock:
        steps = list(_steps)
        running = _running
        last = dict(_last)
    if not steps:
        steps = _steps_from_log()
    return {"running": running, "steps": steps, "installed": installed(),
            "available": _cached_available(), "last": last,
            "repo": str(repo_dir())}


def check() -> dict[str, Any]:
    """Проверить, есть ли новая версия (с походом на сервер)."""
    repo = repo_dir()
    if not (repo / ".git").exists():
        return {"ok": False, "why": "исходники программы не найдены: %s" % repo}
    source = own_source(repo)
    ref, remote, branch = _source_of(repo)
    code, out, err = _git(["fetch", "--quiet", remote, branch], repo, timeout=300)
    if code != 0:
        return {"ok": False, "why": "сервер не отдал изменения: %s" % (err or out)}
    with _lock:
        _cache["at"] = 0.0
    info = available()
    current = installed()
    info.update({"ok": True, "installed": current,
                 "up_to_date": bool(current.get("commit")) and current.get("commit") == info.get("commit")})
    if info["up_to_date"]:
        info["why"] = "программа актуальна (%s)" % info.get("commit")
    else:
        info["why"] = "доступна версия %s (сейчас стоит %s)" % (
            info.get("commit") or "—", current.get("commit") or "—")
    return info


# ──────────────────────────────────────────────────────────────── запуск

def start() -> dict[str, Any]:
    """Запустить обновление (в фоне). Окно следит за шагами."""
    global _running
    with _lock:
        if _running:
            return {"ok": False, "why": "обновление уже идёт"}
        _running = True
        _steps.clear()
    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return {"ok": True, "why": "обновление пошло — смотри шаги"}


def _fail(step: str, why: str) -> None:
    """Обновление остановилось — и сказало почему (это видно в окне)."""
    global _last
    _log(step, why, "error")
    with _lock:
        _last = {"ok": False, "why": why, "at": int(time.time() * 1000)}


def _run() -> None:
    """Обновление целиком: своя ветка → отдельное дерево сборки → раскатка."""
    global _running, _last
    repo = repo_dir()
    try:
        # 1) исходники
        _log("repo", "исходники программы: %s" % repo)
        if not (repo / ".git").exists():
            _fail("repo", "исходники программы не найдены: %s" % repo)
            return
        # ⚠️ Обновление берёт код **своей** машины: программа — свой
        # `origin/master`, копия — своя ветка (`origin/base` или
        # `copies/<идентификатор>` — та ветка, где лежит её код). Тянуть общий
        # репозиторий программы нельзя: копия слилась бы с ним 1-в-1, а
        # владелец хочет, чтобы каждая копия жила своей жизнью, а чужие
        # наработки приходили **генами** (предложение + решение за человеком).
        source = own_source(repo)
        ref, remote, branch = _source_of(repo)
        if not ref:
            ref = "%s/%s" % (remote, branch)

        # ⚠️ **Чужая работа обновлению не помеха** (живые случаи 28.11–29.11).
        # Дерево агента бывает грязным и на своей ветке — и раньше обновление
        # из-за этого отказывалось («в исходниках есть незакоммиченные правки»,
        # «исходники на ветке … — переключитесь на master»). Переключать чужую
        # ветку нельзя, да и `master` на машине занят другим деревом.
        # Теперь обновление **не трогает** дерево агента: сборка и раскатка
        # идут в отдельном дереве (`build-src`) на коммите своей ветки.
        # Поэтому проверять тут нечего — только сказать владельцу, что дерево
        # агента осталось целым.
        code, out, _ = _git(["status", "--porcelain", "--untracked-files=no"], repo)
        if code == 0 and out.strip():
            _log("repo", "в дереве агента есть свои правки — обновление их не "
                         "трогает: сборка идёт в отдельном дереве")

        # 2) забрать новую версию. Только **ссылки** (`fetch`): рабочее дерево
        # агента не трогаем и ветку его не двигаем (иначе обновление уводило бы
        # чужую ветку вперёд под ногами агента).
        _log("pull", "забираю изменения из %s/%s" % (remote, branch))
        code, out, err = _git(["fetch", "--quiet", remote, branch], repo, timeout=600)
        if code != 0:
            _fail("pull", "сервер не отдал изменения: %s" % (err or out))
            return

        # 3) отдельное дерево сборки — свой, чистое, на коммите своей ветки
        build = build_dir()
        _log("build", "дерево сборки: %s (%s)" % (build, ref))
        ok, why = prepare_build_tree(repo, ref)
        if not ok:
            _fail("build", why)
            return
        ok, why = prepare_deps(build, repo)
        if not ok:
            _fail("build", why)
            return

        # 4) сборка окна — в дереве сборки, из кода своей ветки
        gui = build.joinpath(*GUI_REL)
        _log("build", "собираю окно (npm run build) — это минута-две")
        code = _stream(_npm(["run", "build"]), gui, "build")
        if code != 0:
            _fail("build", "сборка не прошла — смотри журнал")
            return
        _log("build", "окно собрано", "ok")

        # 5) раскатка (тот же скрипт, что и вручную) — из дерева сборки,
        #    поэтому на место встаёт код своей ветки, а не код чужой ветки
        rollout = build.joinpath(*ROLLOUT_REL)
        if not rollout.is_file():
            _fail("rollout", "нет скрипта раскатки: %s" % rollout)
            return
        _log("rollout", "ставлю программу на место и перезапускаю демонов")
        code = _stream([sys.executable, str(rollout)], build, "rollout")
        if code != 0:
            _fail("rollout", "раскатка не прошла — смотри журнал")
            return
        _log("rollout", "программа поставлена", "ok")

        # 6) готово
        version = installed()
        with _lock:
            _cache["at"] = 0.0
        _log("done", "установлена версия %s — перезапусти окно, чтобы заработало"
             % version.get("commit"), "ok")
        with _lock:
            _last = {"ok": True, "installed": version, "at": int(time.time() * 1000)}
        # ⚠️ Промт КАРМАНА #185: обновление вышло — это должно быть **видно**
        # в «ящике отчётов»: по этому факту «Управляющий» понимает, что задача
        # по ошибке программы доведена до конца.
        _report("обновление вышло: программа обновлена до %s, демоны "
                "перезапущены" % (version.get("commit") or "—"))
    except Exception as exc:  # noqa: BLE001
        _fail("done", "обновление прервалось: %s" % exc)
        _report("обновление не вышло: %s" % exc, "warn")
    finally:
        with _lock:
            _running = False
