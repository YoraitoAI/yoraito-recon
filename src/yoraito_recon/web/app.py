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

from yoraito_recon.parser import parse_file, detect_columns
from yoraito_recon.matching import run_matching, generate_exceptions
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
            return JSONResponse(content={
                "source_id": source.id,
                "source_name": source.name,
                "source_type": source.type.value,
                "record_count": len(transactions),
                "columns": detect_columns(list(transactions[0].raw_data.keys()) if transactions else []),
            })
        except Exception as e:
            raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/match")
def api_match(amount_tolerance: float = Form(0.01), date_tolerance: int = Form(3), vendor_threshold: float = Form(0.8)):
    store = ReconStore()
    sources = store.get_sources()
    if len(sources) < 2:
        raise HTTPException(status_code=400, detail="Need at least 2 sources. Ingest two files first.")
    src_a, src_b = sources[0], sources[1]
    txns_a_raw = store.get_transactions(src_a["id"])
    txns_b_raw = store.get_transactions(src_b["id"])

    txns_a = [Transaction(**{k: v for k, v in t.items() if k in Transaction.__dataclass_fields__}) for t in txns_a_raw]
    txns_b = [Transaction(**{k: v for k, v in t.items() if k in Transaction.__dataclass_fields__}) for t in txns_b_raw]

    matches, unmatched_a, unmatched_b = run_matching(
        txns_a, txns_b, amount_tolerance, date_tolerance, vendor_threshold
    )
    exceptions = generate_exceptions(txns_a, txns_b, unmatched_a, unmatched_b, matches)

    store.save_matches(matches)
    store.save_exceptions(exceptions)
    store.close()

    match_rate = len(matches) / max(len(txns_a), len(txns_b)) * 100 if txns_a and txns_b else 0

    return JSONResponse(content={
        "source_a": {"id": src_a["id"], "name": src_a["name"], "count": len(txns_a)},
        "source_b": {"id": src_b["id"], "name": src_b["name"], "count": len(txns_b)},
        "matches": len(matches),
        "unmatched_a": len(unmatched_a),
        "unmatched_b": len(unmatched_b),
        "exceptions": len(exceptions),
        "match_rate": round(match_rate, 1),
        "match_details": [
            {"id": m.id, "a": m.source_a_id, "b": m.source_b_id, "type": m.match_type.value,
             "confidence": m.confidence, "criteria": m.match_criteria}
            for m in matches
        ],
        "exceptions_list": [
            {"id": e.id, "txn": e.transaction_id, "type": e.type.value, "suggested": e.suggested_match_id,
             "confidence": e.confidence, "reason": e.reason, "status": e.status.value}
            for e in exceptions
        ],
        "unmatched_a_list": [{"id": t.id, "date": t.date, "amount": t.amount, "ref": t.reference, "vendor": t.vendor} for t in unmatched_a],
        "unmatched_b_list": [{"id": t.id, "date": t.date, "amount": t.amount, "ref": t.reference, "vendor": t.vendor} for t in unmatched_b],
    })


@app.get("/api/summary")
def api_summary():
    store = ReconStore()
    sources = store.get_sources()
    matches = store.get_matches()
    exceptions = store.get_exceptions()
    store.close()
    return JSONResponse(content={
        "sources": [{"id": s["id"], "name": s["name"], "type": s["type"], "count": s["record_count"]} for s in sources],
        "matches": len(matches),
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
