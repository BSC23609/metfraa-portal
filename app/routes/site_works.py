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
from ..models import Employee, PWSite, PWBoqItem

router = APIRouter(prefix="/projects", tags=["site-works"])
log = logging.getLogger("site_works")
templates = Jinja2Templates(directory="app/templates")

_ENSURED = False


def _ensure():
    """Lazy-create this module's tables (no INIT_DB dependency)."""
    global _ENSURED
    if _ENSURED:
        return
    for m in (PWSite, PWBoqItem):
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
