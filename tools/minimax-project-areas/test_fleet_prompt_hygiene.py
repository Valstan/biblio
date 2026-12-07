# -*- coding: utf-8 -*-
"""Приёмка: гигиена круга флота — пять дефектов живой машины 05.12 (промт #1369).

Что проверяем (дефекты — из разбора живой машины 05.12; все — в коде круга и
программы, не в чужих репозиториях):

- **(1) Новое задание по обслуживанию создаёт НОВУЮ запись.** Правило пары
  КАРМАНА (`lib/prompts/pairing.ts`): заголовки делят ≥2 общих слова по стему,
  запись свежая (окно 3 часа) ⇒ текст **сливается** в прежнюю запись, новая не
  создаётся, id остаётся прежним ⇒ воркер считает задание сделанным ⇒ проект
  молча не получает работу. Здесь — своя копия этого правила в «сервисе»-
  подделке: круг обязан (а) архивировать прежнюю запись, (б) дать уникальный
  заголовок, (в) трактовать `merged=true` как **отказ**.
- **(2) Выполненный промт архивирует сам круг.** Токен раздела у программы
  есть (`~/.brain_matrica/secrets.env`, `PROMPTS_TOKEN_<Раздел>`) — прежде он
  брался только из каталога ключей полосы, которого на машине нет ⇒ запись
  навсегда оставалась в корзине (живой случай: 25 выполненных записей).
- **(3) Полоса освобождается после падения хода.** Сессия мертва (статус
  error/архив) ⇒ снять `cur`, `dead_turn`, `inflight` и вернуть промт в
  очередь. Сторож сессий — страховка, а не единственный выход (живой случай:
  полоса memory стояла 4,5 часа, проект молчал).
- **(4) Мост окна проверяется.** Очередь заданий читает мост окна
  (`minigen_bridge.py` **без** `--daemon`); окно может жить без моста ⇒
  вкладки не берутся. Вместо «окна нет?» — правдивая причина.
- **(5) Причина программы не затирается.** Программа пишет в задание «в
  области X уже идёт нитка — вторую не поднимаем»; круг переписывал это на
  своё ⇒ разбор в журнале бесполезен.

⚠️ Проверка идёт по **настоящему коду** (`carousel/fleet_karman.py`,
`carousel/fleet_carousel.py`, `carousel/fleet_launch.py`,
`carousel/matrica-night-carousel.py` из репозитория); сеть, КАРМАН, очередь
программы и процессы подменены. Живая машина не должна узнать про пробу ⇒
журнал, состояние и файлы очереди — во временном каталоге.

Запуск: python tools/minimax-project-areas/test_fleet_prompt_hygiene.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import re
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
#: Каталог модулей круга. Перекрывается переменной окружения — так приёмка
#: проверяет и **непочиненную** копию кода (см. `--broken`).
CAROUSEL = pathlib.Path(os.environ.get("FLEET_CAROUSEL_DIR") or (HERE / "carousel"))

#: Номер промта из живого случая (полоса memory, 05.12).
PROMPT_ID = 486
#: Фиксированный «сейчас» ⇒ проверка детерминирована.
NOW = 1796148000.0


def load(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ─────────────────────────────────────── «сервис» КАРМАНА (правило пары)

def _stem(word: str) -> str:
    """Стем слова — как у сервиса (`pairing.ts`): обрезаем до пяти букв."""
    return word[:5] if len(word) > 5 else word


def _title_words(title: str) -> set:
    """Значимые слова заголовка — как у сервиса: длиннее трёх букв, со стемом."""
    words = re.sub(r"[^\w]+", " ", str(title or "").lower(), flags=re.UNICODE).split()
    return {_stem(w) for w in words if len(w) > 3}


def title_overlap(a: str, b: str) -> int:
    """Сколько общих слов по стему в двух заголовках (правило пары)."""
    wa, wb = _title_words(a), _title_words(b)
    return len(wa & wb)


class FakeKarman:
    """Канал КАРМАНА — с правилом пары из `pairing.ts`.

    Живые записи раздела; публикация **сливается** в прежнюю запись, если
    заголовки делят ≥2 общих слова по стему (окно 3 часа — тут не важно,
    записей свежих).
    """

    def __init__(self) -> None:
        self.records: list[dict] = []
        self.calls: list[tuple] = []
        self.next_id = 1250
        #: Архив проходит? (нет — токена раздела нет)
        self.archive_ok = True

    # ── чтение
    def read_section(self, section: str, archived: bool = False):
        out = {"prompts": [dict(r) for r in self.records
                           if r["project"] == section and r["archived"] == archived]}
        return out, ""

    # ── публикация (с правилом пары)
    def publish(self, section: str, title: str, body: str) -> dict:
        self.calls.append(("publish", section, title))
        for rec in self.records:
            if rec["project"] != section or rec["archived"]:
                continue
            if title_overlap(title, rec["title"]) >= 2:
                self.calls.append(("merged", rec["id"]))
                return {"id": rec["id"], "merged": True, "error": ""}
        self.next_id += 1
        rec = {"id": self.next_id, "project": section, "title": title,
               "body": body, "archived": False}
        self.records.append(rec)
        self.calls.append(("created", rec["id"]))
        return {"id": rec["id"], "merged": False, "error": ""}

    # ── архив
    def archive_prompt(self, section: str, prompt_id: int) -> tuple:
        self.calls.append(("archive", section, int(prompt_id)))
        if not self.archive_ok:
            return False, "токена раздела PROMPTS_TOKEN_TRENER нет"
        for rec in self.records:
            if rec["id"] == int(prompt_id) and rec["project"] == section:
                rec["archived"] = True
                return True, ""
        return False, "промта в разделе нет"

    def maintenance_title(self, section: str, seq: int = 0, now: float = 0.0) -> str:
        stamp = time.strftime("%Y-%m-%d", time.localtime(now or time.time()))
        return ("Обслуживание проекта %s: безопасный рефакторинг без деградации "
                "функций (выпуск %s, №%d)" % (section, stamp, int(seq or 0)))

    def maintenance_prompt(self, section: str, title: str, repo: str, clone: str,
                           base_branch: str) -> tuple:
        return title, ("# Безопасное обслуживание проекта «%s»\n\n**Репозиторий:** %s\n"
                       % (section, repo))


# ─────────────────────────────────────────────────────────── (1) слияние

def check_1_new_record_and_merged_is_a_refusal(tmp: pathlib.Path) -> tuple:
    """Новое задание ⇒ новая запись; `merged=true` ⇒ отказ, а не «выдано»."""
    fc = load("fc_hygiene", CAROUSEL / "fleet_carousel.py")
    fc.LOCAL = tmp
    fake = FakeKarman()
    fc.karman_mod = fake
    registry = {"cap": 6, "projects": [{"section": "trener", "area": "trener",
                                        "repo": "Valstan/trener"}]}
    old_title = ("Обслуживание проекта trener: безопасный рефакторинг без "
                 "деградации функций")
    # Воркер прежнюю запись уже сделал ⇒ незакрытой работы нет.
    (tmp / "fleet-carousel-trener-state.json").write_text(
        json.dumps({"lanes": {"trener": {"done": [1250]}}}), encoding="utf-8")
    problems = []

    # 1а. Прежняя запись жива, а архив не проходит (токена раздела нет) ⇒
    #     публикация сливается ⇒ круг обязан **отказать**, а не выдать задание.
    fake.archive_ok = False
    fake.records = [{"id": 1250, "project": "trener", "archived": False,
                     "title": old_title, "body": ""}]
    basket = {"trener": {"prompts": [{"id": 1250, "title": old_title,
                                      "createdAt": "2026-12-05T16:10:00"}]}}
    st = {"workers": {}, "maintenance": {}, "rounds": 0}
    published = fc.fill_maintenance(registry, basket, st, NOW)
    if published != 0:
        problems.append("слив засчитан как публикация: %d" % published)
    if (st.get("maintenance") or {}).get("trener"):
        problems.append("слив помечен как сделанный выпуск: %s"
                        % (st.get("maintenance") or {}).get("trener"))
    if not any(c[0] == "merged" for c in fake.calls):
        problems.append("подделка не сработала: публикация не слилась")
    if not any(c[0] == "archive" for c in fake.calls):
        problems.append("прежняя запись не архивирована перед публикацией")

    # 1б. Архив проходит ⇒ публикация создаёт НОВУЮ запись.
    fake.calls.clear()
    fake.archive_ok = True
    fake.records = [{"id": 1250, "project": "trener", "archived": False,
                     "title": old_title, "body": ""}]
    basket = {"trener": {"prompts": [{"id": 1250, "title": old_title,
                                      "createdAt": "2026-12-05T16:10:00"}]}}
    st = {"workers": {}, "maintenance": {}, "rounds": 0}
    published = fc.fill_maintenance(registry, basket, st, NOW)
    if published != 1:
        problems.append("после архива публикация не создана: %d" % published)
    created = [c for c in fake.calls if c[0] == "created"]
    merged = [c for c in fake.calls if c[0] == "merged"]
    if merged:
        problems.append("публикация снова слилась: %s" % merged)
    if not created or created[0][1] == 1250:
        problems.append("новая запись не создана (id прежний): %s" % created)
    rec = (st.get("maintenance") or {}).get("trener") or {}
    if int(rec.get("prompt_id") or 0) != (created[0][1] if created else 0):
        problems.append("в состоянии не новая запись: %s" % rec)
    # Прежняя запись — в архиве, новая — живая.
    if not fake.records[0]["archived"]:
        problems.append("прежняя запись не архивирована")
    if fake.records[-1]["archived"]:
        problems.append("новая запись ушла в архив")

    # 1в. Порядок: сначала архив, потом публикация.
    order = [c[0] for c in fake.calls if c[0] in ("archive", "publish", "created")]
    if order and order[0] != "archive":
        problems.append("публикация пошла раньше архива: %s" % order)

    # 1г. Заголовок выпуска уникален (дата и номер выпуска).
    t1 = fake.maintenance_title("trener", 1, NOW)
    t2 = fake.maintenance_title("trener", 2, NOW)
    if t1 == t2:
        problems.append("заголовок выпуска не уникален: %s" % t1)
    return (not problems), "; ".join(problems)


def check_1_merged_flag_is_read(tmp: pathlib.Path) -> tuple:
    """`publish` читает поле `merged` из ответа сервиса."""
    fk = load("fk_hygiene", CAROUSEL / "fleet_karman.py")
    problems = []
    fk._request = lambda method, path, body=None: ({"id": 1250, "merged": True}, "")
    res = fk.publish("trener", "Обслуживание", "текст")
    if not res.get("merged"):
        problems.append("merged не прочитан: %s" % res)
    if int(res.get("id") or 0) != 1250:
        problems.append("id прежней записи потерян: %s" % res)
    fk._request = lambda method, path, body=None: ({"id": 1251, "merged": False}, "")
    res = fk.publish("trener", "Обслуживание", "текст")
    if res.get("merged"):
        problems.append("merged выдуман: %s" % res)
    if int(res.get("id") or 0) != 1251:
        problems.append("id новой записи не прочитан: %s" % res)
    # Секрет имени раздела — по правилу сервиса.
    if fk.section_secret_name("vMalmyzhe") != "PROMPTS_TOKEN_VMALMYZHE":
        problems.append("имя секрета раздела не по правилу: %s"
                        % fk.section_secret_name("vMalmyzhe"))
    return (not problems), "; ".join(problems)


# ─────────────────────────────────────────────────── (2) архив выполненного

def check_2_worker_archives_the_done_prompt(tmp: pathlib.Path) -> tuple:
    """Токен раздела берётся из файла секретов Мозга ⇒ архив проходит."""
    car = load("car_hygiene", CAROUSEL / "matrica-night-carousel.py")
    car.LOCAL = tmp
    car.LOG = tmp / "carousel.log"
    car.PROJECT = "trener"
    problems = []
    # Каталог ключей полосы — пустой (как на живой машине).
    car.KEYS = tmp / "fleet-keys" / "trener"
    car.KEYS.mkdir(parents=True, exist_ok=True)
    secrets = tmp / "secrets.env"
    secrets.write_text("PROMPTS_URL=http://karman.invalid\n"
                       "PROMPTS_TOKEN_TRENER=secret-trener\n", encoding="utf-8")
    car.MACHINE_SECRETS = secrets

    token, base, source = car.section_credentials()
    if token != "secret-trener":
        problems.append("токен раздела не найден: %r (%s)" % (token, source))
    if base != "http://karman.invalid":
        problems.append("адрес сервиса не найден: %r" % base)

    # Архив: запрос уходит в `/api/prompts/section` с токеном раздела.
    seen = {}

    class _Resp:
        status = 200

        def read(self):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class _Opener:
        def open(self, req, timeout=None):
            seen["url"] = req.full_url
            seen["auth"] = req.get_header("Authorization")
            seen["body"] = req.data.decode("utf-8") if req.data else ""
            return _Resp()

    car._opener = lambda: _Opener()
    ok = car.karman_archive(1250)
    if not ok:
        problems.append("архив не прошёл")
    if "/api/prompts/section" not in seen.get("url", ""):
        problems.append("архив ушёл не в канал раздела: %s" % seen.get("url"))
    if "secret-trener" not in (seen.get("auth") or ""):
        problems.append("архив ушёл не с токеном раздела")
    body = json.loads(seen.get("body") or "{}")
    if body.get("project") != "trener" or int(body.get("id") or 0) != 1250:
        problems.append("тело архива неверное: %s" % seen.get("body"))
    if body.get("archived") is not True:
        problems.append("архив не помечен: %s" % seen.get("body"))

    # Без токена — честная причина в журнале, а не молчание.
    car.KEYS = tmp / "empty-keys"
    car.KEYS.mkdir(parents=True, exist_ok=True)
    car.MACHINE_SECRETS = tmp / "нет-секретов.env"
    (tmp / "carousel.log").write_text("", encoding="utf-8")
    ok = car.karman_archive(1250)
    text = (tmp / "carousel.log").read_text(encoding="utf-8")
    if ok:
        problems.append("архив прошёл без токена раздела")
    if "токена раздела" not in text:
        problems.append("в журнале нет честной причины: %s" % text[-200:])
    return (not problems), "; ".join(problems)


# ────────────────────────────────────────────── (3) полоса на мёртвой сессии

class _FakeCon:
    def execute(self, *a, **k):
        return []

    def close(self):
        return None


def check_3_dead_session_frees_the_lane(tmp: pathlib.Path) -> tuple:
    """Сессия мертва ⇒ полоса освобождена, промт вернулся в очередь."""
    car = load("car_hygiene3", CAROUSEL / "matrica-night-carousel.py")
    car.LOCAL = tmp
    car.LOG = tmp / "carousel.log"
    problems = []
    lane = {"n": 1, "slug": "memory", "title": "memory", "folder": str(tmp),
            "queue": []}
    car.LANES = [lane]
    ls = {"n": 1, "slug": "memory", "title": "memory", "queue": [], "done": [],
          "failed": [], "tries": {}, "pending": PROMPT_ID,
          "pending_since": NOW - 900, "not_before": 0,
          "cur": {"sid": "mvs_dead", "prompt_id": PROMPT_ID, "phase": "run",
                  "since": NOW - 900, "turn_at_close": ""},
          "dead_turn": ""}
    st = {"lanes": {"memory": ls}, "reserve": [],
          "inflight": {str(PROMPT_ID): "memory"}}
    snap = {"status": "busy", "sessions": [
        {"session_id": "mvs_dead", "title": "memory — промт #%d" % PROMPT_ID,
         "status": "error", "archived": False, "kind": "conversation",
         "workspace_dir": str(tmp)}]}
    car.core.connect = lambda path: _FakeCon()
    car.sw.last_turn = lambda con, sid: {"status": "failed", "turn_id": "t1",
                                          "completed_at_ms": int(NOW) - 60}
    car.sw.last_message = lambda con, sid, final_only=False: {"text": ""}
    car.balance_refusal = lambda lane_, sid: ""

    state = car.handle_lane(lane, ls, snap, NOW, st)
    if state != "free":
        problems.append("полоса не освободилась: %s" % state)
    if ls.get("cur") is not None:
        problems.append("cur не снят: %s" % ls.get("cur"))
    if ls.get("dead_turn"):
        problems.append("dead_turn не снят: %s" % ls.get("dead_turn"))
    if str(PROMPT_ID) in (st.get("inflight") or {}):
        problems.append("промт остался «в работе»: %s" % st.get("inflight"))
    if PROMPT_ID not in [int(x) for x in (ls.get("queue") or [])]:
        problems.append("промт не вернулся в очередь: %s" % (ls.get("queue") or []))
    text = (tmp / "carousel.log").read_text(encoding="utf-8")
    if "мертва" not in text:
        problems.append("в журнале нет записи о мёртвой сессии: %s" % text[-200:])

    # Живая сессия — полоса ждёт сторожа (старое поведение не сломано).
    ls2 = dict(ls)
    ls2["cur"] = {"sid": "mvs_live", "prompt_id": PROMPT_ID, "phase": "run",
                  "since": NOW - 900, "turn_at_close": ""}
    ls2["queue"] = []
    st2 = {"lanes": {"memory": ls2}, "reserve": [],
           "inflight": {str(PROMPT_ID): "memory"}}
    snap2 = {"status": "busy", "sessions": [
        {"session_id": "mvs_live", "title": "memory — промт #%d" % PROMPT_ID,
         "status": "started", "archived": False, "kind": "conversation",
         "workspace_dir": str(tmp)}]}
    state = car.handle_lane(lane, ls2, snap2, NOW, st2)
    if state != "busy":
        problems.append("живая сессия: полоса освободилась без сторожа: %s" % state)
    if not ls2.get("dead_turn"):
        problems.append("живая сессия: dead_turn не помечен")
    return (not problems), "; ".join(problems)


# ──────────────────────────────────────────────────── (4) мост окна программы

def check_4_window_bridge_is_detected(tmp: pathlib.Path) -> tuple:
    """Мост окна проверяется; «окна нет?» — не причина."""
    fl = load("fl_hygiene", CAROUSEL / "fleet_launch.py")
    fl.TASKS_FILE = tmp / "agent-tasks.json"
    fl.LOCK_FILE = tmp / "agent-tasks.lock"
    problems = []
    # Только фоновый демон ⇒ мост окна мёртв (очередь читает окно).
    fl._bridge_processes = lambda: [{"pid": 11, "cmd": "python minigen_bridge.py --daemon"}]
    fl._BRIDGE_CACHE = {"at": 0.0, "alive": False}
    if fl.window_bridge_alive():
        problems.append("мост окна объявлен живым при одном демоне")
    reason = fl.not_taken_reason("trener")
    if "мост окна" not in reason:
        problems.append("причина не называет мост: %s" % reason)
    if "окна нет?" in reason:
        problems.append("причина осталась догадкой «окна нет?»")
    if "minigen_bridge.py" not in reason:
        problems.append("причина не называет процесс моста: %s" % reason)
    if "не взяла" not in reason:
        # ⚠️ Контракт соседней приёмки (`test_agent_task_queue.py`): в причине
        #    брошенного задания должно быть «не взяла» — по этому видно, что
        #    нитка не поднята. Причина моста — **добавка**, а не замена.
        problems.append("причина потеряла «не взяла»: %s" % reason)
    # Мост окна есть ⇒ причина другая (и тоже без «окна нет?»).
    fl._bridge_processes = lambda: [{"pid": 12, "cmd": "python minigen_bridge.py"}]
    fl._BRIDGE_CACHE = {"at": 0.0, "alive": False}
    if not fl.window_bridge_alive():
        problems.append("мост окна не найден при живом процессе окна")
    reason = fl.not_taken_reason("trener")
    if "окна нет?" in reason:
        problems.append("причина при живом мосте осталась «окна нет?»")
    return (not problems), "; ".join(problems)


# ───────────────────────────────────────────── (5) причина программы не затирается

def check_5_program_reason_is_kept(tmp: pathlib.Path) -> tuple:
    """Причина программы остаётся в статусе задания."""
    fl = load("fl_hygiene5", CAROUSEL / "fleet_launch.py")
    fl.TASKS_FILE = tmp / "agent-tasks.json"
    fl.LOCK_FILE = tmp / "agent-tasks.lock"
    problems = []
    reported = []
    fl.core = lambda: type("C", (), {"report": staticmethod(
        lambda level, kind, text, area="", source="": reported.append(text))})()
    fl.window_bridge_alive = lambda: True

    # Программа написала причину и упала ⇒ круг её не затирает.
    fl.enqueue = lambda *a, **k: {"id": "t-1"}
    fl.status_of = lambda task_id: fl.STATUS_FAILED
    fl.task_of = lambda task_id: {"id": task_id, "status": fl.STATUS_FAILED,
                                   "error": "в области trener уже идёт нитка — "
                                            "вторую не поднимаем"}
    res = fl.raise_tab("trener", "D:/trener", "заголовок", "текст", wait=0.01)
    if "уже идёт нитка" not in str(res.get("error") or ""):
        problems.append("причина программы потеряна: %s" % res)

    # Программа не взяла задание, но причину уже написала ⇒ круг её не затирает.
    fl.status_of = lambda task_id: fl.STATUS_PENDING
    fl.task_of = lambda task_id: {"id": task_id, "status": fl.STATUS_PENDING,
                                   "error": "в области trener уже идёт нитка — "
                                            "вторую не поднимаем"}
    fl.fail_task = lambda task_id, error, keep_reason=True: calls.append(error)
    calls = []
    res = fl.raise_tab("trener", "D:/trener", "заголовок", "текст", wait=0.01)
    if "уже идёт нитка" not in str(res.get("error") or ""):
        problems.append("причина программы заменена кругом: %s" % res)
    if not calls or "уже идёт нитка" not in calls[0]:
        problems.append("в статус задания записана чужая причина: %s" % calls)
    if not reported:
        problems.append("предупреждение не дошло до панели")
    return (not problems), "; ".join(problems)


def check_5_fail_task_keeps_reason(tmp: pathlib.Path) -> tuple:
    """`fail_task` не затирает причину, которую написала программа."""
    fl = load("fl_hygiene5b", CAROUSEL / "fleet_launch.py")
    fl.TASKS_FILE = tmp / "agent-tasks.json"
    fl.LOCK_FILE = tmp / "agent-tasks.lock"
    problems = []
    fl.save_tasks([{"id": "t-1", "status": fl.STATUS_CLAIMED,
                    "error": "в области trener уже идёт нитка — вторую не поднимаем"}])
    ok = fl.fail_task("t-1", "программа «МиниГен» не взяла задание (окна нет?)")
    if not ok:
        problems.append("задание не помечено ошибкой")
    item = fl.task_of("t-1")
    if "уже идёт нитка" not in str(item.get("error") or ""):
        problems.append("причина программы затёрта: %s" % item.get("error"))
    return (not problems), "; ".join(problems)


CHECKS = [
    ("(1) новое задание создаёт новую запись, merged — отказ",
     check_1_new_record_and_merged_is_a_refusal),
    ("(1) поле merged читается из ответа сервиса", check_1_merged_flag_is_read),
    ("(2) воркер архивирует выполненный промт (токен раздела)",
     check_2_worker_archives_the_done_prompt),
    ("(3) полоса освобождается после падения хода",
     check_3_dead_session_frees_the_lane),
    ("(4) мост окна проверяется, причина правдивая", check_4_window_bridge_is_detected),
    ("(5) причина программы не затирается кругом", check_5_program_reason_is_kept),
    ("(5) fail_task сохраняет причину программы", check_5_fail_task_keeps_reason),
]


# ──────────────────────────────────────── приёмка падает на непочиненном коде

#: (что откатываем, файл, что заменить, на что, какая проверка должна упасть).
BREAKS = [
    ("слив не проверяется (merged игнорируется)",
     "fleet_carousel.py",
     """        if res.get("merged"):
            log("ФЛОТ: обслуживание %s НЕ опубликовано — КАРМАН слил текст в прежнюю "
                "запись #%s (merged=true: новая запись не создана, id прежний ⇒ "
                "задание не выдано). Причина: прежняя запись не архивирована"
                % (section, res.get("id") or "—"))
            continue
""",
     """        res.pop("merged", None)
""",
     "(1) новое задание создаёт новую запись"),
    ("прежняя запись не архивируется",
     "fleet_carousel.py",
     """        archive_previous(basket, section)
""",
     """        pass
""",
     "(1) новое задание создаёт новую запись"),
    ("токен раздела берётся только из каталога ключей полосы",
     "matrica-night-carousel.py",
     """    if not token or not base:
        sec = _machine_secrets()
        token = token or str(sec.get(section_secret_name(PROJECT)) or "")
        base = base or str(sec.get("PROMPTS_URL") or "")
        source = "machine"
""",
     """    if not token or not base:
        pass
""",
     "(2) воркер архивирует выполненный промт"),
    ("мёртвая сессия не освобождает полосу",
     "matrica-night-carousel.py",
     """        if _session_dead(sess):
            log("ПОЛОСА %d: сессия %s мертва (статус %s%s) — полосу освобождаю сам, "
                "промт #%d возвращается в очередь (ждать сторожа сессий не будем)"
                % (lane["n"], str(cur.get("sid"))[:12],
                   str(sess.get("status") or "—"),
                   ", архив" if sess.get("archived") else "",
                   int(cur.get("prompt_id") or 0)))
            free_dead_lane(lane, ls, cur, st)
            return "free"
""",
     """        if False:
            pass
""",
     "(3) полоса освобождается после падения хода"),
    ("«окна нет?» вместо правдивой причины",
     "fleet_launch.py",
     """    where = (" в области %s" % area) if area else ""
    if not window_bridge_alive():
        return ("программа «МиниГен» не взяла задание%s: мост окна не запущен "
                "(процесс %s без --daemon не найден) — очередь заданий никто не "
                "читает; починку окна делает владелец (перезапуск «МиниГена»)"
                % (where, BRIDGE_MARK))
    return ("программа «МиниГен» не взяла задание%s (мост окна жив, но задание не "
            "прочитано — причина у программы)" % where)
""",
     """    return "программа «МиниГен» не взяла задание (окна нет?)"
""",
     "(4) мост окна проверяется"),
    ("причина программы затирается",
     "fleet_launch.py",
     """            existing = str(item.get("error") or "").strip()
            item["error"] = existing if (keep_reason and existing) else str(error or "")
""",
     """            item["error"] = str(error or "")
""",
     "(5) fail_task сохраняет причину программы"),
]


def check_broken_copies() -> tuple:
    """Каждый дефект должен быть **пойман** приёмкой (правка кода — назад)."""
    import shutil
    import subprocess
    problems = []
    for title, name, old, new, expect in BREAKS:
        with tempfile.TemporaryDirectory(prefix="broken-hygiene-") as raw:
            copy = pathlib.Path(raw) / "carousel"
            shutil.copytree(CAROUSEL, copy)
            # Копия лежит вне репозитория ⇒ путь к каталогу инструментов
            # указываем явно (иначе каркас не найдёт сторожа рядом с собой —
            # и приёмка «упала» была бы не про дефект, а про не найденный
            # модуль). Правка — **во всех** файлах копии, а не только в том,
            # который откатываем.
            for item in copy.glob("*.py"):
                text = item.read_text(encoding="utf-8")
                text = text.replace(
                    "REPO_TOOLS = Path(__file__).resolve().parent.parent",
                    "REPO_TOOLS = Path(%r)" % str(HERE))
                item.write_text(text, encoding="utf-8")
            path = copy / name
            source = path.read_text(encoding="utf-8")
            if old not in source:
                problems.append("%s: правка не применилась (код поменялся)" % title)
                continue
            path.write_text(source.replace(old, new, 1), encoding="utf-8")
            env = dict(os.environ)
            env["FLEET_CAROUSEL_DIR"] = str(copy)
            # ⚠️ Без этого флага копия приёмки сама полезла бы проверять
            # непочиненный код — рекурсия.
            env["FLEET_HYGIENE_NO_BROKEN"] = "1"
            proc = subprocess.run(
                [sys.executable, str(HERE / "test_fleet_prompt_hygiene.py")],
                capture_output=True, encoding="utf-8", errors="replace",
                env=env, timeout=300)
            if proc.returncode == 0:
                problems.append("%s: приёмка ПРОПУСТИЛА дефект" % title)
            elif ("FAIL %s" % expect) not in proc.stdout:
                # Упало не то ⇒ дефект пойман «случайно» (например, модуль не
                # загрузился) — такой обман приёмке не годится.
                tail = (proc.stdout or "")[-400:].replace("\n", " / ")
                problems.append("%s: упало не то (%s): %s" % (title, expect, tail))
    return (not problems), "; ".join(problems)


def main() -> int:
    results = []
    for title, check in CHECKS:
        with tempfile.TemporaryDirectory(prefix="fleet-hygiene-") as raw:
            tmp = pathlib.Path(raw)
            try:
                ok, why = check(tmp)
            except Exception as exc:  # noqa: BLE001 — приёмка падает, а не молчит
                import traceback
                ok = False
                why = ("исключение: %r\n%s"
                       % (exc, traceback.format_exc()[-600:]))
        results.append((title, ok, why))
        print("%s %s%s" % ("OK  " if ok else "FAIL", title,
                           "" if ok else " — %s" % why))
    if (os.environ.get("FLEET_HYGIENE_NO_BROKEN") or "").strip():
        passed = sum(1 for _, ok, _ in results if ok)
        print("итог: %d/%d" % (passed, len(results)))
        return 0 if passed == len(results) else 1
    ok, why = check_broken_copies()
    results.append(("(все пять) приёмка падает на непочиненном коде", ok, why))
    print("%s %s%s" % ("OK  " if ok else "FAIL",
                       "(все пять) приёмка падает на непочиненном коде",
                       "" if ok else " — %s" % why))
    passed = sum(1 for _, ok, _ in results if ok)
    print("итог: %d/%d" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
