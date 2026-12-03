"""Export what people decided as training data for future models.

Only human decisions become labels. AI verdicts are included as extra columns so they can be
compared, never as the label itself.

Files written to data/training/:
  headlines.jsonl    Is this headline a finance people move?  (headline classifier)
  articles.jsonl     Does this article contain a finance people move?  (article classifier)
  extractions.jsonl  Who moved where, as corrected by people  (extraction model / prompt evaluation)
  datasheet.md       Counts, label definitions and known biases

Run:  python evaluate.py --export-training
"""

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import database

OUT_DIR = Path("data/training")


def _reviews_by_article(conn) -> dict[int, list[dict]]:
    """Non-undone review decisions grouped by article."""
    out: dict[int, list[dict]] = {}
    for article_id, action, ai_json, final_json, model, version, reviewer, at in conn.execute(
            "SELECT article_id, action, ai_json, final_json, model, prompt_version, reviewer, reviewed_at "
            "FROM review_log WHERE undone = 0 ORDER BY id"):
        out.setdefault(article_id, []).append({
            "action": action, "ai": json.loads(ai_json), "final": json.loads(final_json) if final_json else None,
            "model": model, "prompt_version": version, "reviewer": reviewer, "at": at})
    return out


def headline_rows(conn, reviews: dict) -> list[dict]:
    rows = []
    # 1) a random sample of headlines the rules rejected, judged by a person (unbiased for rule misses)
    for r in conn.execute("SELECT * FROM feed_log WHERE audit IS NOT NULL").fetchall():
        rec = dict(zip([c[0] for c in conn.execute("SELECT * FROM feed_log LIMIT 0").description], r))
        rows.append({"title": rec["title"], "summary": rec.get("summary"), "source": rec["feed"],
                     "label": int(rec["audit"] == "missed"), "split": "rule_rejected_random_sample",
                     "rule_reason": rec["reason"], "labeled_by": rec.get("audit_by"), "labeled_at": rec.get("audit_at"),
                     "ai_verdict": rec.get("ai_verdict"), "ai_model": rec.get("ai_model"),
                     "ai_prompt_version": rec.get("ai_prompt_version")})
    # 2) headlines that passed the rules and were then judged through review or spot-check
    for art in article_rows(conn, reviews):
        rows.append({"title": art["title"], "summary": None, "source": art["source"], "label": art["label"],
                     "split": "passed_rules", "rule_reason": None, "labeled_by": art["labeled_by"],
                     "labeled_at": art["labeled_at"], "ai_verdict": None, "ai_model": None, "ai_prompt_version": None})
    return rows


def article_rows(conn, reviews: dict) -> list[dict]:
    rows = []
    for art_id, title, text, source, published, audit, audit_by, audit_at, extraction in conn.execute(
            "SELECT id, title, text, source_name, publication_date, audit, audit_by, audit_at, extraction_json "
            "FROM articles"):
        decided = reviews.get(art_id, [])
        payload = json.loads(extraction or "{}")
        label = source_of_label = labeled_by = labeled_at = None
        if any(d["action"] == "saved" for d in decided):
            label, source_of_label = 1, "review: at least one move approved"
        elif audit and audit.startswith("restored:"):
            label, source_of_label = 1, "spot-check: restored"
        elif audit and audit.startswith("confirmed:"):
            label, source_of_label = 0, "spot-check: confirmed no relevant move"
        elif decided and all(d["action"] == "discarded" for d in decided):
            label, source_of_label = 0, "review: every AI move rejected"
        if label is None:
            continue   # nobody has judged it: an AI-only outcome is not a label
        if decided:
            labeled_by, labeled_at = decided[-1]["reviewer"], decided[-1]["at"]
        else:
            labeled_by, labeled_at = audit_by, audit_at
        rows.append({"article_id": art_id, "title": title, "text": text, "source": source, "published": published,
                     "label": label, "label_source": source_of_label, "labeled_by": labeled_by,
                     "labeled_at": labeled_at, "model": payload.get("model"),
                     "prompt_version": payload.get("prompt_version")})
    return rows


def extraction_rows(conn, reviews: dict) -> list[dict]:
    texts = dict(conn.execute("SELECT id, text FROM articles").fetchall())
    rows = []
    for art_id, decided in reviews.items():
        rows.append({
            "article_id": art_id,
            "text": texts.get(art_id),
            "gold_moves": [d["final"] for d in decided if d["action"] == "saved"],
            "rejected_ai_moves": [d["ai"] for d in decided if d["action"] == "discarded"],
            "ai_moves_as_extracted": [d["ai"] for d in decided],
            "models": sorted({d["model"] for d in decided if d["model"]}),
            "prompt_versions": sorted({d["prompt_version"] for d in decided if d["prompt_version"]}),
            "reviewers": sorted({d["reviewer"] for d in decided if d["reviewer"]}),
        })
    return rows


def _write_jsonl(path: Path, rows: list[dict]):
    with path.open("w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _counts(rows, key="label") -> str:
    c = Counter(r[key] for r in rows)
    return ", ".join(f"{k}: {v}" for k, v in sorted(c.items(), key=lambda kv: str(kv[0]))) or "none"


def export(conn, out_dir: Path = OUT_DIR) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    reviews = _reviews_by_article(conn)
    heads, arts, exts = headline_rows(conn, reviews), article_rows(conn, reviews), extraction_rows(conn, reviews)
    _write_jsonl(out_dir / "headlines.jsonl", heads)
    _write_jsonl(out_dir / "articles.jsonl", arts)
    _write_jsonl(out_dir / "extractions.jsonl", exts)
    versions = sorted({v for e in exts for v in e["prompt_versions"]})
    (out_dir / "datasheet.md").write_text(f"""# Training data datasheet

Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}. Labels come only from people's decisions.

| File | Rows | Labels |
|---|---|---|
| headlines.jsonl | {len(heads)} | {_counts(heads)} (1 = finance people move) |
| articles.jsonl | {len(arts)} | {_counts(arts)} |
| extractions.jsonl | {len(exts)} | {sum(len(e['gold_moves']) for e in exts)} approved moves, {sum(len(e['rejected_ai_moves']) for e in exts)} rejected AI moves |

Headline splits: {_counts(heads, 'split')}.
Prompt versions in extraction labels: {', '.join(versions) or 'none recorded'}.

## How labels are defined
- **headlines**: `rule_rejected_random_sample` rows were drawn at random from headlines the rules skipped and
  judged by a person (Missed = 1, Correct = 0). `passed_rules` rows take the article label below.
- **articles**: 1 if a person approved at least one move or restored it in a spot-check; 0 if a person confirmed
  there was no relevant move or rejected every AI move. Articles only the AI judged are left out.
- **extractions**: `gold_moves` are the rows people approved, with their corrections. `rejected_ai_moves` are
  AI rows people rejected.

## Known biases and limits
- Review labels exist only for articles that passed the filters. Use the `rule_rejected_random_sample` split
  to learn or measure what the rules drop.
- `gold_moves` lists what people approved. A person the AI never extracted is absent unless someone added it,
  so the gold set can be incomplete (it under-counts recall).
- Labels from older prompt versions may reflect fixed mistakes; filter on `prompt_version` / `models` if needed.
- Article text is from public sources and stored for internal research. Check each source's terms before
  training a model for commercial use.
""", encoding="utf-8")
    return {"headlines": len(heads), "articles": len(arts), "extractions": len(exts), "dir": str(out_dir)}
