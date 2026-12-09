# -*- coding: utf-8 -*-
"""Тест: подсказка архива (ARCHIVE_HINT) собирается при любом числе `%d`.

Живой дефект (08.12.2026, 21:11–21:17, `%LOCALAPPDATA%\\mcode-web\\minigen-carousel.log`):

    ОШИБКА прохода: TypeError('not enough arguments for format string')

Причина: `build_prompt()` подставлял id промта в подсказку как
`ARCHIVE_HINT % prompt_id` — **одним** аргументом, а в подсказке полосы
«МиниГен» (`minigen-night-carousel.py`) плейсхолдеров **два**: раздел `biblio`
и раздел `MiniGen` на переходе. Python не хватает аргументов ⇒ промт не
собирался, полоса падала на каждом проходе.

Тот же узел хрупкий и в другую сторону: у полосы, у которой подсказка вообще
без `%d` (`project_carousel.py`), вызов `% prompt_id` упал бы с «not all
arguments converted».

Теперь подстановка — явная замена (`fill_prompt_id`), поэтому подсказка
работает при 0, 1, 2 и более плейсхолдерах.

Проверяем:
 1. `fill_prompt_id` подставляет id и не оставляет `%d`;
 2. `build_prompt` собирает промт с подсказкой, где `%d` ноль, один и два;
 3. в подсказках **всех** полос репозитория после подстановки не остаётся `%d`
    (иначе промт уедет с неподставленным плейсхолдером).

Запуск: python3 tools/minimax-project-areas/test_archive_hint_formatting.py
"""
from __future__ import annotations

import importlib.util
import pathlib
import re
import sys
import unittest

HERE = pathlib.Path(__file__).resolve().parent
CAROUSEL = HERE / "carousel"
CORE = CAROUSEL / "matrica-night-carousel.py"   # общий каркас карусели

#: Полосы, у которых своя подсказка архива.
BAND_FILES = ("minigen-night-carousel.py", "matrica-night-carousel.py",
              "project_carousel.py", "sarafan-night-carousel.py")


def load_module(name: str, path: pathlib.Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ArchiveHintFormattingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.core = load_module("carousel_core_test", CORE)

    def test_fill_prompt_id_replaces_placeholders(self) -> None:
        """Явная замена: 0, 1 и 2 плейсхолдера — без исключений."""
        self.assertEqual(self.core.fill_prompt_id("без id", 7), "без id")
        self.assertEqual(self.core.fill_prompt_id("id %d", 7), "id 7")
        self.assertEqual(self.core.fill_prompt_id("a %d b %d", 7), "a 7 b 7")

    def test_no_placeholder_left_after_fill(self) -> None:
        """После подстановки символов `%d` не остаётся."""
        text = self.core.fill_prompt_id("x %d y %d", 42)
        self.assertNotIn("%d", text)
        self.assertIn("42", text)

    def test_build_prompt_survives_hint_with_two_placeholders(self) -> None:
        """Живой случай: два `%d` в подсказке ⇒ промт должен собраться."""
        original = self.core.ARCHIVE_HINT
        self.core.ARCHIVE_HINT = (
            "10. АРХИВ ПРОМТА — раздел `biblio`: {\"id\":%d,\"archived\":true}; "
            "старые промты в `MiniGen`: {\"id\":%d,\"archived\":true}.")
        try:
            lane = {"n": 1, "title": "МиниГен (разработка)",
                    "folder": r"D:\valstan\REPO\biblio-mg2"}
            text = self.core.build_prompt(lane, 123, "ТЕЛО ПРОМТА")
        finally:
            self.core.ARCHIVE_HINT = original
        self.assertIn("ТЕЛО ПРОМТА", text)
        self.assertNotIn("%d", text)
        self.assertIn("123", text)

    def test_build_prompt_survives_hint_without_placeholder(self) -> None:
        """Подсказка без `%d` тоже должна собираться (полоса-универсал)."""
        original = self.core.ARCHIVE_HINT
        self.core.ARCHIVE_HINT = "9. АРХИВ ПРОМТА — подтверждается слитым PR."
        try:
            lane = {"n": 1, "title": "t", "folder": r"D:\valstan\REPO\biblio-mg2"}
            text = self.core.build_prompt(lane, 5, "ТЕЛО")
        finally:
            self.core.ARCHIVE_HINT = original
        self.assertIn("ТЕЛО", text)

    def test_band_hints_have_no_unfilled_placeholder(self) -> None:
        """В подсказках всех полос после подстановки не остаётся `%d`.

        Полоса, у которой своей подсказки нет (например, «Сарафан»), берёт
        базовую из каркаса — её пропускаем.
        """
        checked = 0
        for name in BAND_FILES:
            path = CAROUSEL / name
            if not path.is_file():
                continue
            source = path.read_text(encoding="utf-8")
            hints = re.findall(r'ARCHIVE_HINT\s*=\s*(?:r?)"""(.*?)"""', source, re.S)
            hints += re.findall(r'ARCHIVE_HINT\s*=\s*\((.*?)\)\s*$', source, re.S | re.M)
            if not hints:
                continue          # своей подсказки нет — берёт базовую
            checked += 1
            for hint in hints:
                filled = self.core.fill_prompt_id(hint, 123)
                self.assertNotIn("%d", filled,
                                 "%s: в подсказке остался неподставленный %%d" % name)
        self.assertGreaterEqual(checked, 2,
                                "ожидались подсказки минимум у двух полос")


if __name__ == "__main__":
    unittest.main(verbosity=2)
