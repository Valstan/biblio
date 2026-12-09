# -*- coding: utf-8 -*-
"""Приёмка: смотритель ночных полос — полоса не умирает вместе с родителем.

Промт КАРМАНА #1190. Живой случай (04.12): полоса «МиниГена» молчала с 01.12 —
её задание не взяли, и по сигналу от владельца («их никто не запускает»)
пришлось поднимать её вручную. Причина: рабочий процесс карусели поднимали
**руками**, и когда он падал, никто его не поднимал снова.

Что проверяем (пункты «Что сделать» и «Приёмка» промта):

- **(а)** полоса, убитая вручную, поднимается **сама** (смотритель её поднимает);
- **(б)** живая полоса **не дублируется**: второй копии не поднимается;
- **(в)** два надзирателя не поднимают две полосы (замок полосы — общий);
- **(г)** состояние полосы (очередь, что в работе, что сделано) при перезапуске
  сохраняется: смотритель состояние **не трогает** — он поднимает тот же
  скрипт, а состояние лежит в общем файле полосы;
- **(д)** смотритель — **демон программы**: надзиратель демонов его поднимает и
  сторожит (программа поднимается при входе в Windows ⇒ смотритель переживает
  перезагрузку), а падение смотрителя не выглядит «сбоем программы»;
- **(е)** новые файлы едут на машину раскаткой (иначе правка осталась бы в
  репозитории — урок 26.11).

⚠️ Проверка идёт по **живому коду** (смотритель и замок берутся из этого
репозитория); машина подменена: каталог состояния, `bin` и список процессов —
временные. Живая машина не должна узнать про пробу.

Запуск: python tools/minimax-project-areas/test_night_watchdog.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import socket
import sys
import tempfile
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
CAROUSEL = HERE / "carousel"
BRIDGE = REPO / "tools" / "minigen-gui" / "bridge"


def load_module(name: str, path: pathlib.Path):
    """Модуль по пути (имя файла ≠ имя модуля)."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


#: Скрипт-заглушка рабочего процесса полосы: пишет маркер (значит «полоса
#: жива») и держится. Маркер — **свой у каждой полосы** (имя файла скрипта).
FAKE_LANE = """# -*- coding: utf-8 -*-
import sys, time
marker = (sys.argv[0] if sys.argv else "") + ".marker"
with open(marker, "a", encoding="utf-8") as f:
    f.write("started\\n")
time.sleep(30)
"""


class NightWatchdogTest(unittest.TestCase):
    """Смотритель: мёртвую полосу поднимает, живую — не дублирует."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        # ⚠️ Машина — временная: каталог состояния (замки, pid-файл) и `bin`.
        os.environ["LOCALAPPDATA"] = str(self.root / "local")
        self.mod = load_module("night_watchdog_under_test",
                               CAROUSEL / "night_watchdog.py")
        self.mod.BIN = self.root / "bin"
        self.mod.LOCAL = self.root / "local" / "mcode-web"
        self.mod.LOG = self.mod.LOCAL / "night-watchdog.log"
        self.mod.PID_FILE = self.mod.LOCAL / "night-watchdog.pid"
        self.marker = self.root / "lane-marker.txt"
        # раскатанная копия полосы на «машине»
        self.lane_dir = self.root / "bin" / "carousel"
        self.lane_dir.mkdir(parents=True, exist_ok=True)
        for lane in self.mod.LANES:
            (self.lane_dir / str(lane["script"])).write_text(FAKE_LANE, encoding="utf-8")
        # список процессов — подмена: полоса «жива», если её маркер есть
        self.procs: list[tuple[int, str]] = []
        self.mod.list_python_processes = self._fake_procs

    def marker_of(self, lane: dict) -> pathlib.Path:
        """Маркер полосы (её рабочий процесс написал его при старте)."""
        return self.lane_dir / ("%s.marker" % lane["script"])

    def _fake_procs(self) -> list[tuple[int, str]]:
        """Процессы «машины»: поднятая полоса видна по своему маркеру."""
        out = list(self.procs)
        for lane in self.mod.LANES:
            if self.marker_of(lane).exists():
                out.append((4242, "python C:\\Users\\valstan\\bin\\carousel\\%s"
                            % lane["script"]))
        return out

    def tearDown(self) -> None:
        os.environ.pop("FAKE_LANE_MARKER", None)
        os.environ.pop("LOCALAPPDATA", None)
        self.tmp.cleanup()

    def _lane_alive(self, match: str):
        """Командная строка «живого» рабочего процесса полосы."""
        return [(4242, "python C:\\Users\\valstan\\bin\\carousel\\%s" % match)]

    def _lane(self) -> dict:
        """Первая ночная полоса — или пропуск, если полосы отключены.

        Решение владельца 08.12.2026 (PR #399): все старые ночные полосы
        отключены (`LANES = ()`), круглосуточной работой сессий руководит
        Bunny. Проверки конкретной полосы тогда неприменимы — но «пустые
        полосы ⇒ ничего не поднимается» проверяются отдельно
        (`test_no_lanes_means_nothing_is_raised`).
        """
        if not self.mod.LANES:
            self.skipTest("ночные полосы отключены решением владельца 08.12.2026")
        return self.mod.LANES[0]

    def test_no_lanes_means_nothing_is_raised(self) -> None:
        """⚠️ Полосы отключены ⇒ смотритель ничего не поднимает (PR #399).

        Решение владельца 08.12.2026: старые ночные полосы выключены
        (`LANES = ()`), потому что они плодили посторонние рабочие области
        `p-<slug>`. Смотритель при этом остаётся демоном программы: лечащий
        демон он поднимает и дальше.
        """
        if self.mod.LANES:
            self.skipTest("полосы включены — проверка про отключение неприменима")
        self.procs = []
        res = self.mod.check_once()
        # В ответе не должно быть НИ ОДНОЙ полосы (демоны — другое дело).
        lanes = {k: v for k, v in res.items() if k not in ("minimax-autheal",)}
        self.assertEqual(lanes, {}, "при пустых полосах поднимать нечего: %s" % lanes)
        scripts = list(self.lane_dir.glob("*.marker"))
        self.assertEqual(scripts, [], "смотритель не должен поднимать полосы: %s" % scripts)

    # ─────────────────────────────────────────────── (а) полосу подняли сами

    def test_a_dead_lane_is_raised_by_the_watchdog(self) -> None:
        """⚠️ Убитая полоса поднимается сама (приёмка промта)."""
        lane = self._lane()
        self.procs = []                       # полосы нет
        res = self.mod.check_once()
        entry = res[str(lane["slug"])]
        self.assertTrue(entry.get("ok"), entry)
        self.assertFalse(entry.get("already"), entry)
        marker = self.marker_of(lane)
        self.assertTrue(marker.exists(),
                        "рабочий процесс полосы должен быть поднят")
        self.assertTrue(marker.read_text(encoding="utf-8").strip(),
                        "полоса должна была стартовать")

    def test_the_watchdog_raises_the_lane_of_every_project(self) -> None:
        """⚠️ Под присмотром все ночные полосы (живой случай: все три молчали)."""
        self.procs = []
        res = self.mod.check_once()
        for lane in self.mod.LANES:
            entry = res[str(lane["slug"])]
            self.assertTrue(entry.get("ok"), "%s: %s" % (lane["name"], entry))

    def test_the_watchdog_looks_often_enough(self) -> None:
        """⚠️ Приёмка: «полоса поднимается **в течение нескольких минут**»."""
        self.assertLessEqual(self.mod.CHECK_EVERY_S, 300.0,
                             "смотритель должен смотреть полосы не реже раза в 5 минут")

    def test_one_pass_mode_does_one_pass(self) -> None:
        """⚠️ `--once` — один проход и выход (а не вечный цикл)."""
        self.procs = []
        lane = self._lane()
        argv = sys.argv
        try:
            sys.argv = ["night_watchdog.py", "--once"]
            self.assertEqual(self.mod.main(), 0)
        finally:
            sys.argv = argv
        self.assertTrue(self.marker_of(lane).exists(),
                        "мёртвая полоса должна была подняться за один проход")

    def test_the_check_sees_a_watchdog_that_raises_nothing(self) -> None:
        """⚠️ Приёмка должна ловить сломанного смотрителя (а не «зелёна всегда»).

        Подменяем замок на «ничего не поднимающий» — и убеждаемся, что полоса
        тогда **не** поднята: значит проверка выше (про мёртвую полосу) зависит
        от настоящего подъёма, а не от «зелёного» ответа.
        """
        lane = self._lane()
        self.procs = []

        class _BrokenLock:
            @staticmethod
            def start_worker(key, script, alive_check=None, python="", wait_s=0):
                return {"ok": True, "already": False, "pid": 0}

        self.mod._lane_lock = lambda: _BrokenLock
        self.mod.check_once()
        self.assertFalse(self.marker_of(lane).exists(),
                         "сломанный смотритель ничего не поднимает — приёмка это видит")

    # ─────────────────────────────────────── (б) живую полосу не дублируем

    def test_a_live_lane_is_not_duplicated(self) -> None:
        """⚠️ Живая полоса — вторую копию не поднимаем (ADR-0011)."""
        lane = self._lane()
        self.procs = self._lane_alive(str(lane["match"]))
        res = self.mod.check_once()
        entry = res[str(lane["slug"])]
        self.assertTrue(entry.get("ok"), entry)
        self.assertTrue(entry.get("alive"), entry)
        self.assertFalse(self.marker_of(lane).exists(),
                         "живая полоса — поднимать нечего: %s" % lane["name"])

    def test_the_watchdog_process_is_not_a_lane(self) -> None:
        """⚠️ Процесс с `--watch` — надзиратель, а не полоса."""
        lane = self._lane()
        self.procs = [(5151, "python C:\\Users\\valstan\\bin\\carousel\\%s --watch"
                       % lane["match"])]
        res = self.mod.check_once()
        entry = res[str(lane["slug"])]
        self.assertTrue(entry.get("ok"), entry)
        self.assertTrue(self.marker_of(lane).exists(),
                        "надзиратель не считается полосой — полосу надо поднять")

    # ─────────────────────────────────── (в) два надзирателя — одна полоса

    def test_two_watchdogs_do_not_raise_two_lanes(self) -> None:
        """⚠️ Замок полосы общий: второй надзиратель не поднимет вторую копию."""
        lock = load_module("lane_lock_under_test", CAROUSEL / "lane_lock.py")
        lock.LOCAL = self.root / "local" / "mcode-web"
        lane = self._lane()
        key = str(lane["slug"])
        script = self.lane_dir / str(lane["script"])

        def alive():
            return self.marker_of(lane).exists()

        # первый надзиратель взял замок — второй поднять полосу не может
        self.assertTrue(lock.acquire(key), "замок должен достаться первому")
        res = lock.start_worker(key, script, alive_check=alive,
                                python=sys.executable, wait_s=1.0)
        self.assertFalse(res.get("ok"), "замок занят — второй копии быть не может")
        self.assertIn("замок", str(res.get("error") or ""))
        self.assertFalse(alive(), "при занятом замке полосу не поднимают")
        # а после освобождения замка — подъём снова возможен (и ровно один)
        lock.release(key)
        res = lock.start_worker(key, script, alive_check=alive,
                                python=sys.executable, wait_s=10.0)
        self.assertTrue(res.get("ok"), res)
        self.assertTrue(alive(), "полоса должна была подняться")

    def test_a_live_watchdog_is_not_duplicated(self) -> None:
        """⚠️ Второй смотритель не поднимается, пока первый жив."""
        self.procs = [(6161, "python C:\\Users\\valstan\\bin\\carousel\\night_watchdog.py")]
        self.assertTrue(self.mod.watchdog_alive(self.procs),
                        "живой смотритель должен быть виден")
        self.assertFalse(self.mod.watchdog_alive([]),
                         "смотрителя нет — значит и нечего дублировать")

    def test_a_stale_pid_file_does_not_hide_a_live_watchdog(self) -> None:
        """⚠️ Старый файл pid не должен выдавать живого смотрителя за мёртвого.

        Живой случай с прошлой нитки: файл pid пишется один раз (при старте),
        ⇒ через пять минут он «протухал», и проверка по нему объявляла живого
        смотрителя мёртвым ⇒ поднимался **второй** (приёмка промта: две копии
        полосы не поднимаются одновременно).
        """
        self.mod.PID_FILE.parent.mkdir(parents=True, exist_ok=True)
        self.mod.PID_FILE.write_text("6161", encoding="utf-8")
        old = time.time() - 10 * 60          # файл старый, а смотритель жив
        os.utime(self.mod.PID_FILE, (old, old))
        procs = [(6161, "python C:\\Users\\valstan\\bin\\carousel\\night_watchdog.py")]
        self.assertTrue(self.mod.watchdog_alive(procs),
                        "живой смотритель виден даже при старом файле pid")

    def test_the_status_report_is_not_a_watchdog(self) -> None:
        """⚠️ Отчёт (`--status`) не должен называть смотрителем сам себя."""
        procs = [(os.getpid(), "python night_watchdog.py --status")]
        self.assertFalse(self.mod.watchdog_alive(procs),
                         "процесс отчёта — не смотритель")

    # ──────────────────────────────── (г) состояние полосы не трогаем

    def test_the_lane_state_survives_the_watchdog(self) -> None:
        """⚠️ Очередь, что в работе и что сделано — при перезапуске целы."""
        state = self.root / "minigen-carousel-state.json"
        state.write_text('{"lanes": {"minigen": {"queue": [7, 8], "done": [1, 2]}}}',
                         encoding="utf-8")
        before = state.read_text(encoding="utf-8")
        self.procs = []
        self.mod.check_once()
        self.assertTrue(state.exists(), "файл состояния полосы должен остаться")
        self.assertEqual(state.read_text(encoding="utf-8"), before,
                         "смотритель не должен трогать состояние полосы")

    # ───────────────────────────── (д) смотритель — демон программы

    def test_the_watchdog_is_a_supervised_daemon_of_the_program(self) -> None:
        """⚠️ Кто-то должен поднимать смотрителя — иначе он умрёт вместе с полосой."""
        if str(BRIDGE) not in sys.path:
            sys.path.insert(0, str(BRIDGE))
        daemons = load_module("minigen_daemons_under_test",
                              BRIDGE / "minigen_daemons.py")
        specs = [spec for spec in daemons.DAEMONS
                 if str(spec.get("script") or "").endswith("night_watchdog.py")]
        self.assertEqual(len(specs), 1,
                         "смотритель ночных полос должен быть в списке демонов: %s"
                         % [s.get("script") for s in daemons.DAEMONS])
        self.assertIn(specs[0]["script"], daemons.NO_CRASH_REPORT,
                      "падение смотрителя — не «сбой программы»: чинить нечего")

    def test_the_daemon_is_recognised_by_its_command_line(self) -> None:
        """⚠️ Надзиратель должен узнать своего демона (иначе — вторая копия)."""
        if str(BRIDGE) not in sys.path:
            sys.path.insert(0, str(BRIDGE))
        daemons = load_module("minigen_daemons_under_test2",
                              BRIDGE / "minigen_daemons.py")
        command = "python C:\\Users\\valstan\\bin\\carousel\\night_watchdog.py"
        match = daemons.DAEMON_CMD_RE.search(command.replace("\\", "/"))
        self.assertIsNotNone(match, "командная строка смотрителя не опознана")
        self.assertEqual(match.group(1), "carousel/night_watchdog.py",
                         "ключ демона должен совпадать с ключом в списке")
        # и старые демоны не сломались
        old = daemons.DAEMON_CMD_RE.search(
            "python C:\\Users\\valstan\\bin\\minimax-netwatch.py".replace("\\", "/"))
        self.assertIsNotNone(old, "сетевой сторож должен опознаваться как раньше")
        self.assertEqual(old.group(1), "minimax-netwatch.py")

    # ───────────────────────────── (е) новые файлы едут на машину

    def test_the_new_files_are_in_the_rollout_list(self) -> None:
        """⚠️ Файла нет в списке раскатки ⇒ правка остаётся в репозитории."""
        text = (HERE / "minigen_rollout.py").read_text(encoding="utf-8-sig")
        code = "\n".join(line for line in text.splitlines()
                         if not line.lstrip().startswith("#"))
        for name in ("carousel/night_watchdog.py", "carousel/lane_lock.py"):
            self.assertIn('"%s"' % name, code,
                          "%s должен ехать на машину раскаткой" % name)

    def test_the_rollout_knows_about_the_watchdog_daemon(self) -> None:
        """⚠️ Раскатка должна знать про смотрителя — иначе правка молчала бы.

        Смотритель — **демон программы**. Если раскатка о нём не знает: она не
        остановит его перед копированием файла (файл под запертым процессом не
        перезаписывается) и не заметит, что он не поднялся ⇒ полосы смены
        снова остаются без надзирателя, и правка «доставлена, а не работает».
        """
        rollout = load_module("minigen_rollout_under_test",
                              HERE / "minigen_rollout.py")
        self.assertTrue(getattr(rollout, "NIGHT_WATCHDOG", ""),
                        "раскатка должна знать имя демона-смотрителя")
        command = "python C:\\Users\\valstan\\bin\\carousel\\night_watchdog.py"
        match = rollout.DAEMON_CMD_RE.search(command.replace("\\", "/"))
        self.assertIsNotNone(match,
                             "раскатка не узнает смотрителя по командной строке")
        self.assertTrue(match.group(1).endswith("night_watchdog.py"))
        # и демон-смотритель — не из «классической» тройки: его считаем отдельно
        self.assertNotIn("carousel/night_watchdog.py", rollout.CLASSIC_DAEMONS)


class WatchdogDaemonTest(unittest.TestCase):
    """Смотритель поднимает демона, когда программа остановлена (07.12.2026).

    Заказ владельца: после остановки моста лечащий демон остаётся мёртвым —
    программа его больше не поднимает. Смотритель переживает программу ⇒
    демена поднимает он; но пока программа жива, смотритель не лезет
    (две копии лечащего брали аккаунты у Кармана дважды — урок 22.11).
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        os.environ["LOCALAPPDATA"] = str(self.root / "local")
        self.mod = load_module("night_watchdog_daemon_under_test",
                               CAROUSEL / "night_watchdog.py")
        self.mod.BIN = self.root / "bin"
        self.mod.LOCAL = self.root / "local" / "mcode-web"
        self.mod.LOG = self.mod.LOCAL / "night-watchdog.log"
        self.mod.PID_FILE = self.mod.LOCAL / "night-watchdog.pid"
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.spec = self.mod.DAEMONS[0]
        (self.bin_dir / str(self.spec["script"])).write_text(FAKE_LANE, encoding="utf-8")
        self.procs: list[tuple[int, str]] = []
        self.mod.list_python_processes = self._fake_procs
        self.program_alive = False
        self.mod.program_alive = lambda *a, **k: self.program_alive

    def marker_of(self) -> pathlib.Path:
        return self.bin_dir / ("%s.marker" % self.spec["script"])

    def _fake_procs(self) -> list[tuple[int, str]]:
        out = list(self.procs)
        if self.marker_of().exists():
            out.append((4242, "python C:\\Users\\valstan\\bin\\%s" % self.spec["script"]))
        return out

    def tearDown(self) -> None:
        os.environ.pop("LOCALAPPDATA", None)
        self.tmp.cleanup()

    def test_the_watchdog_watches_the_healer_daemon(self) -> None:
        """⚠️ Лечащий демон должен быть под присмотром."""
        scripts = [str(spec.get("script") or "") for spec in self.mod.DAEMONS]
        self.assertIn("minimax-autheal.py", scripts,
                      "лечащий демон должен быть в списке демонов смотрителя")

    def test_a_dead_daemon_is_raised_when_the_program_is_stopped(self) -> None:
        """⚠️ Программа остановлена ⇒ демона поднимает смотритель."""
        self.procs = []
        self.program_alive = False
        res = self.mod.check_once()
        entry = res[str(self.spec["slug"])]
        self.assertTrue(entry.get("ok"), entry)
        self.assertFalse(entry.get("already"), entry)
        self.assertTrue(self.marker_of().exists(),
                        "лечащий демон должен быть поднят")

    def test_a_live_program_keeps_the_daemon_to_itself(self) -> None:
        """⚠️ Программа жива ⇒ смотритель демона не трогает (вторая копия)."""
        self.procs = []
        self.program_alive = True
        res = self.mod.check_once()
        entry = res[str(self.spec["slug"])]
        self.assertTrue(entry.get("ok"), entry)
        self.assertFalse(self.marker_of().exists(),
                         "при живой программе демона не поднимают: %s" % entry)

    def test_a_live_daemon_is_not_duplicated(self) -> None:
        """⚠️ Живой демон — вторую копию не поднимаем."""
        self.procs = [(4242, "python C:\\Users\\valstan\\bin\\%s" % self.spec["match"])]
        self.program_alive = False
        res = self.mod.check_once()
        entry = res[str(self.spec["slug"])]
        self.assertTrue(entry.get("ok"), entry)
        self.assertTrue(entry.get("alive"), entry)
        self.assertFalse(self.marker_of().exists(),
                         "живой демон — поднимать нечего")


class WatchdogProxyTest(unittest.TestCase):
    """Реестр прокси применяется только если его порт **жив** (08.12.2026).

    Живой случай: `proxy-env.json` лежал на порту 11081 (резервный тоннель),
    а тот тоннель не поднят ⇒ порт мёртв. Отдать демону такое значение хуже,
    чем ничего: `urllib` пойдёт через мёртвый порт и запрос упадёт. То же
    правило и в надзирателе демонов программы (`minigen_proxy.decide()`:
    «прокси из реестра не отвечает ⇒ идём напрямую»).
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        os.environ["LOCALAPPDATA"] = str(self.root / "local")
        self.mod = load_module("night_watchdog_proxy_under_test",
                               CAROUSEL / "night_watchdog.py")
        self.mod.LOCAL = self.root / "local" / "mcode-web"
        self.mod.LOCAL.mkdir(parents=True, exist_ok=True)
        self.registry = self.mod.LOCAL / "proxy-env.json"
        self.saved = {k: os.environ.get(k) for k in
                      ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY")}

    def tearDown(self) -> None:
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        os.environ.pop("LOCALAPPDATA", None)
        self.tmp.cleanup()

    def write_registry(self, port: int) -> None:
        self.registry.write_text(json.dumps({
            "HTTP_PROXY": "http://127.0.0.1:%d" % port,
            "HTTPS_PROXY": "http://127.0.0.1:%d" % port,
            "ALL_PROXY": "socks5://127.0.0.1:%d" % port,
            "NO_PROXY": "localhost,127.0.0.1,::1",
        }), encoding="utf-8")

    def test_a_dead_proxy_in_the_registry_is_not_applied(self) -> None:
        """⚠️ Мёртвый прокси в реестре — окружение не портим."""
        dead = self._closed_port()
        self.write_registry(dead)
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:1"   # «было до нас»
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:1"
        self.mod.apply_proxy_env()
        self.assertEqual(os.environ.get("HTTP_PROXY"), "http://127.0.0.1:1",
                         "мёртвый прокси из реестра применять нельзя")

    def test_a_live_proxy_in_the_registry_is_applied(self) -> None:
        """⚠️ Живой прокси из реестра — применяем (демон идёт через него)."""
        port = self._open_port()
        self.write_registry(port)
        self.mod.apply_proxy_env()
        self.assertEqual(os.environ.get("HTTP_PROXY"),
                         "http://127.0.0.1:%d" % port,
                         "живой прокси из реестра должен применяться")
        self.assertEqual(os.environ.get("HTTPS_PROXY"),
                         "http://127.0.0.1:%d" % port)

    def test_a_missing_registry_leaves_the_environment_alone(self) -> None:
        """⚠️ Реестра нет ⇒ окружение не трогаем."""
        os.environ["HTTP_PROXY"] = "http://127.0.0.1:2"
        self.mod.apply_proxy_env()
        self.assertEqual(os.environ.get("HTTP_PROXY"), "http://127.0.0.1:2")

    def _closed_port(self) -> int:
        """Порт, который никто не слушает (берём и закрываем)."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
        sock.close()
        return port

    def _open_port(self) -> int:
        """Порт, который отвечает (слушаем в потоке)."""
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        self.addCleanup(sock.close)
        return int(sock.getsockname()[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
