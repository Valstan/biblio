# -*- coding: utf-8 -*-
"""Приёмка: сбои программы «МиниГен» уходят в корзину промтов КАРМАНА.

Заказ владельца (02.12.2026): «сбои минигена тоже пусть в его раздел промтов
уходит в корзину промтов в кармане». Механика — та же, что у проекта
«Матрица РМЗ» (промт КАРМАНА #183): программа **сама** кладёт запись в раздел
промтов (`POST /api/prompts`), а секрет канала читает из своей комнаты —
владелец ничего руками не копирует.

Что проверяем (критерии приёмки):

1. **Сбой программы дошёл до корзины** — запись уходит в раздел **области
   программы** (`biblio`), а не «куда придётся».
2. **Запись — заявка, а не строчка лога**: названо, что делать (починить код
   и выпустить обновление), и виден отпечаток дефекта.
3. **Одна и та же ошибка уходит один раз за окно**; **другая** — сразу.
4. **Порог «критической» ошибки**: сетевые сбои, отказ вендора, ошибки
   инструментов и вывод чужих сессий в корзину **не** идут.
5. **Канал не настроен — это не сбой программы**: запись не теряется,
   повтор уходит позже (а не «всё, забыли»).
6. **Чат «Управляющего» и корзина не мешают друг другу**: у корзины своё
   окно повторов, поэтому задача в чат приходит даже после ухода в корзину.
7. **Приёмка падает на непочиненном коде** — проверено **временной правкой**:
   сломанная копия действительно шлёт повтор и действительно кладёт в
   корзину не только сбои (значит, проверка не проходит по неверной причине).

Живое состояние машины не трогаем: «ящик отчётов», состояние ошибок и файлы
состояния — во временном каталоге.

Запуск: python3 tools/minimax-project-areas/test_crashes_to_karman_basket.py
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
BRIDGE = HERE.parent / "minigen-gui" / "bridge"

if str(BRIDGE) not in sys.path:
    sys.path.insert(0, str(BRIDGE))

import minigen_bridge as bridge_mod      # noqa: E402
import minigen_errors as errors_mod      # noqa: E402
import minigen_state as state            # noqa: E402

FAILURES: list[str] = []


def check(label: str, ok: bool, note: str = "") -> None:
    """Проверка приёмки: неудача — в список, а не исключение."""
    if ok:
        print("   ok — %s" % label)
        return
    FAILURES.append(label)
    print("   FAIL — %s%s" % (label, (" (%s)" % note) if note else ""))


def fmt_ms(ms: int) -> str:
    """Время по Москве — как у ядра (в приёмке важно только, что это строка)."""
    return "%s" % ms


class FakeKarman:
    """Канал промтов КАРМАНА — подставной: считает записи и умеет отказать."""

    def __init__(self, code: int = 201, payload=None) -> None:
        self.calls: list[tuple] = []
        self.code = code
        self.payload = payload if payload is not None else {"id": 42}

    def publish(self, project: str, title: str, body: str):
        self.calls.append((project, title, body))
        return self.code, self.payload


def crash(text: str = "мост упал: TypeError", offset_s: int = 0,
          area: str = "", source: str = errors_mod.SOURCE_PROGRAM) -> dict:
    """Запись «ящика отчётов» — сбой программы.

    `offset_s` — на сколько секунд запись «свежее» предыдущей: повтор того
    же дефекта приходит **новой** записью (свежее время), иначе повтор был бы
    отсечён не окном, а правилом «эта запись уже уходила».
    """
    stamp = int(time.time() * 1000) + int(offset_s * 1000)
    return {"ts": stamp, "kind": errors_mod.KIND_CRASH, "level": "error",
            "text": text, "area": area, "source": source}


def load_errors(broken: str = ""):
    """Модуль ошибок — из репозитория или **сломанная копия**.

    `broken` — «временная правка»: что вырезать, чтобы приёмка **падала**.
    """
    original = (BRIDGE / "minigen_errors.py").read_text(encoding="utf-8")
    source = original
    if broken == "window":
        # Ломаем окно корзины: тот же сбой уходит в корзину снова и снова.
        # Пауза между неудачами — тоже снимаем: она спасает от «пулемёта» в
        # сломанный канал, а окно — это правило «не повторять один дефект».
        anchor = ('if last and (now - last) < window:\n'
                  '        rec["in_work"] = True\n'
                  '        rec["unblock_ms"] = last + window\n'
                  '        data[fp] = rec\n')
        if anchor not in source:
            raise SystemExit("временная правка «window» не применилась — код поменялся, "
                             "приёмку надо поправить")
        source = source.replace(anchor, anchor.replace(
            "if last and (now - last) < window:", "if False:"))
        retry_anchor = "if attempt and (now - attempt) < retry:"
        if retry_anchor not in source:
            raise SystemExit("временная правка «window»: не найдена пауза между "
                             "неудачами — код поменялся, приёмку надо поправить")
        source = source.replace(retry_anchor, "if False:")
    elif broken == "kind":
        # Ломаем порог: в корзину идёт **всё**, а не только сбои программы.
        anchor = "if not is_crash(rec):\n            continue"
        if anchor not in source:
            raise SystemExit("временная правка «kind» не применилась — код поменялся, "
                             "приёмку надо поправить")
        source = source.replace(anchor, "if False:\n            continue")
    if broken and source == original:
        raise SystemExit("временная правка «%s» не применилась" % broken)
    tmp = pathlib.Path(tempfile.gettempdir()) / (
        "minigen-errors-basket-%s.py" % (broken or "ok"))
    tmp.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(
        "minigen_errors_basket_%s" % (broken or "ok"), str(tmp))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class SectionProbe:
    """Раздел корзины — как его выбирает мост (без поднятия всей программы)."""

    _basket_section = bridge_mod.Bridge._basket_section

    def __init__(self, core) -> None:
        self.core = core


class FakeCore:
    """Ядро с реестром областей — достаточно для выбора раздела."""

    def __init__(self, areas) -> None:
        self._areas = areas

    def areas(self):
        return list(self._areas)


def main() -> int:
    print("Приёмка: сбои программы «МиниГен» → корзина промтов КАРМАНА")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="minigen-basket-"))
    basket_state = tmp / "errors-basket-state.json"
    chat_state = tmp / "errors-state.json"

    # ── 1) Сбой уходит в раздел программы ──
    print("1) сбой программы уходит в корзину раздела программы")
    karman = FakeKarman()
    res = errors_mod.sweep_basket(karman, "biblio", [crash()], fmt_ms, path=basket_state)
    check("запись опубликована", res.get("published") == 1,
          "published=%s" % res.get("published"))
    check("в канал ушла ровно одна запись", len(karman.calls) == 1,
          "calls=%d" % len(karman.calls))
    if karman.calls:
        project, title, body = karman.calls[0]
        check("раздел — раздел программы", project == "biblio", "project=%s" % project)
        check("заголовок называет сбой программы", "Сбой программы" in title,
              "title=%s" % title)
        check("тело — заявка (что делать)", "Что делать" in body)
        check("тело говорит «починить код»", "Починить код" in body)
        check("тело не пустое", len(body) > 80)

    # ── 2) Один и тот же сбой — один раз; другой — сразу ──
    print("2) окно повторов: тот же сбой один раз, другой — сразу")
    res2 = errors_mod.sweep_basket(karman, "biblio", [crash(offset_s=1)], fmt_ms,
                                    path=basket_state)
    check("повтор того же сбоя не ушёл", res2.get("published") == 0,
          "published=%s" % res2.get("published"))
    check("в канал по-прежнему одна запись", len(karman.calls) == 1,
          "calls=%d" % len(karman.calls))
    res3 = errors_mod.sweep_basket(karman, "biblio",
                                   [crash(text="другой дефект: KeyError", offset_s=2)],
                                   fmt_ms, path=basket_state)
    check("другой сбой ушёл сразу", res3.get("published") == 1,
          "published=%s" % res3.get("published"))
    check("в канале теперь две записи", len(karman.calls) == 2,
          "calls=%d" % len(karman.calls))

    # ── 3) Порог: в корзину идут только сбои программы ──
    print("3) порог: не сбои — не идут")
    noise = [
        {"ts": 3000, "kind": "tool", "level": "error", "text": "инструмент отказал"},
        {"ts": 3001, "kind": "net", "level": "error", "text": "сеть отвалилась"},
        {"ts": 3002, "kind": errors_mod.KIND_CRASH, "level": "warn",
         "text": "предупреждение"},
    ]
    res4 = errors_mod.sweep_basket(karman, "biblio", noise, fmt_ms, path=basket_state)
    check("не сбои в корзину не ушли", res4.get("published") == 0,
          "published=%s" % res4.get("published"))
    check("в канале всё ещё две записи", len(karman.calls) == 2,
          "calls=%d" % len(karman.calls))

    # ── 4) Канал не настроен: запись не теряется ──
    print("4) канал не настроен — повтор позже, а не «забыли»")
    broken_channel = FakeKarman(code=503, payload={"error": "канал не настроен"})
    state4 = tmp / "errors-basket-state-4.json"
    res5 = errors_mod.sweep_basket(broken_channel, "biblio",
                                    [crash(text="сбой при закрытом канале", offset_s=5)],
                                    fmt_ms, path=state4)
    check("неудача не считается «ушло»", res5.get("published") == 0)
    check("ошибка канала видна", res5.get("errors") == 1,
          "errors=%s" % res5.get("errors"))
    res6 = errors_mod.sweep_basket(broken_channel, "biblio",
                                    [crash(text="сбой при закрытом канале", offset_s=5)],
                                    fmt_ms, path=state4)
    check("сразу повтор не пошёл (пауза)", res6.get("published") == 0,
          "published=%s" % res6.get("published"))
    # пауза между неудачами — ноль ⇒ повтор должен уйти
    res7 = errors_mod.publish_basket(broken_channel, "biblio",
                                     crash(text="сбой при закрытом канале", offset_s=5),
                                     fmt_ms, path=state4, retry_ms=0)
    check("после паузы повтор уходит", res7.get("published") == 0
          and bool(res7.get("error")), "res=%s" % res7)
    healthy = FakeKarman()
    res8 = errors_mod.publish_basket(healthy, "biblio",
                                     crash(text="сбой при закрытом канале", offset_s=5),
                                     fmt_ms, path=state4, retry_ms=0)
    check("когда канал починился — запись ушла", res8.get("published") is True,
          "res=%s" % res8)

    # ── 5) Чат «Управляющего» и корзина — разные окна ──
    print("5) окно чата и окно корзины не мешают друг другу")
    record = crash(text="сбой, который уходит и туда, и сюда", offset_s=6)
    chat = errors_mod.claim(record, path=chat_state)
    basket = errors_mod.publish_basket(FakeKarman(), "biblio", record, fmt_ms,
                                       path=basket_state, window_ms=0)
    check("в чат задача ушла", chat.get("allowed") is True)
    check("и в корзину запись ушла", basket.get("published") is True,
          "res=%s" % basket)

    # ── 6) Раздел берётся из реестра, а не «на глаз» ──
    print("6) раздел корзины — раздел области программы из реестра")
    saved_settings = state.read_settings
    try:
        state.read_settings = lambda: {"modelArea": "minigen"}
        probe = SectionProbe(FakeCore([{"slug": "minigen", "karman": "biblio"},
                                       {"slug": "brain2", "karman": "brain_matrica"}]))
        check("раздел взят у области программы", probe._basket_section() == "biblio",
              "section=%s" % probe._basket_section())
        state.read_settings = lambda: {"modelArea": "matricarmz"}
        probe2 = SectionProbe(FakeCore([{"slug": "minigen", "karman": "biblio"},
                                        {"slug": "matricarmz", "karman": "MatricaRMZ"}]))
        check("у другой области — её раздел", probe2._basket_section() == "MatricaRMZ",
              "section=%s" % probe2._basket_section())
    finally:
        state.read_settings = saved_settings

    # ── 7) Приёмка падает на непочиненном коде ──
    print("7) временные правки: приёмка падает на сломанной копии")
    broken_window = load_errors("window")
    k2 = FakeKarman()
    st2 = tmp / "errors-basket-state-2.json"
    broken_window.sweep_basket(k2, "biblio", [crash(offset_s=0)], fmt_ms, path=st2)
    broken_window.sweep_basket(k2, "biblio", [crash(offset_s=1)], fmt_ms, path=st2)
    check("сломанная копия шлёт повтор (окно сломано)", len(k2.calls) == 2,
          "calls=%d (значит проверка окна фиктивна)" % len(k2.calls))
    broken_kind = load_errors("kind")
    k3 = FakeKarman()
    st3 = tmp / "errors-basket-state-3.json"
    broken_kind.sweep_basket(k3, "biblio",
                             [{"ts": 7000, "kind": "net", "level": "error",
                               "text": "сеть отвалилась"}], fmt_ms, path=st3)
    check("сломанная копия кладёт в корзину не только сбои", len(k3.calls) == 1,
          "calls=%d (значит проверка порога фиктивна)" % len(k3.calls))

    if FAILURES:
        print("❌ приёмка «сбои программы → корзина промтов КАРМАНА»: FAIL (%d)"
              % len(FAILURES))
        for item in FAILURES:
            print("   — %s" % item)
        return 1
    print("✅ приёмка «сбои программы → корзина промтов КАРМАНА»: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
