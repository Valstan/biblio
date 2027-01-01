#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""CLI for Zerno-Mozg: build | search | status | serve."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import zerno_mozg as zm
import zerno_mcp


def main(argv=None):
    parser = argparse.ArgumentParser(prog="zerno-mozg", description="Зерно-Мозг: read-only поиск по git-корпусу (FTS5)")
    parser.add_argument("--index", default=None)
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--repos", default=None)
    sub = parser.add_subparsers(dest="cmd")
    b = sub.add_parser("build", help="пересобрать индекс")
    b.add_argument("--json", action="store_true")
    s = sub.add_parser("search", help="поиск")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=zm.DEFAULT_K)
    s.add_argument("--scope")
    s.add_argument("--json", action="store_true")
    st = sub.add_parser("status", help="состояние индекса и свежесть")
    st.add_argument("--json", action="store_true")
    sub.add_parser("serve", help="MCP stdio сервер")
    args = parser.parse_args(argv)
    index = zm.resolve_index_path(args.index)
    repos = zm.resolve_repos(args.workspace, args.repos, index)
    if args.cmd == "build":
        stats = zm.build_index(repos, index, args.workspace)
        if args.json:
            print(json.dumps(stats, ensure_ascii=False, indent=2))
        else:
            print("built: %(files)d files, %(chunks)d chunks, %(seconds).2fs, %(size_bytes)d bytes -> %(index_path)s" % stats)
    elif args.cmd == "search":
        res = zm.search(args.query, k=args.k, scope=args.scope, index_path=args.index,
                        workspace=args.workspace, repos_spec=args.repos)
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else zm.format_result(res))
    elif args.cmd == "status":
        stt = zm.index_status(index, repos)
        meta = stt.get("meta") or {}
        out = {"exists": stt["exists"], "stale": stt["stale"], "stale_reason": stt["stale_reason"],
               "built_at": meta.get("built_at"), "repos": stt.get("current")}
        print(json.dumps(out, ensure_ascii=False, indent=2))
    elif args.cmd == "serve":
        return zerno_mcp.serve({"index": args.index, "workspace": args.workspace, "repos": args.repos})
    else:
        parser.print_help()
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
