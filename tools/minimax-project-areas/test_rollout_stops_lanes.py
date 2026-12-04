"""Раскатка перезапускает полосы смены — иначе правка не доезжает.

⚠️ **Живой случай 05.12**: полоса смены — **долгоживущий** процесс (её
поднимает смотритель, только если она не жива). Раскатка меняла файлы, но
полоса продолжала работать на **старом** коде: окна от `gh` и поток запросов
оставались, хотя код на диске был новый.

Проверяем:

- в списке остановки — только **рабочие** процессы полос;
- одноразовые проходы (`--once`) и отчёты (`--status`) не трогаем;
- чужие процессы (не полосы) не трогаем.

Запуск: python tools/minimax-project-areas/test_rollout_stops_lanes.py
"""

from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load_rollout():
    spec = importlib.util.spec_from_file_location(
        "rollout_under_test", str(HERE / "minigen_rollout.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rollout = _load_rollout()


class RolloutStopsLanesTest(unittest.TestCase):
    """Раскатка останавливает рабочие процессы полос."""

    def test_worker_is_stopped(self) -> None:
        """Рабочий процесс полосы — в списке остановки."""
        procs = [
            (101, r"python C:\Users\valstan\bin\carousel\minigen-night-carousel.py"),
        ]
        self.assertEqual(rollout.lane_workers_to_stop(procs), [101])

    def test_one_pass_is_not_stopped(self) -> None:
        """Одноразовый проход не трогаем."""
        procs = [
            (102, r"python C:\Users\valstan\bin\carousel\minigen-night-carousel.py --once"),
        ]
        self.assertEqual(rollout.lane_workers_to_stop(procs), [])

    def test_report_is_not_stopped(self) -> None:
        """Отчёт (`--status`) не трогаем."""
        procs = [
            (103, r"python C:\Users\valstan\bin\carousel\matrica-night-carousel.py --status"),
        ]
        self.assertEqual(rollout.lane_workers_to_stop(procs), [])

    def test_watch_mode_is_stopped(self) -> None:
        """Режим «--watch» (смотритель полосы) — рабочий процесс, его тоже."""
        procs = [
            (104, r"python C:\Users\valstan\bin\carousel\minigen-night-carousel.py --watch"),
        ]
        self.assertEqual(rollout.lane_workers_to_stop(procs), [104])

    def test_others_are_not_stopped(self) -> None:
        """Чужие процессы (демоны, менеджер) не трогаем."""
        procs = [
            (105, r"python C:\Users\valstan\bin\minimax-netwatch.py"),
            (106, r"pythonw C:\Users\valstan\AppData\Local\Programs\МиниГен\app\bridge\minigen_bridge.py --daemon"),
            (107, r"python C:\Users\valstan\bin\carousel\night_watchdog.py"),
        ]
        self.assertEqual(rollout.lane_workers_to_stop(procs), [])


if __name__ == "__main__":
    unittest.main()
