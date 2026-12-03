"""Tests use a fake API client and FIXTURE data only. No real API calls."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
from evaluate import score
from extractor import ExtractionError, check_evidence, extract_moves
from schemas import ExtractionResult, PersonMove

FIXTURE_ARTICLE = (
    "FIXTURE: Jane Example has joined Sample Capital as Head of Credit Trading, "
    "after eight years at Demo Bank. Separately, Sample Capital promoted Tom Test to Managing Director."
)

FIXTURE_JSON = {
    "moves": [
        {"full_name": "Jane Example", "previous_firm": "Demo Bank", "previous_title": None,
         "new_firm": "Sample Capital", "new_title": "Head of Credit Trading", "movement_type": "new_hire",
         "location": None, "evidence": "has joined Sample Capital as Head of Credit Trading",
         "needs_review": False, "review_reason": None},
        {"full_name": "Tom Test", "previous_firm": None, "previous_title": None,
         "new_firm": "Sample Capital", "new_title": "Managing Director", "movement_type": "promotion",
         "location": None, "evidence": "promoted Tom Test to Managing Director",
         "needs_review": False, "review_reason": None},
    ]
}


class FakeModels:
    def __init__(self, text):
        self.text = text

    def generate_content(self, model, contents, config):
        usage = SimpleNamespace(prompt_token_count=120, candidates_token_count=80)
        return SimpleNamespace(text=self.text, usage_metadata=usage)


class FakeClient:
    def __init__(self, text):
        self.models = FakeModels(text)


# ----- schemas -----
def test_schema_accepts_valid_json():
    result = ExtractionResult.model_validate(FIXTURE_JSON)
    assert len(result.moves) == 2


def test_schema_rejects_unknown_movement_type():
    bad = {"moves": [FIXTURE_JSON["moves"][0] | {"movement_type": "hired"}]}
    with pytest.raises(Exception):
        ExtractionResult.model_validate(bad)


# ----- evidence check -----
def test_evidence_found_is_not_flagged():
    moves = [PersonMove(**FIXTURE_JSON["moves"][0])]
    assert check_evidence(moves, FIXTURE_ARTICLE)[0].needs_review is False


def test_invented_evidence_is_flagged():
    move = PersonMove(**FIXTURE_JSON["moves"][0] | {"evidence": "was hired after a long search"})
    checked = check_evidence([move], FIXTURE_ARTICLE)[0]
    assert checked.needs_review is True
    assert "not found" in checked.review_reason


def test_evidence_ignores_curly_quotes_and_spaces():
    article = "She said it’s   a great move."
    move = PersonMove(**FIXTURE_JSON["moves"][0] | {"evidence": "it's a great move"})
    assert check_evidence([move], article)[0].needs_review is False


# ----- extractor with fake client -----
def test_extract_moves_with_fake_client():
    out = extract_moves(FIXTURE_ARTICLE, client=FakeClient(json.dumps(FIXTURE_JSON)), model="fake")
    assert [m.full_name for m in out.moves] == ["Jane Example", "Tom Test"]
    assert out.input_tokens == 120 and out.output_tokens == 80


def test_extract_moves_empty_list():
    out = extract_moves("No people news today.", client=FakeClient('{"moves": []}'), model="fake")
    assert out.moves == []


def test_extract_moves_bad_json_raises():
    with pytest.raises(ExtractionError):
        extract_moves(FIXTURE_ARTICLE, client=FakeClient("not json"), model="fake")


def test_extract_moves_empty_text_raises():
    with pytest.raises(ExtractionError):
        extract_moves("   ", client=FakeClient("{}"), model="fake")


# ----- database -----
def test_save_and_skip_duplicates(tmp_path):
    conn = database.connect(str(tmp_path / "t.db"))
    moves = FIXTURE_JSON["moves"]
    assert database.save_moves(conn, moves, "FIXTURE", "https://example.com/a") == (2, 0)
    assert database.save_moves(conn, moves, "FIXTURE", "https://example.com/a") == (0, 2)
    # same person from a different source is kept (not merged automatically)
    assert database.save_moves(conn, moves[:1], "FIXTURE", "https://example.com/b") == (1, 0)
    assert len(database.load_moves(conn)) == 3


def test_save_skips_rows_without_name(tmp_path):
    conn = database.connect(str(tmp_path / "t.db"))
    row = FIXTURE_JSON["moves"][0] | {"full_name": "  "}
    assert database.save_moves(conn, [row]) == (0, 1)


def test_sql_injection_is_stored_as_text(tmp_path):
    conn = database.connect(str(tmp_path / "t.db"))
    row = FIXTURE_JSON["moves"][0] | {"full_name": "x'); DROP TABLE moves; --"}
    database.save_moves(conn, [row])
    assert len(database.load_moves(conn)) == 1


# ----- evaluation scoring -----
def test_score_counts_missed_and_wrong_fields():
    truth = {"a1": [
        {"full_name": "Jane Example", "previous_firm": "Demo Bank", "new_firm": "Sample Capital",
         "new_title": "Head of Credit Trading", "movement_type": "new_hire"},
        {"full_name": "Tom Test", "previous_firm": None, "new_firm": "Sample Capital",
         "new_title": "Managing Director", "movement_type": "promotion"},
    ]}
    preds = {"a1": [
        {"full_name": "Jane Example", "previous_firm": "Demo Bank", "new_firm": "Sample Capital",
         "new_title": "Head of Credit Trading", "movement_type": "departure"},
        {"full_name": "Someone Else", "movement_type": "other"},
    ]}
    r = score(truth, preds)
    assert r["name_recall"] == 0.5
    assert r["extra_moves"] == 1
    assert r["field_accuracy"]["movement_type"] == 0.0
    assert r["field_accuracy"]["new_firm"] == 1.0
