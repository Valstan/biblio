# SPEC — пакет модели ЗЕРНО (biblio/zerno)

**Статус:** первый вариант; ZernoSP 1.0.0 опубликован (веса — Release asset `zernosp-1.0.0`, 02.01.2027). Источник решения — [вердикт совета 01.01.2027](../../brain_matrica/docs/council/2027-01-01-zerno-family/99-verdict.md) и [R62/R63](../../brain_matrica/cross-project-ideas/reference/R62.md).

## Владение

- **Проект-источник** (`Valstan/sarafan`) учит модель, ведёт свой `neural_nets/catalog.json` и экспортирует веса.
- **`biblio/zerno/`** хранит спецификацию, реестр, сухие пакеты и Release assets (после решения владельца).
- **`brain_matrica`** держит правила, опыт и ссылки (R62/R63, идеи, грабли).
- Чужие репозитории — read-only; сырой корпус и PII в публичный `biblio` не попадают.

## Состав пакета

`packages/<id>/<version>/` (версия — semver, каталог неизменяем):

> У ZernoSP 1.0.0 опубликованы веса и метаданные; `golden_test.json` и `install` пока отсутствуют (следующий шаг), поэтому пакет не считается полностью приёмочным. `verify` это не блокирует.

| Файл | Обязателен | Что внутри |
|---|---|---|
| `manifest.json` | да | машиночитаемое описание пакета (ниже) |
| `MODEL_CARD.md` | да | назначение, модель, обучение, оценка, ограничения, происхождение, развёртывание |
| `dataset_manifest.json` | да | источники, период, фильтры, объёмы, сплиты, классы, признаки; без сырых данных |
| `model.<ext>` | для опубликованного пакета | веса; в git не кладутся — Release asset |
| `golden_test.json` | рекомендуется для опубликованного пакета | вход/ожидаемый выход/допуск; у ZernoSP 1.0.0 пока отсутствует — следующий шаг |
| `WEIGHTS.md` | для сухого прогона | где взять веса, sha256/размер, что публиковать нельзя |

## manifest.json — поля

| Поле | Что значит |
|---|---|
| `schema` | версия схемы манифеста (сейчас 1) |
| `package_status` | `dry-run` (весов нет) или `published` |
| `id`, `name`, `version` | идентификатор, имя, semver |
| `format` | формат весов (например `zernosp/1`) |
| `status` | `prod` / `experimental` |
| `purpose` | одной строкой, что делает сеть |
| `source` | репо, коммит, PR, `catalog`, `card`, `paths` исходников |
| `weights` | `file`, `bytes`, `sha256`, `snapshot_at`, `published`, `storage`, `note` |
| `runtime` | python, inference/training, env-переменные, deploy_env |
| `eval` | holdout, метрики, замер, оговорки |
| `artifacts` | ссылки на `model_card`, `dataset_manifest`, веса, golden-тест, install |
| `publication` | `weights`, `raw_data`, `canary` |
| `created_at`, `updated_at` | даты ISO |

## MODEL_CARD.md — обязательные разделы

`Назначение` · `Модель` · `Обучение` · `Оценка` · `Ограничения` · `Происхождение` · `Развёртывание`. В «Ограничениях» — где не применять, ложные срабатывания, срок годности, что сеть не умеет.

## dataset_manifest.json — поля

`sources` (имя, вид, заметка) · `period` · `filters` · `volumes` · `splits` · `classes` · `feature_space` · `raw_data_included` (всегда `false`) · `pii` · `publication`.

## Веса и данные

- В git **не** кладутся; `model_sha256`/`model_bytes` — снимок на дату (у ZernoSP живая модель обновляется онлайн-хуком и переобучением, sha256 справочный).
- Публикация — GitHub Release asset после canary и решения владельца; для ZernoSP 1.0.0 canary не проводился, но владелец 02.01.2027 разрешил открытую публикацию (опасно ценных данных нет), веса — `zernosp-1.0.0/model.zrn`; проверены формат, размер и sha256; сырой корпус ВК/ПДн — никогда.
- `verify` проверяет sha256 и размер локального файла; для опубликованного пакета без локального файла — предупреждение (sha256 не сверен).

## Версии и неизменяемость

- Версия — semver: major — формат/архитектура/контракт, minor — признаки/метки/гиперпараметры/обучение, patch — доки/тесты.
- Старый каталог `packages/<id>/<version>/` не перезаписывается; новая версия — новый каталог, `registry.json` указывает на текущую.
- Реестр: `registry.json` (машиночитаемо) + эта спецификация; источник версий — `neural_nets/catalog.json` Сарафана.

## Проверка

```bash
python zerno/verify.py zerno/packages/zernosp/1.0.0
python zerno/verify.py --registry zerno/registry.json
python zerno/verify.py zerno/packages/zernosp/1.0.0 --weights <путь к model.zrn>
```

`verify` не запускает инференс и не заменяет golden-тест (он — следующий шаг).

## Установка (пока вручную)

1. Взять пакет и веса (Release asset / боевая машина Сарафана), проверить `verify --weights`.
2. Положить модель по пути, который читает код проекта (`ZERNE_MODEL_PATH`), не в git.
3. Включить env из `manifest.runtime.deploy_env`, перезапустить задачи, пройти health/smoke из `MODEL_CARD.md`.
4. Откат — переменной окружения или возвратом `model.zrn.bak`.

## Обновление

Сарафан поднимает версию в своём каталоге и присылает письмо/PR → здесь новый каталог пакета и запись в `registry.json` → `verify` и CI → письмо Мозгу, чтобы R62/R63 не отставали.
