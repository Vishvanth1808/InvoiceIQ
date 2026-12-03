"""Central configuration: paths, environment switches and the default approval policy."""
import os

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(BASE_DIR, "data"))
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
SAMPLES_DIR = os.path.join(BASE_DIR, "samples")
STATIC_DIR = os.path.join(BASE_DIR, "static")
DB_PATH = os.environ.get("DB_PATH", os.path.join(DATA_DIR, "invoiceiq.db"))

os.makedirs(UPLOAD_DIR, exist_ok=True)

# ---- extraction backends --------------------------------------------------------------
# EXTRACTOR=auto  -> LLM if an API key is present, otherwise the deterministic rules parser
# EXTRACTOR=llm   -> force LLM (falls back to rules if the call fails)
# EXTRACTOR=rules -> force the deterministic parser (no network, fully offline)
EXTRACTOR = os.environ.get("EXTRACTOR", "auto").lower()
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
ANTHROPIC_MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
LLM_TIMEOUT = float(os.environ.get("LLM_TIMEOUT", "60"))

# Cosmetic pacing between pipeline stages so a human can watch the live run view.
# Set STAGE_DELAY=0 for tests / batch use. This never changes any result.
STAGE_DELAY = float(os.environ.get("STAGE_DELAY", "0.45"))

# ---- decision policy (editable at runtime from the UI, stored in the DB) ---------------
DEFAULT_POLICY = {
    # Header-level amount tolerance: within EITHER the % or the absolute amount => auto-OK.
    "auto_tol_pct": 2.0,
    "auto_tol_abs": 25.0,
    # Between auto and review tolerance => human review. Beyond => hold.
    "review_tol_pct": 10.0,
    # Per-line unit price drift vs PO (only unfavourable drift is flagged).
    "price_tol_pct": 2.0,
    "price_review_pct": 10.0,
    # Vendor-name similarity (0-100): >= auto => same vendor, >= review => ask a human.
    "vendor_name_auto": 88,
    "vendor_name_review": 72,
    # Suspected-duplicate window for 'same vendor + same amount, different invoice number'.
    "dup_window_days": 14,
    # Anything above this goes to a human regardless (delegation-of-authority control).
    "auto_approve_limit": 25000.0,
    # Implied PO matching (no PO number on invoice): minimum score and margin over runner-up.
    "implied_po_min_score": 0.65,
    "implied_po_margin": 0.12,
    # Extraction confidence floors.
    "min_field_confidence": 0.80,
    "ocr_min_confidence": 65,
}

POLICY_LABELS = {
    "auto_tol_pct": ("Auto-approve tolerance (%)", "Invoice vs PO variance inside this % is accepted automatically"),
    "auto_tol_abs": ("Auto-approve tolerance ($)", "...or inside this absolute amount (whichever is greater)"),
    "review_tol_pct": ("Review band upper limit (%)", "Between auto and this limit => human review; beyond => hold"),
    "price_tol_pct": ("Unit price tolerance (%)", "Per-line unfavourable price drift accepted automatically"),
    "price_review_pct": ("Unit price review limit (%)", "Beyond this a line price mismatch blocks the invoice"),
    "vendor_name_auto": ("Vendor name match (auto)", "Fuzzy name score treated as the same vendor"),
    "vendor_name_review": ("Vendor name match (review)", "Below this the vendor is considered unknown"),
    "dup_window_days": ("Duplicate window (days)", "Look-back for same vendor + same amount under a new number"),
    "auto_approve_limit": ("Auto-approval limit ($)", "Invoices above this always need a human approver"),
    "implied_po_min_score": ("Implied PO min score", "Minimum confidence to infer a PO when none is printed"),
    "implied_po_margin": ("Implied PO margin", "Required lead over the second-best candidate PO"),
    "min_field_confidence": ("Min field confidence", "Critical fields below this are sent for review"),
    "ocr_min_confidence": ("Min OCR confidence", "Scans below this mean-confidence are sent for review"),
}
