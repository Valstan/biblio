# -*- coding: utf-8 -*-
"""Приёмка «будильник кормит сессию Управляющего и не замирает».

Живой случай 02.12.2026, 11:00 (машина PC79, область `brain2`):

- тик выбирал «первую подходящую» сессию области ⇒ в 10:07 разбудил **чужую**
  беседу («Session start: git proxy fix and PR review») вместо meta-сессии
  Управляющего. Причина: сторой помечает «управляющий» **любую** беседу агента
  `mavis` в области (`is_manager_session` смотрит и `agent_name`), поэтому
  «первая подходящая» — это иногда чужая беседа;
- отпечаток команды не менялся ⇒ «та же команда уже отправлялась в эту сессию»
  («ситуация не изменилась»): будильник замолкал **навсегда** после первой
  посылки (в журнале — сплошные отказы с 10:23).

Что проверяется:

- **выбор цели**: будильник будит meta-сессию Управляющего области, а не любую
  беседу агента в той же области (канон — паспорт `manager::<область>`);
- **флот-промт — не Управляющий**: «ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #NNN»
  — это нитка агента;
- **каждая попытка — новая ситуация**: тег ситуации меняется ⇒ отпечаток
  команды меняется ⇒ правило промта #184 («повтор одной и той же команды в одной
  сессии невозможен») больше не глушит будильник;
- **падает на непочиненном коде**: правки вырезаются из исходников — дефект
  возвращается (кормит чужую сессию / замирает после первой посылки).

Запуск: python -m unittest discover -s bridge/tests -t . -v
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
#: Демонные модули программы — те же правила, что на машине (`is_manager_title`,
#: реестр паспортов, отпечаток команды). Берём из репозитория, а не с живой
#: машины: приёмка не должна зависеть от состояния промашины.
TOOLS_DIR = BRIDGE_DIR.parent.parent / "minimax-project-areas"
for _path in (str(BRIDGE_DIR), str(TOOLS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

#: Реестр паспортов — во временный каталог (живой неприкосновенен).
_TMP = Path(tempfile.mkdtemp(prefix="tick-alarm-tests-"))
os.environ["MINIGEN_PASSPORTS_FILE"] = str(_TMP / "thread-passports.json")
os.environ["MINIGEN_PASSPORT_DIR"] = str(_TMP / "passports")

import minigen_bridge as bridge   # noqa: E402
import minigen_core as core       # noqa: E402
import minigen_tick as tick       # noqa: E402
import minigen_thread as thread   # noqa: E402

#: Границы правок в исходниках — приёмка вырезает их, чтобы убедиться, что без
#: них дефект возвращается (живой случай 02.12.2026).
TICK_TARGET_START = ("        # ⚠️ Живой случай 02.12.2026 (11:00): будильник "
                     "кормил **не ту** сессию.")
TICK_TARGET_END = "        # запасной путь — как раньше\n"
TICK_TAG_CUT = (",\n                                               tag=attempt_tag(target)",
                "tag=attempt_tag(target)")
BRIDGE_FLAG_CUT = ('                             "manager_thread": tick_manager_thread(\n'
                    '                                 self.core, str(item.get("title") or ""),\n'
                    '                                 passports.get(slug, ""), sid),\n')

#: Заголовки живого случая.
PLAIN_TITLE = "Session start: git proxy fix and PR review"
MANAGER_TITLE = ("ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — надзор за областью brain2 "
                 "(перенос сессии по сжатиям контекста)")
FLEET_TITLE = ("ЗАДАНИЕ ОТ УПРАВЛЯЮЩЕГО — промт КАРМАНА #512, полоса 2 "
               "«Матрица РМЗ 2»")

PLAIN_ID = "mvs_plainchat0001"
MANAGER_ID = "mvs_manager00001"
MESSAGE = "Продолжай: держи очередь проектов в порядке."


def _load_module(name: str, source: Path):
    """Модуль из файла (у сторожа имя с дефисом — обычный импорт не годится)."""
    spec = importlib.util.spec_from_file_location(name, source)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


WATCHER = _load_module("watcher_signature_under_test",
                       TOOLS_DIR / "minimax-sessionwatch.py")


def _load_patched(source: Path, cuts: list[tuple[str, str]], name: str):
    """Исходник с **вырезанными** правками — как было до 02.12.2026."""
    text = source.read_text(encoding="utf-8")
    for start, end in cuts:
        i = text.find(start)
        if i < 0:
            raise AssertionError("якорь не найден: %r" % start[:70])
        j = text.find(end, i)
        if j < 0:
            raise AssertionError("якорь не найден: %r" % end[:70])
        text = text[:i] + text[j + len(end):]
    path = Path(tempfile.mkdtemp(prefix="tick-unfixed-")) / (name + ".py")
    path.write_text(text, encoding="utf-8")
    return _load_module(name, path)


class _FakeCore:
    """Ядро программы: области и правило «это сессия Управляющего»."""

    def __init__(self, areas: list[dict]) -> None:
        self._areas = areas

    def areas(self) -> list[dict]:
        return list(self._areas)

    def is_manager_title(self, title: str) -> bool:
        return core.is_manager_title(title)


class _FakeWatcher:
    """Сторож сессий: отдаёт заранее заданные вердикты области."""

    def __init__(self, rows: list[dict]) -> None:
        self._rows = [dict(row) for row in rows]

    def survey(self, area: dict, extra: dict) -> list[dict]:
        return [dict(row) for row in self._rows]


class _RecordingWatcher:
    """Сторож, который записывает доставку (живую машину не трогаем)."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def send_to_session(self, area, sess, text, background=True, force=False,
                        tag="", **kwargs) -> dict:
        self.calls.append({"text": text, "tag": tag, "force": force})
        return {"ok": True, "why": "ход пошёл (pid 1)"}


#: Признак «пропуска закрытых сессий» в исходнике будильника — приёмка убирает
#: его, чтобы убедиться, что без него дефект возвращается (живой случай
#: 02.12.2026, 14:07).
TICK_LIVE_CHECK = 'not self.session_closed(target, row["session_id"])'


def _load_without_live_check(source: Path, name: str):
    """Исходник без проверки «сессия закрыта» — как было до 02.12.2026."""
    text = source.read_text(encoding="utf-8")
    if TICK_LIVE_CHECK not in text:
        raise AssertionError("якорь не найден: %r" % TICK_LIVE_CHECK)
    text = text.replace(TICK_LIVE_CHECK, "True")
    path = Path(tempfile.mkdtemp(prefix="tick-unfixed-live-")) / (name + ".py")
    path.write_text(text, encoding="utf-8")
    return _load_module(name, path)


class _ClosedAwareWatcher:
    """Сторож, который знает, какие сессии закрыты (правило промта #184)."""

    def __init__(self, closed_ids: list) -> None:
        self._closed = set(closed_ids)

    def survey(self, area: dict, extra: dict) -> list[dict]:
        return []

    def session_state(self, area: dict, session_id: str) -> dict:
        closed = session_id in self._closed
        return {"session_id": session_id, "closed": closed,
                "why": ("ход завершён, на него есть финальный ответ" if closed
                        else "ход идёт")}


class _FakeBridge:
    """Носитель методов `Bridge` (без тяжёлой инициализации программы)."""

    def __init__(self, core_mod: _FakeCore, mods: dict) -> None:
        self.core = core_mod
        self.mods = mods


def _verdict_rows() -> list[dict]:
    """Вердикты стороны: чужая беседа — первая (свежее ⇒ её и выбирали)."""
    return [
        {"session_id": PLAIN_ID, "title": PLAIN_TITLE,
         "verdict": "управляющий", "reason": "сессия Управляющего — автомат её не трогает"},
        {"session_id": MANAGER_ID, "title": MANAGER_TITLE,
         "verdict": "управляющий", "reason": "сессия Управляющего — автомат её не трогает"},
    ]


def _target(tick_mod=tick) -> "tick.Target":
    return tick_mod.Target.from_dict({
        "name": "Смена-Управляющий", "area": "brain2", "interval": "15m",
        "message": MESSAGE, "wake_verdicts": ["управляющий"], "check_verdict": True,
    })


def _check_wakes_manager(tick_mod, bridge_mod) -> None:
    """Будильник должен выбрать meta-сессию Управляющего, а не чужую беседу."""
    mods = {"sessionwatch": _FakeWatcher(_verdict_rows()), "thread": thread}
    fake = _FakeBridge(_FakeCore([{"slug": "brain2"}]), mods)
    # метод моста (паспорт области) — на фейковом носителе
    fake._tick_passport_sessions = (
        lambda: bridge_mod.Bridge._tick_passport_sessions(fake))
    rows = bridge_mod.Bridge._tick_sessions(fake)
    sched = tick_mod.Scheduler(
        tick_mod.Config(targets=[_target(tick_mod)]),
        tick_mod.State(_TMP / "tick-state.json"),
        tick_mod.Log(None, quiet=True),
        sessions_provider=lambda: rows)
    sid, verdict, why = sched.resolve_session(_target(tick_mod))
    if sid != MANAGER_ID:
        raise AssertionError(
            "будильник выбрал %s (вердикт %s: %s) — а должен был meta-сессию Управляющего"
            % (sid, verdict, why))


def _check_attempts_differ(tick_mod) -> None:
    """Каждая попытка будильника — новая ситуация ⇒ отпечаток команды другой."""
    watcher = _RecordingWatcher()
    transport = tick_mod.SessionwatchTransport(watcher, areas={"brain2": {}})
    target = _target(tick_mod)
    clock = [1000.0]
    original = tick_mod.now_ts
    tick_mod.now_ts = lambda: clock[0]
    try:
        transport.send(target, MANAGER_ID, MESSAGE)
        clock[0] += 3600.0
        transport.send(target, MANAGER_ID, MESSAGE)
    finally:
        tick_mod.now_ts = original
    tags = [call["tag"] for call in watcher.calls]
    if len(tags) != 2:
        raise AssertionError("доставок %d, а должно быть 2" % len(tags))
    if tags[0] == tags[1]:
        raise AssertionError(
            "обе попытки с одним тегом ситуации (%r) ⇒ отпечаток команды тот же ⇒ "
            "правило промта #184 затыкает будильник навсегда" % tags[0])
    sig_a = WATCHER.command_signature(MESSAGE, tags[0])
    sig_b = WATCHER.command_signature(MESSAGE, tags[1])
    if sig_a == sig_b:
        raise AssertionError("отпечаток команды не изменился — повтор будет заблокирован")


def _check_skips_closed(tick_mod) -> None:
    """Будильник берёт ЖИВУЮ сессию Управляющего, а не закрытую.

    ⚠️ Живой случай 02.12.2026 (14:07): meta-сессия Управляющего закрыта ⇒
    команда в неё не уходит, а будильник молчал каждые 15 минут.
    """
    closed_id = "mvs_closed00001"
    live_id = "mvs_live0000001"
    rows = [
        {"session_id": closed_id, "title": MANAGER_TITLE, "area": "brain2",
         "verdict": "управляющий", "reason": "сессия Управляющего — закрыта",
         "manager_thread": True},
        {"session_id": live_id, "title": PLAIN_TITLE, "area": "brain2",
         "verdict": "управляющий", "reason": "сессия Управляющего",
         "manager_thread": False},
    ]
    watcher = _ClosedAwareWatcher([closed_id])
    sched = tick_mod.Scheduler(
        tick_mod.Config(targets=[_target(tick_mod)]),
        tick_mod.State(_TMP / "tick-state-closed.json"),
        tick_mod.Log(None, quiet=True),
        sessions_provider=lambda: rows,
        watcher=watcher,
        areas={"brain2": {"slug": "brain2"}})
    sid, verdict, why = sched.resolve_session(_target(tick_mod))
    if sid != live_id:
        raise AssertionError(
            "будильник выбрал %s (%s) — а должен был живую сессию %s"
            % (sid, why, live_id))


class TickAlarmTargetTest(unittest.TestCase):
    """Будильник кормит Управляющего области и не замирает после первой посылки."""

    def test_manager_thread_is_wakeable(self) -> None:
        """(а) Будильник выбирает meta-сессию Управляющего, а не чужую беседу."""
        _check_wakes_manager(tick, bridge)

    def test_plain_chat_is_not_a_manager_thread(self) -> None:
        """(б) Обычная беседа агента в области — не Управляющий."""
        self.assertFalse(bridge.tick_manager_thread(core, PLAIN_TITLE, "", PLAIN_ID),
                         "обычная беседа не должна считаться сессией Управляющего")

    def test_fleet_prompt_is_not_a_manager_thread(self) -> None:
        """(в) Флот-промт — нитка агента, а не Управляющий."""
        self.assertFalse(bridge.tick_manager_thread(core, FLEET_TITLE, "", "mvs_fleet00000001"),
                         "флот-промт не должен считаться сессией Управляющего")

    def test_passport_points_to_the_manager(self) -> None:
        """(г) Канон: паспорт области указывает на сессию Управляющего."""
        thread.save_passport({"thread_id": "manager::brain2",
                              "session_id": "mvs_passport0001",
                              "title": "ниточка"})
        self.assertTrue(bridge.tick_manager_thread(core, PLAIN_TITLE,
                                                    "mvs_passport0001", "mvs_passport0001"),
                        "сессия из паспорта области — это Управляющий")
        self.assertFalse(bridge.tick_manager_thread(core, PLAIN_TITLE,
                                                     "mvs_passport0001", PLAIN_ID),
                         "чужая беседа не должна считаться Управляющим")
        thread.save_passport({"thread_id": "manager::brain2", "session_id": "",
                              "title": "ниточка"})

    def test_every_attempt_is_a_new_situation(self) -> None:
        """(д) Каждая попытка будильника — новая ситуация (свой тег)."""
        _check_attempts_differ(tick)

    def test_closed_manager_session_is_skipped(self) -> None:
        """(з) Закрытая meta-сессия Управляющего — будильник берёт живую."""
        _check_skips_closed(tick)

    def test_unfixed_code_picks_the_closed_session(self) -> None:
        """(и) На непочиненном коде будильник берёт закрытую сессию и молчит."""
        unfixed = _load_without_live_check(BRIDGE_DIR / "minigen_tick.py",
                                           "tick_unfixed_live")
        with self.assertRaises(AssertionError):
            _check_skips_closed(unfixed)

    def test_unfixed_code_wakes_the_wrong_session(self) -> None:
        """(е) На непочиненном коде будильник кормит чужую сессию."""
        unfixed_tick = _load_patched(
            BRIDGE_DIR / "minigen_tick.py",
            [(TICK_TARGET_START, TICK_TARGET_END), TICK_TAG_CUT], "tick_unfixed_target")
        unfixed_bridge = _load_patched(
            BRIDGE_DIR / "minigen_bridge.py",
            [(BRIDGE_FLAG_CUT, BRIDGE_FLAG_CUT)], "bridge_unfixed_target")
        with self.assertRaises(AssertionError):
            _check_wakes_manager(unfixed_tick, unfixed_bridge)

    def test_unfixed_code_mutes_the_alarm(self) -> None:
        """(ж) На непочиненном коде будильник замирает после первой посылки."""
        unfixed = _load_patched(
            BRIDGE_DIR / "minigen_tick.py",
            [(TICK_TARGET_START, TICK_TARGET_END), TICK_TAG_CUT], "tick_unfixed_tag")
        with self.assertRaises(AssertionError):
            _check_attempts_differ(unfixed)


if __name__ == "__main__":
    unittest.main()
