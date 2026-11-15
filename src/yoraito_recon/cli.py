"""CLI for yoraito-recon."""

from __future__ import annotations

from pathlib import Path

import argparse
import sys
from pathlib import Path

from .parser import parse_file, detect_columns
from .matching import run_matching_nway, generate_exceptions_nway
from .models import SourceType
from .storage import ReconStore


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]

    parser = argparse.ArgumentParser(prog="yoraito-recon", description="Account reconciliation engine")
    sub = parser.add_subparsers(dest="cmd")

    # ingest
    ing = sub.add_parser("ingest", help="Import a source file")
    ing.add_argument("file", help="CSV, Excel, or PDF file")
    ing.add_argument("--type", default="gl", choices=["gl", "bank", "subledger", "processor"])
    ing.add_argument("--source-name", default=None)

    # ingest-multi
    ingm = sub.add_parser("ingest-multi", help="Import multiple source files at once")
    ingm.add_argument("files", nargs="+", help="CSV, Excel, or PDF files")
    ingm.add_argument("--types", nargs="+", default=None, help="Source types (one per file)")
    ingm.add_argument("--names", nargs="+", default=None, help="Source names (one per file)")

    # detect-columns
    dc = sub.add_parser("detect-columns", help="Auto-detect column mapping")
    dc.add_argument("file", help="CSV or Excel file")

    # match
    mt = sub.add_parser("match", help="Run matching engine")
    mt.add_argument("--db", default=None, help="Database path")
    mt.add_argument("--amount-tolerance", type=float, default=0.01)
    mt.add_argument("--date-tolerance", type=int, default=3)
    mt.add_argument("--vendor-threshold", type=float, default=0.8)

    # exceptions
    ex = sub.add_parser("exceptions", help="List exceptions")
    ex.add_argument("--db", default=None)
    ex.add_argument("--status", default=None)

    # summary
    sm = sub.add_parser("summary", help="Show reconciliation summary")
    sm.add_argument("--db", default=None)

    # report
    rep = sub.add_parser("report", help="Generate reconciliation report")
    rep.add_argument("--db", default=None)
    rep.add_argument("--out", default=None, help="Output file path")

    # evidence
    ev = sub.add_parser("evidence", help="Export evidence pack (JSON + ZIP)")
    ev.add_argument("--db", default=None)
    ev.add_argument("--out", default="evidence", help="Output file path (without extension)")

    # coa-suggest
    coa = sub.add_parser("coa-suggest", help="Suggest COA mappings")
    coa.add_argument("file_a", help="Source A accounts (CSV)")
    coa.add_argument("file_b", help="Source B accounts (CSV)")

    # suggest-columns
    sc = sub.add_parser("suggest-columns", help="AI-assisted column detection")
    sc.add_argument("file", help="File to analyze")

    # explain
    ex2 = sub.add_parser("explain", help="AI explain an exception")
    ex2.add_argument("exception_id", help="Exception ID")

    # anomalies
    sub.add_parser("anomalies", help="AI detect anomalies")

    # web
    web = sub.add_parser("web", help="Start web app")
    web.add_argument("--port", default="17843")

    args = parser.parse_args(argv)

    if args.cmd == "ingest":
        path = Path(args.file)
        source_type = SourceType(args.type)
        source, transactions = parse_file(path, source_type)
        if args.source_name:
            source.name = args.source_name
        store = ReconStore(args.db if hasattr(args, 'db') and args.db else None)
        store.save_source(source)
        store.save_transactions(transactions)
        store.close()
        print(f"Ingested {len(transactions)} transactions from {path.name} as '{source.name}' ({source.type.value})")
        print(f"Columns detected: {detect_columns(list(transactions[0].raw_data.keys()) if transactions else [])}")

    elif args.cmd == "ingest-multi":
        for i, f in enumerate(args.files):
            path = Path(f)
            source_type = SourceType(args.types[i] if args.types and i < len(args.types) else "gl")
            source_name = args.names[i] if args.names and i < len(args.names) else None
            source, transactions = parse_file(path, source_type)
            if source_name:
                source.name = source_name
            store = ReconStore()
            store.save_source(source)
            store.save_transactions(transactions)
            store.close()
            print(f"Ingested {len(transactions)} transactions from {path.name} as '{source.name}' ({source.type.value})")

    elif args.cmd == "detect-columns":
        import csv
        path = Path(args.file)
        if path.suffix.lower() == ".csv":
            with open(path, "r", encoding="utf-8-sig") as f:
                reader = csv.reader(f)
                headers = next(reader)
        else:
            import openpyxl
            wb = openpyxl.load_workbook(path, data_only=True)
            ws = wb.active
            headers = [str(c.value) for c in ws[1]]
        mapping = detect_columns(headers)
        print("Detected column mapping:")
        for field, header in mapping.items():
            print(f"  {field}: {header}")
        print(f"\nUnmapped headers: {[h for h in headers if h not in mapping.values()]}")

    elif args.cmd == "match":
        store = ReconStore(args.db)
        sources = store.get_sources()
        if len(sources) < 2:
            print("Error: need at least 2 sources. Ingest two files first.")
            sys.exit(1)
        # Use first two sources
        src_a = sources[0]
        src_b = sources[1]
        txns_a_raw = store.get_transactions(src_a["id"])
        txns_b_raw = store.get_transactions(src_b["id"])

        # Convert to Transaction objects
        from .models import Transaction
        all_txns = []
        for src in sources:
            txns_raw = store.get_transactions(src["id"])
            txns = [Transaction(**{k: v for k, v in t.items() if k in Transaction.__dataclass_fields__}) for t in txns_raw]
            all_txns.append(txns)

        from .matching import run_matching_nway, generate_exceptions_nway
        groups, unmatched = run_matching_nway(all_txns, args.amount_tolerance, args.date_tolerance, args.vendor_threshold)
        exceptions = generate_exceptions_nway(all_txns, unmatched, groups)

        store.save_match_groups(groups)
        store.save_exceptions(exceptions)
        store.close()

        total = sum(len(t) for t in all_txns)
        matched = sum(len(g.members) for g in groups)
        print(f"Sources: {len(sources)}")
        for i, src in enumerate(sources):
            print(f"  - {src['name']} ({src['type']}, {len(all_txns[i])} transactions)")
        print(f"Match groups: {len(groups)}")
        print(f"Matched transactions: {matched}/{total}")
        print(f"Unmatched: {sum(len(v) for v in unmatched.values())}")
        print(f"Exceptions: {len(exceptions)}")
        if total > 0:
            print(f"Match rate: {matched/total*100:.1f}%")

    elif args.cmd == "exceptions":
        store = ReconStore(args.db)
        exceptions = store.get_exceptions(args.status)
        store.close()
        if not exceptions:
            print("No exceptions found.")
            return
        print(f"Exceptions ({len(exceptions)}):")
        for e in exceptions:
            print(f"  [{e['status']}] {e['type']}: {e['reason']} (confidence: {e['confidence']})")

    elif args.cmd == "summary":
        store = ReconStore(args.db)
        sources = store.get_sources()
        matches = store.get_match_groups()
        exceptions = store.get_exceptions()
        store.close()
        print(f"Sources: {len(sources)}")
        for s in sources:
            print(f"  - {s['name']} ({s['type']}, {s['record_count']} records)")
        print(f"Match groups: {len(matches)}")
        print(f"Exceptions: {len(exceptions)} (open: {sum(1 for e in exceptions if e['status'] == 'open')})")

    elif args.cmd == "report":
        from .evidence import generate_report
        store = ReconStore(args.db)
        report = generate_report(store)
        store.close()
        if args.out:
            Path(args.out).write_text(report, encoding="utf-8")
            print(f"Report written to {args.out}")
        else:
            print(report)

    elif args.cmd == "evidence":
        from .evidence import generate_evidence_pack
        store = ReconStore(args.db)
        zip_path = generate_evidence_pack(store, args.out)
        store.close()
        print(f"Evidence pack exported to {zip_path}")

    elif args.cmd == "coa-suggest":
        import csv
        def read_accounts(path):
            with open(path, "r", encoding="utf-8-sig") as f:
                reader = csv.reader(f)
                return [row[0].strip() for row in reader if row]
        accts_a = read_accounts(args.file_a)
        accts_b = read_accounts(args.file_b)
        from .coa import suggest_mapping
        suggestions = suggest_mapping(accts_a, accts_b)
        print(f"COA Mapping Suggestions ({len(suggestions)}):")
        for s in suggestions:
            print(f"  {s['source_a']} -> {s['source_b']} (confidence: {s['confidence']}, reason: {s['reason']})")

    elif args.cmd == "suggest-columns":
        from .ai import suggest_columns
        source, transactions = parse_file(Path(args.file))
        headers = list(transactions[0].raw_data.keys()) if transactions else []
        sample = [t.raw_data for t in transactions[:3]]
        suggestion = suggest_columns(headers, sample)
        print(f"Auto-detected: {detect_columns(headers)}")
        if suggestion:
            print(f"AI suggested: {suggestion}")
        else:
            print("AI not available or no suggestion.")

    elif args.cmd == "explain":
        from .ai import explain_exception
        store = ReconStore()
        txns = store.get_transactions()
        txn = next((t for t in txns if t["id"] == args.exception_id), None)
        exceptions = store.get_exceptions()
        exc = next((e for e in exceptions if e["transaction_id"] == args.exception_id), None)
        store.close()
        if not txn:
            print("Transaction not found.")
            return
        print(explain_exception(exc or {}, txn, txn.get("source_id", "")))

    elif args.cmd == "anomalies":
        from .ai import detect_anomalies
        store = ReconStore()
        txns = store.get_transactions()
        store.close()
        anomalies = detect_anomalies(txns)
        if anomalies:
            print("Anomalies detected:")
            for a in anomalies:
                print(f"  - {a}")
        else:
            print("No anomalies detected (or AI not available).")

    elif args.cmd == "web":
        import os
        os.environ["YORAITO_PORT"] = args.port
        from yoraito_recon.web.app import main as web_main
        web_main()

    else:
        parser.print_help()


if __name__ == "__main__":
    main()
