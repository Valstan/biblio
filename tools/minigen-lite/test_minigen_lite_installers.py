# -*- coding: utf-8 -*-
"""Приёмка установщиков лайт-версии МиниГена (PowerShell).

Заказ владельца 09.12.2026 (аварийный восстановительный контур) держит на
машине **задачу планировщика** `MiniGen-Lite-Rescue`. Ставится она файлом
`install-rescue.ps1` — и вот тут живёт класс дефекта, который CI не ловил:

**живой случай 10.12.2026:** `install-rescue.ps1` начинался Python-овской
строкой-докстрингом (тройные кавычки) ⇒ PowerShell 5.1 не мог его разобрать ⇒
установщик падал с `ParserError`, задача планировщика **не создавалась**, а
всё выглядело так, будто «установили». Плюс файл был без BOM ⇒ даже
разобравшись, PowerShell 5.1 печатал бы кириллицу абракадаброй.

Поэтому приёмка проверяет три вещи:

1. **каждый** `.ps1` лайт-версии — UTF-8 **с BOM** (кириллица читается
   правильно в PowerShell 5.1);
2. в них **нет** Python-овского докстринга (и вообще ничего, что PowerShell
   не понимает);
3. они **разбираются** парсером PowerShell без единой ошибки (если
   интерпретатор есть — на Windows это всегда; на Linux-агенте CI — `pwsh`).

И отдельно — контракт самого восстановителя: имя задачи, период повтора
(раз в 5 минут = частота пульса), запуск без окна консоли (`pythonw`) и
команда `--once` из **раскатанного** каталога
(`%LOCALAPPDATA%\\Programs\\minigen-lite`), а не из дерева репозитория.

Запуск:

    python tools\\minigen-lite\\test_minigen_lite_installers.py
"""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

_HERE = Path(__file__).resolve().parent

#: Все установщики лайт-версии — их ровно три, и каждый ставится на машину.
INSTALLERS = ("install.ps1", "install-autostart.ps1", "install-rescue.ps1")


def _ps_exe() -> str | None:
    """Интерпретатор PowerShell (если есть) — Windows или PowerShell Core."""
    for name in ("pwsh", "powershell"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def _parse_errors(path: Path) -> list[str] | None:
    """Ошибки разбора `.ps1` парсером PowerShell (`None` — парсера нет)."""
    exe = _ps_exe()
    if not exe:
        return None
    script = (
        "$errs = $null; "
        "[System.Management.Automation.Language.Parser]::ParseFile("
        "'" + str(path).replace("'", "''") + "', [ref]$null, [ref]$errs) | Out-Null; "
        "$errs | ForEach-Object { $_.Message }"
    )
    try:
        res = subprocess.run([exe, "-NoProfile", "-Command", script],
                             capture_output=True, text=True, encoding="utf-8",
                             errors="replace", timeout=120)
    except (OSError, subprocess.SubprocessError):
        return None
    return [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]


class InstallerSyntaxTests(unittest.TestCase):
    """Установщик должен **запускаться** — иначе задача не ставится."""

    def test_installers_have_utf8_bom(self) -> None:
        """Кириллица в PowerShell 5.1 читается только с BOM."""
        for name in INSTALLERS:
            with self.subTest(installer=name):
                raw = (_HERE / name).read_bytes()
                self.assertTrue(raw.startswith(b"\xef\xbb\xbf"),
                                "%s: нет BOM — PowerShell 5.1 прочитает "
                                "кириллицу как ANSI" % name)

    def test_installers_have_no_python_docstring(self) -> None:
        """Python-овский докстринг в `.ps1` — это ParserError (живой случай)."""
        for name in INSTALLERS:
            with self.subTest(installer=name):
                text = (_HERE / name).read_text(encoding="utf-8-sig")
                self.assertNotIn('"""', text,
                                 "%s: докстринг Python в PowerShell-скрипте" % name)

    def test_installers_parse_without_errors(self) -> None:
        """Парсер PowerShell — ни одной ошибки (или парсера нет: пропуск)."""
        for name in INSTALLERS:
            with self.subTest(installer=name):
                errors = _parse_errors(_HERE / name)
                if errors is None:
                    self.skipTest("интерпретатор PowerShell не найден")
                self.assertEqual([], errors,
                                 "%s: PowerShell не разбирает файл" % name)


class RescueTaskContractTests(unittest.TestCase):
    """Контракт задачи `MiniGen-Lite-Rescue` — как её ставит скрипт."""

    def setUp(self) -> None:
        self.text = (_HERE / "install-rescue.ps1").read_text(encoding="utf-8-sig")

    def test_task_name(self) -> None:
        self.assertIn("'MiniGen-Lite-Rescue'", self.text)

    def test_repeats_every_five_minutes(self) -> None:
        """Частота задачи = частота пульса (раз в 5 минут)."""
        self.assertIn("[int]$EveryMinutes = 5", self.text)
        self.assertIn("-RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes)",
                      self.text)

    def test_runs_rescue_once_without_console(self) -> None:
        """`pythonw.exe ... --once` — без окна консоли, один проход за раз."""
        self.assertIn("minigen_lite_rescue.py", self.text)
        self.assertIn("--once", self.text)
        self.assertIn("pythonw.exe", self.text)
        self.assertNotIn("minimax-autheal.py", self.text)

    def test_runs_from_installed_catalog(self) -> None:
        """Задача запускает **раскатанный** восстановитель, а не файл из репозитория."""
        self.assertIn(r"Programs\minigen-lite", self.text)

    def test_status_is_read_only(self) -> None:
        """`-Status` обещан установщиком — и он есть (только чтение)."""
        self.assertIn("[switch]$Status", self.text)
        self.assertIn("Get-ScheduledTaskInfo", self.text)

    def test_no_admin_rights_needed(self) -> None:
        """Запуск от пользователя, без прав администратора."""
        self.assertIn("-RunLevel Limited", self.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
