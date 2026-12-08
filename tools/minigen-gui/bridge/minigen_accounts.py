"""Аккаунты области: факты, очки и смена входа **по решению владельца**.

⚠️ **Ядро после рефакторинга (заказ владельца 08.12.2026).** Модуль вырезан
из `minigen_desktop.py` (896 строк): оттуда ушло всё, что касается *общения с
живым десктопом* (поиск окон, чтение переписки ниток, отправка команд в
сессию) — это работа с нитками, а не с аккаунтами, и в критериях ядра её
нет. Осталось ровно то, что нужно владельцу:

1. **факты об аккаунте** — по локальным файлам, без сети (`account_facts`);
2. **очки** — по вендору, с кэшем и TTL (`points_of`);
3. **смена аккаунта по команде владельца** (`switch_account`) — тем же
   путём, каким умеет `minimax-switch.py`: **одна** реализация входа, мост её
   только зовёт.

Разделение труда с лайт-версией:

- **лайт-версия** владеет ротацией аккаунта **автоматически** (свой демон
  смотрит, кончились ли очки, и меняет вход);
- **основная версия** показывает, что происходит, и даёт владельцу
  **решение**: переключить сейчас, переключить обслуживание на лайт, посмотреть
  журнал. Автоматической ротации здесь нет и не будет — она у лайта, и две
  версии, меняющие один вход подряд, сожгут аккаунты из пула.

Общий контракт с лайт-версией — файл-маркер
`%LOCALAPPDATA%\\mcode-web\\minigen-account-owner.json` (см.
`minigen_owner.py`).
"""

from __future__ import annotations

import argparse
import contextlib
import io
import time
from pathlib import Path
from typing import Any

#: Сколько секунд живёт кэш очков по области.
#:
#: ⚠️ Очки — это **сеть**: запрос к панели вендора занимает секунды, а окно
#: спрашивает состояние по таймеру. Поэтому очки обновляются по кэшу с TTL и
#: только по кнопке владельца.
POINTS_TTL_SEC = 60

#: Кэш очков: `slug → (значение, время получения)`.
_POINTS_CACHE: dict[str, tuple[Any, int]] = {}


def areas_root(core: Any = None) -> Path:
    """Каталог данных областей (`~/.minimax-areas`)."""
    if core is not None:
        getter = getattr(core, "areas_root", None)
        if callable(getter):
            try:
                return Path(getter())
            except Exception:  # noqa: BLE001
                pass
    return Path.home() / ".minimax-areas"


def registered_areas(core: Any) -> dict[str, dict[str, Any]]:
    """Области, которые знает ядро: `имя каталога → {slug, title, folder}`."""
    out: dict[str, dict[str, Any]] = {}
    try:
        for area in core.areas():
            name = Path(area["dir"]).name
            out[name] = {
                "slug": str(area.get("slug") or ""),
                "title": str(area.get("title") or area.get("slug") or name),
                "folder": str(area.get("folder") or ""),
            }
    except Exception:  # noqa: BLE001 — список областей не главное
        pass
    return out


def area_record(mods: dict[str, Any], key: str) -> dict[str, Any]:
    """Область по ключу: имя каталога (`p-brain2`) **или** слаг (`brain2`).

    ⚠️ Слаг удобен владельцу, имя каталога — единственное, что знает и
    переключатель аккаунтов. Принимаем оба.
    """
    wanted = str(key or "").strip()
    if not wanted:
        raise ValueError("не указана область")
    core = mods.get("core")
    if core is None:
        raise ValueError("ядро не подключено")
    root = areas_root(core)
    reg = registered_areas(core)

    name = ""
    if wanted in reg:
        name = wanted
    else:
        for area_name, area in reg.items():
            if str(area.get("slug") or "") == wanted:
                name = area_name
                break
        if not name:
            candidate = root / wanted
            if candidate.is_dir():
                name = wanted
    if not name:
        raise ValueError("нет такой области: %s" % wanted)

    record = reg.get(name) or {}
    slug = str(record.get("slug") or "")
    return {
        "key": name,
        "slug": slug,
        "title": str(record.get("title") or (slug or name)),
        "folder": str(record.get("folder") or ""),
        "dir": Path(root) / name,
        "registered": bool(record),
    }


# ─────────────────────────────────────────────────────────── факты об аккаунте

def account_facts(mods: dict[str, Any], area_dir: Path) -> dict[str, Any]:
    """Вход области — **по локальным файлам**, без сети.

    ⚠️ Панель вендора мы здесь **не зовём**: снимок смотрит окно по таймеру
    (раз в 5 с), а запрос к панели — это сеть и секунды. Здесь только то, что
    лежит на диске: есть ли токен, когда он протухнет, считает ли приложение
    себя вошедшим и есть ли эпоха входа (то есть вход меняется «на ходу»).
    """
    out: dict[str, Any] = {
        "known": False, "has_token": False, "expires_at": 0, "expires_in_min": 0,
        "app_status": "", "generation": 0, "epoch": False, "email": "",
        "stub_refresh": False,
    }
    switch = mods.get("switch")
    if switch is None or not area_dir:
        return out
    path = Path(area_dir)
    try:
        store = switch.read_store(path)
        rec = (store.get("records") or {}).get(switch.store_key(path)) or {}
        app = switch.read_app_state(path)
        meta = switch.read_meta(path)
    except Exception:  # noqa: BLE001 — чужая область не должна ронять снимок
        return out
    out["known"] = True
    out["has_token"] = bool(rec.get("accessToken"))
    try:
        out["expires_at"] = int(rec.get("expiresAtMs") or 0)
    except (TypeError, ValueError):
        out["expires_at"] = 0
    if out["expires_at"]:
        out["expires_in_min"] = int((out["expires_at"] - time.time() * 1000) / 60000)
    out["app_status"] = str(app.get("status") or "")
    try:
        out["generation"] = int(rec.get("generation") or 0)
    except (TypeError, ValueError):
        out["generation"] = 0
    out["epoch"] = bool(rec.get("loginEpoch"))
    out["email"] = str(meta.get("email") or rec.get("email") or "")
    out["stub_refresh"] = str(rec.get("refreshToken") or "").startswith("stub-")
    return out


def _epoch_of(switch: Any, area_dir: Path) -> str:
    """`loginEpoch` области — как в сторе (пусто — записи входа нет)."""
    if switch is None:
        return ""
    path = Path(area_dir)
    try:
        store = switch.read_store(path)
        rec = (store.get("records") or {}).get(switch.store_key(path)) or {}
        return str(rec.get("loginEpoch") or "")
    except Exception:  # noqa: BLE001
        return ""


# ───────────────────────────────────────────────────────────────────── очки

def points_of(mods: dict[str, Any], slug: str, force: bool = False) -> dict[str, Any]:
    """Очки и живое состояние входа области — по вендору.

    ⚠️ Это **сеть**: запрос занимает секунды. Поэтому результат кэшируется на
    `POINTS_TTL_SEC`, а окно спрашивает его по таймеру — иначе запрос к
    вендору шёл бы каждые пять секунд.
    """
    slug = str(slug or "")
    cached = _POINTS_CACHE.get(slug)
    now = int(time.time())
    if cached and not force and now - int(cached[1]) < POINTS_TTL_SEC:
        return dict(cached[0] or {})
    switch = mods.get("switch")
    if switch is None:
        return {}
    core = mods.get("core")
    if core is None:
        return {}
    area_dir = None
    try:
        for area in core.areas():
            if str(area.get("slug") or "") == slug:
                area_dir = area["dir"]
                break
    except Exception:  # noqa: BLE001
        area_dir = None
    if area_dir is None:
        return {}
    try:
        st = switch.account_state(area_dir)
    except Exception:  # noqa: BLE001 — вендор не ответил ⇒ очков нет, а не ноль
        return {}
    payload = {k: v for k, v in dict(st or {}).items()}
    _POINTS_CACHE[slug] = (payload, now)
    return dict(payload)


def points_cache_state() -> dict[str, Any]:
    """Состояние кэша очков (для окна: «очки обновлены в …»)."""
    return {slug: {"at": int(at), "value": value}
            for slug, (value, at) in _POINTS_CACHE.items()}


# ──────────────────────────────────────────────────────────── смена аккаунта

def _rotate_local(switch: Any, area: dict[str, Any]) -> tuple[bool, str]:
    """Своя ротация: живой аккаунт из области, где владелец **не работает**.

    ⚠️ Механика входа — **одна** (`minimax-switch.py`); мост её только зовёт.
    """
    rotate = getattr(switch, "rotate_from_donor", None)
    if rotate is None:
        return False, ""
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            ok, why = rotate(Path(area["dir"]))
    except Exception as exc:  # noqa: BLE001 — чужой сбой — не наш отказ
        return False, "своя ротация не вышла: %s" % exc
    return bool(ok), str(why or "")


def switch_account(mods: dict[str, Any], key: str) -> dict[str, Any]:
    """Сменить аккаунт MiniMax для области — тем же путём, каким умеет Мозг.

    Механика одна: `minimax-switch.py pull <область> --apply --note`. Мы **не
    переписываем** её — мы вызываем её (единственная реализация входа).

    Что делает программа сама: берёт у КАРМАНА один access-токен, проверяет
    его на вендоре и ставит в область. Что остаётся за владельцем: если в пуле
    нет свободных аккаунтов — нужен его вход в браузере (и тогда токен вводит
    он сам).

    ⚠️ **Смена БЕСШОВНАЯ** (подтверждено по бандлу нашего же приложения,
    29.11: `loginEpoch` при подмене **сохраняется**, а токен подставляется
    **на каждый запрос** — `tokenForLogin`): уже открытый десктоп подхватывает
    новый вход **на следующем запросе**, и перезапускать окно **не нужно**.

    ⚠️ Если пул КАРМАНА недоступен, программа пробует **свою ротацию**: взять
    живой аккаунт из области, где владелец **не работает** (живой случай
    05.12: очки кончились ночью, пул был недоступен — и работа встала).
    """
    switch = mods.get("switch")
    if switch is None:
        return {"ok": False, "why": "переключатель аккаунтов недоступен"}
    try:
        area = area_record(mods, key)
    except ValueError as exc:
        return {"ok": False, "why": str(exc)}
    if not Path(area["dir"]).is_dir():
        return {"ok": False, "why": "каталога области нет: %s" % area["dir"]}

    epoch_before = _epoch_of(switch, area["dir"])
    args = argparse.Namespace(area=Path(area["dir"]).name, apply=True, note=True)
    buf = io.StringIO()
    code = 0
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            code = int(switch.cmd_pull(args))
    except Exception as exc:  # noqa: BLE001 — чужой сбой — не наш отказ
        return {"ok": False, "why": "смена аккаунта не вышла: %s" % exc,
                "log": buf.getvalue().strip(), "area": area["key"]}
    log = buf.getvalue().strip()
    tail = log.splitlines()[-1].strip() if log else ""
    ok = code == 0
    why = tail
    source = "пул КАРМАНА"

    if not ok:
        # ⚠️ Пул не дал ⇒ **своя ротация**: аккаунт из области, где владелец
        # не работает. Последний довод, но он **спасает работу**, когда пула
        # нет (живой случай 05.12).
        rot_ok, rot_why = _rotate_local(switch, area)
        if rot_ok:
            ok, why, source = True, rot_why, "своя ротация"
            log = (log + "\n" if log else "") + rot_why

    epoch_after = _epoch_of(switch, area["dir"])
    # ⚠️ Бесшовность — **доказуемо**: эпоха входа осталась прежней. Иначе
    # приложение сочтёт, что вход сменился, и оборвёт идущий ход (50112).
    # ⚠️ Прежней эпохи могло не быть (область вообще без входа) — тогда
    # обрывать нечего: десктоп просто войдёт.
    seamless = bool(epoch_after) and epoch_before == epoch_after
    try:
        core = mods.get("core")
        core.log("Панель «МиниГен»: %s — смена аккаунта (%s): %s"
                 % (area["key"], source, "сделана" if ok else why))
    except Exception:  # noqa: BLE001 — журнал не главное
        pass
    # кэш очков после смены недействителен
    _POINTS_CACHE.pop(str(area.get("slug") or ""), None)
    return {"ok": ok, "code": code, "why": why, "log": log,
            "area": area["key"], "slug": area["slug"],
            "source": source, "seamless": seamless, "restart_needed": False,
            "epoch_kept": seamless}
