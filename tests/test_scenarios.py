"""The sample scenarios in samples/scenarios are documented in samples/scenarios/README.md;
this pins the documented numbers so the data and the docs cannot drift apart."""

from pathlib import Path

import pytest

from yoraito_recon import workflow
from yoraito_recon.storage import ReconStore

ROOT = Path(__file__).resolve().parent.parent / "samples" / "scenarios"
TYPES = {"gl.csv": "gl", "bank.csv": "bank", "subledger.csv": "subledger", "bookings.csv": "gl", "razorpay.csv": "processor"}

# folder -> (ignore_sign, groups by type, matched, total, open exceptions, exception types)
EXPECTED = {
    "1-full-match": (False, {"exact": 6}, 12, 12, 0, {}),
    "2-partial": (False, {"partial": 2}, 8, 8, 0, {}),
    "3-fuzzy": (False, {"fuzzy": 4}, 8, 10, 2, {"vendor_mismatch": 2}),
    "4-mixed-all-types": (False, {"exact": 2, "fuzzy": 1, "partial": 2}, 13, 19, 6,
                          {"date_mismatch": 2, "amount_mismatch": 2, "unmatched": 2}),
    "5-many-to-many": (False, {"combination": 1}, 4, 4, 0, {}),
    "6-three-way": (False, {"exact": 4}, 10, 11, 1, {"unmatched": 1}),
    "7-opposite-signs": (False, {}, 0, 6, 6, {"unmatched": 6}),
    # not one-to-one at all: the real reconciliation is the Totals tab (see tests/test_totals.py)
    "8-razorpay-three-way": (False, {"partial": 2}, 6, 30, 0, {}),   # 3 bank withdrawals out of scope; totals explain the rest
}


def run(folder: str, tmp_path, ignore_sign: bool) -> dict:
    with ReconStore(str(tmp_path / f"{folder}-{ignore_sign}.duckdb")) as store:
        for name, kind in TYPES.items():
            f = ROOT / folder / name
            if f.exists():
                workflow.ingest_file(store, f, kind, name.split(".")[0])
        return workflow.run_reconciliation(store, ignore_sign=ignore_sign)


@pytest.mark.parametrize("folder", sorted(EXPECTED))
def test_scenario_matches_documented_results(folder, tmp_path):
    ignore_sign, by_type, matched, total, open_exc, exc_types = EXPECTED[folder]
    r = run(folder, tmp_path, ignore_sign)
    s = r["summary"]
    assert s["groups_by_type"] == by_type
    assert (s["matched_transactions"], s["total_transactions"], s["open_exceptions"]) == (matched, total, open_exc)
    counted: dict[str, int] = {}
    for e in r["exceptions"]:
        counted[e["type"]] = counted.get(e["type"], 0) + 1
    assert counted == exc_types


def test_opposite_signs_match_only_when_the_option_is_on(tmp_path):
    s = run("7-opposite-signs", tmp_path, True)["summary"]
    assert s["groups_by_type"] == {"exact": 3} and s["match_rate"] == 100.0


def test_every_scenario_folder_is_covered():
    assert {p.name for p in ROOT.iterdir() if p.is_dir()} == set(EXPECTED)


def test_date_tolerance_15_lets_the_late_payment_match(tmp_path):
    with ReconStore(str(tmp_path / "tol.duckdb")) as store:
        workflow.ingest_file(store, ROOT / "4-mixed-all-types" / "gl.csv", "gl", "gl")
        workflow.ingest_file(store, ROOT / "4-mixed-all-types" / "bank.csv", "bank", "bank")
        s = workflow.run_reconciliation(store, date_tolerance_days=15)["summary"]
    assert s["match_groups"] == 6 and s["matched_transactions"] == 15
