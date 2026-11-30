"""Тесты вкладки «Флот»: сбор состояния флота (мост → окно).

Запуск:  python -m pytest bridge/tests/test_fleet.py -q

Проверяем то, что владелец увидит во вкладке «Флот» (заказ 30.11):

- **битые и отсутствующие файлы не роняют команду**: значения по умолчанию
  (потолок 6, никого живого, пустой круг) и человеческое пояснение в
  `notes`;
- **каталог флота** (временный каталог теста): потолок из `slots.json`,
  живые сессии — по правилу ядра, воркеры, заявки на слот и pid-файлы
  управляющего и смотрителя;
- **реестр круга** — состав и порядок по приоритету;
- **`pid_alive`**: текущий процесс жив, заведомо мёртвый pid — нет;
- **ни сети, ни записи на диск**: снимок только читает.

⚠️ Тест **не трогает рантайм машины**: каталог флота и реестр подменяются
через `MINIGEN_FLEET_DIR` и `MINIGEN_FLEET_REGISTRY`.

⚠️ Временный каталог — через `tempfile`, а не через фикстуру `tmp_path`:
на этой машине pytest не убирает свой временный каталог (доступ к
`pytest-current` запрещён), и прогон падал бы на уборке, а не по существу.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_fleet as fleet  # noqa: E402
import minigen_fleet_prompts as fp  # noqa: E402 — живые промты разделов (D-268)

#: Pid, которого на машине нет (заведомо мёртвый).
DEAD_PID = 0x7FFFFFFF


class FakeCore:
    """Подделка ядра: области и живые сессии по ним."""

    def __init__(self, areas=None, sessions=None):
        self._areas = areas or []
        self._sessions = sessions or {}

    def areas(self):
        return self._areas

    def live_sessions(self, area):
        return self._sessions.get((area or {}).get("slug"), [])


def _session(session_id="mvs_1", status="accepted", title="Задача", ms=1796041504000):
    """Живая сессия в том виде, как её отдаёт `core.live_sessions`."""
    return {"session_id": session_id, "status": status, "kind": "conversation",
            "title": title, "workspace_dir": "", "updated_at_ms": ms}


def _write(path: Path, data) -> None:
    """Записать JSON в файл (тест готовит состояние машины)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _tree(root: Path) -> set:
    """Список файлов каталога (для проверки «ничего не записали»)."""
    return {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}


@contextmanager
def _machine(fleet_dir: Path, registry: Path):
    """Подменить каталог флота и реестр круга на время теста."""
    with patch.dict(os.environ, {"MINIGEN_FLEET_DIR": str(fleet_dir),
                                 "MINIGEN_FLEET_REGISTRY": str(registry)}):
        yield


def test_broken_files_give_defaults():
    """Битые и отсутствующие файлы — дефолты и пояснение, а не падение."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        fleet_dir.mkdir()
        (fleet_dir / "slots.json").write_text("{не json", encoding="utf-8")
        (fleet_dir / "fleet-state.json").write_text("[1, 2]", encoding="utf-8")
        registry = root / "нет-такого.json"

        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore())

    assert snap["cap"] == 6, "потолок по умолчанию — 6"
    assert snap["live"] == 0
    assert snap["free"] == 6
    assert snap["circle"] == []
    assert snap["workers"] == []
    assert snap["sessions"] == []
    assert snap["manager"] == {"pid": 0, "alive": False}
    assert snap["watcher"] == {"pid": 0, "alive": False}
    assert snap["notes"], "о битых файлах должно быть сказано словами"
    assert any("Слоты флота" in note for note in snap["notes"])
    assert any("Состояние флота" in note for note in snap["notes"])
    assert any("Реестр круга" in note for note in snap["notes"])


def test_fleet_dir_files():
    """Каталог флота: потолок, живые сессии, воркеры, заявки, pid-файлы."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        now = time.time()
        _write(fleet_dir / "slots.json", {
            "claims": {"trener": {"ts": now, "area": "trener",
                                  "pid": os.getpid(), "reserved": False}},
            "cap": 4,
        })
        _write(fleet_dir / "fleet-state.json", {
            "workers": {"trener": {"pid": os.getpid(), "since": 1796041504.0,
                                   "config": "projects/trener.json"}},
            "maintenance": {}, "rounds": 128, "reserved": {},
        })
        (fleet_dir / "manager.pid").write_text(str(os.getpid()), encoding="utf-8")
        (fleet_dir / "watcher.pid").write_text(str(DEAD_PID), encoding="utf-8")
        registry = root / "fleet.json"
        _write(registry, {"cap": 6, "projects": [
            {"section": "trener", "area": "trener", "priority": 1,
             "repo": "Valstan/trener", "clone": "D:/repo/trener",
             "base_branch": "origin/main", "auto_merge": False, "note": "№1"},
        ]})

        core = FakeCore(
            areas=[{"slug": "trener", "title": "Тренер"}],
            sessions={"trener": [_session()]},
        )
        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(core)

    assert snap["cap"] == 4, "потолок берётся из slots.json"
    assert snap["live"] == 1
    # Заявка на слот, у которой сессия уже появилась, место **не** занимает
    # дважды: живых сессий 1, потолок 4 ⇒ свободно 3.
    assert snap["free"] == 3
    assert len(snap["workers"]) == 1
    assert snap["workers"][0]["section"] == "trener"
    assert snap["workers"][0]["pid"] == os.getpid()
    assert snap["workers"][0]["alive"] is True
    assert snap["manager"]["pid"] == os.getpid()
    assert snap["manager"]["alive"] is True
    assert snap["watcher"]["pid"] == DEAD_PID
    assert snap["watcher"]["alive"] is False
    assert len(snap["sessions"]) == 1
    assert snap["sessions"][0]["area"] == "trener"
    assert snap["sessions"][0]["session_id"] == "mvs_1"
    assert snap["sessions"][0]["status"] == "accepted"
    assert snap["sessions"][0]["since"] == 1796041504.0
    assert len(snap["circle"]) == 1
    assert snap["circle"][0]["section"] == "trener"
    assert snap["circle"][0]["state"] == "работает"
    assert snap["circle"][0]["worker_pid"] == os.getpid()
    assert snap["turn"] == "trener"


def test_claim_without_session_takes_a_place():
    """Заявка без сессии место занимает — иначе проект не дождётся очереди."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        _write(fleet_dir / "slots.json", {
            "claims": {"memory": {"ts": time.time(), "area": "memory",
                                  "pid": os.getpid(), "reserved": False}},
            "cap": 6,
        })
        registry = root / "fleet.json"
        _write(registry, {"projects": [
            {"section": "memory", "area": "memory", "repo": "Valstan/memory"},
        ]})

        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore())

    assert snap["live"] == 0
    assert snap["free"] == 5, "заявка без сессии занимает место"
    assert snap["circle"][0]["state"] == "начинает", "место взято, воркер ещё нет"


def test_registry_circle_sorted_by_priority():
    """Круг разобран из реестра и отсортирован по приоритету."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        fleet_dir.mkdir()
        registry = root / "fleet.json"
        _write(registry, {"cap": 6, "projects": [
            {"section": "позже", "area": "later", "repo": "Valstan/later"},
            {"section": "раньше", "area": "early", "priority": 1,
             "repo": "Valstan/early", "base_branch": "origin/main",
             "auto_merge": True, "note": "№1 по приоритету"},
        ]})

        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore())

    assert [item["section"] for item in snap["circle"]] == ["раньше", "позже"]
    first = snap["circle"][0]
    assert first["area"] == "early"
    assert first["priority"] == 1
    assert first["repo"] == "Valstan/early"
    assert first["base_branch"] == "origin/main"
    assert first["auto_merge"] is True
    assert first["note"] == "№1 по приоритету"
    assert first["state"] == "готов"


def test_project_states():
    """Состояния проекта: работает, ждёт, готов — словами и стабильно."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        _write(fleet_dir / "slots.json", {
            "claims": {"a": {"ts": time.time(), "area": "a", "pid": os.getpid(),
                             "reserved": False}},
            "cap": 6,
        })
        _write(fleet_dir / "fleet-state.json", {
            "workers": {
                "a": {"pid": os.getpid(), "since": 1.0},
                "b": {"pid": os.getpid(), "since": 2.0},
            },
        })
        registry = root / "fleet.json"
        _write(registry, {"projects": [
            {"section": "a", "area": "a"},
            {"section": "b", "area": "b"},
            {"section": "c", "area": "c"},
        ]})

        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore())

    states = {item["section"]: item["state"] for item in snap["circle"]}
    assert states["a"] == "воркер жив, сессия закрыта", \
        "воркер без живой сессии — не «работает» (30.11: так было враньё)"
    assert states["b"] == "ждёт", "воркер жив, а места на слот нет"
    assert states["c"] == "готов", "активного воркера нет"


def test_worker_alive_without_live_session_is_not_working():
    """Живая сессия — единственный признак «работает».

    ⚠️ Живой случай 30.11: воркер жив, а его сессия давно закрыта и
    архивирована — таблица писала «работает», и владелец видел неправду.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        _write(fleet_dir / "slots.json", {
            "claims": {"trener": {"ts": time.time(), "area": "trener",
                                  "pid": os.getpid(), "reserved": False}},
            "cap": 6,
        })
        _write(fleet_dir / "fleet-state.json", {
            "workers": {"trener": {"pid": os.getpid(), "since": 1.0}},
        })
        registry = root / "fleet.json"
        _write(registry, {"projects": [
            {"section": "trener", "area": "trener"},
        ]})

        core = FakeCore(areas=[{"slug": "trener"}], sessions={})
        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(core)

        item = snap["circle"][0]
        assert item["state"] == "воркер жив, сессия закрыта"
        assert snap["turn"] == "", "хода круга нет: работа не идёт"

        # Та же область, но сессия живая — тогда «работает».
        core = FakeCore(areas=[{"slug": "trener"}],
                        sessions={"trener": [_session()]})
        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(core)

        assert snap["circle"][0]["state"] == "работает"
        assert snap["turn"] == "trener"


def test_last_session_verdict_from_the_watcher():
    """Вердикт последней сессии области — словами сторожа."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        fleet_dir.mkdir()
        registry = root / "fleet.json"
        _write(registry, {"projects": [{"section": "trener", "area": "trener"}]})

        verdicts = {"trener": "готова"}
        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore(), None, verdicts)

    assert snap["circle"][0]["session_verdict"] == "готова"

    # Без вердикта — пусто: выдумывать классификацию нельзя.
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        fleet_dir.mkdir()
        registry = root / "fleet.json"
        _write(registry, {"projects": [{"section": "trener", "area": "trener"}]})
        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore())
    assert snap["circle"][0]["session_verdict"] == ""


def test_section_prompts_without_token():
    """Нет токена раздела — пустой список промтов и человеческое пояснение."""
    with patch.object(fp, "read_secrets", return_value={}):
        prompts, error = fp.read_section("trener")
    assert prompts == [], "без токена промтов не бывает"
    assert "PROMPTS_TOKEN_TRENER" in error, "причина названа словом"
    assert "нет" in error


def test_section_prompts_are_parsed():
    """Подставленный ответ канала — номера и заголовки разобраны."""
    secrets = {"PROMPTS_URL": "https://example.invalid",
               "PROMPTS_TOKEN_TRENER": "секрет-раздела"}
    answer = (200, {"project": "trener", "prompts": [
        {"id": 205, "title": "Система мозга проекта"},
        {"id": 206, "title": "Обслуживание проекта"},
    ]})
    with patch.object(fp, "read_secrets", return_value=secrets), \
            patch.object(fp, "http_get_json", return_value=answer) as http:
        prompts, error = fp.read_section("trener")

    assert error == ""
    assert [item["id"] for item in prompts] == [205, 206]
    assert prompts[0]["title"] == "Система мозга проекта"
    # Значение токена наружу не уходит.
    assert "секрет-раздела" not in json.dumps(prompts, ensure_ascii=False)
    assert "секрет-раздела" not in error
    # Запрос ушёл по адресу канала раздела.
    url = http.call_args[0][0]
    assert "/api/prompts/section?project=trener" in url


def test_fleet_snapshot_carries_prompts_and_notes():
    """Промты раздела — в круге; ошибка канала — в `notes`."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        fleet_dir.mkdir()
        registry = root / "fleet.json"
        _write(registry, {"projects": [{"section": "trener", "area": "trener"}]})

        basket = {"trener": {"prompts": [{"id": 205, "title": "Задача"}],
                             "error": ""}}
        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore(), basket)

        item = snap["circle"][0]
        assert item["prompts"] == [205]
        assert item["prompts_titles"] == ["Задача"]
        assert not any("Раздел" in note for note in snap["notes"])

        basket = {"trener": {"prompts": [], "error": "токена раздела нет"}}
        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore(), basket)

        assert snap["circle"][0]["prompts"] == [], "промтов нет — список пустой"
        assert any("токена раздела нет" in note for note in snap["notes"]), \
            "о непрочитанном разделе сказано словами"


def test_ready_to_merge_is_only_shown_when_known():
    """Число «готово к мержу» — только если очередь уже посчитана."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        fleet_dir.mkdir()
        registry = root / "fleet.json"
        _write(registry, {"projects": [{"section": "trener", "area": "trener"}]})

        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore())
        assert "ready_to_merge" not in snap, "очереди не считали — числа нет"

        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore(), None, None, None, 2)
        assert snap["ready_to_merge"] == 2



def test_live_session_means_the_project_works():
    """Живая сессия в области — тоже признак работы (слот мог сгореть).

    ⚠️ Живой случай 30.11: заявка на слот сгорает, а агент работает дальше.
    Если бы смотрели только на заявку, окно сказало бы «ждёт» про
    работающий проект.
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        fleet_dir.mkdir()
        registry = root / "fleet.json"
        _write(registry, {"projects": [
            {"section": "trener", "area": "trener"},
            {"section": "other", "area": "other"},
        ]})

        core = FakeCore(
            areas=[{"slug": "trener"}, {"slug": "other"}],
            sessions={"trener": [_session()]},
        )
        with _machine(fleet_dir, registry):
            snap = fleet.snapshot(core)

    states = {item["section"]: item["state"] for item in snap["circle"]}
    assert states["trener"] == "работает"
    assert states["other"] == "готов"
    assert snap["turn"] == "trener", "ход круга — на ком он сейчас"


def test_pid_alive():
    """Жив ли процесс: текущий — да, заведомо мёртвый — нет."""
    assert fleet.pid_alive(os.getpid()) is True
    assert fleet.pid_alive(DEAD_PID) is False
    assert fleet.pid_alive(0) is False
    assert fleet.pid_alive(-1) is False


def test_no_network_and_no_writes():
    """Снимок только читает: ни сети, ни записи на диск."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        fleet_dir = root / "fleet"
        _write(fleet_dir / "slots.json", {"cap": 6, "claims": {}})
        _write(fleet_dir / "fleet-state.json", {"workers": {}})
        registry = root / "fleet.json"
        _write(registry, {"projects": [{"section": "a", "area": "a"}]})

        def _no_network(*args, **kwargs):
            raise AssertionError("сеть в тесте недоступна — запроса быть не должно")

        before = _tree(root)
        with patch.object(socket, "socket", _no_network), \
                patch.object(socket, "create_connection", _no_network), \
                _machine(fleet_dir, registry):
            snap = fleet.snapshot(FakeCore())
        after = _tree(root)

    assert after == before, "снимок не должен ничего записывать на диск"
    assert snap["cap"] == 6
    assert snap["circle"][0]["section"] == "a"
