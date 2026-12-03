"""Ingestion tests with FIXTURE feeds and pages. No network calls."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
import ingest
from schemas import PersonMove

FIXTURE_RSS = """<?xml version="1.0"?>
<rss version="2.0"><channel><title>FIXTURE feed</title>
<item>
  <title>FIXTURE Sample Capital Appoints Jane Example as Head of Credit Trading</title>
  <link>https://example.com/a1</link>
  <pubDate>Tue, 02 Dec 2026 14:00:00 GMT</pubDate>
  <description>&lt;p&gt;Sample Capital, an asset management firm, announced...&lt;/p&gt;</description>
</item>
<item>
  <title>FIXTURE Demo Foods Launches New Snack Line</title>
  <link>https://example.com/a2</link>
  <pubDate>Tue, 02 Dec 2026 15:00:00 GMT</pubDate>
  <description>A new product.</description>
</item>
<item>
  <title>FIXTURE Test Pharma Names New Chief Medical Officer</title>
  <link>https://example.com/a3</link>
  <description>Biotech hire.</description>
</item>
</channel></rss>"""

FIXTURE_ATOM = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>FIXTURE</title>
<entry><title>FIXTURE Bank promotes Tom Test to Managing Director</title>
<link href="https://example.com/b1"/><updated>2026-12-01T10:00:00Z</updated>
<summary>Demo Bank news</summary></entry>
</feed>"""

FIXTURE_PAGE = """<html><body><nav><p>Home | News | Contact us and other links here</p></nav>
<article>
<p>FIXTURE: Sample Capital today announced that Jane Example has joined the firm as Head of Credit Trading.</p>
<p>Jane Example previously spent eight years at Demo Bank, where she led the European credit desk team.</p>
<p>Short caption</p>
<p>Sample Capital is a fictional asset manager used only for testing this prototype pipeline.</p>
</article><footer><p>Copyright notice and long footer text that should be removed entirely.</p></footer>
</body></html>"""


def fake_fetcher(url):
    if url == "feed":
        return FIXTURE_RSS
    if url == "atom":
        return FIXTURE_ATOM
    return FIXTURE_PAGE


def test_filter_needs_people_move_and_finance():
    assert ingest.is_people_move("Sample Capital Appoints Jane Example as CFO")
    assert not ingest.is_people_move("Demo Foods Launches New Snack Line")
    assert not ingest.is_people_move("Test Pharma Names New Chief Medical Officer", "Biotech hire.")


def test_parse_rss_and_atom():
    rss = ingest.parse_feed(FIXTURE_RSS)
    assert len(rss) == 3
    assert rss[0]["link"] == "https://example.com/a1"
    assert rss[0]["published"] == "2026-12-02"
    assert "<p>" not in rss[0]["summary"]
    atom = ingest.parse_feed(FIXTURE_ATOM)
    assert atom[0]["link"] == "https://example.com/b1"
    assert atom[0]["published"] == "2026-12-01"


def test_extract_text_drops_nav_footer_and_short_lines():
    text = ingest.extract_text(FIXTURE_PAGE)
    assert "Jane Example has joined" in text
    assert "Home | News" not in text
    assert "Copyright" not in text
    assert "Short caption" not in text


def test_run_ingest_saves_only_matches_and_dedupes(tmp_path):
    conn = database.connect(str(tmp_path / "t.db"))
    feeds = [{"name": "FIXTURE feed", "url": "feed"}]
    stats = ingest.run_ingest(conn, feeds, fetcher=fake_fetcher, robots=lambda u: True, delay=0)
    assert stats["saved"] == 1 and stats["matched"] == 1
    again = ingest.run_ingest(conn, feeds, fetcher=fake_fetcher, robots=lambda u: True, delay=0)
    assert again["saved"] == 0 and again["already_had"] == 1


def test_run_ingest_respects_robots(tmp_path):
    conn = database.connect(str(tmp_path / "t.db"))
    stats = ingest.run_ingest(conn, [{"name": "F", "url": "feed"}], fetcher=fake_fetcher,
                              robots=lambda u: False, delay=0)
    assert stats["saved"] == 0 and stats["blocked_by_robots"] == 1


def test_broken_feed_does_not_stop_others(tmp_path):
    conn = database.connect(str(tmp_path / "t.db"))

    def flaky(url):
        if url == "broken":
            raise ConnectionError("down")
        return fake_fetcher(url)

    feeds = [{"name": "broken", "url": "broken"}, {"name": "atom", "url": "atom"}]
    stats = ingest.run_ingest(conn, feeds, fetcher=flaky, robots=lambda u: True, delay=0)
    assert stats["errors"] == 1 and stats["saved"] == 1


def test_run_analyze_stores_result_for_review(tmp_path):
    conn = database.connect(str(tmp_path / "t.db"))
    database.add_article(conn, "https://example.com/a1", "FIXTURE", "F", "2026-12-02", "FIXTURE text")

    def fake_extract(text):
        move = PersonMove(full_name="Jane Example", movement_type="new_hire", evidence="FIXTURE text")
        return SimpleNamespace(moves=[move], model="fake", seconds=0.1, input_tokens=10, output_tokens=5)

    stats = ingest.run_analyze(conn, extractor=fake_extract, delay=0)
    assert stats["extracted"] == 1
    art = database.list_articles(conn, statuses=("extracted",))[0]
    assert json.loads(art["extraction_json"])["moves"][0]["full_name"] == "Jane Example"
