#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Круг флота: реестр проектов, порядок очереди и план выдачи слотов (D-267).

Канон — `brain_matrica/docs/NIGHT_MODE.md` §16:
  * §16.1 — единственный источник заданий — разделы КАРМАНА, по разделу на проект;
  * §16.2 — по одному промту на проект; порядок — по корзине: первым идёт проект,
    у которого промты ждут дольше;
  * §16.3 — потолок 6 общий по машине (живые сессии), не «на проект»;
  * §16.4 — реестр круга один: `brain_matrica/.claude/fleet/fleet.json`
    (дублировать его в другом файле нельзя);
  * §16.5 — корзина пуста ⇒ Управляющий кладёт в корзину задание по обслуживанию.

Здесь только чистые функции — без сети и без базы: их проверяет
`test_fleet_circle.py`. Сеть и процессы — в `fleet_carousel.py`.
"""
from __future__ import annotations

import json
from pathlib import Path

#: Канон реестра круга — в репозитории Мозга (единственный источник, §16.4).
REGISTRY_CANON = Path(r"D:\valstan\REPO\brain_matrica\.claude\fleet\fleet.json")


def load_registry(path: str = "") -> dict:
    """Реестр круга. Путь можно перекрыть (тест, другой checkout)."""
    target = Path(path) if path else REGISTRY_CANON
    data = json.loads(target.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("реестр круга: ожидался объект")
    data.setdefault("projects", [])
    data.setdefault("cap", 6)
    return data


def sections(registry: dict) -> list:
    """Разделы КАРМАНА круга — в порядке реестра."""
    out = []
    for p in registry.get("projects") or []:
        name = (p.get("section") or "").strip()
        if name:
            out.append(name)
    return out


def project(registry: dict, section: str) -> dict:
    for p in registry.get("projects") or []:
        if (p.get("section") or "").strip() == section:
            return p
    return {}


def created_at(prompt: dict) -> str:
    """Метка времени промта (из корзины)."""
    return str(prompt.get("createdAt") or prompt.get("created_at") or "")


def pending(basket: dict, section: str) -> list:
    """Живые промты раздела, отсортированные: сначала те, что ждут дольше."""
    data = basket.get(section) or {}
    items = [p for p in (data.get("prompts") or []) if p.get("id")]
    return sorted(items, key=lambda p: (created_at(p), int(p.get("id") or 0)))


def oldest_wait(basket: dict, section: str) -> str:
    """Метка времени самого давнего живого промта раздела ('' — промтов нет)."""
    items = pending(basket, section)
    return created_at(items[0]) if items else ""


def priority(registry: dict, section: str) -> int:
    """Приоритет проекта (его задаёт владелец в реестре). 0 — приоритета нет."""
    try:
        return int((project(registry, section).get("priority") or 0))
    except (TypeError, ValueError):
        return 0


def circle_order(registry: dict, basket: dict) -> list:
    """Порядок круга.

    §16.2: «первым идёт проект, у которого промты ждут дольше». Владелец может
    назначить проекту приоритет (`priority` в реестре) — тогда он идёт раньше
    этого правила, а остальные крутятся по времени ожидания: очередь не должна
    копиться у одного проекта, пока другие ждут.

    Разделы без живых промтов идут после (их место — обслуживание, §16.5) и
    сохраняют порядок реестра: реестр — это список владельца, его не переставляем.
    """
    order = sections(registry)

    def key(section: str):
        pr = priority(registry, section)
        return (0 if pr else 1, pr, oldest_wait(basket, section), order.index(section))

    with_prompts = [s for s in order if pending(basket, s)]
    without = [s for s in order if not pending(basket, s)]
    with_prompts.sort(key=key)
    return with_prompts + without


def plan(registry: dict, basket: dict, busy: set, live_total: int,
         cap: int = 0) -> list:
    """Кому дать место сейчас.

    `busy` — разделы, у которых уже есть живой агент (сессия или воркер).
    `live_total` — живых сессий на машине (все проекты, §16.3).
    Возвращает список разделов, которым надо поднять агента (по одному промту).
    """
    limit = int(cap or registry.get("cap") or 6)
    free = limit - int(live_total or 0)
    out = []
    if free <= 0:
        return out
    for section in circle_order(registry, basket):
        if free <= 0:
            break
        if section in (busy or set()):
            continue
        if not pending(basket, section):
            continue
        out.append(section)
        free -= 1
    return out


def maintenance_targets(registry: dict, basket: dict, busy: set,
                        live_total: int, cap: int = 0) -> list:
    """Кому дать место, когда корзина пуста (§16.5).

    Корзина пуста ⇒ разделов с живыми промтами нет ⇒ Управляющий публикует в
    корзину задание по безопасному обслуживанию и занимает место. Порядок —
    как в круге: по реестру владельца.
    """
    limit = int(cap or registry.get("cap") or 6)
    free = limit - int(live_total or 0)
    out = []
    if free <= 0:
        return out
    for section in sections(registry):
        if free <= 0:
            break
        if section in (busy or set()):
            continue
        if pending(basket, section):
            continue          # у проекта есть живые промты — обслуживание не нужно
        out.append(section)
        free -= 1
    return out
