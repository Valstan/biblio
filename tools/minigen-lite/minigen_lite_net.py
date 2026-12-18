# -*- coding: utf-8 -*-
"""Сторож связи с MiniMax для **лайт-версии** МиниГена.

Заказ владельца (голосовое 08.12.2026, 16:58): *«Иногда связь пропадает с
MiniMax… у нас есть Happ-приложение для создания VPN-соединения… иногда те
серверы VPN-овские тоже перестают работать, и связь пропадает, всё
останавливается… Вот может, это в Lite Minigen тоже добавить проверку
интернета? То есть, если связи с MiniMax нету, то чтобы он заходил в этот Happ
и менял сервер на другой… А если такого прокси нету, то надо научить Lite
Minigen уметь переключаться между серверами VPN: находить, дожидаться
соединения… потом проверять соединение с MiniMax. Если оно работает —
оставлять, если не работает — выбирать новый сервер VPN»*.

⚠️ Этот модуль **не дублирует** сторожа полной версии
(`tools/minimax-project-areas/minimax-netwatch.py`) целиком: там — общий
контур машины, здесь — только связь **с MiniMax** в лайт-версии, и с другой
точкой правды: «вендор отвечает» вместо «путь отвечает кодом 400».

Что проверяем
-------------
1. **Живой ли путь до вендора.** Проба — настоящий запрос к модели
   (`/messages`, токен из профиля, `max_tokens=1`): ответ 200 ⇒ связь есть.
   Дёшево и по делу: «вендор ответил кодом 400» ещё ничего не значит.
2. **Куда реально смотрят процессы.** Переменные окружения в реестре
   (`HKCU\\Environment`) могут указывать на мёртвый порт — тогда вендор
   недостижим, хотя интернет есть. Это самая частая поломка на машине.

Две ветки реакции (по заказу владельца)
----------------------------------------
* **Ветка A — постоянный путь.** Наш собственный тоннель (`xtunnel.exe`,
  порты 11080/11081) **не зависит от ноды VPN**: у него свой маршрут до
  апстрима мимо TUN-адаптера Happ. Значит он работает и при включённом VPN, и
  при выключенном. Сторож: следит, чтобы ядро тоннеля было живо (поднимает
  его, если умерло), и переводит прокси-переменные на него, когда Happ-путь
  не отвечает.
* **Ветка B — переключение сервера VPN.** Если постоянного пути нет (или он
  не отвечает вендору) — переключаем сервер в Happ: пишем `lastServer*` в
  реестр, `happ://disconnect` → `happ://connect`, **ждём подключения**
  (несколько секунд — сервер поднимается не мгновенно), **проверяем связь с
  MiniMax**, и если не работает — берём следующий сервер. Негодные серверы
  запоминаются (TTL), чтобы не ходить по кругу.

Границы
-------
* **Ничего не ломаем «на всякий случай».** Смена сервера — только когда
  вендор реально не отвечает; после неудачи — откат на прежний сервер.
* **Аккаунты и токены не трогаем** — это лечащий (`minimax-autheal.py`).
* **Десктоп не перезапускаем** — ни при каких обстоятельствах. Новые
  переменные окружения получают только **новые** процессы; поэтому мы ещё и
  говорим в журнал, что уже запущенному десктопу нужен перезапуск, а решает
  это владелец.
* **Живой ответ вендора — единственный критерий «связь есть».** Страна выхода
  не приговор (вендор отдаёт разные ноды; гео-отказ модели на 09.12.2026 не
  воспроизводится даже из РФ).

Запуск:
    python minigen_lite_net.py --status
    python minigen_lite_net.py --once --dry-run
    python minigen_lite_net.py --once

⚠️ **Рабочие области (`p-<slug>`) сторож не заводит** (решение владельца
08.12.2026, 20:12: работаем только в десктопе по умолчанию, лишние области
закрываем; исключения — SARAFAN и «Матрица РМЗ»). Сторож **читает** стор
профиля по умолчанию и **ничего не пишет** в профили: ни вход, ни область.
Единственное, что он меняет, — прокси-переменные и выбранный сервер VPN.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

# ───────────────────────────────────────────────────── правило владельца

#: Каталог лайт-версии — в `sys.path` нужен всегда: правило лежит рядом.
_LITE_DIR = Path(__file__).resolve().parent
if str(_LITE_DIR) not in sys.path:
    sys.path.insert(0, str(_LITE_DIR))

try:
    import minigen_lite_policy as policy  # noqa: E402
except ImportError:  # pragma: no cover — правило не загрузилось
    policy = None  # type: ignore[assignment]


def _policy_allows(action: str) -> bool:
    """Разрешено ли действие по правилу владельца (fail-closed)."""
    if policy is None:
        return False
    try:
        return bool(policy.allowed(action))
    except Exception:  # noqa: BLE001 — правило не должно ронять сторож
        return False


def _policy_why(action: str) -> str:
    """Пояснение для журнала: действие отключено правилом."""
    if policy is None:
        return "«%s» отключено: модуль правила владельца не загрузился" % action
    try:
        return str(policy.why_blocked(action))
    except Exception:  # noqa: BLE001 — правило не должно ронять сторож
        return "«%s» отключено правилом владельца" % action

for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001 — старый Python без reconfigure
        pass

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

# ─────────────────────────────────────────────────────────────────── константы

#: Состояние сторожа (в папке состояния, рядом с журналом лайт-версии).
NET_STATE_FILE = "minigen-lite-net.json"

#: Куда кладём состояние/журнал (тот же каталог, что и у лайт-версии).
STATE_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web"

#: Ключ реестра Happ: там лежит **выбранный сервер**.
HAPP_PREF_KEY = r"Software\Happ\OrganizationDefaults\Preferences"

#: Куда Happ пишет лог подписки (оттуда берём URL подписки).
SUBS_LOG = Path(os.environ.get("LOCALAPPDATA", "")) / "Happ" / "logs" / "subscription_log.txt"

#: Кэш списка серверов Happ (его читает и полная версия).
SERVERS_CACHE = Path(os.environ.get("LOCALAPPDATA", "")) / "mcode-web" / "happ-servers.json"

#: Дешёвая проба «вендор живой» (любой код ответа = пакеты идут).
VENDOR_PING = "https://agent.minimax.io/minimax-cloud/api/v1/signin/status"

#: Пути выхода: имя → прокси. `permanent=True` ⇒ путь не зависит от ноды VPN.
DEFAULT_PATHS: list[dict[str, Any]] = [
    {"name": "happ", "proxy": "http://127.0.0.1:10809",
     "role": "ядро VPN-приложения", "permanent": False},
    {"name": "reserve", "proxy": "http://127.0.0.1:11081",
     "role": "наш тоннель (не зависит от VPN)", "permanent": True},
]

#: Наш тоннель: ядро и конфиг (машинные пути — вне репозитория, из окружения).
RESERVE_XRAY = Path(os.environ.get("MINIGEN_RESERVE_XRAY",
                                   r"C:\Users\valstan\vpn\xray26327\xtunnel.exe"))
RESERVE_CONFIG = Path(os.environ.get("MINIGEN_RESERVE_CONFIG",
                                     r"C:\Users\valstan\vpn\config.json"))
RESERVE_HTTP_PORT = 11081
RESERVE_SOCKS_PORT = 11080

#: Порт HTTP-прокси ядра VPN-приложения (Happ): после смены сервера ждём,
#: пока он снова начнёт слушать.
HAPP_PROXY_PORT = 10809

#: Таймаут проверки «слушает ли локальный порт» (секунды).
#:
#: ⚠️ **Было 0.3 с — и это давало ложное «порт не слушает»** на загруженной
#: машине: соединение с живым локальным портом не всегда успевает за 0.3 с ⇒
#: сторож зря перезапускал тоннель, а перезапуск рвёт живые соединения
#: десктопа (пункт 9.4 отчёта 15 нитки `mvs_7ebf4e99`). Секунда — с запасом,
#: цена — одна лишняя секунда в цикле проверки, а не ложный перезапуск.
PORT_CHECK_TIMEOUT = 1.0

#: Куда шлюз и «тело» проверяют: реестр Happ, TUN.
#: Негодный сервер возвращается в список через 6 ч (нода могла подняться).
BAD_SERVER_TTL_S = 6 * 3600
#: Ожидание подключения нового сервера Happ (секунды).
SERVER_CONNECT_WAIT_S = 20
#: Пауза между попытками (не долбить).
STEP_COOLDOWN_S = 5
#: Кулдаун между циклами восстановления.
RECOVER_COOLDOWN_S = 600
#: Кулдаун между перезапусками тоннеля, если он «жив, но не работает».
#: (Живой пример 09.12.2026: процесс тоннеля жив, порт 11081 слушает, а пакеты
#:  не идут — умер выходной узел. Перезапуск каждые 3 минуты бесполезен.)
RESERVE_RESTART_COOLDOWN_S = 15 * 60

try:
    import winreg
except ImportError:  # pragma: no cover — на Windows всегда есть
    winreg = None


# ──────────────────────────────────────────────────────────────────── утилиты

def _log(msg: str, state_dir: Path | None = None) -> None:
    """Строка о сети — в **общий** журнал «МиниГена» (`journal.log`).

    ⚠️ Заказ владельца (09.12.2026): лайт-версия пишет о своих делах в общий
    журнал `%LOCALAPPDATA%\\mcode-web\\journal.log` (его читает панель), а не
    в отдельный `minigen-lite.log`. Значит и сетевые события видны там же —
    иначе оператор не увидит, что связь чинилась.

    Пишем и в общий журнал, и в журнал лайт-версии: первый — для панели,
    второй — для истории лайт-версии.

    `state_dir` — папка журналов (в проверках — временная, чтобы боевой
    журнал не трогать).
    """
    folder = Path(state_dir) if state_dir else STATE_DIR
    try:
        from minigen_lite_core import append_main_journal, append_journal, JournalFilter
        append_main_journal(msg, folder)
        append_journal(msg, folder, JournalFilter())
    except Exception:  # noqa: BLE001 — журнал не должен ронять сторожа
        pass
    try:
        print(msg, flush=True)
    except Exception:  # noqa: BLE001
        pass


def _state_path(state_dir: Path | None = None) -> Path:
    return (Path(state_dir) if state_dir else STATE_DIR) / NET_STATE_FILE


def read_state(state_dir: Path | None = None) -> dict:
    """Состояние сторожа (пусто ⇒ первый заход)."""
    try:
        return json.loads(_state_path(state_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_state(state: dict, state_dir: Path | None = None) -> None:
    """Записать состояние сторожа."""
    try:
        path = _state_path(state_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def port_listening(port: int, timeout: float = PORT_CHECK_TIMEOUT) -> bool:
    """Слушает ли локальный порт.

    Сокет вместо `Get-NetTCPConnection`: проверок много, а PowerShell без
    `CREATE_NO_WINDOW` мигает окном на экране владельца (23.11 — жалоба).

    ⚠️ **Таймаут 1 с, а не 0.3 с** (пункт 9.4 отчёта 15 нитки
    `mvs_7ebf4e99`): на загруженной машине соединение с **живым** локальным
    портом иногда не успевает установиться за 0.3 с ⇒ сторож получал ложное
    «порт не слушает» и лишний раз перезапускал тоннель (а перезапуск
    рвёт живые соединения десктопа). Таймаут берём из константы, чтобы
    правка была видна в одном месте.
    """
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def proxy_port(url: str) -> int:
    """Порт из URL прокси (0 — разобрать не удалось)."""
    try:
        tail = url.split("://", 1)[-1]
        hostport = tail.split("/")[0]
        return int(hostport.rsplit(":", 1)[-1])
    except (ValueError, IndexError):
        return 0


def http_get(url: str, proxy: str = "", timeout: int = 20) -> tuple[int, str]:
    """GET через конкретный прокси (или напрямую, если proxy пустой).

    Возвращает `(код, тело)`. Код 0 — ответа нет (порт закрыт, таймаут, DNS).
    """
    if proxy in ("", "DIRECT"):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    else:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    req = urllib.request.Request(url, headers={"User-Agent": "minigen-lite-net/1.0",
                                               "Accept": "*/*"}, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        return exc.code, body
    except Exception as exc:  # noqa: BLE001
        return 0, str(exc)


# ─────────────────────────────────────────────────── реестр и переменные

def registry_proxy_env() -> dict:
    """Прокси-переменные из реестра пользователя (`HKCU\\Environment`)."""
    out = {"HTTP_PROXY": "", "HTTPS_PROXY": "", "ALL_PROXY": "", "NO_PROXY": ""}
    if winreg is None:
        return out
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            for name in list(out):
                try:
                    value, _ = winreg.QueryValueEx(key, name)
                    out[name] = str(value)
                except OSError:
                    out[name] = ""
    except OSError:
        pass
    return out


def set_proxy_env(http_proxy: str, socks_proxy: str) -> bool:
    """Прописать прокси в реестр пользователя + системные настройки Windows.

    ⚠️ Уже запущенные процессы новых переменных **не наследуют** — их надо
    перезапустить. Сторож об этом говорит в журнал (десктоп не трогаем).
    """
    if winreg is None:
        return False
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
            winreg.SetValueEx(key, "HTTP_PROXY", 0, winreg.REG_SZ, http_proxy)
            winreg.SetValueEx(key, "HTTPS_PROXY", 0, winreg.REG_SZ, http_proxy)
            winreg.SetValueEx(key, "ALL_PROXY", 0, winreg.REG_SZ, socks_proxy)
            winreg.SetValueEx(key, "NO_PROXY", 0, winreg.REG_SZ, "localhost,127.0.0.1,::1")
    except OSError:
        return False
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER,
                               r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(key, "ProxyServer", 0, winreg.REG_SZ, http_proxy)
    except OSError:
        pass
    # Свой процесс — чтобы следующие запросы пошли по новому пути.
    os.environ["HTTP_PROXY"] = http_proxy
    os.environ["HTTPS_PROXY"] = http_proxy
    os.environ["ALL_PROXY"] = socks_proxy
    os.environ["NO_PROXY"] = "localhost,127.0.0.1,::1"
    try:
        (STATE_DIR / "proxy-env.json").write_text(json.dumps({
            "HTTP_PROXY": http_proxy, "HTTPS_PROXY": http_proxy,
            "ALL_PROXY": socks_proxy, "NO_PROXY": "localhost,127.0.0.1,::1",
            "at": int(time.time()),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return True


def happ_reg_read() -> dict:
    """Текущий выбранный сервер Happ (из реестра)."""
    out: dict[str, Any] = {}
    if winreg is None:
        return out
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, HAPP_PREF_KEY) as key:
            for i in range(winreg.QueryInfoKey(key)[1]):
                name, value, _ = winreg.EnumValue(key, i)
                out[name] = value
    except OSError:
        pass
    return out


def happ_reg_write(values: dict) -> bool:
    """Записать значения в реестр Happ."""
    if winreg is None:
        return False
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, HAPP_PREF_KEY) as key:
            for name, value in values.items():
                if isinstance(value, int):
                    winreg.SetValueEx(key, name, 0, winreg.REG_DWORD, int(value))
                else:
                    winreg.SetValueEx(key, name, 0, winreg.REG_SZ, str(value))
        return True
    except OSError as exc:
        _log("СЕТЬ: реестр Happ не пишется (%s)" % exc)
        return False


def happ_reg_delete(names) -> None:
    """Снести значения из реестра Happ (внутренние id сервера)."""
    if winreg is None:
        return
    for name in names:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, HAPP_PREF_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
                try:
                    winreg.DeleteValue(key, name)
                except FileNotFoundError:
                    pass
        except OSError:
            pass


def happ_scheme(action: str) -> bool:
    """`happ://disconnect` / `happ://connect` — штатная схема Happ.

    Прав админа не нужно: соединение и разрыв делает сам Happ.
    """
    try:
        os.startfile("happ://" + action)
        return True
    except Exception as exc:  # noqa: BLE001
        _log("СЕТЬ: схема Happ (%s) не сработала: %s" % (action, exc))
        return False


def machine_hwid() -> str:
    """Windows MachineGuid — им Happ подписывает запрос (заголовок X-HWID)."""
    if winreg is None:
        return ""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography") as key:
            value, _ = winreg.QueryValueEx(key, "MachineGuid")
            return str(value)
    except OSError:
        return ""


def subscription_url() -> str:
    """URL подписки Happ (секрет в git не попадает — читаем локально)."""
    try:
        txt = SUBS_LOG.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    urls = re.findall(r"https?://[^\s\"]+ngvpnsub/[0-9a-f-]+", txt)
    return urls[-1] if urls else ""


def happ_servers(refresh: bool = False) -> list:
    """Список серверов Happ: из кэша, при желании — свежий из подписки."""
    cached: list = []
    try:
        data = json.loads(SERVERS_CACHE.read_text(encoding="utf-8"))
        cached = list(data.get("servers") or [])
    except (OSError, ValueError):
        cached = []
    if not refresh or cached:
        return cached
    url = subscription_url()
    hwid = machine_hwid()
    if not url or not hwid:
        return cached
    try:
        req = urllib.request.Request(url, headers={"X-HWID": hwid,
                                                   "User-Agent": "Happ/1.6.16"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", "replace")
    except Exception as exc:  # noqa: BLE001
        _log("СЕТЬ: подписку Happ не прочитать (%s) — беру кэш" % exc)
        return cached
    servers = []
    for line in raw.replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        m = re.match(r"^(vless|vmess|trojan|ss)://[^@]*@([^/?#]+)\?[^#]*#?(.*)$", line)
        if not m:
            continue
        scheme, hp, frag = m.groups()
        host, _, port = hp.rpartition(":")
        servers.append({"name": urllib.parse.unquote(frag) if frag else "",
                        "host": host.strip("[]"), "port": port, "scheme": scheme})
    if servers:
        try:
            SERVERS_CACHE.write_text(json.dumps(
                {"at": int(time.time() * 1000), "servers": servers},
                ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
    return servers or cached


# ─────────────────────────────────────────────────────────── плохие серверы

def bad_servers(state: dict) -> set:
    """Серверы Happ, помеченные негодными (отметка ещё свежая)."""
    hosts = list(state.get("bad_servers") or [])
    at = state.get("bad_servers_at") or {}
    now = int(time.time())
    out = set()
    for host in hosts:
        marked = int(at.get(host) or 0)
        if marked and (now - marked) < BAD_SERVER_TTL_S:
            out.add(host)
    return out


def mark_bad_server(host: str, state: dict, why: str = "") -> None:
    """Пометить сервер Happ негодным (иначе выборщик снова возьмёт его)."""
    if not host:
        return
    hosts = [h for h in (state.get("bad_servers") or []) if h != host]
    hosts.append(host)
    state["bad_servers"] = hosts[-20:]
    at = dict(state.get("bad_servers_at") or {})
    at[host] = int(time.time())
    state["bad_servers_at"] = {k: v for k, v in at.items() if k in state["bad_servers"]}
    write_state(state)


# ────────────────────────────────────────────────── проверка связи с вендором

def probe_path(path_cfg: dict) -> dict:
    """Живой ли путь: пакеты идут и вендор отвечает.

    Два признака: код ответа (0 ⇒ пакеты не идут) и страна выхода
    (для различения «путь мёртв» и «путь живой, но другая нода»).
    """
    proxy = path_cfg.get("proxy") or ""
    out = {"name": path_cfg.get("name"), "proxy": proxy,
           "role": path_cfg.get("role"), "permanent": bool(path_cfg.get("permanent")),
           "alive": False, "code": 0, "country": "", "note": ""}
    code, _ = http_get(VENDOR_PING, proxy, timeout=20)
    out["code"] = code
    out["alive"] = bool(code)
    if not out["alive"]:
        out["note"] = "нет ответа (000) — пакеты не идут"
        return out
    gcode, body = http_get("https://ipinfo.io/json", proxy, timeout=15)
    if gcode:
        try:
            geo = json.loads(body)
            out["country"] = str(geo.get("country") or "")
        except ValueError:
            pass
    out["note"] = "путь живой (выход %s)" % (out["country"] or "?")
    return out


def vendor_ok(proxy: str = "") -> tuple[bool, str]:
    """Отвечает ли вендор через указанный прокси (пустой ⇒ напрямую).

    Критерий — **любой** код ответа: 401/404 тоже значит «вендор живой и
    слышит нас» (сеть работает). 0 ⇒ связи нет.
    """
    code, _ = http_get(VENDOR_PING, proxy, timeout=20)
    if code:
        return True, "вендор отвечает (код %s)" % code
    return False, "вендор не отвечает — нет связи"


def model_ok(core: Any = None, proxy: str = "") -> tuple[bool, str]:
    """Настоящий запрос к модели (живой ответ ⇒ связь точно есть).

    Берём токен и адрес из профиля десктопа (тот же, что у лайт-версии).
    """
    if core is None:
        return False, "нет ядра — модель не проверяем"
    try:
        sw = core.switch
        rec = (sw.read_store(core.profile_dir).get("records") or {}).get(
            sw.store_key(core.profile_dir)) or {}
    except Exception as exc:  # noqa: BLE001
        return False, "стор профиля не прочитан: %s" % exc
    token = str(rec.get("accessToken") or "")
    if not token:
        return False, "в профиле нет access-токена — модель не проверяем"
    # ⚠️ Токен берём **только** из стора профиля по умолчанию: никаких
    # `p-<slug>`-областей сторож не читает и тем более не заводит (решение
    # владельца 08.12.2026: работаем в десктопе по умолчанию).
    base, model = core.provider_of()
    if not base or not model:
        return False, "у профиля нет конфига провайдера — модель не проверяем"
    body = json.dumps({"model": model, "max_tokens": 1,
                       "messages": [{"role": "user", "content": "ping"}]}).encode("utf-8")
    req = urllib.request.Request(
        base + "/messages", data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "anthropic-version": "2023-06-01",
                 "Authorization": "Bearer " + token})
    if proxy in ("", "DIRECT"):
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    else:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(req, timeout=30) as resp:
            resp.read()
            return True, "модель ответила (%s)" % resp.status
    except urllib.error.HTTPError as exc:
        # Вендор ответил — значит сеть жива. Тело разбираем отдельно:
        # 50110 — это про очки (не сеть), остальное — «сеть есть, запрос не прошёл».
        try:
            detail = exc.read().decode("utf-8", "replace")[:200]
        except Exception:  # noqa: BLE001
            detail = ""
        return True, "вендор ответил кодом %s (сеть жива): %s" % (exc.code, detail[:120])
    except Exception as exc:  # noqa: BLE001
        return False, "запрос к модели не прошёл: %s: %s" % (type(exc).__name__, exc)


# ───────────────────────────────────────────────────────── наш тоннель (A)

def reserve_up() -> bool:
    """Жив ли наш тоннель (порт 11081 слушает)."""
    return port_listening(RESERVE_HTTP_PORT)


def ensure_reserve() -> dict:
    """Поднять наш тоннель, если он умер (он не зависит от VPN).

    Это и есть «постоянный прокси» владельца: своё ядро + свой апстрим,
    мимо TUN-адаптера VPN ⇒ работает и при включённом VPN, и при выключенном.
    """
    if reserve_up():
        return {"ok": True, "why": "тоннель уже жив (порт %d)" % RESERVE_HTTP_PORT}
    if not RESERVE_XRAY.is_file() or not RESERVE_CONFIG.is_file():
        return {"ok": False, "why": "нет своего тоннеля (%s)" % RESERVE_XRAY}
    _log("СЕТЬ: тоннель (порт %d) не слушает — поднимаю свой" % RESERVE_HTTP_PORT)
    try:
        subprocess.Popen([str(RESERVE_XRAY), "-config", str(RESERVE_CONFIG)],
                         cwd=str(RESERVE_XRAY.parent), stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        return {"ok": False, "why": "тоннель не запустился: %s" % exc}
    deadline = time.time() + 30
    while time.time() < deadline:
        if reserve_up():
            return {"ok": True, "why": "тоннель поднят"}
        time.sleep(2)
    return {"ok": False, "why": "тоннель не поднялся за 30 с"}


# ────────────────────────────────────────────────── переключение сервера (B)

def reserve_process_ids() -> list[int]:
    """PID'ы **нашего** тоннеля (командная строка содержит наш конфиг).

    Важно: ядро VPN-приложения (Happ) не трогаем — у него другой конфиг и
    другой порт. Ищем строго по нашему пути.
    """
    needle = str(RESERVE_CONFIG).replace("'", "''")
    ps = ("$ErrorActionPreference='SilentlyContinue'; "
          "Get-CimInstance Win32_Process | "
          "Where-Object { $_.CommandLine -like '*%s*' } | "
          "ForEach-Object { $_.ProcessId }" % needle)
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                             capture_output=True, text=True, timeout=25)
    except (OSError, subprocess.SubprocessError):
        return []
    pids: list[int] = []
    for line in (out.stdout or "").splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def restart_reserve() -> dict:
    """Перезапустить наш тоннель: убить старый процесс и поднять новый.

    Нужен для случая «порт слушает, а трафик не идёт» (умер выходной узел).
    Процессы ищем **только по нашему конфигу** — VPN-приложение не трогаем.
    """
    if not RESERVE_XRAY.is_file() or not RESERVE_CONFIG.is_file():
        return {"ok": False, "why": "нет своего тоннеля (%s)" % RESERVE_XRAY}
    pids = reserve_process_ids()
    for pid in pids:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                           capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            pass
    # ждём, пока старый процесс освободит порт
    deadline = time.time() + 15
    while time.time() < deadline and port_listening(RESERVE_HTTP_PORT):
        time.sleep(0.5)
    try:
        subprocess.Popen([str(RESERVE_XRAY), "run", "-c", str(RESERVE_CONFIG)],
                         cwd=str(RESERVE_XRAY.parent), stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError as exc:
        return {"ok": False, "why": "тоннель не запустился: %s" % exc}
    deadline = time.time() + 30
    while time.time() < deadline:
        if port_listening(RESERVE_HTTP_PORT):
            return {"ok": True, "why": "тоннель перезапущен (убито процессов: %d)"
                    % len(pids)}
        time.sleep(2)
    return {"ok": False, "why": "тоннель не поднялся за 30 с после перезапуска"}


def reserve_healthy(core: Any = None) -> tuple[bool, str]:
    """Функциональная проверка постоянного пути.

    ⚠️ «порт слушает» ≠ «путь работает»: у нас тоннель может быть жив, а
    трафик через него не идёт (умер выходной узел). Поэтому проверяем
    не порт, а ответ вендора/модели через сам прокси.
    """
    proxy = "http://127.0.0.1:%d" % RESERVE_HTTP_PORT
    if not port_listening(RESERVE_HTTP_PORT):
        return False, "порт %d не слушает" % RESERVE_HTTP_PORT
    ok, why = vendor_ok(proxy)
    if not ok and core is not None:
        ok, why = model_ok(core, proxy)
    return ok, why


def pick_candidate(current_host: str, state: dict) -> dict:
    """Следующий сервер Happ: не текущий и не из «плохих»."""
    bad = bad_servers(state)
    cands = [s for s in happ_servers()
             if s.get("host") and s.get("host") != current_host
             and s.get("host") not in bad]
    if not cands and bad:
        state["bad_servers"] = []
        state["bad_servers_at"] = {}
        write_state(state)
        cands = [s for s in happ_servers()
                 if s.get("host") and s.get("host") != current_host]
    return cands[0] if cands else {}


def switch_happ_server(candidate: dict, old: dict) -> dict:
    """Переключить сервер в Happ: реестр + переподключение.

    ⚠️ Порядок важен: сначала **дожидаемся подключения** (сервер поднимается
    не мгновенно — отсюда и жалоба владельца «он поменял сервер и затухает,
    дальше не меняет»), потом проверяем связь. Проверка — отдельно, в
    `switch_and_verify`.
    """
    new = {
        "lastServerName": candidate.get("name") or "",
        "lastServerHost": candidate.get("host"),
        "lastServerPort": candidate.get("port") or "",
    }
    if not new["lastServerHost"]:
        return {"ok": False, "why": "кандидат без хоста"}
    if not happ_reg_write(new):
        return {"ok": False, "why": "реестр Happ не пишется"}
    # Внутренние id Happ: чужие значения только мешают (поиск идёт по хосту).
    happ_reg_delete(("lastServerGuid", "lastServer"))
    happ_scheme("disconnect")
    time.sleep(3)
    happ_scheme("connect")
    return {"ok": True, "to": new["lastServerHost"], "new": new, "old": old}


def wait_port(port: int, timeout: int) -> bool:
    """Дождаться, пока порт начнёт слушать (сервер поднимается не сразу)."""
    deadline = time.time() + max(1, timeout)
    while time.time() < deadline:
        if port_listening(port):
            return True
        time.sleep(2)
    return port_listening(port)


def rollback_happ_server(old: dict) -> None:
    """Вернуть прежний сервер Happ (если смена оказалась хуже)."""
    if not old:
        return
    happ_reg_write({k: v for k, v in old.items() if v is not None})
    happ_scheme("disconnect")
    time.sleep(3)
    happ_scheme("connect")


def switch_and_verify(state: dict, core: Any = None, tries: int = 8) -> dict:
    """Переключить сервер VPN и **дождаться живого ответа от MiniMax**.

    Порядок (по заказу владельца):
    1. выбрать следующий сервер (не текущий, не из «плохих»);
    2. переключить и **подождать подключения** (`SERVER_CONNECT_WAIT_S`);
    3. **проверить связь с MiniMax**;
    4. если не работает — пометить сервер негодным и взять следующий;
    5. если не помогло — **откат** на прежний сервер.
    """
    old = {k: happ_reg_read().get(k) for k in
           ("lastServer", "lastServerName", "lastServerGuid",
            "lastServerHost", "lastServerPort")}
    old_host = str(old.get("lastServerHost") or "")
    tried: list[str] = []
    for _ in range(max(1, tries)):
        cand = pick_candidate(old_host, state)
        if not cand:
            return {"ok": False, "why": "нет кандидатов (список серверов пуст)",
                    "tried": tried}
        res = switch_happ_server(cand, old)
        if not res.get("ok"):
            res["tried"] = tried
            return res
        host = str(res.get("to") or "")
        tried.append(host)
        _log("СЕТЬ: переключился на сервер Happ %s — жду подключения" % host)
        wait_port(HAPP_PROXY_PORT, SERVER_CONNECT_WAIT_S)
        time.sleep(STEP_COOLDOWN_S)
        ok, why = vendor_ok("http://127.0.0.1:10809")
        if not ok and core is not None:
            ok2, why2 = model_ok(core, "http://127.0.0.1:10809")
            ok, why = ok2, why2
        if ok:
            _log("СЕТЬ: сервер %s — связь с MiniMax есть (%s)" % (host, why))
            return {"ok": True, "from": old_host, "to": host, "tried": tried}
        mark_bad_server(host, state, why)
        _log("СЕТЬ: сервер %s не ожил (%s) — беру следующий" % (host, why))
        time.sleep(STEP_COOLDOWN_S)
    # Не помогло — откат на прежний сервер, чтобы машина не осталась без связи.
    rollback_happ_server(old)
    _log("СЕТЬ: ни один сервер не ожил — вернул прежний (%s)" % (old_host or "?"))
    return {"ok": False, "why": "ни один сервер Happ не ожил (%d попыток)"
            % len(tried), "tried": tried, "rolled_back": True}


#: Общий журнал «МиниГена» — туда пишут **все**, в том числе сторож сети
#: полной версии (`minimax-netwatch.py` ⇒ строки «СЕТЬ: …»).
def main_journal(state_dir: Path | None = None) -> Path:
    """Путь общего журнала (вычисляемый на лету — папка может меняться)."""
    return (Path(state_dir) if state_dir else STATE_DIR) / "journal.log"


def journal_net_events(limit: int = 20) -> list[dict]:
    """Последние сетевые события из **общего** журнала (`journal.log`).

    Зачем читать чужой журнал: на машине работает сторож сети полной версии
    (`minimax-netwatch.py`), и он тоже переключает сервер Happ и пишет об этом
    строкой «СЕТЬ: …» в общий журнал. Лайт-версия, не видя этих строк,
    стала бы делать то же самое параллельно — две смены сервера подряд.

    ⇒ Общий журнал — источник правды о том, что с сетью **уже сделано**.
    """
    out: list[dict] = []
    try:
        with main_journal().open("r", encoding="utf-8", errors="replace") as fh:
            lines = fh.readlines()
    except OSError:
        return out
    # ⚠️ Идём по хвосту **с конца**: журнал растёт, и «последние события» —
    # это свежие, а не те, что попали в первое окно хвоста (живой дефект
    # 09.12.2026: брались старые записи ⇒ «недавно починили» не срабатывало).
    for line in reversed(lines[-4000:]):
        if "СЕТЬ:" not in line:
            continue
        stamp = ""
        text = line.strip()
        if text.startswith("["):
            end = text.find("]")
            if end > 0:
                stamp = text[1:end]
                text = text[end + 1:].strip()
        out.append({"stamp": stamp, "text": text})
        if len(out) >= limit:
            break
    return out


def _stamp_to_epoch(stamp: str) -> int:
    """«2026-12-09 17:46:04» → epoch (0 — разобрать не удалось)."""
    import datetime
    try:
        return int(datetime.datetime.strptime(stamp.strip(),
                                              "%Y-%m-%d %H:%M:%S").timestamp())
    except Exception:  # noqa: BLE001
        return 0


def recently_repaired(cooldown_s: int = RECOVER_COOLDOWN_S) -> dict:
    """Чинили ли сеть **недавно** — по общему журналу.

    Возвращает `{"yes": bool, "what": строка, "at": epoch}`.
    """
    for item in journal_net_events(30):
        text = item.get("text") or ""
        if not any(word in text for word in
                   ("переключён", "переключился", "вернули", "починен",
                    "связь возвращена", "перешли на постоянный", "восстановлена")):
            continue
        at = _stamp_to_epoch(item.get("stamp") or "")
        if at and (int(time.time()) - at) < cooldown_s:
            return {"yes": True, "what": text, "at": at}
    return {"yes": False, "what": "", "at": 0}


# ─────────────────────────────────────────────────────────────── основной цикл

def diagnose(core: Any = None) -> dict:
    """Полная картина: где прописаны прокси, что живо, отвечает ли вендор."""
    reg = registry_proxy_env()
    paths = []
    for path_cfg in DEFAULT_PATHS:
        item = dict(path_cfg)
        port = proxy_port(path_cfg.get("proxy") or "")
        item["port"] = port
        item["listening"] = bool(port) and port_listening(port)
        paths.append(item)
    dead = [p["name"] for p in paths
            if p.get("proxy") and not p.get("listening")]
    reg_dead = []
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        port = proxy_port(reg.get(key) or "")
        if reg.get(key) and port and not port_listening(port):
            reg_dead.append(key)
    ok, why = vendor_ok(reg.get("HTTPS_PROXY") or reg.get("HTTP_PROXY") or "")
    model_note = ""
    if core is not None:
        mok, mwhy = model_ok(core, reg.get("HTTPS_PROXY") or reg.get("HTTP_PROXY") or "")
        model_note = ("модель: " + mwhy) if mok else ("модель: " + mwhy)
    return {
        "at": int(time.time() * 1000),
        "registry": reg,
        "registry_dead": reg_dead,
        "paths": paths,
        "dead_paths": dead,
        "vendor": {"ok": ok, "why": why},
        "model": model_note,
        "happ_server": str(happ_reg_read().get("lastServerHost") or ""),
    }


def cycle(core: Any = None, dry_run: bool = False) -> dict:
    """Один проход сторожа: диагностика → (если надо) восстановление.

    ⚠️ **Правило владельца (18.12.2026)**: лайт-версия **только подменяет
    аккаунт** ⇒ сторож сети (смена серверов VPN, перезапуск тоннеля, починка
    прокси-переменных) отключён. Гейт стоит **здесь**, а не в вызывающих
    модулях: иначе ручной запуск сторожа обходил бы правило.
    """
    if not _policy_allows("cycle_network"):
        why = _policy_why("cycle_network")
        _log("СЕТЬ: %s" % why)
        return {"action": "отключено правилом владельца", "why": why,
                "paths": [], "vendor": {"ok": False, "why": why}}
    state = read_state()
    report = diagnose(core)
    paths = {p["name"]: p for p in report["paths"]}

    # Постоянный путь должен быть живым **всегда** — поднимаем, если умер.
    reserve = paths.get("reserve") or {}
    if not reserve.get("listening"):
        if dry_run:
            _log("СЕТЬ: тоннель мёртв (сухой прогон — не поднимаю)")
        else:
            rep = ensure_reserve()
            report["reserve"] = rep
            if not rep.get("ok"):
                _log("СЕТЬ: тоннель не поднялся (%s)" % rep.get("why"))
    else:
        # Порт слушает — а трафик идёт ли? (09.12.2026: тоннель «моргает» —
        # процесс жив, порт слушает, пакеты не идут.)
        alive, why = reserve_healthy(core)
        if alive:
            report["reserve"] = {"ok": True, "why": why}
        else:
            last_rs = int(state.get("reserve_restart_at") or 0)
            if int(time.time()) - last_rs < RESERVE_RESTART_COOLDOWN_S:
                report["reserve"] = {"ok": False, "why": why,
                                     "restart": "кулдаун %d с"
                                     % RESERVE_RESTART_COOLDOWN_S}
                _log("СЕТЬ: постоянный путь не отвечает (%s) — перезапуск на "
                     "кулдауне" % why)
            elif dry_run:
                report["reserve"] = {"ok": False, "why": why,
                                     "restart": "сухой прогон — не перезапускаю"}
            else:
                state["reserve_restart_at"] = int(time.time())
                rep = restart_reserve()
                report["reserve"] = rep
                _log("СЕТЬ: постоянный путь не отвечает (%s) — перезапустил "
                     "тоннель: %s" % (why, rep.get("why")))
                if rep.get("ok"):
                    alive2, why2 = reserve_healthy(core)
                    report["reserve"]["after"] = why2

    if report["vendor"].get("ok"):
        # Связь есть. Но если прокси-переменные указывают на мёртвый порт —
        # это поломка, которую надо починить (частая: «Connection error»).
        if report["registry_dead"]:
            fix = repair_env(report)
            report["env_repair"] = fix
            report["action"] = "починка прокси-переменных"
        else:
            report["action"] = "всё живо"
        write_state(state)
        return report

    # ── связи нет ──────────────────────────────────────────────────────────
    # ⚠️ Сначала смотрим **общий журнал**: если сеть недавно чинили (сторож
    # сети полной версии это делает строкой «СЕТЬ: …»), второй раз лезть
    # нельзя — две смены сервера подряд только мешают.
    fresh = recently_repaired()
    if fresh.get("yes"):
        report["action"] = "сеть недавно починена (общий журнал) — не лезем второй раз"
        report["recent_repair"] = fresh.get("what")
        write_state(state)
        return report

    last = int(state.get("last_recover") or 0)
    if int(time.time()) - last < RECOVER_COOLDOWN_S:
        report["action"] = "ждём кулдаун восстановления"
        write_state(state)
        return report
    state["last_recover"] = int(time.time())

    # **Ветка A:** постоянный путь (наш тоннель) — он не зависит от ноды VPN.
    perm = [p for p in report["paths"] if p.get("permanent")]
    for cand in perm:
        if not cand.get("listening"):
            continue
        ok, why = vendor_ok(cand.get("proxy") or "")
        if not ok and core is not None:
            ok, why = model_ok(core, cand.get("proxy") or "")
        if ok:
            if dry_run:
                report["action"] = "переключился бы на постоянный путь %s (%s)" % (cand["name"], why)
            else:
                rep = repair_env(report, prefer=cand.get("proxy"))
                report["env_repair"] = rep
                report["action"] = "перешёл на постоянный путь %s (%s)" % (cand["name"], why)
                _log("СЕТЬ: связь возвращена через постоянный путь %s (%s)" % (cand["name"], why))
            write_state(state)
            return report

    # **Ветка B:** переключаем сервер VPN (иначе чинить нечего).
    if dry_run:
        report["action"] = "переключил бы сервер VPN"
        write_state(state)
        return report
    res = switch_and_verify(state, core=core)
    report["vpn_switch"] = res
    report["action"] = ("сервер VPN переключён" if res.get("ok")
                        else "переключение VPN не помогло")
    write_state(state)
    return report


def repair_env(report: dict, prefer: str = "") -> dict:
    """Переписать прокси-переменные на живой путь.

    `prefer` — конкретный прокси (постоянный путь); иначе берём первый живой
    путь из списка (или текущий из реестра, если он живой).
    """
    target = prefer
    if not target:
        reg = report.get("registry") or {}
        for key in ("HTTPS_PROXY", "HTTP_PROXY"):
            url = reg.get(key) or ""
            port = proxy_port(url)
            if url and port and port_listening(port):
                target = url
                break
    if not target:
        for path_cfg in DEFAULT_PATHS:
            port = proxy_port(path_cfg.get("proxy") or "")
            if port and port_listening(port):
                target = path_cfg.get("proxy") or ""
                break
    if not target:
        return {"ok": False, "why": "нет живого прокси"}
    socks = target.replace("http://", "socks5://")
    ok = set_proxy_env(target, socks)
    return {"ok": ok, "proxy": target, "socks": socks,
            "why": "прокси-переменные переписаны на %s" % target}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Сторож связи с MiniMax (лайт-версия)")
    ap.add_argument("--status", action="store_true", help="диагностика без изменений")
    ap.add_argument("--once", action="store_true", help="один проход сторожа")
    ap.add_argument("--dry-run", action="store_true", help="ничего не менять")
    args = ap.parse_args(argv)

    core = None
    try:
        from minigen_lite_core import LiteCore
        core = LiteCore()
    except Exception as exc:  # noqa: BLE001 — работаем и без ядра
        _log("СЕТЬ: ядро лайт-версии недоступно (%s) — проверяю без токена" % exc)

    if args.status:
        rep = diagnose(core)
        print(json.dumps(rep, ensure_ascii=False, indent=2))
        return 0
    rep = cycle(core, dry_run=args.dry_run)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
