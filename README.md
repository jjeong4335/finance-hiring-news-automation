# Financial Talent Intelligence

A prototype that collects financial-industry people-move announcements, extracts them into structured records with an LLM (Claude or Gemini), and lets a researcher review, correct and approve them before they reach a searchable database and an Excel export.

**The AI drafts. A person decides.**

## Problem
Executive-search research teams read newsletters and press releases every day and copy people moves (who moved, from where, to where, in what role, on which desk) into spreadsheets by hand. It's slow, and hand-copied data is hard to search or trust.

## What it does
| Step | How |
|---|---|
| 0. Collect | `ingest.py` reads public press-release RSS feeds, keeps headlines that look like **people moves at financial-services firms** (earnings releases, healthcare and advice content excluded), skips the same release seen in another feed, fetches the article text (robots.txt respected, rate-limited) and stores it in a local inbox |
| 1. Extract | The LLM returns every move in a fixed schema (name, firms, titles, desk/team, move type, location, evidence quote). Pydantic validates the output |
| 2. Verify | The LLM also says whether each firm is financial services (stage 2 of the filter). Code checks that each evidence quote actually appears in the article. Rumored, interim, ambiguous or unsupported moves are flagged for review |
| 3. Approve | **Review Queue**: all extracted moves from all articles in one table. Verified rows are pre-checked, flagged rows are not. Edit, tick, and save everything in one click. Nothing is saved without approval |
| 4. Use | SQLite database with firm-name normalization, hiring by firm, a desk & team map per firm, candidate bio drafts, Excel export |
| 5. Measure | `evaluate.py` scores extraction against hand-labeled ground truth |

## Architecture
```mermaid
flowchart TD
    subgraph C["1 · Collect (automatic)"]
        A["📰 News feeds<br/>Hedgeweek · Hunt Scanlon · PR Newswire"] --> B["ingest.py<br/>fetch · robots.txt · dedupe by URL"]
        B --> F{"Rule filter<br/>move verb in headline<br/>+ finance signal"}
        F -- "skipped" --> S1[("Skipped headlines<br/>spot-check by person or AI")]
    end
    subgraph X["2 · Extract (AI)"]
        F -- "kept" --> E["extractor.py<br/>Claude or Gemini"]
        E --> P["schemas.py<br/>structured fields (Pydantic)"]
        P --> V{"Evidence check<br/>quote must be in article"}
    end
    subgraph R["3 · Review (person)"]
        V --> Q["app.py · Review<br/>approve · edit · reject · undo"]
        Q -- "approve" --> D[("database.py · SQLite<br/>+ firm_names.py")]
    end
    subgraph O["4 · Use"]
        D --> O1["Results<br/>net hiring · desk map"]
        D --> O2["📊 Excel export"]
        D --> O3["evaluate.py<br/>AI accuracy"]
        D --> O4["training_data.py<br/>labeled datasets"]
    end
    S1 -. "filter mistakes" .-> F
    Q -. "reviewer decisions" .-> O3

    classDef ai fill:#DCE7F5,stroke:#1F3A5F,color:#0F2440
    classDef human fill:#FFF7E6,stroke:#E8833A,color:#7A4B00
    classDef store fill:#F6F7F9,stroke:#6B7280
    class E,P,V ai
    class Q human
    class D,S1 store
```

| File | Role |
|---|---|
| `app.py` | Streamlit UI: inbox, analyze, review & approve, market intelligence, desk map, export, cached demo mode |
| `extractor.py` | All LLM calls (Claude or Gemini): prompt, structured output, retries, evidence check, bio draft |
| `schemas.py` | Shape of one personnel move (Pydantic) |
| `database.py` | SQLite tables `moves` and `articles`, parameterized SQL, duplicate check |
| `firm_names.py` | Firm-name normalization: legal suffixes + editable alias table `data/firm_aliases.json` |
| `ingest.py` | Automated collection from RSS feeds, optional batch extraction |
| `exporter.py` | Multi-sheet Excel export and the firm-flow logic shared with the desk map |
| `evaluate.py` | Accuracy against hand-labeled ground truth; `--reviews`, `--mistakes`, `--export-training` reports |
| `training_data.py` | Exports people's decisions as labeled datasets for future models |
| `feeds.json` | RSS/Atom feeds to collect from |
| `docs/prompt_library.md` | Copy-paste prompts for the Claude app (no code needed) |

---

## Run it locally (macOS)

Requires Python 3.10+ (`python3 --version`).

### 1. Get the code and install
```bash
git clone https://github.com/jjeong4335/financial-talent-intelligence.git
cd financial-talent-intelligence
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Add your API key
```bash
cp .env.example .env
open -e .env
```
In the editor, set the provider and paste the matching key, then save:
```
LLM_PROVIDER=gemini
GEMINI_API_KEY=...        # from https://aistudio.google.com
ANTHROPIC_API_KEY=...     # from https://console.anthropic.com (for LLM_PROVIDER=claude)
```
`.env` is in `.gitignore` and is never committed.

### 3. Check everything works
```bash
pytest -q                          # offline tests, no API calls
python ingest.py --check           # is each feed in feeds.json reachable?
```

### 4. Collect and extract
```bash
python ingest.py --analyze --limit 5   # fetch up to 5 new people-move articles and extract moves
```
Results wait in the Review Queue for approval.

### 4a. Collect a past period
In the app: **Past period** (next to Fetch & analyze) → pick the dates → **Collect period**. Or in the terminal:
```bash
python ingest.py --since 2026-11-01 --until 2026-12-03
```
Feeds marked `"pageable": true` in `feeds.json` (WordPress-style `?paged=2`, e.g. Hedgeweek, Hunt Scanlon) are read back page by page until posts are older than the start date. The others only expose their latest items, so only those inside the period are used. Undated items are skipped. The same filters, dedupe and AI extraction apply, and results land in the Review Queue. If a site ignores paging (returns the same page again), collection stops.

### 4b. Keep collecting automatically (near real time)
```bash
python ingest.py --watch               # fetch + analyze every 15 minutes, Ctrl+C to stop
python ingest.py --watch --interval 10 # minimum is 5 minutes, to be polite to the feeds
```
Each cycle prints what it found and when the next check is. If a wire briefly resets the connection, the request is retried automatically.

After changing filters, tidy up what was already collected (repeated releases and non-finance articles leave the Review Queue):
```bash
python ingest.py --cleanup
```

Run it in a second terminal tab while the app is open, then refresh the browser to see new rows in the Review Queue.
To run it even when no terminal is open, schedule one run every 15 minutes with cron (`crontab -e`):
```
*/15 * * * * cd ~/financial-talent-intelligence && .venv/bin/python ingest.py --analyze >> data/ingest.log 2>&1
```

### 5. Open the app
```bash
streamlit run app.py
```
It opens at http://localhost:8501. In the sidebar, **Fetch & analyze new articles** runs the whole collection + extraction step from the app.

### Next time
```bash
cd financial-talent-intelligence
source .venv/bin/activate
streamlit run app.py
```

<details>
<summary>Windows (PowerShell)</summary>

```powershell
git clone https://github.com/jjeong4335/financial-talent-intelligence.git
cd financial-talent-intelligence
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env
notepad .env
pytest -q
streamlit run app.py
```
</details>

---

## Switching AI provider
Change one line in `.env`:
```
LLM_PROVIDER=claude      # or gemini
```
Both return the same validated schema. Claude uses a forced tool call and Gemini uses its JSON response schema. Optional `LLM_MODEL=` overrides the default model (`claude-sonnet-5-5` / `gemini-3.5-flash-lite`).

After switching, rerun the evaluation and re-save the demo cache, so reported numbers match the model being shown:
```bash
python evaluate.py
```

## Using the app
Written for researchers, not developers: plain labels and no developer menus.

**Top bar (navy):** switch between **Review** (with the number waiting) and **Results**, how many sources are watched and when they were last checked, **Older articles** (pick a date range), **Check now** (collect + AI read), and ⚙ settings (Live / Demo mode, your name, which AI model is in use).

### Review
- **Filter chips**: All / Needs a look / No flags.
- **Left, the list**: everyone the AI found, ⚠ rows first (tinted). The selected row is highlighted in blue. Click any row to open it.
- **Right, the selected person**: why a row needs a look, the article quote with the firm names and titles the AI picked highlighted, a link to the article, and editable fields. **Approve** and **Reject** apply immediately and move to the next person.
- **Approve N without flags**: one click for every row the checks found nothing wrong with.
- **Undo** reverses your last action. **Recently approved / rejected** lists the last 20, each with Undo. Nothing is deleted, and undoing an approval keeps your edits.
- Below: **Double-check what was skipped** (spot-check the filters) and **Add an article yourself**: paste a link and click **Get text** (title, source and date fill in automatically), or paste the text directly, e.g. from an email newsletter. Sites that block automated access or need a login aren't worked around; the app asks you to paste the text instead.

Shortcuts use Option (⌥), so typing never triggers them. They work while a field is focused, and an approval includes what you just typed.

| Keys | Action |
|---|---|
| ⌥S | Approve |
| ⌥D | Reject |
| ⌥J / ⌥K | Next / previous person |
| ⌥N | Next ⚠️ |
| ⌥Z | Undo |

### Results
A 30 days / 90 days / All period switch, four summary cards (approved moves, firms, senior moves, waiting for review), **Net hiring by firm** (joined minus left), the **Desk map** for a chosen firm (busiest first; joined / left / promoted), "How accurate is the AI?", **Download Excel**, the full list of approved moves, filter mistakes for engineers, and candidate bio drafts built only from approved records.

### Cached demo mode
After a good live run, click **Save as demo example**. Then ⚙ → **Demo** replays that real result, clearly labeled. Use it if the network or API fails during a presentation.

## Evaluation
Two complementary measurements:

**A. From everyday review (no labeling needed).** Every Save/Discard in the Review Queue is logged next to the AI's original output (`review_log` table). The *AI quality from reviews* panel, or:
```bash
python evaluate.py --reviews
```
reports precision (share of AI moves people kept), how often each field was corrected, and whether ⚠️ flags predict discards. It can't see moves the AI never extracted. For that, use the spot-check panel and B.

**B. Against a hand-labeled set (measures recall too).**
1. Label moves by hand in `data/ground_truth.json`, keyed by a sample id from `data/articles.json` or by an inbox article's URL (see the `_example` entry). The model never writes ground truth.
2. Run:
```bash
python evaluate.py            # calls the API for each labeled article
python evaluate.py --cached   # re-scores saved predictions without API calls
```
Reports name recall, extra (unsupported) moves, and per-field accuracy (previous firm, new firm, new title, movement type, and desk/team when labeled). Every mismatch is listed in `data/eval_results.json`.

**Results:** _to be filled in from an actual run (provider, model, sample size, accuracy, failures)._

## Two-stage filter (cheap first, precise second)
1. **Rules** (`ingest.py`, free): keep items whose **headline** has a job-change verb (hires, joins, departs, appoints, promotes, retires...) and, for general newswires, a financial-services signal. Job titles alone ("head of", "partner") don't count, because they appear in almost every finance story. Drop earnings releases, healthcare and advice pieces. This stage favors recall: it's better to let a few extra articles through than to miss real moves.
2. **LLM** (`extractor.py`, paid per call): extracts only people whose job changes (people who are merely quoted or mentioned are excluded) and decides whether each firm is financial services. Articles where every move is outside finance never reach the Review Queue. Mixed articles keep the non-finance rows unticked and flagged.
3. **People** review only the flagged rows.
4. **People spot-check the rejections.** Headlines dropped by the rules are logged (headline and link only) and shown as a random sample. Each one marked **Missed** is fetched into the inbox, and the panel estimates how many real moves the rules drop overall. For articles removed later: The *Filtered out — spot-check* panel lists articles the AI or the rules removed. Mark each one **Correct** or **Restore**. Restored AI results return to the Review Queue (flagged); otherwise the article opens in the Single Article Analyzer for a manual pass. The panel shows each stage's miss rate (e.g. "1/12 wrong"), a direct measure of what the filters lose.

After changing the rules or the prompt, `python ingest.py --reanalyze` re-filters and re-extracts everything still waiting in the queue.

`python ingest.py --check` shows, per feed, which headlines were kept and which were narrowly rejected and why, so the rules can be tuned against real data.

## Data and sources
- Feeds are listed in `feeds.json`. Add any public RSS/Atom feed. Run `python ingest.py --check` after editing.
- Set `"finance_only": true` for finance trade press (e.g. Hedgeweek), where every story is already about the industry. The keyword finance check is then skipped and only the people-move check applies.
- Current sources: Hedgeweek (hedge funds), Hunt Scanlon Media (executive search industry), CIO / ai-cio.com (institutional investors), and PR Newswire personnel and financial-services releases. The GlobeNewswire URL is disabled because it returned earnings releases.
- Collection respects robots.txt, waits between requests, and doesn't go around paywalls or logins.
- Article text is stored only in the local database (`data/talent.db`, not committed).
- `data/articles.json` holds optional hand-picked sources for hard test cases. Entries with empty `text` are skipped.
- `data/firm_aliases.json` maps firm-name variants to one canonical name. Researchers can edit it.
- Test fixtures use obviously fictional names and are marked `FIXTURE`.

## Design choices
- **Provider-agnostic**: every LLM call is inside `extractor.py`.
- **No invented data**: missing fields are null. Article text is treated as data, not instructions.
- **Evidence check in code**, not only in the prompt.
- **Human approval** before anything enters the database, but in bulk: people only need to look closely at flagged rows.
- **News vs background**: articles often mention earlier moves for context ("follows several hires from X during 2025, including A and B"). These are extracted with `is_background` and the `effective_date` the article gives, left unticked and flagged in the Review Queue, and if kept they're stored with their own date rather than the article's publication date. They're useful for mapping a firm's hiring pattern but aren't counted as this week's news by mistake.
- **Duplicates**: same person + same (normalized) new firm + same source = skip. Same name from different sources is kept, because two people can share a name.

## Known limitations
- Small dataset. The dashboard reflects collected news only, not the whole market.
- "Real time" means polling every few minutes. The wires don't push to us. Latency is the poll interval plus the time the wire takes to publish.
- Keyword filtering can miss moves with unusual wording, or let in non-finance releases. Review catches these.
- Exact-match scoring is strict ("MD" vs "Managing Director" counts as wrong).
- Firm normalization covers legal suffixes and a hand-maintained alias list, not every variant.
- Gemini's free tier has rate limits, and free-tier prompts may be used by Google to improve its products. A production setup should use a paid or enterprise tier.

## Checking what was skipped: people or the AI
Under **Double-check what was skipped**, the random sample of rule-skipped headlines can be checked two ways:
- **By a person**: **Correct** or **Missed**. A miss is fetched and read right away, with a note to the AI that a reviewer expects a move. Results land in the review list marked ⚠️.
- **By the AI**: **Ask AI to check these** sends the headlines and feed summaries in one call. Headlines it judges to be real moves are fetched and extracted into the review list, marked "Found by AI check". A person still approves them.

The numbers are kept apart. **Missed by the rules** uses people's verdicts only, since those are the reference. **Real moves found by the AI check** counts the AI's verdicts. **AI agrees with you** compares the two on headlines both checked. High agreement is the evidence for leaving this check to the AI, and low agreement says people should keep doing it.

Restoring an article the AI said had no move works the same way: it's re-read immediately with the reviewer's note, and if the AI still finds nothing it opens under *Add an article yourself* for manual entry.

## Improvement loop: reviewers → engineers
1. Reviewers spot-check what was skipped and mark **Restore** / **Missed** when a filter was wrong. No code needed.
2. Each verdict is stored with the stage that removed the item and the time.
3. Engineers open **Filter mistakes reported by reviewers** in ② Results & export, the **Filter Mistakes** sheet in the Excel file, or run:
   ```bash
   python evaluate.py --mistakes     # writes data/filter_mistakes.csv and a summary by stage and rule
   ```
   For rule-stage mistakes the list shows which rule fired (e.g. "people move, but no finance signal").
4. Fix the rule or the AI instructions, add a regression test with the real case, and re-run `python ingest.py --reanalyze`.

Example: a reviewer restored "Hilco Global … Appointment of Justin Lushing as Managing Director". The rule that fired was "no finance signal", because "financial services" wasn't in the finance keywords. The keyword was added with a test, so the same miss can't recur. Over time these verdicts are also the labels a future classifier would train on.

## Where machine learning fits (and why it isn't here yet)

**Not yet, on purpose.**
- **Too few labels.** Review decisions only started accumulating. A model trained on a few dozen examples has no guarantee of beating the rules.
- **The LLM already does the semantic work.** "Is this a people move? Is the firm in financial services?" is handled by the LLM, and at current volume (a few articles per poll) its cost is negligible.
- **The design already produces training data.** Every Save/Discard in the Review Queue (`review_log`), every spot-check verdict (`articles.audit`, `feed_log.audit`) and every field correction is a label. When there is enough of it, models can be added without changing how people work.

**The data is ready to carry over.** Every stored AI result and every human decision records:
- which **model** and **instructions version** produced the AI output (an 8-character fingerprint of the prompt, so labels from older prompts can be filtered or compared),
- **who** decided (set your name under ⚙ settings) and **when**,
- the AI's original output next to the person's corrected version.

Export it as training data at any time:
```bash
python evaluate.py --export-training     # writes data/training/
```
| File | For | Label |
|---|---|---|
| `headlines.jsonl` | headline classifier (the cheap middle filter) | 1 = finance people move. Includes an unbiased random sample of rule-rejected headlines |
| `articles.jsonl` | article classifier | from approvals, rejections and spot-checks |
| `extractions.jsonl` | evaluating / fine-tuning extraction | people's approved, corrected moves (`gold_moves`) and rejected AI moves |
| `datasheet.md` | documentation | counts, label definitions, known biases |

Only people's decisions become labels; AI verdicts are kept as separate columns for comparison. Undone actions are excluded. The SQLite schema is plain SQL, so moving to PostgreSQL when volume grows is straightforward.

**Where a model would add value, in priority order:**

| # | Use | What it does | When it pays off |
|---|---|---|---|
| 1 | **Entity resolution** | Decide whether "John A. Smith (Citadel)" and "John Smith (Citadel, London)" are the same person, so one person's moves link into one career timeline | Soon. Today duplicates need an exact name + firm match |
| 2 | **Queue prioritization** | Rank moves consultants care about most (e.g. senior PMs at hedge funds) at the top, learned from review behavior | Once a few hundred reviews exist |
| 3 | **Middle filter** | A small embedding classifier (e.g. MiniLM embeddings + logistic regression) between the rules and the LLM. It outputs a probability; only clear negatives (very low probability) are dropped, so recall is protected and LLM calls fall | At thousands of articles a day, when LLM cost or latency matters |

On (3): a fixed cosine-similarity check against a "people move" example is a boundary chosen by hand. A classifier learns the boundary from labeled examples, including hard negatives like "Performance coaches harder to hire than PMs". Its labels come only from articles that passed the rules, so it belongs **after** the rules, not in place of them.

**Out of scope by design:** predicting who is likely to move, or scoring candidates. These are inferences about individuals with fairness and privacy implications, and hiring judgments stay with people.

## Next steps
Export approved records in the firm's CRM import format (e.g. Invenias), larger alias table, newsletter email ingestion, SEC 8-K Item 5.02 ingestion, team-level org charts over time, and the ML steps above as labels accumulate.
