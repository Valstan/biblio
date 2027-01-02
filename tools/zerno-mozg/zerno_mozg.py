#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Zerno-Mozg — read-only retrieval over the git corpus (SQLite FTS5).

MVP of the council verdict 2027-01-01: the index is a local cache, git is the
truth; one tool zerno_search returns path:line, a verbatim quote and freshness.
No write path, no LLM. Optional e5-small embeddings live in a sidecar cache
and are used when mode=auto/hybrid/semantic.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

TOOL_VERSION = "0.2.0"
SCHEMA_VERSION = 4
DEFAULT_K = 5
MAX_K = 5
QUOTE_MAX = 360
CHUNK_MAX_LINES = 12
CHUNK_MAX_CHARS = 1400
LINE_SPLIT = 600
FALLBACK_AFTER_S = 8.0
MAX_FILE_BYTES = 2_000_000
SUPPORTED_SUFFIXES = (".md", ".txt")
EXCLUDE_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".worktrees", ".work"}

STOPWORDS = frozenset(
    """
    и в на что как это по не с из у к за от до для при о об а но или ли же бы то так
    его ее её их мы вы они я ты он она оно все весь вся всё который которая которое
    которые которых когда где куда откуда почему зачем чем кто кого кому кем какой
    какая какое какие каких каким какую такой такая такое такие этот эта эти этих
    этим эту также тоже ещё еще уже было был была были быть есть нет да можно нужно
    надо свой своя своё свои сам сама сами очень более менее между через после перед
    над под без про только вот вдруг даже ведь там тут здесь сейчас теперь потом тогда
    всегда никогда часто иногда если чтобы потому поэтому the a an of to in on for and
    or is are was were be been with by from at as it this that what how why which who
    when where do does did can could should would will not no yes about into over after
    before between under again then than so if but also only just more most some any
    all each every other such own same too very
    """.split()
)

_WORD_RE = re.compile(r"[A-Za-zА-Яа-яЁё0-9]+")
_LIST_RE = re.compile(r"^\d+\.\s")

_RUS_ENDINGS = (
    "иями", "ями", "ами", "ией", "иям", "ием", "иях", "его", "ого", "ему", "ому",
    "ими", "ыми", "ать", "ять", "ить", "еть", "уть", "оть", "ию", "ья", "ье",
    "ьи", "ью", "ей", "ий", "ый", "ой", "ая", "яя", "ое", "ее", "ие", "ые",
    "ую", "юю", "ою", "ею", "ах", "ях", "ов", "ев", "ам", "ям", "ом", "ем",
    "им", "ым", "их", "ых", "ут", "ют", "ит", "ет", "ат", "ят", "ал", "ял",
    "ил", "ел", "ол", "ул", "ла", "ло", "ли", "ле", "а", "я", "ы", "и",
    "у", "ю", "е", "о", "ь", "й",
)


def _norm(text: str) -> str:
    return text.replace("ё", "е").replace("Ё", "Е")


def stem_word(word: str) -> str:
    w = _norm(word.lower())
    if len(w) <= 3:
        return w
    for ending in _RUS_ENDINGS:
        if w.endswith(ending) and len(w) - len(ending) >= 3:
            return w[: -len(ending)]
    return w


def stems_of(text: str) -> str:
    return " ".join(stem_word(m.group(0)) for m in _WORD_RE.finditer(_norm(text)))


def file_title(text: str, rel: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            title = stripped.lstrip("#").strip()
            if title:
                return title
    return Path(rel).stem


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def default_workspace() -> Path:
    env = os.environ.get("ZERNO_MOZG_WORKSPACE")
    if env:
        return Path(env).expanduser().resolve()
    # biblio/tools/zerno-mozg -> biblio -> WORKSPACE_ROOT
    return Path(__file__).resolve().parents[2].parent


def default_index_dir() -> Path:
    env = os.environ.get("ZERNO_MOZG_HOME")
    if env:
        return Path(env).expanduser()
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "zerno-mozg"
    return Path.home() / ".local" / "share" / "zerno-mozg"


def resolve_index_path(index_path=None) -> Path:
    if index_path:
        return Path(index_path).expanduser().resolve()
    env = os.environ.get("ZERNO_MOZG_INDEX")
    if env:
        return Path(env).expanduser().resolve()
    return (default_index_dir() / "index.sqlite").resolve()


def _config_path(index_path) -> Path:
    env = os.environ.get("ZERNO_MOZG_CONFIG")
    if env:
        return Path(env).expanduser()
    return resolve_index_path(index_path).parent / "config.json"


def resolve_repos(workspace=None, repos_spec=None, index_path=None) -> dict:
    ws = Path(workspace).expanduser().resolve() if workspace else default_workspace()
    spec = repos_spec if repos_spec is not None else os.environ.get("ZERNO_MOZG_REPOS", "")
    repos: dict = {}
    if spec:
        for item in spec.split(","):
            item = item.strip()
            if not item:
                continue
            if "=" in item:
                name, raw = item.split("=", 1)
            else:
                name, raw = item, item
            p = Path(raw)
            if not p.is_absolute():
                p = ws / p
            repos[name.strip()] = p.resolve()
        return repos
    cfg = _config_path(index_path)
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            for name, raw in (data.get("repos") or {}).items():
                p = Path(raw)
                if not p.is_absolute():
                    p = ws / p
                repos[str(name)] = p.resolve()
        except (OSError, ValueError):
            repos = {}
    if not repos:
        repos["brain_matrica"] = (ws / "brain_matrica").resolve()
    return repos


def _git(repo: Path, args: list, timeout: int = 20, raw: bool = False):
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo)] + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)
    out = proc.stdout if raw else proc.stdout.strip()
    return proc.returncode, out, (proc.stderr or "").strip()


def git_head(repo: Path) -> str:
    rc, out, _ = _git(repo, ["rev-parse", "HEAD"])
    return out if rc == 0 else ""


def git_dirty(repo: Path) -> bool:
    rc, out, _ = _git(repo, ["status", "--porcelain", "--untracked-files=no"])
    return True if rc != 0 else bool(out.strip())


def repo_state(repo: Path) -> dict:
    return {"head": git_head(repo), "dirty": git_dirty(repo)}


def list_files(repo: Path) -> list:
    rc, out, _ = _git(repo, ["ls-files", "-z"], raw=True)
    rels = []
    if rc == 0:
        rels = [x for x in out.split("\0") if x]
    else:
        for p in repo.rglob("*"):
            if p.is_file():
                rels.append(p.relative_to(repo).as_posix())
    files = []
    for rel in rels:
        parts = Path(rel).parts
        if any(part in EXCLUDE_DIRS for part in parts):
            continue
        if not rel.lower().endswith(SUPPORTED_SUFFIXES):
            continue
        full = repo / rel
        if full.is_file():
            files.append((rel, full))
    return files


def split_long_line(line: str, limit: int = LINE_SPLIT) -> list:
    if len(line) <= limit:
        return [line]
    parts = []
    rest = line
    while len(rest) > limit:
        cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        parts.append(rest[:cut])
        rest = rest[cut:].lstrip()
    if rest:
        parts.append(rest)
    return parts


def _path_weight(path: str) -> float:
    p = (path or "").replace("\\", "/").lower()
    if p.startswith("mailboxes/"):
        return 0.35
    if "/archive/" in p:
        return 0.5
    if p.endswith("99-verdict.md"):
        return 1.5
    if p in {"agents.md", "docs/postulates.md", "docs/decisions.md", "docs/session_handoff.md", "docs/tickler.md"}:
        return 1.3
    if p.startswith("adr/"):
        return 1.3
    if p.startswith("cross-project-ideas/"):
        return 1.2
    if p.startswith("projects/") and p.endswith(".md"):
        return 1.15
    return 1.0


def chunk_text(text: str) -> list:
    """Split markdown/text into paragraph chunks; return (line_start, line_end, text)."""
    lines = text.splitlines()
    chunks = []
    cur_start = None
    cur_lines = []
    cur_chars = 0

    def flush():
        nonlocal cur_start, cur_lines, cur_chars
        while cur_lines and not cur_lines[-1].strip():
            cur_lines.pop()
        if cur_lines:
            chunks.append((cur_start, cur_start + len(cur_lines) - 1, "\n".join(cur_lines)))
        cur_start = None
        cur_lines = []
        cur_chars = 0

    heading_open = False
    for i, line in enumerate(lines, 1):
        stripped = line.lstrip()
        if not line.strip():
            if heading_open:
                cur_lines.append(line)
                cur_chars += len(line) + 1
            else:
                flush()
            continue
        if stripped.startswith("#"):
            flush()
            cur_start = i
            cur_lines = [line]
            cur_chars = len(line) + 1
            heading_open = True
            continue
        if len(line) > LINE_SPLIT:
            flush()
            heading_open = False
            for part in split_long_line(line):
                chunks.append((i, i, part))
            continue
        if not heading_open and (stripped.startswith(("- ", "* ", "+ ", "|", ">")) or _LIST_RE.match(stripped)):
            flush()
        heading_open = False
        if cur_start is None:
            cur_start = i
        cur_lines.append(line)
        cur_chars += len(line) + 1
        if len(cur_lines) >= CHUNK_MAX_LINES or cur_chars >= CHUNK_MAX_CHARS:
            flush()
    flush()
    return chunks


def build_index(repos: dict, index_path, workspace=None) -> dict:
    index_path = Path(index_path)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = index_path.with_name(index_path.name + ".tmp")
    if tmp.exists():
        tmp.unlink()
    t0 = time.perf_counter()
    total_files = 0
    total_chunks = 0
    conn = sqlite3.connect(str(tmp))
    try:
        conn.execute("PRAGMA journal_mode=OFF")
        conn.execute("DROP TABLE IF EXISTS chunks")
        conn.execute("DROP TABLE IF EXISTS chunks_fts")
        conn.execute("DROP TABLE IF EXISTS meta")
        conn.execute(
            "CREATE TABLE chunks ("
            "id INTEGER PRIMARY KEY, repo TEXT NOT NULL, path TEXT NOT NULL, "
            "line_start INTEGER NOT NULL, line_end INTEGER NOT NULL, text TEXT NOT NULL, "
            "title_stems TEXT NOT NULL, text_sha256 TEXT NOT NULL)"
        )
        conn.execute(
            "CREATE VIRTUAL TABLE chunks_fts USING fts5("
            "stems, tokenize='unicode61 remove_diacritics 2')"
        )
        conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        for name, repo in repos.items():
            repo = Path(repo)
            for rel, full in list_files(repo):
                try:
                    text = full.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                if len(text) > MAX_FILE_BYTES:
                    continue
                title_stems = stems_of(file_title(text, rel))
                for line_start, line_end, ctext in chunk_text(text):
                    body_stems = stems_of(ctext)
                    if not body_stems:
                        continue
                    text_sha256 = hashlib.sha256(ctext.encode("utf-8")).hexdigest()
                    cur = conn.execute(
                        "INSERT INTO chunks(repo, path, line_start, line_end, text, title_stems, text_sha256) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (name, rel, line_start, line_end, ctext, title_stems, text_sha256),
                    )
                    conn.execute(
                        "INSERT INTO chunks_fts(rowid, stems) VALUES (?, ?)",
                        (cur.lastrowid, body_stems),
                    )
                    total_chunks += 1
                total_files += 1
        meta = {
            "schema": SCHEMA_VERSION,
            "tool_version": TOOL_VERSION,
            "built_at": _now_iso(),
            "repos": {name: repo_state(Path(repo)) for name, repo in repos.items()},
        }
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('meta', ?)",
            (json.dumps(meta, ensure_ascii=False),),
        )
        conn.commit()
    finally:
        conn.close()
    os.replace(tmp, index_path)
    return {
        "files": total_files,
        "chunks": total_chunks,
        "seconds": round(time.perf_counter() - t0, 2),
        "index_path": str(index_path),
        "size_bytes": index_path.stat().st_size,
    }


def read_meta(index_path) -> dict:
    index_path = Path(index_path)
    if not index_path.is_file():
        return {}
    try:
        conn = sqlite3.connect(str(index_path))
        try:
            row = conn.execute("SELECT value FROM meta WHERE key='meta'").fetchone()
        finally:
            conn.close()
        return json.loads(row[0]) if row else {}
    except (sqlite3.Error, ValueError, OSError):
        return {}


def index_status(index_path, repos: dict) -> dict:
    meta = read_meta(index_path)
    current = {name: repo_state(Path(repo)) for name, repo in repos.items()}
    if not meta:
        return {"exists": False, "schema_bad": False, "meta": {}, "current": current,
                "stale": True, "stale_reason": "индекса нет"}
    schema_bad = meta.get("schema") != SCHEMA_VERSION
    reasons = []
    if schema_bad:
        reasons.append("схема индекса устарела")
    stored = meta.get("repos") or {}
    for name, state in current.items():
        old = stored.get(name)
        if not old:
            reasons.append("%s: репо не в индексе" % name)
        elif old.get("head") != state.get("head"):
            reasons.append("%s: HEAD изменился" % name)
    for name in stored:
        if name not in current:
            reasons.append("%s: репо убран" % name)
    return {
        "exists": True,
        "schema_bad": schema_bad,
        "meta": meta,
        "current": current,
        "stale": bool(reasons),
        "stale_reason": "; ".join(reasons),
    }


def ensure_index(repos: dict, index_path, rebuild: bool = True, workspace=None) -> dict:
    status = index_status(index_path, repos)
    need_build = (not status["exists"]) or status["schema_bad"] or (status["stale"] and rebuild)
    if need_build:
        try:
            build_index(repos, index_path, workspace)
        except (OSError, sqlite3.Error) as exc:
            status["error"] = str(exc)
            return status
        status = index_status(index_path, repos)
    return status


def parse_query(query: str) -> list:
    terms = []
    for match in _WORD_RE.finditer(_norm(query or "").lower()):
        token = match.group(0)
        if len(token) < 2 or token in STOPWORDS:
            continue
        if token.isdigit() and len(token) < 3:
            continue
        stem = stem_word(token)
        if stem not in terms:
            terms.append(stem)
    return terms


def fts_query(terms: list) -> str:
    parts = []
    for term in terms:
        if len(term) >= 4:
            parts.append('"%s"*' % term)
        else:
            parts.append('"%s"' % term)
    return " OR ".join(parts)


def make_quote(line: str, terms: list) -> str:
    line = line.strip()
    if len(line) <= QUOTE_MAX:
        return line
    low = _norm(line.lower())
    pos = -1
    for term in terms:
        idx = low.find(term)
        if idx >= 0 and (pos < 0 or idx < pos):
            pos = idx
    if pos < 0:
        pos = 0
    start = max(0, pos - QUOTE_MAX // 3)
    end = min(len(line), start + QUOTE_MAX)
    start = max(0, end - QUOTE_MAX)
    return line[start:end]


def best_line(text: str, line_start: int, terms: list):
    lines = text.split("\n")
    best_i = 0
    best_score = -1
    for i, line in enumerate(lines):
        low = _norm(line.lower())
        score = sum(1 for term in terms if term in low)
        if score > best_score:
            best_score = score
            best_i = i
    line = lines[best_i].strip() if lines else ""
    return line_start + best_i, make_quote(line, terms)


def _scope_clause(scope: str, repos: dict):
    if not scope:
        return "", []
    if scope in repos:
        return " AND c.repo = ?", [scope]
    return " AND c.path LIKE ?", [scope.rstrip("/") + "%"]


def fts_search(index_path, terms: list, k: int, scope, repos: dict) -> list:
    index_path = Path(index_path)
    conn = sqlite3.connect(str(index_path))
    try:
        scope_sql, scope_params = _scope_clause(scope, repos)
        sql = (
            "SELECT c.id, c.repo, c.path, c.line_start, c.line_end, c.text, c.title_stems, "
            "bm25(chunks_fts) AS rank "
            "FROM chunks_fts JOIN chunks c ON c.id = chunks_fts.rowid "
            "WHERE chunks_fts MATCH ?" + scope_sql +
            " ORDER BY rank LIMIT ?"
        )
        params = [fts_query(terms)] + scope_params + [max(k * 40, 300)]
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    by_path = {}
    for cid, repo, path, line_start, line_end, text, title_stems, rank in rows:
        body_low = _norm(text.lower())
        coverage = sum(1 for term in terms if term in body_low)
        title_hits = sum(1 for term in terms if term in (title_stems or "").split())
        score = -float(rank) * _path_weight(path) * (1.0 + 0.2 * title_hits)
        by_path.setdefault((repo, path), []).append((coverage, score, line_start, line_end, text))
    files = []
    for (repo, path), cands in by_path.items():
        files.append((max(c[1] for c in cands), repo, path, cands))
    files.sort(key=lambda item: -item[0])
    hits = []
    for best_score, repo, path, cands in files[:k]:
        cands.sort(key=lambda c: (-c[0], -c[1]))
        coverage, score, line_start, line_end, text = cands[0]
        line_no, quote = best_line(text, line_start, terms)
        hits.append({
            "rank": len(hits) + 1,
            "repo": repo,
            "path": path,
            "line": line_no,
            "line_start": line_start,
            "line_end": line_end,
            "quote": quote,
            "score": round(best_score, 4),
        })
    return hits


def grep_fallback(repos: dict, terms: list, k: int, scope) -> list:
    found = []
    limit = max(k * 8, 40)
    for name, repo in repos.items():
        if scope and scope in repos and scope != name:
            continue
        for rel, full in list_files(Path(repo)):
            if scope and scope not in repos and not rel.startswith(scope.rstrip("/")):
                continue
            try:
                text = full.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if len(text) > MAX_FILE_BYTES:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                low = _norm(line.lower())
                score = sum(1 for term in terms if term in low) * _path_weight(rel)
                if score <= 0:
                    continue
                found.append({
                    "repo": name,
                    "path": rel,
                    "line": i,
                    "line_start": i,
                    "line_end": i,
                    "quote": make_quote(line.strip(), terms),
                    "score": score,
                })
                if len(found) >= limit:
                    break
            if len(found) >= limit:
                break
        if len(found) >= limit:
            break
    found.sort(key=lambda h: (-h["score"], h["path"], h["line"]))
    hits = found[:k]
    for i, hit in enumerate(hits, 1):
        hit["rank"] = i
    return hits


def _index_block(status: dict) -> dict:
    meta = status.get("meta") or {}
    current = status.get("current") or {}
    stored = meta.get("repos") or {}
    repos = {}
    for name, state in current.items():
        repos[name] = {
            "head": state.get("head") or (stored.get(name) or {}).get("head") or "",
            "dirty": bool(state.get("dirty")),
            "indexed_head": (stored.get(name) or {}).get("head") or "",
        }
    return {
        "built_at": meta.get("built_at"),
        "repos": repos,
        "stale": bool(status.get("stale")),
        "stale_reason": status.get("stale_reason") or "",
        "exists": bool(status.get("exists")),
    }


def search(query: str, k: int = DEFAULT_K, scope=None, index_path=None,
           workspace=None, repos_spec=None, fallback: bool = True,
           mode: str = "auto", embedder=None) -> dict:
    t0 = time.perf_counter()
    index_path = resolve_index_path(index_path)
    repos = resolve_repos(workspace, repos_spec, index_path)
    try:
        k = max(1, min(MAX_K, int(k)))
    except (TypeError, ValueError):
        k = DEFAULT_K
    query = (query or "").strip()
    terms = parse_query(query)
    if not query:
        return {
            "found": False, "hits": [], "message": "НЕ НАЙДЕНО: пустой запрос",
            "terms": [], "mode": "none",
            "index": _index_block(index_status(index_path, repos)),
        }
    if not terms:
        return {
            "found": False, "hits": [],
            "message": "НЕ НАЙДЕНО: в запросе нет слов длиннее 2 букв (после стоп-слов)",
            "terms": [], "mode": "none",
            "index": _index_block(index_status(index_path, repos)),
        }
    requested_mode = (mode or "auto").lower()
    mode_error = ""
    if requested_mode not in ("auto", "fts", "semantic", "hybrid"):
        mode_error = "неизвестный режим поиска: %s; используется auto" % requested_mode
        requested_mode = "auto"
    status = ensure_index(repos, index_path, rebuild=True, workspace=workspace)
    hits = []
    result_mode = "index"
    error = status.get("error") or ""
    if mode_error:
        error = (error + "; " if error else "") + mode_error
    semantic_attempted = False
    if requested_mode != "fts":
        try:
            import zerno_embed as ze
            vpath = ze.resolve_vectors_path(index_path)
            check_model = getattr(embedder, "model_id", None) if embedder is not None else None
            require_complete = requested_mode == "auto"
            if not ze.has_vectors(vpath, check_model, require_complete=require_complete):
                raise ze.EmbeddingUnavailable("эмбеддинги не построены; запусти zerno_cli.py embed --download")
            embedder_obj = embedder or ze.get_embedder(download=False)
            if not ze.has_vectors(vpath, getattr(embedder_obj, "model_id", None), require_complete=require_complete):
                raise ze.EmbeddingUnavailable("эмбеддинги для этой модели не построены")
            semantic_attempted = True
            if requested_mode == "semantic":
                hits = ze.semantic_search(query, k, scope, repos, index_path, vpath, embedder_obj)
                result_mode = "semantic"
            else:
                hits = ze.hybrid_search(query, k, scope, repos, index_path, vpath, embedder_obj)
                result_mode = "hybrid"
        except Exception as exc:
            if requested_mode in ("semantic", "hybrid"):
                error = (error + "; " if error else "") + "эмбеддинги недоступны: %s" % exc
                result_mode = "fts-fallback"
            else:
                result_mode = "index"
    if not semantic_attempted:
        if status.get("exists") and not status.get("schema_bad"):
            try:
                hits = fts_search(index_path, terms, k, scope, repos)
            except (sqlite3.Error, OSError) as exc:
                error = (error + "; " if error else "") + str(exc)
    if fallback and not hits and (time.perf_counter() - t0) < FALLBACK_AFTER_S:
        try:
            hits = grep_fallback(repos, terms, k, scope)
            if hits:
                result_mode = "grep-fallback"
        except (OSError, sqlite3.Error) as exc:
            error = (error + "; " if error else "") + str(exc)
    result = {
        "found": bool(hits),
        "hits": hits,
        "mode": result_mode,
        "terms": terms,
        "query": query,
        "index": _index_block(status),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1),
    }
    if error:
        result["error"] = error
    if not hits:
        result["message"] = "НЕ НАЙДЕНО: по запросу «%s» совпадений нет" % query
    return result


def format_result(result: dict) -> str:
    lines = []
    if result.get("found"):
        for hit in result.get("hits", []):
            lines.append("%d. %s:%d — %s" % (hit["rank"], hit["path"], hit["line"], hit["quote"]))
    else:
        lines.append(result.get("message") or "НЕ НАЙДЕНО")
    idx = result.get("index") or {}
    parts = []
    for name, state in (idx.get("repos") or {}).items():
        head = (state.get("head") or "?")[:8]
        parts.append("%s@%s%s" % (name, head, " dirty" if state.get("dirty") else ""))
    tail = "index: %s; built %s" % (", ".join(parts) if parts else "нет", idx.get("built_at") or "?")
    if idx.get("stale"):
        tail += "; STALE: %s" % (idx.get("stale_reason") or "устарел")
    else:
        tail += "; fresh"
    if result.get("mode") not in (None, "index"):
        tail += "; mode=%s" % result.get("mode")
    if result.get("error"):
        tail += "; error: %s" % result["error"]
    lines.append(tail)
    return "\n".join(lines)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: zerno_mozg.py <query> [k]", file=sys.stderr)
        sys.exit(2)
    kk = int(sys.argv[2]) if len(sys.argv) > 2 else DEFAULT_K
    print(format_result(search(sys.argv[1], kk)))
