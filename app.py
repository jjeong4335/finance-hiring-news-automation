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
from extractor import ExtractionError, extract_moves, generate_bio, get_model_name, get_provider
from schemas import PersonMove

ARTICLES_PATH = Path("data/articles.json")
DEMO_CACHE_PATH = Path("data/demo_cache.json")
EDITOR_COLUMNS = database.MOVE_FIELDS + ["needs_review", "review_reason"]
MOVEMENT_TYPES = list(PersonMove.model_fields["movement_type"].annotation.__args__)
EDITABLE_FIELDS = ["full_name", "previous_firm", "previous_title", "new_firm", "new_title",
                   "desk_or_team", "effective_date", "location"]
TABLE_COLUMNS = ["flag", "full_name", "previous_firm", "new_firm", "new_title", "desk_or_team",
                 "movement_type", "effective_date", "location", "publication_date", "article_title", "source_url"]

st.set_page_config(page_title="Financial Talent Intelligence", layout="wide", initial_sidebar_state="collapsed")
st.markdown(
    """
    <style>
    h1, h2, h3 { color: #1F3A5F; }
    div[data-testid="stMetric"] { border: 1px solid #E3E6EA; border-radius: 6px; padding: 10px 14px; }
    div[data-testid="stSidebarCollapsedControl"] { display: none; }
    .block-container { padding-top: 3.5rem; }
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

queue = database.pending_moves(conn)
flagged_total = sum(1 for r in queue if r["needs_review"])

bar_title, bar_mode, bar_fetch, bar_period, bar_info = st.columns([3.2, 1.6, 1.5, 1.3, 2.2],
                                                                vertical_alignment="center")
bar_title.markdown("### Financial Talent Intelligence")
mode = bar_mode.segmented_control("Mode", ["Live", "Cached demo"], default="Live", key="mode",
                                  label_visibility="collapsed")
live = mode != "Cached demo"
if live and bar_fetch.button("Fetch & analyze", type="primary", width="stretch",
                             help="Read the feeds, keep new people-move articles, run the AI on them"):
    import ingest
    with st.spinner("Reading feeds and fetching new people-move articles..."):
        fetched = ingest.run_ingest(conn, ingest.load_feeds(), limit=20)
    with st.spinner("Extracting people moves..."):
        analyzed = ingest.run_analyze(conn, limit=20)
    flash(f"{fetched['saved']} new article(s) · {analyzed['extracted']} with moves · "
          f"{analyzed['errors']} error(s)")
    st.rerun()
if live:
    with bar_period.popover("Past period", width="stretch", help="Collect articles published in a date range"):
        today = date.today()
        period = st.date_input("Published between", value=(today - timedelta(days=14), today),
                               max_value=today, format="YYYY-MM-DD")
        pages = st.number_input("Max feed pages to read back", min_value=1, max_value=50, value=10,
                                help="Only some feeds can be read back (marked pageable in feeds.json)")
        st.caption("Reads feeds back to the start date, keeps people-move articles from the period, "
                   "then runs the AI on them. Allow a few seconds per article.")
        if st.button("Collect period", type="primary", width="stretch",
                     disabled=not (isinstance(period, tuple) and len(period) == 2)):
            import ingest
            since, until = (d.isoformat() for d in period)
            with st.spinner(f"Collecting {since} to {until}..."):
                got = ingest.run_backfill(conn, ingest.load_feeds(), since, until, max_pages=int(pages))
            with st.spinner("Extracting people moves..."):
                done = ingest.run_analyze(conn, limit=200)
            flash(f"{since} to {until}: {got['pages_read']} feed page(s), {got['saved']} new article(s), "
                  f"{done['extracted']} with moves, {done['errors']} error(s)")
            st.rerun()

bar_info.caption(
    f"Queue **{len(queue)}** · ⚠️ **{flagged_total}**  \n"
    + (f"`{get_provider()}` · `{get_model_name()}`" if live else "Cached demo: no live API calls")
)

tab_review, tab_analysis = st.tabs(["Review", "Analysis"])

# =====================================================================
# Review tab
# =====================================================================
with tab_review:
    if not queue:
        st.info("Nothing waiting for review. Click **Fetch & analyze**, or run `python ingest.py --watch`.")
    else:
        qdf = pd.DataFrame(queue)
        qdf = qdf.sort_values("needs_review", ascending=False, kind="stable").reset_index(drop=True)
        qdf["flag"] = qdf["needs_review"].map({True: "⚠️", False: ""})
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
        if a1.button(f"Save all {len(unflagged)} unflagged", disabled=unflagged.empty,
                     help="Rows whose evidence was found in the article and that nothing flagged"):
            ins, skp = database.approve_queue_rows(conn, unflagged.drop(columns="flag").to_dict("records"))
            flash(f"Saved {ins} · skipped {skp} duplicate(s). Undo any of them under Recent actions.")
            st.rerun()
        if a2.button("Undo", icon=":material/undo:", shortcut="Alt+Z", help="Undo the last save or discard"):
            flash(database.undo_last(conn))
            st.rerun()
        a3.caption(f"{len(qdf)} moves from {qdf['article_id'].nunique()} articles · ⚠️ rows first. "
                   "Click a row to open it below. Saves and discards apply immediately.")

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
                "previous_firm": "From",
                "new_firm": "To",
                "new_title": "New title",
                "desk_or_team": "Desk / team",
                "movement_type": "Type",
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
            n4.link_button("Article ↗", row["source_url"], width="stretch")

            if row["needs_review"]:
                st.warning(row["review_reason"] or "Flagged for review", icon="⚠️")
            st.markdown(f"> {row['evidence']}")

            with st.form(key=f"edit_{cur}", border=False):
                f1, f2, f3, f4 = st.columns(4)
                values = {
                    "full_name": f1.text_input("Name", blank(row["full_name"])),
                    "previous_firm": f2.text_input("From firm", blank(row["previous_firm"])),
                    "previous_title": f3.text_input("Previous title", blank(row["previous_title"])),
                    "movement_type": f4.selectbox(
                        "Type", MOVEMENT_TYPES,
                        index=MOVEMENT_TYPES.index(row["movement_type"]) if row["movement_type"] in MOVEMENT_TYPES else 0),
                    "new_firm": f1.text_input("To firm", blank(row["new_firm"])),
                    "new_title": f2.text_input("New title", blank(row["new_title"])),
                    "desk_or_team": f3.text_input("Desk / team", blank(row["desk_or_team"])),
                    "effective_date": f4.text_input("When", blank(row["effective_date"])),
                    "location": f1.text_input("Location", blank(row["location"])),
                }
                s1, s2, _ = st.columns([1, 1, 4])
                save = s1.form_submit_button("Save", type="primary", shortcut="Alt+S", width="stretch")
                discard = s2.form_submit_button("Discard", shortcut="Alt+D", width="stretch")
            if save or discard:
                target = next_after_action()
                if save:
                    database.approve_queue_rows(conn, [row | values])
                    flash(f"Saved {values['full_name']} · ⌥Z to undo")
                else:
                    database.discard_queue_rows(conn, [row])
                    flash(f"Discarded {row['full_name']} · ⌥Z to undo")
                st.session_state["cur_move"] = target
                st.rerun()

    # -- recent actions: undo anything, not only the last one --
    recent = database.recent_actions(conn, limit=20)
    with st.expander(f"Recent actions ({len(recent)})"):
        if not recent:
            st.caption("Saves and discards will appear here, each with an undo button.")
        for act in recent:
            r1, r2 = st.columns([8, 1], vertical_alignment="center")
            icon = "✅ Saved" if act["action"] == "saved" else "🗑 Discarded"
            r1.markdown(f"{icon} **{act['full_name']}** :gray[· {act['reviewed_at'].replace('T', ' ')[:16]} UTC]")
            if r2.button("Undo", key=f"undo_{act['log_id']}", width="stretch"):
                flash(database.undo_action(conn, act["log_id"]))
                st.rerun()

    # -- spot-check what the filters removed --
    rejected = database.list_rejections(conn)
    with st.expander(f"Filtered out: spot-check ({len(rejected)} unchecked)"):
        st.caption("Articles the AI or the rules removed. Mark each one **Correct** if there was no relevant "
                   "people move, **Restore** if the filter was wrong. Restored AI results go back to the queue; "
                   "the rest open under *Analyze a single article* for a manual pass.")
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
                database.confirm_rejection(conn, art["id"])
                st.rerun()
            if c3.button("Restore", key=f"rs_{art['id']}"):
                flash(f"Restored to {database.restore_article(conn, art['id'])}.")
                st.rerun()
        if len(rejected) > 30:
            st.caption(f"Showing 30 of {len(rejected)}. Checking a sample is enough to estimate the miss rate.")

        st.markdown("**Headlines the rule filter dropped** (random sample, headline only)")
        rf = database.rule_filter_stats(conn)
        if rf["checked"]:
            st.caption(f"{rf['missed']} of {rf['checked']} checked were real finance people moves "
                       f"({rf['miss_rate']:.0%}). Estimated missed in all {rf['rejected_total']} "
                       f"dropped headlines: about {rf['estimated_missed']}.")
        else:
            st.caption(f"{rf['rejected_total']} headlines dropped so far. Check a few to estimate what the rules miss.")
        if "headline_sample" not in st.session_state:
            st.session_state["headline_sample"] = database.sample_rejected_headlines(conn, 10)
        for hl in st.session_state["headline_sample"]:
            h1, h2, h3 = st.columns([7, 1, 1])
            h1.markdown(f"[{hl['title']}]({hl['link']})  \n:gray[{hl['feed']} · {hl['reason']}]")
            if h2.button("Correct", key=f"hok_{hl['id']}"):
                database.audit_rejected_headline(conn, hl["id"], "correct")
                st.session_state["headline_sample"].remove(hl)
                st.rerun()
            if h3.button("Missed", key=f"hmiss_{hl['id']}", help="A real finance people move: fetch it for extraction"):
                import ingest
                database.audit_rejected_headline(conn, hl["id"], "missed")
                ingest.restore_headline(conn, hl)
                st.session_state["headline_sample"].remove(hl)
                flash("Added to the inbox. Click Fetch & analyze to extract it.")
                st.rerun()
        if st.button("New sample"):
            st.session_state["headline_sample"] = database.sample_rejected_headlines(conn, 10)
            st.rerun()

    # -- one article at a time: paste, demo, or a restored article --
    with st.expander("Analyze a single article (paste text, demo, or restored articles)"):
        if live:
            choices = article_choices()
            labels = ["Paste my own text"] + [c["label"] for c in choices]
            choice = st.selectbox(f"Article ({len(choices)} available)", labels)
            selected = None if choice == labels[0] else choices[labels.index(choice) - 1]

            text = st.text_area("Article text", value=selected["text"] if selected else "", height=180,
                                key=f"text_{choice}")
            c1, c2, c3 = st.columns(3)
            source_name = c1.text_input("Source name", value=selected["source_name"] or "" if selected else "")
            source_url = c2.text_input("Source URL", value=selected["source_url"] or "" if selected else "")
            pub_date = c3.text_input("Publication date", value=selected["publication_date"] or "" if selected else "")
            base_meta = {"article_text": text, "source_name": source_name, "source_url": source_url,
                         "publication_date": pub_date, "inbox_id": selected["inbox_id"] if selected else None}
            if selected and selected["error"]:
                st.warning(f"Last automatic extraction failed: {selected['error']}")

            b1, b2, b3 = st.columns(3)
            if b1.button("Analyze with AI", type="primary"):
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
                st.warning("No cached run yet. Do one live analysis, then click 'Save as demo cache'.")
            else:
                st.info(f"Cached result from a real run on {cache['meta'].get('saved_at', 'unknown date')}. "
                        "No API call is made.")
                st.text_area("Article text", value=cache["meta"]["article_text"], height=180, disabled=True)
                if st.button("Load cached analysis", type="primary"):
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
            if meta.get("mode") in ("live", "batch") and e2.button("Save as demo cache"):
                payload = {"meta": meta | {"saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")},
                           "moves": moves}
                DEMO_CACHE_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
                st.success("Saved this real run as the cached demo.")

# =====================================================================
# Analysis tab
# =====================================================================
with tab_analysis:
    st.caption("Based on collected news only, not the whole market.")
    data = database.load_moves(conn)

    k1, k2, k3, k4 = st.columns(4)
    k1.metric("People moves", len(data))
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
            firm = st.selectbox("Firm", sorted(flows["firm"].unique()))
            team_view = flows[flows["firm"] == firm]
            if len(team_view):
                st.dataframe(team_view.drop(columns="firm"), width="stretch", hide_index=True,
                             column_config={"source_url": st.column_config.LinkColumn("source", display_text="open ↗")})
                counts = team_view["direction"].value_counts()
                st.caption(f"{firm}: " + ", ".join(f"{counts[d]} {d}" for d in exporter.DIRECTION_ORDER if d in counts)
                           + f" · across {team_view['desk_or_team'].nunique()} desk(s) or team(s).")

        st.subheader("Saved records")
        st.dataframe(data, width="stretch", hide_index=True, height=420,
                     column_config={"source_url": st.column_config.LinkColumn("source", display_text="open ↗")})
        st.download_button(
            "Export to Excel (people, by firm, desk map, AI quality)",
            data=exporter.build_workbook(conn),
            file_name="people_moves.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
        )
    else:
        st.info("No saved records yet. Save rows in the Review tab.")

    st.subheader("AI quality from reviews")
    qm = database.review_metrics(conn)
    if not qm["reviewed"]:
        st.caption("Numbers appear after you save or discard rows in the Review tab.")
    else:
        a, b, c, d = st.columns(4)
        a.metric("Precision (kept / reviewed)", pct(qm["precision"]), help="Share of AI-extracted moves people kept")
        b.metric("Kept with no edits", pct(qm["saved_without_any_edit"]))
        c.metric("⚠️ rows discarded", pct(qm["flagged"]["discard_rate"]),
                 help=f"Of {qm['flagged']['count']} rows the AI or evidence check flagged")
        d.metric("Unflagged rows discarded", pct(qm["unflagged"]["discard_rate"]),
                 help=f"Of {qm['unflagged']['count']} rows that looked fine")
        rates = {f: v for f, v in qm["field_correction_rate"].items() if v is not None}
        st.caption("How often reviewers corrected each field on rows they kept:")
        st.bar_chart(pd.Series(rates, name="correction rate"), color="#1F3A5F", horizontal=True)
        st.caption(f"Based on {qm['saved']} kept and {qm['discarded']} discarded rows (undone actions excluded). "
                   "Moves the AI never extracted don't show up here; see the spot-check in the Review tab.")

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
