"""Generate review candidates locally from source turns. No automatic promotion."""

import re
from intake import turns

SIGNALS = (
    (
        "open question",
        re.compile(r"\?|\b(?:unresolved|unknown|open question|still unclear)\b", re.I),
    ),
    (
        "preference",
        re.compile(r"\b(?:i prefer|my preference|i always|i usually|i want|i like)\b", re.I),
    ),
    (
        "decision",
        re.compile(
            r"\b(?:we decided|i decided|we chose|we agreed|let.s use|let.s go with|choose|chose|decision)\b",
            re.I,
        ),
    ),
    (
        "next action",
        re.compile(
            r"\b(?:next step|next action|follow up|need to|still need|to do|todo|will verify|will test)\b",
            re.I,
        ),
    ),
)


def suggestions(db, account, limit, after=0, version=None):
    if not 1 <= limit <= 100 or after < 0:
        raise ValueError("Use a positive limit up to 100 and a nonnegative offset")
    # Prefer source chronology. Equal timestamps use the local version order.
    rows = db.execute(
        """WITH latest AS (
        SELECT rowid AS version_row, source_key, row_number() OVER(PARTITION BY source_key ORDER BY source_updated DESC,rowid DESC) AS n
        FROM versions WHERE account=? AND (? IS NULL OR id=?))
        SELECT v.* FROM latest JOIN versions v ON v.rowid=latest.version_row WHERE n=1 ORDER BY latest.source_key""",
        (account, version, version),
    )
    found = 0
    results = []
    for row in rows:
        for turn in turns(row):
            if turn["branch"] in ("alternate", "sidechain"):
                continue
            for sentence in re.split(r"\r?\n|(?<=[.!?])\s+", turn["text"]):
                quote = sentence.strip()
                if not 8 <= len(quote) <= 600 or "[[" in quote or "](" in quote:
                    continue
                classification = next(
                    (kind for kind, pattern in SIGNALS if pattern.search(quote)), None
                )
                if not classification and row["kind"] == "memory":
                    classification = "hypothesis"
                if not classification:
                    continue
                if turn["role"] == "assistant" and classification != "open question":
                    classification = "hypothesis"
                if found >= after:
                    if len(results) == limit:
                        return {"candidates": results, "next_offset": found}
                    results.append(
                        {
                            "title": row["title"][:120],
                            "space": row["domain"],
                            "claims": [
                                {
                                    "version": row["id"],
                                    "turn": turn["id"],
                                    "quote": quote,
                                    "statement": quote,
                                    "status": classification,
                                }
                            ],
                            "links": [],
                        }
                    )
                found += 1
    return {"candidates": results, "next_offset": None}
