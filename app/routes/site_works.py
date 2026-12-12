"""Project Operations (Site Works) — new module.

Slice 1: site master (with per-site billing rates) + BOQ & rates.
Self-contained; replaces the legacy /project-ops module (which is retired but
keeps its data). Later slices add measurements -> JMR and RA bills.
"""
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from ..access import get_access
from ..database import get_db, engine
from ..deps import get_current_user
from datetime import date as _date
from ..models import Employee, PWSite, PWBoqItem, PWJmr, PWMeasurement

router = APIRouter(prefix="/projects", tags=["site-works"])
log = logging.getLogger("site_works")
templates = Jinja2Templates(directory="app/templates")

_ENSURED = False


def _ensure():
    """Lazy-create this module's tables (no INIT_DB dependency)."""
    global _ENSURED
    if _ENSURED:
        return
    for m in (PWSite, PWBoqItem, PWJmr, PWMeasurement):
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
    return templates.TemplateResponse(request, "site_works.html", {"user": user})


# --------------------------------------------------------------- sites

def _site_json(s: PWSite) -> dict:
    return {
        "id": s.id, "name": s.name, "client": s.client or "",
        "wo_no": s.wo_no or "", "location": s.location or "",
        "status": s.status or "open",
        "retention_pct": s.retention_pct, "cess_pct": s.cess_pct,
        "tds_pct": s.tds_pct, "gst_pct": s.gst_pct,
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
