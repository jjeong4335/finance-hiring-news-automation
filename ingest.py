"""Automated collection: RSS feeds -> people-move filter -> article text -> SQLite inbox.
Optionally runs AI extraction on new articles so a reviewer only has to approve.

Usage:
    python ingest.py --check            # test each feed in feeds.json
    python ingest.py                    # fetch new people-move articles
    python ingest.py --analyze          # fetch, then run AI extraction on new articles
    python ingest.py --analyze-only     # only run extraction on articles already fetched
    python ingest.py --cleanup          # mark duplicates / non-finance articles already collected
    python ingest.py --reanalyze        # re-filter + re-extract queued articles after a prompt change
    python ingest.py --since 2026-11-01 --until 2026-12-03   # past articles from a period, then extract
    python ingest.py --watch            # near-real-time: fetch + analyze every 15 minutes
    python ingest.py --watch --interval 10

Rules: public feeds only, robots.txt respected, one request every few seconds,
no paywalls or logins. Article text stays in the local database (not in git).
"""

import argparse
import json
import re
import time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests
from bs4 import BeautifulSoup

import database

FEEDS_PATH = Path("feeds.json")
USER_AGENT = "FinancialTalentIntelligence/0.1 (student research prototype)"
REQUEST_DELAY = 3  # seconds between requests to the same site
MAX_TEXT_CHARS = 6000

# A headline/summary must look like a people move...
# Verbs that announce a change of job. Checked in the HEADLINE only: job titles like "head of" or
# "partner" appear in almost every finance story, so they are not evidence of a move.
MOVE_PATTERN = re.compile(
    # "hires"/"hired" but not bare "hire"/"hiring" ("harder to hire", "hiring spree");
    # "joins"/"joined" but not "joint" ("joint venture")
    r"\b(appoint\w*|names?|named|hires|hired|joins|joined|joining|to join|promot\w*|"
    r"retires?|retired|retiring|steps? down|stepping down|successor|succeed\w*|elevat\w*|"
    r"welcomes?|adds?|added|taps|tapped|recruits?|recruited|poach\w*|lures?|snags?|"
    r"departs?|departing|departure|leaves|leaving|to leave|exits?|exiting|quits?|resigns?|resigned|"
    r"moves to|moving to)\b",
    re.IGNORECASE,
)
# ...about a financial-services firm (banking, asset/wealth management, hedge funds, PE)...
FINANCE_PATTERN = re.compile(
    r"\b(banks?|banking|bancorp|bankshares|financial services|asset management|asset managers?|investment management|"
    r"investment bank\w*|investment firm|hedge funds?|private equity|private credit|venture capital|"
    r"wealth management|wealth managers?|securities|brokerage|broker-dealer|capital markets|"
    r"fund managers?|family office|portfolio managers?|chief investment officer|alternative investments?)\b",
    re.IGNORECASE,
)
# a firm name like "Sample Capital" or "Demo Investments" (capitalized, so case-sensitive)
FIRM_NAME_PATTERN = re.compile(
    r"\b[A-Z][\w&.'-]* (Capital|Investments|Asset Management|Securities|Bank|Bancorp|Advisors|Partners)\b"
)
# ...and not an earnings release, a healthcare company, or advice content.
EXCLUDE_PATTERN = re.compile(
    r"\b(financial results|quarter(ly)? results|earnings|therapeutics|pharma\w*|biotech\w*|medical|"
    r"clinical|oncology|retirees|tips|what \w+ should|"
    # demands and opinions about someone's job are not moves
    r"calls? for|urges?|demands?|pushes for|should (step down|resign|leave))\b",
    re.IGNORECASE,
)

_session = requests.Session()
_session.headers["User-Agent"] = USER_AGENT
_robots_cache: dict[str, RobotFileParser] = {}


# ---------- small, testable pieces ----------
def filter_reason(title: str, summary: str = "", require_finance: bool = True) -> str:
    """Why an item passes or fails the cheap pre-filter (used by --check to tune recall).
    require_finance=False for finance trade press, where every story is already about the industry."""
    text = f"{title} {summary}"
    if EXCLUDE_PATTERN.search(title):
        return "excluded (earnings / healthcare / advice)"
    if not MOVE_PATTERN.search(title):
        return "no people-move word in headline"
    if require_finance and not (FINANCE_PATTERN.search(text) or FIRM_NAME_PATTERN.search(text)):
        return "people move, but no finance signal"
    return "match"


def is_people_move(title: str, summary: str = "", require_finance: bool = True) -> bool:
    return filter_reason(title, summary, require_finance) == "match"


def needs_finance_check(feed: dict) -> bool:
    return not feed.get("finance_only", False)


def canonical_url(url: str) -> str:
    """Same release, different tracking parameters -> one URL."""
    parts = urlparse(url.strip())
    return f"{parts.scheme}://{parts.netloc.lower()}{parts.path.rstrip('/')}"


title_key = database.title_key


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


def _first(fields: dict, *names):
    for name in names:
        if fields.get(name) is not None:
            return fields[name]
    return None


def parse_feed(xml_text: str) -> list[dict]:
    """Parse RSS 2.0 or Atom into [{title, link, published, summary}]."""
    root = ET.fromstring(xml_text)
    items = []
    for node in root.iter():
        if _strip_ns(node.tag) not in ("item", "entry"):
            continue
        fields = {_strip_ns(child.tag): child for child in node}
        link = fields.get("link")
        href = (link.get("href") or link.text) if link is not None else None
        # XML elements without children are "falsy", so `a or b` would skip them; check for None instead
        date_node = _first(fields, "pubDate", "published", "updated")
        summary_node = _first(fields, "description", "summary")
        items.append(
            {
                "title": (fields["title"].text or "").strip() if "title" in fields else "",
                "link": (href or "").strip(),
                "published": normalize_date(date_node.text if date_node is not None else None),
                "summary": BeautifulSoup(summary_node.text or "", "html.parser").get_text(" ", strip=True)
                if summary_node is not None
                else "",
            }
        )
    return items


def normalize_date(value):
    """'Tue, 02 Dec 2026 14:00:00 GMT' or ISO -> '2026-12-02'. Unknown -> original string."""
    if not value:
        return None
    try:
        return parsedate_to_datetime(value).date().isoformat()
    except (TypeError, ValueError):
        return value[:10]


def extract_text(html: str) -> str:
    """Keep paragraph text from the article body; drop scripts, nav, footers."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside", "form"]):
        tag.decompose()
    body = soup.find("article") or soup.find("main") or soup.body or soup
    paragraphs = [p.get_text(" ", strip=True) for p in body.find_all("p")]
    paragraphs = [p for p in paragraphs if len(p) > 40]  # skip captions, buttons, bylines
    return "\n\n".join(paragraphs)[:MAX_TEXT_CHARS]


# ---------- network ----------
def allowed_by_robots(url: str) -> bool:
    parts = urlparse(url)
    base = f"{parts.scheme}://{parts.netloc}"
    if base not in _robots_cache:
        rp = RobotFileParser()
        try:
            resp = _session.get(base + "/robots.txt", timeout=10)
            rp.parse(resp.text.splitlines() if resp.status_code == 200 else [])
        except requests.RequestException:
            rp.parse([])  # no robots.txt reachable -> default allow
        _robots_cache[base] = rp
    return _robots_cache[base].can_fetch(USER_AGENT, url)


def fetch(url: str, retries: int = 2) -> str:
    """GET with a short backoff, because the wires sometimes reset connections."""
    for attempt in range(retries + 1):
        try:
            resp = _session.get(url, timeout=20)
            resp.raise_for_status()
            return resp.text
        except (requests.ConnectionError, requests.Timeout):
            if attempt == retries:
                raise
            time.sleep(5 * (attempt + 1))


def load_feeds() -> list[dict]:
    return [f for f in json.loads(FEEDS_PATH.read_text(encoding="utf-8")) if f.get("enabled", True)]


# ---------- pipeline steps ----------
def check_feeds(feeds, fetcher=fetch, show=12) -> None:
    """Test each feed and show what the filter keeps and what it narrowly rejects,
    so a person can judge whether the filter is too strict (missed moves) or too loose."""
    for feed in feeds:
        try:
            items = parse_feed(fetcher(feed["url"]))
        except Exception as e:  # report and keep going
            print(f"FAIL  {feed['name']}: {e}\n")
            continue
        reasons = [(filter_reason(i["title"], i["summary"], needs_finance_check(feed)), i["title"]) for i in items]
        kept = [t for r, t in reasons if r == "match"]
        near = [(r, t) for r, t in reasons if r not in ("match", "no people-move word in headline")]
        print(f"OK    {feed['name']}: {len(items)} items, {len(kept)} kept, {len(near)} near misses")
        for t in kept[:show]:
            print(f"   KEEP  {t[:110]}")
        for r, t in near[:show]:
            print(f"   SKIP  [{r}] {t[:90]}")
        print()


def _new_stats() -> dict:
    return {"feed_items": 0, "matched": 0, "already_had": 0, "blocked_by_robots": 0, "saved": 0, "errors": 0}


def _process_items(conn, feed, items, stats, limit, fetcher, robots, delay) -> bool:
    """Filter, dedupe and store one feed page's items. Returns False once the limit is reached."""
    for item in items:
        if stats["saved"] >= limit:
            return False
        if not item["link"]:
            continue
        reason = filter_reason(item["title"], item["summary"], needs_finance_check(feed))
        if reason != "match":
            # remember the headline (not the article) so people can sample-check what the rules drop
            database.log_rejected_headline(conn, canonical_url(item["link"]), feed["name"],
                                           item["title"], item["published"], reason, item.get("summary"))
            continue
        stats["matched"] += 1
        item["link"] = canonical_url(item["link"])
        # the same release often appears in several feeds, sometimes under different URLs
        if database.article_exists(conn, item["link"]) or database.title_exists(conn, title_key(item["title"])):
            stats["already_had"] += 1
            continue
        if not robots(item["link"]):
            stats["blocked_by_robots"] += 1
            continue
        try:
            text = extract_text(fetcher(item["link"]))
            time.sleep(delay)
        except Exception as e:
            # e.g. 403: the site blocks article pages for bots. We don't work around it;
            # we fall back to the headline and summary the site publishes in its own feed.
            print(f"Article page unavailable ({e.__class__.__name__}); using feed summary: {item['title'][:70]}")
            text = ""
        if len(text) < 200:  # probably paywalled or empty page
            text = f"{item['title']}\n\n{item['summary']}"
        if database.add_article(conn, item["link"], item["title"], feed["name"], item["published"], text):
            stats["saved"] += 1
            print(f"Saved: {item['title'][:90]}")
    return True


def run_ingest(conn, feeds, limit=20, fetcher=fetch, robots=allowed_by_robots, delay=REQUEST_DELAY) -> dict:
    """Read the latest items of every feed."""
    stats = _new_stats()
    for feed in feeds:
        try:
            items = parse_feed(fetcher(feed["url"]))
        except Exception as e:
            print(f"Feed failed: {feed['name']}: {e}")
            stats["errors"] += 1
            continue
        stats["feed_items"] += len(items)
        if not _process_items(conn, feed, items, stats, limit, fetcher, robots, delay):
            break
    return stats


def page_url(feed_url: str, page: int) -> str:
    """WordPress-style feed pagination: /feed/?paged=2 is the second page of older posts."""
    if page == 1:
        return feed_url
    return f"{feed_url}{'&' if '?' in feed_url else '?'}paged={page}"


def run_backfill(conn, feeds, since: str, until: str, max_pages=20, limit=200,
                 fetcher=fetch, robots=allowed_by_robots, delay=REQUEST_DELAY) -> dict:
    """Collect articles published between since and until (YYYY-MM-DD, inclusive).
    Feeds marked "pageable" are read page by page, newest first, until posts are older than `since`.
    Other feeds only expose their latest items, so only those inside the period are used.
    Items without a date are skipped: we can't tell whether they're in the period."""
    stats = _new_stats() | {"pages_read": 0, "outside_period": 0, "undated": 0}
    for feed in feeds:
        pages = max_pages if feed.get("pageable") else 1
        previous_links = None
        for page in range(1, pages + 1):
            try:
                items = parse_feed(fetcher(page_url(feed["url"], page)))
            except Exception as e:
                if page == 1:
                    print(f"Feed failed: {feed['name']}: {e}")
                    stats["errors"] += 1
                break  # past the last page, or the site doesn't paginate
            links = [i["link"] for i in items]
            if not items or links == previous_links:
                break  # empty page, or the site ignored ?paged= and returned the same items
            previous_links = links
            stats["pages_read"] += 1
            stats["feed_items"] += len(items)

            in_period = []
            for item in items:
                date = item["published"]
                if not date or not re.match(r"\d{4}-\d{2}-\d{2}$", date):
                    stats["undated"] += 1
                elif since <= date <= until:
                    in_period.append(item)
                else:
                    stats["outside_period"] += 1
            if not _process_items(conn, feed, in_period, stats, limit, fetcher, robots, delay):
                return stats
            dated = [i["published"] for i in items if i["published"]]
            if dated and max(dated) < since:
                break  # the whole page is older than the period: stop going back
            time.sleep(delay)
    return stats


def run_analyze(conn, limit=20, extractor=None, delay=4) -> dict:
    """Run AI extraction on new articles and retry failed ones (up to database.MAX_ATTEMPTS).
    Results wait in the Review Queue for human approval."""
    if extractor is None:
        from extractor import extract_moves as extractor
    from extractor import ExtractionError

    stats = {"extracted": 0, "no_moves": 0, "not_finance": 0, "errors": 0}
    for art in database.articles_to_analyze(conn)[:limit]:
        try:
            out = extractor(art["text"])
            payload = {
                "moves": [m.model_dump() for m in out.moves],
                "model": out.model,
                "seconds": out.seconds,
                "input_tokens": out.input_tokens,
                "output_tokens": out.output_tokens,
                "prompt_version": getattr(out, "prompt_version", None),
            }
            # stage 2 of the filter: the LLM says whether each firm is financial services
            finance_flags = [m.is_financial_services for m in out.moves]
            if not out.moves:
                status = "no_moves"
            elif all(flag is False for flag in finance_flags):
                status = "not_finance"
            else:
                status = "extracted"
                for move in payload["moves"]:
                    if move.get("is_background"):
                        # an earlier move mentioned as context: useful for mapping, but not this
                        # article's news, so a person decides whether to keep it
                        move["needs_review"] = True
                        when = f" ({move['effective_date']})" if move.get("effective_date") else ""
                        note = f"Earlier move mentioned as context{when}"
                        move["review_reason"] = f"{move['review_reason']}; {note}" if move.get("review_reason") else note
                    if move.get("is_financial_services") is False:
                        move["needs_review"] = True
                        note = "Firm may not be financial services"
                        move["review_reason"] = f"{move['review_reason']}; {note}" if move.get("review_reason") else note
            database.set_article_result(conn, art["id"], status, json.dumps(payload))
            stats[status] += 1
            print(f"Extracted {len(out.moves)} move(s): {art['title'][:80]}")
        except ExtractionError as e:
            database.record_failure(conn, art["id"], str(e))
            stats["errors"] += 1
            print(f"Error: {art['title'][:80]}: {e}")
        time.sleep(delay)  # free-tier rate limits
    return stats


def fetch_article(url: str, fetcher=fetch, robots=None) -> dict:
    """Get one article from a link a person pasted: text, title, source and date.
    Respects robots.txt and never goes around logins or paywalls; returns an 'error' instead."""
    robots = robots or allowed_by_robots
    url = url.strip()
    if not re.match(r"https?://", url):
        return {"error": "Please paste a full link starting with http:// or https://"}
    if not robots(url):
        return {"error": "This site doesn't allow automated access. Open the article and paste its text instead."}
    try:
        html = fetcher(url)
    except Exception as e:
        return {"error": f"Couldn't open the page ({e.__class__.__name__}). It may need a login or subscription. "
                         "Open it yourself and paste the text instead."}
    soup = BeautifulSoup(html, "html.parser")

    def meta(*names):
        for name in names:
            tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
            if tag and tag.get("content"):
                return tag["content"].strip()
        return None

    title = meta("og:title", "twitter:title") or (soup.title.get_text(strip=True) if soup.title else "")
    published = meta("article:published_time", "og:published_time", "date", "pubdate", "dc.date")
    text = extract_text(html)
    if len(text) < 200:
        return {"error": "Couldn't find the article text on that page (it may be behind a login or paywall). "
                         "Open it yourself and paste the text instead.", "title": title}
    return {"url": canonical_url(url), "title": title,
            "source_name": meta("og:site_name") or urlparse(url).netloc.removeprefix("www."),
            "publication_date": (published or "")[:10], "text": text}


def annotate_mistakes(rows: list[dict], feeds=None) -> list[dict]:
    """For articles the rules removed, add which rule fired, so the fix is obvious."""
    feeds = feeds if feeds is not None else load_feeds_safe()
    for row in rows:
        if row["stage_code"] == "filtered_out" and not row["rule_reason"]:
            feed = next((f for f in feeds if f["name"] == row["source"]), {})
            row["rule_reason"] = filter_reason(row["title"] or "", row["text_start"], needs_finance_check(feed))
    return rows


REVIEWER_HINT = "A reviewer believes this article reports at least one person changing jobs at a financial-services firm."
AI_CHECK_HINT = "An automated check of the headline suggests this article reports a person changing jobs at a financial-services firm."


def reanalyze_with_hint(conn, article_id: int, hint: str, note: str, extractor=None) -> dict:
    """Run extraction on one article right away, with a note that a move is expected.
    Every result is flagged so a person confirms it. Returns {"moves": n} or {"error": "..."}."""
    if extractor is None:
        from extractor import extract_moves as extractor
    from extractor import ExtractionError
    art = conn.execute("SELECT text FROM articles WHERE id = ?", (article_id,)).fetchone()
    try:
        out = extractor(art[0], hint=hint)
    except ExtractionError as e:
        database.set_article_result(conn, article_id, "missed", error=str(e))  # leaves it for a manual pass
        return {"error": str(e)}
    moves = [m.model_dump() for m in out.moves]
    for m in moves:
        m["needs_review"] = True
        m["review_reason"] = f"{m['review_reason']}; {note}" if m.get("review_reason") else note
    payload = {"moves": moves, "model": out.model, "seconds": out.seconds,
               "input_tokens": out.input_tokens, "output_tokens": out.output_tokens,
               "prompt_version": getattr(out, "prompt_version", None), "hint": hint}
    database.set_article_result(conn, article_id, "extracted" if moves else "missed", json.dumps(payload))
    return {"moves": len(moves)}


def ai_check_headlines(conn, rows: list[dict], checker=None, extractor=None, fetcher=fetch, robots=None) -> dict:
    """Ask the AI about a sample of rule-skipped headlines. Its 'real move' verdicts are fetched and
    extracted straight into the Review Queue (flagged). People's own verdicts are kept separately."""
    if checker is None:
        from extractor import check_headlines as checker
    try:
        from extractor import HEADLINE_PROMPT_VERSION, get_model_name
        ai_model, ai_version = get_model_name(), HEADLINE_PROMPT_VERSION
    except Exception:
        ai_model, ai_version = None, None
    verdicts = checker([{"title": r["title"], "summary": r.get("summary")} for r in rows])
    stats = {"checked": len(rows), "said_move": 0, "added_to_queue": 0, "moves_found": 0}
    for row, verdict in zip(rows, verdicts):
        database.set_ai_verdict(conn, row["id"], verdict["is_move"], verdict["reason"], ai_model, ai_version)
        if verdict["is_move"]:
            stats["said_move"] += 1
            if restore_headline(conn, row, fetcher=fetcher, robots=robots):
                art_id = conn.execute("SELECT id FROM articles WHERE url = ?", (row["link"],)).fetchone()[0]
                stats["added_to_queue"] += 1
                stats["moves_found"] += reanalyze_with_hint(
                    conn, art_id, AI_CHECK_HINT, "Found by AI check of skipped headlines", extractor).get("moves", 0)
    return stats


def restore_headline(conn, row: dict, fetcher=fetch, robots=None) -> bool:
    """A person says a rejected headline was a real move: fetch it into the inbox for extraction."""
    robots = robots or allowed_by_robots
    text = ""
    if robots(row["link"]):
        try:
            text = extract_text(fetcher(row["link"]))
        except Exception:
            text = ""
    if len(text) < 200:
        text = f"{row['title']}\n\n{row.get('summary') or ''}".strip()
    return database.add_article(conn, row["link"], row["title"], row["feed"], row["published"], text)


def cleanup(conn, feeds=None) -> dict:
    """One-off tidy-up of articles collected before the stricter filter and dedupe:
    mark repeated titles as duplicates and non-finance articles as filtered out."""
    stats = {"duplicates": 0, "filtered_out": 0}
    open_statuses = ("new", "extracted", "error", "no_moves")
    seen = set()
    for art in sorted(database.list_articles(conn, statuses=open_statuses + ("reviewed",)), key=lambda a: a["id"]):
        key = title_key(art["title"])
        if key in seen and art["status"] in open_statuses:
            database.set_article_status(conn, art["id"], "duplicate")
            stats["duplicates"] += 1
            continue
        seen.add(key)
        feed = next((f for f in (feeds or []) if f["name"] == art["source_name"]), {})
        if art["status"] in open_statuses and not is_people_move(art["title"], art["text"][:600],
                                                                  needs_finance_check(feed)):
            database.set_article_status(conn, art["id"], "filtered_out")
            stats["filtered_out"] += 1
    return stats


def reanalyze(conn, limit=50, extractor=None, delay=4) -> dict:
    """Re-run extraction (e.g. after a prompt change) on articles still waiting in the queue,
    and re-apply the headline filter first so obvious non-moves don't cost an LLM call."""
    stats = {"requeued": 0, "filtered_out": 0}
    for art in database.list_articles(conn, statuses=("extracted", "not_finance", "no_moves")):
        feed = next((f for f in load_feeds_safe() if f["name"] == art["source_name"]), {})
        if not is_people_move(art["title"], art["text"][:600], needs_finance_check(feed)):
            database.set_article_status(conn, art["id"], "filtered_out")
            stats["filtered_out"] += 1
            continue
        database.set_article_result(conn, art["id"], "new")
        stats["requeued"] += 1
    stats |= run_analyze(conn, limit=limit, extractor=extractor, delay=delay)
    return stats


def load_feeds_safe() -> list[dict]:
    try:
        return json.loads(FEEDS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


MIN_INTERVAL_MINUTES = 5  # be polite to the feeds


def watch(conn, feeds, interval_minutes=15, limit=20, max_cycles=None, sleep=time.sleep,
          ingest_fn=None, analyze_fn=None) -> int:
    """Poll the feeds on a schedule: fetch new articles, extract moves, then wait.
    Runs until Ctrl+C (or max_cycles, used by tests). Returns cycles completed."""
    ingest_fn = ingest_fn or (lambda: run_ingest(conn, feeds, limit=limit))
    analyze_fn = analyze_fn or (lambda: run_analyze(conn, limit=limit))
    interval_minutes = max(interval_minutes, MIN_INTERVAL_MINUTES)
    cycles = 0
    try:
        while max_cycles is None or cycles < max_cycles:
            started = time.strftime("%Y-%m-%d %H:%M:%S")
            print(f"[{started}] checking feeds...", flush=True)
            try:
                fetched = ingest_fn()
                analyzed = analyze_fn()  # also retries earlier failures, so run it every cycle
                print(f"[{started}] new articles: {fetched.get('saved', 0)}, "
                      f"with moves: {analyzed.get('extracted', 0)}, feed errors: {fetched.get('errors', 0)}",
                      flush=True)
            except Exception as e:  # one bad cycle must not stop the watcher
                print(f"[{started}] cycle failed: {e}")
            cycles += 1
            if max_cycles is None or cycles < max_cycles:
                next_run = time.strftime("%H:%M", time.localtime(time.time() + interval_minutes * 60))
                print(f"Waiting. Next check at {next_run} (Ctrl+C to stop)", flush=True)
                sleep(interval_minutes * 60)
    except KeyboardInterrupt:
        print("Stopped.")
    return cycles


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="test each feed and exit")
    parser.add_argument("--analyze", action="store_true", help="also run AI extraction on new articles")
    parser.add_argument("--analyze-only", action="store_true", help="skip fetching; only run extraction")
    parser.add_argument("--limit", type=int, default=20, help="max new articles per run")
    parser.add_argument("--reanalyze", action="store_true",
                        help="re-run extraction on articles waiting in the queue (after a prompt change)")
    parser.add_argument("--cleanup", action="store_true",
                        help="mark duplicate and non-finance articles already collected")
    parser.add_argument("--since", help="collect past articles from this date (YYYY-MM-DD)")
    parser.add_argument("--until", help="... up to this date (YYYY-MM-DD, default today)")
    parser.add_argument("--max-pages", type=int, default=20, help="feed pages to read back in --since mode")
    parser.add_argument("--watch", action="store_true", help="keep running: fetch + analyze on a schedule")
    parser.add_argument("--interval", type=int, default=15, help="minutes between checks in --watch mode")
    args = parser.parse_args()

    feeds = load_feeds()
    if args.check:
        check_feeds(feeds)
        return

    Path("data").mkdir(exist_ok=True)
    conn = database.connect()
    if args.cleanup:
        print(cleanup(conn, feeds))
        return
    if args.reanalyze:
        print(reanalyze(conn, limit=args.limit))
        return
    if args.since:
        until = args.until or time.strftime("%Y-%m-%d")
        print(run_backfill(conn, feeds, args.since, until, max_pages=args.max_pages, limit=max(args.limit, 200)))
        print(run_analyze(conn, limit=max(args.limit, 200)))
        return
    if args.watch:
        print(f"Watching {len(feeds)} feed(s) every {max(args.interval, MIN_INTERVAL_MINUTES)} min. Ctrl+C to stop.")
        watch(conn, feeds, interval_minutes=args.interval, limit=args.limit)
        return
    if not args.analyze_only:
        print(run_ingest(conn, feeds, limit=args.limit))
    if args.analyze or args.analyze_only:
        print(run_analyze(conn, limit=args.limit))


if __name__ == "__main__":
    main()
