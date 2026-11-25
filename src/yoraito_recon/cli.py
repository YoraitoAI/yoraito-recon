"""CLI for yoraito-recon."""

from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path

from . import workflow
from .parser import detect_columns, parse_file
from .storage import ReconStore


def _fmt_txn(t: dict) -> str:
    amount = f"{t['amount']:,.2f}" if t.get("amount") is not None else "?"
    return f"{t.get('source_name')}: {t.get('date') or '?'} {amount} {t.get('reference') or ''} {t.get('vendor') or ''}".rstrip()


def _read_headers(path: Path) -> list[str]:
    """Headers of the real table (skipping any preamble), found by the header detector."""
    from .parser import read_table
    try:
        return read_table(path)[0]
    except (ValueError, ImportError, OSError) as e:
        raise workflow.ReconError(str(e))


def _read_accounts(path: str) -> list[str]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        rows = [row[0].strip() for row in csv.reader(f) if row and row[0].strip()]
    if rows and not any(ch.isdigit() for ch in rows[0]) and any(w in rows[0].lower() for w in ("account", "name", "code")):
        rows = rows[1:]  # looks like a header row
    return rows


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--db", default=None, help="Database path (default: $YORAITO_DB_PATH or ~/.yoraito-recon/data.duckdb)")

    parser = argparse.ArgumentParser(prog="yoraito-recon", description="Account reconciliation engine")
    sub = parser.add_subparsers(dest="cmd")

    ing = sub.add_parser("ingest", parents=[common], help="Import a source file")
    ing.add_argument("file", help="CSV, Excel (.xlsx/.xls), or text-based PDF file")
    ing.add_argument("--type", default="gl", choices=["gl", "bank", "subledger", "processor"])
    ing.add_argument("--source-name", default=None)

    ingm = sub.add_parser("ingest-multi", parents=[common], help="Import multiple source files at once")
    ingm.add_argument("files", nargs="+")
    ingm.add_argument("--types", nargs="+", default=None, help="Source types (one per file)")
    ingm.add_argument("--names", nargs="+", default=None, help="Source names (one per file)")

    sub.add_parser("sources", parents=[common], help="List imported sources")

    dc = sub.add_parser("detect-columns", help="Auto-detect column mapping")
    dc.add_argument("file", help="CSV or Excel file")

    pv = sub.add_parser("preview", help="Show how a file would be read (header row, columns, sample rows)")
    pv.add_argument("file")
    pv.add_argument("--type", default="gl", choices=["gl", "bank", "subledger", "processor"])

    mt = sub.add_parser("match", parents=[common], help="Run matching engine across all sources")
    mt.add_argument("--amount-tolerance", type=float, default=0.01)
    mt.add_argument("--date-tolerance", type=int, default=3)
    mt.add_argument("--vendor-threshold", type=float, default=0.8)
    mt.add_argument("--ignore-sign", action="store_true", help="Compare absolute amounts (a debit can match a credit)")
    mt.add_argument("--name", default="", help="Name for this reconciliation in the history")
    mt.add_argument("--engine", default="rules", choices=["rules", "probabilistic"],
                    help="'probabilistic' adds a Splink pass after the rules (pip install \"yoraito-recon[probabilistic]\")")
    mt.add_argument("--min-probability", type=float, default=0.7, help="Match probability needed by the probabilistic pass")
    mt.add_argument("--totals-tolerance", type=float, default=0.1,
                    help="Totals that differ by less than this percent count as 'close' (e.g. 2.5 absorbs gateway fees)")

    ex = sub.add_parser("exceptions", parents=[common], help="List exceptions")
    ex.add_argument("--status", default=None, choices=["open", "resolved", "dismissed"])

    rs = sub.add_parser("resolve", parents=[common], help="Resolve, dismiss or reopen an exception")
    rs.add_argument("exception_id")
    rs.add_argument("--status", default="resolved", choices=["resolved", "dismissed", "open"])
    rs.add_argument("--note", default="", help="Resolution note")

    sub.add_parser("summary", parents=[common], help="Show reconciliation summary")

    rep = sub.add_parser("report", parents=[common], help="Generate reconciliation report")
    rep.add_argument("--out", default=None, help="Output file path")

    ev = sub.add_parser("evidence", parents=[common], help="Export evidence pack (JSON + ZIP)")
    ev.add_argument("--out", default="evidence", help="Output path without extension")

    xl = sub.add_parser("excel", parents=[common], help="Export the reconciliation workbook (.xlsx)")
    xl.add_argument("--out", default=None, help="Output file (default: a generated name in the current directory)")
    xl.add_argument("--history-id", default=None, help="Export a saved reconciliation from the history instead of the current one")

    dp = sub.add_parser("duplicates", parents=[common], help="Find items entered twice within a source")
    dp.add_argument("--min-probability", type=float, default=0.85)

    hs = sub.add_parser("history", parents=[common], help="List saved reconciliations")
    hs.add_argument("--delete", metavar="ID", default=None, help="Delete a saved reconciliation")

    ck = sub.add_parser("checks", parents=[common], help="Run the reliability checks on the current results")
    ck.add_argument("--history-id", default=None, help="Check a saved reconciliation instead")

    so = sub.add_parser("signoff", parents=[common], help="Show or change the review status (submit, approve, reject, reopen)")
    so.add_argument("action", nargs="?", default="status", choices=["status", "submit", "approve", "reject", "reopen"])
    so.add_argument("--by", default=None, help="Your name (recorded in the audit trail; needed for every action)")
    so.add_argument("--comment", default="", help="Required for reject/reopen, and for approve while items are open")
    so.add_argument("--history-id", default=None)

    au = sub.add_parser("audit", parents=[common], help="Show the audit trail (who did what)")
    au.add_argument("--history-id", default=None)
    au.add_argument("--limit", type=int, default=50)

    qs = sub.add_parser("queries", parents=[common], help="Draft clarification requests for the open items")
    qs.add_argument("--history-id", default=None)
    qs.add_argument("--ai", action="store_true", help="Let the configured AI polish the wording (amounts are verified unchanged)")

    sub.add_parser("dashboard", parents=[common], help="Show the dashboard numbers")

    coa = sub.add_parser("coa-suggest", help="Suggest chart-of-accounts mappings")
    coa.add_argument("file_a", help="Source A accounts (CSV, first column)")
    coa.add_argument("file_b", help="Source B accounts (CSV, first column)")

    sc = sub.add_parser("suggest-columns", help="AI-assisted column detection")
    sc.add_argument("file")

    ex2 = sub.add_parser("explain", parents=[common], help="Explain an exception (AI if configured)")
    ex2.add_argument("exception_id")

    sub.add_parser("anomalies", parents=[common], help="AI detect anomalies")

    rst = sub.add_parser("reset", parents=[common], help="Delete ALL data in the database")
    rst.add_argument("--yes", action="store_true", help="Confirm deletion")

    web = sub.add_parser("web", parents=[common], help="Start the web app")
    web.add_argument("--port", default="17843")
    web.add_argument("--no-browser", action="store_true")

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    try:
        return _dispatch(args, parser) or 0
    except workflow.ReconError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def _dispatch(args, parser) -> int | None:
    store_path = getattr(args, "db", None)

    if args.cmd == "ingest":
        with ReconStore(store_path) as store:
            r = workflow.ingest_file(store, args.file, args.type, args.source_name)
        print(f"Ingested {r['record_count']} transactions from {Path(args.file).name} as '{r['source_name']}' ({r['source_type']})")
        print(f"Columns detected: {r['columns']}")
        for w in r["warnings"]:
            print(f"  warning: {w}")

    elif args.cmd == "ingest-multi":
        with ReconStore(store_path) as store:
            for i, f in enumerate(args.files):
                st = args.types[i] if args.types and i < len(args.types) else "gl"
                name = args.names[i] if args.names and i < len(args.names) else None
                r = workflow.ingest_file(store, f, st, name)
                print(f"Ingested {r['record_count']} transactions from {Path(f).name} as '{r['source_name']}' ({r['source_type']})")
                for w in r["warnings"]:
                    print(f"  warning: {w}")

    elif args.cmd == "sources":
        with ReconStore(store_path) as store:
            sources = store.get_sources()
        if not sources:
            print("No sources imported.")
        for s in sources:
            print(f"  {s['id']}  {s['name']} ({s['type']}, {s['record_count']} records)")

    elif args.cmd == "detect-columns":
        path = Path(args.file)
        headers = _read_headers(path)
        mapping = detect_columns(headers)
        print("Detected column mapping:")
        for field, header in mapping.items():
            print(f"  {field}: {header}")
        print(f"\nUnmapped headers: {[h for h in headers if h not in mapping.values()]}")

    elif args.cmd == "preview":
        p = workflow.preview(args.file, args.type)
        print(f"Table found on line {p['header_row']} (header confidence: {p['header_confidence']}; engines: {p['header_engines']})")
        st = p["stats"]
        print(f"{st['rows']} rows, dates {st['date_min']} -> {st['date_max']}, {st['credits']} positive / {st['debits']} negative amounts")
        print("Columns used:")
        for field, header in p["mapping"].items():
            print(f"  {field}: {header}")
        for w in p["warnings"]:
            print(f"  note: {w}")
        for row in p["parsed_sample"][:3]:
            print("  e.g.", row)

    elif args.cmd == "match":
        with ReconStore(store_path) as store:
            r = workflow.run_reconciliation(store, args.amount_tolerance, args.date_tolerance, args.vendor_threshold,
                                            args.ignore_sign, args.name, args.engine, args.min_probability,
                                            args.totals_tolerance)
        s = r["summary"]
        print(f"Sources: {s['sources']}")
        for src in r["sources"]:
            print(f"  - {src['name']} ({src['type']}, {src['record_count']} transactions)")
        print(f"Match groups: {s['match_groups']}")
        print(f"Matched transactions: {s['matched_transactions']}/{s['total_transactions']}")
        print(f"Unmatched: {s['unmatched_transactions']}")
        print(f"Exceptions: {s['exceptions']} (open: {s['open_exceptions']})")
        print(f"Match rate: {s['match_rate']:.1f}%")
        for note in s.get("notes", []):
            print(f"Note: {note}")

    elif args.cmd == "exceptions":
        with ReconStore(store_path) as store:
            exceptions = workflow.get_results(store)["exceptions"]
        if args.status:
            exceptions = [e for e in exceptions if e["status"] == args.status]
        if not exceptions:
            print("No exceptions found.")
            return
        print(f"Exceptions ({len(exceptions)}):")
        for e in exceptions:
            print(f"  {e['id']}  [{e['status']}] {e['type']}: {e['reason']}")
            for sug in e["suggested"]:
                print(f"      suggested: {_fmt_txn(sug)} (confidence: {e['confidence']})")

    elif args.cmd == "resolve":
        with ReconStore(store_path) as store:
            exc = workflow.set_exception_status(store, args.exception_id, args.status, args.note, resolved_by="cli")
        print(f"{exc['id']} -> {exc['status']}")

    elif args.cmd == "summary":
        with ReconStore(store_path) as store:
            r = workflow.get_results(store)
        s = r["summary"]
        print(f"Sources: {s['sources']}")
        for src in r["sources"]:
            print(f"  - {src['name']} ({src['type']}, {src['record_count']} records)")
        print(f"Match groups: {s['match_groups']}")
        print(f"Exceptions: {s['exceptions']} (open: {s['open_exceptions']})")
        if s["stale"]:
            print("Note: sources changed since the last run; re-run `yoraito-recon match`.")

    elif args.cmd == "report":
        from .evidence import generate_report
        with ReconStore(store_path) as store:
            report = generate_report(store)
        if args.out:
            Path(args.out).write_text(report, encoding="utf-8")
            print(f"Report written to {args.out}")
        else:
            print(report)

    elif args.cmd == "evidence":
        from .evidence import generate_evidence_pack
        with ReconStore(store_path) as store:
            zip_path = generate_evidence_pack(store, args.out)
        print(f"Evidence pack exported to {zip_path}")

    elif args.cmd == "excel":
        with ReconStore(store_path) as store:
            filename, data = workflow.build_excel(store, args.history_id)
        out = Path(args.out or filename)
        out.write_bytes(data)
        print(f"Reconciliation workbook written to {out}")

    elif args.cmd == "duplicates":
        with ReconStore(store_path) as store:
            found = workflow.find_duplicates(store, args.min_probability)["duplicates"]
        if not found:
            print("No possible duplicates found.")
        for d in found:
            a, b = d["a"], d["b"]
            print(f"  [{d['source_name']}] {d['probability']:.0%} ({d['method']}): "
                  f"{a['date']} {a['amount']:,.2f} {a['reference'] or a['vendor']}  <->  "
                  f"{b['date']} {b['amount']:,.2f} {b['reference'] or b['vendor']}")

    elif args.cmd == "history":
        with ReconStore(store_path) as store:
            if args.delete:
                workflow.delete_history_entry(store, args.delete)
                print(f"Deleted {args.delete}")
                return
            entries = workflow.list_history(store)
        if not entries:
            print("No saved reconciliations yet.")
        for h in entries:
            files = ", ".join(s["file_name"] for s in h["sources"])
            print(f"  {h['id']}  {h['name']}  [{h['match_rate']}% matched, {h['open_exceptions']} open]  {files}")

    elif args.cmd == "checks":
        with ReconStore(store_path) as store:
            b = workflow.get_checks(store, args.history_id)
        if not b["has_run"]:
            print("Nothing to check yet: run `yoraito-recon match` first.")
            return 1
        mark = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}
        for c in b["checks"]:
            print(f"  [{mark[c['status']]}] ({c['severity']}) {c['check']}: {c['detail']}")
        print(f"\n{b['pass']} pass, {b['warn']} warn, {b['fail']} fail ({b['critical']} critical). "
              + ("Sign-off gate: open." if b["gate_open"] else "Sign-off gate: CLOSED."))
        return 0 if b["gate_open"] else 2

    elif args.cmd == "signoff":
        from . import signoff
        with ReconStore(store_path) as store:
            r = signoff.get_signoff(store, args.history_id) if args.action == "status" else \
                signoff.act(store, args.action, args.by or "", args.comment, args.history_id)
        print(f"{r['name']} ({r['history_id']}): {r['status'].upper()}")
        print(f"  prepared by: {r['prepared_by'] or '-'}   approved by: {r['reviewed_by'] or '-'}   open items: {r['open_items']}")
        g = r["gate"]
        print(f"  checks: {g['pass']} pass, {g['warn']} warn, {g['fail']} fail; gate {'open' if g['gate_open'] else 'CLOSED'}")
        for blocker in g["blockers"]:
            print(f"  blocked by: {blocker}")
        if r["four_eyes"] is False:
            print("  warning: the same person prepared and approved this")

    elif args.cmd == "audit":
        from . import signoff
        with ReconStore(store_path) as store:
            entries = signoff.audit_trail(store, args.history_id, args.limit)
        if not entries:
            print("Nothing recorded yet.")
        for a in entries:
            print(f"  {a['at'][:19]}  {a['actor']:<14} {a['action']:<22} {a['target_id'] or ''}")

    elif args.cmd == "queries":
        with ReconStore(store_path) as store:
            q = workflow.get_queries(store, args.history_id, args.ai)
        if not q["groups"]:
            print("Nothing to ask: no open items.")
        for g in q["groups"]:
            print(f"=== {g['owner']}: {g['count']} item(s), {g['total_amount']:,.2f} ===\nSubject: {g['subject']}\n\n{g['body']}\n")

    elif args.cmd == "dashboard":
        from .dashboard import build_dashboard
        with ReconStore(store_path) as store:
            d = build_dashboard(store)
        if not d["has_run"]:
            print("No reconciliation yet: ingest files and run `yoraito-recon match`.")
            return
        k, c = d["kpis"], d["checks"]
        print(f"Reconciled {k['reconciled_rate']}%  ({k['with_counterpart']:,} of {k['transactions']:,} items have a counterpart)")
        print(f"Open items {k['open_items']:,} (value {k['open_amount']:,.2f})   groups with a difference {k['differences']}")
        print(f"Checks {c['pass']}/{c['total']} pass, {c['critical']} critical   sign-off: {d['signoff']['status']}")
        print("Open items by age: " + ", ".join(f"{b['label']} {b['count']}" for b in d["aging"]))
        for s in d["by_source"]:
            print(f"  {s['name']}: {s['counterpart_rate']}% covered, {s['open']} open ({s['open_amount']:,.2f})")

    elif args.cmd == "coa-suggest":
        from .coa import suggest_mapping
        try:
            suggestions = suggest_mapping(_read_accounts(args.file_a), _read_accounts(args.file_b))
        except OSError as e:
            raise workflow.ReconError(str(e))
        print(f"COA Mapping Suggestions ({len(suggestions)}):")
        for s in suggestions:
            print(f"  {s['source_a']} -> {s['source_b']} (confidence: {s['confidence']}, reason: {s['reason']})")

    elif args.cmd == "suggest-columns":
        from .ai import suggest_columns
        try:
            _, transactions = parse_file(Path(args.file))
        except (ValueError, ImportError, OSError) as e:
            raise workflow.ReconError(str(e))
        headers = list(transactions[0].raw_data.keys()) if transactions else []
        suggestion = suggest_columns(headers, [t.raw_data for t in transactions[:3]])
        print(f"Auto-detected: {detect_columns(headers)}")
        print(f"AI suggested: {suggestion}" if suggestion else "AI not available or no suggestion.")

    elif args.cmd == "explain":
        with ReconStore(store_path) as store:
            print(workflow.explain(store, args.exception_id)["explanation"])

    elif args.cmd == "anomalies":
        from .ai import detect_anomalies
        with ReconStore(store_path) as store:
            txns = store.get_transactions()
        anomalies = detect_anomalies(txns)
        if anomalies:
            print("Anomalies detected:")
            for a in anomalies:
                print(f"  - {a}")
        else:
            print("No anomalies detected (or AI not available).")

    elif args.cmd == "reset":
        if not args.yes:
            print("This deletes ALL sources, transactions and results. Re-run with --yes to confirm.")
            return 1
        with ReconStore(store_path) as store:
            store.reset_all()
        print("All data deleted.")

    elif args.cmd == "web":
        os.environ["YORAITO_PORT"] = str(args.port)
        if args.db:
            os.environ["YORAITO_DB_PATH"] = args.db
        if args.no_browser:
            os.environ["YORAITO_NO_BROWSER"] = "1"
        from yoraito_recon.web.app import main as web_main
        web_main()

    else:
        parser.print_help()


if __name__ == "__main__":
    sys.exit(main())
