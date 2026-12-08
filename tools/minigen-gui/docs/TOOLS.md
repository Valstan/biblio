# Каталог команд моста «МиниГена»

> ⚠️ **Переписан 08.12.2026** (рефакторинг основной версии). Прежний каталог
> описывал **80 инструментов** встроенной нейросети — она вырезана. Теперь
> здесь 19 команд ядра, и только они.
>
> Кто и как зовёт: окно — через IPC `minigen:call`, фоновый режим — напрямую
> по stdin/stdout. Протокол: JSON-lines, одна строка JSON на запрос и на ответ.

## Форма ответа

```json
{"id": "1", "ok": true,  "data": {...}}
{"id": "1", "ok": false, "error": "текст ошибки"}
```

⚠️ Команда, которая **упала**, — это `ok: false`, а не «успешный» ответ с
пустым содержимым. Иначе окно показало бы нули и молчало о поломке.

## Команды

### Состояние

| команда | аргументы | отдаёт |
|---|---|---|
| `state.snapshot` | — | `{at, areas[], daemons, config_error, journal_path, areas_root, daemon_dir, version, errors[], owner}` |
| `program.version` | — | `{commit, installed_at, source, installed, running_from}` |

### Демоны

| команда | аргументы | отдаёт |
|---|---|---|
| `daemons.status` | — | `{daemons[], alive_count, total, checked_at, supervisor}` |
| `daemons.start` | `{name?}` | результат подъёма (без `name` — все) |
| `daemons.stop` | `{name?}` | результат остановки |
| `daemons.restart` | `{name?}` | результат перезапуска |

⚠️ Имена демонов: «лечащий», «сетевой сторож», «сторож сессий» (из
`bridge/minigen_daemons.py::DAEMONS`).

### Области и аккаунты

| команда | аргументы | отдаёт |
|---|---|---|
| `areas.list` | — | `{areas: [{slug, title, folder, karman, autoheal, dir, running, exists, account, facts, driver}]}` |
| `areas.points` | `{slugs?, force?}` | `{points: {slug → очки}, pending[], at, cache}` |

⚠️ `areas.points` ходит **в сеть** (панель вендора). Без `force` берётся кэш
(минута). `pending` — области, по которым ответ ещё не пришёл.

### Решения владельца

| команда | аргументы | отдаёт |
|---|---|---|
| `areas.relogin` | `{slug}` | `{ok, code, why, log, area, slug, source, seamless, restart_needed}` |
| `questions.list` | — | `{questions: [{id, title, text, options[], state, answer, answered_at}], note?}` |
| `questions.answer` | `{id, answer}` | `{ok, question, error}` |

⚠️ `areas.relogin` — это **решение владельца**, не автоматика: автоматической
ротацией занимается лайт-версия. Ответ на вопрос обязан быть **ровно одним**
из вариантов, иначе мост откажет, а файл вопросов не тронет.

### Режим обслуживания (полная ↔ лайт)

| команда | аргументы | отдаёт |
|---|---|---|
| `owner.status` | — | `{owner, pid, alive, since_ms, note, profile, service, lite_installed, lite_daemon_running, lite_window_running, lite_processes[]}` |
| `owner.switch` | `{owner: "lite"\|"full"}` | `{ok, why, status}` |

### Журнал и разбор ошибок

| команда | аргументы | отдаёт |
|---|---|---|
| `journal.read` | `{limit?, contains?, tag?, since?}` | `{lines: [{ts, text}], path}` |
| `journal.report` | `{days?, limit?}` | `{at, days, events_total, by_reason{}, by_kind{}, events[], tail[], path}` |
| `errors.list` | — | `{errors: [...]}` — свои критические ошибки программы |

### Служебное

| команда | аргументы | отдаёт |
|---|---|---|
| `settings.get` | — | текущие настройки |
| `settings.set` | `{settings: {...}}` или сами ключи | настройки после записи |
| `app.open_folder` | `{path}` | `{ok, path}` |

⚠️ `settings.set` пишет **только известные ключи**, а чужие ключи в этом же
файле **сохраняет** (в нём раскатка держит `codeRepo`, а ядро читает `model` и
`modelEffort`).

## Что стало недоступно

Каталога инструментов встроенной нейросети больше нет: команд `chat.*`,
`agents.*`, `genes.*`, `code.*`, `clone.*`, `copy.*`, `db.*`, `tick.*`,
`prompts.*`, `baskets.*`, `review.*`, `fleet.*`, `day.*`, `karman.*`,
`council.*`, `repos.*`, `files.*`, `treat.*`, `sessions.*`, `network.*`,
`stats.*`, `machine.*`, `map.*`, `lineage.*`, `model.*`, `update.*`,
`ingest.*`, `present.*`, `reports.*`, `install.*` — **нет**. Причина по
каждому семейству — в [`REFRACTORING.md`](REFRACTORING.md).
