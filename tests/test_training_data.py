"""Training export: only human decisions become labels; provenance is carried along. FIXTURE data only."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
import training_data


def _move(name, flagged=False):
    return {"full_name": name, "previous_firm": "Demo Bank", "previous_title": None, "new_firm": "Sample Capital",
            "new_title": "PM", "desk_or_team": None, "movement_type": "new_hire", "effective_date": None,
            "location": None, "evidence": "x", "needs_review": flagged, "review_reason": None}


def _db(tmp_path):
    conn = database.connect(str(tmp_path / "t.db"))
    payload = lambda moves: json.dumps({"moves": moves, "model": "model-x", "prompt_version": "v1"})
    # a1: approved one (edited), rejected one
    database.add_article(conn, "https://example.com/1", "FIXTURE Sample Capital hires two", "F", None, "text one")
    database.set_article_result(conn, 1, "extracted", payload([_move("A One"), _move("B Two")]))
    # a2: every AI move rejected
    database.add_article(conn, "https://example.com/2", "FIXTURE Demo Fund comments", "F", None, "text two")
    database.set_article_result(conn, 2, "extracted", payload([_move("C Three")]))
    # a3: AI said no move, person confirmed
    database.add_article(conn, "https://example.com/3", "FIXTURE market story", "F", None, "text three")
    database.set_article_result(conn, 3, "no_moves", payload([]))
    # a4: AI said no move, nobody checked -> must not become a label
    database.add_article(conn, "https://example.com/4", "FIXTURE unchecked", "F", None, "text four")
    database.set_article_result(conn, 4, "no_moves", payload([]))
    # a5: approved then undone -> must not count
    database.add_article(conn, "https://example.com/5", "FIXTURE undone", "F", None, "text five")
    database.set_article_result(conn, 5, "extracted", payload([_move("E Five")]))

    rows = {r["full_name"]: r for r in database.pending_moves(conn)}
    database.approve_queue_rows(conn, [rows["A One"] | {"new_title": "Senior PM"}], reviewer="Analyst A")
    database.discard_queue_rows(conn, [rows["B Two"], rows["C Three"]], reviewer="Analyst B")
    database.approve_queue_rows(conn, [rows["E Five"]], reviewer="Analyst A")
    database.undo_last(conn)
    database.confirm_rejection(conn, 3, reviewer="Analyst A")
    # headlines: one human-judged miss, one AI-only verdict
    database.log_rejected_headline(conn, "https://example.com/h1", "F", "Demo Co taps CRO", None, "no finance", "fin svc co")
    database.log_rejected_headline(conn, "https://example.com/h2", "F", "Volume report", None, "no move word")
    database.audit_rejected_headline(conn, 1, "missed", reviewer="Analyst B")
    database.set_ai_verdict(conn, 1, True, "MD hire", "model-y", "h1")
    database.set_ai_verdict(conn, 2, False, "data", "model-y", "h1")
    return conn


def _read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_export_uses_only_human_labels(tmp_path):
    conn = _db(tmp_path)
    res = training_data.export(conn, tmp_path / "out")
    arts = {a["title"]: a for a in _read(tmp_path / "out" / "articles.jsonl")}
    assert arts["FIXTURE Sample Capital hires two"]["label"] == 1
    assert arts["FIXTURE Demo Fund comments"]["label"] == 0
    assert arts["FIXTURE market story"]["label"] == 0 and arts["FIXTURE market story"]["labeled_by"] == "Analyst A"
    assert "FIXTURE unchecked" not in arts          # AI-only outcome
    assert "FIXTURE undone" not in arts             # undone approval doesn't count
    assert arts["FIXTURE Sample Capital hires two"]["prompt_version"] == "v1"

    heads = _read(tmp_path / "out" / "headlines.jsonl")
    sample = [h for h in heads if h["split"] == "rule_rejected_random_sample"]
    assert len(sample) == 1 and sample[0]["label"] == 1 and sample[0]["ai_verdict"] == "move"
    assert sample[0]["summary"] == "fin svc co" and sample[0]["labeled_by"] == "Analyst B"

    ext = {e["article_id"]: e for e in _read(tmp_path / "out" / "extractions.jsonl")}
    assert ext[1]["gold_moves"][0]["new_title"] == "Senior PM"                    # the human correction
    assert [m["full_name"] for m in ext[1]["rejected_ai_moves"]] == ["B Two"]
    assert ext[1]["prompt_versions"] == ["v1"] and ext[1]["reviewers"] == ["Analyst A", "Analyst B"]
    assert 5 not in ext                                                              # only undone actions
    assert (tmp_path / "out" / "datasheet.md").read_text().count("Known biases") == 1
    assert res["articles"] == 3


def test_export_on_empty_database(tmp_path):
    res = training_data.export(database.connect(str(tmp_path / "e.db")), tmp_path / "out")
    assert res == {"headlines": 0, "articles": 0, "extractions": 0, "dir": str(tmp_path / "out")}
