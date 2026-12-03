"""Streamlit UI.

Layout: a navy top bar (navigation, collection status, actions), then one of two views.
  Review    split view: the queue table on the left (click a row), the selected person on the
            right with the highlighted article quote, editable fields, Approve / Reject. Below:
            recent actions (undo), spot-checks of what was skipped, adding an article yourself.
  Results   KPI cards, net hiring by firm, desk map, AI accuracy, Excel download, engineer views.

Keyboard (Option/Alt + key, so normal typing never triggers anything):
  ⌥S save · ⌥D discard · ⌥J next · ⌥K previous · ⌥N next flagged · ⌥Z undo

Run with:  streamlit run app.py
"""

import html
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

import database
import exporter
from extractor import PROMPT_VERSION, ExtractionError, extract_moves, generate_bio, get_model_name, get_provider
from schemas import PersonMove

ARTICLES_PATH = Path("data/articles.json")
DEMO_CACHE_PATH = Path("data/demo_cache.json")
EDITOR_COLUMNS = database.MOVE_FIELDS + ["needs_review", "review_reason"]
MOVEMENT_TYPES = list(PersonMove.model_fields["movement_type"].annotation.__args__)
TYPE_LABELS = {"new_hire": "Joined a new firm", "departure": "Left", "promotion": "Promoted",
               "internal_move": "Moved internally", "retirement": "Retired", "other": "Other"}
EDITABLE_FIELDS = ["full_name", "previous_firm", "previous_title", "new_firm", "new_title",
                   "desk_or_team", "effective_date", "location"]
TABLE_COLUMNS = ["flag", "full_name", "type_label", "previous_firm", "new_firm", "new_title", "desk_or_team",
                 "effective_date", "location", "publication_date", "article_title", "source_url"]

st.set_page_config(page_title="Financial Talent Intelligence", layout="wide", initial_sidebar_state="collapsed")
NAVY, NAVY_DARK, AMBER, ORANGE, MUTED = "#1F3A5F", "#0F2440", "#F5B544", "#E8833A", "#6B7280"
st.markdown(
    """
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
    <style>
    .stApp, .stApp p, .stApp li, .stApp input, .stApp textarea, .stApp label, .stApp h1, .stApp h2, .stApp h3, .stApp h4 { font-family: Inter, system-ui, sans-serif; }
    .stApp { background: #F6F7F9; }
    header[data-testid="stHeader"], div[data-testid="stToolbar"], div[data-testid="stDecoration"],
    div[data-testid="stSidebarCollapsedControl"] { display: none; }
    .block-container { padding-top: 0 !important; max-width: 1440px; }
    h1, h2, h3 { color: #111827; letter-spacing: -0.01em; }
    /* navy top bar (full width) */
    .st-key-topbar { background: #0F2440; box-shadow: 0 0 0 100vmax #0F2440; clip-path: inset(0 -100vmax); padding: 10px 0; margin-bottom: 22px; }
    .st-key-topbar p, .st-key-topbar span, .st-key-topbar label { color: #C7D2E0; }
    .st-key-topbar .brand { color: #FFFFFF; font-weight: 600; font-size: 15px; display: flex; align-items: center; gap: 10px; }
    .st-key-topbar .brand i { width: 28px; height: 28px; border-radius: 7px; background: #FFFFFF; display: inline-flex;
                              align-items: center; justify-content: center; }
    .st-key-topbar .status { font-size: 13px; display: flex; align-items: center; gap: 8px; }
    .st-key-topbar .status b { width: 8px; height: 8px; border-radius: 50%; background: #4ADE80; display: inline-block; }
    .st-key-topbar button { border-radius: 8px !important; }
    .st-key-topbar [data-testid="stBaseButton-secondary"], .st-key-topbar [data-testid="stPopoverButton"] {
        background: transparent; color: #FFFFFF; border: 1px solid rgba(255,255,255,0.25); }
    .st-key-topbar [data-testid="stBaseButton-primary"] { background: #FFFFFF; color: #0F2440; border: 0; font-weight: 600; }
    .st-key-topbar .st-key-view [role="radiogroup"] { gap: 4px; }
    .st-key-topbar .st-key-view button { background: transparent; border: 0; border-radius: 8px !important; }
    .st-key-topbar .st-key-view button p { color: #C7D2E0; font-weight: 500; }
    .st-key-topbar .st-key-view button[aria-checked="true"] { background: rgba(255,255,255,0.14); }
    .st-key-topbar .st-key-view button[aria-checked="true"] p { color: #FFFFFF; }
    .st-key-topbar [data-testid="stBaseButton-primary"] p { color: #0F2440; font-weight: 600; }
    .st-key-topbar [data-testid="stPopoverButton"] p, .st-key-topbar [data-testid="stPopoverButton"] span { color: #FFFFFF; }
    .st-key-topbar .status { color: #C7D2E0; }
    [class*="st-key-card"] h4 { font-size: 17px; margin-bottom: 0; }
    [class*="st-key-card"] .sub { font-size: 13px; margin: 2px 0 14px; }
    /* cards */
    .st-key-detail, .st-key-tablecard, [class*="st-key-card"] { background: #FFFFFF; border: 1px solid #E3E7EC;
        border-radius: 12px; padding: 20px 22px; }
    .kpi { background: #FFFFFF; border: 1px solid #E3E7EC; border-radius: 12px; padding: 16px 20px; }
    .kpi .l { font-size: 13px; color: #6B7280; font-weight: 500; }
    .kpi .v { font-size: 30px; font-weight: 700; letter-spacing: -0.02em; margin-top: 4px; color: #111827; }
    .kpi .n { font-size: 12px; color: #4B5563; margin-top: 2px; }
    .sub { font-size: 14px; color: #4B5563; margin: -6px 0 14px; }
    .eyebrow { font-size: 12px; font-weight: 600; color: #6B7280; text-transform: uppercase; letter-spacing: .04em; margin: 4px 0 6px; }
    .quote { background: #F6F7F9; border-radius: 8px; padding: 12px 14px; font-size: 14px; line-height: 1.6; color: #1F2937; }
    .quote mark { background: #DCE7F5; color: inherit; padding: 0 2px; border-radius: 3px; }
    .flagbox { background: #FFF7E6; border: 1px solid #F5D28A; border-radius: 8px; padding: 10px 14px;
               font-size: 13px; color: #7A4B00; line-height: 1.5; margin-bottom: 10px; }
    .keys { font-size: 12px; color: #6B7280; display: flex; gap: 16px; flex-wrap: wrap; margin-top: 6px; }
    .keys b { color: #374151; font-family: ui-monospace, monospace; }
    .bars { display: flex; flex-direction: column; gap: 11px; }
    .bar { display: grid; grid-template-columns: 140px minmax(0,1fr) 40px; gap: 12px; align-items: center; font-size: 13px; }
    .bar .t { height: 10px; background: #EEF0F3; border-radius: 5px; overflow: hidden; }
    .bar .t i { display: block; height: 100%; border-radius: 5px; }
    .bar .nm { font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .bar .num { text-align: right; font-weight: 600; font-variant-numeric: tabular-nums; }
    .desks { display: grid; grid-template-columns: repeat(auto-fill, minmax(220px, 1fr)); gap: 12px; }
    .desk { border: 1px solid #EEF0F3; border-radius: 10px; padding: 14px; }
    .desk .h { display: flex; justify-content: space-between; align-items: baseline; font-size: 14px; font-weight: 600; }
    .desk .h span { font-size: 12px; color: #4B5563; font-weight: 400; }
    .desk .p { display: flex; align-items: center; gap: 8px; font-size: 13px; margin-top: 9px; }
    .desk .p i { width: 8px; height: 8px; border-radius: 50%; flex-shrink: 0; }
    .desk .p em { color: #6B7280; margin-left: auto; font-style: normal; white-space: nowrap; }
    .legend { display: flex; gap: 16px; font-size: 12px; color: #4B5563; margin-top: 12px; }
    .legend i { display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 6px; }
    .meter .row { display: flex; justify-content: space-between; font-size: 13px; color: #4B5563; }
    .meter .row b { color: #111827; }
    .meter .t { height: 6px; background: #EEF0F3; border-radius: 3px; margin-top: 8px; overflow: hidden; }
    .meter .t i { display: block; height: 100%; border-radius: 3px; }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------- helpers ----------
# One connection per script run. Sharing a single connection across runs breaks when a
# button is clicked again before the previous run finishes (two runs use it at once).
Path("data").mkdir(exist_ok=True)
conn = database.connect()


def load_articles() -> list[dict]:
    if not ARTICLES_PATH.exists():
        return []
    # skip placeholders whose text hasn't been pasted in yet
    return [a for a in json.loads(ARTICLES_PATH.read_text(encoding="utf-8")) if a.get("text", "").strip()]


def load_demo_cache():
    if not DEMO_CACHE_PATH.exists():
        return None
    return json.loads(DEMO_CACHE_PATH.read_text(encoding="utf-8"))


def set_result(moves: list[dict], meta: dict):
    st.session_state["moves"] = moves
    st.session_state["meta"] = meta


def flash(message: str):
    """Show a short confirmation after the next rerun."""
    st.session_state["flash"] = message


def pct(value) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def blank(value) -> str:
    return "" if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)


def article_choices() -> list[dict]:
    """Automatically collected inbox articles first, then hand-added samples."""
    choices = []
    for a in database.list_articles(conn):
        tag = {"extracted": "AI done", "missed": "restored · add moves by hand"}.get(a["status"], a["status"])
        choices.append({"label": f"[Inbox · {tag}] {a['title'] or a['url']}"[:120], "inbox_id": a["id"],
                        "text": a["text"], "source_name": a["source_name"], "source_url": a["url"],
                        "publication_date": a["publication_date"] or "", "extraction_json": a["extraction_json"],
                        "error": a["error"]})
    for a in load_articles():
        choices.append({"label": f"[Sample] {a['id']}: {a.get('source_name', '')}", "inbox_id": None,
                        "text": a["text"], "source_name": a.get("source_name", ""),
                        "source_url": a.get("source_url", ""), "publication_date": a.get("publication_date", ""),
                        "extraction_json": None, "error": None})
    return choices


# ---------- toolbar ----------
if st.session_state.get("flash"):
    st.toast(st.session_state.pop("flash"))
st.session_state.setdefault("reviewer_name", database.DEFAULT_REVIEWER)


def reviewer() -> str:
    return (st.session_state.get("reviewer_name") or "").strip() or database.DEFAULT_REVIEWER

queue = database.pending_moves(conn)
flagged_total = sum(1 for r in queue if r["needs_review"])
last_fetch = conn.execute("SELECT MAX(fetched_at) FROM articles").fetchone()[0]
active_sources = sum(1 for f in json.loads(Path("feeds.json").read_text()) if f.get("enabled", True)) \
    if Path("feeds.json").exists() else 0


def ago(iso: str | None) -> str:
    if not iso:
        return "never"
    minutes = int((datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() // 60)
    return "just now" if minutes < 1 else f"{minutes} min ago" if minutes < 60 else \
        f"{minutes // 60} h ago" if minutes < 1440 else f"{minutes // 1440} d ago"


with st.container(key="topbar"):
    t_brand, t_nav, t_status, t_older, t_check, t_set = st.columns([2.1, 2.2, 2.6, 1.5, 1.2, 0.5],
                                                                   vertical_alignment="center")
    t_brand.markdown('<div class="brand"><i><svg width="16" height="16" viewBox="0 0 24 24" fill="none" '
                     'stroke="#0F2440" stroke-width="2.4"><path d="M4 17l5-5 4 4 7-8"/></svg></i>'
                     'Talent Intelligence</div>', unsafe_allow_html=True)
    view = t_nav.segmented_control("View", ["Review", "Results"], default="Review", required=True, key="view",
                                   label_visibility="collapsed",
                                   format_func=lambda v: f"Review · {len(queue)}" if v == "Review" and queue else v)
    t_status.markdown(f'<div class="status"><b></b>{active_sources} sources · checked {ago(last_fetch)}</div>',
                      unsafe_allow_html=True)
    with t_set.popover("", icon=":material/settings:", help="Settings"):
        mode = st.radio("Mode", ["Live", "Demo (replay a saved example, no internet needed)"], key="mode")
        st.text_input("Your name", key="reviewer_name",
                      help="Saved with each approve / reject / restore, so decisions by different people can be compared")
        st.caption(f"AI: {get_provider()} · {get_model_name()} · instructions v{PROMPT_VERSION}")
    live = mode == "Live"

    if live and t_check.button("Check now", type="primary", width="stretch",
                               help="Look at the news sources now, keep people-move articles, and have the AI read them"):
        import ingest
        with st.spinner("Checking the news sources..."):
            fetched = ingest.run_ingest(conn, ingest.load_feeds(), limit=20)
        with st.spinner("Reading the articles..."):
            analyzed = ingest.run_analyze(conn, limit=20)
        flash(f"{fetched['saved']} new article(s), {analyzed['extracted']} with people moves"
              + (f", {analyzed['errors']} could not be read (will retry)" if analyzed["errors"] else ""))
        st.rerun()

    if live:
        with t_older.popover("Older articles", width="stretch"):
            today = date.today()
            period = st.date_input("Published between", value=(today - timedelta(days=14), today),
                                   max_value=today, format="YYYY-MM-DD")
            pages = st.number_input("How far back to look (pages per source)", min_value=1, max_value=50, value=10)
            st.caption("Takes a few seconds per article. Results appear in the review list.")
            if st.button("Get articles", type="primary", width="stretch",
                         disabled=not (isinstance(period, tuple) and len(period) == 2)):
                import ingest
                since, until = (d.isoformat() for d in period)
                with st.spinner(f"Collecting articles from {since} to {until}..."):
                    got = ingest.run_backfill(conn, ingest.load_feeds(), since, until, max_pages=int(pages))
                with st.spinner("Reading the articles..."):
                    done = ingest.run_analyze(conn, limit=200)
                flash(f"{since} to {until}: {got['saved']} new article(s) from {got['pages_read']} feed page(s), "
                      f"{done['extracted']} with people moves")
                st.rerun()


def highlight(quote: str, terms: list) -> str:
    """Escape the quote, then mark the firm names and titles that were extracted from it."""
    out = html.escape(quote or "")
    for term in sorted({t for t in terms if isinstance(t, str) and len(t) > 2}, key=len, reverse=True):
        out = re.sub(re.escape(html.escape(term)), lambda m: f"<mark>{m.group(0)}</mark>", out, flags=re.IGNORECASE)
    return out


# =====================================================================
# Review view
# =====================================================================
if view == "Review":
    head_l, head_r = st.columns([3, 2], vertical_alignment="bottom")
    head_l.markdown("## Review new moves")
    head_l.markdown(f'<p class="sub">{"The AI found " + str(len(queue)) + " people who changed jobs. " if queue else ""}'
                    "Check each against the article, then approve or reject.</p>", unsafe_allow_html=True)

    if not queue:
        with head_r:
            if st.button("Undo", icon=":material/undo:", shortcut="Alt+Z", help="Undo your last approve or reject"):
                flash(database.undo_last(conn))
                st.rerun()
        st.info("You're all caught up. Click **Check now** at the top to look for more.")
    else:
        qdf = pd.DataFrame(queue)
        qdf = qdf.sort_values("needs_review", ascending=False, kind="stable").reset_index(drop=True)
        unflagged = qdf[~qdf["needs_review"]]

        with head_r:
            r1, r2 = st.columns([1, 1.6])
            if r1.button("Undo", icon=":material/undo:", shortcut="Alt+Z", width="stretch",
                         help="Undo your last approve or reject"):
                flash(database.undo_last(conn))
                st.rerun()
            if r2.button(f"Approve {len(unflagged)} without flags", type="primary", width="stretch",
                         disabled=unflagged.empty,
                         help="Approves every row the checks found nothing wrong with. You can undo any of them."):
                ins, skp = database.approve_queue_rows(conn, unflagged.to_dict("records"), reviewer())
                flash(f"Approved {ins}" + (f" ({skp} were already saved)" if skp else "")
                      + ". Undo any of them under Recently approved / rejected.")
                st.rerun()

        # -- filter chips --
        n_flag = int(qdf["needs_review"].sum())
        chips = {f"All {len(qdf)}": None, f"Needs a look {n_flag}": True, f"No flags {len(qdf) - n_flag}": False}
        pick = st.pills("Filter", list(chips), default=list(chips)[0], key="chip", label_visibility="collapsed")
        want = chips.get(pick)
        shown = qdf if want is None else qdf[qdf["needs_review"] == want].reset_index(drop=True)
        if shown.empty:
            shown = qdf
        ids = shown["move_id"].tolist()
        if st.session_state.get("cur_move") not in ids:
            st.session_state["cur_move"] = ids[0]
        pos = ids.index(st.session_state["cur_move"])

        def go_to(index: int):
            st.session_state["cur_move"] = ids[max(0, min(index, len(ids) - 1))]

        def next_after_action():
            if pos + 1 < len(ids):
                return ids[pos + 1]
            return ids[pos - 1] if pos > 0 else None

        left, right = st.columns([1.55, 1], gap="medium")

        # -- left: the table --
        with left:
            with st.container(key="tablecard"):
                table = pd.DataFrame({
                    "flag": shown["needs_review"].map({True: "⚠", False: ""}),
                    "person": shown["full_name"],
                    "what": shown["movement_type"].map(TYPE_LABELS).fillna(shown["movement_type"]),
                    "move": [f"{blank(f) or '—'}  →  {blank(t) or '—'}" for f, t in zip(shown["previous_firm"], shown["new_firm"])],
                    "role": shown["new_title"].map(blank),
                    "published": shown["publication_date"].map(blank),
                })

                def row_colors(r):
                    if r.name == pos:
                        return ["background-color: #EEF3FA; font-weight: 600"] * len(r)
                    if shown.at[r.name, "needs_review"]:
                        return ["background-color: #FFF8EA"] * len(r)
                    return [""] * len(r)

                event = st.dataframe(
                    table.style.apply(row_colors, axis=1),
                    key=f"queue_table_{st.session_state['cur_move']}_{pick}",
                    on_select="rerun", selection_mode="single-row",
                    selection_default={"selection": {"rows": [pos]}},
                    hide_index=True, width="stretch", placeholder="",
                    height=min(35 * (len(table) + 1) + 3, 640),
                    column_config={
                        "flag": st.column_config.TextColumn("", width=36),
                        "person": "Person", "what": "What happened", "move": "Moved from → to",
                        "role": "New role", "published": "Published"},
                )
                st.markdown('<div class="keys"><span><b>⌥J / ⌥K</b> next / previous</span><span><b>⌥N</b> next flagged'
                            '</span><span><b>⌥S</b> approve</span><span><b>⌥D</b> reject</span><span><b>⌥Z</b> undo</span></div>',
                            unsafe_allow_html=True)
            clicked = event.selection.rows
            if clicked and clicked[0] != pos:
                go_to(clicked[0])
                st.rerun()

        # -- right: the selected person --
        row = shown.iloc[pos].to_dict()
        cur = row["move_id"]
        with right:
            with st.container(key="detail"):
                st.markdown(f'<div style="font-size:12px;color:#6B7280">{pos + 1} of {len(ids)} · '
                            f'{html.escape(blank(row["source_name"]))}</div>', unsafe_allow_html=True)
                d1, d2 = st.columns([3, 1.3], vertical_alignment="center")
                d1.markdown(f"### {html.escape(blank(row['full_name']))}")
                d2.link_button("Article", row["source_url"], icon=":material/open_in_new:", width="stretch")
                if row["needs_review"]:
                    st.markdown(f'<div class="flagbox"><b>Needs a look.</b> '
                                f'{html.escape(row["review_reason"] or "The AI was unsure about this one.")}</div>',
                                unsafe_allow_html=True)
                st.markdown('<div class="eyebrow">From the article</div>', unsafe_allow_html=True)
                terms = [row.get(k) for k in ("previous_firm", "new_firm", "previous_title", "new_title", "full_name")]
                st.markdown(f'<div class="quote">“{highlight(row["evidence"], terms)}”</div>', unsafe_allow_html=True)

                with st.form(key=f"edit_{cur}", border=False):
                    g1, g2 = st.columns(2)
                    values = {
                        "full_name": g1.text_input("Name", blank(row["full_name"])),
                        "movement_type": g2.selectbox(
                            "What happened", MOVEMENT_TYPES, format_func=lambda t: TYPE_LABELS.get(t, t),
                            index=MOVEMENT_TYPES.index(row["movement_type"]) if row["movement_type"] in MOVEMENT_TYPES else 0),
                        "previous_firm": g1.text_input("Moved from", blank(row["previous_firm"])),
                        "new_firm": g2.text_input("Moved to", blank(row["new_firm"])),
                        "previous_title": g1.text_input("Previous title", blank(row["previous_title"])),
                        "new_title": g2.text_input("New title", blank(row["new_title"])),
                        "desk_or_team": g1.text_input("Desk / team", blank(row["desk_or_team"])),
                        "location": g2.text_input("Location", blank(row["location"])),
                        "effective_date": g1.text_input("When (if the article says)", blank(row["effective_date"])),
                    }
                    b1, b2 = st.columns(2)
                    save = b1.form_submit_button("Approve", type="primary", shortcut="Alt+S", width="stretch")
                    discard = b2.form_submit_button("Reject", shortcut="Alt+D", width="stretch")
                n1, n2, n3 = st.columns(3)
                if n1.button("Prev", shortcut="Alt+K", width="stretch", disabled=pos == 0):
                    go_to(pos - 1)
                    st.rerun()
                if n2.button("Next", shortcut="Alt+J", width="stretch", disabled=pos == len(ids) - 1):
                    go_to(pos + 1)
                    st.rerun()
                flagged_after = [i for i in list(range(pos + 1, len(ids))) + list(range(0, pos))
                                 if shown.at[i, "needs_review"]]
                if n3.button("Next ⚠", shortcut="Alt+N", width="stretch", disabled=not flagged_after):
                    go_to(flagged_after[0])
                    st.rerun()
            if save or discard:
                target = next_after_action()
                if save:
                    database.approve_queue_rows(conn, [row | values], reviewer())
                    flash(f"Approved {values['full_name']} · ⌥Z to undo")
                else:
                    database.discard_queue_rows(conn, [row], reviewer())
                    flash(f"Rejected {row['full_name']} · ⌥Z to undo")
                st.session_state["cur_move"] = target
                st.rerun()

    st.write("")
    # -- recent actions: undo anything, not only the last one --
    recent = database.recent_actions(conn, limit=20)
    with st.expander(f"Recently approved / rejected ({len(recent)})"):
        if not recent:
            st.caption("Your approvals and rejections will appear here, each with an Undo button.")
        for act in recent:
            r1, r2 = st.columns([8, 1], vertical_alignment="center")
            icon = "✅ Approved" if act["action"] == "saved" else "🗑 Rejected"
            r1.markdown(f"{icon} **{act['full_name']}** :gray[· {act['reviewed_at'].replace('T', ' ')[:16]} UTC]")
            if r2.button("Undo", key=f"undo_{act['log_id']}", width="stretch"):
                flash(database.undo_action(conn, act["log_id"]))
                st.rerun()

    # -- spot-check what the filters removed --
    rejected = database.list_rejections(conn)
    with st.expander(f"Double-check what was skipped ({len(rejected)} not checked yet)"):
        st.caption("Articles the system decided were not about people moves at financial firms. "
                   "Glance at a few: **Correct** if skipping was right, **Restore** if it was a real move. "
                   "This tells us how much the system misses.")
        stats = database.audit_stats(conn)
        cols = st.columns(len(stats))
        for col, (stage, counts) in zip(cols, stats.items()):
            miss = f"{counts['restored']}/{counts['checked']} wrong" if counts["checked"] else "not checked yet"
            col.metric(database.REJECTION_LABELS[stage].split(" (")[0], miss)
        for art in rejected[:30]:
            c1, c2, c3 = st.columns([7, 1, 1])
            names = ", ".join(m.get("full_name", "?") for m in json.loads(art["extraction_json"] or "{}").get("moves", []))
            c1.markdown(f"[{art['title'] or art['url']}]({art['url']})  \n"
                        f":gray[{database.REJECTION_LABELS[art['status']]}"
                        f"{' · AI found: ' + names if names else ''}]")
            if c2.button("Correct", key=f"ok_{art['id']}"):
                database.confirm_rejection(conn, art["id"], reviewer())
                st.rerun()
            if c3.button("Restore", key=f"rs_{art['id']}"):
                place = database.restore_article(conn, art["id"], reviewer())
                if place == "Review Queue":
                    flash("Restored: back in the review list, marked ⚠️.")
                elif live:
                    import ingest
                    with st.spinner("Reading the article again..."):
                        res = ingest.reanalyze_with_hint(conn, art["id"], ingest.REVIEWER_HINT, "Restored by reviewer")
                    flash(f"Restored: the AI found {res['moves']} move(s), now in the review list."
                          if res.get("moves") else
                          "Restored, but the AI still found no move. It's under 'Add an article yourself' "
                          "so you can enter it by hand.")
                else:
                    flash("Restored. It's under 'Add an article yourself' so you can enter it by hand.")
                st.rerun()
        if len(rejected) > 30:
            st.caption(f"Showing 30 of {len(rejected)}. Checking a sample is enough to estimate the miss rate.")

        st.markdown("**Headlines skipped before the AI read them** (a random sample)")
        st.caption("Check them yourself with **Correct** / **Missed**, or let the AI check the whole sample. "
                   "Anything judged a real move is fetched and read right away, then shown in the review list "
                   "marked ⚠️ for you to approve.")
        rf = database.rule_filter_stats(conn)
        ai = database.ai_check_stats(conn)
        m1, m2, m3 = st.columns(3)
        m1.metric("Missed by the rules (your checks)",
                  f"{rf['missed']}/{rf['checked']}" if rf["checked"] else "not checked yet",
                  help=f"Estimated misses in all {rf['rejected_total']} skipped headlines: "
                       f"{rf['estimated_missed'] if rf['estimated_missed'] is not None else 'n/a'}")
        m2.metric("Real moves found by the AI check",
                  f"{ai['ai_said_move']}/{ai['ai_checked']}" if ai["ai_checked"] else "not run yet")
        m3.metric("AI agrees with you", pct(ai["agreement_rate"]),
                  help=f"On {ai['both_checked']} headlines both you and the AI checked. "
                       "High agreement means this check can be left to the AI.")

        if "headline_sample" not in st.session_state:
            st.session_state["headline_sample"] = [h["id"] for h in database.sample_rejected_headlines(conn, 10)]
        sample = database.get_headlines(conn, st.session_state["headline_sample"])
        sample = [h for h in sample if not h["audit"]]          # hide the ones you already judged
        for hl in sample:
            h1, h2, h3 = st.columns([7, 1, 1])
            verdict = {"move": ":green[AI: real move]", "not_move": ":gray[AI: not a move]"}.get(hl["ai_verdict"], "")
            h1.markdown(f"[{hl['title']}]({hl['link']})  \n:gray[{hl['feed']} · {hl['reason']}]"
                        + (f"  \n{verdict} :gray[· {hl['ai_reason']}]" if verdict else ""))
            if h2.button("Correct", key=f"hok_{hl['id']}"):
                database.audit_rejected_headline(conn, hl["id"], "correct", reviewer())
                st.rerun()
            if h3.button("Missed", key=f"hmiss_{hl['id']}", help="A real finance people move: fetch and read it"):
                import ingest
                database.audit_rejected_headline(conn, hl["id"], "missed", reviewer())
                already = database.article_exists(conn, hl["link"])  # the AI check may have fetched it already
                if not already and ingest.restore_headline(conn, hl) and live:
                    art_id = conn.execute("SELECT id FROM articles WHERE url = ?", (hl["link"],)).fetchone()[0]
                    with st.spinner("Reading the article..."):
                        res = ingest.reanalyze_with_hint(conn, art_id, ingest.REVIEWER_HINT, "Restored by reviewer")
                    flash(f"The AI found {res['moves']} move(s); they're in the review list."
                          if res.get("moves") else "Saved. The AI found no move; add it by hand under "
                                                   "'Add an article yourself'.")
                else:
                    flash("Marked as missed. It's already in the review list." if already else "Marked as missed.")
                st.rerun()
        b1, b2, _ = st.columns([1.3, 1.6, 4])
        if b1.button("New sample"):
            st.session_state["headline_sample"] = [h["id"] for h in database.sample_rejected_headlines(conn, 10)]
            st.rerun()
        unchecked_by_ai = [h for h in sample if not h["ai_verdict"]]
        if live and b2.button(f"Ask AI to check these ({len(unchecked_by_ai)})", type="primary",
                              disabled=not unchecked_by_ai):
            import ingest
            from extractor import ExtractionError
            try:
                with st.spinner("The AI is checking the headlines..."):
                    res = ingest.ai_check_headlines(conn, unchecked_by_ai)
                flash(f"AI checked {res['checked']}: {res['said_move']} look like real moves"
                      + (f", {res['moves_found']} person(s) added to the review list" if res["said_move"] else "."))
            except ExtractionError as e:
                flash(f"The AI check didn't run: {e}")
            st.rerun()

    # -- one article at a time: paste, demo, or a restored article --
    with st.expander("Add an article yourself (paste a link or the text)"):
        if live:
            choices = article_choices()
            labels = ["Paste my own text"] + [c["label"] for c in choices]
            choice = st.selectbox("Article", labels)
            selected = None if choice == labels[0] else choices[labels.index(choice) - 1]

            if selected is None:
                u1, u2 = st.columns([5, 1], vertical_alignment="bottom")
                link = u1.text_input("Article link", placeholder="https://...",
                                     help="Paste a link and click Get text. Sites that need a login or "
                                          "subscription can't be read automatically; paste the text instead.")
                if u2.button("Get text", width="stretch", disabled=not link):
                    import ingest
                    with st.spinner("Opening the article..."):
                        got = ingest.fetch_article(link)
                    if got.get("error"):
                        st.session_state["fetch_error"] = got["error"]
                    else:
                        # fill the fields below (set before they are drawn on the next run)
                        st.session_state[f"text_{choice}"] = got["text"]
                        st.session_state["src_name"] = got["source_name"]
                        st.session_state["src_url"] = got["url"]
                        st.session_state["src_date"] = got["publication_date"]
                        st.session_state.pop("fetch_error", None)
                        flash(f"Got the text of: {got['title'][:80]}")
                    st.rerun()
                if st.session_state.get("fetch_error"):
                    st.warning(st.session_state["fetch_error"])

            text = st.text_area("Article text", value=selected["text"] if selected else "", height=180,
                                key=f"text_{choice}")
            c1, c2, c3 = st.columns(3)
            if selected is None:
                source_name = c1.text_input("Source name", key="src_name")
                source_url = c2.text_input("Source URL", key="src_url")
                pub_date = c3.text_input("Publication date", key="src_date")
            else:
                source_name = c1.text_input("Source name", value=selected["source_name"] or "")
                source_url = c2.text_input("Source URL", value=selected["source_url"] or "")
                pub_date = c3.text_input("Publication date", value=selected["publication_date"] or "")
            base_meta = {"article_text": text, "source_name": source_name, "source_url": source_url,
                         "publication_date": pub_date, "inbox_id": selected["inbox_id"] if selected else None}
            if selected and selected["error"]:
                st.warning(f"Last automatic extraction failed: {selected['error']}")

            b1, b2, b3 = st.columns(3)
            if b1.button("Find people moves", type="primary"):
                with st.spinner("Extracting people moves..."):
                    try:
                        out = extract_moves(text)
                        set_result([m.model_dump() for m in out.moves],
                                   base_meta | {"mode": "live", "model": out.model, "seconds": out.seconds,
                                                "input_tokens": out.input_tokens, "output_tokens": out.output_tokens})
                    except ExtractionError as e:
                        st.error(str(e))
            if selected and selected["extraction_json"] and b2.button("Load automatic AI result"):
                saved = json.loads(selected["extraction_json"])
                set_result(saved["moves"], base_meta | {k: saved.get(k) for k in
                           ("model", "seconds", "input_tokens", "output_tokens")} | {"mode": "batch"})
            if selected and selected["inbox_id"] and b3.button("Skip (not relevant)"):
                database.set_article_status(conn, selected["inbox_id"], "skipped")
                st.session_state.pop("moves", None)
                st.rerun()
        else:
            cache = load_demo_cache()
            if cache is None:
                st.warning("No saved example yet. In Live mode, analyze an article, then click 'Save as demo example'.")
            else:
                st.info(f"Demo: replays a real result saved on {cache['meta'].get('saved_at', 'unknown date')[:10]}. "
                        "Nothing is sent to the AI.")
                st.text_area("Article text", value=cache["meta"]["article_text"], height=180, disabled=True)
                if st.button("Show the saved example", type="primary"):
                    set_result(cache["moves"], cache["meta"] | {"mode": "cached"})

        meta = st.session_state.get("meta")
        moves = st.session_state.get("moves")
        if meta:
            m1, m2, m3 = st.columns(3)
            m1.metric("Processing time (s)", meta.get("seconds"))
            m2.metric("Input tokens", meta.get("input_tokens") if meta.get("input_tokens") is not None else "n/a")
            m3.metric("Output tokens", meta.get("output_tokens") if meta.get("output_tokens") is not None else "n/a")
            if meta.get("mode") == "cached":
                st.caption("These numbers were recorded during the original live run.")
            if meta.get("mode") == "batch":
                st.caption("Extracted automatically by the ingestion pipeline. Numbers are from that run.")

        if moves is not None and len(moves) == 0:
            st.success("No personnel moves found in this article.")
        elif moves:
            flagged = sum(1 for m in moves if m.get("needs_review"))
            if flagged:
                st.warning(f"{flagged} record(s) flagged for human review. Check the evidence before approving.")
            edited = st.data_editor(
                pd.DataFrame(moves).reindex(columns=EDITOR_COLUMNS),
                num_rows="dynamic",
                width="stretch",
                column_config={
                    "movement_type": st.column_config.SelectboxColumn(options=MOVEMENT_TYPES),
                    "needs_review": st.column_config.CheckboxColumn("needs review"),
                    "evidence": st.column_config.TextColumn(width="large"),
                },
                key="editor",
            )
            e1, e2 = st.columns(2)
            if e1.button("Approve & Save", type="primary"):
                inserted, skipped = database.save_moves(conn, edited.to_dict("records"),
                                                        source_name=meta.get("source_name"),
                                                        source_url=meta.get("source_url"),
                                                        publication_date=meta.get("publication_date"))
                if meta.get("inbox_id"):
                    database.set_article_status(conn, meta["inbox_id"], "reviewed")
                st.success(f"Saved {inserted} record(s). Skipped {skipped} duplicate or incomplete record(s).")
            if meta.get("mode") in ("live", "batch") and e2.button("Save as demo example"):
                payload = {"meta": meta | {"saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                           "moves": moves}
                DEMO_CACHE_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
                st.success("Saved this real run as the cached demo.")

# =====================================================================
# Results view
# =====================================================================
else:
    all_data = database.load_moves(conn)
    h_l, h_m, h_r = st.columns([3, 1.4, 1.2], vertical_alignment="bottom")
    h_l.markdown("## Results")
    h_l.markdown('<p class="sub">Approved moves only. Reflects the news collected here, not the whole market.</p>',
                 unsafe_allow_html=True)
    period = h_m.segmented_control("Period", ["30 days", "90 days", "All"], default="All", required=True,
                                   key="period", label_visibility="collapsed")
    h_r.download_button("Download Excel", data=exporter.build_workbook(conn), file_name="people_moves.xlsx",
                        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        type="primary", icon=":material/download:", width="stretch")

    data = all_data
    if period != "All" and len(all_data):
        days = 30 if period == "30 days" else 90
        when = all_data["publication_date"].fillna(all_data["approved_at"].str[:10])
        data = all_data[when >= (date.today() - timedelta(days=days)).isoformat()]

    def kpi(col, label, value, note):
        col.markdown(f'<div class="kpi"><div class="l">{label}</div><div class="v">{value}</div>'
                     f'<div class="n">{note}</div></div>', unsafe_allow_html=True)

    senior = data["new_title"].fillna("").str.contains(
        r"managing director|\bmd\b|partner|head of|chief|\bcio\b|\bcfo\b|\bceo\b|president",
        case=False, regex=True) if len(data) else pd.Series(dtype=bool)
    firms_n = pd.concat([data["new_firm"], data["previous_firm"]]).dropna().nunique() if len(data) else 0
    k1, k2, k3, k4 = st.columns(4)
    kpi(k1, "Approved moves", len(data), f"{int((data['movement_type'] == 'new_hire').sum()) if len(data) else 0} "
                                         "joined a new firm")
    kpi(k2, "Firms", firms_n, "appearing as from or to")
    kpi(k3, "Senior moves", int(senior.sum()) if len(data) else 0, "MD, partner, head, chief, president")
    kpi(k4, "Waiting for review", len(queue), f"{flagged_total} need a closer look" if flagged_total else "nothing flagged")
    st.write("")

    if len(data):
        flows = exporter.firm_flows(data)
        c_left, c_right = st.columns([1, 1.6], gap="medium")
        with c_left:
            with st.container(key="card_net"):
                st.markdown("#### Net hiring by firm")
                st.markdown('<p class="sub">Joined minus left</p>', unsafe_allow_html=True)
                joined = flows[flows["direction"] == "joined"]["firm"].value_counts()
                left_n = flows[flows["direction"] == "left"]["firm"].value_counts()
                net = joined.sub(left_n, fill_value=0).astype(int)
                net = net[net != 0].sort_values(ascending=False)
                top = pd.concat([net.head(6), net.tail(4)]).loc[lambda x: ~x.index.duplicated()]
                scale = max(1, int(net.abs().max())) if len(net) else 1
                bars = "".join(
                    f'<div class="bar"><span class="nm">{html.escape(f)}</span><span class="t"><i style="width:'
                    f'{abs(v) / scale * 100:.0f}%;background:{NAVY if v > 0 else ORANGE}"></i></span>'
                    f'<span class="num">{v:+d}</span></div>' for f, v in top.items())
                st.markdown(f'<div class="bars">{bars or "<span class=sub>No net changes yet.</span>"}</div>',
                            unsafe_allow_html=True)
        with c_right:
            with st.container(key="card_desk"):
                dh_l, dh_r = st.columns([2, 1.3], vertical_alignment="bottom")
                busiest = flows["firm"].value_counts().index.tolist()
                firm = dh_r.selectbox("Firm", busiest, label_visibility="collapsed")
                dh_l.markdown(f"#### Desk map · {html.escape(firm)}")
                dh_l.markdown('<p class="sub">Who joined, left or moved, by desk</p>', unsafe_allow_html=True)
                colors = {"joined": NAVY, "left": ORANGE, "retired": ORANGE, "promoted / internal": "#8FA6C2"}
                cards = []
                for desk, group in flows[flows["firm"] == firm].groupby("desk_or_team", sort=False):
                    counts = group["direction"].value_counts()
                    summary = " · ".join(f"{n} {d.split(' /')[0]}" for d, n in counts.items())
                    people = "".join(
                        f'<div class="p"><i style="background:{colors.get(r.direction, MUTED)}"></i>'
                        f'{html.escape(r.full_name)}<em>{html.escape(("from " if r.direction == "joined" else "to ") + r.other_firm) if isinstance(r.other_firm, str) else html.escape(r.direction)}</em></div>'
                        for r in group.itertuples())
                    cards.append(f'<div class="desk"><div class="h">{html.escape(desk)}<span>{summary}</span></div>{people}</div>')
                st.markdown(f'<div class="desks">{"".join(cards)}</div>'
                            f'<div class="legend"><span><i style="background:{NAVY}"></i>Joined</span>'
                            f'<span><i style="background:{ORANGE}"></i>Left / retired</span>'
                            '<span><i style="background:#8FA6C2"></i>Promoted / internal</span></div>',
                            unsafe_allow_html=True)
    else:
        st.info("Nothing approved in this period yet. Approve people in **Review** and they'll show up here.")

    st.write("")
    qm = database.review_metrics(conn)
    with st.container(key="card_quality"):
        st.markdown("#### How accurate is the AI?")
        if not qm["reviewed"]:
            st.markdown('<p class="sub">This fills in as you approve and reject people in Review.</p>',
                        unsafe_allow_html=True)
        else:
            ai = database.ai_check_stats(conn)
            st.markdown(f'<p class="sub">From {qm["reviewed"]} people you approved or rejected · instructions '
                        f'v{PROMPT_VERSION}</p>', unsafe_allow_html=True)

            def meter(label, value, color=NAVY):
                width = 0 if value is None else value * 100
                return (f'<div class="meter"><div class="row"><span>{label}</span><b>{pct(value)}</b></div>'
                        f'<div class="t"><i style="width:{width:.0f}%;background:{color}"></i></div></div>')
            m = st.columns(4)
            m[0].markdown(meter("Approved", qm["precision"]), unsafe_allow_html=True)
            m[1].markdown(meter("Approved without changes", qm["saved_without_any_edit"]), unsafe_allow_html=True)
            m[2].markdown(meter("Flagged rows rejected", qm["flagged"]["discard_rate"], ORANGE), unsafe_allow_html=True)
            m[3].markdown(meter("AI agrees with you on skips", ai["agreement_rate"]), unsafe_allow_html=True)
            rates = {f: v for f, v in qm["field_correction_rate"].items() if v is not None}
            with st.expander("Which fields people fix most"):
                st.bar_chart(pd.Series(rates, name="correction rate"), color=NAVY, horizontal=True)
                st.caption("People the AI missed entirely aren't counted here; see 'Double-check what was skipped'.")

    st.write("")
    if len(all_data):
        with st.expander(f"All approved moves ({len(all_data)})"):
            view_df = all_data.assign(movement_type=all_data["movement_type"].map(TYPE_LABELS).fillna(all_data["movement_type"]))
            st.dataframe(
                view_df[["full_name", "movement_type", "previous_firm", "previous_title", "new_firm", "new_title",
                         "desk_or_team", "effective_date", "location", "publication_date", "evidence", "source_url"]],
                width="stretch", hide_index=True, placeholder="",
                height=min(35 * (len(view_df) + 1) + 3, 520),
                column_config={
                    "full_name": "Name", "movement_type": "What happened", "previous_firm": "Moved from",
                    "previous_title": "Previous title", "new_firm": "Moved to", "new_title": "New title",
                    "desk_or_team": "Desk / team", "effective_date": "When", "location": "Location",
                    "publication_date": "Published",
                    "evidence": st.column_config.TextColumn("Article quote", width="large"),
                    "source_url": st.column_config.LinkColumn("Source", display_text="open ↗")})
    data = all_data
    mistakes = exporter.mistakes_table(conn)
    with st.expander(f"Filter mistakes reported by reviewers ({len(mistakes)}) · for engineers"):
        st.caption("Every article or headline someone marked **Restore** / **Missed** under 'Double-check what was "
                   "skipped'. Use it to fix the rules or the AI instructions, then add a test so the same "
                   "mistake can't come back. Also in the Excel download (Filter Mistakes sheet) and via "
                   "`python evaluate.py --mistakes`.")
        if mistakes.empty:
            st.caption("None reported yet.")
        else:
            by_stage = mistakes["stage"].value_counts()
            cols = st.columns(len(by_stage))
            for col, (stage, n) in zip(cols, by_stage.items()):
                col.metric(stage, n)
            st.dataframe(mistakes, width="stretch", hide_index=True, placeholder="",
                         column_config={
                             "reported_at": "Reported", "stage": "Removed by", "rule_reason": "Rule that fired",
                             "title": st.column_config.TextColumn("Headline", width="large"),
                             "people_found": "People in it", "source": "Source", "published": "Published",
                             "link": st.column_config.LinkColumn("Link", display_text="open ↗")})
            st.download_button("Download as CSV", mistakes.to_csv(index=False).encode(), "filter_mistakes.csv",
                               "text/csv")

    if len(data):
        with st.expander("Draft a candidate profile (uses only saved records)"):
            person = st.selectbox("Person", sorted(data["full_name"].unique()))
            if not live:
                st.caption("Available in Live mode only.")
            elif st.button("Draft profile"):
                try:
                    st.session_state["bio"] = generate_bio(database.moves_for_person(conn, person))
                except ExtractionError as e:
                    st.error(str(e))
            if st.session_state.get("bio"):
                st.text_area("Draft (edit before use)", value=st.session_state["bio"], height=120)
