# -*- coding: utf-8 -*-
"""Флот: круг проектов, потолок мест и обслуживание при пустой корзине (D-267).

Проверка чистых функций `fleet_registry` и счёта мест `fleet_slots` — без сети,
без КАРМАНА и без живых сессий: подставляем состояние и смотрим, кого Управляющий
выбрал.

Канон: `brain_matrica/docs/NIGHT_MODE.md` §16 (D-267).

Запуск: python tools/minimax-project-areas/test_fleet_circle.py
"""
import importlib.util
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
CAROUSEL = HERE / "carousel"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


reg = load("fleet_registry", CAROUSEL / "fleet_registry.py")
slots = load("fleet_slots", CAROUSEL / "fleet_slots.py")
fc = load("fleet_carousel", CAROUSEL / "fleet_carousel.py")

REGISTRY = {
    "cap": 6,
    "projects": [
        {"section": "trener", "area": "trener", "repo": "Valstan/trener"},
        {"section": "GONBA", "area": "gonba", "repo": "Valstan/Gonba"},
        {"section": "vMalmyzhe", "area": "vmalmyzhe", "repo": "Valstan/vMalmyzhe"},
        {"section": "memory", "area": "memory", "repo": "Valstan/memory"},
    ],
}


def basket(**sections):
    """Корзина: раздел → список живых промтов (id, createdAt)."""
    out = {}
    for name, prompts in sections.items():
        out[name] = {"prompts": [
            {"id": pid, "createdAt": created}
            for pid, created in prompts]}
    return out


def check(title, got, want):
    ok = "OK " if got == want else "FAIL"
    print("%s %s — ждали %s, получили %s" % (ok, title, want, got))
    return got == want


CASES = []


def case(title, got, want):
    CASES.append((title, got, want))


# ── §16.2: порядок круга — по времени ожидания в корзине
b = basket(trener=[(205, "2026-11-28T14:42:05Z")],
           GONBA=[(192, "2026-11-20T09:00:00Z")],
           vMalmyzhe=[(207, "2026-11-29T10:00:00Z")])
case("круг: первым идёт проект, у которого промт ждёт дольше",
     reg.circle_order(REGISTRY, b)[:3],
     ["GONBA", "trener", "vMalmyzhe"])
case("круг: раздел без промтов идёт последним",
     reg.circle_order(REGISTRY, b)[-1], "memory")

# приоритет владельца идёт раньше правила «кто дольше ждёт»
REG_PRIORITY = dict(REGISTRY)
REG_PRIORITY["projects"] = [dict(p) for p in REGISTRY["projects"]]
REG_PRIORITY["projects"][0]["priority"] = 1        # trener — №1 по приоритету владельца
case("круг: приоритет владельца идёт раньше времени ожидания",
     reg.circle_order(REG_PRIORITY, b)[0], "trener")

# внутри проекта — тоже по времени ожидания
b2 = basket(trener=[(205, "2026-11-28T14:42:05Z"), (301, "2026-11-27T09:00:00Z")])
case("проект: первым берётся самый давний промт",
     [int(p["id"]) for p in reg.pending(b2, "trener")], [301, 205])

# ── §16.3 + §16.2: план выдачи мест
b3 = basket(trener=[(205, "2026-11-28T14:42:05Z")],
            GONBA=[(192, "2026-11-20T09:00:00Z")],
            vMalmyzhe=[(207, "2026-11-29T10:00:00Z")])
case("план: при 4 живых из 6 мест хватает двоим",
     reg.plan(REGISTRY, b3, set(), live_total=4, cap=6), ["GONBA", "trener"])
case("план: при 6 живых мест нет",
     reg.plan(REGISTRY, b3, set(), live_total=6, cap=6), [])
case("план: занятый проект место не занимает",
     reg.plan(REGISTRY, b3, {"GONBA"}, live_total=4, cap=6), ["trener", "vMalmyzhe"])
case("план: проект без промтов в план не попадает",
     reg.plan(REGISTRY, basket(trener=[(205, "2026-11-28T14:42:05Z")]),
              set(), live_total=1, cap=6), ["trener"])

# ── §16.5: корзина пуста ⇒ обслуживание
empty = basket()
case("обслуживание: корзина пуста — берём проекты круга",
     reg.maintenance_targets(REGISTRY, empty, set(), live_total=0, cap=6),
     ["trener", "GONBA", "vMalmyzhe", "memory"])
case("обслуживание: при 5 живых мест хватает одному",
     reg.maintenance_targets(REGISTRY, empty, set(), live_total=5, cap=6), ["trener"])
case("обслуживание: у кого есть заявки — тому не надо",
     reg.maintenance_targets(REGISTRY, b3, set(), live_total=0, cap=6),
     ["memory"])
case("обслуживание: занятый проект пропускаем",
     reg.maintenance_targets(REGISTRY, empty, {"trener"}, live_total=0, cap=6),
     ["GONBA", "vMalmyzhe", "memory"])

# ── незакрытая работа: сделанный промт без архива работой не считается
#    (архивировать нельзя — токена раздела нет, промт остаётся в корзине)
b_work = basket(trener=[(205, "2026-11-28T14:42:05Z")])
case("работа: несделанный промт — это работа",
     [int(p["id"]) for p in fc.pending_work(b_work, "trener", done=set())], [205])
case("работа: сделанный промт в корзине работой не считается",
     [int(p["id"]) for p in fc.pending_work(b_work, "trener", done={205})], [])

# ── регресс: обход воркеров не роняет проход, когда воркер умер (G781)
def check_dead_worker():
    """Мёртвый воркер убирается из состояния — и обход не падает."""
    st = {"workers": {"trener": {"pid": 999999999}, "GONBA": {"pid": 999999998}}}
    try:
        fc.busy_sections(REGISTRY, st, {})
    except Exception as exc:  # noqa: BLE001
        print("FAIL обход воркеров падает: %r" % (exc,))
        return False
    left = sorted(st["workers"].keys())
    ok = left == []
    print("%s обход воркеров с мёртвым — ждали [], получили %s"
          % ("OK " if ok else "FAIL", left))
    return ok


# ── §16.3: счёт мест — живые сессии + заявки, чья сессия ещё не появилась
live = {"brain2": [1], "matricarmz": [1, 1]}          # 3 живые сессии
claims = {"trener": {"area": "trener", "ts": 1},
          "GONBA": {"area": "gonba", "ts": 1}}
case("счёт мест: живые сессии считаются все, заявка без сессии — тоже",
     slots._effective_count(live, claims), 5)
case("счёт мест: заявка без сессии занимает место",
     slots._effective_count(live, {"trener": {"area": "trener", "ts": 1}}), 4)
case("счёт мест: появившаяся сессия снимает заявку",
     slots._effective_count({"trener": [1]}, {"trener": {"area": "trener", "ts": 1}}), 1)

# бронь места круга: своя не мешает, чужая занимает место
case("бронь: своя бронь место не занимает",
     slots._effective_count({"matricarmz": [1]},
                            {"trener": {"area": "trener", "ts": 1}},
                            exclude="trener"), 1)
case("бронь: чужая бронь место занимает",
     slots._effective_count({"matricarmz": [1]},
                            {"trener": {"area": "trener", "ts": 1}},
                            exclude="GONBA"), 2)
case("бронь: своему кругу бронь круга не мешает",
     slots._effective_count({"matricarmz": [1]},
                            {"trener": {"area": "trener", "ts": 1,
                                        "reserved": True}},
                            exclude="GONBA", skip_reserved=True), 1)
case("бронь: чужой карусели бронь круга мешает",
     slots._effective_count({"matricarmz": [1]},
                            {"trener": {"area": "trener", "ts": 1,
                                        "reserved": True}},
                            exclude="GONBA"), 2)


def check_maintenance_prompt():
    """Текст задания по обслуживанию собирается — без остатка плейсхолдеров.

    ⚠️ Живой случай 30.11: в шаблоне было 8 плейсхолдеров, а значений 9 ⇒
    TypeError («not all arguments converted during string formatting») ⇒
    управляющий падал на **каждом** проходе, когда у проекта заканчивались
    промты (круг публикует задание по обслуживанию, §16.5).
    """
    try:
        title, body = fc.karman_mod.maintenance_prompt(
            "trener", "Безопасное обслуживание: trener", "Valstan/trener",
            "D:\\valstan\\REPO\\trener", "origin/main")
    except Exception as exc:  # noqa: BLE001
        print("FAIL обслуживание: текст задания не собрался — %r" % (exc,))
        return False
    leftovers = body.count("%s")
    ok = leftovers == 0 and "Valstan/trener" in body and "origin/main" in body
    print("%s обслуживание: текст задания собран (осталось плейсхолдеров: %d)"
          % ("OK " if ok else "FAIL", leftovers))
    return ok


def main() -> int:
    results = [check(title, got, want) for title, got, want in CASES]
    results.append(check_dead_worker())
    results.append(check_maintenance_prompt())
    passed = sum(1 for r in results if r)
    print("итог: %d/%d" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
