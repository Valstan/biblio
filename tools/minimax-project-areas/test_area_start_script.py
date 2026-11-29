# -*- coding: utf-8 -*-
r"""Приёмка: скрипт запуска области не роняется и кладёт вход **под свой ключ**.

Живой случай 29.11 (машина владельца):

- в списке областей (`mcode-project-areas.json`) **потерялся** ключ
  `authTemplate` — список областей это локальная вещь машины, и он
  переписывается программой;
- `mcode-project-start.ps1` делал `Join-Path $cfg.authTemplate ...` ⇒
  `Join-Path` с пустым путём падал («Cannot bind argument to parameter 'Path'
  because it is null»), а `$ErrorActionPreference = 'Stop'` **обрывал весь
  скрипт** ⇒ десктоп области не поднимался вообще (в журнале программы:
  «десктоп minigen — старт (процесс не виден)»);
- область без входа ⇒ мост брал токен из `config.yaml`, где лежит заглушка
  `apiKey: sk-xxx` ⇒ вендор отвечал 401 «auth failed» ⇒ не отвечал ни
  «Управляющий», ни агенты.

Вторая половина той же поломки: копия стора авторизации **целиком** несёт
чужой ключ записи (ключ выводится из пути каталога `auth` области), а рантайм
ищет запись по ключу **своей** области ⇒ копия для него невидима.

Что проверяем (на настоящем PowerShell, в настоящем временном каталоге):

1. список областей **без** `authTemplate` ⇒ скрипт отрабатывает (код 0);
2. `authTemplate` указывает на область с входом ⇒ запись кладётся **под ключ
   новой области** (тот же ключ считаем здесь, по правилу рантайма), а не под
   ключ шаблона;
3. шаблона нет нигде ⇒ скрипт **не падает** (предупреждение), область
   заводится;
4. свой вход области **не перетирается** запуском.

Запуск: python tools/minimax-project-areas/test_area_start_script.py
"""
from __future__ import annotations

import base64
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
SCRIPT = HERE / "mcode-project-start.ps1"

KEY_PREFIX = "com.minimax.mcode.oauth.prod.en"
CLIENT_ID = "mcode-public"
STORE_REL = ("auth", "prod", "en", "mcode-public", "auth.json")


def store_key(area: pathlib.Path) -> str:
    """Ключ записи входа области (как считает рантайм)."""
    auth_home = str((area / "auth").resolve())
    digest = hashlib.sha256(("%s\0%s" % (auth_home, CLIENT_ID)).encode("utf-8")).digest()
    suffix = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return "%s\0%s" % (KEY_PREFIX, suffix)


def write_store(area: pathlib.Path, record: dict) -> None:
    """Стор области: запись лежит под ключом **этой** области."""
    path = area.joinpath(*STORE_REL)
    path.parent.mkdir(parents=True, exist_ok=True)
    store = {"schemaVersion": 1, "records": {store_key(area): record}}
    path.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
    state = path.parent / "auth-state.json"
    state.write_text(json.dumps({
        "schemaVersion": 2, "status": "authenticated", "storeKind": "file",
        "clientId": CLIENT_ID, "scopes": ["agent.default"],
        "audience": "agent-backend", "buildEnv": "prod", "region": "en",
        "generation": int(record.get("generation") or 0),
        "expiresAtMs": int(record.get("expiresAtMs") or 0),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def run_script(project: str, config: pathlib.Path, areas: pathlib.Path,
               exe: pathlib.Path) -> subprocess.CompletedProcess:
    # ⚠️ Вывод PowerShell идёт в кодировке консоли, а проверка смотрит
    # русский текст ⇒ принудительно UTF-8 иначе проверка читает мусор.
    cmd = ("[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
           "& '%s' -Project '%s' -ConfigFile '%s' -AreasRoot '%s' -Exe '%s' -DryRun"
           % (SCRIPT, project, config, areas, exe))
    return subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=180)


def main() -> int:
    failures: list[str] = []

    def check(cond: bool, message: str) -> None:
        if not cond:
            failures.append(message)
            print("   FAIL: " + message)

    print("=== скрипт запуска области: не падает, вход кладёт под свой ключ ===")
    if not SCRIPT.is_file():
        print("❌ нет скрипта: %s" % SCRIPT)
        return 1

    record = {"accessToken": "probe-token", "refreshToken": "probe-refresh",
              "generation": 7, "loginEpoch": "probe-epoch",
              "expiresAtMs": 4102444800000, "clientId": CLIENT_ID,
              "audience": "agent-backend", "scopes": ["agent.default"]}

    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        areas = root / "areas"
        areas.mkdir()
        project_dir = root / "proj"
        project_dir.mkdir()
        exe = root / "fake-minimax-code.exe"
        exe.write_bytes(b"MZ")
        config = root / "mcode-project-areas.json"

        # ── 1. список областей БЕЗ authTemplate (живой случай 29.11) ──────
        # Живые варианты «шаблона нет»: ключа нет вовсе, ключ есть и равен
        # null, ключ есть и пустой, ключ есть и указывает куда-то не туда.
        for label, template_value in (
                ("ключа нет", "ОТСУТСТВУЕТ"),
                ("ключ null", None),
                ("ключ пустой", ""),
                ("ключ ведёт в никуда", str(areas / "p-нет-такой"))):
            cfg_body = {"projects": [
                {"slug": "probe", "title": "Проба", "folder": str(project_dir)},
            ]}
            if template_value != "ОТСУТСТВУЕТ":
                cfg_body["authTemplate"] = template_value
            config.write_text(json.dumps(cfg_body, ensure_ascii=False, indent=2),
                              encoding="utf-8")
            shutil.rmtree(areas / "p-probe", ignore_errors=True)
            res = run_script("probe", config, areas, exe)
            check(res.returncode == 0,
                  "%s: скрипт упал (код %s): %s"
                  % (label, res.returncode, (res.stderr or res.stdout or "")[:300]))
            check("Cannot bind argument to parameter 'Path'" not in (res.stdout or ""),
                  "%s: скрипт упал на Join-Path с пустым путём (старая поломка)" % label)
            check((areas / "p-probe").is_dir(), "%s: каталог области не создан" % label)

        # ── 2. шаблон есть ⇒ запись под ключом НОВОЙ области ────────────────
        template = areas / "p-template"
        write_store(template, record)
        config.write_text(json.dumps({
            "authTemplate": str(template),
            "projects": [{"slug": "probe", "title": "Проба", "folder": str(project_dir)}],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        shutil.rmtree(areas / "p-probe", ignore_errors=True)
        res = run_script("probe", config, areas, exe)
        check(res.returncode == 0,
              "с шаблоном скрипт упал (код %s): %s"
              % (res.returncode, (res.stderr or res.stdout or "")[:300]))
        store = areas / "p-probe"
        store_file = store.joinpath(*STORE_REL)
        check(store_file.is_file(), "вход в область не положен")
        if store_file.is_file():
            data = json.loads(store_file.read_text(encoding="utf-8"))
            records = data.get("records") or {}
            check(store_key(store) in records,
                  "запись лежит не под ключом области (ключ рантайма не совпал)")
            check(store_key(template) not in records,
                  "запись осталась под ключом шаблона — рантайм её не увидит")
            own = records.get(store_key(store)) or {}
            check(str(own.get("accessToken") or "") == "probe-token",
                  "токен входа не перенесён")

        # ── 3. шаблона нет нигде ⇒ не падаем, а предупреждаем ──────────────
        shutil.rmtree(areas / "p-probe", ignore_errors=True)
        shutil.rmtree(template, ignore_errors=True)
        config.write_text(json.dumps({"projects": [
            {"slug": "probe", "title": "Проба", "folder": str(project_dir)},
        ]}, ensure_ascii=False, indent=2), encoding="utf-8")
        res = run_script("probe", config, areas, exe)
        check(res.returncode == 0,
              "без шаблона скрипт упал (код %s): %s"
              % (res.returncode, (res.stderr or res.stdout or "")[:300]))
        check("ВНИМАНИЕ" in (res.stdout or ""),
              "без шаблона нет предупреждения — владелец не поймёт, что делать")
        check((areas / "p-probe").is_dir(), "без шаблона область не заведена")

        # ── 4. свой вход области не перетирается ────────────────────────────
        own_area = areas / "p-probe"
        write_store(own_area, dict(record, accessToken="свой-токен"))
        res = run_script("probe", config, areas, exe)
        check(res.returncode == 0, "повторный запуск упал (код %s)" % res.returncode)
        data = json.loads(own_area.joinpath(*STORE_REL).read_text(encoding="utf-8"))
        rec = (data.get("records") or {}).get(store_key(own_area)) or {}
        check(str(rec.get("accessToken") or "") == "свой-токен",
              "запуск перетёр собственный вход области")

    if failures:
        print("❌ приёмка скрипта запуска области: FAIL (%d)" % len(failures))
        return 1
    print("✅ приёмка скрипта запуска области: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
