"""Tests for the command-line interface."""

import json

from yoraito_recon.cli import main


def run(capsys, *argv):
    code = main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_ingest_match_exceptions_resolve_report(capsys, gl_file, bank_file, tmp_path):
    db = str(tmp_path / "cli.duckdb")
    code, out, _ = run(capsys, "ingest", str(gl_file), "--type", "gl", "--source-name", "GL", "--db", db)
    assert code == 0 and "Ingested 3 transactions" in out and "'GL'" in out
    run(capsys, "ingest", str(bank_file), "--type", "bank", "--source-name", "Bank", "--db", db)

    code, out, _ = run(capsys, "sources", "--db", db)
    assert code == 0 and "GL (gl, 3 records)" in out and "Bank (bank, 3 records)" in out

    code, out, _ = run(capsys, "match", "--db", db)
    assert code == 0 and "Match groups: 2" in out and "Matched transactions: 4/6" in out and "66.7%" in out

    code, out, _ = run(capsys, "exceptions", "--status", "open", "--db", db)
    assert "Exceptions (2)" in out
    exc_id = next(line.split()[0] for line in out.splitlines() if line.strip().startswith("exc_"))

    code, out, _ = run(capsys, "resolve", exc_id, "--note", "ok", "--db", db)
    assert code == 0 and f"{exc_id} -> resolved" in out
    code, out, _ = run(capsys, "exceptions", "--status", "open", "--db", db)
    assert "Exceptions (1)" in out

    code, out, _ = run(capsys, "summary", "--db", db)
    assert "open: 1" in out

    report = tmp_path / "report.txt"
    code, out, _ = run(capsys, "report", "--out", str(report), "--db", db)
    assert "RECONCILIATION REPORT" in report.read_text(encoding="utf-8")

    code, out, _ = run(capsys, "evidence", "--out", str(tmp_path / "ev"), "--db", db)
    assert (tmp_path / "ev.zip").exists()

    code, out, _ = run(capsys, "explain", exc_id, "--db", db)
    assert "No AI available" in out


def test_match_without_sources_is_a_clean_error(capsys, tmp_path):
    code, out, err = run(capsys, "match", "--db", str(tmp_path / "empty.duckdb"))
    assert code == 1 and "at least 2" in err


def test_reset_requires_yes(capsys, gl_file, tmp_path):
    db = str(tmp_path / "r.duckdb")
    run(capsys, "ingest", str(gl_file), "--db", db)
    code, out, _ = run(capsys, "reset", "--db", db)
    assert code == 1 and "--yes" in out
    assert "GL" in run(capsys, "sources", "--db", db)[1] or "gl" in run(capsys, "sources", "--db", db)[1]
    code, out, _ = run(capsys, "reset", "--yes", "--db", db)
    assert code == 0 and "No sources" in run(capsys, "sources", "--db", db)[1]


def test_detect_columns_command(capsys, bank_file):
    code, out, _ = run(capsys, "detect-columns", str(bank_file))
    assert code == 0 and "date: Transaction Date" in out and "amount: Amount" in out


def test_coa_suggest_command(capsys, tmp_path):
    a, b = tmp_path / "a.csv", tmp_path / "b.csv"
    a.write_text("Account\n1000 - Cash\n2000 - Accounts Payable\n")
    b.write_text("Account\n1000 Cash at bank\nAccounts payable\n")
    code, out, _ = run(capsys, "coa-suggest", str(a), str(b))
    assert code == 0 and "COA Mapping Suggestions (2)" in out and "1000 - Cash -> 1000 Cash at bank" in out


def test_ingest_bad_file_is_a_clean_error(capsys, tmp_path):
    bad = tmp_path / "x.txt"; bad.write_text("hi")
    code, out, err = run(capsys, "ingest", str(bad), "--db", str(tmp_path / "d.duckdb"))
    assert code == 1 and "Unsupported" in err


def test_no_command_prints_help(capsys):
    code, out, _ = run(capsys)
    assert code == 0 and "usage:" in out
