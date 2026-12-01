"""Прокси окна и фонового режима: сверка с реестром машины (промт КАРМАНА #499).

Запуск:  python -m unittest discover -s bridge/tests -t . -v

Что проверяем (и почему именно это):

- **(а)** окружение с мёртвым `HTTP_PROXY` + реестр с живым прокси ⇒ переменные
  приведены к реестру (окно не наследует прокси сессии);
- **(б)** реестра нет ⇒ переменные прокси **обнулены** (не наследуются);
- **(в)** реестр указывает на мёртвый прокси ⇒ программа по нему **не идёт**
  (идёт напрямую);
- **opener urllib**: переменные окружения после первого запроса уже не действуют
  — `ProxyHandler` замирает на адресе прокси. Без пересборки opener правило не
  работает (живой случай 01.12.2026: `WinError 10061` даже после смены
  переменных);
- **(г)** режимы «без окна» и «вкладка» не сломались: `core.refresh_env` по
  прежнему вызывается **перед** запуском агента.
"""

from __future__ import annotations

import http.server
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_proxy as proxy        # noqa: E402

#: Все переменные прокси, которые правит программа (в обоих регистрах).
ALL_VARS = proxy.PROXY_VARS + proxy.LOWER_VARS


class _Handler(http.server.BaseHTTPRequestHandler):
    """Простейший «прокси»: отвечает на любой GET."""

    def do_GET(self) -> None:  # noqa: N802 — имя из стандартной библиотеки
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args) -> None:
        pass


class ProxyRegistryTest(unittest.TestCase):
    """Сверка переменных прокси с реестром машины."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.registry = Path(self.tmp.name) / "proxy-env.json"
        self._sockets: list[socket.socket] = []
        self._servers: list[http.server.ThreadingHTTPServer] = []
        self._saved = {name: os.environ.get(name) for name in ALL_VARS}
        self._saved_registry = os.environ.get(proxy.REGISTRY_ENV)
        os.environ[proxy.REGISTRY_ENV] = str(self.registry)
        for name in ALL_VARS:
            os.environ.pop(name, None)
        urllib.request.install_opener(urllib.request.build_opener())

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        if self._saved_registry is None:
            os.environ.pop(proxy.REGISTRY_ENV, None)
        else:
            os.environ[proxy.REGISTRY_ENV] = self._saved_registry
        for sock in self._sockets:
            try:
                sock.close()
            except OSError:
                pass
        for server in self._servers:
            server.shutdown()
            server.server_close()
        urllib.request.install_opener(urllib.request.build_opener())
        self.tmp.cleanup()

    # ── помощники ──────────────────────────────────────────────────────────
    def write_registry(self, data: dict) -> None:
        self.registry.write_text(json.dumps(data, ensure_ascii=False),
                                 encoding="utf-8")

    def live_port(self) -> int:
        """Порт живого «прокси» — настоящий HTTP-сервер.

        ⚠️ **Без `SO_REUSEADDR`**: на Windows такой сокет может «украсть» порт
        чужого процесса (например, живой прокси машины) — а это уже не тест,
        а порча машины владельца. И сервер, а не голый сокет: у голого забивается
        очередь соединений, и второй connect отваливается по таймауту.
        """
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self._servers.append(server)
        return int(server.server_address[1])

    def dead_port(self) -> int:
        """Порт, который никто не слушает (мёртвый прокси)."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
        sock.close()
        return port

    # ── (а) мёртвое окружение, живой реестр ───────────────────────────────
    def test_dead_env_is_replaced_by_registry(self) -> None:
        """Окно не наследует прокси сессии — берёт из реестра."""
        port = self.live_port()
        self.write_registry({"HTTP_PROXY": "http://127.0.0.1:%d" % port,
                             "HTTPS_PROXY": "http://127.0.0.1:%d" % port,
                             "ALL_PROXY": "socks5://127.0.0.1:%d" % port,
                             "NO_PROXY": "localhost,127.0.0.1,::1"})
        dead = self.dead_port()
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:%d" % dead
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:%d" % dead
        os.environ["ALL_PROXY"] = "socks5://127.0.0.1:%d" % dead

        report = proxy.reconcile()

        self.assertEqual(report["source"], "registry")
        self.assertEqual(os.environ["HTTP_PROXY"], "http://127.0.0.1:%d" % port)
        self.assertEqual(os.environ["HTTPS_PROXY"], "http://127.0.0.1:%d" % port)
        self.assertEqual(os.environ["ALL_PROXY"], "socks5://127.0.0.1:%d" % port)
        self.assertEqual(os.environ["NO_PROXY"], "localhost,127.0.0.1,::1")

    # ── (б) реестра нет ───────────────────────────────────────────────────
    def test_missing_registry_clears_proxy(self) -> None:
        """Реестра нет ⇒ прокси не наследуется, программа идёт напрямую."""
        dead = self.dead_port()
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:%d" % dead
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:%d" % dead
        os.environ["ALL_PROXY"] = "socks5://127.0.0.1:%d" % dead

        report = proxy.reconcile()

        self.assertEqual(report["source"], "direct")
        self.assertNotIn("HTTP_PROXY", os.environ)
        self.assertNotIn("HTTPS_PROXY", os.environ)
        self.assertNotIn("ALL_PROXY", os.environ)
        # На Windows системный прокси иначе подхватился бы — «*» его отключает.
        self.assertEqual(os.environ["NO_PROXY"], "*")

    def test_broken_registry_is_treated_as_missing(self) -> None:
        """Битый реестр — то же, что его нет: прямо, без наследования."""
        self.registry.write_text("{это не json", encoding="utf-8")
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:%d" % self.dead_port()

        report = proxy.reconcile()

        self.assertEqual(report["source"], "direct")
        self.assertNotIn("HTTP_PROXY", os.environ)

    # ── (в) реестр указывает на мёртвый прокси ────────────────────────────
    def test_dead_registry_proxy_is_not_used(self) -> None:
        """Мёртвый прокси из реестра ⇒ по нему не идём (идём напрямую)."""
        dead = self.dead_port()
        self.write_registry({"HTTP_PROXY": "http://127.0.0.1:%d" % dead,
                             "HTTPS_PROXY": "http://127.0.0.1:%d" % dead,
                             "ALL_PROXY": "socks5://127.0.0.1:%d" % dead,
                             "NO_PROXY": "localhost,127.0.0.1,::1"})
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:%d" % dead

        report = proxy.reconcile()

        self.assertEqual(report["source"], "direct")
        self.assertNotIn("HTTP_PROXY", os.environ)
        self.assertNotIn("HTTPS_PROXY", os.environ)
        self.assertNotIn("ALL_PROXY", os.environ)
        self.assertTrue(report["dead"], report)

    def test_dead_socks_is_dropped_but_live_http_kept(self) -> None:
        """Мёртвый socks отбрасывается, живой http остаётся."""
        live = self.live_port()
        dead = self.dead_port()
        self.write_registry({"HTTP_PROXY": "http://127.0.0.1:%d" % live,
                             "HTTPS_PROXY": "http://127.0.0.1:%d" % live,
                             "ALL_PROXY": "socks5://127.0.0.1:%d" % dead})

        report = proxy.reconcile()

        self.assertEqual(report["source"], "registry")
        self.assertEqual(os.environ["HTTP_PROXY"], "http://127.0.0.1:%d" % live)
        self.assertNotIn("ALL_PROXY", os.environ)

    # ── нижний регистр ────────────────────────────────────────────────────
    def test_lowercase_vars_are_cleared_too(self) -> None:
        """Часть библиотек читает `http_proxy` — её тоже убираем."""
        dead = self.dead_port()
        os.environ["http_proxy"] = "http://127.0.0.1:%d" % dead
        os.environ["https_proxy"] = "http://127.0.0.1:%d" % dead
        os.environ["all_proxy"] = "socks5://127.0.0.1:%d" % dead
        os.environ["no_proxy"] = "*"

        proxy.reconcile()

        self.assertNotIn("http_proxy", os.environ)
        self.assertNotIn("https_proxy", os.environ)
        self.assertNotIn("all_proxy", os.environ)

    # ── opener urllib: правило без пересборки не действует ────────────────
    def test_frozen_opener_is_replaced(self) -> None:
        """⚠️ Главная ловушка: `urlopen` держит адрес прокси навсегда.

        Без пересборки opener переменные окружения после первого запроса не
        действуют — и живой прокси не спасает (живой случай 01.12.2026).
        """
        server_port = self.live_port()
        try:
            dead = self.dead_port()
            os.environ["HTTP_PROXY"] = "http://127.0.0.1:%d" % dead
            os.environ["HTTPS_PROXY"] = "http://127.0.0.1:%d" % dead
            os.environ["NO_PROXY"] = ""
            os.environ["no_proxy"] = ""
            url = "http://vendor.invalid/probe"

            # 1) мёртвый прокси — ответа нет вовсе
            with self.assertRaises(urllib.error.URLError):
                urllib.request.urlopen(url, timeout=5)

            # 2) реестр указывает на живой прокси — сверка, затем запрос
            self.write_registry({"HTTP_PROXY": "http://127.0.0.1:%d" % server_port,
                                 "HTTPS_PROXY": "http://127.0.0.1:%d" % server_port})
            proxy.reconcile()
            with urllib.request.urlopen(url, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
        finally:
            pass

    # ── окно и фоновый режим: мост сверяет прокси при старте ─────────────
    def test_bridge_start_applies_registry(self) -> None:
        """Старт моста (окно и фоновый режим) ⇒ прокси из реестра."""
        import minigen_bridge as bridge

        port = self.live_port()
        self.write_registry({"HTTP_PROXY": "http://127.0.0.1:%d" % port,
                             "HTTPS_PROXY": "http://127.0.0.1:%d" % port})
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:%d" % self.dead_port()

        # Живой журнал машины тест не трогает.
        old_load = bridge.state.load_daemons
        bridge.state.load_daemons = _raise_loader
        try:
            report = bridge.apply_registry_proxy()
        finally:
            bridge.state.load_daemons = old_load

        self.assertEqual(report["source"], "registry")
        self.assertEqual(os.environ["HTTP_PROXY"], "http://127.0.0.1:%d" % port)

    def test_bridge_main_reconciles_proxy_on_start(self) -> None:
        """⚠️ Проводка: `main()` сверяет прокси **до** всякой работы.

        Без этого окно и фоновый режим стартуют с окружением того, кто их
        запустил, — то есть с мёртвым прокси сессии (живой случай 01.12.2026).
        """
        import minigen_bridge as bridge

        calls: list[str] = []

        class FakeBridge:
            def start_agent_task_poll(self, every: float = 0.0) -> None:
                calls.append("poll")

        old_apply = bridge.apply_registry_proxy
        old_bridge = bridge.Bridge
        old_stdin = sys.stdin
        bridge.apply_registry_proxy = lambda: calls.append("proxy") or {}
        bridge.Bridge = FakeBridge
        sys.stdin = io.StringIO("")
        try:
            bridge.main()
        finally:
            bridge.apply_registry_proxy = old_apply
            bridge.Bridge = old_bridge
            sys.stdin = old_stdin

        self.assertIn("proxy", calls)
        self.assertEqual(calls[0], "proxy")

    # ── (г) режимы «без окна» и «вкладка» не сломались ────────────────────
    def test_headless_mode_still_refreshes_env_before_launch(self) -> None:
        """`core.refresh_env` по-прежнему вызывается ДО запуска агента."""
        import minigen_agent_chats as agent_chats
        import minigen_launch as launch

        calls: list[str] = []
        root = self.tmp.name

        class FakeProc:
            pid = 4242

            def poll(self) -> int | None:
                return None

        class FakeCore:
            def areas(self) -> list:
                return [{"slug": "ideas", "folder": "D:/ideas",
                         "dir": str(Path(root) / "p-ideas")}]

            def refresh_env(self) -> dict:
                calls.append("refresh_env")
                return {}

            def mcode_run(self, args, data_dir, **kwargs) -> FakeProc:
                calls.append("mcode_run")
                return FakeProc()

            def log(self, message: str) -> None:
                pass

        self.root = self.tmp.name
        self.root = self.tmp.name
        old_runs = launch.RUNS_DIR
        old_timeout = launch.START_TIMEOUT_S
        old_chats = agent_chats.CHATS_FILE
        launch.RUNS_DIR = Path(self.tmp.name) / "runs"
        launch.START_TIMEOUT_S = 0.0
        agent_chats.CHATS_FILE = Path(self.tmp.name) / "agent-chats.json"
        try:
            result = launch.start_headless(FakeCore(), {}, "ideas", text="привет")
        finally:
            launch.RUNS_DIR = old_runs
            launch.START_TIMEOUT_S = old_timeout
            agent_chats.CHATS_FILE = old_chats

        self.assertTrue(result.get("ok"), result)
        self.assertEqual(calls, ["refresh_env", "mcode_run"])


def _raise_loader() -> dict:
    """Заглушка: в тесте живой журнал машины не трогаем."""
    raise RuntimeError("в тесте ядро не грузим")


if __name__ == "__main__":
    unittest.main()
