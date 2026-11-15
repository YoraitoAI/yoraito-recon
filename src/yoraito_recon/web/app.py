"""FastAPI web application for yoraito-recon."""

from __future__ import annotations

import os
import shutil
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, UploadFile, File, Form, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from yoraito_recon.parser import parse_file, detect_columns, parse_pdf
from yoraito_recon.matching import run_matching_nway, generate_exceptions_nway
from yoraito_recon.models import SourceType, Transaction
from yoraito_recon.storage import ReconStore

DEFAULT_PORT = 17843

app = FastAPI(title="yoraito-recon", description="Account reconciliation engine", version="0.1.0")

static_dir = Path(__file__).parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir), html=True), name="static")


@contextmanager
def _workdir():
    d = Path(tempfile.mkdtemp(prefix="yoraito-recon-"))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@app.get("/", response_class=HTMLResponse)
def index():
    index_path = static_dir / "index.html"
    if index_path.exists():
        return HTMLResponse(content=index_path.read_text(encoding="utf-8"))
    return HTMLResponse(content="<h1>yoraito-recon</h1><p>Frontend not found.</p>")


@app.post("/api/ingest")
def api_ingest(file: UploadFile = File(...), source_type: str = Form("gl"), source_name: str = Form("")):
    with _workdir() as workdir:
        path = workdir / "upload" / (file.filename or "data.csv")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            shutil.copyfileobj(file.file, f)
        try:
            st = SourceType(source_type)
            source, transactions = parse_file(path, st)
            if source_name:
                source.name = source_name
            store = ReconStore()
            store.save_source(source)
            store.save_transactions(transactions)
            store.close()
            cols = detect_columns(list(transactions[0].raw_data.keys()) if transactions else [])
            return JSONResponse(content={
                "source_id": source.id,
                "source_name": source.name,
                "source_type": source.type.value,
                "record_count": len(transactions),
                "columns": cols,
            })
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/suggest-columns")
def api_suggest_columns(file: UploadFile = File(...)):
    """AI-assisted column detection."""
    with _workdir() as workdir:
        path = workdir / "upload" / (file.filename or "data.csv")
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            shutil.copyfileobj(file.file, f)
        try:
            source, transactions = parse_file(path)
            headers = list(transactions[0].raw_data.keys()) if transactions else []
            sample_rows = [t.raw_data for t in transactions[:3]]
            from yoraito_recon.ai import suggest_columns
            suggestion = suggest_columns(headers, sample_rows)
            return JSONResponse(content={
                "headers": headers,
                "auto_detected": detect_columns(headers),
                "ai_suggested": suggestion,
            })
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/explain-exception")
def api_explain_exception(transaction_id: str = Form(...)):
    """AI explains why a transaction didn't match."""
    store = ReconStore()
    txns = store.get_transactions()
    txn = next((t for t in txns if t["id"] == transaction_id), None)
    exceptions = store.get_exceptions()
    exc = next((e for e in exceptions if e["transaction_id"] == transaction_id), None)
    store.close()
    if not txn:
        raise HTTPException(status_code=404, detail="Transaction not found")
    from yoraito_recon.ai import explain_exception
    explanation = explain_exception(exc or {}, txn, txn.get("source_id", ""))
    return JSONResponse(content={"explanation": explanation})


@app.get("/api/anomalies")
def api_anomalies():
    """AI detects anomalies in all transactions."""
    store = ReconStore()
    txns = store.get_transactions()
    store.close()
    from yoraito_recon.ai import detect_anomalies
    anomalies = detect_anomalies(txns)
    return JSONResponse(content={"anomalies": anomalies})


@app.post("/api/match")
def api_match(amount_tolerance: float = Form(0.01), date_tolerance: int = Form(3), vendor_threshold: float = Form(0.8)):
    store = ReconStore()
    sources = store.get_sources()
    if len(sources) < 2:
        raise HTTPException(status_code=400, detail="Need at least 2 sources. Ingest two files first.")
    from yoraito_recon.matching import run_matching_nway, generate_exceptions_nway

    # Load all sources
    all_txns = []
    source_info = []
    for src in sources:
        txns_raw = store.get_transactions(src["id"])
        txns = [Transaction(**{k: v for k, v in t.items() if k in Transaction.__dataclass_fields__}) for t in txns_raw]
        all_txns.append(txns)
        source_info.append({"id": src["id"], "name": src["name"], "count": len(txns)})

    match_groups, unmatched = run_matching_nway(all_txns, amount_tolerance, date_tolerance, vendor_threshold)
    exceptions = generate_exceptions_nway(all_txns, unmatched, match_groups)

    store.save_match_groups(match_groups)
    store.save_exceptions(exceptions)
    store.close()

    total_txns = sum(len(t) for t in all_txns)
    matched_count = sum(len(g.members) for g in match_groups)
    match_rate = (matched_count / total_txns * 100) if total_txns else 0

    return JSONResponse(content={
        "sources": source_info,
        "match_groups": len(match_groups),
        "matches": matched_count,
        "unmatched": {k: len(v) for k, v in unmatched.items()},
        "exceptions": len(exceptions),
        "match_rate": round(match_rate, 1),
        "match_details": [
            {"id": g.id, "type": g.match_type.value, "confidence": g.confidence,
             "members": [{"txn": m.transaction_id, "source": m.source_id} for m in g.members],
             "criteria": g.match_criteria}
            for g in match_groups
        ],
        "exceptions_list": [
            {"id": e.id, "txn": e.transaction_id, "source": e.source_id, "type": e.type.value,
             "suggested": e.suggested_matches, "confidence": e.confidence,
             "reason": e.reason, "status": e.status.value}
            for e in exceptions
        ],
        "unmatched_list": {
            k: [{"id": t.id, "date": t.date, "amount": t.amount, "ref": t.reference, "vendor": t.vendor} for t in v]
            for k, v in unmatched.items()
        },
    })


@app.get("/api/summary")
def api_summary():
    store = ReconStore()
    sources = store.get_sources()
    matches = store.get_match_groups()
    exceptions = store.get_exceptions()
    store.close()
    return JSONResponse(content={
        "sources": [{"id": s["id"], "name": s["name"], "type": s["type"], "count": s["record_count"]} for s in sources],
        "match_groups": len(matches),
        "exceptions": len(exceptions),
        "open_exceptions": sum(1 for e in exceptions if e["status"] == "open"),
    })


@app.get("/api/health")
def health():
    return {"status": "ok", "port": int(os.environ.get("YORAITO_PORT", DEFAULT_PORT))}


def main():
    import uvicorn
    port = int(os.environ.get("YORAITO_PORT", DEFAULT_PORT))
    print(f"Starting yoraito-recon web app on http://localhost:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    main()
