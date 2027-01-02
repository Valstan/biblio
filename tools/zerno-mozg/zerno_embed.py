#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Optional e5-small embeddings for Zerno-Mozg.

Keeps the FTS index separate: vectors live in a sidecar SQLite cache keyed by
chunk text hash, so rebuilding the FTS index does not force re-embedding.
The model is downloaded once into the user cache (not into git).
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

try:
    import numpy as np
except Exception:  # pragma: no cover - embeddings are optional
    np = None

HERE = Path(__file__).resolve().parent
MANIFEST_PATH = HERE / "models.json"
MODEL_ID = "intfloat/multilingual-e5-small"
DEFAULT_BATCH_SIZE = 2


class EmbeddingUnavailable(RuntimeError):
    pass


def load_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def default_model_dir() -> Path:
    env = os.environ.get("ZERNO_MOZG_MODEL_DIR")
    if env:
        return Path(env).expanduser().resolve()
    import zerno_mozg as zm
    return zm.default_index_dir() / "models" / "multilingual-e5-small"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download(url: str, dest: Path, expected_bytes: int, expected_sha: str, verbose: bool = False) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    if part.exists():
        part.unlink()
    request = urllib.request.Request(url, headers={"User-Agent": "zerno-mozg/0.2"})
    last = time.time()
    with urllib.request.urlopen(request, timeout=120) as response, open(part, "wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        while True:
            block = response.read(1024 * 1024)
            if not block:
                break
            handle.write(block)
            done += len(block)
            if verbose and time.time() - last >= 5:
                last = time.time()
                print("  %s: %.1f/%.1f MB" % (dest.name, done / 1048576.0, total / 1048576.0 if total else 0), file=sys.stderr)
    if dest.exists():
        dest.unlink()
    os.replace(part, dest)
    if dest.stat().st_size != expected_bytes:
        raise EmbeddingUnavailable("размер %s не совпал: %d != %d" % (dest.name, dest.stat().st_size, expected_bytes))
    actual = _sha256_file(dest)
    if actual != expected_sha:
        raise EmbeddingUnavailable("sha256 %s не совпал: %s != %s" % (dest.name, actual, expected_sha))


def ensure_model(model_dir=None, download: bool = False, verbose: bool = False) -> Path:
    manifest = load_manifest()
    target = Path(model_dir).expanduser().resolve() if model_dir else default_model_dir()
    missing = []
    for item in manifest.get("files") or []:
        path = target / item["name"]
        if not path.is_file():
            missing.append(item)
        elif path.stat().st_size != int(item["bytes"]):
            raise EmbeddingUnavailable("размер %s не совпал" % path)
        elif _sha256_file(path) != item["sha256"]:
            raise EmbeddingUnavailable("sha256 %s не совпал" % path)
    if missing:
        if not download:
            names = ", ".join(item["name"] for item in missing)
            raise EmbeddingUnavailable(
                "модель не скачана (%s). Запусти: python tools/zerno-mozg/zerno_cli.py embed --download" % names
            )
        for item in missing:
            if verbose:
                print("скачиваю %s (%d МБ)" % (item["name"], int(item["bytes"]) // 1048576), file=sys.stderr)
            _download(item["url"], target / item["name"], int(item["bytes"]), item["sha256"], verbose=verbose)
    return target


def _make_tokenizer(tokenizer_path: Path, max_tokens: int):
    try:
        from tokenizers import Tokenizer
    except Exception as exc:
        raise EmbeddingUnavailable("нужен пакет tokenizers: %s" % exc)
    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    if hasattr(tokenizer, "compile"):
        from tokenizers import Padding, Truncation
        tokenizer.truncation = Truncation(max_length=max_tokens)
        tokenizer.padding = Padding(pad_id=0, pad_token="<pad>", direction="right")
        return tokenizer.compile()
    tokenizer.enable_truncation(max_length=max_tokens)
    tokenizer.enable_padding(pad_id=0, pad_token="<pad>")
    return tokenizer


class Embedder:
    def __init__(self, model_dir=None, download: bool = False):
        if np is None:
            raise EmbeddingUnavailable("нужен пакет numpy")
        try:
            import onnxruntime as ort
        except Exception as exc:
            raise EmbeddingUnavailable("нужен пакет onnxruntime: %s" % exc)
        self.manifest = load_manifest()
        self.model_dir = ensure_model(model_dir, download=download)
        self.model_id = self.manifest["id"]
        self.dim = int(self.manifest["dim"])
        self.max_tokens = int(self.manifest.get("max_tokens") or 512)
        self.query_prefix = self.manifest.get("query_prefix") or "query: "
        self.passage_prefix = self.manifest.get("passage_prefix") or "passage: "
        self.tokenizer = _make_tokenizer(self.model_dir / self.manifest["tokenizer_file"], self.max_tokens)
        self.session = ort.InferenceSession(
            str(self.model_dir / self.manifest["model_file"]),
            providers=["CPUExecutionProvider"],
        )
        self.input_names = {item.name for item in self.session.get_inputs()}
        model_item = next((item for item in self.manifest.get("files", []) if item["name"] == self.manifest["model_file"]), {})
        self.info = {
            "id": self.model_id,
            "revision": self.manifest.get("revision"),
            "model_file": self.manifest["model_file"],
            "model_sha256": model_item.get("sha256"),
            "dim": self.dim,
            "max_tokens": self.max_tokens,
        }

    def _run(self, texts, prefix: str):
        encoded = self.tokenizer.encode_batch([prefix + text for text in texts])
        ids = np.asarray([item.ids for item in encoded], dtype=np.int64)
        mask = np.asarray([item.attention_mask for item in encoded], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.input_names:
            feed["token_type_ids"] = np.zeros_like(ids)
        output = self.session.run(None, feed)[0]
        hidden = output.astype(np.float32)
        weights = mask[..., None].astype(np.float32)
        vectors = (hidden * weights).sum(axis=1) / np.maximum(weights.sum(axis=1), 1e-9)
        vectors = vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
        return vectors.astype(np.float32)

    def embed_query(self, text: str):
        return self._run([text], self.query_prefix)[0]

    def embed_passages(self, texts, batch_size: int = DEFAULT_BATCH_SIZE):
        if not texts:
            return np.zeros((0, self.dim), dtype=np.float32)
        parts = []
        for i in range(0, len(texts), max(1, int(batch_size))):
            parts.append(self._run(texts[i:i + batch_size], self.passage_prefix))
        return np.vstack(parts)


_EMBEDDER = None


def get_embedder(model_dir=None, download: bool = False):
    global _EMBEDDER
    if _EMBEDDER is None:
        _EMBEDDER = Embedder(model_dir=model_dir, download=download)
    return _EMBEDDER


def resolve_vectors_path(index_path=None) -> Path:
    import zerno_mozg as zm
    index = zm.resolve_index_path(index_path)
    env = os.environ.get("ZERNO_MOZG_VECTORS")
    if env:
        return Path(env).expanduser().resolve()
    return index.with_suffix(".vectors.sqlite")


def _connect_vectors(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE IF NOT EXISTS vectors ("
        "text_sha256 TEXT PRIMARY KEY, model TEXT NOT NULL, dim INTEGER NOT NULL, vec BLOB NOT NULL)"
    )
    conn.execute("CREATE TABLE IF NOT EXISTS vec_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    return conn


def has_vectors(vectors_path, model_id=None, require_complete: bool = False) -> bool:
    path = Path(vectors_path)
    if not path.is_file():
        return False
    try:
        conn = sqlite3.connect(str(path))
        try:
            if model_id:
                row = conn.execute("SELECT 1 FROM vectors WHERE model = ? LIMIT 1", (model_id,)).fetchone()
            else:
                row = conn.execute("SELECT 1 FROM vectors LIMIT 1").fetchone()
            if row is None:
                return False
            if require_complete:
                meta = conn.execute("SELECT value FROM vec_meta WHERE key = 'embedding'").fetchone()
                if not meta:
                    return False
                info = json.loads(meta[0])
                if model_id and info.get("id") and info.get("id") != model_id:
                    return False
                if not info.get("complete"):
                    return False
            return True
        finally:
            conn.close()
    except (sqlite3.Error, ValueError):
        return False


def build_vectors(index_path=None, vectors_path=None, workspace=None, repos_spec=None,
                  download: bool = False, batch_size: int = DEFAULT_BATCH_SIZE, limit=None,
                  rebuild: bool = False, embedder=None, progress=None) -> dict:
    import zerno_mozg as zm
    if np is None:
        raise EmbeddingUnavailable("нужен пакет numpy")
    index = zm.resolve_index_path(index_path)
    repos = zm.resolve_repos(workspace, repos_spec, index)
    zm.ensure_index(repos, index, rebuild=True, workspace=workspace)
    target = Path(vectors_path).expanduser().resolve() if vectors_path else resolve_vectors_path(index)
    conn = _connect_vectors(target)
    try:
        if rebuild:
            conn.execute("DELETE FROM vectors")
            conn.execute("DELETE FROM vec_meta")
            conn.commit()
        embedder = embedder or get_embedder(download=download)
        model_id = getattr(embedder, "model_id", MODEL_ID)
        info = getattr(embedder, "info", {"id": model_id})
        index_conn = sqlite3.connect(str(index))
        try:
            chunk_rows = index_conn.execute("SELECT text_sha256, text FROM chunks ORDER BY id").fetchall()
        finally:
            index_conn.close()
        unique = {}
        for digest, text in chunk_rows:
            unique.setdefault(digest, text)
        existing = {row[0] for row in conn.execute("SELECT text_sha256 FROM vectors WHERE model = ?", (model_id,))}
        missing = [(digest, text) for digest, text in unique.items() if digest not in existing]
        total_missing = len(missing)
        if limit is not None:
            missing = missing[:max(0, int(limit))]
        started = time.perf_counter()
        embedded = 0
        for start in range(0, len(missing), max(1, int(batch_size))):
            batch = missing[start:start + max(1, int(batch_size))]
            vectors = embedder.embed_passages([text for _, text in batch], batch_size=batch_size)
            for (digest, _), vector in zip(batch, vectors):
                vector = np.asarray(vector, dtype=np.float32).reshape(-1)
                conn.execute(
                    "INSERT OR REPLACE INTO vectors(text_sha256, model, dim, vec) VALUES (?, ?, ?, ?)",
                    (digest, model_id, int(vector.shape[0]), vector.astype("<f4").tobytes()),
                )
            embedded += len(batch)
            if embedded % 256 == 0:
                conn.commit()
            if progress:
                progress(embedded, len(missing))
        conn.commit()
        total_vectors = conn.execute("SELECT COUNT(*) FROM vectors WHERE model = ?", (model_id,)).fetchone()[0]
        missing_after = max(0, total_missing - embedded)
        meta = dict(info)
        meta.update({"built_at": zm._now_iso(), "chunks": len(chunk_rows), "vectors": total_vectors,
                     "complete": missing_after == 0})
        conn.execute("INSERT OR REPLACE INTO vec_meta(key, value) VALUES ('embedding', ?)", (json.dumps(meta, ensure_ascii=False),))
        conn.commit()
        return {
            "total_chunks": len(chunk_rows),
            "unique_chunks": len(unique),
            "cached": len(existing),
            "missing_before": total_missing,
            "embedded": embedded,
            "missing_after": missing_after,
            "seconds": round(time.perf_counter() - started, 2),
            "vectors_path": str(target),
            "vectors": total_vectors,
            "size_bytes": target.stat().st_size if target.is_file() else 0,
            "model": model_id,
        }
    finally:
        conn.close()


_SEMANTIC_CACHE = {}


def _load_state(index_path: Path, vectors_path: Path, model_id: str):
    if np is None or not vectors_path.is_file() or not index_path.is_file():
        return None
    key = (str(index_path), index_path.stat().st_mtime_ns, str(vectors_path), vectors_path.stat().st_mtime_ns, model_id)
    cached = _SEMANTIC_CACHE.get(key)
    if cached is not None:
        return cached
    conn = sqlite3.connect(str(vectors_path))
    try:
        rows = conn.execute("SELECT text_sha256, dim, vec FROM vectors WHERE model = ?", (model_id,)).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        conn.close()
    if not rows:
        return None
    dim = int(rows[0][1])
    matrix = np.empty((len(rows), dim), dtype=np.float32)
    hash_to_row = {}
    for i, (digest, row_dim, blob) in enumerate(rows):
        if int(row_dim) != dim:
            continue
        hash_to_row[digest] = i
        matrix[i] = np.frombuffer(blob, dtype="<f4", count=dim)
    index_conn = sqlite3.connect(str(index_path))
    try:
        chunk_rows = index_conn.execute(
            "SELECT id, repo, path, line_start, line_end, text_sha256 FROM chunks ORDER BY id"
        ).fetchall()
    finally:
        index_conn.close()
    chunk_rows_with_vec = []
    vec_indices = []
    for cid, repo, path, line_start, line_end, digest in chunk_rows:
        row_index = hash_to_row.get(digest)
        if row_index is None:
            continue
        chunk_rows_with_vec.append((cid, repo, path, line_start, line_end))
        vec_indices.append(row_index)
    if not vec_indices:
        return None
    state = {
        "rows": chunk_rows_with_vec,
        "matrix": matrix[vec_indices],
        "model": model_id,
    }
    _SEMANTIC_CACHE.clear()
    _SEMANTIC_CACHE[key] = state
    return state


def semantic_path_scores(query: str, paths, index_path, vectors_path, embedder) -> dict:
    """Best semantic score per requested path (used to rerank FTS candidates)."""
    import zerno_mozg as zm
    if np is None:
        return {}
    index_path = Path(index_path)
    vectors_path = Path(vectors_path)
    model_id = getattr(embedder, "model_id", MODEL_ID)
    state = _load_state(index_path, vectors_path, model_id)
    if state is None:
        return {}
    query_vector = np.asarray(embedder.embed_query(query), dtype=np.float32).reshape(-1)
    if query_vector.shape[0] != state["matrix"].shape[1]:
        raise EmbeddingUnavailable("размерность запроса не совпадает с векторами")
    scores = state["matrix"] @ query_vector
    wanted = set(paths)
    best = {}
    for row_index, row in enumerate(state["rows"]):
        cid, repo, path, line_start, line_end = row
        if path not in wanted:
            continue
        score = float(scores[row_index])
        if path not in best or score > best[path]["score"]:
            best[path] = {"score": score, "cid": cid, "repo": repo, "path": path,
                          "line_start": line_start, "line_end": line_end}
    return best


def semantic_search(query: str, k: int, scope, repos: dict, index_path, vectors_path,
                    embedder) -> list:
    import zerno_mozg as zm
    if np is None:
        return []
    index_path = Path(index_path)
    vectors_path = Path(vectors_path)
    model_id = getattr(embedder, "model_id", MODEL_ID)
    state = _load_state(index_path, vectors_path, model_id)
    if state is None:
        return []
    query_vector = np.asarray(embedder.embed_query(query), dtype=np.float32).reshape(-1)
    if query_vector.shape[0] != state["matrix"].shape[1]:
        raise EmbeddingUnavailable("размерность запроса не совпадает с векторами")
    scores = state["matrix"] @ query_vector
    order = np.argsort(-scores)
    terms = zm.parse_query(query)
    hits = []
    seen = set()
    index_conn = sqlite3.connect(str(index_path))
    try:
        for row_index in order:
            cid, repo, path, line_start, line_end = state["rows"][int(row_index)]
            if scope:
                if scope in repos:
                    if repo != scope:
                        continue
                elif not path.startswith(scope.rstrip("/")):
                    continue
            if path in seen:
                continue
            seen.add(path)
            row = index_conn.execute("SELECT text FROM chunks WHERE id = ?", (cid,)).fetchone()
            if not row:
                continue
            text = row[0]
            line_no, quote = zm.best_line(text, line_start, terms)
            hits.append({
                "rank": len(hits) + 1,
                "repo": repo,
                "path": path,
                "line": line_no,
                "line_start": line_start,
                "line_end": line_end,
                "quote": quote,
                "score": round(float(scores[int(row_index)]), 4),
            })
            if len(hits) >= k:
                break
    finally:
        index_conn.close()
    return hits


def hybrid_search(query: str, k: int, scope, repos: dict, index_path, vectors_path,
                  embedder) -> list:
    import zerno_mozg as zm
    terms = zm.parse_query(query)
    limit = int(os.environ.get("ZERNO_MOZG_HYBRID_FTS_LIMIT", "20"))
    boost = float(os.environ.get("ZERNO_MOZG_HYBRID_BOOST", "0.3"))
    use_sem_chunk = os.environ.get("ZERNO_MOZG_HYBRID_SEM_CHUNK", "1") in ("1", "true", "yes")
    fts_hits = zm.fts_search(index_path, terms, max(limit, k), scope, repos)
    if not fts_hits:
        return []
    sem_by_path = semantic_path_scores(query, [hit["path"] for hit in fts_hits],
                                       index_path, vectors_path, embedder)
    sem_ranked = sorted([hit for hit in fts_hits if hit["path"] in sem_by_path],
                        key=lambda hit: -sem_by_path[hit["path"]]["score"])
    sem_rank = {hit["path"]: index + 1 for index, hit in enumerate(sem_ranked)}
    merged = []
    for hit in fts_hits:
        fts_rank = hit["rank"]
        sem_rank_value = sem_rank.get(hit["path"], len(fts_hits) + 1)
        combined = 1.0 / (60.0 + fts_rank) + boost * (1.0 / (60.0 + sem_rank_value))
        item = dict(hit)
        if use_sem_chunk and hit["path"] in sem_by_path:
            sem = sem_by_path[hit["path"]]
            index_conn = sqlite3.connect(str(index_path))
            try:
                row = index_conn.execute("SELECT text FROM chunks WHERE id = ?", (sem["cid"],)).fetchone()
            finally:
                index_conn.close()
            if row:
                line_no, quote = zm.best_line(row[0], sem["line_start"], terms)
                item["line"] = line_no
                item["line_start"] = sem["line_start"]
                item["line_end"] = sem["line_end"]
                item["quote"] = quote
        item["score"] = round(combined, 6)
        item["_combined"] = combined
        item["_fts_rank"] = fts_rank
        merged.append(item)
    merged.sort(key=lambda hit: (-hit["_combined"], hit["_fts_rank"]))
    hits = merged[:k]
    for i, hit in enumerate(hits, 1):
        hit["rank"] = i
        hit.pop("_combined", None)
        hit.pop("_fts_rank", None)
    return hits


def status(index_path=None) -> dict:
    vpath = resolve_vectors_path(index_path)
    out = {"vectors_path": str(vpath), "exists": vpath.is_file(), "vectors": 0, "model": None}
    if not vpath.is_file():
        return out
    try:
        conn = sqlite3.connect(str(vpath))
        try:
            row = conn.execute("SELECT COUNT(*), MAX(model) FROM vectors").fetchone()
            out["vectors"] = int(row[0] or 0)
            out["model"] = row[1]
            meta = conn.execute("SELECT value FROM vec_meta WHERE key = 'embedding'").fetchone()
            if meta:
                out["meta"] = json.loads(meta[0])
        finally:
            conn.close()
    except (sqlite3.Error, ValueError):
        out["error"] = "не читается"
    return out


if __name__ == "__main__":
    print(json.dumps(status(), ensure_ascii=False, indent=2))
