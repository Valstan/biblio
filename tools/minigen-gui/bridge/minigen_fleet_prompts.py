"""Живые промты разделов круга — по **токену раздела** (D-268).

Заказ владельца (30.11): в колонке «Промты» вкладки «Флот» было пусто, а
владелец жаловался — «промты есть, их не видно». Причина была простая: окно
не ходило в КАРМАН за разделом, а ждало корзину, которую никто не приносил.

Что делает этот модуль:

- читает файл секретов Мозга (`%USERPROFILE%\\.brain_matrica\\secrets.env`);
- берёт из него **токен раздела** (`PROMPTS_TOKEN_<Раздел>`) и адрес сервиса
  (`PROMPTS_URL`);
- спрашивает канал раздела: `GET /api/prompts/section?project=<Раздел>`;
- отдаёт **номера** живых промтов и их заголовки.

⚠️ **Значение токена наружу не уходит**: ни в ответ моста, ни в окно, ни в
журнал, ни в файл репозитория. В полезной нагрузке — только номера промтов и
человеческое пояснение, если канал не ответил.

⚠️ **Токен раздела — по правилу КАРМАНА**: `PROMPTS_TOKEN_<Раздел>`, где имя
раздела переведено в верхний регистр, а всё, что не буква и не цифра, —
одиночный `_` (`vMalmyzhe` → `PROMPTS_TOKEN_VMALMYZHE`). Своя копия правила,
а не выдумка: подставить чужое имя — значит не открыть канал.

⚠️ **Прокси из окружения не используется** (урок G690): мёртвый прокси
(выключенный Happ) роняет запрос. Вернуть прокси можно
`KARMAN_USE_ENV_PROXY=1`.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

#: Файл секретов Мозга на этой машине (в репозитории секретов быть не может —
#: D-038). Путь перекрывается переменной окружения `MINIGEN_FLEET_SECRETS`.
DEFAULT_SECRETS = ".brain_matrica/secrets.env"

#: Имя переменной с адресом сервиса.
URL_KEY = "PROMPTS_URL"

#: Шаблон имени секрета раздела (правило КАРМАНА — `sectionSecretName`).
TOKEN_PREFIX = "PROMPTS_TOKEN_"

#: Сколько ждём сервис (секунды).
TIMEOUT = 30

#: Коды ответа — человеческим языком.
REASONS = {
    400: "сервис не принял запрос",
    401: "токен раздела не принят сервисом",
    403: "токен не от того раздела",
    404: "нет такого адреса у сервиса",
    429: "сервис просит подождать",
    500: "сервис ошибся",
    503: "сервис не выдал секрет разделу",
}


def secrets_path():
    """Путь к файлу секретов (путь перекрывается окружением)."""
    env = (os.environ.get("MINIGEN_FLEET_SECRETS") or "").strip()
    if env:
        return os.path.abspath(env)
    return os.path.join(os.path.expanduser("~"), DEFAULT_SECRETS)


def read_secrets() -> dict[str, str]:
    """Прочитать файл секретов: `{имя: значение}`.

    Битый или отсутствующий файл — **не** ошибка: возвращается пустой
    словарь, а вызывающий говорит словами, что токена нет.
    """
    out: dict[str, str] = {}
    try:
        with open(secrets_path(), "r", encoding="utf-8-sig") as fh:
            raw = fh.read()
    except OSError:
        return out
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def section_secret_name(section: str) -> str:
    """Имя секрета раздела: `PROMPTS_TOKEN_<Раздел>` (правило КАРМАНА)."""
    cleaned = re.sub(r"[^A-Z0-9]+", "_", str(section or "").strip().upper())
    return TOKEN_PREFIX + cleaned


def section_token(section: str) -> str:
    """Токен раздела (значение) — или пусто, если его нет.

    ⚠️ Значение **не печатается и не уходит в ответ**: наружу уходит только
    сам факт «токен есть».
    """
    return str(read_secrets().get(section_secret_name(section)) or "").strip()


def base_url() -> str:
    """Адрес сервиса КАРМАНА (пусто — адрес не задан)."""
    return str(read_secrets().get(URL_KEY) or "").strip().rstrip("/")


def _opener():
    """Открывалка без прокси из окружения (урок G690)."""
    if (os.environ.get("KARMAN_USE_ENV_PROXY") or "").strip() in ("1", "true", "yes"):
        return urllib.request.build_opener()
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def http_get_json(url: str, token: str) -> tuple[int, dict[str, Any]]:
    """Один запрос канала раздела: (код, ответ).

    ⚠️ Это **единственное** место, где модуль ходит в сеть: тесты подменяют
    именно эту функцию — сети в тестах нет.
    """
    req = urllib.request.Request(url, method="GET")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    try:
        with _opener().open(req, timeout=TIMEOUT) as resp:
            raw = resp.read().decode("utf-8", "replace")
            code = resp.status
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            raw = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 — тело ответа не важно
            raw = ""
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return 0, {"error": "сеть недоступна: %s" % (reason,)}
    payload: dict[str, Any] = {}
    if raw:
        try:
            loaded = json.loads(raw)
            payload = loaded if isinstance(loaded, dict) else {"prompts": loaded}
        except ValueError:
            payload = {}
    return code, payload


def read_section(section: str) -> tuple[list[dict[str, Any]], str]:
    """Живые промты раздела: (промты, причина ошибки).

    Причина — пустая строка, когда канал ответил. Ошибка **не** роняет
    чтение: пустой список и человеческое пояснение.
    """
    name = str(section or "").strip()
    if not name:
        return [], "пустой раздел"
    token = section_token(name)
    if not token:
        return [], ("токена раздела %s нет (файл %s)"
                    % (section_secret_name(name), secrets_path()))
    base = base_url()
    if not base:
        return [], ("адрес сервиса не задан (%s в файле %s)"
                    % (URL_KEY, secrets_path()))
    url = "%s/api/prompts/section?project=%s" % (
        base, urllib.parse.quote(name, safe=""))
    code, payload = http_get_json(url, token)
    if code != 200:
        reason = str(payload.get("error") or "")
        return [], reason or REASONS.get(code, "HTTP %s" % code)
    prompts = payload.get("prompts")
    if not isinstance(prompts, list):
        return [], "ответ канала не разобран"
    out: list[dict[str, Any]] = []
    for item in prompts:
        if not isinstance(item, dict):
            continue
        try:
            pid = int(item.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if not pid:
            continue
        out.append({"id": pid, "title": str(item.get("title") or ""),
                    "created_at": str(item.get("created_at") or "")})
    return out, ""


def read_basket(sections) -> dict[str, dict[str, Any]]:
    """Живые промты каждого раздела: `{раздел: {prompts, error}}`.

    Форма — та же, что у круга флота (`fleet_carousel.read_basket`), поэтому
    окно читает корзину одинаково, откуда бы она ни пришла.
    """
    out: dict[str, dict[str, Any]] = {}
    for section in sections or []:
        name = str(section or "").strip()
        if not name:
            continue
        prompts, error = read_section(name)
        out[name] = {"prompts": prompts, "error": error}
    return out
