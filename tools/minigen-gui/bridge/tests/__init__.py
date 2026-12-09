"""Тесты моста «МиниГена».

⚠️ **Ничего на машине владельца не трогаем.** Все пути, куда пишут тесты,
подменяются на временные (см. `TEST_*` ниже и `setUp` в самих тестах).

⚠️ После рефакторинга (заказ владельца 08.12.2026) в мосте не осталось
реестра агентов (`minigen_agents`) — он жил ради «Агентов», «Генов» и
встроенной нейросети, а это всё вырезано. Поэтому страховка «реестр — всегда
временный» теперь не нужна: реестра в программе просто нет, и тест, который
писал бы в него, был бы тестом несуществующего модуля.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

BRIDGE_DIR = Path(__file__).resolve().parent.parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

#: Папка демонов на время тестов (иначе тест пошёл бы в боевую
#: `C:\\Users\\valstan\\bin`).
TEST_DAEMON_DIR = Path(tempfile.mkdtemp(prefix="minigen-daemons-tests-"))

#: Рабочее место агентов на время тестов (иначе тест мог бы писать в
#: `D:\\valstan\\REPO` — настоящую папку владельца).
TEST_WORKSPACE = Path(tempfile.mkdtemp(prefix="minigen-workspace-tests-"))
