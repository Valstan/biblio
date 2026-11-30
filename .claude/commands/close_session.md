---
description: Закрыть сессию biblio — сохранить состояние в SESSION_HANDOFF и запушить всё через PR-flow
---

# /close_session — финализация сессии biblio

Цель: оставить pointer «куда шли» в `docs/SESSION_HANDOFF.md` и убедиться, что **всё на
`origin`**, brain не тронут.

## Когда вызывать / НЕ вызывать

- ✅ В конце сессии; перед пересадкой на другую машину; после значимого куска.
- ❌ После короткой консультации без правок — просто скажи, что состояние чистое.

## Шаг 1. Контекст

```bash
git branch --show-current; git status --short; git log --oneline -10; gh pr list --state open
```

## Шаг 2. Незакоммиченная работа → через PR-flow (НЕ в `master` напрямую)

Ветка `feat/ fix/ chore/ docs/` → коммит → `git push -u origin <ветка>` →
`gh pr create` → `gh pr merge --squash --delete-branch`. CI-гейтов в biblio пока нет.

## Шаг 3. Шеринг находки в brain (условный, pool #009)

Переносимый инсайт? → `mailbox/to-brain/YYYY-MM-DD-slug.md` (`kind`, при необходимости
`compliance`, `urgency`) **в этом репо**. ❌ Никогда не писать в `../brain_matrica/`.
Канала у Мозга пока нет — письма копятся здесь, это норма. Тишина = тоже норма.

## Шаг 4. Записать `docs/SESSION_HANDOFF.md`

Абсолютные даты: **Статус**, **Сделано**, **Следующий шаг**, **Открытые вопросы владельцу**.

Запись — **стикером** (мало, по делу): хроника уходит в `git log`, в письмо Мозгу и в
`docs/PENDING_FOLLOWUPS.md` / `docs/GOTCHAS.md`, а здесь остаётся «что сделано, что
дальше, что нужно от владельца» (мандат Мозга от 30.11, D-265).

## Шаг 4а. Перенос пришёл только заголовком

Если в новую сессию доехал только заголовок «ПАСПОРТ НИТКИ (перенос сессии):» —
**тело паспорта не потеряно, потерялась доставка** (живой случай 30.11: cmd.exe
режет позиционный аргумент по первому переводу строки). Восстанови паспорт и
продолжи нитку:

```bash
python tools/minimax-project-areas/thread_passport.py --list      # нитки на диске
python tools/minimax-project-areas/thread_passport.py --latest    # последняя
python tools/minimax-project-areas/thread_passport.py biblio::fix/thread-passport-delivery
```

Инструмент лежит **в дереве репозитория** ⇒ работает без раскатки.

## Шаг 5. Закоммитить handoff через docs-PR

```bash
git checkout -b docs/handoff-<slug>
git add docs/SESSION_HANDOFF.md
git commit -m "docs: handoff — <резюме>"
git push -u origin docs/handoff-<slug>
gh pr create ... ; gh pr merge --squash --delete-branch
git checkout master && git pull --ff-only
```

## Шаг 6. Сверка боевого места (после мержа — обязательно)

```bash
python tools/minimax-project-areas/minigen_rollout.py --check   # только чтение
```

Правка, слитая в master, живёт на боевой машине **только после раскатки**, а
раскатка — по слову владельца (постулат 3). Сверка говорит, отстаёт ли место:
если отстаёт — **скажи владельцу** и не считай работу сделанной на машине
(живой случай 30.11: правка доставки паспорта была слита, но не раскатана, и
дефект повторился дважды).

## Шаг 7. Sync-гейт

```bash
git status --short                  # пусто
git rev-parse HEAD @{u}             # совпадают
cd ../brain_matrica && git status --short && cd -   # чисто
```

## Что НЕ делать

- ❌ `git push origin master` напрямую; `--force` / `reset --hard` по `master`.
- ❌ Писать/коммитить в `../brain_matrica/`.
- ❌ Оставлять незапушенные ветки/коммиты или висящий `git stash`.
