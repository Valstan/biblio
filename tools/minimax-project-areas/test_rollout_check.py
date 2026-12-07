# -*- coding: utf-8 -*-
"""Приёмка: сверка боевого места с эталоном (`minigen_rollout.py --check`).

Живой случай 30.11 (три раза подряд: 10:16 → 15:01 → 15:23). Правка доставки
паспорта нитки слита в master (PR #302): текст запроса уходит в stdin
(`stdin_text=`), а cmd.exe больше не режет его по первому переводу строки.
Но **боевая машина не раскатана** ⇒ новая сессия получает только заголовок
«ПАСПОРТ НИТКИ (перенос сессии):» (31 знак) — тело паспорта пропало.

Между «PR слит» и «машина починена» была **дыра**: никто не сверял боевое
место с эталоном, и повтор обнаруживался только по факту — через сутки.
Теперь сверка есть, и она **ничего не пишет**: `--check` только читает.

Проверяем на живом коде:
- сверка находит расхождение боевого места с эталоном;
- сверка честно говорит, что доставка многострочного текста сломана
  (ядро без `stdin_text` / сторож без `stdin_text=`), и называет причину
  (cmd.exe режет позиционный аргумент);
- `--check` не пишет на боевое место ничего;
- код возврата `--check` — 1, когда место отстаёт, и 0, когда совпадает.

Запуск: python3 tools/minimax-project-areas/test_rollout_check.py
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent


def load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    return mod


def snapshot(root: pathlib.Path) -> dict:
    """Слепок содержимого папки (путь → байты) — чтобы доказать: не писали."""
    out: dict = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            out[str(path.relative_to(root))] = path.read_bytes()
    return out


def bridge_etalon() -> tuple[list[str], dict]:
    """Эталон моста программы — из **этого дерева** (как в CI, где `origin/master`
    может не быть: checkout shallow, ref'а нет).

    ⚠️ Урок живого случая 07.12 (промах CI): прибор, который не нашёл ни
    одного файла эталона, не должен говорить «мост в порядке» — он ничего не
    видел. Поэтому эталон берём с диска, а не из ref'а.
    """
    src = HERE.parent.parent / "tools" / "minigen-gui" / "bridge"
    names = sorted(p.name for p in src.glob("*.py") if p.is_file())
    blobs = {name: (src / name).read_bytes() for name in names}
    return names, blobs


def fill_bridge(program: pathlib.Path, names: list[str],
                blobs: dict) -> None:
    """Положить мост программы на место — как в эталоне."""
    bridge_dir = program / "app" / "bridge"
    bridge_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        (bridge_dir / name).write_bytes(blobs[name])


def patch(rollout, live, program, source, master, bnames, bblobs):
    """Подменить пути и эталоны — чтобы проверка шла по подделкам."""
    old = (rollout.BIN, rollout.PROGRAM_ROOT, rollout.PROGRAM_SRC, rollout.own_ref,
           rollout.master_file, rollout.target_hash, rollout.built_commit,
           rollout.resolve_hash, rollout.bridge_names, rollout.bridge_file)
    rollout.BIN = live
    rollout.PROGRAM_ROOT = program
    rollout.PROGRAM_SRC = source
    rollout.own_ref = lambda repo: "origin/master"
    rollout.master_file = lambda name, ref="origin/master": master[name]
    rollout.target_hash = lambda ref="origin/master": "deadbeef"
    rollout.built_commit = lambda *a, **k: ""
    rollout.resolve_hash = lambda rev: ""
    rollout.bridge_names = lambda ref="origin/master": list(bnames)
    rollout.bridge_file = lambda name, ref="origin/master": bblobs[name]
    return old


def unpatch(rollout, old) -> None:
    (rollout.BIN, rollout.PROGRAM_ROOT, rollout.PROGRAM_SRC, rollout.own_ref,
     rollout.master_file, rollout.target_hash, rollout.built_commit,
     rollout.resolve_hash, rollout.bridge_names, rollout.bridge_file) = old


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    rollout = load_module("rollout_check", HERE / "minigen_rollout.py")
    # Эталон моста — из этого дерева (в CI ref'а `origin/master` может не быть).
    bnames, bblobs = bridge_etalon()

    # ── 1) сверка вообще есть ──────────────────────────────────────────────
    print("1) сверка боевого места есть и ничего не пишет")
    missing = [fname for fname in ("check_live", "live_drift", "live_delivery",
                                   "live_transfer", "print_live_check",
                                   "bridge_drift", "bridge_names", "bridge_file")
               if not hasattr(rollout, fname)]
    for fname in missing:
        check(False, "в minigen_rollout.py нет функции %s" % fname)
    check("--check" in (HERE / "minigen_rollout.py").read_text(encoding="utf-8"),
          "в minigen_rollout.py нет режима --check")
    if missing:
        # Без сверки проверять нечего — дальше пошли бы падать с трассировкой.
        print("❌ приёмка сверки боевого места: FAIL (%d)" % len(failures))
        return 1

    # Эталон для сверки: настоящие ядро, сторож и модуль паспорта + заглушки
    # на остальное.
    repo_core = (HERE / "minigen_core.py").read_bytes()
    repo_watch = (HERE / "minimax-sessionwatch.py").read_bytes()
    repo_thread = (HERE / "minigen_thread.py").read_bytes()
    master: dict = {name: "эталон\n".encode("utf-8") for name in rollout.FILES}
    master["minigen_core.py"] = repo_core
    master["minimax-sessionwatch.py"] = repo_watch
    master["minigen_thread.py"] = repo_thread

    # ── 2) доставка: свежее место — ок, отставшее — сломано и с причиной ──
    print("2) сверка честно видит сломанную доставку текста запроса")
    with tempfile.TemporaryDirectory() as tmp:
        live = pathlib.Path(tmp) / "bin"
        for name, blob in master.items():
            path = live / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)

        ok, why = rollout.live_delivery(live)
        check(ok is True,
              "свежее боевое место названо сломанным: %s" % why)

        # Отставшее ядро: параметра `stdin_text` в mcode_run нет.
        (live / "minigen_core.py").write_bytes(repo_core.replace(b"stdin_text",
                                                                b"prompt_text"))
        ok2, why2 = rollout.live_delivery(live)
        check(ok2 is False, "отставшее ядро названо исправным: %s" % why2)
        check("cmd.exe" in why2,
              "причина обрезки не названа (cmd.exe): %s" % why2)

        # Ядро свежее, а сторож отставший: текст идёт позиционным аргументом.
        (live / "minigen_core.py").write_bytes(repo_core)
        (live / "minimax-sessionwatch.py").write_bytes(
            repo_watch.replace(b"stdin_text=", b"prompt_text="))
        ok3, why3 = rollout.live_delivery(live)
        check(ok3 is False, "отставший сторож назван исправным: %s" % why3)
        check("stdin_text" in why3,
              "сверка не сказала, чего не хватает (stdin_text): %s" % why3)

    # ── 3) перенос нитки: устойчив к обрезке ───────────────────────────────
    print("3) сверка видит, переживает ли перенос нитки обрезку текста")
    with tempfile.TemporaryDirectory() as tmp:
        live = pathlib.Path(tmp) / "bin"
        for name, blob in master.items():
            path = live / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)

        ok, why = rollout.live_transfer(live)
        check(ok is True,
              "свежее боевое место названо неустойчивым к обрезке: %s" % why)

        # Модуль паспорта старый: адрес тела не собирается.
        (live / "minigen_thread.py").write_bytes(
            repo_thread.replace(b"passport_pointer", b"old_pointer"))
        ok2, why2 = rollout.live_transfer(live)
        check(ok2 is False, "отставший модуль паспорта назван устойчивым: %s" % why2)
        check("passport_pointer" in why2,
              "сверка не сказала, чего не хватает (passport_pointer): %s" % why2)

        # Сторож старый: тело паспорта файлом не пишется.
        (live / "minigen_thread.py").write_bytes(repo_thread)
        (live / "minimax-sessionwatch.py").write_bytes(
            repo_watch.replace(b"write_passport_file", b"write_old_file"))
        ok3, why3 = rollout.live_transfer(live)
        check(ok3 is False, "отставший сторож назван устойчивым: %s" % why3)
        check("write_passport_file" in why3,
              "сверка не сказала, чего не хватает (write_passport_file): %s" % why3)

    # ── 4) расхождение с эталоном ловится ─────────────────────────────────
    print("4) расхождение боевого места с эталоном ловится")
    with tempfile.TemporaryDirectory() as tmp:
        live = pathlib.Path(tmp) / "bin"
        for name, blob in master.items():
            path = live / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
        # Один файл отстал, другой потерян.
        (live / "minigen_core.py").write_bytes(
            repo_core + "\n# правка на месте\n".encode("utf-8"))
        (live / "minimax-points.py").unlink()

        def reader(name: str, ref: str = "origin/master") -> bytes:
            return master[name]

        drift = rollout.live_drift("origin/master", live, reader=reader)
        states = {item["name"]: item["state"] for item in drift}
        check(states.get("minigen_core.py") == "отстаёт",
              "изменённый на месте файл не назван отставшим: %s"
              % states.get("minigen_core.py"))
        check(states.get("minimax-points.py") == "нет",
              "потерянный на месте файл не назван потерянным: %s"
              % states.get("minimax-points.py"))
        check(states.get("minigen_thread.py") == "такой же",
              "совпадающий файл назван отставшим: %s"
              % states.get("minigen_thread.py"))

    # ── 5) `--check` ничего не пишет и честно отвечает кодом ──────────────
    print("5) `--check` ничего не пишет и отвечает кодом")
    with tempfile.TemporaryDirectory() as tmp:
        live = pathlib.Path(tmp) / "bin"
        program = pathlib.Path(tmp) / "program"
        source = pathlib.Path(tmp) / "source"
        program.mkdir(parents=True, exist_ok=True)
        source.mkdir(parents=True, exist_ok=True)
        for name, blob in master.items():
            path = live / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
        # ⚠️ Мост установленной программы — тоже боевое место (07.12, #1409):
        # без него «совпадает» не значит «правка на месте».
        fill_bridge(program, bnames, bblobs)
        # Боевое место отстало: ядро без `stdin_text`.
        (live / "minigen_core.py").write_bytes(repo_core.replace(b"stdin_text",
                                                                b"prompt_text"))

        old = patch(rollout, live, program, source, master, bnames, bblobs)
        before = snapshot(live)
        out = io.StringIO()
        argv = sys.argv
        try:
            sys.argv = ["minigen_rollout.py", "--check"]
            with contextlib.redirect_stdout(out):
                rc = rollout.main()
        finally:
            sys.argv = argv
            unpatch(rollout, old)
        after = snapshot(live)

        check(before == after,
              "--check изменил боевое место: %s" % sorted(
                  set(before) ^ set(after)) or "содержимое отличается")
        check(rc == 1, "--check вернул код %s, а место отстаёт (ждали 1)" % rc)
        text = out.getvalue()
        check("отстаёт" in text, "--check не сказал про расхождение: %s" % text)
        check("cmd.exe" in text, "--check не назвал причину обрезки: %s" % text)
        check("minigen_rollout.py" in text,
              "--check не подсказал, чем чинить: %s" % text)

        # А когда место совпадает с эталоном — код 0.
        for name, blob in master.items():
            path = live / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
        old = patch(rollout, live, program, source, master, bnames, bblobs)
        out2 = io.StringIO()
        argv = sys.argv
        try:
            sys.argv = ["minigen_rollout.py", "--check"]
            with contextlib.redirect_stdout(out2):
                rc2 = rollout.main()
        finally:
            sys.argv = argv
            unpatch(rollout, old)
        check(rc2 == 0,
              "--check вернул код %s, а место совпадает (ждали 0): %s"
              % (rc2, out2.getvalue()))

    # ── 6) сверка видит расхождение МОСТА программы ───────────────────────
    print("6) сверка видит расхождение моста установленной программы")
    with tempfile.TemporaryDirectory() as tmp:
        live = pathlib.Path(tmp) / "bin"
        program = pathlib.Path(tmp) / "program"
        source = pathlib.Path(tmp) / "source"
        program.mkdir(parents=True, exist_ok=True)
        source.mkdir(parents=True, exist_ok=True)
        for name, blob in master.items():
            path = live / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
        fill_bridge(program, bnames, bblobs)
        check(bool(bnames), "в дереве не найдено файлов моста программы")
        watcher = "minigen_daemons.py"
        check(watcher in bnames,
              "в мосте программы нет надзирателя демонов: %s" % bnames[:5])

        # Папка демонов совпадает с эталоном, а мост — нет.
        drift = rollout.bridge_drift("origin/master", program / "app" / "bridge",
                                     names=bnames,
                                     reader=lambda n, r="origin/master": bblobs[n])
        states = {item["name"]: item["state"] for item in drift}
        check(all(item["state"] == "такой же" for item in drift),
              "свежий мост назван отставшим: %s"
              % [i for i in drift if i["state"] != "такой же"])

        bridge_dir = program / "app" / "bridge"
        (bridge_dir / watcher).write_bytes(
            (bridge_dir / watcher).read_bytes()
            + "# правка не доехала\n".encode("utf-8"))
        drift2 = rollout.bridge_drift("origin/master", bridge_dir,
                                      names=bnames,
                                      reader=lambda n, r="origin/master": bblobs[n])
        states2 = {item["name"]: item["state"] for item in drift2}
        check(states2.get(watcher) == "отстаёт",
              "изменённый файл моста не назван отставшим: %s"
              % states2.get(watcher))

        # Пропавший файл моста — тоже расхождение.
        (bridge_dir / watcher).unlink()
        drift3 = rollout.bridge_drift("origin/master", bridge_dir,
                                      names=bnames,
                                      reader=lambda n, r="origin/master": bblobs[n])
        states3 = {item["name"]: item["state"] for item in drift3}
        check(states3.get(watcher) == "нет",
              "потерянный файл моста не назван потерянным: %s"
              % states3.get(watcher))

        # Проверка целиком: папка демонов совпадает, мост отстал ⇒ сверка
        # говорит «отстаёт» и возвращает 1 (живой случай 07.12).
        fill_bridge(program, bnames, bblobs)
        (bridge_dir / watcher).write_bytes(
            (bridge_dir / watcher).read_bytes()
            + "# правка не доехала\n".encode("utf-8"))
        old = patch(rollout, live, program, source, master, bnames, bblobs)
        out = io.StringIO()
        argv = sys.argv
        try:
            sys.argv = ["minigen_rollout.py", "--check"]
            with contextlib.redirect_stdout(out):
                rc = rollout.main()
        finally:
            sys.argv = argv
            unpatch(rollout, old)
        text = out.getvalue()
        check(rc == 1,
              "--check вернул код %s, а мост отстал (ждали 1): %s" % (rc, text))
        check("мост программы" in text,
              "--check не сказал про мост программы: %s" % text)
        check(watcher in text,
              "--check не назвал отставший файл моста: %s" % text)
        check("пересобрать" in text,
              "--check не подсказал, что мост пересобирают: %s" % text)

    # ── 7) прибор, который ничего не видел, не имеет права говорить «в порядке» ─
    print("7) недоступный эталон моста — это «не проверено», а не «в порядке»")
    with tempfile.TemporaryDirectory() as tmp:
        live = pathlib.Path(tmp) / "bin"
        program = pathlib.Path(tmp) / "program"
        source = pathlib.Path(tmp) / "source"
        program.mkdir(parents=True, exist_ok=True)
        source.mkdir(parents=True, exist_ok=True)
        for name, blob in master.items():
            path = live / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
        fill_bridge(program, bnames, bblobs)

        # Эталон моста недоступен (например, shallow-клон без ref'а).
        old = patch(rollout, live, program, source, master, bnames, bblobs)
        rollout.bridge_names = lambda ref="origin/master": []
        out = io.StringIO()
        argv = sys.argv
        try:
            sys.argv = ["minigen_rollout.py", "--check"]
            with contextlib.redirect_stdout(out):
                rc = rollout.main()
        finally:
            sys.argv = argv
            unpatch(rollout, old)
        text = out.getvalue()
        check(rc == 1,
              "--check вернул код %s, а мост не проверен (ждали 1): %s" % (rc, text))
        check("не проверен" in text.lower(),
              "--check не сказал, что мост не проверен: %s" % text)
        check("в порядке" not in text,
              "--check сказал «в порядке», хотя мост не видел: %s" % text)

    if failures:
        print("❌ приёмка сверки боевого места: FAIL (%d)" % len(failures))
        return 1
    print("✅ приёмка сверки боевого места: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
