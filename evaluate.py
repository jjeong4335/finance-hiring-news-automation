"""Compare AI extraction against hand-labeled ground truth.

Usage:
    python evaluate.py            # calls the API for each labeled article
    python evaluate.py --cached   # re-scores the last saved predictions (no API calls)

Ground truth (data/ground_truth.json) must be labeled by a human.
Keys are either a sample id from data/articles.json or the URL of an article
collected by ingest.py.
Keys starting with "_" are ignored (used for the format example).
"""

import argparse
import json
import re
import time
from pathlib import Path

ARTICLES_PATH = Path("data/articles.json")
TRUTH_PATH = Path("data/ground_truth.json")
PRED_PATH = Path("data/predictions.json")
RESULTS_PATH = Path("data/eval_results.json")

FIELDS = ["previous_firm", "new_firm", "new_title", "movement_type", "desk_or_team"]
OPTIONAL_FIELDS = {"desk_or_team"}  # scored only when the human label includes it


def norm(value) -> str:
    """Lowercase, drop punctuation and extra spaces. None -> ''."""
    if value is None:
        return ""
    value = re.sub(r"[^\w\s]", " ", str(value).lower())
    return re.sub(r"\s+", " ", value).strip()


def score(truth: dict, predictions: dict) -> dict:
    """truth / predictions: {article_id: [move dicts]}."""
    true_people = found_people = extra_people = 0
    field_correct = {f: 0 for f in FIELDS}
    field_total = {f: 0 for f in FIELDS}
    errors = []

    for article_id, true_moves in truth.items():
        pred_moves = predictions.get(article_id, [])
        pred_by_name = {norm(m["full_name"]): m for m in pred_moves}
        true_names = {norm(m["full_name"]) for m in true_moves}

        for t in true_moves:
            true_people += 1
            p = pred_by_name.get(norm(t["full_name"]))
            if p is None:
                errors.append({"article": article_id, "person": t["full_name"], "error": "missed"})
                continue
            found_people += 1
            for f in FIELDS:
                if f in OPTIONAL_FIELDS and f not in t:
                    continue
                field_total[f] += 1
                if norm(t.get(f)) == norm(p.get(f)):
                    field_correct[f] += 1
                else:
                    errors.append({"article": article_id, "person": t["full_name"], "field": f,
                                   "expected": t.get(f), "got": p.get(f)})

        for name, p in pred_by_name.items():
            if name not in true_names:
                extra_people += 1
                errors.append({"article": article_id, "person": p["full_name"], "error": "extra (not in truth)"})

    return {
        "articles": len(truth),
        "true_moves": true_people,
        "name_recall": round(found_people / true_people, 3) if true_people else None,
        "extra_moves": extra_people,
        "field_accuracy": {f: round(field_correct[f] / field_total[f], 3) if field_total[f] else None
                           for f in FIELDS},
        "errors": errors,
    }


def run_predictions(article_ids: list[str]) -> dict:
    from extractor import extract_moves  # imported here so --cached needs no API key

    # ground-truth keys can be a sample id from articles.json or the URL of an ingested article
    articles = {a["id"]: a for a in json.loads(ARTICLES_PATH.read_text(encoding="utf-8"))}
    import database
    conn = database.connect()
    for a in database.list_articles(conn, statuses=("new", "extracted", "approved", "skipped", "error")):
        articles[a["url"]] = a
    predictions, timing = {}, {}
    for aid in article_ids:
        if not articles.get(aid, {}).get("text", "").strip():
            print(f"{aid}: skipped (no article text yet)")
            continue
        out = extract_moves(articles[aid]["text"])
        predictions[aid] = [m.model_dump() for m in out.moves]
        timing[aid] = {"seconds": out.seconds, "input_tokens": out.input_tokens, "output_tokens": out.output_tokens}
        print(f"{aid}: {len(out.moves)} move(s) in {out.seconds}s")
        time.sleep(4)  # stay under free-tier per-minute limits
    PRED_PATH.write_text(json.dumps({"predictions": predictions, "timing": timing}, indent=2), encoding="utf-8")
    return predictions


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cached", action="store_true", help="re-score saved predictions without API calls")
    parser.add_argument("--export-training", action="store_true",
                        help="write people's decisions as training data to data/training/")
    parser.add_argument("--mistakes", action="store_true",
                        help="export the articles reviewers said the filters got wrong (data/filter_mistakes.csv)")
    parser.add_argument("--reviews", action="store_true",
                        help="report AI quality from Review Queue decisions (no labeling needed)")
    args = parser.parse_args()

    if args.export_training:
        import database
        import training_data
        res = training_data.export(database.connect())
        print(f"Wrote {res['headlines']} headline, {res['articles']} article and {res['extractions']} extraction "
              f"examples to {res['dir']}/ (see datasheet.md)")
        return

    if args.mistakes:
        import database
        import exporter
        table = exporter.mistakes_table(database.connect())
        out = Path("data/filter_mistakes.csv")
        table.to_csv(out, index=False)
        print(f"{len(table)} filter mistake(s) reported by reviewers -> {out}")
        if len(table):
            print(table.groupby(["stage", "rule_reason"], dropna=False).size().to_string())
        return

    if args.reviews:
        import database
        m = database.review_metrics(database.connect())
        print(f"Reviewed {m['reviewed']} moves: {m['saved']} kept, {m['discarded']} discarded")
        print(f"Precision (kept / reviewed): {m['precision']}")
        print(f"Kept with no edits:          {m['saved_without_any_edit']}")
        print(f"Flagged rows discarded:      {m['flagged']['discard_rate']} (of {m['flagged']['count']})")
        print(f"Unflagged rows discarded:    {m['unflagged']['discard_rate']} (of {m['unflagged']['count']})")
        print("Field correction rate on kept rows:")
        for f, v in m["field_correction_rate"].items():
            print(f"  {f:15s} {v}")
        return

    truth = {k: v for k, v in json.loads(TRUTH_PATH.read_text(encoding="utf-8")).items() if not k.startswith("_")}
    if not truth:
        print("data/ground_truth.json has no labeled articles yet. Label some by hand first.")
        return

    if args.cached:
        predictions = json.loads(PRED_PATH.read_text(encoding="utf-8"))["predictions"]
    else:
        predictions = run_predictions(list(truth.keys()))

    results = score(truth, predictions)
    RESULTS_PATH.write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"\nArticles: {results['articles']}  |  True moves: {results['true_moves']}")
    print(f"Name recall: {results['name_recall']}  |  Extra moves: {results['extra_moves']}")
    for f, acc in results["field_accuracy"].items():
        print(f"  {f:15s} {acc}")
    print(f"\n{len(results['errors'])} error(s) saved to {RESULTS_PATH}")


if __name__ == "__main__":
    main()
