"""FastAPI app: REST API + static single-page UI."""
import json
import os
import tempfile
import threading

from fastapi import Body, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import checks, config, db, extract, pipeline, seed

app = FastAPI(title="InvoiceIQ", version="1.0")
db.get_conn()
seed.seed_if_empty()

ALLOWED = {".pdf", ".png", ".jpg", ".jpeg"}


def _manifest():
    p = os.path.join(config.SAMPLES_DIR, "manifest.json")
    return json.load(open(p)) if os.path.exists(p) else []


def _run_row(r, with_detail=False):
    out = dict(r)
    for k in ("extraction", "findings", "po_match", "email_draft", "meta"):
        out[k] = db.loads(out.get(k))
    if not with_detail:
        for k in ("extraction", "findings", "po_match", "email_draft", "meta"):
            out.pop(k, None)
        out.pop("stored_path", None)
    else:
        out.pop("stored_path", None)
    out["status"] = out.get("final_status") or out.get("decision")
    return out


@app.get("/api/state")
def state():
    prov = extract.llm_provider()
    return dict(
        capabilities=dict(llm_provider=prov, llm_model=(config.ANTHROPIC_MODEL if prov == "anthropic" else config.GEMINI_MODEL if prov else None),
                          ocr=extract.ocr_available(), extractor_mode=config.EXTRACTOR, stage_delay=config.STAGE_DELAY),
        policy=db.get_policy(), policy_labels=config.POLICY_LABELS, defaults=config.DEFAULT_POLICY,
        vendors=seed.vendors(), pos=[seed.po_summary(p) for p in seed.pos()], stages=pipeline.STAGES)


@app.get("/api/stats")
def stats():
    rows = db.query("SELECT decision, final_status, total, duration_ms, state FROM runs")
    done = [r for r in rows if r["state"] == "done"]
    n = len(done)
    auto = [r for r in done if r["decision"] == "APPROVED" and not r["final_status"]]
    pending = [r for r in done if r["decision"] in ("REVIEW", "HOLD", "INFO_NEEDED") and not r["final_status"]]
    held = [r for r in done if (r["final_status"] or r["decision"]) in ("HOLD", "REJECTED", "INFO_NEEDED")]
    return dict(
        total=n, running=len(rows) - n,
        touchless_rate=round(len(auto) / n * 100, 1) if n else 0,
        auto_approved=len(auto), needs_attention=len(pending),
        approved_value=round(sum(r["total"] or 0 for r in done if (r["final_status"] or r["decision"]) == "APPROVED"), 2),
        held_value=round(sum(r["total"] or 0 for r in held), 2),
        avg_seconds=round(sum(r["duration_ms"] or 0 for r in done) / n / 1000, 2) if n else 0,
        by_status={s: sum(1 for r in done if (r["final_status"] or r["decision"]) == s)
                   for s in ("APPROVED", "REVIEW", "HOLD", "REJECTED", "INFO_NEEDED")})


@app.get("/api/runs")
def list_runs(limit: int = 200):
    return [_run_row(r) for r in db.query("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,))]


@app.get("/api/runs/{run_id}")
def get_run(run_id: int):
    r = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not r:
        raise HTTPException(404, "run not found")
    out = _run_row(r, with_detail=True)
    out["events"] = [dict(e, data=db.loads(e["data"])) for e in db.query("SELECT * FROM events WHERE run_id=? ORDER BY seq", (run_id,))]
    out["file_url"] = f"/api/runs/{run_id}/file"
    return out


@app.get("/api/runs/{run_id}/file")
def run_file(run_id: int):
    r = db.one("SELECT stored_path, mime, filename FROM runs WHERE id=?", (run_id,))
    if not r or not os.path.exists(r["stored_path"]):
        raise HTTPException(404)
    return FileResponse(r["stored_path"], media_type=r["mime"], filename=r["filename"],
                        headers={"Content-Disposition": f'inline; filename="{r["filename"]}"'})


@app.post("/api/runs")
async def upload(file: UploadFile = File(...)):
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in ALLOWED:
        raise HTTPException(400, f"Unsupported file type '{ext}'. Upload a PDF, PNG or JPG invoice.")
    content = await file.read()
    if len(content) > 15 * 1024 * 1024:
        raise HTTPException(400, "File too large (15 MB max)")
    with tempfile.NamedTemporaryFile(delete=False, suffix=ext) as tmp:
        tmp.write(content)
    try:
        run_id = pipeline.start_run(tmp.name, os.path.basename(file.filename))
    finally:
        os.unlink(tmp.name)
    return dict(id=run_id)


@app.post("/api/runs/{run_id}/action")
def run_action(run_id: int, body: dict = Body(...)):
    if body.get("action") not in ("approve", "reject", "reopen"):
        raise HTTPException(400, "action must be approve | reject | reopen")
    if not pipeline.apply_action(run_id, body["action"], (body.get("note") or "")[:300]):
        raise HTTPException(409, "run not finished or not found")
    return get_run(run_id)


@app.post("/api/runs/{run_id}/reprocess")
def run_reprocess(run_id: int):
    if not pipeline.reprocess(run_id):
        raise HTTPException(404)
    return dict(id=run_id)


@app.get("/api/samples")
def samples():
    out = []
    for m in _manifest():
        out.append(dict(m, url=f"/samples/{m['file']}"))
    return out


@app.post("/api/samples/{sample_id}/run")
def run_sample(sample_id: str):
    m = next((m for m in _manifest() if m["id"] == sample_id), None)
    if not m:
        raise HTTPException(404, "unknown sample")
    return dict(id=pipeline.start_run(os.path.join(config.SAMPLES_DIR, m["file"]), m["file"], sample_id=sample_id))


@app.post("/api/samples/run-all")
def run_all_samples():
    """Process the whole demo set in order (order matters: later invoices depend on earlier ledger state)."""
    def worker():
        for m in sorted(_manifest(), key=lambda x: x["order"]):
            rid = pipeline.start_run(os.path.join(config.SAMPLES_DIR, m["file"]), m["file"], sample_id=m["id"], background=False)
            pipeline.process_run(rid)
    threading.Thread(target=worker, daemon=True).start()
    return dict(started=True)


@app.post("/api/demo/reset")
def demo_reset():
    pipeline.reset_demo()
    return dict(ok=True)


@app.put("/api/policy")
def put_policy(body: dict = Body(...)):
    try:
        return db.set_policy(body)
    except (ValueError, TypeError) as e:
        raise HTTPException(400, f"invalid policy value: {e}")


@app.post("/api/policy/reset")
def policy_reset():
    return db.reset_policy()


@app.api_route("/api/health", methods=["GET", "HEAD"])
def health():
    return dict(ok=True)


app.mount("/samples", StaticFiles(directory=config.SAMPLES_DIR), name="samples")
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")


@app.api_route("/", methods=["GET", "HEAD"])
def index():
    return FileResponse(os.path.join(config.STATIC_DIR, "index.html"))
