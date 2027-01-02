#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Verify a ZERNO package (manifest, card, dataset manifest, optional weights) and the registry."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
COMMIT = re.compile(r"^[0-9a-f]{40}$")
REQUIRED_MANIFEST = ("schema", "id", "name", "version", "format", "status", "source",
                     "weights", "runtime", "eval", "artifacts")
REQUIRED_ARTIFACTS = ("model_card", "dataset_manifest")
CARD_HEADINGS = ("Назначение", "Модель", "Обучение", "Оценка", "Ограничения",
                 "Происхождение", "Развёртывание")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def verify_package(package_dir, weights_path=None) -> dict:
    package_dir = Path(package_dir)
    errors = []
    warnings = []
    manifest_path = package_dir / "manifest.json"
    if not manifest_path.is_file():
        return {"ok": False, "errors": ["manifest.json not found"], "warnings": []}
    try:
        manifest = load_json(manifest_path)
    except (OSError, ValueError) as exc:
        return {"ok": False, "errors": ["manifest.json is not valid JSON: %s" % exc], "warnings": []}
    for field in REQUIRED_MANIFEST:
        if field not in manifest:
            errors.append("manifest: missing field %s" % field)
    if manifest.get("schema") != 1:
        errors.append("manifest: schema must be 1")
    if not SEMVER.match(str(manifest.get("version", ""))):
        errors.append("manifest: version is not semver")
    if not str(manifest.get("format", "")).strip():
        errors.append("manifest: format is empty")
    source = manifest.get("source") or {}
    if not source.get("repo") or not source.get("commit"):
        errors.append("manifest: source.repo and source.commit are required")
    if not COMMIT.match(str(source.get("commit", ""))):
        errors.append("manifest: source.commit must be a 40-char hex commit")
    weights = manifest.get("weights") or {}
    if not SHA256.match(str(weights.get("sha256", ""))):
        errors.append("manifest: weights.sha256 must be 64 hex chars")
    if not isinstance(weights.get("bytes"), int) or weights.get("bytes", 0) <= 0:
        errors.append("manifest: weights.bytes must be a positive integer")
    if "published" not in weights:
        errors.append("manifest: weights.published is required")
    if weights.get("published") and not weights.get("url"):
        errors.append("manifest: weights.url is required when weights.published is true")
    artifacts = manifest.get("artifacts") or {}
    for key in REQUIRED_ARTIFACTS:
        name = artifacts.get(key)
        if not name:
            errors.append("manifest: artifacts.%s is required" % key)
        elif not (package_dir / name).is_file():
            errors.append("artifact missing: %s" % name)
    if weights_path:
        wp = Path(weights_path)
        if not wp.is_file():
            errors.append("weights file not found: %s" % wp)
        else:
            size = wp.stat().st_size
            digest = sha256_file(wp)
            if size != weights.get("bytes"):
                errors.append("weights size mismatch: expected %s, got %s" % (weights.get("bytes"), size))
            if digest != weights.get("sha256"):
                errors.append("weights sha256 mismatch: expected %s, got %s" % (weights.get("sha256"), digest))
            if not weights.get("published"):
                warnings.append("weights are not published; local file verified against the snapshot")
    else:
        if weights.get("published"):
            warnings.append("weights are published at %s; local file not provided — sha256/size not checked" % weights.get("url"))
        else:
            warnings.append("dry-run: weights are not published and not checked")
    card_name = artifacts.get("model_card")
    if card_name and (package_dir / card_name).is_file():
        card = (package_dir / card_name).read_text(encoding="utf-8", errors="replace")
        for heading in CARD_HEADINGS:
            if heading not in card:
                warnings.append("MODEL_CARD: heading/word %s not found" % heading)
    return {"ok": not errors, "errors": errors, "warnings": warnings, "manifest": manifest}


def verify_registry(registry_path) -> dict:
    registry_path = Path(registry_path)
    errors = []
    if not registry_path.is_file():
        return {"ok": False, "errors": ["registry not found"]}
    try:
        reg = load_json(registry_path)
    except (OSError, ValueError) as exc:
        return {"ok": False, "errors": ["registry is not valid JSON: %s" % exc]}
    base = registry_path.parent
    ids = set()
    for model in reg.get("models", []):
        mid = model.get("id")
        if not mid:
            errors.append("registry: model without id")
            continue
        if mid in ids:
            errors.append("registry: duplicate id %s" % mid)
        ids.add(mid)
        if not SEMVER.match(str(model.get("version", ""))):
            errors.append("registry: %s version is not semver" % mid)
        if model.get("package"):
            res = verify_package(base / model["package"])
            if not res["ok"]:
                errors.extend("registry: %s: %s" % (mid, err) for err in res["errors"])
            else:
                man = res["manifest"]
                if man.get("id") != mid:
                    errors.append("registry: %s package id mismatch" % mid)
                if man.get("version") != model.get("version"):
                    errors.append("registry: %s version mismatch" % mid)
    return {"ok": not errors, "errors": errors}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Verify a ZERNO package")
    parser.add_argument("package", nargs="?", help="path to packages/<id>/<version>")
    parser.add_argument("--weights", default=None)
    parser.add_argument("--registry", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    errors = []
    result = {}
    if args.package:
        res = verify_package(args.package, args.weights)
        result["package"] = res
        errors.extend(res["errors"])
    if args.registry:
        reg = verify_registry(args.registry)
        result["registry"] = reg
        errors.extend(reg["errors"])
    if not args.package and not args.registry:
        parser.print_help()
        return 2
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if args.package:
            res = result["package"]
            print("package: %s" % ("OK" if res["ok"] else "FAIL"))
            for warning in res.get("warnings", []):
                print("  warning: " + warning)
            for error in res.get("errors", []):
                print("  error: " + error)
        if args.registry:
            reg = result["registry"]
            print("registry: %s" % ("OK" if reg["ok"] else "FAIL"))
            for error in reg.get("errors", []):
                print("  error: " + error)
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
