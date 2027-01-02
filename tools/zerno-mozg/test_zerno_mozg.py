#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Acceptance for Zerno-Mozg: chunking, FTS5 search, freshness, MCP stdio, fallback.

Run: python tools/zerno-mozg/test_zerno_mozg.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import zerno_mozg as zm
import zerno_mcp
import zerno_embed as ze
import mcp_setup

failures = []


def check(cond: bool, message: str) -> None:
    if cond:
        print("   ok: " + message)
    else:
        failures.append(message)
        print("   FAIL: " + message)


def run_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo)] + list(args),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if proc.returncode != 0:
        raise RuntimeError("git failed: " + (proc.stderr or proc.stdout))
    return proc.stdout


def make_repo(root: Path) -> Path:
    repo = root / "corpus"
    repo.mkdir()
    run_git(repo, "init")
    run_git(repo, "config", "user.email", "test@example.invalid")
    run_git(repo, "config", "user.name", "Test")
    (repo / "docs").mkdir()
    (repo / "docs" / "rule.md").write_text(
        "# Правило\n\nВ чужой репозиторий запись только по явной заявке и только удалённо.\n",
        encoding="utf-8",
    )
    (repo / "docs" / "tickler.md").write_text(
        "# TICKLER — дата-триггерные обязательства\n\n> Будильник. Читается машинно: mail_status.sh.\n",
        encoding="utf-8",
    )
    (repo / "notes").mkdir()
    (repo / "notes" / "token.md").write_text(
        "# TokenHarbor\n\nМатрица РМЗ не использует TokenHarbor: пул только по MiniMax-контракту.\n",
        encoding="utf-8",
    )
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "initial")
    return repo


def mcp_session(index_path: Path, repo: Path, workspace: Path) -> tuple:
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": "2026-07-28", "capabilities": {},
            "clientInfo": {"name": "test", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "zerno_search", "arguments": {"query": "чужой репозиторий запись", "k": 5}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {
            "name": "zerno_search", "arguments": {"query": "TICKLER читается", "k": 2, "mode": "fts"}}},
        {"jsonrpc": "2.0", "id": 4, "method": "nope"},
    ]
    proc = subprocess.Popen(
        [sys.executable, "-X", "utf8", str(HERE / "zerno_mcp.py"),
         "--index", str(index_path), "--workspace", str(workspace),
         "--repos", "brain_matrica=" + str(repo)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace",
    )
    payload = "\n".join(json.dumps(m, ensure_ascii=False) for m in messages) + "\n"
    out, err = proc.communicate(payload, timeout=60)
    replies = []
    for line in out.splitlines():
        if line.strip():
            replies.append(json.loads(line))
    return replies, proc.returncode, err


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="zerno-mozg-test-"))
    try:
        print("1) chunk_text keeps line numbers")
        text = "# Заголовок\n\nПервая строка.\nВторая строка.\n\n- Пункт один\n- Пункт два\n"
        chunks = zm.chunk_text(text)
        check(any(c[0] == 1 and c[1] == 4 and "Первая строка" in c[2] for c in chunks),
              "heading attaches to the first block, line 1-4")
        check(any(c[0] == 6 and "Пункт один" in c[2] for c in chunks), "list item is its own chunk (line 6)")
        check(any(c[0] == 7 and "Пункт два" in c[2] for c in chunks), "list item is its own chunk (line 7)")

        print("2) parse_query: stopwords, stems, short IDs, dates")
        terms = zm.parse_query("Что такое TICKLER и как он читается?")
        check("tickler" in terms and "читаетс" in terms, "TICKLER and читается survive: %s" % terms)
        check("что" not in terms and "как" not in terms, "stopwords dropped: %s" % terms)
        terms = zm.parse_query("Зерно ДС")
        check("зерн" in terms and "дс" in terms, "short acronym ДС survives: %s" % terms)
        terms = zm.parse_query("D-285 и 31.12.2026")
        check("285" in terms and "2026" in terms, "ID 285 and year 2026 survive: %s" % terms)
        check("31" not in terms and "12" not in terms, "short numeric day/month dropped: %s" % terms)

        print("3) build + search: path:line, quote, NOT_FOUND, scope")
        repo = make_repo(tmp)
        index_path = tmp / "index.sqlite"
        stats = zm.build_index({"brain_matrica": repo}, index_path)
        check(stats["chunks"] >= 3, "chunks indexed: %s" % stats["chunks"])
        res = zm.search("чужой репозиторий запись", index_path=index_path,
                        workspace=str(tmp), repos_spec="brain_matrica=" + str(repo))
        check(res["found"], "found rule.md")
        check(res["hits"][0]["path"] == "docs/rule.md", "top path is docs/rule.md: %s" % res["hits"][0]["path"])
        check(res["hits"][0]["line"] == 3, "top line is 3: %s" % res["hits"][0]["line"])
        check("чужой репозиторий" in res["hits"][0]["quote"], "quote is the answer line")
        line = (repo / "docs" / "rule.md").read_text(encoding="utf-8").splitlines()[2]
        check(res["hits"][0]["quote"] in line, "quote is a verbatim substring of the file line")
        res = zm.search("TICKLER читается", index_path=index_path,
                        workspace=str(tmp), repos_spec="brain_matrica=" + str(repo))
        check(res["hits"][0]["path"] == "docs/tickler.md", "TICKLER found: %s" % res["hits"][0]["path"])
        res = zm.search("несусветная абракадабра", index_path=index_path,
                        workspace=str(tmp), repos_spec="brain_matrica=" + str(repo))
        check(not res["found"], "gibberish is NOT_FOUND")
        check("НЕ НАЙДЕНО" in res["message"], "explicit NOT_FOUND message")
        res = zm.search("запись", scope="notes", index_path=index_path,
                        workspace=str(tmp), repos_spec="brain_matrica=" + str(repo))
        check(not res["found"] or all(h["path"].startswith("notes/") for h in res["hits"]),
              "scope limits hits to notes/")

        print("4) freshness: HEAD change rebuilds, dirty flag is reported")
        (repo / "docs" / "new.md").write_text("# Новое\n\nУникальноеслово про свежесть.\n", encoding="utf-8")
        run_git(repo, "add", ".")
        run_git(repo, "commit", "-m", "add new")
        check(zm.index_status(index_path, {"brain_matrica": repo})["stale"], "index is stale after commit")
        res = zm.search("уникальноеслово", index_path=index_path,
                        workspace=str(tmp), repos_spec="brain_matrica=" + str(repo))
        check(res["found"] and res["hits"][0]["path"] == "docs/new.md", "new commit is found after rebuild")
        check(not res["index"]["stale"], "index is fresh after rebuild")
        (repo / "docs" / "new.md").write_text("# Новое\n\nУникальноеслово про свежесть.\nещё правка\n", encoding="utf-8")
        res = zm.search("свежесть", index_path=index_path,
                        workspace=str(tmp), repos_spec="brain_matrica=" + str(repo))
        check(res["index"]["repos"]["brain_matrica"]["dirty"], "dirty flag is true for uncommitted change")
        footer = zm.format_result(res)
        check("dirty" in footer, "footer carries dirty flag")
        check("index:" in footer and "fresh" in footer, "footer carries index freshness")

        print("5) MCP stdio: initialize, tools/list, tools/call, unknown method")
        replies, code, err = mcp_session(index_path, repo, tmp)
        by_id = {r.get("id"): r for r in replies}
        check(code == 0, "MCP process exits cleanly: code=%s err=%s" % (code, err[:200]))
        check(len(replies) == 5, "5 replies (notification has no reply): %s" % len(replies))
        check(by_id.get(1, {}).get("result", {}).get("protocolVersion") == "2026-07-28", "protocolVersion is echoed")
        tools = by_id.get(2, {}).get("result", {}).get("tools", [])
        check(len(tools) == 1 and tools[0].get("name") == "zerno_search", "one tool zerno_search")
        call = by_id.get(3, {}).get("result", {})
        call_text = call.get("content", [{}])[0].get("text", "")
        check(not call.get("isError"), "tools/call is not an error")
        check("docs/rule.md:3" in call_text, "MCP answer has path:line: %s" % call_text[:120])
        check("fresh" in call_text, "MCP answer carries freshness")
        call5 = by_id.get(5, {}).get("result", {})
        text5 = call5.get("content", [{}])[0].get("text", "")
        check(not call5.get("isError") and "docs/tickler.md" in text5, "MCP mode=fts is accepted")
        check(by_id.get(4, {}).get("error", {}).get("code") == -32601, "unknown method is -32601")

        print("6) grep fallback")
        hits = zm.grep_fallback({"brain_matrica": repo}, zm.parse_query("уникальноеслово"), 5, None)
        check(bool(hits) and hits[0]["path"] == "docs/new.md", "grep fallback finds the new file")
        check("quote" in hits[0] and hits[0]["quote"], "grep fallback returns a quote")

        print("7) format_result for NOT_FOUND")
        res = zm.search("несусветная абракадабра", index_path=index_path,
                        workspace=str(tmp), repos_spec="brain_matrica=" + str(repo))
        check(zm.format_result(res).startswith("НЕ НАЙДЕНО"), "formatted NOT_FOUND starts with НЕ НАЙДЕНО")

        print("8) portable MCP setup for harnesses")
        dsh_file = tmp / "cordis.patch.yml"
        dsh_file.write_text("- id: x\n  disabled: true\n", encoding="utf-8")
        mcp_setup.patch_dsh(dsh_file, sys.executable, str(tmp))
        mcp_setup.patch_dsh(dsh_file, sys.executable, str(tmp))
        dsh_text = dsh_file.read_text(encoding="utf-8")
        check(dsh_text.count("mcp-server-zerno") == 1, "DSH block is added once")
        check("dsh-mcp-manager/server" in dsh_text, "DSH uses mcp-manager/server")
        mjson = tmp / "project" / ".mcp.json"
        mjson.parent.mkdir()
        mjson.write_text('{"mcpServers": {"other": {"command": "x"}}}', encoding="utf-8")
        mcp_setup.merge_json_mcp(mjson.parent, sys.executable, str(tmp))
        data = json.loads(mjson.read_text(encoding="utf-8"))
        check("other" in data["mcpServers"] and "zerno" in data["mcpServers"], "JSON MCP merge keeps existing servers")
        check(data["mcpServers"]["zerno"]["env"]["ZERNO_MOZG_WORKSPACE"] == str(tmp), "JSON MCP passes workspace env")
        codex = tmp / "codex"
        mcp_setup.patch_codex(codex, sys.executable, str(tmp))
        mcp_setup.patch_codex(codex, sys.executable, str(tmp))
        codex_text = (codex / "config.toml").read_text(encoding="utf-8")
        check(codex_text.count("[mcp_servers.zerno]") == 1, "Codex block is added once")
        oc = tmp / "opencode"
        mcp_setup.merge_opencode(oc, sys.executable, str(tmp))
        oc_data = json.loads((oc / "opencode.json").read_text(encoding="utf-8"))
        check("zerno" in oc_data["mcp"] and oc_data["mcp"]["zerno"]["type"] == "local", "OpenCode local MCP entry")

        print("9) embedding manifest and fake-embedder semantic/hybrid search")
        manifest = ze.load_manifest()
        check(manifest["id"] == "intfloat/multilingual-e5-small", "embedding manifest model id")
        check(manifest["license"] == "MIT", "embedding manifest license")
        check(all(len(item["sha256"]) == 64 and item["bytes"] > 0 for item in manifest["files"]),
              "embedding manifest has hashes and sizes")
        if ze.np is None:
            print("   skip: numpy is not installed; fake embedding test skipped")
        else:
            np = ze.np
            sem_repo = tmp / "sem_repo"
            sem_repo.mkdir()
            run_git(sem_repo, "init")
            run_git(sem_repo, "config", "user.email", "test@example.invalid")
            run_git(sem_repo, "config", "user.name", "Test")
            (sem_repo / "docs").mkdir()
            (sem_repo / "docs" / "fruit.md").write_text(
                "# Фрукты\n\nЯблоко и груша — сочные фрукты.\n", encoding="utf-8")
            (sem_repo / "docs" / "car.md").write_text(
                "# Машины\n\nАвтомобиль и шины — техника. Двигатель и тормоза.\n", encoding="utf-8")
            run_git(sem_repo, "add", ".")
            run_git(sem_repo, "commit", "-m", "semantic corpus")
            sem_index = tmp / "sem.sqlite"
            sem_vectors = ze.resolve_vectors_path(sem_index)

            class FakeEmbedder:
                model_id = "fake-e5"
                dim = 4
                info = {"id": "fake-e5", "dim": 4}

                def _vec(self, text):
                    low = text.lower()
                    if "фрукт" in low or "яблок" in low or "груш" in low:
                        return [1.0, 0.0, 0.0, 0.0]
                    if "машин" in low or "автомоб" in low or "шин" in low:
                        return [0.0, 1.0, 0.0, 0.0]
                    return [0.0, 0.0, 1.0, 0.0]

                def embed_query(self, text):
                    return np.asarray(self._vec(text), dtype=np.float32)

                def embed_passages(self, texts, batch_size=2):
                    return np.asarray([self._vec(t) for t in texts], dtype=np.float32)

            fake = FakeEmbedder()
            zm.build_index({"brain_matrica": sem_repo}, sem_index)
            stats = ze.build_vectors(index_path=sem_index, workspace=str(tmp),
                                     repos_spec="brain_matrica=" + str(sem_repo), embedder=fake)
            check(stats["embedded"] >= 2, "fake vectors built: %s" % stats["embedded"])
            check(ze.has_vectors(sem_vectors, "fake-e5"), "vector cache has fake-e5 rows")
            res = zm.search("фрукты", k=2, index_path=sem_index, workspace=str(tmp),
                            repos_spec="brain_matrica=" + str(sem_repo),
                            mode="semantic", embedder=fake)
            check(res["mode"] == "semantic", "semantic mode is reported")
            check(res["found"] and res["hits"][0]["path"] == "docs/fruit.md",
                  "semantic search finds fruit.md")
            res = zm.search("автомобиль", k=2, index_path=sem_index, workspace=str(tmp),
                            repos_spec="brain_matrica=" + str(sem_repo),
                            mode="hybrid", embedder=fake)
            check(res["mode"] == "hybrid", "hybrid mode is reported")
            check(res["found"] and res["hits"][0]["path"] == "docs/car.md",
                  "hybrid search finds car.md")
            res = zm.search("фрукты", k=2, index_path=sem_index, workspace=str(tmp),
                            repos_spec="brain_matrica=" + str(sem_repo),
                            mode="auto", embedder=fake)
            check(res["mode"] == "hybrid", "auto uses hybrid when vectors exist")
            res = zm.search("фрукты", k=2, index_path=sem_index, workspace=str(tmp),
                            repos_spec="brain_matrica=" + str(sem_repo),
                            mode="semantic", embedder=fake, scope="docs")
            check(res["found"] and all(h["path"].startswith("docs/") for h in res["hits"]),
                  "semantic scope works")
    finally:
        import shutil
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
