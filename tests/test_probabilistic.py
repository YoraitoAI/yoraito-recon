"""Tests for the optional probabilistic (Splink) pass and the duplicate finder."""

import csv
import io
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

from yoraito_recon import probabilistic as P
from yoraito_recon import workflow
from yoraito_recon.matching import run_matching_nway
from yoraito_recon.models import MatchType, Transaction
from yoraito_recon.storage import ReconStore
from test_web import client, seed

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "benchmarks"))
import synthetic  # noqa: E402

needs_splink = pytest.mark.skipif(not P.is_installed(), reason="Splink not installed")


def write_csv(path: Path, txns: list[Transaction]) -> Path:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["Date", "Reference", "Vendor", "Description", "Amount"])
        for t in txns:
            w.writerow([t.date, t.reference, t.vendor, t.description, t.amount])
    return path


# -- configuration & fallbacks ---------------------------------------------

def test_engine_status_shape():
    s = workflow.engine_status()
    assert set(s) == {"installed", "version", "min_records", "install_hint"}
    assert (s["install_hint"] is None) == s["installed"]


def test_unknown_engine_and_bad_probability_are_clear_errors(tmp_path, gl_file, bank_file):
    with ReconStore(str(tmp_path / "e.duckdb")) as store:
        workflow.ingest_file(store, gl_file, "gl", "GL")
        workflow.ingest_file(store, bank_file, "bank", "Bank")
        with pytest.raises(workflow.ReconError, match="Unknown engine"):
            workflow.run_reconciliation(store, engine="magic")
        with pytest.raises(workflow.ReconError, match="probability"):
            workflow.run_reconciliation(store, engine="probabilistic", min_probability=1.5)


def test_tiny_data_falls_back_to_rules_with_an_explanation(tmp_path, gl_file, bank_file):
    with ReconStore(str(tmp_path / "t.duckdb")) as store:
        workflow.ingest_file(store, gl_file, "gl", "GL")
        workflow.ingest_file(store, bank_file, "bank", "Bank")
        rules = workflow.run_reconciliation(store)
        prob = workflow.run_reconciliation(store, engine="probabilistic")
    assert prob["summary"]["match_groups"] == rules["summary"]["match_groups"]
    assert prob["summary"]["params"]["engine"] == "probabilistic"
    assert any("skipped" in n and ("too little data" in n or "not installed" in n) for n in prob["summary"]["notes"])
    assert rules["summary"]["notes"] == []


def test_missing_splink_is_not_fatal(monkeypatch, tmp_path, gl_file, bank_file):
    monkeypatch.setattr(P, "is_installed", lambda: False)
    with ReconStore(str(tmp_path / "m.duckdb")) as store:
        workflow.ingest_file(store, gl_file, "gl", "GL")
        workflow.ingest_file(store, bank_file, "bank", "Bank")
        r = workflow.run_reconciliation(store, engine="probabilistic")
    assert r["summary"]["match_rate"] > 0
    assert any("not installed" in n for n in r["summary"]["notes"])


# -- the Splink pass --------------------------------------------------------

@needs_splink
def test_splink_pass_rescues_matches_the_rules_miss_without_overriding_them():
    gl, bank, truth = synthetic.make(200, 2)
    notes: list[str] = []
    rules, _ = run_matching_nway([gl, bank])
    prob, _ = run_matching_nway([gl, bank], engine="probabilistic", notes=notes)

    rule_sets = {frozenset(g.transaction_ids) for g in rules}
    prob_sets = {frozenset(g.transaction_ids) for g in prob}
    assert rule_sets - {frozenset(g.transaction_ids) for g in rules if g.match_type in (MatchType.PARTIAL, MatchType.COMBINATION)} <= prob_sets

    extra = [g for g in prob if g.match_type == MatchType.PROBABILISTIC]
    assert extra, notes
    for g in extra:
        assert g.confidence >= 0.7 and len(g.members) == 2 and g.match_criteria["probabilistic"] is True
        assert g.match_criteria["evidence"]                      # says which fields drove the decision
        pair = tuple(sorted(g.transaction_ids, key=lambda x: x[0] == "b"))
        assert pair in truth                                     # and it was right
    ids = [i for g in prob for i in g.transaction_ids]
    assert len(ids) == len(set(ids))                             # nothing is matched twice
    assert any("matched" in n and "more group" in n for n in notes)


@needs_splink
def test_splink_pass_is_deterministic():
    gl, bank, _ = synthetic.make(120, 11)
    first = {frozenset(g.transaction_ids) for g in run_matching_nway([gl, bank], engine="probabilistic")[0]}
    second = {frozenset(g.transaction_ids) for g in run_matching_nway([gl, bank], engine="probabilistic")[0]}
    assert first == second


@needs_splink
def test_probabilistic_end_to_end_history_and_excel(tmp_path):
    gl, bank, _ = synthetic.make(150, 5)
    with ReconStore(str(tmp_path / "p.duckdb")) as store:
        workflow.ingest_file(store, write_csv(tmp_path / "gl.csv", gl), "gl", "GL")
        workflow.ingest_file(store, write_csv(tmp_path / "bank.csv", bank), "bank", "Bank")
        rules = workflow.run_reconciliation(store, name="rules")
        prob = workflow.run_reconciliation(store, name="prob", engine="probabilistic")
        assert prob["summary"]["matched_transactions"] >= rules["summary"]["matched_transactions"]
        by_type = prob["summary"]["groups_by_type"]
        assert by_type.get("probabilistic", 0) > 0
        h = {x["name"]: x for x in workflow.list_history(store)}
        assert h["prob"]["params"]["engine"] == "probabilistic" and h["rules"]["params"]["engine"] == "rules"
        _, data = workflow.build_excel(store)
    wb = load_workbook(io.BytesIO(data))
    rows = list(wb["Full matches"].iter_rows(values_only=True))
    assert rows[0][-1] == "Evidence (match weights)"
    assert any(r[1] == "Probabilistic (Splink)" and r[-1] for r in rows[1:])
    summary = {r[0]: r[1] for r in wb["Summary"].iter_rows(values_only=True) if r[0]}
    assert summary["Matching engine"].startswith("Rules + probabilistic")


# -- duplicates -------------------------------------------------------------

def t(id, date, amount, ref="", vendor="", desc=""):
    return Transaction(id=id, source_id="s", date=date, amount=amount, reference=ref, vendor=vendor, description=desc)


def test_rule_based_duplicates_on_small_sources():
    txns = [t("a", "2026-01-01", 100.0, "INV-1", "Acme"), t("b", "2026-01-02", 100.0, "INV-1", "Acme"),
            t("c", "2026-01-01", 100.0, "INV-2", "Globex"), t("d", "2026-03-01", 100.0, "INV-1", "Acme")]
    found = P.find_possible_duplicates(txns)
    assert [(d["a"].id, d["b"].id, d["method"]) for d in found] == [("a", "b", "rule")]


@needs_splink
def test_splink_duplicates_catch_a_typo_in_the_reference():
    gl, _, _ = synthetic.make(80, 21)
    victim = gl[10]
    dup = Transaction(id="dup", source_id=victim.source_id, date=victim.date, amount=victim.amount,
                      reference=P._normalize_ref(victim.reference)[:-1] + "x", vendor=victim.vendor,
                      description=victim.description)
    found = P.find_possible_duplicates(gl + [dup])
    pairs = {frozenset((d["a"].id, d["b"].id)) for d in found}
    assert frozenset((victim.id, "dup")) in pairs
    assert all(d["method"] == "splink" for d in found)
    assert len(found) <= 6                                      # and it does not flag half the file


def test_workflow_duplicates_and_web(tmp_path):
    seed()
    r = client.get("/api/duplicates")
    assert r.status_code == 200 and r.json()["duplicates"] == [] and "installed" in r.json()["engine"]
    assert client.get("/api/duplicates?min_probability=2").status_code == 400
    assert "installed" in client.get("/api/engine").json()
    m = client.post("/api/match", data={"engine": "probabilistic", "min_probability": "0.8"}).json()
    assert m["summary"]["params"]["engine"] == "probabilistic" and m["summary"]["params"]["min_probability"] == 0.8
    assert m["summary"]["notes"]
    assert client.post("/api/match", data={"engine": "nope"}).status_code == 400


def test_duplicates_in_a_loaded_source(tmp_path):
    f = tmp_path / "dups.csv"
    f.write_text("Date,Reference,Vendor,Amount\n2026-01-01,INV-1,Acme,50.00\n2026-01-01,INV-1,Acme,50.00\n"
                 "2026-01-02,INV-2,Globex,75.00\n")
    g = tmp_path / "other.csv"
    g.write_text("Date,Reference,Vendor,Amount\n2026-01-01,INV-9,Zed,10.00\n")
    with ReconStore(str(tmp_path / "d.duckdb")) as store:
        workflow.ingest_file(store, f, "gl", "GL")
        workflow.ingest_file(store, g, "bank", "Bank")
        out = workflow.find_duplicates(store)
    assert len(out["duplicates"]) == 1 and out["duplicates"][0]["source_name"] == "GL"
