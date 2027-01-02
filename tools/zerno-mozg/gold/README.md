# Gold-set Зерно-Мозга

30 вопросов, сформулированных по реальным ниткам и решениям владельца 31.12.2026–01.01.2027 (handoff, TICKLER, DECISIONS, вердикт совета). Владелец может дополнить набор дословными вопросами из своих сессий.

- `make_gold.py` — исходник вопросов + маркеры ответов; резолвит маркер в `path:line` и пишет `questions.jsonl`. Запускать после правок корпуса.
- `questions.jsonl` — вопросы и эталоны: `expected` — список равноправных ответов (вопрос может иметь несколько законных источников; первый — основной).
- `eval_gold.py` — замер: recall@5 по пути и строке (любой / первый эталон), доля дословных цитат, символы/токены, p50/p95, baseline `brain_find.py --body` + чтение файла целиком; `--mode fts|semantic|hybrid|auto`.
- `results.jsonl` — прогон на `brain_matrica` 01.01.2027 (FTS, с baseline). Замеры 02.01.2027 с эмбеддингами — в таблице README (FTS / semantic / hybrid).

Запуск:

```bash
python tools/zerno-mozg/gold/make_gold.py
python tools/zerno-mozg/eval_gold.py --out tools/zerno-mozg/gold/results.jsonl
```

Важно: эталон — не «единственно верный файл», а множество законных ответов; строгий срез (только первый эталон) печатается отдельно как `recall_primary_*`.
