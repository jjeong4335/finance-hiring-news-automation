"""Excel export: sheets, counts from each firm's side, links, empty database. FIXTURE data only."""

import io
import sys
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import database
import exporter

BASE = {"previous_title": None, "location": None, "evidence": "x", "needs_review": False}
ROWS = [
    BASE | {"full_name": "Jane Example", "previous_firm": "Demo Bank", "new_firm": "Sample Capital",
            "new_title": "PM", "desk_or_team": "Credit", "movement_type": "new_hire"},
    BASE | {"full_name": "Tom Test", "previous_firm": None, "new_firm": "Sample Capital",
            "new_title": "MD", "desk_or_team": "Credit", "movement_type": "promotion"},
    BASE | {"full_name": "Ann Fixture", "previous_firm": "Sample Capital", "new_firm": None,
            "new_title": None, "desk_or_team": None, "movement_type": "departure"},
]


def _db(tmp_path):
    conn = database.connect(str(tmp_path / "x.db"))
    database.save_moves(conn, ROWS, "FIXTURE", "https://example.com/news")
    return conn


def test_flows_count_both_sides_of_a_move(tmp_path):
    flows = exporter.firm_flows(database.load_moves(_db(tmp_path)))
    by = {(r.firm, r.full_name): r.direction for r in flows.itertuples()}
    assert by[("Sample Capital", "Jane Example")] == "joined"
    assert by[("Demo Bank", "Jane Example")] == "left"
    assert by[("Sample Capital", "Tom Test")] == "promoted / internal"
    assert by[("Sample Capital", "Ann Fixture")] == "left"
    assert len(flows) == 4


def test_workbook_sheets_and_counts(tmp_path):
    wb = load_workbook(io.BytesIO(exporter.build_workbook(_db(tmp_path))))
    assert wb.sheetnames == ["People Moves", "By Firm", "Desk Map", "Firm Flows", "AI Quality", "Filter Mistakes", "About"]

    by_firm = {row[0]: row for row in wb["By Firm"].iter_rows(min_row=2, values_only=True)}
    header = [c.value for c in wb["By Firm"][1]]
    sample = dict(zip(header, by_firm["Sample Capital"]))
    assert (sample["joined"], sample["left"], sample["promoted / internal"], sample["net (joined - left)"]) == (1, 1, 1, 0)
    assert list(by_firm)[0] == "Sample Capital"          # busiest firm first

    desks = {(r[0], r[1]) for r in wb["Desk Map"].iter_rows(min_row=2, values_only=True)}
    assert ("Sample Capital", "Credit") in desks and ("Sample Capital", exporter.NO_DESK) in desks

    people = wb["People Moves"]
    url_col = [c.value for c in people[1]].index("source_url") + 1
    assert people.cell(row=2, column=url_col).hyperlink.target == "https://example.com/news"
    assert people.freeze_panes == "A2" and people.auto_filter.ref


def test_workbook_with_empty_database(tmp_path):
    wb = load_workbook(io.BytesIO(exporter.build_workbook(database.connect(str(tmp_path / "e.db")))))
    assert wb["People Moves"].max_row == 1 and wb["By Firm"].max_row == 1
    about = {r[0]: r[1] for r in wb["About"].iter_rows(min_row=2, values_only=True)}
    assert about["Records"] == 0


def test_new_desk_is_not_copied_to_the_firm_they_left(tmp_path):
    conn = database.connect(str(tmp_path / "d.db"))
    departure = BASE | {"full_name": "Dee Part", "previous_firm": "Demo Bank", "new_firm": None,
                        "new_title": None, "desk_or_team": "Rates", "movement_type": "departure"}
    database.save_moves(conn, [ROWS[0], departure], "FIXTURE", "https://example.com/n")
    flows = exporter.firm_flows(database.load_moves(conn))
    desk = {(r.firm, r.full_name): r.desk_or_team for r in flows.itertuples()}
    assert desk[("Sample Capital", "Jane Example")] == "Credit"        # her new desk
    assert desk[("Demo Bank", "Jane Example")] == exporter.NO_DESK      # unknown at old firm
    assert desk[("Demo Bank", "Dee Part")] == "Rates"                   # the desk she left
