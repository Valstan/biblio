"""«Сутки»: кто работал и обслуживался за прошедшие сутки, а кто молчал.

Заказ владельца (промт КАРМАНА #432, полоса 1 «МиниГен (разработка)»):
«вкладка в программе, в которой будет показываться, какие агенты запускались и
обслуживались за прошедшие сутки, с какого по какое время они работали, что
примерно делали, а какие агенты не работали и какие проекты не обслуживались».

Собирает **из существующих механизмов** — своего списка «кто работал» в программе
нет и не заводится:

| источник | что даёт |
|---|---|
| база рантайма области (`core.area_db`) | сессии за окно: интервал работы и заголовок задания |
| `core.JOURNAL` (`journal.log`) | лечение входа, сеть, сторож сессий |
| `core.REPORTS` (`reports.jsonl`) | отчёты демонов (лечение / сеть / сессия) |
| `core.SESSION_STATE` (`sessionwatch-state.json`) | вердикты сторожа по сессиям |
| `fleet-state.json` | воркеры круга, раунды, что круг опубликовал |
| канал промтов КАРМАНА | невзятые промты разделов и настоящие названия заданий |

⚠️ **Только чтение**: ни один демон отсюда не перезапускается и не лечится.
Вкладка читает состояние демонов и их журналы — и только.

⚠️ **Где источник молчит — говорится словами.** Нет данных ⇒ «нет данных» с
причиной («область не запускалась», «журнал обнулён на рестарте демона»,
«токена раздела нет»), а не пустота и не выдумка.

⚠️ **Молчание сторожа тоже называется** (промт КАРМАНА #444). В флотных
областях сторож сессий **не действует по правилу** — нитками круга ведёт
Управляющий флотом (запрет второй водителя, D-249) ⇒ такая область **не
обслуживается сторожем, и это штатно**, а не «сторож проглядел область».
Признак флотной области берётся **у ядра** (`core.fleet_circle_areas()`) —
свой список заводить нельзя, иначе вкладка и сторож разойдутся.

⚠️ **«Не следили» ≠ «не обслужили».** Разделы, за которыми **никто не следит**
(ни смены, ни круга флота), вынесены в **отдельный** список: там лежат
невзятые задания, которые ждут владельца, — это не брак обслуживания.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# ─────────────────────────────────────────────────────────────── константы

#: Окно по умолчанию — сутки (заказ владельца: «за прошедшие сутки»).
WINDOW_HOURS_DEFAULT = 24

#: Окна, которые вкладка предлагает переключать.
WINDOW_HOURS_CHOICES = (6, 12, 24, 48, 72, 168)

#: Москва (UTC+3) — так помечены записи журнала и состояния сторожей.
#: То же смещение, что у `minigen_time.MSK`, — но модуль самодостаточен
#: (тесты подставляют подделку ядра, а не боевой `minigen_time`).
MSK = timezone(timedelta(hours=3), "MSK")

#: Сколько байт журнала читать с хвоста (файл растёт без остановки).
JOURNAL_TAIL_BYTES = 4 * 1024 * 1024

#: Метка времени в журнале: `[2026-12-01 06:44:25] текст`.
_JOURNAL_TS_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]\s*(.*)$")

#: Номер промта КАРМАНА в заголовке сессии.
_PROMPT_RE = re.compile(r"промт\s+КАРМАНА\s*#\s*(\d+)", re.IGNORECASE)
#: Английская форма того же номера («Session start: prompt #188 …»).
_PROMPT_EN_RE = re.compile(r"prompt\s*#\s*(\d+)", re.IGNORECASE)
#: Полоса в заголовке сессии.
_LANE_RE = re.compile(r"полоса\s+(\d+)", re.IGNORECASE)
#: Название проекта в заголовке сессии («… полоса 1 «Матрица РМЗ». …»).
_QUOTED_RE = re.compile(r"«([^»]*)»")

#: Начало заголовка задания — то, что от него можно убрать.
_PREFIX_RE = re.compile(
    r"^\s*(?:ЗАДАНИЕ\s+ОТ\s+УПРАВЛЯЮЩЕГО\s*[—–-]\s*)?"
    r"(?:промт\s+КАРМАНА|prompt)\s*#\s*\d+\s*"
    r"(?:,\s*)?(?:полоса\s+\d+\s*)?"
    r"(?:,\s*)?(?:проект\s*)?(?:«[^»]*»\s*)?"
    r"(?:\.\s*)?",
    re.IGNORECASE)

#: Тег журнала, под которым лечащий перечисляет области под присмотром.
_HEAL_WATCH_TAG = "МиниГен-автолечение"
#: Тег журнала, под которым работает сетевой сторож.
_NET_TAG = "СЕТЬ"
#: Тег журнала, под которым работает сторож сессий.
_WATCH_TAG = "СЕССИИ"

#: Решение владельца о запрете второго водителя (D-249): нитками флотного круга
#: ведит Управляющий флотом, сторож сессий в флотных областях **не действует**.
#:
#: ⚠️ Это **не** наш текст про наш промт: ссылка на решение владельца, а не на
#: номер промта КАРМАНА — правило остаётся в силе и после того, как промт
#: закроют.
FLEET_WATCHER_REASON = (
    "сторож: в флотной области не действует — нитками круга ведёт Управляющий "
    "флотом (запрет второй водителя, D-249): область не просматривается "
    "сторожем по правилу, а не по ошибке"
)


# ─────────────────────────────────────────────────── мелкие помощники

def _int(value: Any) -> int:
    """Целое из чего угодно (0 — не число)."""
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _stamp_ms(text: str) -> int:
    """Метка времени журнала → миллисекунды Unix (0 — не разобрали)."""
    try:
        moment = datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=MSK)
    except (TypeError, ValueError):
        return 0
    return int(moment.timestamp() * 1000)


def _stamp_text(ms: int) -> str:
    """Миллисекунды → «01.12 06:44» по Москве (пусто — «—»)."""
    if not ms:
        return "—"
    return datetime.fromtimestamp(ms / 1000.0, MSK).strftime("%d.%m %H:%M")


def window_bounds(hours: int, now_ms: int | None = None
                  ) -> tuple[int, int]:
    """Границы окна: (с какого, по какое) в миллисекундах.

    ⚠️ Ширина окна — из белого списка (`WINDOW_HOURS_CHOICES`): иначе окно
    «на минуту» заставит мост перечитывать всё, а окно «на год» — утонет в
    молчании. Неизвестное значение ⇒ сутки.
    """
    span = _int(hours)
    if span not in WINDOW_HOURS_CHOICES:
        span = WINDOW_HOURS_DEFAULT
    end = _int(now_ms) or int(time.time() * 1000)
    return end - span * 3600 * 1000, end


# ─────────────────────────────────────────── разбор заголовка сессии

def short_title_of(text: str) -> str:
    """Короткое название задания — из заголовка сессии.

    ⚠️ Рантайм **обрезает** заголовок до 80 знаков («… Полоса 1 «Матрица РМЗ».
    Полоса …»), поэтому от обрезанного заголовка остаётся мусор. Обрезка
    узнаётся по многоточию — и такой остаток названием **не считается**:
    лучше пусто (окно скажет «название обрезано»), чем обрывок фразы.

    Настоящее название задания лежит в КАРМАНЕ — его мост подставляет, когда
    канал ответил.
    """
    rest = (text or "").strip()
    match = _PREFIX_RE.match(rest)
    if match:
        rest = rest[match.end():].strip()
    rest = rest.splitlines()[0].strip() if rest else ""
    if not rest:
        return ""
    if rest.endswith("...") or rest.endswith("…"):
        return ""
    head = rest.split(".")[0].strip() if rest else ""
    if len(head) < 8:
        return ""
    return head[:120]


def task_of_title(title: str, section: str = "") -> dict[str, Any] | None:
    """Задание из заголовка сессии: номер промта, проект, полоса, название.

    `None` — в заголовке **нет номера промта**: значит это не задание (перенос
    нитки, проба сторожа, служебный заголовок). Домысливать номер нельзя.
    """
    text = (title or "").strip()
    if not text:
        return None
    match = _PROMPT_RE.search(text)
    if match:
        prompt_id = _int(match.group(1))
    else:
        match = _PROMPT_EN_RE.search(text)
        if not match:
            return None
        prompt_id = _int(match.group(1))
    lane = 0
    lane_match = _LANE_RE.search(text)
    if lane_match:
        lane = _int(lane_match.group(1))
    project = ""
    quoted = _QUOTED_RE.search(text)
    if quoted:
        project = quoted.group(1).strip()
    return {
        "prompt_id": prompt_id,
        "project": project or str(section or ""),
        "title": short_title_of(text),
        "lane": lane,
        "source": "заголовок сессии",
    }


# ─────────────────────────────────────────────────── источник: сессии

def sessions_of_area(core: Any, area: dict[str, Any], from_ms: int,
                     to_ms: int) -> tuple[list[dict[str, Any]], str]:
    """Сессии области, задетые за окно: (сессии, причина молчания).

    ⚠️ Берётся **вся** база рантайма области, архивные тоже: сессия, которую
    отработали и закрыли, — это и есть «работал». (`core.area_sessions`
    отдаёт только неархивные — для суточной сводки этого мало.)

    ⚠️ База открывается **на чтение** (`core.connect` ⇒ `mode=ro`): под живым
    рантаймом писать в неё нельзя.
    """
    out: list[dict[str, Any]] = []
    area_dir = Path(str((area or {}).get("dir") or ""))
    if not str(area_dir) or str(area_dir) == ".":
        return out, "у области нет каталога данных"
    db = core.area_db(area_dir)
    if not db.is_file():
        return out, "область не запускалась (базы рантайма нет)"
    con = core.connect(db)
    if not con:
        return out, "базу рантайма не открыть"
    try:
        rows = con.execute(
            "select session_id, title, status, session_kind, archived,"
            " created_at_ms, updated_at_ms from local_runtime_sessions"
        ).fetchall()
    except Exception as exc:  # noqa: BLE001 — битая база не роняет сводку
        return out, "базу рантайма не прочитать (%s)" % exc
    finally:
        con.close()
    for row in rows:
        created = _int(row[5])
        updated = _int(row[6])
        if created < from_ms and updated < from_ms:
            continue
        out.append({
            "session_id": str(row[0] or ""),
            "title": str(row[1] or ""),
            "status": str(row[2] or ""),
            "kind": str(row[3] or ""),
            "archived": bool(row[4]),
            "created_ms": created,
            "updated_ms": updated,
        })
    return out, ""


def live_ids_of_area(core: Any, area: dict[str, Any]) -> set[str]:
    """Живые сессии области — **по правилу ядра** (`core.live_sessions`).

    ⚠️ Правило живого сеанса одно у всего: «идёт ход или состояние started».
    Свою копию правила заводить нельзя (иначе окно и сторож разойдутся).
    """
    out: set[str] = set()
    try:
        for session in core.live_sessions(area) or []:
            ident = str((session or {}).get("session_id") or "")
            if ident:
                out.add(ident)
    except Exception:  # noqa: BLE001 — область не прочиталась
        return out
    return out


# ──────────────────────────────────────────────────── источник: журнал

def journal_lines(core: Any, from_ms: int, to_ms: int
                  ) -> tuple[list[dict[str, Any]], str]:
    """Строки журнала демонов за окно: (строки, причина молчания).

    ⚠️ **Журнал обнуляется на рестарте демона** — это известный класс потери
    данных. Поэтому, если первые записи журнала позже начала окна, причина
    называется прямо: ранняя часть окна в журнале не записана.

    ⚠️ Читается **хвост** файла (журнал растёт без остановки): начало окна
    может оказаться за пределами прочитанного — тогда это тоже видно.
    """
    path = Path(str(getattr(core, "JOURNAL", "") or ""))
    if not path.is_file():
        return [], "журнала демонов нет (%s)" % path
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > JOURNAL_TAIL_BYTES:
                fh.seek(size - JOURNAL_TAIL_BYTES)
                fh.readline()          # начало читаемой части — целая строка
            raw = fh.read()
    except OSError as exc:
        return [], "журнал не прочитан (%s)" % exc
    try:
        text = raw.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return [], "журнал не разобран"
    out: list[dict[str, Any]] = []
    earliest = 0
    for line in text.splitlines():
        match = _JOURNAL_TS_RE.match(line.strip())
        if not match:
            continue
        ts = _stamp_ms(match.group(1))
        if not ts:
            continue
        if not earliest or ts < earliest:
            earliest = ts
        if ts < from_ms or ts > to_ms:
            continue
        rest = match.group(2).strip()
        tag = rest.split(":", 1)[0].strip() if ":" in rest else ""
        out.append({"ts": ts, "tag": tag, "text": rest})
    why = ""
    if not earliest:
        why = "журнал пуст — записей нет"
    elif earliest > from_ms:
        why = ("журнал покрывает окно только с %s — более ранние записи "
               "в журнале отсутствуют (демон обнуляет журнал на рестарте)"
               % _stamp_text(earliest))
    return out, why


def report_events(core: Any, from_ms: int, to_ms: int
                  ) -> tuple[list[dict[str, Any]], str]:
    """События из «ящика отчётов» за окно: (события, причина молчания).

    ⚠️ Ящик отчётов — **обрезается** (`core.REPORTS_KEEP_LINES`): за давние
    сутки отчётов там уже нет. Это тоже потеря данных, и про неё говорится
    словами, а не молчанием.
    """
    path = Path(str(getattr(core, "REPORTS", "") or ""))
    if not path.is_file():
        return [], "ящика отчётов нет (%s)" % path
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return [], "ящик отчётов не прочитан (%s)" % exc
    out: list[dict[str, Any]] = []
    earliest = 0
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        ts = _int(item.get("ts"))
        if not ts:
            continue
        if not earliest or ts < earliest:
            earliest = ts
        if ts < from_ms or ts > to_ms:
            continue
        out.append({
            "ts": ts,
            "kind": str(item.get("kind") or ""),
            "area": str(item.get("area") or ""),
            "text": str(item.get("text") or ""),
        })
    why = ""
    if not earliest:
        why = "ящик отчётов пуст"
    elif earliest > from_ms:
        why = ("ящик отчётов обрезан: сохранилось только с %s — отчёты за "
               "начало окна не записаны" % _stamp_text(earliest))
    return out, why


def watcher_state(core: Any) -> tuple[dict[str, Any], str]:
    """Состояние сторожа сессий: (состояние, причина молчания).

    В нём — `last_run` с вердиктами по сессиям каждой области.
    """
    path = Path(str(getattr(core, "SESSION_STATE", "") or ""))
    if not path.is_file():
        return {}, "состояния сторожа сессий нет (%s)" % path
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {}, "состояние сторожа не прочитано (%s)" % exc
    if not isinstance(data, dict):
        return {}, "состояние сторожа — не объект"
    return data, ""


# ──────────────────────────────────────── источник: реестр флотного круга

def fleet_state(core: Any) -> tuple[dict[str, Any], str]:
    """Реестр флотного круга (`fleet-state.json`): (состояние, причина).

    ⚠️ Путь — **тот же**, что у вкладки «Флот» (`minigen_fleet.fleet_dir()`),
    иначе окно показывало бы два разных флота.
    """
    home = Path.home() / "bin" / "fleet"
    path = home / "fleet-state.json"
    if not path.is_file():
        return {}, "реестра флотного круга нет (%s)" % path
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        return {}, "реестр флотного круга не прочитан (%s)" % exc
    if not isinstance(data, dict):
        return {}, "реестр флотного круга — не объект"
    return data, ""


# ───────────────────────────────────────────────────── обслуживание

def _watched_slugs(lines: list[dict[str, Any]]) -> set[str]:
    """Области, которые лечащий держал под присмотром (по журналу)."""
    out: set[str] = set()
    for line in lines:
        if line.get("tag") != _HEAL_WATCH_TAG:
            continue
        text = str(line.get("text") or "")
        start = text.find("(")
        end = text.rfind(")")
        if start < 0 or end <= start:
            continue
        for item in text[start + 1:end].split(","):
            slug = item.strip()
            if slug:
                out.add(slug)
    return out


def fleet_areas(core: Any, registry: dict[str, Any] | None = None
               ) -> tuple[set[str], str]:
    """Флотные области — **по правилу ядра** (`core.fleet_circle_areas`).

    Возвращает `(слаг без префикса «p-», причина)`.

    ⚠️ **Свой список флотных областей заводить нельзя** (G795: вкладка и
    сторож разойдутся — а это ровно тот класс расхождения, который стоил нам
    ночи). Признак берётся у ядра — тем же способом, каким его берёт сторож
    сессий.

    ⚠️ Ядро на машине может быть **старше** этого правила ⇒ тогда флотные
    области берутся из **канона круга** (`fleet.json`, §16.4) — тот же
    единственный источник состава круга, а не своя таблица. Причина говорится
    словами: вкладка не врёт молча.
    """
    fn = getattr(core, "fleet_circle_areas", None)
    if callable(fn):
        try:
            raw = {str(item) for item in (fn() or set())}
        except Exception:  # noqa: BLE001 — правило не прочиталось
            raw = set()
        out = {item[2:] if item.startswith("p-") else item for item in raw}
        if out:
            return out, ""
        # Ядро ответило пустым множеством: либо круг пуст, либо реестр не
        # прочитан. Различаем по канону: если в нём есть проекты — круг не
        # пуст, а ядро не справилось.
        if registry and registry.get("projects"):
            return _fleet_areas_of_registry(registry), (
                "ядро без правила флота (обновите демоны) — состав круга взят "
                "из реестра (fleet.json)"
            )
        return out, ""
    out = _fleet_areas_of_registry(registry or {})
    if out:
        return out, ("ядро без правила флота (обновите демоны) — состав круга "
                     "взят из реестра (fleet.json)")
    return out, "состав круга не прочитан — флотные области не определены"


def _fleet_areas_of_registry(registry: dict[str, Any]) -> set[str]:
    """Флотные области из канона круга (`fleet.json`, §16.4)."""
    out: set[str] = set()
    for project in (registry or {}).get("projects") or []:
        if not isinstance(project, dict):
            continue
        slug = str(project.get("area") or "").strip()
        if slug:
            out.add(slug)
    return out


def shift_sections(core: Any, sections: dict[str, str]) -> set[str]:
    """Разделы, за которыми стоит **смена** (её карусели).

    Источник — **собственное состояние каруселей смены**
    (`*-carousel-state.json` рядом с журналом демонов): в нём полосы (области),
    а раздел полосы известен из карты «область → раздел».

    ⚠️ Это не «список смены», заведённый здесь: читаются состояния тех
    каруселей, что реально работают на машине. Полосы круга флота лежат там
    же (`fleet-carousel-<раздел>-state.json`) — они и есть круг.
    """
    out: set[str] = set()
    raw_local = str(getattr(core, "LOCAL", "") or "").strip()
    if not raw_local:
        return out
    local = Path(raw_local)
    if not local.is_dir():
        return out
    for path in sorted(local.glob("*-carousel-state.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        for slug in (data.get("lanes") or {}):
            name = str((sections or {}).get(str(slug)) or "").strip()
            if name:
                out.add(name)
    return out


def watched_sections(core: Any, registry: dict[str, Any] | None,
                     sections: dict[str, str],
                     fleet: dict[str, Any] | None = None
                     ) -> tuple[set[str], bool]:
    """Разделы, за которыми **есть надзор**: круг флота **или** смена.

    Возвращает `(разделы под надзором, картина надзора известна)`.

    ⚠️ Порядок истины — тот же, что у круга: состав — из канона
    (`fleet.json`, §16.4), смена — из состояний её каруселей.

    ⚠️ Источников три, а не один — иначе надзор терялся бы там, где какая-то
    из частей механизма не прочиталась, и раздел уезжал бы в «не под
    надзором» **не по правде**:
    - канон круга (`fleet.json`) — состав проектов круга;
    - состояние круга (`fleet-state.json`) — разделы, которым круг публиковал
      задания и которых держит воркер;
    - состояния каруселей смены — полосы смены.

    ⚠️ **Второе значение — честность**: если надзор **не удалось разглядеть**
    (ни канона круга, ни состояния круга, ни полос смены — всё пусто или не
    прочиталось), утверждать «за разделом никто не следит» нельзя: это было бы
    враньём в другую сторону. Тогда список не разделяется, а причина говорится
    словами.
    """
    out: set[str] = set()
    known = False
    for project in (registry or {}).get("projects") or []:
        if not isinstance(project, dict):
            continue
        name = str(project.get("section") or "").strip()
        if name:
            out.add(name)
            known = True
    for key in ("maintenance", "workers"):
        for name in ((fleet or {}).get(key) or {}):
            clean = str(name).strip()
            if clean:
                out.add(clean)
                known = True
    shift = shift_sections(core, sections)
    if shift:
        known = True
    out |= shift
    return out, known


def service_of_area(lines: list[dict[str, Any]], events: list[dict[str, Any]],
                    area: dict[str, Any], watched_slugs: set[str],
                    watcher: dict[str, Any], worked: bool,
                    net_events: int, is_fleet: bool = False,
                    fleet_why: str = "") -> dict[str, Any]:
    """Обслуживание области за окно: вход, сеть, сторож — и чем подтверждено.

    ⚠️ **Значение «обслуживался» — по факту из журнала и состояния**, а не по
    догадке:

    - **вход** — лечащий смотрел за областью (строка журнала с названием
      области или область в списке «под присмотром»);
    - **сеть** — сетевой сторож обслуживал путь на машине, пока область
      работала (сеть у нас общая на машину, отдельной сети у области нет);
    - **сторож** — сторож сессий видел сессию области (строка «СЕССИИ:» с
      названием области, отчёт о сессии в «ящике отчётов» или вердикт
      сторожа по её сессии).

    ⚠️ **Молчание сторожа тоже называется** (промт КАРМАНА #444). В
    флотной области сторож сессий **не действует по правилу** — нитками
    круга ведёт Управляющий флотом (запрет второй водителя, D-249) ⇒
    молчание там **штатное**, а не «сторож проглядел область». Поэтому у
    такой области в строке про сторожа стоит причина, а не пустота.
    """
    slug = str((area or {}).get("slug") or "")
    title = str((area or {}).get("title") or "")
    notes: list[str] = []

    # ── вход ──────────────────────────────────────────────────────────
    login = False
    hits = [ln for ln in lines if ln.get("tag") == title and title]
    if hits:
        login = True
        last = hits[-1]
        notes.append("вход: лечащий смотрел за областью — %s (журнал, %s)"
                     % (str(last.get("text") or "")[:120],
                        _stamp_text(_int(last.get("ts")))))
    elif slug and slug in watched_slugs:
        login = True
        notes.append("вход: область была под присмотром лечащего (журнал)")
    else:
        notes.append("вход: лечащий за областью не заходил — нет данных")

    # ── сеть ──────────────────────────────────────────────────────────
    network = False
    if net_events and worked:
        network = True
        notes.append("сеть: сетевой сторож обслуживал путь на машине "
                     "(%d событий за окно) — область в это время работала"
                     % net_events)
    elif net_events:
        notes.append("сеть: сетевой сторож обслуживал путь на машине "
                     "(%d событий за окно), но область не работала" % net_events)
    else:
        notes.append("сеть: сетевой сторож за окно ничего не делал")

    # ── сторож ────────────────────────────────────────────────────────
    watcher_hit = False
    for line in lines:
        if line.get("tag") != _WATCH_TAG:
            continue
        text = str(line.get("text") or "")
        if _mentions(text, slug) or _mentions(text, title):
            watcher_hit = True
            notes.append("сторож: видел сессию области — %s (журнал, %s)"
                         % (text[:120], _stamp_text(_int(line.get("ts")))))
            break
    if not watcher_hit:
        # Второй источник сторожа — «ящик отчётов»: там лежит отчёт о
        # сессии с областью (`kind: session`, поле `area`).
        for event in events:
            if event.get("kind") != "session":
                continue
            if str(event.get("area") or "") != slug:
                continue
            watcher_hit = True
            notes.append("сторож: видел сессию области — %s (ящик отчётов, %s)"
                         % (str(event.get("text") or "")[:120],
                            _stamp_text(_int(event.get("ts")))))
            break
    if not watcher_hit:
        verdict = _watcher_verdict(watcher, slug)
        if verdict:
            watcher_hit = True
            notes.append("сторож: последний вердикт по области — «%s» "
                         "(состояние сторожа)" % verdict)
    if is_fleet:
        # ⚠️ Молчание сторожа **названо**: в флотной области сторож сессий
        # не действует по правилу (D-249) — нитками круга ведёт Управляющий
        # флотом. Без этой строки владелец читал молчание как «сторож
        # забыл» (промт КАРМАНА #444).
        #
        # ⚠️ Строка ставится **всегда**, а не только при молчании: у флотной
        # области сторож действует по правилу «не действует» — и когда он
        # нашёл сессию, и когда не нашёл. Иначе одна и та же область
        # выглядела бы то «обслуживался», то «по правилу» — по случайности
        # того, нашлась ли сессия.
        notes.append(FLEET_WATCHER_REASON)
    # ⚠️ У прочих областей строка про сторожа остаётся **прежней**: доказательство
    # (журнал / ящик отчётов / вердикт сторожа) — то же, что и раньше. Молчание
    # тут не «по правилу», значит, и называть его нечем: пустота честнее
    # выдумки (проверка «прежние доказательства остались»).

    return {
        "login": login,
        "network": network,
        "watcher": watcher_hit,
        # ⚠️ Флаг «сторож не действует по правилу» — окну не надо гадать по
        # словам заметки: правило одно, и оно **из ядра**.
        "watcherRule": bool(is_fleet),
        "notes": notes,
    }


def _watcher_verdict(watcher: dict[str, Any], slug: str) -> str:
    """Последний вердикт сторожа по области — **словами сторожа**."""
    if not watcher or not slug:
        return ""
    last_run = watcher.get("last_run")
    if not isinstance(last_run, dict):
        return ""
    for item in last_run.get("areas") or []:
        if not isinstance(item, dict):
            continue
        if str(item.get("slug") or "") != slug:
            continue
        verdicts = item.get("verdicts") or []
        best = None
        for verdict in verdicts:
            if not isinstance(verdict, dict):
                continue
            if best is None or (_int(verdict.get("updated_at_ms"))
                                > _int(best.get("updated_at_ms"))):
                best = verdict
        if best:
            return str(best.get("verdict") or "")
    return ""


def _mentions(text: str, word: str) -> bool:
    """Встречается ли слово в тексте — **по границам слова**.

    ⚠️ Без границ «brain» нашлось бы внутри «brain2» — и область «МОЗГ» была
    бы помечена «сторож видел её сессию» по чужой записи (живой случай: так
    в сводке appeared бы неправда).
    """
    if not text or not word:
        return False
    pattern = r"(?<![0-9A-Za-z_-])%s(?![0-9A-Za-z_-])" % re.escape(word)
    return bool(re.search(pattern, text))


def rebuild_now(cached: dict[str, Any], hours: int) -> bool:
    """Нужно ли пересобирать снимок **сейчас**, а не в фоне.

    ⚠️ Только две причины:

    - снимка **нет** — иначе окно покажет пустоту, а пустота выглядит как
      «никто не работал»;
    - **окно другое** — смена окна обязана быть видна сразу (живой случай
      01.12: переключение окна возвращало прежнее окно — «смена не
      сработала»).

    Протухший снимок обновляется **в фоне**: блокировать мост на каждом
    опросе вкладки нельзя (мост обслуживает окно построчно).
    """
    if not cached or not cached.get("data"):
        return True
    return int(cached.get("hours") or 0) != int(hours)


# ─────────────────────────────────────────────────── сборка сводки

def _task_row(task: dict[str, Any], session: dict[str, Any],
               title_by_prompt: dict[int, str]) -> dict[str, Any]:
    """Строка задания для окна."""
    prompt_id = _int(task.get("prompt_id"))
    title = title_by_prompt.get(prompt_id) or str(task.get("title") or "")
    source = str(task.get("source") or "")
    if prompt_id in title_by_prompt:
        source = "промт КАРМАНА #%d" % prompt_id
    return {
        "promptId": prompt_id,
        "project": str(task.get("project") or ""),
        "title": title,
        "lane": _int(task.get("lane")),
        "fromMs": _int(session.get("created_ms")),
        "toMs": _int(session.get("updated_ms")),
        "source": source,
    }


def build_agent(core: Any, area: dict[str, Any], sessions: list[dict[str, Any]],
                live: set[str], lines: list[dict[str, Any]],
                events: list[dict[str, Any]], watched_slugs: set[str],
                watcher: dict[str, Any], section: str,
                title_by_prompt: dict[int, str], net_events: int,
                why: str, is_fleet: bool = False,
                fleet_why: str = "") -> dict[str, Any]:
    """Строка агента (области) в сводке за окно."""
    slug = str(area.get("slug") or "")
    tasks: list[dict[str, Any]] = []
    from_ms = 0
    to_ms = 0
    for session in sessions:
        created = _int(session.get("created_ms"))
        updated = _int(session.get("updated_ms"))
        start = created or updated
        if start and (from_ms == 0 or start < from_ms):
            from_ms = start
        if updated > to_ms:
            to_ms = updated
        task = task_of_title(str(session.get("title") or ""), section)
        if task is None:
            continue
        row = _task_row(task, session, title_by_prompt)
        tasks.append(row)
    worked = bool(sessions)
    reason = "" if worked else (why or "нет сессий за окно")
    return {
        "slug": slug,
        "title": str(area.get("title") or slug),
        "section": section,
        "worked": worked,
        "fromMs": from_ms,
        "toMs": to_ms,
        "sessions": len(sessions),
        "live": any(str(s.get("session_id") or "") in live for s in sessions),
        "tasks": tasks,
        "served": service_of_area(lines, events, area, watched_slugs, watcher,
                                  worked, net_events, is_fleet=is_fleet,
                                  fleet_why=fleet_why),
        "source": "база рантайма области",
        "reason": reason,
    }


def _unserved_rows(agents: list[dict[str, Any]], prompts: dict[str, Any],
                   fleet: dict[str, Any], sections: list[str],
                   from_ms: int, to_ms: int,
                   watched: set[str] | None = None,
                   watch_known: bool = True
                   ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """«Не обслуживались» и «не под надзором»: **одна строка на проект**.

    Возвращает **два** списка: `(не обслуживались, не под надзором)`.

    ⚠️ Причина у каждой строки — словами:

    - «за окно не работал» — по разделу не было ни одной сессии;
    - «промт #NNN опубликован кругом в HH:MM, но не взят» — круг положил
      задание разделу, а взять его было некому;
    - «промт #NNN не взят» — промт лежит в разделе, а сессии с этим номером
      за окно не было;
    - «нет данных: …» — канал промтов не ответил (тогда молчать нельзя:
      «не обслуживался» выглядел бы как правда).

    ⚠️ Список **по проектам**, а не по каждому промту: в разделе могут
    лежать десятки невзятых промтов, и список из сотни строк владельцу ничего
    не объясняет. Поэтому в строке — проект и **одна** причина; остальные
    невзятые — их число.

    ⚠️ **«Не следили» ≠ «не обслужили»** (промт КАРМАНА #444). Раздел, за
    которым **никто не следит** (ни смены, ни круга флота), уходит в
    **отдельный** список: там лежат невзятые задания, которые ждут
    владельца, — это не брак обслуживания. Ни одна строка не теряется: она
    либо в «не обслуживались» (есть надзор), либо в «не под надзором».
    """
    out: list[dict[str, Any]] = []
    unwatched: list[dict[str, Any]] = []
    if not prompts:
        # ⚠️ Канал промтов **не прочитан**: сказать «проект не обслуживался»
        # нельзя — это было бы враньём в другую сторону. Список пуст, а
        # причину сборщик пишет в заметки.
        return out, unwatched
    watched = watched or set()
    taken: dict[str, set[int]] = {}
    worked: dict[str, bool] = {}
    for agent in agents:
        section = str(agent.get("section") or "")
        if not section:
            continue
        worked[section] = worked.get(section, False) or bool(agent.get("worked"))
        bucket = taken.setdefault(section, set())
        for task in agent.get("tasks") or []:
            bucket.add(_int(task.get("promptId")))
    published = fleet.get("maintenance") or {}
    for section in sections:
        name = str(section or "").strip()
        if not name:
            continue
        bucket = prompts.get(name)
        if bucket is None:
            # ⚠️ Раздела **нет** в прочитанных промтах (канал не прочитан или
            # раздел появился после чтения) — молчать нельзя: «не
            # обслуживался» выглядел бы как правда.
            _append_row(out, unwatched, name, name, watched,
                        "нет данных: канал промтов не прочитан",
                        "канал промтов КАРМАНА", watch_known)
            continue
        error = str(bucket.get("error") or "")
        if error:
            _append_row(out, unwatched, name, name, watched,
                        "нет данных: %s" % error,
                        "канал промтов КАРМАНА", watch_known)
            continue
        untaken: list[dict[str, Any]] = []
        for item in bucket.get("prompts") or []:
            if not isinstance(item, dict):
                continue
            prompt_id = _int(item.get("id"))
            if not prompt_id or prompt_id in taken.get(name, set()):
                continue
            untaken.append(item)
        title = name
        reason = ""
        source = "канал промтов КАРМАНА"
        record = published.get(name) or {}
        circle_id = _int(record.get("prompt_id"))
        circle_at = _int(record.get("published_at"))
        circle_hit = None
        for item in untaken:
            if _int(item.get("id")) == circle_id:
                circle_hit = item
                break
        circle_fresh = bool(circle_hit is not None
                            and from_ms <= circle_at * 1000 <= to_ms)
        if not worked.get(name):
            # Проект молчал — это и есть главная причина.
            reason = "за окно не работал"
            source = "базы рантайма областей"
            if circle_fresh:
                title = str(circle_hit.get("title") or name)
                reason += (" — промт #%d опубликован кругом в %s, но не взят"
                           % (circle_id, _stamp_text(int(circle_at * 1000))))
                source = "базы рантайма областей + реестр флотного круга"
            elif untaken:
                reason += " (промт #%d не взят)" % _int(untaken[0].get("id"))
                title = str(untaken[0].get("title") or name)
                source += " + канал промтов КАРМАНА"
        elif circle_fresh:
            title = str(circle_hit.get("title") or name)
            reason = ("промт #%d опубликован кругом в %s, но не взят"
                      % (circle_id, _stamp_text(int(circle_at * 1000))))
            source = "реестр флотного круга + канал промтов КАРМАНА"
        elif untaken:
            title = str(untaken[0].get("title") or name)
            reason = "промт #%d не взят" % _int(untaken[0].get("id"))
            if len(untaken) > 1:
                reason += " (и ещё %d невзятых)" % (len(untaken) - 1)
        else:
            # Раздел обслужен: задания взяты — в списке «не обслуживались»
            # ему не место.
            continue
        _append_row(out, unwatched, name, title, watched, reason, source,
                    watch_known)
    return out, unwatched


def _append_row(out: list[dict[str, Any]], unwatched: list[dict[str, Any]],
                section: str, title: str, watched: set[str],
                reason: str, source: str, watch_known: bool = True) -> None:
    """Положить строку в свой список: под надзором — «не обслуживались»,
    без надзора — «не под надзором» (причина прежняя, надзор назван).

    ⚠️ Если картину надзора **разглядеть не удалось** (`watch_known` — нет),
    строка остаётся в «не обслуживались» с прежней причиной: утверждать «за
    разделом никто не следит» без основания — враньё в другую сторону.
    """
    row = {
        "section": section,
        "title": title,
        "reason": reason,
        "source": source,
    }
    if not watch_known or section in watched:
        out.append(row)
        return
    row["reason"] = ("не под надзором (ни смены, ни круга флота) — %s" % reason)
    row["source"] = "%s; надзор: реестр круга и состояния каруселей смены" % source
    unwatched.append(row)


def snapshot(core: Any, hours: int = WINDOW_HOURS_DEFAULT,
             now_ms: int | None = None, prompts: dict[str, Any] | None = None,
             fleet: dict[str, Any] | None = None, registry: dict[str, Any] | None = None,
             sections: dict[str, str] | None = None,
             watcher: dict[str, Any] | None = None) -> dict[str, Any]:
    """Сводка «за окно»: агенты, молчали, не обслуживались.

    `prompts` — живые промты разделов из канала КАРМАНА
    (`{раздел: {prompts: [{id, title}], error}}`); `fleet` — реестр флотного
    круга; `sections` — раздел КАРМАНА по области; `watcher` — состояние
    сторожа сессий.

    ⚠️ Пустой `prompts` — не «промтов нет», а «канал не прочитан»: тогда в
    списке «не обслуживались» стоит «нет данных» с причиной.
    """
    from_ms, to_ms = window_bounds(hours, now_ms)
    notes: list[str] = []
    sources: list[dict[str, Any]] = []

    def _source(sid: str, label: str, why: str = "") -> None:
        """Источник сводки: откуда взята эта часть и что с ним не так.

        ⚠️ `ok` — «источник прочитан целиком». Непрочитанный источник — это
        не «пусто», а «нет данных» с причиной: так владелец отличает «никто
        не работал» от «мы не смогли посмотреть».
        """
        sources.append({"id": sid, "label": label, "ok": not why, "why": why})
        if why:
            notes.append("%s: %s" % (label, why))

    prompts = prompts if isinstance(prompts, dict) else {}
    fleet = fleet if isinstance(fleet, dict) else {}
    registry = registry if isinstance(registry, dict) else {}
    sections = sections if isinstance(sections, dict) else {}

    # ── журнал и отчёты ───────────────────────────────────────────────
    lines, journal_why = journal_lines(core, from_ms, to_ms)
    _source("journal", "журнал демонов", journal_why)
    events, reports_why = report_events(core, from_ms, to_ms)
    _source("reports", "ящик отчётов демонов", reports_why)

    net_events = 0
    for line in lines:
        if line.get("tag") == _NET_TAG:
            net_events += 1
    for event in events:
        if event.get("kind") == "network":
            net_events += 1
    watched_slugs = _watched_slugs(lines)

    # ── состояние сторожа ─────────────────────────────────────────────
    if watcher is None:
        watcher, watcher_why = watcher_state(core)
    else:
        watcher_why = ""
    _source("sessionwatch", "состояние сторожа сессий", watcher_why)

    # ── реестр флотного круга ────────────────────────────────────────
    if not fleet:
        fleet, fleet_why = fleet_state(core)
    else:
        fleet_why = ""
    _source("fleet", "реестр флотного круга", fleet_why)

    # ── флотные области (признак — у ядра, не свой список) ───────────
    fleet_slugs, fleet_why = fleet_areas(core, registry)
    if fleet_why:
        notes.append("флотные области: %s" % fleet_why)

    # ── области ───────────────────────────────────────────────────────
    try:
        areas = list(core.areas() or [])
    except Exception as exc:  # noqa: BLE001 — области не прочитались
        areas = []
        _source("areas", "список областей", "области не прочитаны (%s)" % exc)
    else:
        _source("areas", "список областей")

    # названия промтов по номеру — из канала КАРМАНА
    title_by_prompt: dict[int, str] = {}
    for bucket in prompts.values():
        for item in (bucket or {}).get("prompts") or []:
            if not isinstance(item, dict):
                continue
            pid = _int(item.get("id"))
            name = str(item.get("title") or "")
            if pid and name:
                title_by_prompt.setdefault(pid, name)
    _source("karman", "канал промтов КАРМАНА",
            "" if prompts else "канал промтов не прочитан")

    agents: list[dict[str, Any]] = []
    silent: list[dict[str, Any]] = []
    for area in areas:
        slug = str(area.get("slug") or "")
        section = str(sections.get(slug) or area.get("karman") or "")
        sessions, why = sessions_of_area(core, area, from_ms, to_ms)
        live = live_ids_of_area(core, area)
        agent = build_agent(core, area, sessions, live, lines, events,
                            watched_slugs, watcher, section, title_by_prompt,
                            net_events, why, is_fleet=slug in fleet_slugs,
                            fleet_why=fleet_why)
        agents.append(agent)
        if not agent["worked"]:
            silent.append({
                "slug": slug,
                "title": agent["title"],
                "section": section,
                "reason": agent["reason"] or "нет сессий за окно",
                "source": "базы рантайма областей",
            })

    # ── разделы, за которыми надо посмотреть ────────────────────────
    wanted: list[str] = []
    for project in (registry.get("projects") or []):
        if isinstance(project, dict):
            name = str(project.get("section") or "").strip()
            if name and name not in wanted:
                wanted.append(name)
    for agent in agents:
        name = str(agent.get("section") or "").strip()
        if name and name not in wanted:
            wanted.append(name)

    # ── «не следили» и «не обслужили» — разные списки ───────────────
    watched, watch_known = watched_sections(core, registry, sections, fleet=fleet)
    unserved, unwatched = _unserved_rows(agents, prompts, fleet, wanted,
                                          from_ms, to_ms, watched=watched,
                                          watch_known=watch_known)
    if not prompts:
        notes.append("канал промтов КАРМАНА не прочитан — список «проекты не "
                     "обслуживались» пуст не потому, что всё обслужено")
    if not watch_known:
        notes.append("надзор разделов не определён (реестр круга и состояния "
                     "каруселей смены не прочитались) — разделы без надзора "
                     "не отделены, список полный")

    return {
        "window": {"fromMs": from_ms, "toMs": to_ms, "hours": hours},
        "agents": agents,
        "silent": silent,
        "unserved": unserved,
        "unwatched": unwatched,
        "notes": notes,
        "takenAtMs": to_ms,
        "sources": sources,
    }
