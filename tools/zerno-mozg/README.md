# Зерно-Мозг — read-only поиск по памяти Мозга и git-корпусу

MVP по вердикту совета 01.01.2027: **индекс — локальный кэш, git — источник правды**, наружу один инструмент `zerno_search` с `path:line`, дословной цитатой и честной свежестью. Записи в память нет, LLM нет; эмбеддинги — опциональный гибридный слой (см. ниже).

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

`zerno_search(query, k=1..5, scope=repo|path-prefix, mode=auto|fts|hybrid|semantic)` → до 5 попаданий `path:line — цитата`, в конце строка `index: repo@HEAD; built ...; fresh|STALE|dirty` и, если режим не FTS, `mode=...`. Пусто — явное `НЕ НАЙДЕНО`. Индекс пересобирается при смене `HEAD`; если пересборка не удалась — старый индекс с пометкой `STALE`. При ошибке/пустом FTS-ответе — grep-fallback (`mode=grep-fallback`), аварийный путь остаётся `brain_find.py`/grep.

## Эмбеддинги (опционально)

FTS5 ищет по словам, эмбеддинги — по смыслу. Модель — `intfloat/multilingual-e5-small` (MIT), int8 ONNX:

- `model_qint8_avx512_vnni.onnx` — 118 346 824 Б (~113 МБ), `tokenizer.json` — 17 082 730 Б; вектор 384 числа, вход до 512 токенов;
- качается один раз в `%LOCALAPPDATA%\zerno-mozg\models\multilingual-e5-small` (на Linux — `~/.local/share/zerno-mozg/models/...`), не в git; размеры и sha256 — в `models.json`;
- зависимости: `python -m pip install -r tools/zerno-mozg/requirements-embeddings.txt` (`onnxruntime`, `numpy`, `tokenizers`);
- векторы лежат в sidecar `index.vectors.sqlite` рядом с индексом, ключ — sha256 текста чанка; пересборка FTS-индекса не пересчитывает неизменённые чанки;
- на PC79 (i3-12100, AVX2) int8-модель работает; сборка 55 328 уникальных чанков заняла ~14 минут, кэш векторов — 118 МБ; повторный `embed` докачивает только новые чанки.

```bash
python tools/zerno-mozg/zerno_cli.py embed --download   # скачать модель и посчитать векторы
python tools/zerno-mozg/zerno_cli.py search "..." --mode hybrid
```

Режимы: `auto` (по умолчанию) — `hybrid`, если векторы для модели есть, иначе FTS; `fts` — только FTS5; `hybrid` — FTS + эмбеддинги (RRF по путям); `semantic` — только эмбеддинги. Если модели/векторов нет, `auto` молча остаётся на FTS, явные `hybrid`/`semantic` дают `mode=fts-fallback` и ошибку.

## Свежесть и границы

- Индекс строится по **отслеживаемым** файлам (`git ls-files`, `.md`/`.txt`), исходный текст в нём хранится как есть; для поиска — нормализованные основы слов (лёгкий стеммер, `ё` → `е`).
- `dirty` — в рабочем дереве есть незакоммиченные правки отслеживаемых файлов; индекс при этом не пересобирается до смены `HEAD`.
- Индекс — кэш: удалили/побили → `build`. Векторы — отдельный кэш `index.vectors.sqlite`; их можно удалить и пересобрать `embed` без пересборки FTS. В git не коммитятся; ACL — владелец (внутри текст `mailboxes/`).
- Никакой записи: инструмент только читает. `propose_write`/`fetch`/`neighbors`/`ask` в MVP не выставляются.

## Ранжирование

FTS5 (`unicode61`) + BM25; сверху небольшие веса: `99-verdict.md` ×1.5, `AGENTS.md`/`POSTULATES`/`DECISIONS`/`SESSION_HANDOFF`/`TICKLER` ×1.3, `adr/` ×1.3, `cross-project-ideas/` ×1.2, `projects/*.md` ×1.15, `/archive/` ×0.5, `mailboxes/` ×0.35. Совпадение термина в заголовке файла — +20 % за термин. Внутри выбранного файла показывается чанк с наибольшим покрытием запроса (потом — по BM25). Это эвристика первого пилота, а не догма: веса собраны в `_path_weight`.

В `hybrid` берётся FTS top-20; для каждого пути считается лучший semantic-score, ранжирование — RRF `1/(60+fts_rank) + 0.3/(60+sem_rank)`, для пересечения путей цитата берётся из семантически лучшего чанка. Это даёт +3,3 п.п. к строгому пути и +6,7 п.п. к строгой строке на gold (см. ниже). Тонкая настройка — env `ZERNO_MOZG_HYBRID_FTS_LIMIT`, `ZERNO_MOZG_HYBRID_BOOST`, `ZERNO_MOZG_HYBRID_SEM_CHUNK`.

## Замеры 02.01.2027 (PC79, `brain_matrica`)

Корпус: 64 497 чанков (55 328 уникальных текстов); FTS-индекс 68,3 МБ; модель 113 МБ; кэш векторов 118 МБ; полная сборка FTS ~17 с, первая сборка векторов ~14 мин. Золотой набор — 30 вопросов по реальным ниткам/решениям владельца (см. `gold/`); вопросы могут иметь несколько равноправных ответов. Ссылки на строки в `questions.jsonl` обновлены после правок документов Мозга 02.01 (PR #1199).

| Метрика | FTS | semantic | hybrid (auto) |
|---|---|---|---|
| recall@5 по пути (любой равноправный ответ) | **96,7 %** | 66,7 % | **96,7 %** |
| recall@5 по пути (только первый эталон) | 76,7 % | 53,3 % | **80,0 %** |
| recall@5 по строке (любой / первый) | 66,7 % / 43,3 % | 46,7 % / 33,3 % | **70,0 % / 50,0 %** |
| Дословная цитата (совпадает со строкой файла) | **100 %** | **100 %** | **100 %** |
| p50 / p95 ответа | 122 / 152 мс | 111 / 147 мс | 154 / 215 мс |
| Средний ответ | 1 327 симв. ≈ 332 токена | 1 453 ≈ 364 | 1 434 ≈ 359 |
| Экономия токенов против baseline | **98,8 %** | 98,7 % | 98,7 % |
| Схема инструмента | 926 символов | 926 | 926 |

Baseline: `brain_find.py --body` + чтение файла целиком — 108 932 символа ≈ 27 233 токена; path-hit 43,3 %, p50 740 мс. Baseline — модель текущего пути (поиск по индексам + чтение файла целиком), не замер живого агента.

**Как читать:** строгий recall по пути (первый эталон) вырос с 76,7 % у FTS до **80,0 %** у гибрида — планка 0,8 достигнута; с учётом равноправных ответов — 96,7 %. Строгая строка остаётся низкой (50 %): эмбеддинги помогают выбрать файл и чанк, но не гарантируют конкретную строку — это следующий кандидат на реранкер/дальнейшую настройку. Гибрид не заменяет FTS: `mode=fts` остаётся быстрым и дешёвым, `auto` включает гибрид только при полном кэше векторов. Настройка велась на том же gold-наборе, поэтому это пилот, а не независимая оценка.


## Файлы

- `zerno_mozg.py` — ядро: чанки, индекс, FTS-поиск, свежесть, grep-fallback, выбор режима.
- `zerno_embed.py` — e5-small ONNX, скачивание/проверка модели, sidecar-векторы, semantic/hybrid-поиск.
- `models.json` — модель, лицензия, ревизия, URL/размеры/sha256 файлов.
- `requirements-embeddings.txt` — зависимости эмбеддингов (опционально).
- `zerno_mcp.py` — MCP stdio-сервер (JSON-RPC 2.0, один инструмент).
- `mcp_setup.py` — конфиг MCP для DSH / MiniMax Code / Claude Code / Cursor / Codex / OpenCode / Gemini CLI.
- `zerno_cli.py` — `build | search | status | embed | serve`.
- `eval_gold.py` — замер на золотом наборе и baseline.
- `test_zerno_mozg.py` — приёмка (в гейте `tools-gate`).
- `gold/` — вопросы, резолвер, результаты замера.

## Ограничения первого пилота

- Пересборка индекса полная (не инкрементальная по `git diff`); на `brain_matrica` укладывается в ~17 с. Векторы пересчитываются только для новых/изменённых текстов, но первая сборка на CPU — минуты.
- Стеммер лёгкий, без словаря: часть морфологии и синонимов теряется — это видно по `line@5`. Эмбеддинги частично закрывают семантику, но требуют ~230 МБ на диске (модель + кэш векторов) и ~минуты на первую сборку.
- `mailboxes/` в индексе есть, но с весом 0.35: это переписка, а не курируемое знание.
- MCP-клиент DSH запускает временный пробный процесс перед рабочим — сервер обязан корректно отвечать на `initialize`/`tools/list` без сборки индекса (так и сделано: сборка ленивая, на первом `tools/call`).
