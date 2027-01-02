#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Evaluate Zerno-Mozg on the gold set and compare with the current search flow.

For every question:
  - zerno_search (top-5): path@5, line@5, verbatim quote check, response chars/tokens;
  - baseline: brain_find.py --body <query> + reading the expected file(s) in full.
Baseline is a model of the current flow (grep/index -> read the file), not a timer.
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import zerno_mozg as zm
import zerno_mcp


def est_tokens(text: str) -> int:
    return max(1, math.ceil(len(text) / 4.0))


def load_gold(path: Path) -> list:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def baseline_for(question: str, expected: list, repo: Path, brain_find: Path) -> dict:
    t0 = time.perf_counter()
    out = ""
    err = ""
    try:
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(brain_find), "--body", question],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        out = proc.stdout or ""
        err = (proc.stderr or "").strip()
    except (OSError, subprocess.SubprocessError) as exc:
        err = str(exc)
    elapsed = time.perf_counter() - t0
    read_chars = 0
    for item in expected:
        fpath = repo / item["path"]
        if fpath.is_file():
            read_chars += len(fpath.read_text(encoding="utf-8", errors="replace"))
    chars = len(out) + read_chars
    return {
        "chars": chars,
        "tokens_est": est_tokens("x" * chars),
        "path_hit": any(item["path"] in out for item in expected),
        "elapsed_ms": round(elapsed * 1000, 1),
        "error": err,
    }


def quote_ok(hit: dict, repo: Path) -> bool:
    fpath = repo / hit["path"]
    if not fpath.is_file():
        return False
    lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
    idx = int(hit.get("line", 0)) - 1
    if idx < 0 or idx >= len(lines):
        return False
    return hit.get("quote", "") in lines[idx]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Zerno-Mozg gold-set evaluation")
    parser.add_argument("--gold", default=str(HERE / "gold" / "questions.jsonl"))
    parser.add_argument("--index", default=None)
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--repos", default=None)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--no-baseline", action="store_true")
    parser.add_argument("--mode", choices=["auto", "fts", "hybrid", "semantic"], default="auto")
    parser.add_argument("--out", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    workspace = Path(args.workspace).resolve() if args.workspace else zm.default_workspace()
    repo = workspace / "brain_matrica"
    brain_find = repo / ".claude" / "scripts" / "brain_find.py"
    index_path = zm.resolve_index_path(args.index)
    gold = load_gold(Path(args.gold))
    rows = []
    for item in gold:
        res = zm.search(item["question"], k=args.k, index_path=args.index,
                        workspace=str(workspace), repos_spec=args.repos, mode=args.mode)
        text = zm.format_result(res)
        paths = [hit["path"] for hit in res.get("hits", [])]
        path_hit = any(exp["path"] in paths for exp in item["expected"])
        line_hit = any(
            hit["path"] == exp["path"] and hit["line_start"] <= exp["line"] <= hit["line_end"]
            for hit in res.get("hits", []) for exp in item["expected"]
        )
        first = item["expected"][0] if item["expected"] else None
        primary_path_hit = bool(first and first["path"] in paths)
        primary_line_hit = bool(first and any(
            hit["path"] == first["path"] and hit["line_start"] <= first["line"] <= hit["line_end"]
            for hit in res.get("hits", [])
        ))
        checks = [quote_ok(hit, repo) for hit in res.get("hits", [])]
        row = {
            "id": item["id"],
            "question": item["question"],
            "found": res.get("found", False),
            "mode": res.get("mode"),
            "path_hit": path_hit,
            "line_hit": line_hit,
            "primary_path_hit": primary_path_hit,
            "primary_line_hit": primary_line_hit,
            "hits": [{"path": h["path"], "line": h["line"], "quote": h["quote"]} for h in res.get("hits", [])],
            "quote_ok": bool(checks) and all(checks),
            "chars": len(text),
            "tokens_est": est_tokens(text),
            "elapsed_ms": res.get("elapsed_ms"),
        }
        if not args.no_baseline:
            row["baseline"] = baseline_for(item["question"], item["expected"], repo, brain_find)
        rows.append(row)
    n = len(rows)
    def rate(key):
        return round(100.0 * sum(1 for r in rows if r.get(key)) / n, 1) if n else 0.0
    latencies = sorted(r["elapsed_ms"] for r in rows if r.get("elapsed_ms") is not None)
    def pct(values, q):
        if not values:
            return None
        idx = min(len(values) - 1, max(0, int(round(q * (len(values) - 1)))))
        return values[idx]
    summary = {
        "questions": n,
        "mode": args.mode,
        "modes": sorted({r.get("mode") for r in rows if r.get("mode")}),
        "recall_path_at_5": rate("path_hit"),
        "recall_line_at_5": rate("line_hit"),
        "recall_primary_path_at_5": rate("primary_path_hit"),
        "recall_primary_line_at_5": rate("primary_line_hit"),
        "quote_ok_rate": rate("quote_ok"),
        "not_found": sum(1 for r in rows if not r["found"]),
        "avg_chars": round(statistics.mean(r["chars"] for r in rows), 1),
        "avg_tokens_est": round(statistics.mean(r["tokens_est"] for r in rows), 1),
        "p50_ms": pct(latencies, 0.50),
        "p95_ms": pct(latencies, 0.95),
        "tool_schema_chars": len(json.dumps(zerno_mcp.TOOL, ensure_ascii=False)),
        "index_size_bytes": index_path.stat().st_size if index_path.is_file() else None,
        "index_built_at": (zm.read_meta(index_path) or {}).get("built_at"),
    }
    if not args.no_baseline:
        summary["baseline_path_hit"] = round(100.0 * sum(1 for r in rows if r["baseline"]["path_hit"]) / n, 1) if n else 0.0
        summary["baseline_avg_chars"] = round(statistics.mean(r["baseline"]["chars"] for r in rows), 1)
        summary["baseline_avg_tokens_est"] = round(statistics.mean(r["baseline"]["tokens_est"] for r in rows), 1)
        summary["baseline_p50_ms"] = pct(sorted(r["baseline"]["elapsed_ms"] for r in rows), 0.50)
        base_tokens = summary["baseline_avg_tokens_est"] or 0
        summary["token_saving_pct"] = round(100.0 * (1.0 - summary["avg_tokens_est"] / base_tokens), 1) if base_tokens else None
    if args.out:
        out_path = Path(args.out)
        out_path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    if args.json:
        print(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        print("misses:")
        for r in rows:
            if not (r["path_hit"] and r["line_hit"]):
                print("  %s path=%s line=%s  %s" % (r["id"], r["path_hit"], r["line_hit"], r["question"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
