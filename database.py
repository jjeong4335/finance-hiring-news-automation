"""SQLite storage: one table, plain SQL, parameterized queries only."""

import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Optional

import pandas as pd

from firm_names import normalize_firm, normalize_person

DB_PATH = "data/talent.db"

MOVE_FIELDS = [
    "full_name",
    "previous_firm",
    "previous_title",
    "new_firm",
    "new_title",
    "desk_or_team",
    "movement_type",
    "effective_date",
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
    effective_date   TEXT,             -- when the move happened / takes effect, as stated in the source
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
    audit            TEXT,                          -- human spot-check of a rejection, e.g. 'confirmed:no_moves', 'restored:not_finance'
    attempts         INTEGER NOT NULL DEFAULT 0     -- failed extraction attempts (retried up to MAX_ATTEMPTS)
)
"""


CREATE_REVIEW_LOG = """
CREATE TABLE IF NOT EXISTS review_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    article_id   INTEGER,
    action       TEXT NOT NULL,      -- saved | discarded
    ai_flagged   INTEGER NOT NULL,   -- 1 if the AI/evidence check marked the row needs_review
    ai_json      TEXT NOT NULL,      -- the move exactly as the AI produced it
    final_json   TEXT,               -- the row as the reviewer saved it (null when discarded)
    reviewed_at  TEXT NOT NULL,
    move_db_id   INTEGER,            -- id in moves when the save inserted a record (for undo)
    undone       INTEGER NOT NULL DEFAULT 0
)
"""

CREATE_FEED_LOG = """
CREATE TABLE IF NOT EXISTS feed_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    link       TEXT NOT NULL UNIQUE,
    feed       TEXT,
    title      TEXT,
    published  TEXT,
    reason     TEXT NOT NULL,     -- why the rule filter rejected the headline
    seen_at    TEXT NOT NULL,
    audit      TEXT               -- human check: correct | missed
)
"""

# fields a reviewer can correct; evidence is read-only in the queue
REVIEWED_FIELDS = ["full_name", "previous_firm", "previous_title", "new_firm", "new_title",
                   "desk_or_team", "movement_type", "effective_date", "location"]


def connect(path: str = DB_PATH) -> sqlite3.Connection:
    # timeout: wait for the watch process instead of failing when it is writing.
    # WAL: readers (the app) and a writer (ingest --watch) can work at the same time.
    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(CREATE_TABLE)
    conn.execute(CREATE_ARTICLES)
    conn.execute(CREATE_REVIEW_LOG)
    log_columns = [row[1] for row in conn.execute("PRAGMA table_info(review_log)")]
    if "move_db_id" not in log_columns:
        conn.execute("ALTER TABLE review_log ADD COLUMN move_db_id INTEGER")
    if "undone" not in log_columns:
        conn.execute("ALTER TABLE review_log ADD COLUMN undone INTEGER NOT NULL DEFAULT 0")
    for column in ("model", "prompt_version", "reviewer"):          # provenance of every label
        if column not in log_columns:
            conn.execute(f"ALTER TABLE review_log ADD COLUMN {column} TEXT")
    conn.execute(CREATE_FEED_LOG)
    # migration: older databases were created before desk_or_team existed
    columns = [row[1] for row in conn.execute("PRAGMA table_info(moves)")]
    if "desk_or_team" not in columns:
        conn.execute("ALTER TABLE moves ADD COLUMN desk_or_team TEXT")
    if "effective_date" not in columns:
        conn.execute("ALTER TABLE moves ADD COLUMN effective_date TEXT")
    article_columns = [row[1] for row in conn.execute("PRAGMA table_info(articles)")]
    if "audit" not in article_columns:
        conn.execute("ALTER TABLE articles ADD COLUMN audit TEXT")
    if "attempts" not in article_columns:
        conn.execute("ALTER TABLE articles ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
    if "audit_at" not in article_columns:
        conn.execute("ALTER TABLE articles ADD COLUMN audit_at TEXT")
    if "audit_by" not in article_columns:
        conn.execute("ALTER TABLE articles ADD COLUMN audit_by TEXT")
    feed_columns = [row[1] for row in conn.execute("PRAGMA table_info(feed_log)")]
    for column in ("audit_at", "summary", "ai_verdict", "ai_reason", "ai_checked_at",
                   "audit_by", "ai_model", "ai_prompt_version"):
        if column not in feed_columns:
            conn.execute(f"ALTER TABLE feed_log ADD COLUMN {column} TEXT")
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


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


def _with_move_ids(extraction_json):
    """Give every extracted move a permanent id, so review actions never depend on list positions."""
    if not extraction_json:
        return extraction_json
    payload = json.loads(extraction_json)
    for move in payload.get("moves", []):
        move.setdefault("move_id", uuid.uuid4().hex[:12])
    return json.dumps(payload)


def set_article_result(conn, article_id: int, status: str, extraction_json=None, error=None):
    extraction_json = _with_move_ids(extraction_json)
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
            row["full_name"] = normalize_person(row["full_name"])
            row["previous_firm"] = normalize_firm(row["previous_firm"])
            row["new_firm"] = normalize_firm(row["new_firm"])
            if not row["full_name"] or not row["movement_type"]:
                skipped += 1
                continue
            if is_duplicate(conn, row["full_name"], row["new_firm"], source_url):
                skipped += 1
                continue
            conn.execute(
                f"""
                INSERT INTO moves ({", ".join(MOVE_FIELDS)}, source_name, source_url,
                                   publication_date, approved_at)
                VALUES ({", ".join("?" for _ in range(len(MOVE_FIELDS) + 4))})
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
QUEUE_SOURCE_FIELDS = ["article_id", "move_id", "article_title", "source_name", "source_url", "publication_date"]


def pending_moves(conn) -> list[dict]:
    """Every AI-extracted move still waiting for review, across all articles, one row per move."""
    rows = []
    for art in list_articles(conn, statuses=("extracted",)):
        payload = json.loads(art["extraction_json"] or "{}")
        if any("move_id" not in m for m in payload.get("moves", [])):  # results stored before ids existed
            with conn:
                conn.execute("UPDATE articles SET extraction_json = ? WHERE id = ?",
                             (_with_move_ids(json.dumps(payload)), art["id"]))
            payload = json.loads(conn.execute("SELECT extraction_json FROM articles WHERE id = ?",
                                              (art["id"],)).fetchone()[0])
        for move in payload.get("moves", []):
            rows.append(
                {"article_id": art["id"], "move_id": move["move_id"], "article_title": art["title"],
                 "source_name": art["source_name"], "source_url": art["url"],
                 "publication_date": art["publication_date"]}
                | {f: move.get(f) for f in MOVE_FIELDS}
                | {"needs_review": bool(move.get("needs_review")), "review_reason": move.get("review_reason")}
            )
    return rows


def _remove_from_queue(conn, article_id: int, move_ids: set[str]):
    """Drop handled moves from an article's pending list; mark the article reviewed when none are left."""
    art = conn.execute("SELECT extraction_json FROM articles WHERE id = ?", (article_id,)).fetchone()
    payload = json.loads(art[0] or "{}")
    remaining = [m for m in payload.get("moves", []) if m.get("move_id") not in move_ids]
    payload["moves"] = remaining
    status = "extracted" if remaining else "reviewed"
    with conn:
        conn.execute("UPDATE articles SET extraction_json = ?, status = ? WHERE id = ?",
                     (json.dumps(payload), status, article_id))


def _ai_original(conn, article_id: int, move_id: str) -> dict:
    raw = conn.execute("SELECT extraction_json FROM articles WHERE id = ?", (article_id,)).fetchone()[0]
    return next((m for m in json.loads(raw or "{}").get("moves", []) if m.get("move_id") == move_id), {})


DEFAULT_REVIEWER = os.getenv("REVIEWER_NAME", "reviewer")


def _payload(conn, article_id: int) -> dict:
    raw = conn.execute("SELECT extraction_json FROM articles WHERE id = ?", (article_id,)).fetchone()
    return json.loads((raw[0] if raw else None) or "{}")


def _log_review(conn, row: dict, action: str, move_db_id=None, reviewer=None) -> int:
    """Record what the AI produced next to what the person decided, with which model and prompt
    version produced it and who decided. Returns the log id (for undo)."""
    ai = _ai_original(conn, int(row["article_id"]), row["move_id"])
    payload = _payload(conn, int(row["article_id"]))
    final = {f: _clean(row.get(f)) for f in REVIEWED_FIELDS} if action == "saved" else None
    with conn:
        cur = conn.execute(
            "INSERT INTO review_log (article_id, action, ai_flagged, ai_json, final_json, reviewed_at, move_db_id, "
            "model, prompt_version, reviewer) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (int(row["article_id"]), action, int(bool(ai.get("needs_review"))), json.dumps(ai),
             json.dumps(final) if final is not None else None, _now(), move_db_id,
             payload.get("model"), payload.get("prompt_version"), reviewer or DEFAULT_REVIEWER),
        )
    return cur.lastrowid


def approve_queue_rows(conn, rows: list[dict], reviewer=None) -> tuple[int, int]:
    """Save the given (possibly edited) queue rows immediately, then remove them from the queue.
    Every row is logged, so any of them can be undone. Returns (inserted, skipped)."""
    inserted = skipped = 0
    for row in rows:
        ins, skp = save_moves(conn, [row], row.get("source_name"), row.get("source_url"),
                              row.get("publication_date"))
        move_db_id = conn.execute("SELECT MAX(id) FROM moves").fetchone()[0] if ins else None
        _log_review(conn, row, "saved", move_db_id, reviewer)  # logged while the AI original is still queued
        _remove_from_queue(conn, int(row["article_id"]), {row["move_id"]})
        inserted, skipped = inserted + ins, skipped + skp
    return inserted, skipped


def discard_queue_rows(conn, rows: list[dict], reviewer=None) -> int:
    """Reject rows without saving them. Nothing is deleted: the AI original stays in the log
    and the row can be restored with undo."""
    for row in rows:
        _log_review(conn, row, "discarded", reviewer=reviewer)
        _remove_from_queue(conn, int(row["article_id"]), {row["move_id"]})
    return len(rows)


# ---------- undo ----------
def recent_actions(conn, limit=20) -> list[dict]:
    """Latest review decisions that can still be undone, newest first."""
    cur = conn.execute(
        "SELECT id, article_id, action, ai_json, final_json, reviewed_at FROM review_log "
        "WHERE undone = 0 ORDER BY id DESC LIMIT ?", (limit,))
    out = []
    for log_id, article_id, action, ai_json, final_json, reviewed_at in cur.fetchall():
        ai = json.loads(ai_json)
        name = (json.loads(final_json) if final_json else ai).get("full_name") or ai.get("full_name")
        out.append({"log_id": log_id, "article_id": article_id, "action": action,
                    "full_name": name, "reviewed_at": reviewed_at})
    return out


def undo_action(conn, log_id: int) -> str:
    """Reverse one Save or Discard: remove any stored record and put the move back in the queue
    (with the reviewer's edits, if it had been saved). Returns a short description."""
    row = conn.execute("SELECT article_id, action, ai_json, final_json, move_db_id, undone "
                       "FROM review_log WHERE id = ?", (log_id,)).fetchone()
    if row is None or row[5]:
        return "Nothing to undo"
    article_id, action, ai_json, final_json, move_db_id, _ = row
    move = json.loads(ai_json)
    if final_json:  # bring back the edited version the person saved, not the raw AI output
        move.update({k: v for k, v in json.loads(final_json).items()})
    raw = conn.execute("SELECT extraction_json FROM articles WHERE id = ?", (article_id,)).fetchone()
    payload = json.loads((raw[0] if raw else None) or "{}")
    moves = [m for m in payload.get("moves", []) if m.get("move_id") != move.get("move_id")]
    moves.append(move)
    payload["moves"] = moves
    with conn:
        if move_db_id:
            conn.execute("DELETE FROM moves WHERE id = ?", (move_db_id,))
        conn.execute("UPDATE articles SET extraction_json = ?, status = 'extracted' WHERE id = ?",
                      (_with_move_ids(json.dumps(payload)), article_id))
        conn.execute("UPDATE review_log SET undone = 1 WHERE id = ?", (log_id,))
    return f"{'Unsaved' if action == 'saved' else 'Restored'} {move.get('full_name', 'move')}"


def undo_last(conn) -> str:
    latest = recent_actions(conn, limit=1)
    return undo_action(conn, latest[0]["log_id"]) if latest else "Nothing to undo"


def _rate(part: int, whole: int):
    return round(part / whole, 3) if whole else None


def review_metrics(conn) -> dict:
    """AI quality as measured by reviewers' decisions in the Review Queue.
    precision: share of AI-extracted moves people kept.
    field_correction_rate: among kept moves, how often people changed each field.
    Moves the AI never extracted can't appear here (recall needs evaluate.py or the spot-check)."""
    logs = conn.execute("SELECT action, ai_flagged, ai_json, final_json FROM review_log WHERE undone = 0").fetchall()
    saved = [r for r in logs if r[0] == "saved"]
    flagged = [r for r in logs if r[1]]
    unflagged = [r for r in logs if not r[1]]

    corrections = {f: 0 for f in REVIEWED_FIELDS}
    for _, _, ai_json, final_json in saved:
        ai, final = json.loads(ai_json), json.loads(final_json)
        for f in REVIEWED_FIELDS:
            if _clean(ai.get(f)) != _clean(final.get(f)):
                corrections[f] += 1

    return {
        "reviewed": len(logs),
        "saved": len(saved),
        "discarded": len(logs) - len(saved),
        "precision": _rate(len(saved), len(logs)),
        "saved_without_any_edit": _rate(sum(
            all(_clean(json.loads(a).get(f)) == _clean(json.loads(fj).get(f)) for f in REVIEWED_FIELDS)
            for _, _, a, fj in saved), len(saved)),
        "field_correction_rate": {f: _rate(n, len(saved)) for f, n in corrections.items()},
        "flagged": {"count": len(flagged), "discard_rate": _rate(sum(r[0] == "discarded" for r in flagged), len(flagged))},
        "unflagged": {"count": len(unflagged),
                      "discard_rate": _rate(sum(r[0] == "discarded" for r in unflagged), len(unflagged))},
    }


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


def confirm_rejection(conn, article_id: int, reviewer=None):
    """A person agrees the article had no relevant people move."""
    with conn:
        conn.execute("UPDATE articles SET audit = 'confirmed:' || status, audit_at = ?, audit_by = ? WHERE id = ?",
                     (_now(), reviewer or DEFAULT_REVIEWER, article_id))


def restore_article(conn, article_id: int, reviewer=None) -> str:
    """A person says the filter was wrong. Returns where the article went."""
    art = conn.execute("SELECT status, extraction_json FROM articles WHERE id = ?", (article_id,)).fetchone()
    status, raw = art
    payload = json.loads(raw or "{}")
    moves = payload.get("moves", [])
    if moves:
        # the AI already extracted moves (any stage removed it afterwards): send them to the queue, flagged
        reason = {"not_finance": "AI said not financial services",
                  "filtered_out": "rule filter skipped it"}.get(status, "it was filtered out")
        for m in moves:
            m["needs_review"] = True
            m["review_reason"] = f"Restored by reviewer ({reason})"
        new_status, place = "extracted", "Review Queue"
    else:
        # nothing usable was extracted; open it in the single-article analyzer for a manual pass
        new_status, place = "missed", "Single Article Analyzer"
    with conn:
        conn.execute("UPDATE articles SET status = ?, extraction_json = ?, audit = ?, audit_at = ?, audit_by = ? "
                     "WHERE id = ?", (new_status, _with_move_ids(json.dumps(payload)) if moves else raw,
                                      f"restored:{status}", _now(), reviewer or DEFAULT_REVIEWER, article_id))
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


# ---------- headlines the rule filter rejected (to measure its recall) ----------
def log_rejected_headline(conn, link, feed, title, published, reason, summary=None) -> None:
    """Keep only the headline, a short feed summary and the link (no article text). Logged once per link."""
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO feed_log (link, feed, title, published, reason, seen_at, summary) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (link, feed, title, published, reason, _now(), (summary or "")[:300] or None),
        )


def get_headlines(conn, ids: list[int]) -> list[dict]:
    if not ids:
        return []
    cur = conn.execute(f"SELECT * FROM feed_log WHERE id IN ({','.join('?' for _ in ids)})", tuple(ids))
    cols = [c[0] for c in cur.description]
    rows = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
    return [rows[i] for i in ids if i in rows]


def set_ai_verdict(conn, log_id: int, is_move, reason: str, model=None, prompt_version=None) -> None:
    verdict = None if is_move is None else ("move" if is_move else "not_move")
    with conn:
        conn.execute("UPDATE feed_log SET ai_verdict = ?, ai_reason = ?, ai_checked_at = ?, ai_model = ?, "
                     "ai_prompt_version = ? WHERE id = ?", (verdict, reason, _now(), model, prompt_version, log_id))


def ai_check_stats(conn) -> dict:
    """How the AI's second opinion compares with people. People's verdicts are the reference."""
    rows = conn.execute("SELECT ai_verdict, audit FROM feed_log WHERE ai_verdict IS NOT NULL").fetchall()
    both = [(ai, human) for ai, human in rows if human]
    agree = sum((ai == "move") == (human == "missed") for ai, human in both)
    return {"ai_checked": len(rows), "ai_said_move": sum(ai == "move" for ai, _ in rows),
            "both_checked": len(both), "agree": agree,
            "agreement_rate": round(agree / len(both), 3) if both else None}


def sample_rejected_headlines(conn, n=10) -> list[dict]:
    """A random sample of unchecked rejected headlines, so the check is unbiased."""
    cur = conn.execute("SELECT * FROM feed_log WHERE audit IS NULL ORDER BY random() LIMIT ?", (n,))
    cols = [c[0] for c in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def audit_rejected_headline(conn, log_id: int, verdict: str, reviewer=None) -> dict:
    """verdict: 'correct' (not a finance people move) or 'missed' (the rules were wrong)."""
    with conn:
        conn.execute("UPDATE feed_log SET audit = ?, audit_at = ?, audit_by = ? WHERE id = ?",
                     (verdict, _now(), reviewer or DEFAULT_REVIEWER, log_id))
    cur = conn.execute("SELECT * FROM feed_log WHERE id = ?", (log_id,))
    return dict(zip([c[0] for c in cur.description], cur.fetchone()))


def rule_filter_stats(conn) -> dict:
    """Estimate how many real moves the rule filter drops, from a random sample people checked."""
    total = conn.execute("SELECT COUNT(*) FROM feed_log").fetchone()[0]
    checked, missed = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(audit = 'missed'), 0) FROM feed_log WHERE audit IS NOT NULL").fetchone()
    miss_rate = missed / checked if checked else None
    return {"rejected_total": total, "checked": checked, "missed": missed,
            "miss_rate": round(miss_rate, 3) if miss_rate is not None else None,
            "estimated_missed": round(miss_rate * total) if miss_rate is not None else None}


MAX_ATTEMPTS = 3


def articles_to_analyze(conn) -> list[dict]:
    """New articles, plus failed ones (e.g. the AI service was busy) that still have retries left."""
    return [a for a in list_articles(conn, statuses=("new", "error"))
            if a["status"] == "new" or (a.get("attempts") or 0) < MAX_ATTEMPTS]


def record_failure(conn, article_id: int, error: str):
    with conn:
        conn.execute("UPDATE articles SET status = 'error', error = ?, attempts = attempts + 1 WHERE id = ?",
                     (error, article_id))


# ---------- filter mistakes: what people said the filters got wrong (for engineers) ----------
MISTAKE_STAGES = {
    "filtered_out": "Rules (after collection)",
    "headline": "Rules (headline, before collection)",
    "no_moves": "AI: said no people move",
    "not_finance": "AI: said not financial services",
}


def filter_mistakes(conn) -> list[dict]:
    """Every article or headline a person marked as wrongly filtered, newest first.
    Engineers use this list to fix rules / prompts and to add regression tests."""
    rows = []
    for art in conn.execute(
            "SELECT id, title, url, source_name, publication_date, text, extraction_json, audit, audit_at "
            "FROM articles WHERE audit LIKE 'restored:%'").fetchall():
        art_id, title, url, source, published, text, extraction, audit, audit_at = art
        stage = audit.split(":", 1)[1]
        names = ", ".join(m.get("full_name", "?") for m in json.loads(extraction or "{}").get("moves", []))
        rows.append({"stage": MISTAKE_STAGES.get(stage, stage), "stage_code": stage, "title": title,
                     "source": source, "published": published, "reported_at": audit_at, "people_found": names,
                     "rule_reason": None, "text_start": (text or "")[:600], "link": url})
    for log_id, feed, title, link, published, reason, audit_at in conn.execute(
            "SELECT id, feed, title, link, published, reason, audit_at FROM feed_log WHERE audit = 'missed'"):
        rows.append({"stage": MISTAKE_STAGES["headline"], "stage_code": "headline", "title": title,
                     "source": feed, "published": published, "reported_at": audit_at, "people_found": "",
                     "rule_reason": reason, "text_start": "", "link": link})
    return sorted(rows, key=lambda r: r["reported_at"] or "", reverse=True)
