# Interview guide - how to explain InvoiceIQ

Zamp says they grade three things: whether it actually works, the judgment behind your design choices, and how you explain it to a non-technical buyer. This is your cheat sheet for all three. Read it twice, then run the app yourself until nothing surprises you.

## The 30-second pitch (non-technical)

"An accounts-payable team opens hundreds of invoice PDFs a month, finds the matching purchase order, checks the numbers and decides what to do. It's slow, and a tired person on a Friday afternoon makes expensive mistakes. I built a process that does that work: it reads the invoice, checks it against the approved vendors and the purchase order, and gives one of five decisions with the reasons. Clean invoices go straight through. The ones that need a person arrive with a recommended action, so the person spends seconds instead of minutes."

## Your design story in four sentences

1. **The model reads, the rules decide.** I use AI only where documents are messy (reading), and plain rules where money is involved (deciding), so every decision can be explained and audited.
2. **I don't trust the reader.** Arithmetic checks, a check that extracted values really appear in the document, and an automatic retry when the numbers don't add up.
3. **It remembers.** PO balances and past invoices are state, which is what makes partial billing and duplicate detection possible.
4. **It knows when to stop.** Anything ambiguous goes to a human, any error fails closed, and an inferred PO never releases money by itself.

## Walkthrough of each edge case (say *why* you chose it)

- **Scanned, no PO number** - "Real invoices arrive as scans and don't always carry a PO. I wanted to show the process does something sensible rather than failing: it infers the PO from content with a score and a margin, but keeps a human in the loop because the link is a guess."
- **Bundled, tax-inclusive** - "Line items might be itemised or bundled, tax embedded or separate - that's straight from the brief. A naive system sees $10,800 against a $10,000 PO and cries wolf. Handling it correctly means normalising tax first and then matching at the right level."
- **Split PO** - "Vendors bill in instalments all the time. The right behaviour is neither 'reject because it's smaller than the PO' nor 'approve because this invoice looks fine'. You need the running balance. The third invoice is perfect in isolation and still wrong."
- **Photos, scans and faxes** - "Not every invoice is a clean PDF, so I added a phone photo, a flatbed scan and a bad fax as actual image files. The point is that capture quality changes how well we *read* it, never how we *decide*. The photo is approved, the scan is held for a business reason, and the fax is never guessed at: low OCR confidence is a finding, so we ask the vendor to resend. I also refuse to hard-reject a vendor name on a poor scan, because it could just be a misread."
- **Re-issued duplicate** - "Exact duplicate detection is table stakes. The expensive real-world case is the same invoice under a new number. So I check by number first, then by vendor, amount, date and content."

## Likely questions and good answers

**Why not just give the whole thing to an LLM and ask "should I pay this?"**
Because it isn't reproducible or auditable. The same invoice could get different answers, and nobody can say which rule caused a payment. I use the LLM for the part it is uniquely good at (reading messy documents) and keep decisions deterministic.

**How do you know the extraction is right?**
Three guards. Arithmetic invariants (lines sum to subtotal, subtotal plus tax equals total). A grounding check that the invoice number and total actually appear in the document text. Per-field confidence with a floor. If arithmetic fails on an LLM extraction, I show the model its own discrepancy and retry once. If anything stays doubtful, the invoice goes to review rather than being guessed.

**What happens when the LLM is down or wrong?**
The extract stage falls back to the rules parser and logs that it did. If an exception happens anywhere, the invoice is routed to a human. No error path leads to approval.

**How did you choose the tolerances?**
They are policy defaults I picked to be realistic (2% or $25 auto-approve, up to 10% review, above that hold), and they're editable on the policy page because every company's appetite is different. The point is that they're configuration, not code. I can change one live and re-run to show the decision change.

**Why does an inferred PO go to review instead of approving at 100% score?**
The score is my heuristic, not a fact. If I auto-approve on an inferred link, a wrong guess moves money. Review costs a person ten seconds. Asymmetric costs justify the asymmetric rule.

**How would you handle a new vendor layout?**
With the LLM extractor, nothing changes; it doesn't rely on templates. The rules parser is the offline fallback and what my tests run. In production I'd drop it, or keep it as the second opinion.

**How does it scale to hundreds of invoices a month?**
Stages are independent, I/O-bound and idempotent, so it fits a queue with workers. Cheap checks run first so the expensive work (OCR, LLM) is only spent on new documents. The state lives in a database; I'd swap SQLite for Postgres.

**What about fraud?**
Three signals are in: look-alike vendor name with a different tax ID (escalated internally and *not* to the sender), PO belonging to another vendor, and re-issued invoices. Next I'd add bank-detail change detection, which is the other classic one.

**What would you do differently with more time?**
Three-way match with goods receipts, email intake, learning from reviewer corrections, approval routing by amount and cost centre, and a feedback loop that tracks touchless rate and false holds.

**What was the hardest bug?**
Pick a real one; these are genuine ones from the build, each caught by a test:
- A bundled invoice's one "package" line was matching a single PO line on shared words and showing a +163% price error. Fix: when an invoice has fewer lines than the PO, a word match must also be price-plausible, otherwise treat it as a bundle.
- A footer sentence, "quote the invoice number on your remittance advice", was parsed as invoice number "on". Fix: a value must contain a digit.
- Re-processing the original invoice flagged the later duplicate as *its* duplicate. Fix: only earlier invoices count; the first to arrive is the original.

**How did you use AI to build it?**
Be honest and specific: I used Claude to build the pipeline and the UI, and I used it as a pair for test inputs and edge cases. What I can speak to is every decision in it - and you can: re-read the "Design decisions" section of the README.

## Numbers to remember

- 9 stages, 5 decisions, 4 edge cases plus 4 extra scenarios, 14 sample invoices (11 PDFs and 3 images: phone photo, flatbed scan, fax), 35 end-to-end tests.
- Defaults: auto-approve within 2% or $25; review up to 10%; line price 2% / 10%; vendor name 88 / 72; duplicate window 14 days; auto-approval limit $25,000.
- Edge-case numbers: scanned PDF OCR 95%, phone photo 94%, flatbed PNG 90%, bad fax about 50% (below the 65% floor); PO-0104 scored 1.00 vs 0.36; $10,800 includes $800 tax so net $10,000; PO of 100 pallets with 75 billed then 45 more means $2,000 (20%) over; duplicate is $6,755.40, 2 days apart.

## Honest limitations (say them before they ask)

- Two-way match only; no goods receipt.
- Procurement data is seeded, not a real ERP.
- The rules parser is tuned to common layouts; the LLM path is the general one. I verified the LLM path with `check_llm.py` using my own key. (Do run it so this sentence is true.)
- Samples are synthetic, so accuracy on real invoices is untested.
- Image clean-up is light: EXIF rotation and resizing, but no perspective correction. Tesseract coped with a few degrees of tilt in my photo; for harsher photos I would add document-scanner style de-warping or rely on the LLM's vision path. HEIC (iPhone default) is not supported; convert to JPEG first.
