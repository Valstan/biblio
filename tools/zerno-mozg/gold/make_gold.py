#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Resolve gold-set needles to path:line and write gold/questions.jsonl.

Gold set = 30 real questions from the owner/Mozg threads of 2026-12-31..2027-01-01
(handoff, TICKLER, DECISIONS, council verdict). Each question may have several
legitimate answers: every expected entry is a corpus file plus a needle, and the
script resolves the needle to an exact line. Run it after corpus edits:
  python tools/zerno-mozg/gold/make_gold.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import zerno_mozg as zm

WS = zm.default_workspace()
REPO = WS / "brain_matrica"

QUESTIONS = [
    {"id": "q01", "question": "Что решили на совете по семейству «Зерно» 01.01.2027?", "expected": [{"path": "docs/council/2027-01-01-zerno-family/99-verdict.md", "needle": "Не строить «центр нейросетей»"}]},
    {"id": "q02", "question": "Где живёт код Зерно-Мозга и что он делает?", "expected": [{"path": "docs/plans/brain-librarian-mcp.md", "needle": "biblio/tools/zerno-mozg"}, {"path": "docs/council/2027-01-01-zerno-family/99-verdict.md", "needle": "инструмент в `biblio/tools/zerno-mozg/`"}]},
    {"id": "q03", "question": "Что известно про «Зерно ДС»?", "expected": [{"path": "docs/council/2027-01-01-zerno-family/00-brief.md", "needle": "Зерно ДС"}, {"path": "docs/council/2027-01-01-zerno-family/99-verdict.md", "needle": "«Зерно ДС»:** что это"}, {"path": "docs/SESSION_HANDOFF.md", "needle": "Зерно — «Зерно ДС»"}]},
    {"id": "q04", "question": "Кто из проектов использует TokenHarbor?", "expected": [{"path": "cross-project-ideas/reference/R61.md", "needle": "Потребители (01.01.2027)"}, {"path": "cross-project-ideas/ideas/488-quota-window-and-occupancy-are-two-clocks-of-a-key-pool.md", "needle": "| MatricaRMZ | ⛔ | 2027-01-01 | не использует TokenHarbor"}, {"path": "cross-project-ideas/ideas/488-quota-window-and-occupancy-are-two-clocks-of-a-key-pool.md", "needle": "| SARAFAN (setka) | ⛔ | 2027-01-01 | не использует TokenHarbor"}]},
    {"id": "q05", "question": "Как устроено окно квоты TokenHarbor?", "expected": [{"path": "cross-project-ideas/reference/R61.md", "needle": "Два времени:"}, {"path": "cross-project-ideas/ideas/488-quota-window-and-occupancy-are-two-clocks-of-a-key-pool.md", "needle": "Окно квоты вендора"}]},
    {"id": "q06", "question": "Что за формат zernosp/1 и что внутри модели?", "expected": [{"path": "cross-project-ideas/reference/R62.md", "needle": "Формат `zernosp/1`"}]},
    {"id": "q07", "question": "Какие замеры у ZernoSP на 31.12.2026?", "expected": [{"path": "cross-project-ideas/reference/R62.md", "needle": "Замеры активной ZernoSP"}]},
    {"id": "q08", "question": "Какие новые грабли нашлись у ЗЕРНО 31.12?", "expected": [{"path": "cross-project-ideas/reference/R62.md", "needle": "Грабли:"}, {"path": "cross-project-ideas/GOTCHAS.md", "needle": "| [G833](gotchas/G833.md)"}]},
    {"id": "q09", "question": "Почему нельзя писать в чужой репозиторий напрямую?", "expected": [{"path": "AGENTS.md", "needle": "Чужой репо — read-only локально"}, {"path": "adr/0014-write-to-a-foreign-repo-on-request-remotely.md", "needle": "Запись в чужой репозиторий — по заявке и только удалённо"}, {"path": "adr/0007-direct-tactical-reads-curated-knowledge.md", "needle": "локальная копия чужого репозитория только читаема"}]},
    {"id": "q10", "question": "Что значит «одно намерение = одна запись»?", "expected": [{"path": "adr/0014-write-to-a-foreign-repo-on-request-remotely.md", "needle": "Одно намерение = одна запись"}]},
    {"id": "q11", "question": "Что решили по единому списку тем Сарафана (D-282)?", "expected": [{"path": "docs/DECISIONS.md", "needle": "| D-282 |"}]},
    {"id": "q12", "question": "Что такое трек B Матрицы РМЗ (D-281)?", "expected": [{"path": "docs/DECISIONS.md", "needle": "| D-281 |"}, {"path": "docs/SESSION_HANDOFF.md", "needle": "Матрица РМЗ — трек B (D-281)"}, {"path": "projects/MatricaRMZ.md", "needle": "трек B возобновлён решением владельца"}]},
    {"id": "q13", "question": "Что с PR #361 Интера?", "expected": [{"path": "projects/trener.md", "needle": "PR #361"}, {"path": "docs/SESSION_HANDOFF.md", "needle": "PR #361 всё ещё"}]},
    {"id": "q14", "question": "Какой потолок одновременных агентов на машине?", "expected": [{"path": "docs/POSTULATES.md", "needle": "Ныне потолок машины — 10"}]},
    {"id": "q15", "question": "Что такое «необратимый хвост вне рабочего дерева»?", "expected": [{"path": "docs/POSTULATES.md", "needle": "Необратимый хвост вне рабочего дерева"}]},
    {"id": "q16", "question": "Что такое ночная смена?", "expected": [{"path": "AGENTS.md", "needle": "Ночная смена (30.11"}, {"path": "docs/NIGHT_MODE.md", "needle": "Ночная смена — круглосуточное программирование"}]},
    {"id": "q17", "question": "Какой WORKSPACE_ROOT у PC79?", "expected": [{"path": "docs/machines/PC79.md", "needle": "WORKSPACE_ROOT"}]},
    {"id": "q18", "question": "Где живёт дом утилит (D-048)?", "expected": [{"path": "AGENTS.md", "needle": "desktop-утилиты владельца живут в репо"}, {"path": "projects/biblio.md", "needle": "Дом утилит по [D-048]"}, {"path": "tools/README.md", "needle": "дом desktop-утилит —"}]},
    {"id": "q19", "question": "Как устроен почтовый канал brain и проектов?", "expected": [{"path": "adr/0001-brain-projects-mailboxes.md", "needle": "схема стала **асимметричной**"}, {"path": "adr/0001-brain-projects-mailboxes.md", "needle": "Async-обмен через файловые «почтовые ящики»"}]},
    {"id": "q20", "question": "Что такое TICKLER и как он читается?", "expected": [{"path": "docs/TICKLER.md", "needle": "Структурированный «будильник»"}]},
    {"id": "q21", "question": "Почему мандат D-190 у Казанской ждёт клика владельца?", "expected": [{"path": "docs/TICKLER.md", "needle": "Казанская, мандат D-190"}]},
    {"id": "q22", "question": "Что решили по VK-ключам Сарафана за Q4?", "expected": [{"path": "docs/TICKLER.md", "needle": "три активных без вызовов 90д"}, {"path": "projects/setka.md", "needle": "Q4, VK-шлюз"}, {"path": "docs/map/owner.md", "needle": "Сарафан — VK-ключи шлюза"}]},
    {"id": "q23", "question": "Какая машина выбрана для продолжения Зерна?", "expected": [{"path": "docs/DECISIONS.md", "needle": "| D-285 |"}, {"path": "docs/council/2027-01-01-zerno-family/99-verdict.md", "needle": "01.01 вечером владелец выбрал PC79"}]},
    {"id": "q24", "question": "Когда следующий квартальный самоосмотр Гоньбы?", "expected": [{"path": "projects/GONBA.md", "needle": "Квартальный самоосмотр #036"}]},
    {"id": "q25", "question": "Что такое PR-only flow и какие гейты перед мержем?", "expected": [{"path": "AGENTS.md", "needle": "PR-only flow"}, {"path": "adr/0002-pr-only-flow-no-direct-push.md", "needle": "все CI-checks / локальные гейты"}]},
    {"id": "q26", "question": "Что решили по потолку живых агентов (D-272)?", "expected": [{"path": "docs/DECISIONS.md", "needle": "| D-272 |"}]},
    {"id": "q27", "question": "Что известно про ZernoR и его метрику?", "expected": [{"path": "cross-project-ideas/reference/R62.md", "needle": "**ZernoR** — рейтинг, эксперимент"}, {"path": "docs/council/2027-01-01-zerno-family/99-verdict.md", "needle": "ZernoR — экспериментальная карточка"}]},
    {"id": "q28", "question": "Какие три слоя предложены по Зерну?", "expected": [{"path": "docs/council/2027-01-01-zerno-family/00-brief.md", "needle": "Не один «центр всего», а **три слоя**"}, {"path": "docs/council/2027-01-01-zerno-family/99-verdict.md", "needle": "### 1.1. Слои и владение"}]},
    {"id": "q29", "question": "Почему устаревший постулат не удаляют?", "expected": [{"path": "docs/POSTULATES.md", "needle": "16. [**Устаревший постулат не удаляется"}]},
    {"id": "q30", "question": "Где и как искать по индексам памяти Мозга?", "expected": [{"path": "adr/0013-memory-layout-index-plus-chunk-files.md", "needle": "python .claude/scripts/brain_find.py"}, {"path": "AGENTS.md", "needle": "brain_find.py"}]},
]


def main() -> int:
    out = []
    missing = []
    for q in QUESTIONS:
        expected = []
        for item in q["expected"]:
            path = item["path"]
            needle = item["needle"]
            fpath = REPO / path
            if not fpath.is_file():
                missing.append("%s: файла нет: %s" % (q["id"], path))
                continue
            text = fpath.read_text(encoding="utf-8", errors="replace")
            idx = text.find(needle)
            if idx < 0:
                missing.append("%s: не найден маркер %r в %s" % (q["id"], needle, path))
                continue
            line = text.count("\n", 0, idx) + 1
            expected.append({"path": path, "line": line})
        out.append({"id": q["id"], "question": q["question"], "expected": expected})
    target = HERE / "questions.jsonl"
    target.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in out) + "\n", encoding="utf-8")
    print("gold: %d questions -> %s" % (len(out), target))
    if missing:
        print("MISSING:")
        for item in missing:
            print("  " + item)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
