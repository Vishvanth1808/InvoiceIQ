"""Document reading + field extraction.

Two interchangeable extractors produce the SAME schema:
  * LLM extractor   - sends the PDF/image to Claude (or Gemini) with a forced JSON schema. Generalises to any layout.
  * Rules extractor - deterministic regex/layout parser over the text layer (or OCR text). Offline, free, explainable.

The rest of the pipeline never knows which one ran; it only sees the normalised schema + per-field confidence.
"""
import base64
import json
import mimetypes
import os
import re

import pdfplumber
import pypdfium2 as pdfium
import requests

from . import config
from .textutil import MONEY_RE, money_tokens, parse_money, to_iso_date

# ------------------------------------------------------------------------------------------
# 1. Reading the document (text layer first, OCR only when there is no text layer)
# ------------------------------------------------------------------------------------------


def _ocr_pages(images):
    import pytesseract
    texts, confs = [], []
    for img in images:
        g = img.convert("L")
        texts.append(pytesseract.image_to_string(g, config="--psm 6"))
        data = pytesseract.image_to_data(g, config="--psm 6", output_type=pytesseract.Output.DICT)
        confs += [float(c) for c, t in zip(data["conf"], data["text"]) if str(c) not in ("-1", "") and t.strip()]
    return "\n".join(texts), (sum(confs) / len(confs) if confs else 0.0)


def prepare_image(img, max_side=3000, min_side=1500):
    """Phone photos arrive sideways (EXIF tag), huge (12 MP) or tiny (screenshots). Make them OCR-friendly.
    Returns (PIL image in RGB/L, list of human-readable notes about what was changed)."""
    from PIL import Image, ImageOps
    notes = []
    try:
        orientation = img.getexif().get(274)
    except Exception:
        orientation = None
    if orientation and orientation != 1:
        img = ImageOps.exif_transpose(img)
        notes.append("rotated upright using the camera's orientation tag")
    if img.mode in ("RGBA", "LA", "P"):
        rgba = img.convert("RGBA")
        bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        img = Image.alpha_composite(bg, rgba).convert("RGB")
    elif img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    longest = max(img.size)
    if longest > max_side:
        k = max_side / longest
        img = img.resize((round(img.width * k), round(img.height * k)), Image.LANCZOS)
        notes.append(f"downscaled to {img.width}x{img.height}px")
    elif longest < min_side:
        k = min_side / longest
        img = img.resize((round(img.width * k), round(img.height * k)), Image.BICUBIC)
        notes.append(f"upscaled to {img.width}x{img.height}px for OCR")
    return img, notes


def _payload_bytes(path, mime):
    """Bytes sent to an LLM. Images are re-encoded when they are oversized or rely on an EXIF rotation, because
    vision APIs cap image size (~5 MB) and some ignore the orientation tag."""
    raw = open(path, "rb").read()
    if not mime.startswith("image/"):
        return raw, mime
    from PIL import Image
    import io
    img = Image.open(path)
    try:
        rotated = (img.getexif().get(274) or 1) != 1
    except Exception:
        rotated = False
    if len(raw) <= 3_000_000 and max(img.size) <= 2400 and not rotated:
        return raw, mime
    img, _ = prepare_image(img, max_side=2200, min_side=0)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=88)
    return buf.getvalue(), "image/jpeg"


def ocr_available():
    try:
        import pytesseract
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def read_document(path, mime):
    """Return dict(kind, text, pages, ocr_conf, method)."""
    from PIL import Image
    if mime.startswith("image/"):
        img, prep = prepare_image(Image.open(path))
        if not ocr_available():
            return dict(kind="image", text="", pages=1, ocr_conf=None, method="none (OCR unavailable)", prep=prep)
        text, conf = _ocr_pages([img])
        return dict(kind="image", text=text, pages=1, ocr_conf=conf, method="OCR (Tesseract) on image upload", prep=prep)
    text_pages = []
    with pdfplumber.open(path) as pdf:
        n = len(pdf.pages)
        for p in pdf.pages[:6]:
            text_pages.append(p.extract_text(x_tolerance=2, y_tolerance=3) or "")
    text = "\n".join(text_pages)
    if len(re.sub(r"\s", "", text)) >= 40:
        return dict(kind="pdf-text", text=text, pages=n, ocr_conf=None, method="PDF text layer")
    # No usable text layer => scanned. Rasterise and OCR.
    if not ocr_available():
        return dict(kind="pdf-scan", text="", pages=n, ocr_conf=None, method="none (OCR unavailable)")
    pdf = pdfium.PdfDocument(path)
    images = [pdf[i].render(scale=3.0).to_pil() for i in range(min(len(pdf), 3))]
    text, conf = _ocr_pages(images)
    return dict(kind="pdf-scan", text=text, pages=n, ocr_conf=conf, method="OCR (Tesseract)")


# ------------------------------------------------------------------------------------------
# 2. Deterministic rules extractor
# ------------------------------------------------------------------------------------------
DATE_PATTERNS = [
    r"\d{4}-\d{2}-\d{2}",
    r"\d{1,2}[/.]\d{1,2}[/.]\d{2,4}",
    r"\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+\d{4}",
    r"[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4}",
]
DATE_RE = re.compile("|".join(f"(?:{p})" for p in DATE_PATTERNS))
LINE_RE = re.compile(r"^(?P<desc>.+?)\s+(?P<qty>\d[\d,]*(?:\.\d+)?)\s+\$?(?P<price>[\d,]+\.\d{2})\s+\$?(?P<amt>[\d,]+\.\d{2})\s*$")
INV_NO_RE = re.compile(r"(?i)\b(?:invoice|inv|bill)\s*(?:no\.?|number|num|#)\s*[:#\-]?\s*([A-Z0-9][A-Z0-9\-/\.]*[A-Z0-9])")
PO_RE = re.compile(r"(?i)\b(?:(?:customer|your|our|buyer)\s+)?(?:p\.?\s?o\.?|purchase\s+order)(?:\s*(?:no\.?|number|num|ref(?:erence)?|#))?\s*[:#\-]?\s*([A-Z0-9][A-Z0-9\-/]*[A-Z0-9])")
TAXID_RE = re.compile(r"(?i)\b(?:EIN|Tax\s*ID|TIN|GSTIN|VAT\s*(?:no\.?|id|reg\.?))\s*[:#]?\s*([A-Z0-9][A-Z0-9\-]{5,})")
INV_DATE_LABEL = re.compile(r"(?i)\b(?:invoice\s+date|date\s+of\s+issue|issue\s+date|issued(?:\s+on)?|date)\b\s*[:\-]?\s*")
DUE_LABEL = re.compile(r"(?i)\b(?:due\s+date|payment\s+due|payable\s+by|pay\s+by|due(?:\s+on)?)\b\s*[:\-]?\s*")


def _first_date(s):
    m = DATE_RE.search(s)
    return to_iso_date(m.group(0)) if m else None


def extract_rules(text, ocr_conf=None):
    """Return (raw_dict, confidence_dict, notes)."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    conf, notes = {}, []
    # OCR noise discount: a regex hit on a 70%-confidence scan is not a 95%-confidence field.
    k = 1.0 if ocr_conf is None else max(0.4, min(1.0, ocr_conf / 100.0 + 0.1))

    # vendor: the first line that is not a document title
    vendor = None
    for l in lines[:6]:
        if re.fullmatch(r"(?i)(tax\s+)?invoice|bill|statement", l):
            continue
        vendor = l
        break
    conf["vendor_name"] = 0.85 * k if vendor else 0.0

    full = "\n".join(lines)
    # first label match whose value contains a digit - skips boilerplate like "quote the invoice number on your remittance"
    inv_no = next((m.group(1) for m in INV_NO_RE.finditer(full) if re.search(r"\d", m.group(1))), None)
    conf["invoice_number"] = 0.95 * k if inv_no else 0.0

    invoice_date = due_date = None
    for l in lines:
        d = DUE_LABEL.search(l)
        if d and not due_date:
            due_date = _first_date(l[d.end():])
            continue
        if not invoice_date:
            mm = INV_DATE_LABEL.search(l)
            if mm and not re.search(r"(?i)\bdue\b", l[:mm.start() + 12]):
                invoice_date = _first_date(l[mm.end():])
    conf["invoice_date"] = 0.95 * k if invoice_date else 0.0

    # PO reference: only an explicit PO label counts; "Your ref: ..." free text is deliberately ignored
    po = None
    for l in lines:
        mm = PO_RE.search(l)
        if mm and re.search(r"\d", mm.group(1)):
            po = mm.group(1)
            break
    conf["po_reference"] = 0.95 * k if po else 0.0

    mt = TAXID_RE.search(full)
    tax_id = mt.group(1) if mt else None
    conf["vendor_tax_id"] = 0.95 * k if tax_id else 0.0

    currency = "USD"
    if "€" in full or re.search(r"\bEUR\b", full):
        currency = "EUR"
    elif "£" in full or re.search(r"\bGBP\b", full):
        currency = "GBP"
    elif "₹" in full or re.search(r"\bINR\b", full):
        currency = "INR"

    items, subtotal, tax_amt, tax_rate, total, inclusive = [], None, None, None, None, False
    for l in lines:
        mm = LINE_RE.match(l)
        if mm and not re.match(r"(?i)^(sub\s*-?total|net|vat|tax|sales\s+tax|total|amount|balance|grand)", l):
            items.append(dict(description=mm.group("desc").strip(), quantity=parse_money(mm.group("qty")),
                              unit_price=parse_money(mm.group("price")), amount=parse_money(mm.group("amt"))))
            continue
        toks = money_tokens(l)
        if not toks:
            continue
        amt = toks[-1]
        pct = re.search(r"(\d+(?:\.\d+)?)\s*%", l)
        if re.search(r"(?i)includ\w*\s+(?:sales\s+)?(?:tax|vat|gst)", l):
            inclusive = True
            tax_amt = amt
            tax_rate = float(pct.group(1)) / 100 if pct else None
        elif re.match(r"(?i)^(sub\s*-?total|net\s+(?:total|amount))\b", l):
            subtotal = amt
        elif re.match(r"(?i)^(sales\s+tax|tax|vat|gst)\b", l):
            tax_amt = amt
            tax_rate = float(pct.group(1)) / 100 if pct else tax_rate
        elif re.match(r"(?i)^(total\s+due|amount\s+due|grand\s+total|balance\s+due|total)\b", l):
            total = amt
    conf["lines"] = (0.9 * k if items else 0.0)
    conf["total"] = (0.95 * k if total is not None else 0.0)
    if not items:
        notes.append("no line-item rows recognised")

    raw = dict(vendor_name=vendor, vendor_tax_id=tax_id, invoice_number=inv_no, invoice_date=invoice_date,
               due_date=due_date, currency=currency, po_reference=po, lines=items, subtotal=subtotal,
               tax_amount=tax_amt, tax_rate=tax_rate, total=total, prices_include_tax=inclusive)
    return raw, conf, notes


# ------------------------------------------------------------------------------------------
# 3. LLM extractor (Claude by default, Gemini optional)
# ------------------------------------------------------------------------------------------
SCHEMA = {
    "type": "object",
    "properties": {
        "vendor_name": {"type": ["string", "null"], "description": "Legal name of the company ISSUING the invoice (not the bill-to customer)."},
        "vendor_tax_id": {"type": ["string", "null"], "description": "Vendor tax registration (EIN/VAT/GSTIN) exactly as printed."},
        "invoice_number": {"type": ["string", "null"], "description": "The vendor's invoice number exactly as printed. null if not present."},
        "invoice_date": {"type": ["string", "null"], "description": "Issue date as YYYY-MM-DD. null if not present."},
        "due_date": {"type": ["string", "null"], "description": "Due date as YYYY-MM-DD, null if absent."},
        "currency": {"type": "string", "description": "ISO code, e.g. USD."},
        "po_reference": {"type": ["string", "null"], "description": "Purchase-order number ONLY if the invoice explicitly prints one. Do NOT put free-text references ('your ref', project names) here. null if absent."},
        "lines": {"type": "array", "items": {"type": "object", "properties": {
            "description": {"type": "string"}, "quantity": {"type": "number"},
            "unit_price": {"type": "number"}, "amount": {"type": "number"}}, "required": ["description", "amount"]}},
        "subtotal": {"type": ["number", "null"], "description": "Pre-tax subtotal if printed, else null."},
        "tax_amount": {"type": ["number", "null"]},
        "tax_rate_percent": {"type": ["number", "null"]},
        "total": {"type": ["number", "null"], "description": "Final amount payable as printed."},
        "prices_include_tax": {"type": "boolean", "description": "True ONLY if the document states line prices already include tax."},
        "confidence": {"type": "object", "description": "0-1 confidence per field: vendor_name, vendor_tax_id, invoice_number, invoice_date, po_reference, lines, total.",
                       "additionalProperties": {"type": "number"}},
        "notes": {"type": "string", "description": "Anything odd about the document (handwriting, stamps, illegible regions)."},
    },
    "required": ["vendor_name", "invoice_number", "invoice_date", "lines", "total", "confidence"],
}

SYSTEM_PROMPT = (
    "You extract structured data from vendor invoices for an accounts-payable team. "
    "Be literal: copy values exactly as printed, never infer or invent. If a field is missing or illegible return null "
    "and give it a low confidence - a wrong value is far worse than a null. Amounts are plain numbers without currency "
    "symbols. Do not put free-text references in po_reference; only an explicitly labelled purchase order number."
)


def llm_provider():
    if config.EXTRACTOR == "rules":
        return None
    if config.ANTHROPIC_API_KEY:
        return "anthropic"
    if config.GEMINI_API_KEY:
        return "gemini"
    return None


def _call_anthropic(path, mime, feedback=None):
    raw, mime = _payload_bytes(path, mime)
    data = base64.standard_b64encode(raw).decode()
    block = ({"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}}
             if mime == "application/pdf" else
             {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}})
    prompt = "Extract this invoice by calling record_invoice."
    if feedback:
        prompt += f"\n\nYour previous extraction failed validation: {feedback}\nRe-read the document carefully and correct any misread values."
    body = {"model": config.ANTHROPIC_MODEL, "max_tokens": 2000, "system": SYSTEM_PROMPT,
            "tools": [{"name": "record_invoice", "description": "Record the extracted invoice fields.", "input_schema": SCHEMA}],
            "tool_choice": {"type": "tool", "name": "record_invoice"},
            "messages": [{"role": "user", "content": [block, {"type": "text", "text": prompt}]}]}
    base = os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com").rstrip("/")
    r = requests.post(f"{base}/v1/messages", json=body, timeout=config.LLM_TIMEOUT,
                      headers={"x-api-key": config.ANTHROPIC_API_KEY, "anthropic-version": "2023-06-01",
                               "content-type": "application/json"})
    r.raise_for_status()
    for b in r.json().get("content", []):
        if b.get("type") == "tool_use":
            return b["input"]
    raise RuntimeError("model returned no tool_use block")


def _call_gemini(path, mime, feedback=None):
    raw, mime = _payload_bytes(path, mime)
    data = base64.standard_b64encode(raw).decode()
    prompt = SYSTEM_PROMPT + "\nReturn ONLY a JSON object matching this JSON schema:\n" + json.dumps(SCHEMA)
    if feedback:
        prompt += f"\nYour previous extraction failed validation: {feedback}. Re-read and correct."
    body = {"contents": [{"parts": [{"inline_data": {"mime_type": mime, "data": data}}, {"text": prompt}]}],
            "generationConfig": {"response_mime_type": "application/json", "temperature": 0}}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{config.GEMINI_MODEL}:generateContent"
    r = requests.post(url, params={"key": config.GEMINI_API_KEY}, json=body, timeout=config.LLM_TIMEOUT)
    r.raise_for_status()
    txt = r.json()["candidates"][0]["content"]["parts"][0]["text"]
    return json.loads(re.sub(r"^```(?:json)?|```$", "", txt.strip(), flags=re.M).strip())


def extract_llm(path, mime, feedback=None):
    provider = llm_provider()
    out = _call_anthropic(path, mime, feedback) if provider == "anthropic" else _call_gemini(path, mime, feedback)
    conf = {k: float(v) for k, v in (out.get("confidence") or {}).items() if isinstance(v, (int, float))}
    rate = out.get("tax_rate_percent")
    raw = dict(vendor_name=out.get("vendor_name"), vendor_tax_id=out.get("vendor_tax_id"),
               invoice_number=out.get("invoice_number"), invoice_date=to_iso_date(out.get("invoice_date")),
               due_date=to_iso_date(out.get("due_date")), currency=(out.get("currency") or "USD").upper(),
               po_reference=out.get("po_reference"), lines=out.get("lines") or [], subtotal=out.get("subtotal"),
               tax_amount=out.get("tax_amount"), tax_rate=(rate / 100 if rate is not None else None),
               total=out.get("total"), prices_include_tax=bool(out.get("prices_include_tax")))
    for f in ("vendor_name", "invoice_number", "invoice_date", "po_reference", "total", "lines", "vendor_tax_id"):
        conf.setdefault(f, 0.9 if raw.get(f) not in (None, [], "") else 0.0)
    return raw, conf, [out["notes"]] if out.get("notes") else []


# ------------------------------------------------------------------------------------------
# 4. Normalisation shared by both extractors
# ------------------------------------------------------------------------------------------
def normalise(raw, conf):
    """Clean types, drop empty strings -> None, complete line arithmetic."""
    def s(x):
        x = (x or "").strip() if isinstance(x, str) else x
        return x or None
    out = dict(raw)
    for f in ("vendor_name", "vendor_tax_id", "invoice_number", "po_reference"):
        out[f] = s(out.get(f))
    lines = []
    for l in out.get("lines") or []:
        q = parse_money(l.get("quantity"))
        p = parse_money(l.get("unit_price"))
        a = parse_money(l.get("amount"))
        if a is None and q is not None and p is not None:
            a = round(q * p, 2)
        if q is None and p and a:
            q = round(a / p, 4)
        if p is None and q and a:
            p = round(a / q, 4)
        if a is None:
            continue
        lines.append(dict(description=(l.get("description") or "").strip(), quantity=q if q is not None else 1.0,
                          unit_price=p if p is not None else a, amount=a))
    out["lines"] = lines
    for f in ("subtotal", "tax_amount", "total"):
        out[f] = parse_money(out.get(f))
    return out, conf


def extract(path, mime, doc, log=None):
    """Run the configured extractor. Returns dict(data, conf, notes, method). `log` is a callback(msg)."""
    log = log or (lambda m: None)
    provider = llm_provider()
    if provider:
        try:
            model = config.ANTHROPIC_MODEL if provider == "anthropic" else config.GEMINI_MODEL
            log(f"calling {provider} ({model}) with forced JSON schema")
            raw, conf, notes = extract_llm(path, mime)
            data, conf = normalise(raw, conf)
            return dict(data=data, conf=conf, notes=notes, method=f"LLM ({provider}: {model})", llm=True)
        except Exception as e:  # network, auth, schema... never let the LLM take the pipeline down
            log(f"LLM extraction failed ({type(e).__name__}: {str(e)[:120]}) - falling back to rules parser")
    if not doc["text"].strip():
        return dict(data=normalise(dict(lines=[], currency="USD"), {})[0], conf={}, notes=["document unreadable: no text layer and OCR unavailable"],
                    method="none", llm=False)
    raw, conf, notes = extract_rules(doc["text"], doc.get("ocr_conf"))
    data, conf = normalise(raw, conf)
    return dict(data=data, conf=conf, notes=notes, method="Rules parser (regex + layout)", llm=False)


def retry_with_feedback(path, mime, feedback):
    raw, conf, notes = extract_llm(path, mime, feedback)
    data, conf = normalise(raw, conf)
    return dict(data=data, conf=conf, notes=notes)


def guess_mime(filename):
    m = mimetypes.guess_type(filename)[0]
    return m or "application/pdf"
