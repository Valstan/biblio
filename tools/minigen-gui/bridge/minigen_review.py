"""Очередь открытых PR круга — только чтение (вкладка «На проверку»).

Заказ владельца (30.11): вкладка «На проверку» — сколько готовых PR ждут
решения. Круг флота готовит PR по промтам КАРМАНА, а **решение о мерже и
выкладке — за владельцем**: поэтому здесь нет ни кнопки «слить», ни кнопки
«закрыть».

Что модуль делает:

- берёт состав круга из **реестра** (`fleet.json` в репозитории Мозга) —
  единственный источник (§16.4): свой список проектов здесь не заводится;
- по каждому проекту спрашивает GitHub **только чтением**:
  `gh pr list --repo <owner/name> --state open --json ...`;
- разбирает ответ: проверки CI, состояние проверок, пометка промта КАРМАНА
  в теле PR.

⚠️ **Только чтение.** Здесь нет ни `gh pr merge`, ни `gh pr close`, ни
деплоя: команда отвечает на вопрос «что уже готово», а решение принимает
человек.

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
from typing import Any, Callable

#: Поля PR, которые нужны окну. Больше не просим: лишние поля — лишний
#: ответ от GitHub.
PR_FIELDS = "number,title,mergeable,statusCheckRollup,body,createdAt,headRefName"

#: Сколько ждём `gh` (секунды). `gh` ходит в сеть — ждать вечно нельзя.
GH_TIMEOUT = 60

#: Пометка промта КАРМАНА в теле PR: «Промт КАРМАНА #205».
PROMPT_MARK = re.compile(r"Промт\s+КАРМАНА\s*#\s*(\d+)", re.IGNORECASE)

#: Состояния проверок — словами (окно не знает словарь GitHub).
CI_GREEN = "зелёный"
CI_RED = "красный"
CI_NONE = "нет проверок"
CI_PENDING = "ждёт"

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


def run_gh(repo: str) -> tuple[bool, list[dict[str, Any]], str]:
    """Открытые PR репозитория: (получилось, список PR, причина).

    Только чтение и без интерактива: команда завершается сама, а ошибка
    возвращается причиной — молчаливый пустой список хуже явной ошибки.
    """
    target = repo_owner_repo(repo)
    if not target:
        return False, [], "в реестре нет репозитория"
    cmd = ["gh", "pr", "list", "--repo", target, "--state", "open",
           "--json", PR_FIELDS]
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
    """Проверки PR: имя и состояние (словами)."""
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


def pr_item(project: str, repo: str, pr: dict[str, Any]) -> dict[str, Any]:
    """Один PR — строка очереди."""
    checks = checks_of(pr)
    ci_state = ci_state_of(checks)
    has_prompt, prompt_id = prompt_of(str(pr.get("body") or ""))
    try:
        number = int(pr.get("number") or 0)
    except (TypeError, ValueError):
        number = 0
    return {
        "project": str(project or ""),
        "repo": str(repo or ""),
        "name": repo_name(repo),
        "number": number,
        "title": str(pr.get("title") or ""),
        "mergeable": str(pr.get("mergeable") or ""),
        "created_at": str(pr.get("createdAt") or ""),
        "head": str(pr.get("headRefName") or ""),
        "ci": checks,
        "ci_state": ci_state,
        "has_prompt": has_prompt,
        "prompt_id": prompt_id,
        # Готов к мержу — **зелёный** CI и есть хоть одна проверка: без
        # проверок «зелёным» считать нечего.
        "ready_to_merge": ci_state == CI_GREEN and bool(checks),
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


def queue(registry: dict[str, Any],
          runner: Callable[[str], tuple[bool, list, str]] | None = None) -> dict[str, Any]:
    """Очередь открытых PR круга.

    `runner` — та функция, что зовёт `gh`: её подменяют в тестах (сети в
    тестах быть не должно). Значение по умолчанию — **текущая** `run_gh`
    (берётся в момент вызова, а не при загрузке модуля): иначе подмена
    `gh` в тестах не действовала бы.
    """
    runner = runner or run_gh
    items: list[dict[str, Any]] = []
    unreadable: list[dict[str, str]] = []
    projects = [p for p in (registry.get("projects") or []) if isinstance(p, dict)]
    for project in projects:
        section = str(project.get("section") or "")
        repo = str(project.get("repo") or "")
        if not section or not repo:
            unreadable.append({
                "project": section or "—",
                "repo": repo or "—",
                "reason": "в реестре нет раздела или репозитория",
            })
            continue
        try:
            ok, data, reason = runner(repo)
        except Exception as exc:  # noqa: BLE001 — чужой сбой — не наш список
            ok, data, reason = False, [], str(exc)
        if not ok:
            unreadable.append({"project": section, "repo": repo,
                               "reason": reason or "репозиторий не прочитан"})
            continue
        for pr in data:
            items.append(pr_item(section, repo, pr))
    items.sort(key=_order)
    ready = sum(1 for item in items if item.get("ready_to_merge"))
    return {
        "items": items,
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
