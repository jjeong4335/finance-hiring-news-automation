# Financial Talent Intelligence

A small prototype that turns financial news about people moves into reviewed, structured, exportable data.

## Problem
Research teams at executive search firms read newsletters and press releases every day and copy people moves (who moved, from where, to where, in what role) into spreadsheets by hand. That takes time, and copied data is hard to search or trust.

## Solution
0. **Collect (automated)**: `ingest.py` reads public press-release RSS feeds, keeps only headlines that look like finance people moves, fetches the article text (respecting robots.txt and rate limits) and stores it in a local inbox. It can also run AI extraction on every new article.
1. **Analyze**: paste an article. An LLM extracts every personnel move into a fixed schema.
2. **Review & Approve**: each record shows a quote from the article as evidence. If the quote isn't actually in the article, or the move is rumored or ambiguous, the record is flagged for review. A person edits and approves before anything is saved.
3. **Market Intelligence**: approved records go into SQLite. You can see hiring activity by firm and export to Excel.

The AI drafts. A person decides.

## How it works
```
RSS feeds ──> ingest.py (people-move + finance filter, robots.txt, dedupe by URL) ──> SQLite inbox
                                                                                        │
article text ──> extractor.py ──> schemas.py (Pydantic validation)
                     │                    │
         Claude or Gemini API       evidence check (quote must exist in article)
                                          │
app.py (review & edit) ──approve──> database.py (SQLite) ──> Excel export
evaluate.py: compares extraction with hand-labeled ground truth
```

| File | Role |
|---|---|
| `schemas.py` | Shape of one person move (Pydantic) |
| `extractor.py` | All LLM calls (Claude or Gemini): prompt, structured JSON output, retries, evidence check, bio draft |
| `firm_names.py` | Company name normalization (legal suffixes + editable alias table in `data/firm_aliases.json`) |
| `database.py` | One SQLite table, parameterized SQL, duplicate check |
| `ingest.py` | Automated collection from RSS feeds into the inbox, optional batch extraction |
| `app.py` | Streamlit UI: inbox, review, live mode and cached demo mode |
| `evaluate.py` | Per-field accuracy against human-labeled ground truth |

## Setup
```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env              # set LLM_PROVIDER and the matching API key
streamlit run app.py
```
Run tests: `pytest -q`

## Automated collection
```bash
python ingest.py --check      # verify each feed in feeds.json works
python ingest.py --analyze    # fetch new articles, then extract moves automatically
```
Or use **Fetch latest news** / **Run AI on new articles** in the app sidebar. Extracted results wait in the inbox until a person approves them.

Feeds live in `feeds.json`. Any public RSS or Atom feed can be added. Article text is stored only in the local database, which is not committed.

## Data
- `data/articles.json`: optional hand-picked sources for hard test cases (empty `text` entries are skipped). Format:
  ```json
  [{"id": "a01", "source_name": "Firm press release", "source_url": "https://...",
    "publication_date": "2026-11-20", "text": "..."}]
  ```
- `data/ground_truth.json`: moves labeled **by hand**, keyed by sample id or by the URL of a collected article (see the `_example` entry). The model never writes the ground truth.
- Test fixtures use obviously fictional names and are marked `FIXTURE`.

## Evaluation
```bash
python evaluate.py            # live run
python evaluate.py --cached   # re-score saved predictions without API calls
```
Reports name recall, extra (unsupported) moves, and per-field accuracy for previous firm, new firm, new title and movement type. Every mismatch is listed in `data/eval_results.json`.

**Results:** _to be filled in from an actual run (sample size, accuracy, failures)._

## Switching AI provider
Set `LLM_PROVIDER=claude` (or `gemini`) in `.env`. Nothing else changes: both return the same validated schema.
Claude uses a forced tool call; Gemini uses its JSON response schema. After switching, rerun `python evaluate.py` and re-save the demo cache so reported numbers match the model being shown.

## Desk & team map
Each move records `desk_or_team` when the source states it. The Market Intelligence section shows, for any firm, who joined, left or was promoted on each desk.

## Prompt library
`docs/prompt_library.md` has copy-paste prompts for the Claude app (people moves table, candidate bio, desk map, Boolean search string, second-pass check, SEC 8-K officer changes) for teammates who don't run code.

## Demo mode
"Cached demo" replays a real earlier run saved with the **Save as demo cache** button. The app labels it clearly and makes no API call. This is a fallback if the network or rate limits fail during a presentation.

## Design choices
- **Model is swappable**: every LLM call is inside `extractor.py`, and the model name comes from `LLM_MODEL`.
- **No invented data**: missing fields are null. Article text is treated as data, not instructions.
- **Evidence check in code**, not only in the prompt.
- **Duplicates**: same name, same new firm, same source means skip. Same name from different sources is kept, because two people can share a name.

## Limitations
- Small, hand-collected dataset. The dashboard reflects collected news only, not the market.
- Exact-match scoring is strict. "MD" vs "Managing Director" counts as wrong.
- Free API tier has rate limits, and Google may use free-tier prompts to improve its products. A production version should use a paid or enterprise tier.
- Company-name normalization covers legal suffixes and a hand-maintained alias list, not every variant.

## Next steps
Larger alias table, batch ingestion from newsletters, desk/team mapping, export into the firm's search/CRM system.
