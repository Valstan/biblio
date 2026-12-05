# -*- coding: utf-8 -*-
"""Приёмка: резервный тоннель находится и поднимается (живой случай 05.12).

Живой случай: в журнале каждые три минуты — «резерв не поднялся (нет своего
тоннеля (C:\\Users\\valstan\\vpn\\xray26327\\xtunnel.exe)) — при смерти Happ
переключаться будет некуда». Поломок было **две**, и обе молчаливые:

1. **путь**: ядро лежит прямо в `vpn\\xtunnel.exe` (так его поднимает и скрипт
   владельца `vpn\\start-tunnel.ps1`), а код искал `vpn\\xray26327\\xtunnel.exe`
   — папки такой нет ⇒ «нет своего тоннеля»;
2. **аргументы**: ядро — это **Xray**, а ему нужна подкоманда `run -c <конфиг>`,
   а не `-config <конфиг>`. Со старыми аргументами он печатает справку и
   выходит ⇒ тоннель «не поднялся» даже с правильным путём.

Проверяем на настоящем модуле (во временном каталоге, без старта настоящего
тоннеля):

1. ядро находится там, где оно лежит сейчас (`<папка>\\xtunnel.exe`);
2. прежняя раскладка (`<папка>\\xray26327\\xtunnel.exe`) тоже находится;
3. запуск идёт как `run -c <конфиг>` (а не `-config`);
4. ядра нет ⇒ честная ошибка «нет своего тоннеля», а не тишина.

Запуск: python tools/minimax-project-areas/test_reserve_tunnel.py
"""
import importlib.util
import pathlib
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent


def load_netwatch():
    spec = importlib.util.spec_from_file_location(
        "nw_reserve_under_test", str(HERE / "minimax-netwatch.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.argv = ["x"]
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    nw = load_netwatch()
    ok = True

    def check(name, got, want):
        nonlocal ok
        good = got == want
        ok = ok and good
        print("%s %s: %r (ждали %r)" % ("[ок]" if good else "[!!]", name, got, want))

    def check_true(name, value):
        check(name, bool(value), True)

    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        config = root / "config.json"
        config.write_text("{}", encoding="utf-8")

        # ядро лежит прямо в папке (как у владельца сейчас)
        (root / "xtunnel.exe").write_bytes(b"MZ")
        nw.RESERVE_DIR = root
        nw.RESERVE_CONFIG = config
        nw.RESERVE_XRAY_CANDIDATES = (root / "xtunnel.exe",
                                       root / "xray26327" / "xtunnel.exe")

        # 1) текущая раскладка — ядро прямо в папке
        check("ядро в папке найдено", nw.reserve_xray(), root / "xtunnel.exe")

        # 2) прежняя раскладка (в подпапке) тоже находится
        (root / "xtunnel.exe").unlink()
        (root / "xray26327").mkdir()
        (root / "xray26327" / "xtunnel.exe").write_bytes(b"MZ")
        check("ядро в подпапке найдено", nw.reserve_xray(),
              root / "xray26327" / "xtunnel.exe")

        # 3) запуск: `run -c <конфиг>` (Xray требует подкоманду)
        (root / "xtunnel.exe").write_bytes(b"MZ")
        launched = {}
        original_popen = nw.subprocess.Popen
        original_run = nw.subprocess.run
        original_log = nw.core.log

        def fake_popen(args, **kwargs):
            launched["args"] = list(args)
            return object()

        def fake_run(args, **kwargs):
            launched["kill"] = list(args)
            return object()

        nw.subprocess.Popen = fake_popen
        nw.subprocess.run = fake_run
        nw.core.log = lambda *a, **k: None
        try:
            nw._restart_reserve_tunnel()
            args = launched.get("args") or []
            check("запуск: подкоманда run", args[1:2], ["run"])
            check("запуск: ключ -c", args[2:3], ["-c"])
            check("запуск: конфиг", args[3:4], [str(config)])
            check("запуск: путь к ядру", args[0:1], [str(root / "xtunnel.exe")])

            # 4) ядра нет ⇒ честная ошибка, а не тишина
            nw.RESERVE_XRAY_CANDIDATES = (root / "нет-такого.exe",)
            (root / "xtunnel.exe").unlink()
            (root / "xray26327" / "xtunnel.exe").unlink()
            nw.port_listening = lambda port: False
            nw._wait_port = lambda port, timeout=30: False
            res = nw.ensure_reserve()
            check("без ядра — не ок", res.get("ok"), False)
            check_true("без ядра — понятно, что искали",
                       "нет своего тоннеля" in str(res.get("why") or ""))
        finally:
            nw.subprocess.Popen = original_popen
            nw.subprocess.run = original_run
            nw.core.log = original_log

    if ok:
        print("✅ приёмка резервного тоннеля: PASS")
        return 0
    print("❌ приёмка резервного тоннеля: FAIL")
    return 1


if __name__ == "__main__":
    sys.exit(main())
