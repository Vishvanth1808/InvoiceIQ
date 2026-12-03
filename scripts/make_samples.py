"""Generate the realistic test invoices (PDFs, plus a phone photo, a flatbed scan and a fax as images) and the manifest the UI uses for its sample picker.

Run:  python scripts/make_samples.py
Everything here is synthetic - vendors, amounts and the buyer ("Halcyon Foods Inc.") are invented.
"""
import io
import json
import os
import random

import pypdfium2 as pdfium
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "samples")
BUYER = ["Halcyon Foods Inc.", "500 Market Street, Chicago IL 60606"]
W, H = letter


def money(x):
    return f"{x:,.2f}"


def build_pdf(spec, path_or_buf):
    """Render one invoice. spec['style'] 'A' = classic table layout, 'B' = modern two-column layout."""
    c = canvas.Canvas(path_or_buf, pagesize=letter)
    style = spec["style"]
    lines = spec["lines"]
    rate = spec["tax_rate"]
    inclusive = spec.get("tax_inclusive", False)
    net = round(sum(q * p for _, q, p in lines), 2)
    if inclusive:
        total = net                       # printed prices already include tax
        tax = round(total - total / (1 + rate), 2)
    else:
        tax = round(net * rate, 2)
        total = round(net + tax, 2)
    spec["_net"], spec["_tax"], spec["_total"] = (round(total - tax, 2) if inclusive else net), tax, total

    # --- vendor header (first text line on the page is always the vendor name) ---------------
    c.setFont("Helvetica-Bold", 16 if style == "A" else 15)
    c.drawString(50, 750, spec["vendor"])
    c.setFont("Helvetica", 9)
    y = 735
    for ln in spec["address"]:
        c.drawString(50, y, ln)
        y -= 12
    if spec.get("tax_id"):
        c.drawString(50, y, ("Tax ID: " if style == "A" else "EIN: ") + spec["tax_id"])

    c.setFont("Helvetica-Bold", 20)
    c.drawString(50, 668, "INVOICE" if style == "A" else "TAX INVOICE")

    if style == "A":
        c.setFont("Helvetica", 10)
        y = 645
        meta = []
        if spec.get("invoice_no"):
            meta.append(f"Invoice No: {spec['invoice_no']}")
        if spec.get("date"):
            meta.append(f"Invoice Date: {spec['date']}")
        if spec.get("due"):
            meta.append(f"Due Date: {spec['due']}")
        if spec.get("po"):
            meta.append(f"PO Number: {spec['po']}")
        for m in meta:
            c.drawString(50, y, m)
            y -= 14
        c.setFont("Helvetica-Bold", 10)
        c.drawString(50, 575, "Bill To:")
        c.setFont("Helvetica", 10)
        c.drawString(50, 561, BUYER[0])
        c.drawString(50, 549, BUYER[1])
        hdr_y = 515
        cols = dict(desc=50, qty=360, price=450, amt=545)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(cols["desc"], hdr_y, "Description")
        c.drawRightString(cols["qty"], hdr_y, "Qty")
        c.drawRightString(cols["price"], hdr_y, "Unit Price")
        c.drawRightString(cols["amt"], hdr_y, "Amount")
        c.line(50, hdr_y - 5, 545, hdr_y - 5)
        c.setFont("Helvetica", 10)
        y = hdr_y - 22
        for d, q, p in lines:
            c.drawString(cols["desc"], y, d)
            c.drawRightString(cols["qty"], y, f"{q:g}")
            c.drawRightString(cols["price"], y, money(p))
            c.drawRightString(cols["amt"], y, money(q * p))
            y -= 18
        c.line(50, y + 8, 545, y + 8)
        y -= 14
        c.setFont("Helvetica", 10)
        if inclusive:
            c.setFont("Helvetica-Bold", 11)
            c.drawString(360, y, "TOTAL DUE")
            c.drawRightString(545, y, "$" + money(total))
            y -= 16
            c.setFont("Helvetica", 9)
            c.drawString(300, y, f"Prices include sales tax ({rate*100:g}%): {money(tax)}")
        else:
            c.drawString(360, y, "Subtotal")
            c.drawRightString(545, y, money(net))
            y -= 15
            c.drawString(360, y, f"Sales Tax ({rate*100:g}%)")
            c.drawRightString(545, y, money(tax))
            y -= 18
            c.setFont("Helvetica-Bold", 11)
            c.drawString(360, y, "TOTAL DUE")
            c.drawRightString(545, y, "$" + money(total))
    else:  # style B: two-column header, VAT-style labels, "Amount Due"
        c.setFont("Helvetica", 10)
        left = ["Bill To", BUYER[0], BUYER[1]]
        right = []
        if spec.get("invoice_no"):
            right.append(f"Invoice #: {spec['invoice_no']}")
        if spec.get("date"):
            right.append(f"Date: {spec['date']}")
        if spec.get("due"):
            right.append(f"Payable by: {spec['due']}")
        if spec.get("po"):
            right.append(f"PO Ref: {spec['po']}")
        if spec.get("your_ref"):
            right.append(f"Your ref: {spec['your_ref']}")
        y = 645
        for i in range(max(len(left), len(right))):
            if i < len(left):
                c.setFont("Helvetica-Bold" if i == 0 else "Helvetica", 10)
                c.drawString(50, y, left[i])
            if i < len(right):
                c.setFont("Helvetica", 10)
                c.drawString(340, y, right[i])
            y -= 14
        hdr_y = 540
        cols = dict(desc=50, qty=380, price=460, amt=550)
        c.setFillGray(0.92)
        c.rect(45, hdr_y - 6, 510, 18, fill=1, stroke=0)
        c.setFillGray(0)
        c.setFont("Helvetica-Bold", 9)
        c.drawString(cols["desc"], hdr_y, "Item")
        c.drawRightString(cols["qty"], hdr_y, "Qty")
        c.drawRightString(cols["price"], hdr_y, "Rate")
        c.drawRightString(cols["amt"], hdr_y, "Amount")
        c.setFont("Helvetica", 10)
        y = hdr_y - 24
        for d, q, p in lines:
            c.drawString(cols["desc"], y, d)
            c.drawRightString(cols["qty"], y, f"{q:g}")
            c.drawRightString(cols["price"], y, money(p))
            c.drawRightString(cols["amt"], y, money(q * p))
            y -= 20
        y -= 8
        if inclusive:
            c.setFont("Helvetica-Bold", 11)
            c.drawString(380, y, "Amount Due")
            c.drawRightString(550, y, "$" + money(total))
            y -= 16
            c.setFont("Helvetica", 9)
            c.drawString(300, y, f"Prices include sales tax ({rate*100:g}%): {money(tax)}")
        else:
            c.drawString(380, y, "Net Total")
            c.drawRightString(550, y, money(net))
            y -= 15
            c.drawString(380, y, f"VAT ({rate*100:g}%)")
            c.drawRightString(550, y, money(tax))
            y -= 18
            c.setFont("Helvetica-Bold", 11)
            c.drawString(380, y, "Amount Due")
            c.drawRightString(550, y, "$" + money(total))

    if spec.get("stamp"):                      # mail-room "RECEIVED" rubber stamp (scans only)
        c.saveState()
        c.translate(330, 215)
        c.rotate(7)
        c.setStrokeColorRGB(0.20, 0.28, 0.62)
        c.setFillColorRGB(0.20, 0.28, 0.62)
        c.setLineWidth(2)
        c.roundRect(0, 0, 190, 46, 5, stroke=1, fill=0)
        c.setFont("Helvetica-Bold", 15)
        c.drawCentredString(95, 27, "RECEIVED")
        c.setFont("Helvetica", 8.5)
        c.drawCentredString(95, 10, spec["stamp"])
        c.restoreState()

    c.setFont("Helvetica", 8)
    c.setFillGray(0.35)
    c.drawString(50, 70, spec.get("footer", "Payment terms as agreed. Thank you for your business."))
    c.drawString(50, 58, "Please quote the invoice number on your remittance advice.")
    c.showPage()
    c.save()


def degrade_to_scan(pdf_bytes, out_path, seed=7):
    """Rasterise a text PDF and make it look like a mediocre office scan, then wrap it in an image-only PDF."""
    rnd = random.Random(seed)
    pdf = pdfium.PdfDocument(pdf_bytes)
    img = pdf[0].render(scale=3.0).to_pil().convert("L")      # ~216 dpi
    img = img.rotate(0.6, expand=True, fillcolor=255, resample=Image.BICUBIC)   # slight skew
    img = img.filter(ImageFilter.GaussianBlur(0.9))
    img = ImageEnhance.Contrast(img).enhance(0.82)
    px = img.load()
    for _ in range(img.width * img.height // 400):             # speckle noise
        x, y = rnd.randrange(img.width), rnd.randrange(img.height)
        px[x, y] = max(0, px[x, y] - rnd.randrange(30, 110))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=62)
    buf.seek(0)
    c = canvas.Canvas(out_path, pagesize=letter)
    c.drawImage(ImageReader(buf), 0, 0, width=W, height=H)
    c.showPage()
    c.save()


# ------------------------------------------------------------------------------------------
# Image inputs: the same invoice, captured three different ways (phone photo / flatbed scan / fax)
# ------------------------------------------------------------------------------------------
def _render(pdf_bytes, scale):
    return pdfium.PdfDocument(pdf_bytes)[0].render(scale=scale).to_pil().convert("RGB")


def _persp_coeffs(dst_quad, src_quad):
    """Coefficients for PIL's PERSPECTIVE transform: maps each output (x, y) to a source point. Pure-python 8x8 solve."""
    A, b = [], []
    for (x, y), (X, Y) in zip(dst_quad, src_quad):
        A.append([x, y, 1, 0, 0, 0, -x * X, -y * X]); b.append(X)
        A.append([0, 0, 0, x, y, 1, -x * Y, -y * Y]); b.append(Y)
    n = 8
    for i in range(n):
        piv = max(range(i, n), key=lambda r: abs(A[r][i]))
        A[i], A[piv], b[i], b[piv] = A[piv], A[i], b[piv], b[i]
        for r in range(i + 1, n):
            f = A[r][i] / A[i][i]
            for k in range(i, n):
                A[r][k] -= f * A[i][k]
            b[r] -= f * b[i]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        x[i] = (b[i] - sum(A[i][k] * x[k] for k in range(i + 1, n))) / A[i][i]
    return x


def _noise_rgb(size, sigma):
    n = Image.effect_noise(size, sigma)
    return Image.merge("RGB", (n, n, n))


def _signed_noise(img, sigma):
    """Add zero-mean gaussian sensor noise."""
    return ImageChops.add(img, _noise_rgb(img.size, sigma), scale=1, offset=-128)


def to_phone_photo(pdf_bytes, out_path, seed=11):
    """A page photographed on a desk: tilt + keystone, uneven light, a hand-shadow, sensor noise, JPEG artefacts."""
    rnd = random.Random(seed)
    page = _render(pdf_bytes, 2.4)
    page = ImageChops.multiply(page, Image.new("RGB", page.size, (255, 250, 240)))      # warm paper
    CW, CH = 1800, 2300
    # desk with horizontal wood grain
    grain = Image.effect_noise((CW // 40, CH), 55).resize((CW, CH), Image.BICUBIC).filter(ImageFilter.GaussianBlur(1.2))
    grain = grain.transform((CW, CH), Image.AFFINE, (1, 0.02, 0, 0, 1, 0))
    desk = ImageOps.colorize(ImageOps.autocontrast(grain), black=(58, 44, 33), white=(128, 101, 76))
    # place the page: tilted ~2.5 degrees with a touch of keystone
    quad = [(176, 190), (1668, 150), (1706, 2108), (130, 2150)]                         # TL, TR, BR, BL on the canvas
    pw, ph = page.size
    coeffs = _persp_coeffs(quad, [(0, 0), (pw, 0), (pw, ph), (0, ph)])
    sheet = page.transform((CW, CH), Image.PERSPECTIVE, coeffs, Image.BICUBIC)
    mask = Image.new("L", page.size, 255).transform((CW, CH), Image.PERSPECTIVE, coeffs, Image.BILINEAR)
    shadow = ImageChops.offset(mask, 22, 30).filter(ImageFilter.GaussianBlur(26)).point(lambda v: int(v * 0.55))
    desk = Image.composite(Image.new("RGB", (CW, CH), (10, 8, 6)), desk, shadow)
    photo = Image.composite(sheet, desk, mask)
    # lighting: window light from the left + vignette + a soft shadow band from the phone/hand
    light = Image.linear_gradient("L").rotate(90).resize((CW, CH)).point(lambda v: int(185 + v * 0.30))       # 185..261
    photo = ImageChops.multiply(photo, Image.merge("RGB", (light, light, light)).point(lambda v: min(255, int(v * 1.0))))
    vig = Image.radial_gradient("L").resize((CW, CH), Image.BICUBIC).point(lambda v: int(255 - v * 0.30))
    photo = ImageChops.multiply(photo, Image.merge("RGB", (vig, vig, vig)))
    band = Image.new("L", (CW, CH), 255)
    bd = Image.new("L", (CW, CH), 0)
    ImageDraw.Draw(bd).polygon([(0, 1650), (CW, 1350), (CW, 1560), (0, 1900)], fill=int(255 * 0.12))
    bd = bd.filter(ImageFilter.GaussianBlur(70))
    photo = ImageChops.subtract(photo, Image.merge("RGB", (bd, bd, bd)))
    photo = photo.filter(ImageFilter.GaussianBlur(1.0))
    photo = _signed_noise(photo, 6)
    photo = ImageEnhance.Color(photo).enhance(0.9)
    photo.save(out_path, "JPEG", quality=78, optimize=True)


def to_flatbed_png(pdf_bytes, out_path, seed=5):
    """Office flatbed scan saved as PNG: grey, slightly off-square, dust specks, a faint glass streak, lid shadow at one edge."""
    rnd = random.Random(seed)
    img = _render(pdf_bytes, 2.2).convert("L")
    img = img.rotate(-0.7, expand=True, fillcolor=255, resample=Image.BICUBIC)
    w, h = img.size
    canvas = Image.new("L", (w + 70, h + 60), 226)                                      # scanner lid colour
    canvas.paste(img, (38, 24))
    d = ImageDraw.Draw(canvas)
    for i in range(26):                                                                  # lid shadow, left edge
        d.line([(i, 0), (i, canvas.height)], fill=max(120, 226 - (26 - i) * 4))
    canvas = ImageEnhance.Contrast(canvas).enhance(0.9)
    canvas = canvas.filter(ImageFilter.GaussianBlur(0.7))
    px = canvas.load()
    for _ in range(34):                                                                  # dust
        x, y = rnd.randrange(canvas.width), rnd.randrange(canvas.height)
        r = rnd.choice((1, 1, 2))
        for dx in range(-r, r + 1):
            for dy in range(-r, r + 1):
                if 0 <= x + dx < canvas.width and 0 <= y + dy < canvas.height:
                    px[x + dx, y + dy] = max(0, px[x + dx, y + dy] - rnd.randrange(60, 130))
    sx = rnd.randrange(canvas.width // 2, canvas.width - 80)                             # dust line on the glass
    for y in range(canvas.height):
        px[sx, y] = max(0, px[sx, y] - 14)
    canvas = ImageChops.add(canvas, Image.effect_noise(canvas.size, 6), scale=1, offset=-128)
    canvas.save(out_path, "PNG", optimize=True)


def to_fax_jpg(pdf_bytes, out_path, seed=3):
    """Low-resolution, thresholded fax-style image with toner specks and scan-line dropouts.
    Tuned so a person can still read it but OCR confidence lands below the 65% policy floor."""
    rnd = random.Random(seed)
    img = _render(pdf_bytes, 1.6).convert("L")
    img = img.rotate(0.9, expand=True, fillcolor=255, resample=Image.BICUBIC)
    img = img.filter(ImageFilter.GaussianBlur(1.0))
    img = ImageChops.add(img, Image.effect_noise(img.size, 20), scale=1, offset=-128)
    img = img.point(lambda v: 255 if v > 150 else 0)                                     # 1-bit, like a fax
    px = img.load()
    for _ in range(img.width * img.height // 800):                                       # toner specks
        px[rnd.randrange(img.width), rnd.randrange(img.height)] = 0
    for _ in range(32):                                                                  # dropped scan-line segments
        y, x0 = rnd.randrange(img.height), rnd.randrange(img.width - 150)
        for x in range(x0, x0 + rnd.randrange(30, 150)):
            px[x, y] = 255 if rnd.random() < 0.9 else px[x, y]
    img.save(out_path, "JPEG", quality=60)


IMAGE_MAKERS = {"photo": to_phone_photo, "flatbed": to_flatbed_png, "fax": to_fax_jpg}


NW = dict(vendor="Northwind Industrial Supplies Inc.", address=["1200 Industrial Way", "Gary, IN 46402"], tax_id="47-1234567")
BP = dict(vendor="Bluepeak Technologies LLC", address=["88 Harbor Drive, Suite 400", "Austin, TX 78701"], tax_id="83-7654321")
CF = dict(vendor="Cedar & Finch Logistics Ltd", address=["14 Dockside Road", "Memphis, TN 38103"], tax_id="12-9988776")
MO = dict(vendor="Meridian Office Solutions Inc.", address=["300 Commerce Parkway", "Columbus, OH 43215"], tax_id="58-2468135")
AT = dict(vendor="Atlas Facility Services LLC", address=["77 Foundry Lane", "Detroit, MI 48226"], tax_id="90-1357924")

GLOVES = "Industrial safety gloves (box of 100)"
HELMETS = "Safety helmets, Type II"
BOOTS = "Steel-toe work boots (pair)"
PALLET = "Pallet freight, Chicago-Dallas (per pallet)"
CHAIR = "Ergonomic office chair, model EC-500"
DESK = "Standing desk 60in, electric"
BOARD = "Whiteboard 6ft magnetic"
PAPER = "Printer paper A4, case of 10 reams"

SAMPLES = [
    dict(id="01", file="01_happy_path_northwind.pdf", order=1, kind="happy", style="A", **NW,
         invoice_no="INV-20417", date="2026-11-18", due="2026-12-18", po="PO-2026-0101", tax_rate=0.08,
         lines=[(GLOVES, 50, 42.50), (HELMETS, 40, 36.50), (BOOTS, 30, 89.00)],
         title="Happy path - clean itemised invoice",
         description="Text PDF, explicit PO number, 3 lines all on the PO. One unit price drifted +1.2% (inside tolerance).",
         expect="APPROVED"),
    dict(id="02", file="02_edge_scanned_no_po.pdf", order=2, kind="edge", edge="E1", style="B", scan=True, **MO,
         invoice_no="MOS-88412", date="24 Nov 2026", due="24 Dec 2026", po=None, your_ref="Facilities - Q4 order",
         tax_rate=0.08, lines=[(CHAIR, 12, 245.00), (DESK, 12, 410.00)],
         title="Edge 1 - scanned image, no PO number",
         description="Image-only scan (skewed, noisy). The vendor never printed a PO number, and Meridian has two open POs. "
                     "The pipeline OCRs it and has to infer the PO from line items.",
         expect="REVIEW"),
    dict(id="03", file="03_edge_bundled_tax_inclusive.pdf", order=3, kind="edge", edge="E2", style="B", **BP,
         invoice_no="BP-2026-1177", date="25 Nov 2026", due="25 Dec 2026", po="PO-2026-0102", tax_rate=0.08,
         tax_inclusive=True, lines=[("Server rack setup, 12-month support & cabling package", 1, 10800.00)],
         title="Edge 2 - bundled line, tax already inside the price",
         description="Vendor collapsed 3 PO lines into one 'package' line and printed prices tax-inclusive. "
                     "Naively this looks 8% over the PO.",
         expect="APPROVED"),
    dict(id="04a", file="04a_edge_split_po_invoice1.pdf", order=4, kind="edge", edge="E3", style="A", **CF,
         invoice_no="INV-CF-3301", date="2026-11-10", due="2026-12-25", po="PO-2026-0103", tax_rate=0.0,
         lines=[(PALLET, 40, 100.00)],
         title="Edge 3a - split PO, invoice 1 of 3 (40 pallets)",
         description="PO covers 100 pallets. Vendor bills in instalments. A partial invoice must NOT be rejected for being "
                     "smaller than the PO.",
         expect="APPROVED"),
    dict(id="04b", file="04b_edge_split_po_invoice2.pdf", order=5, kind="edge", edge="E3", style="A", **CF,
         invoice_no="INV-CF-3318", date="2026-11-20", due="2026-12-30", po="PO-2026-0103", tax_rate=0.0,
         lines=[(PALLET, 35, 100.00)],
         title="Edge 3b - split PO, invoice 2 of 3 (35 pallets)",
         description="Cumulative: 75 of 100 pallets now billed.",
         expect="APPROVED"),
    dict(id="04c", file="04c_edge_split_po_invoice3.pdf", order=6, kind="edge", edge="E3", style="A", **CF,
         invoice_no="INV-CF-3342", date="2026-11-28", due="2027-01-05", po="PO-2026-0103", tax_rate=0.0,
         lines=[(PALLET, 45, 100.00)],
         title="Edge 3c - split PO, invoice 3 of 3 (45 pallets)",
         description="Looks perfect on its own - correct price, correct PO. But only 25 pallets remain, so the cumulative "
                     "billing breaks the PO by 20%.",
         expect="HOLD"),
    dict(id="05", file="05_edge_reissued_duplicate.pdf", order=7, kind="edge", edge="E4", style="A", **NW,
         invoice_no="INV-20431", date="2026-11-20", due="2026-12-20", po="PO-2026-0101", tax_rate=0.08,
         lines=[(GLOVES, 50, 42.50), (HELMETS, 40, 36.50), (BOOTS, 30, 89.00)],
         title="Edge 4 - re-issued duplicate (new invoice number)",
         description="Same vendor, same lines, same total as the happy-path invoice but a NEW invoice number and date. "
                     "Exact-match duplicate checks miss this - classic double-payment pattern.",
         expect="HOLD"),
    dict(id="06", file="06_extra_missing_info.pdf", order=8, kind="extra", style="B", **AT,
         invoice_no=None, date=None, due=None, po="PO-2026-0106", tax_rate=0.08,
         lines=[("Quarterly HVAC maintenance visit", 1, 3200.00), ("HVAC filter replacement kit", 6, 85.00)],
         title="Extra - no invoice number, no date",
         description="Everything else checks out, but the document is missing the two fields an invoice cannot be paid without. "
                     "The process drafts one precise request to the vendor.",
         expect="INFO_NEEDED"),
    dict(id="07", file="07_extra_lookalike_vendor.pdf", order=9, kind="extra", style="A",
         vendor="Northwlnd Industrial Supplies Inc.", address=["1200 Industrial Way", "Gary, IN 46402"], tax_id="47-1234568",
         invoice_no="INV-88120", date="2026-11-26", due="2026-12-26", po="PO-2026-0101", tax_rate=0.08,
         lines=[(GLOVES, 20, 42.00)],
         title="Extra - look-alike vendor (possible impersonation)",
         description="Name differs from a real approved vendor by one letter and the Tax ID by one digit.",
         expect="HOLD"),
    dict(id="08", file="08_extra_unknown_vendor.pdf", order=10, kind="extra", style="B",
         vendor="Quickserve Marketing Group LLC", address=["9 Sunset Plaza", "Miami, FL 33101"], tax_id="61-5550199",
         invoice_no="QS-5520", date="27 Nov 2026", due="27 Dec 2026", po=None, tax_rate=0.08,
         lines=[("Social media campaign - November", 1, 2500.00), ("Banner printing", 4, 120.00)],
         title="Extra - vendor not in the approved list",
         description="No PO and a vendor we have never onboarded.",
         expect="REJECTED"),
    dict(id="09", file="09_extra_price_variance.pdf", order=11, kind="extra", style="B", **MO,
         invoice_no="MOS-88455", date="27 Nov 2026", due="27 Dec 2026", po="PO-2026-0109", tax_rate=0.08,
         lines=[(BOARD, 8, 95.00), (PAPER, 30, 55.60)],
         title="Extra - unit price up 6.9% on one line",
         description="Right PO, right quantities, but paper is billed above the agreed price. Between tolerance and 'stop'.",
         expect="REVIEW"),
    dict(id="10", file="10_image_phone_photo.jpg", order=12, kind="image", style="A", image="photo", **AT,
         invoice_no="AFS-30418", date="2026-11-29", due="2026-12-29", po="PO-2026-0106", tax_rate=0.08,
         lines=[("Quarterly HVAC maintenance visit", 1, 3200.00)],
         title="Phone photo (JPG) - tilted, uneven light",
         description="A JPG photographed on a desk: tilted, keystoned, shadowed, wood desk in the frame. OCR reads it, and "
                     "from there it is treated exactly like any other invoice. Bills the maintenance visit only (part 1 of the PO).",
         expect="APPROVED"),
    dict(id="11", file="11_image_flatbed_scan_overbilled.png", order=13, kind="image", style="B", image="flatbed", **MO,
         invoice_no="MOS-88471", date="30 Nov 2026", due="30 Dec 2026", po="PO-2026-0109", your_ref="Consumables - Nov",
         tax_rate=0.08, stamp="27 NOV 2026 - AP DEPT",
         lines=[(BOARD, 10, 95.00), (PAPER, 30, 52.00)],
         title="Flatbed scan (PNG) - billed more than ordered",
         description="A PNG from an office scanner with a mail-room stamp. OCR reads it fine; the business rule then catches "
                     "10 whiteboards billed against 8 ordered. Reading a scan well does not mean paying it.",
         expect="HOLD"),
    dict(id="12", file="12_image_poor_fax.jpg", order=14, kind="image", style="A", image="fax", **AT,
         invoice_no="AFS-30466", date="2026-11-30", due="2026-12-30", po="PO-2026-0106", tax_rate=0.08,
         lines=[("HVAC filter replacement kit", 6, 85.00)],
         title="Poor-quality fax (JPG) - too blurry to trust",
         description="Part 2 of the Atlas PO arrives as a low-resolution fax. OCR confidence is low and key fields cannot be "
                     "read. The pipeline will not guess at money: it flags the scan, asks the vendor to resend, and never rejects "
                     "or approves on a read it does not trust.",
         expect="INFO_NEEDED"),
]


def main():
    os.makedirs(OUT, exist_ok=True)
    manifest = []
    for s in SAMPLES:
        path = os.path.join(OUT, s["file"])
        if s.get("image") or s.get("scan"):
            buf = io.BytesIO()
            build_pdf(s, buf)
            if s.get("image"):
                IMAGE_MAKERS[s["image"]](buf.getvalue(), path)
            else:
                degrade_to_scan(buf.getvalue(), path)
        else:
            build_pdf(s, path)
        manifest.append(dict(id=s["id"], file=s["file"], order=s["order"], kind=s["kind"], edge=s.get("edge"),
                             title=s["title"], description=s["description"], expect=s["expect"],
                             vendor=s["vendor"], total=s["_total"], scanned=bool(s.get("scan") or s.get("image"))))
        print(f"  wrote {s['file']:<42} total {s['_total']:>10,.2f}")
    with open(os.path.join(OUT, "manifest.json"), "w") as f:
        json.dump(sorted(manifest, key=lambda m: m["order"]), f, indent=2)
    print("manifest.json written")


if __name__ == "__main__":
    main()
