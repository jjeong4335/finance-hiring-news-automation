"""Streamlit UI: Analyze -> Review & Approve -> Market Intelligence.

Run with:  streamlit run app.py
"""

import json
from datetime import datetime, timezone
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

st.set_page_config(page_title="Financial Talent Intelligence", layout="wide")
st.markdown(
    """
    <style>
    h1, h2, h3 { color: #1F3A5F; }
    div[data-testid="stMetric"] { border: 1px solid #E3E6EA; border-radius: 6px; padding: 10px 14px; }
    </style>
    """,
    unsafe_allow_html=True,
)


# ---------- helpers ----------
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


@st.cache_resource
def get_conn():
    Path("data").mkdir(exist_ok=True)
    return database.connect()


conn = get_conn()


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


# ---------- sidebar ----------
st.sidebar.header("Settings")
mode = st.sidebar.radio("Mode", ["Live (AI API)", "Cached demo (no live API call)"])
live = mode.startswith("Live")
st.sidebar.caption(f"Provider: `{get_provider()}` · Model: `{get_model_name()}`" if live
                   else "Cached mode replays a saved real run.")

if live:
    st.sidebar.subheader("Automated collection")
    if st.sidebar.button("Fetch & analyze new articles", type="primary"):
        import ingest
        with st.spinner("Reading feeds and fetching new people-move articles..."):
            st.session_state["ingest_stats"] = ingest.run_ingest(conn, ingest.load_feeds(), limit=20)
        with st.spinner("Extracting people moves from new articles..."):
            st.session_state["analyze_stats"] = ingest.run_analyze(conn, limit=20)
    if st.sidebar.button("Retry AI on unprocessed articles"):
        import ingest
        with st.spinner("Extracting people moves from new articles..."):
            st.session_state["analyze_stats"] = ingest.run_analyze(conn, limit=20)
    for key in ("ingest_stats", "analyze_stats"):
        if st.session_state.get(key):
            st.sidebar.json(st.session_state[key])

st.title("Financial Talent Intelligence")
st.caption("Prototype: turns financial news about people moves into reviewed, structured data.")

# ---------- Bulk Review Queue ----------
if live:
    st.header("Review Queue")
    if st.session_state.get("queue_msg"):
        st.success(st.session_state.pop("queue_msg"))
    queue = database.pending_moves(conn)
    if not queue:
        st.caption("Nothing waiting. Click 'Fetch & analyze new articles' in the sidebar.")
    else:
        qdf = pd.DataFrame(queue)
        # unflagged rows (evidence found, nothing ambiguous) are pre-checked; flagged rows need a human look
        qdf.insert(0, "approve", ~qdf["needs_review"])
        flagged = int(qdf["needs_review"].sum())
        st.caption(f"{len(qdf)} moves from {qdf['article_id'].nunique()} articles · "
                   f"{len(qdf) - flagged} pre-checked · {flagged} flagged ⚠️ for review. "
                   "Edit any cell, tick or untick rows, then save in one click.")
        qedited = st.data_editor(
            qdf.sort_values("needs_review", ascending=False),
            hide_index=True,
            width="stretch",
            # new key whenever the queue changes, so old ticks/edits never land on different rows
            key="queue_" + str(abs(hash(tuple(r["move_id"] for r in queue)))),
            column_config={
                "approve": st.column_config.CheckboxColumn("✔ approve"),
                "needs_review": st.column_config.CheckboxColumn("⚠️"),
                "article_id": None,
                "move_id": None,
                "source_name": None,
                "source_url": st.column_config.LinkColumn("source"),
                "movement_type": st.column_config.SelectboxColumn(
                    options=list(PersonMove.model_fields["movement_type"].annotation.__args__)),
            },
            disabled=["needs_review", "review_reason", "article_title", "source_url", "publication_date", "evidence"],
        )
        checked = qedited[qedited["approve"]].drop(columns=["approve"]).to_dict("records")
        unchecked = qedited[~qedited["approve"]].drop(columns=["approve"]).to_dict("records")
        q1, q2, _ = st.columns([1, 1, 2])
        if q1.button(f"Save {len(checked)} checked", type="primary", disabled=not checked):
            ins, skp = database.approve_queue_rows(conn, checked)
            st.session_state["queue_msg"] = f"Saved {ins} record(s); skipped {skp} duplicate or incomplete."
            st.rerun()
        if q2.button(f"Discard {len(unchecked)} unchecked", disabled=not unchecked):
            n = database.discard_queue_rows(conn, unchecked)
            st.session_state["queue_msg"] = f"Discarded {n} row(s)."
            st.rerun()

# ---------- AI quality measured from review decisions ----------
if live:
    qm = database.review_metrics(conn)
    with st.expander(f"AI quality from reviews ({qm['reviewed']} moves reviewed)"):
        if not qm["reviewed"]:
            st.caption("Numbers appear after you save or discard rows in the Review Queue.")
        else:
            pct = lambda v: "n/a" if v is None else f"{v:.0%}"
            a, b, c, d = st.columns(4)
            a.metric("Precision (kept / reviewed)", pct(qm["precision"]), help="Share of AI-extracted moves people kept")
            b.metric("Kept with no edits", pct(qm["saved_without_any_edit"]))
            c.metric("⚠️ rows discarded", pct(qm["flagged"]["discard_rate"]),
                     help=f"Of {qm['flagged']['count']} rows the AI or evidence check flagged")
            d.metric("Unflagged rows discarded", pct(qm["unflagged"]["discard_rate"]),
                     help=f"Of {qm['unflagged']['count']} rows that looked fine")
            st.caption("How often reviewers corrected each field on rows they kept:")
            rates = {f: v for f, v in qm["field_correction_rate"].items() if v is not None}
            st.bar_chart(pd.Series(rates, name="correction rate"), color="#1F3A5F", horizontal=True)
            st.caption(f"Based on {qm['saved']} kept and {qm['discarded']} discarded rows. "
                       "Moves the AI never extracted don't show up here; use the spot-check panel "
                       "and evaluate.py for those.")

# ---------- Spot-check what the filters rejected ----------
if live:
    rejected = database.list_rejections(conn)
    with st.expander(f"Filtered out — spot-check ({len(rejected)} unchecked)"):
        st.caption("Articles the AI or the rules removed. Open a few, then mark each one: "
                   "**Correct** if there was no relevant people move, **Restore** if the filter was wrong. "
                   "Restored articles with AI results go to the Review Queue; the rest open in the "
                   "Single Article Analyzer for a manual pass.")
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
                st.session_state["queue_msg"] = f"Restored to {database.restore_article(conn, art['id'])}."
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
        for row in st.session_state["headline_sample"]:
            h1, h2, h3 = st.columns([7, 1, 1])
            h1.markdown(f"[{row['title']}]({row['link']})  \n:gray[{row['feed']} · {row['reason']}]")
            if h2.button("Correct", key=f"hok_{row['id']}"):
                database.audit_rejected_headline(conn, row["id"], "correct")
                st.session_state["headline_sample"].remove(row)
                st.rerun()
            if h3.button("Missed", key=f"hmiss_{row['id']}", help="A real finance people move: fetch it for extraction"):
                import ingest
                database.audit_rejected_headline(conn, row["id"], "missed")
                ingest.restore_headline(conn, row)
                st.session_state["headline_sample"].remove(row)
                st.session_state["queue_msg"] = "Added to the inbox. Run AI on new articles to extract it."
                st.rerun()
        if st.button("New sample"):
            st.session_state["headline_sample"] = database.sample_rejected_headlines(conn, 10)
            st.rerun()

# ---------- Single article ----------
st.header("Single Article Analyzer")

if live:
    choices = article_choices()
    labels = ["Paste my own text"] + [c["label"] for c in choices]
    choice = st.selectbox(f"Article ({len(choices)} available)", labels)
    selected = None if choice == labels[0] else choices[labels.index(choice) - 1]
    if not choices:
        st.info("No articles yet. Click 'Fetch & analyze new articles' in the sidebar, or paste text below.")

    text = st.text_area("Article text", value=selected["text"] if selected else "", height=180, key=f"text_{choice}")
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
                set_result(
                    [m.model_dump() for m in out.moves],
                    base_meta | {"mode": "live", "model": out.model, "seconds": out.seconds,
                                 "input_tokens": out.input_tokens, "output_tokens": out.output_tokens},
                )
            except ExtractionError as e:
                st.error(str(e))

    if selected and selected["extraction_json"]:
        if b2.button("Load automatic AI result"):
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
        st.info(f"Cached result from a real run on {cache['meta'].get('saved_at', 'unknown date')}. No API call is made.")
        st.text_area("Article text", value=cache["meta"]["article_text"], height=180, disabled=True)
        if st.button("Load cached analysis", type="primary"):
            set_result(cache["moves"], cache["meta"] | {"mode": "cached"})

meta = st.session_state.get("meta")
if meta:
    m1, m2, m3 = st.columns(3)
    m1.metric("Processing time (s)", meta.get("seconds"))
    m2.metric("Input tokens", meta.get("input_tokens") if meta.get("input_tokens") is not None else "n/a")
    m3.metric("Output tokens", meta.get("output_tokens") if meta.get("output_tokens") is not None else "n/a")
    if meta.get("mode") == "cached":
        st.caption("These numbers were recorded during the original live run.")
    if meta.get("mode") == "batch":
        st.caption("Extracted automatically by the ingestion pipeline. Numbers are from that run.")

# ---------- 2. Review & Approve ----------
st.header("Review & Approve (single article)")
moves = st.session_state.get("moves")

if moves is None:
    st.caption("Run an analysis to review results here.")
elif len(moves) == 0:
    st.success("No personnel moves found in this article.")
else:
    flagged = sum(1 for m in moves if m.get("needs_review"))
    if flagged:
        st.warning(f"{flagged} record(s) flagged for human review. Check the evidence before approving.")
    else:
        st.success(f"{len(moves)} record(s) extracted. Validation passed.")

    df = pd.DataFrame(moves).reindex(columns=EDITOR_COLUMNS)  # older results may lack new columns
    edited = st.data_editor(
        df,
        num_rows="dynamic",
        width="stretch",
        column_config={
            "movement_type": st.column_config.SelectboxColumn(
                options=list(PersonMove.model_fields["movement_type"].annotation.__args__)
            ),
            "needs_review": st.column_config.CheckboxColumn("needs review"),
            "evidence": st.column_config.TextColumn(width="large"),
        },
        key="editor",
    )

    with st.expander("Source evidence"):
        for m in moves:
            mark = "⚠️ " if m.get("needs_review") else "✅ "
            st.markdown(f"{mark}**{m['full_name']}** — \"{m['evidence']}\"")
            if m.get("review_reason"):
                st.caption(m["review_reason"])

    b1, b2 = st.columns(2)
    if b1.button("Approve & Save", type="primary"):
        inserted, skipped = database.save_moves(
            conn,
            edited.to_dict("records"),
            source_name=meta.get("source_name"),
            source_url=meta.get("source_url"),
            publication_date=meta.get("publication_date"),
        )
        if meta.get("inbox_id"):
            database.set_article_status(conn, meta["inbox_id"], "reviewed")
        st.success(f"Saved {inserted} record(s). Skipped {skipped} duplicate or incomplete record(s).")

    if meta.get("mode") in ("live", "batch") and b2.button("Save as demo cache"):
        payload = {"meta": meta | {"saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}, "moves": moves}
        DEMO_CACHE_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        st.success("Saved this real run as the cached demo.")

# ---------- 3. Market Intelligence ----------
st.header("Market Intelligence")
st.caption("Based on collected news only, not the whole market.")
data = database.load_moves(conn)

k1, k2, k3, k4 = st.columns(4)
k1.metric("People moves", len(data))
firms = pd.concat([data["new_firm"], data["previous_firm"]]).dropna().nunique() if len(data) else 0
k2.metric("Firms", firms)
k3.metric("New hires", int((data["movement_type"] == "new_hire").sum()) if len(data) else 0)
k4.metric("Promotions", int((data["movement_type"] == "promotion").sum()) if len(data) else 0)

if len(data):
    hires = data[data["movement_type"] == "new_hire"]["new_firm"].dropna().value_counts()
    if len(hires):
        st.subheader("Hiring activity by firm")
        st.bar_chart(hires, color="#1F3A5F")

    st.subheader("Desk & team map")
    flows = exporter.firm_flows(data)
    firm = st.selectbox("Firm", sorted(flows["firm"].unique()))
    team_view = flows[flows["firm"] == firm]
    if len(team_view):
        st.dataframe(team_view.drop(columns="firm"), width="stretch", hide_index=True,
                     column_config={"source_url": st.column_config.LinkColumn("source")})
        counts = team_view["direction"].value_counts()
        st.caption(f"{firm}: " + ", ".join(f"{counts[d]} {d}" for d in exporter.DIRECTION_ORDER if d in counts)
                   + f" · across {team_view['desk_or_team'].nunique()} desk(s) or team(s).")

    st.subheader("Saved records")
    st.dataframe(data, width="stretch", hide_index=True)
    st.download_button(
        "Export to Excel (people, by firm, desk map, AI quality)",
        data=exporter.build_workbook(conn),
        file_name="people_moves.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    # Optional: draft a bio from stored records only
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
else:
    st.caption("No saved records yet.")
