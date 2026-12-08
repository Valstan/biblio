"""Сбор состояния «МиниГена» — слой 2, единый источник правды.

⚠️ **Ядро после рефакторинга (заказ владельца 08.12.2026).** Модуль оставлен
только ради пяти вещей, без которых основная версия не может выполнить свою
роль:

1. **запуск/останов демонов** — конфигурация и список демонов;
2. **индикация состояния входа/аккаунта/очков** — `local_account()`,
   `account_facts()` (в `minigen_accounts.py`);
3. **журнал обслуживания и разбор ошибок** — `read_journal()`,
   `classify_reason()`;
4. **решения владельца по аккаунтам** — область видна и её можно переключить;
5. **настройки** — что программа помнит о себе.

Всё остальное (сеть, статистика, активность областей, режимы запуска агентов,
реестр агентов на GitHub) **убрано**: либо это не ядро, либо это дублирует
лайт-версию. Что и почему — в отчёте рефакторинга.

Правила модуля:

- **ничего не чинит**: модуль только читает и собирает. Действия — в
  `minigen_bridge.py`, и вызывают те же функции демонов;
- **боевой код — один**: модули демонов подключаются из живой папки
  (`C:\\Users\\valstan\\bin`), а не из копии в репозитории. Копия в
  репозитории — эталон, из неё раскатывают (`minigen_rollout.py`);
- **сеть не дёргается без надобности**: очки и состояние вендора — по
  кнопке и по кэшу с TTL, список областей собирается только по диску.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
# Эталон демонов в репозитории: tools/minimax-project-areas.
# ⚠️ 23.11: тут была ошибка, и её нашла встроенная нейросеть (PR #72).
# Ошибка была не в «сколько parent'ов», а в том, что папка не была указана:
# `HERE.parent.parent` — это `tools/`, а нужен `tools/minimax-project-areas`.
REPO_TOOLS = HERE.parent.parent / "minimax-project-areas"
# Корень репозитория: `tools/minigen-gui/bridge` → `tools/minigen-gui` → `tools`
# → корень. Нужен, чтобы окно, запущенное из дерева (разработка), показывало
# коммит рабочего дерева, а не «неизвестна».
REPO = HERE.parent.parent.parent
LIVE_BIN = Path(os.environ.get("MINIGEN_BIN", r"C:\Users\valstan\bin"))
AREAS_ROOT = Path(os.environ.get("MINIMAX_AREAS_ROOT",
                                  str(Path.home() / ".minimax-areas")))
GUI_HOME = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
SETTINGS_FILE = GUI_HOME / "settings.json"

#: Настройки программы.
#:
#: ⚠️ **Ключи, которые читает кто-то ещё, из этого списка нельзя убирать:**
#: - `model` и `modelEffort` читает ядро (`minigen_core.model_preferences`) —
#:   это выбор модели области, и он действует без окна;
#: - `codeRepo` пишет раскатка (`minigen_rollout.py`) — это путь к исходникам.
DEFAULT_SETTINGS: dict[str, Any] = {
    # как часто окно перечитывает состояние, мс
    "refreshMs": 5000,
    # сколько строк журнала показывать в экране «Журнал»
    "journalTail": 200,
    # поднимать ли демонов, если их не жилёт (демонов держит сама программа)
    "manageDaemons": True,
    # модель по умолчанию (пусто = взять defaultModel из config.yaml)
    "model": "",
    # окно контекста модели (0 = взять родное значение области/модели)
    "modelContext": 0,
    # уровень эффорта модели (пусто = взять родное значение области/модели)
    "modelEffort": "",
    # область-шаблон авторизации: из неё новые области копируют вход.
    # ⚠️ Держим его и здесь, а не только в конфиге областей: конфиг —
    # локальная вещь машины, и при его потере (живой случай 28.11) новая
    # область вышла бы без входа. Пусто — ищем сами (см. `auth_template`).
    "authTemplate": "",
    # где исходники программы (для правок и PR): программа может стоять
    # отдельно от репозитория — тогда путь задаёт установщик
    "codeRepo": "",
}


# ─────────────────────────────────────────────────────── подключение демонов

def daemon_dir() -> Path:
    """Папка с живыми демонами: сначала боевая, потом эталон из репозитория."""
    env = os.environ.get("MINIGEN_DAEMON_DIR")
    if env:
        return Path(env)
    if (LIVE_BIN / "minimax-sessionwatch.py").is_file():
        return LIVE_BIN
    return REPO_TOOLS


def _load_module(name: str, path: Path):
    """Подключить модуль демона по пути (имя файла ≠ имя модуля)."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError("не удалось подключить %s" % path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def load_daemons() -> dict[str, Any]:
    """Подключить ядро и демонов. Один раз на процесс."""
    cached = getattr(load_daemons, "_cache", None)
    if cached:
        return cached
    base = daemon_dir()
    if str(base) not in sys.path:
        sys.path.insert(0, str(base))
    mods: dict[str, Any] = {"dir": base}
    core_path = base / "minigen_core.py"
    if not core_path.is_file():
        # Понятное сообщение вместо трассы FileNotFoundError: иначе ошибку
        # видно только в логе моста, а на экране — пустое окно.
        raise FileNotFoundError(
            "не найдено ядро «МиниГена»: %s (искали в %s и в %s)"
            % (core_path, LIVE_BIN, REPO_TOOLS))
    mods["core"] = _load_module("minigen_core", core_path)
    for attr, file in (
        ("switch", "minimax-switch.py"),
        ("sessionwatch", "minimax-sessionwatch.py"),
        ("netwatch", "minimax-netwatch.py"),
        ("autheal", "minimax-autheal.py"),
    ):
        path = base / file
        if path.is_file():
            mods[attr] = _load_module("minigen_%s" % attr, path)
    load_daemons._cache = mods          # type: ignore[attr-defined]
    return mods


def jsonable(value: Any) -> Any:
    """Привести значение к тому, что можно отдать в JSON (Path → str)."""
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(v) for v in value]
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


# ───────────────────────────────────────────────────────────── настройки

def read_settings() -> dict[str, Any]:
    """Настройки программы. Файла нет ⇒ дефолты (работать должны)."""
    out = dict(DEFAULT_SETTINGS)
    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            out.update({k: v for k, v in data.items() if k in DEFAULT_SETTINGS})
    except (OSError, ValueError):
        pass
    return out


def write_settings(patch: dict[str, Any]) -> dict[str, Any]:
    """Записать настройки и вернуть результат.

    ⚠️ **Чужие ключи не трогаем.** В этом же файле раскатка (`minigen_rollout.py`)
    держит `codeRepo`, а ядро (`minigen_core.model_preferences`) читает `model`
    и `modelEffort`. Если бы запись умела только известные ключи, то первый же
    чужой ключ, добавленный мимо программы, молча пропадал бы. Поэтому:
    известные ключи обновляются, остальные **сохраняются как есть**.
    """
    cur = read_settings()
    for key, value in (patch or {}).items():
        if key in DEFAULT_SETTINGS:
            cur[key] = value
    try:
        raw: dict[str, Any] = {}
        if SETTINGS_FILE.is_file():
            try:
                loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    raw = loaded
            except (OSError, ValueError):
                raw = {}
    except OSError:
        raw = {}
    merged = dict(raw)
    merged.update({k: v for k, v in cur.items() if k in DEFAULT_SETTINGS})
    try:
        GUI_HOME.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(SETTINGS_FILE)          # атомарно: читатель не увидит половину
    except OSError:
        pass
    return cur


# ────────────────────────────────────────────────────────────────── время

# Формат метки времени в боевом журнале: «[2026-11-24 16:29:01] ТЕГ: текст».
JOURNAL_TS_FMT = "%Y-%m-%d %H:%M:%S"


def msk_stamp(ms: int) -> str:
    """Метка времени по Москве — в формате журнала.

    ⚠️ У ядра `fmt_ms(ms)` — **один** аргумент: формат зашит в модуль
    времени. Мост раньше звал `fmt_ms(ms, формат)` ⇒ `TypeError` ⇒ команда
    `state.snapshot` падала, а мост отдавал «успешный» пустой ответ — и
    окно показывало «0 областей», «демоны 0/0», «надзирателя нет», хотя
    демоны живы (живой случай 24.11). Теперь формат задаём здесь, а время
    берём из общего модуля времени — того же, что у ядра и демонов.
    """
    try:
        import minigen_time as mtime
        return mtime.fmt_ms(ms, JOURNAL_TS_FMT)
    except Exception:  # noqa: BLE001
        pass
    # Запасной путь — та же Москва (UTC+3), но без модуля времени.
    from datetime import datetime, timedelta, timezone
    msk = timezone(timedelta(hours=3), "MSK")
    return datetime.fromtimestamp(int(ms or 0) / 1000, msk).strftime(JOURNAL_TS_FMT)


# ──────────────────────────────────────────────────────────────── области

def config_path() -> Path:
    """Файл конфигурации областей (чисто локальная вещь машины)."""
    return load_daemons()["core"].CONFIG


def backup_path() -> Path:
    """Локальная копия конфигурации областей — единственная страховка."""
    return Path(str(config_path()) + ".bak")


def _read_json(path: Path) -> tuple[dict[str, Any] | None, str]:
    """Прочитать JSON-словарь из файла.

    Возвращает (словарь, "") либо (None, причина). Разбор с ошибкой и
    нечитаемый файл — **разные** причины: битый файл можно переписать,
    отсутствующий — сначала надо найти.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return None, str(exc)
    try:
        data = json.loads(text)
    except ValueError as exc:
        return None, str(exc)
    if not isinstance(data, dict):
        return None, "не словарь"
    return data, ""


def read_projects() -> dict[str, Any]:
    """Конфиг областей. Читаем с повтором: файл пишется на лету (гонка).

    ⚠️ **Живой случай 28.11: файл пропал — и области исчезли из окна.**
    Конфиг областей — **чисто локальная вещь машины** (канон владельца
    27.11): его нет в git, и единственная страховка — копия рядом
    (`…json.bak`). Поэтому, если основной файл не читается (пропал или
    битый), читаем **копию** и честно говорим, что восстановились из неё.
    """
    core = load_daemons()["core"]
    last_err = ""
    for _ in range(5):
        try:
            text = (core.CONFIG).read_text(encoding="utf-8")
        except OSError as exc:
            last_err = str(exc)
            break
        try:
            data = json.loads(text)
        except ValueError as exc:
            last_err = str(exc)
            time.sleep(0.2)
            continue
        if isinstance(data, dict):
            return data
        last_err = "не словарь"
        break
    # Основной файл не читается — берём локальную копию (страховка).
    backup, backup_err = _read_json(backup_path())
    if backup is not None:
        out = dict(backup)
        out["_restored"] = True
        out["_restore_note"] = ("конфиг областей восстановлен из локальной копии (%s)"
                                % (last_err or "файл пропал"))
        return out
    return {"projects": [], "_error": last_err or backup_err}


def known_area_slugs() -> set[str]:
    """Области, которые машина уже знает: конфиг и его локальная копия."""
    out: set[str] = set()
    for path in (config_path(), backup_path()):
        data, _err = _read_json(path)
        if not data:
            continue
        for project in (data.get("projects") or []):
            slug = str((project or {}).get("slug") or "").strip()
            if slug:
                out.add(slug)
    return out


def guard_area_slugs() -> set[str]:
    """Области, которые запись **не имеет права потерять**.

    ⚠️ Ориентир — **живой файл** (`mcode-project-areas.json`), а не его
    локальная копия. Копия хранит **предыдущую** версию списка, поэтому после
    удаления области (решение владельца, промт КАРМАНА #208) она годами
    значит «есть».

    Если живой файл **не читается** — правда одна у копии, и ориентиром
    служит она.
    """
    data, _err = _read_json(config_path())
    if data is None:
        data, _err = _read_json(backup_path())
    out: set[str] = set()
    for project in ((data or {}).get("projects") or []):
        slug = str((project or {}).get("slug") or "").strip()
        if slug:
            out.add(slug)
    return out


def local_area_slugs() -> list[str]:
    """Области по локальным каталогам данных (`p-<slug>`).

    Каталог области — это и есть область на этой машине: он переживает
    потерю конфига (живой случай 28.11 — конфиг пропал, а каталоги
    остались).
    """
    out: list[str] = []
    try:
        for item in sorted(AREAS_ROOT.iterdir()):
            if not item.is_dir():
                continue
            slug = item.name[2:] if item.name.startswith("p-") else ""
            if slug and slug not in out:
                out.append(slug)
    except OSError:
        pass
    return out


def merged_projects() -> list[dict[str, Any]]:
    """Все области, которые машина знает: конфиг и локальные каталоги данных.

    ⚠️ Это **объединение**, а не замена: ни одна известная область не
    теряется. Именно этим список и восстанавливается после потери
    конфига (живой случай 28.11: конфиг пропал, окно показало «0 областей»).

    ⚠️ **Реестр агентов сюда не входит** (он жил в `minigen_agents.py`, а тот
    вырезан): агент, заведённый на другой машине, не превращается в область
    этой машины (у него тут нет ни каталога, ни входа).
    """
    cfg = read_projects()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(project: dict[str, Any]) -> None:
        slug = str((project or {}).get("slug") or "").strip()
        if not slug or slug in seen:
            return
        seen.add(slug)
        item = dict(project)
        item["slug"] = slug
        item.setdefault("title", slug)
        item.setdefault("folder", "")
        item.setdefault("karman", slug)
        item.setdefault("autoheal", True)
        out.append(item)

    for project in (cfg.get("projects") or []):
        add(project)
    # ⚠️ Резервная копия сюда **не подмешивается**: `read_projects()` уже
    # вернул её вместо конфига, когда конфиг потерян (восстановление).
    for slug in local_area_slugs():
        add({"slug": slug})
    return out


def areas_selfheal(force: bool = False) -> dict[str, Any]:
    """Починить список областей, если он пуст или конфиг пропал.

    Вызывается один раз при старте программы. Обычный путь (конфиг на месте
    и области есть) — дешёвый: одна проверка без записи.
    """
    cfg = read_projects()
    projects = cfg.get("projects") or []
    restored = bool(cfg.get("_restored"))
    if projects and not restored and not force:
        return {"ok": True, "healed": False, "areas": len(projects), "added": []}
    merged = merged_projects()
    if not merged:
        return {"ok": True, "healed": False, "areas": len(projects), "added": []}
    known = {str((p or {}).get("slug") or "") for p in projects}
    cfg["projects"] = merged
    ok, err = write_projects(cfg)
    if not ok:
        return {"ok": False, "error": err, "areas": len(projects), "added": []}
    added = [str(p.get("slug") or "") for p in merged if str(p.get("slug") or "") not in known]
    return {"ok": True, "healed": True, "areas": len(merged), "added": added}


def auth_template() -> str:
    """Путь к области-шаблону авторизации (пусто — шаблона нет).

    ⚠️ Шаблон — **тоже локальная вещь машины**, и раньше он жил только в
    конфиге областей: потеря конфига ⇒ новая область без входа (живой
    случай 28.11 — агент создан, а область пустая и без авторизации).
    Поэтому ищем его тремя путями: конфиг → настройки программы → любая
    местная область с готовым входом.
    """
    cfg = read_projects()
    raw = str(cfg.get("authTemplate") or "").strip()
    if raw and Path(raw).is_dir():
        return raw
    from_settings = str(read_settings().get("authTemplate") or "").strip()
    if from_settings and Path(from_settings).is_dir():
        return from_settings
    try:
        for item in sorted(AREAS_ROOT.iterdir()):
            if not item.is_dir():
                continue
            if (item / "auth" / "prod" / "en" / "mcode-public" / "auth.json").is_file():
                return str(item)
    except OSError:
        pass
    return raw


def write_projects(cfg: dict[str, Any],
                   allow_shrink: bool = False) -> tuple[bool, str]:
    """Записать конфиг областей АТОМАРНО (иначе читатель поймает половину).

    Атомарность на Windows не бесплатна: `os.replace` поверх файла, который
    сейчас открыт другим процессом (читатель в Python держит файл без
    FILE_SHARE_DELETE), отказывает в PermissionError. Поэтому
    переименование повторяем: окно у читателя — миллисекунды. Если и это
    не помогло — пишем на место: действие владельца важнее атомарности, а
    читатель при сбое разбора перечитывает файл.

    ⚠️ **Перед записью — локальная копия** (`…json.bak`). Конфиг областей —
    **чисто локальная вещь компьютера** (канон владельца 27.11): рабочие
    области агентов и их состав живут на машине, и в GitHub этому файлу не
    место ⇒ копии в репозитории больше нет, и **единственная** страховка —
    рядом на диске.

    Правила копии (проверены приёмкой):

    - текущий файл **читается** ⇒ в копию уходит **предыдущая годная версия**;
    - текущий файл **бит** ⇒ хорошая копия **не трогается**;
    - копии **не было** ⇒ после записи она появляется.

    ⚠️ **Страховка от потери.** Запись, которая уменьшает список областей
    **относительно живого файла**, — это **потеря**, а не замысел, и такой
    файл не пишется (живой случай 28.11: пустой список записался поверх
    списка, и области исчезли из окна навсегда).
    """
    core = load_daemons()["core"]
    try:
        cfg = {key: value for key, value in dict(cfg).items()
               if not str(key).startswith("_")}
        if not allow_shrink:
            known = guard_area_slugs()
            fresh = {str((p or {}).get("slug") or "").strip()
                     for p in (cfg.get("projects") or [])}
            lost = sorted(slug for slug in known - fresh if slug)
            if lost:
                return False, ("список областей уменьшился (%s) — не пишу: "
                               "это потеря, а не замысел" % ", ".join(lost))
        core.CONFIG.parent.mkdir(parents=True, exist_ok=True)
        backup = Path(str(core.CONFIG) + ".bak")
        prev_valid = _copy_if_valid(core.CONFIG, backup)
        tmp = core.CONFIG.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        last = ""
        for _ in range(30):
            try:
                os.replace(str(tmp), str(core.CONFIG))
                if not prev_valid and not backup.is_file():
                    _copy_if_valid(core.CONFIG, backup)
                return True, ""
            except PermissionError as exc:
                last = str(exc)
                time.sleep(0.1)
            except OSError as exc:
                return False, str(exc)
        # Запасной путь: пишем на место — действие важнее атомарности.
        try:
            tmp.unlink()
        except OSError:
            pass
        core.CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2),
                               encoding="utf-8")
        if not prev_valid and not backup.is_file():
            _copy_if_valid(core.CONFIG, backup)
        return True, "записано на место (атомарная замена не удалась: %s)" % last
    except OSError as exc:
        return False, str(exc)


def enforce_autoheal() -> list[str]:
    """Привести области к автомату аккаунтов (промт КАРМАНА #182).

    Ручного режима в «МиниГене» больше нет ⇒ в сохранённом состоянии области
    не должно остаться области с выключенным автоматом.

    Возвращает список областей, которые переведены в автомат (пусто — все
    уже в автомате, и тогда файл не трогаем вовсе).
    """
    cfg = read_projects()
    projects = cfg.get("projects") or []
    fixed: list[str] = []
    for project in projects:
        if not project.get("autoheal"):
            project["autoheal"] = True
            fixed.append(str(project.get("slug") or ""))
    if not fixed:
        return []
    ok, _err = write_projects(cfg)
    if not ok:
        return []
    return fixed


def _copy_if_valid(src: Path, dst: Path) -> bool:
    """Скопировать файл в `dst`, **если он читается** (валидный JSON).

    True — скопировали (и `dst` теперь годная копия). False — файла нет, он
    бит или копия не записалась ⇒ вызывающий решает сам.
    """
    try:
        text = src.read_text(encoding="utf-8")
        json.loads(text)
    except (OSError, ValueError):
        return False
    try:
        dst.write_text(text, encoding="utf-8")
    except OSError:
        return False
    return True


# ───────────────────────────────────────────────────── вход и аккаунт области

def local_account(mods: dict[str, Any], area_dir: Path) -> dict[str, Any]:
    """Состояние входа области — по локальным файлам, БЕЗ запроса вендору.

    Вендорный опрос (очки) делается отдельно и по кнопке: 19 запросов —
    это десятки секунд, а список областей должен открываться мгновенно.
    """
    switch = mods.get("switch")
    out: dict[str, Any] = {"email": "", "expires_at": None, "app_status": "",
                           "has_record": False, "has_refresh": False, "state": "нет входа"}
    if switch is None:
        return out
    try:
        store = switch.read_store(area_dir)
        records = store.get("records") or {}
        rec = None
        for value in records.values():
            if isinstance(value, dict):
                rec = value
                break
        meta = switch.read_meta(area_dir)
        app = switch.read_app_state(area_dir)
    except Exception:  # noqa: BLE001
        return out
    status = str(app.get("status") or "")
    out["app_status"] = status
    out["email"] = str(meta.get("email") or (rec or {}).get("email") or "")
    out["has_record"] = bool(rec)
    if rec:
        out["has_refresh"] = bool(rec.get("refreshToken"))
        out["expires_at"] = rec.get("expiresAtMs")
    if status == "authorizing":
        out["state"] = "вход в процессе"
    elif status == "lease-expired":
        out["state"] = "код входа протух"
    elif status and status != "authenticated":
        out["state"] = "вышел из аккаунта"
    elif rec:
        out["state"] = "есть вход"
    return out


def areas_state(mods: dict[str, Any], only_running: bool = False) -> list[dict[str, Any]]:
    """Список областей с их живым состоянием.

    ⚠️ **Состав полей — минимальный, по критериям ядра:**
    - `account` — состояние входа (критерий «индикация входа/аккаунта»);
    - `running` — жив ли десктоп области (критерий «демоны»);
    - `driver` — кто водит сессиями (это читает ядро, без сети).
    """
    core = mods["core"]
    running = core.running_areas() or set()
    all_areas = core.areas()
    out: list[dict[str, Any]] = []
    for area in all_areas:
        dir_name = area["dir"].name
        is_running = dir_name in running
        if only_running and not is_running:
            continue
        out.append({
            "slug": area["slug"],
            "title": area["title"],
            "folder": area.get("folder") or "",
            "karman": area.get("karman") or area["slug"],
            # ⚠️ Промт КАРМАНА #182: автомат аккаунтов всегда включён.
            "autoheal": bool(getattr(core, "AUTOHEAL_ALWAYS", True)),
            "dir": str(area["dir"]),
            "running": is_running,
            "exists": area["dir"].is_dir(),
            "account": local_account(mods, area["dir"]),
            "driver": str(area.get("driver") or ""),
        })
    return out


def area_by_slug(mods: dict[str, Any], slug: str) -> dict[str, Any]:
    for area in mods["core"].areas():
        if area["slug"] == slug:
            return area
    return {}


# ────────────────────────────────────────────────────────────── версия

def program_version() -> dict[str, Any]:
    """Какая версия программы запущена.

    Урок 23.11: «программа, живущая в рабочем дереве репозитория, не имеет
    версии» — она меняется вместе с веткой. Установленная копия версию
    имеет: при установке рядом с программой пишется `version.json`
    (коммит исходников + время установки). Если файла нет (запуск из
    репозитория, разработка) — показываем коммит рабочего дерева.
    """
    out: dict[str, Any] = {"commit": "", "installed_at": 0, "source": "",
                           "installed": False, "running_from": str(HERE.parent)}
    bridge_dir = HERE
    for parent in bridge_dir.parents:
        version_file = parent / "version.json"
        if version_file.is_file():
            try:
                data = json.loads(version_file.read_text(encoding="utf-8"))
                out.update({k: v for k, v in data.items() if k in out})
                out["installed"] = True
                out["running_from"] = str(parent)
                return out
            except (OSError, ValueError):
                break
    # запуск из репозитория (разработка): показываем коммит дерева
    try:
        res = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--short", "HEAD"],
                             capture_output=True, text=True, timeout=15,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        commit = (res.stdout or "").strip()
        if commit:
            out["commit"] = commit
            out["source"] = "рабочее дерево (разработка)"
    except Exception:  # noqa: BLE001
        pass
    return out


def daemons_status(mods: dict[str, Any]) -> dict[str, Any]:
    """Кто из демонов жив."""
    try:
        import minigen_daemons as daemons
        return daemons.status()
    except Exception:  # noqa: BLE001
        return {"daemons": [], "alive_count": 0, "total": 0}


# ────────────────────────────────────────────────────────────── журнал

JOURNAL_RE = re.compile(r"^\[(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s*(?P<rest>.*)$")
# строка без скобок: «2026-11-23 15:22:58 — p-minigen: клетка 7 …»
PLAIN_TS_RE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\s*(?:—|-|–)?\s*(?P<rest>.*)$")
TS_RE = re.compile(r"^\[(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]")

#: Каталог области в строке журнала (`p-brain2` → `brain2`).
AREA_RE = re.compile(r"p-([A-Za-z0-9_-]+)")


def journal_path(mods: dict[str, Any]) -> Path:
    return mods["core"].JOURNAL


def split_journal_line(line: str) -> tuple[str, str]:
    """Разобрать строку журнала на (время, текст).

    Формат строки в боевом журнале нестрогий: есть `[время] ТЕГ: текст`, есть
    `[время] текст`, а есть `время — текст` (без скобок). Разбираем все
    три, иначе фильтр по времени работает по половине журнала.
    """
    m = JOURNAL_RE.match(line)
    if m:
        return m.group("ts"), m.group("rest")
    m = PLAIN_TS_RE.match(line)
    if m:
        return m.group("ts"), m.group("rest")
    m = TS_RE.match(line)
    if m:
        return m.group("ts"), line[m.end():].strip()
    return "", line


def read_journal(mods: dict[str, Any], limit: int = 200, contains: str = "",
                 tag: str = "", since: str = "") -> list[dict[str, Any]]:
    """Хвост журнала «МиниГена» с фильтрами.

    Формат строки в боевом журнале нестрогий: есть `[время] ТЕГ: текст`, есть
    `[время] текст`, а есть `время текст` (без скобок). Разбираем
    оба вида, чтобы фильтр по времени работал.
    """
    path = journal_path(mods)
    if not path.is_file():
        return []
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    needle = (contains or "").strip().lower()
    for line in raw[-max(limit * 20, 2000):]:
        ts, rest = split_journal_line(line)
        if since and ts and ts < since:
            continue
        if needle and needle not in line.lower():
            continue
        if tag:
            head = rest.split(":", 1)[0].strip().upper()
            if head != tag.upper() and tag.upper() not in rest.upper():
                continue
        out.append({"ts": ts, "text": rest or line})
    return out[-max(limit, 1):]


# ────────────────────────────────────────────────────── разбор причин событий
#
# Причины событий — по словам в журнале. Порядок важен: первая подошедшая
# причина и есть ответ (отказ по очкам важнее «перезапуска»).
REASON_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("отказ по очкам", ("50110", "insufficient balance", "отказ по очкам",
                        "очки кончились", "нехватка баланса")),
    # ⚠️ Смена входа (29.11, разбор чужого опыта): локальный 401 рантайма
    # «Authentication session changed.» — эпоха логина не совпала. Это **прерванный
    # turn**, а не потерянный контекст ⇒ и в отчёте причина называется так.
    ("смена входа", ("50112", "authentication session changed",
                      "authentication_error", "смена аккаунта", "смена входа")),
    ("обрыв сети", ("упала по сети", "connection error", "fetch failed",
                     "сеть недоступна", "обрыв связи", "econnreset", "таймаут")),
    ("нестабильность вендора", ("вендор недоступен", "model service is unstable",
                                "нестабильн", "перегрузк")),
    ("компактизация контекста", ("скомпактил", "компакт", "контекст заполнен",
                                 "ротация", "ротир", "сжат рантаймом",
                                 "сжала рантаймом", "сжал контекст")),
    ("потеря входа", ("потерян вход", "нет входа", "вышел из аккаунта",
                      "login lost", "lease-expired")),
    ("ручной перезапуск", ("перезапуск", "перезапустил", "restart", "старт десктопа",
                            "запустил десктоп")),
]


def classify_reason(text: str) -> str:
    """Причина события по его тексту («прочее» — если не угадали)."""
    low = text.lower()
    for reason, needles in REASON_RULES:
        if any(n in low for n in needles):
            return reason
    return "прочее"


def event_kind(text: str) -> str:
    """Что именно произошло: перезапуск, ротация, оживление, лечение.

    Основы слов — как в журнале: «перезапускаю», «ротирую», «лечу»,
    «Продолжай». Точные формы («перезапуст», «ротац») в тексте не встречаются
    и молча ничего не находят.
    """
    low = text.lower()
    if "ротац" in low or "ротир" in low or "компакт" in low:
        return "ротация"
    if "лечу" in low or "лечение" in low or "лечит" in low or "вылеч" in low:
        return "лечение"
    if "продолжай" in low:
        return "оживление"
    if any(m in low for m in ("перезапуск", "переоткрыл", "сменил",
                              "запустил десктоп", "старт десктопа")):
        return "перезапуск"
    if "оживил" in low or "восстановлен" in low:
        return "оживление"
    return "прочее"


def journal_report(mods: dict[str, Any], days: int = 1,
                   limit: int = 200) -> dict[str, Any]:
    """Разбор журнала обслуживания: что за события, по каким причинам.

    ⚠️ Это **разбор**, а не «сводка работы»: счётчики событий по причинам и
    видам + последние строки. Прежняя «статистика» (`stats_summary`) жила в
    `minigen_state.py` и требовала обхода всех областей — она убрана вместе
    с лишними экранами, а здесь осталось то, что нужно владельцу, когда демон
    упал: **почему**.
    """
    since = time.time() - max(days, 1) * 86400
    since_ts = msk_stamp(int(since * 1000))
    lines = read_journal(mods, limit=20000, since=since_ts)
    reasons: dict[str, int] = {}
    kinds: dict[str, int] = {}
    events: list[dict[str, Any]] = []
    total = 0
    for line in lines:
        text = line["text"]
        reason = classify_reason(text)
        if reason == "прочее":
            continue
        kind = event_kind(text)
        if kind == "прочее":
            continue
        total += 1
        reasons[reason] = reasons.get(reason, 0) + 1
        kinds[kind] = kinds.get(kind, 0) + 1
        slug = ""
        m = AREA_RE.search(text)
        if m:
            slug = m.group(1)
        events.append({"ts": line["ts"], "slug": slug, "kind": kind,
                       "reason": reason, "text": text[:200]})
    events.reverse()
    return {
        "at": int(time.time() * 1000),
        "days": max(days, 1),
        "events_total": total,
        "by_reason": reasons,
        "by_kind": kinds,
        "events": events[-limit:],
        "tail": read_journal(mods, limit=limit),
        "path": str(journal_path(mods)),
    }


# ──────────────────────────────────────────────────────────── снимок целиком

def snapshot(mods: dict[str, Any]) -> dict[str, Any]:
    """Снимок состояния «МиниГена» — то, что показывает окно.

    ⚠️ **Состав снимка — по критериям ядра** (заказ владельца 08.12.2026):
    области и их вход, демоны, версия программы, ошибки. Ни сетевого
    обхода, ни статистики по областям, ни снимков флота тут больше нет.
    """
    core = mods["core"]
    projects = read_projects()
    return {
        "at": int(time.time() * 1000),
        "areas": areas_state(mods),
        "daemons": daemons_status(mods),
        "config_error": projects.get("_error", ""),
        "journal_path": str(core.JOURNAL),
        "areas_root": str(AREAS_ROOT),
        "daemon_dir": str(mods.get("dir")),
    }
