#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Канал промтов КАРМАНА для флота: прочитать корзину раздела и положить промт.

Канал библиотеки (`GET/POST /api/prompts`, токен `PROMPTS_INGEST_SECRET`) —
рабочий на ВСЕ разделы: читать корзину любого проекта и публиковать в неё
задание по обслуживанию (§16.1, §16.5). Раздельный канал (`/api/prompts/section`)
нужен только для архивации, и токены разделов выданы не у всех проектов —
поэтому опора флота — библиотечный канал и слитый PR.

Секреты — только из хранилища машины (`~/.brain_matrica/secrets.env`), никогда
из репозитория и не из аргументов (D-038).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

SECRETS_FILE = Path.home() / ".brain_matrica" / "secrets.env"


def secrets() -> dict:
    """PROMPTS_URL / PROMPTS_INGEST_SECRET из хранилища машины."""
    out = {}
    try:
        raw = SECRETS_FILE.read_text(encoding="utf-8")
    except OSError:
        return out
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    if not out.get("PROMPTS_URL"):
        # тот же самый КАРМАН — релей Телефона (дублировать координату незачем)
        out["PROMPTS_URL"] = out.get("HOTLINE_RELAY_URL") or ""
    return out


def _opener() -> urllib.request.OpenerDirector:
    # прокси из переменных окружения на этой машине бывает мёртвым (G690)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _request(method: str, path: str, body: dict = None):
    sec = secrets()
    base = (sec.get("PROMPTS_URL") or "").rstrip("/")
    token = sec.get("PROMPTS_INGEST_SECRET") or ""
    if not base or not token:
        return None, "нет PROMPTS_URL/PROMPTS_INGEST_SECRET в %s" % SECRETS_FILE
    url = base + path
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with _opener().open(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            try:
                return json.loads(raw), ""
            except ValueError:
                return {"raw": raw}, ""
    except urllib.error.HTTPError as exc:
        return None, "HTTP %s" % exc.code
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)


def read_section(section: str, archived: bool = False):
    """Живые (или архивные) промты раздела. None — канал не ответил."""
    path = "/api/prompts?project=%s%s" % (section, "&archived=1" if archived else "")
    data, err = _request("GET", path)
    if data is None:
        return None, err
    return data, ""


def publish(section: str, title: str, body: str):
    """Положить промт в раздел корзины. Возвращает (id, ошибка)."""
    data, err = _request("POST", "/api/prompts",
                          {"project": section, "title": title, "body": body})
    if data is None:
        return 0, err
    if isinstance(data, dict):
        pid = data.get("id")
        if pid:
            return int(pid), ""
        for key in ("prompt", "prompts"):
            item = data.get(key)
            if isinstance(item, dict) and item.get("id"):
                return int(item["id"]), ""
            if isinstance(item, list) and item and isinstance(item[0], dict):
                return int(item[0].get("id") or 0), ""
    return 0, "ответ без id"


def maintenance_prompt(section: str, title: str, repo: str, clone: str,
                       base_branch: str) -> tuple:
    """Текст задания по безопасному обслуживанию (§16.5).

    Инвариант §4 действует на всём этом: функциональность не убывает, функцию
    нельзя убрать — только заменить рабочей заменой; снять функцию может
    только владелец. Прод, секреты, DNS, доступы, снос — только по слову
    владельца (§6). Работа — только через ветку и PR (§5.1).
    """
    body = """# Безопасное обслуживание проекта «%s»

**Проект:** %s
**Репозиторий:** %s
**Рабочая папка:** %s
**Базовая ветка:** %s

Задание поставил Управляющий сам: живых заявок в корзине раздела нет, а проект
не должен простаивать. Сделай безопасное обслуживание — и только его.

## Что делать

1. **Исправления кода.** Найди настоящие ошибки: необработанные края, неверные
   условия, гонки, неверное освобождение ресурсов, исключения, которые глотают
   ошибку молча. Каждое исправление — с причиной, а не «на вкус».
2. **Выявление ошибок и дублей.** Мёртвый код, две реализации одного и того же,
   расхождения между копиями одного модуля, одинаковая логика в разных местах.
   Сведи к одному месту — но так, чтобы поведение не изменилось.
3. **Безопасный рефакторинг.** Перенос, слияние, переписывание модуля с тем же
   внешним поведением. Не меняй публичные контракты без нужды.

## Чего НЕ делать (границы §6, инвариант §4)

- **Функциональность не убывает.** Ничего не выключай, не упрощай «на глаз»,
  не убирай фичи, не меняй поведение «на будущее». Любой рефакторинг — с тем же
  внешним поведением. Снять или убрать функцию может только владелец.
- **Прод, секреты, DNS, доступы, снос, чужие репозитории, деньги и лимиты —
  только по слову владельца.** Ничего из этого не трогай.
- **Не трогай чужие правки** и не включай в свой коммит то, что не твоё.

## Как оформить

- Один PR — одна тема. Ветка от свежего `%s`: `git checkout -b
  refactor/<короткий-слаг> %s`.
- В теле PR обязательно напиши строку **«Промт КАРМАНА #<номер>»** — номер
  стоит в шапке этого задания — и границы (файлы/задача): по ней Управляющий
  ищет выполнение.
- Прямой push в `%s` запрещён. Дождись регистрации проверки твоего PR
  (`gh pr checks` показывает её, а не «no checks reported»), прогони
  `gh pr checks --watch` и читай ВЫВОД, а не код выхода. Красный — чинить.
- Зелёный — `gh pr merge --squash` **без** `--delete-branch` (в связке с
  `--squash` он сносит рабочее дерево). Ветку сноси сам после мержа.
- Проверка функций не убыла — приложи в тело PR, что именно проверил и чем.
- Все финальные сообщения и сводки — на русском.
""" % (section, section, repo, clone, base_branch, base_branch, base_branch,
       base_branch, base_branch)
    return title, body
