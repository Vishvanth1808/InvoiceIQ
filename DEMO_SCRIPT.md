# Demo script and submission checklist

Zamp asks for two things: a **live, runnable link** and a **demo video of at most 5 minutes in your own voice** (no AI voice). Happy path plus at least one edge case, narrate what happens and why. No slides, no editing needed.

## Before you record (10 minutes)

1. Start the app with faster pacing so the video fits: `STAGE_DELAY=0.25 ./run.sh`
   If you have an API key, also set it, then run `python scripts/check_llm.py` once so you know the LLM path works.
2. Open `http://localhost:8000`. Click **Reset demo data**.
3. Close other tabs, set the browser window to a normal size, hide bookmarks.
4. Do one dry run of the script below. Then **Reset demo data** again, because the second run would be rejected as duplicates.

## 5-minute video, with timings

| Time | On screen | What to say (in your own words) |
|---|---|---|
| 0:00 | Process page | "This is InvoiceIQ. A vendor invoice comes in as a PDF; it comes out as a decision - approve, review, hold, reject or ask the vendor for information - with the reasoning visible. The model only reads documents. Deterministic rules make every decision, so it's auditable." |
| 0:25 | Click **Run** on *Happy path* | "Nine stages. It fingerprints the file, reads the text layer, extracts fields with confidence, verifies the arithmetic, checks the vendor against the approved list, screens for duplicates, finds the PO, and matches line by line." |
| 0:50 | Scroll the finished run | "One unit price drifted 1.2%, inside tolerance, so it's approved automatically. The stamp is the decision; the findings underneath are why." |
| 1:30 | Run *Edge 4 - re-issued duplicate* | "Edge case: same vendor, same lines, same total, but a new invoice number. An exact-match check would pay twice. This one compares content as well and holds it." Point at the duplicate finding and the drafted vendor message. |
| 2:20 | Run *Edge 3a*, *3b*, then *3c* (3a and 3b quickly, don't narrate) | "Edge case: a PO for 100 pallets billed in three instalments. 40 and 35 are approved. The third looks perfect on its own but only 25 pallets remain, so it's held." Show the balance bar with the hatched overrun. |
| 3:20 | Run *Edge 1 - scanned* | "Edge case: an image-only scan with no PO number. It OCRs it, then scores the vendor's open POs on line similarity and amount fit and infers the right one. But an inferred link never releases money, so it goes to a person." Click **Approve** with a note. (Keep this to about 30 seconds.) |
| 3:55 | Run *Phone photo (JPG)*, then click **View document** | "Invoices also arrive as photos. This is a JPG taken on a desk: tilted, shadowed. The same pipeline reads it with OCR and, because everything checks out, approves it." Point at "OCR confidence 94%" in the Read stage. |
| 4:15 | Run *Flatbed scan (PNG)* | "Same idea with a scanner image. It reads it fine, but the business rule still catches that 10 whiteboards were billed against 8 ordered, so it's held. Reading a document well is not the same as paying it." (Mention the fax only if you have time: "a bad fax is never guessed at, it asks the vendor to resend.") |
| 4:40 | **Runs** page | "The dashboard: touchless rate, what's waiting for a person, value approved and held back." |
| 4:50 | Back to Process | "Tolerances are editable policy, and bundled tax-inclusive invoices, look-alike vendors and missing fields are in the sample set too. Thanks." |

**Cut list if you run long:** drop the dashboard, then the flatbed scan, then Edge 1. (The policy change is no longer in the timeline; show it only in a live interview.) Keep the happy path and one edge case at minimum.

## Live interview run order

Start from **Reset demo data**, then run, in this order:

1. Happy path (01)
2. Edge 4 duplicate (05) - fast and easy to explain
3. Edge 3a, 3b, 3c - the cumulative-balance story
4. Edge 1 scanned (02), then the image samples: phone photo (10), flatbed scan (11), poor fax (12)
5. Edge 2 bundled tax-inclusive (03) - "the one a naive system gets wrong"
6. If they ask for more: look-alike vendor (07), missing info (06), and **upload one of their own invoices** (a photo from your phone works too: send it as a JPG, because iPhone HEIC files must be exported to JPEG first)

If they hand you a new invoice: drag it in. With an API key set it will go through the LLM extractor; without one, the rules parser handles layouts like the samples but may not read an unusual one, so *set the key on the deployed app*.

## If something breaks live

- Page looks stale: refresh. State lives in the database, nothing is lost.
- A run shows the wrong order-dependent result (for example the duplicate is approved): you ran it before the original. Click **Reset demo data** and redo it in order.
- An LLM call fails: the pipeline falls back to the rules parser and says so in the extract stage. Mention it - it is the design working.
- Deployed app asleep or data wiped (free hosting): open it a minute early and click **Run full demo set**.

## Submission checklist

- [ ] Live link opens from a different device / incognito window
- [ ] **Run full demo set** works on the deployed link, and the API key is set there if you have one
- [ ] Demo video recorded in your own voice, 5:00 or less, link opens without login
- [ ] Email the hiring coordinator both links. Subject format from the guide: `ASA Case Study - [Your Name] - PS-1`
- [ ] If you are past the deadline, say so honestly in the email and give the new time
