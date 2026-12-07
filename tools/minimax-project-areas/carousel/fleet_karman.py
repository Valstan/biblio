#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Канал промтов КАРМАНА для флота: прочитать корзину раздела и положить промт.

Канал библиотеки (`GET/POST /api/prompts`, токен `PROMPTS_INGEST_SECRET`) —
рабочий на ВСЕ разделы: читать корзину любого проекта и публиковать в неё
задание по обслуживанию (§16.1, §16.5). Раздельный канал (`/api/prompts/section`)
нужен только для архивации, и токены разделов выданы не у всех проектов —
поэтому опора флота — библиотечный канал и слитый PR.

⚠️ **Промт КАРМАНА #1369: публикация задания по обслуживанию может СЛИТЬСЯ с
прежней записью.** Правило пары КАРМАНА (`lib/prompts/pairing.ts`): заголовки
делят хотя бы два общих слова по стему, запись свежая (окно 3 часа) — текст
вливается в **прежнюю** запись, а новая не создаётся. В ответе `POST /api/prompts`
тогда `merged=true`, а `id` — **прежний**. Для круга это молчание: id уже в
списке «известных» у воркера ⇒ задание считается сделанным ⇒ проект не
получает работу (живой случай 05.12: 16:10 — обслуживание trener, 16:18 —
vMalmyzhe; нить проекта не запускалась ни разу).

Лечение — **три** вещи, и все обязательны:

  1. **Архив прежней записи раздела** (канал `/api/prompts/section`, токен
     раздела у программы есть). Архивная запись не кандидат на слияние —
     правило пары смотрит только живые записи.
  2. **Уникальный заголовок** на каждую публикацию (дата и номер выпуска):
     человек в корзине должен различать выпуски, а не видеть три одинаковых
     «Обслуживание проекта X».
  3. **Проверка `merged` в ответе**: `merged=true` — это не новая запись, а
     слив в старую ⇒ задание **не выдано** (в круге это отказ публикации).

Секреты — только из хранилища машины (`~/.brain_matrica/secrets.env`), никогда
из репозитория и не из аргументов (D-038).
"""
from __future__ import annotations

import json
import os
import re
import time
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


def publish(section: str, title: str, body: str) -> dict:
    """Положить промт в раздел корзины.

    Возвращает словарь: `id` (0 — не опубликован), `merged` (True — текст
    **слит в прежнюю запись**, новая запись не создана), `error` (причина).

    ⚠️ Промт КАРМАНА #1369: поле `merged` в ответе — это **не** деталь
    оформления. `merged=true` означает, что новая запись **не создана**: сервис
    влил текст в прежнюю (id остался прежним) ⇒ проект молча остался без
    работы. Вызывающий обязан трактовать `merged=true` как **отказ**.
    """
    out = {"id": 0, "merged": False, "error": ""}
    data, err = _request("POST", "/api/prompts",
                          {"project": section, "title": title, "body": body})
    if data is None:
        out["error"] = err
        return out
    if not isinstance(data, dict):
        out["error"] = "ответ без данных"
        return out
    # ⚠️ merged читаем ПЕРВЫМ: при сливе id — прежний, и его легко принять за
    # новую запись (именно так проект и молчал 05.12).
    out["merged"] = bool(data.get("merged"))
    pid = data.get("id")
    if not pid:
        for key in ("prompt", "prompts"):
            item = data.get(key)
            if isinstance(item, dict) and item.get("id"):
                pid = item["id"]
                break
            if isinstance(item, list) and item and isinstance(item[0], dict):
                pid = item[0].get("id")
                break
    try:
        out["id"] = int(pid or 0)
    except (TypeError, ValueError):
        out["id"] = 0
    if not out["id"]:
        out["error"] = out["error"] or "ответ без id"
    return out


def section_secret_name(section: str) -> str:
    """Имя секрета раздела: ``PROMPTS_TOKEN_<Раздел>`` (правило КАРМАНА).

    Правило — **как у сервиса** (`lib/prompts/section-auth.ts`,
    `sectionSecretName`): раздел в верхнем регистре, а всё, что не буква и не
    цифра, ⇒ один ``_``. Своя копия правила, а не выдумка: подставить чужое
    имя — значит положить токен не туда, и канал молча не откроется.

        trener   → PROMPTS_TOKEN_TRENER
        vMalmyzhe → PROMPTS_TOKEN_VMALMYZHE
    """
    cleaned = re.sub(r"[^A-Z0-9]+", "_", str(section or "").strip().upper())
    return "PROMPTS_TOKEN_%s" % cleaned


def section_token(section: str) -> str:
    """Токен раздела из хранилища машины (пусто — токена нет).

    ⚠️ Значение токена наружу не выходит: в журнал и в отчёт — только сам факт
    («токен есть»/«токена нет»).
    """
    return str(secrets().get(section_secret_name(section)) or "").strip()


#: Ответы сервиса на архив — человеческим языком.
ARCHIVE_REASONS = {
    400: "плохой id промта",
    401: "токен не принят сервисом",
    403: "токен не от того раздела",
    404: "промта в разделе нет",
    429: "сервис просит подождать",
    503: "канал не настроен (секрет раздела не выдан комнате сервиса)",
}


def archive_prompt(section: str, prompt_id: int) -> tuple:
    """Отправить промт раздела в архив (канал ``/api/prompts/section``).

    Возвращает ``(сделано, причина)``. Причина — **человеческим языком**, когда
    не сделано: молчание здесь означало бы, что запись будет висеть в корзине
    вечно (живой случай 05.12: 25 выполненных записей в корзине).

    ⚠️ Архив — это «сделано» (§16.1 канала раздела): проект архивирует промт
    **после выполнения** задания, а не «взял в работу».
    """
    token = section_token(section)
    if not token:
        return False, ("токена раздела %s нет (файл %s)"
                       % (section_secret_name(section), SECRETS_FILE))
    base = (secrets().get("PROMPTS_URL") or "").rstrip("/")
    if not base:
        return False, "адрес сервиса не задан (PROMPTS_URL)"
    body = json.dumps({"project": section, "id": int(prompt_id),
                       "archived": True}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(base + "/api/prompts/section", data=body,
                                 method="POST")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    req.add_header("Content-Type", "application/json")
    try:
        with _opener().open(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
            if resp.status != 200:
                return False, "HTTP %s%s" % (resp.status,
                                            ARCHIVE_REASONS.get(resp.status, ""))
            try:
                payload = json.loads(raw)
            except ValueError:
                payload = {}
            if isinstance(payload, dict) and payload.get("ok") is False:
                return False, str(payload.get("error") or "канал не принял архив")
            return True, ""
    except urllib.error.HTTPError as exc:
        return False, "HTTP %s%s" % (exc.code, ARCHIVE_REASONS.get(exc.code, ""))
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def maintenance_title(section: str, seq: int = 0, now: float = 0.0) -> str:
    """Заголовок задания по обслуживанию — **уникальный** на каждый выпуск.

    ⚠️ Промт КАРМАНА #1369: одинаковые заголовки («Обслуживание проекта X:
    безопасный рефакторинг без деградации функций») в корзине неразличимы, а
    правило пары КАРМАНА по ним и склеивает выпуски. Дата и номер выпуска в
    заголовке делают каждый выпуск видимым человеком; **само склеивание**
    закрывает архив прежней записи (`archive_prompt`), а `merged` в ответе —
    последняя проверка.
    """
    stamp = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
    return ("Обслуживание проекта %s: безопасный рефакторинг без деградации функций "
            "(выпуск %s, №%d)" % (section, stamp, int(seq or 0)))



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
       base_branch)
    return title, body
