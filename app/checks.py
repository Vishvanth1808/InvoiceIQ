"""The decision rules. Every check returns *findings*; none of them mutates anything.

A finding is {stage, code, sev, title, detail, action, data}. Severity maps to the final decision:

    reject  -> REJECTED      (cannot ever be paid: unapproved vendor, exact duplicate)
    missing -> INFO_NEEDED   (cannot decide: a required field is absent / unreadable)
    block   -> HOLD          (a hard rule is broken: over-billing, price way off, suspected duplicate, tax-ID mismatch)
    warn    -> REVIEW        (a human should look: inferred PO, price drift, low confidence, high value)
    info/pass -> nothing to do

The LLM is never asked to decide anything. It only reads documents; these rules decide, so every
outcome can be traced to a named rule and a number.
"""
import re
from datetime import datetime, timedelta

from . import db, seed
from .textutil import (days_between, desc_similarity, fmt_money, invoice_key, name_similarity, norm_alnum)

SEV_RANK = {"pass": 0, "info": 1, "warn": 2, "missing": 3, "block": 4, "reject": 5}
DECISION_OF = {"reject": "REJECTED", "missing": "INFO_NEEDED", "block": "HOLD", "warn": "REVIEW"}
PRECEDENCE = ["REJECTED", "INFO_NEEDED", "HOLD", "REVIEW", "APPROVED"]


def F(stage, code, sev, title, detail="", action=None, data=None):
    return dict(stage=stage, code=code, sev=sev, title=title, detail=detail, action=action, data=data or {})


def worst(findings):
    return max((f["sev"] for f in findings), key=lambda s: SEV_RANK[s], default="pass")


def decide(findings):
    sev = worst(findings)
    return DECISION_OF.get(sev, "APPROVED")


# ==========================================================================================
# Stage: verify extraction
# ==========================================================================================
REQUIRED = {"invoice_number": "invoice number", "invoice_date": "invoice date",
            "total": "total amount", "vendor_name": "vendor name"}


def verify_extraction(data, conf, doc, policy, grounded_text=None):
    """Arithmetic + completeness checks. Returns (findings, norm) where norm has the tax-normalised numbers."""
    st, f = "verify", []
    tol = 0.05
    missing = [k for k in REQUIRED if data.get(k) in (None, "")]
    if missing:
        names = [REQUIRED[k] for k in missing]
        f.append(F(st, "missing_fields", "missing", "Missing required field(s): " + ", ".join(names),
                   "An invoice cannot be paid or de-duplicated without these.",
                   action="Ask the vendor to re-send the invoice including: " + ", ".join(names) + ".",
                   data=dict(fields=missing)))
    else:
        f.append(F(st, "fields_present", "pass", "All required fields present",
                   "Vendor, invoice number, date and total were all found."))

    lines = data.get("lines") or []
    total, tax, sub = data.get("total"), data.get("tax_amount"), data.get("subtotal")
    ls = round(sum(l["amount"] for l in lines), 2)
    inclusive = bool(data.get("prices_include_tax"))

    bad = [l for l in lines if abs(l["quantity"] * l["unit_price"] - l["amount"]) > max(0.02, 0.005 * l["amount"])]
    if bad:
        f.append(F(st, "line_math", "warn", f"{len(bad)} line(s) where qty x price does not equal the amount",
                   "; ".join(f"'{l['description'][:40]}': {l['quantity']:g} x {l['unit_price']:,.2f} != {l['amount']:,.2f}" for l in bad),
                   action="Check the document against the extracted lines (possible misread or vendor arithmetic error)."))

    net = None
    if not lines:
        f.append(F(st, "no_lines", "warn", "No line items could be read",
                   "Matching will fall back to the invoice total only.",
                   action="Open the document and confirm what was billed."))
        net = sub if sub is not None else ((total - (tax or 0)) if total is not None else None)
    elif total is None:
        net = sub if sub is not None else ls
    elif inclusive or (sub is None and tax and abs(ls - total) <= tol and abs(ls + tax - total) > tol):
        inclusive = True
        net = round(total - (tax or 0), 2)
        f.append(F(st, "tax_inclusive", "info", "Tax-inclusive pricing detected",
                   f"Printed prices already include tax: total {fmt_money(total)} = net {fmt_money(net)} + tax {fmt_money(tax)}. "
                   f"Comparing against the PO on the net amount so tax is not double-counted.",
                   data=dict(total=total, tax=tax, net=net)))
        if abs(ls - total) > tol:
            f.append(F(st, "sum_mismatch", "warn", "Line items do not add up to the tax-inclusive total",
                       f"Lines sum to {fmt_money(ls)} but the total is {fmt_money(total)}.",
                       action="Check the document against the extracted lines."))
    elif sub is not None:
        net = sub
        if abs(ls - sub) > tol:
            f.append(F(st, "sum_mismatch", "warn", "Line items do not add up to the subtotal",
                       f"Lines sum to {fmt_money(ls)} but the subtotal is {fmt_money(sub)}.",
                       action="Check the document against the extracted lines."))
        elif tax is not None and abs(sub + tax - total) > tol:
            f.append(F(st, "total_mismatch", "warn", "Subtotal + tax does not equal the total",
                       f"{fmt_money(sub)} + {fmt_money(tax)} = {fmt_money(sub + tax)}, document says {fmt_money(total)}.",
                       action="Vendor arithmetic error or misread number - verify before paying."))
        else:
            f.append(F(st, "arith_ok", "pass", "Arithmetic is consistent",
                       f"Lines {fmt_money(ls)} = subtotal; subtotal + tax {fmt_money(tax or 0)} = total {fmt_money(total)}."))
    else:
        t = tax or 0.0
        if abs(ls + t - total) <= tol:
            net = ls
            f.append(F(st, "arith_ok", "pass", "Arithmetic is consistent",
                       f"Lines {fmt_money(ls)} + tax {fmt_money(t)} = total {fmt_money(total)}."))
        else:
            net = round(total - t, 2)
            f.append(F(st, "total_mismatch", "warn", "Line items + tax do not equal the total",
                       f"Lines {fmt_money(ls)} + tax {fmt_money(t)} = {fmt_money(ls + t)}, document says {fmt_money(total)}.",
                       action="Vendor arithmetic error or misread number - verify before paying."))

    # confidence floors
    low = [k for k in ("invoice_number", "total", "vendor_name", "invoice_date")
           if data.get(k) not in (None, "") and conf.get(k, 1.0) < policy["min_field_confidence"]]
    if low:
        f.append(F(st, "low_confidence", "warn", "Low extraction confidence: " + ", ".join(low),
                   ", ".join(f"{k} {conf.get(k, 0):.0%}" for k in low),
                   action="Compare the highlighted fields with the document."))
    if doc.get("ocr_conf") is not None:
        if doc["ocr_conf"] < policy["ocr_min_confidence"]:
            f.append(F(st, "poor_scan", "warn", f"Poor scan quality (OCR confidence {doc['ocr_conf']:.0f}%)",
                       "Digits may be misread.", action="Request a cleaner copy or verify manually."))
        else:
            f.append(F(st, "ocr_ok", "info", f"Scanned document read via OCR (mean confidence {doc['ocr_conf']:.0f}%)",
                       "Image upload (photo or scan): read with OCR." if doc.get("kind") == "image"
                       else "Image-only PDF: no text layer, so the page was rasterised and OCR'd."))

    # grounding: an LLM-extracted value must actually appear in the document text (anti-hallucination)
    if grounded_text:
        flat = norm_alnum(grounded_text)
        digits = re.sub(r"\D", "", grounded_text)
        ungrounded = []
        if data.get("invoice_number") and norm_alnum(data["invoice_number"]) not in flat:
            ungrounded.append("invoice number")
        if total is not None and re.sub(r"\D", "", f"{total:.2f}") not in digits:
            ungrounded.append("total")
        if ungrounded:
            f.append(F(st, "ungrounded", "warn", "Extracted value not found in document text: " + ", ".join(ungrounded),
                       "Possible model misread/hallucination.", action="Verify against the PDF."))

    try:
        if data.get("invoice_date") and datetime.strptime(data["invoice_date"], "%Y-%m-%d") > datetime.now() + timedelta(days=1):
            f.append(F(st, "future_date", "warn", "Invoice is dated in the future", data["invoice_date"],
                       action="Confirm the invoice date with the vendor."))
    except ValueError:
        pass

    factor = (net / total) if (inclusive and total and net) else 1.0
    nlines = [dict(description=l["description"], quantity=l["quantity"], unit_net=round(l["unit_price"] * factor, 4),
                   amount_net=round(l["amount"] * factor, 2)) for l in lines]
    eff_rate = (tax / net) if (net and tax is not None and net > 0) else data.get("tax_rate")
    norm = dict(net=net, tax=tax, total=total, inclusive=inclusive, lines=nlines, tax_rate=eff_rate,
                currency=data.get("currency") or "USD")
    return f, norm


def arith_issues(f):
    return [x for x in f if x["code"] in ("line_math", "sum_mismatch", "total_mismatch")]


# ==========================================================================================
# Stage: vendor validation
# ==========================================================================================
def check_vendor(data, policy, doc=None):
    st, f = "vendor", []
    vendors = seed.vendors()
    name, tid = data.get("vendor_name"), data.get("vendor_tax_id")
    if not name and not tid:
        return None, [F(st, "vendor_unreadable", "warn", "Vendor could not be identified",
                        action="Identify the vendor manually.")], None

    by_tax = next((v for v in vendors if tid and norm_alnum(v["tax_id"]) == norm_alnum(tid)), None)
    scored = sorted(((max([name_similarity(name or "", v["name"])] + [name_similarity(name or "", a) for a in v["aliases"]]), v)
                     for v in vendors), key=lambda t: -t[0])
    best_score, best = scored[0]

    if by_tax:
        v = by_tax
        sc = max([name_similarity(name or "", v["name"])] + [name_similarity(name or "", a) for a in v["aliases"]])
        if sc >= policy["vendor_name_review"]:
            f.append(F(st, "vendor_ok", "pass", f"Approved vendor: {v['name']} ({v['id']})",
                       f"Tax ID {tid} matches the vendor master; name similarity {sc:.0f}%.", data=dict(score=sc)))
        else:
            f.append(F(st, "vendor_name_differs", "warn", f"Tax ID matches {v['name']} but the printed name differs",
                       f"Printed '{name}' vs master '{v['name']}' ({sc:.0f}%).",
                       action="Confirm the vendor has not changed legal entity."))
    elif best_score >= policy["vendor_name_review"]:
        v = best
        if tid and norm_alnum(tid) != norm_alnum(v["tax_id"]):
            f.append(F(st, "tax_id_mismatch", "block",
                       f"Possible impersonation: looks like {v['name']} but Tax ID differs",
                       f"Printed name '{name}' is {best_score:.0f}% similar to approved vendor '{v['name']}', but the invoice "
                       f"Tax ID {tid} is not the vendor-master ID {v['tax_id']}. Classic look-alike / business-email-compromise pattern.",
                       action="Do NOT pay and do NOT reply to the sender. Verify via a phone number from the vendor master and alert Procurement/Security.",
                       data=dict(score=best_score, master_tax_id=v["tax_id"], printed_tax_id=tid, vendor_id=v["id"])))
        elif best_score >= policy["vendor_name_auto"] and (best_score >= 98 or not tid):
            sev = "pass" if best_score >= 98 else "warn"
            f.append(F(st, "vendor_name_match", sev, f"Vendor matched by name: {v['name']} ({v['id']})",
                       f"Name similarity {best_score:.0f}%; no Tax ID printed to confirm." if not tid else f"Name similarity {best_score:.0f}%.",
                       action=None if sev == "pass" else "Name-only match: confirm this is the approved vendor.",
                       data=dict(score=best_score)))
        else:
            f.append(F(st, "vendor_fuzzy", "warn", f"Vendor name is a fuzzy match to {v['name']} ({best_score:.0f}%)",
                       f"Printed '{name}'.", action="Confirm this is the approved vendor.", data=dict(score=best_score)))
    elif doc and doc.get("ocr_conf") is not None and doc["ocr_conf"] < policy["ocr_min_confidence"]:
        # We cannot tell "unknown vendor" from "OCR misread a known vendor" - never hard-reject on a read we don't trust.
        return None, [F(st, "vendor_unreadable_scan", "block", "Vendor not recognised - but the scan is too poor to trust the name",
                        f"Read as '{name}'{' (Tax ID ' + tid + ')' if tid else ''}; best match {best_score:.0f}%. "
                        f"With OCR confidence {doc['ocr_conf']:.0f}% this may be a misread of an approved vendor.",
                        action="Check the original image to identify the vendor, or ask for a cleaner copy. Not rejected automatically.")], None
    else:
        return None, [F(st, "vendor_unknown", "reject", "Vendor is not on the approved vendor list",
                        f"'{name}'{' (Tax ID ' + tid + ')' if tid else ''} matches no approved vendor (best name match "
                        f"{best_score:.0f}%, threshold {policy['vendor_name_review']}).",
                        action="Do not pay. Route to Vendor Onboarding; the vendor must be verified and approved first.")], None

    if v["status"] != "approved":
        f.append(F(st, "vendor_blocked", "reject", f"Vendor {v['name']} is {v['status']}",
                   action="Do not pay; contact Procurement."))
    return v, f, best_score


# ==========================================================================================
# Stage: duplicate screening
# ==========================================================================================
def _lines_alike(a, b):
    if not a or not b or len(a) != len(b):
        return False
    sims = [max(desc_similarity(x["description"], y["description"]) for y in b) for x in a]
    return sum(sims) / len(sims) >= 0.85


def check_duplicates(run_id, data, vendor, policy):
    """Only EARLIER runs count: the first invoice to arrive is the original, later look-alikes are the duplicates."""
    st = "duplicate"
    if not vendor:
        return [F(st, "dup_skipped", "info", "Duplicate screening skipped", "Vendor unresolved.")]
    prior = db.query(
        "SELECT id, invoice_number, invoice_key, invoice_date, total, po_number, decision, final_status, extraction "
        "FROM runs WHERE id < ? AND vendor_id = ? AND decision IN ('APPROVED','REVIEW','HOLD') "
        "AND COALESCE(final_status,'') != 'REJECTED' ORDER BY id", (run_id, vendor["id"]))
    key = invoice_key(data["invoice_number"]) if data.get("invoice_number") else None
    # 1. same vendor + same canonical invoice number
    for p in prior:
        if key and p["invoice_key"] == key:
            return [F(st, "dup_exact", "reject", f"Duplicate: invoice {p['invoice_number']} was already processed (run #{p['id']})",
                      f"Same vendor and same invoice number after normalising format ('{data['invoice_number']}' = '{p['invoice_number']}'). "
                      f"Original run #{p['id']} was {p['final_status'] or p['decision']}.",
                      action="Do not pay twice. Tell the vendor this invoice is already on file.",
                      data=dict(original_run=p["id"]))]
    # 2. different number, same economic content (re-issued invoice)
    for p in prior:
        ex = db.loads(p["extraction"], {}) or {}
        same_total = p["total"] is not None and data.get("total") is not None and abs(p["total"] - data["total"]) < 0.01
        gap = days_between(p["invoice_date"], data.get("invoice_date")) if p["invoice_date"] and data.get("invoice_date") else None
        close = gap is not None and gap <= policy["dup_window_days"]
        same_po = bool(p["po_number"]) and norm_alnum(p["po_number"]) == norm_alnum(data.get("po_reference") or "")
        alike = _lines_alike((ex.get("data") or {}).get("lines"), data.get("lines"))
        if same_total and close and (same_po or alike):
            return [F(st, "dup_suspected", "block",
                      f"Suspected duplicate of invoice {p['invoice_number']} (run #{p['id']}) under a new number",
                      f"Same vendor, identical total {fmt_money(data['total'])}, {gap} day(s) apart, "
                      f"{'identical line items' if alike else 'same PO'}, but invoice number {data['invoice_number']} differs from "
                      f"{p['invoice_number']}. Re-issued invoices are a common cause of double payment.",
                      action=f"Ask the vendor whether {data['invoice_number']} replaces {p['invoice_number']}. Pay only one.",
                      data=dict(original_run=p["id"], day_gap=gap))]
    return [F(st, "dup_none", "pass", "No duplicate found",
              f"Checked {len(prior)} earlier invoice(s) from this vendor by number, then by amount/date/content.")]


# ==========================================================================================
# Stage: find the PO
# ==========================================================================================
def _po_view(p):
    return seed.po_summary(p)


def resolve_po(data, vendor, norm, policy):
    """Returns (po_summary|None, method, findings, extra)."""
    st, f = "po", []
    all_pos = seed.pos()
    ref = data.get("po_reference")
    extra = dict(candidates=[])

    if ref:
        n = norm_alnum(ref)
        hit = next((p for p in all_pos if norm_alnum(p["po_number"]) == n), None)
        method = "explicit"
        if not hit and len(n) >= 4:
            sfx = [p for p in all_pos if norm_alnum(p["po_number"]).endswith(n)]
            if len(sfx) == 1:
                hit, method = sfx[0], "explicit (normalised)"
        if hit:
            view = _po_view(hit)
            if vendor and hit["vendor_id"] != vendor["id"]:
                other = next((v for v in seed.vendors() if v["id"] == hit["vendor_id"]), {})
                f.append(F(st, "po_wrong_vendor", "block", f"{hit['po_number']} was issued to a different vendor",
                           f"The PO belongs to {other.get('name', hit['vendor_id'])}, not {vendor['name']}.",
                           action="Do not pay. Confirm with the buyer who owns the PO."))
                return None, None, f, extra
            f.append(F(st, "po_found", "pass", f"{hit['po_number']} found ({method})",
                       f"Printed reference '{ref}' -> {hit['po_number']}; {hit['description']}. PO value {fmt_money(view['net_total'])}, "
                       f"{fmt_money(view['committed'])} already billed.",
                       data=dict(po_number=hit["po_number"])))
            return view, method, f, extra
        f.append(F(st, "po_not_found", "warn", f"PO reference '{ref}' does not exist in the procurement system",
                   "Trying to identify the intended PO from vendor and line items instead.",
                   action="Confirm the PO number with the vendor / buyer."))

    # ---- implied PO: no (valid) reference, so score this vendor's open POs on content -------------
    if not vendor:
        f.append(F(st, "po_none", "block", "No PO and no vendor to search with", action="No PO, no pay."))
        return None, None, f, extra
    net = norm["net"] or 0
    cands = []
    for p in all_pos:
        if p["vendor_id"] != vendor["id"]:
            continue
        view = _po_view(p)
        if view["remaining"] <= 0:
            continue
        lines = norm["lines"]
        wsum = sum(l["amount_net"] for l in lines) or 1
        line_sim = sum(max([desc_similarity(l["description"], pl["desc"]) for pl in p["lines"]] + [0]) * l["amount_net"]
                       for l in lines) / wsum if lines else 0.0
        fit = 1.0 if net <= view["remaining"] * (1 + policy["review_tol_pct"] / 100) else view["remaining"] / net
        score = 0.7 * line_sim + 0.3 * fit
        cands.append(dict(po_number=p["po_number"], score=round(score, 3), line_sim=round(line_sim, 3), amount_fit=round(fit, 3),
                          remaining=view["remaining"], description=p["description"]))
    cands.sort(key=lambda c: -c["score"])
    extra["candidates"] = cands
    if cands and cands[0]["score"] >= policy["implied_po_min_score"] and \
            (len(cands) == 1 or cands[0]["score"] - cands[1]["score"] >= policy["implied_po_margin"]):
        best = cands[0]
        po = next(p for p in all_pos if p["po_number"] == best["po_number"])
        runner = f" Runner-up {cands[1]['po_number']} scored {cands[1]['score']:.2f}." if len(cands) > 1 else ""
        f.append(F(st, "po_implied", "warn", f"No PO number printed - inferred {best['po_number']} (match score {best['score']:.2f})",
                   f"Scored {len(cands)} open PO(s) for {vendor['name']} on line-item similarity (70%) and amount fit (30%). "
                   f"Best: {best['po_number']} ({best['description']}), line similarity {best['line_sim']:.0%}.{runner} "
                   f"An inferred link never releases money automatically.",
                   action=f"Confirm that {best['po_number']} is the PO this invoice belongs to, then approve.",
                   data=dict(po_number=best["po_number"], score=best["score"])))
        return _po_view(po), "implied", f, extra
    if cands and cands[0]["score"] >= policy["implied_po_min_score"]:
        f.append(F(st, "po_ambiguous", "warn", "Several POs fit this invoice - cannot choose automatically",
                   ", ".join(f"{c['po_number']} ({c['score']:.2f})" for c in cands[:3]),
                   action="Select the correct PO manually."))
        return None, None, f, extra
    f.append(F(st, "po_none", "block", "No matching purchase order",
               f"No PO number printed and none of this vendor's {len(cands)} open PO(s) resembles the invoice." if cands else
               "No PO number printed and this vendor has no open PO with remaining balance.",
               action="No PO, no pay: ask the requester for the PO, or raise a retrospective PO for approval."))
    return None, None, f, extra


# ==========================================================================================
# Stage: match against PO
# ==========================================================================================
def match_to_po(data, norm, po, method, policy):
    """Returns (findings, match_dict). Handles itemised AND bundled invoices, partial billing and cumulative balance."""
    st, f = "match", []
    cur = norm["currency"]
    net = norm["net"] or 0.0
    lines = norm["lines"]
    po_lines = po["lines"]

    if data.get("currency") and data["currency"] != po["currency"]:
        f.append(F(st, "currency_mismatch", "block", f"Currency mismatch: invoice {data['currency']} vs PO {po['currency']}",
                   action="Ask the vendor to re-issue in the PO currency."))

    # --- greedy one-to-one line matching on description similarity ---------------------------
    pairs = sorted(((desc_similarity(l["description"], pl["desc"]), i, j)
                    for i, l in enumerate(lines) for j, pl in enumerate(po_lines)), reverse=True)
    matches, ui, uj = {}, set(), set()
    # Fewer invoice lines than PO lines is the signature of a bundle. Then a word-overlap match is only trusted if the
    # price is in the same ballpark (0.5x-2x) - otherwise one 'package' line would be mis-matched to a single PO line
    # and flagged as a +160% price error. With >= as many lines as the PO, every match is kept so real price errors surface.
    suspect_bundle = len(lines) < len(po_lines)
    for s, i, j in pairs:
        if s < 0.6 or i in ui or j in uj:
            continue
        if suspect_bundle and po_lines[j]["unit_price"]:
            ratio = lines[i]["unit_net"] / po_lines[j]["unit_price"]
            if not (0.5 <= ratio <= 2.0):
                continue
        matches[i] = (j, s)
        ui.add(i)
        uj.add(j)
    matched_amt = sum(lines[i]["amount_net"] for i in matches)
    mode = "itemised" if matches and net and matched_amt / net >= 0.6 else "bundled"
    rows, expected = [], 0.0

    if mode == "itemised":
        for i, l in enumerate(lines):
            if i in matches:
                j, s = matches[i]
                pl = po_lines[j]
                pct = (l["unit_net"] - pl["unit_price"]) / pl["unit_price"] * 100 if pl["unit_price"] else 0.0
                status, notes = "ok", []
                if l["quantity"] > pl["remaining_qty"] + 1e-6:
                    status = "block"
                    notes.append(f"qty {l['quantity']:g} exceeds remaining {pl['remaining_qty']:g}")
                    f.append(F(st, "qty_over", "block", f"Quantity exceeds what is left on the PO: '{pl['desc'][:42]}'",
                               f"{l['quantity']:g} billed but only {pl['remaining_qty']:g} of {pl['qty']:g} remain "
                               f"({pl['invoiced_qty']:g} already billed on earlier approved invoices).",
                               action=(f"Approve at most {pl['remaining_qty']:g} units; ask the vendor for a revised invoice or credit note for the "
                                       f"extra {l['quantity'] - pl['remaining_qty']:g}." if pl["remaining_qty"] > 0 else
                                       "This line is already fully billed - nothing more is payable on it."),
                               data=dict(line=pl["desc"], billed=l["quantity"], remaining=pl["remaining_qty"])))
                if pct > policy["price_review_pct"]:
                    status = "block"
                    f.append(F(st, "price_over", "block", f"Unit price far above PO: '{pl['desc'][:42]}' ({pct:+.1f}%)",
                               f"Billed {fmt_money(l['unit_net'])} vs PO {fmt_money(pl['unit_price'])}; limit +{policy['price_review_pct']:g}%.",
                               action="Ask the vendor to correct the price or the buyer to approve a price change."))
                elif pct > policy["price_tol_pct"]:
                    status = "warn" if status == "ok" else status
                    f.append(F(st, "price_drift", "warn", f"Unit price above PO: '{pl['desc'][:42]}' ({pct:+.1f}%)",
                               f"Billed {fmt_money(l['unit_net'])} vs PO {fmt_money(pl['unit_price'])}; auto-approve tolerance is +{policy['price_tol_pct']:g}%.",
                               action="Approve only if the price change was agreed with the buyer."))
                elif pct > 0.005:
                    f.append(F(st, "price_within_tol", "info", f"Unit price slightly above PO but inside tolerance: '{pl['desc'][:42]}' ({pct:+.2f}%)",
                               f"Billed {fmt_money(l['unit_net'])} vs PO {fmt_money(pl['unit_price'])}; tolerance +{policy['price_tol_pct']:g}%."))
                expected += l["quantity"] * pl["unit_price"]
                rows.append(dict(invoice_line=l["description"], po_line=pl["desc"], po_line_idx=j, similarity=round(s, 2),
                                 qty=l["quantity"], po_remaining_qty=pl["remaining_qty"], unit=l["unit_net"], po_unit=pl["unit_price"],
                                 price_var_pct=round(pct, 2), amount=l["amount_net"], status=status, notes=notes))
            else:
                expected += l["amount_net"]
                f.append(F(st, "line_not_on_po", "warn", f"Line not on the PO: '{l['description'][:48]}' ({fmt_money(l['amount_net'])})",
                           "Extra charge (freight, surcharge, add-on?) that the PO does not cover.",
                           action="Confirm the buyer authorised this charge."))
                rows.append(dict(invoice_line=l["description"], po_line=None, po_line_idx=-1, similarity=0, qty=l["quantity"],
                                 unit=l["unit_net"], amount=l["amount_net"], status="warn", notes=["not on PO"]))
        # header-level variance vs what the PO says these quantities should cost
        var = net - expected
        var_pct = var / expected * 100 if expected else 0.0
        allowed = max(policy["auto_tol_pct"] / 100 * expected, policy["auto_tol_abs"])
        if var <= allowed:
            f.append(F(st, "amount_ok", "pass", f"Invoice total is within tolerance of PO pricing ({var:+,.2f} / {var_pct:+.2f}%)",
                       f"Billed net {fmt_money(net)} vs {fmt_money(expected)} at PO prices; allowed the greater of "
                       f"{policy['auto_tol_pct']:g}% or {fmt_money(policy['auto_tol_abs'])}.",
                       data=dict(billed=net, expected=expected, var=var, var_pct=var_pct)))
        elif var <= policy["review_tol_pct"] / 100 * expected:
            f.append(F(st, "amount_review", "warn", f"Invoice is {var_pct:+.2f}% ({fmt_money(var)}) above PO pricing",
                       f"Billed net {fmt_money(net)} vs {fmt_money(expected)} at PO prices - outside auto tolerance but inside the review band.",
                       action="Approve if the extra amount is explained.", data=dict(billed=net, expected=expected, var=var, var_pct=var_pct)))
        else:
            f.append(F(st, "amount_block", "block", f"Invoice is {var_pct:+.2f}% ({fmt_money(var)}) above PO pricing",
                       f"Billed net {fmt_money(net)} vs {fmt_money(expected)} - beyond the {policy['review_tol_pct']:g}% review limit.",
                       action="Reject back to the vendor or obtain a PO amendment.", data=dict(billed=net, expected=expected, var=var, var_pct=var_pct)))
    else:  # bundled: vendor collapsed several PO lines into one; compare at PO level, not line level
        inv_text = " ".join(l["description"] for l in lines)
        po_text = " ".join(pl["desc"] for pl in po_lines)
        cov = desc_similarity(inv_text, po_text) if lines else 0.0
        expected = net
        share = net / po["net_total"] * 100 if po["net_total"] else 0
        f.append(F(st, "bundled", "info", f"Bundled invoice: {len(lines)} invoice line(s) covering {len(po_lines)} PO line(s)",
                   f"Line-level matching is impossible, so the invoice is matched at PO level on the net amount {fmt_money(net)} "
                   f"({share:.0f}% of PO value {fmt_money(po['net_total'])}). Scope similarity to the PO: {cov:.0%}.",
                   data=dict(coverage=cov)))
        if lines and cov < 0.5:
            f.append(F(st, "bundle_scope", "warn", "Bundled description does not resemble the PO scope",
                       f"'{inv_text[:70]}' vs PO lines '{po_text[:70]}...'", action="Confirm what was billed against this PO."))
        for l in lines:
            rows.append(dict(invoice_line=l["description"], po_line="(all PO lines - bundled)", po_line_idx=-1, similarity=round(cov, 2),
                             qty=l["quantity"], unit=l["unit_net"], amount=l["amount_net"], status="ok", notes=["bundled"]))

    # --- cumulative PO balance (partial / split billing) -----------------------------------
    committed, po_total = po["committed"], po["net_total"]
    projected = committed + net
    overrun = projected - po_total
    allowed = max(policy["auto_tol_pct"] / 100 * po_total, policy["auto_tol_abs"])
    bal = dict(po_total=po_total, committed_before=committed, this_invoice=net, projected=round(projected, 2),
               remaining_before=po["remaining"], remaining_after=round(po_total - projected, 2), overrun=round(overrun, 2),
               pct_billed_after=round(projected / po_total * 100, 1) if po_total else 0)
    if overrun <= allowed:
        f.append(F(st, "po_balance_ok", "pass", f"Within PO balance: {bal['pct_billed_after']:.0f}% of {fmt_money(po_total)} billed after this invoice",
                   f"{fmt_money(committed)} already approved + {fmt_money(net)} this invoice = {fmt_money(projected)}.", data=bal))
    elif overrun <= policy["review_tol_pct"] / 100 * po_total:
        f.append(F(st, "po_balance_review", "warn", f"Exceeds PO value by {fmt_money(overrun)} ({overrun / po_total * 100:.1f}%)",
                   f"{fmt_money(committed)} already approved + {fmt_money(net)} = {fmt_money(projected)} vs PO {fmt_money(po_total)}.",
                   action="Approve only if the PO is being amended.", data=bal))
    else:
        f.append(F(st, "po_over", "block", f"Over-billing: exceeds PO value by {fmt_money(overrun)} ({overrun / po_total * 100:.1f}%)",
                   f"{fmt_money(committed)} already approved on {po['po_number']} + {fmt_money(net)} this invoice = {fmt_money(projected)} "
                   f"vs PO value {fmt_money(po_total)}. " + (f"Only {fmt_money(po['remaining'])} remains." if po["remaining"] > 0 else "The PO is already fully billed."),
                   action=(f"Only {fmt_money(po['remaining'])} is payable. Ask the vendor for a revised invoice or a credit note for {fmt_money(overrun)}, "
                           f"or have the buyer amend the PO." if po["remaining"] > 0 else
                           "Nothing is payable on this PO. Confirm with the vendor whether this repeats an earlier invoice, or have the buyer amend the PO."),
                   data=bal))

    # --- tax rate, dates, authority limit ----------------------------------------------------
    if norm.get("tax_rate") is not None and abs(norm["tax_rate"] - po["tax_rate"]) > 0.005:
        f.append(F(st, "tax_rate", "warn", f"Tax rate {norm['tax_rate'] * 100:.1f}% differs from the {po['tax_rate'] * 100:.1f}% expected for this PO",
                   action="Check tax treatment with Finance."))
    if data.get("invoice_date") and data["invoice_date"] < po["po_date"]:
        f.append(F(st, "before_po", "warn", f"Invoice date {data['invoice_date']} is before the PO date {po['po_date']}",
                   "Work may have been ordered before approval (retrospective PO).", action="Confirm with the buyer."))
    if norm["total"] and norm["total"] > policy["auto_approve_limit"]:
        f.append(F(st, "over_limit", "warn", f"Total {fmt_money(norm['total'])} exceeds the auto-approval limit of {fmt_money(policy['auto_approve_limit'])}",
                   "Delegation-of-authority control: large invoices always need a human approver.", action="Route to an authorised approver."))

    match = dict(po_number=po["po_number"], po_description=po["description"], method=method, mode=mode, rows=rows,
                 balance=bal, expected_net=round(expected, 2), billed_net=net)
    return f, match


# ==========================================================================================
# Vendor communication drafts
# ==========================================================================================
def draft_email(decision, findings, data, vendor, buyer="Halcyon Foods Inc. - Accounts Payable"):
    codes = {x["code"] for x in findings}
    inv = data.get("invoice_number") or "(no number)"
    vname = (vendor or {}).get("name") or data.get("vendor_name") or "the vendor"
    sign = f"\n\nKind regards,\n{buyer}"

    def bullets(items):
        return "\n".join(f"  - {i}" for i in items)

    if "tax_id_mismatch" in codes:
        return dict(audience="internal", to="Procurement + Security",
                    subject=f"Possible vendor impersonation - invoice {inv}",
                    body=f"An invoice from '{data.get('vendor_name')}' closely resembles approved vendor {vname} but carries a different Tax ID "
                         f"({data.get('vendor_tax_id')}). Payment is on hold.\n\nPlease verify with the vendor using the contact details in the "
                         f"vendor master - NOT the details on the invoice - and report if it is fraudulent.{sign}")
    if decision == "INFO_NEEDED":
        miss = next((x["data"]["fields"] for x in findings if x["code"] == "missing_fields"), [])
        names = [REQUIRED.get(m, m) for m in miss]
        if "poor_scan" in codes:
            pq = next(x for x in findings if x["code"] == "poor_scan")
            return dict(audience="vendor", to=f"{vname} - accounts receivable", subject="Please resend your invoice - the copy we received is unreadable",
                        body=f"Hello,\n\nThe copy of your invoice that reached us (a scan, photo or fax) is too low quality to read reliably, and we do not "
                             f"want to guess at amounts. {pq['title']}. We could not make out:\n{bullets(names)}\n\n"
                             f"Could you resend it as a PDF straight from your billing system, or as a clear, flat, well-lit scan?{sign}")
        extra = "Everything else on the invoice checked out against our purchase order, so we only need this to proceed." if \
            not any(x["sev"] in ("block", "reject") for x in findings) else ""
        return dict(audience="vendor", to=f"{vname} - accounts receivable", subject=f"Invoice needs correcting before we can pay it",
                    body=f"Hello,\n\nWe received your invoice but cannot process it yet because the following is missing:\n{bullets(names)}\n\n{extra}\n"
                         f"Please send a corrected copy and we will pick it up straight away.{sign}")
    if "po_over" in codes or "qty_over" in codes:
        f0 = next(x for x in findings if x["code"] in ("po_over", "qty_over"))
        return dict(audience="vendor", to=f"{vname} - accounts receivable", subject=f"Invoice {inv} exceeds the purchase order",
                    body=f"Hello,\n\nInvoice {inv} cannot be paid in full: it exceeds the remaining value of purchase order "
                         f"{(data.get('po_reference') or '')}.\n\n{f0['detail']}\n\nPlease send a revised invoice or a credit note for the excess, "
                         f"or contact your buyer if the order was meant to be increased.{sign}")
    if "dup_suspected" in codes:
        f0 = next(x for x in findings if x["code"] == "dup_suspected")
        return dict(audience="vendor", to=f"{vname} - accounts receivable", subject=f"Is invoice {inv} a replacement?",
                    body=f"Hello,\n\nInvoice {inv} looks identical to one we have already received. {f0['detail']}\n\nCould you confirm whether it "
                         f"replaces the earlier invoice? We will pay only one of them.{sign}")
    if "dup_exact" in codes:
        return dict(audience="vendor", to=f"{vname} - accounts receivable", subject=f"Invoice {inv} is already on file",
                    body=f"Hello,\n\nInvoice {inv} was already received and processed, so we have not entered it again. No action needed.{sign}")
    if "vendor_unknown" in codes:
        return dict(audience="internal", to="Vendor Onboarding",
                    subject=f"Invoice from unapproved vendor: {data.get('vendor_name')}",
                    body=f"We received invoice {inv} from '{data.get('vendor_name')}', who is not an approved vendor. Payment is blocked. "
                         f"If this is a legitimate supplier, please start onboarding (company details, banking, tax registration) before any payment.{sign}")
    if "po_none" in codes:
        return dict(audience="internal", to="Requester / Buyer",
                    subject=f"Invoice {inv} has no purchase order", body=f"Invoice {inv} from {vname} cannot be matched to a PO. "
                    f"Please provide the PO number or raise a retrospective PO.{sign}")
    return None
