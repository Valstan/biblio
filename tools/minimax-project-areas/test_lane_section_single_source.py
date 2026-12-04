# -*- coding: utf-8 -*-
r"""Приёмка: полоса «МиниГена» берёт задания из раздела области (промт КАРМАНА #1191).

Живой случай 04.12: программа пишет свои аварии в раздел **области**
(`_basket_section` в мосте: поле `karman` области `minigen` ⇒ `biblio`), а полоса
читала устаревший раздел `MiniGen`. Разные разделы ⇒ авария лежала в корзине с
03.12 19:26, и её никто не брал — ровно тот случай, на который жалуется владелец
(«задания копились, потому что полоса не видела причину»).

Что проверяем (без сети и без КАРМАНА — подставной сервис):

1. **Единый источник.** Раздел полосы берётся из конфига областей (поле `karman`
   области), а не из константы в коде: сменилась область ⇒ сменился раздел.
2. **Авария подхватывается полосой.** Промт из раздела области попадает в очередь
   полосы сам (без участия Управляющего) — `refresh_queues`.
3. **Архив — в том разделе, где лежит промт.** Раздел определяется токеном: чужой
   токен ⇒ 403, промт не из этого раздела ⇒ 404. Проверяем, что архив уходит в
   свой раздел и что для архива взят **свой** токен раздела.
4. **Старые промты не теряются.** Промты старого раздела (переход) ещё видны:
   тело читается, архив ставится туда, где промт лежит.

Запуск: python tools/minimax-project-areas/test_lane_section_single_source.py
"""
from __future__ import annotations

import importlib.util
import io
import json
import sys
import urllib.error
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAROUSEL = HERE / "carousel" / "minigen-night-carousel.py"

spec = importlib.util.spec_from_file_location("minigen_lane_under_test", str(CAROUSEL))
lane = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lane)

#: Разделы подставного сервиса: {раздел: {"live": [...], "archived": [...]}}.
SECTIONS = {
    "biblio": {
        "live": [{"id": 1124, "title": "Сбой программы «МиниГен»: code.tests",
                  "body": "Авария программы — её надо чинить."}],
        "archived": [],
    },
    "MiniGen": {
        "live": [{"id": 1189, "title": "Таймаут для задания без нитки",
                  "body": "Промт старого раздела — его нельзя потерять."},
                 {"id": 1190, "title": "Надзиратель полосы",
                  "body": "Второй промт старого раздела."},
                 {"id": 1191, "title": "Источник заданий полосы",
                  "body": "Третий промт старого раздела."}],
        "archived": [],
    },
}


class FakeResponse:
    """Ответ подставного сервиса (как у urllib: контекстный менеджер)."""

    def __init__(self, status: int, payload: dict):
        self.status = status
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc) -> bool:
        return False


class FakeService:
    """Подставной КАРМАН: разделы, токены и честные ответы (404 — не наш промт)."""

    def __init__(self, sections: dict):
        self.sections = sections
        self.calls: list = []

    # ── открывалка (каркас зовёт `core._opener().open(req, timeout=...)`)
    def opener(self) -> "FakeService":
        return self

    def open(self, req, timeout=None):
        token = (req.get_header("Authorization") or "").replace("Bearer ", "").strip()
        if (req.get_method() or "GET") == "GET":
            query = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            project = (query.get("project") or [""])[0]
            archived = (query.get("archived") or [""])[0] == "1"
            self.calls.append(("GET", project, token, 0))
            data = self.sections.get(project) or {}
            prompts = data.get("archived" if archived else "live") or []
            return FakeResponse(200, {"project": project, "prompts": prompts})
        body = json.loads((req.data or b"{}").decode("utf-8"))
        project = body.get("project") or ""
        pid = int(body.get("id") or 0)
        self.calls.append(("POST", project, token, pid))
        prompts = (self.sections.get(project) or {}).get("live") or []
        if any(int(p.get("id") or 0) == pid for p in prompts):
            return FakeResponse(200, {"ok": True, "project": project, "id": pid})
        raise urllib.error.HTTPError(req.full_url, 404, "промт не найден в разделе", {},
                                     io.BytesIO(b'{"error":"not found"}'))


class patched:
    """Подмена модулей каркаса на время блока (с возвратом)."""

    def __init__(self, **kwargs):
        self.entries = [(entry["obj"], entry["name"], entry["value"])
                        for entry in kwargs.values()]
        self.saved: list = []

    def __enter__(self):
        for obj, name, value in self.entries:
            self.saved.append((obj, name, getattr(obj, name)))
            setattr(obj, name, value)
        return self

    def __exit__(self, *exc) -> bool:
        for obj, name, value in self.saved:
            setattr(obj, name, value)
        return False


def fake_read(path) -> str:
    """Токен/адрес раздела — **только** из каталога `.<раздел>-keys`.

    ⚠️ Строго: каталог без ведущей точки (или с чужим именем) ⇒ токена нет.
    Иначе проверка была бы слепа к такой ошибке — живой случай 04.12: каталог
    `biblio-keys` вместо `.biblio-keys` (токена там нет, и канал раздела молчал
    бы, а полоса считала бы раздел пустым).
    """
    path = Path(path)
    folder = path.parent.name
    if not folder.startswith("."):
        return ""
    section = folder[1:].replace("-keys", "")
    if path.name == "prompts-token":
        return "tok-" + section
    if path.name == "vault-url":
        return "http://vault.test"
    return ""

def stub_areas(items: list):
    """Конфиг областей — подставной (без него раздел берётся из запасного)."""
    return lambda: list(items)


def check(name: str, ok: bool, detail: str = "") -> bool:
    print("%s %s%s" % ("OK  " if ok else "FAIL", name, (" — " + detail) if detail else ""))
    return ok


def main() -> int:
    results = []
    core = lane.core
    service = FakeService(SECTIONS)

    # ── 1. Единый источник: раздел полосы = раздел области
    with patched(areas={"obj": core.core, "name": "areas", "value": stub_areas(
            [{"slug": "minigen", "karman": "biblio"}])}):
        got = lane.area_section()
        source = lane.SECTION_SOURCE
    results.append(check("раздел полосы взят из конфига областей (область → biblio)",
                          got == "biblio" and source == "config",
                          "получили %s (источник %s)" % (got, source)))

    with patched(areas={"obj": core.core, "name": "areas", "value": stub_areas(
            [{"slug": "minigen", "karman": "ДРУГОЙ"}])}):
        got = lane.area_section()
    results.append(check("раздел полосы не зашит в коде — за ним конфиг областей",
                          got == "ДРУГОЙ", "получили %s" % got))

    with patched(areas={"obj": core.core, "name": "areas", "value": stub_areas([])}):
        got = lane.area_section()
        source = lane.SECTION_SOURCE
    results.append(check("нет области в конфиге ⇒ запасной раздел и честный источник",
                          got == lane.DEFAULT_SECTION and source == "default",
                          "получили %s (источник %s)" % (got, source)))

    results.append(check("основной раздел полосы — раздел области, а не MiniGen",
                          lane.SECTIONS[0] == lane.PRIMARY_SECTION
                          and lane.PRIMARY_SECTION != "MiniGen",
                          "разделы полосы: %s" % (", ".join(lane.SECTIONS),)))

    # Каталог ключей раздела — с ведущей точкой (живой случай 04.12: `biblio-keys`
    # вместо `.biblio-keys` — токена там нет, и канал молчал бы).
    results.append(check("каталог ключей раздела — с точкой (.biblio-keys)",
                          lane.section_keys("biblio").name == ".biblio-keys"
                          and lane.section_keys("MiniGen").name == ".minigen-keys",
                          "%s / %s" % (lane.section_keys("biblio").name,
                                      lane.section_keys("MiniGen").name)))

    # ── 2-4. Чтение, очередь и архив — на подставном сервисе
    with patched(read={"obj": core, "name": "_read", "value": fake_read},
                 opener={"obj": core, "name": "_opener", "value": service.opener},
                 log={"obj": core, "name": "log", "value": lambda *a, **k: None},
                 brain={"obj": lane, "name": "_brain_section",
                        "value": lambda section, archived=False: None}):
        # 2. авария из раздела области попадает в очередь полосы сама
        st = core.default_state()
        core.refresh_queues(st)
        queue = st["lanes"]["minigen"].get("queue") or []
        results.append(check("авария из раздела области встала в очередь полосы",
                              1124 in queue, "очередь: %s" % (queue,)))
        results.append(check("старые промты не потеряны (переход) — тоже в очереди",
                              all(pid in queue for pid in (1189, 1190, 1191)),
                              "очередь: %s" % (queue,)))

        # 3. архив аварии — в разделе области, его токеном
        service.calls.clear()
        ok = lane.karman_archive(1124)
        posts = [c for c in service.calls if c[0] == "POST"]
        results.append(check("архив аварии ушёл в раздел области",
                              ok and posts and posts[-1][1] == "biblio",
                              "запросы: %s" % (posts,)))
        results.append(check("архив взят токеном своего раздела (biblio)",
                              bool(posts) and posts[-1][2] == "tok-biblio",
                              "токен: %s" % (posts[-1][2] if posts else "—",)))

        # 4. архив старого промта — в старом разделе (404 ⇒ следующий раздел)
        service.calls.clear()
        ok = lane.karman_archive(1189)
        posts = [c for c in service.calls if c[0] == "POST"]
        results.append(check("архив старого промта ушёл в свой раздел (MiniGen)",
                              ok and posts and posts[-1][1] == "MiniGen",
                              "запросы: %s" % (posts,)))
        results.append(check("токен старого раздела свой (minigen)",
                              bool(posts) and posts[-1][2] == "tok-minigen",
                              "токен: %s" % (posts[-1][2] if posts else "—",)))
        results.append(check("раздел без промта отвечает 404 — не «ошибка молча»",
                              len(posts) == 2 and posts[0][1] == "biblio",
                              "запросы: %s" % (posts,)))

        # 5. тело старого промта читается (очередь не встала)
        body = core.prompt_body(1189)
        results.append(check("тело старого промта читается — задание не потеряно",
                              "нельзя потерять" in body, "тело: %r" % (body[:40],)))

    passed = sum(1 for r in results if r)
    print("итог: %d/%d" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
