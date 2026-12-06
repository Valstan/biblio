"""Тесты «живого десктопа» (промт КАРМАНА #511).

Запуск:  python -m pytest bridge/tests/test_desktop.py -q

Что проверяем (заказ владельца 01.12: «он автоматически находил эту мою
сессию… и обслуживал бы этот десктоп»):

- **обнаружение**: командная строка процесса MiniMax Code разбирается на
  область, слаг и папку проекта; из списка процессов собираются живые
  десктопы (с pid и памятью);
- **список областей**: программа находит области и **те, которых нет в
  реестре** (десктоп открыт, а область не заведена) — это и есть «перехват
  без настройки со стороны владельца»;
- **команда в живую сессию**: канал — `send_to_session` сторожа с правом
  владельца (`force=True`), отказ приходит **с причиной**, а не молча;
- **смена аккаунта**: зовётся **единственная** реализация входа
  (`minimax-switch.py pull --apply --note`), своя копия механики не
  заводится;
- **история**: читается из рантайма области, только на чтение.

⚠️ Тест **не трогает машину**: подменяются ядро, сторож, переключатель и
каталог данных (временный каталог через `tempfile`).
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_desktop as desktop  # noqa: E402
import minigen_machine as machine  # noqa: E402 — подменяем сборщик процессов

#: Настоящая командная строка десктопа владельца (живая машина, 01.12).
REAL_CMD = (
    '"C:\\Users\\valstan\\AppData\\Local\\Programs\\MiniMax Code\\MiniMax Code.exe" '
    '--user-data-dir="C:\\Users\\valstan\\.minimax-areas\\p-brain2\\electron" '
    '--app-user-model-id=MiniMaxCode.brain2 '
    '"D:\\valstan\\REPO\\brain_matrica\\.claude\\worktrees\\manager" '
)


class FakeCon:
    """Подделка соединения с базой рантайма."""

    def close(self) -> None:
        pass


class FakeCore:
    """Подделка ядра: области, каталог данных и сессии."""

    def __init__(self, root: Path, areas=None, sessions=None, rows=None):
        self.AREAS_ROOT = root
        self._areas = areas or []
        self._sessions = sessions or {}
        self._rows = rows or []
        self.LOCAL = root / "local"

    def areas(self):
        return self._areas

    def area_db(self, area_dir: Path) -> Path:
        return Path(area_dir) / "v2" / "sqlite" / "runtime-state.sqlite"

    def connect(self, db: Path):
        return FakeCon()

    def rows(self, con, sql, args=()):
        return list(self._rows)

    def log(self, text: str) -> None:
        pass


class FakeWatcher:
    """Подделка сторожа сессий: видно сессии, отправка — записана."""

    def __init__(self, sessions=None, result=None):
        self._sessions = sessions or []
        self._result = result if result is not None else {"ok": True, "why": "ход пошёл"}
        self.calls = []

    def sessions_of(self, area_dir: Path):
        return list(self._sessions)

    def send_to_session(self, area, sess, text, background=True, force=False,
                        tag="", why="", is_close=False, finished=None,
                        force_closed=False, check_closed=True):
        self.calls.append({"area": area, "sess": sess, "text": text,
                           "background": background, "force": force,
                           "force_closed": force_closed})
        return dict(self._result)


class FakeSwitch:
    """Подделка переключателя аккаунтов (единственная реализация входа)."""

    def __init__(self, code: int = 0, text: str = "Карман отдал access-токен",
                 epoch: str = "epoch-1", new_epoch: bool = False,
                 rotate: tuple = (False, "")):
        self.code = code
        self.text = text
        self.epoch = epoch
        self.new_epoch = new_epoch
        self.rotate_result = rotate
        self.calls = []
        self.rotations = []

    def cmd_pull(self, args):
        self.calls.append({"area": args.area, "apply": args.apply, "note": args.note})
        print(self.text)
        # ⚠️ Смена эпохи = смена входа для приложения: десктоп оборвёт идущий
        # ход (50112). Подделка умеет её изобразить — чтобы проверить, что
        # программа это **замечает**.
        if self.new_epoch:
            self.epoch = "epoch-2"
        return self.code

    # ── стор входа области (локальные файлы, без сети) ──
    def read_store(self, area):
        return {"records": {self.store_key(area): {
            "accessToken": "access-token", "loginEpoch": self.epoch,
            "generation": 7, "refreshToken": "stub-abc"}}}

    def store_key(self, area):
        return "key:%s" % Path(area).name

    def read_app_state(self, area):
        return {"status": "authenticated", "generation": 7}

    def read_meta(self, area):
        return {"email": "owner@example.com"}

    def rotate_from_donor(self, area):
        """Своя ротация: аккаунт из области, где владелец не работает."""
        self.rotations.append(str(area))
        ok, why = self.rotate_result
        return ok, why


def _make_area(root: Path, name: str, slug: str = "", folder: str = "") -> Path:
    path = root / name
    path.mkdir(parents=True, exist_ok=True)
    return path


# ───────────────────────────────────────────────────────── разбор командной строки

def test_command_line_gives_area_slug_and_workspace() -> None:
    parsed = desktop.parse_desktop_cmd(REAL_CMD)
    assert parsed["area"] == "p-brain2"
    assert parsed["slug"] == "brain2"
    assert parsed["workspace"].endswith("worktrees\\manager")


def test_the_data_dir_is_not_mistaken_for_the_project_folder() -> None:
    """⚠️ Живой случай 01.12: папкой проекта посчитали каталог данных области —
    `--user-data-dir=…\\p-brain2\\electron` — и уезжали в другую репу."""
    parsed = desktop.parse_desktop_cmd(REAL_CMD)
    assert "minimax-areas" not in parsed["workspace"]
    assert parsed["workspace"].startswith("D:")


def test_a_foreign_command_line_has_no_area() -> None:
    parsed = desktop.parse_desktop_cmd('"C:\\other\\app.exe" --flag')
    assert parsed["area"] == ""
    assert parsed["slug"] == ""


# ─────────────────────────────────────────────────────────────── живые десктопы

def test_live_desktops_collect_pids_and_memory() -> None:
    procs = [
        {"pid": 10, "name": "MiniMax Code.exe", "cmd": REAL_CMD, "ram": 100},
        {"pid": 11, "name": "MiniMax Code.exe",
         "cmd": '--user-data-dir="C:\\u\\.minimax-areas\\p-brain2\\electron"',
         "ram": 50},
        {"pid": 12, "name": "node.exe", "cmd": "node server.js", "ram": 900},
    ]
    desks = desktop.live_desktops(procs)
    assert len(desks) == 1
    assert desks[0]["area"] == "p-brain2"
    assert sorted(desks[0]["pids"]) == [10, 11]
    assert desks[0]["ram_mb"] == 150


# ───────────────────────────────────────────────────────────── список областей

def test_discovery_finds_areas_outside_the_registry() -> None:
    """⚠️ Перехват без настройки: область, которой нет в реестре, — видна."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-brain2", slug="brain2")
        _make_area(root, "area1")
        core = FakeCore(root, areas=[{
            "slug": "brain2", "title": "Правлящий", "folder": "D:\\repo",
            "karman": "brain_matrica", "dir": str(root / "p-brain2"),
        }])
        mods = {"core": core, "sessionwatch": FakeWatcher()}
        snap = desktop.discover(mods, with_sessions=False)
        keys = [item["key"] for item in snap["areas"]]
        assert "p-brain2" in keys and "area1" in keys
        by_key = {item["key"]: item for item in snap["areas"]}
        assert by_key["p-brain2"]["registered"] is True
        assert by_key["area1"]["registered"] is False
        assert snap["source"]


def test_area_record_accepts_slug_and_directory_name() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-brain2")
        core = FakeCore(root, areas=[{
            "slug": "brain2", "title": "Правлящий", "folder": "D:\\repo",
            "karman": "brain_matrica", "dir": str(root / "p-brain2"),
        }])
        mods = {"core": core, "sessionwatch": FakeWatcher()}
        assert desktop.area_record(mods, "p-brain2")["key"] == "p-brain2"
        assert desktop.area_record(mods, "brain2")["key"] == "p-brain2"
        try:
            desktop.area_record(mods, "нет-такой")
        except ValueError as exc:
            assert "нет такой области" in str(exc)
        else:  # pragma: no cover — отказ обязателен
            raise AssertionError("область не найдена — отказа не было")


# ─────────────────────────────────────────────────────────── команда в сессию

def test_send_uses_the_watcher_as_the_owner_command() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-brain2")
        core = FakeCore(root, areas=[{
            "slug": "brain2", "title": "Правлящий", "folder": "D:\\repo",
            "karman": "brain_matrica", "dir": str(root / "p-brain2"),
        }])
        watcher = FakeWatcher(sessions=[{"session_id": "mvs_1", "title": "t"}])
        mods = {"core": core, "sessionwatch": watcher}
        res = desktop.send_command(mods, "p-brain2", "mvs_1", "Продолжай: ...")
        assert res["ok"] is True
        assert len(watcher.calls) == 1
        call = watcher.calls[0]
        assert call["text"] == "Продолжай: ..."
        # ⚠️ Команда владельца: запрет «это сессия Управляющего» снят.
        assert call["force"] is True
        assert call["force_closed"] is False


def test_send_refuses_with_a_reason() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-brain2")
        core = FakeCore(root, areas=[{
            "slug": "brain2", "title": "", "folder": "D:\\repo",
            "karman": "b", "dir": str(root / "p-brain2"),
        }])
        mods = {"core": core,
                "sessionwatch": FakeWatcher(sessions=[{"session_id": "mvs_1"}])}
        empty = desktop.send_command(mods, "p-brain2", "mvs_1", "   ")
        assert empty["ok"] is False and "пустое" in empty["why"]
        missing = desktop.send_command(mods, "p-brain2", "mvs_нет", "давай")
        assert missing["ok"] is False and "не найдена" in missing["why"]


def test_the_reason_is_short_and_the_detail_is_kept_separately() -> None:
    """⚠️ Отказ сторожа приносит сводку сессии (километр текста) — в окно
    идёт короткая причина, подробность — отдельно."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-brain2")
        core = FakeCore(root, areas=[{
            "slug": "brain2", "title": "", "folder": "D:\\repo",
            "karman": "b", "dir": str(root / "p-brain2"),
        }])
        long_reason = "сессия уже закрыта — " + ("подробности " * 60)
        watcher = FakeWatcher(sessions=[{"session_id": "mvs_1"}],
                               result={"ok": False, "why": long_reason})
        mods = {"core": core, "sessionwatch": watcher}
        res = desktop.send_command(mods, "p-brain2", "mvs_1", "давай", wait=0)
        assert res["ok"] is False
        assert len(res["why"]) <= 200
        assert res["detail"]


# ──────────────────────────────────────────────────────────── смена аккаунта

def test_account_switch_calls_the_single_switch_implementation() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-kultura")
        core = FakeCore(root, areas=[{
            "slug": "kultura", "title": "Культура", "folder": "D:\\repo",
            "karman": "KulturaMalmyzh", "dir": str(root / "p-kultura"),
        }])
        switch = FakeSwitch()
        mods = {"core": core, "switch": switch}
        res = desktop.switch_account(mods, "p-kultura")
        assert res["ok"] is True
        assert len(switch.calls) == 1
        call = switch.calls[0]
        assert call["area"] == "p-kultura"
        # ⚠️ Токен берётся **сразу** (--apply) и КАРМАНу сообщается об
        # активации (--note) — ровно как у Мозга.
        assert call["apply"] is True
        assert call["note"] is True


def test_account_switch_refuses_when_the_switcher_is_absent() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        core = FakeCore(root, areas=[])
        res = desktop.switch_account({"core": core}, "p-kultura")
        assert res["ok"] is False
        assert "переключатель" in res["why"]


# ──────────────────────────────────────────────────────────────── история

def test_history_is_read_from_the_runtime_only() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-brain2")
        payload = json.dumps({"msg_content": "привет"}, ensure_ascii=False)
        core = FakeCore(root, areas=[{
            "slug": "brain2", "title": "", "folder": "D:\\repo",
            "karman": "b", "dir": str(root / "p-brain2"),
        }], rows=[("user", 111, payload)])
        watcher = FakeWatcher(sessions=[{"session_id": "mvs_1", "title": "Ниточка"}])
        mods = {"core": core, "sessionwatch": watcher}
        res = desktop.read_messages(mods, "p-brain2", "mvs_1")
        assert res["session_id"] == "mvs_1"
        assert res["messages"] == [{"role": "user", "at": 111, "text": "привет"}]
        missing = desktop.read_messages(mods, "p-brain2", "mvs_нет")
        assert "не найдена" in missing["error"]


# ──────────────────────────────────────────────── поиск десктопов (живой случай 05.12)

def _reset_scan() -> None:
    """Сбросить кэш фонового поиска десктопов."""
    desktop._SCAN_CACHE.update({"ts": 0.0, "procs": [], "ok": False, "why": "",
                                "took_ms": 0, "scanning": False})


def _wait_scan(timeout: float = 15.0) -> dict:
    """Дождаться фонового запроса процессов и отдать его ответ."""
    deadline = time.time() + timeout
    while True:
        snap = desktop.scan_desktops()
        if not snap["scanning"]:
            return snap
        if time.time() > deadline:
            return snap
        time.sleep(0.05)


def test_the_scan_failure_is_not_silent(monkeypatch) -> None:
    """⚠️ Живой случай 05.12: запрос процессов не удался — и десктопы «исчезли»
    **молча**: владелец видел «открытых десктопов нет», хотя окно было на
    экране. Теперь причина видна в ответе."""
    _reset_scan()
    monkeypatch.setattr(machine, "processes_by_name",
                        lambda names, timeout=20: ([], "PowerShell не ответил"))
    snap = _wait_scan()
    assert snap["ok"] is False
    assert "PowerShell" in snap["why"]
    assert snap["procs"] == []


def test_a_failed_scan_keeps_the_last_good_list(monkeypatch) -> None:
    """⚠️ Десктоп мог и не закрыться: неудачный запрос **не выбрасывает**
    прошлый список — он помечается устаревшим."""
    _reset_scan()
    monkeypatch.setattr(machine, "processes_by_name",
                        lambda names, timeout=20: (
                            [{"pid": 10, "name": "MiniMax Code.exe",
                              "cmd": REAL_CMD, "ram": 100}], ""))
    good = _wait_scan()
    assert good["ok"] is True and len(good["procs"]) == 1

    monkeypatch.setattr(machine, "processes_by_name",
                        lambda names, timeout=20: ([], "PowerShell не ответил"))
    desktop._SCAN_CACHE["ts"] = 0.0        # освежаем кэш — пойдёт новый запрос
    bad = _wait_scan()
    assert bad["ok"] is False
    assert bad["stale"] is True
    assert len(bad["procs"]) == 1           # прошлый список на месте


def test_a_desktop_outside_the_areas_folder_is_still_visible() -> None:
    """⚠️ Живой случай 05.12: десктоп, открытый **вне** `.minimax-areas`, терялся
    — а владелец видел «открытых десктопов нет»."""
    procs = [{"pid": 10, "name": "MiniMax Code.exe", "ram": 100,
              "cmd": '"C:\\Program Files\\MiniMax Code\\MiniMax Code.exe" '
                     '--user-data-dir="C:\\Users\\valstan\\AppData\\Roaming\\MiniMax Code"'}]
    desks = desktop.live_desktops(procs)
    assert len(desks) == 1
    assert desks[0]["area"] == ""
    assert desks[0]["known_area"] is False
    assert desks[0]["pids"] == [10]


def test_the_helper_process_joins_its_desktop() -> None:
    """⚠️ Помощники MiniMax Code (`--input-type=module`) запускаются без
    `--user-data-dir` ⇒ по каталогу данных они не относятся ни к одному
    десктопу. Привязываем их по родителю (главному процессу)."""
    procs = [
        {"pid": 100, "name": "MiniMax Code.exe", "cmd": REAL_CMD, "ram": 50},
        {"pid": 101, "name": "MiniMax Code.exe", "ppid": 100, "ram": 10,
         "cmd": '"C:\\MiniMax Code.exe" --input-type=module --eval "..."'},
    ]
    desks = desktop.live_desktops(procs)
    assert len(desks) == 1
    assert sorted(desks[0]["pids"]) == [100, 101]
    assert desks[0]["ram_mb"] == 60


# ─────────────────────────────────────────────── бесшовная смена входа

def _switch_mods(root: Path, switch) -> dict:
    core = FakeCore(root, areas=[{
        "slug": "kultura", "title": "Культура", "folder": "D:\\repo",
        "karman": "KulturaMalmyzh", "dir": str(root / "p-kultura"),
    }])
    return {"core": core, "switch": switch}


def test_the_switch_keeps_the_login_epoch_so_the_desktop_continues() -> None:
    """⚠️ Бесшовность: эпоха входа **не меняется** ⇒ уже открытый десктоп
    подхватывает новый вход на следующем запросе, перезапуск окна не нужен."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-kultura")
        switch = FakeSwitch(code=0, epoch="epoch-1")
        res = desktop.switch_account(_switch_mods(root, switch), "p-kultura")
        assert res["ok"] is True
        assert res["seamless"] is True
        assert res["restart_needed"] is False


def test_a_changed_login_epoch_is_reported_as_not_seamless() -> None:
    """⚠️ Смена эпохи = смена входа для приложения: десктоп оборвёт идущий ход
    (50112). Программа обязана это **заметить** и сказать честно."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-kultura")
        switch = FakeSwitch(code=0, epoch="epoch-1", new_epoch=True)
        res = desktop.switch_account(_switch_mods(root, switch), "p-kultura")
        assert res["seamless"] is False


def test_the_pool_failure_falls_back_to_the_local_rotation() -> None:
    """⚠️ Живой случай 05.12: пул КАРМАНА недоступен (нет адреса или токена) —
    и работа встала. Своя ротация (аккаунт из области, где владелец не
    работает) — последний довод, но он спасает работу."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-kultura")
        switch = FakeSwitch(code=1, epoch="epoch-1",
                            rotate=(True, "аккаунт взят из p-kompik"))
        res = desktop.switch_account(_switch_mods(root, switch), "p-kultura")
        assert res["ok"] is True
        assert res["source"] == "своя ротация"
        assert len(switch.rotations) == 1


def test_the_account_state_is_read_from_the_disk_only() -> None:
    """⚠️ Снимок смотрит окно по таймеру — панель вендора в нём звать нельзя
    (сеть и секунды). Вход читаем по локальным файлам."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        _make_area(root, "p-kultura")
        facts = desktop.account_facts({"switch": FakeSwitch()}, root / "p-kultura")
        assert facts["known"] is True
        assert facts["has_token"] is True
        assert facts["app_status"] == "authenticated"
        assert facts["epoch"] is True
        assert facts["email"] == "owner@example.com"
        assert facts["stub_refresh"] is True
