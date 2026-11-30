# -*- coding: utf-8 -*-
"""Карусель: свежий промт занимает свободную полосу (D-264, протокол ночи §12).

Проверка чистой функции `_pick_lane_for_new` — без сети и без КАРМАНА:
подставляем состояние полос и смотрим, в какую полосу встал бы новый промт.

Запуск: python tools/minimax-project-areas/test_carousel_free_lane.py
"""
import importlib.util
import sys
from pathlib import Path

CAROUSEL = Path(__file__).resolve().parent / "carousel" / "matrica-night-carousel.py"

spec = importlib.util.spec_from_file_location("carousel_under_test", str(CAROUSEL))
car = importlib.util.module_from_spec(spec)
spec.loader.exec_module(car)


def state(**lanes):
    """Состояние карусели: пустые полосы с заданными очередями/занятостью."""
    st = {"lanes": {}, "reserve": [], "done_all": []}
    for slug, cfg in lanes.items():
        st["lanes"][slug] = {"queue": [], "done": [], "failed": [], **cfg}
    return st


def check(title, st, want):
    got = car._pick_lane_for_new(st)["slug"]
    ok = "OK " if got == want else "FAIL"
    print("%s %s — ждали %s, получили %s" % (ok, title, want, got))
    return got == want


CASES = [
    # Все полосы свободны — берём первую по номеру (порядок владельца).
    ("все свободны → полоса 1",
     state(matricarmz={}, matricarmz2={}, matricarmz3={}), "matricarmz"),
    # Главный случай: полосы 1 и 2 работают, третья свободна — новый промт
    # (в т.ч. заявка оператора) идёт в третью и стартует сразу.
    ("1 и 2 работают, 3 свободна → полоса 3",
     state(matricarmz={"cur": {"sid": "a"}}, matricarmz2={"cur": {"sid": "b"}},
           matricarmz3={}), "matricarmz3"),
    # Полоса, ждущая сессию, тоже занята.
    ("1 ждёт сессию (pending), 3 свободна → полоса 3",
     state(matricarmz={"pending": 266}, matricarmz2={"cur": {"sid": "b"}},
           matricarmz3={}), "matricarmz3"),
    # Все заняты — как раньше: самая короткая очередь.
    ("все заняты → короткая очередь (полоса 2)",
     state(matricarmz={"cur": {"sid": "a"}, "queue": [1, 2]},
           matricarmz2={"cur": {"sid": "b"}},
           matricarmz3={"cur": {"sid": "c"}, "queue": [3]}), "matricarmz2"),
    # Две свободные полосы — берём с более короткой очередью.
    ("свободны 2 и 3, у 2 очередь длиннее → полоса 3",
     state(matricarmz={"cur": {"sid": "a"}}, matricarmz2={"queue": [1, 2]},
           matricarmz3={}), "matricarmz3"),
]


def main() -> int:
    results = [check(title, st, want) for title, st, want in CASES]
    passed = sum(1 for r in results if r)
    print("итог: %d/%d" % (passed, len(results)))
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
