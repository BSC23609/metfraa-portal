"""Maintenance (CMMS) module — asset master, events, readings, PM.

First screen: the asset master (the machines seeded from the equipment list).
Breakdown/PM logging, readings, PM scheduling, reports and dashboard follow in
later slices. Access is gated by the maint_admin flag (superadmin implies it).
"""
import calendar
import logging
import os
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..access import get_access
from ..database import get_db
from ..deps import get_current_user
from ..services import onedrive as _od
from ..services import email_service as _email
from ..services import wati as _wati
from ..models import (Employee, MaintAsset, MaintEvent, MaintMachineType,
                      MaintHoliday, MaintPMPlan, MaintReading,
                      MaintEbReading, MaintReminderLog, PlantLabour,
                      MaintSparePart, MaintPmChecklistItem, MaintPmCheck)

router = APIRouter(prefix="/maint", tags=["maint"])
log = logging.getLogger("maint")
templates = Jinja2Templates(directory="app/templates")


def _guard(db: Session, user: Employee):
    if not get_access(db, user).can_admin_maint:
        raise HTTPException(status_code=403, detail="Maintenance access only")


def _iso(d):
    return d.isoformat() if d else None


def _pdate(s):
    return date.fromisoformat(s) if s else None


def _asset_json(a: MaintAsset):
    return {
        "id": a.id, "asset_code": a.asset_code, "description": a.description,
        "category": a.category, "type_id": a.type_id,
        "type_name": a.machine_type.name if a.machine_type else None,
        "type_key": a.machine_type.key if a.machine_type else None,
        "serial_model_no": a.serial_model_no, "manufacturer": a.manufacturer,
        "location": a.location, "acquisition_date": _iso(a.acquisition_date),
        "acquisition_value": a.acquisition_value, "capacity": a.capacity,
        "capacity_unit": a.capacity_unit, "mfg_year": a.mfg_year,
        "supplier": a.supplier, "warranty_until": _iso(a.warranty_until),
        "date_installed": _iso(a.date_installed), "active": a.active,
    }


class AssetIn(BaseModel):
    asset_code: str
    description: str
    category: str | None = None
    type_id: int | None = None
    serial_model_no: str | None = None
    manufacturer: str | None = None
    location: str | None = None
    acquisition_date: str | None = None
    acquisition_value: float | None = None
    capacity: float | None = None
    capacity_unit: str | None = None
    mfg_year: int | None = None
    supplier: str | None = None
    warranty_until: str | None = None
    date_installed: str | None = None
    active: bool = True


def _apply(a: MaintAsset, p: AssetIn):
    a.description = (p.description or "").strip()
    a.category = p.category
    a.type_id = p.type_id
    a.serial_model_no = p.serial_model_no
    a.manufacturer = p.manufacturer
    a.location = p.location
    a.acquisition_date = _pdate(p.acquisition_date)
    a.acquisition_value = p.acquisition_value
    a.capacity = p.capacity
    a.capacity_unit = p.capacity_unit
    a.mfg_year = p.mfg_year
    a.supplier = p.supplier
    a.warranty_until = _pdate(p.warranty_until)
    a.date_installed = _pdate(p.date_installed)
    a.active = p.active


# ------------------------------------------------------------------ page

@router.get("/", response_class=HTMLResponse)
def page(request: Request, user: Employee = Depends(get_current_user),
         db: Session = Depends(get_db)):
    _guard(db, user)
    return templates.TemplateResponse(request, "maint.html", {"user": user})


# ------------------------------------------------------------------ meta

OCR_MODEL = os.getenv("MAINT_OCR_MODEL", "claude-haiku-5-5")


class OcrIn(BaseModel):
    asset_id: int | None = None   # not needed for EB readings / spare parts
    mode: str = "reading"     # 'reading' | 'event' | 'eb' | 'spare'
    image: str | None = None            # single image (base64 / data: URL) — legacy
    images: list[str] | None = None     # several photos of the SAME machine, read together


def _ocr_fields_for(db: Session, asset_id: int, mode: str):
    if mode == "eb":
        return [
            {"code": "reading_date", "label": "Date", "type": "date"},
            {"code": "reading_time", "label": "Time", "type": "time"},
            {"code": "active_mwh", "label": "Active energy (MWh)", "type": "number"},
            {"code": "apparent_mvah", "label": "Apparent energy (MVAH)", "type": "number"},
            {"code": "rate_per_unit", "label": "Rate (Rs per unit)", "type": "number"},
            {"code": "md_kw", "label": "Maximum demand (kW)", "type": "number"},
            {"code": "md_kva", "label": "Maximum demand (kVA)", "type": "number"},
            {"code": "freq_hz", "label": "Frequency (Hz)", "type": "number"},
            {"code": "v_ry", "label": "Line voltage R-Y", "type": "number"},
            {"code": "v_yb", "label": "Line voltage Y-B", "type": "number"},
            {"code": "v_br", "label": "Line voltage B-R", "type": "number"},
            {"code": "v_rn", "label": "Phase voltage R-N", "type": "number"},
            {"code": "v_yn", "label": "Phase voltage Y-N", "type": "number"},
            {"code": "v_bn", "label": "Phase voltage B-N", "type": "number"},
            {"code": "remarks", "label": "Remarks", "type": "text"},
        ]
    if mode == "spare":
        return [
            {"code": "part_name", "label": "Part name / description", "type": "text"},
            {"code": "part_code", "label": "Part code / number", "type": "text"},
            {"code": "machine", "label": "Machine / equipment it fits", "type": "text"},
            {"code": "manufacturer", "label": "Manufacturer / brand", "type": "text"},
            {"code": "unit", "label": "Unit (No, Set, Mtr, Ltr)", "type": "text"},
            {"code": "supplier", "label": "Supplier / vendor name", "type": "text"},
            {"code": "store_location", "label": "Store / rack / bin location", "type": "text"},
            {"code": "unit_price", "label": "Unit price / rate (number only)", "type": "number"},
            {"code": "opening_qty", "label": "Quantity", "type": "number"},
            {"code": "min_stock_level", "label": "Minimum stock level", "type": "number"},
        ]
    a = db.get(MaintAsset, asset_id) if asset_id else None
    if mode == "event":
        return [
            {"code": "event_date", "label": "Date", "type": "date"},
            {"code": "category", "label": "Category (one of: Breakdown, Scheduled PM, Unscheduled PM)", "type": "text"},
            {"code": "complaint", "label": "Complaint / problem", "type": "text"},
            {"code": "cause", "label": "Cause of failure", "type": "text"},
            {"code": "action", "label": "Action taken", "type": "text"},
            {"code": "parts", "label": "Parts used", "type": "text"},
            {"code": "cost", "label": "Cost (number only)", "type": "number"},
            {"code": "meter_at_event", "label": "Meter reading (number)", "type": "number"},
            {"code": "operator", "label": "Operator name", "type": "text"},
            {"code": "repaired_by", "label": "Repaired by (name)", "type": "text"},
        ]
    params = ((a.machine_type.reading_params if (a and a.machine_type) else []) or [])
    flds = [{"code": "reading_date", "label": "Date", "type": "date"},
            {"code": "start_time", "label": "Start time", "type": "time"},
            {"code": "end_time", "label": "End time", "type": "time"}]
    for p in params:
        if p.get("derived"):
            continue
        lbl = p.get("label", p["code"]) + ((" (" + p["unit"] + ")") if p.get("unit") else "")
        flds.append({"code": p["code"], "label": lbl, "type": "number"})
    return flds


@router.post("/api/ocr/extract")
async def api_ocr_extract(payload: OcrIn, user: Employee = Depends(get_current_user),
                          db: Session = Depends(get_db)):
    """Read a photo of a handwritten log or a machine/HMI screen and return the
    values mapped to this asset's form fields (vision model). Nothing is saved;
    the UI pre-fills the form for the user to verify."""
    _guard(db, user)
    import json as _json
    import re as _re
    import httpx
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        raise HTTPException(400, "Scan is not configured yet — set ANTHROPIC_API_KEY on the server.")
    a = db.get(MaintAsset, payload.asset_id) if payload.asset_id else None
    if payload.mode not in ("eb", "spare") and not a:
        raise HTTPException(400, "Unknown asset")
    fields = _ocr_fields_for(db, payload.asset_id, payload.mode)

    raw_imgs = payload.images if payload.images else ([payload.image] if payload.image else [])
    raw_imgs = [x for x in raw_imgs if x][:6]   # cap to keep cost/latency sane
    if not raw_imgs:
        raise HTTPException(400, "No image received")
    image_blocks = []
    for im in raw_imgs:
        media = "image/jpeg"
        if im.startswith("data:"):
            head, _, b64 = im.partition(",")
            if ";base64" in head:
                media = head[5:head.index(";")]
            im = b64
        image_blocks.append({"type": "image",
                             "source": {"type": "base64", "media_type": media, "data": im}})

    field_lines = "\n".join(f'- {f["code"]}: {f["label"]} [{f["type"]}]' for f in fields)
    if payload.mode == "spare":
        subject = ("of a spare-part label, box, nameplate, purchase bill or inventory "
                   "sheet — read the part name, part/catalogue number, the machine it fits, "
                   "manufacturer/brand, unit, supplier/vendor, price and quantity")
    elif a:
        subject = f"for asset {a.asset_code} ({a.description or ''})"
    else:
        subject = "of an electricity (EB) energy meter / power-analyser display or logbook"
    if payload.mode == "spare":
        lead = (f"You are reading one or more photos {subject}. "
                "The photos are of the SAME spare part; combine the values across all of them into one result. ")
    else:
        lead = (f"You are reading one or more photos of a maintenance log sheet or machine/HMI display screens "
                f"{subject}. "
                "The photos are of the SAME machine; combine the values across all of them into one result. ")
    prompt = (
        lead +
        "Extract ONLY the values that are clearly visible. "
        "Return a single JSON object whose keys are the field codes listed below and whose "
        "values are what you read. Omit any field you cannot read confidently — do NOT guess. "
        "Dates as YYYY-MM-DD, times as HH:MM (24-hour), numbers as plain numbers without units.\n\n"
        "Fields:\n" + field_lines + "\n\nReturn ONLY the JSON object, nothing else."
    )
    body = {
        "model": OCR_MODEL, "max_tokens": 1024,
        "messages": [{"role": "user", "content": image_blocks + [
            {"type": "text", "text": prompt},
        ]}],
    }
    try:
        async with httpx.AsyncClient(timeout=60) as cx:
            r = await cx.post("https://api.anthropic.com/v1/messages", json=body,
                              headers={"x-api-key": key, "anthropic-version": "2023-06-01",
                                       "content-type": "application/json"})
    except Exception as e:
        raise HTTPException(502, f"Scan service could not be reached: {e}")
    if r.status_code != 200:
        log.error("[maint] OCR API %s: %s", r.status_code, r.text[:300])
        raise HTTPException(502, f"Scan service error ({r.status_code}). Check the model name / API key.")
    try:
        data = r.json()
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()
    except Exception:
        raise HTTPException(502, "Scan service returned an unexpected response.")

    parsed = {}
    m = _re.search(r"\{.*\}", text, _re.S)
    if m:
        try:
            parsed = _json.loads(m.group(0))
        except Exception:
            parsed = {}
    codes = {f["code"]: f["type"] for f in fields}
    out = {}
    for k, v in (parsed.items() if isinstance(parsed, dict) else []):
        if k not in codes or v in (None, "", []):
            continue
        if codes[k] == "number":
            try:
                fv = float(str(v).replace(",", "").strip())
                out[k] = int(fv) if fv.is_integer() else fv
            except Exception:
                continue
        else:
            out[k] = str(v).strip()
    return {"fields": out, "mode": payload.mode, "read": len(out)}


@router.get("/api/meta")
def api_meta(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    types = [{"id": t.id, "key": t.key, "name": t.name,
              "reading_params": t.reading_params, "meter_param": t.meter_param}
             for t in db.query(MaintMachineType).order_by(MaintMachineType.name).all()]
    locations = sorted(r[0] for r in db.query(MaintAsset.location)
                       .filter(MaintAsset.location.isnot(None)).distinct().all() if r[0])
    team = [{"id": p.id, "name": p.name} for p in
            db.query(PlantLabour).filter(PlantLabour.active.is_(True))
            .order_by(PlantLabour.name).all()]
    return {"types": types, "locations": locations, "team": team}


# ------------------------------------------------------------------ assets

@router.get("/api/assets")
def api_assets(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    rows = db.query(MaintAsset).order_by(MaintAsset.asset_code).all()
    return [_asset_json(a) for a in rows]


@router.post("/api/assets")
def api_create_asset(payload: AssetIn, user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    _guard(db, user)
    code = (payload.asset_code or "").strip()
    if not code:
        raise HTTPException(400, "Asset code is required")
    if db.query(MaintAsset).filter_by(asset_code=code).first():
        raise HTTPException(400, f"Asset code {code} already exists")
    a = MaintAsset(asset_code=code)
    _apply(a, payload)
    db.add(a); db.commit(); db.refresh(a)
    return _asset_json(a)


@router.put("/api/assets/{asset_id}")
def api_update_asset(asset_id: int, payload: AssetIn,
                     user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    _guard(db, user)
    a = db.get(MaintAsset, asset_id)
    if not a:
        raise HTTPException(404, "Asset not found")
    new_code = (payload.asset_code or "").strip()
    if not new_code:
        raise HTTPException(400, "Asset code is required")
    if new_code != a.asset_code and db.query(MaintAsset).filter_by(asset_code=new_code).first():
        raise HTTPException(400, f"Asset code {new_code} already exists")
    a.asset_code = new_code
    _apply(a, payload)
    db.commit(); db.refresh(a)
    return _asset_json(a)


@router.post("/api/assets/{asset_id}/toggle")
def api_toggle_asset(asset_id: int, user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    _guard(db, user)
    a = db.get(MaintAsset, asset_id)
    if not a:
        raise HTTPException(404, "Asset not found")
    a.active = not a.active
    db.commit()
    return {"id": a.id, "active": a.active}


# ------------------------------------------------------------------ events

VALID_CATEGORIES = {"Breakdown", "Scheduled PM", "Unscheduled PM"}


def _pdt(s):
    if not s:
        return None
    s = s.replace("T", " ").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def _event_json(e: MaintEvent):
    return {
        "id": e.id, "asset_id": e.asset_id,
        "asset_code": e.asset.asset_code if e.asset else None,
        "asset_description": e.asset.description if e.asset else None,
        "event_date": _iso(e.event_date), "category": e.category, "status": e.status,
        "reported_at": e.reported_at.isoformat(timespec="minutes") if e.reported_at else None,
        "restored_at": e.restored_at.isoformat(timespec="minutes") if e.restored_at else None,
        "start_time": e.start_time, "end_time": e.end_time,
        "downtime_hrs": e.downtime_hrs, "complaint": e.complaint, "cause": e.cause,
        "ref_no": e.ref_no,
        "action": e.action, "parts": e.parts, "parts_detail": e.parts_detail or [],
        "cost": e.cost,
        "meter_at_event": e.meter_at_event,
        "attended_by_id": e.attended_by_id, "verified_by_id": e.verified_by_id,
        "attended_by_name": e.attended_by.name if e.attended_by else None,
        "verified_by_name": e.verified_by.name if e.verified_by else None,
        "operator": e.operator, "repaired_by": e.repaired_by,
        "remarks": e.remarks,
    }


class EventIn(BaseModel):
    asset_id: int
    event_date: str
    category: str
    status: str | None = None
    reported_at: str | None = None
    restored_at: str | None = None
    start_time: str | None = None
    end_time: str | None = None
    complaint: str | None = None
    cause: str | None = None
    action: str | None = None
    parts: str | None = None
    parts_detail: list | None = None   # [{part_id, qty}] issued from spare parts
    cost: float | None = None
    meter_at_event: float | None = None
    attended_by_id: int | None = None
    verified_by_id: int | None = None
    operator: str | None = None
    repaired_by: str | None = None
    remarks: str | None = None


def _norm_parts_detail(raw):
    """Clean the incoming [{part_id, qty}] list: drop blanks, coerce types."""
    out = []
    for it in (raw or []):
        try:
            pid = int(it.get("part_id"))
            qty = float(it.get("qty") or 0)
        except (TypeError, ValueError, AttributeError):
            continue
        if pid and qty:
            out.append({"part_id": pid, "qty": qty})
    return out


def _detail_map(detail):
    m = {}
    for it in (detail or []):
        pid = int(it["part_id"]); m[pid] = m.get(pid, 0) + float(it["qty"])
    return m


def _reconcile_part_stock(db: Session, old_detail, new_detail):
    """Apply the change in parts used to the spare-parts inventory.

    Issuing a part increases its qty_out (so current stock falls). On edit we
    apply only the DELTA between the previously-saved usage and the new usage,
    so stock is never double-counted and reducing/removing a part restores it.
    Fires the spare-parts reorder alert when a part crosses its minimum.
    """
    from .spares import _check_reorder_alert
    om, nm = _detail_map(old_detail), _detail_map(new_detail)
    for pid in set(om) | set(nm):
        delta = nm.get(pid, 0) - om.get(pid, 0)
        if not delta:
            continue
        part = db.get(MaintSparePart, pid)
        if not part:
            continue
        part.qty_out = (part.qty_out or 0) + delta   # +delta issued, -delta returned
        db.commit()
        try:
            _check_reorder_alert(db, part)
        except Exception:
            log.warning("[maint] reorder check failed for part %s", pid, exc_info=True)


def _apply_event(e: MaintEvent, p: EventIn):
    e.asset_id = p.asset_id
    e.event_date = _pdate(p.event_date)
    e.category = p.category
    if p.category == "Breakdown":
        e.status = p.status or "Open"
        e.reported_at = _pdt(p.reported_at)
        e.restored_at = _pdt(p.restored_at)
        if e.reported_at and e.restored_at:
            e.downtime_hrs = round((e.restored_at - e.reported_at).total_seconds() / 3600, 2)
        else:
            e.downtime_hrs = None
    else:
        e.status = p.status   # Pending / Completed for PM work orders
        e.reported_at = None
        e.restored_at = None
        e.downtime_hrs = None
    e.complaint = p.complaint
    e.cause = p.cause
    e.action = p.action
    e.parts = p.parts
    e.parts_detail = _norm_parts_detail(p.parts_detail)
    e.cost = p.cost
    e.meter_at_event = p.meter_at_event
    e.attended_by_id = p.attended_by_id
    e.verified_by_id = p.verified_by_id
    e.operator = (p.operator or "").strip() or None
    e.repaired_by = (p.repaired_by or "").strip() or None
    e.start_time = (p.start_time or "").strip() or None
    e.end_time = (p.end_time or "").strip() or None
    e.remarks = p.remarks


@router.get("/api/events")
def api_events(asset_id: int | None = None, category: str | None = None,
               status: str | None = None, limit: int = 300,
               user: Employee = Depends(get_current_user),
               db: Session = Depends(get_db)):
    _guard(db, user)
    qy = db.query(MaintEvent)
    if asset_id:
        qy = qy.filter(MaintEvent.asset_id == asset_id)
    if category:
        qy = qy.filter(MaintEvent.category == category)
    if status:
        qy = qy.filter(MaintEvent.status == status)
    rows = qy.order_by(MaintEvent.event_date.desc(), MaintEvent.id.desc()).limit(limit).all()
    return [_event_json(e) for e in rows]


@router.post("/api/events")
def api_create_event(payload: EventIn, user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    _guard(db, user)
    if payload.category not in VALID_CATEGORIES:
        raise HTTPException(400, "Invalid category")
    if not db.get(MaintAsset, payload.asset_id):
        raise HTTPException(400, "Unknown asset")
    if not _pdate(payload.event_date):
        raise HTTPException(400, "Event date is required (YYYY-MM-DD)")
    e = MaintEvent(asset_id=payload.asset_id)
    _apply_event(e, payload)
    db.add(e); db.commit(); db.refresh(e)
    _reconcile_part_stock(db, [], e.parts_detail or [])
    return _event_json(e)


@router.put("/api/events/{event_id}")
def api_update_event(event_id: int, payload: EventIn,
                     user: Employee = Depends(get_current_user),
                     db: Session = Depends(get_db)):
    _guard(db, user)
    e = db.get(MaintEvent, event_id)
    if not e:
        raise HTTPException(404, "Event not found")
    if payload.category not in VALID_CATEGORIES:
        raise HTTPException(400, "Invalid category")
    if not _pdate(payload.event_date):
        raise HTTPException(400, "Event date is required (YYYY-MM-DD)")
    old_detail = list(e.parts_detail or [])   # capture before overwrite for the delta
    _apply_event(e, payload)
    if (e.category in ("Scheduled PM", "Unscheduled PM") and e.pm_plan_id
            and e.status == "Completed"):
        _plan = db.get(MaintPMPlan, e.pm_plan_id)
        if _plan:
            _plan.last_done_date = e.event_date or _ist_today()
            _plan.last_done_meter = _latest_meter(db, _plan.asset_id)
    db.commit(); db.refresh(e)
    _reconcile_part_stock(db, old_detail, e.parts_detail or [])
    return _event_json(e)


# ------------------------------------------------------------------ readings

def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _reading_json(r: MaintReading):
    return {
        "id": r.id, "asset_id": r.asset_id,
        "asset_code": r.asset.asset_code if r.asset else None,
        "reading_date": _iso(r.reading_date), "start_time": r.start_time,
        "end_time": r.end_time, "values": r.values or {},
        "meter_value": r.meter_value, "diff": r.diff,
        "remarks": r.remarks, "entered_by": r.entered_by,
    }


class ReadingIn(BaseModel):
    asset_id: int
    reading_date: str
    start_time: str | None = None
    end_time: str | None = None
    values: dict = {}
    remarks: str | None = None


def _asset_meter_param(db: Session, asset_id: int):
    a = db.get(MaintAsset, asset_id)
    return a.machine_type.meter_param if (a and a.machine_type) else None


def _recompute_readings(db: Session, asset_id: int, meter_param):
    """Recompute meter_value + diff for every reading of an asset, in true
    chronological order (date, then time, then entry order). DB-agnostic."""
    rows = db.query(MaintReading).filter(MaintReading.asset_id == asset_id).all()
    rows.sort(key=lambda r: (r.reading_date, r.start_time or "", r.id))
    prev = None
    for r in rows:
        m = _num((r.values or {}).get(meter_param)) if meter_param else None
        r.meter_value = m
        r.diff = round(m - prev, 2) if (m is not None and prev is not None) else None
        if m is not None:
            prev = m


def _clock_minutes(start, end):
    """Minutes between two HH:MM clock strings (crosses midnight if end < start)."""
    def _m(s):
        try:
            h, mi = str(s).split(":")[:2]
            return int(h) * 60 + int(mi)
        except Exception:
            return None
    a, b = _m(start), _m(end)
    if a is None or b is None:
        return None
    d = b - a
    return d + 1440 if d < 0 else d


def _reading_compute(db: Session, asset_id: int):
    """Enrich readings with a per-param PER-DAY value: diff-from-previous for
    cumulative params, within-row difference for derived diff_of params, mean of
    per-day values for derived avg_of params, and the raw value otherwise."""
    a = db.get(MaintAsset, asset_id)
    params = ((a.machine_type.reading_params if (a and a.machine_type) else []) or [])
    rows = db.query(MaintReading).filter(MaintReading.asset_id == asset_id).all()
    rows.sort(key=lambda r: (r.reading_date, r.start_time or "", r.id))
    prev = {}
    prev_raw = {}   # last raw value seen per code (for prev_of / delta_of / running_of)
    run = {}        # running cumulative per running_of param
    out = []
    for r in rows:
        raw = {k: _num(v) for k, v in (r.values or {}).items()}
        day = {}
        for p in params:                      # non-derived first
            if p.get("derived"):
                continue
            c = p["code"]
            v = raw.get(c)
            if p.get("cumulative"):
                pv = prev.get(c)
                day[c] = round(v - pv, 2) if (v is not None and pv is not None) else None
            else:
                day[c] = v
        for p in params:                      # derived after
            if not p.get("derived"):
                continue
            c = p["code"]
            if p.get("avg_of"):
                vv = [day.get(x) for x in p["avg_of"] if day.get(x) is not None]
                day[c] = round(sum(vv) / len(vv), 2) if vv else None
            elif p.get("diff_of"):
                hi, lo = p["diff_of"][0], p["diff_of"][1]
                day[c] = (round(raw.get(hi) - raw.get(lo), 2)
                          if (raw.get(hi) is not None and raw.get(lo) is not None) else None)
            elif p.get("scale_of"):
                base = day.get(p["scale_of"])
                day[c] = round(base * (p.get("factor") or 1), 2) if base is not None else None
            elif p.get("duration"):
                day[c] = _clock_minutes(r.start_time, r.end_time)
            elif p.get("prev_of"):
                day[c] = prev_raw.get(p["prev_of"])
            elif p.get("delta_of"):
                b = p["delta_of"]
                cur, pv = raw.get(b), prev_raw.get(b)
                day[c] = round(cur - pv, 2) if (cur is not None and pv is not None) else None
            elif p.get("running_of"):
                b = p["running_of"]
                cur, pv = raw.get(b), prev_raw.get(b)
                d = (cur - pv) if (cur is not None and pv is not None) else None
                if d is not None:
                    run[c] = round(run.get(c, 0.0) + d, 2)
                day[c] = run.get(c)
            else:
                day[c] = None
        for p in params:
            if p.get("cumulative") and raw.get(p["code"]) is not None:
                prev[p["code"]] = raw[p["code"]]
        for k, v in raw.items():
            if v is not None:
                prev_raw[k] = v
        out.append({"id": r.id, "asset_id": r.asset_id,
                    "reading_date": _iso(r.reading_date), "start_time": r.start_time,
                    "end_time": r.end_time, "values": r.values or {}, "day": day,
                    "remarks": r.remarks, "entered_by": r.entered_by})
    return out, params


def _agg_mode(p):
    if p.get("cumulative"):
        return "sum"
    if p.get("agg") in ("sum", "avg"):
        return p["agg"]
    if p.get("derived") and p.get("avg_of"):
        return "avg_of"
    return None


@router.get("/api/readings")
def api_readings(asset_id: int, user: Employee = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    _guard(db, user)
    out, _ = _reading_compute(db, asset_id)
    return list(reversed(out))


@router.get("/api/readings/diagnostic")
def api_readings_diagnostic(code: str = "", user: Employee = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    """Read-only: what readings/fields each machine actually has in the DB.
    ?code=M061 narrows to one asset; otherwise shows all with any readings."""
    q = db.query(MaintAsset)
    if code:
        q = q.filter(MaintAsset.asset_code.in_([c.strip() for c in code.split(",")]))
    rows = []
    for a in q.order_by(MaintAsset.asset_code).all():
        reads = (db.query(MaintReading).filter(MaintReading.asset_id == a.id)
                 .order_by(MaintReading.reading_date).all())
        keys = []
        for r in reads:
            for k in (r.values or {}):
                if k not in keys:
                    keys.append(k)
        if not code and not reads:
            continue
        t = a.machine_type
        rows.append({
            "asset_code": a.asset_code, "description": a.description,
            "type_key": t.key if t else None,
            "type_param_codes": [p.get("code") for p in (t.reading_params if t else [])],
            "reading_count": len(reads),
            "value_keys_in_data": keys,
            "first_date": _iso(reads[0].reading_date) if reads else None,
            "last_date": _iso(reads[-1].reading_date) if reads else None,
            "last_values": (reads[-1].values if reads else None),
        })
    return {"assets": rows}


_POWER_CODES = {"present_kwh", "previous_kwh", "difference", "cumulative"}


@router.get("/api/readings/excel")
def api_readings_excel(asset_id: int, view: str = "production",
                       date_from: str = "", date_to: str = "",
                       user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """Download the reading history (production or power view) as Excel,
    optionally limited to a date range."""
    _guard(db, user)
    import io
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    a = db.get(MaintAsset, asset_id)
    out, params = _reading_compute(db, asset_id)
    if view == "power":
        cols = [p for p in params if p.get("code") in _POWER_CODES]
    else:
        cols = [p for p in params if p.get("code") not in _POWER_CODES]

    def _keep(d):
        d = d or ""
        if date_from and d < date_from:
            return False
        if date_to and d > date_to:
            return False
        return True
    rows = [r for r in out if _keep(r["reading_date"])]

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = ("Power" if view == "power" else "Production") + " readings"
    headers = ["Date", "Time"] + [
        (p.get("label") or p["code"]) + (f" ({p['unit']})" if p.get("unit") else "")
        for p in cols]
    ws.append(headers)
    navy = PatternFill("solid", fgColor="0A2B66")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = navy
        c.alignment = Alignment(horizontal="center", vertical="center")
    for r in rows:
        t = (r.get("start_time") or "") + (("-" + r["end_time"]) if r.get("end_time") else "")
        line = [r["reading_date"], t] + [r["day"].get(p["code"]) for p in cols]
        ws.append(line)
    for i, h in enumerate(headers, 1):
        ws.column_dimensions[get_column_letter(i)].width = max(12, len(str(h)) + 2)
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    name = f"{(a.asset_code if a else 'machine')}_{view}_readings.xlsx"
    return Response(content=buf.getvalue(), media_type=_XLSX_MIME,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@router.get("/api/readings/latest")
def api_readings_latest(user: Employee = Depends(get_current_user),
                        db: Session = Depends(get_db)):
    """Most recent reading for every metered machine (one row per machine)."""
    _guard(db, user)
    rows = []
    for a in db.query(MaintAsset).all():
        t = a.machine_type
        params = ((t.reading_params if t else None) or [])
        if not params:
            continue
        last = (db.query(MaintReading).filter(MaintReading.asset_id == a.id)
                .order_by(MaintReading.reading_date.desc(), MaintReading.id.desc())
                .first())
        rows.append({
            "asset_id": a.id, "asset_code": a.asset_code,
            "description": a.description, "params": params,
            "last": _reading_json(last) if last else None,
        })
    rows.sort(key=lambda r: (r["last"] is None, r["asset_code"] or ""))
    return {"rows": rows}


@router.get("/api/readings/monthly")
def api_readings_monthly(asset_id: int, user: Employee = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    _guard(db, user)
    from collections import OrderedDict
    out, params = _reading_compute(db, asset_id)
    months = OrderedDict()
    for r in out:
        key = (r["reading_date"] or "")[:7]
        if not key:
            continue
        g = months.setdefault(key, {"days": 0, "sum": {}, "n": {}})
        g["days"] += 1
        for p in params:
            if _agg_mode(p) in (None, "avg_of"):
                continue
            c = p["code"]
            dv = r["day"].get(c)
            if dv is None:
                continue
            g["sum"][c] = g["sum"].get(c, 0.0) + dv
            g["n"][c] = g["n"].get(c, 0) + 1
    result = []
    for k, g in reversed(list(months.items())):
        vals = {}
        for p in params:
            mode = _agg_mode(p)
            c = p["code"]
            if mode == "sum" and c in g["sum"]:
                vals[c] = round(g["sum"][c], 2)
            elif mode == "avg" and g["n"].get(c):
                vals[c] = round(g["sum"][c] / g["n"][c], 2)
            elif mode == "avg_of":
                comps = [g["sum"].get(x) for x in p["avg_of"] if x in g["sum"]]
                if comps:
                    vals[c] = round(sum(comps) / len(comps), 2)
        result.append({"month": k, "days": g["days"], "values": vals})
    return result


@router.post("/api/readings")
def api_create_reading(payload: ReadingIn, user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard(db, user)
    if not db.get(MaintAsset, payload.asset_id):
        raise HTTPException(400, "Unknown asset")
    if not _pdate(payload.reading_date):
        raise HTTPException(400, "Reading date is required (YYYY-MM-DD)")
    r = MaintReading(asset_id=payload.asset_id, reading_date=_pdate(payload.reading_date),
                     start_time=(payload.start_time or None), end_time=(payload.end_time or None),
                     values=payload.values or {}, remarks=payload.remarks,
                     entered_by=getattr(user, "name", None))
    db.add(r); db.flush()
    _recompute_readings(db, payload.asset_id, _asset_meter_param(db, payload.asset_id))
    db.commit(); db.refresh(r)
    return _reading_json(r)


@router.put("/api/readings/{reading_id}")
def api_update_reading(reading_id: int, payload: ReadingIn,
                       user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard(db, user)
    r = db.get(MaintReading, reading_id)
    if not r:
        raise HTTPException(404, "Reading not found")
    if not _pdate(payload.reading_date):
        raise HTTPException(400, "Reading date is required (YYYY-MM-DD)")
    r.reading_date = _pdate(payload.reading_date)
    r.start_time = payload.start_time or None
    r.end_time = payload.end_time or None
    r.values = payload.values or {}
    r.remarks = payload.remarks
    db.flush()
    _recompute_readings(db, r.asset_id, _asset_meter_param(db, r.asset_id))
    db.commit(); db.refresh(r)
    return _reading_json(r)


@router.delete("/api/readings/{reading_id}")
def api_delete_reading(reading_id: int, user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard(db, user)
    r = db.get(MaintReading, reading_id)
    if not r:
        raise HTTPException(404, "Reading not found")
    asset_id = r.asset_id
    db.delete(r); db.flush()
    _recompute_readings(db, asset_id, _asset_meter_param(db, asset_id))
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ PM plans

def _latest_meter(db: Session, asset_id: int):
    rows = db.query(MaintReading).filter(MaintReading.asset_id == asset_id).all()
    rows.sort(key=lambda r: (r.reading_date, r.start_time or "", r.id))
    for r in reversed(rows):
        if r.meter_value is not None:
            return r.meter_value
    return None


_QUARTER_GROUPS = ([1, 4, 7, 10], [2, 5, 8, 11], [3, 6, 9, 12])
_WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _load_holidays(db: Session):
    return {h.holiday_date for h in db.query(MaintHoliday).all()}


def _is_off(d, holidays):
    return d.weekday() == 6 or d in holidays   # Sunday = 6


def _roll_forward(d, holidays):
    guard = 0
    while _is_off(d, holidays) and guard < 60:
        d += timedelta(days=1)
        guard += 1
    return d


def _clamp_dom(y, m, dom):
    last = calendar.monthrange(y, m)[1]
    return date(y, m, min(dom, last))


def _add_month(y, m):
    return (y + 1, 1) if m == 12 else (y, m + 1)


def _next_occurrence(p, after, holidays):
    """Next scheduled occurrence on/after `after`, rolled off Sundays & holidays.
    None if past end_date or the schedule is incomplete."""
    sd = p.start_date or date.today()
    start = after if after > sd else sd
    f = p.frequency
    occ = None
    if f == "daily":
        occ = _roll_forward(start, holidays)
    elif f == "weekly":
        wds = set(p.weekdays or [])
        if not wds:
            return None
        d = start
        for _ in range(14):
            if d.weekday() in wds:
                occ = _roll_forward(d, holidays)
                break
            d += timedelta(days=1)
    elif f == "monthly":
        dom = p.day_of_month or 1
        y, m = start.year, start.month
        occ = _roll_forward(_clamp_dom(y, m, dom), holidays)
        if occ < start:
            y, m = _add_month(y, m)
            occ = _roll_forward(_clamp_dom(y, m, dom), holidays)
    elif f == "quarterly":
        months = sorted(p.quarter_months or [])
        if not months:
            return None
        dom = (p.start_date or date.today()).day
        cands = []
        for yy in (start.year, start.year + 1):
            for mm in months:
                c = _roll_forward(_clamp_dom(yy, mm, dom), holidays)
                if c >= start:
                    cands.append(c)
        occ = min(cands) if cands else None
    if occ and p.end_date and occ > p.end_date:
        return None
    return occ


def _schedule_label(p):
    f = p.frequency
    if f == "daily":
        return "Daily (working days)"
    if f == "weekly":
        return "Weekly (" + ", ".join(_WD[w] for w in sorted(p.weekdays or [])) + ")"
    if f == "monthly":
        return f"Monthly (day {p.day_of_month})"
    if f == "quarterly":
        months = sorted(p.quarter_months or [])
        dom = p.start_date.day if p.start_date else "?"
        return "Quarterly (" + "/".join(calendar.month_abbr[m] for m in months) + f", day {dom})"
    return f or "—"


def _plan_json(db: Session, p: MaintPMPlan, holidays=None):
    if holidays is None:
        holidays = _load_holidays(db)
    today = date.today()
    after = (p.last_done_date + timedelta(days=1)) if p.last_done_date else (p.start_date or today)
    nxt = _next_occurrence(p, after, holidays)
    cur = _latest_meter(db, p.asset_id)
    ndm = (p.last_done_meter + p.interval_meter) if (p.last_done_meter is not None and p.interval_meter) else None
    due_date = bool(nxt and today >= nxt)
    due_meter = bool(ndm is not None and cur is not None and cur >= ndm)
    a = db.get(MaintAsset, p.asset_id)
    return {
        "id": p.id, "asset_id": p.asset_id,
        "asset_code": a.asset_code if a else None,
        "asset_description": a.description if a else None,
        "task": p.task, "frequency": p.frequency, "weekdays": p.weekdays,
        "day_of_month": p.day_of_month, "quarter_months": p.quarter_months,
        "start_date": _iso(p.start_date), "end_date": _iso(p.end_date),
        "schedule_label": _schedule_label(p), "interval_meter": p.interval_meter,
        "last_done_date": _iso(p.last_done_date), "last_done_meter": p.last_done_meter,
        "next_due_date": _iso(nxt), "next_due_meter": ndm, "current_meter": cur,
        "due": bool(due_date or due_meter), "due_date": due_date, "due_meter": due_meter,
        "never_done": p.last_done_date is None,
        "days_overdue": (today - nxt).days if (nxt and today >= nxt) else None,
        "meter_remaining": round(ndm - cur, 2) if (ndm is not None and cur is not None) else None,
        "active": p.active,
    }


class ChecklistItemIn(BaseModel):
    check_point: str
    standard: str | None = None
    frequency: str | None = "M"


class PMPlanIn(BaseModel):
    asset_id: int
    task: str
    frequency: str
    weekdays: list[int] | None = None
    day_of_month: int | None = None
    quarter_months: list[int] | None = None
    start_date: str | None = None
    end_date: str | None = None
    interval_meter: float | None = None
    active: bool = True
    # Optional PM check points for this plan's machine (used by the PM check
    # sheet). When present, they REPLACE that machine's check points. Omit the
    # field entirely to leave the existing checklist untouched.
    checklist: list[ChecklistItemIn] | None = None


class PMDoneIn(BaseModel):
    done_date: str | None = None
    attended_by_id: int | None = None
    verified_by_id: int | None = None
    remarks: str | None = None


def _validate_plan(payload: PMPlanIn):
    if not (payload.task or "").strip():
        raise HTTPException(400, "Task is required")
    if payload.frequency not in ("daily", "weekly", "monthly", "quarterly"):
        raise HTTPException(400, "Choose a frequency")
    if not _pdate(payload.start_date):
        raise HTTPException(400, "Start date is required")
    if payload.frequency == "weekly" and not payload.weekdays:
        raise HTTPException(400, "Select at least one weekday")
    if payload.frequency == "monthly" and not (payload.day_of_month and 1 <= payload.day_of_month <= 31):
        raise HTTPException(400, "Enter a day of month (1-31)")
    if payload.frequency == "quarterly" and sorted(payload.quarter_months or []) not in [list(g) for g in _QUARTER_GROUPS]:
        raise HTTPException(400, "Choose a valid quarter group")


def _machine_key_for_asset(db: Session, asset: MaintAsset) -> str:
    """The check-sheet 'machine' string this asset belongs to. Reuses an existing
    checklist machine when the asset description matches one (so edits land on the
    same checklist every unit shares); otherwise falls back to the description."""
    nd = _norm_machine(asset.description)
    if nd:
        for (m,) in db.query(MaintPmChecklistItem.machine).distinct().all():
            nm = _norm_machine(m)
            if nm and (nm in nd or nd in nm):
                return m
    return asset.description


def _apply_checklist(db: Session, asset: MaintAsset, items: list[ChecklistItemIn]):
    """Replace the machine's PM check points with the submitted set."""
    machine = _machine_key_for_asset(db, asset)
    db.query(MaintPmChecklistItem).filter(MaintPmChecklistItem.machine == machine).delete()
    for i, it in enumerate(items, start=1):
        cp = (it.check_point or "").strip()
        if not cp:
            continue
        freq = (it.frequency or "M").upper()[:4] or "M"
        db.add(MaintPmChecklistItem(
            machine=machine, sn=i, check_point=cp,
            standard=(it.standard or "").strip() or None,
            frequency=freq, sort_order=i, active=True))


def _apply_plan(p: MaintPMPlan, payload: PMPlanIn):
    p.asset_id = payload.asset_id
    p.task = (payload.task or "").strip()
    p.frequency = payload.frequency
    p.weekdays = payload.weekdays or None
    p.day_of_month = payload.day_of_month
    p.quarter_months = payload.quarter_months or None
    p.start_date = _pdate(payload.start_date) or date.today()
    p.end_date = _pdate(payload.end_date)
    p.interval_meter = payload.interval_meter
    p.interval_days = None
    p.active = payload.active


@router.get("/api/pm-plans")
def api_pm_plans(asset_id: int | None = None, user: Employee = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    _guard(db, user)
    qy = db.query(MaintPMPlan)
    if asset_id:
        qy = qy.filter(MaintPMPlan.asset_id == asset_id)
    out = [_plan_json(db, p) for p in qy.all()]
    out.sort(key=lambda x: (not x["due"], not x["never_done"], x["next_due_date"] or "9999-12-31"))
    return out


@router.post("/api/pm-plans")
def api_create_plan(payload: PMPlanIn, user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    _guard(db, user)
    if not db.get(MaintAsset, payload.asset_id):
        raise HTTPException(400, "Unknown asset")
    _validate_plan(payload)
    p = MaintPMPlan(asset_id=payload.asset_id)
    _apply_plan(p, payload)
    db.add(p); db.commit(); db.refresh(p)
    if payload.checklist:   # only replace when rows are supplied (never wipe on empty)
        _apply_checklist(db, db.get(MaintAsset, payload.asset_id), payload.checklist)
        db.commit()
    materialize_due_pm(db)
    return _plan_json(db, p)


@router.put("/api/pm-plans/{plan_id}")
def api_update_plan(plan_id: int, payload: PMPlanIn,
                    user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    _guard(db, user)
    p = db.get(MaintPMPlan, plan_id)
    if not p:
        raise HTTPException(404, "Plan not found")
    _validate_plan(payload)
    _apply_plan(p, payload)
    db.commit(); db.refresh(p)
    if payload.checklist:   # only replace when rows are supplied (never wipe on empty)
        _apply_checklist(db, db.get(MaintAsset, payload.asset_id), payload.checklist)
        db.commit()
    materialize_due_pm(db)
    return _plan_json(db, p)


@router.get("/api/pm-plans/asset-checklist")
def api_plan_asset_checklist(asset_id: int, user: Employee = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    """Existing PM check points for an asset's machine — used to pre-fill the
    checklist editor in the Add/Edit plan modal."""
    _guard(db, user)
    a = db.get(MaintAsset, asset_id)
    if not a:
        raise HTTPException(404, "Unknown asset")
    machine = _machine_key_for_asset(db, a)
    items = (db.query(MaintPmChecklistItem)
             .filter(MaintPmChecklistItem.machine == machine,
                     MaintPmChecklistItem.active == True)  # noqa: E712
             .order_by(MaintPmChecklistItem.sort_order, MaintPmChecklistItem.sn).all())
    return {"machine": machine,
            "checklist": [{"check_point": i.check_point, "standard": i.standard,
                           "frequency": i.frequency or "M"} for i in items]}


@router.delete("/api/pm-plans/{plan_id}")
def api_delete_plan(plan_id: int, user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    _guard(db, user)
    p = db.get(MaintPMPlan, plan_id)
    if not p:
        raise HTTPException(404, "Plan not found")
    db.delete(p); db.commit()
    return {"ok": True}


@router.post("/api/pm-plans/{plan_id}/done")
def api_plan_done(plan_id: int, payload: PMDoneIn,
                  user: Employee = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _guard(db, user)
    p = db.get(MaintPMPlan, plan_id)
    if not p:
        raise HTTPException(404, "Plan not found")
    dd = _pdate(payload.done_date) or _ist_today()
    cur = _latest_meter(db, p.asset_id)
    e = (db.query(MaintEvent)
         .filter(MaintEvent.pm_plan_id == p.id, MaintEvent.category == "Scheduled PM",
                 MaintEvent.status == "Pending").first())
    if e:
        e.status = "Completed"; e.event_date = dd; e.meter_at_event = cur
        if not e.action:
            e.action = "PM completed"
        if payload.attended_by_id:
            e.attended_by_id = payload.attended_by_id
        if payload.verified_by_id:
            e.verified_by_id = payload.verified_by_id
        if payload.remarks:
            e.remarks = payload.remarks
    else:
        db.add(MaintEvent(asset_id=p.asset_id, event_date=dd, category="Scheduled PM",
                          status="Completed", complaint=p.task, action="PM completed",
                          meter_at_event=cur, attended_by_id=payload.attended_by_id,
                          verified_by_id=payload.verified_by_id, remarks=payload.remarks,
                          pm_plan_id=p.id))
    p.last_done_date = dd
    p.last_done_meter = cur
    db.commit(); db.refresh(p)
    return _plan_json(db, p)


# ------------------------------------------------------------------ holidays

class HolidayIn(BaseModel):
    holiday_date: str
    name: str | None = None


@router.get("/api/holidays")
def api_holidays(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    rows = db.query(MaintHoliday).order_by(MaintHoliday.holiday_date).all()
    return [{"id": h.id, "holiday_date": _iso(h.holiday_date), "name": h.name} for h in rows]


@router.post("/api/holidays")
def api_create_holiday(payload: HolidayIn, user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard(db, user)
    d = _pdate(payload.holiday_date)
    if not d:
        raise HTTPException(400, "Date is required")
    if db.query(MaintHoliday).filter_by(holiday_date=d).first():
        raise HTTPException(400, "That date is already a holiday")
    h = MaintHoliday(holiday_date=d, name=(payload.name or None))
    db.add(h); db.commit(); db.refresh(h)
    return {"id": h.id, "holiday_date": _iso(h.holiday_date), "name": h.name}


@router.delete("/api/holidays/{holiday_id}")
def api_delete_holiday(holiday_id: int, user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    _guard(db, user)
    h = db.get(MaintHoliday, holiday_id)
    if not h:
        raise HTTPException(404, "Holiday not found")
    db.delete(h); db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ dashboard

@router.get("/api/dashboard")
def api_dashboard(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    from collections import defaultdict
    today = date.today()
    since30 = today - timedelta(days=30)
    assets = {a.id: a for a in db.query(MaintAsset).all()}
    events = db.query(MaintEvent).all()

    def acode(aid):
        return assets[aid].asset_code if aid in assets else "?"

    def adesc(aid):
        return assets[aid].description if aid in assets else ""

    breakdowns = [e for e in events if e.category == "Breakdown"]
    pms = [e for e in events if e.category in ("Scheduled PM", "Unscheduled PM")]
    open_bd = [e for e in breakdowns if (e.status or "Open") != "Closed"]

    total_downtime = round(sum(e.downtime_hrs or 0 for e in breakdowns), 1)
    downtime_30 = round(sum(e.downtime_hrs or 0 for e in breakdowns
                            if e.event_date and e.event_date >= since30), 1)
    cost_all = round(sum(e.cost or 0 for e in events), 2)
    cost_30 = round(sum(e.cost or 0 for e in events
                        if e.event_date and e.event_date >= since30), 2)
    bd_30 = sum(1 for e in breakdowns if e.event_date and e.event_date >= since30)
    pm_30 = sum(1 for e in pms if e.event_date and e.event_date >= since30)

    open_list = sorted(
        [{"id": e.id, "asset_code": acode(e.asset_id), "asset_description": adesc(e.asset_id),
          "event_date": _iso(e.event_date), "complaint": e.complaint, "status": e.status or "Open",
          "days_open": (today - e.event_date).days if e.event_date else None} for e in open_bd],
        key=lambda x: (x["days_open"] is None, -(x["days_open"] or 0)))

    dt = defaultdict(float)
    freq = defaultdict(int)
    dates = defaultdict(list)
    for e in breakdowns:
        dt[e.asset_id] += e.downtime_hrs or 0
        freq[e.asset_id] += 1
        if e.event_date:
            dates[e.asset_id].append(e.event_date)
    downtime_by_machine = sorted(
        [{"asset_code": acode(k), "asset_description": adesc(k), "hours": round(v, 1)}
         for k, v in dt.items() if v > 0], key=lambda x: -x["hours"])[:10]
    freq_by_machine = []
    for k, c in freq.items():
        ds = sorted(dates[k])
        mtbf = None
        if len(ds) >= 2:
            span = (ds[-1] - ds[0]).days
            mtbf = round(span / (len(ds) - 1), 1) if span > 0 else 0
        freq_by_machine.append({"asset_code": acode(k), "asset_description": adesc(k),
                                "count": c, "mtbf_days": mtbf})
    freq_by_machine.sort(key=lambda x: -x["count"])
    freq_by_machine = freq_by_machine[:10]

    cost_cat = defaultdict(float)
    for e in events:
        cost_cat[e.category] += e.cost or 0
    cost_by_category = sorted([{"category": k, "amount": round(v, 2)} for k, v in cost_cat.items()],
                              key=lambda x: -x["amount"])

    plans = db.query(MaintPMPlan).filter(MaintPMPlan.active.is_(True)).all()
    due = overdue = 0
    _hols = _load_holidays(db)
    for p in plans:
        pj = _plan_json(db, p, _hols)
        if pj["due"]:
            due += 1
        if pj["days_overdue"] and pj["days_overdue"] > 0:
            overdue += 1
    active_plans = len(plans)
    compliance = round((active_plans - due) / active_plans * 100) if active_plans else None

    return {
        "open_breakdowns": len(open_bd),
        "total_downtime_hrs": total_downtime, "downtime_30_hrs": downtime_30,
        "cost_all": cost_all, "cost_30": cost_30,
        "breakdowns_30": bd_30, "pm_done_30": pm_30,
        "counts": {"assets": len(assets), "events": len(events),
                   "breakdowns": len(breakdowns), "pms": len(pms)},
        "open_list": open_list,
        "downtime_by_machine": downtime_by_machine,
        "freq_by_machine": freq_by_machine,
        "cost_by_category": cost_by_category,
        "pm": {"active_plans": active_plans, "due": due, "overdue": overdue,
               "compliance_pct": compliance, "pm_done_30": pm_30},
    }


# ------------------------------------------------------------------ PDFs

def _asset_events_sorted(db: Session, asset_id: int):
    rows = db.query(MaintEvent).filter(MaintEvent.asset_id == asset_id).all()
    rows.sort(key=lambda e: (e.event_date or date.min, e.id))
    return rows


def _breakdown_rows(db: Session, frm, to, asset_id):
    qy = db.query(MaintEvent).filter(MaintEvent.category == "Breakdown")
    if asset_id:
        qy = qy.filter(MaintEvent.asset_id == asset_id)
    df, dt = _pdate(frm), _pdate(to)
    rows = [e for e in qy.all()
            if (not df or (e.event_date and e.event_date >= df))
            and (not dt or (e.event_date and e.event_date <= dt))]
    rows.sort(key=lambda e: (e.event_date or date.min, e.id), reverse=True)
    return rows


def _range_label(frm, to):
    if frm and to:
        return f"{frm} to {to}"
    if frm:
        return f"from {frm}"
    if to:
        return f"up to {to}"
    return "All dates"


@router.get("/api/asset/pdf")
def api_asset_pdf(asset_id: int, user: Employee = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _guard(db, user)
    a = db.get(MaintAsset, asset_id)
    if not a:
        raise HTTPException(404, "Asset not found")
    from ..services.maint_pdf import build_history_card
    events = [_event_json(e) for e in _asset_events_sorted(db, asset_id)]
    pdf = build_history_card(_asset_json(a), events)
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="history-{a.asset_code}.pdf"'})


@router.post("/api/asset/pdf/upload")
def api_asset_pdf_upload(asset_id: int, user: Employee = Depends(get_current_user),
                         db: Session = Depends(get_db)):
    _guard(db, user)
    a = db.get(MaintAsset, asset_id)
    if not a:
        raise HTTPException(404, "Asset not found")
    from ..services.maint_pdf import build_history_card
    events = [_event_json(e) for e in _asset_events_sorted(db, asset_id)]
    pdf = build_history_card(_asset_json(a), events)
    path = f"Maintenance/Machine History Cards/{a.asset_code}.pdf"
    info = _od.upload_to_path(pdf, path, "application/pdf")
    return {"ok": True, "url": (info or {}).get("webUrl")}


@router.get("/api/breakdown/pdf")
def api_breakdown_pdf(from_: str | None = Query(None, alias="from"),
                      to: str | None = None, asset_id: int | None = None,
                      user: Employee = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    _guard(db, user)
    from ..services.maint_pdf import build_breakdown_register
    rows = [_event_json(e) for e in _breakdown_rows(db, from_, to, asset_id)]
    pdf = build_breakdown_register(rows, _range_label(from_, to))
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'inline; filename="breakdown-register.pdf"'})


@router.post("/api/breakdown/pdf/upload")
def api_breakdown_pdf_upload(from_: str | None = Query(None, alias="from"),
                             to: str | None = None, asset_id: int | None = None,
                             user: Employee = Depends(get_current_user),
                             db: Session = Depends(get_db)):
    _guard(db, user)
    from ..services.maint_pdf import build_breakdown_register
    rows = [_event_json(e) for e in _breakdown_rows(db, from_, to, asset_id)]
    pdf = build_breakdown_register(rows, _range_label(from_, to))
    path = f"Maintenance/Breakdown Register/Breakdown Register {date.today().isoformat()}.pdf"
    info = _od.upload_to_path(pdf, path, "application/pdf")
    return {"ok": True, "url": (info or {}).get("webUrl")}


# ------------------------------------------------------------------ daily reminder

def _ist_today():
    """Server runs UTC; the plant works on IST, so compute 'today' as IST."""
    return (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()


def _reminder_email_html(due, obd, today):
    def rows_pm():
        if not due:
            return '<tr><td colspan="4" style="padding:10px;color:#6b7689;">None</td></tr>'
        out = ""
        for p in due:
            status = (f"Overdue {p['days_overdue']}d" if (p.get("days_overdue") or 0) > 0
                      else ("Due" if p["due_date"] else "Meter due"))
            out += (f'<tr>'
                    f'<td style="padding:6px 10px;border-top:1px solid #eef2f7;font-family:monospace;font-weight:700;">{p["asset_code"]}</td>'
                    f'<td style="padding:6px 10px;border-top:1px solid #eef2f7;">{p["task"]}</td>'
                    f'<td style="padding:6px 10px;border-top:1px solid #eef2f7;color:#4d5769;font-size:12px;">{p.get("schedule_label") or ""}</td>'
                    f'<td style="padding:6px 10px;border-top:1px solid #eef2f7;color:#b91c1c;font-weight:600;">{status}</td>'
                    f'</tr>')
        return out

    def rows_bd():
        if not obd:
            return '<tr><td colspan="3" style="padding:10px;color:#6b7689;">None</td></tr>'
        out = ""
        for e in obd:
            out += (f'<tr>'
                    f'<td style="padding:6px 10px;border-top:1px solid #eef2f7;font-family:monospace;font-weight:700;">{e["asset_code"]}</td>'
                    f'<td style="padding:6px 10px;border-top:1px solid #eef2f7;">{e["complaint"] or "-"}</td>'
                    f'<td style="padding:6px 10px;border-top:1px solid #eef2f7;color:#4d5769;">{e["days_open"]}d open</td>'
                    f'</tr>')
        return out

    return f"""<html><body style="font-family:Segoe UI,Roboto,Arial,sans-serif;background:#f4f6f9;padding:24px;color:#1a2332;">
  <div style="max-width:640px;margin:auto;background:#fff;border:1px solid #d6dde6;border-radius:10px;overflow:hidden;">
    <div style="background:#0d1421;color:#fff;padding:16px 20px;">
      <div style="font-size:12px;letter-spacing:.14em;color:#8e9aad;text-transform:uppercase;">Metfraa / Maintenance</div>
      <div style="font-size:20px;font-weight:700;">Pending tasks — {today.strftime('%d %b %Y')}</div>
    </div>
    <div style="padding:20px;">
      <p style="margin:0 0 14px;">Good morning Ajoy, here are the maintenance items pending today.</p>
      <div style="font-size:13px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:#6b7689;margin:6px 0;">Preventive maintenance due ({len(due)})</div>
      <table style="width:100%;border-collapse:collapse;font-size:14px;"><thead><tr style="background:#f4f6f9;text-align:left;">
        <th style="padding:8px 10px;">Asset</th><th style="padding:8px 10px;">Task</th><th style="padding:8px 10px;">Schedule</th><th style="padding:8px 10px;">Status</th>
      </tr></thead><tbody>{rows_pm()}</tbody></table>
      <div style="font-size:13px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:#6b7689;margin:18px 0 6px;">Open breakdowns ({len(obd)})</div>
      <table style="width:100%;border-collapse:collapse;font-size:14px;"><thead><tr style="background:#f4f6f9;text-align:left;">
        <th style="padding:8px 10px;">Asset</th><th style="padding:8px 10px;">Complaint</th><th style="padding:8px 10px;">Age</th>
      </tr></thead><tbody>{rows_bd()}</tbody></table>
      <p style="margin:18px 0 0;"><a href="https://app.metfraa.com/maint" style="background:#1F7CCB;color:#fff;text-decoration:none;padding:10px 18px;border-radius:8px;font-weight:600;display:inline-block;">Open Maintenance portal</a></p>
    </div>
  </div></body></html>"""


def run_pm_reminder(db: Session):
    """Daily reminder of pending maintenance to Ajoy (email + WhatsApp).
    Skips Sundays and holidays; idempotent per IST day; sends only when there is
    something pending. 'Pending' = due/overdue PM plans + open breakdowns."""
    today = _ist_today()
    holidays = _load_holidays(db)
    if today.weekday() == 6 or today in holidays:
        return {"skipped": "sunday_or_holiday", "date": today.isoformat()}
    materialize_due_pm(db, today)
    try:
        build_and_upload_log(db)
    except Exception as ex:
        log.error("[maint-reminder] excel log refresh failed: %s", ex)
    if db.query(MaintReminderLog).filter_by(sent_date=today).first():
        return {"skipped": "already_sent", "date": today.isoformat()}

    due = []
    for p in db.query(MaintPMPlan).filter(MaintPMPlan.active.is_(True)).all():
        pj = _plan_json(db, p, holidays)
        if pj["due"]:
            due.append(pj)
    due.sort(key=lambda x: (x["days_overdue"] is None, -(x["days_overdue"] or 0)))

    assets = {a.id: a for a in db.query(MaintAsset).all()}
    obd = []
    for e in db.query(MaintEvent).filter(MaintEvent.category == "Breakdown").all():
        if (e.status or "Open") != "Closed":
            a = assets.get(e.asset_id)
            obd.append({"asset_code": a.asset_code if a else "?",
                        "complaint": e.complaint,
                        "days_open": (today - e.event_date).days if e.event_date else 0})
    obd.sort(key=lambda x: -x["days_open"])

    if not due and not obd:
        return {"date": today.isoformat(), "pm_due": 0, "breakdowns_open": 0,
                "sent": False, "reason": "nothing pending"}

    subject = f"Maintenance pending — {len(due)} PM due, {len(obd)} breakdown(s) open ({today.strftime('%d %b')})"
    html = _reminder_email_html(due, obd, today)
    to = os.getenv("MAINT_REMINDER_EMAIL", "maintenance@metfraa.com")
    try:
        email_ok = bool(_email.send_email(to, subject, html))
    except Exception as ex:
        log.error("[maint-reminder] email failed: %s", ex)
        email_ok = False

    wa_ok = False
    phone = os.getenv("MAINT_REMINDER_PHONE", "")
    if phone:
        try:
            wa_ok = bool(_wati.send_template(
                phone, os.getenv("MAINT_WATI_TEMPLATE", "met_maint_pm_reminder"),
                {"name": "Ajoy", "date": today.strftime("%d %b %Y"),
                 "pm_count": str(len(due)), "bd_count": str(len(obd)),
                 "url": "https://app.metfraa.com/maint"}, db))
        except Exception as ex:
            log.error("[maint-reminder] whatsapp failed: %s", ex)

    db.add(MaintReminderLog(sent_date=today, pm_due=len(due), breakdowns_open=len(obd),
                            email_ok=email_ok, whatsapp_ok=wa_ok))
    db.commit()
    return {"date": today.isoformat(), "pm_due": len(due), "breakdowns_open": len(obd),
            "sent": True, "email": email_ok, "whatsapp": wa_ok}


def materialize_due_pm(db: Session, today=None):
    """Auto-create a PENDING Scheduled-PM work order for every active plan whose
    next occurrence has arrived and that has no open work order yet. Idempotent —
    safe to call on every plan change and on the daily cron."""
    today = today or _ist_today()
    holidays = _load_holidays(db)
    created = 0
    for p in db.query(MaintPMPlan).filter(MaintPMPlan.active.is_(True)).all():
        if not p.frequency:
            continue
        after = (p.last_done_date + timedelta(days=1)) if p.last_done_date else (p.start_date or today)
        occ = _next_occurrence(p, after, holidays)
        if not occ or occ > today:
            continue
        if db.query(MaintEvent).filter(MaintEvent.pm_plan_id == p.id,
                                       MaintEvent.category == "Scheduled PM",
                                       MaintEvent.status == "Pending").first():
            continue
        if db.query(MaintEvent).filter(MaintEvent.pm_plan_id == p.id,
                                       MaintEvent.status == "Completed",
                                       MaintEvent.event_date >= occ).first():
            continue
        db.add(MaintEvent(asset_id=p.asset_id, event_date=occ, category="Scheduled PM",
                          status="Pending", complaint=p.task, pm_plan_id=p.id,
                          meter_at_event=_latest_meter(db, p.asset_id)))
        created += 1
    if created:
        db.commit()
    return created


# ------------------------------------------------------------------ excel log

_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def build_and_upload_log(db: Session):
    """Build the Metfraa maintenance Excel log and upload it to OneDrive."""
    from ..services.maint_excel import build_maintenance_log_xlsx
    data = build_maintenance_log_xlsx(db)
    info = _od.upload_to_path(data, "Maintenance/Metfraa Maintenance Log.xlsx", _XLSX_MIME)
    return (info or {}).get("webUrl")


@router.get("/api/log-excel")
def api_log_excel(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    from ..services.maint_excel import build_maintenance_log_xlsx
    data = build_maintenance_log_xlsx(db)
    return Response(content=data, media_type=_XLSX_MIME,
                    headers={"Content-Disposition": 'attachment; filename="Metfraa Maintenance Log.xlsx"'})


@router.post("/api/log-excel/upload")
def api_log_excel_upload(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    return {"ok": True, "url": build_and_upload_log(db)}


# ------------------------------------------------------------------ EB / power

DEFAULT_EB_RATE = 9.0


class EbReadingIn(BaseModel):
    reading_date: str
    reading_time: str | None = None
    active_mwh: float | None = None
    apparent_mvah: float | None = None
    rate_per_unit: float | None = None
    md_kw: float | None = None
    md_kva: float | None = None
    freq_hz: float | None = None
    v_ry: float | None = None
    v_yb: float | None = None
    v_br: float | None = None
    v_rn: float | None = None
    v_yn: float | None = None
    v_bn: float | None = None
    remarks: str | None = None


def _eb_compute(db: Session):
    """Return all EB readings (date asc) with daily consumption, cost, cumulative
    cost and power factor computed from the running meter."""
    rows = db.query(MaintEbReading).order_by(MaintEbReading.reading_date).all()
    prev_a = prev_ap = None
    cum = 0.0
    out = []
    for r in rows:
        dk = round((r.active_mwh - prev_a) * 1000, 2) if (r.active_mwh is not None and prev_a is not None) else None
        dkv = round((r.apparent_mvah - prev_ap) * 1000, 2) if (r.apparent_mvah is not None and prev_ap is not None) else None
        cost = round(dk * (r.rate_per_unit or 0), 2) if dk is not None else None
        pf = round(dk / dkv, 3) if (dk and dkv) else None
        if cost:
            cum += cost
        out.append({
            "id": r.id, "reading_date": _iso(r.reading_date), "reading_time": r.reading_time,
            "active_mwh": r.active_mwh, "apparent_mvah": r.apparent_mvah,
            "rate_per_unit": r.rate_per_unit, "md_kw": r.md_kw, "md_kva": r.md_kva,
            "freq_hz": r.freq_hz, "v_ry": r.v_ry, "v_yb": r.v_yb, "v_br": r.v_br,
            "v_rn": r.v_rn, "v_yn": r.v_yn, "v_bn": r.v_bn, "remarks": r.remarks,
            "daily_kwh": dk, "daily_kvah": dkv, "daily_cost": cost,
            "cumulative_cost": round(cum, 2), "power_factor": pf,
        })
        if r.active_mwh is not None:
            prev_a = r.active_mwh
        if r.apparent_mvah is not None:
            prev_ap = r.apparent_mvah
    return out


def _apply_eb(r: MaintEbReading, p: EbReadingIn):
    r.reading_date = _pdate(p.reading_date)
    r.reading_time = p.reading_time or None
    r.active_mwh = p.active_mwh
    r.apparent_mvah = p.apparent_mvah
    r.rate_per_unit = p.rate_per_unit if p.rate_per_unit is not None else DEFAULT_EB_RATE
    r.md_kw = p.md_kw
    r.md_kva = p.md_kva
    r.freq_hz = p.freq_hz
    r.v_ry = p.v_ry; r.v_yb = p.v_yb; r.v_br = p.v_br
    r.v_rn = p.v_rn; r.v_yn = p.v_yn; r.v_bn = p.v_bn
    r.remarks = p.remarks


@router.get("/api/eb-readings")
def api_eb_readings(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    return list(reversed(_eb_compute(db)))   # newest first for display


# ----------------------------------------------------------- Excel exports
def _build_xlsx(title, headers, rows):
    """Bytes of a styled single-sheet workbook (navy header, frozen top row)."""
    import io
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = (title or "Sheet")[:31]
    ws.append(headers)
    navy = PatternFill("solid", fgColor="0A2B66")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = navy
        c.alignment = Alignment(horizontal="center", vertical="center")
    for r in rows:
        ws.append(r)
    for i, h in enumerate(headers, 1):
        w = len(str(h))
        for r in rows:
            if i - 1 < len(r) and r[i - 1] is not None:
                w = max(w, len(str(r[i - 1])))
        ws.column_dimensions[get_column_letter(i)].width = min(45, max(12, w + 2))
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _xlsx_download(data, filename):
    return Response(content=data, media_type=_XLSX_MIME,
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/api/assets/excel")
def api_assets_excel(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    headers = ["Asset Code", "Description", "Category", "Machine Type", "Serial / Model",
               "Manufacturer", "Location", "Capacity", "Unit", "Mfg Year", "Supplier",
               "Acquisition Date", "Acquisition Value", "Warranty Until", "Installed", "Active"]
    rows = []
    for a in db.query(MaintAsset).order_by(MaintAsset.asset_code).all():
        j = _asset_json(a)
        rows.append([j["asset_code"], j["description"], j["category"], j["type_name"],
                     j["serial_model_no"], j["manufacturer"], j["location"], j["capacity"],
                     j["capacity_unit"], j["mfg_year"], j["supplier"], j["acquisition_date"],
                     j["acquisition_value"], j["warranty_until"], j["date_installed"],
                     "Yes" if j["active"] else "No"])
    return _xlsx_download(_build_xlsx("Assets", headers, rows), "maintenance_assets.xlsx")


@router.get("/api/register/excel")
def api_register_excel(category: str = "", status: str = "", asset_id: int | None = None,
                       user: Employee = Depends(get_current_user),
                       db: Session = Depends(get_db)):
    """Register (events) export. category = '' (all) | 'Breakdown' | 'Preventive'."""
    _guard(db, user)
    qy = db.query(MaintEvent)
    if asset_id:
        qy = qy.filter(MaintEvent.asset_id == asset_id)
    cat = (category or "").strip().lower()
    if cat == "breakdown":
        qy = qy.filter(MaintEvent.category == "Breakdown")
    elif cat in ("preventive", "preventive maintenance", "pm"):
        qy = qy.filter(MaintEvent.category.in_(["Scheduled PM", "Unscheduled PM"]))
    if status:
        qy = qy.filter(MaintEvent.status == status)
    evs = qy.order_by(MaintEvent.event_date.desc(), MaintEvent.id.desc()).all()

    headers = ["Ref No", "Date", "Asset Code", "Asset", "Category", "Status",
               "Reported At", "Restored At", "Downtime (hrs)", "Complaint / Task",
               "Cause", "Action Taken", "Parts Used", "Cost", "Operator",
               "Repaired By", "Attended By", "Verified By", "Remarks"]
    rows = []
    for e in evs:
        j = _event_json(e)
        rows.append([j["ref_no"], j["event_date"], j["asset_code"], j["asset_description"],
                     j["category"], j["status"], j["reported_at"], j["restored_at"],
                     j["downtime_hrs"], j["complaint"], j["cause"], j["action"], j["parts"],
                     j["cost"], j["operator"], j["repaired_by"], j["attended_by_name"],
                     j["verified_by_name"], j["remarks"]])
    label = cat or "all"
    return _xlsx_download(_build_xlsx("Register", headers, rows),
                          f"maintenance_register_{label}.xlsx")


@router.get("/api/eb-excel")
def api_eb_excel(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    headers = ["Date", "Time", "Active (MWh)", "Apparent (MVAh)", "Rate / unit",
               "Daily kWh", "Daily kVAh", "Power Factor", "Daily Cost", "Cumulative Cost",
               "MD (kW)", "MD (kVA)", "Freq (Hz)", "V-RY", "V-YB", "V-BR",
               "V-RN", "V-YN", "V-BN", "Remarks"]
    rows = []
    for r in _eb_compute(db):   # oldest first
        rows.append([r["reading_date"], r["reading_time"], r["active_mwh"], r["apparent_mvah"],
                     r["rate_per_unit"], r["daily_kwh"], r["daily_kvah"], r["power_factor"],
                     r["daily_cost"], r["cumulative_cost"], r["md_kw"], r["md_kva"],
                     r["freq_hz"], r["v_ry"], r["v_yb"], r["v_br"], r["v_rn"], r["v_yn"],
                     r["v_bn"], r["remarks"]])
    return _xlsx_download(_build_xlsx("EB Power", headers, rows), "eb_power_readings.xlsx")


# ===================== Preventive Maintenance checklists =====================
import re as _re  # noqa: E402


def _norm_machine(s):
    return _re.sub(r"[^a-z0-9]", "", (s or "").lower())


def _assets_for_machine(db, machine):
    """Assets whose description looks like this machine (for optional linking)."""
    nm = _norm_machine(machine)
    out = []
    for a in db.query(MaintAsset).filter(MaintAsset.active == True).all():  # noqa: E712
        nd = _norm_machine(a.description)
        if nm and (nm in nd or nd in nm):
            out.append({"id": a.id, "asset_code": a.asset_code, "description": a.description})
    return out


def _pm_check_json(c: MaintPmCheck, full=False):
    d = {
        "id": c.id, "machine": c.machine, "asset_id": c.asset_id,
        "asset_code": c.asset.asset_code if c.asset else None,
        "check_date": _iso(c.check_date), "frequency": c.frequency,
        "inspected_by": c.inspected_by, "verified_by": c.verified_by,
        "reviewed_by": c.reviewed_by, "approved_by": c.approved_by,
        "remarks": c.remarks, "created_by": c.created_by,
        "item_count": len(c.results or []),
        "ok_count": sum(1 for r in (c.results or []) if (r.get("status") == "OK")),
    }
    if full:
        d["results"] = c.results or []
    return d


@router.get("/api/pm-checklist/machines")
def api_pm_machines(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    machines = [m for (m,) in db.query(MaintPmChecklistItem.machine)
                .filter(MaintPmChecklistItem.active == True)  # noqa: E712
                .distinct().all()]
    out = []
    for m in sorted(machines):
        cnt = (db.query(MaintPmChecklistItem)
               .filter(MaintPmChecklistItem.machine == m,
                       MaintPmChecklistItem.active == True).count())  # noqa: E712
        last = (db.query(MaintPmCheck).filter(MaintPmCheck.machine == m)
                .order_by(MaintPmCheck.check_date.desc(), MaintPmCheck.id.desc()).first())
        out.append({"machine": m, "item_count": cnt,
                    "last_check_date": _iso(last.check_date) if last else None,
                    "check_count": db.query(MaintPmCheck).filter(MaintPmCheck.machine == m).count()})
    return out


@router.get("/api/pm-checklist/template")
def api_pm_template(machine: str, user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    _guard(db, user)
    items = (db.query(MaintPmChecklistItem)
             .filter(MaintPmChecklistItem.machine == machine,
                     MaintPmChecklistItem.active == True)  # noqa: E712
             .order_by(MaintPmChecklistItem.sort_order, MaintPmChecklistItem.sn).all())
    return {
        "machine": machine,
        "items": [{"sn": i.sn, "check_point": i.check_point, "standard": i.standard,
                   "frequency": i.frequency} for i in items],
        "assets": _assets_for_machine(db, machine),
    }


class PmCheckIn(BaseModel):
    machine: str
    asset_id: int | None = None
    check_date: str
    frequency: str | None = "M"
    results: list = []
    inspected_by: str | None = None
    verified_by: str | None = None
    reviewed_by: str | None = None
    approved_by: str | None = None
    remarks: str | None = None
    log_event: bool = True


@router.post("/api/pm-checklist/save")
def api_pm_save(payload: PmCheckIn, user: Employee = Depends(get_current_user),
                db: Session = Depends(get_db)):
    _guard(db, user)
    if not payload.machine:
        raise HTTPException(400, "Machine required")
    dd = _pdate(payload.check_date) or _ist_today()
    c = MaintPmCheck(
        machine=payload.machine, asset_id=payload.asset_id, check_date=dd,
        frequency=(payload.frequency or "M"), results=payload.results or [],
        inspected_by=payload.inspected_by, verified_by=payload.verified_by,
        reviewed_by=payload.reviewed_by, approved_by=payload.approved_by,
        remarks=payload.remarks, created_by=getattr(user, "name", None))
    db.add(c)
    db.flush()
    # Optionally log a Scheduled PM event against the chosen asset for the register.
    if payload.log_event and payload.asset_id and db.get(MaintAsset, payload.asset_id):
        done = sum(1 for r in (payload.results or []) if r.get("status") in ("OK", "NA"))
        total = len(payload.results or [])
        e = MaintEvent(
            asset_id=payload.asset_id, event_date=dd, category="Scheduled PM",
            status="Completed", complaint=f"PM checklist — {payload.machine}",
            action=f"PM checklist completed ({done}/{total} OK)",
            operator=payload.inspected_by, repaired_by=payload.verified_by,
            remarks=payload.remarks)
        db.add(e)
        db.flush()
        c.event_id = e.id
    db.commit()
    db.refresh(c)
    return _pm_check_json(c, full=True)


@router.get("/api/pm-checklist/history")
def api_pm_history(machine: str | None = None, asset_id: int | None = None, limit: int = 200,
                   user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    qy = db.query(MaintPmCheck)
    if machine:
        qy = qy.filter(MaintPmCheck.machine == machine)
    if asset_id:
        qy = qy.filter(MaintPmCheck.asset_id == asset_id)
    rows = qy.order_by(MaintPmCheck.check_date.desc(), MaintPmCheck.id.desc()).limit(limit).all()
    return [_pm_check_json(c) for c in rows]


@router.get("/api/pm-checklist/{check_id}")
def api_pm_detail(check_id: int, user: Employee = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _guard(db, user)
    c = db.get(MaintPmCheck, check_id)
    if not c:
        raise HTTPException(404, "Not found")
    return _pm_check_json(c, full=True)


@router.delete("/api/pm-checklist/{check_id}")
def api_pm_delete(check_id: int, user: Employee = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _guard(db, user)
    c = db.get(MaintPmCheck, check_id)
    if not c:
        raise HTTPException(404, "Not found")
    db.delete(c)
    db.commit()
    return {"ok": True}


@router.get("/api/pm-checklist/{check_id}/excel")
def api_pm_excel(check_id: int, user: Employee = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    _guard(db, user)
    c = db.get(MaintPmCheck, check_id)
    if not c:
        raise HTTPException(404, "Not found")
    headers = ["S.N.", "Check Point", "Standard", "Freq", "Status", "Remark"]
    rows = []
    for i, r in enumerate(c.results or [], 1):
        rows.append([r.get("sn") or i, r.get("check_point"), r.get("standard"),
                     r.get("frequency") or "", r.get("status"), r.get("remark")])
    rows.append([])
    rows.append(["Machine", c.machine, "", "", "Date", _iso(c.check_date)])
    rows.append(["Inspected by (operator)", c.inspected_by, "", "",
                 "Verified by (eng./incharge)", c.verified_by])
    rows.append(["Reviewed by", c.reviewed_by, "", "", "Approved by", c.approved_by])
    if c.remarks:
        rows.append(["Remarks", c.remarks])
    data = _build_xlsx("PM Checklist", headers, rows)
    fname = f"PM_{_norm_machine(c.machine)}_{_iso(c.check_date)}.xlsx"
    return _xlsx_download(data, fname)


@router.get("/api/eb-monthly")
def api_eb_monthly(user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    from collections import OrderedDict
    m = OrderedDict()
    for r in _eb_compute(db):
        key = (r["reading_date"] or "")[:7]
        if not key:
            continue
        g = m.setdefault(key, dict(kwh=0.0, kvah=0.0, cost=0.0, days=0, md_kw=0.0, md_kva=0.0))
        if r["daily_kwh"]:
            g["kwh"] += r["daily_kwh"]
        if r["daily_kvah"]:
            g["kvah"] += r["daily_kvah"]
        if r["daily_cost"]:
            g["cost"] += r["daily_cost"]
        g["days"] += 1
        g["md_kw"] = max(g["md_kw"], r["md_kw"] or 0)
        g["md_kva"] = max(g["md_kva"], r["md_kva"] or 0)
    return [{"month": k, "kwh": round(v["kwh"], 1), "kvah": round(v["kvah"], 1),
             "cost": round(v["cost"], 0), "days": v["days"],
             "md_kw": v["md_kw"], "md_kva": v["md_kva"]} for k, v in reversed(list(m.items()))]


@router.post("/api/eb-readings")
def api_eb_create(payload: EbReadingIn, user: Employee = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _guard(db, user)
    d = _pdate(payload.reading_date)
    if not d:
        raise HTTPException(400, "Reading date is required")
    if db.query(MaintEbReading).filter_by(reading_date=d).first():
        raise HTTPException(400, f"A reading for {d.isoformat()} already exists")
    r = MaintEbReading(entered_by=getattr(user, "name", None))
    _apply_eb(r, payload)
    db.add(r); db.commit()
    return {"ok": True}


@router.put("/api/eb-readings/{reading_id}")
def api_eb_update(reading_id: int, payload: EbReadingIn,
                  user: Employee = Depends(get_current_user), db: Session = Depends(get_db)):
    _guard(db, user)
    r = db.get(MaintEbReading, reading_id)
    if not r:
        raise HTTPException(404, "Reading not found")
    d = _pdate(payload.reading_date)
    if d and d != r.reading_date and db.query(MaintEbReading).filter_by(reading_date=d).first():
        raise HTTPException(400, f"A reading for {d.isoformat()} already exists")
    _apply_eb(r, payload)
    db.commit()
    return {"ok": True}


@router.delete("/api/eb-readings/{reading_id}")
def api_eb_delete(reading_id: int, user: Employee = Depends(get_current_user),
                  db: Session = Depends(get_db)):
    _guard(db, user)
    r = db.get(MaintEbReading, reading_id)
    if not r:
        raise HTTPException(404, "Reading not found")
    db.delete(r); db.commit()
    return {"ok": True}


# --------------------------------- month-start maintenance review report status
from datetime import timedelta as _td, timezone as _tz  # noqa: E402
_REVIEW_IST = _tz(_td(hours=5, minutes=30))


def _review_status(db: Session) -> dict:
    """Latest month-start review-report send (for the admin tracker)."""
    from ..models import WaLog
    from .cron import _REVIEW_REPORT_MARK

    last = (db.query(WaLog)
            .filter(WaLog.template == _REVIEW_REPORT_MARK, WaLog.result == "sent")
            .order_by(WaLog.created_at.desc()).first())
    now_ist = datetime.now(_REVIEW_IST)
    last_ist, sent_this_month = None, False
    if last and last.created_at:
        lt = last.created_at.replace(tzinfo=_tz.utc).astimezone(_REVIEW_IST)
        last_ist = lt.strftime("%d %b %Y, %I:%M %p")
        sent_this_month = (lt.year == now_ist.year and lt.month == now_ist.month)
    to = (last.phone if last else
          (os.getenv("MAINT_REVIEW_EMAIL")
           or os.getenv("MAINT_REMINDER_EMAIL", "maintenance@metfraa.com")))
    return {"last_sent": last_ist, "to": to,
            "sent_this_month": sent_this_month,
            "schedule": "1st of month, 10 AM IST"}


@router.get("/api/review-report/status")
def api_review_status(user: Employee = Depends(get_current_user),
                      db: Session = Depends(get_db)):
    _guard(db, user)
    return _review_status(db)


@router.post("/api/review-report/send")
def api_review_send(user: Employee = Depends(get_current_user),
                    db: Session = Depends(get_db)):
    """Admin 'Send now' — email the maintenance review report immediately."""
    _guard(db, user)
    from .cron import _review_report
    result = _review_report(db, force=True)
    return {"ok": True, "result": result, "status": _review_status(db)}


def _fmt_hm(minutes: int) -> str:
    minutes = int(round(minutes))
    h, m = divmod(minutes, 60)
    if h and m:
        return f"{h}h {m}m"
    if h:
        return f"{h}h 0m"
    return f"{m}m"


@router.get("/api/review/month-totals")
def api_review_month_totals(ym: str | None = None,
                            user: Employee = Depends(get_current_user),
                            db: Session = Depends(get_db)):
    """Breakdown totals for one month, for the switchable Month-wise totals card.
    Defaults to the current month. ym = 'YYYY-MM'."""
    _guard(db, user)
    today = _ist_today()
    y, m = today.year, today.month
    if ym:
        try:
            y, m = int(ym[:4]), int(ym[5:7])
        except (ValueError, IndexError):
            raise HTTPException(400, "Bad month (use YYYY-MM)")
    first = date(y, m, 1)
    last = date(y, m, calendar.monthrange(y, m)[1])

    bds = (db.query(MaintEvent)
           .filter(MaintEvent.category == "Breakdown",
                   MaintEvent.event_date >= first,
                   MaintEvent.event_date <= last).all())
    n = len(bds)
    dt_min = int(round(sum((e.downtime_hrs or 0) for e in bds) * 60))
    spares = round(sum((e.cost or 0) for e in bds), 2)
    closed = sum(1 for e in bds if (e.status or "Open") == "Closed")
    open_n = n - closed

    longest = None
    lead = max(bds, key=lambda e: (e.downtime_hrs or 0), default=None)
    if lead and (lead.downtime_hrs or 0) > 0:
        longest = {"label": _fmt_hm((lead.downtime_hrs or 0) * 60),
                   "asset": (lead.asset.asset_code if lead.asset else None) or
                            (lead.asset.description if lead.asset else "—"),
                   "date": _iso(lead.event_date)}

    # Earliest month that has any breakdown, to bound the month switcher.
    e0 = (db.query(MaintEvent).filter(MaintEvent.category == "Breakdown")
          .order_by(MaintEvent.event_date.asc()).first())
    earliest_ym = e0.event_date.strftime("%Y-%m") if (e0 and e0.event_date) else today.strftime("%Y-%m")

    return {
        "ym": f"{y:04d}-{m:02d}",
        "label": first.strftime("%B %Y"),
        "breakdowns": n,
        "downtime_min": dt_min,
        "downtime_label": _fmt_hm(dt_min) if n else "0m",
        "avg_label": (f"{int(round(dt_min / n))} min" if n else "—"),
        "spares": spares,
        "spares_label": "₹" + f"{spares:,.0f}",
        "closed": closed, "open": open_n,
        "longest": longest,
        "earliest_ym": earliest_ym,
        "current_ym": today.strftime("%Y-%m"),
    }
