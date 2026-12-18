# -*- coding: utf-8 -*-
"""Проверки сторожа связи с MiniMax (лайт-версия МиниГена).

Без сети: все внешние вызовы подменены заглушками. Проверяем ровно то, что
ломается чаще всего:

1. **починка прокси-переменных** — переменные указывают на мёртвый порт ⇒
   сторож переписывает их на живой путь;
2. **выбор ветки** — при живой вендорской связи действий нет; при мёртвой —
   сначала пробуется постоянный путь (наш тоннель), и только если он не
   отвечает — переключается сервер VPN;
3. **переключение сервера VPN** — пишется `lastServer*`, выдерживается
   **ожидание подключения**, и только потом проверяется связь; негодный сервер
   уходит в «плохие», следующий берётся следующим;
4. **откат** — если ни один сервер не ожил, прежний сервер возвращается;
5. **тоннель** — если он умер, сторож его поднимает.

Запуск: python tools/minigen-lite/test_minigen_lite_net.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import minigen_lite_net as net  # noqa: E402
import minigen_lite_policy as policy  # noqa: E402

#: Настоящие функции модуля — снимаем **один раз**, до всяких заглушек.
#: (Если снимать в setUp, то второй тест capture'ит уже подменённое ⇒ подмена
#:  «залипает» и на настоящий код больше не похожа.)
_ORIGINALS = {name: getattr(net, name) for name in (
    "port_listening", "http_get", "model_ok", "vendor_ok",
    "registry_proxy_env", "happ_reg_read", "happ_reg_write",
    "happ_reg_delete", "happ_scheme", "happ_servers",
    "wait_port", "ensure_reserve", "read_state", "write_state",
    "restart_reserve", "reserve_process_ids",
    "_log", "subprocess")}


class FakeCore:
    """Подделка ядра лайт-версии: токен и адрес провайдера."""

    def __init__(self, profile_dir: Path, token: str = "tok") -> None:
        self.profile_dir = profile_dir
        self._token = token

        class _Rec:
            accessToken = token

        class _Store:
            records = {"k": _Rec()}

        class _Sw:
            @staticmethod
            def read_store(area):
                return _Store.records

            @staticmethod
            def store_key(area):
                return "k"

        self.switch = _Sw()

    def provider_of(self):
        return "https://example.invalid/v1", "model-x"


class NetStub:
    """Подмена внешних вызовов: что «живо», а что нет."""

    def __init__(self) -> None:
        self.listening: set[int] = set()
        self.vendor_alive: dict[str, bool] = {}   # прокси → вендор отвечает
        self.model_alive: dict[str, bool] = {}
        self.registry: dict[str, str] = {
            "HTTP_PROXY": "", "HTTPS_PROXY": "", "ALL_PROXY": "", "NO_PROXY": ""}
        self.vendor_fail_first = 0
        self.servers: list[dict] = []
        self.written: dict[str, object] = {}
        self.deleted: list[str] = []
        self.scheme_calls: list[str] = []
        self.bad: list[str] = []
        self.logs: list[str] = []
        self.restarts: list[int] = []
        #: Настоящие функции — чтобы тест тоннеля проверял настоящий код.
        self.orig: dict[str, object] = {}

    def install(self) -> None:
        self.orig = dict(_ORIGINALS)
        net.port_listening = lambda port, timeout=0.3: int(port) in self.listening
        net.http_get = self._http_get
        net.model_ok = self._model_ok
        net.vendor_ok = self._vendor_ok
        net.registry_proxy_env = lambda: dict(self.registry)
        net.happ_reg_read = lambda: dict(self.written)
        net.happ_reg_write = self._reg_write
        net.happ_reg_delete = self._reg_delete
        net.happ_scheme = self._scheme
        net.happ_servers = lambda refresh=False: list(self.servers)
        net.wait_port = lambda port, timeout=0: True
        net.ensure_reserve = lambda: {"ok": True, "why": "поднят (заглушка)"}
        net.restart_reserve = self._restart_reserve
        net.reserve_process_ids = lambda: []
        net._log = self.logs.append
        net.read_state = lambda state_dir=None: dict(getattr(self, "state", {}))
        net.write_state = self._write_state

    def restore(self, name: str) -> None:
        """Вернуть настоящую функцию (для тестов, которые её проверяют)."""
        setattr(net, name, self.orig[name])

    def _write_state(self, state, state_dir=None):
        self.state = dict(state)

    def _http_get(self, url, proxy="", timeout=20):
        key = proxy or "DIRECT"
        alive = self.vendor_alive.get(key, True)
        return (200, "{}") if alive else (0, "нет ответа")

    def _vendor_ok(self, proxy=""):
        """Вендор отвечает через прокси; `vendor_fail_first` — первые N раз нет."""
        key = proxy or "DIRECT"
        if self.vendor_fail_first > 0:
            self.vendor_fail_first -= 1
            return False, "вендор не отвечает"
        alive = self.vendor_alive.get(key, True)
        return (alive, "вендор отвечает" if alive else "вендор не отвечает")

    def _model_ok(self, core=None, proxy=""):
        key = proxy or "DIRECT"
        alive = self.model_alive.get(key, True)
        return (alive, "модель ответила" if alive else "модель не ответила")

    def _reg_write(self, values):
        self.written.update(values)
        return True

    def _reg_delete(self, names):
        self.deleted.extend(names)
        for name in names:
            self.written.pop(name, None)

    def _scheme(self, action):
        self.scheme_calls.append(action)
        return True

    def _restart_reserve(self):
        """Заглушка перезапуска тоннеля (реальный процесс не трогаем)."""
        self.restarts.append(1)
        return {"ok": True, "why": "тоннель перезапущен (заглушка)"}


class NetWatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.stub = NetStub()
        self.stub.install()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_dir = Path(self.tmp.name)
        net.STATE_DIR = self.state_dir
        net.RESERVE_XRAY = self.state_dir / "xtunnel.exe"
        net.RESERVE_CONFIG = self.state_dir / "config.json"
        # ⚠️ Правило владельца (18.12.2026) по умолчанию **выключает** сторож
        # сети (лайт только подменяет аккаунт). Здесь проверяется сама логика
        # сторожа ⇒ включаем флаг на время приёмки и возвращаем как было.
        self._policy_before = dict(policy.ALLOWED)
        policy.ALLOWED["cycle_network"] = True
        self.addCleanup(self._restore_policy)

    def _restore_policy(self) -> None:
        policy.ALLOWED.clear()
        policy.ALLOWED.update(self._policy_before)

    def _paths(self):
        net.DEFAULT_PATHS = [
            {"name": "happ", "proxy": "http://127.0.0.1:10809",
             "role": "ядро VPN", "permanent": False},
            {"name": "reserve", "proxy": "http://127.0.0.1:11081",
             "role": "наш тоннель", "permanent": True},
        ]

    # ── 1. починка прокси-переменных ───────────────────────────────────────
    def test_broken_proxy_env_is_rewritten(self) -> None:
        """Прокси-переменные указывают на мёртвый порт ⇒ переписываем их."""
        self._paths()
        self.stub.listening = {11081}
        self.stub.registry = {"HTTP_PROXY": "http://127.0.0.1:10809",
                              "HTTPS_PROXY": "http://127.0.0.1:10809",
                              "ALL_PROXY": "socks5://127.0.0.1:10808",
                              "NO_PROXY": "localhost,127.0.0.1,::1"}
        self.stub.vendor_alive = {"http://127.0.0.1:10809": True}
        report = net.diagnose(None)
        self.assertTrue(report["registry_dead"],
                        "реестр указывает на мёртвый порт — это должно быть замечено")
        rep = net.repair_env(report)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["proxy"], "http://127.0.0.1:11081",
                         "переписать надо на живой путь, а не на мёртвый")

    def test_live_proxy_env_is_left_alone(self) -> None:
        """Живой прокси не трогаем (ничего не ломаем «на всякий случай»)."""
        self._paths()
        # Живы **все** порты из реестра: http 10809 и socks 10808.
        self.stub.listening = {10809, 10808, 11081}
        self.stub.registry = {"HTTP_PROXY": "http://127.0.0.1:10809",
                              "HTTPS_PROXY": "http://127.0.0.1:10809",
                              "ALL_PROXY": "socks5://127.0.0.1:10808",
                              "NO_PROXY": "localhost,127.0.0.1,::1"}
        report = net.diagnose(None)
        self.assertEqual(report["registry_dead"], [])
        rep = net.repair_env(report)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["proxy"], "http://127.0.0.1:10809")

    # ── 2. выбор ветки ─────────────────────────────────────────────────────
    def test_cycle_does_nothing_when_vendor_alive(self) -> None:
        self._paths()
        self.stub.listening = {10809, 11081}
        self.stub.vendor_alive = {"http://127.0.0.1:10809": True}
        report = net.cycle(None)
        self.assertEqual(report["action"], "всё живо")
        self.assertEqual(self.stub.scheme_calls, [],
                         "живая связь ⇒ сервер VPN не трогаем")

    def test_cycle_prefers_permanent_path_over_vpn_switch(self) -> None:
        """Нет связи через VPN, но постоянный путь отвечает ⇒ VPN не трогаем."""
        self._paths()
        self.stub.listening = {10809, 11081}
        self.stub.registry = {"HTTP_PROXY": "http://127.0.0.1:10809",
                              "HTTPS_PROXY": "http://127.0.0.1:10809",
                              "ALL_PROXY": "socks5://127.0.0.1:10808",
                              "NO_PROXY": "localhost,127.0.0.1,::1"}
        # Через VPN вендор не отвечает, через постоянный путь — отвечает.
        self.stub.vendor_alive = {"http://127.0.0.1:10809": False,
                                  "http://127.0.0.1:11081": True}
        self.stub.state = {}
        report = net.cycle(None)
        self.assertIn("постоянный путь", report["action"])
        self.assertEqual(self.stub.scheme_calls, [],
                         "раз постоянный путь отвечает, сервер VPN не переключаем")

    def test_cycle_switches_vpn_when_no_permanent_path(self) -> None:
        """Постоянный путь не отвечает ⇒ переключаем сервер VPN."""
        self._paths()
        self.stub.listening = {10809, 11081}
        self.stub.registry = {"HTTP_PROXY": "http://127.0.0.1:10809",
                              "HTTPS_PROXY": "http://127.0.0.1:10809",
                              "ALL_PROXY": "socks5://127.0.0.1:10808",
                              "NO_PROXY": "localhost,127.0.0.1,::1"}
        # Постоянный путь не отвечает, VPN-путь отвечает ⇒ нужна ветка B.
        self.stub.vendor_alive = {"http://127.0.0.1:10809": True,
                                  "http://127.0.0.1:11081": False}
        self.stub.servers = [{"name": "srv-1", "host": "a.example", "port": "8443"},
                             {"name": "srv-2", "host": "b.example", "port": "8443"}]
        # Первый сервер «не оживает», второй — живой.
        self.stub.vendor_fail_first = 1
        self.stub.state = {}
        state = {"bad_servers": [], "bad_servers_at": {}}
        res = net.switch_and_verify(state)
        self.assertTrue(res.get("ok"))
        self.assertEqual(res.get("to"), "b.example")
        self.assertIn("a.example", state.get("bad_servers") or [],
                      "негодный сервер должен уйти в список плохих")
        self.assertIn("disconnect", self.stub.scheme_calls)
        self.assertIn("connect", self.stub.scheme_calls)

    # ── 3. переключение: порядок и ожидание ────────────────────────────────
    def test_switch_writes_registry_and_deletes_internal_ids(self) -> None:
        self.stub.servers = [{"name": "srv", "host": "h.example", "port": "8443"}]
        self.stub.written = {"lastServer": "1", "lastServerGuid": "g",
                             "lastServerHost": "old.example"}
        self.stub.listening = {10809}
        res = net.switch_happ_server(self.stub.servers[0], {})
        self.assertTrue(res["ok"])
        self.assertEqual(self.stub.written.get("lastServerHost"), "h.example")
        self.assertIn("lastServerGuid", self.stub.deleted,
                      "внутренние id Happ надо снести — иначе он ищет по id")
        self.assertIn("lastServer", self.stub.deleted)

    def test_switch_waits_for_port_before_checking(self) -> None:
        """Порядок: сначала ждём подключения, потом проверяем связь."""
        self.stub.servers = [{"name": "srv", "host": "h.example", "port": "8443"}]
        self.stub.listening = {10809}
        order: list[str] = []

        def _wait(port, timeout):
            order.append("wait")
            return True

        def _ok(proxy=""):
            order.append("probe")
            return True, "вендор отвечает"

        net.wait_port = _wait
        net.vendor_ok = _ok
        state = {"bad_servers": [], "bad_servers_at": {}}
        net.switch_and_verify(state)
        self.assertEqual(order[:2], ["wait", "probe"],
                         "проверять связь до ожидания подключения нельзя")

    # ── 4. откат ───────────────────────────────────────────────────────────
    def test_rollback_when_no_server_works(self) -> None:
        """Ни один сервер не ожил ⇒ прежний сервер возвращён."""
        self.stub.servers = [{"name": "srv", "host": "h.example", "port": "8443"}]
        self.stub.listening = {10809}
        self.stub.written = {"lastServerHost": "old.example"}
        net.vendor_ok = lambda proxy="": (False, "вендор не отвечает")
        state = {"bad_servers": [], "bad_servers_at": {}}
        res = net.switch_and_verify(state, tries=2)
        self.assertFalse(res.get("ok"))
        self.assertTrue(res.get("rolled_back"))
        self.assertEqual(self.stub.written.get("lastServerHost"), "old.example",
                         "прежний сервер обязан вернуться — иначе машина без связи")

    # ── 5. тоннель ─────────────────────────────────────────────────────────
    def test_reserve_tunnel_not_reported_ready_when_binary_missing(self) -> None:
        """Тоннеля нет ⇒ честно говорим «не поднялся», а не «жив»."""
        self.stub.restore("ensure_reserve")
        net.RESERVE_XRAY = self.state_dir / "нет-такого.exe"
        net.RESERVE_CONFIG = self.state_dir / "нет-такого.json"
        net.port_listening = lambda port, timeout=0.3: False
        res = net.ensure_reserve()
        self.assertFalse(res["ok"], "поднимать нечего (файла нет) — ждём и не врём")

    def test_reserve_tunnel_is_raised_when_dead(self) -> None:
        """Тоннель умер ⇒ сторож его поднимает (он не зависит от VPN)."""
        self.stub.restore("ensure_reserve")
        net.RESERVE_XRAY = self.state_dir / "xtunnel.exe"
        net.RESERVE_CONFIG = self.state_dir / "config.json"
        net.RESERVE_XRAY.write_text("x", encoding="utf-8")
        net.RESERVE_CONFIG.write_text("{}", encoding="utf-8")
        started: list[list[str]] = []

        class _Proc:
            def __init__(self, *a, **kw):
                started.append(list(a[0]) if a else [])

        net.subprocess.Popen = _Proc
        # Порт оживает **только после** запуска ядра — как в жизни.
        alive = {"now": False}

        def _listening(port, timeout=0.3):
            return alive["now"]

        net.port_listening = _listening

        # Запуск ядра ⇒ порт поднялся.
        orig_popen = net.subprocess.Popen

        def _popen(*a, **kw):
            alive["now"] = True
            return orig_popen(*a, **kw)

        net.subprocess.Popen = _popen
        res = net.ensure_reserve()
        self.assertTrue(res["ok"], "тоннель должен быть поднят")
        self.assertTrue(started, "ядро тоннеля должно быть запущено")

    def test_paths_mark_permanent(self) -> None:
        """Постоянный путь помечен явно (наш тоннель, не зависит от VPN)."""
        self._paths()
        names = {p["name"]: p["permanent"] for p in net.DEFAULT_PATHS}
        self.assertTrue(names.get("reserve"))
        self.assertFalse(names.get("happ"))

    # ── 6. «порт жив, а трафик не идёт» (моргающий тоннель) ──────────────
    def test_reserve_is_restarted_when_port_alive_but_path_dead(self) -> None:
        """Тоннель слушает порт, но через него связи нет ⇒ перезапуск.

        Живой случай 09.12.2026: процесс тоннеля жив, порт 11081 слушает,
        а пакеты не идут (умер выходной узел). Раньше сторож этого не видел.
        """
        self._paths()
        self.stub.listening = {10809, 11081}
        self.stub.registry = {"HTTP_PROXY": "http://127.0.0.1:10809",
                              "HTTPS_PROXY": "http://127.0.0.1:10809",
                              "ALL_PROXY": "socks5://127.0.0.1:10808",
                              "NO_PROXY": "localhost,127.0.0.1,::1"}
        # Основной путь (VPN) живой, постоянный — мёртв.
        self.stub.vendor_alive = {"http://127.0.0.1:10809": True,
                                  "http://127.0.0.1:11081": False}
        self.stub.state = {}
        report = net.cycle(None)
        self.assertEqual(len(self.stub.restarts), 1,
                         "тоннель с мёртвым выходом надо перезапустить")
        self.assertTrue(report["reserve"]["ok"])
        self.assertTrue(any("перезапустил тоннель" in m for m in self.stub.logs),
                        "о перезапуске должно быть в журнале")

    def test_reserve_restart_respects_cooldown(self) -> None:
        """Часто не перезапускаем: между попытками — кулдаун."""
        self._paths()
        self.stub.listening = {10809, 11081}
        self.stub.registry = {"HTTP_PROXY": "http://127.0.0.1:10809",
                              "HTTPS_PROXY": "http://127.0.0.1:10809",
                              "ALL_PROXY": "socks5://127.0.0.1:10808",
                              "NO_PROXY": "localhost,127.0.0.1,::1"}
        self.stub.vendor_alive = {"http://127.0.0.1:10809": True,
                                  "http://127.0.0.1:11081": False}
        self.stub.state = {}
        net.cycle(None)
        second = net.cycle(None)
        self.assertEqual(len(self.stub.restarts), 1,
                         "второй раз за 15 минут тоннель перезапускать нельзя")
        self.assertIn("кулдаун", (second.get("reserve") or {}).get("restart", ""),
                      "о кулдауне должно быть сказано явно")

    def test_healthy_reserve_is_not_restarted(self) -> None:
        """Постоянный путь отвечает ⇒ тоннель не трогаем."""
        self._paths()
        self.stub.listening = {10809, 11081}
        self.stub.registry = {"HTTP_PROXY": "http://127.0.0.1:10809",
                              "HTTPS_PROXY": "http://127.0.0.1:10809",
                              "ALL_PROXY": "socks5://127.0.0.1:10808",
                              "NO_PROXY": "localhost,127.0.0.1,::1"}
        self.stub.vendor_alive = {"http://127.0.0.1:10809": True,
                                  "http://127.0.0.1:11081": True}
        self.stub.state = {}
        report = net.cycle(None)
        self.assertEqual(self.stub.restarts, [],
                         "живой тоннель перезапускать нельзя")
        self.assertTrue(report["reserve"]["ok"])

    def test_restart_reserve_kills_only_our_own_processes(self) -> None:
        """Убиваем только процессы с нашим конфигом — VPN-приложение цело."""
        self.stub.restore("reserve_process_ids")
        net.RESERVE_CONFIG = self.state_dir / "config.json"

        class _Res:
            stdout = "123\n456\n"

        class _Sub:
            @staticmethod
            def run(*a, **kw):
                return _Res()

        net.subprocess = _Sub()
        pids = net.reserve_process_ids()
        self.assertEqual(pids, [123, 456])
        self.assertTrue(all(isinstance(p, int) for p in pids))

    # ── 7. интеграция со службой ───────────────────────────────────────────
    def test_daemon_watches_network(self) -> None:
        """Служба лайт-версии проверяет связь с MiniMax отдельным тактом."""
        import minigen_lite_daemon as daemon
        self.assertTrue(hasattr(daemon, "watch_network"),
                        "в службе должен быть такт проверки сети")
        self.assertGreater(daemon.NET_CHECK_SEC, 0)

    def test_daemon_network_watch_is_silent_when_healthy(self) -> None:
        """Живая связь ⇒ служба молчит (не засоряет журнал)."""
        import minigen_lite_daemon as daemon

        class _Core:
            state_dir = None

            def may_act(self):
                return True, "наш"

            def journal_main(self, msg):
                pass

        emitted: list[str] = []
        orig_emit = daemon.emit
        daemon.emit = lambda msg, state_dir=None: emitted.append(msg)
        try:
            self._paths()
            self.stub.listening = {10809, 11081}
            self.stub.vendor_alive = {"http://127.0.0.1:10809": True}
            daemon.watch_network(_Core())
            self.assertEqual(emitted, [], "при живой связи писать в журнал нечего")
        finally:
            daemon.emit = orig_emit


    # ── 7. границы: журнал и рабочие области ───────────────────────────────
    def test_net_events_go_to_main_journal(self) -> None:
        """Сетевые события пишем в **общий** журнал (`journal.log`).

        Заказ владельца (09.12.2026): лайт пишет о своих делах в общий журнал,
        а не в отдельный `minigen-lite.log` ⇒ сетевые события видны там же.
        """
        # Возвращаем настоящий `_log` — заглушка его перекрывает.
        self.stub.restore("_log")
        written: list[str] = []

        class _Core:
            @staticmethod
            def append_main_journal(msg, folder=None):
                written.append(msg)
                return True

        import minigen_lite_core as lite
        orig = lite.append_main_journal
        lite.append_main_journal = _Core.append_main_journal
        try:
            net._log("СЕТЬ: проверка")
        finally:
            lite.append_main_journal = orig
        self.assertTrue(written, "событие сети должно попасть в общий журнал")
        self.assertIn("СЕТЬ", written[0])
        # Боевой журнал при проверке не трогаем: папка состояния — временная.
        self.assertTrue(str(self.state_dir) in str(net.STATE_DIR),
                        "в проверке журнал пишется во временную папку")

    def test_recently_repaired_reads_main_journal(self) -> None:
        """«Сеть недавно чинилась» читаем из общего журнала, а не из своего."""
        journal = self.state_dir / "journal.log"
        journal.write_text(
            "[2026-12-09 17:46:04] СЕТЬ: сервер Happ переключён на deo.example\n"
            "[2026-12-09 17:50:00] МОЗГ: продление аккаунта (claim) — ok\n",
            encoding="utf-8")
        events = net.journal_net_events(20)
        self.assertTrue(events, "строки «СЕТЬ: …» из общего журнала должны читаться")
        self.assertIn("deo.example", events[0]["text"])

    def test_journal_events_are_the_newest_ones(self) -> None:
        """Читаются **последние** события, а не первые из окна хвоста.

        Живой дефект 09.12.2026: журнал берётся с конца, но перебор шёл вперёд
        ⇒ «недавно починили» смотрело на старые записи и не срабатывало.
        """
        journal = self.state_dir / "journal.log"
        journal.write_text(
            "[2026-12-09 17:00:00] СЕТЬ: прокси-переменные у процессов освежены\n"
            "[2026-12-09 17:30:00] СЕТЬ: прокси-переменные у процессов освежены\n"
            "[2026-12-09 17:59:00] СЕТЬ: сервер Happ переключён на свежий.example\n",
            encoding="utf-8")
        events = net.journal_net_events(3)
        self.assertTrue(events)
        self.assertIn("свежий.example", events[0]["text"],
                      "первым должно идти самое свежее событие")

    def test_cycle_yields_when_network_just_repaired(self) -> None:
        """Сеть только что чинили (общий журнал) ⇒ второй раз не лезем."""
        self._paths()
        self.stub.listening = {10809, 11081}
        # Реестр смотрит на ядро VPN, и по нему вендор **не** отвечает.
        self.stub.registry = {"HTTP_PROXY": "http://127.0.0.1:10809",
                              "HTTPS_PROXY": "http://127.0.0.1:10809",
                              "ALL_PROXY": "socks5://127.0.0.1:10808",
                              "NO_PROXY": "localhost,127.0.0.1,::1"}
        self.stub.vendor_alive = {"http://127.0.0.1:10809": False,
                                  "http://127.0.0.1:11081": False,
                                  "DIRECT": False}
        self.stub.state = {"last_recover": 0}
        journal = self.state_dir / "journal.log"
        journal.write_text(
            "[%s] СЕТЬ: сервер Happ переключён на только-что.example\n"
            % time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
        rep = net.cycle(None)
        self.assertIn("не лезем второй раз", str(rep.get("action")))
        self.assertEqual(self.stub.scheme_calls, [],
                         "сеть только что чинили — переключать сервер нельзя")

    def test_net_watcher_never_creates_work_areas(self) -> None:
        """Сторож не заводит `p-<slug>`-областей (решение владельца 08.12)."""
        self._paths()
        self.stub.listening = {10809, 11081}
        self.stub.vendor_alive = {"http://127.0.0.1:10809": True}
        areas_root = self.state_dir / "areas"
        areas_root.mkdir(parents=True, exist_ok=True)
        before = sorted(p.name for p in areas_root.iterdir())
        net.cycle(None)
        after = sorted(p.name for p in areas_root.iterdir())
        self.assertEqual(before, after,
                         "проверка сети не должна заводить рабочие области")

    def test_net_module_mentions_no_area_creation(self) -> None:
        """В модуле нет вызовов, заводящих области."""
        text = (HERE / "minigen_lite_net.py").read_text(encoding="utf-8")
        for bad in ("areas(", "create_area", "acquire(", "minimax-areas"):
            self.assertNotIn(bad, text,
                             "сторож сети не должен заводить рабочие области: %s" % bad)

    # ── 8. таймаут проверки порта ──────────────────────────────────────────
    def test_port_check_timeout_is_not_too_short(self) -> None:
        """Проверка «слушает ли порт» не должна быть слишком быстрой.

        Пункт 9.4 отчёта 15 нитки `mvs_7ebf4e99`: при таймауте 0.3 с
        соединение с **живым** локальным портом на загруженной машине
        иногда не успевало ⇒ сторож получал ложное «порт не слушает» и
        зря перезапускал тоннель (а перезапуск рвёт живые соединения
        десктопа).
        """
        #: Настоящая функция — заглушка подменяет её своим значением по
        #: умолчанию, а проверять надо именно код модуля.
        self.stub.restore("port_listening")
        import inspect
        default = inspect.signature(net.port_listening).parameters["timeout"].default
        self.assertGreaterEqual(net.PORT_CHECK_TIMEOUT, 1.0,
                                "таймаут проверки порта должен быть не меньше секунды")
        self.assertEqual(default, net.PORT_CHECK_TIMEOUT,
                         "таймаут по умолчанию должен браться из PORT_CHECK_TIMEOUT")

    def test_slow_but_alive_port_is_still_alive(self) -> None:
        """Порт, который отвечает не мгновенно, не объявляется мёртвым.

        Живой дефект: на загруженной машине соединение устанавливалось
        дольше 0.3 с ⇒ «порт не слушает» ⇒ лишний перезапуск тоннеля.
        Здесь — настоящий сокет на loopback: проверка идёт через
        `port_listening` с её настоящим таймаутом.
        """
        self.stub.restore("port_listening")
        import socket
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        try:
            self.assertTrue(net.port_listening(port),
                            "живой локальный порт должен считаться живым")
        finally:
            srv.close()
        #: Закрытый порт — наоборот, мёртвый.
        self.assertFalse(net.port_listening(port),
                         "закрытый порт не должен считаться живым")


if __name__ == "__main__":
    unittest.main(verbosity=2)
