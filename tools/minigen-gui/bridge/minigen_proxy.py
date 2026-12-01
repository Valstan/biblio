"""Прокси окна и фонового режима: сверка с реестром машины (промт КАРМАНА #499).

Заказ владельца (01.12.2026, ночь): «окно стартует с чужим прокси: лаунчер не
читает реестр прокси, и нитки внутри окна падают с 10061». Живой случай: вкладка
агента внутри окна упала с «сеть/вендор недоступен: <urlopen error [WinError
10061] Подключение не установлено, т.к. конечный компьютер отверг запрос на
подключение>», и смену вытаскивали перезапуском окна **с прокси, заданным
руками**. Канал вендора при этом работал напрямую — виновато было унаследованное
окружение, а не вендор.

Что здесь и почему:

- **источник правды — реестр прокси машины**:
  `%LOCALAPPDATA%\\mcode-web\\proxy-env.json` (`HTTP_PROXY`, `HTTPS_PROXY`,
  `ALL_PROXY`, `NO_PROXY`). Его пишет сетевой сторож, когда меняет путь: там
  лежит тот прокси, который **сейчас жив**;
- **окно и фоновый режим не задают прокси** — они наследуют переменные
  окружения того, кто их запустил. В сессии владельца там может лежать мёртвый
  прокси (Happ выключен) ⇒ вендор недоступен;
- **правило**: переменные приводятся к реестру. Если реестра нет или прокси из
  реестра не отвечает — переменные **обнуляются**, и программа идёт напрямую
  (вендор доступен без прокси).

⚠️ **Функцию снимать нельзя** (заказ владельца): в машине с живым VPN всегда
обнулять прокси — отрезать доступ. Поэтому решение — **сверка с реестром**, а не
«гашение».

⚠️ **Две половины правила — обе обязательны** (живая проба 01.12.2026):

1. **переменные окружения** (`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`/`NO_PROXY`);
2. **opener urllib**. `urllib.request.urlopen` строит `ProxyHandler` **один раз
   на процесс**, и адрес прокси в нём замирает навсегда. Поэтому сменить
   переменные окружения после первого запроса — **ничего не значит**:

   | проба (вендор, `agent.minimax.io`) | результат |
   |---|---|
   | мёртвый прокси `127.0.0.1:10808` в окружении | `WinError 10061` |
   | те же переменные, заменённые на живой `127.0.0.1:11081` | **всё тот же `10061`** |
   | те же переменные + пересобранный opener | вендор отвечает (код ответа) |

   Значит одной правки переменных мало: после сверки opener **пересобирается**.

⚠️ **Windows и системный прокси.** Если переменных нет вовсе, `urllib` на
Windows берёт прокси из системных настроек (`HKCU\\...\\Internet Settings`) — и
«идём напрямую» не получается. Поэтому в режиме «напрямую» переменные
`HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` убираются, а `NO_PROXY` ставится `*`:
тогда прокси не применяется ни к одному адресу (живая проба: с `NO_PROXY=*`
вендор отвечает и без прокси).

Где применяется (одно место — мост программы):

- `minigen_bridge.main()` — при старте **окна** и **фонового режима**;
- `minigen_agent._post_json` — перед каждым запросом к модели (прокси мог
  умереть или смениться, пока окно открыто);
- `minigen_daemons._child_env` — демоны фонового режима наследуют то же
  окружение.

Мост — общий предок окна и фонового режима (окно поднимает мост как
дочерний процесс), поэтому правило применяется один раз и в одном месте.
"""

from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

#: Переменные прокси, которыми правит программа.
PROXY_VARS = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")

#: Те же переменные в нижнем регистре — их тоже читают часть библиотек.
LOWER_VARS = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")

#: Реестр прокси машины (его пишет сетевой сторож).
REGISTRY_NAME = "proxy-env.json"

#: Путь к реестру можно переопределить — для проверок и для машин, где реестр
#: лежит не в `%LOCALAPPDATA%`.
REGISTRY_ENV = "MINIGEN_PROXY_REGISTRY"

#: `NO_PROXY` по умолчанию: локальные адреса мимо прокси (как пишет сторож).
DEFAULT_NO_PROXY = "localhost,127.0.0.1,::1"

#: Таймаут проверки порта. Порт на loopback отвечает мгновенно (рукопожатие
#: делает ядро), а на закрытый Windows отвечает отказом — ждать дольше нечего.
PROBE_TIMEOUT_S = 0.3

#: Куда ходит проба вендора, когда её просят (публичный адрес, без секретов).
DEFAULT_PROBE_URL = "https://agent.minimax.io/minimax-cloud/api/v1/signin/status"


# ─────────────────────────────────────────────────────────────── где реестр

def registry_path() -> Path:
    """Путь к реестру прокси машины.

    ⚠️ Переопределение переменной окружения — только для проверок и для
    нестандартных машин; обычный путь — `%LOCALAPPDATA%\\mcode-web`.
    """
    override = str(os.environ.get(REGISTRY_ENV) or "").strip()
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA") or str(Path.home())
    return Path(local) / "mcode-web" / REGISTRY_NAME


def read_registry(path: Path | None = None) -> dict[str, str]:
    """Прочитать реестр прокси (пусто — реестра нет или он битый).

    В реестре интересуют только четыре переменные прокси: всё остальное —
    чужая забота.
    """
    target = Path(path) if path is not None else registry_path()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, str] = {}
    for name in PROXY_VARS:
        value = data.get(name)
        if value is None:
            continue
        text = str(value).strip()
        if text:
            out[name] = text
    return out


# ────────────────────────────────────────────────────────── живой ли прокси

def proxy_port(url: str) -> int:
    """Порт из адреса прокси (0 — разобрать не удалось)."""
    text = str(url or "").strip()
    if not text:
        return 0
    tail = text.split("://", 1)[-1]
    hostport = tail.split("/")[0]
    try:
        return int(hostport.rsplit(":", 1)[-1])
    except (ValueError, IndexError):
        return 0


def port_alive(port: int, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """Отвечает ли локальный порт прокси.

    Проверка чистая, на сокетах: connect к порту отвечает ⇔ порт слушают. Ни
    процессов, ни окон (окна мигали — lesson 23.11).
    """
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def _alive(url: str, ports: dict[int, bool] | None = None) -> bool:
    """Жив ли прокси по адресу (порт разобран и отвечает).

    ⚠️ Каждый порт проверяется **один раз**: `HTTP_PROXY`, `HTTPS_PROXY` и
    `ALL_PROXY` на машине владельца указывают на один и тот же порт, а лишние
    connect'ы к прокси лишь занимают его очередь.
    """
    port = proxy_port(url)
    if not port:
        return False
    if ports is None:
        return port_alive(port)
    if port not in ports:
        ports[port] = port_alive(port)
    return bool(ports[port])


# ─────────────────────────────────────────────────────────────── решение

def decide(registry: dict[str, str] | None = None) -> dict[str, Any]:
    """Что делать с переменными прокси: взять из реестра или идти напрямую.

    Правило (одно, без исключений):

    - **реестра нет** → переменные обнуляются, программа идёт напрямую;
    - **прокси из реестра не отвечает** → то же самое: мёртвый прокси не
      используется (вендор доступен без прокси);
    - **прокси из реестра жив** → переменные приводятся к реестру.

    `NO_PROXY` в режиме «напрямую» — `*`: на Windows иначе `urllib` подхватит
    системный прокси из настроек Windows и «прямо» выйдет не совсем прямо.
    """
    reg = read_registry() if registry is None else dict(registry or {})
    dead: list[str] = []
    result: dict[str, Any] = {"registry": dict(reg), "dead": dead,
                              "registry_path": str(registry_path())}

    http = reg.get("HTTP_PROXY") or ""
    https = reg.get("HTTPS_PROXY") or ""
    socks = reg.get("ALL_PROXY") or ""
    socks_dead = False
    ports: dict[int, bool] = {}

    if http and not _alive(http, ports):
        dead.append("HTTP_PROXY (%s)" % http)
        http = ""
    if https and not _alive(https, ports):
        dead.append("HTTPS_PROXY (%s)" % https)
        https = ""
    if socks and not _alive(socks, ports):
        dead.append("ALL_PROXY (%s)" % socks)
        socks = ""
        socks_dead = True

    if not http and not https:
        # Реестра нет или прокси из него мёртв ⇒ идём напрямую.
        result["source"] = "direct"
        result["proxy"] = {"NO_PROXY": "*"}
        if dead:
            result["why"] = ("прокси из реестра не отвечает (%s) — иду напрямую"
                             % ", ".join(dead))
        elif not reg:
            result["why"] = "реестра прокси нет — иду напрямую"
        else:
            result["why"] = "в реестре нет прокси — иду напрямую"
        return result

    # Живой прокси: переменные — как в реестре. `HTTPS_PROXY` без отдельной
    # записи берёт тот же адрес (сторож пишет оба из одного пути).
    if not https:
        https = http
    result["source"] = "registry"
    result["proxy"] = {"HTTP_PROXY": http, "HTTPS_PROXY": https,
                       "ALL_PROXY": socks,
                       "NO_PROXY": reg.get("NO_PROXY") or DEFAULT_NO_PROXY}
    result["why"] = "прокси из реестра: %s%s" % (
        http, "; socks не отвечает — отброшен" if socks_dead else "")
    return result


def apply_env(values: dict[str, str]) -> dict[str, str]:
    """Привести переменные окружения к решению.

    Лишние переменные прокси **убираются** (наследование — не наследуется),
    нужные — ставятся в обоих регистрах (часть библиотек читает нижний).
    """
    wanted = {name: str(values.get(name) or "") for name in PROXY_VARS}
    for name in PROXY_VARS:
        value = wanted.get(name) or ""
        for key in (name, name.lower()):
            if value:
                os.environ[key] = value
            else:
                os.environ.pop(key, None)
    return wanted


def rebuild_opener() -> None:
    """Пересобрать opener `urllib` — иначе новые переменные не подействуют.

    ⚠️ `urlopen` держит глобальный opener, а тот — `ProxyHandler` с адресом
    прокси, снятым при первом построении. Без пересборки переменные окружения
    после первого запроса — как будто их нет (живая проба 01.12.2026).
    """
    urllib.request.install_opener(urllib.request.build_opener())


def reconcile(registry: dict[str, str] | None = None) -> dict[str, Any]:
    """Сверить прокси с реестром и привести к нему окружение процесса.

    Возвращает отчёт: что было в реестре, что стало в окружении, почему.
    """
    decision = decide(registry)
    decision["applied"] = apply_env(decision["proxy"])
    rebuild_opener()
    decision["process"] = {name: os.environ.get(name, "") for name in PROXY_VARS}
    return decision


def state() -> dict[str, Any]:
    """Состояние прокси: реестр, окружение процесса, решение.

    Для окна и отчёта: видно, где разошлись реестр и процесс.
    """
    reg = read_registry()
    decision = decide(reg)
    return {"registry": reg, "registry_path": str(registry_path()),
            "process": {name: os.environ.get(name, "") for name in PROXY_VARS},
            "decision": decision}


# ──────────────────────────────────────────────────────────────── проба сети

def probe(url: str = DEFAULT_PROBE_URL, timeout: int = 25) -> dict[str, Any]:
    """Проверить вендора **текущими** переменными окружения.

    Возвращает фактический код ответа (или текст ошибки). Через мёртвый прокси
    кода нет вовсе — только `WinError 10061`.
    """
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"ok": True, "code": int(resp.status), "url": url}
    except urllib.error.HTTPError as exc:      # noqa: PERF203 — код важен
        return {"ok": True, "code": int(exc.code), "url": url,
                "note": "вендор ответил (код не 2xx)"}
    except Exception as exc:  # noqa: BLE001 — сеть не ответила
        return {"ok": False, "code": 0, "url": url, "error": str(exc)}


def _main(argv: list[str]) -> int:
    """Командная строка: показать решение и (по желанию) код ответа вендора."""
    args = list(argv or [])
    report = reconcile()
    out: dict[str, Any] = {"decision": report}
    if "--probe" in args:
        out["probe"] = probe()
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(_main(sys.argv[1:]))
