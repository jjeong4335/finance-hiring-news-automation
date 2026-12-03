"""Claude provider path (fake client), firm normalization, DB migration. No network."""

import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
import extractor
from extractor import ExtractionError, extract_moves, generate_bio
from firm_names import normalize_firm
from schemas import ExtractionResult

ARTICLE = "FIXTURE: Jane Example has joined Sample Capital as Head of Credit Trading on the macro desk."
MOVE = {"full_name": "Jane Example", "previous_firm": None, "previous_title": None,
        "new_firm": "Sample Capital", "new_title": "Head of Credit Trading", "desk_or_team": "Credit Trading",
        "movement_type": "new_hire", "location": None, "evidence": "has joined Sample Capital",
        "needs_review": False, "review_reason": None}


class FakeClaudeMessages:
    def __init__(self, content):
        self.content = content
        self.last_kwargs = None

    def create(self, **kwargs):
        self.last_kwargs = kwargs
        usage = SimpleNamespace(input_tokens=200, output_tokens=60)
        return SimpleNamespace(content=self.content, usage=usage)


class FakeClaude:
    def __init__(self, content):
        self.messages = FakeClaudeMessages(content)


def tool_block(payload):
    return SimpleNamespace(type="tool_use", input=payload)


def text_block(text):
    return SimpleNamespace(type="text", text=text)


# ----- Claude path -----
def test_claude_extraction_uses_forced_tool_and_validates():
    client = FakeClaude([tool_block({"moves": [MOVE]})])
    out = extract_moves(ARTICLE, client=client, model="fake", provider="claude")
    assert out.moves[0].desk_or_team == "Credit Trading"
    assert (out.input_tokens, out.output_tokens) == (200, 60)
    sent = client.messages.last_kwargs
    assert sent["tool_choice"] == {"type": "tool", "name": "record_moves"}
    assert "$ref" not in json.dumps(sent["tools"][0]["input_schema"])
    assert "<article>" in sent["messages"][0]["content"]


def test_claude_missing_tool_call_is_an_error():
    with pytest.raises(ExtractionError):
        extract_moves(ARTICLE, client=FakeClaude([text_block("sorry")]), model="fake", provider="claude")


def test_claude_bio_returns_text():
    bio = generate_bio([MOVE | {"source_url": "https://example.com"}],
                       client=FakeClaude([text_block("  Jane Example joined Sample Capital.  ")]),
                       model="fake", provider="claude")
    assert bio == "Jane Example joined Sample Capital."


def test_unknown_provider(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "other")
    with pytest.raises(ExtractionError):
        extractor.get_provider()


def test_default_model_follows_provider(monkeypatch):
    monkeypatch.delenv("LLM_MODEL", raising=False)
    assert extractor.get_model_name("claude").startswith("claude")
    assert extractor.get_model_name("gemini").startswith("gemini")


def test_inline_refs_removes_defs():
    schema = extractor._inline_refs(ExtractionResult.model_json_schema())
    assert "$defs" not in schema and "$ref" not in json.dumps(schema)
    assert "desk_or_team" in schema["properties"]["moves"]["items"]["properties"]


# ----- firm names -----
@pytest.mark.parametrize("raw,expected", [
    ("Citadel LLC", "Citadel"),
    ("The Goldman Sachs Group, Inc.", "Goldman Sachs"),
    ("J.P. Morgan", "JPMorgan Chase"),
    ("Balyasnay Asset Management", "Balyasny"),
    ("Rothschild & Co", "Rothschild & Co"),
    ("  Sample   Capital, L.P. ", "Sample Capital"),
    ("", None),
    (None, None),
])
def test_normalize_firm(raw, expected):
    assert normalize_firm(raw) == expected


def test_duplicates_detected_after_normalization(tmp_path):
    conn = database.connect(str(tmp_path / "t.db"))
    assert database.save_moves(conn, [MOVE | {"new_firm": "Sample Capital LLC"}], source_url="u") == (1, 0)
    assert database.save_moves(conn, [MOVE | {"new_firm": "Sample Capital"}], source_url="u") == (0, 1)
    assert database.load_moves(conn)["new_firm"].tolist() == ["Sample Capital"]


def test_old_database_gets_desk_column(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE moves (id INTEGER PRIMARY KEY, full_name TEXT NOT NULL, previous_firm TEXT, "
                "previous_title TEXT, new_firm TEXT, new_title TEXT, movement_type TEXT NOT NULL, location TEXT, "
                "evidence TEXT, source_name TEXT, source_url TEXT, publication_date TEXT, approved_at TEXT NOT NULL)")
    old.commit()
    old.close()
    conn = database.connect(path)
    assert database.save_moves(conn, [MOVE]) == (1, 0)
    assert database.load_moves(conn)["desk_or_team"].tolist() == ["Credit Trading"]


# ----- fixes from the first real review batch -----
@pytest.mark.parametrize("raw,expected", [
    ("Fasanara", "Fasanara Capital"),
    ("Fasanara Capital", "Fasanara Capital"),
    ("Rokos Capital Management", "Rokos Capital Management"),
    ("Millennium Management", "Millennium"),
    ("Balyasny Asset Management", "Balyasny"),
    ("Citigroup", "Citi"),
])
def test_aliases_from_real_batch(raw, expected):
    assert normalize_firm(raw) == expected


def test_honorifics_removed_from_names():
    from firm_names import normalize_person
    assert normalize_person("Dr Darran Specter") == "Darran Specter"
    assert normalize_person("Dr. Jane Example") == "Jane Example"
    assert normalize_person("Drew Sample") == "Drew Sample"         # a name, not a title
    assert normalize_person("  Ms  Ann  Fixture ") == "Ann Fixture"


def test_same_person_with_and_without_title_is_one_record(tmp_path):
    conn = database.connect(str(tmp_path / "p.db"))
    database.save_moves(conn, [MOVE | {"full_name": "Dr Jane Example"}], source_url="u")
    assert database.save_moves(conn, [MOVE], source_url="u") == (0, 1)
    assert database.load_moves(conn)["full_name"].tolist() == ["Jane Example"]


# ----- AI second opinion on skipped headlines; reviewer hint -----
def test_check_headlines_batch_with_claude():
    payload = {"results": [{"index": 1, "is_finance_people_move": True, "reason": "MD hire at financial services firm"},
                           {"index": 2, "is_finance_people_move": False, "reason": "trading volume report"}]}
    client = FakeClaude([tool_block(payload)])
    out = extractor.check_headlines([{"title": "Hilco names MD", "summary": "a diversified financial services company"},
                                     {"title": "Cboe volume for November"}], client=client, model="fake", provider="claude")
    assert out == [{"is_move": True, "reason": "MD hire at financial services firm"},
                   {"is_move": False, "reason": "trading volume report"}]
    sent = client.messages.last_kwargs
    assert sent["tool_choice"]["name"] == "record_result"
    assert "1. Hilco names MD  (summary: a diversified financial services company)" in sent["messages"][0]["content"]


def test_check_headlines_missing_answer_is_unknown():
    client = FakeClaude([tool_block({"results": [{"index": 1, "is_finance_people_move": False, "reason": "x"}]})])
    out = extractor.check_headlines([{"title": "a"}, {"title": "b"}], client=client, model="fake", provider="claude")
    assert out[1] == {"is_move": None, "reason": "No answer from the AI"}


def test_hint_is_sent_with_the_article():
    client = FakeClaude([tool_block({"moves": [MOVE]})])
    extract_moves(ARTICLE, client=client, model="fake", provider="claude", hint="A reviewer believes X.")
    content = client.messages.last_kwargs["messages"][0]["content"]
    assert content.startswith("<reviewer_note>A reviewer believes X.") and "<article>" in content
