"""End-to-end scenario tests. Runs every sample invoice through the real pipeline (no mocks, rules extractor,
real OCR for the scanned one) and checks the decision AND the specific rule that fired.

    pytest -q tests/
"""
import json
import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ["DATA_DIR"] = _tmp
os.environ["STAGE_DELAY"] = "0"
os.environ["EXTRACTOR"] = "rules"

from app import config, db, pipeline, seed  # noqa: E402

MANIFEST = sorted(json.load(open(os.path.join(config.SAMPLES_DIR, "manifest.json"))), key=lambda m: m["order"])


@pytest.fixture(scope="module")
def runs():
    db.get_conn()
    seed.seed_if_empty()
    pipeline.reset_demo()
    out = {}
    for m in MANIFEST:
        rid = pipeline.start_run(os.path.join(config.SAMPLES_DIR, m["file"]), m["file"], sample_id=m["id"], background=False)
        pipeline.process_run(rid)
        r = db.one("SELECT * FROM runs WHERE id=?", (rid,))
        r["findings"] = db.loads(r["findings"], [])
        r["po_match"] = db.loads(r["po_match"])
        r["extraction"] = db.loads(r["extraction"])
        r["email_draft"] = db.loads(r["email_draft"])
        out[m["id"]] = r
    return out


def codes(r):
    return {f["code"] for f in r["findings"]}


# Sample 12 is a deliberately unreadable fax: its exact outcome depends on what the installed Tesseract manages to read,
# so it has its own invariant-based test below instead of an exact-equality check.
@pytest.mark.parametrize("m", [m for m in MANIFEST if m["id"] != "12"], ids=[m["id"] for m in MANIFEST if m["id"] != "12"])
def test_expected_decision(runs, m):
    assert runs[m["id"]]["decision"] == m["expect"], runs[m["id"]]["summary"]


def test_happy_path_is_touchless_and_tolerant(runs):
    r = runs["01"]
    assert {"vendor_ok", "dup_none", "po_found", "amount_ok", "po_balance_ok", "price_within_tol"} <= codes(r)
    assert r["po_match"]["mode"] == "itemised"


def test_e1_scanned_no_po_is_inferred_never_auto_approved(runs):
    r = runs["02"]
    ex = r["extraction"]
    assert ex["doc"]["kind"] == "pdf-scan" and ex["doc"]["ocr_conf"] > 80
    assert ex["data"]["po_reference"] is None
    assert "po_implied" in codes(r) and r["po_number"] == "PO-2026-0104"      # not the other Meridian PO
    assert r["decision"] == "REVIEW"


def test_e2_bundled_tax_inclusive_is_normalised_not_flagged(runs):
    r = runs["03"]
    assert {"tax_inclusive", "bundled", "po_balance_ok"} <= codes(r)
    assert abs(r["net"] - 10000.0) < 0.01 and r["po_match"]["mode"] == "bundled"


def test_e3_split_po_cumulative_balance(runs):
    assert runs["04a"]["decision"] == "APPROVED" and runs["04b"]["decision"] == "APPROVED"
    r = runs["04c"]
    assert {"po_over", "qty_over"} <= codes(r)
    bal = r["po_match"]["balance"]
    assert bal["committed_before"] == 7500 and bal["remaining_before"] == 2500 and bal["overrun"] == 2000
    assert r["email_draft"] and "revised invoice" in r["email_draft"]["body"]


def test_e4_reissued_duplicate_new_number(runs):
    r = runs["05"]
    assert "dup_suspected" in codes(r)
    assert runs["01"]["invoice_number"] != r["invoice_number"]


def test_exact_resubmission_is_cheap_rejected(runs):
    rid = pipeline.start_run(os.path.join(config.SAMPLES_DIR, "01_happy_path_northwind.pdf"), "again.pdf", background=False)
    pipeline.process_run(rid)
    r = db.one("SELECT * FROM runs WHERE id=?", (rid,))
    assert r["decision"] == "REJECTED"
    assert "dup_file" in {f["code"] for f in db.loads(r["findings"])}
    ev = db.query("SELECT stage,status FROM events WHERE run_id=? AND status='skipped'", (rid,))
    assert len(ev) >= 5            # OCR / extraction / matching never ran


def test_reformatted_invoice_number_is_exact_duplicate(runs):
    """Same vendor, 'INV 20417' vs 'INV-20417': different file, same canonical number."""
    from app.textutil import invoice_key
    assert invoice_key("INV 20417") == invoice_key("INV-20417") == invoice_key("0020417")


def test_missing_info_still_checks_everything_else(runs):
    r = runs["06"]
    c = codes(r)
    assert "missing_fields" in c and {"vendor_ok", "po_found", "amount_ok"} <= c
    assert r["email_draft"]["audience"] == "vendor" and "invoice number" in r["email_draft"]["body"]


def test_lookalike_vendor_escalates_internally_not_to_sender(runs):
    r = runs["07"]
    assert "tax_id_mismatch" in codes(r)
    assert r["email_draft"]["audience"] == "internal"


def test_unknown_vendor_rejected(runs):
    assert "vendor_unknown" in codes(runs["08"])


def test_price_drift_lands_in_review_band(runs):
    r = runs["09"]
    assert {"price_drift", "amount_review"} <= codes(r) and r["decision"] == "REVIEW"


def test_human_approval_commits_ledger_and_is_audited(runs):
    r = runs["09"]
    before = seed.po_summary(seed.get_po("PO-2026-0109"))["committed"]
    pipeline.apply_action(r["id"], "approve", "price change agreed with buyer")
    after = seed.po_summary(seed.get_po("PO-2026-0109"))["committed"]
    assert after > before
    row = db.one("SELECT final_status, resolved_by FROM runs WHERE id=?", (r["id"],))
    assert row["final_status"] == "APPROVED" and row["resolved_by"] == "reviewer"
    assert db.one("SELECT 1 FROM events WHERE run_id=? AND stage='human'", (r["id"],))


def test_policy_change_changes_outcome(runs):
    """Tighten the tolerance, re-run the happy-path invoice: +0.4% / +$25 no longer passes."""
    r = runs["01"]
    db.set_policy({"auto_tol_pct": 0.1, "auto_tol_abs": 5.0, "price_tol_pct": 0.5})
    db.execute("DELETE FROM events WHERE run_id=?", (r["id"],))
    db.execute("DELETE FROM ledger WHERE run_id=?", (r["id"],))
    pipeline.process_run(r["id"])
    again = db.one("SELECT decision FROM runs WHERE id=?", (r["id"],))
    db.reset_policy()
    assert again["decision"] == "REVIEW"


def test_fail_closed_on_internal_error(monkeypatch, runs):
    from app import checks
    monkeypatch.setattr(checks, "check_vendor", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    rid = pipeline.start_run(os.path.join(config.SAMPLES_DIR, "09_extra_price_variance.pdf"), "x.pdf", background=False)
    # make it not an identical-file duplicate of the earlier run
    db.execute("UPDATE runs SET sha256='different' WHERE id=?", (rid,))
    pipeline.process_run(rid)
    r = db.one("SELECT decision FROM runs WHERE id=?", (rid,))
    assert r["decision"] == "REVIEW"      # never APPROVED


def test_llm_retry_on_arithmetic_failure(monkeypatch):
    """LLM path: first extraction has a wrong total, the arithmetic guard triggers exactly one retry with feedback."""
    from app import extract
    lines = [dict(description="Industrial safety gloves (box of 100)", quantity=50, unit_price=42.5, amount=2125.0),
             dict(description="Safety helmets, Type II", quantity=40, unit_price=36.5, amount=1460.0),
             dict(description="Steel-toe work boots (pair)", quantity=30, unit_price=89.0, amount=2670.0)]
    base = dict(vendor_name="Northwind Industrial Supplies Inc.", vendor_tax_id="47-1234567", invoice_number="INV-20417",
                invoice_date="2026-11-18", due_date=None, currency="USD", po_reference="PO-2026-0101", lines=lines,
                subtotal=6255.0, tax_amount=500.40, tax_rate=0.08, prices_include_tax=False)
    conf = dict(vendor_name=.99, invoice_number=.99, invoice_date=.99, total=.9, lines=.95, po_reference=.99, vendor_tax_id=.99)
    calls = []

    def fake_llm(path, mime, feedback=None):
        calls.append(feedback)
        return dict(base, total=(6755.40 if feedback else 6155.40)), dict(conf), []     # first answer misreads the total

    monkeypatch.setattr(extract, "llm_provider", lambda: "anthropic")
    monkeypatch.setattr(extract, "extract_llm", fake_llm)
    pipeline.reset_demo()
    rid = pipeline.start_run(os.path.join(config.SAMPLES_DIR, "01_happy_path_northwind.pdf"), "llm.pdf", background=False)
    pipeline.process_run(rid)
    assert len(calls) == 2 and calls[0] is None and "subtotal" in calls[1].lower() or "total" in calls[1].lower()
    r = db.one("SELECT decision, total FROM runs WHERE id=?", (rid,))
    assert r["total"] == 6755.40 and r["decision"] == "APPROVED"



# ---------------------------------------------------------------------------------------------------------------
# Image inputs (phone photo / flatbed scan / fax): same pipeline, different reader
# ---------------------------------------------------------------------------------------------------------------
def test_image_samples_really_are_images(runs):
    imgs = [m for m in MANIFEST if m["kind"] == "image"]
    assert len(imgs) == 3 and all(m["file"].lower().endswith((".jpg", ".jpeg", ".png")) for m in imgs)
    for m in imgs:
        doc = runs[m["id"]]["extraction"]["doc"]
        assert doc["kind"] == "image" and doc["ocr_conf"] is not None and "OCR" in doc["method"]


def test_phone_photo_is_read_and_approved(runs):
    r = runs["10"]
    assert r["decision"] == "APPROVED" and r["extraction"]["doc"]["ocr_conf"] > 85
    assert r["extraction"]["data"]["invoice_number"] == "AFS-30418" and abs(r["total"] - 3456.00) < 0.01
    assert {"ocr_ok", "vendor_ok", "po_found", "po_balance_ok"} <= codes(r)


def test_flatbed_png_is_read_then_business_rule_still_applies(runs):
    r = runs["11"]
    assert r["extraction"]["doc"]["ocr_conf"] > 85 and abs(r["total"] - 2710.80) < 0.01
    assert r["decision"] == "HOLD" and "qty_over" in codes(r)          # reading well != paying


def test_unreadable_fax_is_never_approved_and_never_auto_rejected(runs):
    r = runs["12"]
    assert r["extraction"]["doc"]["ocr_conf"] < 65 and "poor_scan" in codes(r)
    assert r["decision"] in ("INFO_NEEDED", "REVIEW", "HOLD")          # a human or the vendor decides, not the machine
    assert r["email_draft"] is None or "unreadable" in r["email_draft"]["subject"].lower() or r["decision"] != "INFO_NEEDED"


def test_poor_scan_with_unrecognised_vendor_is_held_not_rejected():
    from app import checks
    policy = db.get_policy()
    data = dict(vendor_name="Quvck5erve Mxrketing Grp", vendor_tax_id=None)
    _, f_bad, _ = checks.check_vendor(data, policy, dict(ocr_conf=41.0))
    assert [x["sev"] for x in f_bad] == ["block"] and f_bad[0]["code"] == "vendor_unreadable_scan"
    _, f_clean, _ = checks.check_vendor(data, policy, dict(ocr_conf=93.0))      # a clean read of an unknown vendor still rejects
    assert [x["sev"] for x in f_clean] == ["reject"]
    _, f_pdf, _ = checks.check_vendor(data, policy, dict(ocr_conf=None))
    assert [x["sev"] for x in f_pdf] == ["reject"]


def test_exif_rotated_phone_photo_is_read_upright(tmp_path):
    """iPhones store portrait shots sideways plus an orientation tag. Naive OCR reads gibberish; we rotate first."""
    from PIL import Image
    from app import extract
    im = Image.open(os.path.join(config.SAMPLES_DIR, "10_image_phone_photo.jpg")).convert("RGB")
    exif = Image.Exif()
    exif[274] = 6
    p = tmp_path / "sideways.jpg"
    im.rotate(90, expand=True).save(p, "JPEG", quality=85, exif=exif)
    d = extract.read_document(str(p), "image/jpeg")
    assert d["text"].splitlines()[0].startswith("Atlas Facility") and d["ocr_conf"] > 85
    assert any("orientation" in n for n in d["prep"])


def test_huge_photo_is_downscaled_for_ocr_and_for_the_llm(tmp_path):
    from PIL import Image
    from app import extract
    im = Image.open(os.path.join(config.SAMPLES_DIR, "10_image_phone_photo.jpg")).convert("RGB").resize((4200, 5367))
    p = tmp_path / "big.jpg"
    im.save(p, "JPEG", quality=95)
    d = extract.read_document(str(p), "image/jpeg")
    assert any("downscaled" in n for n in d["prep"]) and d["ocr_conf"] > 85
    raw, mime = extract._payload_bytes(str(p), "image/jpeg")
    assert len(raw) < 3_000_000 < os.path.getsize(p) and mime == "image/jpeg"
