# -*- coding: utf-8 -*-
"""Правда о машине: нагрузка, кто чем грузит, стек Сарафана (заказ 30.11).

Стиль — unittest (его понимает гейт `python -m unittest discover`); pytest
такие тесты тоже собирает, так что файл работает в обоих прогонах.

Заказ владельца (30.11): «в МиниГене бардак… где искать правду непонятно…
нагрузку на комп бы где-то показывать, кто чем грузит комп… сарафан можно
показать насколько грузит… реально крутятся и работают там у него агенты или так
просто на бумажке написано что есть».

Проверка чистая: сбор процессов подменён, сети и PowerShell нет.

Запуск: python -m unittest discover -s bridge/tests -t .
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

import minigen_machine as machine  # noqa: E402


def _proc(pid, name, cmd, cpu=0, ram=0):
    """Процесс в том виде, как его отдаёт сбор."""
    return {"pid": pid, "name": name, "cmd": cmd, "cpu": cpu, "ram": ram}


def _snapshot(procs, ports=(), cpu=40, ram_total=16000, ram_free=2000):
    """Ответ моста, как его вернул бы сбор."""
    return {
        "cpu": cpu,
        "ram_total": ram_total,
        "ram_free": ram_free,
        "procs": list(procs),
        "ports": [{"port": p, "pid": pid} for p, pid in ports],
    }


class MachineSnapshotTest(unittest.TestCase):
    """Нагрузка, стек Сарафана и живые агенты — по подменённому сбору."""

    def _snap(self, procs, ports=(), **kwargs):
        with patch.object(machine, "_run_powershell",
                          return_value=_snapshot(procs, ports, **kwargs)):
            return machine.snapshot(core=None)

    # ── нагрузка ────────────────────────────────────────────────────────────
    def test_empty_report_is_unknown_not_zero(self):
        """Нет данных ⇒ «неизвестно»: молчаливые нули выглядели бы как «пусто»."""
        with patch.object(machine, "_run_powershell", return_value={}):
            snap = machine.snapshot(core=None)
        self.assertFalse(snap["load"]["known"])
        self.assertEqual(len(snap["sarafan"]["units"]), 8)
        self.assertEqual(snap["agents"], [])
        self.assertFalse(any(unit["alive"] for unit in snap["sarafan"]["units"]))

    def test_load_and_top_processes(self):
        snap = self._snap([
            _proc(10, "electron.exe", r'"C:\e.exe" --user-data-dir=C:\Users\v\.minimax-areas\p-trener\x', 30, 400),
            _proc(11, "python.exe", r"C:\Python\python.exe C:\bin\carousel\fleet_carousel.py", 12, 60),
        ], cpu=55, ram_total=16000, ram_free=1500)
        self.assertEqual(snap["load"]["cpu_percent"], 55)
        self.assertEqual(snap["load"]["ram_free_mb"], 1500)
        self.assertTrue(snap["load"]["known"])
        self.assertEqual(snap["load"]["top"][0]["pid"], 10)
        self.assertEqual(snap["load"]["by_area"][0]["area"], "p-trener")
        self.assertEqual(snap["load"]["by_area"][0]["ram_mb"], 400)

    # ── стек Сарафана ───────────────────────────────────────────────────────
    def test_sarafan_units_and_real_process(self):
        """Пускатель venv — не процесс: берём настоящий."""
        snap = self._snap([
            _proc(100, "python.exe", r"D:\sarafan\venv\Scripts\python.exe -m celery -A celery_app worker --queues=celery", 0, 2),
            _proc(101, "python.exe", r"C:\Python312\python.exe -m celery -A celery_app worker --queues=celery", 7, 55),
            _proc(102, "python.exe", r"C:\Python312\python.exe -m celery -A celery_app beat --pidfile=D:\x", 0, 12),
            _proc(103, "python.exe", r"C:\Python312\python.exe scripts\radar_intake_daemon.py", 0, 70),
            _proc(104, "python.exe", r"C:\Python312\python.exe scripts\vk_bot_daemon.py", 0, 20),
            _proc(105, "redis-server.exe", r"D:\sarafan\downloads\redis\redis-server.exe --port 6379", 0, 4),
            _proc(106, "postgres.exe", r"D:/valstan/REPO/sarafan/downloads/pgsql/bin/postgres.exe --forkchild=checkpointer", 2, 18),
        ], ports=[(8000, 900), (6379, 105)], cpu=30)
        units = {unit["name"]: unit for unit in snap["sarafan"]["units"]}
        self.assertEqual(len(units), 8)
        self.assertEqual(units["celery worker"]["pid"], 101)
        self.assertTrue(units["celery worker"]["alive"])
        self.assertTrue(units["celery beat"]["alive"])
        self.assertTrue(units["радар (intake)"]["alive"])
        self.assertTrue(units["вк-бот"]["alive"])
        self.assertEqual(units["redis"]["pid"], 105)
        self.assertTrue(units["веб (8000)"]["alive"])
        self.assertTrue(units["postgres (локальный)"]["alive"])

    def test_dead_unit_is_visible_as_dead(self):
        """Мёртвый юнит виден мёртвым, а не прячется."""
        snap = self._snap([_proc(1, "python.exe", "C:\\Python\\python.exe other.py")])
        units = {unit["name"]: unit for unit in snap["sarafan"]["units"]}
        self.assertFalse(units["celery beat"]["alive"])
        self.assertEqual(units["celery beat"]["pid"], 0)


if __name__ == "__main__":
    unittest.main()
