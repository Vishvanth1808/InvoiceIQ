"""Procurement master data: approved vendors and open purchase orders.

This stands in for the company's ERP / procurement system. In production this module would be
replaced by a connector (SAP Ariba, Oracle Fusion, NetSuite...); the pipeline only talks to
the tables through `db.query`, so nothing else changes.
"""
from . import db

VENDORS = [
    dict(id="V001", name="Northwind Industrial Supplies Inc.", aliases=["Northwind Industrial", "Northwind Supplies"],
         tax_id="47-1234567", status="approved", payment_terms="Net 30", expected_tax_rate=0.08),
    dict(id="V002", name="Bluepeak Technologies LLC", aliases=["Bluepeak Tech"],
         tax_id="83-7654321", status="approved", payment_terms="Net 30", expected_tax_rate=0.08),
    dict(id="V003", name="Cedar & Finch Logistics Ltd", aliases=["Cedar and Finch Logistics", "Cedar Finch Logistics"],
         tax_id="12-9988776", status="approved", payment_terms="Net 45", expected_tax_rate=0.0),
    dict(id="V004", name="Meridian Office Solutions Inc.", aliases=["Meridian Office"],
         tax_id="58-2468135", status="approved", payment_terms="Net 30", expected_tax_rate=0.08),
    dict(id="V005", name="Atlas Facility Services LLC", aliases=["Atlas Facilities"],
         tax_id="90-1357924", status="approved", payment_terms="Net 30", expected_tax_rate=0.08),
]

POS = [
    dict(po_number="PO-2026-0101", vendor_id="V001", po_date="2026-10-20", currency="USD", tax_rate=0.08,
         description="Safety equipment - Q4 restock",
         lines=[dict(desc="Industrial safety gloves (box of 100)", qty=50, unit_price=42.00),
                dict(desc="Safety helmets, Type II", qty=40, unit_price=36.50),
                dict(desc="Steel-toe work boots (pair)", qty=30, unit_price=89.00)]),
    dict(po_number="PO-2026-0102", vendor_id="V002", po_date="2026-10-22", currency="USD", tax_rate=0.08,
         description="Server rack project",
         lines=[dict(desc="Rack server installation & configuration", qty=1, unit_price=4200.00),
                dict(desc="12-month premium support plan", qty=1, unit_price=3800.00),
                dict(desc="Network cabling (per drop)", qty=40, unit_price=50.00)]),
    dict(po_number="PO-2026-0103", vendor_id="V003", po_date="2026-10-25", currency="USD", tax_rate=0.0,
         description="Pallet freight Chicago-Dallas",
         lines=[dict(desc="Pallet freight, Chicago-Dallas (per pallet)", qty=100, unit_price=100.00)]),
    dict(po_number="PO-2026-0104", vendor_id="V004", po_date="2026-10-28", currency="USD", tax_rate=0.08,
         description="Office furniture - new floor",
         lines=[dict(desc="Ergonomic office chair, model EC-500", qty=12, unit_price=245.00),
                dict(desc="Standing desk 60in, electric", qty=12, unit_price=410.00)]),
    dict(po_number="PO-2026-0106", vendor_id="V005", po_date="2026-11-02", currency="USD", tax_rate=0.08,
         description="HVAC quarterly maintenance",
         lines=[dict(desc="Quarterly HVAC maintenance visit", qty=1, unit_price=3200.00),
                dict(desc="HVAC filter replacement kit", qty=6, unit_price=85.00)]),
    dict(po_number="PO-2026-0109", vendor_id="V004", po_date="2026-11-05", currency="USD", tax_rate=0.08,
         description="Office consumables",
         lines=[dict(desc="Whiteboard 6ft magnetic", qty=8, unit_price=95.00),
                dict(desc="Printer paper A4, case of 10 reams", qty=30, unit_price=52.00)]),
]


def seed_if_empty():
    if db.one("SELECT COUNT(*) AS n FROM vendors")["n"]:
        return
    for v in VENDORS:
        db.execute("INSERT INTO vendors VALUES(?,?,?,?,?,?,?)",
                   (v["id"], v["name"], db.dumps(v["aliases"]), v["tax_id"], v["status"],
                    v["payment_terms"], v["expected_tax_rate"]))
    for p in POS:
        db.execute("INSERT INTO pos VALUES(?,?,?,?,?,?,?)",
                   (p["po_number"], p["vendor_id"], p["po_date"], p["currency"], p["tax_rate"],
                    p["description"], db.dumps(p["lines"])))


def vendors():
    out = db.query("SELECT * FROM vendors ORDER BY id")
    for v in out:
        v["aliases"] = db.loads(v["aliases"], [])
    return out


def pos():
    out = db.query("SELECT * FROM pos ORDER BY po_number")
    for p in out:
        p["lines"] = db.loads(p["lines"], [])
    return out


def get_po(po_number):
    p = db.one("SELECT * FROM pos WHERE po_number=?", (po_number,))
    if p:
        p["lines"] = db.loads(p["lines"], [])
    return p


def po_ledger(po_number):
    """Committed (approved) spend on a PO: totals and per-line quantities."""
    rows = db.query("SELECT line_idx, SUM(qty) AS qty, SUM(amount_net) AS amt FROM ledger "
                    "WHERE po_number=? GROUP BY line_idx", (po_number,))
    per_line = {r["line_idx"]: r["qty"] for r in rows if r["line_idx"] >= 0}
    committed = sum(r["amt"] or 0 for r in rows)
    return dict(committed=round(committed, 2), per_line_qty=per_line)


def po_summary(p):
    net_total = round(sum(l["qty"] * l["unit_price"] for l in p["lines"]), 2)
    led = po_ledger(p["po_number"])
    lines = []
    for i, l in enumerate(p["lines"]):
        used = led["per_line_qty"].get(i, 0)
        lines.append(dict(l, idx=i, invoiced_qty=used, remaining_qty=round(l["qty"] - used, 4)))
    return dict(p, lines=lines, net_total=net_total, committed=led["committed"],
                remaining=round(net_total - led["committed"], 2))
