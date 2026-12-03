"""Automated collection: RSS feeds -> people-move filter -> article text -> SQLite inbox.
Optionally runs AI extraction on new articles so a reviewer only has to approve.

Usage:
    python ingest.py --check            # test each feed in feeds.json
    python ingest.py                    # fetch new people-move articles
    python ingest.py --analyze          # fetch, then run AI extraction on new articles
    python ingest.py --analyze-only     # only run extraction on articles already fetched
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
MOVE_PATTERN = re.compile(
    r"\b(appoint\w*|names?|named|hires?|hired|joins?|joined|promot\w*|retire\w*|"
    r"steps? down|stepping down|successor|succeed\w*|elevat\w*|welcomes?|"
    r"chief \w+ officer|managing director|head of|president|partner)\b",
    re.IGNORECASE,
)
# ...and be about financial services.
FINANCE_PATTERN = re.compile(
    r"\b(bank\w*|capital|asset management|investment\w*|investor\w*|fund\w*|financial|"
    r"securities|wealth|private equity|hedge|credit|insurance|advisors?|brokerage|"
    r"trading|markets?|lending|bancorp|holdings)\b",
    re.IGNORECASE,
)

_session = requests.Session()
_session.headers["User-Agent"] = USER_AGENT
_robots_cache: dict[str, RobotFileParser] = {}


# ---------- small, testable pieces ----------
def is_people_move(title: str, summary: str = "") -> bool:
    text = f"{title} {summary}"
    return bool(MOVE_PATTERN.search(text)) and bool(FINANCE_PATTERN.search(text))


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


def fetch(url: str) -> str:
    resp = _session.get(url, timeout=20)
    resp.raise_for_status()
    return resp.text


def load_feeds() -> list[dict]:
    return [f for f in json.loads(FEEDS_PATH.read_text(encoding="utf-8")) if f.get("enabled", True)]


# ---------- pipeline steps ----------
def check_feeds(feeds, fetcher=fetch) -> None:
    for feed in feeds:
        try:
            items = parse_feed(fetcher(feed["url"]))
            matches = sum(is_people_move(i["title"], i["summary"]) for i in items)
            print(f"OK    {feed['name']}: {len(items)} items, {matches} look like finance people moves")
        except Exception as e:  # report and keep going
            print(f"FAIL  {feed['name']}: {e}")


def run_ingest(conn, feeds, limit=20, fetcher=fetch, robots=allowed_by_robots, delay=REQUEST_DELAY) -> dict:
    stats = {"feed_items": 0, "matched": 0, "already_had": 0, "blocked_by_robots": 0, "saved": 0, "errors": 0}
    for feed in feeds:
        try:
            items = parse_feed(fetcher(feed["url"]))
        except Exception as e:
            print(f"Feed failed: {feed['name']}: {e}")
            stats["errors"] += 1
            continue
        stats["feed_items"] += len(items)

        for item in items:
            if stats["saved"] >= limit:
                return stats
            if not item["link"] or not is_people_move(item["title"], item["summary"]):
                continue
            stats["matched"] += 1
            if database.article_exists(conn, item["link"]):
                stats["already_had"] += 1
                continue
            if not robots(item["link"]):
                stats["blocked_by_robots"] += 1
                continue
            try:
                text = extract_text(fetcher(item["link"]))
                time.sleep(delay)
            except Exception as e:
                print(f"Article failed: {item['link']}: {e}")
                stats["errors"] += 1
                continue
            if len(text) < 200:  # probably paywalled or empty page
                text = f"{item['title']}\n\n{item['summary']}"
            if database.add_article(conn, item["link"], item["title"], feed["name"], item["published"], text):
                stats["saved"] += 1
                print(f"Saved: {item['title'][:90]}")
    return stats


def run_analyze(conn, limit=20, extractor=None, delay=4) -> dict:
    """Run AI extraction on new articles; results wait in the inbox for human approval."""
    if extractor is None:
        from extractor import extract_moves as extractor
    from extractor import ExtractionError

    stats = {"extracted": 0, "no_moves": 0, "errors": 0}
    for art in database.list_articles(conn, statuses=("new",))[:limit]:
        try:
            out = extractor(art["text"])
            payload = {
                "moves": [m.model_dump() for m in out.moves],
                "model": out.model,
                "seconds": out.seconds,
                "input_tokens": out.input_tokens,
                "output_tokens": out.output_tokens,
            }
            # articles with no people moves never reach the review queue
            status = "extracted" if out.moves else "no_moves"
            database.set_article_result(conn, art["id"], status, json.dumps(payload))
            stats["extracted" if out.moves else "no_moves"] += 1
            print(f"Extracted {len(out.moves)} move(s): {art['title'][:80]}")
        except ExtractionError as e:
            database.set_article_result(conn, art["id"], "error", error=str(e))
            stats["errors"] += 1
            print(f"Error: {art['title'][:80]}: {e}")
        time.sleep(delay)  # free-tier rate limits
    return stats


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
                analyzed = analyze_fn() if fetched.get("saved") else {"extracted": 0}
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
    parser.add_argument("--watch", action="store_true", help="keep running: fetch + analyze on a schedule")
    parser.add_argument("--interval", type=int, default=15, help="minutes between checks in --watch mode")
    args = parser.parse_args()

    feeds = load_feeds()
    if args.check:
        check_feeds(feeds)
        return

    Path("data").mkdir(exist_ok=True)
    conn = database.connect()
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
