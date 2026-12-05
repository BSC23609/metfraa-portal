"""Metfraa-branded Party Master (partner onboarding) PDF.

build_party_master_pdf(ref, data, docs) -> bytes
  ref   : submission reference (PM-YYYY-####)
  data  : the submitted payload dict (form field names)
  docs  : list of {"kind": ..., "filename": ...} attached documents
"""
import datetime
import io
import pathlib

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (Image, Paragraph, SimpleDocTemplate, Spacer,
                                Table, TableStyle)

NAVY = colors.HexColor("#0A2B66")
INK = colors.HexColor("#1E1D1D")
GRAY = colors.HexColor("#64748B")
LINE = colors.HexColor("#CBD5E1")
PANEL = colors.HexColor("#EEF3F9")
GOLD = colors.HexColor("#B08D57")

_IMG = pathlib.Path(__file__).resolve().parent.parent / "static" / "img"
_LOGO = _IMG / "bsg_group_logo.png"
_METFRAA_LOGO = _IMG / "metfraa_logo.png"
GROUP = "The Bharat Steel Group"
EMAIL = "info@metfraa.com"

VENDOR_TYPE = {"SU": "Supplier", "TR": "Transporter", "CO": "Contractor / Erector"}


def _s(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "Yes" if v else ""
    if isinstance(v, list):
        return ", ".join(str(x) for x in v if x not in (None, ""))
    return str(v).strip()


def build_party_master_pdf(ref: str, data: dict, docs=None) -> bytes:
    data = data or {}
    docs = docs or []
    is_vendor = _s(data.get("party_type")).lower() == "vendor"
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=16 * mm, bottomMargin=16 * mm,
                            leftMargin=15 * mm, rightMargin=15 * mm,
                            title=f"Party Master {ref}")
    ss = getSampleStyleSheet()
    W = 180 * mm
    lbl = ParagraphStyle("lbl", parent=ss["Normal"], fontName="Helvetica-Bold", fontSize=8.5,
                         textColor=GRAY, leading=12)
    val = ParagraphStyle("val", parent=ss["Normal"], fontSize=9.5, textColor=INK, leading=13)
    sec = ParagraphStyle("sec", parent=ss["Normal"], fontName="Helvetica-Bold", fontSize=10,
                         textColor=colors.white, leading=13)
    qt = ParagraphStyle("qt", parent=ss["Normal"], fontName="Times-Bold", fontSize=22,
                        textColor=colors.white, leading=24)
    band_val = ParagraphStyle("bv", parent=ss["Normal"], fontName="Helvetica-Bold", fontSize=9,
                              textColor=colors.white, alignment=2, leading=12)

    el = []

    def _img(path, w, h):
        if path.exists():
            try:
                return Image(str(path), width=w, height=h, kind="proportional")
            except Exception:
                return ""
        return ""

    # masthead
    head = Table([[_img(_METFRAA_LOGO, 52 * mm, 15 * mm), _img(_LOGO, 42 * mm, 12 * mm)]],
                 colWidths=[108 * mm, 72 * mm])
    head.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                              ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                              ("LEFTPADDING", (0, 0), (-1, -1), 0),
                              ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    el.append(head)
    el.append(Spacer(1, 12))

    # navy title band
    meta = Table([[Paragraph("REFERENCE", ParagraphStyle("l", parent=band_val, fontName="Helvetica",
                   textColor=colors.HexColor("#AFC0DC"), fontSize=7)), Paragraph(ref or "-", band_val)],
                  [Paragraph("DATE", ParagraphStyle("l2", parent=band_val, fontName="Helvetica",
                   textColor=colors.HexColor("#AFC0DC"), fontSize=7)),
                   Paragraph(datetime.date.today().strftime("%d %b %Y"), band_val)]],
                 colWidths=[30 * mm, 37 * mm])
    meta.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                              ("TOPPADDING", (0, 0), (-1, -1), 1), ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                              ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)]))
    band = Table([[Paragraph("Party Master", qt), meta]], colWidths=[105 * mm, 75 * mm])
    band.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), NAVY),
                              ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                              ("LEFTPADDING", (0, 0), (0, 0), 14), ("RIGHTPADDING", (-1, 0), (-1, 0), 14),
                              ("TOPPADDING", (0, 0), (-1, -1), 9), ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
                              ("LINEBELOW", (0, 0), (-1, -1), 1.4, GOLD)]))
    el.append(band)
    el.append(Paragraph("&nbsp;&nbsp;" + ("Vendor" if is_vendor else "Customer") + " / Business Partner onboarding sheet",
                        ParagraphStyle("st", parent=val, textColor=GRAY, fontSize=8.5)))
    el.append(Spacer(1, 10))

    def section(title, pairs):
        rows = [[Paragraph(k, lbl), Paragraph(_s(v).replace("\n", "<br/>") or "—", val)]
                for k, v in pairs if _s(v) != ""]
        if not rows:
            return
        hdr = Table([[Paragraph(title, sec)]], colWidths=[W])
        hdr.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), NAVY),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 10),
                                 ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
        el.append(hdr)
        t = Table(rows, colWidths=[52 * mm, 128 * mm])
        t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                               ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                               ("LINEBELOW", (0, 0), (-1, -2), 0.3, LINE),
                               ("BOX", (0, 0), (-1, -1), 0.5, LINE),
                               ("BACKGROUND", (0, 0), (0, -1), PANEL)]))
        el.append(t)
        el.append(Spacer(1, 10))

    # ---- classification
    cls = [("Party type", "Vendor" if is_vendor else "Customer"),
           ("Status", "Active" if data.get("status") else "Inactive"),
           ("GST treatment", data.get("gst_treatment")),
           ("GST No", data.get("gstin")),
           ("Tri-party", data.get("Tri_Party"))]
    if data.get("godown"):
        cls += [("Warehouse", data.get("warehouse_name")), ("Warehouse type", data.get("warehouse_type"))]
    if is_vendor:
        vt = [VENDOR_TYPE.get(x, x) for x in (data.get("vendor_type") or [])]
        cls.insert(1, ("Vendor type", ", ".join(vt)))
    else:
        cls.insert(1, ("Type", data.get("type_customer") or "Buyer"))
    section("Party Type & Classification", cls)

    # ---- basic / identity
    section("Basic Details", [
        ("Name", data.get("partyname")), ("Display name", data.get("display_name"))])

    # ---- address & contact
    section("Address & Contact Information", [
        ("Address line 1", data.get("billing_street")),
        ("Address line 2", data.get("billing_street_2")),
        ("PAN No.", data.get("pan_number")),
        ("Pincode", data.get("billing_code")),
        ("City", data.get("billing_city")),
        ("State", data.get("billing_state")),
        ("Country", data.get("billing_country")),
        ("Attention", data.get("billing_address_attention")),
        ("Currency", data.get("currency_code")),
        ("Email", data.get("email")),
        ("Website", data.get("website")),
        ("MSME registered", data.get("msme_registered")),
        ("MSME number (UAN)", data.get("uan")),
        ("Notes", data.get("notes"))])

    # ---- contractor / TDS (vendor)
    if is_vendor:
        tds = [("Contractor remarks", data.get("Remark")),
               ("Constitution of firm", data.get("Constitute")),
               ("PF No.", data.get("PFNo")), ("ESI No.", data.get("ESINo")),
               ("TDS deduction (%)", data.get("TDS")), ("TDS limit (INR)", data.get("Limit"))]
        mp = [(k, data.get(n)) for k, n in [
            ("Permanent", "Employee"), ("Skilled", "Skilled"), ("Foreman", "Foreman"),
            ("Helpers", "Helper"), ("Un-skilled", "Unskilled"), ("Supervisors", "Supervisors"),
            ("Engineers", "Engineers"), ("Technicians", "Technicians"), ("Total", "Total")]
            if _s(data.get(n)) not in ("", "0")]
        section("Contractor / Erector & TDS Details", tds + mp)

    # ---- bank
    section("Bank Details", [
        ("Account holder name", data.get("accountholdername")),
        ("Bank name", data.get("bankname")),
        ("Account No.", data.get("accountno")),
        ("IFSC code", data.get("ifsccode"))])

    # ---- contacts
    for i, c in enumerate(data.get("contacts") or [], 1):
        nm = " ".join(x for x in [_s(c.get("salutation")), _s(c.get("pname")), _s(c.get("plast"))] if x)
        section(f"Contact {i}" + (" (Default)" if c.get("isdefault") else ""), [
            ("Name", nm), ("Email", c.get("pmail")),
            ("Contact No.", (_s(c.get("pcontactcode")) + " " + _s(c.get("pcontact"))).strip()),
            ("Designation", c.get("pdesignation")), ("Department", c.get("pdepartment"))])

    # ---- additional addresses
    for i, a in enumerate(data.get("addresses") or [], 1):
        rows = [("Address line 1", a.get("additionaladdressline1")),
                ("Address line 2", a.get("additionaladdressline2")),
                ("Pincode", a.get("additionalpincode")), ("City", a.get("additionalcity")),
                ("State", a.get("additionalstate")), ("Country", a.get("additionalcountry")),
                ("Attention", a.get("additionalattention"))]
        if a.get("additionalwarehouse"):
            rows += [("Warehouse name", a.get("additionalwarehousename")),
                     ("Warehouse type", a.get("additionalwarehousetype"))]
        section(f"Additional Address {i}", rows)

    # ---- documents
    if docs:
        section("Attached Documents", [
            ({"gst_certificate": "GST Certificate", "msme_certificate": "MSME Certificate",
              "pan_card": "PAN Card", "cancelled_cheque": "Cancelled Cheque"}.get(d.get("kind"), d.get("kind") or "Document"),
             d.get("filename")) for d in docs])

    def _page(canvas, docu):
        canvas.saveState()
        canvas.setFillColor(NAVY)
        canvas.rect(0, A4[1] - 3 * mm, A4[0], 3 * mm, stroke=0, fill=1)
        canvas.setFillColor(GOLD)
        canvas.rect(0, A4[1] - 3.7 * mm, A4[0], 0.7 * mm, stroke=0, fill=1)
        canvas.setStrokeColor(GOLD)
        canvas.setLineWidth(0.6)
        canvas.line(15 * mm, 12 * mm, 195 * mm, 12 * mm)
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(GRAY)
        canvas.drawString(15 * mm, 8 * mm,
                          "Metfraa Steel Buildings Pvt. Ltd.  ·  A Bharat Steel Group company  ·  " + EMAIL)
        canvas.drawRightString(195 * mm, 8 * mm, f"Page {docu.page}")
        canvas.restoreState()

    doc.build(el, onFirstPage=_page, onLaterPages=_page)
    return buf.getvalue()


# Attachment merge order for the combined ("Full form") PDF.
_DOC_ORDER = ["gst_certificate", "pan_card", "msme_certificate", "cancelled_cheque"]


def _img_to_pdf(content: bytes) -> bytes | None:
    """Render an uploaded image as a single A4 PDF page (fit, centred)."""
    try:
        from PIL import Image as PILImage
        from reportlab.pdfgen import canvas as rl_canvas
        im = PILImage.open(io.BytesIO(content))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        pw, ph = A4
        margin = 12 * mm
        maxw, maxh = pw - 2 * margin, ph - 2 * margin
        iw, ih = im.size
        r = min(maxw / iw, maxh / ih)
        dw, dh = iw * r, ih * r
        buf = io.BytesIO()
        c = rl_canvas.Canvas(buf, pagesize=A4)
        from reportlab.lib.utils import ImageReader
        c.drawImage(ImageReader(im), (pw - dw) / 2, (ph - dh) / 2, dw, dh,
                    preserveAspectRatio=True, mask="auto")
        c.showPage()
        c.save()
        return buf.getvalue()
    except Exception:
        return None


def build_party_full_pdf(form_pdf: bytes, docs) -> bytes:
    """Combined PDF for ERP: the branded form followed by the attachments in
    order (GST, PAN, MSME, cancelled cheque). PDFs are appended as-is; images
    become one page each. `docs` items: {kind, filename, mime_type, content}."""
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter()

    def _add(b):
        if not b:
            return
        try:
            for pg in PdfReader(io.BytesIO(b)).pages:
                writer.add_page(pg)
        except Exception:
            pass

    _add(form_pdf)
    by_kind = {}
    for d in docs or []:
        by_kind.setdefault(d.get("kind"), d)
    for kind in _DOC_ORDER:
        d = by_kind.get(kind)
        if not d or not d.get("content"):
            continue
        mime = (d.get("mime_type") or "").lower()
        fn = (d.get("filename") or "").lower()
        if "pdf" in mime or fn.endswith(".pdf"):
            _add(d["content"])
        else:
            _add(_img_to_pdf(d["content"]))

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
