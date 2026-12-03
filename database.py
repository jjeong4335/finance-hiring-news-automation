"""SQLite storage: one table, plain SQL, parameterized queries only."""

import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Optional

import pandas as pd

from firm_names import normalize_firm

DB_PATH = "data/talent.db"

MOVE_FIELDS = [
    "full_name",
    "previous_firm",
    "previous_title",
    "new_firm",
    "new_title",
    "desk_or_team",
    "movement_type",
    "location",
    "evidence",
]

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS moves (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name        TEXT NOT NULL,
    previous_firm    TEXT,
    previous_title   TEXT,
    new_firm         TEXT,
    new_title        TEXT,
    desk_or_team     TEXT,
    movement_type    TEXT NOT NULL,
    location         TEXT,
    evidence         TEXT,
    source_name      TEXT,
    source_url       TEXT,
    publication_date TEXT,
    approved_at      TEXT NOT NULL
)
"""


CREATE_ARTICLES = """
CREATE TABLE IF NOT EXISTS articles (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    url              TEXT NOT NULL UNIQUE,
    title            TEXT,
    source_name      TEXT,
    publication_date TEXT,
    text             TEXT NOT NULL,
    fetched_at       TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'new',  -- new | extracted | reviewed | missed | no_moves | not_finance | skipped | duplicate | filtered_out | error
    extraction_json  TEXT,                          -- AI result waiting for human review
    error            TEXT,
    audit            TEXT                           -- human spot-check of a rejection, e.g. 'confirmed:no_moves', 'restored:not_finance'
)
"""


def connect(path: str = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.execute(CREATE_TABLE)
    conn.execute(CREATE_ARTICLES)
    # migration: older databases were created before desk_or_team existed
    columns = [row[1] for row in conn.execute("PRAGMA table_info(moves)")]
    if "desk_or_team" not in columns:
        conn.execute("ALTER TABLE moves ADD COLUMN desk_or_team TEXT")
    if "audit" not in [row[1] for row in conn.execute("PRAGMA table_info(articles)")]:
        conn.execute("ALTER TABLE articles ADD COLUMN audit TEXT")
    return conn


# ---------- ingested articles (the automated inbox) ----------
def add_article(conn, url, title, source_name, publication_date, text) -> bool:
    """Store a fetched article once. Returns False if the URL is already stored."""
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with conn:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO articles (url, title, source_name, publication_date, text, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (url, title, source_name, publication_date, text, fetched_at),
        )
    return cur.rowcount == 1


def article_exists(conn, url: str) -> bool:
    return conn.execute("SELECT 1 FROM articles WHERE url = ?", (url,)).fetchone() is not None


def title_key(title) -> str:
    """Normalized title used to spot the same release under different URLs."""
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def title_exists(conn, key: str) -> bool:
    if not key:
        return False
    return any(title_key(title) == key for (title,) in conn.execute("SELECT title FROM articles"))


def list_articles(conn, statuses=("new", "extracted", "missed", "error")) -> list[dict]:
    marks = ",".join("?" for _ in statuses)
    cur = conn.execute(
        f"SELECT * FROM articles WHERE status IN ({marks}) ORDER BY id DESC", tuple(statuses)
    )
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def set_article_result(conn, article_id: int, status: str, extraction_json=None, error=None):
    with conn:
        conn.execute(
            "UPDATE articles SET status = ?, extraction_json = ?, error = ? WHERE id = ?",
            (status, extraction_json, error, article_id),
        )


def set_article_status(conn, article_id: int, status: str):
    with conn:
        conn.execute("UPDATE articles SET status = ? WHERE id = ?", (status, article_id))


def _clean(value) -> Optional[str]:
    """Turn empty strings / NaN from the editor into NULL."""
    if value is None:
        return None
    if isinstance(value, float) and pd.isna(value):
        return None
    value = str(value).strip()
    return value or None


def is_duplicate(conn, full_name: str, new_firm: Optional[str], source_url: Optional[str]) -> bool:
    """Same person + same new firm + same source = same record.
    We do NOT merge people just because their names match."""
    row = conn.execute(
        """
        SELECT 1 FROM moves
        WHERE lower(full_name) = lower(?)
          AND lower(coalesce(new_firm, '')) = lower(coalesce(?, ''))
          AND coalesce(source_url, '') = coalesce(?, '')
        LIMIT 1
        """,
        (full_name, new_firm, source_url),
    ).fetchone()
    return row is not None


def save_moves(conn, moves: list[dict], source_name=None, source_url=None, publication_date=None):
    """Insert approved moves in one transaction. Returns (inserted, skipped)."""
    inserted, skipped = 0, 0
    approved_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    source_name, source_url, publication_date = _clean(source_name), _clean(source_url), _clean(publication_date)

    with conn:  # commits on success, rolls back everything on error
        for move in moves:
            row = {f: _clean(move.get(f)) for f in MOVE_FIELDS}
            row["previous_firm"] = normalize_firm(row["previous_firm"])
            row["new_firm"] = normalize_firm(row["new_firm"])
            if not row["full_name"] or not row["movement_type"]:
                skipped += 1
                continue
            if is_duplicate(conn, row["full_name"], row["new_firm"], source_url):
                skipped += 1
                continue
            conn.execute(
                """
                INSERT INTO moves (full_name, previous_firm, previous_title, new_firm, new_title,
                                   desk_or_team, movement_type, location, evidence, source_name,
                                   source_url, publication_date, approved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (*[row[f] for f in MOVE_FIELDS], source_name, source_url, publication_date, approved_at),
            )
            inserted += 1
    return inserted, skipped


def load_moves(conn) -> pd.DataFrame:
    return pd.read_sql_query("SELECT * FROM moves ORDER BY id DESC", conn)


def moves_for_person(conn, full_name: str) -> list[dict]:
    cur = conn.execute("SELECT * FROM moves WHERE full_name = ?", (full_name,))
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


# ---------- bulk review queue ----------
QUEUE_SOURCE_FIELDS = ["article_id", "move_idx", "article_title", "source_name", "source_url", "publication_date"]


def pending_moves(conn) -> list[dict]:
    """Every AI-extracted move still waiting for review, across all articles, one row per move."""
    rows = []
    for art in list_articles(conn, statuses=("extracted",)):
        moves = json.loads(art["extraction_json"] or "{}").get("moves", [])
        for idx, move in enumerate(moves):
            rows.append(
                {"article_id": art["id"], "move_idx": idx, "article_title": art["title"],
                 "source_name": art["source_name"], "source_url": art["url"],
                 "publication_date": art["publication_date"]}
                | {f: move.get(f) for f in MOVE_FIELDS}
                | {"needs_review": bool(move.get("needs_review")), "review_reason": move.get("review_reason")}
            )
    return rows


def _remove_from_queue(conn, article_id: int, indexes: set[int]):
    """Drop handled moves from an article's pending list; mark the article reviewed when none are left."""
    art = conn.execute("SELECT extraction_json FROM articles WHERE id = ?", (article_id,)).fetchone()
    payload = json.loads(art[0] or "{}")
    remaining = [m for i, m in enumerate(payload.get("moves", [])) if i not in indexes]
    payload["moves"] = remaining
    status = "extracted" if remaining else "reviewed"
    with conn:
        conn.execute("UPDATE articles SET extraction_json = ?, status = ? WHERE id = ?",
                     (json.dumps(payload), status, article_id))


def _group_by_article(rows: list[dict]) -> dict[int, list[dict]]:
    groups: dict[int, list[dict]] = {}
    for row in rows:
        groups.setdefault(int(row["article_id"]), []).append(row)
    return groups


def approve_queue_rows(conn, rows: list[dict]) -> tuple[int, int]:
    """Save the given (possibly edited) queue rows, then remove them from the queue.
    Returns (inserted, skipped)."""
    inserted = skipped = 0
    for article_id, group in _group_by_article(rows).items():
        first = group[0]
        ins, skp = save_moves(conn, group, first.get("source_name"), first.get("source_url"),
                              first.get("publication_date"))
        inserted, skipped = inserted + ins, skipped + skp
        _remove_from_queue(conn, article_id, {int(r["move_idx"]) for r in group})
    return inserted, skipped


def discard_queue_rows(conn, rows: list[dict]) -> int:
    """Reject rows without saving them."""
    for article_id, group in _group_by_article(rows).items():
        _remove_from_queue(conn, article_id, {int(r["move_idx"]) for r in group})
    return len(rows)


# ---------- spot-checking what the filters rejected ----------
REJECTION_STATUSES = ("no_moves", "not_finance", "filtered_out")
REJECTION_LABELS = {
    "no_moves": "AI found no people move",
    "not_finance": "AI judged the firm not financial services",
    "filtered_out": "Rule filter (headline / finance keywords)",
}


def list_rejections(conn, unchecked_only=True) -> list[dict]:
    rows = list_articles(conn, statuses=REJECTION_STATUSES)
    return [r for r in rows if not (unchecked_only and r.get("audit"))]


def confirm_rejection(conn, article_id: int):
    """A person agrees the article had no relevant people move."""
    with conn:
        conn.execute("UPDATE articles SET audit = 'confirmed:' || status WHERE id = ?", (article_id,))


def restore_article(conn, article_id: int) -> str:
    """A person says the filter was wrong. Returns where the article went."""
    art = conn.execute("SELECT status, extraction_json FROM articles WHERE id = ?", (article_id,)).fetchone()
    status, raw = art
    payload = json.loads(raw or "{}")
    moves = payload.get("moves", [])
    if status == "not_finance" and moves:
        # the AI did extract moves; send them to the Review Queue, flagged
        for m in moves:
            m["needs_review"] = True
            m["review_reason"] = "Restored by reviewer (AI said not financial services)"
        new_status, place = "extracted", "Review Queue"
    else:
        # nothing usable was extracted; open it in the single-article analyzer for a manual pass
        new_status, place = "missed", "Single Article Analyzer"
    with conn:
        conn.execute("UPDATE articles SET status = ?, extraction_json = ?, audit = ? WHERE id = ?",
                     (new_status, json.dumps(payload) if moves else raw, f"restored:{status}", article_id))
    return place


def audit_stats(conn) -> dict:
    """Per filter stage: how many rejections people checked, and how many were wrong (restored)."""
    stats = {stage: {"checked": 0, "restored": 0} for stage in REJECTION_STATUSES}
    for (audit,) in conn.execute("SELECT audit FROM articles WHERE audit IS NOT NULL"):
        decision, _, stage = audit.partition(":")
        if stage in stats:
            stats[stage]["checked"] += 1
            stats[stage]["restored"] += decision == "restored"
    return stats
