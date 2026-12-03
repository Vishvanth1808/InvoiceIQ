"""Small, dependency-light helpers shared by extraction and checks."""
import re
from datetime import date, datetime

from dateutil import parser as dateparser
from rapidfuzz import fuzz

LEGAL_SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "pvt", "corp", "corporation", "co", "company", "llp", "plc", "gmbh"}
STOPWORDS = {"the", "of", "a", "an", "per", "and", "for", "with", "to", "in", "on"}

MONEY_RE = re.compile(r"(?<![\w.,])-?\$?\s?\d[\d,]*\.\d{2}(?!\d)")


def parse_money(s):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return float(s)
    t = re.sub(r"[^\d.\-]", "", str(s))
    try:
        return float(t) if t not in ("", "-", ".") else None
    except ValueError:
        return None


def money_tokens(line):
    return [parse_money(m) for m in MONEY_RE.findall(line)]


def norm_name(s):
    s = (s or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    toks = [t for t in s.split() if t not in LEGAL_SUFFIXES]
    return " ".join(toks)


def name_similarity(a, b):
    """0-100. Order-insensitive but strict enough that 'Northwlnd' vs 'Northwind' still scores ~97."""
    return fuzz.token_sort_ratio(norm_name(a), norm_name(b))


def norm_desc(s):
    s = (s or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return " ".join(t for t in s.split() if t not in STOPWORDS)


def desc_similarity(a, b):
    """0-1 similarity of two line descriptions (blend of set- and order-based fuzzy ratios)."""
    x, y = norm_desc(a), norm_desc(b)
    if not x or not y:
        return 0.0
    return (fuzz.token_set_ratio(x, y) + fuzz.token_sort_ratio(x, y)) / 200.0


def norm_alnum(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def invoice_key(s):
    """Canonical invoice number: 'INV-00123', 'inv 123', '123' all become '123'."""
    k = norm_alnum(s)
    k = re.sub(r"^(INVOICE|INV|BILL|NO)+", "", k)
    k = k.lstrip("0")
    return k or norm_alnum(s)


def to_iso_date(s):
    if not s:
        return None
    if isinstance(s, (date, datetime)):
        return s.strftime("%Y-%m-%d")
    try:
        return dateparser.parse(str(s), dayfirst=False, fuzzy=True).strftime("%Y-%m-%d")
    except Exception:
        return None


def days_between(a, b):
    try:
        return abs((datetime.strptime(a, "%Y-%m-%d") - datetime.strptime(b, "%Y-%m-%d")).days)
    except Exception:
        return None


def fmt_money(x, cur="USD"):
    if x is None:
        return "-"
    sym = {"USD": "$", "EUR": "EUR ", "GBP": "GBP "}.get(cur, "")
    return f"{'-' if x < 0 else ''}{sym}{abs(x):,.2f}"
