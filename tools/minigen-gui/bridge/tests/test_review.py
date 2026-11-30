"""Тесты очереди «На проверку»: сбор открытых PR круга (мост → окно).

Запуск:  python -m pytest bridge/tests/test_review.py -q

Проверяем то, что владелец увидит во вкладке «На проверку»:

- **зелёный PR** (все проверки успешны) — готов к мержу;
- **красный PR** (проверка провалена) — не готов;
- **PR без проверок** — не готов («нет проверок»): зелёным считать нечего;
- **PR с пометкой промта КАРМАНА** — номер промта виден;
- **недоступный репозиторий не роняет список**: проект помечается «не
  прочитан» с причиной, а остальные проекты в списке остаются;
- **только чтение**: команда не пишет в GitHub (никаких `merge`/`close`).

⚠️ **Сети в тестах нет**: вызов `gh` подменяется через `unittest.mock.patch`
функции `minigen_review.run_gh` — сам `gh` не запускается никогда.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_review as review  # noqa: E402


def _pr(number=1, title="Задача", mergeable="MERGEABLE", checks=None,
        body="", created="2026-11-20T10:00:00Z"):
    """PR в том виде, как его отдаёт `gh pr list --json`."""
    return {
        "number": number,
        "title": title,
        "mergeable": mergeable,
        "statusCheckRollup": checks if checks is not None else [],
        "body": body,
        "createdAt": created,
        "headRefName": "feat/branch",
    }


def _check(name="gate", status="COMPLETED", conclusion="SUCCESS"):
    """Проверка CI в том виде, как её отдаёт GitHub."""
    return {"__typename": "CheckRun", "name": name, "status": status,
            "conclusion": conclusion, "workflowName": "CI"}


def _registry(*projects):
    """Реестр круга с проектами."""
    return {"cap": 6, "projects": list(projects)}


def test_green_red_and_without_checks():
    """Зелёный PR готов, красный и без проверок — нет."""
    registry = _registry({"section": "trener", "repo": "Valstan/trener"})
    answer = {
        "Valstan/trener": [
            _pr(number=1, title="Зелёный", checks=[_check("gate")]),
            _pr(number=2, title="Красный",
                checks=[_check("gate", conclusion="FAILURE")]),
            _pr(number=3, title="Без проверок", checks=[]),
        ],
    }

    def fake_run_gh(repo):
        return True, answer.get(repo, []), ""

    with patch.object(review, "run_gh", side_effect=fake_run_gh):
        out = review.queue(registry)

    by_number = {item["number"]: item for item in out["items"]}
    assert out["total"] == 3
    assert by_number[1]["ci_state"] == "зелёный"
    assert by_number[1]["ready_to_merge"] is True
    assert by_number[1]["ci"] == [{"name": "gate", "status": "успешно"}]
    assert by_number[2]["ci_state"] == "красный"
    assert by_number[2]["ready_to_merge"] is False
    assert by_number[2]["ci"][0]["status"] == "провалено"
    assert by_number[3]["ci_state"] == "нет проверок"
    assert by_number[3]["ready_to_merge"] is False, "без проверок зелёным не считаем"


def test_prompt_mark_in_body():
    """Пометка «Промт КАРМАНА #N» в теле PR — видна."""
    registry = _registry({"section": "memory", "repo": "Valstan/memory"})
    answer = {
        "Valstan/memory": [
            _pr(number=7, body="Промт КАРМАНА #205 — доделать отчёт"),
            _pr(number=8, body="обычный PR без пометки"),
        ],
    }

    def fake_run_gh(repo):
        return True, answer.get(repo, []), ""

    with patch.object(review, "run_gh", side_effect=fake_run_gh):
        out = review.queue(registry)

    by_number = {item["number"]: item for item in out["items"]}
    assert by_number[7]["has_prompt"] is True
    assert by_number[7]["prompt_id"] == 205
    assert by_number[8]["has_prompt"] is False
    assert by_number[8]["prompt_id"] == 0


def test_unreadable_repo_does_not_break_the_list():
    """Недоступный репозиторий — «не прочитан» с причиной, список цел."""
    registry = _registry(
        {"section": "trener", "repo": "Valstan/trener"},
        {"section": "memory", "repo": "Valstan/memory"},
    )

    def fake_run_gh(repo):
        if repo == "Valstan/memory":
            return False, [], "сеть недоступна"
        return True, [_pr(number=1)], ""

    with patch.object(review, "run_gh", side_effect=fake_run_gh):
        out = review.queue(registry)

    assert out["total"] == 1, "сломанный проект не должен ронять остальные"
    assert out["items"][0]["project"] == "trener"
    assert out["unreadable"] == [
        {"project": "memory", "repo": "Valstan/memory", "reason": "сеть недоступна"}
    ]
    assert any("не прочитан" in note for note in out["notes"])


def test_broken_runner_does_not_break_the_list():
    """Даже сорванный вызов `gh` не роняет очередь."""
    registry = _registry({"section": "trener", "repo": "Valstan/trener"})

    def boom(repo):
        raise RuntimeError("gh упал")

    with patch.object(review, "run_gh", side_effect=boom):
        out = review.queue(registry)

    assert out["items"] == []
    assert out["unreadable"][0]["reason"] == "gh упал"


def test_order_ready_first_then_by_date():
    """Сначала готовые к мержу, внутри — по дате создания."""
    registry = _registry({"section": "trener", "repo": "Valstan/trener"})
    answer = {
        "Valstan/trener": [
            _pr(number=1, checks=[_check("gate", conclusion="FAILURE")],
                created="2026-11-01T00:00:00Z"),
            _pr(number=2, checks=[_check("gate")],
                created="2026-11-20T00:00:00Z"),
            _pr(number=3, checks=[_check("gate")],
                created="2026-11-10T00:00:00Z"),
        ],
    }

    def fake_run_gh(repo):
        return True, answer.get(repo, []), ""

    with patch.object(review, "run_gh", side_effect=fake_run_gh):
        out = review.queue(registry)

    numbers = [item["number"] for item in out["items"]]
    assert numbers == [3, 2, 1], "готовые сверху, внутри — по дате"


def test_repo_name_is_tail_of_repo():
    """Имя репозитория — часть после слэша (`Valstan/trener` → `trener`)."""
    assert review.repo_name("Valstan/trener") == "trener"
    assert review.repo_name("Valstan/KazanskayaMalmyzh") == "KazanskayaMalmyzh"
    assert review.repo_name("trener") == "trener"
    assert review.repo_name("") == ""


def test_pending_check_is_not_red():
    """Идущая проверка — это «ждёт», а не «красный»."""
    checks = review.checks_of(_pr(checks=[_check("gate", status="IN_PROGRESS",
                                                conclusion="")]))
    assert checks[0]["status"] == "идёт"
    assert review.ci_state_of(checks) == "ждёт"
    item = review.pr_item("trener", "Valstan/trener",
                           _pr(checks=[_check("gate", status="IN_PROGRESS",
                                             conclusion="")]))
    assert item["ready_to_merge"] is False


def test_empty_registry_gives_empty_queue():
    """Пустой реестр — пустая очередь и честное пояснение."""
    out = review.queue({"projects": []})
    assert out["items"] == []
    assert out["total"] == 0
    assert out["ready"] == 0
    assert out["notes"], "о пустой очереди сказано словами"
