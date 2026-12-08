#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Слоты живых агентов на машине — общий потолок 6 (D-267, NIGHT_MODE §16.3).

Потолок один на всю машину, а не «на проект» и не «на ночь»: считаются ВСЕ
живые сессии всех областей — полосы «Матрицы РМЗ», Сарафан, МиниГен, флот и сам
Управляющий (замер D-266: седьмой агент — это задержка, а не скорость).

«Живая» сессия — по правилу `minigen_core.live_sessions`: идёт ход (`accepted`
без завершения) либо состояние `started`. Просто неархивная сессия с завершённым
ходом живой НЕ считается (D-249 ⑤).

Кто пользуется:
  * `carousel/matrica-night-carousel.py` — перед стартом сессии (глобальный
    потолок, чтобы старые карусели тоже не вылезали за 6);
  * `carousel/fleet-carousel.py` — Управляющий флота: решает, кому давать место;
  * `carousel/project-carousel.py` — воркер проекта: последняя проверка перед стартом.

Гонка: два процесса могут одновременно решить «есть место». Поэтому место
**берётся под блокировкой**: слот заявлен (claim) и живёт, пока сессия не
появилась в базе области; срок жизни заявки — CLAIM_TTL, после него заявка
сгорает сама (сессия не поднялась ⇒ старт не удался ⇒ место вернулось).

Запуск:
    python fleet_slots.py --status      # кто занял слот, сколько живых сессий
    python fleet_slots.py --cap 6       # выставить потолок
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from pathlib import Path

BIN = Path(r"C:\Users\valstan\bin")
FLEET_HOME = Path(os.environ.get("FLEET_HOME", str(BIN / "fleet")))
SLOTS_FILE = FLEET_HOME / "slots.json"
LOCK_FILE = FLEET_HOME / "slots.lock"

#: Потолок живых агентов на машине (D-266/D-267). Меняется только решением владельца.
CAP_DEFAULT = 6

#: Заявка на слот живёт столько, пока сессия не появилась в базе области.
CLAIM_TTL_SEC = 900

#: Зависшая блокировка (процесс убили) — забираем через столько.
LOCK_STALE_SEC = 60

#: Состояние смены Мозга — там видно, ждёт ли заявка оператора.
#: ⚠️ 08.12.2026: путь изменён вместе с `night_mode.py` — область `p-brain2`
#: снесена, состояние смены живёт в `%LOCALAPPDATA%\bunny-autopilot\`.
SHIFT_STATE = (Path(os.environ.get("LOCALAPPDATA",
                                   str(Path.home() / "AppData" / "Local")))
               / "bunny-autopilot" / "night-mode.json")


def operator_request_pending() -> bool:
    """Ждёт ли заявка оператора (§12.2: заявка оператора — вне очереди).

    Пока заявка ждёт, место освобождения достаётся ей: круг уступает, и его
    воркер тоже не берёт слот.
    """
    try:
        st = json.loads(SHIFT_STATE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    for project in (st.get("projects") or {}).values():
        if not isinstance(project, dict):
            continue
        if (project.get("operator") or {}).get("state") == "pending":
            return True
    return False


# ────────────────────────────────────────────────────────── хранилище

def _read_json(path: Path, default: dict) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else default
    except (OSError, ValueError):
        return dict(default)


def _write_json(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        pass


def cap() -> int:
    """Потолок из файла (по умолчанию — CAP_DEFAULT)."""
    data = _read_json(SLOTS_FILE, {})
    try:
        value = int(data.get("cap") or 0)
    except (TypeError, ValueError):
        value = 0
    return value if value > 0 else CAP_DEFAULT


def set_cap(value: int) -> int:
    value = max(1, int(value))
    data = _read_json(SLOTS_FILE, {})
    data["cap"] = value
    _write_json(SLOTS_FILE, data)
    return value


# ────────────────────────────────────────────────────────── блокировка

def _lock_acquire() -> bool:
    """Взять блокировку файлом (O_EXCL). False — блокировку держит другой."""
    try:
        FLEET_HOME.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False
    # зависшая блокировка (процесс убили) — забираем
    try:
        if LOCK_FILE.exists() and (time.time() - LOCK_FILE.stat().st_mtime) > LOCK_STALE_SEC:
            LOCK_FILE.unlink()
    except OSError:
        pass
    try:
        fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except OSError:
        return False
    try:
        os.write(fd, str(os.getpid()).encode("ascii"))
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass
    return True


def _lock_release() -> None:
    try:
        LOCK_FILE.unlink()
    except OSError:
        pass


# ────────────────────────────────────────────────────────── живые сессии

def _core():
    """`minigen_core` из этого же репозитория (источник истины — §ADR)."""
    tools = Path(__file__).resolve().parent.parent
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    spec = importlib.util.spec_from_file_location("minigen_core_fleet",
                                                  str(tools / "minigen_core.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def live_by_area() -> dict:
    """Живые сессии по всем областям машины: {область: [сессия, …]}."""
    out = {}
    try:
        core = _core()
    except Exception:  # noqa: BLE001
        return out
    try:
        areas = core.areas()
    except Exception:  # noqa: BLE001
        return out
    for area in areas:
        try:
            sessions = core.live_sessions(area)
        except Exception:  # noqa: BLE001
            continue
        if sessions:
            out[area.get("slug") or ""] = sessions
    return out


def live_count(live: dict = None) -> int:
    live = live_by_area() if live is None else live
    return sum(len(v) for v in live.values())


# ────────────────────────────────────────────────────────── заявки на слот

def key(section: str) -> str:
    """Канонический ключ места в реестре.

    Живой случай 04.12: одна полоса брала место ДВУМЯ ключами - имя раздела
    КАРМАНА (им берёт воркер) и область (им берёт каркас). Две записи =>
    место считалось дважды: при 4 живых агентах «свободных мест» показывало
    0, а при 5 живых второй бросок (каркас) отказывал => шестой агент не
    поднимался никогда (потолок 6 из D-266/D-267 работал как 5).

    Ключ канонический: раздел и область, отличающиеся только регистром, - одно
    и то же место. Заодно чинит старую машину: ключи приводятся к канону при
    чтении, поэтому две старые записи схлопываются в одну.
    """
    return str(section or "").strip().casefold()


def claims() -> dict:
    data = _read_json(SLOTS_FILE, {})
    out = {}
    now = time.time()
    for section, rec in (data.get("claims") or {}).items():
        if not isinstance(rec, dict):
            continue
        ts = float(rec.get("ts") or 0)
        if not ts or (now - ts) > CLAIM_TTL_SEC:
            continue          # заявка сгорела — место вернулось
        out[key(section)] = rec
    return out


def _effective_count(live: dict, cl: dict, exclude: str = "",
                       skip_reserved: bool = False) -> int:
    """Живые сессии + заявки, чья сессия ещё не появилась.

    `exclude` — раздел, чью собственную заявку не считаем: зарезервированный
    проект берёт место сам, как только машина освободится, иначе бронь
    заблокировала бы и его самого.

    `skip_reserved` — считать ли брони круга. Для своего (проекта круга) брони
    круга не мешают: круг не должен блокировать сам себя (живой случай 30.11).
    Для чужих (карусели «Матрицы РМЗ», Сарафана, МиниГена) бронь круга — это
    и есть «место занято», поэтому они считают все.
    """
    total = sum(len(v) for v in live.values())
    ex = key(exclude) if exclude else ""
    for section, rec in cl.items():
        if ex and key(section) == ex:
            continue
        if skip_reserved and rec.get("reserved"):
            continue
        area = rec.get("area") or ""
        if not live.get(area):
            total += 1
    return total


def claim(section: str, area: str = "", circle: bool = False) -> bool:
    """Взять место под сессию. False — места нет (потолок reached).

    `circle` — это проект круга: бронь круга его не блокирует (см.
    `_effective_count`).
    """
    if not _lock_acquire():
        # блокировку держит другой процесс — пробуем ещё раз shortly
        time.sleep(1.5)
        if not _lock_acquire():
            return False
    try:
        live = live_by_area()
        data = _read_json(SLOTS_FILE, {})
        cl = claims()
        limit = cap()
        sect = key(section)
        if _effective_count(live, cl, exclude=sect,
                            skip_reserved=circle) >= limit:
            return False
        cl[sect] = {"ts": time.time(), "area": area, "pid": os.getpid(),
                    "reserved": False, "section": str(section or "")}
        data["claims"] = cl
        data["cap"] = limit
        data["updated"] = time.time()
        _write_json(SLOTS_FILE, data)
        return True
    finally:
        _lock_release()


def reserve(section: str, area: str = "") -> bool:
    """Забронировать место за проектом (очередь круга).

    Резерв НЕ поднимает сессию и не считается живым агентом: он лишь не даёт
    другим забрать это место, пока круг не дойдёт до проекта. Срок жизни
    резерва — CLAIM_TTL: место в очереди не держится вечно.
    """
    if not _lock_acquire():
        time.sleep(1.5)
        if not _lock_acquire():
            return False
    try:
        data = _read_json(SLOTS_FILE, {})
        cl = claims()
        cl[key(section)] = {"ts": time.time(), "area": area, "pid": os.getpid(),
                            "reserved": True, "section": str(section or "")}
        data["claims"] = cl
        data["cap"] = cap()
        data["updated"] = time.time()
        _write_json(SLOTS_FILE, data)
        return True
    finally:
        _lock_release()


def release(section: str) -> None:
    """Отдать место (сессия не поднялась или уже учтена как живая)."""
    if not _lock_acquire():
        return
    try:
        data = _read_json(SLOTS_FILE, {})
        cl = claims()
        sect = key(section)
        if sect in cl:
            cl.pop(sect, None)
            data["claims"] = cl
            data["updated"] = time.time()
            _write_json(SLOTS_FILE, data)
    finally:
        _lock_release()


def status() -> dict:
    live = live_by_area()
    cl = claims()
    return {
        "cap": cap(),
        "live": live_count(live),
        "live_by_area": {k: len(v) for k, v in live.items()},
        "claims": cl,
        "free": max(0, cap() - _effective_count(live, cl)),
        "home": str(FLEET_HOME),
    }


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Слоты живых агентов на машине")
    ap.add_argument("--status", action="store_true", help="отчёт")
    ap.add_argument("--cap", type=int, default=0, help="выставить потолок")
    args = ap.parse_args()
    if args.cap:
        print("🟢 потолок живых агентов: %d" % set_cap(args.cap))
        return 0
    st = status()
    print("=" * 70)
    print("Потолок живых агентов на машине: %d" % st["cap"])
    print("Живых сессий: %d · свободно мест: %d" % (st["live"], st["free"]))
    for area, n in sorted(st["live_by_area"].items()):
        print("   %-14s %d" % (area, n))
    if st["claims"]:
        print("Заявки на место (сессия ещё не появилась):")
        for section, rec in sorted(st["claims"].items()):
            print("   %-14s область %-12s ts=%s" % (rec.get("section") or section,
                                                   rec.get("area") or "—",
                                                   int(rec.get("ts") or 0)))
    print("Каталог: %s" % st["home"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
