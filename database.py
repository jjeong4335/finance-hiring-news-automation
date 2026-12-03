"""SQLite storage: one table, plain SQL, parameterized queries only."""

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
    status           TEXT NOT NULL DEFAULT 'new',  -- new | extracted | approved | skipped | error
    extraction_json  TEXT,                          -- AI result waiting for human review
    error            TEXT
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


def list_articles(conn, statuses=("new", "extracted", "error")) -> list[dict]:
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
