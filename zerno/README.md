# zerno — реестр и пакеты локальных сетей ЗЕРНО

Дом реестра моделей семейства ЗЕРНО (вердикт совета 01.01.2027). Проект-источник `Valstan/sarafan` учит и экспортирует модели; здесь — спецификация пакета, реестр версий и сухие пакеты. Сырой корпус и PII сюда не кладутся; веса — только как Release assets после canary и решения владельца (сейчас **не опубликованы**).

## Что здесь

- [`SPEC.md`](SPEC.md) — формат пакета и реестра.
- [`registry.json`](registry.json) — реестр моделей (источник — `neural_nets/catalog.json` Сарафана, снимок `4b9d867`).
- [`packages/zernosp/1.0.0/`](packages/zernosp/1.0.0/) — сухой пакет ZernoSP: `manifest.json`, `MODEL_CARD.md`, `dataset_manifest.json`, `WEIGHTS.md`; весов нет.
- [`templates/`](templates/) — шаблоны manifest / MODEL_CARD / dataset manifest.
- [`verify.py`](verify.py) — проверка пакета (структура, sha256/размер весов, если файл дан) и согласованности реестра.
- [`test_zerno_package.py`](test_zerno_package.py) — приёмка (в CI).

## Проверить сухой пакет

```bash
python zerno/verify.py zerno/packages/zernosp/1.0.0
python zerno/verify.py --registry zerno/registry.json
```

Если веса получены с боевой машины Сарафана (в git не кладутся):

```bash
python zerno/verify.py zerno/packages/zernosp/1.0.0 --weights <путь к model.zrn>
```

## Как обновлять

1. Сарафан поднимает версию в своём `neural_nets/catalog.json` (semver) и присылает письмо/ссылку на PR.
2. Здесь — новый неизменяемый каталог `packages/<id>/<version>/` (старые не перезаписываются), `registry.json` указывает на текущую версию.
3. Веса — отдельным Release asset с sha256; публикация — после canary и слова владельца. Сырой корпус — никогда.

## Границы

- Не заменяет `neural_nets/catalog.json` Сарафана: это его каталог-источник, здесь — витрина для других проектов.
- Не хранит сырые данные и не публикует веса по умолчанию.
- Не является «центром» и не заводит новых ролей (вердикт 01.01.2027).
