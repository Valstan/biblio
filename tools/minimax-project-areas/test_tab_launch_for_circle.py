# -*- coding: utf-8 -*-
"""Приёмка: нитка **вкладкой в «МиниГене»** для круга и каруселей смены.

Запуск: python tools/minimax-project-areas/test_tab_launch_for_circle.py

Промт КАРМАНА #471. Заказ владельца (01.12.2026, 13:20): «перезапусти их
работу **тут в этом десктопе** в новой сессии, чтобы я видел где что работает».

Что проверяем (пункты «Что сделать» промта):

- **(а)** у области виден выбранный режим и он применяется;
- **(б)** круг умеет поднять нитку в режиме вкладки и умеет **откатиться**,
  когда режим недоступен (нет окна программы);
- **(в)** агент без своего десктопа **виден лечащему** (`running_areas()`);
- **(г)** смена режима туда и обратно **не теряет переписку** и ожидающее
  подтверждение;
- плюс правила, без которых это не работает: очередь заданий — **один формат**
  у круга и у программы; запись агента круга (`agent:fleet-*`) — **чужая** для
  программы (свой реестр её не переписывает); одна область — одна нитка.

⚠️ Проверка **живого кода** (не копии): модули берутся из этого репозитория,
машинные файлы подменяются временными (живая машина не должна узнать про
пробу).
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sys
import tempfile
import threading
import time
import unittest

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
BRIDGE = REPO / "tools" / "minigen-gui" / "bridge"
CAROUSEL = HERE / "carousel"
for path in (str(HERE), str(BRIDGE), str(CAROUSEL)):
    if path not in sys.path:
        sys.path.insert(0, path)

#: демоны берём из репозитория, а не с машины (приёмка должна быть честной)
os.environ["MINIGEN_DAEMON_DIR"] = str(HERE)

import minigen_agent_chats as agent_chats  # noqa: E402
import minigen_agent_tasks as agent_tasks  # noqa: E402
import minigen_chat_store as chat_store  # noqa: E402
import minigen_pending as pending_store  # noqa: E402
import minigen_launch as launch  # noqa: E402
import minigen_state as state  # noqa: E402
import minigen_core as core  # noqa: E402

import fleet_launch  # noqa: E402  — из `carousel/` (в sys.path ниже)


def load_module(name: str, path: pathlib.Path):
    """Модуль по пути (имя файла ≠ имя модуля)."""
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TabLaunchTest(unittest.TestCase):
    """Нитка вкладкой в «МиниГене»: режим, подъём, откат, живость, обратимость."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self._saved: list[tuple] = []

        def patch(obj, name, value):
            self._saved.append((obj, name, getattr(obj, name)))
            setattr(obj, name, value)

        # машинные файлы — во временный каталог
        patch(agent_tasks, "TASKS_FILE", self.root / "agent-tasks.json")
        patch(agent_tasks, "LOCK_FILE", self.root / "agent-tasks.lock")
        patch(fleet_launch, "TASKS_FILE", self.root / "agent-tasks.json")
        patch(fleet_launch, "LOCK_FILE", self.root / "agent-tasks.lock")
        patch(fleet_launch, "AGENT_CHATS_FILE", self.root / "agent-chats.json")
        patch(agent_chats, "CHATS_FILE", self.root / "agent-chats.json")
        patch(core, "AGENT_CHATS_FILE", self.root / "agent-chats.json")
        patch(chat_store, "HISTORY_FILE", self.root / "chat-history.json")
        patch(pending_store, "PENDING_FILE", self.root / "chat-pending.json")
        # ⚠️ Настройки программы — машинный файл: приёмка не должна зависеть
        # от режима по умолчанию, который владелец меняет в окне.
        patch(state, "SETTINGS_FILE", self.root / "settings.json")
        self._patch = patch

        # конфиг областей — во временный каталог. ⚠️ Модуль `minigen_core`
        # грузится **несколько раз** (каждый грузит свой экземпляр) ⇒ конфиг
        # подменяем у всех, кто его читает.
        self.config = self.root / "mcode-project-areas.json"
        self.config.write_text(json.dumps({
            "projects": [{"slug": "ideas", "title": "Идеи", "folder": "D:/ideas"},
                         {"slug": "trener", "title": "Тренер", "folder": "D:/trener"}]
        }, ensure_ascii=False), encoding="utf-8")
        for instance in _core_instances():
            patch(instance, "CONFIG", self.config)
        core._RUNNING_CACHE["ts"] = 0.0

    def tearDown(self) -> None:
        for obj, name, value in self._saved:
            setattr(obj, name, value)
        self._saved = []
        self.tmp.cleanup()

    # ────────────────────────────────────────────── (а) режим виден и применяется

    def test_the_area_mode_is_visible(self) -> None:
        """Область объявляет режим — его видно и в окне, и в коде."""
        result = launch.set_area_mode("ideas", "tab")
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(launch.area_mode("ideas"), "tab")
        self.assertEqual(launch.effective_mode("ideas"), "tab")
        saved = json.loads(self.config.read_text(encoding="utf-8"))
        modes = {p["slug"]: p.get("launch") for p in saved["projects"]}
        self.assertEqual(modes.get("ideas"), "tab")

    def test_the_mode_is_applied_and_the_previous_desktop_is_stopped(self) -> None:
        """Смена режима — один порядок: остановить прежнее, поднять новое."""
        launch.set_area_mode("ideas", "desktop")
        order: list[str] = []
        old_stop, old_start = launch.stop_desktop, launch.start_tab
        launch.stop_desktop = lambda core_, mods, slug: order.append("stop") or {"ok": True}
        launch.start_tab = lambda core_, mods, slug, **kwargs: (
            order.append("start") or {"ok": True, "key": "agent:ideas"})
        try:
            result = launch.apply_mode(_FakeCore(), {}, "ideas", "tab")
        finally:
            launch.stop_desktop, launch.start_tab = old_stop, old_start
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(order, ["stop", "start"])

    def test_the_old_mode_stays_and_works(self) -> None:
        """⚠️ Старый режим («свой десктоп») не снимается: он на месте и выбирается."""
        self.assertIn("desktop", agent_chats.MODES)
        self.assertEqual(agent_chats.mode_title("desktop"), "свой десктоп")
        launch.set_area_mode("ideas", "desktop")
        self.assertEqual(launch.area_mode("ideas"), "desktop")
        # и переключатель предлагает все три режима
        view = launch.modes_view("ideas")
        self.assertEqual([item["value"] for item in view["modes"]],
                         ["desktop", "tab", "headless"])

    # ─────────────────────────────────── (б) круг поднимает нитку вкладкой

    def test_the_circle_raises_a_thread_in_tab_mode(self) -> None:
        """Круг пишет задание — программа берёт его и поднимает нитку."""
        done = threading.Event()

        def program_side():
            for _ in range(100):
                pending = agent_tasks.pending()
                if pending:
                    task_id = str(pending[0].get("id") or "")
                    if agent_tasks.claim(task_id):
                        agent_tasks.set_status(task_id, agent_tasks.STATUS_RUNNING)
                    done.set()
                    return
                time.sleep(0.05)
            done.set()

        thread = threading.Thread(target=program_side, daemon=True)
        thread.start()
        result = fleet_launch.raise_tab("trener", "D:/trener", "trener — промт #464",
                                        "текст задания", wait=10.0)
        thread.join(timeout=5)
        self.assertTrue(done.is_set())
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result.get("key"), "agent:fleet-trener")

    def test_the_circle_falls_back_when_the_program_is_not_there(self) -> None:
        """⚠️ Нет окна программы ⇒ честный отказ (а не «нитка есть»)."""
        result = fleet_launch.raise_tab("trener", "D:/trener", "t", "текст", wait=1.0)
        self.assertFalse(result.get("ok"), result)
        self.assertTrue(result.get("error"), "причина отказа обязана быть названа")

    def test_the_carousel_falls_back_to_the_headless_mode(self) -> None:
        """Карусель: вкладка недоступна ⇒ откат на режим без окна + запись в журнал.

        ⚠️ Это **тот же порядок**, что и раньше: место берётся, нитка поднимается
        без окна. Проверяем, что откат состоялся и в журнале сказано почему.
        """
        core_mod = load_module("carousel_core_tab_test",
                               CAROUSEL / "matrica-night-carousel.py")
        lines: list[str] = []
        core_mod.log = lines.append
        core_mod.SLOT_GATE = lambda lane: True
        core_mod.fleet_launch = _FakeLaunch(ok=False, error="окна программы нет")
        # ⚠️ Журнал карусели — во временный каталог (живая машина не должна
        # узнать про пробу).
        core_mod.LOG = self.root / "carousel-probe.log"
        core_mod.LOCAL = self.root
        # режим вкладки объявлен у области — иначе откат и не проверяется
        core_mod.launch_mode_of = lambda area: "tab"

        started: dict = {}

        class _FakeProc:
            pid = 4242

            def poll(self):
                return None

        def fake_popen(cmd, **kwargs):
            started["cmd"] = cmd
            return _FakeProc()

        old_popen = core_mod.subprocess.Popen
        core_mod.subprocess.Popen = fake_popen
        try:
            lane = {"n": 1, "slug": "trener", "title": "Тренер",
                    "folder": "D:/trener", "queue": []}
            ls: dict = {}
            ok = core_mod.start_session(lane, "текст задания", ls)
        finally:
            core_mod.subprocess.Popen = old_popen
        self.assertTrue(ok, "нитка должна быть поднята — хоть и без окна")
        self.assertIn("exec", " ".join(started.get("cmd") or []))
        self.assertTrue(any("откатываюсь" in line for line in lines),
                        "в журнале должно быть сказано про откат: %s" % lines)

    def test_the_carousel_raises_a_tab_thread_when_the_mode_says_so(self) -> None:
        """Карусель в режиме вкладки: нитка поднимается **в программе**, без `mcode exec`."""
        core_mod = load_module("carousel_core_tab_test2",
                               CAROUSEL / "matrica-night-carousel.py")
        lines: list[str] = []
        core_mod.log = lines.append
        core_mod.SLOT_GATE = lambda lane: True
        core_mod.fleet_launch = _FakeLaunch(ok=True, task_id="t-1",
                                            key="agent:fleet-trener")
        core_mod.LOG = self.root / "carousel-probe2.log"
        core_mod.LOCAL = self.root
        core_mod.launch_mode_of = lambda area: "tab"

        def fake_popen(cmd, **kwargs):
            raise AssertionError("в режиме вкладки `mcode exec` запускаться не должен")

        old_popen = core_mod.subprocess.Popen
        core_mod.subprocess.Popen = fake_popen
        try:
            lane = {"n": 1, "slug": "trener", "title": "Тренер",
                    "folder": "D:/trener", "queue": []}
            ls: dict = {}
            ok = core_mod.start_session(lane, "текст задания", ls)
        finally:
            core_mod.subprocess.Popen = old_popen
        self.assertTrue(ok)
        self.assertEqual((ls.get("tab") or {}).get("key"), "agent:fleet-trener")

    def test_the_mode_of_the_circle_comes_from_the_switcher(self) -> None:
        """⚠️ Режим — переключателем (машинный), а не правкой кода."""
        launch.set_area_mode("trener", "tab")
        self.assertEqual(fleet_launch.mode_for_area("trener", default="headless"), "tab")
        launch.set_area_mode("trener", "")
        self.assertEqual(fleet_launch.mode_for_area("trener", default="headless"),
                         "headless")

    # ─────────────────────────────────────── (в) агент без десктопа виден лечащему

    def test_an_agent_without_its_desktop_is_visible_to_the_healer(self) -> None:
        """Агент, поднятый вкладкой, — работающая область: лечащий его лечит."""
        agent_chats.add_foreign("trener", title="trener — промт #464",
                                 area="trener", repo="D:/trener", mode="tab")
        self.assertIn("trener", core.agent_run_areas())
        self.assertIn("p-trener", core.running_areas())

    def test_a_foreign_entry_is_not_rewritten_by_the_programs_registry(self) -> None:
        """⚠️ `agent:fleet-*` — чужая запись: свой реестр её не переписывает."""
        agent_chats.add_foreign("trener", title="trener — промт #464",
                                 area="trener", repo="D:/trener", mode="headless")
        before = agent_chats.get(agent_chats.key_of("fleet-trener"))
        self.assertIsNotNone(before)
        # программа заводит **своего** агента с тем же слагом — чужая запись
        # не должна пострадать
        agent_chats.add("trener", title="Идеи", area="ideas", mode="tab")
        after = agent_chats.get(agent_chats.key_of("fleet-trener"))
        self.assertEqual(after.get("title"), "trener — промт #464")
        self.assertEqual(after.get("mode"), "headless")
        self.assertTrue(agent_chats.is_foreign(agent_chats.key_of("fleet-trener")))
        self.assertFalse(agent_chats.is_foreign(agent_chats.key_of("ideas")))

    # ─────────────────────────────── (г) переход туда-обратно не теряет переписку

    def test_switching_the_mode_back_and_forth_keeps_the_conversation(self) -> None:
        """⚠️ Переписка и ожидающее подтверждение при смене режима остаются."""
        key = "agent:ideas"
        chat_store.save([{"role": "user", "text": "привет"},
                         {"role": "assistant", "text": "работаю"}], key)
        pending_store.save({"tool": "code.commit", "results": []}, key)
        old_stop, old_start = launch.stop_desktop, launch.start_tab
        launch.stop_desktop = lambda core_, mods, slug: {"ok": True}
        launch.start_tab = lambda core_, mods, slug, **kwargs: {"ok": True}
        try:
            launch.apply_mode(_FakeCore(), {}, "ideas", "desktop")
            launch.apply_mode(_FakeCore(), {}, "ideas", "tab")
            launch.apply_mode(_FakeCore(), {}, "ideas", "desktop")
        finally:
            launch.stop_desktop, launch.start_tab = old_stop, old_start
        history = chat_store.load(key)
        self.assertEqual(len(history), 2, "переписка не должна теряться")
        self.assertIsNotNone(pending_store.load(key),
                             "ожидающее подтверждение не должно теряться")

    # ─────────────────────────────────── очередь: один формат у круга и программы

    def test_the_queue_format_is_the_same_on_both_sides(self) -> None:
        """Круг пишет — программа читает (и наоборот)."""
        task = fleet_launch.enqueue("fleet-trener", "trener", "D:/trener",
                                    "trener — промт #464", "текст", "agent:fleet-trener")
        seen = agent_tasks.pending()
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].get("slug"), "fleet-trener")
        self.assertEqual(seen[0].get("area"), "trener")
        self.assertEqual(seen[0].get("repo"), "D:/trener")
        self.assertEqual(seen[0].get("text"), "текст")
        self.assertEqual(seen[0].get("key"), "agent:fleet-trener")
        # программа отвечает статусом — круг его читает
        self.assertTrue(agent_tasks.claim(task["id"]))
        agent_tasks.set_status(task["id"], agent_tasks.STATUS_FAILED,
                               error="в области уже идёт нитка")
        self.assertEqual(fleet_launch.status_of(task["id"]), "failed")
        self.assertIn("уже идёт нитка", fleet_launch.task_of(task["id"]).get("error"))

    def test_one_area_one_thread(self) -> None:
        """⚠️ В области, где нитка уже идёт, вторую не поднимают."""
        agent_chats.add_foreign("trener", title="trener — промт #464",
                                 area="trener", repo="D:/trener", mode="tab")
        busy = _area_has_live_agent(agent_chats, core, "trener")
        self.assertTrue(busy, "в области есть нитка — её надо видеть")


def _core_instances() -> list:
    """Все живые экземпляры `minigen_core` (модуль грузится несколько раз)."""
    out = [core]
    try:
        out.append(state.load_daemons()["core"])
    except Exception:  # noqa: BLE001 — ядро может не загрузиться
        pass
    try:
        out.append(fleet_launch.core())
    except Exception:  # noqa: BLE001
        pass
    return out


def _area_has_live_agent(agent_chats_mod, core_mod, area: str) -> str:
    """Живой ли агент в области (правило — `core.agent_run_live`)."""
    for item in agent_chats_mod.load():
        if str(item.get("area") or "") != area:
            continue
        if core_mod.agent_run_live(item):
            return str(item.get("key") or "")
    return ""


class _FakeLaunch:
    """Подмена модуля подъёма нитки (окна программы нет / есть)."""

    def __init__(self, ok: bool, error: str = "", task_id: str = "",
                 key: str = "") -> None:
        self.ok = ok
        self.error = error
        self.task_id = task_id
        self.key = key

    def raise_tab(self, area: str = "", repo: str = "", title: str = "",
                  text: str = "", wait: float = 0.0) -> dict:
        if self.ok:
            return {"ok": True, "task_id": self.task_id, "key": self.key}
        return {"ok": False, "error": self.error}

    def status_of(self, task_id: str) -> str:
        return "running"

    def task_of(self, task_id: str) -> dict:
        return {}

    def unregister(self, area: str) -> None:
        return None

    def register(self, area: str, **kwargs) -> dict:
        return {}


class _FakeCore:
    """Ядро для приёмки: ничего не делает, только пишет в журнал."""

    BIN = pathlib.Path("C:/nowhere")
    AREAS_ROOT = pathlib.Path("C:/nowhere")
    MCODE = "mcode"

    def areas(self) -> list:
        return [{"slug": "ideas", "title": "Идеи", "folder": "D:/ideas",
                 "dir": pathlib.Path("C:/nowhere/p-ideas")}]

    def log(self, message: str) -> None:
        self.messages.append(message)

    def refresh_env(self) -> dict:
        return {}

    def area_env(self, area_dir) -> dict:
        return {}


if __name__ == "__main__":
    unittest.main()
