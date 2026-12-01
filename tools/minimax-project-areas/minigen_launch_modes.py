# -*- coding: utf-8 -*-
r"""Режимы запуска агента на живой машине: переключатель, а не правка конфигов.

Запуск:
    python tools/minimax-project-areas/minigen_launch_modes.py --list
    python tools/minimax-project-areas/minigen_launch_modes.py --default tab
    python tools/minimax-project-areas/minigen_launch_modes.py --fleet --mode tab
    python tools/minimax-project-areas/minigen_launch_modes.py --shift --mode tab
    python tools/minimax-project-areas/minigen_launch_modes.py --area trener --mode desktop

Зачем инструмент. Промт КАРМАНА #471: «Применить режимы на машине … **в окне
видно, какой режим у каждой области** — без правки конфигов руками». То есть
режим ставится **тем же кодом, которым переключает окно**
(`minigen_launch.set_area_mode` / `set_default_mode`), а не руками в JSON.

⚠️ Выбор — **машинный**: режим области лежит в `mcode-project-areas.json`
(поле `launch`), режим по умолчанию — в настройках программы
(`agentLaunchMode`). На другом компьютере у владельца должны быть **свои**
области (канон 27.11) ⇒ в публичный репозиторий эти файлы не едут.

⚠️ Старый режим («свой десктоп») никуда не девается: `--mode desktop`
возвращает машину к нему, а код без настройки по умолчанию работает как раньше.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent

#: Мост программы: сначала **установленная** копия (её же крутит окно),
#: потом — репозиторная (когда программа ещё не переставлена).
BRIDGE_CANDIDATES = (
    Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
    / "Programs" / "МиниГен" / "app" / "bridge",
    REPO / "tools" / "minigen-gui" / "bridge",
)

#: Области **сменных каруселей** (каркас `matrica-night-carousel.py` и его
#: обёртки `minigen-night-carousel.py` / `sarafan-night-carousel.py`).
SHIFT_AREAS = ("minigen", "sarafan", "matricarmz", "matricarmz2")

#: Каталог с конфигами проектов круга (его пишет Управляющий флота).
FLEET_PROJECTS = Path(os.environ.get("FLEET_HOME", r"C:\Users\valstan\bin\fleet")) / "projects"


def load_bridge():
    """Мост программы (установленная копия или репозиторная)."""
    for folder in BRIDGE_CANDIDATES:
        script = folder / "minigen_launch.py"
        if not script.is_file():
            continue
        if str(folder) not in sys.path:
            sys.path.insert(0, str(folder))
        try:
            spec = importlib.util.spec_from_file_location(
                "minigen_launch_cli", str(script))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            return mod, folder
        except Exception:  # noqa: BLE001 — пробуем следующий
            continue
    raise SystemExit("не найден модуль программы «МиниГен» (minigen_launch.py)")


def fleet_areas() -> list[str]:
    """Области проектов круга (по конфигам Управляющего флота)."""
    out: list[str] = []
    try:
        for path in sorted(FLEET_PROJECTS.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            area = str(data.get("area") or "").strip()
            if area and area not in out:
                out.append(area)
    except (OSError, ValueError):
        pass
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list", action="store_true", help="показать режимы областей")
    parser.add_argument("--default", default="", help="режим по умолчанию для машины")
    parser.add_argument("--area", action="append", default=[], help="область")
    parser.add_argument("--mode", default="", help="режим (desktop / tab / headless)")
    parser.add_argument("--fleet", action="store_true", help="области круга флота")
    parser.add_argument("--shift", action="store_true", help="области сменных каруселей")
    args = parser.parse_args()

    launch, folder = load_bridge()
    out: dict = {"bridge": str(folder)}

    if args.default:
        result = launch.set_default_mode(args.default)
        out["default"] = result
        if result.get("error"):
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 1

    targets: list[str] = list(args.area or [])
    if args.fleet:
        targets += fleet_areas()
    if args.shift:
        targets += list(SHIFT_AREAS)
    seen: list[str] = []
    for slug in targets:
        if slug not in seen:
            seen.append(slug)

    if seen and args.mode:
        out["areas"] = []
        for slug in seen:
            result = launch.set_area_mode(slug, args.mode)
            out["areas"].append({"slug": slug, **result})
    if args.list or not seen:
        out["modes"] = launch.modes_view("")
        out["areas_modes"] = [
            {"slug": slug,
             "own": launch.area_mode(slug),
             "effective": launch.effective_mode(slug),
             "title": launch.mode_title(launch.effective_mode(slug))}
            for slug in _all_areas(launch)
        ]
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def _all_areas(launch) -> list[str]:
    """Все области машины (по машинному конфигу)."""
    import minigen_state as state
    try:
        cfg = state.read_projects()
    except Exception:  # noqa: BLE001
        return []
    return [str(item.get("slug") or "") for item in (cfg.get("projects") or [])
            if item.get("slug")]


if __name__ == "__main__":
    sys.exit(main())
