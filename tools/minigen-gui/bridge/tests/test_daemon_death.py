"""Падение демона — программа должна сказать **почему** он упал.

Запуск:  python -m unittest discover -s bridge/tests -t . -v

⚠️ Живой случай 06.12 (промт КАРМАНА #1403, раздел `biblio`): демон «лечащий»
(аккаунты) упал — программа осталась без этой функции. Задача ушла в КАРМАН
с текстом без причины: править нечего, задача мертва. А вывод демона уходил
в `DEVNULL` — след падения исчезал целиком.

Проверяем:

- **причина падения — в отчёте**: рядом с отчётом о сбое лежит отдельный
  отчёт с последними строками журнала демона (traceback'ом);
- **текст задачи стабилен**: он зависит только от исхода (демон снова жив
  либо остался лежать), а не от причины ⇒ окно повторов работает, одно и
  то же падение не плодит задачи (промт #185);
- **текст задачи правдив** (промт КАРМАНА #1409): прежний текст «программа
  осталась без этой функции» был неправдой — надзиратель поднимает демона
  через минуту ⇒ демон снова жив, а программа не осталась без функции;
- **причина — не задача**: отдельный отчёт не превращается в задачу
  «починить код»;
- **плановую замену кода не зовут сбоем**: раскатка меняет файлы демонов —
  это не «программа осталась без этой функции»;
- **вывод демона не теряется**: `start()` пишет stdout/stderr демона в файл.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path

# Демон-подделка живёт недолго, а `Popen` программа не держит (процесс
# отсоединённый) ⇒ Python предупредит «процесс ещё работает». Это шум теста,
# а не дефект программы.
warnings.filterwarnings("ignore", category=ResourceWarning)

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_daemons as daemons   # noqa: E402
import minigen_errors as errors     # noqa: E402

SPEC = {"name": "лечащий", "script": "minimax-autheal.py", "role": "аккаунты"}


class _Capture:
    """Собрать отчёты и строки журнала, которые вызывает надзиратель."""

    def __init__(self) -> None:
        self.crashes: list[str] = []
        self.details: list[str] = []
        self.logs: list[str] = []

    def crash(self, text: str) -> None:
        self.crashes.append(text)

    def detail(self, text: str) -> None:
        self.details.append(text)

    def log(self, text: str) -> None:
        self.logs.append(text)


class _Patch:
    """Подменить отчёты надзирателя на время теста."""

    def __init__(self, capture: _Capture) -> None:
        self.capture = capture
        self._old: dict[str, object] = {}

    def __enter__(self) -> _Capture:
        self._old = {
            "crash": daemons._report_crash,
            "detail": daemons._report_detail,
            "log": daemons._log_daemon,
        }
        daemons._report_crash = self.capture.crash
        daemons._report_detail = self.capture.detail
        daemons._log_daemon = self.capture.log
        return self.capture

    def __exit__(self, *args: object) -> None:
        daemons._report_crash = self._old["crash"]
        daemons._report_detail = self._old["detail"]
        daemons._log_daemon = self._old["log"]


class DeathVerdictTest(unittest.TestCase):
    """Плановое обновление кода — не сбой; сбой — сбой."""

    def test_first_pass_is_not_a_death(self) -> None:
        """Демон ещё не поднят — это не падение."""
        self.assertEqual(
            daemons.classify_death(SPEC, False, False, (10, 10), None), "none")

    def test_alive_daemon_is_alive(self) -> None:
        self.assertEqual(
            daemons.classify_death(SPEC, True, True, (10,  10), (10, 10)), "alive")

    def test_real_death_is_a_crash(self) -> None:
        """Файл не трогали, демон умер — это сбой программы."""
        self.assertEqual(
            daemons.classify_death(SPEC, True, False, (10, 10), (10, 10)), "crash")

    def test_replaced_script_is_a_planned_death(self) -> None:
        """⚠️ Файл скрипта заменили, пока демон был жив ⇒ это раскатка.

        Живой случай 06.12: файл заменили в 21:42, а надзиратель заметил
        смерть демона в 21:48 — «файл моложе пяти минут» уже не сработало, и
        плановую замену рапортовали как «программа осталась без этой функции».
        """
        self.assertEqual(
            daemons.classify_death(SPEC, True, False, (20, 20), (10, 10)),
            "planned")

    def test_night_watchdog_is_not_a_crash(self) -> None:
        """Смотритель ночных полос — служба машины, а не часть программы."""
        spec = {"name": "смотритель ночных полос",
                "script": "carousel/night_watchdog.py", "role": "полосы"}
        self.assertEqual(
            daemons.classify_death(spec, True, False, (10, 10), (10, 10)), "none")


class DeathReasonTest(unittest.TestCase):
    """Падение демона — с причиной."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self._logs = daemons.DAEMON_LOGS
        daemons.DAEMON_LOGS = Path(self.tmp.name)
        self.capture = _Capture()

    def tearDown(self) -> None:
        daemons.DAEMON_LOGS = self._logs
        self.tmp.cleanup()

    def _write_log(self, text: str) -> None:
        path = daemons.daemon_log_path(SPEC)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_the_crash_report_says_what_happened(self) -> None:
        """⚠️ Промт КАРМАНА #1409: текст задачи **правдивый**.

        Прежний текст («программа осталась без этой функции») был неправдой:
        надзиратель поднимает демона через минуту (живой случай 05–06.12:
        журнал машины — «ДЕМОНЫ: сетевой сторож не жил — поднял (pid 25856)»).
        Теперь текст говорит, чем кончилось: демон снова жив (чинить надо его
        код) либо остался лежать (вот тогда программа осталась без функции).
        """
        self._write_log("Traceback (most recent call last):\n  RuntimeError: нет аккаунта\n")
        with _Patch(self.capture):
            daemons._report_daemon_death(SPEC, raised=True)
        self.assertEqual(len(self.capture.crashes), 1)
        text = self.capture.crashes[0]
        self.assertIn("лечащий", text)
        self.assertIn("упал", text)
        self.assertIn("снова жив", text)
        self.assertNotIn("осталась без", text,
                         "текст врёт: демон снова жив — программа не осталась "
                         "без этой функции")

    def test_the_crash_report_says_the_function_is_lost(self) -> None:
        """Демон не поднялся — вот тогда правда: программа без этой функции."""
        with _Patch(self.capture):
            daemons._report_daemon_death(SPEC, raised=False)
        self.assertEqual(len(self.capture.crashes), 1)
        text = self.capture.crashes[0]
        self.assertIn("упал и не поднялся", text)
        self.assertIn("осталась без этой функции", text)

    def test_the_reason_is_reported_next_to_the_crash(self) -> None:
        """Причина — отдельным отчётом: её видно сразу после отчёта о сбое."""
        self._write_log("Traceback (most recent call last):\n"
                        "  File \"minimax-autheal.py\", line 42, in main\n"
                        "RuntimeError: счётчик аккаунтов не найден\n")
        with _Patch(self.capture):
            daemons._report_daemon_death(SPEC)
        self.assertEqual(len(self.capture.details), 1)
        detail = self.capture.details[0]
        self.assertIn("RuntimeError: счётчик аккаунтов не найден", detail)
        self.assertIn("лечащий", detail)
        self.assertTrue(self.capture.logs, "причина должна быть и в журнале")
        self.assertIn("RuntimeError", self.capture.logs[0])

    def test_a_death_without_a_trace_says_so(self) -> None:
        """Следа нет — значит убили извне. Молчание не выдаём за причину."""
        with _Patch(self.capture):
            daemons._report_daemon_death(SPEC)
        self.assertEqual(len(self.capture.crashes), 1)
        self.assertEqual(len(self.capture.details), 1)
        self.assertIn("нет ни строки", self.capture.details[0])
        self.assertIn("убит извне", self.capture.details[0])

    def test_the_reason_does_not_break_the_dedup_window(self) -> None:
        """⚠️ Причина не должна ломать окно повторов (петля из промта #185).

        Текст задачи прежний ⇒ отпечаток прежний. Причина — отдельным
        отчётом (вид `daemon`, уровень `warn`) ⇒ задачей не становится.
        """
        self._write_log("RuntimeError: первая причина\n")
        with _Patch(self.capture):
            daemons._report_daemon_death(SPEC)
        self._write_log("RuntimeError: вторая причина\n")
        with _Patch(self.capture):
            daemons._report_daemon_death(SPEC)
        first = errors.fingerprint({"kind": "crash", "text": self.capture.crashes[0]})
        second = errors.fingerprint({"kind": "crash", "text": self.capture.crashes[1]})
        self.assertEqual(first, second, "текст задачи изменился ⇒ окно повторов сломано")
        self.assertFalse(errors.is_crash({"kind": "daemon", "level": "warn",
                                          "text": self.capture.details[0]}),
                         "причина не должна становиться задачей «починить код»")


class DaemonOutputTest(unittest.TestCase):
    """Вывод демона не должен исчезать: он и есть причина падения."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.bin = Path(self.tmp.name) / "bin"
        self.bin.mkdir(parents=True, exist_ok=True)
        self._logs = daemons.DAEMON_LOGS
        daemons.DAEMON_LOGS = Path(self.tmp.name) / "logs"
        self._bin = daemons._bin
        daemons._bin = lambda: self.bin
        self._env = daemons._child_env
        daemons._child_env = lambda: dict(os.environ)
        self._ask = daemons._ask_supervisor
        daemons._ask_supervisor = lambda path, timeout=90: None
        self._pids = daemons.daemon_pids
        # Первый опрос — «демона нет» (иначе `start()` не станет его поднимать),
        # дальше — «процесс появился» (тогда `start()` вернётся сразу).
        self._calls = {"n": 0}

        def fake_pids(spec: dict) -> list:
            self._calls["n"] += 1
            return [] if self._calls["n"] == 1 else [4242]

        daemons.daemon_pids = fake_pids
        self.spec = {"name": "лечащий", "script": "fake-daemon.py", "role": "аккаунты"}

    def tearDown(self) -> None:
        daemons.DAEMON_LOGS = self._logs
        daemons._bin = self._bin
        daemons._child_env = self._env
        daemons._ask_supervisor = self._ask
        daemons.daemon_pids = self._pids
        self.tmp.cleanup()

    def test_stdout_and_stderr_of_the_daemon_are_kept(self) -> None:
        """`DEVNULL` больше не глушит демона: его вывод лежит в файле."""
        script = self.bin / "fake-daemon.py"
        script.write_text(
            "import sys\n"
            "sys.stdout.write('демон жив\\n'); sys.stdout.flush()\n"
            "sys.stderr.write('Traceback: сбой демона\\n'); sys.stderr.flush()\n",
            encoding="utf-8")
        result = daemons.start(self.spec)
        self.assertTrue(result["ok"], result)
        path = daemons.daemon_log_path(self.spec)
        deadline = time.time() + 10
        text = ""
        while time.time() < deadline:
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                if "Traceback" in text and "демон жив" in text:
                    break
            time.sleep(0.2)
        self.assertIn("демон жив", text, "вывод демона пропал")
        self.assertIn("Traceback: сбой демона", text, "stderr демона пропал")
        # и этот след — ровно то, что попадёт в отчёт о падении
        self.assertIn("Traceback: сбой демона",
                      " / ".join(daemons.daemon_log_tail(self.spec)))


if __name__ == "__main__":
    unittest.main()
