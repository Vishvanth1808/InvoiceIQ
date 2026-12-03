"""The end-to-end process: PDF in -> reasoned decision out, with every stage observable.

Stages (each emits start/finish events that the live run view renders):
  intake -> read -> extract -> verify -> vendor -> duplicate -> po -> match -> decide

Design rules:
  * Cheapest check first   - an identical file is rejected at intake, before any OCR/LLM cost.
  * LLM reads, rules decide - the model only extracts; money decisions come from deterministic, named rules.
  * Fail closed            - any internal error routes the invoice to a human; it can never auto-approve.
  * Everything is explained - each finding carries a title, evidence and a recommended action.
"""
import hashlib
import os
import shutil
import threading
import time
import uuid

from . import checks, config, db, extract, seed
from .checks import F, worst
from .textutil import fmt_money, invoice_key

STAGES = [
    ("intake", "Receive & fingerprint"),
    ("read", "Read document"),
    ("extract", "Extract fields"),
    ("verify", "Verify extraction"),
    ("vendor", "Validate vendor"),
    ("duplicate", "Duplicate screening"),
    ("po", "Find purchase order"),
    ("match", "Match against PO"),
    ("decide", "Policy decision"),
]
LEAD = {"APPROVED": "Auto-approved", "REVIEW": "Needs review", "HOLD": "On hold",
        "REJECTED": "Rejected", "INFO_NEEDED": "Information needed"}


# ------------------------------------------------------------------------------------------
def start_run(src_path, filename, sample_id=None, background=True):
    """Store the file, create the run row and (by default) process it in a worker thread."""
    ext = os.path.splitext(filename)[1].lower() or ".pdf"
    stored = os.path.join(config.UPLOAD_DIR, f"{uuid.uuid4().hex[:12]}{ext}")
    shutil.copyfile(src_path, stored)
    with open(stored, "rb") as fh:
        sha = hashlib.sha256(fh.read()).hexdigest()
    run_id = db.execute(
        "INSERT INTO runs(created_at, filename, stored_path, sha256, mime, state, sample_id) VALUES(?,?,?,?,?,'queued',?)",
        (time.time(), filename, stored, sha, extract.guess_mime(filename), sample_id))
    db.emit(run_id, "intake", "queued", "Queued")
    if background:
        threading.Thread(target=process_run, args=(run_id,), daemon=True).start()
    return run_id


def reprocess(run_id):
    run = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not run:
        return None
    db.execute("DELETE FROM events WHERE run_id=?", (run_id,))
    db.execute("DELETE FROM ledger WHERE run_id=?", (run_id,))
    db.execute("UPDATE runs SET state='queued', decision=NULL, final_status=NULL, resolved_by=NULL, resolution_note=NULL, "
               "summary=NULL, recommended_action=NULL, extraction=NULL, findings=NULL, po_match=NULL, email_draft=NULL, "
               "finished_at=NULL, duration_ms=NULL, po_number=NULL, vendor_id=NULL WHERE id=?", (run_id,))
    threading.Thread(target=process_run, args=(run_id,), daemon=True).start()
    return run_id


# ------------------------------------------------------------------------------------------
def process_run(run_id):
    run = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
    policy = db.get_policy()
    t_start = time.time()
    findings, ctx = [], dict(extraction=None, po_match=None, vendor=None, po=None, norm=None, data=None)
    db.execute("UPDATE runs SET state='running' WHERE id=?", (run_id,))

    def begin(stage, msg=""):
        db.emit(run_id, stage, "running", msg)

    def done(stage, msg, fs=None, data=None):
        fs = fs or []
        findings.extend(fs)
        db.emit(run_id, stage, "done", msg, dict(outcome=worst(fs) if fs else "pass", findings=fs, **(data or {})))
        db.execute("UPDATE runs SET findings=? WHERE id=?", (db.dumps(findings), run_id))
        if config.STAGE_DELAY:
            time.sleep(config.STAGE_DELAY)

    def skip(stage, msg):
        db.emit(run_id, stage, "skipped", msg)

    try:
        _run_stages(run, run_id, policy, ctx, findings, begin, done, skip)
    except Exception as e:  # FAIL CLOSED: never auto-approve something we could not fully evaluate
        import traceback
        traceback.print_exc()
        findings.append(F("decide", "internal_error", "warn", f"Processing error: {type(e).__name__}",
                          str(e)[:300], action="Routed to a human reviewer because the automated checks could not complete."))
        db.emit(run_id, "decide", "error", f"{type(e).__name__}: {e}"[:200])
    _finalise(run_id, policy, ctx, findings, t_start)


def _run_stages(run, run_id, policy, ctx, findings, begin, done, skip):
    path, mime, sha = run["stored_path"], run["mime"], run["sha256"]
    names = dict(STAGES)

    # ---- 1. intake: fingerprint + exact-duplicate short-circuit ------------------------------
    begin("intake", "Hashing the file and checking for an identical earlier upload")
    size = os.path.getsize(path)
    prior = db.one("SELECT id, invoice_number, decision, final_status FROM runs WHERE sha256=? AND id<? "
                   "AND decision IN ('APPROVED','REVIEW','HOLD','INFO_NEEDED') AND COALESCE(final_status,'')!='REJECTED' "
                   "ORDER BY id LIMIT 1", (sha, run_id))
    meta = f"{run['filename']} - {size / 1024:.0f} KB - sha256 {sha[:12]}..."
    if prior:
        done("intake", meta, [F("intake", "dup_file", "reject",
                                f"Identical file already processed (run #{prior['id']})",
                                f"Byte-for-byte the same document as run #{prior['id']} (invoice {prior['invoice_number'] or 'n/a'}, "
                                f"{prior['final_status'] or prior['decision']}). Rejected before any OCR/LLM work was spent on it.",
                                action="Do not pay twice. No further action.", data=dict(original_run=prior["id"]))])
        for k, _ in STAGES[1:-1]:
            skip(k, "Skipped - identical file already processed")
        return
    done("intake", meta, [F("intake", "new_file", "pass", "New document", "No identical file has been processed before.")])

    # ---- 2. read -------------------------------------------------------------------------------
    begin("read", "Looking for a text layer; falling back to OCR for scans")
    doc = extract.read_document(path, mime)
    ctx["doc"] = doc
    msg = f"{doc['method']} - {doc['pages']} page(s)" + (f" - OCR confidence {doc['ocr_conf']:.0f}%" if doc["ocr_conf"] is not None else "")
    if doc.get("prep"):
        msg += " - image prepared: " + ", ".join(doc["prep"])
    done("read", msg, [], data=dict(kind=doc["kind"], method=doc["method"], ocr_conf=doc["ocr_conf"], pages=doc["pages"],
                                    chars=len(doc["text"]), preview=doc["text"][:600], prep=doc.get("prep") or []))

    # ---- 3. extract ----------------------------------------------------------------------------
    begin("extract", "Extracting structured fields")
    ex = extract.extract(path, mime, doc, log=lambda m: db.emit(run_id, "extract", "info", m))
    grounded = doc["text"] if ex["llm"] else None
    # self-correction: if an LLM extraction fails arithmetic, show the model its own discrepancy and ask once more
    if ex["llm"]:
        pre, _ = checks.verify_extraction(ex["data"], ex["conf"], doc, policy, grounded)
        bad = checks.arith_issues(pre)
        if bad:
            db.emit(run_id, "extract", "info", "Arithmetic check failed on the model output - re-asking with the discrepancy")
            try:
                ex2 = extract.retry_with_feedback(path, mime, "; ".join(f"{b['title']} ({b['detail']})" for b in bad))
                pre2, _ = checks.verify_extraction(ex2["data"], ex2["conf"], doc, policy, grounded)
                if len(checks.arith_issues(pre2)) < len(bad):
                    ex.update(ex2)
                    db.emit(run_id, "extract", "info", "Second attempt passed the arithmetic checks - using it")
            except Exception as e:
                db.emit(run_id, "extract", "info", f"Retry failed ({type(e).__name__}) - keeping the first extraction")
    data, conf = ex["data"], ex["conf"]
    ctx["data"] = data
    n_fields = sum(1 for k in ("vendor_name", "vendor_tax_id", "invoice_number", "invoice_date", "total", "po_reference") if data.get(k))
    ctx["extraction"] = dict(data=data, conf=conf, method=ex["method"], notes=ex["notes"],
                             doc=dict(kind=doc["kind"], method=doc["method"], ocr_conf=doc["ocr_conf"], pages=doc["pages"]))
    db.execute("UPDATE runs SET extraction=?, vendor_name=?, invoice_number=?, invoice_key=?, invoice_date=?, total=? WHERE id=?",
               (db.dumps(ctx["extraction"]), data.get("vendor_name"), data.get("invoice_number"),
                invoice_key(data["invoice_number"]) if data.get("invoice_number") else None,
                data.get("invoice_date"), data.get("total"), run_id))
    done("extract", f"{ex['method']} - {n_fields}/6 header fields, {len(data['lines'])} line item(s)", [],
         data=dict(extraction=ctx["extraction"]))

    # ---- 4. verify -------------------------------------------------------------------------------
    begin("verify", "Checking completeness, arithmetic and tax treatment")
    fv, norm = checks.verify_extraction(data, conf, doc, policy, grounded)
    ctx["norm"] = norm
    db.execute("UPDATE runs SET net=? WHERE id=?", (norm["net"], run_id))
    done("verify", f"net {fmt_money(norm['net'])} + tax {fmt_money(norm['tax'] or 0)} = total {fmt_money(norm['total'])}"
         + (" (tax-inclusive)" if norm["inclusive"] else ""), fv, data=dict(norm=norm))

    # ---- 5. vendor -------------------------------------------------------------------------------
    begin("vendor", "Matching against the approved vendor master")
    vendor, fvd, score = checks.check_vendor(data, policy, doc)
    ctx["vendor"] = vendor
    if vendor:
        db.execute("UPDATE runs SET vendor_id=? WHERE id=?", (vendor["id"], run_id))
    done("vendor", f"{vendor['name']} ({vendor['id']})" if vendor else "No approved vendor matched", fvd)
    vendor_rejected = vendor is None and any(x["sev"] in ("reject", "block") for x in fvd)

    # ---- 6. duplicates ---------------------------------------------------------------------------
    begin("duplicate", "Screening by invoice number, then by amount/date/content")
    fdup = checks.check_duplicates(run_id, data, vendor, policy)
    done("duplicate", fdup[0]["title"], fdup)

    # ---- 7/8. PO ---------------------------------------------------------------------------------
    if vendor_rejected:
        skip("po", "Skipped - vendor is not identified, no point matching to a PO")
        skip("match", "Skipped")
    else:
        begin("po", "Resolving the purchase order (printed reference, else inferred from content)")
        po, method, fpo, extra = checks.resolve_po(data, vendor, norm, policy)
        ctx["po"] = po
        done("po", (f"{po['po_number']} via {method}" if po else "No PO resolved"), fpo, data=extra)
        if po:
            db.execute("UPDATE runs SET po_number=? WHERE id=?", (po["po_number"], run_id))
            begin("match", "Line-level and PO-level matching, tolerance and cumulative balance")
            fm, match = checks.match_to_po(data, norm, po, method, policy)
            match["candidates"] = extra.get("candidates", [])
            ctx["po_match"] = match
            db.execute("UPDATE runs SET po_match=? WHERE id=?", (db.dumps(match), run_id))
            done("match", f"{match['mode']} match against {po['po_number']} - {match['balance']['pct_billed_after']:.0f}% of PO billed after this invoice",
                 fm, data=dict(po_match=match))
        else:
            skip("match", "Skipped - no PO to match against")


def _build_summary(decision, findings, ctx):
    data = ctx.get("data") or {}
    vend = (ctx.get("vendor") or {}).get("name") or data.get("vendor_name") or "Vendor"
    if decision == "APPROVED":
        pm = ctx.get("po_match") or {}
        extra = " Tax-inclusive pricing was normalised." if any(f["code"] == "tax_inclusive" for f in findings) else ""
        return (f"{vend} is an approved vendor, invoice {data.get('invoice_number')} matches {pm.get('po_number')} "
                f"({pm.get('mode')} match): billed net {fmt_money(pm.get('billed_net'))} vs {fmt_money(pm.get('expected_net'))} at PO prices, "
                f"{pm.get('balance', {}).get('pct_billed_after', 0):.0f}% of the PO billed. No duplicates. "
                f"{fmt_money(data.get('total'))} released for payment.{extra}")
    top = [f for f in findings if f["sev"] == worst(findings)]
    # collapse repeats (e.g. one 'quantity exceeds' per line) and let the PO-level finding speak for the line-level ones
    codes = {f["code"] for f in top}
    seen, titles = set(), []
    for f in top:
        if f["code"] == "qty_over" and "po_over" in codes:
            continue
        if f["code"] in seen:
            continue
        seen.add(f["code"])
        n = sum(1 for g in top if g["code"] == f["code"])
        titles.append(f["title"] if n == 1 else f"{f['title'].split(':')[0]} on {n} lines")
    shown = len(top) - sum(1 for f in top if f["code"] == "qty_over" and "po_over" in codes)
    rest_warn = sum(1 for f in findings if f["sev"] in ("warn", "block", "missing") and f not in top)
    s = "; ".join(titles[:3]) + "."
    if rest_warn:
        s += f" Plus {rest_warn} other flag(s)."
    return s


def _finalise(run_id, policy, ctx, findings, t_start):
    decision = checks.decide(findings)
    order = sorted(findings, key=lambda f: -checks.SEV_RANK[f["sev"]])
    actions = []
    has_po_over = any(f["code"] == "po_over" for f in findings)
    for f in order:
        if f["code"] == "qty_over" and has_po_over:       # the PO-level action already covers every line
            continue
        if f.get("action") and f["action"] not in actions:
            actions.append(f["action"])
    recommended = "\n".join(actions[:3]) if actions else None
    if decision == "APPROVED":
        recommended = "None - queued for payment."
    summary = _build_summary(decision, findings, ctx)
    email = checks.draft_email(decision, findings, ctx.get("data") or {}, ctx.get("vendor")) if decision != "APPROVED" else None
    db.execute("UPDATE runs SET state='done', decision=?, summary=?, recommended_action=?, findings=?, email_draft=?, "
               "po_match=?, finished_at=?, duration_ms=?, meta=? WHERE id=?",
               (decision, summary, recommended, db.dumps(findings), db.dumps(email) if email else None,
                db.dumps(ctx["po_match"]) if ctx.get("po_match") else None, time.time(),
                int((time.time() - t_start) * 1000), db.dumps(dict(policy=policy)), run_id))
    if decision == "APPROVED":
        commit_ledger(run_id)
    db.emit(run_id, "decide", "done", f"{LEAD[decision]}", dict(decision=decision, summary=summary, recommended_action=recommended,
                                                                   outcome=worst(findings), findings=[]))


# ------------------------------------------------------------------------------------------
def commit_ledger(run_id):
    """Record the invoice against the PO so later (split / partial) invoices see the reduced balance."""
    run = db.one("SELECT po_match FROM runs WHERE id=?", (run_id,))
    pm = db.loads(run["po_match"]) if run else None
    db.execute("DELETE FROM ledger WHERE run_id=?", (run_id,))
    if not pm:
        return
    for r in pm["rows"]:
        idx = r["po_line_idx"] if pm["mode"] == "itemised" else -1
        db.execute("INSERT INTO ledger(run_id, po_number, line_idx, qty, amount_net, created_at) VALUES(?,?,?,?,?,?)",
                   (run_id, pm["po_number"], idx, r["qty"] if idx >= 0 else 0, r["amount"], time.time()))


def apply_action(run_id, action, note=""):
    run = db.one("SELECT * FROM runs WHERE id=?", (run_id,))
    if not run or run["state"] != "done":
        return None
    if action == "approve":
        commit_ledger(run_id)
        db.execute("UPDATE runs SET final_status='APPROVED', resolved_by='reviewer', resolution_note=? WHERE id=?", (note, run_id))
        db.emit(run_id, "human", "done", f"Approved by reviewer{': ' + note if note else ''}")
    elif action == "reject":
        db.execute("DELETE FROM ledger WHERE run_id=?", (run_id,))
        db.execute("UPDATE runs SET final_status='REJECTED', resolved_by='reviewer', resolution_note=? WHERE id=?", (note, run_id))
        db.emit(run_id, "human", "done", f"Rejected by reviewer{': ' + note if note else ''}")
    elif action == "reopen":
        db.execute("DELETE FROM ledger WHERE run_id=?", (run_id,))
        db.execute("UPDATE runs SET final_status=NULL, resolved_by=NULL, resolution_note=NULL WHERE id=?", (run_id,))
        if run["decision"] == "APPROVED":
            commit_ledger(run_id)
        db.emit(run_id, "human", "done", "Reviewer decision cleared")
    return run_id


def reset_demo():
    for t in ("events", "ledger", "runs"):
        db.execute(f"DELETE FROM {t}")
    db.execute("DELETE FROM sqlite_sequence WHERE name IN ('runs','events','ledger')")
    db.reset_policy()
    for f in os.listdir(config.UPLOAD_DIR):
        try:
            os.remove(os.path.join(config.UPLOAD_DIR, f))
        except OSError:
            pass
