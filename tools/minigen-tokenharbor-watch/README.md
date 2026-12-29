# minigen-tokenharbor-watch

Сторож TokenHarbor для DeepSeek Harness (DSH). Host-плагин ловит остановки сессий по лимитам TokenHarbor, берёт из КАРМАНа аккаунт с неисчерпанным лимитом и меняет ключ в том провайдере DSH, который работал в упавшем ходе; затем отправляет в сессию «продолжай».

- **Исходник-эталон:** этот каталог в `biblio`.
- **Боевая копия:** `C:\Users\valstan\bin\minigen-dsh-tokenharbor`.
- **В профиле DSH `desktop`** подключён как `@local/minigen-tokenharbor-watch` (symlink/junction из `node_modules/@local/minigen-tokenharbor-watch`).
- **Подробности поведения** — [docs/DETAIL.md](docs/DETAIL.md).

## Что внутри

| Файл | Назначение |
|---|---|
| `index.js` | Host-плагин: следит за `turn/end`, классифицирует ошибки, ротирует ключ провайдера, будит сессию |
| `cordis.patch.yml` | Вставка плагина в композицию DSH |
| `package.json` | Имя `@local/minigen-tokenharbor-watch`, версия, точка входа |
| `docs/DETAIL.md` | Подробное описание: пул провайдеров, ошибки, API КАРМАНа, настройки, ограничения |
| `test-watcher.mjs` | Тесты на моках: `node test-watcher.mjs` |
| `tray/minigen_dsh_watch_tray.ps1` | Трей-индикатор состояния (Windows PowerShell + WinForms) |
| `tray/minigen_dsh_watch_tray.vbs` | Запуск трея без окна консоли |
| `tray/minigen_dsh_watch_status.vbs` | Ярлык «показать статус» |
| `tray/minigen_dsh_watch.py` | Текстовый статус сторожа (state + хвост лога) |

## Как работает

1. На `turn/end` обычной сессии DSH сторож определяет, какой провайдер работал в упавшем ходе.
2. Недельный лимит (`exhausted`) или невалидный ключ (`401/403`) — старый ключ докладывается в КАРМАН, из каталога берётся аккаунт с неисчерпанным лимитом (сначала «холодный» ≥ 2 часов, не занятый ни одним провайдером DSH по `key_hash`), проверяется остаток у вендора, ключ пишется в credential `apiKeyEnv` этого провайдера.
3. Частотный лимит (`rate_limited`) free-моделей фактически общий (как минимум по IP): по умолчанию сторож ждёт `retry-after` и продолжает с тем же ключом, не меняя аккаунт. `rotateOnRateLimit: true` возвращает перебор аккаунтов (самый старый по `used_at` с неисчерпанным лимитом).
4. «Продолжай» отправляется только после подтверждённой записи ключа в credential (или после ожидания частотного лимита). Без подходящего аккаунта сессии не продлеваются.

## Тесты

```powershell
cd C:\Users\valstan\bin\minigen-dsh-tokenharbor
node test-watcher.mjs
```

Тесты не требуют DSH и КАРМАНа: HTTP, credential-сервис, сессии и вендор TokenHarbor замоканы.

## Раскатка

1. Скопировать `index.js`, `package.json`, `cordis.patch.yml`, `icon.svg`, `locale/`, `docs/` в `C:\Users\valstan\bin\minigen-dsh-tokenharbor` (боевая копия).
2. Перезагрузить плагин без рестарта DSH: `plugin_manager set_plugin include:minigen-tokenharbor-watch enabled=false`, затем `enabled=true`.
3. Трей-скрипты из `tray/` скопировать в `C:\Users\valstan\bin\` (там их ждут ярлыки автозапуска). `.ps1` с кириллицей должен быть **UTF-8 с BOM** — Windows PowerShell 5.1 без BOM ломает парсер.

## Зависимости КАРМАНа

Плагину нужны машинные ручки TokenHarbor в КАРМАНе:

- `GET /api/tokenharbor/keys/catalog` — аккаунты пула с остатком, занятостью, проектом и `key_hash` (без открытых ключей);
- `GET /api/tokenharbor/keys/available` — выдача ключа; параметры `min_idle_minutes`, `exclude`, `current_account_id`;
- `POST /api/tokenharbor/keys/report` — доклад по `key` или `account_id`; исходы `exhausted`, `invalid`, `released`, `rate_limited`.

Реализовано в Karman PR #575 и #576 (28.12.2026). Авторизация — токен комнаты с правом записи из `~/.brain_matrica/secrets.env` (`KARMAN_API_URL`, `SECRETS_TOKEN`).

## Настройки

Основные — в `cordis.patch.yml` или через `config` плагина:

- `consumer` — имя потребителя в КАРМАНе (по умолчанию `MiniGen-DSH`);
- `minIdleMinutes` — сколько минут аккаунт должен «остывать» (120);
- `rotateOnRateLimit` — менять ли аккаунт на частотном лимите (по умолчанию `false` — ждать `retry-after`);
- `singleSession` — одновременно продолжать только одну сессию (по умолчанию `true`);
- `unavailableSkipMs` — сколько пропускать аккаунт с «No active plan» / выключенными free-моделями (по умолчанию 30 минут);
- `resumeExistingOnStart` — подхватывать сессии, остановленные до запуска плагина (да);
- `secretsEnvPath`, `karmanUrl`, `statePath`, `logPath` — пути и переопределения.

Состояние: `C:\Users\valstan\.minigen\dsh-tokenharbor-watch.json` (версия 2, `providers`; без ключей — только хэши и id аккаунтов).
Лог: `C:\Users\valstan\.minigen\dsh-tokenharbor-watch.log`.

## История

- **23–24.12.2026** — v1.0: один глобальный ключ `TOKENHARBOR_API_KEY`, подмена по ошибке `free_tier_limit_reached`, «продолжай».
- **28.12.2026** — v1.2–1.4: постоянный пул провайдеров, определение провайдера по ходу, каталог КАРМАНа, классификация ошибок, режим ожидания `retry-after` на частотный лимит (по умолчанию), «No active plan» не сжигает лимит.
- **29.12.2026** — v1.5.1: `singleSession` — одновременно продолжается только одна сессия; провайдеры, удалённые из настроек DSH, забываются в state; сессии на удалённом провайдере переключаются на единственный оставшийся через `selectModel`.
