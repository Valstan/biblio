#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Ночная карусель «МиниГена» — та же машина, что и у Матрицы РМЗ, но свой проект.

Заказ владельца (26.11.2026, ночь): «запусти агента "МиниГен (разработка)" и давай ему
промты по кругу также как для проекта Матрица РМЗ… гоняй его всю ночь, пока промты для
Минигена не закончатся».

Каркас один — `matrica-night-carousel.py` (карусель: новая сессия → промт → проверка
выполнения → закрытие → архив сессии → следующий промт). Здесь переопределены только
проектные величины:

  * полоса одна — рабочая папка `D:\\valstan\\REPO\\biblio-mg2` (worktree репозитория
    `biblio`), репозиторий для проверки «сделан» — `Valstan/biblio`;
  * **раздел КАРМАНА — раздел области программы** (промт #1191): полоса берёт задания
    оттуда же, куда пишет программа свои сбои, и архивирует их там же.

Единый источник (промт КАРМАНА #1191, 04.12)
--------------------------------------------

Живой случай: программа записывает свои аварии в раздел **области программы**
(`_basket_section` в мосте: раздел берётся из поля `karman` области `minigen`
конфига областей ⇒ `biblio`), а полоса читала устаревший раздел `MiniGen`. Разные
разделы ⇒ авария лежала в корзине с 03.12 19:26, и её никто не брал — ровно тот
случай, на который жалуется владелец («задания копились, потому что полоса не видела
причину»).

Теперь обе стороны берут раздел **из одного места** — из конфига областей:

  * программа пишет сбои в раздел своей области;
  * полоса читает и архивирует раздел своей области (тот же слаг ⇒ тот же раздел).

Старый раздел `MiniGen` — **на переход**: он читается и архивируется, пока в нём
есть живые промты (в очереди полосы висели #1189–#1191 — терять их нельзя), но новые
задания туда не кладут. Когда старый раздел опустеет, он перестанет давать полосе
что-либо сам — переход закрывается сам собой.

⚠️ **Архив — в том разделе, где лежит промт.** Раздел определяется токеном: чужой
токен ⇒ 403, промт не из этого раздела ⇒ 404. Поэтому разделы пробуются по очереди
(основной, потом старый), и первый ответивший 200 — и есть нужный.

Источники промтов: канал Мозга (`PROMPTS_INGEST_SECRET`), а при его молчании —
канал раздела (своим токеном). Для обоих разделов.

Запуск:
    python C:\\Users\\valstan\\bin\\minigen-night-carousel.py            # демон
    python C:\\Users\\valstan\\bin\\minigen-night-carousel.py --status   # отчёт
    python C:\\Users\\valstan\\bin\\minigen-night-carousel.py --watch    # смотритель
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BIN = Path(r"C:\Users\valstan\bin")
LOCAL = Path(os.environ.get("LOCALAPPDATA", r"C:\Users\valstan\AppData\Local")) / "mcode-web"

# ── каркас карусели (один на все проекты)
_spec = importlib.util.spec_from_file_location("carousel_core", str(Path(__file__).resolve().parent / "matrica-night-carousel.py"))
core = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(core)

# ────────────────────────────────────────────────────────── раздел КАРМАНА полосы

#: Слаг области полосы. Он же — область программы (`modelArea` в настройках
#: программы): программа пишет свои сбои в раздел **этой** области.
AREA_SLUG = "minigen"

#: Раздел по умолчанию, если конфиг областей не прочитан (или в нём нет области).
DEFAULT_SECTION = "biblio"

#: Старый раздел полосы: читается и архивируется, пока в нём есть живые промты
#: (переход, промт #1191). Новые задания туда не кладут.
LEGACY_SECTIONS = ("MiniGen",)


#: Откуда взят раздел полосы: ``config`` (конфиг областей) | ``default`` (запасной).
SECTION_SOURCE = "config"


def area_section(slug: str = AREA_SLUG) -> str:
    """Раздел КАРМАНА области полосы — тот же, куда пишет программа.

    ⚠️ **Единый источник** (промт #1191): и программа, и полоса берут раздел из
    одного места — конфига областей (поле `karman` области). Раньше полоса читала
    устаревший раздел `MiniGen`, а программа писала сбои в раздел области
    (`biblio`) ⇒ авария висела в корзине, и её никто не брал.

    Конфиг областей — **машинный** (канон владельца 27.11): его читает сама
    программа и он же пишется ею. Нет конфига ⇒ запасной раздел; полоса пишет
    об этом в журнал при старте (молча расходиться с программой нельзя).
    """
    global SECTION_SOURCE
    try:
        for area in core.core.areas():
            if str(area.get("slug") or "") == slug:
                name = str(area.get("karman") or "").strip()
                if name:
                    SECTION_SOURCE = "config"
                    return name
    except Exception:  # noqa: BLE001 — конфиг не прочитан — запасной раздел
        pass
    SECTION_SOURCE = "default"
    return DEFAULT_SECTION


def section_keys(section: str) -> Path:
    """Каталог ключей раздела: ``~/.{раздел}-keys`` (в нижнем регистре).

    Правило machine-wide: `biblio` → `.biblio-keys`, `MiniGen` → `.minigen-keys`,
    `MatricaRMZ` → `.matricarmz-keys` — **с точкой в начале**. Токен раздела лежит
    именно там: токен закреплён за **именем** раздела, чужой токен ⇒ 403.

    ⚠️ Живой случай 04.12: без точки получалось `biblio-keys` — токена там нет, и
    канал раздела молчал бы («нет токена»), а полоса считала бы, что раздел пуст.
    """
    name = str(section or "").strip().lower()
    return Path.home() / (".%s-keys" % name if name else ".keys")


#: Раздел области полосы (основной источник заданий).
PRIMARY_SECTION = area_section()

#: Разделы, которые полоса читает: основной + старый (на переход).
SECTIONS = (PRIMARY_SECTION,) + LEGACY_SECTIONS

# ── проектные величины «МиниГена»
core.PROJECT = PRIMARY_SECTION
core.REPO = "Valstan/biblio"
core.KEYS = section_keys(PRIMARY_SECTION)
core.STATE = LOCAL / "minigen-carousel-state.json"
core.LOG = LOCAL / "minigen-carousel.log"
core.LANES = [{
    "n": 1, "slug": "minigen", "title": "МиниГен (разработка)",
    # СВОЁ дерево для полосы (ADR-0011): `biblio-minigen` делят с сессией
    # владельца — там идёт приёмка окна, и два писателя в одном дереве
    # пересекаются. `biblio-mg2` — отдельный worktree репозитория `biblio`.
    "folder": r"D:\valstan\REPO\biblio-mg2",
    "queue": [90, 92, 94, 96, 98, 100, 122, 129, 130, 131, 132],
}]
core.RESERVE = []
core.CONFLICT_PAIRS = set()
core.HOT_FILES = {
    90: ["tools/minigen-gui/src/renderer/src/tabs/ChatTab.tsx",
         "tools/minigen-gui/src/renderer/src/api.ts",
         "tools/minigen-gui/src/main/index.ts", "tools/minigen-gui/src/main/bridge.ts"],
    92: ["tools/minigen-gui/bridge/minigen_state.py",
         "tools/minigen-gui/src/main/index.ts", "tools/minigen-gui/src/main/bridge.ts"],
    94: ["tools/minigen-gui/src/shared/types.ts",
         # ⚠️ 28.11: «Области» и «Агенты» сведены в одну вкладку — файла
         # `AreasTab.tsx` больше нет.
         "tools/minigen-gui/src/renderer/src/tabs/AgentsTab.tsx"],
    96: ["tools/minimax-project-areas/minimax-sessionwatch.py",
         "tools/minimax-project-areas/minigen_core.py",
         "tools/minimax-project-areas/minigen_rollout.py"],
    98: ["tools/minigen-gui/bridge/minigen_clone.py",
         "tools/minigen-gui/bridge/minigen_lineage.py"],
    100: ["karman/app/api/prompts/section/route.ts",
          "karman/lib/prompts/section-auth.ts",
          "karman/lib/ecosystem/runtime-secrets.ts",
          "karman/lib/ecosystem/vault-client.ts"],
    122: ["tools/minigen-gui/src/renderer/src/tabs/AgentsTab.tsx",
          "tools/minigen-gui/src/shared/types.ts"],
    129: ["tools/minigen-gui/bridge/minigen_agent.py",
          "tools/minigen-gui/src/renderer/src/tabs/ChatTab.tsx",
          "tools/minigen-gui/bridge/minigen_code.py",
          "tools/minigen-gui/src/renderer/src/App.tsx"],
    130: ["tools/minigen-gui/bridge/minigen_clone.py",
          "tools/minigen-gui/bridge/minigen_lineage.py",
          "tools/minigen-gui/bridge/minigen_state.py",
          "tools/minigen-gui/src/shared/types.ts"],
    131: ["tools/minigen-gui/bridge/minigen_genes.py",
          "tools/minigen-gui/bridge/minigen_clone.py",
          "tools/minigen-gui/src/renderer/src/api.ts",
          "tools/minigen-gui/tools/minigen-gui/install.ps1"],
    132: ["tools/minigen-gui/bridge/minigen_agents.py",
          "tools/minigen-gui/bridge/minigen_agent.py",
          "tools/minigen-gui/bridge/minigen_tools.py",
          "tools/minigen-gui/src/shared/types.ts"],
}
core.ARCHIVE_HINT = r"""10. АРХИВ ПРОМТА — по факту выполнения (архив = «сделано»). Раздел полосы — `biblio`
    (раздел области программы; туда же пишет программа свои сбои). Токен раздела:
    $env:PROMPTS_TOKEN_BIBLIO = (Get-Content "$env:USERPROFILE\.biblio-keys\prompts-token" -Raw).Trim()
    $env:KARMAN_URL = (Get-Content "$env:USERPROFILE\.biblio-keys\vault-url" -Raw).Trim()
    $env:HTTP_PROXY=''; $env:HTTPS_PROXY=''; $env:ALL_PROXY=''; $env:NO_PROXY='*'
    Invoke-RestMethod -Method Post -Uri "$env:KARMAN_URL/api/prompts/section" -Headers @{Authorization="Bearer $env:PROMPTS_TOKEN_BIBLIO"} -ContentType 'application/json' -Body '{"project":"biblio","id":%d,"archived":true}'
    (200 = промт в архиве; 503 = канал не настроен; 403 = не тот раздел; 404 = такого промта в разделе
    `biblio` нет — старые промты полосы лежат в разделе `MiniGen` (переход): там свой токен
    `PROMPTS_TOKEN_MINIGEN` из `.minigen-keys` и `{"project":"MiniGen","id":%d,"archived":true}`.)"""

#: У репозитория `biblio` ветка по умолчанию — `master` (не `main`).
core.BASE_BRANCH = "origin/master"
core.BASE_BRANCH_SHORT = "master"

#: Смотритель должен поднимать ЭТОТ скрипт, а не базовый каркас.
core.SCRIPT_PATH = Path(__file__).resolve()


# ── источник промтов: разделы полосы
def _brain_secrets() -> dict:
    out = {}
    try:
        raw = (Path.home() / ".brain_matrica" / "secrets.env").read_text(encoding="utf-8")
    except OSError:
        return out
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _brain_section(section: str, archived: bool = False):
    """Раздел через канал Мозга (`PROMPTS_INGEST_SECRET`): читает библиотеку."""
    sec = _brain_secrets()
    base = (sec.get("PROMPTS_URL") or "").rstrip("/")
    token = sec.get("PROMPTS_INGEST_SECRET") or ""
    if not base or not token:
        return None
    url = base + "/api/prompts?project=%s%s" % (
        urllib.parse.quote(section, safe=""),
        "&archived=1" if archived else "")
    req = urllib.request.Request(url)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001
        return None


def read_section(section: str, archived: bool = False):
    """Промты раздела — **его собственным токеном** (канал раздела).

    Отдельный токен на раздел не из каприза: раздел в сервисе определяется
    токеном, чужой токен ⇒ 403, а промт не из этого раздела ⇒ 404.
    """
    keys = section_keys(section)
    token = core._read(keys / "prompts-token")
    base = core._read(keys / "vault-url")
    if not token or not base:
        core.log("КАРМАН: нет токена/адреса в %s" % keys)
        return None
    url = base.rstrip("/") + "/api/prompts/section?project=%s%s" % (
        urllib.parse.quote(section, safe=""),
        "&archived=1" if archived else "")
    req = urllib.request.Request(url)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    try:
        with core._opener().open(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:  # noqa: BLE001
        core.log("КАРМАН: раздел %s не прочитан (%s)" % (section, exc))
        return None


def karman_section(archived: bool = False):
    """Промты разделов полосы: основной (раздел области) + старый (на переход).

    Старый раздел ещё не пуст, а его задания терять нельзя (живой случай
    04.12: в очереди полосы висели #1189–#1191). Поэтому промты обоих
    разделов — в одном списке; когда старый раздел опустеет, он перестанет
    давать полосе что-либо сам.
    """
    prompts = []
    seen = set()
    for section in SECTIONS:
        data = _brain_section(section, archived=archived)
        if data is None:
            data = read_section(section, archived=archived)
        for item in (data or {}).get("prompts") or []:
            if not isinstance(item, dict):
                continue
            pid = int(item.get("id") or 0)
            if not pid or pid in seen:
                continue
            seen.add(pid)
            prompts.append(item)
    if not prompts:
        return None
    return {"project": PRIMARY_SECTION, "prompts": prompts}


def archive_in_section(section: str, prompt_id: int) -> tuple:
    """Архив промта в разделе. (сделано, причина)."""
    keys = section_keys(section)
    token = core._read(keys / "prompts-token")
    base = core._read(keys / "vault-url")
    if not token or not base:
        return False, "нет токена/адреса в %s" % keys
    body = json.dumps({"project": section, "id": int(prompt_id),
                       "archived": True}).encode("utf-8")
    req = urllib.request.Request(base.rstrip("/") + "/api/prompts/section",
                                 data=body, method="POST")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    req.add_header("Content-Type", "application/json")
    try:
        with core._opener().open(req, timeout=30) as resp:
            return resp.status == 200, "HTTP %s" % resp.status
    except urllib.error.HTTPError as exc:
        return False, "HTTP %s" % exc.code
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def karman_archive(prompt_id: int) -> bool:
    """Архив промта — **в том разделе, где он лежит**.

    Разделы пробуются по очереди (основной, потом старый): первый, кто
    ответил 200, и есть нужный. Никто не ответил ⇒ архив не проставлен (промт
    остаётся живым — это видно, а не теряется молча).
    """
    for section in SECTIONS:
        ok, why = archive_in_section(section, prompt_id)
        if ok:
            core.log("КАРМАН: промт #%s архивирован в разделе %s" % (prompt_id, section))
            return True
        core.log("КАРМАН: архив промта #%s в разделе %s не прошёл (%s)"
                 % (prompt_id, section, why))
    return False


core.karman_section = karman_section
core.karman_archive = karman_archive


def worker_alive() -> bool:
    """Жив ли рабочий процесс именно этой карусели («МиниГен», не «Матрица»)."""
    ps = ("(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
          "Where-Object { $_.CommandLine -like '*minigen-night-carousel*' -and "
          "$_.CommandLine -notlike '*--watch*' -and "
          "$_.ProcessId -ne %d } | Measure-Object).Count" % os.getpid())
    try:
        # ⚠️ CREATE_NO_WINDOW обязателен: карусель идёт **без консоли**, а
        # дочерний powershell без этого флага получает свою ⇒ на экране
        # мигает окно, которое тут же закрывается (жалоба владельца 08.12).
        proc = core.subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                                   capture_output=True, text=True, timeout=90,
                                   creationflags=getattr(core.subprocess,
                                                        "CREATE_NO_WINDOW", 0))
    except Exception:  # noqa: BLE001
        return True
    for line in (proc.stdout or "").splitlines():
        line = line.strip()
        if line.isdigit():
            return int(line) > 0
    return True


core.worker_alive = worker_alive


if __name__ == "__main__":
    core.log("КАРУСЕЛЬ: полоса «МиниГена» читает раздел «%s» (область %s, источник: %s); "
             "старый раздел на переход: %s"
             % (PRIMARY_SECTION, AREA_SLUG, SECTION_SOURCE,
                ", ".join(LEGACY_SECTIONS) or "—"))
    sys.exit(core.main())
