# -*- coding: utf-8 -*-
"""Приёмка: корзины разделов машины видны, а новые записи объявляются один раз.

Заказ владельца (02.12.2026): «я ничего этого не вижу и не в курне, что это
работает» — после того, как критические события клиентов «Матрицы РМЗ» пошли
в корзину промтов раздела, а полосы взяли их в работу. Значит: программа должна
**видеть корзины разделов машины** (а не только разделов круга) и **говорить
владельцу**, когда в корзине что-то появилось.

Что проверяем:

1. **Разделы — машины, а не круга**: раздел «MatricaRMZ» есть в списке, хотя в
   круге флота его нет (живой случай 02.12: корзина жила и наполнялась, а
   программа её не читала ⇒ владелец не видел ничего).
2. **Новая запись отмечена один раз**: второй проход то же самое не помечает
   (иначе владелец получил бы одну и ту же новость каждый проход).
3. **Критическое событие помечено** — автозапись сервера проекта видна как
   критическая, обычная запись — нет.
4. **Непрочитанный раздел говорит причину**, а не молчит и не роняет проход.
5. **Объявление человеческим языком**: раздел, номер и название записи.

Живое состояние машины не трогаем: файлы состояния — во временном каталоге.

Запуск: python3 tools/minimax-project-areas/test_baskets_visible.py
"""
from __future__ import annotations

import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
BRIDGE = HERE.parent / "minigen-gui" / "bridge"

if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import minigen_baskets as baskets_mod  # noqa: E402

FAILURES: list[str] = []


def check(label: str, ok: bool, note: str = "") -> None:
    if ok:
        print("   ok — %s" % label)
        return
    FAILURES.append(label)
    print("   FAIL — %s%s" % (label, (" (%s)" % note) if note else ""))


def basket(items: dict) -> callable:
    """Подставной канал: отдаёт заданные корзины."""
    def read(sections):
        return {name: items.get(name, {"prompts": [], "error": ""})
                for name in sections}
    return read


def main() -> int:
    print("Приёмка: корзины разделов машины видны, новые записи объявляются один раз")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="minigen-baskets-"))
    state = tmp / "baskets-watch.json"

    areas = [
        {"slug": "matricarmz", "karman": "MatricaRMZ"},
        {"slug": "matricarmz2", "karman": "MatricaRMZ"},
        {"slug": "minigen", "karman": "biblio"},
        {"slug": "gonba", "karman": "GONBA"},
    ]

    # ── 1) Разделы — машины, а не круга ──
    print("1) разделы берутся из реестра машины")
    sections = baskets_mod.sections_of_machine(areas)
    check("«MatricaRMZ» в списке", "MatricaRMZ" in sections, "разделы: %s" % sections)
    check("«biblio» в списке", "biblio" in sections)
    check("раздел не продублирован", sections.count("MatricaRMZ") == 1)
    check("у области без раздела раздел не выдумывается",
          "gonba" not in baskets_mod.sections_of_machine([{"slug": "x"}]))

    # ── 2) Новая запись — один раз ──
    print("2) новая запись отмечается один раз")
    items = {"MatricaRMZ": {"prompts": [
        {"id": 637, "title": "Критическое событие: Очередь отправки на сервер застряла"},
        {"id": 512, "title": "Релиз без команды: версия уходит сама"},
    ], "error": ""}}
    first = baskets_mod.watch(basket(items), ["MatricaRMZ"], path=state)
    check("запись помечена как новая", first["new_total"] == 2,
          "new_total=%s" % first["new_total"])
    second = baskets_mod.watch(basket(items), ["MatricaRMZ"], path=state)
    check("повторно не помечается", second["new_total"] == 0,
          "new_total=%s" % second["new_total"])
    check("в ответе видно обе записи", len(second["sections"][0]["entries"]) == 2)
    rows = second["sections"][0]["entries"]
    check("критическое событие помечено", rows[0]["critical"] is True)
    check("обычная запись не помечена критической", rows[1]["critical"] is False)

    # ── 3) Новая запись после прохода ──
    print("3) запись, пришедшая позже, помечается")
    items2 = {"MatricaRMZ": {"prompts": items["MatricaRMZ"]["prompts"] + [
        {"id": 639, "title": "Заказ владельца: закрыть полосу"},
    ], "error": ""}}
    third = baskets_mod.watch(basket(items2), ["MatricaRMZ"], path=state)
    check("новая запись помечена", third["new_total"] == 1,
          "new_total=%s" % third["new_total"])
    check("это именно #639", int(third["new"][0]["id"]) == 639)

    # ── 4) Непрочитанный раздел говорит причину ──
    print("4) непрочитанный раздел говорит причину и не роняет проход")
    broken = {"MatricaRMZ": {"prompts": [], "error": "токена раздела MatricaRMZ нет"}}
    res = baskets_mod.watch(basket(broken), ["MatricaRMZ"], path=state)
    check("проход не упал", res.get("sections") is not None)
    check("причина видна", "токена раздела" in res["sections"][0]["error"],
          "error=%s" % res["sections"][0]["error"])
    check("записей нет — и это сказано", res["sections"][0]["entries"] == [])

    def broken_call(_sections):
        raise RuntimeError("сеть отвалилась")

    res2 = baskets_mod.watch(broken_call, ["MatricaRMZ"], path=state)
    check("канал упал — проход не упал", res2.get("sections") is not None)
    check("причина падения канала видна", "сеть" in res2["sections"][0]["error"],
          "error=%s" % res2["sections"][0]["error"])

    # ── 5) Объявление человеческим языком ──
    print("5) объявление читается человеком")
    text = baskets_mod.render_alerts(third["new"])
    check("назван раздел", "MatricaRMZ" in text, "текст: %s" % text)
    check("назван номер записи", "#639" in text, "текст: %s" % text)
    check("названо название записи", "закрыть полосу" in text)
    crit = baskets_mod.render_alerts([{"section": "MatricaRMZ", "id": 637,
                                        "title": "Критическое событие: Очередь",
                                        "critical": True}])
    check("критическое событие сказано словами", "критическое событие" in crit.lower(),
          "текст: %s" % crit)
    check("пусто ⇒ пустой текст", baskets_mod.render_alerts([]) == "")

    if FAILURES:
        print("❌ приёмка «корзины разделов видны»: FAIL (%d)" % len(FAILURES))
        for item in FAILURES:
            print("   — %s" % item)
        return 1
    print("✅ приёмка «корзины разделов видны»: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
