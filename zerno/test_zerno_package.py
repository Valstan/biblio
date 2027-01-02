#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Acceptance for the ZERNO package registry and the dry ZernoSP package.

Run: python zerno/test_zerno_package.py
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import verify as zv

failures = []


def check(cond: bool, message: str) -> None:
    if cond:
        print("   ok: " + message)
    else:
        failures.append(message)
        print("   FAIL: " + message)


def main() -> int:
    dry = HERE / "packages" / "zernosp" / "1.0.0"
    tmp = Path(tempfile.mkdtemp(prefix="zerno-package-test-"))
    try:
        print("1) dry ZernoSP package and registry verify")
        res = zv.verify_package(dry)
        check(res["ok"], "dry package is valid: %s" % res["errors"])
        check(any("published" in w for w in res["warnings"]), "published-weights warning is present")
        reg = zv.verify_registry(HERE / "registry.json")
        check(reg["ok"], "registry is valid: %s" % reg["errors"])

        print("2) dry manifest keeps weights private and raw data out")
        manifest = json.loads((dry / "manifest.json").read_text(encoding="utf-8"))
        dataset = json.loads((dry / "dataset_manifest.json").read_text(encoding="utf-8"))
        check(manifest["package_status"] == "published", "package_status is published")
        check(manifest["weights"]["published"] is True, "weights are published")
        check(manifest["weights"].get("url", "").startswith("https://github.com/Valstan/biblio/releases/"), "weights have a public release URL")
        check(manifest["publication"]["raw_data"] == "never", "raw data is never published")
        check(dataset["raw_data_included"] is False, "dataset manifest has no raw data")
        check(manifest["id"] == "zernosp" and manifest["version"] == "1.0.0", "id/version are ZernoSP 1.0.0")
        check(manifest["format"] == "zernosp/1", "format is zernosp/1")

        print("3) MODEL_CARD has the required sections")
        card = (dry / "MODEL_CARD.md").read_text(encoding="utf-8")
        for heading in ("Назначение", "Модель", "Обучение", "Оценка", "Ограничения",
                        "Происхождение", "Развёртывание"):
            check(heading in card, "MODEL_CARD mentions " + heading)

        print("4) tampered manifest fails")
        bad = tmp / "bad-sha"
        shutil.copytree(dry, bad)
        mpath = bad / "manifest.json"
        m = json.loads(mpath.read_text(encoding="utf-8"))
        m["weights"]["sha256"] = "0" * 64
        m["weights"]["bytes"] = 3
        mpath.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
        payload_bad = tmp / "abc.bin"
        payload_bad.write_bytes(b"abc")
        res = zv.verify_package(bad, payload_bad)
        check(not res["ok"], "wrong sha256 is rejected when weights are checked")
        m["weights"]["sha256"] = "not-a-sha"
        mpath.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
        res = zv.verify_package(bad)
        check(not res["ok"], "malformed sha256 is rejected without weights")
        missing = tmp / "missing-field"
        shutil.copytree(dry, missing)
        mpath = missing / "manifest.json"
        m = json.loads(mpath.read_text(encoding="utf-8"))
        del m["format"]
        mpath.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
        res = zv.verify_package(missing)
        check(not res["ok"], "missing manifest field is rejected")

        print("5) weights file is checked by size and sha256")
        good = tmp / "good-weights"
        shutil.copytree(dry, good)
        payload = b"abc"
        wfile = tmp / "model.bin"
        wfile.write_bytes(payload)
        mpath = good / "manifest.json"
        m = json.loads(mpath.read_text(encoding="utf-8"))
        m["weights"]["bytes"] = len(payload)
        m["weights"]["sha256"] = hashlib.sha256(payload).hexdigest()
        mpath.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
        res = zv.verify_package(good, wfile)
        check(res["ok"], "matching weights pass: %s" % res["errors"])
        wrong = tmp / "wrong.bin"
        wrong.write_bytes(b"abcd")
        res = zv.verify_package(good, wrong)
        check(not res["ok"], "wrong weights fail")
        res = zv.verify_package(good)
        check(res["ok"], "published package still passes without local weights (warning only)")

        print("6) package files have no host-specific absolute paths")
        for path in dry.rglob("*"):
            if path.is_file():
                text = path.read_text(encoding="utf-8", errors="replace")
                check("C:\\" not in text and "D:\\" not in text and "/home/" not in text,
                      "no host path in %s" % path.name)

        print("7) CLI verifies the dry package and registry")
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(HERE / "verify.py"),
             str(dry), "--registry", str(HERE / "registry.json")],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        check(proc.returncode == 0, "CLI exit 0: %s" % (proc.stdout + proc.stderr)[-200:])
        check("package: OK" in proc.stdout and "registry: OK" in proc.stdout, "CLI says OK")
        reg = json.loads((HERE / "registry.json").read_text(encoding="utf-8"))
        z = next(m for m in reg["models"] if m["id"] == "zernosp")
        check(z["weights_published"] is True, "registry marks ZernoSP weights published")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if failures:
        print("FAILED: %d" % len(failures))
        for item in failures:
            print("  - " + item)
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
