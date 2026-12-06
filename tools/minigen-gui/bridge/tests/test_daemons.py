"""Тесты управления демонами и атомарной записи конфига.

Запуск:  python -m unittest discover -s bridge/tests -t . -v

Проверяем:

- **второй демон не поднимается**: если процесс уже жив — «уже работает»;
- **демон опознаётся по командной строке БЕЗ аргументов**: разовые вызовы
  (`--send`, `--list`) — не демон, иначе «демон жив» окажется правдой, пока
  его нет;
- **реальная** функция записи конфига (`write_projects`) не ломает чтение
  параллельному читателю — это боевой код, а не модель поведения.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BRIDGE_DIR))

import minigen_daemons as daemons   # noqa: E402
import minigen_state as state       # noqa: E402


class _FakeCore:
    """Ядро вместо боевого: журнал машины тест трогать не должен."""

    def log(self, msg: str) -> None:
        return None


#: Отметки «остановили по плану» тест пишет во временный файл — **боевую
#: машину трогать нельзя** (иначе тест оставил бы на ней отметку, а по ней
#: надзиратель решил бы, что падение «плановое»).
_TMP: dict = {}


def setUpModule() -> None:
    _TMP["dir"] = tempfile.TemporaryDirectory()
    _TMP["saved"] = daemons._planned_file
    _TMP["core"] = daemons._core
    daemons._planned_file = lambda: Path(_TMP["dir"].name) / "daemon-planned.json"
    # ⚠️ Ядро на живой машине — **боевое**: отметку оно пишет в боевой файл.
    # Тест отметок работает с файловым фолбэком программы ⇒ ядро отключаем.
    daemons._core = lambda: None


def tearDownModule() -> None:
    daemons._planned_file = _TMP["saved"]
    daemons._core = _TMP["core"]
    _TMP["dir"].cleanup()


def _reset_status_cache() -> None:
    """Сбросить кэш статуса демонов (иначе тесты видели бы чужой ответ)."""
    daemons._STATUS_CACHE.update({"at": 0.0, "value": None})

class DaemonMatchingTest(unittest.TestCase):
    """Опознание демона и запрет дубля."""

    def test_by_name(self) -> None:
        self.assertEqual(daemons.by_name("лечащий")["script"], "minimax-autheal.py")
        self.assertEqual(daemons.by_name("minimax-netwatch.py")["role"], "сеть")
        self.assertEqual(daemons.by_name("нет такого"), {})

    def test_start_refuses_duplicate(self) -> None:
        spec = daemons.DAEMONS[0]
        original = daemons.daemon_pids
        daemons.daemon_pids = lambda s: [4242]
        try:
            result = daemons.start(spec)
        finally:
            daemons.daemon_pids = original
        self.assertTrue(result["ok"])
        self.assertTrue(result["already"])
        self.assertEqual(result["pids"], [4242])

    def test_status_shape(self) -> None:
        original = daemons.daemon_pids_all
        daemons.daemon_pids_all = lambda: {"minimax-autheal.py": [1],
                                           "minimax-netwatch.py": [1],
                                           "minimax-sessionwatch.py": [1],
                                           # ⚠️ Смотритель ночных полос (промт
                                           # #1190) — тоже демон: его поднимает
                                           # и сторожит надзиратель демонов.
                                           "carousel/night_watchdog.py": [1]}
        original_view = daemons.supervisor_view
        daemons.supervisor_view = lambda: None      # надзирателя нет — смотрим сами
        _reset_status_cache()
        try:
            result = daemons.status()
        finally:
            daemons.daemon_pids_all = original
            daemons.supervisor_view = original_view
            _reset_status_cache()
        self.assertEqual(result["total"], len(daemons.DAEMONS))
        self.assertEqual(result["alive_count"], len(daemons.DAEMONS))
        for item in result["daemons"]:
            self.assertIn("name", item)
            self.assertIn("role", item)
            self.assertTrue(item["alive"])

    def test_pids_pattern_ignores_arguments(self) -> None:
        """Разовая команда с аргументом — не демон."""
        import re
        pattern = re.compile(r"(minimax-(?:netwatch|sessionwatch|autheal)\.py)\s*$")
        daemon_line = r"python C:\Users\valstan\bin\minimax-sessionwatch.py"
        one_shot = ('"python.exe" C:\\Users\\valstan\\bin\\minimax-sessionwatch.py '
                    '--send brain mvs_123 "текст"')
        self.assertTrue(pattern.search(daemon_line))
        self.assertIsNone(pattern.search(one_shot))


class SupervisorViewTest(unittest.TestCase):
    """Демонов спрашивает надзиратель — он смотрит их своими правами.

    ⚠️ Живой случай 24.11: демоны подняты с повышенными правами, окно — нет.
    WMI не отдаёт их командные строки ⇒ окно показывало «демоны 0/3» при живых
    демонах, а «запустить» грозило второй копией (урок 22.11).
    """

    def setUp(self) -> None:
        self._view = daemons.supervisor_view
        self._ask = daemons._ask_supervisor
        self._pids = daemons.daemon_pids_all
        daemons.daemon_pids_all = lambda: {}         # окно демонов не видит
        _reset_status_cache()

    def tearDown(self) -> None:
        daemons.supervisor_view = self._view
        daemons._ask_supervisor = self._ask
        daemons.daemon_pids_all = self._pids
        _reset_status_cache()

    def test_status_takes_the_supervisor_view(self) -> None:
        daemons.supervisor_view = lambda: {
            "daemons": [{"name": "лечащий", "alive": True, "pids": [111]}],
            "alive_count": 3, "total": 3,
            "supervisor": {"pid": 999, "alive": True, "is_self": True},
        }
        result = daemons.status()
        self.assertEqual(result["alive_count"], 3)
        self.assertEqual(result["daemons"][0]["pids"], [111])

    def test_supervisor_is_not_us_unless_it_is_us(self) -> None:
        """Ответ надзирателя говорит «это я» — но «я» здесь — окно."""
        daemons.supervisor_view = lambda: {
            "daemons": [], "alive_count": 0, "total": 3,
            "supervisor": {"pid": 4242, "alive": True, "is_self": True},
        }
        result = daemons.status()
        self.assertFalse(result["supervisor"]["is_self"],
                         "надзиратель — не этот процесс ⇒ это не окно")

    def test_start_goes_through_the_supervisor(self) -> None:
        """Демона, которого окно не видит, поднимает надзиратель."""
        asked = []

        def ask(path, timeout=90):
            asked.append(path)
            return {"ok": True, "already": True, "pids": [222]}

        daemons._ask_supervisor = ask
        result = daemons.start(daemons.DAEMONS[0])
        self.assertTrue(result["ok"])
        self.assertEqual(result["pids"], [222])
        self.assertTrue(asked, "надзирателя не спросили")

    def test_stop_and_restart_go_through_the_supervisor(self) -> None:
        asked = []

        def ask(path, timeout=90):
            asked.append(path)
            return {"ok": True}

        daemons._ask_supervisor = ask
        self.assertTrue(daemons.stop(daemons.DAEMONS[0])["ok"])
        self.assertTrue(daemons.restart(daemons.DAEMONS[0])["ok"])
        self.assertTrue(daemons.restart_all()["ok"])
        self.assertEqual(len(asked), 3)


class ApiTest(unittest.TestCase):
    """Локальный API программы (его зовёт сетевой сторож)."""

    def test_contour_excludes_netwatch(self) -> None:
        import minigen_api
        names = [spec["script"] for spec in minigen_api.contour_daemons()]
        self.assertNotIn("minimax-netwatch.py", names,
                         "сетевой сторож не должен перезапускать сам себя")
        self.assertIn("minimax-autheal.py", names)
        self.assertIn("minimax-sessionwatch.py", names)

    def test_api_requires_token(self) -> None:
        import urllib.error
        import urllib.request

        import minigen_api
        import minigen_daemons as daemons
        old_token_file = minigen_api.TOKEN_FILE
        old_local = minigen_api.LOCAL
        # ⚠️ Статус демонов — **живой** (WMI по всем процессам машины): он
        # занимает 5–6 с, а клиентский таймаут в тесте — 5 с ⇒ тест был
        # монеткой: на тихой машине проходил, под нагрузкой (живой случай
        # 26.11: красный набор Python-тестов) падал «по времени», а не по
        # существу. Проверяем **контракт API** (токен обязателен, с токоном
        # 200), а не скорость WMI.
        old_status = daemons.status
        daemons.status = lambda: {"daemons": [], "alive_count": 0, "total": 3,
                                  "supervisor": {"pid": 0, "alive": False,
                                                 "is_self": False}}
        with tempfile.TemporaryDirectory() as tmp:
            minigen_api.LOCAL = Path(tmp)
            minigen_api.TOKEN_FILE = Path(tmp) / "bridge-token.txt"
            try:
                server = minigen_api.HTTPServer(("127.0.0.1", 0),
                                               minigen_api.Handler)
                import threading
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                port = server.server_address[1]
                try:
                    with urllib.request.urlopen(
                            "http://127.0.0.1:%d/status" % port, timeout=5) as resp:
                        self.fail("без токена доступ не должен открываться: %s"
                                  % resp.status)
                except urllib.error.HTTPError as exc:
                    self.assertEqual(exc.code, 401)

                # с токеном — открывается
                token = minigen_api.token()
                with urllib.request.urlopen(
                        "http://127.0.0.1:%d/status?token=%s" % (port, token),
                        timeout=5) as resp:
                    self.assertEqual(resp.status, 200)

                # живой API = другой фоновый экземпляр уже работает
                self.assertTrue(minigen_api.another_instance_running(port=port))

                server.shutdown()
                server.server_close()
            finally:
                minigen_api.TOKEN_FILE = old_token_file
                minigen_api.LOCAL = old_local
                daemons.status = old_status

    def test_no_instance_when_api_is_silent(self) -> None:
        import minigen_api
        # свободный порт, на котором никто не слушает
        self.assertFalse(minigen_api.another_instance_running(port=8099,
                                                              timeout=2))

    def test_daemon_routes_exist(self) -> None:
        """Окно ходит в API за демонами — значит, маршруты должны быть.

        ⚠️ Проверяем только «не такого демона» (404): настоящий запуск
        демона в тесте поднял бы второй экземпляр.
        """
        import urllib.error
        import urllib.request

        import minigen_api
        old_token_file = minigen_api.TOKEN_FILE
        old_local = minigen_api.LOCAL
        with tempfile.TemporaryDirectory() as tmp:
            minigen_api.LOCAL = Path(tmp)
            minigen_api.TOKEN_FILE = Path(tmp) / "bridge-token.txt"
            try:
                server = minigen_api.HTTPServer(("127.0.0.1", 0),
                                               minigen_api.Handler)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                port = server.server_address[1]
                token = minigen_api.token()
                try:
                    for path in ("/start?name=nope", "/stop?name=nope",
                                 "/restart?name=nope"):
                        with self.assertRaises(urllib.error.HTTPError) as ctx:
                            urllib.request.urlopen(
                                "http://127.0.0.1:%d%s&token=%s"
                                % (port, path, token), timeout=5)
                        self.assertEqual(ctx.exception.code, 404)
                finally:
                    server.shutdown()
                    server.server_close()
            finally:
                minigen_api.TOKEN_FILE = old_token_file
                minigen_api.LOCAL = old_local


class CrashReportTest(unittest.TestCase):
    """Отчёт о падении демона — **правдивый** (промт КАРМАНА #1409).

    Живой случай 05–06.12: демоны «сетевой сторож» и «сторож сессий» упали,
    надзиратель поднял их снова через минуту — а программа писала «программа
    осталась без этой функции» и отправляла в корзину КАРМАНА задачу «починить
    программу» (промты #1391, #1409). Проверяем:

    - отчёт уходит **после** подъёма и говорит, чем кончилось;
    - остановка **по плану** (программа остановила демона сама) — не сбой;
    - причина падения едет **отдельным** отчётом (текст задачи стабилен ⇒
      окно повторов из промта #185 не ломается);
    - демон, которого программа не поднимала (первый проход надзирателя), —
      не сбой.
    """

    def setUp(self) -> None:
        self._saved = {
            "pids": daemons.daemon_pids,
            "start": daemons.start,
            "report": daemons._report_crash,
            "detail": daemons._report_detail,
            "log": daemons._log_daemon,
            "planned": daemons.was_planned,
            "clear": daemons.clear_planned,
            "replaced": daemons._just_replaced,
            "tail": daemons.daemon_log_tail,
        }
        self.reports: list[str] = []
        self.details: list[str] = []
        self.logs: list[str] = []
        self.cleared: list[str] = []
        daemons.daemon_pids = lambda spec: []
        daemons.start = lambda spec, grace=0.0: {"ok": True, "pids": [777]}
        daemons._report_crash = self.reports.append
        daemons._report_detail = self.details.append
        daemons._log_daemon = self.logs.append
        daemons.was_planned = lambda spec, window=daemons.PLANNED_WINDOW: False
        daemons.clear_planned = lambda spec: self.cleared.append(
            str(spec.get("script") or ""))
        daemons._just_replaced = lambda spec: False
        daemons.daemon_log_tail = lambda spec, lines=daemons.DAEMON_LOG_TAIL: []

    def tearDown(self) -> None:
        daemons.daemon_pids = self._saved["pids"]
        daemons.start = self._saved["start"]
        daemons._report_crash = self._saved["report"]
        daemons._report_detail = self._saved["detail"]
        daemons._log_daemon = self._saved["log"]
        daemons.was_planned = self._saved["planned"]
        daemons.clear_planned = self._saved["clear"]
        daemons._just_replaced = self._saved["replaced"]
        daemons.daemon_log_tail = self._saved["tail"]

    def _pass(self, previously_alive: bool) -> None:
        """Один проход надзора; `previously_alive` — демон был жив до этого."""
        spec = daemons.DAEMONS[0]
        seen = {str(spec["script"]): previously_alive}
        daemons._supervise_pass(seen)

    def test_report_says_the_daemon_is_alive_again(self) -> None:
        """Демон упал, но он снова жив — это не «осталась без функции»."""
        self._pass(previously_alive=True)
        self.assertEqual(len(self.reports), 1, "падение демона — отчёт нужен")
        text = self.reports[0]
        self.assertIn("лечащий", text)
        self.assertIn("упал", text)
        self.assertIn("снова жив", text)
        self.assertNotIn("осталась без", text,
                         "текст врёт: демон снова жив — программа не осталась "
                         "без этой функции")

    def test_report_says_the_program_lost_the_function(self) -> None:
        """Не поднялся — вот тогда правда: программа осталась без функции."""
        daemons.start = lambda spec, grace=0.0: {"ok": False,
                                                 "error": "не поднялся"}
        self._pass(previously_alive=True)
        self.assertEqual(len(self.reports), 1)
        text = self.reports[0]
        self.assertIn("осталась без этой функции", text)
        self.assertIn("не поднялся", text)

    def test_planned_stop_is_not_a_crash(self) -> None:
        """Программа остановила демона сама — сбоя не было."""
        daemons.was_planned = lambda spec, window=daemons.PLANNED_WINDOW: True
        self._pass(previously_alive=True)
        self.assertEqual(self.reports, [],
                         "остановка по плану — не сбой, отчёт не нужен")
        self.assertTrue(self.cleared,
                        "отметка должна быть использована: она живёт одну смерть")

    def test_no_report_when_the_daemon_was_never_alive(self) -> None:
        """При старте программы демоны ещё не подняты — это не сбой."""
        self._pass(previously_alive=False)
        self.assertEqual(self.reports, [])

    def test_the_trace_of_the_daemon_goes_with_the_report(self) -> None:
        """След падения едет **отдельным** отчётом — иначе задача без причины."""
        daemons.daemon_log_tail = (
            lambda spec, lines=daemons.DAEMON_LOG_TAIL:
            ["Traceback (most recent call last):", "ValueError: прокси мёртв"])
        self._pass(previously_alive=True)
        self.assertEqual(len(self.reports), 1)
        self.assertTrue(self.details, "причина должна ехать отдельным отчётом")
        self.assertIn("ValueError: прокси мёртв", self.details[0])
        self.assertNotIn("ValueError", self.reports[0],
                         "причина в текст задачи не входит — текст должен быть "
                         "стабилен (окно повторов, промт #185)")

    def test_the_reason_is_read_before_the_daemon_is_raised(self) -> None:
        """⚠️ След читается **до** подъёма: подъём пишет «=== запуск ===».

        Иначе в причину попала бы строка «=== запуск ===» вместо traceback'а —
        задача пришла бы с «причиной», которой нет.
        """
        calls = {"n": 0}

        def fake_tail(spec, lines=daemons.DAEMON_LOG_TAIL):
            calls["n"] += 1
            if calls["n"] == 1:
                return ["Traceback (most recent call last):",
                        "ValueError: прокси мёртв"]
            return ["=== лечащий: запуск ==="]

        daemons.daemon_log_tail = fake_tail
        self._pass(previously_alive=True)
        self.assertTrue(self.details, "причина должна ехать отдельным отчётом")
        self.assertIn("ValueError: прокси мёртв", self.details[0])
        self.assertNotIn("=== запуск ===", self.details[0],
                         "в причину попала строка запуска — след прочитан позже")

    def test_the_crash_text_does_not_depend_on_the_reason(self) -> None:
        """⚠️ Окно повторов не должно ломаться (петля из промта #185).

        Текст задачи зависит только от исхода (демон жив / не поднялся), а не
        от причины ⇒ два падения с разными причинами дают один отпечаток.
        """
        import minigen_errors as errors
        daemons.daemon_log_tail = (
            lambda spec, lines=daemons.DAEMON_LOG_TAIL: ["первая причина"])
        self._pass(previously_alive=True)
        daemons.daemon_log_tail = (
            lambda spec, lines=daemons.DAEMON_LOG_TAIL: ["вторая причина"])
        self._pass(previously_alive=True)
        self.assertEqual(len(self.reports), 2)
        first = errors.fingerprint({"kind": "crash", "text": self.reports[0]})
        second = errors.fingerprint({"kind": "crash", "text": self.reports[1]})
        self.assertEqual(first, second,
                         "текст задачи изменился ⇒ окно повторов сломано")
        self.assertFalse(errors.is_crash({"kind": "daemon", "level": "warn",
                                          "text": self.details[0]}),
                         "причина не должна становиться задачей «починить код»")

    def test_the_journal_says_who_raised_the_daemon(self) -> None:
        """⚠️ Честно в журнале: подняли мы демона или нашли живым.

        Живой случай 06.12: журнал машины — «ДЕМОНЫ: сетевой сторож не жил —
        поднял (pid 25856)» ⇒ демон упал и программа его подняла, а задача
        говорила «программа осталась без этой функции».
        """
        self._pass(previously_alive=True)
        self.assertTrue(any("поднял" in line for line in self.logs),
                        "журнал должен сказать, что демон подняли")
        daemons.start = lambda spec, grace=0.0: {"ok": True, "already": True,
                                                 "pids": [778]}
        self.logs.clear()
        self._pass(previously_alive=True)
        self.assertTrue(any("нашёл живым" in line for line in self.logs),
                        "демон поднялся сам — журнал должен это сказать")


class PlannedStopMarkerTest(unittest.TestCase):
    """Отметка «остановили по плану» — общая для всех экземпляров программы."""

    def setUp(self) -> None:
        import minigen_state
        self._saved_load = minigen_state.load_daemons
        minigen_state.load_daemons = lambda: {"core": _FakeCore()}

    def tearDown(self) -> None:
        import minigen_state
        minigen_state.load_daemons = self._saved_load

    def test_mark_and_check(self) -> None:
        spec = daemons.DAEMONS[0]
        key = str(spec["script"])
        daemons._PLANNED_STOPS.pop(key, None)
        self.assertFalse(daemons.was_planned(spec))
        daemons.mark_planned(spec)
        self.assertTrue(daemons.was_planned(spec))
        daemons._PLANNED_STOPS.pop(key, None)

    def test_stop_marks_the_daemon_as_planned(self) -> None:
        """Остановка **по плану** помечается — иначе это ложный «сбой»."""
        spec = daemons.DAEMONS[0]
        key = str(spec["script"])
        daemons._PLANNED_STOPS.pop(key, None)
        saved_pids = daemons.daemon_pids
        saved_ask = daemons._ask_supervisor
        daemons.daemon_pids = lambda s: []
        daemons._ask_supervisor = lambda path, timeout=90: {"ok": True}
        try:
            daemons.stop(spec)
        finally:
            daemons.daemon_pids = saved_pids
            daemons._ask_supervisor = saved_ask
        self.assertTrue(daemons.was_planned(spec))
        daemons._PLANNED_STOPS.pop(key, None)

    def test_stop_of_a_dead_daemon_leaves_no_mark(self) -> None:
        """Останавливать было нечего — висящая отметка проглотила бы падение.

        ⚠️ Отметку съедает **смерть**. Если демон не работал, смерти не будет
        ⇒ отметка останется висеть и спрячет настоящее падение в окне
        `PLANNED_WINDOW`.
        """
        spec = daemons.DAEMONS[0]
        key = str(spec["script"])
        daemons._PLANNED_STOPS.pop(key, None)
        saved_pids = daemons.daemon_pids
        saved_ask = daemons._ask_supervisor
        daemons.daemon_pids = lambda s: []
        daemons._ask_supervisor = lambda path, timeout=90: None
        try:
            daemons.stop(spec)
        finally:
            daemons.daemon_pids = saved_pids
            daemons._ask_supervisor = saved_ask
        self.assertFalse(daemons.was_planned(spec),
                         "отметка без остановки осталась бы висеть")
        daemons._PLANNED_STOPS.pop(key, None)

    def test_restart_clears_the_mark(self) -> None:
        """Перезапуск: демон умер и снова жив — отметка больше не нужна.

        ⚠️ Надзиратель опрашивает демонов раз в минуту ⇒ смерть при
        перезапуске он может **не увидеть** вовсе ⇒ отметка осталась бы
        висеть и спрятала бы настоящее падение.
        """
        spec = daemons.DAEMONS[0]
        key = str(spec["script"])
        daemons._PLANNED_STOPS.pop(key, None)
        saved_pids = daemons.daemon_pids
        saved_ask = daemons._ask_supervisor
        saved_start = daemons.start
        daemons.daemon_pids = lambda s: []
        daemons._ask_supervisor = lambda path, timeout=90: None
        daemons.start = lambda spec, grace=0.0: {"ok": True, "pids": [999]}
        try:
            daemons.restart(spec)
        finally:
            daemons.daemon_pids = saved_pids
            daemons._ask_supervisor = saved_ask
            daemons.start = saved_start
        self.assertFalse(daemons.was_planned(spec),
                         "отметка после перезапуска осталась висеть")
        daemons._PLANNED_STOPS.pop(key, None)

    def test_the_mark_is_used_up_after_the_death(self) -> None:
        """Отметка живёт **одну** смерть: настоящее падение отчёт получит."""
        spec = daemons.DAEMONS[0]
        key = str(spec["script"])
        daemons._PLANNED_STOPS.pop(key, None)
        daemons.mark_planned(spec)
        self.assertTrue(daemons.was_planned(spec))
        daemons.clear_planned(spec)
        self.assertFalse(daemons.was_planned(spec),
                         "отметка не снята — настоящее падение ушло бы без отчёта")
        daemons._PLANNED_STOPS.pop(key, None)

    def test_the_marker_lives_in_a_file(self) -> None:
        """Отметка — на диске: останавливает один процесс, замечает другой.

        ⚠️ Ядро на машине может быть старше программы (раскатка не прошла) ⇒
        программа пишет отметку **сама**, в тот же файл, что и ядро.
        """
        spec = daemons.DAEMONS[0]
        key = str(spec["script"])
        daemons._PLANNED_STOPS.pop(key, None)
        daemons.mark_planned(spec)
        marker = daemons._planned_file()
        self.assertTrue(marker.is_file(),
                        "отметка не записана на диск — другой процесс её не увидит")
        self.assertIn(key, marker.read_text(encoding="utf-8"))
        # другой процесс: память пуста, отметка — только в файле
        daemons._PLANNED_STOPS.pop(key, None)
        self.assertTrue(daemons.was_planned(spec),
                        "отметка из файла не видна (ядро ещё старое)")
        daemons._PLANNED_STOPS.pop(key, None)


class ConfigWriteRaceTest(unittest.TestCase):

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.core = state.load_daemons()["core"]
        self._old_config = self.core.CONFIG
        self.core.CONFIG = Path(self.tmp.name) / "mcode-project-areas.json"

    def tearDown(self) -> None:
        self.core.CONFIG = self._old_config
        self.tmp.cleanup()

    def test_reader_never_sees_broken_json(self) -> None:
        errors: list[str] = []
        stop = threading.Event()

        def reader() -> None:
            while not stop.is_set():
                try:
                    json.loads(self.core.CONFIG.read_text(encoding="utf-8"))
                except ValueError as exc:
                    errors.append(str(exc))
                except OSError:
                    pass

        thread = threading.Thread(target=reader, daemon=True)
        thread.start()
        try:
            for i in range(25):
                cfg = {"projects": [{"slug": "a%d" % n, "autoheal": n % 2 == 0}
                                    for n in range(5 + i)]}
                ok, err = state.write_projects(cfg)
                self.assertTrue(ok, err)
        finally:
            stop.set()
            thread.join(timeout=5)
        self.assertEqual(errors, [], "читатель увидел битый JSON: %s" % errors[:3])
        final = json.loads(self.core.CONFIG.read_text(encoding="utf-8"))
        self.assertEqual(len(final["projects"]), 29)

    def test_write_keeps_a_local_backup(self) -> None:
        """Перед записью — копия рядом (в git его нет, копия — единственная).

        ⚠️ Конфиг областей — локальная вещь компьютера (канон владельца
        27.11): в репозитории его нет ⇒ страховка живёт только тут.
        """
        state.write_projects({"projects": [{"slug": "первая", "autoheal": True}]})
        backup = Path(str(self.core.CONFIG) + ".bak")
        self.assertTrue(backup.is_file(), "локальной копии нет: %s" % backup)
        first = json.loads(backup.read_text(encoding="utf-8"))
        self.assertEqual(first["projects"][0]["slug"], "первая")

        state.write_projects({"projects": [{"slug": "вторая", "autoheal": False}]})
        again = json.loads(backup.read_text(encoding="utf-8"))
        self.assertEqual(again["projects"][0]["slug"], "первая",
                         "копия должна хранить ПРЕДЫДУЩЕЮ версию")

    def test_broken_file_does_not_overwrite_the_backup(self) -> None:
        """Битый файл не должен затереть хорошую копию."""
        state.write_projects({"projects": [{"slug": "хорошая", "autoheal": True}]})
        backup = Path(str(self.core.CONFIG) + ".bak")
        self.core.CONFIG.write_text("{не json", encoding="utf-8")
        state.write_projects({"projects": [{"slug": "новая", "autoheal": True}]})
        saved = json.loads(backup.read_text(encoding="utf-8"))
        self.assertEqual(saved["projects"][0]["slug"], "хорошая",
                         "битый файл затерел хорошую копию")

    def test_write_reports_result(self) -> None:
        ok, err = state.write_projects({"projects": [{"slug": "x", "autoheal": True}]})
        self.assertTrue(ok, err)
        data = json.loads(self.core.CONFIG.read_text(encoding="utf-8"))
        self.assertEqual(data["projects"][0]["slug"], "x")


class OneScanTest(unittest.TestCase):
    """Демонов видно ОДНИМ вызовом PowerShell (26.11).

    ⚠️ Живой замер на установленной программе: `state.snapshot` стоил
    **12,6–28,2 с**, и виноват был не код окна, а три вызова WMI по одному на
    демона (2,8 с на тихой машине). Теперь список процессов читается один раз,
    а разбор делает Python.
    """

    FAKE = (
        "100|python C:\\Users\\valstan\\bin\\minimax-autheal.py\n"
        "200|python C:\\Users\\valstan\\bin\\minimax-netwatch.py\n"
        "300|python C:\\Users\\valstan\\bin\\minimax-sessionwatch.py\n"
        "400|python C:\\Users\\valstan\\bin\\minimax-sessionwatch.py "
        "--send brain mvs_1 \"текст\"\n"
        "500|python C:\\Users\\valstan\\bin\\minimax-orphans.py\n"
    )

    def setUp(self) -> None:
        self._ps = daemons._ps
        self._all = daemons.daemon_pids_all
        self._view = daemons.supervisor_view
        self.calls: list[str] = []
        daemons.supervisor_view = lambda: None      # надзирателя нет — смотрим сами
        _reset_status_cache()

    def tearDown(self) -> None:
        daemons._ps = self._ps
        daemons.daemon_pids_all = self._all
        daemons.supervisor_view = self._view
        _reset_status_cache()

    def fake_ps(self, cmd: str, timeout: int = 30) -> str:
        self.calls.append(cmd)
        return self.FAKE

    def test_status_scans_once_for_all_daemons(self) -> None:
        """Один вызов WMI на всех демонов, а не по одному на каждого."""
        daemons._ps = self.fake_ps
        result = daemons.status()
        self.assertEqual(len(self.calls), 1,
                         "статус демонов читается одним вызовом, а не тремя")
        self.assertEqual(result["alive_count"], 3)
        by_name = {item["name"]: item for item in result["daemons"]}
        self.assertEqual(by_name["лечащий"]["pids"], [100])
        self.assertEqual(by_name["сетевой сторож"]["pids"], [200])
        self.assertEqual(by_name["сторож сессий"]["pids"], [300])

    def test_one_shot_call_is_not_a_daemon(self) -> None:
        """Разовый вызов с аргументом — не демон (правило из докстринга)."""
        daemons._ps = self.fake_ps
        found = daemons.daemon_pids_all()
        self.assertEqual(found.get("minimax-sessionwatch.py"), [300],
                         "разовый вызов --send не должен считаться демоном")
        self.assertNotIn("minimax-orphans.py", found,
                         "чужой скрипт не должен попадать в список демонов")

    def test_quoted_path_is_still_a_daemon(self) -> None:
        """Путь в кавычках (пробел в пути) — демон, а не «мёртвый»."""
        lines = (
            "700|python \"C:\\Program Files\\МиниГен\\bin\\minimax-autheal.py\"\n")
        daemons._ps = lambda cmd, timeout=30: lines
        found = daemons.daemon_pids_all()
        self.assertEqual(found.get("minimax-autheal.py"), [700],
                         "путь в кавычках — это демон")

    def test_quoted_one_shot_is_not_a_daemon(self) -> None:
        """Разовый вызов с кавычками в конце — всё равно не демон."""
        lines = (
            "700|python \"C:\\Program Files\\МиниГен\\bin\\minimax-autheal.py\" "
            "--send brain mvs_1 \"текст\"\n")
        daemons._ps = lambda cmd, timeout=30: lines
        found = daemons.daemon_pids_all()
        self.assertFalse(found.get("minimax-autheal.py"),
                         "разовый вызов с аргументами демоном не считается")

    def test_status_is_cached(self) -> None:
        """Повторный вопрос про демонов не идёт в WMI (кэш `STATUS_TTL`)."""
        daemons._ps = self.fake_ps
        daemons.status()
        daemons.status()
        self.assertEqual(len(self.calls), 1,
                         "второй вопрос должен взять кэш, а не WMI")
        # кэш протух — идём в WMI снова
        daemons._STATUS_CACHE["at"] = 0.0
        daemons.status()
        self.assertEqual(len(self.calls), 2)

    def test_daemon_pids_is_never_cached(self) -> None:
        """Проверка «жив ли демон» — всегда свежая (второй демон не поднимется)."""
        daemons._ps = self.fake_ps
        daemons.daemon_pids(daemons.DAEMONS[0])
        daemons.daemon_pids(daemons.DAEMONS[0])
        self.assertEqual(len(self.calls), 2,
                         "проверка процессов обязана быть свежей: иначе "
                         "может подняться второй демон (урок 22.11)")


if __name__ == "__main__":
    unittest.main()
