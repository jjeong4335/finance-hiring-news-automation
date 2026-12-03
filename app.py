"""Streamlit UI: Analyze -> Review & Approve -> Market Intelligence.

Run with:  streamlit run app.py
"""

import io
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

import database
from extractor import ExtractionError, extract_moves, generate_bio, get_model_name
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


def to_excel_bytes(df: pd.DataFrame) -> bytes:
    buffer = io.BytesIO()
    df.to_excel(buffer, index=False, sheet_name="People Moves")
    return buffer.getvalue()


def set_result(moves: list[dict], meta: dict):
    st.session_state["moves"] = moves
    st.session_state["meta"] = meta


@st.cache_resource
def get_conn():
    Path("data").mkdir(exist_ok=True)
    return database.connect()


conn = get_conn()
articles = load_articles()

# ---------- sidebar ----------
st.sidebar.header("Settings")
mode = st.sidebar.radio("Mode", ["Live (Gemini API)", "Cached demo (no live API call)"])
live = mode.startswith("Live")
st.sidebar.caption(f"Model: `{get_model_name()}`" if live else "Cached mode replays a saved real run.")

st.title("Financial Talent Intelligence")
st.caption("Prototype: turns financial news about people moves into reviewed, structured data.")

# ---------- 1. Newsletter Analyzer ----------
st.header("1. Newsletter Analyzer")

if live:
    options = ["Paste my own text"] + [f"{a['id']}: {a.get('source_name', '')}" for a in articles]
    choice = st.selectbox("Sample article", options)
    selected = None if choice == options[0] else articles[options.index(choice) - 1]
    if not articles:
        st.info("No articles in data/articles.json yet. Paste text below or add articles to that file.")

    text = st.text_area("Article text", value=selected["text"] if selected else "", height=180, key=f"text_{choice}")
    c1, c2, c3 = st.columns(3)
    source_name = c1.text_input("Source name", value=selected.get("source_name", "") if selected else "")
    source_url = c2.text_input("Source URL", value=selected.get("source_url", "") if selected else "")
    pub_date = c3.text_input("Publication date", value=selected.get("publication_date", "") if selected else "")

    if st.button("Analyze with AI", type="primary"):
        with st.spinner("Extracting people moves..."):
            try:
                out = extract_moves(text)
                set_result(
                    [m.model_dump() for m in out.moves],
                    {
                        "mode": "live",
                        "article_text": text,
                        "source_name": source_name,
                        "source_url": source_url,
                        "publication_date": pub_date,
                        "model": out.model,
                        "seconds": out.seconds,
                        "input_tokens": out.input_tokens,
                        "output_tokens": out.output_tokens,
                    },
                )
            except ExtractionError as e:
                st.error(str(e))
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

# ---------- 2. Review & Approve ----------
st.header("2. Review & Approve")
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

    df = pd.DataFrame(moves)[EDITOR_COLUMNS]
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
        st.success(f"Saved {inserted} record(s). Skipped {skipped} duplicate or incomplete record(s).")

    if meta.get("mode") == "live" and b2.button("Save as demo cache"):
        payload = {"meta": meta | {"saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}, "moves": moves}
        DEMO_CACHE_PATH.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        st.success("Saved this real run as the cached demo.")

# ---------- 3. Market Intelligence ----------
st.header("3. Market Intelligence")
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

    st.subheader("Saved records")
    st.dataframe(data, width="stretch", hide_index=True)
    st.download_button(
        "Export to Excel",
        data=to_excel_bytes(data),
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
