"""Очередь открытых PR круга и слияние PR по кнопке владельца (вкладка «На проверку»).

Заказ владельца (30.11): вкладка «На проверку» — сколько готовых PR ждут
решения. Круг флота готовит PR по промтам КАРМАНА, а **решение о мерже и
выкладке — за владельцем**: поэтому закрыть PR программа не умеет и не
умеет закрывать.

⚠️ **Промт КАРМАНА #392 (30.11): панель в��ла правду.** Правка трёх мест,
где панель говорила неправду:

1. **Слитый PR не должен висеть «сливается».** Раньше подпись «сливается»
   стояла за `mergeable = MERGEABLE` (то есть «можно слить»), а состояния
   «слито» у панели вообще не было: слитый PR просто исчезал из выдачи
   `gh pr list --state open`. Теперь состояние PR читается из `state`
   (`OPEN` / `MERGED` / `CLOSED`), слитое показывается **«слито»** отдельным
   списком, а очередь состоит только из открытых PR.
2. **Конфликтный PR должен называть причину.** Раньше «готов к мержу»
   значило «зелёный CI» — конфликтный PR с зелёным CI выглядел готовым, а
   кнопка «Слить» была активна. Теперь готовность считается по **состоянию
   слияния** GitHub (`mergeable` + `mergeStateStatus`), а у конфликтного PR
   видна причина («конфликт с `main`») и — если технически доступно — список
   конфликтующих файлов (`git merge-tree` в локальном клоне проекта).
3. **«Зелёное» и «не смог узнать» — не одно и то же.** Раньше вердикт о
   мержах опирался на код возврата `gh`; код возврата не отличает «проверка
   позеленела» от «я не смог узнать, что с проверкой» (родня G274). Теперь
   готовность читается из **вывода проверок** (`statusCheckRollup`), а ошибка
   `gh pr merge` переводится словами для владельца, а не показывается сырой
   строкой GitHub.

Что модуль делает:

- берёт состав круга из **реестра** (`fleet.json` в репозитории Мозга) —
  единственный источник (§16.4): свой список проектов здесь не заводится;
- по каждому проекту спрашивает GitHub **только чтением**:
  `gh pr list --state open` (очередь) и `gh pr list --state merged`
  (недавно слитые);
- разбирает ответ: проверки CI, состояние слияния, пометка промта КАРМАНА
  в теле PR;
- **сливает PR по кнопке владельца** (`review.merge`): только PR круга,
  только открытый, только с зелёным CI и без конфликтов, только squash.

⚠️ **Мерж — решение владельца.** Сливает **человек**, кнопкой в окне.
Автоматического мержа здесь нет: команда зовётся только из этой кнопки.

⚠️ **Проверки до мержа** (каждая — с честной причиной отказа): репозиторий
из круга (реестр — единственный источник), PR открыт, все проверки CI
зелёные, состояние слияния не конфликтное.

⚠️ **Канон проекта в самом вызове `gh`:** никаких `--admin` и никакого
`--delete-branch` (ветку сносит человек руками). Мерж — **только squash**.

⚠️ **Устойчивость.** Недоступный репозиторий или сорванный `gh` **не роняют
весь список**: этот проект помечается «не прочитан» — с причиной словами.

⚠️ **Без интерактива.** У `gh` нет ни `--watch`, ни `--editor` — вызов
завершается сам, а упавший (`returncode != 0`) даёт причину, а не пустоту.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

#: Поля PR, которые нужны окну. Больше не просим: лишние поля — лишний
#: ответ от GitHub.
#:
#: ⚠️ `state`, `mergedAt`, `mergeStateStatus`, `baseRefName`, `headRefOid` —
#: обязательные: без них панель не отличает «слито» от «можно слить».
PR_FIELDS = ("number,title,state,mergeable,mergeStateStatus,mergedAt,baseRefName,"
             "headRefOid,isDraft,url,statusCheckRollup,body,createdAt,headRefName")

#: Поля для «недавно слитых»: проверки CI там уже отработали — не спрашиваем.
MERGED_FIELDS = "number,title,state,mergedAt,url,headRefName,baseRefName"

#: Сколько открытых PR забираем на проект (круг — не репозиторий на 500 PR).
OPEN_LIMIT = 100

#: Сколько недавно слитых PR показываем на проект.
MERGED_LIMIT = 3

#: Сколько недавно слитых PR показываем по кругу всего (окну — таблица, а не
#: простыня): самые свежие сверху.
MERGED_TOTAL_LIMIT = 10

#: Сколько проектов читаем одновременно: `gh` ходит в сеть, а ждать восемь
#: вызовов подряд мост не должен (окно спрашивает его построчно).
PARALLEL_PROJECTS = 6

#: Сколько ждём `gh` (секунды). `gh` ходит в сеть — ждать вечно нельзя.
GH_TIMEOUT = 60

#: Сколько ждём `git merge-tree` (секунды) — он считает конфликты локально.
MERGE_TREE_TIMEOUT = 20

#: Пометка промта КАРМАНА в теле PR: «Промт КАРМАНА #205».
PROMPT_MARK = re.compile(r"Промт\s+КАРМАНА\s*#\s*(\d+)", re.IGNORECASE)

#: Состояния проверок — словами (окно не знает словарь GitHub).
CI_GREEN = "зелёный"
CI_RED = "красный"
CI_NONE = "нет проверок"
CI_PENDING = "ждёт"

#: Состояние PR словами GitHub.
PR_OPEN = "OPEN"
PR_MERGED = "MERGED"
PR_CLOSED = "CLOSED"

#: Вывод `gh` без окна (на Windows консольное окно не нужно).
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _first_line(text: str) -> str:
    """Первая непустая строка текста — для причины словами."""
    for line in (text or "").splitlines():
        line = line.strip()
        if line:
            return line[:200]
    return ""


def repo_owner_repo(repo: str) -> str:
    """Репозиторий для `gh`: `owner/name` (как в реестре круга).

    ⚠️ `gh` требует именно `[HOST/]OWNER/REPO`: короткое имя (`trener`)
    он не принимает («expected the "[HOST/]OWNER/REPO" format»). Поэтому
    владельца не отбрасываем — в реестре он уже есть.
    """
    value = str(repo or "").strip()
    if not value:
        return ""
    if "/" in value:
        return value
    return value


def repo_name(repo: str) -> str:
    """Имя репозитория — часть после слэша (`Valstan/trener` → `trener`)."""
    value = str(repo or "").strip()
    if "/" in value:
        return value.rsplit("/", 1)[-1]
    return value


def _gh_json(cmd: list[str]) -> tuple[bool, list[dict[str, Any]], str]:
    """Общий вызов `gh` с разбором JSON: (получилось, список, причина).

    Только чтение и без интерактива: команда завершается сама, а ошибка
    возвращается причиной — молчаливый пустой список хуже явной ошибки.
    """
    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=GH_TIMEOUT,
            creationflags=_NO_WINDOW)
    except FileNotFoundError:
        return False, [], "gh не найден в PATH"
    except subprocess.TimeoutExpired:
        return False, [], "gh не ответил за %d с" % GH_TIMEOUT
    except OSError as exc:
        return False, [], str(exc)
    if res.returncode != 0:
        reason = _first_line(res.stderr) or _first_line(res.stdout)
        return False, [], reason or ("gh вернул код %d" % res.returncode)
    try:
        data = json.loads(res.stdout or "[]")
    except ValueError:
        return False, [], "ответ gh не разобран"
    if not isinstance(data, list):
        return False, [], "ответ gh — не список PR"
    return True, [item for item in data if isinstance(item, dict)], ""


def run_gh(repo: str) -> tuple[bool, list[dict[str, Any]], str]:
    """Открытые PR репозитория: (получилось, список PR, причина).

    Только чтение и без интерактива: команда завершается сама, а ошибка
    возвращается причиной — молчаливый пустой список хуже явной ошибки.
    """
    target = repo_owner_repo(repo)
    if not target:
        return False, [], "в реестре нет репозитория"
    cmd = ["gh", "pr", "list", "--repo", target, "--state", "open",
           "--limit", str(OPEN_LIMIT), "--json", PR_FIELDS]
    return _gh_json(cmd)


def run_gh_merged(repo: str) -> tuple[bool, list[dict[str, Any]], str]:
    """Недавно слитые PR репозитория: (получилось, список PR, причина).

    ⚠️ Отдельный вызов, а не «всё подряд»: слитый PR должен быть **виден**
    как «слито», а не исчезнуть из панели молча (промт КАРМАНА #392).
    """
    target = repo_owner_repo(repo)
    if not target:
        return False, [], "в реестре нет репозитория"
    cmd = ["gh", "pr", "list", "--repo", target, "--state", "merged",
           "--limit", str(MERGED_LIMIT), "--json", MERGED_FIELDS]
    return _gh_json(cmd)


# ────────────────────────────────────────────── слияние PR (кнопка владельца)

def circle_repos(registry: dict[str, Any]) -> list[str]:
    """Репозитории круга — из реестра (единственный источник состава).

    ⚠️ Свой список проектов здесь не заводится: круг — это реестр
    (`fleet.json` в репозитории Мозга).
    """
    out: list[str] = []
    for project in (registry.get("projects") or []):
        if not isinstance(project, dict):
            continue
        repo = str(project.get("repo") or "").strip()
        if repo and repo.lower() not in [item.lower() for item in out]:
            out.append(repo)
    return out


def repo_in_circle(repo: str, registry: dict[str, Any]) -> bool:
    """Репозиторий из круга? Чужой репозиторий мёржить нельзя."""
    target = repo_owner_repo(repo).strip().lower()
    if not target:
        return False
    return any(repo_owner_repo(item).strip().lower() == target
               for item in circle_repos(registry))


def pr_url(repo: str, number: int) -> str:
    """Ссылка на PR — по правилу GitHub (`owner/name` + номер)."""
    target = repo_owner_repo(repo)
    try:
        num = int(number or 0)
    except (TypeError, ValueError):
        num = 0
    return "https://github.com/%s/pull/%d" % (target, num)


def run_gh_merge(repo: str, number: int) -> tuple[bool, str]:
    """Слить PR (squash) — **отдельная маленькая функция**.

    ⚠️ Её подменяют в тестах: настоящий `gh pr merge` в тестах не зовётся
    никогда (сети в тестах быть не должно).

    ⚠️ **Канон проекта в самом вызове:** без `--admin` (обход правил не
    делаем) и без `--delete-branch` (ветку сносит человек руками). Мерж —
    **только squash**.
    """
    target = repo_owner_repo(repo)
    if not target:
        return False, "не указан репозиторий"
    try:
        num = int(number or 0)
    except (TypeError, ValueError):
        return False, "не указан номер PR"
    cmd = ["gh", "pr", "merge", str(num), "--repo", target, "--squash"]
    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=GH_TIMEOUT,
            creationflags=_NO_WINDOW)
    except FileNotFoundError:
        return False, "gh не найден в PATH"
    except subprocess.TimeoutExpired:
        return False, "gh не ответил за %d с" % GH_TIMEOUT
    except OSError as exc:
        return False, str(exc)
    if res.returncode != 0:
        reason = _first_line(res.stderr) or _first_line(res.stdout)
        return False, reason or ("gh вернул код %d" % res.returncode)
    return True, ""


# ─────────────────────────────────────── состояние PR: что с ним на самом деле

def pr_state(pr: dict[str, Any]) -> str:
    """Состояние PR словами GitHub: `OPEN` / `MERGED` / `CLOSED`.

    ⚠️ Нет поля `state` — считаем открытым: `gh` его всегда отдаёт, а в
    тестах подставных данных его может не быть.
    """
    return str(pr.get("state") or PR_OPEN).upper()


def state_label(state: str) -> str:
    """Состояние PR словами для окна: «открыт» / «слито» / «закрыт»."""
    value = str(state or "").upper()
    if value == PR_MERGED:
        return "слито"
    if value == PR_CLOSED:
        return "закрыт"
    if value == PR_OPEN:
        return "открыт"
    return "—"


def merge_state_of(pr: dict[str, Any]) -> tuple[str, str]:
    """Состояние слияния PR: (подпись словами, причина словами).

    ⚠️ **Читаем состояние PR, а не код возврата `gh`.** Код возврата не
    отличает «зелёное» от «не смог узнать» (родня G274) — потому здесь
    только поля GitHub: `mergeable` (`MERGEABLE` / `CONFLICTING` /
    `UNKNOWN`) и `mergeStateStatus` (`CLEAN` / `DIRTY` / `BLOCKED` /
    `BEHIND` / `DRAFT` / `UNSTABLE` / `UNKNOWN` / `HAS_HOOKS`).

    ⚠️ Пустая причина ⇒ слиянию **ничего не мешает**.
    """
    mergeable = str(pr.get("mergeable") or "").upper()
    status = str(pr.get("mergeStateStatus") or "").upper()
    base = str(pr.get("baseRefName") or "").strip() or "main"
    if mergeable == "CONFLICTING" or status == "DIRTY":
        return ("конфликт",
                "конфликт с `%s` — ветка выросла не от свежей `%s`: перебазируй её" % (base, base))
    if status == "BLOCKED":
        return ("заблокировано",
                "слияние заблокировано правилами репозитория (нужны ревью или аппрувы)")
    if status == "BEHIND":
        return ("отстаёт",
                "ветка отстала от `%s` — перебазируй её на свежую" % base)
    if status == "DRAFT":
        return ("черновик", "PR — черновик: сними флаг, потом можно сливать")
    if status == "UNSTABLE":
        return ("нестабильно", "проверки ещё идут или провалились")
    if mergeable == "UNKNOWN" or status == "UNKNOWN":
        return ("неизвестно",
                "GitHub ещё считает состояние слияния — обнови очередь через минуту")
    if mergeable == "MERGEABLE":
        return ("можно слить", "")
    return ("—", "")


def ci_reason(ci_state: str) -> str:
    """Почему проверки CI не зелёные — словами."""
    if ci_state == CI_RED:
        return "проверки CI красные — сначала почините"
    if ci_state == CI_NONE:
        return "у PR нет проверок CI"
    if ci_state == CI_PENDING:
        return "проверки CI ещё идут"
    return "CI не зелёный — мёржить нельзя"


def check_status(item: dict[str, Any]) -> str:
    """Состояние одной проверки — словами.

    ⚠️ Незавершённая проверка — это **не** «красный»: она ещё идёт или ждёт.
    Иначе окно пугало бы владельца провалом там, где всё идёт нормально.
    """
    status = str(item.get("status") or "").upper()
    conclusion = str(item.get("conclusion") or "").upper()
    if status and status != "COMPLETED":
        return "идёт" if status == "IN_PROGRESS" else "ждёт"
    if conclusion in ("SUCCESS", "NEUTRAL"):
        return "успешно"
    if conclusion == "SKIPPED":
        return "пропущена"
    if conclusion in ("FAILURE", "ERROR", "TIMED_OUT", "CANCELLED",
                      "ACTION_REQUIRED", "STALE"):
        return "провалено"
    return "ждёт"


def checks_of(pr: dict[str, Any]) -> list[dict[str, str]]:
    """Проверки PR: имя и состояние (словами).

    ⚠️ Состояние берётся из **вывода** проверки (`conclusion`), а не из
    кода возврата: код возврата не отличает «позеленела» от «не смог узнать»
    (родня G274).
    """
    out: list[dict[str, str]] = []
    for item in (pr.get("statusCheckRollup") or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or item.get("workflowName") or "").strip()
        if not name:
            continue
        out.append({"name": name, "status": check_status(item)})
    return out


def ci_state_of(checks: list[dict[str, str]]) -> str:
    """Состояние проверок PR: «зелёный» / «красный» / «нет проверок» / «ждёт»."""
    if not checks:
        return CI_NONE
    states = [str(item.get("status") or "") for item in checks]
    if any(state == "провалено" for state in states):
        return CI_RED
    if any(state in ("идёт", "ждёт") for state in states):
        return CI_PENDING
    return CI_GREEN


def prompt_of(body: str) -> tuple[bool, int]:
    """Пометка промта КАРМАНА в теле PR: (есть, номер)."""
    match = PROMPT_MARK.search(str(body or ""))
    if not match:
        return False, 0
    try:
        return True, int(match.group(1))
    except (TypeError, ValueError):
        return False, 0


# ────────────────────────────────────────────── конфликтующие файлы (локально)

def conflict_files(clone: str, base_ref: str, head_sha: str) -> list[str]:
    """Конфликтующие файлы PR — `git merge-tree` в локальном клоне проекта.

    ⚠️ **GitHub список конфликтующих файлов не отдаёт** ⇒ считаем сами там,
    где клон проекта есть на машине. `git merge-tree` **ничего не пишет**:
    он не трогает ни индекс, ни рабочее дерево (только чтение).

    ⚠️ Нет клона, нет нужных коммитов, старая версия git ⇒ пустой список:
    конфликтующие файлы **не выдумываются**, владелец увидит причину
    («конфликт с `main`») и шаги ребейза.
    """
    path = str(clone or "").strip()
    head = str(head_sha or "").strip()
    if not path or not head or not os.path.isdir(path):
        return []
    base = str(base_ref or "").strip() or "main"
    # Локальная копия `main` проекта: сначала `origin/<base>`, потом сам `<base>`.
    for base_ref_full in ("refs/remotes/origin/%s" % base, base):
        cmd = ["git", "-C", path, "merge-tree", "--write-tree", "--name-only",
               base_ref_full, head]
        try:
            res = subprocess.run(
                cmd, capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=MERGE_TREE_TIMEOUT,
                creationflags=_NO_WINDOW)
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
            return []
        if res.returncode not in (0, 1):
            # клона нет, коммита нет, git старый — следующего кандидата тоже нет
            continue
        lines = (res.stdout or "").splitlines()
        if not lines:
            continue
        files: list[str] = []
        for line in lines[1:]:
            line = line.strip()
            if not line:
                break
            files.append(line)
        if files or res.returncode == 0:
            return files
    return []


# ─────────────────────────────────────────────────────── строка очереди (окно)

def readiness(pr: dict[str, Any], checks: list[dict[str, str]],
              ci_state: str) -> tuple[bool, str]:
    """Готов ли PR к мёржу: (готов, причина словами).

    ⚠️ Готовность — это **зелёный CI по выводу проверок** **и** состояние
    слияния без препятствий. Конфликтный PR с зелёным CI готовым **не**
    является (родня G273: у конфликтного PR GitHub не строит merge-ref, и
    «зелёный CI» может быть зелёным по старому ref).
    """
    state = pr_state(pr)
    if state == PR_MERGED:
        return False, "PR уже слит"
    if state == PR_CLOSED:
        return False, "PR закрыт"
    if str(pr.get("isDraft") or "").lower() == "true":
        return False, "PR — черновик: сними флаг, потом можно сливать"
    if ci_state != CI_GREEN or not checks:
        return False, ci_reason(ci_state)
    _label, reason = merge_state_of(pr)
    if reason:
        return False, reason
    return True, ""


def pr_item(project: str, repo: str, pr: dict[str, Any],
            clone: str = "") -> dict[str, Any]:
    """Один PR — строка очереди."""
    checks = checks_of(pr)
    ci_state = ci_state_of(checks)
    ready, reason = readiness(pr, checks, ci_state)
    label, merge_reason = merge_state_of(pr)
    state = pr_state(pr)
    has_prompt, prompt_id = prompt_of(str(pr.get("body") or ""))
    try:
        number = int(pr.get("number") or 0)
    except (TypeError, ValueError):
        number = 0
    files: list[str] = []
    if label == "конфликт":
        files = conflict_files(clone, str(pr.get("baseRefName") or "main"),
                                str(pr.get("headRefOid") or ""))
    return {
        "project": str(project or ""),
        "repo": str(repo or ""),
        "name": repo_name(repo),
        "number": number,
        "title": str(pr.get("title") or ""),
        # состояние PR: открыт / слито / закрыт
        "state": state,
        "state_label": state_label(state),
        # состояние слияния: можно слить / конфликт / заблокировано / …
        "mergeable": str(pr.get("mergeable") or ""),
        "merge_state": label,
        "merge_reason": merge_reason,
        "conflict_files": files,
        "created_at": str(pr.get("createdAt") or ""),
        "merged_at": str(pr.get("mergedAt") or ""),
        "head": str(pr.get("headRefName") or ""),
        "base": str(pr.get("baseRefName") or ""),
        "url": str(pr.get("url") or ""),
        "ci": checks,
        "ci_state": ci_state,
        "has_prompt": has_prompt,
        "prompt_id": prompt_id,
        # Готов к мержу — **зелёный CI по выводу проверок** и состояние
        # слияния без препятствий (конфликт, блокировка, отставание — нет).
        "ready_to_merge": ready,
        "ready_reason": reason,
    }


def _order(item: dict[str, Any]) -> tuple:
    """Порядок очереди: сначала готовые к мержу, потом по дате создания.

    ⚠️ Дата — строка ISO от GitHub, поэтому она сравнивается как текст
    (время всегда в UTC ⇒ лексикографически это тот же хронологический
    порядок).
    """
    return (0 if item.get("ready_to_merge") else 1,
            str(item.get("created_at") or ""),
            str(item.get("project") or ""),
            int(item.get("number") or 0))


def _read_project(project: dict[str, Any],
                  runner: Callable[[str], tuple[bool, list, str]],
                  merged_runner: Callable[[str], tuple[bool, list, str]],
                  ) -> tuple[list[dict[str, Any]], list[dict[str, Any]],
                             dict[str, str] | None]:
    """Один проект круга: (открытые PR, недавно слитые, «не прочитан»)."""
    section = str(project.get("section") or "")
    repo = str(project.get("repo") or "")
    clone = str(project.get("clone") or "")
    if not section or not repo:
        return [], [], {"project": section or "—", "repo": repo or "—",
                        "reason": "в реестре нет раздела или репозитория"}
    try:
        ok, data, reason = runner(repo)
    except Exception as exc:  # noqa: BLE001 — чужой сбой — не наш список
        ok, data, reason = False, [], str(exc)
    if not ok:
        return [], [], {"project": section, "repo": repo,
                        "reason": reason or "репозиторий не прочитан"}
    items: list[dict[str, Any]] = []
    for pr in data:
        items.append(pr_item(section, repo, pr, clone))
    merged: list[dict[str, Any]] = []
    try:
        ok_merged, merged_data, _reason = merged_runner(repo)
    except Exception:  # noqa: BLE001 — «недавно слитые» не ломают очередь
        ok_merged, merged_data = False, []
    if ok_merged:
        for pr in merged_data:
            if pr_state(pr) != PR_MERGED:
                continue
            try:
                number = int(pr.get("number") or 0)
            except (TypeError, ValueError):
                number = 0
            merged.append({
                "project": section,
                "repo": repo,
                "name": repo_name(repo),
                "number": number,
                "title": str(pr.get("title") or ""),
                "state": PR_MERGED,
                "state_label": state_label(PR_MERGED),
                "merged_at": str(pr.get("mergedAt") or ""),
                "head": str(pr.get("headRefName") or ""),
                "url": str(pr.get("url") or ""),
            })
    return items, merged, None


def queue(registry: dict[str, Any],
          runner: Callable[[str], tuple[bool, list, str]] | None = None,
          merged_runner: Callable[[str], tuple[bool, list, str]] | None = None,
          ) -> dict[str, Any]:
    """Очередь открытых PR круга + недавно слитые.

    `runner` — та функция, что зовёт `gh` (открытые PR), `merged_runner` —
    недавно слитые. Их подменяют в тестах (сети в тестах быть не должно).
    Значение по умолчанию — **текущие** функции (берутся в момент вызова, а
    не при загрузке модуля): иначе подмена `gh` в тестах не действовала бы.

    ⚠️ Проекты читаются **параллельно**: `gh` ходит в сеть, а мост обслуживает
    окно построчно — ждать восемь вызовов подряд нельзя.
    """
    runner = runner or run_gh
    merged_runner = merged_runner or run_gh_merged
    items: list[dict[str, Any]] = []
    merged: list[dict[str, Any]] = []
    unreadable: list[dict[str, str]] = []
    projects = [p for p in (registry.get("projects") or []) if isinstance(p, dict)]
    if len(projects) > 1:
        with ThreadPoolExecutor(max_workers=PARALLEL_PROJECTS) as pool:
            futures = [pool.submit(_read_project, project, runner, merged_runner)
                       for project in projects]
            results = [future.result() for future in futures]
    else:
        results = [_read_project(project, runner, merged_runner)
                   for project in projects]
    for project_items, project_merged, problem in results:
        items.extend(project_items)
        merged.extend(project_merged)
        if problem:
            unreadable.append(problem)
    items.sort(key=_order)
    merged.sort(key=lambda item: (str(item.get("merged_at") or ""), int(item.get("number") or 0)),
                reverse=True)
    merged = merged[:MERGED_TOTAL_LIMIT]
    ready = sum(1 for item in items if item.get("ready_to_merge"))
    return {
        "items": items,
        "merged": merged,
        "unreadable": unreadable,
        "total": len(items),
        "ready": ready,
        "notes": _notes(items, unreadable),
    }


def _notes(items: list[dict[str, Any]], unreadable: list[dict[str, str]]) -> list[str]:
    """Пояснения словами: что не прочитано и что нашлось."""
    out: list[str] = []
    for record in unreadable:
        text = "%s: репозиторий не прочитан (%s)" % (
            record.get("project") or "—", record.get("reason") or "причина неизвестна")
        if text not in out:
            out.append(text)
    if not items and not unreadable:
        out.append("Открытых PR в круге нет")
    return out


# ─────────────────────────────────────────────── слияние PR (решение владельца)

def _pr_info(repo: str, number: int, pr: dict[str, Any] | None = None) -> dict[str, Any]:
    """Сведения о PR — для ответа моста (что именно сливали)."""
    data = pr if isinstance(pr, dict) else {}
    return {
        "repo": repo_owner_repo(repo),
        "number": int(number or 0),
        "title": str(data.get("title") or ""),
        "url": pr_url(repo, number),
    }


def merge_failure_reason(text: str, base: str = "main") -> str:
    """Ошибка `gh pr merge` — словами для владельца.

    ⚠️ Сырая строка GitHub («Pull request … is not mergeable: the merge commit
    cannot be cleanly created») владельцу ничего не говорит. Переводим её в
    причину, по которой он может действовать; исходный текст GitHub при этом
    не теряется — он возвращается отдельным полем `detail`.
    """
    raw = (text or "").strip()
    low = raw.lower()
    base = str(base or "main").strip() or "main"
    if "not mergeable" in low or "cannot be cleanly created" in low:
        return ("конфликт с `%s` — перебазируй ветку на свежую `%s`" % (base, base))
    if "protected branch" in low or "not allowed" in low or "required" in low:
        return "слияние запрещено правилами репозитория (нужны ревью или аппрувы)"
    if "head branch was modified" in low:
        return "ветка уехала вперёд — обнови PR и повтори"
    if "no commits between" in low:
        return "в ветке нет коммитов относительно базовой ветки"
    if not raw:
        return "GitHub не слил PR — причину он не назвал"
    return "GitHub не слил: %s" % raw[:200]


def _clone_of(registry: dict[str, Any], repo: str) -> str:
    """Локальный клон проекта из реестра (пусто — клона на машине нет)."""
    target = repo_owner_repo(repo).strip().lower()
    for project in (registry.get("projects") or []):
        if not isinstance(project, dict):
            continue
        current = repo_owner_repo(str(project.get("repo") or "")).strip().lower()
        if current == target:
            return str(project.get("clone") or "")
    return ""


def _merged_before(merged_runner: Callable[[str], tuple[bool, list, str]],
                   repo: str, number: int) -> bool:
    """Слит ли уже этот PR — по списку недавно слитых.

    ⚠️ Ответ GitHub на «не открыт» без разбора сливается с ответом «уже
    слит» ⇒ владелец видит отказ там, где PR уже в `main`.
    """
    try:
        ok, data, _reason = merged_runner(repo)
    except Exception:  # noqa: BLE001 — «не смог узнать» — это не «не слит»
        return False
    if not ok:
        return False
    for item in (data or []):
        if not isinstance(item, dict):
            continue
        try:
            item_number = int(item.get("number") or 0)
        except (TypeError, ValueError):
            item_number = 0
        if item_number == number and pr_state(item) == PR_MERGED:
            return True
    return False


def merge(repo: str, number: int, registry: dict[str, Any],
          runner: Callable[[str], tuple[bool, list, str]] | None = None,
          merger: Callable[[str, int], tuple[bool, str]] | None = None,
          merged_runner: Callable[[str], tuple[bool, list, str]] | None = None,
          ) -> dict[str, Any]:
    """Слить PR круга — по кнопке владельца.

    Возвращает `{"ok": bool, "merged": bool, "error": str, "pr": {...}}`.

    ⚠️ **Проверки до мержа** (каждая отказывает с честной причиной):

    1. репозиторий обязан быть **из круга** (реестр — единственный источник);
    2. PR обязан быть **открытым** (слитый — «уже слит»);
    3. все проверки CI обязаны быть **зелёными** (без проверок зелёным
       считать нечего);
    4. состояние слияния обязано быть **без препятствий** (конфликт,
       блокировка правилами, отставание от базовой ветки — не мёржим).

    ⚠️ `runner` — чтение GitHub (тот же `gh pr list`, что у очереди), а
    `merger` — сам мёрж (`gh pr merge --squash`). Их подменяют в тестах:
    сети в тестах быть не должно, а мёржить в тестах нельзя **тем более**.
    """
    runner = runner or run_gh
    merger = merger or run_gh_merge
    merged_runner = merged_runner or run_gh_merged
    target = repo_owner_repo(repo)
    try:
        num = int(number or 0)
    except (TypeError, ValueError):
        num = 0
    if not target or num <= 0:
        return {"ok": False, "merged": False,
                "error": "не указан репозиторий или номер PR", "pr": {}}
    if not repo_in_circle(target, registry):
        return {"ok": False, "merged": False,
                "error": "репозиторий %s не из круга — мёржить нельзя" % target,
                "pr": {}}

    try:
        ok, data, reason = runner(target)
    except Exception as exc:  # noqa: BLE001 — чужой сбой — не наш отказ
        ok, data, reason = False, [], str(exc)
    if not ok:
        return {"ok": False, "merged": False,
                "error": reason or "репозиторий не прочитан",
                "pr": _pr_info(target, num)}

    pr: dict[str, Any] | None = None
    for item in (data or []):
        if not isinstance(item, dict):
            continue
        try:
            item_number = int(item.get("number") or 0)
        except (TypeError, ValueError):
            item_number = 0
        if item_number == num:
            pr = item
            break
    if pr is None:
        # PR нет среди открытых ⇒ либо его нет, либо он уже слит. Различаем
        # по списку недавно слитых: «уже слито» — не то же самое, что
        # «не открыт» (промт КАРМАНА #392).
        if _merged_before(merged_runner, target, num):
            return {"ok": False, "merged": False,
                    "error": "PR #%d в %s уже слит" % (num, target),
                    "pr": _pr_info(target, num)}
        return {"ok": False, "merged": False,
                "error": "PR #%d в %s не открыт" % (num, target),
                "pr": _pr_info(target, num)}

    checks = checks_of(pr)
    ci_state = ci_state_of(checks)
    if ci_state != CI_GREEN or not checks:
        return {"ok": False, "merged": False,
                "error": "проверки CI не зелёные (%s) — мёржить нельзя" % ci_state,
                "pr": _pr_info(target, num, pr)}

    ready, why = readiness(pr, checks, ci_state)
    if not ready:
        out: dict[str, Any] = {"ok": False, "merged": False,
                               "error": why or "PR не готов к мёржу",
                               "pr": _pr_info(target, num, pr)}
        if merge_state_of(pr)[0] == "конфликт":
            out["conflict_files"] = conflict_files(
                _clone_of(registry, target),
                str(pr.get("baseRefName") or "main"),
                str(pr.get("headRefOid") or ""))
        return out

    ok, reason = merger(target, num)
    if not ok:
        base = str(pr.get("baseRefName") or "main")
        return {"ok": False, "merged": False,
                "error": merge_failure_reason(reason, base),
                "detail": str(reason or ""),
                "pr": _pr_info(target, num, pr)}
    return {"ok": True, "merged": True, "error": "",
            "pr": _pr_info(target, num, pr)}
