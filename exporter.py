"""Excel export for researchers: one workbook, several ready-to-use sheets.

Sheets:
  People Moves  every approved record (filterable, source links clickable)
  By Firm       per firm: joined, left, promoted / internal, retired, net
  Desk Map      per firm and desk/team: the same counts, one row per desk
  Firm Flows    the people behind those counts, seen from each firm's side
  AI Quality    precision and field correction rates from reviews, filter miss rates
  Filter Mistakes  articles people said the filters wrongly removed, with the rule that fired
  About         what the data is and isn't
"""

import io
from datetime import datetime, timezone

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import database

NAVY = "1F3A5F"
NO_DESK = "(desk not stated)"

DIRECTION_LABELS = {
    "new_hire": "joined",
    "promotion": "promoted / internal",
    "internal_move": "promoted / internal",
    "retirement": "retired",
    "departure": "left",
    "other": "other",
}
DIRECTION_ORDER = ["joined", "left", "promoted / internal", "retired", "other"]


def firm_flows(moves: pd.DataFrame) -> pd.DataFrame:
    """One row per (firm, move) seen from that firm's side.
    A hire from A to B appears twice: 'joined' at B and 'left' at A."""
    if moves.empty:
        return pd.DataFrame(columns=["firm", "desk_or_team", "direction", "full_name", "title",
                                     "other_firm", "effective_date", "publication_date", "source_url"])
    inside = moves[moves["new_firm"].notna()].copy()
    inside["firm"] = inside["new_firm"]
    inside["direction"] = inside["movement_type"].map(DIRECTION_LABELS).fillna("other")
    inside["title"] = inside["new_title"]
    inside["other_firm"] = inside["previous_firm"].where(inside["previous_firm"] != inside["new_firm"])

    outside = moves[moves["previous_firm"].notna() & (moves["previous_firm"] != moves["new_firm"])].copy()
    outside["firm"] = outside["previous_firm"]
    outside["direction"] = outside["movement_type"].map({"retirement": "retired"}).fillna("left")
    outside["title"] = outside["previous_title"]
    outside["other_firm"] = outside["new_firm"]
    # desk_or_team describes the role the article announces. For a hire that's the NEW firm's desk,
    # so we don't know the person's desk at the firm they left. Keep it only for pure departures.
    outside["desk_or_team"] = outside["desk_or_team"].where(outside["new_firm"].isna())

    flows = pd.concat([inside, outside], ignore_index=True)
    flows["desk_or_team"] = flows["desk_or_team"].fillna(NO_DESK)
    return flows[["firm", "desk_or_team", "direction", "full_name", "title", "other_firm",
                  "effective_date", "publication_date", "source_url"]].sort_values(["firm", "desk_or_team", "direction"])


def _count_table(flows: pd.DataFrame, index: list[str]) -> pd.DataFrame:
    if flows.empty:
        return pd.DataFrame(columns=index + DIRECTION_ORDER + ["net (joined - left)"])
    table = flows.pivot_table(index=index, columns="direction", values="full_name",
                              aggfunc="count", fill_value=0)
    table = table.reindex(columns=DIRECTION_ORDER, fill_value=0)
    table["net (joined - left)"] = table["joined"] - table["left"]
    table = table.reset_index()
    total = table[DIRECTION_ORDER].sum(axis=1)
    return table.assign(_total=total).sort_values(["_total"] + index, ascending=[False] + [True] * len(index)) \
                .drop(columns="_total")


def _quality_table(conn) -> pd.DataFrame:
    m = database.review_metrics(conn)
    audit = database.audit_stats(conn)
    rows = [
        ("Review Queue", "Moves reviewed", m["reviewed"]),
        ("Review Queue", "Kept", m["saved"]),
        ("Review Queue", "Discarded", m["discarded"]),
        ("Review Queue", "Precision (kept / reviewed)", m["precision"]),
        ("Review Queue", "Kept with no edits", m["saved_without_any_edit"]),
        ("Review Queue", "Flagged rows discarded", m["flagged"]["discard_rate"]),
        ("Review Queue", "Unflagged rows discarded", m["unflagged"]["discard_rate"]),
    ]
    rows += [("Field correction rate (kept rows)", field, rate) for field, rate in m["field_correction_rate"].items()]
    for stage, counts in audit.items():
        label = database.REJECTION_LABELS[stage]
        rows.append(("Filter spot-check", f"{label}: checked", counts["checked"]))
        rows.append(("Filter spot-check", f"{label}: wrongly rejected", counts["restored"]))
    rf = database.rule_filter_stats(conn)
    rows += [
        ("Rule filter spot-check", "Headlines dropped by rules", rf["rejected_total"]),
        ("Rule filter spot-check", "Dropped headlines checked", rf["checked"]),
        ("Rule filter spot-check", "Checked that were real moves (miss rate)", rf["miss_rate"]),
        ("Rule filter spot-check", "Estimated real moves dropped", rf["estimated_missed"]),
    ]
    return pd.DataFrame(rows, columns=["area", "metric", "value"])


MISTAKE_COLUMNS = ["reported_at", "stage", "rule_reason", "title", "people_found", "source", "published", "link"]


def mistakes_table(conn) -> pd.DataFrame:
    """Articles/headlines people marked as wrongly filtered (see database.filter_mistakes)."""
    import ingest
    rows = ingest.annotate_mistakes(database.filter_mistakes(conn))
    table = pd.DataFrame(rows, columns=list(rows[0]) if rows else MISTAKE_COLUMNS).reindex(columns=MISTAKE_COLUMNS)
    table["reported_at"] = table["reported_at"].map(
        lambda v: f"{v[:10]} {v[11:16]} UTC" if isinstance(v, str) and len(v) >= 16 else v)
    return table


def _style(ws, link_column=None, percent_rows=None):
    header = ws[1]
    for cell in header:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor=NAVY)
        cell.alignment = Alignment(vertical="center")
    ws.freeze_panes = "A2"
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions
    for i, column in enumerate(ws.columns, 1):
        longest = max((len(str(c.value)) for c in column if c.value is not None), default=8)
        ws.column_dimensions[get_column_letter(i)].width = min(max(longest + 2, 10), 60)
    if link_column:
        col = next((c.column for c in header if c.value == link_column), None)
        if col:
            for row in ws.iter_rows(min_row=2, min_col=col, max_col=col):
                cell = row[0]
                if isinstance(cell.value, str) and cell.value.startswith("http"):
                    cell.hyperlink = cell.value
                    cell.font = Font(color="0563C1", underline="single")


def build_workbook(conn) -> bytes:
    moves = database.load_moves(conn)
    flows = firm_flows(moves)
    people = moves.drop(columns=["id"], errors="ignore")
    by_firm = _count_table(flows, ["firm"])
    desk_map = _count_table(flows, ["firm", "desk_or_team"])
    quality = _quality_table(conn)
    mistakes = mistakes_table(conn)
    about = pd.DataFrame({"item": [
        "Generated (UTC)", "Records", "Firms", "Source",
        "Coverage", "Quality",
    ], "detail": [
        datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        len(moves),
        by_firm["firm"].nunique() if len(by_firm) else 0,
        "Public press releases and trade-press RSS feeds; every record links to its source.",
        "Reflects collected news only, not the whole market.",
        "Each record was extracted by an LLM and approved by a person. See the AI Quality sheet.",
    ]})

    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        people.to_excel(writer, sheet_name="People Moves", index=False)
        by_firm.to_excel(writer, sheet_name="By Firm", index=False)
        desk_map.to_excel(writer, sheet_name="Desk Map", index=False)
        flows.to_excel(writer, sheet_name="Firm Flows", index=False)
        quality.to_excel(writer, sheet_name="AI Quality", index=False)
        mistakes.to_excel(writer, sheet_name="Filter Mistakes", index=False)
        about.to_excel(writer, sheet_name="About", index=False)

        _style(writer.sheets["People Moves"], link_column="source_url")
        _style(writer.sheets["By Firm"])
        _style(writer.sheets["Desk Map"])
        _style(writer.sheets["Firm Flows"], link_column="source_url")
        _style(writer.sheets["AI Quality"])
        _style(writer.sheets["Filter Mistakes"], link_column="link")
        _style(writer.sheets["About"])
        ws = writer.sheets["AI Quality"]
        for row in ws.iter_rows(min_row=2):
            metric, value = row[1].value or "", row[2]
            if isinstance(value.value, float) and ("rate" in metric.lower() or "precision" in metric.lower()
                                                   or "no edits" in metric or "discarded" in metric.lower()
                                                   or row[0].value.startswith("Field")):
                value.number_format = "0%"
    return buffer.getvalue()
