"""Sanity-check the LLM extractor with YOUR API key before the interview.

    ANTHROPIC_API_KEY=sk-ant-... python scripts/check_llm.py        (or GEMINI_API_KEY=...)

For every sample invoice it calls the model, then compares invoice number / total / line count with what the
rules parser read. Anything that differs is printed so you can see (and explain) where the two extractors disagree.
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import config, extract  # noqa: E402

if not extract.llm_provider():
    sys.exit("No API key found. Set ANTHROPIC_API_KEY or GEMINI_API_KEY first.")

manifest = json.load(open(os.path.join(config.SAMPLES_DIR, "manifest.json")))
bad = 0
for m in manifest:
    path = os.path.join(config.SAMPLES_DIR, m["file"])
    doc = extract.read_document(path, "application/pdf")
    ref, _, _ = extract.extract_rules(doc["text"], doc.get("ocr_conf"))
    ref, _ = extract.normalise(ref, {})
    try:
        raw, conf, _ = extract.extract_llm(path, "application/pdf")
        got, _ = extract.normalise(raw, conf)
    except Exception as e:
        print(f"[FAIL] {m['file']}: {type(e).__name__}: {e}")
        bad += 1
        continue
    diffs = []
    for k in ("invoice_number", "po_reference", "invoice_date"):
        if (got.get(k) or None) != (ref.get(k) or None):
            diffs.append(f"{k}: llm={got.get(k)!r} rules={ref.get(k)!r}")
    if abs((got.get("total") or 0) - (ref.get("total") or 0)) > 0.01:
        diffs.append(f"total: llm={got.get('total')} rules={ref.get('total')}")
    if len(got["lines"]) != len(ref["lines"]):
        diffs.append(f"line count: llm={len(got['lines'])} rules={len(ref['lines'])}")
    print(f"[{'ok  ' if not diffs else 'DIFF'}] {m['file']}" + ("" if not diffs else "\n        " + "\n        ".join(diffs)))
    bad += bool(diffs)
print("\nAll extractions agree with the rules parser." if not bad else f"\n{bad} sample(s) differ - review the lines above.")
