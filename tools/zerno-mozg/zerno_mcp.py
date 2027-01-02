#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""MCP stdio server for Zerno-Mozg: one tool zerno_search (JSON-RPC 2.0)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import zerno_mozg as zm

SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18", "2026-07-28")
DEFAULT_PROTOCOL = "2025-06-18"

TOOL = {
    "name": "zerno_search",
    "description": (
        "Поиск по памяти Мозга и соседних git-репозиториев (read-only). "
        "Возвращает до 5 попаданий: path:line и дословную цитату; если ничего нет — "
        "явно пишет НЕ НАЙДЕНО. В конце — свежесть индекса (repo@HEAD, время сборки, dirty). "
        "mode=auto/hybrid/semantic использует эмбеддинги, если они построены; иначе FTS."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Вопрос или ключевые слова по-русски/английски"},
            "k": {"type": "integer", "minimum": 1, "maximum": 5, "default": 5, "description": "Сколько попаданий (1–5)"},
            "scope": {"type": "string", "description": "Необязательно: имя репо или префикс пути"},
            "mode": {"type": "string", "enum": ["auto", "fts", "hybrid", "semantic"], "default": "auto",
                     "description": "auto: гибрид, если эмбеддинги построены, иначе FTS; fts — только слова; hybrid/semantic — с эмбеддингами"},
        },
        "required": ["query"],
    },
}

INSTRUCTIONS = (
    "Зерно-Мозг — read-only поиск по git-корпусу. Один вызов zerno_search на вопрос; "
    "цитаты дословные (path:line); при НЕ НАЙДЕНО — fallback на brain_find.py или grep. "
    "Записи в память у инструмента нет. По умолчанию mode=auto: гибрид, если векторы есть, иначе FTS."
)


def _error(rid, code, message):
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def handle_request(req: dict, options: dict):
    method = req.get("method")
    rid = req.get("id")
    params = req.get("params") or {}
    if method == "initialize":
        requested = params.get("protocolVersion") or ""
        version = requested if requested in SUPPORTED_PROTOCOLS else DEFAULT_PROTOCOL
        return {
            "jsonrpc": "2.0", "id": rid,
            "result": {
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "zerno-mozg", "version": zm.TOOL_VERSION},
                "instructions": INSTRUCTIONS,
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": [TOOL]}}
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name != "zerno_search":
            return _error(rid, -32602, "unknown tool: %s" % name)
        try:
            result = zm.search(
                args.get("query", ""),
                k=args.get("k", zm.DEFAULT_K),
                scope=args.get("scope"),
                mode=args.get("mode", "auto"),
                index_path=options.get("index"),
                workspace=options.get("workspace"),
                repos_spec=options.get("repos"),
            )
            text = zm.format_result(result)
            return {
                "jsonrpc": "2.0", "id": rid,
                "result": {"content": [{"type": "text", "text": text}], "isError": False},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0", "id": rid,
                "result": {
                    "content": [{"type": "text", "text": "ОШИБКА zerno_search: %s; fallback: brain_find.py или grep" % exc}],
                    "isError": True,
                },
            }
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"resources": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"prompts": []}}
    if isinstance(method, str) and method.startswith("notifications/"):
        return None
    if rid is not None:
        return _error(rid, -32601, "method not found: %s" % method)
    return None


def serve(options: dict):
    for stream_name in ("stdin", "stdout"):
        stream = getattr(sys, stream_name)
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n")
            sys.stdout.flush()
            continue
        if isinstance(req, list):
            responses = []
            for item in req:
                if isinstance(item, dict):
                    resp = handle_request(item, options)
                    if resp is not None:
                        responses.append(resp)
            if responses:
                sys.stdout.write(json.dumps(responses, ensure_ascii=False) + "\n")
                sys.stdout.flush()
            continue
        if not isinstance(req, dict):
            continue
        resp = handle_request(req, options)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Zerno-Mozg MCP stdio server")
    parser.add_argument("--index", default=None)
    parser.add_argument("--workspace", default=None)
    parser.add_argument("--repos", default=None)
    args = parser.parse_args(argv)
    return serve({"index": args.index, "workspace": args.workspace, "repos": args.repos})


if __name__ == "__main__":
    raise SystemExit(main())
