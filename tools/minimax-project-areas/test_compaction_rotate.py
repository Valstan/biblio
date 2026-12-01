# -*- coding: utf-8 -*-
"""Приёмка: «сессия скомпактизировалась много раз ⇒ перенос нитки» (заказ владельца 01.12).

Владелец: «чтобы миниген умел определять что сессия уже пару раз компактизировалась
и наверно пора уже эту сессию завершать и открывать новую и продолжать нитку
разработки или управления, потому что сессию Управляющего тоже надо обновлять и
перезапускать для очистки от старого мусора скомпактизированных сессий».

Живой случай (01.12.2026): у сессии Управляющего Мозга `mvs_2d3f6c5…` — **17
сжатий**, при этом ни один вердикт сторожа её не касался: `classify()` отдавал
«управляющий» раньше проверки сжатия, а `survey()` пропускал всё с
`kind != "conversation"` (у сессии Управляющего `session_kind='cron'`).

Что проверяем:

- **(а)** счётчик сжатий: по журналу рантайма (`context_compaction_checkpoint_generated`)
  считаются **разные** `turn_id` — одно сжатие журнал пишет дважды (фазы
  `initial` и `iteration`), а счёт по событиям давал бы вдвое больше;
- **(б)** порог: по умолчанию 2, из настроек области — свой;
- **(в)** перелив: при `count >= limit` правило срабатывает;
- **(г)** правило поверх решения модели: если модель решила «продолжать», а порог
  reached ⇒ действие «новая_сессия» (с честной пометкой, что решение принудительное);
- **(д)** паспорт **надзора** для сессии Управляющего (область, круг, что сделано,
  что дальше) — паспорт нитки репозитория для неё не годится;
- **(е)** приёмка **падает на непочиненном коде**: временная правка обнуляет счётчик
  ⇒ проверка (а) красная.

Запуск: python tools/minimax-project-areas/test_compaction_rotate.py
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent

#: Марка сжатия в журнале рантайма (та же, что в `minigen_core.COMPACT_MARK`).
MARK = "context_compaction_checkpoint_generated"

#: Временная правка для проверки (е): счётчик всегда нулевой (как до правки).
BROKEN_COUNT = '        rec["count"] = len(turns)'


def load_core(broken: bool = False):
    """Ядро (`minigen_core.py`) из репозитория — источник истины."""
    source = (HERE / "minigen_core.py").read_text(encoding="utf-8-sig")
    path = HERE / "minigen_core.py"
    if broken:
        source = source.replace(BROKEN_COUNT, '        rec["count"] = 0')
        if 'rec["count"] = 0' not in source:
            raise SystemExit("временная правка не применилась — код поменялся, "
                             "приёмку надо поправить")
        path = pathlib.Path(tempfile.gettempdir()) / "core_compaction_broken.py"
        path.write_text(source, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(
        "core_compaction_under_test%s" % ("_broken" if broken else ""), str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def load_thread():
    spec = importlib.util.spec_from_file_location(
        "thread_compaction_under_test", str(HERE / "minigen_thread.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def event_line(session_id: str, turn_id: str, hh: int = 21, mm: int = 28, ss: int = 55) -> str:
    """Строка журнала рантайма со событием сжатия — как пишет рантайм."""
    return (
        '[%02d:%02d:%02d.624] INFO: [proto.js:234] [local-runtime-v2] %s\n'
        '{"event":"%s","session_id":"%s","turn_id":"%s","turn_sequence":75,'
        '"phase":"iteration","stop_reason":"stop","output_tokens":7942}\n'
        % (hh, mm, ss, MARK, MARK, session_id, turn_id))


def make_area(tmp: pathlib.Path, events: list) -> pathlib.Path:
    """Область с журналом рантайма: `v2/observability/logs/runtime-*.log`."""
    area = tmp / "p-demo"
    logs = area / "v2" / "observability" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    (logs / "runtime-2026120121.log").write_text(
        "".join(events), encoding="utf-8")
    return area


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)

    core = load_core()
    thread = load_thread()

    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)

        # ── (а) счётчик сжатий: разные turn_id, а не события ──────────────────
        s1 = "mvs_aaaaaaaaaaaa1111111111111111aaaa"
        s2 = "mvs_bbbbbbbbbbbb222222222222bbbbbbbbbb"
        area = make_area(tmp, [
            event_line(s1, "turn-1"),        # сжатие №1 — фаза initial
            event_line(s1, "turn-1"),        # то же сжатие — фаза iteration (дубль!)
            event_line(s1, "turn-2"),        # сжатие №2
            event_line(s2, "turn-9"),        # другая сессия — одно сжатие
        ])
        counts = core.compaction_counts(area)
        check(s1 in counts, "сессия с одним сжатием не найдена в счётчике")
        check(s2 in counts, "вторая сессия не найдена в счётчике")
        if s1 in counts:
            got = int(counts[s1].get("count") or 0)
            check(got == 2,
                  "счётчик сжатий: ожидалось 2 (разные turn_id), получено %d "
                  "(одно сжатие пишется дважды — считать надо разные turn_id)" % got)
        if s2 in counts:
            got = int(counts[s2].get("count") or 0)
            check(got == 1, "счётчик второй сессии: ожидалось 1, получено %d" % got)

        # ── (а2) журнал перезаписан файлом ТОГО ЖЕ размера ────────────────────
        #    Кэш счётчика не должен отдать устаревшие события: живой случай
        #    01.12.2026 (CI, Linux) — сессия теряла своё сжатие и получала
        #    вердикт «брошена» вместо «скомпактилась».
        area2 = make_area(tmp, [event_line(s1, "turn-1")])
        core.compaction_counts(area2)          # кэш наполнен
        area2b = area2
        logs = area2b / "v2" / "observability" / "logs"
        logs.joinpath("runtime-2026120121.log").write_text(
            event_line(s2, "turn-7"), encoding="utf-8")   # тот же размер, другая сессия
        again = core.compaction_counts(area2)
        check(s2 in again,
              "после перезаписи журнала счётчик не обновился: %s"
              % sorted(again.keys()))
        if s2 in again:
            check(int(again[s2].get("count") or 0) == 1,
                  "после перезаписи счётчик второй сессии: %r" % again[s2])

        # ── (б) порог: по умолчанию и из настроек области ────────────────────
        default_limit = int(getattr(core, "COMPACT_ROTATE_LIMIT", 0) or 0)
        check(default_limit == 2,
              "порог по умолчанию должен быть 2 (владелец: «пару раз»), получено %d"
              % default_limit)
        check(int(core.compact_limit_of({}) or 0) == default_limit,
              "compact_limit_of без настроек должен давать порог по умолчанию")
        check(int(core.compact_limit_of({"compact_limit": 3}) or 0) == 3,
              "порог из настроек области не читается")

        # ── (в) перелив порога ────────────────────────────────────────────────
        over, why = thread.compaction_overflow({"compaction_count": 2, "compact_limit": 2})
        check(bool(over), "при 2 сжатиях и пороге 2 правило должно срабатывать")
        check("2" in str(why), "в причине должно быть число сжатий: %r" % why)
        over, _ = thread.compaction_overflow({"compaction_count": 1, "compact_limit": 2})
        check(not over, "при 1 сжатии и пороге 2 правило срабатывать не должно")
        over, _ = thread.compaction_overflow({"compaction_count": 9, "compact_limit": 0})
        check(not over, "порог 0 = правило выключено")

        # ── (г) правило поверх решения модели ─────────────────────────────────
        facts = {"compaction_count": 3, "compact_limit": 2}
        out = thread.force_compaction_rule(
            {"action": thread.CONTINUE, "reason": "работа идёт"}, facts)
        check(str(out.get("action")) == thread.NEW_SESSION,
              "при превышении порога действие должно стать «новая_сессия», получено %r"
              % out.get("action"))
        check("принуд" in str(out.get("reason") or "").lower()
              or "порог" in str(out.get("reason") or "").lower(),
              "в ответе должно быть сказано, что решение принудительное: %r"
              % out.get("reason"))
        # решение модели «новая_сессия» остаётся собой
        out2 = thread.force_compaction_rule(
            {"action": thread.NEW_SESSION, "reason": "модель сама"}, facts)
        check(str(out2.get("action")) == thread.NEW_SESSION,
              "решение модели «новая_сессия» не должно переписываться")

        # ── (д) паспорт надзора для сессии Управляющего ───────────────────────
        area_desc = {"slug": "brain2", "title": "МОЗГ", "folder": str(tmp)}
        sess = {"session_id": "mvs_manager01", "title": "Управляющий"}
        context = {"last_final": "смена идёт", "next": "держать круг"}
        passport = thread.build_supervision_passport(area_desc, sess, context)
        check(str(passport.get("kind")) == "supervision",
              "паспорт надзора должен быть kind='supervision', получено %r"
              % passport.get("kind"))
        check(str(passport.get("thread_id")) == "manager::brain2",
              "идентификатор нитки надзора: %r" % passport.get("thread_id"))
        check(str(passport.get("area")) == "brain2",
              "в паспорте надзора должна быть область: %r" % passport.get("area"))
        try:
            text = thread.supervision_passport_text(passport)
        except Exception as exc:  # noqa: BLE001
            text = ""
            failures.append("не удалось собрать текст паспорта надзора: %s" % exc)
        check(str(text or "").strip() != "",
              "текст паспорта надзора не должен быть пустым")

    # ── (е) приёмка падает на непочиненном коде ──────────────────────────────
    with tempfile.TemporaryDirectory() as td:
        tmp = pathlib.Path(td)
        try:
            core_broken = load_core(broken=True)
        except SystemExit as exc:
            failures.append(str(exc))
            core_broken = None
        if core_broken is not None:
            s1 = "mvs_aaaaaaaaaaaa1111111111111111aaaa"
            area = make_area(tmp, [event_line(s1, "turn-1"), event_line(s1, "turn-2")])
            counts = core_broken.compaction_counts(area)
            got = int((counts.get(s1) or {}).get("count") or 0)
            check(got == 0,
                  "на непочиненном коде счётчик должен быть нулевым (иначе приёмка "
                  "не ловит дефект), получено %d" % got)

    if failures:
        print("❌ приёмка «перенос нитки по числу сжатий»: FAIL")
        for f in failures:
            print("   — %s" % f)
        return 1
    print("✅ приёмка «перенос нитки по числу сжатий» (заказ владельца 01.12): PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
