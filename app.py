"""Streamlit UI.

Layout: a toolbar on top, then two tabs.
  Review    the queue as a full-width table (click a row to highlight it), a detail panel to
            edit / save / discard it, undo, plus spot-checks and single-article analysis.
  Analysis  market intelligence, desk & team map, AI quality, Excel export, candidate bios.

Keyboard (Option/Alt + key, so normal typing never triggers anything):
  ⌥S save · ⌥D discard · ⌥J next · ⌥K previous · ⌥N next flagged · ⌥Z undo

Run with:  streamlit run app.py
"""

import json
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
st.markdown(
    """
    <style>
    h1, h2, h3 { color: #1F3A5F; }
    div[data-testid="stMetric"] { border: 1px solid #E3E6EA; border-radius: 6px; padding: 10px 14px; }
    div[data-testid="stSidebarCollapsedControl"] { display: none; }
    header[data-testid="stHeader"], div[data-testid="stToolbar"], div[data-testid="stDecoration"] { display: none; }
    .block-container { padding-top: 1.2rem; }
    .howto { background: #F5F7FA; border-left: 4px solid #1F3A5F; padding: 10px 14px; border-radius: 4px;
             color: #333; font-size: 0.95rem; margin-bottom: 0.6rem; }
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

bar_title, bar_fetch, bar_period, bar_info, bar_settings = st.columns([3.4, 1.9, 1.7, 2.2, 0.6],
                                                                  vertical_alignment="center")
bar_title.markdown("### Financial Talent Intelligence")
with bar_settings.popover("", icon=":material/settings:", help="Settings"):
    mode = st.radio("Mode", ["Live", "Demo (replay a saved example, no internet needed)"], key="mode")
    st.text_input("Your name", key="reviewer_name",
                  help="Saved with each approve / reject / restore, so decisions by different people can be compared")
    st.caption(f"AI: {get_provider()} · {get_model_name()} · instructions v{PROMPT_VERSION}")
live = mode == "Live"

if live and bar_fetch.button("Check for new articles", type="primary", width="stretch",
                             help="Looks at the news sources, keeps articles about people changing jobs, "
                                  "and has the AI pull out who moved where"):
    import ingest
    with st.spinner("Checking the news sources..."):
        fetched = ingest.run_ingest(conn, ingest.load_feeds(), limit=20)
    with st.spinner("Reading the articles..."):
        analyzed = ingest.run_analyze(conn, limit=20)
    flash(f"{fetched['saved']} new article(s), {analyzed['extracted']} with people moves"
          + (f", {analyzed['errors']} could not be read (will retry)" if analyzed["errors"] else ""))
    st.rerun()

if live:
    with bar_period.popover("Get older articles", width="stretch"):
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

bar_info.markdown(
    f"**{len(queue)}** to review" + (f" · **{flagged_total}** need a closer look" if flagged_total else "")
    if queue else "Nothing to review")

tab_review, tab_analysis = st.tabs(["① Review new moves", "② Results & export"])

# =====================================================================
# Review tab
# =====================================================================
with tab_review:
    st.markdown(
        '<div class="howto"><b>How this works.</b> The AI reads financial news and lists people who changed jobs. '
        "Check each one against the article quote, fix anything wrong, then <b>Approve</b> it or <b>Reject</b> it. "
        "Approved moves go to <i>Results & export</i>. Rows marked ⚠️ need a closer look. "
        "Made a mistake? Click <b>Undo</b>.</div>", unsafe_allow_html=True)
    if not queue:
        st.info("You're all caught up. Click **Check for new articles** at the top to look for more.")
    else:
        qdf = pd.DataFrame(queue)
        qdf = qdf.sort_values("needs_review", ascending=False, kind="stable").reset_index(drop=True)
        qdf["flag"] = qdf["needs_review"].map({True: "⚠️", False: ""})
        qdf["type_label"] = qdf["movement_type"].map(TYPE_LABELS).fillna(qdf["movement_type"])
        ids = qdf["move_id"].tolist()
        if st.session_state.get("cur_move") not in ids:
            st.session_state["cur_move"] = ids[0]
        pos = ids.index(st.session_state["cur_move"])

        def go_to(index: int):
            st.session_state["cur_move"] = ids[max(0, min(index, len(ids) - 1))]

        def next_after_action() -> str | None:
            """Where to land after the current row leaves the queue."""
            if pos + 1 < len(ids):
                return ids[pos + 1]
            return ids[pos - 1] if pos > 0 else None

        # -- actions above the table --
        unflagged = qdf[~qdf["needs_review"]]
        a1, a2, a3 = st.columns([2, 1.3, 4.7], vertical_alignment="center")
        if a1.button(f"Approve all {len(unflagged)} without ⚠️", disabled=unflagged.empty,
                     help="Approves every row the checks found nothing wrong with. You can undo any of them."):
            ins, skp = database.approve_queue_rows(conn, unflagged.drop(columns=["flag", "type_label"]).to_dict("records"),
                                                   reviewer())
            flash(f"Approved {ins}" + (f" ({skp} were already saved)" if skp else "")
                  + ". Undo any of them under Recently approved / rejected.")
            st.rerun()
        if a2.button("Undo", icon=":material/undo:", shortcut="Alt+Z", help="Undo your last approve or reject"):
            flash(database.undo_last(conn))
            st.rerun()
        a3.caption(f"{len(qdf)} people from {qdf['article_id'].nunique()} articles. "
                   "Click a row to see it below. Shortcuts: ⌥S approve · ⌥D reject · ⌥J/⌥K next/previous · ⌥Z undo")

        # -- the table: full width, tall, one highlighted row --
        def row_colors(r):
            if r.name == pos:
                color = "background-color: #CFE0F5; font-weight: 600"   # the row open below
            elif qdf.at[r.name, "needs_review"]:
                color = "background-color: #FFF4DC"                       # needs a look
            else:
                color = ""
            return [color] * len(r)

        event = st.dataframe(
            qdf[TABLE_COLUMNS].style.apply(row_colors, axis=1),
            key=f"queue_table_{st.session_state['cur_move']}",   # new key = selection follows the current row
            on_select="rerun",
            selection_mode="single-row",
            selection_default={"selection": {"rows": [pos]}},
            hide_index=True,
            width="stretch",
            height=min(35 * (len(qdf) + 1) + 3, 620),
            placeholder="",
            column_config={
                "flag": st.column_config.TextColumn("", width=40),
                "full_name": st.column_config.TextColumn("Name"),
                "type_label": "What happened",
                "previous_firm": "Moved from",
                "new_firm": "Moved to",
                "new_title": "New title",
                "desk_or_team": "Desk / team",
                "effective_date": "When",
                "location": "Location",
                "publication_date": "Published",
                "article_title": st.column_config.TextColumn("Article", width="large"),
                "source_url": st.column_config.LinkColumn("Source", display_text="open ↗"),
            },
        )
        clicked = event.selection.rows
        if clicked and clicked[0] != pos:
            go_to(clicked[0])
            st.rerun()

        # -- detail panel for the highlighted row --
        row = qdf.iloc[pos].to_dict()
        cur = row["move_id"]
        with st.container(border=True):
            h1, h2 = st.columns([4, 6], vertical_alignment="center")
            h1.markdown(f"### {row['full_name']}  \n:gray[{pos + 1} of {len(qdf)} · {row['article_title']}]")
            n1, n2, n3, n4 = h2.columns(4)
            if n1.button("Prev", shortcut="Alt+K", width="stretch", disabled=pos == 0):
                go_to(pos - 1)
                st.rerun()
            if n2.button("Next", shortcut="Alt+J", width="stretch", disabled=pos == len(ids) - 1):
                go_to(pos + 1)
                st.rerun()
            flagged_after = [i for i in list(range(pos + 1, len(ids))) + list(range(0, pos))
                             if qdf.at[i, "needs_review"]]
            if n3.button("Next ⚠️", shortcut="Alt+N", width="stretch", disabled=not flagged_after):
                go_to(flagged_after[0])
                st.rerun()
            n4.link_button("Open article", row["source_url"], icon=":material/open_in_new:", width="stretch")

            if row["needs_review"]:
                st.warning(f"**Why to check:** {row['review_reason'] or 'The AI was unsure about this one.'}", icon="⚠️")
            st.markdown(f"**What the article says:**  \n> {row['evidence']}")

            with st.form(key=f"edit_{cur}", border=False):
                f1, f2, f3, f4 = st.columns(4)
                values = {
                    "full_name": f1.text_input("Name", blank(row["full_name"])),
                    "previous_firm": f2.text_input("From firm", blank(row["previous_firm"])),
                    "previous_title": f3.text_input("Previous title", blank(row["previous_title"])),
                    "movement_type": f4.selectbox(
                        "What happened", MOVEMENT_TYPES, format_func=lambda t: TYPE_LABELS.get(t, t),
                        index=MOVEMENT_TYPES.index(row["movement_type"]) if row["movement_type"] in MOVEMENT_TYPES else 0),
                    "new_firm": f1.text_input("To firm", blank(row["new_firm"])),
                    "new_title": f2.text_input("New title", blank(row["new_title"])),
                    "desk_or_team": f3.text_input("Desk / team", blank(row["desk_or_team"])),
                    "effective_date": f4.text_input("When (if the article says)", blank(row["effective_date"])),
                    "location": f1.text_input("Location", blank(row["location"])),
                }
                s1, s2, _ = st.columns([1, 1, 4])
                save = s1.form_submit_button("Approve", type="primary", shortcut="Alt+S", width="stretch")
                discard = s2.form_submit_button("Reject", shortcut="Alt+D", width="stretch")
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
# Analysis tab
# =====================================================================
with tab_analysis:
    st.markdown('<div class="howto">Everything below comes from moves you approved. Numbers reflect the news '
                "collected here, not the whole market. Use <b>Download Excel</b> to work with the data.</div>",
                unsafe_allow_html=True)
    data = database.load_moves(conn)

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Approved moves", len(data))
    firms = pd.concat([data["new_firm"], data["previous_firm"]]).dropna().nunique() if len(data) else 0
    k2.metric("Firms", firms)
    k3.metric("New hires", int((data["movement_type"] == "new_hire").sum()) if len(data) else 0)
    k4.metric("Promotions", int((data["movement_type"] == "promotion").sum()) if len(data) else 0)

    if len(data):
        left, right = st.columns(2)
        with left:
            hires = data[data["movement_type"] == "new_hire"]["new_firm"].dropna().value_counts()
            if len(hires):
                st.subheader("Hiring activity by firm")
                st.bar_chart(hires, color="#1F3A5F", horizontal=True)
        with right:
            st.subheader("Desk & team map")
            flows = exporter.firm_flows(data)
            busiest = flows["firm"].value_counts().index.tolist()      # most active firms first
            firm = st.selectbox("Firm", busiest)
            team_view = flows[flows["firm"] == firm]
            if len(team_view):
                st.dataframe(team_view.drop(columns=["firm", "publication_date"]), width="stretch", hide_index=True,
                             placeholder="",
                             column_config={
                                 "desk_or_team": "Desk / team", "direction": "What happened", "full_name": "Name",
                                 "title": "Title", "other_firm": "Other firm", "effective_date": "When",
                                 "source_url": st.column_config.LinkColumn("Source", display_text="open ↗")})
                counts = team_view["direction"].value_counts()
                st.caption(f"{firm}: " + ", ".join(f"{counts[d]} {d}" for d in exporter.DIRECTION_ORDER if d in counts)
                           + f" · across {team_view['desk_or_team'].nunique()} desk(s) or team(s).")

        st.subheader("All approved moves")
        view = data.assign(movement_type=data["movement_type"].map(TYPE_LABELS).fillna(data["movement_type"]))
        st.dataframe(
            view[["full_name", "movement_type", "previous_firm", "previous_title", "new_firm", "new_title",
                  "desk_or_team", "effective_date", "location", "publication_date", "evidence", "source_url"]],
            width="stretch", hide_index=True, placeholder="",
            height=min(35 * (len(view) + 1) + 3, 520),
            column_config={
                "full_name": "Name", "movement_type": "What happened", "previous_firm": "Moved from",
                "previous_title": "Previous title", "new_firm": "Moved to", "new_title": "New title",
                "desk_or_team": "Desk / team", "effective_date": "When", "location": "Location",
                "publication_date": "Published", "evidence": st.column_config.TextColumn("Article quote", width="large"),
                "source_url": st.column_config.LinkColumn("Source", display_text="open ↗")})
        st.download_button(
            "Download Excel",
            data=exporter.build_workbook(conn),
            file_name="people_moves.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
        )
    else:
        st.info("Nothing approved yet. Approve people in **① Review new moves** and they'll show up here.")

    st.subheader("How accurate is the AI?")
    qm = database.review_metrics(conn)
    if not qm["reviewed"]:
        st.caption("This fills in as you approve and reject people in the review list.")
    else:
        a, b, c, d = st.columns(4)
        a.metric("Approved", pct(qm["precision"]), help="Share of the AI's suggestions people approved")
        b.metric("Approved without changes", pct(qm["saved_without_any_edit"]))
        c.metric("⚠️ rows rejected", pct(qm["flagged"]["discard_rate"]),
                 help=f"Of {qm['flagged']['count']} rows marked ⚠️")
        d.metric("Other rows rejected", pct(qm["unflagged"]["discard_rate"]),
                 help=f"Of {qm['unflagged']['count']} rows without ⚠️")
        rates = {f: v for f, v in qm["field_correction_rate"].items() if v is not None}
        st.caption("How often people had to fix each field before approving:")
        st.bar_chart(pd.Series(rates, name="correction rate"), color="#1F3A5F", horizontal=True)
        st.caption(f"Based on {qm['saved']} approved and {qm['discarded']} rejected. "
                   "People the AI missed entirely aren't counted here; see 'Double-check what was skipped'.")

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
