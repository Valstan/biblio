#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Смотритель ночных полос: полоса не должна умирать вместе с родителем.

Промт КАРМАНА #1190. Живой случай (04.12): полоса «МиниГена» молчала с 01.12 —
её задание не взяли, и по сигналу от владельца («их никто не запускает»)
пришлось поднимать её вручную. Причина простая: полосу поднимали **руками**,
и когда её процесс падал, никто её не поднимал снова.

Что делает этот смотритель:

1. **Следит** за рабочими процессами ночных полос (каруселей смены);
2. **Поднимает** упавшую полосу — с тем же состоянием и тем же разделом
   (состояние лежит в общем файле полосы, раздел берётся из конфига областей —
   смотрителю знать ничего не нужно: он поднимает **тот же** скрипт);
3. **Не поднимает вторую копию**: полоса жива ⇒ ничего; полоса умерла ⇒ подъём
   **под замком** (`lane_lock.py`), чтобы два надзирателя (например, этот и
   режим «--watch» каркаса) не подняли две полосы ⇒ два писателя в одном
   дереве (ADR-0011);
4. **Следит за демонами** (лечащий демон): программа «МиниГен» поднимает их
   при себе, но **после её остановки** демон остаётся мёртвым (заказ владельца
   07.12.2026). Пока программа жива — демон её; программа остановлена ⇒ демена
   поднимает смотритель (он переживает программу).

Кто поднимает сам смотритель: надзиратель демонов программы «МиниГен»
(`bridge/minigen_daemons.py`) — демон «смотритель ночных полос». Программа
поднимается при входе в Windows (фоновый режим `--daemon`) ⇒ смотритель
переживает перезагрузку машины, а полоса — падение.

Запуск:
    python C:\\Users\\valstan\\bin\\carousel\\night_watchdog.py            # демон
    python C:\\Users\\valstan\\bin\\carousel\\night_watchdog.py --status   # отчёт
    python C:\\Users\\valstan\\bin\\carousel\\night_watchdog.py --once     # один проход
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

#: Каталог боевого места (`bin`). Тот же, что у надзирателя демонов программы
#: (`MINIGEN_BIN`) — иначе смотритель искал бы полосы не там, где их подняли.
BIN = Path(os.environ.get("MINIGEN_BIN", r"C:\Users\valstan\bin"))
LOCAL = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "mcode-web"
LOG = LOCAL / "night-watchdog.log"
PID_FILE = LOCAL / "night-watchdog.pid"

#: Как часто смотрим на полосы (сек). Приёмка промта: «в течение нескольких
#: минут» ⇒ минута с запасом.
CHECK_EVERY_S = 60.0

#: Пауза после неудачного подъёма, чтобы не ловить «полосу не поднялась» в
#: цикл (например, нет файла скрипта).
RETRY_COOLDOWN_S = 300.0

#: Полосы под присмотром.
#:
#: ⚠️ Ключ (`slug`) — это **имя полосы** для замка: он должен совпадать с тем,
#: что считает каркас (`Path(SCRIPT_PATH).stem` ⇒ `minigen-night-carousel`),
#: иначе замок смотрителя и замок режима «--watch» — разные файлы, и две
#: копии полосы пройдут мимо друг друга.
#:
#: ⚠️ ПОЛОСЫ ОТКЛЮЧЕНЫ (решение владельца 08.12.2026).
#:
#: Решение владельца: ВСЕ старые ночные карусели (`minigen-night-carousel.py`,
#: `sarafan-night-carousel.py`, `matrica-night-carousel.py`) и сам сторож
#: `night_watchdog.py` отключены. Круглосуточной работой сессий теперь
#: руководит Bunny (помощник владельца) — отдельные ночные полосы больше не
#: нужны.
#:
#: Почему именно здесь: полосы создают посторонние рабочие области
#: `p-<slug>` (каркас `area_dir()` ⇒ `AREAS_ROOT / ("p-" + slug)`), а `mcode exec`
#: с `MINIMAX_DATA_DIR` сам создаёт каталог области ⇒ как только полоса
#: доходила до успешного старта, появлялись `p-minigen`, `p-matricarmz2`,
#: `p-matricarmz3`, `p-sarafan`. Новая единственная обычная рабочая область —
#: десктоп MiniMax Code по умолчанию (`C:\Users\valstan\.minimax`).
#:
#: Что осталось работать: лечащий демон (`DAEMONS` ниже) — его смотритель
#: по-прежнему поднимает, когда программа «МиниГен» остановлена.
#:
#: Как вернуть: вернуть три записи ниже (бэкап рядом: `*.bak-20261208-223136`).
#: Второй замок — файл `NIGHT_CAROUSELS_DISABLED` рядом с полосами: пока он
#: лежит, полосы не стартуют ни демоном, ни смотрителем, ни `--once`.
LANES = ()

#: Демоны, за которыми смотрит смотритель (заказ владельца 07.12.2026).
#:
#: ⚠️ Живой случай: программа «МиниГен» поднимает лечащего демона, но **после
#: её остановки** демон остаётся мёртвым — поднимать его больше некому (владелец
#: и жаловался на это). Смотритель переживает программу (он отдельный отсоединённый
#: процесс) ⇒ демена поднимает он.
#:
#: ⚠️ Две копии лечащего брали аккаунты у Кармана дважды (урок 22.11) ⇒ пока
#: программа жива, демоном занимается её надзиратель, а смотритель не лезет
#: (см. `program_alive`).
DAEMONS = (
    {"slug": "minimax-autheal",
     "name": "лечащий демон",
     "script": "minimax-autheal.py",
     "match": "minimax-autheal.py"},
)

#: Порт программы «МиниГен» (её надзиратель демонов — он же поднимает демонов).
#: Порт закрыт ⇒ программа остановлена ⇒ демона поднимает смотритель.
PROGRAM_PORT = 8097


# ─────────────────────────────────────────────────────────────── журнал

def log(msg: str) -> None:
    """Запись в журнал смотрителя (и в консоль — её видно при ручном пуске)."""
    line = "%s  %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    try:
        LOCAL.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ──────────────────────────────────────────────────────────────── процессы

def list_python_processes() -> list[tuple[int, str]]:
    """Все процессы python: (pid, командная строка).

    ⚠️ Один вызов PowerShell на **все** процессы (живой замер 26.11: вызов на
    каждого демона стоил 0,7–1,3 с ⇒ окно голодало). Список разбирает Python.
    """
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "ForEach-Object { \"$($_.ProcessId)|$($_.CommandLine)\" }")
    try:
        proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                              capture_output=True, text=True, timeout=90,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001 — не смогли посмотреть ⇒ не судим
        return []
    out: list[tuple[int, str]] = []
    for line in (proc.stdout or "").splitlines():
        pid_text, _, command = line.partition("|")
        pid_text = pid_text.strip()
        if pid_text.isdigit():
            out.append((int(pid_text), command or ""))
    return out


def lane_pids(procs: list[tuple[int, str]], match: str) -> list[int]:
    """PID'ы **рабочего** процесса полосы (её смотритель — не рабочий процесс).

    ⚠️ Процесс с `--watch` — это надзиратель полосы, а не она сама: считать его
    рабочим ⇒ полосу никогда не поднимут (она «жива» только в надзирателе).
    """
    needle = str(match or "").lower()
    out: list[int] = []
    for pid, command in procs:
        low = str(command or "").lower()
        if needle and needle in low and "--watch" not in low:
            out.append(pid)
    return out


def watchdog_alive(procs: list[tuple[int, str]] | None = None) -> bool:
    """Жив ли уже смотритель.

    ⚠️ **По списку процессов, а не по файлу pid.** Файл pid пишется один раз
    (при старте) ⇒ через пять минут он «протух», и проверка по нему объявила бы
    живого смотрителя мёртвым ⇒ поднялся бы **второй** (приёмка промта: «две
    копии полосы не поднимаются одновременно»). Истина — сам процесс: его
    командная строка содержит имя смотрителя.
    """
    procs = list_python_processes() if procs is None else procs
    for pid, command in procs:
        low = str(command or "").lower()
        if "night_watchdog" in low and pid != os.getpid():
            return True
    return False


def _write_pid() -> None:
    """Записать свой pid (диагностика: где смотритель и кто он)."""
    try:
        LOCAL.mkdir(parents=True, exist_ok=True)
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def _clear_pid() -> None:
    try:
        if PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
            PID_FILE.unlink()
    except (OSError, ValueError):
        pass


# ──────────────────────────────────────────────────────────────── полосы

def _lane_lock():
    """Модуль замка (`lane_lock.py`) — рядом с этим файлом."""
    path = Path(__file__).resolve().parent / "lane_lock.py"
    spec = importlib.util.spec_from_file_location("lane_lock", str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def lane_script(lane: dict) -> Path:
    """Скрипт полосы на машине (раскатанная копия в `bin\\carousel`)."""
    return BIN / "carousel" / str(lane.get("script") or "")


def lane_alive(lane: dict, procs: list[tuple[int, str]]) -> list[int]:
    """Жива ли полоса (PID'ы рабочего процесса)."""
    return lane_pids(procs, str(lane.get("match") or ""))


def daemon_script(spec: dict) -> Path:
    """Скрипт демона на машине (раскатанная копия в `bin`)."""
    return BIN / str(spec.get("script") or "")


def daemon_alive(spec: dict, procs: list[tuple[int, str]]) -> list[int]:
    """Жив ли демон (PID'ы его процесса)."""
    return lane_pids(procs, str(spec.get("match") or ""))


def program_alive(port: int = PROGRAM_PORT) -> bool:
    """Жива ли программа «МиниГен» (её надзиратель демонов слушает :8097).

    Порт открыт ⇒ демонов ведёт программа, и смотритель не лезет (две копии
    лечащего брали аккаунты у Кармана дважды — урок 22.11). Порт закрыт ⇒
    программа остановлена ⇒ демена поднимает смотритель.
    """
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=2):
            return True
    except OSError:
        return False


def proxy_port(url: str) -> int:
    """Порт из адреса прокси (0 — не разобрали)."""
    text = str(url or "").strip()
    if not text:
        return 0
    tail = text.split("://", 1)[-1]
    hostport = tail.split("/")[0]
    try:
        return int(hostport.rsplit(":", 1)[-1])
    except (ValueError, IndexError):
        return 0


def proxy_port_alive(port: int, timeout: float = 2.0) -> bool:
    """Жив ли локальный порт прокси (connect к нему отвечает)."""
    if not port:
        return False
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def apply_proxy_env() -> None:
    """Прокси- переменные из реестра машины (`proxy-env.json`) — в своё окружение.

    Демон должен видеть **живой** прокси: пользовательский реестр может
    отставать (Happ выключен ⇒ мёртвый порт) — тот же посыл, что в надзирателе
    демонов программы.

    ⚠️ Живой случай 08.12.2026: реестр лежал на порту **11081** (резервный
    тоннель), а тот тоннель не поднят ⇒ порт мёртв. Если такое значение
    отдать демону, `urllib` пойдёт через мёртвый порт и запрос упадёт —
    ровно та поломка, от которой лечит надзиратель демонов программы
    (`minigen_proxy.decide()` ⇒ «мёртвый прокси не используется»).

    Поэтому правило здесь то же: **реестр применяется только если его порт
    отвечает**. Мёртвый порт ⇒ оставляем окружение как есть (демон пойдёт
    напрямую, как и решил бы надзиратель программы).
    """
    try:
        data = json.loads((LOCAL / "proxy-env.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    http = str(data.get("HTTP_PROXY") or "")
    https = str(data.get("HTTPS_PROXY") or "")
    socks = str(data.get("ALL_PROXY") or "")
    ports: dict[int, bool] = {}

    def alive(url: str) -> bool:
        port = proxy_port(url)
        if port not in ports:
            ports[port] = proxy_port_alive(port)
        return bool(ports[port])

    if http and not alive(http):
        http = ""
    if https and not alive(https):
        https = ""
    if socks and not alive(socks):
        socks = ""
    if not http and not https:
        # Реестр есть, но прокси в нём мёртв ⇒ не применяем его вовсе.
        log("СМОТРИТЕЛЬ: прокси из реестра не отвечает — оставляю окружение как есть")
        return
    if not https:
        https = http
    values = {"HTTP_PROXY": http, "HTTPS_PROXY": https, "ALL_PROXY": socks,
              "NO_PROXY": str(data.get("NO_PROXY") or "localhost,127.0.0.1,::1")}
    for key, value in values.items():
        if value:
            os.environ[key] = value
            os.environ[key.lower()] = value


def check_once(procs: list[tuple[int, str]] | None = None,
               cooldown: dict | None = None) -> dict:
    """Один проход: мёртвые полосы — поднять (под замком).

    `procs` — список процессов (для проверки); None ⇒ снять его сейчас.
    `cooldown` — словарь «полоса → время последней неудачной попытки»: после
    неудачи полосу не ловим в цикл (минута раздражения вместо тишины).
    """
    cooldown = cooldown if cooldown is not None else {}
    procs = list_python_processes() if procs is None else procs
    lock = _lane_lock()
    out: dict[str, dict] = {}
    for lane in LANES:
        slug = str(lane.get("slug") or "")
        script = lane_script(lane)
        alive = lane_alive(lane, procs)
        if alive:
            out[slug] = {"ok": True, "alive": alive, "note": "полоса жива"}
            continue
        last = float(cooldown.get(slug) or 0.0)
        if last and (time.time() - last) < RETRY_COOLDOWN_S:
            out[slug] = {"ok": False, "error": "недавняя неудача — ждём %d с"
                         % int(RETRY_COOLDOWN_S - (time.time() - last))}
            continue
        if not script.is_file():
            cooldown[slug] = time.time()
            out[slug] = {"ok": False, "error": "нет скрипта полосы: %s" % script}
            log("СМОТРИТЕЛЬ: %s — нет скрипта (%s)" % (lane.get("name"), script))
            continue
        res = lock.start_worker(slug, script,
                                alive_check=lambda lane=lane: bool(
                                    lane_alive(lane, list_python_processes())),
                                python=sys.executable)
        out[slug] = dict(res, name=lane.get("name"))
        if res.get("ok") and not res.get("already"):
            log("СМОТРИТЕЛЬ: %s упала — поднял (pid %s)"
                % (lane.get("name"), res.get("pid")))
        elif res.get("ok"):
            log("СМОТРИТЕЛЬ: %s — вторую копию не поднимаю" % lane.get("name"))
        else:
            cooldown[slug] = time.time()
            log("СМОТРИТЕЛЬ: %s — поднять не смог (%s)"
                % (lane.get("name"), res.get("error") or "причина неизвестна"))

    # ── демоны: их поднимает программа, но после её остановки — смотритель
    for spec in DAEMONS:
        slug = str(spec.get("slug") or "")
        script = daemon_script(spec)
        alive = daemon_alive(spec, procs)
        if alive:
            out[slug] = {"ok": True, "alive": alive, "note": "демон жив"}
            continue
        if program_alive():
            # Программа жива ⇒ демоном занимается её надзиратель (не лезем).
            out[slug] = {"ok": True, "note": "программа жива — демон её"}
            continue
        last = float(cooldown.get(slug) or 0.0)
        if last and (time.time() - last) < RETRY_COOLDOWN_S:
            out[slug] = {"ok": False, "error": "недавняя неудача — ждём %d с"
                         % int(RETRY_COOLDOWN_S - (time.time() - last))}
            continue
        if not script.is_file():
            cooldown[slug] = time.time()
            out[slug] = {"ok": False, "error": "нет скрипта демона: %s" % script}
            log("СМОТРИТЕЛЬ: %s — нет скрипта (%s)" % (spec.get("name"), script))
            continue
        apply_proxy_env()
        res = lock.start_worker(slug, script,
                                alive_check=lambda spec=spec: bool(
                                    daemon_alive(spec, list_python_processes())),
                                python=sys.executable)
        out[slug] = dict(res, name=spec.get("name"))
        if res.get("ok") and not res.get("already"):
            log("СМОТРИТЕЛЬ: %s умер — поднял (pid %s) (программа остановлена)"
                % (spec.get("name"), res.get("pid")))
        elif res.get("ok"):
            log("СМОТРИТЕЛЬ: %s — вторую копию не поднимаю" % spec.get("name"))
        else:
            cooldown[slug] = time.time()
            log("СМОТРИТЕЛЬ: %s — поднять не смог (%s)"
                % (spec.get("name"), res.get("error") or "причина неизвестна"))
    return out


def status(procs: list[tuple[int, str]] | None = None) -> int:
    """Отчёт: какие полосы живы и кто смотрит."""
    procs = list_python_processes() if procs is None else procs
    # ⚠️ Сам отчёт (`--status`) — процесс с именем смотрителя в командной строке.
    # Без исключения отчёт называл бы смотрителем самого себя.
    watchers = [pid for pid, command in procs
                if "night_watchdog" in str(command or "").lower()
                and pid != os.getpid()]
    print("=" * 78)
    print("Смотритель ночных полос: %s"
          % ("жив (pid %s)" % ", ".join(str(p) for p in watchers)
             if watchers else "НЕ запущен"))
    for lane in LANES:
        alive = lane_alive(lane, procs)
        script = lane_script(lane)
        print("  %-26s %-10s %s"
              % (lane.get("name"), "ЖИВА" if alive else "МЕРТВА",
                 script if script.is_file() else "(нет скрипта: %s)" % script))
    for spec in DAEMONS:
        alive = daemon_alive(spec, procs)
        script = daemon_script(spec)
        print("  %-26s %-10s %s"
              % (spec.get("name"), "ЖИВ" if alive else "МЁРТВ",
                 script if script.is_file() else "(нет скрипта: %s)" % script))
    print("Программа «МиниГен»: %s"
          % ("жива — демонов ведёт её надзиратель"
             if program_alive() else "остановлена — демонов поднимает смотритель"))
    print("Журнал: %s" % LOG)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Смотритель ночных полос (#1190)")
    ap.add_argument("--once", action="store_true", help="один проход и выход")
    ap.add_argument("--status", action="store_true", help="только отчёт")
    args = ap.parse_args()

    if args.status:
        return status()

    if args.once:
        # Один проход и выход — для проверки руками (и для приёмки): полосы
        # мёртвые поднимаются, живые — не трогаются.
        check_once(cooldown={})
        return 0

    if watchdog_alive():
        log("СМОТРИТЕЛЬ: надзиратель уже есть — второй не поднимаю")
        return 0
    _write_pid()
    log("=== смотритель ночных полос запущен (pid %s) ===" % os.getpid())
    cooldown: dict = {}
    try:
        while True:
            try:
                _write_pid()       # файл pid — свежий (диагностика: кто смотрит)
                check_once(cooldown=cooldown)
            except Exception as exc:  # noqa: BLE001 — смотритель не должен падать
                log("СМОТРИТЕЛЬ: проход не удался (%s)" % exc)
            time.sleep(CHECK_EVERY_S)
    except KeyboardInterrupt:
        log("СМОТРИТЕЛЬ: остановлен")
    finally:
        _clear_pid()
    return 0


if __name__ == "__main__":
    sys.exit(main())
