"""Ingestion tests with FIXTURE feeds and pages. No network calls."""

import json

import pytest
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


# ----- bulk review queue -----
def _move(name, flagged=False):
    return {"full_name": name, "previous_firm": None, "previous_title": None, "new_firm": "Sample Capital, LLC",
            "new_title": "PM", "desk_or_team": None, "movement_type": "new_hire", "location": None,
            "evidence": "x", "needs_review": flagged, "review_reason": "test" if flagged else None}


def _queue_db(tmp_path):
    conn = database.connect(str(tmp_path / "q.db"))
    database.add_article(conn, "https://example.com/1", "FIXTURE one", "F", "2026-12-01", "t")
    database.add_article(conn, "https://example.com/2", "FIXTURE two", "F", "2026-12-02", "t")
    database.set_article_result(conn, 1, "extracted", json.dumps({"moves": [_move("A One"), _move("B Two", True)]}))
    database.set_article_result(conn, 2, "extracted", json.dumps({"moves": [_move("C Three")]}))
    return conn


def test_pending_moves_lists_all_articles(tmp_path):
    rows = database.pending_moves(_queue_db(tmp_path))
    assert [r["full_name"] for r in rows] == ["C Three", "A One", "B Two"]  # newest article first
    assert rows[0]["source_url"] == "https://example.com/2"
    assert [r["needs_review"] for r in rows] == [False, False, True]


def test_bulk_approve_keeps_flagged_rows_pending(tmp_path):
    conn = _queue_db(tmp_path)
    rows = database.pending_moves(conn)
    unflagged = [r for r in rows if not r["needs_review"]]
    assert database.approve_queue_rows(conn, unflagged) == (2, 0)
    saved = database.load_moves(conn)
    assert sorted(saved["full_name"]) == ["A One", "C Three"]
    assert set(saved["new_firm"]) == {"Sample Capital"}          # normalized on save
    remaining = database.pending_moves(conn)
    assert [r["full_name"] for r in remaining] == ["B Two"]
    assert remaining[0]["move_id"] == rows[2]["move_id"]          # same id before and after
    statuses = dict(conn.execute("SELECT id, status FROM articles").fetchall())
    assert statuses == {1: "extracted", 2: "reviewed"}


def test_bulk_discard_and_edits(tmp_path):
    conn = _queue_db(tmp_path)
    rows = database.pending_moves(conn)
    edited = [r | {"new_title": "Senior PM"} for r in rows if r["full_name"] == "A One"]
    database.approve_queue_rows(conn, edited)
    assert database.load_moves(conn)["new_title"].tolist() == ["Senior PM"]
    rest = database.pending_moves(conn)
    assert database.discard_queue_rows(conn, rest) == 2
    assert database.pending_moves(conn) == []
    assert len(database.load_moves(conn)) == 1


def test_zero_move_articles_skip_the_queue(tmp_path):
    conn = database.connect(str(tmp_path / "z.db"))
    database.add_article(conn, "https://example.com/z", "FIXTURE", "F", None, "no people here")
    fake = lambda text: SimpleNamespace(moves=[], model="fake", seconds=0.1, input_tokens=1, output_tokens=1)
    stats = ingest.run_analyze(conn, extractor=fake, delay=0)
    assert stats["no_moves"] == 1
    assert database.pending_moves(conn) == []


# ----- watch mode -----
def test_watch_runs_cycles_and_survives_errors(tmp_path):
    conn = database.connect(str(tmp_path / "w.db"))
    calls, sleeps = [], []

    def ingest_fn():
        calls.append("ingest")
        if len(calls) == 2:
            raise ConnectionError("feed down")
        return {"saved": 1}

    cycles = ingest.watch(conn, [], interval_minutes=1, max_cycles=3, sleep=sleeps.append,
                          ingest_fn=ingest_fn, analyze_fn=lambda: {"extracted": 1})
    assert cycles == 3 and len(calls) == 3
    assert sleeps == [300, 300]  # interval raised to the 5-minute minimum, no sleep after last cycle


# ----- stricter filter, dedupe, cleanup (headlines taken from a real run) -----
@pytest.mark.parametrize("title,expected", [
    ("Morphic Medical Strengthens Executive Team to Accelerate U.S. Pathway", False),
    ("Lycia Therapeutics Reports Third Quarter 2026 Financial Results and Recent Highlights", False),
    ("Financial Planning Expert David Jordan Details What Retirees Should Understand About Taxes", False),
    ("Westfield Specialty Names Brian Thompson Global Head of Accident & Health", False),
    ("Sample Capital Appoints Jane Example as Head of Credit Trading", True),
    ("Demo Bancorp Names New Chief Financial Officer", True),
    ("Hedge fund adds former portfolio manager from rival", True),
    ("Asset manager promotes Tom Test to chief investment officer", True),
])
def test_stricter_finance_filter(title, expected):
    assert ingest.is_people_move(title) is expected


def test_canonical_url_drops_tracking():
    assert ingest.canonical_url("https://WWW.Example.com/news/a1/?utm_source=rss#top") == "https://www.example.com/news/a1"


def test_same_release_from_two_feeds_saved_once(tmp_path):
    conn = database.connect(str(tmp_path / "d.db"))
    rss_a = FIXTURE_RSS
    rss_b = FIXTURE_RSS.replace("https://example.com/a1", "https://example.com/a1?tc=feed2")
    rss_c = FIXTURE_RSS.replace("https://example.com/a1", "https://mirror.example.org/other-path")
    pages = {"a": rss_a, "b": rss_b, "c": rss_c}
    fetcher = lambda url: pages.get(url, FIXTURE_PAGE)
    feeds = [{"name": n, "url": n} for n in "abc"]
    stats = ingest.run_ingest(conn, feeds, fetcher=fetcher, robots=lambda u: True, delay=0)
    assert stats["saved"] == 1 and stats["already_had"] == 2


def test_cleanup_marks_duplicates_and_non_finance(tmp_path):
    conn = database.connect(str(tmp_path / "c.db"))
    t1 = "Sample Capital Appoints Jane Example as Head of Credit Trading"
    database.add_article(conn, "https://example.com/1", t1, "F", None, "text")
    database.add_article(conn, "https://example.com/1b", t1, "F", None, "text")
    database.add_article(conn, "https://example.com/2", "Lycia Therapeutics Reports Third Quarter Financial Results", "F", None, "text")
    stats = ingest.cleanup(conn)
    assert stats == {"duplicates": 1, "filtered_out": 1}
    statuses = dict(conn.execute("SELECT id, status FROM articles").fetchall())
    assert statuses == {1: "new", 2: "duplicate", 3: "filtered_out"}


def test_fetch_retries_on_connection_reset(monkeypatch):
    import requests
    calls = []

    def flaky_get(url, timeout):
        calls.append(url)
        if len(calls) < 2:
            raise requests.ConnectionError("Connection reset by peer")
        return SimpleNamespace(text="ok", raise_for_status=lambda: None)

    monkeypatch.setattr(ingest._session, "get", flaky_get)
    monkeypatch.setattr(ingest.time, "sleep", lambda s: None)
    assert ingest.fetch("https://example.com") == "ok" and len(calls) == 2


def test_filter_reason_explains_rejections():
    assert ingest.filter_reason("Sample Capital Appoints Jane Example as CIO") == "match"
    assert ingest.filter_reason("Lycia Therapeutics Reports Financial Results").startswith("excluded")
    assert ingest.filter_reason("Demo Foods Names New Chief Marketing Officer") == "people move, but no finance signal"
    assert ingest.filter_reason("Demo Foods Launches Snack") == "no people-move word in headline"


def test_check_feeds_prints_keep_and_skip(capsys):
    ingest.check_feeds([{"name": "FIXTURE", "url": "feed"}], fetcher=fake_fetcher)
    out = capsys.readouterr().out
    assert "1 kept" in out and "KEEP  FIXTURE Sample Capital" in out
    assert "SKIP  [excluded (earnings / healthcare / advice)] FIXTURE Test Pharma" in out


# ----- finance trade press feeds + LLM finance check (stage 2) -----
def test_trade_press_skips_finance_keyword_check():
    title = "Fasanara hires senior quant ODD specialist"  # real Hedgeweek headline
    assert ingest.filter_reason(title) == "people move, but no finance signal"
    assert ingest.filter_reason(title, require_finance=False) == "match"
    assert ingest.needs_finance_check({"finance_only": True}) is False
    assert ingest.needs_finance_check({}) is True


def _analyze_with(tmp_path, flags):
    conn = database.connect(str(tmp_path / "f.db"))
    database.add_article(conn, "https://example.com/x", "FIXTURE", "F", None, "FIXTURE text")

    def fake_extract(text):
        moves = [PersonMove(full_name=f"Person {i}", movement_type="new_hire", evidence="FIXTURE text",
                            is_financial_services=flag) for i, flag in enumerate(flags)]
        return SimpleNamespace(moves=moves, model="fake", seconds=0.1, input_tokens=1, output_tokens=1)

    stats = ingest.run_analyze(conn, extractor=fake_extract, delay=0)
    return conn, stats


def test_llm_marks_non_finance_article(tmp_path):
    conn, stats = _analyze_with(tmp_path, [False])  # e.g. a PE-owned software company
    assert stats["not_finance"] == 1
    assert database.pending_moves(conn) == []


def test_mixed_article_flags_non_finance_rows(tmp_path):
    conn, stats = _analyze_with(tmp_path, [True, False, None])
    assert stats["extracted"] == 1
    rows = {r["full_name"]: r for r in database.pending_moves(conn)}
    assert rows["Person 0"]["needs_review"] is False
    assert rows["Person 1"]["needs_review"] is True and "financial services" in rows["Person 1"]["review_reason"]
    assert rows["Person 2"]["needs_review"] is False  # unclear is kept, not punished


# ----- headline verbs on real Hedgeweek headlines (finance_only feed) -----
REAL_MOVES = [
    "Fasanara hires senior quant ODD specialist",
    "Citadel hires Anchorage Capital analyst for London high yield team",
    "BlueCrest rates trader Ben Turner departs after seven months as partner",
    "Fasanara Capital hires Susquehanna veteran for sports trading role",
    "Millennium hires senior oil traders from Vitol and Gunvor",
    "Citadel hires former Citi emerging markets rates head as macro portfolio manager",
    "Balyasny hires Jain Global's former APAC portfolio finance head",
]
REAL_NON_MOVES = [
    "D1 Capital gains 6.4% in November, up 26.3% this year",
    "Glilot Capital's AI hedge fund targets $200m",
    "Citadel Securities sees December rebound as systematic funds rebuild exposure",
    "Numerai AUM surges towards $1bn as AI hedge fund prepares soft-close",
    "Governments lean on hedge funds to absorb rising bond issuance",
    "Traders build $40m options bet on Fed cuts as soon as late 2027",
    "Saranac triples hedge fund allocation to nearly 15% as it adjusts portfolio hedges",
    "InCred launches emerging markets long/short credit hedge fund",
    "Point72 more than doubles Mastercard stake in Q3",
    "No, AI isn't lowering the barrier to entry for quant hedge funds",
    "South Korean stocks rally as authorities move to expand $8bn market stabilisation fund",
    "Standard Chartered to arrange $600m emerging markets infrastructure CLO",
]


def test_headline_filter_on_real_trade_press():
    summary = "The head of credit, a partner and the president of the fund commented."  # job titles everywhere
    kept_moves = [t for t in REAL_MOVES if ingest.is_people_move(t, summary, require_finance=False)]
    kept_non = [t for t in REAL_NON_MOVES if ingest.is_people_move(t, summary, require_finance=False)]
    assert kept_moves == REAL_MOVES           # recall: no real move lost
    assert kept_non == []                     # precision on this sample: 12/12 non-moves dropped


def test_job_titles_in_summary_no_longer_count_as_moves():
    assert ingest.filter_reason("D1 Capital gains 6.4% in November", "head of trading, partner") \
        == "no people-move word in headline"


def test_reanalyze_refilters_then_reextracts(tmp_path, monkeypatch):
    conn = database.connect(str(tmp_path / "r.db"))
    monkeypatch.setattr(ingest, "load_feeds_safe", lambda: [{"name": "Hedgeweek", "finance_only": True}])
    database.add_article(conn, "https://example.com/m", REAL_MOVES[1], "Hedgeweek", None, "FIXTURE text")
    database.add_article(conn, "https://example.com/n", REAL_NON_MOVES[0], "Hedgeweek", None, "FIXTURE text")
    for i in (1, 2):
        database.set_article_result(conn, i, "extracted", json.dumps({"moves": [_move(f"Old {i}")]}))

    def fake_extract(text):
        return SimpleNamespace(moves=[PersonMove(full_name="New Person", movement_type="new_hire",
                                                 evidence="FIXTURE text", is_financial_services=True)],
                               model="fake", seconds=0.1, input_tokens=1, output_tokens=1)

    stats = ingest.reanalyze(conn, extractor=fake_extract, delay=0)
    assert stats["requeued"] == 1 and stats["filtered_out"] == 1 and stats["extracted"] == 1
    assert [r["full_name"] for r in database.pending_moves(conn)] == ["New Person"]


def test_blocked_article_page_falls_back_to_feed_summary(tmp_path):
    conn = database.connect(str(tmp_path / "b.db"))

    def blocked_pages(url):
        if url == "feed":
            return FIXTURE_RSS
        raise ConnectionError("403 Forbidden")

    stats = ingest.run_ingest(conn, [{"name": "F", "url": "feed"}], fetcher=blocked_pages,
                              robots=lambda u: True, delay=0)
    assert stats["saved"] == 1
    text = database.list_articles(conn)[0]["text"]
    assert text.startswith("FIXTURE Sample Capital Appoints") and "asset management firm" in text


# ----- spot-checking rejections -----
def _rejected_db(tmp_path):
    conn = database.connect(str(tmp_path / "a.db"))
    for i, status in enumerate(["no_moves", "not_finance", "filtered_out"], 1):
        database.add_article(conn, f"https://example.com/{i}", f"FIXTURE {status}", "F", None, "t")
        moves = {"moves": [_move("Kept Person")]} if status == "not_finance" else {"moves": []}
        database.set_article_result(conn, i, status, json.dumps(moves))
    return conn


def test_rejections_listed_until_checked(tmp_path):
    conn = _rejected_db(tmp_path)
    assert len(database.list_rejections(conn)) == 3
    database.confirm_rejection(conn, 1)
    assert [r["status"] for r in database.list_rejections(conn)] == ["filtered_out", "not_finance"]


def test_restore_not_finance_goes_to_queue_flagged(tmp_path):
    conn = _rejected_db(tmp_path)
    assert database.restore_article(conn, 2) == "Review Queue"
    row = database.pending_moves(conn)[0]
    assert row["full_name"] == "Kept Person" and row["needs_review"] is True
    assert "Restored by reviewer" in row["review_reason"]


def test_restore_without_moves_opens_for_manual_pass(tmp_path):
    conn = _rejected_db(tmp_path)
    assert database.restore_article(conn, 1) == "Single Article Analyzer"
    assert [a["status"] for a in database.list_articles(conn)] == ["missed"]


def test_audit_stats_measure_each_stage(tmp_path):
    conn = _rejected_db(tmp_path)
    database.confirm_rejection(conn, 1)      # AI was right
    database.restore_article(conn, 2)        # AI was wrong
    database.restore_article(conn, 3)        # rules were wrong
    assert database.audit_stats(conn) == {
        "no_moves": {"checked": 1, "restored": 0},
        "not_finance": {"checked": 1, "restored": 1},
        "filtered_out": {"checked": 1, "restored": 1},
    }


def test_old_articles_table_gets_audit_column(tmp_path):
    import sqlite3
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE articles (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL UNIQUE, title TEXT, "
                "source_name TEXT, publication_date TEXT, text TEXT NOT NULL, fetched_at TEXT NOT NULL, "
                "status TEXT NOT NULL DEFAULT 'new', extraction_json TEXT, error TEXT)")
    old.commit(); old.close()
    conn = database.connect(path)
    database.add_article(conn, "https://example.com/o", "FIXTURE", "F", None, "t")
    database.set_article_result(conn, 1, "no_moves", "{}")
    database.confirm_rejection(conn, 1)
    assert database.audit_stats(conn)["no_moves"] == {"checked": 1, "restored": 0}


# ----- AI quality from review decisions -----
def test_review_metrics_from_queue_decisions(tmp_path):
    conn = _queue_db(tmp_path)                       # A One, B Two (flagged), C Three
    rows = {r["full_name"]: r for r in database.pending_moves(conn)}
    edited_a = rows["A One"] | {"new_title": "Senior PM", "desk_or_team": "Macro"}
    database.approve_queue_rows(conn, [edited_a, rows["C Three"]])
    database.discard_queue_rows(conn, [rows["B Two"]])
    m = database.review_metrics(conn)
    assert (m["reviewed"], m["saved"], m["discarded"]) == (3, 2, 1)
    assert m["precision"] == 0.667
    assert m["saved_without_any_edit"] == 0.5
    assert m["field_correction_rate"]["new_title"] == 0.5
    assert m["field_correction_rate"]["full_name"] == 0.0
    assert m["flagged"] == {"count": 1, "discard_rate": 1.0}
    assert m["unflagged"] == {"count": 2, "discard_rate": 0.0}


def test_review_metrics_ignore_empty_vs_none(tmp_path):
    conn = _queue_db(tmp_path)
    row = database.pending_moves(conn)[0] | {"location": "", "desk_or_team": float("nan")}  # editor artifacts
    database.approve_queue_rows(conn, [row])
    assert database.review_metrics(conn)["saved_without_any_edit"] == 1.0


def test_review_metrics_empty(tmp_path):
    m = database.review_metrics(database.connect(str(tmp_path / "e.db")))
    assert m["reviewed"] == 0 and m["precision"] is None



def test_stale_rows_still_hit_the_right_move(tmp_path):
    """Rows picked before another action on the same article must still log/remove the right move."""
    conn = _queue_db(tmp_path)
    rows = {r["full_name"]: r for r in database.pending_moves(conn)}   # snapshot
    database.approve_queue_rows(conn, [rows["A One"]])                 # same article as B Two
    database.discard_queue_rows(conn, [rows["B Two"]])                 # stale snapshot row
    assert [r["full_name"] for r in database.pending_moves(conn)] == ["C Three"]
    logged = [json.loads(a)["full_name"] for (a,) in conn.execute("SELECT ai_json FROM review_log")]
    assert logged == ["A One", "B Two"]


# ----- rule fixes from the second (unseen) batch -----
@pytest.mark.parametrize("title,expected", [
    ("Parvus calls for Accor CEO's departure after €1.6bn Ennismore deal", False),
    ("Performance coaches harder to hire than PMs, says Point72", False),
    ("Demo Bank and Sample Capital form joint venture for private credit", False),
    ("Activist urges Demo Bank chief to step down", False),
    # real moves from the same batch must still pass
    ("Aspire Commodities hires two energy traders amid US power market volatility", True),
    ("Hudson River Trading hires former D.E. Shaw researcher from OpenAI", True),
    ("Balyasny adds Schonfeld macro head in Dubai", True),
    ("Citadel hires Hartree options chief as commodities trading partner", True),
    ("Former Rokos CTO joins Symmetry Investments", True),
    ("Sample Capital CIO to join Demo Bank", True),
])
def test_rule_fixes_on_unseen_batch(title, expected):
    assert ingest.is_people_move(title, require_finance=False) is expected


def test_earlier_real_moves_still_pass():
    assert all(ingest.is_people_move(t, require_finance=False) for t in REAL_MOVES)


# ----- measuring the rule filter's recall -----
def test_rejected_headlines_are_logged_once(tmp_path):
    conn = database.connect(str(tmp_path / "h.db"))
    feeds = [{"name": "FIXTURE feed", "url": "feed"}]
    ingest.run_ingest(conn, feeds, fetcher=fake_fetcher, robots=lambda u: True, delay=0)
    ingest.run_ingest(conn, feeds, fetcher=fake_fetcher, robots=lambda u: True, delay=0)   # second poll
    logged = {r["title"]: r["reason"] for r in database.sample_rejected_headlines(conn, 50)}
    assert set(logged) == {"FIXTURE Demo Foods Launches New Snack Line",
                           "FIXTURE Test Pharma Names New Chief Medical Officer"}
    assert database.rule_filter_stats(conn)["rejected_total"] == 2


def test_rule_filter_miss_rate_estimate(tmp_path):
    conn = database.connect(str(tmp_path / "m.db"))
    for i in range(10):
        database.log_rejected_headline(conn, f"https://example.com/{i}", "F", f"FIXTURE {i}", None, "x")
    sample = database.sample_rejected_headlines(conn, 4)
    database.audit_rejected_headline(conn, sample[0]["id"], "missed")
    for row in sample[1:]:
        database.audit_rejected_headline(conn, row["id"], "correct")
    stats = database.rule_filter_stats(conn)
    assert stats == {"rejected_total": 10, "checked": 4, "missed": 1, "miss_rate": 0.25, "estimated_missed": 2}
    assert len(database.sample_rejected_headlines(conn, 50)) == 6          # checked ones aren't re-sampled


def test_missed_headline_goes_to_inbox(tmp_path):
    conn = database.connect(str(tmp_path / "r.db"))
    database.log_rejected_headline(conn, "https://example.com/z", "F", "FIXTURE Demo Bank taps new CRO", None, "x")
    row = database.sample_rejected_headlines(conn, 1)[0]
    assert ingest.restore_headline(conn, row, fetcher=lambda u: FIXTURE_PAGE, robots=lambda u: True)
    art = database.list_articles(conn)[0]
    assert art["status"] == "new" and "Jane Example has joined" in art["text"]


# ----- retrying failed extractions -----
def test_busy_service_failure_is_retried_next_cycle(tmp_path):
    from extractor import ExtractionError
    conn = database.connect(str(tmp_path / "busy.db"))
    database.add_article(conn, "https://example.com/b", "FIXTURE", "F", None, "FIXTURE text")
    calls = []

    def flaky_extract(text):
        calls.append(1)
        if len(calls) == 1:
            raise ExtractionError("Server error: 503 UNAVAILABLE")
        return SimpleNamespace(moves=[PersonMove(full_name="Jane Example", movement_type="new_hire",
                                                 evidence="FIXTURE text", is_financial_services=True)],
                               model="fake", seconds=0.1, input_tokens=1, output_tokens=1)

    assert ingest.run_analyze(conn, extractor=flaky_extract, delay=0)["errors"] == 1
    assert ingest.run_analyze(conn, extractor=flaky_extract, delay=0)["extracted"] == 1
    art = database.list_articles(conn)[0]
    assert art["status"] == "extracted" and art["error"] is None


def test_permanent_failure_stops_after_max_attempts(tmp_path):
    from extractor import ExtractionError
    conn = database.connect(str(tmp_path / "perm.db"))
    database.add_article(conn, "https://example.com/p", "FIXTURE", "F", None, "FIXTURE text")

    def always_fails(text):
        raise ExtractionError("AI output did not match the expected format")

    for _ in range(database.MAX_ATTEMPTS + 2):
        ingest.run_analyze(conn, extractor=always_fails, delay=0)
    art = database.list_articles(conn)[0]
    assert art["attempts"] == database.MAX_ATTEMPTS and database.articles_to_analyze(conn) == []


# ----- background moves (the HRT case: "follows several hires during 2025, including ...") -----
def test_background_moves_are_flagged_and_dated(tmp_path):
    conn = database.connect(str(tmp_path / "bg.db"))
    database.add_article(conn, "https://example.com/bg", "FIXTURE Sample Capital hires Dan Demo", "F", "2026-11-24", "t")

    def fake_extract(text):
        return SimpleNamespace(moves=[
            PersonMove(full_name="Dan Demo", movement_type="new_hire", evidence="t", is_financial_services=True,
                       is_background=False, desk_or_team="hardware engineering"),
            PersonMove(full_name="Eve Fixture", movement_type="new_hire", evidence="t", is_financial_services=True,
                       is_background=True, effective_date="2025"),
        ], model="fake", seconds=0.1, input_tokens=1, output_tokens=1)

    ingest.run_analyze(conn, extractor=fake_extract, delay=0)
    rows = {r["full_name"]: r for r in database.pending_moves(conn)}
    assert rows["Dan Demo"]["needs_review"] is False                       # pre-checked in the queue
    assert rows["Eve Fixture"]["needs_review"] is True                     # unticked, a person decides
    assert rows["Eve Fixture"]["review_reason"] == "Earlier move mentioned as context (2025)"

    database.approve_queue_rows(conn, [rows["Eve Fixture"]])               # reviewer keeps it for mapping
    saved = database.load_moves(conn).iloc[0]
    assert saved["effective_date"] == "2025" and saved["publication_date"] == "2026-11-24"


def test_new_fields_reach_both_providers():
    import extractor
    from google.genai import _transformers as t, Client
    from schemas import ExtractionResult
    gem = t.t_schema(Client(api_key="x")._api_client, ExtractionResult).properties["moves"].items.properties
    cla = extractor._inline_refs(ExtractionResult.model_json_schema())["properties"]["moves"]["items"]["properties"]
    for field in ("effective_date", "is_background"):
        assert field in gem and field in cla


# ----- immediate actions + undo -----
def test_undo_discard_puts_row_back(tmp_path):
    conn = _queue_db(tmp_path)
    row = next(r for r in database.pending_moves(conn) if r["full_name"] == "C Three")
    database.discard_queue_rows(conn, [row])
    assert "C Three" not in [r["full_name"] for r in database.pending_moves(conn)]
    assert database.undo_last(conn) == "Restored C Three"
    back = next(r for r in database.pending_moves(conn) if r["full_name"] == "C Three")
    assert back["move_id"] == row["move_id"]
    assert database.review_metrics(conn)["reviewed"] == 0          # undone actions don't count


def test_undo_save_removes_record_and_keeps_edits(tmp_path):
    conn = _queue_db(tmp_path)
    row = next(r for r in database.pending_moves(conn) if r["full_name"] == "A One")
    database.approve_queue_rows(conn, [row | {"new_title": "Senior PM"}])
    assert len(database.load_moves(conn)) == 1
    assert database.undo_last(conn) == "Unsaved A One"
    assert len(database.load_moves(conn)) == 0
    back = next(r for r in database.pending_moves(conn) if r["full_name"] == "A One")
    assert back["new_title"] == "Senior PM"                        # the person's edit survives


def test_undo_reopens_a_finished_article(tmp_path):
    conn = _queue_db(tmp_path)
    row = next(r for r in database.pending_moves(conn) if r["full_name"] == "C Three")  # only move in article 2
    database.approve_queue_rows(conn, [row])
    assert dict(conn.execute("SELECT id, status FROM articles").fetchall())[2] == "reviewed"
    database.undo_last(conn)
    assert dict(conn.execute("SELECT id, status FROM articles").fetchall())[2] == "extracted"


def test_undo_any_recent_action_not_just_last(tmp_path):
    conn = _queue_db(tmp_path)
    rows = {r["full_name"]: r for r in database.pending_moves(conn)}
    database.discard_queue_rows(conn, [rows["A One"]])
    database.approve_queue_rows(conn, [rows["C Three"]])
    recent = database.recent_actions(conn)
    assert [(a["full_name"], a["action"]) for a in recent] == [("C Three", "saved"), ("A One", "discarded")]
    database.undo_action(conn, recent[1]["log_id"])                # undo the older one
    assert "A One" in [r["full_name"] for r in database.pending_moves(conn)]
    assert len(database.load_moves(conn)) == 1                     # C Three stays saved
    assert database.undo_action(conn, recent[1]["log_id"]) == "Nothing to undo"


def test_undo_with_nothing_to_undo(tmp_path):
    assert database.undo_last(database.connect(str(tmp_path / "n.db"))) == "Nothing to undo"


def test_app_and_watcher_can_write_at_the_same_time(tmp_path):
    """Two connections (the app and ingest --watch) writing concurrently must not fail."""
    import threading
    path = str(tmp_path / "c.db")
    database.connect(path)
    errors = []

    def writer(tag):
        try:
            conn = database.connect(path)
            for i in range(50):
                database.log_rejected_headline(conn, f"https://example.com/{tag}/{i}", "F", "t", None, "x")
        except Exception as e:
            errors.append(e)

    threads = [threading.Thread(target=writer, args=(t,)) for t in "ab"]
    [t.start() for t in threads]; [t.join() for t in threads]
    assert errors == [] and database.rule_filter_stats(database.connect(path))["rejected_total"] == 100


# ----- collecting a past period (backfill) -----
def _rss(items):
    body = "".join(
        f"<item><title>{t}</title><link>https://example.com/{slug}</link>"
        + (f"<pubDate>{d}</pubDate>" if d else "") + "</item>"
        for t, slug, d in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>F</title>{body}</channel></rss>'


PAGES = {
    "feed": _rss([("Sample Capital hires Jane Example", "p1a", "Wed, 03 Dec 2026 10:00:00 GMT"),
                  ("Demo Bank posts record quarter", "p1b", "Tue, 02 Dec 2026 10:00:00 GMT")]),
    "feed?paged=2": _rss([("Test Fund hires Tom Test", "p2a", "Fri, 28 Nov 2026 10:00:00 GMT"),
                          ("Undated Fund hires Ann Fixture", "p2b", None)]),
    "feed?paged=3": _rss([("Old Fund hires Bob Sample", "p3a", "Mon, 10 Nov 2026 10:00:00 GMT")]),
    "feed?paged=4": _rss([("Older Fund hires Cara Demo", "p4a", "Mon, 03 Nov 2026 10:00:00 GMT")]),
}


def _pages(url):
    return PAGES.get(url, FIXTURE_PAGE)


def test_backfill_reads_back_until_the_period_starts(tmp_path):
    conn = database.connect(str(tmp_path / "bf.db"))
    feed = {"name": "Hedgeweek", "url": "feed", "finance_only": True, "pageable": True}
    stats = ingest.run_backfill(conn, [feed], "2026-11-20", "2026-12-03", fetcher=_pages,
                                robots=lambda u: True, delay=0)
    titles = sorted(a["title"] for a in database.list_articles(conn))
    assert titles == ["Sample Capital hires Jane Example", "Test Fund hires Tom Test"]
    assert stats["pages_read"] == 3          # page 3 is all older than the period -> stop, page 4 never read
    assert stats["undated"] == 1 and stats["outside_period"] == 1


def test_backfill_respects_the_end_date(tmp_path):
    conn = database.connect(str(tmp_path / "bf2.db"))
    feed = {"name": "Hedgeweek", "url": "feed", "finance_only": True, "pageable": True}
    ingest.run_backfill(conn, [feed], "2026-11-01", "2026-11-30", fetcher=_pages, robots=lambda u: True, delay=0)
    titles = sorted(a["title"] for a in database.list_articles(conn))
    assert titles == ["Old Fund hires Bob Sample", "Older Fund hires Cara Demo", "Test Fund hires Tom Test"]


def test_backfill_stops_if_site_ignores_paging(tmp_path):
    conn = database.connect(str(tmp_path / "bf3.db"))
    same = lambda url: PAGES["feed"] if url.startswith("feed") else FIXTURE_PAGE
    feed = {"name": "X", "url": "feed", "finance_only": True, "pageable": True}
    stats = ingest.run_backfill(conn, [feed], "2026-11-01", "2026-12-31", fetcher=same,
                                robots=lambda u: True, delay=0)
    assert stats["pages_read"] == 1


def test_backfill_non_pageable_feed_reads_one_page(tmp_path):
    conn = database.connect(str(tmp_path / "bf4.db"))
    feed = {"name": "PRN", "url": "feed", "finance_only": True}
    stats = ingest.run_backfill(conn, [feed], "2026-11-01", "2026-12-31", fetcher=_pages,
                                robots=lambda u: True, delay=0)
    assert stats["pages_read"] == 1


def test_page_url():
    assert ingest.page_url("https://x.com/feed/", 1) == "https://x.com/feed/"
    assert ingest.page_url("https://x.com/feed/", 3) == "https://x.com/feed/?paged=3"
    assert ingest.page_url("https://x.com/feed/?cat=2", 2) == "https://x.com/feed/?cat=2&paged=2"


# ----- getting one article from a pasted link -----
ARTICLE_HTML = """<html><head><title>Ignored title</title>
<meta property="og:title" content="FIXTURE Sample Capital hires Jane Example">
<meta property="og:site_name" content="Fixture News">
<meta property="article:published_time" content="2026-12-02T09:30:00+00:00"></head>
<body><nav><p>Home | News | Contact us and other menu links here</p></nav><article>
<p>FIXTURE: Sample Capital today announced that Jane Example has joined the firm as Head of Credit Trading.</p>
<p>Jane Example previously spent eight years at Demo Bank, where she led the European credit desk team.</p>
</article></body></html>"""


def test_fetch_article_from_link():
    got = ingest.fetch_article("https://www.fixture-news.com/a/1?utm_source=x", fetcher=lambda u: ARTICLE_HTML,
                               robots=lambda u: True)
    assert got["title"] == "FIXTURE Sample Capital hires Jane Example"
    assert got["source_name"] == "Fixture News" and got["publication_date"] == "2026-12-02"
    assert got["url"] == "https://www.fixture-news.com/a/1"
    assert "Jane Example has joined" in got["text"] and "Contact us" not in got["text"]


def test_fetch_article_refuses_blocked_and_paywalled():
    blocked = ingest.fetch_article("https://example.com/a", fetcher=lambda u: ARTICLE_HTML, robots=lambda u: False)
    assert "doesn't allow automated access" in blocked["error"]

    def forbidden(u):
        raise ConnectionError("403")
    assert "login or subscription" in ingest.fetch_article("https://example.com/a", fetcher=forbidden,
                                                           robots=lambda u: True)["error"]
    teaser = "<html><body><article><p>Subscribe to read.</p></article></body></html>"
    assert "paste the text" in ingest.fetch_article("https://example.com/a", fetcher=lambda u: teaser,
                                                    robots=lambda u: True)["error"]
    assert "full link" in ingest.fetch_article("example.com/a")["error"]


# ----- first real rule-filter miss found in spot-check (Hilco, Dec 2026) -----
def test_financial_services_counts_as_a_finance_signal():
    title = "Hilco Global Expands its Retail Real Estate Leasing Advisory Practice with the Appointment of Justin Lushing as Managing Director."
    summary = "Hilco Global, a diversified financial services company delivering professional services and capital solutions"
    assert ingest.is_people_move(title, summary)
    assert not ingest.is_people_move("Demo Corp Reports Third Quarter Financial Results")   # still excluded


def test_restore_rule_filtered_article_with_ai_moves_goes_to_queue(tmp_path):
    conn = database.connect(str(tmp_path / "rf.db"))
    database.add_article(conn, "https://example.com/h", "FIXTURE", "F", None, "t")
    database.set_article_result(conn, 1, "filtered_out", json.dumps({"moves": [_move("Justin Example")]}))
    assert database.restore_article(conn, 1) == "Review Queue"
    row = database.pending_moves(conn)[0]
    assert row["needs_review"] and "rule filter skipped it" in row["review_reason"]


# ----- filter mistakes list (reviewer verdicts -> engineers) -----
def test_filter_mistakes_collects_every_restore_and_miss(tmp_path, monkeypatch):
    import exporter
    monkeypatch.setattr(ingest, "load_feeds_safe", lambda: [{"name": "PRN", "finance_only": False}])
    conn = database.connect(str(tmp_path / "fm.db"))
    # 1) rules removed an article that was a real move
    database.add_article(conn, "https://example.com/r", "Demo Advisory names Jane Example managing director",
                         "PRN", "2026-12-03", "Demo Advisory is a consulting firm.")
    database.set_article_result(conn, 1, "filtered_out", json.dumps({"moves": [_move("Jane Example")]}))
    # 2) AI said not financial services, wrongly
    database.add_article(conn, "https://example.com/n", "FIXTURE B", "PRN", None, "t")
    database.set_article_result(conn, 2, "not_finance", json.dumps({"moves": [_move("Tom Test")]}))
    # 3) AI correctly said no move -> confirmed, must NOT be listed
    database.add_article(conn, "https://example.com/c", "FIXTURE C", "PRN", None, "t")
    database.set_article_result(conn, 3, "no_moves", "{}")
    # 4) a headline the rules dropped before collection
    database.log_rejected_headline(conn, "https://example.com/h", "PRN", "Demo Co taps CRO", None,
                                   "people move, but no finance signal")

    database.restore_article(conn, 1)
    database.restore_article(conn, 2)
    database.confirm_rejection(conn, 3)
    database.audit_rejected_headline(conn, database.sample_rejected_headlines(conn, 1)[0]["id"], "missed")

    table = exporter.mistakes_table(conn)
    assert len(table) == 3
    assert set(table["stage"]) == {"Rules (after collection)", "AI: said not financial services",
                                   "Rules (headline, before collection)"}
    rule_row = table[table["stage"] == "Rules (after collection)"].iloc[0]
    assert rule_row["rule_reason"] == "people move, but no finance signal"      # tells engineers what to fix
    assert rule_row["people_found"] == "Jane Example"
    assert table["reported_at"].notna().all()


def test_mistakes_csv_from_command_line(tmp_path, monkeypatch, capsys):
    import evaluate, sys as _sys
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    conn = database.connect("data/talent.db")
    database.log_rejected_headline(conn, "https://example.com/h", "PRN", "Demo Co taps CRO", None, "x")
    database.audit_rejected_headline(conn, 1, "missed")
    monkeypatch.setattr(_sys, "argv", ["evaluate.py", "--mistakes"])
    evaluate.main()
    assert "1 filter mistake(s)" in capsys.readouterr().out
    assert (tmp_path / "data" / "filter_mistakes.csv").read_text().count("Demo Co taps CRO") == 1


def _fake_extract_with(names):
    def fake(text, hint=None):
        fake.hints.append(hint)
        return SimpleNamespace(moves=[PersonMove(full_name=n, movement_type="new_hire", evidence="t",
                                                 is_financial_services=True) for n in names],
                               model="fake", seconds=0.1, input_tokens=1, output_tokens=1)
    fake.hints = []
    return fake


def test_ai_check_sends_real_moves_to_the_queue(tmp_path):
    conn = database.connect(str(tmp_path / "ai.db"))
    database.log_rejected_headline(conn, "https://example.com/h1", "PRN", "Demo Advisory names Jane Example MD",
                                   None, "people move, but no finance signal", "a diversified financial services company")
    database.log_rejected_headline(conn, "https://example.com/h2", "PRN", "Demo Exchange volume up", None, "x")
    rows = database.get_headlines(conn, [1, 2])
    checker = lambda items: [{"is_move": True, "reason": "MD at financial firm"}, {"is_move": False, "reason": "data"}]
    fake = _fake_extract_with(["Jane Example"])
    stats = ingest.ai_check_headlines(conn, rows, checker=checker, extractor=fake,
                                      fetcher=lambda u: FIXTURE_PAGE, robots=lambda u: True)
    assert stats == {"checked": 2, "said_move": 1, "added_to_queue": 1, "moves_found": 1}
    queued = database.pending_moves(conn)
    assert queued[0]["full_name"] == "Jane Example" and queued[0]["needs_review"]
    assert "Found by AI check" in queued[0]["review_reason"]
    assert fake.hints == [ingest.AI_CHECK_HINT]
    # the AI's verdicts don't count as human verdicts
    assert database.rule_filter_stats(conn)["checked"] == 0
    assert database.ai_check_stats(conn)["ai_said_move"] == 1


def test_agreement_between_ai_and_people(tmp_path):
    conn = database.connect(str(tmp_path / "ag.db"))
    for i in range(1, 5):
        database.log_rejected_headline(conn, f"https://example.com/{i}", "F", f"h{i}", None, "x")
    for i, ai in zip(range(1, 5), [True, False, False, True]):
        database.set_ai_verdict(conn, i, ai, "r")
    database.audit_rejected_headline(conn, 1, "missed")     # agree (move)
    database.audit_rejected_headline(conn, 2, "correct")    # agree (not a move)
    database.audit_rejected_headline(conn, 3, "missed")     # disagree: AI missed it
    stats = database.ai_check_stats(conn)
    assert stats == {"ai_checked": 4, "ai_said_move": 2, "both_checked": 3, "agree": 2, "agreement_rate": 0.667}


def test_reviewer_restore_reextracts_with_hint(tmp_path):
    conn = database.connect(str(tmp_path / "rh.db"))
    database.add_article(conn, "https://example.com/x", "FIXTURE", "F", None, "text")
    database.set_article_result(conn, 1, "no_moves", json.dumps({"moves": []}))
    assert database.restore_article(conn, 1) == "Single Article Analyzer"
    fake = _fake_extract_with(["Found Person"])
    assert ingest.reanalyze_with_hint(conn, 1, ingest.REVIEWER_HINT, "Restored by reviewer", extractor=fake) == {"moves": 1}
    row = database.pending_moves(conn)[0]
    assert row["full_name"] == "Found Person" and "Restored by reviewer" in row["review_reason"]
    assert fake.hints == [ingest.REVIEWER_HINT]


def test_hinted_reextraction_failure_leaves_it_for_manual_pass(tmp_path):
    from extractor import ExtractionError
    conn = database.connect(str(tmp_path / "rf2.db"))
    database.add_article(conn, "https://example.com/y", "FIXTURE", "F", None, "text")

    def boom(text, hint=None):
        raise ExtractionError("no API key")
    assert "no API key" in ingest.reanalyze_with_hint(conn, 1, "h", "n", extractor=boom)["error"]
    assert database.list_articles(conn)[0]["status"] == "missed"


# ----- provenance: which model / instructions produced a label, and who decided -----
def test_every_decision_records_model_prompt_version_and_reviewer(tmp_path):
    conn = database.connect(str(tmp_path / "pv.db"))
    database.add_article(conn, "https://example.com/p", "FIXTURE", "F", None, "FIXTURE text")

    def fake_extract(text):
        return SimpleNamespace(moves=[PersonMove(full_name="Jane Example", movement_type="new_hire",
                                                 evidence="FIXTURE text", is_financial_services=True)],
                               model="model-x", seconds=0.1, input_tokens=1, output_tokens=1, prompt_version="abcd1234")
    ingest.run_analyze(conn, extractor=fake_extract, delay=0)
    row = database.pending_moves(conn)[0]
    database.approve_queue_rows(conn, [row], reviewer="Analyst A")
    assert conn.execute("SELECT model, prompt_version, reviewer FROM review_log").fetchone() == \
        ("model-x", "abcd1234", "Analyst A")


def test_prompt_version_changes_when_instructions_change():
    import extractor
    assert len(extractor.PROMPT_VERSION) == 8 and extractor.PROMPT_VERSION != extractor.HEADLINE_PROMPT_VERSION
    assert extractor._version("a") != extractor._version("a ")
