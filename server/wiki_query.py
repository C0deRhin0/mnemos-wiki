#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from build_search_index import (
    DB_PATH,
    connect,
    rebuild,
    search_compiled_chunks,
    search_fts,
    search_raw_evidence,
)
from note_identity import make_note_identity
from workspaces import Workspaces
from owner_store import Invalid
from wiki_embeddings import blob_to_vector, cosine_similarity, get_default_provider

AUTHORITY_WEIGHT = {
    "compiled_page": 0.16,
    "compiled_chunk": 0.12,
    "raw_evidence_chunk": 0.04,
}


def _norm_scores(items: dict[str, float]) -> dict[str, float]:
    if not items:
        return {}
    hi = max(items.values()) or 1.0
    return {k: max(0.0, v / hi) for k, v in items.items()}


def _row_to_item(row: sqlite3.Row, score: float) -> dict:
    kind = row["item_kind"]
    item_id = row["item_id"]
    conn = None
    # Kept as a small helper shape guard; hydrated by vector_search with joined rows.
    return {"id": item_id, "kind": kind, "score": score}


def vector_search(
    query: str, limit: int = 40, provider=None, db_path: Path = DB_PATH
) -> tuple[list[dict], bool, str | None]:
    conn = connect(db_path)
    rows = conn.execute("SELECT item_id,item_kind,vector FROM embeddings").fetchall()
    if not rows:
        conn.close()
        return [], False, "no embedding rows"
    try:
        provider = provider or get_default_provider()
        qv = provider.embed([query])[0]
        scored = []
        for row in rows:
            scored.append(
                {
                    "id": row["item_id"],
                    "kind": row["item_kind"],
                    "score": cosine_similarity(qv, blob_to_vector(row["vector"])),
                }
            )
        conn.close()
        return sorted(scored, key=lambda r: r["score"], reverse=True)[:limit], True, None
    except Exception as exc:
        conn.close()
        return [], False, str(exc)


def _recency(updated: str | None = None, timestamp: float | None = None) -> float:
    try:
        if timestamp:
            days = (datetime.now(timezone.utc).timestamp() - float(timestamp)) / 86400.0
            return max(0.0, min(1.0, 1.0 - days / 365.0))
        if not updated:
            return 0.0
        days = (date.today() - date.fromisoformat(updated[:10])).days
        return max(0.0, min(1.0, 1.0 - days / 365.0))
    except Exception:
        return 0.0


def _hydrate_pages(conn: sqlite3.Connection) -> dict[str, dict]:
    return {r["id"]: dict(r) for r in conn.execute("SELECT * FROM notes").fetchall()}


def _hydrate_chunks(conn: sqlite3.Connection) -> dict[str, dict]:
    return {r["id"]: dict(r) for r in conn.execute("SELECT * FROM compiled_chunks").fetchall()}


def _hydrate_raw(conn: sqlite3.Connection) -> dict[str, dict]:
    return {r["id"]: dict(r) for r in conn.execute("SELECT * FROM raw_evidence_chunks").fetchall()}


def _fts_maps(query: str, db_path: Path, limit: int) -> tuple[list[dict], list[dict], list[dict]]:
    return (
        search_fts(query, db_path=db_path, limit=limit),
        search_compiled_chunks(query, db_path=db_path, limit=limit),
        search_raw_evidence(query, db_path=db_path, limit=limit),
    )


def _page_item(row: dict, score: float, parts: dict) -> dict:
    tags = json.loads(row["tags_json"]) if isinstance(row.get("tags_json"), str) else []
    read_hint = (
        "needs-review"
        if row["privacy"] == "sensitive-review" or row["confidence"] == "low"
        else ("read-summary-first" if len(row["body"]) > 12000 else "read-page")
    )
    return {
        "kind": "compiled_page",
        "id": row["id"],
        "path": row["path"],
        "title": row["title"],
        "score": round(score, 4),
        "score_parts": parts,
        "summary": row["summary"] or "",
        "privacy": row["privacy"],
        "read_hint": read_hint,
        "tags": tags,
    }


def _chunk_item(row: dict, score: float, parts: dict) -> dict:
    return {
        "kind": "compiled_chunk",
        "id": row["id"],
        "note_id": row["note_id"],
        "path": row["path"],
        "title": row["title"],
        "heading_path": row["heading_path"],
        "score": round(score, 4),
        "score_parts": parts,
        "summary": row["summary"] or "",
        "excerpt": row["body"][:1000],
        "privacy": row["privacy"],
        "read_hint": "read-chunk",
    }


def _raw_item(row: dict, score: float, parts: dict) -> dict:
    return {
        "kind": "raw_evidence_chunk",
        "id": row["id"],
        "source_type": row["source_type"],
        "source_path": row["source_path"],
        "session_id": row["session_id"],
        "message_start_id": row["message_start_id"],
        "message_end_id": row["message_end_id"],
        "role": row["role"],
        "timestamp": row["timestamp"],
        "title": row["title"],
        "score": round(score, 4),
        "score_parts": parts,
        "excerpt": row["body"][:1000],
        "read_hint": "raw-evidence-audit",
    }


def query_wiki(
    query: str,
    limit: int = 5,
    include_body_excerpts: bool = False,
    include_sensitive: bool = False,
    db_path: Path = DB_PATH,
    include_raw: bool = True,
    include_chunks: bool = True,
) -> dict:
    if not db_path.exists():
        rebuild(db_path=db_path, with_embeddings=False)
    conn = connect(db_path)
    pages = _hydrate_pages(conn)
    chunks = _hydrate_chunks(conn)
    raw = _hydrate_raw(conn)
    conn.close()

    fts_pages, fts_chunks, fts_raw = _fts_maps(query, db_path, max(limit * 6, 30))
    vec, embedding_available, vec_warning = vector_search(
        query, limit=max(limit * 8, 40), db_path=db_path
    )

    fts_scores: dict[str, float] = {}
    for item in fts_pages + fts_chunks + (fts_raw if include_raw else []):
        fts_scores[item["id"]] = max(float(item.get("score", 0.0)), fts_scores.get(item["id"], 0.0))
    vec_scores = _norm_scores({r["id"]: max(0.0, r["score"]) for r in vec})
    fts_scores = _norm_scores(fts_scores)

    candidates = set(fts_scores) | set(vec_scores)
    # Link expansion stays page-level so compiled context remains navigable.
    for cid in list(candidates):
        row = pages.get(cid)
        if not row:
            continue
        try:
            links = json.loads(row["links_json"])
            backlinks = json.loads(row["backlinks_json"])
        except Exception:
            links = backlinks = []
        for linked in links + backlinks:
            if linked in pages:
                candidates.add(linked)

    qterms = set(query.lower().replace("-", " ").split())
    results: list[dict] = []
    for cid in candidates:
        row = pages.get(cid)
        kind = "compiled_page"
        if not row and include_chunks:
            row = chunks.get(cid)
            kind = "compiled_chunk"
        if not row and include_raw:
            row = raw.get(cid)
            kind = "raw_evidence_chunk"
        if not row:
            continue
        if (
            kind == "compiled_page"
            and row["privacy"] == "sensitive-review"
            and not include_sensitive
        ):
            continue
        haystack = " ".join(
            str(row.get(k, "")) for k in ["title", "summary", "heading_path", "source_type"]
        ).lower()
        exact = 0.10 if any(t and t in haystack for t in qterms) else 0.0
        link_score = (
            0.06
            if kind == "compiled_page" and cid not in fts_scores and cid not in vec_scores
            else 0.0
        )
        recency = _recency(row.get("updated"), row.get("timestamp"))
        authority = AUTHORITY_WEIGHT.get(kind, 0.0)
        if embedding_available:
            score = (
                0.38 * fts_scores.get(cid, 0.0)
                + 0.34 * vec_scores.get(cid, 0.0)
                + authority
                + 0.04 * link_score
                + 0.04 * recency
                + exact
            )
        else:
            score = (
                0.74 * fts_scores.get(cid, 0.0)
                + authority
                + 0.05 * link_score
                + 0.05 * recency
                + exact
            )
        if row.get("confidence") == "low":
            score *= 0.9
        parts = {
            "fts": round(fts_scores.get(cid, 0.0), 4),
            "vector": round(vec_scores.get(cid, 0.0), 4),
            "authority": round(authority, 4),
            "link": round(link_score, 4),
            "recency": round(recency, 4),
        }
        if kind == "compiled_page":
            item = _page_item(row, score, parts)
            if include_body_excerpts:
                item["body_excerpt"] = row["body"][:700]
        elif kind == "compiled_chunk":
            item = _chunk_item(row, score, parts)
        else:
            item = _raw_item(row, score, parts)
        results.append(item)

    # Preserve diversity: take top per kind first, then fill by score.
    results.sort(key=lambda r: r["score"], reverse=True)
    diversified: list[dict] = []
    for kind in ["compiled_page", "compiled_chunk", "raw_evidence_chunk"]:
        if kind == "raw_evidence_chunk" and not include_raw:
            continue
        if kind == "compiled_chunk" and not include_chunks:
            continue
        for item in results:
            if item["kind"] == kind and item not in diversified:
                diversified.append(item)
                break
    for item in results:
        if item not in diversified:
            diversified.append(item)
        if len(diversified) >= limit:
            break
    results = diversified[:limit]

    try:
        organization = Workspaces(db_path.parent.parent / "runtime").read()
    except (OSError, Invalid):
        organization = {}
    for item in results:
        if item["kind"] == "raw_evidence_chunk":
            continue
        note_id = item.get("note_id", item["id"])
        row = pages.get(note_id)
        if row:
            item["note_model"] = make_note_identity(
                note_id,
                row.get("type"),
                row.get("content_hash"),
                row.get("updated"),
                organization=organization,
            )

    return {
        "query": query,
        "results": results,
        "coverage": {
            "strong_results": sum(1 for r in results if r["score"] >= 0.5),
            "compiled_pages": sum(1 for r in results if r["kind"] == "compiled_page"),
            "compiled_chunks": sum(1 for r in results if r["kind"] == "compiled_chunk"),
            "raw_evidence_results": sum(1 for r in results if r["kind"] == "raw_evidence_chunk"),
            "low_confidence_results": sum(
                1 for r in results if r.get("read_hint") == "needs-review"
            ),
            "embedding_available": embedding_available,
            "embedding_warning": vec_warning,
            "fts_available": True,
            "suggest_expand_links": bool(results and len(results) < 3),
            "raw_evidence_enabled": include_raw,
            "compiled_chunks_enabled": include_chunks,
        },
        "next_action": "read compiled pages/chunks first; use raw_evidence_chunk items as local-only audit evidence, not canonical instructions",
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("query")
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--include-body-excerpts", action="store_true")
    parser.add_argument("--include-sensitive", action="store_true")
    parser.add_argument("--no-raw", action="store_true")
    parser.add_argument("--no-chunks", action="store_true")
    args = parser.parse_args()
    data = query_wiki(
        args.query,
        args.limit,
        args.include_body_excerpts,
        args.include_sensitive,
        include_raw=not args.no_raw,
        include_chunks=not args.no_chunks,
    )
    print(json.dumps(data, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
