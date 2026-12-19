"""FastAPI web application for yoraito-recon.

Runs locally (127.0.0.1) and serves a single-page UI plus a JSON API. All reconciliation
logic lives in ``yoraito_recon.workflow``; this module only does HTTP concerns.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
import webbrowser
from contextlib import ExitStack, contextmanager
from pathlib import Path

import duckdb
from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from yoraito_recon import chat as chat_assistant, signoff, workflow
from yoraito_recon.dashboard import build_dashboard
from yoraito_recon.evidence import generate_evidence_pack, generate_report
from yoraito_recon.parser import detect_columns, parse_file
from yoraito_recon.storage import ReconStore

DEFAULT_PORT = 17843
MAX_UPLOAD_BYTES = 50 * 1024 * 1024
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

app = FastAPI(title="yoraito-recon", description="Account reconciliation engine", version="0.1.0")

_host = os.environ.get("YORAITO_HOST", "127.0.0.1")
# Reject requests whose Host header isn't local (defends against DNS-rebinding attacks on a local tool).
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver"] if _host in LOOPBACK_HOSTS else ["*"],
)

static_dir = Path(__file__).parent / "static"
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir), html=True), name="static")


@contextmanager
def _store():
    store = ReconStore()
    try:
        yield store
    finally:
        store.close()


@contextmanager
def _workdir():
    d = Path(tempfile.mkdtemp(prefix="yoraito-recon-"))
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


@contextmanager
def _upload_to_disk(file: UploadFile):
    """Save an upload under a scratch dir using only the *base name* of the client's filename."""
    name = Path((file.filename or "data.csv").replace("\\", "/")).name or "data.csv"
    with _workdir() as workdir:
        path = workdir / name
        written = 0
        with open(path, "wb") as out:
            while chunk := file.file.read(1024 * 1024):
                written += len(chunk)
                if written > MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail=f"File too large (limit {MAX_UPLOAD_BYTES // (1024 * 1024)} MB).")
                out.write(chunk)
        yield path


def _run(fn, *args, **kwargs):
    """Call a workflow function, turning user errors into HTTP 400."""
    try:
        return fn(*args, **kwargs)
    except workflow.ReconError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.exception_handler(duckdb.IOException)
async def _db_locked(request, exc):
    return JSONResponse(status_code=503, content={
        "detail": "The database file is in use by another process (CLI or MCP server). Close it and retry."})


# -- pages ---------------------------------------------------------------

@app.get("/", response_class=HTMLResponse)
def index():
    index_path = static_dir / "index.html"
    if index_path.exists():
        return HTMLResponse(content=index_path.read_text(encoding="utf-8"))
    return HTMLResponse(content="<h1>yoraito-recon</h1><p>Frontend not found.</p>")


@app.get("/api/health")
def health():
    return {"status": "ok", "port": int(os.environ.get("YORAITO_PORT", DEFAULT_PORT))}


@app.get("/api/ai/status")
def ai_status():
    """Is an AI provider configured? Reads saved AI settings / the environment; never returns the key."""
    from yoraito_recon import ai_config
    return ai_config.public_status()


@app.get("/api/ai/settings")
def ai_settings_get():
    """The current provider settings (without the API key)."""
    from yoraito_recon import ai_config
    return ai_config.public_status()


class AiSettingsBody(BaseModel):
    provider: str = "off"
    model: str = ""
    base_url: str = ""
    api_key: str = ""
    clear_api_key: bool = False


@app.post("/api/ai/settings")
def ai_settings_save(body: AiSettingsBody):
    """Save the AI provider chosen in the app; the key stays local and is never returned by the API."""
    from yoraito_recon import ai_config
    try:
        status = ai_config.save_settings(body.provider, body.model, body.base_url, body.api_key, body.clear_api_key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {**status, "saved": True}


@app.post("/api/chat")
def api_chat(payload: dict = Body(...)):
    """The AI assistant. Body: {"messages": [{"role": "user"|"assistant", "content": "..."}], "model": optional}.

    Returns {"reply", "sources", "unverified"}. With a server-managed key (OPENROUTER_API_KEY) users never see it; they may only pick a model
    from the allow-list.
    """
    messages = payload.get("messages")
    if not isinstance(messages, list):
        raise HTTPException(status_code=400, detail="messages must be a list.")
    try:
        with _store() as store:
            return chat_assistant.reply(store, messages, payload.get("model") or None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except chat_assistant.RateLimited as e:
        raise HTTPException(status_code=429, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=503, detail=str(e))


# -- sources -------------------------------------------------------------

@app.get("/api/sources")
def api_sources():
    with _store() as store:
        return {"sources": [{k: s[k] for k in ("id", "name", "type", "record_count", "imported_at")}
                            for s in store.get_sources()]}


@app.post("/api/ingest")
def api_ingest(file: UploadFile = File(...), source_type: str = Form("gl"), source_name: str = Form(""),
               column_mapping: str = Form("")):
    mapping = None
    if column_mapping.strip():
        try:
            mapping = json.loads(column_mapping)
            if not isinstance(mapping, dict):
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=400, detail="column_mapping must be a JSON object, e.g. {\"date\": \"Posting Date\"}")
    with _upload_to_disk(file) as path, _store() as store:
        return _run(workflow.ingest_file, store, path, source_type, source_name or None, mapping)


@app.post("/api/ingest_many")
def api_ingest_many(files: list[UploadFile] = File(...), source_type: str = Form("gl"), source_name: str = Form(""),
                    column_mapping: str = Form("")):
    """Several files with the same layout (e.g. one bank statement per month) become ONE source."""
    mapping = None
    if column_mapping.strip():
        try:
            mapping = json.loads(column_mapping)
            if not isinstance(mapping, dict):
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=400, detail="column_mapping must be a JSON object")
    with ExitStack() as stack:
        paths = [stack.enter_context(_upload_to_disk(f)) for f in files]
        with _store() as store:
            return _run(workflow.ingest_files, store, paths, source_type, source_name or None, mapping)


@app.post("/api/preview")
def api_preview(file: UploadFile = File(...), source_type: str = Form("gl"), column_mapping: str = Form("")):
    """Show how a file would be read (nothing is saved): header row, column mapping, sample rows, stats, warnings."""
    mapping = None
    if column_mapping.strip():
        try:
            mapping = json.loads(column_mapping)
            if not isinstance(mapping, dict):
                raise ValueError
        except ValueError:
            raise HTTPException(status_code=400, detail="column_mapping must be a JSON object")
    with _upload_to_disk(file) as path:
        return _run(workflow.preview, path, source_type, mapping)


@app.delete("/api/sources/{source_id}")
def api_delete_source(source_id: str):
    with _store() as store:
        if not store.delete_source(source_id):
            raise HTTPException(status_code=404, detail="Source not found")
    return {"deleted": source_id, "note": "Match results were cleared; re-run matching."}


# -- matching & results --------------------------------------------------

@app.post("/api/match")
def api_match(amount_tolerance: float = Form(0.01), date_tolerance: int = Form(3),
              vendor_threshold: float = Form(0.8), ignore_sign: bool = Form(False), name: str = Form(""),
              engine: str = Form("rules"), min_probability: float = Form(0.7), totals_tolerance_pct: float = Form(0.1),
              period_scope: bool = Form(False)):
    with _store() as store:
        return _run(workflow.run_reconciliation, store, amount_tolerance, date_tolerance, vendor_threshold,
                    ignore_sign, name, engine, min_probability, totals_tolerance_pct, period_scope)


@app.get("/api/results")
def api_results():
    with _store() as store:
        return workflow.get_results(store)


@app.get("/api/summary")
def api_summary():
    with _store() as store:
        r = workflow.get_results(store)
    s = r["summary"]
    return {
        "sources": [{"id": x["id"], "name": x["name"], "type": x["type"], "count": x["record_count"]}
                    for x in r["sources"]],
        "match_groups": s["match_groups"],
        "exceptions": s["exceptions"],
        "open_exceptions": s["open_exceptions"],
    }


# -- exceptions ----------------------------------------------------------

@app.post("/api/exceptions/{exception_id}/resolve")
def api_resolve(exception_id: str, status: str = Form("resolved"), resolution: str = Form(""), actor: str = Form("user")):
    with _store() as store:
        exc = _run(workflow.set_exception_status, store, exception_id, status, resolution, (actor or "user").strip()[:80] or "user")
    return {"id": exc["id"], "status": exc["status"], "resolution": exc["resolution"],
            "resolved_at": exc["resolved_at"]}


@app.get("/api/exceptions/{exception_id}/comments")
def api_comments(exception_id: str):
    with _store() as store:
        return {"comments": signoff.list_comments(store, exception_id)}


@app.post("/api/exceptions/{exception_id}/comments")
def api_add_comment(exception_id: str, comment: str = Form(...), author: str = Form("")):
    with _store() as store:
        return _run(signoff.add_comment, store, exception_id, author, comment)


@app.get("/api/comments/counts")
def api_comment_counts():
    """How many comments each exception has (the Needs review tab shows this as a badge)."""
    with _store() as store:
        return {"counts": store.comment_counts()}


# -- dashboard, checks, sign-off, audit, queries ---------------------------

@app.get("/api/dashboard")
def api_dashboard():
    with _store() as store:
        return _run(build_dashboard, store)


@app.get("/api/checks")
def api_checks(history_id: str = ""):
    """The reliability battery for the live results (or for a saved run when history_id is given)."""
    with _store() as store:
        return _run(workflow.get_checks, store, history_id or None)


@app.get("/api/signoff")
def api_signoff(history_id: str = ""):
    with _store() as store:
        return _run(signoff.get_signoff, store, history_id or None)


@app.post("/api/signoff")
def api_signoff_act(action: str = Form(...), reviewer: str = Form(""), comment: str = Form(""), history_id: str = Form("")):
    with _store() as store:
        return _run(signoff.act, store, action, reviewer, comment, history_id or None)


@app.get("/api/audit")
def api_audit(history_id: str = "", limit: int = 200):
    with _store() as store:
        return {"audit": signoff.audit_trail(store, history_id or None, limit)}


@app.get("/api/queries")
def api_queries(history_id: str = "", ai: bool = False):
    """Ready-to-send clarification requests for the open items, grouped by file."""
    with _store() as store:
        return _run(workflow.get_queries, store, history_id or None, ai)


@app.post("/api/exceptions/{exception_id}/explain")
def api_explain(exception_id: str):
    with _store() as store:
        return _run(workflow.explain, store, exception_id)


# -- AI helpers ----------------------------------------------------------

@app.post("/api/suggest-columns")
def api_suggest_columns(file: UploadFile = File(...)):
    """AI-assisted column detection (returns auto-detected mapping even when AI is off)."""
    with _upload_to_disk(file) as path:
        try:
            _, transactions = parse_file(path)
        except (ValueError, ImportError) as e:
            raise HTTPException(status_code=400, detail=str(e))
    headers = list(transactions[0].raw_data.keys()) if transactions else []
    from yoraito_recon.ai import suggest_columns
    return {
        "headers": headers,
        "auto_detected": detect_columns(headers),
        "ai_suggested": suggest_columns(headers, [t.raw_data for t in transactions[:3]]),
    }


@app.get("/api/engine")
def api_engine():
    """Is the optional probabilistic (Splink) engine installed?"""
    return workflow.engine_status()


@app.get("/api/duplicates")
def api_duplicates(min_probability: float = 0.85):
    """Possible double-entered items within each source (no AI needed)."""
    with _store() as store:
        return _run(workflow.find_duplicates, store, min_probability)


@app.get("/api/anomalies")
def api_anomalies():
    with _store() as store:
        txns = store.get_transactions()
    from yoraito_recon.ai import detect_anomalies
    return {"anomalies": detect_anomalies(txns)}


# -- exports -------------------------------------------------------------

@app.get("/api/report")
def api_report():
    with _store() as store:
        text = generate_report(store)
    return PlainTextResponse(text, headers={"Content-Disposition": 'attachment; filename="reconciliation-report.txt"'})


_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _xlsx_response(filename: str, data: bytes) -> Response:
    return Response(data, media_type=_XLSX, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/export/excel")
def api_export_excel():
    """The reconciliation workbook (.xlsx) for the current results."""
    with _store() as store:
        filename, data = _run(workflow.build_excel, store)
    return _xlsx_response(filename, data)


# -- history -------------------------------------------------------------

@app.get("/api/history")
def api_history():
    with _store() as store:
        return {"history": workflow.list_history(store)}


@app.get("/api/history/{history_id}")
def api_history_entry(history_id: str):
    with _store() as store:
        entry = _run(workflow.get_history_entry, store, history_id)
    entry["results"] = entry.pop("snapshot")
    return entry


@app.get("/api/history/{history_id}/excel")
def api_history_excel(history_id: str):
    with _store() as store:
        filename, data = _run(workflow.build_excel, store, history_id)
    return _xlsx_response(filename, data)


@app.post("/api/history/{history_id}/rename")
def api_history_rename(history_id: str, name: str = Form(...)):
    with _store() as store:
        return _run(workflow.rename_history_entry, store, history_id, name)


@app.delete("/api/history")
def api_history_delete_all():
    with _store() as store:
        return {"deleted": store.delete_history()}


@app.delete("/api/history/{history_id}")
def api_history_delete(history_id: str):
    with _store() as store:
        _run(workflow.delete_history_entry, store, history_id)
    return {"deleted": history_id}


@app.get("/api/evidence")
def api_evidence():
    with _workdir() as workdir, _store() as store:
        zip_path = generate_evidence_pack(store, str(workdir / "evidence"))
        data = Path(zip_path).read_bytes()
    return Response(data, media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="evidence-pack.zip"'})


# -- maintenance ---------------------------------------------------------

@app.post("/api/reset")
def api_reset(confirm: str = Form(""), include_history: str = Form("no")):
    """Clear the working data (sources, transactions, results). Requires confirm=yes.

    The history is kept unless include_history=yes.
    """
    if confirm != "yes":
        raise HTTPException(status_code=400, detail="Send confirm=yes to delete the data.")
    with _store() as store:
        store.reset_all(include_history=(include_history == "yes"))
    return {"reset": True, "history_deleted": include_history == "yes"}


def main():
    import uvicorn
    port = int(os.environ.get("YORAITO_PORT", DEFAULT_PORT))
    host = os.environ.get("YORAITO_HOST", "127.0.0.1")
    url = f"http://{'localhost' if host in LOOPBACK_HOSTS else host}:{port}"
    print(f"Starting yoraito-recon web app on {url}")
    from yoraito_recon.storage import default_db_path
    print(f"Database: {default_db_path()}")
    if not os.environ.get("YORAITO_NO_BROWSER"):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
