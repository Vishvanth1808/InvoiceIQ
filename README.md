# InvoiceIQ - from invoice PDF to a reasoned decision

A working invoice-processing pipeline for Zamp's AI Solutions Analyst case study (PS-1). It takes a vendor invoice (text PDF, scanned PDF, or a JPG/PNG photo, scan or fax), extracts it, validates it against a procurement system (approved vendors, purchase orders, tolerances, duplicate rules) and returns one of five decisions, with every step and every rule that fired visible.


## Run it

```bash
pip install -r requirements.txt           # also needs the tesseract binary for scans: brew install tesseract / apt install tesseract-ocr
./run.sh                                  # http://localhost:8000  (offline: rules extractor, no API key needed)
ANTHROPIC_API_KEY=sk-ant-... ./run.sh     # LLM extractor (or GEMINI_API_KEY=...)
```

Click **Run full demo set**, then open **Runs**. Or open **Process** and run the samples one by one, top to bottom.

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` | none | Enables the LLM extractor. Without a key the deterministic rules parser is used. |
| `ANTHROPIC_MODEL` / `GEMINI_MODEL` | `claude-sonnet-5-5` / `gemini-2.5-flash` | Model used for extraction. |
| `EXTRACTOR` | `auto` | `auto`, `llm` or `rules`. |
| `STAGE_DELAY` | `0.45` | Seconds of pacing between stages so a person can watch the live view. Cosmetic only; `0` for tests. |
| `DATA_DIR` | `./data` | SQLite database and uploaded files. |

## Deploy (get a live link)

- **Fastest (about 2 minutes, for the interview):** run locally and tunnel it: `cloudflared tunnel --url http://localhost:8000` (or `ngrok http 8000`). Your laptop must stay on.
- **Render:** push this folder to GitHub, create a *Web Service* from it (it detects the `Dockerfile`), add `ANTHROPIC_API_KEY` as an environment variable. Free instances sleep and lose their data, so open the app and click **Run full demo set** just before anyone looks at it.
- **Hugging Face Spaces (Docker):** create a Docker Space, upload the folder, and add this front matter to the top of `README.md`:
  ```
  ---
  title: InvoiceIQ
  sdk: docker
  app_port: 7860
  ---
  ```

## How it works

```
 file ─▶ 1 Intake ─▶ 2 Read ─▶ 3 Extract ─▶ 4 Verify ─▶ 5 Vendor ─▶ 6 Duplicates ─▶ 7 Find PO ─▶ 8 Match ─▶ 9 Decide
          hash,       text      LLM or      arithmetic,  approved?    number, then     printed ref,   lines, price,   precedence
          identical   layer     rules       tax, scan    tax ID?      amount/date/     else inferred  tolerance,      rules ▶
          file? stop  or OCR    parser      quality                   content          from content   cumulative PO   decision
```

Every stage writes events to SQLite; the UI polls them, which is how the run view updates live. Each stage returns *findings*: `{title, detail, severity, recommended action}`.

### Decisions

| Decision | Meaning | Typical triggers |
|---|---|---|
| **Approved** | Released for payment, PO balance updated | All checks pass, within tolerance, below the auto-approval limit |
| **Needs review** | A person should look; one-click approve/reject | Inferred PO, price drift between 2% and 10%, low OCR/field confidence, over the auto-approval limit |
| **On hold** | A hard rule is broken; not payable as-is | Over-billing the PO, suspected duplicate, tax-ID mismatch, price > 10% over |
| **Rejected** | Can never be paid | Exact duplicate, vendor not approved |
| **Info needed** | Cannot decide; vendor message drafted | Missing invoice number / date / total / vendor |

When several rules fire, the most severe wins: Rejected > Info needed > On hold > Needs review > Approved.

### The four edge cases

| # | Scenario | What a naive pipeline does | What InvoiceIQ does |
|---|---|---|---|
| 1 | **Scanned image, no PO number.** Skewed, noisy scan; Meridian has two open POs. | Fails to read it, or fails to find a PO. | OCRs it (95% confidence), then scores each of the vendor's open POs on line-item similarity and amount fit: PO-0104 scores 1.00, PO-0109 0.36. It infers PO-0104 but routes it to **review**, because an inferred link should never release money by itself. |
| 2 | **Bundled lines with tax inside the price.** Three PO lines collapsed into one "package" of $10,800 (incl. $800 tax). | Flags a bogus +8% overrun, or matches the one line to a single PO line and reports +163%. | Detects tax-inclusive pricing, normalises to net $10,000, detects the bundle, matches at PO level, checks the scope description still resembles the PO, and **approves**. |
| 3 | **Split PO, three instalments.** PO for 100 pallets; invoices for 40, 35 and 45. | Rejects the partial invoices for not equalling the PO, or approves the third because it looks fine alone. | Tracks a ledger per PO line. 40 and 35 are **approved**; the third is **held**: 25 left, 45 billed, PO exceeded by $2,000 (20%). It drafts a vendor message asking for a revised invoice or credit note. |
| 4 | **Re-issued duplicate.** Same vendor, same lines, same $6,755.40, new invoice number and date. | Exact-match dedupe misses it and pays twice. | Number check passes, then a content check (same vendor and total, 2 days apart, identical lines) flags a **suspected duplicate** and **holds** it. Exact re-uploads are rejected at intake before any OCR or LLM cost. |

### Photos, scans and faxes (image uploads)

PDFs are not the only way invoices arrive, so the sample set also has three real image files (JPG and PNG) generated to look like the real thing. They go through the same nine stages. Only the *Read* stage differs: no text layer, so the image is cleaned up (rotated upright from its EXIF tag, resized) and OCR'd with Tesseract.

| Sample | Looks like | Outcome |
|---|---|---|
| 10 | **Phone photo (JPG).** Tilted, keystoned, uneven light, a wood desk in the frame. | Read at ~94% OCR confidence, then **approved**. A messy capture does not change the decision logic. |
| 11 | **Flatbed scan (PNG)** with a mail-room "RECEIVED" stamp. | Read at ~90%, then **held**: 10 whiteboards billed against 8 ordered. Reading a document well is not the same as paying it. |
| 12 | **Poor-quality fax (JPG).** Low resolution, speckled, dropped lines. | OCR confidence about 50%. The invoice number is unreadable, so the pipeline **asks the vendor to resend** a clear copy and never approves it. It also will not hard-reject a vendor name it cannot trust (it holds instead). |

Uploads accept PDF, PNG and JPG. iPhone photos are often HEIC: open one in Preview and use File > Export to save a JPEG first.

Extra scenarios in the sample set: missing invoice number and date (**info needed**, one precise vendor message), a look-alike vendor with a different Tax ID (**hold**, escalated *internally*, not to the sender), an unapproved vendor (**rejected**), and a unit price 6.9% over the PO (**review**).

## Design decisions

1. **The LLM reads; rules decide.** The model only turns pixels into JSON. Every approval, hold and rejection comes from a named, deterministic rule with a number behind it, so decisions are auditable and reproducible. No model ever approves a payment.
2. **Two interchangeable extractors, one schema.** An LLM extractor (forced JSON schema, per-field confidence) generalises to any layout; a regex/layout parser works offline and is what the tests run. The pipeline can't tell which one ran. If the LLM call fails, it falls back automatically.
3. **Don't trust the extractor.** Arithmetic invariants (lines = subtotal, subtotal + tax = total) and a grounding check (the extracted invoice number and total must appear in the document text) catch misreads. If an LLM extraction fails arithmetic, it is shown its own discrepancy and asked once more.
4. **Cheapest check first.** An identical file is stopped at intake. Everything downstream is skipped.
5. **Fail closed.** Any internal error routes the invoice to a human. There is no code path from an exception to "approved".
6. **Stateful, not just per-document.** PO balances are a ledger updated on approval. That is what makes split billing and duplicates detectable.
7. **A person is in the loop where judgment is needed.** Review/hold items show a recommended action, and reviewer approvals are written to the audit log and update the ledger.
8. **Tolerance is policy, not code.** All thresholds live on the *Procurement & policy* page. Change one, press **Re-run**, and the decision changes.
9. **Don't act on a read you don't trust.** OCR confidence is a first-class finding. A poor scan can never be auto-approved, and a vendor name that can't be matched on a poor scan is *held*, not rejected, because it may just be a misread.

## Layout

```
app/config.py      environment + default policy        app/checks.py    all decision rules + vendor message drafts
app/db.py          SQLite + events + policy storage    app/pipeline.py  stage orchestration, ledger, human actions
app/seed.py        vendors / POs (stand-in for ERP)    app/main.py      FastAPI endpoints
app/extract.py     OCR, rules parser, LLM extractor    static/          single-page UI (no build step)
samples/           14 generated invoices (11 PDF, 3 image)    tests/           35 end-to-end scenario tests
scripts/           make_samples.py, check_llm.py
```

## Tests

`pytest -q tests/` runs every sample through the real pipeline (including real OCR on the scan) and asserts the decision *and* the specific rule that fired, plus the fail-closed path, the human-approval ledger update, policy changes and the LLM retry (with a stubbed model).

`python scripts/check_llm.py` (with your API key set) runs the LLM extractor over all samples and prints any disagreement with the rules parser.

## Limitations (and what I'd build next)

- Two-way match (invoice vs PO). Three-way match would add goods-receipt notes.
- Procurement data is a seeded SQLite database; production would use an ERP connector (SAP Ariba, Oracle Fusion, NetSuite).
- One currency in practice (a mismatch is flagged, no conversion). Single-page invoices are the tested case.
- The LLM path needs your API key; it was exercised in tests with a stubbed model, and `check_llm.py` verifies it against the real one.
- Next: email intake, learning from reviewer corrections, bank-detail change detection, approval routing by amount and cost centre.
