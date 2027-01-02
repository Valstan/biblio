# Зерно-Мозг — read-only поиск по памяти Мозга и git-корпусу

MVP по вердикту совета 01.01.2027: **индекс — локальный кэш, git — источник правды**, наружу один инструмент `zerno_search` с `path:line`, дословной цитатой и честной свежестью. Записи в память нет, LLM нет, эмбеддингов нет (до замера).

## Быстрый старт

```bash
python tools/zerno-mozg/zerno_cli.py build
python tools/zerno-mozg/zerno_cli.py search "почему нельзя писать в чужой репозиторий"
python tools/zerno-mozg/zerno_cli.py status
python tools/zerno-mozg/zerno_cli.py serve      # MCP stdio
```

По умолчанию: workspace — родительская папка клона `biblio` (там же лежит `brain_matrica`), индекс — `%LOCALAPPDATA%\zerno-mozg\index.sqlite` (на Linux `~/.local/share/zerno-mozg/index.sqlite`), репо — `brain_matrica`. Переопределяется:

- `--workspace <WORKSPACE_ROOT>`, `--repos brain_matrica=../brain_matrica,other=../other`;
- env `ZERNO_MOZG_WORKSPACE`, `ZERNO_MOZG_REPOS`, `ZERNO_MOZG_INDEX`, `ZERNO_MOZG_HOME`, `ZERNO_MOZG_CONFIG`;
- `config.json` рядом с индексом: `{"repos": {"brain_matrica": "../brain_matrica"}}`.

## MCP — DSH, MiniMax Code и другие харнессы

MCP stdio — стандарт: сервер один, различается только место конфига. На машине с клонами `biblio` и `brain_matrica` рядом:

```bash
python tools/zerno-mozg/mcp_setup.py --harness dsh --write          # профиль DSH: ~/.dsh/profiles/desktop
python tools/zerno-mozg/mcp_setup.py --harness minimax --target <проект> --write  # <проект>/.mcp.json
```

| Харнесс | Команда | Куда пишет |
|---|---|---|
| DSH | `--harness dsh --write` | `~/.dsh/profiles/desktop/cordis.patch.yml` (insert `mcp-server-zerno`) |
| MiniMax Code | `--harness minimax --target <проект> --write` | `<проект>/.mcp.json` (проектный MCP из рабочей папки сессии) |
| Claude Code | `--harness claude --target <проект> --write` | `<проект>/.mcp.json` |
| Cursor | `--harness cursor --target <проект> --write` | `<проект>/.cursor/mcp.json` |
| Codex | `--harness codex --write` | `~/.codex/config.toml` (`[mcp_servers.zerno]`) |
| OpenCode | `--harness opencode --target <проект> --write` | `<проект>/opencode.json` |
| Gemini CLI | `--harness gemini --write` | `~/.gemini/settings.json` |

Без `--write` скрипт только печатает конфиг. Он сам берёт путь к Python и клонам; на другой машине достаточно клонов `biblio` + `brain_matrica` рядом и повторить команду. Сервер работает без `cwd` (workspace определяется от `zerno_mcp.py`), поэтому одна и та же запись годится для любого харнесса; `ZERNO_MOZG_WORKSPACE` можно переопределить. В DSH инструмент виден как `mcp__zerno__zerno_search`.

`zerno_search(query, k=1..5, scope=repo|path-prefix)` → до 5 попаданий `path:line — цитата`, в конце строка `index: repo@HEAD; built ...; fresh|STALE|dirty`. Пусто — явное `НЕ НАЙДЕНО`. Индекс пересобирается при смене `HEAD`; если пересборка не удалась — старый индекс с пометкой `STALE`. При ошибке/пустом FTS-ответе — grep-fallback (`mode=grep-fallback`), аварийный путь остаётся `brain_find.py`/grep.

## Свежесть и границы

- Индекс строится по **отслеживаемым** файлам (`git ls-files`, `.md`/`.txt`), исходный текст в нём хранится как есть; для поиска — нормализованные основы слов (лёгкий стеммер, `ё` → `е`).
- `dirty` — в рабочем дереве есть незакоммиченные правки отслеживаемых файлов; индекс при этом не пересобирается до смены `HEAD`.
- Индекс — кэш: удалили/побили → `build`. В git не коммитится; ACL — владелец (внутри текст `mailboxes/`).
- Никакой записи: инструмент только читает. `propose_write`/`fetch`/`neighbors`/`ask` в MVP не выставляются.

## Ранжирование

FTS5 (`unicode61`) + BM25; сверху небольшие веса: `99-verdict.md` ×1.5, `AGENTS.md`/`POSTULATES`/`DECISIONS`/`SESSION_HANDOFF`/`TICKLER` ×1.3, `adr/` ×1.3, `cross-project-ideas/` ×1.2, `projects/*.md` ×1.15, `/archive/` ×0.5, `mailboxes/` ×0.35. Совпадение термина в заголовке файла — +20 % за термин. Внутри выбранного файла показывается чанк с наибольшим покрытием запроса (потом — по BM25). Это эвристика первого пилота, а не догма: веса собраны в `_path_weight`.

## Замеры 01.01.2027 (PC79, `brain_matrica`)

Корпус: 3 522 файла, 64 489 чанков; индекс 63,4 МБ; полная сборка ~17 с. Золотой набор — 30 вопросов по реальным ниткам/решениям владельца (см. `gold/`); вопросы могут иметь несколько равноправных ответов.

| Метрика | Значение |
|---|---|
| recall@5 по пути (любой равноправный ответ) | **96,7 %** |
| recall@5 по пути (только первый эталон) | 73,3 % |
| recall@5 по строке (любой / первый) | 66,7 % / 40,0 % |
| Дословная цитата (совпадает со строкой файла) | **100 %** |
| p50 / p95 ответа | 131 / 221 мс |
| Средний ответ | 1 315 символов ≈ 329 токенов (оценка `chars/4`) |
| Baseline: `brain_find.py --body` + чтение файла целиком | 108 687 символов ≈ 27 172 токена; path-hit 43,3 % |
| Экономия токенов против baseline | **98,8 %** |
| Схема инструмента | 629 символов |

**Как читать:** строгий recall (первый эталон) 73,3 % — ниже планки 0,8 из вердикта; с учётом равноправных ответов — 96,7 %. Если нужна точность «именно тот файл/строка», следующий флаг по вердикту — эмбеддинги (`sqlite-vec`) и/или реранкер по top-20; FTS-слой уже даёт экономию 98,8 % и p95 ~0,2 с. Baseline — модель текущего пути (поиск по индексам + чтение файла целиком), не замер живого агента.

## Файлы

- `zerno_mozg.py` — ядро: чанки, индекс, FTS-поиск, свежесть, grep-fallback.
- `zerno_mcp.py` — MCP stdio-сервер (JSON-RPC 2.0, один инструмент).
- `mcp_setup.py` — конфиг MCP для DSH / MiniMax Code / Claude Code / Cursor / Codex / OpenCode / Gemini CLI.
- `zerno_cli.py` — `build | search | status | serve`.
- `eval_gold.py` — замер на золотом наборе и baseline.
- `test_zerno_mozg.py` — приёмка (в гейте `tools-gate`).
- `gold/` — вопросы, резолвер, результаты замера.

## Ограничения первого пилота

- Пересборка индекса полная (не инкрементальная по `git diff`); на `brain_matrica` укладывается в ~17 с.
- Стеммер лёгкий, без словаря: часть морфологии и синонимов теряется — это видно по `line@5`.
- `mailboxes/` в индексе есть, но с весом 0.35: это переписка, а не курируемое знание.
- MCP-клиент DSH запускает временный пробный процесс перед рабочим — сервер обязан корректно отвечать на `initialize`/`tools/list` без сборки индекса (так и сделано: сборка ленивая, на первом `tools/call`).
