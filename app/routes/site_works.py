"""Project Operations (Site Works) — new module.

Slice 1: site master (with per-site billing rates) + BOQ & rates.
Self-contained; replaces the legacy /project-ops module (which is retired but
keeps its data). Later slices add measurements -> JMR and RA bills.
"""
import logging
from datetime import datetime

import re
from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile, File, Form
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from ..access import get_access
from ..database import get_db, engine
from ..deps import get_current_user
from datetime import date as _date
from ..models import (Employee, PWSite, PWBoqItem, PWJmr, PWMeasurement,
                      PWBill, PWBillLine, PWGang, PWWorker, PWAttendance,
                      PWAdvance, PWPayRun, PWConfig, PWDpr, PWChk,
                      PWVendor, PWConBill, PWPayApproval, PWManpower, PWSiteVendor, PWVendorRate, PWAttn,
                      PWPayWeek, PWPayLine,
                      PWMaterial, PWMatMove, PWMachine, PWMacUsage, PWMacBill, PWMiscExp)

router = APIRouter(prefix="/projects", tags=["site-works"])
log = logging.getLogger("site_works")
templates = Jinja2Templates(directory="app/templates")

_ENSURED = False


def _ensure():
    """Lazy-create this module's tables (no INIT_DB dependency)."""
    global _ENSURED
    if _ENSURED:
        return
    for m in (PWSite, PWBoqItem, PWJmr, PWMeasurement, PWBill, PWBillLine,
              PWGang, PWWorker, PWAttendance, PWAdvance, PWPayRun,
              PWConfig, PWDpr, PWChk, PWVendor, PWConBill, PWPayApproval, PWManpower, PWSiteVendor, PWVendorRate, PWAttn,
              PWPayWeek, PWPayLine,
              PWMaterial, PWMatMove, PWMachine, PWMacUsage, PWMacBill, PWMiscExp):
        try:
            m.__table__.create(bind=engine, checkfirst=True)
        except Exception as e:  # pragma: no cover
            log.warning("ensure %s: %s", m.__tablename__, e)
    _ENSURED = True


def _guard(db: Session, user: Employee):
    if not get_access(db, user).can_admin_project_ops:
        raise HTTPException(status_code=403, detail="Project Operations access only")


def _can_edit(db: Session, user: Employee) -> bool:
    return bool(get_access(db, user).can_admin_project_ops)


def _guard_pay(db: Session, user: Employee):
    """Wage-run access: project-ops admin, or a Verifier / Approver."""
    acc = get_access(db, user)
    if not (acc.can_admin_project_ops or acc.can_verify_pay or acc.can_approve_pay):
        raise HTTPException(status_code=403, detail="Wage run access only")


def _num(v, default=0.0):
    if v in (None, ""):
        return default
    try:
        return float(v)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="Invalid number")


# ------------------------------------------------------------------ page

@router.get("/", response_class=HTMLResponse)
def page(request: Request, user: Employee = Depends(get_current_user),
         db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    cfg = _get_config(db)
    return templates.TemplateResponse(request, "site_works.html",
                                      {"user": user, "wages_only": False,
                                       "show_peb": bool(cfg.show_peb)})


@router.get("/wages", response_class=HTMLResponse)
def page_wages(request: Request, user: Employee = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """Daily Wages as its own top-level screen (linked from the portal home)."""
    _guard_pay(db, user)
    _ensure()
    return templates.TemplateResponse(request, "site_works.html",
                                      {"user": user, "wages_only": True, "show_peb": True})


# --------------------------------------------------------------- sites

def _site_json(s: PWSite) -> dict:
    return {
        "id": s.id, "name": s.name, "client": s.client or "",
        "wo_no": s.wo_no or "", "location": s.location or "",
        "status": s.status or "open",
        "retention_pct": s.retention_pct, "cess_pct": s.cess_pct,
        "tds_pct": s.tds_pct, "gst_pct": s.gst_pct,
        "pf_pct": (s.pf_pct if s.pf_pct is not None else 12),
        "esi_pct": (s.esi_pct if s.esi_pct is not None else 0.75),
        "week_start_dow": (s.week_start_dow if s.week_start_dow is not None else 5),
        "start_date": s.start_date.isoformat() if s.start_date else "",
        "end_date": s.end_date.isoformat() if s.end_date else "",
        "has_po": bool(s.po_content), "po_filename": s.po_filename or "",
    }


@router.get("/api/sites")
def api_sites(include_closed: str | None = None,
              user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    q = db.query(PWSite)
    if str(include_closed or "").lower() not in ("1", "true", "yes"):
        q = q.filter(PWSite.status != "closed")
    rows = q.order_by(PWSite.status, PWSite.name).all()
    return {"sites": [_site_json(s) for s in rows], "can_edit": _can_edit(db, user)}


@router.post("/api/sites")
async def api_site_save(request: Request, user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    b = await request.json()
    name = (b.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Site name is required")

    def _pct(key, fallback):
        return _num(b.get(key), fallback) if key in b else fallback

    sid = b.get("id")
    if sid:
        s = db.query(PWSite).filter(PWSite.id == sid).first()
        if not s:
            raise HTTPException(status_code=404, detail="Site not found")
    else:
        s = PWSite()
        db.add(s)
    s.name = name
    s.client = (b.get("client") or "").strip() or None
    s.wo_no = (b.get("wo_no") or "").strip() or None
    s.location = (b.get("location") or "").strip() or None
    if "status" in b:
        s.status = "closed" if (b.get("status") == "closed") else "open"
    s.retention_pct = _pct("retention_pct", s.retention_pct if sid else 5)
    s.cess_pct = _pct("cess_pct", s.cess_pct if sid else 1)
    s.tds_pct = _pct("tds_pct", s.tds_pct if sid else 2)
    s.gst_pct = _pct("gst_pct", s.gst_pct if sid else 18)
    s.pf_pct = _pct("pf_pct", (s.pf_pct if s.pf_pct is not None else 12) if sid else 12)
    s.esi_pct = _pct("esi_pct", (s.esi_pct if s.esi_pct is not None else 0.75) if sid else 0.75)
    if "week_start_dow" in b:
        try:
            dow = int(b.get("week_start_dow"))
        except (TypeError, ValueError):
            dow = 5
        s.week_start_dow = dow if 0 <= dow <= 6 else 5
    elif not sid:
        s.week_start_dow = 5
    if "start_date" in b:
        s.start_date = _pdate_opt(b.get("start_date"))
    if "end_date" in b:
        s.end_date = _pdate_opt(b.get("end_date"))
    db.commit()
    return {"ok": True, "id": s.id}


@router.delete("/api/sites/{sid}")
def api_site_delete(sid: int, user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    s = db.query(PWSite).filter(PWSite.id == sid).first()
    if not s:
        raise HTTPException(status_code=404, detail="Site not found")
    # A site with BOQ items is closed (keeps history); an empty one is removed.
    has_boq = db.query(PWBoqItem).filter(PWBoqItem.site_id == sid).first()
    if has_boq:
        s.status = "closed"
        db.commit()
        return {"ok": True, "closed": True}
    db.delete(s)
    db.commit()
    return {"ok": True, "deleted": True}


# --------------------------------------------------------------- BOQ

@router.get("/api/sites/{sid}/boq")
def api_boq(sid: int, user: Employee = Depends(get_current_user),
            db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    rows = (db.query(PWBoqItem).filter(PWBoqItem.site_id == sid)
            .order_by(PWBoqItem.sort_order, PWBoqItem.id).all())
    items = [{"id": r.id, "sn": r.sn, "code": r.code or "",
              "description": r.description or "", "unit": r.unit or "",
              "qty": r.qty or 0, "rate": r.rate or 0,
              "amount": round((r.qty or 0) * (r.rate or 0), 2)} for r in rows]
    total = round(sum(i["amount"] for i in items), 2)
    return {"items": items, "total": total, "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/boq")
async def api_boq_save(sid: int, request: Request,
                       user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """Replace the site's BOQ with the submitted rows (full-list save)."""
    _guard(db, user)
    _ensure()
    s = db.query(PWSite).filter(PWSite.id == sid).first()
    if not s:
        raise HTTPException(status_code=404, detail="Site not found")
    b = await request.json()
    rows = b.get("items") or []
    db.query(PWBoqItem).filter(PWBoqItem.site_id == sid).delete()
    for i, it in enumerate(rows, start=1):
        desc = (it.get("description") or "").strip()
        if not desc:
            continue
        db.add(PWBoqItem(
            site_id=sid, sn=i, code=(it.get("code") or "").strip() or None,
            description=desc, unit=(it.get("unit") or "").strip() or None,
            qty=_num(it.get("qty"), 0), rate=_num(it.get("rate"), 0),
            sort_order=i))
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------- helpers (slice 2)

def _parse_date(sv):
    if not sv:
        return _date.today()
    try:
        return datetime.strptime(str(sv)[:10], "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid date (YYYY-MM-DD)")


def _dim(v):
    """A measurement dimension: blank means 'not applicable' (factor 1)."""
    if v in (None, ""):
        return 1.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return 1.0


def _calc_qty(nos, length, breadth, depth):
    n = _num(nos, 1) or 1
    return round(n * _dim(length) * _dim(breadth) * _dim(depth), 4)


def _next_jmr_ref(db: Session, sid: int) -> str:
    yr = _date.today().year
    n = db.query(PWJmr).filter(PWJmr.site_id == sid).count() + 1
    return f"JMR-{yr}-{n:03d}"


def _boq_label(db: Session, sid: int) -> dict:
    return {b.id: ((b.code + " ") if b.code else "") + (b.description or "")
            for b in db.query(PWBoqItem).filter(PWBoqItem.site_id == sid).all()}


# --------------------------------------------------------------- measurements

@router.get("/api/sites/{sid}/measurements")
def api_measurements(sid: int, user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    """All measurement lines for a site. Lines already in a JMR are locked."""
    _guard(db, user)
    _ensure()
    labels = _boq_label(db, sid)
    jrefs = {j.id: (j.ref, j.status) for j in db.query(PWJmr).filter(PWJmr.site_id == sid).all()}
    rows = (db.query(PWMeasurement).filter(PWMeasurement.site_id == sid)
            .order_by(PWMeasurement.jmr_id.isnot(None), PWMeasurement.sort_order,
                      PWMeasurement.id).all())
    out = []
    for r in rows:
        jr = jrefs.get(r.jmr_id)
        out.append({
            "id": r.id, "boq_item_id": r.boq_item_id,
            "boq_label": labels.get(r.boq_item_id, ""),
            "mdate": r.mdate.isoformat() if r.mdate else "",
            "description": r.description or "", "nos": r.nos, "length": r.length,
            "breadth": r.breadth, "depth": r.depth, "unit": r.unit or "",
            "qty": r.qty or 0, "remarks": r.remarks or "",
            "jmr_id": r.jmr_id, "jmr_ref": jr[0] if jr else "",
            "locked": bool(r.jmr_id),
        })
    return {"items": out, "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/measurements")
async def api_measurements_save(sid: int, request: Request,
                                user: Employee = Depends(get_current_user),
                                db: Session = Depends(get_db)):
    """Replace the site's DRAFT (not-yet-in-a-JMR) measurement lines. Lines that
    are already in a JMR are never touched here."""
    _guard(db, user)
    _ensure()
    if not db.query(PWSite).filter(PWSite.id == sid).first():
        raise HTTPException(status_code=404, detail="Site not found")
    b = await request.json()
    rows = b.get("items") or []
    db.query(PWMeasurement).filter(PWMeasurement.site_id == sid,
                                   PWMeasurement.jmr_id.is_(None)).delete()
    for i, it in enumerate(rows, start=1):
        has_dims = any(it.get(k) not in (None, "") for k in ("nos", "length", "breadth", "depth"))
        if not it.get("boq_item_id") and not (it.get("description") or "").strip() and not has_dims:
            continue
        db.add(PWMeasurement(
            site_id=sid, boq_item_id=it.get("boq_item_id") or None,
            mdate=_parse_date(it.get("mdate")),
            description=(it.get("description") or "").strip() or None,
            nos=_num(it.get("nos"), 1), length=(_num(it.get("length"), None) if it.get("length") not in (None, "") else None),
            breadth=(_num(it.get("breadth"), None) if it.get("breadth") not in (None, "") else None),
            depth=(_num(it.get("depth"), None) if it.get("depth") not in (None, "") else None),
            unit=(it.get("unit") or "").strip() or None,
            qty=_calc_qty(it.get("nos"), it.get("length"), it.get("breadth"), it.get("depth")),
            remarks=(it.get("remarks") or "").strip() or None, sort_order=i))
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------- JMR

def _jmr_json(db: Session, j: PWJmr) -> dict:
    lines = db.query(PWMeasurement).filter(PWMeasurement.jmr_id == j.id).all()
    return {"id": j.id, "ref": j.ref, "title": j.title or "",
            "jdate": j.jdate.isoformat() if j.jdate else "", "status": j.status,
            "measured_by": j.measured_by or "", "checked_by": j.checked_by or "",
            "remarks": j.remarks or "", "lines": len(lines),
            "qty": round(sum((m.qty or 0) for m in lines), 3),
            "signed_at": j.signed_at.isoformat() if j.signed_at else None}


@router.get("/api/sites/{sid}/jmr")
def api_jmr_list(sid: int, user: Employee = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    rows = db.query(PWJmr).filter(PWJmr.site_id == sid).order_by(PWJmr.id.desc()).all()
    # how many draft measurement lines are available to roll into a new JMR
    avail = (db.query(PWMeasurement)
             .filter(PWMeasurement.site_id == sid, PWMeasurement.jmr_id.is_(None)).count())
    return {"jmrs": [_jmr_json(db, j) for j in rows], "available": avail,
            "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/jmr")
async def api_jmr_create(sid: int, request: Request,
                         user: Employee = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    """Roll the site's current draft measurements (or a chosen subset) into a new
    JMR for sign-off."""
    _guard(db, user)
    _ensure()
    if not db.query(PWSite).filter(PWSite.id == sid).first():
        raise HTTPException(status_code=404, detail="Site not found")
    b = await request.json()
    q = db.query(PWMeasurement).filter(PWMeasurement.site_id == sid,
                                       PWMeasurement.jmr_id.is_(None))
    ids = b.get("measurement_ids")
    if ids:
        q = q.filter(PWMeasurement.id.in_(ids))
    lines = q.all()
    if not lines:
        raise HTTPException(status_code=400, detail="No draft measurements to include. Add measurements first.")
    j = PWJmr(site_id=sid, ref=_next_jmr_ref(db, sid),
              title=(b.get("title") or "").strip() or None,
              jdate=_parse_date(b.get("jdate")),
              measured_by=(b.get("measured_by") or "").strip() or None,
              checked_by=(b.get("checked_by") or "").strip() or None,
              remarks=(b.get("remarks") or "").strip() or None, status="draft")
    db.add(j)
    db.flush()
    for m in lines:
        m.jmr_id = j.id
    db.commit()
    return {"ok": True, "id": j.id, "ref": j.ref}


@router.get("/api/jmr/{jid}")
def api_jmr_detail(jid: int, user: Employee = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    j = db.query(PWJmr).filter(PWJmr.id == jid).first()
    if not j:
        raise HTTPException(status_code=404, detail="JMR not found")
    labels = _boq_label(db, j.site_id)
    rows = (db.query(PWMeasurement).filter(PWMeasurement.jmr_id == jid)
            .order_by(PWMeasurement.boq_item_id, PWMeasurement.sort_order, PWMeasurement.id).all())
    lines = [{"boq_label": labels.get(m.boq_item_id, "") or "—",
              "mdate": m.mdate.isoformat() if m.mdate else "",
              "description": m.description or "", "nos": m.nos, "length": m.length,
              "breadth": m.breadth, "depth": m.depth, "unit": m.unit or "",
              "qty": m.qty or 0, "remarks": m.remarks or ""} for m in rows]
    # per-BOQ-item totals
    totals = {}
    for m in rows:
        key = labels.get(m.boq_item_id, "") or "—"
        totals[key] = round(totals.get(key, 0) + (m.qty or 0), 3)
    return {"jmr": _jmr_json(db, j), "lines": lines,
            "totals": [{"item": k, "qty": v} for k, v in totals.items()]}


@router.post("/api/jmr/{jid}/sign")
def api_jmr_sign(jid: int, user: Employee = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    j = db.query(PWJmr).filter(PWJmr.id == jid).first()
    if not j:
        raise HTTPException(status_code=404, detail="JMR not found")
    j.status = "signed"
    j.signed_at = datetime.utcnow()
    db.commit()
    return {"ok": True}


@router.post("/api/jmr/{jid}/delete")
def api_jmr_delete(jid: int, user: Employee = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """Discard a draft JMR: its measurement lines return to the draft pool. A
    signed JMR cannot be deleted."""
    _guard(db, user)
    _ensure()
    j = db.query(PWJmr).filter(PWJmr.id == jid).first()
    if not j:
        raise HTTPException(status_code=404, detail="JMR not found")
    if j.status == "signed":
        raise HTTPException(status_code=400, detail="A signed JMR cannot be deleted.")
    db.query(PWMeasurement).filter(PWMeasurement.jmr_id == jid).update(
        {PWMeasurement.jmr_id: None}, synchronize_session=False)
    db.delete(j)
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------- RA bills (slice 3)

def _next_bill(db: Session, sid: int):
    n = db.query(PWBill).filter(PWBill.site_id == sid).count() + 1
    return n, f"RA-{_date.today().year}-{n:03d}"


def _bill_totals(lines, b) -> dict:
    """Gross from line amounts; GST added; retention/cess/TDS and advance
    deducted. net = gross + gst - retention - cess - tds - advance."""
    gross = round(sum((l.get("amount") if isinstance(l, dict) else l.amount) or 0 for l in lines), 2)
    ret = round(gross * (b.retention_pct or 0) / 100, 2)
    cess = round(gross * (b.cess_pct or 0) / 100, 2)
    tds = round(gross * (b.tds_pct or 0) / 100, 2)
    gst = round(gross * (b.gst_pct or 0) / 100, 2)
    adv = round(b.advance_recovery or 0, 2)
    net = round(gross + gst - ret - cess - tds - adv, 2)
    return {"gross": gross, "gst": gst, "retention": ret, "cess": cess,
            "tds": tds, "advance": adv, "net": net}


def _signed_measured_by_item(db: Session, sid: int) -> dict:
    """Total signed-JMR quantity per BOQ item for a site."""
    out = {}
    rows = (db.query(PWMeasurement)
            .join(PWJmr, PWMeasurement.jmr_id == PWJmr.id)
            .filter(PWMeasurement.site_id == sid, PWJmr.status == "signed").all())
    for m in rows:
        if m.boq_item_id:
            out[m.boq_item_id] = round(out.get(m.boq_item_id, 0) + (m.qty or 0), 3)
    return out


def _billed_by_item(db: Session, sid: int, exclude_bill_id=None) -> dict:
    """Quantity already billed per BOQ item across the site's existing bills."""
    out = {}
    q = (db.query(PWBillLine).join(PWBill, PWBillLine.bill_id == PWBill.id)
         .filter(PWBill.site_id == sid))
    if exclude_bill_id:
        q = q.filter(PWBill.id != exclude_bill_id)
    for l in q.all():
        if l.boq_item_id:
            out[l.boq_item_id] = round(out.get(l.boq_item_id, 0) + (l.qty or 0), 3)
    return out


@router.get("/api/sites/{sid}/bill-builder")
def api_bill_builder(sid: int, user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    """Suggested item-rate lines for a new RA bill: measured (signed JMR) minus
    already billed, per BOQ item, at the BOQ rate."""
    _guard(db, user)
    _ensure()
    s = db.query(PWSite).filter(PWSite.id == sid).first()
    if not s:
        raise HTTPException(status_code=404, detail="Site not found")
    measured = _signed_measured_by_item(db, sid)
    billed = _billed_by_item(db, sid)
    lines = []
    for bq in (db.query(PWBoqItem).filter(PWBoqItem.site_id == sid)
               .order_by(PWBoqItem.sort_order, PWBoqItem.id).all()):
        m = measured.get(bq.id, 0)
        bl = billed.get(bq.id, 0)
        this_qty = round(m - bl, 3)
        lines.append({
            "boq_item_id": bq.id, "code": bq.code or "",
            "description": bq.description or "", "unit": bq.unit or "",
            "rate": bq.rate or 0, "measured": m, "billed": bl,
            "qty": this_qty if this_qty > 0 else 0,
            "amount": round((this_qty if this_qty > 0 else 0) * (bq.rate or 0), 2)})
    _, ref = _next_bill(db, sid)
    return {"lines": lines, "ref": ref,
            "rates": {"retention_pct": s.retention_pct, "cess_pct": s.cess_pct,
                      "tds_pct": s.tds_pct, "gst_pct": s.gst_pct},
            "can_edit": _can_edit(db, user)}


def _bill_json(db: Session, b: PWBill, with_lines=False) -> dict:
    lines = (db.query(PWBillLine).filter(PWBillLine.bill_id == b.id)
             .order_by(PWBillLine.sort_order, PWBillLine.id).all())
    t = _bill_totals(lines, b)
    out = {"id": b.id, "ref": b.ref, "bill_no": b.bill_no,
           "bill_date": b.bill_date.isoformat() if b.bill_date else "",
           "bill_type": b.bill_type, "status": b.status,
           "retention_pct": b.retention_pct, "cess_pct": b.cess_pct,
           "tds_pct": b.tds_pct, "gst_pct": b.gst_pct,
           "advance_recovery": b.advance_recovery or 0, "remarks": b.remarks or "",
           "totals": t}
    if with_lines:
        out["lines"] = [{"boq_item_id": l.boq_item_id, "description": l.description or "",
                         "unit": l.unit or "", "rate": l.rate or 0, "qty": l.qty or 0,
                         "amount": l.amount or 0} for l in lines]
    return out


@router.get("/api/sites/{sid}/bills")
def api_bills(sid: int, user: Employee = Depends(get_current_user),
              db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    rows = db.query(PWBill).filter(PWBill.site_id == sid).order_by(PWBill.id.desc()).all()
    return {"bills": [_bill_json(db, b) for b in rows], "can_edit": _can_edit(db, user)}


def _apply_bill(db: Session, b: PWBill, body: dict):
    b.bill_date = _parse_date(body.get("bill_date"))
    b.bill_type = "daywork" if body.get("bill_type") == "daywork" else "item_rate"
    b.retention_pct = _num(body.get("retention_pct"), b.retention_pct or 0)
    b.cess_pct = _num(body.get("cess_pct"), b.cess_pct or 0)
    b.tds_pct = _num(body.get("tds_pct"), b.tds_pct or 0)
    b.gst_pct = _num(body.get("gst_pct"), b.gst_pct or 0)
    b.advance_recovery = _num(body.get("advance_recovery"), 0)
    b.remarks = (body.get("remarks") or "").strip() or None


def _save_bill_lines(db: Session, bill_id: int, rows):
    db.query(PWBillLine).filter(PWBillLine.bill_id == bill_id).delete()
    for i, it in enumerate(rows, start=1):
        desc = (it.get("description") or "").strip()
        qty = _num(it.get("qty"), 0)
        rate = _num(it.get("rate"), 0)
        if not desc and not qty:
            continue
        db.add(PWBillLine(bill_id=bill_id, boq_item_id=it.get("boq_item_id") or None,
                          description=desc or None, unit=(it.get("unit") or "").strip() or None,
                          rate=rate, qty=qty, amount=round(qty * rate, 2), sort_order=i))


@router.post("/api/sites/{sid}/bills")
async def api_bill_create(sid: int, request: Request,
                          user: Employee = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    if not db.query(PWSite).filter(PWSite.id == sid).first():
        raise HTTPException(status_code=404, detail="Site not found")
    body = await request.json()
    n, ref = _next_bill(db, sid)
    b = PWBill(site_id=sid, bill_no=n, ref=ref, status="draft")
    _apply_bill(db, b, body)
    db.add(b)
    db.flush()
    _save_bill_lines(db, b.id, body.get("items") or [])
    db.commit()
    return {"ok": True, "id": b.id, "ref": b.ref}


@router.get("/api/bills/{bid}")
def api_bill_detail(bid: int, user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    b = db.query(PWBill).filter(PWBill.id == bid).first()
    if not b:
        raise HTTPException(status_code=404, detail="Bill not found")
    s = db.query(PWSite).filter(PWSite.id == b.site_id).first()
    out = _bill_json(db, b, with_lines=True)
    out["site"] = {"name": s.name if s else "", "client": (s.client if s else "") or "",
                   "wo_no": (s.wo_no if s else "") or ""}
    return out


@router.post("/api/bills/{bid}")
async def api_bill_update(bid: int, request: Request,
                          user: Employee = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    b = db.query(PWBill).filter(PWBill.id == bid).first()
    if not b:
        raise HTTPException(status_code=404, detail="Bill not found")
    if b.status == "approved":
        raise HTTPException(status_code=400, detail="An approved bill cannot be edited.")
    body = await request.json()
    _apply_bill(db, b, body)
    _save_bill_lines(db, b.id, body.get("items") or [])
    db.commit()
    return {"ok": True}


@router.post("/api/bills/{bid}/approve")
def api_bill_approve(bid: int, user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    b = db.query(PWBill).filter(PWBill.id == bid).first()
    if not b:
        raise HTTPException(status_code=404, detail="Bill not found")
    b.status = "approved"
    b.approved_at = datetime.utcnow()
    db.commit()
    return {"ok": True}


@router.post("/api/bills/{bid}/delete")
def api_bill_delete(bid: int, user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    b = db.query(PWBill).filter(PWBill.id == bid).first()
    if not b:
        raise HTTPException(status_code=404, detail="Bill not found")
    if b.status == "approved":
        raise HTTPException(status_code=400, detail="An approved bill cannot be deleted.")
    db.query(PWBillLine).filter(PWBillLine.bill_id == bid).delete()
    db.delete(b)
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------- PO upload -> BOQ

_PO_MAX = 4 * 1024 * 1024  # keep under Vercel's ~4.5MB request limit
_UNIT_RE = re.compile(r"\b(nos?|no\.?|mt|m\.?t|sqm|sq\.?m|cum|cu\.?m|rmt|rm|mtr|m|kg|kgs|ton|tonne|each|ea|ls|lot|set|pair|litre|ltr|l)\b", re.I)
_NUM = r"[-+]?\d[\d,]*\.?\d*"


def _parse_po_text(text: str):
    """Best-effort: pull candidate BOQ rows (description, unit, qty, rate) from PO
    text. Rough — meant to be reviewed/edited before adding, not trusted blindly."""
    rows = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if len(line) < 6:
            continue
        nums = re.findall(_NUM, line.replace("₹", " "))
        um = _UNIT_RE.search(line)
        if not um or len(nums) < 2:
            continue
        vals = [float(n.replace(",", "")) for n in nums if n.replace(",", "") not in ("", ".")]
        if len(vals) < 2:
            continue
        rate = vals[-1] if len(vals) >= 2 else 0
        qty = vals[-2] if len(vals) >= 2 else 0
        desc = line[:um.start()].strip(" .:-|\t") or line
        desc = re.sub(r"^\d+[.)]\s*", "", desc)  # drop a leading serial number
        if not desc:
            continue
        rows.append({"description": desc[:180], "unit": um.group(0),
                     "qty": qty, "rate": rate})
    return rows[:200]


@router.post("/api/sites/{sid}/po")
async def api_po_upload(sid: int, file: UploadFile = File(...),
                        user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """Store a PO PDF on the site and return best-effort candidate BOQ rows."""
    _guard(db, user)
    _ensure()
    s = db.query(PWSite).filter(PWSite.id == sid).first()
    if not s:
        raise HTTPException(status_code=404, detail="Site not found")
    data = await file.read()
    if len(data) > _PO_MAX:
        raise HTTPException(status_code=413, detail="PO file too large (max 4 MB).")
    s.po_content = data
    s.po_filename = file.filename or "po.pdf"
    db.commit()
    candidates = []
    try:
        import io
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        text = "\n".join((pg.extract_text() or "") for pg in reader.pages)
        candidates = _parse_po_text(text)
    except Exception as e:
        log.warning("[po] parse failed: %s", e)
    return {"ok": True, "filename": s.po_filename, "candidates": candidates}


@router.get("/api/sites/{sid}/po")
def api_po_download(sid: int, user: Employee = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    _guard(db, user)
    _ensure()
    s = db.query(PWSite).filter(PWSite.id == sid).first()
    if not s or not s.po_content:
        raise HTTPException(status_code=404, detail="No PO on file")
    fn = s.po_filename or "po.pdf"
    return Response(content=bytes(s.po_content), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{fn}"'})


# ==================================================================== #
#  PAYROLL (daily wages): teams, workers, attendance, advances, pay    #
#  Week runs Saturday -> Friday, faithful to the Site Works artifact.  #
# ==================================================================== #

ADV_TYPES = ["advance", "mess", "tools", "fine", "other"]
ADV_LABELS = {"advance": "Cash advance", "mess": "Mess / ration / stay",
              "tools": "Tools / damage", "fine": "Fine / penalty", "other": "Other"}
DEFAULT_PF_PCT = 12.0
DEFAULT_ESI_PCT = 0.75


def _r2(x):
    return round(float(x or 0) + 0.0, 2)


def _r3(x):
    return round(float(x or 0) + 0.0, 3)


def _pdate_opt(sv):
    if not sv:
        return None
    try:
        return datetime.strptime(str(sv)[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _week_start(d, dow=5):
    """First day (weekday `dow`, Mon=0..Sun=6; default 5=Saturday) of the pay
    week containing date d."""
    try:
        dow = int(dow)
    except (TypeError, ValueError):
        dow = 5
    if not (0 <= dow <= 6):
        dow = 5
    diff = (d.weekday() - dow) % 7
    from datetime import timedelta
    return d - timedelta(days=diff)


def _site_or_404(db: Session, sid: int) -> PWSite:
    s = db.query(PWSite).filter(PWSite.id == sid).first()
    if not s:
        raise HTTPException(status_code=404, detail="Site not found")
    return s


def _site_dow(s: PWSite) -> int:
    return s.week_start_dow if (s and s.week_start_dow is not None) else 5


def _week_end(ws):
    from datetime import timedelta
    return ws + timedelta(days=6)


def _week_days(ws):
    from datetime import timedelta
    return [ws + timedelta(days=i) for i in range(7)]


def _day_factor(st):
    return 1.0 if st == "P" else (0.5 if st == "H" else 0.0)


def _w_ot(w):
    if w.ot_rate not in (None, ""):
        try:
            return float(w.ot_rate)
        except (TypeError, ValueError):
            pass
    return _r2((float(w.wage or 0)) / 8.0)


def _gang_json(g: PWGang) -> dict:
    return {"id": g.id, "name": g.name, "gtype": g.gtype or "gang",
            "leader": g.leader or "", "phone": g.phone or ""}


def _worker_json(w: PWWorker) -> dict:
    return {"id": w.id, "site_id": w.site_id, "code": w.code or "", "name": w.name or "",
            "trade": w.trade or "", "skill": w.skill or "", "wage": w.wage or 0,
            "ot_rate": (w.ot_rate if w.ot_rate is not None else ""),
            "gang_id": w.gang_id or 0, "pay_to": w.pay_to or "self",
            "active": bool(w.active), "phone": w.phone or "", "pay_ref": w.pay_ref or "",
            "join_date": w.join_date.isoformat() if w.join_date else "",
            "pf": bool(w.pf), "esi": bool(w.esi)}


# ------------------------------------------------------------ teams

@router.get("/api/sites/{sid}/gangs")
def api_gangs(sid: int, user: Employee = Depends(get_current_user),
              db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    rows = db.query(PWGang).filter(PWGang.site_id == sid).order_by(PWGang.name).all()
    return {"gangs": [_gang_json(g) for g in rows], "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/gangs")
async def api_gang_save(sid: int, request: Request,
                        user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Team name is required")
    gid = body.get("id")
    g = db.query(PWGang).filter(PWGang.id == gid, PWGang.site_id == sid).first() if gid else None
    if not g:
        g = PWGang(site_id=sid)
        db.add(g)
    g.name = name
    g.gtype = body.get("gtype") or "gang"
    g.leader = (body.get("leader") or "").strip()
    g.phone = (body.get("phone") or "").strip()
    db.commit()
    return {"ok": True, "id": g.id}


@router.delete("/api/gangs/{gid}")
def api_gang_delete(gid: int, user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    g = db.query(PWGang).filter(PWGang.id == gid).first()
    if not g:
        raise HTTPException(status_code=404, detail="Not found")
    # detach workers from this team
    db.query(PWWorker).filter(PWWorker.gang_id == gid).update(
        {PWWorker.gang_id: None, PWWorker.pay_to: "self"})
    db.delete(g)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------ workers

@router.get("/api/sites/{sid}/workers")
def api_workers(sid: int, user: Employee = Depends(get_current_user),
                db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    ws = db.query(PWWorker).filter(PWWorker.site_id == sid).order_by(
        PWWorker.active.desc(), PWWorker.name).all()
    gs = db.query(PWGang).filter(PWGang.site_id == sid).order_by(PWGang.name).all()
    return {"workers": [_worker_json(w) for w in ws],
            "gangs": [_gang_json(g) for g in gs],
            "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/workers")
async def api_worker_save(sid: int, request: Request,
                          user: Employee = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    body = await request.json()
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Worker name is required")
    wage = _num(body.get("wage"), 0)
    if wage <= 0:
        raise HTTPException(status_code=400, detail="A fixed daily wage is required")
    wid = body.get("id")
    w = db.query(PWWorker).filter(PWWorker.id == wid, PWWorker.site_id == sid).first() if wid else None
    if not w:
        w = PWWorker(site_id=sid)
        db.add(w)
    w.code = (body.get("code") or "").strip()
    w.name = name
    w.trade = (body.get("trade") or "").strip()
    w.skill = (body.get("skill") or "").strip()
    w.wage = wage
    otr = body.get("ot_rate")
    w.ot_rate = (None if otr in (None, "") else _num(otr, 0))
    gid = body.get("gang_id")
    w.gang_id = (int(gid) if gid else None)
    w.pay_to = body.get("pay_to") or ("self" if not w.gang_id else "gang")
    w.active = bool(body.get("active", True))
    w.phone = (body.get("phone") or "").strip()
    w.pay_ref = (body.get("pay_ref") or "").strip()
    w.join_date = _pdate_opt(body.get("join_date"))
    w.pf = bool(body.get("pf"))
    w.esi = bool(body.get("esi"))
    db.commit()
    return {"ok": True, "id": w.id}


@router.delete("/api/workers/{wid}")
def api_worker_delete(wid: int, user: Employee = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    w = db.query(PWWorker).filter(PWWorker.id == wid).first()
    if not w:
        raise HTTPException(status_code=404, detail="Not found")
    has_att = db.query(PWAttendance.id).filter(PWAttendance.worker_id == wid).first()
    has_adv = db.query(PWAdvance.id).filter(PWAdvance.worker_id == wid).first()
    if has_att or has_adv:
        # keep the record (history); just deactivate
        w.active = False
        db.commit()
        return {"ok": True, "deactivated": True}
    db.delete(w)
    db.commit()
    return {"ok": True, "deactivated": False}


@router.post("/api/sites/{sid}/workers/paste")
async def api_workers_paste(sid: int, request: Request,
                            user: Employee = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    """Bulk import: one worker per line, tab/comma separated:
    Code | Name | Trade | Daily wage | Team(optional)."""
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    body = await request.json()
    blob = body.get("blob") or ""
    gangs = {g.name.lower(): g for g in db.query(PWGang).filter(PWGang.site_id == sid).all()}
    n = 0
    for raw in blob.splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = re.split(r"\t|,|\s{2,}", line)
        parts = [p.strip() for p in parts if p.strip() != ""]
        if len(parts) < 2:
            continue
        code, name = parts[0], parts[1]
        trade = parts[2] if len(parts) > 2 else ""
        wage = _num(parts[3], 0) if len(parts) > 3 else 0
        team = parts[4] if len(parts) > 4 else ""
        if wage <= 0:
            continue
        g = gangs.get(team.lower()) if team else None
        db.add(PWWorker(site_id=sid, code=code, name=name, trade=trade, wage=wage,
                        gang_id=(g.id if g else None),
                        pay_to=("gang" if g else "self"), active=True))
        n += 1
    db.commit()
    return {"ok": True, "added": n}


# ------------------------------------------------------------ attendance

@router.get("/api/sites/{sid}/attendance")
def api_attendance(sid: int, date: str | None = None,
                   user: Employee = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    site = _site_or_404(db, sid)
    d = _parse_date(date)
    ws = _week_start(d, _site_dow(site))
    workers = db.query(PWWorker).filter(
        PWWorker.site_id == sid, PWWorker.active == True).order_by(PWWorker.name).all()  # noqa: E712
    # only those who had joined on/before d
    workers = [w for w in workers if (not w.join_date or w.join_date <= d)]
    marks = {a.worker_id: a for a in db.query(PWAttendance).filter(
        PWAttendance.site_id == sid, PWAttendance.mdate == d).all()}
    gangs = {g.id: g.name for g in db.query(PWGang).filter(PWGang.site_id == sid).all()}
    rows = []
    for w in workers:
        a = marks.get(w.id)
        rows.append({"worker_id": w.id, "name": w.name, "code": w.code or "",
                     "trade": w.trade or "", "team": gangs.get(w.gang_id, ""),
                     "wage": w.wage or 0,
                     "status": (a.status if a else "A"),
                     "ot_hours": (a.ot_hours if a and a.ot_hours else 0),
                     "locked": bool(a.locked) if a else False})
    return {"date": d.isoformat(), "week_start": ws.isoformat(),
            "week_end": _week_end(ws).isoformat(), "rows": rows,
            "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/attendance")
async def api_attendance_save(sid: int, request: Request,
                              user: Employee = Depends(get_current_user),
                              db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    body = await request.json()
    d = _parse_date(body.get("date"))
    existing = {a.worker_id: a for a in db.query(PWAttendance).filter(
        PWAttendance.site_id == sid, PWAttendance.mdate == d).all()}
    saved = 0
    for r in (body.get("rows") or []):
        wid = r.get("worker_id")
        if not wid:
            continue
        st = (r.get("status") or "A").upper()
        if st not in ("P", "H", "A"):
            st = "A"
        ot = _num(r.get("ot_hours"), 0)
        a = existing.get(int(wid))
        if a and a.locked:
            continue   # week already paid — do not overwrite
        if not a:
            a = PWAttendance(site_id=sid, worker_id=int(wid), mdate=d)
            db.add(a)
        a.status = st
        a.ot_hours = ot
        saved += 1
    db.commit()
    return {"ok": True, "saved": saved}


# ------------------------------------------------------------ advances

@router.get("/api/sites/{sid}/advances")
def api_advances(sid: int, only_open: str | None = None,
                 user: Employee = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    q = db.query(PWAdvance).filter(PWAdvance.site_id == sid)
    if only_open and str(only_open) not in ("0", "false"):
        q = q.filter(PWAdvance.pay_id == None)  # noqa: E711
    rows = q.order_by(PWAdvance.adate.desc(), PWAdvance.id.desc()).limit(300).all()
    names = {w.id: w.name for w in db.query(PWWorker).filter(PWWorker.site_id == sid).all()}
    out = [{"id": a.id, "worker_id": a.worker_id, "worker": names.get(a.worker_id, "?"),
            "atype": a.atype, "atype_label": ADV_LABELS.get(a.atype, "Other"),
            "amount": a.amount or 0, "adate": a.adate.isoformat() if a.adate else "",
            "note": a.note or "", "closed": bool(a.pay_id)} for a in rows]
    return {"advances": out, "types": [[t, ADV_LABELS[t]] for t in ADV_TYPES],
            "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/advances")
async def api_advance_save(sid: int, request: Request,
                           user: Employee = Depends(get_current_user),
                           db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    body = await request.json()
    wid = body.get("worker_id")
    amt = _num(body.get("amount"), 0)
    if not wid or amt <= 0:
        raise HTTPException(status_code=400, detail="Worker and amount are required")
    atype = body.get("atype") or "advance"
    if atype not in ADV_TYPES:
        atype = "other"
    db.add(PWAdvance(site_id=sid, worker_id=int(wid), atype=atype, amount=amt,
                     adate=_parse_date(body.get("adate")), note=(body.get("note") or "").strip()))
    db.commit()
    return {"ok": True}


@router.delete("/api/advances/{aid}")
def api_advance_delete(aid: int, user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    a = db.query(PWAdvance).filter(PWAdvance.id == aid).first()
    if not a:
        raise HTTPException(status_code=404, detail="Not found")
    if a.pay_id:
        raise HTTPException(status_code=400, detail="This advance is closed in a paid week")
    db.delete(a)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------ pay run

def _compute_run(db: Session, sid: int, ws, pf_pct=DEFAULT_PF_PCT, esi_pct=DEFAULT_ESI_PCT):
    """Build the weekly wage register for site sid, week starting ws (Saturday).
    Returns {lines, totals, week_start, week_end}."""
    we = _week_end(ws)
    workers = {w.id: w for w in db.query(PWWorker).filter(PWWorker.site_id == sid).all()}
    gangs = {g.id: g.name for g in db.query(PWGang).filter(PWGang.site_id == sid).all()}
    atts = db.query(PWAttendance).filter(
        PWAttendance.site_id == sid, PWAttendance.mdate >= ws,
        PWAttendance.mdate <= we).all()
    agg = {}
    for a in atts:
        x = agg.setdefault(a.worker_id, {"P": 0, "H": 0, "A": 0, "ot": 0.0, "days": {}})
        if a.status == "P":
            x["P"] += 1
        elif a.status == "H":
            x["H"] += 1
        elif a.status == "A":
            x["A"] += 1
        x["ot"] += float(a.ot_hours or 0)
        tag = a.status + (("+" + str(_r3(a.ot_hours))) if a.ot_hours else "")
        x["days"][a.mdate.isoformat()] = tag
    # open advances up to week end
    adv_by_worker = {}
    for a in db.query(PWAdvance).filter(
            PWAdvance.site_id == sid, PWAdvance.pay_id == None,  # noqa: E711
            PWAdvance.adate <= we).all():
        t = a.atype if a.atype in ADV_TYPES else "other"
        d = adv_by_worker.setdefault(a.worker_id, {k: 0.0 for k in ADV_TYPES})
        d["_ids"] = d.get("_ids", [])
        d[t] += float(a.amount or 0)
        d["_ids"].append(a.id)
    lines = []
    for wid, x in agg.items():
        w = workers.get(wid)
        if not w:
            continue
        days = x["P"] + x["H"] * 0.5
        if not days and not x["ot"] and not x["A"]:
            continue
        wage = float(w.wage or 0)
        basic = _r2(days * wage)
        otr = _w_ot(w)
        ot_amt = _r2(x["ot"] * otr)
        gross = _r2(basic + ot_amt)
        ded = adv_by_worker.get(wid, {k: 0.0 for k in ADV_TYPES})
        pf = _r2(basic * float(pf_pct or 0) / 100) if w.pf else 0
        esi = _r2(gross * float(esi_pct or 0) / 100) if w.esi else 0
        dtot = _r2(sum(ded.get(k, 0) for k in ADV_TYPES) + pf + esi)
        lines.append({
            "worker_id": wid, "code": w.code or "", "name": w.name or "",
            "trade": w.trade or "", "skill": w.skill or "",
            "team": gangs.get(w.gang_id, ""), "pay_to": w.pay_to or "self",
            "pay_ref": w.pay_ref or "", "wage": wage,
            "P": x["P"], "H": x["H"], "A": x["A"], "days": _r3(days),
            "ot": _r3(x["ot"]), "ot_rate": otr,
            "basic": basic, "ot_amt": ot_amt, "gross": gross,
            "advance": _r2(ded.get("advance", 0)), "mess": _r2(ded.get("mess", 0)),
            "tools": _r2(ded.get("tools", 0)), "fine": _r2(ded.get("fine", 0)),
            "other": _r2(ded.get("other", 0)), "pf": pf, "esi": esi,
            "deductions": dtot, "net": _r2(gross - dtot),
            "marks": x["days"]})
    lines.sort(key=lambda l: ((l["team"] or "zzz").lower(), (l["name"] or "").lower()))
    t = {k: 0.0 for k in ("workers", "mandays", "ot", "basic", "ot_amt", "gross",
                          "advance", "mess", "tools", "fine", "other", "pf", "esi",
                          "deductions", "net")}
    t["workers"] = len(lines)
    for l in lines:
        t["mandays"] += l["days"]; t["ot"] += l["ot"]; t["basic"] += l["basic"]
        t["ot_amt"] += l["ot_amt"]; t["gross"] += l["gross"]
        t["advance"] += l["advance"]; t["mess"] += l["mess"]; t["tools"] += l["tools"]
        t["fine"] += l["fine"]; t["other"] += l["other"]; t["pf"] += l["pf"]
        t["esi"] += l["esi"]; t["deductions"] += l["deductions"]; t["net"] += l["net"]
    for k in t:
        t[k] = _r2(t[k])
    t["mandays"] = _r3(t["mandays"]); t["ot"] = _r3(t["ot"]); t["workers"] = len(lines)
    return {"lines": lines, "totals": t,
            "week_start": ws.isoformat(), "week_end": we.isoformat()}


@router.get("/api/sites/{sid}/payrun")
def api_payrun(sid: int, week_start: str | None = None,
               user: Employee = Depends(get_current_user),
               db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    site = _site_or_404(db, sid)
    ws = _week_start(_parse_date(week_start), _site_dow(site))
    run = db.query(PWPayRun).filter(
        PWPayRun.site_id == sid, PWPayRun.week_start == ws).first()
    import json as _json
    if run and run.status == "paid" and run.lines_json:
        # locked snapshot
        data = {"lines": _json.loads(run.lines_json),
                "totals": _json.loads(run.totals_json or "{}"),
                "week_start": ws.isoformat(), "week_end": _week_end(ws).isoformat()}
    else:
        data = _compute_run(db, sid, ws, site.pf_pct, site.esi_pct)
    data["status"] = (run.status if run else "draft")
    data["paid_date"] = (run.paid_date.isoformat() if (run and run.paid_date) else "")
    return {"run": data, "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/payrun/mark-paid")
async def api_payrun_mark_paid(sid: int, request: Request,
                               user: Employee = Depends(get_current_user),
                               db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    body = await request.json()
    site = _site_or_404(db, sid)
    ws = _week_start(_parse_date(body.get("week_start")), _site_dow(site))
    we = _week_end(ws)
    data = _compute_run(db, sid, ws, site.pf_pct, site.esi_pct)
    if not data["lines"]:
        raise HTTPException(status_code=400, detail="No attendance in this week")
    import json as _json
    run = db.query(PWPayRun).filter(
        PWPayRun.site_id == sid, PWPayRun.week_start == ws).first()
    if not run:
        run = PWPayRun(site_id=sid, week_start=ws, week_end=we)
        db.add(run)
    if run.status == "paid":
        raise HTTPException(status_code=400, detail="This week is already marked paid")
    run.week_end = we
    run.status = "paid"
    run.pf_pct = site.pf_pct if site.pf_pct is not None else DEFAULT_PF_PCT
    run.esi_pct = site.esi_pct if site.esi_pct is not None else DEFAULT_ESI_PCT
    run.totals_json = _json.dumps(data["totals"])
    run.lines_json = _json.dumps(data["lines"])
    run.paid_date = _date.today()
    db.flush()
    # lock attendance in the week
    db.query(PWAttendance).filter(
        PWAttendance.site_id == sid, PWAttendance.mdate >= ws,
        PWAttendance.mdate <= we).update({PWAttendance.locked: True})
    # close the open advances up to week end
    db.query(PWAdvance).filter(
        PWAdvance.site_id == sid, PWAdvance.pay_id == None,  # noqa: E711
        PWAdvance.adate <= we).update({PWAdvance.pay_id: run.id})
    db.commit()
    return {"ok": True, "net": data["totals"]["net"]}


@router.get("/api/sites/{sid}/payruns")
def api_payruns_list(sid: int, user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    import json as _json
    rows = db.query(PWPayRun).filter(
        PWPayRun.site_id == sid, PWPayRun.status == "paid").order_by(
        PWPayRun.week_start.desc()).limit(60).all()
    out = []
    for r in rows:
        tot = _json.loads(r.totals_json or "{}")
        out.append({"id": r.id, "week_start": r.week_start.isoformat(),
                    "week_end": r.week_end.isoformat(),
                    "paid_date": r.paid_date.isoformat() if r.paid_date else "",
                    "workers": tot.get("workers", 0), "net": tot.get("net", 0)})
    return {"payruns": out}


# ==================================================================== #
#  SETUP / CONFIG — firm, trades, machines, statutory, rates           #
# ==================================================================== #

TRADES_DEFAULT = ["Mason", "Bar bender", "Carpenter", "Fitter", "Welder", "Rigger",
                  "Painter", "Plumber", "Electrician", "Operator", "Driver", "Helper",
                  "Supervisor", "Safety steward"]
MACHINES_DEFAULT = ["JCB / Backhoe", "Excavator", "Hydra crane", "Mobile crane",
                    "Transit mixer", "Concrete pump", "Needle vibrator",
                    "Plate compactor", "Roller", "Boom lift / Manlift",
                    "Welding machine", "DG set", "Tractor / Tipper"]


def _get_config(db: Session) -> PWConfig:
    c = db.query(PWConfig).filter(PWConfig.id == 1).first()
    if not c:
        c = PWConfig(id=1, trades="\n".join(TRADES_DEFAULT),
                     machines="\n".join(MACHINES_DEFAULT), pf_pct=12, esi_pct=0.75)
        db.add(c)
        db.commit()
    return c


def _lines(text, fallback):
    if not text:
        return list(fallback)
    out = [x.strip() for x in str(text).splitlines() if x.strip()]
    return out or list(fallback)


def _cfg_trades(db):
    return _lines(_get_config(db).trades, TRADES_DEFAULT)


def _cfg_machines(db):
    return _lines(_get_config(db).machines, MACHINES_DEFAULT)


def _parse_rates(txt):
    import json as _json
    try:
        r = _json.loads(txt) if txt else {}
    except Exception:
        r = {}
    r.setdefault("trades", {})
    r.setdefault("machines", {})
    r.setdefault("ot_rate", 0)
    r.setdefault("ot_bill", 0)
    return r


def _default_rates(db):
    return _parse_rates(_get_config(db).rates_json)


def _site_rates(db, s: PWSite):
    """Effective rates for a site: its own if own_rates, else module default."""
    if s and s.own_rates and s.rates_json:
        return _parse_rates(s.rates_json)
    return _default_rates(db)


def _config_json(db) -> dict:
    c = _get_config(db)
    return {"company_name": c.company_name or "", "company_address": c.company_address or "",
            "gstin": c.gstin or "", "pan": c.pan or "",
            "trades": _cfg_trades(db), "machines": _cfg_machines(db),
            "pf_pct": (c.pf_pct if c.pf_pct is not None else 12),
            "esi_pct": (c.esi_pct if c.esi_pct is not None else 0.75),
            "rates": _default_rates(db),
            "show_peb": bool(c.show_peb)}


@router.get("/api/config")
def api_config(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    return {"config": _config_json(db), "can_edit": _can_edit(db, user)}


@router.post("/api/config")
async def api_config_save(request: Request, user: Employee = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    c = _get_config(db)
    section = b.get("section") or "company"
    import json as _json
    if section == "company":
        c.company_name = (b.get("company_name") or "").strip()
        c.company_address = (b.get("company_address") or "").strip()
        c.gstin = (b.get("gstin") or "").strip()
        c.pan = (b.get("pan") or "").strip()
    elif section == "lists":
        tr = b.get("trades")
        mc = b.get("machines")
        if isinstance(tr, list):
            tr = "\n".join(str(x).strip() for x in tr if str(x).strip())
        if isinstance(mc, list):
            mc = "\n".join(str(x).strip() for x in mc if str(x).strip())
        c.trades = tr or ""
        c.machines = mc or ""
    elif section == "statutory":
        c.pf_pct = _num(b.get("pf_pct"), 12)
        c.esi_pct = _num(b.get("esi_pct"), 0.75)
    elif section == "rates":
        c.rates_json = _json.dumps(_clean_rates(b.get("rates") or {}))
    elif section == "modules":
        c.show_peb = bool(b.get("show_peb"))
    else:
        raise HTTPException(status_code=400, detail="Unknown section")
    db.commit()
    return {"ok": True}


def _clean_rates(r: dict) -> dict:
    out = {"trades": {}, "machines": {},
           "ot_rate": _num((r or {}).get("ot_rate"), 0),
           "ot_bill": _num((r or {}).get("ot_bill"), 0)}
    for t, v in ((r or {}).get("trades") or {}).items():
        pay = _num((v or {}).get("pay"), 0)
        bill = _num((v or {}).get("bill"), 0)
        if pay or bill:
            out["trades"][t] = {"pay": pay, "bill": bill}
    for m, v in ((r or {}).get("machines") or {}).items():
        cost = _num((v or {}).get("cost"), 0)
        bill = _num((v or {}).get("bill"), 0)
        if cost or bill:
            out["machines"][m] = {"cost": cost, "bill": bill}
    return out


@router.get("/api/sites/{sid}/rates")
def api_site_rates(sid: int, user: Employee = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    s = _site_or_404(db, sid)
    return {"own_rates": bool(s.own_rates), "rates": _site_rates(db, s),
            "default_rates": _default_rates(db),
            "trades": _cfg_trades(db), "machines": _cfg_machines(db),
            "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/rates")
async def api_site_rates_save(sid: int, request: Request,
                              user: Employee = Depends(get_current_user),
                              db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    s = _site_or_404(db, sid)
    b = await request.json()
    import json as _json
    s.own_rates = bool(b.get("own_rates"))
    if s.own_rates:
        s.rates_json = _json.dumps(_clean_rates(b.get("rates") or {}))
    db.commit()
    return {"ok": True}


# ==================================================================== #
#  MOBILISATION — before-the-site-starts checklist                      #
# ==================================================================== #

CHK_CATS = ["Bank guarantees & insurance", "Statutory & labour",
            "Client submittals & passes", "Site setup & free issue",
            "Technical & quality", "Commercial to clarify"]
CHK_STATES = [["pending", "To do"], ["doing", "In progress"],
              ["done", "Done"], ["na", "Not applicable"]]

# [category, title, detail, critical]
STD_CHECKLIST = [
    ["Bank guarantees & insurance", "Advance bank guarantee (ABG)", "In the client's standard format, for the advance amount and valid beyond the advance recovery period. The advance cannot be drawn without it.", True],
    ["Bank guarantees & insurance", "Performance bank guarantee", "Confirm whether one is required, for what value and till what date.", True],
    ["Bank guarantees & insurance", "Workmen's compensation / Group personal accident cover", "Every worker on site, including sub-contractor labour.", True],
    ["Bank guarantees & insurance", "Contractor's plant & machinery insurance", "All owned and hired machinery deployed at site.", False],
    ["Bank guarantees & insurance", "Comprehensive general liability insurance", "Third-party injury and property damage.", False],
    ["Bank guarantees & insurance", "Vehicle insurance", "Every vehicle entering the plant.", False],
    ["Bank guarantees & insurance", "Professional indemnity insurance", "Where the contract calls for it.", False],
    ["Statutory & labour", "Labour licence under CLRA", "Needed where 20 or more contract workers are deployed. Apply with the client's Form V.", True],
    ["Statutory & labour", "EPF and ESI registration and monthly compliance", "Codes, monthly challans and the worker-wise record.", True],
    ["Statutory & labour", "BOCW registration / cess position", "Confirm in writing who pays the cess and who registers the establishment.", False],
    ["Statutory & labour", "GST registration in the state of supply", "Place of supply for works contract is where the property is situated.", True],
    ["Statutory & labour", "Lower TDS deduction certificate", "If you hold one, give it before the first payment - it cannot be applied retrospectively.", False],
    ["Client submittals & passes", "Police verification of all personnel", "Antecedent, character and conduct, with the reports copied to the client.", True],
    ["Client submittals & passes", "ID and residence proof for every worker", "For gate passes. Collect before mobilising, not after.", True],
    ["Client submittals & passes", "Gate passes for men, vehicles and machinery", "Apply with the full list; allow time for issue.", True],
    ["Client submittals & passes", "Safety induction and PPE for all personnel", "No one enters without it.", True],
    ["Client submittals & passes", "Appoint the site representative in writing", "The contract requires a named representative to supervise the works.", False],
    ["Client submittals & passes", "Agree the progress report and attendance formats", "Daily attendance and the periodic progress report the client expects.", False],
    ["Site setup & free issue", "Space allocation from the client", "Site office, store, laboratory, stacking yard, shuttering yard, rebar yard - get it marked on a plan.", False],
    ["Site setup & free issue", "Water and power connection point", "Confirm the single point and make the onward arrangement.", False],
    ["Site setup & free issue", "Barricading and safety signage plan", "Open pits, excavation edges and the working area.", False],
    ["Technical & quality", "IFC drawings received", "Measurement is paid against IFC drawings only. Nothing starts without them.", True],
    ["Technical & quality", "Joint measurement of existing works before starting", "Record demolition and existing material quantities jointly - it cannot be done afterwards.", True],
    ["Technical & quality", "Concrete mix design approved", "Every grade in the BOQ, approved by the Engineer-in-charge before casting.", True],
    ["Technical & quality", "NABL lab identified and material MTCs", "Cement, sand, aggregate, steel. Approved makes only.", False],
    ["Technical & quality", "Royalty papers for supplied material", "Rubble, sand and fill material where the contract requires them.", False],
    ["Commercial to clarify", "Extra item rate basis agreed in writing", "Settle the formula before the first extra item arises, not after.", False],
    ["Commercial to clarify", "Invoice submission route confirmed", "Portal, invoice numbering, markings and the backup documents each invoice needs.", False],
]


def _chk_json(c: PWChk) -> dict:
    return {"id": c.id, "sr": c.sr or 0, "title": c.title or "", "detail": c.detail or "",
            "category": c.category or "Other", "owner": c.owner or "",
            "due": c.due.isoformat() if c.due else "", "ref": c.ref or "",
            "critical": bool(c.critical), "status": c.status or "pending"}


def _chk_sorted(rows):
    def key(c):
        cat = c.category or "Other"
        ci = CHK_CATS.index(cat) if cat in CHK_CATS else 99
        return (ci, c.sr or 0)
    return sorted(rows, key=key)


@router.get("/api/sites/{sid}/chk")
def api_chk(sid: int, user: Employee = Depends(get_current_user),
            db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    rows = _chk_sorted(db.query(PWChk).filter(PWChk.site_id == sid).all())
    open_n = sum(1 for c in rows if c.status not in ("done", "na"))
    crit = sum(1 for c in rows if c.status not in ("done", "na") and c.critical)
    done = sum(1 for c in rows if c.status in ("done", "na"))
    return {"items": [_chk_json(c) for c in rows], "cats": CHK_CATS, "states": CHK_STATES,
            "open": open_n, "critical": crit, "done": done, "total": len(rows),
            "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/chk")
async def api_chk_save(sid: int, request: Request,
                       user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    title = (b.get("title") or "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="Item is required")
    cid = b.get("id")
    c = db.query(PWChk).filter(PWChk.id == cid, PWChk.site_id == sid).first() if cid else None
    if not c:
        c = PWChk(site_id=sid)
        db.add(c)
    c.title = title[:200]
    c.detail = (b.get("detail") or "").strip()
    cat = b.get("category") or "Other"
    c.category = cat if cat in CHK_CATS else "Other"
    c.owner = (b.get("owner") or "").strip()
    c.due = _pdate_opt(b.get("due"))
    c.ref = (b.get("ref") or "").strip()
    c.critical = bool(b.get("critical"))
    st = b.get("status") or "pending"
    c.status = st if st in ("pending", "doing", "done", "na") else "pending"
    try:
        c.sr = int(b.get("sr"))
    except (TypeError, ValueError):
        if c.sr is None:
            c.sr = (db.query(PWChk).filter(PWChk.site_id == sid).count() + 1) * 10
    db.commit()
    return {"ok": True, "id": c.id}


@router.post("/api/sites/{sid}/chk/{cid}/status")
async def api_chk_status(sid: int, cid: int, request: Request,
                         user: Employee = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    st = b.get("status")
    if st not in ("pending", "doing", "done", "na"):
        raise HTTPException(status_code=400, detail="Bad status")
    c = db.query(PWChk).filter(PWChk.id == cid, PWChk.site_id == sid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Not found")
    c.status = st
    db.commit()
    return {"ok": True}


@router.delete("/api/chk/{cid}")
def api_chk_delete(cid: int, user: Employee = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    c = db.query(PWChk).filter(PWChk.id == cid).first()
    if not c:
        raise HTTPException(status_code=404, detail="Not found")
    db.delete(c)
    db.commit()
    return {"ok": True}


@router.post("/api/sites/{sid}/chk/standard")
def api_chk_standard(sid: int, user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    have = {(c.title or "").strip().lower()
            for c in db.query(PWChk).filter(PWChk.site_id == sid).all()}
    n = 0
    sr = (db.query(PWChk).filter(PWChk.site_id == sid).count() + 1) * 10
    for cat, title, detail, critical in STD_CHECKLIST:
        if title.strip().lower() in have:
            continue
        db.add(PWChk(site_id=sid, sr=sr, title=title, detail=detail, category=cat,
                     critical=critical, status="pending"))
        sr += 10
        n += 1
    db.commit()
    return {"ok": True, "added": n}


# ==================================================================== #
#  DAILY REPORT (DPR)                                                   #
# ==================================================================== #

WEATHER_OPTS = ["Clear", "Cloudy", "Light rain", "Heavy rain", "Very hot", "Windy"]


def _jload(txt, default):
    import json as _json
    try:
        v = _json.loads(txt) if txt else default
        return v if v is not None else default
    except Exception:
        return default


def _rates_set(rates) -> bool:
    for v in (rates.get("trades") or {}).values():
        if _num(v.get("pay"), 0) or _num(v.get("bill"), 0):
            return True
    return False


def _dpr_json(d: PWDpr) -> dict:
    return {"id": d.id, "date": d.ddate.isoformat(),
            "labour": _jload(d.labour_json, {}),
            "ot_total": d.ot_total or 0,
            "machines": _jload(d.machines_json, []),
            "activities": _jload(d.activities_json, []),
            "materials": _jload(d.materials_json, []),
            "night": d.night or 0, "hours": d.shift_hours or "",
            "weather": d.weather or "", "visitors": d.visitors or "",
            "remarks": d.remarks or "", "hindrance": d.hindrance or "",
            "safety": d.safety or ""}


@router.get("/api/sites/{sid}/dpr")
def api_dpr(sid: int, date: str | None = None,
            user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    s = _site_or_404(db, sid)
    d = _parse_date(date)
    rec = db.query(PWDpr).filter(PWDpr.site_id == sid, PWDpr.ddate == d).first()
    boq = [{"id": b.id, "label": ((b.code + " · ") if b.code else "") + (b.description or "")[:70],
            "rate": b.rate or 0, "unit": b.unit or ""}
           for b in db.query(PWBoqItem).filter(PWBoqItem.site_id == sid).order_by(
               PWBoqItem.sort_order, PWBoqItem.id).all()]
    rates = _site_rates(db, s)
    return {"date": d.isoformat(), "saved": bool(rec), "locked": False,
            "dpr": _dpr_json(rec) if rec else {
                "labour": {}, "ot_total": 0, "machines": [], "activities": [],
                "materials": [], "night": 0, "hours": "8", "weather": "", "visitors": "",
                "remarks": "", "hindrance": "", "safety": ""},
            "trades": _cfg_trades(db), "machines": _cfg_machines(db),
            "boq": boq, "rates": rates, "rates_set": _rates_set(rates),
            "weather_opts": WEATHER_OPTS, "can_edit": _can_edit(db, user)}


@router.post("/api/sites/{sid}/dpr")
async def api_dpr_save(sid: int, request: Request,
                       user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    _site_or_404(db, sid)
    b = await request.json()
    d = _parse_date(b.get("date"))
    import json as _json
    rec = db.query(PWDpr).filter(PWDpr.site_id == sid, PWDpr.ddate == d).first()
    if not rec:
        rec = PWDpr(site_id=sid, ddate=d)
        db.add(rec)
    # labour: keep only positive counts
    labour = {}
    for k, v in (b.get("labour") or {}).items():
        n = _num(v, 0)
        if n:
            labour[k] = n
    machines = []
    for m in (b.get("machines") or []):
        hrs = _num(m.get("hours"), 0)
        if hrs and m.get("name"):
            machines.append({"name": m.get("name"), "hours": hrs})
    acts = []
    for a in (b.get("activities") or []):
        if a.get("boq_item_id") or (a.get("desc") or "").strip() or _num(a.get("qty"), 0):
            acts.append({"boq_item_id": (int(a["boq_item_id"]) if a.get("boq_item_id") else None),
                         "desc": (a.get("desc") or "").strip(), "qty": _num(a.get("qty"), 0),
                         "unit": (a.get("unit") or "").strip(), "location": (a.get("location") or "").strip()})
    mats = []
    for m in (b.get("materials") or []):
        if (m.get("item") or "").strip() or _num(m.get("qty"), 0):
            mats.append({"item": (m.get("item") or "").strip(), "qty": _num(m.get("qty"), 0),
                         "unit": (m.get("unit") or "").strip(), "challan": (m.get("challan") or "").strip(),
                         "supplier": (m.get("supplier") or "").strip()})
    rec.labour_json = _json.dumps(labour)
    rec.ot_total = _num(b.get("ot_total"), 0)
    rec.machines_json = _json.dumps(machines)
    rec.activities_json = _json.dumps(acts)
    rec.materials_json = _json.dumps(mats)
    rec.night = _num(b.get("night"), 0)
    rec.shift_hours = (b.get("hours") or "").strip()
    rec.weather = (b.get("weather") or "").strip()
    rec.visitors = (b.get("visitors") or "").strip()
    rec.remarks = (b.get("remarks") or "").strip()
    rec.hindrance = (b.get("hindrance") or "").strip()
    rec.safety = (b.get("safety") or "").strip()
    db.commit()
    return {"ok": True, "id": rec.id}


@router.delete("/api/sites/{sid}/dpr")
def api_dpr_delete(sid: int, date: str | None = None,
                   user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    d = _parse_date(date)
    rec = db.query(PWDpr).filter(PWDpr.site_id == sid, PWDpr.ddate == d).first()
    if rec:
        db.delete(rec)
        db.commit()
    return {"ok": True}


# ==================================================================== #
#  SITE BOARD (dashboard) · LABOUR REGISTER · ALL SITES                 #
# ==================================================================== #

def _month_start(d):
    return d.replace(day=1)


def _dpr_labour_totals(db, sid, d_from, d_to):
    """Mandays by trade + totals from DPRs in [from, to]."""
    rows = db.query(PWDpr).filter(PWDpr.site_id == sid, PWDpr.ddate >= d_from,
                                  PWDpr.ddate <= d_to).all()
    by_trade, total, ot, days = {}, 0.0, 0.0, 0
    per_day = []
    for r in rows:
        days += 1
        lab = _jload(r.labour_json, {})
        day_tot = 0
        for k, v in lab.items():
            n = _num(v, 0)
            if n:
                by_trade[k] = by_trade.get(k, 0) + n
                total += n
                day_tot += n
        ot += float(r.ot_total or 0)
        per_day.append({"date": r.ddate.isoformat(), "labour": lab, "total": day_tot,
                        "ot": r.ot_total or 0, "remarks": r.remarks or ""})
    per_day.sort(key=lambda x: x["date"])
    return {"by_trade": by_trade, "total": _r3(total), "ot": _r3(ot),
            "days": days, "per_day": per_day}


@router.get("/api/sites/{sid}/board")
def api_board(sid: int, user: Employee = Depends(get_current_user),
              db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    s = _site_or_404(db, sid)
    today = _date.today()
    boq = db.query(PWBoqItem).filter(PWBoqItem.site_id == sid).all()
    rate = {b.id: (b.rate or 0) for b in boq}
    contract_value = sum((b.qty or 0) * (b.rate or 0) for b in boq)
    signed = _signed_measured_by_item(db, sid)
    billed = _billed_by_item(db, sid)
    done_value = sum(q * rate.get(i, 0) for i, q in signed.items())
    # billed gross = sum of approved bill line amounts
    billed_value = 0.0
    received_value = 0.0
    bills = db.query(PWBill).filter(PWBill.site_id == sid).all()
    n_bills = 0
    for b in bills:
        if b.status == "approved":
            n_bills += 1
            lines = db.query(PWBillLine).filter(PWBillLine.bill_id == b.id).all()
            billed_value += sum((l.amount or 0) for l in lines)
        received_value += (b.received or 0)
    # measured, not billed
    unbilled_value = 0.0
    for i, q in signed.items():
        bal = q - billed.get(i, 0)
        if bal > 0:
            unbilled_value += bal * rate.get(i, 0)
    # labour
    dtoday = db.query(PWDpr).filter(PWDpr.site_id == sid, PWDpr.ddate == today).first()
    labour_today = None
    if dtoday:
        labour_today = sum(_num(v, 0) for v in _jload(dtoday.labour_json, {}).values())
    lt = _dpr_labour_totals(db, sid, _month_start(today), today)
    # mobilisation
    chk = db.query(PWChk).filter(PWChk.site_id == sid).all()
    mob_open = sum(1 for c in chk if c.status not in ("done", "na"))
    mob_crit = sum(1 for c in chk if c.status not in ("done", "na") and c.critical)
    # pending JMR (draft)
    pend_jmr = db.query(PWJmr).filter(PWJmr.site_id == sid, PWJmr.status == "draft").count()
    # item-wise progress (top 14 by value)
    items = []
    for b in boq:
        d = signed.get(b.id, 0)
        val = (b.qty or 0) * (b.rate or 0)
        items.append({"code": b.code or "", "desc": b.description or "", "unit": b.unit or "",
                      "qty": b.qty or 0, "done": d,
                      "pct": (d / b.qty * 100) if b.qty else 0,
                      "balance_value": ((b.qty or 0) - d) * (b.rate or 0), "val": val})
    items.sort(key=lambda x: x["val"], reverse=True)
    # recent dprs
    recent = []
    for r in db.query(PWDpr).filter(PWDpr.site_id == sid).order_by(PWDpr.ddate.desc()).limit(7).all():
        acts = _jload(r.activities_json, [])
        lab = _jload(r.labour_json, {})
        recent.append({"date": r.ddate.isoformat(),
                       "labour": sum(_num(v, 0) for v in lab.values()),
                       "ot": r.ot_total or 0, "weather": r.weather or "",
                       "work": "; ".join((a.get("desc") or "work") + " " + str(a.get("qty") or "")
                                         for a in acts) or (r.remarks or "")})
    pct = (done_value / contract_value * 100) if contract_value else 0
    days_elapsed = (today - s.start_date).days if s.start_date else None
    return {
        "contract_value": _r2(contract_value), "done_value": _r2(done_value),
        "pct": round(pct, 1), "billed_value": _r2(billed_value), "n_bills": n_bills,
        "received_value": _r2(received_value), "outstanding": _r2(billed_value - received_value),
        "unbilled_value": _r2(unbilled_value),
        "unbilled_count": sum(1 for i, q in signed.items() if q - billed.get(i, 0) > 0),
        "labour_today": labour_today, "mandays_month": lt["total"], "days_month": lt["days"],
        "wo_no": s.wo_no or "", "days_elapsed": days_elapsed,
        "end_date": s.end_date.isoformat() if s.end_date else "",
        "has_dpr_today": bool(dtoday), "mob_open": mob_open, "mob_critical": mob_crit,
        "pending_jmr": pend_jmr, "today": today.isoformat(),
        "items": items[:14], "items_total": len(items), "recent": recent,
    }


@router.get("/api/sites/{sid}/labour-register")
def api_labour_register(sid: int, start: str | None = None, end: str | None = None,
                        user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    s = _site_or_404(db, sid)
    today = _date.today()
    d_from = _pdate_opt(start) or _month_start(today)
    d_to = _pdate_opt(end) or today
    lt = _dpr_labour_totals(db, sid, d_from, d_to)
    rates = _site_rates(db, s)
    rates_set = _rates_set(rates)
    # wage/hire register
    reg = []
    pay_total = bill_total = 0.0
    if rates_set:
        for t, md in sorted(lt["by_trade"].items(), key=lambda kv: -kv[1]):
            pr = _num((rates["trades"].get(t) or {}).get("pay"), 0)
            br = _num((rates["trades"].get(t) or {}).get("bill"), 0)
            pay_total += md * pr
            bill_total += md * br
            reg.append({"trade": t, "mandays": md, "pay_rate": pr, "payable": _r2(md * pr),
                        "bill_rate": br, "billable": _r2(md * br)})
    # period cost/value totals (sum of day figures)
    labour_pay = machine_cost = daywork_val = measured_val = 0.0
    boq_rate = {b.id: (b.rate or 0) for b in db.query(PWBoqItem).filter(PWBoqItem.site_id == sid).all()}
    for r in db.query(PWDpr).filter(PWDpr.site_id == sid, PWDpr.ddate >= d_from,
                                    PWDpr.ddate <= d_to).all():
        lab = _jload(r.labour_json, {})
        for t, v in lab.items():
            n = _num(v, 0)
            labour_pay += n * _num((rates["trades"].get(t) or {}).get("pay"), 0)
            daywork_val += n * _num((rates["trades"].get(t) or {}).get("bill"), 0)
        labour_pay += float(r.ot_total or 0) * _num(rates.get("ot_rate"), 0)
        daywork_val += float(r.ot_total or 0) * _num(rates.get("ot_bill"), 0)
        for m in _jload(r.machines_json, []):
            h = _num(m.get("hours"), 0)
            machine_cost += h * _num((rates["machines"].get(m.get("name")) or {}).get("cost"), 0)
            daywork_val += h * _num((rates["machines"].get(m.get("name")) or {}).get("bill"), 0)
        for a in _jload(r.activities_json, []):
            if a.get("boq_item_id"):
                measured_val += _num(a.get("qty"), 0) * boq_rate.get(a["boq_item_id"], 0)
    work_value = max(daywork_val, measured_val)
    return {
        "start": d_from.isoformat(), "end": d_to.isoformat(),
        "by_trade": lt["by_trade"], "total": lt["total"], "ot": lt["ot"], "days": lt["days"],
        "per_day": lt["per_day"], "trades": _cfg_trades(db),
        "rates_set": rates_set, "register": reg,
        "pay_total": _r2(pay_total), "bill_total": _r2(bill_total),
        "labour_pay": _r2(labour_pay), "machine_cost": _r2(machine_cost),
        "total_cost": _r2(labour_pay + machine_cost),
        "daywork_val": _r2(daywork_val), "measured_val": _r2(measured_val),
        "work_value": _r2(work_value), "margin": _r2(work_value - labour_pay - machine_cost),
        "ot_rate": _num(rates.get("ot_rate"), 0), "ot_bill": _num(rates.get("ot_bill"), 0),
        "can_edit": _can_edit(db, user),
    }


@router.get("/api/all-sites")
def api_all_sites(date: str | None = None, user: Employee = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    d = _parse_date(date)
    sites = db.query(PWSite).filter(PWSite.status != "closed").order_by(PWSite.name).all()
    rows = []
    T = {"roll": 0, "present": 0.0, "absent": 0, "ot": 0.0, "cost": 0.0, "net": 0.0}
    for s in sites:
        workers = {w.id: w for w in db.query(PWWorker).filter(
            PWWorker.site_id == s.id, PWWorker.active == True).all()}  # noqa: E712
        roll = len(workers)
        atts = db.query(PWAttendance).filter(PWAttendance.site_id == s.id,
                                             PWAttendance.mdate == d).all()
        present = absent = 0.0
        ot = cost = 0.0
        for a in atts:
            f = _day_factor(a.status)
            present += f
            if a.status == "A":
                absent += 1
            ot += float(a.ot_hours or 0)
            w = workers.get(a.worker_id)
            if w:
                cost += f * float(w.wage or 0) + float(a.ot_hours or 0) * _w_ot(w)
        ws = _week_start(d, _site_dow(s))
        run = _compute_run(db, s.id, ws, s.pf_pct, s.esi_pct)
        tot = run["totals"]
        rows.append({"id": s.id, "name": s.name, "roll": roll, "marked": bool(atts),
                     "present": _r3(present), "absent": int(absent), "ot": _r3(ot),
                     "cost": _r2(cost), "week_net": tot["net"], "week_workers": tot["workers"],
                     "week_mandays": tot["mandays"]})
        T["roll"] += roll; T["present"] += present; T["absent"] += absent
        T["ot"] += ot; T["cost"] += cost; T["net"] += tot["net"]
    for k in ("present", "ot", "cost", "net"):
        T[k] = _r2(T[k]) if k != "present" else _r3(T[k])
    we = _week_end(_week_start(d, 5))
    return {"date": d.isoformat(), "rows": rows, "totals": T,
            "week_start": _week_start(d, 5).isoformat(), "week_end": we.isoformat()}


# ==================================================================== #
#  CONTRACTOR-BILL PAYROLL — vendors, weekly bills, payment run         #
#  Matches Metfraa's real site process (mandays+OT+machine / measured   #
#  work -> weekly bill, 1% TDS -> recommend/approve/balance run).       #
# ==================================================================== #

VENDOR_TYPES = [["labour", "Labour contractor"], ["machinery", "Machinery / hire"],
                ["supplier", "Material supplier"], ["vendor", "Other vendor"]]
BILL_UNITS = ["Nos", "Days", "Hours", "Sqm", "Sqft", "RM", "MT", "Kg", "Cum", "LS"]


def _vendor_json(v: PWVendor, site_ids=None) -> dict:
    return {"id": v.id, "name": v.name or "", "vtype": v.vtype or "labour",
            "erp_no": v.erp_no or "", "gstin": v.gstin or "",
            "tds_pct": (v.tds_pct if v.tds_pct is not None else 1),
            "phone": v.phone or "", "pay_ref": v.pay_ref or "",
            "active": bool(v.active), "notes": v.notes or "",
            "site_ids": sorted(site_ids) if site_ids else []}


@router.get("/api/vendors")
def api_vendors(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    rows = db.query(PWVendor).order_by(PWVendor.active.desc(), PWVendor.name).all()
    # map vendor -> set of assigned site_ids
    sv_map: dict[int, set] = {}
    for sv in db.query(PWSiteVendor).all():
        sv_map.setdefault(sv.vendor_id, set()).add(sv.site_id)
    sites = [{"id": s.id, "name": s.name, "client": s.client or "", "status": s.status or "open"}
             for s in db.query(PWSite).order_by(PWSite.status, PWSite.name).all()]
    return {"vendors": [_vendor_json(v, sv_map.get(v.id)) for v in rows],
            "types": VENDOR_TYPES, "sites": sites,
            "can_edit": _can_edit(db, user)}


@router.post("/api/vendors")
async def api_vendor_save(request: Request, user: Employee = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    name = (b.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Name is required")
    vid = b.get("id")
    v = db.query(PWVendor).filter(PWVendor.id == vid).first() if vid else None
    if not v:
        v = PWVendor()
        db.add(v)
    v.name = name
    vt = b.get("vtype") or "labour"
    v.vtype = vt if vt in [t[0] for t in VENDOR_TYPES] else "labour"
    v.erp_no = (b.get("erp_no") or "").strip()
    v.gstin = (b.get("gstin") or "").strip()
    v.tds_pct = _num(b.get("tds_pct"), 1)
    v.phone = (b.get("phone") or "").strip()
    v.pay_ref = (b.get("pay_ref") or "").strip()
    v.active = bool(b.get("active", True))
    v.notes = (b.get("notes") or "").strip()
    db.flush()  # ensure v.id for a new vendor
    # reconcile site assignments if the caller sent a site_ids list
    if "site_ids" in b and isinstance(b.get("site_ids"), list):
        want = {int(x) for x in b["site_ids"] if x}
        current = {sv.site_id: sv for sv in
                   db.query(PWSiteVendor).filter(PWSiteVendor.vendor_id == v.id).all()}
        # add new links (leave existing ones – they may carry Rates-screen settings)
        for sid in want:
            if sid not in current:
                db.add(PWSiteVendor(site_id=sid, vendor_id=v.id, mode="category", active=True))
        # remove de-selected links and their category rates
        for sid, sv in current.items():
            if sid not in want:
                db.query(PWVendorRate).filter(PWVendorRate.site_id == sid,
                                              PWVendorRate.vendor_id == v.id).delete()
                db.delete(sv)
    db.commit()
    return {"ok": True, "id": v.id}


@router.delete("/api/vendors/{vid}")
def api_vendor_delete(vid: int, user: Employee = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    v = db.query(PWVendor).filter(PWVendor.id == vid).first()
    if not v:
        raise HTTPException(status_code=404, detail="Not found")
    if db.query(PWConBill.id).filter(PWConBill.vendor_id == vid).first():
        v.active = False
        db.commit()
        return {"ok": True, "deactivated": True}
    db.delete(v)
    db.commit()
    return {"ok": True, "deactivated": False}


# ------------------------------------------------------------ bills

def _bill_calc(lines, tds_pct):
    gross = 0.0
    clean = []
    for ln in lines or []:
        qty = _num(ln.get("qty"), 0)
        rate = _num(ln.get("rate"), 0)
        amt = _num(ln.get("amount"), qty * rate) if ln.get("amount") not in (None, "") else qty * rate
        amt = _r2(amt)
        if (ln.get("desc") or "").strip() or qty or amt:
            clean.append({"desc": (ln.get("desc") or "").strip(),
                          "unit": (ln.get("unit") or "").strip(),
                          "qty": qty, "rate": rate, "amount": amt})
            gross += amt
    gross = _r2(gross)
    tds = _r2(gross * float(tds_pct or 0) / 100)
    return clean, gross, tds, _r2(gross - tds)


def _bill_paid(db, bill_id):
    rows = db.query(PWPayApproval.approved).filter(PWPayApproval.bill_id == bill_id).all()
    return _r2(sum(float(r[0] or 0) for r in rows))


def _con_bill_json(db, b: PWConBill, vendors=None, sites=None) -> dict:
    paid = _bill_paid(db, b.id)
    vn = (vendors or {}).get(b.vendor_id)
    sn = (sites or {}).get(b.site_id)
    return {"id": b.id, "site_id": b.site_id, "site": sn or "",
            "vendor_id": b.vendor_id, "vendor": vn or "",
            "module": b.module or "peb",
            "category": b.category or "labour", "bill_no": b.bill_no or "",
            "bill_date": b.bill_date.isoformat() if b.bill_date else "",
            "period_start": b.period_start.isoformat() if b.period_start else "",
            "period_end": b.period_end.isoformat() if b.period_end else "",
            "lines": _jload(b.lines_json, []), "gross": b.gross or 0,
            "tds_pct": (b.tds_pct if b.tds_pct is not None else 1),
            "tds_amount": b.tds_amount or 0, "bill_value": b.bill_value or 0,
            "paid": paid, "balance": _r2((b.bill_value or 0) - paid),
            "remarks": b.remarks or "", "status": b.status or "open"}


@router.get("/api/con-bills")
def api_con_bills(site: int | None = None, status: str | None = None, module: str | None = None,
                  user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    q = db.query(PWConBill)
    if site:
        q = q.filter(PWConBill.site_id == site)
    if module in ("civil", "peb"):
        q = q.filter(PWConBill.module == module)
    rows = q.order_by(PWConBill.period_end.desc().nullslast(), PWConBill.id.desc()).limit(500).all()
    vendors = {v.id: v.name for v in db.query(PWVendor).all()}
    sites = {s.id: s.name for s in db.query(PWSite).all()}
    out = [_con_bill_json(db, b, vendors, sites) for b in rows]
    if status == "open":
        out = [x for x in out if x["balance"] > 0.5]
    return {"bills": out, "can_edit": _can_edit(db, user)}


@router.get("/api/con-bills/{bid}")
def api_con_bill_get(bid: int, user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    b = db.query(PWConBill).filter(PWConBill.id == bid).first()
    if not b:
        raise HTTPException(status_code=404, detail="Not found")
    vendors = {v.id: v.name for v in db.query(PWVendor).all()}
    sites = {s.id: s.name for s in db.query(PWSite).all()}
    data = _con_bill_json(db, b, vendors, sites)
    data["approvals"] = [{"week_date": a.week_date.isoformat(), "approved": a.approved or 0,
                          "recommended": a.recommended or 0, "reason": a.reason or ""}
                         for a in db.query(PWPayApproval).filter(
                             PWPayApproval.bill_id == bid).order_by(PWPayApproval.week_date).all()]
    return {"bill": data}


@router.post("/api/con-bills")
async def api_con_bill_save(request: Request, user: Employee = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    sid = b.get("site_id"); vid = b.get("vendor_id")
    if not sid or not vid:
        raise HTTPException(status_code=400, detail="Site and vendor are required")
    import json as _json
    tds_pct = _num(b.get("tds_pct"), 1)
    lines, gross, tds, value = _bill_calc(b.get("lines"), tds_pct)
    if not lines:
        raise HTTPException(status_code=400, detail="Add at least one line")
    bid = b.get("id")
    rec = db.query(PWConBill).filter(PWConBill.id == bid).first() if bid else None
    if not rec:
        rec = PWConBill()
        db.add(rec)
    rec.site_id = int(sid); rec.vendor_id = int(vid)
    mod = b.get("module")
    if mod in ("civil", "peb"):
        rec.module = mod
    elif not rec.module:
        rec.module = "peb"
    cat = b.get("category") or "labour"
    rec.category = cat if cat in [t[0] for t in VENDOR_TYPES] else "labour"
    rec.bill_no = (b.get("bill_no") or "").strip()
    rec.bill_date = _pdate_opt(b.get("bill_date"))
    rec.period_start = _pdate_opt(b.get("period_start"))
    rec.period_end = _pdate_opt(b.get("period_end"))
    rec.lines_json = _json.dumps(lines)
    rec.gross = gross; rec.tds_pct = tds_pct; rec.tds_amount = tds; rec.bill_value = value
    rec.remarks = (b.get("remarks") or "").strip()
    if b.get("status") in ("open", "closed"):
        rec.status = b.get("status")
    db.commit()
    return {"ok": True, "id": rec.id, "bill_value": value}


@router.delete("/api/con-bills/{bid}")
def api_con_bill_delete(bid: int, user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = db.query(PWConBill).filter(PWConBill.id == bid).first()
    if not b:
        raise HTTPException(status_code=404, detail="Not found")
    if _bill_paid(db, bid) > 0:
        raise HTTPException(status_code=400, detail="This bill has payments against it")
    db.delete(b)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------ weekly payment run

@router.get("/api/pay-run2")
def api_pay_run2(week: str | None = None, site: int | None = None,
                 user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """Weekly payment run: every open bill (balance>0) plus any approval already
    entered for this week, grouped by category."""
    _guard(db, user); _ensure()
    w = _parse_date(week)
    vendors = {v.id: v for v in db.query(PWVendor).all()}
    sites = {s.id: s.name for s in db.query(PWSite).all()}
    q = db.query(PWConBill)
    if site:
        q = q.filter(PWConBill.site_id == site)
    bills = q.all()
    appr = {a.bill_id: a for a in db.query(PWPayApproval).filter(PWPayApproval.week_date == w).all()}
    rows = []
    for b in bills:
        paid = _bill_paid(db, b.id)
        bal = _r2((b.bill_value or 0) - paid)
        a = appr.get(b.id)
        # show if still open, or already has an approval this week
        if bal <= 0.5 and not a:
            continue
        v = vendors.get(b.vendor_id)
        rows.append({"bill_id": b.id, "site": sites.get(b.site_id, ""), "site_id": b.site_id,
                     "vendor": (v.name if v else ""), "category": b.category or "labour",
                     "vtype": (v.vtype if v else "labour"),
                     "bill_no": b.bill_no or "", "bill_value": b.bill_value or 0,
                     "paid": paid, "balance": bal,
                     "recommended": (a.recommended if a else bal),
                     "approved": (a.approved if a else 0),
                     "reason": (a.reason if a else (b.remarks or ""))})
    rows.sort(key=lambda r: (r["category"], r["site"], r["vendor"]))
    tot = {"recommended": _r2(sum(r["recommended"] or 0 for r in rows)),
           "approved": _r2(sum(r["approved"] or 0 for r in rows)),
           "balance": _r2(sum(r["balance"] or 0 for r in rows))}
    return {"week": w.isoformat(), "rows": rows, "totals": tot,
            "can_edit": _can_edit(db, user)}


@router.post("/api/pay-run2")
async def api_pay_run2_save(request: Request, user: Employee = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    w = _parse_date(b.get("week"))
    existing = {a.bill_id: a for a in db.query(PWPayApproval).filter(
        PWPayApproval.week_date == w).all()}
    n = 0
    for r in (b.get("rows") or []):
        bid = r.get("bill_id")
        if not bid:
            continue
        reco = _num(r.get("recommended"), 0)
        appr = _num(r.get("approved"), 0)
        reason = (r.get("reason") or "").strip()
        a = existing.get(int(bid))
        if not appr and not reco and not a:
            continue
        if not a:
            bill = db.query(PWConBill).filter(PWConBill.id == int(bid)).first()
            if not bill:
                continue
            a = PWPayApproval(bill_id=int(bid), site_id=bill.site_id,
                              vendor_id=bill.vendor_id, week_date=w)
            db.add(a)
        a.recommended = reco; a.approved = appr; a.reason = reason
        n += 1
    db.flush()
    # auto-close fully paid bills
    for bill in db.query(PWConBill).filter(PWConBill.status == "open").all():
        if _bill_paid(db, bill.id) >= (bill.bill_value or 0) - 0.5 and (bill.bill_value or 0) > 0:
            bill.status = "closed"
    db.commit()
    return {"ok": True, "saved": n}


@router.get("/api/pay-runs2")
def api_pay_runs2(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """List past weekly runs (distinct week_date) with totals."""
    _guard(db, user); _ensure()
    from collections import defaultdict
    agg = defaultdict(lambda: {"approved": 0.0, "bills": 0})
    for a in db.query(PWPayApproval).all():
        k = a.week_date.isoformat()
        agg[k]["approved"] += float(a.approved or 0)
        if a.approved:
            agg[k]["bills"] += 1
    out = [{"week": k, "approved": _r2(v["approved"]), "bills": v["bills"]}
           for k, v in sorted(agg.items(), reverse=True)]
    return {"runs": out[:60]}


# ==================================================================== #
#  ONE-TIME SEED — December 2026 vendors/bills from the site workbooks  #
#  Idempotent: safe to run more than once (skips what already exists).  #
# ==================================================================== #

import os as _os
import json as _json2

_SEED_PATH = _os.path.join(_os.path.dirname(_os.path.dirname(__file__)), "seed", "pw_dec_seed.json")


def _load_seed():
    # Prefer the embedded module (always bundled by Vercel); fall back to the file.
    try:
        from ..seed_data import PW_DEC_SEED
        return PW_DEC_SEED
    except Exception:
        pass
    try:
        with open(_SEED_PATH, encoding="utf-8") as fh:
            return _json2.load(fh)
    except Exception:
        return None


@router.get("/api/seed/dec")
def api_seed_dec_preview(user: Employee = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    seed = _load_seed()
    if not seed:
        raise HTTPException(status_code=404, detail="Seed file not found")
    have_sites = {s.name.strip().lower() for s in db.query(PWSite).all()}
    have_vendors = {v.name.strip().lower() for v in db.query(PWVendor).all()}
    bw = [b for b in seed["bills"] if b["kind"] == "billwise"]
    lab = [b for b in seed["bills"] if b["kind"] == "labour"]
    return {"source": seed.get("source", ""),
            "sites_total": len(seed["sites"]), "sites_new": sum(1 for s in seed["sites"] if s.strip().lower() not in have_sites),
            "vendors_total": len(seed["vendors"]), "vendors_new": sum(1 for v in seed["vendors"] if v["name"].strip().lower() not in have_vendors),
            "billwise": len(bw), "labour": len(lab),
            "existing_bills": db.query(PWConBill.id).count()}


@router.post("/api/seed/dec")
def api_seed_dec_apply(user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    seed = _load_seed()
    if not seed:
        raise HTTPException(status_code=404, detail="Seed file not found")
    res = {"sites_created": 0, "vendors_created": 0, "bills_created": 0,
           "approvals_created": 0, "skipped_bills": 0}

    # sites
    site_by_name = {s.name.strip().lower(): s for s in db.query(PWSite).all()}
    for nm in seed["sites"]:
        key = nm.strip().lower()
        if key not in site_by_name:
            s = PWSite(name=nm.strip(), status="open")
            db.add(s); db.flush()
            site_by_name[key] = s
            res["sites_created"] += 1

    # vendors
    vend_by_name = {v.name.strip().lower(): v for v in db.query(PWVendor).all()}
    for v in seed["vendors"]:
        key = v["name"].strip().lower()
        if key not in vend_by_name:
            rec = PWVendor(name=v["name"].strip(), vtype=v.get("vtype", "labour"),
                           tds_pct=v.get("tds_pct", 1), active=True)
            db.add(rec); db.flush()
            vend_by_name[key] = rec
            res["vendors_created"] += 1

    # existing bills signature (to stay idempotent)
    existing = set()
    for b in db.query(PWConBill).all():
        existing.add((b.site_id, b.vendor_id, (b.bill_no or "").strip().lower(),
                      b.period_end.isoformat() if b.period_end else "", round(b.bill_value or 0, 2)))

    for b in seed["bills"]:
        site = site_by_name.get(b["site"].strip().lower())
        vend = vend_by_name.get(b["vendor"].strip().lower())
        if not site or not vend:
            res["skipped_bills"] += 1
            continue
        if b["kind"] == "billwise":
            value = round(b.get("value") or 0, 2)
            sig = (site.id, vend.id, (b.get("bill_no") or "").strip().lower(), "", value)
            if sig in existing or value <= 0:
                res["skipped_bills"] += 1
                continue
            lines = [{"desc": "As per bill (TDS already deducted)", "unit": "LS",
                      "qty": 1, "rate": value, "amount": value}]
            rec = PWConBill(site_id=site.id, vendor_id=vend.id, category=vend.vtype,
                            bill_no=(b.get("bill_no") or "").strip()[:80],
                            lines_json=_json2.dumps(lines), gross=value, tds_pct=0,
                            tds_amount=0, bill_value=value,
                            remarks=("[seed] " + (b.get("remarks") or ""))[:400],
                            status="open")
            db.add(rec); db.flush()
            existing.add(sig)
            res["bills_created"] += 1
            paid = round(b.get("paid") or 0, 2)
            if paid > 0:
                db.add(PWPayApproval(bill_id=rec.id, site_id=site.id, vendor_id=vend.id,
                                     week_date=_date(2026, 11, 30), recommended=paid,
                                     approved=paid, reason="[seed] paid till 30-Nov-2026"))
                res["approvals_created"] += 1
                if paid >= value - 0.5:
                    rec.status = "closed"
        else:  # labour weekly
            value = round(b.get("value") or 0, 2)
            pe = _parse_date(b.get("period_end"))
            sig = (site.id, vend.id, "", pe.isoformat(), value)
            if sig in existing or value <= 0:
                res["skipped_bills"] += 1
                continue
            lines = [{"desc": ("Labour — " + (b.get("remarks") or "weekly"))[:120],
                      "unit": "LS", "qty": 1, "rate": value, "amount": value}]
            rec = PWConBill(site_id=site.id, vendor_id=vend.id, category="labour",
                            period_end=pe,
                            lines_json=_json2.dumps(lines), gross=value, tds_pct=0,
                            tds_amount=0, bill_value=value,
                            remarks=("[seed] " + (b.get("remarks") or ""))[:400],
                            status="open")
            db.add(rec); db.flush()
            existing.add(sig)
            res["bills_created"] += 1
            appr = round(b.get("approved") or 0, 2)
            if appr > 0:
                db.add(PWPayApproval(bill_id=rec.id, site_id=site.id, vendor_id=vend.id,
                                     week_date=pe, recommended=value, approved=appr,
                                     reason="[seed]"))
                res["approvals_created"] += 1
                if appr >= value - 0.5:
                    rec.status = "closed"
    db.commit()
    return {"ok": True, **res}


# ==================================================================== #
#  DAILY MANPOWER LOG (attendance, NMR-style) — head count per day     #
# ==================================================================== #

def _mp_json(m: PWManpower, vendors=None) -> dict:
    return {"id": m.id, "site_id": m.site_id, "vendor_id": m.vendor_id or 0,
            "vendor": (vendors or {}).get(m.vendor_id, "") if m.vendor_id else "",
            "mdate": m.mdate.isoformat(), "manpower": m.manpower or 0,
            "in_time": m.in_time or "", "out_time": m.out_time or "",
            "hrs_per_head": (m.hrs_per_head if m.hrs_per_head is not None else 8),
            "total_hrs": m.total_hrs or 0, "remark": m.remark or ""}


@router.get("/api/manpower")
def api_manpower(site: int | None = None, vendor: int | None = None, month: str | None = None,
                 user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    q = db.query(PWManpower)
    if site:
        q = q.filter(PWManpower.site_id == site)
    if vendor:
        q = q.filter(PWManpower.vendor_id == vendor)
    if month:  # YYYY-MM
        try:
            y, mo = month.split("-")[:2]
            from datetime import timedelta
            start = _date(int(y), int(mo), 1)
            end = (start.replace(day=28) + timedelta(days=10)).replace(day=1)
            q = q.filter(PWManpower.mdate >= start, PWManpower.mdate < end)
        except Exception:
            pass
    rows = q.order_by(PWManpower.mdate).all()
    vendors = {v.id: v.name for v in db.query(PWVendor).all()}
    out = [_mp_json(m, vendors) for m in rows]
    tot = {"days": len(out), "mandays": _r2(sum(r["manpower"] for r in out)),
           "hours": _r2(sum(r["total_hrs"] for r in out))}
    return {"rows": out, "totals": tot, "can_edit": _can_edit(db, user)}


@router.post("/api/manpower")
async def api_manpower_save(request: Request, user: Employee = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    sid = b.get("site_id")
    if not sid:
        raise HTTPException(status_code=400, detail="Site is required")
    d = _parse_date(b.get("mdate"))
    vid = b.get("vendor_id") or None
    vid = int(vid) if vid else None
    rec = db.query(PWManpower).filter(PWManpower.site_id == int(sid),
                                      PWManpower.vendor_id == vid,
                                      PWManpower.mdate == d).first()
    if not rec:
        rec = PWManpower(site_id=int(sid), vendor_id=vid, mdate=d)
        db.add(rec)
    rec.manpower = _num(b.get("manpower"), 0)
    rec.in_time = (b.get("in_time") or "").strip()[:20]
    rec.out_time = (b.get("out_time") or "").strip()[:20]
    rec.hrs_per_head = _num(b.get("hrs_per_head"), 8)
    th = b.get("total_hrs")
    rec.total_hrs = _num(th, rec.manpower * rec.hrs_per_head) if th not in (None, "") else _r2(rec.manpower * rec.hrs_per_head)
    rec.remark = (b.get("remark") or "").strip()[:200]
    db.commit()
    return {"ok": True, "id": rec.id}


@router.delete("/api/manpower/{mid}")
def api_manpower_delete(mid: int, user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    m = db.query(PWManpower).filter(PWManpower.id == mid).first()
    if m:
        db.delete(m); db.commit()
    return {"ok": True}


# ==================================================================== #
#  RATE MASTERS — per site x contractor x category (or lump/measured)  #
# ==================================================================== #

@router.get("/api/rates-grid")
def api_rates_grid(site: int | None = None, user: Employee = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """Contractors assigned to a site with their per-category rates (or lump)."""
    _guard(db, user); _ensure()
    cats = _cfg_trades(db)
    vendors = {v.id: v for v in db.query(PWVendor).order_by(PWVendor.name).all()}
    rows = []
    if site:
        svs = db.query(PWSiteVendor).filter(PWSiteVendor.site_id == site).all()
        rate_map = {}
        for r in db.query(PWVendorRate).filter(PWVendorRate.site_id == site).all():
            rate_map.setdefault(r.vendor_id, {})[r.category] = r.rate or 0
        for sv in svs:
            v = vendors.get(sv.vendor_id)
            if not v:
                continue
            rows.append({"vendor_id": sv.vendor_id, "vendor": v.name,
                         "mode": sv.mode or "category",
                         "lump_unit": sv.lump_unit or "", "lump_rate": sv.lump_rate or 0,
                         "active": bool(sv.active),
                         "rates": rate_map.get(sv.vendor_id, {})})
        rows.sort(key=lambda x: x["vendor"].lower())
    return {"categories": cats, "rows": rows,
            "all_vendors": [{"id": v.id, "name": v.name} for v in vendors.values()],
            "can_edit": _can_edit(db, user)}


@router.post("/api/rates-grid")
async def api_rates_grid_save(request: Request, user: Employee = Depends(get_current_user),
                              db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    sid = b.get("site_id")
    if not sid:
        raise HTTPException(status_code=400, detail="Site is required")
    sid = int(sid)
    cats = set(_cfg_trades(db))
    for r in (b.get("rows") or []):
        vid = r.get("vendor_id")
        if not vid:
            continue
        vid = int(vid)
        sv = db.query(PWSiteVendor).filter(PWSiteVendor.site_id == sid,
                                           PWSiteVendor.vendor_id == vid).first()
        if not sv:
            sv = PWSiteVendor(site_id=sid, vendor_id=vid)
            db.add(sv)
        sv.mode = r.get("mode") if r.get("mode") in ("category", "lump") else "category"
        sv.lump_unit = (r.get("lump_unit") or "").strip()[:20]
        sv.lump_rate = _num(r.get("lump_rate"), 0)
        sv.active = bool(r.get("active", True))
        # category rates
        existing = {x.category: x for x in db.query(PWVendorRate).filter(
            PWVendorRate.site_id == sid, PWVendorRate.vendor_id == vid).all()}
        for cat, val in (r.get("rates") or {}).items():
            if cat not in cats:
                continue
            rate = _num(val, 0)
            rec = existing.get(cat)
            if rate <= 0:
                if rec:
                    db.delete(rec)
                continue
            if not rec:
                rec = PWVendorRate(site_id=sid, vendor_id=vid, category=cat)
                db.add(rec)
            rec.rate = rate
    db.commit()
    return {"ok": True}


@router.delete("/api/rates-grid/{sid}/{vid}")
def api_rates_grid_remove(sid: int, vid: int, user: Employee = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    """Unassign a contractor from a site (removes its rates)."""
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    db.query(PWVendorRate).filter(PWVendorRate.site_id == sid,
                                  PWVendorRate.vendor_id == vid).delete()
    db.query(PWSiteVendor).filter(PWSiteVendor.site_id == sid,
                                  PWSiteVendor.vendor_id == vid).delete()
    db.commit()
    return {"ok": True}


# ==================================================================== #
#  CATEGORY-WISE ATTENDANCE — site-engineer entry with OneDrive photo  #
# ==================================================================== #

from ..services import onedrive as _onedrive   # noqa: E402

_ATTN_MAX = 4 * 1024 * 1024  # OneDrive simple-upload cap


def _site_contractor_modes(db, sid):
    """{vendor_id: 'category'|'lump'} for a site; lump rows also give unit."""
    out = {}
    for sv in db.query(PWSiteVendor).filter(PWSiteVendor.site_id == sid).all():
        out[sv.vendor_id] = {"mode": sv.mode or "category",
                             "unit": sv.lump_unit or "", "rate": sv.lump_rate or 0}
    return out


@router.get("/api/attn-setup")
def api_attn_setup(site: int | None = None, module: str = "peb",
                   user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """Categories + contractors available for attendance on a site."""
    _guard(db, user); _ensure()
    cats = _cfg_trades(db)
    modes = _site_contractor_modes(db, site) if site else {}
    # per-contractor category rates for this site: {vendor_id: {category: rate}}
    rate_map: dict = {}
    if site:
        for r in db.query(PWVendorRate).filter(PWVendorRate.site_id == site).all():
            rate_map.setdefault(r.vendor_id, {})[r.category] = r.rate or 0
    vendors = db.query(PWVendor).filter(PWVendor.active == True).order_by(PWVendor.name).all()  # noqa: E712
    # Contractors and rates are shared across Civil and PEB (most contractors do
    # both). Show the site's assigned contractors for either section; fall back to
    # all active vendors only when the site has none assigned yet.
    if site and modes:
        vids = set(modes.keys())
        contractors = [v for v in vendors if v.id in vids]
    else:
        contractors = vendors
    out = []
    for v in contractors:
        m = modes.get(v.id, {})
        rates = rate_map.get(v.id, {})
        out.append({"id": v.id, "name": v.name,
                    "mode": (m.get("mode") or "category"),
                    "unit": (m.get("unit") or ""),
                    "lump_rate": (m.get("rate") or 0),
                    "rates": rates,
                    "categories": sorted(rates.keys())})
    return {"categories": cats, "contractors": out, "can_edit": _can_edit(db, user)}


def _attn_json(a: PWAttn, vendors=None) -> dict:
    return {"id": a.id, "site_id": a.site_id, "vendor_id": a.vendor_id or 0,
            "vendor": (vendors or {}).get(a.vendor_id, "") if a.vendor_id else "",
            "adate": a.adate.isoformat(), "module": a.module or "peb",
            "counts": _jload(a.counts_json, {}), "manpower": a.manpower or 0,
            "in_time": a.in_time or "", "out_time": a.out_time or "",
            "hrs_per_head": (a.hrs_per_head if a.hrs_per_head is not None else 8),
            "total_hrs": a.total_hrs or 0,
            "ot_hours": a.ot_hours or 0, "note": a.note or "",
            "has_photo": bool(a.photo_path),
            "by": a.submitted_by_name or "", "at": a.submitted_at.isoformat() if a.submitted_at else "",
            "total": sum(_num(v, 0) for v in _jload(a.counts_json, {}).values()) or (a.manpower or 0)}


@router.get("/api/attn")
def api_attn_list(site: int | None = None, vendor: int | None = None,
                  month: str | None = None, module: str = "peb",
                  user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    q = db.query(PWAttn).filter(PWAttn.module == module)
    if site:
        q = q.filter(PWAttn.site_id == site)
    if vendor:
        q = q.filter(PWAttn.vendor_id == vendor)
    if month:
        try:
            y, mo = month.split("-")[:2]
            from datetime import timedelta
            start = _date(int(y), int(mo), 1)
            end = (start.replace(day=28) + timedelta(days=10)).replace(day=1)
            q = q.filter(PWAttn.adate >= start, PWAttn.adate < end)
        except Exception:
            pass
    rows = q.order_by(PWAttn.adate.desc(), PWAttn.id.desc()).limit(400).all()
    vendors = {v.id: v.name for v in db.query(PWVendor).all()}
    out = [_attn_json(a, vendors) for a in rows]
    return {"rows": out, "can_edit": _can_edit(db, user)}


@router.post("/api/attn")
async def api_attn_save(
        site_id: int = Form(...), adate: str = Form(...), module: str = Form("peb"),
        vendor_id: int = Form(0), counts: str = Form("{}"), manpower: float = Form(0),
        ot_hours: float = Form(0), note: str = Form(""), attn_id: int = Form(0),
        in_time: str = Form(""), out_time: str = Form(""),
        hrs_per_head: float = Form(8), total_hrs: float = Form(0),
        photo: UploadFile = File(None),
        user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    d = _parse_date(adate)
    vid = int(vendor_id) or None
    import json as _json
    try:
        counts_obj = {k: _num(v, 0) for k, v in (_json.loads(counts) or {}).items() if _num(v, 0)}
    except Exception:
        counts_obj = {}
    mp = _num(manpower, 0)
    # head count = the manpower field, or the category split if that's how it was entered
    head = mp if mp > 0 else sum(counts_obj.values())
    total = sum(counts_obj.values()) + mp
    existing = None
    if attn_id:
        existing = db.query(PWAttn).filter(PWAttn.id == int(attn_id)).first()
    if not existing:
        existing = db.query(PWAttn).filter(
            PWAttn.site_id == int(site_id), PWAttn.vendor_id == vid,
            PWAttn.adate == d, PWAttn.module == module).first()
    # photo is mandatory on first submission
    photo_bytes = await photo.read() if photo is not None else b""
    if not existing and not photo_bytes:
        raise HTTPException(status_code=400, detail="A site photo is required")
    if total <= 0:
        raise HTTPException(status_code=400, detail="Enter the head count (manpower) or a category split")
    rec = existing or PWAttn(site_id=int(site_id), vendor_id=vid, adate=d, module=module)
    if not existing:
        db.add(rec)
    rec.counts_json = _json.dumps(counts_obj)
    rec.manpower = mp
    rec.in_time = (in_time or "").strip()[:20]
    rec.out_time = (out_time or "").strip()[:20]
    rec.hrs_per_head = _num(hrs_per_head, 8)
    th = _num(total_hrs, 0)
    rec.total_hrs = th if th > 0 else _r2(head * _num(hrs_per_head, 8))
    rec.ot_hours = _num(ot_hours, 0)
    rec.note = (note or "").strip()
    rec.submitted_by_id = user.id
    rec.submitted_by_name = getattr(user, "name", None) or getattr(user, "email", "") or ""
    # upload photo if provided
    if photo_bytes:
        if len(photo_bytes) > _ATTN_MAX:
            raise HTTPException(status_code=400, detail="Photo too large (max 4 MB). Try again — the app resizes it.")
        site = db.query(PWSite).filter(PWSite.id == int(site_id)).first()
        sname = re.sub(r"[^A-Za-z0-9 _-]", "", (site.name if site else "site"))[:40]
        ext = ".jpg"
        fname = f"{d.isoformat()}_{(vid or 0)}_{int(datetime.utcnow().timestamp())}{ext}"
        path = f"Metfraa Portal/Project Attendance/{module.upper()}/{sname}/{fname}"
        try:
            _onedrive.upload_to_path(photo_bytes, path, content_type="image/jpeg", timeout=9.0)
            rec.photo_path = path
        except Exception as e:
            log.warning("[attn] photo upload failed: %s", e)
            if not existing:
                raise HTTPException(status_code=502, detail="Could not save the photo to OneDrive — try again")
    db.commit()
    return {"ok": True, "id": rec.id}


@router.get("/api/attn/{aid}/photo")
def api_attn_photo(aid: int, user: Employee = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    a = db.query(PWAttn).filter(PWAttn.id == aid).first()
    if not a or not a.photo_path:
        raise HTTPException(status_code=404, detail="No photo")
    try:
        data = _onedrive.download_from_path(a.photo_path)
    except Exception:
        data = None
    if not data:
        raise HTTPException(status_code=404, detail="Photo unavailable")
    return Response(content=data, media_type="image/jpeg")


@router.delete("/api/attn/{aid}")
def api_attn_delete(aid: int, user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    a = db.query(PWAttn).filter(PWAttn.id == aid).first()
    if a:
        db.delete(a); db.commit()
    return {"ok": True}


@router.get("/api/diag")
def api_diag(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """Read-only snapshot of what's actually in the wage/attendance tables —
    to locate 'missing' data without guessing. No writes."""
    _guard(db, user); _ensure()
    from sqlalchemy import func
    sites = {s.id: s.name for s in db.query(PWSite).all()}
    vmap = {v.id: v.name for v in db.query(PWVendor).all()}

    def cnt(model):
        return db.query(func.count()).select_from(model).scalar()

    manpower_rows = [{"id": m.id, "site": sites.get(m.site_id, f"id={m.site_id}"),
                      "vendor": (vmap.get(m.vendor_id, f"id={m.vendor_id}") if m.vendor_id else ""),
                      "date": m.mdate.isoformat(), "head_count": m.manpower or 0,
                      "remark": m.remark or ""}
                     for m in db.query(PWManpower).order_by(PWManpower.mdate, PWManpower.id).all()]

    attn_by_module = {}
    for mod, c in db.query(PWAttn.module, func.count()).group_by(PWAttn.module).all():
        attn_by_module[mod or "(none)"] = c
    attn_by_site = {}
    for sid, c in db.query(PWAttn.site_id, func.count()).group_by(PWAttn.site_id).all():
        attn_by_site[sites.get(sid, f"id={sid}")] = c
    sv_by_site = {}
    for sid, c in db.query(PWSiteVendor.site_id, func.count()).group_by(PWSiteVendor.site_id).all():
        sv_by_site[sites.get(sid, f"id={sid}")] = c
    rate_by_site = {}
    for sid, c in db.query(PWVendorRate.site_id, func.count()).group_by(PWVendorRate.site_id).all():
        rate_by_site[sites.get(sid, f"id={sid}")] = c
    recent = [{"id": a.id, "site": sites.get(a.site_id, f"id={a.site_id}"),
               "vendor_id": a.vendor_id, "date": a.adate.isoformat(),
               "module": a.module, "by": a.submitted_by_name or "",
               "at": a.submitted_at.isoformat() if a.submitted_at else ""}
              for a in db.query(PWAttn).order_by(PWAttn.id.desc()).limit(20)]
    return {
        "sites": sites,
        "totals": {
            "pw_vendors": cnt(PWVendor),
            "pw_site_vendors": cnt(PWSiteVendor),
            "pw_vendor_rates": cnt(PWVendorRate),
            "pw_attn": cnt(PWAttn),
            "pw_manpower": cnt(PWManpower),
        },
        "attn_by_module": attn_by_module,
        "attn_by_site": attn_by_site,
        "site_vendors_by_site": sv_by_site,
        "vendor_rates_by_site": rate_by_site,
        "recent_attn": recent,
        "manpower_rows": manpower_rows,
    }


@router.get("/api/manpower/migrate")
def api_manpower_migrate(module: str = "peb",
                         user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """One-time recovery: copy the old pw_manpower head-count rows into the new
    pw_attn model so they appear in the Attendance tab. Idempotent — a row
    already present (same site+vendor+date) is skipped. The head count lands in
    the 'manpower' field; add category splits afterwards by editing each row."""
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    moved = 0
    skipped = 0
    details = []
    sites = {s.id: s.name for s in db.query(PWSite).all()}
    for m in db.query(PWManpower).order_by(PWManpower.mdate, PWManpower.id).all():
        exists = db.query(PWAttn).filter(
            PWAttn.site_id == m.site_id, PWAttn.vendor_id == m.vendor_id,
            PWAttn.adate == m.mdate).first()
        if exists:
            skipped += 1
            continue
        db.add(PWAttn(site_id=m.site_id, vendor_id=m.vendor_id, adate=m.mdate,
                      module=module, counts_json="{}", manpower=m.manpower or 0,
                      in_time=m.in_time, out_time=m.out_time,
                      hrs_per_head=(m.hrs_per_head if m.hrs_per_head is not None else 8),
                      total_hrs=(m.total_hrs or ((m.manpower or 0) * (m.hrs_per_head or 8))),
                      ot_hours=0, photo_path=None, note=(m.remark or ""),
                      submitted_by_name="(recovered from manpower log)",
                      status="submitted"))
        moved += 1
        details.append({"site": sites.get(m.site_id, m.site_id),
                        "date": m.mdate.isoformat(), "head_count": m.manpower or 0})
    db.commit()
    return {"ok": True, "migrated": moved, "skipped": skipped,
            "module": module, "rows": details}


# ==================================================================
# Weekly wage run  (Friday -> Thursday)  +  verify / approve chain
# ==================================================================

from ..services import email_service as _email  # noqa: E402

ACCOUNTS_EMAIL = "accounts@metfraa.com"
_PAY_DOW = 4   # Friday (Mon=0) — the wage cycle runs Fri -> Thu


def _pay_access(db, user):
    """(can_verify, can_approve) for the current user."""
    acc = get_access(db, user)
    return bool(acc.can_verify_pay), bool(acc.can_approve_pay)


def _payweek_json(db, w: PWPayWeek, with_lines=True) -> dict:
    out = {
        "id": w.id, "module": w.module or "peb",
        "week_start": w.week_start.isoformat(), "week_end": w.week_end.isoformat(),
        "status": w.status or "draft", "total": _r2(w.total),
        "verified_by": w.verified_by_name or "",
        "verified_at": w.verified_at.isoformat() if w.verified_at else "",
        "approved_by": w.approved_by_name or "",
        "approved_at": w.approved_at.isoformat() if w.approved_at else "",
        "sent_at": w.sent_at.isoformat() if w.sent_at else "",
        "note": w.note or "",
    }
    if with_lines:
        lines = (db.query(PWPayLine).filter(PWPayLine.week_id == w.id)
                 .order_by(PWPayLine.site_name, PWPayLine.vendor_name).all())
        out["lines"] = [{
            "id": ln.id, "site_id": ln.site_id, "vendor_id": ln.vendor_id,
            "site": ln.site_name or "", "vendor": ln.vendor_name or "",
            "detail": _jload(ln.detail_json, []), "mandays": _r2(ln.mandays),
            "ot_hours": _r2(ln.ot_hours), "computed": _r2(ln.computed),
            "amount": _r2(ln.amount), "tds_pct": ln.tds_pct or 0,
            "tds": _r2((ln.amount or 0) * (ln.tds_pct or 0) / 100.0),
            "net": _r2((ln.amount or 0) - (ln.amount or 0) * (ln.tds_pct or 0) / 100.0),
            "note": ln.note or "",
        } for ln in lines]
    return out


def _build_payweek_lines(db, w: PWPayWeek):
    """(Re)compute lines for a draft week from attendance x rates.
    Preserves any manually edited amount / note keyed by (site, vendor)."""
    import json as _json
    prev = {(ln.site_id, ln.vendor_id): ln
            for ln in db.query(PWPayLine).filter(PWPayLine.week_id == w.id).all()}
    # wipe and rebuild
    db.query(PWPayLine).filter(PWPayLine.week_id == w.id).delete()

    attn = (db.query(PWAttn)
            .filter(PWAttn.module == (w.module or "peb"),
                    PWAttn.adate >= w.week_start, PWAttn.adate <= w.week_end,
                    PWAttn.vendor_id.isnot(None))
            .all())
    site_names = {s.id: s.name for s in db.query(PWSite).all()}
    vendor_rows = {v.id: v for v in db.query(PWVendor).all()}
    # group attendance by (site, vendor)
    groups: dict = {}
    for a in attn:
        key = (a.site_id, a.vendor_id)
        g = groups.setdefault(key, {"cats": {}, "manpower": 0.0, "ot": 0.0})
        for cat, cnt in (_jload(a.counts_json, {}) or {}).items():
            g["cats"][cat] = g["cats"].get(cat, 0.0) + _num(cnt, 0)
        g["manpower"] += _num(a.manpower, 0)
        g["ot"] += _num(a.ot_hours, 0)

    total = 0.0
    for (sid, vid), g in groups.items():
        modes = _site_contractor_modes(db, sid)
        minfo = modes.get(vid, {"mode": "category", "unit": "", "rate": 0})
        rate_rows = {r.category: (r.rate or 0)
                     for r in db.query(PWVendorRate).filter(
                         PWVendorRate.site_id == sid, PWVendorRate.vendor_id == vid).all()}
        detail = []
        mandays = 0.0
        computed = 0.0
        if (minfo.get("mode") or "category") == "lump":
            mp = _r2(g["manpower"])
            rate = _num(minfo.get("rate"), 0)
            amt = _r2(mp * rate)
            mandays = mp
            computed = amt
            detail.append({"category": f"Lump ({minfo.get('unit') or 'manpower'})",
                           "mandays": mp, "rate": rate, "amount": amt})
        elif g["cats"]:
            for cat, md in sorted(g["cats"].items()):
                md = _r2(md)
                if md <= 0:
                    continue
                rate = _num(rate_rows.get(cat), 0)
                amt = _r2(md * rate)
                mandays += md
                computed += amt
                detail.append({"category": cat, "mandays": md, "rate": rate, "amount": amt})
        else:
            # plain head count (no category split): use the contractor's single
            # rate row if there's exactly one, else leave the amount for manual entry
            md = _r2(g["manpower"])
            if len(rate_rows) == 1:
                cat = next(iter(rate_rows))
                rate = _num(rate_rows[cat], 0)
            else:
                cat, rate = "Head count", 0
            amt = _r2(md * rate)
            mandays = md
            computed = amt
            detail.append({"category": cat, "mandays": md, "rate": rate, "amount": amt})
        computed = _r2(computed)
        v = vendor_rows.get(vid)
        tds = (v.tds_pct if (v and v.tds_pct is not None) else 1)
        # preserve a prior manual edit
        old = prev.get((sid, vid))
        amount = computed
        note = ""
        if old is not None and _r2(old.amount) != _r2(old.computed):
            amount = _r2(old.amount)   # was manually edited — keep it
        if old is not None:
            note = old.note or ""
        ln = PWPayLine(
            week_id=w.id, site_id=sid, vendor_id=vid,
            site_name=site_names.get(sid, ""),
            vendor_name=(v.name if v else ""),
            detail_json=_json.dumps(detail), mandays=_r2(mandays),
            ot_hours=_r2(g["ot"]), computed=computed, amount=_r2(amount),
            tds_pct=tds, note=note)
        db.add(ln)
        total += _num(amount, 0)
    w.total = _r2(total)
    w.built_at = datetime.utcnow()


@router.get("/api/payweek")
def api_payweek_get(module: str = "peb", week: str | None = None,
                    user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """Return the run for the week that contains `week` (any date). If none
    exists yet, returns status 'none' with the week bounds so the UI can offer
    to build it."""
    _guard_pay(db, user); _ensure()
    d = _parse_date(week) if week else _date.today()
    ws = _week_start(d, _PAY_DOW)
    we = _week_end(ws)
    cv, ca = _pay_access(db, user)
    w = (db.query(PWPayWeek)
         .filter(PWPayWeek.module == module, PWPayWeek.week_start == ws).first())
    base = {"week_start": ws.isoformat(), "week_end": we.isoformat(),
            "module": module, "can_verify": cv, "can_approve": ca,
            "can_edit": _can_edit(db, user), "accounts_email": ACCOUNTS_EMAIL}
    if not w:
        return {**base, "exists": False, "week": None}
    return {**base, "exists": True, "week": _payweek_json(db, w)}


@router.post("/api/payweek/build")
def api_payweek_build(module: str = Form("peb"), week: str = Form(...),
                      user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """Create or refresh the draft run for the Fri->Thu week containing `week`."""
    _guard_pay(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    d = _parse_date(week)
    ws = _week_start(d, _PAY_DOW)
    we = _week_end(ws)
    w = (db.query(PWPayWeek)
         .filter(PWPayWeek.module == module, PWPayWeek.week_start == ws).first())
    if w and (w.status or "draft") not in ("draft", "verified"):
        raise HTTPException(status_code=400,
                            detail=f"This week is already {w.status} — reopen it before rebuilding.")
    if not w:
        w = PWPayWeek(module=module, week_start=ws, week_end=we, status="draft")
        db.add(w); db.flush()
    # a refresh of a verified run drops it back to draft (numbers changed)
    if (w.status or "draft") == "verified":
        w.status = "draft"
        w.verified_by_id = None; w.verified_by_name = None; w.verified_at = None
    _build_payweek_lines(db, w)
    db.commit()
    cv, ca = _pay_access(db, user)
    return {"ok": True, "can_verify": cv, "can_approve": ca,
            "can_edit": _can_edit(db, user), "accounts_email": ACCOUNTS_EMAIL,
            "exists": True, "week": _payweek_json(db, w)}


@router.patch("/api/payweek/line/{lid}")
async def api_payweek_line_edit(lid: int, request: Request,
                                user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """Edit a line's payable amount / note (allowed while draft or verified)."""
    _guard_pay(db, user); _ensure()
    ln = db.query(PWPayLine).filter(PWPayLine.id == lid).first()
    if not ln:
        raise HTTPException(status_code=404, detail="Line not found")
    w = db.query(PWPayWeek).filter(PWPayWeek.id == ln.week_id).first()
    if not w or (w.status or "draft") not in ("draft", "verified"):
        raise HTTPException(status_code=400, detail="This run is locked — reopen it to edit.")
    cv, _ = _pay_access(db, user)
    if not (_can_edit(db, user) or cv):
        raise HTTPException(status_code=403, detail="Verifier or Project-Ops access only")
    body = await request.json()
    if "amount" in body:
        ln.amount = _r2(_num(body.get("amount"), 0))
    if "note" in body:
        ln.note = (str(body.get("note") or "").strip())[:300]
    # recompute the run total
    w.total = _r2(sum(_num(x.amount, 0) for x in
                      db.query(PWPayLine).filter(PWPayLine.week_id == w.id).all()))
    db.commit()
    return {"ok": True, "week": _payweek_json(db, w)}


@router.post("/api/payweek/{wid}/verify")
def api_payweek_verify(wid: int, user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    cv, _ = _pay_access(db, user)
    if not cv:
        raise HTTPException(status_code=403, detail="Verifier access required")
    w = db.query(PWPayWeek).filter(PWPayWeek.id == wid).first()
    if not w:
        raise HTTPException(status_code=404, detail="Run not found")
    if (w.status or "draft") != "draft":
        raise HTTPException(status_code=400, detail=f"Run is already {w.status}")
    if not db.query(PWPayLine).filter(PWPayLine.week_id == w.id).count():
        raise HTTPException(status_code=400, detail="Nothing to verify — build the run first")
    w.status = "verified"
    w.verified_by_id = user.id
    w.verified_by_name = getattr(user, "name", None) or getattr(user, "email", "") or ""
    w.verified_at = datetime.utcnow()
    db.commit()
    return {"ok": True, "week": _payweek_json(db, w)}


def _payweek_email_html(db, w: PWPayWeek) -> str:
    lines = (db.query(PWPayLine).filter(PWPayLine.week_id == w.id)
             .order_by(PWPayLine.site_name, PWPayLine.vendor_name).all())
    rows = []
    tot_amt = tot_tds = tot_net = 0.0
    for ln in lines:
        amt = _num(ln.amount, 0)
        tds = amt * (ln.tds_pct or 0) / 100.0
        net = amt - tds
        tot_amt += amt; tot_tds += tds; tot_net += net
        rows.append(
            f"<tr><td style='padding:6px 10px;border:1px solid #ddd'>{ln.site_name or ''}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd'>{ln.vendor_name or ''}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd;text-align:right'>{_r2(ln.mandays)}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd;text-align:right'>{_r2(amt):,.2f}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd;text-align:right'>{ln.tds_pct or 0}%</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd;text-align:right'>{_r2(net):,.2f}</td></tr>")
    body = "".join(rows) or "<tr><td colspan='6' style='padding:8px'>No lines.</td></tr>"
    mod = (w.module or "peb").upper()
    return f"""
    <div style="font-family:Arial,Helvetica,sans-serif;color:#222">
      <h2 style="margin:0 0 4px">Weekly Wage Payment — {mod}</h2>
      <p style="margin:0 0 12px;color:#555">
        Cycle {w.week_start.strftime('%d %b %Y')} (Fri) &ndash; {w.week_end.strftime('%d %b %Y')} (Thu)</p>
      <p style="margin:0 0 12px">
        Verified by <b>{w.verified_by_name or '-'}</b>,
        approved by <b>{w.approved_by_name or '-'}</b>.
        Please process the net amounts below.</p>
      <table style="border-collapse:collapse;font-size:13px">
        <thead><tr style="background:#f3f4f6">
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:left">Site</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:left">Contractor</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:right">Mandays</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:right">Gross (Rs)</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:right">TDS</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:right">Net payable (Rs)</th>
        </tr></thead>
        <tbody>{body}</tbody>
        <tfoot><tr style="background:#f9fafb;font-weight:bold">
          <td colspan="3" style="padding:6px 10px;border:1px solid #ddd;text-align:right">Total</td>
          <td style="padding:6px 10px;border:1px solid #ddd;text-align:right">{_r2(tot_amt):,.2f}</td>
          <td style="padding:6px 10px;border:1px solid #ddd;text-align:right">{_r2(tot_tds):,.2f}</td>
          <td style="padding:6px 10px;border:1px solid #ddd;text-align:right">{_r2(tot_net):,.2f}</td>
        </tr></tfoot>
      </table>
      <p style="margin:14px 0 0;color:#888;font-size:12px">Sent automatically from the Metfraa Portal.</p>
    </div>"""


@router.post("/api/payweek/{wid}/approve")
def api_payweek_approve(wid: int, user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """Management approval — emails the run to Accounts for payment."""
    _guard_pay(db, user); _ensure()
    _, ca = _pay_access(db, user)
    if not ca:
        raise HTTPException(status_code=403, detail="Approver access required")
    w = db.query(PWPayWeek).filter(PWPayWeek.id == wid).first()
    if not w:
        raise HTTPException(status_code=404, detail="Run not found")
    if (w.status or "draft") != "verified":
        raise HTTPException(status_code=400,
                            detail="Only a verified run can be approved")
    w.approved_by_id = user.id
    w.approved_by_name = getattr(user, "name", None) or getattr(user, "email", "") or ""
    w.approved_at = datetime.utcnow()
    subject = (f"Wage Payment ({(w.module or 'peb').upper()}) "
               f"{w.week_start.strftime('%d %b')}–{w.week_end.strftime('%d %b %Y')} "
               f"— Rs {_r2(w.total):,.2f}")
    sent = False
    try:
        sent = bool(_email.send_email(ACCOUNTS_EMAIL, subject, _payweek_email_html(db, w)))
    except Exception as e:
        log.warning("[payweek] accounts email failed: %s", e)
    if sent:
        w.status = "sent"
        w.sent_at = datetime.utcnow()
    else:
        w.status = "approved"   # approved but email didn't go — can resend
    db.commit()
    return {"ok": True, "emailed": sent, "accounts_email": ACCOUNTS_EMAIL,
            "week": _payweek_json(db, w)}


@router.post("/api/payweek/{wid}/resend")
def api_payweek_resend(wid: int, user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    _, ca = _pay_access(db, user)
    if not ca:
        raise HTTPException(status_code=403, detail="Approver access required")
    w = db.query(PWPayWeek).filter(PWPayWeek.id == wid).first()
    if not w or (w.status or "") not in ("approved", "sent"):
        raise HTTPException(status_code=400, detail="Run is not approved yet")
    subject = (f"Wage Payment ({(w.module or 'peb').upper()}) "
               f"{w.week_start.strftime('%d %b')}–{w.week_end.strftime('%d %b %Y')} "
               f"— Rs {_r2(w.total):,.2f}")
    sent = False
    try:
        sent = bool(_email.send_email(ACCOUNTS_EMAIL, subject, _payweek_email_html(db, w)))
    except Exception as e:
        log.warning("[payweek] accounts resend failed: %s", e)
    if sent:
        w.status = "sent"; w.sent_at = datetime.utcnow(); db.commit()
    return {"ok": True, "emailed": sent, "week": _payweek_json(db, w)}


@router.post("/api/payweek/{wid}/reopen")
def api_payweek_reopen(wid: int, user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """Send an approved/verified run back to draft. Approver or superadmin."""
    _guard_pay(db, user); _ensure()
    _, ca = _pay_access(db, user)
    if not (ca or get_access(db, user).superadmin):
        raise HTTPException(status_code=403, detail="Approver access required to reopen")
    w = db.query(PWPayWeek).filter(PWPayWeek.id == wid).first()
    if not w:
        raise HTTPException(status_code=404, detail="Run not found")
    w.status = "draft"
    w.verified_by_id = w.approved_by_id = None
    w.verified_by_name = w.approved_by_name = None
    w.verified_at = w.approved_at = w.sent_at = None
    db.commit()
    return {"ok": True, "week": _payweek_json(db, w)}


# ==================================================================
# Material Management  (receipt / issue / usage + running balance)
# ==================================================================

_MAT_TYPES = ("receipt", "issue", "usage")


@router.get("/api/materials")
def api_materials(include_inactive: bool = False,
                  user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    q = db.query(PWMaterial)
    if not include_inactive:
        q = q.filter(PWMaterial.active == True)  # noqa: E712
    out = [{"id": m.id, "name": m.name, "unit": m.unit or "nos",
            "category": m.category or "", "grade": m.grade or "",
            "active": bool(m.active), "notes": m.notes or ""}
           for m in q.order_by(PWMaterial.category, PWMaterial.name).all()]
    return {"materials": out, "can_edit": _can_edit(db, user)}


@router.post("/api/materials")
async def api_material_save(request: Request,
                           user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    mid = int(b.get("id") or 0)
    name = (b.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Material name is required")
    m = db.query(PWMaterial).filter(PWMaterial.id == mid).first() if mid else None
    if not m:
        m = PWMaterial(name=name); db.add(m)
    m.name = name
    m.unit = (b.get("unit") or "nos").strip()[:24]
    m.category = (b.get("category") or "").strip()[:80]
    m.grade = (b.get("grade") or "").strip()[:160]
    m.notes = (b.get("notes") or "").strip()[:300]
    if "active" in b:
        m.active = bool(b.get("active"))
    db.commit()
    return {"ok": True, "id": m.id}


@router.delete("/api/materials/{mid}")
def api_material_delete(mid: int, user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    m = db.query(PWMaterial).filter(PWMaterial.id == mid).first()
    if m:
        # if it has movements, deactivate instead of hard delete
        used = db.query(PWMatMove).filter(PWMatMove.material_id == mid).count()
        if used:
            m.active = False
        else:
            db.delete(m)
        db.commit()
    return {"ok": True}


def _matmove_json(db, mv, mats, sites):
    info = mats.get(mv.material_id, ("", "nos", ""))
    return {"id": mv.id, "site_id": mv.site_id, "site": sites.get(mv.site_id, ""),
            "material_id": mv.material_id, "material": info[0],
            "unit": info[1], "grade": info[2],
            "date": mv.mdate.isoformat() if mv.mdate else "", "type": mv.move_type,
            "qty": _r2(mv.qty), "ref": mv.ref or "", "party": mv.party or "",
            "rate": _r2(mv.rate), "remark": mv.remark or "", "by": mv.by_name or "",
            "has_photo": bool(mv.photo_path), "has_doc": bool(mv.doc_path),
            "doc_name": mv.doc_name or ""}


@router.get("/api/mat-moves")
def api_mat_moves(site: int = 0, month: str = "", mtype: str = "",
                  user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    q = db.query(PWMatMove)
    if site:
        q = q.filter(PWMatMove.site_id == site)
    if mtype in _MAT_TYPES:
        q = q.filter(PWMatMove.move_type == mtype)
    if month and re.match(r"^\d{4}-\d{2}$", month):
        y, mo = month.split("-")
        start = _date(int(y), int(mo), 1)
        end = _date(int(y) + (1 if mo == "12" else 0), 1 if mo == "12" else int(mo) + 1, 1)
        q = q.filter(PWMatMove.mdate >= start, PWMatMove.mdate < end)
    mats = {m.id: (m.name, m.unit or "nos", m.grade or "") for m in db.query(PWMaterial).all()}
    sites = {s.id: s.name for s in db.query(PWSite).all()}
    rows = [_matmove_json(db, mv, mats, sites)
            for mv in q.order_by(PWMatMove.mdate.desc(), PWMatMove.id.desc()).all()]
    return {"moves": rows, "can_edit": _can_edit(db, user)}


_MAT_DOC_CT = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".png": "image/png", ".webp": "image/webp", ".gif": "image/gif",
               ".doc": "application/msword", ".xls": "application/vnd.ms-excel",
               ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
               ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


@router.post("/api/mat-moves")
async def api_mat_move_save(
        site_id: int = Form(0), material_id: int = Form(0), type: str = Form("receipt"),
        qty: float = Form(0), date: str = Form(""), ref: str = Form(""),
        party: str = Form(""), rate: float = Form(0), remark: str = Form(""),
        id: int = Form(0), remove_photo: int = Form(0), remove_doc: int = Form(0),
        photo: UploadFile = File(None), doc: UploadFile = File(None),
        user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    mid = int(id or 0)
    site_id = int(site_id or 0)
    material_id = int(material_id or 0)
    mtype = (type or "receipt").strip()
    if mtype not in _MAT_TYPES:
        raise HTTPException(status_code=400, detail="Invalid movement type")
    if not site_id or not material_id:
        raise HTTPException(status_code=400, detail="Site and material are required")
    qty = _num(qty, 0)
    if qty <= 0:
        raise HTTPException(status_code=400, detail="Enter a quantity")
    mv = db.query(PWMatMove).filter(PWMatMove.id == mid).first() if mid else None
    if not mv:
        mv = PWMatMove(site_id=site_id, material_id=material_id); db.add(mv)
    mv.site_id = site_id; mv.material_id = material_id; mv.move_type = mtype
    mv.mdate = _parse_date(date) if date else _date.today()
    mv.qty = qty
    mv.ref = (ref or "").strip()[:120]
    mv.party = (party or "").strip()[:160]
    mv.rate = _num(rate, 0)
    mv.remark = (remark or "").strip()[:300]
    mv.by_id = user.id
    mv.by_name = getattr(user, "name", None) or getattr(user, "email", "") or ""
    db.flush()  # need mv.id for the upload path
    site = db.query(PWSite).filter(PWSite.id == site_id).first()
    sname = re.sub(r"[^A-Za-z0-9 _-]", "", (site.name if site else "site"))[:40]
    base = f"Metfraa Portal/Material Register/{sname}"
    # photo
    pbytes = await photo.read() if photo is not None else b""
    if pbytes:
        if len(pbytes) > _ATTN_MAX:
            raise HTTPException(status_code=400, detail="Photo too large (max 4 MB).")
        path = f"{base}/{mv.id}_photo_{int(datetime.utcnow().timestamp())}.jpg"
        try:
            _onedrive.upload_to_path(pbytes, path, content_type="image/jpeg", timeout=9.0)
            mv.photo_path = path
        except Exception as e:
            log.warning("[matmove] photo upload failed: %s", e)
            raise HTTPException(status_code=502, detail="Could not save the photo — try again")
    elif remove_photo:
        mv.photo_path = None
    # document
    dbytes = await doc.read() if doc is not None else b""
    if dbytes:
        if len(dbytes) > _ATTN_MAX:
            raise HTTPException(status_code=400, detail="Document too large (max 4 MB).")
        orig = (doc.filename or "document")
        ext = _os.path.splitext(orig)[1].lower()[:8] or ".pdf"
        ct = _MAT_DOC_CT.get(ext, "application/octet-stream")
        path = f"{base}/{mv.id}_doc_{int(datetime.utcnow().timestamp())}{ext}"
        try:
            _onedrive.upload_to_path(dbytes, path, content_type=ct, timeout=12.0)
            mv.doc_path = path
            mv.doc_name = re.sub(r"[^A-Za-z0-9 ._-]", "", orig)[:200]
        except Exception as e:
            log.warning("[matmove] doc upload failed: %s", e)
            raise HTTPException(status_code=502, detail="Could not save the document — try again")
    elif remove_doc:
        mv.doc_path = None; mv.doc_name = None
    db.commit()
    return {"ok": True, "id": mv.id}


@router.get("/api/mat-moves/{mv_id}/photo")
def api_mat_move_photo(mv_id: int, user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    mv = db.query(PWMatMove).filter(PWMatMove.id == mv_id).first()
    if not mv or not mv.photo_path:
        raise HTTPException(status_code=404, detail="No photo")
    try:
        data = _onedrive.download_from_path(mv.photo_path)
    except Exception:
        data = None
    if not data:
        raise HTTPException(status_code=404, detail="Photo unavailable")
    return Response(content=data, media_type="image/jpeg")


@router.get("/api/mat-moves/{mv_id}/doc")
def api_mat_move_doc(mv_id: int, user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    mv = db.query(PWMatMove).filter(PWMatMove.id == mv_id).first()
    if not mv or not mv.doc_path:
        raise HTTPException(status_code=404, detail="No document")
    try:
        data = _onedrive.download_from_path(mv.doc_path)
    except Exception:
        data = None
    if not data:
        raise HTTPException(status_code=404, detail="Document unavailable")
    ext = _os.path.splitext(mv.doc_path)[1].lower()
    ct = _MAT_DOC_CT.get(ext, "application/octet-stream")
    headers = {"Content-Disposition": f'inline; filename="{mv.doc_name or ("document"+ext)}"'}
    return Response(content=data, media_type=ct, headers=headers)


@router.delete("/api/mat-moves/{mv_id}")
def api_mat_move_delete(mv_id: int, user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    mv = db.query(PWMatMove).filter(PWMatMove.id == mv_id).first()
    if mv:
        db.delete(mv); db.commit()
    return {"ok": True}


@router.get("/api/mat-stock")
def api_mat_stock(site: int = 0,
                  user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """Per-material balance for a site: received, issued, used, on-hand (recv-issued)."""
    _guard(db, user); _ensure()
    if not site:
        return {"stock": []}
    mats = {m.id: (m.name, m.unit or "nos", m.category or "", m.grade or "") for m in db.query(PWMaterial).all()}
    agg: dict = {}
    for mv in db.query(PWMatMove).filter(PWMatMove.site_id == site).all():
        a = agg.setdefault(mv.material_id, {"recv": 0.0, "issue": 0.0, "use": 0.0})
        if mv.move_type == "receipt":
            a["recv"] += _num(mv.qty, 0)
        elif mv.move_type == "issue":
            a["issue"] += _num(mv.qty, 0)
        elif mv.move_type == "usage":
            a["use"] += _num(mv.qty, 0)
    rows = []
    for mid, a in agg.items():
        nm, unit, cat, grade = mats.get(mid, ("(deleted)", "nos", "", ""))
        rows.append({"material_id": mid, "material": nm, "unit": unit, "category": cat, "grade": grade,
                     "received": _r2(a["recv"]), "issued": _r2(a["issue"]),
                     "used": _r2(a["use"]), "on_hand": _r2(a["recv"] - a["issue"])})
    rows.sort(key=lambda r: r["material"])
    return {"stock": rows}


# ==================================================================
# Misc Site Expenditures  (log + verify -> approve -> email Accounts)
# ==================================================================

def _month_bounds(month: str):
    if not (month and re.match(r"^\d{4}-\d{2}$", month)):
        return None, None
    y, mo = int(month[:4]), int(month[5:7])
    start = _date(y, mo, 1)
    end = _date(y + (1 if mo == 12 else 0), 1 if mo == 12 else mo + 1, 1)
    return start, end


def _misc_json(e, sites):
    return {"id": e.id, "site_id": e.site_id, "site": sites.get(e.site_id, ""),
            "date": e.edate.isoformat() if e.edate else "", "category": e.category or "",
            "description": e.description or "", "amount": _r2(e.amount),
            "paid_to": e.paid_to or "", "bill_ref": e.bill_ref or "",
            "status": e.status or "draft",
            "verified_by": e.verified_by_name or "", "approved_by": e.approved_by_name or "",
            "by": e.by_name or ""}


@router.get("/api/misc")
def api_misc_list(site: int = 0, month: str = "",
                  user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    q = db.query(PWMiscExp)
    if site:
        q = q.filter(PWMiscExp.site_id == site)
    start, end = _month_bounds(month)
    if start:
        q = q.filter(PWMiscExp.edate >= start, PWMiscExp.edate < end)
    sites = {s.id: s.name for s in db.query(PWSite).all()}
    rows = [_misc_json(e, sites) for e in q.order_by(PWMiscExp.edate.desc(), PWMiscExp.id.desc()).all()]
    cv, ca = _pay_access(db, user)
    return {"expenses": rows, "can_edit": _can_edit(db, user), "can_verify": cv,
            "can_approve": ca, "accounts_email": ACCOUNTS_EMAIL}


@router.post("/api/misc")
async def api_misc_save(request: Request,
                       user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    eid = int(b.get("id") or 0)
    e = db.query(PWMiscExp).filter(PWMiscExp.id == eid).first() if eid else None
    if e and (e.status or "draft") not in ("draft",):
        raise HTTPException(status_code=400, detail="Only a draft expense can be edited")
    if not int(b.get("site_id") or 0):
        raise HTTPException(status_code=400, detail="Select a site")
    if not (_num(b.get("amount"), 0) > 0):
        raise HTTPException(status_code=400, detail="Enter an amount")
    if not e:
        e = PWMiscExp(site_id=int(b["site_id"])); db.add(e)
    e.site_id = int(b["site_id"])
    e.edate = _parse_date(b.get("date")) if b.get("date") else _date.today()
    e.category = (b.get("category") or "").strip()[:80]
    e.description = (b.get("description") or "").strip()[:400]
    e.amount = _num(b.get("amount"), 0)
    e.paid_to = (b.get("paid_to") or "").strip()[:160]
    e.bill_ref = (b.get("bill_ref") or "").strip()[:120]
    e.by_id = user.id
    e.by_name = getattr(user, "name", None) or getattr(user, "email", "") or ""
    db.commit()
    return {"ok": True, "id": e.id}


@router.delete("/api/misc/{eid}")
def api_misc_delete(eid: int, user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    e = db.query(PWMiscExp).filter(PWMiscExp.id == eid).first()
    if e and (e.status or "draft") != "draft":
        raise HTTPException(status_code=400, detail="Only a draft expense can be deleted")
    if e:
        db.delete(e); db.commit()
    return {"ok": True}


@router.post("/api/misc/{eid}/verify")
def api_misc_verify(eid: int, unset: bool = False,
                    user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    cv, _ = _pay_access(db, user)
    if not cv:
        raise HTTPException(status_code=403, detail="Verifier access required")
    e = db.query(PWMiscExp).filter(PWMiscExp.id == eid).first()
    if not e:
        raise HTTPException(status_code=404, detail="Not found")
    if unset:
        if (e.status or "") == "verified":
            e.status = "draft"; e.verified_by_id = None; e.verified_by_name = None; e.verified_at = None
    else:
        if (e.status or "draft") != "draft":
            raise HTTPException(status_code=400, detail=f"Already {e.status}")
        e.status = "verified"; e.verified_by_id = user.id
        e.verified_by_name = getattr(user, "name", None) or getattr(user, "email", "") or ""
        e.verified_at = datetime.utcnow()
    db.commit()
    return {"ok": True}


def _misc_email_html(rows, site_name, month):
    body = []
    tot = 0.0
    for e in rows:
        tot += _num(e.amount, 0)
        body.append(
            f"<tr><td style='padding:6px 10px;border:1px solid #ddd'>{e.edate.strftime('%d %b') if e.edate else ''}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd'>{e.category or ''}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd'>{e.description or ''}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd'>{e.paid_to or ''}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd;text-align:right'>{_r2(e.amount):,.2f}</td></tr>")
    rowsHtml = "".join(body) or "<tr><td colspan='5' style='padding:8px'>No items.</td></tr>"
    return f"""
    <div style="font-family:Arial,Helvetica,sans-serif;color:#222">
      <h2 style="margin:0 0 4px">Misc Site Expenditure — {site_name}</h2>
      <p style="margin:0 0 12px;color:#555">{month} · approved for payment</p>
      <table style="border-collapse:collapse;font-size:13px">
        <thead><tr style="background:#f3f4f6">
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:left">Date</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:left">Category</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:left">Description</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:left">Paid to</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:right">Amount (Rs)</th>
        </tr></thead><tbody>{rowsHtml}</tbody>
        <tfoot><tr style="background:#f9fafb;font-weight:bold">
          <td colspan="4" style="padding:6px 10px;border:1px solid #ddd;text-align:right">Total</td>
          <td style="padding:6px 10px;border:1px solid #ddd;text-align:right">{_r2(tot):,.2f}</td></tr></tfoot>
      </table>
      <p style="margin:14px 0 0;color:#888;font-size:12px">Sent automatically from the Metfraa Portal.</p>
    </div>"""


@router.post("/api/misc/approve")
def api_misc_approve(site: int = Form(...), month: str = Form(...),
                     user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """Approve all VERIFIED misc expenses for a site+month and email Accounts."""
    _guard_pay(db, user); _ensure()
    _, ca = _pay_access(db, user)
    if not ca:
        raise HTTPException(status_code=403, detail="Approver access required")
    start, end = _month_bounds(month)
    if not start:
        raise HTTPException(status_code=400, detail="Pick a month")
    rows = (db.query(PWMiscExp)
            .filter(PWMiscExp.site_id == site, PWMiscExp.status == "verified",
                    PWMiscExp.edate >= start, PWMiscExp.edate < end).all())
    if not rows:
        raise HTTPException(status_code=400, detail="Nothing verified to approve for this site and month")
    site_name = (db.query(PWSite).filter(PWSite.id == site).first() or PWSite()).name or ""
    sent = False
    try:
        sent = bool(_email.send_email(
            ACCOUNTS_EMAIL,
            f"Misc Site Expenditure ({site_name}) {month} — Rs {_r2(sum(_num(e.amount,0) for e in rows)):,.2f}",
            _misc_email_html(rows, site_name, month)))
    except Exception as ex:
        log.warning("[misc] accounts email failed: %s", ex)
    now = datetime.utcnow()
    nm = getattr(user, "name", None) or getattr(user, "email", "") or ""
    for e in rows:
        e.status = "sent" if sent else "approved"
        e.approved_by_id = user.id; e.approved_by_name = nm; e.approved_at = now
        if sent:
            e.sent_at = now
    db.commit()
    return {"ok": True, "emailed": sent, "count": len(rows), "accounts_email": ACCOUNTS_EMAIL}


# ==================================================================
# Hiring Machineries  (master + daily usage log + manual hire bills)
# ==================================================================

@router.get("/api/machines")
def api_machines(include_inactive: bool = False,
                 user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    q = db.query(PWMachine)
    if not include_inactive:
        q = q.filter(PWMachine.active == True)  # noqa: E712
    vnames = {v.id: v.name for v in db.query(PWVendor).all()}
    out = [{"id": m.id, "name": m.name, "mtype": m.mtype or "",
            "vendor": m.vendor or "", "vendor_id": m.vendor_id,
            "vendor_name": vnames.get(m.vendor_id, "") if m.vendor_id else (m.vendor or ""),
            "day_rate": _r2(m.day_rate), "rate_basis": m.rate_basis or "day",
            "active": bool(m.active), "notes": m.notes or ""}
           for m in q.order_by(PWMachine.name).all()]
    vendors = [{"id": v.id, "name": v.name, "vtype": v.vtype or "vendor"}
               for v in db.query(PWVendor).filter(PWVendor.active == True)  # noqa: E712
               .order_by(PWVendor.name).all()]
    return {"machines": out, "vendors": vendors, "can_edit": _can_edit(db, user)}


@router.post("/api/machines")
async def api_machine_save(request: Request,
                          user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    mid = int(b.get("id") or 0)
    name = (b.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Machine name is required")
    m = db.query(PWMachine).filter(PWMachine.id == mid).first() if mid else None
    if not m:
        m = PWMachine(name=name); db.add(m)
    m.name = name
    m.mtype = (b.get("mtype") or "").strip()[:80]
    m.vendor = (b.get("vendor") or "").strip()[:160]
    m.vendor_id = int(b["vendor_id"]) if b.get("vendor_id") else None
    m.day_rate = _num(b.get("day_rate"), 0)
    m.rate_basis = (b.get("rate_basis") or "day").strip()[:20]
    m.notes = (b.get("notes") or "").strip()[:300]
    if "active" in b:
        m.active = bool(b.get("active"))
    db.commit()
    return {"ok": True, "id": m.id}


@router.delete("/api/machines/{mid}")
def api_machine_delete(mid: int, user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    m = db.query(PWMachine).filter(PWMachine.id == mid).first()
    if m:
        if db.query(PWMacUsage).filter(PWMacUsage.machine_id == mid).count() or \
           db.query(PWMacBill).filter(PWMacBill.machine_id == mid).count():
            m.active = False
        else:
            db.delete(m)
        db.commit()
    return {"ok": True}


@router.get("/api/mac-usage")
def api_mac_usage(site: int = 0, month: str = "",
                  user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    q = db.query(PWMacUsage)
    if site:
        q = q.filter(PWMacUsage.site_id == site)
    start, end = _month_bounds(month)
    if start:
        q = q.filter(PWMacUsage.udate >= start, PWMacUsage.udate < end)
    machs = {m.id: m for m in db.query(PWMachine).all()}
    sites = {s.id: s.name for s in db.query(PWSite).all()}
    vnames = {v.id: v.name for v in db.query(PWVendor).all()}
    rows = [{"id": u.id, "site_id": u.site_id, "site": sites.get(u.site_id, ""),
             "machine_id": u.machine_id,
             "machine": (machs[u.machine_id].name if u.machine_id in machs else ""),
             "vendor_id": u.vendor_id, "vendor": vnames.get(u.vendor_id, "") if u.vendor_id else "",
             "date": u.udate.isoformat() if u.udate else "", "qty": _r2(u.qty),
             "basis": u.basis or "day", "meter_start": u.meter_start, "meter_end": u.meter_end,
             "operator": u.operator or "", "remark": u.remark or "", "by": u.by_name or ""}
            for u in q.order_by(PWMacUsage.udate.desc(), PWMacUsage.id.desc()).all()]
    machines = [{"id": m.id, "name": m.name, "vendor_id": m.vendor_id, "basis": m.rate_basis or "day"}
                for m in db.query(PWMachine).filter(PWMachine.active == True)  # noqa: E712
                .order_by(PWMachine.name).all()]
    vendors = [{"id": v.id, "name": v.name, "vtype": v.vtype or "vendor"}
               for v in db.query(PWVendor).filter(PWVendor.active == True)  # noqa: E712
               .order_by(PWVendor.name).all()]
    return {"usage": rows, "machines": machines, "vendors": vendors,
            "can_edit": _can_edit(db, user)}


@router.post("/api/mac-usage")
async def api_mac_usage_save(request: Request,
                            user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    uid = int(b.get("id") or 0)
    if not int(b.get("site_id") or 0) or not int(b.get("machine_id") or 0):
        raise HTTPException(status_code=400, detail="Site and machine are required")
    u = db.query(PWMacUsage).filter(PWMacUsage.id == uid).first() if uid else None
    if not u:
        u = PWMacUsage(site_id=int(b["site_id"]), machine_id=int(b["machine_id"])); db.add(u)
    u.site_id = int(b["site_id"]); u.machine_id = int(b["machine_id"])
    if b.get("vendor_id"):
        u.vendor_id = int(b["vendor_id"])
    else:
        # fall back to the machine's rental contractor so the usage can still be billed
        mach = db.query(PWMachine).filter(PWMachine.id == u.machine_id).first()
        u.vendor_id = mach.vendor_id if (mach and mach.vendor_id) else None
    u.udate = _parse_date(b.get("date")) if b.get("date") else _date.today()
    u.qty = _num(b.get("qty"), 0)
    u.basis = (b.get("basis") or "day").strip()[:20]
    u.meter_start = (None if b.get("meter_start") in (None, "") else _num(b.get("meter_start"), 0))
    u.meter_end = (None if b.get("meter_end") in (None, "") else _num(b.get("meter_end"), 0))
    u.operator = (b.get("operator") or "").strip()[:160]
    u.remark = (b.get("remark") or "").strip()[:300]
    u.by_id = user.id
    u.by_name = getattr(user, "name", None) or getattr(user, "email", "") or ""
    db.commit()
    return {"ok": True, "id": u.id}


@router.delete("/api/mac-usage/{uid}")
def api_mac_usage_delete(uid: int, user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    u = db.query(PWMacUsage).filter(PWMacUsage.id == uid).first()
    if u:
        db.delete(u); db.commit()
    return {"ok": True}


def _macbill_json(b, machs, sites):
    return {"id": b.id, "site_id": b.site_id, "site": sites.get(b.site_id, ""),
            "machine_id": b.machine_id, "machine": machs.get(b.machine_id, ""),
            "vendor": b.vendor or "", "bill_no": b.bill_no or "",
            "bill_date": b.bill_date.isoformat() if b.bill_date else "",
            "amount": _r2(b.amount), "remark": b.remark or "", "status": b.status or "draft",
            "verified_by": b.verified_by_name or "", "approved_by": b.approved_by_name or ""}


@router.get("/api/mac-bills")
def api_mac_bills(site: int = 0, month: str = "",
                  user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    q = db.query(PWMacBill)
    if site:
        q = q.filter(PWMacBill.site_id == site)
    start, end = _month_bounds(month)
    if start:
        q = q.filter(PWMacBill.bill_date >= start, PWMacBill.bill_date < end)
    machs = {m.id: m.name for m in db.query(PWMachine).all()}
    sites = {s.id: s.name for s in db.query(PWSite).all()}
    rows = [_macbill_json(b, machs, sites) for b in q.order_by(PWMacBill.bill_date.desc(), PWMacBill.id.desc()).all()]
    cv, ca = _pay_access(db, user)
    return {"bills": rows, "can_edit": _can_edit(db, user), "can_verify": cv,
            "can_approve": ca, "accounts_email": ACCOUNTS_EMAIL}


@router.post("/api/mac-bills")
async def api_mac_bill_save(request: Request,
                           user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    b = await request.json()
    bid = int(b.get("id") or 0)
    rec = db.query(PWMacBill).filter(PWMacBill.id == bid).first() if bid else None
    if rec and (rec.status or "draft") != "draft":
        raise HTTPException(status_code=400, detail="Only a draft bill can be edited")
    if not int(b.get("site_id") or 0):
        raise HTTPException(status_code=400, detail="Select a site")
    if not (_num(b.get("amount"), 0) > 0):
        raise HTTPException(status_code=400, detail="Enter the hire amount")
    if not rec:
        rec = PWMacBill(site_id=int(b["site_id"])); db.add(rec)
    rec.site_id = int(b["site_id"])
    rec.machine_id = int(b.get("machine_id") or 0) or None
    rec.vendor = (b.get("vendor") or "").strip()[:160]
    rec.bill_no = (b.get("bill_no") or "").strip()[:120]
    rec.bill_date = _parse_date(b.get("bill_date")) if b.get("bill_date") else _date.today()
    rec.amount = _num(b.get("amount"), 0)
    rec.remark = (b.get("remark") or "").strip()[:400]
    rec.by_id = user.id
    rec.by_name = getattr(user, "name", None) or getattr(user, "email", "") or ""
    db.commit()
    return {"ok": True, "id": rec.id}


@router.delete("/api/mac-bills/{bid}")
def api_mac_bill_delete(bid: int, user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    rec = db.query(PWMacBill).filter(PWMacBill.id == bid).first()
    if rec and (rec.status or "draft") != "draft":
        raise HTTPException(status_code=400, detail="Only a draft bill can be deleted")
    if rec:
        db.delete(rec); db.commit()
    return {"ok": True}


@router.post("/api/mac-bills/{bid}/verify")
def api_mac_bill_verify(bid: int, unset: bool = False,
                        user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    cv, _ = _pay_access(db, user)
    if not cv:
        raise HTTPException(status_code=403, detail="Verifier access required")
    rec = db.query(PWMacBill).filter(PWMacBill.id == bid).first()
    if not rec:
        raise HTTPException(status_code=404, detail="Not found")
    if unset:
        if (rec.status or "") == "verified":
            rec.status = "draft"; rec.verified_by_id = None; rec.verified_by_name = None; rec.verified_at = None
    else:
        if (rec.status or "draft") != "draft":
            raise HTTPException(status_code=400, detail=f"Already {rec.status}")
        rec.status = "verified"; rec.verified_by_id = user.id
        rec.verified_by_name = getattr(user, "name", None) or getattr(user, "email", "") or ""
        rec.verified_at = datetime.utcnow()
    db.commit()
    return {"ok": True}


def _macbill_email_html(rows, site_name, month, machs):
    body = []
    tot = 0.0
    for b in rows:
        tot += _num(b.amount, 0)
        body.append(
            f"<tr><td style='padding:6px 10px;border:1px solid #ddd'>{b.bill_date.strftime('%d %b') if b.bill_date else ''}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd'>{machs.get(b.machine_id,'') or b.vendor or ''}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd'>{b.vendor or ''}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd'>{b.bill_no or ''}</td>"
            f"<td style='padding:6px 10px;border:1px solid #ddd;text-align:right'>{_r2(b.amount):,.2f}</td></tr>")
    rowsHtml = "".join(body) or "<tr><td colspan='5' style='padding:8px'>No items.</td></tr>"
    return f"""
    <div style="font-family:Arial,Helvetica,sans-serif;color:#222">
      <h2 style="margin:0 0 4px">Machinery Hire — {site_name}</h2>
      <p style="margin:0 0 12px;color:#555">{month} · approved for payment</p>
      <table style="border-collapse:collapse;font-size:13px">
        <thead><tr style="background:#f3f4f6">
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:left">Date</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:left">Machine</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:left">Vendor</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:left">Bill no</th>
          <th style="padding:6px 10px;border:1px solid #ddd;text-align:right">Amount (Rs)</th>
        </tr></thead><tbody>{rowsHtml}</tbody>
        <tfoot><tr style="background:#f9fafb;font-weight:bold">
          <td colspan="4" style="padding:6px 10px;border:1px solid #ddd;text-align:right">Total</td>
          <td style="padding:6px 10px;border:1px solid #ddd;text-align:right">{_r2(tot):,.2f}</td></tr></tfoot>
      </table>
      <p style="margin:14px 0 0;color:#888;font-size:12px">Sent automatically from the Metfraa Portal.</p>
    </div>"""


@router.post("/api/mac-bills/approve")
def api_mac_bill_approve(site: int = Form(...), month: str = Form(...),
                         user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard_pay(db, user); _ensure()
    _, ca = _pay_access(db, user)
    if not ca:
        raise HTTPException(status_code=403, detail="Approver access required")
    start, end = _month_bounds(month)
    if not start:
        raise HTTPException(status_code=400, detail="Pick a month")
    rows = (db.query(PWMacBill)
            .filter(PWMacBill.site_id == site, PWMacBill.status == "verified",
                    PWMacBill.bill_date >= start, PWMacBill.bill_date < end).all())
    if not rows:
        raise HTTPException(status_code=400, detail="Nothing verified to approve for this site and month")
    machs = {m.id: m.name for m in db.query(PWMachine).all()}
    site_name = (db.query(PWSite).filter(PWSite.id == site).first() or PWSite()).name or ""
    sent = False
    try:
        sent = bool(_email.send_email(
            ACCOUNTS_EMAIL,
            f"Machinery Hire ({site_name}) {month} — Rs {_r2(sum(_num(b.amount,0) for b in rows)):,.2f}",
            _macbill_email_html(rows, site_name, month, machs)))
    except Exception as ex:
        log.warning("[macbill] accounts email failed: %s", ex)
    now = datetime.utcnow()
    nm = getattr(user, "name", None) or getattr(user, "email", "") or ""
    for b in rows:
        b.status = "sent" if sent else "approved"
        b.approved_by_id = user.id; b.approved_by_name = nm; b.approved_at = now
        if sent:
            b.sent_at = now
    db.commit()
    return {"ok": True, "emailed": sent, "count": len(rows), "accounts_email": ACCOUNTS_EMAIL}


# ==================================================================
# Daily Wages — reset contractors to the project sheet (fresh start)
# ==================================================================

# PATANJALI / AMNS / KGISL contractors and their rates, from the rate sheet.
_PROJECT_SEED = {
    "PATANJALI": [
        {"name": "Kumaran",      "mode": "category", "rates": {"Fitter": 1200, "Mason": 1000}},
        {"name": "Govind Rao",   "mode": "category", "rates": {"Mason": 1100, "Helper": 800}},
        {"name": "Ravichandran", "mode": "category", "rates": {"Helper": 800, "Carpenter": 1000}},
    ],
    "AMNS": [
        {"name": "Vijay", "mode": "category", "rates": {"Helper": 1100, "Welder": 1200}},
        {"name": "FRP",   "mode": "lump", "lump_unit": "Sqm", "lump_rate": 1700},
    ],
    "KGISL": [
        {"name": "SunFab",      "mode": "lump", "lump_unit": "Kg", "lump_rate": 8.4},
        {"name": "JaiShreeRam", "mode": "category", "rates": {"Helper": 1500}},
    ],
}


@router.post("/api/seed/projects-reset")
def api_projects_reset(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """Remove ALL current contractors and the Daily-Wages contractor data, then
    add the project-wise contractors (PATANJALI / AMNS / KGISL) from the rate
    sheet. Does NOT touch Civil data (sites, BOQ, RA bills, civil attendance)."""
    _guard(db, user); _ensure()
    if not (get_access(db, user).superadmin or _can_edit(db, user)):
        raise HTTPException(status_code=403, detail="Project-Ops admin access required")

    # --- wipe the contractor / daily-wages subsystem ---
    wiped = {}
    wiped["vendor_rates"] = db.query(PWVendorRate).delete(synchronize_session=False)
    wiped["site_vendors"] = db.query(PWSiteVendor).delete(synchronize_session=False)
    wiped["pay_approvals"] = db.query(PWPayApproval).delete(synchronize_session=False)
    wiped["pay_lines"] = db.query(PWPayLine).delete(synchronize_session=False)
    wiped["pay_weeks"] = db.query(PWPayWeek).delete(synchronize_session=False)
    wiped["con_bills"] = db.query(PWConBill).delete(synchronize_session=False)
    wiped["manpower"] = db.query(PWManpower).delete(synchronize_session=False)
    # attendance: only the Daily Wages (peb) side; keep civil attendance
    wiped["attn_peb"] = db.query(PWAttn).filter(PWAttn.module == "peb").delete(synchronize_session=False)
    wiped["vendors"] = db.query(PWVendor).delete(synchronize_session=False)
    db.flush()

    # --- site name -> id (case-insensitive) ---
    sites = {(s.name or "").strip().upper(): s.id for s in db.query(PWSite).all()}

    added = {"vendors": 0, "assignments": 0, "rates": 0}
    missing_sites = []
    for site_name, contractors in _PROJECT_SEED.items():
        sid = sites.get(site_name.upper())
        if not sid:
            missing_sites.append(site_name)
            continue
        for c in contractors:
            v = PWVendor(name=c["name"], vtype="labour", tds_pct=1, active=True)
            db.add(v); db.flush()
            added["vendors"] += 1
            mode = c.get("mode", "category")
            sv = PWSiteVendor(site_id=sid, vendor_id=v.id, mode=mode, active=True)
            if mode == "lump":
                sv.lump_unit = c.get("lump_unit", "")
                sv.lump_rate = _num(c.get("lump_rate"), 0)
            db.add(sv)
            added["assignments"] += 1
            for cat, rate in (c.get("rates") or {}).items():
                db.add(PWVendorRate(site_id=sid, vendor_id=v.id, category=cat, rate=_num(rate, 0)))
                added["rates"] += 1
    db.commit()
    return {"ok": True, "wiped": wiped, "added": added, "missing_sites": missing_sites}


# Standard hired-machinery list (one-click seed for the Machines master)
_MACHINE_DEFAULTS = [
    "JCB / Backhoe", "Excavator", "Hydra crane", "Mobile crane", "Transit mixer",
    "Concrete pump", "Needle vibrator", "Plate compactor", "Roller",
    "Boom lift / Manlift", "Welding machine", "DG set", "Tractor / Tipper",
    "Water pump", "Farmwork Materials",
]


@router.post("/api/machines/seed-defaults")
def api_machines_seed_defaults(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    """Add the standard hired-machinery list. Idempotent — skips names already present."""
    _guard(db, user); _ensure()
    if not _can_edit(db, user):
        raise HTTPException(status_code=403, detail="Read-only access")
    existing = {(m.name or "").strip().lower() for m in db.query(PWMachine).all()}
    added = 0
    for nm in _MACHINE_DEFAULTS:
        if nm.strip().lower() in existing:
            continue
        db.add(PWMachine(name=nm, vtype="machinery") if hasattr(PWMachine, "vtype")
               else PWMachine(name=nm))
        added += 1
    db.commit()
    return {"ok": True, "added": added, "skipped": len(_MACHINE_DEFAULTS) - added}
