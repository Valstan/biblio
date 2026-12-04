"""Агентские чаты «МиниГена»: агенты, запущенные **внутри** окна.

Заказ владельца (28.11): «пусть при запуске агента создаётся окно в
МиниГене, вкладка с названием агента и внутри чат с агентом; десктоп
Минимакса запускать не надо; чат можно открыть и закрыть во время работы
агента — на его работу это никак не влияет, а переписка сохраняется».

Промт КАРМАНА #283 (полоса 1) добавил вторую половину: **режим запуска**
агента (свой десктоп / вкладка внутри «МиниГена» / вовсе без окна) и
правило «работает = идёт работа, а не «есть свой десктоп»».

Что здесь и почему:

- **реестр чатов** — файл `%LOCALAPPDATA%\\minigen-gui\\agent-chats.json`:
  кто запущен в «МиниГене», его область (где его вход), его репозиторий
  (где он работает), **в каком режиме он запущен** и когда его в последний
  раз видели;
- **формат записи — одна на всех**: пишет этот модуль (программа), читает
  его `minigen_core.agent_run_areas()` (демоны: сторож и лечащий). Поля
  записи: `key`, `slug`, `title`, `area`, `repo`, `mode`, `session_id`,
  `pid`, `started_at`, `seen_at`;
- **один агент — одна сессия**: у агента один ключ чата (`agent:<слаг>`) ⇒
  одна переписка и одна сессия. Параллельная работа — **ещё один агент**
  (заказ владельца: «нельзя в одном агенте несколько сессий открывать»);
- **закрытый чат — не мёртвый агент**: закрытие вкладки ничего не
  останавливает; вопрос агента («подтвердите действие») лежит на диске и
  виден в списке агентов, пока чат закрыт;
- **вне репозитория** (D-038): в файле — слаг, название, область и путь
  рабочего места агента; секретов здесь нет, но пути машины наружу не
  выходят (в окно отдаётся только то, что нужно).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

#: Стор программы на машине (настройки, история чата, родословная).
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "minigen-gui"
#: Файл реестра агентских чатов.
CHATS_FILE = LOCAL / "agent-chats.json"
#: Префикс ключа чата агента.
PREFIX = "agent:"
#: Префикс слага **чужих** агентов — агентов круга флота (промт #471).
#:
#: ⚠️ У программы есть свои агенты, и область «ideas» общая (встроенный агент
#: «Идеи» и проект круга «ideas»). Один ключ — одна переписка, а два агента в
#: одной области — **два писателя в одном дереве** (ADR-0011) ⇒ у круга ключ
#: свой: `agent:fleet-<область>`.
#:
#: Для программы такие ключи — **чужие**: свой реестр их не переписывает, а
#: вкладка открывается по агенту с ключом `agent:<слаг>`.
FOREIGN_PREFIX = "fleet-"

# ────────────────────────────────────────────── режимы запуска агента (#283)
#
#: Свой десктоп MiniMax Code (как у внешних областей).
MODE_DESKTOP = "desktop"
#: Сессия-вкладка внутри окна «МиниГена» — без десктопа Минимакса.
MODE_TAB = "tab"
#: Вовсе без окна: `mcode exec` из командной строки.
MODE_HEADLESS = "headless"
#: Все режимы — ровно три (заказ владельца 30.11).
MODES = (MODE_DESKTOP, MODE_TAB, MODE_HEADLESS)
#: Режим по умолчанию, если область не объявила свой.
DEFAULT_MODE = MODE_DESKTOP
#: Человеческие имена режимов — **одни и те же** в окне, в журнале и в отчёте.
MODE_TITLES = {
    MODE_DESKTOP: "свой десктоп",
    MODE_TAB: "вкладка в «МиниГене»",
    MODE_HEADLESS: "без окна",
}


def normalize_mode(mode: Any) -> str:
    """Имя режима по-канону (пустое и «auto» ⇒ режим по умолчанию)."""
    text = str(mode or "").strip().lower()
    if text in ("", "auto", "default"):
        return DEFAULT_MODE
    return text if text in MODES else DEFAULT_MODE


def mode_title(mode: Any) -> str:
    """Человеческое имя режима."""
    return MODE_TITLES.get(normalize_mode(mode), MODE_TITLES[DEFAULT_MODE])


def key_of(slug: str) -> str:
    """Ключ чата агента по его слагу."""
    return "%s%s" % (PREFIX, str(slug or "").strip())


def slug_of(key: str) -> str:
    """Слаг агента по ключу его чата."""
    text = str(key or "").strip()
    return text[len(PREFIX):] if text.startswith(PREFIX) else text


def is_foreign(key: str) -> bool:
    """Чужой ли агент (круг флота) — программа не переписывает его запись.

    ⚠️ Ключ `agent:fleet-<область>` — запись **круга**, а не программы. Если
    программа перепишет её своим `add()`, то у круга пропадёт режим и pid, а
    владелец в окне увидит чужого агента как своего (ADR-0011: один ключ — одна
    переписка, два писателя в одном дереве — нельзя).
    """
    return slug_of(key).startswith(FOREIGN_PREFIX)


def own_key_of(slug: str) -> str:
    """Ключ **своего** агента программы по слагу (`agent:<слаг>`).

    ⚠️ Промт КАРМАНА #472: свои агенты открываются по `agent:<слаг>`, а ключи
    `agent:fleet-*` — **чужие** (агент круга флота). Для чужого слага ключ
    пустой: программа своих агентов так не открывает, а запись круга не
    переписывает (ADR-0011: один ключ — одна переписка).
    """
    key = key_of(slug)
    return "" if is_foreign(key) else key


def is_own(key: str) -> bool:
    """Своя ли запись реестра (не запись круга флота)."""
    return bool(str(key or "").strip()) and not is_foreign(key)


def path() -> Path:
    """Где лежит реестр (путь наружу можно: секретов нет)."""
    return CHATS_FILE


def load() -> list[dict[str, Any]]:
    """Реестр: список запущенных агентских чатов."""
    try:
        data = json.loads(CHATS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("chats") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        if not key:
            continue
        out.append(item)
    return out


def save(items: list[dict[str, Any]]) -> bool:
    """Записать реестр (атомарно)."""
    payload = {"version": 1, "updated_at": int(time.time() * 1000),
               "chats": list(items or [])}
    tmp = CHATS_FILE.with_suffix(".tmp")
    try:
        CHATS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(str(tmp), str(CHATS_FILE))
        return True
    except OSError:
        try:
            if tmp.is_file():
                tmp.unlink()
        except OSError:
            pass
        return False


def get(key: str) -> dict[str, Any] | None:
    """Запись реестра по ключу чата (нет — None)."""
    for item in load():
        if str(item.get("key") or "") == str(key or ""):
            return item
    return None


def add(slug: str, title: str = "", area: str = "", repo: str = "",
        mode: str = "") -> dict[str, Any]:
    """Завести (или обновить) чат агента.

    ⚠️ **Один агент — одна сессия**: повторный запуск того же агента не
    заводит второго чата — обновляется существующий (и переписка та же).

    ⚠️ **Чужой агент (круг флота) — не трогаем**: ключ `agent:fleet-*` пишет
    круг, и программа не имеет права его переписать (ADR-0011). Для чужих
    агентов есть `add_foreign()`.
    """
    key = key_of(slug)
    if is_foreign(key):
        # Свой реестр чужую запись не переписывает — возвращаем как есть.
        existing = get(key)
        if existing is not None:
            return existing
        return {"key": key, "slug": str(slug or "").strip(), "error":
                "ключ %s принадлежит чужому агенту (кругу флота)" % key}
    items = load()
    entry = next((item for item in items
                  if str(item.get("key") or "") == key), None)
    if entry is None:
        entry = {"key": key, "slug": str(slug or "").strip(),
                 "started_at": int(time.time() * 1000)}
        items.append(entry)
    if title:
        entry["title"] = str(title)
    if area:
        entry["area"] = str(area)
    if repo:
        entry["repo"] = str(repo)
    if mode:
        entry["mode"] = normalize_mode(mode)
    elif not entry.get("mode"):
        # записи, сделанные до переключателя (#283), — это вкладки в «МиниГене»
        entry["mode"] = MODE_TAB
    entry["seen_at"] = int(time.time() * 1000)
    save(items)
    return entry


def add_foreign(slug: str, title: str = "", area: str = "", repo: str = "",
                mode: str = "") -> dict[str, Any]:
    """Завести **чужого** агента (круг флота) — ключ `agent:fleet-<слаг>`.

    ⚠️ Это запись **круга**, а не программы: программа её не переписывает и
    не закрывает (см. `is_foreign`), но пульсирует вместе со своими
    (`touch`) — поэтому агент круга виден лечащему и не выпадает из-под
    присмотра (живой случай 01.12: безоконный агент был не виден ⇒ токен
    протух ⇒ «вендор ответил 401»).
    """
    name = str(slug or "").strip()
    if name and not name.startswith(FOREIGN_PREFIX):
        name = FOREIGN_PREFIX + name
    if not name:
        return {}
    key = key_of(name)
    items = load()
    entry = next((item for item in items
                  if str(item.get("key") or "") == key), None)
    if entry is None:
        entry = {"key": key, "slug": name,
                 "started_at": int(time.time() * 1000)}
        items.append(entry)
    if title:
        entry["title"] = str(title)
    if area:
        entry["area"] = str(area)
    if repo:
        entry["repo"] = str(repo)
    if mode:
        entry["mode"] = normalize_mode(mode)
    entry["seen_at"] = int(time.time() * 1000)
    save(items)
    return entry


def add_any(slug: str, title: str = "", area: str = "", repo: str = "",
            mode: str = "") -> dict[str, Any]:
    """Завести агента — свой (`add`) или чужой, круг флота (`add_foreign`).

    ⚠️ Ключ решает всё: у круга он `agent:fleet-<область>`, и такой ключ
    программа не переписывает (ADR-0011). Поэтому «свой или чужой» решается
    **по ключу**, а не по тому, кто зовёт.
    """
    if is_foreign(key_of(slug)):
        return add_foreign(slug, title=title, area=area, repo=repo, mode=mode)
    return add(slug, title=title, area=area, repo=repo, mode=mode)


def remove(key: str) -> bool:
    """Убрать чат агента из реестра (агент остановлен)."""
    items = load()
    rest = [item for item in items if str(item.get("key") or "") != str(key or "")]
    if len(rest) == len(items):
        return False
    return save(rest)


def mode_of(item: dict[str, Any] | None) -> str:
    """Режим записи реестра.

    ⚠️ Записи, сделанные **до** переключателя (#283), режима не имели — это
    вкладки в «МиниГене» ⇒ пустое значение читается как «вкладка».
    """
    if not isinstance(item, dict):
        return MODE_TAB
    raw = str(item.get("mode") or "").strip().lower()
    if not raw:
        return MODE_TAB
    return raw if raw in MODES else MODE_TAB


def set_runtime(slug: str, session_id: str = "", pid: int = 0) -> dict[str, Any]:
    """Записать рантайм запуска: сессию (если есть) и процесс.

    ⚠️ Сессия нужна, чтобы **остановленный и открытый заново** агент
    продолжил с того же места: у него та же нитка, а не новая.
    """
    key = key_of(slug)
    items = load()
    entry = next((item for item in items
                  if str(item.get("key") or "") == key), None)
    if entry is None:
        return {}
    if session_id:
        entry["session_id"] = str(session_id)
    if pid:
        entry["pid"] = int(pid)
    entry["seen_at"] = int(time.time() * 1000)
    save(items)
    return entry


def touch(min_gap_ms: int = 30_000,
          live_keys: set[str] | None = None) -> bool:
    """Обновить «свежесть» записей — пульс программы.

    ⚠️ Пока программа жива, запись считается **работающей**: демоны видят
    агента без своего десктопа и лечат его вход. Без пульса запись протухает
    и область выпадает из-под лечащего (живой случай 29.11: токен протух ⇒
    «вендор ответил 401»).

    ⚠️ **Пульсируются только живые** (`live_keys`): мёртвая запись, которой
    продолжают обновлять «свежесть», вечно выглядит работающей. Живой случай
    04.12: в реестре лежало 18 записей, из них 4 — с мёртвым pid; все они
    пульсировались, и круг не мог поднять нитку ни в одной области («в области
    X уже идёт нитка») — 23 задания из 24 упали, а работа стояла.

    ⚠️ `live_keys=None` — пульс по-старому, по всем записям. Так зовёт зонд
    памяти (`minigen_memprobe.py`): он держит **свою** нитку и пульсирует её.
    """
    items = load()
    if not items:
        return False
    now = int(time.time() * 1000)
    changed = False
    for item in items:
        key = str(item.get("key") or "")
        if live_keys is not None and key not in live_keys:
            continue          # мёртвая запись — её «свежесть» не продлеваем
        seen = int(item.get("seen_at") or 0)
        if now - seen >= min_gap_ms:
            item["seen_at"] = now
            changed = True
    if not changed:
        return False
    return save(items)


def prune(live_keys: set[str], ttl_ms: int = 180_000) -> list[str]:
    """Убрать из реестра записи, которых уже нет (мёртвые нитки).

    ⚠️ Отработавшая нитка не должна жить в реестре вечно: она занимает
    область (круг не может поднять там нитку — ADR-0011: один писатель — одно
    дерево) и пульсируется как живая (живой случай 04.12: 18 записей, из них
    4 мёртвые, и 23 задания круга упали с «в области уже идёт нитка»).

    ⚠️ Убираются **только те**, которых нет в `live_keys` **и** чья «свежесть»
    протухла (`ttl_ms`): запись, которую только что закрыли, не должна исчезнуть
    раньше времени.

    ⚠️ **Чужая запись** (`agent:fleet-*`) вычищается **только когда её агент
    мёртв**: живая чужая запись пульсируется и остаётся на месте (ADR-0011: чужое
    мы не трогаем, им управляет круг). Кто решает «жива» — мост (`_live_agent_keys`),
    он и знает про pid.

    ⚠️ Переписка не теряется: она лежит в хранилище чатов на диске, а её
    открыть можно снова.
    """
    items = load()
    if not items:
        return []
    now = int(time.time() * 1000)
    rest: list[dict[str, Any]] = []
    dead: list[str] = []
    for item in items:
        key = str(item.get("key") or "")
        seen = int(item.get("seen_at") or 0)
        if key in live_keys or (now - seen) < ttl_ms:
            rest.append(item)
            continue
        dead.append(key)
    if not dead:
        return []
    if not save(rest):
        return []
    return dead
