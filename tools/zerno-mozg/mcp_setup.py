#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Configure Zerno-Mozg MCP server in common agent harnesses.

Stdio MCP is a standard; the only harness-specific part is where its config lives.
Supported: DSH (cordis.patch.yml), MiniMax Code / Claude Code (.mcp.json),
Cursor (.cursor/mcp.json), Codex (config.toml), OpenCode (opencode.json),
Gemini CLI (settings.json).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BIBLIO = HERE.parents[1]
WORKSPACE = HERE.parents[2]
SCRIPT = HERE / "zerno_mcp.py"

DSH_START = "# >>> zerno-mozg >>>"
DSH_END = "# <<< zerno-mozg <<<"
CODEX_START = "# >>> zerno-mozg >>>"
CODEX_END = "# <<< zerno-mozg <<<"


def _fwd(path) -> str:
    return str(path).replace("\\", "/")


def mcp_entry(python: str, workspace: str) -> dict:
    return {
        "command": python,
        "args": ["-X", "utf8", _fwd(SCRIPT)],
        "env": {"ZERNO_MOZG_WORKSPACE": workspace},
    }


def dsh_block(python: str, workspace: str) -> str:
    return "\n".join([
        DSH_START,
        "- insert:",
        "    - id: mcp-server-zerno",
        "      name: '@deepseek-ai/dsh-mcp-manager/server'",
        "      config:",
        "        serverName: zerno",
        "        transport: stdio",
        "        command: '%s'" % python,
        "        args: ['-X', 'utf8', '%s']" % _fwd(SCRIPT),
        "        cwd: '%s'" % workspace,
        DSH_END,
    ])


def _replace_block(text: str, start: str, end: str, block: str) -> str:
    i = text.find(start)
    if i >= 0:
        j = text.find(end, i)
        if j >= 0:
            j += len(end)
            return text[:i].rstrip("\n") + "\n" + block + text[j:]
    return text.rstrip("\n") + "\n\n" + block + "\n"


def patch_dsh(target, python: str, workspace: str) -> Path:
    target = Path(target)
    path = target if target.suffix in (".yml", ".yaml") else target / "cordis.patch.yml"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_replace_block(text, DSH_START, DSH_END, dsh_block(python, workspace)), encoding="utf-8")
    return path


def merge_json_mcp(target, python: str, workspace: str) -> Path:
    target = Path(target)
    path = target if target.suffix == ".json" else target / ".mcp.json"
    data = {}
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
    servers = data.setdefault("mcpServers", {})
    servers["zerno"] = mcp_entry(python, workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def patch_codex(target, python: str, workspace: str) -> Path:
    target = Path(target)
    path = target if target.suffix == ".toml" else target / "config.toml"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    block = "\n".join([
        CODEX_START,
        "[mcp_servers.zerno]",
        "command = " + json.dumps(python),
        "args = " + json.dumps(["-X", "utf8", _fwd(SCRIPT)], ensure_ascii=False),
        "env = { ZERNO_MOZG_WORKSPACE = " + json.dumps(workspace) + " }",
        CODEX_END,
    ])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_replace_block(text, CODEX_START, CODEX_END, block), encoding="utf-8")
    return path


def merge_opencode(target, python: str, workspace: str) -> Path:
    target = Path(target)
    path = target if target.suffix == ".json" else target / "opencode.json"
    data = {}
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
    mcp = data.setdefault("mcp", {})
    mcp["zerno"] = {
        "type": "local",
        "command": [python, "-X", "utf8", _fwd(SCRIPT)],
        "environment": {"ZERNO_MOZG_WORKSPACE": workspace},
        "enabled": True,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def merge_gemini(target, python: str, workspace: str) -> Path:
    target = Path(target)
    path = target if target.suffix == ".json" else target / "settings.json"
    data = {}
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
    servers = data.setdefault("mcpServers", {})
    servers["zerno"] = mcp_entry(python, workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Configure Zerno-Mozg MCP server")
    parser.add_argument("--harness", required=True, choices=["dsh", "minimax", "claude", "cursor", "codex", "opencode", "gemini"])
    parser.add_argument("--target", default=None, help="profile/project dir or config file")
    parser.add_argument("--write", action="store_true", help="write the config; without it only print")
    parser.add_argument("--workspace", default=None, help="WORKSPACE_ROOT (default: parent of biblio)")
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args(argv)
    workspace = _fwd(Path(args.workspace).resolve()) if args.workspace else _fwd(WORKSPACE)
    python = _fwd(Path(args.python).resolve()) if args.python else sys.executable
    harness = args.harness
    if harness == "dsh":
        target = args.target or str(Path.home() / ".dsh" / "profiles" / "desktop")
        block = dsh_block(python, workspace)
        if args.write:
            path = patch_dsh(target, python, workspace)
            print("written: " + str(path))
        else:
            print(block)
        return 0
    if harness in ("minimax", "claude"):
        target = args.target or str(Path.cwd())
        if args.write:
            print("written: " + str(merge_json_mcp(target, python, workspace)))
        else:
            print(json.dumps({"mcpServers": {"zerno": mcp_entry(python, workspace)}}, ensure_ascii=False, indent=2))
        return 0
    if harness == "cursor":
        target = args.target or str(Path.cwd())
        if args.write:
            print("written: " + str(merge_json_mcp(Path(target) / ".cursor" / "mcp.json", python, workspace)))
        else:
            print(json.dumps({"mcpServers": {"zerno": mcp_entry(python, workspace)}}, ensure_ascii=False, indent=2))
        return 0
    if harness == "codex":
        target = args.target or str(Path.home() / ".codex")
        if args.write:
            print("written: " + str(patch_codex(target, python, workspace)))
        else:
            print("[mcp_servers.zerno]")
            print("command = " + json.dumps(python))
            print("args = " + json.dumps(["-X", "utf8", _fwd(SCRIPT)], ensure_ascii=False))
            print("env = { ZERNO_MOZG_WORKSPACE = " + json.dumps(workspace) + " }")
        return 0
    if harness == "opencode":
        target = args.target or str(Path.cwd())
        if args.write:
            print("written: " + str(merge_opencode(target, python, workspace)))
        else:
            print(json.dumps({"mcp": {"zerno": {"type": "local", "command": [python, "-X", "utf8", _fwd(SCRIPT)], "environment": {"ZERNO_MOZG_WORKSPACE": workspace}, "enabled": True}}}, ensure_ascii=False, indent=2))
        return 0
    if harness == "gemini":
        target = args.target or str(Path.home() / ".gemini")
        if args.write:
            print("written: " + str(merge_gemini(target, python, workspace)))
        else:
            print(json.dumps({"mcpServers": {"zerno": mcp_entry(python, workspace)}}, ensure_ascii=False, indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
